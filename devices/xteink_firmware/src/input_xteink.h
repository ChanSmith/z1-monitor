#pragma once
// ============================================================================
// input_xteink.h — Verified Xteink Hardware HAL (Touch, Buttons, Light, Power)
//
// Verified directly against FreeInk SDK / CrossPoint Reader upstream sources:
//   - BoardConfig.h & PowerManager.cpp (GPIO1 S3 peripheral latch, GPIO2
//     active-LOW GT911 rail, GPIO5/GPIO6 active-LOW SDMMC rail, GPIO13 C3 latch)
//   - InputManager.cpp (GT911 @ 0x5D/0x14 on SDA=39/SCL=38, coords at 0x8150
//     offset 0 with swapXY=true/flipY=true -> 800x480 landscape, capacitive
//     Home key bit 0x10 with motionless hold tracking, X4 Pro side keys 0/7/3,
//     X4C discrete keys 2/16/7/15/5/4/3, X4 C3 resistor ladders on GPIO1/GPIO2)
//   - BatteryMonitor.cpp (CW2017 @ 0x63 with exact 80-byte OEM BATINFO table
//     + GPIO21 STAT on X4 Pro; GPIO0 x2 ADC + GPIO20 USB detect on X4 C3)
// ============================================================================

#include <Arduino.h>
#include <Wire.h>
#include <driver/gpio.h>
#include <esp_sleep.h>

#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
#include <driver/rtc_io.h>
#endif

#include <algorithm>
#include <cstdint>
#include <cstring>

namespace xteink_hal {

struct BatteryStatus {
  int percent = -1;       // 0..100, or -1 if unknown
  uint16_t millivolts = 0;
  bool charging = false;
  bool valid = false;
};

struct InputEvents {
  bool prevView = false;
  bool nextView = false;
  bool confirmTap = false;
  bool confirmDoubleTap = false;
  bool backTap = false;
  bool crossPointHold = false;  // 1.5 s hold on Home / Back (or Left+Right chord)
  bool powerTap = false;
  bool powerHold = false;       // 1.0 s hold on Power button -> manual deep sleep (like CrossPoint)
  bool touchTap = false;
  int16_t tapX = 0;
  int16_t tapY = 0;
  bool touchHold = false;       // 1.5 s stationary touch hold (e.g. Hold-to-Confirm Abort)
  int16_t holdX = 0;
  int16_t holdY = 0;
  int8_t swipeHoriz = 0;        // -1 = swipe left (next view), +1 = swipe right (prev view)
  bool swipeDownFromTop = false;  // Top-edge downward swipe -> opens Header Dropdown
  bool anyActivity = false;
};

namespace detail {

// Exact 80-byte OEM CW2017 battery profile for Xteink X4 Pro / X4C cell
// (matches CrossPoint BatteryMonitor.cpp so dual-booting never resets SoC!).
static constexpr uint8_t kCw2017Addr = 0x63;
static constexpr uint8_t kCw2017BatInfo[80] = {
    0x50, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xaa, 0xbf, 0xb5, 0xb4, 0xa4, 0x9c, 0xeb, 0xe2,
    0xdf, 0xe5, 0xca, 0xa0, 0x8a, 0x62, 0x53, 0x48, 0x40, 0x3a, 0x32, 0xb1, 0xae, 0xda, 0xb5, 0xff,
    0xff, 0xff, 0xe8, 0xdb, 0xd9, 0xd6, 0xd4, 0xd2, 0xd0, 0xcb, 0xc3, 0xbc, 0x9e, 0x87, 0x7b, 0x71,
    0x72, 0x7c, 0x8c, 0xa3, 0xb7, 0xc8, 0xa5, 0x4f, 0x00, 0x00, 0xab, 0x02, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x64, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x23};

inline int adcPercent1SLiPo(uint16_t mv) {
  static constexpr uint16_t kCurve[11] = {3300, 3580, 3680, 3740, 3780, 3820,
                                          3870, 3930, 4000, 4080, 4180};
  if (mv <= kCurve[0]) return 0;
  if (mv >= kCurve[10]) return 100;
  for (int i = 1; i <= 10; ++i) {
    if (mv <= kCurve[i]) {
      const int lo = kCurve[i - 1], hi = kCurve[i];
      return (i - 1) * 10 + ((mv - lo) * 10) / std::max(1, hi - lo);
    }
  }
  return 100;
}

}  // namespace detail

class Hal {
 public:
  // MUST be called as the VERY FIRST statement in setup() so the battery power
  // latch stays engaged when booting untethered from USB!
  void initPowerRailsEarly() {
#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
    gpio_hold_dis(GPIO_NUM_1);
    pinMode(1, OUTPUT);
    digitalWrite(1, HIGH);  // Master S3 peripheral & battery latch
#else
    gpio_hold_dis(GPIO_NUM_13);
    pinMode(13, OUTPUT);
    digitalWrite(13, HIGH);  // X4 (ESP32-C3) battery latch
#endif
  }

