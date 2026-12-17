#include <Arduino.h>
#include <WiFi.h>

#include "board_profile.h"
#include "cam_stream.h"
#include "config_store.h"
#include "display_hw.h"
#include "touch_ui.h"
#include "web_config.h"
#include "z1_client.h"
#include "z1_touch_layout.h"

namespace {

config_store::AppConfig g_cfg;
touch_ui::UiContext g_ui;

uint32_t g_lastActivityMs = 0;
uint32_t g_lastPollMs = 0;
uint8_t g_postActionRefreshesLeft = 0;
uint32_t g_postActionNextRefreshMs = 0;
bool g_dirty = true;

void armPostActionRefreshBurst(uint32_t nowMs) {
  g_postActionRefreshesLeft = 3;
  g_postActionNextRefreshMs = nowMs + 350UL;
}

void renderNow(uint32_t nowMs) {
  const auto portal = web_config::info(nowMs);
  touch_ui::render(display_hw::backbuffer(),
                   display_hw::width(),
                   display_hw::height(),
                   z1_client::state(),
                   g_cfg,
                   portal,
                   g_ui,
                   nowMs);
  display_hw::present();
  g_dirty = false;
}

void maybeFetchPreviewForJob() {
  const auto& st = z1_client::state();
  if (!st.online || st.jobTitle.isEmpty()) {
    return;
  }
  if (!z1_client::hasPreviewBitmap() || z1_client::previewJobKey() != st.jobTitle) {
    if (z1_client::fetchPreviewBitmapNow()) {
      g_dirty = true;
    }
  }
}

String g_serialLine;

void handleSerialCommands(uint32_t nowMs) {
  while (Serial.available() > 0) {
    const char ch = static_cast<char>(Serial.read());
    if (ch == '\r') continue;
    if (ch != '\n') {
      if (g_serialLine.length() < 96) g_serialLine += ch;
      continue;
    }
    String cmd = g_serialLine;
    g_serialLine = "";
    cmd.trim();
    if (cmd.isEmpty()) continue;

    if (cmd.startsWith("ui tab ")) {
      const int tab = cmd.substring(7).toInt();
      if (tab >= 0 && tab < static_cast<int>(z1_layout::kTabCount)) {
        g_ui.activeTab = tab;
        g_ui.settingsOpen = false;
        g_lastActivityMs = nowMs;
        if (!display_hw::isBacklightOn()) display_hw::setBacklight(true);
        if (tab == 4) maybeFetchPreviewForJob();
        g_dirty = true;
        Serial.printf("[ui] tab=%d\n", tab);
      }
    } else if (cmd.startsWith("ui settings ")) {
      const bool open = (cmd.substring(12).toInt() != 0);
      g_ui.settingsOpen = open;
      g_lastActivityMs = nowMs;
      if (!display_hw::isBacklightOn()) display_hw::setBacklight(true);
      g_dirty = true;
      Serial.printf("[ui] settings=%d\n", open ? 1 : 0);
    } else if (cmd.startsWith("ui theme ")) {
      const String th = cmd.substring(9);
      g_cfg.darkTheme = !th.equalsIgnoreCase("light");
      g_lastActivityMs = nowMs;
      if (!display_hw::isBacklightOn()) display_hw::setBacklight(true);
      g_dirty = true;
      Serial.printf("[ui] theme=%s\n", g_cfg.darkTheme ? "dark" : "light");
    } else if (cmd.startsWith("ui webcfg ")) {
      const bool open = (cmd.substring(10).toInt() != 0);
      if (open) web_config::start(g_cfg, nowMs);
      else web_config::stop();
      g_lastActivityMs = nowMs;
      if (!display_hw::isBacklightOn()) display_hw::setBacklight(true);
      g_dirty = true;
      Serial.printf("[ui] webcfg=%d\n", open ? 1 : 0);
    } else if (cmd.startsWith("ui jog ")) {
      const bool on = (cmd.substring(7).toInt() != 0);
      g_ui.activeTab = 6;
      g_ui.settingsOpen = false;
      g_ui.jogMode = on;
      g_ui.keypadOpen = false;
      g_lastActivityMs = nowMs;
      if (!display_hw::isBacklightOn()) display_hw::setBacklight(true);
      g_dirty = true;
      Serial.printf("[ui] jog=%d\n", on ? 1 : 0);
    } else if (cmd.startsWith("ui keypad ")) {
      const String ax = cmd.substring(10);
      g_ui.activeTab = 6;
      g_ui.settingsOpen = false;
      g_ui.jogMode = true;
      if (ax.equalsIgnoreCase("off") || ax == "0") {
        g_ui.keypadOpen = false;
      } else {
        g_ui.keypadOpen = true;
        g_ui.keypadAxis = ax.equalsIgnoreCase("y") ? 1 : (ax.equalsIgnoreCase("z") ? 2 : 0);
        g_ui.keypadText = "12.5";
      }
      g_lastActivityMs = nowMs;
      if (!display_hw::isBacklightOn()) display_hw::setBacklight(true);
      g_dirty = true;
      Serial.printf("[ui] keypad=%d axis=%u\n", g_ui.keypadOpen ? 1 : 0, static_cast<unsigned>(g_ui.keypadAxis));
    } else if (cmd == "ui status") {
      Serial.printf("[ui] tab=%d settings=%d jog=%d keypad=%d theme=%s bright=%u webcfg=%d\n",
                    g_ui.activeTab, g_ui.settingsOpen ? 1 : 0,
                    g_ui.jogMode ? 1 : 0, g_ui.keypadOpen ? 1 : 0,
                    g_cfg.darkTheme ? "dark" : "light",
                    static_cast<unsigned>(g_cfg.brightnessPct),
                    web_config::isActive() ? 1 : 0);
    }
  }
}

} // namespace

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.printf("\n[boot] %s (%dx%d)\n",
                board_profile::kBoardName,
                board_profile::kDisplayWidth,
                board_profile::kDisplayHeight);

  config_store::load(g_cfg);
  display_hw::setBrightness(g_cfg.brightnessPct);

  if (!display_hw::init(g_cfg.rotation180)) {
    Serial.println("[boot] Display init failed");
  }

  z1_client::init(g_cfg);
  cam_stream::init(g_cfg);
  cam_stream::setStreamOptions(g_ui.camZoom2x, g_ui.camGlare, g_ui.camMode);
  // Let the Wi-Fi driver/NetworkEvents task finish STA bring-up before any
  // immediate STA->AP mode switch (back-to-back WiFi.mode() calls crash the
  // Arduino-ESP32 3.x event task on first boot).
  if (g_cfg.wifiSsid.isEmpty()) {
    delay(800);
  }

  const uint32_t nowMs = millis();
  g_lastActivityMs = nowMs;

  // First-boot convenience: open wireless setup if Wi-Fi SSID is not configured
  if (g_cfg.wifiSsid.isEmpty()) {
    web_config::start(g_cfg, nowMs);
  }

  renderNow(nowMs);
}

