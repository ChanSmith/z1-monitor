#include "touch_ui.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include "cam_stream.h"
#include "smooth_fonts.h"
#include "z1_touch_layout.h"

namespace touch_ui {

namespace {

constexpr uint16_t rgb565(uint8_t r, uint8_t g, uint8_t b) {
  return static_cast<uint16_t>(((r & 0xF8u) << 8) | ((g & 0xFCu) << 3) | (b >> 3));
}

struct ThemePalette {
  uint16_t bg;
  uint16_t panel;
  uint16_t panelAlt;
  uint16_t headerBg;
  uint16_t tabBg;
  uint16_t tabActiveBg;
  uint16_t border;
  uint16_t text;
  uint16_t textMuted;
  uint16_t accent;
  uint16_t emerald;
  uint16_t amber;
  uint16_t crimson;
  uint16_t slate;
  uint16_t btnBg;
  uint16_t btnPressBg;
  uint16_t pillTextDark;
  uint16_t pillTextLight;
};

constexpr ThemePalette kDarkTheme = {
    rgb565(13, 18, 28),    // bg
    rgb565(22, 30, 44),    // panel
    rgb565(30, 41, 59),    // panelAlt
    rgb565(15, 23, 38),    // headerBg
    rgb565(15, 23, 38),    // tabBg
    rgb565(30, 46, 72),    // tabActiveBg
    rgb565(51, 65, 85),    // border
    rgb565(241, 245, 249), // text
    rgb565(148, 163, 184), // textMuted
    rgb565(56, 189, 248),  // accent (sky)
    rgb565(16, 185, 129),  // emerald
    rgb565(245, 158, 11),  // amber
    rgb565(239, 68, 68),   // crimson
    rgb565(71, 85, 105),   // slate
    rgb565(30, 41, 59),    // btnBg
    rgb565(56, 189, 248),  // btnPressBg
    rgb565(10, 15, 24),    // pillTextDark
    rgb565(255, 255, 255), // pillTextLight
};

constexpr ThemePalette kLightTheme = {
    rgb565(241, 245, 249), // bg
    rgb565(255, 255, 255), // panel
    rgb565(226, 232, 240), // panelAlt
    rgb565(255, 255, 255), // headerBg
    rgb565(248, 250, 252), // tabBg
    rgb565(219, 234, 254), // tabActiveBg
    rgb565(203, 213, 225), // border
    rgb565(15, 23, 42),    // text
    rgb565(100, 116, 139), // textMuted
    rgb565(2, 132, 199),   // accent
    rgb565(5, 150, 105),   // emerald
    rgb565(217, 119, 6),   // amber
    rgb565(220, 38, 38),   // crimson
    rgb565(100, 116, 139), // slate
    rgb565(241, 245, 249), // btnBg
    rgb565(2, 132, 199),   // btnPressBg
    rgb565(15, 23, 42),    // pillTextDark
    rgb565(255, 255, 255), // pillTextLight
};

inline uint16_t blendRgb565(uint16_t bg, uint16_t fg, uint8_t a4) {
  if (a4 == 0) return bg;
  if (a4 >= 15) return fg;
  const uint32_t inv = 15u - a4;
  const uint32_t br = (bg >> 11) & 0x1Fu;
  const uint32_t bgG = (bg >> 5) & 0x3Fu;
  const uint32_t bb = bg & 0x1Fu;
  const uint32_t fr = (fg >> 11) & 0x1Fu;
  const uint32_t fgG = (fg >> 5) & 0x3Fu;
  const uint32_t fb = fg & 0x1Fu;
  const uint32_t r = (fr * a4 + br * inv + 7u) / 15u;
  const uint32_t g = (fgG * a4 + bgG * inv + 7u) / 15u;
  const uint32_t b = (fb * a4 + bb * inv + 7u) / 15u;
  return static_cast<uint16_t>((r << 11) | (g << 5) | b);
}

struct Canvas {
  uint16_t* fb;
  int16_t w;
  int16_t h;

  inline void putPixel(int16_t x, int16_t y, uint16_t color) const {
    if (x >= 0 && x < w && y >= 0 && y < h) {
      fb[static_cast<int32_t>(y) * w + x] = color;
    }
  }

  void fillRect(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint16_t color) const {
    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 > w) x1 = w;
    if (y1 > h) y1 = h;
    if (x0 >= x1 || y0 >= y1) return;
    for (int16_t y = y0; y < y1; ++y) {
      uint16_t* row = fb + static_cast<int32_t>(y) * w;
      for (int16_t x = x0; x < x1; ++x) {
        row[x] = color;
      }
    }
  }

  void fillRect(z1_layout::Rect r, uint16_t color) const {
    fillRect(r.x0, r.y0, r.x1, r.y1, color);
  }

  void drawRect(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint16_t color, int16_t thick = 1) const {
    fillRect(x0, y0, x1, static_cast<int16_t>(y0 + thick), color);
    fillRect(x0, static_cast<int16_t>(y1 - thick), x1, y1, color);
    fillRect(x0, y0, static_cast<int16_t>(x0 + thick), y1, color);
    fillRect(static_cast<int16_t>(x1 - thick), y0, x1, y1, color);
  }

  void drawRect(z1_layout::Rect r, uint16_t color, int16_t thick = 1) const {
    drawRect(r.x0, r.y0, r.x1, r.y1, color, thick);
  }

  void fillRoundRect(z1_layout::Rect r, int16_t rad, uint16_t color) const {
    const int16_t rw = r.width();
    const int16_t rh = r.height();
    if (rw <= 0 || rh <= 0) return;
    if (rad > rw / 2) rad = rw / 2;
    if (rad > rh / 2) rad = rh / 2;
    if (rad <= 1) {
      fillRect(r, color);
      return;
    }
    fillRect(r.x0 + rad, r.y0, r.x1 - rad, r.y1, color);
    fillRect(r.x0, r.y0 + rad, r.x1, r.y1 - rad, color);
    for (int16_t dy = 0; dy < rad; ++dy) {
      const int16_t dx = static_cast<int16_t>(std::sqrt(static_cast<float>(rad * rad - dy * dy)) + 0.5f);
      fillRect(r.x0 + rad - dx, r.y0 + rad - dy - 1, r.x1 - rad + dx, r.y0 + rad - dy, color);
      fillRect(r.x0 + rad - dx, r.y1 - rad + dy, r.x1 - rad + dx, r.y1 - rad + dy + 1, color);
    }
  }

  void drawCircle(int16_t cx, int16_t cy, int16_t r, uint16_t color, int16_t thick = 2) const {
    const int32_t rOut2 = static_cast<int32_t>(r) * r;
    const int32_t rIn = (r > thick) ? (r - thick) : 0;
    const int32_t rIn2 = rIn * rIn;
    for (int16_t dy = -r; dy <= r; ++dy) {
      const int16_t py = static_cast<int16_t>(cy + dy);
      if (py < 0 || py >= h) continue;
      for (int16_t dx = -r; dx <= r; ++dx) {
        const int32_t d2 = static_cast<int32_t>(dx) * dx + static_cast<int32_t>(dy) * dy;
        if (d2 <= rOut2 && d2 >= rIn2) {
          putPixel(static_cast<int16_t>(cx + dx), py, color);
        }
      }
    }
  }

  void fillCircle(int16_t cx, int16_t cy, int16_t r, uint16_t color) const {
    const int32_t r2 = static_cast<int32_t>(r) * r;
    for (int16_t dy = -r; dy <= r; ++dy) {
      const int16_t py = static_cast<int16_t>(cy + dy);
      if (py < 0 || py >= h) continue;
      const int16_t span = static_cast<int16_t>(std::sqrt(static_cast<float>(r2 - dy * dy)));
      fillRect(static_cast<int16_t>(cx - span), py, static_cast<int16_t>(cx + span + 1), static_cast<int16_t>(py + 1), color);
    }
  }

  void drawLine(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint16_t color, int16_t thick = 2) const {
    int dx = std::abs(static_cast<int>(x1) - static_cast<int>(x0));
    int dy = std::abs(static_cast<int>(y1) - static_cast<int>(y0));
    int sx = (x0 < x1) ? 1 : -1;
    int sy = (y0 < y1) ? 1 : -1;
    int err = dx - dy;
    const int16_t half = static_cast<int16_t>(thick / 2);
    while (true) {
      if (thick <= 1) {
        putPixel(x0, y0, color);
      } else {
        fillRect(static_cast<int16_t>(x0 - half), static_cast<int16_t>(y0 - half),
                 static_cast<int16_t>(x0 - half + thick), static_cast<int16_t>(y0 - half + thick), color);
      }
      if (x0 == x1 && y0 == y1) break;
      const int e2 = err * 2;
      if (e2 > -dy) {
        err -= dy;
        x0 = static_cast<int16_t>(x0 + sx);
      }
      if (e2 < dx) {
        err += dx;
        y0 = static_cast<int16_t>(y0 + sy);
      }
    }
  }

  // Smooth 4-bit (16-level) FreeType anti-aliased TrueType font renderer
  int16_t measureText(const char* s, int16_t fontPx, bool bold = false, bool mono = false) const {
    if (!s || !*s || fontPx <= 0) return 0;
    const auto& face = smooth_fonts::pickFace(fontPx, bold, mono);
    int32_t total = 0;
    for (const char* p = s; *p; ++p) {
      const uint8_t ch = static_cast<uint8_t>(*p);
      if (ch >= face.firstChar && ch <= face.lastChar) {
        total += face.glyphs[ch - face.firstChar].xAdv;
      }
    }
    return static_cast<int16_t>(total);
  }

  void drawText(int16_t x, int16_t y, const char* s, int16_t fontPx, uint16_t color, bool bold = false, bool mono = false) const {
    if (!s || !*s || fontPx <= 0) return;
    const auto& face = smooth_fonts::pickFace(fontPx, bold, mono);
    int16_t curX = x;

    for (const char* p = s; *p; ++p) {
      const uint8_t ch = static_cast<uint8_t>(*p);
      if (ch >= face.firstChar && ch <= face.lastChar) {
        const auto& g = face.glyphs[ch - face.firstChar];
        if (g.w > 0 && g.h > 0) {
          const int16_t gx0 = static_cast<int16_t>(curX + g.xOff);
          const int16_t gy0 = static_cast<int16_t>(y + g.yOff);
          const uint8_t* bmp = face.bitmap + g.offset;
          const uint32_t gw = g.w;
          const uint32_t gh = g.h;
          for (uint32_t py = 0; py < gh; ++py) {
            const int16_t dstY = static_cast<int16_t>(gy0 + static_cast<int16_t>(py));
            if (dstY < 0 || dstY >= h) continue;
            uint16_t* row = fb + static_cast<int32_t>(dstY) * w;
            const uint32_t rowBase = py * gw;
            for (uint32_t px = 0; px < gw; ++px) {
              const int16_t dstX = static_cast<int16_t>(gx0 + static_cast<int16_t>(px));
              if (dstX < 0 || dstX >= w) continue;
              const uint32_t idx = rowBase + px;
              const uint8_t packed = bmp[idx >> 1];
              const uint8_t a4 = (idx & 1u) ? (packed & 0x0Fu) : (packed >> 4);
              if (a4 > 0) {
                row[dstX] = blendRgb565(row[dstX], color, a4);
              }
            }
          }
        }
        curX = static_cast<int16_t>(curX + g.xAdv);
        if (curX >= w) break;
      }
    }
  }

  void drawTextRight(int16_t xRight, int16_t y, const char* s, int16_t fontPx, uint16_t color, bool bold = false, bool mono = false) const {
    const int16_t tw = measureText(s, fontPx, bold, mono);
    drawText(static_cast<int16_t>(xRight - tw), y, s, fontPx, color, bold, mono);
  }

  void drawTextCentered(z1_layout::Rect r, const char* s, int16_t fontPx, uint16_t color, bool bold = false, bool mono = false) const {
    if (!s || !*s || fontPx <= 0) return;
    const auto& face = smooth_fonts::pickFace(fontPx, bold, mono);
    const int16_t maxW = static_cast<int16_t>(r.width() - 8);
    const int16_t tw = measureText(s, fontPx, bold, mono);
    const int16_t ty = static_cast<int16_t>(r.y0 + (r.height() - static_cast<int16_t>(face.capHeight)) / 2);
    if (tw <= maxW || maxW <= 0) {
      const int16_t tx = static_cast<int16_t>(r.x0 + (r.width() - tw) / 2);
      drawText(tx, ty, s, fontPx, color, bold, mono);
    } else {
      drawTextClipped(static_cast<int16_t>(r.x0 + 4), ty, maxW, s, fontPx, color, bold, mono);
    }
  }

