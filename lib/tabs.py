"""The tabs at the top of the dropdown, one per Mac: its name and a copy of its menu bar pill.

A menu row is one image with one click, so the tabs are drawn side by side into one image, and a click
on it shows the next Mac (with two Macs, the other one). STYLES are the looks to choose from; each tab's
pill is the same pill the Mac shows in its own menu bar, drawn from the same glyph atlas (pill.py).
"""

import math

import cards
import chart
import pill

STYLES = ("segmented", "underline", "pills")
WIDTH = cards.WIDTH                    # pt: as wide as the cards
SCALE = chart.SCALE
NAME_GAP = 6 * SCALE                   # px between a tab's name and its pill
SILENT_FILL = "#8e8e93"                # a Mac that does not answer: its pill in grey
COLOURS = {
    True: {"track": (58, 58, 60), "raised": (99, 99, 102), "text": (242, 242, 247), "muted": (152, 152, 157), "accent": (10, 132, 255)},
    False: {"track": (229, 229, 234), "raised": (255, 255, 255), "text": (29, 29, 31), "muted": (110, 110, 115), "accent": (0, 122, 255)},
}
HEIGHTS = {"segmented": 28, "underline": 26, "pills": 24}   # pt


def draw(tabs, selected, dark, style):
    """(base64 PNG, width pt, height pt) of the tabs, or None without the glyph atlas.

    `tabs` = [(name, pill parts)] in order, parts as pill.render_segments takes them: [(text, "#rrggbb")].
    """
    atlas = pill.load_atlas()
    if atlas is None or not tabs:
        return None
    colours, height = COLOURS[dark], HEIGHTS[style] * SCALE
    canvas = chart.Canvas(WIDTH * SCALE, height, atlas["text"])
    slot = canvas.width / len(tabs)
    name_font = atlas["note"] if style == "pills" else atlas["text"]
    if style == "segmented":
        _round_rect(canvas, 0, 2 * SCALE, canvas.width, height - 2 * SCALE, 8 * SCALE, colours["track"])
    for index, (name, parts) in enumerate(tabs):
        left, right = round(index * slot), round((index + 1) * slot)
        chosen = index == selected
        label = _fit_name(canvas, name, parts, name_font, atlas, right - left - 16 * SCALE)
        width = _content_width(canvas, label, parts, name_font, atlas)
        x = left + (right - left - width) // 2
        name_colour = colours["text"] if chosen else colours["muted"]
        under = None
        if style == "segmented" and chosen:
            under = colours["raised"]
            _round_rect(canvas, left + 2 * SCALE, 4 * SCALE, right - 2 * SCALE, height - 4 * SCALE, 6 * SCALE, under, colours["track"])
        elif style == "segmented":
            under = colours["track"]
        elif style == "pills" and chosen:
            pad = 5 * SCALE
            _ring(canvas, x - pad, 1 * SCALE, x + width + pad, height - 1 * SCALE, 6 * SCALE, colours["accent"], 2 * SCALE)
        name_y = (height - name_font["height"]) // 2
        if label:
            canvas.text(x, name_y, label, name_colour, name_font, under)
            x += canvas.text_width(label, name_font) + NAME_GAP
        _pill(canvas, x, (height - atlas["height"]) // 2, parts, atlas, under)
        if style == "underline" and chosen:
            canvas.fill(left + 12 * SCALE, height - 3 * SCALE, right - 12 * SCALE, height - 1 * SCALE, colours["accent"] + (255,))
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


def _ring(canvas, x0, y0, x1, y1, radius, rgb, stroke):
    """A rounded outline `stroke` px thick, on a transparent canvas."""
    for y in range(max(0, y0), min(canvas.height, y1)):
        for x in range(max(0, x0), min(canvas.width, x1)):
            cx = min(max(x + 0.5, x0 + radius), x1 - radius)
            cy = min(max(y + 0.5, y0 + radius), y1 - radius)
            distance = math.hypot(x + 0.5 - cx, y + 0.5 - cy)
            outer = min(1.0, max(0.0, radius + 0.5 - distance))
            inner = min(1.0, max(0.0, radius - stroke + 0.5 - distance))
            alpha = outer - inner
            if alpha > 0:
                offset = (y * canvas.width + x) * 4
                canvas.pixels[offset:offset + 4] = bytes(rgb + (round(255 * alpha),))
