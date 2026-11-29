#pragma once

#include <Arduino.h>
#include <stdint.h>
#include "config_store.h"

namespace web_config {

struct PortalInfo {
  bool active = false;
  bool softApMode = false;
  String ssid;
  String url;
  String secret;       // 6-char LAN PIN or 8-char SoftAP WPA2 password
  uint32_t remainSec = 0;
};

// Start on-demand wireless Web Config portal:
// - If Wi-Fi STA is connected: LAN HTTP server protected by 6-char random PIN
// - If Wi-Fi STA is disconnected: SoftAP "Z1-Touch7-Setup" + 8-char random WPA2 password
void start(config_store::AppConfig& cfg, uint32_t nowMs);
void stop();

// Handle HTTP clients & 10-minute auto-exit timeout.
// Returns true if config was saved or portal exited so caller can refresh UI/client.
bool loop(uint32_t nowMs, bool& configSavedOut);

bool isActive();
PortalInfo info(uint32_t nowMs);

} // namespace web_config
