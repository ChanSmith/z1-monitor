#pragma once

#include <Arduino.h>
#include <stdint.h>
#include "config_store.h"
#include "display_hw.h"
#include "web_config.h"
#include "z1_client.h"

namespace touch_ui {

enum class UiActionType : uint8_t {
  None = 0,
  RedrawOnly,
  ConfigChanged,
  ToggleBacklightOff,
  RefreshNow,
  OpenWebConfig,
  ExitWebConfig,
  MachineAction,
  JogMove,
  GotoMove,
  QuickMove,
  CameraOptionsChanged,
  CameraReconnect,
};

struct UiAction {
  UiActionType type = UiActionType::None;
  const char* apiAction = nullptr; // Used when type == MachineAction
  const char* buttonId = nullptr;  // Highlighted button ID
  const char* quickMoveTarget = nullptr; // Used when type == QuickMove
  const char* quickMoveLabel = nullptr;  // Toast label for QuickMove
  bool hasX = false;
  bool hasY = false;
  bool hasZ = false;
  float valX = 0.0f;
  float valY = 0.0f;
  float valZ = 0.0f;
  float feedMmMin = 600.0f;
  bool continuousPulse = false;    // True for joystick/lever pulse (skip immediate blocking poll)
};

struct UiContext {
  int activeTab = 0; // 0..6 (z1_layout::kTabs)
  bool settingsOpen = false;
  bool camZoom2x = false;
  bool camGlare = true;
  uint8_t camMode = 0;             // 0 = delta, 1 = roi, 2 = full
  bool jogMode = false;            // Within CONTROL tab: false = Job Control, true = Jog / Move
  uint8_t jogStepIdx = 1;          // 0 = 0.1 mm, 1 = 1.0 mm, 2 = 10.0 mm
  bool xyJoyActive = false;
  int16_t xyJoyDx = 0;             // Visual puck offset from center in screen px
  int16_t xyJoyDy = 0;
  uint8_t xyJoyZone = 0;           // 0 = deadzone, 1 = SLOW, 2 = MED, 3 = FAST
  bool zLeverActive = false;
  int16_t zLeverDy = 0;            // Visual Z-lever offset from center in screen px
  uint8_t zLeverZone = 0;          // 0 = deadzone, 1 = SLOW, 2 = MED, 3 = FAST
  uint32_t lastJoyPulseMs = 0;
  uint32_t lastManualJogMs = 0;
  bool keypadOpen = false;
  bool quickMoveOpen = false;
  uint8_t keypadAxis = 0;          // 0 = X, 1 = Y, 2 = Z
  bool keypadRelative = false;     // false = ABS (GOTO), true = REL (MOVE BY)
  String keypadText;
  String activeBtnId;
  uint32_t activeBtnUntilMs = 0;
  bool abortArmed = false;
  uint32_t abortArmedUntilMs = 0;
  uint8_t abortHoldPct = 0; // 0..100 live progress bar while holding ABORT
  bool abortHoldFired = false;
  String toastText;
  bool toastOk = true;
  uint32_t toastUntilMs = 0;
};

void render(uint16_t* fb,
            int16_t w,
            int16_t h,
            const z1_client::MonitorState& st,
            const config_store::AppConfig& cfg,
            const web_config::PortalInfo& portal,
            const UiContext& ctx,
            uint32_t nowMs);

UiAction handleTouch(const display_hw::TouchEvent& ev,
                     int16_t w,
                     int16_t h,
                     const z1_client::MonitorState& st,
                     config_store::AppConfig& cfg,
                     const web_config::PortalInfo& portal,
                     UiContext& ctx,
                     uint32_t nowMs);

UiAction tickHoldGestures(const display_hw::TouchHoldState& hold,
                          int16_t w,
                          int16_t h,
                          const z1_client::MonitorState& st,
                          const config_store::AppConfig& cfg,
                          const web_config::PortalInfo& portal,
                          UiContext& ctx,
                          uint32_t nowMs,
                          bool& dirtyOut);

} // namespace touch_ui
