# Companion Hardware & Multi-ESP32 Display Developer Guide

`devices/` houses companion firmware and plugins that turn standalone e-readers, ESP32 touchscreens, round rotary displays, and shop pendants into dedicated **Makera Z1 CNC** monitors talking to the `z1-monitor` server (`http://<server-lan-ip>:8421` by default).

The `z1-monitor` backend separates **device-agnostic CNC telemetry & timeline APIs** (`z1_monitor/core/`) from **pluggable display adapters** (`z1_monitor/displays/`), making it straightforward to add new ESP32 boards either **purely on-device** (consuming `< 1.2 KB` JSON over HTTP or WebSocket) or **with a thin server-side framebuffer adapter**.

---

## Directory Overview

| Folder | Target Hardware | Transport & Endpoints | Description |
|---|---|---|---|
| [`xteink_firmware/`](./xteink_firmware/) | **Xteink X4 Pro** (`ESP32-S3` + GT911 touch + CW2017 + frontlight), **Xteink X4 Classic** (`ESP32-S3`), **Xteink X4 / X3** (`ESP32-C3`) | `GET /api/monitor/eink.bin` (48,000 B 1-bit stream + `X-Z1-*` headers), `GET /api/monitor/summary` (offline/local C++ fallback), `POST /api/monitor/machine-action` | Dedicated dual-boot (`ota_1`) 800×480 e-ink shop monitor alongside CrossPoint Reader (`ota_0`), with 6 interactive views, calm `30s` default refresh, silent 2× invert flash on tool-change pause, and ~2s dual-boot slot switching. |
| [`xteink_crosspoint_plugin/`](./xteink_crosspoint_plugin/) | Stock **CrossPoint Reader** on Xteink X4 Pro / X4C / X4 (zero firmware flashing) | `GET /api/monitor/sleep.bmp` (`48,062` B 1-bit BMP on `sleep.enter`), `GET /api/monitor/sleep.png`, `GET /api/monitor/crosspoint/*`, `GET /api/monitor/crosspoint/hub/catalog.json` | Stock CrossPoint SD/Hub plugin (`z1-monitor`) providing automatic pre-sleep CNC wall-clock snapshots (`/sleep.bmp`) and an on-device live job catalog + one-click Custom Sleep Screen configurator. |
| [`kwgt/`](./kwgt/) | **Android Home Screen** (KWGT Kustom Widget Maker) | `GET /api/monitor/summary` | Importable single-row KWGT preset (`z1_monitor_row.kwgt`) showing machine state, `%`, job title, next tool-change time, and completion time. |
| [`android_widget/`](./android_widget/) | **Android Home Screen** (Standalone APK, Android 8+) | `GET /api/monitor/summary` | Standalone native Kotlin Android app + single-row `4×1` home screen widget (`Z1WidgetProvider`) with tap-to-refresh and auto-polling during active cuts. |
| [`esp32_pendant/`](./esp32_pendant/) | **ESP32-S3 Pendant PoC** (`ESP32-S3-N16R8`) | Direct Z1 `TCP :2222` + `UDP :3333` + `GET /api/monitor/status?ui=0` + `UDP :8422` (`z1_event: 1` push wakeups) | Standalone-capable pendant with `0x81` telemetry, `0xA1` Hold/Resume/Overrides, `PoliteCoexistenceTracker` backoff, calm `60s`/`180s` PC polls with `< 100 ms` UDP `:8422` big-change wakeups, Web UI, and USB serial console. |
| [`esp32_touch_7/`](./esp32_touch_7/) | **Waveshare ESP32-S3-Touch-LCD-7** (`800×480` RGB565 + GT911 + CH422G; extensible to `1024×600`+) | `GET /api/monitor/summary` + `UDP :8422` (`z1_event: 1`) + `POST /api/monitor/machine-action` + `GET /api/monitor/eink.bin?view=preview&show_pos=0` | Zero-bloat 6-tab interactive color touch monitor driven by shared resolution-scalable layout [`shared/z1_touch_layout.h`](./shared/z1_touch_layout.h), Dark/Light themes, live XY preview crosshair, on-demand LAN/SoftAP Web Config + `/ota`, and `ScopedRgbFlashGuard`. |
| [`shared/z1_touch_layout.h`](./shared/z1_touch_layout.h) | **Shared Touch Layout Header** (`C++17`, auto-generated from `z1_monitor/displays/touch_layout.py`) | Compile-time `-I../shared` | Single source of truth for the 6-tab bar, header, preview crosshair toggle, and dynamic Control tab buttons with `scaleRect()` and `scaleFontPx()` helpers for `800×480`, `1024×600`, `1280×800`, and larger touchscreens. |
| `devices/<your_board>/` | **ESP32-2432S028 (CYD)**, **Waveshare / LilyGO T-Display / AMOLED**, **M5Stack Dial / CoreS3**, **ESP32-S3-Box**, etc. | `WS /api/monitor/ws` or `GET /api/monitor/summary` + `POST /api/monitor/machine-action` (+ optional `z1_monitor/displays/<board>.py`) | Add new PlatformIO / ESP-IDF / Arduino projects here following the contracts below. |

