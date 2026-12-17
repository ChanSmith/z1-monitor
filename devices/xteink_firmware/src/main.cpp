// ============================================================================
// main.cpp — Z1 Monitor / Makera Z1 Dedicated Dual-Boot E-Ink CNC Monitor
//
// Target Hardware:
//   - Xteink X4 Pro (`[env:x4pro]`, ESP32-S3, GT911 touch + Home key, CW2017,
//     Warm/Cool frontlight, SSD1677 / UC8179 / UC8279 800x480 e-ink)
//   - Xteink X4 Classic (`[env:x4c]`, ESP32-S3, discrete buttons, CW2017)
//   - Xteink X4 / X3 (`[env:x4]`, ESP32-C3, ADC ladder buttons, 380 KB SRAM)
//
// Memory Architecture:
//   - Static 48,000-byte 1-bit active framebuffer (`g_fb`) in BSS plus a
//     48,000-byte clean backup/staging buffer (`g_fbBackup`, in PSRAM on S3 or
//     heap on C3) so partial HTTP reads never corrupt the displayed screen and
//     local overlays (Header Dropdown, OFFLINE badge, toasts) restore cleanly.
// ============================================================================

#include <Arduino.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClient.h>

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#include "config_store.h"
#include "epd_ssd1677.h"
#include "fw_version_gen.h"
#include "input_xteink.h"
#include "ota_switch.h"
#include "web_config.h"
#include <z1_touch_layout.h>

namespace {

// Single static 800x480 1bpp active framebuffer (48,000 bytes, 1=white, 0=black).
alignas(4) static uint8_t g_fb[epd::kBufferBytes];
// Clean backup/staging framebuffer (allocated once in setup(): PSRAM on S3, malloc on C3).
static uint8_t* g_fbBackup = nullptr;
static bool g_fbBackupValid = false;

static xteink_hal::Hal g_hal;
static epd::Panel g_epd;
static config_store::Store g_store;
static config_store::MonitorConfig g_cfg;
static config_store::RuntimePrefs g_prefs;
static web_config::Manager g_webCfg;
static int g_webCfgCursor = 1;
static uint32_t g_webCfgLastRedrawMs = 0;

static constexpr uint8_t kNumViews = static_cast<uint8_t>(z1_layout::kTabCount);
static constexpr const char* kFirmwareVersion = Z1_FW_VERSION;

enum class ModalMode : uint8_t {
  None = 0,
  Actions = 1,
  ConfirmMachine = 2,
  HeaderDropdown = 3,
  QuickMove = 4,
};

struct XteinkQuickMovePreset {
  const char* target;
  const char* label;
  const char* sublabel;
};

static constexpr XteinkQuickMovePreset kXteinkQuickMovePresets[4] = {
    {"clearance",   "CLEARANCE",   "PARK"},
    {"work_origin", "WORK ORIGIN", "X0 Y0"},
    {"anchor1",     "ANCHOR 1",    "FIXTURE 1"},
    {"anchor2",     "ANCHOR 2",    "FIXTURE 2"},
};

struct SummaryScheduleItem {
  char tool[16];
  char name[72];
  char eta[16];
  uint8_t status;  // 0=upcoming, 1=active/waiting, 2=completed
};

struct CncTelemetry {
  bool serverOnline = false;
  bool machineConnected = false;
  bool jobActive = false;
  bool sdTransfer = false;
  bool jogOk = false;
  char jogReason[24] = "OFFLINE";
  bool fwMismatch = false;
  char expectedFw[16] = "";
  char state[24] = "Disconnected";
  int toolNum = 0;
  int totalTools = 0;
  char activeToolName[72] = "";
  int rpm = 0;
  int feedOv = 100;
  int spindleOv = 100;
  int pct = 0;
  int elapsedSec = 0;
  int remainSec = 0;
  char jobName[56] = "No Job";
  char currentOp[64] = "--";
  bool tcWait = false;
  bool tcHas = false;
  int tcEtaSec = 0;
  int tcToolNum = 0;
  char tcName[64] = "";
  int tcLeftCount = 0;
  bool spHas = false;
  int spEtaSec = 0;
  bool spWait = false;
  bool spCur = false;
  bool spCurOk = false;
  float wposX = 0.0f;
  float wposY = 0.0f;
  float wposZ = 0.0f;
  float stockDiamMm = 38.0f;
  int opCount = 0;
  SummaryScheduleItem ops[10] = {};
  int toolCount = 0;
  SummaryScheduleItem tools[10] = {};
};

static constexpr uint32_t kRtcWakeMagic = 0x5A315254UL;  // "Z1RT"

struct RtcTimedWakeState {
  uint32_t magic;
  uint32_t sleptSec;
  uint32_t netPollDueInSec;
  uint32_t syncAgeSec;
  uint32_t idleElapsedSec;
  uint8_t idleBackoffStep;
  uint8_t consecNetFails;
  uint8_t jobActive;
  uint8_t machineConnected;
  uint8_t tcHas;
  uint8_t tcWait;
  uint8_t sdTransfer;
  uint8_t viewIndex;
  int32_t remainSec;
  int32_t tcEtaSec;
  int32_t elapsedSec;
  char state[24];
  char jobName[56];
};
RTC_DATA_ATTR static RtcTimedWakeState g_rtcWake{};

static CncTelemetry g_tel;
static ModalMode g_modal = ModalMode::None;
static int g_modalCursor = 0;
static char g_pendingAction[12] = "hold";  // "hold" or "resume"
static char g_statusToast[64] = "";
static uint32_t g_statusToastUntilMs = 0;
static bool g_fwMismatchToasted = false;

static int g_selectedOp = -1;
static uint32_t g_lastPollMs = 0;
static uint32_t g_lastLocalRefreshMs = 0;
static uint8_t g_postActionRefreshesLeft = 0;
static uint32_t g_postActionNextRefreshMs = 0;
static uint32_t g_lastTelemetrySyncMs = 0;
static uint32_t g_syncTimeOffsetSec = 0;
static uint32_t g_idleElapsedBaseSec = 0;
static uint8_t g_idleBackoffStep = 0;
static uint32_t g_fastRefreshCount = 0;
static bool g_forceNextCleanRefresh = true;
static bool g_forceNextFullRefresh = true;
static bool g_sdCacheDirty = false;
static bool g_powerHoldAbortedNet = false;

// Connection & offline preservation tracking
static bool g_hasEverConnected = false;
static bool g_hasValidFrame = false;
static bool g_bootSyncing = false;
static uint32_t g_lastConnectedMs = 0;
static uint8_t g_consecNetFails = 0;
static bool g_lastFrameWasBin = false;
static uint32_t g_lastOfflineBadgeRefreshMs = 0;
static uint32_t g_lastCachePersistMs = 0;
static constexpr uint32_t kCachePersistMinIntervalMs = 60000UL;

// Tool-change flash & power/light management
static bool g_prevToolWait = false;
static bool g_toolWaitAcked = false;
static uint32_t g_lastToolFlashMs = 0;
static uint32_t g_lastActiveOrRunMs = 0;
static uint32_t g_lastUserActivityMs = 0;
static bool g_lightAutoOff = false;
static uint32_t g_swallowInputUntilMs = 0;
static uint32_t g_lastWifiAttemptMs = 0;
static bool g_abortArmed = false;
static uint32_t g_abortArmedUntilMs = 0;
static constexpr uint32_t kAbortArmWindowMs = 4000UL;

// Presets for Fixed Poll, Dynamic Poll Fractions, Local Screen Refresh, and Power Timeouts
static constexpr size_t kNumPollPresets = 10;
static constexpr uint32_t kPollRatePresetsMs[kNumPollPresets] = {
    10000,     // 10s
    30000,     // 30s (default)
    60000,     // 1m
    300000,    // 5m
    600000,    // 10m
    1800000,   // 30m
    3600000,   // 1h
    7200000,   // 2h
    14400000,  // 4h
    28800000,  // 8h
};
static constexpr size_t kNumDynDivPresets = 5;
static constexpr uint8_t kPollDynDivPresets[kNumDynDivPresets] = {2, 3, 4, 5, 10};
static constexpr size_t kNumScreenRefreshPresets = 7;
static constexpr uint16_t kScreenRefreshPresetsSec[kNumScreenRefreshPresets] = {
    0, 10, 30, 60, 300, 600, 1800};
static constexpr size_t kNumLightTimeoutPresets = 5;
static constexpr uint16_t kLightTimeoutPresetsSec[kNumLightTimeoutPresets] = {
    30, 60, 120, 300, 0};
static constexpr size_t kNumSleepTimeoutPresets = 7;
static constexpr uint16_t kSleepTimeoutPresetsMin[kNumSleepTimeoutPresets] = {
    5, 15, 30, 60, 120, 240, 0};
static constexpr uint16_t kCamPollPresetsSec[5] = {0, 30, 60, 120, 300};
static constexpr size_t kNumIdleBackoffSteps = 6;
static constexpr uint32_t kIdleBackoffMs[kNumIdleBackoffSteps] = {
    30000, 60000, 120000, 300000, 600000, 1800000};

// Temporarily disables Wi-Fi modem light-sleep during HTTP transfers so DTIM
// wake stalls never trip TCP read timeouts on 48 KB eink.bin frames.
struct WifiActiveGuard {
  WifiActiveGuard() { WiFi.setSleep(false); }
  ~WifiActiveGuard() {
    if (WiFi.getMode() != WIFI_OFF) {
      WiFi.setSleep(true);
    }
  }
};

// ── Formatting & Sanitization Helpers ────────────────────────────────────────
void formatDuration(int sec, char* out, size_t outSize, bool forceHours = false) {
  if (sec < 0) sec = 0;
  const int h = sec / 3600;
  const int m = (sec % 3600) / 60;
  const int s = sec % 60;
  if (h > 0 || forceHours) {
    std::snprintf(out, outSize, "%d:%02d:%02d", h, m, s);
  } else {
    std::snprintf(out, outSize, "%02d:%02d", m, s);
  }
}

void formatPollInterval(uint32_t pollMs, char* out, size_t outSize) {
  if (!out || outSize == 0) return;
  const uint32_t sec = std::max<uint32_t>(config_store::kMinPollSec, (pollMs + 500UL) / 1000UL);
  if (sec >= 3600 && (sec % 3600) == 0) {
    std::snprintf(out, outSize, "%uh", static_cast<unsigned>(sec / 3600));
  } else if (sec >= 60 && (sec % 60) == 0) {
    std::snprintf(out, outSize, "%um", static_cast<unsigned>(sec / 60));
  } else {
    std::snprintf(out, outSize, "%us", static_cast<unsigned>(sec));
  }
}

void formatDynDiv(uint8_t div, char* out, size_t outSize) {
  if (!out || outSize == 0) return;
  const uint8_t d = config_store::detail::clampPollDynDiv(div);
  std::snprintf(out, outSize, "1/%u (%u%%)", static_cast<unsigned>(d),
                static_cast<unsigned>(100U / d));
}

void formatScreenRefresh(uint16_t sec, char* out, size_t outSize) {
  if (!out || outSize == 0) return;
  if (sec == 0) {
    std::snprintf(out, outSize, "OFF");
  } else if (sec >= 60 && (sec % 60) == 0) {
    std::snprintf(out, outSize, "%um", static_cast<unsigned>(sec / 60));
  } else {
    std::snprintf(out, outSize, "%us", static_cast<unsigned>(sec));
  }
}

void formatActivePollSummary(char* out, size_t outSize) {
  if (!out || outSize == 0) return;
  if (g_prefs.pollDynamic) {
    std::snprintf(out, outSize, "DYN 1/%u",
                  static_cast<unsigned>(config_store::detail::clampPollDynDiv(g_prefs.pollDynDiv)));
  } else {
    formatPollInterval(g_prefs.pollMs, out, outSize);
  }
}

uint32_t elapsedSinceSyncSec() {
  const uint32_t awakeSec =
      (g_lastTelemetrySyncMs != 0) ? ((millis() - g_lastTelemetrySyncMs) / 1000UL) : 0UL;
  return g_syncTimeOffsetSec + awakeSec;
}

bool isActivelyCountingDown() {
  return g_tel.machineConnected && strcasecmp(g_tel.state, "Run") == 0 && !g_tel.tcWait &&
         g_tel.remainSec > 0;
}

int32_t projectedRemainSec() {
  if (g_tel.remainSec <= 0) return 0;
  // While running (or if server went offline mid-run), project remaining time forward
  if (strcasecmp(g_tel.state, "Run") == 0) {
    const uint32_t elap = elapsedSinceSyncSec();
    return (elap >= static_cast<uint32_t>(g_tel.remainSec))
               ? 0
               : static_cast<int32_t>(g_tel.remainSec - static_cast<int32_t>(elap));
  }
  // If paused/holding mid-job, remaining time is still in the future
  if (g_tel.jobActive && !g_tel.tcWait) return g_tel.remainSec;
  if (g_tel.tcWait && g_tel.remainSec > 0) return g_tel.remainSec;
  return 0;
}

int32_t projectedTcEtaSec() {
  if (!g_tel.tcHas || g_tel.tcEtaSec <= 0) return 0;
  if (strcasecmp(g_tel.state, "Run") == 0) {
    const uint32_t elap = elapsedSinceSyncSec();
    return (elap >= static_cast<uint32_t>(g_tel.tcEtaSec))
               ? 0
               : static_cast<int32_t>(g_tel.tcEtaSec - static_cast<int32_t>(elap));
  }
  return g_tel.tcEtaSec;
}

int32_t projectedSpEtaSec() {
  if (!g_tel.spHas || g_tel.spEtaSec <= 0) return 0;
  if (strcasecmp(g_tel.state, "Run") == 0) {
    const uint32_t elap = elapsedSinceSyncSec();
    return (elap >= static_cast<uint32_t>(g_tel.spEtaSec))
               ? 0
               : static_cast<int32_t>(g_tel.spEtaSec - static_cast<int32_t>(elap));
  }
  return g_tel.spEtaSec;
}

int32_t projectedElapsedSec() {
  if (isActivelyCountingDown()) {
    return g_tel.elapsedSec + static_cast<int32_t>(elapsedSinceSyncSec());
  }
  return g_tel.elapsedSec;
}

uint32_t currentIdleElapsedSec() {
  const uint32_t awakeIdleSec = (millis() >= g_lastActiveOrRunMs)
                                    ? ((millis() - g_lastActiveOrRunMs) / 1000UL)
                                    : 0UL;
  return g_idleElapsedBaseSec + awakeIdleSec;
}

bool isNoActiveJobIdle() {
  return !g_tel.jobActive && !g_tel.tcWait && strcasecmp(g_tel.state, "Run") != 0;
}

uint32_t computeEffectivePollMs() {
  const uint8_t activeView = g_prefs.viewIndex % kNumViews;
  if (activeView == 5) {
    return static_cast<uint32_t>(g_prefs.camPollSec) * 1000UL;
  }
  // Single-strike quick retry before 2nd strike triggers offline sleep
  if (g_consecNetFails == 1) {
    return 4000UL;
  }
  // Idle / paused with no active job -> exponential backoff (30s .. 30m)
  if (g_tel.serverOnline && isNoActiveJobIdle()) {
    const size_t idx = std::min<size_t>(kNumIdleBackoffSteps - 1, g_idleBackoffStep);
    const uint32_t backoffMs = kIdleBackoffMs[idx];
    if (!g_prefs.pollDynamic && g_prefs.pollMs > backoffMs) {
      return g_prefs.pollMs;
    }
    return backoffMs;
  }
  // Dynamic poll mode: fraction of next upcoming milestone (Scheduled Pause / Tool Change -> Job Finish)
  if (g_prefs.pollDynamic) {
    if (g_tel.tcWait || g_tel.spWait) return 15000UL;
    if (strcasecmp(g_tel.state, "Run") == 0) {
      const int32_t spEta = projectedSpEtaSec();
      const int32_t tcEta = projectedTcEtaSec();
      const int32_t rem = projectedRemainSec();
      int32_t targetSec = rem;
      if (g_tel.tcHas && tcEta > 0 && (targetSec <= 0 || tcEta < targetSec)) {
        targetSec = tcEta;
      }
      if (g_tel.spHas && spEta > 0 && (targetSec <= 0 || spEta < targetSec)) {
        targetSec = spEta;
      }
      if (targetSec > 0) {
        const uint8_t div = config_store::detail::clampPollDynDiv(g_prefs.pollDynDiv);
        const uint32_t dynSec = std::max<uint32_t>(
            config_store::kMinPollSec,
            std::min<uint32_t>(config_store::kMaxPollSec,
                               static_cast<uint32_t>(targetSec) / div));
        return dynSec * 1000UL;
      }
      return 30000UL;
    }
    return 60000UL;  // Paused mid-job
  }
  return config_store::detail::clampPollMs(static_cast<double>(g_prefs.pollMs));
}

void formatOfflineAgeBadge(uint32_t nowMs, char* out, size_t outSize) {
  if (!out || outSize == 0) return;
  if (!g_hasEverConnected || g_lastConnectedMs == 0) {
    std::snprintf(out, outSize, "OFFLINE");
    return;
  }
  const uint32_t ageSec = (nowMs >= g_lastConnectedMs) ? ((nowMs - g_lastConnectedMs) / 1000UL) : 0;
  if (ageSec < 60) {
    std::snprintf(out, outSize, "OFFLINE <1m");
  } else if (ageSec < 3600) {
    std::snprintf(out, outSize, "OFFLINE %um", static_cast<unsigned>(ageSec / 60));
  } else {
    std::snprintf(out, outSize, "OFFLINE %uh", static_cast<unsigned>(ageSec / 3600));
  }
}

void formatLightTimeout(uint16_t sec, char* out, size_t outSize) {
  if (sec == 0) {
    std::snprintf(out, outSize, "NEVER");
  } else if (sec < 60) {
    std::snprintf(out, outSize, "%us", static_cast<unsigned>(sec));
  } else {
    std::snprintf(out, outSize, "%um", static_cast<unsigned>(sec / 60));
  }
}

void formatSleepTimeout(uint16_t minVal, char* out, size_t outSize) {
  if (minVal == 0) {
    std::snprintf(out, outSize, "NEVER");
  } else if (minVal >= 60 && (minVal % 60) == 0) {
    std::snprintf(out, outSize, "%uh", static_cast<unsigned>(minVal / 60));
  } else {
    std::snprintf(out, outSize, "%um", static_cast<unsigned>(minVal));
  }
}

void formatCamPollShort(uint16_t sec, char* out, size_t outSize) {
  if (!out || outSize == 0) return;
  if (sec == 0) {
    std::snprintf(out, outSize, "MANUAL");
  } else if (sec >= 60 && (sec % 60) == 0) {
    std::snprintf(out, outSize, "%um", static_cast<unsigned>(sec / 60));
  } else {
    std::snprintf(out, outSize, "%us", static_cast<unsigned>(sec));
  }
}

uint16_t cycleCamPollSec(uint16_t cur) {
  for (size_t i = 0; i < 5; ++i) {
    if (cur == kCamPollPresetsSec[i]) {
      return kCamPollPresetsSec[(i + 1) % 5];
    }
  }
  for (size_t i = 0; i < 5; ++i) {
    if (cur < kCamPollPresetsSec[i]) {
      return kCamPollPresetsSec[i];
    }
  }
  return 0;
}

void trimIncompleteUtf8Tail(char* s) {
  if (!s) return;
  const size_t len = std::strlen(s);
  if (len == 0) return;
  size_t i = len - 1;
  while (i > 0 && (static_cast<uint8_t>(s[i]) & 0xC0U) == 0x80U) {
    --i;
  }
  const uint8_t lead = static_cast<uint8_t>(s[i]);
  if (lead >= 0x80U && lead != 0xB0U) {
    size_t needed = 1;
    if ((lead & 0xE0U) == 0xC0U)
      needed = 2;
    else if ((lead & 0xF0U) == 0xE0U)
      needed = 3;
    else if ((lead & 0xF8U) == 0xF0U)
      needed = 4;
    if ((lead & 0xC0U) == 0x80U || (len - i) < needed) {
      s[i] = '\0';
    }
  }
}

void stripGcodeExtension(char* s) {
  if (!s) return;
  const size_t len = std::strlen(s);
  static const char* const kExts[] = {".gcode", ".ngc", ".tap", ".nc"};
  for (const char* ext : kExts) {
    const size_t elen = std::strlen(ext);
    if (len > elen && strcasecmp(s + len - elen, ext) == 0) {
      s[len - elen] = '\0';
      return;
    }
  }
}

void sanitizeOpName(const char* src, char* out, size_t outSize) {
  if (!out || outSize == 0) return;
  if (!src) {
    out[0] = '\0';
    return;
  }
  const char* p = src;
  while (*p == ' ') ++p;
  if (strncasecmp(p, "NOW:", 4) == 0) {
    p += 4;
    while (*p == ' ') ++p;
  }
  // Strip redundant leading "[T<digits>]" prefix if present
  if (*p == '[' && (p[1] == 'T' || p[1] == 't') &&
      std::isdigit(static_cast<unsigned char>(p[2]))) {
    const char* close = std::strchr(p + 2, ']');
    if (close && (close - p) <= 6) {
      p = close + 1;
      while (*p == ' ' || *p == '-' || *p == ':') ++p;
    }
  }
  std::snprintf(out, outSize, "%s", p);
  trimIncompleteUtf8Tail(out);
}

void formatTopBarStatus(char* out, size_t outSize) {
  if (!g_tel.serverOnline || !g_tel.machineConnected ||
      strcasecmp(g_tel.state, "Disconnected") == 0 || strcasecmp(g_tel.state, "Offline") == 0) {
    std::snprintf(out, outSize, "OFFLINE");
    return;
  }
  if (g_tel.tcWait || strcasecmp(g_tel.state, "Tool") == 0) {
    std::snprintf(out, outSize, "TOOL CHANGE");
    return;
  }
  size_t i = 0;
  for (; g_tel.state[i] && i + 1 < outSize; ++i) {
    out[i] = static_cast<char>(std::toupper(static_cast<unsigned char>(g_tel.state[i])));
  }
  out[i] = '\0';
  if (i == 0) std::snprintf(out, outSize, "IDLE");
}

void setToast(const char* msg, uint32_t durationMs = 3500) {
  std::snprintf(g_statusToast, sizeof(g_statusToast), "%s", msg ? msg : "");
  g_statusToastUntilMs = millis() + durationMs;
}

bool isMachineBusyState(const char* st) {
  if (!st || !st[0]) return false;
  if (strcasecmp(st, "Disconnected") == 0 || strcasecmp(st, "Idle") == 0 ||
      strcasecmp(st, "Offline") == 0) {
    return false;
  }
  return true;
}

void saveCleanBackupFromFb() {
  if (g_fbBackup) {
    std::memcpy(g_fbBackup, g_fb, epd::kBufferBytes);
    g_fbBackupValid = true;
  }
}

bool restoreCleanBackupToFb() {
  if (g_fbBackup && g_fbBackupValid) {
    std::memcpy(g_fb, g_fbBackup, epd::kBufferBytes);
    return true;
  }
  return false;
}

void applyOrientationFromPrefs() {
  const bool flip = (g_prefs.orientation != 0);
  g_epd.setFlipped180(flip);
  g_hal.setFlipped180(flip);
}

void applyDarkModeFromPrefs() {
  g_epd.setDarkMode(g_prefs.darkMode);
}

void applyFrontlightFromPrefs() {
  g_lightAutoOff = false;
  g_lastUserActivityMs = millis();
  g_hal.setFrontlight(g_prefs.effectiveFrontlightPct(), g_prefs.warmthPct);
}

// ── Always-Local Header Stamping (Battery + Offline Pill) ────────────────────
// Shared contract from `devices/shared/z1_touch_layout.h` (`z1_layout::*`):
//   - Battery rect:      `z1_layout::kHeaderBatteryRect` (`x=[706..794), y=[4..40)`)
//   - Offline pill rect: `z1_layout::kHeaderOfflineRect` (`x=[8..166),   y=[6..38)`)
//   - Drag-down grip:    `z1_layout::kHeaderGripRect`    (`x=[388..412), y=[40..42)`)
void stampHeaderBattery(epd::Canvas& cv, const xteink_hal::BatteryStatus& bat) {
  const auto& r = z1_layout::kHeaderBatteryRect;
  cv.fillRect(r.x0, r.y0, r.width(), r.height(), /*black=*/true);
  char bstr[16];
  if (bat.valid) {
    std::snprintf(bstr, sizeof(bstr), "%d%%%s", bat.percent, bat.charging ? "+" : "");
  } else {
    std::snprintf(bstr, sizeof(bstr), "--%%");
  }
  const int tw = epd::Canvas::textWidth(bstr, 2);
  const int textRight = r.x1 - 4;
  cv.drawTextRight(textRight, 15, bstr, 2, /*black=*/false);
  const int iconX = std::max<int>(r.x0 + 2, textRight - tw - 26);
  cv.drawBatteryIcon(iconX, 15, bat.valid ? bat.percent : -1, bat.charging, /*black=*/false);
}

void stampOfflineBadge(epd::Canvas& cv, uint32_t nowMs) {
  const auto& r = z1_layout::kHeaderOfflineRect;
  char badge[24];
  formatOfflineAgeBadge(nowMs, badge, sizeof(badge));
  cv.fillRect(r.x0, r.y0, r.width(), r.height(), /*black=*/false);
  cv.drawRect(r.x0, r.y0, r.width(), r.height(), 2, /*black=*/true);
  cv.drawTextCenteredClipped(r.cx(), 15, r.width() - 10, badge, 2, /*black=*/true);
}

void stampHeaderStatusPill(epd::Canvas& cv, const char* label) {
  const auto& r = z1_layout::kHeaderOfflineRect;
  cv.fillRect(r.x0, r.y0, r.width(), r.height(), /*black=*/false);
  cv.drawRect(r.x0, r.y0, r.width(), r.height(), 2, /*black=*/true);
  cv.drawTextCenteredClipped(r.cx(), 15, r.width() - 10, label ? label : "LOADING...", 2,
                             /*black=*/true);
}

void stampHeaderLoadingPill(epd::Canvas& cv) {
  stampHeaderStatusPill(cv, "LOADING...");
}

void invertFbRect(const z1_layout::Rect& r) {
  const int x0 = std::max<int>(0, r.x0 + 2);
  const int y0 = std::max<int>(0, r.y0 + 2);
  const int x1 = std::min<int>(epd::kWidth, r.x1 - 2);
  const int y1 = std::min<int>(epd::kHeight, r.y1 - 2);
  for (int y = y0; y < y1; ++y) {
    uint8_t* row = g_fb + y * epd::kWidthBytes;
    for (int x = x0; x < x1; ++x) {
      row[x >> 3] ^= static_cast<uint8_t>(0x80U >> (x & 7));
    }
  }
}

void paintImmediateTapFeedback(const z1_layout::Rect& rect, const char* pillLabel) {
  invertFbRect(rect);
  epd::Canvas cv(g_fb);
  stampHeaderStatusPill(cv, pillLabel);
  g_epd.display(g_fb, epd::RefreshMode::Fast, /*turnOff=*/false);
}

void populateTelemetryFromSnapshot(const config_store::SavedTelemetrySnapshot& s) {
  g_tel.machineConnected = (s.machineConnected != 0);
  g_tel.pct = std::min<int>(100, s.pct);
  g_tel.tcWait = (s.tcWait != 0);
  g_tel.tcHas = (s.tcHas != 0);
  g_tel.tcToolNum = s.tcToolNum;
  g_tel.feedOv = s.feedOv;
  g_tel.spindleOv = s.spindleOv;
  g_tel.elapsedSec = s.elapsedSec;
  g_tel.remainSec = s.remainSec;
  g_tel.tcEtaSec = s.tcEtaSec;
  g_tel.wposX = s.wposX;
  g_tel.wposY = s.wposY;
  g_tel.wposZ = s.wposZ;
  if (s.stockDiamMm >= 5.0f && s.stockDiamMm <= 500.0f) {
    g_tel.stockDiamMm = s.stockDiamMm;
  }
  std::snprintf(g_tel.state, sizeof(g_tel.state), "%.*s",
                static_cast<int>(sizeof(s.state) - 1), s.state);
  std::snprintf(g_tel.jobName, sizeof(g_tel.jobName), "%.*s",
                static_cast<int>(sizeof(s.jobName) - 1), s.jobName);
  std::snprintf(g_tel.activeToolName, sizeof(g_tel.activeToolName), "%.*s",
                static_cast<int>(sizeof(s.activeToolName) - 1), s.activeToolName);
  std::snprintf(g_tel.currentOp, sizeof(g_tel.currentOp), "%.*s",
                static_cast<int>(sizeof(s.currentOp) - 1), s.currentOp);
  std::snprintf(g_tel.tcName, sizeof(g_tel.tcName), "%.*s",
                static_cast<int>(sizeof(s.tcName) - 1), s.tcName);
}

config_store::SavedTelemetrySnapshot buildTelemetrySnapshot() {
  config_store::SavedTelemetrySnapshot s{};
  s.magic = config_store::kSnapMagic;
  s.version = config_store::kSnapVersion;
  s.viewIndex = g_prefs.viewIndex % kNumViews;
  s.showPos = g_prefs.showPreviewPos ? 1 : 0;
  s.machineConnected = g_tel.machineConnected ? 1 : 0;
  s.pct = static_cast<uint8_t>(std::max(0, std::min(100, g_tel.pct)));
  s.tcWait = g_tel.tcWait ? 1 : 0;
  s.tcHas = g_tel.tcHas ? 1 : 0;
  s.tcToolNum = static_cast<uint8_t>(std::max(0, std::min(255, g_tel.tcToolNum)));
  s.feedOv = static_cast<int16_t>(std::max(10, std::min(300, g_tel.feedOv)));
  s.spindleOv = static_cast<int16_t>(std::max(10, std::min(300, g_tel.spindleOv)));
  s.elapsedSec = g_tel.elapsedSec;
  s.remainSec = g_tel.remainSec;
  s.tcEtaSec = g_tel.tcEtaSec;
  s.wposX = g_tel.wposX;
  s.wposY = g_tel.wposY;
  s.wposZ = g_tel.wposZ;
  s.stockDiamMm = g_tel.stockDiamMm;
  std::snprintf(s.state, sizeof(s.state), "%s", g_tel.state);
  std::snprintf(s.jobName, sizeof(s.jobName), "%s", g_tel.jobName);
  std::snprintf(s.activeToolName, sizeof(s.activeToolName), "%s", g_tel.activeToolName);
  std::snprintf(s.currentOp, sizeof(s.currentOp), "%s", g_tel.currentOp);
  std::snprintf(s.tcName, sizeof(s.tcName), "%s", g_tel.tcName);
  return s;
}

void persistLastKnownState(bool forceSdSave) {
  if (!g_hasValidFrame || !g_fbBackupValid || !g_fbBackup) return;
  const uint32_t now = millis();
  if (!forceSdSave && g_lastCachePersistMs != 0 &&
      (now - g_lastCachePersistMs) < kCachePersistMinIntervalMs) {
    return;
  }
  config_store::Store::saveTelemetrySnapshot(buildTelemetrySnapshot());
  if (g_sdCacheDirty || g_lastCachePersistMs == 0) {
    if (g_store.saveFrameCacheToSd(g_fbBackup, epd::kBufferBytes, g_prefs.viewIndex % kNumViews,
                                   g_prefs.showPreviewPos)) {
      g_sdCacheDirty = false;
    }
  }
  g_lastCachePersistMs = now;
}

// ── Dual-Boot Return to CrossPoint Reader ────────────────────────────────────
void rebootToCrossPoint() {
  persistLastKnownState(/*forceSdSave=*/true);

  epd::Canvas cv(g_fb);
  cv.fillRect(100, 140, 600, 200, /*black=*/false);
  cv.drawRect(100, 140, 600, 200, 4, /*black=*/true);
  cv.fillRect(104, 144, 592, 46, /*black=*/true);
  cv.drawTextCentered(400, 158, "DUAL-BOOT FIRMWARE SWITCH", 2, /*black=*/false);

  const char* targetSlot = nullptr;
  const ota_boot::Status st = ota_boot::switchToOtherSlot(&targetSlot);
  if (st == ota_boot::Status::OK) {
    char msg[64];
    std::snprintf(msg, sizeof(msg), "Booting CrossPoint Reader (%s)...",
                  targetSlot ? targetSlot : "other slot");
    cv.drawTextCenteredClipped(400, 218, 560, msg, 2, /*black=*/true);
    cv.drawTextCentered(400, 258, "Switching in ~2 seconds", 2, /*black=*/true);
    g_epd.display(g_fb, epd::RefreshMode::Half, /*turnOff=*/true);
    g_epd.deepSleep();
    WiFi.disconnect(true);
    delay(150);
    esp_restart();
  } else {
    cv.drawTextCentered(400, 214, "Cannot switch OTA slot:", 2, /*black=*/true);
    cv.drawTextCenteredClipped(400, 248, 560, ota_boot::statusMessage(st), 2, /*black=*/true);
    cv.drawTextCenteredClipped(400, 290, 560, "Flash CrossPoint to the other slot first.", 2,
                               /*black=*/true);
    g_epd.display(g_fb, epd::RefreshMode::Half, /*turnOff=*/true);
    delay(2800);
    g_forceNextCleanRefresh = true;
  }
}

// ── Wi-Fi Connection Manager ─────────────────────────────────────────────────
bool ensureWifiConnected(uint32_t timeoutMs = 6000) {
  if (!g_cfg.hasWifi()) return false;
  if (g_hal.pollPowerHoldNow()) {
    g_powerHoldAbortedNet = true;
    return false;
  }
  if (WiFi.status() == WL_CONNECTED) return true;

  const uint32_t now = millis();
  if (g_lastWifiAttemptMs != 0 && (now - g_lastWifiAttemptMs) < 3500) {
    return false;
  }
  g_lastWifiAttemptMs = now;

  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);  // Stay awake during initial connect handshake
  WiFi.begin(g_cfg.ssid.c_str(), g_cfg.password.c_str());

