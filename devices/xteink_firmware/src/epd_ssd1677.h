#pragma once
// ============================================================================
// epd_ssd1677.h — Production 800x480 E-Ink Driver & 1-Bit Canvas for Xteink
//
// Verified directly against CrossPoint Reader / FreeInk SDK hardware sources:
//   - FreeInkDisplay / Ssd1677Driver.cpp (GDEQ0426T82 / SSD1677 800x480)
//   - Uc8179Driver.cpp & Uc8279X4Driver.cpp (newer X4 / X4 Pro UltraChip glass)
//   - XteinkDetect.cpp (boot-time 3-wire SPI 0x71/0x70/0xA2 controller probe)
//
// Features:
//   * Automatic boot-time panel silicon detection on X4 Pro / X4 Classic so
//     both SSD1677 and UltraChip (UC8179 / UC8279) retail batches work out of
//     the box from a single firmware binary.
//   * Zero-heap frame streaming (chunked 128-byte stack bursts) for Full,
//     Half (single-pass clean anti-ghost scrub), and Fast differential updates.
//   * Zero-copy 2x full-screen invert attention flash for CNC tool changes.
//   * Complete 1-bit 800x480 Canvas with scalable 5x7 ASCII font, dithering,
//     progress bars, circles, and touch buttons for offline/fallback UI.
// ============================================================================

#include <Arduino.h>
#include <SPI.h>
#include <driver/gpio.h>

#include <algorithm>
#include <cstdint>
#include <cstring>

#include <z1_touch_layout.h>

namespace epd {

static constexpr int kWidth = 800;
static constexpr int kHeight = 480;
static constexpr int kWidthBytes = kWidth / 8;               // 100 bytes/row
static constexpr uint32_t kBufferBytes = kWidthBytes * kHeight;  // 48,000 bytes

// Pin mapping verified from FreeInk BoardConfig.h
#if defined(BOARD_XTEINK_X4PRO)
static constexpr int8_t kPinSclk = 12;
static constexpr int8_t kPinMosi = 11;
static constexpr int8_t kPinCs = 13;
static constexpr int8_t kPinDc = 18;
static constexpr int8_t kPinRst = 14;
static constexpr int8_t kPinBusy = 6;
static constexpr int8_t kPinSdSpiCs = -1;     // X4 Pro uses SDMMC, dedicated EPD SPI
static constexpr int8_t kPinSharedMiso = -1;  // Write-only SPI
static constexpr uint8_t kSsdBorderInit = 0x80;
static constexpr uint8_t kSsdBorderFull = 0xC0;
static constexpr uint8_t kSsdBorderFast = 0xC0;
#elif defined(BOARD_XTEINK_X4C)
static constexpr int8_t kPinSclk = 12;
static constexpr int8_t kPinMosi = 11;
static constexpr int8_t kPinCs = 13;
static constexpr int8_t kPinDc = 14;
static constexpr int8_t kPinRst = 10;
static constexpr int8_t kPinBusy = 18;
static constexpr int8_t kPinSdSpiCs = -1;
static constexpr int8_t kPinSharedMiso = -1;
static constexpr uint8_t kSsdBorderInit = 0x80;
static constexpr uint8_t kSsdBorderFull = 0xC0;
static constexpr uint8_t kSsdBorderFast = 0xC0;
#else  // BOARD_XTEINK_X4 (ESP32-C3)
static constexpr int8_t kPinSclk = 8;
static constexpr int8_t kPinMosi = 10;
static constexpr int8_t kPinCs = 21;
static constexpr int8_t kPinDc = 4;
static constexpr int8_t kPinRst = 5;
static constexpr int8_t kPinBusy = 6;
static constexpr int8_t kPinSdSpiCs = 12;    // Shared SPI bus with MicroSD CS=12
static constexpr int8_t kPinSharedMiso = 7;  // Shared SPI MISO=7 for MicroSD
static constexpr uint8_t kSsdBorderInit = 0x01;
static constexpr uint8_t kSsdBorderFull = 0x01;
static constexpr uint8_t kSsdBorderFast = 0x80;
#endif

enum class Controller : uint8_t {
  SSD1677 = 0,
  UC8179 = 1,
  UC8279 = 2,
};

enum class RefreshMode : uint8_t {
  Full = 0,  // Full multi-phase clean refresh (boot / view reset)
  Half = 1,  // Single-pass clean scrub (periodic ghost cleanup / modal close)
  Fast = 2,  // Sub-second differential update (live CNC telemetry & countdown)
};

class Panel {
 public:
  void begin() {
    // Release any deep-sleep hold on RST (X4 Pro holds RST HIGH across sleep).
    gpio_hold_dis(static_cast<gpio_num_t>(kPinRst));

    if (kPinSdSpiCs >= 0) {
      pinMode(kPinSdSpiCs, OUTPUT);
      digitalWrite(kPinSdSpiCs, HIGH);
    }

    pinMode(kPinCs, OUTPUT);
    digitalWrite(kPinCs, HIGH);
    pinMode(kPinDc, OUTPUT);
    digitalWrite(kPinDc, HIGH);
    pinMode(kPinRst, OUTPUT);
    digitalWrite(kPinRst, HIGH);
    pinMode(kPinBusy, INPUT);

#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
    // Probe 3-wire SPI before attaching the hardware SPI peripheral so units
    // with SSD1677, UC8179, or UC8279 controllers are auto-selected cleanly.
    ctrl_ = detectController3Wire();
#else
    ctrl_ = Controller::SSD1677;
#endif

    SPI.begin(kPinSclk, kPinSharedMiso, kPinMosi, -1);
    spiSettings_ = SPISettings(12000000, MSBFIRST, SPI_MODE0);

    needInitialClean_ = true;
    oldPlaneValid_ = false;
    screenOn_ = false;

    if (ctrl_ == Controller::SSD1677) {
      initSsd1677();
    } else if (ctrl_ == Controller::UC8179) {
      initUc8179();
    } else {
      initUc8279();
    }
  }

  Controller controller() const { return ctrl_; }

  const char* controllerName() const {
    switch (ctrl_) {
      case Controller::UC8179:
        return "UC8179";
      case Controller::UC8279:
        return "UC8279";
      default:
        return "SSD1677";
    }
  }

  void forceNextClean() { needInitialClean_ = true; }
  void setFlipped180(bool flip) {
    if (flipped180_ != flip) {
      flipped180_ = flip;
      needInitialClean_ = true;
      oldPlaneValid_ = false;
    }
  }
  bool isFlipped180() const { return flipped180_; }

  void setDarkMode(bool dark) {
    if (darkMode_ != dark) {
      darkMode_ = dark;
      needInitialClean_ = true;
      oldPlaneValid_ = false;
    }
  }
  bool isDarkMode() const { return darkMode_; }

  void display(const uint8_t* fb, RefreshMode mode = RefreshMode::Fast, bool turnOff = true,
               bool invertOutput = false) {
    if (!fb) return;
    if (needInitialClean_ && mode == RefreshMode::Fast) {
      mode = RefreshMode::Half;
    }

    const bool effectiveInvert = (invertOutput != darkMode_);

    if (ctrl_ == Controller::SSD1677) {
      displaySsd1677(fb, mode, turnOff, effectiveInvert);
    } else if (ctrl_ == Controller::UC8179) {
      displayUc8179(fb, mode, turnOff, effectiveInvert);
    } else {
      displayUc8279(fb, mode, turnOff, effectiveInvert);
    }

    needInitialClean_ = false;
  }

  // Silent across-the-shop attention flash for Makera Z1 tool-change pause:
  // performs 2 crisp full-screen polarity inversions and lands cleanly on `fb`.
  void flashAlertInvert2x(const uint8_t* fb) {
    if (!fb) return;
    for (int i = 0; i < 2; i++) {
      display(fb, RefreshMode::Fast, /*turnOff=*/false, /*invertOutput=*/true);
      delay(140);
      display(fb, (i == 1) ? RefreshMode::Half : RefreshMode::Fast, /*turnOff=*/(i == 1),
              /*invertOutput=*/false);
      if (i == 0) delay(140);
    }
  }

