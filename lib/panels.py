"""The dropdown's drawings: the CPU panel, the 10-minute use graph, what uses the CPU, the battery bar
and the 48-hour chart. Each has a size in pt and a function that draws it into a View of a card
(lib/cards.py), in the fonts of the glyph atlas (`fonts`, lib/pill.py). What they show and the colours that
say how it stands come from lib/dropdown.py."""

import math

import cards
import chart
import core_chart

SCALE = chart.SCALE
FULL_W = cards.WIDTH - 2 * cards.PAD_X   # pt: a card's inner width
MUTED = chart.LABEL
TEXT = core_chart.INK
TRACK = core_chart.TRACK
CPU_COLOR, GPU_COLOR = (10, 132, 255), (191, 90, 242)

FACTS_X, FACT_LABEL_W, FACT_H = 262, 82, 17   # pt: where the facts beside the core columns start, their label column, a line
FACTS = 3                            # lines of facts the panel has room for
USE_H, USE_LEGEND_H = 34, 14         # pt: the use graph and the legend under it
HOLE_S = 30                          # readings further apart than this are not joined by a line
ROW_H, ROW_BAR_W, ROW_BAR_H, ROW_GAP = 18, 96, 8, 10   # pt: a row of what uses the CPU, its bar, the room either side of the bar
NOTE_MIN_W = 50                      # pt: a row's note is left out where less room than this remains
OUTSIDE_COLOR = (142, 142, 147)      # the bar of what no thread uses
BATTERY_H = 8                        # pt
CAPTION_H, LOAD_H, POWER_H, LEVEL_H = 22, 44, 32, 20   # pt of the 48-hour chart's parts: a plot's title, then each plot
MARKS_H = 9                          # pt over the load plot for T3's freezes, only when there are any
ASLEEP_ALPHA = 16                    # of 255: the shade over a stretch with no reading
ASLEEP_LABEL_W = 44                  # pt: a stretch at least this wide says "asleep"


# ---------- the CPU panel ----------

def cpu_size():
    return FULL_W, FACTS * FACT_H


def column_groups(groups, busy, font):
    """The core columns as core_chart draws them, one group per core type, narrow enough to end before the facts."""
    out = [{"label": cards._known(group["name"], font), "values": [busy[cpu] for cpu in group["cpus"]],
            "color": core_chart.LEVEL_COLORS[min(level, len(core_chart.LEVEL_COLORS) - 1)], "width": core_chart.COLUMN_W, "cluster": group["cluster"]}
           for level, group in enumerate(groups)]
    while core_chart.columns_size(out, font)[0] > FACTS_X - core_chart.GROUP_GAP and out[0]["width"] > 1:
        out = [dict(group, width=group["width"] - 1) for group in out]
    return out


def draw_cpu(view, columns, facts, fonts, dark=True):
    """The core columns, and right of them the facts as (label, value, colour or None)."""
    core_chart.draw_columns(view, columns, dark)
    for i, (label, value, colour) in enumerate(facts):
        y = i * FACT_H * SCALE
        view.text(FACTS_X * SCALE, y, label, MUTED, fonts["text"])
        view.text((FACTS_X + FACT_LABEL_W) * SCALE, y, value, colour or TEXT[dark], fonts["text"])


# ---------- the last 10 minutes ----------

def use_size():
    return FULL_W, USE_H + USE_LEGEND_H