  const uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - t0) < timeoutMs) {
    if (g_hal.pollPowerHoldNow()) {
      g_powerHoldAbortedNet = true;
      return false;
    }
    delay(25);
  }
  const bool ok = (WiFi.status() == WL_CONNECTED);
  if (ok) {
    WiFi.setSleep(true);  // Re-enable light sleep while idle between polls
  }
  return ok;
}

// ── Setup / First-Boot Onboarding Guide ──────────────────────────────────────
void renderSetupGuideScreen() {
  epd::Canvas cv(g_fb);
  cv.clear(true);

  // Header
  cv.fillRect(0, 0, 800, 52, /*black=*/true);
  cv.drawText(18, 18, "MAKERA Z1 MONITOR - SETUP", 2, /*black=*/false, 660);
  const auto bat = g_hal.readBattery();
  if (bat.valid) {
    char bstr[24];
    std::snprintf(bstr, sizeof(bstr), "%d%%%s", bat.percent, bat.charging ? "+" : "");
    cv.drawTextRight(782, 18, bstr, 2, /*black=*/false);
  }

  // Diagnostics summary box (`x=20..780`, inner width `728 px`)
  cv.drawRect(20, 66, 760, 88, 2, true);
  char line1[96];
  std::snprintf(line1, sizeof(line1), "Device: %s | Panel: %s | Slot: %s",
                ota_boot::kBoardShortName, g_epd.controllerName(), ota_boot::runningSlotLabel());
  cv.drawText(36, 80, line1, 2, true, 728);

  char line2[96];
  std::snprintf(line2, sizeof(line2), "SD: %s | Config: %s | Wi-Fi: %s",
                g_cfg.sdMounted ? "OK" : "NONE", g_cfg.configFileFound ? "FOUND" : "MISSING",
                g_cfg.hasWifi() ? g_cfg.wifiSource.c_str() : "MISSING");
  cv.drawText(36, 114, line2, 2, true, 728);

  // Instructions
  cv.drawText(24, 172, "Create /z1_monitor.json on the MicroSD card root:", 2, true, 752);
  cv.fillDitherRect(24, 202, 752, 152, 1);
  cv.fillRect(28, 206, 744, 144, false);
  cv.drawRect(24, 202, 752, 152, 2, true);

  if (g_cfg.hasWifi()) {
    char okWifi[96];
    std::snprintf(okWifi, sizeof(okWifi), "// Wi-Fi \"%s\" imported (%s)", g_cfg.ssid.c_str(),
                  g_cfg.wifiSource.c_str());
    cv.drawText(44, 220, okWifi, 2, true, 712);
    cv.drawText(44, 252, "{", 2, true, 712);
    cv.drawText(44, 280, "  \"host\": \"192.168.1.100\",", 2, true, 712);
    cv.drawText(44, 308, "  \"port\": 8421", 2, true, 712);
    cv.drawText(44, 332, "}", 2, true, 712);
  } else {
    cv.drawText(44, 218, "{", 2, true, 712);
    cv.drawText(44, 244, "  \"host\": \"192.168.1.100\",", 2, true, 712);
    cv.drawText(44, 270, "  \"port\": 8421,", 2, true, 712);
    cv.drawText(44, 296, "  \"ssid\": \"YourWorkshopWiFi\",", 2, true, 712);
    cv.drawText(44, 322, "  \"password\": \"YourWiFiPassword\"", 2, true, 712);
    cv.drawText(44, 338, "}", 1, true, 712);
  }

  cv.drawText(24, 368, "Tip: Tap WEB CONFIG to set up wirelessly from your phone.", 2, true,
              752);

  cv.drawButton(24, 404, 240, 58, "WEB CONFIG", 2, true);
  cv.drawButton(280, 404, 240, 58, "RELOAD SD", 2, false);
  cv.drawButton(536, 404, 240, 58, "CROSSPOINT", 2, false);

  g_epd.display(g_fb, epd::RefreshMode::Full, /*turnOff=*/true);
}

// ── On-Demand Wireless Web Configuration E-Ink Screen ────────────────────────
void renderWebConfigScreen(bool fullRefresh = false, const char* statusOverride = nullptr) {
  epd::Canvas cv(g_fb);
  cv.clear(true);

  const auto bat = g_hal.readBattery();
  const bool isAp = g_webCfg.isApMode();

  // Title bar (`y=[0..44)`): Title + Mode Tag + Live Local Battery %
  cv.fillRect(0, 0, 800, 44, /*black=*/true);
  cv.drawText(18, 15, "WEB CONFIG MODE", 2, /*black=*/false, 420);
  cv.drawTextCentered(560, 15, isAp ? "[AP MODE]" : "[LAN MODE]", 2, /*black=*/false);
  stampHeaderBattery(cv, bat);

  // Main Connection Info Card (`x=[24..776), y=[58..326)`, 752x268 px)
  cv.drawRect(24, 58, 752, 268, 3, /*black=*/true);

  if (!isAp) {
    cv.drawText(44, 74, "CONNECTED TO WORKSHOP WI-FI", 2, true, 712);
    cv.drawText(44, 108, "1. Open this URL in your phone or PC browser:", 2, true, 712);

    cv.fillRect(44, 138, 712, 54, /*black=*/true);
    cv.drawTextCenteredClipped(400, 153, 690, g_webCfg.url().c_str(), 3, /*black=*/false);

    cv.drawText(44, 210, "2. Enter this one-time Access PIN to save:", 2, true, 712);

    // Left PIN box
    cv.drawRect(44, 240, 344, 68, 3, /*black=*/true);
    char pinStr[32];
    std::snprintf(pinStr, sizeof(pinStr), "PIN: %s", g_webCfg.sessionPin().c_str());
    cv.drawTextCentered(216, 262, pinStr, 3, true);

    // Right current network summary
    char wifiInfo[72];
    std::snprintf(wifiInfo, sizeof(wifiInfo), "Wi-Fi: %s",
                  g_cfg.ssid.empty() ? "--" : g_cfg.ssid.c_str());
    cv.drawText(406, 248, wifiInfo, 2, true, 350);

    char srvInfo[72];
    if (g_cfg.hasHost()) {
      std::snprintf(srvInfo, sizeof(srvInfo), "Z1: %s:%u", g_cfg.host.c_str(), g_cfg.port);
    } else {
      std::snprintf(srvInfo, sizeof(srvInfo), "Z1: Not configured");
    }
    cv.drawText(406, 280, srvInfo, 2, true, 350);
  } else {
    cv.drawText(44, 74, "STANDALONE SETUP HOTSPOT (WPA2)", 2, true, 712);
    cv.drawText(44, 106, "1. Join this Wi-Fi network from your phone or PC:", 2, true, 712);

    // Left SSID box
    cv.drawRect(44, 136, 350, 72, 2, /*black=*/true);
    cv.drawText(58, 146, "WI-FI NETWORK (SSID)", 1, true, 322);
    cv.drawText(58, 170, g_webCfg.apSsid(), 2, true, 322);

    // Right WPA2 Password box
    cv.drawRect(406, 136, 350, 72, 3, /*black=*/true);
    cv.drawText(420, 146, "WPA2 PASSWORD", 1, true, 322);
    cv.drawTextCentered(581, 168, g_webCfg.apPassword().c_str(), 3, true);

    cv.drawText(44, 224, "2. Open this address in your browser:", 2, true, 712);
    cv.fillRect(44, 252, 712, 56, /*black=*/true);
    cv.drawTextCenteredClipped(400, 268, 690, g_webCfg.url().c_str(), 3, /*black=*/false);
  }

  // Status & Auto-Exit Countdown Bar (`x=[24..776), y=[338..388)`, 752x50 px)
  cv.drawRect(24, 338, 752, 50, 2, /*black=*/true);
  const char* stText = statusOverride ? statusOverride : g_webCfg.statusLine().c_str();
  char stBuf[96];
  std::snprintf(stBuf, sizeof(stBuf), "Status: %s", (stText && stText[0]) ? stText : "Waiting...");
  cv.drawText(40, 355, stBuf, 2, true, 540);

  const uint32_t remSec = g_webCfg.remainingSeconds();
  char toBuf[28];
  if (remSec >= 60) {
    std::snprintf(toBuf, sizeof(toBuf), "Auto-exit: %um", static_cast<unsigned>((remSec + 59) / 60));
  } else {
    std::snprintf(toBuf, sizeof(toBuf), "Auto-exit: %us", static_cast<unsigned>(remSec));
  }
  cv.drawTextRight(760, 355, toBuf, 2, true);

  // Two Bottom Touch Buttons (`y=[404..462)`, 58 px tall)
  const char* leftLabel = !isAp ? "SWITCH TO AP"
                                : (g_cfg.hasWifi() ? "TRY LAN WIFI" : "AP SETUP MODE");
  cv.drawButton(24, 404, 364, 58, leftLabel, 2, /*inverted=*/false);
  cv.drawButton(412, 404, 364, 58, "EXIT CONFIG", 2, /*inverted=*/true);

  if (!g_hal.hasTouchscreen()) {
    if (g_webCfgCursor == 0) {
      cv.drawRect(20, 400, 372, 66, 2, /*black=*/true);
    } else {
      cv.drawRect(408, 400, 372, 66, 2, /*black=*/true);
    }
  }

  g_epd.display(g_fb, fullRefresh ? epd::RefreshMode::Full : epd::RefreshMode::Half,
                /*turnOff=*/true);
}

void enterWebConfigMode();
void exitWebConfigMode();

