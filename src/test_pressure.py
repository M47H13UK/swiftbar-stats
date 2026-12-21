"""Checks for the pressure monitor with made-up data. Run: /usr/bin/python3 -I test_pressure.py

Nothing here touches the real history or the running monitor: the history module is pointed at a
temporary folder and the monitor under test writes into a list.
"""
import base64, json, os, plistlib, struct, sys, tempfile, threading, time
LIB = os.path.expanduser("~/Library/Application Support/SwiftBar/lib")
sys.path.insert(0, LIB)
import cards
import chart
import pressure_history as h
import pressure_monitor as p
import core_chart
import cores
import peers
import supervisor
import tabs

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
for i in range(120): h.record(D + i * 5, 3, gap=5.0, mem=40, level=1, swap=0, heat=0, delay=2.5 if i < 12 else 0.01)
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
            check("one bucket per 20 min up to now", (len(tl["peaks"]), len(tl["delays"])), (bucket(now) + 1,) * 2),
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
            check("delay: unknown for rows with neither delay nor gap", tl["delays"][bucket(A + 10)], None),
            check("delay: from the gap for rows before the delay column", (tl["delays"][bucket(BB + 10)], tl["delays"][bucket(C + 300)]), (0.0, 55)),
            check("delay: the recorded one when present", (tl["minute_delays"][minute(D + 30)], tl["minute_delays"][minute(D + 300)]), (2.5, 0.0))]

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
png = base64.b64decode(chart.render(tl, 150, 400, 1, 5, dark=True))
results += [check("chart is a PNG", png[:8], b"\x89PNG\r\n\x1a\n"),
            check("chart size at 2x", struct.unpack(">II", png[16:24]), (chart.WIDTH * 2, chart.HEIGHT * 2)),
            check("chart is a palette image", png[25], 3),
            check("light and dark differ", chart.render(tl, 150, 400, 1, 5, dark=False) != chart.render(tl, 150, 400, 1, 5, dark=True), True),
            check("the delay line is drawn", chart.render(tl, 150, 400, 1, 5) != chart.render(dict(tl, delays=[None] * len(tl["delays"])), 150, 400, 1, 5), True),
            check("empty timeline still draws", bool(chart.render(dict(tl, peaks=[None] * len(tl["peaks"]), delays=[None] * len(tl["delays"]), freezes=[]), 150, 400, 1, 5)), True),
            check("scale: band limits at thirds", [round(chart._height_fraction(v, 150, 400), 3) for v in (0, 75, 150, 400, 1000, 5000)], [0.0, 0.167, 0.333, 0.667, 1.0, 1.0]),
            check("midnights inside the window", [time.localtime(t)[3:6] for t in chart._midnights(now - h.TIMELINE_S, now)], [(0, 0, 0)] * 2)]
page = chart.page(tl, 150, 400, 1, 5)
embedded = json.loads(page[page.index("const D = ") + 10:page.index(";\nconst RANGES")])
results += [check("page carries the minute data and limits", (embedded["minutes"] == tl["minutes"], embedded["delays"] == tl["minute_delays"], embedded["green"], embedded["orange"], embedded["delayOrange"], embedded["delayRed"], len(embedded["freezes"])), (True, True, 150, 400, 1, 5, 4)),
            check("page has no placeholder left", "__DATA__" in page, False),
            check("page: no arrows; swipe, drag and pinch move the window; 7 days to pick", ('id="older"' in page, 'addEventListener("wheel"' in page, "e.ctrlKey" in page, '"mousedown"' in page, '["7 d", 10080]' in page),
                  (False, True, True, True, True)),
            check("the summary carries 7 days per minute for the page", (round((s["page"]["end"] - s["page"]["first_minute"]) / 86400), len(s["page"]["minutes"]) >= 7 * 1440, sorted(s["page"])),
                  (7, True, ["end", "first_minute", "freezes", "minute_delays", "minute_power", "minute_power_counts", "minute_power_peaks", "minutes"])),
            check("conditions count the freezes they matched: at least any one row's, at most all of them", (isinstance(s["conditions"]["freezes"], int),
                  max(r["freezes"] for r in s["conditions"]["rows"]) <= s["conditions"]["freezes"] <= sum(r["freezes"] for r in s["conditions"]["rows"])), (True, True))]

# ---- delay and the menu bar item
late, probes = [(100.0, 0.02), (108.0, 0.4), (111.0, 0.03)], [(101.0, 0.01), (109.0, 2.5)]
results += [check("delay: worst of timer and probe in the window", p.worst_delay(late, probes, None, 115.0, 100.0), 2.5),
            check("delay: older values drop out", p.worst_delay(late, probes, None, 125.0, 110.0), 0.03),
            check("delay: a probe still starting counts for as long as it has taken", p.worst_delay(late, probes, 80.0, 125.0, 110.0), 45.0),
            check("delay: nothing measured yet", p.worst_delay([], [], None, 5.0, 0.0), 0.0),
            check("menu bar text", [p.pill_text(4.23, 0.2), p.pill_text(1000, 0.99), p.pill_text(600, 2.4), p.pill_text(510, 45), p.pill_text(378, 1213)], ["4.2", "1000", "600 · 2s", "510 · 45s", "378 · 20m"]),
            check("menu bar colour follows the delay, not the load", [p.delay_color(v) for v in (0, 0.99, 1, 4.99, 5, 300)], [p.GREEN, p.GREEN, p.ORANGE, p.ORANGE, p.RED, p.RED]),
            check("every menu bar text can be drawn as a pill", [p.header_line(load, delay).startswith("| image=") for load, delay in ((4.2, 0), (600, 2.4), (378, 1213))], [True] * 3),
            check("without the pill the text still shows", (setattr(p.pill, "render_segments", lambda *a: None), p.header_line(600, 2.4), setattr(p.pill, "render_segments", __import__("importlib").reload(p.pill).render_segments))[1], ":circle.fill: 600 · 2s | sfcolor=%s dropdown=false" % p.ORANGE)]
lines = p.delay_lines([{"t": 1000.0, "delay": 0.01}, {"t": 1005.0, "delay": 7.0}], 1006.0, 7.0, 0.02, 7.0)
calm = p.delay_lines([{"t": 1000.0, "delay": 0.01}, {"t": 1005.0, "delay": 0.4}], 1006.0, 0.4, 0.02, 0.4)
results += [check("dropdown delay line", untip(lines[0]), "Delay 7.0 s · running very late | color=%s size=13" % p.RED),
            check("dropdown delay footnote", lines[2].split(" | ")[0], "Last 10 min · full bar = 7.0 s · worst 7.0 s · program start 7.0 s · timer 0.0 s late"),
            check("no delay of 1 s in 10 minutes: no footnote", (len(calm), calm[0].split(" | ")[0]), (2, "Delay 0.4 s · on time"))]

