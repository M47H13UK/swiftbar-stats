"""Horizontal bar drawings for the cards (lib/cards.py hands them a View): the charger card's split bar
and the rows of the freeze card. Every size here is in pt; the View is in pixels at cards.SCALE."""

import chart

SCALE = chart.SCALE
INK = (28, 28, 30)
WHITE = (255, 255, 255)
SEGMENT_GAP = 1          # pt between two segments of the split bar
LABEL_PAD = 3            # pt left of a segment's label
ROW_H = 18               # pt per freeze row
COLUMN_GAP = 10          # pt between a freeze row's name, bar and label
BAR_H = 8                # pt: the bar's thickness in a freeze row
TRACK = {True: (58, 58, 60), False: (229, 229, 234)}


def shares(weights):
    """Whole percentages of `weights` that add up to 100 (largest remainders first)."""
    total = sum(weights)
    if total <= 0:
        return [0] * len(weights)
    exact = [100 * weight / total for weight in weights]
    whole = [int(value) for value in exact]
    for i in sorted(range(len(exact)), key=lambda i: exact[i] - whole[i], reverse=True)[:100 - sum(whole)]:
        whole[i] += 1
    return whole


def ink(colour):
    """Readable text on `colour`: white on a dark fill (the Mac's blue), near-black on a light one."""
    return WHITE if (299 * colour[0] + 587 * colour[1] + 114 * colour[2]) / 1000 < 128 else INK


def split(view, segments):
    """One bar across the view, a segment per (label, weight, rgb) as wide as its share of the weights.
    A segment's label is written inside it when it fits."""
    total = sum(weight for _, weight, _ in segments) or 1
    x, gap = 0, SEGMENT_GAP * SCALE
    for i, (label, weight, colour) in enumerate(segments):
        last = i == len(segments) - 1
        width = view.width - x if last else max(2 * SCALE, round(view.width * weight / total))
        view.fill(x, 0, x + width - (0 if last else gap), view.height, colour + (255,))
        if view.text_width(label) + 2 * LABEL_PAD * SCALE <= width - gap:
            view.text(x + LABEL_PAD * SCALE, (view.height - view.line_height) // 2, label, ink(colour), under=colour)
        x += width


def rows_height(rows):
    return ROW_H * len(rows)


def rows(view, items, font, dark):
    """One row per (name, share 0 to 1, label, rgb): the name, a bar `share` of the track, the label."""
    if not items:
        return
    name_w = max(view.text_width(name, font) for name, _, _, _ in items) + COLUMN_GAP * SCALE
    label_w = max(view.text_width(label, font) for _, _, label, _ in items)
    track_w = max(40 * SCALE, view.width - name_w - label_w - COLUMN_GAP * SCALE)
    row_h, text_y = ROW_H * SCALE, (ROW_H * SCALE - font["height"]) // 2
    top = (ROW_H - BAR_H) * SCALE // 2
    for i, (name, share, label, colour) in enumerate(items):
        y = i * row_h
        view.text(0, y + text_y, name, colour, font)
        view.fill(name_w, y + top, name_w + track_w, y + top + BAR_H * SCALE, TRACK[dark] + (255,))
        if share > 0:
            view.fill(name_w, y + top, name_w + max(2 * SCALE, round(track_w * min(1.0, share))), y + top + BAR_H * SCALE, colour + (255,))
        view.text(name_w + track_w + COLUMN_GAP * SCALE, y + text_y, label, colour, font)