// ── Local Fallback Renderer (All 7 Views + Cold-Boot Connecting Card) ────────
// Top bar (`y = [0..44)`) synchronized 100% with `z1_monitor/displays/xteink_eink.py`:
//   - Left (`x=14`): Status (`RUN`, `TOOL CHANGE`, `IDLE`, `HOLD`, `OFFLINE`)
//   - Center (`min_x=max(leftEnd+16, 174)`, `max_x=fdIconX-16`): extension-free `jobName`
//   - Right overrides: Feed `%` right-aligned at `x=613`, Speed `%` right-aligned at `x=694`
//   - Far-right battery rect: `x=[706..794), y=[4..40)`
//   - Drag-down grip bar: `x=[388..412), y=[40..42)`
void drawSharedHeader(epd::Canvas& cv, const xteink_hal::BatteryStatus& bat) {
  const auto& hdr = z1_layout::kHeaderRect;
  cv.fillRect(hdr.x0, hdr.y0, hdr.width(), hdr.height(), /*black=*/true);

  char statusBuf[28];
  formatTopBarStatus(statusBuf, sizeof(statusBuf));
  cv.drawText(14, 15, statusBuf, 2, /*black=*/false, 150);
  const int leftEnd = 14 + std::min(150, epd::Canvas::textWidth(statusBuf, 2));

  char spStr[16], fdStr[16];
  std::snprintf(spStr, sizeof(spStr), "%d%%", g_tel.spindleOv);
  std::snprintf(fdStr, sizeof(fdStr), "%d%%", g_tel.feedOv);

  const int spTextW = epd::Canvas::textWidth(spStr, 2);
  const int spTextX = 694 - spTextW;
  const int spIconX = spTextX - 20;
  cv.drawSpeedSpindleIcon(spIconX, 14, /*black=*/false);
  cv.drawText(spTextX, 15, spStr, 2, /*black=*/false);

  const int fdTextW = epd::Canvas::textWidth(fdStr, 2);
  const int fdTextX = 613 - fdTextW;
  const int fdIconX = fdTextX - 20;
  cv.drawFeedMoveIcon(fdIconX, 14, /*black=*/false);
  cv.drawText(fdTextX, 15, fdStr, 2, /*black=*/false);

  char jobBuf[56];
  std::snprintf(jobBuf, sizeof(jobBuf), "%s",
                (g_tel.jobName[0] && strcasecmp(g_tel.jobName, "No active job") != 0)
                    ? g_tel.jobName
                    : "No Job");
  stripGcodeExtension(jobBuf);

  const int minCenterX = std::max(leftEnd + 16, 174);
  const int maxCenterX = fdIconX - 16;
  const int availW = maxCenterX - minCenterX;
  if (availW >= 48) {
    const int jobW = epd::Canvas::textWidth(jobBuf, 2);
    if (jobW <= availW) {
      int tx = 400 - jobW / 2;
      tx = std::max(minCenterX, std::min(maxCenterX - jobW, tx));
      cv.drawText(tx, 15, jobBuf, 2, /*black=*/false, availW);
    } else {
      cv.drawText(minCenterX, 15, jobBuf, 2, /*black=*/false, availW);
    }
  }

  // Subtle drag-down cue bar for Header Quick-Settings Dropdown
  const auto& grip = z1_layout::kHeaderGripRect;
  cv.fillRect(grip.x0, grip.y0, grip.width(), grip.height(), /*black=*/false);

  stampHeaderBattery(cv, bat);
}

void renderLocalViewOverview(epd::Canvas& cv) {
  char cleanOp[64];
  sanitizeOpName(g_tel.currentOp, cleanOp, sizeof(cleanOp));

  const bool tcUrgent = g_tel.tcWait;
  cv.fillRect(18, 52, 764, 130, tcUrgent);
  cv.drawRect(18, 52, 764, 130, 3, true);
  cv.drawVLine(330, 62, 110, !tcUrgent);

  if (tcUrgent) {
    cv.drawText(34, 66, "TOOL CHANGE", 2, false, 286);
    cv.drawText(34, 96, "SWAP NOW", 4, false, 286);
    cv.drawText(34, 154, "TAP BANNER TO ACK ALERT", 1, false, 286);

    char hdr[32];
    std::snprintf(hdr, sizeof(hdr), "INSERT T%d", std::max(1, g_tel.tcToolNum));
    cv.drawText(346, 64, hdr, 2, false, 420);
    cv.drawTextWrapped(346, 88, 420, g_tel.tcName[0] ? g_tel.tcName : "Next Tool", 2, 2, 18, false);
    cv.drawTextWrapped(346, 140, 420, cleanOp, 2, 1, 18, false);
  } else if (g_tel.tcHas) {
    char etaStr[24];
    formatDuration(g_tel.tcEtaSec, etaStr, sizeof(etaStr));
    cv.drawText(34, 66, "NEXT TOOL IN", 2, true, 286);
    cv.drawText(34, 98, etaStr, (std::strlen(etaStr) > 5) ? 4 : 5, true, 286);

    char nextHdr[32];
    std::snprintf(nextHdr, sizeof(nextHdr), "NEXT: T%d", std::max(1, g_tel.tcToolNum));
    cv.drawText(346, 62, nextHdr, 2, true, 420);
    cv.drawTextWrapped(346, 84, 420, g_tel.tcName[0] ? g_tel.tcName : "Upcoming Tool", 2, 2, 18,
                       true);
    cv.drawTextWrapped(346, 132, 420, cleanOp, 2, 2, 18, true);
  } else {
    char remHero[24];
    formatDuration(g_tel.remainSec, remHero, sizeof(remHero));
    cv.drawText(34, 66, "FINAL TOOL", 2, true, 286);
    cv.drawText(34, 98, remHero, (std::strlen(remHero) > 5) ? 4 : 5, true, 286);

    const char* fullTool = g_tel.activeToolName[0] ? g_tel.activeToolName : "Active Tool";
    cv.drawTextWrapped(346, 64, 420, fullTool, 2, 2, 20, true);
    cv.drawTextWrapped(346, 122, 420, cleanOp, 2, 2, 18, true);
  }

  char elapStr[24], remStr[24], pctStr[16];
  formatDuration(g_tel.elapsedSec, elapStr, sizeof(elapStr));
  formatDuration(g_tel.remainSec, remStr, sizeof(remStr));
  std::snprintf(pctStr, sizeof(pctStr), "%d%%", g_tel.pct);

  cv.drawRect(18, 188, 270, 48, 2, true);
  cv.drawText(30, 195, "ELAPSED", 1, true);
  cv.drawText(30, 209, elapStr, 3, true, 246);

  cv.drawRect(300, 188, 270, 48, 2, true);
  cv.drawText(312, 195, "REMAINING", 1, true);
  cv.drawText(312, 209, remStr, 3, true, 246);

  cv.drawRect(582, 188, 200, 48, 2, true);
  cv.drawText(594, 195, "PROGRESS", 1, true);
  cv.drawText(594, 209, pctStr, 3, true, 176);

  cv.drawProgressBar(18, 248, 764, 30, g_tel.pct);

  cv.drawHLine(18, 294, 764, true);
  const int rows = std::min(5, g_tel.opCount);
  for (int i = 0; i < rows; ++i) {
    const int ry = 300 + i * 26;
    const bool sel = (g_selectedOp == i);
    if (sel) cv.fillRect(18, ry, 764, 25, true);

    const auto& op = g_tel.ops[i];
    const bool isDone = (op.status == 2);
    const bool isActive = (op.status == 1);
    const bool fg = !sel;
    const bool grey = isDone && !sel;

    if (isActive) {
      cv.fillCircle(29, ry + 12, 4, fg);
    }

    char rowName[72];
    sanitizeOpName(op.name, rowName, sizeof(rowName));
    cv.drawText(42, ry + 6, op.tool, 2, fg, 54, grey);
    cv.drawText(102, ry + 6, rowName, 2, fg, isDone ? 668 : 558, grey);
    if (!isDone) {
      cv.drawTextRight(774, ry + 6, op.eta, 2, fg, false);
    }
  }
}

void renderLocalViewClock(epd::Canvas& cv) {
  const bool showTc = g_tel.tcWait || g_tel.tcHas;
  const int sec = g_tel.tcWait ? 0 : (showTc ? g_tel.tcEtaSec : g_tel.remainSec);

  const char* headline = g_tel.tcWait ? "PAUSED - TOOL CHANGE REQUIRED"
                         : showTc     ? "NEXT TOOL CHANGE COUNTDOWN"
                                      : "TOTAL JOB TIME REMAINING";
  cv.drawTextCenteredClipped(400, 58, 760, headline, 3, true);

  char giant[20];
  formatDuration(sec, giant, sizeof(giant));
  const int scale = (std::strlen(giant) > 5) ? 9 : 11;
  cv.drawTextCenteredClipped(400, 108, 760, giant, scale, true);

  cv.drawProgressBar(36, 248, 728, 26, g_tel.pct);

  cv.fillRect(24, 288, 752, 132, g_tel.tcWait);
  cv.drawRect(24, 288, 752, 132, 3, true);
  const bool fg = !g_tel.tcWait;

  if (showTc) {
    char tline[96];
    std::snprintf(tline, sizeof(tline), "T%d  %s", std::max(1, g_tel.tcToolNum),
                  g_tel.tcName[0] ? g_tel.tcName : "Upcoming Tool");
    cv.drawTextWrapped(44, 306, 712, tline, 2, 2, 20, fg);
  } else {
    const char* fullTool = g_tel.activeToolName[0] ? g_tel.activeToolName : g_tel.jobName;
    cv.drawTextWrapped(44, 306, 712, fullTool, 2, 2, 20, fg);
  }

  char elapStr[24], remStr[24], sub[96];
  formatDuration(g_tel.elapsedSec, elapStr, sizeof(elapStr));
  formatDuration(g_tel.remainSec, remStr, sizeof(remStr));
  std::snprintf(sub, sizeof(sub), "ELAPSED: %s  |  REMAINING: %s  |  %d%%", elapStr, remStr,
                g_tel.pct);
  cv.drawTextCenteredClipped(400, 384, 720, sub, 2, fg);
}

void renderLocalViewTools(epd::Canvas& cv) {
  cv.drawText(20, 54, "TOOLS IN ORDER OF USE", 2, true);
  cv.drawHLine(18, 76, 764, true);

  if (g_tel.toolCount <= 0) {
    cv.drawRect(24, 98, 752, 136, 2, true);
    const char* label = g_tel.activeToolName[0] ? g_tel.activeToolName : "No tool schedule loaded";
    cv.drawTextWrapped(44, 124, 712, label, 2, 2, 22, true);
    return;
  }

  const int rows = std::min(6, g_tel.toolCount);
  for (int i = 0; i < rows; ++i) {
    const int ry = 84 + i * 56;
    const auto& t = g_tel.tools[i];
    const bool isDone = (t.status == 2);
    const bool isActive = (t.status == 1);

    if (isActive) {
      cv.fillCircle(30, ry + 25, 5, true);
    }

    cv.drawText(46, ry + 18, t.tool, 2, true, 60, isDone);
    cv.drawTextWrapped(114, ry + 8, 548, t.name, 2, 2, 20, true, isDone);

    if (!isDone) {
      cv.drawTextRight(774, ry + 18, t.eta, 2, true, false);
    }
    if (i + 1 < rows) {
      cv.fillDitherRect(18, ry + 54, 764, 1, 2);
    }
  }
}

void renderLocalViewOps(epd::Canvas& cv) {
  char detailBuf[88];
  if (g_selectedOp >= 0 && g_selectedOp < g_tel.opCount) {
    const auto& selItem = g_tel.ops[g_selectedOp];
    char cleanSel[72];
    sanitizeOpName(selItem.name, cleanSel, sizeof(cleanSel));
    std::snprintf(detailBuf, sizeof(detailBuf), "%s  %s", selItem.tool, cleanSel);
  } else {
    sanitizeOpName(g_tel.currentOp, detailBuf, sizeof(detailBuf));
  }
  cv.drawText(20, 56, detailBuf, 2, true, 760);
  cv.drawHLine(18, 82, 764, true);

  if (g_tel.opCount <= 0) {
    cv.drawRect(24, 102, 752, 120, 2, true);
    cv.drawText(44, 152, "No operations loaded", 2, true);
    return;
  }

  const int rows = std::min(10, g_tel.opCount);
  for (int i = 0; i < rows; ++i) {
    const int ry = 86 + i * 34;
    const bool sel = (g_selectedOp == i);
    if (sel) {
      cv.fillRect(18, ry, 764, 32, true);
    }

    const auto& op = g_tel.ops[i];
    const bool isDone = (op.status == 2);
    const bool isActive = (op.status == 1);
    const bool fg = !sel;
    const bool grey = isDone && !sel;

    if (isActive) {
      cv.fillCircle(30, ry + 16, 4, fg);
    }

    char cleanName[72];
    sanitizeOpName(op.name, cleanName, sizeof(cleanName));
    cv.drawText(44, ry + 9, op.tool, 2, fg, 54, grey);
    cv.drawText(104, ry + 9, cleanName, 2, fg, isDone ? 666 : 556, grey);
    if (!isDone) {
      cv.drawTextRight(774, ry + 9, op.eta, 2, fg, false);
    }
  }
}

void renderLocalViewPreview(epd::Canvas& cv) {
  const int cx = 400;
  const int cy = 240;
  const int r = 174;

  cv.drawCircle(cx, cy, r, true);
  cv.drawCircle(cx, cy, r - 1, true);
  cv.drawCircle(cx, cy, (r * 90) / 100, true);

  cv.drawHLine(cx - r - 6, cy, 8, true);
  cv.drawHLine(cx + r - 1, cy, 8, true);
  cv.drawVLine(cx, cy - r - 6, 8, true);
  cv.drawVLine(cx, cy + r - 1, 8, true);

  if (g_prefs.showPreviewPos) {
    cv.drawHLine(cx - r + 8, cy, 2 * (r - 8), true);
    cv.drawVLine(cx, cy - r + 8, 2 * (r - 8), true);

    const float halfSpan = std::max(5.0f, g_tel.stockDiamMm * 0.5f);
    int tx = cx + static_cast<int>((g_tel.wposX / halfSpan) * r);
    int ty = cy - static_cast<int>((g_tel.wposY / halfSpan) * r);
    tx = std::max(cx - r + 6, std::min(cx + r - 6, tx));
    ty = std::max(cy - r + 6, std::min(cy + r - 6, ty));

    cv.fillRect(tx - 5, ty - 5, 11, 11, true);
    cv.drawHLine(tx - 16, ty, 33, true);
    cv.drawVLine(tx, ty - 16, 33, true);
  }

  // Top-right XY crosshair toggle pill from `z1_layout::kPreviewCrosshairRect`
  const auto& xh = z1_layout::kPreviewCrosshairRect;
  cv.drawButton(xh.x0, xh.y0, xh.width(), xh.height(),
                g_prefs.showPreviewPos ? "XY POS: ON" : "XY POS: OFF", 2,
                g_prefs.showPreviewPos);
}

void renderLocalViewCamera(epd::Canvas& cv) {
  const auto& vp = z1_layout::kCameraViewportRect;
  cv.drawRect(vp.x0, vp.y0, vp.width(), vp.height(), 2, true);
  cv.drawTextCenteredClipped(vp.cx(), vp.cy() - 22, vp.width() - 24, "CAMERA OFFLINE", 3, true);
  cv.drawTextCenteredClipped(vp.cx(), vp.cy() + 14, vp.width() - 24, "TAP REFRESH", 2, true);

  const auto& zm = z1_layout::kCameraZoomRect;
  cv.drawButton2Line(zm.x0, zm.y0, zm.width(), zm.height(), "ZOOM",
                     g_prefs.camZoom ? "2X WORK" : "1X FULL", g_prefs.camZoom);

  const auto& gl = z1_layout::kCameraGlareRect;
  cv.drawButton2Line(gl.x0, gl.y0, gl.width(), gl.height(), "ANTI-GLARE",
                     g_prefs.camGlare ? "ON" : "OFF", g_prefs.camGlare);

  char modeShort[16], modeSub[24];
  formatCamPollShort(g_prefs.camPollSec, modeShort, sizeof(modeShort));
  if (g_prefs.camPollSec == 0) {
    std::snprintf(modeSub, sizeof(modeSub), "MANUAL");
  } else {
    std::snprintf(modeSub, sizeof(modeSub), "AUTO %s", modeShort);
  }
  const auto& md = z1_layout::kCameraModeRect;
  cv.drawButton2Line(md.x0, md.y0, md.width(), md.height(), "REFRESH", modeSub,
                     g_prefs.camPollSec > 0);

  const auto& rf = z1_layout::kCameraRefreshRect;
  cv.drawButton2Line(rf.x0, rf.y0, rf.width(), rf.height(), "REFRESH", "NOW", true);
}

static bool isXteinkStatePaused(const char* st, bool toolWait) {
  if (toolWait) return true;
  if (!st || !st[0]) return false;
  return (strcasecmp(st, "Hold") == 0) || (strcasecmp(st, "Pause") == 0) ||
         (strcasecmp(st, "Tool") == 0) || (strcasecmp(st, "Door") == 0) ||
         (strcasecmp(st, "Wait") == 0);
}

static const char* xteinkQuickMoveBlockReason() {
  if (!g_cfg.allowMachineActions) return "LOCKED";
  if (g_tel.jogOk) return nullptr;
  if (g_tel.jogReason[0] != '\0') return g_tel.jogReason;
  if (!g_tel.machineConnected) return "OFFLINE";
  if (strcasecmp(g_tel.state, "Alarm") == 0) return "UNLOCK FIRST";
  if (g_tel.rpm >= 10) return "SPINDLE ON";
  return "IDLE/HOLD ONLY";
}

// `CONTROL` tab right panel (`x=[408..786), y=[52..424)`) matches `xteink_eink.py` 100%:
//   Row 1: `(418, 98, 591, 162)` HOLD / RESUME (right half `599..772` intentionally open)
//   Row 2: `(418,174,486,238)` FEED -10% | `(494,174,696,238)` RESET 100% | `(704,174,772,238)` +10%
//   Row 3: `(418,250,486,314)` SPEED -10% | `(494,250,696,314)` RESET 100% | `(704,250,772,314)` +10%
//   Row 4: `(418..772, 326..414)` intentionally open whitespace
void renderLocalViewControl(epd::Canvas& cv) {
  cv.drawRect(18, 52, 374, 372, 2, true);
  cv.fillRect(18, 52, 374, 36, true);
  cv.drawText(34, 63, "LIVE WORK COORDINATES", 2, false, 342);

  char xStr[32], yStr[32], zStr[32];
  std::snprintf(xStr, sizeof(xStr), "X: %+8.3f mm", g_tel.wposX);
  std::snprintf(yStr, sizeof(yStr), "Y: %+8.3f mm", g_tel.wposY);
  std::snprintf(zStr, sizeof(zStr), "Z: %+8.3f mm", g_tel.wposZ);
  cv.drawText(34, 112, xStr, 3, true, 342);
  cv.drawText(34, 158, yStr, 3, true, 342);
  cv.drawText(34, 204, zStr, 3, true, 342);

  cv.drawHLine(34, 254, 342, true);

  char elapStr[24], remStr[24], doneLine[48], remLine[48];
  formatDuration(g_tel.elapsedSec, elapStr, sizeof(elapStr));
  formatDuration(g_tel.remainSec, remStr, sizeof(remStr));
  std::snprintf(doneLine, sizeof(doneLine), "DONE: %d%% (%s)", g_tel.pct, elapStr);
  std::snprintf(remLine, sizeof(remLine), "REMAINING: %s", remStr);

  cv.drawText(34, 276, doneLine, 2, true, 340);
  cv.drawText(34, 314, remLine, 2, true, 340);

  const char* toolLine = g_tel.activeToolName[0] ? g_tel.activeToolName : g_tel.currentOp;
  cv.drawTextWrapped(34, 352, 340, toolLine, 2, 2, 20, true);

  // Right panel: CNC-only Machine Controls (matches `xteink_eink.py` pixel-for-pixel)
  cv.drawRect(408, 52, 378, 372, 2, true);
  cv.fillRect(408, 52, 378, 36, true);
  cv.drawText(422, 63, "MACHINE CONTROLS", 2, false, 350);

  const bool isHeld = isXteinkStatePaused(g_tel.state, g_tel.tcWait);
  const char* holdSub =
      g_cfg.allowMachineActions ? (isHeld ? "CONTINUE CUT" : "PAUSE FEED") : "LOCKED";
  char feedLbl[24];
  std::snprintf(feedLbl, sizeof(feedLbl), "FEED %d%%", g_tel.feedOv);
  char spdLbl[24];
  std::snprintf(spdLbl, sizeof(spdLbl), "SPEED %d%%", g_tel.spindleOv);

  for (size_t i = 0; i < z1_layout::kControlButtonCount; ++i) {
    const auto& btn = z1_layout::kControlButtons[i];
    const auto& r = btn.rect;
    switch (btn.actionId) {
      case z1_layout::ControlActionId::HoldResume:
        cv.drawButton2Line(r.x0, r.y0, r.width(), r.height(), isHeld ? "RESUME" : "HOLD", holdSub,
                           isHeld);
        break;
      case z1_layout::ControlActionId::Abort: {
        const bool armed = (!g_prefs.abortHoldMode && g_abortArmed &&
                            static_cast<int32_t>(millis() - g_abortArmedUntilMs) < 0);
        const char* abMain = armed ? "CONFIRM?" : "ABORT";
        const char* abSub = !g_cfg.allowMachineActions
                                ? "LOCKED"
                                : (armed ? "TAP AGAIN" : (g_prefs.abortHoldMode ? "HOLD 1.5s" : "2X TAP"));
        cv.drawButton2Line(r.x0, r.y0, r.width(), r.height(), abMain, abSub, armed);
        break;
      }
      case z1_layout::ControlActionId::FeedReset:
        cv.drawButton2Line(r.x0, r.y0, r.width(), r.height(), feedLbl, btn.sublabel, false);
        break;
      case z1_layout::ControlActionId::SpeedReset:
        cv.drawButton2Line(r.x0, r.y0, r.width(), r.height(), spdLbl, btn.sublabel, false);
        break;
      case z1_layout::ControlActionId::JogMode: {
        const char* qmReason = xteinkQuickMoveBlockReason();
        if (qmReason != nullptr) {
          cv.drawButtonDisabled(r.x0, r.y0, r.width(), r.height(), "QUICK MOVE", qmReason);
        } else {
          cv.drawButton(r.x0, r.y0, r.width(), r.height(), "QUICK MOVE", 2, false);
        }
        break;
      }
      case z1_layout::ControlActionId::Unlock:
        cv.drawButton2Line(r.x0, r.y0, r.width(), r.height(), btn.label, btn.sublabel,
                           strcasecmp(g_tel.state, "Alarm") == 0);
        break;
      default:
        cv.drawButton(r.x0, r.y0, r.width(), r.height(), btn.label, 2, false);
        break;
    }
  }
}

