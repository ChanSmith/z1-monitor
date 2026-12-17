#include <Arduino.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <Update.h>
#include <WebServer.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <Wire.h>
#include <driver/gpio.h>
#include <driver/rtc_io.h>
#include <esp_random.h>
#include <esp_sleep.h>
#include <esp_wifi.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/task.h>
#include <soc/usb_serial_jtag_struct.h>
#include <sys/time.h>
#include <time.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

#include "display_ui.h"
#include "fw_version_gen.h"
#include "z1_protocol.h"

namespace {

constexpr uint16_t Z1_UDP_DISCOVERY_PORT = 3333;
constexpr uint16_t Z1_DEFAULT_TCP_PORT = 2222;
constexpr uint16_t MONITOR_DEFAULT_PORT = 8421;
constexpr uint16_t MONITOR_NOTIFY_UDP_PORT = 8422;

// Adaptive z1-monitor PC HTTP polling tiers (GET /api/monitor/status?ui=0 with X-Z1-UI: 0):
constexpr uint32_t MON_POLL_TRANSFER_MS = 1500;     // 1.5s during active SD upload/download
constexpr uint32_t MON_POLL_NEAR_SWAP_MS = 8000;    // 8s near tool swap / Hold / Tool / final 30s
constexpr uint32_t MON_POLL_STEADY_RUN_MS = 60000;  // 60s during steady Run
constexpr uint32_t MON_POLL_IDLE_MS = 180000;       // 180s when Idle / no active job
constexpr uint32_t MON_POLL_OFFLINE_MS = 300000;    // 300s backoff when PC unreachable
constexpr uint32_t MON_NOTIFY_SLICE_MS = 50;        // 50ms Core 0 non-blocking UDP notify check
constexpr uint32_t MON_NOTIFY_MIN_POLL_GAP_MS = 350; // 350ms min gap to coalesce burst events

// Local 1 Hz display countdown cadence (zero network I/O)
constexpr uint32_t DISPLAY_REFRESH_MS = 1000;
constexpr uint32_t DISCOVERY_TTL_MS = 15000;
constexpr uint8_t DEFAULT_BL_DUTY = 15;
constexpr uint8_t DEFAULT_ROTATION = 3;
constexpr const char* DEFAULT_POSIX_TZ = "PST8PDT,M3.2.0,M11.1.0";

// Waveshare ESP32-S3-LCD-3.16 onboard QMI8658 IMU & BAT_ADC pins + default idle power tiers
constexpr int IMU_I2C_SDA_PIN = 15;
constexpr int IMU_I2C_SCL_PIN = 7;
constexpr int BAT_ADC_PIN = 4;               // ADC1_CH3 -> 200K/200K (2:1) divider on VBAT
constexpr uint32_t IMU_POLL_INTERVAL_MS = 100; // 10 Hz low-overhead motion check
constexpr uint32_t ADC_POLL_INTERVAL_MS = 250; // 4 Hz smoothed VBAT check
constexpr float IMU_MOTION_WAKE_G = 0.040f;    // 40 mg delta above gravity EMA (~10x LPF noise floor)
constexpr uint32_t DEFAULT_DIM_SEC = 120;      // 2 min stationary -> Dimmed (~12% glow)
constexpr uint32_t DEFAULT_OFF_SEC = 300;      // 5 min stationary -> Screen Off (ST7701 0x10 + RGB DMA off)
constexpr uint32_t DEFAULT_SLEEP_SEC = 1800;   // 30 min stationary (Idle) -> Deep Sleep (BOOT GPIO 0 wake)

Preferences prefs;
WebServer webServer(80);
WiFiUDP udpDiscovery;
WiFiUDP notifyUdp;
WiFiClient z1Tcp;

z1::FrameStreamDecoder frameDecoder;
z1::ConsoleLineAssembler consoleAsm;
z1::PoliteCoexistenceTracker tracker;
z1::Z1Telemetry liveTelem;

std::vector<z1::DiscoveredMachine> discoveredMachines;

struct PendantConfig {
    String wifiSsid;
    String wifiPass;
    String z1Host;
    uint16_t z1Port = Z1_DEFAULT_TCP_PORT;
    String monHost;
    uint16_t monPort = MONITOR_DEFAULT_PORT;
    uint8_t blDuty = DEFAULT_BL_DUTY;
    uint8_t rotation = DEFAULT_ROTATION;
    String tz = DEFAULT_POSIX_TZ;
    uint32_t dimSec = DEFAULT_DIM_SEC;
    uint32_t offSec = DEFAULT_OFF_SEC;
    uint32_t sleepSec = DEFAULT_SLEEP_SEC;
};

struct RawToolStage {
    int toolNumber = -1;
    String toolName;
    int opCount = 1;
    int estimatedSec = 0;
    int scaledRemSec = 0;
    float progressPct = 0.0f;
    String status;
};

struct RawTimelineSeg {
    int toolNumber = -1;
    String name;
    bool requiresToolChange = false;
    float scaledDurationSec = 1.0f;
    float scaledRemSec = 0.0f;
    float progressPct = 0.0f;
    String status;
};

struct MonitorEnrichment {
    bool online = false;
    bool everAttempted = false;
    uint32_t seqId = 0;
    uint32_t updatedAtMs = 0;

    bool monZ1Connected = false;
    bool monSdBackoff = false;
    String machState = "Idle";
    int machActiveTool = -1;
    int machTargetTool = -1;
    float machFeedOv = 100.0f;
    float machSpindleOv = 100.0f;
    float machFilePct = 0.0f;
    String machSdFilename;

    bool jobLoaded = false;
    String jobTitle;
    String jobFilename;
    String activeToolName;
    String opName;
    float scaledTotalSec = 0.0f;
    int remSec = 0;
    float overallPct = 0.0f;

    bool tcWait = false;
    bool tcHas = false;
    int tcEtaSec = 0;
    int tcTool = -1;
    String tcName;
    String tcNextOpName;
    int tcLeft = 0;

    bool xferActive = false;
    String xferDirection;
    String xferStage;
    String xferFilename;
    float xferPct = 0.0f;
    uint32_t xferBytesDone = 0;
    uint32_t xferBytesTotal = 0;

