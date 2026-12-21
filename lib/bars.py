"""The rows of the freeze card, drawn into a View of it (lib/cards.py): a name, a bar, a label. Every size
here is in pt; the View is in pixels at cards.SCALE."""

import chart

SCALE = chart.SCALE
ROW_H = 18               # pt per freeze row
COLUMN_GAP = 10          # pt between a freeze row's name, bar and label
BAR_H = 8                # pt: the bar's thickness in a freeze row
TRACK = {True: (58, 58, 60), False: (229, 229, 234)}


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
