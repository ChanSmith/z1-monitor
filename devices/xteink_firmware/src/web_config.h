#pragma once
// ============================================================================
// web_config.h — On-Demand Wireless Web Configuration Mode (LAN + SoftAP)
//
// Safety & Power Design:
//   - STRICTLY configuration-only: NO OTA firmware upload (`Update.begin()` is
//     never included or called) so dual-boot CrossPoint in the other OTA slot
//     can never be overwritten.
//   - Zero background overhead in normal monitoring: `WebServer` is allocated
//     ONLY while inside Web Config Mode and destroyed cleanly on exit/timeout.
//   - Physical-access security:
//       * LAN mode (`WIFI_STA`): generates a fresh 6-char one-time PIN shown
//         ONLY on the Xteink E-Ink screen and required by `POST /save`.
//       * AP mode (`WIFI_AP`): starts WPA2 SoftAP `"Z1-Monitor-Setup"` with a
//         fresh 8-char random password shown ONLY on the Xteink E-Ink screen.
//   - Auto-exit after 10 minutes (600 s) of no HTTP or touch/button activity.
// ============================================================================

#include <Arduino.h>
#include <WebServer.h>
#include <WiFi.h>
#include <esp_system.h>

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <memory>
#include <string>

#include "config_store.h"

namespace web_config {

static constexpr const char* kApSsid = "Z1-Monitor-Setup";
static constexpr uint32_t kAutoExitTimeoutMs = 600000UL;  // 10 minutes

namespace detail {

// Unambiguous uppercase alphanumeric alphabet (excludes 0/O, 1/I/L)
static constexpr char kCodeAlphabet[] = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
static constexpr size_t kCodeAlphabetLen = sizeof(kCodeAlphabet) - 1;  // 32

inline std::string generateRandomCode(size_t len) {
  std::string out;
  out.reserve(len);
  for (size_t i = 0; i < len; ++i) {
    const uint32_t r = esp_random();
    out.push_back(kCodeAlphabet[r % kCodeAlphabetLen]);
  }
  return out;
}

inline std::string htmlEscape(const std::string& s) {
  std::string out;
  out.reserve(s.size() + 8);
  for (char c : s) {
    switch (c) {
      case '&':
        out += "&amp;";
        break;
      case '<':
        out += "&lt;";
        break;
      case '>':
        out += "&gt;";
        break;
      case '"':
        out += "&quot;";
        break;
      case '\'':
        out += "&#39;";
        break;
      default:
        out.push_back(c);
        break;
    }
  }
  return out;
}

inline bool equalsIgnoreCaseTrimmed(const std::string& a, const std::string& b) {
  const std::string ta = config_store::detail::trimCopy(a);
  const std::string tb = config_store::detail::trimCopy(b);
  if (ta.size() != tb.size()) return false;
  for (size_t i = 0; i < ta.size(); ++i) {
    if (std::toupper(static_cast<unsigned char>(ta[i])) !=
        std::toupper(static_cast<unsigned char>(tb[i]))) {
      return false;
    }
  }
  return true;
}

inline void appendOption(std::string& html, const char* value, const char* label, bool selected) {
  html += "<option value=\"";
  html += value;
  html += "\"";
  if (selected) html += " selected";
  html += ">";
  html += label;
  html += "</option>";
}

}  // namespace detail

class Manager {
 public:
  using ApplyPrefsFn = std::function<void()>;

  bool isActive() const { return active_; }
  bool isApMode() const { return apMode_; }
  bool screenDirty() const { return screenDirty_; }
  void clearScreenDirty() { screenDirty_ = false; }
  bool shouldExitNow() const { return exitReady_; }
  bool wifiChanged() const { return wifiChanged_; }
  bool savedApplied() const { return savedApplied_; }

  const char* apSsid() const { return kApSsid; }
  const std::string& apPassword() const { return apPassword_; }
  const std::string& sessionPin() const { return sessionPin_; }
  const std::string& url() const { return url_; }
  const std::string& statusLine() const { return statusLine_; }

