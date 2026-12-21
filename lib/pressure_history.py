"""Load history and T3 freeze matching for the SwiftBar pressure plugin.

record(now, load, ...)  appends one sample per plugin run to a daily CSV.
summary(now)            the last 48 hours as a timeline (highest load, the whole Mac's watts and the
                        battery per 20 minutes, the stretches it slept, each T3 freeze), the last 7 days per
                        minute for the larger chart ("page"), and for the last 7 days how often T3 froze
                        under each slow-down condition.
up_to_now(timeline, …)  that timeline with the readings since it was made.

T3 logs every time its server is blocked for 2 s or more to event-loop-stalls.ndjson. That log
rotates, so new entries are copied into this module's own file before they can be lost. T3 also logs a
Mac that slept as one long block: the time asleep is taken out (_awake_stalls).
"""

import bisect
import datetime
import glob
import json
import os
import time

DATA_DIR = os.path.expanduser("~/Library/Application Support/SwiftBar/data/pressure")
STATE_FILE = os.path.join(DATA_DIR, "state.json")
STALLS_FILE = os.path.join(DATA_DIR, "t3-stalls.csv")
STALL_LOG = os.path.expanduser("~/.t3/userdata/logs/event-loop-stalls.ndjson")

# One row per sample. Rows written before 2026-11-25 hold only t and load.
#   gap    awake seconds since the previous sample (the plugin's refresh interval when the Mac keeps up)
#   mem    RAM pressure %          level  macOS memory pressure level (1 normal, 2 warning, 4 critical)
#   swap   MB/s swapped in or out since the previous sample
#   heat   macOS thermal state (0 nominal, 1 fair, 2 serious, 3 critical)
#   delay  worst delay since the previous sample, in seconds: the monitor's timer firing late or a tiny
#          program taking long to start. Rows written before 2026-11-29 have none; for those the delay
#          is how late the sample itself was (see _delay).
#   power  watts the whole Mac drew, averaged over the sample (from the charger or the battery, not
#          counting what charges the battery). Rows written before 2026-12-07 have none.
#   battery  the battery's level in percent. Rows written before 2026-12-22 have none.
COLUMNS = ("t", "load", "gap", "mem", "level", "swap", "heat", "delay", "power", "battery")

REPORT_DAYS = 7
KEEP_DAYS = 8
REFRESH_S = 600        # recompute the summary at most every 10 minutes...
STALL_REFRESH_S = 60   # ...or every minute while new freezes keep arriving
STALL_MIN_MS = 2000    # the shortest block T3 logs
SAMPLE_GAP_S = 15      # with no recorded gap, a longer wait between samples means nothing was recorded
DEFAULT_WEIGHT_S = 5   # time credited to a sample whose gap is unknown and not measurable
TIMELINE_S = 48 * 3600
TIMELINE_BUCKET_S = 1200
ASLEEP_S = 300         # with no reading for this long, the Mac slept or was off
SUMMARY_VERSION = 11   # raise it whenever the summary gains or loses a key, or a saved one breaks the page

OLD_SAMPLE_S = 5       # before the delay column, a sample was due this long after the previous one
DELAY_HIGH_S = 5
DELAY_SOME_S = 1
SWAP_ACTIVE_MB_S = 1.0
HIGH_LOAD = 400
# RAM under pressure: macOS memory pressure at warning or critical. Swapping to disk: 1 MB/s or more.
# Mac hot: thermal state serious or critical.
CONDITIONS = (
    ("Delay 5 s or more", lambda s: (_delay(s) or 0) >= DELAY_HIGH_S),
    ("Delay 1 to 5 s", lambda s: DELAY_SOME_S <= (_delay(s) or 0) < DELAY_HIGH_S),
    ("RAM under pressure", lambda s: s["level"] is not None and s["level"] >= 2),
    ("Swapping to disk", lambda s: s["swap"] is not None and s["swap"] >= SWAP_ACTIVE_MB_S),
    ("Mac hot", lambda s: s["heat"] is not None and s["heat"] >= 2),
    ("Load above %d" % HIGH_LOAD, lambda s: s["load"] > HIGH_LOAD),
)
NO_CONDITION = "Calm (none of these)"


def record(now, load, gap=None, mem=None, level=None, swap=None, heat=None, delay=None, power=None, battery=None):
    os.makedirs(DATA_DIR, exist_ok=True)
    fields = ("%d" % now, "%.2f" % load, _field(gap, "%.1f"), _field(mem, "%d"), _field(level, "%d"),
              _field(swap, "%.2f"), _field(heat, "%d"), _field(delay, "%.2f"), _field(power, "%.1f"), _field(battery, "%d"))
    with open(_day_file(now), "a") as f:
        f.write(",".join(fields) + "\n")


