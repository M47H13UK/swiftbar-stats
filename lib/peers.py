"""The other Macs' dropdowns, over Tailscale.

Each Mac's monitor answers on its own Tailscale address (100.x.y.z), never on the Wi-Fi:
  GET /pill              its menu bar pill, as (text, colour) segments
  GET /dropdown?dark=1   its pill, and its dropdown of the latest reading, in the asker's appearance;
                         with &quick=1 as drawn already, up to 15 s ago, to open at once
  GET /chart             its larger 48-hour chart page
With the dropdown comes the larger view of what uses the CPU (dropdown.detail), as plain rows.
A request is answered only when it comes from a Mac in the settings and carries the shared token.
Each ask for the dropdown makes the answering Mac draw its latest reading, so it draws only as often as
it is asked, and the pill in the answer comes from the same reading as the dropdown.

The menu bar number stays this Mac's. The dropdown starts with tabs, one per Mac, each with that Mac's
pill (tabs.py); a click on them touches the next Mac's selection file, and the Mac whose file was
touched last is shown. While the dropdown is closed, this Mac asks each other Mac for its pill only,
every CLOSED_POLL_S: a pill is 0.1 KB, a dropdown 60 to 90 KB. When the dropdown opens it asks the shown
Mac for its dropdown at once, as drawn already, a second later for the latest, then every open_poll_s; while the web page is open (web.py) it asks every
Mac for its dropdown, so its tabs switch at once. A dropdown read more than OLD_S ago is never shown as
if it were current: the page says it is waiting, or since when that Mac has not answered.

Settings: data/peers.json, kept out of git, written by bin/remote-setup:
  {"name": "MacBook Pro", "address": "100.x.y.z", "port": 7655, "token": "...",
   "peers": [{"name": "MacBook Air", "address": "100.x.y.z"}]}
"""

import hmac
import http.server
import ipaddress
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import threads

CONFIG_FILE = os.path.expanduser("~/Library/Application Support/SwiftBar/data/peers.json")
PEERS_DIR = os.path.expanduser("~/Library/Application Support/SwiftBar/data/peers")
SELECT_DIR = os.path.expanduser("~/Library/Caches/swiftbar-pressure")   # no space: SwiftBar passes a click's path as is
DEFAULT_PORT = 7655
TAILSCALE_RANGE = ipaddress.ip_network("100.64.0.0/10")
BIND_RETRY_S = 30         # Tailscale can come up after the monitor: try the address again this often
CLOSED_POLL_S = 30        # while this Mac's dropdown is closed, ask the other Macs this often
FIRST_POLL_S = 1          # until a dropdown someone looks at arrives, ask this often
OLD_S = 30                # a dropdown read longer ago than this is not current
CHART_POLL_S = 60         # fetch the shown Mac's chart page at most this often
TIMEOUT_S = 3
HANDLER_TIMEOUT_S = 5
THIS_MAC = "this"         # the selection key of this Mac's own dropdown
CHART_HREF = re.compile(r"href=file://\S*/chart\.html")
COMMAND = re.compile(r"\b(bash|shell)=")
STREAM_SEPARATOR = "~~~"  # SwiftBar's end of one menu in the stream: never let a peer's text end ours

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # a system proxy must never see a tailnet request


def load_config(path=None):
    """The settings, or None when the file is missing or unusable: the monitor then runs as before."""
    try:
        with open(path or CONFIG_FILE) as f:
            config = json.load(f)
        peers = [{"name": str(peer["name"]), "address": str(ipaddress.ip_address(peer["address"]))}
                 for peer in config.get("peers", [])]
        if not peers or not config["token"]:
            return None
        return {"name": str(config["name"]), "address": str(ipaddress.ip_address(config["address"])),
                "port": int(config.get("port", DEFAULT_PORT)), "token": str(config["token"]), "peers": peers}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "mac"


def chart_file(peer_name):
    return os.path.join(PEERS_DIR, slug(peer_name), "chart.html")


def select_file(key):
    return os.path.join(SELECT_DIR, "show-%s" % key)


def click(key):
    """The SwiftBar click that shows a Mac: it touches that Mac's selection file (Viewer.selected)."""
    return "bash=/usr/bin/touch param1=%s terminal=false" % select_file(key)


def tab_order(config):
    """[(selection key, name)] of every Mac, this one included, by name: each Mac's tab sits in the same
    place on every Mac."""
    macs = [(THIS_MAC, config["name"])] + [(str(index), peer["name"]) for index, peer in enumerate(config["peers"])]
    return sorted(macs, key=lambda mac: mac[1].lower())


def for_viewer(body, peer_chart):
    """A peer's dropdown as this Mac shows it: a click on its chart opens the copy of its chart page here,
    and no line of it can run a command here or end the menu early."""
    lines = [line for line in body.split("\n") if not COMMAND.search(line) and line.strip() != STREAM_SEPARATOR]
    return CHART_HREF.sub("href=file://" + peer_chart.replace(" ", "%20"), "\n".join(lines))


