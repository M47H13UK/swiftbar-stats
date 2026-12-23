"""What the dropdown says: its cards, from one reading (Monitor.reading).

lines(reading)     the cards as SwiftBar lines, a section per card: how the Mac is doing and the job behind
                   it, the CPU and GPU, the jobs using the CPU, the last 48 hours, the battery, RAM and disk.
drawers(reading)   the drawings in those cards (lib/panels.py), for cards.assemble.

A colour means something needs a look: a figure that is fine is written in the text colour, and red is kept
for what you feel or are about to.
"""

import math
import os

import bars
import cards
import chart
import core_chart
import panels
import pill
import pressure_history as history
from figures import (BATTERY_ORANGE, BATTERY_RED, DELAY_ORANGE_S, DELAY_RED_S, DISK_SHOW_GB, GREEN, ORANGE,
                     PASS_THROUGH_W, RED, YELLOW, battery_color, battery_drains, disk_color, fmt_gb, fmt_hours, fmt_load,
                     fmt_memory, fmt_minutes, fmt_rate, fmt_seconds, fmt_watts, load_color, mac_watts_shown, minutes_left,
                     rgb, swap_rate)

GRAPH_WINDOW_S = 600     # span of the 10-minute graphs
GRAPH_CHARS = 30         # one character per 20 s
SWAP_WINDOW_S = 60       # swap activity is averaged over the last minute
SWAP_SHOW_MB_S = 0.05    # less than this counts as no swapping
JOBS = 4                 # rows in the "Using the CPU" card
BIG_JOB_CORES = 0.5      # the top card names a job that uses at least this much
HELD_BACK_SHARE = 0.75   # busy fast cores under this share of their top speed: heat or the power limit holds them back
CONDITION_MIN_HOURS = 0.25
CHART_PAGE = os.path.join(history.DATA_DIR, "chart.html")   # the timeline with a pointer readout
CHART_PAGE_SIZE = (640, 476)   # pt: wide enough for one bar per 5 minutes over 48 hours; load above power

BLOCKS = "▁▂▃▄▅▆▇█"
TEXT = "color=#1d1d1f,#f2f2f7"     # set explicitly: lines without an action render greyed out
MUTED = "color=#6e6e73,#98989d"
ACTIVITY_MONITOR = "bash=/usr/bin/open param1=-b param2=com.apple.ActivityMonitor terminal=false"
MEMORY_LEVELS = {1: ("normal", GREEN), 2: ("warning", YELLOW), 4: ("critical", RED)}

# What each card's ⓘ explains: SwiftBar shows the text while the pointer rests on the card. A line or two
# on what the figure is, then short bullets. macOS sizes a tooltip by its length and wraps longer lines,
# so every line stays within TIP_LINE_MAX characters.
TIP_LINE_MAX = 40
STATUS_TIP = """What the numbers add up to, the worst
first: late, low battery, short of
memory, hot, busy, or fine.

• Late: a click waits 1 s or more
• Under it: the job using the most CPU"""
CPU_TIP = """CPU load: tasks that want a core, over
the last minute; past %d, the rest wait.

• Columns: how busy each core is now
• Speed: the fast cores · orange: busy
  but held back, by heat or power
• Graph: 10 minutes, full height 100%%"""
JOBS_TIP = """The jobs using the most CPU right now,
with the branch each one works in.

• Bar: its share of all the cores
• GB, MB: the memory it holds
• Click to open Activity Monitor"""
DAYS_TIP = """Last 48 hours. Click for a larger chart
you can scroll back %d days.

• Load: above the dashed line, tasks
  wait for a core
• Power: average · faint: the highest
• Grey: asleep or off · ▼ T3 froze""" % history.REPORT_DAYS
FREEZES_TIP = """Which slow-down makes T3 freeze.

• Bar: freezes per hour while it lasted
• Calm: none of the slow-downs
• Longer bar than calm: that one hurts"""
BATTERY_TIP = """The battery's level, and where the
charger's power goes.

• Time left: at the last 10 minutes' use
• Orange from %d%% · red from %d%%""" % (BATTERY_ORANGE, BATTERY_RED)
RAM_TIP = """RAM pressure: how hard macOS works
to find free memory.

• Green normal · yellow · red critical
• Swapping: memory moved to the SSD and
  back; it slows the Mac
• Disk: free space · menu bar < %d GB""" % DISK_SHOW_GB


