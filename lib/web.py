"""The dropdown as a small web page in SwiftBar's pop-over.

A left click on the menu bar item opens this page in SwiftBar's web pop-over; a right click opens the
native menu as before. The page shows the same cards as images. Its tabs switch at once without
closing it, what can be clicked shows a hand pointer and lifts slightly, and a card's explanation
shows only on its ⓘ: none of that is possible in a native macOS menu.

The server listens on 127.0.0.1 only. It answers a request only when the request carries the key made
here (in the menu bar item's link) and names 127.0.0.1 as its host, so a web page in a browser can
neither read it nor click for it. The two pages take the key in their address; the page's own calls
send it in the X-Key header, which a page from anywhere else cannot send here without a preflight this
server never answers. A Mac's chart page, which another Mac wrote, runs sandboxed, so knowing the key
from its address gets it nothing. The larger view of what uses the CPU (dropdown.detail) comes with a Mac's
blocks, as plain rows the page writes as text:
  GET  /?k=…                  the page, with the first state inside it
  GET  /chart?k=…&mac=…       a Mac's larger chart page
  GET  /state?have=…          the tabs, and each Mac's blocks unless `have` says the page holds them
  POST /select?mac=…          show that Mac: touches its selection file, as the menu's tabs do
  POST /act?id=…              run a click of this Mac's dropdown, found by its id
  POST /thread?mac=…&link=…   open a thread of that Mac's larger view in T3 Code here
The port and the key are kept in a file only this user can read, so a page left open keeps working
when the monitor restarts.
"""

import ctypes
import hashlib
import hmac
import http.server
import json
import os
import secrets
import subprocess
import threading
import time
import urllib.parse

import cards
import peers
import threads

HOST = "127.0.0.1"
KEY_FILE = os.path.join(peers.SELECT_DIR, "web.json")
PAGE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_page.html")
OPEN_S = 8                  # the page counts as open this long after its last ask; it asks every POLL_MS
DUE_POLL_MS = 300           # while a Mac's dropdown is on its way
POLL_MS = 1000              # the menu bar's figures stand still for 5 s: the page is at most a second behind them
WIDTH = 520                 # pt: the cards' 500 and a margin either side
TITLE_BAR_H = 32            # pt: SwiftBar's own bar above the page in its pop-over
TABS_H, ROW_H, TEXT_H, PAD_H = 36, 32, 22, 12   # pt of the page's parts (web_page.html), for the pop-over's height
SCREEN_MARGIN = 52          # pt of the screen outside the pop-over: the menu bar, the pop-over's arrow, a gap
HEIGHT_STEP = 20            # pt: the height is rounded up to this, so the menu bar item changes rarely
FALLBACK_SCREEN_H = 900
HANDLER_TIMEOUT_S = 5
PAGE_POLICY = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
               "connect-src 'self'; frame-src 'self'")
CHART_POLICY = "sandbox allow-scripts"   # its own origin-less sandbox: it cannot call this server


# ----- the dropdown's lines as blocks the page draws -----

def action_id(params):
    """A click's id: the same click keeps it when the lines around it change."""
    action = " ".join("%s=%s" % (key, params[key]) for key in cards.ACTION_KEYS if key in params)
    return hashlib.sha1(action.encode()).hexdigest()[:12] if ("bash" in params or "href" in params) else None


def is_chart(params):
    return params.get("webview") == "true" and params.get("href", "").endswith("/chart.html")


def _colour(value, dark):
    """SwiftBar's color=: one colour, or "light,dark"."""
    if not value:
        return None
    options = value.split(",")
    return options[-1] if dark and len(options) > 1 else options[0]


def _tip(params):
    value = params.get("tooltip")
    return value.replace("\\n", "\n") if value else None


def _block(text, params, dark, actions):
    """One line as a block, or None for a line with nothing to show."""
    act = action_id(params)
    chart = is_chart(params)
    if not actions and not chart:
        act = None                                   # another Mac's clicks never run here
    if params.get("image"):
        return {"t": "card", "src": "data:image/png;base64," + params["image"],
                "h": float(params.get("height", 0) or 0), "tip": _tip(params),
                "act": None if chart else act, "chart": chart, "more": params.get("more") == "true"}
    if not text.strip():
        return None
    size = params.get("size")
    return {"t": "text", "text": text, "color": _colour(params.get("color"), dark),
            "size": float(size) if size else 13.0, "tip": _tip(params), "act": None if chart else act, "chart": chart}


