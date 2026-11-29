# Makera Z1 CNC Monitor for Xteink (CrossPoint Reader)

This hybrid **CrossPoint Reader** SD plugin (`z1-monitor`) gives your **Xteink X4 Pro / X4C / X4** two zero-reflash ways to monitor your **Makera Z1 CNC** over Wi-Fi:

1. **Automatic Sleep-Screen Snapshot (`sleep.enter` → `/sleep.bmp`):**
   - Every time your Xteink reader enters sleep (pressing Power or inactivity auto-sleep timeout), CrossPoint fires `sleep.enter` **before** `SleepActivity` draws the e-ink sleep screen.
   - If battery is ≥ 20%, CrossPoint joins Wi-Fi, downloads a crisp `48,062`-byte 1-bit `480×800` uncompressed BMP directly from `z1-monitor` (`/api/monitor/sleep.bmp`) to `/sleep.bmp`, displays it edge-to-edge immediately, and powers Wi-Fi off for zero-drain deep sleep!
   - Because a sleep screen is a **static point-in-time snapshot** rather than a ticking timer, it displays:
     - **`CAPTURED 11:14 PM`** badge in the top bar so you always know when the snapshot was taken.
     - **Wall-Clock Next Tool Change Time** (e.g. **`NEXT TOOL CHANGE AT 11:42 PM`** + full tool name) and **Wall-Clock Estimated Completion Time** (e.g. **`EST. COMPLETION AT 12:28 AM`**) instead of an ambiguous duration countdown.
     - High-contrast **`TOOL CHANGE REQUIRED NOW — LOAD T#`** alert when paused for a manual Tool Change.
2. **On-Device Live Job Catalog (*Home → Plugins → Makera Z1 Monitor*):**
   - Open the plugin anytime while awake to browse live CNC state, Feed & Speed overrides, ordered tool schedule, and operation progress (`/api/monitor/crosspoint/catalog.json` & `/detail`).
   - **Force Reload `.nc` from CNC via Catalog `Fetch`:** Highlight **`[ACTION] Force Reload .NC (...)`** on Page 1 of the catalog and press **Fetch** to force Z1 Monitor to re-download and select a fresh `.nc` timeline directly from the Makera Z1 SD card (`/api/monitor/crosspoint/detail?item=force-reload-nc&fetch=1`). Multi-megabyte transfers continue in the background so CrossPoint never stalls, and opening **Details** displays instructions without starting an SD transfer.

---

## Quick Setup (Stock CrossPoint Reader — Zero Firmware Flashing)

### Step 1A (Recommended) — Install & Update Over Wi-Fi via CrossPoint Plugin Hub

`z1-monitor` serves a built-in **CrossPoint Plugin Hub** v1 custom repository directly on your LAN so you never have to pull the MicroSD card or upload individual files manually:

1. Start Z1 Monitor (`python run.py` or `python -m z1_monitor`) and open `http://localhost:8421/monitor` → **📱 Xteink / Phone** to copy your **CrossPoint Plugin Hub Repo** URL:
   ```text
   http://<z1-monitor-lan-ip>:8421/api/monitor/crosspoint/hub/catalog.json
   ```
2. On your Xteink reader, turn on Wi-Fi / File Transfer and open `http://<reader-ip>/plugins` in any browser.
3. Open **Plugin Hub**, expand **Custom catalogs**, paste `http://<z1-monitor-lan-ip>:8421/api/monitor/crosspoint/hub/catalog.json`, and click **Add catalog**.
4. Find **Makera Z1 CNC Monitor** (`z1-monitor`) and click **Install**:
   - **Zero-config first install:** Z1 Monitor dynamically pre-fills `config.json` with your server's detected numeric LAN IPv4 address and port (`8421`) on first install!
   - **Safe updates & reinstalls:** Whenever you click **Update** or **Reinstall** in Plugin Hub, your existing `config.json` on the SD card (`host`, `port`, `orient`, `fmt`) is automatically preserved while `manifest.json`, `device.json`, `plugin.js`, and `README.md` are updated.
   - **Instant local updates & auto-versioning:** Whenever any plugin file changes (`plugin.js`, `device.json`, `config.json`, `README.md`, or metadata fields in `manifest.json`), Z1 Monitor automatically increments the patch version (for example `1.2.0` → `1.2.1`) based on plugin file hashes on server startup and on catalog/download requests — manual `manifest.json` version edits are only needed when you want a minor or major version bump! Click **Refresh selected catalog** in Plugin Hub anytime to bypass the 15-minute catalog cache and pick up local plugin updates immediately without manual SD file uploads.

### Step 1B (Offline Fallback) — Manual Plugin `.zip` Extract to MicroSD

