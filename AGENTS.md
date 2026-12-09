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
  starts it again within 2 s. After a change to `src/pill.swift`, run `bin/setup`.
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
- Each card's first line carries a `tooltip=` (the ⓘ): update its text when the card's meaning changes.
