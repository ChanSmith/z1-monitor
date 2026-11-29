#include "display_hw.h"

#include <Arduino.h>
#include <Wire.h>
#include <driver/rtc_io.h>
#include <esp_heap_caps.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_panel_rgb.h>
#include <esp_sleep.h>
#include <cstring>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

namespace display_hw {

namespace {

constexpr uint16_t kGt911RegStatus = 0x814E;
constexpr uint16_t kGt911RegPoint1 = 0x8150;
constexpr uint16_t kGt911RegProductId = 0x8140;

esp_lcd_panel_handle_t g_panel = nullptr;
uint16_t* g_panelFb = nullptr;
// Double-buffered tear-free scan-out: GDMA streams one PSRAM framebuffer straight to the
// panel while we compose into the other, then swap atomically at VSYNC.
uint16_t* g_fbs[2] = {nullptr, nullptr};
uint8_t g_drawIdx = 1;
SemaphoreHandle_t g_vsyncSem = nullptr;

IRAM_ATTR bool onVsyncIsr(esp_lcd_panel_handle_t, const esp_lcd_rgb_panel_event_data_t*, void*) {
  BaseType_t woken = pdFALSE;
  if (g_vsyncSem) {
    xSemaphoreGiveFromISR(g_vsyncSem, &woken);
  }
  return woken == pdTRUE;
}
uint16_t* g_backbuf = nullptr;

uint8_t g_ch422gShadow = 0;
bool g_backlightOn = true;
uint8_t g_brightnessPct = 100;
uint8_t g_lutRB[32] = {};
uint8_t g_lutG[64] = {};
bool g_rotation180 = false;

void rebuildBrightnessLut(uint8_t pct) {
  if (pct < 15) pct = 15;
  if (pct > 100) pct = 100;
  g_brightnessPct = pct;
  for (int i = 0; i < 32; ++i) {
    g_lutRB[i] = static_cast<uint8_t>((i * static_cast<int>(pct) + 50) / 100);
  }
  for (int i = 0; i < 64; ++i) {
    g_lutG[i] = static_cast<uint8_t>((i * static_cast<int>(pct) + 50) / 100);
  }
}

inline uint16_t applyBrightness565(uint16_t px) {
  const uint16_t r = g_lutRB[(px >> 11) & 0x1Fu];
  const uint16_t g = g_lutG[(px >> 5) & 0x3Fu];
  const uint16_t b = g_lutRB[px & 0x1Fu];
  return static_cast<uint16_t>((r << 11) | (g << 5) | b);
}
uint8_t g_gt911Addr = 0;
int g_flashGuardDepth = 0;

// Touch gesture tracker
bool g_touchDown = false;
int16_t g_touchStartX = 0;
int16_t g_touchStartY = 0;
int16_t g_touchLastX = 0;
int16_t g_touchLastY = 0;
uint32_t g_touchDownMs = 0;
uint32_t g_lastTouchPollMs = 0;
uint32_t g_lastTouchReleaseMs = 0;

bool ch422gWrite(uint8_t addr, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

void ch422gFlush() {
  if (!board_profile::kHasCh422g) {
    return;
  }
  // Enforce hardware invariants: SD_CS=HIGH, USB_SEL=LOW, LCD_VDD_EN=HIGH
  g_ch422gShadow |= (1u << board_profile::kCh422gBitSdCs);
  g_ch422gShadow &= static_cast<uint8_t>(~(1u << board_profile::kCh422gBitUsbSel));
  g_ch422gShadow |= (1u << board_profile::kCh422gBitLcdVddEn);
  ch422gWrite(board_profile::kCh422gWrIoAddr, g_ch422gShadow);
}

void ch422gSetBit(uint8_t bit, bool high) {
  if (!board_profile::kHasCh422g) {
    return;
  }
  if (high) {
    g_ch422gShadow |= static_cast<uint8_t>(1u << bit);
  } else {
    g_ch422gShadow &= static_cast<uint8_t>(~(1u << bit));
  }
  ch422gFlush();
}

void initCh422g() {
  if (!board_profile::kHasCh422g) {
    return;
  }
  // Enable IO output mode on CH422G
  ch422gWrite(board_profile::kCh422gWrSetAddr, 0x01);
  g_ch422gShadow = 0;
  g_ch422gShadow |= (1u << board_profile::kCh422gBitTpRst);
  g_ch422gShadow |= (1u << board_profile::kCh422gBitLcdRst);
  g_ch422gShadow |= (1u << board_profile::kCh422gBitSdCs);
  g_ch422gShadow |= (1u << board_profile::kCh422gBitLcdVddEn);
  // Start with backlight OFF until first frame is rendered
  g_ch422gShadow &= static_cast<uint8_t>(~(1u << board_profile::kCh422gBitDisp));
  g_ch422gShadow &= static_cast<uint8_t>(~(1u << board_profile::kCh422gBitUsbSel));
  ch422gFlush();
}

bool gt911ReadReg(uint8_t addr, uint16_t reg, uint8_t* buf, size_t len) {
  Wire.beginTransmission(addr);
  Wire.write(static_cast<uint8_t>(reg >> 8));
  Wire.write(static_cast<uint8_t>(reg & 0xFF));
  if (Wire.endTransmission(false) != 0) {
    return false;
  }
  const size_t got = Wire.requestFrom(addr, static_cast<uint8_t>(len));
  if (got != len) {
    return false;
  }
  for (size_t i = 0; i < len; ++i) {
    buf[i] = static_cast<uint8_t>(Wire.read());
  }
  return true;
}

bool gt911WriteReg8(uint8_t addr, uint16_t reg, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(static_cast<uint8_t>(reg >> 8));
  Wire.write(static_cast<uint8_t>(reg & 0xFF));
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

bool initGt911() {
  // Address-selection reset sequence for 0x5D:
  // Hold INT LOW while releasing TP_RST from LOW to HIGH.
  if (board_profile::kTouchIntPin >= 0) {
    pinMode(board_profile::kTouchIntPin, OUTPUT);
    digitalWrite(board_profile::kTouchIntPin, LOW);
  }
  if (board_profile::kHasCh422g) {
    ch422gSetBit(board_profile::kCh422gBitTpRst, false);
    delay(20);
    ch422gSetBit(board_profile::kCh422gBitTpRst, true);
    delay(60);
  } else if (board_profile::kDirectTouchRstPin >= 0) {
    pinMode(board_profile::kDirectTouchRstPin, OUTPUT);
    digitalWrite(board_profile::kDirectTouchRstPin, LOW);
    delay(20);
    digitalWrite(board_profile::kDirectTouchRstPin, HIGH);
    delay(60);
  }
  if (board_profile::kTouchIntPin >= 0) {
    pinMode(board_profile::kTouchIntPin, INPUT);
  }
  delay(20);

  const uint8_t candidates[2] = {
      board_profile::kTouchAddrPrimary,
      board_profile::kTouchAddrFallback,
  };
  for (uint8_t addr : candidates) {
    uint8_t pid[4] = {0};
    if (gt911ReadReg(addr, kGt911RegProductId, pid, sizeof(pid))) {
      g_gt911Addr = addr;
      gt911WriteReg8(addr, kGt911RegStatus, 0x00);
      Serial.printf("[touch] GT911 ready at 0x%02X (PID=%c%c%c%c)\n",
                    addr, pid[0], pid[1], pid[2], pid[3]);
      return true;
    }
  }
  g_gt911Addr = 0;
  Serial.println("[touch] GT911 not detected on 0x5D or 0x14");
  return false;
}

bool createRgbPanel() {
  if (g_panel != nullptr) {
    return true;
  }

  esp_lcd_rgb_panel_config_t cfg = {};
  cfg.clk_src = LCD_CLK_SRC_DEFAULT;
  cfg.timings.pclk_hz = board_profile::kRgbPclkHz;
  cfg.timings.h_res = board_profile::kDisplayWidth;
  cfg.timings.v_res = board_profile::kDisplayHeight;
  cfg.timings.hsync_pulse_width = board_profile::kRgbHsyncPulseWidth;
  cfg.timings.hsync_back_porch = board_profile::kRgbHsyncBackPorch;
  cfg.timings.hsync_front_porch = board_profile::kRgbHsyncFrontPorch;
  cfg.timings.vsync_pulse_width = board_profile::kRgbVsyncPulseWidth;
  cfg.timings.vsync_back_porch = board_profile::kRgbVsyncBackPorch;
  cfg.timings.vsync_front_porch = board_profile::kRgbVsyncFrontPorch;
  cfg.timings.flags.pclk_active_neg = board_profile::kRgbPclkActiveNeg;

  cfg.data_width = 16;
  cfg.bits_per_pixel = 16;
  // 2 PSRAM framebuffers + NO CPU bounce buffers: GDMA reads PSRAM directly (unaffected by
  // flash-cache disable during Wi-Fi/NVS writes), and frames swap at VSYNC so no tearing.
  cfg.num_fbs = 2;
  cfg.dma_burst_size = 64;
  // Internal-SRAM bounce buffers feed the panel; safe during flash writes because the
  // build enables CONFIG_SPIRAM_XIP_FROM_PSRAM (see platformio.ini custom_sdkconfig).
  cfg.bounce_buffer_size_px = board_profile::kRgbBounceBufferPx;
  cfg.hsync_gpio_num = board_profile::kRgbHsyncPin;
  cfg.vsync_gpio_num = board_profile::kRgbVsyncPin;
  cfg.de_gpio_num = board_profile::kRgbDePin;
  cfg.pclk_gpio_num = board_profile::kRgbPclkPin;
  cfg.disp_gpio_num = -1;
  for (int i = 0; i < 16; ++i) {
    cfg.data_gpio_nums[i] = board_profile::kRgbDataPins[i];
  }
  cfg.flags.fb_in_psram = 1;
  cfg.flags.no_fb = 0;

  if (esp_lcd_new_rgb_panel(&cfg, &g_panel) != ESP_OK) {
    Serial.println("[lcd] esp_lcd_new_rgb_panel failed");
    g_panel = nullptr;
    return false;
  }
  if (esp_lcd_panel_reset(g_panel) != ESP_OK ||
      esp_lcd_panel_init(g_panel) != ESP_OK) {
    Serial.println("[lcd] esp_lcd_panel_init failed");
    esp_lcd_panel_del(g_panel);
    g_panel = nullptr;
    return false;
  }

  if (!g_vsyncSem) {
    g_vsyncSem = xSemaphoreCreateBinary();
  }
  esp_lcd_rgb_panel_event_callbacks_t cbs = {};
  cbs.on_vsync = onVsyncIsr;
  esp_lcd_rgb_panel_register_event_callbacks(g_panel, &cbs, nullptr);

  void* fb0 = nullptr;
  void* fb1 = nullptr;
  if (esp_lcd_rgb_panel_get_frame_buffer(g_panel, 2, &fb0, &fb1) != ESP_OK || !fb0 || !fb1) {
    Serial.println("[lcd] failed to obtain RGB framebuffer");
    esp_lcd_panel_del(g_panel);
    g_panel = nullptr;
    return false;
  }
  g_fbs[0] = static_cast<uint16_t*>(fb0);
  g_fbs[1] = static_cast<uint16_t*>(fb1);
  g_panelFb = g_fbs[0];
  g_drawIdx = 1;
  return true;
}

void destroyRgbPanel() {
  if (g_panel != nullptr) {
    esp_lcd_panel_del(g_panel);
    g_panel = nullptr;
    g_panelFb = nullptr;
    g_fbs[0] = nullptr;
    g_fbs[1] = nullptr;
  }
}

bool readRawTouchPoint(int16_t& xOut, int16_t& yOut) {
  if (g_gt911Addr == 0) {
    return false;
  }
  uint8_t status = 0;
  if (!gt911ReadReg(g_gt911Addr, kGt911RegStatus, &status, 1)) {
    return false;
  }
  if ((status & 0x80u) == 0) {
    return false;
  }
  const uint8_t count = status & 0x0Fu;
  bool valid = false;
  if (count > 0 && count <= 5) {
    uint8_t pt[4] = {0};
    if (gt911ReadReg(g_gt911Addr, kGt911RegPoint1, pt, sizeof(pt))) {
      int16_t rx = static_cast<int16_t>(pt[0] | (static_cast<uint16_t>(pt[1]) << 8));
      int16_t ry = static_cast<int16_t>(pt[2] | (static_cast<uint16_t>(pt[3]) << 8));
      if (rx < 0) rx = 0;
      if (ry < 0) ry = 0;
      if (rx >= board_profile::kDisplayWidth) rx = board_profile::kDisplayWidth - 1;
      if (ry >= board_profile::kDisplayHeight) ry = board_profile::kDisplayHeight - 1;
      if (g_rotation180) {
        rx = static_cast<int16_t>(board_profile::kDisplayWidth - 1 - rx);
        ry = static_cast<int16_t>(board_profile::kDisplayHeight - 1 - ry);
      }
      xOut = rx;
      yOut = ry;
      valid = true;
    }
  }
  gt911WriteReg8(g_gt911Addr, kGt911RegStatus, 0x00);
  return valid;
}

} // namespace

bool init(bool rotation180) {
  g_rotation180 = rotation180;
  rebuildBrightnessLut(g_brightnessPct);

  Wire.begin(board_profile::kI2cSdaPin, board_profile::kI2cSclPin, board_profile::kI2cFreqHz);
  initCh422g();

  if (board_profile::kHasCh422g) {
    ch422gSetBit(board_profile::kCh422gBitLcdRst, false);
    delay(20);
    ch422gSetBit(board_profile::kCh422gBitLcdRst, true);
    delay(50);
  }

  initGt911();

  const size_t fbBytes = static_cast<size_t>(board_profile::kDisplayWidth) *
                         static_cast<size_t>(board_profile::kDisplayHeight) *
                         sizeof(uint16_t);
  g_backbuf = static_cast<uint16_t*>(
      heap_caps_malloc(fbBytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  if (!g_backbuf) {
    Serial.println("[lcd] PSRAM backbuffer allocation failed");
    return false;
  }
  std::memset(g_backbuf, 0, fbBytes);

  if (!createRgbPanel()) {
    return false;
  }

  present();
  setBacklight(true);
  Serial.printf("[lcd] %s ready (%dx%d RGB565, fbs=2 vsync-swap, bounce=%u px)\n",
                board_profile::kBoardName,
                board_profile::kDisplayWidth,
                board_profile::kDisplayHeight,
                static_cast<unsigned>(board_profile::kRgbBounceBufferPx));
  return true;
}

uint16_t* backbuffer() { return g_backbuf; }
int16_t width() { return board_profile::kDisplayWidth; }
int16_t height() { return board_profile::kDisplayHeight; }

void present() {
  if (!g_backbuf || !g_panelFb) {
    return;
  }
  const size_t totalPx = static_cast<size_t>(board_profile::kDisplayWidth) *
                         static_cast<size_t>(board_profile::kDisplayHeight);
  uint16_t* target = g_fbs[g_drawIdx];
  if (!target) {
    return;
  }
  // Compose into the framebuffer that is NOT being scanned out
  // When using CH422G (digital-only backlight) at brightness < 100%, apply smooth RGB565 LUT scaling.
  const bool swDim = (board_profile::kHasCh422g && g_brightnessPct < 100);
  if (!g_rotation180) {
    if (!swDim) {
      std::memcpy(target, g_backbuf, totalPx * sizeof(uint16_t));
    } else {
      for (size_t i = 0; i < totalPx; ++i) {
        target[i] = applyBrightness565(g_backbuf[i]);
      }
    }
  } else {
    const uint16_t* src = g_backbuf;
    uint16_t* dst = target + totalPx - 1;
    if (!swDim) {
      for (size_t i = 0; i < totalPx; ++i) {
        *dst-- = *src++;
      }
    } else {
      for (size_t i = 0; i < totalPx; ++i) {
        *dst-- = applyBrightness565(*src++);
      }
    }
  }
  // Request swap (driver flushes cache + queues target for next VSYNC), then wait for a clean
  // post-queue VSYNC so the next present() never writes into the buffer still being scanned out.
  esp_lcd_panel_draw_bitmap(g_panel, 0, 0, board_profile::kDisplayWidth,
                            board_profile::kDisplayHeight, target);
  if (g_vsyncSem) {
    xSemaphoreTake(g_vsyncSem, 0);
    xSemaphoreTake(g_vsyncSem, pdMS_TO_TICKS(60));
  }
  g_panelFb = target;
  g_drawIdx ^= 1;
}

void setBacklight(bool on) {
  g_backlightOn = on;
  if (board_profile::kHasCh422g) {
    ch422gSetBit(board_profile::kCh422gBitDisp, on);
  } else if (board_profile::kDirectBacklightPin >= 0) {
    pinMode(board_profile::kDirectBacklightPin, OUTPUT);
    analogWrite(board_profile::kDirectBacklightPin, on ? static_cast<int>((g_brightnessPct * 255U) / 100U) : 0);
  }
}

bool isBacklightOn() { return g_backlightOn; }

void setBrightness(uint8_t pct) {
  rebuildBrightnessLut(pct);
  if (!board_profile::kHasCh422g && board_profile::kDirectBacklightPin >= 0 && g_backlightOn) {
    analogWrite(board_profile::kDirectBacklightPin, static_cast<int>((g_brightnessPct * 255U) / 100U));
  }
}

uint8_t brightness() { return g_brightnessPct; }

[[noreturn]] void enterDeepSleepBootWake() {
  setBacklight(false);
  destroyRgbPanel();
  if (board_profile::kHasCh422g) {
    // Power down panel VDD and keep backlight OFF during deep sleep
    g_ch422gShadow &= static_cast<uint8_t>(~(1u << board_profile::kCh422gBitDisp));
    g_ch422gShadow &= static_cast<uint8_t>(~(1u << board_profile::kCh422gBitLcdVddEn));
    ch422gWrite(board_profile::kCh422gWrIoAddr, g_ch422gShadow);
  }
  delay(30);
  // Configure BOOT button (GPIO 0, active-LOW) as RTC ext0 wakeup source
  rtc_gpio_init(GPIO_NUM_0);
  rtc_gpio_set_direction(GPIO_NUM_0, RTC_GPIO_MODE_INPUT_ONLY);
  rtc_gpio_pullup_en(GPIO_NUM_0);
  rtc_gpio_pulldown_dis(GPIO_NUM_0);
  esp_sleep_enable_ext0_wakeup(GPIO_NUM_0, 0);
  esp_deep_sleep_start();
  while (true) {
    delay(1000);
  }
}

void setRotation180(bool rot180) {
  if (g_rotation180 != rot180) {
    g_rotation180 = rot180;
    present();
  }
}

bool isRotation180() { return g_rotation180; }

bool isTouchDetected() { return g_gt911Addr != 0; }

TouchHoldState touchHoldState(uint32_t nowMs) {
  TouchHoldState st;
  st.down = g_touchDown;
  st.x = g_touchLastX;
  st.y = g_touchLastY;
  st.heldMs = g_touchDown ? (nowMs - g_touchDownMs) : 0;
  return st;
}

TouchEvent pollTouch(uint32_t nowMs) {
  TouchEvent ev;
  if (g_gt911Addr == 0) {
    return ev;
  }
  if (nowMs - g_lastTouchPollMs < 18) {
    return ev;
  }
  g_lastTouchPollMs = nowMs;

  int16_t x = 0;
  int16_t y = 0;
  const bool pressed = readRawTouchPoint(x, y);

  if (pressed) {
    if (!g_touchDown) {
      g_touchDown = true;
      g_touchStartX = x;
      g_touchStartY = y;
      g_touchLastX = x;
      g_touchLastY = y;
      g_touchDownMs = nowMs;
    } else {
      g_touchLastX = x;
      g_touchLastY = y;
    }
    return ev;
  }

  if (g_touchDown) {
    g_touchDown = false;
    if (nowMs - g_lastTouchReleaseMs < 120) {
      return ev;
    }
    g_lastTouchReleaseMs = nowMs;

    const int16_t dx = static_cast<int16_t>(g_touchLastX - g_touchStartX);
    const int16_t dy = static_cast<int16_t>(g_touchLastY - g_touchStartY);
    const int16_t absDx = dx < 0 ? static_cast<int16_t>(-dx) : dx;

    if (g_touchStartY < (board_profile::kDisplayHeight / 4) && dy > 42 && dy > absDx) {
      ev.type = TouchEventType::SwipeDown;
    } else {
      ev.type = TouchEventType::Tap;
    }
    ev.x = g_touchLastX;
    ev.y = g_touchLastY;
    ev.startX = g_touchStartX;
    ev.startY = g_touchStartY;
  }

  return ev;
}

void suspendRgbForFlash() {
#if !defined(CONFIG_SPIRAM_XIP_FROM_PSRAM)
  if (g_flashGuardDepth++ == 0) {
    destroyRgbPanel();
  }
#else
  ++g_flashGuardDepth;
#endif
}

void resumeRgbAfterFlash() {
  if (g_flashGuardDepth <= 0) {
    g_flashGuardDepth = 0;
    return;
  }
#if !defined(CONFIG_SPIRAM_XIP_FROM_PSRAM)
  if (--g_flashGuardDepth == 0) {
    if (createRgbPanel()) {
      present();
    }
  }
#else
  --g_flashGuardDepth;
#endif
}

void shutdownRgbForReboot() {
  setBacklight(false);
  destroyRgbPanel();
}

ScopedRgbFlashGuard::ScopedRgbFlashGuard() { suspendRgbForFlash(); }
ScopedRgbFlashGuard::~ScopedRgbFlashGuard() { resumeRgbAfterFlash(); }

} // namespace display_hw