  void drawTextClipped(int16_t x, int16_t y, int16_t maxW, const char* s, int16_t fontPx, uint16_t color, bool bold = false, bool mono = false) const {
    if (!s || !*s || maxW <= 0 || fontPx <= 0) return;
    if (measureText(s, fontPx, bold, mono) <= maxW) {
      drawText(x, y, s, fontPx, color, bold, mono);
      return;
    }
    const auto& face = smooth_fonts::pickFace(fontPx, bold, mono);
    const int16_t ellW = measureText("...", fontPx, bold, mono);
    const int16_t limit = (maxW > ellW) ? static_cast<int16_t>(maxW - ellW) : maxW;
    char buf[96];
    int outLen = 0;
    int32_t acc = 0;
    for (const char* p = s; *p && outLen < static_cast<int>(sizeof(buf) - 4); ++p) {
      const uint8_t ch = static_cast<uint8_t>(*p);
      int16_t adv = 0;
      if (ch >= face.firstChar && ch <= face.lastChar) {
        adv = face.glyphs[ch - face.firstChar].xAdv;
      }
      if (acc + adv > limit) break;
      buf[outLen++] = *p;
      acc += adv;
    }
    if (maxW > ellW && outLen > 0) {
      buf[outLen++] = '.';
      buf[outLen++] = '.';
      buf[outLen++] = '.';
    }
    buf[outLen] = '\0';
    drawText(x, y, buf, fontPx, color, bold, mono);
  }
};

// Quick-Settings drawer layout (800x480 logical space, scaled via z1_layout::scaleRect)
constexpr z1_layout::Rect kSetModalRect = {44, 46, 756, 468};

// Row 1: Brightness slider + inc/dec buttons
constexpr z1_layout::Rect kSetBrightDecBtn = {196, 94, 246, 134};
constexpr z1_layout::Rect kSetBrightSlider = {254, 94, 678, 134};
constexpr z1_layout::Rect kSetBrightIncBtn = {686, 94, 736, 134};

// Row 2: Theme (Dark / Light) | Orientation (0 deg / 180 deg)
constexpr z1_layout::Rect kSetThemeDarkBtn = {142, 146, 266, 184};
constexpr z1_layout::Rect kSetThemeLightBtn = {272, 146, 394, 184};
constexpr z1_layout::Rect kSetRot0Btn = {502, 146, 616, 184};
constexpr z1_layout::Rect kSetRot180Btn = {622, 146, 736, 184};

// Row 3: Abort Confirmation Mode (neutral selector, not colored like a danger button)
constexpr z1_layout::Rect kSetAbort2xBtn = {196, 196, 462, 234};
constexpr z1_layout::Rect kSetAbortHoldBtn = {470, 196, 736, 234};

// Row 4: Poll Rate options (2s / 5s / 10s / 30s) + blue Refresh icon button
constexpr uint16_t kPollOpts[4] = {2, 5, 10, 30};
constexpr const char* kPollLabels[4] = {"2s", "5s", "10s", "30s"};
constexpr z1_layout::Rect kSetPollOptRects[4] = {
    {196, 246, 310, 284},
    {316, 246, 430, 284},
    {436, 246, 550, 284},
    {556, 246, 670, 284},
};
constexpr z1_layout::Rect kSetRefreshBtn = {680, 246, 736, 284};

// Row 5: Screen Off (backlight off, touch to wake)
constexpr uint16_t kScreenOffOpts[4] = {60, 300, 900, 0};
constexpr const char* kScreenOffLabels[4] = {"1m", "5m", "15m", "NEVER"};
constexpr z1_layout::Rect kSetScreenOffRects[4] = {
    {196, 296, 326, 334},
    {332, 296, 462, 334},
    {468, 296, 598, 334},
    {604, 296, 736, 334},
};

// Row 6: Deep Sleep (BOOT button to wake)
constexpr uint16_t kSleepOpts[5] = {5, 15, 30, 60, 0};
constexpr const char* kSleepLabels[5] = {"5m", "15m", "30m", "60m", "NEVER"};
constexpr z1_layout::Rect kSetSleepRects[5] = {
    {196, 346, 299, 384},
    {305, 346, 408, 384},
    {414, 346, 517, 384},
    {523, 346, 626, 384},
    {632, 346, 736, 384},
};

// Row 7: Bottom action buttons (blue = exits menu into action)
constexpr z1_layout::Rect kSetWebCfgBtn = {64, 402, 476, 452};
constexpr z1_layout::Rect kSetCloseBtn = {490, 402, 736, 452};

constexpr uint32_t kAbortArmWindowMs = 3000;
constexpr uint32_t kAbortHoldDurationMs = 1500;

// Web Config overlay exit button (in 800x480 logical space)
constexpr z1_layout::Rect kWebExitBtn = {230, 368, 570, 434};

// Jog / Movement Control Mode layout (inside CONTROL tab, 800x480 logical space)
constexpr z1_layout::Rect kJogBackBtn = {14, 52, 128, 94};
constexpr z1_layout::Rect kJogUnlockBtn = {134, 52, 234, 94};
// Top-level Control tab Quick Move button (bottom of left coordinates panel)
constexpr z1_layout::Rect kCtrlQuickMoveBtn = {34, 360, 200, 412};
constexpr z1_layout::Rect kCtrlPauseAfterOpBtn = {210, 360, 376, 412};
constexpr z1_layout::Rect kJogAxisCards[3] = {
    {14, 102, 234, 166}, // X
    {14, 174, 234, 238}, // Y
    {14, 246, 234, 310}, // Z
};
constexpr float kJogStepValues[3] = {0.1f, 1.0f, 10.0f};
constexpr const char* kJogStepLabels[3] = {"0.1", "1", "10"};
constexpr z1_layout::Rect kJogStepBtns[3] = {
    {14, 322, 84, 366},
    {89, 322, 159, 366},
    {164, 322, 234, 366},
};
constexpr z1_layout::Rect kJogStatusBox = {14, 374, 234, 426};

// Center XY Panel: 3-zone concentric joystick + embedded cardinal step buttons
constexpr z1_layout::Rect kJogXyPanel = {246, 52, 584, 426};
constexpr int16_t kJogXyCx = 415;
constexpr int16_t kJogXyCy = 239;
constexpr int16_t kJogXyR0 = 18;  // Deadzone
constexpr int16_t kJogXyR1 = 44;  // Zone 1: SLOW (emerald)
constexpr int16_t kJogXyR2 = 72;  // Zone 2: MED  (sky blue)
constexpr int16_t kJogXyR3 = 100; // Zone 3: FAST (amber)
constexpr z1_layout::Rect kJogYMinusBtn = {348, 60, 482, 114}; // Top (-Y = back of Z1)
constexpr z1_layout::Rect kJogYPlusBtn = {348, 364, 482, 418}; // Bottom (+Y = front of Z1)
constexpr z1_layout::Rect kJogXMinusBtn = {254, 185, 308, 293};
constexpr z1_layout::Rect kJogXPlusBtn = {522, 185, 576, 293};

// Right Z Panel: 3-zone vertical speed lever + embedded Z+ / Z- step buttons
constexpr z1_layout::Rect kJogZPanel = {596, 52, 786, 426};
constexpr z1_layout::Rect kJogZPlusBtn = {610, 60, 772, 114};
constexpr z1_layout::Rect kJogZMinusBtn = {610, 364, 772, 418};
constexpr z1_layout::Rect kJogZTrack = {624, 126, 758, 352}; // cy=239, halfH=113

constexpr uint32_t kJoyPulseIntervalMs = 180;

// Numeric Keypad Modal (Goto / Move-by text entry)
constexpr z1_layout::Rect kKeypadModal = {156, 50, 644, 430};
constexpr z1_layout::Rect kKeypadAbsBtn = {306, 58, 444, 96};
constexpr z1_layout::Rect kKeypadRelBtn = {452, 58, 576, 96};
constexpr z1_layout::Rect kKeypadCloseBtn = {584, 58, 632, 96};
constexpr z1_layout::Rect kKeypadDisplay = {172, 106, 628, 162};

// Quick Move Preset Picker Modal (2-tap safety: QUICK -> preset -> auto-close)
struct QuickMovePreset {
  const char* target;
  const char* label;
  const char* sublabel;
};

constexpr QuickMovePreset kQuickMovePresets[4] = {
    {"clearance",   "CLEARANCE",   "PARK"},
    {"work_origin", "WORK ORIGIN", "X0 Y0"},
    {"anchor1",     "ANCHOR 1",    "FIXTURE 1"},
    {"anchor2",     "ANCHOR 2",    "FIXTURE 2"},
};

constexpr z1_layout::Rect kQuickMoveModal = {140, 72, 660, 412};
constexpr z1_layout::Rect kQuickMoveCloseBtn = {600, 80, 648, 118};
constexpr z1_layout::Rect kQuickMoveCancelBtn = {280, 354, 520, 398};

z1_layout::Rect quickMoveBtnRect(int idx) {
  const int row = idx / 2;
  const int col = idx % 2;
  const int16_t x0 = static_cast<int16_t>(160 + col * 246);
  const int16_t y0 = static_cast<int16_t>(142 + row * 102);
  return z1_layout::Rect{x0, y0, static_cast<int16_t>(x0 + 234), static_cast<int16_t>(y0 + 90)};
}

constexpr const char* kKeypadKeys[16] = {
    "7", "8", "9", "BKSP",
    "4", "5", "6", "CLR",
    "1", "2", "3", "0.0",
    "+/-", "0", ".", "GO",
};

z1_layout::Rect keypadKeyRect(int idx) {
  const int row = idx / 4;
  const int col = idx % 4;
  const int16_t x0 = static_cast<int16_t>(172 + col * 116);
  const int16_t y0 = static_cast<int16_t>(172 + row * 62);
  return z1_layout::Rect{x0, y0, static_cast<int16_t>(x0 + 108), static_cast<int16_t>(y0 + 54)};
}

bool isStatePaused(const z1_client::MonitorState& st) {
  return st.tcWait ||
         st.state.equalsIgnoreCase("Hold") ||
         st.state.equalsIgnoreCase("Pause") ||
         st.state.equalsIgnoreCase("Tool") ||
         st.state.equalsIgnoreCase("Door") ||
         st.state.equalsIgnoreCase("Wait");
}

bool isCncIdleForJog(const z1_client::MonitorState& st, const UiContext& ctx, uint32_t nowMs) {
  if (!st.online || !st.machineConnected) return false;
  if (st.jogOk) return true;
  if (st.rpm >= 10) return false;
  if (st.state.equalsIgnoreCase("Idle") || st.state.equalsIgnoreCase("Check") ||
      st.state.equalsIgnoreCase("Jog") || st.state.equalsIgnoreCase("Hold") ||
      st.state.equalsIgnoreCase("Pause")) {
    return true;
  }
  if (st.state.equalsIgnoreCase("Run") && !st.tcWait && st.pct == 0 &&
      ctx.lastManualJogMs != 0 && (nowMs - ctx.lastManualJogMs) < 8000u) {
    return true;
  }
  return false;
}

uint16_t axisColor(uint8_t axis, const ThemePalette& pal, bool darkTheme) {
  if (axis == 0) return darkTheme ? rgb565(255, 112, 112) : pal.crimson;
  if (axis == 1) return darkTheme ? rgb565(74, 222, 128) : pal.emerald;
  return pal.accent;
}

uint16_t zoneColor(uint8_t zone, const ThemePalette& pal) {
  if (zone == 1) return pal.emerald;
  if (zone == 2) return pal.accent;
  if (zone >= 3) return pal.amber;
  return pal.slate;
}

uint16_t stateColor(const z1_client::MonitorState& st, const ThemePalette& pal) {
  if (!st.online || !st.machineConnected || st.state == "Alarm") {
    return pal.crimson;
  }
  if (st.tcWait || st.state == "Tool" || st.state == "Hold" || st.state == "Pause") {
    return pal.amber;
  }
  if (st.state == "Run") {
    return pal.emerald;
  }
  return pal.slate;
}

String stateBadgeText(const z1_client::MonitorState& st, uint32_t nowMs) {
  if (!st.online) {
    return z1_client::formatOfflineAge(nowMs);
  }
  if (!st.machineConnected) {
    return "CNC OFFLINE";
  }
  if (st.tcWait || st.state == "Tool") {
    return "TOOL CHANGE";
  }
  if (st.state == "Run") return "RUN";
  if (st.state == "Hold" || st.state == "Pause") return "HOLD";
  if (st.state == "Alarm") return "ALARM";
  if (st.state == "Idle") return "IDLE";
  String upper = st.state;
  upper.toUpperCase();
  return upper;
}

void drawHeader(const Canvas& c,
                const ThemePalette& pal,
                const z1_client::MonitorState& st,
                uint32_t nowMs) {
  const auto hdr = z1_layout::scaleRect(z1_layout::kHeaderRect, c.w, c.h);
  c.fillRect(hdr, pal.headerBg);
  c.fillRect(hdr.x0, static_cast<int16_t>(hdr.y1 - 1), hdr.x1, hdr.y1, pal.border);

  // Status pill
  const auto pill = z1_layout::scaleRect(z1_layout::kHeaderOfflineRect, c.w, c.h);
  const uint16_t pillCol = stateColor(st, pal);
  c.fillRoundRect(pill, 6, pillCol);
  const String badge = stateBadgeText(st, nowMs);
  const int16_t badgeFont = z1_layout::scaleFontPx(14, c.w, c.h);
  c.drawTextCentered(pill, badge.c_str(), badgeFont, pal.pillTextLight, true);

  // Right side: Feed %, Speed %, Wi-Fi/sync indicator dot (right-aligned so it never overflows)
  const int16_t dotCx = static_cast<int16_t>(c.w - z1_layout::scaleX(20, c.w));
  const int16_t dotCy = hdr.cy();
  const int16_t dotR = std::max<int16_t>(4, z1_layout::scaleX(6, c.w));
  const uint16_t dotCol = st.online ? pal.emerald : (z1_client::isWifiConnected() ? pal.amber : pal.crimson);
  c.fillCircle(dotCx, dotCy, dotR, dotCol);

  char ovBuf[36];
  uint16_t ovCol = pal.textMuted;
  if (st.fwMismatch) {
    std::snprintf(ovBuf, sizeof(ovBuf), "FW!  F%d%% S%d%%", st.feedOv, st.spindleOv);
    ovCol = pal.amber;
  } else if (st.xferActive) {
    const char* dirTag = (st.xferDir == "ul") ? "UL" : "DL";
    std::snprintf(ovBuf, sizeof(ovBuf), "%s %d%%", dirTag, st.xferPct);
    ovCol = (st.xferDir == "ul") ? pal.amber : pal.accent;
  } else {
    std::snprintf(ovBuf, sizeof(ovBuf), "F%d%%  S%d%%", st.feedOv, st.spindleOv);
  }
  const int16_t ovFont = z1_layout::scaleFontPx(15, c.w, c.h);
  const int16_t ovRight = static_cast<int16_t>(dotCx - dotR - z1_layout::scaleX(14, c.w));
  const int16_t ovW = c.measureText(ovBuf, ovFont, true, false);
  const int16_t ovY = static_cast<int16_t>(hdr.y0 + (hdr.height() - smooth_fonts::pickFace(ovFont, true, false).capHeight) / 2);
  c.drawTextRight(ovRight, ovY, ovBuf, ovFont, ovCol, true, false);

  // Job title clipped cleanly between status pill and overrides
  const int16_t titleX0 = static_cast<int16_t>(pill.x1 + z1_layout::scaleX(14, c.w));
  const int16_t titleMaxW = static_cast<int16_t>((ovRight - ovW) - titleX0 - z1_layout::scaleX(14, c.w));
  const String title = st.jobTitle.isEmpty() ? String("Makera Z1 Ready") : st.jobTitle;
  const int16_t titleFont = z1_layout::scaleFontPx(17, c.w, c.h);
  const int16_t titleY = static_cast<int16_t>(hdr.y0 + (hdr.height() - smooth_fonts::pickFace(titleFont, true, false).capHeight) / 2);
  c.drawTextClipped(titleX0, titleY, titleMaxW, title.c_str(), titleFont, pal.text, true, false);

  // Pull-down grip bar
  const auto grip = z1_layout::scaleRect(z1_layout::kHeaderGripRect, c.w, c.h);
  c.fillRect(grip, pal.textMuted);
}

void drawTabBar(const Canvas& c, const ThemePalette& pal, int activeTab) {
  const auto bar = z1_layout::scaleRect(z1_layout::kTabBarRect, c.w, c.h);
  c.fillRect(bar, pal.tabBg);
  c.fillRect(bar.x0, bar.y0, bar.x1, static_cast<int16_t>(bar.y0 + 1), pal.border);

  const int16_t tabFont = z1_layout::scaleFontPx(14, c.w, c.h);
  for (size_t i = 0; i < z1_layout::kTabCount; ++i) {
    const auto& td = z1_layout::kTabs[i];
    const z1_layout::Rect tr{
        z1_layout::scaleX(td.x0, c.w),
        bar.y0,
        z1_layout::scaleX(td.x1, c.w),
        bar.y1,
    };
    const bool isActive = (static_cast<int>(td.index) == activeTab);
    if (isActive) {
      c.fillRect(tr, pal.tabActiveBg);
      c.fillRect(tr.x0, tr.y0, tr.x1, static_cast<int16_t>(tr.y0 + 3), pal.accent);
    }
    if (i > 0) {
      c.fillRect(tr.x0, static_cast<int16_t>(tr.y0 + 6), static_cast<int16_t>(tr.x0 + 1), static_cast<int16_t>(tr.y1 - 6), pal.border);
    }
    c.drawTextCentered(tr, td.label, tabFont, isActive ? pal.accent : pal.textMuted, isActive);
  }
}

String formatBytesCompact(uint32_t bytes) {
  char buf[24];
  if (bytes >= 1048576u) {
    std::snprintf(buf, sizeof(buf), "%.2f MB", static_cast<double>(bytes) / 1048576.0);
  } else if (bytes >= 1024u) {
    std::snprintf(buf, sizeof(buf), "%.0f KB", static_cast<double>(bytes) / 1024.0);
  } else {
    std::snprintf(buf, sizeof(buf), "%u B", static_cast<unsigned>(bytes));
  }
  return String(buf);
}

const char* xferStageLabel(const z1_client::MonitorState& st) {
  if (st.xferStage == "checking_md5") return "CHECKING MD5";
  if (st.xferStage == "starting") return "STARTING JOB";
  if (st.xferStage == "uploading" || st.xferDir == "ul") return "UPLOADING";
  return "DOWNLOADING";
}

uint16_t xferAccentColor(const z1_client::MonitorState& st, const ThemePalette& pal) {
  if (st.xferStage == "starting") return pal.emerald;
  if (st.xferStage == "checking_md5" || st.xferStage == "uploading" || st.xferDir == "ul") {
    return pal.amber;
  }
  return pal.accent;
}

void drawTransferBanner(const Canvas& c,
                        const ThemePalette& pal,
                        const z1_client::MonitorState& st) {
  const auto box = z1_layout::scaleRect({18, 50, 782, 98}, c.w, c.h);
  const uint16_t col = xferAccentColor(st, pal);
  c.fillRoundRect(box, 8, pal.panel);
  c.drawRect(box, col, 2);

  // Direction / Stage badge pill on left
  const char* lbl = xferStageLabel(st);
  const int16_t pillFont = z1_layout::scaleFontPx(13, c.w, c.h);
  const int16_t lblW = c.measureText(lbl, pillFont, true, false);
  const int16_t pillX0 = static_cast<int16_t>(box.x0 + z1_layout::scaleX(10, c.w));
  const int16_t pillY0 = static_cast<int16_t>(box.y0 + z1_layout::scaleY(6, c.h));
  const int16_t pillH = z1_layout::scaleY(22, c.h);
  const int16_t pillW = static_cast<int16_t>(lblW + z1_layout::scaleX(16, c.w));
  const z1_layout::Rect pill{pillX0, pillY0, static_cast<int16_t>(pillX0 + pillW), static_cast<int16_t>(pillY0 + pillH)};
  c.fillRoundRect(pill, 5, col);
  const uint16_t pillTxtCol = (col == pal.amber) ? pal.pillTextDark : pal.pillTextLight;
  c.drawTextCentered(pill, lbl, pillFont, pillTxtCol, true);

  // Right side: pct + MB transferred/total
  char statsBuf[48];
  if (st.xferTotalBytes > 0u) {
    if (st.xferTotalBytes >= 1048576u) {
      std::snprintf(statsBuf, sizeof(statsBuf), "%d%%  %.2f / %.2f MB",
                    st.xferPct,
                    static_cast<double>(st.xferDoneBytes) / 1048576.0,
                    static_cast<double>(st.xferTotalBytes) / 1048576.0);
    } else {
      std::snprintf(statsBuf, sizeof(statsBuf), "%d%%  %s / %s",
                    st.xferPct,
                    formatBytesCompact(st.xferDoneBytes).c_str(),
                    formatBytesCompact(st.xferTotalBytes).c_str());
    }
  } else {
    std::snprintf(statsBuf, sizeof(statsBuf), "%d%%", st.xferPct);
  }
  const int16_t infoFont = z1_layout::scaleFontPx(15, c.w, c.h);
  const int16_t statsRight = static_cast<int16_t>(box.x1 - z1_layout::scaleX(12, c.w));
  const int16_t statsW = c.measureText(statsBuf, infoFont, true, true);
  const int16_t textY = static_cast<int16_t>(
      pillY0 + (pillH - static_cast<int16_t>(smooth_fonts::pickFace(infoFont, true, true).capHeight)) / 2);
  c.drawTextRight(statsRight, textY, statsBuf, infoFont, col, true, true);

  // Filename clipped cleanly between pill and stats
  const int16_t fileX0 = static_cast<int16_t>(pill.x1 + z1_layout::scaleX(10, c.w));
  const int16_t fileMaxW = static_cast<int16_t>((statsRight - statsW) - fileX0 - z1_layout::scaleX(10, c.w));
  const String fname = st.xferFile.isEmpty() ? String("SD Card Transfer") : st.xferFile;
  c.drawTextClipped(fileX0, textY, fileMaxW, fname.c_str(), infoFont, pal.text, false, false);

  // Crisp progress bar along bottom of banner
  const z1_layout::Rect bar{
      static_cast<int16_t>(box.x0 + z1_layout::scaleX(10, c.w)),
      static_cast<int16_t>(box.y1 - z1_layout::scaleY(13, c.h)),
      static_cast<int16_t>(box.x1 - z1_layout::scaleX(10, c.w)),
      static_cast<int16_t>(box.y1 - z1_layout::scaleY(5, c.h)),
  };
  c.fillRoundRect(bar, 4, pal.panelAlt);
  const int pctClamped = std::max(0, std::min(100, st.xferPct));
  const int16_t fillW = static_cast<int16_t>((static_cast<int32_t>(bar.width()) * pctClamped) / 100);
  if (fillW > 2) {
    c.fillRoundRect({bar.x0, bar.y0, static_cast<int16_t>(bar.x0 + fillW), bar.y1}, 4, col);
  }
}

void drawOverviewTab(const Canvas& c,
                     const ThemePalette& pal,
                     const z1_client::MonitorState& st,
                     uint32_t nowMs) {
  const bool showXfer = st.xferActive;
  if (showXfer) {
    drawTransferBanner(c, pal, st);
  }

  // Hero card
  const auto hero = z1_layout::scaleRect(
      showXfer ? z1_layout::Rect{18, 106, 782, 224} : z1_layout::Rect{18, 58, 782, 206},
      c.w, c.h);
  c.fillRoundRect(hero, 10, pal.panel);
  c.drawRect(hero, pal.border, 1);

  char pctBuf[16];
  std::snprintf(pctBuf, sizeof(pctBuf), "%d%%", st.pct);
  const int16_t pctFont = z1_layout::scaleFontPx(showXfer ? 44 : 54, c.w, c.h);
  c.drawText(static_cast<int16_t>(hero.x0 + z1_layout::scaleX(22, c.w)),
             static_cast<int16_t>(hero.y0 + z1_layout::scaleY(showXfer ? 16 : 24, c.h)),
             pctBuf,
             pctFont,
             pal.text,
             true,
             true);

  // Remaining & wall finish on right of hero
  const int16_t rightX = static_cast<int16_t>(hero.x0 + z1_layout::scaleX(260, c.w));
  const String remStr = String("REM ") + z1_client::formatDuration(st.remSec);
  c.drawText(rightX,
             static_cast<int16_t>(hero.y0 + z1_layout::scaleY(showXfer ? 14 : 20, c.h)),
             remStr.c_str(),
             z1_layout::scaleFontPx(showXfer ? 24 : 28, c.w, c.h),
             pal.accent,
             true);

  String finStr = "FINISH --:--";
  if (z1_client::hasWallClock() && st.remSec > 0) {
    finStr = String("FINISH ") + z1_client::formatWallClock(z1_client::currentEpochSec(nowMs) + st.remSec);
  }
  c.drawText(rightX,
             static_cast<int16_t>(hero.y0 + z1_layout::scaleY(showXfer ? 48 : 60, c.h)),
             finStr.c_str(),
             z1_layout::scaleFontPx(showXfer ? 16 : 18, c.w, c.h),
             pal.textMuted,
             false);

  // Progress bar
  const auto pBar = z1_layout::scaleRect(
      showXfer ? z1_layout::Rect{40, 184, 760, 210} : z1_layout::Rect{40, 152, 760, 184},
      c.w, c.h);
  c.fillRoundRect(pBar, 8, pal.panelAlt);
  const int16_t fillW = static_cast<int16_t>((static_cast<int32_t>(pBar.width()) * st.pct) / 100);
  if (fillW > 2) {
    c.fillRoundRect({pBar.x0, pBar.y0, static_cast<int16_t>(pBar.x0 + fillW), pBar.y1},
                    8,
                    st.tcWait ? pal.amber : pal.emerald);
  }

  // Middle info cards: Active Tool + Operation (left) and Tool Swap Status (right)
  const auto leftCard = z1_layout::scaleRect(
      showXfer ? z1_layout::Rect{18, 232, 444, 348} : z1_layout::Rect{18, 220, 444, 344},
      c.w, c.h);
  const auto rightCard = z1_layout::scaleRect(
      showXfer ? z1_layout::Rect{460, 232, 782, 348} : z1_layout::Rect{460, 220, 782, 344},
      c.w, c.h);
  c.fillRoundRect(leftCard, 10, pal.panel);
  c.drawRect(leftCard, pal.border, 1);
  const bool spWaitBanner = !st.tcWait && st.spWait;
  const bool spSooner = !st.tcWait && !spWaitBanner && st.spHas &&
                        (!st.tcHas || st.spEtaSec <= st.tcEtaSec);
  const bool rightAlert = st.tcWait || spWaitBanner;
  c.fillRoundRect(rightCard, 10, rightAlert ? pal.amber : pal.panel);
  c.drawRect(rightCard, rightAlert ? pal.amber : pal.border, rightAlert ? 2 : 1);

  const int16_t lblFont = z1_layout::scaleFontPx(13, c.w, c.h);
  const int16_t valFont = z1_layout::scaleFontPx(20, c.w, c.h);
  const int16_t subFont = z1_layout::scaleFontPx(16, c.w, c.h);

  c.drawText(static_cast<int16_t>(leftCard.x0 + 16), static_cast<int16_t>(leftCard.y0 + 12), "ACTIVE TOOL & OPERATION", lblFont, pal.textMuted, true);
  char toolLine[80];
  if (st.activeTool > 0) {
    std::snprintf(toolLine, sizeof(toolLine), "T%d %s", st.activeTool, st.activeToolName.c_str());
  } else {
    std::snprintf(toolLine, sizeof(toolLine), "%s", st.activeToolName.isEmpty() ? "No Active Tool" : st.activeToolName.c_str());
  }
  c.drawTextClipped(static_cast<int16_t>(leftCard.x0 + 16), static_cast<int16_t>(leftCard.y0 + 38), static_cast<int16_t>(leftCard.width() - 32), toolLine, valFont, pal.text, true);
  c.drawTextClipped(static_cast<int16_t>(leftCard.x0 + 16), static_cast<int16_t>(leftCard.y0 + 76), static_cast<int16_t>(leftCard.width() - 32), st.opName.isEmpty() ? "Idle" : st.opName.c_str(), subFont, pal.accent, false);

  const uint16_t swapTitleCol = rightAlert ? pal.pillTextDark : pal.textMuted;
  const uint16_t swapMainCol = rightAlert ? pal.pillTextDark : pal.text;
  const char* rightHdr = st.tcWait
                             ? "PAUSED FOR TOOL SWAP"
                             : (spWaitBanner ? "PAUSED AFTER OP"
                                             : (spSooner ? "SCHEDULED PAUSE" : "NEXT TOOL SWAP"));
  c.drawText(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 12),
             rightHdr, lblFont, swapTitleCol, true);
  if (st.tcWait) {
    char swapNow[64];
    std::snprintf(swapNow, sizeof(swapNow), "LOAD T%d NOW", st.tcTool);
    c.drawTextClipped(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 38), static_cast<int16_t>(rightCard.width() - 32), swapNow, valFont, swapMainCol, true);
    c.drawTextClipped(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 76), static_cast<int16_t>(rightCard.width() - 32), st.tcName.c_str(), subFont, swapMainCol, false);
  } else if (spWaitBanner) {
    c.drawTextClipped(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 38), static_cast<int16_t>(rightCard.width() - 32), "AUTO HOLD ACTIVE", valFont, swapMainCol, true);
    c.drawTextClipped(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 76), static_cast<int16_t>(rightCard.width() - 32), st.spOp.isEmpty() ? "Resume or Abort" : st.spOp.c_str(), subFont, swapMainCol, false);
  } else if (spSooner) {
    char spEta[64];
    std::snprintf(spEta, sizeof(spEta), "Pause in %s", z1_client::formatDuration(st.spEtaSec).c_str());
    c.drawTextClipped(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 38), static_cast<int16_t>(rightCard.width() - 32), spEta, valFont, pal.amber, true);
    c.drawTextClipped(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 76), static_cast<int16_t>(rightCard.width() - 32), st.spOp.isEmpty() ? "After current op" : st.spOp.c_str(), subFont, pal.textMuted, false);
  } else if (st.tcHas) {
    char swapEta[64];
    std::snprintf(swapEta, sizeof(swapEta), "T%d in %s", st.tcTool, z1_client::formatDuration(st.tcEtaSec).c_str());
    c.drawTextClipped(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 38), static_cast<int16_t>(rightCard.width() - 32), swapEta, valFont, pal.amber, true);
    c.drawTextClipped(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 76), static_cast<int16_t>(rightCard.width() - 32), st.tcName.c_str(), subFont, pal.textMuted, false);
  } else {
    c.drawText(static_cast<int16_t>(rightCard.x0 + 16), static_cast<int16_t>(rightCard.y0 + 44), "No More Swaps", valFont, pal.emerald, true);
  }

  // Segmented tool-stage timeline bar
  const auto segBox = z1_layout::scaleRect({18, 358, 782, 422}, c.w, c.h);
  c.fillRoundRect(segBox, 10, pal.panel);
  c.drawRect(segBox, pal.border, 1);

  const int nSegs = static_cast<int>(st.tools.size());
  if (nSegs > 0) {
    const int16_t pad = 12;
    const int16_t gap = 6;
    const int16_t availW = static_cast<int16_t>(segBox.width() - pad * 2 - gap * (nSegs - 1));
    const int16_t segW = std::max<int16_t>(16, static_cast<int16_t>(availW / nSegs));
    const int16_t segFont = z1_layout::scaleFontPx(14, c.w, c.h);
    for (int i = 0; i < nSegs; ++i) {
      const int16_t sx0 = static_cast<int16_t>(segBox.x0 + pad + i * (segW + gap));
      const z1_layout::Rect sr{sx0, static_cast<int16_t>(segBox.y0 + 10), static_cast<int16_t>(sx0 + segW), static_cast<int16_t>(segBox.y1 - 10)};
      uint16_t sc = pal.panelAlt;
      uint16_t tc = pal.textMuted;
      if (st.tools[i].status == 2) {
        sc = pal.emerald;
        tc = pal.pillTextLight;
      } else if (st.tools[i].status == 1) {
        sc = st.tcWait ? pal.amber : pal.accent;
        tc = pal.pillTextDark;
      }
      c.fillRoundRect(sr, 6, sc);
      c.drawTextCentered(sr, st.tools[i].label.c_str(), segFont, tc, true);
    }
  } else {
    c.drawTextCentered(segBox, "Waiting for job tool timeline...", z1_layout::scaleFontPx(15, c.w, c.h), pal.textMuted, false);
  }
}

