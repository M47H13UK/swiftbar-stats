"""The pressure monitor: one long-running program behind the SwiftBar load item.

It stays running (Plugins/pressure.5s.sh keeps it alive) and streams a new menu to SwiftBar whenever
something changes. Nothing on the path to the menu bar starts a program or touches the disk, so the
number keeps refreshing when the Mac is too overloaded to start anything.

Load   = threads running or waiting for a core, averaged over 1 minute. The number in the menu bar.
Delay  = how late quick things run right now: the slower of this monitor's own 1-second timer and
         the time a tiny program takes to start, over the last 15 seconds. The menu bar colour.
Swap, heat = the two causes of slowness that load cannot see.
Charger = watts coming in from the charger, averaged over SAMPLE_S, written after the load while plugged in.
Power  = watts the whole Mac draws (the SMC's system power reading), averaged over SAMPLE_S and kept in
         the history for the 48-hour power chart (lib/chart.py draw_power).
Cores  = each core's use and the CPU and GPU watts (lib/cores.py), drawn as columns (lib/core_chart.py).
         CPU watts are Apple's powermetrics figure, through a sudoers rule for that one command.
Fans   = each fan's speed against its highest, on a Mac that has fans: a line in the CPU card.
Temp   = the chip's hottest reading against THROTTLE_C: the CPU card's second line where the SMC has it.
Disk   = free space on the startup disk (the APFS container all its volumes share), read by the drawing thread:
         a part of its own colour at the end of the menu bar pill under DISK_SHOW_GB, and beside the RAM
         card's heading in the same colour, which adds no height: the dropdown has no room for another card
         on a 14-inch screen.

Threads: the main loop ticks once a second and only reads counters and writes to SwiftBar. Everything
that can stall under overload runs beside it: starting the probe program, `ioreg` and `ps`, the
history files, the 48-hour summary and chart, and the question to the window server. The dropdown is
drawn in a thread of its own that starts no program: at a load of 600 one round of `ps` and `ioreg`
took 27 s (2026-12-22), and the cards must not stand still that long just when someone looks.

One reading, one set of figures: at every sample the main loop puts a copy of itself aside (`still`).
The drawing thread draws the cards, and this Mac's pill on its tab, from that copy, and publishes them together
(`drawn`), so no figure in the dropdown is older or newer than another.

Other Macs = with data/peers.json (bin/remote-setup), tabs at the top of the dropdown, one per Mac with its
         menu bar pill (lib/tabs.py), show another Mac's dropdown instead of this one's, over Tailscale
         (lib/peers.py). The menu bar stays this Mac's.
Web page = a left click on the menu bar item opens the dropdown as a small web page in SwiftBar's
         pop-over (lib/web.py): its tabs switch without closing it, what can be clicked shows a hand
         pointer, and an explanation shows only on its ⓘ. A right click opens the native menu.
"""

import collections
import copy
import ctypes
import json
import math
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bars  # noqa: E402
import chart  # noqa: E402
import core_chart  # noqa: E402
import cards  # noqa: E402
import cores  # noqa: E402
import peers  # noqa: E402
import pill  # noqa: E402
import pressure_history as history  # noqa: E402
import tabs  # noqa: E402
import web  # noqa: E402

TICK_S = 1               # the main loop's timer; how late it fires is one of the two delay measurements
SAMPLE_S = 5             # readings, history rows and dropdown refreshes
PROBE_S = 5              # how often the probe program is started
PROBE_COMMAND = ["/usr/bin/true"]
DELAY_WINDOW_S = 15      # the menu bar shows the worst delay of this many seconds
DELAY_ORANGE_S = 1       # from here the delay is written next to the load
DELAY_RED_S = 5          # T3 shows its own "froze" notice from 5 s
SWAP_WINDOW_S = 60       # swap activity is averaged over the last minute

GRAPH_WINDOW_S = 600     # span of the dropdown graphs
GRAPH_CHARS = 30         # one character per 20 s
TOP_PROCESSES = 3
GPU_REFRESH_S = 10
TOP_REFRESH_S = 30
REPORT_REFRESH_S = 5     # history.summary() decides by itself when to recompute
APPEARANCE_REFRESH_S = 60
SCREEN_REFRESH_S = 60    # how often the worker reads the screen's height, for the web pop-over's
PERSIST_S = 60
LOAD_GREEN_MAX = 150     # set from experience on this Mac: 520 still usable, 860 unusable
LOAD_ORANGE_MAX = 400
CHARGER_MIN_W = 0.5      # below this the charger is unplugged or gives nothing: no watts in the menu bar
FAN_YELLOW, FAN_ORANGE, FAN_RED = 0.4, 0.6, 0.8   # the fastest fan's share of its highest speed
FAN_OFF_RPM = 100        # slower than this a fan counts as stopped
# Apple publishes no temperature at which its chips slow themselves; reviewers saw Apple silicon do it
# between 100 and 110 °C. On this M5 Pro long full-load compiles held the hottest reading at 96 to 102 °C
# with the fans at 68% and macOS at "fair" (2026-12-06), and nine days of history never reached
# "serious", so the top of that range is the reference.
THROTTLE_C = 110
TEMP_ORANGE, TEMP_RED = 85, 95   # percent of THROTTLE_C
PASS_THROUGH_W = 1.0     # less than this into or out of the battery while plugged in: the Mac runs on the charger alone
# Free disk space, in decimal GB as Finder reports it. The menu bar shows it only under DISK_SHOW_GB:
# on the 2026 Air free space sat between 15 and 45 GB most days, and a 30 GB drop within an hour has
# happened, so 30 GB still warns about an hour before the 8 GB at which the owner's test runs refuse.
DISK_SHOW_GB = 30
DISK_RED_GB = 15

# SwiftBar keeps every byte a streamable plugin has written until the plugin restarts. Ask it to
# restart this one once that is worth freeing, preferably while the Mac is calm.
RESTART_AFTER_BYTES = 40e6
RESTART_FORCED_BYTES = 150e6
RESTART_CALM_LOAD = 50
RESTART_RETRY_S = 300
PLUGIN_NAME = "pressure"
EXIT_NO_READER = 75      # SwiftBar is gone: the supervisor script must not start the monitor again

STATE_DIR = os.path.expanduser("~/Library/Caches/swiftbar-pressure")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
CHART_PAGE = os.path.join(history.DATA_DIR, "chart.html")   # the timeline with a pointer readout
CHART_PAGE_SIZE = (640, 476)   # pt: wide enough for one bar per 5 minutes over 48 hours; load above power

GREEN, YELLOW, ORANGE, RED = "#30d158", "#ffd60a", "#ff9f0a", "#ff453a"
SEVERITY = [GREEN, YELLOW, ORANGE, RED]
BLOCKS = "▁▂▃▄▅▆▇█"
SPLIT_H = 11             # pt: the charger card's split bar
MAC_BLUE, BATTERY_GREY = (10, 132, 255), (142, 142, 147)   # the charger card's bar: the Mac, the battery alone
CONDITION_MIN_HOURS = 0.25
TEXT = "color=#1d1d1f,#f2f2f7"     # set explicitly: lines without an action render greyed out
MUTED = "color=#6e6e73,#98989d"
ACTIVITY_MONITOR = "bash=/usr/bin/open param1=-b param2=com.apple.ActivityMonitor terminal=false"
STREAM_SEPARATOR = b"~~~\n"        # SwiftBar shows what came before it (trailing-separator mode)
MENU_WINDOW_LAYER = 101            # kCGPopUpMenuWindowLevel
MENU_WINDOWS_FRESH_S = 3
CARDS_CLOSED_S = 15      # the cards are redrawn for every reading while the dropdown is open, this often while it is closed
FRESH_WAIT_S = 0.8       # a page that opens, or another Mac that asks, waits this long for the latest reading's cards

MEMORY_LEVELS = {1: ("normal", GREEN), 2: ("warning", YELLOW), 4: ("critical", RED)}
HEAT_STATES = {0: ("nominal", GREEN, ""), 1: ("fair", GREEN, ""),
               2: ("serious", ORANGE, " · CPU may be slowed"), 3: ("critical", RED, " · CPU slowed")}

# What each card's ⓘ explains: SwiftBar shows the text while the pointer rests on the card. A line or two
# on what the figure is, then short bullets. macOS sizes a tooltip by its length and wraps longer lines,
# so every line stays within TIP_LINE_MAX characters.
TIP_LINE_MAX = 40
FANS_TIP = """Fans: how hard the fans are working.

• %: the faster fan, of its top speed
• rpm: each fan's speed right now
• Green under 40% · red from 80%"""
DELAY_TIP = """Delay: how late the Mac runs small jobs.
It is the lag you feel when you click
or type.

• The worst of the last 15 seconds
• Green under 1 s · red from 5 s
• From 5 s, T3 says it froze"""
CPU_TIP = """CPU load: tasks running or waiting for
a core, averaged over the last minute.

• %d cores: above %d, tasks wait in line
• Green to 150 · orange to 400 · red
• W: power the CPU draws right now
• Columns: how busy each core is"""
GPU_TIP = """GPU: how busy the graphics chip is.

• macOS gives one figure for all cores
• W: power the GPU draws right now
• Green under 70% · red from 90%"""
TIMELINE_TIP = """Last 48 hours. Click for a larger chart
you can scroll back %d days.

• Bars: highest CPU load per 20 min
• Line above bars: a delay of 1 s or 5 s
• ▼ T3 froze 5 s+ · tick: froze 2 to 5 s
• Power: watts used · faint: the peak""" % history.REPORT_DAYS
FREEZES_TIP = """Which slow-down makes T3 freeze.

• Bar: freezes per hour while it lasted
• Calm: none of the slow-downs
• Longer bar than calm: that one hurts"""
CHARGER_TIP = """Plugged in: where the power goes.

• Bar: each part's share of the watts
• Orange: the charger is too weak, so
  the battery makes up the rest"""
BATTERY_TIP = """On battery: the Mac runs on its
battery alone.

• W: what the Mac draws right now"""
RAM_TIP = """RAM pressure: how hard macOS works
to find free memory.

• Green normal · yellow · red critical
• Swap: memory parked on the SSD
• Steady swapping slows the Mac
• Disk: free space · menu bar < %d GB""" % DISK_SHOW_GB
HEAT_TIP = """Heat: macOS's own heat level.

• Nominal or fair: normal
• Serious or critical: CPU slowed down
• No fans: this Mac slows itself to cool"""
TOP_TIP = """Programs using the most CPU right now.

• 100% = one core fully busy
• ×9 = nine processes with that name
• Click to open Activity Monitor"""


