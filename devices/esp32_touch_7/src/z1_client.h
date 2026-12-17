#pragma once

#include <Arduino.h>
#include <stdint.h>
#include <vector>
#include "config_store.h"
#include "fw_version_gen.h"

namespace z1_client {

constexpr const char* kFirmwareVersion = Z1_FW_VERSION;

constexpr uint16_t kNotifyUdpPort = 8422;
constexpr int16_t kPreviewSrcWidth = 800;
constexpr int16_t kPreviewSrcHeight = 480;
constexpr size_t kPreviewBitmapBytes = (kPreviewSrcWidth * kPreviewSrcHeight) / 8; // 48,000 B

struct ToolItem {
  String label;   // e.g. "T1"
  String name;
  String eta;     // e.g. "02:05"
  int status = 0; // 0 = upcoming, 1 = active/waiting, 2 = completed
};

struct OpItem {
  int index = 0;
  int tool = 0;
  String name;
  int etaSec = 0;
  bool done = false;
  bool active = false;
  bool pauseAfter = false;
  bool pauseEligible = false;
};

struct MonitorState {
  bool online = false;
  bool everSynced = false;
  uint32_t lastSyncMs = 0;

  bool machineConnected = false;
  bool jogOk = false;
  String state = "Disconnected";
  int pct = 0;
  int elapSec = 0;
  int remSec = 0;

  int activeTool = 0;
  int totalTools = 0;
  String activeToolName;
  int rpm = 0;
  int feedMmMin = 0;
  int feedOv = 100;
  int spindleOv = 100;

  String jobTitle;
  String opName;

  bool tcWait = false;
  bool tcHas = false;
  int tcEtaSec = 0;
  int tcTool = 0;
  String tcName;
  int tcLeft = 0;

  bool spHas = false;
  int spEtaSec = 0;
  bool spCur = false;
  bool spCurOk = false;
  bool spWait = false;
  int spSeg = -1;
  String spOp;

  float wx = 0.0f;
  float wy = 0.0f;
  float wz = 0.0f;
  float stockD = 40.0f;

  bool xferActive = false;
  String xferDir;         // "ul" | "dl"
  int xferPct = 0;        // 0..100
  String xferFile;
  String xferStage;       // "uploading" | "downloading" | "checking_md5" | "starting"
  uint32_t xferDoneBytes = 0;
  uint32_t xferTotalBytes = 0;

  String expectedFwVersion;
  bool fwMismatch = false;

  std::vector<ToolItem> tools;
  std::vector<OpItem> ops;
};

void init(const config_store::AppConfig& cfg);
void applyConfig(const config_store::AppConfig& cfg);
void applyTimezone(const String& tzPosix);

// Wi-Fi STA lifecycle (no SoftAP during normal monitoring)
void ensureWifiSta(uint32_t nowMs);
bool isWifiConnected();
String localIpString();
int32_t wifiRssi();

// UDP :8422 instant wakeup listener
bool pollUdpWakeup(uint32_t nowMs);

// HTTP polling & actions
bool pollSummaryNow(uint32_t nowMs);
bool sendMachineAction(const char* apiAction, String& msgOut);
bool sendJog(bool hasDx, float dx, bool hasDy, float dy, bool hasDz, float dz,
             float feedMmMin, bool pollAfter, String& msgOut);
bool sendGoto(bool hasX, float x, bool hasY, float y, bool hasZ, float z,
              float feedMmMin, String& msgOut);
bool sendQuickMove(const char* target, String& msgOut);
bool fetchPreviewBitmapNow();

// Local 1 Hz countdown interpolation (returns true if state ticked)
bool tickLocal1Hz(uint32_t nowMs);

// Access telemetry & preview bitmap (never wiped on disconnect)
const MonitorState& state();
bool hasPreviewBitmap();
const uint8_t* previewBitmap();
const String& previewJobKey();

// Wall-clock formatting helpers (synced from HTTP Date header)
bool hasWallClock();
int64_t currentEpochSec(uint32_t nowMs);
String formatWallClock(int64_t epochSec);
String formatDuration(int totalSec);
String formatOfflineAge(uint32_t nowMs);

} // namespace z1_client