def pill_parts(value):
    """A peer's pill as [(text, "#rrggbb")], or None when it is not one."""
    try:
        parts = [(str(text), str(colour)) for text, colour in value]
    except (TypeError, ValueError):
        return None
    ok = parts and all(re.fullmatch(r"#[0-9a-fA-F]{6}", colour) and len(text) <= 24 for text, colour in parts)
    return parts if ok else None


def detail_rows(value):
    """A peer's larger view of what uses the CPU (dropdown.detail) as plain text and numbers, or None when it is
    not one, as from a Mac that does not send it yet."""
    try:
        return [{"title": str(section["title"]), "side": str(section["side"]), "under": bool(section["under"]), "rows": [
            {"name": str(row["name"]), "note": str(row["note"]), "share": float(row["share"]), "figures": str(row["figures"]),
             "outside": bool(row["outside"]), "link": thread_link(row.get("link"))} for row in section["rows"]]} for section in value] or None
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def thread_link(value):
    """A peer's link to one of its threads, or "" when it is not one: this Mac hands it to T3 Code."""
    return value if isinstance(value, str) and threads.LINK.fullmatch(value) else ""


# ----- the answering side -----

class Server:
    """Answers the other Macs on this Mac's Tailscale address. `pill()` returns this Mac's menu bar pill as
    [(text, colour)]; `dropdown(dark, quick)` returns (the pill, the dropdown, its summary time, its larger view) of one
    reading, or None when nothing recent is drawn; `quick`: as drawn already. `asks` counts the asks for the dropdown: the monitor draws it when it
    changes, in `dark`, the appearance last asked for. `chart_path` is its chart page."""

    def __init__(self, config, pill, dropdown, chart_path, allow_any_address=False):
        self.config = config
        self.pill = pill
        self.dropdown = dropdown
        self.chart_path = chart_path
        self.allowed = {peer["address"] for peer in config["peers"]}
        self.allow_any_address = allow_any_address   # for the tests, on 127.0.0.1
        self.asks = 0
        self.dark = True
        self.httpd = None

    def bind(self):
        """Open the listener; False while the address is not this Mac's yet (Tailscale still starting)."""
        address = ipaddress.ip_address(self.config["address"])
        if address not in TAILSCALE_RANGE and not self.allow_any_address:
            raise ValueError("not a Tailscale address: %s" % address)   # never listen on the Wi-Fi
        try:
            self.httpd = http.server.ThreadingHTTPServer((str(address), self.config["port"]), self._handler())
        except OSError:
            return False
        self.httpd.daemon_threads = True
        return True

    def serve(self):
        """Run in its own thread: bind once the address exists, then answer."""
        while not self.bind():
            time.sleep(BIND_RETRY_S)
        self.httpd.serve_forever()

    def authorised(self, client, header):
        expected = ("Bearer " + self.config["token"]).encode()
        return client in self.allowed and hmac.compare_digest((header or "").encode(), expected)

    def _handler(self):
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = HANDLER_TIMEOUT_S

            def do_GET(self):
                if not server.authorised(self.client_address[0], self.headers.get("Authorization")):
                    return self.reply(403)
                url = urllib.parse.urlsplit(self.path)
                if url.path == "/pill":
                    return self.json({"name": server.config["name"], "pill": server.pill()})
                if url.path == "/dropdown":
                    query = urllib.parse.parse_qs(url.query)
                    server.dark = query.get("dark", ["1"])[0] != "0"
                    server.asks += 1
                    drawn = server.dropdown(server.dark, "quick" in query)
                    if drawn is None:
                        return self.reply(503)
                    return self.json({"name": server.config["name"], "pill": drawn[0], "body": drawn[1], "chart_at": drawn[2], "detail": drawn[3]})
                if url.path == "/chart":
                    try:
                        with open(server.chart_path, "rb") as f:
                            return self.reply(200, f.read(), "text/html; charset=utf-8")
                    except OSError:
                        return self.reply(404)
                return self.reply(404)

            def json(self, answer):
                self.reply(200, json.dumps(answer).encode(), "application/json")

            def reply(self, status, body=b"", kind="text/plain"):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):   # stderr goes to SwiftBar: nothing is written there
                pass

        return Handler


# ----- the viewing side -----

