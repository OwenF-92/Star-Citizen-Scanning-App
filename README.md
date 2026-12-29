# Star Citizen cargo scan overlay

Reads your Scanning MFD with screen capture and local OCR, then shows what a scanned ship is worth in a click-through overlay: its cargo with the best UEX sell price and location, its owner, and its passengers. It starts by itself when you enter scan mode.

![The overlay starts in scan mode, shows the ship and its owner, then the value of its cargo](docs/scan-demo.gif)

**High-value cargo blinks gold, and illegal cargo gets a skull and crossbones:**

![Overlay with two blinking high-value rows, one marked with a skull](docs/high-value-blink.gif)

**Passengers are listed by name:**

![Overlay listing two passengers on board](docs/passengers.png)

*These demos are put together from real game screenshots and the app's own overlay. The owner's name, and the cargo and prices in the blinking demo, are examples.*

## Before you use it

The app never opens, reads, injects into or hooks the game process, and it sends no input. That is the low-risk design, but **nobody except CIG can promise that a tool is allowed**. The Star Citizen terms restrict unauthorized third-party software that collects information from the game, and whether screen OCR counts is a question players have asked without a clear public answer that I could find. Check the current terms or ask CIG support, and use it at your own risk.

Two parts worth knowing about:

- `pynput` listens for keys with a standard Windows low-level keyboard hook. The hook runs inside this app, not inside the game, and it doesn't block or change keys.
- To ignore `V` while you type in other programs, the app asks Windows for the title of the active window. Set `only_when_game_focused` to `false` to turn that off.

## Setup

1. Install **64-bit Python 3.12**: `winget install -e --id Python.Python.3.12` (3.10 and 3.11 also work, **3.13 and newer do not**, because of the OCR package).
2. Unzip this folder somewhere you can write to, such as `Documents`. Avoid `Program Files`.
3. Double-click `run.bat`. The first run installs the requirements, and later runs start straight away.

Manual setup, if you prefer:

```
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python main.py
```

## First use

1. Set Star Citizen to **Borderless Windowed**.
2. Open the **SCANNING** page on one of your MFDs.
3. Scan a ship. The overlay switches on by itself, and `V` turns it off.

There is nothing to calibrate. The app reads two places only: the centre of the HUD, and the MFD that shows the SCANNING page. It finds that MFD by its colour and shape, with or without light amplification (LAMP), and follows it when the cockpit sways. It reads nothing while another window is in front of the game.

**If it can't find the MFD:** some ships may have MFDs with another colour or shape. For those, press `Ctrl+Shift+C` and drag a box around the dark area of the Scanning MFD only. If the game keeps hold of your mouse, press `Alt+Tab` first and use **Calibrate capture box** in the tray menu. With more than one monitor, a box also tells the app which one the game is on.

## How it starts

The scanner switches on by itself, even if you never press `V`. While the game is in front, it looks for any of these:

- **Scan mode:** the scan angle (`90°`) or the signal strength (`STRONG`, `MODERATE` or `WEAK`) beside the crosshair.
- **A scan:** the percentage, or the word `SCANNED`, in the middle of the HUD.
- **The MFD:** a different ship, cargo or passenger on the Scanning MFD. This works even when glare hides the HUD.

**A find stays up.** Once cargo or passengers are on the overlay, they stay there when the MFD goes blank or the game scans something empty. The bottom line then says so. They are replaced by:

- other cargo or passengers, at once
- another ship without any, after it has been in view for 15 seconds
- `V`, which clears the overlay

With nothing to show, the scanner switches off after 2 minutes.

What the overlay shows depends on the MFD tab:

- **INFO**: ship, owner, signature, mass and flight mode. The owner flashes cyan. Signature and mass are rounded, and appear once two readings agree.
- **CARGO**: the cargo with its value, and any passengers by name. Vehicles in the hold are listed separately. If the list is longer than the screen, the overlay tells you to scroll the MFD down, and adds what you scroll past.

Defence turrets (marked TURRET, or owned by SECURITY) are ignored.

When you switch tabs, the other tab's details stay for 30 seconds, so you can see both together. Until there is cargo to show, the overlay tells you why:

- `Scanning… 88%`: the scan is still running.
- `Open the CARGO tab to see cargo`: the MFD is on its INFO tab.
- `Scanned: no cargo listed`: the scan is done and the list is empty.

## Keys

| Key | Action |
|---|---|
| `V` (on release) | Scanner on/off, only while the game is the active window |
| `Alt+V` | Force the scanner off |
| `Ctrl+Shift+C` | Calibrate the capture box |

If `V` gets out of step with the game (after typing in chat, for example), the checks above put it right. `Alt+V` also stops it watching the MFD, until the next scan or `V`.

The tray icon has the same actions, plus **Move overlay**, **Refresh prices now** and **Save debug snapshot**. Keep the overlay off the MFD and the centre of the HUD.

## Reading the overlay

