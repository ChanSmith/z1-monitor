#pragma once
// ============================================================================
// config_store.h — MicroSD Config + Automatic CrossPoint Wi-Fi Credential Sync
//
// Features:
//   1. Hardware-verified MicroSD mounting:
//      - X4 Pro / X4 Classic (ESP32-S3): pulses active-LOW SD rail (GPIO5 on
//        X4 Pro, GPIO6 on X4C) HIGH 80ms -> LOW 120ms, then mounts 1-bit SDMMC
//        on CLK=41, CMD=42, D0=40.
//      - X4 (ESP32-C3): deasserts EPD CS=21 HIGH, mounts SPI SD on CS=12.
//   2. Loads `/z1_monitor.json` (or `/coincam_monitor.json`) from MicroSD.
//   3. Zero-friction Wi-Fi sharing with CrossPoint Reader:
//      If `ssid` or `password` is omitted in `/z1_monitor.json`, automatically
//      reads CrossPoint's `/.crosspoint/wifi.json` (`lastConnectedSsid` +
//      `password_obf` Base64 + eFuse MAC / NVS `devid` XOR deobfuscation) and
//      falls back to ESP32 NVS `WIFI_IF_STA` saved credentials.
//   4. Persists runtime UI state (selected view, poll preset, frontlight) in
//      a dedicated NVS namespace (`"z1mon"`) that never touches CrossPoint's
//      own NVS namespaces.
// ============================================================================

#include <Arduino.h>
#include <ArduinoJson.h>
#include <Preferences.h>
#include <WiFi.h>
#include <driver/gpio.h>
#include <esp_mac.h>
#include <esp_rom_crc.h>
#include <esp_wifi.h>
#include <mbedtls/base64.h>
#include <nvs.h>

#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
#include <FS.h>
#include <SD_MMC.h>
#else
#include <FS.h>
#include <SD.h>
#include <SPI.h>
#endif

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <string>

#include <z1_touch_layout.h>

namespace config_store {

#if defined(BOARD_XTEINK_X4PRO)
static constexpr int8_t kPinSdEnable = 5;  // Active-LOW on X4 Pro
#elif defined(BOARD_XTEINK_X4C)
static constexpr int8_t kPinSdEnable = 6;  // Active-LOW on X4 Classic
#else
static constexpr int8_t kPinSdEnable = -1;
#endif

static constexpr uint32_t kDefaultPollMs = 30000;  // Calm 30s default poll interval
static constexpr uint32_t kMinPollSec = 10;
static constexpr uint32_t kMaxPollSec = 28800;     // 8 hours max poll interval
static constexpr uint32_t kMinPollMs = kMinPollSec * 1000UL;   // 10000 ms
static constexpr uint32_t kMaxPollMs = kMaxPollSec * 1000UL;   // 28800000 ms
static constexpr uint16_t kDefaultScreenRefreshSec = 60;       // 1m local countdown refresh
static constexpr uint16_t kDefaultIdleSleepMin = 120;          // 2h no-job idle auto-sleep
static constexpr uint8_t kDefaultPollDynDiv = 2;               // 1/2 of remaining time

// Tier 1: Pixel-exact 48,000-byte framebuffer cache on MicroSD (`/.z1_monitor/last_frame.bin`)
static constexpr uint32_t kFrameCacheMagic = 0x5A314642UL;  // "Z1FB"
static constexpr uint8_t kFrameCacheVersion = 1;
static constexpr const char* kFrameCacheDir = "/.z1_monitor";
static constexpr const char* kFrameCachePath = "/.z1_monitor/last_frame.bin";
static constexpr const char* kFrameCacheTmpPath = "/.z1_monitor/last_frame.tmp";

struct __attribute__((packed)) SavedFrameHeader {
  uint32_t magic;
  uint8_t version;
  uint8_t viewIndex;
  uint8_t showPos;
  uint8_t reserved;
  uint32_t crc32;
};
static_assert(sizeof(SavedFrameHeader) == 12, "SavedFrameHeader must be 12 bytes");

// Tier 2: Compact (< 512 B) telemetry snapshot in NVS `"z1mon"` (`"snap"`)
static constexpr uint32_t kSnapMagic = 0x5A31534EUL;  // "Z1SN"
static constexpr uint8_t kSnapVersion = 1;

struct __attribute__((packed)) SavedTelemetrySnapshot {
  uint32_t magic;
  uint8_t version;
  uint8_t viewIndex;
  uint8_t showPos;
  uint8_t machineConnected;
  uint8_t pct;
  uint8_t tcWait;
  uint8_t tcHas;
  uint8_t tcToolNum;
  int16_t feedOv;
  int16_t spindleOv;
  int32_t elapsedSec;
  int32_t remainSec;
  int32_t tcEtaSec;
  float wposX;
  float wposY;
  float wposZ;
  float stockDiamMm;
  char state[20];
  char jobName[48];
  char activeToolName[56];
  char currentOp[56];
  char tcName[48];
};
static_assert(sizeof(SavedTelemetrySnapshot) <= 320, "SavedTelemetrySnapshot must stay < 512 B");

struct MonitorConfig {
  std::string host;
  uint16_t port = 8421;
  std::string ssid;
  std::string password;
  std::string wifiSource = "none";  // "z1_monitor.json", "CrossPoint wifi.json", or "ESP32 NVS"
  uint32_t pollMs = 30000;
  bool hasExplicitPoll = false;
  bool pollDynamic = false;
  uint8_t pollDynDiv = kDefaultPollDynDiv;
  uint16_t screenRefreshSec = kDefaultScreenRefreshSec;
  bool allowMachineActions = false;
  uint8_t frontlightPct = 0;
  uint8_t frontlightWarmth = 50;
  uint16_t idleSleepMin = kDefaultIdleSleepMin;
  uint16_t fullRefreshEvery = 20;