  void deepSleep() {
    if (ctrl_ == Controller::SSD1677) {
      ssdPowerOff();
      writeCmdData1(0x10, 0x03);  // Deep sleep mode 2
    } else {
      if (screenOn_) {
        writeCmd(0x02);  // POF
        waitUcIdleHigh(4000);
        screenOn_ = false;
      }
      writeCmdData1(0x07, 0xA5);  // DSLP
    }
  }

 private:
  Controller ctrl_ = Controller::SSD1677;
  SPISettings spiSettings_{12000000, MSBFIRST, SPI_MODE0};
  bool needInitialClean_ = true;
  bool oldPlaneValid_ = false;
  bool screenOn_ = false;
  bool flipped180_ = false;
  bool darkMode_ = false;

  static inline uint8_t bitRev8(uint8_t b) {
    static constexpr uint8_t kRev4[16] = {0x0, 0x8, 0x4, 0xC, 0x2, 0xA, 0x6, 0xE,
                                          0x1, 0x9, 0x5, 0xD, 0x3, 0xB, 0x7, 0xF};
    return static_cast<uint8_t>((kRev4[b & 0x0FU] << 4) | kRev4[b >> 4]);
  }

  // ── Low-level SPI helpers ──────────────────────────────────────────────────
  void writeCmd(uint8_t c) {
    if (kPinSdSpiCs >= 0) digitalWrite(kPinSdSpiCs, HIGH);
    SPI.beginTransaction(spiSettings_);
    digitalWrite(kPinCs, LOW);
    digitalWrite(kPinDc, LOW);
    SPI.transfer(c);
    digitalWrite(kPinDc, HIGH);
    digitalWrite(kPinCs, HIGH);
    SPI.endTransaction();
  }

  void writeCmdData1(uint8_t c, uint8_t d0) {
    writeCmdData(c, &d0, 1);
  }

  void writeCmdData(uint8_t c, const uint8_t* data, size_t len) {
    if (kPinSdSpiCs >= 0) digitalWrite(kPinSdSpiCs, HIGH);
    SPI.beginTransaction(spiSettings_);
    digitalWrite(kPinCs, LOW);
    digitalWrite(kPinDc, LOW);
    SPI.transfer(c);
    digitalWrite(kPinDc, HIGH);
    if (len > 0 && data != nullptr) {
      SPI.writeBytes(data, static_cast<uint32_t>(len));
    }
    digitalWrite(kPinCs, HIGH);
    SPI.endTransaction();
  }

  void hwReset(uint16_t lowMs) {
    digitalWrite(kPinRst, HIGH);
    delay(20);
    digitalWrite(kPinRst, LOW);
    delay(lowMs);
    digitalWrite(kPinRst, HIGH);
    delay(25);
  }

  // SSD1677 BUSY is active-HIGH (HIGH = working, LOW = idle).
  void waitSsdBusyLow(uint32_t timeoutMs = 15000, bool graceForActivation = false) {
    const uint32_t t0 = millis();
    if (graceForActivation) {
      while (digitalRead(kPinBusy) != HIGH && (millis() - t0) < 20) {
        delayMicroseconds(250);
      }
    }
    while (digitalRead(kPinBusy) == HIGH && (millis() - t0) < timeoutMs) {
      delay(2);
    }
  }

  // UC8179 / UC8279 BUSY_N is active-LOW (LOW = working, HIGH = idle).
  void waitUcIdleHigh(uint32_t timeoutMs = 15000, bool waitDropFirst = false) {
    const uint32_t t0 = millis();
    if (waitDropFirst) {
      while (digitalRead(kPinBusy) == HIGH && (millis() - t0) < 50) {
        delay(1);
      }
    } else {
      delay(1);
    }
    while (digitalRead(kPinBusy) == LOW && (millis() - t0) < timeoutMs) {
      delay(2);
    }
  }

  // ── Boot-time 3-wire SPI UltraChip vs SSD1677 Probe (XteinkDetect.cpp) ────
#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
  static void bitbangRead3Wire(uint8_t cmd, uint8_t* out, size_t len) {
    pinMode(kPinSclk, OUTPUT);
    digitalWrite(kPinSclk, LOW);
    pinMode(kPinMosi, OUTPUT);
    digitalWrite(kPinCs, LOW);
    digitalWrite(kPinDc, LOW);
    for (int bit = 7; bit >= 0; --bit) {
      digitalWrite(kPinMosi, (cmd >> bit) & 1);
      delayMicroseconds(1);
      digitalWrite(kPinSclk, HIGH);
      delayMicroseconds(1);
      digitalWrite(kPinSclk, LOW);
      delayMicroseconds(1);
    }
    digitalWrite(kPinDc, HIGH);
    pinMode(kPinMosi, INPUT_PULLUP);
    delayMicroseconds(2);
    for (size_t i = 0; i < len; ++i) {
      uint8_t v = 0;
      for (int bit = 7; bit >= 0; --bit) {
        if (digitalRead(kPinMosi)) v |= static_cast<uint8_t>(1U << bit);
        digitalWrite(kPinSclk, HIGH);
        delayMicroseconds(1);
        digitalWrite(kPinSclk, LOW);
        delayMicroseconds(1);
      }
      out[i] = v;
    }
    digitalWrite(kPinCs, HIGH);
    pinMode(kPinMosi, OUTPUT);
  }

  static bool nonUniformBytes(const uint8_t* buf, size_t n) {
    for (size_t i = 1; i < n; ++i) {
      if (buf[i] != buf[0]) return true;
    }
    return false;
  }

  Controller detectController3Wire() {
    uint8_t flg1 = 0, flg2 = 0;
    uint8_t ver1[5] = {}, ver2[5] = {};

    // Pass 1: short reset pulse
    digitalWrite(kPinRst, HIGH);
    delay(5);
    digitalWrite(kPinRst, LOW);
    delay(1);
    digitalWrite(kPinRst, HIGH);
    delay(3);
    bitbangRead3Wire(0x71, &flg1, 1);
    bitbangRead3Wire(0x70, ver1, 5);

    // Pass 2: full 50 ms reset + 30 ms MTP reload settle
    digitalWrite(kPinRst, LOW);
    delay(50);
    digitalWrite(kPinRst, HIGH);
    delay(30);
    bitbangRead3Wire(0x71, &flg2, 1);
    bitbangRead3Wire(0x70, ver2, 5);

    const bool flgValid = (flg1 != 0x00 && flg1 != 0xFF && (flg1 & 0x01) == 0x01) &&
                          (flg2 != 0x00 && flg2 != 0xFF && (flg2 & 0x01) == 0x01);
    if (!flgValid || std::memcmp(ver1, ver2, 5) != 0) {
      return Controller::SSD1677;
    }

    bool confirmedUc = nonUniformBytes(ver1, 5) && ver1[0] != 0x00 && ver1[0] != 0xFF;
    if (!confirmedUc) {
      uint8_t rmtp1[2] = {}, rmtp2[2] = {};
      bitbangRead3Wire(0xA2, rmtp1, 2);
      bitbangRead3Wire(0xA2, rmtp2, 2);
      if (std::memcmp(rmtp1, rmtp2, 2) == 0 &&
          (rmtp1[1] == 0xA5 || (rmtp1[0] != rmtp1[1] && rmtp1[0] != 0x00 && rmtp1[0] != 0xFF))) {
        confirmedUc = true;
      }
    }
    if (!confirmedUc) {
      return Controller::SSD1677;
    }

    const uint8_t lutVer = ver1[2];
    if (lutVer == 0x02 || lutVer == 0x03 || lutVer == 0x41 || lutVer == 0x42 ||
        lutVer == 0x67 || lutVer == 0x68 || lutVer == 0x69) {
      return Controller::UC8279;
    }
    return Controller::UC8179;
  }
#endif

