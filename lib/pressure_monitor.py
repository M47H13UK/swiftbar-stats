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
         the history for the 48-hour chart.
Battery = its level, kept in the history, and what it still holds, for the time left at the use of the last 10
         minutes. A part of its own colour in the menu bar pill from BATTERY_ORANGE percent down while it drains.
Cores  = each core's use, the CPU and GPU watts and the cores' speed (lib/cores.py). CPU watts and speed are
         Apple's powermetrics figures, through a sudoers rule for that one command.
Threads, jobs = the T3 Code threads using the CPU (lib/threads.py), and the programs, named by the tool they run
         and the branch they work in (lib/work.py), for a Mac without T3 Code and for the larger view.
Fans, temperature = each fan's speed against its highest, and the chip's hottest reading, where the Mac has them.
Disk   = free space on the startup disk (the APFS container all its volumes share), read by the drawing thread:
         a part of its own colour at the end of the menu bar pill under DISK_SHOW_GB, and beside the RAM
         card's heading.

What the dropdown says from these is in lib/dropdown.py; how a figure is written and coloured, in the menu bar
and the cards alike, in lib/figures.py.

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
import cards  # noqa: E402
import chart  # noqa: E402
import cores  # noqa: E402
import dropdown  # noqa: E402
import peers  # noqa: E402
import pill  # noqa: E402
import pressure_history as history  # noqa: E402
import tabs  # noqa: E402
import threads  # noqa: E402
import web  # noqa: E402
import work  # noqa: E402
from dropdown import CHART_PAGE, GRAPH_WINDOW_S, MUTED, TEXT  # noqa: E402
from figures import (BATTERY_ORANGE, CHARGER_MIN_W, DELAY_ORANGE_S, DELAY_RED_S, DISK_SHOW_GB, ORANGE, battery_color,  # noqa: E402
                     battery_drains, battery_flow, delay_color, disk_color, fmt_delay, fmt_gb, fmt_load, load_limits, mac_watts, swap_rate)

TICK_S = 1               # the main loop's timer; how late it fires is one of the two delay measurements
SAMPLE_S = 5             # readings, history rows and dropdown refreshes
PROBE_S = 5              # how often the probe program is started
PROBE_COMMAND = ["/usr/bin/true"]
DELAY_WINDOW_S = 15      # the menu bar shows the worst delay of this many seconds

GPU_REFRESH_S = 10
JOBS_REFRESH_S = 15
JOBS_TIMEOUT_S = 20      # `ps` answers in 0.2 s, but on an overloaded Mac it can take this long, just when the jobs matter
JOBS_FRESH_S = 120       # an older list of jobs is not shown
JOBS_COMMAND = ["/bin/ps", "-axo", "pid=,ppid=,%cpu=,rss=,command="]
REPORT_REFRESH_S = 5     # history.summary() decides by itself when to recompute
APPEARANCE_REFRESH_S = 60
SCREEN_REFRESH_S = 60    # how often the worker reads the screen's height, for the web pop-over's
PERSIST_S = 60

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
STREAM_SEPARATOR = b"~~~\n"        # SwiftBar shows what came before it (trailing-separator mode)
MENU_WINDOW_LAYER = 101            # kCGPopUpMenuWindowLevel
MENU_WINDOWS_FRESH_S = 3
CARDS_CLOSED_S = 15      # the cards are redrawn for every reading while the dropdown is open, this often while it is closed
PEER_WAIT_S = 1          # a page that opens on another Mac waits this long more for that Mac's dropdown
FRESH_WAIT_S = 0.8       # a page that opens, or another Mac that asks, waits this long for the latest reading's cards

# The dropdown as last drawn: the reading it shows, this Mac's pill, the cards' SwiftBar lines, the tabs' line
# (None without other Macs), and the larger view of what uses the CPU (dropdown.detail).
Drawn = collections.namedtuple("Drawn", "still pill body tabs dark detail", defaults=(True, None))
# What the last `ps` that answered said: work.jobs(), threads.usage(), and when, in awake seconds.
Programs = collections.namedtuple("Programs", "jobs threads up")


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
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout).stdout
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
    return state if 0 <= state <= 3 else None


