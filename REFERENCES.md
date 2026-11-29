# References & Upstream Documentation

This document lists the upstream firmware repositories, hardware documentation, protocols, standards, and papers referenced while building `z1-monitor`.

For software licenses of bundled and linked third-party packages, see [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md).

---

## 1. CNC Firmware & Host Protocol Repositories

- **Makera Z1 Firmware (`MakeraInc/MakeraZ1Firmware`)**
  - Upstream: https://github.com/MakeraInc/MakeraZ1Firmware
  - Referenced for `ATCHandler.cpp` (`M497.2` / `M490.1` / `M490.2` manual tool-change confirmation, `M495` pre-job auto Z-probe `O`/`F` parameter requirements), `Player.cpp` (`buffer M495`, `play`, `progress`), `SimpleShell.cpp` (`md5sum -e`, `ls -s`, `upload`, `\x01` space encoding), and `M331.1` / `M332.1` auto-blow control.
- **Carvera Community Controller (`Carvera-Community/Carvera_Controller`)**
  - Upstream: https://github.com/Carvera-Community/Carvera_Controller
  - Referenced for `Controller.py` and `WIFIStream.py` (Makera/Carvera binary TCP `:2222` framing `0x8668..0x55AA`, UDP `:3333` discovery broadcasts, `0xB0`–`0xB6` SD transfer / XMODEM flow, and realtime status/override commands).
- **Smoothieware (`Smoothieware/Smoothieware`)**
  - Upstream: https://github.com/Smoothieware/Smoothieware
  - Upstream motion-controller lineage behind Makera/Carvera firmware (`<Idle|MPos:...|WPos:...>` telemetry responses, `M220`/`M223` feed/spindle overrides, `Player::buffered_queue`, byte-based `file_pct`, and `G4 P` dwell semantics).
- **CoinCAM (`ChanSmith/coincam`)**
  - Upstream: https://github.com/ChanSmith/coincam
  - Companion relief-coin CAM generator designed to push `.nc` toolpaths and submit/start jobs via `POST /api/monitor/load-nc` and `POST /api/z1/jobs`.

---

## 2. E-Ink & Xteink Hardware / Firmware References

- **CrossPoint Reader (`crosspoint-reader/crosspoint-reader`)**
  - Upstream: https://github.com/crosspoint-reader/crosspoint-reader
  - Referenced in `devices/xteink_firmware/`, `devices/xteink_crosspoint_plugin/`, and `z1_monitor/displays/crosspoint.py` for:
    - FreeInk display drivers (`Ssd1677Driver.cpp`, `Uc8179Driver.cpp`, `Uc8279X4Driver.cpp`) and boot-time 3-wire SPI controller probing (`XteinkDetect.cpp`)
    - Xteink X4 Pro / X4 Classic / X4 hardware abstraction (`BoardConfig.h`, `PowerManager.cpp`, `InputManager.cpp`, and `BatteryMonitor.cpp` CW2017 OEM 80-byte battery table)
    - Dual-boot OTA slot switching & hardware board markers (`OtaBootSwitch.cpp`, `CROSSPOINT-BOARD-V1:<board>;`)
    - Saved Wi-Fi credential decoding (`ObfuscationUtils.cpp` for `/.crosspoint/wifi.json`)
    - CrossPoint Plugin Hub v1 repository schema and 1-bit `sleep.bmp` screen format.
- **Display Panel & IC Specifications**
  - Good Display **GDEQ0426T82** / Solomon Systech **SSD1677** (`800×480` 1-bit E-Ink controller)
  - UltraChip **UC8179** & **UC8279** (`800×480` E-Ink controllers)
  - CellWise **CW2017** (I2C battery fuel gauge)
  - Goodix **GT911** (I2C capacitive touch controller)

---

## 3. Waveshare ESP32-S3 Hardware & Platform References

- **Waveshare `ESP32-S3-LCD-3.16` Wiki & Official Demo**
  - Documentation: https://www.waveshare.com/wiki/ESP32-S3-LCD-3.16
  - Referenced in `devices/esp32_pendant/` for board schematic & GPIO pinout (`user_config.h`), Sitronix **ST7701** 3-wire SPI initialization sequence & RGB565 panel timing (`esp_lcd_st7701_rgb.c`), **AP3032** active-low LEDC backlight control (`lcd_bl_pwm_bsp.c`), and **QMI8658** 6-axis IMU I2C interface (`0x6B`).
- **Waveshare `ESP32-S3-Touch-LCD-7` Wiki & Official Demo**
  - Documentation: https://www.waveshare.com/wiki/ESP32-S3-Touch-LCD-7
  - Referenced in `devices/esp32_touch_7/` for **CH422G** I2C IO expander pin mapping (`EXIO1..6`), GT911 touch reset sequence, and `800×480` RGB565 panel timings.
- **pioarduino `platform-espressif32`**
  - Upstream: https://github.com/pioarduino/platform-espressif32
  - PlatformIO Arduino-ESP32 3.x / ESP-IDF 5.4 platform package used by `devices/xteink_firmware`, `devices/esp32_pendant`, and `devices/esp32_touch_7`.

---

## 4. Papers, Standards & Protocols

- **Bayer Ordered Dithering (1973)**
  - B. E. Bayer, *"An Optimum Method for Two-Level Rendition of Continuous-Tone Pictures,"* IEEE International Conference on Communications (ICC), Vol. 1, pp. 26-11 – 26-15, 1973.
  - Used for the 8×8 Bayer ordered threshold matrix in `z1_monitor/displays/xteink_eink.py` (1-bit E-Ink camera & workpiece preview) and `devices/xteink_firmware/src/epd_ssd1677.h`.
- **RFC 1321 — The MD5 Message-Digest Algorithm**
  - R. Rivest, April 1992 — https://datatracker.ietf.org/doc/html/rfc1321
  - Implemented standalone in `static/z1_standalone.js` for Makera Z1 `md5sum -e` SD upload deduplication in server-free browser mode.
- **CRC-16/XMODEM & XMODEM Protocol**
  - Ward Christensen (1977) & Chuck Forsberg CRC-16/XMODEM extensions (polynomial `0x1021`, init `0x0000`).
  - Used for Makera Z1 TCP `:2222` frame integrity and SD file transfers (`z1_monitor/core/protocol.py`, `static/z1_standalone.js`, `devices/esp32_pendant/src/z1_protocol.cpp`).
- **W3C Web Serial API**
  - Specification: https://wicg.github.io/serial/
  - Used in `static/z1_standalone.js` for direct browser-to-CNC USB control and in `static/monitor.js` (with `esptool-js`) for in-browser ESP32 flashing.
- **RFC 6455 — The WebSocket Protocol**
  - I. Fette & A. Melnikov, December 2011 — https://datatracker.ietf.org/doc/html/rfc6455
  - Used for live telemetry streaming (`WS /api/monitor/ws`) and enclosure camera streaming (`WS /api/monitor/camera/ws`).