  // ── Driver 1: Solomon Systech SSD1677 (800x480, GDEQ0426T82) ──────────────
  void initSsd1677() {
    hwReset(10);
    writeCmd(0x12);  // SWRESET
    delay(10);
    waitSsdBusyLow(4000);

    writeCmdData1(0x18, 0x80);  // Internal temperature sensor
    const uint8_t booster[5] = {0xAE, 0xC7, 0xC3, 0xC0, 0x80};
    writeCmdData(0x0C, booster, sizeof(booster));
    const uint8_t drvOut[3] = {static_cast<uint8_t>((kHeight - 1) & 0xFF),
                               static_cast<uint8_t>((kHeight - 1) >> 8), 0x02};
    writeCmdData(0x01, drvOut, sizeof(drvOut));
    writeCmdData1(0x3C, kSsdBorderInit);

    ssdSetFullRamArea();
    writeCmdData1(0x46, 0xF7);  // Auto-fill BW RAM white
    waitSsdBusyLow(4000);
    writeCmdData1(0x47, 0xF7);  // Auto-fill RED RAM white
    waitSsdBusyLow(4000);
  }

  void ssdSetFullRamArea() {
    writeCmdData1(0x11, 0x01);  // X increment, Y decrement (gates reversed on X4 glass)
    // Note: SSD1677 X addresses are pixel counts (0..799 = 0x031F), NOT byte counts!
    const uint8_t xRange[4] = {0x00, 0x00, static_cast<uint8_t>((kWidth - 1) & 0xFF),
                               static_cast<uint8_t>((kWidth - 1) >> 8)};
    const uint8_t yRange[4] = {static_cast<uint8_t>((kHeight - 1) & 0xFF),
                               static_cast<uint8_t>((kHeight - 1) >> 8), 0x00, 0x00};
    const uint8_t xCnt[2] = {0x00, 0x00};
    const uint8_t yCnt[2] = {static_cast<uint8_t>((kHeight - 1) & 0xFF),
                             static_cast<uint8_t>((kHeight - 1) >> 8)};
    writeCmdData(0x44, xRange, sizeof(xRange));
    writeCmdData(0x45, yRange, sizeof(yRange));
    writeCmdData(0x4E, xCnt, sizeof(xCnt));
    writeCmdData(0x4F, yCnt, sizeof(yCnt));
  }

  void ssdStreamRam(uint8_t ramCmd, const uint8_t* fb, bool invert) {
    if (kPinSdSpiCs >= 0) digitalWrite(kPinSdSpiCs, HIGH);
    SPI.beginTransaction(spiSettings_);
    digitalWrite(kPinCs, LOW);
    digitalWrite(kPinDc, LOW);
    SPI.transfer(ramCmd);
    digitalWrite(kPinDc, HIGH);
    if (!invert && !flipped180_) {
      SPI.writeBytes(fb, kBufferBytes);
    } else if (!flipped180_) {
      uint8_t chunk[128];
      for (uint32_t off = 0; off < kBufferBytes; off += sizeof(chunk)) {
        const uint32_t n = std::min<uint32_t>(sizeof(chunk), kBufferBytes - off);
        for (uint32_t i = 0; i < n; ++i) chunk[i] = static_cast<uint8_t>(fb[off + i] ^ 0xFFU);
        SPI.writeBytes(chunk, n);
      }
    } else {
      uint8_t chunk[128];
      for (uint32_t off = 0; off < kBufferBytes; off += sizeof(chunk)) {
        const uint32_t n = std::min<uint32_t>(sizeof(chunk), kBufferBytes - off);
        for (uint32_t i = 0; i < n; ++i) {
          uint8_t v = bitRev8(fb[kBufferBytes - 1 - (off + i)]);
          chunk[i] = invert ? static_cast<uint8_t>(v ^ 0xFFU) : v;
        }
        SPI.writeBytes(chunk, n);
      }
    }
    digitalWrite(kPinCs, HIGH);
    SPI.endTransaction();
  }

  void ssdPowerOff() {
    if (!screenOn_) return;
    writeCmdData1(0x3C, kSsdBorderInit);
    writeCmdData1(0x22, 0x03);  // ANALOG_OFF | CLOCK_OFF
    writeCmd(0x20);
    delay(1);
    waitSsdBusyLow(3000);
    screenOn_ = false;
  }

  void displaySsd1677(const uint8_t* fb, RefreshMode mode, bool turnOff, bool invert) {
    ssdSetFullRamArea();
    ssdStreamRam(0x24, fb, invert);
    if (mode != RefreshMode::Fast) {
      ssdStreamRam(0x26, fb, invert);
    }

    const uint8_t ctrl1[2] = {(mode == RefreshMode::Fast) ? static_cast<uint8_t>(0x00)
                                                          : static_cast<uint8_t>(0x40),
                              0x00};
    writeCmdData(0x21, ctrl1, 2);

    if (mode == RefreshMode::Half) {
      writeCmdData1(0x1A, 0x5A);  // OEM single-pass clean temperature
    } else {
      writeCmdData1(0x18, 0x80);
    }

    writeCmdData1(0x3C, (mode == RefreshMode::Fast) ? kSsdBorderFast : kSsdBorderFull);
    const uint8_t seq = (mode == RefreshMode::Fast)   ? 0xFC
                        : (mode == RefreshMode::Half) ? 0xD7
                                                      : 0xF7;
    writeCmdData1(0x22, seq);
    writeCmd(0x20);  // MASTER_ACTIVATION
    waitSsdBusyLow(15000, /*graceForActivation=*/true);

    const bool seqPoweredOff = (seq & 0x03) != 0;
    screenOn_ = !seqPoweredOff;

    // Resync both BW and RED controller planes so the next single-buffer Fast
    // refresh diffs cleanly against the exact frame currently on the glass.
    ssdSetFullRamArea();
    ssdStreamRam(0x24, fb, invert);
    ssdStreamRam(0x26, fb, invert);
    oldPlaneValid_ = true;

    if (turnOff && screenOn_) {
      ssdPowerOff();
    }
  }

  // ── Driver 2: UltraChip UC8179 (800x480 in 800x600 gate space) ────────────
  void initUc8179() {
    hwReset(50);
    const uint8_t psr[2] = {0x3F, 0x0A};
    const uint8_t tres[4] = {0x03, 0x20, 0x02, 0x58};  // 800 x 600
    const uint8_t gsst[4] = {0x00, 0x00, 0x00, 0x00};
    const uint8_t btst[4] = {0x25, 0x25, 0x3C, 0x25};
    writeCmdData(0x00, psr, 2);
    writeCmdData(0x61, tres, 4);
    writeCmdData(0x65, gsst, 4);
    writeCmdData1(0x03, 0x20);
    writeCmdData(0x06, btst, 4);
    writeCmdData1(0xE1, 0x02);
    writeCmdData1(0xE3, 0x22);
  }

  void ucFillPlane600(uint8_t ramCmd, uint8_t fillByte) {
    uint8_t row[kWidthBytes];
    std::memset(row, fillByte, sizeof(row));
    SPI.beginTransaction(spiSettings_);
    digitalWrite(kPinCs, LOW);
    digitalWrite(kPinDc, LOW);
    SPI.transfer(ramCmd);
    digitalWrite(kPinDc, HIGH);
    for (int y = 0; y < 600; ++y) {
      SPI.writeBytes(row, sizeof(row));
    }
    digitalWrite(kPinCs, HIGH);
    SPI.endTransaction();
  }

  // UC8179 streams visible rows reversed (y = 479..0) + 120 trailing 0xFF rows.
  void uc8179StreamPlane(uint8_t ramCmd, const uint8_t* fb, bool invert) {
    uint8_t row[kWidthBytes];
    SPI.beginTransaction(spiSettings_);
    digitalWrite(kPinCs, LOW);
    digitalWrite(kPinDc, LOW);
    SPI.transfer(ramCmd);
    digitalWrite(kPinDc, HIGH);
    for (int step = 0; step < kHeight; ++step) {
      const int y = flipped180_ ? step : (kHeight - 1 - step);
      const uint8_t* src = fb + static_cast<uint32_t>(y) * kWidthBytes;
      if (!invert && !flipped180_) {
        SPI.writeBytes(src, kWidthBytes);
      } else if (!flipped180_) {
        for (int i = 0; i < kWidthBytes; ++i) row[i] = static_cast<uint8_t>(src[i] ^ 0xFFU);
        SPI.writeBytes(row, kWidthBytes);
      } else {
        for (int i = 0; i < kWidthBytes; ++i) {
          uint8_t v = bitRev8(src[kWidthBytes - 1 - i]);
          row[i] = invert ? static_cast<uint8_t>(v ^ 0xFFU) : v;
        }
        SPI.writeBytes(row, kWidthBytes);
      }
    }
    std::memset(row, 0xFF, sizeof(row));
    for (int y = kHeight; y < 600; ++y) {
      SPI.writeBytes(row, sizeof(row));
    }
    digitalWrite(kPinCs, HIGH);
    SPI.endTransaction();
  }

