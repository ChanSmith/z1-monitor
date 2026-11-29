# Third-Party Licenses & Notices

`z1-monitor` itself is licensed under the **MIT License** (see [`LICENSE`](LICENSE)).

This document lists the third-party software bundled in this repository or linked into
optional release builds (Python server, static Web UI, ESP32/Xteink firmware, and Android app).

---

## 1. Bundled Directly in This Repository (`static/vendor/`)

### `esptool-js` (v0.7.1)
- **File:** `static/vendor/esptool-js.js`
- **Copyright:** Espressif Systems (Shanghai) Co., Ltd.
- **License:** Apache License, Version 2.0 (`Apache-2.0`)
- **Upstream:** https://github.com/espressif/esptool-js
- Licensed under the Apache License, Version 2.0. You may obtain a copy of the License at
  https://www.apache.org/licenses/LICENSE-2.0.

### `pako` (v2.1.0) *(embedded in `static/vendor/esptool-js.js`)*
- **Copyright:** Vitaly Puzrin and Andrei Tuputcyn (nodeca)
- **License:** MIT License AND Zlib License (`MIT AND Zlib`)
- **Upstream:** https://github.com/nodeca/pako

### `Roboto` & `Roboto Mono` *(pre-rasterized in `devices/esp32_touch_7/src/smooth_fonts.h`)*
- **Copyright:** Christian Robertson / Google LLC
- **License:** Apache License, Version 2.0 (`Apache-2.0`)
- **Upstream:** https://github.com/googlefonts/roboto-2 and https://github.com/googlefonts/RobotoMono

---

## 2. Python Server Dependencies (`pyproject.toml` / `requirements.txt`)

Installed separately by users via `pip`:

| Package | License | Upstream |
| :--- | :--- | :--- |
| `fastapi` | MIT | https://github.com/fastapi/fastapi |
| `uvicorn` | BSD-3-Clause | https://github.com/encode/uvicorn |
| `websockets` | BSD-3-Clause | https://github.com/python-websockets/websockets |
| `numpy` | BSD-3-Clause | https://github.com/numpy/numpy |
| `python-multipart` | Apache-2.0 | https://github.com/Kludex/python-multipart |
| `cryptography` | Apache-2.0 OR BSD-3-Clause | https://github.com/pyca/cryptography |
| `pytest` *(dev)* | MIT | https://github.com/pytest-dev/pytest |
| `httpx` *(dev)* | BSD-3-Clause | https://github.com/encode/httpx |
| `Pillow` | MIT-CMU | https://github.com/python-pillow/Pillow |

---

## 3. ESP32 / Xteink Firmware Dependencies & Release Binaries (`devices/`)

Compiled from source via PlatformIO (`platformio.ini`) and optionally distributed as
prebuilt `.bin` files in GitHub Releases:

| Component | License | Notes |
| :--- | :--- | :--- |
| `bblanchon/ArduinoJson` | MIT | https://github.com/bblanchon/ArduinoJson |
| `bitbank2/JPEGDEC` | Apache-2.0 | https://github.com/bitbank2/JPEGDEC |
| `moononournation/GFX Library for Arduino` (`Arduino_GFX`) | BSD-3-Clause | https://github.com/moononournation/Arduino_GFX |
| `Espressif ESP-IDF` | Apache-2.0 | https://github.com/espressif/esp-idf |
| `Arduino-ESP32` (`pioarduino/platform-espressif32`) | **LGPL-2.1** | https://github.com/espressif/arduino-esp32 — Full source and `platformio.ini` build files are provided in this repository so any user can rebuild/relink firmware binaries with modified LGPL-2.1 libraries. |
| `CrossPoint Reader` *(optional dual-boot `.bin` release asset)* | MIT | https://github.com/crosspoint-reader/crosspoint-reader |

---

## 4. Android Companion App (`devices/android_widget/`)

| Component | License | Upstream |
| :--- | :--- | :--- |
| `androidx.core:core-ktx` | Apache-2.0 | https://developer.android.com/jetpack/androidx |
| Kotlin Standard Library | Apache-2.0 | https://github.com/JetBrains/kotlin |
| `junit` *(unit tests only)* | EPL-1.0 | https://junit.org/junit4/ |
| `org.json` *(unit tests only)* | JSON License | https://github.com/stleary/JSON-java |