# ---------- what the readings add up to ----------

def status(reading):
    """(headline, colour) of the top card: the worst thing first."""
    samples, cores, battery, memory = reading["samples"], reading["cores"], reading["battery"], reading["memory"]
    load, delay, heat = samples[-1]["load"], reading["delay"], reading["heat"]
    if delay >= DELAY_ORANGE_S:
        return "Running late · a click waits %s" % fmt_seconds(delay), ORANGE if delay < DELAY_RED_S else RED
    if battery and battery["percent"] <= BATTERY_ORANGE and battery_drains(battery, samples):
        return battery_heading(battery, samples), battery_color(battery["percent"])
    if memory and memory["level"] >= 2:
        return "Short of memory · RAM pressure %d%%" % memory["pressure"], ORANGE if memory["level"] == 2 else RED
    if heat is not None and heat >= 2:
        return "Hot · macOS is slowing the CPU", ORANGE if heat == 2 else RED
    waiting = tasks_waiting(load, cores)
    if waiting:
        return ("Fully busy, still on time · %d task%s for a core" % (waiting, " waits" if waiting == 1 else "s wait"),
                GREEN if load_color(load, cores) == GREEN else ORANGE)
    return "Running well · nothing waits", GREEN


def tasks_waiting(load, cores):
    """The load past the cores, from the load as written, so that the two add up on the card."""
    return max(0, round(load) - cores)


def speed(reading):
    """(GHz, top GHz, busy) of the fastest cores, their busiest cluster; None without powermetrics."""
    clusters = [cluster for cluster in reading["clusters"] or [] if cluster["max"]]
    if not clusters:
        return None
    top = max(cluster["max"] for cluster in clusters)
    fast = min((cluster for cluster in clusters if cluster["max"] == top), key=lambda cluster: cluster["idle"])
    return fast["mhz"] / 1000, top / 1000, fast["idle"] < 0.5


def battery_heading(battery, samples):
    """The battery while it empties: its level, and on battery how long it lasts."""
    left = None if battery["plugged"] else minutes_left(battery, samples)
    return "Battery %d%%%s" % (battery["percent"], "" if left is None else " · about %s left" % fmt_minutes(left))


# ---------- the cards ----------

def lines(reading):
    """The dropdown as SwiftBar lines, with "---" between the cards."""
    sections = [status_lines(reading), cpu_lines(reading), jobs_lines(reading), days_lines(reading), battery_lines(reading), ram_lines(reading)]
    out = []
    for section in sections:
        if section:
            out += (["---"] if out else []) + section
    return out


def status_lines(reading):
    samples, jobs = reading["samples"], reading["jobs"]
    headline, colour = status(reading)
    out = ["%s | color=%s size=13%s" % (headline, colour, tip(STATUS_TIP))]
    if jobs and jobs[0].percent / 100 >= BIG_JOB_CORES:
        name = " · ".join(part for part in (jobs[0].name, jobs[0].place) if part)
        out.append("Busiest job: %s · %.1f cores | size=12 %s" % (clean(name), jobs[0].percent / 100, TEXT))
    elif jobs is not None:
        out.append("Nothing big is running | size=12 %s" % TEXT)
    if reading["delay"] >= DELAY_ORANGE_S:
        top = max(DELAY_RED_S, max(s["delay"] for s in samples))
        out.append("%s | font=Menlo size=12 trim=false color=%s" % (sparkline(samples, "delay", samples[-1]["t"], top), colour))
    return out


def cpu_lines(reading):
    latest, cores = reading["samples"][-1], reading["cores"]
    waiting = tasks_waiting(latest["load"], cores)
    heading = "CPU load %s of %d cores · %s%s | %s size=13%s" % (
        fmt_load(latest["load"]), cores, "%d waiting" % waiting if waiting else "none waiting",
        "" if latest.get("cw") is None else " · " + fmt_watts(latest["cw"]), TEXT, tip(CPU_TIP % cores))
    columns = [drawing_line("@cpu", panels.cpu_size())] if reading["busy"] else []
    return [heading] + columns + [drawing_line("@use", panels.use_size())]