# ---- charger in the menu bar and the dropdown
results += [check("menu bar text with the charger", [p.pill_text(4.23, 0.2, 54.4), p.pill_text(600, 2.4, 12.6), p.pill_text(4.2, 0, None)],
                  ["4.2 · 54W", "600 · 2s · 13W", "4.2"]),
            check("the charger can be drawn in the pill", [p.header_line(4.2, 0, w).startswith("| image=") for w in (54.4, 5, 100)], [True] * 3),
            check("a character outside the atlas: no pill", p.pill.render("4.2 · ⚡54W", p.GREEN), None),
            check("without the pill the charger still shows", (setattr(p.pill, "render_segments", lambda *a: None), p.header_line(4.2, 0, 54.4), setattr(p.pill, "render_segments", __import__("importlib").reload(p.pill).render_segments))[1], ":circle.fill: 4.2 · 54W | sfcolor=%s dropdown=false" % p.GREEN)]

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
one, two = p.pill.render("1.4 · 8W", p.GREEN), p.pill.render("22 GB", p.ORANGE)
split = p.pill.render_segments([("1.4 · 8W", p.GREEN), ("22 GB", p.ORANGE)])
gap_x = pill_size(one)[0]
middle = pill_pixels(split)[pill_size(split)[1] // 2]
results += [check("disk space rounded down: GB under 10 with a decimal, whole GB, TB from 1000 GB", [p.fmt_gb(v) for v in (9.97, 9.0, 29.9, 494.4, 1517, 1999)],
                  ["9.9 GB", "9.0 GB", "29 GB", "494 GB", "1.5 TB", "1.9 TB"]),
            check("disk colour: green from 30 GB, orange from 15 GB, red under", [p.disk_color(v) for v in (494, 30, 29.9, 15, 14.9, 0)], [p.GREEN, p.GREEN, p.ORANGE, p.ORANGE, p.RED, p.RED]),
            check("menu bar disk part: none from 30 GB or unread, else free space in its colour", [p.disk_segment(d) for d in ((33.0, 494.4), (30.0, 494.4), (29.6, 494.4), (9.47, 494.4), None)],
                  [None, None, ("29 GB", p.ORANGE), ("9.4 GB", p.RED), None]),
            check("one pill of two parts: as wide as both and the gap, the gap clear, each part its own colour",
                  (pill_size(split)[0], middle[(gap_x - 1) * 4:gap_x * 4 - 1], middle[(gap_x) * 4 + 3], middle[(gap_x + 2) * 4:(gap_x + 2) * 4 + 3]),
                  (pill_size(one)[0] + p.pill.SEGMENT_GAP + pill_size(two)[0], bytes((0x30, 0xd1, 0x58)), 0, bytes((0xff, 0x9f, 0x0a)))),
            check("a one-part pill is drawn as before", p.pill.render_segments([("1.4 · 8W", p.GREEN)]), one),
            check("the menu bar draws the disk part in the same pill", [p.header_line(4.2, 0, 8, disk).startswith("| image=") for disk in (("29 GB", p.ORANGE), ("9.4 GB", p.RED))], [True, True]),
            check("the disk part makes the pill wider, not a second item", pill_size(p.header_line(4.2, 0, 8, ("29 GB", p.ORANGE))[8:].split(" ")[0])[0] > pill_size(p.header_line(4.2, 0, 8)[8:].split(" ")[0])[0], True),
            check("without the pill the disk part still shows, in the delay colour's text", (setattr(p.pill, "render_segments", lambda *a: None), p.header_line(4.2, 0, 8, ("9.4 GB", p.RED)), setattr(p.pill, "render_segments", __import__("importlib").reload(p.pill).render_segments))[1],
                  ":circle.fill: 4.2 · 8W · 9.4 GB | sfcolor=%s dropdown=false" % p.GREEN),
            check("the RAM heading with the disk beside it fits the card at its widest, the ⓘ kept clear", (cards._width("RAM pressure 100% · critical", p.pill.load_atlas()["head"]) + (cards.BESIDE_GAP + cards.INFO_D + cards.INFO_GAP) * cards.SCALE
                  + cards._width("Disk 9.9 GB free", p.pill.load_atlas()["head"])) <= (cards.WIDTH - 2 * cards.PAD_X) * cards.SCALE, True),
            check("the startup disk is read", (lambda d: d is not None and 0 <= d[0] <= d[1])(p.disk_space()), True)]
charging = {"plugged": True, "charging": True, "full": False, "percent": 78, "rating": 65, "battery_w": 15.0}
def flow(watts, battery_w, mac_w=None, **state):
    return p.power_flow(watts, None if battery_w == "none" else dict(charging, battery_w=battery_w, **state), mac_w)
def heads(f): return (f["head"], f["colour"], [label for label, _, _ in f["segments"]], f["sentence"])
G, O, BLUE, GREY = p.rgb(p.GREEN), p.rgb(p.ORANGE), p.MAC_BLUE, p.BATTERY_GREY
results += [check("charging: the charger's watts split between the Mac and the battery, shares adding up to 100", heads(flow(60.0, 15.0)),
                  ("Charging · battery 78%", p.GREEN, ["Mac 45 W · 75%", "Battery 15 W · 25%"], "Charger gives 60 W: 45 W run the Mac, 15 W charge the battery")),
            check("charging: the Mac blue, the battery green", [colour for _, _, colour in flow(60.0, 15.0)["segments"]], [BLUE, G]),
            check("battery full: all of it runs the Mac", heads(flow(68.0, 0.2, full=True, percent=100, charging=False)),
                  ("Plugged in · battery full 100%", p.GREEN, ["Mac 68 W · 100%"], "Charger gives 68 W: all of it runs the Mac")),
            check("held below full (under 1 W either way): not charging", heads(flow(20.0, -0.9, percent=80, charging=False)),
                  ("Plugged in · not charging · battery 80%", p.GREEN, ["Mac 20 W · 100%"], "Charger gives 20 W: all of it runs the Mac")),
            check("charger too weak: the Mac's watts from the charger and the battery, orange", heads(flow(70.0, -20.0, percent=64, charging=False)),
                  ("Charger too weak · battery draining · 64%", p.ORANGE, ["Charger 70 W · 78%", "Battery 20 W · 22%"], "Mac uses 90 W: 70 W from the charger, 20 W from the battery")),
            check("too weak: the charger green, the battery orange", [colour for _, _, colour in flow(70.0, -20.0)["segments"]], [G, O]),
            check("the battery takes more than the charger's reading: all of it charges the battery", heads(flow(5.0, 6.0))[2:],
                  (["Battery 6.0 W · 100%"], "Charger gives 5.0 W: all of it charges the battery")),
            check("on battery: the whole Mac's watts, else the battery's own", [heads(flow(0.0, -9.84, None, plugged=False, charging=False)), heads(flow(None, -9.84, 12.3, plugged=False, charging=False))],
                  [("On battery · 78%", None, ["Battery 9.8 W · 100%"], "Mac uses 9.8 W: all of it from the battery"),
                   ("On battery · 78%", None, ["Battery 12 W · 100%"], "Mac uses 12 W: all of it from the battery")]),
            check("plugged in before the battery's first reading: no split yet", heads(p.power_flow(30.0, dict(charging, battery_w=None))),
                  ("Plugged in · charger 30 W", p.GREEN, [], "Waiting for the battery's reading to split it")),
            check("shares: whole percents that add up to 100", [p.bars.shares(w) for w in ([45, 15], [1, 1, 1], [70, 20], [0, 0])], [[75, 25], [34, 33, 33], [78, 22], [0, 0]]),
            check("the card: state, split bar, sentence", untip(p.power_lines(60.0, dict(charging, battery_w=15.0))),
                  ["Charging · battery 78%% | color=%s size=13" % p.GREEN, "| image=@split width=476 height=%d" % p.SPLIT_H,
                   "Charger gives 60 W: 45 W run the Mac, 15 W charge the battery | size=11 " + p.TEXT]),
            check("the card on battery: the text colour, the battery's tooltip", (p.power_lines(0.0, dict(charging, battery_w=-9.84))[0].split(" | ")[1].startswith(p.TEXT), p.BATTERY_TIP.split("\n")[0][:10] in p.power_lines(0.0, dict(charging, battery_w=-9.84))[0]), (True, True)),
            check("no readings at all", untip(p.power_lines(None, None)), ["Charger unavailable | %s" % p.MUTED])]
split_drawn = []
class SplitView:
    width, height, line_height = 952, 22, 24
    def fill(self, x0, y0, x1, y1, rgba): split_drawn.append(("fill", x0, x1, rgba[:3]))
    def text_width(self, text, font=None): return 6 * len(text)
    def text(self, x, y, text, rgb, font=None, under=None): split_drawn.append(("text", x, text, rgb))
p.bars.split(SplitView(), flow(60.0, 15.0)["segments"])
results += [check("split bar: segments by share with a 1 pt gap, the last to the edge, labels inside, white on blue",
                  [d for d in split_drawn], [("fill", 0, 712, BLUE), ("text", 6, "Mac 45 W · 75%", p.bars.WHITE), ("fill", 714, 952, G), ("text", 720, "Battery 15 W · 25%", p.bars.INK)])]
results += [check("SMC request keeps the C layout", (p.ctypes.sizeof(p._SMCKeyData), p._SMCKeyData.info.offset, p._SMCKeyData.result.offset, p._SMCKeyData.data32.offset, p._SMCKeyData.bytes.offset), (80, 28, 40, 44, 48))]
try:
    real = p.Power()
    results += [check("this Mac's charger reading is a number of watts", isinstance(real.watts_in(), float), True),
                check("this Mac's battery state", sorted(real.battery() or {}), ["battery_w", "charging", "full", "percent", "plugged", "rating"]),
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

# ---- the monitor's main loop, one tick at a time, writing into a list
sent = []
monitor = p.Monitor(write=sent.append, power=FakePower([], dict(charging, plugged=False, charging=False, battery_w=-5.0)))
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
            check("menu has the menu bar line, then the dropdown", (body[0].startswith("| image="), body[1], body[2].startswith("Delay ")), (True, "---", True)),
            check("an unchanged menu is not sent again", unchanged, 2),
            check("a hanging start turns the item red with the delay", (monitor.header, len(sent)), (("%s · 30s" % p.fmt_load(monitor.samples[-1]["load"]), p.RED, None), 4)),
            check("one history row queued per reading, with the delay and the watts", (monitor.rows.qsize(), sorted(monitor.rows.queue[0][2])), (1, ["delay", "gap", "heat", "level", "mem", "power", "swap"])),
            check("without the SMC's system watts, on battery: the battery's watts", (monitor.samples[-1]["mw"], monitor.rows.queue[0][2]["power"]), (5.0, 5.0))]
monitor.menu_windows = (2, up + 6.5)                                # a submenu was seen open half a second ago
monitor.sample(time.time(), up + 7); monitor.body = "changed dropdown\n"; monitor.emit(up + 7)
results += [check("with a submenu open the dropdown is held: nothing is sent", len(sent), 4)]
monitor.menu_windows = (2, up + 3); monitor.emit(up + 7)            # the same answer, but 4 s old: not trusted
results += [check("a stale answer about submenus does not hold the dropdown", sent[-2].decode().split("---\n", 1)[1], "changed dropdown\n")]
monitor.body = "changed again\n"; monitor.menu_windows = (1, up + 8); monitor.emit(up + 8)
results += [check("with only the dropdown open it moves on", sent[-2].decode().split("---\n", 1)[1], "changed again\n"),
            check("unplugged: no watts in the menu bar, on battery in the dropdown", ("W" in monitor.header[0], "Mac uses 5.0 W: all of it from the battery" in first[0].decode()), (False, True))]

plugged = p.Monitor(write=[].append, power=FakePower([50.0, 52.0, 54.0, 56.0, 58.0, 20.0], charging))
plugged.power.temp_c = 90.4
plugged.memory, plugged.heat = p.memory_stats(), p.thermal_state()
for second in range(5): plugged.tick(time.time(), up + second)          # first tick samples one reading, the next four wait
first_header = plugged.header[0]
plugged.tick(time.time(), up + 5)                                     # second sample: the mean of the four readings since
results += [check("plugged in: the first reading shows at once", first_header.endswith(" · 50W"), True),
            check("plugged in: watts are averaged over the readings since the last sample", (plugged.samples[-1]["w"], plugged.header[0].endswith(" · 48W")), (48.0, True)),
            check("plugged in: the dropdown has the charger card", ("Charging · battery 78%" in plugged.body, "Charger gives 48 W: 33 W run the Mac, 15 W charge the battery" in plugged.body), (True, True))]
def cpu_card_top(body):
    """The CPU card's heading and the line under it, without their parameters."""
    lines = body.split("\n")
    start = next(i for i, line in enumerate(lines) if line.startswith("CPU load "))
    return [line.split(" | ")[0] for line in lines[start:start + 2]]
results += [check("with a chip temperature: the load heads the CPU card, the temperature is the line under it", cpu_card_top(plugged.body),
                  ["CPU load %s · %.1f× cores · ≈%d waiting" % (p.fmt_load(plugged.samples[-1]["load"]), plugged.samples[-1]["load"] / plugged.cores,
                                                                max(0, round(plugged.samples[-1]["load"] - plugged.cores))),
                   "Temperature 90 °C · 82% of the 110 °C throttle point"]),
            check("without one: no temperature line", any(line.startswith("Temperature ") for line in first[0].decode().split("\n")), False)]

# ---- cores, watts and fans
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
            check("a core counts as busy from half the time", cores.busy_count([100, 50, 49, 0]), 2),
            check("CPU watts from a powermetrics sample; none from one without them or from garbage", [
                cores.cpu_watts_of(plistlib.dumps({"processor": {"cpu_power": 15956.0}})), cores.cpu_watts_of(plistlib.dumps({"elapsed_ns": 5})), cores.cpu_watts_of(b"<plist")],
                  [15.956, None, None]),
            check("watts between two energy readings; a counter that went back is left out", cores.watts_between({"GPU Energy": 10.0, "CPU Energy": 50.0}, {"GPU Energy": 12.5, "CPU Energy": 40.0}, 5.0),
                  {"GPU Energy": 0.5}),
            check("watts format", [p.fmt_watts(0.14), p.fmt_watts(9.94), p.fmt_watts(53.04)], ["0.1 W", "9.9 W", "53 W"]),
            check("fan line: the faster fan's share of its top speed, then each fan's speed; no heat", [
                p.fan_line([(4307.0, 7826.0), (4658.0, 7826.0)]), p.fan_line([(1500.0, 7826.0)]), p.fan_line([(6400.0, 7826.0)])],
                  ["Fans 60%% of top speed · fan 1 4,307 rpm · fan 2 4,658 rpm | color=%s size=12" % p.ORANGE, "Fan 19%% of top speed · 1,500 rpm | color=%s size=12" % p.GREEN,
                   "Fan 82%% of top speed · 6,400 rpm | color=%s size=12" % p.RED]),
            check("temperature line: says when the heat slows the CPU", [" · CPU slowed by heat |" in p.temp_line(70.0, heat) for heat in (0, 1, 2, 3, None)], [False, False, True, True, False]),
            check("temperature line: green under 85% of the throttle point, orange to 95%, red from there", [
                (line.split(" | ")[0], line.split("color=")[1].split()[0]) for line in (p.temp_line(c, 0) for c in (62.3, 92.9, 93.6, 103.9, 104.6, 121.0))],
                  [("Temperature 62 °C · 57% of the 110 °C throttle point", p.GREEN), ("Temperature 93 °C · 84% of the 110 °C throttle point", p.GREEN),
                   ("Temperature 94 °C · 85% of the 110 °C throttle point", p.ORANGE), ("Temperature 104 °C · 94% of the 110 °C throttle point", p.ORANGE),
                   ("Temperature 105 °C · 95% of the 110 °C throttle point", p.RED), ("Temperature 121 °C · 110% of the 110 °C throttle point", p.RED)]),
            check("temperature line: macOS's heat state wins when it is worse; none without a reading", [
                p.temp_line(70.0, 2).split("color=")[1].split()[0], p.temp_line(70.0, 3).split("color=")[1].split()[0], p.temp_line(104.6, 2).split("color=")[1].split()[0],
                p.temp_line(70.0, None).split("color=")[1].split()[0], p.temp_line(None, 3)], [p.ORANGE, p.RED, p.RED, p.GREEN, None]),
            check("fan line: stopped fans, no fans, unknown fans", [p.fan_line([(0.0, 7826.0), (0.0, 7826.0)]), p.fan_line([]), p.fan_line(None)],
                  ["Fans off | color=%s size=12" % p.GREEN, None, None])]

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
fresh = power.latest(); clock[0] = 100.0 + cores.CPU_WATTS_FRESH_S + 1; stale = power.latest()
refused = cores.CpuPower(command=["/usr/bin/false"], clock=lambda: 0.0); refused.start(); refused.process.wait()
results += [check("powermetrics samples, NUL-separated, read as they come: the newest wins", (read, fresh), (True, 15.5)),
            check("an old reading is not shown; without the sudo rule nothing is", (stale, refused.latest()), (None, None))]

