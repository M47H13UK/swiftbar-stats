"""What the dropdown's drawings share, and the larger chart page.

Canvas and View: the pixels the cards are drawn on. load_top(), power_top(), midnights() and time_axis(): the
scales and the time axis of the 48-hour chart, which lib/panels.py draws. page(): load, power and T3's
freezes over 7 days as an HTML page with a pointer readout, for SwiftBar's web view.
"""

import base64
import json
import sys
import time

import pill

SCALE = 2                            # pixels per point
LEFT, RIGHT = 27, 9                  # pt: room for the scale labels, and for half the "now" label
PLOT_W = 432                         # pt: 9 pt per hour over 48 hours
AXIS_H = 15                          # pt under the last plot for the time labels
WIDTH = LEFT + PLOT_W + RIGHT        # pt
NOTICE_S = 5                         # T3 shows a notice for a freeze this long

POWER = {True: (99, 230, 226), False: (0, 150, 140)}               # mint on the dark menu and the light one
POWER_PEAK_ALPHA = 90                # the faint top of a power bar, up to the bucket's highest reading
POWER_STEPS = (10, 20, 30, 40, 60, 80, 100, 120, 150, 200, 250, 300, 400)   # W at the plot's top edge
LOAD_STEPS = (10, 20, 30, 40, 60, 80, 100, 120, 150, 200, 300, 400, 600, 800, 1000, 1500, 2000)   # load at the plot's top edge
LOAD_ROOM = 1.2                      # the load plot reaches at least this many times the core count
LABEL = (142, 142, 147)              # readable on both the light and the dark menu
LABEL_GAP = 8                        # px kept clear between two axis labels


def load_top(peaks, cores):
    """The load at the plot's top edge: room for every core, and for the highest load recorded."""
    highest = max([load for load in peaks if load is not None] + [cores * LOAD_ROOM])
    return next((step for step in LOAD_STEPS if step >= highest), LOAD_STEPS[-1])


def power_top(peaks):
    """Watts at the plot's top edge: the first of POWER_STEPS at or above the highest reading."""
    highest = max((watts for watts in peaks if watts is not None), default=0)
    return next((step for step in POWER_STEPS if step >= highest), POWER_STEPS[-1])