  void begin(uint8_t frontlightPct = 0, uint8_t warmthPct = 50) {
    initButtons();
    initFrontlight();
    setFrontlight(frontlightPct, warmthPct);
    initI2cAndTouch();
    initBattery();
  }

  bool hasTouchscreen() const { return touchReady_; }
  bool hasFrontlight() const {
#if defined(BOARD_XTEINK_X4PRO)
    return true;
#else
    return false;
#endif
  }

  uint8_t frontlightPercent() const { return frontlightPct_; }
  uint8_t frontlightWarmth() const { return warmthPct_; }
  bool isFlipped180() const { return flipped180_; }
  void setFlipped180(bool flip) { flipped180_ = flip; }

  void setFrontlight(uint8_t pct, uint8_t warmthPct = 50) {
    frontlightPct_ = std::min<uint8_t>(100, pct);
    warmthPct_ = std::min<uint8_t>(100, warmthPct);
#if defined(BOARD_XTEINK_X4PRO)
    if (!frontlightReady_) return;
    const uint32_t totalDuty = (static_cast<uint32_t>(frontlightPct_) * 1023U) / 100U;
    const uint32_t warmDuty = (totalDuty * warmthPct_) / 100U;
    const uint32_t coolDuty = totalDuty - warmDuty;
    writePwmDuty(kPinLightCool, coolDuty);
    writePwmDuty(kPinLightWarm, warmDuty);
#endif
  }

  uint8_t cycleFrontlightPreset() {
    uint8_t next = 0;
    if (frontlightPct_ == 0)
      next = 25;
    else if (frontlightPct_ <= 30)
      next = 60;
    else if (frontlightPct_ <= 75)
      next = 100;
    else
      next = 0;
    setFrontlight(next, warmthPct_);
    return next;
  }

  BatteryStatus readBattery() {
    const uint32_t now = millis();
    if (batCached_.valid && (now - lastBatReadMs_) < 5000) {
      return batCached_;
    }
    lastBatReadMs_ = now;

    BatteryStatus st{};
#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
    if (i2cUp_) {
      if (!cw2017Ready_) {
        cw2017Ready_ = ensureCw2017Profile();
      }
      if (cw2017Ready_) {
        uint8_t mode = 0, ver = 0, soc = 0, vhi = 0, vlo = 0;
        if (i2cRead8(detail::kCw2017Addr, 0x08, mode) && mode == 0x00 &&
            i2cRead8(detail::kCw2017Addr, 0x00, ver) && ((ver & 0xFD) == 0x0D) &&
            i2cRead8(detail::kCw2017Addr, 0x04, soc) && soc <= 100 &&
            i2cRead8(detail::kCw2017Addr, 0x02, vhi) &&
            i2cRead8(detail::kCw2017Addr, 0x03, vlo)) {
          const uint16_t raw14 = static_cast<uint16_t>((vhi & 0x3F) << 8) | vlo;
          st.millivolts = static_cast<uint16_t>((raw14 * 5U + 8U) >> 4);
          st.percent = static_cast<int>(soc);
          st.valid = true;
        } else {
          cw2017Ready_ = false;
        }
      }
    }
#if defined(BOARD_XTEINK_X4PRO)
    st.charging = (digitalRead(21) == HIGH);  // X4 Pro charger STAT (active-HIGH)
#endif
#else
    // X4 (ESP32-C3): GPIO0 ADC through 1:2 divider + GPIO20 USB VBUS sense
    const uint32_t mvHalf = analogReadMilliVolts(0);
    if (mvHalf > 1000) {
      st.millivolts = static_cast<uint16_t>(mvHalf * 2U);
      st.percent = detail::adcPercent1SLiPo(st.millivolts);
      st.valid = true;
    }
    st.charging = (digitalRead(20) == HIGH);
#endif
    if (st.valid) batCached_ = st;
    return st;
  }

