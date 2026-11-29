#include "config_store.h"

#include <Preferences.h>
#include "display_hw.h"

namespace config_store {

namespace {
constexpr const char* kNvsNamespace = "z1touch7";

uint16_t clampPollSec(uint16_t s) {
  if (s <= 2) return 2;
  if (s <= 5) return 5;
  if (s <= 10) return 10;
  return 30;
}

uint16_t clampAutoOffSec(uint16_t s) {
  if (s == 0) return 0;
  if (s <= 60) return 60;
  if (s <= 300) return 300;
  return 900;
}

uint16_t clampSleepMin(uint16_t m) {
  if (m == 0) return 0;
  if (m <= 5) return 5;
  if (m <= 15) return 15;
  if (m <= 30) return 30;
  return 60;
}

uint8_t clampBrightnessPct(uint8_t pct) {
  if (pct < 15) return 15;
  if (pct > 100) return 100;
  return pct;
}
} // namespace

bool load(AppConfig& out) {
  Preferences prefs;
  if (!prefs.begin(kNvsNamespace, true)) {
    return false;
  }
  out.wifiSsid = prefs.getString("ssid", "");
  out.wifiPass = prefs.getString("pass", "");
  out.serverHost = prefs.getString("host", "");
  out.serverPort = prefs.getUShort("port", 8421);
  if (out.serverPort == 0) out.serverPort = 8421;
  out.pollSec = clampPollSec(prefs.getUShort("poll", 5));
  out.darkTheme = prefs.getBool("dark", true);
  out.rotation180 = prefs.getBool("rot180", false);
  out.brightnessPct = clampBrightnessPct(prefs.getUChar("bright", 100));
  out.autoOffSec = clampAutoOffSec(prefs.getUShort("aoff", 300));
  out.sleepMin = clampSleepMin(prefs.getUShort("slp_m", 30));
  out.showCrosshair = prefs.getBool("xy", true);
  out.abortHoldMode = prefs.getBool("ab_hld", false);
  out.tzPosix = prefs.getString("tz", "PST8PDT,M3.2.0,M11.1.0");
  if (out.tzPosix.isEmpty()) {
    out.tzPosix = "PST8PDT,M3.2.0,M11.1.0";
  }
  prefs.end();
  return true;
}

bool save(const AppConfig& cfg) {
  display_hw::ScopedRgbFlashGuard flashGuard;
  Preferences prefs;
  if (!prefs.begin(kNvsNamespace, false)) {
    return false;
  }
  prefs.putString("ssid", cfg.wifiSsid);
  prefs.putString("pass", cfg.wifiPass);
  prefs.putString("host", cfg.serverHost);
  prefs.putUShort("port", cfg.serverPort == 0 ? 8421 : cfg.serverPort);
  prefs.putUShort("poll", clampPollSec(cfg.pollSec));
  prefs.putBool("dark", cfg.darkTheme);
  prefs.putBool("rot180", cfg.rotation180);
  prefs.putUChar("bright", clampBrightnessPct(cfg.brightnessPct));
  prefs.putUShort("aoff", clampAutoOffSec(cfg.autoOffSec));
  prefs.putUShort("slp_m", clampSleepMin(cfg.sleepMin));
  prefs.putBool("xy", cfg.showCrosshair);
  prefs.putBool("ab_hld", cfg.abortHoldMode);
  prefs.putString("tz", cfg.tzPosix.isEmpty() ? "PST8PDT,M3.2.0,M11.1.0" : cfg.tzPosix);
  prefs.end();
  return true;
}

} // namespace config_store
