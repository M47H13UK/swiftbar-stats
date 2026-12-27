"""Checks for the pressure monitor with made-up data. Run: /usr/bin/python3 -I test_pressure.py

Nothing here touches the real history or the running monitor: the history module is pointed at a
temporary folder and the monitor under test writes into a list.
"""
import base64, json, os, plistlib, sqlite3, struct, subprocess, sys, tempfile, threading, time, types
LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib")   # this copy of the repo
sys.path.insert(0, LIB)
import cards
import chart
import core_chart
import cores
import dropdown
import figures
import panels
import peers
import pressure_history as h
import pressure_monitor as p
import supervisor
import tabs
import threads
import work

# ---- other Macs: never the real settings, selection or peer copies
peer_dir = tempfile.mkdtemp()
peers.CONFIG_FILE, peers.SELECT_DIR, peers.PEERS_DIR = peer_dir + "/peers.json", peer_dir + "/select", peer_dir + "/peers"
os.makedirs(peers.SELECT_DIR)

def check(name, got, want):
    ok = abs(got - want) < 0.005 if isinstance(want, float) else got == want
    print("%s %s%s" % ("PASS" if ok else "FAIL", name, "" if ok else "  got %r want %r" % (got, want)))
    return ok
results = []
def untip(line):
    """A SwiftBar line without its tooltip, which the checks of the line's text and colour leave aside."""
    return line.split(' tooltip="')[0] if isinstance(line, str) else [untip(item) for item in line]