def blocks(body, dark, actions):
    """The page's blocks for a dropdown's SwiftBar lines: a card per image line, a row with its submenu
    for a line followed by "--" lines, plain text otherwise. `actions`: this Mac's own dropdown, whose
    clicks the page may run; another Mac's never."""
    out = []
    for line in (body or "").split("\n"):
        if not line.strip() or line.strip() in ("---", peers.STREAM_SEPARATOR):
            continue
        child = line.startswith("--")
        text, params = cards.parse(line[2:] if child else line)
        block = _block(text, params, dark, actions)
        if block is None:
            continue
        if child and out and out[-1]["t"] == "row":
            out[-1]["kids"].append(block)
        elif child and out and out[-1]["t"] == "text":
            row = out.pop()                          # the line before a submenu is its row
            out.append({"t": "row", "text": row["text"], "color": row["color"], "tip": row["tip"], "kids": [block]})
        else:
            out.append(block)
    return out


def find_action(body, wanted):
    """The parameters of the click whose id is `wanted` in `body`, or None."""
    for line in (body or "").split("\n"):
        params = cards.parse(line[2:] if line.startswith("--") else line)[1]
        if action_id(params) == wanted:
            return params
    return None


def run_action(params):
    """Do what SwiftBar does for the click: run its program with its parameters, or open its link."""
    if "bash" in params:
        argv = [params["bash"]] + [params["param%d" % n] for n in range(1, 10) if "param%d" % n in params]
    elif urllib.parse.urlsplit(params.get("href", "")).scheme in ("file", "http", "https"):
        argv = ["/usr/bin/open", params["href"]]
    else:
        return False
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return True


def content_height(view_blocks, with_tabs):
    """The page's height in pt with every row folded."""
    height = PAD_H + (TABS_H if with_tabs else 0)
    for block in view_blocks:
        height += block["h"] if block["t"] == "card" else ROW_H if block["t"] == "row" else TEXT_H
    return height


class _Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("w", ctypes.c_double), ("h", ctypes.c_double)]


def screen_height():
    """The main display's height in pt, where the menu bar and so the pop-over are."""
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayBounds.restype = _Rect
        cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
        height = cg.CGDisplayBounds(cg.CGMainDisplayID()).h
        return height if height > 0 else FALLBACK_SCREEN_H
    except (OSError, AttributeError):
        return FALLBACK_SCREEN_H