---

## Existing Companion Targets

### 1. `xteink_firmware/` — Dual-Boot 800×480 E-Ink Shop Monitor
- **PlatformIO environments:** `[env:x4pro]` (primary), `[env:x4c]`, `[env:x4]`.
- **MicroSD configuration (`/z1_monitor.json`):**
  ```json
  {
    "host": "192.168.1.100",
    "port": 8421,
    "poll_sec": 30,
    "allow_machine_actions": false
  }
  ```
  Automatically imports saved Wi-Fi credentials from CrossPoint's `/.crosspoint/wifi.json` (or ESP32 NVS) when `ssid`/`password` are omitted.
- **Build commands:**
  ```powershell
  cd devices/xteink_firmware
  pio run -e x4pro -e x4c -e x4
  ```
  See [`xteink_firmware/README.md`](./xteink_firmware/README.md) for SD OTA installation and touch/button controls.

### 2. `xteink_crosspoint_plugin/` — Stock CrossPoint Reader Plugin (`z1-monitor`)
- **Zero-reflash install via CrossPoint Plugin Hub:** Add `http://<server-lan-ip>:8421/api/monitor/crosspoint/hub/catalog.json` under **Plugin Hub → Custom catalogs** on your reader (`http://<reader-ip>/plugins`). `z1-monitor` pre-fills `config.json` with your server's numeric LAN IPv4 and port (`8421`) and auto-bumps patch versions whenever plugin files change.
- **Offline `.zip` install:** Download from `GET /api/monitor/crosspoint/plugin.zip` and extract `z1-monitor/` to `/.crosspoint/plugins/z1-monitor/`.
- See [`xteink_crosspoint_plugin/README.md`](./xteink_crosspoint_plugin/README.md) for sleep-screen settings (`sleepScreen: 2`, `quickResumeSleepScreen: 0`).

---

## Building New ESP32 Display Apps (CYD, Waveshare, LilyGO, M5Stack, S3-Box)

Most color TFT, IPS, OLED, AMOLED, and round rotary ESP32 boards (such as **ESP32-2432S028 "Cheap Yellow Display"**, **Waveshare ESP32-S3-Touch-LCD / AMOLED**, **LilyGO T-Display-S3 / T-RGB**, **M5Stack Dial / CoreS3**, and **ESP32-S3-Box-3**) have hardware SPI/QSPI/RGB panels driven at 30–60 FPS by **LVGL** or **LovyanGFX**.

For these boards, **no server-side Python changes are required** — build directly against the three core endpoints below.

> **LAN Networking Tip for ESP32:** Always configure numeric LAN IPv4 addresses (e.g. `192.168.1.100:8421`) or provide an IPv4 fallback rather than relying solely on `.local` mDNS, and disable HTTP keep-alive reuse across long sleep intervals.

---

### 1. Compact Telemetry Polling: `GET /api/monitor/summary` (`< 1.2 KB`)

Designed specifically to fit inside a static `2048`-byte ESP32 SRAM buffer with zero PSRAM required (`Content-Type: application/json`, guaranteed `< 1,200` bytes).

