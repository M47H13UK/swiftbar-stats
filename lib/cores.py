"""Per-core CPU use and CPU and GPU watts for the pressure dropdown.

Core use   = each logical CPU's busy share since the last reading (host_processor_info).
Core types = macOS's performance levels (hw.perflevelN), fastest first: "Super" and "Performance"
             on an M5 Pro, "Performance" and "Efficiency" on an M3 Air.
CPU watts and speed = Apple's own figures from `powermetrics`, which needs root:
             /etc/sudoers.d/swiftbar-powermetrics lets exactly POWERMETRICS run without a password. Without
             that rule, neither is shown.
GPU watts  = IOReport's GPU energy counter, read in-process with no admin rights. macOS reports the GPU's
             use as one figure, never per core.

Checked on the M5 Pro (2026-12-06): IOReport's CPU counters stay frozen for a reader without admin
rights (on the M3 Air too), and the SMC's CPU keys (PHPC and others) read about 65% above powermetrics
(26.2 W against 15.9 W), so neither is used. IOReport's GPU watts matched powermetrics (1.53 against 1.54 W).
"""

import ctypes
import plistlib
import subprocess
import threading
from xml.parsers.expat import ExpatError

UINT32 = 2 ** 32             # the tick counters are 32-bit and wrap
POWERMETRICS = ["/usr/bin/sudo", "-n", "/usr/bin/powermetrics", "--samplers", "cpu_power", "-i", "5000", "-f", "plist"]
CPU_POWER_FRESH_S = 15       # a powermetrics reading older than this is not shown

_LIBSYSTEM = None
_HOST = None


def _libsystem():
    global _LIBSYSTEM, _HOST
    if _LIBSYSTEM is None:
        lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
        lib.mach_host_self.restype = ctypes.c_uint
        lib.host_processor_info.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.POINTER(ctypes.c_uint),
                                            ctypes.POINTER(ctypes.POINTER(ctypes.c_uint)), ctypes.POINTER(ctypes.c_uint)]
        lib.vm_deallocate.argtypes = [ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t]
        _LIBSYSTEM, _HOST = lib, lib.mach_host_self()   # one send right for the whole run
    return _LIBSYSTEM


def _sysctl(name, value):
    size = ctypes.c_size_t(ctypes.sizeof(value))
    if _libsystem().sysctlbyname(name.encode(), ctypes.byref(value), ctypes.byref(size), None, 0) != 0:
        raise OSError(name)
    return value


# ---------- core layout ----------

def read_levels():
    """[(name, logical CPUs, CPUs per cluster)] from performance level 0 (fastest) down, or None."""
    try:
        count = _sysctl("hw.nperflevels", ctypes.c_int()).value
        levels = []
        for level in range(count):
            prefix = "hw.perflevel%d." % level
            name = _sysctl(prefix + "name", ctypes.create_string_buffer(32)).value.decode()
            cpus = _sysctl(prefix + "logicalcpu", ctypes.c_int()).value
            try:
                cluster = _sysctl(prefix + "cpusperl2", ctypes.c_int()).value
            except OSError:
                cluster = cpus
            levels.append((name, cpus, cluster))
        return levels or None
    except (OSError, UnicodeDecodeError):
        return None


def layout(levels, cpu_count):
    """Groups of logical CPU numbers, fastest level first: [{"name", "cpus", "cluster"}].

    Apple silicon numbers its CPUs from the slowest level up (the device trees of the M5 Pro and the
    M3 Air agree: logical CPU 0 is in the slowest cluster). Without levels, one group of every CPU.
    """
    if not levels or sum(cpus for _, cpus, _ in levels) != cpu_count:
        return [{"name": "CPU", "cpus": list(range(cpu_count)), "cluster": cpu_count}]
    groups, first = [], cpu_count
    for name, cpus, cluster in levels:
        first -= cpus
        groups.append({"name": name, "cpus": list(range(first, first + cpus)), "cluster": cluster or cpus})
    return groups


# ---------- core use ----------

def core_ticks():
    """Each logical CPU's cumulative (user, system, idle, nice) ticks, or None."""
    lib = _libsystem()
    count, info, size = ctypes.c_uint(), ctypes.POINTER(ctypes.c_uint)(), ctypes.c_uint()
    if lib.host_processor_info(_HOST, 2, ctypes.byref(count), ctypes.byref(info), ctypes.byref(size)) != 0:  # PROCESSOR_CPU_LOAD_INFO
        return None
    try:
        return [tuple(info[cpu * 4 + field] for field in range(4)) for cpu in range(count.value)]
    finally:
        task = ctypes.c_uint.in_dll(lib, "mach_task_self_").value
        lib.vm_deallocate(task, ctypes.cast(info, ctypes.c_void_p).value, size.value * ctypes.sizeof(ctypes.c_uint))


def core_busy(previous, current):
    """Each core's busy percent between two core_ticks() readings, or None if they don't pair up."""
    if not previous or not current or len(previous) != len(current):
        return None
    busy = []
    for before, after in zip(previous, current):
        user, system, idle, nice = ((b - a) % UINT32 for a, b in zip(before, after))
        total = user + system + idle + nice
        busy.append(round(100 * (user + system + nice) / total) if total else 0)
    return busy


# ---------- watts and speed ----------