def summary(now):
    state = _load_state()
    changed = _import_stalls(state, now)
    age = now - state.get("summary_at", 0)
    stale = state.get("summary", {}).get("version") != SUMMARY_VERSION or age > REFRESH_S
    if stale or (state.get("stalls_pending") and age > STALL_REFRESH_S):
        _prune(now)
        state["summary"] = _summarise(now)
        state["summary_at"] = now
        state["stalls_pending"] = False
        changed = True
    if changed:
        _save_state(state)
    return state["summary"]


# ---------- internals ----------

def _field(value, fmt):
    return "" if value is None else fmt % value


def _delay(sample):
    """Seconds of delay at this sample, or None if nothing tells."""
    if sample["delay"] is not None:
        return sample["delay"]
    if sample["gap"] is not None:
        return max(0.0, sample["gap"] - OLD_SAMPLE_S)
    return None


def _day_file(ts):
    return os.path.join(DATA_DIR, "load-%s.csv" % time.strftime("%Y-%m-%d", time.localtime(ts)))


def _load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(state):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = "%s.%d.tmp" % (STATE_FILE, os.getpid())
    with open(tmp, "w") as f:
        json.dump(state, f, separators=(",", ":"))
    os.replace(tmp, STATE_FILE)


def _import_stalls(state, now):
    """Copy stalls newer than the cursor into STALLS_FILE. Returns whether `state` changed."""
    try:
        mtime = os.path.getmtime(STALL_LOG)
    except OSError:
        return False
    if mtime == state.get("stall_log_mtime"):
        return False
    state["stall_log_mtime"] = mtime
    cursor = state.setdefault("stall_cursor", now)  # older stalls have no load data to match
    rows = []
    with open(STALL_LOG) as f:
        for line in f:
            try:
                entry = json.loads(line)
                t = datetime.datetime.strptime(entry["time"], "%Y-%m-%dT%H:%M:%S.%fZ") \
                    .replace(tzinfo=datetime.timezone.utc).timestamp()
                delay_ms = int(entry["delayMaxMs"])
            except (ValueError, KeyError, TypeError):
                continue
            if t > cursor:
                rows.append((t, delay_ms))
    if rows:
        with open(STALLS_FILE, "a") as f:
            f.writelines("%.3f,%d\n" % row for row in rows)
        state["stall_cursor"] = max(t for t, _ in rows)
        state["stalls_pending"] = True
    return True


def _read_csv(paths, since, width=2):
    """Rows at or after `since` as tuples of `width` floats, sorted by time. Missing or empty fields are None."""
    rows = []
    for path in paths:
        try:
            with open(path) as f:
                for line in f:
                    parts = line.rstrip("\n").split(",")
                    try:
                        t = float(parts[0])
                        if t < since:
                            continue
                        values = [float(part) if part else None for part in parts[1:width]]
                    except ValueError:
                        continue
                    rows.append((t, *values, *([None] * (width - 1 - len(values)))))
        except OSError:
            continue
    rows.sort(key=lambda row: row[0])
    return rows


def _intervals(samples):
    """Give each sample the interval that ended at it.

    weight  awake seconds the sample stands for
    span    seconds before the sample in which a freeze still belongs to it
    """
    previous_t = None
    for sample in samples:
        wall = None if previous_t is None else sample["t"] - previous_t
        if sample["gap"] is not None and wall is not None:
            # The gap is measured on a clock that stops during sleep, so it is the real waiting
            # time however long it is, and T3 cannot freeze while the Mac sleeps.
            # Sample times are whole seconds, hence the tolerance before distrusting the gap.
            sample["weight"] = sample["gap"] if sample["gap"] <= wall + 2 else wall
            sample["span"] = wall
        elif wall is not None and wall <= SAMPLE_GAP_S:
            sample["weight"], sample["span"] = wall, wall
        else:
            sample["weight"], sample["span"] = DEFAULT_WEIGHT_S, SAMPLE_GAP_S
        previous_t = sample["t"]


def _sample_for(samples, times, t):
    """The sample whose interval contains a freeze at `t`, else the nearest one within SAMPLE_GAP_S."""
    i = bisect.bisect_left(times, t)
    if i < len(samples) and times[i] - t <= samples[i]["span"]:
        return samples[i]
    near = [j for j in (i - 1, i) if 0 <= j < len(samples) and abs(times[j] - t) <= SAMPLE_GAP_S]
    return samples[min(near, key=lambda j: abs(times[j] - t))] if near else None


