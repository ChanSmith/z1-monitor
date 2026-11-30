#pragma once

#include <Arduino.h>
#include <vector>
#include "z1_protocol.h"

namespace display_ui {

struct ToolStageView {
    int toolNumber = -1;
    String toolName;
    int opCount = 1;
    float progressPct = 0.0f;
    String status;          // "completed" | "active" | "waiting_tool" | "upcoming"
    int stageDurationSec = 0;
    int stageRemSec = 0;
    int swapEtaSec = 0;
    String swapWallStr;     // e.g. "9:04 PM"
    String endWallStr;      // e.g. "9:14 PM"
};

struct TimelineSegView {
    int toolNumber = -1;
    bool requiresToolChange = false;
    float weightSec = 1.0f;
    float progressPct = 0.0f;
    String status;          // "completed" | "active" | "waiting_tool" | "upcoming"
};

enum class ScreenPowerMode : uint8_t {
    ACTIVE = 0,
    DIM = 1,
    SCREEN_OFF = 2,
};

struct UiSnapshot {
    bool wifiConnected = false;
    bool apMode = false;
    String apIp;
    String apPass;

    bool usbConnected = true;
    int batteryPct = 100;

    bool z1Connected = false;
    bool z1Searching = false;
    bool sdBackoff = false;

    bool monOnline = false;
    bool jobLoaded = false;

    String effectiveState = "Idle";
    float overallPct = 0.0f;
    int activeTool = -1;
    int feedOvPct = 100;
    int spindleOvPct = 100;

    String jobTitle;
    String opName;
    String activeToolName;

    int remSec = 0;
    String currentWallStr;
    String jobFinishWallStr;

    bool tcWait = false;
    bool tcHas = false;
    int tcEtaSec = 0;
    int tcTool = -1;
    String tcName;
    int tcLeft = 0;
    String tcFinishWallStr;

    bool xferActive = false;
    String xferDirection;   // "upload" | "download"
    String xferStage;       // "uploading" | "downloading" | "checking_md5" | "starting"
    String xferFilename;
    float xferPct = 0.0f;
    uint32_t xferBytesDone = 0;
    uint32_t xferBytesTotal = 0;

    std::vector<ToolStageView> tools;
    std::vector<TimelineSegView> segments;
};

struct RgbSyncStats {
    uint32_t eofCount = 0;
    uint32_t vsyncCount = 0;
    uint32_t phaseResyncCount = 0;
    uint32_t parityFixCount = 0;
    int32_t lastResyncFromChunk = -1;
    int32_t lastResyncToChunk = -1;
    bool frameLocked = false;
    int isrCore = -1;
};

String cleanJobTitleStr(const String& raw);
String cleanToolOrOpStr(const String& raw);

void preInitBacklightOff();          // Hold GPIO 6 HIGH (active-low off) during early boot before initDisplay()
void initDisplay(uint8_t initialBacklightDuty = 15, uint8_t rotation = 3);
void setBacklightDuty(uint8_t duty); // 0 = brightest (active-low), 255 = off
uint8_t getBacklightDuty();
ScreenPowerMode getScreenPowerMode();
const char* screenPowerModeName(ScreenPowerMode mode);
void setScreenPowerMode(ScreenPowerMode mode, const UiSnapshot* wakeSnap = nullptr, uint32_t nowMs = 0);
void prepareDisplayForDeepSleep();
bool pollBootButtonPressed(uint32_t nowMs);
void setRotation(uint8_t rotation);  // 1 or 3 for 820x320 landscape
uint8_t getRotation();
void setPclkHz(uint32_t hz);
uint32_t getPclkHz();
uint32_t getBounceBufferPx();
float getRefreshHz();
RgbSyncStats getSyncStats();

// Diagnostic torture-test helper: masks interrupts on the calling core (Core 1) for up to 10 ms
// to deliberately provoke GDMA EOF coalescing and verify immediate VSYNC-locked self-healing.
void triggerDiagInterruptStallUs(uint32_t stallUs);

// Pause Octal PSRAM reads inside IRAM bounce ISR during brief runtime NVS/Wi-Fi ops
// without freeing the 2x52KB internal DMA bounce buffers; use shutdownRgbForReboot()
// before full OTA flash writes or ESP.restart().
void suspendRgbForFlash();
void resumeRgbAfterFlash();
void shutdownRgbForReboot();
bool isRgbSuspendedForFlash();
void resyncPanel();

class ScopedRgbFlashGuard {
public:
    ScopedRgbFlashGuard() { suspendRgbForFlash(); }
    ~ScopedRgbFlashGuard() { resumeRgbAfterFlash(); }
    ScopedRgbFlashGuard(const ScopedRgbFlashGuard&) = delete;
    ScopedRgbFlashGuard& operator=(const ScopedRgbFlashGuard&) = delete;
};

void renderUi(const UiSnapshot& snap, uint32_t nowMs, bool force = false);

} // namespace display_ui
