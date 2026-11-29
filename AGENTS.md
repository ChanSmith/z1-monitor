# AGENTS.md — Makera Z1 Monitor & Multi-ESP32 Display Project Rules

These architectural rules, hardware protocol invariants, and conventions apply to all development in `z1-monitor`.

---

## 1. Project Overview & Directory Map

`z1-monitor` is a standalone FastAPI server (default port **`8421`**, configurable via `Z1_MONITOR_PORT`) that connects directly to a **Makera Z1 CNC** over LAN TCP `:2222` + UDP `:3333`, pairs live machine execution with `.nc` G-code timelines for accurate feed-override-scaled countdowns and tool-change alerts, and serves multiple companion UIs (Phone/Desktop Web PWA + pluggable ESP32 displays).

- **`z1_monitor/core/` — 100% Device-Agnostic CNC Core (NO board-specific display rendering here!)**
  - `models.py`: Dataclasses for connection, telemetry, job/segment/tool-stage progress, SD transfers, and companion metadata.
  - `protocol.py`: Pure-stdlib Makera Z1 binary framing (`0x8668..0x55AA`), `PoliteCoexistenceTracker`, UDP `:3333` scanner, and SD `0xB0..0xB6` downloader.
  - `timeline.py`: `.nc` G-code parser (`JobTimeline`, `parse_nc_timeline`) extracting operations, tool changes, embedded thumbnails, and per-line motion durations.
  - `service.py`: `MonitorService` state machine, adaptive background polling, built-in demo simulator, `.z1_monitor_cache/monitor_connection.json` persistence, and non-blocking pub/sub listeners (`add_listener` / `remove_listener`).
  - `router.py`: Device-agnostic routes ONLY (`/monitor`, PWA manifest/icons/SW, `/api/monitor/{status,summary,displays,sd-files,sd-download,jobs,connect,disconnect,load-nc,select-job,machine-action,demo}`, and real-time `WS /api/monitor/ws`).
- **`z1_monitor/displays/` — Pluggable Server-Rendered Display Adapters**
  - `__init__.py`: `DisplayAdapterSpec` dataclass, `DEFAULT_DISPLAY_ADAPTERS` registry, and `mount_display_adapters(...)`.
  - `xteink_eink.py`: Pure-NumPy `800x480` 1-bit MSB-first renderer + `/api/monitor/eink.{bin,png}` sub-router for Xteink X4 / X4C / X4 Pro.
  - `crosspoint.py`: CrossPoint Reader `/api/monitor/sleep.{bmp,png}`, `/api/monitor/crosspoint/{catalog.json,detail,plugin.zip}`, and `/api/monitor/crosspoint/hub/*` Plugin Hub v1 repo (`CROSSPOINT_PLUGIN_DIR = <repo_root>/devices/xteink_crosspoint_plugin`).
- **`z1_monitor/{__init__,models,protocol,timeline,service,eink,router,app,__main__}.py`**
  - Top-level app factory (`create_app(..., enable_displays=True)`), CLI entrypoint (`python -m z1_monitor`), and thin re-export shims preserving backward-compatible imports.
- **`static/{monitor.html, monitor.js, monitor.css}`**
  - Zero-dependency ES-module Web & Mobile PWA UI (`/monitor`), also runnable 100% client-side in Standalone WebSerial mode (`static/z1_standalone.js`).
- **`devices/` — ESP32 Firmware, Plugins & Hardware Guides**
  - `devices/README.md`: Hardware & protocol integration guide for new ESP32 boards.
  - `devices/xteink_firmware/`: PlatformIO ESP32-C3 6-tab touchscreen firmware (`x4pro`, `x4c`, `x4`).
  - `devices/xteink_crosspoint_plugin/`: Stock CrossPoint Reader event plugin (`manifest.json`, `plugin.js`, `config.json`, `.version_state.json`).
- **`tests/test_monitor.py`**: End-to-end unit and integration suite (`pytest -q`).