void renderLocalFallbackFrame(const xteink_hal::BatteryStatus& bat) {
  epd::Canvas cv(g_fb);
  cv.clear(true);
  drawSharedHeader(cv, bat);

  const uint8_t view = g_prefs.viewIndex % kNumViews;
  if (!g_tel.serverOnline && !g_hasEverConnected && view != 6) {
    cv.drawRect(40, 96, 720, 280, 3, true);
    cv.drawTextCenteredClipped(400, 134, 688, "WAITING FOR Z1 MONITOR...", 3, true);
    char hostLine[96];
    std::snprintf(hostLine, sizeof(hostLine), "Target: http://%s:%u", g_cfg.host.c_str(),
                  g_cfg.port);
    cv.drawTextCenteredClipped(400, 194, 688, hostLine, 2, true);
    char wifiLine[96];
    if (WiFi.status() == WL_CONNECTED) {
      std::snprintf(wifiLine, sizeof(wifiLine), "Wi-Fi: %s (%s)", g_cfg.ssid.c_str(),
                    WiFi.localIP().toString().c_str());
    } else {
      std::snprintf(wifiLine, sizeof(wifiLine), "Connecting Wi-Fi: %s ...", g_cfg.ssid.c_str());
    }
    cv.drawTextCenteredClipped(400, 236, 688, wifiLine, 2, true);
    cv.drawTextCenteredClipped(400, 294, 688,
                               "Start Z1 Monitor on your PC or tap CONTROL below.", 2, true);
  } else {
    switch (view) {
      case 0:
        renderLocalViewOverview(cv);
        break;
      case 1:
        renderLocalViewClock(cv);
        break;
      case 2:
        renderLocalViewTools(cv);
        break;
      case 3:
        renderLocalViewOps(cv);
        break;
      case 4:
        renderLocalViewPreview(cv);
        break;
      case 5:
        renderLocalViewCamera(cv);
        break;
      default:
        renderLocalViewControl(cv);
        break;
    }
  }

  cv.drawBottomTabBar(static_cast<int>(view));
}

// ── CrossPoint-Style Header Drag-Down Device Quick-Settings Dropdown ─────────
// Single-page local sheet (`x=[56..744), y=[46..472)`, 688x426 px) with
// [FIXED | DYN] poll mode + [-] [value] [+] steppers for Poll, Screen Refresh,
// Light-Off, and Idle Sleep, keeping the top header + live Battery % visible.
void drawHeaderDropdown(epd::Canvas& cv) {
  // Subtle drop shadow + clean white sheet
  cv.fillDitherRect(62, 52, 688, 426, 2);
  cv.fillRect(56, 46, 688, 426, /*black=*/false);
  cv.drawRect(56, 46, 688, 426, 3, /*black=*/true);

  // Dropdown Header Row (`y=49..90`, 41 px tall)
  cv.fillRect(59, 49, 682, 41, /*black=*/true);
  char setTitle[48];
  if (g_tel.fwMismatch && g_tel.expectedFw[0] != '\0') {
    std::snprintf(setTitle, sizeof(setTitle), "FW UPDATE -> v%s", g_tel.expectedFw);
  } else {
    std::snprintf(setTitle, sizeof(setTitle), "DEVICE SETTINGS v%s", kFirmwareVersion);
  }
  cv.drawText(74, 62, setTitle, 2, /*black=*/false, 430);

  // Header Right Action Buttons: Theme (DARK/LIGHT) | Refresh (Live Poll) | Close (X)
  if (g_prefs.darkMode) {
    cv.fillRect(520, 53, 120, 33, /*black=*/false);
    cv.drawMoonIcon(530, 61, /*black=*/true);
    cv.drawText(554, 63, "DARK", 2, /*black=*/true);
  } else {
    cv.drawRect(520, 53, 120, 33, 2, /*black=*/false);
    cv.drawSunIcon(530, 61, /*black=*/false);
    cv.drawText(554, 63, "LIGHT", 2, /*black=*/false);
  }

  cv.drawRect(648, 53, 40, 33, 2, /*black=*/false);
  cv.drawRefreshIcon(660, 61, /*black=*/false);

  cv.drawRect(696, 53, 40, 33, 2, /*black=*/false);
  cv.drawCloseIcon(708, 61, /*black=*/false);

  // Row 0 (`y=98..136`): Frontlight Brightness (ON/OFF + '-' + slider + '+' + '%')
  cv.drawText(74, 110, "LIGHT", 2, true, 124);
  if (g_hal.hasFrontlight()) {
    cv.drawButton(206, 98, 66, 38, g_prefs.frontlightOn ? "ON" : "OFF", 2, g_prefs.frontlightOn);
    cv.drawButton(278, 98, 42, 38, "-", 2, false);
    cv.drawSlider(326, 98, 272, 38, g_prefs.frontlightPct, g_prefs.frontlightOn);
    cv.drawButton(604, 98, 42, 38, "+", 2, false);
    char pctStr[12];
    std::snprintf(pctStr, sizeof(pctStr), "%u%%", g_prefs.frontlightPct);
    cv.drawTextRight(726, 110, pctStr, 2, true, /*grey=*/!g_prefs.frontlightOn);
  } else {
    cv.drawRect(206, 98, 520, 38, 2, true);
    cv.drawTextCentered(466, 110, "NO FRONTLIGHT ON THIS MODEL", 2, true);
  }

  // Row 1 (`y=142..180`): Frontlight Warmth ('-' + slider + '+' + '%')
  cv.drawText(74, 154, "WARMTH", 2, true, 124);
  if (g_hal.hasFrontlight()) {
    cv.drawButton(206, 142, 42, 38, "-", 2, false);
    cv.drawSlider(254, 142, 344, 38, g_prefs.warmthPct, true);
    cv.drawButton(604, 142, 42, 38, "+", 2, false);
    char warmStr[12];
    std::snprintf(warmStr, sizeof(warmStr), "%u%%", g_prefs.warmthPct);
    cv.drawTextRight(726, 154, warmStr, 2, true);
  } else {
    cv.drawRect(206, 142, 520, 38, 2, true);
    cv.drawTextCentered(466, 154, "N/A ON THIS MODEL", 2, true);
  }

  cv.fillDitherRect(74, 186, 652, 2, 2);

  // Row 2 (`y=194..234`): Poll Mode (`FIXED` | `DYN`) + Stepper (`-` | value | `+`)
  cv.drawText(74, 207, "POLL", 2, true, 124);
  cv.drawButton(206, 194, 92, 40, "FIXED", 2, !g_prefs.pollDynamic);
  cv.drawButton(304, 194, 78, 40, "DYN", 2, g_prefs.pollDynamic);
  cv.drawButton(396, 194, 48, 40, "-", 2, false);
  char pollValBuf[24];
  if (g_prefs.pollDynamic) {
    formatDynDiv(g_prefs.pollDynDiv, pollValBuf, sizeof(pollValBuf));
  } else {
    formatPollInterval(g_prefs.pollMs, pollValBuf, sizeof(pollValBuf));
  }
  cv.drawRect(450, 194, 222, 40, 2, true);
  cv.drawTextCenteredClipped(561, 207, 210, pollValBuf, 2, true);
  cv.drawButton(678, 194, 48, 40, "+", 2, false);

  // Row 3 (`y=242..282`): Local Screen Refresh (`-` | value | `+`) + Rotate (`0°` | `180°`)
  cv.drawText(74, 255, "REFRESH", 2, true, 124);
  cv.drawButton(206, 242, 48, 40, "-", 2, false);
  char scrBuf[16];
  formatScreenRefresh(g_prefs.screenRefreshSec, scrBuf, sizeof(scrBuf));
  cv.drawRect(260, 242, 168, 40, 2, true);
  cv.drawTextCenteredClipped(344, 255, 156, scrBuf, 2, true);
  cv.drawButton(434, 242, 48, 40, "+", 2, false);

  cv.drawButton(500, 242, 109, 40, "0\xB0", 2, g_prefs.orientation == 0);
  cv.drawButton(617, 242, 109, 40, "180\xB0", 2, g_prefs.orientation == 1);

  // Row 4 (`y=290..330`): Light Off Timeout (`-` | value | `+`)
  cv.drawText(74, 303, "LIGHT OFF", 2, true, 124);
  cv.drawButton(206, 290, 48, 40, "-", 2, false);
  char ltBuf[16];
  formatLightTimeout(g_prefs.lightTimeoutSec, ltBuf, sizeof(ltBuf));
  cv.drawRect(260, 290, 168, 40, 2, true);
  cv.drawTextCenteredClipped(344, 303, 156, ltBuf, 2, true);
  cv.drawButton(434, 290, 48, 40, "+", 2, false);
  cv.drawText(500, 303, "NO WAKE ON TICK", 1, true, 226);

  // Row 5 (`y=338..378`): Idle No-Job Sleep Timeout (`-` | value | `+`)
  cv.drawText(74, 351, "IDLE SLP", 2, true, 124);
  cv.drawButton(206, 338, 48, 40, "-", 2, false);
  char slpBuf[16];
  formatSleepTimeout(g_prefs.sleepTimeoutMin, slpBuf, sizeof(slpBuf));
  cv.drawRect(260, 338, 168, 40, 2, true);
  cv.drawTextCenteredClipped(344, 351, 156, slpBuf, 2, true);
  cv.drawButton(434, 338, 48, 40, "+", 2, false);
  cv.drawText(500, 351, "2 FAILS -> SLEEP", 1, true, 226);

  // Row 6 (`y=396..454`): Bottom Action Row (`WEB CONFIG` | `<-> CROSSPOINT`)
  cv.drawButton(74, 396, 320, 58, "WEB CONFIG", 2, false);
  cv.drawButton(406, 396, 320, 58, "<-> CROSSPOINT", 2, true);

  // Highlight selected cursor for physical-button models (X4C / X4)
  if (!g_hal.hasTouchscreen()) {
    const int c = std::max(0, std::min(10, g_modalCursor));
    if (c == 0) {
      cv.drawRect(517, 50, 126, 39, 2, /*black=*/false);
    } else if (c == 1) {
      cv.drawRect(645, 50, 46, 39, 2, /*black=*/false);
    } else if (c == 9) {
      cv.drawRect(70, 392, 328, 66, 2, /*black=*/true);
    } else if (c == 10) {
      cv.drawRect(402, 392, 328, 66, 2, /*black=*/true);
    } else {
      static constexpr int kRowY[7] = {98, 142, 194, 194, 242, 290, 338};
      static constexpr int kRowH[7] = {38, 38, 40, 40, 40, 40, 40};
      const int idx = c - 2;
      if (idx == 3) {
        cv.drawRect(393, 191, 336, 46, 2, /*black=*/true);
      } else {
        cv.fillRect(63, kRowY[idx] + 6, 6, kRowH[idx] - 12, true);
      }
    }
  }
}

// ── Modal Overlays & Always-Local Stamping ───────────────────────────────────
void drawOverlaysAndStamps(const xteink_hal::BatteryStatus& bat, bool gotBin) {
  (void)gotBin;
  epd::Canvas cv(g_fb);

  // 1. Always stamp live local battery % into the agreed top-right header rect
  stampHeaderBattery(cv, bat);

  // 2. During initial boot sync over a restored cached frame, show a subtle
  //    `SYNCING...` pill (NOT `OFFLINE`). Once disconnected after hysteresis,
  //    preserve the last good screen and stamp the compact `OFFLINE <age>` pill.
  if (g_bootSyncing && g_hasValidFrame) {
    stampHeaderStatusPill(cv, "SYNCING...");
  } else if (!g_tel.serverOnline && g_hasEverConnected) {
    stampOfflineBadge(cv, millis());
  }

  // 3. Status toast banner (`x=[120..680), y=[50..88)`)
  if (g_statusToast[0] && static_cast<int32_t>(millis() - g_statusToastUntilMs) < 0 &&
      g_modal != ModalMode::HeaderDropdown) {
    cv.fillRect(120, 50, 560, 38, true);
    cv.drawRect(120, 50, 560, 38, 2, false);
    cv.drawTextCenteredClipped(400, 62, 536, g_statusToast, 2, false);
  }

  // 4. Active modal overlay
  if (g_modal == ModalMode::HeaderDropdown) {
    drawHeaderDropdown(cv);
  } else if (g_modal == ModalMode::Actions) {
    cv.fillDitherRect(44, 52, 712, 372, 2);
    cv.fillRect(52, 60, 696, 356, false);
    cv.drawRect(52, 60, 696, 356, 3, true);
    cv.fillRect(55, 63, 690, 38, true);

    char hdr[80];
    std::snprintf(hdr, sizeof(hdr), "QUICK ACTIONS | %s (%s)", ota_boot::kBoardShortName,
                  g_epd.controllerName());
    cv.drawText(72, 75, hdr, 2, false, 660);

    const bool isHeld = isXteinkStatePaused(g_tel.state, g_tel.tcWait);
    char pollDur[20];
    formatActivePollSummary(pollDur, sizeof(pollDur));
    char lbl0[36], lbl1[36], lbl4[36];
    if (g_cfg.allowMachineActions) {
      std::snprintf(lbl0, sizeof(lbl0), isHeld ? "CNC: RESUME JOB" : "CNC: FEED HOLD");
    } else {
      std::snprintf(lbl0, sizeof(lbl0), "HOLD/RESUME (LOCKED)");
    }
    std::snprintf(lbl1, sizeof(lbl1), "POLL: %s", pollDur);
    std::snprintf(lbl4, sizeof(lbl4), "XY CROSSHAIR: %s", g_prefs.showPreviewPos ? "ON" : "OFF");

    const char* labels[6] = {
        lbl0,
        lbl1,
        "FULL CLEAN REFRESH",
        "DEVICE SETTINGS",
        lbl4,
        "BOOT CROSSPOINT",
    };

    for (int i = 0; i < 6; ++i) {
      const int col = i % 2;
      const int row = i / 2;
      const int bx = 76 + col * 332;
      const int by = 116 + row * 94;
      cv.drawButton(bx, by, 316, 76, labels[i], 2, g_modalCursor == i);
    }
  } else if (g_modal == ModalMode::ConfirmMachine) {
    cv.fillDitherRect(112, 112, 576, 256, 2);
    cv.fillRect(120, 120, 560, 240, false);
    cv.drawRect(120, 120, 560, 240, 4, true);
    cv.fillRect(124, 124, 552, 42, true);
    cv.drawTextCenteredClipped(400, 138, 536, "CONFIRM REMOTE CNC COMMAND", 2, false);

    const bool resume = (strcasecmp(g_pendingAction, "resume") == 0);
    cv.drawTextCenteredClipped(400, 192, 536,
                               resume ? "Send CYCLE RESUME (~) to Makera Z1?"
                                      : "Send immediate FEED HOLD (!) to Makera Z1?",
                               2, true);
    cv.drawTextCenteredClipped(400, 224, 536, "Verify spindle & work area clearance first!", 2,
                               true);

    cv.drawButton(152, 266, 230, 68, resume ? "SEND RESUME" : "SEND HOLD", 2, g_modalCursor == 0);
    cv.drawButton(418, 266, 230, 68, "CANCEL", 2, g_modalCursor == 1);
  } else if (g_modal == ModalMode::QuickMove) {
    cv.fillDitherRect(44, 52, 712, 372, 2);
    cv.fillRect(52, 60, 696, 356, false);
    cv.drawRect(52, 60, 696, 356, 3, true);
    cv.fillRect(55, 63, 690, 38, true);
    cv.drawText(72, 75, "QUICK MOVE | LIFTS Z FIRST", 2, false, 660);

    for (int i = 0; i < 4; ++i) {
      const int col = i % 2;
      const int row = i / 2;
      const int bx = 76 + col * 332;
      const int by = 118 + row * 104;
      cv.drawButton2Line(bx, by, 316, 86, kXteinkQuickMovePresets[i].label,
                         kXteinkQuickMovePresets[i].sublabel, g_modalCursor == i);
    }
    cv.drawButton(270, 336, 260, 62, "CANCEL", 2, g_modalCursor == 4);
  }
}

// ── Network Polling (`eink.bin` Streaming + `summary` JSON Fallback) ─────────
bool fetchBinaryEinkFrameOnce(const xteink_hal::BatteryStatus& bat,
                              uint8_t* dstBuf,
                              const char* viewOverride = nullptr,
                              bool* outConnectFailed = nullptr) {
  if (outConnectFailed) *outConnectFailed = false;
  if (g_hal.pollPowerHoldNow()) {
    g_powerHoldAbortedNet = true;
    return false;
  }

  const char* viewId =
      (viewOverride && viewOverride[0] != '\0')
          ? viewOverride
          : z1_layout::kTabs[g_prefs.viewIndex % kNumViews].id;
  char url[320];
  std::snprintf(
      url, sizeof(url),
      "http://%s:%u/api/monitor/eink.bin?view=%s&bat=%d&bat_mv=%u&chg=%d&sel_op=%d&show_pos=%d"
      "&cam_zoom=%d&cam_glare=%d&cam_poll=%u",
      g_cfg.host.c_str(), g_cfg.port, viewId,
      bat.valid ? bat.percent : -1, bat.millivolts, bat.charging ? 1 : 0, g_selectedOp,
      g_prefs.showPreviewPos ? 1 : 0, g_prefs.camZoom ? 1 : 0, g_prefs.camGlare ? 1 : 0,
      static_cast<unsigned>(g_prefs.camPollSec));

  WiFiClient client;
  client.setNoDelay(true);
  client.setTimeout(3500);

  HTTPClient http;
  http.useHTTP10(true);
  http.setReuse(false);
  http.setConnectTimeout(1800);
  http.setTimeout(4000);
  if (!http.begin(client, url)) {
    if (outConnectFailed) *outConnectFailed = true;
    return false;
  }
  http.addHeader("X-Z1-UI", "0");
  http.addHeader("X-Z1-FW-Version", kFirmwareVersion);
  http.addHeader("X-Z1-Device", ota_boot::kBoardSlug);

  const char* headerKeys[] = {
      "X-Z1-State", "X-Z1-Tool-Wait", "X-Z1-Jog-Ok", "X-Z1-Jog-Reason",
      "X-Z1-Expected-FW", "X-Z1-FW-Mismatch",
      "X-Z1-Op-Count", "X-Z1-Tool-Count",
      "X-Z1-Remain-Sec", "X-Z1-Tc-Eta-Sec", "X-Z1-Tc-Has",
      "X-Z1-Sp-Has", "X-Z1-Sp-Eta-Sec", "X-Z1-Sp-Wait", "X-Z1-Sp-Cur", "X-Z1-Sp-Cur-Ok",
      "X-Z1-Elapsed-Sec", "X-Z1-Job-Active", "X-Z1-Pct",
      "X-Z1-Sd-Transfer", "X-Z1-Job-Name",
  };
  http.collectHeaders(headerKeys, 21);

  const int code = http.GET();
  if (g_hal.pollPowerHoldNow()) {
    g_powerHoldAbortedNet = true;
    http.end();
    return false;
  }
  if (code != HTTP_CODE_OK) {
    if (outConnectFailed && code < 0) *outConnectFailed = true;
    http.end();
    return false;
  }

  const int contentLen = http.getSize();
  if (contentLen > 0 && static_cast<uint32_t>(contentLen) != epd::kBufferBytes) {
    http.end();
    return false;
  }

  WiFiClient* stream = http.getStreamPtr();
  if (!stream) {
    http.end();
    return false;
  }

  uint32_t totalRead = 0;
  const uint32_t t0 = millis();
  uint32_t lastDataMs = t0;
  while (totalRead < epd::kBufferBytes) {
    if (g_hal.pollPowerHoldNow()) {
      g_powerHoldAbortedNet = true;
      http.end();
      return false;
    }
    const uint32_t nowMs = millis();
    if ((nowMs - t0) >= 7500 || (nowMs - lastDataMs) >= 3000) {
      break;
    }
    const int avail = stream->available();
    if (avail > 0) {
      const size_t toRead =
          std::min<size_t>(static_cast<size_t>(avail), epd::kBufferBytes - totalRead);
      const size_t got = stream->readBytes(dstBuf + totalRead, toRead);
      if (got > 0) {
        totalRead += static_cast<uint32_t>(got);
        lastDataMs = millis();
      }
    } else if (!http.connected() && !stream->connected()) {
      if (stream->available() <= 0) break;
    } else {
      delay(2);
    }
  }

  if (totalRead == epd::kBufferBytes && !(viewOverride && viewOverride[0] != '\0')) {
    const String stHdr = http.header("X-Z1-State");
    if (stHdr.length() > 0) {
      std::snprintf(g_tel.state, sizeof(g_tel.state), "%s", stHdr.c_str());
      g_tel.machineConnected = (strcasecmp(g_tel.state, "Disconnected") != 0);
    }
    const String twHdr = http.header("X-Z1-Tool-Wait");
    if (twHdr.length() > 0) {
      g_tel.tcWait = (twHdr == "1" || twHdr.equalsIgnoreCase("true"));
    } else {
      g_tel.tcWait = (strcasecmp(g_tel.state, "Tool") == 0);
    }
    const String jogOkHdr = http.header("X-Z1-Jog-Ok");
    if (jogOkHdr.length() > 0) {
      g_tel.jogOk = (jogOkHdr == "1" || jogOkHdr.equalsIgnoreCase("true"));
    } else {
      g_tel.jogOk = g_tel.machineConnected &&
                    (strcasecmp(g_tel.state, "Idle") == 0 ||
                     strcasecmp(g_tel.state, "Hold") == 0 ||
                     strcasecmp(g_tel.state, "Pause") == 0);
    }
    const String jogReasonHdr = http.header("X-Z1-Jog-Reason");
    if (jogReasonHdr.length() > 0) {
      std::snprintf(g_tel.jogReason, sizeof(g_tel.jogReason), "%s", jogReasonHdr.c_str());
    } else if (g_tel.jogOk) {
      g_tel.jogReason[0] = '\0';
    } else if (!g_tel.machineConnected) {
      std::snprintf(g_tel.jogReason, sizeof(g_tel.jogReason), "OFFLINE");
    } else if (strcasecmp(g_tel.state, "Alarm") == 0) {
      std::snprintf(g_tel.jogReason, sizeof(g_tel.jogReason), "UNLOCK FIRST");
    } else {
      std::snprintf(g_tel.jogReason, sizeof(g_tel.jogReason), "IDLE/HOLD ONLY");
    }
    const String ocHdr = http.header("X-Z1-Op-Count");
    if (ocHdr.length() > 0) {
      g_tel.opCount = std::max<int>(0, static_cast<int>(ocHdr.toInt()));
    }
    const String tcHdr = http.header("X-Z1-Tool-Count");
    if (tcHdr.length() > 0) {
      g_tel.toolCount = std::max<int>(0, static_cast<int>(tcHdr.toInt()));
    }
    const String remHdr = http.header("X-Z1-Remain-Sec");
    if (remHdr.length() > 0) {
      const long rv = remHdr.toInt();
      g_tel.remainSec = (rv > 0) ? static_cast<int>(rv) : 0;
    }
    const String tcEtaHdr = http.header("X-Z1-Tc-Eta-Sec");
    if (tcEtaHdr.length() > 0) {
      const long tv = tcEtaHdr.toInt();
      g_tel.tcEtaSec = (tv > 0) ? static_cast<int>(tv) : 0;
    }
    const String tcHasHdr = http.header("X-Z1-Tc-Has");
    if (tcHasHdr.length() > 0) {
      g_tel.tcHas = (tcHasHdr == "1" || tcHasHdr.equalsIgnoreCase("true"));
    }
    const String spHasHdr = http.header("X-Z1-Sp-Has");
    g_tel.spHas = (spHasHdr == "1" || spHasHdr.equalsIgnoreCase("true"));
    const String spEtaHdr = http.header("X-Z1-Sp-Eta-Sec");
    if (spEtaHdr.length() > 0) {
      const long sv = spEtaHdr.toInt();
      g_tel.spEtaSec = (sv > 0) ? static_cast<int>(sv) : 0;
    } else {
      g_tel.spEtaSec = 0;
    }
    const String spWaitHdr = http.header("X-Z1-Sp-Wait");
    g_tel.spWait = (spWaitHdr == "1" || spWaitHdr.equalsIgnoreCase("true"));
    const String spCurHdr = http.header("X-Z1-Sp-Cur");
    g_tel.spCur = (spCurHdr == "1" || spCurHdr.equalsIgnoreCase("true"));
    const String spCurOkHdr = http.header("X-Z1-Sp-Cur-Ok");
    g_tel.spCurOk = (spCurOkHdr == "1" || spCurOkHdr.equalsIgnoreCase("true"));
    const String elapHdr = http.header("X-Z1-Elapsed-Sec");
    if (elapHdr.length() > 0) {
      g_tel.elapsedSec = std::max<int>(0, static_cast<int>(elapHdr.toInt()));
    }
    const String jaHdr = http.header("X-Z1-Job-Active");
    if (jaHdr.length() > 0) {
      g_tel.jobActive = (jaHdr == "1" || jaHdr.equalsIgnoreCase("true"));
    } else {
      g_tel.jobActive = g_tel.machineConnected && isMachineBusyState(g_tel.state);
    }
    const String pctHdr = http.header("X-Z1-Pct");
    if (pctHdr.length() > 0) {
      g_tel.pct = std::max<int>(0, std::min<int>(100, static_cast<int>(pctHdr.toInt())));
    }
    const String sdXferHdr = http.header("X-Z1-Sd-Transfer");
    if (sdXferHdr.length() > 0) {
      g_tel.sdTransfer = (sdXferHdr == "1" || sdXferHdr.equalsIgnoreCase("true"));
    }
    const String jobNameHdr = http.header("X-Z1-Job-Name");
    if (jobNameHdr.length() > 0) {
      std::snprintf(g_tel.jobName, sizeof(g_tel.jobName), "%s", jobNameHdr.c_str());
    }
    const String expFwHdr = http.header("X-Z1-Expected-FW");
    const String fwMisHdr = http.header("X-Z1-FW-Mismatch");
    if (expFwHdr.length() > 0) {
      std::snprintf(g_tel.expectedFw, sizeof(g_tel.expectedFw), "%s", expFwHdr.c_str());
    }
    g_tel.fwMismatch = (fwMisHdr == "1" || fwMisHdr.equalsIgnoreCase("true")) ||
                       (g_tel.expectedFw[0] != '\0' && strcmp(g_tel.expectedFw, kFirmwareVersion) != 0);
    if (g_tel.fwMismatch && !g_fwMismatchToasted) {
      g_fwMismatchToasted = true;
      char fwMsg[56];
      std::snprintf(fwMsg, sizeof(fwMsg), "FW UPDATE: v%s -> v%s", kFirmwareVersion,
                    g_tel.expectedFw[0] ? g_tel.expectedFw : "new");
      setToast(fwMsg, 5000);
    }
    g_lastTelemetrySyncMs = millis();
    g_syncTimeOffsetSec = 0;
  }

  http.end();
  return totalRead == epd::kBufferBytes;
}