# The dropdown as last drawn: the reading it shows, this Mac's pill, the cards' SwiftBar lines, and the tabs' line
# (None without other Macs).
Drawn = collections.namedtuple("Drawn", "still pill body tabs")


# ---------- collectors ----------

_LIBSYSTEM = None


def libsystem():
    global _LIBSYSTEM
    if _LIBSYSTEM is None:
        _LIBSYSTEM = ctypes.CDLL("/usr/lib/libSystem.dylib")
        _LIBSYSTEM.mach_host_self.restype = ctypes.c_uint
    return _LIBSYSTEM


def sysctl(name, value):
    """Fill the ctypes `value` from sysctl `name`."""
    size = ctypes.c_size_t(ctypes.sizeof(value))
    if libsystem().sysctlbyname(name.encode(), ctypes.byref(value), ctypes.byref(size), None, 0) != 0:
        raise OSError(name)
    return value


def run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def awake_seconds():
    """Seconds this Mac has been awake since boot. Unlike the wall clock it stops during sleep,
    so time asleep never counts as delay."""
    return time.clock_gettime(time.CLOCK_UPTIME_RAW)


def boot_id():
    try:
        return sysctl("kern.bootsessionuuid", ctypes.create_string_buffer(64)).value.decode()
    except (OSError, UnicodeDecodeError):
        return None


class _SwapUsage(ctypes.Structure):
    _fields_ = [("total", ctypes.c_uint64), ("avail", ctypes.c_uint64), ("used", ctypes.c_uint64),
                ("pagesize", ctypes.c_uint32), ("encrypted", ctypes.c_bool)]


def memory_stats():
    """RAM pressure as macOS reports it: percent (100 - free %, as `memory_pressure` prints),
    kernel level (1 normal, 2 warning, 4 critical, the colour Activity Monitor uses), RAM and swap bytes."""
    try:
        free_pct = sysctl("kern.memorystatus_level", ctypes.c_int()).value
        level = sysctl("kern.memorystatus_vm_pressure_level", ctypes.c_int()).value
        ram = sysctl("hw.memsize", ctypes.c_uint64()).value
        swap = sysctl("vm.swapusage", _SwapUsage())
    except OSError:
        return None
    return {"pressure": 100 - free_pct, "level": level, "ram": ram, "swap_used": swap.used}


class _VMStatistics64(ctypes.Structure):
    """struct vm_statistics64 from <mach/vm_statistics.h>; the padding leaves room for fields added later."""
    _fields_ = [("free_count", ctypes.c_uint32), ("active_count", ctypes.c_uint32),
                ("inactive_count", ctypes.c_uint32), ("wire_count", ctypes.c_uint32),
                ("zero_fill_count", ctypes.c_uint64), ("reactivations", ctypes.c_uint64),
                ("pageins", ctypes.c_uint64), ("pageouts", ctypes.c_uint64), ("faults", ctypes.c_uint64),
                ("cow_faults", ctypes.c_uint64), ("lookups", ctypes.c_uint64), ("hits", ctypes.c_uint64),
                ("purges", ctypes.c_uint64), ("purgeable_count", ctypes.c_uint32),
                ("speculative_count", ctypes.c_uint32), ("decompressions", ctypes.c_uint64),
                ("compressions", ctypes.c_uint64), ("swapins", ctypes.c_uint64), ("swapouts", ctypes.c_uint64),
                ("_padding", ctypes.c_uint64 * 12)]


def swap_bytes():
    """Bytes swapped in plus out since boot (HOST_VM_INFO64, the counters `vm_stat` prints)."""
    try:
        lib = libsystem()
        stats = _VMStatistics64()
        count = ctypes.c_uint(ctypes.sizeof(stats) // 4)
        if lib.host_statistics64(lib.mach_host_self(), 4, ctypes.byref(stats), ctypes.byref(count)) != 0:
            return None
        return (stats.swapins + stats.swapouts) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, AttributeError, ValueError):
        return None


def disk_space():
    """(free GB, total GB) of the startup disk, or None. Free is what an app may still write, as Finder shows."""
    try:
        stats = os.statvfs("/")
    except OSError:
        return None
    return stats.f_bavail * stats.f_frsize / 1e9, stats.f_blocks * stats.f_frsize / 1e9


def thermal_state():
    """macOS thermal state: 0 nominal, 1 fair, 2 serious, 3 critical (NSProcessInfo.thermalState)."""
    try:
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.restype = ctypes.c_void_p
        send = objc.objc_msgSend
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        send.restype = ctypes.c_void_p
        info = send(objc.objc_getClass(b"NSProcessInfo"), objc.sel_registerName(b"processInfo"))
        if not info:
            return None
        send.restype = ctypes.c_long
        state = send(info, objc.sel_registerName(b"thermalState"))
    except (OSError, AttributeError):
        return None
    return state if state in HEAT_STATES else None


def gpu_stats():
    """(busy %, core count) from the GPU driver's performance statistics."""
    out = run(["/usr/sbin/ioreg", "-r", "-d", "1", "-c", "IOAccelerator"])
    busy = re.search(r'"Device Utilization %"\s*=\s*(\d+)', out)
    cores = re.search(r'"gpu-core-count"\s*=\s*(\d+)', out)
    return (int(busy.group(1)) if busy else None, int(cores.group(1)) if cores else None)


def top_processes():
    """Processes grouped by name, CPU % summed (100% = one core)."""
    totals, counts = collections.defaultdict(float), collections.defaultdict(int)
    for line in run(["/bin/ps", "-A", "-o", "%cpu=,comm="]).splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        try:
            pct = float(parts[0].replace(",", "."))
        except ValueError:
            continue
        name = os.path.basename(parts[1])
        totals[name] += pct
        counts[name] += 1
    ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)[:TOP_PROCESSES]
    return [(name, pct, counts[name]) for name, pct in ranked if pct >= 1]


def dark_appearance():
    """Whether macOS is in dark mode. The key is absent in light mode, so `defaults` prints nothing."""
    return run(["/usr/bin/defaults", "read", "-g", "AppleInterfaceStyle"]).strip() == "Dark"


class MenuWindows:
    """Counts the menu windows SwiftBar has on screen: 1 for a dropdown, 2 or more with a submenu open.
    The first call connects to the window server, which takes 0.1 to 0.4 s; later calls about 1 ms."""

    def __init__(self):
        cf = self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg = self.cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
        cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        self.utf8 = 0x08000100
        self.layer_key = cf.CFStringCreateWithCString(None, b"kCGWindowLayer", self.utf8)
        self.owner_key = cf.CFStringCreateWithCString(None, b"kCGWindowOwnerName", self.utf8)

    def count(self):
        cf = self.cf
        windows = self.cg.CGWindowListCopyWindowInfo(1, 0)  # on-screen windows only
        if not windows:
            return 0
        found = 0
        try:
            owner = ctypes.create_string_buffer(64)
            layer = ctypes.c_int32()
            for i in range(cf.CFArrayGetCount(windows)):
                window = cf.CFArrayGetValueAtIndex(windows, i)
                number = cf.CFDictionaryGetValue(window, self.layer_key)
                name = cf.CFDictionaryGetValue(window, self.owner_key)
                if (number and name and cf.CFNumberGetValue(number, 3, ctypes.byref(layer))  # 3 = 32-bit integer
                        and layer.value == MENU_WINDOW_LAYER
                        and cf.CFStringGetCString(name, owner, len(owner), self.utf8) and owner.value == b"SwiftBar"):
                    found += 1
        finally:
            cf.CFRelease(windows)
        return found


class _SMCKeyInfo(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("type", ctypes.c_uint32), ("attributes", ctypes.c_uint8)]


class _SMCKeyData(ctypes.Structure):
    """SMCKeyData_t, the SMC's request and reply (80 bytes). The unnamed fields keep the others at their C offsets."""
    _fields_ = [("key", ctypes.c_uint32), ("_version", ctypes.c_uint8 * 6), ("_power_limits", ctypes.c_uint32 * 4),
                ("info", _SMCKeyInfo), ("result", ctypes.c_uint8), ("status", ctypes.c_uint8),
                ("command", ctypes.c_uint8), ("data32", ctypes.c_uint32), ("bytes", ctypes.c_uint8 * 32)]