def popover_height(state, screen_h):
    """The pop-over's height: the tallest Mac's page and SwiftBar's bar, as tall as the screen allows."""
    with_tabs = bool(state["tabs"])
    tallest = max([content_height(blocks(body, state["dark"], False), with_tabs) for body in state["bodies"].values()] or [0])
    wanted = -(-(tallest + TITLE_BAR_H) // HEIGHT_STEP) * HEIGHT_STEP
    return int(min(wanted, screen_h - SCREEN_MARGIN))


# ----- the server -----

class Server:
    """The page's server. `state()` returns {"dark", "shown", "tabs": [{"key", "name", "pill", "silent"}],
    "bodies": {key: SwiftBar lines or None}, "details": {key: that dropdown's dropdown.detail or None},
    "silent": {key: a sentence or None}, "due": the keys of the Macs whose body is too old to show and asked
    for}; the key "this" is this Mac's.
    `chart_path(key)` is a Mac's chart page, or None. `before_open()` runs before the page is first sent,
    to have the cards show the latest reading."""

    def __init__(self, state, chart_path, key_file=KEY_FILE, clock=time.monotonic, before_open=lambda: None):
        self.state = state
        self.chart_path = chart_path
        self.before_open = before_open
        self.key_file = key_file
        self.clock = clock
        self.key = None
        self.port = None
        self.httpd = None
        self.seen = float("-inf")             # clock() of the page's last ask
        self.lock = threading.Lock()

    def bind(self):
        """Listen on the port used last when it is free, else on one the system picks; False when neither works."""
        saved = self._saved()
        for port in ([saved["port"]] if saved else []) + [0]:
            try:
                self.httpd = http.server.ThreadingHTTPServer((HOST, port), self._handler())
                break
            except OSError:
                continue
        else:
            return False
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.key = saved["key"] if saved and saved["port"] == self.port else secrets.token_urlsafe(24)
        self._save()
        return True

    def serve(self):
        self.httpd.serve_forever()

    def link(self, height):
        """The menu bar item's click: this page in SwiftBar's pop-over."""
        if self.port is None:
            return ""
        return " href=http://%s:%d/?k=%s webview=true webvieww=%d webviewh=%d" % (HOST, self.port, self.key, WIDTH, height)

    def active(self):
        """The page is open: it asked within OPEN_S."""
        return self.clock() - self.seen < OPEN_S

    def _saved(self):
        try:
            with open(self.key_file) as f:
                saved = json.load(f)
            return {"port": int(saved["port"]), "key": str(saved["key"])} if len(str(saved["key"])) >= 24 else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _save(self):
        os.makedirs(os.path.dirname(self.key_file), exist_ok=True)
        tmp = "%s.%d.tmp" % (self.key_file, os.getpid())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"port": self.port, "key": self.key}, f)
        os.replace(tmp, self.key_file)

    def allowed(self, host, given):
        return host == "%s:%d" % (HOST, self.port) and self.key is not None and hmac.compare_digest((given or "").encode(), self.key.encode())

    def snapshot(self, have):
        """The state as the page reads it: each Mac's blocks, left out where the page holds that version."""
        state = self.state()
        views = {}
        for key, body in state["bodies"].items():
            body, detail = (None, None) if key in state["due"] else (body, state["details"].get(key))
            version = hashlib.sha1((body or "").encode() + json.dumps(detail).encode()).hexdigest()[:12]
            view = {"v": version, "silent": state["silent"].get(key), "waiting": body is None}
            if have.get(key) != version:
                view["blocks"], view["detail"] = blocks(body, state["dark"], key == peers.THIS_MAC), detail
            views[key] = view
        return {"dark": state["dark"], "shown": state["shown"], "tabs": state["tabs"], "views": views,
                "poll_ms": DUE_POLL_MS if state["due"] else POLL_MS}

    def page(self):
        with open(PAGE_FILE) as f:
            template = f.read()
        first = json.dumps(self.snapshot({}), separators=(",", ":")).replace("</", "<\\/")
        return template.replace("/*STATE*/null", first)

    def act(self, wanted):
        params = find_action(self.state()["bodies"].get(peers.THIS_MAC), wanted)
        return params is not None and not is_chart(params) and run_action(params)

    def open_thread(self, key, link):
        """Open a thread in this Mac's T3 Code: only one that Mac's larger view lists, only by this fixed command."""
        listed = {row["link"] for section in self.state()["details"].get(key) or [] for row in section["rows"]}
        return bool(link) and link in listed and run_action({"bash": "/usr/bin/open", "param1": threads.OPEN_URL + link})

    def select(self, key):
        if key not in {tab["key"] for tab in self.state()["tabs"]}:
            return False
        path = peers.select_file(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a"):
            os.utime(path)
        return True

    def _handler(self):
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = HANDLER_TIMEOUT_S

            def handle_one(self, method):
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query)
                one = lambda name: (query.get(name) or [""])[0]
                navigation = method == "GET" and url.path in ("/", "/chart")
                if not server.allowed(self.headers.get("Host"), one("k") if navigation else self.headers.get("X-Key")):
                    return self.reply(403)
                server.seen = server.clock()
                if method == "GET" and url.path == "/":
                    server.before_open()
                    return self.reply(200, server.page().encode(), "text/html; charset=utf-8", policy=PAGE_POLICY)
                if method == "GET" and url.path == "/state":
                    have = dict(part.split(":", 1) for part in one("have").split(",") if ":" in part)
                    return self.reply(200, json.dumps(server.snapshot(have), separators=(",", ":")).encode(), "application/json")
                if method == "GET" and url.path == "/chart":
                    path = server.chart_path(one("mac"))
                    try:
                        with open(path, "rb") as f:
                            return self.reply(200, f.read(), "text/html; charset=utf-8", policy=CHART_POLICY)
                    except (OSError, TypeError):
                        return self.reply(404)
                if method == "POST" and url.path == "/select":
                    return self.reply(204 if server.select(one("mac")) else 404)
                if method == "POST" and url.path == "/act":
                    return self.reply(204 if server.act(one("id")) else 404)
                if method == "POST" and url.path == "/thread":
                    return self.reply(204 if server.open_thread(one("mac"), one("link")) else 404)
                return self.reply(404)

            def do_GET(self):
                self.handle_one("GET")

            def do_POST(self):
                self.handle_one("POST")

            def reply(self, status, body=b"", kind="text/plain", policy=None):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if policy:
                    self.send_header("Content-Security-Policy", policy)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):   # stderr goes to SwiftBar: nothing is written there
                pass

        return Handler