class Viewer:
    """Which Mac the dropdown shows, the shown Mac's latest dropdown and every other Mac's pill. Runs in its
    own thread; the main loop and the drawing thread only read `shown`, `body`, `pills` and `failing`."""

    def __init__(self, config, dropdown_open, dark, open_poll_s, clock=time.time, fetch=None, wants_all=None):
        self.config = config
        self.dropdown_open = dropdown_open     # () -> bool: this Mac's dropdown is open
        self.dark = dark                       # () -> bool: this Mac's appearance
        self.open_poll_s = open_poll_s
        self.clock = clock
        self.fetch = fetch or self._fetch      # (peer, path) -> bytes
        self.wants_all = wants_all or (lambda: False)   # () -> bool: ask every Mac for its dropdown (the web page is open)
        self.shown = None                      # the peer shown, or None for this Mac
        self.body = None                       # its dropdown, rewritten for this Mac
        self.bodies = {}                       # peer name -> its last dropdown, rewritten for this Mac
        self.details = {}                      # peer name -> that dropdown's larger view (detail_rows), or None
        self.read_at = {}                      # peer name -> wall time of the ask that brought its last dropdown
        self.pills = {}                        # peer name -> its last pill
        self.failing = {}                      # peer name -> wall time of its first failed ask since its last answer
        self.asked_at = float("-inf")
        self.was_open = False
        self.opening = False                   # the last ask was the one at the opening, for what was drawn already
        self.wake = threading.Event()          # set to ask now, not at the next turn
        self.charts = {}                       # peer name -> (summary time, wall time) of its chart page fetched last

    @property
    def failing_since(self):
        """When the shown Mac stopped answering, or None."""
        return self.failing.get(self.shown["name"]) if self.shown else None

    def due(self, name):
        """A Mac that answers, whose dropdown here is missing or no longer current."""
        return name not in self.failing and self.clock() - self.read_at.get(name, float("-inf")) > OLD_S

    def ready(self):
        """The shown Mac's dropdown is as recent as it gets while someone looks, or that Mac does not answer."""
        name = self.shown["name"] if self.shown else None
        return name is None or name in self.failing or self.clock() - self.read_at.get(name, float("-inf")) <= self.open_poll_s + 1

    def run(self):
        while True:
            try:
                self.step()
            except Exception:  # noqa: BLE001 - a failed ask is retried on the next turn
                pass
            self.wake.wait(1)
            self.wake.clear()

    def step(self):
        shown = self.selected()
        chosen = shown != self.shown
        if chosen:                               # its last dropdown shows until the new one comes
            self.shown, self.body, self.asked_at = shown, self.bodies.get(shown["name"]) if shown else None, float("-inf")
        now, is_open = self.clock(), self.dropdown_open()
        opened, self.was_open = is_open and not self.was_open, is_open
        everything = self.wants_all()
        whole = [peer for peer in self.config["peers"] if (is_open and (peer == shown or everything))
                 or (peer == shown and chosen)           # the native menu closes at a click on its tabs
                 or peer["name"] not in self.bodies]     # once after a start: the pop-over's height fits every Mac
        waiting = any(self.due(peer["name"]) for peer in whole)
        interval = FIRST_POLL_S if waiting or self.opening else self.open_poll_s if is_open else CLOSED_POLL_S
        if now - self.asked_at < interval and not opened:
            return
        self.asked_at, self.opening = now, opened
        for peer in sorted(self.config["peers"], key=lambda peer: peer != shown):   # the shown Mac first
            self.ask(peer, peer in whole, now, quick=opened)

    def ask(self, peer, whole, now, quick=False):
        """Ask one Mac for its pill, and with `whole` for its dropdown too, `quick` as drawn already."""
        name = peer["name"]
        try:
            if whole:
                answer = json.loads(self.fetch(peer, "/dropdown?dark=%d%s" % (1 if self.dark() else 0, "&quick=1" if quick else "")))
                body = for_viewer(answer["body"], chart_file(name))
            else:
                answer, body = json.loads(self.fetch(peer, "/pill")), None
            parts = pill_parts(answer.get("pill"))
            if parts:
                self.pills[name] = parts
            if body is not None:                 # right after its pill: they show the same reading
                self.bodies[name], self.details[name], self.read_at[name] = body, detail_rows(answer.get("detail")), now
                if peer == self.shown:
                    self.body = body
                self.save_chart(peer, answer.get("chart_at"), now)
            self.failing.pop(name, None)
        except urllib.error.HTTPError as error:
            if error.code != 503:                # 503: it is drawing its first dropdown
                self.failing.setdefault(name, now)
        except (OSError, ValueError, KeyError, TypeError):
            self.failing.setdefault(name, now)

    def save_chart(self, peer, chart_at, now):
        """Keep a copy of a Mac's chart page for its chart's click: again when its summary changed, at most
        every CHART_POLL_S."""
        last = self.charts.get(peer["name"])
        if last and (last[0] == chart_at or now - last[1] < CHART_POLL_S):
            return
        page = self.fetch(peer, "/chart")
        path = chart_file(peer["name"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "wb") as f:
            f.write(page)
        os.replace(tmp, path)
        self.charts[peer["name"]] = (chart_at, now)

    def selected(self):
        """The peer whose selection file was touched last, or None for this Mac."""
        choices = [(THIS_MAC, None)] + [(str(index), peer) for index, peer in enumerate(self.config["peers"])]
        newest, choice = float("-inf"), None
        for key, peer in choices:
            try:
                touched = os.stat(select_file(key)).st_mtime
            except OSError:
                continue
            if touched > newest:
                newest, choice = touched, peer
        return choice

    def _fetch(self, peer, path):
        request = urllib.request.Request("http://%s:%d%s" % (peer["address"], self.config["port"], path),
                                         headers={"Authorization": "Bearer " + self.config["token"]})
        with _NO_PROXY.open(request, timeout=TIMEOUT_S) as response:
            return response.read()
