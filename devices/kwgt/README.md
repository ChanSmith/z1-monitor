# KWGT Android Home Screen Widget (`z1-monitor`)

Importable **single-row** KWGT widget preset showing the critical Makera Z1 telemetry at a glance:
- **Left:** Machine state (`RUN · 42%`, `TOOL SWAP!`, `IDLE`, or `OFFLINE`) + active job name.
- **Right:** Next tool-change wall-clock time & countdown (`Swap T2 @ 4:12 PM (0:02:05)` or `INSERT T2 NOW`) + job completion wall-clock time & remaining duration (`Done @ 4:19 PM (0:07:20)`).
- **Tap action:** Opens `http://<server>/monitor` directly in your browser/PWA.

---

## Files
- [`z1_monitor_row.kwgt`](./z1_monitor_row.kwgt) — Ready-to-import KWGT preset archive (`preset.json` at zip root).
- [`build_kwgt.py`](./build_kwgt.py) — Deterministic generator script if you want to customize or rebuild `z1_monitor_row.kwgt`.

---

## Import & Setup on Android

1. Copy `devices/kwgt/z1_monitor_row.kwgt` to your phone (e.g. `/sdcard/Kustom/widgets/` or `Downloads`).
2. Add a **4×1** (or **4×2**) **KWGT** widget to your Android home screen and tap it to open the KWGT editor.
3. Tap the **Folder / Import** icon → select `z1_monitor_row.kwgt`, then load it from **Library**.
4. Open the **Globals** tab in KWGT and set **`server`** (`Z1 Monitor URL`) to your PC's numeric LAN IPv4 and port, e.g.:
   ```text
   http://192.168.1.100:8421
   ```
   *(Do not add a trailing slash.)*
5. Tap **Save** (floppy/checkmark icon) in the top-right corner.

> **Refresh tip:** KWGT caches `wg()` HTTP responses on its own widget update interval (typically every 1–5 minutes or on screen wake) to preserve battery. You can adjust **Network Refresh** in KWGT **Settings → General → Network Refresh** if you want faster LAN updates during active cuts.
