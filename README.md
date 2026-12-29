# Star Citizen cargo scan overlay

Reads the cargo list on your Scanning MFD with screen capture and local OCR, then shows each commodity's best UEX sell price and location in a click-through overlay.

![Pressing V starts the scanner, and the overlay shows the value of the cargo on the MFD](docs/scan-demo.gif)

**High-value cargo blinks gold, and illegal cargo gets a skull and crossbones:**

![Overlay with two blinking high-value rows, one marked with a skull](docs/high-value-blink.gif)

*These demos are put together from real game screenshots and the app's own overlay. The cargo and prices in the second one are examples.*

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
2. Scan a ship so its cargo list is showing on the MFD, then press `Ctrl+Shift+C`.
3. The screen freezes as a picture. Drag a tight box around the cargo names and amounts, just inside the edge of the MFD screen. If the game keeps hold of your mouse, press `Alt+Tab` first and use **Calibrate capture box** in the tray menu.
4. Press `V` in the game to turn the scanner on or off.

The box is a fixed area of the screen. Recalibrate after changing ship, resolution, field of view or head position.

## Keys

| Key | Action |
|---|---|
| `V` (on release) | Scanner on/off, only while the game is the active window |
| `Alt+V` | Force the scanner off |
| `Ctrl+Shift+C` | Calibrate the capture box |

The app cannot see the game's scan mode, only your key presses, so `V` can get out of step (after typing in chat, for example). It corrects itself:

- After `V` turns the scanner off, it keeps looking for up to 60 seconds. If new cargo appears on the MFD, it switches back on.
- After 2 minutes without any cargo, it switches off.
- `Alt+V` is a full stop, with no watching afterwards.

The tray icon has the same actions, plus **Move overlay**, **Refresh prices now** and **Save debug snapshot**. Keep the overlay outside the capture box, or it will read its own text.

## Reading the overlay

- White name: legal. Red name with a skull and crossbones: marked illegal by UEX.
- The green number is what the whole amount sells for. If the amount could not be read, the price per SCU is shown and labelled. A dash means no price.
- Only rows starting with `CARGO[n]:` are read, so floating labels for loot on the ground are ignored.
- A blinking gold row is high-value cargo: 10,000+ aUEC per SCU, or 100,000+ aUEC for the whole amount. The skull still marks illegal goods.
- Contracted (mission) cargo is not told apart yet, so it can be counted and can blink, even though you may not be able to sell it.
- The MFD shows amounts with two decimals. If OCR loses the small dot, the app puts it back.
- Prices are player reports from UEX. The best price does not mean the terminal currently wants that much cargo.

## Settings (`config.json`, created on first run)

Quit the app before editing.

| Setting | Meaning |
|---|---|
| `poll_interval_s` | Seconds between the cheap "did the text change?" checks (0.25) |
| `scan_interval_s` | Shortest time between two OCR reads (1.2). Raise it to use less CPU while the picture keeps changing |
| `max_result_age_s` | Re-read this often even if nothing seems to change (5). Raise it to use less CPU on a steady picture |
| `watch_after_off_s` | How long to watch for new cargo after `V` turns the scanner off (60). 0 turns this off |
| `idle_off_s` | Switch off after this long without cargo (120) |
| `require_cargo_label` | Only read rows starting with `CARGO[n]:` (true) |
| `ocr_cpu_threads` | CPU threads for OCR (1). 2 reads faster but uses more CPU in total |
| `threshold_mode` | `none`, `otsu` or `adaptive`. `none` still boosts contrast |
| `match_threshold` | Fuzzy-match strictness, 60 to 100 (82) |
| `aliases` | Fix names the MFD shortens, e.g. `{"Med Supp": "Medical Supplies"}` |
| `star_systems` | Only show terminals in these systems, e.g. `["Stanton"]`. Refresh prices after changing it |
| `high_value_per_scu` | Blink from this price per SCU (10000) |
| `high_value_total` | Blink when one commodity is worth this much in total (100000) |
| `always_blink` | Names that always blink, e.g. `["Elespo", "Waste"]` |
| `locations_shown` | Sell locations per commodity, 1 to 3 |
| `show_indicator_when_off` | `false` hides the box completely while the scanner is off |
| `overlay_font_scale` | Text size (1.6). 1 is the original small text |
| `overlay_width` | Box width in pixels (515). The height fits the cargo list |
| `overlay_opacity` | 0.2 to 1 |

## Keeping it light

OCR runs only when the text on the MFD changes, plus a safety re-read every 5 seconds. It uses one low-priority thread, and nothing runs while the scanner is off, except for up to 60 seconds of watching after you press `V`.

- Draw the capture box tightly around the cargo rows. Every extra line of text costs time.
- Keep the box a few pixels **inside** the edge of the MFD screen. Then small cockpit shakes don't trigger extra reads.
- Leave out animated parts of the MFD, because movement triggers extra reads.
- Turn the scanner off with `V` when you're done.
- Any always-on-top window can make Windows display a game in a slightly slower way. If you notice a difference, set `show_indicator_when_off` to `false`, so nothing is on screen while the scanner is off.

## Troubleshooting

- **`V` does nothing:** if the game or launcher runs as administrator, run the overlay as administrator too. If the tray menu can start the scanner but `V` can't, set `only_when_game_focused` to `false`.
- **Cargo missing or wrong:** choose **Save debug snapshot** while the MFD is showing cargo, then look in the `debug` folder. It holds the raw crop, the processed crop, the OCR text and the matches. Try a tighter box, then `threshold_mode: "adaptive"`, then `aliases`.
- **Prices are slow to load:** `overlay.log` shows how many seconds the download took. Scans never wait for it, and the last saved prices are used meanwhile.
- **No prices:** see `overlay.log`. The last download is kept in `prices_cache.json` and used if UEX is down.

## Code layout

| File | Job |
|---|---|
| `sc_overlay/app.py` | Connects everything, tray menu |
| `sc_overlay/hotkeys.py` | Passive key listener |
| `sc_overlay/calibration.py` | Drag-a-box screen |
| `sc_overlay/scanner.py` | Background capture and OCR loop |
| `sc_overlay/change.py` | Decides whether the text changed, so OCR can be skipped |
| `sc_overlay/ocr.py` | Image clean-up and RapidOCR |
| `sc_overlay/matcher.py` | Rows, amounts and fuzzy matching |
| `sc_overlay/prices.py` | UEX download and cache |
| `sc_overlay/overlay.py` | HUD box |
| `sc_overlay/skull.py` | Skull and crossbones icon for illegal cargo |
| `sc_overlay/config.py` | Settings |
| `commodities.json` | Local commodity names, topped up from UEX |

Tests: `pip install pytest`, then `python -m pytest tests`.