#### Example Response
```json
{
  "m": true,
  "st": "Run",
  "t": 1,
  "tt": 3,
  "t_name": "3.175mm (1/8\") Flat Endmill",
  "rpm": 12000,
  "ov": 100,
  "sov": 100,
  "pct": 42,
  "elap": 318,
  "rem": 440,
  "job": "Liberty Medallion 40mm - OBVERSE",
  "op": "Adaptive Roughing",
  "tc_wait": false,
  "tc_has": true,
  "tc_eta": 125,
  "tc_t": 2,
  "tc_name": "1.0mm Tapered Ball Nose",
  "tc_left": 2,
  "wx": 4.25,
  "wy": -3.125,
  "wz": -0.45,
  "stock_d": 40.0,
  "tools": [
    {"t": "T1", "name": "3.175mm (1/8\") Flat Endmill", "eta": "02:05", "st": 1},
    {"t": "T2", "name": "1.0mm Tapered Ball Nose", "eta": "03:40", "st": 0},
    {"t": "T3", "name": "0.2mmx30° Engraving V-Bit", "eta": "01:35", "st": 0}
  ],
  "ops": [
    {"t": 1, "name": "Face Blank Top", "eta": 0, "done": true, "active": false},
    {"t": 1, "name": "Adaptive Roughing", "eta": 125, "done": false, "active": true},
    {"t": 2, "name": "3D Relief Finishing", "eta": 220, "done": false, "active": false},
    {"t": 3, "name": "Rim Micro Engraving", "eta": 95, "done": false, "active": false}
  ]
}
```

#### Field Reference
| Key | Type | Concept / Role | Description |
|---|---|---|---|
| `m` | `bool` | Machine connected | `true` when connected to live Z1 TCP `:2222` or active Demo simulator; `false` when disconnected. |
| `st` | `string` | Machine state (`st`) | `"Disconnected"`, `"Idle"`, `"Run"`, `"Hold"`, `"Pause"`, `"Tool"` (paused for manual tool swap), `"Alarm"`, `"Home"`, `"Check"`. |
| `pct` | `int` | Job progress % (`pct`) | Overall job completion percentage (`0..100`). |
| `elap` | `int` | Elapsed seconds (`el_s`) | Monotonically clamped elapsed run time in seconds (`>= 0`). |
| `rem` | `int` | Remaining seconds (`rem_s`) | Feed-override-scaled estimated time remaining for the entire job in seconds (`>= 0`). |
| `tc_wait` | `bool` | Tool-swap alert (`alert`) | **`true` when the Z1 is actively paused waiting for a manual tool change** (`st == "Tool"` or timeline tool-wait). Trigger visual/audible shop alerts on `false -> true`! |
| `tc_has` | `bool` | Upcoming swap exists | `true` if another tool change remains later in the loaded job. |
| `tc_eta` | `int` | Next tool-swap ETA (`swap_s`) | Feed-override-scaled seconds until the next tool change (`0` when `tc_wait == true` or `tc_has == false`). |
| `tc_t` | `int` | Next tool number (`nt`) | Tool number (`1..99`) required at the current/next swap (`0` if none). |
| `tc_name` | `string` | Next tool name (`nt`) | Truncated (`<= 28` chars) tool description for `T<tc_t>`. |
| `tc_left` | `int` | Swaps remaining | Count of remaining tool changes in the job. |
| `op` | `string` | Active operation (`op`) | Current toolpath/operation name (`<= 30` chars, extension- & `[T#]`-stripped). |
| `job` | `string` | Job title | Clean job title (`<= 34` chars, never ends in `.nc`). |
| `t` | `int` | Active tool (`tl`) | Currently loaded spindle tool number (`0` if unknown). |
| `tt` | `int` | Total tools | Total distinct tool stages in the loaded job. |
| `t_name` | `string` | Active tool name (`tl`) | Currently active tool description (`<= 34` chars). |
| `wx`, `wy`, `wz` | `float` | Work coords (`x/y/z`) | Work coordinates `(X, Y, Z)` in `mm` rounded to `0.001 mm`. |
| `rpm` | `int` | Spindle speed (`rpm`) | Live spindle RPM (`0..25000`). |
| `ov` | `int` | Feed override % (`f_ov`) | Live feedrate override percentage (`100` = nominal). |
| `sov` | `int` | Spindle override % | Live spindle speed override percentage (`100` = nominal). |
| `stock_d` | `float` | Stock diameter (mm) | Workpiece blank diameter in `mm` (default `40.0`). |
| `tools` | `array` | Ordered tool stages | Up to `6` windowed items: `{"t": "T1", "name": "...", "eta": "MM:SS", "st": 0\|1\|2}` (`0`=upcoming, `1`=active/waiting, `2`=completed). |
| `ops` | `array` | Windowed operations | Up to `8` windowed items around the active op: `{"t": 1, "name": "...", "eta": 125, "done": false, "active": true}`. |

