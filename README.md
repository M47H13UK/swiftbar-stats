# SwiftBar stats

Menu bar stats for Apple silicon Macs, as [SwiftBar](https://github.com/swiftbar/SwiftBar) plugins.

<img src="docs/dropdown.png" alt="The dropdown, with example data: how the Mac is doing and the busiest T3 Code thread, CPU load with per-core use, speed, temperature and fans, the threads using the CPU, 48 hours of load, power and battery, the battery, RAM and disk" width="500">

- **Menu bar:** one item. CPU load, coloured by how late the Mac runs small jobs (the delay you feel), with the charger's watts while plugged in. Two more parts join the end of the pill, each in its own colour, when they need a look: the battery's level from 20% down while it empties (orange, red from 10%), and the free disk space under 30 GB (orange, red under 15 GB).
- **Click for a pop-over, right-click for the menu:** a click on the menu bar item opens the stats as a small page in SwiftBar's pop-over. In it the tabs switch without closing it, what you can click shows a hand pointer and lifts slightly, and the 48-hour chart and the larger view of what uses the CPU open inside it (‹ Back returns). Click anywhere outside to close it. A right click opens the same stats as a native macOS menu.
- **Dropdown:**
  - how the Mac is doing, the worst thing first (late, low battery, short of memory, hot, busy, or fine), and the busiest thread or job;
  - CPU load, what waits for a core, each core's use, the cores' real speed (orange when they are busy but held back by heat or power), temperature, fans, and 10 minutes of CPU and GPU use on one scale;
  - the [T3 Code](https://github.com/pingdotgg/t3code) threads using the CPU, by title, each with the cores and memory of everything it started (its helpers included), and one row for everything else. A click opens a larger view: every thread with a running process, its project and what it runs, then the processes. Click a thread there to open it in T3 Code, another Mac's thread too when the two Macs are linked in T3 Code. Without T3 Code, or while no thread is busy, the card shows the jobs: the tool (tests, typecheck, a build, an app), the Git branch it works in, its cores and memory;
  - the last 48 hours of load, the whole Mac's power use and the battery, on scales that fit what happened, with the time the Mac slept shaded and each T3 freeze marked;
  - the battery: how long it lasts at the last 10 minutes' use, or where the charger's power goes;
  - RAM pressure, swapping and free disk space, and, when T3 froze, which slow-down makes it freeze.
- **ⓘ on every card:** rest the pointer on a card's ⓘ for what its numbers mean and how they are measured (in the native menu, anywhere on the card).
- **History stays on the Mac:** 8 days of readings in `data/pressure/` (not in git). Click the 48-hour card for larger charts with a pointer readout: swipe sideways or drag to go back 7 days, pinch to zoom.
- Draws everything in-process, so the number keeps updating when the Mac is too overloaded to start programs.

## Install

Needs an Apple silicon Mac, [SwiftBar](https://github.com/swiftbar/SwiftBar), and the Xcode Command Line Tools (`xcode-select --install`, for `/usr/bin/python3` and `swiftc`).

```sh
git clone https://github.com/M47H13UK/swiftbar-stats.git "$HOME/Library/Application Support/SwiftBar"
"$HOME/Library/Application Support/SwiftBar/bin/setup"
```

The repo must live at that path. If SwiftBar already made the folder, move it aside first. `bin/setup` prints the one sudoers line that lets the plugin read Apple's CPU watts and speed (`powermetrics`); everything else works without it. A job in a repository under Documents, Desktop or Downloads shows its branch only when SwiftBar may read that folder (System Settings, Privacy & Security, Files and Folders); without it a worktree goes by its folder's name, and the plugin never brings up the question itself. Threads and the T3 freeze markers only appear with T3 Code installed: titles are read from its database on this Mac, read only.

## See another Mac's stats

With [Tailscale](https://tailscale.com) on each Mac, the dropdown starts with tabs, one per Mac, each with a copy of that Mac's menu bar pill, and shows the chosen Mac's whole dropdown, from anywhere: the Macs need not share a network. The menu bar number stays this Mac's. In the pop-over a click on a tab shows that Mac at once; in the native menu a menu row takes one click and closes it, so a click on the tabs shows the next Mac; with two Macs, the other one.

```sh
bin/remote-setup                    # the first Mac: prints a token
bin/remote-setup --token <token>    # each other Mac
bin/remote-setup                    # the first Mac again, so it learns the others
```

- It installs Tailscale's command-line version with Homebrew and its background service, which starts with the Mac (it asks for your password), then prints a sign-in link: use the same Tailscale account on every Mac.
- Each Mac answers only on its Tailscale address, never on the Wi-Fi, and only to the Macs in `data/peers.json` that send its token. That file is kept out of git.
- A Mac that sleeps, or waits at the login screen after a restart, does not answer: the row says since when, and its last dropdown stays.
- Tailscale signs a Mac out after 180 days unless you turn that off: in its admin console, Machines, each Mac's menu, Disable key expiry.
- With the dropdown closed, this Mac asks every other Mac for its pill only (0.1 KB, every 30 s). The click that opens the pop-over asks every Mac for its dropdown (60 to 90 KB) as drawn already, at most 15 s ago, so the page opens at once; a second later it asks for the latest, then every 5 s while it is open. Figures more than 30 s old are never shown as current: the page says it is waiting, or since when that Mac has not answered and when its figures were read. The shown Mac draws its cards once per reading it is asked for, and sends them with the pill of that same reading; a pill alone costs it no drawing.

## Tests

```sh
/usr/bin/python3 -I src/test_pressure.py
```