1. Open `http://localhost:8421/monitor` → **📱 Xteink / Phone** and click **⬇ Download `z1-monitor` Plugin (`.zip`)** (`/api/monitor/crosspoint/plugin.zip`).
   - Z1 Monitor automatically pre-fills `config.json` inside the `.zip` with your PC's detected **LAN IPv4 address** and port (`8421`)!
2. Extract the `z1-monitor/` folder onto your Xteink MicroSD card at:
   ```text
   /.crosspoint/plugins/z1-monitor/
     ├── manifest.json
     ├── device.json
     ├── config.json
     ├── plugin.js
     └── README.md
   ```
   *(CrossPoint also scans `/plugins/z1-monitor/`. Keep the folder name `z1-monitor` — CrossPoint requires event-plugin folder names ≤ 23 bytes.)*

### Step 2 — Configure CrossPoint Sleep Settings (Important!)

Either on the reader directly:
1. **Settings → Connectivity → Plugins → Enabled**
2. **Settings → Display → Sleep Screen → Custom** (`sleepScreen = 2`, which reads `/sleep.bmp` first whether sleeping from Home or from inside a book — note that *Cover + Custom* shows the book cover when sleeping from an open book)
3. **Settings → Display → Quick Resume on Timeout → Off** (`quickResumeSleepScreen = 0`)
   - **Why this matters:** When **Quick Resume on Timeout** is **On**, inactivity auto-sleep (`fromTimeout == true`) still runs `sleep.enter` and downloads `/sleep.bmp`, **but `SleepActivity` skips `/sleep.bmp` and draws only a small moon icon in the bottom-left corner** over the frozen screen! Turning **Quick Resume on Timeout** **Off** makes both manual Power sleep and auto-sleep timeout render `/sleep.bmp`.

Or in one click from CrossPoint's built-in File Transfer / Join Network web UI (`http://<reader-ip>/plugins`):
- Open **Makera Z1 CNC Monitor**, verify your `z1-monitor` IPv4 & orientation (`landscape`, `landscape_ccw`, or `portrait`), click **Activate Custom Sleep Screen** (automatically sets `sleepScreen: 2` **and** `quickResumeSleepScreen: 0` via `POST /api/settings` and verifies both settings live), and click **Sync Sleep Screen Now** to test immediately!

---

## Important Configuration & Firmware Notes

- **Use an IPv4 Address (NOT `.local` mDNS):** During CrossPoint's pre-sleep `sleep.enter` Wi-Fi drain, mDNS is not started. Always set `"host"` in `config.json` to a numeric LAN IPv4 address (for example `"192.168.1.42"`).
- **Silent Pre-Sleep Sync (No `"toast"` Popup):** `device.json` intentionally omits `"toast"` on `sleep.enter`. CrossPoint's `SleepActivity` immediately displays `"Going to sleep"` and clears the e-ink panel before painting `/sleep.bmp` (and in retained-frame modes such as Quick Resume or Transparent Custom, any `sleep.enter` toast popup box would remain burned onto the sleeping screen).
- **Battery Percentage on Unmodified CrossPoint Firmware:**
  - Unmodified stock CrossPoint firmware does not draw a native battery indicator in `SleepActivity` on Xteink X4 / X4C / X4 Pro (`Hide Battery %` and `Status Bar → Battery` apply only while awake), nor does it include battery level in `sleep.enter` variables, `PluginHttp` headers, or `GET /api/status` (it only gates `sleep.enter` Wi-Fi sync on device battery `≥ 20%`).
  - `z1-monitor`'s `/api/monitor/sleep.bmp` and `/api/monitor/sleep.png` accept optional `?bat=<0..100>` to render a crisp 1-bit battery badge in the header whenever battery percentage is supplied (for example via `/api/plugin-jobs` `sync-sleep` with `{"bat": 84}`, or automatically if a CrossPoint build exposes `battery` / `batteryPercentage` on `/api/status`).
- **`config.json` Format (`≤ 2 KB`):** Keep all values as JSON strings or integers:
  ```json
  {
    "host": "192.168.1.42",
    "port": 8421,
    "orient": "landscape",
    "fmt": "12h"
  }
  ```
  - `orient`: `"landscape"` (90° CW into `480×800` BMP so landscape fills X4 edge-to-edge), `"landscape_ccw"` (90° CCW), or `"portrait"` (upright `480×800`).
  - `fmt`: `"12h"` (`11:14 PM`) or `"24h"` (`23:14`).

---

## Optional: Dedicated Live Auto-Refreshing `ota_1` Dual-Boot Firmware

If you also want hands-free partial-refresh updates while awake (including live on-device battery readings) across all 6 interactive views (`OVERVIEW` | `CLOCK` | `TOOLS` | `OPS` | `PREVIEW` | `CONTROL`), see `xteink_firmware/` to install the dual-boot `ota_1` firmware alongside CrossPoint Reader (`ota_0`).