    std::vector<RawToolStage> tools;
    std::vector<RawTimelineSeg> segments;
};

struct MonitorNotifyStats {
    bool bound = false;
    uint32_t rxCount = 0;
    String lastBoot;
    uint32_t lastSeq = 0;
    String lastReason;
    uint32_t lastAtMs = 0;
};

PendantConfig cfg;
MonitorEnrichment monEnrich;
MonitorNotifyStats monNotifyStats;
SemaphoreHandle_t monMutex = nullptr;
TaskHandle_t monPollTaskHandle = nullptr;

std::atomic<bool> monPollInFlight{false};
std::atomic<bool> wifiReconfigBusy{false};
std::atomic<bool> forceImmediateMonPoll{false};
std::atomic<bool> forceImmediateUiRender{false};
std::atomic<bool> notifyUdpBoundInit{false};
std::atomic<bool> notifyUdpRebindNeeded{false};
std::atomic<bool> resetNotifyDedup{false};
std::atomic<uint32_t> activeMonPollIntervalMs{MON_POLL_IDLE_MS};
std::atomic<uint32_t> monPollsCount{0};

// Wall-clock synchronization state (HTTP Date GMT header + NTP fallback)
std::atomic<int64_t> syncedUtcEpoch{0};
std::atomic<uint32_t> syncedUtcAtMs{0};

// Local 1 Hz countdown accumulator anchored to latest monitor snapshot
uint32_t lastCountdownSnapSeq = 0;
uint32_t lastLoopTickMs = 0;
double accumulatedRunScaledMs = 0.0;

String prevZ1State;
int prevZ1Tool = -99;

bool apModeActive = false;
String softApPass;
uint32_t lastTcpConnectAttemptMs = 0;
uint32_t lastDisplayRenderMs = 0;
uint32_t lastSerialStatusMs = 0;
uint32_t previewToolSwapUntilMs = 0;
uint32_t previewMultiToolUntilMs = 0;
int previewMultiToolCount = 0;
uint32_t previewBatteryUntilMs = 0;
int previewBatteryPct = 80;
uint32_t previewApSetupUntilMs = 0;
String previewApSetupPass;
String serialCmdBuf;

struct ImuMotionState {
    bool present = false;
    uint8_t i2cAddr = 0x6B;
    bool emaSeeded = false;
    float ax = 0.0f;
    float ay = 0.0f;
    float az = 1.0f;
    float mag = 1.0f;
    float deltaG = 0.0f;
    float emaAx = 0.0f;
    float emaAy = 0.0f;
    float emaAz = 1.0f;
    uint32_t lastPollMs = 0;
    uint32_t motionCount = 0;
};

struct PowerSenseState {
    bool seeded = false;
    bool usbHostSof = false;
    bool usbConnected = true;
    bool noBatterySig = false;
    float vbatRawV = 0.0f;
    float vbatEmaV = 0.0f;
    float vbatRippleV = 0.0f;
    int batteryPct = -1; // -1 when on USB with no valid battery signature
    float ringV[8] = {0.0f};
    uint8_t ringIdx = 0;
    uint8_t ringCount = 0;
    uint32_t prevSofFrame = 0xFFFFFFFFU;
    uint32_t lastSofMs = 0;
    uint32_t lastAdcMs = 0;
};

ImuMotionState imuState;
PowerSenseState powerState;
uint32_t lastActivityMs = 0;
String lastWakeReason = "boot";
String bootWakeCauseStr = "power_on";

void applyTimezoneEnv(const String& tzStr) {
    const char* val = tzStr.length() > 0 ? tzStr.c_str() : DEFAULT_POSIX_TZ;
    setenv("TZ", val, 1);
    tzset();
}

// Parse RFC 7231 HTTP Date header: "Wed, 18 Nov 2026 04:58:41 GMT" -> Unix UTC epoch
time_t parseHttpDateToUtcEpoch(const String& hdr) {
    if (hdr.length() < 20) return 0;
    int comma = hdr.indexOf(',');
    String rest = (comma >= 0) ? hdr.substring(comma + 1) : hdr;
    rest.trim();

    int day = 0, year = 0, hh = 0, mm = 0, ss = 0;
    char monBuf[8] = {0};
    if (std::sscanf(rest.c_str(), "%d %7s %d %d:%d:%d", &day, monBuf, &year, &hh, &mm, &ss) != 6) {
        return 0;
    }
    if (year < 2024 || year > 2100 || day < 1 || day > 31) return 0;

    static const char* kMonths[12] = {
        "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
    };
    int month = 0;
    for (int i = 0; i < 12; ++i) {
        if (strncasecmp(monBuf, kMonths[i], 3) == 0) {
            month = i + 1;
            break;
        }
    }
    if (month == 0) return 0;

    // Howard Hinnant civil-to-days (exact proleptic Gregorian days since 1970-01-01)
    const int y = year - (month <= 2 ? 1 : 0);
    const int era = (y >= 0 ? y : y - 399) / 400;
    const unsigned yoe = static_cast<unsigned>(y - era * 400);
    const unsigned doy = (153U * static_cast<unsigned>(month + (month > 2 ? -3 : 9)) + 2U) / 5U +
                         static_cast<unsigned>(day) - 1U;
    const unsigned doe = yoe * 365U + yoe / 4U - yoe / 100U + doy;
    const int64_t days = static_cast<int64_t>(era) * 146097LL + static_cast<int64_t>(doe) - 719468LL;
    const int64_t secs = days * 86400LL +
                         static_cast<int64_t>(hh) * 3600LL +
                         static_cast<int64_t>(mm) * 60LL +
                         static_cast<int64_t>(ss);
    return (secs > 1700000000LL) ? static_cast<time_t>(secs) : 0;
}

void noteServerUtcEpoch(time_t utcNow, uint32_t nowMs) {
    if (utcNow <= 1700000000) return;
    syncedUtcEpoch.store(static_cast<int64_t>(utcNow), std::memory_order_release);
    syncedUtcAtMs.store(nowMs, std::memory_order_release);

    // Seed system clock when NTP hasn't synced (e.g. offline shop LAN)
    const time_t sysNow = time(nullptr);
    if (sysNow < 1700000000 || std::llabs(static_cast<long long>(sysNow) - static_cast<long long>(utcNow)) > 30LL) {
        struct timeval tv = {};
        tv.tv_sec = utcNow;
        tv.tv_usec = 0;
        settimeofday(&tv, nullptr);
    }
}

time_t getCurrentUtcEpoch(uint32_t nowMs) {
    const int64_t baseUtc = syncedUtcEpoch.load(std::memory_order_acquire);
    if (baseUtc > 1700000000LL) {
        const uint32_t baseMs = syncedUtcAtMs.load(std::memory_order_acquire);
        return static_cast<time_t>(baseUtc + static_cast<int64_t>((nowMs - baseMs) / 1000U));
    }
    const time_t sysNow = time(nullptr);
    return (sysNow > 1700000000) ? sysNow : 0;
}

String formatLocalWallClock(time_t targetUtc) {
    if (targetUtc <= 1700000000) return String("");
    struct tm tmLocal = {};
    if (!localtime_r(&targetUtc, &tmLocal)) return String("");
    int hr12 = tmLocal.tm_hour % 12;
    if (hr12 == 0) hr12 = 12;
    char buf[16];
    std::snprintf(buf, sizeof(buf), "%d:%02d %s",
                  hr12, tmLocal.tm_min, (tmLocal.tm_hour >= 12) ? "PM" : "AM");
    return String(buf);
}

MonitorEnrichment getMonitorEnrichmentCopy() {
    MonitorEnrichment snap;
    if (monMutex && xSemaphoreTake(monMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        snap = monEnrich;
        xSemaphoreGive(monMutex);
    } else {
        snap = monEnrich;
    }
    return snap;
}

void setMonitorEnrichmentCopy(const MonitorEnrichment& next) {
    if (monMutex && xSemaphoreTake(monMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        monEnrich = next;
        xSemaphoreGive(monMutex);
    } else {
        monEnrich = next;
    }
}

void getMonitorTargetCopy(String& outHost, uint16_t& outPort) {
    if (monMutex && xSemaphoreTake(monMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        outHost = cfg.monHost;
        outPort = cfg.monPort;
        xSemaphoreGive(monMutex);
    } else {
        outHost = cfg.monHost;
        outPort = cfg.monPort;
    }
}

MonitorNotifyStats getMonitorNotifyStatsCopy() {
    MonitorNotifyStats snap;
    if (monMutex && xSemaphoreTake(monMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        snap = monNotifyStats;
        xSemaphoreGive(monMutex);
    } else {
        snap = monNotifyStats;
    }
    return snap;
}

void setMonitorNotifyBound(bool bound) {
    if (monMutex && xSemaphoreTake(monMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        monNotifyStats.bound = bound;
        xSemaphoreGive(monMutex);
    } else {
        monNotifyStats.bound = bound;
    }
}

void recordMonitorNotifyAccepted(const String& boot, uint32_t seq, const String& reason, uint32_t rxAtMs) {
    if (monMutex && xSemaphoreTake(monMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        monNotifyStats.rxCount += 1U;
        monNotifyStats.lastBoot = boot;
        monNotifyStats.lastSeq = seq;
        monNotifyStats.lastReason = reason;
        monNotifyStats.lastAtMs = rxAtMs;
        xSemaphoreGive(monMutex);
    } else {
        monNotifyStats.rxCount += 1U;
        monNotifyStats.lastBoot = boot;
        monNotifyStats.lastSeq = seq;
        monNotifyStats.lastReason = reason;
        monNotifyStats.lastAtMs = rxAtMs;
    }
}

void waitForMonitorPollIdle(uint32_t maxWaitMs = 1500) {
    const uint32_t startMs = millis();
    while (monPollInFlight.load(std::memory_order_acquire) && (millis() - startMs) < maxWaitMs) {
        delay(5);
    }
}

void normalizeSleepTimeouts(PendantConfig& c) {
    if (c.dimSec > 86400U) c.dimSec = 86400U;
    if (c.offSec > 86400U) c.offSec = 86400U;
    if (c.sleepSec > 86400U) c.sleepSec = 86400U;
    if (c.offSec > 0U && c.dimSec > 0U && c.offSec < c.dimSec) {
        c.offSec = c.dimSec;
    }
    if (c.sleepSec > 0U && c.offSec > 0U && c.sleepSec < c.offSec) {
        c.sleepSec = c.offSec;
    }
    if (c.sleepSec > 0U && c.dimSec > 0U && c.sleepSec < c.dimSec) {
        c.sleepSec = c.dimSec;
    }
}

String generateUnambiguousPassphrase(size_t len = 10) {
    static constexpr char kAlphabet[] =
        "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
    constexpr uint32_t alphaLen = sizeof(kAlphabet) - 1U;
    String out;
    out.reserve(len);
    for (size_t i = 0; i < len; ++i) {
        out += kAlphabet[esp_random() % alphaLen];
    }
    return out;
}

void noteActivity(uint32_t nowMs, const char* reason) {
    lastActivityMs = nowMs;
    if (reason != nullptr && reason[0] != '\0') {
        lastWakeReason = reason;
    }
}

// ============================================================================
// Pure-Wire QMI8658 6-Axis IMU Driver (Accelerometer-only, 10 Hz motion wake)
// ============================================================================
bool qmiWriteReg(uint8_t addr, uint8_t reg, uint8_t val) {
    Wire.beginTransmission(addr);
    Wire.write(reg);
    Wire.write(val);
    return Wire.endTransmission(true) == 0;
}

bool qmiReadBytes(uint8_t addr, uint8_t reg, uint8_t* out, size_t len) {
    Wire.beginTransmission(addr);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0) {
        return false;
    }
    const size_t got = Wire.requestFrom(static_cast<int>(addr), static_cast<int>(len), static_cast<int>(true));
    if (got != len) {
        while (Wire.available() > 0) (void)Wire.read();
        return false;
    }
    for (size_t i = 0; i < len; ++i) {
        out[i] = static_cast<uint8_t>(Wire.read());
    }
    return true;
}

bool sampleQmi8658(uint32_t nowMs, bool seedBaseline) {
    if (!imuState.present) return false;
    uint8_t raw[6] = {0};
    if (!qmiReadBytes(imuState.i2cAddr, 0x35, raw, sizeof(raw))) {
        return false;
    }
    const int16_t rx = static_cast<int16_t>((static_cast<uint16_t>(raw[1]) << 8) | raw[0]);
    const int16_t ry = static_cast<int16_t>((static_cast<uint16_t>(raw[3]) << 8) | raw[2]);
    const int16_t rz = static_cast<int16_t>((static_cast<uint16_t>(raw[5]) << 8) | raw[4]);

    // CTRL2 = 0x16 -> +/-4g full scale = 8192 LSB/g
    constexpr float kInvLsbPerG = 1.0f / 8192.0f;
    const float ax = static_cast<float>(rx) * kInvLsbPerG;
    const float ay = static_cast<float>(ry) * kInvLsbPerG;
    const float az = static_cast<float>(rz) * kInvLsbPerG;
    const float mag = std::sqrt(ax * ax + ay * ay + az * az);

    imuState.ax = ax;
    imuState.ay = ay;
    imuState.az = az;
    imuState.mag = mag;
    imuState.lastPollMs = nowMs;

    if (seedBaseline || !imuState.emaSeeded) {
        imuState.emaAx = ax;
        imuState.emaAy = ay;
        imuState.emaAz = az;
        imuState.deltaG = 0.0f;
        imuState.emaSeeded = true;
        return true;
    }

    const float dx = ax - imuState.emaAx;
    const float dy = ay - imuState.emaAy;
    const float dz = az - imuState.emaAz;
    const float delta = std::sqrt(dx * dx + dy * dy + dz * dz);
    imuState.deltaG = delta;

    constexpr float kEmaAlpha = 0.15f;
    imuState.emaAx += kEmaAlpha * dx;
    imuState.emaAy += kEmaAlpha * dy;
    imuState.emaAz += kEmaAlpha * dz;

    if (delta >= IMU_MOTION_WAKE_G) {
        imuState.motionCount += 1U;
        noteActivity(nowMs, "imu_motion");
    }
    return true;
}

void initQmi8658(uint32_t nowMs) {
    Wire.begin(IMU_I2C_SDA_PIN, IMU_I2C_SCL_PIN, 300000UL);
    const uint8_t addrs[2] = {0x6B, 0x6A};
    for (uint8_t cand : addrs) {
        uint8_t who = 0;
        if (qmiReadBytes(cand, 0x00, &who, 1) && who == 0x05) {
            imuState.present = true;
            imuState.i2cAddr = cand;
            break;
        }
    }
    if (!imuState.present) {
        Serial.println("[IMU] QMI8658 not detected on I2C (SDA=15, SCL=7)");
        return;
    }

    (void)qmiWriteReg(imuState.i2cAddr, 0x60, 0xB0); // Soft reset
    delay(15);
    (void)qmiWriteReg(imuState.i2cAddr, 0x02, 0x40); // CTRL1: ADDR_AI=1 auto-increment, little-endian
    (void)qmiWriteReg(imuState.i2cAddr, 0x03, 0x16); // CTRL2: +/-4g (8192 LSB/g), 125 Hz ODR
    (void)qmiWriteReg(imuState.i2cAddr, 0x06, 0x01); // CTRL5: Enable hardware Accel LPF
    (void)qmiWriteReg(imuState.i2cAddr, 0x08, 0x01); // CTRL7: aEN=1, gEN=0 (gyro off saves ~0.7 mA)
    delay(12);
    (void)sampleQmi8658(nowMs, true);
    Serial.printf("[IMU] QMI8658 initialized at 0x%02X (ax=%.2f ay=%.2f az=%.2f g)\n",
                  imuState.i2cAddr, imuState.ax, imuState.ay, imuState.az);
}

void powerDownQmi8658() {
    if (!imuState.present) return;
    (void)qmiWriteReg(imuState.i2cAddr, 0x08, 0x00); // CTRL7: disable sensors
    (void)qmiWriteReg(imuState.i2cAddr, 0x02, 0x02); // CTRL1: disable internal oscillator (< 10 uA)
}

// ============================================================================
// Battery ADC (GPIO 4 -> 200K/200K 2:1 on VBAT) & USB Host SOF Sense
// ============================================================================
int computeLipoPct(float v) {
    struct CurvePt {
        float v;
        float pct;
    };
    static constexpr CurvePt kCurve[] = {
        {3.30f,   0.0f},
        {3.50f,   7.0f},
        {3.65f,  20.0f},
        {3.75f,  45.0f},
        {3.85f,  65.0f},
        {4.00f,  85.0f},
        {4.15f, 100.0f},
    };
    constexpr size_t n = sizeof(kCurve) / sizeof(kCurve[0]);
    if (v <= kCurve[0].v) return 0;
    if (v >= kCurve[n - 1].v) return 100;
    for (size_t i = 0; i + 1 < n; ++i) {
        if (v >= kCurve[i].v && v <= kCurve[i + 1].v) {
            const float t = (v - kCurve[i].v) / (kCurve[i + 1].v - kCurve[i].v);
            return static_cast<int>(std::lround(kCurve[i].pct + t * (kCurve[i + 1].pct - kCurve[i].pct)));
        }
    }
    return 100;
}

float readCalibratedVbatVolts() {
    uint32_t sumMv = 0;
    for (int i = 0; i < 4; ++i) {
        sumMv += static_cast<uint32_t>(analogReadMilliVolts(BAT_ADC_PIN));
    }
    // R9 = 200K, R11 = 200K -> exact 2:1 divider on VBAT
    return 0.002f * (0.25f * static_cast<float>(sumMv));
}

void updatePowerClassification(uint32_t nowMs, float sampleV) {
    powerState.vbatRawV = sampleV;
    if (!powerState.seeded) {
        powerState.vbatEmaV = sampleV;
        powerState.seeded = true;
    } else {
        powerState.vbatEmaV += 0.20f * (sampleV - powerState.vbatEmaV);
    }

    powerState.ringV[powerState.ringIdx] = sampleV;
    powerState.ringIdx = static_cast<uint8_t>((powerState.ringIdx + 1U) % 8U);
    if (powerState.ringCount < 8U) powerState.ringCount += 1U;

    float minV = powerState.ringV[0];
    float maxV = powerState.ringV[0];
    for (uint8_t i = 1; i < powerState.ringCount; ++i) {
        minV = std::min(minV, powerState.ringV[i]);
        maxV = std::max(maxV, powerState.ringV[i]);
    }
    powerState.vbatRippleV = maxV - minV;

    const bool usbHostActive = (powerState.lastSofMs != 0U) && ((nowMs - powerState.lastSofMs) < 800U);
    const bool noBat = (powerState.vbatEmaV < 2.85f) ||
                       (powerState.vbatEmaV > 4.28f) ||
                       (powerState.vbatRippleV > 0.12f);
    const bool dumbBrickCv = !usbHostActive && !noBat && (powerState.vbatEmaV >= 4.205f);

    powerState.usbHostSof = usbHostActive;
    powerState.noBatterySig = noBat;
    powerState.usbConnected = usbHostActive || noBat || dumbBrickCv;
    if (powerState.usbConnected && noBat) {
        powerState.batteryPct = -1;
    } else {
        powerState.batteryPct = computeLipoPct(powerState.vbatEmaV);
    }
    powerState.lastAdcMs = nowMs;
}

void pollUsbSofFrameCounter(uint32_t nowMs) {
    // Read hardware 11-bit 1 kHz SOF frame counter directly (immune to HWCDC ISR clearing int_raw)
    const uint32_t f = USB_SERIAL_JTAG.fram_num.sof_frame_index;
    if (powerState.prevSofFrame == 0xFFFFFFFFU) {
        powerState.prevSofFrame = f;
    } else if (f != powerState.prevSofFrame) {
        powerState.prevSofFrame = f;
        powerState.lastSofMs = (nowMs == 0U) ? 1U : nowMs;
    }
}

void initPowerSense(uint32_t nowMs) {
    analogSetPinAttenuation(BAT_ADC_PIN, ADC_11db);
    powerState.prevSofFrame = USB_SERIAL_JTAG.fram_num.sof_frame_index;
    delay(4); // 1 kHz USB host SOF advances sof_frame_index by +4 in 4 ms when plugged into PC/hub
    pollUsbSofFrameCounter(millis());
    updatePowerClassification(millis(), readCalibratedVbatVolts());
    (void)nowMs;
}

void pollSensorsAndInput(uint32_t nowMs) {
    pollUsbSofFrameCounter(nowMs);
    if ((nowMs - powerState.lastAdcMs) >= ADC_POLL_INTERVAL_MS) {
        updatePowerClassification(nowMs, readCalibratedVbatVolts());
    }
    if (display_ui::pollBootButtonPressed(nowMs)) {
        noteActivity(nowMs, "boot_button");
        forceImmediateUiRender.store(true, std::memory_order_release);
    }
    if (imuState.present && (nowMs - imuState.lastPollMs) >= IMU_POLL_INTERVAL_MS) {
        const uint32_t prevMotion = imuState.motionCount;
        (void)sampleQmi8658(nowMs, false);
        if (imuState.motionCount != prevMotion &&
            display_ui::getScreenPowerMode() != display_ui::ScreenPowerMode::ACTIVE) {
            forceImmediateUiRender.store(true, std::memory_order_release);
        }
    }
}

void loadConfig() {
    display_ui::ScopedRgbFlashGuard flashGuard;
    prefs.begin("z1_pendant", true);
    cfg.wifiSsid = prefs.getString("ssid", "");
    cfg.wifiPass = prefs.getString("pass", "");
    cfg.z1Host = prefs.getString("z1_host", "");
    cfg.z1Port = static_cast<uint16_t>(prefs.getUShort("z1_port", Z1_DEFAULT_TCP_PORT));
    const String loadedMonHost = prefs.getString("mon_host", "");
    const uint16_t loadedMonPort = static_cast<uint16_t>(prefs.getUShort("mon_port", MONITOR_DEFAULT_PORT));
    cfg.blDuty = prefs.getUChar("bl_duty", DEFAULT_BL_DUTY);
    cfg.rotation = prefs.getUChar("lcd_rot", DEFAULT_ROTATION);
    if (cfg.rotation != 1 && cfg.rotation != 3) cfg.rotation = DEFAULT_ROTATION;
    cfg.tz = prefs.getString("tz", DEFAULT_POSIX_TZ);
    if (cfg.tz.length() == 0) cfg.tz = DEFAULT_POSIX_TZ;
    cfg.dimSec = prefs.getULong("dim_sec", DEFAULT_DIM_SEC);
    cfg.offSec = prefs.getULong("off_sec", DEFAULT_OFF_SEC);
    cfg.sleepSec = prefs.getULong("sleep_sec", DEFAULT_SLEEP_SEC);
    prefs.end();

    normalizeSleepTimeouts(cfg);
    applyTimezoneEnv(cfg.tz);

    if (monMutex && xSemaphoreTake(monMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        cfg.monHost = loadedMonHost;
        cfg.monPort = loadedMonPort;
        xSemaphoreGive(monMutex);
    } else {
        cfg.monHost = loadedMonHost;
        cfg.monPort = loadedMonPort;
    }
}

void saveConfig() {
    normalizeSleepTimeouts(cfg);
    display_ui::ScopedRgbFlashGuard flashGuard;
    prefs.begin("z1_pendant", false);
    prefs.putString("ssid", cfg.wifiSsid);
    prefs.putString("pass", cfg.wifiPass);
    prefs.putString("z1_host", cfg.z1Host);
    prefs.putUShort("z1_port", cfg.z1Port);
    prefs.putString("mon_host", cfg.monHost);
    prefs.putUShort("mon_port", cfg.monPort);
    prefs.putUChar("bl_duty", cfg.blDuty);
    prefs.putUChar("lcd_rot", cfg.rotation);
    prefs.putString("tz", cfg.tz);
    prefs.putULong("dim_sec", cfg.dimSec);
    prefs.putULong("off_sec", cfg.offSec);
    prefs.putULong("sleep_sec", cfg.sleepSec);
    prefs.end();
}

uint32_t computeAdaptiveMonitorPollMs(
    bool monOnline,
    bool monEverAttempted,
    const String& effState,
    bool tcWait,
    bool tcHas,
    int liveTcEtaSec,
    int liveRemSec,
    bool xferActive
) {
    if (!monOnline) {
        const bool bootRetryWindow = (monPollsCount.load(std::memory_order_relaxed) < 3U);
        return (monEverAttempted && !bootRetryWindow) ? MON_POLL_OFFLINE_MS : 5000U;
    }
    if (xferActive) {
        return MON_POLL_TRANSFER_MS; // 1.5 s live SD transfer updates
    }
    String st = effState;
    st.toLowerCase();
    const bool isToolOrHold = tcWait || (st == "tool" || st == "hold" || st == "pause" || st == "door");
    const bool nearSwap = (st == "run") && tcHas && (liveTcEtaSec > 0 && liveTcEtaSec <= 45);
    const bool nearFinish = (st == "run") && (liveRemSec > 0 && liveRemSec <= 30);
    if (isToolOrHold || nearSwap || nearFinish) {
        return MON_POLL_NEAR_SWAP_MS; // 8 s
    }
    if (st == "run") {
        return MON_POLL_STEADY_RUN_MS; // 60 s
    }
    return MON_POLL_IDLE_MS; // 180 s
}

void tickLocalCountdownAccumulator(uint32_t nowMs, const MonitorEnrichment& mon) {
    if (lastLoopTickMs == 0) {
        lastLoopTickMs = nowMs;
    }
    const uint32_t dtMs = nowMs - lastLoopTickMs;
    lastLoopTickMs = nowMs;

    if (mon.seqId != lastCountdownSnapSeq) {
        lastCountdownSnapSeq = mon.seqId;
        accumulatedRunScaledMs = 0.0;
        return;
    }

    const bool directValid = z1Tcp.connected() && liveTelem.valid;
    String effState = directValid ? liveTelem.state : (mon.online ? mon.machState : String("Idle"));
    effState.toLowerCase();
    if (effState == "run" && dtMs > 0 && dtMs < 5000U) {
        double feedScale = 1.0;
        if (directValid && mon.machFeedOv > 5.0f && liveTelem.feedOverridePct > 5.0f) {
            feedScale = static_cast<double>(liveTelem.feedOverridePct) / static_cast<double>(mon.machFeedOv);
        }
        accumulatedRunScaledMs += static_cast<double>(dtMs) * feedScale;
    }
}

display_ui::UiSnapshot buildUiSnapshotFromInputs(
    uint32_t nowMs,
    const MonitorEnrichment& mon,
    bool directZ1,
    const z1::Z1Telemetry& telem,
    int localDrainSec
) {
    display_ui::UiSnapshot snap;
    snap.wifiConnected = (WiFi.status() == WL_CONNECTED);
    snap.apMode = apModeActive;
    snap.apIp = WiFi.softAPIP().toString();
    snap.apPass = softApPass;

    if (previewBatteryUntilMs != 0U && static_cast<int32_t>(previewBatteryUntilMs - nowMs) > 0) {
        snap.usbConnected = false;
        snap.batteryPct = constrain(previewBatteryPct, 0, 100);
    } else {
        previewBatteryUntilMs = 0U;
        snap.usbConnected = powerState.usbConnected;
        snap.batteryPct = (powerState.batteryPct >= 0) ? powerState.batteryPct : 0;
    }

    snap.z1Connected = directZ1 || (mon.online && mon.monZ1Connected);
    snap.z1Searching = snap.wifiConnected && !snap.z1Connected;
    snap.sdBackoff = tracker.inSdBackoff(nowMs) || (mon.online && mon.monSdBackoff);
    snap.monOnline = mon.online;
    snap.jobLoaded = mon.online && mon.jobLoaded;

    if (directZ1 && telem.valid) {
        snap.effectiveState = telem.state;
        snap.activeTool = telem.activeTool;
        snap.feedOvPct = static_cast<int>(telem.feedOverridePct + 0.5f);
        snap.spindleOvPct = static_cast<int>(telem.spindleOverridePct + 0.5f);
    } else if (mon.online) {
        snap.effectiveState = mon.machState;
        snap.activeTool = mon.machActiveTool;
        snap.feedOvPct = static_cast<int>(mon.machFeedOv + 0.5f);
        snap.spindleOvPct = static_cast<int>(mon.machSpindleOv + 0.5f);
    } else {
        snap.effectiveState = "Idle";
    }

    String stLow = snap.effectiveState;
    stLow.toLowerCase();
    const bool isRunning = (stLow == "run");

    // Overall % and titles
    if (mon.online && mon.jobLoaded) {
        snap.jobTitle = mon.jobTitle.length() > 0 ? mon.jobTitle : mon.jobFilename;
        snap.opName = mon.opName;
        snap.activeToolName = mon.activeToolName;
        snap.remSec = std::max(0, mon.remSec - localDrainSec);
        if (mon.scaledTotalSec > 1.0f && localDrainSec > 0) {
            const float deltaPct = (100.0f * static_cast<float>(localDrainSec)) / mon.scaledTotalSec;
            snap.overallPct = constrain(mon.overallPct + deltaPct, 0.0f, 100.0f);
        } else {
            snap.overallPct = constrain(mon.overallPct, 0.0f, 100.0f);
        }
    } else {
        snap.jobTitle = tracker.sdFilename.length() > 0 ? tracker.sdFilename : mon.machSdFilename;
        snap.overallPct = directZ1 ? constrain(telem.filePct, 0.0f, 100.0f) : 0.0f;
        snap.remSec = 0;
    }

    int targetTool = -1;
    if (mon.online && mon.tcTool >= 0) {
        targetTool = mon.tcTool;
    } else if (directZ1 && telem.valid && telem.targetTool >= 0) {
        targetTool = telem.targetTool;
    } else if (mon.online && mon.machTargetTool >= 0) {
        targetTool = mon.machTargetTool;
    }

    const bool isToolWait = (snap.z1Connected || snap.monOnline) && ((mon.online && mon.tcWait) || (stLow == "tool"));
    snap.tcWait = isToolWait;
    snap.tcHas = mon.online && mon.tcHas;
    snap.tcEtaSec = (snap.tcHas && !isToolWait) ? std::max(0, mon.tcEtaSec - localDrainSec) : 0;
    snap.tcTool = targetTool;
    snap.tcName = mon.tcName;
    snap.tcLeft = mon.tcLeft;

    snap.xferActive = mon.online && mon.xferActive;
    if (snap.xferActive) {
        snap.xferDirection = mon.xferDirection;
        snap.xferStage = mon.xferStage;
        snap.xferFilename = mon.xferFilename;
        snap.xferPct = constrain(mon.xferPct, 0.0f, 100.0f);
        snap.xferBytesDone = mon.xferBytesDone;
        snap.xferBytesTotal = mon.xferBytesTotal;
    }

    const time_t nowUtc = getCurrentUtcEpoch(nowMs);
    if (nowUtc > 1700000000) {
        snap.currentWallStr = formatLocalWallClock(nowUtc);
    }
    if (nowUtc > 1700000000 && snap.remSec > 0) {
        snap.jobFinishWallStr = formatLocalWallClock(nowUtc + static_cast<time_t>(snap.remSec));
    }
    if (nowUtc > 1700000000 && snap.tcHas && !isToolWait) {
        snap.tcFinishWallStr = formatLocalWallClock(nowUtc + static_cast<time_t>(snap.tcEtaSec));
    }

    // Drain local 1s countdown across pre-collapsed tool stages & compute cumulative swap ETAs + wall-clock times
    if (mon.online && !mon.tools.empty()) {
        int remDrain = isRunning ? localDrainSec : 0;
        snap.tools.reserve(mon.tools.size());
        for (const auto& rt : mon.tools) {
            display_ui::ToolStageView tv;
            tv.toolNumber = rt.toolNumber;
            tv.toolName = rt.toolName;
            tv.opCount = std::max(1, rt.opCount);
            tv.progressPct = rt.progressPct;
            tv.stageDurationSec = std::max(0, rt.estimatedSec);
            tv.status = rt.status;
            tv.stageRemSec = std::max(0, rt.scaledRemSec);

            if (tv.status != "completed" && remDrain > 0) {
                const int take = std::min(remDrain, tv.stageRemSec);
                tv.stageRemSec -= take;
                remDrain -= take;
                if (tv.stageDurationSec > 0) {
                    tv.progressPct = constrain(
                        100.0f * (1.0f - (static_cast<float>(tv.stageRemSec) / static_cast<float>(tv.stageDurationSec))),
                        0.0f, 100.0f);
                }
                if (tv.stageRemSec == 0 && tv.stageDurationSec > 0) {
                    tv.status = "completed";
                    tv.progressPct = 100.0f;
                } else if (tv.status == "upcoming") {
                    tv.status = "active";
                }
            }
            snap.tools.push_back(tv);
        }

        // When Z1 pauses 1-2 lookahead lines before a tool swap, z1-monitor marks the finishing
        // stage (e.g. T7 at 99.9%, 0.3s left) as "waiting_tool" while targetTool is T15.
        // Promote that nearly-finished stage to "completed" and promote targetTool stage to "waiting_tool"!
        if (isToolWait && targetTool >= 0) {
            for (size_t i = 0; i + 1 < snap.tools.size(); ++i) {
                auto& cur = snap.tools[i];
                auto& nxt = snap.tools[i + 1];
                if (cur.status != "completed" &&
                    cur.toolNumber != targetTool &&
                    (cur.progressPct >= 90.0f || cur.stageRemSec <= 5) &&
                    nxt.toolNumber == targetTool) {
                    cur.status = "completed";
                    cur.stageRemSec = 0;
                    cur.progressPct = 100.0f;
                    nxt.status = "waiting_tool";
                    nxt.swapEtaSec = 0;
                    break;
                }
            }
        }

        // Compute cumulative swap ETA & stage finish wall-clock from the first non-completed stage.
        // Only fall back to stageDurationSec when a stage hasn't started yet (progressPct <= 0.1%),
        // never when an active/finishing stage's remaining sub-second rounds to 0!
        int cumSec = 0;
        bool seenFirstPending = false;
        for (auto& tv : snap.tools) {
            if (tv.status == "completed") {
                tv.swapEtaSec = 0;
                continue;
            }
            if (!seenFirstPending) {
                seenFirstPending = true;
                tv.swapEtaSec = 0;
                const int curRem = ((tv.status == "upcoming" || tv.status == "waiting_tool") &&
                                    tv.progressPct <= 0.5f && tv.stageRemSec == 0)
                    ? tv.stageDurationSec
                    : tv.stageRemSec;
                cumSec += curRem;
                if (nowUtc > 1700000000 && cumSec > 0) {
                    tv.endWallStr = formatLocalWallClock(nowUtc + static_cast<time_t>(cumSec));
                }
            } else {
                tv.swapEtaSec = cumSec;
                if (nowUtc > 1700000000) {
                    tv.swapWallStr = formatLocalWallClock(nowUtc + static_cast<time_t>(tv.swapEtaSec));
                }
                const int stgLen = (tv.stageDurationSec > 0) ? tv.stageDurationSec : tv.stageRemSec;
                cumSec += stgLen;
                if (nowUtc > 1700000000 && cumSec > 0) {
                    tv.endWallStr = formatLocalWallClock(nowUtc + static_cast<time_t>(cumSec));
                }
            }
        }
    }

    // Drain local 1s countdown across timeline segments so playhead advances smoothly at 1 Hz
    if (mon.online && !mon.segments.empty()) {
        float remSegDrain = isRunning ? static_cast<float>(localDrainSec) : 0.0f;
        snap.segments.reserve(mon.segments.size());
        for (const auto& rs : mon.segments) {
            display_ui::TimelineSegView sv;
            sv.toolNumber = rs.toolNumber;
            sv.requiresToolChange = rs.requiresToolChange;
            sv.weightSec = std::max(0.05f, rs.scaledDurationSec);
            sv.progressPct = rs.progressPct;
            sv.status = rs.status;

            if (sv.status != "completed" && remSegDrain > 0.0f) {
                const float curRem = std::max(0.0f, rs.scaledRemSec);
                const float take = std::min(remSegDrain, curRem);
                const float leftAfter = curRem - take;
                remSegDrain -= take;
                if (rs.scaledDurationSec > 0.05f) {
                    sv.progressPct = constrain(100.0f * (1.0f - (leftAfter / rs.scaledDurationSec)), 0.0f, 100.0f);
                }
                if (leftAfter <= 0.05f && rs.scaledDurationSec > 0.05f) {
                    sv.status = "completed";
                    sv.progressPct = 100.0f;
                } else if (sv.status == "upcoming") {
                    sv.status = "active";
                }
            }
            snap.segments.push_back(sv);
        }

        if (isToolWait && targetTool >= 0) {
            for (size_t k = 0; k + 1 < snap.segments.size(); ++k) {
                auto& curS = snap.segments[k];
                auto& nxtS = snap.segments[k + 1];
                if (curS.status != "completed" &&
                    curS.toolNumber != targetTool &&
                    curS.progressPct >= 90.0f &&
                    nxtS.toolNumber == targetTool) {
                    curS.status = "completed";
                    curS.progressPct = 100.0f;
                    nxtS.status = "waiting_tool";
                    nxtS.progressPct = 0.0f;
                    if (k + 1 < mon.segments.size() && mon.segments[k + 1].name.length() > 0) {
                        snap.opName = mon.segments[k + 1].name;
                    }
                    break;
                }
            }
            if (mon.tcNextOpName.length() > 0) {
                snap.opName = mon.tcNextOpName;
            }
        }
    }

    return snap;
}

// Construct a synthetic lookahead-pause Tool Swap payload matching real Z1 firmware behavior
// (where played_lines pauses 2 lines before end_line so stage 0 is at 99.9%, 0.31s->0s rem,
// "waiting_tool", while target_tool / next_tool_number is stage 1) for visual & unit verification.
display_ui::UiSnapshot makeDiagToolSwapPreviewSnapshot(uint32_t nowMs) {
    MonitorEnrichment syn;
    syn.online = true;
    syn.everAttempted = true;
    syn.monZ1Connected = true;
    syn.machState = "Tool";
    syn.machActiveTool = 7;
    syn.machTargetTool = 15;
    syn.jobLoaded = true;
    syn.jobTitle = "knot - OBVERSE";
    syn.opName = "Face Skim Pass";
    syn.scaledTotalSec = 1115.53f;
    syn.remSec = 632;
    syn.overallPct = 43.3f;
    syn.tcWait = true;
    syn.tcHas = true;
    syn.tcEtaSec = 0;
    syn.tcTool = 15;
    syn.tcName = "0.1mm\xC3\x97" "30\xC2\xB0 Fine Detail V-Bit";
    syn.tcNextOpName = "Specular Hologram Engrave";
    syn.tcLeft = 1;

    RawToolStage t0;
    t0.toolNumber = 7;
    t0.toolName = "3.175\xC3\x97" "12mm (1/8\") Flat Endmill";
    t0.opCount = 1;
    t0.estimatedSec = 483;
    t0.scaledRemSec = 0; // 0.31s rounded to 0
    t0.progressPct = 99.9f;
    t0.status = "waiting_tool";
    syn.tools.push_back(t0);

    RawToolStage t1;
    t1.toolNumber = 15;
    t1.toolName = "0.1mm\xC3\x97" "30\xC2\xB0 Fine Detail V-Bit";
    t1.opCount = 1;
    t1.estimatedSec = 632;
    t1.scaledRemSec = 632;
    t1.progressPct = 0.0f;
    t1.status = "upcoming";
    syn.tools.push_back(t1);

    RawTimelineSeg s0;
    s0.toolNumber = 7;
    s0.name = "Face Skim Pass";
    s0.requiresToolChange = false;
    s0.scaledDurationSec = 483.36f;
    s0.scaledRemSec = 0.31f;
    s0.progressPct = 99.9f;
    s0.status = "waiting_tool";
    syn.segments.push_back(s0);

    RawTimelineSeg s1;
    s1.toolNumber = 15;
    s1.name = "Specular Hologram Engrave";
    s1.requiresToolChange = true;
    s1.scaledDurationSec = 632.17f;
    s1.scaledRemSec = 632.17f;
    s1.progressPct = 0.0f;
    s1.status = "upcoming";
    syn.segments.push_back(s1);

    z1::Z1Telemetry synTelem;
    synTelem.valid = true;
    synTelem.state = "Tool";
    synTelem.activeTool = 7;
    synTelem.targetTool = 15;
    return buildUiSnapshotFromInputs(nowMs, syn, true, synTelem, 0);
}

display_ui::UiSnapshot makeDiagMultiToolPreviewSnapshot(uint32_t nowMs, int pendingTools) {
    pendingTools = constrain(pendingTools, 1, 5);
    MonitorEnrichment syn;
    syn.online = true;
    syn.everAttempted = true;
    syn.monZ1Connected = true;
    syn.machState = "Run";
    syn.machActiveTool = 7;
    syn.machTargetTool = (pendingTools >= 2) ? 15 : -1;
    syn.machFeedOv = 110.0f;
    syn.machSpindleOv = 100.0f;
    syn.jobLoaded = true;
    syn.jobTitle = "coin_relief_pro.nc";
    syn.opName = "3D Relief Roughing & Pocket";
    syn.scaledTotalSec = 3420.0f;
    syn.remSec = 2640;
    syn.overallPct = 22.8f;
    syn.tcWait = false;
    syn.tcHas = (pendingTools >= 2);
    syn.tcEtaSec = 540;
    syn.tcTool = 15;
    syn.tcName = "0.1mm\xC3\x97" "30\xC2\xB0 Fine Detail V-Bit";
    syn.tcLeft = std::max(0, pendingTools - 1);

    // Include one already-completed stage first so we verify completed stages stay on the bottom bar only
    {
        RawToolStage doneStg;
        doneStg.toolNumber = 3;
        doneStg.toolName = "3.175\xC3\x97" "12mm Facing Cutter";
        doneStg.opCount = 1;
        doneStg.estimatedSec = 420;
        doneStg.scaledRemSec = 0;
        doneStg.progressPct = 100.0f;
        doneStg.status = "completed";
        syn.tools.push_back(doneStg);

        RawTimelineSeg ds;
        ds.toolNumber = 3;
        ds.name = "Face Skim";
        ds.requiresToolChange = false;
        ds.scaledDurationSec = 420.0f;
        ds.scaledRemSec = 0.0f;
        ds.progressPct = 100.0f;
        ds.status = "completed";
        syn.segments.push_back(ds);
    }

    static const int kToolNums[5] = {7, 15, 9, 12, 4};
    static const char* kToolNames[5] = {
        "3.175\xC3\x97" "12mm (1/8\") Flat Endmill",
        "0.1mm\xC3\x97" "30\xC2\xB0 Fine Detail V-Bit",
        "1.0mm Ball Nose Tapered Bit",
        "0.5mm Micro Chamfer Mill",
        "2.0mm Contour Cutoff Endmill",
    };
    static const int kDurs[5] = {900, 780, 520, 310, 290};

    int totalRem = 0;
    for (int i = 0; i < pendingTools; ++i) {
        RawToolStage stg;
        stg.toolNumber = kToolNums[i];
        stg.toolName = kToolNames[i];
        stg.opCount = (i == 0) ? 2 : 1;
        stg.estimatedSec = kDurs[i];
        stg.scaledRemSec = (i == 0) ? 540 : kDurs[i];
        stg.progressPct = (i == 0) ? 40.0f : 0.0f;
        stg.status = (i == 0) ? "active" : "upcoming";
        syn.tools.push_back(stg);
        totalRem += stg.scaledRemSec;

        RawTimelineSeg seg;
        seg.toolNumber = kToolNums[i];
        seg.name = kToolNames[i];
        seg.requiresToolChange = true;
        seg.scaledDurationSec = static_cast<float>(kDurs[i]);
        seg.scaledRemSec = static_cast<float>(stg.scaledRemSec);
        seg.progressPct = stg.progressPct;
        seg.status = stg.status;
        syn.segments.push_back(seg);
    }
    syn.remSec = totalRem;

    z1::Z1Telemetry synTelem;
    synTelem.valid = true;
    synTelem.state = "Run";
    synTelem.activeTool = 7;
    synTelem.feedOverridePct = 110.0f;
    synTelem.spindleOverridePct = 100.0f;
    return buildUiSnapshotFromInputs(nowMs, syn, true, synTelem, 0);
}

display_ui::UiSnapshot makeUiSnapshot(uint32_t nowMs) {
    const MonitorEnrichment mon = getMonitorEnrichmentCopy();
    tickLocalCountdownAccumulator(nowMs, mon);

    if (previewApSetupUntilMs != 0 && static_cast<int32_t>(previewApSetupUntilMs - nowMs) > 0) {
        display_ui::UiSnapshot apSnap;
        apSnap.wifiConnected = false;
        apSnap.apMode = true;
        apSnap.apIp = "192.168.4.1";
        apSnap.apPass = previewApSetupPass;
        apSnap.usbConnected = powerState.usbConnected;
        apSnap.batteryPct = (powerState.batteryPct >= 0) ? powerState.batteryPct : 100;
        return apSnap;
    }
    previewApSetupUntilMs = 0;

    if (previewToolSwapUntilMs != 0 && static_cast<int32_t>(previewToolSwapUntilMs - nowMs) > 0) {
        return makeDiagToolSwapPreviewSnapshot(nowMs);
    }
    previewToolSwapUntilMs = 0;

    if (previewMultiToolUntilMs != 0 && static_cast<int32_t>(previewMultiToolUntilMs - nowMs) > 0) {
        return makeDiagMultiToolPreviewSnapshot(nowMs, previewMultiToolCount);
    }
    previewMultiToolUntilMs = 0;

    const bool directZ1 = z1Tcp.connected();
    const int localDrainSec = mon.online ? static_cast<int>(accumulatedRunScaledMs / 1000.0) : 0;
    display_ui::UiSnapshot snap = buildUiSnapshotFromInputs(nowMs, mon, directZ1, liveTelem, localDrainSec);

    String stLow = snap.effectiveState;
    stLow.toLowerCase();
    const bool isRunning = (stLow == "run");

    const uint32_t nextMonInterval = computeAdaptiveMonitorPollMs(
        mon.online, mon.everAttempted, snap.effectiveState,
        snap.tcWait, snap.tcHas, snap.tcEtaSec, snap.remSec, snap.xferActive);
    activeMonPollIntervalMs.store(nextMonInterval, std::memory_order_release);

    const bool nearToolOrHold = snap.tcWait ||
        (stLow == "tool" || stLow == "hold" || stLow == "pause" || stLow == "door") ||
        (isRunning && snap.tcHas && snap.tcEtaSec > 0 && snap.tcEtaSec <= 45) ||
        (isRunning && snap.remSec > 0 && snap.remSec <= 30);
    tracker.setAdaptivePollTier(nearToolOrHold, isRunning);

    return snap;
}

void startSoftApFallback() {
    if (apModeActive) return;
    if (softApPass.length() < 8) {
        softApPass = generateUnambiguousPassphrase(10);
    }
    wifiReconfigBusy.store(true, std::memory_order_release);
    waitForMonitorPollIdle();
    display_ui::ScopedRgbFlashGuard flashGuard;
    WiFi.persistent(false);
    WiFi.setSleep(false);
    WiFi.mode(cfg.wifiSsid.length() > 0 ? WIFI_AP_STA : WIFI_AP);
    (void)esp_wifi_set_storage(WIFI_STORAGE_RAM);
    WiFi.setSleep(false);
    (void)esp_wifi_set_ps(WIFI_PS_NONE);
    WiFi.softAP("Z1-Pendant-Setup", softApPass.c_str());
    apModeActive = true;
    wifiReconfigBusy.store(false, std::memory_order_release);
    Serial.printf("[WiFi] WPA2 SoftAP started: Z1-Pendant-Setup (passphrase on LCD) -> http://%s/\n",
                  WiFi.softAPIP().toString().c_str());
}

void shutdownSoftApIfStaConnected() {
    if (!apModeActive || WiFi.status() != WL_CONNECTED) return;
    wifiReconfigBusy.store(true, std::memory_order_release);
    waitForMonitorPollIdle();
    {
        display_ui::ScopedRgbFlashGuard flashGuard;
        WiFi.softAPdisconnect(true);
        WiFi.mode(WIFI_STA);
        (void)esp_wifi_set_storage(WIFI_STORAGE_RAM);
        WiFi.setSleep(false);
        (void)esp_wifi_set_ps(WIFI_PS_NONE);
        apModeActive = false;
    }
    configTzTime(cfg.tz.c_str(), "pool.ntp.org", "time.nist.gov");
    notifyUdpRebindNeeded.store(true, std::memory_order_release);
    wifiReconfigBusy.store(false, std::memory_order_release);
    forceImmediateMonPoll.store(true, std::memory_order_release);
    forceImmediateUiRender.store(true, std::memory_order_release);
    Serial.printf("[WiFi] STA connected (%s) -> disabled SoftAP (WIFI_STA only)\n",
                  WiFi.localIP().toString().c_str());
}

void connectWifi() {
    wifiReconfigBusy.store(true, std::memory_order_release);
    waitForMonitorPollIdle();
    display_ui::ScopedRgbFlashGuard flashGuard;
    WiFi.persistent(false);
    WiFi.setSleep(false);
    if (cfg.wifiSsid.length() == 0) {
        apModeActive = false;
        startSoftApFallback();
        wifiReconfigBusy.store(false, std::memory_order_release);
        return;
    }
    apModeActive = false;
    WiFi.softAPdisconnect(true);
    WiFi.mode(WIFI_STA);
    (void)esp_wifi_set_storage(WIFI_STORAGE_RAM);
    WiFi.setSleep(false);
    (void)esp_wifi_set_ps(WIFI_PS_NONE);
    WiFi.begin(cfg.wifiSsid.c_str(), cfg.wifiPass.c_str());
    Serial.printf("[WiFi] Connecting to '%s'...\n", cfg.wifiSsid.c_str());
    const uint32_t startMs = millis();
    while (WiFi.status() != WL_CONNECTED && (millis() - startMs) < 10000) {
        delay(200);
    }
    if (WiFi.status() == WL_CONNECTED) {
        WiFi.softAPdisconnect(true);
        WiFi.mode(WIFI_STA);
        WiFi.setSleep(false);
        (void)esp_wifi_set_ps(WIFI_PS_NONE);
        apModeActive = false;
        configTzTime(cfg.tz.c_str(), "pool.ntp.org", "time.nist.gov");
        notifyUdpRebindNeeded.store(true, std::memory_order_release);
        wifiReconfigBusy.store(false, std::memory_order_release);
        forceImmediateMonPoll.store(true, std::memory_order_release);
        Serial.printf("[WiFi] Connected (WIFI_STA)! Pendant IP: http://%s/\n",
                      WiFi.localIP().toString().c_str());
    } else {
        Serial.println("[WiFi] STA timeout; enabling WPA2 SoftAP fallback.");
        startSoftApFallback();
        wifiReconfigBusy.store(false, std::memory_order_release);
    }
}

[[noreturn]] void enterPendantDeepSleep() {
    Serial.println("[POWER] Idle deep-sleep timeout reached -> preparing ST7701, GPIO 6 hold & BOOT ext0...");
    wifiReconfigBusy.store(true, std::memory_order_release);
    waitForMonitorPollIdle(1500);

    if (z1Tcp.connected()) z1Tcp.stop();
    notifyUdp.stop();
    udpDiscovery.stop();
    WiFi.softAPdisconnect(true);
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);

    display_ui::prepareDisplayForDeepSleep();
    powerDownQmi8658();

    // Wait for BOOT (GPIO 0) release so active-low ext0 doesn't bounce awake immediately
    pinMode(0, INPUT_PULLUP);
    const uint32_t t0 = millis();
    while (digitalRead(0) == LOW && (millis() - t0) < 1000U) {
        delay(5);
    }

    rtc_gpio_pullup_en(GPIO_NUM_0);
    rtc_gpio_pulldown_dis(GPIO_NUM_0);
    esp_sleep_enable_ext0_wakeup(GPIO_NUM_0, 0); // Active-low BOOT button wakeup
    Serial.flush();
    delay(20);
    esp_deep_sleep_start();
}

void tickPowerManagement(uint32_t nowMs, const display_ui::UiSnapshot& snap) {
    String stLow = snap.effectiveState;
    stLow.toLowerCase();
    const bool urgentCnc = (snap.z1Connected || snap.monOnline) && (snap.tcWait || stLow == "alarm");
    if (urgentCnc) {
        noteActivity(nowMs, "cnc_alert");
    }

    const uint32_t stationarySec = (nowMs - lastActivityMs) / 1000U;
    const bool cncBusy = urgentCnc || snap.xferActive ||
                         (stLow == "run" || stLow == "tool" || stLow == "hold" ||
                          stLow == "pause" || stLow == "door");

    if (cfg.sleepSec > 0U &&
        stationarySec >= cfg.sleepSec &&
        !cncBusy &&
        !wifiReconfigBusy.load(std::memory_order_acquire)) {
        enterPendantDeepSleep();
    }

    display_ui::ScreenPowerMode targetMode = display_ui::ScreenPowerMode::ACTIVE;
    if (cfg.offSec > 0U && stationarySec >= cfg.offSec) {
        targetMode = display_ui::ScreenPowerMode::SCREEN_OFF;
    } else if (cfg.dimSec > 0U && stationarySec >= cfg.dimSec) {
        targetMode = display_ui::ScreenPowerMode::DIM;
    }

    if (targetMode != display_ui::getScreenPowerMode()) {
        Serial.printf("[POWER] %s -> %s (stationary=%lus, reason=%s)\n",
                      display_ui::screenPowerModeName(display_ui::getScreenPowerMode()),
                      display_ui::screenPowerModeName(targetMode),
                      static_cast<unsigned long>(stationarySec),
                      lastWakeReason.c_str());
        display_ui::setScreenPowerMode(targetMode, &snap, nowMs);
    }
}

void pollUdpDiscovery(uint32_t nowMs) {
    int pktSize = udpDiscovery.parsePacket();
    while (pktSize > 0) {
        char buf[256];
        int n = udpDiscovery.read(buf, sizeof(buf) - 1);
        if (n > 0) {
            buf[n] = '\0';
            z1::DiscoveredMachine m;
            if (z1::parseDiscoveryDatagram(buf, udpDiscovery.remoteIP().toString(), nowMs, m)) {
                bool updated = false;
                for (auto& existing : discoveredMachines) {
                    if (existing.ip == m.ip && existing.port == m.port) {
                        existing = m;
                        updated = true;
                        break;
                    }
                }
                if (!updated && discoveredMachines.size() < 8) {
                    discoveredMachines.push_back(m);
                    Serial.printf("[UDP :3333] Discovered %s at %s:%u (busy=%d)\n",
                                  m.name.c_str(), m.ip.c_str(), m.port, m.busy ? 1 : 0);
                }
            }
        }
        pktSize = udpDiscovery.parsePacket();
    }

    for (auto it = discoveredMachines.begin(); it != discoveredMachines.end();) {
        if ((nowMs - it->lastSeenMs) > DISCOVERY_TTL_MS) {
            it = discoveredMachines.erase(it);
        } else {
            ++it;
        }
    }
}

bool resolveTargetMachine(String& outHost, uint16_t& outPort) {
    if (cfg.z1Host.length() > 0) {
        outHost = cfg.z1Host;
        outPort = cfg.z1Port > 0 ? cfg.z1Port : Z1_DEFAULT_TCP_PORT;
        return true;
    }
    if (!discoveredMachines.empty()) {
        outHost = discoveredMachines[0].ip;
        outPort = discoveredMachines[0].port;
        return true;
    }
    return false;
}

bool sendZ1Frame(const std::vector<uint8_t>& frame) {
    if (!z1Tcp.connected() || frame.empty()) return false;
    const size_t sent = z1Tcp.write(frame.data(), frame.size());
    return sent == frame.size();
}

bool sendRealtimeControlAction(const String& action) {
    String act = action;
    act.trim();
    act.toLowerCase();
    uint8_t code = 0;
    if (act == "hold" || act == "pause" || act == "!") code = z1::RT_FEED_HOLD;
    else if (act == "resume" || act == "start" || act == "~") code = z1::RT_CYCLE_RESUME;
    else if (act == "feed_100") code = z1::RT_FEED_OVR_RESET;
    else if (act == "feed_p10") code = z1::RT_FEED_OVR_P10;
    else if (act == "feed_m10") code = z1::RT_FEED_OVR_M10;
    else if (act == "feed_p1") code = z1::RT_FEED_OVR_P1;
    else if (act == "feed_m1") code = z1::RT_FEED_OVR_M1;
    else if (act == "spindle_100") code = z1::RT_SPINDLE_OVR_RESET;
    else if (act == "spindle_p10") code = z1::RT_SPINDLE_OVR_P10;
    else if (act == "spindle_m10") code = z1::RT_SPINDLE_OVR_M10;
    else if (act == "spindle_p1") code = z1::RT_SPINDLE_OVR_P1;
    else if (act == "spindle_m1") code = z1::RT_SPINDLE_OVR_M1;
    else return false;

    bool ok = sendZ1Frame(z1::buildCtrlSingleFrame(code));
    if (ok) {
        forceImmediateMonPoll.store(true, std::memory_order_release);
    }
    Serial.printf("[0xA1] Control '%s' (0x%02X) -> %s\n",
                  act.c_str(), code, ok ? "SENT" : "NOT_CONNECTED");
    return ok;
}

void tickZ1Tcp(uint32_t nowMs) {
    if (WiFi.status() != WL_CONNECTED) {
        if (z1Tcp.connected()) z1Tcp.stop();
        return;
    }

    if (!z1Tcp.connected()) {
        if ((nowMs - lastTcpConnectAttemptMs) < 5000) return;
        lastTcpConnectAttemptMs = nowMs;
        String host;
        uint16_t port = Z1_DEFAULT_TCP_PORT;
        if (!resolveTargetMachine(host, port)) return;

        Serial.printf("[TCP :2222] Connecting to Makera Z1 at %s:%u...\n", host.c_str(), port);
        if (z1Tcp.connect(host.c_str(), port, 1500)) {
            z1Tcp.setNoDelay(true);
            frameDecoder.reset();
            consoleAsm.reset();
            tracker.reset(nowMs);
            Serial.println("[TCP :2222] Connected (100% passive coexistence when Studio/PC active)");
        } else {
            Serial.println("[TCP :2222] Connect failed (will retry)");
        }
        return;
    }

    while (z1Tcp.available() > 0) {
        uint8_t rxBuf[512];
        int avail = z1Tcp.available();
        int toRead = avail > static_cast<int>(sizeof(rxBuf)) ? static_cast<int>(sizeof(rxBuf)) : avail;
        int n = z1Tcp.read(rxBuf, toRead);
        if (n <= 0) break;

        frameDecoder.push(rxBuf, static_cast<size_t>(n));
        z1::MakeraFrame frame;
        while (frameDecoder.nextFrame(frame)) {
            bool gotTelem = false;
            z1::Z1Telemetry parsed;
            tracker.onFrame(frame, consoleAsm, nowMs, parsed, gotTelem);
            if (gotTelem) {
                const bool stateChanged = (prevZ1State.length() > 0 && parsed.state != prevZ1State) ||
                                          (prevZ1Tool != -99 && parsed.activeTool != prevZ1Tool);
                prevZ1State = parsed.state;
                prevZ1Tool = parsed.activeTool;
                liveTelem = parsed;
                if (stateChanged) {
                    forceImmediateMonPoll.store(true, std::memory_order_release);
                }
            }
        }
    }

    if (tracker.shouldSendProgressQuery(nowMs)) {
        if (sendZ1Frame(z1::buildCtrlMultiFrame("progress"))) {
            tracker.onProgressSent(nowMs);
        }
    }
    if (tracker.shouldSendStatusPoll(nowMs)) {
        if (sendZ1Frame(z1::buildCtrlSingleFrame(z1::RT_STATUS_POLL))) {
            tracker.onPollSent(nowMs);
        }
    }
}

void buildMonitorStatusFilter(JsonDocument& filter) {
    filter["connection"]["mode"] = true;
    filter["connection"]["connected"] = true;
    filter["connection"]["sd_transfer_backoff"] = true;

    filter["machine"]["state"] = true;
    filter["machine"]["active_tool"] = true;
    filter["machine"]["target_tool"] = true;
    filter["machine"]["feed_override_pct"] = true;
    filter["machine"]["spindle_override_pct"] = true;
    filter["machine"]["file_pct"] = true;
    filter["machine"]["sd_filename"] = true;

    // Deliberately exclude job.thumbnail_data_url (~78 KB base64 PNG)!
    filter["job"]["loaded"] = true;
    filter["job"]["filename"] = true;
    filter["job"]["title"] = true;
    filter["job"]["active_tool_name"] = true;
    filter["job"]["base_total_sec"] = true;
    filter["job"]["scaled_total_sec"] = true;
    filter["job"]["scaled_remaining_sec"] = true;
    filter["job"]["overall_pct"] = true;
    filter["job"]["current_op_name"] = true;

    filter["next_tool_change"]["has_upcoming"] = true;
    filter["next_tool_change"]["waiting_now"] = true;
    filter["next_tool_change"]["eta_sec"] = true;
    filter["next_tool_change"]["next_tool_number"] = true;
    filter["next_tool_change"]["next_tool_name"] = true;
    filter["next_tool_change"]["next_op_name"] = true;
    filter["next_tool_change"]["remaining_tool_changes"] = true;

    filter["tools"][0]["tool_number"] = true;
    filter["tools"][0]["tool_name"] = true;
    filter["tools"][0]["op_count"] = true;
    filter["tools"][0]["estimated_sec"] = true;
    filter["tools"][0]["scaled_remaining_sec"] = true;
    filter["tools"][0]["progress_pct"] = true;
    filter["tools"][0]["status"] = true;

    filter["segments"][0]["name"] = true;
    filter["segments"][0]["tool_number"] = true;
    filter["segments"][0]["requires_tool_change"] = true;
    filter["segments"][0]["base_duration_sec"] = true;
    filter["segments"][0]["scaled_duration_sec"] = true;
    filter["segments"][0]["scaled_remaining_sec"] = true;
    filter["segments"][0]["progress_pct"] = true;
    filter["segments"][0]["status"] = true;

    filter["sd_transfer"]["active"] = true;
    filter["sd_transfer"]["direction"] = true;
    filter["sd_transfer"]["stage"] = true;
    filter["sd_transfer"]["filename"] = true;
    filter["sd_transfer"]["pct"] = true;
    filter["sd_transfer"]["bytes_transferred"] = true;
    filter["sd_transfer"]["bytes_downloaded"] = true;
    filter["sd_transfer"]["bytes_total"] = true;
}

// Non-blocking UDP :8422 listener on Core 0 for z1-monitor big-change push events.
// Deduplicates unicast + subnet broadcast + 180ms repeat packets via (boot, seq).
bool pollMonitorNotifyUdp(const String& expectedHost, String& ioLastBoot, uint32_t& ioLastSeq) {
    bool woke = false;
    int pktSize = notifyUdp.parsePacket();
    while (pktSize > 0) {
        if (pktSize >= 1 && pktSize <= 512) {
            char buf[513];
            const int n = notifyUdp.read(buf, sizeof(buf) - 1);
            if (n > 0) {
                buf[n] = '\0';
                String remoteIp = notifyUdp.remoteIP().toString();
                if (remoteIp.startsWith("::ffff:") || remoteIp.startsWith("::FFFF:")) {
                    remoteIp = remoteIp.substring(7);
                }

                bool senderAllowed = false;
                if (expectedHost.length() > 0) {
                    IPAddress expIp;
                    if (expIp.fromString(expectedHost)) {
                        senderAllowed = (remoteIp == expectedHost);
                    } else {
                        senderAllowed = true;
                    }
                }

                if (senderAllowed) {
                    JsonDocument doc;
                    if (deserializeJson(doc, buf, static_cast<size_t>(n)) == DeserializationError::Ok) {
                        if ((doc["z1_event"] | 0) == 1) {
                            const String boot = doc["boot"] | "";
                            const uint32_t seq = doc["seq"] | 0U;
                            const String reason = doc["reason"] | "";
                            if (seq > 0U && (boot != ioLastBoot || seq > ioLastSeq)) {
                                ioLastBoot = boot;
                                ioLastSeq = seq;
                                const uint32_t rxAtMs = millis();
                                recordMonitorNotifyAccepted(boot, seq, reason, rxAtMs);
                                woke = true;
                                Serial.printf("[UDP :%u] Wake event boot=%s seq=%lu reason=%s from %s\n",
                                              MONITOR_NOTIFY_UDP_PORT,
                                              boot.c_str(),
                                              static_cast<unsigned long>(seq),
                                              reason.c_str(),
                                              remoteIp.c_str());
                            }
                        }
                    }
                }
            }
        } else {
            char discard[128];
            while (notifyUdp.available() > 0) {
                notifyUdp.read(discard, sizeof(discard));
            }
        }
        pktSize = notifyUdp.parsePacket();
    }
    return woke;
}

// Pinned to Core 0 alongside LwIP + Wi-Fi driver. Streams GET /api/monitor/status?ui=0
// with HTTP/1.0 + ArduinoJson Filter (< 4 KB RAM, zero 78 KB thumbnail allocation)
// at adaptive 8s / 60s / 180s / 300s intervals, waking in < 50ms on UDP :8422 push events!
void monitorEnrichmentTask(void* /* param */) {
    uint32_t lastPollMs = 0;
    uint32_t lastPollDoneMs = 0;
    bool everPolled = false;
    bool everCompletedPoll = false;
    uint32_t localSeq = 1;

    bool udpBound = notifyUdpBoundInit.load(std::memory_order_acquire);
    bool prevWifiConnected = udpBound;
    String lastNotifyBoot;
    uint32_t lastNotifySeq = 0;
    bool pendingNotifyWake = false;

    JsonDocument statusFilter;
    buildMonitorStatusFilter(statusFilter);

    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(MON_NOTIFY_SLICE_MS));

        if (wifiReconfigBusy.load(std::memory_order_acquire) || display_ui::isRgbSuspendedForFlash()) {
            continue;
        }

        if (resetNotifyDedup.exchange(false, std::memory_order_acq_rel)) {
            lastNotifyBoot = "";
            lastNotifySeq = 0;
            pendingNotifyWake = false;
        }

        String host;
        uint16_t port = MONITOR_DEFAULT_PORT;
        getMonitorTargetCopy(host, port);
        host.trim();

        const bool wifiUp = (WiFi.status() == WL_CONNECTED);
        if (!wifiUp) {
            if (udpBound) {
                notifyUdp.stop();
                udpBound = false;
                setMonitorNotifyBound(false);
            }
            prevWifiConnected = false;
            MonitorEnrichment offline;
            offline.online = false;
            offline.everAttempted = false;
            setMonitorEnrichmentCopy(offline);
            continue;
        }

        if (!udpBound || !prevWifiConnected || notifyUdpRebindNeeded.exchange(false, std::memory_order_acq_rel)) {
            notifyUdp.stop();
            udpBound = (notifyUdp.begin(MONITOR_NOTIFY_UDP_PORT) != 0);
            setMonitorNotifyBound(udpBound);
            if (udpBound) {
                Serial.printf("[UDP :%u] Listening for z1-monitor change notifications\n",
                              MONITOR_NOTIFY_UDP_PORT);
            }
        }
        prevWifiConnected = true;

        if (udpBound && pollMonitorNotifyUdp(host, lastNotifyBoot, lastNotifySeq)) {
            pendingNotifyWake = true;
        }

        if (host.length() == 0) {
            MonitorEnrichment offline;
            offline.online = false;
            offline.everAttempted = false;
            setMonitorEnrichmentCopy(offline);
            continue;
        }

        const uint32_t nowMs = millis();
        const bool manualImmediate = forceImmediateMonPoll.exchange(false, std::memory_order_acq_rel);
        const bool notifyCooldownElapsed = !everCompletedPoll ||
                                           ((nowMs - lastPollDoneMs) >= MON_NOTIFY_MIN_POLL_GAP_MS);
        const bool notifyImmediate = pendingNotifyWake && notifyCooldownElapsed;
        const uint32_t targetIntervalMs = activeMonPollIntervalMs.load(std::memory_order_acquire);
        if (!manualImmediate && !notifyImmediate && everPolled && (nowMs - lastPollMs) < targetIntervalMs) {
            continue;
        }
        everPolled = true;
        lastPollMs = nowMs;

        monPollInFlight.store(true, std::memory_order_release);
        if (!wifiReconfigBusy.load(std::memory_order_acquire) && !display_ui::isRgbSuspendedForFlash()) {
            pendingNotifyWake = false;
            HTTPClient http;
            String url = "http://" + host + ":" + String(port) + "/api/monitor/status?ui=0";
            http.useHTTP10(true);
            http.setConnectTimeout(900);
            http.setTimeout(1800);
            if (http.begin(url)) {
                const char* headerKeys[] = {"Date"};
                http.collectHeaders(headerKeys, 1);
                http.addHeader("X-Z1-UI", "0");
                http.addHeader("X-Z1-FW-Version", Z1_FW_VERSION);
                http.addHeader("X-Z1-Device", "pendant");
                http.addHeader("X-Z1-Notify-Port", String(MONITOR_NOTIFY_UDP_PORT));

                const int code = http.GET();
                if (code == 200) {
                    const uint32_t rxMs = millis();
                    if (http.hasHeader("Date")) {
                        const time_t serverUtc = parseHttpDateToUtcEpoch(http.header("Date"));
                        noteServerUtcEpoch(serverUtc, rxMs);
                    }

                    JsonDocument doc;
                    DeserializationError err = deserializeJson(
                        doc, http.getStream(), DeserializationOption::Filter(statusFilter));
                    if (err == DeserializationError::Ok) {
                        MonitorEnrichment parsed;
                        parsed.online = true;
                        parsed.everAttempted = true;
                        parsed.seqId = ++localSeq;
                        parsed.updatedAtMs = rxMs;

                        JsonObject conn = doc["connection"];
                        const String connMode = conn["mode"] | "disconnected";
                        parsed.monZ1Connected = (conn["connected"] | false) && (connMode != "disconnected");
                        parsed.monSdBackoff = conn["sd_transfer_backoff"] | false;

                        JsonObject mach = doc["machine"];
                        parsed.machState = mach["state"] | "Idle";
                        parsed.machActiveTool = mach["active_tool"] | -1;
                        parsed.machTargetTool = mach["target_tool"].isNull() ? -1 : (mach["target_tool"] | -1);
                        parsed.machFeedOv = mach["feed_override_pct"] | 100.0f;
                        parsed.machSpindleOv = mach["spindle_override_pct"] | 100.0f;
                        parsed.machFilePct = mach["file_pct"] | 0.0f;
                        if (!mach["sd_filename"].isNull()) {
                            parsed.machSdFilename = mach["sd_filename"].as<String>();
                        }

                        JsonObject job = doc["job"];
                        parsed.jobLoaded = job["loaded"] | false;
                        parsed.jobFilename = job["filename"] | "";
                        parsed.jobTitle = job["title"] | "";
                        parsed.activeToolName = job["active_tool_name"] | "";
                        parsed.opName = job["current_op_name"] | "";
                        const float baseTotal = job["base_total_sec"] | 0.0f;
                        parsed.scaledTotalSec = job["scaled_total_sec"] | baseTotal;
                        const float scaledRem = job["scaled_remaining_sec"].isNull()
                            ? parsed.scaledTotalSec
                            : (job["scaled_remaining_sec"] | 0.0f);
                        parsed.remSec = static_cast<int>(std::lround(std::max(0.0f, scaledRem)));
                        parsed.overallPct = job["overall_pct"] | 0.0f;

                        JsonObject ntc = doc["next_tool_change"];
                        parsed.tcWait = ntc["waiting_now"] | false;
                        parsed.tcHas = ntc["has_upcoming"] | false;
                        parsed.tcEtaSec = static_cast<int>(std::lround(std::max(0.0f, ntc["eta_sec"] | 0.0f)));
                        parsed.tcTool = ntc["next_tool_number"].isNull() ? -1 : (ntc["next_tool_number"] | -1);
                        parsed.tcName = ntc["next_tool_name"] | "";
                        parsed.tcNextOpName = ntc["next_op_name"] | "";
                        parsed.tcLeft = ntc["remaining_tool_changes"] | 0;

                        JsonArray toolsArr = doc["tools"].as<JsonArray>();
                        for (JsonObject t : toolsArr) {
                            if (parsed.tools.size() >= 12) break;
                            RawToolStage stg;
                            stg.toolNumber = t["tool_number"].isNull() ? -1 : (t["tool_number"] | -1);
                            stg.toolName = t["tool_name"] | "";
                            stg.opCount = t["op_count"] | 1;
                            stg.estimatedSec = static_cast<int>(std::lround(std::max(0.0f, t["estimated_sec"] | 0.0f)));
                            stg.scaledRemSec = static_cast<int>(std::lround(std::max(0.0f, t["scaled_remaining_sec"] | 0.0f)));
                            stg.progressPct = t["progress_pct"] | 0.0f;
                            stg.status = t["status"] | "upcoming";
                            parsed.tools.push_back(stg);
                        }

                        JsonArray segsArr = doc["segments"].as<JsonArray>();
                        for (JsonObject s : segsArr) {
                            if (parsed.segments.size() >= 24) break;
                            RawTimelineSeg seg;
                            seg.name = s["name"] | "";
                            seg.toolNumber = s["tool_number"].isNull() ? -1 : (s["tool_number"] | -1);
                            seg.requiresToolChange = s["requires_tool_change"] | false;
                            const float baseDur = s["base_duration_sec"] | 1.0f;
                            seg.scaledDurationSec = s["scaled_duration_sec"] | baseDur;
                            seg.scaledRemSec = s["scaled_remaining_sec"] | 0.0f;
                            seg.progressPct = s["progress_pct"] | 0.0f;
                            seg.status = s["status"] | "upcoming";
                            parsed.segments.push_back(seg);
                        }

                        JsonObject xfer = doc["sd_transfer"];
                        parsed.xferActive = xfer["active"] | false;
                        if (parsed.xferActive) {
                            parsed.xferDirection = xfer["direction"] | "download";
                            parsed.xferStage = xfer["stage"] | "";
                            if (!xfer["filename"].isNull()) {
                                parsed.xferFilename = xfer["filename"].as<String>();
                            }
                            parsed.xferPct = constrain(xfer["pct"] | 0.0f, 0.0f, 100.0f);
                            uint32_t bytesDone = xfer["bytes_transferred"] | 0U;
                            if (bytesDone == 0U) {
                                bytesDone = xfer["bytes_downloaded"] | 0U;
                            }
                            parsed.xferBytesDone = bytesDone;
                            parsed.xferBytesTotal = xfer["bytes_total"] | 0U;
                        }

                        setMonitorEnrichmentCopy(parsed);
                        monPollsCount.fetch_add(1U, std::memory_order_release);
                        forceImmediateUiRender.store(true, std::memory_order_release);
                    } else {
                        MonitorEnrichment prev = getMonitorEnrichmentCopy();
                        prev.online = false;
                        prev.everAttempted = true;
                        setMonitorEnrichmentCopy(prev);
                        const uint32_t pollsNow = monPollsCount.fetch_add(1U, std::memory_order_release) + 1U;
                        const uint32_t failBackoff = (pollsNow < 3U) ? 5000U : MON_POLL_OFFLINE_MS;
                        activeMonPollIntervalMs.store(failBackoff, std::memory_order_release);
                    }
                } else {
                    MonitorEnrichment prev = getMonitorEnrichmentCopy();
                    prev.online = false;
                    prev.everAttempted = true;
                    setMonitorEnrichmentCopy(prev);
                    const uint32_t pollsNow = monPollsCount.fetch_add(1U, std::memory_order_release) + 1U;
                    const uint32_t failBackoff = (pollsNow < 3U) ? 5000U : MON_POLL_OFFLINE_MS;
                    activeMonPollIntervalMs.store(failBackoff, std::memory_order_release);
                }
                http.end();
            } else {
                MonitorEnrichment prev = getMonitorEnrichmentCopy();
                prev.online = false;
                prev.everAttempted = true;
                setMonitorEnrichmentCopy(prev);
                const uint32_t pollsNow = monPollsCount.fetch_add(1U, std::memory_order_release) + 1U;
                const uint32_t failBackoff = (pollsNow < 3U) ? 5000U : MON_POLL_OFFLINE_MS;
                activeMonPollIntervalMs.store(failBackoff, std::memory_order_release);
            }
            lastPollDoneMs = millis();
            everCompletedPoll = true;
            lastPollMs = lastPollDoneMs;
        }
        monPollInFlight.store(false, std::memory_order_release);

        if (udpBound && !wifiReconfigBusy.load(std::memory_order_acquire) && !display_ui::isRgbSuspendedForFlash()) {
            if (pollMonitorNotifyUdp(host, lastNotifyBoot, lastNotifySeq)) {
                pendingNotifyWake = true;
            }
        }
    }
}

String buildStatusJson() {
    JsonDocument doc;
    const uint32_t nowMs = millis();
    const display_ui::UiSnapshot uiSnap = makeUiSnapshot(nowMs);
    const MonitorEnrichment monSnap = getMonitorEnrichmentCopy();
    const MonitorNotifyStats notifySnap = getMonitorNotifyStatsCopy();
    String monHostCopy;
    uint16_t monPortCopy = MONITOR_DEFAULT_PORT;
    getMonitorTargetCopy(monHostCopy, monPortCopy);
    const display_ui::RgbSyncStats sync = display_ui::getSyncStats();
    const time_t nowUtc = getCurrentUtcEpoch(nowMs);

    doc["pendant"] = "esp32s3_pendant";
    doc["uptime_ms"] = nowMs;
    doc["free_sram"] = ESP.getFreeHeap();
    doc["free_psram"] = ESP.getFreePsram();
    doc["pclk_hz"] = display_ui::getPclkHz();
    doc["refresh_hz"] = serialized(String(display_ui::getRefreshHz(), 2));
    doc["bounce_px"] = display_ui::getBounceBufferPx();
    doc["bl_duty"] = display_ui::getBacklightDuty();
    doc["rotation"] = display_ui::getRotation();
    doc["tz"] = cfg.tz;
    doc["dim_sec"] = cfg.dimSec;
    doc["off_sec"] = cfg.offSec;
    doc["sleep_sec"] = cfg.sleepSec;
    doc["wakeup_cause"] = bootWakeCauseStr;
    doc["local_wall_time"] = formatLocalWallClock(nowUtc);
    doc["wifi_connected"] = (WiFi.status() == WL_CONNECTED);
    doc["wifi_ssid"] = cfg.wifiSsid;
    doc["ap_mode"] = apModeActive;
    const wifi_mode_t wm = WiFi.getMode();
    doc["wifi_mode"] = (wm == WIFI_STA)
        ? "STA"
        : ((wm == WIFI_AP) ? "AP" : ((wm == WIFI_AP_STA) ? "AP_STA" : "OFF"));
    doc["ip"] = (WiFi.status() == WL_CONNECTED) ? WiFi.localIP().toString() : WiFi.softAPIP().toString();
    doc["z1_connected"] = static_cast<bool>(z1Tcp.connected());
    doc["z1_host"] = cfg.z1Host;
    doc["z1_port"] = cfg.z1Port;
    doc["sd_backoff"] = uiSnap.sdBackoff;
    doc["sd_filename"] = tracker.sdFilename;

    const uint32_t stationarySec = (nowMs - lastActivityMs) / 1000U;
    doc["imu_present"] = imuState.present;
    JsonObject accelObj = doc["accel_g"].to<JsonObject>();
    accelObj["x"] = serialized(String(imuState.ax, 3));
    accelObj["y"] = serialized(String(imuState.ay, 3));
    accelObj["z"] = serialized(String(imuState.az, 3));
    accelObj["mag"] = serialized(String(imuState.mag, 3));
    accelObj["delta"] = serialized(String(imuState.deltaG, 3));
    doc["motion_count"] = imuState.motionCount;
    doc["stationary_sec"] = stationarySec;
    doc["last_wake_reason"] = lastWakeReason;
    doc["power_state"] = display_ui::screenPowerModeName(display_ui::getScreenPowerMode());

    JsonObject pwr = doc["power"].to<JsonObject>();
    pwr["usb_connected"] = powerState.usbConnected;
    pwr["usb_host_sof"] = powerState.usbHostSof;
    pwr["vbat_v"] = serialized(String(powerState.vbatEmaV, 3));
    pwr["vbat_ripple_v"] = serialized(String(powerState.vbatRippleV, 3));
    if (powerState.batteryPct >= 0) {
        pwr["battery_pct"] = powerState.batteryPct;
    } else {
        pwr["battery_pct"] = nullptr;
    }
    pwr["source"] = powerState.usbConnected ? "usb" : "battery";
    doc["notify_udp_port"] = MONITOR_NOTIFY_UDP_PORT;
    doc["notify_udp_bound"] = notifySnap.bound;
    doc["notify_rx_count"] = notifySnap.rxCount;
    doc["last_notify_boot"] = notifySnap.lastBoot;
    doc["last_notify_seq"] = notifySnap.lastSeq;
    doc["last_notify_reason"] = notifySnap.lastReason;
    if (notifySnap.rxCount > 0U) {
        doc["last_notify_age_ms"] = static_cast<uint32_t>(nowMs - notifySnap.lastAtMs);
    } else {
        doc["last_notify_age_ms"] = nullptr;
    }

    JsonObject polling = doc["polling"].to<JsonObject>();
    polling["mon_interval_ms"] = activeMonPollIntervalMs.load(std::memory_order_acquire);
    polling["mon_polls_total"] = monPollsCount.load(std::memory_order_acquire);
    polling["z1_standalone_interval_ms"] = tracker.currentPollIntervalMs;
    polling["z1_polls_sent"] = tracker.pollsSentCount;
    polling["local_countdown_hz"] = 1;
    polling["notify_udp_port"] = MONITOR_NOTIFY_UDP_PORT;
    polling["notify_rx_count"] = notifySnap.rxCount;
    polling["last_notify_boot"] = notifySnap.lastBoot;
    polling["last_notify_seq"] = notifySnap.lastSeq;
    polling["last_notify_reason"] = notifySnap.lastReason;
    if (notifySnap.rxCount > 0U) {
        polling["last_notify_age_ms"] = static_cast<uint32_t>(nowMs - notifySnap.lastAtMs);
    } else {
        polling["last_notify_age_ms"] = nullptr;
    }

    JsonObject lcdSync = doc["lcd_sync"].to<JsonObject>();
    lcdSync["frame_locked"] = sync.frameLocked;
    lcdSync["isr_core"] = sync.isrCore;
    lcdSync["eof_count"] = sync.eofCount;
    lcdSync["vsync_count"] = sync.vsyncCount;
    lcdSync["resync_count"] = sync.phaseResyncCount;
    lcdSync["parity_fix_count"] = sync.parityFixCount;
    lcdSync["last_resync_from"] = sync.lastResyncFromChunk;
    lcdSync["last_resync_to"] = sync.lastResyncToChunk;

    JsonObject telem = doc["telemetry"].to<JsonObject>();
    telem["valid"] = liveTelem.valid;
    telem["state"] = uiSnap.effectiveState;
    telem["wpos_x"] = liveTelem.wpos[0];
    telem["wpos_y"] = liveTelem.wpos[1];
    telem["wpos_z"] = liveTelem.wpos[2];
    telem["feed_ov"] = uiSnap.feedOvPct;
    telem["spindle_ov"] = uiSnap.spindleOvPct;
    telem["rpm"] = liveTelem.rpm;
    telem["tool"] = uiSnap.activeTool;
    telem["pct"] = uiSnap.overallPct;
    telem["lines"] = liveTelem.playedLines;
    telem["elapsed_sec"] = liveTelem.elapsedSec;

    JsonObject mon = doc["monitor_enrichment"].to<JsonObject>();
    mon["online"] = monSnap.online;
    mon["host"] = monHostCopy;
    mon["port"] = monPortCopy;
    mon["job"] = uiSnap.jobTitle;
    mon["op"] = uiSnap.opName;
    mon["rem_sec"] = uiSnap.remSec;
    mon["done_wall"] = uiSnap.jobFinishWallStr;
    mon["job_finish_wall"] = uiSnap.jobFinishWallStr;
    mon["tc_wait"] = uiSnap.tcWait;
    mon["tc_has"] = uiSnap.tcHas;
    mon["tc_eta_sec"] = uiSnap.tcEtaSec;
    mon["tc_wall"] = uiSnap.tcFinishWallStr;
    mon["tc_finish_wall"] = uiSnap.tcFinishWallStr;
    mon["tc_tool"] = uiSnap.tcTool;
    mon["tc_name"] = uiSnap.tcName;
    mon["tool_stages"] = static_cast<int>(uiSnap.tools.size());
    mon["timeline_segments"] = static_cast<int>(uiSnap.segments.size());

    JsonArray disc = doc["discovered"].to<JsonArray>();
    for (const auto& m : discoveredMachines) {
        JsonObject o = disc.add<JsonObject>();
        o["name"] = m.name;
        o["ip"] = m.ip;
        o["port"] = m.port;
        o["busy"] = m.busy;
        o["version"] = m.version;
    }

    String out;
    serializeJson(doc, out);
    return out;
}

const char PENDANT_HTML[] PROGMEM = R"HTML(<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Makera Z1 ESP32 Pendant</title>
<style>
  body{font-family:system-ui,sans-serif;background:#0c0f14;color:#f1f5f9;margin:0;padding:16px;max-width:680px;margin-inline:auto}
  .card{background:#151a23;border:1px solid #263042;border-radius:14px;padding:14px;margin-bottom:12px}
  h2{margin:0 0 8px;font-size:17px} .muted{color:#94a3b8;font-size:12.5px}
  .big{font-size:22px;font-weight:700;color:#f59e0b;margin:4px 0}
  .row{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
  .grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px 12px}
  button{background:#1e293b;color:#f8fafc;border:1px solid #334155;border-radius:8px;padding:10px 14px;font-weight:600;cursor:pointer}
  button.warn{background:#b91c1c;border-color:#ef4444}
  button.ok{background:#047857;border-color:#10b981}
  input{background:#0c0f14;color:#f8fafc;border:1px solid #334155;border-radius:8px;padding:8px;width:100%;box-sizing:border-box;margin-top:4px}
  label{display:block;font-size:12px;color:#cbd5e1;margin-top:8px}
  .status-msg{font-size:12.5px;color:#34d399;margin-top:8px;min-height:16px}
</style>
</head>
<body>
  <div class="card">
    <h2>Makera Z1 ESP32-S3 Pendant</h2>
    <div id="conn" class="muted">Loading...</div>
    <div id="pwr" class="muted" style="margin-top:3px;">Power: --</div>
    <div id="state" class="big">--</div>
    <div id="job" class="muted">Standalone TCP :2222</div>
    <div id="eta" style="font-family:monospace;margin-top:6px;">Remaining: --</div>
    <div id="ovr" style="font-family:monospace;margin-top:4px;">Feed: -- | Speed: --</div>
    <div id="tc" style="margin-top:6px;color:#fbbf24;"></div>
  </div>
  <div class="card">
    <h2>0xA1 Realtime Controls</h2>
    <div class="row">
      <button id="btn_hold_resume" class="warn" onclick="ctrl(this.dataset.act || 'hold')">Hold (!)</button>
    </div>
    <div class="row">
      <button onclick="ctrl('feed_m10')">Feed -10%</button>
      <button onclick="ctrl('feed_100')">Feed 100%</button>
      <button onclick="ctrl('feed_p10')">Feed +10%</button>
    </div>
    <div class="row">
      <button onclick="ctrl('spindle_m10')">Speed -10%</button>
      <button onclick="ctrl('spindle_100')">Speed 100%</button>
      <button onclick="ctrl('spindle_p10')">Speed +10%</button>
    </div>
  </div>
  <div class="card">
    <h2>Setup &amp; Power Management (NVS Persistent)</h2>
    <div class="grid2">
      <label>Wi-Fi SSID <input id="ssid" placeholder="MyWiFi"></label>
      <label>Wi-Fi Password <input id="pass" type="password" placeholder="Blank = keep saved password"></label>
      <label>Z1 IP (blank = auto UDP :3333) <input id="z1_host" placeholder="192.168.1.88"></label>
      <label>Optional z1-monitor PC IP <input id="mon_host" placeholder="192.168.1.100"></label>
      <label>POSIX Timezone <input id="tz" placeholder="PST8PDT,M3.2.0,M11.1.0"></label>
      <label>Backlight Duty (0=brightest, 255=off) <input id="bl_duty" type="number" min="0" max="255" placeholder="15"></label>
      <label>Auto-Dim Timeout (s, 0=off) <input id="dim_sec" type="number" min="0" max="86400" placeholder="120"></label>
      <label>Screen-Off Timeout (s, 0=off) <input id="off_sec" type="number" min="0" max="86400" placeholder="300"></label>
      <label>Deep-Sleep Timeout (s, 0=off) <input id="sleep_sec" type="number" min="0" max="86400" placeholder="1800"></label>
    </div>
    <div class="row"><button class="ok" onclick="saveCfg()">Save Settings</button></div>
    <div id="save_msg" class="status-msg"></div>
  </div>
<script>
let cfgLoaded = false;
async function refresh(){
  const r = await fetch('/api/pendant/status'); const d = await r.json();
  const t = d.telemetry || {}; const m = d.monitor_enrichment || {}; const p = d.power || {};
  document.getElementById('conn').textContent =
    (d.z1_connected ? 'Z1 Direct :2222 Connected' : 'Z1 Searching (:3333)') +
    (d.sd_backoff ? ' [SD Passive]' : '') +
    (m.online ? ' | PC Synced' : ' | Standalone') +
    (d.wifi_mode ? ` | Wi-Fi ${d.wifi_mode}` : '');
  const pwrSrc = p.usb_connected
    ? `USB Power (${Number(p.vbat_v||0).toFixed(2)}V)`
    : `Battery ${p.battery_pct!=null?p.battery_pct+'%':'--'} (${Number(p.vbat_v||0).toFixed(2)}V)`;
  const imuTxt = d.imu_present
    ? `IMU ${d.power_state||'active'} (idle ${d.stationary_sec||0}s)`
    : `Display ${d.power_state||'active'}`;
  document.getElementById('pwr').textContent = `${pwrSrc} · ${imuTxt}`;
  document.getElementById('state').textContent = `${t.state || 'Offline'} · ${(t.pct||0).toFixed(1)}%`;
  const stLow = String(t.state || '').toLowerCase();
  const isPaused = Boolean(m.tc_wait) || stLow === 'hold' || stLow === 'pause' || stLow === 'tool' || stLow === 'door' || stLow === 'wait';
  const hrBtn = document.getElementById('btn_hold_resume');
  if (hrBtn) {
    hrBtn.dataset.act = isPaused ? 'resume' : 'hold';
    hrBtn.className = isPaused ? 'ok' : 'warn';
    hrBtn.textContent = isPaused ? 'Resume (~)' : 'Hold (!)';
  }
  document.getElementById('job').textContent = m.job || d.sd_filename || 'Direct Z1 Telemetry';
  document.getElementById('eta').textContent =
    `Swap|Job Rem: ${m.tc_wait?'NOW':(m.tc_has?(m.tc_eta_sec+'s'):'--')} | ${m.rem_sec||0}s` +
    (m.done_wall ? ` (${m.tc_wait?'NOW':(m.tc_wall||'--')} | ${m.done_wall})` : '');
  document.getElementById('ovr').textContent =
    `T${t.tool>=0?t.tool:'--'} | Feed ${Math.round(t.feed_ov||100)}% | Speed ${Math.round(t.spindle_ov||100)}%`;
  document.getElementById('tc').textContent = m.tc_wait
    ? `TOOL SWAP NOW: Insert T${m.tc_tool} (${m.tc_name||''})`
    : (m.tc_has ? `Next Swap: T${m.tc_tool} in ${m.tc_eta_sec}s ${m.tc_wall?'('+m.tc_wall+')':''} - ${m.tc_name||''}` : '');
  if (!cfgLoaded) {
    cfgLoaded = true;
    document.getElementById('ssid').value = d.wifi_ssid || '';
    document.getElementById('z1_host').value = d.z1_host || '';
    document.getElementById('mon_host').value = m.host || '';
    document.getElementById('tz').value = d.tz || 'PST8PDT,M3.2.0,M11.1.0';
    document.getElementById('bl_duty').value = (d.bl_duty != null) ? d.bl_duty : 15;
    document.getElementById('dim_sec').value = (d.dim_sec != null) ? d.dim_sec : 120;
    document.getElementById('off_sec').value = (d.off_sec != null) ? d.off_sec : 300;
    document.getElementById('sleep_sec').value = (d.sleep_sec != null) ? d.sleep_sec : 1800;
  }
}
async function ctrl(action){
  await fetch('/api/pendant/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action})});
  setTimeout(refresh, 300);
}
async function saveCfg(){
  const payload = {
    ssid: document.getElementById('ssid').value,
    pass: document.getElementById('pass').value,
    z1_host: document.getElementById('z1_host').value,
    mon_host: document.getElementById('mon_host').value,
    tz: document.getElementById('tz').value,
    bl_duty: Number(document.getElementById('bl_duty').value),
    dim_sec: Number(document.getElementById('dim_sec').value),
    off_sec: Number(document.getElementById('off_sec').value),
    sleep_sec: Number(document.getElementById('sleep_sec').value),
  };
  const r = await fetch('/api/pendant/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  const res = await r.json().catch(()=>({}));
  document.getElementById('pass').value = '';
  document.getElementById('save_msg').textContent = res.rebooting
    ? 'Saved to NVS! Reconnecting Wi-Fi...'
    : 'Saved & applied immediately!';
  if (!res.rebooting) setTimeout(refresh, 250);
}
setInterval(refresh, 2000); refresh();
</script>
</body>
</html>)HTML";

void setupWebServer() {
    webServer.on("/", HTTP_GET, []() {
        webServer.send_P(200, "text/html; charset=utf-8", PENDANT_HTML);
    });
    webServer.on("/api/pendant/status", HTTP_GET, []() {
        webServer.send(200, "application/json", buildStatusJson());
    });
    webServer.on("/api/pendant/control", HTTP_POST, []() {
        JsonDocument doc;
        if (deserializeJson(doc, webServer.arg("plain")) != DeserializationError::Ok) {
            webServer.send(400, "application/json", "{\"ok\":false,\"error\":\"invalid_json\"}");
            return;
        }
        String action = doc["action"] | "";
        bool ok = sendRealtimeControlAction(action);
        webServer.send(ok ? 200 : 409, "application/json", ok ? "{\"ok\":true}" : "{\"ok\":false}");
    });
    webServer.on("/api/pendant/diag", HTTP_POST, []() {
        JsonDocument doc;
        if (deserializeJson(doc, webServer.arg("plain")) != DeserializationError::Ok) {
            webServer.send(400, "application/json", "{\"ok\":false,\"error\":\"invalid_json\"}");
            return;
        }
        const uint32_t stallUs = doc["diag_stall_us"] | 0U;
        if (stallUs > 0U) {
            const display_ui::RgbSyncStats before = display_ui::getSyncStats();
            display_ui::triggerDiagInterruptStallUs(stallUs);
            delay(30);
            const display_ui::RgbSyncStats after = display_ui::getSyncStats();
            JsonDocument outDoc;
            outDoc["ok"] = true;
            outDoc["stall_us"] = stallUs > 10000U ? 10000U : stallUs;
            outDoc["core"] = static_cast<int>(xPortGetCoreID());
            outDoc["resync_before"] = before.phaseResyncCount;
            outDoc["resync_after"] = after.phaseResyncCount;
            outDoc["parity_before"] = before.parityFixCount;
            outDoc["parity_after"] = after.parityFixCount;
            outDoc["last_resync_from"] = after.lastResyncFromChunk;
            outDoc["last_resync_to"] = after.lastResyncToChunk;
            String resp;
            serializeJson(outDoc, resp);
            webServer.send(200, "application/json", resp);
            return;
        }
        if (doc["poll_now"] | false) {
            forceImmediateMonPoll.store(true, std::memory_order_release);
            webServer.send(200, "application/json", "{\"ok\":true,\"poll_queued\":true}");
            return;
        }
        if (doc["preview_tool_swap"] | false) {
            const uint32_t durMs = constrain(static_cast<int>(doc["duration_ms"] | 4000), 500, 8000);
            const uint32_t nowMs = millis();
            previewToolSwapUntilMs = nowMs + durMs;
            const display_ui::UiSnapshot synSnap = makeDiagToolSwapPreviewSnapshot(nowMs);
            display_ui::renderUi(synSnap, nowMs, true);

            JsonDocument outDoc;
            outDoc["ok"] = true;
            outDoc["duration_ms"] = durMs;
            outDoc["op"] = synSnap.opName;
            outDoc["tc_tool"] = synSnap.tcTool;
            outDoc["tc_eta_sec"] = synSnap.tcEtaSec;
            outDoc["rem_sec"] = synSnap.remSec;
            outDoc["tc_finish_wall"] = synSnap.tcFinishWallStr;
            outDoc["job_finish_wall"] = synSnap.jobFinishWallStr;
            JsonArray stgs = outDoc["tools"].to<JsonArray>();
            for (const auto& t : synSnap.tools) {
                JsonObject o = stgs.add<JsonObject>();
                o["tool"] = t.toolNumber;
                o["status"] = t.status;
                o["swap_eta_sec"] = t.swapEtaSec;
                o["rem_sec"] = t.stageRemSec;
                o["dur_sec"] = t.stageDurationSec;
                o["end_wall"] = t.endWallStr;
            }
            String resp;
            serializeJson(outDoc, resp);
            webServer.send(200, "application/json", resp);
            return;
        }
        if (!doc["preview_multi_tool"].isNull()) {
            const int cnt = constrain(static_cast<int>(doc["preview_multi_tool"] | 4), 1, 5);
            const uint32_t durMs = constrain(static_cast<int>(doc["duration_ms"] | 5000), 500, 8000);
            const uint32_t nowMs = millis();
            previewToolSwapUntilMs = 0;
            previewMultiToolCount = cnt;
            previewMultiToolUntilMs = nowMs + durMs;
            const display_ui::UiSnapshot synSnap = makeDiagMultiToolPreviewSnapshot(nowMs, cnt);
            display_ui::renderUi(synSnap, nowMs, true);
            JsonDocument outDoc;
            outDoc["ok"] = true;
            outDoc["pending_tools"] = cnt;
            outDoc["tc_eta_sec"] = synSnap.tcEtaSec;
            outDoc["rem_sec"] = synSnap.remSec;
            outDoc["tc_finish_wall"] = synSnap.tcFinishWallStr;
            outDoc["job_finish_wall"] = synSnap.jobFinishWallStr;
            String resp;
            serializeJson(outDoc, resp);
            webServer.send(200, "application/json", resp);
            return;
        }
        if (doc["power_mode"].is<const char*>()) {
            String pm = doc["power_mode"] | "active";
            pm.trim();
            pm.toLowerCase();
            const uint32_t nowMs = millis();
            display_ui::ScreenPowerMode target = display_ui::ScreenPowerMode::ACTIVE;
            if (pm == "dim") {
                const uint32_t effDim = (cfg.dimSec > 0U) ? cfg.dimSec : DEFAULT_DIM_SEC;
                lastActivityMs = nowMs - (effDim + 5U) * 1000U;
                lastWakeReason = "diag_dim";
                target = display_ui::ScreenPowerMode::DIM;
            } else if (pm == "screen_off" || pm == "off") {
                const uint32_t effOff = (cfg.offSec > 0U) ? cfg.offSec : DEFAULT_OFF_SEC;
                lastActivityMs = nowMs - (effOff + 5U) * 1000U;
                lastWakeReason = "diag_screen_off";
                target = display_ui::ScreenPowerMode::SCREEN_OFF;
            } else if (pm == "active" || pm == "wake") {
                noteActivity(nowMs, "diag_wake");
                target = display_ui::ScreenPowerMode::ACTIVE;
            } else {
                webServer.send(400, "application/json", "{\"ok\":false,\"error\":\"invalid_power_mode\"}");
                return;
            }
            const display_ui::UiSnapshot curSnap = makeUiSnapshot(nowMs);
            display_ui::setScreenPowerMode(target, &curSnap, nowMs);
            JsonDocument outDoc;
            outDoc["ok"] = true;
            outDoc["power_state"] = display_ui::screenPowerModeName(display_ui::getScreenPowerMode());
            outDoc["stationary_sec"] = (nowMs - lastActivityMs) / 1000U;
            String resp;
            serializeJson(outDoc, resp);
            webServer.send(200, "application/json", resp);
            return;
        }
        if (!doc["preview_battery_pct"].isNull()) {
            const int pct = constrain(static_cast<int>(doc["preview_battery_pct"] | 80), 0, 100);
            const uint32_t durMs = constrain(static_cast<int>(doc["duration_ms"] | 5000), 500, 8000);
            const uint32_t nowMs = millis();
            previewBatteryPct = pct;
            previewBatteryUntilMs = nowMs + durMs;
            noteActivity(nowMs, "diag_battery_preview");
            display_ui::setScreenPowerMode(display_ui::ScreenPowerMode::ACTIVE, nullptr, nowMs);
            const display_ui::UiSnapshot synSnap = makeUiSnapshot(nowMs);
            display_ui::renderUi(synSnap, nowMs, true);
            JsonDocument outDoc;
            outDoc["ok"] = true;
            outDoc["preview_battery_pct"] = pct;
            outDoc["duration_ms"] = durMs;
            String resp;
            serializeJson(outDoc, resp);
            webServer.send(200, "application/json", resp);
            return;
        }
        if (doc["preview_ap_setup"] | false) {
            const uint32_t durMs = constrain(static_cast<int>(doc["duration_ms"] | 5000), 500, 8000);
            const uint32_t nowMs = millis();
            previewApSetupPass = generateUnambiguousPassphrase(10);
            previewApSetupUntilMs = nowMs + durMs;
            noteActivity(nowMs, "diag_ap_preview");
            display_ui::setScreenPowerMode(display_ui::ScreenPowerMode::ACTIVE, nullptr, nowMs);
            const display_ui::UiSnapshot synSnap = makeUiSnapshot(nowMs);
            display_ui::renderUi(synSnap, nowMs, true);
            webServer.send(200, "application/json", "{\"ok\":true,\"preview_ap_setup\":true}");
            return;
        }
        webServer.send(400, "application/json", "{\"ok\":false,\"error\":\"missing_diag_param\"}");
    });
    webServer.on("/api/pendant/config", HTTP_POST, []() {
        JsonDocument doc;
        if (deserializeJson(doc, webServer.arg("plain")) != DeserializationError::Ok) {
            webServer.send(400, "application/json", "{\"ok\":false,\"error\":\"invalid_json\"}");
            return;
        }

        if (doc["ssid"].is<const char*>()) {
            String s = doc["ssid"] | "";
            s.trim();
            if (s.length() > 0) cfg.wifiSsid = s;
        }
        if (doc["pass"].is<const char*>()) {
            String p = doc["pass"] | "";
            // Leave blank = keep existing saved Wi-Fi password
            if (p.length() > 0) {
                cfg.wifiPass = p;
            } else if (doc["clear_pass"] | false) {
                cfg.wifiPass = "";
            }
        }
        if (doc["z1_host"].is<const char*>()) {
            String zh = doc["z1_host"] | "";
            zh.trim();
            cfg.z1Host = zh;
        }
        if (doc["tz"].is<const char*>()) {
            String t = doc["tz"] | "";
            t.trim();
            if (t.length() > 0) {
                cfg.tz = t;
                applyTimezoneEnv(cfg.tz);
            }
        }
        if (!doc["bl_duty"].isNull()) {
            const int bl = constrain(static_cast<int>(doc["bl_duty"] | cfg.blDuty), 0, 255);
            cfg.blDuty = static_cast<uint8_t>(bl);
        }
        if (!doc["dim_sec"].isNull()) {
            cfg.dimSec = static_cast<uint32_t>(std::max<long>(0L, doc["dim_sec"] | static_cast<long>(cfg.dimSec)));
        }
        if (!doc["off_sec"].isNull()) {
            cfg.offSec = static_cast<uint32_t>(std::max<long>(0L, doc["off_sec"] | static_cast<long>(cfg.offSec)));
        }
        if (!doc["sleep_sec"].isNull()) {
            cfg.sleepSec = static_cast<uint32_t>(std::max<long>(0L, doc["sleep_sec"] | static_cast<long>(cfg.sleepSec)));
        }
        normalizeSleepTimeouts(cfg);

        if (doc["mon_host"].is<const char*>()) {
            String mh = doc["mon_host"] | "";
            mh.trim();
            if (monMutex && xSemaphoreTake(monMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
                cfg.monHost = mh;
                xSemaphoreGive(monMutex);
            } else {
                cfg.monHost = mh;
            }
        }

        wifiReconfigBusy.store(true, std::memory_order_release);
        waitForMonitorPollIdle();
        display_ui::shutdownRgbForReboot();
        saveConfig();
        webServer.send(200, "application/json", "{\"ok\":true,\"rebooting\":true}");
        delay(200);
        ESP.restart();
    });
    static bool otaRgbSuspended = false;
    webServer.on(
        "/api/pendant/ota",
        HTTP_POST,
        []() {
            const bool ok = !Update.hasError();
            webServer.send(ok ? 200 : 500,
                           "application/json",
                           ok ? "{\"ok\":true,\"rebooting\":true}" : "{\"ok\":false,\"error\":\"ota_failed\"}");
            delay(250);
            ESP.restart();
        },
        []() {
            HTTPUpload& upload = webServer.upload();
            if (upload.status == UPLOAD_FILE_START) {
                wifiReconfigBusy.store(true, std::memory_order_release);
                waitForMonitorPollIdle();
                if (!otaRgbSuspended) {
                    display_ui::shutdownRgbForReboot();
                    otaRgbSuspended = true;
                }
                Serial.printf("[OTA] Starting firmware update: %s\n", upload.filename.c_str());
                if (!Update.begin(UPDATE_SIZE_UNKNOWN)) {
                    Update.printError(Serial);
                }
            } else if (upload.status == UPLOAD_FILE_WRITE) {
                if (Update.write(upload.buf, upload.currentSize) != upload.currentSize) {
                    Update.printError(Serial);
                }
            } else if (upload.status == UPLOAD_FILE_END) {
                if (Update.end(true)) {
                    Serial.printf("[OTA] Complete (%u bytes). Rebooting...\n",
                                  static_cast<unsigned>(upload.totalSize));
                } else {
                    Update.printError(Serial);
                }
            } else if (upload.status == UPLOAD_FILE_ABORTED) {
                Update.end();
                Serial.println("[OTA] Aborted -> rebooting");
                delay(100);
                ESP.restart();
            }
        });
    webServer.begin();
}

void printSerialHelp() {
    Serial.println("\n=== Makera Z1 ESP32-S3 Pendant Commands ===");
    Serial.println("  status                - Print live telemetry, sync & polling JSON");
    Serial.println("  discover              - List UDP :3333 discovered machines");
    Serial.println("  wifi <ssid> <pass>    - Save Wi-Fi credentials & reconnect");
    Serial.println("  z1 <ip>               - Pin Z1 IP (blank = auto UDP :3333)");
    Serial.println("  mon <ip> [port]       - Set optional z1-monitor PC IP");
    Serial.println("  tz <posix_tz>         - Set POSIX timezone (default PST8PDT,M3.2.0,M11.1.0)");
    Serial.println("  hold | resume         - Send 0xA1 '!' or '~' directly to Z1");
    Serial.println("  feed <+10|-10|100>    - Send 0xA1 feed override");
    Serial.println("  spindle <+10|-10|100> - Send 0xA1 spindle override");
    Serial.println("  progress              - Send 0xA2 'progress' (no newline)");
    Serial.println("  bl <0..255>           - Set LCD backlight (0=brightest, 255=off)");
    Serial.println("  rot <1|3>             - Set landscape LCD rotation (1 or 3)");
    Serial.println("  sleep_cfg <d> <o> <s> - Set auto-dim / screen-off / deep-sleep timeouts (s)");
    Serial.println("  power <active|dim|off>- Test display power mode transitions immediately");
    Serial.println("  diag_stall <us>       - Diagnostic Core 1 interrupt stall (<=10000 us)");
}

void handleSerialLine(String line) {
    line.trim();
    if (line.length() == 0) return;

    if (line == "help" || line == "?") {
        printSerialHelp();
    } else if (line == "status") {
        Serial.println(buildStatusJson());
    } else if (line == "discover") {
        if (discoveredMachines.empty()) {
            Serial.println("[UDP :3333] No Makera Z1 machines seen in last 15s.");
        } else {
            for (const auto& m : discoveredMachines) {
                Serial.printf("  - %s (%s:%u) busy=%d ver=%s\n",
                              m.name.c_str(), m.ip.c_str(), m.port, m.busy ? 1 : 0, m.version.c_str());
            }
        }
    } else if (line == "hold" || line == "resume") {
        sendRealtimeControlAction(line);
    } else if (line == "progress") {
        bool ok = sendZ1Frame(z1::buildCtrlMultiFrame("progress"));
        Serial.printf("[0xA2] progress -> %s\n", ok ? "SENT" : "NOT_CONNECTED");
    } else if (line.startsWith("feed ")) {
        String arg = line.substring(5);
        arg.trim();
        if (arg == "+10") sendRealtimeControlAction("feed_p10");
        else if (arg == "-10") sendRealtimeControlAction("feed_m10");
        else if (arg == "+1") sendRealtimeControlAction("feed_p1");
        else if (arg == "-1") sendRealtimeControlAction("feed_m1");
        else if (arg == "100") sendRealtimeControlAction("feed_100");
        else Serial.println("Usage: feed +10|-10|+1|-1|100");
    } else if (line.startsWith("spindle ")) {
        String arg = line.substring(8);
        arg.trim();
        if (arg == "+10") sendRealtimeControlAction("spindle_p10");
        else if (arg == "-10") sendRealtimeControlAction("spindle_m10");
        else if (arg == "+1") sendRealtimeControlAction("spindle_p1");
        else if (arg == "-1") sendRealtimeControlAction("spindle_m1");
        else if (arg == "100") sendRealtimeControlAction("spindle_100");
        else Serial.println("Usage: spindle +10|-10|+1|-1|100");
    } else if (line == "z1" || line.startsWith("z1 ")) {
        cfg.z1Host = line.length() > 3 ? line.substring(3) : String("");
        cfg.z1Host.trim();
        saveConfig();
        if (z1Tcp.connected()) z1Tcp.stop();
        Serial.printf("Saved z1_host='%s'\n", cfg.z1Host.c_str());
    } else if (line == "mon" || line.startsWith("mon ")) {
        String rest = line.length() > 4 ? line.substring(4) : String("");
        rest.trim();
        String newHost;
        uint16_t newPort = cfg.monPort;
        int sp = rest.indexOf(' ');
        if (sp > 0) {
            newHost = rest.substring(0, sp);
            newPort = static_cast<uint16_t>(rest.substring(sp + 1).toInt());
        } else {
            newHost = rest;
        }
        waitForMonitorPollIdle();
        if (monMutex && xSemaphoreTake(monMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
            cfg.monHost = newHost;
            cfg.monPort = newPort;
            xSemaphoreGive(monMutex);
        } else {
            cfg.monHost = newHost;
            cfg.monPort = newPort;
        }
        saveConfig();
        resetNotifyDedup.store(true, std::memory_order_release);
        forceImmediateMonPoll.store(true, std::memory_order_release);
        Serial.printf("Saved mon_host='%s:%u'\n", cfg.monHost.c_str(), cfg.monPort);
    } else if (line.startsWith("tz ")) {
        String newTz = line.substring(3);
        newTz.trim();
        if (newTz.length() > 0) {
            cfg.tz = newTz;
            applyTimezoneEnv(cfg.tz);
            saveConfig();
            display_ui::renderUi(makeUiSnapshot(millis()), millis(), true);
            Serial.printf("Saved tz='%s'\n", cfg.tz.c_str());
        }
    } else if (line.startsWith("wifi ")) {
        String rest = line.substring(5);
        rest.trim();
        int sp = rest.indexOf(' ');
        if (sp > 0) {
            cfg.wifiSsid = rest.substring(0, sp);
            cfg.wifiPass = rest.substring(sp + 1);
        } else {
            cfg.wifiSsid = rest;
            cfg.wifiPass = "";
        }
        {
            wifiReconfigBusy.store(true, std::memory_order_release);
            waitForMonitorPollIdle();
            display_ui::ScopedRgbFlashGuard flashGuard;
            saveConfig();
            Serial.println("Saved Wi-Fi credentials; reconnecting...");
            connectWifi();
        }
        display_ui::renderUi(makeUiSnapshot(millis()), millis(), true);
    } else if (line.startsWith("bl ")) {
        int val = line.substring(3).toInt();
        val = constrain(val, 0, 255);
        cfg.blDuty = static_cast<uint8_t>(val);
        display_ui::setBacklightDuty(cfg.blDuty);
        saveConfig();
        Serial.printf("Backlight duty set to %d\n", val);
    } else if (line.startsWith("rot ")) {
        int r = line.substring(4).toInt();
        if (r != 1 && r != 3) {
            Serial.println("Usage: rot 1 | rot 3");
        } else {
            cfg.rotation = static_cast<uint8_t>(r);
            display_ui::setRotation(cfg.rotation);
            saveConfig();
            display_ui::renderUi(makeUiSnapshot(millis()), millis(), true);
            Serial.printf("Rotation set to %d\n", r);
        }
    } else if (line.startsWith("pclk ")) {
        uint32_t khz = static_cast<uint32_t>(line.substring(5).toInt());
        display_ui::setPclkHz(khz * 1000UL);
        Serial.printf("PCLK set to %lu Hz\n", static_cast<unsigned long>(display_ui::getPclkHz()));
    } else if (line.startsWith("sleep_cfg ")) {
        unsigned long d = cfg.dimSec, o = cfg.offSec, s = cfg.sleepSec;
        if (std::sscanf(line.c_str() + 10, "%lu %lu %lu", &d, &o, &s) == 3) {
            cfg.dimSec = static_cast<uint32_t>(d);
            cfg.offSec = static_cast<uint32_t>(o);
            cfg.sleepSec = static_cast<uint32_t>(s);
            saveConfig();
            Serial.printf("Saved sleep_cfg dim=%lus off=%lus sleep=%lus\n",
                          static_cast<unsigned long>(cfg.dimSec),
                          static_cast<unsigned long>(cfg.offSec),
                          static_cast<unsigned long>(cfg.sleepSec));
        } else {
            Serial.println("Usage: sleep_cfg <dim_sec> <off_sec> <sleep_sec>");
        }
    } else if (line.startsWith("power ")) {
        String arg = line.substring(6);
        arg.trim();
        arg.toLowerCase();
        const uint32_t nowMs = millis();
        const display_ui::UiSnapshot curSnap = makeUiSnapshot(nowMs);
        if (arg == "dim") {
            lastActivityMs = nowMs - ((cfg.dimSec > 0U ? cfg.dimSec : DEFAULT_DIM_SEC) + 5U) * 1000U;
            display_ui::setScreenPowerMode(display_ui::ScreenPowerMode::DIM, &curSnap, nowMs);
            Serial.println("Power mode -> dim");
        } else if (arg == "off" || arg == "screen_off") {
            lastActivityMs = nowMs - ((cfg.offSec > 0U ? cfg.offSec : DEFAULT_OFF_SEC) + 5U) * 1000U;
            display_ui::setScreenPowerMode(display_ui::ScreenPowerMode::SCREEN_OFF, &curSnap, nowMs);
            Serial.println("Power mode -> screen_off");
        } else {
            noteActivity(nowMs, "serial_wake");
            display_ui::setScreenPowerMode(display_ui::ScreenPowerMode::ACTIVE, &curSnap, nowMs);
            Serial.println("Power mode -> active");
        }
    } else if (line.startsWith("diag_stall ")) {
        uint32_t us = static_cast<uint32_t>(line.substring(11).toInt());
        const display_ui::RgbSyncStats before = display_ui::getSyncStats();
        display_ui::triggerDiagInterruptStallUs(us);
        delay(30);
        const display_ui::RgbSyncStats after = display_ui::getSyncStats();
        Serial.printf("[DIAG] Stalled Core %d for %lu us -> resync %lu->%lu, parity %lu->%lu (from %ld to %ld)\n",
                      static_cast<int>(xPortGetCoreID()),
                      static_cast<unsigned long>(us > 10000U ? 10000U : us),
                      static_cast<unsigned long>(before.phaseResyncCount),
                      static_cast<unsigned long>(after.phaseResyncCount),
                      static_cast<unsigned long>(before.parityFixCount),
                      static_cast<unsigned long>(after.parityFixCount),
                      static_cast<long>(after.lastResyncFromChunk),
                      static_cast<long>(after.lastResyncToChunk));
    } else {
        Serial.println("Unknown command. Type 'help'.");
    }
}

void pollSerialConsole() {
    while (Serial.available() > 0) {
        char c = static_cast<char>(Serial.read());
        if (c == '\r') continue;
        if (c == '\n') {
            String cmd = serialCmdBuf;
            serialCmdBuf = "";
            handleSerialLine(cmd);
        } else if (serialCmdBuf.length() < 160) {
            serialCmdBuf += c;
        }
    }
}

} // namespace

void setup() {
    display_ui::preInitBacklightOff();
    const esp_sleep_wakeup_cause_t wakeCause = esp_sleep_get_wakeup_cause();
    if (wakeCause == ESP_SLEEP_WAKEUP_EXT0) {
        bootWakeCauseStr = "ext0_boot";
        lastWakeReason = "ext0_boot";
    }
    Serial.begin(115200);
    delay(400);

    monMutex = xSemaphoreCreateMutex();

    Serial.println("\n=== Makera Z1 Standalone ESP32-S3 Pendant (LCD 3.16\") ===");
    loadConfig();
    initPowerSense(millis());
    initQmi8658(millis());
    lastActivityMs = millis();
    WiFi.persistent(false);
    WiFi.setSleep(false);
    connectWifi();
    udpDiscovery.begin(Z1_UDP_DISCOVERY_PORT);
    if (WiFi.status() == WL_CONNECTED) {
        const bool boundOk = (notifyUdp.begin(MONITOR_NOTIFY_UDP_PORT) != 0);
        notifyUdpBoundInit.store(boundOk, std::memory_order_release);
        notifyUdpRebindNeeded.store(false, std::memory_order_release);
        setMonitorNotifyBound(boundOk);
        if (boundOk) {
            Serial.printf("[UDP :%u] Listening for z1-monitor change notifications\n",
                          MONITOR_NOTIFY_UDP_PORT);
        }
    }
    setupWebServer();

    display_ui::initDisplay(cfg.blDuty, cfg.rotation);
    display_ui::renderUi(makeUiSnapshot(millis()), millis(), true);

    xTaskCreatePinnedToCore(
        monitorEnrichmentTask,
        "mon_poll",
        8192,
        nullptr,
        1,
        &monPollTaskHandle,
        0 // Core 0 alongside Wi-Fi + LwIP
    );

    printSerialHelp();
}

void loop() {
    const uint32_t nowMs = millis();
    webServer.handleClient();
    pollSerialConsole();
    pollSensorsAndInput(nowMs);

    if (WiFi.status() == WL_CONNECTED) {
        if (apModeActive) {
            shutdownSoftApIfStaConnected();
        }
        pollUdpDiscovery(nowMs);
        tickZ1Tcp(nowMs);
    }

    const bool immediateRender = forceImmediateUiRender.exchange(false, std::memory_order_acq_rel);
    if (immediateRender || (nowMs - lastDisplayRenderMs) >= DISPLAY_REFRESH_MS) {
        lastDisplayRenderMs = nowMs;
        const display_ui::UiSnapshot uiSnap = makeUiSnapshot(nowMs);
        tickPowerManagement(nowMs, uiSnap);
        if (display_ui::getScreenPowerMode() != display_ui::ScreenPowerMode::SCREEN_OFF) {
            display_ui::renderUi(uiSnap, nowMs);
        }
    }

    if ((nowMs - lastSerialStatusMs) >= 15000) {
        lastSerialStatusMs = nowMs;
        if (z1Tcp.connected() && liveTelem.valid) {
            const MonitorEnrichment mon = getMonitorEnrichmentCopy();
            Serial.printf("[Z1] %s | %.1f%% | F:%.0f%% S:%.0f%% | T%d%s\n",
                          liveTelem.state.c_str(),
                          liveTelem.filePct,
                          liveTelem.feedOverridePct,
                          liveTelem.spindleOverridePct,
                          liveTelem.activeTool,
                          mon.online ? " [PC Synced]" : "");
        }
    }
    delay(10);
}