  bool sdMounted = false;
  bool configFileFound = false;

  bool hasHost() const { return !host.empty(); }
  bool hasWifi() const { return !ssid.empty(); }
  bool isReadyToConnect() const { return hasHost() && hasWifi(); }
};

struct RuntimePrefs {
  uint8_t viewIndex = 0;         // 0=overview, 1=clock, 2=tools, 3=ops, 4=preview, 5=camera, 6=control
  uint32_t pollMs = 30000;       // Fixed presets: 10s..8h (10000..28800000 ms)
  bool pollDynamic = false;      // true = dynamic fraction of remaining time (1/2..1/10)
  uint8_t pollDynDiv = kDefaultPollDynDiv;  // 2=1/2, 3=1/3, 4=1/4, 5=1/5, 10=1/10
  uint16_t screenRefreshSec = kDefaultScreenRefreshSec;  // 0=Off, 10/30/60/300/600/1800s local refresh
  bool frontlightOn = false;     // Separate ON/OFF toggle preserving saved frontlightPct
  uint8_t frontlightPct = 40;    // Saved brightness 5..100% (restored when turned back ON)
  uint8_t warmthPct = 50;        // 0..100% (Cool <-> Warm)
  bool darkMode = false;         // false = Light theme, true = Dark theme (0xFF panel invert)
  uint8_t orientation = 0;       // 0 = 0 deg landscape, 1 = 180 deg flipped landscape
  uint16_t lightTimeoutSec = 0;  // 0 = Never, 30 / 60 / 120 / 300 seconds
  uint16_t sleepTimeoutMin = kDefaultIdleSleepMin;  // 0 = Never, 5..240m (default 120m = 2h)
  bool showPreviewPos = false;   // Static PREVIEW by default (0); toggled from PREVIEW tab
  bool abortHoldMode = false;    // false = double-tap to confirm Abort, true = hold 1.5s to confirm
  uint16_t camPollSec = 0;       // 0 = Manual Only (Off), presets: 0 / 30 / 60 / 120 / 300 seconds
  bool camZoom = false;          // false = 1x Full, true = 2x Workpiece Zoom
  bool camGlare = true;          // true = Anti-Glare ON by default

