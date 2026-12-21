# SwiftBar stats: notes for agents

This folder (`~/Library/Application Support/SwiftBar`) is a clone of the public repo
github.com/M47H13UK/swiftbar-stats, on both of the owner's Macs (MacBook Pro M5 Pro, with fans; MacBook
Air M3, without). SwiftBar runs the plugins straight from here, so the working tree is the live code.

## Sync: git, not patches

1. Before changing anything: `git pull --ff-only`.
2. After a change: run the tests, commit to `main`, `git push`.
3. Then bring the other Mac up to date: in a T3 thread on it, `git pull --ff-only` in this folder and
   restart the monitor (below). Files no longer travel between the Macs as patches in T3 threads.

## Rules

- Public repo: nothing personal in it (no usernames, paths with names, hostnames, process lists,
  screenshots showing other apps). Machine-local files stay out of git: `data/` (history, glyph atlas),
  `Diagnostics/`, `Plugins/Users/` (SwiftBar's own cache folders), `bin/pill` (built from `src/pill.swift`).
- Tests: `/usr/bin/python3 -I src/test_pressure.py` (they use temporary folders, never the live history).
- Apply a change to the running plugin: `pkill -f lib/pressure_monitor.py`; `Plugins/pressure.5s.py`
  starts it again within 2 s. After a change to `src/pill.swift`, run `bin/setup`. After a change to
  `Plugins/pressure.5s.py` or `lib/supervisor.py`, run `bin/restart-swiftbar` instead: the script itself
  must restart.
- One copy of `Plugins/pressure.5s.py` at a time (`lib/supervisor.py`): SwiftBar 2.1.1 can lose track of a
  copy at a quick display sleep and wake, and keeps reading it; two or three copies writing at once crashed
  it (2026-12-11). A new copy stops the older one. After a SwiftBar crash (a `SwiftBar-*.ips` report), the
  script starts SwiftBar again, at most once per 10 minutes. Healthy: one `pressure.5s.py` and one
  `pressure_monitor.py` in `ps`, and one history row per 5 s.
- Never start SwiftBar with a bare `open` from an agent shell: use `bin/restart-swiftbar`, which drops
  T3's variables (T3 kills processes that carry them when the thread goes idle).
- The dropdown must fit the screen of the 14-inch Pro and the 13-inch Air without scrolling: measure the
  card heights before adding a section. Measured 2026-12-07: the Pro (1512 x 982 pt) has 949 pt below the
  menu bar; its cards sum to 808 pt, plus about 117 pt of menu rows and padding, so about 24 pt is left,
  and a delay footnote takes 15 of them. A new card (38 pt or more) does not fit there: add a line to an
  existing card instead, or free the space first.
- Other Macs (`lib/peers.py`, `bin/remote-setup`, README): their settings, Tailscale addresses and the
  token live only in `data/peers.json`; never write an address or the token into a tracked file. Tailscale
  here is the Homebrew command-line version run as a system service (`tailscale status` shows it), signed in
  with `--operator` so no command after setup needs sudo.
- One reading, one set of figures: cards and tabs are drawn from `Monitor.still`, the copy the main loop puts
  aside at each reading, never from the live fields. A figure shown in two places is worked out once
  (`mac_watts_shown`), and a new one follows the same rule.
- Each card's first line carries a `tooltip=` (the ⓘ): update its text when the card's meaning changes.
- The pop-over (`lib/web.py`, `lib/web_page.html`): a left click on the menu bar item opens the dropdown as a
  page served on 127.0.0.1 only, with a key from `~/Library/Caches/swiftbar-pressure/web.json` (mode 600) in
  the item's link; a right click opens the native menu. The page shows the same card images. It may run a
  click only from this Mac's own dropdown, found by its id; another Mac's lines never run anything here.
  `web_page.html` is read on every page load: a change to it needs no restart, a change to `web.py` does.
  SwiftBar 2.1.1 puts its own "SwiftBar: pressure" bar above the page, and a click on the menu bar item while
  the pop-over is open loads it again instead of closing it: a click outside closes it.