def cpu_power_of(sample):
    """(CPU watts, clusters) from one powermetrics plist sample (bytes), or None if it carries no watts. A
    cluster is a group of cores that share one speed: {"mhz" (0 while it rests), "max" (its highest step),
    "idle" (the share of the time it did nothing)}."""
    try:
        processor = plistlib.loads(sample)["processor"]
        clusters = [{"mhz": (cluster.get("freq_hz") or 0) / 1e6, "max": max(state["freq"] for state in cluster["dvfm_states"]),
                     "idle": cluster.get("idle_ratio", 0) + cluster.get("down_ratio", 0)}
                    for cluster in processor.get("clusters", []) if cluster.get("dvfm_states")]
        return processor["cpu_power"] / 1000, clusters
    except (plistlib.InvalidFileException, ExpatError, ValueError, KeyError, TypeError, AttributeError):   # a sample cut short
        return None


class CpuPower:
    """Apple's CPU watts and speed, one reading every 5 s from a powermetrics process this object keeps running.

    The process runs as root through sudo and stops with the monitor: stop() ends it, and if the monitor
    dies first, its next write fails on the closed pipe and it exits.
    """

    def __init__(self, command=POWERMETRICS, clock=None):
        self.command, self.clock = command, clock
        self.reading = None                               # (watts, clusters, clock time)
        self.process = None

    def start(self):
        try:
            self.process = subprocess.Popen(self.command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        pending = b""
        while True:
            chunk = self.process.stdout.read1(65536)
            if not chunk:                                 # the process ended: no sudo rule, or stopped
                return
            pending += chunk
            *samples, pending = pending.split(b"\x00")    # powermetrics ends each plist with a NUL
            for sample in samples:
                reading = cpu_power_of(sample)
                if reading is not None:
                    self.reading = reading + (self.clock(),)

    def latest(self):
        """The newest (watts, clusters), or (None, []) when it is older than CPU_POWER_FRESH_S."""
        reading = self.reading
        if reading is None or self.clock() - reading[2] > CPU_POWER_FRESH_S:
            return None, []
        return reading[:2]

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()


def watts_between(before, after, seconds):
    """{counter name: watts} from two Energy.read() results `seconds` apart. A counter that went back is left out."""
    if not before or not after or seconds <= 0:
        return {}
    return {name: (after[name] - before[name]) / seconds
            for name in after if name in before and after[name] >= before[name]}


class Energy:
    """Cumulative joules from IOReport's "Energy Model" channels, read in-process."""

    UNITS = {"mJ": 1e-3, "uJ": 1e-6, "nJ": 1e-9}
    UTF8 = 0x08000100

    def __init__(self, names=("GPU Energy",)):
        cf = self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        ior = self.ior = ctypes.CDLL("/usr/lib/libIOReport.dylib")
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFDictionaryCreateMutableCopy.restype = ctypes.c_void_p
        cf.CFDictionaryCreateMutableCopy.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        ior.IOReportCopyChannelsInGroup.restype = ctypes.c_void_p
        ior.IOReportCopyChannelsInGroup.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64]
        ior.IOReportCreateSubscription.restype = ctypes.c_void_p
        ior.IOReportCreateSubscription.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint64, ctypes.c_void_p]
        ior.IOReportCreateSamples.restype = ctypes.c_void_p
        ior.IOReportCreateSamples.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        for name in ("IOReportChannelGetChannelName", "IOReportChannelGetUnitLabel"):
            getattr(ior, name).restype = ctypes.c_void_p
            getattr(ior, name).argtypes = [ctypes.c_void_p]
        ior.IOReportSimpleGetIntegerValue.restype = ctypes.c_int64
        ior.IOReportSimpleGetIntegerValue.argtypes = [ctypes.c_void_p, ctypes.c_int32]

        self.key = self._cfstring("IOReportChannels")
        group = self._cfstring("Energy Model")
        channels = ior.IOReportCopyChannelsInGroup(group, None, 0, 0, 0)
        if not channels:
            raise OSError("no IOReport energy channels")
        self.channels = cf.CFDictionaryCreateMutableCopy(None, 0, channels)   # kept: the subscription refers to it
        cf.CFRelease(channels)
        self.subscribed = ctypes.c_void_p()
        self.subscription = ior.IOReportCreateSubscription(None, self.channels, ctypes.byref(self.subscribed), 0, None)
        if not self.subscription:
            raise OSError("no IOReport subscription")
        self.wanted = {}                                      # name -> (position in a sample, joules per unit)
        sample = ior.IOReportCreateSamples(self.subscription, self.subscribed, None)
        try:
            items = cf.CFDictionaryGetValue(sample, self.key)
            for position in range(cf.CFArrayGetCount(items)):
                item = cf.CFArrayGetValueAtIndex(items, position)
                name = self._string(ior.IOReportChannelGetChannelName(item))
                unit = self._string(ior.IOReportChannelGetUnitLabel(item)).strip()
                if name in names and unit in self.UNITS:
                    self.wanted[name] = (position, self.UNITS[unit])
        finally:
            cf.CFRelease(sample)

    def read(self):
        """{channel name: joules} for the wanted channels this Mac has."""
        cf, ior = self.cf, self.ior
        sample = ior.IOReportCreateSamples(self.subscription, self.subscribed, None)
        if not sample:
            return {}
        try:
            items = cf.CFDictionaryGetValue(sample, self.key)
            return {name: ior.IOReportSimpleGetIntegerValue(cf.CFArrayGetValueAtIndex(items, position), 0) * scale
                    for name, (position, scale) in self.wanted.items()}
        finally:
            cf.CFRelease(sample)

    def _cfstring(self, text):
        return self.cf.CFStringCreateWithCString(None, text.encode(), self.UTF8)

    def _string(self, ref):
        if not ref:
            return ""
        buffer = ctypes.create_string_buffer(128)
        return buffer.value.decode() if self.cf.CFStringGetCString(ref, buffer, 128, self.UTF8) else ""
