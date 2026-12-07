#!/usr/bin/python3
# <xbar.title>Disk Free</xbar.title>
# <xbar.desc>Free space on the startup disk, coloured by how much is left.</xbar.desc>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.refreshOnOpen>true</swiftbar.refreshOnOpen>
"""SwiftBar plugin: free space on the startup disk (the APFS container shared by all volumes)."""

import os
import sys

sys.path.insert(0, os.path.expanduser("~/Library/Application Support/SwiftBar/lib"))
import pill  # noqa: E402

GB = 1e9  # decimal GB, as Finder and System Settings report
BAR_CHARS = 30
SYMBOL = "internaldrive.fill"

GREEN, YELLOW, ORANGE, RED = "#30d158", "#ffd60a", "#ff9f0a", "#ff453a"
MUTED = "color=#6e6e73,#98989d"


def color_for(free_gb):
    if free_gb >= 100:
        return GREEN
    if free_gb >= 50:
        return YELLOW
    if free_gb >= 30:
        return ORANGE
    return RED


def fmt_gb(value):
    return "%.1f GB" % value if value < 10 else "%d GB" % round(value)


def pill_label(free_gb):
    """Menu bar text: terabytes from 100 GB ("1.5 TB"), so the pill stays narrow; exact GB below, where it matters."""
    return "%.1f TB" % (free_gb / 1000) if free_gb >= 100 else fmt_gb(free_gb)


def main():
    stats = os.statvfs("/")
    total = stats.f_blocks * stats.f_frsize / GB
    free = stats.f_bavail * stats.f_frsize / GB
    used_fraction = 1 - free / total if total else 0
    color = color_for(free)

    try:
        image = pill.render(pill_label(free), color)
    except Exception:  # noqa: BLE001 - never fail: SwiftBar shows an unreadable icon for failed plugins
        image = None
    if image:
        print("| image=%s dropdown=false" % image)
    else:  # readable fallback: normal menu bar text colour, status in the icon
        print(":%s: %s | sfcolor=%s dropdown=false" % (SYMBOL, pill_label(free), color))
    print("---")
    print("%s free of %s · %d%% used | color=%s size=13" % (fmt_gb(free), fmt_gb(total), round(used_fraction * 100), color))
    filled = min(BAR_CHARS, round(used_fraction * BAR_CHARS))
    print("%s | font=Menlo size=12 trim=false color=%s" % ("█" * filled + "░" * (BAR_CHARS - filled), color))
    print("Red < 30 GB · orange < 50 · yellow < 100 · green 100+ | size=11 %s" % MUTED)
    print("---")
    print("Open Storage Settings | href=x-apple.systempreferences:com.apple.settings.Storage")


if __name__ == "__main__":
    main()