bool fetchBinaryEinkFrame(const xteink_hal::BatteryStatus& bat, bool* outConnectFailed = nullptr) {
  if (outConnectFailed) *outConnectFailed = false;
  if (!ensureWifiConnected(4000)) {
    if (outConnectFailed) *outConnectFailed = true;
    return false;
  }
  WifiActiveGuard wifiGuard;

  // `g_fbBackup` always holds the last-known-good clean frame. Stream directly
  // into `g_fb` and ONLY update `g_fbBackup` once all 48,000 bytes succeed.
  // Skip immediate retry if TCP connect itself failed (offline server) so we
  // fail fast (<2s) and keep the power button responsive!
  for (int attempt = 0; attempt < 2; ++attempt) {
    bool connFailed = false;
    if (fetchBinaryEinkFrameOnce(bat, g_fb, nullptr, &connFailed)) {
      saveCleanBackupFromFb();
      g_sdCacheDirty = true;
      g_tel.serverOnline = true;
      g_hasEverConnected = true;
      g_lastConnectedMs = millis();
      g_consecNetFails = 0;
      g_lastFrameWasBin = true;
      return true;
    }
    if (g_powerHoldAbortedNet || connFailed) {
      if (outConnectFailed) *outConnectFailed = true;
      return false;
    }
    if (attempt == 0) delay(60);
  }
  return false;
}

bool fetchSleepEinkFrame(const xteink_hal::BatteryStatus& bat) {
  if (!g_cfg.isReadyToConnect()) return false;
  if (WiFi.status() != WL_CONNECTED) {
    // Tier-2 power saving may have turned Wi-Fi off between long polls; try a brief
    // reconnect (<=2.5s) to grab the CrossPoint sleep view without stalling.
    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);
    WiFi.begin(g_cfg.ssid.c_str(), g_cfg.password.c_str());
    const uint32_t t0 = millis();
    while (WiFi.status() != WL_CONNECTED && (millis() - t0) < 2500UL) {
      delay(25);
    }
    if (WiFi.status() != WL_CONNECTED) return false;
  }
  WifiActiveGuard wifiGuard;

  // Single fast attempt so entering sleep never stalls when server is offline.
  return fetchBinaryEinkFrameOnce(bat, g_fb, "sleep");
}

void parseSummaryScheduleArray(JsonArray arr, SummaryScheduleItem (&out)[10], int& outCount) {
  int idx = 0;
  for (JsonObject o : arr) {
    if (idx >= 10) break;
    if (o["t"].is<const char*>()) {
      std::snprintf(out[idx].tool, sizeof(out[idx].tool), "%s", o["t"].as<const char*>());
    } else {
      std::snprintf(out[idx].tool, sizeof(out[idx].tool), "T%d", o["t"] | (idx + 1));
    }
    const char* rawName = o["name"] | "Item";
    sanitizeOpName(rawName, out[idx].name, sizeof(out[idx].name));
    if (o["eta"].is<const char*>()) {
      std::snprintf(out[idx].eta, sizeof(out[idx].eta), "%s", o["eta"].as<const char*>());
    } else {
      const int eta = o["eta"] | 0;
      formatDuration(eta, out[idx].eta, sizeof(out[idx].eta));
    }
    if (o["st"].is<int>()) {
      out[idx].status = static_cast<uint8_t>(std::max(0, std::min(2, o["st"].as<int>())));
    } else {
      out[idx].status = o["done"] ? 2 : (o["active"] ? 1 : 0);
    }
    ++idx;
  }
  outCount = idx;
}

bool fetchSummaryJson() {
  if (!ensureWifiConnected(4000)) return false;
  WifiActiveGuard wifiGuard;

  char url[192];
  std::snprintf(url, sizeof(url), "http://%s:%u/api/monitor/summary", g_cfg.host.c_str(),
                g_cfg.port);

  WiFiClient client;
  client.setNoDelay(true);
  client.setTimeout(4000);

  HTTPClient http;
  http.useHTTP10(true);
  http.setReuse(false);
  http.setConnectTimeout(3000);
  http.setTimeout(4000);
  if (!http.begin(client, url)) return false;
  http.addHeader("X-Z1-UI", "0");
  http.addHeader("X-Z1-FW-Version", kFirmwareVersion);
  http.addHeader("X-Z1-Device", ota_boot::kBoardSlug);

  const int code = http.GET();
  if (code != HTTP_CODE_OK) {
    http.end();
    return false;
  }

  const String payload = http.getString();
  http.end();
  if (payload.length() == 0) return false;

  JsonDocument doc;
  const DeserializationError err = deserializeJson(doc, payload);
  if (err) return false;

  g_tel.serverOnline = true;
  g_hasEverConnected = true;
  g_lastConnectedMs = millis();
  g_consecNetFails = 0;
  g_lastFrameWasBin = false;

  g_tel.machineConnected = doc["m"] | false;
  std::snprintf(g_tel.state, sizeof(g_tel.state), "%s", doc["st"] | "Disconnected");
  g_tel.rpm = doc["rpm"] | 0;
  if (doc["jog_ok"].is<bool>()) {
    g_tel.jogOk = doc["jog_ok"].as<bool>();
  } else {
    g_tel.jogOk = g_tel.machineConnected && g_tel.rpm < 10 &&
                  (strcasecmp(g_tel.state, "Idle") == 0 ||
                   strcasecmp(g_tel.state, "Hold") == 0 ||
                   strcasecmp(g_tel.state, "Pause") == 0);
  }
  if (g_tel.jogOk) {
    g_tel.jogReason[0] = '\0';
  } else if (!g_tel.machineConnected) {
    std::snprintf(g_tel.jogReason, sizeof(g_tel.jogReason), "OFFLINE");
  } else if (strcasecmp(g_tel.state, "Alarm") == 0) {
    std::snprintf(g_tel.jogReason, sizeof(g_tel.jogReason), "UNLOCK FIRST");
  } else if (g_tel.rpm >= 10) {
    std::snprintf(g_tel.jogReason, sizeof(g_tel.jogReason), "SPINDLE ON");
  } else {
    std::snprintf(g_tel.jogReason, sizeof(g_tel.jogReason), "IDLE/HOLD ONLY");
  }
  if (doc["fw"].is<const char*>()) {
    std::snprintf(g_tel.expectedFw, sizeof(g_tel.expectedFw), "%s", doc["fw"].as<const char*>());
    g_tel.fwMismatch = (g_tel.expectedFw[0] != '\0' && strcmp(g_tel.expectedFw, kFirmwareVersion) != 0);
    if (g_tel.fwMismatch && !g_fwMismatchToasted) {
      g_fwMismatchToasted = true;
      char fwMsg[56];
      std::snprintf(fwMsg, sizeof(fwMsg), "FW UPDATE: v%s -> v%s", kFirmwareVersion, g_tel.expectedFw);
      setToast(fwMsg, 5000);
    }
  }
  g_tel.toolNum = doc["t"] | 0;
  g_tel.totalTools = doc["tt"] | 0;
  std::snprintf(g_tel.activeToolName, sizeof(g_tel.activeToolName), "%s", doc["t_name"] | "");
  trimIncompleteUtf8Tail(g_tel.activeToolName);
  g_tel.feedOv = doc["ov"] | 100;
  g_tel.spindleOv = doc["sov"] | 100;
  g_tel.pct = doc["pct"] | 0;
  g_tel.elapsedSec = doc["elap"] | 0;
  g_tel.remainSec = doc["rem"] | 0;
  g_tel.jobActive = g_tel.machineConnected && isMachineBusyState(g_tel.state) &&
                    (g_tel.remainSec > 0 || (doc["job"].is<const char*>() &&
                                             std::strcmp(doc["job"].as<const char*>(), "No Job") != 0));
  g_lastTelemetrySyncMs = millis();
  g_syncTimeOffsetSec = 0;

  std::snprintf(g_tel.jobName, sizeof(g_tel.jobName), "%s", doc["job"] | "No Job");
  trimIncompleteUtf8Tail(g_tel.jobName);
  stripGcodeExtension(g_tel.jobName);

  const char* rawOp = doc["op"] | "--";
  sanitizeOpName(rawOp, g_tel.currentOp, sizeof(g_tel.currentOp));

  g_tel.tcWait = (doc["tc_wait"] | false) || (strcasecmp(g_tel.state, "Tool") == 0);
  g_tel.tcHas = doc["tc_has"] | false;
  g_tel.tcEtaSec = doc["tc_eta"] | 0;
  g_tel.tcToolNum = doc["tc_t"] | 0;
  std::snprintf(g_tel.tcName, sizeof(g_tel.tcName), "%s", doc["tc_name"] | "");
  trimIncompleteUtf8Tail(g_tel.tcName);
  g_tel.tcLeftCount = doc["tc_left"] | 0;
  g_tel.wposX = doc["wx"] | (doc["x"] | 0.0f);
  g_tel.wposY = doc["wy"] | (doc["y"] | 0.0f);
  g_tel.wposZ = doc["wz"] | (doc["z"] | 0.0f);
  if (doc["stock_d"].is<float>()) g_tel.stockDiamMm = doc["stock_d"].as<float>();

  if (doc["ops"].is<JsonArray>()) {
    parseSummaryScheduleArray(doc["ops"].as<JsonArray>(), g_tel.ops, g_tel.opCount);
  } else {
    g_tel.opCount = 0;
  }

  if (doc["tools"].is<JsonArray>()) {
    parseSummaryScheduleArray(doc["tools"].as<JsonArray>(), g_tel.tools, g_tel.toolCount);
  } else {
    g_tel.toolCount = 0;
  }
  return true;
}

void armPostActionRefreshBurst(uint8_t followUpCount = 2, uint32_t settleMs = 350UL) {
  // Brief settle delay lets the server's immediate Z1 poll reflect fast state flips
  // (Run -> Hold / Resume) on the very first redraw, while follow-ups at +2.0s / +4.5s
  // catch slower transitions like Abort -> Idle + spindle spindown unlocking Quick Move.
  const uint32_t t0 = millis();
  while ((millis() - t0) < settleMs) {
    if (g_hal.pollPowerHoldNow()) {
      g_powerHoldAbortedNet = true;
      return;
    }
    delay(25);
  }
  g_postActionRefreshesLeft = followUpCount;
  g_postActionNextRefreshMs = millis() + 2000UL;
}

bool postMachineAction(const char* action) {
  if (!g_cfg.allowMachineActions || !ensureWifiConnected(3000)) return false;
  WifiActiveGuard wifiGuard;

  char url[192];
  std::snprintf(url, sizeof(url), "http://%s:%u/api/monitor/machine-action", g_cfg.host.c_str(),
                g_cfg.port);

  WiFiClient client;
  client.setNoDelay(true);
  client.setTimeout(3500);

  HTTPClient http;
  http.useHTTP10(true);
  http.setReuse(false);
  http.setConnectTimeout(2500);
  http.setTimeout(3500);
  if (!http.begin(client, url)) return false;
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Z1-UI", "0");

  char body[48];
  std::snprintf(body, sizeof(body), "{\"action\":\"%s\"}", action);
  const int code = http.POST(reinterpret_cast<uint8_t*>(body), std::strlen(body));
  http.end();
  const bool ok = (code >= 200 && code < 300);
  if (ok) {
    armPostActionRefreshBurst(/*followUpCount=*/2, /*settleMs=*/350UL);
  }
  return ok;
}

int postQuickMoveAction(const char* target) {
  if (!g_cfg.allowMachineActions || !target || !target[0] || !ensureWifiConnected(3000)) return 0;
  WifiActiveGuard wifiGuard;

  char url[192];
  std::snprintf(url, sizeof(url), "http://%s:%u/api/monitor/machine-action", g_cfg.host.c_str(),
                g_cfg.port);

  WiFiClient client;
  client.setNoDelay(true);
  client.setTimeout(3500);

  HTTPClient http;
  http.useHTTP10(true);
  http.setReuse(false);
  http.setConnectTimeout(2500);
  http.setTimeout(3500);
  if (!http.begin(client, url)) return 0;
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Z1-UI", "0");

  char body[80];
  std::snprintf(body, sizeof(body), "{\"action\":\"quick_move\",\"target\":\"%s\"}", target);
  const int code = http.POST(reinterpret_cast<uint8_t*>(body), std::strlen(body));
  http.end();
  if (code >= 200 && code < 300) {
    armPostActionRefreshBurst(/*followUpCount=*/2, /*settleMs=*/350UL);
  }
  return code;
}

// ── Immediate Visual Tab Feedback (Before Blocking HTTP Fetch) ───────────────
void paintImmediateTabFeedback(uint8_t prevViewIdx, uint8_t newViewIdx) {
  epd::Canvas cv(g_fb);
  const uint8_t prev = prevViewIdx % kNumViews;
  const uint8_t next = newViewIdx % kNumViews;
  if (g_lastFrameWasBin && g_hasValidFrame) {
    // Preserve the server-rendered 7x10 tab typography pixel-for-pixel by inverting
    // only the old and new tab cells instead of redrawing with the local 5x7 scale=2 font.
    const auto& bar = z1_layout::kTabBarRect;
    if (prev != next) {
      const auto& pTab = z1_layout::kTabs[prev];
      const auto& nTab = z1_layout::kTabs[next];
      cv.invertRect(pTab.x0 + 2, bar.y0 + 3, (pTab.x1 - pTab.x0) - 4, bar.height() - 5);
      cv.invertRect(nTab.x0 + 2, bar.y0 + 3, (nTab.x1 - nTab.x0) - 4, bar.height() - 5);
    }
  } else {
    cv.drawBottomTabBar(static_cast<int>(next));
  }
  stampHeaderLoadingPill(cv);
  g_epd.display(g_fb, epd::RefreshMode::Fast, /*turnOff=*/false);
}

void enterIdleSleepScreen(bool manualTrigger = false, bool offlineFailure = false);

// Hybrid in-place local countdown stamper for Overview (view 0) & Clock (view 1).
// Updates only the countdown/elapsed/remaining boxes + live battery % without
// touching Wi-Fi or waking the frontlight!
bool stampLocalCountdownInPlace(epd::Canvas& cv) {
  const uint8_t view = g_prefs.viewIndex % kNumViews;
  if (view != 0 && view != 1) return false;
  if (!isActivelyCountingDown() || g_tel.tcWait || g_tel.spWait) return false;

  const int32_t pRem = projectedRemainSec();
  const int32_t pTc = projectedTcEtaSec();
  const int32_t pSp = projectedSpEtaSec();
  const int32_t pElap = projectedElapsedSec();
  const bool spSooner = g_tel.spHas && g_tel.spEtaSec > 0 &&
                        (!g_tel.tcHas || g_tel.tcEtaSec <= 0 || g_tel.spEtaSec <= g_tel.tcEtaSec);
  const int32_t heroSec = spSooner ? pSp : ((g_tel.tcHas && g_tel.tcEtaSec > 0) ? pTc : pRem);

  char heroStr[16], elapStr[16], remStr[16];
  formatDuration(heroSec, heroStr, sizeof(heroStr));
  formatDuration(pElap, elapStr, sizeof(elapStr));
  formatDuration(pRem, remStr, sizeof(remStr));

  if (view == 0) {
    // Overview hero countdown interior (`x=[32..400), y=[88..152)`)
    cv.fillRect(32, 88, 368, 64, /*black=*/false);
    uint8_t scale = 3;
    for (uint8_t cand : {7, 6, 5, 4, 3}) {
      if (epd::Canvas::textWidth(heroStr, cand) <= 358) {
        scale = cand;
        break;
      }
    }
    cv.drawText(34, 92, heroStr, scale, /*black=*/true);
    cv.drawText(35, 92, heroStr, scale, /*black=*/true);  // Match server bold weight

    if (!g_tel.sdTransfer) {
      // ELAPSED card value (`x=[28..270), y=[205..232)`)
      cv.fillRect(28, 205, 242, 27, /*black=*/false);
      cv.drawText(30, 207, elapStr, 3, /*black=*/true, 238);
      cv.drawText(31, 207, elapStr, 3, /*black=*/true, 238);

      // REMAINING card value (`x=[300..542), y=[205..232)`)
      cv.fillRect(300, 205, 242, 27, /*black=*/false);
      cv.drawText(302, 207, remStr, 3, /*black=*/true, 238);
      cv.drawText(303, 207, remStr, 3, /*black=*/true, 238);
    }
    return true;
  }

  // View 1 (Clock): giant centered countdown (`x=[24..776), y=[102..178)`)
  cv.fillRect(24, 102, 752, 76, /*black=*/false);
  uint8_t scale = 5;
  for (uint8_t cand : {9, 8, 7, 6, 5}) {
    if (epd::Canvas::textWidth(heroStr, cand) <= 748) {
      scale = cand;
      break;
    }
  }
  cv.drawTextCentered(400, 106, heroStr, scale, /*black=*/true);
  cv.drawTextCentered(401, 106, heroStr, scale, /*black=*/true);

  // ELAPSED & REMAINING row (`y=[232..250)`)
  cv.fillRect(26, 232, 250, 18, /*black=*/false);
  char elapLine[28], remLine[28];
  std::snprintf(elapLine, sizeof(elapLine), "ELAPSED  %s", elapStr);
  cv.drawText(28, 234, elapLine, 2, /*black=*/true);
  cv.drawText(29, 234, elapLine, 2, /*black=*/true);

  cv.fillRect(524, 232, 252, 18, /*black=*/false);
  std::snprintf(remLine, sizeof(remLine), "REMAINING  %s", remStr);
  cv.drawTextRight(772, 234, remLine, 2, /*black=*/true);
  cv.drawTextRight(771, 234, remLine, 2, /*black=*/true);
  return true;
}