  uint8_t effectiveFrontlightPct() const {
    return frontlightOn ? std::max<uint8_t>(5, std::min<uint8_t>(100, frontlightPct)) : 0;
  }
};

namespace detail {

inline bool parseJsonNumber(JsonVariantConst v, double& out) {
  if (v.is<int64_t>()) {
    out = static_cast<double>(v.as<int64_t>());
    return true;
  }
  if (v.is<uint64_t>()) {
    out = static_cast<double>(v.as<uint64_t>());
    return true;
  }
  if (v.is<double>()) {
    out = v.as<double>();
    return true;
  }
  return false;
}

inline uint32_t clampPollMs(double rawMs) {
  if (!(rawMs >= static_cast<double>(kMinPollMs))) return kMinPollMs;
  if (rawMs >= static_cast<double>(kMaxPollMs)) return kMaxPollMs;
  return static_cast<uint32_t>(rawMs + 0.5);
}

inline uint32_t clampPollSecToMs(double rawSec) {
  if (!(rawSec >= static_cast<double>(kMinPollSec))) return kMinPollMs;
  if (rawSec >= static_cast<double>(kMaxPollSec)) return kMaxPollMs;
  return static_cast<uint32_t>(rawSec * 1000.0 + 0.5);
}

inline uint8_t clampPollDynDiv(int rawDiv) {
  if (rawDiv <= 2) return 2;
  if (rawDiv == 3) return 3;
  if (rawDiv == 4) return 4;
  if (rawDiv <= 7) return 5;
  return 10;
}

inline uint16_t clampScreenRefreshSec(long rawSec) {
  if (rawSec <= 0) return 0;
  if (rawSec < 10) return 10;
  if (rawSec > 1800) return 1800;
  return static_cast<uint16_t>(rawSec);
}

inline std::string trimCopy(const std::string& s) {
  size_t b = 0;
  while (b < s.size() && (s[b] == ' ' || s[b] == '\t' || s[b] == '\r' || s[b] == '\n')) ++b;
  size_t e = s.size();
  while (e > b && (s[e - 1] == ' ' || s[e - 1] == '\t' || s[e - 1] == '\r' || s[e - 1] == '\n')) --e;
  return s.substr(b, e - b);
}

// Parses "http://192.168.1.100:8421", "192.168.1.100:8421", or "192.168.1.100" into host + port.
inline bool parseServerUrl(const std::string& rawInput, std::string& outHost, uint16_t& outPort) {
  std::string s = trimCopy(rawInput);
  if (s.empty()) return false;

  // Strip optional http:// or https:// scheme
  if (s.size() >= 7 && strncasecmp(s.c_str(), "http://", 7) == 0) {
    s = s.substr(7);
  } else if (s.size() >= 8 && strncasecmp(s.c_str(), "https://", 8) == 0) {
    s = s.substr(8);
  }

  // Strip any trailing path/query/fragment
  const size_t slashPos = s.find_first_of("/?#");
  if (slashPos != std::string::npos) {
    s = s.substr(0, slashPos);
  }
  s = trimCopy(s);
  if (s.empty() || s.size() > 120) return false;

  // Reject control chars or unsafe characters
  for (unsigned char c : s) {
    if (c <= 0x20 || c >= 0x7F || c == '"' || c == '\'' || c == '<' || c == '>') {
      return false;
    }
  }

  uint16_t port = 8421;
  std::string host = s;
  const size_t colonPos = s.rfind(':');
  if (colonPos != std::string::npos) {
    host = s.substr(0, colonPos);
    const std::string portStr = s.substr(colonPos + 1);
    if (portStr.empty()) return false;
    char* endPtr = nullptr;
    const long parsed = std::strtol(portStr.c_str(), &endPtr, 10);
    if (!endPtr || *endPtr != '\0' || parsed <= 0 || parsed > 65535) {
      return false;
    }
    port = static_cast<uint16_t>(parsed);
  }

  if (host.empty()) return false;
  outHost = host;
  outPort = port;
  return true;
}

inline void xorWithKey(std::string& buf, const uint8_t* key, size_t keyLen) {
  if (!key || keyLen == 0) return;
  for (size_t i = 0; i < buf.size(); ++i) {
    buf[i] = static_cast<char>(static_cast<uint8_t>(buf[i]) ^ key[i % keyLen]);
  }
}

inline bool isPrintableAsciiOrUtf8(const std::string& s) {
  for (unsigned char c : s) {
    if (c < 0x20 || c == 0x7F) return false;
  }
  return true;
}

inline bool loadCrossPointDeviceSecret(uint8_t (&out)[32]) {
  nvs_handle_t h = 0;
  if (nvs_open("devid", NVS_READONLY, &h) != ESP_OK) return false;
  size_t len = sizeof(out);
  const esp_err_t err = nvs_get_blob(h, "secret", out, &len);
  nvs_close(h);
  return err == ESP_OK && len == sizeof(out);
}

// Decodes CrossPoint's `password_obf` field from `/.crosspoint/wifi.json`.
// Supports both CrossPoint's eFuse-MAC 6-byte XOR key (`ObfuscationUtils.cpp`)
// and NVS `devid/secret` 32-byte XOR key (verified via `password_crc32` when present).
inline bool decodeCrossPointPassword(const char* obfB64, int expectedLen, uint32_t expectedCrc,
                                     bool hasExpectedCrc, std::string& outPass) {
  if (!obfB64 || !obfB64[0]) {
    outPass.clear();
    return expectedLen <= 0;
  }

  const size_t encLen = std::strlen(obfB64);
  size_t reqLen = 0;
  int ret = mbedtls_base64_decode(nullptr, 0, &reqLen,
                                  reinterpret_cast<const unsigned char*>(obfB64), encLen);
  if ((ret != 0 && ret != MBEDTLS_ERR_BASE64_BUFFER_TOO_SMALL) || reqLen > 128) {
    return false;
  }

  std::string raw(reqLen, '\0');
  size_t decLen = 0;
  if (mbedtls_base64_decode(reinterpret_cast<unsigned char*>(&raw[0]), reqLen, &decLen,
                            reinterpret_cast<const unsigned char*>(obfB64), encLen) != 0) {
    return false;
  }
  raw.resize(decLen);
  if (expectedLen >= 0 && static_cast<int>(decLen) != expectedLen) {
    return false;
  }

  // Candidate 1: 6-byte default eFuse MAC (`ObfuscationUtils::xorTransform`)
  uint8_t macKey[6] = {};
  esp_efuse_mac_get_default(macKey);
  std::string candMac = raw;
  xorWithKey(candMac, macKey, sizeof(macKey));

  if (hasExpectedCrc) {
    const uint32_t crc0 =
        esp_rom_crc32_le(0, reinterpret_cast<const uint8_t*>(candMac.data()), candMac.size());
    if (crc0 == expectedCrc) {
      outPass = candMac;
      return true;
    }
  }

  // Candidate 2: 32-byte NVS `devid/secret` (`DeviceSecret.cpp`), if present
  uint8_t devSecret[32] = {};
  if (loadCrossPointDeviceSecret(devSecret)) {
    std::string candSec = raw;
    xorWithKey(candSec, devSecret, sizeof(devSecret));
    if (hasExpectedCrc) {
      const uint32_t crc0 =
          esp_rom_crc32_le(0, reinterpret_cast<const uint8_t*>(candSec.data()), candSec.size());
      if (crc0 == expectedCrc) {
        outPass = candSec;
        return true;
      }
    }
    if (!isPrintableAsciiOrUtf8(candMac) && isPrintableAsciiOrUtf8(candSec)) {
      outPass = candSec;
      return true;
    }
  }

  outPass = candMac;
  return true;
}

}  // namespace detail

class Store {
 public:
  bool mountSd() {
#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
    gpio_hold_dis(static_cast<gpio_num_t>(kPinSdEnable));
    pinMode(kPinSdEnable, OUTPUT);
    // Clean power-cycle of active-LOW MicroSD switch (matches FreeInk SDCardManager)
    digitalWrite(kPinSdEnable, HIGH);
    delay(80);
    digitalWrite(kPinSdEnable, LOW);
    delay(120);

    SD_MMC.setPins(41, 42, 40);  // CLK=41, CMD=42, D0=40
    sdMounted_ = SD_MMC.begin("/sdcard", /*mode1bit=*/true, /*format_if_mount_failed=*/false, 20000);
#else
    pinMode(21, OUTPUT);
    digitalWrite(21, HIGH);  // Ensure EPD CS is deasserted on shared C3 SPI bus
    sdMounted_ = SD.begin(12, SPI, 20000000);
#endif
    return sdMounted_;
  }