  InputEvents poll() {
    InputEvents ev{};
    const uint32_t now = millis();

    // 1. Poll physical buttons (debounced)
    const uint8_t rawMask = samplePhysicalButtonMask();
    if (rawMask != rawBtnMask_) {
      rawBtnMask_ = rawMask;
      btnDebounceAt_ = now;
    }
    if ((now - btnDebounceAt_) >= 12 && rawMask != stableBtnMask_) {
      const uint8_t prev = stableBtnMask_;
      stableBtnMask_ = rawMask;
      const uint8_t pressed = static_cast<uint8_t>(stableBtnMask_ & ~prev);
      const uint8_t released = static_cast<uint8_t>(prev & ~stableBtnMask_);
      if (pressed || released) ev.anyActivity = true;

      if (pressed & (kMaskLeft | kMaskUp)) {
        // Defer immediate prev/next slightly only if chord isn't held; for snappy UX,
        // emit view step on release if no Left+Right chord fired!
        chordSuppressed_ = false;
      }
      if ((stableBtnMask_ & (kMaskLeft | kMaskRight)) == (kMaskLeft | kMaskRight)) {
        if (chordDownAt_ == 0) {
          chordDownAt_ = now;
          chordFired_ = false;
        }
      } else {
        chordDownAt_ = 0;
      }

      if (pressed & kMaskBack) {
        backDownAt_ = now;
        backHoldFired_ = false;
      }
      if ((released & kMaskBack) && !backHoldFired_) {
        ev.backTap = true;
      }

      if ((released & (kMaskLeft | kMaskUp)) && !chordSuppressed_) {
        if (flipped180_)
          ev.nextView = true;
        else
          ev.prevView = true;
      }
      if ((released & (kMaskRight | kMaskDown)) && !chordSuppressed_) {
        if (flipped180_)
          ev.prevView = true;
        else
          ev.nextView = true;
      }

      if (pressed & kMaskConfirm) {
        registerConfirmTap(now, ev);
      }

      if (pressed & kMaskPower) {
        powerDownAt_ = now;
        powerHoldFired_ = false;
      }
      if (released & kMaskPower) {
        if (!powerHoldFired_ && powerDownAt_ != 0 && (now - powerDownAt_) < kPowerSleepHoldMs) {
          ev.powerTap = true;
        }
        powerDownAt_ = 0;
      }
    }

    // Check 1.0 s hold on Power button -> manual deep sleep (matching CrossPoint Reader)
    if ((stableBtnMask_ & kMaskPower) && !powerHoldFired_ && powerDownAt_ != 0 &&
        (now - powerDownAt_) >= kPowerSleepHoldMs) {
      powerHoldFired_ = true;
      ev.powerHold = true;
      ev.anyActivity = true;
    }

    // Check 1.5 s holds on Back button or Left+Right side-button chord
    if ((stableBtnMask_ & kMaskBack) && !backHoldFired_ && backDownAt_ != 0 &&
        (now - backDownAt_) >= kCrossPointHoldMs) {
      backHoldFired_ = true;
      ev.crossPointHold = true;
      ev.anyActivity = true;
    }
    if (chordDownAt_ != 0 && !chordFired_ && (now - chordDownAt_) >= kCrossPointHoldMs) {
      chordFired_ = true;
      chordSuppressed_ = true;
      ev.crossPointHold = true;
      ev.anyActivity = true;
    }

    // Emit pending single confirm tap once the double-tap window expires
    if (pendingConfirmSingle_ && (now - lastConfirmTapMs_) > 380) {
      pendingConfirmSingle_ = false;
      ev.confirmTap = true;
    }

#if defined(BOARD_XTEINK_X4PRO)
    // 2. Poll GT911 capacitive touchscreen & capacitive Home bezel button
    pollGt911(now, ev);
#endif

    return ev;
  }

  // Lightweight non-blocking Power-button hold check safe to call INSIDE
  // blocking Wi-Fi / HTTP loops so holding Power 1.0s ALWAYS triggers sleep
  // even when the Z1 server is completely offline.
  bool pollPowerHoldNow() {
    const uint32_t now = millis();
    const bool down = (digitalRead(3) == LOW);
    if (down) {
      if (powerDownAt_ == 0) {
        powerDownAt_ = now;
        powerHoldFired_ = false;
      } else if (!powerHoldFired_ && (now - powerDownAt_) >= kPowerSleepHoldMs) {
        powerHoldFired_ = true;
        return true;
      }
    } else {
      powerDownAt_ = 0;
      powerHoldFired_ = false;
    }
    return false;
  }

