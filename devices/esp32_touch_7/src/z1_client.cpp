#include "z1_client.h"

#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <esp_heap_caps.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>

namespace z1_client {

namespace {

config_store::AppConfig g_cfg;
MonitorState g_state;
WiFiUDP g_notifyUdp;
bool g_udpBound = false;

String g_lastNotifyBoot;
uint32_t g_lastNotifySeq = 0;

uint32_t g_lastWifiAttemptMs = 0;
uint32_t g_lastTickMs = 0;

int64_t g_syncedEpochSec = 0;
uint32_t g_syncedAtMs = 0;

uint8_t* g_previewBuf = nullptr;
bool g_previewValid = false;
String g_previewJobKey;

int monthFromAbbr(const char* m) {
  static const char* kMonths[12] = {
      "Jan", "Feb", "Mar", "Apr", "May", "Jun",
      "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
  for (int i = 0; i < 12; ++i) {
    if (std::strncmp(m, kMonths[i], 3) == 0) {
      return i;
    }
  }
  return -1;
}

// Convert broken-down UTC time to Unix epoch without relying on timegm()
int64_t utcToEpoch(int year, int mon0, int mday, int hour, int min, int sec) {
  int y = year;
  int m = mon0 + 1;
  if (m <= 2) {
    y -= 1;
    m += 12;
  }
  const int64_t era = (y >= 0 ? y : y - 399) / 400;
  const int64_t yoe = y - era * 400;
  const int64_t doy = (153 * (m - 3) + 2) / 5 + mday - 1;
  const int64_t doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  const int64_t days = era * 146097 + doe - 719468;
  return days * 86400LL + hour * 3600LL + min * 60LL + sec;
}

bool parseHttpDateHeader(const String& hdr, int64_t& epochOut) {
  // Format: "Tue, 24 Nov 2026 21:05:12 GMT"
  char wday[8] = {0};
  char monStr[8] = {0};
  int day = 0, year = 0, hh = 0, mm = 0, ss = 0;
  if (std::sscanf(hdr.c_str(), "%7[^,], %d %7s %d %d:%d:%d",
                  wday, &day, monStr, &year, &hh, &mm, &ss) != 7) {
    return false;
  }
  const int mon0 = monthFromAbbr(monStr);
  if (mon0 < 0 || year < 2020) {
    return false;
  }
  epochOut = utcToEpoch(year, mon0, day, hh, mm, ss);
  return true;
}

String buildBaseUrl() {
  String host = g_cfg.serverHost;
  host.trim();
  if (host.isEmpty()) {
    return "";
  }
  const uint16_t port = (g_cfg.serverPort == 0) ? 8421 : g_cfg.serverPort;
  return String("http://") + host + ":" + String(port);
}

void ensureUdpListener() {
  if (WiFi.status() != WL_CONNECTED) {
    if (g_udpBound) {
      g_notifyUdp.stop();
      g_udpBound = false;
    }
    return;
  }
  if (!g_udpBound) {
    g_udpBound = g_notifyUdp.begin(kNotifyUdpPort);
    if (g_udpBound) {
      Serial.printf("[net] UDP :%u wakeup listener active\n", kNotifyUdpPort);
    }
  }
}

bool parseSummaryPayload(const String& body, uint32_t nowMs) {
  JsonDocument doc;
  const DeserializationError err = deserializeJson(doc, body);
  if (err) {
    Serial.printf("[net] summary JSON error: %s\n", err.c_str());
    return false;
  }

  g_state.online = true;
  g_state.everSynced = true;
  g_state.lastSyncMs = nowMs;

  g_state.machineConnected = doc["m"] | false;
  g_state.state = String(doc["st"] | "Disconnected");
  if (doc["jog_ok"].is<bool>()) {
    g_state.jogOk = doc["jog_ok"].as<bool>();
  } else {
    const int rpmVal = doc["rpm"] | 0;
    g_state.jogOk = g_state.machineConnected && rpmVal < 10 &&
                    (g_state.state.equalsIgnoreCase("Idle") ||
                     g_state.state.equalsIgnoreCase("Check") ||
                     g_state.state.equalsIgnoreCase("Jog") ||
                     g_state.state.equalsIgnoreCase("Hold") ||
                     g_state.state.equalsIgnoreCase("Pause"));
  }
  if (doc["fw"].is<const char*>()) {
    g_state.expectedFwVersion = String(doc["fw"].as<const char*>());
    g_state.fwMismatch = !g_state.expectedFwVersion.isEmpty() &&
                         !g_state.expectedFwVersion.equalsIgnoreCase(kFirmwareVersion);
  }
  g_state.pct = doc["pct"] | 0;
  if (g_state.pct < 0) g_state.pct = 0;
  if (g_state.pct > 100) g_state.pct = 100;
  g_state.elapSec = doc["elap"] | 0;
  g_state.remSec = doc["rem"] | 0;

  g_state.activeTool = doc["t"] | 0;
  g_state.totalTools = doc["tt"] | 0;
  g_state.activeToolName = String(doc["t_name"] | "");
  g_state.rpm = doc["rpm"] | 0;
  g_state.feedMmMin = doc["fmm"] | 0;
  g_state.feedOv = doc["ov"] | 100;
  g_state.spindleOv = doc["sov"] | 100;

  g_state.jobTitle = String(doc["job"] | "");
  g_state.opName = String(doc["op"] | "");

  g_state.tcWait = doc["tc_wait"] | false;
  g_state.tcHas = doc["tc_has"] | false;
  g_state.tcEtaSec = doc["tc_eta"] | 0;
  g_state.tcTool = doc["tc_t"] | 0;
  g_state.tcName = String(doc["tc_name"] | "");
  g_state.tcLeft = doc["tc_left"] | 0;

  g_state.spHas = doc["sp_has"] | false;
  g_state.spEtaSec = doc["sp_eta"] | 0;
  g_state.spCur = doc["sp_cur"] | false;
  g_state.spCurOk = doc["sp_cur_ok"] | false;
  g_state.spWait = doc["sp_wait"] | false;
  g_state.spSeg = doc["sp_seg"] | -1;
  g_state.spOp = String(doc["sp_op"] | "");

  g_state.wx = doc["wx"] | 0.0f;
  g_state.wy = doc["wy"] | 0.0f;
  g_state.wz = doc["wz"] | 0.0f;
  g_state.stockD = doc["stock_d"] | 40.0f;
  if (g_state.stockD <= 1.0f) g_state.stockD = 40.0f;

  g_state.xferActive = doc["xfer"] | false;
  if (g_state.xferActive) {
    g_state.xferDir = String(doc["xfer_dir"] | "dl");
    g_state.xferPct = doc["xfer_pct"] | 0;
    if (g_state.xferPct < 0) g_state.xferPct = 0;
    if (g_state.xferPct > 100) g_state.xferPct = 100;
    g_state.xferFile = String(doc["xfer_file"] | "");
    g_state.xferStage = String(doc["xfer_stage"] | "");
    g_state.xferDoneBytes = doc["xfer_done"] | 0u;
    g_state.xferTotalBytes = doc["xfer_tot"] | 0u;
  } else {
    g_state.xferDir = "";
    g_state.xferPct = 0;
    g_state.xferFile = "";
    g_state.xferStage = "";
    g_state.xferDoneBytes = 0u;
    g_state.xferTotalBytes = 0u;
  }

  g_state.tools.clear();
  if (doc["tools"].is<JsonArrayConst>()) {
    for (JsonObjectConst item : doc["tools"].as<JsonArrayConst>()) {
      ToolItem ti;
      ti.label = String(item["t"] | "");
      ti.name = String(item["name"] | "");
      ti.eta = String(item["eta"] | "");
      ti.status = item["st"] | 0;
      g_state.tools.push_back(ti);
    }
  }

  g_state.ops.clear();
  if (doc["ops"].is<JsonArrayConst>()) {
    int fallbackIdx = 0;
    for (JsonObjectConst item : doc["ops"].as<JsonArrayConst>()) {
      OpItem oi;
      oi.index = item["i"] | fallbackIdx;
      oi.tool = item["t"] | 0;
      oi.name = String(item["name"] | "");
      oi.etaSec = item["eta"] | 0;
      oi.done = item["done"] | false;
      oi.active = item["active"] | false;
      oi.pauseAfter = item["pa"] | false;
      oi.pauseEligible = item["pe"] | false;
      g_state.ops.push_back(oi);
      ++fallbackIdx;
    }
  }

  g_lastTickMs = nowMs;
  return true;
}

} // namespace

void applyTimezone(const String& tzPosix) {
  const char* tz = tzPosix.isEmpty() ? "PST8PDT,M3.2.0,M11.1.0" : tzPosix.c_str();
  setenv("TZ", tz, 1);
  tzset();
}

void init(const config_store::AppConfig& cfg) {
  g_cfg = cfg;
  applyTimezone(cfg.tzPosix);

  if (!g_previewBuf) {
    g_previewBuf = static_cast<uint8_t*>(
        heap_caps_malloc(kPreviewBitmapBytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  }

  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  if (!g_cfg.wifiSsid.isEmpty()) {
    WiFi.begin(g_cfg.wifiSsid.c_str(), g_cfg.wifiPass.c_str());
    g_lastWifiAttemptMs = millis();
  }
}

void applyConfig(const config_store::AppConfig& cfg) {
  const bool wifiChanged = (cfg.wifiSsid != g_cfg.wifiSsid) || (cfg.wifiPass != g_cfg.wifiPass);
  const bool hostChanged = (cfg.serverHost != g_cfg.serverHost) || (cfg.serverPort != g_cfg.serverPort);
  g_cfg = cfg;
  applyTimezone(cfg.tzPosix);

  if (wifiChanged) {
    WiFi.disconnect(false, false);
    WiFi.mode(WIFI_STA);
    if (!g_cfg.wifiSsid.isEmpty()) {
      WiFi.begin(g_cfg.wifiSsid.c_str(), g_cfg.wifiPass.c_str());
      g_lastWifiAttemptMs = millis();
    }
  }
  if (hostChanged) {
    g_previewValid = false;
    g_previewJobKey = "";
  }
}

void ensureWifiSta(uint32_t nowMs) {
  if (g_cfg.wifiSsid.isEmpty()) {
    return;
  }
  if (WiFi.status() == WL_CONNECTED) {
    ensureUdpListener();
    return;
  }
  if (g_udpBound) {
    g_notifyUdp.stop();
    g_udpBound = false;
  }
  if (nowMs - g_lastWifiAttemptMs >= 10000) {
    g_lastWifiAttemptMs = nowMs;
    WiFi.mode(WIFI_STA);
    WiFi.begin(g_cfg.wifiSsid.c_str(), g_cfg.wifiPass.c_str());
  }
}

bool isWifiConnected() { return WiFi.status() == WL_CONNECTED; }

String localIpString() {
  if (WiFi.status() != WL_CONNECTED) {
    return "";
  }
  return WiFi.localIP().toString();
}

int32_t wifiRssi() {
  return WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : -100;
}

bool pollUdpWakeup(uint32_t nowMs) {
  (void)nowMs;
  if (!g_udpBound) {
    return false;
  }
  bool triggered = false;
  int packetSize = g_notifyUdp.parsePacket();
  while (packetSize > 0) {
    char buf[320];
    const int n = g_notifyUdp.read(buf, sizeof(buf) - 1);
    if (n > 0) {
      buf[n] = '\0';
      JsonDocument doc;
      if (!deserializeJson(doc, buf, static_cast<size_t>(n))) {
        const int ver = doc["z1_event"] | 0;
        const uint32_t seq = doc["seq"] | 0u;
        const String boot = String(doc["boot"] | "");
        if (ver == 1 && seq > 0) {
          if (boot != g_lastNotifyBoot || seq > g_lastNotifySeq) {
            g_lastNotifyBoot = boot;
            g_lastNotifySeq = seq;
            triggered = true;
          }
        }
      }
    }
    packetSize = g_notifyUdp.parsePacket();
  }
  return triggered;
}

bool pollSummaryNow(uint32_t nowMs) {
  const String base = buildBaseUrl();
  if (!isWifiConnected() || base.isEmpty()) {
    g_state.online = false;
    return false;
  }

  HTTPClient http;
  http.setReuse(false);
  http.setConnectTimeout(2500);
  http.setTimeout(3000);
  const char* hdrKeys[1] = {"Date"};
  http.collectHeaders(hdrKeys, 1);

  if (!http.begin(base + "/api/monitor/summary")) {
    g_state.online = false;
    return false;
  }
  http.addHeader("X-Z1-UI", "0");
  http.addHeader("X-Z1-FW-Version", kFirmwareVersion);
  http.addHeader("X-Z1-Device", "touch7");
  http.addHeader("X-Z1-Notify-Port", String(kNotifyUdpPort));

  const int code = http.GET();
  if (code != 200) {
    http.end();
    g_state.online = false;
    return false;
  }

  const String dateHdr = http.header("Date");
  if (!dateHdr.isEmpty()) {
    int64_t ep = 0;
    if (parseHttpDateHeader(dateHdr, ep)) {
      g_syncedEpochSec = ep;
      g_syncedAtMs = nowMs;
    }
  }

  const String body = http.getString();
  http.end();

  if (!parseSummaryPayload(body, nowMs)) {
    g_state.online = false;
    return false;
  }
  return true;
}

bool sendMachineAction(const char* apiAction, String& msgOut) {
  const String base = buildBaseUrl();
  if (!isWifiConnected() || base.isEmpty()) {
    msgOut = "OFFLINE";
    return false;
  }

  HTTPClient http;
  http.setReuse(false);
  http.setConnectTimeout(2500);
  http.setTimeout(3000);
  if (!http.begin(base + "/api/monitor/machine-action")) {
    msgOut = "CONNECT ERR";
    return false;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Z1-UI", "0");
  http.addHeader("X-Z1-FW-Version", kFirmwareVersion);
  http.addHeader("X-Z1-Device", "touch7");

  String payload = String("{\"action\":\"") + apiAction + "\"}";
  const int code = http.POST(payload);
  http.end();

  if (code == 200) {
    msgOut = "OK";
    pollSummaryNow(millis());
    return true;
  }
  if (code == 409) {
    msgOut = "CNC BUSY/OFFLINE";
    return false;
  }
  msgOut = String("HTTP ") + String(code);
  return false;
}

bool sendJog(bool hasDx, float dx, bool hasDy, float dy, bool hasDz, float dz,
             float feedMmMin, bool pollAfter, String& msgOut) {
  const String base = buildBaseUrl();
  if (!isWifiConnected() || base.isEmpty()) {
    msgOut = "OFFLINE";
    return false;
  }

  JsonDocument doc;
  doc["action"] = "jog";
  if (hasDx) doc["dx"] = dx;
  if (hasDy) doc["dy"] = dy;
  if (hasDz) doc["dz"] = dz;
  doc["feed"] = feedMmMin;
  String payload;
  serializeJson(doc, payload);

  HTTPClient http;
  http.setReuse(false);
  http.setConnectTimeout(1000);
  http.setTimeout(1500);
  if (!http.begin(base + "/api/monitor/machine-action")) {
    msgOut = "CONNECT ERR";
    return false;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Z1-UI", "0");
  http.addHeader("X-Z1-FW-Version", kFirmwareVersion);
  http.addHeader("X-Z1-Device", "touch7");

  const int code = http.POST(payload);
  http.end();

  if (code == 200) {
    msgOut = "OK";
    if (pollAfter) {
      pollSummaryNow(millis());
    }
    return true;
  }
  if (code == 409) {
    msgOut = "IDLE/HOLD ONLY";
    return false;
  }
  msgOut = String("HTTP ") + String(code);
  return false;
}

bool sendGoto(bool hasX, float x, bool hasY, float y, bool hasZ, float z,
              float feedMmMin, String& msgOut) {
  const String base = buildBaseUrl();
  if (!isWifiConnected() || base.isEmpty()) {
    msgOut = "OFFLINE";
    return false;
  }

  JsonDocument doc;
  doc["action"] = "goto";
  if (hasX) doc["x"] = x;
  if (hasY) doc["y"] = y;
  if (hasZ) doc["z"] = z;
  doc["feed"] = feedMmMin;
  String payload;
  serializeJson(doc, payload);

  HTTPClient http;
  http.setReuse(false);
  http.setConnectTimeout(2000);
  http.setTimeout(2500);
  if (!http.begin(base + "/api/monitor/machine-action")) {
    msgOut = "CONNECT ERR";
    return false;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Z1-UI", "0");
  http.addHeader("X-Z1-FW-Version", kFirmwareVersion);
  http.addHeader("X-Z1-Device", "touch7");

  const int code = http.POST(payload);
  http.end();

  if (code == 200) {
    msgOut = "OK";
    pollSummaryNow(millis());
    return true;
  }
  if (code == 409) {
    msgOut = "IDLE/HOLD ONLY";
    return false;
  }
  msgOut = String("HTTP ") + String(code);
  return false;
}

bool sendQuickMove(const char* target, String& msgOut) {
  const String base = buildBaseUrl();
  if (!isWifiConnected() || base.isEmpty()) {
    msgOut = "OFFLINE";
    return false;
  }
  if (!target || !target[0]) {
    msgOut = "INVALID TARGET";
    return false;
  }

  JsonDocument doc;
  doc["action"] = "quick_move";
  doc["target"] = target;
  String payload;
  serializeJson(doc, payload);

  HTTPClient http;
  http.setReuse(false);
  http.setConnectTimeout(2000);
  http.setTimeout(2500);
  if (!http.begin(base + "/api/monitor/machine-action")) {
    msgOut = "CONNECT ERR";
    return false;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Z1-UI", "0");
  http.addHeader("X-Z1-FW-Version", kFirmwareVersion);
  http.addHeader("X-Z1-Device", "touch7");

  const int code = http.POST(payload);
  http.end();

  if (code == 200) {
    msgOut = "OK";
    pollSummaryNow(millis());
    return true;
  }
  if (code == 409) {
    msgOut = "IDLE/HOLD ONLY";
    return false;
  }
  msgOut = String("HTTP ") + String(code);
  return false;
}

bool fetchPreviewBitmapNow() {
  if (!g_previewBuf || !isWifiConnected()) {
    return false;
  }
  const String base = buildBaseUrl();
  if (base.isEmpty()) {
    return false;
  }

  HTTPClient http;
  http.setReuse(false);
  http.setConnectTimeout(2500);
  http.setTimeout(5000);
  if (!http.begin(base + "/api/monitor/eink.bin?view=preview&show_pos=0")) {
    return false;
  }
  http.addHeader("X-Z1-UI", "0");
  http.addHeader("X-Z1-FW-Version", kFirmwareVersion);
  http.addHeader("X-Z1-Device", "touch7");
  const int code = http.GET();
  if (code != 200) {
    http.end();
    return false;
  }

  WiFiClient* stream = http.getStreamPtr();
  size_t total = 0;
  const uint32_t startMs = millis();
  while (total < kPreviewBitmapBytes && (millis() - startMs) < 4500) {
    const int avail = stream->available();
    if (avail > 0) {
      const size_t want = kPreviewBitmapBytes - total;
      const size_t chunk = static_cast<size_t>(avail) < want ? static_cast<size_t>(avail) : want;
      const int got = stream->readBytes(g_previewBuf + total, chunk);
      if (got > 0) {
        total += static_cast<size_t>(got);
      }
    } else if (!http.connected()) {
      break;
    } else {
      delay(2);
    }
  }
  http.end();

  if (total == kPreviewBitmapBytes) {
    g_previewValid = true;
    g_previewJobKey = g_state.jobTitle;
    return true;
  }
  return false;
}

bool tickLocal1Hz(uint32_t nowMs) {
  if (nowMs - g_lastTickMs < 1000) {
    return false;
  }
  const uint32_t elapsedSteps = (nowMs - g_lastTickMs) / 1000;
  g_lastTickMs += elapsedSteps * 1000;

  if (g_state.online && g_state.machineConnected && g_state.state == "Run" && !g_state.tcWait) {
    const int step = static_cast<int>(elapsedSteps);
    g_state.elapSec += step;
    if (g_state.remSec > 0) {
      g_state.remSec = (g_state.remSec > step) ? (g_state.remSec - step) : 0;
    }
    if (g_state.tcHas && g_state.tcEtaSec > 0) {
      g_state.tcEtaSec = (g_state.tcEtaSec > step) ? (g_state.tcEtaSec - step) : 0;
    }
    if (g_state.spHas && g_state.spEtaSec > 0) {
      g_state.spEtaSec = (g_state.spEtaSec > step) ? (g_state.spEtaSec - step) : 0;
    }
  }
  return true;
}

const MonitorState& state() { return g_state; }
bool hasPreviewBitmap() { return g_previewValid && g_previewBuf != nullptr; }
const uint8_t* previewBitmap() { return g_previewBuf; }
const String& previewJobKey() { return g_previewJobKey; }

bool hasWallClock() { return g_syncedEpochSec > 1700000000LL; }

int64_t currentEpochSec(uint32_t nowMs) {
  if (!hasWallClock()) {
    return 0;
  }
  return g_syncedEpochSec + static_cast<int64_t>((nowMs - g_syncedAtMs) / 1000);
}

String formatWallClock(int64_t epochSec) {
  if (epochSec <= 1700000000LL) {
    return "--:--";
  }
  const time_t t = static_cast<time_t>(epochSec);
  struct tm lt = {};
  localtime_r(&t, &lt);
  int h12 = lt.tm_hour % 12;
  if (h12 == 0) h12 = 12;
  const char* ampm = (lt.tm_hour >= 12) ? "PM" : "AM";
  char buf[16];
  std::snprintf(buf, sizeof(buf), "%d:%02d %s", h12, lt.tm_min, ampm);
  return String(buf);
}

String formatDuration(int totalSec) {
  if (totalSec < 0) totalSec = 0;
  const int h = totalSec / 3600;
  const int m = (totalSec % 3600) / 60;
  const int s = totalSec % 60;
  char buf[20];
  if (h > 0) {
    std::snprintf(buf, sizeof(buf), "%d:%02d:%02d", h, m, s);
  } else {
    std::snprintf(buf, sizeof(buf), "%02d:%02d", m, s);
  }
  return String(buf);
}

String formatOfflineAge(uint32_t nowMs) {
  if (!g_state.everSynced) {
    return "OFFLINE";
  }
  const uint32_t ageSec = (nowMs - g_state.lastSyncMs) / 1000;
  char buf[24];
  if (ageSec < 60) {
    std::snprintf(buf, sizeof(buf), "OFFLINE %us", static_cast<unsigned>(ageSec));
  } else if (ageSec < 3600) {
    std::snprintf(buf, sizeof(buf), "OFFLINE %um", static_cast<unsigned>(ageSec / 60));
  } else {
    std::snprintf(buf, sizeof(buf), "OFFLINE %uh", static_cast<unsigned>(ageSec / 3600));
  }
  return String(buf);
}

} // namespace z1_client