  void unmountSdAndSavePower() {
#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
    if (sdMounted_) {
      SD_MMC.end();
      sdMounted_ = false;
    }
    pinMode(kPinSdEnable, OUTPUT);
    digitalWrite(kPinSdEnable, HIGH);  // Gate off SD card while running on Wi-Fi
#else
    if (sdMounted_) {
      SD.end();
      sdMounted_ = false;
    }
#endif
  }

  MonitorConfig loadAll(RuntimePrefs& outPrefs, uint8_t* outCachedFb = nullptr,
                        size_t cachedFbLen = 0, bool* outCachedFbValid = nullptr,
                        uint8_t* outCachedView = nullptr, bool* outCachedShowPos = nullptr) {
    MonitorConfig cfg{};
    if (outCachedFbValid) *outCachedFbValid = false;
    cfg.sdMounted = mountSd();

    if (cfg.sdMounted) {
      fs::FS& fs = activeFs();
      static const char* const kConfigPaths[] = {
          "/z1_monitor.json",
          "/coincam_monitor.json",
          "/.crosspoint/z1_monitor.json",
      };
      for (const char* p : kConfigPaths) {
        if (loadMonitorJson(fs, p, cfg)) {
          cfg.configFileFound = true;
          break;
        }
      }

      // Auto-fill Wi-Fi credentials from Web Config NVS or CrossPoint's `/.crosspoint/wifi.json`
      // whenever `/z1_monitor.json` omits `ssid` or `password`!
      if (cfg.host.empty() || cfg.ssid.empty()) {
        loadWebConfigNvsFallback(cfg);
      }
      if (cfg.ssid.empty() || cfg.password.empty()) {
        loadCrossPointWifiJson(fs, cfg);
      }

      // Tier 1: Restore pixel-exact last framebuffer in the same SD mount session
      if (outCachedFb && cachedFbLen > 0) {
        uint8_t view = 0;
        bool showPos = false;
        if (loadFrameCacheFromFs(fs, outCachedFb, cachedFbLen, view, showPos)) {
          if (outCachedFbValid) *outCachedFbValid = true;
          if (outCachedView) *outCachedView = view;
          if (outCachedShowPos) *outCachedShowPos = showPos;
        }
      }
    } else {
      // No MicroSD mounted — restore any settings saved via Web Config Mode in NVS
      loadWebConfigNvsFallback(cfg);
    }

    // Fallback to ESP32 NVS saved station credentials (`WIFI_IF_STA`)
    if (cfg.ssid.empty()) {
      loadEspNvsWifi(cfg);
    }

    // Unmount SD card once configs are in RAM to save ~15-25 mA continuously
    unmountSdAndSavePower();

    // Load persisted UI preferences from NVS `"z1mon"`.
    // Track `lastCfgPoll` in NVS so editing `/z1_monitor.json` (`poll_sec`,
    // `refresh_sec`, or `poll_ms`) updates `outPrefs.pollMs` whenever the SD
    // config value changes (or when NVS has no saved v2 user override yet),
    // while on-device `POLL RATE` taps also persist across reboots!
    // Note: `showPreviewPos` always starts false (0) so PREVIEW is static by default!
    Preferences prefs;
    bool syncPollToNvs = false;
    const uint32_t newCfgPollMarker = cfg.hasExplicitPoll ? cfg.pollMs : 0;

    if (prefs.begin("z1mon", /*readOnly=*/true)) {
      outPrefs.viewIndex = prefs.getUChar("view", 0) % static_cast<uint8_t>(z1_layout::kTabCount);
      const bool hasV2Poll = (prefs.getUChar("poll_v2", 0) == 1);
      const bool hasSavedPoll = hasV2Poll && prefs.isKey("poll_ms");
      const uint32_t lastCfgPoll = prefs.getULong("lastCfgPoll", 0);
      const uint32_t savedPollMs =
          detail::clampPollMs(static_cast<double>(prefs.getULong("poll_ms", cfg.pollMs)));

      if (cfg.hasExplicitPoll && (cfg.pollMs != lastCfgPoll || !hasSavedPoll)) {
        outPrefs.pollMs = cfg.pollMs;
        syncPollToNvs = true;
      } else if (!hasSavedPoll) {
        outPrefs.pollMs = cfg.pollMs;
        syncPollToNvs = true;
      } else {
        outPrefs.pollMs = savedPollMs;
        if (lastCfgPoll != newCfgPollMarker) {
          syncPollToNvs = true;
        }
      }

      if (prefs.isKey("lt_on")) {
        outPrefs.frontlightOn = (prefs.getUChar("lt_on", 0) != 0);
        const uint8_t defaultSavedPct = (cfg.frontlightPct > 0) ? cfg.frontlightPct : 40;
        const uint8_t savedPct = prefs.getUChar("light", defaultSavedPct);
        outPrefs.frontlightPct = std::max<uint8_t>(5, std::min<uint8_t>(100, savedPct));
      } else {
        // Migrate legacy single-byte "light" preference (0 = off, 1..100 = on)
        const uint8_t legacyPct = prefs.getUChar("light", cfg.frontlightPct);
        if (legacyPct > 0) {
          outPrefs.frontlightOn = true;
          outPrefs.frontlightPct = std::max<uint8_t>(5, std::min<uint8_t>(100, legacyPct));
        } else {
          outPrefs.frontlightOn = false;
          outPrefs.frontlightPct =
              (cfg.frontlightPct > 0)
                  ? std::max<uint8_t>(5, std::min<uint8_t>(100, cfg.frontlightPct))
                  : 40;
        }
      }
      outPrefs.pollDynamic = prefs.isKey("poll_dyn") ? (prefs.getUChar("poll_dyn", 0) != 0) : cfg.pollDynamic;
      outPrefs.pollDynDiv = detail::clampPollDynDiv(
          prefs.isKey("poll_div") ? prefs.getUChar("poll_div", cfg.pollDynDiv) : cfg.pollDynDiv);
      outPrefs.screenRefreshSec = detail::clampScreenRefreshSec(
          prefs.isKey("scr_ref") ? prefs.getUShort("scr_ref", cfg.screenRefreshSec) : cfg.screenRefreshSec);
      outPrefs.warmthPct = std::min<uint8_t>(100, prefs.getUChar("warmth", cfg.frontlightWarmth));
      outPrefs.darkMode = (prefs.getUChar("dark", 0) != 0);
      outPrefs.orientation = prefs.getUChar("orient", 0) & 1U;
      outPrefs.lightTimeoutSec = prefs.getUShort("lt_to", 0);
      if (prefs.getUChar("slp_v2", 0) == 1 && prefs.isKey("slp_to")) {
        outPrefs.sleepTimeoutMin = prefs.getUShort("slp_to", cfg.idleSleepMin);
      } else {
        outPrefs.sleepTimeoutMin = cfg.idleSleepMin;
        syncPollToNvs = true;
      }
      outPrefs.showPreviewPos = (prefs.getUChar("show_pos", 0) != 0);
      outPrefs.abortHoldMode = (prefs.getUChar("ab_hld", 0) != 0);
      outPrefs.camPollSec = prefs.getUShort("cam_pol", 0);
      outPrefs.camZoom = (prefs.getUChar("cam_zm", 0) != 0);
      outPrefs.camGlare = (prefs.getUChar("cam_glr", 1) != 0);
      prefs.end();
    } else {
      outPrefs.viewIndex = 0;
      outPrefs.pollMs = cfg.pollMs;
      outPrefs.pollDynamic = cfg.pollDynamic;
      outPrefs.pollDynDiv = detail::clampPollDynDiv(cfg.pollDynDiv);
      outPrefs.screenRefreshSec = detail::clampScreenRefreshSec(cfg.screenRefreshSec);
      outPrefs.frontlightOn = (cfg.frontlightPct > 0);
      outPrefs.frontlightPct =
          (cfg.frontlightPct > 0) ? std::max<uint8_t>(5, std::min<uint8_t>(100, cfg.frontlightPct))
                                  : 40;
      outPrefs.warmthPct = std::min<uint8_t>(100, cfg.frontlightWarmth);
      outPrefs.darkMode = false;
      outPrefs.orientation = 0;
      outPrefs.lightTimeoutSec = 0;
      outPrefs.sleepTimeoutMin = cfg.idleSleepMin;
      outPrefs.showPreviewPos = false;
      outPrefs.abortHoldMode = false;
      outPrefs.camPollSec = 0;
      outPrefs.camZoom = false;
      outPrefs.camGlare = true;
      syncPollToNvs = true;
    }

    if (syncPollToNvs) {
      Preferences wprefs;
      if (wprefs.begin("z1mon", /*readOnly=*/false)) {
        wprefs.putUChar("poll_v2", 1);
        wprefs.putUChar("slp_v2", 1);
        wprefs.putULong("poll_ms", outPrefs.pollMs);
        wprefs.putULong("lastCfgPoll", newCfgPollMarker);
        wprefs.putUChar("poll_dyn", outPrefs.pollDynamic ? 1 : 0);
        wprefs.putUChar("poll_div", outPrefs.pollDynDiv);
        wprefs.putUShort("scr_ref", outPrefs.screenRefreshSec);
        wprefs.putUShort("slp_to", outPrefs.sleepTimeoutMin);
        wprefs.end();
      }
    }
    return cfg;
  }

