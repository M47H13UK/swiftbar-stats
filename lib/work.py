"""What the busy programs are working on, for the dropdown's "CPU and RAM by job" card.

`node ×25` or `java` says nothing about which job it is. Each busy process is named by the app it belongs
to, or by the tool it runs (the script or class in its command line), and by the Git branch of the folder it
works in: its own, or the nearest of its parents' that is in a repository.

The folder of a process comes from libproc, which answers for this user's own processes. A repository in a
folder that macOS guards (Documents, Desktop, Downloads) is opened only when SwiftBar may already read
there: opening it would put a permission question on the screen. Without that permission the branch of a
worktree comes from its folder's name, which T3 makes from the branch.
"""

import collections
import ctypes
import os
import re

BUSY_PCT = 5                 # a process under this share of one core is left out
PARENTS = 12                 # how far up a process's parents its folder is looked for
CWD_FLAVOUR, CWD_SIZE, CWD_PATH_AT, CWD_PATH_LEN = 9, 2352, 152, 1024   # proc_pidinfo's PROC_PIDVNODEPATHINFO
HOME = os.path.expanduser("~")
GUARDED = {"Documents": "kTCCServiceSystemPolicyDocumentsFolder", "Desktop": "kTCCServiceSystemPolicyDesktopFolder",
           "Downloads": "kTCCServiceSystemPolicyDownloadsFolder"}   # folders in HOME, and macOS's name for the permission
FULL_ACCESS = "kTCCServiceSystemPolicyAllFiles"
UTF8 = 0x08000100
MAIN_BRANCHES = ("main", "master")
SIMULATOR = "/CoreSimulator/"
INTERPRETERS = ("node", "python", "python3", "java", "ruby", "bash", "zsh", "sh", "deno", "bun")
# (a pattern found in the command line, what the card calls it); the first that matches wins.
TOOLS = [(re.compile(pattern), name) for pattern, name in (
    (r"\b(vitest|jest)\b", "Tests"), (r"\btsc\b", "Typecheck"), (r"\b(eslint|expo lint|markdownlint\S*)\b", "Lint"),
    (r"\btlc2\b", "Model check"), (r"qemu-system", "Android emulator"), (r"\bgradle", "Android build"),
    (r"\b(xcodebuild|swift-frontend|clang)\b", "iOS build"), (r"\b(export:embed|hermesc|esbuild)\b", "Bundling"),
    (r"\b(metro|expo start)\b|\bexpo/(bin/)?cli\S* start\b", "Metro"), (r"\bmaestro\b", "Phone test"), (r"\bffmpeg\b", "Video"))]
PROGRAMS = {"codex": "Codex", "claude": "Claude"}
UNTOLD = ("index", "main", "cli", "server", "worker", "child", "run")   # script names that say nothing on their own

_libproc = _tcc = None

# One job: what it is, the branch it works in (its project's name on the main branch, None without one), CPU
# percent (100 = one core) and memory in bytes, over all its processes.
Work = collections.namedtuple("Work", "name place percent rss")


def folder_of(pid):
    """The folder a process works in, or None for another user's process."""
    global _libproc
    if _libproc is None:
        _libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
    reply = ctypes.create_string_buffer(CWD_SIZE)
    if _libproc.proc_pidinfo(pid, CWD_FLAVOUR, ctypes.c_uint64(0), reply, CWD_SIZE) != CWD_SIZE:
        return None
    return reply.raw[CWD_PATH_AT:CWD_PATH_AT + CWD_PATH_LEN].split(b"\0")[0].decode(errors="replace") or None


def permitted(service):
    """Whether macOS lets this program use `service`, asked without a question on the screen."""
    global _tcc
    try:
        if _tcc is None:
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            cf.CFStringCreateWithCString.restype = ctypes.c_void_p
            cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
            tcc = ctypes.CDLL("/System/Library/PrivateFrameworks/TCC.framework/TCC")
            tcc.TCCAccessPreflight.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            _tcc = tcc, {name: cf.CFStringCreateWithCString(None, name.encode(), UTF8) for name in [FULL_ACCESS, *GUARDED.values()]}
        tcc, names = _tcc
        return tcc.TCCAccessPreflight(names[service], None) == 0
    except (OSError, AttributeError):
        return False


