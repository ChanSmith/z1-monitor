#pragma once

#include <Arduino.h>
#include <stdint.h>

namespace config_store {

struct AppConfig {
  String wifiSsid;
  String wifiPass;
  String serverHost;
  uint16_t serverPort = 8421;
  uint16_t pollSec = 5;        // 2, 5, 10, 30
  bool darkTheme = true;
  bool rotation180 = false;
  uint8_t brightnessPct = 100; // 15..100
  uint16_t autoOffSec = 300;   // 60, 300, 900, 0 (never) - backlight off, touch to wake
  uint16_t sleepMin = 30;      // 5, 15, 30, 60, 0 (never) - deep sleep, BOOT button to wake
  bool showCrosshair = true;
  bool abortHoldMode = false;  // false = double-tap to confirm, true = hold 1.5s to confirm
  String tzPosix = "PST8PDT,M3.2.0,M11.1.0";
};

bool load(AppConfig& out);
bool save(const AppConfig& cfg);

} // namespace config_store
