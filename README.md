# SwiftBar stats

Menu bar stats for Apple silicon Macs, as [SwiftBar](https://github.com/swiftbar/SwiftBar) plugins.

<img src="docs/dropdown.png" alt="The dropdown: fans, delay, CPU load with per-core use, GPU, 48 hours of load and power use, charger, RAM" width="500">

- **Menu bar:** one item. CPU load, coloured by how late the Mac runs small jobs (the delay you feel), with the charger's watts while plugged in. Under 30 GB of free disk space, the free space joins the end of the pill in its own colour: orange, red under 15 GB.
- **Dropdown:** fans and heat, delay, CPU load with each core's use, chip temperature and watts, GPU, the last 48 hours of load and of the whole Mac's power use, where the charger's power goes (the Mac, the battery), RAM pressure, swap and free disk space, top processes, and which slow-down makes T3 freeze.
- **ⓘ on every card:** rest the pointer on a card for what its numbers mean and how they are measured.
- **History stays on the Mac:** 8 days of readings in `data/pressure/` (not in git). Click the 48-hour card for larger charts with a pointer readout: swipe sideways or drag to go back 7 days, pinch to zoom.
- Draws everything in-process, so the number keeps updating when the Mac is too overloaded to start programs.

## Install

Needs an Apple silicon Mac, [SwiftBar](https://github.com/swiftbar/SwiftBar), and the Xcode Command Line Tools (`xcode-select --install`, for `/usr/bin/python3` and `swiftc`).

```sh
git clone https://github.com/M47H13UK/swiftbar-stats.git "$HOME/Library/Application Support/SwiftBar"
"$HOME/Library/Application Support/SwiftBar/bin/setup"
```

The repo must live at that path. If SwiftBar already made the folder, move it aside first. `bin/setup` prints the one sudoers line that lets the plugin read Apple's CPU watts (`powermetrics`); everything else works without it. The T3 freeze markers only appear with [T3 Code](https://github.com/pingdotgg/t3code) installed.

## Tests

```sh
/usr/bin/python3 -I src/test_pressure.py
```
