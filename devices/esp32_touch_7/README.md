# Makera Z1 Monitor — Waveshare ESP32-S3-Touch-LCD-7 Firmware

Standalone, zero-bloat PlatformIO firmware for the **Waveshare ESP32-S3-Touch-LCD-7** (`800×480` 7-inch capacitive touch RGB565 LCD, GT911 + CH422G) running an interactive **7-tab color touchscreen UI** driven by the shared resolution-scalable layout header [`../shared/z1_touch_layout.h`](../shared/z1_touch_layout.h).

---

## Features

- **Shared 7-Tab Interactive Color UI (`OVERVIEW | CLOCK | TOOLS | OPS | PREVIEW | CAMERA | CONTROL`):**
  - Driven directly by `z1_layout::kTabs`, `z1_layout::kControlButtons`, `z1_layout::hitTestControlButton()`, `z1_layout::tabIndexAt()`, `z1_layout::kPreviewCrosshairRect`, `z1_layout::kCamera*Rect`, `z1_layout::scaleRect()`, and `z1_layout::scaleFontPx()`.
  - Built-in crisp scalable smooth-font renderer (automatically scales for `800×480`, `1024×600`, `1280×800`, etc.).
  - **Dark CNC Theme** (default) + **Light Theme** toggle.
  - **Tab 4 `PREVIEW`:** Circular coin relief preview (fetched from `GET /api/monitor/eink.bin?view=preview&show_pos=0` on job change with geometric datum fallback), synced **`XY: ON / OFF`** button, and live color XY crosshair.
  - **Tab 5 `CAMERA`:** Smooth live WebSocket camera stream (`WS /api/monitor/camera/ws`) with PSRAM-backed RGB565 canvas + `JPEGDEC` 12-byte `Z1` patch decoding (`DELTA` / `ROI` / `FULL`), `1X / 2X` digital zoom, `GLARE: ON / OFF` anti-glare enhancement, and a live FPS / reconnect status card (automatically disconnects when leaving the tab or when backlight turns off).
  - **Tab 6 `CONTROL`:** Live Work Coordinates (`X / Y / Z`), dynamically rendered `HOLD / RESUME`, `ABORT`, Feed/Speed overrides, `UNLOCK`, and interactive `JOG / MOVE` mode.
  - **Header Quick-Settings Dropdown** (tap top header or swipe down): Dark/Light theme, Backlight Off (tap to wake), Auto-Off (`1m / 5m / 15m / Never`), Orientation (`0° / 180°`), Poll Rate (`2s / 5s / 10s / 30s`), Refresh Now, and **`WEB CONFIG`**.
- **Calm Networking & Instant Wakeups:**
  - `WIFI_STA` only during normal monitoring (no background SoftAP or HTTP server).
  - Polls `GET /api/monitor/summary` (`X-Z1-UI: 0`, `X-Z1-Notify-Port: 8422`) + local `1 Hz` countdown interpolation + `UDP :8422` (`z1_event: 1`) instant big-change wakeups.
  - Preserves last-known telemetry on screen with an `OFFLINE <age>` header pill if connectivity drops.
- **On-Demand Wireless Web Config & OTA:**
  - Opened from Quick Settings → **`WEB CONFIG`** (or automatically on first boot when Wi-Fi is unconfigured).
  - **LAN Mode:** `http://<device-ip>/` protected by a fresh 6-character on-screen security PIN.
  - **SoftAP Mode:** `Z1-Touch7-Setup` (`http://192.168.4.1/`) with a fresh 8-character random WPA2 password displayed on screen.
  - Auto-exits after 10 minutes of inactivity, pre-populates fields (blank Wi-Fi password keeps current), and includes optional `/ota` wireless `.bin` firmware upload.
- **Flash-Safe RGB DMA Guard (`ScopedRgbFlashGuard`):**
  - Safely suspends RGB bounce-buffer DMA during NVS saves and OTA writes to prevent ESP32-S3 SPI0/PSRAM cache contention.

---

## Hardware Pinout (`waveshare_s3_touch_7`)

| Subsystem | Signal | GPIO / Address | Notes |
|---|---|---|---|
| **Shared I2C** | `SDA`, `SCL` | `GPIO 8`, `GPIO 9` | `400 kHz` (CH422G + GT911) |
| **CH422G IO Expander** | `WR_SET`, `WR_IO` | `0x24` (`0x01`), `0x38` | `EXIO1`=TP_RST, `EXIO2`=DISP (backlight), `EXIO3`=LCD_RST, `EXIO4`=SD_CS (HIGH), `EXIO5`=USB_SEL (LOW), `EXIO6`=LCD_VDD_EN (HIGH) |
| **GT911 Touch** | `I2C`, `INT` | `0x5D` (fallback `0x14`), `GPIO 4` | Reset via `EXIO1` + `GPIO 4` LOW -> `0x5D`; 180° flip supported |
| **RGB Sync / Clock** | `DE`, `VSYNC`, `HSYNC`, `PCLK` | `5`, `3`, `46`, `7` | `14 MHz` PCLK (`pclk_active_neg = 1`), `800×10` internal SRAM bounce buffer |
| **RGB Data (Blue)** | `B0..B4` | `14, 38, 18, 17, 10` | LSB-first 16-bit RGB565 |
| **RGB Data (Green)** | `G0..G5` | `39, 0, 45, 48, 47, 21` | LSB-first 16-bit RGB565 |
| **RGB Data (Red)** | `R0..R4` | `1, 2, 42, 41, 40` | LSB-first 16-bit RGB565 |

---

## Build & Flash

```powershell
# Build firmware
pio run -d devices\esp32_touch_7

# Flash over USB-C
pio run -d devices\esp32_touch_7 -t upload

# Serial monitor (115200 baud)
pio device monitor -d devices\esp32_touch_7
```

After flashing, the display opens **SoftAP Wireless Setup** (`Z1-Touch7-Setup`) automatically if no Wi-Fi credentials are saved. Connect from your phone or PC, open `http://192.168.4.1/`, enter your workshop Wi-Fi and `z1-monitor` LAN IP (`<pc-ip>:8421`), and click **Save Settings & Exit Web Config**.

---

## Adding a Larger Touch Display Profile (e.g. `1024×600`, `1280×800`)

All tabs, buttons, hit-tests, and pixel font sizes automatically scale from the `800×480` reference layout in [`../shared/z1_touch_layout.h`](../shared/z1_touch_layout.h) via `z1_layout::scaleRect()` and `z1_layout::scaleFontPx()`.

To add a new RGB565 capacitive touch board:
1. Add a new `#elif defined(BOARD_<YOUR_BOARD>)` profile block in [`src/board_profile.h`](./src/board_profile.h) defining `kDisplayWidth`, `kDisplayHeight`, I2C/touch pins, RGB565 pins, and panel timings (see `BOARD_GENERIC_S3_TOUCH_1024X600` as a template).
2. Add a matching `[env:<your_board>]` environment in [`platformio.ini`](./platformio.ini) with `-DBOARD_<YOUR_BOARD>=1`.
3. Build with `pio run -d devices\esp32_touch_7 -e <your_board>` — zero changes to `touch_ui.cpp` required!