  // Tier-2 CPU Light Sleep (~2-4 mA with Wi-Fi OFF & frontlight OFF).
  // Wakes immediately on any physical button or touch interrupt edge, or after
  // `sliceMs` (capped to 500 ms so touch/timer state remains responsive).
  // Returns true if woken early by GPIO/touch, false if timer expired.
  bool enterLightSleepSlice(uint32_t sliceMs) {
    if (sliceMs < 20) {
      delay(sliceMs);
      return false;
    }
    // Keep LEDC PWM frontlight flicker-free whenever frontlight is active
    if (frontlightPct_ > 0) {
      delay(std::min<uint32_t>(sliceMs, 20));
      return false;
    }
    const uint32_t clampedMs = std::min<uint32_t>(sliceMs, 500UL);
    bool armedGpio = false;
#if defined(BOARD_XTEINK_X4PRO)
    for (int pin : {3, 0, 7}) {
      if (digitalRead(pin) == HIGH) {
        gpio_wakeup_enable(static_cast<gpio_num_t>(pin), GPIO_INTR_LOW_LEVEL);
        armedGpio = true;
      } else {
        return true;  // Button already pressed!
      }
    }
    if (touchReady_) {
      const int intLvl = digitalRead(kPinTouchInt);
      gpio_wakeup_enable(static_cast<gpio_num_t>(kPinTouchInt),
                         (intLvl == LOW) ? GPIO_INTR_HIGH_LEVEL : GPIO_INTR_LOW_LEVEL);
      armedGpio = true;
    }
#elif defined(BOARD_XTEINK_X4C)
    for (int pin : {2, 16, 7, 15, 5, 4, 3}) {
      if (digitalRead(pin) == HIGH) {
        gpio_wakeup_enable(static_cast<gpio_num_t>(pin), GPIO_INTR_LOW_LEVEL);
        armedGpio = true;
      } else {
        return true;
      }
    }
#else
    if (digitalRead(3) == HIGH) {
      gpio_wakeup_enable(GPIO_NUM_3, GPIO_INTR_LOW_LEVEL);
      armedGpio = true;
    } else {
      return true;
    }
#endif
    if (armedGpio) {
      esp_sleep_enable_gpio_wakeup();
    }
    esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(clampedMs) * 1000ULL);
    esp_light_sleep_start();
    const esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
    esp_sleep_disable_wakeup_source(ESP_SLEEP_WAKEUP_ALL);
    return (cause == ESP_SLEEP_WAKEUP_GPIO);
  }

  // Enters low-power deep sleep (manual Power hold, idle timeout, or Tier-3
  // timed deep sleep when `wakeTimerSec > 0`), waking on Power button press
  // (`GPIO3` active-LOW) and optionally an RTC timer while keeping Xteink
  // power latches safe.
  [[noreturn]] void enterDeepSleep(int8_t epdRstPin, int8_t sdEnablePin,
                                   uint32_t wakeTimerSec = 0) {
    // Wait until Power button (GPIO3, active-LOW) is cleanly released before arming
    // low-level wakeup so holding Power to enter sleep never triggers an instant wake!
    pinMode(3, INPUT_PULLUP);
    if (digitalRead(3) == LOW) {
      const uint32_t waitStart = millis();
      uint32_t highSince = 0;
      while ((millis() - waitStart) < 10000UL) {
        if (digitalRead(3) == HIGH) {
          if (highSince == 0) highSince = millis();
          if ((millis() - highSince) >= 120UL) break;
        } else {
          highSince = 0;
        }
        delay(10);
      }
    }

#if defined(BOARD_XTEINK_X4PRO)
    setFrontlight(0, warmthPct_);
    pinMode(kPinLightCool, OUTPUT);
    digitalWrite(kPinLightCool, LOW);
    gpio_hold_en(static_cast<gpio_num_t>(kPinLightCool));
    pinMode(kPinLightWarm, OUTPUT);
    digitalWrite(kPinLightWarm, LOW);
    gpio_hold_en(static_cast<gpio_num_t>(kPinLightWarm));

    // Power off GT911 rail (active-LOW -> drive HIGH)
    pinMode(2, OUTPUT);
    digitalWrite(2, HIGH);
    gpio_hold_en(GPIO_NUM_2);
#endif

#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
    if (sdEnablePin >= 0) {
      pinMode(sdEnablePin, OUTPUT);
      digitalWrite(sdEnablePin, HIGH);  // Gate off SDMMC rail (active-LOW)
      gpio_hold_en(static_cast<gpio_num_t>(sdEnablePin));
    }
    // Float SDMMC lines so card cannot back-power through pull-ups
    for (int pin : {40, 41, 42}) {
      gpio_reset_pin(static_cast<gpio_num_t>(pin));
      gpio_set_direction(static_cast<gpio_num_t>(pin), GPIO_MODE_INPUT);
      gpio_pullup_dis(static_cast<gpio_num_t>(pin));
      gpio_pulldown_dis(static_cast<gpio_num_t>(pin));
    }
    if (epdRstPin >= 0) {
      digitalWrite(epdRstPin, HIGH);
      gpio_hold_en(static_cast<gpio_num_t>(epdRstPin));
    }
    // Keep master S3 battery latch HIGH during sleep so wake-on-GPIO3 works on battery
    digitalWrite(1, HIGH);
    gpio_hold_en(GPIO_NUM_1);

    esp_sleep_pd_config(ESP_PD_DOMAIN_RTC_PERIPH, ESP_PD_OPTION_ON);
    rtc_gpio_pullup_en(GPIO_NUM_3);
    rtc_gpio_pulldown_dis(GPIO_NUM_3);
    esp_sleep_enable_ext1_wakeup(1ULL << 3, ESP_EXT1_WAKEUP_ANY_LOW);
    if (wakeTimerSec > 0) {
      esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(wakeTimerSec) * 1000000ULL);
    }
    gpio_deep_sleep_hold_en();
    esp_deep_sleep_start();
#else
    (void)epdRstPin;
    (void)sdEnablePin;
    esp_deep_sleep_enable_gpio_wakeup(1ULL << 3, ESP_GPIO_WAKEUP_GPIO_LOW);
    if (wakeTimerSec > 0) {
      esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(wakeTimerSec) * 1000000ULL);
      digitalWrite(13, HIGH);
      gpio_hold_en(GPIO_NUM_13);
      gpio_deep_sleep_hold_en();
    } else {
      digitalWrite(13, LOW);
    }
    esp_deep_sleep_start();