def time_axis(canvas, start, end, x_of, left, right, bottom):
    """"now" first, then days, then hours; a label that would touch an earlier one is left out."""
    days = list(midnights(start, end))
    axis_y = bottom + 3 * SCALE
    taken = []

    def label_at(x_centre, text, tick=True):
        width = canvas.text_width(text)
        x = min(x_centre - width // 2, canvas.width - width)
        if x < left - 8 * SCALE or any(x < x1 + LABEL_GAP and x + width > x0 - LABEL_GAP for x0, x1 in taken):
            return
        taken.append((x, x + width))
        if tick:
            canvas.fill(x_centre, bottom, x_centre + SCALE, bottom + 3 * SCALE, LABEL + (170,))
        canvas.text(x, axis_y, text, LABEL)

    label_at(right, "now", tick=False)
    for t in days:
        label_at(x_of(t), time.strftime("%a %d", time.localtime(t)).replace(" 0", " "))
    for hours in (12, 6, 18):
        for t in days + [days[0] - 86400 if days else end]:
            if start < t + hours * 3600 < end:
                label_at(x_of(t + hours * 3600), "%02d" % hours)


def midnights(start, end):
    """Local midnights strictly inside the window."""
    day = time.localtime(start)
    offset = 1
    while True:
        t = time.mktime((day.tm_year, day.tm_mon, day.tm_mday + offset, 0, 0, 0, 0, 0, -1))
        if t >= end:
            return
        if t > start:
            yield t
        offset += 1


class Canvas:
    """RGBA pixels, top row first, of one of two kinds. Transparent (`background` None: the tabs,
    lib/tabs.py): everything is drawn opaque-over-transparent, so nothing blends. Or filled with one
    `background` colour (a card): see-through colours are mixed with it as they are drawn, and text
    comes from glyph runs already mixed with the colour under them, so it draws by copying slices."""

    def __init__(self, width, height, font, background=None):
        self.width, self.height = width, height
        self.font, self.background = font, background
        self.pixels = bytearray(width * height * 4)
        if background is not None:
            self.pixels[:] = bytes(background + (255,)) * (width * height)

    @property
    def line_height(self):
        return self.font["height"]

    def solid(self, rgba):
        """`rgba` as a filled canvas draws it: mixed with the background where it is see-through."""
        if self.background is None or rgba[3] == 255:
            return rgba
        alpha = rgba[3]
        return tuple(round((c * alpha + u * (255 - alpha)) / 255) for c, u in zip(rgba, self.background)) + (255,)

    def fill(self, x0, y0, x1, y1, rgba):
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(self.width, x1), min(self.height, y1)
        if x0 >= x1 or y0 >= y1:
            return
        row = bytes(self.solid(rgba)) * (x1 - x0)
        for y in range(y0, y1):
            offset = (y * self.width + x0) * 4
            self.pixels[offset:offset + len(row)] = row

    def text_width(self, text, font=None):
        glyphs = (font or self.font)["glyphs"]
        return round(sum(glyphs[character]["advance"] for character in text))

    def text(self, x, y, text, rgb, font=None, under=None):
        """Draw `text` with the top-left of its line box at (x, y), over the colour `under` (the
        background by default). With neither, over transparent pixels."""
        font, under = font or self.font, under or self.background
        position = x
        for character in text:
            glyph = font["glyphs"][character]
            origin = round(position) - glyph["left"]
            if under is None:
                self._text_over_transparent(glyph, origin, y, font["height"], rgb)
            else:
                for row, start, run in _glyph_runs(glyph, font["height"], rgb, under):
                    px, py = origin + start, y + row
                    if 0 <= py < self.height and 0 <= px and px + len(run) // 4 <= self.width:
                        offset = (py * self.width + px) * 4
                        self.pixels[offset:offset + len(run)] = run
            position += glyph["advance"]

    def _text_over_transparent(self, glyph, origin, y, line_height, rgb):
        mask, glyph_width = glyph["mask"], glyph["width"]
        for row in range(line_height):
            if not 0 <= y + row < self.height:
                continue
            for column in range(glyph_width):
                alpha = (mask[row * glyph_width + column] >> 4) * 17   # 16 levels: keeps the image to a small palette
                px = origin + column
                if alpha and 0 <= px < self.width:
                    offset = ((y + row) * self.width + px) * 4
                    if alpha > self.pixels[offset + 3]:
                        self.pixels[offset:offset + 4] = bytes(rgb + (alpha,))

    def png_base64(self):
        """The image as a palette PNG when it has 256 colours or fewer (it normally has about 40), which
        is a third of the size of RGBA. The menu carries this image in every update it sends to SwiftBar."""
        pixels = memoryview(self.pixels).cast("I")
        colours = sorted(set(pixels))
        if len(colours) <= 256:
            index = {colour: i for i, colour in enumerate(colours)}
            indexed = bytes(map(index.__getitem__, pixels))
            raw = b"".join(b"\x00" + indexed[y * self.width:(y + 1) * self.width] for y in range(self.height))
            palette = [tuple(colour.to_bytes(4, sys.byteorder)) for colour in colours]
            return base64.b64encode(pill.png(self.width, self.height, raw, palette)).decode()
        stride = self.width * 4
        raw = b"".join(b"\x00" + self.pixels[y * stride:(y + 1) * stride] for y in range(self.height))
        return base64.b64encode(pill.png(self.width, self.height, raw)).decode()


_RUNS = {}


def _glyph_runs(glyph, line_height, rgb, under):
    """[(row, first column, RGBA bytes)] for each run of covered pixels in `glyph`, mixed from `rgb` over
    `under`. Computed once per glyph and colours: a card redraws the same characters every few seconds."""
    key = (id(glyph), rgb, under)
    runs = _RUNS.get(key)
    if runs is None:
        mask, glyph_width = glyph["mask"], glyph["width"]
        runs = []
        for row in range(line_height):
            column = 0
            while column < glyph_width:
                if not mask[row * glyph_width + column] >> 4:
                    column += 1
                    continue
                start, run = column, bytearray()
                while column < glyph_width and mask[row * glyph_width + column] >> 4:
                    alpha = (mask[row * glyph_width + column] >> 4) * 17
                    run += bytes(round((c * alpha + u * (255 - alpha)) / 255) for c, u in zip(rgb, under)) + b"\xff"
                    column += 1
                runs.append((row, start, bytes(run)))
        _RUNS[key] = runs
    return runs


class View:
    """Part of a canvas, `width` by `height` px from (x, y): a drawing written for a whole image (the
    chart, the core columns) draws into a card through it."""

    def __init__(self, canvas, x, y, width, height, font=None):
        self.canvas, self.x, self.y, self.width, self.height = canvas, x, y, width, height
        self.font = font or canvas.font

    @property
    def line_height(self):
        return self.font["height"]

    def fill(self, x0, y0, x1, y1, rgba):
        self.canvas.fill(x0 + self.x, y0 + self.y, x1 + self.x, y1 + self.y, rgba)

    def text_width(self, text, font=None):
        return self.canvas.text_width(text, font or self.font)

    def text(self, x, y, text, rgb, font=None, under=None):
        self.canvas.text(x + self.x, y + self.y, text, rgb, font or self.font, under)


def page(timeline, cores, load_limits, delay_limits):
    """A self-contained HTML page of `timeline` (the summary's 7-day "page") with a pointer readout: time, load,
    delay, freezes, watts, battery. A sideways swipe or a drag scrolls back, a pinch zooms. `load_limits` and
    `delay_limits` are the highest load still green and still orange, and the seconds of delay marked orange
    and red."""
    data = {"firstMinute": timeline["first_minute"], "minutes": timeline["minutes"],
            "delays": timeline["minute_delays"], "end": timeline["end"],
            "power": timeline["minute_power"], "powerCounts": timeline["minute_power_counts"],
            "powerPeaks": timeline["minute_power_peaks"], "powerSteps": POWER_STEPS,
            "battery": timeline["minute_battery"], "asleep": timeline["asleep"], "freezes": timeline["freezes"],
            "cores": cores, "loadSteps": LOAD_STEPS, "loadRoom": LOAD_ROOM, "green": load_limits[0], "orange": load_limits[1],
            "delayOrange": delay_limits[0], "delayRed": delay_limits[1], "notice": NOTICE_S}
    return _PAGE.replace("__DATA__", json.dumps(data, separators=(",", ":")))


_PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="color-scheme" content="light dark">
<title>Load, power and T3 freezes</title>
<style>
  :root { --bg: #ffffff; --fg: #1d1d1f; --muted: #6e6e73; --grid: rgba(128,128,128,.35); --ink: #000; --tip: #f2f2f7; --btn: #e5e5ea; --power: #00968c; }
  @media (prefers-color-scheme: dark) { :root { --bg: #1e1e20; --fg: #f2f2f7; --muted: #98989d; --ink: #fff; --tip: #3a3a3c; --btn: #3a3a3c; --power: #63e6e2; } }
  html, body { margin: 0; background: var(--bg); color: var(--fg); font: 12px -apple-system, "SF Pro Text", sans-serif; overflow: hidden; -webkit-user-select: none; }
  header { display: flex; align-items: center; gap: 6px; padding: 8px 12px 2px; }
  header .t { font-weight: 600; font-size: 13px; margin-right: auto; }
  button { font: inherit; color: var(--fg); background: transparent; border: 0; border-radius: 6px; padding: 3px 8px; cursor: default; }
  button.on, button:active { background: var(--btn); }
  button:disabled { opacity: .3; }
  #wrap { position: relative; margin: 0 6px; }
  canvas { display: block; width: 100%; cursor: grab; }
  #now { visibility: hidden; }
  #tip { position: absolute; top: 4px; pointer-events: none; background: var(--tip); border-radius: 7px; padding: 6px 9px; line-height: 1.45; white-space: nowrap; box-shadow: 0 2px 10px rgba(0,0,0,.3); display: none; }
  #tip b { font-size: 13px; }
  #tip .m { color: var(--muted); }
  footer { color: var(--muted); padding: 2px 12px 8px; font-size: 11px; display: flex; justify-content: space-between; }
</style></head>
<body>
<header><span class="t">Load, power and T3 freezes</span>
  <button id="now" title="Back to the latest readings">Now</button><span id="ranges"></span></header>
<div id="wrap"><canvas id="c"></canvas><div id="tip"></div></div>
<footer><span id="hint"></span><span id="asof"></span></footer>
<script>
const D = __DATA__;
const RANGES = [["7 d", 10080], ["48 h", 2880], ["24 h", 1440], ["6 h", 360], ["1 h", 60]];
const HINT = "Swipe sideways or drag to go back · pinch to zoom · point at a bar for its values";
const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const GREEN = "#30d158", ORANGE = "#ff9f0a", RED = "#ff453a";
const L = 36, R = 12, MARK = 18, TOP = 25, BOTTOM = 22, H = 243;   // MARK: bottom of the freeze markers
const PTOP = H + 26, PBOTTOM = PTOP + 110, HT = PBOTTOM + BOTTOM;   // the power chart, under the load chart
const total = D.minutes.length;                       // minutes from firstMinute to now
const canvas = document.getElementById("c"), ctx = canvas.getContext("2d"), tip = document.getElementById("tip");
const params = new URLSearchParams(location.hash.slice(1));
let span = Math.min(+params.get("span") || 2880, total), winEnd = total, hover = null, pointerX = null, drag = null, moved = 0;
if (params.has("end")) winEnd = +params.get("end") - D.firstMinute / 60;   // the window's right edge, in minutes since 1970
const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const pad = n => String(n).padStart(2, "0");
const at = minute => new Date((D.firstMinute + minute * 60) * 1000);
const clock = d => pad(d.getHours()) + ":" + pad(d.getMinutes());
const day = d => DAYS[d.getDay()] + " " + d.getDate() + " " + MONTHS[d.getMonth()];
const colour = load => load <= D.green ? GREEN : load <= D.orange ? ORANGE : RED;

function geometry() {
  const width = canvas.clientWidth, plotW = width - L - R, winStart = winEnd - span;
  const per = Math.max(1, Math.ceil(span / plotW));       // minutes per bar, so a bar is at least 1 px
  const base = D.firstMinute / 60;                         // bars are aligned to the clock
  // the load scale fits the highest load in the window; its square root keeps quiet hours visible beside a peak
  const highest = Math.max(peak(D.minutes, winStart, winEnd) || 0, D.cores * D.loadRoom);
  const loadTop = D.loadSteps.find(step => step >= highest) || D.loadSteps[D.loadSteps.length - 1];
  return { width, plotW, winStart, per, base, loadTop,
           x: minute => L + (minute - winStart) / span * plotW,
           y: load => H - BOTTOM - Math.sqrt(Math.min(load, loadTop) / loadTop) * (H - BOTTOM - TOP) };
}

function powerMean(from, to) {                             // average watts over every reading in the minutes
  let sum = 0, count = 0;
  for (let i = Math.max(0, Math.floor(from)); i < Math.min(total, to); i++)
    if (D.power[i] !== null) { sum += D.power[i] * D.powerCounts[i]; count += D.powerCounts[i]; }
  return count ? Math.round(sum / count * 10) / 10 : null;
}

const watts = w => (w < 9.95 ? w.toFixed(1) : Math.round(w)) + " W";

function bucketAt(g, minute) {                             // [first minute, last minute + 1) of the bar under `minute`
  const first = Math.floor((g.base + minute) / g.per) * g.per - g.base;
  return [Math.max(first, g.winStart, 0), Math.min(first + g.per, winEnd)];
}

function pick(better) {                                    // the best of the known values in the minutes, or null
  return (values, from, to) => {
    let best = null;
    for (let i = Math.max(0, Math.floor(from)); i < Math.min(total, to); i++)
      if (values[i] !== null && (best === null || better(values[i], best))) best = values[i];
    return best;
  };
}
const peak = pick((a, b) => a > b), lowest = pick((a, b) => a < b);

function draw() {
  const dpr = window.devicePixelRatio || 1, g = geometry();
  canvas.style.height = HT + "px"; canvas.width = g.width * dpr; canvas.height = HT * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, g.width, HT);
  const muted = css("--muted"), grid = css("--grid"), ink = css("--ink"), power = css("--power");
  ctx.font = "10px -apple-system, sans-serif"; ctx.textBaseline = "middle";

  // the stretches with no reading: the Mac slept or was off
  ctx.fillStyle = ink; ctx.globalAlpha = .06;
  for (const [from, to] of D.asleep) {
    const x0 = Math.max(L, g.x((from - D.firstMinute) / 60)), x1 = Math.min(L + g.plotW, g.x((to - D.firstMinute) / 60));
    if (x1 > x0) { ctx.fillRect(x0, TOP, x1 - x0, H - BOTTOM - TOP); ctx.fillRect(x0, PTOP, x1 - x0, PBOTTOM - PTOP); }
  }
  ctx.globalAlpha = 1;

  ctx.strokeStyle = grid; ctx.fillStyle = muted; ctx.lineWidth = 1; ctx.setLineDash([3, 3]); ctx.textAlign = "right";
  for (const load of [D.cores, g.loadTop]) {
    const y = Math.round(g.y(load)) + .5;
    ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(L + g.plotW, y); ctx.stroke();
    ctx.fillText(load, L - 5, y);
  }
  ctx.setLineDash([]);

  // time axis under each chart: a step that fits the span, day names at midnight
  const zone = at(winEnd).getTimezoneOffset();             // steps count from local midnight, not UTC's
  const step = span > 4320 ? 1440 : span > 1440 ? 360 : span > 360 ? 180 : span > 60 ? 60 : 10;
  ctx.textAlign = "center";
  for (const [top, base] of [[2, H - BOTTOM], [PTOP - 4, PBOTTOM]])
    for (let m = Math.ceil((g.base + g.winStart - zone) / step) * step + zone - g.base; m <= winEnd; m += step) {
      const d = at(m), x = Math.round(g.x(m)) + .5, midnight = d.getHours() === 0 && d.getMinutes() === 0;
      ctx.strokeStyle = grid; ctx.beginPath(); ctx.moveTo(x, midnight ? top : base); ctx.lineTo(x, base + 4); ctx.stroke();
      if (x > L + 14 && x < L + g.plotW - 14) ctx.fillText(midnight ? DAYS[d.getDay()] + " " + d.getDate() : clock(d), x, base + 13);
    }

  // the power chart: its scale fits the highest reading in the window
  const highest = peak(D.powerPeaks, g.winStart, winEnd) || 0;
  const ptop = D.powerSteps.find(step => step >= highest) || D.powerSteps[D.powerSteps.length - 1];
  const py = w => PBOTTOM - Math.min(w, ptop) / ptop * (PBOTTOM - PTOP);
  ctx.textAlign = "left"; ctx.fillStyle = muted;
  ctx.fillText("Power use, watts · solid: average · faint: highest", L, PTOP - 12);
  ctx.strokeStyle = grid; ctx.setLineDash([3, 3]); ctx.textAlign = "right";
  for (const w of [ptop / 2, ptop]) {
    const y = Math.round(py(w)) + .5;
    ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(L + g.plotW, y); ctx.stroke();
    ctx.fillText(w, L - 5, y);
  }
  ctx.setLineDash([]);

  for (let m = g.winStart; m < winEnd;) {
    const [from, to] = bucketAt(g, m), value = peak(D.minutes, from, to), delay = peak(D.delays, from, to);
    // bar edges on whole device pixels, or thin bars blur into each other
    const x0 = Math.round(g.x(from) * dpr) / dpr, x1 = Math.max(x0 + 1 / dpr, Math.round(g.x(to) * dpr) / dpr);
    if (value !== null) {
      const y = Math.min(Math.round(g.y(value)), H - BOTTOM - 1);
      ctx.fillStyle = colour(value); ctx.fillRect(x0, y, x1 - x0 - (x1 - x0 > 4 ? 1 : 0), H - BOTTOM - y);
    }
    if (delay !== null && delay >= D.delayOrange) {
      ctx.fillStyle = delay < D.delayRed ? ORANGE : RED; ctx.fillRect(x0, MARK + 1, x1 - x0, 3);
    }
    const average = powerMean(from, to), top = peak(D.powerPeaks, from, to);
    if (average !== null) {
      const w = x1 - x0 - (x1 - x0 > 4 ? 1 : 0), y = Math.min(Math.round(py(average)), PBOTTOM - 1);
      ctx.fillStyle = power;
      if (top !== null && py(top) < y) { ctx.globalAlpha = .35; ctx.fillRect(x0, Math.round(py(top)), w, y - Math.round(py(top))); ctx.globalAlpha = 1; }
      ctx.fillRect(x0, y, w, PBOTTOM - y);
    }
    m = to;
  }
  ctx.fillStyle = muted; ctx.fillRect(L, H - BOTTOM, g.plotW, 1); ctx.fillRect(L, PBOTTOM, g.plotW, 1);

  for (const [t, seconds] of [...D.freezes].sort((a, b) => a[1] - b[1])) {
    const m = (t - D.firstMinute) / 60;
    if (m < g.winStart || m > winEnd) continue;
    const x = g.x(m); ctx.fillStyle = ink;
    if (seconds >= D.notice) { ctx.beginPath(); ctx.moveTo(x - 4, MARK - 9); ctx.lineTo(x + 4, MARK - 9); ctx.lineTo(x, MARK - 2); ctx.fill(); }
    else { ctx.globalAlpha = .6; ctx.fillRect(x - .5, MARK - 6, 1, 4); ctx.globalAlpha = 1; }
  }

  if (hover !== null && hover >= g.winStart && hover < winEnd) {
    const [from, to] = bucketAt(g, hover), value = peak(D.minutes, from, to), delay = peak(D.delays, from, to), x = (g.x(from) + g.x(to)) / 2;
    ctx.strokeStyle = ink; ctx.globalAlpha = .7; ctx.beginPath(); ctx.moveTo(Math.round(x) + .5, MARK - 10); ctx.lineTo(Math.round(x) + .5, PBOTTOM); ctx.stroke(); ctx.globalAlpha = 1;
    const d = at(from), single = to - from <= 1;
    const frozen = D.freezes.filter(([t]) => { const m = (t - D.firstMinute) / 60; return m >= from && m < to; });
    let html = "<b>" + day(d) + ", " + clock(d) + (single ? "" : " to " + clock(at(to))) + "</b><br>";
    const asleep = D.asleep.some(([a, b]) => a <= D.firstMinute + from * 60 && b >= D.firstMinute + to * 60);
    html += value === null ? (asleep ? "Asleep or off" : "No reading") : "Load " + value + (single ? "" : ' <span class="m">highest in these ' + (to - from) + " min</span>");
    if (delay !== null && delay >= D.delayOrange) html += "<br>Delay " + (single ? "" : "up to ") + delay + " s";
    const average = powerMean(from, to), top = peak(D.powerPeaks, from, to);
    if (average !== null) html += "<br>Power " + watts(average) + ' <span class="m">average, highest ' + watts(top) + "</span>";
    const level = lowest(D.battery, from, to);
    if (level !== null) html += "<br>Battery " + level + "%";
    if (frozen.length) html += "<br>T3 froze " + frozen.slice(0, 3).map(([t, s]) => Math.round(s) + " s at " + clock(new Date(t * 1000))).join(", ") + (frozen.length > 3 ? " and " + (frozen.length - 3) + " more" : "");
    tip.innerHTML = html; tip.style.display = "block";
    const tw = tip.offsetWidth; tip.style.left = Math.max(2, Math.min(g.width - tw - 2, x + 12 + tw > g.width ? x - tw - 12 : x + 12)) + "px";
  } else tip.style.display = "none";

  const live = winEnd >= total - .5;
  document.getElementById("now").style.visibility = live ? "hidden" : "visible";
  document.getElementById("hint").textContent = live && span === 2880 ? HINT
    : day(at(g.winStart)) + ", " + clock(at(g.winStart)) + " to " + day(at(winEnd)) + ", " + clock(at(winEnd));
}

function clamp() { span = Math.max(30, Math.min(total, span)); winEnd = Math.max(span, Math.min(total, winEnd)); }
function hoverAt(x) { const g = geometry(); hover = x === null ? null : g.winStart + (x - L) / g.plotW * span; }
function setSpan(minutes) { span = minutes; clamp(); buttons(); hoverAt(pointerX); draw(); }
function buttons() {
  const box = document.getElementById("ranges"); box.innerHTML = "";
  for (const [label, minutes] of RANGES) {
    const b = document.createElement("button"); b.textContent = label; b.className = minutes === span ? "on" : "";
    b.onclick = () => setSpan(minutes); box.appendChild(b);   // keeps the window's right edge
  }
}
document.getElementById("now").onclick = () => { winEnd = total; draw(); };
// A sideways swipe moves the window (fingers to the right: earlier), a pinch zooms around the pointer.
// A plain mouse wheel scrolls too.
canvas.addEventListener("wheel", e => {
  e.preventDefault(); moved = Date.now();
  const g = geometry();
  if (e.ctrlKey) {
    const anchor = g.winStart + (e.offsetX - L) / g.plotW * span, share = (anchor - g.winStart) / span;
    span *= Math.exp(e.deltaY * .01); clamp(); winEnd = anchor + (1 - share) * span; clamp(); buttons();
  } else {
    winEnd += (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) / g.plotW * span; clamp();
  }
  hoverAt(e.offsetX); draw();
}, { passive: false });
canvas.addEventListener("mousedown", e => { drag = { x: e.offsetX, end: winEnd }; });
window.addEventListener("mouseup", () => { drag = null; });
canvas.addEventListener("mousemove", e => {
  pointerX = e.offsetX;
  if (drag) { const g = geometry(); winEnd = drag.end - (e.offsetX - drag.x) / g.plotW * span; clamp(); moved = Date.now(); }
  hoverAt(e.offsetX); draw();
});
canvas.addEventListener("mouseleave", () => { pointerX = null; hover = null; draw(); });
window.addEventListener("resize", draw);
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", draw);
document.getElementById("asof").textContent = "Readings up to " + clock(new Date(D.end * 1000));
// A newer page is written every few minutes; pick it up when the pointer is elsewhere, keeping the window.
setInterval(() => {
  if (hover !== null || drag || Date.now() - moved < 10000) return;
  location.hash = "span=" + Math.round(span) + (winEnd < total - .5 ? "&end=" + Math.round(D.firstMinute / 60 + winEnd) : "");
  location.reload();
}, 60000);
setSpan(span);
if (params.has("hover")) { const g = geometry(); hover = g.winStart + (+params.get("hover")) * span; draw(); }
</script></body></html>
"""