atlas = p.pill.load_atlas()
cpu_groups = [{"label": "Super", "values": [100] * 6, "color": core_chart.LEVEL_COLORS[0], "width": core_chart.CPU_COLUMN_W, "cluster": 6},
              {"label": "Performance", "values": [62, 40, 0, 1, 100, 3] * 2, "color": core_chart.LEVEL_COLORS[1], "width": core_chart.CPU_COLUMN_W, "cluster": 6}]
gpu_group = [{"label": "", "values": [7] * 20, "color": core_chart.GPU_COLOR, "width": core_chart.GPU_COLUMN_W, "cluster": 20}]
def drawn(size, draw):
    """Draw into a card-coloured canvas of `size` pt; how many pixels differ from the card."""
    canvas = chart.Canvas(size[0] * 2, size[1] * 2, atlas["small"], background=(30, 30, 32))
    draw(chart.View(canvas, 0, 0, canvas.width, canvas.height))
    return sum(1 for i in range(0, len(canvas.pixels), 4) if canvas.pixels[i:i + 3] != bytes((30, 30, 32)))
watt_points = [(0.0, 20.0, 0.1), (0.5, None, None), (0.6, 53.4, 9.5), (1.0, 40.0, 0.2)]
results += [check("CPU columns: 6 + 12 columns with a cluster gap, a label row (pt)", core_chart.columns_size(cpu_groups, atlas["small"]), (6 * 10 + 5 * 2 + 18 + 12 * 10 + 10 * 2 + 6, 30 + 4 + 12)),
            check("GPU columns: no labels, no label row (pt)", core_chart.columns_size(gpu_group, atlas["small"]), (20 * 5 + 19 * 2, 30)),
            check("a label with a character the atlas lacks: no size, so no drawing", core_chart.columns_size([dict(gpu_group[0], label="Ünknown")], atlas["small"]), None),
            check("the temperature line draws with no missing glyph (° is in the card atlas)", [ch for ch in p.temp_line(98.0, 1).split(" | ")[0] if ch not in atlas["text"]["glyphs"]], []),
            check("columns and watts lines draw into a card", (drawn(core_chart.columns_size(cpu_groups, atlas["small"]), lambda v: core_chart.draw_columns(v, cpu_groups)) > 1000,
                                                              drawn(core_chart.watts_size(atlas["small"]), lambda v: core_chart.draw_watts(v, watt_points, 60)) > 200), (True, True)),
            check("watts plot size: the plot and its legend line (pt)", core_chart.watts_size(atlas["small"]), (240, 20 + 4 + 12)),
            check("watts plot points: the newest reading, stamped just after now, at the right edge; older ones placed; out of the window dropped",
                  p.watts_points([{"t": 400.0 - 601, "cw": 9.0}, {"t": 100.0, "cw": 5.0, "gw": 1.0}, {"t": 400.04, "cw": 6.0}], 400.0), [(0.5, 5.0, 1.0), (1.0, 6.0, None)]),
            check("watts plot top: next 10 W above the peak", [core_chart.watts_top(points) for points in ([(0, 53.4, 0.1)], [(0, 50.0, None)], [(0, None, None)])], [60, 60, 10])]