void drawClockTab(const Canvas& c,
                  const ThemePalette& pal,
                  const z1_client::MonitorState& st,
                  uint32_t nowMs) {
  const bool showXfer = st.xferActive;
  if (showXfer) {
    drawTransferBanner(c, pal, st);
  }

  const auto mainCard = z1_layout::scaleRect(
      showXfer ? z1_layout::Rect{18, 106, 782, 274} : z1_layout::Rect{18, 58, 782, 266},
      c.w, c.h);
  c.fillRoundRect(mainCard, 12, pal.panel);
  c.drawRect(mainCard, pal.border, 1);

  const int16_t lblFont = z1_layout::scaleFontPx(15, c.w, c.h);
  c.drawTextCentered({mainCard.x0, static_cast<int16_t>(mainCard.y0 + (showXfer ? 10 : 14)), mainCard.x1, static_cast<int16_t>(mainCard.y0 + (showXfer ? 32 : 38))},
                     "ESTIMATED TIME REMAINING", lblFont, pal.textMuted, true);

  const String remStr = z1_client::formatDuration(st.remSec);
  c.drawTextCentered({mainCard.x0, static_cast<int16_t>(mainCard.y0 + (showXfer ? 36 : 48)), mainCard.x1, static_cast<int16_t>(mainCard.y0 + (showXfer ? 116 : 148))},
                     remStr.c_str(), z1_layout::scaleFontPx(showXfer ? 62 : 78, c.w, c.h), pal.accent, true, true);

  String finStr = "FINISH --:--";
  if (z1_client::hasWallClock() && st.remSec > 0) {
    finStr = String("FINISH AT ") + z1_client::formatWallClock(z1_client::currentEpochSec(nowMs) + st.remSec);
  }
  c.drawTextCentered({mainCard.x0, static_cast<int16_t>(mainCard.y0 + (showXfer ? 124 : 156)), mainCard.x1, static_cast<int16_t>(mainCard.y0 + (showXfer ? 158 : 196))},
                     finStr.c_str(), z1_layout::scaleFontPx(showXfer ? 22 : 26, c.w, c.h), pal.text, true);

  // Bottom two cards: Current Clock + Elapsed | Next Tool Swap
  const auto leftBox = z1_layout::scaleRect(
      showXfer ? z1_layout::Rect{18, 286, 392, 422} : z1_layout::Rect{18, 282, 392, 422},
      c.w, c.h);
  const auto rightBox = z1_layout::scaleRect(
      showXfer ? z1_layout::Rect{408, 286, 782, 422} : z1_layout::Rect{408, 282, 782, 422},
      c.w, c.h);
  c.fillRoundRect(leftBox, 10, pal.panel);
  c.drawRect(leftBox, pal.border, 1);
  const bool spWaitBox = !st.tcWait && st.spWait;
  const bool spSoonerBox = !st.tcWait && !spWaitBox && st.spHas &&
                           (!st.tcHas || st.spEtaSec <= st.tcEtaSec);
  const bool boxAlert = st.tcWait || spWaitBox;
  c.fillRoundRect(rightBox, 10, boxAlert ? pal.amber : pal.panel);
  c.drawRect(rightBox, boxAlert ? pal.amber : pal.border, 1);

  const String nowClock = z1_client::hasWallClock()
                              ? z1_client::formatWallClock(z1_client::currentEpochSec(nowMs))
                              : String("--:--");
  c.drawText(static_cast<int16_t>(leftBox.x0 + 18), static_cast<int16_t>(leftBox.y0 + 14), "CURRENT CLOCK", lblFont, pal.textMuted, true);
  c.drawText(static_cast<int16_t>(leftBox.x0 + 18), static_cast<int16_t>(leftBox.y0 + 44), nowClock.c_str(), z1_layout::scaleFontPx(34, c.w, c.h), pal.text, true);
  const String elapStr = String("ELAPSED ") + z1_client::formatDuration(st.elapSec);
  c.drawText(static_cast<int16_t>(leftBox.x0 + 18), static_cast<int16_t>(leftBox.y0 + 96), elapStr.c_str(), z1_layout::scaleFontPx(18, c.w, c.h), pal.textMuted, false);

  const uint16_t rTitleCol = boxAlert ? pal.pillTextDark : pal.textMuted;
  const char* rHdr = st.tcWait
                         ? "TOOL SWAP REQUIRED"
                         : (spWaitBox ? "PAUSED AFTER OP"
                                      : (spSoonerBox ? "SCHEDULED PAUSE" : "NEXT TOOL SWAP"));
  c.drawText(static_cast<int16_t>(rightBox.x0 + 18), static_cast<int16_t>(rightBox.y0 + 14),
             rHdr, lblFont, rTitleCol, true);
  if (st.tcWait) {
    char b[48];
    std::snprintf(b, sizeof(b), "LOAD T%d NOW", st.tcTool);
    c.drawText(static_cast<int16_t>(rightBox.x0 + 18), static_cast<int16_t>(rightBox.y0 + 48), b, z1_layout::scaleFontPx(30, c.w, c.h), pal.pillTextDark, true);
  } else if (spWaitBox) {
    c.drawText(static_cast<int16_t>(rightBox.x0 + 18), static_cast<int16_t>(rightBox.y0 + 44), "PAUSED", z1_layout::scaleFontPx(34, c.w, c.h), pal.pillTextDark, true);
    c.drawTextClipped(static_cast<int16_t>(rightBox.x0 + 18), static_cast<int16_t>(rightBox.y0 + 96), static_cast<int16_t>(rightBox.width() - 36), st.spOp.isEmpty() ? "Resume or Abort" : st.spOp.c_str(), z1_layout::scaleFontPx(17, c.w, c.h), pal.pillTextDark, false);
  } else if (spSoonerBox) {
    const String etaStr = z1_client::formatDuration(st.spEtaSec);
    c.drawText(static_cast<int16_t>(rightBox.x0 + 18), static_cast<int16_t>(rightBox.y0 + 44), etaStr.c_str(), z1_layout::scaleFontPx(34, c.w, c.h), pal.amber, true);
    c.drawTextClipped(static_cast<int16_t>(rightBox.x0 + 18), static_cast<int16_t>(rightBox.y0 + 96), static_cast<int16_t>(rightBox.width() - 36), st.spOp.isEmpty() ? "After op ends" : st.spOp.c_str(), z1_layout::scaleFontPx(17, c.w, c.h), pal.textMuted, false);
  } else if (st.tcHas) {
    const String etaStr = z1_client::formatDuration(st.tcEtaSec);
    c.drawText(static_cast<int16_t>(rightBox.x0 + 18), static_cast<int16_t>(rightBox.y0 + 44), etaStr.c_str(), z1_layout::scaleFontPx(34, c.w, c.h), pal.amber, true);
    char b[64];
    std::snprintf(b, sizeof(b), "T%d %s", st.tcTool, st.tcName.c_str());
    c.drawTextClipped(static_cast<int16_t>(rightBox.x0 + 18), static_cast<int16_t>(rightBox.y0 + 96), static_cast<int16_t>(rightBox.width() - 36), b, z1_layout::scaleFontPx(17, c.w, c.h), pal.textMuted, false);
  } else {
    c.drawText(static_cast<int16_t>(rightBox.x0 + 18), static_cast<int16_t>(rightBox.y0 + 54), "FINAL TOOL", z1_layout::scaleFontPx(28, c.w, c.h), pal.emerald, true);
  }
}

void drawToolsTab(const Canvas& c, const ThemePalette& pal, const z1_client::MonitorState& st) {
  const auto box = z1_layout::scaleRect({18, 56, 782, 424}, c.w, c.h);
  c.fillRoundRect(box, 10, pal.panel);
  c.drawRect(box, pal.border, 1);

  if (st.tools.empty()) {
    c.drawTextCentered(box, "No tool schedule loaded", z1_layout::scaleFontPx(22, c.w, c.h), pal.textMuted, false);
    return;
  }

  const int maxRows = std::min<int>(6, static_cast<int>(st.tools.size()));
  const int16_t rowH = static_cast<int16_t>((box.height() - 16) / 6);
  const int16_t font = z1_layout::scaleFontPx(18, c.w, c.h);
  const int16_t badgeFont = z1_layout::scaleFontPx(13, c.w, c.h);

  for (int i = 0; i < maxRows; ++i) {
    const auto& ti = st.tools[i];
    const z1_layout::Rect rr{
        static_cast<int16_t>(box.x0 + 10),
        static_cast<int16_t>(box.y0 + 8 + i * rowH),
        static_cast<int16_t>(box.x1 - 10),
        static_cast<int16_t>(box.y0 + 8 + (i + 1) * rowH - 6),
    };
    const bool isActive = (ti.status == 1);
    const bool isDone = (ti.status == 2);
    c.fillRoundRect(rr, 8, isActive ? pal.tabActiveBg : pal.panelAlt);
    if (isActive) {
      c.drawRect(rr, st.tcWait ? pal.amber : pal.accent, 2);
    }

    // Tool number badge
    const z1_layout::Rect tPill{static_cast<int16_t>(rr.x0 + 10), static_cast<int16_t>(rr.y0 + 8), static_cast<int16_t>(rr.x0 + z1_layout::scaleX(74, c.w)), static_cast<int16_t>(rr.y1 - 8)};
    c.fillRoundRect(tPill, 6, isDone ? pal.emerald : (isActive ? pal.accent : pal.slate));
    c.drawTextCentered(tPill, ti.label.c_str(), badgeFont, pal.pillTextLight, true);

    // Status pill on right
    const z1_layout::Rect sPill{static_cast<int16_t>(rr.x1 - z1_layout::scaleX(106, c.w)), static_cast<int16_t>(rr.y0 + 10), static_cast<int16_t>(rr.x1 - 10), static_cast<int16_t>(rr.y1 - 10)};
    const char* sTxt = isDone ? "DONE" : (isActive ? (st.tcWait ? "SWAP" : "ACTIVE") : "NEXT");
    const uint16_t sCol = isDone ? pal.emerald : (isActive ? (st.tcWait ? pal.amber : pal.accent) : pal.slate);
    c.fillRoundRect(sPill, 6, sCol);
    c.drawTextCentered(sPill, sTxt, badgeFont, isActive ? pal.pillTextDark : pal.pillTextLight, true);

    // ETA
    const int16_t etaX = static_cast<int16_t>(sPill.x0 - z1_layout::scaleX(92, c.w));
    c.drawText(etaX, static_cast<int16_t>(rr.y0 + (rr.height() - font) / 2), ti.eta.c_str(), font, isDone ? pal.textMuted : pal.text, isActive);

    // Name
    const int16_t nameX = static_cast<int16_t>(tPill.x1 + 14);
    c.drawTextClipped(nameX, static_cast<int16_t>(rr.y0 + (rr.height() - font) / 2), static_cast<int16_t>(etaX - nameX - 10), ti.name.c_str(), font, isDone ? pal.textMuted : pal.text, isActive);
  }
}

void drawOpsTab(const Canvas& c, const ThemePalette& pal, const z1_client::MonitorState& st) {
  const auto box = z1_layout::scaleRect({18, 56, 782, 424}, c.w, c.h);
  c.fillRoundRect(box, 10, pal.panel);
  c.drawRect(box, pal.border, 1);

  if (st.ops.empty()) {
    c.drawTextCentered(box, "No operations loaded", z1_layout::scaleFontPx(22, c.w, c.h), pal.textMuted, false);
    return;
  }

  const int maxRows = std::min<int>(8, static_cast<int>(st.ops.size()));
  const int16_t rowH = static_cast<int16_t>((box.height() - 16) / 8);
  const int16_t font = z1_layout::scaleFontPx(16, c.w, c.h);
  const int16_t badgeFont = z1_layout::scaleFontPx(12, c.w, c.h);

  for (int i = 0; i < maxRows; ++i) {
    const auto& oi = st.ops[i];
    const z1_layout::Rect rr{
        static_cast<int16_t>(box.x0 + 10),
        static_cast<int16_t>(box.y0 + 8 + i * rowH),
        static_cast<int16_t>(box.x1 - 10),
        static_cast<int16_t>(box.y0 + 8 + (i + 1) * rowH - 4),
    };
    c.fillRoundRect(rr, 6, oi.active ? pal.tabActiveBg : pal.panelAlt);
    if (oi.active) {
      c.drawRect(rr, pal.accent, 2);
    }

    char tBuf[12];
    std::snprintf(tBuf, sizeof(tBuf), "T%d", oi.tool);
    const z1_layout::Rect tPill{static_cast<int16_t>(rr.x0 + 8), static_cast<int16_t>(rr.y0 + 5), static_cast<int16_t>(rr.x0 + z1_layout::scaleX(60, c.w)), static_cast<int16_t>(rr.y1 - 5)};
    c.fillRoundRect(tPill, 5, oi.done ? pal.emerald : (oi.active ? pal.accent : pal.slate));
    c.drawTextCentered(tPill, tBuf, badgeFont, pal.pillTextLight, true);

    const z1_layout::Rect sPill{static_cast<int16_t>(rr.x1 - z1_layout::scaleX(92, c.w)), static_cast<int16_t>(rr.y0 + 6), static_cast<int16_t>(rr.x1 - 8), static_cast<int16_t>(rr.y1 - 6)};
    const char* sTxt = oi.done ? "DONE" : (oi.active ? "ACTIVE" : "NEXT");
    c.fillRoundRect(sPill, 5, oi.done ? pal.emerald : (oi.active ? pal.accent : pal.slate));
    c.drawTextCentered(sPill, sTxt, badgeFont, oi.active ? pal.pillTextDark : pal.pillTextLight, true);

    const String etaStr = z1_client::formatDuration(oi.etaSec);
    const int16_t etaX = static_cast<int16_t>(sPill.x0 - z1_layout::scaleX(86, c.w));
    c.drawText(etaX, static_cast<int16_t>(rr.y0 + (rr.height() - font) / 2), etaStr.c_str(), font, oi.done ? pal.textMuted : pal.text, oi.active);

    int16_t nameEnd = static_cast<int16_t>(etaX - 8);
    if (oi.pauseAfter) {
      const z1_layout::Rect pPill{
          static_cast<int16_t>(etaX - z1_layout::scaleX(76, c.w)),
          static_cast<int16_t>(rr.y0 + 6),
          static_cast<int16_t>(etaX - 8),
          static_cast<int16_t>(rr.y1 - 6),
      };
      c.fillRoundRect(pPill, 5, pal.amber);
      c.drawTextCentered(pPill, "PAUSE", badgeFont, pal.pillTextDark, true);
      nameEnd = static_cast<int16_t>(pPill.x0 - 8);
    }

    const int16_t nameX = static_cast<int16_t>(tPill.x1 + 12);
    c.drawTextClipped(nameX, static_cast<int16_t>(rr.y0 + (rr.height() - font) / 2), static_cast<int16_t>(nameEnd - nameX), oi.name.c_str(), font, oi.done ? pal.textMuted : pal.text, oi.active);
  }
}

