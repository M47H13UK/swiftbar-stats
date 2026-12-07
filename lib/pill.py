"""Menu bar pills (rounded colour fill + dark text) as base64 PNGs, drawn in-process.

Glyph shapes come from an atlas that bin/pill renders once with the system font. Composing
from it needs no extra process per refresh, which matters when the Mac is overloaded and
starting a process can take seconds. lib/chart.py draws its labels from the same atlas.
"""

import base64
import json
import math
import os
import struct
import subprocess
import zlib

BASE = os.path.expanduser("~/Library/Application Support/SwiftBar")
HELPER = os.path.join(BASE, "bin", "pill")
ATLAS_FILE = os.path.join(BASE, "data", "pill-atlas.json")
ATLAS_VERSION = 8   # keep in step with atlasVersion in src/pill.swift

INK = (28, 28, 30)
PAD_X = 8     # px at 2x = 4 pt either side
RADIUS = 8    # px corner radius = 4 pt

_atlas = None


def render(text, fill_hex):
    """Base64 PNG of `text` on a `fill_hex` pill, or None if it can't be drawn."""
    atlas = load_atlas()
    if atlas is None or any(character not in atlas["glyphs"] for character in text):
        return None
    glyphs = [atlas["glyphs"][character] for character in text]

    width = int(math.ceil(PAD_X * 2 + sum(glyph["advance"] for glyph in glyphs)))
    height = atlas["height"]
    coverage = bytearray(width * height)
    x = PAD_X
    for glyph in glyphs:
        _blit(coverage, width, height, glyph, int(round(x)) - glyph["left"])
        x += glyph["advance"]

    fill = tuple(int(fill_hex[i:i + 2], 16) for i in (1, 3, 5))
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # PNG filter: none
        row = y * width
        for x in range(width):
            a = coverage[row + x] / 255
            raw += bytes((
                int(fill[0] + (INK[0] - fill[0]) * a + 0.5),
                int(fill[1] + (INK[1] - fill[1]) * a + 0.5),
                int(fill[2] + (INK[2] - fill[2]) * a + 0.5),
                int(_corner_alpha(x, y, width, height) * 255 + 0.5),
            ))
    return base64.b64encode(png(width, height, bytes(raw))).decode()


def load_atlas():
    """The glyph atlas with masks decoded to bytes, built by the helper when missing or out of date."""
    global _atlas
    if _atlas is None:
        try:
            with open(ATLAS_FILE) as f:
                atlas = json.load(f)
        except (OSError, ValueError):
            atlas = None
        if atlas is None or atlas.get("version") != ATLAS_VERSION:
            atlas = _build_atlas()
        if atlas is None or atlas.get("version") != ATLAS_VERSION:
            return None
        for group in [atlas["glyphs"]] + [font["glyphs"] for font in atlas.values() if isinstance(font, dict) and "glyphs" in font]:
            for glyph in group.values():
                glyph["mask"] = base64.b64decode(glyph["mask"])
        _atlas = atlas
    return _atlas


def _build_atlas():
    try:
        out = subprocess.run([HELPER], capture_output=True, text=True, timeout=60).stdout
        atlas = json.loads(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    os.makedirs(os.path.dirname(ATLAS_FILE), exist_ok=True)
    tmp = "%s.%d.tmp" % (ATLAS_FILE, os.getpid())
    with open(tmp, "w") as f:
        f.write(out)
    os.replace(tmp, ATLAS_FILE)
    return atlas


def _blit(coverage, width, height, glyph, left):
    mask, glyph_width = glyph["mask"], glyph["width"]
    for y in range(height):
        source = y * glyph_width
        target = y * width
        for col in range(glyph_width):
            a = mask[source + col]
            if a:
                x = left + col
                if 0 <= x < width and a > coverage[target + x]:
                    coverage[target + x] = a


def _corner_alpha(x, y, width, height):
    """Anti-aliased coverage of a rounded rectangle at the centre of pixel (x, y)."""
    px, py = x + 0.5, y + 0.5
    cx = RADIUS if px < RADIUS else width - RADIUS if px > width - RADIUS else None
    cy = RADIUS if py < RADIUS else height - RADIUS if py > height - RADIUS else None
    if cx is None or cy is None:
        return 1.0
    return min(1.0, max(0.0, RADIUS + 0.5 - math.hypot(px - cx, py - cy)))


def png(width, height, raw, palette=None):
    """PNG file bytes for `raw` scanlines, each starting with a filter byte of 0.

    Without `palette` the pixels are 8-bit RGBA. With one, each pixel is one byte indexing into
    `palette`, a list of up to 256 (r, g, b, a): far smaller for an image with few colours.
    """
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    colours = b""
    if palette is not None:
        colours = (chunk(b"PLTE", b"".join(bytes(entry[:3]) for entry in palette))
                   + chunk(b"tRNS", bytes(entry[3] for entry in palette)))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6 if palette is None else 3, 0, 0, 0))
            + chunk(b"pHYs", struct.pack(">IIB", 5669, 5669, 1))  # 144 dpi: shown at half size on Retina
            + colours
            + chunk(b"IDAT", zlib.compress(raw, 9 if palette is not None else 6))
            + chunk(b"IEND", b""))