  uint32_t remainingSeconds() const {
    if (!active_) return 0;
    const uint32_t elapsed = millis() - lastActivityMs_;
    if (elapsed >= kAutoExitTimeoutMs) return 0;
    return (kAutoExitTimeoutMs - elapsed + 999UL) / 1000UL;
  }

  void touchActivity() { lastActivityMs_ = millis(); }

  void begin(config_store::Store* store, config_store::MonitorConfig* cfg,
             config_store::RuntimePrefs* prefs, bool hasFrontlight, ApplyPrefsFn onApplyPrefs) {
    store_ = store;
    cfg_ = cfg;
    prefs_ = prefs;
    hasFrontlight_ = hasFrontlight;
    onApplyPrefs_ = std::move(onApplyPrefs);

    active_ = true;
    exitReady_ = false;
    pendingExit_ = false;
    wifiChanged_ = false;
    savedApplied_ = false;
    lastActivityMs_ = millis();

    if (WiFi.status() == WL_CONNECTED) {
      startLanMode();
    } else {
      startApMode("Waiting for browser...");
    }
  }

  void switchToApMode() {
    if (!active_) return;
    touchActivity();
    stopServerOnly();
    WiFi.disconnect(false);
    delay(60);
    startApMode("Switched to standalone AP mode.");
  }

  bool tryLanWifiMode() {
    if (!active_ || !cfg_ || !cfg_->hasWifi()) return false;
    touchActivity();
    stopServerOnly();
    if (apMode_) {
      WiFi.softAPdisconnect(true);
      apMode_ = false;
    }

    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);
    WiFi.begin(cfg_->ssid.c_str(), cfg_->password.c_str());

    const uint32_t t0 = millis();
    while (WiFi.status() != WL_CONNECTED && (millis() - t0) < 7000) {
      delay(50);
    }

    if (WiFi.status() == WL_CONNECTED) {
      startLanMode();
      statusLine_ = "Connected to LAN Wi-Fi.";
      screenDirty_ = true;
      return true;
    }

    startApMode("Wi-Fi connect failed. Stayed in AP.");
    return false;
  }

  void tick() {
    if (!active_) return;
    if (server_) {
      server_->handleClient();
    }
    const uint32_t now = millis();
    if (pendingExit_ && static_cast<int32_t>(now - pendingExitAtMs_) >= 0) {
      exitReady_ = true;
      return;
    }
    if ((now - lastActivityMs_) >= kAutoExitTimeoutMs) {
      statusLine_ = "Config timed out (10m). Exiting...";
      exitReady_ = true;
    }
  }

  void stop() {
    stopServerOnly();
    if (apMode_) {
      WiFi.softAPdisconnect(true);
      apMode_ = false;
    }
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(true);
    active_ = false;
    pendingExit_ = false;
    exitReady_ = false;
    screenDirty_ = false;
  }

 private:
  config_store::Store* store_ = nullptr;
  config_store::MonitorConfig* cfg_ = nullptr;
  config_store::RuntimePrefs* prefs_ = nullptr;
  bool hasFrontlight_ = false;
  ApplyPrefsFn onApplyPrefs_;

  std::unique_ptr<WebServer> server_;
  bool active_ = false;
  bool apMode_ = false;
  bool screenDirty_ = false;
  bool pendingExit_ = false;
  bool exitReady_ = false;
  bool wifiChanged_ = false;
  bool savedApplied_ = false;
  uint32_t pendingExitAtMs_ = 0;
  uint32_t lastActivityMs_ = 0;

  std::string sessionPin_;
  std::string apPassword_;
  std::string url_;
  std::string statusLine_;

  void stopServerOnly() {
    if (server_) {
      server_->stop();
      server_.reset();
    }
  }

  void startLanMode() {
    stopServerOnly();
    apMode_ = false;
    apPassword_.clear();
    sessionPin_ = detail::generateRandomCode(6);
    WiFi.setSleep(false);  // Responsive HTTP while in Web Config Mode
    url_ = std::string("http://") + WiFi.localIP().toString().c_str() + "/";
    statusLine_ = "Waiting for browser...";
    startHttpServer();
    screenDirty_ = true;
  }