#endif
    while (true) {
      delay(1000);
    }
  }

 private:
  static constexpr uint32_t kCrossPointHoldMs = 1500;
  static constexpr uint32_t kPowerSleepHoldMs = 1000;

  static constexpr uint8_t kMaskBack = 1U << 0;
  static constexpr uint8_t kMaskConfirm = 1U << 1;
  static constexpr uint8_t kMaskLeft = 1U << 2;
  static constexpr uint8_t kMaskRight = 1U << 3;
  static constexpr uint8_t kMaskUp = 1U << 4;
  static constexpr uint8_t kMaskDown = 1U << 5;
  static constexpr uint8_t kMaskPower = 1U << 6;

#if defined(BOARD_XTEINK_X4PRO)
  static constexpr int8_t kPinLightCool = 8;
  static constexpr int8_t kPinLightWarm = 9;
  static constexpr int8_t kPinTouchPwr = 2;  // Active-LOW
  static constexpr int8_t kPinTouchRst = 4;
  static constexpr int8_t kPinTouchInt = 10;
  static constexpr int8_t kPinI2cSda = 39;
  static constexpr int8_t kPinI2cScl = 38;
#elif defined(BOARD_XTEINK_X4C)
  static constexpr int8_t kPinI2cSda = 39;
  static constexpr int8_t kPinI2cScl = 38;
#endif

  bool i2cUp_ = false;
  bool touchReady_ = false;
  bool frontlightReady_ = false;
  bool cw2017Ready_ = false;
  bool flipped180_ = false;
  uint8_t frontlightPct_ = 0;
  uint8_t warmthPct_ = 50;

  uint8_t rawBtnMask_ = 0;
  uint8_t stableBtnMask_ = 0;
  uint32_t btnDebounceAt_ = 0;
  uint32_t backDownAt_ = 0;
  bool backHoldFired_ = false;
  uint32_t chordDownAt_ = 0;
  bool chordFired_ = false;
  bool chordSuppressed_ = false;
  uint32_t powerDownAt_ = 0;
  bool powerHoldFired_ = false;
  uint32_t lastConfirmTapMs_ = 0;
  bool pendingConfirmSingle_ = false;

  BatteryStatus batCached_{};
  uint32_t lastBatReadMs_ = 0;

#if defined(BOARD_XTEINK_X4PRO)
  uint8_t gt911Addr_ = 0;
  uint32_t nextTouchPollMs_ = 0;
  bool touchDown_ = false;
  bool touchMovedSlop_ = false;
  bool touchHoldFired_ = false;
  int16_t touchStartX_ = 0;
  int16_t touchStartY_ = 0;
  int16_t touchLastX_ = 0;
  int16_t touchLastY_ = 0;
  uint32_t touchDownMs_ = 0;
  bool homeKeyDown_ = false;
  bool homeKeyHoldFired_ = false;
  uint32_t homeKeyDownMs_ = 0;