void drawPreviewTab(const Canvas& c,
                    const ThemePalette& pal,
                    const z1_client::MonitorState& st,
                    const config_store::AppConfig& cfg) {
  const auto content = z1_layout::scaleRect(z1_layout::kContentRect, c.w, c.h);
  const int16_t coinCx = z1_layout::scaleX(295, c.w);
  const int16_t coinCy = content.cy();
  const int16_t coinR = std::min<int16_t>(z1_layout::scaleX(166, c.w), z1_layout::scaleY(166, c.h));

  // Coin circle background
  c.fillCircle(coinCx, coinCy, coinR, pal.panel);

  if (z1_client::hasPreviewBitmap()) {
    // Blit 1-bit MSB-first 800x480 preview region centered into the coin circle
    const uint8_t* bmp = z1_client::previewBitmap();
    const int32_t r2 = static_cast<int32_t>(coinR - 3) * (coinR - 3);
    for (int16_t dy = -coinR + 3; dy <= coinR - 3; ++dy) {
      const int16_t dstY = static_cast<int16_t>(coinCy + dy);
      if (dstY < 0 || dstY >= c.h) continue;
      // Map coin circle to source 800x480 preview center (x=400, y=240, radius=170)
      const int srcY = 240 + (dy * 170) / coinR;
      if (srcY < 0 || srcY >= z1_client::kPreviewSrcHeight) continue;
      const uint8_t* srcRow = bmp + srcY * (z1_client::kPreviewSrcWidth / 8);
      uint16_t* dstRow = c.fb + static_cast<int32_t>(dstY) * c.w;
      for (int16_t dx = -coinR + 3; dx <= coinR - 3; ++dx) {
        if (static_cast<int32_t>(dx) * dx + static_cast<int32_t>(dy) * dy > r2) continue;
        const int16_t dstX = static_cast<int16_t>(coinCx + dx);
        if (dstX < 0 || dstX >= c.w) continue;
        const int srcX = 400 + (dx * 170) / coinR;
        if (srcX < 0 || srcX >= z1_client::kPreviewSrcWidth) continue;
        const bool isWhite = ((srcRow[srcX >> 3] >> (7 - (srcX & 7))) & 1u) != 0;
        dstRow[dstX] = isWhite ? pal.panel : pal.text;
      }
    }
  } else {
    // Crisp geometric coin datum fallback
    c.drawCircle(coinCx, coinCy, static_cast<int16_t>(coinR - 14), pal.border, 1);
    c.fillRect(static_cast<int16_t>(coinCx - coinR + 16), coinCy, static_cast<int16_t>(coinCx + coinR - 16), static_cast<int16_t>(coinCy + 1), pal.border);
    c.fillRect(coinCx, static_cast<int16_t>(coinCy - coinR + 16), static_cast<int16_t>(coinCx + 1), static_cast<int16_t>(coinCy + coinR - 16), pal.border);
    char dBuf[24];
    std::snprintf(dBuf, sizeof(dBuf), "%.1f mm BLANK", st.stockD);
    c.drawTextCentered({static_cast<int16_t>(coinCx - 90), static_cast<int16_t>(coinCy - 12), static_cast<int16_t>(coinCx + 90), static_cast<int16_t>(coinCy + 14)},
                       dBuf, z1_layout::scaleFontPx(16, c.w, c.h), pal.textMuted, false);
  }
  c.drawCircle(coinCx, coinCy, coinR, pal.accent, 3);

  // Live animated color XY crosshair
  if (cfg.showCrosshair) {
    const float halfStock = (st.stockD > 1.0f) ? (st.stockD * 0.5f) : 20.0f;
    float nx = st.wx / halfStock;
    float ny = -st.wy / halfStock; // CNC +Y is up
    if (nx < -1.0f) nx = -1.0f;
    if (nx > 1.0f) nx = 1.0f;
    if (ny < -1.0f) ny = -1.0f;
    if (ny > 1.0f) ny = 1.0f;
    const int16_t px = static_cast<int16_t>(coinCx + nx * (coinR - 6));
    const int16_t py = static_cast<int16_t>(coinCy + ny * (coinR - 6));
    const uint16_t xhairCol = (st.state == "Run") ? pal.emerald : pal.amber;
    c.fillRect(static_cast<int16_t>(px - 18), static_cast<int16_t>(py - 1), static_cast<int16_t>(px + 19), static_cast<int16_t>(py + 2), xhairCol);
    c.fillRect(static_cast<int16_t>(px - 1), static_cast<int16_t>(py - 18), static_cast<int16_t>(px + 2), static_cast<int16_t>(py + 19), xhairCol);
    c.drawCircle(px, py, 9, xhairCol, 2);
  }

  // Synced XY: ON / OFF button at z1_layout::kPreviewCrosshairRect
  const auto xyBtn = z1_layout::scaleRect(z1_layout::kPreviewCrosshairRect, c.w, c.h);
  c.fillRoundRect(xyBtn, 8, cfg.showCrosshair ? pal.accent : pal.panelAlt);
  c.drawRect(xyBtn, cfg.showCrosshair ? pal.accent : pal.border, 2);
  c.drawTextCentered(xyBtn, cfg.showCrosshair ? "XY: ON" : "XY: OFF",
                     z1_layout::scaleFontPx(18, c.w, c.h),
                     cfg.showCrosshair ? pal.pillTextDark : pal.text, true);

  // Right-side coordinate & stock info card
  const auto infoCard = z1_layout::scaleRect({516, 120, 782, 412}, c.w, c.h);
  c.fillRoundRect(infoCard, 10, pal.panel);
  c.drawRect(infoCard, pal.border, 1);

  const int16_t lblFont = z1_layout::scaleFontPx(13, c.w, c.h);
  const int16_t droFont = z1_layout::scaleFontPx(24, c.w, c.h);
  c.drawText(static_cast<int16_t>(infoCard.x0 + 16), static_cast<int16_t>(infoCard.y0 + 14), "WORK POSITION (MM)", lblFont, pal.textMuted, true);

  const uint16_t axisXCol = cfg.darkTheme ? rgb565(255, 112, 112) : pal.crimson;
  const uint16_t axisYCol = cfg.darkTheme ? rgb565(74, 222, 128) : pal.emerald;
  const uint16_t axisZCol = pal.accent;
  char buf[32];
  const int16_t infoInnerW = static_cast<int16_t>(infoCard.width() - 32);
  std::snprintf(buf, sizeof(buf), "X %+8.3f", st.wx);
  c.drawTextClipped(static_cast<int16_t>(infoCard.x0 + 16), static_cast<int16_t>(infoCard.y0 + 48), infoInnerW, buf, droFont, axisXCol, true, true);
  std::snprintf(buf, sizeof(buf), "Y %+8.3f", st.wy);
  c.drawTextClipped(static_cast<int16_t>(infoCard.x0 + 16), static_cast<int16_t>(infoCard.y0 + 92), infoInnerW, buf, droFont, axisYCol, true, true);
  std::snprintf(buf, sizeof(buf), "Z %+8.3f", st.wz);
  c.drawTextClipped(static_cast<int16_t>(infoCard.x0 + 16), static_cast<int16_t>(infoCard.y0 + 136), infoInnerW, buf, droFont, axisZCol, true, true);

  std::snprintf(buf, sizeof(buf), "STOCK %.1f mm", st.stockD);
  c.drawText(static_cast<int16_t>(infoCard.x0 + 16), static_cast<int16_t>(infoCard.y0 + 196), buf, z1_layout::scaleFontPx(16, c.w, c.h), pal.textMuted, false);
  std::snprintf(buf, sizeof(buf), "SPINDLE %d RPM", st.rpm);
  c.drawText(static_cast<int16_t>(infoCard.x0 + 16), static_cast<int16_t>(infoCard.y0 + 230), buf, z1_layout::scaleFontPx(16, c.w, c.h), pal.textMuted, false);
}

void drawCameraTab(const Canvas& c,
                   const ThemePalette& pal,
                   const UiContext& ctx) {
  const auto vp = z1_layout::scaleRect(z1_layout::kCameraViewportRect, c.w, c.h);
  c.fillRoundRect(vp, 8, pal.panel);
  c.drawRect(vp, pal.border, 2);

  const auto& camSt = cam_stream::status();
  const int16_t innerX0 = static_cast<int16_t>(vp.x0 + 2);
  const int16_t innerY0 = static_cast<int16_t>(vp.y0 + 2);
  const int16_t innerW = static_cast<int16_t>(vp.width() - 4);
  const int16_t innerH = static_cast<int16_t>(vp.height() - 4);

  if (cam_stream::hasFrame() && innerW > 0 && innerH > 0) {
    const uint16_t* srcFb = cam_stream::framebuffer();
    const int16_t fw = static_cast<int16_t>(cam_stream::frameWidth());
    const int16_t fh = static_cast<int16_t>(cam_stream::frameHeight());

    // Clear viewport letterbox area to deep black for clean framing
    c.fillRect(innerX0, innerY0, static_cast<int16_t>(innerX0 + innerW), static_cast<int16_t>(innerY0 + innerH), 0x0000);

    // Aspect-fit fw x fh inside innerW x innerH
    int16_t dstW = innerW;
    int16_t dstH = static_cast<int16_t>((static_cast<int32_t>(fh) * innerW) / fw);
    if (dstH > innerH) {
      dstH = innerH;
      dstW = static_cast<int16_t>((static_cast<int32_t>(fw) * innerH) / fh);
    }
    if (dstW > innerW) dstW = innerW;
    if (dstH > innerH) dstH = innerH;

    const int16_t dstX0 = static_cast<int16_t>(innerX0 + (innerW - dstW) / 2);
    const int16_t dstY0 = static_cast<int16_t>(innerY0 + (innerH - dstH) / 2);

    if (dstW == fw && dstH == fh) {
      for (int16_t y = 0; y < dstH; ++y) {
        const int16_t outY = static_cast<int16_t>(dstY0 + y);
        if (outY < 0 || outY >= c.h) continue;
        const uint16_t* sRow = srcFb + static_cast<int32_t>(y) * cam_stream::kCamMaxW;
        uint16_t* dRow = c.fb + static_cast<int32_t>(outY) * c.w + dstX0;
        std::memcpy(dRow, sRow, static_cast<size_t>(dstW) * sizeof(uint16_t));
      }
    } else if (dstW > 0 && dstH > 0 && dstW <= 1280) {
      int16_t xMap[1280];
      for (int16_t dx = 0; dx < dstW; ++dx) {
        xMap[dx] = static_cast<int16_t>((static_cast<int32_t>(dx) * fw) / dstW);
      }
      for (int16_t dy = 0; dy < dstH; ++dy) {
        const int16_t outY = static_cast<int16_t>(dstY0 + dy);
        if (outY < 0 || outY >= c.h) continue;
        const int16_t sy = static_cast<int16_t>((static_cast<int32_t>(dy) * fh) / dstH);
        const uint16_t* sRow = srcFb + static_cast<int32_t>(sy) * cam_stream::kCamMaxW;
        uint16_t* dRow = c.fb + static_cast<int32_t>(outY) * c.w + dstX0;
        for (int16_t dx = 0; dx < dstW; ++dx) {
          dRow[dx] = sRow[xMap[dx]];
        }
      }
    }
  } else {
    const bool isConnecting = camSt.connecting || camSt.connected;
    const char* headline = isConnecting ? "Connecting to Z1 Camera..." : "Camera Offline";
    const uint16_t headCol = isConnecting ? pal.amber : pal.textMuted;
    c.drawTextCentered({vp.x0 + 16, static_cast<int16_t>(vp.cy() - 26), vp.x1 - 16, static_cast<int16_t>(vp.cy() + 6)},
                       headline, z1_layout::scaleFontPx(22, c.w, c.h), headCol, true);
    const char* detail = !camSt.lastError.isEmpty()
                             ? camSt.lastError.c_str()
                             : (isConnecting ? "Opening live video stream" : "Tap status card to reconnect");
    c.drawTextCentered({vp.x0 + 16, static_cast<int16_t>(vp.cy() + 8), vp.x1 - 16, static_cast<int16_t>(vp.cy() + 34)},
                       detail, z1_layout::scaleFontPx(15, c.w, c.h), pal.textMuted, false);
  }

  // Right-side camera controls (NO framerate/refresh-rate options)
  const int16_t btnFont = z1_layout::scaleFontPx(17, c.w, c.h);
  const int16_t subFont = z1_layout::scaleFontPx(12, c.w, c.h);

  // 1. Zoom (1X / 2X)
  const auto zoomR = z1_layout::scaleRect(z1_layout::kCameraZoomRect, c.w, c.h);
  c.fillRoundRect(zoomR, 8, ctx.camZoom2x ? pal.accent : pal.btnBg);
  c.drawRect(zoomR, ctx.camZoom2x ? pal.accent : pal.border, 2);
  c.drawTextCentered(zoomR, ctx.camZoom2x ? "ZOOM: 2X" : "ZOOM: 1X", btnFont,
                     ctx.camZoom2x ? pal.pillTextDark : pal.text, true);

  // 2. Anti-Glare (ON / OFF)
  const auto glareR = z1_layout::scaleRect(z1_layout::kCameraGlareRect, c.w, c.h);
  c.fillRoundRect(glareR, 8, ctx.camGlare ? pal.accent : pal.btnBg);
  c.drawRect(glareR, ctx.camGlare ? pal.accent : pal.border, 2);
  c.drawTextCentered(glareR, ctx.camGlare ? "GLARE: ON" : "GLARE: OFF", btnFont,
                     ctx.camGlare ? pal.pillTextDark : pal.text, true);

  // 3. Stream Mode (DELTA / ROI / FULL)
  const auto modeR = z1_layout::scaleRect(z1_layout::kCameraModeRect, c.w, c.h);
  const char* modeLbl = (ctx.camMode == 1) ? "MODE: ROI"
                        : ((ctx.camMode == 2) ? "MODE: FULL" : "MODE: DELTA");
  c.fillRoundRect(modeR, 8, pal.tabActiveBg);
  c.drawRect(modeR, pal.accent, 2);
  c.drawTextCentered(modeR, modeLbl, btnFont, pal.accent, true);

  // 4. Live Status Card + Tap to Force Reconnect
  const auto statR = z1_layout::scaleRect(z1_layout::kCameraRefreshRect, c.w, c.h);
  char statLine[32];
  uint16_t statCol = pal.crimson;
  const char* statSub = "TAP TO RECONNECT";
  if (camSt.connected && camSt.hasFrame) {
    statCol = pal.emerald;
    const int fpsInt = static_cast<int>(camSt.measuredFps + 0.5f);
    if (fpsInt > 0) {
      std::snprintf(statLine, sizeof(statLine), "LIVE | %d FPS", fpsInt);
    } else {
      std::snprintf(statLine, sizeof(statLine), "LIVE");
    }
  } else if (camSt.connected || camSt.connecting) {
    statCol = pal.amber;
    std::snprintf(statLine, sizeof(statLine), "CONNECTING...");
    statSub = "TAP TO RETRY";
  } else {
    statCol = pal.crimson;
    std::snprintf(statLine, sizeof(statLine), "OFFLINE");
  }
  c.fillRoundRect(statR, 8, pal.panel);
  c.drawRect(statR, statCol, 2);
  c.drawTextCentered({statR.x0 + 6, static_cast<int16_t>(statR.y0 + 6), statR.x1 - 6, static_cast<int16_t>(statR.cy() + 2)},
                     statLine, z1_layout::scaleFontPx(16, c.w, c.h), statCol, true);
  c.drawTextCentered({statR.x0 + 6, static_cast<int16_t>(statR.cy() + 2), statR.x1 - 6, static_cast<int16_t>(statR.y1 - 4)},
                     statSub, subFont, pal.textMuted, false);
}

void drawKeypadOverlay(const Canvas& c,
                       const ThemePalette& pal,
                       const z1_client::MonitorState& st,
                       const config_store::AppConfig& cfg,
                       const UiContext& ctx) {
  const auto modal = z1_layout::scaleRect(kKeypadModal, c.w, c.h);
  const uint16_t axCol = axisColor(ctx.keypadAxis, pal, cfg.darkTheme);
  // Crisp outer frame shadow + modal card
  c.fillRoundRect({static_cast<int16_t>(modal.x0 - 4), static_cast<int16_t>(modal.y0 - 4),
                   static_cast<int16_t>(modal.x1 + 4), static_cast<int16_t>(modal.y1 + 4)},
                  14, pal.bg);
  c.fillRoundRect(modal, 12, pal.panel);
  c.drawRect(modal, axCol, 2);

  const char axChar = (ctx.keypadAxis == 0) ? 'X' : ((ctx.keypadAxis == 1) ? 'Y' : 'Z');
  const float curVal = (ctx.keypadAxis == 0) ? st.wx : ((ctx.keypadAxis == 1) ? st.wy : st.wz);

  char titleBuf[24];
  std::snprintf(titleBuf, sizeof(titleBuf), "%c AXIS MOVE", axChar);
  c.drawText(static_cast<int16_t>(modal.x0 + z1_layout::scaleX(16, c.w)),
             static_cast<int16_t>(modal.y0 + z1_layout::scaleY(18, c.h)),
             titleBuf, z1_layout::scaleFontPx(19, c.w, c.h), axCol, true);

  auto drawModePill = [&](z1_layout::Rect logical, const char* txt, bool selected) {
    const auto r = z1_layout::scaleRect(logical, c.w, c.h);
    c.fillRoundRect(r, 7, selected ? pal.tabActiveBg : pal.btnBg);
    c.drawRect(r, selected ? axCol : pal.border, selected ? 2 : 1);
    c.drawTextCentered(r, txt, z1_layout::scaleFontPx(14, c.w, c.h), selected ? axCol : pal.textMuted, selected);
  };
  drawModePill(kKeypadAbsBtn, "ABS (GOTO)", !ctx.keypadRelative);
  drawModePill(kKeypadRelBtn, "REL (BY)", ctx.keypadRelative);

  const auto closeR = z1_layout::scaleRect(kKeypadCloseBtn, c.w, c.h);
  c.fillRoundRect(closeR, 7, pal.slate);
  c.drawTextCentered(closeR, "X", z1_layout::scaleFontPx(18, c.w, c.h), pal.pillTextLight, true);

  // Value readout display
  const auto dispR = z1_layout::scaleRect(kKeypadDisplay, c.w, c.h);
  c.fillRoundRect(dispR, 8, pal.panelAlt);
  c.drawRect(dispR, pal.border, 1);

  char curBuf[32];
  std::snprintf(curBuf, sizeof(curBuf), "CUR %c %+.3f", axChar, curVal);
  c.drawText(static_cast<int16_t>(dispR.x0 + 12),
             static_cast<int16_t>(dispR.y0 + 8),
             curBuf, z1_layout::scaleFontPx(13, c.w, c.h), pal.textMuted, false, true);
  c.drawText(static_cast<int16_t>(dispR.x0 + 12),
             static_cast<int16_t>(dispR.y0 + 34),
             ctx.keypadRelative ? "RELATIVE DELTA" : "ABSOLUTE TARGET",
             z1_layout::scaleFontPx(12, c.w, c.h), axCol, true);

  String shown = ctx.keypadText.isEmpty() ? String("0") : ctx.keypadText;
  shown += " mm";
  const int16_t valFont = z1_layout::scaleFontPx(28, c.w, c.h);
  const int16_t valCap = smooth_fonts::pickFace(valFont, true, true).capHeight;
  c.drawTextRight(static_cast<int16_t>(dispR.x1 - 14),
                  static_cast<int16_t>(dispR.y0 + (dispR.height() - valCap) / 2),
                  shown.c_str(), valFont, pal.text, true, true);

  // 4x4 numeric keypad grid
  const int16_t keyFont = z1_layout::scaleFontPx(20, c.w, c.h);
  const int16_t fnFont = z1_layout::scaleFontPx(16, c.w, c.h);
  for (int i = 0; i < 16; ++i) {
    const auto kr = z1_layout::scaleRect(keypadKeyRect(i), c.w, c.h);
    const char* lbl = kKeypadKeys[i];
    const bool isGo = (i == 15);
    const bool isFn = (i == 3 || i == 7 || i == 11 || i == 12);
    const uint16_t bg = isGo ? pal.emerald : (isFn ? pal.panelAlt : pal.btnBg);
    const uint16_t fg = isGo ? pal.pillTextDark : (isFn ? pal.accent : pal.text);
    const uint16_t bdr = isGo ? pal.emerald : pal.border;
    c.fillRoundRect(kr, 8, bg);
    c.drawRect(kr, bdr, isGo ? 2 : 1);
    c.drawTextCentered(kr, lbl, isFn ? fnFont : keyFont, fg, true, !isFn && !isGo);
  }
}