  void startApMode(const char* statusMsg) {
    stopServerOnly();
    apMode_ = true;
    sessionPin_.clear();
    apPassword_ = detail::generateRandomCode(8);
    WiFi.persistent(false);
    WiFi.mode(WIFI_AP);
    WiFi.setSleep(false);
    WiFi.softAP(kApSsid, apPassword_.c_str());
    delay(120);
    IPAddress ip = WiFi.softAPIP();
    if (ip == IPAddress(0, 0, 0, 0)) {
      url_ = "http://192.168.4.1/";
    } else {
      url_ = std::string("http://") + ip.toString().c_str() + "/";
    }
    statusLine_ = statusMsg ? statusMsg : "Waiting for browser...";
    startHttpServer();
    screenDirty_ = true;
  }

  void startHttpServer() {
    server_.reset(new WebServer(80));
    server_->on("/", HTTP_GET, [this]() { handleGetRoot(); });
    server_->on("/save", HTTP_POST, [this]() { handlePostSave(); });
    server_->on("/exit", HTTP_POST, [this]() { handlePostExit(); });
    server_->onNotFound([this]() {
      touchActivity();
      server_->sendHeader("Location", "/", true);
      server_->send(302, "text/plain", "Redirecting to config...");
    });
    server_->begin();
  }

  void sendNoCacheHeaders() {
    server_->sendHeader("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0");
    server_->sendHeader("Pragma", "no-cache");
  }

  std::string buildPageHeader(const char* title) const {
    std::string h;
    h.reserve(1024);
    h += "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">";
    h += "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">";
    h += "<title>";
    h += title;
    h += "</title><style>"
         "*{box-sizing:border-box}"
         "body{margin:0;padding:16px;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;"
         "background:#111418;color:#e8edf2;line-height:1.4}"
         ".wrap{max-width:480px;margin:0 auto}"
         "h1{font-size:1.25rem;margin:0 0 4px}"
         ".sub{font-size:.85rem;color:#9aa6b2;margin:0 0 14px}"
         ".card{background:#1b2028;border:1px solid #2d3542;border-radius:10px;padding:14px;margin-bottom:12px}"
         ".card h2{font-size:.92rem;text-transform:uppercase;letter-spacing:.05em;color:#8fb8ff;margin:0 0 10px}"
         "label{display:block;font-size:.85rem;color:#c9d2dc;margin:8px 0 4px}"
         "input,select{width:100%;padding:10px 11px;border-radius:7px;border:1px solid #394353;"
         "background:#111418;color:#f1f5f9;font-size:.95rem}"
         "input:focus,select:focus{outline:none;border-color:#5b9bff}"
         ".row{display:grid;grid-template-columns:1fr 1fr;gap:10px}"
         ".hint{font-size:.78rem;color:#8b97a6;margin-top:3px}"
         ".pinbox{border:1px solid #5b9bff;background:#132033}"
         ".btn{display:block;width:100%;padding:12px;border:0;border-radius:8px;font-size:1rem;"
         "font-weight:600;cursor:pointer;text-align:center;text-decoration:none}"
         ".btn-primary{background:#3b82f6;color:#fff;margin-bottom:10px}"
         ".btn-sec{background:#28313e;color:#d6dee8;border:1px solid #3c4758}"
         ".err{background:#3b181c;border:1px solid #b93848;color:#ffd5da;padding:12px;border-radius:8px;margin-bottom:12px}"
         ".ok{background:#133122;border:1px solid #2d8a5b;color:#d2f7e3;padding:14px;border-radius:8px;margin-bottom:12px}"
         "</style></head><body><div class=\"wrap\">";
    return h;
  }

