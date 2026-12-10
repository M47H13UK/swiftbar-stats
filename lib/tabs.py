"""The tabs at the top of the dropdown, one per Mac: its name and a copy of its menu bar pill.

A menu row is one image with one click, so the tabs are drawn side by side into one image, a segmented
control, and a click on it shows the next Mac (with two Macs, the other one). Each tab's pill is the same
pill the Mac shows in its own menu bar, drawn from the same glyph atlas (pill.py). The strip is as short
as a pill allows: the 14-inch Pro's dropdown has about 28 pt to spare (AGENTS.md).
"""

import math

import cards
import chart
import pill

WIDTH = cards.WIDTH                    # pt: as wide as the cards
SCALE = chart.SCALE
NAME_GAP = 6 * SCALE                   # px between a tab's name and its pill
SILENT_FILL = "#8e8e93"                # a Mac that does not answer: its pill in grey
COLOURS = {
    True: {"track": (58, 58, 60), "raised": (99, 99, 102), "text": (242, 242, 247), "muted": (152, 152, 157)},
    False: {"track": (229, 229, 234), "raised": (255, 255, 255), "text": (29, 29, 31), "muted": (110, 110, 115)},
}
HEIGHT = 22                            # pt: the track; the chosen tab is raised 2 pt inside it, the pill 1 pt inside that
INSET = 2                              # pt


def draw(tabs, selected, dark):
    """(base64 PNG, width pt, height pt) of the tabs, or None without the glyph atlas.

    `tabs` = [(name, pill parts)] in order, parts as pill.render_segments takes them: [(text, "#rrggbb")].
    """
    atlas = pill.load_atlas()
    if atlas is None or not tabs:
        return None
    colours, height, inset = COLOURS[dark], HEIGHT * SCALE, INSET * SCALE
    canvas = chart.Canvas(WIDTH * SCALE, height, atlas["text"])
    _round_rect(canvas, 0, 0, canvas.width, height, 7 * SCALE, colours["track"])
    slot, font = canvas.width / len(tabs), atlas["text"]
    for index, (name, parts) in enumerate(tabs):
        left, right = round(index * slot), round((index + 1) * slot)
        under = colours["track"]
        if index == selected:
            under = colours["raised"]
            _round_rect(canvas, left + inset, inset, right - inset, height - inset, 5 * SCALE, under, colours["track"])
        label = _fit_name(canvas, name, parts, font, atlas, right - left - 16 * SCALE)
        x = left + (right - left - _content_width(canvas, label, parts, font, atlas)) // 2
        if label:
            canvas.text(x, (height - font["height"]) // 2, label, colours["text" if index == selected else "muted"], font, under)
            x += canvas.text_width(label, font) + NAME_GAP
        _pill(canvas, x, (height - atlas["height"]) // 2, parts, atlas, under)
    return canvas.png_base64(), WIDTH, height // SCALE


def _fit_name(canvas, name, parts, font, atlas, room):
    """The name, its last word ("MacBook Air" -> "Air") when the whole one does not fit, or nothing."""
    for label in (name, name.split()[-1], ""):
        if _content_width(canvas, label, parts, font, atlas) <= room:
            return label
    return ""


def _content_width(canvas, label, parts, font, atlas):
    name = canvas.text_width(label, font) + NAME_GAP if label else 0
    return name + _pill_width(parts, atlas)


def _pill_width(parts, atlas):
    glyphs = atlas["glyphs"]
    return sum(math.ceil(pill.PAD_X * 2 + sum(glyphs[c]["advance"] for c in text)) for text, _ in parts) + pill.SEGMENT_GAP * (len(parts) - 1)


def _pill(canvas, x, y, parts, atlas, under=None):
    """One menu bar pill at (x, y): each segment its colour, dark text, round outer corners over `under`."""
    height, total = atlas["height"], _pill_width(parts, atlas)
    start = x
    for index, (text, fill_hex) in enumerate(parts):
        fill = tuple(int(fill_hex[i:i + 2], 16) for i in (1, 3, 5))
        width = math.ceil(pill.PAD_X * 2 + sum(atlas["glyphs"][c]["advance"] for c in text))
        canvas.fill(x, y, x + width, y + height, fill + (255,))
        canvas.text(x + pill.PAD_X, y, text, pill.INK, atlas, fill)
        x += width + pill.SEGMENT_GAP
    _round_corners(canvas, start, y, start + total, y + height, pill.RADIUS, under)


def _round_rect(canvas, x0, y0, x1, y1, radius, rgb, under=None):
    """A filled rectangle with anti-aliased round corners, over `under` (transparent when None)."""
    canvas.fill(x0, y0, x1, y1, rgb + (255,))
    _round_corners(canvas, x0, y0, x1, y1, radius, under)


def _round_corners(canvas, x0, y0, x1, y1, radius, under=None):
    """Cut the corners of the rectangle already drawn at (x0, y0)-(x1, y1) round: outside the curve the
    pixel shows `under`, or nothing."""
    for cx, cy, xs, ys in ((x0 + radius, y0 + radius, range(x0, x0 + radius), range(y0, y0 + radius)),
                           (x1 - radius, y0 + radius, range(x1 - radius, x1), range(y0, y0 + radius)),
                           (x0 + radius, y1 - radius, range(x0, x0 + radius), range(y1 - radius, y1)),
                           (x1 - radius, y1 - radius, range(x1 - radius, x1), range(y1 - radius, y1))):
        for y in ys:
            for x in xs:
                if not (0 <= x < canvas.width and 0 <= y < canvas.height):
                    continue
                cover = min(1.0, max(0.0, radius + 0.5 - math.hypot(x + 0.5 - cx, y + 0.5 - cy)))
                offset = (y * canvas.width + x) * 4
                inside = tuple(canvas.pixels[offset:offset + 3])
                if under is None:
                    canvas.pixels[offset + 3] = round(canvas.pixels[offset + 3] * cover)
                else:
                    mixed = tuple(round(c * cover + u * (1 - cover)) for c, u in zip(inside, under))
                    canvas.pixels[offset:offset + 4] = bytes(mixed + (255,))