# ---- history with made-up data in a temp folder
d = tempfile.mkdtemp()
h.DATA_DIR, h.STATE_FILE, h.STALLS_FILE, h.STALL_LOG = d, d + "/state.json", d + "/t3-stalls.csv", d + "/stalls.ndjson"
B = h.TIMELINE_BUCKET_S
now = float(int(time.time()) // B * B + 700)            # 700 s into a bucket
t0 = now - 4 * 3600 - 700                                # on a bucket boundary
def old_row(ts, load):
    with open(h._day_file(ts), "a") as f: f.write("%d,%.2f\n" % (ts, load))
A = t0
for i in range(720): old_row(A + i * 5, 80)                                  # 1 h, oldest rows: time and load only
BB = A + 3600 + 1800                                                         # after a 30 min sleep
for i in range(720): h.record(BB + i * 5, 500, gap=5.0, mem=70, level=2, swap=0.5, heat=1)   # rows without a delay column
C = BB + 3600 - 5 + 60                                                       # overloaded: one update a minute, so 55 s late
for i in range(10): h.record(C + i * 60, 900, gap=60.0, mem=85, level=4, swap=50, heat=2)
D = C + 540 + 3600                                                           # asleep for an hour, then calm, with the delay column
for i in range(120): h.record(D + i * 5, 3, gap=5.0, mem=40, level=1, swap=0, heat=0, delay=2.5 if i < 12 else 0.01, battery=50 - i // 12)
old_row(now - h.TIMELINE_S - 50, 999)                                        # just outside the 48 hours
iso = lambda ts: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".000Z"
def log(entries, mode="w"):
    with open(h.STALL_LOG, mode) as f:
        for ts, ms in entries: f.write(json.dumps({"time": iso(ts), "delayMaxMs": ms}) + "\n")
log([(A + 600, 2100), (BB + 600, 7000), (BB + 1200, 80000), (C + 90, 30000), (now - h.TIMELINE_S - 100, 3000)])
json.dump({"stall_cursor": now - h.TIMELINE_S - 1000}, open(h.STATE_FILE, "w"))
s = h.summary(now)

tl = s["timeline"]
bucket = lambda ts: int((ts - tl["first_bucket"]) // B)
minute = lambda ts: int((ts - tl["first_minute"]) // 60)
results += [check("timeline window", (tl["start"], tl["end"]), (now - h.TIMELINE_S, now)),
            check("buckets are clock-aligned", tl["first_bucket"] % B, 0.0),
            check("one bucket per 20 min up to now", [len(tl[name]) for name in ("peaks", "power", "power_peaks", "power_counts", "battery")], [bucket(now) + 1] * 5),
            check("peak in the old rows", tl["peaks"][bucket(A + 10)], 80.0),
            check("peak after the sleep", tl["peaks"][bucket(BB + 10)], 500.0),
            check("peak in the overload", tl["peaks"][bucket(C + 300)], 900.0),
            check("no reading while asleep", tl["peaks"][bucket(C + 540 + 1800)], None),
            check("nothing recorded 12 h ago", tl["peaks"][bucket(now - 12 * 3600)], None),
            check("row outside 48 h ignored", max(v for v in tl["peaks"] if v is not None), 900.0),
            check("freezes inside 48 h, with seconds", sorted(tl["freezes"]), [[A + 600, 2.1], [BB + 600, 7.0], [BB + 1200, 80.0], [C + 90, 30.0]]),
            check("one value per minute up to now", (tl["first_minute"] % 60, len(tl["minutes"]), len(tl["minute_delays"])), (0.0, minute(now) + 1, minute(now) + 1)),
            check("minute peak in the overload", tl["minutes"][minute(C + 60)], 900),
            check("minute with no reading while asleep", tl["minutes"][minute(C + 540 + 1800)], None),
            check("small loads keep one decimal", tl["minutes"][minute(D + 60)], 3.0),
            check("delay: unknown for rows with neither delay nor gap", tl["minute_delays"][minute(A + 10)], None),
            check("delay: from the gap for rows before the delay column", (tl["minute_delays"][minute(BB + 60)], tl["minute_delays"][minute(C + 300)]), (0.0, 55)),
            check("delay: the recorded one when present", (tl["minute_delays"][minute(D + 30)], tl["minute_delays"][minute(D + 300)]), (2.5, 0.0)),
            check("asleep: each stretch of over 5 minutes with no reading, from its last reading to the next", tl["asleep"],
                  [[int(now - h.TIMELINE_S - 50), A], [A + 3595, BB], [C + 540, D]]),
            check("battery: the lowest level per bucket and per minute, none before the column", (tl["battery"][bucket(D + 10)], tl["minute_battery"][minute(D + 60)], tl["battery"][bucket(A + 10)]), (41, 49, None))]

c = {r["name"]: r for r in s["conditions"]["rows"]}
want = {"Delay 5 s or more": (600 / 3600, 1), "Delay 1 to 5 s": (60 / 3600, 0), "RAM under pressure": (1 + 600 / 3600, 3),
        "Swapping to disk": (600 / 3600, 1), "Mac hot": (600 / 3600, 1), "Load above 400": (1 + 600 / 3600, 3),
        "Calm (none of these)": (540 / 3600, 0)}
for name, (hours, freezes) in want.items():
    results += [check("condition %s hours" % name, c[name]["hours"], hours), check("condition %s freezes" % name, c[name]["freezes"], freezes)]
results += [check("conditions since = first new row", s["conditions"]["since"], BB), check("conditions hours", s["conditions"]["hours"], 1 + 1200 / 3600),
            check("freezes before the new rows are not counted as unmatched", s["conditions"]["unmatched"], 0)]

# ---- T3 logs a sleep as one long block: the time asleep is not a freeze
def slept(rows, *stalls):
    made = [dict(zip(h.COLUMNS, (float(t), 3.0, gap) + (None,) * 6)) for t, gap in rows]
    h._intervals(made)
    return h._awake_stalls(made, list(stalls))
steady = [(i * 5, 5.0) for i in range(10)]                                   # awake from 0 to 45 s
results += [check("a block that ended while nothing was recorded (a wake of a second in the night): left out",
                  slept(steady + [(90000, None)], (13000.0, 1008915)), []),
            check("a block over a sleep that ended with the Mac awake: only its awake part, nothing when under 2 s",
                  slept(steady + [(1045, 5.0), (1050, 5.0)], (1046.0, 1000000), (1049.0, 1000500)), [(1049.0, 4000.0)]),
            check("a freeze on an overloaded Mac, one late reading a minute: kept whole", slept([(0, 5.0), (60, 60.0), (121, 60.0), (180, 60.0)], (170.0, 100000)), [(170.0, 100000)])]

# ---- new freezes: imported at once, summary recomputed at most once a minute
time.sleep(1.1); log([(D + 300, 4000)], "a")
results += [check("within a minute: cached", len(h.summary(now + 10)["timeline"]["freezes"]), 4),
            check("after a minute: recomputed", len(h.summary(now + 70)["timeline"]["freezes"]), 5),
            check("stall file has every freeze once", len(open(h.STALLS_FILE).read().split()), 6)]

# ---- chart
results += [check("midnights inside the window", [time.localtime(t)[3:6] for t in chart.midnights(now - h.TIMELINE_S, now)], [(0, 0, 0)] * 2),
            check("load scale: the first step with room for the highest load and for every core", [chart.load_top(*args) for args in (([None], 18), ([3.0, 25.0], 18), ([163.0], 18), ([5.0], 8), ([9000.0], 8))], [30, 30, 200, 10, 2000])]
page = chart.page(tl, 18, figures.load_limits(18), (1, 5))
embedded = json.loads(page[page.index("const D = ") + 10:page.index(";\nconst RANGES")])
results += [check("page carries the minute data and limits", (embedded["minutes"] == tl["minutes"], embedded["delays"] == tl["minute_delays"], embedded["battery"] == tl["minute_battery"], embedded["asleep"] == tl["asleep"], embedded["cores"], round(embedded["green"]), round(embedded["orange"]), embedded["delayOrange"], embedded["delayRed"], len(embedded["freezes"])),
                  (True, True, True, True, 18, 150, 400, 1, 5, 4)),
            check("page has no placeholder left", "__DATA__" in page, False),
            check("page: no arrows; swipe, drag and pinch move the window; 7 days to pick", ('id="older"' in page, 'addEventListener("wheel"' in page, "e.ctrlKey" in page, '"mousedown"' in page, '["7 d", 10080]' in page),
                  (False, True, True, True, True)),
            check("the summary carries 7 days per minute for the page", (round((s["page"]["end"] - s["page"]["first_minute"]) / 86400), len(s["page"]["minutes"]) >= 7 * 1440, sorted(s["page"])),
                  (7, True, ["asleep", "end", "first_minute", "freezes", "minute_battery", "minute_delays", "minute_power", "minute_power_counts", "minute_power_peaks", "minutes"])),
            check("conditions count the freezes they matched: at least any one row's, at most all of them", (isinstance(s["conditions"]["freezes"], int),
                  max(r["freezes"] for r in s["conditions"]["rows"]) <= s["conditions"]["freezes"] <= sum(r["freezes"] for r in s["conditions"]["rows"])), (True, True))]

# ---- delay and the menu bar item
late, probes = [(100.0, 0.02), (108.0, 0.4), (111.0, 0.03)], [(101.0, 0.01), (109.0, 2.5)]
results += [check("delay: worst of timer and probe in the window", p.worst_delay(late, probes, None, 115.0, 100.0), 2.5),
            check("delay: older values drop out", p.worst_delay(late, probes, None, 125.0, 110.0), 0.03),
            check("delay: a probe still starting counts for as long as it has taken", p.worst_delay(late, probes, 80.0, 125.0, 110.0), 45.0),
            check("delay: nothing measured yet", p.worst_delay([], [], None, 5.0, 0.0), 0.0),
            check("menu bar text", [p.pill_text(4.23, 0.2), p.pill_text(1000, 0.99), p.pill_text(600, 2.4), p.pill_text(510, 45), p.pill_text(378, 1213)], ["4.2", "1000", "600 · 2s", "510 · 45s", "378 · 20m"]),
            check("menu bar colour follows the delay, not the load", [figures.delay_color(v) for v in (0, 0.99, 1, 4.99, 5, 300)], [figures.GREEN, figures.GREEN, figures.ORANGE, figures.ORANGE, figures.RED, figures.RED]),
            check("every menu bar text can be drawn as a pill", [p.header_line(p.pill_parts(load, delay)).startswith("| image=") for load, delay in ((4.2, 0), (600, 2.4), (378, 1213))], [True] * 3),
            check("without the pill the text still shows", (setattr(p.pill, "render_segments", lambda *a: None), p.header_line(p.pill_parts(600, 2.4)), setattr(p.pill, "render_segments", __import__("importlib").reload(p.pill).render_segments))[1], ":circle.fill: 600 · 2s | sfcolor=%s dropdown=false" % figures.ORANGE)]
# ---- charger in the menu bar and the dropdown
results += [check("menu bar text with the charger", [p.pill_text(4.23, 0.2, 54.4), p.pill_text(600, 2.4, 12.6), p.pill_text(4.2, 0, None)],
                  ["4.2 · 54W", "600 · 2s · 13W", "4.2"]),
            check("the charger can be drawn in the pill", [p.header_line(p.pill_parts(4.2, 0, w)).startswith("| image=") for w in (54.4, 5, 100)], [True] * 3),
            check("a character outside the atlas: no pill", p.pill.render("4.2 · ⚡54W", figures.GREEN), None),
            check("without the pill the charger still shows", (setattr(p.pill, "render_segments", lambda *a: None), p.header_line(p.pill_parts(4.2, 0, 54.4)), setattr(p.pill, "render_segments", __import__("importlib").reload(p.pill).render_segments))[1], ":circle.fill: 4.2 · 54W | sfcolor=%s dropdown=false" % figures.GREEN)]

# ---- free disk space: a part of the menu bar pill when low, and a card
def pill_size(b64):
    data = base64.b64decode(b64)
    return struct.unpack(">II", data[16:24])
def pill_pixels(b64):
    """RGBA rows of a pill PNG drawn by lib/pill.py (8-bit RGBA, filter none)."""
    import zlib
    data, at, idat = base64.b64decode(b64), 8, b""
    while at < len(data):
        size, kind = struct.unpack(">I4s", data[at:at + 8])
        if kind == b"IDAT":
            idat += data[at + 8:at + 8 + size]
        at += 12 + size
    width, height = pill_size(b64)
    raw = zlib.decompress(idat)
    return [raw[y * (width * 4 + 1) + 1:(y + 1) * (width * 4 + 1)] for y in range(height)]
one, two = p.pill.render("1.4 · 8W", figures.GREEN), p.pill.render("22 GB", figures.ORANGE)
split = p.pill.render_segments([("1.4 · 8W", figures.GREEN), ("22 GB", figures.ORANGE)])
gap_x = pill_size(one)[0]
middle = pill_pixels(split)[pill_size(split)[1] // 2]
results += [check("disk space rounded down: GB under 10 with a decimal, whole GB, TB from 1000 GB", [figures.fmt_gb(v) for v in (9.97, 9.0, 29.9, 494.4, 1517, 1999)],
                  ["9.9 GB", "9.0 GB", "29 GB", "494 GB", "1.5 TB", "1.9 TB"]),
            check("disk colour: green from 30 GB, orange from 15 GB, red under", [figures.disk_color(v) for v in (494, 30, 29.9, 15, 14.9, 0)], [figures.GREEN, figures.GREEN, figures.ORANGE, figures.ORANGE, figures.RED, figures.RED]),
            check("menu bar disk part: none from 30 GB or unread, else free space in its colour", [p.pill_parts(4.2, 0, disk=disk)[1:] for disk in ((33.0, 494.4), (30.0, 494.4), (29.6, 494.4), (9.47, 494.4), None)],
                  [[], [], [("29 GB", figures.ORANGE)], [("9.4 GB", figures.RED)], []]),
            check("one pill of two parts: as wide as both and the gap, the gap clear, each part its own colour",
                  (pill_size(split)[0], middle[(gap_x - 1) * 4:gap_x * 4 - 1], middle[(gap_x) * 4 + 3], middle[(gap_x + 2) * 4:(gap_x + 2) * 4 + 3]),
                  (pill_size(one)[0] + p.pill.SEGMENT_GAP + pill_size(two)[0], bytes((0x30, 0xd1, 0x58)), 0, bytes((0xff, 0x9f, 0x0a)))),
            check("a one-part pill is drawn as before", p.pill.render_segments([("1.4 · 8W", figures.GREEN)]), one),
            check("the menu bar draws the disk part in the same pill", [p.header_line(p.pill_parts(4.2, 0, 8, disk=(free, 494.4))).startswith("| image=") for free in (29.6, 9.47)], [True, True]),
            check("the disk part makes the pill wider, not a second item", pill_size(p.header_line(p.pill_parts(4.2, 0, 8, disk=(29.6, 494.4)))[8:].split(" ")[0])[0] > pill_size(p.header_line(p.pill_parts(4.2, 0, 8))[8:].split(" ")[0])[0], True),
            check("without the pill the disk part still shows, in the delay colour's text", (setattr(p.pill, "render_segments", lambda *a: None), p.header_line(p.pill_parts(4.2, 0, 8, disk=(9.47, 494.4))), setattr(p.pill, "render_segments", __import__("importlib").reload(p.pill).render_segments))[1],
                  ":circle.fill: 4.2 · 8W · 9.4 GB | sfcolor=%s dropdown=false" % figures.GREEN),
            check("the RAM heading with the disk beside it fits the card at its widest, the ⓘ kept clear", (cards._width("RAM pressure 100% · critical", p.pill.load_atlas()["head"]) + (cards.BESIDE_GAP + cards.INFO_D + cards.INFO_GAP) * cards.SCALE
                  + cards._width("Disk 9.9 GB free", p.pill.load_atlas()["head"])) <= (cards.WIDTH - 2 * cards.PAD_X) * cards.SCALE, True),
            check("the startup disk is read", (lambda d: d is not None and 0 <= d[0] <= d[1])(p.disk_space()), True)]
charging = {"plugged": True, "full": False, "percent": 78, "rating": 65, "battery_w": 15.0, "wh": 50.0}
unplugged = dict(charging, plugged=False, battery_w=-9.84)
def made(battery=None, samples=None, **fields):
    """A calm reading as Monitor.reading() gives it, with `fields` changed."""
    latest = {"t": 1000.0, "up": 1000.0, "load": 3.2, "delay": 0.01, "cpu": 20.0, "gpu": 5, "mem": 30, "sw": 0, "w": 60.0, "mw": 45.0, "cw": 12.0, "gw": 0.4, "bp": battery["percent"] if battery else None}
    reading = {"samples": [dict(latest, **sample) for sample in samples or [{}]], "cores": 8, "delay": 0.01, "groups": cores.layout([("Performance", 4, 4), ("Efficiency", 4, 4)], 8),
               "busy": [20] * 8, "clusters": [], "temp": None, "fans": None, "heat": 0, "memory": {"pressure": 30, "level": 1, "ram": 16e9, "swap_used": 0}, "disk": None,
               "battery": battery, "jobs": [], "threads": None, "timeline": None, "conditions": None, "error": None, "freeze_image": None}
    reading.update(fields)
    return reading
def shown(lines): return [line.split(" | ")[0] for line in lines if not line.startswith("| image=")]
def coloured(line): return line.split("color=")[1].split()[0]
def battery_card(battery, **sample):
    lines = dropdown.battery_lines(made(battery, [sample]))
    return shown(lines) + [coloured(lines[0])]
plain_colour = dropdown.TEXT.split("=")[1]
falling = [{"bp": 66}, {"bp": 64, "w": 70.0}]
results += [check("charging: the charger's watts split between the Mac and the battery, adding up", battery_card(charging),
                  ["Battery 78% · charging", "Charger gives 60 W of its 65 W: 45 W run the Mac, 15 W charge the battery", plain_colour]),
            check("full, and held below full (under 1 W either way): all of it runs the Mac", [battery_card(dict(charging, battery_w=0.2, full=True, percent=100, rating=None)), battery_card(dict(charging, battery_w=-0.9, percent=80), w=20.0)],
                  [["Battery 100% · plugged in, full", "Charger gives 60 W: all of it runs the Mac", plain_colour],
                   ["Battery 80% · plugged in, not charging", "Charger gives 20 W of its 65 W: all of it runs the Mac", plain_colour]]),
            check("the battery helps the charger for a moment: said, without a warning; its level falls: orange", [
                battery_card(dict(charging, battery_w=-20.0, percent=64), w=70.0), (lambda lines: shown(lines) + [coloured(lines[0])])(dropdown.battery_lines(made(dict(charging, battery_w=-20.0, percent=64), falling)))],
                  [["Battery 64% · plugged in, not charging", "Mac uses 90 W: 70 W from the charger, 20 W from the battery", plain_colour],
                   ["Battery 64% · draining, charger too weak", "Mac uses 90 W: 70 W from the charger, 20 W from the battery", figures.ORANGE]]),
            check("the battery takes more than the charger's reading: all of it charges the battery", battery_card(dict(charging, battery_w=6.0), w=5.0)[1], "Charger gives 5.0 W of its 65 W: all of it charges the battery"),
            check("on battery: how long it lasts at the last 10 minutes' use, not at this moment's", shown(dropdown.battery_lines(made(unplugged, [{"w": 0.0, "mw": 30.0}, {"w": 0.0, "mw": 10.0}]))),
                  ["Battery 78% · about 2 h 30 left", "Mac uses 10 W now · 20 W on average over 10 min"]),
            check("on battery without its charge or the watts: the level alone", [battery_card(dict(unplugged, wh=None), w=0.0, mw=9.4)[:-1], battery_card(dict(unplugged, battery_w=None), w=None, mw=None)[:-1]],
                  [["Battery 78%", "Mac uses 9.4 W now · 9.4 W on average over 10 min"], ["Battery 78%"]]),
            check("plugged in before the battery's or the charger's first reading: no split", [battery_card(dict(charging, battery_w=None))[:-1], battery_card(charging, w=None)[:-1]],
                  [["Battery 78% · plugged in", "Charger gives 60 W of its 65 W"], ["Battery 78% · plugged in"]]),
            check("the heading's colour: orange from 20%, red from 10%, only while the battery empties", [battery_card(dict(state, percent=percent), w=0.0)[-1] for state, percent in ((unplugged, 21), (unplugged, 20), (unplugged, 10), (charging, 10))],
                  [plain_colour, figures.ORANGE, figures.RED, plain_colour]),
            check("no battery: no card", dropdown.battery_lines(made()), []),
            check("time left in words: whole minutes under a quarter of an hour, then steps of 5", [figures.fmt_minutes(minutes) for minutes in (0.4, 14.9, 15, 44, 60, 131, 605)], ["0 min", "14 min", "15 min", "40 min", "1 h", "2 h 10", "10 h 05"]),
            check("menu bar battery part: from 20% down, only while it empties, before the disk's", [
                p.pill_parts(4.2, 0, None, dict(unplugged, percent=21)), p.pill_parts(4.2, 0, None, dict(unplugged, percent=20), disk=(9.47, 494.4)), p.pill_parts(4.2, 0, None, dict(unplugged, percent=9)),
                p.pill_parts(4.2, 0, 30.0, dict(charging, percent=9)), p.pill_parts(4.2, 0, 30.0, dict(charging, percent=9), [{"bp": 11}, {"bp": 9}]), p.pill_parts(4.2, 0)],
                  [[("4.2", figures.GREEN)], [("4.2", figures.GREEN), ("20%", figures.ORANGE), ("9.4 GB", figures.RED)], [("4.2", figures.GREEN), ("9%", figures.RED)],
                   [("4.2 · 30W", figures.GREEN)], [("4.2 · 30W", figures.GREEN), ("9%", figures.RED)], [("4.2", figures.GREEN)]]),
            check("the battery part can be drawn in the pill", p.header_line([("4.2", figures.GREEN), ("14%", figures.ORANGE)]).startswith("| image="), True)]
results += [check("SMC request keeps the C layout", (p.ctypes.sizeof(p._SMCKeyData), p._SMCKeyData.info.offset, p._SMCKeyData.result.offset, p._SMCKeyData.data32.offset, p._SMCKeyData.bytes.offset), (80, 28, 40, 44, 48))]
try:
    real = p.Power()
    results += [check("this Mac's charger reading is a number of watts", isinstance(real.watts_in(), float), True),
                check("this Mac's battery state", sorted(real.battery() or {}), ["battery_w", "full", "percent", "plugged", "rating", "wh"]),
                check("this Mac's battery holds a plausible charge", (lambda state: state is None or state["wh"] is None or 0 <= state["wh"] < 120)(real.battery()), True),
                check("an unknown SMC key or registry key reads as None", (real.smc_float("ZZZZ"), real.registry("NoSuchKey"), real.registry("AdapterDetails", "NoSuchKey")), (None, None, None)),
                check("this Mac's fans read as a list, empty without fans (the Air has no fan keys)", (isinstance(real.fans(), list), len(real.fans()) == real.fan_count), (True, True)),
                check("this Mac's chip temperature is a plausible °C, or None where the SMC lacks the keys", (lambda c: c is None or 20 < c < 120)(real.chip_temp()), True)]
except OSError:
    print("SKIP no SMC on this Mac")

class FakeSMC:
    CHIP_TEMP_KEYS = p.Power.CHIP_TEMP_KEYS
    def __init__(self, values): self.values = values
    def smc_float(self, key): return self.values.get(key)
results += [check("chip temperature: the hottest key read, placeholders and missing keys left out; None with none", [
                p.Power.chip_temp(FakeSMC({"TCMb": 98.3, "TVDM": 101.6, "TPDX": -306783200.0})), p.Power.chip_temp(FakeSMC({"TCMb": 83.6, "TCMz": 88.7, "TPDX": 69.3})),
                p.Power.chip_temp(FakeSMC({"TPDX": 91.5})), p.Power.chip_temp(FakeSMC({}))],
                  [101.6, 88.7, 91.5, None])]

class FakePower:
    def __init__(self, watts, battery): self.watts, self.state = list(watts), battery
    def watts_in(self): return self.watts.pop(0) if self.watts else 0.0
    def system_watts(self): return self.system_w
    def battery(self): return self.state
    def fans(self): return self.fan_list
    def chip_temp(self): return self.temp_c
FakePower.fan_list = None                                             # unknown unless a test sets it
FakePower.system_w = None                                             # no system power key unless a test sets it
FakePower.temp_c = None                                               # no temperature keys unless a test sets it

# ---- the monitor's main loop, one tick at a time, writing into a list. Memory and heat are made up from here
# on, or the top card would say how this Mac is doing while the checks run.
results += [check("this Mac's memory reads", sorted(p.memory_stats()), ["level", "pressure", "ram", "swap_used"]), check("this Mac's heat reads", p.thermal_state() in (0, 1, 2, 3), True)]
p.memory_stats, p.thermal_state = lambda: {"pressure": 30, "level": 1, "ram": 16e9, "swap_used": 0}, lambda: 1
sent = []
monitor = p.Monitor(write=sent.append, power=FakePower([], dict(charging, plugged=False, battery_w=-5.0)))
monitor.memory, monitor.heat = p.memory_stats(), p.thermal_state()
up = p.awake_seconds()
monitor.tick(time.time(), up)
first = list(sent)
monitor.tick(time.time(), up + 1)                                   # nothing changed: nothing sent
unchanged = len(sent)
monitor.probe_started = up - 30                                     # a program start has been hanging for 32 s
monitor.tick(time.time(), up + 2)
body = first[0].decode().split("\n")
results += [check("first tick sends one menu and one separator", (len(first), first[1], first[0].endswith(b"\n")), (2, p.STREAM_SEPARATOR, True)),
            check("menu has the menu bar line, then the dropdown", (body[0].startswith("| image="), body[1], body[2].startswith(("Running well", "Fully busy"))), (True, "---", True)),
            check("an unchanged menu is not sent again", unchanged, 2),
            check("a hanging start turns the item red with the delay", (monitor.header, len(sent)), ([("%s · 30s" % figures.fmt_load(monitor.samples[-1]["load"]), figures.RED)], 4)),
            check("one history row queued per reading, with the delay, the watts and the battery", (monitor.rows.qsize(), sorted(monitor.rows.queue[0][2]), monitor.rows.queue[0][2]["battery"]), (1, ["battery", "delay", "gap", "heat", "level", "mem", "power", "swap"], 78)),
            check("without the SMC's system watts, on battery: the battery's watts", (monitor.samples[-1]["mw"], monitor.rows.queue[0][2]["power"]), (5.0, 5.0))]
monitor.menu_windows = (2, up + 6.5)                                # a submenu was seen open half a second ago
monitor.sample(time.time(), up + 7); monitor.body = "changed dropdown\n"; monitor.emit(up + 7)
results += [check("with a submenu open the dropdown is held: nothing is sent", len(sent), 4)]
monitor.menu_windows = (2, up + 3); monitor.emit(up + 7)            # the same answer, but 4 s old: not trusted
results += [check("a stale answer about submenus does not hold the dropdown", sent[-2].decode().split("---\n", 1)[1], "changed dropdown\n")]
monitor.body = "changed again\n"; monitor.menu_windows = (1, up + 8); monitor.emit(up + 8)
results += [check("with only the dropdown open it moves on", sent[-2].decode().split("---\n", 1)[1], "changed again\n"),
            check("unplugged: no watts in the menu bar, on battery in the dropdown", ("W" in monitor.header[0][0], "Mac uses 5.0 W now" in first[0].decode()), (False, True))]

plugged = p.Monitor(write=[].append, power=FakePower([50.0, 52.0, 54.0, 56.0, 58.0, 20.0], charging))
plugged.power.temp_c = 90.4
plugged.memory, plugged.heat = p.memory_stats(), p.thermal_state()
for second in range(5): plugged.tick(time.time(), up + second)          # first tick samples one reading, the next four wait
first_header = plugged.header[0][0]
plugged.tick(time.time(), up + 5)                                     # second sample: the mean of the four readings since
results += [check("plugged in: the first reading shows at once", first_header.endswith(" · 50W"), True),
            check("plugged in: watts are averaged over the readings since the last sample", (plugged.samples[-1]["w"], plugged.header[0][0].endswith(" · 48W")), (48.0, True)),
            check("plugged in: the dropdown has the battery card", ("Battery 78% · charging" in plugged.body, "Charger gives 48 W of its 65 W: 33 W run the Mac, 15 W charge the battery" in plugged.body), (True, True))]

just_plugged = p.Monitor(write=[].append, power=FakePower([53.0], dict(charging, percent=56, rating=None, battery_w=0.0)))
just_plugged.power.system_w = 5.0
just_plugged.tick(time.time(), up)
results += [check("just plugged in: the battery's own watts are from before, up to a minute old; the charger's less the Mac's stand in",
                  shown(dropdown.battery_lines(just_plugged.reading())), ["Battery 56% · charging", "Charger gives 53 W: 5.0 W run the Mac, 48 W charge the battery"]),
            check("the battery's watts are kept while the two other readings only disagree by their noise, or one is missing", [figures.battery_flow(*args) for args in ((5.7, 50.0, 57.0), (5.7, 60.0, 45.0), (0.0, 53.0, None), (None, 53.0, 5.0), (30.0, 0.0, 6.0))],
                  [5.7, 5.7, 0.0, 48.0, -6.0])]

# ---- cores: layout, use, watts and speed
M5_PRO = [("Super", 6, 6), ("Performance", 12, 6)]
groups = cores.layout(M5_PRO, 18)
results += [check("M5 Pro layout: Super first, numbered after the Performance cores", [(g["name"], g["cpus"][0], g["cpus"][-1], g["cluster"]) for g in groups],
                  [("Super", 12, 17, 6), ("Performance", 0, 11, 6)]),
            check("M3 Air layout: Performance on CPUs 4-7, Efficiency on 0-3", [(g["name"], g["cpus"]) for g in cores.layout([("Performance", 4, 4), ("Efficiency", 4, 4)], 8)],
                  [("Performance", [4, 5, 6, 7]), ("Efficiency", [0, 1, 2, 3])]),
            check("levels that don't add up to the CPU count: one group of every CPU", [(g["name"], len(g["cpus"])) for g in cores.layout(M5_PRO, 8)] + [(g["name"], len(g["cpus"])) for g in cores.layout(None, 4)],
                  [("CPU", 8), ("CPU", 4)]),
            check("core use between two readings: busy share of all ticks", cores.core_busy([(10, 5, 100, 0), (0, 0, 0, 0)], [(40, 15, 140, 5), (0, 0, 10, 0)]), [53, 0]),
            check("core use: a 32-bit counter that wrapped", cores.core_busy([(2 ** 32 - 10, 0, 0, 0)], [(10, 0, 20, 0)]), [50]),
            check("core use: readings that don't pair up", (cores.core_busy(None, [(1, 1, 1, 1)]), cores.core_busy([(1, 1, 1, 1)], [(1, 1, 1, 1)] * 2)), (None, None)),
            check("CPU watts and each cluster's speed from a powermetrics sample; none from one without them or from garbage", [
                cores.cpu_power_of(plistlib.dumps({"processor": {"cpu_power": 15956.0, "clusters": [
                    {"name": "S-Cluster", "freq_hz": 2.878e9, "idle_ratio": 0.25, "down_ratio": 0.5, "dvfm_states": [{"freq": 1308}, {"freq": 4608}]},
                    {"name": "P-Cluster", "freq_hz": 0, "down_ratio": 1.0, "dvfm_states": [{"freq": 4056}]}, {"name": "odd"}]}})),
                cores.cpu_power_of(plistlib.dumps({"processor": {"cpu_power": 1000.0}})), cores.cpu_power_of(plistlib.dumps({"elapsed_ns": 5})), cores.cpu_power_of(b"<plist")],
                  [(15.956, [{"mhz": 2878.0, "max": 4608, "idle": 0.75}, {"mhz": 0.0, "max": 4056, "idle": 1.0}]), (1.0, []), None, None]),
            check("watts between two energy readings; a counter that went back is left out", cores.watts_between({"GPU Energy": 10.0, "CPU Energy": 50.0}, {"GPU Energy": 12.5, "CPU Energy": 40.0}, 5.0),
                  {"GPU Energy": 0.5}),
            check("watts format", [figures.fmt_watts(0.14), figures.fmt_watts(9.94), figures.fmt_watts(53.04)], ["0.1 W", "9.9 W", "53 W"]),
            check("memory in words", [figures.fmt_memory(size) for size in (5.31e9, 0.96e9, 0.94e9, 41e6)], ["5.3 GB", "1.0 GB", "940 MB", "41 MB"])]

def wait_for(condition):
    for _ in range(100):
        if condition():
            return True
        time.sleep(0.05)
    return False
samples = "import sys, plistlib\nfor w in (12000.0, 15500.0): sys.stdout.buffer.write(plistlib.dumps({'processor': {'cpu_power': w}}) + b'\\0')"
clock = [100.0]
power = cores.CpuPower(command=[sys.executable, "-c", samples], clock=lambda: clock[0]); power.start()
read = wait_for(lambda: power.reading and power.reading[0] == 15.5)
fresh = power.latest(); clock[0] = 100.0 + cores.CPU_POWER_FRESH_S + 1; stale = power.latest()
refused = cores.CpuPower(command=["/usr/bin/false"], clock=lambda: 0.0); refused.start(); refused.process.wait()
results += [check("powermetrics samples, NUL-separated, read as they come: the newest wins", (read, fresh), (True, (15.5, []))),
            check("an old reading is not shown; without the sudo rule nothing is", (stale, refused.latest()), ((None, []), (None, [])))]

atlas = p.pill.load_atlas()
def drawn(size, draw, dark=True):
    """Draw into a card-coloured canvas of `size` pt; the canvas, and how many pixels differ from the card."""
    canvas = chart.Canvas(size[0] * 2, size[1] * 2, atlas["small"], background=cards.COLOURS[dark]["card"])
    draw(chart.View(canvas, 0, 0, canvas.width, canvas.height))
    return canvas, sum(1 for i in range(0, len(canvas.pixels), 4) if canvas.pixels[i:i + 3] != bytes(canvas.background))
def pixel(canvas, x, y): return tuple(canvas.pixels[(y * canvas.width + x) * 4:(y * canvas.width + x) * 4 + 3])
pro_columns = panels.column_groups(groups, [62, 40, 0, 1, 100, 3] * 2 + [100] * 6, atlas["small"])
ultra = cores.layout([("Performance", 20, 5), ("Efficiency", 8, 4)], 28)
facts = [("Speed", "2.9 of 4.6 GHz", (255, 159, 10)), ("Temperature", "106 °C", None), ("Fans", "68% of top speed", None)]
results += [check("CPU columns: 6 + 12 with a cluster gap, and a label row (pt), the fastest cores first", (core_chart.columns_size(pro_columns, atlas["small"]), [(g["label"], g["values"][0]) for g in pro_columns]),
                  ((6 * 10 + 5 * 2 + 18 + 12 * 10 + 10 * 2 + 6, 30 + 4 + 12), [("Super", 100), ("Performance", 62)])),
            check("a Mac with 28 cores: narrower columns, clear of the facts beside them", core_chart.columns_size(panels.column_groups(ultra, [50] * 28, atlas["small"]), atlas["small"])[0] <= panels.FACTS_X - core_chart.GROUP_GAP, True),
            check("the CPU panel draws its columns and facts inside the card's width", drawn(panels.cpu_size(), lambda v: panels.draw_cpu(v, pro_columns, facts, atlas))[1] > 3000, True),
            check("the 10-minute graph: a hole where nothing was read is not joined", (lambda joined, holed: joined > holed + 2000)(
                *(drawn(panels.use_size(), lambda v, points=points: panels.draw_use(v, points, 600, [("CPU 5%", panels.CPU_COLOR)], atlas))[1]
                  for points in ([(x / 100, 50, None) for x in range(101)], [(x / 100, 50, None) for x in range(101) if not 30 < x < 70]))), True)]
def drawn_days(timeline, load=10.0, **latest):
    reading = made(charging, [dict({"load": load}, **latest)], timeline=timeline, cores=18)
    draw = dropdown.drawers(reading)["@days"][1]
    return drawn((chart.WIDTH, panels.days_height(timeline)), lambda v: draw(v, True))
bare = dict(tl, power_mean=None, battery=[None] * len(tl["battery"]), freezes=[])
full_height = panels.days_height(tl)
battery_only = panels.days_height(dict(bare, battery=tl["battery"]))
canvas, _ = drawn_days(bare)
plot_top, plot_bottom = panels.CAPTION_H * 2, (panels.CAPTION_H + panels.LOAD_H) * 2
x_at = lambda t: chart.LEFT * 2 + round((t - tl["start"]) / h.TIMELINE_S * chart.PLOT_W * 2)
shade = canvas.solid((255, 255, 255, panels.ASLEEP_ALPHA))[:3]
results += [check("48 hours: a plot each for the load, the watts and the battery, only where they are recorded, and room for T3's marks",
                  (panels.days_height(bare), battery_only - panels.days_height(bare), full_height - battery_only), (22 + 44 + 15, 22 + 20, panels.MARKS_H)),
            check("48 hours: the overload is red, an hour asleep shaded, and nothing is drawn before the first reading",
                  (pixel(canvas, x_at(C + 300), plot_bottom - 4), shade in [pixel(canvas, x_at(C + 540 + 2400) + aside, plot_bottom - 30) for aside in (0, 4)], pixel(canvas, x_at(C + 540 + 2400), 2) == canvas.background),
                  ((255, 69, 58), True, True)),   # 4 px aside: midnight can fall on the first
            check("48 hours: every bar draws, in both appearances", [drawn((chart.WIDTH, full_height), lambda v: panels.draw_days(v, tl, {"load": "a", "power": "b", "battery": "c"}, 18, lambda _: (1, 2, 3), lambda _: (4, 5, 6), atlas, dark), dark)[1] > 2000 for dark in (True, False)], [True, True])]

# ---- the timeline carried on to the latest reading
newest = [{"t": now + 5, "load": 950.0, "mw": 20.0, "bp": 30}, {"t": now + 10, "load": 4.0, "mw": 30.0, "bp": 29}, {"t": now + 900, "load": 5.0, "mw": None, "bp": None}]
later = h.up_to_now(dict(tl, power=[None] * len(tl["peaks"]), power_counts=[0] * len(tl["peaks"])), newest)
edge = lambda ts: int((ts - later["first_bucket"]) // B)
results += [check("48 hours up to now: the readings since the summary join their buckets, the window moves on with them",
                  (later["end"], later["start"], len(later["peaks"]), later["peaks"][edge(now + 5)], later["peaks"][edge(now + 900)], later["peaks"][edge(C + 300)]), (now + 900, now + 900 - h.TIMELINE_S, edge(now + 900) + 1, 950.0, 5.0, 900.0)),
            check("their watts are averaged in, the battery's lowest kept", (later["power"][edge(now + 5)], later["power_count"], later["power_mean"], later["battery"][edge(now + 5)]), (25.0, 2, 25.0, 29)),
            check("a sleep since the summary is shaded too", later["asleep"][-1], [now + 10, now + 900]),
            check("the summary itself is left as it was, and without newer readings nothing changes", (tl["end"], len(tl["peaks"]), h.up_to_now(tl, [{"t": now - 5}]) is tl), (now, bucket(now) + 1, True))]

fanned = p.Monitor(write=[].append, power=FakePower([], charging))
class FakeCpuPower:
    def latest(self): return 53.04, [{"mhz": 3876.0, "max": 4380, "idle": 0.0}, {"mhz": 2878.0, "max": 4608, "idle": 0.1}]
fanned.cores = 18
fanned.core_groups, fanned.core_busy = groups, [100] * 6 + [62, 40, 0, 1, 100, 3] * 2
fanned.power.fan_list, fanned.power.temp_c, fanned.cpu_power = [(4307.0, 7826.0), (4658.0, 7826.0)], 105.6, FakeCpuPower()
fanned.gpu, fanned.gpu_w = 7, 0.1
fanned.programs = p.Programs([work.Work("Tests", "checkout-flow", 280.0, 1.8e9), work.Work("iOS Simulator", None, 161.0, 0.5e9)], None, up)
fanned.tick(time.time(), up)
fanned.samples[-1]["load"] = 431.2
reading = fanned.reading()
lines = dropdown.lines(reading)                                       # the sections the cards are drawn from
sections = "\n".join(lines).split("\n---\n")
results += [check("the cards in their order", [section.split(" ")[0] + " " + section.split(" ")[1] for section in sections], ["Fully busy,", "CPU load", "CPU and", "Last 48", "Battery 78%", "RAM pressure"]),
            check("CPU card: the load of the cores, what waits, Apple's watts; its columns, then the graph", (shown(lines[lines.index("---") + 1:])[0], [line.split()[1] for line in sections[1].split("\n")[1:]]),
                  ("CPU load 431 of 18 cores · 413 waiting · 53 W", ["image=@cpu", "image=@use"])),
            check("beside the columns: the fastest cores' speed, orange while they are busy but held back; the temperature; the faster fan", dropdown.cpu_facts(reading),
                  [("Speed", "2.9 of 4.6 GHz", figures.rgb(figures.ORANGE)), ("Temperature", "106 °C", None), ("Fans", "60% of top speed", None)]),
            check("speed: the fast cores resting while the slow ones work is no held-back Mac", dropdown.cpu_facts(made(clusters=[{"mhz": 1700.0, "max": 2748, "idle": 0.3}, {"mhz": 0.0, "max": 4056, "idle": 1.0}])),
                  [("Speed", "idle · up to 4.1 GHz", None)]),
            check("speed: idle cores are slow on purpose; without powermetrics no speed; a Mac without fans says so", [
                dropdown.cpu_facts(made(clusters=[{"mhz": 1300.0, "max": 4608, "idle": 0.9}])), dropdown.cpu_facts(made(fans=[])), dropdown.cpu_facts(made())],
                  [[("Speed", "1.3 of 4.6 GHz · idle", None)], [("Fans", "none", None)], []]),
            check("under the graph: the CPU as the mean of the columns over it, the GPU with its watts", [text for text, _ in dropdown.use_legend(reading)], ["CPU 56%", "GPU 7% · 0.1 W", "last 10 min · top 100%"]),
            check("the graph's newest reading at its right edge, older ones placed, those out of the window dropped",
                  dropdown.use_points([{"t": 399.0 - 600}, {"t": 100.0, "cpu": 5.0, "gpu": 1}, {"t": 400.0, "cpu": 6.0}]), [(0.5, 5.0, 1), (1.0, 6.0, None)]),
            check("jobs: one drawing for their rows; the card opens its larger view in the page, Activity Monitor in the native menu", (sections[2].split("\n")[1], dropdown.ACTIVITY_MONITOR in sections[2], " more=true " in sections[2]),
                  ("| image=@using width=476 height=36", True, True)),
            check("jobs: name, branch, share of every core, figures", dropdown.using_rows(reading), [("Tests", "checkout-flow", 2.8 / 18, "2.8 cores · 1.8 GB", False, ""), ("iOS Simulator", "", 1.61 / 18, "1.6 cores · 500 MB", False, "")]),
            check("jobs: drawn again when a row changes", dropdown.drawers(reading)["@using"][0], (repr(dropdown.using_rows(reading)),)),
            check("no jobs read yet, or an old list: no card for them", [any(line.startswith("CPU and RAM by") for line in dropdown.lines(r)) for r in (made(jobs=None), made(jobs=[]), (setattr(fanned, "programs", fanned.programs._replace(up=up - p.JOBS_FRESH_S - 1)), fanned.reading())[1])], [False] * 3)]

# ---- the top card: the worst thing first
hot, low = {"heat": 2}, dict(unplugged, percent=14, wh=10.0)
def verdict(battery=None, samples=None, **fields): return (lambda text, colour: (text, colour))(*dropdown.status(made(battery, samples, **fields)))
short = {"pressure": 82, "level": 2, "ram": 16e9, "swap_used": 0}
results += [check("fine, and the cores all taken but nothing late: green up to 8.3 tasks per core, orange past it", [verdict(), verdict(samples=[{"load": 9.1}]), verdict(samples=[{"load": 66.0}]), verdict(samples=[{"load": 68.0}]), verdict(samples=[{"load": 900.0}])],
                  [("Running well · nothing waits", figures.GREEN), ("Fully busy, still on time · 1 task waits for a core", figures.GREEN), ("Fully busy, still on time · 58 tasks wait for a core", figures.GREEN),
                   ("Fully busy, still on time · 60 tasks wait for a core", figures.ORANGE), ("Fully busy, still on time · 892 tasks wait for a core", figures.ORANGE)]),
            check("late comes first, then the battery, memory, heat", [verdict(low, delay=2.3, memory=short, **hot), verdict(low, delay=7.0), verdict(low, [{"mw": 36.0}], memory=short, **hot), verdict(memory=short, **hot), verdict(memory=dict(short, level=4)), verdict(**hot), verdict(heat=3)],
                  [("Running late · a click waits 2.3 s", figures.ORANGE), ("Running late · a click waits 7.0 s", figures.RED), ("Battery 14% · about 15 min left", figures.ORANGE), ("Short of memory · RAM pressure 82%", figures.ORANGE),
                   ("Short of memory · RAM pressure 82%", figures.RED), ("Hot · macOS is slowing the CPU", figures.ORANGE), ("Hot · macOS is slowing the CPU", figures.RED)]),
            check("a low battery that charges is no warning; no readings of heat or memory neither", [verdict(dict(charging, percent=9))[0], verdict(heat=None, memory=None)[0]], ["Running well · nothing waits"] * 2),
            check("under it the job behind it; a small one is not named, a | in a branch does not end the line", [shown(dropdown.status_lines(made(jobs=jobs)))[1:] for jobs in ([work.Work("Tests", "a|b", 280.0, 1)], [work.Work("Codex", None, 50.0, 1)], [work.Work("Codex", None, 49.0, 1)], [], None)],
                  [["Busiest job: Tests · a¦b · 2.8 cores"], ["Busiest job: Codex · 0.5 cores"], ["Nothing big is running"], ["Nothing big is running"], []]),
            check("running late: the last 10 minutes of it", (lambda lines: (len(lines), set(lines[-1].split(" | ")[0]) <= set(dropdown.BLOCKS + " ")))(dropdown.status_lines(made(delay=2.3, samples=[{"t": 990.0}, {"delay": 2.3}]))), (3, True))]

# ---- RAM and disk
def ram_card(**fields): return dropdown.ram_lines(made(**fields))
results += [check("RAM: the text colour while normal, the kernel's level in its colour, swapping when there is some", [
                [shown(ram_card())[0], coloured(ram_card()[0]), shown(ram_card())[-1]], [shown(ram_card(memory=short))[0], coloured(ram_card(memory=short)[0])],
                shown(ram_card(samples=[{"up": 960.0, "sw": 0}, {"sw": 400e6}]))[-1], shown(ram_card(memory=None))],
                  [["RAM pressure 30% · normal", plain_colour, "Last 10 min · highest 30% · no swapping"], ["RAM pressure 82% · warning", figures.YELLOW], "Last 10 min · highest 30% · swapping 10 MB/s", ["RAM pressure unavailable"]]),
            check("disk: beside the RAM heading, its own colour only when low; unread: the heading alone", (
                [dropdown.drawers(made(disk=(free, 494.4)))["@disk"][0] for free in (551.0, 22.4, 9.47)], ram_card(disk=(22.4, 494.4))[1].startswith("| image=@disk "), ram_card(disk=(22.4, 494.4))[1].endswith(" beside=true"),
                "@disk" in dropdown.drawers(made()), any("@disk" in line for line in ram_card())),
                  ([("Disk 551 GB free", None), ("Disk 22 GB free", figures.rgb(figures.ORANGE)), ("Disk 9.4 GB free", figures.rgb(figures.RED))], True, True, False, False))]

# ---- the jobs: what the busy programs are, and the branch they work in
listing = """  1     0   0.0   100 /sbin/launchd
 10     1   0.1   200 /bin/zsh
 20    10 150,5  1000 node /x/node_modules/vitest/vitest.mjs run
 21    20 120.0  2000 /opt/node/bin/node /x/node_modules/vitest/dist/worker.js
 30     1  90.0  3000 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --type=renderer
 31     1  30.0  3000 /Applications/Google Chrome.app/Contents/Frameworks/Helper.app/Contents/MacOS/Helper
 40     1  80.0  4000 /usr/bin/java -cp tla2tools.jar tlc2.TLC -workers 2 Spec.tla
 50     1  70.0  5000 (node)
 60     1  60.0  6000 python3 -I scripts/daily report.py
 70     1   4.9  7000 codex exec
garbage line"""
rows = work.parse_ps(listing)
folders = {10: "/x", 40: "/y/sub"}
asked = []
def place(folder): asked.append(folder); return {"/x": "checkout-flow", "/y/sub": "shop"}.get(folder)
found = work.jobs(rows, 4, folder=folders.get, place=place)
results += [check("ps read: a decimal comma, sizes in bytes, a line that is none left out", (len(rows), rows[2][:4]), (10, (20, 10, 150.5, 1024000))),
            check("jobs: processes of one tool and branch together, by the nearest parent's folder; an app by its bundle, without a branch; ended and small ones left out", found,
                  [work.Work("Tests", "checkout-flow", 270.5, 3072000), work.Work("Google Chrome", None, 120.0, 6144000), work.Work("Model check", "shop", 80.0, 4096000), work.Work("report.py", None, 60.0, 6144000)]),
            check("jobs: each folder is looked up once", len(asked), len(set(asked))),
            check("names: a script by its file, a known program, a simulator's own processes", [work.tool_name(command)[0] for command in (
                "node /a/scripts/next-ll.mts", "/opt/bin/codex exec", "/Library/Developer/CoreSimulator/Volumes/x/SpringBoard", "/usr/bin/clang -c x.m", "/usr/libexec/sysmond", "")],
                  ["next-ll.mts", "Codex", "iOS Simulator", "iOS build", "sysmond", "?"]),
            check("names: bundling and Metro told apart, a package by its name, a script called index by its folder too", [work.tool_name("node " + command)[0] for command in (
                "/a/node_modules/@expo/cli/build/src/index.js export:embed --platform ios", "node_modules/expo/bin/cli start --port 8081", "/a/node_modules/x/node_modules/@scope/tool/dist/index.js", "node_modules/.bin/tool", "scripts/report/index.mjs", "index.js")],
                  ["Bundling", "Metro", "@scope/tool", "tool", "report/index.mjs", "index.js"])]
work_dir = os.path.realpath(tempfile.mkdtemp())
def git_file(path, content):
    os.makedirs(os.path.dirname(work_dir + "/" + path), exist_ok=True)
    with open(work_dir + "/" + path, "w") as file: file.write(content)
git_file("main/.git/HEAD", "ref: refs/heads/main\n"); git_file("side/.git/HEAD", "ref: refs/heads/fix/late-timer\n"); git_file("loose/.git/HEAD", "1596104aa\n")
git_file("main/.git/worktrees/w1/HEAD", "ref: refs/heads/feature/checkout-flow\n"); git_file("trees/feature-checkout-fl-0123456789abcdef/.git", "gitdir: %s/main/.git/worktrees/w1\n" % work_dir)
git_file("trees/0123456789ab-81090/.git", "gitdir: %s/main/.git/worktrees/w2\n" % work_dir)
os.makedirs(work_dir + "/main/src/deep")
at = lambda path, **how: work.place_of(work_dir + "/" + path, **how)
guard = {"may_read": lambda folder: "/main" not in folder}
results += [check("places: the branch without its prefix; the project on its main branch or on none; a worktree's branch; none outside a repository",
                  [at("main/src/deep"), at("side"), at("loose"), at("trees/feature-checkout-fl-0123456789abcdef"), at("nothing"), work.place_of("")], ["main", "late-timer", "loose", "checkout-flow", None, None]),
            check("places macOS guards are not opened: a worktree goes by its folder's name, or its project where that is only a code, the main folder by its own", [at("trees/feature-checkout-fl-0123456789abcdef", **guard), at("trees/0123456789ab-81090", **guard), at("main", **guard)], ["checkout-fl", "main", "main"]),
            check("a guarded folder may be read only with its permission or full disk access", [work.may_read(work.HOME + "/" + folder, permitted=lambda service: service in granted) for folder, granted in (
                ("Documents/x", ()), ("Documents/x", (work.GUARDED["Documents"],)), ("Desktop", (work.GUARDED["Documents"],)), ("Downloads/y", (work.FULL_ACCESS,)), (".t3/worktrees/x", ()))] + [work.may_read("/Volumes/USB/x"), work.may_read("/tmp/x")],
                  [False, True, False, True, True, False, True]),
            check("asking macOS whether a folder may be read answers yes or no, and shows nothing", isinstance(work.permitted(work.FULL_ACCESS), bool), True),
            check("this process's own folder is found; another user's is not", (work.folder_of(os.getpid()) == os.getcwd(), work.folder_of(1)), (True, None))]

# ---- the T3 Code threads behind the processes
t3_database = work_dir + "/state.sqlite"
with sqlite3.connect(t3_database) as made_up:
    made_up.execute("CREATE TABLE projection_projects (project_id TEXT PRIMARY KEY, title TEXT)")
    made_up.execute("CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT PRIMARY KEY, project_id TEXT, title TEXT, payload_json TEXT)")
    made_up.execute("INSERT INTO projection_projects VALUES ('shop', 'Shop')")
    for thread, title, relation, parent in (("main", "Checkout | flow", None, None), ("helper", "Review", "subagent", "main"), ("deep", "Check", "subagent", "helper"),
                                            ("fork", "Other way", "fork", "main"), ("orphan", "Lost parent", "subagent", "gone"), ("idle", "Quiet", None, None)):
        made_up.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?, 'shop', ?, ?)", (thread, title, json.dumps({"lineage": {"relationshipToParent": relation, "parentThreadId": parent}})))
made_up.close()
with open(work_dir + "/not-a-database", "w") as f: f.write("text " * 300)
sqlite3.connect(work_dir + "/empty.sqlite").close()
running = work.parse_ps("""  1     0   0.0   100 /sbin/launchd
 10     1   2.0   200 claude --output-format stream-json
 11    10   0.0   100 /bin/zsh -c pnpm test
 12    11 150.0  1000 node /x/node_modules/vitest/vitest.mjs run
 13    12  90.0  1000 (node)
 20     1 120.0  2000 node /x/node_modules/.bin/tsc
 21     1  40.0  2000 node /x/node_modules/vitest/vitest.mjs run
 30     1   1.0  3000 claude --output-format stream-json
 40     1  80.0  4000 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome
 41     1   3.0  4000 /usr/libexec/trustd
 50     1  60.0  5000 node server.mjs""")
ids = {10: "main", 12: "main", 13: "main", 20: "helper", 21: "deep", 30: "idle", 50: "another T3"}
threads.MACHINE_FILE = work_dir + "/environment-id"
machine = "0a1b2c3d-0000-4000-8000-00000000000a"
with open(threads.MACHINE_FILE, "w") as f: f.write(machine + "\n")
used = threads.usage(running, own_id=ids.get, lookup=lambda found: threads.sidebar_threads(found, t3_database))
labelled = subprocess.Popen([sys.executable, "-c", "import time; print(1, flush=True); time.sleep(30)"], env={"T3CODE_THREAD_ID": "thread:1", "OTHER": "x"}, stdout=subprocess.PIPE)
plain = subprocess.Popen(["/bin/sleep", "30"], env={"T3CODE_THREAD_ID": "thread:1"})
labelled.stdout.readline()
read_ids = threads.thread_id(labelled.pid), threads.thread_id(plain.pid), threads.thread_id(1)
through_parent = threads.owners([(labelled.pid, 1, 0, 0, ""), (plain.pid, labelled.pid, 0, 0, ""), (1, 0, 0, 0, "")])
for process in (labelled, plain): process.kill(); process.wait()
labelled.stdout.close()
busy_reading = made(threads=used, jobs=work.jobs(running, 10, folder=lambda pid: None))
quiet_reading = made(threads=used._replace(threads=[used.threads[-1]]), jobs=busy_reading["jobs"])
app_reading = made(threads=used._replace(others=[work.Work("Google Chrome", None, 900.0, 1)]), jobs=busy_reading["jobs"])
results += [check("threads: the id in a process's own environment; hidden for macOS's own programs and another user's", read_ids, ("thread:1", None, None)),
            check("threads: a process without one belongs to its nearest parent's thread", through_parent, {labelled.pid: "thread:1", plain.pid: "thread:1"}),
            check("threads: helpers count as the sidebar thread that started them, a fork as its own, a lost parent leaves the helper",
                  threads.sidebar_threads(["main", "helper", "deep", "fork", "orphan", "unknown"], t3_database),
                  {"main": ("main", "Checkout | flow", "Shop"), "helper": ("main", "Checkout | flow", "Shop"), "deep": ("main", "Checkout | flow", "Shop"), "fork": ("fork", "Other way", "Shop"), "orphan": ("orphan", "Lost parent", "Shop")}),
            check("threads: no database, not one, or without T3's tables: no answer, and none is made", (
                [threads.sidebar_threads(["main"], work_dir + name) for name in ("/none.sqlite", "/not-a-database", "/empty.sqlite")], os.path.exists(work_dir + "/none.sqlite")), ([None] * 3, False)),
            check("threads: CPU and memory over all of a thread's processes, what it runs busiest first, ended ones left out", used.threads,
                  [threads.Thread("Checkout | flow", "Shop", 312.0, 5300 * 1024, ["Tests", "Typecheck"], machine + "/main"), threads.Thread("Quiet", "Shop", 1.0, 3000 * 1024, [], machine + "/idle")]),
            check("threads: a link to a thread, its id percent-encoded; none without this Mac's machine id, or with something else in its place",
                  [threads.link("mcp:launch:a/b%3A", file) for file in (threads.MACHINE_FILE, work_dir + "/none", work_dir + "/not-a-database")], [machine + "/mcp%3Alaunch%3Aa%2Fb%253A", "", ""]),
            check("threads: the rest, a thread this T3 does not know included", ([job.name for job in used.others], used.others_percent), (["Google Chrome", "server.mjs"], 143.0)),
            check("threads: none running, or T3's database unread: no answer", (threads.usage(running, own_id=lambda pid: None), threads.usage(running, own_id=ids.get, lookup=lambda found: None)), (None, None)),
            check("the card names the busy threads and sums up the rest; an idle thread is left out", (shown(dropdown.using_lines(busy_reading)), dropdown.using_rows(busy_reading)),
                  (["CPU and RAM by thread"], [("Checkout | flow", "", 3.12 / 8, "3.1 cores · 5 MB", False, machine + "/main"), ("Everything else", "Google Chrome, server.mjs", 1.43 / 8, "1.4 cores", True, "")])),
            check("the card keeps to its rows with many threads", len(dropdown.using_rows(made(threads=used._replace(threads=used.threads[:1] * 9)))), dropdown.JOBS + 1),
            check("no thread busy, or no T3 Code: the card shows the jobs as before", [(shown(dropdown.using_lines(r)), dropdown.using_rows(r)[0].name) for r in (quiet_reading, dict(busy_reading, threads=None))],
                  [(["CPU and RAM by job"], "Tests")] * 2),
            check("the top card names the busiest thread, or an app that uses more", [shown(dropdown.status_lines(r))[1] for r in (busy_reading, app_reading, quiet_reading)],
                  ["Busiest thread: Checkout ¦ flow · 3.1 cores", "Busiest job: Google Chrome · 9.0 cores", "Busiest job: Tests · 1.9 cores"]),
            check("the larger view: every thread with what it runs and its project, the rest, then the processes",
                  [(section["title"], section["side"], section["under"], [(row["name"], row["note"], row["figures"]) for row in section["rows"]][:3]) for section in dropdown.detail(busy_reading)],
                  [("CPU and RAM by thread", "1 busy · 1 idle", True, [("Checkout | flow", "Tests, Typecheck · Shop", "3.1 cores · 5 MB"), ("Quiet", "Shop", "idle · 3 MB"), ("Everything else", "Google Chrome, server.mjs", "1.4 cores")]),
                   ("CPU and RAM by process", "by tool and branch", False, [("Tests", "", "1.9 cores · 3 MB"), ("Typecheck", "", "1.2 cores · 2 MB"), ("Google Chrome", "", "0.8 cores · 4 MB")])]),
            check("the larger view without T3 Code: the processes alone; before the first reading: none", ([section["title"] for section in dropdown.detail(dict(busy_reading, threads=None))], dropdown.detail(made(jobs=None))), (["CPU and RAM by process"], None)),
            check("the larger view reaches another Mac unchanged", peers.detail_rows(json.loads(json.dumps(dropdown.detail(busy_reading)))), dropdown.detail(busy_reading)),
            check("another Mac's link is kept only when it names a thread and nothing more", [peers.thread_link(value) for value in (
                machine + "/mcp%3Aa", None, "", 7, "https://x.example", machine, machine + "/a?prompt=x", machine + "/a b", machine + "/a/b", machine + "/-", "../" + machine + "/a", machine + "/a\n")],
                  [machine + "/mcp%3Aa"] + [""] * 8 + [machine + "/-"] + [""] * 2),
            check("anything else from another Mac is no larger view", [peers.detail_rows(value) for value in (None, [], "text", [{"title": "x"}], [{"title": "x", "side": "", "under": True, "rows": [{"name": "a", "note": "", "share": "wide", "figures": "", "outside": False}]}])], [None] * 5)]

# ---- the dropdown drawn as cards
sample = ["Fans 2,500 rpm · 32% of max speed · heat fair | color=#30d158 size=13", "---",
          "CPU load 5.2 · 0.3× cores | color=#30d158 size=13", "| image=@cores width=100 height=30", "3 of 18 cores busy · CPU 15 W | size=12 " + dropdown.TEXT,
          "▁▂▃▄▅▆▇█  ▁ | font=Menlo size=12 trim=false color=#30d158", "Last 10 min · full bar = 18 cores | size=11 " + dropdown.MUTED, "---",
          "Last 48 hours · T3 did not freeze | size=13 " + dropdown.TEXT, "| image=@chart width=50 height=20 href=file:///x.html webview=true webvieww=640 webviewh=344",
          "When T3 freezes · last 7 days | " + dropdown.TEXT, "--Most freezes: none | size=13", "--Open data folder | href=file:///d/", "---",
          "CPU and RAM by job | size=13 " + dropdown.TEXT + " more=true " + dropdown.ACTIVITY_MONITOR, "| image=@cores width=100 height=30"]
drawings = []
drawers = {"@cores": ((1,), lambda view, dark: drawings.append(("@cores", view.width, view.height)) or view.fill(0, 0, 20, 20, (255, 0, 0, 255))),
           "@chart": ((1,), lambda view, dark: drawings.append(("@chart", view.width, view.height)))}
out = cards.assemble(sample, drawers, True)
cards_only = [line for line in out if line.startswith("| image=")]
again = cards.assemble(sample, drawers, True)
first_card = base64.b64decode(cards_only[1].split("image=")[1].split(" ")[0])
results += [check("each section becomes one card; a row with a submenu stays a native row with its submenu, after its card",
                  [("card" if line.startswith("| image=") else line.split(" | ")[0]) for line in out],
                  ["card", "card", "card", "When T3 freezes · last 7 days", "--Most freezes: none", "--Open data folder", "card"]),
            check("a card takes its section's click: the chart opens larger, the jobs open Activity Monitor; others have none",
                  [("href=file:///x.html webview=true webvieww=640 webviewh=344" in c, "bash=/usr/bin/open" in c) for c in cards_only],
                  [(False, False), (False, False), (True, False), (False, True)]),
            check("a card with a larger view says so to the page", [cards.parse(c)[1].get("more") for c in cards_only], [None, None, None, "true"]),
            check("cards are PNGs as wide as the card, drawings get their size in pixels", (first_card[:8], cards_only[1].split(" ")[2], ("@cores", 200, 60) in drawings, ("@chart", 100, 40) in drawings),
                  (b"\x89PNG\r\n\x1a\n", "width=%d" % cards.WIDTH, True, True)),
            check("an unchanged section is not drawn again", (again == out, len(drawings)), (True, 3)),
            check("SwiftBar lines read back", [cards.parse("Text · more | color=#1,#2 size=11"), cards.parse("| image=@x width=1 height=2")],
                  [("Text · more", {"color": "#1,#2", "size": "11"}), ("", {"image": "@x", "width": "1", "height": "2"})]),
            check("long notes wrap after a dot, long lines end in an ellipsis", (cards._wrap("aaaa · bbbb · cccc", atlas["note"], cards._width("aaaa · bbbb ·", atlas["note"]) + 1),
                                                                             cards._fit("abcdefgh", atlas["text"], cards._width("abc…", atlas["text"]))),
                  (["aaaa · bbbb ·", "cccc"], "abc…")),
            check("characters a font lacks: without the accent, a plain quote or dash, else a ?", [cards._known(text, atlas["text"]) for text in ("node ✓", "Été à l’école — “ok”")], ["node ?", "Ete a l'ecole – \"ok\""])]
head_placed = []
head_card = cards.render(["RAM pressure 57% · warning | size=13 color=#ffd60a", "| image=@disk width=110 height=18 beside=true", "note | size=11"],
                         {"@disk": ((1,), lambda view, dark: head_placed.append((view.x, view.y, view.width, view.height, view.font is atlas["head"])))}, True, atlas)
head_alone = cards.render(["RAM pressure 57% · warning | size=13 color=#ffd60a", "note | size=11"], {}, True, atlas)
long_head = cards.render(["RAM pressure 57% · warning and a heading far too long to share its line with anything | size=13 tooltip=x", "| image=@disk width=110 height=18 beside=true"],
                         {"@disk": ((1,), lambda view, dark: head_placed.append((view.x, view.y, view.width, view.height, None)))}, True, atlas)
results += [check("a drawing beside a heading: on its line after the text and the gap, in its font, no extra height",
                  (head_placed[0][0], head_placed[0][1], head_placed[0][2:], head_card[2] == head_alone[2]),
                  (round(cards.PAD_X * 2 + cards._width("RAM pressure 57% · warning", atlas["head"]) + cards.BESIDE_GAP * 2), (cards.MARGIN + cards.PAD_Y) * 2, (220, 36, True), True)),
            check("a long heading is cut short to leave room for the drawing and the ⓘ", head_placed[1][0] + head_placed[1][2] <= (cards.WIDTH - cards.PAD_X - cards.INFO_D - cards.INFO_GAP) * 2, True)]
real_png, chart.Canvas.png_base64 = chart.Canvas.png_base64, lambda canvas: canvas
bars_card = cards.render(["RAM | size=13", "█ █ | font=Menlo size=12 color=#30d158"], {}, True, atlas)[0]
chart.Canvas.png_base64 = real_png
bars_y = (cards.MARGIN + cards.PAD_Y + 18 + cards.BAR_H - 1) * 2
results += [check("a row of bars spans the card's inner width, a reading that is missing leaves its place empty",
                  [pixel(bars_card, x, bars_y) == (48, 209, 88) for x in (cards.PAD_X * 2, cards.WIDTH, (cards.WIDTH - cards.PAD_X) * 2 - 3, (cards.WIDTH - cards.PAD_X) * 2 + 2)], [True, False, True, False])]
corner = chart.Canvas(40, 40, atlas["text"], background=(30, 30, 32)); cards._shape(corner, cards.COLOURS[True])
results += [check("a card's margin and corner are clear, its middle is solid", (corner.pixels[3], corner.pixels[(cards.MARGIN * 2 * 40) * 4 + 3], corner.pixels[(20 * 40 + 20) * 4 + 3]), (0, 0, 255)),
            check("see-through colours mix with a card's background", chart.Canvas(1, 1, atlas["text"], background=(0, 0, 0)).solid((255, 255, 255, 51)), (51, 51, 51, 255))]
before = p.Monitor(write=[].append, power=FakePower([], charging))
before.memory, before.heat, before.core_busy = p.memory_stats(), 1, [50] * before.cores
before.tick(time.time(), up)
plain = before.body
before.draw_cards(True); before.tick(time.time(), up + 0.5)
results += [check("before the first cards: plain rows, the drawings left out", ("@cpu" in plain, plain.split("\n")[0].startswith(("Running well", "Fully busy"))), (False, True)),
            check("once the worker drew cards, the dropdown is the cards", (before.body == before.drawn.body, before.body.startswith("| image=")), (True, True)),
            check("the dropdown counts as open while its menu window was seen in the last 3 s", [
                (setattr(before, "menu_windows", (count, at)), before.dropdown_open(10.0))[1] for count, at in ((1, 9.0), (0, 9.5), (1, 6.0))], [True, False, False])]

# ---- one reading, one set of figures: the tab's pill, the cards and the page
class Moving(FakePower):
    """Watts that change with every reading, the charger's and the whole Mac's never the same."""
    def __init__(self): self.at, self.system_w, self.state = 40.0, 60.0, dict(charging, battery_w=0.0, rating=None)
    def watts_in(self): self.at += 7.0; return self.at
one_reading = p.Monitor(write=[].append, power=Moving(), peer_config={
    "name": "MacBook Pro", "address": "100.64.0.1", "port": 1, "token": "t", "peers": [{"name": "MacBook Air", "address": "100.64.0.2"}]})
one_reading.memory, one_reading.heat = p.memory_stats(), 1
one_reading.report = {"computed_at": 1.0, "conditions": None, "timeline": dict(tl, power_mean=20.0, power_count=1)}
one_reading.tick(time.time(), up)
one_reading.draw_cards(True)
drawn_w = one_reading.samples[-1]["w"]
one_reading.tick(time.time(), up + 5)                                  # a newer reading the worker has not drawn yet
newer_w = one_reading.samples[-1]["w"]
page_now = one_reading.web_state()
own_tab = next(tab for tab in page_now["tabs"] if tab["key"] == "this")
still_reading = one_reading.drawn.still.reading()
written = "%d W" % drawn_w
results += [check("a newer reading moves the menu bar, not the tab alone: the tab keeps the cards' reading until they are drawn again",
                  (newer_w != drawn_w, one_reading.header[0][0].endswith("· %dW" % newer_w), own_tab["pill"][0][0].endswith("· %dW" % drawn_w), page_now["bodies"]["this"] == one_reading.drawn.body),
                  (True, True, True, True)),
            check("the charger's watts, and the Mac's over the 48 hours: one figure, and the highest never under it",
                  ("Charger gives %s: all of it runs the Mac" % written in shown(dropdown.battery_lines(still_reading)), dropdown.days_captions(still_reading)["power"].startswith("Power · now %s · average " % written),
                   dropdown.days_captions(still_reading)["power"].split("highest ")[1] in (written, "60 W")), (True, True, True)),   # 60 W: the SMC's own reading, as recorded
            check("the Mac's watts add up with the charger's and the battery's as written; the SMC's own only on battery or without the battery's flow",
                  [figures.mac_watts_shown(*args) for args in ((60.4, {"battery_w": 10.6}, 55.0), (70.0, {"battery_w": -20.0}, 80.0), (44.0, {"battery_w": 0.3}, 52.1), (0.0, {"battery_w": -9.0}, 9.4), (44.0, None, 52.1))],
                  [49, 90, 44.0, 9.4, 52.1]),
            check("a copy kept for drawing holds no earlier copy", [getattr(one_reading.still, name) for name in ("still", "drawn", "body_drawn", "peer_drawn")], [None] * 4)]
one_reading.draw_peer_cards(True)
peer_pill, peer_body, _, _ = one_reading.drawn_for_peer(True)
results += [check("another Mac gets the pill of the reading its cards were drawn from", (peer_pill, peer_body.startswith("| image=")), (one_reading.still.own_pill(), True))]
waiting = p.Monitor(write=[].append, power=False)
began = time.monotonic(); waiting.wait_for_cards(); waited = time.monotonic() - began
results += [check("a page that opens before anything is drawn waits a moment, not for ever", (waiting.wake.is_set(), p.FRESH_WAIT_S <= waited < p.FRESH_WAIT_S + 1), (True, True))]

# ---- drawing never waits for a program: on an overloaded Mac one `ps` can take many seconds
started = []
real_run, p.run = p.run, lambda *command, **_: started.append(command)
alone = p.Monitor(write=[].append, power=False)
alone.menu_windows = (1, float("inf"))                                 # the dropdown stays open
alone.tick(time.time(), up)
threading.Thread(target=alone.draw_loop, daemon=True).start()
first_drawn = wait_for(lambda: alone.drawn is not None)
alone.tick(time.time(), up + 5)
second_drawn = wait_for(lambda: alone.drawn.still is alone.still)
p.run = real_run
results += [check("the drawing thread draws every reading while the dropdown is open, and starts no program", (first_drawn, second_drawn, alone.core_ticks is not None, started), (True, True, True, []))]

# ---- a restart keeps every reading
saved_state, p.STATE_FILE = p.STATE_FILE, tempfile.mkdtemp() + "/state.json"
one_reading.tick(time.time(), up + 10)
try: one_reading.stop()
except SystemExit as stopped: stop_code = stopped.code
next_run = p.Monitor(write=[].append, power=False)
next_run.samples = json.load(open(p.STATE_FILE))["samples"]
p.STATE_FILE = saved_state
results += [check("stopped for a restart: every reading up to the last is saved, so the 10-minute graphs get no hole", (stop_code, len(next_run.samples), next_run.samples[-1]["w"]), (0, 3, one_reading.samples[-1]["w"]))]

# ---- the whole Mac's watts: history, chart, card
pd = tempfile.mkdtemp()
saved = (h.DATA_DIR, h.STATE_FILE, h.STALLS_FILE, h.STALL_LOG)
h.DATA_DIR, h.STATE_FILE, h.STALLS_FILE, h.STALL_LOG = pd, pd + "/state.json", pd + "/t3-stalls.csv", pd + "/stalls.ndjson"
pnow = float(int(time.time()) // B * B + 700)
P0 = pnow - 3 * 3600 - 700                                           # on a bucket boundary, 3 h ago
for i in range(240): h.record(P0 + i * 5, 10, gap=5.0, delay=0.01)                     # 20 min without watts (rows from before the column)
for i in range(240): h.record(P0 + B + i * 5, 10, gap=5.0, delay=0.01, power=20.0 if i % 2 else 30.0)   # 20 min at 20 and 30 W
h.record(P0 + 2 * B + 30, 10, gap=5.0, delay=0.01, power=95.4)                        # one spike
h.record(P0 + 2 * B + 35, 10, gap=5.0, delay=0.01, power=5.0)
report = h.summary(pnow)
ptl = report["timeline"]
pb = lambda ts: int((ts - ptl["first_bucket"]) // B)
pm = lambda ts: int((ts - ptl["first_minute"]) // 60)
results += [check("power column: none in rows from before it", (ptl["power"][pb(P0 + 10)], ptl["power_peaks"][pb(P0 + 10)]), (None, None)),
            check("power per bucket: the average and the highest reading", (ptl["power"][pb(P0 + B + 10)], ptl["power_peaks"][pb(P0 + B + 10)]), (25.0, 30.0)),
            check("power per bucket: a spike lifts the highest, barely the average", (ptl["power"][pb(P0 + 2 * B + 30)], ptl["power_peaks"][pb(P0 + 2 * B + 30)]), (50.2, 95)),
            check("power per minute: average, highest and how many readings", (ptl["minute_power"][pm(P0 + B + 2)], ptl["minute_power_peaks"][pm(P0 + B + 2)], ptl["minute_power_counts"][pm(P0 + B + 2)]), (25.0, 30.0, 12)),
            check("power over the window: the mean of every reading, and how many there are", (ptl["power_mean"], ptl["power_count"], sum(ptl["power_counts"])), (round((240 * 25.0 + 100.4) / 242, 1), 242, 242)),
            check("power arrays line up with the load arrays", (len(ptl["power"]), len(ptl["minute_power"])), (len(ptl["peaks"]), len(ptl["minutes"]))),
            check("power scale: the first step at or above the peak", [chart.power_top(v) for v in ([None], [9.9], [10.0], [31], [95], [None, 140.2], [999])], [10, 10, 10, 40, 100, 150, 400])]
ppage = chart.page(ptl, 18, figures.load_limits(18), (1, 5))
pdata = json.loads(ppage[ppage.index("const D = ") + 10:ppage.index(";\nconst RANGES")])
results += [check("the page carries the minute watts and their reading counts, so a bar weighs every reading alike", (
                pdata["power"] == ptl["minute_power"], pdata["powerCounts"] == ptl["minute_power_counts"], pdata["powerPeaks"] == ptl["minute_power_peaks"], pdata["powerSteps"][0]),
                  (True, True, True, 10))]
captions = dropdown.days_captions(made(charging, [{"load": 4.0, "w": 0.0, "mw": 21.24, "bp": 77}], timeline=dict(ptl, battery=[None, 40, 90])))
results += [check("48 hours, a title per plot: now, the average, the highest and the lowest", captions,
                  {"load": "Load · now 4.0 · highest 10", "power": "Power · now 21 W · average %s · highest 95 W" % figures.fmt_watts(ptl["power_mean"]), "battery": "Battery · now 77% · lowest 40%"}),
            check("a figure of now can be the highest or the lowest itself", [text.split(" · ")[-1] for text in dropdown.days_captions(made(charging, [{"load": 700.0, "w": 0.0, "mw": 120.0, "bp": 12}], timeline=dict(ptl, battery=[40]))).values()],
                  ["highest 700", "highest 120 W", "lowest 12%"]),
            check("48 hours without watts or a battery: the load alone", list(dropdown.days_captions(made(timeline=dict(ptl, power_mean=None)))), ["load"]),
            check("the 48-hour card opens the larger chart; its heading counts the freezes; the freezes' submenu only when there were some", [
                (shown(card)[0], "href=file://" in card[1], [line.split(" · ")[0] for line in card[2:3]]) for card in (dropdown.days_lines(made(timeline=dict(ptl, freezes=freezes), conditions=conditions)) for freezes, conditions in (
                    ([], report["conditions"]), ([[1, 7.0]], dict(report["conditions"], freezes=1)), ([[1, 7.0], [2, 2.1]], dict(report["conditions"], freezes=9))))],
                  [("Last 48 hours", True, []), ("Last 48 hours · T3 froze 1 time", True, ["What makes T3 freeze"]), ("Last 48 hours · T3 froze 2 times", True, ["What makes T3 freeze"])]),
            check("before the first summary, and when the history cannot be read", [shown(dropdown.days_lines(made()))[0], shown(dropdown.days_lines(made(error="disk | full")))[0]], ["Last 48 hours · loading…", "History unavailable: disk ¦ full"]),
            check("the whole Mac's watts: the SMC's reading, else charger less battery charging, else the battery's on battery", [
                figures.mac_watts(21.0, 54.0, {"plugged": True, "battery_w": 33.0}), figures.mac_watts(None, 54.0, {"plugged": True, "battery_w": 33.0}),
                figures.mac_watts(None, 0.0, {"plugged": True, "battery_w": -9.5}), figures.mac_watts(None, None, {"plugged": False, "battery_w": -9.5})], [21.0, 21.0, 9.5, 9.5]),
            check("the whole Mac's watts: unknown, never a guess, without the charger's reading while plugged in or without the battery's", [
                figures.mac_watts(None, None, {"plugged": True, "battery_w": 30.0}), figures.mac_watts(None, None, {"plugged": True, "battery_w": -10.0}),
                figures.mac_watts(None, 54.0, None), figures.mac_watts(None, 54.0, {"plugged": True, "battery_w": None})], [None, None, None, None])]
h.DATA_DIR, h.STATE_FILE, h.STALLS_FILE, h.STALL_LOG = saved

metered = p.Monitor(write=[].append, power=FakePower([54.0] * 6, charging))
metered.power.system_w = 20.6
metered.memory, metered.heat = p.memory_stats(), 1
for second in range(6): metered.tick(time.time(), up + second)
results += [check("the SMC's system watts are averaged per reading and queued for the history", (metered.samples[-1]["mw"], metered.rows.queue[-1][2]["power"]), (20.6, 20.6))]
metered.report = report
metered.programs = p.Programs([work.Work("Tests", "x", 280.0, 1)], None, up + 6)
mlines = dropdown.lines(metered.reading())

# ---- tooltips: an ⓘ on every card, the explanation when the pointer rests on it
heads = [line for line in mlines if line != "---" and (mlines.index(line) == 0 or mlines[mlines.index(line) - 1] == "---")]
results += [check("every section's first line carries a tooltip", [line.split(" | ")[0][:20] for line in heads if ' tooltip="' not in line], []),
            check("tooltips have no double quote inside and break lines with \\n", all(line.split(' tooltip="', 1)[1].count('"') == 1 and "\\n" in line for line in heads), True),
            check("the CPU tooltip names this Mac's cores", "past %d, the rest wait" % metered.cores in next(line for line in heads if line.startswith("CPU load")), True),
            check("tooltips stay short: at most 7 lines, none longer than TIP_LINE_MAX (macOS wraps longer ones)", [name for name in dir(dropdown) if name.endswith("_TIP") and (
                len(getattr(dropdown, name).split("\n")) > 7 or max(len(line) for line in (getattr(dropdown, name) % 99 if name == "CPU_TIP" else getattr(dropdown, name)).split("\n")) > dropdown.TIP_LINE_MAX)], []),
            check("quoted parameters keep their spaces and their \\n, as SwiftBar reads them", cards.parse('Text | color=#1 tooltip="a b\\nc · d" size=11 x=\'e f\''),
                  ("Text", {"color": "#1", "tooltip": "a b\\nc · d", "size": "11", "x": "e f"})),
            check("an unclosed quote runs to the end of the line", cards.parse('T | tooltip="a b'), ("T", {"tooltip": "a b"}))]
tipped = cards.assemble(["Delay 0.1 s · on time | color=#30d158 size=13" + dropdown.tip("What it is\nHow it works"), "note | size=11"], {}, True)
plain_card = cards.assemble(["Delay 0.1 s · on time | color=#30d158 size=13", "note | size=11"], {}, True)
results += [check("a card takes its first line's tooltip, as SwiftBar reads it", cards.parse(tipped[0])[1].get("tooltip"), "What it is\\nHow it works"),
            check("a card without a tooltip has none", "tooltip" in cards.parse(plain_card[0])[1], False)]
icon_card = cards.render(["Delay | size=13" + dropdown.tip("x")], {}, True, atlas)
bare_card = cards.render(["Delay | size=13"], {}, True, atlas)
results += [check("the ⓘ is drawn on a card with a tooltip only, at the same size", (icon_card[0] != bare_card[0], icon_card[1:] == bare_card[1:]), (True, True)),
            check("a long heading stops before the ⓘ", cards.render(["W" * 200 + " | size=13" + dropdown.tip("x")], {}, True, atlas) != cards.render(["W" * 200 + " | size=13"], {}, True, atlas), True)]

# ---- formatting
results += [check("swap rate over the window", figures.swap_rate([{"up": 0, "sw": 0}, {"up": 40, "sw": 100e6}, {"up": 100, "sw": 400e6}], 60), 5.0),
            check("swap rate: counter reset", figures.swap_rate([{"up": 40, "sw": 900e6}, {"up": 100, "sw": 400e6}], 60), None),
            check("swap rate: one sample", figures.swap_rate([{"up": 100, "sw": 400e6}], 60), None),
            check("rate format", (figures.fmt_rate(0), figures.fmt_rate(9.94), figures.fmt_rate(95.4)), ("0.0 MB/s", "9.9 MB/s", "95 MB/s")),
            check("delay format, rounded down in steps", [figures.fmt_delay(v) for v in (1, 1.6, 9.9, 12, 48, 59.9, 60, 119, 1213)], ["1s", "1s", "9s", "10s", "45s", "55s", "1m", "1m", "20m"])]
rows7 = [{"name": "Delay 5 s or more", "hours": 1.2, "freezes": 28}, {"name": "RAM under pressure", "hours": 34.0, "freezes": 65},
         {"name": "Mac hot", "hours": 0.0, "freezes": 0}, {"name": "Load above 400", "hours": 5.5, "freezes": 44},
         {"name": "Swapping to disk", "hours": 0.1, "freezes": 3}, {"name": h.NO_CONDITION, "hours": 57.1, "freezes": 36}]
card, items = dropdown.freeze_card({"since": 0, "hours": 100.0, "unmatched": 0, "freezes": 120, "rows": rows7})
R, O2, G2 = figures.rgb(figures.RED), figures.rgb(figures.ORANGE), figures.rgb(figures.GREEN)
results += [check("freeze card: the count, the worst slow-down against calm, the rows, what is missing, what a freeze is", [line.split(" | ")[0] for line in untip(card)],
                  ["T3 froze 120 times in 7 days", "Most often with delay 5 s or more: 37× as often as when calm", "| image=@freezes width=476 height=72",
                   "Not long enough to judge: swapping to disk (6 min) · not seen: Mac hot", "A freeze: T3's server stuck for 2 s or more · bar: freezes per hour"]),
            check("freeze card heading takes the worst row's colour", card[0].split("color=")[1].split()[0], figures.RED),
            check("freeze rows: worst first, calm among them by its rate; bar against the worst; how often, in words; 10× calm red, 3× orange",
                  [(name, round(share, 3), label, colour) for name, share, label, colour in items],
                  [("Delay 5 s or more", 1.0, "28 in 1.2 h · 1 every 3 min", R), ("Load above 400", 0.343, "44 in 5.5 h · 1 every 8 min", R),
                   ("RAM under pressure", 0.082, "65 in 34 h · 1 every 31 min", O2), (h.NO_CONDITION, 0.027, "36 in 57 h · 1 every 1.6 h", G2)]),
            check("no freezes: said in green, rows with their hours, empty bars", (lambda c: (untip(c[0][0]), [(n, s_, l) for n, s_, l, _ in c[1]]))(
                      dropdown.freeze_card({"since": 0, "hours": 50.0, "unmatched": 0, "freezes": 0, "rows": [{"name": "RAM under pressure", "hours": 11.6, "freezes": 0}, {"name": h.NO_CONDITION, "hours": 113.3, "freezes": 0}]})),
                  ("T3 did not freeze in 7 days | color=%s size=13" % figures.GREEN, [("Calm (none of these)", 0, "0 in 113 h"), ("RAM under pressure", 0, "0 in 12 h")])),
            check("freezes only when calm, or only under a slow-down", [untip(dropdown.freeze_card({"since": 0, "hours": 50.0, "unmatched": 0, "freezes": f, "rows": [
                      {"name": "RAM under pressure", "hours": 10.0, "freezes": ram}, {"name": h.NO_CONDITION, "hours": 40.0, "freezes": calm}]})[0][1]).split(" | ")[0] for f, ram, calm in ((3, 0, 3), (2, 2, 0))],
                  ["Most often when calm: no slow-down to blame", "Most often with RAM under pressure · never when calm"]),
            check("hours in words", [figures.fmt_hours(v) for v in (0.04, 0.5, 1.58, 9.96, 57.1)], ["2 min", "30 min", "1.6 h", "10 h", "57 h"])]
drawn_rows = []
class RowView:
    width = 952
    def fill(self, x0, y0, x1, y1, rgba): drawn_rows.append(("fill", x0, x1, rgba[:3]))
    def text_width(self, text, font=None): return 10 * len(text)
    def text(self, x, y, text, rgb, font=None, under=None): drawn_rows.append(("text", x, y, text))
p.bars.rows(RowView(), [("RAM", 1.0, "2 in 21 h", (1, 2, 3)), ("Calm", 0.25, "4 in 134 h", (4, 5, 6))], {"height": 30}, True)
results += [check("freeze rows drawn: name, track, bar by share, label; one row under the other",
                  drawn_rows, [("text", 0, 3, "RAM"), ("fill", 60, 832, (58, 58, 60)), ("fill", 60, 832, (1, 2, 3)), ("text", 852, 3, "2 in 21 h"),
                               ("text", 0, 39, "Calm"), ("fill", 60, 832, (58, 58, 60)), ("fill", 60, 253, (4, 5, 6)), ("text", 852, 39, "4 in 134 h")])]
freezer = p.Monitor(write=[].append, power=False)
freezer.report = {"computed_at": 1.0, "conditions": {"since": 0, "hours": 100.0, "unmatched": 0, "freezes": 120, "rows": rows7}}
freezer.draw_freeze_card(True)
first_image = freezer.freeze_image
freezer.draw_freeze_card(True)
results += [check("the worker draws the freeze card once per summary and appearance", (bool(first_image and first_image[0]), freezer.freeze_image is first_image, freezer.freeze_key), (True, True, (1.0, True))),
            check("the submenu holds the card as one image, then the data folder", [line.split("=")[0] for line in dropdown.days_lines(made(timeline=tl, conditions=freezer.report["conditions"], freeze_image=("PNG", 500, 150)))[-3:]],
                  ["What makes T3 freeze · last 7 days | color", "--| image", "--Open data folder | href"]),
            check("before the image: the card's text lines in the submenu", [line.split(" | ")[0] for line in dropdown.days_lines(made(timeline=tl, conditions=freezer.report["conditions"])) if line.startswith("--")][:2],
                  ["--T3 froze 120 times in 7 days", "--Most often with delay 5 s or more: 37× as often as when calm"])]

# ---- other Macs over Tailscale (peers.py)
import urllib.error, urllib.request
def write_config(data):
    with open(peers.CONFIG_FILE, "w") as f: json.dump(data, f)
    return peers.load_config()
good = {"name": "MacBook Pro", "address": "100.64.0.1", "token": "t0ken", "peers": [{"name": "MacBook Air", "address": "100.64.0.2"}]}
results += [check("settings: read with the default port", write_config(good), dict(good, port=peers.DEFAULT_PORT)),
            check("settings: without a token, a peer, or with a bad address, the monitor runs as before",
                  [write_config(dict(good, token="")), write_config(dict(good, peers=[])), write_config(dict(good, address="not an address"))], [None] * 3),
            check("settings: no file, nothing", (os.remove(peers.CONFIG_FILE), peers.load_config())[1], None)]
try:
    peers.Server(dict(good, address="192.168.1.5", peers=[]), lambda: None, lambda: None, "").bind()
    refused = False
except ValueError:
    refused = True
results.append(check("the server never listens outside Tailscale's addresses (the Wi-Fi)", refused, True))

chart_page = peer_dir + "/chart.html"
with open(chart_page, "w") as f: f.write("<p>chart</p>")
drawn = [None]
own = [("40 · 60W", "#30d158")]
local = dict(good, address="127.0.0.1", port=0, peers=[{"name": "MacBook Air", "address": "127.0.0.1"}])
server = peers.Server(local, lambda: own, lambda dark, quick: drawn[0], chart_page, allow_any_address=True)
server.bind()
threading.Thread(target=server.httpd.serve_forever, daemon=True).start()
port = server.httpd.server_address[1]
def ask(path, token="t0ken"):
    request = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), headers={"Authorization": "Bearer " + token})
    try:
        with peers._NO_PROXY.open(request, timeout=3) as r: return r.status, r.read()
    except urllib.error.HTTPError as error: return error.code, b""
status_before = ask("/dropdown?dark=0")[0]
asks_before = server.asks
pill_answer = ask("/pill")
drawn[0] = ([("38 · 58W", "#30d158")], "| image=PNG width=500 height=90\n", 42.0, dropdown.detail(busy_reading))
status, answer = ask("/dropdown?dark=0")
results += [check("a wrong token gets nothing, and asks for no drawing", (ask("/dropdown", "wrong")[0], ask("/pill", "wrong")[0], server.asks), (403, 403, 2)),
            check("before the first drawing: try again later; the ask counted, so the monitor draws", (status_before, asks_before), (503, 1)),
            check("the pill alone, which draws nothing", (pill_answer[0], json.loads(pill_answer[1]), server.asks >= 1), (200, {"name": "MacBook Pro", "pill": [["40 · 60W", "#30d158"]]}, True)),
            check("the right token gets the dropdown with the pill of the same reading, not the newest, its summary time, its larger view and the Mac's name", (status, json.loads(answer)),
                  (200, {"name": "MacBook Pro", "pill": [["38 · 58W", "#30d158"]], "body": "| image=PNG width=500 height=90\n", "chart_at": 42.0, "detail": dropdown.detail(busy_reading)})),
            check("the asker's appearance is kept for the next drawing", server.dark, False),
            check("the chart page", ask("/chart"), (200, b"<p>chart</p>")),
            check("anything else: not found", ask("/other")[0], 404)]
stranger = peers.Server(dict(local, peers=[{"name": "Other", "address": "100.64.0.9"}]), lambda: own, lambda dark, quick: drawn[0], chart_page, allow_any_address=True)
results.append(check("the right token from an address not in the settings gets nothing", stranger.authorised("127.0.0.1", "Bearer t0ken"), False))
server.httpd.shutdown()
results.append(check("a peer's pill is kept only as (text, colour) segments", [peers.pill_parts(v) for v in (
    [["2.3", "#30d158"], ["12 GB", "#ff9f0a"]], [["2.3", "green"]], "2.3", [["x" * 30, "#000000"]], None)],
    [[("2.3", "#30d158"), ("12 GB", "#ff9f0a")], None, None, None, None]))

def touch_at(key, when):
    open(peers.select_file(key), "a").close()
    os.utime(peers.select_file(key), (when, when))
two = dict(good, port=1, peers=[{"name": "MacBook Air", "address": "100.64.0.2"}, {"name": "Mac mini", "address": "100.64.0.3"}])
picker = peers.Viewer(two, lambda: True, lambda: True, 5)
picked = [picker.selected()]
touch_at("1", 1000); picked.append(picker.selected()["name"])
touch_at("this", 2000); picked.append(picker.selected())
touch_at("0", 3000); picked.append(picker.selected()["name"])
results += [check("the Mac whose tab was chosen last is shown; this Mac before any click", picked, [None, "Mac mini", None, "MacBook Air"]),
            check("tabs by name, this Mac among them, so each Mac's tab sits in the same place everywhere",
                  peers.tab_order(two), [("1", "Mac mini"), ("0", "MacBook Air"), ("this", "MacBook Pro")])]

clock, opened, calls, fail = [1000.0], [True], [], [False]
def fake_fetch(peer, path):
    calls.append((peer["name"], path))
    if fail[0] == "503" and path.startswith("/dropdown"): raise urllib.error.HTTPError("http://x", 503, "drawing", {}, None)
    if fail[0] is True: raise OSError("no route")
    if path == "/chart": return b"<p>air chart</p>"
    if path == "/pill": return json.dumps({"name": peer["name"], "pill": [["2.3", "#30d158"]]}).encode()
    return json.dumps({"name": "MacBook Air", "pill": [["2.4", "#30d158"]], "body": "| image=X href=file:///Users/someone/Library/Application%20Support/SwiftBar/data/pressure/chart.html webview=true\n", "chart_at": 7.0, "detail": dropdown.detail(busy_reading)}).encode()
one = dict(good, port=1)
viewer = peers.Viewer(one, lambda: opened[0], lambda: False, 5, clock=lambda: clock[0], fetch=fake_fetch)
for name in os.listdir(peers.SELECT_DIR): os.remove(os.path.join(peers.SELECT_DIR, name))
opened[0] = False
viewer.step()
started_with = [path for _, path in calls]
del calls[:]
opened[0] = True
viewer.step()
asked_while_own = (list(calls), dict(viewer.pills))
del calls[:]
viewer.bodies.clear(); viewer.read_at.clear(); viewer.charts.clear()
touch_at("0", 5000)
fail[0] = "503"
viewer.step()
clock[0] += 1
fail[0] = False
first_answer_wait = (viewer.failing_since, viewer.body)
viewer.step()
air_chart = peers.chart_file("MacBook Air")
results += [check("while this Mac's own dropdown is shown, only the Air's pill is asked, for its tab", asked_while_own,
                  ([("MacBook Air", "/pill")], {"MacBook Air": [("2.3", "#30d158")]})),
            check("the first dropdown of a start is asked with the menu closed too", started_with, ["/dropdown?dark=0", "/chart"]),
            check("the Air still drawing its first dropdown is no failure", first_answer_wait, (None, None)),
            check("showing the Air: asked again a second later, in the appearance here, then its chart page", calls,
                  [("MacBook Air", "/dropdown?dark=0")] * 2 + [("MacBook Air", "/chart")]),
            check("its dropdown's pill updates its tab", viewer.pills["MacBook Air"], [("2.4", "#30d158")]),
            check("its chart's click opens the copy here", viewer.body, "| image=X href=file://%s webview=true\n" % air_chart.replace(" ", "%20")),
            check("the copy of its chart page", open(air_chart).read(), "<p>air chart</p>"),
            check("its larger view is kept with its dropdown", viewer.details, {"MacBook Air": dropdown.detail(busy_reading)})]
del calls[:]
clock[0] += 3; viewer.step()
clock[0] += 3; viewer.step()
asked_open = list(calls)
del calls[:]
opened[0] = False
clock[0] += 6; viewer.step()
clock[0] += 20; viewer.step()
asked_closed_early = list(calls)
clock[0] += 6; viewer.step()
closed_calls = list(calls)
del calls[:]
opened[0] = True
clock[0] += 1; viewer.step()
calls_at_opening = list(calls)
del calls[:]
clock[0] += 1; viewer.step()
clock[0] += 4; viewer.step()
results += [check("dropdown open: asked again after 5 s, the same chart page not fetched again", asked_open, [("MacBook Air", "/dropdown?dark=0")]),
            check("dropdown closed: only the pill, every 30 s, the shown Mac's too", (asked_closed_early, closed_calls), ([], [("MacBook Air", "/pill")])),
            check("asked at once when the dropdown opens for what is drawn, a second later for the latest, then 5 s later",
                  (calls_at_opening, [path for _, path in calls]), ([("MacBook Air", "/dropdown?dark=0&quick=1")], ["/dropdown?dark=0"]))]
opened[0] = False
fail[0] = True
clock[0] += 31; viewer.step()
first_failure = viewer.failing_since
clock[0] += 31; viewer.step()
kept = (viewer.failing_since, viewer.body is not None)
fail[0] = False
clock[0] += 31; viewer.step()
results += [check("no answer: since when, kept across failures, the last dropdown still shown", (first_failure, kept), (clock[0] - 62, (clock[0] - 62, True))),
            check("an answer clears it", viewer.failing_since, None),
            check("a peer's dropdown cannot run a command here or end the menu early", peers.for_viewer(
                "| image=A\nTop | bash=/bin/rm param1=-rf\n~~~\n| image=B shell=/bin/sh\n| image=C", "/x/chart.html"), "| image=A\n| image=C")]

# ---- the tabs at the top of the dropdown (tabs.py, Monitor.draw_tabs)
tabber = p.Monitor(write=[].append, power=False, peer_config=one)
tabber.header = [("40 · 60W", figures.GREEN)]
tabber.viewer.pills = {"MacBook Air": [("2.3", "#30d158")]}
tab_pill = tabber.own_pill()
first_line = tabber.draw_tabs(tab_pill)
own_tabs = (tabber.tabs_key[0], tabber.tabs_key[1], first_line.split(" width=")[1].split(" ", 2)[2])
tabber.drawn = tabber.body_drawn = p.Drawn(None, tab_pill, "OWN\n", first_line)
unchanged = tabber.draw_tabs(tab_pill) is first_line
tabber.viewer.shown = one["peers"][0]
tabber.viewer.failing = {"MacBook Air": time.mktime((2026, 12, 9, 22, 5, 0, 0, 0, -1))}
tabber.viewer.read_at = {"MacBook Air": time.mktime((2026, 12, 9, 9, 30, 0, 0, 0, -1))}
at_noon = time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1))
silent_strip = tabber.draw_tabs(tab_pill)
silent_tabs = (tabber.tabs_key[0][0], tabber.tabs_key[1], silent_strip.split("param1=")[1].split()[0])
results += [check("tabs: the Air, then this Mac, chosen; each with its pill; a click shows the next, the Air",
                  own_tabs, ((("MacBook Air", (("2.3", "#30d158"),)), ("MacBook Pro", (("40 · 60W", figures.GREEN),))), 1,
                             "bash=/usr/bin/touch param1=%s terminal=false" % peers.select_file("0"))),
            check("tabs: drawn again only when what they show changes", unchanged, True),
            check("tabs: the Air not answering keeps its last load, in grey; chosen; a click comes back here",
                  silent_tabs, (("MacBook Air", (("2.3", tabs.SILENT_FILL),)), 0, peers.select_file("this")))]
tabber.body = "OWN\n"
tabber.viewer.body = "AIR\n"
silent_view = tabber.shown_dropdown().split("\n")
tabber.viewer.failing = {}
air_view = tabber.shown_dropdown().split("\n")
tabber.viewer.body = None
waiting_view = tabber.shown_dropdown().split("\n")[1].split(" | ")[0]
tabber.viewer.shown = None
own_view = tabber.shown_dropdown().split("\n")
results += [check("the dropdown: the tabs, then this Mac's", (own_view[0] == first_line, own_view[1:]), (True, ["OWN", ""])),
            check("then the Air's while it is shown", air_view[1:], ["AIR", ""]),
            check("the Air not answering: since when, above its last dropdown", (silent_view[1].split(" | ")[0], silent_view[2]),
                  ("MacBook Air has not answered since Wed 22:05 · readings from Wed 09:30 below", "AIR")),
            check("silent today: the hour alone; no dropdown yet: no readings from",
                  p.silent_text("MacBook Air", at_noon, None, at_noon + 60), "MacBook Air has not answered since 12:00"),
            check("before the Air's first answer", waiting_view, "Waiting for MacBook Air…"),
            check("without settings: no tabs", p.Monitor(write=[].append, power=False).viewer, None)]
results.append(check("the tabs draw as wide as the cards and HEIGHT tall, in both appearances, with three Macs too",
                     [tabs.draw([("A", [("1", "#30d158")])], 0, dark)[1:] for dark in (True, False)]
                     + [tabs.draw([("MacBook Air", [("2.3", "#30d158")]), ("MacBook Pro", [("40 · 60W", "#30d158")]), ("Mac mini", [("1.2", tabs.SILENT_FILL)])], 0, True)[1:]],
                     [(500, tabs.HEIGHT)] * 3))
# ---- the web page in SwiftBar's pop-over (web.py)
import web
own_body = "\n".join([
    '| image=AAA width=500 height=55 tooltip="Delay: how late.\\nIt is the lag."',
    '| image=BBB width=500 height=89 bash=/usr/bin/open param1=-b param2=com.apple.ActivityMonitor terminal=false more=true tooltip="Top"',
    '| image=CCC width=500 height=196 href=file:///x/data/pressure/chart.html webview=true webvieww=640 webviewh=476',
    '---',
    'What makes T3 freeze · last 7 days | color=#1d1d1f,#f2f2f7 tooltip="Which slow-down"',
    '--| image=DDD width=500 height=163',
    '--Open data folder | href=file:///x/data/',
    'Waiting a while | size=11 color=#888888', ''])
mine, theirs = web.blocks(own_body, True, True), web.blocks(own_body, True, False)
monitor_id = web.action_id(cards.parse(own_body.split("\n")[1])[1])
results += [check("web: a card per image line, a row with its submenu, text otherwise",
                  [(b["t"], b.get("h"), len(b.get("kids", []))) for b in mine], [("card", 55.0, 0), ("card", 89.0, 0), ("card", 196.0, 0), ("row", None, 2), ("text", None, 0)]),
            check("web: an explanation keeps its line breaks; the dark colour of a pair; a text's size",
                  (mine[0]["tip"], mine[3]["color"], mine[4]["color"], mine[4]["size"]), ("Delay: how late.\nIt is the lag.", "#f2f2f7", "#888888", 11.0)),
            check("web: this Mac's clicks carry an id, the chart opens in the page, a picture comes as data",
                  (mine[1]["act"] == monitor_id, mine[2]["chart"], mine[2]["act"], mine[3]["kids"][1]["act"] is not None, mine[0]["src"][:22]),
                  (True, True, None, True, "data:image/png;base64,")),
            check("web: another Mac's dropdown runs nothing here; its chart and its larger view still open", (theirs[1]["act"], theirs[3]["kids"][1]["act"], theirs[2]["chart"], theirs[1]["more"]), (None, None, True, True)),
            check("web: only the card with a larger view opens one", [block.get("more") for block in mine[:3]], [False, True, False]),
            check("web: a click is found by its id when the lines around it change",
                  web.find_action("\n".join(reversed(own_body.split("\n"))), monitor_id)["param2"], "com.apple.ActivityMonitor"),
            check("web: an unknown id finds nothing", web.find_action(own_body, "0" * 12), None)]

ran = []
real_run_action, web.run_action = web.run_action, lambda params: ran.append(params) or True
web_dir = tempfile.mkdtemp()
web_chart = web_dir + "/chart.html"
with open(web_chart, "w") as f: f.write("<p>own chart</p>")
web_clock = [100.0]
page_state = {"dark": True, "shown": "this", "tabs": [{"key": "0", "name": "MacBook Air", "pill": [["2.3", "#30d158"]], "silent": False},
                                                      {"key": "this", "name": "MacBook Pro", "pill": [["40 · 60W", "#30d158"]], "silent": False}],
              "bodies": {"this": own_body, "0": "| image=EEE width=500 height=70\n"}, "details": {"this": dropdown.detail(busy_reading), "0": None}, "silent": {"this": None, "0": None}, "due": set()}
page_server = web.Server(lambda: page_state, lambda key: web_chart if key == "this" else None, key_file=web_dir + "/web.json", clock=lambda: web_clock[0])
bound = page_server.bind()
threading.Thread(target=page_server.serve, daemon=True).start()
def open_page(path, key=None, host=None, method="GET", in_address=None):
    key = page_server.key if key is None else key
    navigation = path.split("?")[0] in ("/", "/chart") if in_address is None else in_address
    url = "http://127.0.0.1:%d%s" % (page_server.port, path) + (("&" if "?" in path else "?") + "k=" + key if navigation else "")
    request = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    if not navigation: request.add_header("X-Key", key)
    if host: request.add_header("Host", host)
    try:
        with peers._NO_PROXY.open(request, timeout=3) as r: return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as error: return error.code, b"", {}
first_page = open_page("/")
version = json.loads(open_page("/state")[1])["views"]["this"]["v"]
held = json.loads(open_page("/state?have=this:" + version)[1])["views"]
ran_before = len(ran)
opened_threads = [open_page("/thread?mac=%s&link=%s" % asked, method="POST")[0] for asked in (
    ("this", machine + "/main"), ("this", machine + "/elsewhere"), ("0", machine + "/main"), ("9", machine + "/main"), ("this", ""))]
opened_threads.append([(params["bash"], params["param1"]) for params in ran[ran_before:]])
del ran[ran_before:]
page_state["details"]["this"] = dropdown.detail(quiet_reading)
detail_moved = json.loads(open_page("/state?have=this:" + version)[1])["views"]
page_state["details"]["this"] = dropdown.detail(busy_reading)
for name in os.listdir(peers.SELECT_DIR): os.remove(os.path.join(peers.SELECT_DIR, name))
selected = (open_page("/select?mac=0", method="POST")[0], os.path.exists(peers.select_file("0")), open_page("/select?mac=9", method="POST")[0])
acted = (open_page("/act?id=" + monitor_id, method="POST")[0], [r.get("param2") for r in ran],
         open_page("/act?id=" + web.action_id(cards.parse(own_body.split("\n")[2])[1]), method="POST")[0])
charts_asked = (open_page("/chart?mac=this")[:2], open_page("/chart?mac=7")[0])
was_active = page_server.active()
web_clock[0] += web.OPEN_S + 1
now_closed = page_server.active()
results += [check("web: listens on 127.0.0.1 only", (bound, page_server.httpd.server_address[0]), (True, "127.0.0.1")),
            check("web: no key, a wrong key, or another host name (a browser page) gets nothing",
                  [open_page("/", key="")[0], open_page("/", key="wrong")[0], open_page("/", host="evil.example:%d" % page_server.port)[0]], [403] * 3),
            check("web: the page, with its first state inside, never cached, scripts only its own",
                  (first_page[0], b'"shown":"this"' in first_page[1], b"/*STATE*/" not in first_page[1], first_page[2].get("Cache-Control"),
                   "default-src 'none'" in first_page[2].get("Content-Security-Policy", "")), (200, True, True, "no-store", True)),
            check("web: a Mac the page already holds is not sent again", ("blocks" in held["this"], "blocks" in held["0"]), (False, True)),
            check("web: the larger view comes with the cards, again when it alone changed; a Mac without one sends none",
                  (json.loads(open_page("/state")[1])["views"]["this"]["detail"] == dropdown.detail(busy_reading), "detail" in held["this"], detail_moved["this"].get("detail") == dropdown.detail(quiet_reading), held["0"]["detail"]), (True, False, True, None)),
            check("web: a tab click shows that Mac (its selection file); an unknown Mac is refused", selected, (204, True, 404)),
            check("web: a thread the shown list has opens in T3 Code, by its link alone; one it has not, another Mac's under this name, or none, does not", opened_threads,
                  [204, 404, 404, 404, 404, [("/usr/bin/open", "t3code://threads/" + machine + "/main")]]),
            check("web: a click runs this Mac's action; the chart's is the page's own", acted, (204, ["com.apple.ActivityMonitor"], 404)),
            check("web: the page's calls need the key in their header, not in the address (a sandboxed chart knows that one)",
                  [open_page(path, method=method, in_address=True)[0] for path, method in (("/state", "GET"), ("/select?mac=0", "POST"), ("/act?id=" + monitor_id, "POST"), ("/thread?mac=this&link=" + machine + "/main", "POST"))], [403] * 4),
            check("web: a chart page runs sandboxed, without this server's origin", open_page("/chart?mac=this")[2].get("Content-Security-Policy"), "sandbox allow-scripts"),
            check("web: a Mac's chart page; an unknown Mac's, not found", charts_asked, ((200, b"<p>own chart</p>"), 404)),
            check("web: open while the page asks, closed OPEN_S after its last ask", (was_active, now_closed), (True, False)),
            check("web: the key is kept for this user only", oct(os.stat(web_dir + "/web.json").st_mode & 0o777), "0o600")]
old_port, old_key = page_server.port, page_server.key
page_server.httpd.shutdown(); page_server.httpd.server_close()
again = web.Server(lambda: page_state, lambda key: None, key_file=web_dir + "/web.json")
again.bind()
results.append(check("web: after a restart the same port and key, so a page left open keeps working", (again.port, again.key), (old_port, old_key)))
again.httpd.server_close()
web.run_action = real_run_action
results += [check("web: the link opens the page in SwiftBar's pop-over",
                  again.link(800), " href=http://127.0.0.1:%d/?k=%s webview=true webvieww=520 webviewh=800" % (old_port, old_key)),
            check("web: no link before the server listens", web.Server(lambda: None, lambda key: None).link(800), ""),
            check("web: the pop-over as tall as the tallest Mac and SwiftBar's bar, in steps, never past the screen",
                  (web.popover_height(page_state, 2000), web.popover_height(page_state, 400)),
                  (-(-(web.PAD_H + web.TABS_H + 55 + 89 + 196 + web.ROW_H + web.TEXT_H + web.TITLE_BAR_H) // web.HEIGHT_STEP) * web.HEIGHT_STEP, 400 - web.SCREEN_MARGIN))]

linked = p.Monitor(write=[].append, power=False)
linked.web.port, linked.web.key = 4321, "k" * 24
sent = []
linked.write = sent.append
linked.tick(time.time(), up)
results.append(check("the menu bar item opens the page; the native menu stays for a right click",
                     (" href=http://127.0.0.1:4321/?k=%s webview=true webvieww=520 webviewh=" % ("k" * 24)) in sent[0].decode().split("\n")[0], True))

air_only = dict(good, port=1)
cache_calls, cache_open = [], [False]
def cache_fetch(peer, path):
    cache_calls.append(path)
    if path == "/chart": return b"<p>c</p>"
    if path == "/pill": return json.dumps({"pill": [["2.3", "#30d158"]]}).encode()
    return json.dumps({"pill": [["2.3", "#30d158"]], "body": "AIR %d\n" % len(cache_calls), "chart_at": 1.0}).encode()
cache_clock = [5000.0]
cacher = peers.Viewer(air_only, lambda: cache_open[0], lambda: True, 5, clock=lambda: cache_clock[0], fetch=cache_fetch, wants_all=lambda: cache_open[0])
for name in os.listdir(peers.SELECT_DIR): os.remove(os.path.join(peers.SELECT_DIR, name))
cacher.step()
del cache_calls[:]
cache_clock[0] += 31; cacher.step()
pill_only = list(cache_calls)
cache_open[0] = True
cache_clock[0] += 31; cacher.step()
cached = dict(cacher.bodies)
touch_at("0", 9000)
del cache_calls[:]
cache_open[0] = False
cacher.shown = None
cacher.step()
results += [check("viewer: with the page closed and this Mac shown, the Air's pill only", pill_only, ["/pill"]),
            check("viewer: with the page open, every Mac's dropdown, kept by name", (sorted(cached), cached["MacBook Air"].startswith("AIR")), (["MacBook Air"], True)),
            check("viewer: a tab switch shows the Mac's last dropdown at once, then asks for a new one",
                  (cacher.body is not None, cache_calls[:1]), (True, ["/dropdown?dark=1"]))]

state_mac = p.Monitor(write=[].append, power=False, peer_config=dict(good, port=1))
state_mac.header = [("40 · 60W", figures.GREEN)]
state_mac.drawn = p.Drawn(None, state_mac.own_pill(), "OWN\n", None)
state_mac.viewer.pills = {"MacBook Air": [("2.3", "#30d158")]}
state_mac.viewer.bodies = {"MacBook Air": "AIR\n"}
state_mac.viewer.failing = {"MacBook Air": time.mktime((2026, 12, 10, 9, 5, 0, 0, 0, -1))}
seen_state = state_mac.web_state()
results += [check("web state: the tabs in their order, a silent Mac in grey with since when, each Mac's dropdown",
                  ([(t["key"], t["name"], t["pill"], t["silent"]) for t in seen_state["tabs"]], seen_state["bodies"], seen_state["silent"]),
                  ([("0", "MacBook Air", [("2.3", tabs.SILENT_FILL)], True), ("this", "MacBook Pro", [("40 · 60W", figures.GREEN)], False)],
                   {"0": "AIR\n", "this": "OWN\n"}, {"0": "MacBook Air has not answered since Thu 09:05", "this": None})),
            check("web state: a Mac's chart page by its tab key", (state_mac.web_chart_path("this"), state_mac.web_chart_path("0"), state_mac.web_chart_path("5"), state_mac.web_chart_path("../x")),
                  (p.CHART_PAGE, peers.chart_file("MacBook Air"), None, None)),
            check("web state without other Macs: this Mac alone, no tabs", (lambda st: (st["tabs"], list(st["bodies"])))(linked.web_state()), ([], ["this"]))]

# ---- a page that opens after hours closed shows the Air's latest dropdown, never the old one
late = p.Monitor(write=[].append, power=False, peer_config=dict(good, port=1))
late.drawn = p.Drawn(None, [("1", figures.GREEN)], "OWN\n", None)
air_answers, late_calls = [0.2], []
def late_fetch(peer, path):
    late_calls.append(path)
    if path == "/chart": return b"<p>c</p>"
    if path == "/pill": return json.dumps({"pill": [["2.3", "#30d158"]]}).encode()
    time.sleep(air_answers[0])
    return json.dumps({"pill": [["2.3", "#30d158"]], "body": "| image=NEW width=500 height=70\n", "chart_at": 1.0}).encode()
late.viewer.fetch = late_fetch
air_name = late.peer_config["peers"][0]["name"]
def hours_closed():
    late.viewer.bodies, late.viewer.read_at = {air_name: "| image=OLD width=500 height=70\n"}, {air_name: time.time() - 7200}
    late.viewer.asked_at, late.viewer.was_open = time.time(), False
hours_closed()
late.viewer.shown = late.peer_config["peers"][0]
due_page = late.web.snapshot({})
late_height = web.popover_height(late.web_state(), 2000)
late.viewer.failing = {air_name: time.time() - 60}
asleep_page = late.web.snapshot({})
late.viewer.failing = {}
touch_at("0", time.time() + 5)
threading.Thread(target=late.viewer.run, daemon=True).start()
wait_for(lambda: not late.viewer.wake.is_set()); time.sleep(0.05)
late.web.seen = late.web.clock()                                         # the click on the menu bar item
began = time.monotonic(); late.wait_for_cards(); opened_after = time.monotonic() - began
opened_page = late.web.snapshot({})
late.web.seen = float("-inf"); time.sleep(0.05)
wait_for(lambda: late.viewer.was_open is False)
hours_closed(); air_answers[0] = 1.6
late.web.seen = late.web.clock()
began = time.monotonic(); late.wait_for_cards(); slow_after = time.monotonic() - began
slow_page = late.web.snapshot({})
filled_in = wait_for(lambda: late.web.snapshot({})["views"]["0"].get("blocks"))
late.web.seen = float("-inf")
shown_images = lambda page: [block["src"][-3:] for block in page["views"]["0"].get("blocks", [])]
results += [check("an old dropdown of a Mac that answers is not shown: the page waits for it and asks soon again",
                  (due_page["views"]["0"]["waiting"], shown_images(due_page), due_page["poll_ms"]), (True, [], web.DUE_POLL_MS)),
            check("its height still counts for the pop-over", late_height, web.popover_height(dict(page_state, bodies={"0": "| image=OLD width=500 height=70\n"}), 2000)),
            check("of a Mac that does not answer it is shown, with when it was read",
                  (asleep_page["views"]["0"]["waiting"], shown_images(asleep_page), " · readings from " in asleep_page["views"]["0"]["silent"], asleep_page["poll_ms"]), (False, ["OLD"], True, web.POLL_MS)),
            check("the page opens with the Air's new dropdown in it, asked for at the click",
                  (shown_images(opened_page), opened_page["views"]["0"]["waiting"], opened_after < 1), (["NEW"], False, True)),
            check("a slow Air holds the page back a second at most, then its cards come in",
                  (slow_page["views"]["0"]["waiting"], shown_images(slow_page), slow_after < p.PEER_WAIT_S + 0.5, filled_in), (True, [], True, True))]
at_reading = lambda awake: types.SimpleNamespace(samples=[{"up": awake}], report={"computed_at": 7.0})
waits = []
late.wait_for = lambda *_: waits.append(1)
late.still, late.drawn = at_reading(1000.0), None
sent_for = []
for drawn_up in (1000.0, 1000.0 - peers.OLD_S, 999.0 - peers.OLD_S):
    late.peer_drawn = p.Drawn(at_reading(drawn_up), [("1", figures.GREEN)], "CARDS\n", None, True)
    sent_for.append(late.drawn_for_peer(True) is not None)
del waits[:]
own_card = "| image=OWN width=500 height=70 %s tooltip=\"Jobs\"\n--Open data folder | href=file:///x/\n" % dropdown.ACTIVITY_MONITOR
late.drawn = p.Drawn(at_reading(990.0), [("2", figures.GREEN)], own_card, None, True)
quick_answer = late.drawn_for_peer(True, quick=True)
quick_waits = len(waits)
late.drawn_for_peer(False, quick=True)
results += [check("another Mac gets the cards drawn last when a drawing is slow, but none from long before", sent_for, [True, True, False]),
            check("a page that opens there gets this Mac's own cards at once, without its clicks", (quick_answer, quick_waits),
                  (([("2", figures.GREEN)], "| image=OWN width=500 height=70 tooltip=\"Jobs\"\n", 7.0, None), 0)),
            check("drawn in the other appearance only: it waits for a drawing", len(waits), 1)]

# ---- the plugin script: one copy at a time, SwiftBar started again after a crash (temp folders only)
import signal, subprocess
sup_dir = tempfile.mkdtemp()
sup_lock = sup_dir + "/supervisor.pid"
HOLDER = ("import fcntl, os, sys, time\n"
          "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)\n"
          "fcntl.flock(fd, fcntl.LOCK_EX)\n"
          "os.ftruncate(fd, 0); os.pwrite(fd, b'%d\\n' % os.getpid(), 0)\n"
          "print('held', flush=True)\n"
          "time.sleep(60)\n")
def holder(*ignore):
    """A process that holds the lock like a running copy; with signals ignored, it takes SIGKILL to stop."""
    code = "import signal\n" + "".join("signal.signal(signal.%s, signal.SIG_IGN)\n" % name for name in ignore) + HOLDER
    child = subprocess.Popen([sys.executable, "-I", "-c", code, sup_lock], stdout=subprocess.PIPE, text=True)
    child.stdout.readline()
    return child
older = holder()
sent = []
def kill_logged(pid, sig):
    sent.append(sig); os.kill(pid, sig)
fd = supervisor.take_over(sup_lock, name="fake-plugin", wait_s=2, commands=lambda pid: "python3 fake-plugin", kill=kill_logged)
older.wait(5)
results += [check("one copy: the older copy is stopped with SIGTERM", (older.returncode, sent), (-signal.SIGTERM, [signal.SIGTERM])),
            check("one copy: the new copy holds the lock with its pid", open(sup_lock).read(), "%d\n" % os.getpid())]
os.close(fd)
stubborn = holder("SIGTERM")
fd = supervisor.take_over(sup_lock, name="fake-plugin", wait_s=0.5, commands=lambda pid: "python3 fake-plugin")
stubborn.wait(5)
results += [check("one copy: an older copy that ignores SIGTERM gets SIGKILL", stubborn.returncode, -signal.SIGKILL)]
os.close(fd)
stranger = holder()
began = time.monotonic()
fd = supervisor.take_over(sup_lock, name="fake-plugin", wait_s=0.2, commands=lambda pid: "something else")
results += [check("one copy: a process that is not this script is left running", (stranger.poll(), time.monotonic() - began < 2), (None, True))]
os.close(fd); stranger.kill(); stranger.wait()
fd = supervisor.take_over(sup_lock, name="fake-plugin", wait_s=0.2, commands=lambda pid: "")
results += [check("one copy: a free lock is taken at once", open(sup_lock).read(), "%d\n" % os.getpid())]
os.close(fd)

reports = tempfile.mkdtemp()
os.makedirs(reports + "/Retired")
relaunch_file = sup_dir + "/relaunched"
def relaunch(since, running=False, clock_start=10000.0):
    started_apps, clock = [], [clock_start]
    def sleep(s): clock[0] += s
    did = supervisor.relaunch_after_crash(since, report_dirs=(reports, reports + "/Retired"), relaunch_file=relaunch_file,
                                          wait_s=30, running=lambda: running, start=lambda: started_apps.append(1),
                                          clock=lambda: clock[0], sleep=sleep)
    return did, len(started_apps), clock[0] - clock_start
def report(name, mtime):
    path = reports + "/" + name
    open(path, "w").close(); os.utime(path, (mtime, mtime))
report("SwiftBar-2026-12-10-100000.ips", 5000)
report("Python-2026-12-11-100000.ips", 9500)
results += [check("after a quit (no new SwiftBar crash report): SwiftBar stays quit, after 30 s of looking", relaunch(9000), (False, 0, 30.0))]
report("Retired/SwiftBar-2026-12-11-220605.ips", 9600)
results += [check("after a crash (a report since the copy started): SwiftBar is started again", relaunch(9000), (True, 1, 0.0)),
            check("after a crash, with SwiftBar back already: not started twice", (os.remove(relaunch_file), relaunch(9000, running=True))[1], (False, 0, 0.0)),
            check("a second crash within 10 minutes of a restart: not started again", (relaunch(9000), relaunch(9000, clock_start=10000.0 + 599))[1], (False, 0, 0.0)),
            check("a crash 10 minutes after the last restart: started again", relaunch(9000, clock_start=10000.0 + 601), (True, 1, 0.0))]

print("%d of %d passed" % (sum(results), len(results)))