bool performLocalCountdownRefresh() {
  if (!g_hasValidFrame || !g_fbBackupValid || g_modal != ModalMode::None) return false;
  if (!restoreCleanBackupToFb()) return false;
  epd::Canvas cv(g_fb);
  if (!stampLocalCountdownInPlace(cv)) return false;
  const auto bat = g_hal.readBattery();
  stampHeaderBattery(cv, bat);
  if (!g_tel.serverOnline && g_hasEverConnected) {
    stampOfflineBadge(cv, millis());
  }
  // NEVER wakes frontlight — silent low-power partial refresh!
  g_epd.display(g_fb, epd::RefreshMode::Fast, /*turnOff=*/true);
  g_lastLocalRefreshMs = millis();
  return true;
}

// ── Refresh Cycle & Alert Handling ───────────────────────────────────────────
void refreshScreenNow(bool allowNetworkFetch = true) {
  const auto bat = g_hal.readBattery();
  bool gotBin = false;
  bool gotSummary = false;

  if (allowNetworkFetch) {
    g_powerHoldAbortedNet = false;
    bool binConnFailed = false;
    gotBin = fetchBinaryEinkFrame(bat, &binConnFailed);
    if (g_powerHoldAbortedNet) {
      g_powerHoldAbortedNet = false;
      enterIdleSleepScreen(/*manualTrigger=*/true, /*offlineFailure=*/false);
      return;
    }
    if (gotBin) {
      g_hasValidFrame = true;
      g_bootSyncing = false;
      g_lastLocalRefreshMs = millis();
      persistLastKnownState(/*forceSdSave=*/false);
    } else {
      // Only try `/summary` fallback if TCP reached the server (e.g. HTTP error),
      // avoiding an extra blocking connect timeout when the server is offline.
      if (!binConnFailed) {
        gotSummary = fetchSummaryJson();
        if (g_powerHoldAbortedNet) {
          g_powerHoldAbortedNet = false;
          enterIdleSleepScreen(/*manualTrigger=*/true, /*offlineFailure=*/false);
          return;
        }
      }
      if (gotSummary) {
        renderLocalFallbackFrame(bat);
        saveCleanBackupFromFb();
        g_sdCacheDirty = true;
        g_hasValidFrame = true;
        g_bootSyncing = false;
        g_lastLocalRefreshMs = millis();
        persistLastKnownState(/*forceSdSave=*/false);
      } else {
        if (g_consecNetFails < 250) ++g_consecNetFails;
        if (!g_hasEverConnected || g_consecNetFails >= 2) {
          g_bootSyncing = false;
          g_tel.serverOnline = false;
        }
        // Immediately enter sleep after 2 consecutive failed connections
        // (keeps last image with SLEEP pill if finish time is still in the future,
        // else shows clean Offline screen).
        if (g_consecNetFails >= 2 && g_cfg.isReadyToConnect() && !g_webCfg.isActive()) {
          enterIdleSleepScreen(/*manualTrigger=*/false, /*offlineFailure=*/true);
          return;
        }
        if (g_hasEverConnected && restoreCleanBackupToFb()) {
          gotBin = g_lastFrameWasBin;
        } else {
          renderLocalFallbackFrame(bat);
          saveCleanBackupFromFb();
        }
      }
    }
  } else {
    // Local-only redraw (opening/closing Header Dropdown, modals, orientation flip)
    if (g_hasEverConnected && restoreCleanBackupToFb()) {
      gotBin = g_lastFrameWasBin;
      if (g_modal == ModalMode::None) {
        epd::Canvas cv(g_fb);
        stampLocalCountdownInPlace(cv);
      }
    } else {
      renderLocalFallbackFrame(bat);
      saveCleanBackupFromFb();
    }
  }

  drawOverlaysAndStamps(bat, gotBin);

  const uint32_t now = millis();
  if (!g_tel.serverOnline && g_hasEverConnected) {
    g_lastOfflineBadgeRefreshMs = now;
  }
  if (allowNetworkFetch && (gotBin || gotSummary)) {
    if (!isNoActiveJobIdle()) {
      g_lastActiveOrRunMs = now;
      g_idleElapsedBaseSec = 0;
      g_idleBackoffStep = 0;
    } else if (g_idleBackoffStep + 1 < kNumIdleBackoffSteps) {
      ++g_idleBackoffStep;
    }
  } else if (isMachineBusyState(g_tel.state)) {
    g_lastActiveOrRunMs = now;
    g_idleElapsedBaseSec = 0;
    g_idleBackoffStep = 0;
  }

  // Handle tool-change visual attention flash
  if (g_tel.tcWait && !g_prevToolWait) {
    g_toolWaitAcked = false;
  }
  g_prevToolWait = g_tel.tcWait;

  if (g_tel.tcWait && !g_toolWaitAcked && g_modal == ModalMode::None &&
      (g_lastToolFlashMs == 0 || (now - g_lastToolFlashMs) >= 25000)) {
    g_lastToolFlashMs = now;
    g_epd.flashAlertInvert2x(g_fb);
    g_fastRefreshCount = 0;
    g_forceNextCleanRefresh = false;
    g_forceNextFullRefresh = false;
    return;
  }

  epd::RefreshMode mode = epd::RefreshMode::Fast;
  if (g_forceNextFullRefresh) {
    mode = epd::RefreshMode::Full;
    g_forceNextFullRefresh = false;
    g_forceNextCleanRefresh = false;
    g_fastRefreshCount = 0;
  } else if (g_forceNextCleanRefresh || g_fastRefreshCount >= g_cfg.fullRefreshEvery) {
    mode = epd::RefreshMode::Half;
    g_forceNextCleanRefresh = false;
    g_fastRefreshCount = 0;
  } else {
    ++g_fastRefreshCount;
  }

  g_epd.display(g_fb, mode, /*turnOff=*/true);
}

void enterWebConfigMode() {
  g_modal = ModalMode::None;
  g_webCfgCursor = 1;
  g_webCfg.begin(&g_store, &g_cfg, &g_prefs, g_hal.hasFrontlight(), []() {
    applyOrientationFromPrefs();
    applyDarkModeFromPrefs();
    applyFrontlightFromPrefs();
  });
  g_webCfg.clearScreenDirty();
  renderWebConfigScreen(/*fullRefresh=*/true);
  g_webCfgLastRedrawMs = millis();
}

void exitWebConfigMode() {
  const bool wasAp = g_webCfg.isApMode();
  const bool wifiChanged = g_webCfg.wifiChanged();
  const bool savedApplied = g_webCfg.savedApplied();
  g_webCfg.stop();

  const uint32_t now = millis();
  g_lastActiveOrRunMs = now;
  g_lastUserActivityMs = now;

  if ((wifiChanged || wasAp) && g_cfg.hasWifi()) {
    WiFi.disconnect(false);
    g_lastWifiAttemptMs = 0;
    ensureWifiConnected(7000);
  }

  if (g_cfg.isReadyToConnect()) {
    g_consecNetFails = 0;
    g_forceNextFullRefresh = true;
    if (savedApplied) {
      setToast("WEB CONFIG SAVED", 3000);
    }
    refreshScreenNow(/*allowNetworkFetch=*/true);
    g_lastPollMs = millis();
  } else {
    renderSetupGuideScreen();
  }
}

// ── User Action Helpers ──────────────────────────────────────────────────────
void selectView(uint8_t idx) {
  idx %= kNumViews;
  if (g_prefs.viewIndex != idx || g_modal != ModalMode::None) {
    const uint8_t prevIdx = g_prefs.viewIndex % kNumViews;
    g_prefs.viewIndex = idx;
    g_selectedOp = -1;
    g_modal = ModalMode::None;
    g_forceNextCleanRefresh = true;
    config_store::Store::saveRuntimePrefs(g_prefs);
    // Instant visual feedback BEFORE any HTTP call!
    paintImmediateTabFeedback(prevIdx, idx);
  }
}

void openHeaderDropdown() {
  g_modal = ModalMode::HeaderDropdown;
  g_modalCursor = 0;
}

void closeHeaderDropdown() {
  g_modal = ModalMode::None;
  g_forceNextCleanRefresh = true;
}

template <typename T, size_t N>
T stepPresetArray(const T (&arr)[N], T current, int delta) {
  size_t idx = 0;
  bool matched = false;
  for (size_t i = 0; i < N; ++i) {
    if (arr[i] == current) {
      idx = i;
      matched = true;
      break;
    }
  }
  if (!matched) {
    for (size_t i = 0; i < N; ++i) {
      if (arr[i] > current) {
        idx = (delta < 0 && i > 0) ? (i - 1) : i;
        matched = true;
        break;
      }
    }
    if (!matched) idx = N - 1;
  } else {
    if (delta > 0) {
      idx = (idx + 1) % N;
    } else if (delta < 0) {
      idx = (idx + N - 1) % N;
    }
  }
  return arr[idx];
}

void triggerImmediateLiveRefresh(bool& outAllowNetFetch) {
  g_modal = ModalMode::None;
  g_consecNetFails = 0;
  g_idleBackoffStep = 0;
  g_lastWifiAttemptMs = 0;
  g_forceNextFullRefresh = true;
  outAllowNetFetch = true;
  if (g_hasValidFrame && restoreCleanBackupToFb()) {
    epd::Canvas cv(g_fb);
    stampHeaderLoadingPill(cv);
    g_epd.display(g_fb, epd::RefreshMode::Fast, /*turnOff=*/false);
  }
}

void cyclePollPreset() {
  if (g_prefs.pollDynamic) {
    g_prefs.pollDynDiv = stepPresetArray(kPollDynDivPresets, g_prefs.pollDynDiv, +1);
    config_store::Store::saveRuntimePrefs(g_prefs);
    char frac[16], msg[48];
    formatDynDiv(g_prefs.pollDynDiv, frac, sizeof(frac));
    std::snprintf(msg, sizeof(msg), "DYNAMIC POLL: %s", frac);
    setToast(msg);
    return;
  }

  g_prefs.pollMs = stepPresetArray(kPollRatePresetsMs, g_prefs.pollMs, +1);
  config_store::Store::saveRuntimePrefs(g_prefs);

  char dur[16];
  formatPollInterval(g_prefs.pollMs, dur, sizeof(dur));
  char msg[48];
  std::snprintf(msg, sizeof(msg), "REFRESH INTERVAL: %s", dur);
  setToast(msg);
}

void openMachineConfirmModal() {
  if (!g_cfg.allowMachineActions) {
    setToast("Set allow_machine_actions in z1_monitor.json");
    return;
  }
  const bool isHeld = isXteinkStatePaused(g_tel.state, g_tel.tcWait);
  std::snprintf(g_pendingAction, sizeof(g_pendingAction), "%s", isHeld ? "resume" : "hold");
  g_modal = ModalMode::ConfirmMachine;
  g_modalCursor = 1;  // Default cursor on CANCEL for workshop safety!
  g_forceNextCleanRefresh = true;
}

void togglePreviewCrosshair() {
  g_prefs.showPreviewPos = !g_prefs.showPreviewPos;
  config_store::Store::saveRuntimePrefs(g_prefs);
  setToast(g_prefs.showPreviewPos ? "PREVIEW CROSSHAIR: ON" : "PREVIEW CROSSHAIR: OFF");
  g_forceNextCleanRefresh = true;
}

// Executes immediate Feed / Speed override POST from CONTROL tab with instant
// button-invert + header pill feedback, then re-fetches CONTROL frame right away.
void executeControlOverrideAction(const z1_layout::Rect& rect, const char* action,
                                  const char* pillLabel, bool& outAllowNetFetch) {
  if (!g_cfg.allowMachineActions) {
    setToast("Set allow_machine_actions in z1_monitor.json");
    outAllowNetFetch = false;
    return;
  }
  paintImmediateTapFeedback(rect, pillLabel);
  const bool ok = postMachineAction(action);
  if (!ok) {
    setToast("CNC OVERRIDE FAILED!");
  }
  outAllowNetFetch = true;
}

void executeActionsModalItem(int idx, bool& outAllowNetFetch) {
  switch (idx) {
    case 0:
      openMachineConfirmModal();
      break;
    case 1:
      cyclePollPreset();
      break;
    case 2:
      triggerImmediateLiveRefresh(outAllowNetFetch);
      break;
    case 3:
      openHeaderDropdown();
      break;
    case 4:
      togglePreviewCrosshair();
      break;
    case 5:
    default:
      rebootToCrossPoint();
      break;
  }
}