> **Calm Polling Note:** Calling `/api/monitor/summary` intentionally does **not** wake `MonitorService` out of its calm background TCP `:2222` polling mode (`5.0s` while running, `12.0s` while idle), so leaving multiple ESP32 displays running 24/7 never chatters on the CNC controller.

---

### 2. Real-Time Push & Action Stream: `WS /api/monitor/ws`

For 30–60 FPS color TFT / AMOLED / rotary-encoder displays (LVGL / LovyanGFX) where you want instant DRO coordinate updates, instant tool-change alerts, and zero HTTP connection-setup overhead:

- **URL:** `ws://<server-lan-ip>:8421/api/monitor/ws`
- **Server → ESP32 (JSON text frames):**
  - Sends an **immediate initial compact summary JSON** (`service.get_compact_summary()`, identical `< 1.2 KB` schema above) upon WebSocket handshake.
  - Pushes fresh compact summary JSON automatically whenever live CNC telemetry, connection state, SD transfer progress, or demo state changes (plus a periodic heartbeat so stale Wi-Fi links are detected promptly).
- **ESP32 → Server (JSON text frames):**
  - Send machine control actions over the same open WebSocket without opening a separate HTTP POST socket:
    ```json
    {"action": "hold"}
    ```
    ```json
    {"action": "resume"}
    ```
  - The server executes `service.machine_action(...)` and replies with a JSON ack frame (`{"ok": true, "type": "action_result", "action": "hold", ...}` or `{"ok": false, "error": "..."}`), followed immediately by the updated summary push.

---

### 3. Low-Power UDP "Big-Change" Push Wakeups: `UDP :8422` (`z1_event: 1`)

For calm, low-refresh-rate companions (such as RGB/e-ink shop pendants polling HTTP every `60 s` during cuts or `180 s` while idle) that want **sub-100 ms state, tool-swap, and job-change wakeups** with **zero persistent TCP socket overhead** and **zero packet chatter during normal cutting ticks**:

- **Default UDP Port:** `8422` (configurable on the server via `Z1_MONITOR_NOTIFY_PORT`).
- **Automatic Client Registration (`X-Z1-Notify-Port`):**
  - Whenever a LAN companion requests `/api/monitor/status`, `/api/monitor/summary`, `/api/monitor/displays`, or any companion display endpoint, `z1-monitor` automatically records `client_ip -> (port, last_seen)` in a bounded `32`-client table (`1200 s` / `20 min` TTL).
  - Clients may pass `X-Z1-Notify-Port: <1024..65535>` on HTTP `GET` polls to register a custom UDP listener port (or `X-Z1-Notify-Port: 0` to opt out).
  - Live diagnostics (`udp_port`, `enabled`, `tracked_clients`, `boot`, `seq`, `last_reason`) are exposed on `GET /api/monitor/displays` under `"notifications"`.
- **Hybrid Unicast + Subnet Broadcast + Polite Repeat:**
  - On each big-change transition, `z1-monitor` sends a single-line UTF-8 JSON datagram (`<= 220 B`) via **unicast** to every non-expired tracked client **plus** LAN subnet broadcast (`<lan_prefix>.255:8422`, falling back to `255.255.255.255:8422`).
  - Exactly `180 ms` later, `z1-monitor` transmits **one repeat copy of the identical datagram** (carrying the same `boot` and `seq`) so a dropped 802.11 frame never misses an alert.
- **Exact JSON Datagram Schema (`<= 220 B`):**
  ```json
  {"z1_event":1,"boot":"a1b2c3d4","seq":12,"reason":"tool_change","mode":"live","connected":true,"state":"Tool","job":"helmet_reverse.nc","tool":7,"target_tool":15,"waiting_tool":true}
  ```
  - `z1_event`: `1` (protocol version integer).
  - `boot`: 8-char random hex server boot ID (so clients accept `seq = 1` seamlessly after a `z1-monitor` restart).
  - `seq`: monotonically increasing integer (`1, 2, ...`) per big-change event. **Deduplicate on `(boot, seq)`:** accept when `seq > 0` and `(boot != last_boot || seq > last_seq)`.
  - `reason`: `"connection_change"`, `"job_started"`, `"job_completed"`, `"tool_change"`, `"state_change"`, `"job_loaded"`, `"job_reloaded"`, or `"override_change"` (coalesced over `0.4 s`).
  - Routine cutting progress ticks (`played_lines`, `file_pct`, `elapsed_sec`, `wpos`, `rpm`, SD block transfers) and staged mid-cut `cached_only=true` uploads **never** emit UDP wakeups.

