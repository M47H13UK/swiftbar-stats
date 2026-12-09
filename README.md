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

## See another Mac's stats

With [Tailscale](https://tailscale.com) on each Mac, the dropdown can show another Mac's dropdown instead of this one's, from anywhere: the Macs need not share a network. The menu bar number stays this Mac's. The switch sits beside the delay card's heading ("Show MacBook Pro", the whole card is its button), or with `"switch": "row"` in `data/peers.json`, in a row at the top; with more than one other Mac, always a row with a submenu.

```sh
bin/remote-setup                    # the first Mac: prints a token
bin/remote-setup --token <token>    # each other Mac
bin/remote-setup                    # the first Mac again, so it learns the others
```

- It installs Tailscale's command-line version with Homebrew and its background service, which starts with the Mac (it asks for your password), then prints a sign-in link: use the same Tailscale account on every Mac.
- Each Mac answers only on its Tailscale address, never on the Wi-Fi, and only to the Macs in `data/peers.json` that send its token. That file is kept out of git.
- A Mac that sleeps, or waits at the login screen after a restart, does not answer: the row says since when, and its last dropdown stays.
- Tailscale signs a Mac out after 180 days unless you turn that off: in its admin console, Machines, each Mac's menu, Disable key expiry.
- While another Mac is shown, this one asks it every 5 s with the dropdown open and every 30 s with it closed; the shown Mac draws its cards every 5 s while asked. Nothing is asked while this Mac's own dropdown is shown.

## Tests

```sh
/usr/bin/python3 -I src/test_pressure.py
```