def draw_use(view, points, window_s, legend, fonts, dark=True):
    """CPU and GPU use over the last 10 minutes, both on 0 to 100%: the CPU as a filled area, the GPU as a
    line. `points` are (x from 0 to 1, CPU %, GPU %), either None; `legend` is [(text, colour or None)]."""
    width, height = view.width, USE_H * SCALE
    for y in (0, height // 2):
        dashes(view, 0, width, y, 90)
    y_of = lambda percent: height - 1 - round(min(100, max(0, percent)) / 100 * (height - 3))  # noqa: E731
    for column, colour, filled in ((1, CPU_COLOR, True), (2, GPU_COLOR, False)):
        known = [(point[0], point[column]) for point in points if point[column] is not None]
        for (x0, v0), (x1, v1) in zip(known, known[1:]):
            if (x1 - x0) * window_s > HOLE_S:
                continue
            left, right, last = round(x0 * (width - 2)), round(x1 * (width - 2)), y_of(v0)
            for x in range(left, right + 1):               # each pixel column joins the last height to this one
                y = round(y_of(v0) + (y_of(v1) - y_of(v0)) * (x - left) / max(1, right - left))
                if filled:
                    view.fill(x, y, x + 1, height, colour + (70,))
                view.fill(x, min(y, last), x + (1 if filled else 2), max(y, last) + 3, colour + (255,))
                last = y
    view.fill(0, height, width, height + 1, MUTED + (170,))
    x = 0
    for text, colour in legend:
        view.text(x, height + 2 * SCALE, text, colour or MUTED, fonts["small"])
        x += view.text_width(text, fonts["small"]) + 10 * SCALE


def dashes(view, x0, x1, y, alpha):
    for x in range(x0, x1, 12):
        view.fill(x, y, min(x + 6, x1), y + 1, MUTED + (alpha,))


# ---------- what uses the CPU ----------

def using_size(rows):
    return FULL_W, ROW_H * len(rows)


def draw_using(view, rows, fonts, dark=True):
    """The rows (dropdown.Row): name and note, bar, figures."""
    text, note = fonts["text"], fonts["note"]
    value_x = view.width - max((view.text_width(row.figures, text) for row in rows), default=0)
    bar_x = value_x - (ROW_BAR_W + ROW_GAP) * SCALE
    room = bar_x - ROW_GAP * SCALE
    for i, row in enumerate(rows):
        y = i * ROW_H * SCALE
        text_y = y + (ROW_H * SCALE - text["height"]) // 2
        name = cards._fit(row.name, text, room)
        view.text(0, text_y, name, TEXT[dark], text)
        note_x = view.text_width(name, text) + 8 * SCALE
        if row.note and room - note_x >= NOTE_MIN_W * SCALE:
            view.text(note_x, y + (ROW_H * SCALE - note["height"]) // 2 + 1, cards._fit(row.note, note, room - note_x), MUTED, note)
        top, bar = y + (ROW_H - ROW_BAR_H) * SCALE // 2, ROW_BAR_W * SCALE
        view.fill(bar_x, top, bar_x + bar, top + ROW_BAR_H * SCALE, TRACK[dark] + (255,))
        view.fill(bar_x, top, bar_x + max(2, round(min(1, row.share) * bar)), top + ROW_BAR_H * SCALE, (OUTSIDE_COLOR if row.outside else CPU_COLOR) + (255,))
        view.text(value_x, text_y, row.figures, TEXT[dark], text)


# ---------- the battery ----------

def battery_size():
    return FULL_W, BATTERY_H


def draw_battery(view, percent, colour, dark=True):
    """The battery's level: a full bar is 100%."""
    view.fill(0, 0, view.width, view.height, TRACK[dark] + (255,))
    view.fill(0, 0, round(view.width * min(100, percent) / 100), view.height, colour + (255,))


# ---------- 48 hours ----------

def days_plots(timeline):
    """[(name, height in pt)] of the plots, top to bottom: watts and the battery only where they are recorded."""
    return ([("load", LOAD_H)] + ([("power", POWER_H)] if timeline["power_mean"] is not None else [])
            + ([("battery", LEVEL_H)] if any(level is not None for level in timeline["battery"]) else []))


def days_height(timeline):
    return sum(CAPTION_H + height for _, height in days_plots(timeline)) + (MARKS_H if timeline["freezes"] else 0) + chart.AXIS_H


def draw_days(view, timeline, captions, cores, load_colour, battery_colour, fonts, dark=True):
    """Load, the whole Mac's watts and the battery's level on one time axis, each under its caption. Load is
    drawn on a square-root scale that fits what was recorded, so that quiet hours show beside a peak, with a
    line where every core is taken. Stretches with no reading are shaded. The two
    colour functions give a load's and a level's RGB."""
    start, end, bucket_s = timeline["start"], timeline["end"], timeline["bucket_s"]
    left, right = chart.LEFT * SCALE, (chart.LEFT + chart.PLOT_W) * SCALE
    small, ink = fonts["small"], (255, 255, 255) if dark else (0, 0, 0)
    x_of = lambda t: left + round((min(end, max(start, t)) - start) / (end - start) * (right - left))  # noqa: E731
    spans = [(x_of(timeline["first_bucket"] + i * bucket_s), x_of(timeline["first_bucket"] + (i + 1) * bucket_s)) for i in range(len(timeline["peaks"]))]

    edges, y = {}, 0                                       # each plot's top and bottom
    for name, height in days_plots(timeline):
        view.text(0, y + SCALE, captions[name], TEXT[dark], fonts["note"])
        top = y + (CAPTION_H + (MARKS_H if name == "load" and timeline["freezes"] else 0)) * SCALE
        y = top + height * SCALE
        edges[name] = (top, y)

    for t0, t1 in timeline["asleep"]:
        for top, bottom in edges.values():
            view.fill(x_of(t0), top, x_of(t1), bottom, ink + (ASLEEP_ALPHA,))
        if x_of(t1) - x_of(t0) >= ASLEEP_LABEL_W * SCALE:
            top, bottom = edges["load"]
            view.text((x_of(t0) + x_of(t1) - view.text_width("asleep", small)) // 2, (top + bottom - small["height"]) // 2, "asleep", MUTED, small,
                      under=view.canvas.solid(ink + (ASLEEP_ALPHA,))[:3])
    for t in chart.midnights(start, end):
        for top, bottom in edges.values():
            view.fill(x_of(t), top, x_of(t) + 1, bottom, MUTED + (120,))

    def tick(y, text):
        dashes(view, left, right, y, 110)
        view.text(left - 3 * SCALE - view.text_width(text, small), y + 1 - small["height"] // 2, text, MUTED, small)

    def bars(values, plot, height_of, colour_of):
        top, bottom = edges[plot]
        for (x0, x1), value in zip(spans, values):
            if value is not None:
                view.fill(x0, bottom - max(SCALE, round(min(1.0, height_of(value)) * (bottom - top))), x1, bottom, colour_of(value))

    highest = chart.load_top(timeline["peaks"], cores)
    load_height = lambda load: math.sqrt(load / highest)  # noqa: E731
    bars(timeline["peaks"], "load", load_height, lambda load: load_colour(load) + (255,))
    top, bottom = edges["load"]
    tick(top, "%d" % highest)
    tick(bottom - round(load_height(cores) * (bottom - top)), "%d" % cores)
    for t, _ in timeline["freezes"]:                       # a triangle over the plot
        for row in range(12):
            half = (12 - row) * 7 // 12
            view.fill(x_of(t) - half, top - 15 + row, x_of(t) + half + 1, top - 14 + row, ink + (255,))

    if "power" in edges:
        ceiling, colour = chart.power_top(timeline["power_peaks"]), chart.POWER[dark]
        bars(timeline["power_peaks"], "power", lambda watts: watts / ceiling, lambda _: colour + (chart.POWER_PEAK_ALPHA,))
        bars(timeline["power"], "power", lambda watts: watts / ceiling, lambda _: colour + (255,))
        tick(edges["power"][0], "%d W" % ceiling)
    if "battery" in edges:
        bars(timeline["battery"], "battery", lambda level: level / 100, lambda level: battery_colour(level) + (255,))
        tick(edges["battery"][0], "100%")

    for _, bottom in edges.values():
        view.fill(left, bottom, right, bottom + 1, MUTED + (170,))
    chart.time_axis(view, start, end, x_of, left, right, y)
