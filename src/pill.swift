// pill: renders the glyphs the SwiftBar plugins draw with, once, as alpha masks (JSON on stdout).
// lib/pill.py and lib/chart.py compose images from this atlas in-process, so a refresh never
// has to start this binary. Starting any process can take seconds when the Mac is overloaded.
// Build: swiftc -O pill.swift -o ../bin/pill

import AppKit

let atlasVersion = 8  // keep in step with ATLAS_VERSION in lib/pill.py
let scale: CGFloat = 2
let padPx = 4  // room for glyph overhang on each side

/// Draws into a transparent bitmap `advancePt` wide (plus padding) and returns its alpha channel.
func mask(advancePt: CGFloat, heightPt: CGFloat, draw: () -> Void) -> [String: Any] {
    let width = Int(ceil(advancePt * scale)) + padPx * 2
    let height = Int(heightPt * scale)
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: width * 4, bitsPerPixel: 32
    )!
    rep.size = NSSize(width: CGFloat(width) / scale, height: CGFloat(height) / scale)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    draw()
    NSGraphicsContext.restoreGraphicsState()

    var alpha = [UInt8](repeating: 0, count: width * height)
    let data = rep.bitmapData!
    for i in 0..<(width * height) {
        alpha[i] = data[i * 4 + 3]
    }
    return ["advance": Double(advancePt * scale), "left": padPx, "width": width,
            "mask": Data(alpha).base64EncodedString()]
}

let originX = CGFloat(padPx) / scale

/// One mask per character, all `heightPt` tall with the cap height centred.
func glyphs(_ characters: String, font: NSFont, heightPt: CGFloat) -> [String: Any] {
    // draw(at:) takes the bottom of the line box, which sits |descender| below the baseline.
    let baselinePt = ((heightPt - font.capHeight) / 2).rounded()
    var result: [String: Any] = [:]
    for character in characters {
        let label = NSAttributedString(string: String(character), attributes: [.font: font, .foregroundColor: NSColor.black])
        result[String(character)] = mask(advancePt: label.size().width, heightPt: heightPt) {
            label.draw(at: NSPoint(x: originX, y: baselinePt + font.descender))
        }
    }
    return result
}

// Menu bar pill: 11 pt semibold on a 16 pt tall pill. Load with delay and charger ("600 · 2s · 54W"), then free disk space when low ("9.5 GB").
let pillHeightPt: CGFloat = 16
let pillGlyphs = glyphs("0123456789. GBT·smW", font: .monospacedDigitSystemFont(ofSize: 11, weight: .semibold), heightPt: pillHeightPt)

// Image labels: 9 pt medium on a 12 pt line. The chart's axis (digits, weekdays, "now") and the core
// columns' group names and watts ("Super ≈20 W"), so every letter is drawn.
let smallHeightPt: CGFloat = 12
let smallGlyphs = glyphs("0123456789 ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz.%·≈", font: .monospacedDigitSystemFont(ofSize: 9, weight: .medium), heightPt: smallHeightPt)

// Card text (lib/cards.py): the dropdown's sections are drawn as bordered cards, every line in them
// from these four fonts. Printable ASCII and the few other characters the monitor writes.
let cardCharacters = String((32...126).map { Character(UnicodeScalar($0)!) }) + "·×≈▼–…°"
func cardFont(_ font: NSFont, lineHeightPt: CGFloat) -> [String: Any] {
    ["height": Int(lineHeightPt * scale), "glyphs": glyphs(cardCharacters, font: font, heightPt: lineHeightPt)]
}

let atlas: [String: Any] = [
    "version": atlasVersion,
    "height": Int(pillHeightPt * scale), "glyphs": pillGlyphs,
    "small": ["height": Int(smallHeightPt * scale), "glyphs": smallGlyphs],
    "head": cardFont(.monospacedDigitSystemFont(ofSize: 13, weight: .semibold), lineHeightPt: 18),
    "text": cardFont(.monospacedDigitSystemFont(ofSize: 12, weight: .regular), lineHeightPt: 17),
    "note": cardFont(.monospacedDigitSystemFont(ofSize: 11, weight: .regular), lineHeightPt: 15),
    "mono": cardFont(NSFont(name: "Menlo", size: 12) ?? .monospacedSystemFont(ofSize: 12, weight: .regular), lineHeightPt: 17),
]
let json = try JSONSerialization.data(withJSONObject: atlas, options: [.sortedKeys])
FileHandle.standardOutput.write(json)