  static void saveRuntimePrefs(const RuntimePrefs& p) {
    Preferences prefs;
    if (prefs.begin("z1mon", /*readOnly=*/false)) {
      prefs.putUChar("poll_v2", 1);
      prefs.putUChar("slp_v2", 1);
      prefs.putUChar("view", p.viewIndex % static_cast<uint8_t>(z1_layout::kTabCount));
      prefs.putULong("poll_ms", detail::clampPollMs(static_cast<double>(p.pollMs)));
      prefs.putUChar("poll_dyn", p.pollDynamic ? 1 : 0);
      prefs.putUChar("poll_div", detail::clampPollDynDiv(p.pollDynDiv));
      prefs.putUShort("scr_ref", detail::clampScreenRefreshSec(p.screenRefreshSec));
      prefs.putUChar("lt_on", p.frontlightOn ? 1 : 0);
      prefs.putUChar("light", std::max<uint8_t>(5, std::min<uint8_t>(100, p.frontlightPct)));
      prefs.putUChar("warmth", std::min<uint8_t>(100, p.warmthPct));
      prefs.putUChar("dark", p.darkMode ? 1 : 0);
      prefs.putUChar("orient", p.orientation & 1U);
      prefs.putUShort("lt_to", p.lightTimeoutSec);
      prefs.putUShort("slp_to", p.sleepTimeoutMin);
      prefs.putUChar("show_pos", p.showPreviewPos ? 1 : 0);
      prefs.putUChar("ab_hld", p.abortHoldMode ? 1 : 0);
      prefs.putUShort("cam_pol", p.camPollSec);
      prefs.putUChar("cam_zm", p.camZoom ? 1 : 0);
      prefs.putUChar("cam_glr", p.camGlare ? 1 : 0);
      prefs.end();
    }
  }