#endif

  void registerConfirmTap(uint32_t now, InputEvents& ev) {
    if (pendingConfirmSingle_ && (now - lastConfirmTapMs_) <= 380) {
      pendingConfirmSingle_ = false;
      ev.confirmDoubleTap = true;
    } else {
      pendingConfirmSingle_ = true;
      lastConfirmTapMs_ = now;
    }
  }

  void initButtons() {
#if defined(BOARD_XTEINK_X4PRO)
    pinMode(0, INPUT_PULLUP);  // Left
    pinMode(7, INPUT_PULLUP);  // Right
    pinMode(3, INPUT_PULLUP);  // Power
#elif defined(BOARD_XTEINK_X4C)
    for (int pin : {2, 16, 7, 15, 5, 4, 3}) {
      pinMode(pin, INPUT_PULLUP);
    }
#else
    pinMode(1, INPUT);
    pinMode(2, INPUT);
    pinMode(3, INPUT_PULLUP);
#endif
  }

  uint8_t samplePhysicalButtonMask() const {
    uint8_t m = 0;
#if defined(BOARD_XTEINK_X4PRO)
    if (digitalRead(0) == LOW) m |= kMaskLeft;
    if (digitalRead(7) == LOW) m |= kMaskRight;
    if (digitalRead(3) == LOW) m |= kMaskPower;
#elif defined(BOARD_XTEINK_X4C)
    if (digitalRead(2) == LOW) m |= kMaskBack;
    if (digitalRead(16) == LOW) m |= kMaskConfirm;
    if (digitalRead(7) == LOW) m |= kMaskLeft;
    if (digitalRead(15) == LOW) m |= kMaskRight;
    if (digitalRead(5) == LOW) m |= kMaskUp;
    if (digitalRead(4) == LOW) m |= kMaskDown;
    if (digitalRead(3) == LOW) m |= kMaskPower;
#else
    // Verified ADC midpoint thresholds from FreeInk InputManager.cpp
    const int v1 = analogRead(1);
    if (v1 < 3900) {
      if (v1 >= 3100)
        m |= kMaskBack;
      else if (v1 >= 2090)
        m |= kMaskConfirm;
      else if (v1 >= 750)
        m |= kMaskLeft;
      else
        m |= kMaskRight;
    }
    const int v2 = analogRead(2);
    if (v2 < 3900) {
      if (v2 >= 1120)
        m |= kMaskUp;
      else
        m |= kMaskDown;
    }
    if (digitalRead(3) == LOW) m |= kMaskPower;
#endif
    return m;
  }

  void initFrontlight() {
#if defined(BOARD_XTEINK_X4PRO)
    gpio_hold_dis(static_cast<gpio_num_t>(kPinLightCool));
    gpio_hold_dis(static_cast<gpio_num_t>(kPinLightWarm));
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcAttach(kPinLightCool, 25000, 10);
    ledcAttach(kPinLightWarm, 25000, 10);
#else
    ledcSetup(0, 25000, 10);
    ledcAttachPin(kPinLightCool, 0);
    ledcSetup(1, 25000, 10);
    ledcAttachPin(kPinLightWarm, 1);
#endif
    frontlightReady_ = true;
#endif
  }

#if defined(BOARD_XTEINK_X4PRO)
  static void writePwmDuty(int8_t pin, uint32_t duty) {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcWrite(pin, duty);
#else
    ledcWrite(pin == kPinLightCool ? 0 : 1, duty);
#endif
  }
#endif

  void initI2cAndTouch() {
#if defined(BOARD_XTEINK_X4PRO)
    // Power ON GT911 rail (GPIO2 active-LOW) BEFORE Wire.begin so GT911 cannot
    // clamp SDA/SCL low via ESD diodes.
    gpio_hold_dis(static_cast<gpio_num_t>(kPinTouchPwr));
    pinMode(kPinTouchPwr, OUTPUT);
    digitalWrite(kPinTouchPwr, LOW);
    delay(50);

    // Hardware address-select strap reset sequence for GT911 (0x5D primary, 0x14 fallback)
    i2cUp_ = Wire.begin(kPinI2cSda, kPinI2cScl, 400000);
    Wire.setTimeOut(12);

    const uint8_t candidates[2] = {0x5D, 0x14};
    for (uint8_t cand : candidates) {
      pinMode(kPinTouchRst, OUTPUT);
      pinMode(kPinTouchInt, OUTPUT);
      digitalWrite(kPinTouchRst, LOW);
      digitalWrite(kPinTouchInt, LOW);
      delay(10);
      // INT LOW while RST rises -> 0x5D; INT HIGH while RST rises -> 0x14
      digitalWrite(kPinTouchInt, (cand == 0x14) ? HIGH : LOW);
      delay(1);
      digitalWrite(kPinTouchRst, HIGH);
      delay(6);
      digitalWrite(kPinTouchInt, LOW);
      pinMode(kPinTouchInt, INPUT);
      delay(55);

      uint8_t pid[4] = {};
      if (gt911Read(cand, 0x8140, pid, 4)) {
        gt911Addr_ = cand;
        gt911Write8(gt911Addr_, 0x814E, 0x00);
        touchReady_ = true;
        break;
      }
    }
#elif defined(BOARD_XTEINK_X4C)
    i2cUp_ = Wire.begin(kPinI2cSda, kPinI2cScl, 400000);
    Wire.setTimeOut(12);
#endif
  }

  void initBattery() {
#if defined(BOARD_XTEINK_X4PRO)
    pinMode(21, INPUT);  // Charger STAT (active-HIGH)
    if (i2cUp_) cw2017Ready_ = ensureCw2017Profile();
#elif defined(BOARD_XTEINK_X4C)
    if (i2cUp_) cw2017Ready_ = ensureCw2017Profile();
#else
    pinMode(0, INPUT);
    pinMode(20, INPUT_PULLDOWN);
#endif
  }

