# Makera Z1 Dedicated Dual-Boot Firmware for Xteink E-Readers

Turn your **Xteink X4 Pro** (or Xteink X4 Classic / X4) running **CrossPoint Reader** into a dedicated, zero-glare, battery-sipping **800×480 E-Ink CNC Shop Monitor** for your Makera Z1 — **without losing CrossPoint Reader**.

Because CrossPoint Reader uses a 16 MB dual-OTA partition layout (`app0` + `app1`, 6.25 MB each), this firmware installs directly into the **inactive OTA slot** right from your MicroSD card via CrossPoint 2.0's built-in **Settings → System → SD Card Firmware Update** menu (or via 1-click USB WebSerial in `/monitor`). You can switch back and forth between CrossPoint Reader and Z1 CNC Monitor anytime in **~2 seconds** right from CrossPoint's **Header Quick-Settings Dropdown** (no re-flashing, no lost books, plugins, or settings).

---

## Highlights

- **Built Specifically for Xteink X4 Pro (`[env:x4pro]` default):**
  - **GT911 Capacitive Touchscreen + Capacitive Home Key:** Tap the 7 bottom view tabs, swipe left/right between views, tap or swipe down the top header bar for the CrossPoint-style **Device Settings Dropdown** (Dark/Light theme, Full Refresh, Brightness & Warmth sliders + `ON/OFF`, `0°`/`180°` Orientation, Poll Rate, Light Off, Sleep, **`WEB CONFIG`**, and **`<-> CROSSPOINT`**), toggle the live XY crosshair directly on `PREVIEW`, view 1-bit dithered workpiece snapshots with 1x/2x zoom, Anti-Glare, and Manual-Only/low-rate refresh on `CAMERA`, control Hold/Resume and Feed/Speed overrides on `CONTROL`, tap operation rows to inspect details, and tap the tool-change alert banner to acknowledge tool swaps.