void drawJogMode(const Canvas& c,
                 const ThemePalette& pal,
                 const z1_client::MonitorState& st,
                 const config_store::AppConfig& cfg,
                 const UiContext& ctx,
                 uint32_t nowMs) {
  const bool idleOk = isCncIdleForJog(st, ctx, nowMs);
  const uint8_t stepIdx = (ctx.jogStepIdx < 3) ? ctx.jogStepIdx : 1;
  const char* stepLbl = kJogStepLabels[stepIdx];

  // 1. Left column: Back + Unlock ($X) buttons, RGB DRO axis cards, Step selector, Status banner
  const auto backR = z1_layout::scaleRect(kJogBackBtn, c.w, c.h);
  c.fillRoundRect(backR, 8, pal.tabActiveBg);
  c.drawRect(backR, pal.accent, 2);
  c.drawTextCentered(backR, "< JOB", z1_layout::scaleFontPx(15, c.w, c.h), pal.accent, true);

  const auto unlR = z1_layout::scaleRect(kJogUnlockBtn, c.w, c.h);
  const bool unlAlarm = (st.state == "Alarm");
  const bool unlPress = (!ctx.activeBtnId.isEmpty() && ctx.activeBtnId == "unlock" && nowMs < ctx.activeBtnUntilMs);
  const uint16_t unlBg = unlPress ? pal.btnPressBg : (unlAlarm ? pal.amber : pal.btnBg);
  const uint16_t unlFg = (unlPress || unlAlarm) ? pal.pillTextDark : pal.text;
  const uint16_t unlBdr = unlPress ? pal.accent : (unlAlarm ? pal.amber : pal.border);
  c.fillRoundRect(unlR, 8, unlBg);
  c.drawRect(unlR, unlBdr, unlAlarm ? 2 : 1);
  c.drawTextCentered(unlR, "UNLOCK", z1_layout::scaleFontPx(15, c.w, c.h), unlFg, true);

  const float axisVals[3] = {st.wx, st.wy, st.wz};
  const char* axisTitles[3] = {"X AXIS", "Y AXIS", "Z AXIS"};
  const int16_t axLblFont = z1_layout::scaleFontPx(12, c.w, c.h);
  const int16_t axValFont = z1_layout::scaleFontPx(26, c.w, c.h);
  const int16_t pillFont = z1_layout::scaleFontPx(11, c.w, c.h);
  char buf[40];

  for (uint8_t a = 0; a < 3; ++a) {
    const auto cr = z1_layout::scaleRect(kJogAxisCards[a], c.w, c.h);
    const uint16_t axCol = axisColor(a, pal, cfg.darkTheme);
    c.fillRoundRect(cr, 8, pal.panel);
    c.drawRect(cr, pal.border, 1);
    // Left color accent bar
    c.fillRect(static_cast<int16_t>(cr.x0 + 2), static_cast<int16_t>(cr.y0 + 6),
               static_cast<int16_t>(cr.x0 + 6), static_cast<int16_t>(cr.y1 - 6), axCol);

    c.drawText(static_cast<int16_t>(cr.x0 + 14), static_cast<int16_t>(cr.y0 + 8),
               axisTitles[a], axLblFont, axCol, true);

    const z1_layout::Rect gotoPill{
        static_cast<int16_t>(cr.x1 - z1_layout::scaleX(74, c.w)),
        static_cast<int16_t>(cr.y0 + 5),
        static_cast<int16_t>(cr.x1 - 8),
        static_cast<int16_t>(cr.y0 + 26),
    };
    c.fillRoundRect(gotoPill, 5, pal.tabActiveBg);
    c.drawTextCentered(gotoPill, "GOTO", pillFont, pal.accent, false);

    std::snprintf(buf, sizeof(buf), "%+8.3f", axisVals[a]);
    c.drawTextClipped(static_cast<int16_t>(cr.x0 + 14), static_cast<int16_t>(cr.y0 + 30),
                      static_cast<int16_t>(cr.width() - 22), buf, axValFont, axCol, true, true);
  }

  // Step size selector (0.1 / 1 / 10 mm)
  const int16_t stepFont = z1_layout::scaleFontPx(15, c.w, c.h);
  for (uint8_t i = 0; i < 3; ++i) {
    const auto sr = z1_layout::scaleRect(kJogStepBtns[i], c.w, c.h);
    const bool sel = (i == stepIdx);
    c.fillRoundRect(sr, 7, sel ? pal.tabActiveBg : pal.panel);
    c.drawRect(sr, sel ? pal.accent : pal.border, sel ? 2 : 1);
    std::snprintf(buf, sizeof(buf), "%smm", kJogStepLabels[i]);
    c.drawTextCentered(sr, buf, stepFont, sel ? pal.accent : pal.textMuted, sel);
  }

  // Status / Speed-Zone / Toast banner
  const auto stBox = z1_layout::scaleRect(kJogStatusBox, c.w, c.h);
  if (!ctx.toastText.isEmpty() && nowMs < ctx.toastUntilMs) {
    c.fillRoundRect(stBox, 8, ctx.toastOk ? pal.emerald : pal.crimson);
    c.drawTextCentered(stBox, ctx.toastText.c_str(), z1_layout::scaleFontPx(15, c.w, c.h), pal.pillTextLight, true);
  } else if (ctx.xyJoyActive && ctx.xyJoyZone > 0) {
    const uint16_t zc = zoneColor(ctx.xyJoyZone, pal);
    c.fillRoundRect(stBox, 8, pal.panel);
    c.drawRect(stBox, zc, 2);
    const char* zName = (ctx.xyJoyZone == 1) ? "XY SLOW  F150" : ((ctx.xyJoyZone == 2) ? "XY MED  F600" : "XY FAST  F1500");
    c.drawTextCentered(stBox, zName, z1_layout::scaleFontPx(15, c.w, c.h), zc, true);
  } else if (ctx.zLeverActive && ctx.zLeverZone > 0) {
    const uint16_t zc = zoneColor(ctx.zLeverZone, pal);
    c.fillRoundRect(stBox, 8, pal.panel);
    c.drawRect(stBox, zc, 2);
    const char* zName = (ctx.zLeverZone == 1) ? "Z SLOW  F100" : ((ctx.zLeverZone == 2) ? "Z MED  F300" : "Z FAST  F700");
    c.drawTextCentered(stBox, zName, z1_layout::scaleFontPx(15, c.w, c.h), zc, true);
  } else if (!idleOk) {
    c.fillRoundRect(stBox, 8, cfg.darkTheme ? rgb565(58, 30, 18) : rgb565(254, 243, 199));
    c.drawRect(stBox, pal.amber, 2);
    String lockTxt = !st.online ? String("SERVER OFFLINE")
                                : (!st.machineConnected ? String("CNC OFFLINE") : (String("LOCKED: ") + st.state));
    lockTxt.toUpperCase();
    c.drawTextCentered({stBox.x0, static_cast<int16_t>(stBox.y0 + 4), stBox.x1, static_cast<int16_t>(stBox.cy() + 2)},
                       lockTxt.c_str(), z1_layout::scaleFontPx(14, c.w, c.h), pal.amber, true);
    c.drawTextCentered({stBox.x0, static_cast<int16_t>(stBox.cy() + 2), stBox.x1, static_cast<int16_t>(stBox.y1 - 4)},
                       "IDLE OR HOLD TO JOG", z1_layout::scaleFontPx(11, c.w, c.h), pal.textMuted, false);
  } else if (idleOk && st.state == "Run") {
    c.fillRoundRect(stBox, 8, pal.panel);
    c.drawRect(stBox, pal.accent, 2);
    c.drawTextCentered({stBox.x0, static_cast<int16_t>(stBox.y0 + 4), stBox.x1, static_cast<int16_t>(stBox.cy() + 2)},
                       "MOVING...", z1_layout::scaleFontPx(15, c.w, c.h), pal.accent, true);
    c.drawTextCentered({stBox.x0, static_cast<int16_t>(stBox.cy() + 2), stBox.x1, static_cast<int16_t>(stBox.y1 - 4)},
                       "JOG ACTIVE", z1_layout::scaleFontPx(11, c.w, c.h), pal.textMuted, false);
  } else {
    const bool jogPaused = isStatePaused(st);
    c.fillRoundRect(stBox, 8, pal.panel);
    c.drawRect(stBox, jogPaused ? pal.amber : pal.border, jogPaused ? 2 : 1);
    c.drawTextCentered({stBox.x0, static_cast<int16_t>(stBox.y0 + 4), stBox.x1, static_cast<int16_t>(stBox.cy() + 2)},
                       jogPaused ? "JOG (PAUSED)" : "JOG READY", z1_layout::scaleFontPx(15, c.w, c.h),
                       jogPaused ? pal.amber : pal.emerald, true);
    std::snprintf(buf, sizeof(buf), "TAP AXIS FOR GOTO");
    c.drawTextCentered({stBox.x0, static_cast<int16_t>(stBox.cy() + 2), stBox.x1, static_cast<int16_t>(stBox.y1 - 4)},
                       buf, z1_layout::scaleFontPx(11, c.w, c.h), pal.textMuted, false);
  }

  // 2. Center XY Panel: 3-zone concentric joystick + embedded cardinal step buttons
  const auto xyPanel = z1_layout::scaleRect(kJogXyPanel, c.w, c.h);
  c.fillRoundRect(xyPanel, 10, pal.panel);
  c.drawRect(xyPanel, pal.border, 1);

  const uint16_t axisXCol = axisColor(0, pal, cfg.darkTheme);
  const uint16_t axisYCol = axisColor(1, pal, cfg.darkTheme);
  const uint16_t axisZCol = axisColor(2, pal, cfg.darkTheme);

  c.drawText(static_cast<int16_t>(xyPanel.x0 + 12), static_cast<int16_t>(xyPanel.y0 + 10),
             "XY PAD", z1_layout::scaleFontPx(13, c.w, c.h), pal.textMuted, true);
  // Subtle speed-zone legend top-right of XY panel
  const int16_t legY = static_cast<int16_t>(xyPanel.y0 + 10);
  const int16_t legF = z1_layout::scaleFontPx(12, c.w, c.h);
  c.drawTextRight(static_cast<int16_t>(xyPanel.x1 - 12), legY, "F", legF, pal.amber, true);
  c.drawTextRight(static_cast<int16_t>(xyPanel.x1 - 28), legY, "M", legF, pal.accent, true);
  c.drawTextRight(static_cast<int16_t>(xyPanel.x1 - 46), legY, "S", legF, pal.emerald, true);

  auto drawStepBtn = [&](z1_layout::Rect logical, const char* id, const char* mainTxt, const char* subTxt, uint16_t accentCol) {
    const auto r = z1_layout::scaleRect(logical, c.w, c.h);
    const bool pressed = (!ctx.activeBtnId.isEmpty() && ctx.activeBtnId == id && nowMs < ctx.activeBtnUntilMs);
    const uint16_t bg = pressed ? accentCol : pal.btnBg;
    const uint16_t fg = pressed ? pal.pillTextDark : accentCol;
    const uint16_t subFg = pressed ? pal.pillTextDark : pal.textMuted;
    c.fillRoundRect(r, 8, bg);
    c.drawRect(r, pressed ? accentCol : pal.border, pressed ? 2 : 1);
    c.drawTextCentered({r.x0, static_cast<int16_t>(r.y0 + 4), r.x1, static_cast<int16_t>(r.cy() + 2)},
                       mainTxt, z1_layout::scaleFontPx(19, c.w, c.h), fg, true);
    c.drawTextCentered({r.x0, static_cast<int16_t>(r.cy() + 2), r.x1, static_cast<int16_t>(r.y1 - 4)},
                       subTxt, z1_layout::scaleFontPx(12, c.w, c.h), subFg, false);
  };

  char posSub[16];
  char negSub[16];
  std::snprintf(posSub, sizeof(posSub), "+%s", stepLbl);
  std::snprintf(negSub, sizeof(negSub), "-%s", stepLbl);
  drawStepBtn(kJogYPlusBtn, "jog_yp", "Y+", posSub, axisYCol);
  drawStepBtn(kJogYMinusBtn, "jog_ym", "Y-", negSub, axisYCol);
  drawStepBtn(kJogXMinusBtn, "jog_xm", "X-", negSub, axisXCol);
  drawStepBtn(kJogXPlusBtn, "jog_xp", "X+", posSub, axisXCol);

  // Concentric 3-zone XY Joystick
  const int16_t jCx = z1_layout::scaleX(kJogXyCx, c.w);
  const int16_t jCy = z1_layout::scaleY(kJogXyCy, c.h);
  const int16_t r0 = z1_layout::scaleX(kJogXyR0, c.w);
  const int16_t r1 = z1_layout::scaleX(kJogXyR1, c.w);
  const int16_t r2 = z1_layout::scaleX(kJogXyR2, c.w);
  const int16_t r3 = z1_layout::scaleX(kJogXyR3, c.w);

  const uint16_t fastRingBg = cfg.darkTheme ? rgb565(36, 34, 30) : rgb565(254, 249, 235);
  const uint16_t medRingBg = cfg.darkTheme ? rgb565(24, 36, 52) : rgb565(236, 246, 255);
  const uint16_t slowRingBg = cfg.darkTheme ? rgb565(20, 40, 38) : rgb565(236, 253, 245);

  c.fillCircle(jCx, jCy, r3, fastRingBg);
  c.drawCircle(jCx, jCy, r3, (ctx.xyJoyZone == 3) ? pal.amber : blendRgb565(pal.border, pal.amber, 7), (ctx.xyJoyZone == 3) ? 3 : 2);
  c.fillCircle(jCx, jCy, r2, medRingBg);
  c.drawCircle(jCx, jCy, r2, (ctx.xyJoyZone == 2) ? pal.accent : blendRgb565(pal.border, pal.accent, 7), (ctx.xyJoyZone == 2) ? 3 : 1);
  c.fillCircle(jCx, jCy, r1, slowRingBg);
  c.drawCircle(jCx, jCy, r1, (ctx.xyJoyZone == 1) ? pal.emerald : blendRgb565(pal.border, pal.emerald, 7), (ctx.xyJoyZone == 1) ? 3 : 1);

  // Axis crosshairs inside joystick
  c.fillRect(static_cast<int16_t>(jCx - r3 + 4), jCy, static_cast<int16_t>(jCx + r3 - 4), static_cast<int16_t>(jCy + 1), pal.border);
  c.fillRect(jCx, static_cast<int16_t>(jCy - r3 + 4), static_cast<int16_t>(jCx + 1), static_cast<int16_t>(jCy + r3 - 4), pal.border);
  c.drawCircle(jCx, jCy, r0, pal.border, 1);

  // Subtle zone letters centered neatly inside each ring band along upper-right 45 deg
  const int16_t zTagF = z1_layout::scaleFontPx(11, c.w, c.h);
  const int16_t offS = static_cast<int16_t>(((r0 + r1) * 707) / 2000);
  const int16_t offM = static_cast<int16_t>(((r1 + r2) * 707) / 2000);
  const int16_t offF = static_cast<int16_t>(((r2 + r3) * 707) / 2000);
  c.drawTextCentered({static_cast<int16_t>(jCx + offS - 10), static_cast<int16_t>(jCy - offS - 10),
                      static_cast<int16_t>(jCx + offS + 10), static_cast<int16_t>(jCy - offS + 10)},
                     "S", zTagF, pal.emerald, true);
  c.drawTextCentered({static_cast<int16_t>(jCx + offM - 10), static_cast<int16_t>(jCy - offM - 10),
                      static_cast<int16_t>(jCx + offM + 10), static_cast<int16_t>(jCy - offM + 10)},
                     "M", zTagF, pal.accent, true);
  c.drawTextCentered({static_cast<int16_t>(jCx + offF - 10), static_cast<int16_t>(jCy - offF - 10),
                      static_cast<int16_t>(jCx + offF + 10), static_cast<int16_t>(jCy - offF + 10)},
                     "F", zTagF, pal.amber, true);

  // Joystick stem + glowing thumb puck
  const int16_t puckX = static_cast<int16_t>(jCx + ctx.xyJoyDx);
  const int16_t puckY = static_cast<int16_t>(jCy + ctx.xyJoyDy);
  const uint16_t puckCol = ctx.xyJoyActive ? zoneColor(ctx.xyJoyZone, pal) : pal.accent;
  if (ctx.xyJoyDx != 0 || ctx.xyJoyDy != 0) {
    c.drawLine(jCx, jCy, puckX, puckY, puckCol, 4);
  }
  c.fillCircle(puckX, puckY, 20, puckCol);
  c.fillCircle(puckX, puckY, 13, pal.panel);
  c.fillCircle(puckX, puckY, 6, puckCol);

  // 3. Right Z Panel: Z+ / Z- embedded step buttons + 3-zone vertical Z speed lever
  const auto zPanel = z1_layout::scaleRect(kJogZPanel, c.w, c.h);
  c.fillRoundRect(zPanel, 10, pal.panel);
  c.drawRect(zPanel, pal.border, 1);

  drawStepBtn(kJogZPlusBtn, "jog_zp", "Z+", posSub, axisZCol);
  drawStepBtn(kJogZMinusBtn, "jog_zm", "Z-", negSub, axisZCol);

  const auto zTrk = z1_layout::scaleRect(kJogZTrack, c.w, c.h);
  c.fillRoundRect(zTrk, 10, pal.panelAlt);
  c.drawRect(zTrk, pal.border, 1);

  const int16_t zCy = zTrk.cy();
  const int16_t halfH = static_cast<int16_t>(zTrk.height() / 2);
  const int16_t band1 = static_cast<int16_t>((halfH * 42) / 100);
  const int16_t band2 = static_cast<int16_t>((halfH * 71) / 100);

  // Colored side indicator bars for FAST / MED / SLOW bands (both up and down)
  const int16_t barW = 5;
  // Top FAST, MED, SLOW
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 4), static_cast<int16_t>(zTrk.y0 + 6),
             static_cast<int16_t>(zTrk.x0 + 4 + barW), static_cast<int16_t>(zCy - band2), pal.amber);
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 4), static_cast<int16_t>(zCy - band2 + 2),
             static_cast<int16_t>(zTrk.x0 + 4 + barW), static_cast<int16_t>(zCy - band1), pal.accent);
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 4), static_cast<int16_t>(zCy - band1 + 2),
             static_cast<int16_t>(zTrk.x0 + 4 + barW), static_cast<int16_t>(zCy - 10), pal.emerald);
  // Bottom SLOW, MED, FAST
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 4), static_cast<int16_t>(zCy + 10),
             static_cast<int16_t>(zTrk.x0 + 4 + barW), static_cast<int16_t>(zCy + band1 - 2), pal.emerald);
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 4), static_cast<int16_t>(zCy + band1),
             static_cast<int16_t>(zTrk.x0 + 4 + barW), static_cast<int16_t>(zCy + band2 - 2), pal.accent);
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 4), static_cast<int16_t>(zCy + band2),
             static_cast<int16_t>(zTrk.x0 + 4 + barW), static_cast<int16_t>(zTrk.y1 - 6), pal.amber);

  // Subtle zone divider ticks + labels
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 14), static_cast<int16_t>(zCy - band2), static_cast<int16_t>(zTrk.x1 - 10), static_cast<int16_t>(zCy - band2 + 1), pal.border);
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 14), static_cast<int16_t>(zCy - band1), static_cast<int16_t>(zTrk.x1 - 10), static_cast<int16_t>(zCy - band1 + 1), pal.border);
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 14), static_cast<int16_t>(zCy + band1), static_cast<int16_t>(zTrk.x1 - 10), static_cast<int16_t>(zCy + band1 + 1), pal.border);
  c.fillRect(static_cast<int16_t>(zTrk.x0 + 14), static_cast<int16_t>(zCy + band2), static_cast<int16_t>(zTrk.x1 - 10), static_cast<int16_t>(zCy + band2 + 1), pal.border);

  // Center spine
  c.fillRect(static_cast<int16_t>(zTrk.cx() - 2), static_cast<int16_t>(zTrk.y0 + 14),
             static_cast<int16_t>(zTrk.cx() + 2), static_cast<int16_t>(zTrk.y1 - 14), pal.border);

  // Zone text hints on right side of track
  const int16_t zHintX = static_cast<int16_t>(zTrk.x1 - 8);
  c.drawTextRight(zHintX, static_cast<int16_t>(zTrk.y0 + 10), "FAST", zTagF, pal.amber, true);
  c.drawTextRight(zHintX, static_cast<int16_t>(zCy - band1 - 22), "MED", zTagF, pal.accent, true);
  c.drawTextRight(zHintX, static_cast<int16_t>(zCy + band1 + 10), "MED", zTagF, pal.accent, true);
  c.drawTextRight(zHintX, static_cast<int16_t>(zTrk.y1 - 22), "FAST", zTagF, pal.amber, true);

  // Z Lever Handle
  const int16_t handleCy = static_cast<int16_t>(zCy + ctx.zLeverDy);
  const z1_layout::Rect handleR{
      static_cast<int16_t>(zTrk.x0 + 14),
      static_cast<int16_t>(handleCy - 15),
      static_cast<int16_t>(zTrk.x1 - 14),
      static_cast<int16_t>(handleCy + 15),
  };
  const uint16_t hCol = ctx.zLeverActive ? zoneColor(ctx.zLeverZone, pal) : axisZCol;
  c.fillRoundRect(handleR, 8, hCol);
  c.drawRect(handleR, pal.panel, 2);
  const char* hLbl = (!ctx.zLeverActive || ctx.zLeverZone == 0) ? "Z LEVER"
                     : ((ctx.zLeverDy < 0) ? "Z UP" : "Z DOWN");
  c.drawTextCentered(handleR, hLbl, z1_layout::scaleFontPx(13, c.w, c.h), pal.pillTextDark, true);

  if (ctx.keypadOpen) {
    drawKeypadOverlay(c, pal, st, cfg, ctx);
  }
}

void drawQuickMoveOverlay(const Canvas& c,
                          const ThemePalette& pal,
                          const z1_client::MonitorState& st,
                          const UiContext& ctx,
                          uint32_t nowMs) {
  const bool idleOk = isCncIdleForJog(st, ctx, nowMs);
  const auto modal = z1_layout::scaleRect(kQuickMoveModal, c.w, c.h);
  c.fillRoundRect({static_cast<int16_t>(modal.x0 - 4), static_cast<int16_t>(modal.y0 - 4),
                   static_cast<int16_t>(modal.x1 + 4), static_cast<int16_t>(modal.y1 + 4)},
                  14, pal.bg);
  c.fillRoundRect(modal, 12, pal.panel);
  c.drawRect(modal, pal.amber, 2);

  c.drawText(static_cast<int16_t>(modal.x0 + z1_layout::scaleX(18, c.w)),
             static_cast<int16_t>(modal.y0 + z1_layout::scaleY(16, c.h)),
             "QUICK MOVE", z1_layout::scaleFontPx(19, c.w, c.h), pal.amber, true);
  c.drawText(static_cast<int16_t>(modal.x0 + z1_layout::scaleX(18, c.w)),
             static_cast<int16_t>(modal.y0 + z1_layout::scaleY(42, c.h)),
             "LIFTS Z TO CLEARANCE FIRST",
             z1_layout::scaleFontPx(12, c.w, c.h), pal.textMuted, false);

  const auto closeR = z1_layout::scaleRect(kQuickMoveCloseBtn, c.w, c.h);
  c.fillRoundRect(closeR, 7, pal.slate);
  c.drawTextCentered(closeR, "X", z1_layout::scaleFontPx(18, c.w, c.h), pal.pillTextLight, true);

  const int16_t mainF = z1_layout::scaleFontPx(19, c.w, c.h);
  const int16_t subF = z1_layout::scaleFontPx(12, c.w, c.h);
  for (int i = 0; i < 4; ++i) {
    const auto br = z1_layout::scaleRect(quickMoveBtnRect(i), c.w, c.h);
    c.fillRoundRect(br, 10, pal.btnBg);
    c.drawRect(br, idleOk ? pal.amber : pal.border, idleOk ? 2 : 1);
    c.drawTextCentered({br.x0, static_cast<int16_t>(br.y0 + 10), br.x1, static_cast<int16_t>(br.cy() + 6)},
                       kQuickMovePresets[i].label, mainF, idleOk ? pal.text : pal.textMuted, true);
    c.drawTextCentered({br.x0, static_cast<int16_t>(br.cy() + 6), br.x1, static_cast<int16_t>(br.y1 - 8)},
                       kQuickMovePresets[i].sublabel, subF, idleOk ? pal.amber : pal.textMuted, false);
  }

  const auto cancelR = z1_layout::scaleRect(kQuickMoveCancelBtn, c.w, c.h);
  c.fillRoundRect(cancelR, 8, pal.panelAlt);
  c.drawRect(cancelR, pal.border, 1);
  c.drawTextCentered(cancelR, "CANCEL", z1_layout::scaleFontPx(15, c.w, c.h), pal.text, true);
}