---

## 2. Critical Makera Z1 Hardware Protocol Invariants (`z1_monitor/core/protocol.py`)

Never violate these empirically verified Makera Z1 firmware (`Carvera_Community` / Makera controller) rules:

1. **Binary Frame Envelope (`:2222` TCP):**
   - `0x86 0x68 | PTYPE (1B) | LEN (uint16 BE) | PAYLOAD (LEN B) | CRC16-XMODEM (uint16 BE over PAYLOAD only) | 0x55 0xAA`.
2. **NO `\r\n` on `0xA2` (`PTYPE_CTRL_MULTI`) Commands:**
   - Multi-byte control commands (`progress`, `model`, `ls -s /sd/gcodes`) MUST be sent as exact ASCII bytes with **NO trailing `\r` or `\n`**. Appending `\r\n` breaks command matching on Z1 firmware.
   - Single-byte realtime control (`0xA1` `PTYPE_CTRL_SINGLE`): `?` (`0x3F` status poll), `!` (`0x21` feed hold), `~` (`0x7E` cycle resume).
3. **Polite Coexistence with Makera Studio (`PoliteCoexistenceTracker`):**
   - Makera Z1 supports simultaneous TCP `:2222` clients, and Makera Studio checks `BUSY` flags on UDP `:3333` only when opening a new connection.
   - When unsolicited frames or Studio file transfers (`0xB0..0xB6` / `0x90..0x92`) appear on `:2222`, `PoliteCoexistenceTracker` immediately enters passive mode and suppresses `0xA2` commands so Studio transfers are never disturbed.
   - **NEVER** connect to port `:82` (single-client camera WebSocket; connecting kicks Makera Studio's camera feed).
4. **Console `\x01` Space Decoding (`0x83` `ls -s /sd/gcodes`):**
   - Z1 firmware replaces spaces inside filenames and sizes with `\x01` in console responses; `parse_sd_ls_output` decodes `\x01` back to spaces while ignoring directories and hidden `.` files.
5. **SD Card Download (`0xB0..0xB6`) Sliding Timeouts & Rejection Handling:**
   - `download_sd_file` enforces a **sliding per-block timeout** (resetting deadline on every valid `0xB2` data chunk) so multi-megabyte `.nc` reliefs never trip a fixed wall-clock cap, while stalled sockets fail fast and auto-retry with fresh TCP reconnects.
   - Immediate firmware rejections (e.g., `E_STATES` when busy or missing file) raise **`Z1TransferRejectedError`**, which MUST NOT blind-retry (`HTTP 409` on `/api/monitor/sd-download`).

---

## 3. Adaptive Polling & Auto-Reconnect Persistence (`z1_monitor/core/service.py`)

- **3-Tier Adaptive TCP Polling:**
  - **`2.0 s`** when an interactive `/monitor` browser tab or `WS /api/monitor/ws` client is active (`X-Z1-UI != "0"` within the last `15 s`).
  - **`5.0 s`** in the background when a CNC job is actively running/paused (`Run`, `Hold`, `Tool`, `Door`).
  - **`12.0 s`** in the background when the CNC is `Idle` (`X-Z1-UI: 0` / `?ui=0` companion polls do NOT wake `2.0 s` interactive polling).
- **Persistent Auto-Reconnect:**
  - Saved atomically to `.z1_monitor_cache/monitor_connection.json` (override folder with `Z1_MONITOR_CACHE_DIR`).
  - When `desired_connected` is `true` and the Z1 is powered off, `MonitorService` backs off exponentially (`2 s -> 30 s`) and triggers an **instant wake** the moment `Z1DiscoveryScanner` hears a matching UDP `:3333` broadcast.
  - In unit tests, always instantiate isolated `MonitorService(start_discovery=False)` (or pass `tmp_path / "conn.json"`) so tests never touch `.z1_monitor_cache/monitor_connection.json`.

---

## 4. Web UI, CrossPoint & Testing Invariants

1. **Strict `108 == 108` DOM ID Parity (`static/monitor.html` <-> `static/monitor.js`):**
   - Every `$("id")` / `getElementById("id")` in `static/monitor.js` must exist in `static/monitor.html` and vice versa. Whenever adding or removing an `id` in HTML, update `els` in `static/monitor.js` in lockstep.
   - Keep top-level helpers in `static/monitor.js` safe for Node `vm.createContext` unit tests (do not assume `new URL(...)` exists on the VM global object when `window.location` is mocked).
2. **Zero `"M6"` Strings in User-Facing Copy:**
   - Use plain human terminology (`Tool Change`, `Tool Swap`, `Paused for Tool Swap`) — never raw G-code `M6` jargon in `static/monitor.{html,js}`, `z1_monitor/displays/*`, or `devices/*` UI strings.
3. **CrossPoint Plugin Versioning (`devices/xteink_crosspoint_plugin/`):**
   - After editing any file listed in `devices/xteink_crosspoint_plugin/manifest.json["files"]`, run `sync_crosspoint_plugin_version` so `manifest.json["version"]` and `.version_state.json` stay synchronized, and keep `config.json` values strictly `str` or `int` (`<= 2048 B`, trailing `\n`).
4. **No-Cache Static & API Headers:**
   - `/`, `/monitor`, `/static/*`, and all `/api/monitor/*` endpoints serve `Cache-Control: no-store, no-cache, must-revalidate, max-age=0`.

---

## 5. Step-by-Step Recipe: Adding a New ESP32 Display App

### Option A — Direct JSON / WebSocket Client (Recommended for Color TFT / AMOLED / LVGL / LovyanGFX)
Best for **ESP32-S3-Box-3**, **Waveshare ESP32-S3 Touch LCD / AMOLED**, **LilyGO T-Display-S3**, **M5Stack CoreS3 / Dial**, and **CYD (ESP32-2432S028R)** where the ESP32 renders smooth 60 fps vector/LVGL widgets locally:
1. Create `devices/<board_slug>/` with its `platformio.ini`, `src/`, and `README.md` (zero server Python changes required!).
2. Connect to **`WS ws://<server-ip>:8421/api/monitor/ws`** for instant state/telemetry push frames (`< 1.2 KB` compact JSON per frame + 1 s heartbeat during active cuts), or poll **`GET http://<server-ip>:8421/api/monitor/summary`** (`X-Z1-UI: 0` behavior is built in).
3. Send Hold / Resume actions either over the WebSocket (`{"action":"hold"}` / `{"action":"resume"}`) or via `POST /api/monitor/machine-action`.
4. Document pinouts, flash instructions, and `config.json` / NVS setup in `devices/<board_slug>/README.md` and list the board in `devices/README.md`.

### Option B — Custom Server-Rendered Display Adapter (`z1_monitor/displays/<board>.py`)
Best for **ultra-low-power 1-bit / 4-gray E-Ink panels** or **thin framebuffer clients** where Python/NumPy renders exact bitmaps on the PC:
1. Create `z1_monitor/displays/<board>.py` exposing `create_<board>_router(service: Optional[MonitorService] = None) -> APIRouter` with endpoints under `/api/monitor/<board>/...` (import telemetry/models from `..core.models` and `..core.service` — keep `z1_monitor/core/` 100% device-agnostic!).
2. Register a `DisplayAdapterSpec(id="<board>", name="...", description="...", endpoints=(...,), router_factory=create_<board>_router)` in `DEFAULT_DISPLAY_ADAPTERS` inside `z1_monitor/displays/__init__.py`. It will automatically mount in `create_app()` and appear in `GET /api/monitor/displays`.
3. Add companion firmware/plugin sources under `devices/<board>/` and add unit tests in `tests/test_monitor.py` verifying both `enable_displays=True` and `enable_displays=False`.