class Power:
    """The charger and the battery, read in-process in well under a millisecond.

    The watts come from the SMC, which updates them every second. The battery's registry entry (what
    `ioreg` shows) refreshes its own watt figures only about once a minute, so it gives the state:
    plugged in, charging, percent, the charger's rating, and the battery's current for the dropdown.
    """

    SMC_METHOD = 2           # the SMC user client's one struct method
    SMC_READ_BYTES = 5
    SMC_READ_KEY_INFO = 9
    SMC_FLOAT = int.from_bytes(b"flt ", "big")
    SMC_UINT8 = int.from_bytes(b"ui8 ", "big")
    WATTS_IN_KEY = "PDTR"    # power delivered by the charger, in watts
    SYSTEM_POWER_KEY = "PSTR"   # watts the whole Mac draws, from the charger or the battery: charger minus battery charging
    CHIP_TEMP_KEYS = ("TCMb", "TCMz", "TVDM", "TPDX")   # °C: the chip's hottest readings, M5 Pro and M3 (see chip_temp)
    FAN_COUNT_KEY = "FNum"   # then F<n>Ac, the fan's speed now, and F<n>Mx, its highest, in rpm
    CF_SINT64 = 4
    UTF8 = 0x08000100

    def __init__(self):
        iokit = self.iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        cf = self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        iokit.IOServiceMatching.restype = ctypes.c_void_p
        iokit.IOServiceMatching.argtypes = [ctypes.c_char_p]
        iokit.IOServiceGetMatchingService.restype = ctypes.c_uint
        iokit.IOServiceGetMatchingService.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        iokit.IOServiceOpen.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)]
        iokit.IOConnectCallStructMethod.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_size_t,
                                                    ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)]
        iokit.IORegistryEntryCreateCFProperty.restype = ctypes.c_void_p
        iokit.IORegistryEntryCreateCFProperty.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        for name in ("CFGetTypeID", "CFBooleanGetTypeID", "CFNumberGetTypeID", "CFDictionaryGetTypeID"):
            getattr(cf, name).restype = ctypes.c_ulong
        cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
        cf.CFBooleanGetValue.restype = ctypes.c_bool
        cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        self.kinds = {cf.CFBooleanGetTypeID(): "bool", cf.CFNumberGetTypeID(): "number", cf.CFDictionaryGetTypeID(): "dict"}
        self.names = {}

        smc = iokit.IOServiceGetMatchingService(0, iokit.IOServiceMatching(b"AppleSMC"))
        connection = ctypes.c_uint()
        task = ctypes.c_uint.in_dll(libsystem(), "mach_task_self_").value
        if not smc or iokit.IOServiceOpen(smc, task, 0, ctypes.byref(connection)) != 0:
            raise OSError("cannot open the SMC")
        self.smc = connection.value
        self.smc_usable = {}
        self.battery_entry = iokit.IOServiceGetMatchingService(0, iokit.IOServiceMatching(b"AppleSmartBattery"))
        self.fan_count = self.smc_uint8(self.FAN_COUNT_KEY) or 0   # the M3 Air's SMC has no fan keys at all

    def watts_in(self):
        """Watts the charger delivers right now (0 unplugged), or None if this Mac's SMC has no such reading."""
        return self.smc_float(self.WATTS_IN_KEY)

    def system_watts(self):
        """Watts the whole Mac draws right now, or None if this Mac's SMC has no such reading. On the M5 Pro it
        matched the charger's watts minus the battery's charging watts within 1 W (2026-12-07)."""
        return self.smc_float(self.SYSTEM_POWER_KEY)

    def chip_temp(self):
        """°C at the hottest of the chip readings in CHIP_TEMP_KEYS, or None if this Mac has none of them.

        None of the keys is documented, and each chip has only some of them. Under full load on the M5 Pro,
        TCMb and TVDM read up to 5 °C above TPDX, the hottest die sensor (it matches macOS's "PMU tdie"
        sensors), and each led at times. The M3 Air has no TVDM, and its TCMz matches its hottest CPU core
        sensor, 5 °C above TCMb and 19 °C above TPDX (2026-12-06). The hottest key read is used: the share
        errs early.
        """
        readings = [self.smc_float(key) for key in self.CHIP_TEMP_KEYS]
        # the SMC also holds placeholder values far outside this range
        return max((celsius for celsius in readings if celsius is not None and 0 < celsius < 150), default=None)

    def battery(self):
        """The battery's state, or None on a Mac without one. battery_w: watts into the battery,
        negative while it powers the Mac; from figures the battery refreshes about once a minute."""
        if not self.battery_entry:
            return None
        amps, volts = self.registry("Amperage"), self.registry("Voltage")
        return {"plugged": bool(self.registry("ExternalConnected")), "charging": bool(self.registry("IsCharging")),
                "full": bool(self.registry("FullyCharged")), "percent": self.registry("CurrentCapacity"),
                "rating": self.registry("AdapterDetails", "Watts"),
                "battery_w": amps * volts / 1e6 if amps is not None and volts else None}

    def fans(self):
        """[(rpm, max rpm)] per fan, [] on a Mac without fans (the M3 Air), None if a fan's reading fails."""
        readings = [(self.smc_float("F%dAc" % fan), self.smc_float("F%dMx" % fan)) for fan in range(self.fan_count)]
        return None if any(rpm is None or not top for rpm, top in readings) else readings

    def smc_uint8(self, key):
        info = self.smc_call(key, self.SMC_READ_KEY_INFO)
        if info is None or info.info.type != self.SMC_UINT8 or info.info.size != 1:
            return None
        reply = self.smc_call(key, self.SMC_READ_BYTES, size=1)
        return None if reply is None else reply.bytes[0]

    def smc_float(self, key):
        usable = self.smc_usable.get(key)
        if usable is None:
            info = self.smc_call(key, self.SMC_READ_KEY_INFO)
            usable = self.smc_usable[key] = info is not None and info.info.type == self.SMC_FLOAT and info.info.size == 4
        if not usable:
            return None
        reply = self.smc_call(key, self.SMC_READ_BYTES, size=4)
        if reply is None:
            return None
        value = ctypes.c_float.from_buffer_copy(bytes(reply.bytes[:4])).value
        return value if value == value else None   # NaN

    def smc_call(self, key, command, size=0):
        request, reply = _SMCKeyData(key=int.from_bytes(key.encode(), "big"), command=command), _SMCKeyData()
        request.info.size = size
        reply_size = ctypes.c_size_t(ctypes.sizeof(reply))
        if self.iokit.IOConnectCallStructMethod(self.smc, self.SMC_METHOD, ctypes.byref(request), ctypes.sizeof(request),
                                                ctypes.byref(reply), ctypes.byref(reply_size)) != 0 or reply.result != 0:
            return None
        return reply

    def name(self, text):
        if text not in self.names:
            self.names[text] = self.cf.CFStringCreateWithCString(None, text.encode(), self.UTF8)
        return self.names[text]

    def registry(self, key, inner=None):
        """A boolean or integer from the battery's registry entry, `inner` naming one inside a dictionary."""
        cf = self.cf
        ref = self.iokit.IORegistryEntryCreateCFProperty(self.battery_entry, self.name(key), None, 0)
        if not ref:
            return None
        try:
            value = ref
            if inner is not None:
                if self.kinds.get(cf.CFGetTypeID(ref)) != "dict":
                    return None
                value = cf.CFDictionaryGetValue(ref, self.name(inner))
                if not value:
                    return None
            kind = self.kinds.get(cf.CFGetTypeID(value))
            if kind == "bool":
                return cf.CFBooleanGetValue(value)
            if kind == "number":
                number = ctypes.c_int64()
                return number.value if cf.CFNumberGetValue(value, self.CF_SINT64, ctypes.byref(number)) else None
            return None
        finally:
            cf.CFRelease(ref)


# ---------- derived metrics ----------

def mac_watts(system_w, charger_w, battery):
    """Watts the whole Mac draws: the SMC's own reading, else the charger's watts less what charges the
    battery, or on battery the battery's watts alone. None when that is not known, never a guess."""
    if system_w is not None:
        return system_w
    battery = battery or {}
    flow = battery.get("battery_w")
    if flow is None:
        return None
    if battery.get("plugged"):
        return None if charger_w is None else max(0.0, charger_w - flow)
    return max(0.0, -flow)


def worst_delay(lateness, probes, probe_started, now_up, since_up):
    """The largest delay seen after `since_up`: a late timer, a slow probe, or a probe still running."""
    values = [seconds for up, seconds in lateness if up > since_up]
    values += [seconds for up, seconds in probes if up > since_up]
    if probe_started is not None:
        values.append(now_up - probe_started)
    return max(values, default=0.0)


def swap_rate(samples, window_s):
    """MB per second swapped in or out, from the oldest sample within `window_s` awake seconds to the newest."""
    newest = samples[-1]
    if newest.get("up") is None or newest.get("sw") is None:
        return None
    for sample in samples[:-1]:
        if sample.get("up") is None or sample.get("sw") is None:
            continue
        elapsed = newest["up"] - sample["up"]
        if 0 < elapsed <= window_s:
            moved = newest["sw"] - sample["sw"]
            return moved / elapsed / 1e6 if moved >= 0 else None
    return None


# ---------- formatting ----------

def load_color(load):
    return GREEN if load <= LOAD_GREEN_MAX else ORANGE if load <= LOAD_ORANGE_MAX else RED


def delay_color(delay):
    return GREEN if delay < DELAY_ORANGE_S else ORANGE if delay < DELAY_RED_S else RED


def gpu_color(busy):
    return GREEN if busy < 70 else ORANGE if busy < 90 else RED


def disk_color(free_gb):
    return GREEN if free_gb >= DISK_SHOW_GB else ORANGE if free_gb >= DISK_RED_GB else RED


def fan_color(share):
    """By the fastest fan's share of its highest speed."""
    return GREEN if share < FAN_YELLOW else YELLOW if share < FAN_ORANGE else ORANGE if share < FAN_RED else RED


def temp_line(celsius, heat):
    """The CPU card's second line: the chip's temperature and its share of THROTTLE_C. The worse of
    that share and macOS's heat state sets the colour. None without a temperature."""
    if celsius is None:
        return None
    percent = round(celsius / THROTTLE_C * 100)   # the colour follows the figure shown
    colours = [GREEN if percent < TEMP_ORANGE else ORANGE if percent < TEMP_RED else RED]
    if heat in HEAT_STATES:
        colours.append(HEAT_STATES[heat][1])
    slowed = " · CPU slowed by heat" if heat in HEAT_STATES and heat >= 2 else ""
    return "Temperature %d °C · %d%% of the %d °C throttle point%s | color=%s size=12" % (
        round(celsius), percent, THROTTLE_C, slowed, max(colours, key=SEVERITY.index))


def fan_line(fans):
    """The CPU card's line under the temperature on a Mac with fans: the faster fan's share of its top
    speed, then each fan's speed. The temperature line carries the heat. None on a Mac without fans."""
    if not fans:
        return None
    percent = round(max(rpm / top for rpm, top in fans) * 100)   # the colour follows the figure shown
    if all(rpm < FAN_OFF_RPM for rpm, _ in fans):
        text = "Fans off"
    elif len(fans) == 1:
        text = "Fan %d%% of top speed · %s rpm" % (percent, "{:,}".format(round(fans[0][0])))
    else:
        text = "Fans %d%% of top speed · %s" % (percent, " · ".join(
            "fan %d %s rpm" % (i, "{:,}".format(round(rpm))) for i, (rpm, _) in enumerate(fans, 1)))
    return "%s | color=%s size=12" % (text, fan_color(percent / 100))


def rounded_watts(watts):
    """`watts` as fmt_watts writes them, so that figures worked out from others add up as written."""
    return round(watts, 1) if abs(watts) < 9.95 else round(watts)


def fmt_watts(watts):
    return "%.1f W" % watts if watts < 9.95 else "%d W" % round(watts)


def watts_points(samples, now):
    """(x from 0 at the graph window's start to 1 at `now`, CPU watts, GPU watts) per reading in the window.
    A reading's time is rounded to 0.1 s, so the newest can be stamped just after `now`: it goes at the right edge."""
    return [(min(1.0, 1 - (now - s["t"]) / GRAPH_WINDOW_S), s.get("cw"), s.get("gw"))
            for s in samples if now - s["t"] <= GRAPH_WINDOW_S]


def tip(text):
    """A tooltip parameter: SwiftBar shows `text` while the pointer rests on the line, which for a card is
    the whole card (cards.py draws an ⓘ on it). SwiftBar turns the two characters \\n into a line break."""
    return ' tooltip="%s"' % text.replace('"', "'").replace("\n", "\\n")