void loop() {
  const uint32_t nowMs = millis();

  // 0. Optional serial UI control for automated verification (`ui tab <0..6>`, `ui settings <0|1>`, etc.)
  handleSerialCommands(nowMs);

  // 1. Poll capacitive touch (GT911)
  const auto ev = display_hw::pollTouch(nowMs);
  if (ev.type != display_hw::TouchEventType::None) {
    g_lastActivityMs = nowMs;

    // Wake backlight on touch without triggering an accidental tap action
    if (!display_hw::isBacklightOn()) {
      display_hw::setBacklight(true);
      g_dirty = true;
    } else {
      const auto portal = web_config::info(nowMs);
      const auto act = touch_ui::handleTouch(ev,
                                             display_hw::width(),
                                             display_hw::height(),
                                             z1_client::state(),
                                             g_cfg,
                                             portal,
                                             g_ui,
                                             nowMs);
      switch (act.type) {
        case touch_ui::UiActionType::RedrawOnly:
          g_dirty = true;
          if (g_ui.activeTab == 4) {
            maybeFetchPreviewForJob();
          }
          break;

        case touch_ui::UiActionType::ConfigChanged:
          display_hw::setBrightness(g_cfg.brightnessPct);
          display_hw::setRotation180(g_cfg.rotation180);
          config_store::save(g_cfg);
          z1_client::applyConfig(g_cfg);
          cam_stream::applyConfig(g_cfg);
          g_dirty = true;
          break;

        case touch_ui::UiActionType::CameraOptionsChanged:
          cam_stream::setStreamOptions(g_ui.camZoom2x, g_ui.camGlare, g_ui.camMode);
          g_dirty = true;
          break;

        case touch_ui::UiActionType::CameraReconnect:
          cam_stream::forceReconnect();
          g_dirty = true;
          break;

        case touch_ui::UiActionType::ToggleBacklightOff:
          display_hw::setBacklight(false);
          break;

        case touch_ui::UiActionType::RefreshNow:
          g_lastPollMs = nowMs;
          z1_client::pollSummaryNow(nowMs);
          if (g_ui.activeTab == 4) {
            z1_client::fetchPreviewBitmapNow();
          }
          g_dirty = true;
          break;

        case touch_ui::UiActionType::OpenWebConfig:
          web_config::start(g_cfg, nowMs);
          g_dirty = true;
          break;

        case touch_ui::UiActionType::ExitWebConfig:
          web_config::stop();
          g_dirty = true;
          break;

        case touch_ui::UiActionType::MachineAction:
          // Render instant button highlight immediately before network POST
          renderNow(nowMs);
          if (act.apiAction != nullptr) {
            String msg;
            const bool ok = z1_client::sendMachineAction(act.apiAction, msg);
            if (ok) armPostActionRefreshBurst(millis());
            g_ui.toastText = ok ? (String("SENT: ") + act.apiAction) : (String("ERR: ") + msg);
            g_ui.toastOk = ok;
            g_ui.toastUntilMs = millis() + 1800;
            g_dirty = true;
          }
          break;

        case touch_ui::UiActionType::JogMove: {
          renderNow(nowMs);
          String msg;
          const bool ok = z1_client::sendJog(act.hasX, act.valX, act.hasY, act.valY,
                                             act.hasZ, act.valZ, act.feedMmMin,
                                             !act.continuousPulse, msg);
          if (ok && !act.continuousPulse) armPostActionRefreshBurst(millis());
          if (!ok || !act.continuousPulse) {
            g_ui.toastText = ok ? "JOG SENT" : (String("JOG ERR: ") + msg);
            g_ui.toastOk = ok;
            g_ui.toastUntilMs = millis() + 1500;
          }
          g_dirty = true;
          break;
        }

        case touch_ui::UiActionType::GotoMove: {
          renderNow(nowMs);
          String msg;
          const bool ok = z1_client::sendGoto(act.hasX, act.valX, act.hasY, act.valY,
                                              act.hasZ, act.valZ, act.feedMmMin, msg);
          if (ok) armPostActionRefreshBurst(millis());
          g_ui.toastText = ok ? "GOTO SENT" : (String("GOTO ERR: ") + msg);
          g_ui.toastOk = ok;
          g_ui.toastUntilMs = millis() + 1800;
          g_dirty = true;
          break;
        }

        case touch_ui::UiActionType::QuickMove: {
          renderNow(nowMs);
          String msg;
          const bool ok = z1_client::sendQuickMove(act.quickMoveTarget, msg);
          if (ok) armPostActionRefreshBurst(millis());
          const char* lbl = (act.quickMoveLabel && act.quickMoveLabel[0]) ? act.quickMoveLabel : "QUICK MOVE";
          g_ui.toastText = ok ? (String("MOVE: ") + lbl) : (String("MOVE ERR: ") + msg);
          g_ui.toastOk = ok;
          g_ui.toastUntilMs = millis() + 1800;
          g_dirty = true;
          break;
        }

        case touch_ui::UiActionType::None:
        default:
          break;
      }
    }
  }

  // 1b. Continuous hold-to-confirm & double-tap arming countdowns
  if (display_hw::isBacklightOn()) {
    bool holdDirty = false;
    const auto portalNow = web_config::info(nowMs);
    const auto holdAct = touch_ui::tickHoldGestures(
        display_hw::touchHoldState(nowMs),
        display_hw::width(),
        display_hw::height(),
        z1_client::state(),
        g_cfg,
        portalNow,
        g_ui,
        nowMs,
        holdDirty);
    if (holdDirty) {
      g_dirty = true;
    }
    if (holdAct.type == touch_ui::UiActionType::MachineAction && holdAct.apiAction != nullptr) {
      renderNow(nowMs);
      String msg;
      const bool ok = z1_client::sendMachineAction(holdAct.apiAction, msg);
      if (ok) armPostActionRefreshBurst(millis());
      g_ui.toastText = ok ? (String("SENT: ") + holdAct.apiAction) : (String("ERR: ") + msg);
      g_ui.toastOk = ok;
      g_ui.toastUntilMs = millis() + 2000;
      g_dirty = true;
    } else if (holdAct.type == touch_ui::UiActionType::JogMove) {
      renderNow(nowMs);
      String msg;
      const bool ok = z1_client::sendJog(holdAct.hasX, holdAct.valX, holdAct.hasY, holdAct.valY,
                                         holdAct.hasZ, holdAct.valZ, holdAct.feedMmMin,
                                         false, msg);
      if (!ok) {
        g_ui.toastText = String("JOG ERR: ") + msg;
        g_ui.toastOk = false;
        g_ui.toastUntilMs = millis() + 1400;
      }
      g_dirty = true;
    }
  }

  // 2. On-demand Web Config Portal mode
  if (web_config::isActive()) {
    cam_stream::setDesiredActive(false);
    bool saved = false;
    if (web_config::loop(nowMs, saved)) {
      if (saved) {
        display_hw::setBrightness(g_cfg.brightnessPct);
        display_hw::setRotation180(g_cfg.rotation180);
        z1_client::applyConfig(g_cfg);
        cam_stream::applyConfig(g_cfg);
        g_lastPollMs = 0;
      }
      g_dirty = true;
    }
    static uint32_t lastPortalDrawMs = 0;
    if (g_dirty || (nowMs - lastPortalDrawMs >= 1000)) {
      lastPortalDrawMs = nowMs;
      renderNow(nowMs);
    }
    delay(5);
    return;
  }

  // 3. Screen Auto-Off (backlight off, touch to wake) & Deep Sleep (BOOT button to wake)
  const auto& curSt = z1_client::state();
  const bool cncBusy = curSt.online && (curSt.xferActive ||
                       (curSt.machineConnected &&
                        (curSt.state == "Run" || curSt.state == "Hold" ||
                         curSt.state == "Pause" || curSt.state == "Tool" || curSt.tcWait)));
  static uint32_t lastBusyOrTouchMs = 0;
  if (lastBusyOrTouchMs == 0 || cncBusy || g_lastActivityMs > lastBusyOrTouchMs) {
    lastBusyOrTouchMs = nowMs;
  }

  if (g_cfg.autoOffSec > 0 && display_hw::isBacklightOn()) {
    if (nowMs - g_lastActivityMs >= static_cast<uint32_t>(g_cfg.autoOffSec) * 1000UL) {
      display_hw::setBacklight(false);
    }
  }

  if (g_cfg.sleepMin > 0 && !cncBusy) {
    const uint32_t sleepMs = static_cast<uint32_t>(g_cfg.sleepMin) * 60000UL;
    if (nowMs - lastBusyOrTouchMs >= sleepMs) {
      Serial.println("[power] Entering deep sleep (press BOOT to wake)");
      Serial.flush();
      WiFi.disconnect(true);
      WiFi.mode(WIFI_OFF);
      display_hw::enterDeepSleepBootWake();
    }
  }

  // 4. Normal WIFI_STA monitoring + UDP :8422 instant wakeup + periodic summary poll
  z1_client::ensureWifiSta(nowMs);

  const bool udpWake = z1_client::pollUdpWakeup(nowMs);
  const bool postActionDue =
      (g_postActionRefreshesLeft > 0) &&
      (static_cast<int32_t>(nowMs - g_postActionNextRefreshMs) >= 0);
  uint32_t pollMs = static_cast<uint32_t>(g_cfg.pollSec) * 1000UL;
  if (curSt.xferActive && pollMs > 1500UL) {
    pollMs = 1500UL;
  }
  if (udpWake || postActionDue || g_lastPollMs == 0 || (nowMs - g_lastPollMs >= pollMs)) {
    if (postActionDue && g_postActionRefreshesLeft > 0) {
      --g_postActionRefreshesLeft;
      if (g_postActionRefreshesLeft == 2) {
        g_postActionNextRefreshMs = nowMs + 1450UL;  // ~1.8s after action
      } else if (g_postActionRefreshesLeft == 1) {
        g_postActionNextRefreshMs = nowMs + 2200UL;  // ~4.0s after action (catches spindle spindown)
      }
    }
    g_lastPollMs = nowMs;
    const bool ok = z1_client::pollSummaryNow(nowMs);
    if (ok && g_ui.activeTab == 4) {
      maybeFetchPreviewForJob();
    }
    g_dirty = true;
  }

  // 5. Local 1 Hz countdown interpolation
  if (z1_client::tickLocal1Hz(nowMs)) {
    g_dirty = true;
  }

  // 5b. Live camera WebSocket stream (ONLY active on Tab 5 CAMERA when backlight is on & overlays closed)
  const bool wantCam = (g_ui.activeTab == 5) &&
                       display_hw::isBacklightOn() &&
                       !web_config::isActive() &&
                       !g_ui.settingsOpen;
  cam_stream::setDesiredActive(wantCam);
  cam_stream::loop(nowMs);
  if (cam_stream::consumeNewFrame()) {
    g_dirty = true;
  }

  // 6. Clear expired button press / toast highlights
  if (!g_ui.activeBtnId.isEmpty() && nowMs >= g_ui.activeBtnUntilMs) {
    g_ui.activeBtnId = "";
    g_dirty = true;
  }
  if (!g_ui.toastText.isEmpty() && nowMs >= g_ui.toastUntilMs) {
    g_ui.toastText = "";
    g_dirty = true;
  }

  // 7. Present updated frame when backlight is on
  if (g_dirty && display_hw::isBacklightOn()) {
    renderNow(nowMs);
  }

  delay(wantCam ? 2 : 8);
}