  void handleGetRoot() {
    touchActivity();
    if (!cfg_ || !prefs_) {
      server_->send(500, "text/plain", "Config unavailable");
      return;
    }

    std::string html = buildPageHeader("Z1 Monitor - Device Config");
    html += "<h1>Makera Z1 E-Ink Monitor</h1><p class=\"sub\">";
    html += apMode_ ? "Standalone Setup AP (192.168.4.1)" : "LAN Web Config Mode";
    html += " &middot; Settings sync to NVS";
    html += " &amp; MicroSD</p>";

    html += "<form method=\"POST\" action=\"/save\">";

    // Network & Server card
    html += "<div class=\"card\"><h2>Network &amp; Z1 Server</h2>";
    html += "<label for=\"ssid\">Wi-Fi SSID</label>";
    html += "<input id=\"ssid\" name=\"ssid\" type=\"text\" maxlength=\"64\" value=\"";
    html += detail::htmlEscape(cfg_->ssid);
    html += "\" placeholder=\"Workshop Wi-Fi name\">";

    html += "<label for=\"password\">Wi-Fi Password</label>";
    html += "<input id=\"password\" name=\"password\" type=\"password\" maxlength=\"64\" "
            "autocomplete=\"new-password\" placeholder=\"Leave blank to keep current\">";

    std::string curUrl;
    if (!cfg_->host.empty()) {
      char buf[160];
      std::snprintf(buf, sizeof(buf), "http://%s:%u", cfg_->host.c_str(), cfg_->port);
      curUrl = buf;
    }
    html += "<label for=\"server_url\">Z1 Monitor Server URL</label>";
    html += "<input id=\"server_url\" name=\"server_url\" type=\"text\" maxlength=\"128\" required value=\"";
    html += detail::htmlEscape(curUrl);
    html += "\" placeholder=\"http://192.168.1.100:8421\">";
    html += "<div class=\"hint\">PC running Z1 Monitor (default port 8421).</div>";

    html += "<div class=\"row\"><div><label for=\"poll_mode\">Poll Mode</label>"
            "<select id=\"poll_mode\" name=\"poll_mode\">";
    detail::appendOption(html, "0", "Fixed Interval", !prefs_->pollDynamic);
    detail::appendOption(html, "1", "Dynamic (% Remaining)", prefs_->pollDynamic);
    html += "</select></div><div><label for=\"poll_dyn_div\">Dynamic Fraction</label>"
            "<select id=\"poll_dyn_div\" name=\"poll_dyn_div\">";
    static constexpr uint8_t kDynDivOpts[] = {2, 3, 4, 5, 10};
    static const char* const kDynDivLbls[] = {
        "1/2 (50% remaining)", "1/3 (33% remaining)", "1/4 (25% remaining)",
        "1/5 (20% remaining)", "1/10 (10% remaining)"};
    for (size_t i = 0; i < 5; ++i) {
      char vbuf[12];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(kDynDivOpts[i]));
      detail::appendOption(html, vbuf, kDynDivLbls[i], prefs_->pollDynDiv == kDynDivOpts[i]);
    }
    html += "</select></div></div>";