real_thermal_state, p.thermal_state = p.thermal_state, lambda: 1     # heat fair, whatever this Mac's is now
fanned = p.Monitor(write=[].append, power=FakePower([], charging))
class FakeCpuPower:
    def latest(self): return 53.04
fanned.power.fan_list, fanned.cpu_power = [(4307.0, 7826.0), (4658.0, 7826.0)], FakeCpuPower()
fanned.memory, fanned.heat = p.memory_stats(), 1
fanned.gpu, fanned.gpu_w = (7, 20), 0.1
fanned.core_busy = [100] * 6 + [62, 40, 0, 1, 100, 3] * 2
fanned.tick(time.time(), up)
fanless = p.Monitor(write=[].append, power=FakePower([], charging))
fanless.power.fan_list = []
fanless.memory, fanless.heat = p.memory_stats(), 1
fanless.tick(time.time(), up)
p.thermal_state = real_thermal_state
lines = fanned.body_lines(time.time(), up)                            # the sections the cards are drawn from
cpu_at = next(i for i, line in enumerate(lines) if line.startswith("CPU load "))
gpu_at = next(i for i, line in enumerate(lines) if line.startswith("GPU "))
fans_at = next(i for i, line in enumerate(lines) if line.startswith("Fans "))
results += [check("with fans: in the CPU card under its heading (and the temperature), without the heat; Delay opens the dropdown",
                  (untip(lines[fans_at]), cpu_at < fans_at <= cpu_at + 2, "---" not in lines[cpu_at:fans_at], lines[0].startswith("Delay ")),
                  ("Fans 60%% of top speed · fan 1 4,307 rpm · fan 2 4,658 rpm | color=%s size=12" % p.ORANGE, True, True, True)),
            check("the CPU heading's tip explains the fans too, only when there are fans",
                  ("Fans: how hard" in lines[cpu_at], any("Fans: how hard" in line for line in fanless.body_lines(time.time(), up))), (True, False)),
            check("CPU heading ends with Apple's CPU watts", untip(lines[cpu_at]).split(" | ")[0].endswith(" waiting · 53 W"), True),
            check("under the fans: the columns, busy cores, the watts plot", (lines[fans_at + 1].startswith("| image=@cores "), lines[fans_at + 2], lines[fans_at + 3].startswith("| image=@watts ")),
                  (True, "10 of 18 cores busy (over half the time) | size=12 %s" % p.TEXT, True)),
            check("GPU section: watts in the heading, its 10 minutes with its columns beside them, saying macOS gives one figure",
                  (lines[gpu_at].split(" | ")[0], lines[gpu_at + 1].endswith("color=%s" % p.GREEN), lines[gpu_at + 2].startswith("| image=@gpu "), lines[gpu_at + 2].endswith(" beside=true"),
                   lines[gpu_at + 3].split(" | ")[0].endswith("· macOS reports the GPU as one figure")),
                  ("GPU 7% busy · 20 cores · 0.1 W", True, True, True, True)),
            check("the GPU section comes right after the CPU's, before the 48 hours; the CPU columns are the CPU's only",
                  (cpu_at < gpu_at < next(i for i, line in enumerate(lines) if line.startswith("Last 48 hours")),
                   lines[gpu_at - 1], [group["label"] for group in fanned.core_column_groups()][-1] != "GPU"), (True, "---", True)),
            check("disk: beside the RAM heading in its colour, no card of its own, not on the RAM note", (lambda ls: (ls[next(i for i, line in enumerate(ls) if line.startswith("RAM pressure")) + 1].startswith("| image=@disk "),
                      ls[next(i for i, line in enumerate(ls) if line.startswith("RAM pressure")) + 1].endswith(" beside=true"), any(line.startswith("Disk") for line in ls), any("disk" in line for line in ls if line.startswith("Last 10 min · peak"))))(
                      untip((setattr(fanless, "disk", (22.4, 494.4)), fanless.body_lines(time.time(), up))[1])), (True, True, False, False)),
            check("the disk drawing: its text and colour, a new key when either changes", [fanless.drawers(time.time())["@disk"][0] for fanless.disk in ((22.4, 494.4), (9.47, 494.4))],
                  [("Disk 22 GB free", p.ORANGE), ("Disk 9.4 GB free", p.RED)]),
            check("disk unread: the RAM heading alone", (lambda ls: (any(line.startswith("| image=@disk") for line in ls), "@disk" in fanless.drawers(time.time())))(
                      untip((setattr(fanless, "disk", None), fanless.body_lines(time.time(), up))[1])), (False, False)),
            check("heat: on the fan line with fans; its own section, with the no-fan note, without", (any("Heat:" in line for line in untip(fanned.body.split("\n"))), "No fan:" in fanned.body, "Heat: fair" in fanless.body, "No fan:" in fanless.body, fanless.body.split("\n")[0].startswith("Delay ")),
                  (False, False, True, True, True))]