---

### 4. Machine Feed Hold & Cycle Resume: `POST /api/monitor/machine-action`

Triggers Smoothieware / Makera Z1 real-time Feed Hold (`0xA1 '!'`) or Cycle Resume (`0xA1 '~'`) over TCP `:2222` (and works identically against the built-in Demo Simulator).

- **Endpoint:** `POST http://<server-lan-ip>:8421/api/monitor/machine-action`
- **Headers:** `Content-Type: application/json`
- **Request Body:**
  ```json
  {"action": "hold"}
  ```
  or
  ```json
  {"action": "resume"}
  ```
- **Responses:**
  - `200 OK`: Action dispatched; returns `{"ok": true, "result": {"ok": true, "action": "hold", "mode": "live"|"demo"}, "machine": {...}}`.
  - `400 Bad Request`: Unsupported `action` string (only `"hold"` and `"resume"` are permitted).
  - `409 Conflict`: Z1 is currently disconnected and Demo mode is inactive.

> **Safety Best Practice:** Always gate physical button or touchscreen `hold` / `resume` triggers behind a **two-step confirmation modal** or long-press guard on-device (see `xteink_firmware/src/main.cpp` `allow_machine_actions` + 2-tap confirm dialog).

---

### Copy-Paste Starter: PlatformIO + ArduinoJson v7 (`ESP32` / `ESP32-S3` / `CYD`)

#### `platformio.ini`
```ini
[env:esp32_cyd]
platform = espressif32
board = esp32dev ; or esp32-s3-devkitc-1 for Waveshare / LilyGO / M5Stack S3
framework = arduino
monitor_speed = 115200
lib_deps =
  bblanchon/ArduinoJson @ ^7.4.2
  links2004/WebSockets @ ^2.6.1
  lovyan03/LovyanGFX @ ^1.2.0
```

#### Minimal `src/main.cpp` (WebSocket Push + HTTP Fallback + Hold/Resume)
```cpp
#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>

static const char* WIFI_SSID = "YourWorkshopWiFi";
static const char* WIFI_PASS = "YourWiFiPassword";
static const char* Z1_HOST   = "192.168.1.100";
static const uint16_t Z1_PORT = 8421;

static WebSocketsClient g_ws;
static bool g_wsConnected = false;
static uint32_t g_lastHttpPollMs = 0;

void applySummaryJson(const char* payload, size_t len) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, len)) return;

  const bool connected = doc["m"] | false;
  const char* state    = doc["st"] | "Disconnected";
  const int pct        = doc["pct"] | 0;
  const int elapSec    = doc["elap"] | 0;
  const int remSec     = doc["rem"] | 0;
  const bool tcWait    = doc["tc_wait"] | false;
  const int tcEtaSec   = doc["tc_eta"] | 0;
  const int nextTool   = doc["tc_t"] | 0;
  const char* nextName = doc["tc_name"] | "";
  const char* opName   = doc["op"] | "";
  const float wx       = doc["wx"] | 0.0f;
  const float wy       = doc["wy"] | 0.0f;
  const float wz       = doc["wz"] | 0.0f;
  const int rpm        = doc["rpm"] | 0;
  const int feedOv     = doc["ov"] | 100;

  // Update your LVGL / LovyanGFX widgets here:
  Serial.printf("[%s] %d%% | op=%s | elap=%ds rem=%ds | T->T%d (%s) in %ds | XYZ=(%.2f, %.2f, %.2f) %d RPM (%d%%)%s\n",
                connected ? state : "OFFLINE", pct, opName, elapSec, remSec,
                nextTool, nextName, tcEtaSec, wx, wy, wz, rpm, feedOv,
                tcWait ? " [SWAP TOOL NOW!]" : "");
}

bool sendMachineActionHttp(const char* action /* "hold" or "resume" */) {
  HTTPClient http;
  String url = String("http://") + Z1_HOST + ":" + String(Z1_PORT) + "/api/monitor/machine-action";
  if (!http.begin(url)) return false;
  http.addHeader("Content-Type", "application/json");
  String body = String("{\"action\":\"") + action + "\"}";
  const int code = http.POST(body);
  http.end();
  return code == 200;
}

void triggerMachineAction(const char* action) {
  if (g_wsConnected) {
    String msg = String("{\"action\":\"") + action + "\"}";
    g_ws.sendTXT(msg);
  } else {
    sendMachineActionHttp(action);
  }
}

void pollSummaryHttpFallback() {
  HTTPClient http;
  String url = String("http://") + Z1_HOST + ":" + String(Z1_PORT) + "/api/monitor/summary";
  if (!http.begin(url)) return;
  if (http.GET() == 200) {
    String body = http.getString();
    applySummaryJson(body.c_str(), body.length());
  }
  http.end();
}

void setup() {
  Serial.begin(115200);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  while (WiFi.status() != WL_CONNECTED) delay(250);

  g_ws.begin(Z1_HOST, Z1_PORT, "/api/monitor/ws");
  g_ws.onEvent([](WStype_t type, uint8_t* payload, size_t length) {
    if (type == WStype_CONNECTED) {
      g_wsConnected = true;
    } else if (type == WStype_DISCONNECTED) {
      g_wsConnected = false;
    } else if (type == WStype_TEXT) {
      // Ignore action_result ack frames or parse summary frames directly
      if (strstr(reinterpret_cast<const char*>(payload), "\"st\"") != nullptr) {
        applySummaryJson(reinterpret_cast<const char*>(payload), length);
      }
    }
  });
  g_ws.setReconnectInterval(3000);
}

void loop() {
  g_ws.loop();
  // Automatic 3s HTTP fallback if WebSocket is disconnected
  if (!g_wsConnected && millis() - g_lastHttpPollMs >= 3000) {
    g_lastHttpPollMs = millis();
    pollSummaryHttpFallback();
  }
}
```