- **On-Demand Wireless Web Configuration Mode (`WEB CONFIG`):**
  - Update Wi-Fi credentials, Z1 Monitor Server URL, poll rate, frontlight brightness/warmth, theme, orientation, timeouts, preview crosshair, and remote CNC action safety directly from a phone or PC browser — without switching back to CrossPoint or pulling the MicroSD card.
  - **Zero Background Power Cost:** Normal monitoring stays 100% `WIFI_STA` with no HTTP server or SoftAP running. `WebServer` (and SoftAP if needed) starts only while inside Web Config Mode and automatically exits after `10 minutes` of inactivity.
  - **Physical-Access Security:** In **LAN mode** (`http://<lan-ip>/`), a fresh 6-character one-time PIN is displayed only on the Xteink E-Ink screen and required to save. When offline (or on first boot with no Wi-Fi configured, or when tapping **`SWITCH TO AP`**), starts WPA2 SoftAP **`Z1-Monitor-Setup`** (`http://192.168.4.1/`) with a fresh 8-character random password displayed only on the E-Ink screen.
  - **Dual-Boot Safe & NVS + SD Synced:** Strictly configuration-only (never flashes firmware or touches CrossPoint's OTA slot or OEM `spiffs`). Saving persists to NVS (`"z1mon"`) and atomically updates `/z1_monitor.json` on MicroSD if inserted so wireless changes always survive reboots.
  - **Auto-Detected 800×480 E-Ink Silicon:** Probes the 3-wire SPI panel bus at boot (`XteinkDetect` protocol) and automatically drives **SSD1677 (`GDEQ0426T82`)**, **UltraChip UC8179**, and **UltraChip UC8279** panels from a single `.bin`.
  - **Warm / Cool Frontlight + CW2017 Fuel Gauge:** Full 25 kHz PWM brightness/warmth control (`GPIO8` / `GPIO9`) and exact OEM 80-byte CW2017 battery profile (`0x63` + `GPIO21` charger STAT) so switching between CrossPoint and CNC Monitor never disturbs battery calibration.
  - **Also Supports Xteink X4 Classic (`[env:x4c]`) & Xteink X4 (`[env:x4]`, ESP32-C3):** Single static `48,000`-byte framebuffer in BSS — zero heap fragmentation even on 380 KB SRAM C3 boards, with physical button access to all 6 Quick Actions.
- **Calm, Battery-Sipping Refresh Interval (`30s` Default + Configurable):**
  - Defaults to a calm **`30s` (`30000` ms)** refresh interval for long e-ink battery life and distraction-free shop monitoring.
  - Configurable on the MicroSD card in `/z1_monitor.json` via `"poll_sec"` or `"refresh_sec"` (`5..3600` seconds) or `"poll_ms"` (`5000..3600000` ms), and adjustable on-device anytime from the **Header Quick-Settings Dropdown** (`5s` / `15s` / **`30s`** / `1m` / `2m` / `5m`). Editing `/z1_monitor.json` automatically takes precedence whenever its configured interval changes, while on-device preset changes persist in NVS across reboots.
- **Zero-Retype Wi-Fi Sharing with CrossPoint:**
  - Automatically reads CrossPoint's saved Wi-Fi from `/.crosspoint/wifi.json` on the MicroSD card (or ESP32 NVS), so `/z1_monitor.json` only needs your PC's IP (`{"host": "192.168.1.100"}`)!
- **7 Calm Live Shop Views + Local Offline Fallback:**
  1. **`overview` (Overview):** Clean top status bar with Feed & Speed override icons, next tool-change countdown (or active tool full name on final tool), wide Elapsed & Remaining cards, proportional timeline bar, and 5-row operation list with stipple-grey completed rows.
  2. **`clock` (Clock):** Giant across-the-shop countdown digits (`MM:SS` / `H:MM:SS`) readable from 20+ feet away + active/next tool summary.
  3. **`tools` (Tools):** Ordered tool stages (`T#` + full wrapped tool name & geometry) in exact order of use, with stipple-grey completed tools.
  4. **`ops` (Ops):** Complete operation list (up to 10 interactive rows) with top inspector bar, active indicator dot, and stipple-grey completed rows.
  5. **`preview` (Preview):** Centered static 1-bit Bayer-dithered coin preview (`show_pos=0` static by default) with a top-right **`XY POS`** toggle pill to enable/disable the live XY crosshair directly on `PREVIEW`.
  6. **`camera` (Camera):** On-demand 1-bit Bayer-dithered Z1 camera snapshot with right-side **`ZOOM`** (`1X FULL` / `2X WORK`), **`ANTI-GLARE`** (`ON` / `OFF`), **`AUTO-REFRESH`** (`MANUAL` off by default, or `30s` / `1m` / `2m` / `5m`), and **`REFRESH NOW`** buttons for battery-friendly E-Ink viewing.
  7. **`control` (Control):** Live `(X, Y, Z)` work coordinates, Done & Remaining summary, and dedicated CNC-only machine controls (**`HOLD / RESUME`**, **`ABORT`**, **Feed Override** `-10% / RESET 100% / +10%`, **Speed Override** `-10% / RESET 100% / +10%`, and **`UNLOCK`**).
- **Silent Across-the-Shop Tool-Change Flash:**
  - When Makera Z1 pauses for a manual tool change (`Tool` / `X-Z1-Tool-Wait: 1`), performs a **2× full-screen invert flash** to catch your eye silently across the room.
- **Optional 2-Tap Remote Feed Hold / Cycle Resume:**
  - Disabled by default (`"allow_machine_actions": false`); when enabled, gated behind a two-step confirmation dialog (`POST /api/monitor/machine-action`).

---

## Step 1: Prebuilt Dual-Boot Firmware Images (`dist/`) or Build from Source

Prebuilt binaries for both **Makera Z1 CNC Monitor** and **Dual-Boot Patched CrossPoint Reader** are included in [`dist/`](./dist/) and automatically bundled inside `/monitor`'s **SD Update Bundle (`.zip`)**:

| Device Model | MCU | CNC Monitor Binary (`dist/`) | Modified CrossPoint Binary (`dist/`) | Board Tag |
|---|---|---|---|---|
| **Xteink X4 Pro** | ESP32-S3 (Touch + Frontlight) | `z1_cnc_monitor_x4pro.bin` | `crosspoint_dualboot_x4pro.bin` (`[env:x4pro-gh_release]`) | `CROSSPOINT-BOARD-V1:x4pro;` |
| **Xteink X4 Classic** | ESP32-S3 (Buttons) | `z1_cnc_monitor_x4c.bin` | `crosspoint_dualboot_x4c.bin` (`[env:x4c-gh_release]`) | `CROSSPOINT-BOARD-V1:x4c;` |
| **Xteink X4 / X3** | ESP32-C3 (Buttons) | `z1_cnc_monitor_x4.bin` | `crosspoint_dualboot_x4.bin` (`[env:gh_release]`) | `CROSSPOINT-BOARD-V1:x4;` |

To rebuild the **CNC Monitor** firmware from source (`devices/xteink_firmware/`):

```powershell
# Primary build: Xteink X4 Pro (ESP32-S3 + Touchscreen + Frontlight + CW2017)
pio run -e x4pro
# Output: .pio/build/x4pro/firmware.bin

# Optional secondary targets:
# pio run -e x4c   # Xteink X4 Classic (ESP32-S3, discrete buttons)
# pio run -e x4    # Xteink X4 / X3 (ESP32-C3, resistor-ladder buttons)
```

Each binary embeds CrossPoint's exact board verification tag (`CROSSPOINT-BOARD-V1:x4pro;`, `x4c;`, or `x4;`), so CrossPoint's SD updater verifies that the binary matches your hardware before flashing.

---

## Step 2: Configure `/z1_monitor.json` on the MicroSD Card

Copy `z1_monitor.example.json` to the **root** of your Xteink's MicroSD card as **`/z1_monitor.json`**.

If your Xteink is **already connected to Wi-Fi in CrossPoint Reader**, you can leave `ssid` and `password` blank — the monitor automatically imports CrossPoint's `/.crosspoint/wifi.json` credentials:

```json
{
  "host": "192.168.1.100",
  "port": 8421
}
```

Full optional configuration fields (`"poll_sec"` / `"refresh_sec"` accepts `5..3600` seconds; `"poll_ms"` accepts `5000..3600000` ms; defaults to `30s` if omitted):

```json
{
  "host": "192.168.1.100",
  "port": 8421,
  "ssid": "",
  "password": "",
  "poll_sec": 30,
  "allow_machine_actions": false,
  "frontlight_pct": 0,
  "frontlight_warmth": 50,
  "idle_sleep_min": 15,
  "full_refresh_every": 20
}
```

> If you boot with no Wi-Fi configured yet, the e-reader automatically enters **Web Config Mode (AP Mode)** (`Z1-Monitor-Setup` / `http://192.168.4.1/`) so you can configure Wi-Fi and your PC's Z1 Monitor URL from your phone. If Wi-Fi is imported from CrossPoint but `/z1_monitor.json` is missing a server host, the **Setup Guide** offers **`WEB CONFIG`**, **`RELOAD SD`**, and **`CROSSPOINT`** buttons.

---

## Step 3: Install & Dual-Boot Alongside CrossPoint Reader

### What the Two Slots Mean
Your Xteink's 16 MB SPI flash contains two independent application slots plus an 8 KB (`0x2000`) `otadata` boot pointer at `0xE000`:
- **Primary Slot (`ota_0` at `0x10000`):** CrossPoint Reader (`7.88 MB` on factory X4 Pro/X4C `0x8000` tables, or `6.25 MB` on custom CrossPoint tables).
- **Secondary Slot (`ota_1` at `0x7F0000` on factory X4 Pro/X4C, or `0x650000` on custom CrossPoint tables):** Makera Z1 6-Tab CNC Shop Monitor.
- **Protected Data Partitions:** Your books, `spiffs` (`0xFD0000` / `0xC90000`), and `NVS` (`0x9000`) settings always remain untouched.

### Method A: 1-Click WebSerial USB Installer in `/monitor` (Like CrossPoint's Web Installer)
1. Open **`http://localhost:8421/monitor`** (or `https://<host>:8443/monitor`) in **Chrome** or **Edge** and click **📱 Xteink / Phone**.
2. In Card **#3**, choose your Xteink model (**X4 Pro**, **X4 Classic**, or **X4 / X3**), plug in USB-C (the live port banner highlights your Xteink's exact `COM` port), and optionally check **Also install Dual-Boot CrossPoint 2.0 (`ota_0`)** if you want the ~2-second **`CNC Monitor`** quick-action button right inside CrossPoint's **Header Quick-Settings Dropdown** (with full CrossPoint 2.0 Plugin Hub & Plugins support).
3. Click **⚡ Flash**. The browser verifies your chip family (`ESP32-S3` vs `ESP32-C3`), reads your device's live **`0x8000` partition table** + **`otadata`** to target the exact `ota_0`/`ota_1` offsets on your hardware (never touching `0x0..0x9000`, `NVS`, or `spiffs`), sequentially programs each partition, verifies the on-chip flash readback, updates `otadata` (`0xE000`), and reboots into Z1 Monitor!

### Method B: Installing via MicroSD Card (No USB Cable Needed!)
1. In `/monitor` → **📱 Xteink / Phone** → Card **#3**, click **⬇ Download SD Update Bundle (.zip)** and extract its contents to the **root** of your MicroSD card. The bundle includes:
   - `z1_cnc_monitor_<board>.bin` (Makera Z1 6-Tab CNC Shop Monitor)
   - `crosspoint_dualboot_<board>.bin` (Pre-patched CrossPoint Reader v2.0.0 with **Header Quick-Settings Dropdown → CNC Monitor** and full Plugin Hub support)
   - `crosspoint_dualboot_patch.diff` (Source patch if you build CrossPoint yourself)
   - `z1_monitor.json` (Pre-filled with your PC's LAN IP & port)
2. **Option B1 — Install BOTH prebuilt firmwares for ~2-second switching in BOTH directions (Recommended):**
   1. In your current **CrossPoint Reader**, open **Settings → System → SD Card Firmware Update** and select **`crosspoint_dualboot_<board>.bin`**. Wait ~12 seconds for it to flash into the inactive slot and reboot into Dual-Boot CrossPoint 2.0.
   2. Once rebooted, open **Settings → System → SD Card Firmware Update** a second time and select **`z1_cnc_monitor_<board>.bin`**. It flashes into the remaining slot and boots into **Makera Z1 CNC Monitor** — now both slots are loaded for instant ~2-second switching!
3. **Option B2 — Keep your existing CrossPoint build untouched:**
   - Select only **`z1_cnc_monitor_<board>.bin`** in **Settings → System → SD Card Firmware Update**. CrossPoint installs it into the inactive OTA slot and boots directly into **Makera Z1 CNC Monitor**.

### Switching Between CNC Monitor and CrossPoint Reader (~2 Seconds)
- **CNC Monitor → CrossPoint Reader:**
  - **Touchscreen (X4 Pro):** Tap or swipe down the top **Header Bar** → tap **`<-> CROSSPOINT`** (bottom-right of the Device Settings Dropdown; bottom-left is **`WEB CONFIG`**).
  - **Physical / Bezel Hold (All Models):** Hold the **Capacitive Home button** (X4 Pro), **Back button** (X4 / X4C), or **Left + Right side buttons** for **1.5 seconds**.
  - The monitor flips ESP-IDF `otadata` using CrossPoint's `OtaBootSwitch` CRC/sequence format and reboots into CrossPoint in ~2 seconds.
- **CrossPoint Reader → CNC Monitor:**
  - **With Dual-Boot CrossPoint 2.0 (`crosspoint_dualboot_<board>.bin` installed):**
    - **Touchscreen (X4 Pro):** Tap or swipe down the top **Header Bar** (opening the **Quick-Settings Dropdown** with Brightness, Warmth, Night Mode, and Orientation) → tap **`CNC Monitor`** (~2-second reboot with zero MicroSD writes!).
    - **Buttons-Only (X4 Classic / X4):** Hold **Back** on the Home screen to open the Quick-Settings Dropdown → press **Confirm** on **`CNC Monitor`**.
  - **With Unmodified Stock CrossPoint:** Keep `z1_cnc_monitor_<board>.bin` on your SD card and run *Settings → System → SD Card Firmware Update* (~12 seconds), **or** plug in USB and click **⇄ Switch Boot Slot via USB (~1 s)** inside `/monitor`.

### Building Modified CrossPoint from Source (`crosspoint_dualboot_patch.diff`)
If you customize CrossPoint Reader yourself instead of using the prebuilt `crosspoint_dualboot_<board>.bin` images in [`dist/`](./dist/), apply [`crosspoint_dualboot_patch.diff`](./crosspoint_dualboot_patch.diff) (verified against upstream `crosspoint-reader` v2.0.0 commit `177d0694013feb89e6ae93e16569df28ac819746`):

```bash
git clone -c core.autocrlf=false --recurse-submodules https://github.com/crosspoint-reader/crosspoint-reader.git
cd crosspoint-reader
git checkout 177d0694013feb89e6ae93e16569df28ac819746
git submodule update --init --recursive

# Apply the Z1 Header Quick-Settings Dropdown dual-boot patch cleanly:
git apply /path/to/crosspoint_dualboot_patch.diff

# Build your Xteink board target with PlatformIO:
pio run -e x4pro-gh_release   # Xteink X4 Pro     -> .pio/build/x4pro-gh_release/firmware.bin
pio run -e x4c-gh_release     # Xteink X4 Classic -> .pio/build/x4c-gh_release/firmware.bin
pio run -e gh_release         # Xteink X4 / X3    -> .pio/build/gh_release/firmware.bin
```

---

## Controls Reference (`800×480` Landscape)

### Touchscreen Controls (Xteink X4 Pro)
| Screen Region | Coordinates | Action |
|---|---|---|
| **Bottom Tab 0 (`OVERVIEW`)** | `x = [0..114), y = [436..480)` | Switch to **Overview** (`view=overview`) |
| **Bottom Tab 1 (`CLOCK`)** | `x = [114..228), y = [436..480)` | Switch to **Clock** (`view=clock`) |
| **Bottom Tab 2 (`TOOLS`)** | `x = [228..342), y = [436..480)` | Switch to **Tools** (`view=tools`) |
| **Bottom Tab 3 (`OPS`)** | `x = [342..457), y = [436..480)` | Switch to **Operations** (`view=ops`) |
| **Bottom Tab 4 (`PREVIEW`)** | `x = [457..571), y = [436..480)` | Switch to **Coin Preview** (`view=preview`) |
| **Bottom Tab 5 (`CAMERA`)** | `x = [571..685), y = [436..480)` | Switch to **Camera** (`view=camera`) |
| **Bottom Tab 6 (`CONTROL`)** | `x = [685..800), y = [436..480)` | Switch to **Coords & Controls** (`view=control`) |
| **Horizontal Swipe** | `y = [44..436)` | Cycle previous / next view (`0..6`) |
| **Tool-Change Alert Banner** | `y = [44..240)` (during `Tool` wait) | Acknowledge tool-change alert & stop invert flash |
| **Overview Op Rows** | `y = [300..430)` (`26 px` × 5 rows) | Select / toggle operation detail (`sel_op`) |
| **Operations (`OPS`) Rows** | `y = [86..426)` (`34 px` × 10 rows) | Select / toggle operation detail (`sel_op`) |
| **Top Header Bar / Swipe Down** | `y = [0..44)` | Open CrossPoint-style **Device Settings Dropdown** (`y = [46..472)`, keeping top header & Battery `%` visible) |
| **Preview Crosshair Toggle** | `x = [616..784), y = [56..102)` (on `PREVIEW`) | Toggle live XY crosshair overlay (`show_pos=0/1`) and immediately refresh `PREVIEW` |
| **Camera: Zoom / Glare / Auto / Refresh** | `x = [604..784), y = [56..324)` (on `CAMERA`) | Toggle **1x/2x Zoom**, toggle **Anti-Glare**, cycle **Manual / 30s / 1m / 2m / 5m**, or tap **Refresh Now** |
| **Control: Hold / Resume** | `x = [418..591), y = [98..162)` (on `CONTROL`) | Feed Hold / Cycle Resume confirmation (`POST /api/monitor/machine-action`) |
| **Control: Feed Override** | `x = [418..486)` / `[494..696)` / `[704..772)`, `y = [174..238)` | Feed **`-10%`** (`feed_down`) / **`RESET 100%`** (`feed_reset`) / **`+10%`** (`feed_up`) |
| **Control: Speed Override** | `x = [418..486)` / `[494..696)` / `[704..772)`, `y = [250..314)` | Speed **`-10%`** (`spindle_down`) / **`RESET 100%`** (`spindle_reset`) / **`+10%`** (`spindle_up`) |

### Physical Buttons (All Models)
| Button | Action |
|---|---|
| **Left / Up** | Previous view (`0..6`, or previous item inside Quick Actions / Device Settings) |
| **Right / Down** | Next view (`0..6`, or next item inside Quick Actions / Device Settings) |
| **Home Tap (X4 Pro) / Confirm** | Acknowledge active tool-change alert, or open/select **Quick Actions** / **Device Settings** |
| **Double-Tap Home / Confirm** | Open **Feed Hold / Resume** confirmation (if enabled), else cycle poll rate (`5s` / `15s` / `30s` / `1m` / `2m` / `5m`) |
| **Short-Press Power** | Toggle Warm/Cool **Frontlight** `ON` / `OFF` (preserving saved brightness %) on X4 Pro |
| **Hold Home / Back (1.5 s)** | **Return to CrossPoint Reader** (~2 s dual-boot switch) |