  // Persists settings updated in Wireless Web Config Mode to NVS ("z1mon") AND
  // atomically updates `/z1_monitor.json` on MicroSD if a card is present so a
  // stale SD file can never overwrite wireless changes on the next reboot.
  bool saveWebConfig(const MonitorConfig& cfg, const RuntimePrefs& p, bool& outSdSynced) {
    outSdSynced = false;
    const uint32_t clampedPollMs = detail::clampPollMs(static_cast<double>(p.pollMs));
    const uint32_t pollSec = std::max<uint32_t>(kMinPollSec, (clampedPollMs + 500UL) / 1000UL);

    bool nvsOk = false;
    Preferences prefs;
    if (prefs.begin("z1mon", /*readOnly=*/false)) {
      prefs.putUChar("cfg_saved", 1);
      prefs.putString("cfg_host", cfg.host.c_str());
      prefs.putUShort("cfg_port", cfg.port);
      prefs.putString("cfg_ssid", cfg.ssid.c_str());
      prefs.putString("cfg_pass", cfg.password.c_str());
      prefs.putUChar("cfg_act", cfg.allowMachineActions ? 1 : 0);
      prefs.putUShort("cfg_full", cfg.fullRefreshEvery);

      prefs.putUChar("poll_v2", 1);
      prefs.putUChar("slp_v2", 1);
      prefs.putUChar("view", p.viewIndex % static_cast<uint8_t>(z1_layout::kTabCount));
      prefs.putULong("poll_ms", clampedPollMs);
      prefs.putULong("lastCfgPoll", pollSec * 1000UL);
      prefs.putUChar("poll_dyn", p.pollDynamic ? 1 : 0);
      prefs.putUChar("poll_div", detail::clampPollDynDiv(p.pollDynDiv));
      prefs.putUShort("scr_ref", detail::clampScreenRefreshSec(p.screenRefreshSec));
      prefs.putUChar("lt_on", p.frontlightOn ? 1 : 0);
      prefs.putUChar("light", std::max<uint8_t>(5, std::min<uint8_t>(100, p.frontlightPct)));
      prefs.putUChar("warmth", std::min<uint8_t>(100, p.warmthPct));
      prefs.putUChar("dark", p.darkMode ? 1 : 0);
      prefs.putUChar("orient", p.orientation & 1U);
      prefs.putUShort("lt_to", p.lightTimeoutSec);
      prefs.putUShort("slp_to", p.sleepTimeoutMin);
      prefs.putUChar("show_pos", p.showPreviewPos ? 1 : 0);
      prefs.putUChar("ab_hld", p.abortHoldMode ? 1 : 0);
      prefs.putUShort("cam_pol", p.camPollSec);
      prefs.putUChar("cam_zm", p.camZoom ? 1 : 0);
      prefs.putUChar("cam_glr", p.camGlare ? 1 : 0);
      prefs.end();
      nvsOk = true;
    }

    // Sync `/z1_monitor.json` atomically if MicroSD is inserted
    if (mountSd()) {
      fs::FS& fs = activeFs();
      JsonDocument doc;
      doc["host"] = cfg.host;
      doc["port"] = cfg.port;
      doc["ssid"] = cfg.ssid;
      doc["password"] = cfg.password;
      doc["poll_sec"] = pollSec;
      doc["poll_dynamic"] = p.pollDynamic;
      doc["poll_dyn_div"] = detail::clampPollDynDiv(p.pollDynDiv);
      doc["screen_refresh_sec"] = detail::clampScreenRefreshSec(p.screenRefreshSec);
      doc["allow_machine_actions"] = cfg.allowMachineActions;
      doc["frontlight_pct"] = p.effectiveFrontlightPct();
      doc["frontlight_warmth"] = p.warmthPct;
      doc["idle_sleep_min"] = p.sleepTimeoutMin;
      doc["full_refresh_every"] = cfg.fullRefreshEvery;

      static constexpr const char* kCfgPath = "/z1_monitor.json";
      static constexpr const char* kCfgTmpPath = "/z1_monitor.tmp";

      File f = fs.open(kCfgTmpPath, FILE_WRITE);
      if (f) {
        const size_t written = serializeJsonPretty(doc, f);
        f.print("\n");
        f.flush();
        f.close();
        if (written > 0) {
          if (fs.exists(kCfgPath)) {
            fs.remove(kCfgPath);
          }
          outSdSynced = fs.rename(kCfgTmpPath, kCfgPath);
        }
        if (!outSdSynced && fs.exists(kCfgTmpPath)) {
          fs.remove(kCfgTmpPath);
        }
      }
      unmountSdAndSavePower();
    }

    return nvsOk;
  }