  void displayUc8179(const uint8_t* fb, RefreshMode mode, bool turnOff, bool invert) {
    const bool scrub = (mode == RefreshMode::Half);
    const bool fast = (mode == RefreshMode::Fast) && oldPlaneValid_;

    uc8179StreamPlane(0x13, fb, invert);
    if (!fast) {
      if (scrub) {
        uc8179StreamPlane(0x10, fb, !invert);  // Complement forces every pixel to scrub
      } else {
        ucFillPlane600(0x10, 0xFF);
      }
    }

    const uint8_t cdiActive[2] = {0x29, 0x07};
    const uint8_t psrOtp[2] = {0x1F, 0x0A};
    writeCmdData(0x50, cdiActive, 2);
    writeCmdData1(0xE0, 0x02);
    writeCmdData1(0xE5, fast ? 0x5A : 0x1E);
    writeCmdData(0x00, psrOtp, 2);
    if (fast) {
      writeCmdData1(0x03, 0x20);
      writeCmdData1(0xE1, 0x02);
    }

    if (!screenOn_) {
      writeCmd(0x04);  // PON
      waitUcIdleHigh(5000);
      screenOn_ = true;
    }

    if (fast) writeCmd(0x91);  // PTIN
    writeCmd(0x12);            // DRF
    waitUcIdleHigh(15000, /*waitDropFirst=*/true);
    if (fast) writeCmd(0x92);  // PTOUT

    const uint8_t cdiIdle[2] = {0xA9, 0x07};
    writeCmdData(0x50, cdiIdle, 2);
    uc8179StreamPlane(0x10, fb, invert);  // Sync OLD plane
    oldPlaneValid_ = true;

    if (turnOff && screenOn_) {
      writeCmd(0x02);  // POF
      waitUcIdleHigh(4000);
      screenOn_ = false;
    }
  }

  // ── Driver 3: UltraChip UC8279 (800x480 with 120-gate leading offset) ─────
  void initUc8279() {
    hwReset(50);
    const uint8_t psr[2] = {0x37, 0x4D};
    const uint8_t tres[4] = {0x03, 0x20, 0x02, 0x58};  // 800 x 600
    const uint8_t gsst[4] = {0x00, 0x00, 0x00, 0x00};
    writeCmdData(0x00, psr, 2);
    writeCmdData(0x61, tres, 4);
    writeCmdData(0x65, gsst, 4);
    writeCmdData1(0x03, 0x20);
#if defined(BOARD_XTEINK_X4PRO)
    writeCmdData1(0x30, 0x0E);  // PLL programmed on X4 Pro
#endif
    writeCmdData1(0xE1, 0x02);
  }

  // UC8279 has a 120-gate header offset, then visible rows forward (y = 0..479).
  void uc8279StreamPlane(uint8_t ramCmd, const uint8_t* fb, bool invert) {
    uint8_t row[kWidthBytes];
    std::memset(row, 0xFF, sizeof(row));
    SPI.beginTransaction(spiSettings_);
    digitalWrite(kPinCs, LOW);
    digitalWrite(kPinDc, LOW);
    SPI.transfer(ramCmd);
    digitalWrite(kPinDc, HIGH);
    for (int y = 0; y < 120; ++y) {
      SPI.writeBytes(row, sizeof(row));
    }
    for (int step = 0; step < kHeight; ++step) {
      const int y = flipped180_ ? (kHeight - 1 - step) : step;
      const uint8_t* src = fb + static_cast<uint32_t>(y) * kWidthBytes;
      if (!invert && !flipped180_) {
        SPI.writeBytes(src, kWidthBytes);
      } else if (!flipped180_) {
        for (int i = 0; i < kWidthBytes; ++i) row[i] = static_cast<uint8_t>(src[i] ^ 0xFFU);
        SPI.writeBytes(row, kWidthBytes);
      } else {
        for (int i = 0; i < kWidthBytes; ++i) {
          uint8_t v = bitRev8(src[kWidthBytes - 1 - i]);
          row[i] = invert ? static_cast<uint8_t>(v ^ 0xFFU) : v;
        }
        SPI.writeBytes(row, kWidthBytes);
      }
    }
    digitalWrite(kPinCs, HIGH);
    SPI.endTransaction();
  }

