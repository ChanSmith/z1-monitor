# Makera Z1 Monitor (`z1-monitor`)

Standalone **Makera Z1 CNC Live Telemetry, Tool-Change Countdown, Mobile PWA & Multi-ESP32 Companion Display Server** (default port `:8421`).

Designed to run politely alongside **Makera Studio** on the Makera Z1's native TCP `:2222` / UDP `:3333` protocol while powering phone browsers, 1-bit E-Ink companions (Xteink X4 / X4C / X4 Pro & CrossPoint Reader), and 60 fps color TFT / AMOLED / LVGL ESP32-S3 displays.

---

## Quick Start

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# Launch localhost-only (127.0.0.1:8421, no LAN exposure):
.\start_local.bat        # Windows
./start_local.sh         # Linux / macOS

# Launch on LAN (0.0.0.0:8421, for phones, Xteink & ESP32 displays):
.\start_lan.bat          # Windows (or .\restart_lan.bat for auto-reload dev)
./start_lan.sh           # Linux / macOS (or ./restart_lan.sh for auto-reload dev)
```

> **7" Touch Display Custom Fonts:** `devices/esp32_touch_7/src/smooth_fonts.h` ships pre-built with open-source **Roboto + Roboto Mono (Apache-2.0)**. To pick and preview any installed system font or custom `.ttf`/`.otf` for your own build, run `python devices/esp32_touch_7/tools/gen_smooth_fonts.py --select` — it saves your selection to gitignored `font_config.json` and PlatformIO automatically regenerates `smooth_fonts.h` on `pio run`.

- **Web & Mobile PWA:** `http://127.0.0.1:8421/monitor` (`http://<pc-lan-ip>:8421/monitor` on LAN)
- **Health Check:** `http://127.0.0.1:8421/healthz`
- **CoinCAM Bridge:** Designed to pair cleanly with [**CoinCAM**](https://github.com/ChanSmith/coincam), which can push generated `.nc` toolpaths directly to `POST http://127.0.0.1:8421/api/monitor/load-nc` or submit/start jobs via `POST /api/z1/jobs` (configurable via `Z1_MONITOR_URL`).
- **Saved CNC Auto-Reconnect:** Connection preferences persist in `.z1_monitor_cache/monitor_connection.json` (override directory via `Z1_MONITOR_CACHE_DIR`) with instant UDP `:3333` wake detection when the Makera Z1 powers on.
- **Security & Networking Notes:**
  - CORS is restricted by default to `localhost` / private LAN origins (`Z1_MONITOR_CORS_ORIGINS` accepts comma-separated extra origins if you connect from a hosted static page).
  - Remote-pairing setup optionally queries `api.ipify.org` / `icanhazip.com` to prefill your public IPv4; set `Z1_MONITOR_PUBLIC_HOST` to skip external IP lookup completely.

---

## Architecture (`core` vs `displays` vs `devices`)

```text
z1-monitor/
├── z1_monitor/
│   ├── core/                    # 100% device-agnostic CNC telemetry, timeline & core web/WS API
│   │   ├── models.py            # Typed dataclasses for telemetry, timeline, SD transfer & status
│   │   ├── protocol.py          # Makera Z1 TCP :2222 binary codec, UDP :3333 & SD 0xB0..0xB6 client
│   │   ├── timeline.py          # G-code (.nc) parser, tool stages & feed-override ETA evaluator
│   │   ├── service.py           # MonitorService, adaptive polling, demo simulator & pub/sub listeners
│   │   └── router.py            # Core PWA, JSON, SD card, job loader & WS /api/monitor/ws routes
│   ├── displays/                # Pluggable server-side companion display adapters
│   │   ├── __init__.py          # DisplayAdapterSpec registry & mount_display_adapters()
│   │   ├── xteink_eink.py       # 800x480 1-bit 6-tab framebuffer renderer (.bin & .png)
│   │   └── crosspoint.py        # CrossPoint sleep.bmp/.png, catalog/detail & Plugin Hub v1 repo
│   ├── app.py                   # FastAPI create_app(enable_displays=True) factory
│   └── __main__.py              # CLI entrypoint (python -m z1_monitor)
├── static/                      # Mobile-first Web UI & E-Ink/Sunlight theme (monitor.html/js/css)
├── devices/                     # ESP32 companion firmware, plugins & hardware starter templates
│   ├── README.md                # Multi-ESP32 developer guide (ArduinoJson / LVGL / WebSocket)
│   ├── xteink_firmware/         # PlatformIO ESP32-C3 6-tab touchscreen firmware (x4pro, x4c, x4)
│   └── xteink_crosspoint_plugin/# Stock CrossPoint Reader event plugin & custom sleep screen
└── tests/                       # Comprehensive protocol, timeline, renderer, hub & UI test suite
```

---

## Core & Companion Endpoints

| Endpoint | Purpose |
| :--- | :--- |
| `GET /monitor` | Responsive Web & Phone PWA UI (Dark CNC + 1-Bit Sunlight modes, audible tool-change chime) |
| `GET /api/monitor/status` | Full typed `MonitorStatus` JSON (`X-Z1-UI: 0` / `?ui=0` keeps background polling calm) |
| `GET /api/monitor/summary` | Ultra-compact `< 1.2 KB` JSON tailored for `ArduinoJson` on ESP32 / ESP32-S3 |
| `WS /api/monitor/ws` | Real-time ESP32 WebSocket stream pushing compact summary updates + `{"action":"hold"\|"resume"}` |
| `GET /api/monitor/displays` | Lists registered companion display adapters and their endpoints |
| `POST /api/monitor/load-nc` | Register/activate a `.nc` G-code job (multipart upload or JSON `{"filename","nc_text"}`) |
| `GET /api/monitor/sd-files` | List `.nc` / `.gcode` files on the Makera Z1's `/sd/gcodes/` card |
| `POST /api/monitor/sd-download` | Stream a `.nc` file from Z1 SD (`0xB0..0xB6`) and pair its live tool-change timeline |
| `POST /api/monitor/machine-action` | Send polite `hold` (`!`) or `resume` (`~`) to Makera Z1 (or demo simulator) |
| `GET /api/monitor/eink.bin` | Raw `48,000`-byte 1-bit `800x480` MSB-first framebuffer for SSD1677 E-Ink (`view=...`) |
| `GET /api/monitor/sleep.bmp` | Standard 1-bit BMP sleep snapshot for CrossPoint Reader (`orient=landscape\|portrait`) |
| `GET /api/monitor/crosspoint/hub/catalog.json` | CrossPoint Plugin Hub v1 custom repository catalog (auto-fills LAN IP & port `:8421`) |

See [`devices/README.md`](devices/README.md) and [`AGENTS.md`](AGENTS.md) for adding new ESP32 displays (Waveshare S3 Touch LCD/AMOLED, CYD, LilyGO T-Display-S3, M5Stack CoreS3/Dial, ESP32-S3-Box-3).

---

## Running Tests

```powershell
.\.venv\Scripts\python -m pytest -q
```

---

## Static Client-Side Web Mode (No Server Required)

Try it live at **[https://chansmith.github.io/z1-monitor/](https://chansmith.github.io/z1-monitor/)** — the same `static/` frontend runs **100% client-side** on GitHub Pages (deployed via [`.github/workflows/pages.yml`](.github/workflows/pages.yml)) or any static file host, with prebuilt firmware & Android APKs published via [`.github/workflows/release.yml`](.github/workflows/release.yml):

- **Direct USB CNC Control (Desktop Chrome/Edge/Brave):** Connect to a Makera Z1 over USB using WebSerial for live telemetry, Hold/Resume/Abort, Feed/Speed Overrides, Unlock, Jog/Goto, Confirm Tool Change, SD file listing/downloading, and direct `.nc` upload + start (`MD5` check, Auto-Blow, Auto Z-Probe, Play).
- **Local `.NC` Timeline & Tool-Sheet Analyzer:** Drag & drop any `.nc` file to inspect operations, tool changes, embedded thumbnails, and feed-override ETA scaling completely offline.
- **Offline Demo Simulator & WebSerial ESP32 Flasher:** Try the full UI without hardware, or flash Xteink / ESP32 displays by selecting a `.bin` from GitHub Releases (or 1-click same-origin flashing when deployed with Releases).
- **Optional Local Server URL:** Point the static page at your own local `z1-monitor` server (`http://localhost:8421` or `https://<host>:8443`) whenever you want Wi-Fi `:2222`, UDP `:3333` auto-discovery, Enclosure Camera, or multi-device companion sync.

---

## License & Disclaimer

Licensed under the **MIT License** — see [`LICENSE`](LICENSE), [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md), and [`REFERENCES.md`](REFERENCES.md).

> **Disclaimer:** This is a personal open-source project. The views, opinions, and code expressed in this repository are solely those of the author and do not represent the views, policies, or positions of their employer.
