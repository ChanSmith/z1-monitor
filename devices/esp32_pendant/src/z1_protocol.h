#pragma once

#include <Arduino.h>
#include <stddef.h>
#include <stdint.h>
#include <vector>

namespace z1 {

static constexpr uint8_t FRAME_HDR_0 = 0x86;
static constexpr uint8_t FRAME_HDR_1 = 0x68;
static constexpr uint8_t FRAME_TAIL_0 = 0x55;
static constexpr uint8_t FRAME_TAIL_1 = 0xAA;

static constexpr uint8_t PTYPE_STATUS_RES = 0x81;
static constexpr uint8_t PTYPE_DIAG_RES = 0x82;
static constexpr uint8_t PTYPE_LOAD_INFO = 0x83;
static constexpr uint8_t PTYPE_LOAD_FINISH = 0x84;
static constexpr uint8_t PTYPE_LOAD_ERROR = 0x85;
static constexpr uint8_t PTYPE_NORMAL_INFO = 0x90;
static constexpr uint8_t PTYPE_CTRL_SINGLE = 0xA1;
static constexpr uint8_t PTYPE_CTRL_MULTI = 0xA2;
static constexpr uint8_t PTYPE_FILE_START = 0xB0;
static constexpr uint8_t PTYPE_FILE_END = 0xB4;
static constexpr uint8_t PTYPE_FILE_CAN = 0xB5;
static constexpr uint8_t PTYPE_FILE_RETRY = 0xB6;

// 0xA1 single-byte realtime control codes
static constexpr uint8_t RT_STATUS_POLL = '?';
static constexpr uint8_t RT_FEED_HOLD = '!';
static constexpr uint8_t RT_CYCLE_RESUME = '~';
static constexpr uint8_t RT_FEED_OVR_RESET = 0x90;
static constexpr uint8_t RT_FEED_OVR_P10 = 0x91;
static constexpr uint8_t RT_FEED_OVR_M10 = 0x92;
static constexpr uint8_t RT_FEED_OVR_P1 = 0x93;
static constexpr uint8_t RT_FEED_OVR_M1 = 0x94;
static constexpr uint8_t RT_SPINDLE_OVR_RESET = 0x99;
static constexpr uint8_t RT_SPINDLE_OVR_P10 = 0x9A;
static constexpr uint8_t RT_SPINDLE_OVR_M10 = 0x9B;
static constexpr uint8_t RT_SPINDLE_OVR_P1 = 0x9C;
static constexpr uint8_t RT_SPINDLE_OVR_M1 = 0x9D;

struct DiscoveredMachine {
    String name;
    String ip;
    uint16_t port = 2222;
    bool busy = false;
    String version;
    uint32_t lastSeenMs = 0;
};

struct Z1Telemetry {
    bool valid = false;
    String state = "Idle";
    String rawState = "Idle";
    float wpos[3] = {0.0f, 0.0f, 0.0f};
    float mpos[3] = {0.0f, 0.0f, 0.0f};
    float feedCur = 0.0f;
    float feedReq = 0.0f;
    float feedOverridePct = 100.0f;
    float rpm = 0.0f;
    float targetRpm = 0.0f;
    float spindleOverridePct = 100.0f;
    int activeTool = -1;
    int targetTool = -1;
    bool hasPField = false;
    uint32_t playedLines = 0;
    float filePct = 0.0f;
    float elapsedSec = 0.0f;
    uint32_t updatedAtMs = 0;
};

struct MakeraFrame {
    uint8_t ptype = 0;
    std::vector<uint8_t> payload;
};

uint16_t crc16Xmodem(const uint8_t* data, size_t len);
std::vector<uint8_t> buildFrame(uint8_t ptype, const uint8_t* payload, size_t len);
std::vector<uint8_t> buildCtrlSingleFrame(uint8_t rtByte);
std::vector<uint8_t> buildCtrlMultiFrame(const char* asciiCmd); // NO trailing \r or \n

bool parseDiscoveryDatagram(const char* text, const String& senderIp, uint32_t nowMs, DiscoveredMachine& out);
bool parseStatusPayload(const uint8_t* payload, size_t len, uint32_t nowMs, Z1Telemetry& out);

class FrameStreamDecoder {
public:
    void reset();
    void push(const uint8_t* data, size_t len);
    bool nextFrame(MakeraFrame& out);

private:
    std::vector<uint8_t> buf_;
};

class ConsoleLineAssembler {
public:
    void reset();
    std::vector<String> feed(const uint8_t* data, size_t len);

private:
    String partial_;
};

class PoliteCoexistenceTracker {
public:
    // Adaptive standalone ':2222' '?' poll tiers (100% passive = 0 polls sent whenever
    // z1-monitor or Makera Studio is already generating 2s/5s/12s frames on ':2222'!):
    // - Near tool swap / Hold / Tool: 8 s
    // - Steady Run:                  20 s
    // - Idle / Standby:              45 s (after one initial 3.5 s probe if completely silent on connect)
    uint32_t initialConnectProbeMs = 3500;
    uint32_t pollNearSwapMs = 8000;
    uint32_t pollSteadyRunMs = 20000;
    uint32_t pollIdleMs = 45000;
    uint32_t sdBackoffMs = 3000;
    uint32_t progressMinIntervalMs = 8000;

    uint32_t connectedMs = 0;
    uint32_t lastStatusRxMs = 0;
    uint32_t lastPollTxMs = 0;
    uint32_t sdTransferActiveUntilMs = 0;
    uint32_t lastProgressTxMs = 0;
    uint32_t currentPollIntervalMs = 45000;
    uint32_t pollsSentCount = 0;
    bool gotAnyStatusSinceConnect = false;

    bool prevHasPField = false;
    uint32_t prevPlayedLines = 0;
    float prevFilePct = 0.0f;
    float prevElapsedSec = 0.0f;

    bool needProgressQuery = false;
    bool progressQueriedForJob = false;
    bool progressUnsupported = false;

    String sdFilename;
    String sdPath;

    void reset(uint32_t nowMs);
    void setAdaptivePollTier(bool nearToolOrHold, bool isRunning);
    bool inSdBackoff(uint32_t nowMs) const;
    bool shouldSendStatusPoll(uint32_t nowMs) const;
    bool shouldSendProgressQuery(uint32_t nowMs) const;
    void onPollSent(uint32_t nowMs);
    void onProgressSent(uint32_t nowMs);
    void onFrame(const MakeraFrame& frame, ConsoleLineAssembler& console, uint32_t nowMs, Z1Telemetry& telemOut, bool& gotTelem);
};

} // namespace z1
