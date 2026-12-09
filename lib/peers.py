"""The other Macs' dropdowns, over Tailscale.

Each Mac's monitor answers on its own Tailscale address (100.x.y.z), never on the Wi-Fi:
  GET /dropdown?dark=1&switch=card   its dropdown as last drawn for a viewer, in the asker's appearance
                                     and with the asker's switch style
  GET /chart             its larger 48-hour chart page
A request is answered only when it comes from a Mac in the settings and carries the shared token.
Each ask makes the answering Mac draw its dropdown again for the next one, at most every few seconds,
so it draws only as often as it is asked.

The menu bar number stays this Mac's; a row at the top of the dropdown switches it to another Mac
(pressure_monitor.switch_lines). A click on that row touches a selection file, and the Mac whose
file was touched last is shown. While another Mac is shown, this one asks it for its dropdown every
open_poll_s while the dropdown is open, at once when it opens, and every CLOSED_POLL_S while it is
closed; while this Mac's own is shown, it asks nothing.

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
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG_FILE = os.path.expanduser("~/Library/Application Support/SwiftBar/data/peers.json")
PEERS_DIR = os.path.expanduser("~/Library/Application Support/SwiftBar/data/peers")
SELECT_DIR = os.path.expanduser("~/Library/Caches/swiftbar-pressure")   # no space: SwiftBar passes a click's path as is
DEFAULT_PORT = 7655
TAILSCALE_RANGE = ipaddress.ip_network("100.64.0.0/10")
BIND_RETRY_S = 30         # Tailscale can come up after the monitor: try the address again this often
CLOSED_POLL_S = 30        # while this Mac's dropdown is closed, ask the shown Mac this often
FIRST_POLL_S = 1          # until the shown Mac's first dropdown arrives, ask this often
CHART_POLL_S = 60         # fetch the shown Mac's chart page at most this often
TIMEOUT_S = 3
HANDLER_TIMEOUT_S = 5
THIS_MAC = "this"         # the selection key of this Mac's own dropdown
BACK_CLICK = "href=peers:back"   # in a drawing for another Mac: where that Mac puts its own click back to itself
SWITCH_STYLES = ("card", "row")  # the switch beside the delay card's heading, or a row at the top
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
        switch = config.get("switch", SWITCH_STYLES[0])
        if switch not in SWITCH_STYLES:
            return None
        return {"name": str(config["name"]), "address": str(ipaddress.ip_address(config["address"])),
                "port": int(config.get("port", DEFAULT_PORT)), "token": str(config["token"]), "peers": peers,
                "switch": switch}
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


def for_viewer(body, peer_chart):
    """A peer's dropdown as this Mac shows it: a click on its chart opens the copy of its chart page here,
    its switch's click comes back to this Mac, and no other line of it can run a command here or end the
    menu early."""
    lines = [line for line in body.split("\n") if not COMMAND.search(line) and line.strip() != STREAM_SEPARATOR]
    body = CHART_HREF.sub("href=file://" + peer_chart.replace(" ", "%20"), "\n".join(lines))
    return body.replace(BACK_CLICK, click(THIS_MAC))


# ----- the answering side -----

class Server:
    """Answers the other Macs on this Mac's Tailscale address. `dropdown()` returns (this Mac's dropdown as
    last drawn for a viewer, its summary time), or None before the first drawing. `asks` counts the asks:
    the monitor draws again when it changes, in `dark`, the appearance last asked for, with a switch back
    to `asker` in its delay card when its `switch` style is "card". `chart_path` is its chart page."""

    def __init__(self, config, dropdown, chart_path, allow_any_address=False):
        self.config = config
        self.dropdown = dropdown
        self.chart_path = chart_path
        self.allowed = {peer["address"] for peer in config["peers"]}
        self.allow_any_address = allow_any_address   # for the tests, on 127.0.0.1
        self.names = {peer["address"]: peer["name"] for peer in config["peers"]}
        self.asks = 0
        self.dark = True
        self.switch = SWITCH_STYLES[0]               # the switch style of the Mac that asked last
        self.asker = None                            # the name of the Mac that asked last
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
                if url.path == "/dropdown":
                    query = urllib.parse.parse_qs(url.query)
                    server.dark = query.get("dark", ["1"])[0] != "0"
                    switch = query.get("switch", [SWITCH_STYLES[0]])[0]
                    server.switch = switch if switch in SWITCH_STYLES else SWITCH_STYLES[0]
                    server.asker = server.names.get(self.client_address[0])
                    server.asks += 1
                    drawn = server.dropdown()
                    if drawn is None:
                        return self.reply(503)
                    answer = {"name": server.config["name"], "body": drawn[0], "chart_at": drawn[1]}
                    return self.reply(200, json.dumps(answer).encode(), "application/json")
                if url.path == "/chart":
                    try:
                        with open(server.chart_path, "rb") as f:
                            return self.reply(200, f.read(), "text/html; charset=utf-8")
                    except OSError:
                        return self.reply(404)
                return self.reply(404)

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
    """Which Mac the dropdown shows, and that Mac's latest dropdown. Runs in its own thread; the main loop
    only reads `shown`, `body` and `failing_since`."""

    def __init__(self, config, dropdown_open, dark, open_poll_s, clock=time.time, fetch=None):
        self.config = config
        self.dropdown_open = dropdown_open     # () -> bool: this Mac's dropdown is open
        self.dark = dark                       # () -> bool: this Mac's appearance
        self.open_poll_s = open_poll_s
        self.clock = clock
        self.fetch = fetch or self._fetch      # (peer, path) -> bytes
        self.shown = None                      # the peer shown, or None for this Mac
        self.body = None                       # its dropdown, rewritten for this Mac
        self.failing_since = None              # wall time of the first failed ask since the last answer
        self.asked_at = float("-inf")
        self.was_open = False
        self.chart = None                      # (summary time, wall time) of the chart page fetched last

    def run(self):
        while True:
            try:
                self.step()
            except Exception:  # noqa: BLE001 - a failed ask is retried on the next turn
                pass
            time.sleep(1)

    def step(self):
        shown = self.selected()
        if shown != self.shown:
            self.shown, self.body, self.failing_since, self.asked_at, self.chart = shown, None, None, float("-inf"), None
        if shown is None:
            return
        now, is_open = self.clock(), self.dropdown_open()
        opened, self.was_open = is_open and not self.was_open, is_open
        interval = FIRST_POLL_S if self.body is None else self.open_poll_s if is_open else CLOSED_POLL_S
        if now - self.asked_at < interval and not opened:
            return
        self.asked_at = now
        try:
            answer = json.loads(self.fetch(shown, "/dropdown?dark=%d&switch=%s" % (1 if self.dark() else 0, self.config["switch"])))
            self.body = for_viewer(answer["body"], chart_file(shown["name"]))
            self.failing_since = None
            self.save_chart(shown, answer.get("chart_at"), now)
        except urllib.error.HTTPError as error:
            if error.code != 503 and self.failing_since is None:   # 503: it is drawing its first dropdown
                self.failing_since = now
        except (OSError, ValueError, KeyError, TypeError):
            if self.failing_since is None:
                self.failing_since = now

    def save_chart(self, peer, chart_at, now):
        """Keep a copy of the shown Mac's chart page for its chart's click: again when its summary changed,
        at most every CHART_POLL_S."""
        if self.chart and (self.chart[0] == chart_at or now - self.chart[1] < CHART_POLL_S):
            return
        page = self.fetch(peer, "/chart")
        path = chart_file(peer["name"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "wb") as f:
            f.write(page)
        os.replace(tmp, path)
        self.chart = (chart_at, now)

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