  // Tier 1: Persist pixel-exact 48,000-byte framebuffer to MicroSD atomically.
  // Always cleanly unmounts SD (and powers off SD rail on S3 / releases SPI on C3).
  bool saveFrameCacheToSd(const uint8_t* fb, size_t fbLen, uint8_t viewIndex, bool showPos) {
    if (!fb || fbLen == 0) return false;
    if (!mountSd()) {
      unmountSdAndSavePower();
      return false;
    }

    bool ok = false;
    fs::FS& fs = activeFs();
    if (!fs.exists(kFrameCacheDir)) {
      fs.mkdir(kFrameCacheDir);
    }

    SavedFrameHeader hdr{};
    hdr.magic = kFrameCacheMagic;
    hdr.version = kFrameCacheVersion;
    hdr.viewIndex = viewIndex % static_cast<uint8_t>(z1_layout::kTabCount);
    hdr.showPos = showPos ? 1 : 0;
    hdr.reserved = 0;
    hdr.crc32 = esp_rom_crc32_le(0, fb, fbLen);

    File f = fs.open(kFrameCacheTmpPath, FILE_WRITE);
    if (f) {
      const size_t wHdr = f.write(reinterpret_cast<const uint8_t*>(&hdr), sizeof(hdr));
      const size_t wFb = (wHdr == sizeof(hdr)) ? f.write(fb, fbLen) : 0;
      f.flush();
      f.close();
      if (wHdr == sizeof(hdr) && wFb == fbLen) {
        if (fs.exists(kFrameCachePath)) {
          fs.remove(kFrameCachePath);
        }
        ok = fs.rename(kFrameCacheTmpPath, kFrameCachePath);
      }
      if (!ok && fs.exists(kFrameCacheTmpPath)) {
        fs.remove(kFrameCacheTmpPath);
      }
    }

    unmountSdAndSavePower();
    return ok;
  }

  // Tier 2: Persist compact (< 512 B) telemetry snapshot in NVS `"z1mon"`.
  static bool saveTelemetrySnapshot(const SavedTelemetrySnapshot& snap) {
    Preferences prefs;
    if (!prefs.begin("z1mon", /*readOnly=*/false)) return false;
    const size_t written = prefs.putBytes("snap", &snap, sizeof(snap));
    prefs.end();
    return written == sizeof(snap);
  }

  static bool loadTelemetrySnapshot(SavedTelemetrySnapshot& outSnap) {
    Preferences prefs;
    if (!prefs.begin("z1mon", /*readOnly=*/true)) return false;
    const size_t len = prefs.getBytesLength("snap");
    if (len != sizeof(SavedTelemetrySnapshot)) {
      prefs.end();
      return false;
    }
    const size_t got = prefs.getBytes("snap", &outSnap, sizeof(outSnap));
    prefs.end();
    return got == sizeof(outSnap) && outSnap.magic == kSnapMagic &&
           outSnap.version == kSnapVersion;
  }

 private:
  bool sdMounted_ = false;

  static bool loadFrameCacheFromFs(fs::FS& fs, uint8_t* dstFb, size_t fbLen,
                                   uint8_t& outView, bool& outShowPos) {
    if (!dstFb || fbLen == 0 || !fs.exists(kFrameCachePath)) return false;
    File f = fs.open(kFrameCachePath, FILE_READ);
    if (!f || f.isDirectory()) return false;
    if (static_cast<size_t>(f.size()) != sizeof(SavedFrameHeader) + fbLen) {
      f.close();
      return false;
    }

    SavedFrameHeader hdr{};
    if (f.read(reinterpret_cast<uint8_t*>(&hdr), sizeof(hdr)) != sizeof(hdr)) {
      f.close();
      return false;
    }
    if (hdr.magic != kFrameCacheMagic || hdr.version != kFrameCacheVersion) {
      f.close();
      return false;
    }

    const size_t got = f.read(dstFb, fbLen);
    f.close();
    if (got != fbLen) return false;

    const uint32_t crc = esp_rom_crc32_le(0, dstFb, fbLen);
    if (crc != hdr.crc32) return false;

    outView = hdr.viewIndex % static_cast<uint8_t>(z1_layout::kTabCount);
    outShowPos = (hdr.showPos != 0);
    return true;
  }

  static fs::FS& activeFs() {
#if defined(BOARD_XTEINK_X4PRO) || defined(BOARD_XTEINK_X4C)
    return SD_MMC;
#else
    return SD;
#endif
  }

