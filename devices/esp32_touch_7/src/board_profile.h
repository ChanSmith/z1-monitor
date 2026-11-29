#pragma once

#include <stddef.h>
#include <stdint.h>

// Board-profile parameterization for ESP32-S3 RGB565 capacitive touch monitors.
// Adding a larger display (e.g. 1024x600 or 1280x800) only requires a new
// profile block here; touch_ui automatically scales every rectangle and font
// height using z1_layout::scaleRect() and z1_layout::scaleFontPx().

namespace board_profile {

#if !defined(BOARD_WAVESHARE_S3_TOUCH_7) && !defined(BOARD_GENERIC_S3_TOUCH_1024X600)
#define BOARD_WAVESHARE_S3_TOUCH_7 1
#endif

#if defined(BOARD_WAVESHARE_S3_TOUCH_7)

constexpr const char* kBoardName = "Waveshare ESP32-S3-Touch-LCD-7";
constexpr const char* kBoardSlug = "waveshare_s3_touch_7";
constexpr const char* kApSsid = "Z1-Touch7-Setup";

// Native panel resolution
constexpr int16_t kDisplayWidth = 800;
constexpr int16_t kDisplayHeight = 480;

// Shared I2C bus (CH422G + GT911)
constexpr int kI2cSdaPin = 8;
constexpr int kI2cSclPin = 9;
constexpr uint32_t kI2cFreqHz = 400000;

// CH422G I2C IO Expander
constexpr bool kHasCh422g = true;
constexpr uint8_t kCh422gWrSetAddr = 0x24;
constexpr uint8_t kCh422gWrIoAddr = 0x38;
constexpr uint8_t kCh422gBitTpRst = 1;    // EXIO1: GT911 reset
constexpr uint8_t kCh422gBitDisp = 2;     // EXIO2: Backlight enable (HIGH = on)
constexpr uint8_t kCh422gBitLcdRst = 3;   // EXIO3: Panel reset
constexpr uint8_t kCh422gBitSdCs = 4;     // EXIO4: SD_CS (keep HIGH when unused)
constexpr uint8_t kCh422gBitUsbSel = 5;   // EXIO5: USB_SEL (keep LOW for USB mode)
constexpr uint8_t kCh422gBitLcdVddEn = 6; // EXIO6: LCD_VDD_EN (keep HIGH)
constexpr int kDirectBacklightPin = -1;
constexpr int kDirectTouchRstPin = -1;

// GT911 Capacitive Touch
constexpr uint8_t kTouchAddrPrimary = 0x5D;
constexpr uint8_t kTouchAddrFallback = 0x14;
constexpr int kTouchIntPin = 4;

// 16-bit Parallel RGB565 Panel (esp_lcd_new_rgb_panel)
constexpr int kRgbDePin = 5;
constexpr int kRgbVsyncPin = 3;
constexpr int kRgbHsyncPin = 46;
constexpr int kRgbPclkPin = 7;

// LSB-first RGB565: B0..B4, G0..G5, R0..R4
constexpr int kRgbDataPins[16] = {
    14, 38, 18, 17, 10,     // B0..B4
    39, 0,  45, 48, 47, 21, // G0..G5
    1,  2,  42, 41, 40      // R0..R4
};

constexpr uint32_t kRgbPclkHz = 14000000;
constexpr uint32_t kRgbHsyncPulseWidth = 4;
constexpr uint32_t kRgbHsyncBackPorch = 8;
constexpr uint32_t kRgbHsyncFrontPorch = 8;
constexpr uint32_t kRgbVsyncPulseWidth = 4;
constexpr uint32_t kRgbVsyncBackPorch = 8;
constexpr uint32_t kRgbVsyncFrontPorch = 8;
constexpr uint32_t kRgbPclkActiveNeg = 1;
constexpr size_t kRgbNumFbs = 1;
constexpr size_t kRgbBounceBufferPx = static_cast<size_t>(kDisplayWidth) * 10;

#elif defined(BOARD_GENERIC_S3_TOUCH_1024X600)

// Example larger-screen profile (1024x600 RGB565 + GT911) demonstrating how
// z1_layout::scaleRect() and z1_layout::scaleFontPx() adapt automatically.
constexpr const char* kBoardName = "Generic ESP32-S3 Touch LCD 1024x600";
constexpr const char* kBoardSlug = "generic_s3_touch_1024x600";
constexpr const char* kApSsid = "Z1-Touch-Setup";

constexpr int16_t kDisplayWidth = 1024;
constexpr int16_t kDisplayHeight = 600;

constexpr int kI2cSdaPin = 8;
constexpr int kI2cSclPin = 9;
constexpr uint32_t kI2cFreqHz = 400000;

constexpr bool kHasCh422g = true;
constexpr uint8_t kCh422gWrSetAddr = 0x24;
constexpr uint8_t kCh422gWrIoAddr = 0x38;
constexpr uint8_t kCh422gBitTpRst = 1;
constexpr uint8_t kCh422gBitDisp = 2;
constexpr uint8_t kCh422gBitLcdRst = 3;
constexpr uint8_t kCh422gBitSdCs = 4;
constexpr uint8_t kCh422gBitUsbSel = 5;
constexpr uint8_t kCh422gBitLcdVddEn = 6;
constexpr int kDirectBacklightPin = -1;
constexpr int kDirectTouchRstPin = -1;

constexpr uint8_t kTouchAddrPrimary = 0x5D;
constexpr uint8_t kTouchAddrFallback = 0x14;
constexpr int kTouchIntPin = 4;

constexpr int kRgbDePin = 5;
constexpr int kRgbVsyncPin = 3;
constexpr int kRgbHsyncPin = 46;
constexpr int kRgbPclkPin = 7;

constexpr int kRgbDataPins[16] = {
    14, 38, 18, 17, 10,
    39, 0,  45, 48, 47, 21,
    1,  2,  42, 41, 40
};

constexpr uint32_t kRgbPclkHz = 18000000;
constexpr uint32_t kRgbHsyncPulseWidth = 10;
constexpr uint32_t kRgbHsyncBackPorch = 160;
constexpr uint32_t kRgbHsyncFrontPorch = 160;
constexpr uint32_t kRgbVsyncPulseWidth = 3;
constexpr uint32_t kRgbVsyncBackPorch = 23;
constexpr uint32_t kRgbVsyncFrontPorch = 12;
constexpr uint32_t kRgbPclkActiveNeg = 1;
constexpr size_t kRgbNumFbs = 1;
constexpr size_t kRgbBounceBufferPx = static_cast<size_t>(kDisplayWidth) * 10;

#endif

} // namespace board_profile