- White name: legal. Red name with a skull and crossbones: marked illegal by UEX.
- The green number is what the whole amount sells for. If the amount could not be read, the price per SCU is shown and labelled. A dash means no price.
- Only rows starting with `CARGO[n]:` are read, so floating labels for loot on the ground are ignored.
- A blinking gold row is high-value cargo: 10,000+ aUEC per SCU, or 100,000+ aUEC for the whole amount. The skull still marks illegal goods.
- Contracted (mission) cargo is not told apart yet, so it can be counted and can blink, even though you may not be able to sell it.
- The MFD shows amounts with two decimals. If OCR loses the small dot, the app puts it back.
- Raw ore uses UEX's separate raw prices. Prices that nobody has reported for two months or more are marked with their age.
- Prices are player reports from UEX. The best price does not mean the terminal currently wants that much cargo.

## Settings (`config.json`, created on first run)

Quit the app before editing.

| Setting | Meaning |
|---|---|
| `poll_interval_s` | Seconds between the cheap "did the text change?" checks (0.25) |
| `scan_interval_s` | Shortest time between two OCR reads (1.2). Raise it to use less CPU while the picture keeps changing |
| `max_result_age_s` | Re-read this often even if nothing seems to change (5). Raise it to use less CPU on a steady picture |
| `detect_scanned` | Start when the HUD shows a scan (true). Set this, `detect_scan_mode` and `watch_mfd` to `false` to use only `V` |
| `banner_interval_s` | Seconds between those checks (0.5) |
| `keep_other_tab_s` | How long details from the other MFD tab stay (30) |
| `watch_mfd` | Start when something new shows up on the MFD (true) |
| `watch_interval_s` | Shortest time between OCR reads while off (5) |
| `detect_scan_mode` | Start when the angle or signal strength is shown (true) |
| `keep_cargo_s` | How long a target without cargo must be in view before it replaces your last find (15) |
| `idle_off_s` | Switch off after this long without cargo (120) |
| `require_cargo_label` | Only read rows starting with `CARGO[n]:` (true) |
| `ocr_cpu_threads` | CPU threads for OCR (1). 2 reads faster but uses more CPU in total |
| `threshold_mode` | `none`, `otsu` or `adaptive`. `none` still boosts contrast |
| `track_mfd` | Find and follow the Scanning MFD (true). `false` always reads the capture box |
| `match_threshold` | Fuzzy-match strictness, 60 to 100 (82) |
| `aliases` | Fix names the MFD shortens, e.g. `{"Med Supp": "Medical Supplies"}` |
| `star_systems` | Only show terminals in these systems, e.g. `["Stanton"]`. Refresh prices after changing it |
| `high_value_per_scu` | Blink from this price per SCU (10000) |
| `high_value_total` | Blink when one commodity is worth this much in total (100000) |
| `blink_owner` | Flash the owner of a scanned ship (true) |
| `always_blink` | Names that always blink, e.g. `["Elespo", "Waste"]` |
| `locations_shown` | Sell locations per commodity, 1 to 3 |
| `show_indicator_when_off` | `false` hides the box completely while the scanner is off |
| `overlay_font_scale` | Text size (1.6). 1 is the original small text |
| `overlay_width` | Box width in pixels (515). The height fits the cargo list |
| `overlay_opacity` | 0.2 to 1 |

## Keeping it light

OCR runs only when the text on the MFD changes, plus a safety re-read every 5 seconds. It uses one low-priority thread, and while the scanner is off it only glances at small parts of the HUD and MFD.

- Turn the scanner off with `V` when you're done.
- Any always-on-top window can make Windows display a game in a slightly slower way. If you notice a difference, set `show_indicator_when_off` to `false`, so nothing is on screen while the scanner is off.

## Troubleshooting

- **`V` does nothing:** if the game or launcher runs as administrator, run the overlay as administrator too. If the tray menu can start the scanner but `V` can't, set `only_when_game_focused` to `false`.
- **Cargo missing or wrong:** choose **Save debug snapshot** while the MFD is showing cargo, then look in the `debug` folder. It holds the raw crop, the processed crop, the OCR text and the matches. Try `threshold_mode: "adaptive"`, then `aliases`.
- **Prices are slow to load:** `overlay.log` shows how many seconds the download took. Scans never wait for it, and the last saved prices are used meanwhile.
- **No prices:** see `overlay.log`. The last download is kept in `prices_cache.json` and used if UEX is down.

## Code layout

| File | Job |
|---|---|
| `sc_overlay/app.py` | Connects everything, tray menu |
| `sc_overlay/hotkeys.py` | Passive key listener |
| `sc_overlay/calibration.py` | Drag-a-box screen |
| `sc_overlay/scanner.py` | Background capture and OCR loop |
| `sc_overlay/banner.py` | Reads the scan progress on the HUD |
| `sc_overlay/change.py` | Decides whether the text changed, so OCR can be skipped |
| `sc_overlay/ocr.py` | Image clean-up and RapidOCR |
| `sc_overlay/matcher.py` | Rows, amounts and fuzzy matching |
| `sc_overlay/panel.py` | Follows the MFD on the screen |
| `sc_overlay/manifest.py` | Ship details and passengers |
| `sc_overlay/prices.py` | UEX download and cache |
| `sc_overlay/overlay.py` | HUD box |
| `sc_overlay/skull.py` | Skull and crossbones icon for illegal cargo |
| `sc_overlay/config.py` | Settings |
| `ships.json` | Ship names, to correct small misreads |
| `commodities.json` | Local commodity names, topped up from UEX |

Tests: `pip install pytest`, then `python -m pytest tests`.
