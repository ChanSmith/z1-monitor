#pragma once

#include <stdint.h>
#include "board_profile.h"

namespace display_hw {

enum class TouchEventType : uint8_t {
  None = 0,
  Tap = 1,
  SwipeDown = 2,
};

struct TouchEvent {
  TouchEventType type = TouchEventType::None;
  int16_t x = 0;
  int16_t y = 0;
  int16_t startX = 0;
  int16_t startY = 0;
};

// Initialize I2C, CH422G, GT911 touch controller, and 16-bit RGB565 LCD panel.
bool init(bool rotation180 = false);

// Access the PSRAM RGB565 backbuffer (kDisplayWidth x kDisplayHeight).
uint16_t* backbuffer();
int16_t width();
int16_t height();

// Push backbuffer to active RGB panel framebuffer (applies 180 deg flip if enabled).
void present();

// Backlight, brightness (15..100%), orientation, and deep sleep control.
void setBacklight(bool on);
bool isBacklightOn();
void setBrightness(uint8_t pct);
uint8_t brightness();
void setRotation180(bool rot180);
bool isRotation180();
[[noreturn]] void enterDeepSleepBootWake();

struct TouchHoldState {
  bool down = false;
  int16_t x = 0;
  int16_t y = 0;
  uint32_t heldMs = 0;
};

// Poll GT911 capacitive touch and detect debounced Tap / SwipeDown gestures.
TouchEvent pollTouch(uint32_t nowMs);
TouchHoldState touchHoldState(uint32_t nowMs);
bool isTouchDetected();

// Flash-safe RGB DMA guard for NVS writes and OTA firmware flashing.
// Suspends RGB DMA while flash cache is disabled so PSRAM bounce reads never stall.
void suspendRgbForFlash();
void resumeRgbAfterFlash();
void shutdownRgbForReboot();

class ScopedRgbFlashGuard {
 public:
  ScopedRgbFlashGuard();
  ~ScopedRgbFlashGuard();
  ScopedRgbFlashGuard(const ScopedRgbFlashGuard&) = delete;
  ScopedRgbFlashGuard& operator=(const ScopedRgbFlashGuard&) = delete;
};

} // namespace display_hw