def gpu_busy():
    """The GPU's use in percent, from its driver's performance statistics; macOS gives one figure for all its cores."""
    found = re.search(r'"Device Utilization %"\s*=\s*(\d+)', run(["/usr/sbin/ioreg", "-r", "-d", "1", "-c", "IOAccelerator"]))
    return int(found.group(1)) if found else None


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
        """The battery's state, or None on a Mac without one. battery_w: watts into the battery, negative while
        it powers the Mac; wh: watt-hours it still holds. Both from figures the battery refreshes about once
        a minute."""
        percent = self.registry("CurrentCapacity") if self.battery_entry else None
        if percent is None:
            return None
        amps, volts = self.registry("Amperage"), self.registry("Voltage")
        held = self.registry("AppleRawCurrentCapacity")    # mAh; inside BatteryData since macOS 27
        if held is None:
            held = self.registry("BatteryData", "AppleRawCurrentCapacity")
        return {"plugged": bool(self.registry("ExternalConnected")), "full": bool(self.registry("FullyCharged")),
                "percent": percent, "rating": self.registry("AdapterDetails", "Watts"),
                "battery_w": amps * volts / 1e6 if amps is not None and volts else None,
                "wh": held * volts / 1e6 if held and volts else None}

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

def worst_delay(lateness, probes, probe_started, now_up, since_up):
    """The largest delay seen after `since_up`: a late timer, a slow probe, or a probe still running."""
    values = [seconds for up, seconds in lateness if up > since_up]
    values += [seconds for up, seconds in probes if up > since_up]
    if probe_started is not None:
        values.append(now_up - probe_started)
    return max(values, default=0.0)


# ---------- formatting ----------

def pill_text(load, delay, charger_w=None):
    """The menu bar text: the load, the delay once it reaches DELAY_ORANGE_S, and the charger's watts while plugged in."""
    parts = [fmt_load(load)]
    if delay >= DELAY_ORANGE_S:
        parts.append(fmt_delay(delay))
    if charger_w is not None:
        parts.append("%dW" % round(charger_w))
    return " · ".join(parts)


def pill_parts(load, delay, charger_w=None, battery=None, samples=(), disk=None):
    """This Mac's menu bar pill as [(text, colour)]: the load in the delay's colour, then, each in its own, the
    battery's level from BATTERY_ORANGE percent down while it drains, and the free disk space under DISK_SHOW_GB."""
    parts = [(pill_text(load, delay, charger_w), delay_color(delay))]
    if battery and battery["percent"] <= BATTERY_ORANGE and battery_drains(battery, samples):
        parts.append(("%d%%" % battery["percent"], battery_color(battery["percent"])))
    if disk and disk[0] < DISK_SHOW_GB:
        parts.append((fmt_gb(disk[0]), disk_color(disk[0])))
    return parts


def header_line(parts):
    """The menu bar item: pill_parts() as one pill, or coloured-dot text if the pill can't be drawn."""
    try:
        image = pill.render_segments(parts)
    except Exception:  # noqa: BLE001 - the number must show even if the pill cannot be drawn
        image = None
    if image:
        return "| image=%s dropdown=false" % image
    return ":circle.fill: %s | sfcolor=%s dropdown=false" % (" · ".join(text for text, _ in parts), parts[0][1])


def older(still, wanted):
    """Whether `still` is from an earlier reading than `wanted` (both Monitor copies; None before the first)."""
    return wanted is not None and still.samples[-1]["up"] < wanted.samples[-1]["up"]


def clock_time(when, now=None):
    """A wall time as "22:05", or "Tue 22:05" when it was not today."""
    at, today = time.localtime(when), time.localtime(now)
    return time.strftime("%H:%M" if at[:3] == today[:3] else "%a %H:%M", at)