#if defined(BOARD_XTEINK_X4PRO)
  bool gt911Read(uint8_t addr, uint16_t reg, uint8_t* out, size_t len) {
    Wire.beginTransmission(addr);
    Wire.write(static_cast<uint8_t>(reg >> 8));
    Wire.write(static_cast<uint8_t>(reg & 0xFF));
    if (Wire.endTransmission(false) != 0) return false;
    const size_t got = Wire.requestFrom(addr, static_cast<uint8_t>(len), static_cast<uint8_t>(true));
    if (got != len) {
      while (Wire.available()) Wire.read();
      return false;
    }
    for (size_t i = 0; i < len; ++i) out[i] = static_cast<uint8_t>(Wire.read());
    return true;
  }

  bool gt911Write8(uint8_t addr, uint16_t reg, uint8_t val) {
    Wire.beginTransmission(addr);
    Wire.write(static_cast<uint8_t>(reg >> 8));
    Wire.write(static_cast<uint8_t>(reg & 0xFF));
    Wire.write(val);
    return Wire.endTransmission() == 0;
  }

  void pollGt911(uint32_t now, InputEvents& ev) {
    if (!touchReady_) return;

    // Check motionless capacitive Home key hold BEFORE the 0x80 fresh-frame gate
    // (GT911 stops asserting 0x80 while a capacitive key is held stationary!).
    if (homeKeyDown_ && !homeKeyHoldFired_ && (now - homeKeyDownMs_) >= kCrossPointHoldMs) {
      homeKeyHoldFired_ = true;
      ev.crossPointHold = true;
      ev.anyActivity = true;
    }

    // Check motionless touch hold (1.5 s) BEFORE the 0x80 fresh-frame gate as well
    if (touchDown_ && !touchMovedSlop_ && !touchHoldFired_ && (now - touchDownMs_) >= 1500UL) {
      touchHoldFired_ = true;
      ev.touchHold = true;
      ev.holdX = touchStartX_;
      ev.holdY = touchStartY_;
      ev.anyActivity = true;
    }

    if (now < nextTouchPollMs_) return;
    nextTouchPollMs_ = now + 10;

    uint8_t status = 0;
    if (!gt911Read(gt911Addr_, 0x814E, &status, 1)) return;
    if ((status & 0x80) == 0) return;  // No fresh frame

    const bool haveKey = (status & 0x10) != 0;
    const uint8_t count = status & 0x0F;

    uint8_t pt[8] = {};
    bool gotPt = false;
    if (count > 0) {
      gotPt = gt911Read(gt911Addr_, 0x8150, pt, 8);
    }
    // Always clear buffer-ready bit immediately so GT911 keeps sampling
    gt911Write8(gt911Addr_, 0x814E, 0x00);

    // Capacitive Home bezel key state transitions
    if (haveKey && !homeKeyDown_) {
      homeKeyDown_ = true;
      homeKeyHoldFired_ = false;
      homeKeyDownMs_ = now;
      ev.anyActivity = true;
    } else if (!haveKey && homeKeyDown_) {
      homeKeyDown_ = false;
      if (!homeKeyHoldFired_) {
        registerConfirmTap(now, ev);
        ev.anyActivity = true;
      }
    }

    // Touch panel contact tracking (X4 Pro: coords at byte 0, portrait 480x800 ->
    // landscape 800x480 via lx = clamp(rawY, 0, 799), ly = 479 - clamp(rawX, 0, 479))
    if (count > 0 && gotPt) {
      const uint16_t rawX = static_cast<uint16_t>(pt[0]) | (static_cast<uint16_t>(pt[1]) << 8);
      const uint16_t rawY = static_cast<uint16_t>(pt[2]) | (static_cast<uint16_t>(pt[3]) << 8);
      int16_t lx = static_cast<int16_t>(std::min<uint16_t>(799, rawY));
      int16_t ly = static_cast<int16_t>(479 - std::min<uint16_t>(479, rawX));
      if (flipped180_) {
        lx = static_cast<int16_t>(799 - lx);
        ly = static_cast<int16_t>(479 - ly);
      }

      if (!touchDown_) {
        touchDown_ = true;
        touchMovedSlop_ = false;
        touchHoldFired_ = false;
        touchStartX_ = touchLastX_ = lx;
        touchStartY_ = touchLastY_ = ly;
        touchDownMs_ = now;
        ev.anyActivity = true;
      } else {
        touchLastX_ = lx;
        touchLastY_ = ly;
        if (std::abs(lx - touchStartX_) > 28 || std::abs(ly - touchStartY_) > 28) {
          touchMovedSlop_ = true;
        }
      }
    } else if (touchDown_) {
      touchDown_ = false;
      const bool wasHoldFired = touchHoldFired_;
      touchHoldFired_ = false;
      ev.anyActivity = true;
      if (wasHoldFired) return;
      const int dx = touchLastX_ - touchStartX_;
      const int dy = touchLastY_ - touchStartY_;
      const uint32_t heldMs = now - touchDownMs_;
      if (touchStartY_ < 64 && dy >= 48 && std::abs(dy) > std::abs(dx) && heldMs < 900) {
        ev.swipeDownFromTop = true;
      } else if (std::abs(dx) >= 60 && std::abs(dx) > (std::abs(dy) * 5) / 4 && heldMs < 900) {
        ev.swipeHoriz = (dx < 0) ? -1 : +1;
      } else if (!touchMovedSlop_ && heldMs < 900) {
        ev.touchTap = true;
        ev.tapX = touchStartX_;
        ev.tapY = touchStartY_;
      }
    }
  }