  static bool loadMonitorJson(fs::FS& fs, const char* path, MonitorConfig& cfg) {
    if (!fs.exists(path)) return false;
    File f = fs.open(path, FILE_READ);
    if (!f || f.isDirectory()) return false;

    JsonDocument doc;
    const DeserializationError err = deserializeJson(doc, f);
    f.close();
    if (err) return false;

    if (doc["host"].is<const char*>()) {
      cfg.host = doc["host"].as<const char*>();
    }
    if (doc["port"].is<int>()) {
      const int prt = doc["port"].as<int>();
      if (prt > 0 && prt <= 65535) cfg.port = static_cast<uint16_t>(prt);
    }
    if (doc["ssid"].is<const char*>()) {
      const char* s = doc["ssid"].as<const char*>();
      if (s && s[0]) {
        cfg.ssid = s;
        cfg.wifiSource = "z1_monitor.json";
      }
    }
    if (doc["password"].is<const char*>()) {
      const char* pw = doc["password"].as<const char*>();
      if (pw && pw[0]) cfg.password = pw;
    }
    double pollVal = 0.0;
    if (detail::parseJsonNumber(doc["poll_ms"], pollVal)) {
      cfg.pollMs = detail::clampPollMs(pollVal);
      cfg.hasExplicitPoll = true;
    }
    if (detail::parseJsonNumber(doc["refresh_sec"], pollVal)) {
      cfg.pollMs = detail::clampPollSecToMs(pollVal);
      cfg.hasExplicitPoll = true;
    }
    if (detail::parseJsonNumber(doc["poll_sec"], pollVal)) {
      cfg.pollMs = detail::clampPollSecToMs(pollVal);
      cfg.hasExplicitPoll = true;
    }
    if (doc["poll_dynamic"].is<bool>()) {
      cfg.pollDynamic = doc["poll_dynamic"].as<bool>();
    }
    if (doc["poll_dyn_div"].is<int>()) {
      cfg.pollDynDiv = detail::clampPollDynDiv(doc["poll_dyn_div"].as<int>());
    }
    if (doc["screen_refresh_sec"].is<int>()) {
      cfg.screenRefreshSec = detail::clampScreenRefreshSec(doc["screen_refresh_sec"].as<int>());
    }
    if (doc["allow_machine_actions"].is<bool>()) {
      cfg.allowMachineActions = doc["allow_machine_actions"].as<bool>();
    }
    if (doc["frontlight_pct"].is<int>()) {
      cfg.frontlightPct = static_cast<uint8_t>(std::max(0, std::min(100, doc["frontlight_pct"].as<int>())));
    }
    if (doc["frontlight_warmth"].is<int>()) {
      cfg.frontlightWarmth =
          static_cast<uint8_t>(std::max(0, std::min(100, doc["frontlight_warmth"].as<int>())));
    }
    if (doc["idle_sleep_min"].is<int>()) {
      cfg.idleSleepMin = static_cast<uint16_t>(std::max(0, std::min(720, doc["idle_sleep_min"].as<int>())));
    }
    if (doc["full_refresh_every"].is<int>()) {
      cfg.fullRefreshEvery =
          static_cast<uint16_t>(std::max(5, std::min(200, doc["full_refresh_every"].as<int>())));
    }
    return true;
  }

  static void loadCrossPointWifiJson(fs::FS& fs, MonitorConfig& cfg) {
    const char* path = "/.crosspoint/wifi.json";
    if (!fs.exists(path)) return;
    File f = fs.open(path, FILE_READ);
    if (!f || f.isDirectory()) return;

    JsonDocument doc;
    const DeserializationError err = deserializeJson(doc, f);
    f.close();
    if (err) return;

    std::string targetSsid = cfg.ssid;
    if (targetSsid.empty() && doc["lastConnectedSsid"].is<const char*>()) {
      targetSsid = doc["lastConnectedSsid"].as<const char*>();
    }

    JsonArray creds = doc["credentials"].as<JsonArray>();
    if (creds.isNull()) return;

    for (JsonObject item : creds) {
      const char* itemSsid = item["ssid"] | "";
      if (!itemSsid[0]) continue;
      if (!targetSsid.empty() && targetSsid != itemSsid) continue;

      std::string decodedPw;
      bool gotPw = false;
      if (item["password_obf"].is<const char*>()) {
        const char* obf = item["password_obf"].as<const char*>();
        const int pwLen = item["password_len"].is<int>() ? item["password_len"].as<int>() : -1;
        const bool hasCrc = item["password_crc32"].is<uint32_t>();
        const uint32_t crc = hasCrc ? item["password_crc32"].as<uint32_t>() : 0;
        gotPw = detail::decodeCrossPointPassword(obf, pwLen, crc, hasCrc, decodedPw);
      } else if (item["password"].is<const char*>()) {
        decodedPw = item["password"].as<const char*>();
        gotPw = true;
      }

      if (gotPw) {
        cfg.ssid = itemSsid;
        cfg.password = decodedPw;
        cfg.wifiSource = "CrossPoint wifi.json";
        return;
      }
    }
  }

  static void loadWebConfigNvsFallback(MonitorConfig& cfg) {
    Preferences prefs;
    if (!prefs.begin("z1mon", /*readOnly=*/true)) return;
    const bool hasSaved = (prefs.getUChar("cfg_saved", 0) != 0);
    if (hasSaved) {
      if (cfg.host.empty() && prefs.isKey("cfg_host")) {
        const String h = prefs.getString("cfg_host", "");
        if (h.length() > 0) {
          cfg.host = h.c_str();
          const uint16_t prt = prefs.getUShort("cfg_port", 8421);
          if (prt > 0) cfg.port = prt;
        }
      }
      if (cfg.ssid.empty() && prefs.isKey("cfg_ssid")) {
        const String s = prefs.getString("cfg_ssid", "");
        if (s.length() > 0) {
          cfg.ssid = s.c_str();
          cfg.password = prefs.getString("cfg_pass", "").c_str();
          cfg.wifiSource = "Web Config (NVS)";
        }
      }
      if (!cfg.configFileFound) {
        if (prefs.isKey("cfg_act")) {
          cfg.allowMachineActions = (prefs.getUChar("cfg_act", 0) != 0);
        }
        if (prefs.isKey("cfg_full")) {
          const uint16_t fr = prefs.getUShort("cfg_full", 20);
          cfg.fullRefreshEvery = std::max<uint16_t>(5, std::min<uint16_t>(200, fr));
        }
      }
    }
    prefs.end();
  }

  static void loadEspNvsWifi(MonitorConfig& cfg) {
    WiFi.mode(WIFI_STA);
    wifi_config_t conf{};
    if (esp_wifi_get_config(WIFI_IF_STA, &conf) == ESP_OK) {
      const char* s = reinterpret_cast<const char*>(conf.sta.ssid);
      const char* p = reinterpret_cast<const char*>(conf.sta.password);
      if (s && s[0]) {
        cfg.ssid = s;
        cfg.password = p ? p : "";
        cfg.wifiSource = "ESP32 NVS";
      }
    }
  }
};

}  // namespace config_store