  void displayUc8279(const uint8_t* fb, RefreshMode mode, bool turnOff, bool invert) {
    const bool scrub = (mode == RefreshMode::Half);
    const bool fast = (mode == RefreshMode::Fast) && oldPlaneValid_;

    uc8279StreamPlane(0x13, fb, invert);
    if (!fast) {
      if (scrub) {
        uc8279StreamPlane(0x10, fb, !invert);
      } else {
        ucFillPlane600(0x10, 0xFF);
      }
    }

    writeCmdData1(0x50, fast ? 0xD7 : 0x97);  // 1-byte CDI on UC8279
    writeCmdData1(0xE0, 0x02);
    writeCmdData1(0xE5, fast ? 0x5A : 0x1E);
    if (fast) {
      writeCmdData1(0x03, 0x20);
      writeCmdData1(0xE1, 0x02);
    }

    if (!screenOn_) {
      writeCmd(0x04);  // PON
      waitUcIdleHigh(5000);
      screenOn_ = true;
    }

    if (fast) {
      // UC8279 requires explicit PTL (0x90) window covering gates 120..599.
      const uint8_t ptl[9] = {0x00, 0x00, 0x03, 0x1F, 0x00, 0x78, 0x02, 0x57, 0x01};
      writeCmd(0x91);  // PTIN
      writeCmdData(0x90, ptl, sizeof(ptl));
    }

    // Must write PSR after PON on UC8279 (PON reloads MTP).
    const uint8_t psrOtp[2] = {0x17, 0x4D};
    writeCmdData(0x00, psrOtp, 2);
    writeCmd(0x12);  // DRF
    waitUcIdleHigh(15000, /*waitDropFirst=*/true);
    if (fast) writeCmd(0x92);  // PTOUT

    uc8279StreamPlane(0x10, fb, invert);
    oldPlaneValid_ = true;

    if (turnOff && screenOn_) {
      writeCmd(0x02);  // POF
      waitUcIdleHigh(4000);
      screenOn_ = false;
    }
  }
};

// ============================================================================
// Crisp 5x7 Printable ASCII + Degree Font in Flash (.rodata / PROGMEM)
// ============================================================================
// Column-major: 5 columns per glyph, bit 0 = top row, bit 6 = bottom row.
// Index 95 (`kDegreeGlyphIdx`) is a raised superscript hollow ring for '°'
// (`0xB0` / UTF-8 `0xC2 0xB0`) strictly in rows 0..2 (rows 3..6 blank).
static constexpr uint8_t kDegreeGlyphIdx = 95;
alignas(4) static const uint8_t kFont5x7[96][5] PROGMEM = {
    {0x00, 0x00, 0x00, 0x00, 0x00},  // 0x20 ' '
    {0x00, 0x00, 0x5F, 0x00, 0x00},  // 0x21 '!'
    {0x00, 0x07, 0x00, 0x07, 0x00},  // 0x22 '"'
    {0x14, 0x7F, 0x14, 0x7F, 0x14},  // 0x23 '#'
    {0x24, 0x2A, 0x7F, 0x2A, 0x12},  // 0x24 '$'
    {0x23, 0x13, 0x08, 0x64, 0x62},  // 0x25 '%'
    {0x36, 0x49, 0x55, 0x22, 0x50},  // 0x26 '&'
    {0x00, 0x05, 0x03, 0x00, 0x00},  // 0x27 '\''
    {0x00, 0x1C, 0x22, 0x41, 0x00},  // 0x28 '('
    {0x00, 0x41, 0x22, 0x1C, 0x00},  // 0x29 ')'
    {0x14, 0x08, 0x3E, 0x08, 0x14},  // 0x2A '*'
    {0x08, 0x08, 0x3E, 0x08, 0x08},  // 0x2B '+'
    {0x00, 0x50, 0x30, 0x00, 0x00},  // 0x2C ','
    {0x08, 0x08, 0x08, 0x08, 0x08},  // 0x2D '-'
    {0x00, 0x60, 0x60, 0x00, 0x00},  // 0x2E '.'
    {0x20, 0x10, 0x08, 0x04, 0x02},  // 0x2F '/'
    {0x3E, 0x51, 0x49, 0x45, 0x3E},  // 0x30 '0'
    {0x00, 0x42, 0x7F, 0x40, 0x00},  // 0x31 '1'
    {0x42, 0x61, 0x51, 0x49, 0x46},  // 0x32 '2'
    {0x21, 0x41, 0x45, 0x4B, 0x31},  // 0x33 '3'
    {0x18, 0x14, 0x12, 0x7F, 0x10},  // 0x34 '4'
    {0x27, 0x45, 0x45, 0x45, 0x39},  // 0x35 '5'
    {0x3C, 0x4A, 0x49, 0x49, 0x30},  // 0x36 '6'
    {0x01, 0x71, 0x09, 0x05, 0x03},  // 0x37 '7'
    {0x36, 0x49, 0x49, 0x49, 0x36},  // 0x38 '8'
    {0x06, 0x49, 0x49, 0x29, 0x1E},  // 0x39 '9'
    {0x00, 0x36, 0x36, 0x00, 0x00},  // 0x3A ':'
    {0x00, 0x56, 0x36, 0x00, 0x00},  // 0x3B ';'
    {0x08, 0x14, 0x22, 0x41, 0x00},  // 0x3C '<'
    {0x14, 0x14, 0x14, 0x14, 0x14},  // 0x3D '='
    {0x00, 0x41, 0x22, 0x14, 0x08},  // 0x3E '>'
    {0x02, 0x01, 0x51, 0x09, 0x06},  // 0x3F '?'
    {0x32, 0x49, 0x79, 0x41, 0x3E},  // 0x40 '@'
    {0x7E, 0x11, 0x11, 0x11, 0x7E},  // 0x41 'A'
    {0x7F, 0x49, 0x49, 0x49, 0x36},  // 0x42 'B'
    {0x3E, 0x41, 0x41, 0x41, 0x22},  // 0x43 'C'
    {0x7F, 0x41, 0x41, 0x22, 0x1C},  // 0x44 'D'
    {0x7F, 0x49, 0x49, 0x49, 0x41},  // 0x45 'E'
    {0x7F, 0x09, 0x09, 0x09, 0x01},  // 0x46 'F'
    {0x3E, 0x41, 0x49, 0x49, 0x7A},  // 0x47 'G'
    {0x7F, 0x08, 0x08, 0x08, 0x7F},  // 0x48 'H'
    {0x00, 0x41, 0x7F, 0x41, 0x00},  // 0x49 'I'
    {0x20, 0x40, 0x41, 0x3F, 0x01},  // 0x4A 'J'
    {0x7F, 0x08, 0x14, 0x22, 0x41},  // 0x4B 'K'
    {0x7F, 0x40, 0x40, 0x40, 0x40},  // 0x4C 'L'
    {0x7F, 0x02, 0x0C, 0x02, 0x7F},  // 0x4D 'M'
    {0x7F, 0x04, 0x08, 0x10, 0x7F},  // 0x4E 'N'
    {0x3E, 0x41, 0x41, 0x41, 0x3E},  // 0x4F 'O'
    {0x7F, 0x09, 0x09, 0x09, 0x06},  // 0x50 'P'
    {0x3E, 0x41, 0x51, 0x21, 0x5E},  // 0x51 'Q'
    {0x7F, 0x09, 0x19, 0x29, 0x46},  // 0x52 'R'
    {0x46, 0x49, 0x49, 0x49, 0x31},  // 0x53 'S'
    {0x01, 0x01, 0x7F, 0x01, 0x01},  // 0x54 'T'
    {0x3F, 0x40, 0x40, 0x40, 0x3F},  // 0x55 'U'
    {0x1F, 0x20, 0x40, 0x20, 0x1F},  // 0x56 'V'
    {0x3F, 0x40, 0x38, 0x40, 0x3F},  // 0x57 'W'
    {0x63, 0x14, 0x08, 0x14, 0x63},  // 0x58 'X'
    {0x07, 0x08, 0x70, 0x08, 0x07},  // 0x59 'Y'
    {0x61, 0x51, 0x49, 0x45, 0x43},  // 0x5A 'Z'
    {0x00, 0x7F, 0x41, 0x41, 0x00},  // 0x5B '['
    {0x02, 0x04, 0x08, 0x10, 0x20},  // 0x5C '\\'
    {0x00, 0x41, 0x41, 0x7F, 0x00},  // 0x5D ']'
    {0x04, 0x02, 0x01, 0x02, 0x04},  // 0x5E '^'
    {0x40, 0x40, 0x40, 0x40, 0x40},  // 0x5F '_'
    {0x00, 0x01, 0x02, 0x04, 0x00},  // 0x60 '`'
    {0x20, 0x54, 0x54, 0x54, 0x78},  // 0x61 'a'
    {0x7F, 0x48, 0x44, 0x44, 0x38},  // 0x62 'b'
    {0x38, 0x44, 0x44, 0x44, 0x20},  // 0x63 'c'
    {0x38, 0x44, 0x44, 0x48, 0x7F},  // 0x64 'd'
    {0x38, 0x54, 0x54, 0x54, 0x18},  // 0x65 'e'
    {0x08, 0x7E, 0x09, 0x01, 0x02},  // 0x66 'f'
    {0x0C, 0x52, 0x52, 0x52, 0x3E},  // 0x67 'g'
    {0x7F, 0x08, 0x04, 0x04, 0x78},  // 0x68 'h'
    {0x00, 0x44, 0x7D, 0x40, 0x00},  // 0x69 'i'
    {0x20, 0x40, 0x44, 0x3D, 0x00},  // 0x6A 'j'
    {0x7F, 0x10, 0x28, 0x44, 0x00},  // 0x6B 'k'
    {0x00, 0x41, 0x7F, 0x40, 0x00},  // 0x6C 'l'
    {0x7C, 0x04, 0x18, 0x04, 0x78},  // 0x6D 'm'
    {0x7C, 0x08, 0x04, 0x04, 0x78},  // 0x6E 'n'
    {0x38, 0x44, 0x44, 0x44, 0x38},  // 0x6F 'o'
    {0x7C, 0x14, 0x14, 0x14, 0x08},  // 0x70 'p'
    {0x08, 0x14, 0x14, 0x18, 0x7C},  // 0x71 'q'
    {0x7C, 0x08, 0x04, 0x04, 0x08},  // 0x72 'r'
    {0x48, 0x54, 0x54, 0x54, 0x20},  // 0x73 's'
    {0x04, 0x3F, 0x44, 0x40, 0x20},  // 0x74 't'
    {0x3C, 0x40, 0x40, 0x20, 0x7C},  // 0x75 'u'
    {0x1C, 0x20, 0x40, 0x20, 0x1C},  // 0x76 'v'
    {0x3C, 0x40, 0x30, 0x40, 0x3C},  // 0x77 'w'
    {0x44, 0x28, 0x10, 0x28, 0x44},  // 0x78 'x'
    {0x0C, 0x50, 0x50, 0x50, 0x3C},  // 0x79 'y'
    {0x44, 0x64, 0x54, 0x4C, 0x44},  // 0x7A 'z'
    {0x00, 0x08, 0x36, 0x41, 0x00},  // 0x7B '{'
    {0x00, 0x00, 0x7F, 0x00, 0x00},  // 0x7C '|'
    {0x00, 0x41, 0x36, 0x08, 0x00},  // 0x7D '}'
    {0x10, 0x08, 0x08, 0x10, 0x08},  // 0x7E '~'
    {0x02, 0x05, 0x05, 0x02, 0x00},  // 95: '°' (0xB0 / 0xC2 0xB0) superscript ring (rows 0..2)
};

// ============================================================================
// Canvas — Zero-Heap 800x480 1-Bit Drawing Surface (MSB-first, 1=white, 0=black)
// ============================================================================
class Canvas {
 public:
  explicit Canvas(uint8_t* fb) : fb_(fb) {}

