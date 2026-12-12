#!/usr/bin/python3
# <xbar.title>System Pressure</xbar.title>
# <xbar.desc>CPU load coloured by delay, with RAM pressure, swap, heat, GPU and a 48-hour chart of load, delay and T3 freezes.</xbar.desc>
# <swiftbar.type>streamable</swiftbar.type>
# <swiftbar.useTrailingStreamSeparator>true</swiftbar.useTrailingStreamSeparator>
# <swiftbar.runInBash>false</swiftbar.runInBash>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
"""SwiftBar plugin: keeps lib/pressure_monitor.py running.

SwiftBar starts this script once and reads the menu from its output, which the monitor writes
directly. SwiftBar does not restart a streamable plugin that exits, so this loop restarts the
monitor if it ever dies. lib/supervisor.py keeps one copy of this script running, and starts
SwiftBar again after it crashes.

The file keeps the name it had as a refreshed-every-5-seconds plugin ("5s" no longer means
anything): macOS remembers the menu bar position of the item by this file's path.
"""

import os
import signal
import subprocess
import sys
import time

MONITOR = os.path.expanduser("~/Library/Application Support/SwiftBar/lib/pressure_monitor.py")
sys.path.insert(0, os.path.dirname(MONITOR))
import supervisor  # noqa: E402
NO_READER = 75   # the monitor's exit status when SwiftBar is gone: stop instead of starting it again
RESTART_PAUSE_S = 2

monitor = None


def stop(*_):
    if monitor is not None and monitor.poll() is None:
        monitor.terminate()
    sys.exit(0)


for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(number, stop)

started = time.time()
lock = supervisor.take_over()   # stays open while this copy runs
while True:
    monitor = subprocess.Popen([sys.executable, "-I", MONITOR])
    if monitor.wait() == NO_READER:
        supervisor.relaunch_after_crash(started)
        sys.exit(0)
    time.sleep(RESTART_PAUSE_S)
