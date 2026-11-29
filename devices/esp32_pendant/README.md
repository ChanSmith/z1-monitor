# Makera Z1 Standalone ESP32-S3 Pendant (`ESP32-S3-LCD-3.16`)

Standalone-capable **Waveshare ESP32-S3-LCD-3.16** (`320 × 820` ST7701 RGB565 bar display rendered in **`820 × 320` landscape**) CNC shop pendant for the **Makera Z1**.

The pendant connects **directly** to the Makera Z1 over LAN (`UDP :3333` discovery + `TCP :2222` binary framing) with zero PC required, and optionally syncs full tool schedules, proportional timeline segments, and local wall-clock completion times from `z1-monitor` (`GET /api/monitor/status?ui=0` with `X-Z1-UI: 0` + `X-Z1-Notify-Port: 8422`, plus instant `UDP :8422` big-change push wakeups) whenever the companion server is online.

---

## Architecture, Low-Rate Polling & Coexistence Invariants

1. **Direct Makera Z1 LAN Protocol & Adaptive Passive Coexistence (`src/z1_protocol.{h,cpp}`)**
   - **UDP `:3333` Discovery:** Passively listens for `<name>,<ip>,<port>,<busy>[,<version>]` broadcasts (or connects to a pinned `z1_host` stored in NVS).
   - **TCP `:2222` Binary Envelope:** `0x86 0x68 | LEN (uint16 BE) | PTYPE (1B) | PAYLOAD | CRC16-XMODEM (uint16 BE over LEN+PTYPE+PAYLOAD) | 0x55 0xAA`.
   - **100% Passive Coexistence (`PoliteCoexistenceTracker`):**
     - Transmits **zero** `?` (`0xA1`) status polls whenever `z1-monitor` or Makera Studio is already generating frames on `:2222`.
     - When completely standalone (no other `:2222` client active), adapts `?` (`0xA1`) polls to **`8 s`** near expected Tool Swaps / `Hold` / `Tool`, **`20 s`** during steady `Run`, and **`45 s`** when `Idle`.
     - Automatically enters a `3.0 s` passive backoff window whenever SD file transfer (`0xB0..0xB6`), SD directory listing (`0x83..0x85`), or console upload/download activity appears on `:2222`.
     - Queries `0xA2` `progress` at most once per active job using **exact ASCII bytes with no trailing `\r` or `\n`**, and decodes `\x01` space placeholders in console filenames.
     - Never connects to camera WebSocket port `:82`.
   - **Realtime `0xA1` Controls:** Supports Feed Hold (`!`), Cycle Resume (`~`), Feed Override (`100%`, `±10%`, `±1%`), and Spindle Speed Override (`100%`, `±10%`, `±1%`).
