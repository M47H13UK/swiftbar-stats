"""Which T3 Code thread uses the CPU, for the "Threads using the CPU" card and its larger view.

T3 Code puts a thread's id in the environment of each agent it starts, as T3CODE_THREAD_ID. Codex runs all its
threads in one process, so there each command Codex runs carries it. What an agent starts inherits the id and
keeps it when its parent ends: a process belongs to the thread in its own environment. macOS hides the
environment of its own programs (/bin/zsh, /bin/sleep), which belong to their nearest parent's thread. Nothing
else of an environment is kept: tokens live there too.

A thread's title and project come from T3's database, opened read only. A helper counts as the thread that
started it, the one in T3's sidebar.

T3 Code opens t3code://threads/<machine id>/<thread id>, starting first when it is closed. The machine id says which
Mac the thread lives on, so a thread of another Mac opens in this Mac's T3 Code too, when the two are linked there.
"""

import collections
import contextlib
import ctypes
import os
import re
import sqlite3
import urllib.parse

import work

DATABASE = os.path.expanduser("~/.t3/userdata/statev2.sqlite")
DATABASE_WAIT_S = 1
MACHINE_FILE = os.path.expanduser("~/.t3/userdata/environment-id")
OPEN_URL = "t3code://threads/"
LINK = re.compile(r"[0-9a-f-]{36}/[A-Za-z0-9._~%-]{1,600}")   # what follows OPEN_URL: two percent-encoded ids
MARK = b"\0T3CODE_THREAD_ID="
CTL_KERN, KERN_PROCARGS2 = 1, 49
ARGUMENTS_MAX = 1 << 20      # bytes a process's arguments and environment take at most (kern.argmax)
HELPERS_DEEP = 8             # a helper of a helper of ... is followed this far up
OTHERS = 3                   # the busiest jobs outside the threads that are kept
THREAD = """SELECT thread.title, project.title, json_extract(thread.payload_json, '$.lineage.relationshipToParent'),
                   json_extract(thread.payload_json, '$.lineage.parentThreadId')
            FROM orchestration_v2_projection_threads AS thread
            LEFT JOIN projection_projects AS project ON project.project_id = thread.project_id
            WHERE thread.thread_id = ?"""

# One thread of T3's sidebar: CPU percent (100 = one core) and memory in bytes over all its processes, the names of
# what it runs, busiest first, and its link (LINK), "" when this Mac's machine id is not known.
Thread = collections.namedtuple("Thread", "title project percent rss runs link", defaults=("",))
# Every thread with a running process, busiest first; the busiest jobs outside them, as work.Work, and the CPU
# percent of everything outside them.
Usage = collections.namedtuple("Usage", "threads others others_percent")

_libc = None
_arguments = None


def thread_id(pid):
    """The thread id in a process's environment, or None: no thread, one of macOS's own programs, another user's."""
    global _libc, _arguments
    if _libc is None:
        _libc, _arguments = ctypes.CDLL("/usr/lib/libSystem.dylib"), ctypes.create_string_buffer(ARGUMENTS_MAX)
    size = ctypes.c_size_t(ARGUMENTS_MAX)
    if _libc.sysctl((ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid), 3, _arguments, ctypes.byref(size), None, 0) != 0:
        return None
    _, found, rest = ctypes.string_at(_arguments, size.value).partition(MARK)
    return rest.partition(b"\0")[0].decode(errors="replace") or None if found else None


def owners(rows, own_id=thread_id):
    """{pid: thread id} of the parse_ps() rows that belong to a thread, by their own environment or a parent's."""
    parent = {pid: up for pid, up, _, _, _ in rows}
    own = {pid: own_id(pid) for pid in parent}
    found = {}
    for pid in parent:
        at = pid
        for _ in range(work.PARENTS):
            if own.get(at):
                found[pid] = own[at]
                break
            at = parent.get(at, 0)
    return found


def sidebar_threads(ids, path=None):
    """{id: (the sidebar thread's id, its title, its project)} from T3's database, without the ids it does not
    know; None when it cannot be read (no T3 Code, or a version that keeps its threads in another way)."""
    try:
        address = "file:%s?mode=ro" % urllib.parse.quote(path or DATABASE)
        with contextlib.closing(sqlite3.connect(address, uri=True, timeout=DATABASE_WAIT_S)) as database:
            found = {thread: _sidebar_thread(database, thread) for thread in ids}
    except sqlite3.Error:
        return None
    return {thread: shown for thread, shown in found.items() if shown}


def _sidebar_thread(database, thread):
    shown = None
    for _ in range(HELPERS_DEEP):
        row = database.execute(THREAD, (thread,)).fetchone()
        if row is None:
            break
        title, project, relation, parent = row
        shown = thread, title or "Untitled thread", project or ""
        if relation != "subagent" or not parent:
            break
        thread = parent
    return shown


def link(thread, path=None):
    """What follows OPEN_URL for a thread of this Mac, or "" when T3's machine id cannot be read."""
    try:
        with open(path or MACHINE_FILE) as f:
            found = "%s/%s" % (f.read().strip(), urllib.parse.quote(thread, safe=""))
    except (OSError, UnicodeDecodeError):
        return ""
    return found if LINK.fullmatch(found) else ""


def usage(rows, own_id=thread_id, lookup=sidebar_threads):
    """Usage from parse_ps() rows, or None without T3 Code or a running process of one of its threads."""
    owner = owners(rows, own_id)
    shown = lookup(set(owner.values())) if owner else None
    if not shown:
        return None
    totals, outside = {}, []
    for row in rows:
        pid, _, percent, rss, command = row
        if command.startswith("("):                        # "(node)": already ended
            continue
        thread = shown.get(owner.get(pid))
        if thread is None:
            outside.append(row)
            continue
        total = totals.setdefault(thread, {"percent": 0.0, "rss": 0, "runs": collections.Counter()})
        total["percent"] += percent
        total["rss"] += rss
        if percent >= work.BUSY_PCT:
            total["runs"][work.tool_name(command)[0]] += percent
    threads = [Thread(title, project, total["percent"], total["rss"], [name for name, _ in total["runs"].most_common()], link(thread))
               for (thread, title, project), total in totals.items()]
    threads.sort(key=lambda thread: (-thread.percent, -thread.rss))
    return Usage(threads, work.jobs(outside, OTHERS), sum(row[2] for row in outside))