bool handleHeaderDropdownTap(int16_t x, int16_t y, bool& outAllowNetFetch) {
  outAllowNetFetch = false;

  // Tap outside dropdown (`x=[56..744), y=[46..472)`) closes it cleanly
  if (x < 56 || x >= 744 || y < 46 || y >= 472) {
    closeHeaderDropdown();
    return true;
  }

  // Dropdown Header Row (`y=46..92`): Theme | Refresh (immediate live server poll!) | Close (X)
  if (y >= 46 && y < 92) {
    if (x >= 516 && x < 644) {
      g_prefs.darkMode = !g_prefs.darkMode;
      applyDarkModeFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
      g_forceNextCleanRefresh = true;
      return true;
    }
    if (x >= 644 && x < 692) {
      triggerImmediateLiveRefresh(outAllowNetFetch);
      return true;
    }
    if (x >= 692 && x < 744) {
      closeHeaderDropdown();
      return true;
    }
  }

  // Row 0 (`y=94..139`): Frontlight Brightness (ON/OFF + '-' + slider + '+')
  if (g_hal.hasFrontlight() && y >= 94 && y < 139) {
    if (x >= 204 && x < 274) {
      g_prefs.frontlightOn = !g_prefs.frontlightOn;
      applyFrontlightFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 274 && x < 322) {
      g_prefs.frontlightPct =
          (g_prefs.frontlightPct > 15) ? static_cast<uint8_t>(g_prefs.frontlightPct - 10) : 5;
      applyFrontlightFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 322 && x < 602) {
      const int rel = std::max(0, std::min(272, static_cast<int>(x) - 326));
      const int pct = 5 + (rel * 95 + 136) / 272;
      g_prefs.frontlightPct = static_cast<uint8_t>(std::max(5, std::min(100, pct)));
      g_prefs.frontlightOn = true;
      applyFrontlightFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 602 && x < 656) {
      g_prefs.frontlightPct =
          std::min<uint8_t>(100, static_cast<uint8_t>(g_prefs.frontlightPct + 10));
      g_prefs.frontlightOn = true;
      applyFrontlightFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
  }

  // Row 1 (`y=139..184`): Frontlight Warmth ('-' + slider + '+')
  if (g_hal.hasFrontlight() && y >= 139 && y < 184) {
    if (x >= 204 && x < 252) {
      g_prefs.warmthPct =
          (g_prefs.warmthPct > 10) ? static_cast<uint8_t>(g_prefs.warmthPct - 10) : 0;
      applyFrontlightFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 252 && x < 602) {
      const int rel = std::max(0, std::min(344, static_cast<int>(x) - 254));
      const int pct = (rel * 100 + 172) / 344;
      g_prefs.warmthPct = static_cast<uint8_t>(std::max(0, std::min(100, pct)));
      applyFrontlightFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 602 && x < 656) {
      g_prefs.warmthPct = std::min<uint8_t>(100, static_cast<uint8_t>(g_prefs.warmthPct + 10));
      applyFrontlightFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
  }

  // Row 2 (`y=190..238`): Poll Mode (`FIXED` | `DYN`) + Stepper (`-` | value | `+`)
  if (y >= 190 && y < 238) {
    if (x >= 204 && x < 301) {
      g_prefs.pollDynamic = false;
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 301 && x < 388) {
      g_prefs.pollDynamic = true;
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 392 && x < 448) {
      if (g_prefs.pollDynamic) {
        g_prefs.pollDynDiv = stepPresetArray(kPollDynDivPresets, g_prefs.pollDynDiv, -1);
      } else {
        g_prefs.pollMs = stepPresetArray(kPollRatePresetsMs, g_prefs.pollMs, -1);
      }
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 674 && x < 732) {
      if (g_prefs.pollDynamic) {
        g_prefs.pollDynDiv = stepPresetArray(kPollDynDivPresets, g_prefs.pollDynDiv, +1);
      } else {
        g_prefs.pollMs = stepPresetArray(kPollRatePresetsMs, g_prefs.pollMs, +1);
      }
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
  }

  // Row 3 (`y=238..286`): Local Screen Refresh (`-` | value | `+`) + Rotate (`0°` | `180°`)
  if (y >= 238 && y < 286) {
    if (x >= 204 && x < 258) {
      g_prefs.screenRefreshSec =
          stepPresetArray(kScreenRefreshPresetsSec, g_prefs.screenRefreshSec, -1);
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 430 && x < 488) {
      g_prefs.screenRefreshSec =
          stepPresetArray(kScreenRefreshPresetsSec, g_prefs.screenRefreshSec, +1);
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 498 && x < 613) {
      if (g_prefs.orientation != 0) {
        g_prefs.orientation = 0;
        applyOrientationFromPrefs();
        config_store::Store::saveRuntimePrefs(g_prefs);
        g_forceNextCleanRefresh = true;
      }
      return true;
    }
    if (x >= 613 && x < 730) {
      if (g_prefs.orientation != 1) {
        g_prefs.orientation = 1;
        applyOrientationFromPrefs();
        config_store::Store::saveRuntimePrefs(g_prefs);
        g_forceNextCleanRefresh = true;
      }
      return true;
    }
  }

  // Row 4 (`y=286..334`): Light-Off Timeout (`-` | value | `+`)
  if (y >= 286 && y < 334) {
    if (x >= 204 && x < 258) {
      g_prefs.lightTimeoutSec =
          stepPresetArray(kLightTimeoutPresetsSec, g_prefs.lightTimeoutSec, -1);
      g_lastUserActivityMs = millis();
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 430 && x < 488) {
      g_prefs.lightTimeoutSec =
          stepPresetArray(kLightTimeoutPresetsSec, g_prefs.lightTimeoutSec, +1);
      g_lastUserActivityMs = millis();
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
  }

  // Row 5 (`y=334..384`): Idle No-Job Sleep Timeout (`-` | value | `+`)
  if (y >= 334 && y < 384) {
    if (x >= 204 && x < 258) {
      g_prefs.sleepTimeoutMin =
          stepPresetArray(kSleepTimeoutPresetsMin, g_prefs.sleepTimeoutMin, -1);
      g_lastActiveOrRunMs = millis();
      g_idleElapsedBaseSec = 0;
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
    if (x >= 430 && x < 488) {
      g_prefs.sleepTimeoutMin =
          stepPresetArray(kSleepTimeoutPresetsMin, g_prefs.sleepTimeoutMin, +1);
      g_lastActiveOrRunMs = millis();
      g_idleElapsedBaseSec = 0;
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
  }

  // Row 6 (`y=392..460`): Left = `WEB CONFIG` | Right = `<-> CROSSPOINT`
  if (y >= 392 && y < 460) {
    if (x >= 74 && x < 398) {
      enterWebConfigMode();
      return false;
    }
    if (x >= 402 && x < 726) {
      rebootToCrossPoint();
      return true;
    }
  }

  return false;
}

bool handleTouchTap(int16_t x, int16_t y, bool& outAllowNetFetch) {
  outAllowNetFetch = true;

  // 1. Header Quick-Settings Dropdown (local, except the [Refresh] icon which triggers a live poll!)
  if (g_modal == ModalMode::HeaderDropdown) {
    return handleHeaderDropdownTap(x, y, outAllowNetFetch);
  }

  // 2. ConfirmMachine modal hit-boxes
  if (g_modal == ModalMode::ConfirmMachine) {
    if (y >= 260 && y <= 340) {
      if (x >= 148 && x <= 386) {
        const z1_layout::Rect sendBtn = {152, 266, 382, 334};
        paintImmediateTapFeedback(sendBtn, "SENDING...");
        const bool ok = postMachineAction(g_pendingAction);
        setToast(ok ? "CNC COMMAND SENT!" : "CNC COMMAND FAILED!");
        g_modal = ModalMode::None;
        g_forceNextCleanRefresh = true;
        return true;
      }
      if (x >= 412 && x <= 654) {
        g_modal = ModalMode::None;
        g_forceNextCleanRefresh = true;
        outAllowNetFetch = false;
        return true;
      }
    }
    return false;
  }

  // 2b. QuickMove modal hit-boxes (`2x2` grid + CANCEL)
  if (g_modal == ModalMode::QuickMove) {
    for (int i = 0; i < 4; ++i) {
      const int bx = 76 + (i % 2) * 332;
      const int by = 118 + (i / 2) * 104;
      if (x >= bx && x <= bx + 316 && y >= by && y <= by + 86) {
        const z1_layout::Rect btnRect = {
            static_cast<int16_t>(bx), static_cast<int16_t>(by),
            static_cast<int16_t>(bx + 316), static_cast<int16_t>(by + 86),
        };
        paintImmediateTapFeedback(btnRect, "MOVING...");
        const int code = postQuickMoveAction(kXteinkQuickMovePresets[i].target);
        if (code >= 200 && code < 300) {
          char msg[48];
          std::snprintf(msg, sizeof(msg), "MOVE: %s", kXteinkQuickMovePresets[i].label);
          setToast(msg);
        } else if (code == 409) {
          setToast("IDLE OR HOLD REQUIRED");
        } else {
          setToast("QUICK MOVE FAILED!");
        }
        g_modal = ModalMode::None;
        g_forceNextCleanRefresh = true;
        return true;
      }
    }
    if ((x >= 270 && x <= 530 && y >= 336 && y <= 398) ||
        (y < 436 && (x < 52 || x > 748 || y < 60 || y > 416))) {
      g_modal = ModalMode::None;
      g_forceNextCleanRefresh = true;
      outAllowNetFetch = false;
      return true;
    }
    return false;
  }

  // 3. Actions modal hit-boxes (`2x3` grid)
  if (g_modal == ModalMode::Actions) {
    for (int i = 0; i < 6; ++i) {
      const int bx = 76 + (i % 2) * 332;
      const int by = 116 + (i / 2) * 94;
      if (x >= bx && x <= bx + 316 && y >= by && y <= by + 76) {
        g_modalCursor = i;
        outAllowNetFetch = false;
        executeActionsModalItem(i, outAllowNetFetch);
        return true;
      }
    }
    if (y < 436 && (x < 52 || x > 748 || y < 60 || y > 416)) {
      g_modal = ModalMode::None;
      g_forceNextCleanRefresh = true;
      outAllowNetFetch = false;
      return true;
    }
  }

  // 4. Top Header Bar (`y < kHeaderRect.y1`) -> Open CrossPoint-Style Quick-Settings Dropdown!
  if (y < z1_layout::kHeaderRect.y1) {
    openHeaderDropdown();
    outAllowNetFetch = false;
    return true;
  }

  // 5. Shared Bottom Touch Tab Bar (`z1_layout::kTabBarRect`)
  if (y >= z1_layout::kTabBarRect.y0) {
    const int tab = z1_layout::tabIndexAt(x, y);
    if (tab >= 0) {
      selectView(static_cast<uint8_t>(tab));
      return true;
    }
  }

  // 6. Interactive Content Area (`z1_layout::kContentRect`)
  if (y >= z1_layout::kContentRect.y0 && y < z1_layout::kContentRect.y1) {
    const uint8_t view = g_prefs.viewIndex % kNumViews;

    // `view == 4` (`preview`): top-right XY crosshair toggle pill (`z1_layout::kPreviewCrosshairRect`)
    // Small touch pad (`x=[604..792], y=[48..112]`), staying clear of top header `y < 44`.
    const auto& xh = z1_layout::kPreviewCrosshairRect;
    if (view == 4 && x >= (xh.x0 - 12) && x <= (xh.x1 + 8) && y >= (xh.y0 - 8) &&
        y <= (xh.y1 + 10)) {
      g_prefs.showPreviewPos = !g_prefs.showPreviewPos;
      config_store::Store::saveRuntimePrefs(g_prefs);
      paintImmediateTapFeedback(xh, g_prefs.showPreviewPos ? "XY POS: ON" : "XY POS: OFF");
      g_forceNextCleanRefresh = true;
      outAllowNetFetch = true;
      return true;
    }

    // `view == 5` (`camera`): Zoom / Anti-Glare / Auto-Refresh Mode / Manual Refresh controls
    if (view == 5) {
      if (z1_layout::kCameraZoomRect.contains(x, y, 4)) {
        g_prefs.camZoom = !g_prefs.camZoom;
        config_store::Store::saveRuntimePrefs(g_prefs);
        paintImmediateTapFeedback(z1_layout::kCameraZoomRect,
                                  g_prefs.camZoom ? "ZOOM: 2X" : "ZOOM: 1X");
        g_forceNextCleanRefresh = true;
        outAllowNetFetch = true;
        return true;
      }
      if (z1_layout::kCameraGlareRect.contains(x, y, 4)) {
        g_prefs.camGlare = !g_prefs.camGlare;
        config_store::Store::saveRuntimePrefs(g_prefs);
        paintImmediateTapFeedback(z1_layout::kCameraGlareRect,
                                  g_prefs.camGlare ? "GLARE: ON" : "GLARE: OFF");
        g_forceNextCleanRefresh = true;
        outAllowNetFetch = true;
        return true;
      }
      if (z1_layout::kCameraModeRect.contains(x, y, 4)) {
        g_prefs.camPollSec = cycleCamPollSec(g_prefs.camPollSec);
        config_store::Store::saveRuntimePrefs(g_prefs);
        char modeShort[16], pill[28];
        formatCamPollShort(g_prefs.camPollSec, modeShort, sizeof(modeShort));
        std::snprintf(pill, sizeof(pill), "AUTO: %s", modeShort);
        paintImmediateTapFeedback(z1_layout::kCameraModeRect, pill);
        g_forceNextCleanRefresh = true;
        outAllowNetFetch = true;
        return true;
      }
      if (z1_layout::kCameraRefreshRect.contains(x, y, 4)) {
        paintImmediateTapFeedback(z1_layout::kCameraRefreshRect, "REFRESHING...");
        g_forceNextCleanRefresh = true;
        outAllowNetFetch = true;
        return true;
      }
    }

    // `view == 6` (`control`): CNC-only hitboxes from `z1_layout::hitTestControlButton(...)`
    if (view == 6) {
      if (const auto* btn = z1_layout::hitTestControlButton(x, y)) {
        if (btn->actionId == z1_layout::ControlActionId::Abort) {
          if (!g_cfg.allowMachineActions) {
            setToast("Enable remote actions in Web Config");
            outAllowNetFetch = false;
            return true;
          }
          if (g_prefs.abortHoldMode) {
            setToast("Hold ABORT for 1.5s to confirm", 2500);
            outAllowNetFetch = false;
            return true;
          }
          const uint32_t nowMs = millis();
          if (!g_abortArmed || static_cast<int32_t>(nowMs - g_abortArmedUntilMs) >= 0) {
            g_abortArmed = true;
            g_abortArmedUntilMs = nowMs + kAbortArmWindowMs;
            paintImmediateTapFeedback(btn->rect, "TAP ABORT AGAIN");
            setToast("Tap ABORT again within 4s to confirm", 4000);
            outAllowNetFetch = false;
            return false;
          }
          g_abortArmed = false;
          executeControlOverrideAction(btn->rect, "abort", "ABORTING...", outAllowNetFetch);
          return true;
        }
        g_abortArmed = false;
        if (btn->actionId == z1_layout::ControlActionId::JogMode) {
          if (!g_cfg.allowMachineActions) {
            setToast("Enable remote actions in Web Config");
            outAllowNetFetch = false;
            return true;
          }
          const char* qmReason = xteinkQuickMoveBlockReason();
          if (qmReason != nullptr) {
            char msg[48];
            std::snprintf(msg, sizeof(msg), "QUICK MOVE: %s", qmReason);
            setToast(msg);
            outAllowNetFetch = false;
            return true;
          }
          g_modal = ModalMode::QuickMove;
          g_modalCursor = 4;  // Default cursor on CANCEL for button safety
          g_forceNextCleanRefresh = true;
          outAllowNetFetch = false;
          return true;
        }
        if (btn->actionId == z1_layout::ControlActionId::HoldResume) {
          if (!g_cfg.allowMachineActions) {
            setToast("Set allow_machine_actions in z1_monitor.json");
            outAllowNetFetch = false;
            return true;
          }
          paintImmediateTapFeedback(btn->rect, "CONFIRM...");
          openMachineConfirmModal();
          outAllowNetFetch = false;
          return true;
        }
        const char* pillLabel = "SENDING...";
        switch (btn->actionId) {
          case z1_layout::ControlActionId::FeedDown:
            pillLabel = "FEED -10%";
            break;
          case z1_layout::ControlActionId::FeedReset:
            pillLabel = "FEED 100%";
            break;
          case z1_layout::ControlActionId::FeedUp:
            pillLabel = "FEED +10%";
            break;
          case z1_layout::ControlActionId::SpeedDown:
            pillLabel = "SPEED -10%";
            break;
          case z1_layout::ControlActionId::SpeedReset:
            pillLabel = "SPEED 100%";
            break;
          case z1_layout::ControlActionId::SpeedUp:
            pillLabel = "SPEED +10%";
            break;
          case z1_layout::ControlActionId::Unlock:
            pillLabel = "UNLOCKING...";
            break;
          default:
            break;
        }
        executeControlOverrideAction(btn->rect, btn->apiAction, pillLabel, outAllowNetFetch);
        return true;
      }
      // Left panel bottom button (`x=[28..382), y=[370..416)`): Pause After Current Op toggle
      constexpr z1_layout::Rect kPauseAfterOpRect{28, 370, 382, 416};
      if (kPauseAfterOpRect.contains(x, y)) {
        g_abortArmed = false;
        if (!g_tel.spCurOk && !g_tel.spCur) {
          setToast("PAUSE AFTER OP UNAVAILABLE");
          outAllowNetFetch = false;
          return true;
        }
        executeControlOverrideAction(
            kPauseAfterOpRect,
            "toggle_pause_after_current",
            g_tel.spCur ? "CLEARING PAUSE..." : "ARMING PAUSE...",
            outAllowNetFetch);
        return true;
      }
    }

    if (g_tel.tcWait && !g_toolWaitAcked && y < 240) {
      g_toolWaitAcked = true;
      setToast("TOOL CHANGE ALERT ACKNOWLEDGED");
      outAllowNetFetch = false;
      return true;
    }

    if (view == 0 && y >= 300 && y < 430) {
      const int row = (y - 300) / 26;
      g_selectedOp = (g_selectedOp == row) ? -1 : row;
      return true;
    }
    if (view == 3 && y >= 86 && y < 426) {
      const int row = (y - 86) / 34;
      g_selectedOp = (g_selectedOp == row) ? -1 : row;
      return true;
    }
  }
  return false;
}

bool handleInputEvents(const xteink_hal::InputEvents& ev, bool& outAllowNetFetch) {
  outAllowNetFetch = true;

  if (ev.crossPointHold) {
    rebootToCrossPoint();
    return false;
  }

  // Top-edge downward swipe opens Header Quick-Settings Dropdown immediately!
  if (ev.swipeDownFromTop && g_modal == ModalMode::None) {
    g_abortArmed = false;
    openHeaderDropdown();
    outAllowNetFetch = false;
    return true;
  }

  // Hold-to-confirm ABORT gesture (1.5 s stationary hold on ABORT button when enabled)
  if (ev.touchHold && g_modal == ModalMode::None && (g_prefs.viewIndex % kNumViews) == 6 &&
      g_prefs.abortHoldMode) {
    if (const auto* btn = z1_layout::hitTestControlButton(ev.holdX, ev.holdY)) {
      if (btn->actionId == z1_layout::ControlActionId::Abort) {
        if (!g_cfg.allowMachineActions) {
          setToast("Enable remote actions in Web Config");
          outAllowNetFetch = false;
          return true;
        }
        g_abortArmed = false;
        executeControlOverrideAction(btn->rect, "abort", "ABORTING...", outAllowNetFetch);
        return true;
      }
    }
  }

  bool dirty = false;

  if (ev.powerTap) {
    if (g_hal.hasFrontlight()) {
      g_prefs.frontlightOn = !g_prefs.frontlightOn;
      applyFrontlightFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
      char msg[40];
      if (g_prefs.frontlightOn) {
        std::snprintf(msg, sizeof(msg), "FRONTLIGHT: ON (%u%%)", g_prefs.frontlightPct);
      } else {
        std::snprintf(msg, sizeof(msg), "FRONTLIGHT: OFF");
      }
      setToast(msg, 2200);
      outAllowNetFetch = false;
      dirty = true;
    } else {
      g_forceNextFullRefresh = true;
      outAllowNetFetch = false;
      dirty = true;
    }
  }

  if (ev.confirmDoubleTap) {
    if (g_cfg.allowMachineActions) {
      openMachineConfirmModal();
    } else {
      cyclePollPreset();
    }
    outAllowNetFetch = false;
    return true;
  }

  if (g_modal == ModalMode::HeaderDropdown) {
    outAllowNetFetch = false;
    if (ev.backTap) {
      closeHeaderDropdown();
      return true;
    }
    if (ev.prevView) {
      do {
        g_modalCursor = (g_modalCursor + 10) % 11;
      } while (!g_hal.hasFrontlight() && (g_modalCursor == 2 || g_modalCursor == 3));
      return true;
    }
    if (ev.nextView) {
      do {
        g_modalCursor = (g_modalCursor + 1) % 11;
      } while (!g_hal.hasFrontlight() && (g_modalCursor == 2 || g_modalCursor == 3));
      return true;
    }
    if (ev.confirmTap) {
      if (g_modalCursor == 0) {
        g_prefs.darkMode = !g_prefs.darkMode;
        applyDarkModeFromPrefs();
        g_forceNextCleanRefresh = true;
      } else if (g_modalCursor == 1) {
        triggerImmediateLiveRefresh(outAllowNetFetch);
        return true;
      } else if (g_modalCursor == 2 && g_hal.hasFrontlight()) {
        if (!g_prefs.frontlightOn) {
          g_prefs.frontlightOn = true;
        } else if (g_prefs.frontlightPct < 100) {
          g_prefs.frontlightPct =
              std::min<uint8_t>(100, static_cast<uint8_t>(g_prefs.frontlightPct + 20));
        } else {
          g_prefs.frontlightOn = false;
          g_prefs.frontlightPct = 40;
        }
        applyFrontlightFromPrefs();
      } else if (g_modalCursor == 3 && g_hal.hasFrontlight()) {
        g_prefs.warmthPct = (g_prefs.warmthPct >= 100)
                                ? 0
                                : std::min<uint8_t>(100, static_cast<uint8_t>(g_prefs.warmthPct + 25));
        applyFrontlightFromPrefs();
      } else if (g_modalCursor == 4) {
        g_prefs.pollDynamic = !g_prefs.pollDynamic;
      } else if (g_modalCursor == 5) {
        if (g_prefs.pollDynamic) {
          g_prefs.pollDynDiv = stepPresetArray(kPollDynDivPresets, g_prefs.pollDynDiv, +1);
        } else {
          g_prefs.pollMs = stepPresetArray(kPollRatePresetsMs, g_prefs.pollMs, +1);
        }
      } else if (g_modalCursor == 6) {
        g_prefs.screenRefreshSec =
            stepPresetArray(kScreenRefreshPresetsSec, g_prefs.screenRefreshSec, +1);
      } else if (g_modalCursor == 7) {
        g_prefs.lightTimeoutSec =
            stepPresetArray(kLightTimeoutPresetsSec, g_prefs.lightTimeoutSec, +1);
        g_lastUserActivityMs = millis();
      } else if (g_modalCursor == 8) {
        g_prefs.sleepTimeoutMin =
            stepPresetArray(kSleepTimeoutPresetsMin, g_prefs.sleepTimeoutMin, +1);
        g_lastActiveOrRunMs = millis();
        g_idleElapsedBaseSec = 0;
      } else if (g_modalCursor == 9) {
        enterWebConfigMode();
        return false;
      } else if (g_modalCursor == 10) {
        rebootToCrossPoint();
        return true;
      }
      config_store::Store::saveRuntimePrefs(g_prefs);
      return true;
    }
  } else if (g_modal == ModalMode::ConfirmMachine) {
    if (ev.prevView || ev.nextView) {
      g_modalCursor = 1 - g_modalCursor;
      outAllowNetFetch = false;
      return true;
    }
    if (ev.backTap) {
      g_modal = ModalMode::None;
      g_forceNextCleanRefresh = true;
      outAllowNetFetch = false;
      return true;
    }
    if (ev.confirmTap) {
      if (g_modalCursor == 0) {
        const bool ok = postMachineAction(g_pendingAction);
        setToast(ok ? "CNC COMMAND SENT!" : "CNC COMMAND FAILED!");
      } else {
        outAllowNetFetch = false;
      }
      g_modal = ModalMode::None;
      g_forceNextCleanRefresh = true;
      return true;
    }
  } else if (g_modal == ModalMode::QuickMove) {
    if (ev.prevView) {
      g_modalCursor = (g_modalCursor + 4) % 5;
      outAllowNetFetch = false;
      return true;
    }
    if (ev.nextView) {
      g_modalCursor = (g_modalCursor + 1) % 5;
      outAllowNetFetch = false;
      return true;
    }
    if (ev.backTap) {
      g_modal = ModalMode::None;
      g_forceNextCleanRefresh = true;
      outAllowNetFetch = false;
      return true;
    }
    if (ev.confirmTap) {
      if (g_modalCursor >= 0 && g_modalCursor < 4) {
        const int idx = g_modalCursor;
        const int code = postQuickMoveAction(kXteinkQuickMovePresets[idx].target);
        if (code >= 200 && code < 300) {
          char msg[48];
          std::snprintf(msg, sizeof(msg), "MOVE: %s", kXteinkQuickMovePresets[idx].label);
          setToast(msg);
        } else if (code == 409) {
          setToast("IDLE OR HOLD REQUIRED");
        } else {
          setToast("QUICK MOVE FAILED!");
        }
      } else {
        outAllowNetFetch = false;
      }
      g_modal = ModalMode::None;
      g_forceNextCleanRefresh = true;
      return true;
    }
  } else if (g_modal == ModalMode::Actions) {
    outAllowNetFetch = false;
    if (ev.prevView) {
      g_modalCursor = (g_modalCursor + 5) % 6;
      return true;
    }
    if (ev.nextView) {
      g_modalCursor = (g_modalCursor + 1) % 6;
      return true;
    }
    if (ev.backTap) {
      g_modal = ModalMode::None;
      g_forceNextCleanRefresh = true;
      return true;
    }
    if (ev.confirmTap) {
      executeActionsModalItem(g_modalCursor, outAllowNetFetch);
      return true;
    }
  } else {
    if (ev.prevView || ev.swipeHoriz > 0) {
      selectView(static_cast<uint8_t>((g_prefs.viewIndex + kNumViews - 1) % kNumViews));
      return true;
    }
    if (ev.nextView || ev.swipeHoriz < 0) {
      selectView(static_cast<uint8_t>((g_prefs.viewIndex + 1) % kNumViews));
      return true;
    }
    if (ev.backTap) {
      if (g_selectedOp >= 0) {
        g_selectedOp = -1;
        return true;
      }
      setToast("Hold BACK / HOME 1.5s to return to CrossPoint");
      outAllowNetFetch = false;
      return true;
    }
    if (ev.confirmTap) {
      if (g_tel.tcWait && !g_toolWaitAcked) {
        g_toolWaitAcked = true;
        setToast("TOOL CHANGE ALERT ACKNOWLEDGED");
        outAllowNetFetch = false;
        return true;
      }
      g_modal = ModalMode::Actions;
      g_modalCursor = 0;
      g_forceNextCleanRefresh = true;
      outAllowNetFetch = false;
      return true;
    }
  }

  if (ev.touchTap) {
    bool tapNet = true;
    if (handleTouchTap(ev.tapX, ev.tapY, tapNet)) {
      dirty = true;
      outAllowNetFetch = tapNet;
    }
  }

  return dirty;
}

void enterTimedDeepSleepCycle(uint32_t sleepSec, uint32_t netPollDueInSec) {
  if (sleepSec < 5) sleepSec = 5;
  persistLastKnownState(/*forceSdSave=*/true);

  g_rtcWake = {};
  g_rtcWake.magic = kRtcWakeMagic;
  g_rtcWake.sleptSec = sleepSec;
  g_rtcWake.netPollDueInSec = netPollDueInSec;
  g_rtcWake.syncAgeSec = elapsedSinceSyncSec();
  g_rtcWake.idleElapsedSec = currentIdleElapsedSec();
  g_rtcWake.idleBackoffStep = g_idleBackoffStep;
  g_rtcWake.consecNetFails = g_consecNetFails;
  g_rtcWake.jobActive = g_tel.jobActive ? 1 : 0;
  g_rtcWake.machineConnected = g_tel.machineConnected ? 1 : 0;
  g_rtcWake.tcHas = g_tel.tcHas ? 1 : 0;
  g_rtcWake.tcWait = g_tel.tcWait ? 1 : 0;
  g_rtcWake.sdTransfer = g_tel.sdTransfer ? 1 : 0;
  g_rtcWake.viewIndex = g_prefs.viewIndex % kNumViews;
  g_rtcWake.remainSec = g_tel.remainSec;
  g_rtcWake.tcEtaSec = g_tel.tcEtaSec;
  g_rtcWake.elapsedSec = g_tel.elapsedSec;
  std::snprintf(g_rtcWake.state, sizeof(g_rtcWake.state), "%s", g_tel.state);
  std::snprintf(g_rtcWake.jobName, sizeof(g_rtcWake.jobName), "%s", g_tel.jobName);

  g_epd.deepSleep();
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  delay(40);
  g_hal.enterDeepSleep(epd::kPinRst, config_store::kPinSdEnable, sleepSec);
}

void enterIdleSleepScreen(bool manualTrigger, bool offlineFailure) {
  // Clear timed-wake RTC marker so waking via Power button performs a normal interactive wake.
  g_rtcWake.magic = 0;

  // Persist the live monitor framebuffer backup BEFORE painting the sleep screen
  // so waking back up restores the live monitor UI cleanly.
  persistLastKnownState(/*forceSdSave=*/true);

  const auto bat = g_hal.readBattery();

  // 1. Prefer the server-rendered CrossPoint sleep screen (`view=sleep`) whenever
  //    the server is online (skipping network completely if already offline/failing).
  bool gotPluginSleep = false;
  if (!offlineFailure && g_tel.serverOnline && g_consecNetFails == 0) {
    gotPluginSleep = fetchSleepEinkFrame(bat);
  }

  if (!gotPluginSleep) {
    // 2. Server unavailable fallback: keep the existing screen (with fresh countdown +
    //    compact top-bar `SLEEP` pill) if remaining job time is still in the future;
    //    otherwise show the clean local Offline / Sleeping card.
    const int32_t projRem = projectedRemainSec();
    const bool keepLastImage = g_hasValidFrame && g_fbBackupValid && (projRem > 0);
    if (keepLastImage && restoreCleanBackupToFb()) {
      epd::Canvas cv(g_fb);
      stampLocalCountdownInPlace(cv);
      stampHeaderBattery(cv, bat);
      stampHeaderStatusPill(cv, "SLEEP");
    } else {
      epd::Canvas cv(g_fb);
      cv.clear(/*white=*/true);
      cv.fillRect(0, 0, 800, 48, /*black=*/true);
      cv.drawText(20, 16, "Z1 CNC MONITOR", 2, /*black=*/false, 440);
      if (bat.valid) {
        char bstr[24];
        std::snprintf(bstr, sizeof(bstr), "%d%%%s", bat.percent, bat.charging ? "+" : "");
        cv.drawTextRight(780, 16, bstr, 2, /*black=*/false);
      }

      cv.drawRect(36, 84, 728, 252, 3, /*black=*/true);
      const char* subHdr = offlineFailure
                               ? "SERVER DISCONNECTED - SLEEPING"
                               : (manualTrigger ? "MANUAL SLEEP" : "BATTERY SAVER SLEEP");
      cv.drawTextCentered(400, 114, subHdr, 2, /*black=*/true);
      const char* headline = (offlineFailure || !g_tel.serverOnline)
                                 ? "OFFLINE"
                                 : (g_tel.machineConnected ? g_tel.state : "SLEEPING");
      cv.drawTextCenteredClipped(400, 162, 680, headline, 5, /*black=*/true);
      cv.drawHLine(72, 232, 656, /*black=*/true);
      const char* jobLine =
          (offlineFailure || !g_tel.serverOnline)
              ? "Z1 Monitor server is offline or unreachable"
              : ((g_tel.jobName[0] != '\0') ? g_tel.jobName : "No active CNC job");
      cv.drawTextCenteredClipped(400, 256, 680, jobLine, 2, /*black=*/true);
      cv.drawTextCentered(400, 294, "Wi-Fi Off  |  Low-Power Deep Sleep", 2, /*black=*/true);
      cv.drawTextCentered(400, 386, "Press POWER Button to Wake Monitor", 2, /*black=*/true);
    }
  }

  g_epd.display(g_fb, epd::RefreshMode::Full, /*turnOff=*/true);
  g_epd.deepSleep();
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  delay(60);
  g_hal.enterDeepSleep(epd::kPinRst, config_store::kPinSdEnable, /*wakeTimerSec=*/0);
}

}  // namespace

// ============================================================================
// Arduino Entry Points
// ============================================================================
void setup() {
  // 1. Latch battery power rail IMMEDIATELY before any delay or peripheral init
  g_hal.initPowerRailsEarly();
  esp_ota_mark_app_valid_cancel_rollback();
  const char* boardTag = ota_boot::retainBoardTag();

  Serial.begin(115200);
  Serial.println(boardTag);

  const bool isTimerWake =
      (esp_sleep_get_wakeup_cause() == ESP_SLEEP_WAKEUP_TIMER) && (g_rtcWake.magic == kRtcWakeMagic);

  // Allocate clean backup/staging framebuffer (PSRAM on S3, heap on C3)
#if defined(BOARD_HAS_PSRAM)
  g_fbBackup = static_cast<uint8_t*>(ps_malloc(epd::kBufferBytes));
#endif
  if (!g_fbBackup) {
    g_fbBackup = static_cast<uint8_t*>(std::malloc(epd::kBufferBytes));
  }

  // 2. Bring up 800x480 e-ink panel (auto-detects SSD1677 / UC8179 / UC8279)
  g_epd.begin();

  // 3. Load `/z1_monitor.json` + auto-sync CrossPoint Wi-Fi + NVS preferences
  //    + Tier 1 pixel-exact SD framebuffer cache (in the same SD mount session!)
  bool cachedFbValid = false;
  uint8_t cachedView = 0;
  bool cachedShowPos = false;
  g_cfg = g_store.loadAll(g_prefs, g_fbBackup, epd::kBufferBytes, &cachedFbValid, &cachedView,
                          &cachedShowPos);
  applyOrientationFromPrefs();
  applyDarkModeFromPrefs();

  // Silent Tier-3 timer wake: NEVER light up the frontlight!
  if (isTimerWake) {
    g_lightAutoOff = true;
    g_hal.begin(0, g_prefs.warmthPct);
  } else {
    g_lightAutoOff = false;
    g_hal.begin(g_prefs.effectiveFrontlightPct(), g_prefs.warmthPct);
  }

  // Load Tier 2 compact NVS telemetry snapshot (populates `g_tel` for fallback & overlays)
  config_store::SavedTelemetrySnapshot savedSnap{};
  const bool hasSavedSnap = config_store::Store::loadTelemetrySnapshot(savedSnap);
  if (hasSavedSnap) {
    populateTelemetryFromSnapshot(savedSnap);
  }

  const uint32_t now = millis();
  g_lastActiveOrRunMs = now;
  g_lastUserActivityMs = isTimerWake ? 0 : now;
  g_lastLocalRefreshMs = now;

  if (!g_cfg.hasWifi()) {
    g_rtcWake.magic = 0;
    enterWebConfigMode();
    return;
  }

  if (!g_cfg.isReadyToConnect()) {
    g_rtcWake.magic = 0;
    renderSetupGuideScreen();
    return;
  }

  // ── Tier-3 Silent RTC Timer Wake Path ──────────────────────────────────────
  if (isTimerWake) {
    const RtcTimedWakeState wake = g_rtcWake;
    g_rtcWake.magic = 0;

    if (cachedFbValid && g_fbBackup) {
      g_fbBackupValid = true;
      g_hasValidFrame = true;
      g_hasEverConnected = true;
      g_lastFrameWasBin = true;
      g_tel.serverOnline = true;
      g_prefs.viewIndex = wake.viewIndex % kNumViews;
      g_prefs.showPreviewPos = cachedShowPos;
      std::memcpy(g_fb, g_fbBackup, epd::kBufferBytes);
    }

    g_tel.jobActive = (wake.jobActive != 0);
    g_tel.machineConnected = (wake.machineConnected != 0);
    g_tel.tcHas = (wake.tcHas != 0);
    g_tel.tcWait = (wake.tcWait != 0);
    g_tel.sdTransfer = (wake.sdTransfer != 0);
    g_tel.remainSec = wake.remainSec;
    g_tel.tcEtaSec = wake.tcEtaSec;
    g_tel.elapsedSec = wake.elapsedSec;
    std::snprintf(g_tel.state, sizeof(g_tel.state), "%s", wake.state);
    std::snprintf(g_tel.jobName, sizeof(g_tel.jobName), "%s", wake.jobName);

    g_syncTimeOffsetSec = wake.syncAgeSec + wake.sleptSec;
    g_lastTelemetrySyncMs = now;
    g_idleElapsedBaseSec = wake.idleElapsedSec + (wake.jobActive ? 0 : wake.sleptSec);
    g_idleBackoffStep = wake.idleBackoffStep;
    g_consecNetFails = wake.consecNetFails;
    g_forceNextFullRefresh = false;
    g_forceNextCleanRefresh = false;

    // Check configurable idle no-job auto-sleep limit first
    if (g_prefs.sleepTimeoutMin > 0 && isNoActiveJobIdle() &&
        g_idleElapsedBaseSec >= static_cast<uint32_t>(g_prefs.sleepTimeoutMin) * 60UL) {
      enterIdleSleepScreen(/*manualTrigger=*/false, /*offlineFailure=*/false);
      return;
    }

    if (wake.sleptSec >= wake.netPollDueInSec) {
      ensureWifiConnected(5000);
      refreshScreenNow(/*allowNetworkFetch=*/true);
      g_lastPollMs = millis();
    } else {
      // Local countdown refresh ONLY (zero Wi-Fi, zero frontlight!)
      performLocalCountdownRefresh();
      const uint32_t effMs = computeEffectivePollMs();
      const uint32_t remNetMs = (wake.netPollDueInSec - wake.sleptSec) * 1000UL;
      const uint32_t now2 = millis();
      g_lastPollMs = (effMs > remNetMs) ? (now2 - (effMs - remNetMs)) : now2;
    }
    return;
  }

  // ── Normal Power-On / User Wake Path ───────────────────────────────────────
  g_rtcWake.magic = 0;
  const auto bootBat = g_hal.readBattery();
  if (cachedFbValid && g_fbBackup) {
    g_fbBackupValid = true;
    g_hasValidFrame = true;
    g_hasEverConnected = true;
    g_lastFrameWasBin = true;
    g_tel.serverOnline = true;
    g_bootSyncing = true;
    g_prefs.viewIndex = cachedView % kNumViews;
    g_prefs.showPreviewPos = cachedShowPos;
    std::memcpy(g_fb, g_fbBackup, epd::kBufferBytes);
    epd::Canvas cv(g_fb);
    stampHeaderBattery(cv, bootBat);
    stampHeaderStatusPill(cv, "SYNCING...");
    g_epd.display(g_fb, epd::RefreshMode::Full, /*turnOff=*/true);
    g_forceNextFullRefresh = false;
  } else if (hasSavedSnap) {
    g_prefs.viewIndex = savedSnap.viewIndex % kNumViews;
    g_prefs.showPreviewPos = (savedSnap.showPos != 0);
    g_tel.serverOnline = true;
    g_bootSyncing = true;
    g_hasValidFrame = true;
    g_hasEverConnected = true;
    g_lastFrameWasBin = false;
    renderLocalFallbackFrame(bootBat);
    saveCleanBackupFromFb();
    epd::Canvas cv(g_fb);
    stampHeaderBattery(cv, bootBat);
    stampHeaderStatusPill(cv, "SYNCING...");
    g_epd.display(g_fb, epd::RefreshMode::Full, /*turnOff=*/true);
    g_forceNextFullRefresh = false;
  } else {
    renderLocalFallbackFrame(bootBat);
    saveCleanBackupFromFb();
    g_epd.display(g_fb, epd::RefreshMode::Full, /*turnOff=*/true);
    g_forceNextFullRefresh = false;
  }

  ensureWifiConnected(5000);
  if (g_powerHoldAbortedNet) {
    g_powerHoldAbortedNet = false;
    enterIdleSleepScreen(/*manualTrigger=*/true, /*offlineFailure=*/false);
    return;
  }
  refreshScreenNow(/*allowNetworkFetch=*/true);
  g_lastPollMs = millis();
}

void loop() {
  const auto ev = g_hal.poll();
  const uint32_t now = millis();

  if (ev.anyActivity) {
    g_lastActiveOrRunMs = now;
    g_idleElapsedBaseSec = 0;
    g_lastUserActivityMs = now;

    // Wake frontlight on first touch/key WITHOUT triggering underlying buttons!
    // Swallow both the press and the matching release event (~450 ms window).
    if (g_lightAutoOff && g_hal.hasFrontlight()) {
      g_lightAutoOff = false;
      g_hal.setFrontlight(g_prefs.effectiveFrontlightPct(), g_prefs.warmthPct);
      g_swallowInputUntilMs = now + 450;
      if (!ev.crossPointHold && !ev.powerHold) {
        delay(10);
        return;
      }
    }
  }

  // Manual deep sleep on Power button hold (~1.0 s), matching CrossPoint Reader
  if (ev.powerHold) {
    if (g_webCfg.isActive()) {
      g_webCfg.stop();
    }
    enterIdleSleepScreen(/*manualTrigger=*/true, /*offlineFailure=*/false);
    return;
  }

  if (g_swallowInputUntilMs != 0) {
    if (static_cast<int32_t>(now - g_swallowInputUntilMs) >= 0) {
      g_swallowInputUntilMs = 0;
    } else if (!ev.crossPointHold &&
               (ev.touchTap || ev.backTap || ev.confirmTap || ev.confirmDoubleTap ||
                ev.prevView || ev.nextView || ev.powerTap || ev.swipeHoriz != 0 ||
                ev.swipeDownFromTop)) {
      g_swallowInputUntilMs = 0;
      delay(10);
      return;
    }
  }

  // On-Demand Wireless Web Configuration Mode (LAN or SoftAP, 10-min auto-exit)
  if (g_webCfg.isActive()) {
    if (ev.anyActivity) {
      g_webCfg.touchActivity();
    }

    g_webCfg.tick();

    if (ev.crossPointHold) {
      g_webCfg.stop();
      rebootToCrossPoint();
      return;
    }

    if (ev.powerTap && g_hal.hasFrontlight()) {
      g_prefs.frontlightOn = !g_prefs.frontlightOn;
      applyFrontlightFromPrefs();
      config_store::Store::saveRuntimePrefs(g_prefs);
    }

    bool triggerLeftBtn = false;
    bool triggerExitBtn = false;
    bool cursorMoved = false;

    if (ev.backTap) {
      triggerExitBtn = true;
    } else if (ev.prevView || ev.nextView) {
      g_webCfgCursor = 1 - g_webCfgCursor;
      cursorMoved = true;
    } else if (ev.confirmTap) {
      if (g_webCfgCursor == 0) {
        triggerLeftBtn = true;
      } else {
        triggerExitBtn = true;
      }
    } else if (ev.touchTap && ev.tapY >= 398 && ev.tapY <= 474) {
      if (ev.tapX >= 20 && ev.tapX < 394) {
        triggerLeftBtn = true;
      } else if (ev.tapX >= 406 && ev.tapX < 780) {
        triggerExitBtn = true;
      }
    }

    if (triggerExitBtn) {
      exitWebConfigMode();
      return;
    }

    if (triggerLeftBtn) {
      if (!g_webCfg.isApMode()) {
        renderWebConfigScreen(/*fullRefresh=*/false, "Switching to AP mode...");
        g_webCfg.switchToApMode();
      } else if (g_cfg.hasWifi()) {
        renderWebConfigScreen(/*fullRefresh=*/false, "Connecting to LAN Wi-Fi...");
        g_webCfg.tryLanWifiMode();
      }
    }

    if (g_webCfg.shouldExitNow()) {
      if (g_webCfg.screenDirty()) {
        g_webCfg.clearScreenDirty();
        renderWebConfigScreen(/*fullRefresh=*/false);
      }
      exitWebConfigMode();
      return;
    }

    if (g_webCfg.screenDirty() || cursorMoved || (now - g_webCfgLastRedrawMs) >= 30000) {
      g_webCfg.clearScreenDirty();
      renderWebConfigScreen(/*fullRefresh=*/false);
      g_webCfgLastRedrawMs = now;
    }

    delay(5);
    return;
  }

  // Setup/Onboarding screen mode when `/z1_monitor.json` is not configured yet
  if (!g_cfg.isReadyToConnect()) {
    if (ev.crossPointHold || (ev.touchTap && ev.tapY >= 400 && ev.tapX >= 528) || ev.backTap) {
      rebootToCrossPoint();
    } else if (ev.confirmTap || (ev.touchTap && ev.tapY >= 400 && ev.tapX < 272)) {
      enterWebConfigMode();
    } else if (ev.prevView || ev.nextView ||
               (ev.touchTap && ev.tapY >= 400 && ev.tapX >= 272 && ev.tapX < 528)) {
      g_cfg = g_store.loadAll(g_prefs);
      applyOrientationFromPrefs();
      applyDarkModeFromPrefs();
      applyFrontlightFromPrefs();
      if (g_cfg.isReadyToConnect()) {
        g_forceNextFullRefresh = true;
        refreshScreenNow(/*allowNetworkFetch=*/true);
        g_lastPollMs = millis();
      } else {
        renderSetupGuideScreen();
      }
    }
    delay(12);
    return;
  }

  // Clear expired status toast so slow refresh intervals never leave toast banners stuck
  const bool toastExpired = (g_statusToast[0] != '\0' &&
                             static_cast<int32_t>(now - g_statusToastUntilMs) >= 0);
  if (toastExpired) {
    g_statusToast[0] = '\0';
  }

  // Live CNC Monitor mode
  const uint8_t activeView = g_prefs.viewIndex % kNumViews;
  const bool isCameraTab = (activeView == 5);
  const bool allowAutoPoll = (!isCameraTab) || (g_prefs.camPollSec > 0);
  const uint32_t effectivePollMs = computeEffectivePollMs();
  const bool localCountdownActive =
      (g_prefs.screenRefreshSec > 0) && (activeView == 0 || activeView == 1) &&
      isActivelyCountingDown() && g_hasValidFrame && g_fbBackupValid;
  const uint32_t localRefreshMs = static_cast<uint32_t>(g_prefs.screenRefreshSec) * 1000UL;

  bool allowNet = true;
  const bool postActionDue =
      (g_modal == ModalMode::None) && (g_postActionRefreshesLeft > 0) &&
      (static_cast<int32_t>(now - g_postActionNextRefreshMs) >= 0);
  if (handleInputEvents(ev, allowNet)) {
    const bool doFetch = allowNet && (g_modal == ModalMode::None);
    refreshScreenNow(/*allowNetworkFetch=*/doFetch);
    if (doFetch) g_lastPollMs = millis();
  } else if (toastExpired) {
    refreshScreenNow(/*allowNetworkFetch=*/false);
  } else if (postActionDue) {
    --g_postActionRefreshesLeft;
    if (g_postActionRefreshesLeft > 0) {
      g_postActionNextRefreshMs = now + 2500UL;
    }
    refreshScreenNow(/*allowNetworkFetch=*/true);
    g_lastPollMs = millis();
  } else if (g_modal == ModalMode::None && allowAutoPoll &&
             (now - g_lastPollMs) >= effectivePollMs) {
    refreshScreenNow(/*allowNetworkFetch=*/true);
    g_lastPollMs = millis();
  } else if (g_modal == ModalMode::None && localCountdownActive &&
             (now - g_lastLocalRefreshMs) >= localRefreshMs) {
    // Independent local countdown refresh: updates Overview/Clock digits ONLY,
    // without touching Wi-Fi or waking the frontlight!
    performLocalCountdownRefresh();
  } else if (g_modal == ModalMode::None && !g_tel.serverOnline && g_hasEverConnected &&
             (now - g_lastOfflineBadgeRefreshMs) >= 30000) {
    refreshScreenNow(/*allowNetworkFetch=*/false);
  }

  // Frontlight auto-off timeout (keeps device awake & preserves saved frontlightPct;
  // next touch wakes light back to frontlightPct and swallows press+release)
  const uint32_t nowAfter = millis();
  if (g_hal.hasFrontlight() && g_prefs.frontlightOn && g_prefs.lightTimeoutSec > 0 &&
      !g_lightAutoOff && g_lastUserActivityMs != 0) {
    const uint32_t lightLimitMs = static_cast<uint32_t>(g_prefs.lightTimeoutSec) * 1000UL;
    if ((nowAfter - g_lastUserActivityMs) >= lightLimitMs) {
      g_lightAutoOff = true;
      g_hal.setFrontlight(0, g_prefs.warmthPct);
    }
  }

  // Configurable idle no-job auto-sleep (default 2 hours, configurable in Web Config & dropdown)
  if (g_prefs.sleepTimeoutMin > 0 && isNoActiveJobIdle()) {
    const uint32_t idleLimitSec = static_cast<uint32_t>(g_prefs.sleepTimeoutMin) * 60UL;
    if (currentIdleElapsedSec() >= idleLimitSec) {
      enterIdleSleepScreen(/*manualTrigger=*/false, /*offlineFailure=*/false);
      return;
    }
  }

  // ── Smart 3-Tier Power Management ──────────────────────────────────────────
  //   Tier 1 (<60s to next net poll or post-action follow-up active): Wi-Fi stays associated.
  //   Tier 2 (1m..5m waits): Wi-Fi OFF + ESP32 Light Sleep (~2-4 mA, instant wake).
  //   Tier 3 (>=5m waits while idle): Timed Deep Sleep (~0.1 mA, silent RTC wake).
  if (g_modal == ModalMode::None && !g_tel.tcWait && g_statusToast[0] == '\0' &&
      g_postActionRefreshesLeft == 0) {
    const uint32_t netElapsed = nowAfter - g_lastPollMs;
    const uint32_t nextNetInMs =
        allowAutoPoll ? ((netElapsed < effectivePollMs) ? (effectivePollMs - netElapsed) : 0UL)
                      : 3600000UL;
    uint32_t nextScrInMs = nextNetInMs;
    if (localCountdownActive && localRefreshMs > 0) {
      const uint32_t scrElapsed = nowAfter - g_lastLocalRefreshMs;
      nextScrInMs = (scrElapsed < localRefreshMs) ? (localRefreshMs - scrElapsed) : 0UL;
    }
    const uint32_t nextWakeInMs = std::min(nextNetInMs, nextScrInMs);
    const bool userQuiet =
        (g_lastUserActivityMs == 0) || ((nowAfter - g_lastUserActivityMs) >= 30000UL);

    // Tier 3: Timed Deep Sleep when next wake (poll or local screen tick) is >= 5 minutes away
    if (userQuiet && nextWakeInMs >= 300000UL && g_consecNetFails == 0) {
      uint32_t sleepSec = nextWakeInMs / 1000UL;
      if (g_prefs.sleepTimeoutMin > 0 && isNoActiveJobIdle()) {
        const uint32_t limitSec = static_cast<uint32_t>(g_prefs.sleepTimeoutMin) * 60UL;
        const uint32_t curIdle = currentIdleElapsedSec();
        const uint32_t remIdle = (curIdle < limitSec) ? (limitSec - curIdle) : 5UL;
        sleepSec = std::min(sleepSec, std::max<uint32_t>(5UL, remIdle));
      }
      enterTimedDeepSleepCycle(sleepSec, (nextNetInMs + 500UL) / 1000UL);
      return;
    }

    // Tier 2: Turn Wi-Fi OFF whenever next network poll is >= 60 s away, and use
    // ESP32 Light Sleep (~2-4 mA) whenever frontlight is OFF & next wake >= 1 s away.
    if (nextNetInMs >= 60000UL && g_consecNetFails == 0) {
      if (WiFi.getMode() != WIFI_OFF) {
        WiFi.disconnect(true);
        WiFi.mode(WIFI_OFF);
        g_lastWifiAttemptMs = 0;
      }
      if (nextWakeInMs >= 1000UL && g_hal.frontlightPercent() == 0) {
        g_hal.enterLightSleepSlice(std::min<uint32_t>(500UL, nextWakeInMs));
        return;
      }
    }
  }

  delay(12);
}