def may_read(folder, permitted=permitted):
    """Whether `folder` can be opened without macOS asking the user about it."""
    if not folder.startswith(HOME + "/"):
        return not folder.startswith("/Volumes/")
    service = GUARDED.get(folder[len(HOME) + 1:].split("/")[0])
    return service is None or permitted(service) or permitted(FULL_ACCESS)


def place_of(folder, may_read=may_read):
    """The branch of the Git checkout `folder` is in, without its "feature/", or on the main branch the project's
    name; None outside a repository. A worktree's project is the main folder's name."""
    while folder and folder not in ("/", HOME):
        if not may_read(folder):
            return os.path.basename(folder)
        marker = os.path.join(folder, ".git")
        try:
            if os.path.isdir(marker):
                git, project = marker, os.path.basename(folder)
            elif os.path.isfile(marker):
                with open(marker) as f:
                    git = f.read().split("gitdir:", 1)[1].strip()
                project = os.path.basename(git.split("/.git/")[0])
            else:
                folder = os.path.dirname(folder)
                continue
            if not may_read(git):
                # T3 names it after the whole branch, "feature-checkout-flow", and adds a code to a long name
                name = re.sub(r"^(feature|fix|setup|test|design|docs|chore)-|-[0-9a-f]{12,}$", "", os.path.basename(folder))
                return project if re.fullmatch(r"[0-9a-f]{8,}(-\d+)?", name) else name   # a checkout named after a commit
            with open(os.path.join(git, "HEAD")) as f:
                branch = f.read().strip().partition("ref: refs/heads/")[2]
        except (OSError, IndexError, UnicodeDecodeError):
            return None
        return branch.split("/")[-1] if branch and branch not in MAIN_BRANCHES else project
    return None


def tool_name(command):
    """(name, whether it is an app) for a command line: an app by its bundle, else the known tool, else the script or program."""
    if SIMULATOR in command:
        return "iOS Simulator", True
    app = re.search(r"/([^/]+)\.app/Contents/", command)
    words = command.split()
    program = os.path.basename(words[0]) if words else "?"
    if app and program.lower() not in INTERPRETERS and app.group(1) != "Python":
        return app.group(1), True
    if program in PROGRAMS:
        return PROGRAMS[program], False
    for pattern, name in TOOLS:
        if pattern.search(command):
            return name, False
    script = next((word for word in words[1:] if not word.startswith("-") and re.search(r"\.(m?[jt]s|cjs|py|rb|sh|jar)$|\bnode_modules/", word)), None)
    return (script_name(script) if script else program), False


def script_name(path):
    """A script by the package it belongs to, else by its file, with its folder where the file's name says nothing."""
    package = re.search(r".*\bnode_modules/(?:\.bin/)?((?:@[^/]+/)?[^/]+)", path)
    if package:
        return package.group(1)
    folder, name = os.path.split(path)
    return os.path.join(os.path.basename(folder), name) if name.split(".")[0] in UNTOLD else name


def jobs(rows, limit, folder=folder_of, place=place_of):
    """The `limit` busiest jobs as Work, busiest first, from parse_ps() rows. An app has no place: it works for
    every project at once."""
    parent = {pid: up for pid, up, _, _, _ in rows}
    places, totals = {}, {}
    for pid, _, percent, rss, command in rows:
        if percent < BUSY_PCT or command.startswith("("):    # "(node)": already ended
            continue
        name, is_app = tool_name(command)
        found, at = None, pid
        for _ in range(0 if is_app else PARENTS):
            works_in = folder(at) or ""
            if works_in not in places:
                places[works_in] = place(works_in)
            found, at = places[works_in], parent.get(at, 0)
            if found or at <= 1:
                break
        total = totals.setdefault((name, found), [0.0, 0])
        total[0] += percent
        total[1] += rss
    ranked = sorted(totals.items(), key=lambda item: -item[1][0])[:limit]
    return [Work(name, found, percent, rss) for (name, found), (percent, rss) in ranked]


def parse_ps(text):
    """`ps -axo pid=,ppid=,%cpu=,rss=,command=` as (pid, parent pid, percent, rss bytes, command) rows."""
    rows = []
    for line in text.splitlines():
        parts = line.split(None, 4)
        try:
            rows.append((int(parts[0]), int(parts[1]), float(parts[2].replace(",", ".")), int(parts[3]) * 1024, parts[4]))
        except (IndexError, ValueError):
            continue
    return rows