def jobs_lines(reading):
    jobs = (reading["jobs"] or [])[:JOBS]
    return jobs and ["Using the CPU | size=13 %s%s %s" % (TEXT, tip(JOBS_TIP), ACTIVITY_MONITOR), drawing_line("@jobs", panels.jobs_size(jobs))]


def days_lines(reading):
    """The last 48 hours, then, when T3 froze, a submenu of what makes it freeze (freeze_card, drawn by the
    drawing thread as `freeze_image`)."""
    timeline, conditions = reading["timeline"], reading["conditions"]
    if reading["error"]:
        return ["History unavailable: %s | size=11 %s" % (clean(reading["error"]), MUTED)]
    if timeline is None:
        return ["Last 48 hours · loading… | size=13 %s%s" % (MUTED, tip(DAYS_TIP))]
    freezes = len(timeline["freezes"])
    froze = " · T3 froze %d time%s" % (freezes, "" if freezes == 1 else "s") if freezes else ""
    out = ["Last 48 hours%s | size=13 %s%s" % (froze, TEXT, tip(DAYS_TIP)),
           drawing_line("@days", (chart.WIDTH, panels.days_height(timeline)), chart_link())]
    if conditions and conditions["freezes"]:
        out.append("What makes T3 freeze · last %d days | %s%s" % (history.REPORT_DAYS, TEXT, tip(FREEZES_TIP)))
        if reading["freeze_image"]:
            out.append("--| image=%s width=%d height=%d%s" % (reading["freeze_image"] + (tip(FREEZES_TIP),)))
        else:
            out += ["--" + line for line in freeze_card(conditions)[0] if not line.startswith("| image=")]
        out.append("--Open data folder | href=file://%s/" % history.DATA_DIR.replace(" ", "%20"))
    return out


def battery_lines(reading):
    """The battery's level as a bar, and one sentence on where the power comes from and goes. The battery's
    own watts (positive into it) tell the states apart: the SMC's charger and whole-Mac watts are read at
    different instants, and their difference swung between -7 and +9 W while the battery took a steady 5.7 W
    (2026-12-06). Nothing on a Mac without a battery."""
    battery, samples = reading["battery"], reading["samples"]
    if not battery:
        return []
    percent, flow, watts = battery["percent"], battery["battery_w"], samples[-1]["w"]
    mac = mac_watts_shown(watts, battery, samples[-1]["mw"])
    colour, note = TEXT, None
    if not battery["plugged"]:
        head = battery_heading(battery, samples)
        used = [s["mw"] for s in samples if s.get("mw") is not None]
        if mac is not None:
            note = "Mac uses %s now · %s on average over 10 min" % (fmt_watts(mac), fmt_watts(sum(used) / len(used)))
    else:
        if watts is not None:
            note = "Charger gives %s%s" % (fmt_watts(watts), " of its %d W" % battery["rating"] if battery["rating"] else "")
        if flow is None or watts is None:
            head = "Battery %d%% · plugged in" % percent
        elif flow >= PASS_THROUGH_W:
            head = "Battery %d%% · charging" % percent
            note += ": %s run the Mac, %s charge the battery" % (fmt_watts(mac), fmt_watts(flow)) if mac > 0 else ": all of it charges the battery"
        elif flow <= -PASS_THROUGH_W:
            drains = battery_drains(battery, samples)
            head = "Battery %d%% · %s" % (percent, "draining, charger too weak" if drains else "plugged in, not charging")
            colour = "color=%s" % ORANGE if drains else TEXT
            note = "Mac uses %s: %s from the charger, %s from the battery" % (fmt_watts(mac), fmt_watts(watts), fmt_watts(-flow))
        else:
            head = "Battery %d%% · plugged in, %s" % (percent, "full" if battery["full"] or percent >= 100 else "not charging")
            note += ": all of it runs the Mac"
    if percent <= BATTERY_ORANGE and battery_drains(battery, samples):
        colour = "color=%s" % battery_color(percent)
    return ["%s | %s size=13%s" % (head, colour, tip(BATTERY_TIP)), drawing_line("@battery", panels.battery_size())] + (
        ["%s | size=12 %s" % (note, TEXT)] if note else [])