    const uint32_t curPollSec = std::max<uint32_t>(10, (prefs_->pollMs + 500UL) / 1000UL);
    html += "<div class=\"row\"><div><label for=\"poll_sec\">Fixed Poll Rate</label>"
            "<select id=\"poll_sec\" name=\"poll_sec\">";
    static constexpr uint32_t kPollOpts[] = {10, 30, 60, 300, 600, 1800, 3600, 7200, 14400, 28800};
    static const char* const kPollLbls[] = {
        "10 seconds", "30 seconds (Default)", "1 minute", "5 minutes", "10 minutes",
        "30 minutes", "1 hour", "2 hours", "4 hours", "8 hours"};
    bool pollMatched = false;
    for (size_t i = 0; i < 10; ++i) {
      const bool sel = (curPollSec == kPollOpts[i]);
      if (sel) pollMatched = true;
      char vbuf[16];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(kPollOpts[i]));
      detail::appendOption(html, vbuf, kPollLbls[i], sel);
    }
    if (!pollMatched) {
      char vbuf[16], lbuf[32];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(curPollSec));
      std::snprintf(lbuf, sizeof(lbuf), "%u seconds (Custom)", static_cast<unsigned>(curPollSec));
      detail::appendOption(html, vbuf, lbuf, true);
    }
    html += "</select></div><div><label for=\"screen_refresh_sec\">Screen Refresh (Local)</label>"
            "<select id=\"screen_refresh_sec\" name=\"screen_refresh_sec\">";
    static constexpr uint16_t kScrRefOpts[] = {0, 10, 30, 60, 300, 600, 1800};
    static const char* const kScrRefLbls[] = {
        "Off (poll only)", "10 seconds", "30 seconds", "1 minute (Default)",
        "5 minutes", "10 minutes", "30 minutes"};
    bool scrMatched = false;
    for (size_t i = 0; i < 7; ++i) {
      const bool sel = (prefs_->screenRefreshSec == kScrRefOpts[i]);
      if (sel) scrMatched = true;
      char vbuf[16];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(kScrRefOpts[i]));
      detail::appendOption(html, vbuf, kScrRefLbls[i], sel);
    }
    if (!scrMatched) {
      char vbuf[16], lbuf[32];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(prefs_->screenRefreshSec));
      std::snprintf(lbuf, sizeof(lbuf), "%us (Custom)", static_cast<unsigned>(prefs_->screenRefreshSec));
      detail::appendOption(html, vbuf, lbuf, true);
    }
    html += "</select></div></div>";
    html += "<div class=\"hint\">Local screen refresh updates remaining time without Wi-Fi or waking the frontlight.</div>";

    html += "<label for=\"cam_poll_sec\">Camera Auto-Refresh</label><select id=\"cam_poll_sec\" name=\"cam_poll_sec\">";
    static constexpr uint16_t kCamPollOpts[] = {0, 30, 60, 120, 300};
    static const char* const kCamPollLbls[] = {
        "Manual Only (Off)", "30s", "1m", "2m", "5m"};
    bool camPollMatched = false;
    for (size_t i = 0; i < 5; ++i) {
      const bool sel = (prefs_->camPollSec == kCamPollOpts[i]);
      if (sel) camPollMatched = true;
      char vbuf[16];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(kCamPollOpts[i]));
      detail::appendOption(html, vbuf, kCamPollLbls[i], sel);
    }
    if (!camPollMatched) {
      char vbuf[16], lbuf[32];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(prefs_->camPollSec));
      std::snprintf(lbuf, sizeof(lbuf), "%us (Custom)", static_cast<unsigned>(prefs_->camPollSec));
      detail::appendOption(html, vbuf, lbuf, true);
    }
    html += "</select></div>";

    // Display & Frontlight card
    html += "<div class=\"card\"><h2>Display &amp; Frontlight</h2>";
    html += "<div class=\"row\"><div><label for=\"theme\">Theme</label><select id=\"theme\" name=\"theme\">";
    detail::appendOption(html, "light", "Light", !prefs_->darkMode);
    detail::appendOption(html, "dark", "Dark", prefs_->darkMode);
    html += "</select></div><div><label for=\"orientation\">Orientation</label><select id=\"orientation\" name=\"orientation\">";
    detail::appendOption(html, "0", "0&deg; (Normal)", prefs_->orientation == 0);
    detail::appendOption(html, "1", "180&deg; (Flipped)", prefs_->orientation != 0);
    html += "</select></div></div>";

    html += "<label for=\"frontlight_on\">Frontlight</label><select id=\"frontlight_on\" name=\"frontlight_on\">";
    detail::appendOption(html, "0", hasFrontlight_ ? "Off" : "Off (No frontlight on model)", !prefs_->frontlightOn);
    detail::appendOption(html, "1", "On", prefs_->frontlightOn);
    html += "</select>";

    char numBuf[16];
    html += "<div class=\"row\"><div><label for=\"brightness\">Brightness (0-100%)</label>";
    std::snprintf(numBuf, sizeof(numBuf), "%u", prefs_->frontlightOn ? prefs_->frontlightPct : 0);
    html += "<input id=\"brightness\" name=\"brightness\" type=\"number\" min=\"0\" max=\"100\" value=\"";
    html += numBuf;
    html += "\"></div><div><label for=\"warmth\">Warmth (0-100%)</label>";
    std::snprintf(numBuf, sizeof(numBuf), "%u", prefs_->warmthPct);
    html += "<input id=\"warmth\" name=\"warmth\" type=\"number\" min=\"0\" max=\"100\" value=\"";
    html += numBuf;
    html += "\"></div></div>";

    html += "<label for=\"show_pos\">Show XY Crosshair on Preview</label><select id=\"show_pos\" name=\"show_pos\">";
    detail::appendOption(html, "0", "Off (Static Preview)", !prefs_->showPreviewPos);
    detail::appendOption(html, "1", "On (Live XY Crosshair)", prefs_->showPreviewPos);
    html += "</select></div>";

    // Power & Machine Safety card
    html += "<div class=\"card\"><h2>Power &amp; Controls</h2><div class=\"row\"><div>";
    html += "<label for=\"light_timeout\">Light Off Timeout</label><select id=\"light_timeout\" name=\"light_timeout\">";
    static constexpr uint16_t kLtOpts[] = {30, 60, 120, 300, 0};
    static const char* const kLtLbls[] = {"30s", "60s (1m)", "120s (2m)", "300s (5m)", "Never"};
    for (size_t i = 0; i < 5; ++i) {
      char vbuf[16];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(kLtOpts[i]));
      detail::appendOption(html, vbuf, kLtLbls[i], prefs_->lightTimeoutSec == kLtOpts[i]);
    }
    html += "</select></div><div>";

    html += "<label for=\"sleep_timeout\">Idle No-Job Sleep Timeout</label><select id=\"sleep_timeout\" name=\"sleep_timeout\">";
    static constexpr uint16_t kSlpOpts[] = {5, 15, 30, 60, 120, 240, 0};
    static const char* const kSlpLbls[] = {
        "5 min", "15 min", "30 min", "1 hour", "2 hours (Default)", "4 hours", "Never"};
    bool slpMatched = false;
    for (size_t i = 0; i < 7; ++i) {
      const bool sel = (prefs_->sleepTimeoutMin == kSlpOpts[i]);
      if (sel) slpMatched = true;
      char vbuf[16];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(kSlpOpts[i]));
      detail::appendOption(html, vbuf, kSlpLbls[i], sel);
    }
    if (!slpMatched) {
      char vbuf[16], lbuf[32];
      std::snprintf(vbuf, sizeof(vbuf), "%u", static_cast<unsigned>(prefs_->sleepTimeoutMin));
      std::snprintf(lbuf, sizeof(lbuf), "%u min (Custom)", static_cast<unsigned>(prefs_->sleepTimeoutMin));
      detail::appendOption(html, vbuf, lbuf, true);
    }
    html += "</select></div></div>";

    html += "<label for=\"allow_actions\">Remote CNC Actions (Hold / Abort / Overrides)</label>"
            "<select id=\"allow_actions\" name=\"allow_actions\">";
    detail::appendOption(html, "0", "Disabled (Monitor Only)", !cfg_->allowMachineActions);
    detail::appendOption(html, "1", "Enabled (Confirmation Required)", cfg_->allowMachineActions);
    html += "</select>";
    html += "<label for=\"abort_mode\">Abort Confirmation Mode</label>"
            "<select id=\"abort_mode\" name=\"abort_mode\">";
    detail::appendOption(html, "0", "Double-Tap to Confirm", !prefs_->abortHoldMode);
    detail::appendOption(html, "1", "Hold 1.5s to Confirm", prefs_->abortHoldMode);
    html += "</select></div>";

    // Physical-access PIN card (LAN mode only)
    if (!apMode_) {
      html += "<div class=\"card pinbox\"><h2>Physical Access Verification</h2>";
      html += "<label for=\"pin\">6-Character Access PIN (shown on Xteink screen)</label>";
      html += "<input id=\"pin\" name=\"pin\" type=\"text\" maxlength=\"8\" required "
              "autocomplete=\"off\" autocapitalize=\"characters\" placeholder=\"Enter PIN\">";
      html += "</div>";
    }

    html += "<button class=\"btn btn-primary\" type=\"submit\">Save &amp; Apply Settings</button>";
    html += "</form>";
    html += "<form method=\"POST\" action=\"/exit\">"
            "<button class=\"btn btn-sec\" type=\"submit\">Exit Config Mode</button></form>";
    html += "</div></body></html>";

    sendNoCacheHeaders();
    server_->send(200, "text/html; charset=utf-8", html.c_str());
  }

  void sendErrorPage(int httpCode, const char* heading, const char* detailMsg) {
    std::string html = buildPageHeader(heading);
    html += "<h1>";
    html += heading;
    html += "</h1><div class=\"err\">";
    html += detailMsg;
    html += "</div><a class=\"btn btn-primary\" href=\"/\">Back to Settings</a></div></body></html>";
    sendNoCacheHeaders();
    server_->send(httpCode, "text/html; charset=utf-8", html.c_str());
  }

  void handlePostSave() {
    touchActivity();
    if (!store_ || !cfg_ || !prefs_) {
      sendErrorPage(500, "Internal Error", "Configuration store is unavailable.");
      return;
    }

    // 1. Verify 6-char PIN in LAN mode
    if (!apMode_) {
      const std::string submittedPin = server_->arg("pin").c_str();
      if (!detail::equalsIgnoreCaseTrimmed(submittedPin, sessionPin_)) {
        statusLine_ = "Invalid PIN entered!";
        screenDirty_ = true;
        sendErrorPage(403, "Invalid Access PIN",
                      "The Access PIN did not match. Check the 6-character PIN displayed on your Xteink screen and try again.");
        return;
      }
    }

    // 2. Parse & validate Server URL
    const std::string rawUrl = server_->arg("server_url").c_str();
    std::string newHost;
    uint16_t newPort = 8421;
    if (!config_store::detail::parseServerUrl(rawUrl, newHost, newPort)) {
      sendErrorPage(400, "Invalid Server URL",
                    "Please enter a valid Z1 Monitor server address, e.g. http://192.168.1.100:8421");
      return;
    }

    // 3. Parse Wi-Fi SSID & Password (blank password preserves existing password!)
    const std::string newSsid = config_store::detail::trimCopy(server_->arg("ssid").c_str());
    const std::string newPass = server_->arg("password").c_str();
    if (newSsid.size() > 64 || newPass.size() > 64) {
      sendErrorPage(400, "Invalid Wi-Fi Credentials", "Wi-Fi SSID and password must be 64 characters or less.");
      return;
    }

    const std::string prevSsid = cfg_->ssid;
    const std::string prevPass = cfg_->password;

    cfg_->host = newHost;
    cfg_->port = newPort;
    if (!newSsid.empty()) {
      cfg_->ssid = newSsid;
      cfg_->wifiSource = "Web Config";
    }
    if (!newPass.empty()) {
      cfg_->password = newPass;
    }

    wifiChanged_ = (cfg_->ssid != prevSsid) || (cfg_->password != prevPass);

    // 4. Parse Poll Mode, Poll Rate, Screen Refresh, Display, Frontlight, and Power settings
    if (server_->hasArg("poll_mode")) {
      prefs_->pollDynamic = (server_->arg("poll_mode") == "1");
      cfg_->pollDynamic = prefs_->pollDynamic;
    }
    if (server_->hasArg("poll_dyn_div")) {
      const int dv = static_cast<int>(std::strtol(server_->arg("poll_dyn_div").c_str(), nullptr, 10));
      prefs_->pollDynDiv = config_store::detail::clampPollDynDiv(dv);
      cfg_->pollDynDiv = prefs_->pollDynDiv;
    }
    if (server_->hasArg("poll_sec")) {
      const long sec = std::strtol(server_->arg("poll_sec").c_str(), nullptr, 10);
      prefs_->pollMs = config_store::detail::clampPollSecToMs(static_cast<double>(sec));
      cfg_->pollMs = prefs_->pollMs;
      cfg_->hasExplicitPoll = true;
    }
    if (server_->hasArg("screen_refresh_sec")) {
      const long sr = std::strtol(server_->arg("screen_refresh_sec").c_str(), nullptr, 10);
      prefs_->screenRefreshSec = config_store::detail::clampScreenRefreshSec(sr);
      cfg_->screenRefreshSec = prefs_->screenRefreshSec;
    }
    if (server_->hasArg("cam_poll_sec")) {
      const long cp = std::strtol(server_->arg("cam_poll_sec").c_str(), nullptr, 10);
      prefs_->camPollSec = static_cast<uint16_t>(std::max<long>(0, std::min<long>(3600, cp)));
    }

    if (server_->hasArg("frontlight_on")) {
      prefs_->frontlightOn = (server_->arg("frontlight_on") == "1");
    }
    if (server_->hasArg("brightness")) {
      const int br = std::max(0, std::min(100, static_cast<int>(std::strtol(server_->arg("brightness").c_str(), nullptr, 10))));
      if (br == 0) {
        prefs_->frontlightOn = false;
      } else {
        prefs_->frontlightPct = static_cast<uint8_t>(std::max(5, br));
      }
    }
    if (server_->hasArg("warmth")) {
      const int w = std::max(0, std::min(100, static_cast<int>(std::strtol(server_->arg("warmth").c_str(), nullptr, 10))));
      prefs_->warmthPct = static_cast<uint8_t>(w);
    }
    if (server_->hasArg("theme")) {
      prefs_->darkMode = (server_->arg("theme") == "dark");
    }
    if (server_->hasArg("orientation")) {
      prefs_->orientation = (server_->arg("orientation") == "1") ? 1 : 0;
    }
    if (server_->hasArg("light_timeout")) {
      const long lt = std::strtol(server_->arg("light_timeout").c_str(), nullptr, 10);
      prefs_->lightTimeoutSec = static_cast<uint16_t>(std::max<long>(0, std::min<long>(3600, lt)));
    }
    if (server_->hasArg("sleep_timeout")) {
      const long st = std::strtol(server_->arg("sleep_timeout").c_str(), nullptr, 10);
      prefs_->sleepTimeoutMin = static_cast<uint16_t>(std::max<long>(0, std::min<long>(720, st)));
    }
    if (server_->hasArg("show_pos")) {
      prefs_->showPreviewPos = (server_->arg("show_pos") == "1");
    }
    if (server_->hasArg("allow_actions")) {
      cfg_->allowMachineActions = (server_->arg("allow_actions") == "1");
    }
    if (server_->hasArg("abort_mode")) {
      prefs_->abortHoldMode = (server_->arg("abort_mode") == "1");
    }

    // 5. Persist to NVS AND atomically sync `/z1_monitor.json` on MicroSD if present
    bool sdSynced = false;
    store_->saveWebConfig(*cfg_, *prefs_, sdSynced);
    if (sdSynced) {
      cfg_->sdMounted = true;
      cfg_->configFileFound = true;
    }

    // 6. Apply hardware preferences immediately
    if (onApplyPrefs_) {
      onApplyPrefs_();
    }

    savedApplied_ = true;
    statusLine_ = "Settings saved! Reconnecting...";
    screenDirty_ = true;

    std::string html = buildPageHeader("Settings Saved");
    html += "<h1>Settings Saved</h1><div class=\"ok\">";
    html += "<strong>Configuration updated and applied.</strong><br><br>";
    html += "Server: <code>http://";
    html += detail::htmlEscape(cfg_->host);
    char pbuf[12];
    std::snprintf(pbuf, sizeof(pbuf), ":%u", cfg_->port);
    html += pbuf;
    html += "</code><br>Wi-Fi: <code>";
    html += detail::htmlEscape(cfg_->ssid.empty() ? "(not set)" : cfg_->ssid);
    html += "</code><br>Storage: NVS saved";
    html += sdSynced ? " + MicroSD <code>/z1_monitor.json</code> synced" : " (no MicroSD detected)";
    html += "</div><p class=\"sub\">Your Xteink is now exiting Web Config Mode and returning to live Z1 monitoring. You can close this tab.</p>";
    html += "</div></body></html>";

    sendNoCacheHeaders();
    server_->send(200, "text/html; charset=utf-8", html.c_str());

    pendingExit_ = true;
    pendingExitAtMs_ = millis() + 650;
  }

  void handlePostExit() {
    touchActivity();
    statusLine_ = "Exiting Web Config Mode...";
    screenDirty_ = true;

    std::string html = buildPageHeader("Exiting Config Mode");
    html += "<h1>Exiting Web Config Mode</h1><div class=\"ok\">"
            "Returning your Xteink to live Makera Z1 monitoring. You can close this tab."
            "</div></div></body></html>";
    sendNoCacheHeaders();
    server_->send(200, "text/html; charset=utf-8", html.c_str());

    pendingExit_ = true;
    pendingExitAtMs_ = millis() + 400;
  }
};

}  // namespace web_config