2. **Adaptive Low-Rate `z1-monitor` Sync + Instant `UDP :8422` Push Wakeup + Local `1 Hz` Countdown (`src/main.cpp`)**
   - **Core 0 Network Isolation:** `monitorEnrichmentTask` runs pinned to **Core 0** alongside Wi-Fi and LwIP, streaming `GET /api/monitor/status?ui=0` (`HTTP/1.0` + `X-Z1-UI: 0` + `X-Z1-Notify-Port: 8422` + `ArduinoJson` `Filter` skipping the embedded base64 thumbnail in-stream so heap usage stays `< 4 KB` and `z1-monitor`'s idle `12.0 s` background tier is never disturbed).
   - **Zero-Overhead `UDP :8422` Big-Change Push Listener (`pollMonitorNotifyUdp`):**
     - Passively listens on **`UDP :8422`** in `50 ms` non-blocking slices entirely on **Core 0** (zero UDP/JSON execution on Core 1 where the display ISR lives), registering its unicast port via `X-Z1-Notify-Port: 8422` and also receiving LAN subnet broadcasts.
     - Whenever `z1-monitor` emits a `z1_event: 1` big-change datagram (`tool_change`, `state_change`, `job_started`, `job_completed`, `job_loaded`, `job_reloaded`, `override_change`, `connection_change`), the pendant validates the configured `mon_host` sender, deduplicates unicast + broadcast + `180 ms` repeat packets by `(boot, seq)` (automatically accepting `seq = 1` on a new `boot` token after server restarts), and triggers an immediate PC refresh + Core 1 screen redraw (`< 150 ms` end-to-end).
     - Enforces a `350 ms` minimum poll gap after each completed HTTP fetch to coalesce rapid bursts while latching `pendingNotifyWake` if a newer `seq` arrives mid-flight or within the cooldown so the latest state is never dropped.
     - Exposes live wakeup diagnostics in `GET /api/pendant/status`: `notify_udp_port`, `notify_udp_bound`, `notify_rx_count`, `last_notify_boot`, `last_notify_seq`, `last_notify_reason`, and `last_notify_age_ms`.
   - **Adaptive Poll Tiers:**
     - **`8 s`** near expected Tool Swaps (`waiting_now`, state in `Tool` / `Hold`, `0 < swapEta <= 45 s`, or final `30 s` of active cut), plus instant wake on `UDP :8422` push notifications and `:2222` state/tool transitions.
     - **`60 s`** during steady `Run`.
     - **`180 s`** when `Idle` / no active job (`300 s` backoff when PC is unreachable).
   - **Local `1 Hz` Countdown & Wall-Clock Sync:** Counts down remaining job duration, upcoming Tool Swap ETAs, and active stage progress locally every `1.0 s` (`zero` network I/O) while `Run` is active (scaled by live `0xA1` feed override), and computes local 12-hour wall-clock swap & job finish times (`3:48 PM|4:15 PM`) from the HTTP `Date` GMT header + POSIX `TZ` (default `PST8PDT,M3.2.0,M11.1.0`, with NTP `configTzTime` fallback).
3. **Headerless `820 × 320` Landscape Tool-Timeline Display (`src/display_ui.{h,cpp}`)**
   - Clean, distraction-free shop layout with **no top header bar, no device IP clutter, and no `X/Y/Z` DRO card**:
     - **Left Status, Clock & Paired `<Tool Swap>|<Job>` Time Card (`284 px`):** Machine state (`RUN`, `IDLE`, `HOLD`, `TOOL SWAP`, `ALARM`), current 12-hour clock time (no seconds, with `AM`/`PM`), overall `%`, paired `<tool change remaining>|<job remaining>` countdown row (`9m00s|35m50s`, `NOW|10m32s`, `--|9m15s`, `--|--`), paired `<tool change finish>|<job finish>` wall-clock row (`3:48 PM|4:15 PM`, `NOW|4:05 PM`, `--|3:49 PM`, `--|--`), cleaned job title, active pass, and compact tool/override footer.
     - **Wide Tool Schedule Panel (`518 px`):** Displays active and upcoming tool stages with full untruncated tool names (`3.175x12mm (1/8") Flat Endmill`, `0.1mmx15deg Fine Detail V-Bit`, etc.), per-stage cut durations, cumulative swap countdowns, wall-clock swap/finish times, and a top-right **USB / Battery `%` indicator**.
     - **Annotated Segmented Tool Timeline Bar (`772 px` bottom band):** Modeled on the e-ink sleep screen, showing proportional segment durations, completed hatch/tint, active fill with playhead cursor, vertical Tool Swap dividers, and non-overlapping `T<n>` callout pills above the bar.
     - **Bottom-Right Stacked Status Dots (no text labels):**
       - **Top dot (`z1-monitor` PC link):** **Blue** when synced/online, **Orange** when offline/stale.
       - **Bottom dot (Makera Z1 `:2222` link):** **Green** when connected (`Run` / `Idle`), **Amber** on `Hold` / `Tool` / SD backoff / searching, **Red** when disconnected or `Alarm`.
4. **QMI8658 IMU Motion Auto-Dim / Screen-Off / Deep Sleep & Power Sensing (`src/main.cpp`, `src/display_ui.cpp`)**
   - **Pure-`Wire` QMI8658 Accelerometer Polling (`SDA=GPIO 15, SCL=GPIO 7`, `0x6B`, `10 Hz`):**
     - **Active (`0 .. dim_sec`, default `120 s`):** Configured brightness (`bl_duty = 15`), `46.06 Hz` RGB scanout.
     - **Dimmed (`dim_sec .. off_sec`, default `120 .. 300 s`):** Subtle dim glow (`duty = 19` on the `AP3032` `0..21` `FB`-bias curve); instant wake on any pickup/tap (`>= 40 mg` delta), `BOOT` button press (`GPIO 0`), or urgent CNC `TOOL SWAP` / `ALARM` alert.
     - **Screen Off (`off_sec .. sleep_sec`, default `300 .. 1800 s`):** Backlight `255` (off), ST7701 `0x28` + `0x10` sleep, and RGB GDMA torn down while Core 0 Wi-Fi / `:2222` / `UDP :8422` stay alive for instant motion/alert wake (`0x11` + `120 ms` + `0x29` before unblanking).
     - **Deep Sleep (`>= sleep_sec`, default `1800 s` when `Idle`):** Powers down ST7701 + QMI8658 (`< 10 µA`) + Wi-Fi, latches `GPIO 6` `HIGH` (`gpio_hold_en` + `gpio_deep_sleep_hold_en` so `AP3032` stays strictly dark), and arms active-low `BOOT` button wakeup (`esp_sleep_enable_ext0_wakeup(GPIO_NUM_0, 0)`).
   - **Battery ADC (`GPIO 4` `ADC1_CH3`, `200K / 200K` `2:1` on `VBAT`) + USB Host `SOF` Detection:**
     - Combines deterministic `1 kHz` `USB_SERIAL_JTAG` SOF detection with calibrated `VBAT` voltage + ripple classification and a 7-point piecewise-linear 1S LiPo curve (`3.30V .. 4.15V`), rendering a crisp `USB` badge on USB power or proportional battery icon + `%` on battery.

---

## Hardware Pinout — Waveshare `ESP32-S3-LCD-3.16`

Verified against Waveshare's official `ESP32-S3-LCD-3.16-Demo` (`user_config.h`, `lvgl_port.c`, `lcd_bl_pwm_bsp.c`, `esp_lcd_st7701_rgb.c`, and `esp_lcd_panel_io_3wire_spi.c`):

| Subsystem | Signal | ESP32-S3 GPIO | Notes |
| --- | --- | --- | --- |
| **Backlight** | `BL_PWM` | `GPIO 6` | Active-low `25 kHz` APB-clocked 8-bit LEDC PWM into `10K + 100nF` (`AP3032` `FB`, `0` = brightest, `255` = off) |
| **ST7701 3-Wire SPI** | `LCD_CS` | `GPIO 0` | Active-low per 9-bit package (`DC=0` cmd, `DC=1` data, MSB first) |
|  | `LCD_SCK` | `GPIO 2` | Software 3-wire SPI clock (idle low, rising-edge latch) |
|  | `LCD_SDO` | `GPIO 1` | Software 3-wire SPI MOSI |
|  | `LCD_RST` | `GPIO 16` | Active-low hardware reset (`20 ms` low, `120 ms` recovery) |
| **RGB565 Sync** | `DE` | `GPIO 40` | `de_idle_high = 0` |
|  | `PCLK` | `GPIO 41` | `16 MHz` (`46.06 Hz` refresh, exact `PLL160M / 10` divider, `dma_burst_size = 64`), `pclk_active_neg = 0`, `pclk_idle_high = 0` |
|  | `VSYNC` | `GPIO 39` | `vsync_idle_low = 0`, `fp=20, pw=40, bp=20` |
|  | `HSYNC` | `GPIO 38` | `hsync_idle_low = 0`, `fp=30, pw=6, bp=30` |
| **RGB565 Data** | `R0 .. R4` | `17, 46, 3, 8, 18` | `data_gpio_nums[11..15]` |
|  | `G0 .. G5` | `14, 13, 12, 11, 10, 9` | `data_gpio_nums[5..10]` |
|  | `B0 .. B4` | `21, 5, 45, 48, 47` | `data_gpio_nums[0..4]` |
| **QMI8658 IMU (I2C)** | `SDA / SCL` | `15, 7` | `300 kHz` I2C (`0x6B`, `WHO_AM_I = 0x05`), `±4g` accel + hardware LPF (`10 Hz` motion wake) |
| **Battery Sense** | `BAT_ADC` | `GPIO 4` | `ADC1_CH3` via `200K / 200K` (`2:1`) divider directly on `VBAT` + `USB_SERIAL_JTAG` `1 kHz` SOF |
| **BOOT / Wake** | `BOOT0` | `GPIO 0` | Shared with `LCD_CS` (`R38=0R, R42=10K`); `INPUT_PULLUP` when SPI idle + `ext0` deep-sleep wake |
| **Reserved (SDMMC)** | `SD_D0` | `GPIO 42` | MicroSD `SDMMC_D0` — **never** toggle during LCD init |

### VSYNC-Phase-Locked Self-Healing Bounce Buffers & Flash-Safe NVS Architecture
- **Wide Internal SRAM Bounce Buffers (`26,240 px` = `82 × 320`, `1,978 µs` Drain Window):**
  - `esp_lcd_new_rgb_panel()` runs on **Core 1** (`no_fb = 1`, `bounce_buffer_size_px = 26240`, `52,480 B × 2 = 105 KB` internal DMA SRAM, `10` exact even chunks per `820`-line frame) fed from two 64-byte-aligned `320 × 820` Octal PSRAM framebuffers at **`16 MHz` PCLK (`46.06 Hz`)**.
- **Guaranteed Hardware-Truth VSYNC & GDMA Self-Healing (`onBounceEmptyIsr` in IRAM):**
  - Disables `LCD_CAM.lc_dma_int_ena` so prebuilt `libesp_lcd.a`'s `CONFIG_LCD_RGB_RESTART_IN_VSYNC=1` ISR (which calls Flash-resident `gdma_hal_reset` and restarts `dma_restart_link` without resetting `bb_eof_count`) never executes.
  - Instead, `onBounceEmptyIsr` inspects **`GDMA.channel[ch].out.eof_des_addr`** to lock ping-pong buffer parity directly to hardware GDMA, and tracks **`LCD_CAM.lc_dma_int_raw.lcd_vsync_int_raw`** at `46.06 Hz` to keep `frameRow0Ns` closed-loop locked to `LCD_CAM`. Even if Core 1 interrupts are stalled for multiple milliseconds (`> 2–3` bounce buffers), `chunkToFill` immediately snaps back to `0.0 px` phase offset on the next ISR/VSYNC with zero permanent horizontal wraparound.
- **100% Panic-Proof SPI Flash / NVS Guard (`ScopedRgbFlashGuard`):**
  - Boot completes `loadConfig()` and `connectWifi()` (with `WIFI_STORAGE_RAM` + `WIFI_PS_NONE`) while `GPIO 6` is held dark (`preInitBacklightOff()`), **before** `initDisplay()` starts RGB DMA.
  - Every runtime NVS (`Preferences`) or Wi-Fi reconfiguration path pauses Core 0 polling and wraps flash access in `ScopedRgbFlashGuard` (`suspendRgbForFlash()` -> flash operation -> `resumeRgbAfterFlash()`).

---

## Build & Flash

From the repository root (or inside `devices/esp32_pendant`):

```powershell
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" run -d devices\esp32_pendant -t upload --upload-port COM9
```

Once flashed over USB, subsequent firmware builds can also be uploaded wirelessly over LAN via the flash-safe HTTP OTA endpoint (`suspendRgbForFlash` guarded):

```powershell
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" run -d devices\esp32_pendant
curl.exe -sS -F "firmware=@devices/esp32_pendant/.pio/build/esp32s3_pendant/firmware.bin" http://<pendant-ip>/api/pendant/ota
```

---

## Setup & Operation

### Option 1 — WPA2 SoftAP or LAN Web UI
1. On first boot (or when configured Wi-Fi is unreachable), the pendant starts a **WPA2-protected** access point named **`Z1-Pendant-Setup`** at **`http://192.168.4.1/`** using a random 10-character unambiguous passphrase displayed **only on the physical `820 × 320` LCD** (never exposed in `/api/pendant/status`). Whenever shop Wi-Fi connects, SoftAP is immediately shut down (`WIFI_STA` only).
2. Once connected to shop Wi-Fi, its live control & configuration page is served at **`http://<pendant-ip>/`**:
   - View live `State`, completion `%`, paired `<swap>|<job>` countdown + wall-clock finish times, USB/Battery voltage & `%`, IMU power state, overrides, and **Tool Swap** alerts.
   - Trigger `0xA1` **Pause / Hold (`!`)**, **Resume (`~`)**, and **Feed / Speed `±10%` / `100%`** overrides.
   - Configure and persist Wi-Fi credentials (blank password keeps existing saved password), pinned `z1_host`, `mon_host`, POSIX `tz`, backlight duty (`bl_duty`), and auto-dim / screen-off / deep-sleep timeouts (`dim_sec`, `off_sec`, `sleep_sec`) in NVS.

### Option 2 — USB Serial Console (`115200` baud)
Note: Opening the ESP32-S3 native USB-Serial/JTAG port triggers an automatic reset; wait ~3 seconds after opening `COM9` before sending commands.

| Command | Description |
| --- | --- |
| `status` | Print single-line JSON snapshot (`uptime_ms`, `power`, `accel_g`, `polling`, `lcd_sync`, telemetry) |
| `discover` | List Makera Z1 machines heard on `UDP :3333` in the last `15 s` |
| `wifi <ssid> <pass>` | Save Wi-Fi credentials to NVS and reconnect immediately |
| `z1 [ip]` | Pin Makera Z1 IP in NVS (or pass blank `z1` to re-enable automatic `UDP :3333` discovery) |
| `mon [ip] [port]` | Set optional `z1-monitor` server IP/port (default `8421`) in NVS |
| `tz <posix_tz>` | Set POSIX timezone string in NVS (default `PST8PDT,M3.2.0,M11.1.0`) |
| `hold` / `resume` | Send `0xA1` Feed Hold (`!`) or Cycle Resume (`~`) directly to `:2222` |
| `feed <+10\|-10\|+1\|-1\|100>` | Adjust realtime feedrate override via `0xA1` |
| `spindle <+10\|-10\|+1\|-1\|100>` | Adjust realtime spindle RPM override via `0xA1` |
| `progress` | Send one-shot `0xA2` `progress` query (exact ASCII, no `\r\n`) |
| `bl <0..255>` | Set active-low backlight PWM duty (`0` = brightest, `255` = off) and persist in NVS |
| `rot <1\|3>` | Flip `820 × 320` landscape orientation `180°` (`1` or `3`) and persist in NVS |
| `sleep_cfg <d> <o> <s>` | Set `dim_sec`, `off_sec`, and `sleep_sec` (`0` = disabled) in NVS |
| `power <active\|dim\|off>` | Immediately test `active`, `dim`, or `screen_off` display power transitions |
| `diag_stall <us>` | Diagnostic Core 1 interrupt stall (`<= 10000 µs`) to test VSYNC self-healing |