  void clear(bool white = true) {
    if (fb_) std::memset(fb_, white ? 0xFF : 0x00, kBufferBytes);
  }

  inline void setPixel(int x, int y, bool black = true) {
    if (!fb_ || x < 0 || x >= kWidth || y < 0 || y >= kHeight) return;
    uint8_t& cell = fb_[y * kWidthBytes + (x >> 3)];
    const uint8_t mask = static_cast<uint8_t>(0x80U >> (x & 7));
    if (black)
      cell &= static_cast<uint8_t>(~mask);
    else
      cell |= mask;
  }

  void drawHLine(int x, int y, int w, bool black = true) {
    if (y < 0 || y >= kHeight || w <= 0) return;
    int x0 = std::max(0, x);
    int x1 = std::min(kWidth, x + w);
    for (int px = x0; px < x1; ++px) setPixel(px, y, black);
  }

  void drawVLine(int x, int y, int h, bool black = true) {
    if (x < 0 || x >= kWidth || h <= 0) return;
    int y0 = std::max(0, y);
    int y1 = std::min(kHeight, y + h);
    for (int py = y0; py < y1; ++py) setPixel(x, py, black);
  }

  void drawLine(int x0, int y0, int x1, int y1, bool black = true) {
    int dx = std::abs(x1 - x0), sx = x0 < x1 ? 1 : -1;
    int dy = -std::abs(y1 - y0), sy = y0 < y1 ? 1 : -1;
    int err = dx + dy;
    while (true) {
      setPixel(x0, y0, black);
      if (x0 == x1 && y0 == y1) break;
      int e2 = 2 * err;
      if (e2 >= dy) {
        err += dy;
        x0 += sx;
      }
      if (e2 <= dx) {
        err += dx;
        y0 += sy;
      }
    }
  }

  void fillRect(int x, int y, int w, int h, bool black = true) {
    if (!fb_ || w <= 0 || h <= 0) return;
    int x0 = std::max(0, x);
    int y0 = std::max(0, y);
    int x1 = std::min(kWidth, x + w);
    int y1 = std::min(kHeight, y + h);
    for (int py = y0; py < y1; ++py) {
      for (int px = x0; px < x1; ++px) {
        setPixel(px, py, black);
      }
    }
  }

  void drawRect(int x, int y, int w, int h, int thickness = 1, bool black = true) {
    for (int t = 0; t < thickness; ++t) {
      drawHLine(x + t, y + t, w - 2 * t, black);
      drawHLine(x + t, y + h - 1 - t, w - 2 * t, black);
      drawVLine(x + t, y + t, h - 2 * t, black);
      drawVLine(x + w - 1 - t, y + t, h - 2 * t, black);
    }
  }

  // Bayer-ordered 1-bit halftone fill (level 1=25%, 2=50% checkerboard, 3=75%).
  void fillDitherRect(int x, int y, int w, int h, uint8_t level = 1) {
    if (!fb_ || w <= 0 || h <= 0) return;
    int x0 = std::max(0, x);
    int y0 = std::max(0, y);
    int x1 = std::min(kWidth, x + w);
    int y1 = std::min(kHeight, y + h);
    for (int py = y0; py < y1; ++py) {
      for (int px = x0; px < x1; ++px) {
        bool black = false;
        if (level == 1) {
          black = ((px & 1) == 0) && ((py & 1) == 0);
        } else if (level == 2) {
          black = ((px + py) & 1) == 0;
        } else {
          black = !(((px & 1) == 1) && ((py & 1) == 1));
        }
        setPixel(px, py, black);
      }
    }
  }

  void invertRect(int x, int y, int w, int h) {
    if (!fb_ || w <= 0 || h <= 0) return;
    int x0 = std::max(0, x);
    int y0 = std::max(0, y);
    int x1 = std::min(kWidth, x + w);
    int y1 = std::min(kHeight, y + h);
    for (int py = y0; py < y1; ++py) {
      uint8_t* row = fb_ + py * kWidthBytes;
      for (int px = x0; px < x1; ++px) {
        row[px >> 3] ^= static_cast<uint8_t>(0x80U >> (px & 7));
      }
    }
  }

  void drawCircle(int cx, int cy, int r, bool black = true) {
    int x = r, y = 0, err = 1 - r;
    while (x >= y) {
      setPixel(cx + x, cy + y, black);
      setPixel(cx + y, cy + x, black);
      setPixel(cx - y, cy + x, black);
      setPixel(cx - x, cy + y, black);
      setPixel(cx - x, cy - y, black);
      setPixel(cx - y, cy - x, black);
      setPixel(cx + y, cy - x, black);
      setPixel(cx + x, cy - y, black);
      ++y;
      if (err < 0) {
        err += 2 * y + 1;
      } else {
        --x;
        err += 2 * (y - x + 1);
      }
    }
  }

  void fillCircle(int cx, int cy, int r, bool black = true) {
    if (r <= 0) {
      setPixel(cx, cy, black);
      return;
    }
    for (int dy = -r; dy <= r; ++dy) {
      for (int dx = -r; dx <= r; ++dx) {
        if (dx * dx + dy * dy <= r * r) {
          setPixel(cx + dx, cy + dy, black);
        }
      }
    }
  }

  // 22x14 battery icon with proportional charge fill (black=false draws white on dark header).
  void drawBatteryIcon(int x, int y, int pct, bool charging, bool black = false) {
    (void)charging;
    drawRect(x, y, 19, 14, 2, black);
    fillRect(x + 19, y + 4, 3, 6, black);
    if (pct >= 0) {
      const int clamped = std::max(0, std::min(100, pct));
      const int fillW = (13 * clamped + 50) / 100;
      if (fillW > 0) {
        fillRect(x + 3, y + 3, fillW, 8, black);
      }
    }
  }

  // 15x15 4-way Move cross icon with N/S/E/W arrowheads (for Feed Override %).
  void drawFeedMoveIcon(int x, int y, bool black = false) {
    const int cx = x + 7;
    const int cy = y + 7;
    drawVLine(cx, y + 1, 13, black);
    drawHLine(x + 1, cy, 13, black);
    // North arrowhead
    setPixel(cx, y, black);
    drawHLine(cx - 1, y + 1, 3, black);
    drawHLine(cx - 2, y + 2, 5, black);
    // South arrowhead
    setPixel(cx, y + 14, black);
    drawHLine(cx - 1, y + 13, 3, black);
    drawHLine(cx - 2, y + 12, 5, black);
    // West arrowhead
    setPixel(x, cy, black);
    drawVLine(x + 1, cy - 1, 3, black);
    drawVLine(x + 2, cy - 2, 5, black);
    // East arrowhead
    setPixel(x + 14, cy, black);
    drawVLine(x + 13, cy - 1, 3, black);
    drawVLine(x + 12, cy - 2, 5, black);
  }