def _awake_stalls(samples, stalls):
    """The stalls as (time, awake ms), without the stretches between two samples in which the Mac slept. One
    that ended with no sample near it is left out: the Mac was asleep, or nothing was recorded to tell."""
    times = [sample["t"] for sample in samples]
    out = []
    for t, delay_ms in stalls:
        if _sample_for(samples, times, t) is None:
            continue
        start, asleep = t - delay_ms / 1000, 0.0
        i = max(1, bisect.bisect_right(times, start))
        while i < len(samples) and times[i - 1] < t:
            nap = times[i] - times[i - 1] - samples[i]["weight"]
            if nap > 2:                                    # sample times are whole seconds: less is rounding
                asleep += min(times[i], t) - max(times[i - 1], start)
            i += 1
        awake_ms = delay_ms - 1000 * asleep
        if awake_ms >= STALL_MIN_MS:
            out.append((t, awake_ms))
    return out


def _asleep(times):
    """[start, end] of each stretch between two of the `times` in which nothing was recorded."""
    return [[before, after] for before, after in zip(times, times[1:]) if after - before > ASLEEP_S]


def up_to_now(timeline, samples):
    """The summary's 48-hour `timeline` carried on to the newest of the monitor's `samples`, so that the chart
    ends at the reading the other cards show: the summary itself is up to REFRESH_S old."""
    newer = [sample for sample in samples if sample["t"] > timeline["end"]]
    if not newer:
        return timeline
    start, end = newer[-1]["t"] - TIMELINE_S, newer[-1]["t"]
    first = start - start % TIMELINE_BUCKET_S
    past = int((first - timeline["first_bucket"]) // TIMELINE_BUCKET_S)
    count = int((end - first) // TIMELINE_BUCKET_S) + 1
    out = dict(timeline, start=start, end=end, first_bucket=first,
               freezes=[freeze for freeze in timeline["freezes"] if freeze[0] >= start],
               asleep=[stretch for stretch in timeline["asleep"] + _asleep([timeline["end"]] + [sample["t"] for sample in newer]) if stretch[1] > start])
    for name, empty in (("peaks", None), ("power", None), ("power_peaks", None), ("power_counts", 0), ("battery", None)):
        out[name] = (timeline[name][past:] + [empty] * count)[:count]
    for sample in newer:
        i = int((sample["t"] - first) // TIMELINE_BUCKET_S)
        for name, value, pick in (("peaks", sample["load"], max), ("power_peaks", sample.get("mw"), max), ("battery", sample.get("bp"), min)):
            if value is not None:
                out[name][i] = value if out[name][i] is None else pick(out[name][i], value)
        if sample.get("mw") is not None:
            out["power"][i], out["power_counts"][i] = _with(out["power"][i], out["power_counts"][i], sample["mw"])
            out["power_mean"], out["power_count"] = _with(out["power_mean"], out["power_count"], sample["mw"])
    return out


def _with(mean, count, value):
    """The (mean, count) of `count` values once `value` joins them."""
    return ((mean or 0) * count + value) / (count + 1), count + 1


def _timeline(samples, stalls, now, span=TIMELINE_S):
    """The last `span` seconds per clock-aligned bucket and per clock minute (None where nothing was
    recorded): the highest load, the worst delay (per minute only), the whole Mac's average and highest watts,
    and the battery's lowest level; the stretches with no reading as [start, end]; and every T3 freeze as
    [time, seconds]."""
    start = now - span
    first = start - start % TIMELINE_BUCKET_S
    first_minute = start - start % 60
    buckets, minutes = (int((now - first) // TIMELINE_BUCKET_S) + 1), (int((now - first_minute) // 60) + 1)
    peaks, power_peaks, levels = [None] * buckets, [None] * buckets, [None] * buckets
    minute_peaks, minute_delays, minute_power_peaks, minute_levels = [None] * minutes, [None] * minutes, [None] * minutes, [None] * minutes
    power_sums, minute_power_sums = [[0.0, 0] for _ in range(buckets)], [[0.0, 0] for _ in range(minutes)]
    for sample in samples:
        if not start <= sample["t"] <= now:
            continue
        bucket, minute = int((sample["t"] - first) // TIMELINE_BUCKET_S), int((sample["t"] - first_minute) // 60)
        for value, values, i, pick in ((sample["load"], peaks, bucket, max), (sample["load"], minute_peaks, minute, max),
                                       (_delay(sample), minute_delays, minute, max),
                                       (sample["power"], power_peaks, bucket, max), (sample["power"], minute_power_peaks, minute, max),
                                       (sample["battery"], levels, bucket, min), (sample["battery"], minute_levels, minute, min)):
            if value is not None:
                values[i] = value if values[i] is None else pick(values[i], value)
        if sample["power"] is not None:
            for sums in (power_sums[bucket], minute_power_sums[minute]):
                sums[0] += sample["power"]
                sums[1] += 1
    powered = [sample for sample in samples if sample["power"] is not None and start <= sample["t"] <= now]
    tidy = lambda values: [None if v is None else round(v, 1 if v < 10 else None) for v in values]  # noqa: E731
    mean = lambda sums: [round(total / count, 1) if count else None for total, count in sums]  # noqa: E731
    return {"start": start, "end": now, "first_bucket": first, "bucket_s": TIMELINE_BUCKET_S,
            "peaks": peaks, "power": mean(power_sums), "power_peaks": tidy(power_peaks), "battery": levels,
            "power_counts": [count for _, count in power_sums],
            "first_minute": first_minute, "minutes": tidy(minute_peaks), "minute_delays": tidy(minute_delays),
            "minute_power": mean(minute_power_sums), "minute_power_peaks": tidy(minute_power_peaks),
            "minute_power_counts": [count for _, count in minute_power_sums], "minute_battery": minute_levels,
            "power_mean": round(sum(sample["power"] for sample in powered) / len(powered), 1) if powered else None,
            "power_count": len(powered),
            "asleep": [stretch for stretch in _asleep([sample["t"] for sample in samples]) if stretch[1] > start],
            "freezes": [[t, delay_ms / 1000] for t, delay_ms in stalls if start <= t <= now]}


def _conditions(samples, stalls):
    """Hours spent under each slow-down condition and the T3 freezes that fell in them.

    Conditions need the columns added on 2026-11-25; earlier rows are left out.
    """
    samples = [sample for sample in samples if any(sample[column] is not None for column in COLUMNS[2:])]
    if not samples:
        return None
    names = [name for name, _ in CONDITIONS] + [NO_CONDITION]
    seconds = dict.fromkeys(names, 0.0)
    freezes = dict.fromkeys(names, 0)
    for sample in samples:
        sample["conditions"] = [name for name, test in CONDITIONS if test(sample)] or [NO_CONDITION]
        for name in sample["conditions"]:
            seconds[name] += sample["weight"]
    times = [sample["t"] for sample in samples]
    unmatched = matched = 0
    for t, _ in stalls:
        if t < times[0] - SAMPLE_GAP_S:
            continue
        sample = _sample_for(samples, times, t)
        if sample is None:
            unmatched += 1
            continue
        matched += 1
        for name in sample["conditions"]:
            freezes[name] += 1
    return {"rows": [{"name": name, "hours": seconds[name] / 3600, "freezes": freezes[name]} for name in names],
            "since": samples[0]["t"], "hours": sum(sample["weight"] for sample in samples) / 3600,
            "freezes": matched, "unmatched": unmatched}


def _summarise(now):
    since = now - REPORT_DAYS * 86400
    paths = sorted(glob.glob(os.path.join(DATA_DIR, "load-*.csv")))
    samples = [dict(zip(COLUMNS, row)) for row in _read_csv(paths, since, len(COLUMNS))]
    _intervals(samples)
    stalls = _awake_stalls(samples, _read_csv([STALLS_FILE], since))
    page = _timeline(samples, stalls, now, REPORT_DAYS * 86400)
    page = {key: page[key] for key in ("end", "first_minute", "minutes", "minute_delays", "minute_power", "minute_power_counts",
                                       "minute_power_peaks", "minute_battery", "asleep", "freezes")}
    return {"version": SUMMARY_VERSION, "computed_at": now, "timeline": _timeline(samples, stalls, now),
            "page": page, "conditions": _conditions(samples, stalls)}


def _prune(now):
    cutoff = time.strftime("%Y-%m-%d", time.localtime(now - KEEP_DAYS * 86400))
    for path in glob.glob(os.path.join(DATA_DIR, "load-*.csv")):
        if os.path.basename(path)[5:15] < cutoff:
            os.remove(path)
    stalls = _read_csv([STALLS_FILE], now - KEEP_DAYS * 86400)
    if os.path.exists(STALLS_FILE):
        tmp = "%s.%d.tmp" % (STALLS_FILE, os.getpid())
        with open(tmp, "w") as f:
            f.writelines("%.3f,%d\n" % (t, d) for t, d in stalls)
        os.replace(tmp, STALLS_FILE)
