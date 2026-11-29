// AUTO-GENERATED FILE - DO NOT EDIT BY HAND.
// Source of truth: z1_monitor/displays/touch_layout.py
// Regenerate via:  python -m z1_monitor.displays.touch_layout --write
#pragma once

#include <stddef.h>
#include <stdint.h>

namespace z1_layout {

constexpr int16_t kBaseWidth = 800;
constexpr int16_t kBaseHeight = 480;

struct Rect {
  int16_t x0;
  int16_t y0;
  int16_t x1;
  int16_t y1;

  constexpr int16_t width() const { return static_cast<int16_t>(x1 - x0); }
  constexpr int16_t height() const { return static_cast<int16_t>(y1 - y0); }
  constexpr int16_t cx() const { return static_cast<int16_t>((x0 + x1) / 2); }
  constexpr int16_t cy() const { return static_cast<int16_t>((y0 + y1) / 2); }
  constexpr bool contains(int16_t x, int16_t y, int16_t pad = 0) const {
    return x >= static_cast<int16_t>(x0 - pad) &&
           x < static_cast<int16_t>(x1 + pad) &&
           y >= static_cast<int16_t>(y0 - pad) &&
           y < static_cast<int16_t>(y1 + pad);
  }
};

constexpr int16_t scaleX(int16_t x, int16_t w) {
  if (w == kBaseWidth) {
    return x;
  }
  const int32_t num = static_cast<int32_t>(x) * static_cast<int32_t>(w);
  if (num >= 0) {
    return static_cast<int16_t>((num + (kBaseWidth / 2)) / kBaseWidth);
  }
  return static_cast<int16_t>(-((-num + (kBaseWidth / 2)) / kBaseWidth));
}

constexpr int16_t scaleY(int16_t y, int16_t h) {
  if (h == kBaseHeight) {
    return y;
  }
  const int32_t num = static_cast<int32_t>(y) * static_cast<int32_t>(h);
  if (num >= 0) {
    return static_cast<int16_t>((num + (kBaseHeight / 2)) / kBaseHeight);
  }
  return static_cast<int16_t>(-((-num + (kBaseHeight / 2)) / kBaseHeight));
}

constexpr Rect scaleRect(Rect r, int16_t w, int16_t h) {
  if (w == kBaseWidth && h == kBaseHeight) {
    return r;
  }
  return Rect{
      scaleX(r.x0, w),
      scaleY(r.y0, h),
      scaleX(r.x1, w),
      scaleY(r.y1, h),
  };
}

constexpr int16_t scaleFontPx(int16_t basePx, int16_t w, int16_t h) {
  if (basePx <= 0) {
    return 0;
  }
  if (w == kBaseWidth && h == kBaseHeight) {
    return basePx;
  }
  const int32_t lhs = static_cast<int32_t>(w) * static_cast<int32_t>(kBaseHeight);
  const int32_t rhs = static_cast<int32_t>(h) * static_cast<int32_t>(kBaseWidth);
  const int32_t scaled =
      (lhs <= rhs)
          ? ((static_cast<int32_t>(basePx) * static_cast<int32_t>(w) + (kBaseWidth / 2)) / kBaseWidth)
          : ((static_cast<int32_t>(basePx) * static_cast<int32_t>(h) + (kBaseHeight / 2)) / kBaseHeight);
  const int32_t minPx = (static_cast<int32_t>(basePx) + 1) / 2;
  const int32_t clamped = (scaled < minPx) ? minPx : scaled;
  return static_cast<int16_t>(clamped < 1 ? 1 : clamped);
}

enum class ControlActionId : uint8_t {
  HoldResume = 0,
  FeedDown = 1,
  FeedReset = 2,
  FeedUp = 3,
  SpeedDown = 4,
  SpeedReset = 5,
  SpeedUp = 6,
  Abort = 7,
  JogMode = 8,
  Unlock = 9,
};

struct TabDef {
  uint8_t index;
  const char* id;
  const char* label;
  int16_t x0;
  int16_t x1;
};

struct ControlButtonDef {
  const char* id;
  const char* label;
  const char* sublabel;
  const char* apiAction;
  ControlActionId actionId;
  Rect rect;
  uint8_t row;
  uint8_t col;
};

constexpr Rect kHeaderRect = {0, 0, 800, 44};
constexpr Rect kHeaderOfflineRect = {8, 6, 166, 38};
constexpr Rect kHeaderGripRect = {388, 40, 412, 42};
constexpr Rect kHeaderBatteryRect = {706, 4, 794, 40};
constexpr Rect kTabBarRect = {0, 436, 800, 480};
constexpr Rect kContentRect = {0, 44, 800, 436};
constexpr Rect kPreviewCrosshairRect = {616, 56, 784, 102};
constexpr Rect kCameraViewportRect = {16, 54, 592, 426};
constexpr Rect kCameraZoomRect = {604, 56, 784, 114};
constexpr Rect kCameraGlareRect = {604, 126, 784, 184};
constexpr Rect kCameraModeRect = {604, 196, 784, 254};
constexpr Rect kCameraRefreshRect = {604, 266, 784, 324};
constexpr Rect kControlLeftPanelRect = {18, 56, 392, 424};
constexpr Rect kControlRightPanelRect = {408, 56, 782, 424};
constexpr Rect kControlReservedTopRightRect = {599, 98, 772, 162};
constexpr Rect kControlReservedBottomRect = {418, 326, 772, 414};

constexpr Rect kControlHoldRect = {418, 98, 591, 162};
constexpr Rect kControlAbortRect = {599, 98, 772, 162};
constexpr Rect kControlFeedDecRect = {418, 174, 486, 238};
constexpr Rect kControlFeedResetRect = {494, 174, 696, 238};
constexpr Rect kControlFeedIncRect = {704, 174, 772, 238};
constexpr Rect kControlSpeedDecRect = {418, 250, 486, 314};
constexpr Rect kControlSpeedResetRect = {494, 250, 696, 314};
constexpr Rect kControlSpeedIncRect = {704, 250, 772, 314};
constexpr Rect kControlJogRect = {418, 326, 591, 390};
constexpr Rect kControlUnlockRect = {599, 326, 772, 390};
constexpr Rect kControlReservedBottomRightRect = {599, 326, 772, 390};

constexpr size_t kTabCount = 7;
constexpr TabDef kTabs[kTabCount] = {
    {0, "overview", "OVERVIEW", 0, 114},
    {1, "clock", "CLOCK", 114, 228},
    {2, "tools", "TOOLS", 228, 342},
    {3, "ops", "OPS", 342, 457},
    {4, "preview", "PREVIEW", 457, 571},
    {5, "camera", "CAMERA", 571, 685},
    {6, "control", "CONTROL", 685, 800},
};
constexpr int16_t kTabX[kTabCount + 1] = {0, 114, 228, 342, 457, 571, 685, 800};

constexpr size_t kControlButtonCount = 10;
constexpr ControlButtonDef kControlButtons[kControlButtonCount] = {
    {"hold", "HOLD / RESUME", "FEED HOLD", "hold", ControlActionId::HoldResume, {418, 98, 591, 162}, 0, 0},
    {"abort", "ABORT", "STOP JOB", "abort", ControlActionId::Abort, {599, 98, 772, 162}, 0, 1},
    {"feed_down", "-10%", "", "feed_down", ControlActionId::FeedDown, {418, 174, 486, 238}, 1, 0},
    {"feed_reset", "FEED", "RESET 100%", "feed_reset", ControlActionId::FeedReset, {494, 174, 696, 238}, 1, 1},
    {"feed_up", "+10%", "", "feed_up", ControlActionId::FeedUp, {704, 174, 772, 238}, 1, 2},
    {"speed_down", "-10%", "", "spindle_down", ControlActionId::SpeedDown, {418, 250, 486, 314}, 2, 0},
    {"speed_reset", "SPEED", "RESET 100%", "spindle_reset", ControlActionId::SpeedReset, {494, 250, 696, 314}, 2, 1},
    {"speed_up", "+10%", "", "spindle_up", ControlActionId::SpeedUp, {704, 250, 772, 314}, 2, 2},
    {"jog_mode", "JOG / MOVE", "AXIS CONTROL", "jog_mode", ControlActionId::JogMode, {418, 326, 591, 390}, 3, 0},
    {"unlock", "UNLOCK", "CLEAR ALARM", "unlock", ControlActionId::Unlock, {599, 326, 772, 390}, 3, 1},
};

inline int tabIndexAt(int16_t x, int16_t y, int16_t w = kBaseWidth, int16_t h = kBaseHeight) {
  const Rect tabBar = scaleRect(kTabBarRect, w, h);
  if (!tabBar.contains(x, y)) {
    return -1;
  }
  for (size_t i = 0; i < kTabCount; ++i) {
    const int16_t sx0 = scaleX(kTabs[i].x0, w);
    const int16_t sx1 = scaleX(kTabs[i].x1, w);
    if (x >= sx0 && x < sx1) {
      return static_cast<int>(kTabs[i].index);
    }
  }
  return -1;
}

inline const ControlButtonDef* hitTestControlButton(
    int16_t x,
    int16_t y,
    int16_t w = kBaseWidth,
    int16_t h = kBaseHeight,
    int16_t pad = 0) {
  for (size_t i = 0; i < kControlButtonCount; ++i) {
    const Rect r = scaleRect(kControlButtons[i].rect, w, h);
    if (r.contains(x, y, pad)) {
      return &kControlButtons[i];
    }
  }
  return nullptr;
}

}  // namespace z1_layout