def ram_lines(reading):
    """RAM pressure, with the free disk space beside its heading."""
    samples, memory = reading["samples"], reading["memory"]
    disk = disk_heading(reading["disk"])
    if memory is None:
        return ["RAM pressure unavailable | %s size=13%s" % (MUTED, tip(RAM_TIP))] + disk
    name, colour = MEMORY_LEVELS.get(memory["level"], ("unknown", ORANGE))
    swapping = swap_rate(samples, SWAP_WINDOW_S) or 0
    return ["RAM pressure %d%% · %s | %s size=13%s" % (memory["pressure"], name, TEXT if memory["level"] == 1 else "color=" + colour, tip(RAM_TIP))] + disk + [
        "%s | font=Menlo size=12 trim=false color=%s" % (sparkline(samples, "mem", samples[-1]["t"], 100), colour),
        "Last 10 min · highest %d%% · %s | size=11 %s" % (
            max([s["mem"] for s in samples if s.get("mem") is not None], default=memory["pressure"]),
            "swapping %s" % fmt_rate(swapping) if swapping >= SWAP_SHOW_MB_S else "no swapping", MUTED)]


def disk_text(disk):
    """("Disk 551 GB free", its colour, None while there is enough), or None before a reading."""
    return None if disk is None else ("Disk %s free" % fmt_gb(disk[0]), None if disk[0] >= DISK_SHOW_GB else rgb(disk_color(disk[0])))


