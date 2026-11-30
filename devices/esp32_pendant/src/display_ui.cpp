#include "display_ui.h"

#include <Arduino_GFX_Library.h>
#include <driver/gpio.h>
#include <driver/ledc.h>
#include <driver/rtc_io.h>
#include <esp32s3/rom/cache.h>
#include <esp_heap_caps.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_panel_rgb.h>
#include <esp_rom_sys.h>
#include <esp_timer.h>
#include <soc/gdma_struct.h>
#include <soc/lcd_cam_struct.h>
#include <algorithm>
#include <atomic>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <cstring>

namespace display_ui {

namespace {

// Official Waveshare ESP32-S3-LCD-3.16 pinout (from user_config.h & ESP32-S3-LCD-3.16-Schematic.pdf)
// NOTE: GPIO 42 is SDMMC_D0_PIN — never touch GPIO 42!
constexpr int8_t PIN_BL = 6;        // Active-low 25 kHz APB-clocked 8-bit PWM (0 = brightest, 255 = off)
constexpr int8_t PIN_LCD_RST = 16;  // ST7701 hardware reset (active-low)
constexpr int8_t PIN_LCD_CS = 0;    // 3-wire 9-bit SPI CS (active-low)
constexpr int8_t PIN_LCD_SCK = 2;   // 3-wire 9-bit SPI SCL
constexpr int8_t PIN_LCD_SDO = 1;   // 3-wire 9-bit SPI SDA

// RGB565 sync & clock pins
constexpr int8_t PIN_RGB_DE = 40;
constexpr int8_t PIN_RGB_VSYNC = 39;
constexpr int8_t PIN_RGB_HSYNC = 38;
constexpr int8_t PIN_RGB_PCLK = 41;

constexpr int16_t PANEL_H_RES = 320;
constexpr int16_t PANEL_V_RES = 820;
constexpr int16_t SCREEN_W = 820;
constexpr int16_t SCREEN_H = 320;

// Timing & VSYNC-phase-locked SRAM bounce-buffer constants:
// - 16.0 MHz PCLK (exact integer PLL160M / 10 divider -> zero clock jitter, 46.06 Hz vertical refresh)
// - Wide internal SRAM ping-pong bounce buffers: 82 * 320 = 26,240 px (52,480 B x 2 = 104,960 B internal DMA SRAM;
//   820 / 82 = 10 exact even chunks/frame -> 1,978.25 us (~2.0 ms) drain window per buffer, 2x wider headroom!)
// - Custom no_fb=1 + IRAM on_bounce_empty engine that inspects hardware GDMA.eof_des_addr + LCD_CAM.lcd_vsync_int_raw
//   so even if an extreme multi-millisecond interrupt blackout ever coalesces GDMA EOFs, both ping-pong parity and
//   vertical chunk phase (0..9) snap straight back to 0.0 px shift automatically with zero permanent wraparound!
constexpr uint32_t HSYNC_BACK_PORCH = 30;
constexpr uint32_t HSYNC_FRONT_PORCH = 30;
constexpr uint32_t HSYNC_PULSE_WIDTH = 6;
constexpr uint32_t VSYNC_BACK_PORCH = 20;
constexpr uint32_t VSYNC_FRONT_PORCH = 20;
constexpr uint32_t VSYNC_PULSE_WIDTH = 40;
constexpr uint32_t H_TOTAL_PX = PANEL_H_RES + HSYNC_BACK_PORCH + HSYNC_FRONT_PORCH + HSYNC_PULSE_WIDTH; // 386
constexpr uint32_t V_BLANK_LINES = VSYNC_BACK_PORCH + VSYNC_FRONT_PORCH + VSYNC_PULSE_WIDTH;            // 80
constexpr uint32_t V_TOTAL_LINES = PANEL_V_RES + V_BLANK_LINES;                                         // 900
constexpr uint32_t DEFAULT_PCLK_HZ = 16000000UL;
constexpr uint32_t BOUNCE_LINES = 82;
constexpr uint32_t NUM_BOUNCE_CHUNKS = PANEL_V_RES / BOUNCE_LINES; // 10 (even -> fixed buffer parity per chunk)
constexpr size_t BOUNCE_BUFFER_PX = BOUNCE_LINES * PANEL_H_RES;    // 26,240 px
constexpr size_t BB_BYTES = BOUNCE_BUFFER_PX * sizeof(uint16_t);   // 52,480 B
constexpr size_t FB_BYTES = static_cast<size_t>(PANEL_H_RES) * PANEL_V_RES * sizeof(uint16_t); // 524,800 B
constexpr uint32_t BL_PWM_FREQ_HZ = 25000UL;

// High-contrast industrial dark theme palette (RGB565) tuned for IPS glass
constexpr uint16_t COL_BG = 0x0841;        // #080A0E deep obsidian
constexpr uint16_t COL_CARD = 0x10E3;      // #121C22 elevated slate card
constexpr uint16_t COL_ROW_ALT = 0x1945;   // #19282E subtle active tool row highlight
constexpr uint16_t COL_BORDER = 0x4B50;    // #4A6A84 crisp steel border
constexpr uint16_t COL_DIVIDER = 0x29C7;   // #29383E subtle interior divider
constexpr uint16_t COL_ALERT_BG = 0x30A3;  // #32151A alert tint
constexpr uint16_t COL_TEXT = 0xFFFF;      // #FFFFFF pure white
constexpr uint16_t COL_SUB = 0xE73C;       // #E2E7E4 bright silver
constexpr uint16_t COL_MUTED = 0x9CF3;     // #9BA09C cool gray
constexpr uint16_t COL_BLUE = 0x1CFF;      // #1E9FFF vivid sky/azure blue (PC online dot)
constexpr uint16_t COL_ORANGE = 0xFBC0;    // #FF7800 vivid orange (PC offline dot)
constexpr uint16_t COL_AMBER = 0xFD60;     // #FFAC00 vivid amber
constexpr uint16_t COL_GREEN = 0x268E;     // #24D173 vivid emerald
constexpr uint16_t COL_DONE_FILL = 0x1367; // #126C3A completed timeline tint
constexpr uint16_t COL_RED = 0xF945;       // #FA2828 vivid red
constexpr uint16_t COL_CYAN = 0x467F;      // #44CFFF vivid cyan
constexpr uint16_t COL_BAR_BG = 0x1925;    // #18242C timeline track

struct BounceSyncState {
    uint8_t* bbBufs[2];
    uint16_t* psramFbs[2];
    int32_t gdmaCh;
    int32_t isrCore;
    uint32_t prefillCount;
    uint32_t seqChunk;
    uint32_t lastFilledChunk;
    int32_t prevBbIdx;
    int32_t prevSwParityMismatch;
    int64_t prevEofNs;
    int64_t frameRow0Ns;
    int64_t chunkNs;
    int64_t vblankNs;
    int64_t framePeriodNs;
    volatile bool frameLocked;
    volatile bool screenBlanked;
    volatile bool flashPaused;
    volatile uint8_t latestReadyFbIdx;
    volatile uint8_t isrReadingFbIdx;
    volatile uint32_t eofCount;
    volatile uint32_t vsyncCount;
    volatile uint32_t phaseResyncCount;
    volatile uint32_t parityFixCount;
    volatile int32_t lastResyncFromChunk;
    volatile int32_t lastResyncToChunk;
};

DRAM_ATTR BounceSyncState gSync = {
    {nullptr, nullptr},
    {nullptr, nullptr},
    -1,
    -1,
    0,
    0,
    0,
    1,
    0,
    0,
    0,
    1978250LL,
    1930000LL,
    21712500LL,
    false,
    false,
    false,
    0,
    0,
    0,
    0,
    0,
    0,
    -1,
    -1,
};

esp_lcd_panel_handle_t rgbPanelHandle = nullptr;
Arduino_Canvas* canvas = nullptr;
uint8_t currentBacklightDuty = 15;
// AP3032 FB-injection range on ESP32-S3-LCD-3.16 (R27=10K, R28=30K, V_FB=0.20V):
// 0 = max brightness, 15 = normal indoor, 19 = visible dim glow (~20% of normal), >=22 = cutoff
constexpr uint8_t DIM_BACKLIGHT_DUTY = 19;
ScreenPowerMode currentPowerMode = ScreenPowerMode::ACTIVE;
uint8_t currentRotation = 3;
uint32_t currentPclkHz = DEFAULT_PCLK_HZ;
uint64_t lastRenderedHash = 0;
bool displayInitialized = false;
bool backlightUnblanked = false;
bool bootPrevRawLow = false;
uint32_t bootLowSinceMs = 0;
bool bootLatched = false;
std::atomic<uint32_t> rgbSuspendDepth{0};

uint8_t getEffectiveBacklightDuty() {
    if (currentPowerMode == ScreenPowerMode::SCREEN_OFF) return 255U;
    if (currentPowerMode == ScreenPowerMode::DIM) {
        return std::max<uint8_t>(currentBacklightDuty, DIM_BACKLIGHT_DUTY);
    }
    return currentBacklightDuty;
}

struct St7701Cmd {
    uint8_t cmd;
    const uint8_t* data;
    uint8_t len;
    uint16_t delayMs;
};

#define ST_CMD(c, dly, ...) \
    { (c), (const uint8_t[]){__VA_ARGS__}, static_cast<uint8_t>(sizeof((const uint8_t[]){__VA_ARGS__})), (dly) }
#define ST_NODATA(c, dly) \
    { (c), nullptr, 0, (dly) }

// Exact initialization table from Waveshare ESP32-S3-LCD-3.16 Demo:
// esp_lcd_st7701_rgb.c (panel_st7701_send_init_cmds) + 07_LVGL_V8_Test / 09_FactoryProgram
static const St7701Cmd kWaveshareSt7701Init[] = {
    ST_CMD(0xFF, 0, 0x77, 0x01, 0x00, 0x00, 0x00),
    ST_CMD(0x36, 0, 0x00),
    ST_CMD(0x3A, 0, 0x50),
    ST_CMD(0xFF, 0, 0x77, 0x01, 0x00, 0x00, 0x13),
    ST_CMD(0xEF, 0, 0x08),
    ST_CMD(0xFF, 0, 0x77, 0x01, 0x00, 0x00, 0x10),
    ST_CMD(0xC0, 0, 0xE5, 0x02),
    ST_CMD(0xC1, 0, 0x15, 0x0A),
    ST_CMD(0xC2, 0, 0x07, 0x02),
    ST_CMD(0xCC, 0, 0x10),
    ST_CMD(0xB0, 0, 0x00, 0x08, 0x51, 0x0D, 0xCE, 0x06, 0x00, 0x08,
                    0x08, 0x24, 0x05, 0xD0, 0x0F, 0x6F, 0x36, 0x1F),
    ST_CMD(0xB1, 0, 0x00, 0x10, 0x4F, 0x0C, 0x11, 0x05, 0x00, 0x07,
                    0x07, 0x18, 0x02, 0xD3, 0x11, 0x6E, 0x34, 0x1F),
    ST_CMD(0xFF, 0, 0x77, 0x01, 0x00, 0x00, 0x11),
    ST_CMD(0xB0, 0, 0x4D),
    ST_CMD(0xB1, 0, 0x37),
    ST_CMD(0xB2, 0, 0x87),
    ST_CMD(0xB3, 0, 0x80),
    ST_CMD(0xB5, 0, 0x4A),
    ST_CMD(0xB7, 0, 0x85),
    ST_CMD(0xB8, 0, 0x21),
    ST_CMD(0xB9, 0, 0x00, 0x13),
    ST_CMD(0xC0, 0, 0x09),
    ST_CMD(0xC1, 0, 0x78),
    ST_CMD(0xC2, 0, 0x78),
    ST_CMD(0xD0, 0, 0x88),
    ST_CMD(0xE0, 100, 0x80, 0x00, 0x02),
    ST_CMD(0xE1, 0, 0x0F, 0xA0, 0x00, 0x00, 0x10, 0xA0, 0x00, 0x00, 0x00, 0x60, 0x60),
    ST_CMD(0xE2, 0, 0x30, 0x30, 0x60, 0x60, 0x45, 0xA0, 0x00, 0x00, 0x46, 0xA0, 0x00, 0x00, 0x00),
    ST_CMD(0xE3, 0, 0x00, 0x00, 0x33, 0x33),
    ST_CMD(0xE4, 0, 0x44, 0x44),
    ST_CMD(0xE5, 0, 0x0F, 0x4A, 0xA0, 0xA0, 0x11, 0x4A, 0xA0, 0xA0,
                    0x13, 0x4A, 0xA0, 0xA0, 0x15, 0x4A, 0xA0, 0xA0),
    ST_CMD(0xE6, 0, 0x00, 0x00, 0x33, 0x33),
    ST_CMD(0xE7, 0, 0x44, 0x44),
    ST_CMD(0xE8, 0, 0x10, 0x4A, 0xA0, 0xA0, 0x12, 0x4A, 0xA0, 0xA0,
                    0x14, 0x4A, 0xA0, 0xA0, 0x16, 0x4A, 0xA0, 0xA0),
    ST_CMD(0xEB, 0, 0x02, 0x00, 0x4E, 0x4E, 0xEE, 0x44, 0x00),
    ST_CMD(0xED, 0, 0xFF, 0xFF, 0x04, 0x56, 0x72, 0xFF, 0xFF, 0xFF,
                    0xFF, 0xFF, 0xFF, 0x27, 0x65, 0x40, 0xFF, 0xFF),
    ST_CMD(0xEF, 0, 0x08, 0x08, 0x08, 0x40, 0x3F, 0x64),
    ST_CMD(0xFF, 0, 0x77, 0x01, 0x00, 0x00, 0x13),
    ST_CMD(0xE8, 0, 0x00, 0x0E),
    ST_CMD(0xFF, 0, 0x77, 0x01, 0x00, 0x00, 0x00),
    ST_NODATA(0x11, 120),
    ST_CMD(0xFF, 0, 0x77, 0x01, 0x00, 0x00, 0x13),
    ST_CMD(0xE8, 10, 0x00, 0x0C),
    ST_CMD(0xE8, 0, 0x00, 0x00),
    ST_CMD(0xFF, 0, 0x77, 0x01, 0x00, 0x00, 0x00),
    ST_CMD(0x3A, 0, 0x55),
    ST_CMD(0x36, 0, 0x00),
    ST_CMD(0x35, 0, 0x00),
    ST_NODATA(0x29, 20),
    ST_CMD(0xC3, 0, 0x80),
};

void spi3wWriteBytePackage(bool isCmd, uint8_t data) {
    digitalWrite(PIN_LCD_CS, LOW);
    esp_rom_delay_us(2);
    digitalWrite(PIN_LCD_SCK, LOW);

    digitalWrite(PIN_LCD_SDO, isCmd ? LOW : HIGH);
    digitalWrite(PIN_LCD_SCK, LOW);
    esp_rom_delay_us(2);
    digitalWrite(PIN_LCD_SCK, HIGH);
    esp_rom_delay_us(2);

    for (int bit = 7; bit >= 0; --bit) {
        digitalWrite(PIN_LCD_SDO, ((data >> bit) & 0x01) ? HIGH : LOW);
        digitalWrite(PIN_LCD_SCK, LOW);
        esp_rom_delay_us(2);
        digitalWrite(PIN_LCD_SCK, HIGH);
        esp_rom_delay_us(2);
    }

    digitalWrite(PIN_LCD_SCK, LOW);
    digitalWrite(PIN_LCD_SDO, LOW);
    esp_rom_delay_us(2);
    digitalWrite(PIN_LCD_CS, HIGH);
    esp_rom_delay_us(2);
}

void holdRgbSyncPinsIdle() {
    pinMode(PIN_RGB_HSYNC, OUTPUT);
    digitalWrite(PIN_RGB_HSYNC, HIGH);
    pinMode(PIN_RGB_VSYNC, OUTPUT);
    digitalWrite(PIN_RGB_VSYNC, HIGH);
    pinMode(PIN_RGB_DE, OUTPUT);
    digitalWrite(PIN_RGB_DE, LOW);
    pinMode(PIN_RGB_PCLK, OUTPUT);
    digitalWrite(PIN_RGB_PCLK, LOW);
}

void waitForBootReleaseBeforeSpi(uint32_t timeoutMs = 500) {
    pinMode(PIN_LCD_CS, INPUT_PULLUP);
    const uint32_t startMs = millis();
    uint32_t highSinceMs = 0;
    while ((millis() - startMs) < timeoutMs) {
        if (digitalRead(PIN_LCD_CS) == HIGH) {
            if (highSinceMs == 0U) highSinceMs = millis();
            if ((millis() - highSinceMs) >= 5U) break;
        } else {
            highSinceMs = 0U;
        }
        delay(1);
    }
    pinMode(PIN_LCD_CS, OUTPUT);
    digitalWrite(PIN_LCD_CS, HIGH);
    pinMode(PIN_LCD_SCK, OUTPUT);
    digitalWrite(PIN_LCD_SCK, LOW);
    pinMode(PIN_LCD_SDO, OUTPUT);
    digitalWrite(PIN_LCD_SDO, LOW);
    esp_rom_delay_us(10);
}

void releaseSpiCsToBootInput() {
    digitalWrite(PIN_LCD_SCK, LOW);
    digitalWrite(PIN_LCD_SDO, LOW);
    digitalWrite(PIN_LCD_CS, HIGH);
    esp_rom_delay_us(10);
    // Keep GPIO 0 as INPUT_PULLUP while 3-wire SPI is idle so R42 (10K) holds LCD_CS HIGH
    // and pressing Key2 (BOOT0 -> GND) never shorts an OUTPUT HIGH push-pull driver.
    pinMode(PIN_LCD_CS, INPUT_PULLUP);
    bootPrevRawLow = false;
    bootLatched = false;
}

void st7701SendInitSequence() {
    waitForBootReleaseBeforeSpi();

    holdRgbSyncPinsIdle();

    pinMode(PIN_LCD_RST, OUTPUT);
    digitalWrite(PIN_LCD_RST, HIGH);
    delay(20);
    digitalWrite(PIN_LCD_RST, LOW);
    delay(20);
    digitalWrite(PIN_LCD_RST, HIGH);
    delay(120);

    constexpr size_t count = sizeof(kWaveshareSt7701Init) / sizeof(kWaveshareSt7701Init[0]);
    for (size_t i = 0; i < count; ++i) {
        const St7701Cmd& entry = kWaveshareSt7701Init[i];
        spi3wWriteBytePackage(true, entry.cmd);
        for (uint8_t j = 0; j < entry.len; ++j) {
            spi3wWriteBytePackage(false, entry.data[j]);
        }
        if (entry.delayMs > 0) {
            delay(entry.delayMs);
        }
    }

    releaseSpiCsToBootInput();
}

uint64_t computeActualHardwarePclkHz(uint32_t fallbackHz) {
    uint64_t srcHz = 160000000ULL;
    const uint32_t sel = LCD_CAM.lcd_clock.lcd_clk_sel;
    if (sel == 2U) srcHz = 240000000ULL;
    else if (sel == 1U) srcHz = 40000000ULL;
    else if (sel != 3U) return fallbackHz;

    uint64_t divNum = LCD_CAM.lcd_clock.lcd_clkm_div_num;
    if (divNum == 0ULL) divNum = 256ULL;
    const uint64_t divA = LCD_CAM.lcd_clock.lcd_clkm_div_a;
    const uint64_t divB = LCD_CAM.lcd_clock.lcd_clkm_div_b;
    const uint64_t prescale = LCD_CAM.lcd_clock.lcd_clk_equ_sysclk
        ? 1ULL
        : (static_cast<uint64_t>(LCD_CAM.lcd_clock.lcd_clkcnt_n) + 1ULL);

    uint64_t actual = 0ULL;
    if (divA > 0ULL && divB > 0ULL) {
        actual = (srcHz * divA) / ((divNum * divA + divB) * prescale);
    } else {
        actual = srcHz / (divNum * prescale);
    }
    return (actual > 1000000ULL) ? actual : static_cast<uint64_t>(fallbackHz);
}

void updateSyncTimingFromPclk(uint64_t pclkHz) {
    if (pclkHz < 1000000ULL) pclkHz = DEFAULT_PCLK_HZ;
    gSync.chunkNs = static_cast<int64_t>((static_cast<uint64_t>(BOUNCE_LINES) * H_TOTAL_PX * 1000000000ULL) / pclkHz);
    gSync.vblankNs = static_cast<int64_t>((static_cast<uint64_t>(V_BLANK_LINES) * H_TOTAL_PX * 1000000000ULL) / pclkHz);
    gSync.framePeriodNs = static_cast<int64_t>((static_cast<uint64_t>(V_TOTAL_LINES) * H_TOTAL_PX * 1000000000ULL) / pclkHz);
}

// ============================================================================
// Hardware-Truth VSYNC & GDMA Descriptor Phase-Locked Bounce Buffer Fill ISR
// ============================================================================
IRAM_ATTR bool onBounceEmptyIsr(
    esp_lcd_panel_handle_t /* panel */,
    void* bounceBuf,
    int /* posPx */,
    int /* lenBytes */,
    void* /* userCtx */
) {
    if (gSync.prefillCount < 2U) {
        const uint32_t idx = gSync.prefillCount;
        gSync.bbBufs[idx] = static_cast<uint8_t*>(bounceBuf);
        const uint8_t fbIdx = (idx == 0U) ? gSync.latestReadyFbIdx : gSync.isrReadingFbIdx;
        if (idx == 0U) {
            gSync.isrReadingFbIdx = fbIdx;
        }
        const uint8_t* src = reinterpret_cast<const uint8_t*>(gSync.psramFbs[fbIdx]) + (idx * BB_BYTES);
        std::memcpy(gSync.bbBufs[idx], src, BB_BYTES);
        gSync.prefillCount = idx + 1U;
        if (gSync.prefillCount == 2U) {
            gSync.seqChunk = 2U;
            gSync.lastFilledChunk = 1U;
            gSync.prevBbIdx = 1;
            gSync.prevSwParityMismatch = 0;
            gSync.prevEofNs = esp_timer_get_time() * 1000LL;
            gSync.frameLocked = false;
        }
        return false;
    }

    const int64_t nowNs = esp_timer_get_time() * 1000LL;

    // 1. Hardware-truth bounce-buffer index from GDMA's completed EOF descriptor
    uint8_t* targetBuf = static_cast<uint8_t*>(bounceBuf);
    const int32_t swBbIdx = (targetBuf == gSync.bbBufs[1]) ? 1 : 0;
    int32_t bbIdx = swBbIdx;
    const int32_t ch = gSync.gdmaCh;
    if (ch >= 0) {
        const uint32_t eofDescAddr = GDMA.channel[ch].out.eof_des_addr;
        if (eofDescAddr != 0U) {
            const uintptr_t eofBufAddr = static_cast<uintptr_t>(
                reinterpret_cast<const volatile uint32_t*>(eofDescAddr)[1]);
            const uintptr_t b0 = reinterpret_cast<uintptr_t>(gSync.bbBufs[0]);
            const uintptr_t b1 = reinterpret_cast<uintptr_t>(gSync.bbBufs[1]);
            if (eofBufAddr >= b0 && eofBufAddr < (b0 + BB_BYTES)) {
                bbIdx = 0;
                targetBuf = gSync.bbBufs[0];
            } else if (eofBufAddr >= b1 && eofBufAddr < (b1 + BB_BYTES)) {
                bbIdx = 1;
                targetBuf = gSync.bbBufs[1];
            }
            const int32_t mismatch = (bbIdx != swBbIdx) ? 1 : 0;
            if (mismatch != gSync.prevSwParityMismatch) {
                gSync.prevSwParityMismatch = mismatch;
                gSync.parityFixCount = gSync.parityFixCount + 1U;
            }
        }
    }

    // 2. Closed-loop VSYNC lock via LCD_CAM raw VSYNC latch
    const bool vsyncSeen = (LCD_CAM.lc_dma_int_raw.lcd_vsync_int_raw != 0U);
    if (vsyncSeen) {
        LCD_CAM.lc_dma_int_clr.lcd_vsync_int_clr = 1U;
        gSync.vsyncCount = gSync.vsyncCount + 1U;
    }

    const int64_t dtNs = nowNs - gSync.prevEofNs;
    const int64_t expectedVblankGapNs = gSync.vblankNs + gSync.chunkNs;
    int64_t gapErrNs = dtNs - expectedVblankGapNs;
    if (gapErrNs < 0) gapErrNs = -gapErrNs;
    if (vsyncSeen && bbIdx == 0 && gSync.prevBbIdx == 1 && gapErrNs < 300000LL) {
        gSync.frameRow0Ns = nowNs - gSync.chunkNs;
        gSync.frameLocked = true;
    }

    // 3. Compute exact hardware-phase-locked chunkToFill (0..9)
    uint32_t chunkToFill = gSync.seqChunk;
    if (gSync.frameLocked) {
        while ((nowNs - gSync.frameRow0Ns) >= gSync.framePeriodNs) {
            gSync.frameRow0Ns += gSync.framePeriodNs;
        }
        const int64_t elapsedNs = nowNs - gSync.frameRow0Ns;
        constexpr int64_t kJitterTolNs = 250000LL;
        int64_t bestAgeNs = gSync.framePeriodNs + 1LL;
        uint32_t bestK = static_cast<uint32_t>(bbIdx);
        for (uint32_t m = 0; m < (NUM_BOUNCE_CHUNKS / 2U); ++m) {
            const uint32_t candK = static_cast<uint32_t>(bbIdx) + (m * 2U);
            const int64_t tEofNs = static_cast<int64_t>(candK + 1U) * gSync.chunkNs;
            int64_t ageNs = (elapsedNs + kJitterTolNs) - tEofNs;
            if (ageNs < 0) ageNs += gSync.framePeriodNs;
            if (ageNs >= gSync.framePeriodNs) ageNs -= gSync.framePeriodNs;
            if (ageNs < bestAgeNs) {
                bestAgeNs = ageNs;
                bestK = candK;
            }
        }
        chunkToFill = bestK + 2U;
        if (chunkToFill >= NUM_BOUNCE_CHUNKS) {
            chunkToFill -= NUM_BOUNCE_CHUNKS;
        }
        if (chunkToFill != gSync.seqChunk) {
            gSync.phaseResyncCount = gSync.phaseResyncCount + 1U;
            gSync.lastResyncFromChunk = static_cast<int32_t>(gSync.seqChunk);
            gSync.lastResyncToChunk = static_cast<int32_t>(chunkToFill);
        }
    }

    // 4. Atomic tear-free PSRAM framebuffer latch at chunk 0
    if (chunkToFill == 0U || chunkToFill < gSync.lastFilledChunk) {
        gSync.isrReadingFbIdx = gSync.latestReadyFbIdx;
    }
    gSync.lastFilledChunk = chunkToFill;

    const uint8_t fbIdx = gSync.isrReadingFbIdx;
    const bool skipPsram = gSync.screenBlanked || gSync.flashPaused;
    if (!skipPsram) {
        const uint8_t* srcPtr = reinterpret_cast<const uint8_t*>(gSync.psramFbs[fbIdx]) + (chunkToFill * BB_BYTES);
        std::memcpy(targetBuf, srcPtr, BB_BYTES);
    }

    uint32_t nextSeq = chunkToFill + 1U;
    if (nextSeq >= NUM_BOUNCE_CHUNKS) {
        nextSeq = 0U;
    }
    gSync.seqChunk = nextSeq;
    gSync.prevBbIdx = bbIdx;
    gSync.prevEofNs = nowNs;
    gSync.eofCount = gSync.eofCount + 1U;

    if (!skipPsram) {
        const uint8_t nextFbIdx = (nextSeq == 0U) ? gSync.latestReadyFbIdx : fbIdx;
        const uint32_t preloadAddr = reinterpret_cast<uint32_t>(gSync.psramFbs[nextFbIdx]) + (nextSeq * BB_BYTES);
        (void)Cache_Start_DCache_Preload(preloadAddr, 16384U, 0U);
    }
    return false;
}

String sanitizeAscii(const String& raw) {
    String s = raw;
    s.replace("\xC3\x97", "x");   // '×'
    s.replace("\xC2\xB0", "deg"); // '°'
    s.replace("\xC2\xBA", "deg"); // 'º'
    s.replace("\xC3\x98", "D");   // 'Ø'
    s.replace("\xC3\xB8", "d");   // 'ø'
    s.replace("\xC2\xB1", "+/-"); // '±'
    s.replace("\xE2\x80\x93", "-");
    s.replace("\xE2\x80\x94", "-");
    s.replace("\xC2\xB7", "-");
    return s;
}

String truncateStr(const String& raw, size_t maxChars) {
    String s = sanitizeAscii(raw);
    if (s.length() <= maxChars) return s;
    if (maxChars <= 2) return s.substring(0, maxChars);
    return s.substring(0, maxChars - 2) + "..";
}

String formatDurationCompact(int totalSec, bool withSpace = false) {
    if (totalSec < 0) totalSec = 0;
    const int h = totalSec / 3600;
    const int m = (totalSec % 3600) / 60;
    const int s = totalSec % 60;
    char buf[28];
    if (h > 0) {
        std::snprintf(buf, sizeof(buf), withSpace ? "%dh %02dm" : "%dh%02dm", h, m);
    } else if (m > 0) {
        std::snprintf(buf, sizeof(buf), withSpace ? "%dm %02ds" : "%dm%02ds", m, s);
    } else {
        std::snprintf(buf, sizeof(buf), "%ds", s);
    }
    return String(buf);
}

int16_t textInkWidth(size_t len, uint8_t size) {
    if (len == 0) return 0;
    return static_cast<int16_t>(len) * 6 * static_cast<int16_t>(size) - static_cast<int16_t>(size);
}

void splitIntoTwoLines(const String& raw, size_t maxCols, String& line1, String& line2) {
    String s = sanitizeAscii(raw);
    s.trim();
    if (s.length() <= maxCols) {
        line1 = s;
        line2 = "";
        return;
    }

    int splitPos = -1;
    const int minBreak = static_cast<int>(maxCols / 2);
    for (int i = static_cast<int>(maxCols); i >= minBreak; --i) {
        const char c = s.charAt(static_cast<unsigned int>(i));
        if (c == ' ') {
            splitPos = i;
            break;
        }
    }
    if (splitPos >= minBreak) {
        line1 = s.substring(0, static_cast<unsigned int>(splitPos));
        line1.trim();
        String rest = s.substring(static_cast<unsigned int>(splitPos + 1));
        rest.trim();
        line2 = truncateStr(rest, maxCols);
        return;
    }

    for (int i = static_cast<int>(maxCols) - 1; i >= minBreak; --i) {
        const char c = s.charAt(static_cast<unsigned int>(i));
        if (c == '-' || c == '/') {
            line1 = s.substring(0, static_cast<unsigned int>(i + 1));
            String rest = s.substring(static_cast<unsigned int>(i + 1));
            rest.trim();
            line2 = truncateStr(rest, maxCols);
            return;
        }
    }

    line1 = s.substring(0, static_cast<unsigned int>(maxCols));
    String rest = s.substring(static_cast<unsigned int>(maxCols));
    rest.trim();
    line2 = truncateStr(rest, maxCols);
}

void drawCard(int16_t x, int16_t y, int16_t w, int16_t h, uint16_t fill, uint16_t border) {
    canvas->fillRoundRect(x, y, w, h, 10, fill);
    canvas->drawRoundRect(x, y, w, h, 10, border);
}

void drawRightText(const String& txt, int16_t rightX, int16_t y, uint8_t size, uint16_t col) {
    if (txt.length() == 0) return;
    canvas->setTextSize(size);
    canvas->setTextColor(col);
    const int16_t w = textInkWidth(txt.length(), size);
    canvas->setCursor(rightX - w, y);
    canvas->print(txt);
}

void drawPairedPipeRow(
    int16_t x,
    int16_t y,
    uint8_t size,
    const String& leftTxt,
    uint16_t leftCol,
    const String& rightTxt,
    uint16_t rightCol,
    uint16_t sepCol = COL_MUTED
) {
    const int16_t charAdv = static_cast<int16_t>(6 * size);
    canvas->setTextSize(size);

    int16_t curX = x;
    if (leftTxt.length() > 0) {
        canvas->setTextColor(leftCol);
        canvas->setCursor(curX, y);
        canvas->print(leftTxt);
        curX = static_cast<int16_t>(curX + static_cast<int16_t>(leftTxt.length()) * charAdv);
    }

    canvas->setTextColor(sepCol);
    canvas->setCursor(curX, y);
    canvas->print("|");
    curX = static_cast<int16_t>(curX + charAdv);

    if (rightTxt.length() > 0) {
        canvas->setTextColor(rightCol);
        canvas->setCursor(curX, y);
        canvas->print(rightTxt);
    }
}

uint64_t fnvMixBytes(uint64_t h, const void* ptr, size_t len) {
    const uint8_t* p = static_cast<const uint8_t*>(ptr);
    for (size_t i = 0; i < len; ++i) {
        h ^= p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

uint64_t fnvMixStr(uint64_t h, const String& s) {
    h = fnvMixBytes(h, s.c_str(), s.length());
    const uint8_t sep = 0xFF;
    return fnvMixBytes(h, &sep, 1);
}

uint64_t hashSnapshot(const UiSnapshot& snap) {
    uint64_t h = 14695981039346656037ULL;
    auto mixVal = [&](auto v) { h = fnvMixBytes(h, &v, sizeof(v)); };
    mixVal(currentRotation);
    mixVal(snap.wifiConnected);
    mixVal(snap.apMode);
    h = fnvMixStr(h, snap.apIp);
    h = fnvMixStr(h, snap.apPass);
    mixVal(snap.usbConnected);
    mixVal(snap.batteryPct);
    mixVal(snap.z1Connected);
    mixVal(snap.z1Searching);
    mixVal(snap.sdBackoff);
    mixVal(snap.monOnline);
    mixVal(snap.jobLoaded);
    h = fnvMixStr(h, snap.effectiveState);
    mixVal(static_cast<int32_t>(snap.overallPct * 10.0f));
    mixVal(snap.activeTool);
    mixVal(snap.feedOvPct);
    mixVal(snap.spindleOvPct);
    h = fnvMixStr(h, snap.jobTitle);
    h = fnvMixStr(h, snap.opName);
    h = fnvMixStr(h, snap.activeToolName);
    mixVal(snap.remSec);
    h = fnvMixStr(h, snap.currentWallStr);
    h = fnvMixStr(h, snap.jobFinishWallStr);
    mixVal(snap.tcWait);
    mixVal(snap.tcHas);
    mixVal(snap.tcEtaSec);
    mixVal(snap.tcTool);
    h = fnvMixStr(h, snap.tcName);
    mixVal(snap.tcLeft);
    h = fnvMixStr(h, snap.tcFinishWallStr);
    mixVal(snap.xferActive);
    if (snap.xferActive) {
        h = fnvMixStr(h, snap.xferDirection);
        h = fnvMixStr(h, snap.xferStage);
        h = fnvMixStr(h, snap.xferFilename);
        mixVal(static_cast<int32_t>(snap.xferPct * 10.0f));
        mixVal(snap.xferBytesDone);
        mixVal(snap.xferBytesTotal);
    }
    mixVal(static_cast<uint32_t>(snap.tools.size()));
    for (const auto& t : snap.tools) {
        mixVal(t.toolNumber);
        h = fnvMixStr(h, t.toolName);
        mixVal(t.opCount);
        h = fnvMixStr(h, t.status);
        mixVal(t.stageDurationSec);
        mixVal(t.stageRemSec);
        mixVal(t.swapEtaSec);
        h = fnvMixStr(h, t.swapWallStr);
        h = fnvMixStr(h, t.endWallStr);
    }
    mixVal(static_cast<uint32_t>(snap.segments.size()));
    for (const auto& seg : snap.segments) {
        mixVal(seg.toolNumber);
        mixVal(seg.requiresToolChange);
        mixVal(static_cast<int32_t>(seg.progressPct * 10.0f));
        h = fnvMixStr(h, seg.status);
    }
    return h;
}

bool ensurePsramFramebuffers() {
    for (int i = 0; i < 2; ++i) {
        if (!gSync.psramFbs[i]) {
            gSync.psramFbs[i] = static_cast<uint16_t*>(
                heap_caps_aligned_calloc(64, 1, FB_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
            if (!gSync.psramFbs[i]) {
                Serial.println("[LCD] Failed to allocate aligned Octal PSRAM framebuffer!");
                return false;
            }
            Cache_WriteBack_Addr(reinterpret_cast<uint32_t>(gSync.psramFbs[i]), FB_BYTES);
        }
    }
    return true;
}

void rotateCanvasIntoBuffer(uint16_t* dstFb) {
    if (!canvas || !dstFb) return;
    uint16_t* src = canvas->getFramebuffer();
    if (!src) return;
    if (currentRotation == 1) {
        gfx_draw_bitmap_to_framebuffer_rotate_1(
            src, SCREEN_W, SCREEN_H, dstFb, 0, 0, PANEL_V_RES, PANEL_H_RES);
    } else {
        gfx_draw_bitmap_to_framebuffer_rotate_3(
            src, SCREEN_W, SCREEN_H, dstFb, 0, 0, PANEL_V_RES, PANEL_H_RES);
    }
    Cache_WriteBack_Addr(reinterpret_cast<uint32_t>(dstFb), FB_BYTES);
}

void flushCanvasToRgb() {
    if (!canvas || !gSync.psramFbs[0] || !gSync.psramFbs[1]) return;

    if (rgbPanelHandle) {
        const uint32_t startMs = millis();
        while (gSync.isrReadingFbIdx != gSync.latestReadyFbIdx && (millis() - startMs) < 30U) {
            delay(1);
        }
    }

    const uint8_t backIdx = static_cast<uint8_t>(gSync.latestReadyFbIdx ^ 1U);
    rotateCanvasIntoBuffer(gSync.psramFbs[backIdx]);
    gSync.latestReadyFbIdx = backIdx;
}

bool startRgbPanelHardware() {
    if (rgbPanelHandle) return true;
    if (!ensurePsramFramebuffers()) return false;

    if (canvas && canvas->getFramebuffer()) {
        const uint8_t readyIdx = gSync.latestReadyFbIdx & 1U;
        rotateCanvasIntoBuffer(gSync.psramFbs[readyIdx]);
        gSync.latestReadyFbIdx = readyIdx;
        gSync.isrReadingFbIdx = readyIdx;
    }

    esp_lcd_rgb_panel_config_t rgb_config = {};
    rgb_config.clk_src = LCD_CLK_SRC_DEFAULT;
    rgb_config.dma_burst_size = 64;
    rgb_config.bounce_buffer_size_px = BOUNCE_BUFFER_PX;
    rgb_config.num_fbs = 0;
    rgb_config.data_width = 16;
    rgb_config.bits_per_pixel = 16;
    rgb_config.de_gpio_num = PIN_RGB_DE;
    rgb_config.pclk_gpio_num = PIN_RGB_PCLK;
    rgb_config.vsync_gpio_num = PIN_RGB_VSYNC;
    rgb_config.hsync_gpio_num = PIN_RGB_HSYNC;
    rgb_config.disp_gpio_num = -1;
    rgb_config.flags.no_fb = 1;

    rgb_config.data_gpio_nums[0] = 21;  // B0
    rgb_config.data_gpio_nums[1] = 5;   // B1
    rgb_config.data_gpio_nums[2] = 45;  // B2
    rgb_config.data_gpio_nums[3] = 48;  // B3
    rgb_config.data_gpio_nums[4] = 47;  // B4
    rgb_config.data_gpio_nums[5] = 14;  // G0
    rgb_config.data_gpio_nums[6] = 13;  // G1
    rgb_config.data_gpio_nums[7] = 12;  // G2
    rgb_config.data_gpio_nums[8] = 11;  // G3
    rgb_config.data_gpio_nums[9] = 10;  // G4
    rgb_config.data_gpio_nums[10] = 9;  // G5
    rgb_config.data_gpio_nums[11] = 17; // R0
    rgb_config.data_gpio_nums[12] = 46; // R1
    rgb_config.data_gpio_nums[13] = 3;  // R2
    rgb_config.data_gpio_nums[14] = 8;  // R3
    rgb_config.data_gpio_nums[15] = 18; // R4

    rgb_config.timings.pclk_hz = currentPclkHz;
    rgb_config.timings.h_res = PANEL_H_RES;
    rgb_config.timings.v_res = PANEL_V_RES;
    rgb_config.timings.hsync_back_porch = HSYNC_BACK_PORCH;
    rgb_config.timings.hsync_front_porch = HSYNC_FRONT_PORCH;
    rgb_config.timings.hsync_pulse_width = HSYNC_PULSE_WIDTH;
    rgb_config.timings.vsync_back_porch = VSYNC_BACK_PORCH;
    rgb_config.timings.vsync_front_porch = VSYNC_FRONT_PORCH;
    rgb_config.timings.vsync_pulse_width = VSYNC_PULSE_WIDTH;
    rgb_config.timings.flags.hsync_idle_low = 0;
    rgb_config.timings.flags.vsync_idle_low = 0;
    rgb_config.timings.flags.de_idle_high = 0;
    rgb_config.timings.flags.pclk_active_neg = 0;
    rgb_config.timings.flags.pclk_idle_high = 0;

    if (esp_lcd_new_rgb_panel(&rgb_config, &rgbPanelHandle) != ESP_OK || !rgbPanelHandle) {
        Serial.println("[LCD] esp_lcd_new_rgb_panel failed!");
        rgbPanelHandle = nullptr;
        return false;
    }

    gSync.gdmaCh = -1;
    for (int ch = 0; ch < 5; ++ch) {
        if (GDMA.channel[ch].out.peri_sel.sel == 5U) {
            gSync.gdmaCh = ch;
            break;
        }
    }
    gSync.isrCore = static_cast<int32_t>(xPortGetCoreID());
    gSync.bbBufs[0] = nullptr;
    gSync.bbBufs[1] = nullptr;
    gSync.prefillCount = 0U;
    gSync.seqChunk = 0U;
    gSync.lastFilledChunk = 0U;
    gSync.prevBbIdx = 1;
    gSync.prevSwParityMismatch = 0;
    gSync.frameLocked = false;
    updateSyncTimingFromPclk(currentPclkHz);

    esp_lcd_rgb_panel_event_callbacks_t cbs = {};
    cbs.on_bounce_empty = onBounceEmptyIsr;
    ESP_ERROR_CHECK(esp_lcd_rgb_panel_register_event_callbacks(rgbPanelHandle, &cbs, nullptr));

    LCD_CAM.lc_dma_int_clr.val = 0x03U;
    ESP_ERROR_CHECK(esp_lcd_panel_reset(rgbPanelHandle));
    ESP_ERROR_CHECK(esp_lcd_panel_init(rgbPanelHandle));

    LCD_CAM.lc_dma_int_ena.val = 0U;
    LCD_CAM.lc_dma_int_clr.val = 0x03U;

    updateSyncTimingFromPclk(computeActualHardwarePclkHz(currentPclkHz));
    return true;
}

// Draw the two minimal stacked status dots in the bottom-right corner (NO text labels):
// - Top dot (PC z1-monitor link): Blue when online, Orange when offline/stale
// - Bottom dot (Z1 :2222 link):   Green when connected (Run/Idle), Amber on Hold/Tool/SD/Searching, Red when disconnected/Alarm
void drawCornerStatusDots(const UiSnapshot& snap, bool isToolWait, const String& stLow) {
    constexpr int16_t kDotX = 802;
    constexpr int16_t kTopDotY = 283;
    constexpr int16_t kBotDotY = 305;
    constexpr int16_t kDotR = 6;

    const uint16_t pcCol = snap.monOnline ? COL_BLUE : COL_ORANGE;

    uint16_t machCol = COL_RED;
    if (stLow == "alarm") {
        machCol = COL_RED;
    } else if (!snap.z1Connected) {
        machCol = snap.z1Searching ? COL_AMBER : COL_RED;
    } else if (snap.sdBackoff || isToolWait || stLow == "hold" || stLow == "pause" || stLow == "door") {
        machCol = COL_AMBER;
    } else {
        machCol = COL_GREEN;
    }

    canvas->fillCircle(kDotX, kTopDotY, kDotR, pcCol);
    canvas->drawCircle(kDotX, kTopDotY, kDotR + 1, COL_BORDER);

    canvas->fillCircle(kDotX, kBotDotY, kDotR, machCol);
    canvas->drawCircle(kDotX, kBotDotY, kDotR + 1, COL_BORDER);
}

// Crisp vector USB / Battery indicator aligned to rightX (TextSize(2) = 14 px tall):
// - On USB power: rounded badge with lightning bolt + "USB" (58 px wide)
// - On Battery:   vector 1S LiPo battery icon with proportional fill bar + "<pct>%"
// Returns the leftmost X coordinate occupied by the indicator so adjacent header text leaves clean margin.
int16_t drawPowerIndicator(int16_t rightX, int16_t textY, const UiSnapshot& snap) {
    if (snap.usbConnected) {
        constexpr int16_t pillW = 58;
        constexpr int16_t pillH = 22;
        const int16_t pillX = static_cast<int16_t>(rightX - pillW);
        const int16_t pillY = static_cast<int16_t>(textY - 4);
        canvas->fillRoundRect(pillX, pillY, pillW, pillH, 5, COL_ROW_ALT);
        canvas->drawRoundRect(pillX, pillY, pillW, pillH, 5, COL_CYAN);

        const int16_t bx = static_cast<int16_t>(pillX + 6);
        const int16_t by = textY;
        canvas->fillTriangle(bx + 5, by, bx, by + 7, bx + 4, by + 7, COL_GREEN);
        canvas->fillTriangle(bx + 3, by + 6, bx + 7, by + 6, bx + 2, by + 13, COL_GREEN);

        canvas->setTextSize(2);
        canvas->setTextColor(COL_CYAN);
        canvas->setCursor(static_cast<int16_t>(pillX + 18), textY);
        canvas->print("USB");
        return pillX;
    }

    const int pct = constrain(snap.batteryPct, 0, 100);
    const uint16_t fillCol = (pct <= 15) ? COL_RED : ((pct <= 30) ? COL_AMBER : COL_GREEN);
    const uint16_t txtCol = (pct <= 15) ? COL_RED : ((pct <= 30) ? COL_AMBER : COL_TEXT);

    const String pctStr = String(pct) + "%";
    const int16_t pctW = textInkWidth(pctStr.length(), 2);
    const int16_t pctX = static_cast<int16_t>(rightX - pctW);
    canvas->setTextSize(2);
    canvas->setTextColor(txtCol);
    canvas->setCursor(pctX, textY);
    canvas->print(pctStr);

    constexpr int16_t bodyW = 24;
    constexpr int16_t bodyH = 14;
    constexpr int16_t nubW = 3;
    const int16_t iconX = static_cast<int16_t>(pctX - 6 - (bodyW + nubW));
    canvas->drawRoundRect(iconX, textY, bodyW, bodyH, 2, COL_SUB);
    canvas->fillRect(static_cast<int16_t>(iconX + bodyW), static_cast<int16_t>(textY + 4), nubW, 6, COL_SUB);

    const int16_t fillW = static_cast<int16_t>(
        (pct <= 0) ? 0 : std::max<int>(2, static_cast<int>(std::lround((18.0f * static_cast<float>(pct)) / 100.0f))));
    if (fillW > 0) {
        canvas->fillRect(static_cast<int16_t>(iconX + 3), static_cast<int16_t>(textY + 3), fillW, 8, fillCol);
    }
    return iconX;
}

// E-Ink sleep-screen inspired segmented timeline bar with proportional durations,
// completed hatch/tint, active fill + playhead cursor, vertical tool-change markers,
// and non-overlapping T<n> callout pills + completion time above the bar.
void drawAnnotatedTimelineBar(const UiSnapshot& snap, bool isToolWait, const String& stLow) {
    constexpr int16_t barX = 10;
    constexpr int16_t barY = 299;
    constexpr int16_t barW = 772;
    constexpr int16_t barH = 13;

    canvas->fillRect(barX, barY, barW, barH, COL_BAR_BG);

    const uint16_t activeFillCol = isToolWait
        ? COL_RED
        : ((stLow == "hold" || stLow == "pause") ? COL_AMBER : COL_GREEN);

    // Build segment list (fallback to tools[] if segments[] empty)
    std::vector<TimelineSegView> segs = snap.segments;
    if (segs.empty() && !snap.tools.empty()) {
        for (size_t i = 0; i < snap.tools.size(); ++i) {
            TimelineSegView sv;
            sv.toolNumber = snap.tools[i].toolNumber;
            sv.requiresToolChange = (i > 0);
            sv.weightSec = static_cast<float>(std::max(1, snap.tools[i].stageDurationSec));
            sv.progressPct = 0.0f;
            sv.status = snap.tools[i].status;
            if (sv.status == "completed") {
                sv.progressPct = 100.0f;
            } else if (sv.status == "active" && snap.tools[i].stageDurationSec > 0) {
                const int done = std::max(0, snap.tools[i].stageDurationSec - snap.tools[i].stageRemSec);
                sv.progressPct = (100.0f * static_cast<float>(done)) /
                                 static_cast<float>(snap.tools[i].stageDurationSec);
            }
            segs.push_back(sv);
        }
    }

    struct CalloutFlag {
        int16_t fx;
        int toolNum;
        bool isInitial;
        bool isUrgent;
    };
    std::vector<CalloutFlag> flags;

    int16_t playheadX = -1;

    if (!segs.empty()) {
        const size_t n = segs.size();
        float totalWeight = 0.0f;
        for (const auto& s : segs) {
            totalWeight += std::max(0.05f, s.weightSec);
        }

        const int16_t minSegPx = static_cast<int16_t>(
            std::min<int>(18, std::max<int>(6, barW / static_cast<int>(std::max<size_t>(1, 2 * n)))));
        const int16_t remPx = std::max<int16_t>(0, static_cast<int16_t>(barW - minSegPx * static_cast<int16_t>(n)));

        std::vector<int16_t> wPx(n, minSegPx);
        int16_t sumPx = 0;
        for (size_t i = 0; i < n; ++i) {
            const float w = std::max(0.05f, segs[i].weightSec);
            wPx[i] = static_cast<int16_t>(minSegPx + std::lround((w / totalWeight) * remPx));
            sumPx = static_cast<int16_t>(sumPx + wPx[i]);
        }
        wPx[n - 1] = static_cast<int16_t>(wPx[n - 1] + (barW - sumPx));

        // Initial starting tool callout at barX if known
        if (segs[0].toolNumber >= 0) {
            flags.push_back({barX, segs[0].toolNumber, true, false});
        }

        int16_t curX = barX;
        for (size_t i = 0; i < n; ++i) {
            const int16_t sx0 = curX;
            const int16_t sx1 = (i + 1 == n) ? static_cast<int16_t>(barX + barW) : static_cast<int16_t>(curX + wPx[i]);
            curX = sx1;
            const int16_t innerW = static_cast<int16_t>(sx1 - sx0 - 2);

            if (innerW > 0) {
                if (segs[i].status == "completed") {
                    canvas->fillRect(sx0 + 1, barY + 2, innerW, barH - 4, COL_DONE_FILL);
                    for (int16_t hx = static_cast<int16_t>(sx0 + 2); hx < sx1 - 1; hx += 6) {
                        canvas->drawFastVLine(hx, barY + 3, barH - 6, COL_GREEN);
                    }
                } else if (segs[i].status == "active" || segs[i].status == "waiting_tool") {
                    const float pct = constrain(segs[i].progressPct, 0.0f, 100.0f);
                    const int16_t fillW = static_cast<int16_t>(std::lround((innerW * pct) / 100.0f));
                    if (fillW > 0) {
                        canvas->fillRect(sx0 + 1, barY + 2, fillW, barH - 4, activeFillCol);
                    }
                    playheadX = constrain(static_cast<int16_t>(sx0 + 1 + fillW),
                                          static_cast<int16_t>(barX + 1),
                                          static_cast<int16_t>(barX + barW - 2));
                }
            }

            if (i > 0) {
                const bool isTc = segs[i].requiresToolChange || (segs[i].toolNumber != segs[i - 1].toolNumber);
                canvas->fillRect(sx0 - 1, barY + 1, 2, barH - 2, isTc ? COL_AMBER : COL_BORDER);
                if (isTc) {
                    const bool urgent = (segs[i].status == "waiting_tool");
                    flags.push_back({sx0, segs[i].toolNumber, false, urgent});
                }
            }
        }

        // If job is partway through by overallPct and no segment reported "active" (e.g. Idle/Hold),
        // still place playhead cursor when overallPct > 0
        if (playheadX < 0 && snap.overallPct > 0.1f && snap.overallPct < 99.9f) {
            const int16_t fillW = static_cast<int16_t>(std::lround(((barW - 4) * constrain(snap.overallPct, 0.0f, 100.0f)) / 100.0f));
            playheadX = static_cast<int16_t>(barX + 2 + fillW);
        }
    } else {
        // Simple overall progress fill fallback when standalone without PC timeline
        const float pct = constrain(snap.overallPct, 0.0f, 100.0f);
        const int16_t fillW = static_cast<int16_t>(std::lround(((barW - 4) * pct) / 100.0f));
        if (fillW > 0) {
            canvas->fillRect(barX + 2, barY + 2, fillW, barH - 4, activeFillCol);
            playheadX = static_cast<int16_t>(barX + 2 + fillW);
        }
        if (snap.activeTool >= 0) {
            flags.push_back({barX, snap.activeTool, true, false});
        }
    }

    canvas->drawRect(barX, barY, barW, barH, COL_BORDER);
    canvas->drawRect(barX + 1, barY + 1, barW - 2, barH - 2, COL_BORDER);

    if (playheadX >= 0) {
        canvas->fillRect(playheadX - 1, barY - 3, 3, barH + 6, COL_TEXT);
    }

    // Reserve right-side clearance for larger end-of-timeline label before clamping T<n> pills
    String rightCap;
    if (snap.jobFinishWallStr.length() > 0 && snap.remSec > 0) {
        rightCap = "End " + snap.jobFinishWallStr;
    } else if (snap.jobLoaded) {
        char pbuf[16];
        std::snprintf(pbuf, sizeof(pbuf), "%.0f%%", snap.overallPct);
        rightCap = String(pbuf);
    }
    const int16_t rightCapW = textInkWidth(rightCap.length(), 2);
    const int16_t maxPillRight = (rightCapW > 0)
        ? static_cast<int16_t>(barX + barW - rightCapW - 16)
        : static_cast<int16_t>(barX + barW);

    // Draw T<n> callout pills + vertical tick stems above the timeline bar
    constexpr int16_t pillH = 20;
    constexpr int16_t pillY = 274; // 5 px stem gap above barY = 299
    int16_t lastFlagRight = barX;
    for (const auto& f : flags) {
        String lbl = (f.toolNum >= 0) ? ("T" + String(f.toolNum)) : String("TC");
        const int16_t inkW = textInkWidth(lbl.length(), 2);
        const int16_t pillW = static_cast<int16_t>(inkW + 10);

        const uint16_t stemCol = f.isUrgent ? COL_RED : (f.isInitial ? COL_CYAN : COL_AMBER);
        if (lastFlagRight + pillW > maxPillRight) {
            // Even if pills pack tightly, still draw the segment tick marker at exact fx
            if (!f.isInitial) {
                canvas->fillRect(f.fx - 1, barY - 3, 2, barH + 3, stemCol);
            }
            continue;
        }

        int16_t targetX = f.isInitial ? barX : static_cast<int16_t>(f.fx - pillW / 2);
        int16_t tx = std::max<int16_t>(lastFlagRight,
                                       std::min<int16_t>(static_cast<int16_t>(maxPillRight - pillW), targetX));
        lastFlagRight = static_cast<int16_t>(tx + pillW + 5);

        if (f.isInitial) {
            canvas->fillRect(barX, pillY + pillH, 2, barY - (pillY + pillH), stemCol);
        } else if (f.fx >= tx + 2 && f.fx <= tx + pillW - 2) {
            canvas->fillRect(f.fx - 1, pillY + pillH, 2, (barY + barH) - (pillY + pillH), stemCol);
        } else {
            const int16_t pxMid = static_cast<int16_t>(tx + pillW / 2);
            const int16_t jogY = static_cast<int16_t>(pillY + pillH + 2);
            canvas->fillRect(pxMid - 1, pillY + pillH, 2, 3, stemCol);
            const int16_t jx0 = std::min<int16_t>(pxMid, f.fx);
            const int16_t jx1 = std::max<int16_t>(pxMid, f.fx);
            canvas->fillRect(jx0, jogY, static_cast<int16_t>(jx1 - jx0 + 1), 2, stemCol);
            canvas->fillRect(f.fx - 1, jogY, 2, (barY + barH) - jogY, stemCol);
        }

        const int16_t textX = static_cast<int16_t>(tx + (pillW - inkW) / 2);
        const int16_t textY = static_cast<int16_t>(pillY + (pillH - 14) / 2);
        if (f.isInitial) {
            canvas->fillRoundRect(tx, pillY, pillW, pillH, 4, COL_CARD);
            canvas->drawRoundRect(tx, pillY, pillW, pillH, 4, stemCol);
            canvas->setTextSize(2);
            canvas->setTextColor(stemCol);
            canvas->setCursor(textX, textY);
            canvas->print(lbl);
        } else {
            canvas->fillRoundRect(tx, pillY, pillW, pillH, 4, stemCol);
            canvas->setTextSize(2);
            canvas->setTextColor(f.isUrgent ? COL_TEXT : COL_BG);
            canvas->setCursor(textX, textY);
            canvas->print(lbl);
        }
    }

    // Larger right-aligned finish label above timeline bar (clear of status dots at x=802)
    if (rightCap.length() > 0 && (barX + barW - rightCapW) >= lastFlagRight) {
        drawRightText(rightCap, barX + barW, 277, 2, COL_SUB);
    }
}

String formatBytesCompactPendant(uint32_t bytes) {
    char buf[24];
    if (bytes >= 1048576U) {
        std::snprintf(buf, sizeof(buf), "%.2fMB", static_cast<double>(bytes) / 1048576.0);
    } else if (bytes >= 1024U) {
        std::snprintf(buf, sizeof(buf), "%.0fKB", static_cast<double>(bytes) / 1024.0);
    } else {
        std::snprintf(buf, sizeof(buf), "%uB", static_cast<unsigned>(bytes));
    }
    return String(buf);
}

// Crisp bottom-bar live SD Upload/Download progress banner (x: 6..786, y: 268..315, clears corner dots at x=802)
void drawTransferBannerBar(const UiSnapshot& snap) {
    constexpr int16_t boxX = 6;
    constexpr int16_t boxY = 268;
    constexpr int16_t boxW = 780;
    constexpr int16_t boxH = 48;

    String dirLow = snap.xferDirection;
    dirLow.toLowerCase();
    String stageLow = snap.xferStage;
    stageLow.toLowerCase();
    const bool isUpload = (dirLow == "upload" || dirLow == "ul");

    const char* badgeLbl = "DOWNLOADING";
    uint16_t accentCol = COL_CYAN;
    if (stageLow == "checking_md5") {
        badgeLbl = "CHECKING MD5";
        accentCol = COL_AMBER;
    } else if (stageLow == "starting") {
        badgeLbl = "STARTING JOB";
        accentCol = COL_GREEN;
    } else if (isUpload || stageLow == "uploading") {
        badgeLbl = "UPLOADING";
        accentCol = COL_AMBER;
    }

    canvas->fillRoundRect(boxX, boxY, boxW, boxH, 7, COL_CARD);
    canvas->drawRoundRect(boxX, boxY, boxW, boxH, 7, accentCol);

    // Direction/stage pill on left
    const String badgeStr(badgeLbl);
    const int16_t badgeInkW = textInkWidth(badgeStr.length(), 2);
    const int16_t pillW = static_cast<int16_t>(badgeInkW + 12);
    const int16_t pillX = static_cast<int16_t>(boxX + 6);
    const int16_t pillY = static_cast<int16_t>(boxY + 4);
    constexpr int16_t pillH = 22;
    canvas->fillRoundRect(pillX, pillY, pillW, pillH, 5, accentCol);
    canvas->setTextSize(2);
    canvas->setTextColor(COL_BG);
    canvas->setCursor(static_cast<int16_t>(pillX + 6), static_cast<int16_t>(pillY + 4));
    canvas->print(badgeStr);

    // Right side: percentage + transferred/total bytes
    const float pctClamped = constrain(snap.xferPct, 0.0f, 100.0f);
    char rightBuf[48];
    if (snap.xferBytesTotal > 0U) {
        if (snap.xferBytesTotal >= 1048576U) {
            std::snprintf(rightBuf, sizeof(rightBuf), "%.0f%% %.2f/%.2fMB",
                          pctClamped,
                          static_cast<double>(snap.xferBytesDone) / 1048576.0,
                          static_cast<double>(snap.xferBytesTotal) / 1048576.0);
        } else {
            std::snprintf(rightBuf, sizeof(rightBuf), "%.0f%% %s/%s",
                          pctClamped,
                          formatBytesCompactPendant(snap.xferBytesDone).c_str(),
                          formatBytesCompactPendant(snap.xferBytesTotal).c_str());
        }
    } else {
        std::snprintf(rightBuf, sizeof(rightBuf), "%.0f%%", pctClamped);
    }
    const String rightStr(rightBuf);
    const int16_t rightX = static_cast<int16_t>(boxX + boxW - 8);
    const int16_t rightW = textInkWidth(rightStr.length(), 2);
    drawRightText(rightStr, rightX, static_cast<int16_t>(boxY + 8), 2, accentCol);

    // Filename in the middle
    const int16_t fileX = static_cast<int16_t>(pillX + pillW + 8);
    const int16_t availPx = static_cast<int16_t>((rightX - rightW) - fileX - 8);
    if (availPx >= 24) {
        const size_t maxCols = static_cast<size_t>(availPx / 12);
        String fname = snap.xferFilename.length() > 0 ? sanitizeAscii(snap.xferFilename) : String("SD Transfer");
        canvas->setTextSize(2);
        canvas->setTextColor(COL_TEXT);
        canvas->setCursor(fileX, static_cast<int16_t>(boxY + 8));
        canvas->print(truncateStr(fname, maxCols));
    }

    // Crisp full-width progress bar along bottom of banner
    constexpr int16_t barX = boxX + 8;
    constexpr int16_t barY = boxY + 31;
    constexpr int16_t barW = boxW - 16;
    constexpr int16_t barH = 12;
    canvas->fillRoundRect(barX, barY, barW, barH, 4, COL_BAR_BG);
    const int16_t fillW = static_cast<int16_t>(std::lround(((barW - 2) * pctClamped) / 100.0f));
    if (fillW > 2) {
        canvas->fillRoundRect(barX + 1, barY + 1, fillW, barH - 2, 3, accentCol);
    }
    canvas->drawRoundRect(barX, barY, barW, barH, 4, COL_BORDER);
}

} // namespace

String cleanJobTitleStr(const String& raw) {
    String s = sanitizeAscii(raw);
    s.trim();
    const char* exts[] = {".nc", ".gcode", ".ngc", ".tap", ".cnc"};
    String low = s;
    low.toLowerCase();
    for (const char* ext : exts) {
        const size_t elen = std::strlen(ext);
        if (low.length() > elen && low.endsWith(ext)) {
            s = s.substring(0, s.length() - elen);
            s.trim();
            break;
        }
    }
    return s;
}

String cleanToolOrOpStr(const String& raw) {
    String s = sanitizeAscii(raw);
    s.trim();
    // Strip leading "NOW:" prefix
    if (s.length() >= 4) {
        String p4 = s.substring(0, 4);
        p4.toUpperCase();
        if (p4 == "NOW:") {
            s = s.substring(4);
            s.trim();
        }
    }
    // Strip leading "[T15]" redundant prefixes
    while (s.startsWith("[")) {
        const int closeIdx = s.indexOf(']');
        if (closeIdx > 1 && closeIdx <= 8) {
            String inside = s.substring(1, closeIdx);
            inside.trim();
            if (inside.startsWith("T") || inside.startsWith("t")) {
                s = s.substring(closeIdx + 1);
                s.trim();
                continue;
            }
        }
        break;
    }
    return s;
}

void stopRgbPanelHardware() {
    if (!rgbPanelHandle) return;
    esp_lcd_panel_handle_t h = rgbPanelHandle;
    rgbPanelHandle = nullptr;

    LCD_CAM.lc_dma_int_ena.val = 0U;
    for (int ch = 0; ch < 5; ++ch) {
        if (GDMA.channel[ch].out.peri_sel.sel == 5U) {
            GDMA.channel[ch].out.int_ena.val = 0U;
            GDMA.channel[ch].out.link.stop = 1U;
            GDMA.channel[ch].out.int_clr.val = 0xFFFFFFFFU;
        }
    }
    gSync.gdmaCh = -1;
    gSync.frameLocked = false;

    ESP_ERROR_CHECK(esp_lcd_panel_del(h));
    holdRgbSyncPinsIdle();
}

void preInitBacklightOff() {
    rtc_gpio_hold_dis(GPIO_NUM_0);
    rtc_gpio_deinit(GPIO_NUM_0); // Return GPIO 0 from RTC ext0 mux to digital GPIO before ST7701 SPI
    pinMode(PIN_BL, OUTPUT);
    digitalWrite(PIN_BL, HIGH);  // Preload OUTPUT HIGH before releasing deep-sleep pad hold (active-low off)
    gpio_hold_dis(static_cast<gpio_num_t>(PIN_BL));
    gpio_deep_sleep_hold_dis();
}

void setBacklightDuty(uint8_t duty) {
    currentBacklightDuty = duty;
    if (displayInitialized && backlightUnblanked) {
        ledcWrite(PIN_BL, getEffectiveBacklightDuty());
    }
}

uint8_t getBacklightDuty() {
    return currentBacklightDuty;
}

ScreenPowerMode getScreenPowerMode() {
    return currentPowerMode;
}

const char* screenPowerModeName(ScreenPowerMode mode) {
    switch (mode) {
        case ScreenPowerMode::DIM:
            return "dim";
        case ScreenPowerMode::SCREEN_OFF:
            return "screen_off";
        case ScreenPowerMode::ACTIVE:
        default:
            return "active";
    }
}

void setScreenPowerMode(ScreenPowerMode targetMode, const UiSnapshot* wakeSnap, uint32_t nowMs) {
    if (!displayInitialized || targetMode == currentPowerMode) return;

    if (targetMode == ScreenPowerMode::SCREEN_OFF) {
        currentPowerMode = ScreenPowerMode::SCREEN_OFF;
        backlightUnblanked = false;
        ledcWrite(PIN_BL, 255);
        gSync.screenBlanked = true; // Halt Octal PSRAM bounce copies while keeping VSYNC lock alive

        waitForBootReleaseBeforeSpi();
        spi3wWriteBytePackage(true, 0x28); // ST7701 Display Off
        delay(20);
        spi3wWriteBytePackage(true, 0x10); // ST7701 Sleep In (halts LCD boost converter)
        delay(120);
        releaseSpiCsToBootInput();
        return;
    }

    if (currentPowerMode == ScreenPowerMode::SCREEN_OFF) {
        ledcWrite(PIN_BL, 255);
        backlightUnblanked = false;
        currentPowerMode = targetMode;
        lastRenderedHash = 0;

        if (wakeSnap != nullptr) {
            // Render fresh frame into PSRAM while backlight is still dark
            gSync.screenBlanked = false;
            renderUi(*wakeSnap, nowMs, true);
            ledcWrite(PIN_BL, 255);
            backlightUnblanked = false;
        } else {
            gSync.screenBlanked = false;
        }

        waitForBootReleaseBeforeSpi();
        spi3wWriteBytePackage(true, 0x11); // ST7701 Sleep Out
        delay(120);                        // Mandatory 120 ms charge-pump stabilization
        spi3wWriteBytePackage(true, 0x29); // ST7701 Display On
        delay(25);
        releaseSpiCsToBootInput();

        ledcWrite(PIN_BL, getEffectiveBacklightDuty());
        backlightUnblanked = true;
        return;
    }

    currentPowerMode = targetMode;
    if (backlightUnblanked) {
        ledcWrite(PIN_BL, getEffectiveBacklightDuty());
    }
}

void prepareDisplayForDeepSleep() {
    if (displayInitialized && currentPowerMode != ScreenPowerMode::SCREEN_OFF) {
        setScreenPowerMode(ScreenPowerMode::SCREEN_OFF, nullptr, millis());
    } else if (rgbPanelHandle) {
        stopRgbPanelHardware();
    }
    if (displayInitialized) {
        ledcDetach(PIN_BL);
    }
    pinMode(PIN_BL, OUTPUT);
    digitalWrite(PIN_BL, HIGH);
    gpio_hold_en(static_cast<gpio_num_t>(PIN_BL));
    gpio_deep_sleep_hold_en();
}

bool pollBootButtonPressed(uint32_t nowMs) {
    if (!displayInitialized) return false;
    const bool isLow = (digitalRead(PIN_LCD_CS) == LOW);
    if (!isLow) {
        bootPrevRawLow = false;
        bootLatched = false;
        return false;
    }
    if (!bootPrevRawLow) {
        bootPrevRawLow = true;
        bootLowSinceMs = nowMs;
        return false;
    }
    if (!bootLatched && (nowMs - bootLowSinceMs) >= 25U) {
        bootLatched = true;
        return true;
    }
    return false;
}

void setRotation(uint8_t rotation) {
    if (rotation != 1 && rotation != 3) rotation = 3;
    currentRotation = rotation;
    lastRenderedHash = 0;
}

uint8_t getRotation() {
    return currentRotation;
}

void setPclkHz(uint32_t hz) {
    if (hz < 4000000UL) hz = 4000000UL;
    if (hz > 20000000UL) hz = 20000000UL;
    if (hz == currentPclkHz) return;
    ScopedRgbFlashGuard rebuildGuard;
    currentPclkHz = hz;
}

uint32_t getPclkHz() {
    return currentPclkHz;
}

uint32_t getBounceBufferPx() {
    return static_cast<uint32_t>(BOUNCE_BUFFER_PX);
}

float getRefreshHz() {
    return static_cast<float>(currentPclkHz) /
           (static_cast<float>(H_TOTAL_PX) * static_cast<float>(V_TOTAL_LINES));
}

RgbSyncStats getSyncStats() {
    RgbSyncStats s;
    s.eofCount = gSync.eofCount;
    s.vsyncCount = gSync.vsyncCount;
    s.phaseResyncCount = gSync.phaseResyncCount;
    s.parityFixCount = gSync.parityFixCount;
    s.lastResyncFromChunk = gSync.lastResyncFromChunk;
    s.lastResyncToChunk = gSync.lastResyncToChunk;
    s.frameLocked = gSync.frameLocked;
    s.isrCore = gSync.isrCore;
    return s;
}

void triggerDiagInterruptStallUs(uint32_t stallUs) {
    if (stallUs == 0U || !rgbPanelHandle) return;
    if (stallUs > 10000U) stallUs = 10000U;
    const uint32_t prevIntLevel = portSET_INTERRUPT_MASK_FROM_ISR();
    esp_rom_delay_us(stallUs);
    portCLEAR_INTERRUPT_MASK_FROM_ISR(prevIntLevel);
}

bool isRgbSuspendedForFlash() {
    return rgbSuspendDepth.load(std::memory_order_acquire) > 0U;
}

void suspendRgbForFlash() {
    if (!displayInitialized) return;
    if (rgbSuspendDepth.fetch_add(1U, std::memory_order_acq_rel) > 0U) return;
    gSync.flashPaused = true;
}

void resumeRgbAfterFlash() {
    if (!displayInitialized) return;
    const uint32_t prev = rgbSuspendDepth.load(std::memory_order_acquire);
    if (prev == 0U) return;
    if (rgbSuspendDepth.fetch_sub(1U, std::memory_order_acq_rel) > 1U) return;
    gSync.flashPaused = false;
}

void shutdownRgbForReboot() {
    if (!displayInitialized) return;
    rgbSuspendDepth.fetch_add(1U, std::memory_order_acq_rel);
    gSync.flashPaused = true;
    ledcWrite(PIN_BL, 255);
    stopRgbPanelHardware();
}

void resyncPanel() {
    if (!displayInitialized) return;
    lastRenderedHash = 0;
}

void initDisplay(uint8_t initialBacklightDuty, uint8_t rotation) {
    currentBacklightDuty = initialBacklightDuty;
    currentPowerMode = ScreenPowerMode::ACTIVE;
    gSync.screenBlanked = false;
    gSync.flashPaused = false;
    currentRotation = (rotation == 1) ? 1 : 3;
    lastRenderedHash = 0;
    rgbSuspendDepth.store(0U, std::memory_order_release);
    backlightUnblanked = false;

    ledcSetClockSource(LEDC_USE_APB_CLK);
    ledcAttach(PIN_BL, BL_PWM_FREQ_HZ, 8);
    ledcWrite(PIN_BL, 255);

    if (!canvas) {
        canvas = new Arduino_Canvas(SCREEN_W, SCREEN_H, nullptr);
        if (!canvas->begin(GFX_SKIP_OUTPUT_BEGIN)) {
            Serial.println("[LCD] canvas->begin() failed (check PSRAM)!");
            delete canvas;
            canvas = nullptr;
            ledcWrite(PIN_BL, currentBacklightDuty);
            backlightUnblanked = true;
            return;
        }
    }
    canvas->setTextWrap(false);
    canvas->fillScreen(COL_BG);

    if (!ensurePsramFramebuffers()) {
        return;
    }

    st7701SendInitSequence();

    if (!startRgbPanelHardware()) {
        return;
    }

    displayInitialized = true;
    Serial.printf("[LCD] Waveshare ESP32-S3-LCD-3.16 (820x320, pclk=%lu Hz [%.2f Hz], bounce=%lu px [10 chunks], core=%ld, rot=%u, bl=%u) initialized\n",
                  static_cast<unsigned long>(currentPclkHz),
                  static_cast<double>(getRefreshHz()),
                  static_cast<unsigned long>(BOUNCE_BUFFER_PX),
                  static_cast<long>(gSync.isrCore),
                  currentRotation,
                  currentBacklightDuty);
}

void renderUi(const UiSnapshot& snap, uint32_t /* nowMs */, bool force) {
    if (!canvas || !rgbPanelHandle || !gSync.psramFbs[0] || !gSync.psramFbs[1]) return;

    const uint64_t h = hashSnapshot(snap);
    if (!force && h == lastRenderedHash) {
        return;
    }
    lastRenderedHash = h;

    canvas->fillScreen(COL_BG);

    String stLow = snap.effectiveState;
    stLow.toLowerCase();
    const bool anyLink = snap.z1Connected || snap.monOnline;
    const bool isToolWait = anyLink && (snap.tcWait || (stLow == "tool"));
    const bool isRunning = anyLink && (stLow == "run");
    const bool isPaused = anyLink && (stLow == "hold" || stLow == "pause" || stLow == "door");

    // SoftAP First-Time Setup Screen ONLY when Wi-Fi is completely unconfigured/offline in AP fallback
    if (snap.apMode && !snap.wifiConnected) {
        drawCard(16, 12, 788, 252, COL_CARD, COL_AMBER);
        canvas->setTextSize(3);
        canvas->setTextColor(COL_AMBER);
        canvas->setCursor(36, 30);
        canvas->print("WI-FI SETUP MODE");
        drawPowerIndicator(784, 34, snap);

        canvas->drawFastHLine(36, 62, 748, COL_DIVIDER);

        canvas->setTextSize(2);
        canvas->setTextColor(COL_SUB);
        canvas->setCursor(36, 78);
        canvas->print("AP:   ");
        canvas->setTextColor(COL_TEXT);
        canvas->print("Z1-Pendant-Setup");

        canvas->setTextSize(2);
        canvas->setTextColor(COL_SUB);
        canvas->setCursor(36, 118);
        canvas->print("Pass: ");
        canvas->setTextSize(3);
        canvas->setTextColor(COL_GREEN);
        canvas->setCursor(108, 113);
        canvas->print(snap.apPass.length() >= 8 ? snap.apPass : String("--------"));

        canvas->setTextSize(2);
        canvas->setTextColor(COL_SUB);
        canvas->setCursor(36, 158);
        canvas->print("URL:  ");
        canvas->setTextColor(COL_CYAN);
        canvas->printf("http://%s/",
                       snap.apIp.length() > 0 ? snap.apIp.c_str() : "192.168.4.1");

        canvas->setTextColor(COL_MUTED);
        canvas->setCursor(36, 198);
        canvas->print("Or USB Serial (115200): wifi <ssid> <password>");
        canvas->setCursor(36, 226);
        canvas->print("Auto-closes AP once connected to shop Wi-Fi.");

        drawAnnotatedTimelineBar(snap, false, stLow);
        drawCornerStatusDots(snap, false, stLow);
        flushCanvasToRgb();
        if (!backlightUnblanked) {
            delay(25);
            ledcWrite(PIN_BL, getEffectiveBacklightDuty());
            backlightUnblanked = true;
        }
        return;
    }

    // ========================================================================
    // Zone 1 — Left Status, Current Clock, Hero Countdown & Overrides (x: 6..290, w: 284, y: 8..264)
    // ========================================================================
    const uint16_t leftFill = isToolWait ? COL_ALERT_BG : COL_CARD;
    const uint16_t leftBorder = isToolWait ? COL_RED : COL_BORDER;
    drawCard(6, 8, 284, 256, leftFill, leftBorder);
    if (isToolWait) {
        canvas->drawRoundRect(7, 9, 282, 254, 9, COL_RED);
    }

    const bool urgentPill = isToolWait || (stLow == "alarm") || (!anyLink && !snap.wifiConnected);
    uint16_t stCol = COL_CYAN;
    String stDisp = "IDLE";
    if (!anyLink) {
        stCol = snap.wifiConnected ? COL_AMBER : COL_RED;
        stDisp = snap.wifiConnected ? "STANDBY" : "OFFLINE";
    } else if (isToolWait) {
        stCol = COL_RED;
        stDisp = "TOOL SWAP";
    } else if (stLow == "alarm") {
        stCol = COL_RED;
        stDisp = "ALARM";
    } else if (isRunning) {
        stCol = COL_GREEN;
        stDisp = "RUN";
    } else if (isPaused) {
        stCol = COL_AMBER;
        stDisp = "HOLD";
    } else {
        stCol = COL_CYAN;
        stDisp = snap.effectiveState;
        stDisp.toUpperCase();
        stDisp = truncateStr(stDisp, 8);
    }

    int16_t statusRightX = 14;
    if (urgentPill) {
        const int16_t stInkW = textInkWidth(stDisp.length(), 2);
        const int16_t padX = (stDisp.length() >= 9) ? 5 : 7;
        const int16_t pillW = static_cast<int16_t>(stInkW + 2 * padX);
        canvas->fillRoundRect(14, 14, pillW, 26, 6, COL_RED);
        canvas->setTextSize(2);
        canvas->setTextColor(COL_TEXT);
        canvas->setCursor(static_cast<int16_t>(14 + padX), 20);
        canvas->print(stDisp);
        statusRightX = static_cast<int16_t>(14 + pillW);
    } else if (stDisp.length() <= 5) {
        canvas->setTextSize(3);
        canvas->setTextColor(stCol);
        canvas->setCursor(14, 17);
        canvas->print(stDisp);
        statusRightX = static_cast<int16_t>(14 + textInkWidth(stDisp.length(), 3));
    } else {
        canvas->setTextSize(2);
        canvas->setTextColor(stCol);
        canvas->setCursor(14, 20);
        canvas->print(stDisp);
        statusRightX = static_cast<int16_t>(14 + textInkWidth(stDisp.length(), 2));
    }

    char pctBuf[16];
    if (snap.overallPct >= 99.95f || snap.overallPct < 0.05f) {
        std::snprintf(pctBuf, sizeof(pctBuf), "%.0f%%", constrain(snap.overallPct, 0.0f, 100.0f));
    } else {
        std::snprintf(pctBuf, sizeof(pctBuf), "%.1f%%", constrain(snap.overallPct, 0.0f, 100.0f));
    }
    const String pctStr(pctBuf);
    const int16_t pctW = textInkWidth(pctStr.length(), 2);
    const int16_t pctLeftX = static_cast<int16_t>(282 - pctW);
    drawRightText(pctStr, 282, 20, 2, COL_TEXT);

    // Current 12-hour wall-clock time (no seconds, with AM/PM) centered between status and %
    if (snap.currentWallStr.length() > 0) {
        const int16_t availGapPx = static_cast<int16_t>(pctLeftX - statusRightX);
        String clockStr = sanitizeAscii(snap.currentWallStr);
        clockStr.trim();
        int16_t clockW = textInkWidth(clockStr.length(), 2);
        if (clockW + 10 > availGapPx) {
            clockStr.replace(" AM", "AM");
            clockStr.replace(" PM", "PM");
            clockW = textInkWidth(clockStr.length(), 2);
        }
        if (clockW > 0 && clockW + 6 <= availGapPx) {
            const int16_t clockX = static_cast<int16_t>(statusRightX + (availGapPx - clockW) / 2);
            canvas->setTextSize(2);
            canvas->setTextColor(COL_SUB);
            canvas->setCursor(clockX, 20);
            canvas->print(clockStr);
        }
    }

    canvas->drawFastHLine(14, 46, 268, COL_DIVIDER);

    // Paired <tool change>|<job> Remaining Durations (Row 1) & Finish Wall-Clock Times (Row 2)
    // Inner card bounds: x = 14..282 (268 px max), y = 46..137.
    const bool jobComplete = anyLink && snap.jobLoaded && (snap.overallPct >= 99.9f) && (snap.remSec <= 0);

    String tcRemStr = "--";
    uint16_t tcRemCol = COL_MUTED;
    if (isToolWait) {
        tcRemStr = "NOW";
        tcRemCol = COL_AMBER;
    } else if (anyLink && snap.tcHas) {
        tcRemStr = formatDurationCompact(snap.tcEtaSec, false);
        tcRemCol = COL_AMBER;
    }

    String jobRemStr = "--";
    uint16_t jobRemCol = COL_MUTED;
    if (anyLink && snap.remSec > 0) {
        jobRemStr = formatDurationCompact(snap.remSec, false);
        jobRemCol = isToolWait ? COL_TEXT : ((stLow == "run") ? COL_GREEN : COL_TEXT);
    } else if (jobComplete) {
        jobRemStr = "0s";
        jobRemCol = COL_GREEN;
    }

    const size_t row1TotalLen = tcRemStr.length() + 1U + jobRemStr.length();
    const uint8_t row1Size = (row1TotalLen > 14U) ? 2U : 3U;
    if (row1Size == 2U && row1TotalLen > 22U) {
        const size_t availRight = (tcRemStr.length() + 1U < 22U) ? (22U - tcRemStr.length() - 1U) : 2U;
        jobRemStr = truncateStr(jobRemStr, availRight);
    }

    String tcFinStr = "--";
    uint16_t tcFinCol = COL_MUTED;
    if (isToolWait) {
        tcFinStr = "NOW";
        tcFinCol = COL_AMBER;
    } else if (anyLink && snap.tcHas && snap.tcFinishWallStr.length() > 0) {
        tcFinStr = sanitizeAscii(snap.tcFinishWallStr);
        tcFinStr.trim();
        tcFinCol = COL_AMBER;
    }

    String jobFinStr = "--";
    uint16_t jobFinCol = COL_MUTED;
    if (anyLink && snap.remSec > 0 && snap.jobFinishWallStr.length() > 0) {
        jobFinStr = sanitizeAscii(snap.jobFinishWallStr);
        jobFinStr.trim();
        jobFinCol = COL_CYAN;
    } else if (jobComplete) {
        jobFinStr = "Done";
        jobFinCol = COL_GREEN;
    }

    if (tcFinStr.length() + 1U + jobFinStr.length() > 22U) {
        tcFinStr.replace(" AM", "AM");
        tcFinStr.replace(" PM", "PM");
        jobFinStr.replace(" AM", "AM");
        jobFinStr.replace(" PM", "PM");
    }

    const int16_t row1Y = isToolWait
        ? static_cast<int16_t>((row1Size == 3U) ? 55 : 59)
        : static_cast<int16_t>((row1Size == 3U) ? 64 : 68);
    const int16_t row2Y = isToolWait ? 86 : 103;

    drawPairedPipeRow(14, row1Y, row1Size, tcRemStr, tcRemCol, jobRemStr, jobRemCol, COL_MUTED);
    drawPairedPipeRow(14, row2Y, 2, tcFinStr, tcFinCol, jobFinStr, jobFinCol, COL_MUTED);

    if (isToolWait) {
        canvas->setTextSize(2);
        canvas->setTextColor(COL_AMBER);
        canvas->setCursor(14, 112);
        if (snap.tcTool >= 0) {
            canvas->printf("Load T%d Now!", snap.tcTool);
        } else {
            canvas->print("Swap Tool Now!");
        }
    }

    canvas->drawFastHLine(14, 137, 268, COL_DIVIDER);

    // Job Title & Wrapped Full-Sized Active Operation
    String titleDisp = snap.jobTitle.length() > 0 ? cleanJobTitleStr(snap.jobTitle) : String("No Active Job");
    canvas->setTextSize(2);
    canvas->setTextColor(snap.jobTitle.length() > 0 ? COL_TEXT : COL_MUTED);
    canvas->setCursor(14, 146);
    canvas->print(truncateStr(titleDisp, 22));

    String opDisp = snap.opName.length() > 0 ? cleanToolOrOpStr(snap.opName) : String("");
    if (opDisp.length() == 0) {
        opDisp = snap.monOnline ? "Timeline Synced" : (snap.z1Connected ? "Standalone Link" : "Scanning LAN");
    }
    String opLine1, opLine2;
    splitIntoTwoLines(opDisp, 22, opLine1, opLine2);
    canvas->setTextSize(2);
    canvas->setTextColor(snap.opName.length() > 0 ? COL_AMBER : COL_SUB);
    if (opLine2.length() == 0) {
        canvas->setCursor(14, 176);
        canvas->print(opLine1);
    } else {
        canvas->setCursor(14, 169);
        canvas->print(opLine1);
        canvas->setCursor(14, 188);
        canvas->print(opLine2);
    }

    canvas->drawFastHLine(14, 212, 268, COL_DIVIDER);

    // Full-Sized Tool / Feed / Speed Footer (TextSize(2) = 14 px tall)
    String tFooterLbl = (snap.activeTool >= 0) ? ("T" + String(snap.activeTool)) : String("T--");
    const int16_t tFooterInkW = textInkWidth(tFooterLbl.length(), 2);
    const int16_t tFooterPillW = std::max<int16_t>(46, static_cast<int16_t>(tFooterInkW + 12));
    canvas->fillRoundRect(14, 222, tFooterPillW, 24, 5, COL_ROW_ALT);
    canvas->drawRoundRect(14, 222, tFooterPillW, 24, 5, snap.activeTool >= 0 ? COL_CYAN : COL_BORDER);
    canvas->setTextSize(2);
    canvas->setTextColor(snap.activeTool >= 0 ? COL_CYAN : COL_MUTED);
    canvas->setCursor(static_cast<int16_t>(14 + (tFooterPillW - tFooterInkW) / 2), 227);
    canvas->print(tFooterLbl);

    const String spdValStr = String(snap.spindleOvPct) + "%";
    const int16_t spdTotalW = textInkWidth(1 + spdValStr.length(), 2);
    const int16_t spdX = static_cast<int16_t>(282 - spdTotalW);

    const String feedValStr = String(snap.feedOvPct) + "%";
    const int16_t feedTotalW = textInkWidth(1 + feedValStr.length(), 2);
    const int16_t tPillRight = static_cast<int16_t>(14 + tFooterPillW);
    const int16_t feedX = std::max<int16_t>(
        static_cast<int16_t>(tPillRight + 10),
        static_cast<int16_t>(tPillRight + ((spdX - tPillRight) - feedTotalW) / 2));
    canvas->setTextSize(2);
    canvas->setTextColor(COL_MUTED);
    canvas->setCursor(feedX, 227);
    canvas->print("F");
    canvas->setTextColor(snap.feedOvPct != 100 ? COL_AMBER : COL_TEXT);
    canvas->setCursor(static_cast<int16_t>(feedX + 12), 227);
    canvas->print(feedValStr);

    canvas->setTextColor(COL_MUTED);
    canvas->setCursor(spdX, 227);
    canvas->print("S");
    canvas->setTextColor(snap.spindleOvPct != 100 ? COL_AMBER : COL_TEXT);
    canvas->setCursor(static_cast<int16_t>(spdX + 12), 227);
    canvas->print(spdValStr);

    // ========================================================================
    // Zone 2 — Wide Active & Upcoming Tools Schedule Panel (x: 296..814, w: 518, y: 8..264)
    // ========================================================================
    drawCard(296, 8, 518, 256, COL_CARD, isToolWait ? COL_RED : COL_BORDER);
    if (isToolWait) {
        canvas->drawRoundRect(297, 9, 516, 254, 9, COL_RED);
    }

    int16_t hdrLeftRightEdge = 460;
    if (isToolWait) {
        String hdrAlert = (snap.tcTool >= 0)
            ? ("TOOL SWAP NOW: INSERT T" + String(snap.tcTool))
            : String("TOOL SWAP REQUIRED NOW");
        const int16_t hdrInkW = textInkWidth(hdrAlert.length(), 2);
        const int16_t hdrPillW = static_cast<int16_t>(hdrInkW + 16);
        canvas->fillRoundRect(304, 14, hdrPillW, 26, 5, COL_RED);
        canvas->setTextSize(2);
        canvas->setTextColor(COL_TEXT);
        canvas->setCursor(312, 20);
        canvas->print(hdrAlert);
        hdrLeftRightEdge = static_cast<int16_t>(304 + hdrPillW);
    } else {
        canvas->setTextSize(2);
        canvas->setTextColor(COL_SUB);
        canvas->setCursor(306, 20);
        canvas->print("TOOL SCHEDULE");
        hdrLeftRightEdge = static_cast<int16_t>(306 + textInkWidth(13, 2));
    }

    // Build visible tool stages (active + upcoming; or all if all completed)
    std::vector<const ToolStageView*> visTools;
    for (const auto& t : snap.tools) {
        if (t.status != "completed") {
            visTools.push_back(&t);
        }
    }
    if (visTools.empty()) {
        for (const auto& t : snap.tools) {
            visTools.push_back(&t);
        }
    }

    const int16_t pwrLeftX = drawPowerIndicator(806, 20, snap);

    if (!snap.tools.empty()) {
        const int16_t countRightX = static_cast<int16_t>(pwrLeftX - 12);
        char hdrRight[32];
        if (isToolWait) {
            std::snprintf(hdrRight, sizeof(hdrRight), "%d SWAP%s LEFT",
                          snap.tcLeft,
                          snap.tcLeft == 1 ? "" : "S");
        } else {
            std::snprintf(hdrRight, sizeof(hdrRight), "%u TOOL%s | %d SWAP%s",
                          static_cast<unsigned>(snap.tools.size()),
                          snap.tools.size() == 1 ? "" : "S",
                          snap.tcLeft,
                          snap.tcLeft == 1 ? "" : "S");
        }
        String hdrRightStr(hdrRight);
        int16_t hdrRightW = textInkWidth(hdrRightStr.length(), 2);
        if (isToolWait && (countRightX - hdrRightW <= hdrLeftRightEdge + 10)) {
            std::snprintf(hdrRight, sizeof(hdrRight), "%d LEFT", snap.tcLeft);
            hdrRightStr = String(hdrRight);
            hdrRightW = textInkWidth(hdrRightStr.length(), 2);
        }
        if (countRightX - hdrRightW > hdrLeftRightEdge + 10) {
            drawRightText(hdrRightStr, countRightX, 20, 2, COL_SUB);
        }
    }

    canvas->drawFastHLine(304, 46, 502, COL_DIVIDER);

    if (!visTools.empty()) {
        const size_t totalVis = visTools.size();
        const bool hasOverflow = (totalVis >= 5);
        const size_t shownRows = hasOverflow ? 3 : totalVis;

        int16_t startY = 54;
        int16_t rowStep = 96;
        int16_t boxH = 88;
        int16_t badgeH = 30;
        int16_t badgeOffY = 12;
        int16_t line1OffY = 15;
        int16_t line2OffY = 48;

        if (hasOverflow) {
            startY = 52;
            rowStep = 58;
            boxH = 52;
            badgeH = 24;
            badgeOffY = 6;
            line1OffY = 8;
            line2OffY = 30;
        } else if (shownRows == 3) {
            startY = 52;
            rowStep = 67;
            boxH = 61;
            badgeH = 26;
            badgeOffY = 8;
            line1OffY = 10;
            line2OffY = 35;
        } else if (shownRows == 4) {
            startY = 52;
            rowStep = 51;
            boxH = 47;
            badgeH = 24;
            badgeOffY = 5;
            line1OffY = 6;
            line2OffY = 26;
        }

        for (size_t idx = 0; idx < shownRows; ++idx) {
            const ToolStageView& stg = *visTools[idx];
            const int16_t ry = static_cast<int16_t>(startY + static_cast<int16_t>(idx) * rowStep);

            const bool rowWaiting = (stg.status == "waiting_tool") || (isToolWait && idx == 0);
            const bool rowActive = !rowWaiting && ((stg.status == "active") || (!isRunning && idx == 0 && stg.status != "completed"));
            const bool rowDone = (stg.status == "completed");

            if (rowWaiting) {
                canvas->fillRoundRect(302, ry, 506, boxH, 7, COL_ALERT_BG);
                canvas->drawRoundRect(302, ry, 506, boxH, 7, COL_RED);
                canvas->drawRoundRect(303, ry + 1, 504, boxH - 2, 6, COL_RED);
            } else if (rowActive) {
                canvas->fillRoundRect(302, ry, 506, boxH, 7, COL_ROW_ALT);
            }

            // Tool Badge (x: 305..349, w: 44; expands automatically for 3-digit tools)
            String tBadge = (stg.toolNumber >= 0) ? ("T" + String(stg.toolNumber)) : String("T--");
            const int16_t badgeInkW = textInkWidth(tBadge.length(), 2);
            const int16_t badgeW = std::max<int16_t>(44, static_cast<int16_t>(badgeInkW + 10));
            const int16_t badgeY = static_cast<int16_t>(ry + badgeOffY);
            const uint16_t badgeCol = rowWaiting
                ? COL_RED
                : (rowActive ? (isRunning ? COL_GREEN : COL_CYAN) : (rowDone ? COL_MUTED : COL_AMBER));

            if (rowWaiting || rowActive) {
                canvas->fillRoundRect(305, badgeY, badgeW, badgeH, 6, badgeCol);
                canvas->setTextSize(2);
                canvas->setTextColor(rowWaiting ? COL_TEXT : COL_BG);
            } else {
                canvas->drawRoundRect(305, badgeY, badgeW, badgeH, 6, badgeCol);
                canvas->setTextSize(2);
                canvas->setTextColor(badgeCol);
            }
            canvas->setCursor(static_cast<int16_t>(305 + (badgeW - badgeInkW) / 2),
                              static_cast<int16_t>(badgeY + (badgeH - 14) / 2));
            canvas->print(tBadge);

            const int16_t textX = static_cast<int16_t>(305 + badgeW + 5); // 354 px -> 454 px available up to x=808
            const size_t maxCols = static_cast<size_t>((808 - textX + 2) / 12); // 38 chars at TextSize(2)

            // Line 1: Full-sized Tool Name (+ pass count if > 1), ALWAYS TextSize(2) (14 px tall)
            String baseTool = cleanToolOrOpStr(stg.toolName);
            if (baseTool.length() == 0) {
                baseTool = (stg.toolNumber >= 0) ? ("Tool " + String(stg.toolNumber)) : String("Unnamed Tool");
            }
            const String passSuffix = (stg.opCount > 1) ? (" (x" + String(stg.opCount) + ")") : String("");
            const String combinedTool = baseTool + passSuffix;

            int16_t rowLine2OffY = line2OffY;
            canvas->setTextSize(2);
            canvas->setTextColor(rowDone ? COL_MUTED : COL_TEXT);
            if (!hasOverflow && shownRows <= 2 && combinedTool.length() > maxCols) {
                String tLine1, tLine2;
                splitIntoTwoLines(combinedTool, maxCols, tLine1, tLine2);
                canvas->setCursor(textX, static_cast<int16_t>(ry + 10));
                canvas->print(tLine1);
                if (tLine2.length() > 0) {
                    canvas->setCursor(textX, static_cast<int16_t>(ry + 29));
                    canvas->print(tLine2);
                    rowLine2OffY = 56;
                }
            } else {
                String fullTool = combinedTool;
                if (stg.opCount > 1 && combinedTool.length() > maxCols && maxCols > passSuffix.length() + 4) {
                    fullTool = truncateStr(baseTool, maxCols - passSuffix.length()) + passSuffix;
                } else {
                    fullTool = truncateStr(combinedTool, maxCols);
                }
                canvas->setCursor(textX, static_cast<int16_t>(ry + line1OffY));
                canvas->print(fullTool);
            }

            // Line 2: Swap ETA / Remaining Duration + Wall-Clock Time, ALWAYS TextSize(2) (14 px tall)
            String timingLine;
            uint16_t timingCol = COL_SUB;
            if (rowWaiting) {
                timingCol = COL_AMBER;
                timingLine = "INSERT NOW | " + formatDurationCompact(stg.stageDurationSec, false) + " cut";
                if (stg.endWallStr.length() > 0) {
                    timingLine += " | End " + stg.endWallStr;
                }
            } else if (rowDone) {
                timingCol = COL_MUTED;
                timingLine = "Completed | " + formatDurationCompact(stg.stageDurationSec, false) + " cut";
            } else if (idx == 0) {
                if (isRunning) {
                    timingCol = COL_GREEN;
                    timingLine = "ACTIVE | " + formatDurationCompact(stg.stageRemSec, false) + " left";
                    if (stg.endWallStr.length() > 0) {
                        timingLine += " | End " + stg.endWallStr;
                    }
                } else if (isPaused) {
                    timingCol = COL_AMBER;
                    timingLine = "PAUSED | " + formatDurationCompact(stg.stageRemSec, false) + " left";
                    if (stg.endWallStr.length() > 0) {
                        timingLine += " | End " + stg.endWallStr;
                    }
                } else {
                    timingCol = COL_CYAN;
                    timingLine = "STAGE 1 | " + formatDurationCompact(stg.stageDurationSec, false) + " cut";
                    if (stg.endWallStr.length() > 0) {
                        timingLine += " | End " + stg.endWallStr;
                    }
                }
            } else {
                timingCol = COL_AMBER;
                if (stg.swapWallStr.length() > 0) {
                    timingLine = "Swap " + stg.swapWallStr + " (" +
                                 formatDurationCompact(stg.swapEtaSec, false) + ") | " +
                                 formatDurationCompact(stg.stageDurationSec, false) + " cut";
                } else {
                    timingLine = "Swap in " + formatDurationCompact(stg.swapEtaSec, false) + " | " +
                                 formatDurationCompact(stg.stageDurationSec, false) + " cut";
                }
            }

            canvas->setTextSize(2);
            canvas->setTextColor(timingCol);
            canvas->setCursor(textX, static_cast<int16_t>(ry + rowLine2OffY));
            canvas->print(truncateStr(timingLine, maxCols));
        }

        if (hasOverflow) {
            const size_t remCount = totalVis - shownRows;
            String moreLine = "+" + String(static_cast<unsigned>(remCount)) + " more upcoming: ";
            for (size_t k = shownRows; k < totalVis; ++k) {
                if (k > shownRows) moreLine += ", ";
                if (visTools[k]->toolNumber >= 0) {
                    moreLine += "T" + String(visTools[k]->toolNumber);
                } else {
                    moreLine += "Tool";
                }
            }
            canvas->setTextSize(2);
            canvas->setTextColor(COL_SUB);
            canvas->setCursor(306, 234);
            canvas->print(truncateStr(moreLine, 42));
        }
    } else if (snap.tcHas || isToolWait) {
        // Fallback single-swap view if only summary next_tool_change was available
        canvas->setTextSize(2);
        canvas->setTextColor(isToolWait ? COL_TEXT : COL_AMBER);
        canvas->setCursor(306, 72);
        String tcDesc = cleanToolOrOpStr(snap.tcName);
        if (snap.tcTool >= 0) {
            tcDesc = "T" + String(snap.tcTool) + "  " + tcDesc;
        }
        canvas->print(truncateStr(tcDesc, 42));

        canvas->setTextColor(COL_AMBER);
        canvas->setCursor(306, 110);
        if (isToolWait) {
            canvas->print("Paused for Tool Swap - Insert & Resume");
        } else if (snap.tcFinishWallStr.length() > 0) {
            canvas->printf("Swap at %s (in %s)",
                           snap.tcFinishWallStr.c_str(),
                           formatDurationCompact(snap.tcEtaSec, true).c_str());
        } else {
            canvas->printf("Swap in %s", formatDurationCompact(snap.tcEtaSec, true).c_str());
        }
    } else {
        // Standalone Z1 link without PC timeline loaded
        canvas->setTextSize(2);
        if (snap.xferActive) {
            String dirLow = snap.xferDirection;
            dirLow.toLowerCase();
            const bool isUl = (dirLow == "upload" || dirLow == "ul");
            canvas->setTextColor(isUl ? COL_AMBER : COL_CYAN);
            canvas->setCursor(306, 76);
            canvas->print(isUl ? "Uploading job to Z1 SD Card..." : "Downloading .nc from Z1 SD Card...");
            canvas->setTextColor(COL_SUB);
            canvas->setCursor(306, 116);
            String fDisp = snap.xferFilename.length() > 0 ? sanitizeAscii(snap.xferFilename) : String("SD Transfer");
            canvas->print(truncateStr(fDisp, 42));
        } else {
            canvas->setTextColor(snap.z1Connected ? COL_SUB : COL_MUTED);
            canvas->setCursor(306, 76);
            if (snap.z1Connected) {
                if (snap.activeTool >= 0) {
                    String tDesc = snap.activeToolName.length() > 0
                        ? cleanToolOrOpStr(snap.activeToolName)
                        : ("Active Spindle Tool T" + String(snap.activeTool));
                    canvas->print(truncateStr(tDesc, 42));
                } else {
                    canvas->print("Connected to Makera Z1 CNC");
                }
                canvas->setTextColor(COL_MUTED);
                canvas->setCursor(306, 116);
                canvas->print(snap.monOnline
                    ? "Load .nc job in z1-monitor for timeline"
                    : "Connect z1-monitor PC for tool schedule");
            } else {
                canvas->print("Waiting for Makera Z1 or z1-monitor...");
            }
        }
    }

    // ========================================================================
    // Zone 3 — Bottom Annotated Tool Timeline (or Live SD Transfer Banner) + Stacked Dots
    // ========================================================================
    if (snap.xferActive) {
        drawTransferBannerBar(snap);
    } else {
        drawAnnotatedTimelineBar(snap, isToolWait, stLow);
    }
    drawCornerStatusDots(snap, isToolWait, stLow);

    flushCanvasToRgb();
    if (!backlightUnblanked) {
        delay(25);
        ledcWrite(PIN_BL, getEffectiveBacklightDuty());
        backlightUnblanked = true;
    }
}

} // namespace display_ui