def drawing_line(name, size, extra=""):
    """A line that a card draws as the drawing `name` (see cards.py), `size` = (width, height) in pt."""
    return "| image=%s width=%d height=%d%s" % ((name,) + tuple(size) + (extra,))


def core_lines(columns_size, busy, watts_size):
    """Under the CPU load line: the CPU core columns, how many CPU cores are busy, and the watts plot
    when there are watts. Nothing before the first reading."""
    if not columns_size or busy is None:
        return []
    text = "%d of %d cores busy (over half the time)" % (cores.busy_count(busy), len(busy))
    return [drawing_line("@cores", columns_size), "%s | size=12 %s" % (text, TEXT)] + (
        [drawing_line("@watts", watts_size)] if watts_size else [])


def fmt_load(value):
    return "%.1f" % value if value < 10 else "%d" % round(value)


def fmt_delay(seconds):
    """The delay for the menu bar, rounded down: every second up to 10 s, then every 5 s, then minutes.
    The coarser steps keep a long freeze from sending SwiftBar a new menu every second."""
    if seconds < 10:
        return "%ds" % seconds
    if seconds < 60:
        return "%ds" % (seconds // 5 * 5)
    return "%dm" % (seconds // 60)


def fmt_gb(value):
    """Disk space rounded down, so the menu bar never shows more than is free: "9.9 GB", "29 GB", "1.9 TB"."""
    if value >= 1000:
        return "%.1f TB" % (math.floor(value / 100) / 10)
    if value < 10:
        return "%.1f GB" % (math.floor(value * 10) / 10)
    return "%d GB" % value


def fmt_seconds(seconds):
    return "%.1f s" % seconds if seconds < 9.95 else "%d s" % round(seconds)


def fmt_rate(mb_per_s):
    return "%.1f MB/s" % mb_per_s if mb_per_s < 10 else "%d MB/s" % round(mb_per_s)


def clean(text):
    return text.replace("|", "¦")  # "|" separates title from parameters in SwiftBar


def pill_text(load, delay, charger_w=None):
    """The menu bar text: the load, the delay once it reaches DELAY_ORANGE_S, and the charger's watts while plugged in."""
    parts = [fmt_load(load)]
    if delay >= DELAY_ORANGE_S:
        parts.append(fmt_delay(delay))
    if charger_w is not None:
        parts.append("%dW" % round(charger_w))
    return " · ".join(parts)


def disk_segment(disk):
    """The menu bar pill's disk part, (text, colour), while free space is under DISK_SHOW_GB; else None."""
    if disk is None or disk[0] >= DISK_SHOW_GB:
        return None
    return fmt_gb(disk[0]), disk_color(disk[0])


def header_line(load, delay, charger_w=None, disk=None):
    """The menu bar item: one pill filled with the delay colour, then `disk` (disk_segment) in its own colour.
    Coloured-dot text if the pill can't be drawn."""
    parts = [(pill_text(load, delay, charger_w), delay_color(delay))] + ([disk] if disk else [])
    try:
        image = pill.render_segments(parts)
    except Exception:  # noqa: BLE001 - the number must show even if the pill cannot be drawn
        image = None
    if image:
        return "| image=%s dropdown=false" % image
    return ":circle.fill: %s | sfcolor=%s dropdown=false" % (" · ".join(text for text, _ in parts), parts[0][1])


def sparkline(samples, key, now, top):
    """Max per time bucket over GRAPH_WINDOW_S, full block = top. Blank = no data (asleep, not yet sampled)."""
    width = GRAPH_WINDOW_S / GRAPH_CHARS
    buckets = [None] * GRAPH_CHARS
    for s in samples:
        v = s.get(key)
        age = now - s["t"]
        if v is None or not 0 <= age < GRAPH_WINDOW_S:
            continue
        i = GRAPH_CHARS - 1 - int(age // width)
        buckets[i] = v if buckets[i] is None else max(buckets[i], v)
    return "".join(" " if b is None else BLOCKS[min(7, round(b / top * 7))] for b in buckets)


def delay_lines(samples, now, delay, timer, probe):
    """Dropdown section for the delay: the figure behind the menu bar colour, and its last 10 minutes."""
    status = "on time" if delay < DELAY_ORANGE_S else "running late" if delay < DELAY_RED_S else "running very late"
    colour = delay_color(delay)
    peak = max([s["delay"] for s in samples if s.get("delay") is not None], default=0.0)
    top = max(DELAY_RED_S, peak)
    lines = ["Delay %s · %s | color=%s size=13%s" % (fmt_seconds(delay), status, colour, tip(DELAY_TIP)),
             "%s | font=Menlo size=12 trim=false color=%s" % (sparkline(samples, "delay", now, top), colour)]
    if max(peak, delay) >= DELAY_ORANGE_S:                    # the breakdown only once a delay was worth a look
        lines.append("Last 10 min · full bar = %s · worst %s · program start %s · timer %s late | size=11 %s" % (
            fmt_seconds(top), fmt_seconds(peak), fmt_seconds(probe), fmt_seconds(timer), MUTED))
    return lines


def mac_watts_shown(watts, battery, mac_w):
    """The Mac's own watts as the dropdown writes them, in the charger card and in the power line alike, so
    that they add up with the charger's: what the charger gives less what charges the battery (plus what
    the battery adds). The SMC's whole-Mac reading (`mac_w`) is taken at another instant than its charger
    reading, up to 9 W apart, so it counts only on battery, or while the battery's flow is unknown."""
    flow = (battery or {}).get("battery_w")
    if watts is None or watts < CHARGER_MIN_W or flow is None:
        return mac_w
    return max(0.0, rounded_watts(watts) - rounded_watts(flow)) if abs(flow) >= PASS_THROUGH_W else watts


def power_flow(watts, battery, mac_w=None):
    """Where the power goes, for the charger card: {"head", "colour", "tip", "segments", "sentence"}, or None
    without any reading. `segments` are the split bar's (label, watts, rgb): what the charger feeds while
    plugged in, what feeds the Mac when the battery helps or runs it alone.

    The battery's own watts (`battery_w`, positive into it) tell the states apart: it refreshes about once a
    minute but is steady. The SMC's charger and whole-Mac watts move every second, yet their difference
    swung between -7 and +9 W in 5 s windows while the battery took a steady 5.7 W (2026-12-06).
    """
    if watts is None and battery is None:
        return None
    battery = battery or {}
    flow, percent = battery.get("battery_w"), battery.get("percent")
    level = "" if percent is None else " · %d%%" % percent
    mac = mac_watts_shown(watts, battery, mac_w)

    def labelled(parts):
        return [("%s %s · %d%%" % (name, fmt_watts(value), share), value, colour)
                for (name, value, colour), share in zip(parts, bars.shares([value for _, value, _ in parts])) if value > 0]

    if watts is None or watts < CHARGER_MIN_W:
        use = mac_w if mac_w is not None else -flow if flow is not None and flow < 0 else None
        return {"head": "On battery" + level, "colour": None, "tip": BATTERY_TIP,
                "segments": [] if use is None else labelled([("Battery", use, BATTERY_GREY)]),
                "sentence": None if use is None else "Mac uses %s: all of it from the battery" % fmt_watts(use)}
    if flow is None:
        return {"head": "Plugged in · charger %s" % fmt_watts(watts), "colour": GREEN, "tip": CHARGER_TIP, "segments": [],
                "sentence": "Waiting for the battery's reading to split it"}
    if flow <= -PASS_THROUGH_W:                       # the charger cannot keep up: the battery adds the rest
        return {"head": "Charger too weak · battery draining" + level, "colour": ORANGE, "tip": CHARGER_TIP,
                "segments": labelled([("Charger", watts, rgb(GREEN)), ("Battery", -flow, rgb(ORANGE))]),
                "sentence": "Mac uses %s: %s from the charger, %s from the battery" % (
                    fmt_watts(mac), fmt_watts(watts), fmt_watts(-flow))}
    if flow >= PASS_THROUGH_W:
        return {"head": "Charging" + ("" if percent is None else " · battery %d%%" % percent), "colour": GREEN, "tip": CHARGER_TIP,
                "segments": labelled([("Mac", mac, MAC_BLUE), ("Battery", flow, rgb(GREEN))]),
                "sentence": "Charger gives %s: %s run the Mac, %s charge the battery" % (fmt_watts(watts), fmt_watts(mac), fmt_watts(flow))
                if mac > 0 else "Charger gives %s: all of it charges the battery" % fmt_watts(watts)}
    full = battery.get("full") or (percent is not None and percent >= 100)
    return {"head": "Plugged in · battery full 100%" if full else "Plugged in · not charging" + ("" if percent is None else " · battery %d%%" % percent),
            "colour": GREEN, "tip": CHARGER_TIP, "segments": labelled([("Mac", mac, MAC_BLUE)]),
            "sentence": "Charger gives %s: all of it runs the Mac" % fmt_watts(watts)}


def power_lines(watts, battery, mac_w=None):
    """The charger card: the state, the split bar (the drawing "@split", from power_flow) and one sentence."""
    flow = power_flow(watts, battery, mac_w)
    if flow is None:
        return ["Charger unavailable | %s%s" % (MUTED, tip(CHARGER_TIP))]
    colour = TEXT if flow["colour"] is None else "color=%s" % flow["colour"]
    lines = ["%s | %s size=13%s" % (flow["head"], colour, tip(flow["tip"]))]
    if flow["segments"]:
        lines.append(drawing_line("@split", (cards.WIDTH - 2 * cards.PAD_X, SPLIT_H)))
    if flow["sentence"]:
        lines.append("%s | size=11 %s" % (flow["sentence"], TEXT))
    return lines


def rgb(colour):
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def timeline_lines(report, watts_now=None, freeze_image=None):
    """The last 48 hours as charts (load by band, delay, each T3 freeze; under it the whole Mac's watts),
    then a submenu of what makes T3 freeze (freeze_card, drawn by the drawing thread as `freeze_image`).

    The charts sit in the dropdown itself, not in a submenu, so that they are visible at once. With the
    watts they share one card and one time axis, and the legend is in the tooltip, so that the dropdown
    still fits the screen of a 13-inch MacBook Air.
    """
    if report is None:
        return ["Last 48 hours · loading… | size=13 %s%s" % (MUTED, tip(TIMELINE_TIP))]
    if "error" in report:
        return ["History unavailable: %s | size=11 %s" % (clean(report["error"]), MUTED)]

    timeline = report["timeline"]
    freezes = [seconds for _, seconds in timeline["freezes"]]
    if freezes:
        caption = "Last 48 hours · T3 froze %d time%s · %d for %d s or more · longest %d s" % (
            len(freezes), "" if len(freezes) == 1 else "s",
            sum(1 for seconds in freezes if seconds >= chart.NOTICE_S), chart.NOTICE_S, round(max(freezes)))
    else:
        caption = "Last 48 hours · T3 did not freeze"
    lines = [
        "%s | size=13 %s%s" % (caption, TEXT, tip(TIMELINE_TIP)),
        # A menu cannot react to where the pointer is on an image, so a click on the chart's card opens the
        # larger charts, with a pointer readout, in a web view.
    ]
    power = power_use_lines(timeline, watts_now)
    if power:
        lines += [drawing_line("@chart-bare", (chart.WIDTH, chart.BARE_HEIGHT), chart_link())] + power
    else:
        lines += [drawing_line("@chart", (chart.WIDTH, chart.HEIGHT), chart_link()),
                  "Bars: highest load per %d min · line above them: delay of %d s or more · ▼ T3 froze %d s or more | size=11 %s" % (
                      timeline["bucket_s"] // 60, DELAY_ORANGE_S, chart.NOTICE_S, MUTED)]

    lines.append("What makes T3 freeze · last %d days | %s%s" % (history.REPORT_DAYS, TEXT, tip(FREEZES_TIP)))
    conditions = report["conditions"]
    if not conditions:
        lines.append("--Collecting data… | size=12 %s" % TEXT)
    elif freeze_image:
        lines.append("--| image=%s width=%d height=%d%s" % (freeze_image + (tip(FREEZES_TIP),)))
    else:
        lines += ["--" + line for line in freeze_card(conditions)[0] if not line.startswith("| image=")]
    lines.append("--Open data folder | href=file://%s/" % history.DATA_DIR.replace(" ", "%20"))
    return lines


def chart_link():
    """The click action of a chart's card: the larger charts with a pointer readout, in a web view."""
    return " href=file://%s webview=true webvieww=%d webviewh=%d" % ((CHART_PAGE.replace(" ", "%20"),) + CHART_PAGE_SIZE)


def power_use_lines(timeline, watts_now):
    """Under the load chart: the whole Mac's watts now, their 48-hour average and peak, and their chart on the
    same time axis. Nothing on a Mac without the reading."""
    recorded = timeline.get("power_mean") is not None
    if watts_now is None and not recorded:
        return []
    parts = ["Power use" + ("" if watts_now is None else " %s now" % fmt_watts(watts_now))]
    if recorded:
        peaks = [w for w in timeline["power_peaks"] + [watts_now] if w is not None]   # the summary is minutes old: now can top it
        parts += ["average %s" % fmt_watts(timeline["power_mean"]), "peak %s" % fmt_watts(max(peaks))]
        if timeline["power_since"] - timeline["start"] > timeline["bucket_s"]:
            since = time.localtime(timeline["power_since"])
            parts.append("since %s %d %s" % (time.strftime("%a", since), since.tm_mday, time.strftime("%b %H:%M", since)))
    else:
        parts.append("nothing recorded yet")
    return ["%s | size=12 %s" % (" · ".join(parts), TEXT), drawing_line("@power", (chart.WIDTH, chart.POWER_HEIGHT))]


def freeze_card(conditions):
    """The card in the "What makes T3 freeze" submenu: (lines for cards.render, rows for bars.rows).

    One row per slow-down with enough time behind it (CONDITION_MIN_HOURS), worst first: a single freeze
    in a few minutes would otherwise top the list. Its bar is the freezes per hour while it lasted, its
    colour how that compares with calm time.
    """
    rows = [dict(row, rate=row["freezes"] / row["hours"] if row["hours"] >= CONDITION_MIN_HOURS else None)
            for row in conditions["rows"]]
    calm_row = next((row for row in rows if row["name"] == history.NO_CONDITION), None)
    calm = calm_row["rate"] if calm_row else None
    rated = sorted((row for row in rows if row["rate"] is not None), key=lambda row: (-row["rate"], -row["hours"]))
    top = max([row["rate"] for row in rated], default=0)

    def colour(row):
        if row is calm_row:
            return GREEN
        if calm:
            ratio = row["rate"] / calm
            return RED if ratio >= 10 else ORANGE if ratio >= 3 else GREEN
        return RED if row["rate"] >= 10 else ORANGE if row["rate"] >= 2 else GREEN

    def label(row):
        if not row["freezes"]:
            return "0 in %s" % fmt_hours(row["hours"])
        return "%d in %s · 1 every %s" % (row["freezes"], fmt_hours(row["hours"]), fmt_hours(row["hours"] / row["freezes"]))

    days, total = history.REPORT_DAYS, conditions.get("freezes", sum(row["freezes"] for row in rows))
    worst = rated[0] if rated and rated[0]["rate"] > 0 else None
    if total:
        lines = ["T3 froze %d time%s in %d days | color=%s size=13%s" % (
            total, "" if total == 1 else "s", days, colour(worst) if worst else GREEN, tip(FREEZES_TIP))]
        if worst is calm_row:
            lines.append("Most often when calm: no slow-down to blame | size=12 %s" % TEXT)
        elif worst and calm:
            ratio = worst["rate"] / calm
            lines.append("Most often with %s: %s as often as when calm | size=12 %s" % (
                lower(worst["name"]), "%.1f×" % ratio if ratio < 9.95 else "%d×" % round(ratio), TEXT))
        elif worst:
            lines.append("Most often with %s · never when calm | size=12 %s" % (lower(worst["name"]), TEXT))
    else:
        lines = ["T3 did not freeze in %d days | color=%s size=13%s" % (days, GREEN, tip(FREEZES_TIP))]
    if rated:
        lines.append(drawing_line("@freezes", (cards.WIDTH - 2 * cards.PAD_X, bars.rows_height(rated))))
    short = ["%s (%s)" % (lower(row["name"]), fmt_hours(row["hours"])) for row in rows if row["rate"] is None and row["hours"] * 60 >= 0.5]
    unseen = [lower(row["name"]) for row in rows if row["rate"] is None and row["hours"] * 60 < 0.5]
    notes = (["not long enough to judge: " + ", ".join(short)] if short else []) + (["not seen: " + ", ".join(unseen)] if unseen else [])
    if notes:
        text = " · ".join(notes)
        lines.append("%s | size=11 %s" % (text[0].upper() + text[1:], MUTED))
    lines.append("A freeze: T3's server stuck for 2 s or more · bar: freezes per hour | size=11 %s" % MUTED)
    return lines, [(row["name"], row["rate"] / top if top else 0, label(row), rgb(colour(row))) for row in rated]


def older(still, wanted):
    """Whether `still` is from an earlier reading than `wanted` (both Monitor copies; None before the first)."""
    return wanted is not None and still.samples[-1]["up"] < wanted.samples[-1]["up"]


def silent_line(name, since):
    """The row under the tabs while the shown Mac does not answer: since when; its last dropdown follows."""
    return "%s has not answered since %s · its last readings below | size=12 color=%s" % (
        name, time.strftime("%H:%M", time.localtime(since)), ORANGE)


def lines_for_peer(lines):
    """The dropdown's lines as another Mac shows them: without the clicks that would act on that Mac
    (Activity Monitor, the data folder)."""
    action = " " + ACTIVITY_MONITOR
    return [line.replace(action, "") for line in lines
            if not line.startswith(("Open Activity Monitor |", "--Open data folder |"))]


def fmt_hours(hours):
    return "%d min" % round(hours * 60) if hours < 1 else "%.1f h" % hours if hours < 9.95 else "%d h" % round(hours)


def lower(name):
    """A row's name inside a sentence: "Delay 1 to 5 s" becomes "delay 1 to 5 s"; RAM and Mac keep their capitals."""
    return name if name.startswith(("RAM", "Mac")) else name[0].lower() + name[1:]


# ---------- the monitor ----------

class Monitor:
    """State shared between the main loop and the helper threads. Each field has one writer; the main
    loop only reads the helpers' fields, so a helper that is stuck costs freshness, never the menu bar."""

    def __init__(self, write=None, probe_command=None, power=None, peer_config=None):
        self.write = write or (lambda data: os.write(1, data))
        self.probe_command = probe_command or PROBE_COMMAND
        self.cores = os.cpu_count() or 1
        self.parent = os.getppid()
        if power is None:
            try:
                power = Power()
            except (OSError, AttributeError, ValueError):
                power = False                              # no charger readings on this Mac
        self.power = power
        self.core_groups = cores.layout(cores.read_levels(), self.cores)   # core types, fastest first
        self.core_types = [group["name"] for group in self.core_groups]
        try:
            self.energy = cores.Energy()
        except (OSError, AttributeError):
            self.energy = None                             # no IOReport: no GPU watts

        # main loop
        self.samples = []                                  # one reading per SAMPLE_S, GRAPH_WINDOW_S deep
        self.lateness = collections.deque(maxlen=64)       # (awake seconds, how late a tick fired)
        self.delay = 0.0                                   # the delay behind the menu bar item's colour
        self.memory = None
        self.heat = None
        self.temp = None                                   # °C at the chip's hottest point; None where the SMC lacks it
        self.battery = None
        self.watt_readings = []                            # charger watts once a tick, averaged by sample()
        self.system_readings = []                          # the whole Mac's watts once a tick, the same way
        self.fans = None                                   # [(rpm, max rpm)]; [] without fans; None unknown
        self.header = None                                 # (text, colour, disk part) of the menu bar item
        self.header_text = None                            # its SwiftBar line
        self.still = None                                  # this monitor as it stood at the latest reading (a copy)
        self.body = None                                   # the dropdown's cards, or before the first ones its plain rows
        self.body_drawn = None                             # the Drawn that body came from
        self.shown_body = None                             # the dropdown SwiftBar has now
        self.sent = None
        self.bytes_out = 0

        # helper threads: the worker (worker_loop) and the drawing thread (draw_loop)
        self.probes = collections.deque(maxlen=64)         # (awake seconds at the end, how long the start took)
        self.probe_started = None
        self.gpu = (None, None)
        self.disk = None                                   # (free GB, total GB) of the startup disk
        self.gpu_w = None                                  # GPU watts between the last two energy readings
        self.cpu_power = None                              # cores.CpuPower, started by run()
        self.energy_reading = None                         # (joules by counter, awake seconds) of the last reading
        self.core_ticks = None
        self.core_busy = None                              # busy percent per logical CPU
        self.drawn = None                                  # Drawn: the dropdown as cards, with this Mac's pill and the tabs
        self.wake = threading.Event()                      # set to have the dropdown drawn now, not at the next turn
        self.freeze_image = None                           # the freeze card as (base64 PNG, width, height)
        self.freeze_key = None                             # (summary time, dark) it was drawn for
        self.processes = []
        self.report = None
        self.menu_windows = (0, 0.0)                       # (count, awake seconds when counted)
        self.rows = queue.Queue()                          # history rows waiting to be written
        self.dark = True                                   # this Mac's appearance, read by the worker

        # other Macs (lib/peers.py), without data/peers.json none of it
        config = peer_config or peers.load_config()
        self.peer_config = config
        self.peer_drawn = None                             # (still, dark, pill, body, summary time) drawn for another Mac
        self.server = peers.Server(config, self.own_pill, self.drawn_for_peer, CHART_PAGE) if config else None
        self.tabs_key = None                               # what drawn.tabs shows

        # the web page (lib/web.py): bound by run(); without it the menu bar item opens the native menu
        self.web = web.Server(self.web_state, self.web_chart_path, before_open=self.wait_for_cards)
        self.web_height = 600                              # pt: the pop-over's, set by the drawing thread
        self.screen_h = web.FALLBACK_SCREEN_H
        self.viewer = peers.Viewer(config, lambda: self.dropdown_open(awake_seconds()), lambda: self.dark, SAMPLE_S,
                                   wants_all=self.web.active) if config else None

    # ----- main loop -----

    def run(self):
        os.makedirs(STATE_DIR, exist_ok=True)
        self.restore()
        signal.signal(signal.SIGTERM, self.stop)
        self.cpu_power = cores.CpuPower(clock=awake_seconds)
        self.cpu_power.start()
        targets = [self.probe_loop, self.writer_loop, self.worker_loop, self.draw_loop, self.window_loop]
        if self.web.bind():
            targets.append(self.web.serve)
        if self.server:
            targets += [self.server.serve, self.viewer.run]
        for target in targets:
            threading.Thread(target=target, daemon=True).start()
        try:
            self.loop()
        finally:
            self.cpu_power.stop()

    def loop(self):
        due = awake_seconds()
        while True:
            now_up = awake_seconds()
            self.lateness.append((now_up, max(0.0, now_up - due)))
            try:
                self.tick(time.time(), now_up)
            except BrokenPipeError:
                raise SystemExit(EXIT_NO_READER)
            if os.getppid() != self.parent:   # the supervisor is gone
                raise SystemExit(EXIT_NO_READER)
            due += TICK_S
            now_up = awake_seconds()
            if due < now_up:                  # fell behind: start counting again from now
                due = now_up
            time.sleep(due - now_up)

    def tick(self, now, now_up):
        if self.power:
            watts = self.power.watts_in()
            if watts is not None:
                self.watt_readings.append(watts)
            system = self.power.system_watts()
            if system is not None:
                self.system_readings.append(system)
        sampled = not self.samples or now_up - self.samples[-1]["up"] >= SAMPLE_S - 0.05
        if sampled:
            self.sample(now, now_up)
        delay = self.delay = worst_delay(self.lateness, self.probes, self.probe_started, now_up, now_up - DELAY_WINDOW_S)
        load = self.samples[-1]["load"]
        charger_w = self.charger_w()
        disk = disk_segment(self.disk)
        header = (pill_text(load, delay, charger_w), delay_color(delay), disk)
        if header != self.header:
            self.header, self.header_text = header, header_line(load, delay, charger_w, disk)
            self.body = None                             # the delay section follows the menu bar item
        if sampled:
            self.still = self.stand_still()
            if self.dropdown_open(now_up):
                self.wake.set()
        drawn = self.drawn                               # one read: the drawing thread replaces it
        if self.body is None or drawn is not self.body_drawn:
            self.body, self.body_drawn = drawn.body if drawn else self.plain_body(now, now_up), drawn
        self.emit(now_up)

    def stand_still(self):
        """A copy of the monitor as it stands, to draw from while the monitor moves on: its
        readings are never changed in place, only replaced."""
        still = copy.copy(self)
        still.still = still.drawn = still.body_drawn = still.peer_drawn = None   # else each copy keeps every earlier one
        return still

    def sample(self, now, now_up):
        """Take a reading, queue its history row and redraw the dropdown."""
        previous = self.samples[-1] if self.samples else None
        load = os.getloadavg()[0]
        memory = memory_stats()
        heat = thermal_state()
        delay = worst_delay(self.lateness, self.probes, self.probe_started, now_up, previous["up"] if previous else now_up - SAMPLE_S)
        watts = sum(self.watt_readings) / len(self.watt_readings) if self.watt_readings else None
        system_w = sum(self.system_readings) / len(self.system_readings) if self.system_readings else None
        self.watt_readings, self.system_readings = [], []
        cpu_w = self.cpu_power.latest() if self.cpu_power else None
        self.battery = self.power.battery() if self.power else None
        mac_w = mac_watts(system_w, watts, self.battery)
        self.fans = self.power.fans() if self.power else None
        self.temp = self.power.chip_temp() if self.power else None
        latest = {"t": round(now, 1), "up": round(now_up, 2), "load": round(load, 2), "delay": round(delay, 2),
                  "gpu": self.gpu[0], "mem": memory["pressure"] if memory else None, "sw": swap_bytes(),
                  "w": None if watts is None else round(watts, 1), "mw": None if mac_w is None else round(mac_w, 1),
                  "cw": None if cpu_w is None else round(cpu_w, 1), "gw": None if self.gpu_w is None else round(self.gpu_w, 2)}
        self.samples = [s for s in self.samples if now - s["t"] <= GRAPH_WINDOW_S] + [latest]
        self.rows.put((now, load, dict(
            gap=now_up - previous["up"] if previous else None,
            mem=memory["pressure"] if memory else None, level=memory["level"] if memory else None,
            swap=swap_rate([previous, latest], float("inf")) if previous else None, heat=heat, delay=delay, power=mac_w)))
        self.memory, self.heat = memory, heat
        self.body = None                             # redrawn by tick()

    def plain_body(self, now, now_up):
        """The dropdown's sections as plain rows, until the first cards are drawn."""
        try:
            return "\n".join(line for line in self.body_lines(now, now_up) if not line.startswith("| image=@")) + "\n"
        except Exception as error:  # noqa: BLE001 - keep the menu bar number whatever happens below it
            return "Monitor error: %s | size=11 %s\n" % (clean(repr(error)), MUTED)

    def draw_cards(self, dark):
        """Draw the latest reading's dropdown as cards (cards.py), with the tabs over it, for the main loop
        and the web page to show. Runs in the drawing thread."""
        self.draw_freeze_card(dark)
        still = self.still
        lines = still.card_lines(dark)
        if lines is not None:
            self.drawn = Drawn(still, still.own_pill(), "\n".join(lines) + "\n", self.draw_tabs(still.own_pill()))

    def draw_peer_cards(self, dark):
        """Draw the dropdown for another Mac that shows it, in that Mac's appearance. Runs in the drawing thread."""
        still = self.still
        lines = still.card_lines(dark, for_peer=True)
        if lines is not None:
            self.peer_drawn = (still, dark, still.own_pill(), "\n".join(lines) + "\n", still.report.get("computed_at") if still.report else None)

    def card_lines(self, dark, for_peer=False):
        """This reading's dropdown as SwiftBar lines with a card per section, or None without the glyph atlas."""
        latest = self.samples[-1]
        lines = self.body_lines(latest["t"], latest["up"])
        return cards.assemble(lines_for_peer(lines) if for_peer else lines, self.drawers(latest["t"]), dark)

    def drawn_for_peer(self, dark):
        """What the server sends another Mac: (pill, body, summary time) of the latest reading, or of the
        one drawn last when the drawing takes too long; None before the first drawing."""
        wanted = self.still
        self.wait_for(lambda: self.peer_drawn and not older(self.peer_drawn[0], wanted) and self.peer_drawn[1] == dark)
        return self.peer_drawn[2:] if self.peer_drawn else None

    def wait_for_cards(self):
        """Wait a moment until the latest reading is drawn, for a page that opens after a while closed."""
        wanted = self.still
        self.wait_for(lambda: self.drawn and not older(self.drawn.still, wanted))

    def wait_for(self, done):
        """Have the dropdown drawn now and wait until `done()`, FRESH_WAIT_S at most. Never on the main loop."""
        self.wake.set()
        give_up = time.monotonic() + FRESH_WAIT_S
        while not done() and time.monotonic() < give_up:
            time.sleep(0.02)

    def draw_freeze_card(self, dark):
        """Draw the freeze card when the summary or the appearance changed. Runs in the drawing thread."""
        report, atlas = self.report, pill.load_atlas()
        if not report or "error" in report or not report.get("conditions") or atlas is None:
            return
        key = (report["computed_at"], dark)
        if key == self.freeze_key:
            return
        lines, rows = freeze_card(report["conditions"])
        self.freeze_image = cards.render(lines, {"@freezes": ((1,), lambda view, dark: bars.rows(view, rows, atlas["note"], dark))}, dark, atlas)
        self.freeze_key = key

    def drawers(self, now):
        """{name: (key, draw(view, dark))} for the drawings in the cards; a key changes when the drawing does."""
        drawers = {}
        if self.power and self.samples:
            latest = self.samples[-1]
            flow = power_flow(latest.get("w"), self.battery, latest.get("mw"))
            if flow and flow["segments"]:
                segments = flow["segments"]
                drawers["@split"] = (tuple(segments), lambda view, dark: bars.split(view, segments))
        disk = self.disk_text()
        if disk:
            rgb = tuple(int(disk[1][i:i + 2], 16) for i in (1, 3, 5))
            drawers["@disk"] = (disk, lambda view, dark: view.text(0, 0, disk[0], rgb))
        groups = self.core_column_groups()
        if groups:
            drawers["@cores"] = ((repr(groups),), lambda view, dark: core_chart.draw_columns(view, groups, dark))
        gpu_group = self.gpu_column_group()
        if gpu_group:
            drawers["@gpu"] = ((repr(gpu_group),), lambda view, dark: core_chart.draw_columns(view, gpu_group, dark, cards.BAR_H))
        points = watts_points(self.samples, now)
        if any(watts is not None for point in points for watts in point[1:]):
            top = core_chart.watts_top(points)
            drawers["@watts"] = ((tuple(points), top), lambda view, dark: core_chart.draw_watts(view, points, top, dark))
        report = self.report
        if report and "error" not in report:
            timeline = report["timeline"]
            drawers["@chart"] = ((report["computed_at"],), lambda view, dark: chart.draw(
                view, timeline, LOAD_GREEN_MAX, LOAD_ORANGE_MAX, DELAY_ORANGE_S, DELAY_RED_S, dark))
            drawers["@chart-bare"] = ((report["computed_at"],), lambda view, dark: chart.draw(
                view, timeline, LOAD_GREEN_MAX, LOAD_ORANGE_MAX, DELAY_ORANGE_S, DELAY_RED_S, dark, axis=False))
            drawers["@power"] = ((report["computed_at"],), lambda view, dark: chart.draw_power(view, timeline, dark))
        return drawers

    def own_pill(self):
        """This Mac's menu bar pill as [(text, colour)] segments: what its tab shows on every Mac."""
        header = self.header
        if header is None:
            return None
        text, colour, disk = header
        return [(text, colour)] + ([disk] if disk else [])

    def draw_tabs(self, own):
        """The tabs' SwiftBar line with `own` as this Mac's pill, drawn again only when what they show
        changed; None without other Macs or the glyph atlas. Runs in the drawing thread."""
        if self.viewer is None:
            return None
        order = peers.tab_order(self.peer_config)
        pills = [(name, parts) for _, name, parts in self.tab_pills(own)]
        selected = [key for key, _ in order].index(self.shown_key())
        key = (tuple((name, tuple(parts)) for name, parts in pills), selected, self.dark)
        if self.drawn and key == self.tabs_key:
            return self.drawn.tabs
        drawn = tabs.draw(pills, selected, self.dark)
        if drawn is None:
            return None
        self.tabs_key = key
        following = order[(selected + 1) % len(order)][0]
        return "| image=%s width=%d height=%d %s" % (drawn + (peers.click(following),))

    def shown_key(self):
        """The selection key of the Mac shown: peers.THIS_MAC, or the peer's index."""
        shown = self.viewer.shown if self.viewer else None
        return peers.THIS_MAC if shown is None else str(self.peer_config["peers"].index(shown))

    def tab_pills(self, own):
        """[(selection key, name, pill)] of every Mac in tab order, `own` this Mac's. A Mac that does not
        answer keeps its last load, in grey."""
        viewer, out = self.viewer, []
        for key, name in peers.tab_order(self.peer_config):
            parts = own if key == peers.THIS_MAC else viewer.pills.get(name)
            if key != peers.THIS_MAC and (parts is None or name in viewer.failing):
                parts = [(parts[0][0] if parts else "·", tabs.SILENT_FILL)]
            out.append((key, name, parts or [("·", tabs.SILENT_FILL)]))
        return out

    def web_state(self):
        """What the web page shows (web.Server): the tabs, the shown Mac, and each Mac's dropdown."""
        drawn = self.drawn                               # one read: its pill and its cards belong together
        own, pill_parts = (drawn.body, drawn.pill) if drawn else (self.body, self.own_pill())
        if self.viewer is None:
            return {"dark": self.dark, "shown": peers.THIS_MAC, "tabs": [], "bodies": {peers.THIS_MAC: own}, "silent": {}}
        viewer, peer_list = self.viewer, self.peer_config["peers"]
        bodies, silent, tab_list = {}, {}, []
        for key, name, parts in self.tab_pills(pill_parts):
            since = None if key == peers.THIS_MAC else viewer.failing.get(name)
            bodies[key] = own if key == peers.THIS_MAC else viewer.bodies.get(peer_list[int(key)]["name"])
            silent[key] = time.strftime("%H:%M", time.localtime(since)) if since is not None else None
            tab_list.append({"key": key, "name": name, "pill": parts, "silent": since is not None})
        return {"dark": self.dark, "shown": self.shown_key(), "tabs": tab_list, "bodies": bodies, "silent": silent}

    def web_chart_path(self, key):
        """A Mac's chart page for the web page, by selection key; None for an unknown key."""
        if key == peers.THIS_MAC:
            return CHART_PAGE
        peer_list = self.peer_config["peers"] if self.peer_config else []
        if key.isdigit() and int(key) < len(peer_list):
            return peers.chart_file(peer_list[int(key)]["name"])
        return None

    def disk_text(self):
        """The disk's part of the RAM card's heading, ("Disk 33 GB free", colour), or None before a reading."""
        return None if self.disk is None else ("Disk %s free" % fmt_gb(self.disk[0]), disk_color(self.disk[0]))

    def disk_heading(self):
        """The drawing line that puts disk_text beside the RAM heading, in the heading's font; [] without it."""
        atlas, text = pill.load_atlas(), self.disk_text()
        if atlas is None or text is None:
            return []
        return [drawing_line("@disk", (math.ceil(cards._width(text[0], atlas["head"]) / cards.SCALE), atlas["head"]["height"] // cards.SCALE), " beside=true")]

    def core_column_groups(self):
        """The CPU columns core_chart draws, one group per core type. None before a reading."""
        busy = self.core_busy
        if busy is None:
            return None
        colors = core_chart.LEVEL_COLORS
        return [{"label": group["name"], "values": [busy[cpu] for cpu in group["cpus"]],
                 "color": colors[min(level, len(colors) - 1)], "width": core_chart.CPU_COLUMN_W, "cluster": group["cluster"]}
                for level, group in enumerate(self.core_groups)]

    def gpu_column_group(self):
        """The GPU's columns, every core at the one figure macOS reports. None without a reading."""
        gpu, gpu_cores = self.gpu
        if gpu is None or not gpu_cores:
            return None
        return [{"label": "", "values": [gpu] * gpu_cores, "color": core_chart.GPU_COLOR,
                 "width": core_chart.GPU_COLUMN_W, "cluster": gpu_cores}]

    def body_lines(self, now, now_up):
        samples, latest = self.samples, self.samples[-1]
        load1, load5, load15 = os.getloadavg()
        load1 = latest["load"]
        lines = []

        fans = fan_line(self.fans)

        # Delay: what the menu bar colour shows
        window = now_up - DELAY_WINDOW_S
        timer = max([seconds for up, seconds in tuple(self.lateness) if up > window], default=0.0)   # a copy: the main loop adds to it meanwhile
        probe = worst_delay((), tuple(self.probes), self.probe_started, now_up, window)
        lines += delay_lines(samples, now, self.delay, timer, probe)

        # CPU load: the menu bar number, then the chip's temperature where the SMC has it and the fans where
        # the Mac has them (one card for the heat: the tabs above took the height of a card of its own)
        lines.append("---")
        peak = max(s["load"] for s in samples)
        top = max(self.cores, peak)
        colour = load_color(load1)
        cpu_w = latest.get("cw")
        lines.append("CPU load %s · %.1f× cores · ≈%d waiting%s | color=%s size=13%s" % (
            fmt_load(load1), load1 / self.cores, max(0, round(load1 - self.cores)), "" if cpu_w is None else " · " + fmt_watts(cpu_w),
            colour, tip(CPU_TIP % (self.cores, self.cores) + ("\n\n" + FANS_TIP if fans else ""))))
        temp = temp_line(self.temp, self.heat)
        if temp:
            lines.append(temp)
        if fans:
            lines.append(fans)
        atlas = pill.load_atlas()
        groups = self.core_column_groups()
        columns = core_chart.columns_size(groups, atlas["small"]) if groups and atlas else None
        has_watts = any(s.get("cw") is not None or s.get("gw") is not None for s in samples)
        lines += core_lines(columns, self.core_busy, core_chart.watts_size(atlas["small"]) if atlas and has_watts else None)
        lines += [
            "%s | font=Menlo size=12 trim=false color=%s" % (sparkline(samples, "load", now, top), colour),
            "Last 10 min · full bar = %s · 5/15 min %s · %s%s | size=11 %s" % (
                "%d cores" % self.cores if top == self.cores else "%s (peak)" % fmt_load(peak),
                fmt_load(load5), fmt_load(load15), "" if not self.core_busy else " · %d%% busy" % round(sum(self.core_busy) / len(self.core_busy)), MUTED),
        ]

        # GPU, under the CPU: its 10 minutes, and beside them its cores at the one figure macOS reports
        lines.append("---")
        gpu, gpu_cores = self.gpu
        readings = [s["gpu"] for s in samples if s.get("gpu") is not None]
        if gpu is None or not readings:
            lines.append("GPU unavailable | %s%s" % (MUTED, tip(GPU_TIP)))
        else:
            gpu_w = latest.get("gw")
            lines.append("GPU %d%% busy%s%s | color=%s size=13%s" % (
                gpu, " · %d cores" % gpu_cores if gpu_cores else "", "" if gpu_w is None else " · " + fmt_watts(gpu_w), gpu_color(gpu),
                tip(GPU_TIP)))
            lines.append("%s | font=Menlo size=12 trim=false color=%s" % (sparkline(samples, "gpu", now, 100), gpu_color(gpu)))
            group = self.gpu_column_group()
            if group and atlas:
                lines.append(drawing_line("@gpu", core_chart.columns_size(group, atlas["small"], cards.BAR_H), " beside=true"))
            lines.append("Last 10 min · full bar = 100%% · peak %d%% · macOS reports the GPU as one figure | size=11 %s" % (max(readings), MUTED))

        lines.append("---")
        lines += timeline_lines(self.report, mac_watts_shown(latest.get("w"), self.battery, latest.get("mw")), self.freeze_image)

        # Charger: the watts after the load in the menu bar
        if self.power:
            lines.append("---")
            lines += power_lines(latest.get("w"), self.battery, latest.get("mw"))

        # RAM
        lines.append("---")
        memory = self.memory
        if memory is None:
            lines += ["RAM pressure unavailable | %s%s" % (MUTED, tip(RAM_TIP))] + self.disk_heading()
        else:
            level_name, level_color = MEMORY_LEVELS.get(memory["level"], ("unknown", ORANGE))
            swapping = swap_rate(samples, SWAP_WINDOW_S)
            lines += [
                "RAM pressure %d%% · %s | color=%s size=13%s" % (memory["pressure"], level_name, level_color, tip(RAM_TIP)),
            ] + self.disk_heading() + [
                "%s | font=Menlo size=12 trim=false color=%s" % (sparkline(samples, "mem", now, 100), level_color),
                "Last 10 min · peak %d%% · swap %.1f GB%s | size=11 %s" % (
                    max(s["mem"] for s in samples if s.get("mem") is not None), memory["swap_used"] / 1e9,
                    "" if swapping is None else " · swapping %s" % fmt_rate(swapping), MUTED),
            ]

        # Heat, where the fan line does not carry it. A Mac without fans (the M3 Air) cools itself by
        # slowing the CPU, which the note says.
        if not fans:
            lines.append("---")
            if self.heat is None:
                lines.append("Heat unavailable | %s%s" % (MUTED, tip(HEAT_TIP)))
            else:
                heat_name, heat_color, heat_effect = HEAT_STATES[self.heat]
                lines.append("Heat: %s%s | color=%s size=13%s" % (heat_name, heat_effect, heat_color, tip(HEAT_TIP)))
                if self.fans == []:
                    lines.append("No fan: macOS slows the CPU at serious or critical | size=11 %s" % MUTED)

        # Top processes
        lines.append("---")
        lines.append("Top CPU (100%% = 1 core) | size=11 %s%s" % (MUTED, tip(TOP_TIP)))
        for name, pct, count in self.processes:
            label = clean(name if count == 1 else "%s ×%d" % (name, count))
            if len(label) > 24:
                label = label[:23] + "…"
            lines.append("%-25s%5d%% | font=Menlo size=12 %s %s" % (label, round(pct), TEXT, ACTIVITY_MONITOR))
        lines.append("Open Activity Monitor | %s" % ACTIVITY_MONITOR)
        return lines

    def emit(self, now_up):
        """Send the menu to SwiftBar if it changed.

        macOS closes an open submenu when the dropdown around it changes while the pointer is inside
        the submenu. So while a submenu is open the dropdown is sent unchanged; only the menu bar
        item, which is not part of the dropdown, keeps moving.
        """
        count, counted_up = self.menu_windows
        submenu_open = count >= 2 and now_up - counted_up <= MENU_WINDOWS_FRESH_S   # the dropdown and a submenu
        body = self.shown_body if submenu_open and self.shown_body else self.dropdown()
        block = (self.header_text + self.web.link(self.web_height) + "\n---\n" + body).encode()
        if block == self.sent:
            return
        self.write(block)
        self.write(STREAM_SEPARATOR)   # a separate small write: a pipe never splits one
        self.sent, self.shown_body = block, body
        self.bytes_out += len(block) + len(STREAM_SEPARATOR)

    def dropdown(self):
        """The dropdown to send: this Mac's, or with other Macs set up, the tabs over this Mac's or the shown
        Mac's; while the shown Mac does not answer, a row says since when above its last dropdown."""
        viewer = self.viewer
        if viewer is None:
            return self.body
        shown, body, failing_since = viewer.shown, viewer.body, viewer.failing_since   # one read each: the viewer writes them
        top = (self.body_drawn and self.body_drawn.tabs or "%s | size=13 %s" % (
            " · ".join(name for _, name in peers.tab_order(self.peer_config)), TEXT)) + "\n"
        if shown is None:
            return top + self.body
        if failing_since is not None:
            top += silent_line(shown["name"], failing_since) + "\n"
        if body is None:
            return top + "Waiting for %s… | size=12 %s\n" % (shown["name"], MUTED)
        return top + body

    def dropdown_open(self, now_up):
        """The native menu or the web page is open."""
        count, counted_up = self.menu_windows
        return (count >= 1 and now_up - counted_up <= MENU_WINDOWS_FRESH_S) or self.web.active()

    def charger_w(self):
        """The charger's watts for the menu bar while it gives power, else None."""
        watts = self.samples[-1].get("w") if self.samples else None
        return None if watts is None or watts < CHARGER_MIN_W else watts

    def header_delay(self, now_up):
        return worst_delay(self.lateness, self.probes, self.probe_started, now_up, now_up - DELAY_WINDOW_S)

    # ----- helper threads -----

    def probe_loop(self):
        """Start a tiny program every PROBE_S and time it. While one is still starting, the main loop
        counts the time it has taken so far, so a start that hangs shows as a growing delay."""
        while True:
            started = awake_seconds()
            self.probe_started = started
            try:
                pid = os.posix_spawn(self.probe_command[0], self.probe_command, {})
                os.waitpid(pid, 0)
                took = awake_seconds() - started
            except OSError:
                took = None
            if took is not None:
                self.probes.append((awake_seconds(), took))
            self.probe_started = None
            time.sleep(max(1.0, PROBE_S - (awake_seconds() - started)))

    def writer_loop(self):
        """Append history rows. Apart from the files, nothing here can block."""
        while True:
            now, load, fields = self.rows.get()
            try:
                history.record(now, load, **fields)
            except OSError:
                pass

    def window_loop(self):
        try:
            windows = MenuWindows()
        except (OSError, AttributeError):
            return
        while True:
            try:
                self.menu_windows = (windows.count(), awake_seconds())
            except (OSError, ValueError):
                pass
            time.sleep(1)

    def worker_loop(self):
        """Everything slow or able to stall: other programs, the summary, the chart, the state file."""
        due = collections.defaultdict(float)
        restart_asked = 0.0

        def every(name, seconds, now_up):
            if now_up >= due[name]:
                due[name] = now_up + seconds
                return True
            return False

        while True:
            now, now_up = time.time(), awake_seconds()
            try:
                # First the chores that start no program, then the ones that can hang on starting one.
                if every("report", REPORT_REFRESH_S, now_up):
                    try:
                        report = history.summary(now)
                    except Exception as error:  # noqa: BLE001 - history is a nice-to-have
                        report = {"error": str(error)}
                    if "error" not in report and (not self.report or self.report.get("computed_at") != report["computed_at"]):
                        save_text(CHART_PAGE, chart.page(report.get("page") or report["timeline"], LOAD_GREEN_MAX, LOAD_ORANGE_MAX, DELAY_ORANGE_S, DELAY_RED_S))
                    self.report = report
                if every("persist", PERSIST_S, now_up):
                    self.save_samples()
                if self.bytes_out > RESTART_AFTER_BYTES and now_up - restart_asked > RESTART_RETRY_S and (
                        self.bytes_out > RESTART_FORCED_BYTES
                        or (self.samples and self.samples[-1]["load"] < RESTART_CALM_LOAD
                            and self.header_delay(now_up) < DELAY_ORANGE_S)):
                    restart_asked = now_up
                    run(["/usr/bin/open", "-g", "swiftbar://refreshplugin?name=%s" % PLUGIN_NAME])
                if every("gpu", GPU_REFRESH_S, now_up):
                    self.gpu = gpu_stats()
                if every("top", TOP_REFRESH_S, now_up):
                    self.processes = top_processes()
                if every("appearance", APPEARANCE_REFRESH_S, now_up):
                    self.dark = dark_appearance()
                if every("screen", SCREEN_REFRESH_S, now_up):
                    self.screen_h = web.screen_height()
            except Exception:  # noqa: BLE001 - a failed chore is retried on its next turn
                pass
            time.sleep(1)

    def draw_loop(self):
        """Draw the dropdown, here and for another Mac that asks, and read what the cards need that comes
        without starting a program. Wakes at once for a new reading while someone looks (`wake`)."""
        cards_drawn = read_at = height_at = float("-inf")
        peer_asks_drawn = 0
        while True:
            now_up = awake_seconds()
            try:
                if now_up - read_at >= SAMPLE_S - 0.5:   # between two samples, so that each finds a new reading
                    read_at = now_up
                    self.disk = disk_space()
                    self.read_energy(now_up)
                    self.read_cores()
                # Drawing the cards costs about 0.2 s and each send about 70 KB, which SwiftBar keeps:
                # for every reading only while someone looks, here or from another Mac.
                if self.still and (self.drawn is None or self.drawn.still is not self.still) and (
                        self.dropdown_open(now_up) or now_up - cards_drawn >= CARDS_CLOSED_S):
                    self.draw_cards(self.dark)
                    cards_drawn = now_up
                elif self.drawn:                         # another Mac's pill, or the Mac chosen, may have changed
                    line = self.draw_tabs(self.drawn.pill)
                    if line is not self.drawn.tabs:
                        self.drawn = self.drawn._replace(tabs=line)
                if self.server and self.still and self.server.asks != peer_asks_drawn:
                    peer_asks_drawn, dark = self.server.asks, self.server.dark
                    if self.peer_drawn is None or self.peer_drawn[0] is not self.still or self.peer_drawn[1] != dark:
                        self.draw_peer_cards(dark)
                if now_up - height_at >= SAMPLE_S:
                    height_at = now_up
                    self.web_height = web.popover_height(self.web_state(), self.screen_h)
            except Exception:  # noqa: BLE001 - a failed drawing is tried again at the next turn
                pass
            self.wake.wait(1)
            self.wake.clear()

    def read_energy(self, now_up):
        """GPU watts since the last reading."""
        if not self.energy:
            return
        joules = self.energy.read()
        if self.energy_reading:
            before, at = self.energy_reading
            watts = cores.watts_between(before, joules, now_up - at)
            self.gpu_w = watts.get("GPU Energy")
        self.energy_reading = (joules, now_up)

    def read_cores(self):
        """Each core's use since the last call."""
        ticks = cores.core_ticks()
        busy = cores.core_busy(self.core_ticks, ticks)
        self.core_ticks = ticks
        if busy is not None:
            self.core_busy = busy

    # ----- restart continuity -----

    def save_samples(self):
        """Keep the last 10 minutes of readings for the next run (restore)."""
        save_text(STATE_FILE, json.dumps({"boot": boot_id(), "samples": self.samples}, separators=(",", ":")))

    def stop(self, *_):
        """SIGTERM: SwiftBar restarts the plugin every so often (RESTART_AFTER_BYTES). Saving first keeps up
        to a minute of readings, which would otherwise leave a hole in the 10-minute graphs."""
        try:
            self.save_samples()
        finally:
            raise SystemExit(0)

    def restore(self):
        """Pick up the last 10 minutes of readings from the previous run, if this is the same boot."""
        try:
            with open(STATE_FILE) as f:
                state = json.load(f)
            now, now_up = time.time(), awake_seconds()
            if state.get("boot") == boot_id():
                self.samples = [s for s in state["samples"]
                                if now - s["t"] <= GRAPH_WINDOW_S and s.get("up") is not None and s["up"] <= now_up
                                and "delay" in s]
        except (OSError, ValueError, KeyError, TypeError):
            self.samples = []
        self.memory, self.heat, self.disk = memory_stats(), thermal_state(), disk_space()


def save_text(path, text):
    tmp = "%s.%d-%d.tmp" % (path, os.getpid(), threading.get_ident())   # the worker and stop() may save at once
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


if __name__ == "__main__":
    Monitor().run()
