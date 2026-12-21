"""One column per CPU core, drawn into a View of a card (lib/cards.py), with each core type's name under its
columns, from the glyph atlas in lib/pill.py."""

import chart

SCALE = chart.SCALE
COLUMN_H = 30                        # pt: a full column is a core busy all the time
COLUMN_W = 10                        # pt
GAP, CLUSTER_GAP, GROUP_GAP = 2, 6, 18   # pt: between columns, between clusters, between groups
LABEL_GAP = 4                        # pt between the columns and the labels under them

LEVEL_COLORS = [(100, 210, 255), (10, 132, 255), (94, 92, 230)]   # core types, fastest first
TRACK = {True: (58, 58, 60), False: (209, 209, 214)}              # a column's empty part, dark / light menu
INK = {True: (242, 242, 247), False: (29, 29, 31)}                # text, dark / light menu


def columns_size(groups, font):
    """(width, height) in pt of the columns for `groups`.

    Each group is {"label", "values" (busy percent per core), "color", "width" (pt), "cluster" (cores per
    cluster)}: its columns side by side, a wider gap between clusters, and the label under them.
    """
    width = sum(span for _, span in _spans(groups, font)) + GROUP_GAP * SCALE * (len(groups) - 1)
    return -(-width // SCALE), COLUMN_H + LABEL_GAP + font["height"] // SCALE


def draw_columns(view, groups, dark=True):
    """Draw the columns columns_size() measured, from the view's top left."""
    left, bottom = 0, COLUMN_H * SCALE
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
