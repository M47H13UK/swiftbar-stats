"""Figures as the menu bar and the dropdown write them: rounding, units, the colour each one takes, and the
few that are worked out from others. A figure shown in two places comes from one function here."""

import math

DELAY_ORANGE_S = 1       # from here the delay is written next to the load
DELAY_RED_S = 5          # T3 shows its own "froze" notice from 5 s
# Tasks per core. On the 18-core M5 Pro a load of 520 was still usable and 860 was not, so its colours change
# at 150 and 400; another Mac's change at the same number of tasks for each of its cores.
LOAD_GREEN_MAX = 150 / 18
LOAD_ORANGE_MAX = 400 / 18
CHARGER_MIN_W = 0.5      # below this the charger is unplugged or gives nothing: no watts in the menu bar
FLOW_NOISE_W = 20        # the charger's watts less the Mac's strayed up to 13 W from what the battery really took
PASS_THROUGH_W = 1.0     # less than this into or out of the battery while plugged in: the Mac runs on the charger alone
BATTERY_ORANGE, BATTERY_RED = 20, 10   # percent: from here down the menu bar shows the battery, where macOS warns too
# Free disk space, in decimal GB as Finder reports it. The menu bar shows it only under DISK_SHOW_GB:
# on the 2026 Air free space sat between 15 and 45 GB most days, and a 30 GB drop within an hour has
# happened, so 30 GB still warns about an hour before the 8 GB at which the owner's test runs refuse.
DISK_SHOW_GB = 30
DISK_RED_GB = 15

GREEN, YELLOW, ORANGE, RED = "#30d158", "#ffd60a", "#ff9f0a", "#ff453a"


def load_limits(cores):
    """The highest load still green, and still orange, on a Mac with `cores` cores."""
    return LOAD_GREEN_MAX * cores, LOAD_ORANGE_MAX * cores


def load_color(load, cores):
    green_max, orange_max = load_limits(cores)
    return GREEN if load <= green_max else ORANGE if load <= orange_max else RED


def battery_color(percent):
    return RED if percent <= BATTERY_RED else ORANGE if percent <= BATTERY_ORANGE else GREEN


def battery_drains(battery, samples):
    """Whether the battery empties: on battery, or plugged into a charger too weak to hold its level."""
    if not battery["plugged"]:
        return True
    level = battery["percent"]
    return level < max([s["bp"] for s in samples if s.get("bp") is not None], default=level)


def minutes_left(battery, samples):
    """Minutes the battery lasts at the last 10 minutes' use, or None when that is not known."""
    watts = [s["mw"] for s in samples if s.get("mw")]
    if not watts or not battery.get("wh"):
        return None
    return battery["wh"] / (sum(watts) / len(watts)) * 60


def fmt_minutes(minutes):
    """An estimate, so in steps of 5 minutes from a quarter of an hour: "12 min", "35 min", "2 h 10"."""
    minutes = int(minutes) // 5 * 5 if minutes >= 15 else int(minutes)
    if minutes < 60:
        return "%d min" % minutes
    return "%d h" % (minutes // 60) + (" %02d" % (minutes % 60) if minutes % 60 else "")


def fmt_memory(size):
    """Bytes a program holds: "5.3 GB", "120 MB"."""
    return "%.1f GB" % (size / 1e9) if size >= 0.95e9 else "%d MB" % round(size / 1e6)


def mac_watts(system_w, charger_w, battery):
    """Watts the whole Mac draws: the SMC's own reading, else the charger's watts less what charges the
    battery, or on battery the battery's watts alone. None when that is not known, never a guess."""
    if system_w is not None:
        return system_w
    battery = battery or {}
    flow = battery.get("battery_w")
    if flow is None:
        return None
    if battery.get("plugged"):
        return None if charger_w is None else max(0.0, charger_w - flow)
    return max(0.0, -flow)


def battery_flow(battery_w, charger_w, system_w):
    """Watts into the battery. Its own figure is steady but up to a minute old, so for a moment after the
    charger goes in or out it still tells the state before: then the charger's watts less the Mac's stand in."""
    if charger_w is None or system_w is None:
        return battery_w
    live = charger_w - system_w
    return live if battery_w is None or abs(live - battery_w) > FLOW_NOISE_W else battery_w


def swap_rate(samples, window_s):
    """MB per second swapped in or out, from the oldest sample within `window_s` awake seconds to the newest."""
    newest = samples[-1]
    if newest.get("up") is None or newest.get("sw") is None:
        return None
    for sample in samples[:-1]:
        if sample.get("up") is None or sample.get("sw") is None:
            continue
        elapsed = newest["up"] - sample["up"]
        if 0 < elapsed <= window_s:
            moved = newest["sw"] - sample["sw"]
            return moved / elapsed / 1e6 if moved >= 0 else None
    return None


def delay_color(delay):
    return GREEN if delay < DELAY_ORANGE_S else ORANGE if delay < DELAY_RED_S else RED


def disk_color(free_gb):
    return GREEN if free_gb >= DISK_SHOW_GB else ORANGE if free_gb >= DISK_RED_GB else RED


def rounded_watts(watts):
    """`watts` as fmt_watts writes them, so that figures worked out from others add up as written."""
    return round(watts, 1) if abs(watts) < 9.95 else round(watts)


def fmt_watts(watts):
    return "%.1f W" % watts if watts < 9.95 else "%d W" % round(watts)


def fmt_load(value):
    return "%.1f" % value if value < 10 else "%d" % round(value)


def fmt_delay(seconds):
    """The delay for the menu bar, rounded down: every second up to 10 s, then every 5 s, then minutes.
    The coarser steps keep a long freeze from sending SwiftBar a new menu every second."""
    if seconds < 10:
        return "%ds" % seconds
    if seconds < 60:
        return "%ds" % (seconds // 5 * 5)
    return "%dm" % (seconds // 60)


def fmt_gb(value):
    """Disk space rounded down, so the menu bar never shows more than is free: "9.9 GB", "29 GB", "1.9 TB"."""
    if value >= 1000:
        return "%.1f TB" % (math.floor(value / 100) / 10)
    if value < 10:
        return "%.1f GB" % (math.floor(value * 10) / 10)
    return "%d GB" % value


def fmt_seconds(seconds):
    return "%.1f s" % seconds if seconds < 9.95 else "%d s" % round(seconds)


def fmt_rate(mb_per_s):
    return "%.1f MB/s" % mb_per_s if mb_per_s < 10 else "%d MB/s" % round(mb_per_s)


def mac_watts_shown(watts, battery, mac_w):
    """The Mac's own watts as the dropdown writes them, in the charger card and in the power line alike, so
    that they add up with the charger's: what the charger gives less what charges the battery (plus what
    the battery adds). The SMC's whole-Mac reading (`mac_w`) is taken at another instant than its charger
    reading, up to 9 W apart, so it counts only on battery, or while the battery's flow is unknown."""
    flow = (battery or {}).get("battery_w")
    if watts is None or watts < CHARGER_MIN_W or flow is None:
        return mac_w
    return max(0.0, rounded_watts(watts) - rounded_watts(flow)) if abs(flow) >= PASS_THROUGH_W else watts


def rgb(colour):
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def fmt_hours(hours):
    return "%d min" % round(hours * 60) if hours < 1 else "%.1f h" % hours if hours < 9.95 else "%d h" % round(hours)