def silent_text(name, since, read_at, now=None):
    """What stands above a Mac's last dropdown while it does not answer: since when, and when that dropdown
    was read, which can be long before, as a closed dropdown asks for the pill only."""
    text = "%s has not answered since %s" % (name, clock_time(since, now))
    return text if read_at is None else "%s · readings from %s below" % (text, clock_time(read_at, now))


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
        self.battery = None                                # Power.battery()
        self.clusters = []                                 # the cores' speed, from powermetrics (cores.cpu_power_of)
        self.watt_readings = []                            # charger watts once a tick, averaged by sample()
        self.system_readings = []                          # the whole Mac's watts once a tick, the same way
        self.fans = None                                   # [(rpm, max rpm)]; [] without fans; None unknown
        self.header = None                                 # the menu bar item's pill_parts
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
        self.gpu = None                                    # the GPU's use in percent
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
        self.programs = Programs(None, None, 0.0)
        self.report = None
        self.menu_windows = (0, 0.0)                       # (count, awake seconds when counted)
        self.rows = queue.Queue()                          # history rows waiting to be written
        self.dark = True                                   # this Mac's appearance, read by the worker

        # other Macs (lib/peers.py), without data/peers.json none of it
        config = peer_config or peers.load_config()
        self.peer_config = config
        self.peer_drawn = None                             # Drawn, without tabs, for another Mac that asked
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
        header = pill_parts(load, delay, charger_w, self.battery, self.samples, self.disk)
        if header != self.header:
            self.header, self.header_text = header, header_line(header)
            self.body = None                             # the delay section follows the menu bar item
        if sampled:
            self.still = self.stand_still()
            if self.dropdown_open(now_up):
                self.wake.set()
        drawn = self.drawn                               # one read: the drawing thread replaces it
        if self.body is None or drawn is not self.body_drawn:
            self.body, self.body_drawn = drawn.body if drawn else self.plain_body(), drawn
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
        cpu_w, self.clusters = self.cpu_power.latest() if self.cpu_power else (None, [])
        self.battery = self.power.battery() if self.power else None
        if self.battery:
            self.battery["battery_w"] = battery_flow(self.battery["battery_w"], watts, system_w)
        mac_w = mac_watts(system_w, watts, self.battery)
        self.fans = self.power.fans() if self.power else None
        self.temp = self.power.chip_temp() if self.power else None
        latest = {"t": round(now, 1), "up": round(now_up, 2), "load": round(load, 2), "delay": round(delay, 2),
                  "cpu": round(sum(self.core_busy) / len(self.core_busy), 1) if self.core_busy else None,
                  "gpu": self.gpu, "mem": memory["pressure"] if memory else None, "sw": swap_bytes(),
                  "w": None if watts is None else round(watts, 1), "mw": None if mac_w is None else round(mac_w, 1),
                  "cw": None if cpu_w is None else round(cpu_w, 1), "gw": None if self.gpu_w is None else round(self.gpu_w, 2),
                  "bp": self.battery["percent"] if self.battery else None}
        self.samples = [s for s in self.samples if now - s["t"] <= GRAPH_WINDOW_S] + [latest]
        self.rows.put((now, load, dict(
            gap=now_up - previous["up"] if previous else None,
            mem=memory["pressure"] if memory else None, level=memory["level"] if memory else None,
            swap=swap_rate([previous, latest], float("inf")) if previous else None, heat=heat, delay=delay, power=mac_w, battery=latest["bp"])))
        self.memory, self.heat = memory, heat
        self.body = None                             # redrawn by tick()

    def plain_body(self):
        """The dropdown's sections as plain rows, until the first cards are drawn."""
        try:
            return "\n".join(line for line in dropdown.lines(self.reading()) if not line.startswith("| image=@")) + "\n"
        except Exception as error:  # noqa: BLE001 - keep the menu bar number whatever happens below it
            return "Monitor error: %s | size=11 %s\n" % (dropdown.clean(repr(error)), MUTED)

    def reading(self):
        """What the dropdown shows (lib/dropdown.py), as this monitor, or a copy of it, has it."""
        report, programs = self.report or {}, self.programs
        fresh = self.samples[-1]["up"] - programs.up <= JOBS_FRESH_S
        timeline = report.get("timeline")
        return {"samples": self.samples, "cores": self.cores, "delay": self.delay, "groups": self.core_groups, "busy": self.core_busy,
                "clusters": self.clusters, "temp": self.temp, "fans": self.fans, "heat": self.heat, "memory": self.memory, "disk": self.disk,
                "battery": self.battery, "jobs": programs.jobs if fresh else None, "threads": programs.threads if fresh else None,
                "timeline": history.up_to_now(timeline, self.samples) if timeline else None, "conditions": report.get("conditions"),
                "error": report.get("error"), "freeze_image": self.freeze_image}

    def draw_cards(self, dark):
        """Draw the latest reading's dropdown as cards (cards.py), with the tabs over it, for the main loop
        and the web page to show. Runs in the drawing thread."""
        self.draw_freeze_card(dark)
        still = self.still
        lines = still.card_lines(dark)
        if lines is not None:
            self.drawn = Drawn(still, still.own_pill(), "\n".join(lines) + "\n", self.draw_tabs(still.own_pill()), dark, dropdown.detail(still.reading()))

    def draw_peer_cards(self, dark):
        """Draw the dropdown for another Mac that shows it, in that Mac's appearance. Runs in the drawing thread."""
        still = self.still
        lines = still.card_lines(dark)
        if lines is not None:
            self.peer_drawn = Drawn(still, still.own_pill(), "\n".join(lines) + "\n", None, dark, dropdown.detail(still.reading()))

    def card_lines(self, dark):
        """This reading's dropdown as SwiftBar lines with a card per section, or None without the glyph atlas."""
        if pill.load_atlas() is None:
            return None
        reading = self.reading()
        return cards.assemble(dropdown.lines(reading), dropdown.drawers(reading), dark)

    def drawn_for_peer(self, dark, quick=False):
        """What the server sends another Mac: (pill, body, summary time, larger view) of the latest reading, or of the
        one drawn last when the drawing takes too long. `quick`, for a page that opens there: of the one
        drawn last, for this Mac's own dropdown at most CARDS_CLOSED_S ago, while the latest is drawn. None
        when nothing is drawn from the last peers.OLD_S: the other Mac asks again in a second."""
        wanted = self.still
        if quick:
            self.wake.set()
        if not (quick and self.last_drawn(dark)):
            self.wait_for(lambda: self.last_drawn(dark) and not older(self.last_drawn(dark).still, wanted))
        drawn = self.last_drawn(dark)
        if drawn is None:
            return None
        report = drawn.still.report
        return drawn.pill, "\n".join(dropdown.lines_for_peer(drawn.body.split("\n"))), report.get("computed_at") if report else None, drawn.detail

    def last_drawn(self, dark):
        """The newest cards drawn in that appearance, for here or for another Mac; None without any from the
        last peers.OLD_S."""
        up = lambda drawn: drawn.still.samples[-1]["up"]
        recent = [drawn for drawn in (self.drawn, self.peer_drawn) if drawn and drawn.still and drawn.dark == dark
                  and self.still.samples[-1]["up"] - up(drawn) <= peers.OLD_S]
        return max(recent, key=up, default=None)

    def wait_for_cards(self):
        """Wait a moment for the latest readings, for a page that opens after a while closed: this Mac's
        drawn, and the shown Mac's, asked for at the same time. The page then fills in what is still due."""
        wanted = self.still
        if self.viewer:
            self.viewer.wake.set()
        self.wait_for(lambda: self.drawn and not older(self.drawn.still, wanted))
        if self.viewer:
            self.wait_for(self.viewer.ready, PEER_WAIT_S)

    def wait_for(self, done, wait_s=FRESH_WAIT_S):
        """Have the dropdown drawn now and wait until `done()`, `wait_s` at most. Never on the main loop."""
        self.wake.set()
        give_up = time.monotonic() + wait_s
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
        lines, rows = dropdown.freeze_card(report["conditions"])
        self.freeze_image = cards.render(lines, {"@freezes": ((1,), lambda view, dark: bars.rows(view, rows, atlas["note"], dark))}, dark, atlas)
        self.freeze_key = key

    def own_pill(self):
        """This Mac's menu bar pill as [(text, colour)] segments: what its tab shows on every Mac."""
        return self.header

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
        own, pill_parts, detail = (drawn.body, drawn.pill, drawn.detail) if drawn else (self.body, self.own_pill(), None)
        if self.viewer is None:
            return {"dark": self.dark, "shown": peers.THIS_MAC, "tabs": [], "bodies": {peers.THIS_MAC: own},
                    "details": {peers.THIS_MAC: detail}, "silent": {}, "due": set()}
        viewer = self.viewer
        bodies, details, silent, due, tab_list = {}, {}, {}, set(), []
        for key, name, parts in self.tab_pills(pill_parts):
            since = None if key == peers.THIS_MAC else viewer.failing.get(name)
            bodies[key] = own if key == peers.THIS_MAC else viewer.bodies.get(name)
            details[key] = detail if key == peers.THIS_MAC else viewer.details.get(name)
            silent[key] = silent_text(name, since, viewer.read_at.get(name)) if since is not None else None
            if key != peers.THIS_MAC and viewer.due(name):
                due.add(key)
            tab_list.append({"key": key, "name": name, "pill": parts, "silent": since is not None})
        return {"dark": self.dark, "shown": self.shown_key(), "tabs": tab_list, "bodies": bodies, "details": details, "silent": silent, "due": due}

    def web_chart_path(self, key):
        """A Mac's chart page for the web page, by selection key; None for an unknown key."""
        if key == peers.THIS_MAC:
            return CHART_PAGE
        peer_list = self.peer_config["peers"] if self.peer_config else []
        if key.isdigit() and int(key) < len(peer_list):
            return peers.chart_file(peer_list[int(key)]["name"])
        return None

    def emit(self, now_up):
        """Send the menu to SwiftBar if it changed.

        macOS closes an open submenu when the dropdown around it changes while the pointer is inside
        the submenu. So while a submenu is open the dropdown is sent unchanged; only the menu bar
        item, which is not part of the dropdown, keeps moving.
        """
        count, counted_up = self.menu_windows
        submenu_open = count >= 2 and now_up - counted_up <= MENU_WINDOWS_FRESH_S   # the dropdown and a submenu
        body = self.shown_body if submenu_open and self.shown_body else self.shown_dropdown()
        block = (self.header_text + self.web.link(self.web_height) + "\n---\n" + body).encode()
        if block == self.sent:
            return
        self.write(block)
        self.write(STREAM_SEPARATOR)   # a separate small write: a pipe never splits one
        self.sent, self.shown_body = block, body
        self.bytes_out += len(block) + len(STREAM_SEPARATOR)

    def shown_dropdown(self):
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
            top += "%s | size=12 color=%s\n" % (silent_text(shown["name"], failing_since, viewer.read_at.get(shown["name"])), ORANGE)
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
                        save_text(CHART_PAGE, chart.page(report["page"], self.cores, load_limits(self.cores), (DELAY_ORANGE_S, DELAY_RED_S)))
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
                    self.gpu = gpu_busy()
                if every("jobs", JOBS_REFRESH_S, now_up):
                    listed = run(JOBS_COMMAND, timeout=JOBS_TIMEOUT_S)
                    if listed:                           # else the Mac is too busy to start `ps`: keep the last ones
                        rows = work.parse_ps(listed)
                        self.programs = Programs(work.jobs(rows, dropdown.JOBS_LISTED), threads.usage(rows), awake_seconds())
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
                    if self.peer_drawn is None or self.peer_drawn.still is not self.still or self.peer_drawn.dark != dark:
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
