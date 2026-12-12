"""What the plugin script (Plugins/pressure.5s.py) does besides restarting the monitor.

One copy at a time. SwiftBar 2.1.1 can lose track of the plugin script: when the display wakes and
sleeps again at once, it starts the script and stops it in the same millisecond, and the stop misses
the new copy. That copy keeps running, and SwiftBar keeps reading it into the same unguarded buffer as
every later copy. On 2026-12-11 three copies wrote at once: the menu's images arrived corrupted, then
SwiftBar crashed in that buffer. So a new copy stops the older one before it starts its monitor.

After a crash. SwiftBar 2.1.1 can also crash with one copy (a data race on the plugin's content, its
issue #583, fixed in its source on 2026-11-08 but in no release yet), and nothing starts it again. The
script outlives SwiftBar, so when its monitor finds SwiftBar gone and a SwiftBar crash report appears,
it starts SwiftBar again, at most once per RELAUNCH_GAP_S. A quit leaves no crash report: SwiftBar
stays quit.
"""

import fcntl
import glob
import os
import signal
import subprocess
import time

STATE_DIR = os.path.expanduser("~/Library/Caches/swiftbar-pressure")
LOCK_FILE = os.path.join(STATE_DIR, "supervisor.pid")     # held by the running copy, with its pid in it
RELAUNCH_FILE = os.path.join(STATE_DIR, "relaunched")     # its time: when SwiftBar was last started after a crash
REPORTS = os.path.expanduser("~/Library/Logs/DiagnosticReports")
REPORT_DIRS = (REPORTS, os.path.join(REPORTS, "Retired"))
SCRIPT_NAME = "pressure.5s.py"
STOP_WAIT_S = 3          # for the older copy to exit after SIGTERM, then again after SIGKILL
REPORT_WAIT_S = 30       # macOS took 5 s to write SwiftBar's crash report on 2026-12-11
RELAUNCH_GAP_S = 600     # a SwiftBar that crashes as it starts is not started in a loop


def command_of(pid):
    """The process's command line, or "" once it is gone."""
    try:
        return subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="],
                              capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _try_lock(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def take_over(lock_file=LOCK_FILE, name=SCRIPT_NAME, wait_s=STOP_WAIT_S, commands=command_of, kill=os.kill):
    """Become the one running copy: stop an older copy that still holds the lock, then hold it.

    Returns the lock's file descriptor, which must stay open while this copy runs (a process that
    ends lets go of it). Only a process whose command line names this script is stopped, so a reused
    pid is left alone. Should the lock stay held anyway, this copy runs without it.
    """
    os.makedirs(os.path.dirname(lock_file), exist_ok=True)
    fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o600)
    if not _try_lock(fd):
        try:
            older = int(os.pread(fd, 32, 0).split()[0])
        except (OSError, ValueError, IndexError):
            older = None
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if older and older != os.getpid() and name in commands(older):
                try:
                    kill(older, sig)
                except OSError:
                    pass
            deadline = time.monotonic() + wait_s
            while not _try_lock(fd) and time.monotonic() < deadline:
                time.sleep(0.05)
            if _try_lock(fd):
                break
    os.ftruncate(fd, 0)
    os.pwrite(fd, b"%d\n" % os.getpid(), 0)
    return fd


def crashed_since(since, report_dirs=REPORT_DIRS):
    """True when a SwiftBar crash report was written at or after `since` (epoch seconds)."""
    for folder in report_dirs:
        for path in glob.glob(os.path.join(folder, "SwiftBar-*.ips")):
            try:
                if os.path.getmtime(path) >= since:
                    return True
            except OSError:
                pass
    return False


def swiftbar_running():
    return subprocess.run(["/usr/bin/pgrep", "-x", "SwiftBar"], capture_output=True).returncode == 0


def start_swiftbar():
    """Start SwiftBar without T3 Code's variables (see bin/restart-swiftbar)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("T3CODE_")}
    subprocess.run(["/usr/bin/open", "-g", "-a", "SwiftBar"], env=env, capture_output=True, timeout=30)


def relaunch_after_crash(since, report_dirs=REPORT_DIRS, relaunch_file=RELAUNCH_FILE, wait_s=REPORT_WAIT_S,
                         running=swiftbar_running, start=start_swiftbar, clock=time.time, sleep=time.sleep):
    """SwiftBar stopped reading the monitor. If it crashed after `since` (this copy's start) and has not
    come back, start it again, unless it was already started after a crash within RELAUNCH_GAP_S.
    Returns True when it started SwiftBar."""
    deadline = clock() + wait_s
    while not crashed_since(since, report_dirs):
        if clock() >= deadline:
            return False
        sleep(1)
    if running():
        return False
    try:
        if clock() - os.path.getmtime(relaunch_file) < RELAUNCH_GAP_S:
            return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(relaunch_file), exist_ok=True)
    with open(relaunch_file, "w") as f:
        f.write("%d\n" % clock())
    os.utime(relaunch_file, (clock(), clock()))
    start()
    return True
