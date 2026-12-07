"""The pressure dropdown's core drawings: one column per core, and the last 10 minutes of CPU and GPU
watts. Each has a size and a draw function that draws into a View of a card (lib/cards.py). Labels
come from the glyph atlas in lib/pill.py."""

import chart

SCALE = chart.SCALE
COLUMN_H = 30                        # pt: a full column is a core busy all the time
CPU_COLUMN_W, GPU_COLUMN_W = 10, 5   # pt: the GPU group sits beside the CPU groups
GAP, CLUSTER_GAP, GROUP_GAP = 2, 6, 18   # pt: between columns, between clusters, between groups
LABEL_GAP = 4                        # pt between the columns or the lines and the labels under them
WATTS_W, WATTS_H = 240, 20           # pt: the watts plot

LEVEL_COLORS = [(100, 210, 255), (10, 132, 255), (94, 92, 230)]   # core types, fastest first
GPU_COLOR = (191, 90, 242)
TRACK = {True: (58, 58, 60), False: (209, 209, 214)}              # a column's empty part, dark / light menu
INK = {True: (242, 242, 247), False: (29, 29, 31)}                # the CPU line


def columns_size(groups, font, height=COLUMN_H):
    """(width, height) in pt of the columns for `groups`, `height` pt tall, or None when a label needs a
    glyph `font` lacks.

    Each group is {"label", "values" (busy percent per core), "color", "width" (pt), "cluster" (cores per
    cluster)}: its columns side by side, a wider gap between clusters, and the label under them. With
    every label empty there is no label row.
    """
    if any(character not in font["glyphs"] for group in groups for character in group["label"]):
        return None
    width = sum(span for _, span in _spans(groups, font)) + GROUP_GAP * SCALE * (len(groups) - 1)
    labelled = any(group["label"] for group in groups)
    total = (height + LABEL_GAP) * SCALE + font["height"] if labelled else height * SCALE
    return -(-width // SCALE), total // SCALE


def draw_columns(view, groups, dark=True, height=COLUMN_H):
    """Draw the columns columns_size() measured, from the view's top left."""
    left, bottom = 0, height * SCALE
    for group, (_, span) in zip(groups, _spans(groups, view.font)):
        x = left
        for i, value in enumerate(group["values"]):
            if i:
                x += (CLUSTER_GAP if i % group["cluster"] == 0 else GAP) * SCALE
            right = x + group["width"] * SCALE
            view.fill(x, 0, right, bottom, TRACK[dark] + (255,))
            filled = round(min(100, max(0, value)) / 100 * bottom)
            if value > 0:
                filled = max(1, filled)                # anything above zero shows a sliver
            view.fill(x, bottom - filled, right, bottom, group["color"] + (255,))
            x = right
        if group["label"]:
            view.text(left, bottom + LABEL_GAP * SCALE, group["label"], chart.LABEL)
        left += span + GROUP_GAP * SCALE


def _spans(groups, font):
    """(columns' width, group width) in px per group: a long label widens its group."""
    spans = []
    for group in groups:
        count = len(group["values"])
        gaps = [CLUSTER_GAP if i % group["cluster"] == 0 else GAP for i in range(1, count)]
        drawn = (count * group["width"] + sum(gaps)) * SCALE
        label = round(sum(font["glyphs"][character]["advance"] for character in group["label"]))
        spans.append((drawn, max(drawn, label)))
    return spans


def watts_size(font):
    """(width, height) in pt of the watts plot with its legend line."""
    return WATTS_W, WATTS_H + LABEL_GAP + font["height"] // SCALE


def draw_watts(view, points, top, dark=True):
    """Draw CPU and GPU watts over the graph window, from the view's top left.

    `points` are (x from 0 at the window's start to 1 at now, CPU watts, GPU watts), oldest first,
    either watts None where there is no reading; `top` is the watts at the plot's top edge.
    """
    width, plot_h = WATTS_W * SCALE, WATTS_H * SCALE
    view.fill(0, plot_h - 1, width, plot_h, chart.LABEL + (120,))   # the 0 W line

    def y_of(watts):
        return plot_h - 2 - round(min(watts, top) / top * (plot_h - 2))

    for column, color in ((2, GPU_COLOR), (1, INK[dark])):            # the CPU line drawn last, on top
        previous = None
        for point in points:
            watts = point[column]
            if watts is None:
                previous = None
                continue
            x, y = round(point[0] * (width - 2)), y_of(watts)
            if previous is None:
                view.fill(x, y, x + 2, y + 2, color + (255,))
            else:
                x0, y0 = previous
                last = y0
                for px in range(x0, x + 1):            # each pixel column joins the last height to this one
                    py = y0 + (y - y0) * (px - x0) // max(1, x - x0)
                    view.fill(px, min(py, last), px + 2, max(py, last) + 2, color + (255,))
                    last = py
            previous = (x, y)

    x, label_y = 0, plot_h + LABEL_GAP * SCALE
    for text, color in (("CPU", INK[dark]), ("   GPU", GPU_COLOR), ("   last 10 min · top %d W" % top, chart.LABEL)):
        view.text(x, label_y, text, color)
        x += view.text_width(text)


def watts_top(points):
    """The plot's top edge: the next multiple of 10 W above the highest reading."""
    peak = max((watts for point in points for watts in point[1:] if watts is not None), default=0)
    return (int(peak) // 10 + 1) * 10
