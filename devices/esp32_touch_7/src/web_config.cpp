#include "web_config.h"

#include <Update.h>
#include <WebServer.h>
#include <WiFi.h>
#include <esp_random.h>
#include "board_profile.h"
#include "display_hw.h"

namespace web_config {

namespace {

constexpr uint32_t kAutoExitMs = 10UL * 60UL * 1000UL; // 10 minutes

WebServer* g_server = nullptr;
config_store::AppConfig* g_cfg = nullptr;

bool g_active = false;
bool g_softApMode = false;
bool g_savedFlag = false;
bool g_exitRequested = false;
bool g_otaInProgress = false;
bool g_otaOk = false;
String g_otaError;

String g_secret;
String g_url;
uint32_t g_lastActivityMs = 0;

String randomCode(size_t len) {
  static constexpr char kAlphabet[] = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
  constexpr size_t kN = sizeof(kAlphabet) - 1;
  String out;
  out.reserve(len);
  for (size_t i = 0; i < len; ++i) {
    out += kAlphabet[esp_random() % kN];
  }
  return out;
}

String htmlEscape(const String& s) {
  String out;
  out.reserve(s.length() + 16);
  for (size_t i = 0; i < s.length(); ++i) {
    const char c = s[i];
    if (c == '&') out += "&amp;";
    else if (c == '<') out += "&lt;";
    else if (c == '>') out += "&gt;";
    else if (c == '"') out += "&quot;";
    else out += c;
  }
  return out;
}

bool checkPinAuthorized() {
  if (g_softApMode) {
    return true; // WPA2 password already protects SoftAP
  }
  if (!g_server) return false;
  if (g_server->hasArg("pin") && g_server->arg("pin").equalsIgnoreCase(g_secret)) {
    return true;
  }
  return false;
}

void touchActivity() { g_lastActivityMs = millis(); }

void handleRoot() {
  touchActivity();
  if (!g_server || !g_cfg) return;

  String h;
  h.reserve(4096);
  h += "<!DOCTYPE html><html><head><meta charset='utf-8'>"
       "<meta name='viewport' content='width=device-width,initial-scale=1'>"
       "<title>Z1 Touch Monitor Setup</title>"
       "<style>"
       "body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:18px;}"
       ".card{max-width:520px;margin:0 auto;background:#1e293b;border-radius:12px;padding:20px;box-shadow:0 8px 24px #0006;}"
       "h1{margin:0 0 6px;font-size:20px;color:#38bdf8;}"
       "p.sub{margin:0 0 16px;font-size:13px;color:#94a3b8;}"
       "label{display:block;font-size:13px;margin:10px 0 4px;color:#cbd5e1;}"
       "input,select{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#f8fafc;font-size:15px;}"
       ".row{display:flex;gap:10px;}.row>div{flex:1;}"
       "button{margin-top:16px;width:100%;padding:12px;border:0;border-radius:8px;font-size:15px;font-weight:700;cursor:pointer;}"
       ".btn-save{background:#10b981;color:#052e16;}"
       ".btn-ota{background:#334155;color:#e2e8f0;margin-top:10px;}"
       "hr{border:0;border-top:1px solid #334155;margin:20px 0;}"
       "</style></head><body><div class='card'>";
  h += "<h1>Makera Z1 Touch Monitor</h1><p class='sub'>";
  h += htmlEscape(board_profile::kBoardName);
  h += "</p><form method='POST' action='/save'>";

  if (!g_softApMode) {
    h += "<label>On-Screen 6-Char Security PIN (Required)</label>"
         "<input name='pin' required maxlength='8' autocomplete='off' placeholder='Enter PIN from display'>";
  }

  h += "<label>Wi-Fi SSID</label><input name='ssid' value='" + htmlEscape(g_cfg->wifiSsid) + "'>";
  h += "<label>Wi-Fi Password (leave blank to keep current)</label>"
       "<input name='pass' type='password' placeholder='••••••••'>";
  h += "<div class='row'><div><label>z1-monitor Server IP / Host</label>"
       "<input name='host' value='" + htmlEscape(g_cfg->serverHost) + "' placeholder='192.168.1.100'></div>"
       "<div style='max-width:120px'><label>Port</label>"
       "<input name='port' type='number' value='" + String(g_cfg->serverPort) + "'></div></div>";

  h += "<div class='row'><div><label>Poll Interval</label><select name='poll'>";
  const uint16_t polls[4] = {2, 5, 10, 30};
  for (uint16_t p : polls) {
    h += "<option value='" + String(p) + "'" + (g_cfg->pollSec == p ? " selected" : "") + ">" + String(p) + "s</option>";
  }
  h += "</select></div><div><label>Brightness (%)</label>"
       "<input name='bright' type='number' min='15' max='100' value='" + String(g_cfg->brightnessPct) + "'></div></div>";

  h += "<div class='row'><div><label>Screen Off (Touch Wake)</label><select name='aoff'>";
  const uint16_t aoffs[4] = {60, 300, 900, 0};
  const char* aoffNames[4] = {"1 min", "5 min", "15 min", "Never"};
  for (int i = 0; i < 4; ++i) {
    h += "<option value='" + String(aoffs[i]) + "'" + (g_cfg->autoOffSec == aoffs[i] ? " selected" : "") + ">" + aoffNames[i] + "</option>";
  }
  h += "</select></div><div><label>Deep Sleep (BOOT Wake)</label><select name='slp'>";
  const uint16_t slps[5] = {5, 15, 30, 60, 0};
  const char* slpNames[5] = {"5 min", "15 min", "30 min", "60 min", "Never"};
  for (int i = 0; i < 5; ++i) {
    h += "<option value='" + String(slps[i]) + "'" + (g_cfg->sleepMin == slps[i] ? " selected" : "") + ">" + slpNames[i] + "</option>";
  }
  h += "</select></div></div>";

  h += "<div class='row'><div><label>Theme</label><select name='theme'>"
       "<option value='dark'" + String(g_cfg->darkTheme ? " selected" : "") + ">Dark</option>"
       "<option value='light'" + String(!g_cfg->darkTheme ? " selected" : "") + ">Light</option>"
       "</select></div><div><label>Orientation</label><select name='rot'>"
       "<option value='0'" + String(!g_cfg->rotation180 ? " selected" : "") + ">0 deg</option>"
       "<option value='180'" + String(g_cfg->rotation180 ? " selected" : "") + ">180 deg</option>"
       "</select></div></div>";

  h += "<div class='row'><div><label>Abort Confirmation</label><select name='abmode'>"
       "<option value='2x'" + String(!g_cfg->abortHoldMode ? " selected" : "") + ">Double-Tap to Confirm</option>"
       "<option value='hold'" + String(g_cfg->abortHoldMode ? " selected" : "") + ">Hold 1.5s to Confirm</option>"
       "</select></div><div><label>POSIX Timezone</label>"
       "<input name='tz' value='" + htmlEscape(g_cfg->tzPosix) + "'></div></div>";
  h += "<button class='btn-save' type='submit'>Save Settings &amp; Exit Web Config</button></form>";

  h += "<hr><h1 style='font-size:16px'>Wireless Firmware Update (OTA)</h1>"
       "<form method='POST' action='/ota' enctype='multipart/form-data'>";
  if (!g_softApMode) {
    h += "<label>On-Screen Security PIN</label>"
         "<input name='pin' required maxlength='8' autocomplete='off' placeholder='Enter PIN from display'>";
  }
  h += "<label>Firmware Binary (.bin)</label><input type='file' name='firmware' accept='.bin' required>"
       "<button class='btn-ota' type='submit'>Upload &amp; Flash Firmware</button></form>";

  h += "</div></body></html>";
  g_server->send(200, "text/html", h);
}

void handleSave() {
  touchActivity();
  if (!g_server || !g_cfg) return;
  if (!checkPinAuthorized()) {
    g_server->send(403, "text/plain", "Invalid or missing security PIN.");
    return;
  }

  g_cfg->wifiSsid = g_server->arg("ssid");
  g_cfg->wifiSsid.trim();
  const String newPass = g_server->arg("pass");
  if (!newPass.isEmpty()) {
    g_cfg->wifiPass = newPass;
  }
  g_cfg->serverHost = g_server->arg("host");
  g_cfg->serverHost.trim();
  const int port = g_server->arg("port").toInt();
  g_cfg->serverPort = (port > 0 && port <= 65535) ? static_cast<uint16_t>(port) : 8421;
  g_cfg->pollSec = static_cast<uint16_t>(g_server->arg("poll").toInt());
  if (g_server->hasArg("bright")) {
    const int br = g_server->arg("bright").toInt();
    g_cfg->brightnessPct = static_cast<uint8_t>(br < 15 ? 15 : (br > 100 ? 100 : br));
  }
  g_cfg->autoOffSec = static_cast<uint16_t>(g_server->arg("aoff").toInt());
  if (g_server->hasArg("slp")) {
    g_cfg->sleepMin = static_cast<uint16_t>(g_server->arg("slp").toInt());
  }
  g_cfg->darkTheme = (g_server->arg("theme") != "light");
  g_cfg->rotation180 = (g_server->arg("rot").toInt() == 180);
  if (g_server->hasArg("abmode")) {
    g_cfg->abortHoldMode = (g_server->arg("abmode") == "hold");
  }
  const String tz = g_server->arg("tz");
  if (!tz.isEmpty()) {
    g_cfg->tzPosix = tz;
  }

  config_store::save(*g_cfg);
  g_savedFlag = true;
  g_exitRequested = true;

  g_server->send(200, "text/html",
                 "<!DOCTYPE html><html><body style='font-family:sans-serif;background:#0f172a;color:#e2e8f0;padding:24px'>"
                 "<h2>Saved!</h2><p>Exiting Web Config and returning to CNC Monitor...</p></body></html>");
}

void handleOtaUpload() {
  touchActivity();
  if (!g_server) return;
  HTTPUpload& upload = g_server->upload();

  if (upload.status == UPLOAD_FILE_START) {
    g_otaOk = false;
    g_otaError = "";
    if (!checkPinAuthorized()) {
      g_otaError = "Invalid security PIN";
      return;
    }
    g_otaInProgress = true;
    display_hw::shutdownRgbForReboot();
    if (!Update.begin(UPDATE_SIZE_UNKNOWN, U_FLASH)) {
      g_otaError = Update.errorString();
      g_otaInProgress = false;
    }
  } else if (upload.status == UPLOAD_FILE_WRITE) {
    if (g_otaInProgress) {
      if (Update.write(upload.buf, upload.currentSize) != upload.currentSize) {
        g_otaError = Update.errorString();
        g_otaInProgress = false;
      }
    }
  } else if (upload.status == UPLOAD_FILE_END) {
    if (g_otaInProgress) {
      if (Update.end(true)) {
        g_otaOk = true;
      } else {
        g_otaError = Update.errorString();
      }
      g_otaInProgress = false;
    }
  } else if (upload.status == UPLOAD_FILE_ABORTED) {
    Update.abort();
    g_otaInProgress = false;
    g_otaError = "Upload aborted";
  }
}

void handleOtaDone() {
  touchActivity();
  if (!g_server) return;
  if (g_otaOk) {
    g_server->send(200, "text/html",
                   "<!DOCTYPE html><html><body style='font-family:sans-serif;background:#0f172a;color:#10b981;padding:24px'>"
                   "<h2>Firmware Updated!</h2><p>Rebooting display...</p></body></html>");
    delay(400);
    ESP.restart();
  } else {
    g_server->send(400, "text/plain", String("OTA failed: ") + g_otaError);
    delay(300);
    ESP.restart();
  }
}

} // namespace

void start(config_store::AppConfig& cfg, uint32_t nowMs) {
  if (g_active) {
    return;
  }
  g_cfg = &cfg;
  g_savedFlag = false;
  g_exitRequested = false;
  g_lastActivityMs = nowMs;

  if (WiFi.status() == WL_CONNECTED) {
    g_softApMode = false;
    g_secret = randomCode(6);
    g_url = String("http://") + WiFi.localIP().toString() + "/";
  } else {
    g_softApMode = true;
    g_secret = randomCode(8);
    WiFi.mode(WIFI_AP);
    WiFi.softAP(board_profile::kApSsid, g_secret.c_str());
    delay(100);
    g_url = String("http://") + WiFi.softAPIP().toString() + "/";
  }

  g_server = new WebServer(80);
  g_server->on("/", HTTP_GET, handleRoot);
  g_server->on("/save", HTTP_POST, handleSave);
  g_server->on("/ota", HTTP_POST, handleOtaDone, handleOtaUpload);
  g_server->onNotFound([]() {
    if (g_server) {
      g_server->sendHeader("Location", "/");
      g_server->send(302, "text/plain", "");
    }
  });
  g_server->begin();
  g_active = true;
  Serial.printf("[webcfg] started (%s) url=%s secret=%s\n",
                g_softApMode ? "SoftAP" : "LAN", g_url.c_str(), g_secret.c_str());
}

void stop() {
  if (!g_active) {
    return;
  }
  if (g_server) {
    g_server->stop();
    delete g_server;
    g_server = nullptr;
  }
  if (g_softApMode) {
    WiFi.softAPdisconnect(true);
    WiFi.mode(WIFI_STA);
  }
  g_active = false;
  g_softApMode = false;
  g_exitRequested = false;
  Serial.println("[webcfg] stopped");
}

bool loop(uint32_t nowMs, bool& configSavedOut) {
  configSavedOut = false;
  if (!g_active) {
    return false;
  }
  if (g_server) {
    g_server->handleClient();
  }
  if (g_exitRequested || (nowMs - g_lastActivityMs >= kAutoExitMs)) {
    configSavedOut = g_savedFlag;
    stop();
    return true;
  }
  return false;
}

bool isActive() { return g_active; }

PortalInfo info(uint32_t nowMs) {
  PortalInfo pi;
  pi.active = g_active;
  pi.softApMode = g_softApMode;
  pi.ssid = g_softApMode ? String(board_profile::kApSsid) : WiFi.SSID();
  pi.url = g_url;
  pi.secret = g_secret;
  if (g_active) {
    const uint32_t elapsed = nowMs - g_lastActivityMs;
    pi.remainSec = (elapsed < kAutoExitMs) ? ((kAutoExitMs - elapsed) / 1000) : 0;
  }
  return pi;
}

} // namespace web_config