# ---- the dropdown drawn as cards
sample = ["Fans 2,500 rpm · 32% of max speed · heat fair | color=#30d158 size=13", "---",
          "CPU load 5.2 · 0.3× cores | color=#30d158 size=13", "| image=@cores width=100 height=30", "3 of 18 cores busy · CPU 15 W | size=12 " + p.TEXT,
          "▁▂▃▄▅▆▇█  ▁ | font=Menlo size=12 trim=false color=#30d158", "Last 10 min · full bar = 18 cores | size=11 " + p.MUTED, "---",
          "Last 48 hours · T3 did not freeze | size=13 " + p.TEXT, "| image=@chart width=50 height=20 href=file:///x.html webview=true webvieww=640 webviewh=344",
          "When T3 freezes · last 7 days | " + p.TEXT, "--Most freezes: none | size=13", "--Open data folder | href=file:///d/", "---",
          "Top CPU (100% = 1 core) | size=11 " + p.MUTED, "node ×3      91% | font=Menlo size=12 " + p.TEXT + " " + p.ACTIVITY_MONITOR, "Open Activity Monitor | " + p.ACTIVITY_MONITOR]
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
            check("a card takes its section's click: the chart opens larger, Top CPU opens Activity Monitor; others have none",
                  [("href=file:///x.html webview=true webvieww=640 webviewh=344" in c, "bash=/usr/bin/open" in c) for c in cards_only],
                  [(False, False), (False, False), (True, False), (False, True)]),
            check("cards are PNGs as wide as the card, drawings get their size in pixels", (first_card[:8], cards_only[1].split(" ")[2], ("@cores", 200, 60) in drawings, ("@chart", 100, 40) in drawings),
                  (b"\x89PNG\r\n\x1a\n", "width=%d" % cards.WIDTH, True, True)),
            check("an unchanged section is not drawn again", (again == out, len(drawings)), (True, 2)),
            check("SwiftBar lines read back", [cards.parse("Text · more | color=#1,#2 size=11"), cards.parse("| image=@x width=1 height=2")],
                  [("Text · more", {"color": "#1,#2", "size": "11"}), ("", {"image": "@x", "width": "1", "height": "2"})]),
            check("long notes wrap after a dot, long lines end in an ellipsis", (cards._wrap("aaaa · bbbb · cccc", atlas["note"], cards._width("aaaa · bbbb ·", atlas["note"]) + 1),
                                                                             cards._fit("abcdefgh", atlas["text"], cards._width("abc…", atlas["text"]))),
                  (["aaaa · bbbb ·", "cccc"], "abc…")),
            check("characters a font lacks are drawn as ?", cards._known("node ✓", atlas["mono"]), "node ?")]
placed = []
beside_card = cards.render(["GPU 7% busy | size=13", "▁▂▃ | font=Menlo size=12 color=#30d158", "| image=@gpu width=60 height=14 beside=true", "note | size=11"],
                           {"@gpu": ((1,), lambda view, dark: placed.append((view.x, view.y, view.width, view.height)))}, True, atlas)
alone_card = cards.render(["GPU 7% busy | size=13", "▁▂▃ | font=Menlo size=12 color=#30d158", "note | size=11"], {}, True, atlas)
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
results += [check("a drawing beside a row: right of its 3 bars after the gap, bottoms level, no extra height",
                  (placed[0][0], placed[0][2:], beside_card[2] == alone_card[2]),
                  ((cards.PAD_X + 3 * (cards.BAR_W + cards.BAR_GAP) + cards.BESIDE_GAP) * 2, (120, 28), True))]
corner = chart.Canvas(40, 40, atlas["text"], background=(30, 30, 32)); cards._shape(corner, cards.COLOURS[True])
results += [check("a card's margin and corner are clear, its middle is solid", (corner.pixels[3], corner.pixels[(cards.MARGIN * 2 * 40) * 4 + 3], corner.pixels[(20 * 40 + 20) * 4 + 3]), (0, 0, 255)),
            check("see-through colours mix with a card's background", chart.Canvas(1, 1, atlas["text"], background=(0, 0, 0)).solid((255, 255, 255, 51)), (51, 51, 51, 255))]
before = p.Monitor(write=[].append, power=FakePower([], charging))
before.memory, before.heat, before.core_busy = p.memory_stats(), 1, [50] * before.cores
before.tick(time.time(), up)
plain = before.body
before.draw_cards(True); before.tick(time.time(), up + 0.5)
results += [check("before the first cards: plain rows, the drawings left out", ("@cores" in plain, plain.split("\n")[0].startswith("Delay ")), (False, True)),
            check("once the worker drew cards, the dropdown is the cards", (before.body == before.drawn.body, before.body.startswith("| image=")), (True, True)),
            check("the dropdown counts as open while its menu window was seen in the last 3 s", [
                (setattr(before, "menu_windows", (count, at)), before.dropdown_open(10.0))[1] for count, at in ((1, 9.0), (0, 9.5), (1, 6.0))], [True, False, False])]

# ---- one reading, one set of figures: the tab's pill, the cards and the page
class Moving(FakePower):
    """Watts that change with every reading, the charger's and the whole Mac's never the same."""
    def __init__(self): self.at, self.system_w, self.state = 40.0, 70.0, dict(charging, battery_w=0.0, charging=False)
    def watts_in(self): self.at += 7.0; return self.at
one_reading = p.Monitor(write=[].append, power=Moving(), peer_config={
    "name": "MacBook Pro", "address": "100.64.0.1", "port": 1, "token": "t", "peers": [{"name": "MacBook Air", "address": "100.64.0.2"}]})
