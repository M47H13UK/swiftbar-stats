"""The pressure dropdown drawn as cards: each section's SwiftBar lines become one bordered card image.

The monitor writes each section as plain SwiftBar lines (pressure_monitor.body_lines), the form its
checks read. assemble() turns every section into one card: its heading, text, notes, 10-minute bars
(the lines of ▁▂▃ blocks) and drawings (lines `| image=@name`, drawn by the given drawers), inside a
rounded border. A drawing line with `beside=true` sits on the same row as the line before it, to its
right: after a row of bars, bottoms level; after a line of text, on that line in its font (a second
colour on a heading). A line with a submenu stays a native menu row after its card, and a card takes its section's
first click action (href= or bash=), so the whole card is the button. A card also takes its section's
first tooltip= and then carries an ⓘ at its top right: macOS shows the tooltip while the pointer rests
anywhere on the card, since a menu item is one image.
"""

import chart
import pill

SCALE = chart.SCALE
WIDTH = 500                          # pt: the card, and so the dropdown's width
PAD_X, PAD_Y = 12, 7                 # pt inside the border
MARGIN = 3                           # pt of clear space above and below each card
RADIUS, BORDER = 8, 1                # pt
BAR_W, BAR_GAP, BAR_H = 6, 1, 14     # pt: one bar per character of a 10-minute line
BUTTON_H = 22                        # pt: a row that is the card's action, drawn as a button
DRAWING_GAP = 3                      # pt above and below a drawing
BESIDE_GAP = 18                      # pt between a row and a drawing beside it
INFO_D = 13                          # pt: the ⓘ's diameter
INFO_GAP = 8                         # pt kept clear between the heading and the ⓘ
INFO_COLOUR = (142, 142, 147)        # readable on both the light and the dark card
BLOCKS = "▁▂▃▄▅▆▇█"
ACTION_KEYS = ("href", "bash", "param1", "param2", "param3", "terminal", "webview", "webvieww", "webviewh")
COLOURS = {True: {"card": (30, 30, 32), "edge": (74, 74, 78), "button": (58, 58, 60), "text": (242, 242, 247)},
           False: {"card": (250, 250, 252), "edge": (200, 200, 206), "button": (229, 229, 234), "text": (29, 29, 31)}}
CACHE_SIZE = 32

_cache = {}


def assemble(lines, drawers, dark):
    """The dropdown's lines with every section drawn as a card, or None without the glyph atlas.

    `drawers` maps a drawing's name ("@chart") to (key, draw(view, dark)): a card is drawn again only
    when its lines or the keys of its drawings change.
    """
    atlas = pill.load_atlas()
    if atlas is None:
        return None
    out = []
    for section in _sections(lines):
        card, native = _split(section)
        if card:
            keys = tuple(drawers[name][0] for name in _drawing_names(card) if name in drawers)
            cache_key = (tuple(card), dark, keys)
            image = _cache.get(cache_key)
            if image is None:
                image = render(card, drawers, dark, atlas)
                if len(_cache) >= CACHE_SIZE:
                    _cache.clear()
                _cache[cache_key] = image
            out.append("| image=%s width=%d height=%d%s%s" % (image + (_action(card), _tooltip(card))))
        out += native
    return out