void drawControlTab(const Canvas& c,
                    const ThemePalette& pal,
                    const z1_client::MonitorState& st,
                    const config_store::AppConfig& cfg,
                    const UiContext& ctx,
                    uint32_t nowMs) {
  if (ctx.jogMode) {
    drawJogMode(c, pal, st, cfg, ctx, nowMs);
    return;
  }

  // Left panel: Live Work Coordinates (X / Y / Z) + actual live Feed (mm/min) & Spindle (RPM)
  const auto leftPanel = z1_layout::scaleRect(z1_layout::kControlLeftPanelRect, c.w, c.h);
  c.fillRoundRect(leftPanel, 10, pal.panel);
  c.drawRect(leftPanel, pal.border, 1);

  const int16_t hdrFont = z1_layout::scaleFontPx(14, c.w, c.h);
  const int16_t droFont = z1_layout::scaleFontPx(36, c.w, c.h);
  c.drawText(static_cast<int16_t>(leftPanel.x0 + 18), static_cast<int16_t>(leftPanel.y0 + 14), "WORK COORDINATES (MM)", hdrFont, pal.textMuted, true);

  const uint16_t axisXCol = axisColor(0, pal, cfg.darkTheme);
  const uint16_t axisYCol = axisColor(1, pal, cfg.darkTheme);
  const uint16_t axisZCol = axisColor(2, pal, cfg.darkTheme);
  const int16_t leftInnerW = static_cast<int16_t>(leftPanel.width() - 36);
  char buf[64];
  std::snprintf(buf, sizeof(buf), "X %+8.3f", st.wx);
  c.drawTextClipped(static_cast<int16_t>(leftPanel.x0 + 18), static_cast<int16_t>(leftPanel.y0 + 48), leftInnerW, buf, droFont, axisXCol, true, true);
  std::snprintf(buf, sizeof(buf), "Y %+8.3f", st.wy);
  c.drawTextClipped(static_cast<int16_t>(leftPanel.x0 + 18), static_cast<int16_t>(leftPanel.y0 + 100), leftInnerW, buf, droFont, axisYCol, true, true);
  std::snprintf(buf, sizeof(buf), "Z %+8.3f", st.wz);
  c.drawTextClipped(static_cast<int16_t>(leftPanel.x0 + 18), static_cast<int16_t>(leftPanel.y0 + 152), leftInnerW, buf, droFont, axisZCol, true, true);

  c.fillRect(static_cast<int16_t>(leftPanel.x0 + 16), static_cast<int16_t>(leftPanel.y0 + 204), static_cast<int16_t>(leftPanel.x1 - 16), static_cast<int16_t>(leftPanel.y0 + 205), pal.border);

  const int16_t statFont = z1_layout::scaleFontPx(17, c.w, c.h);
  std::snprintf(buf, sizeof(buf), "FEED     %d mm/min", st.feedMmMin);
  c.drawTextClipped(static_cast<int16_t>(leftPanel.x0 + 18), static_cast<int16_t>(leftPanel.y0 + 216), leftInnerW, buf, statFont, pal.text, true);
  std::snprintf(buf, sizeof(buf), "SPINDLE  %d RPM", st.rpm);
  c.drawTextClipped(static_cast<int16_t>(leftPanel.x0 + 18), static_cast<int16_t>(leftPanel.y0 + 244), leftInnerW, buf, statFont, pal.text, true);
  if (st.activeTool > 0 && !st.activeToolName.isEmpty()) {
    std::snprintf(buf, sizeof(buf), "TOOL     T%d %s", st.activeTool, st.activeToolName.c_str());
  } else {
    std::snprintf(buf, sizeof(buf), "TOOL     T%d", st.activeTool);
  }
  c.drawTextClipped(static_cast<int16_t>(leftPanel.x0 + 18), static_cast<int16_t>(leftPanel.y0 + 272), leftInnerW, buf, statFont, pal.textMuted, false);

  const bool canQuickMove = isCncIdleForJog(st, ctx, nowMs);
  const auto qmBtnR = z1_layout::scaleRect(kCtrlQuickMoveBtn, c.w, c.h);
  c.fillRoundRect(qmBtnR, 8, canQuickMove ? pal.tabActiveBg : pal.panelAlt);
  c.drawRect(qmBtnR, canQuickMove ? pal.amber : pal.border, canQuickMove ? 2 : 1);
  if (canQuickMove) {
    c.drawTextCentered(qmBtnR, "QUICK MOVE", z1_layout::scaleFontPx(18, c.w, c.h), pal.amber, true);
  } else {
    const char* qmReason = (!st.online || !st.machineConnected)
                               ? "OFFLINE"
                               : (st.state.equalsIgnoreCase("Alarm")
                                      ? "UNLOCK FIRST"
                                      : (st.rpm >= 10 ? "SPINDLE ON" : "IDLE / HOLD ONLY"));
    c.drawTextCentered({qmBtnR.x0, static_cast<int16_t>(qmBtnR.y0 + 4), qmBtnR.x1, static_cast<int16_t>(qmBtnR.cy() + 2)},
                       "QUICK MOVE", z1_layout::scaleFontPx(15, c.w, c.h), pal.textMuted, true);
    c.drawTextCentered({qmBtnR.x0, static_cast<int16_t>(qmBtnR.cy() + 2), qmBtnR.x1, static_cast<int16_t>(qmBtnR.y1 - 4)},
                       qmReason, z1_layout::scaleFontPx(11, c.w, c.h), pal.textMuted, false);
  }

  // Pause After Current Op toggle button next to Quick Move
  const bool spArmed = st.spCur;
  const bool spCan = st.spCurOk || spArmed;
  const auto spBtnR = z1_layout::scaleRect(kCtrlPauseAfterOpBtn, c.w, c.h);
  const uint16_t spBg = spArmed ? pal.amber : (spCan ? pal.tabActiveBg : pal.panelAlt);
  const uint16_t spBdr = spArmed ? pal.amber : (spCan ? pal.amber : pal.border);
  const uint16_t spFg = spArmed ? pal.pillTextDark : (spCan ? pal.amber : pal.textMuted);
  c.fillRoundRect(spBtnR, 8, spBg);
  c.drawRect(spBtnR, spBdr, (spArmed || spCan) ? 2 : 1);
  c.drawTextCentered({spBtnR.x0, static_cast<int16_t>(spBtnR.y0 + 4), spBtnR.x1, static_cast<int16_t>(spBtnR.cy() + 2)},
                     spArmed ? "PAUSE ARMED" : "PAUSE OP", z1_layout::scaleFontPx(15, c.w, c.h), spFg, true);
  c.drawTextCentered({spBtnR.x0, static_cast<int16_t>(spBtnR.cy() + 2), spBtnR.x1, static_cast<int16_t>(spBtnR.y1 - 4)},
                     spArmed ? "TAP TO CLEAR" : (spCan ? "AFTER OP END" : "UNAVAILABLE"),
                     z1_layout::scaleFontPx(11, c.w, c.h), spFg, false);

  // Right panel: Dynamically rendered from z1_layout::kControlButtons
  const auto rightPanel = z1_layout::scaleRect(z1_layout::kControlRightPanelRect, c.w, c.h);
  c.fillRoundRect(rightPanel, 10, pal.panel);
  c.drawRect(rightPanel, pal.border, 1);

  c.drawText(static_cast<int16_t>(rightPanel.x0 + 16), static_cast<int16_t>(rightPanel.y0 + 14), "CNC CONTROLS", hdrFont, pal.textMuted, true);

  const bool isPaused = isStatePaused(st);
  const int16_t btnFont = z1_layout::scaleFontPx(18, c.w, c.h);
  const int16_t subFont = z1_layout::scaleFontPx(14, c.w, c.h);

  for (size_t i = 0; i < z1_layout::kControlButtonCount; ++i) {
    const auto& btn = z1_layout::kControlButtons[i];
    const auto br = z1_layout::scaleRect(btn.rect, c.w, c.h);
    const bool pressed = (!ctx.activeBtnId.isEmpty() && ctx.activeBtnId == btn.id && nowMs < ctx.activeBtnUntilMs);

    uint16_t bg = pressed ? pal.btnPressBg : pal.btnBg;
    uint16_t fg = pressed ? pal.pillTextDark : pal.text;
    uint16_t bdr = pressed ? pal.accent : pal.border;

    char dynMain[28];
    char dynSub[28];
    const char* mainLabel = btn.label;
    const char* subLabel = btn.sublabel;
    uint8_t holdFillPct = 0;

    if (btn.actionId == z1_layout::ControlActionId::HoldResume) {
      bg = pressed ? pal.btnPressBg : (isPaused ? pal.emerald : pal.amber);
      fg = pal.pillTextDark;
      bdr = bg;
      mainLabel = isPaused ? "RESUME" : "HOLD";
      subLabel = isPaused ? "CYCLE START" : "SUSPEND";
    } else if (btn.actionId == z1_layout::ControlActionId::Abort) {
      const bool armed = (!cfg.abortHoldMode && ctx.abortArmed && nowMs < ctx.abortArmedUntilMs);
      const bool holding = (cfg.abortHoldMode && ctx.abortHoldPct > 0);
      if (armed || pressed) {
        bg = pal.crimson;
        fg = pal.pillTextLight;
        bdr = pal.pillTextLight;
        mainLabel = "CONFIRM?";
        const uint32_t remSec = (armed && ctx.abortArmedUntilMs > nowMs)
                                    ? ((ctx.abortArmedUntilMs - nowMs + 999) / 1000)
                                    : 1;
        std::snprintf(dynSub, sizeof(dynSub), "TAP AGAIN (%us)", static_cast<unsigned>(remSec));
        subLabel = dynSub;
      } else if (holding) {
        bg = pal.btnBg;
        fg = pal.pillTextLight;
        bdr = pal.crimson;
        holdFillPct = ctx.abortHoldPct;
        mainLabel = "ABORTING...";
        subLabel = "KEEP HOLDING";
      } else {
        bg = cfg.darkTheme ? rgb565(64, 20, 26) : rgb565(254, 226, 226);
        fg = cfg.darkTheme ? rgb565(254, 202, 202) : rgb565(185, 28, 28);
        bdr = pal.crimson;
        mainLabel = "ABORT";
        subLabel = cfg.abortHoldMode ? "HOLD 1.5s" : "2X TAP";
      }
    } else if (btn.actionId == z1_layout::ControlActionId::FeedReset) {
      std::snprintf(dynMain, sizeof(dynMain), "FEED %d%%", st.feedOv);
      mainLabel = dynMain;
    } else if (btn.actionId == z1_layout::ControlActionId::SpeedReset) {
      std::snprintf(dynMain, sizeof(dynMain), "SPEED %d%%", st.spindleOv);
      mainLabel = dynMain;
    } else if (btn.actionId == z1_layout::ControlActionId::JogMode) {
      bg = pressed ? pal.btnPressBg : pal.tabActiveBg;
      fg = pressed ? pal.pillTextDark : pal.accent;
      bdr = pal.accent;
      mainLabel = "JOG / MOVE";
      subLabel = "AXIS CONTROL";
    } else if (btn.actionId == z1_layout::ControlActionId::Unlock) {
      const bool inAlarm = (st.state == "Alarm");
      bg = pressed ? pal.btnPressBg : (inAlarm ? pal.amber : pal.btnBg);
      fg = (pressed || inAlarm) ? pal.pillTextDark : pal.text;
      bdr = pressed ? pal.accent : (inAlarm ? pal.amber : pal.border);
      mainLabel = "UNLOCK";
      subLabel = "CLEAR ALARM";
    }

    c.fillRoundRect(br, 8, bg);
    if (holdFillPct > 0) {
      const int16_t fw = static_cast<int16_t>((static_cast<int32_t>(br.width() - 4) * holdFillPct) / 100);
      if (fw > 2) {
        c.fillRoundRect({static_cast<int16_t>(br.x0 + 2), static_cast<int16_t>(br.y0 + 2),
                         static_cast<int16_t>(br.x0 + 2 + fw), static_cast<int16_t>(br.y1 - 2)},
                        6, pal.crimson);
      }
    }
    c.drawRect(br, bdr, 2);

    if (subLabel && subLabel[0] != '\0') {
      c.drawTextCentered({br.x0, static_cast<int16_t>(br.y0 + 6), br.x1, static_cast<int16_t>(br.cy() + 2)}, mainLabel, btnFont, fg, true);
      c.drawTextCentered({br.x0, static_cast<int16_t>(br.cy() + 2), br.x1, static_cast<int16_t>(br.y1 - 4)}, subLabel, subFont, fg, false);
    } else {
      c.drawTextCentered(br, mainLabel, btnFont, fg, true);
    }
  }

  // Temporary action toast overlay across bottom row
  if (!ctx.toastText.isEmpty() && nowMs < ctx.toastUntilMs) {
    const auto toastRect = z1_layout::scaleRect(z1_layout::kControlReservedBottomRect, c.w, c.h);
    c.fillRoundRect(toastRect, 8, ctx.toastOk ? pal.emerald : pal.crimson);
    c.drawTextCentered(toastRect, ctx.toastText.c_str(), z1_layout::scaleFontPx(18, c.w, c.h), pal.pillTextLight, true);
  }

  if (ctx.quickMoveOpen) {
    drawQuickMoveOverlay(c, pal, st, ctx, nowMs);
  }
}

void drawRefreshIcon(const Canvas& c, z1_layout::Rect r, uint16_t fg, uint16_t /*bg*/) {
  // 4-bit (16-level) anti-aliased 24x24 clockwise circular refresh arrow (288 bytes)
  static constexpr uint8_t kIcon24[288] = {
      0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
      0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
      0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x39, 0xCD, 0xDC, 0x93, 0x00, 0x25, 0x00, 0x00,
      0x00, 0x00, 0x00, 0x1B, 0xFF, 0xFF, 0xFF, 0xFF, 0xA5, 0xF9, 0x00, 0x00, 0x00, 0x00, 0x03, 0xEF,
      0xFF, 0xEB, 0xBE, 0xFF, 0xFF, 0xF8, 0x00, 0x00, 0x00, 0x00, 0x1E, 0xFF, 0xC4, 0x10, 0x00, 0x4F,
      0xFF, 0xF9, 0x00, 0x00, 0x00, 0x00, 0xBF, 0xF9, 0x00, 0x00, 0x01, 0xAF, 0xFF, 0xFA, 0x00, 0x00,
      0x00, 0x03, 0xFF, 0xC0, 0x00, 0x00, 0x00, 0x24, 0x8C, 0xFA, 0x00, 0x00, 0x00, 0x09, 0xFF, 0x40,
      0x00, 0x00, 0x00, 0x00, 0x00, 0x23, 0x00, 0x00, 0x00, 0x0C, 0xFE, 0x00, 0x00, 0x00, 0x00, 0x00,
      0x00, 0x00, 0x00, 0x00, 0x00, 0x0D, 0xFB, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
      0x00, 0x0D, 0xFB, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0xFE, 0x00,
      0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x09, 0xFF, 0x40, 0x00, 0x00, 0x00, 0x00,
      0x00, 0x00, 0x00, 0x00, 0x00, 0x03, 0xFF, 0xC0, 0x00, 0x00, 0x00, 0x00, 0x08, 0x80, 0x00, 0x00,
      0x00, 0x00, 0xBF, 0xF9, 0x00, 0x00, 0x00, 0x00, 0x9F, 0xF4, 0x00, 0x00, 0x00, 0x00, 0x1E, 0xFF,
      0xC4, 0x10, 0x01, 0x4C, 0xFF, 0xE1, 0x00, 0x00, 0x00, 0x00, 0x03, 0xEF, 0xFF, 0xEB, 0xBE, 0xFF,
      0xFE, 0x30, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1B, 0xFF, 0xFF, 0xFF, 0xFF, 0xB1, 0x00, 0x00, 0x00,
      0x00, 0x00, 0x00, 0x00, 0x39, 0xCD, 0xDC, 0x93, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
      0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
      0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
  };
  const int16_t x0 = static_cast<int16_t>(r.x0 + (r.width() - 24) / 2);
  const int16_t y0 = static_cast<int16_t>(r.y0 + (r.height() - 24) / 2);
  for (int16_t row = 0; row < 24; ++row) {
    const int16_t dstY = static_cast<int16_t>(y0 + row);
    if (dstY < 0 || dstY >= c.h) continue;
    uint16_t* dstRow = c.fb + static_cast<int32_t>(dstY) * c.w;
    for (int16_t col = 0; col < 24; ++col) {
      const int16_t dstX = static_cast<int16_t>(x0 + col);
      if (dstX < 0 || dstX >= c.w) continue;
      const uint32_t idx = static_cast<uint32_t>(row) * 24u + static_cast<uint32_t>(col);
      const uint8_t packed = kIcon24[idx >> 1];
      const uint8_t a4 = (idx & 1u) ? (packed & 0x0Fu) : (packed >> 4);
      if (a4 > 0) {
        dstRow[dstX] = blendRgb565(dstRow[dstX], fg, a4);
      }
    }
  }
}