one_reading.memory, one_reading.heat = p.memory_stats(), 1
one_reading.report = {"computed_at": 1.0, "conditions": None, "timeline": dict(tl, power=[None], power_peaks=[30.0], power_mean=20.0, power_since=tl["start"])}
one_reading.tick(time.time(), up)
one_reading.draw_cards(True)
drawn_w = one_reading.samples[-1]["w"]
one_reading.tick(time.time(), up + 5)                                  # a newer reading the worker has not drawn yet
newer_w = one_reading.samples[-1]["w"]
page_now = one_reading.web_state()
own_tab = next(tab for tab in page_now["tabs"] if tab["key"] == "this")
still_lines = [line.split(" | ")[0] for line in one_reading.drawn.still.body_lines(time.time(), up)]
written = "%d W" % drawn_w
results += [check("a newer reading moves the menu bar, not the tab alone: the tab keeps the cards' reading until they are drawn again",
                  (newer_w != drawn_w, one_reading.header[0].endswith("· %dW" % newer_w), own_tab["pill"][0][0].endswith("· %dW" % drawn_w), page_now["bodies"]["this"] == one_reading.drawn.body),
                  (True, True, True, True)),
            check("the charger's watts, the Mac's in its bar and in the power line: one figure, and the peak never under it",
                  (any(line.startswith("Power use %s now" % written) and "peak %s" % written in line for line in still_lines), "Charger gives %s: all of it runs the Mac" % written in still_lines,
                   p.power_flow(drawn_w, one_reading.battery, 70.0)["segments"][0][0]), (True, True, "Mac %s · 100%%" % written)),
            check("the Mac's watts add up with the charger's and the battery's as written; the SMC's own only on battery or without the battery's flow",
                  [p.mac_watts_shown(*args) for args in ((60.4, {"battery_w": 10.6}, 55.0), (70.0, {"battery_w": -20.0}, 80.0), (44.0, {"battery_w": 0.3}, 52.1), (0.0, {"battery_w": -9.0}, 9.4), (44.0, None, 52.1))],
                  [49, 90, 44.0, 9.4, 52.1]),
            check("CPU busy: the mean of the columns beside it", any(line.endswith(" · 50% busy") for line in (lambda m: (setattr(m, "core_busy", [100, 0] * (m.cores // 2)), [l.split(" | ")[0] for l in m.body_lines(time.time(), up)])[1])(one_reading)), True),
            check("a copy kept for drawing holds no earlier copy", [getattr(one_reading.still, name) for name in ("still", "drawn", "body_drawn", "peer_drawn")], [None] * 4)]
one_reading.draw_peer_cards(True)
peer_pill, peer_body, _ = one_reading.drawn_for_peer(True)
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
            check("power over the window: the mean of every reading, and the first one's time", (ptl["power_mean"], ptl["power_since"]), (round((240 * 25.0 + 100.4) / 242, 1), P0 + B)),
            check("power arrays line up with the load arrays", (len(ptl["power"]), len(ptl["minute_power"])), (len(ptl["peaks"]), len(ptl["minutes"]))),
            check("power scale: the first step at or above the peak", [chart.power_top(v) for v in ([None], [9.9], [10.0], [31], [95], [None, 140.2], [999])], [10, 10, 10, 40, 100, 150, 400])]
ppage = chart.page(ptl, 150, 400, 1, 5)
pdata = json.loads(ppage[ppage.index("const D = ") + 10:ppage.index(";\nconst RANGES")])
results += [check("the page carries the minute watts and their reading counts, so a bar weighs every reading alike", (
                pdata["power"] == ptl["minute_power"], pdata["powerCounts"] == ptl["minute_power_counts"], pdata["powerPeaks"] == ptl["minute_power_peaks"], pdata["powerSteps"][0]),
                  (True, True, True, 10))]
empty_power = dict(ptl, power=[None] * len(ptl["power"]), power_peaks=[None] * len(ptl["power"]))
results += [check("the power chart draws its bars, and an empty one only its frame", (
                drawn((chart.WIDTH, chart.POWER_HEIGHT), lambda v: chart.draw_power(v, ptl)) > drawn((chart.WIDTH, chart.POWER_HEIGHT), lambda v: chart.draw_power(v, empty_power)) + 500,
                drawn((chart.WIDTH, chart.POWER_HEIGHT), lambda v: chart.draw_power(v, empty_power, dark=False)) > 0), (True, True))]
card = p.power_use_lines(ptl, 21.24)
since_text = (lambda t: "%s %d %s" % (time.strftime("%a", t), t.tm_mday, time.strftime("%b %H:%M", t)))(time.localtime(P0 + B))
results += [check("power line: the watts now, the 48 h average and peak, and since when they are recorded", card[0],
                  "Power use 21 W now · average %s · peak 95 W · since %s | size=12 %s" % (p.fmt_watts(ptl["power_mean"]), since_text, p.TEXT)),
            check("power chart: a drawing of its own size, with no click action of its own", (card[1].startswith("| image=@power "), "height=%d" % chart.POWER_HEIGHT in card[1], "href" in card[1]), (True, True, False)),
            check("power line: no 'since' once the readings fill the 48 hours", p.power_use_lines(dict(ptl, power_since=ptl["start"] + 60), 21.24)[0].split(" | ")[0].endswith(" · peak 95 W"), True),
            check("power line: nothing on a Mac with no reading; 'nothing recorded yet' before the first row is in the history", (
                p.power_use_lines(dict(empty_power, power_mean=None, power_since=None), None), p.power_use_lines(dict(empty_power, power_mean=None, power_since=None), 9.0)[0].split(" | ")[0]),
                  ([], "Power use 9.0 W now · nothing recorded yet")),
            check("timeline card: load chart without its time axis, power line, power chart with the axis, then the freezes submenu; the legend is in the tooltip",
                  [line.split(" ")[0] if not line.startswith("| image=") else line.split()[1] for line in p.timeline_lines(report, 21.24)[:5]],
                  ["Last", "image=@chart-bare", "Power", "image=@power", "What"]),
            check("the bare load chart is its axis shorter, and still opens the larger charts", (chart.BARE_HEIGHT, "href=file://" in p.timeline_lines(report, 21.24)[1]), (chart.HEIGHT - chart.AXIS_H + 1, True)),
            check("timeline card without watts: the note explains the delay line as before", p.timeline_lines(dict(report, timeline=dict(empty_power, power_mean=None, power_since=None)), None)[2].split(" | ")[0],
                  "Bars: highest load per 20 min · line above them: delay of 1 s or more · ▼ T3 froze 5 s or more"),
            check("the whole Mac's watts: the SMC's reading, else charger less battery charging, else the battery's on battery", [
                p.mac_watts(21.0, 54.0, {"plugged": True, "battery_w": 33.0}), p.mac_watts(None, 54.0, {"plugged": True, "battery_w": 33.0}),
                p.mac_watts(None, 0.0, {"plugged": True, "battery_w": -9.5}), p.mac_watts(None, None, {"plugged": False, "battery_w": -9.5})], [21.0, 21.0, 9.5, 9.5]),
            check("the whole Mac's watts: unknown, never a guess, without the charger's reading while plugged in or without the battery's", [
                p.mac_watts(None, None, {"plugged": True, "battery_w": 30.0}), p.mac_watts(None, None, {"plugged": True, "battery_w": -10.0}),
                p.mac_watts(None, 54.0, None), p.mac_watts(None, 54.0, {"plugged": True, "battery_w": None})], [None, None, None, None])]
h.DATA_DIR, h.STATE_FILE, h.STALLS_FILE, h.STALL_LOG = saved

metered = p.Monitor(write=[].append, power=FakePower([54.0] * 6, charging))
metered.power.system_w = 20.6
metered.memory, metered.heat = p.memory_stats(), 1
for second in range(6): metered.tick(time.time(), up + second)
results += [check("the SMC's system watts are averaged per reading and queued for the history", (metered.samples[-1]["mw"], metered.rows.queue[-1][2]["power"]), (20.6, 20.6))]
metered.report = report
mlines = metered.body_lines(time.time(), up + 6)
starts = [line.split(" ")[0] for line in mlines]
results += [check("in the dropdown the power line sits in the 48-hour card, under the load chart", (
                mlines[starts.index("Power") - 1].startswith("| image=@chart-bare "), starts.index("Last") < starts.index("Power") < starts.index("What") < starts.index("Charging")), (True, True))]

# ---- tooltips: an ⓘ on every card, the explanation when the pointer rests on it
heads = [line for line in mlines if line != "---" and (mlines.index(line) == 0 or mlines[mlines.index(line) - 1] == "---")]
results += [check("every section's first line carries a tooltip", [line.split(" | ")[0][:20] for line in heads if ' tooltip="' not in line], []),
            check("tooltips have no double quote inside and break lines with \\n", all(line.split(' tooltip="', 1)[1].count('"') == 1 and "\\n" in line for line in heads), True),
            check("the CPU tooltip names this Mac's cores", "%d cores: above %d, tasks wait" % (metered.cores, metered.cores) in next(line for line in heads if line.startswith("CPU load")), True),
            check("tooltips stay short: at most 7 lines, none longer than TIP_LINE_MAX (macOS wraps longer ones)", [name for name in dir(p) if name.endswith("_TIP") and (
                len(getattr(p, name).split("\n")) > 7 or max(len(line) for line in getattr(p, name).replace("%d", "99").split("\n")) > p.TIP_LINE_MAX)], []),
            check("quoted parameters keep their spaces and their \\n, as SwiftBar reads them", cards.parse('Text | color=#1 tooltip="a b\\nc · d" size=11 x=\'e f\''),
                  ("Text", {"color": "#1", "tooltip": "a b\\nc · d", "size": "11", "x": "e f"})),
            check("an unclosed quote runs to the end of the line", cards.parse('T | tooltip="a b'), ("T", {"tooltip": "a b"}))]
tipped = cards.assemble(["Delay 0.1 s · on time | color=#30d158 size=13" + p.tip("What it is\nHow it works"), "note | size=11"], {}, True)
plain_card = cards.assemble(["Delay 0.1 s · on time | color=#30d158 size=13", "note | size=11"], {}, True)
results += [check("a card takes its first line's tooltip, as SwiftBar reads it", cards.parse(tipped[0])[1].get("tooltip"), "What it is\\nHow it works"),
            check("a card without a tooltip has none", "tooltip" in cards.parse(plain_card[0])[1], False)]
icon_card = cards.render(["Delay | size=13" + p.tip("x")], {}, True, atlas)
bare_card = cards.render(["Delay | size=13"], {}, True, atlas)
results += [check("the ⓘ is drawn on a card with a tooltip only, at the same size", (icon_card[0] != bare_card[0], icon_card[1:] == bare_card[1:]), (True, True)),
            check("a long heading stops before the ⓘ", cards.render(["W" * 200 + " | size=13" + p.tip("x")], {}, True, atlas) != cards.render(["W" * 200 + " | size=13"], {}, True, atlas), True)]

# ---- formatting
results += [check("swap rate over the window", p.swap_rate([{"up": 0, "sw": 0}, {"up": 40, "sw": 100e6}, {"up": 100, "sw": 400e6}], 60), 5.0),
            check("swap rate: counter reset", p.swap_rate([{"up": 40, "sw": 900e6}, {"up": 100, "sw": 400e6}], 60), None),
            check("swap rate: one sample", p.swap_rate([{"up": 100, "sw": 400e6}], 60), None),
            check("rate format", (p.fmt_rate(0), p.fmt_rate(9.94), p.fmt_rate(95.4)), ("0.0 MB/s", "9.9 MB/s", "95 MB/s")),
            check("delay format, rounded down in steps", [p.fmt_delay(v) for v in (1, 1.6, 9.9, 12, 48, 59.9, 60, 119, 1213)], ["1s", "1s", "9s", "10s", "45s", "55s", "1m", "1m", "20m"])]
rows7 = [{"name": "Delay 5 s or more", "hours": 1.2, "freezes": 28}, {"name": "RAM under pressure", "hours": 34.0, "freezes": 65},
         {"name": "Mac hot", "hours": 0.0, "freezes": 0}, {"name": "Load above 400", "hours": 5.5, "freezes": 44},
         {"name": "Swapping to disk", "hours": 0.1, "freezes": 3}, {"name": h.NO_CONDITION, "hours": 57.1, "freezes": 36}]
card, items = p.freeze_card({"since": 0, "hours": 100.0, "unmatched": 0, "freezes": 120, "rows": rows7})
R, O2, G2 = p.rgb(p.RED), p.rgb(p.ORANGE), p.rgb(p.GREEN)
results += [check("freeze card: the count, the worst slow-down against calm, the rows, what is missing, what a freeze is", [line.split(" | ")[0] for line in untip(card)],
                  ["T3 froze 120 times in 7 days", "Most often with delay 5 s or more: 37× as often as when calm", "| image=@freezes width=476 height=72",
                   "Not long enough to judge: swapping to disk (6 min) · not seen: Mac hot", "A freeze: T3's server stuck for 2 s or more · bar: freezes per hour"]),
            check("freeze card heading takes the worst row's colour", card[0].split("color=")[1].split()[0], p.RED),
            check("freeze rows: worst first, calm among them by its rate; bar against the worst; how often, in words; 10× calm red, 3× orange",
                  [(name, round(share, 3), label, colour) for name, share, label, colour in items],
                  [("Delay 5 s or more", 1.0, "28 in 1.2 h · 1 every 3 min", R), ("Load above 400", 0.343, "44 in 5.5 h · 1 every 8 min", R),
                   ("RAM under pressure", 0.082, "65 in 34 h · 1 every 31 min", O2), (h.NO_CONDITION, 0.027, "36 in 57 h · 1 every 1.6 h", G2)]),
            check("no freezes: said in green, rows with their hours, empty bars", (lambda c: (untip(c[0][0]), [(n, s_, l) for n, s_, l, _ in c[1]]))(
                      p.freeze_card({"since": 0, "hours": 50.0, "unmatched": 0, "freezes": 0, "rows": [{"name": "RAM under pressure", "hours": 11.6, "freezes": 0}, {"name": h.NO_CONDITION, "hours": 113.3, "freezes": 0}]})),
                  ("T3 did not freeze in 7 days | color=%s size=13" % p.GREEN, [("Calm (none of these)", 0, "0 in 113 h"), ("RAM under pressure", 0, "0 in 12 h")])),
            check("freezes only when calm, or only under a slow-down", [untip(p.freeze_card({"since": 0, "hours": 50.0, "unmatched": 0, "freezes": f, "rows": [
                      {"name": "RAM under pressure", "hours": 10.0, "freezes": ram}, {"name": h.NO_CONDITION, "hours": 40.0, "freezes": calm}]})[0][1]).split(" | ")[0] for f, ram, calm in ((3, 0, 3), (2, 2, 0))],
                  ["Most often when calm: no slow-down to blame", "Most often with RAM under pressure · never when calm"]),
            check("hours in words", [p.fmt_hours(v) for v in (0.04, 0.5, 1.58, 9.96, 57.1)], ["2 min", "30 min", "1.6 h", "10 h", "57 h"])]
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
            check("the submenu holds the card as one image, then the data folder", [line.split("=")[0] for line in p.timeline_lines(dict(freezer.report, timeline=tl), None, ("PNG", 500, 150))[-3:]],
                  ["What makes T3 freeze · last 7 days | color", "--| image", "--Open data folder | href"]),
            check("before the image: the card's text lines in the submenu", [line.split(" | ")[0] for line in p.timeline_lines(dict(freezer.report, timeline=tl), None, None) if line.startswith("--")][:2],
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
server = peers.Server(local, lambda: own, lambda dark: drawn[0], chart_page, allow_any_address=True)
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
drawn[0] = ([("38 · 58W", "#30d158")], "| image=PNG width=500 height=90\n", 42.0)
status, answer = ask("/dropdown?dark=0")
results += [check("a wrong token gets nothing, and asks for no drawing", (ask("/dropdown", "wrong")[0], ask("/pill", "wrong")[0], server.asks), (403, 403, 2)),
            check("before the first drawing: try again later; the ask counted, so the monitor draws", (status_before, asks_before), (503, 1)),
            check("the pill alone, which draws nothing", (pill_answer[0], json.loads(pill_answer[1]), server.asks >= 1), (200, {"name": "MacBook Pro", "pill": [["40 · 60W", "#30d158"]]}, True)),
            check("the right token gets the dropdown with the pill of the same reading, not the newest, its summary time and the Mac's name", (status, json.loads(answer)),
                  (200, {"name": "MacBook Pro", "pill": [["38 · 58W", "#30d158"]], "body": "| image=PNG width=500 height=90\n", "chart_at": 42.0})),
            check("the asker's appearance is kept for the next drawing", server.dark, False),
            check("the chart page", ask("/chart"), (200, b"<p>chart</p>")),
            check("anything else: not found", ask("/other")[0], 404)]
stranger = peers.Server(dict(local, peers=[{"name": "Other", "address": "100.64.0.9"}]), lambda: own, lambda dark: drawn[0], chart_page, allow_any_address=True)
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
    return json.dumps({"name": "MacBook Air", "pill": [["2.4", "#30d158"]], "body": "| image=X href=file:///Users/someone/Library/Application%20Support/SwiftBar/data/pressure/chart.html webview=true\n", "chart_at": 7.0}).encode()
one = dict(good, port=1)
viewer = peers.Viewer(one, lambda: opened[0], lambda: False, 5, clock=lambda: clock[0], fetch=fake_fetch)
for name in os.listdir(peers.SELECT_DIR): os.remove(os.path.join(peers.SELECT_DIR, name))
viewer.step()
asked_while_own = (list(calls), dict(viewer.pills))
del calls[:]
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
            check("the Air still drawing its first dropdown is no failure", first_answer_wait, (None, None)),
            check("showing the Air: asked again a second later, in the appearance here, then its chart page", calls,
                  [("MacBook Air", "/dropdown?dark=0")] * 2 + [("MacBook Air", "/chart")]),
            check("its dropdown's pill updates its tab", viewer.pills["MacBook Air"], [("2.4", "#30d158")]),
            check("its chart's click opens the copy here", viewer.body, "| image=X href=file://%s webview=true\n" % air_chart.replace(" ", "%20")),
            check("the copy of its chart page", open(air_chart).read(), "<p>air chart</p>")]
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
closed_calls = len(calls)
del calls[:]
opened[0] = True
clock[0] += 1; viewer.step()
results += [check("dropdown open: asked again after 5 s, the same chart page not fetched again", asked_open, [("MacBook Air", "/dropdown?dark=0")]),
            check("dropdown closed: asked every 30 s", (asked_closed_early, closed_calls), ([], 1)),
            check("asked at once when the dropdown opens", calls, [("MacBook Air", "/dropdown?dark=0")])]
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
tabber.header = ("40 · 60W", p.GREEN, None)
tabber.viewer.pills = {"MacBook Air": [("2.3", "#30d158")]}
tab_pill = tabber.own_pill()
first_line = tabber.draw_tabs(tab_pill)
own_tabs = (tabber.tabs_key[0], tabber.tabs_key[1], first_line.split(" width=")[1].split(" ", 2)[2])
tabber.drawn = tabber.body_drawn = p.Drawn(None, tab_pill, "OWN\n", first_line)
unchanged = tabber.draw_tabs(tab_pill) is first_line
tabber.viewer.shown = one["peers"][0]
tabber.viewer.failing = {"MacBook Air": time.mktime((2026, 12, 9, 22, 5, 0, 0, 0, -1))}
silent_strip = tabber.draw_tabs(tab_pill)
silent_tabs = (tabber.tabs_key[0][0], tabber.tabs_key[1], silent_strip.split("param1=")[1].split()[0])
results += [check("tabs: the Air, then this Mac, chosen; each with its pill; a click shows the next, the Air",
                  own_tabs, ((("MacBook Air", (("2.3", "#30d158"),)), ("MacBook Pro", (("40 · 60W", p.GREEN),))), 1,
                             "bash=/usr/bin/touch param1=%s terminal=false" % peers.select_file("0"))),
            check("tabs: drawn again only when what they show changes", unchanged, True),
            check("tabs: the Air not answering keeps its last load, in grey; chosen; a click comes back here",
                  silent_tabs, (("MacBook Air", (("2.3", tabs.SILENT_FILL),)), 0, peers.select_file("this")))]
tabber.body = "OWN\n"
tabber.viewer.body = "AIR\n"
silent_view = tabber.dropdown().split("\n")
tabber.viewer.failing = {}
air_view = tabber.dropdown().split("\n")
tabber.viewer.body = None
waiting_view = tabber.dropdown().split("\n")[1].split(" | ")[0]
tabber.viewer.shown = None
own_view = tabber.dropdown().split("\n")
results += [check("the dropdown: the tabs, then this Mac's", (own_view[0] == first_line, own_view[1:]), (True, ["OWN", ""])),
            check("then the Air's while it is shown", air_view[1:], ["AIR", ""]),
            check("the Air not answering: since when, above its last dropdown", (silent_view[1].split(" | ")[0], silent_view[2]),
                  ("MacBook Air has not answered since 22:05 · its last readings below", "AIR")),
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
    '| image=BBB width=500 height=89 bash=/usr/bin/open param1=-b param2=com.apple.ActivityMonitor terminal=false tooltip="Top"',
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
            check("web: another Mac's dropdown runs nothing here; its chart still opens", (theirs[1]["act"], theirs[3]["kids"][1]["act"], theirs[2]["chart"]), (None, None, True)),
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
              "bodies": {"this": own_body, "0": "| image=EEE width=500 height=70\n"}, "silent": {"this": None, "0": None}}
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
            check("web: a tab click shows that Mac (its selection file); an unknown Mac is refused", selected, (204, True, 404)),
            check("web: a click runs this Mac's action; the chart's is the page's own", acted, (204, ["com.apple.ActivityMonitor"], 404)),
            check("web: the page's calls need the key in their header, not in the address (a sandboxed chart knows that one)",
                  [open_page(path, method=method, in_address=True)[0] for path, method in (("/state", "GET"), ("/select?mac=0", "POST"), ("/act?id=" + monitor_id, "POST"))], [403] * 3),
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
cacher = peers.Viewer(air_only, lambda: False, lambda: True, 5, clock=lambda: cache_clock[0], fetch=cache_fetch, wants_all=lambda: cache_open[0])
for name in os.listdir(peers.SELECT_DIR): os.remove(os.path.join(peers.SELECT_DIR, name))
cacher.step()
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
state_mac.header = ("40 · 60W", p.GREEN, None)
state_mac.drawn = p.Drawn(None, state_mac.own_pill(), "OWN\n", None)
state_mac.viewer.pills = {"MacBook Air": [("2.3", "#30d158")]}
state_mac.viewer.bodies = {"MacBook Air": "AIR\n"}
state_mac.viewer.failing = {"MacBook Air": time.mktime((2026, 12, 10, 9, 5, 0, 0, 0, -1))}
seen_state = state_mac.web_state()
results += [check("web state: the tabs in their order, a silent Mac in grey with since when, each Mac's dropdown",
                  ([(t["key"], t["name"], t["pill"], t["silent"]) for t in seen_state["tabs"]], seen_state["bodies"], seen_state["silent"]),
                  ([("0", "MacBook Air", [("2.3", tabs.SILENT_FILL)], True), ("this", "MacBook Pro", [("40 · 60W", p.GREEN)], False)],
                   {"0": "AIR\n", "this": "OWN\n"}, {"0": "09:05", "this": None})),
            check("web state: a Mac's chart page by its tab key", (state_mac.web_chart_path("this"), state_mac.web_chart_path("0"), state_mac.web_chart_path("5"), state_mac.web_chart_path("../x")),
                  (p.CHART_PAGE, peers.chart_file("MacBook Air"), None, None)),
            check("web state without other Macs: this Mac alone, no tabs", (lambda st: (st["tabs"], list(st["bodies"])))(linked.web_state()), ([], ["this"]))]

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