#endif

#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
  bool i2cRead8(uint8_t addr, uint8_t reg, uint8_t& out) {
    Wire.beginTransmission(addr);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0) return false;
    if (Wire.requestFrom(addr, static_cast<uint8_t>(1), static_cast<uint8_t>(true)) != 1) {
      while (Wire.available()) Wire.read();
      return false;
    }
    out = static_cast<uint8_t>(Wire.read());
    return true;
  }

  bool i2cWrite8(uint8_t addr, uint8_t reg, uint8_t val) {
    Wire.beginTransmission(addr);
    Wire.write(reg);
    Wire.write(val);
    return Wire.endTransmission() == 0;
  }

  bool cw2017Reset() {
    if (!i2cWrite8(detail::kCw2017Addr, 0x08, 0xF0)) return false;
    delay(20);
    if (!i2cWrite8(detail::kCw2017Addr, 0x08, 0x30)) return false;
    delay(20);
    if (!i2cWrite8(detail::kCw2017Addr, 0x08, 0x00)) return false;
    delay(20);
    return true;
  }

  bool ensureCw2017Profile() {
    uint8_t mode = 0, ver = 0, alert = 0;
    if (!i2cRead8(detail::kCw2017Addr, 0x08, mode) ||
        !i2cRead8(detail::kCw2017Addr, 0x00, ver) ||
        !i2cRead8(detail::kCw2017Addr, 0x0B, alert)) {
      return false;
    }

    bool matches = (alert & 0x80) != 0;
    if (matches) {
      for (uint8_t i = 0; i < sizeof(detail::kCw2017BatInfo); ++i) {
        uint8_t b = 0;
        if (!i2cRead8(detail::kCw2017Addr, static_cast<uint8_t>(0x10 + i), b)) return false;
        if (b != detail::kCw2017BatInfo[i]) {
          matches = false;
          break;
        }
      }
    }

    bool needRestart = (mode != 0x00) || ((ver & 0xFD) != 0x0D);
    if (!matches) {
      for (uint8_t i = 0; i < sizeof(detail::kCw2017BatInfo); ++i) {
        if (!i2cWrite8(detail::kCw2017Addr, static_cast<uint8_t>(0x10 + i),
                       detail::kCw2017BatInfo[i])) {
          return false;
        }
      }
      if (!i2cWrite8(detail::kCw2017Addr, 0x0B, 0x80)) return false;
      delay(20);
      needRestart = true;
    }

    if (needRestart) {
      if (!cw2017Reset()) return false;
      for (int i = 0; i < 40; ++i) {
        if (i2cRead8(detail::kCw2017Addr, 0x00, ver) && ((ver & 0xFD) == 0x0D)) break;
        delay(20);
      }
    }
    return true;
  }
#endif
};

}  // namespace xteink_hal