void drawSettingsDropdown(const Canvas& c,
                          const ThemePalette& pal,
                          const z1_client::MonitorState& st,
                          const config_store::AppConfig& cfg) {
  const auto modal = z1_layout::scaleRect(kSetModalRect, c.w, c.h);
  c.fillRoundRect(modal, 12, pal.panel);
  c.drawRect(modal, pal.accent, 2);

  const int16_t titleFont = z1_layout::scaleFontPx(19, c.w, c.h);
  const int16_t lblFont = z1_layout::scaleFontPx(14, c.w, c.h);
  const int16_t optFont = z1_layout::scaleFontPx(15, c.w, c.h);
  const int16_t hintFont = z1_layout::scaleFontPx(11, c.w, c.h);

  char hdrTxt[48];
  if (st.fwMismatch && !st.expectedFwVersion.isEmpty()) {
    std::snprintf(hdrTxt, sizeof(hdrTxt), "FW UPDATE: v%s -> v%s",
                  z1_client::kFirmwareVersion, st.expectedFwVersion.c_str());
  } else {
    std::snprintf(hdrTxt, sizeof(hdrTxt), "QUICK SETTINGS  (v%s)", z1_client::kFirmwareVersion);
  }
  c.drawTextCentered({modal.x0, static_cast<int16_t>(modal.y0 + 8), modal.x1, static_cast<int16_t>(modal.y0 + 38)},
                     hdrTxt, titleFont, st.fwMismatch ? pal.amber : pal.accent, true);

  auto drawRowLabel = [&](int16_t lx, int16_t ly0, int16_t ly1, const char* title, const char* hint = nullptr) {
    const int16_t sx = z1_layout::scaleX(lx, c.w);
    const int16_t sy0 = z1_layout::scaleY(ly0, c.h);
    const int16_t sy1 = z1_layout::scaleY(ly1, c.h);
    if (hint && hint[0] != '\0') {
      c.drawText(sx, static_cast<int16_t>(sy0 + 4), title, lblFont, pal.text, true);
      c.drawText(sx, static_cast<int16_t>(sy0 + 22), hint, hintFont, pal.textMuted, false);
    } else {
      const int16_t capH = smooth_fonts::pickFace(lblFont, true, false).capHeight;
      c.drawText(sx, static_cast<int16_t>(sy0 + (sy1 - sy0 - capH) / 2), title, lblFont, pal.text, true);
    }
  };

  auto drawOptionPill = [&](z1_layout::Rect logical, const char* txt, bool selected) {
    const auto r = z1_layout::scaleRect(logical, c.w, c.h);
    const uint16_t bg = selected ? pal.tabActiveBg : pal.btnBg;
    const uint16_t fg = selected ? pal.accent : pal.textMuted;
    const uint16_t bdr = selected ? pal.accent : pal.border;
    c.fillRoundRect(r, 7, bg);
    c.drawRect(r, bdr, selected ? 2 : 1);
    c.drawTextCentered(r, txt, optFont, fg, selected);
  };

  // Row 1: Brightness slider + inc/dec buttons
  char brHint[20];
  std::snprintf(brHint, sizeof(brHint), "%u%%", static_cast<unsigned>(cfg.brightnessPct));
  drawRowLabel(64, 94, 134, "BRIGHTNESS", brHint);

  const auto decR = z1_layout::scaleRect(kSetBrightDecBtn, c.w, c.h);
  const auto incR = z1_layout::scaleRect(kSetBrightIncBtn, c.w, c.h);
  c.fillRoundRect(decR, 7, pal.btnBg);
  c.drawRect(decR, pal.border, 1);
  c.drawTextCentered(decR, "-", z1_layout::scaleFontPx(22, c.w, c.h), pal.text, true);
  c.fillRoundRect(incR, 7, pal.btnBg);
  c.drawRect(incR, pal.border, 1);
  c.drawTextCentered(incR, "+", z1_layout::scaleFontPx(22, c.w, c.h), pal.text, true);

  const auto slR = z1_layout::scaleRect(kSetBrightSlider, c.w, c.h);
  const int16_t trackY0 = static_cast<int16_t>(slR.cy() - 5);
  const int16_t trackY1 = static_cast<int16_t>(slR.cy() + 5);
  const z1_layout::Rect track{static_cast<int16_t>(slR.x0 + 8), trackY0, static_cast<int16_t>(slR.x1 - 8), trackY1};
  c.fillRoundRect(track, 5, pal.panelAlt);
  const int pctClamped = std::max(15, std::min(100, static_cast<int>(cfg.brightnessPct)));
  const int16_t fillW = static_cast<int16_t>((static_cast<int32_t>(track.width()) * (pctClamped - 15)) / 85);
  if (fillW > 2) {
    c.fillRoundRect({track.x0, track.y0, static_cast<int16_t>(track.x0 + fillW), track.y1}, 5, pal.accent);
  }
  const int16_t knobX = static_cast<int16_t>(track.x0 + fillW);
  c.fillCircle(knobX, slR.cy(), 11, pal.accent);
  c.fillCircle(knobX, slR.cy(), 5, pal.panel);

  // Row 2: Theme (Dark / Light) | Orientation (0 DEG / 180 DEG)
  drawRowLabel(64, 146, 184, "THEME");
  drawOptionPill(kSetThemeDarkBtn, "DARK", cfg.darkTheme);
  drawOptionPill(kSetThemeLightBtn, "LIGHT", !cfg.darkTheme);

  drawRowLabel(414, 146, 184, "ROTATE");
  drawOptionPill(kSetRot0Btn, "0 DEG", !cfg.rotation180);
  drawOptionPill(kSetRot180Btn, "180 DEG", cfg.rotation180);

  // Row 3: Abort Confirmation Mode (neutral styling)
  drawRowLabel(64, 196, 234, "ABORT MODE");
  drawOptionPill(kSetAbort2xBtn, "DOUBLE-TAP", !cfg.abortHoldMode);
  drawOptionPill(kSetAbortHoldBtn, "HOLD 1.5s", cfg.abortHoldMode);

  // Row 4: Poll Rate options + blue Refresh icon button (closes menu & polls immediately)
  drawRowLabel(64, 246, 284, "POLL RATE");
  for (int i = 0; i < 4; ++i) {
    drawOptionPill(kSetPollOptRects[i], kPollLabels[i], cfg.pollSec == kPollOpts[i]);
  }
  const auto refR = z1_layout::scaleRect(kSetRefreshBtn, c.w, c.h);
  c.fillRoundRect(refR, 7, pal.accent);
  drawRefreshIcon(c, refR, pal.pillTextDark, pal.accent);

  // Row 5: Screen Off (backlight off, touch to wake)
  drawRowLabel(64, 296, 334, "SCREEN OFF", "TOUCH WAKE");
  for (int i = 0; i < 4; ++i) {
    drawOptionPill(kSetScreenOffRects[i], kScreenOffLabels[i], cfg.autoOffSec == kScreenOffOpts[i]);
  }

  // Row 6: Deep Sleep (BOOT button to wake)
  drawRowLabel(64, 346, 384, "DEEP SLEEP", "BOOT WAKE");
  for (int i = 0; i < 5; ++i) {
    drawOptionPill(kSetSleepRects[i], kSleepLabels[i], cfg.sleepMin == kSleepOpts[i]);
  }

  // Row 7: Bottom action buttons
  const auto webR = z1_layout::scaleRect(kSetWebCfgBtn, c.w, c.h);
  c.fillRoundRect(webR, 8, pal.accent);
  c.drawTextCentered(webR, "WEB CONFIG", z1_layout::scaleFontPx(17, c.w, c.h), pal.pillTextDark, true);

  const auto closeR = z1_layout::scaleRect(kSetCloseBtn, c.w, c.h);
  c.fillRoundRect(closeR, 8, pal.slate);
  c.drawTextCentered(closeR, "CLOSE", z1_layout::scaleFontPx(17, c.w, c.h), pal.pillTextLight, true);
}

void drawWebConfigOverlay(const Canvas& c,
                          const ThemePalette& pal,
                          const web_config::PortalInfo& portal) {
  c.fillRect(0, 0, c.w, c.h, pal.bg);
  const auto card = z1_layout::scaleRect({44, 34, 756, 446}, c.w, c.h);
  c.fillRoundRect(card, 14, pal.panel);
  c.drawRect(card, pal.accent, 2);

  c.drawTextCentered({card.x0, static_cast<int16_t>(card.y0 + 18), card.x1, static_cast<int16_t>(card.y0 + 58)},
                     portal.softApMode ? "WIRELESS SETUP (SOFT-AP MODE)" : "WIRELESS WEB CONFIG (LAN MODE)",
                     z1_layout::scaleFontPx(22, c.w, c.h), pal.accent, true);

  const int16_t xL = static_cast<int16_t>(card.x0 + z1_layout::scaleX(36, c.w));
  const int16_t lblF = z1_layout::scaleFontPx(15, c.w, c.h);
  const int16_t valF = z1_layout::scaleFontPx(28, c.w, c.h);

  if (portal.softApMode) {
    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(78, c.h)), "1. JOIN WI-FI NETWORK:", lblF, pal.textMuted, true);
    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(102, c.h)), portal.ssid.c_str(), valF, pal.text, true);

    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(152, c.h)), "2. WPA2 PASSWORD:", lblF, pal.textMuted, true);
    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(176, c.h)), portal.secret.c_str(), valF, pal.amber, true);

    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(226, c.h)), "3. OPEN IN BROWSER:", lblF, pal.textMuted, true);
    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(250, c.h)), portal.url.c_str(), valF, pal.emerald, true);
  } else {
    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(86, c.h)), "1. OPEN IN BROWSER ON LAN:", lblF, pal.textMuted, true);
    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(112, c.h)), portal.url.c_str(), valF, pal.emerald, true);

    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(176, c.h)), "2. ENTER 6-CHAR SECURITY PIN:", lblF, pal.textMuted, true);
    c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(202, c.h)), portal.secret.c_str(), z1_layout::scaleFontPx(38, c.w, c.h), pal.amber, true);
  }

  char remBuf[48];
  std::snprintf(remBuf, sizeof(remBuf), "Auto-exits in %um %02us",
                static_cast<unsigned>(portal.remainSec / 60),
                static_cast<unsigned>(portal.remainSec % 60));
  c.drawText(xL, static_cast<int16_t>(card.y0 + z1_layout::scaleY(298, c.h)), remBuf, z1_layout::scaleFontPx(16, c.w, c.h), pal.textMuted, false);

  const auto exitBtn = z1_layout::scaleRect(kWebExitBtn, c.w, c.h);
  c.fillRoundRect(exitBtn, 10, pal.crimson);
  c.drawTextCentered(exitBtn, "EXIT WEB CONFIG", z1_layout::scaleFontPx(20, c.w, c.h), pal.pillTextLight, true);
}

uint16_t nextPollSec(uint16_t cur) {
  if (cur <= 2) return 5;
  if (cur <= 5) return 10;
  if (cur <= 10) return 30;
  return 2;
}

uint16_t nextAutoOffSec(uint16_t cur) {
  if (cur == 60) return 300;
  if (cur == 300) return 900;
  if (cur == 900) return 0;
  return 60;
}

} // namespace

void render(uint16_t* fb,
            int16_t w,
            int16_t h,
            const z1_client::MonitorState& st,
            const config_store::AppConfig& cfg,
            const web_config::PortalInfo& portal,
            const UiContext& ctx,
            uint32_t nowMs) {
  if (!fb) return;
  const Canvas c{fb, w, h};
  const ThemePalette& pal = cfg.darkTheme ? kDarkTheme : kLightTheme;

  if (portal.active) {
    drawWebConfigOverlay(c, pal, portal);
    return;
  }

  c.fillRect(0, 0, w, h, pal.bg);
  drawHeader(c, pal, st, nowMs);
  drawTabBar(c, pal, ctx.activeTab);

  switch (ctx.activeTab) {
    case 0: drawOverviewTab(c, pal, st, nowMs); break;
    case 1: drawClockTab(c, pal, st, nowMs); break;
    case 2: drawToolsTab(c, pal, st); break;
    case 3: drawOpsTab(c, pal, st); break;
    case 4: drawPreviewTab(c, pal, st, cfg); break;
    case 5: drawCameraTab(c, pal, ctx); break;
    case 6: drawControlTab(c, pal, st, cfg, ctx, nowMs); break;
    default: drawOverviewTab(c, pal, st, nowMs); break;
  }

  if (ctx.settingsOpen) {
    drawSettingsDropdown(c, pal, st, cfg);
  }
}

UiAction handleTouch(const display_hw::TouchEvent& ev,
                     int16_t w,
                     int16_t h,
                     const z1_client::MonitorState& st,
                     config_store::AppConfig& cfg,
                     const web_config::PortalInfo& portal,
                     UiContext& ctx,
                     uint32_t nowMs) {
  UiAction act;
  if (ev.type == display_hw::TouchEventType::None) {
    return act;
  }

  if (portal.active) {
    if (z1_layout::scaleRect(kWebExitBtn, w, h).contains(ev.x, ev.y, 8)) {
      act.type = UiActionType::ExitWebConfig;
    }
    return act;
  }

  // If user just released a joystick or Z-lever drag, snap back to center, swallow tap/swipe, and refresh DRO
  if (ctx.xyJoyActive || ctx.zLeverActive) {
    ctx.xyJoyActive = false;
    ctx.xyJoyDx = 0;
    ctx.xyJoyDy = 0;
    ctx.xyJoyZone = 0;
    ctx.zLeverActive = false;
    ctx.zLeverDy = 0;
    ctx.zLeverZone = 0;
    act.type = UiActionType::RefreshNow;
    return act;
  }

  if (ev.type == display_hw::TouchEventType::SwipeDown) {
    if (ctx.activeTab == 6 && ctx.jogMode && ev.startY >= z1_layout::scaleY(48, h)) {
      return act;
    }
    ctx.settingsOpen = true;
    ctx.keypadOpen = false;
    act.type = UiActionType::RedrawOnly;
    return act;
  }

  if (ctx.settingsOpen) {
    // Brightness - / + / slider bar
    if (z1_layout::scaleRect(kSetBrightDecBtn, w, h).contains(ev.x, ev.y, 4)) {
      const int next = std::max(15, static_cast<int>(cfg.brightnessPct) - 10);
      cfg.brightnessPct = static_cast<uint8_t>(next);
      act.type = UiActionType::ConfigChanged;
      return act;
    }
    if (z1_layout::scaleRect(kSetBrightIncBtn, w, h).contains(ev.x, ev.y, 4)) {
      const int next = std::min(100, static_cast<int>(cfg.brightnessPct) + 10);
      cfg.brightnessPct = static_cast<uint8_t>(next);
      act.type = UiActionType::ConfigChanged;
      return act;
    }
    const auto slR = z1_layout::scaleRect(kSetBrightSlider, w, h);
    if (slR.contains(ev.x, ev.y, 4)) {
      const int16_t tx0 = static_cast<int16_t>(slR.x0 + 8);
      const int16_t tx1 = static_cast<int16_t>(slR.x1 - 8);
      const int span = std::max(1, static_cast<int>(tx1 - tx0));
      const int rel = std::max(0, std::min(span, static_cast<int>(ev.x - tx0)));
      int pct = 15 + (rel * 85 + span / 2) / span;
      pct = ((pct + 2) / 5) * 5;
      if (pct < 15) pct = 15;
      if (pct > 100) pct = 100;
      cfg.brightnessPct = static_cast<uint8_t>(pct);
      act.type = UiActionType::ConfigChanged;
      return act;
    }

    // Theme: DARK / LIGHT
    if (z1_layout::scaleRect(kSetThemeDarkBtn, w, h).contains(ev.x, ev.y)) {
      if (!cfg.darkTheme) {
        cfg.darkTheme = true;
        act.type = UiActionType::ConfigChanged;
      }
      return act;
    }
    if (z1_layout::scaleRect(kSetThemeLightBtn, w, h).contains(ev.x, ev.y)) {
      if (cfg.darkTheme) {
        cfg.darkTheme = false;
        act.type = UiActionType::ConfigChanged;
      }
      return act;
    }

    // Orientation: 0 DEG / 180 DEG
    if (z1_layout::scaleRect(kSetRot0Btn, w, h).contains(ev.x, ev.y)) {
      if (cfg.rotation180) {
        cfg.rotation180 = false;
        act.type = UiActionType::ConfigChanged;
      }
      return act;
    }
    if (z1_layout::scaleRect(kSetRot180Btn, w, h).contains(ev.x, ev.y)) {
      if (!cfg.rotation180) {
        cfg.rotation180 = true;
        act.type = UiActionType::ConfigChanged;
      }
      return act;
    }

    // Abort confirmation mode: DOUBLE-TAP / HOLD 1.5s
    if (z1_layout::scaleRect(kSetAbort2xBtn, w, h).contains(ev.x, ev.y)) {
      if (cfg.abortHoldMode) {
        cfg.abortHoldMode = false;
        ctx.abortArmed = false;
        ctx.abortHoldPct = 0;
        act.type = UiActionType::ConfigChanged;
      }
      return act;
    }
    if (z1_layout::scaleRect(kSetAbortHoldBtn, w, h).contains(ev.x, ev.y)) {
      if (!cfg.abortHoldMode) {
        cfg.abortHoldMode = true;
        ctx.abortArmed = false;
        ctx.abortHoldPct = 0;
        act.type = UiActionType::ConfigChanged;
      }
      return act;
    }

    // Poll rate options
    for (int i = 0; i < 4; ++i) {
      if (z1_layout::scaleRect(kSetPollOptRects[i], w, h).contains(ev.x, ev.y)) {
        if (cfg.pollSec != kPollOpts[i]) {
          cfg.pollSec = kPollOpts[i];
          act.type = UiActionType::ConfigChanged;
        }
        return act;
      }
    }

    // Blue Refresh icon button (closes menu and polls immediately)
    if (z1_layout::scaleRect(kSetRefreshBtn, w, h).contains(ev.x, ev.y, 4)) {
      ctx.settingsOpen = false;
      act.type = UiActionType::RefreshNow;
      return act;
    }

    // Screen Off (touch to wake) options
    for (int i = 0; i < 4; ++i) {
      if (z1_layout::scaleRect(kSetScreenOffRects[i], w, h).contains(ev.x, ev.y)) {
        if (cfg.autoOffSec != kScreenOffOpts[i]) {
          cfg.autoOffSec = kScreenOffOpts[i];
          act.type = UiActionType::ConfigChanged;
        }
        return act;
      }
    }

    // Deep Sleep (BOOT button to wake) options
    for (int i = 0; i < 5; ++i) {
      if (z1_layout::scaleRect(kSetSleepRects[i], w, h).contains(ev.x, ev.y)) {
        if (cfg.sleepMin != kSleepOpts[i]) {
          cfg.sleepMin = kSleepOpts[i];
          act.type = UiActionType::ConfigChanged;
        }
        return act;
      }
    }

    // Web Config / Close / Tap outside
    if (z1_layout::scaleRect(kSetWebCfgBtn, w, h).contains(ev.x, ev.y)) {
      ctx.settingsOpen = false;
      act.type = UiActionType::OpenWebConfig;
      return act;
    }
    if (z1_layout::scaleRect(kSetCloseBtn, w, h).contains(ev.x, ev.y) ||
        !z1_layout::scaleRect(kSetModalRect, w, h).contains(ev.x, ev.y)) {
      ctx.settingsOpen = false;
      act.type = UiActionType::RedrawOnly;
      return act;
    }
    return act;
  }

  // Tap top header opens Quick-Settings dropdown
  if (z1_layout::scaleRect(z1_layout::kHeaderRect, w, h).contains(ev.x, ev.y)) {
    ctx.settingsOpen = true;
    act.type = UiActionType::RedrawOnly;
    return act;
  }

  // Bottom 7-tab bar hit-test via shared z1_layout::tabIndexAt()
  const int tabIdx = z1_layout::tabIndexAt(ev.x, ev.y, w, h);
  if (tabIdx >= 0 && tabIdx < static_cast<int>(z1_layout::kTabCount)) {
    ctx.activeTab = tabIdx;
    ctx.abortArmed = false;
    ctx.abortHoldPct = 0;
    act.type = UiActionType::RedrawOnly;
    return act;
  }

  // Tab 4 PREVIEW: synced XY: ON / OFF toggle button
  if (ctx.activeTab == 4) {
    if (z1_layout::scaleRect(z1_layout::kPreviewCrosshairRect, w, h).contains(ev.x, ev.y, 6)) {
      cfg.showCrosshair = !cfg.showCrosshair;
      act.type = UiActionType::ConfigChanged;
      return act;
    }
  }

  // Tab 5 CAMERA: 1x/2x Zoom, Anti-Glare, Delta/ROI/Full Mode, Tap Status Card to Reconnect
  if (ctx.activeTab == 5) {
    if (z1_layout::scaleRect(z1_layout::kCameraZoomRect, w, h).contains(ev.x, ev.y, 6)) {
      ctx.camZoom2x = !ctx.camZoom2x;
      act.type = UiActionType::CameraOptionsChanged;
      return act;
    }
    if (z1_layout::scaleRect(z1_layout::kCameraGlareRect, w, h).contains(ev.x, ev.y, 6)) {
      ctx.camGlare = !ctx.camGlare;
      act.type = UiActionType::CameraOptionsChanged;
      return act;
    }
    if (z1_layout::scaleRect(z1_layout::kCameraModeRect, w, h).contains(ev.x, ev.y, 6)) {
      ctx.camMode = static_cast<uint8_t>((ctx.camMode + 1u) % 3u);
      act.type = UiActionType::CameraOptionsChanged;
      return act;
    }
    if (z1_layout::scaleRect(z1_layout::kCameraRefreshRect, w, h).contains(ev.x, ev.y, 6)) {
      act.type = UiActionType::CameraReconnect;
      return act;
    }
    return act;
  }

  // Tab 6 CONTROL: Job Control Mode OR Jog / Movement Control Mode (with Numeric Keypad Modal)
  if (ctx.activeTab == 6) {
    if (ctx.jogMode && ctx.keypadOpen) {
      if (z1_layout::scaleRect(kKeypadAbsBtn, w, h).contains(ev.x, ev.y, 4)) {
        ctx.keypadRelative = false;
        act.type = UiActionType::RedrawOnly;
        return act;
      }
      if (z1_layout::scaleRect(kKeypadRelBtn, w, h).contains(ev.x, ev.y, 4)) {
        ctx.keypadRelative = true;
        act.type = UiActionType::RedrawOnly;
        return act;
      }
      if (z1_layout::scaleRect(kKeypadCloseBtn, w, h).contains(ev.x, ev.y, 4) ||
          !z1_layout::scaleRect(kKeypadModal, w, h).contains(ev.x, ev.y)) {
        ctx.keypadOpen = false;
        act.type = UiActionType::RedrawOnly;
        return act;
      }
      for (int i = 0; i < 16; ++i) {
        if (!z1_layout::scaleRect(keypadKeyRect(i), w, h).contains(ev.x, ev.y, 2)) {
          continue;
        }
        const char* k = kKeypadKeys[i];
        if (i == 3) { // BKSP
          if (!ctx.keypadText.isEmpty()) {
            ctx.keypadText.remove(ctx.keypadText.length() - 1);
          }
          act.type = UiActionType::RedrawOnly;
          return act;
        }
        if (i == 7) { // CLR
          ctx.keypadText = "";
          act.type = UiActionType::RedrawOnly;
          return act;
        }
        if (i == 11) { // 0.0
          ctx.keypadText = "0";
          act.type = UiActionType::RedrawOnly;
          return act;
        }
        if (i == 12) { // +/-
          if (ctx.keypadText.startsWith("-")) {
            ctx.keypadText.remove(0, 1);
          } else if (ctx.keypadText.length() < 9) {
            ctx.keypadText = String("-") + ctx.keypadText;
          }
          act.type = UiActionType::RedrawOnly;
          return act;
        }
        if (i == 15) { // GO
          if (!isCncIdleForJog(st, ctx, nowMs)) {
            ctx.keypadOpen = false;
            ctx.toastText = "CNC MUST BE IDLE";
            ctx.toastOk = false;
            ctx.toastUntilMs = nowMs + 1600;
            act.type = UiActionType::RedrawOnly;
            return act;
          }
          const String raw = ctx.keypadText.isEmpty() ? String("0") : ctx.keypadText;
          char* endPtr = nullptr;
          const float val = std::strtof(raw.c_str(), &endPtr);
          if (endPtr == raw.c_str()) {
            ctx.toastText = "INVALID NUMBER";
            ctx.toastOk = false;
            ctx.toastUntilMs = nowMs + 1400;
            act.type = UiActionType::RedrawOnly;
            return act;
          }
          if (ctx.keypadRelative && std::fabs(val) > 50.0f) {
            ctx.toastText = "MAX REL STEP 50mm";
            ctx.toastOk = false;
            ctx.toastUntilMs = nowMs + 1600;
            act.type = UiActionType::RedrawOnly;
            return act;
          }
          if (ctx.keypadRelative && std::fabs(val) < 0.0005f) {
            ctx.keypadOpen = false;
            act.type = UiActionType::RedrawOnly;
            return act;
          }
          ctx.keypadOpen = false;
          ctx.lastManualJogMs = nowMs;
          act.type = ctx.keypadRelative ? UiActionType::JogMove : UiActionType::GotoMove;
          act.hasX = (ctx.keypadAxis == 0);
          act.hasY = (ctx.keypadAxis == 1);
          act.hasZ = (ctx.keypadAxis == 2);
          act.valX = act.hasX ? val : 0.0f;
          act.valY = act.hasY ? val : 0.0f;
          act.valZ = act.hasZ ? val : 0.0f;
          act.feedMmMin = (ctx.keypadAxis == 2) ? 600.0f : 1500.0f;
          act.continuousPulse = false;
          return act;
        }
        // Digit or decimal point
        if (std::strcmp(k, ".") == 0) {
          if (ctx.keypadText.indexOf('.') < 0 && ctx.keypadText.length() < 9) {
            if (ctx.keypadText.isEmpty() || ctx.keypadText == "-") {
              ctx.keypadText += "0.";
            } else {
              ctx.keypadText += ".";
            }
          }
        } else if (ctx.keypadText.length() < 9) {
          if (ctx.keypadText == "0") {
            ctx.keypadText = k;
          } else if (ctx.keypadText == "-0") {
            ctx.keypadText = String("-") + k;
          } else {
            ctx.keypadText += k;
          }
        }
        act.type = UiActionType::RedrawOnly;
        return act;
      }
      return act;
    }

    if (!ctx.jogMode && ctx.quickMoveOpen) {
      const auto modalR = z1_layout::scaleRect(kQuickMoveModal, w, h);
      if (!modalR.contains(ev.x, ev.y, 0) ||
          z1_layout::scaleRect(kQuickMoveCloseBtn, w, h).contains(ev.x, ev.y, 6) ||
          z1_layout::scaleRect(kQuickMoveCancelBtn, w, h).contains(ev.x, ev.y, 4)) {
        ctx.quickMoveOpen = false;
        act.type = UiActionType::RedrawOnly;
        return act;
      }
      for (int i = 0; i < 4; ++i) {
        if (z1_layout::scaleRect(quickMoveBtnRect(i), w, h).contains(ev.x, ev.y, 4)) {
          ctx.quickMoveOpen = false;
          if (!isCncIdleForJog(st, ctx, nowMs)) {
            ctx.toastText = "IDLE OR HOLD TO MOVE";
            ctx.toastOk = false;
            ctx.toastUntilMs = nowMs + 1600;
            act.type = UiActionType::RedrawOnly;
            return act;
          }
          ctx.lastManualJogMs = nowMs;
          act.type = UiActionType::QuickMove;
          act.quickMoveTarget = kQuickMovePresets[i].target;
          act.quickMoveLabel = kQuickMovePresets[i].label;
          return act;
        }
      }
      return act;
    }

    if (ctx.jogMode) {
      // Back to Job Control Mode
      if (z1_layout::scaleRect(kJogBackBtn, w, h).contains(ev.x, ev.y, 4)) {
        ctx.jogMode = false;
        ctx.keypadOpen = false;
        act.type = UiActionType::RedrawOnly;
        return act;
      }
      // Unlock ($X) Alarm Clear
      if (z1_layout::scaleRect(kJogUnlockBtn, w, h).contains(ev.x, ev.y, 4)) {
        ctx.activeBtnId = "unlock";
        ctx.activeBtnUntilMs = nowMs + 260;
        act.type = UiActionType::MachineAction;
        act.buttonId = "unlock";
        act.apiAction = "unlock";
        return act;
      }
      // Tap X / Y / Z axis card to open Numeric Keypad
      for (uint8_t a = 0; a < 3; ++a) {
        if (z1_layout::scaleRect(kJogAxisCards[a], w, h).contains(ev.x, ev.y, 2)) {
          ctx.keypadOpen = true;
          ctx.keypadAxis = a;
          ctx.keypadText = "";
          act.type = UiActionType::RedrawOnly;
          return act;
        }
      }
      // Step selector (0.1 / 1 / 10 mm)
      for (uint8_t i = 0; i < 3; ++i) {
        if (z1_layout::scaleRect(kJogStepBtns[i], w, h).contains(ev.x, ev.y, 4)) {
          ctx.jogStepIdx = i;
          act.type = UiActionType::RedrawOnly;
          return act;
        }
      }

      // Embedded cardinal step buttons (X±, Y±, Z±)
      const float step = kJogStepValues[(ctx.jogStepIdx < 3) ? ctx.jogStepIdx : 1];
      auto tryStepBtn = [&](z1_layout::Rect logical, const char* id, bool hx, float vx, bool hy, float vy, bool hz, float vz, float feed) -> bool {
        if (!z1_layout::scaleRect(logical, w, h).contains(ev.x, ev.y, 4)) return false;
        if (!isCncIdleForJog(st, ctx, nowMs)) {
          ctx.toastText = "CNC MUST BE IDLE";
          ctx.toastOk = false;
          ctx.toastUntilMs = nowMs + 1600;
          act.type = UiActionType::RedrawOnly;
          return true;
        }
        ctx.lastManualJogMs = nowMs;
        ctx.activeBtnId = id;
        ctx.activeBtnUntilMs = nowMs + 200;
        act.type = UiActionType::JogMove;
        act.buttonId = id;
        act.hasX = hx;
        act.valX = vx;
        act.hasY = hy;
        act.valY = vy;
        act.hasZ = hz;
        act.valZ = vz;
        act.feedMmMin = feed;
        act.continuousPulse = false;
        return true;
      };
      if (tryStepBtn(kJogYPlusBtn, "jog_yp", false, 0.0f, true, step, false, 0.0f, 1500.0f)) return act;
      if (tryStepBtn(kJogYMinusBtn, "jog_ym", false, 0.0f, true, -step, false, 0.0f, 1500.0f)) return act;
      if (tryStepBtn(kJogXMinusBtn, "jog_xm", true, -step, false, 0.0f, false, 0.0f, 1500.0f)) return act;
      if (tryStepBtn(kJogXPlusBtn, "jog_xp", true, step, false, 0.0f, false, 0.0f, 1500.0f)) return act;
      if (tryStepBtn(kJogZPlusBtn, "jog_zp", false, 0.0f, false, 0.0f, true, step, 600.0f)) return act;
      if (tryStepBtn(kJogZMinusBtn, "jog_zm", false, 0.0f, false, 0.0f, true, -step, 600.0f)) return act;

      return act;
    }

    // Top-level Control tab Quick Move button (2-tap safety: Quick Move -> destination)
    if (z1_layout::scaleRect(kCtrlQuickMoveBtn, w, h).contains(ev.x, ev.y, 4)) {
      if (!isCncIdleForJog(st, ctx, nowMs)) {
        ctx.toastText = "IDLE OR HOLD TO MOVE";
        ctx.toastOk = false;
        ctx.toastUntilMs = nowMs + 1600;
      } else {
        ctx.abortArmed = false;
        ctx.abortHoldPct = 0;
        ctx.quickMoveOpen = true;
      }
      act.type = UiActionType::RedrawOnly;
      return act;
    }
    if (z1_layout::scaleRect(kCtrlPauseAfterOpBtn, w, h).contains(ev.x, ev.y, 4)) {
      ctx.abortArmed = false;
      if (!st.spCurOk && !st.spCur) {
        ctx.toastText = "Pause After Op unavailable";
        ctx.toastOk = false;
        ctx.toastUntilMs = nowMs + 1800;
        act.type = UiActionType::RedrawOnly;
        return act;
      }
      ctx.activeBtnId = "pause_after_op";
      ctx.activeBtnUntilMs = nowMs + 260;
      act.type = UiActionType::MachineAction;
      act.buttonId = "pause_after_op";
      act.apiAction = "toggle_pause_after_current";
      return act;
    }

    const auto* btn = z1_layout::hitTestControlButton(ev.x, ev.y, w, h, 4);
    if (btn != nullptr) {
      if (btn->actionId == z1_layout::ControlActionId::JogMode) {
        ctx.jogMode = true;
        ctx.keypadOpen = false;
        ctx.quickMoveOpen = false;
        ctx.abortArmed = false;
        ctx.abortHoldPct = 0;
        act.type = UiActionType::RedrawOnly;
        return act;
      }
      if (btn->actionId == z1_layout::ControlActionId::Abort) {
        if (cfg.abortHoldMode) {
          // Hold-to-confirm is handled continuously in tickHoldGestures(); ignore brief tap
          if (!ctx.abortHoldFired) {
            ctx.toastText = "Hold ABORT for 1.5s to confirm";
            ctx.toastOk = false;
            ctx.toastUntilMs = nowMs + 1600;
            act.type = UiActionType::RedrawOnly;
          }
          ctx.abortHoldFired = false;
          ctx.abortHoldPct = 0;
          return act;
        }
        // Double-tap confirmation mode
        if (!ctx.abortArmed || nowMs >= ctx.abortArmedUntilMs) {
          ctx.abortArmed = true;
          ctx.abortArmedUntilMs = nowMs + kAbortArmWindowMs;
          act.type = UiActionType::RedrawOnly;
          return act;
        }
        ctx.abortArmed = false;
        ctx.activeBtnId = btn->id;
        ctx.activeBtnUntilMs = nowMs + 300;
        act.type = UiActionType::MachineAction;
        act.buttonId = btn->id;
        act.apiAction = "abort";
        return act;
      }

      ctx.abortArmed = false;
      ctx.activeBtnId = btn->id;
      ctx.activeBtnUntilMs = nowMs + 260;
      act.type = UiActionType::MachineAction;
      act.buttonId = btn->id;
      if (btn->actionId == z1_layout::ControlActionId::HoldResume) {
        const bool isPaused = isStatePaused(st);
        act.apiAction = isPaused ? "resume" : "suspend";
      } else {
        act.apiAction = btn->apiAction;
      }
      return act;
    }
    if (ctx.abortArmed) {
      ctx.abortArmed = false;
      act.type = UiActionType::RedrawOnly;
      return act;
    }
  }

  return act;
}