def render(lines, drawers, dark, atlas):
    """(base64 PNG, width pt, height pt) of one card holding `lines`."""
    colours = COLOURS[dark]
    items = []
    for first, line in zip([True] + [False] * len(lines), lines):
        item = _item(line, first, atlas, dark)
        if item.get("beside") and items:
            items[-1]["beside"] = item                # drawn to the right of the row before it
        else:
            items.append(item)
    inner = (WIDTH - 2 * PAD_X) * SCALE
    info = bool(_tooltip(lines))
    for item in items:
        if item["kind"] == "note":
            item["lines"] = _wrap(item["text"], atlas["note"], inner)
        elif item["kind"] in ("head", "text", "mono"):
            room = (INFO_D + INFO_GAP) * SCALE if info and item is items[0] else 0
            if item.get("beside"):
                room += (item["beside"]["width"] + BESIDE_GAP) * SCALE
            item["lines"] = [_fit(item["text"], atlas[item["kind"]], inner - room)]
    height = (2 * (MARGIN + PAD_Y)) * SCALE + sum(_height(item, atlas) for item in items)
    canvas = chart.Canvas(WIDTH * SCALE, height, atlas["text"], background=colours["card"])
    _shape(canvas, colours)
    y, left = (MARGIN + PAD_Y) * SCALE, PAD_X * SCALE
    if info:                                          # centred on the first line
        first_h = atlas[items[0]["kind"]]["height"] if items[0]["kind"] in atlas else INFO_D * SCALE
        _info_icon(canvas, (WIDTH - PAD_X - INFO_D / 2) * SCALE, y + first_h / 2, colours["card"])
    for item in items:
        kind = item["kind"]
        if kind in ("head", "text", "note", "mono"):
            font = atlas[kind]
            for text in item["lines"]:
                canvas.text(left, y, text, item["colour"], font)
                y += font["height"]
            beside = item.get("beside")
            if beside and beside["name"] in drawers:          # on the last line, after its text, in its font
                x = left + canvas.text_width(item["lines"][-1], font) + BESIDE_GAP * SCALE
                drawers[beside["name"]][1](chart.View(canvas, x, y - font["height"], beside["width"] * SCALE, font["height"], font), dark)
        elif kind == "bars":
            row = _height(item, atlas) - DRAWING_GAP * SCALE
            for i, character in enumerate(item["text"]):
                if character in BLOCKS:
                    x = left + i * (BAR_W + BAR_GAP) * SCALE
                    bar = round((BLOCKS.index(character) + 1) / len(BLOCKS) * BAR_H * SCALE)
                    canvas.fill(x, y + row - bar, x + BAR_W * SCALE, y + row, item["colour"] + (255,))
            beside = item.get("beside")
            if beside and beside["name"] in drawers:          # bottoms lined up with the bars'
                x = left + (len(item["text"]) * (BAR_W + BAR_GAP) + BESIDE_GAP) * SCALE
                drawers[beside["name"]][1](chart.View(canvas, x, y + row - beside["height"] * SCALE, beside["width"] * SCALE,
                                                      beside["height"] * SCALE, atlas["small"]), dark)
            y += row + DRAWING_GAP * SCALE
        elif kind == "button":
            font = atlas["note"]
            width = canvas.text_width(item["text"], font) + 16 * SCALE
            top = y + 3 * SCALE
            canvas.fill(left, top, left + width, top + (BUTTON_H - 6) * SCALE, colours["edge"] + (255,))
            canvas.fill(left + SCALE, top + SCALE, left + width - SCALE, top + (BUTTON_H - 7) * SCALE, colours["button"] + (255,))
            canvas.text(left + 8 * SCALE, top + SCALE // 2, item["text"], colours["text"], font, under=colours["button"])
            y += BUTTON_H * SCALE
        elif kind == "drawing":
            y += DRAWING_GAP * SCALE
            if item["name"] in drawers:
                drawers[item["name"]][1](chart.View(canvas, left, y, item["width"] * SCALE, item["height"] * SCALE, atlas["small"]), dark)
            y += (item["height"] + DRAWING_GAP) * SCALE
    return canvas.png_base64(), WIDTH, height // SCALE


# ---------- reading SwiftBar lines ----------

def parse(line):
    """(text, {parameter: value}) of a SwiftBar line."""
    text, _, params = line.partition(" | ")
    if line.startswith("| "):
        text, params = "", line[2:]
    return text, _params(params)


def _params(text):
    """SwiftBar's parameters: key=value pairs split on spaces, where a value in quotes keeps its spaces.
    A backslash and the character after it are kept as they are, as SwiftBar keeps them."""
    params, i = {}, 0
    while True:
        while i < len(text) and text[i] in " \t":
            i += 1
        equals = text.find("=", i)
        if i >= len(text) or equals < 0:
            return params
        key, i = text[i:equals].strip().lower(), equals + 1
        if i < len(text) and text[i] in "\"'":
            quote, start = text[i], i + 1
            i = start
            while i < len(text) and text[i] != quote:
                i += 2 if text[i] == "\\" else 1
            params[key], i = text[start:i], i + 1
        else:
            start = i
            while i < len(text) and text[i] not in " \t":
                i += 1
            params[key] = text[start:i]


def _sections(lines):
    section = []
    for line in lines:
        if line == "---":
            yield section
            section = []
        else:
            section.append(line)
    yield section


def _split(section):
    """(card lines, native lines): a line with a submenu, and its submenu, stay native rows."""
    card, native = [], []
    for i, line in enumerate(section):
        has_submenu = i + 1 < len(section) and section[i + 1].startswith("--")
        if line.startswith("--") or has_submenu:
            native.append(line)
        else:
            card.append(line)
    return card, native


def _drawing_names(lines):
    return [parse(line)[1]["image"] for line in lines if parse(line)[1].get("image", "").startswith("@")]


def _action(lines):
    """The first click action in the card's lines, as parameters for the card's own line."""
    for line in lines:
        params = parse(line)[1]
        if "href" in params or "bash" in params:
            return "".join(" %s=%s" % (key, params[key]) for key in ACTION_KEYS if key in params)
    return ""


def _tooltip(lines):
    """The first tooltip in the card's lines, as a parameter for the card's own line ("" without one)."""
    for line in lines:
        value = parse(line)[1].get("tooltip")
        if value:
            return ' tooltip="%s"' % value
    return ""


def _item(line, first, atlas, dark):
    text, params = parse(line)
    colour = _colour(params.get("color"), dark)
    image = params.get("image", "")
    if image.startswith("@"):
        return {"kind": "drawing", "name": image, "width": int(params["width"]), "height": int(params["height"]),
                "beside": params.get("beside") == "true"}
    if params.get("font") == "Menlo":
        if text.strip() and set(text) <= set(BLOCKS + " ") and "bash" not in params:
            return {"kind": "bars", "text": text, "colour": colour}
        return {"kind": "mono", "text": _known(text, atlas["mono"]), "colour": colour}
    if ("bash" in params or "href" in params) and not first:
        return {"kind": "button", "text": _known(text, atlas["note"])}
    kind = "head" if first else "note" if params.get("size") == "11" else "text"
    return {"kind": kind, "text": _known(text, atlas[kind]), "colour": colour}


def _colour(value, dark):
    """A SwiftBar colour ("#rrggbb", or "#light,#dark") as RGB for this appearance; the text colour if none."""
    if not value:
        return COLOURS[dark]["text"]
    choice = value.split(",")[-1 if dark else 0]
    return tuple(int(choice[i:i + 2], 16) for i in (1, 3, 5))


def _known(text, font):
    return "".join(character if character in font["glyphs"] else "?" for character in text)


def _width(text, font):
    return sum(font["glyphs"][character]["advance"] for character in text)


def _fit(text, font, width):
    """`text`, cut with "…" to fit `width` px."""
    if _width(text, font) <= width:
        return text
    while text and _width(text + "…", font) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _wrap(text, font, width):
    """`text` on as many lines as it needs, broken after a " · "."""
    lines, current = [], ""
    for part in text.split(" · "):
        candidate = part if not current else current + " · " + part
        if current and _width(candidate, font) > width:
            lines.append(current + " ·")
            current = part
        else:
            current = candidate
    return [_fit(line, font, width) for line in lines + [current]]


def _height(item, atlas):
    kind = item["kind"]
    if kind in ("head", "text", "note", "mono"):
        return atlas[kind]["height"] * len(item["lines"])
    if kind == "bars":
        return (max(BAR_H, item["beside"]["height"] if item.get("beside") else 0) + DRAWING_GAP) * SCALE
    if kind == "button":
        return BUTTON_H * SCALE
    return (item["height"] + 2 * DRAWING_GAP) * SCALE


def _info_icon(canvas, cx, cy, card):
    """An ⓘ centred on (cx, cy) px: an anti-aliased ring with an i inside, over the card colour `card`."""
    radius, ring = INFO_D * SCALE / 2, 1.2 * SCALE
    for y in range(int(cy - radius) - 1, int(cy + radius) + 2):
        for x in range(int(cx - radius) - 1, int(cx + radius) + 2):
            distance = ((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2) ** 0.5
            cover = min(1.0, max(0.0, radius + 0.5 - distance)) - min(1.0, max(0.0, radius - ring + 0.5 - distance))
            if cover > 0 and 0 <= x < canvas.width and 0 <= y < canvas.height:
                offset = (y * canvas.width + x) * 4
                canvas.pixels[offset:offset + 4] = bytes(round(c * cover + u * (1 - cover)) for c, u in zip(INFO_COLOUR, card)) + b"\xff"
    stem = round(1.6 * SCALE)
    x0 = round(cx - stem / 2)
    canvas.fill(x0, round(cy - 3.6 * SCALE), x0 + stem, round(cy - 2.0 * SCALE), INFO_COLOUR + (255,))   # the dot
    canvas.fill(x0, round(cy - 1.0 * SCALE), x0 + stem, round(cy + 3.6 * SCALE), INFO_COLOUR + (255,))   # the stem


def _shape(canvas, colours):
    """Clear the margins, draw the border, round the corners (anti-aliased)."""
    width, height = canvas.width, canvas.height
    margin, border, radius = MARGIN * SCALE, BORDER * SCALE, RADIUS * SCALE
    clear = bytes(4 * width)
    for y in list(range(margin)) + list(range(height - margin, height)):
        canvas.pixels[y * width * 4:(y + 1) * width * 4] = clear
    top, bottom = margin, height - margin
    edge = colours["edge"] + (255,)
    canvas.fill(0, top, width, top + border, edge)
    canvas.fill(0, bottom - border, width, bottom, edge)
    canvas.fill(0, top, border, bottom, edge)
    canvas.fill(width - border, top, width, bottom, edge)
    card, rim = colours["card"], colours["edge"]
    for cx, cy, xs, ys in ((radius, top + radius, range(radius), range(top, top + radius)),
                           (width - radius, top + radius, range(width - radius, width), range(top, top + radius)),
                           (radius, bottom - radius, range(radius), range(bottom - radius, bottom)),
                           (width - radius, bottom - radius, range(width - radius, width), range(bottom - radius, bottom))):
        for y in ys:
            for x in xs:
                distance = ((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2) ** 0.5
                outer = min(1.0, max(0.0, radius + 0.5 - distance))
                inner = min(1.0, max(0.0, radius - border + 0.5 - distance))
                rgb = tuple(round(c * inner + e * (1 - inner)) for c, e in zip(card, rim))
                offset = (y * width + x) * 4
                canvas.pixels[offset:offset + 4] = bytes(rgb + (round(255 * outer),))