---

## When to Add a Server-Side Display Adapter (`z1_monitor/displays/<board>.py`)

Keep your display logic **100% on-device** (using `/api/monitor/ws` or `/api/monitor/summary`) whenever the MCU runs LVGL / LovyanGFX and renders text/widgets locally.

Add a **server-side display adapter** under `z1_monitor/displays/<board>.py` when offloading rendering to Python + NumPy dramatically simplifies firmware or saves MCU RAM/flash:

1. **1-Bit / 2-Bit / 3-Color E-Paper Panels (SSD1677, UC8179, GDEY029T94, Waveshare E-Paper):**
   - Server renders crisp anti-aliased/pixel-hinted typography, stipple-grey completed rows, and Bayer-dithered coin previews into an exact raw bitplane (`/api/monitor/eink.bin` or `/sleep.bmp`) so an ESP32-C3 with 380 KB SRAM can DMA-stream straight to SPI EPD RAM with zero font tables.
2. **Low-RAM MCUs Without PSRAM Needing Pre-Rendered Bitmaps or Job Thumbnails:**
   - Pre-scaled **RGB565** (`uint16` big/little-endian), **QOI**, or **indexed paletted PNG** frames/thumbnails (e.g. `120×120` or `240×240` coin relief preview cropped for a round `240×240` GC9A01 M5Stack Dial or `320×240` CYD).
3. **Stock Third-Party Device Ecosystems:**
   - Devices running stock firmware expecting a specific JSON/HTML/BMP contract (such as CrossPoint Reader's `sleep.enter` `/sleep.bmp` + Plugin Hub v1 catalog in `z1_monitor/displays/crosspoint.py`, or TRMNL / Home Assistant / ESPHome display webhooks).

### How to Register a New Adapter
1. Create `z1_monitor/displays/<board>.py` exposing a `create_<board>_router(service: MonitorService) -> APIRouter` factory (using only `service.get_status_model()` / `service.get_compact_summary()` — never import device-specific code into `z1_monitor/core/`).
2. Register a `DisplayAdapterSpec` entry in `DEFAULT_DISPLAY_ADAPTERS` inside `z1_monitor/displays/__init__.py`:
   ```python
   DisplayAdapterSpec(
       id="cyd_rgb565",
       name="ESP32-2432S028 (CYD) Thumbnail Adapter",
       description="160x160 RGB565 coin preview & status sprite endpoints for 320x240 ILI9341 CYD",
       endpoints=("/api/monitor/cyd/thumb.rgb565",),
       router_factory=create_cyd_router,
   )
   ```
3. Verify registration via `GET http://localhost:8421/api/monitor/displays` and place your companion PlatformIO / ESP-IDF project in `devices/<board>/`.