UiAction tickHoldGestures(const display_hw::TouchHoldState& hold,
                          int16_t w,
                          int16_t h,
                          const z1_client::MonitorState& st,
                          const config_store::AppConfig& cfg,
                          const web_config::PortalInfo& portal,
                          UiContext& ctx,
                          uint32_t nowMs,
                          bool& dirtyOut) {
  UiAction act;
  dirtyOut = false;

  // 1. Live 3-Zone XY Joystick & Z-Axis Lever tracking inside Jog Mode
  if (!portal.active && !ctx.settingsOpen && ctx.activeTab == 6 && ctx.jogMode && !ctx.keypadOpen && !ctx.quickMoveOpen) {
    if (!hold.down) {
      if (ctx.xyJoyActive || ctx.zLeverActive) {
        ctx.xyJoyActive = false;
        ctx.xyJoyDx = 0;
        ctx.xyJoyDy = 0;
        ctx.xyJoyZone = 0;
        ctx.zLeverActive = false;
        ctx.zLeverDy = 0;
        ctx.zLeverZone = 0;
        dirtyOut = true;
      }
      return act;
    }

    const int16_t jCx = z1_layout::scaleX(kJogXyCx, w);
    const int16_t jCy = z1_layout::scaleY(kJogXyCy, h);
    const int16_t r0 = z1_layout::scaleX(kJogXyR0, w);
    const int16_t r1 = z1_layout::scaleX(kJogXyR1, w);
    const int16_t r2 = z1_layout::scaleX(kJogXyR2, w);
    const int16_t r3 = z1_layout::scaleX(kJogXyR3, w);

    const float rawDx = static_cast<float>(hold.x - jCx);
    const float rawDy = static_cast<float>(hold.y - jCy);
    const float dist = std::sqrt(rawDx * rawDx + rawDy * rawDy);

    const auto zTrk = z1_layout::scaleRect(kJogZTrack, w, h);
    const bool onStepBtn =
        z1_layout::scaleRect(kJogYPlusBtn, w, h).contains(hold.x, hold.y, 2) ||
        z1_layout::scaleRect(kJogYMinusBtn, w, h).contains(hold.x, hold.y, 2) ||
        z1_layout::scaleRect(kJogXMinusBtn, w, h).contains(hold.x, hold.y, 2) ||
        z1_layout::scaleRect(kJogXPlusBtn, w, h).contains(hold.x, hold.y, 2) ||
        z1_layout::scaleRect(kJogZPlusBtn, w, h).contains(hold.x, hold.y, 2) ||
        z1_layout::scaleRect(kJogZMinusBtn, w, h).contains(hold.x, hold.y, 2);

    if (ctx.xyJoyActive || (!ctx.zLeverActive && !onStepBtn && dist <= static_cast<float>(r3))) {
      ctx.xyJoyActive = true;
      float clampedDx = rawDx;
      float clampedDy = rawDy;
      if (dist > static_cast<float>(r3) && dist > 0.1f) {
        const float sc = static_cast<float>(r3) / dist;
        clampedDx *= sc;
        clampedDy *= sc;
      }
      const int16_t newDx = static_cast<int16_t>(std::lround(clampedDx));
      const int16_t newDy = static_cast<int16_t>(std::lround(clampedDy));
      uint8_t newZone = 0;
      if (dist >= static_cast<float>(r2)) {
        newZone = 3;
      } else if (dist >= static_cast<float>(r1)) {
        newZone = 2;
      } else if (dist >= static_cast<float>(r0)) {
        newZone = 1;
      }
      if (std::abs(newDx - ctx.xyJoyDx) >= 3 || std::abs(newDy - ctx.xyJoyDy) >= 3 || newZone != ctx.xyJoyZone) {
        ctx.xyJoyDx = newDx;
        ctx.xyJoyDy = newDy;
        ctx.xyJoyZone = newZone;
        dirtyOut = true;
      }
      if (newZone > 0 && (nowMs - ctx.lastJoyPulseMs >= kJoyPulseIntervalMs)) {
        ctx.lastJoyPulseMs = nowMs;
        if (!isCncIdleForJog(st, ctx, nowMs)) {
          ctx.toastText = "CNC MUST BE IDLE";
          ctx.toastOk = false;
          ctx.toastUntilMs = nowMs + 1200;
          dirtyOut = true;
          return act;
        }
        ctx.lastManualJogMs = nowMs;
        float ux = (dist > 0.1f) ? (rawDx / dist) : 0.0f;
        float uy = (dist > 0.1f) ? (rawDy / dist) : 0.0f; // Screen UP -> -Y (back of Z1), Screen DOWN -> +Y (front)
        // Snap within ~18 deg of cardinal axes for clean pure-X / pure-Y jogs
        if (std::fabs(uy) < 0.31f) {
          uy = 0.0f;
          ux = (ux >= 0.0f) ? 1.0f : -1.0f;
        } else if (std::fabs(ux) < 0.31f) {
          ux = 0.0f;
          uy = (uy >= 0.0f) ? 1.0f : -1.0f;
        }
        const float pulseMm = (newZone == 1) ? 0.25f : ((newZone == 2) ? 1.5f : 4.0f);
        const float feed = (newZone == 1) ? 150.0f : ((newZone == 2) ? 600.0f : 1500.0f);
        act.type = UiActionType::JogMove;
        act.hasX = (std::fabs(ux) > 0.01f);
        act.hasY = (std::fabs(uy) > 0.01f);
        act.valX = ux * pulseMm;
        act.valY = uy * pulseMm;
        act.feedMmMin = feed;
        act.continuousPulse = true;
        return act;
      }
      return act;
    }

    if (ctx.zLeverActive || (!onStepBtn && zTrk.contains(hold.x, hold.y, 4))) {
      ctx.zLeverActive = true;
      const int16_t zCy = zTrk.cy();
      const int16_t maxOff = static_cast<int16_t>(zTrk.height() / 2 - 16);
      int16_t dy = static_cast<int16_t>(hold.y - zCy);
      if (dy < -maxOff) dy = -maxOff;
      if (dy > maxOff) dy = maxOff;
      const int16_t absDy = dy < 0 ? static_cast<int16_t>(-dy) : dy;
      const int16_t dzDead = static_cast<int16_t>((maxOff * 16) / 100);
      const int16_t dzBand1 = static_cast<int16_t>((maxOff * 46) / 100);
      const int16_t dzBand2 = static_cast<int16_t>((maxOff * 74) / 100);
      uint8_t newZone = 0;
      if (absDy >= dzBand2) {
        newZone = 3;
      } else if (absDy >= dzBand1) {
        newZone = 2;
      } else if (absDy >= dzDead) {
        newZone = 1;
      }
      if (std::abs(dy - ctx.zLeverDy) >= 3 || newZone != ctx.zLeverZone) {
        ctx.zLeverDy = dy;
        ctx.zLeverZone = newZone;
        dirtyOut = true;
      }
      if (newZone > 0 && (nowMs - ctx.lastJoyPulseMs >= kJoyPulseIntervalMs)) {
        ctx.lastJoyPulseMs = nowMs;
        if (!isCncIdleForJog(st, ctx, nowMs)) {
          ctx.toastText = "CNC MUST BE IDLE";
          ctx.toastOk = false;
          ctx.toastUntilMs = nowMs + 1200;
          dirtyOut = true;
          return act;
        }
        ctx.lastManualJogMs = nowMs;
        const float pulseMm = (newZone == 1) ? 0.15f : ((newZone == 2) ? 0.75f : 2.50f);
        const float feed = (newZone == 1) ? 100.0f : ((newZone == 2) ? 350.0f : 800.0f);
        act.type = UiActionType::JogMove;
        act.hasZ = true;
        act.valZ = (dy < 0) ? pulseMm : -pulseMm; // Screen UP -> Z+
        act.feedMmMin = feed;
        act.continuousPulse = true;
        return act;
      }
      return act;
    }
    return act;
  }

  // Ensure joystick/lever visual state resets cleanly if user switched away from Jog Mode
  if (ctx.xyJoyActive || ctx.zLeverActive) {
    ctx.xyJoyActive = false;
    ctx.xyJoyDx = 0;
    ctx.xyJoyDy = 0;
    ctx.xyJoyZone = 0;
    ctx.zLeverActive = false;
    ctx.zLeverDy = 0;
    ctx.zLeverZone = 0;
    dirtyOut = true;
  }

  // 2. Expire double-tap ABORT arming countdown
  if (ctx.abortArmed) {
    if (nowMs >= ctx.abortArmedUntilMs) {
      ctx.abortArmed = false;
      dirtyOut = true;
    } else {
      static uint32_t lastCountdownSec = 0;
      const uint32_t sec = (ctx.abortArmedUntilMs - nowMs + 999) / 1000;
      if (sec != lastCountdownSec) {
        lastCountdownSec = sec;
        dirtyOut = true;
      }
    }
  }

  if (portal.active || ctx.settingsOpen || ctx.activeTab != 6 || ctx.jogMode || ctx.quickMoveOpen || !cfg.abortHoldMode) {
    if (ctx.abortHoldPct != 0) {
      ctx.abortHoldPct = 0;
      dirtyOut = true;
    }
    if (!hold.down) {
      ctx.abortHoldFired = false;
    }
    return act;
  }

  const auto abortRect = z1_layout::scaleRect(z1_layout::kControlAbortRect, w, h);
  if (hold.down && abortRect.contains(hold.x, hold.y, 6)) {
    if (ctx.abortHoldFired) {
      return act;
    }
    const uint32_t pct32 = (hold.heldMs * 100u) / kAbortHoldDurationMs;
    const uint8_t newPct = (pct32 >= 100u) ? 100u : static_cast<uint8_t>(pct32);
    if (newPct >= 100u) {
      ctx.abortHoldPct = 0;
      ctx.abortHoldFired = true;
      ctx.activeBtnId = "abort";
      ctx.activeBtnUntilMs = nowMs + 350;
      act.type = UiActionType::MachineAction;
      act.buttonId = "abort";
      act.apiAction = "abort";
      dirtyOut = true;
      return act;
    }
    if (newPct == 0 ? (ctx.abortHoldPct != 0) : (newPct >= ctx.abortHoldPct + 5 || ctx.abortHoldPct == 0)) {
      ctx.abortHoldPct = (newPct == 0) ? 1 : newPct;
      dirtyOut = true;
    }
  } else {
    if (ctx.abortHoldPct != 0) {
      ctx.abortHoldPct = 0;
      dirtyOut = true;
    }
    if (!hold.down) {
      ctx.abortHoldFired = false;
    }
  }

  return act;
}

} // namespace touch_ui