  // 15x15 vertical spindle shaft with curved rotating arrow (for Speed Override %).
  void drawSpeedSpindleIcon(int x, int y, bool black = false) {
    static constexpr uint16_t kRows[15] = {
        0x01C0,  // ......###...... (chuck)
        0x0080,  // .......#.......
        0x0080,  // .......#.......
        0x1CA8,  // ..###..#.#.##.. (back arc behind shaft)
        0x2084,  // .#.....#....#..
        0x4082,  // #......#.....#.
        0x4090,  // #......#..#.... (upper arrowhead barb)
        0x2088,  // .#.....#...#...
        0x1FFC,  // ..###########.. (front arc sweeping across shaft to tip)
        0x0088,  // .......#...#... (lower arrowhead barb)
        0x0090,  // .......#..#....
        0x0080,  // .......#.......
        0x0080,  // .......#.......
        0x01C0,  // ......###...... (cutter cone)
        0x0080,  // .......#....... (tip)
    };
    for (int ry = 0; ry < 15; ++ry) {
      const uint16_t row = kRows[ry];
      for (int rx = 0; rx < 15; ++rx) {
        if ((row >> (14 - rx)) & 0x01U) {
          setPixel(x + rx, y + ry, black);
        }
      }
    }
  }

  // 16x16 crescent moon icon for Dark Theme toggle.
  void drawMoonIcon(int x, int y, bool black = false) {
    static constexpr uint16_t kRows[16] = {
        0x0000, 0x0380, 0x0FC0, 0x1F00, 0x3E00, 0x7C00, 0x7C00, 0x7C00,
        0x7C00, 0x7C00, 0x3E00, 0x3F80, 0x1FF0, 0x0FFE, 0x03F8, 0x0000,
    };
    for (int ry = 0; ry < 16; ++ry) {
      const uint16_t row = kRows[ry];
      for (int rx = 0; rx < 16; ++rx) {
        if ((row >> (15 - rx)) & 0x01U) setPixel(x + rx, y + ry, black);
      }
    }
  }

  // 16x16 sun with 8 rays for Light Theme toggle.
  void drawSunIcon(int x, int y, bool black = false) {
    static constexpr uint16_t kRows[16] = {
        0x0180, 0x0180, 0x2184, 0x1008, 0x07E0, 0x0FF0, 0x0FF0, 0xCFF3,
        0xCFF3, 0x0FF0, 0x0FF0, 0x07E0, 0x1008, 0x2184, 0x0180, 0x0180,
    };
    for (int ry = 0; ry < 16; ++ry) {
      const uint16_t row = kRows[ry];
      for (int rx = 0; rx < 16; ++rx) {
        if ((row >> (15 - rx)) & 0x01U) setPixel(x + rx, y + ry, black);
      }
    }
  }

  // 16x16 circular refresh arrow icon for Full E-Ink Refresh button.
  void drawRefreshIcon(int x, int y, bool black = false) {
    static constexpr uint16_t kRows[16] = {
        0x0000, 0x07E0, 0x1FF8, 0x383C, 0x700E, 0x601E, 0x603E, 0x6000,
        0x6000, 0x6000, 0x700C, 0x381C, 0x1FF8, 0x07E0, 0x0000, 0x0000,
    };
    for (int ry = 0; ry < 16; ++ry) {
      const uint16_t row = kRows[ry];
      for (int rx = 0; rx < 16; ++rx) {
        if ((row >> (15 - rx)) & 0x01U) setPixel(x + rx, y + ry, black);
      }
    }
  }

  // 16x16 crisp thick close X icon for Dropdown Close button.
  void drawCloseIcon(int x, int y, bool black = false) {
    for (int i = 2; i <= 13; ++i) {
      fillRect(x + i - 1, y + i - 1, 3, 3, black);
      fillRect(x + (15 - i) - 1, y + i - 1, 3, 3, black);
    }
  }

  // CrossPoint-style horizontal slider track with proportional fill & thumb knob.
  void drawSlider(int x, int y, int w, int h, int pct, bool enabled = true) {
    pct = std::max(0, std::min(100, pct));
    const int trackH = 16;
    const int trackY = y + (h - trackH) / 2;
    fillRect(x, trackY, w, trackH, /*black=*/false);
    drawRect(x, trackY, w, trackH, 2, /*black=*/true);

    const int innerW = std::max(0, w - 6);
    const int fillW = (innerW * pct + 50) / 100;
    if (fillW > 0) {
      if (enabled) {
        fillRect(x + 3, trackY + 3, fillW, trackH - 6, /*black=*/true);
      } else {
        fillDitherRect(x + 3, trackY + 3, fillW, trackH - 6, 2);
      }
    }

    // Crisp thumb knob centered on current value
    const int knobW = 14;
    const int knobH = std::min(h - 4, 28);
    const int knobY = y + (h - knobH) / 2;
    const int knobX = x + ((w - knobW) * pct + 50) / 100;
    fillRect(knobX, knobY, knobW, knobH, /*black=*/false);
    drawRect(knobX, knobY, knobW, knobH, 2, /*black=*/true);
    if (enabled) {
      fillRect(knobX + 4, knobY + 4, knobW - 8, knobH - 8, /*black=*/true);
    }
  }

  // Decodes one glyph from `p` (advancing `p`), mapping both UTF-8 `"°"` (`0xC2 0xB0`)
  // and Latin-1 `0xB0` to `kDegreeGlyphIdx` (single 1-glyph raised hollow ring).
  static uint8_t decodeNextGlyph(const char*& p) {
    const uint8_t b0 = static_cast<uint8_t>(*p);
    if (b0 == 0xC2 && static_cast<uint8_t>(p[1]) == 0xB0) {
      p += 2;
      return kDegreeGlyphIdx;
    }
    if (b0 == 0xB0) {
      ++p;
      return kDegreeGlyphIdx;
    }
    if ((b0 & 0xE0U) == 0xC0U && (static_cast<uint8_t>(p[1]) & 0xC0U) == 0x80U) {
      p += 2;
      return static_cast<uint8_t>('?' - 0x20);
    }
    if ((b0 & 0xF0U) == 0xE0U && (static_cast<uint8_t>(p[1]) & 0xC0U) == 0x80U &&
        (static_cast<uint8_t>(p[2]) & 0xC0U) == 0x80U) {
      p += 3;
      return static_cast<uint8_t>('?' - 0x20);
    }
    if ((b0 & 0xF8U) == 0xF0U && (static_cast<uint8_t>(p[1]) & 0xC0U) == 0x80U &&
        (static_cast<uint8_t>(p[2]) & 0xC0U) == 0x80U &&
        (static_cast<uint8_t>(p[3]) & 0xC0U) == 0x80U) {
      p += 4;
      return static_cast<uint8_t>('?' - 0x20);
    }
    ++p;
    return (b0 >= 0x20 && b0 <= 0x7E) ? static_cast<uint8_t>(b0 - 0x20)
                                      : static_cast<uint8_t>('?' - 0x20);
  }

  static int glyphCount(const char* s) {
    if (!s || !*s) return 0;
    int count = 0;
    const char* p = s;
    while (*p) {
      decodeNextGlyph(p);
      ++count;
    }
    return count;
  }

  static int textWidth(const char* s, int scale = 1) {
    if (!s || !*s || scale <= 0) return 0;
    const int len = glyphCount(s);
    return (len > 0) ? (len * 6 * scale - scale) : 0;
  }

  void drawGlyphIndex(int x, int y, uint8_t idx, int scale = 1, bool black = true,
                      bool grey = false) {
    if (scale <= 0) return;
    if (idx >= 96) idx = static_cast<uint8_t>('?' - 0x20);
    for (int col = 0; col < 5; ++col) {
      const uint8_t bits = pgm_read_byte(&kFont5x7[idx][col]);
      for (int row = 0; row < 7; ++row) {
        if ((bits >> row) & 0x01) {
          const int bx = x + col * scale;
          const int by = y + row * scale;
          if (!grey) {
            fillRect(bx, by, scale, scale, black);
          } else {
            for (int py = by; py < by + scale; ++py) {
              for (int px = bx; px < bx + scale; ++px) {
                if (((px + py) & 1) == 0) {
                  setPixel(px, py, black);
                }
              }
            }
          }
        }
      }
    }
  }