def disk_heading(disk):
    """The drawing line that puts disk_text beside the RAM heading, in the heading's font; [] without it."""
    atlas, text = pill.load_atlas(), disk_text(disk)
    if atlas is None or text is None:
        return []
    font = atlas["head"]
    return [drawing_line("@disk", (math.ceil(cards._width(text[0], font) / cards.SCALE), font["height"] // cards.SCALE), " beside=true")]


# ---------- the drawings ----------

def drawers(reading):
    """{name: (key, draw(view, dark))} for the drawings in the cards; a key changes when the drawing does."""
    fonts, cores = pill.load_atlas(), reading["cores"]
    out = {}

    if reading["busy"]:
        columns, facts = panels.column_groups(reading["groups"], reading["busy"], fonts["small"]), cpu_facts(reading)
        out["@cpu"] = ((repr(columns), repr(facts)), lambda view, dark: panels.draw_cpu(view, columns, facts, fonts, dark))

    points, legend = use_points(reading["samples"]), use_legend(reading)
    out["@use"] = ((repr(points), repr(legend)), lambda view, dark: panels.draw_use(view, points, GRAPH_WINDOW_S, legend, fonts, dark))

    jobs = [(cards._known(job.name, fonts["text"]), cards._known(job.place or "", fonts["note"]), job.percent / 100 / cores,
             "%.1f cores · %s" % (job.percent / 100, fmt_memory(job.rss))) for job in (reading["jobs"] or [])[:JOBS]]
    out["@jobs"] = ((repr(jobs),), lambda view, dark: panels.draw_jobs(view, jobs, fonts, dark))

    timeline = reading["timeline"]
    if timeline:
        captions = days_captions(reading)
        out["@days"] = ((repr(timeline), repr(captions)), lambda view, dark: panels.draw_days(
            view, timeline, captions, cores, lambda load: rgb(load_color(load, cores)), lambda level: rgb(battery_color(level)), fonts, dark))

    if reading["battery"]:
        percent = reading["battery"]["percent"]
        out["@battery"] = ((percent,), lambda view, dark: panels.draw_battery(view, percent, rgb(battery_color(percent)), dark))

    disk = disk_text(reading["disk"])
    if disk:
        out["@disk"] = (disk, lambda view, dark: view.text(0, 0, disk[0], disk[1] or core_chart.INK[dark]))
    return out


def cpu_facts(reading):
    """What stands beside the core columns, as (label, value, colour or None)."""
    facts, pace, fans = [], speed(reading), reading["fans"]
    if pace:
        ghz, top, busy = pace
        text = "%.1f of %.1f GHz%s" % (ghz, top, "" if busy else " · idle") if ghz >= 0.05 else "idle · up to %.1f GHz" % top
        facts.append(("Speed", text, rgb(ORANGE) if busy and ghz / top < HELD_BACK_SHARE else None))
    if reading["temp"] is not None:
        facts.append(("Temperature", "%d °C" % round(reading["temp"]), None))
    if fans is not None:
        facts.append(("Fans", "%d%% of top speed" % round(100 * max(rpm / top for rpm, top in fans)) if fans else "none", None))
    return facts


def use_points(samples):
    """(x from 0 at the graph window's start to 1 at the latest reading, CPU %, GPU %) per reading in the window."""
    now = samples[-1]["t"]
    return [(1 - (now - s["t"]) / GRAPH_WINDOW_S, s.get("cpu"), s.get("gpu")) for s in samples if now - s["t"] <= GRAPH_WINDOW_S]


def use_legend(reading):
    """Under the 10-minute graph, as (text, colour or None). The CPU's figure is the mean of the columns over
    it; its watts stand in the card's heading."""
    latest, busy = reading["samples"][-1], reading["busy"]
    legend = [("CPU %d%%" % round(sum(busy) / len(busy)), panels.CPU_COLOR)] if busy else []
    if latest.get("gpu") is not None:
        legend.append(("GPU %d%%%s" % (latest["gpu"], "" if latest.get("gw") is None else " · " + fmt_watts(latest["gw"])), panels.GPU_COLOR))
    return legend + [("last 10 min · top 100%", None)]


def days_captions(reading):
    """A title per plot of the 48-hour chart that the timeline has values for: now, and the extremes."""
    timeline, latest = reading["timeline"], reading["samples"][-1]
    known = lambda name: [value for value in timeline[name] if value is not None]  # noqa: E731
    captions = {"load": "Load · now %s · highest %s" % (fmt_load(latest["load"]), fmt_load(max(known("peaks") + [latest["load"]])))}
    if timeline["power_mean"] is not None:
        mac = mac_watts_shown(latest["w"], reading["battery"], latest["mw"])
        captions["power"] = "Power%s · average %s · highest %s" % ("" if mac is None else " · now %s" % fmt_watts(mac), fmt_watts(timeline["power_mean"]),
                                                                   fmt_watts(max(known("power_peaks") + ([] if mac is None else [mac]))))
    if known("battery"):
        now = latest["bp"] if latest.get("bp") is not None else known("battery")[-1]
        captions["battery"] = "Battery · now %d%% · lowest %d%%" % (now, min(known("battery") + [now]))
    return captions


# ---------- SwiftBar lines ----------

def tip(text):
    """A tooltip parameter: SwiftBar shows `text` while the pointer rests on the line, which for a card is
    the whole card (cards.py draws an ⓘ on it). SwiftBar turns the two characters \\n into a line break."""
    return ' tooltip="%s"' % text.replace('"', "'").replace("\n", "\\n")


def drawing_line(name, size, extra=""):
    """A line that a card draws as the drawing `name` (see cards.py), `size` = (width, height) in pt."""
    return "| image=%s width=%d height=%d%s" % ((name,) + tuple(size) + (extra,))


def clean(text):
    return text.replace("|", "¦")  # "|" separates title from parameters in SwiftBar


def sparkline(samples, key, now, top):
    """Max per time bucket over GRAPH_WINDOW_S, full block = top. Blank = no data (asleep, not yet sampled)."""
    width = GRAPH_WINDOW_S / GRAPH_CHARS
    buckets = [None] * GRAPH_CHARS
    for s in samples:
        v = s.get(key)
        age = now - s["t"]
        if v is None or not 0 <= age < GRAPH_WINDOW_S:
            continue
        i = GRAPH_CHARS - 1 - int(age // width)
        buckets[i] = v if buckets[i] is None else max(buckets[i], v)
    return "".join(" " if b is None else BLOCKS[min(7, round(b / top * 7))] for b in buckets)


def chart_link():
    """The click action of a chart's card: the larger charts with a pointer readout, in a web view."""
    return " href=file://%s webview=true webvieww=%d webviewh=%d" % ((CHART_PAGE.replace(" ", "%20"),) + CHART_PAGE_SIZE)


def lines_for_peer(lines):
    """The dropdown's lines, drawn as cards or not, as another Mac shows them: without the clicks that would act on that Mac
    (Activity Monitor, the data folder)."""
    return [line.replace(" " + ACTIVITY_MONITOR, "") for line in lines if not line.startswith("--Open data folder |")]


# ---------- what makes T3 freeze ----------

def freeze_card(conditions):
    """The card in the "What makes T3 freeze" submenu: (lines for cards.render, rows for bars.rows).

    One row per slow-down with enough time behind it (CONDITION_MIN_HOURS), worst first: a single freeze
    in a few minutes would otherwise top the list. Its bar is the freezes per hour while it lasted, its
    colour how that compares with calm time.
    """
    rows = [dict(row, rate=row["freezes"] / row["hours"] if row["hours"] >= CONDITION_MIN_HOURS else None)
            for row in conditions["rows"]]
    calm_row = next((row for row in rows if row["name"] == history.NO_CONDITION), None)
    calm = calm_row["rate"] if calm_row else None
    rated = sorted((row for row in rows if row["rate"] is not None), key=lambda row: (-row["rate"], -row["hours"]))
    top = max([row["rate"] for row in rated], default=0)

    def colour(row):
        if row is calm_row:
            return GREEN
        if calm:
            ratio = row["rate"] / calm
            return RED if ratio >= 10 else ORANGE if ratio >= 3 else GREEN
        return RED if row["rate"] >= 10 else ORANGE if row["rate"] >= 2 else GREEN

    def label(row):
        if not row["freezes"]:
            return "0 in %s" % fmt_hours(row["hours"])
        return "%d in %s · 1 every %s" % (row["freezes"], fmt_hours(row["hours"]), fmt_hours(row["hours"] / row["freezes"]))

    days, total = history.REPORT_DAYS, conditions.get("freezes", sum(row["freezes"] for row in rows))
    worst = rated[0] if rated and rated[0]["rate"] > 0 else None
    if total:
        lines = ["T3 froze %d time%s in %d days | color=%s size=13%s" % (
            total, "" if total == 1 else "s", days, colour(worst) if worst else GREEN, tip(FREEZES_TIP))]
        if worst is calm_row:
            lines.append("Most often when calm: no slow-down to blame | size=12 %s" % TEXT)
        elif worst and calm:
            ratio = worst["rate"] / calm
            lines.append("Most often with %s: %s as often as when calm | size=12 %s" % (
                lower(worst["name"]), "%.1f×" % ratio if ratio < 9.95 else "%d×" % round(ratio), TEXT))
        elif worst:
            lines.append("Most often with %s · never when calm | size=12 %s" % (lower(worst["name"]), TEXT))
    else:
        lines = ["T3 did not freeze in %d days | color=%s size=13%s" % (days, GREEN, tip(FREEZES_TIP))]
    if rated:
        lines.append(drawing_line("@freezes", (cards.WIDTH - 2 * cards.PAD_X, bars.rows_height(rated))))
    short = ["%s (%s)" % (lower(row["name"]), fmt_hours(row["hours"])) for row in rows if row["rate"] is None and row["hours"] * 60 >= 0.5]
    unseen = [lower(row["name"]) for row in rows if row["rate"] is None and row["hours"] * 60 < 0.5]
    notes = (["not long enough to judge: " + ", ".join(short)] if short else []) + (["not seen: " + ", ".join(unseen)] if unseen else [])
    if notes:
        text = " · ".join(notes)
        lines.append("%s | size=11 %s" % (text[0].upper() + text[1:], MUTED))
    lines.append("A freeze: T3's server stuck for 2 s or more · bar: freezes per hour | size=11 %s" % MUTED)
    return lines, [(row["name"], row["rate"] / top if top else 0, label(row), rgb(colour(row))) for row in rated]


def lower(name):
    """A row's name inside a sentence: "Delay 1 to 5 s" becomes "delay 1 to 5 s"; RAM and Mac keep their capitals."""
    return name if name.startswith(("RAM", "Mac")) else name[0].lower() + name[1:]