  void drawChar(int x, int y, char c, int scale = 1, bool black = true, bool grey = false) {
    const uint8_t b = static_cast<uint8_t>(c);
    uint8_t idx = (b == 0xB0)                ? kDegreeGlyphIdx
                  : (b >= 0x20 && b <= 0x7E) ? static_cast<uint8_t>(b - 0x20)
                                             : static_cast<uint8_t>('?' - 0x20);
    drawGlyphIndex(x, y, idx, scale, black, grey);
  }

  void drawText(int x, int y, const char* s, int scale = 1, bool black = true,
                int maxWidthPx = 0, bool grey = false) {
    if (!s || scale <= 0) return;
    const int step = 6 * scale;
    int curX = x;
    const char* p = s;
    while (*p) {
      if (maxWidthPx > 0 && (curX + 5 * scale - x) > maxWidthPx) break;
      const uint8_t idx = decodeNextGlyph(p);
      drawGlyphIndex(curX, y, idx, scale, black, grey);
      curX += step;
    }
  }

  void drawTextCentered(int cx, int y, const char* s, int scale = 1, bool black = true,
                        bool grey = false) {
    drawText(cx - textWidth(s, scale) / 2, y, s, scale, black, 0, grey);
  }

  void drawTextCenteredClipped(int cx, int y, int maxWidthPx, const char* s, int scale = 1,
                               bool black = true, bool grey = false) {
    if (!s || !*s || scale <= 0 || maxWidthPx <= 0) return;
    const int w = textWidth(s, scale);
    if (w <= maxWidthPx) {
      drawText(cx - w / 2, y, s, scale, black, maxWidthPx, grey);
      return;
    }
    drawText(cx - maxWidthPx / 2, y, s, scale, black, maxWidthPx, grey);
  }

  void drawTextRight(int rightX, int y, const char* s, int scale = 1, bool black = true,
                     bool grey = false) {
    drawText(rightX - textWidth(s, scale), y, s, scale, black, 0, grey);
  }

  // Word-wraps `s` into up to `maxLines` lines fitting `maxWidthPx` (zero heap, UTF-8 safe).
  int drawTextWrapped(int x, int y, int maxWidthPx, const char* s, int scale = 2,
                      int maxLines = 2, int lineStepPx = 0, bool black = true,
                      bool grey = false) {
    if (!s || !*s || scale <= 0 || maxWidthPx <= 0 || maxLines <= 0) return 0;
    const int maxChars = std::max(1, (maxWidthPx + scale) / (6 * scale));
    if (lineStepPx <= 0) lineStepPx = 9 * scale;

    const char* p = s;
    int linesDrawn = 0;
    while (*p && linesDrawn < maxLines) {
      while (*p == ' ') ++p;
      if (!*p) break;

      char lineBuf[96];
      const char* scan = p;
      int glyphs = 0;
      size_t breakByteOff = 0;
      while (*scan && glyphs < maxChars) {
        const char* before = scan;
        const char ch0 = *before;
        decodeNextGlyph(scan);
        const size_t afterOff = static_cast<size_t>(scan - p);
        if (afterOff >= sizeof(lineBuf)) {
          scan = before;
          break;
        }
        ++glyphs;
        if (ch0 == ' ') {
          breakByteOff = static_cast<size_t>(before - p);
        } else if (ch0 == '/' || ch0 == '-') {
          breakByteOff = afterOff;
        }
      }

      size_t consumedBytes = static_cast<size_t>(scan - p);
      if (*scan != '\0' && (linesDrawn + 1) < maxLines && *scan != ' ' && breakByteOff > 0) {
        consumedBytes = breakByteOff;
      }

      size_t takeBytes = std::min(consumedBytes, sizeof(lineBuf) - 1);
      std::memcpy(lineBuf, p, takeBytes);
      while (takeBytes > 0 && lineBuf[takeBytes - 1] == ' ') --takeBytes;
      lineBuf[takeBytes] = '\0';

      drawText(x, y + linesDrawn * lineStepPx, lineBuf, scale, black, maxWidthPx, grey);
      p += consumedBytes;
      while (*p == ' ') ++p;
      ++linesDrawn;
    }
    return linesDrawn;
  }

  void drawProgressBar(int x, int y, int w, int h, int pct) {
    pct = std::max(0, std::min(100, pct));
    fillRect(x, y, w, h, /*black=*/false);
    drawRect(x, y, w, h, 2, /*black=*/true);
    const int innerW = std::max(0, w - 8);
    const int fillW = (innerW * pct) / 100;
    if (fillW > 0) {
      fillRect(x + 4, y + 4, fillW, std::max(1, h - 8), /*black=*/true);
    }
  }

  void drawButton(int x, int y, int w, int h, const char* label, int scale = 2,
                  bool active = false) {
    fillRect(x, y, w, h, active);
    drawRect(x, y, w, h, 2, true);
    const int textH = 7 * scale;
    drawTextCentered(x + w / 2, y + (h - textH) / 2, label, scale, !active);
  }

  void drawButton2Line(int x, int y, int w, int h, const char* title, const char* sub,
                       bool active = false) {
    fillRect(x, y, w, h, active);
    drawRect(x, y, w, h, 2, true);
    if (sub && sub[0]) {
      drawTextCentered(x + w / 2, y + h / 2 - 16, title, 2, !active);
      drawTextCentered(x + w / 2, y + h / 2 + 8, sub, 2, !active);
    } else {
      drawTextCentered(x + w / 2, y + (h - 14) / 2, title, 2, !active);
    }
  }

  void drawRectGrey(int x, int y, int w, int h, int thickness = 2) {
    if (!fb_ || w <= 0 || h <= 0) return;
    for (int t = 0; t < thickness; ++t) {
      for (int px = x + t; px < x + w - t; ++px) {
        if (((px + y + t) & 1) == 0) setPixel(px, y + t, true);
        if (((px + y + h - 1 - t) & 1) == 0) setPixel(px, y + h - 1 - t, true);
      }
      for (int py = y + t; py < y + h - t; ++py) {
        if (((x + t + py) & 1) == 0) setPixel(x + t, py, true);
        if (((x + w - 1 - t + py) & 1) == 0) setPixel(x + w - 1 - t, py, true);
      }
    }
  }

  void drawButtonDisabled(int x, int y, int w, int h, const char* title, const char* sub) {
    fillRect(x, y, w, h, /*black=*/false);
    drawRectGrey(x, y, w, h, 2);
    const int innerW = std::max(8, w - 12);
    if (sub && sub[0]) {
      drawTextCenteredClipped(x + w / 2, y + 14, innerW, title, 2, /*black=*/true, /*grey=*/true);
      drawTextCenteredClipped(x + w / 2, y + 40, innerW, sub, 1, /*black=*/true, /*grey=*/true);
    } else {
      drawTextCenteredClipped(x + w / 2, y + (h - 14) / 2, innerW, title, 2, /*black=*/true,
                              /*grey=*/true);
    }
  }

  // Shared 800x480 bottom touch tab bar (`y = [436..480)`, 7 tabs from `z1_layout::kTabs`).
  void drawBottomTabBar(int activeTab) {
    const auto& bar = z1_layout::kTabBarRect;
    fillRect(bar.x0, bar.y0, bar.width(), bar.height(), /*black=*/false);
    drawHLine(bar.x0, bar.y0, bar.width(), /*black=*/true);
    drawHLine(bar.x0, bar.y0 + 1, bar.width(), /*black=*/true);
    for (size_t i = 0; i < z1_layout::kTabCount; ++i) {
      const int x0 = z1_layout::kTabs[i].x0;
      const int x1 = z1_layout::kTabs[i].x1;
      const bool sel = (static_cast<int>(i) == activeTab);
      if (sel) {
        fillRect(x0 + 2, bar.y0 + 3, (x1 - x0) - 4, bar.height() - 5, /*black=*/true);
      } else if (i > 0) {
        drawVLine(x0, bar.y0 + 2, bar.height() - 2, /*black=*/true);
      }
      drawTextCenteredClipped((x0 + x1) / 2, bar.y0 + 16, (x1 - x0) - 6, z1_layout::kTabs[i].label,
                              2, !sel);
    }
  }

 private:
  uint8_t* fb_ = nullptr;
};

}  // namespace epd
