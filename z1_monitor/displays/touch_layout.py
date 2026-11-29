from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ..core.service import MonitorService

BASE_WIDTH: int = 800
BASE_HEIGHT: int = 480

_NO_CACHE_HEADERS: Dict[str, str] = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
}

DEFAULT_CPP_HEADER_PATH: Path = (
    Path(__file__).resolve().parents[2] / "devices" / "shared" / "z1_touch_layout.h"
)


def scale_x(x: int, width: int) -> int:
    """Proportionally scale an X coordinate from `BASE_WIDTH` (800) to `width`."""
    if width == BASE_WIDTH:
        return int(x)
    num = int(x) * int(width)
    if num >= 0:
        return (num + (BASE_WIDTH // 2)) // BASE_WIDTH
    return -((-num + (BASE_WIDTH // 2)) // BASE_WIDTH)


def scale_y(y: int, height: int) -> int:
    """Proportionally scale a Y coordinate from `BASE_HEIGHT` (480) to `height`."""
    if height == BASE_HEIGHT:
        return int(y)
    num = int(y) * int(height)
    if num >= 0:
        return (num + (BASE_HEIGHT // 2)) // BASE_HEIGHT
    return -((-num + (BASE_HEIGHT // 2)) // BASE_HEIGHT)


def compute_font_scale(width: int, height: int) -> float:
    """Return uniform font scale factor relative to 800x480, clamped >= 0.5."""
    return max(0.5, min(float(width) / float(BASE_WIDTH), float(height) / float(BASE_HEIGHT)))


@dataclass(frozen=True)
class Rect:
    """Half-open pixel rectangle `[x0..x1) x [y0..y1)`."""

    x0: int
    y0: int
    x1: int
    y1: int

    def as_tuple(self) -> Tuple[int, int, int, int]:
        return (self.x0, self.y0, self.x1, self.y1)

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def cx(self) -> int:
        return (self.x0 + self.x1) // 2

    @property
    def cy(self) -> int:
        return (self.y0 + self.y1) // 2

    def contains(self, x: int, y: int, pad: int = 0) -> bool:
        return (
            x >= (self.x0 - pad)
            and x < (self.x1 + pad)
            and y >= (self.y0 - pad)
            and y < (self.y1 + pad)
        )

    def scale(self, w: int, h: int) -> Rect:
        if w == BASE_WIDTH and h == BASE_HEIGHT:
            return self
        return Rect(
            x0=scale_x(self.x0, w),
            y0=scale_y(self.y0, h),
            x1=scale_x(self.x1, w),
            y1=scale_y(self.y1, h),
        )

    def to_dict(self) -> Dict[str, int]:
        return {
            "x0": self.x0,
            "y0": self.y0,
            "x1": self.x1,
            "y1": self.y1,
            "w": self.width,
            "h": self.height,
        }


@dataclass(frozen=True)
class TabSpec:
    index: int
    id: str
    label: str
    x0: int
    x1: int


@dataclass(frozen=True)
class ControlButtonSpec:
    id: str
    label: str
    sublabel: str
    action: str
    rect: Rect
    row: int
    col: int


# =============================================================================
# Canonical 800x480 Touch Display Geometry (Single Source of Truth)
# =============================================================================

HEADER_RECT: Rect = Rect(0, 0, 800, 44)
HEADER_OFFLINE_RECT: Rect = Rect(8, 6, 166, 38)
HEADER_GRIP_RECT: Rect = Rect(388, 40, 412, 42)
HEADER_BATTERY_RECT: Rect = Rect(706, 4, 794, 40)

TAB_BAR_RECT: Rect = Rect(0, 436, 800, 480)
CONTENT_RECT: Rect = Rect(0, 44, 800, 436)

PREVIEW_CROSSHAIR_RECT: Rect = Rect(616, 56, 784, 102)

CAMERA_VIEWPORT_RECT: Rect = Rect(16, 54, 592, 426)
CAMERA_ZOOM_RECT: Rect = Rect(604, 56, 784, 114)
CAMERA_GLARE_RECT: Rect = Rect(604, 126, 784, 184)
CAMERA_MODE_RECT: Rect = Rect(604, 196, 784, 254)
CAMERA_REFRESH_RECT: Rect = Rect(604, 266, 784, 324)
CAMERA_BUTTON_RECTS: Tuple[Rect, ...] = (
    CAMERA_ZOOM_RECT,
    CAMERA_GLARE_RECT,
    CAMERA_MODE_RECT,
    CAMERA_REFRESH_RECT,
)

CONTROL_LEFT_PANEL_RECT: Rect = Rect(18, 56, 392, 424)
CONTROL_RIGHT_PANEL_RECT: Rect = Rect(408, 56, 782, 424)
CONTROL_RESERVED_TOP_RIGHT_RECT: Rect = Rect(599, 98, 772, 162)
CONTROL_RESERVED_BOTTOM_RECT: Rect = Rect(418, 326, 772, 414)

CONTROL_HOLD_RECT: Rect = Rect(418, 98, 591, 162)
CONTROL_ABORT_RECT: Rect = Rect(599, 98, 772, 162)
CONTROL_FEED_DEC_RECT: Rect = Rect(418, 174, 486, 238)
CONTROL_FEED_RESET_RECT: Rect = Rect(494, 174, 696, 238)
CONTROL_FEED_INC_RECT: Rect = Rect(704, 174, 772, 238)
CONTROL_SPEED_DEC_RECT: Rect = Rect(418, 250, 486, 314)
CONTROL_SPEED_RESET_RECT: Rect = Rect(494, 250, 696, 314)
CONTROL_SPEED_INC_RECT: Rect = Rect(704, 250, 772, 314)
CONTROL_JOG_RECT: Rect = Rect(418, 326, 591, 390)
CONTROL_UNLOCK_RECT: Rect = Rect(599, 326, 772, 390)
CONTROL_RESERVED_BOTTOM_RIGHT_RECT: Rect = CONTROL_UNLOCK_RECT

TAB_SPECS: Tuple[TabSpec, ...] = (
    TabSpec(index=0, id="overview", label="OVERVIEW", x0=0, x1=114),
    TabSpec(index=1, id="clock", label="CLOCK", x0=114, x1=228),
    TabSpec(index=2, id="tools", label="TOOLS", x0=228, x1=342),
    TabSpec(index=3, id="ops", label="OPS", x0=342, x1=457),
    TabSpec(index=4, id="preview", label="PREVIEW", x0=457, x1=571),
    TabSpec(index=5, id="camera", label="CAMERA", x0=571, x1=685),
    TabSpec(index=6, id="control", label="CONTROL", x0=685, x1=800),
)

TAB_IDS: Tuple[str, ...] = tuple(t.id for t in TAB_SPECS)
TAB_LABELS: Tuple[str, ...] = tuple(t.label for t in TAB_SPECS)
TAB_X: Tuple[int, ...] = tuple(t.x0 for t in TAB_SPECS) + (TAB_SPECS[-1].x1,)

CONTROL_BUTTON_SPECS: Tuple[ControlButtonSpec, ...] = (
    ControlButtonSpec(
        id="hold",
        label="HOLD / RESUME",
        sublabel="FEED HOLD",
        action="hold",
        rect=CONTROL_HOLD_RECT,
        row=0,
        col=0,
    ),
    ControlButtonSpec(
        id="abort",
        label="ABORT",
        sublabel="STOP JOB",
        action="abort",
        rect=CONTROL_ABORT_RECT,
        row=0,
        col=1,
    ),
    ControlButtonSpec(
        id="feed_down",
        label="-10%",
        sublabel="",
        action="feed_down",
        rect=CONTROL_FEED_DEC_RECT,
        row=1,
        col=0,
    ),
    ControlButtonSpec(
        id="feed_reset",
        label="FEED",
        sublabel="RESET 100%",
        action="feed_reset",
        rect=CONTROL_FEED_RESET_RECT,
        row=1,
        col=1,
    ),
    ControlButtonSpec(
        id="feed_up",
        label="+10%",
        sublabel="",
        action="feed_up",
        rect=CONTROL_FEED_INC_RECT,
        row=1,
        col=2,
    ),
    ControlButtonSpec(
        id="speed_down",
        label="-10%",
        sublabel="",
        action="spindle_down",
        rect=CONTROL_SPEED_DEC_RECT,
        row=2,
        col=0,
    ),
    ControlButtonSpec(
        id="speed_reset",
        label="SPEED",
        sublabel="RESET 100%",
        action="spindle_reset",
        rect=CONTROL_SPEED_RESET_RECT,
        row=2,
        col=1,
    ),
    ControlButtonSpec(
        id="speed_up",
        label="+10%",
        sublabel="",
        action="spindle_up",
        rect=CONTROL_SPEED_INC_RECT,
        row=2,
        col=2,
    ),
    ControlButtonSpec(
        id="jog_mode",
        label="JOG / MOVE",
        sublabel="AXIS CONTROL",
        action="jog_mode",
        rect=CONTROL_JOG_RECT,
        row=3,
        col=0,
    ),
    ControlButtonSpec(
        id="unlock",
        label="UNLOCK",
        sublabel="CLEAR ALARM",
        action="unlock",
        rect=CONTROL_UNLOCK_RECT,
        row=3,
        col=1,
    ),
)

CONTROL_BUTTON_RECTS: Tuple[Rect, ...] = tuple(b.rect for b in CONTROL_BUTTON_SPECS)

_CPP_ACTION_ENUM_BY_ID: Dict[str, str] = {
    "hold": "ControlActionId::HoldResume",
    "abort": "ControlActionId::Abort",
    "feed_down": "ControlActionId::FeedDown",
    "feed_reset": "ControlActionId::FeedReset",
    "feed_up": "ControlActionId::FeedUp",
    "speed_down": "ControlActionId::SpeedDown",
    "speed_reset": "ControlActionId::SpeedReset",
    "speed_up": "ControlActionId::SpeedUp",
    "jog_mode": "ControlActionId::JogMode",
    "unlock": "ControlActionId::Unlock",
}


def build_touch_layout_payload(width: int = BASE_WIDTH, height: int = BASE_HEIGHT) -> Dict[str, Any]:
    """Build resolution-scaled JSON layout payload for companion touch displays."""
    w = int(width)
    h = int(height)
    scaled_tab_bar = TAB_BAR_RECT.scale(w, h)
    tabs_payload: List[Dict[str, Any]] = []
    for tab in TAB_SPECS:
        sx0 = scale_x(tab.x0, w)
        sx1 = scale_x(tab.x1, w)
        tab_rect = Rect(sx0, scaled_tab_bar.y0, sx1, scaled_tab_bar.y1)
        tabs_payload.append(
            {
                "index": tab.index,
                "id": tab.id,
                "label": tab.label,
                "x0": sx0,
                "x1": sx1,
                "rect": tab_rect.to_dict(),
            }
        )

    buttons_payload: List[Dict[str, Any]] = []
    for btn in CONTROL_BUTTON_SPECS:
        buttons_payload.append(
            {
                "id": btn.id,
                "label": btn.label,
                "sublabel": btn.sublabel,
                "action": btn.action,
                "row": btn.row,
                "col": btn.col,
                "rect": btn.rect.scale(w, h).to_dict(),
            }
        )

    return {
        "base_width": BASE_WIDTH,
        "base_height": BASE_HEIGHT,
        "width": w,
        "height": h,
        "font_scale": round(compute_font_scale(w, h), 4),
        "rects": {
            "header": HEADER_RECT.scale(w, h).to_dict(),
            "header_offline": HEADER_OFFLINE_RECT.scale(w, h).to_dict(),
            "header_grip": HEADER_GRIP_RECT.scale(w, h).to_dict(),
            "header_battery": HEADER_BATTERY_RECT.scale(w, h).to_dict(),
            "tab_bar": scaled_tab_bar.to_dict(),
            "content": CONTENT_RECT.scale(w, h).to_dict(),
            "preview_crosshair": PREVIEW_CROSSHAIR_RECT.scale(w, h).to_dict(),
            "camera_viewport": CAMERA_VIEWPORT_RECT.scale(w, h).to_dict(),
            "camera_zoom": CAMERA_ZOOM_RECT.scale(w, h).to_dict(),
            "camera_glare": CAMERA_GLARE_RECT.scale(w, h).to_dict(),
            "camera_mode": CAMERA_MODE_RECT.scale(w, h).to_dict(),
            "camera_refresh": CAMERA_REFRESH_RECT.scale(w, h).to_dict(),
            "control_left_panel": CONTROL_LEFT_PANEL_RECT.scale(w, h).to_dict(),
            "control_right_panel": CONTROL_RIGHT_PANEL_RECT.scale(w, h).to_dict(),
            "control_reserved_top_right": CONTROL_RESERVED_TOP_RIGHT_RECT.scale(w, h).to_dict(),
            "control_reserved_bottom": CONTROL_RESERVED_BOTTOM_RECT.scale(w, h).to_dict(),
        },
        "tab_x": [scale_x(x, w) for x in TAB_X],
        "tabs": tabs_payload,
        "control_buttons": buttons_payload,
    }


def create_touch_layout_router(service: Optional[MonitorService] = None) -> APIRouter:
    """Create sub-router exposing resolution-scaled touch layout JSON."""
    _ = service
    router = APIRouter()

    @router.get("/api/monitor/touch-layout")
    def get_touch_layout(
        w: int = Query(default=BASE_WIDTH, ge=160, le=4096),
        h: int = Query(default=BASE_HEIGHT, ge=120, le=4096),
    ) -> JSONResponse:
        return JSONResponse(
            content=build_touch_layout_payload(width=w, height=h),
            headers=_NO_CACHE_HEADERS,
        )

    return router


def _cpp_rect(r: Rect) -> str:
    return f"{{{r.x0}, {r.y0}, {r.x1}, {r.y1}}}"


def _cpp_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def generate_cpp_layout_header() -> str:
    """Deterministically generate pure C++17 header `devices/shared/z1_touch_layout.h`."""
    tab_rows = "\n".join(
        f"    {{{t.index}, {_cpp_str(t.id)}, {_cpp_str(t.label)}, {t.x0}, {t.x1}}},"
        for t in TAB_SPECS
    )
    tab_x_csv = ", ".join(str(x) for x in TAB_X)

    btn_rows = "\n".join(
        (
            f"    {{{_cpp_str(b.id)}, {_cpp_str(b.label)}, {_cpp_str(b.sublabel)}, "
            f"{_cpp_str(b.action)}, {_CPP_ACTION_ENUM_BY_ID[b.id]}, "
            f"{_cpp_rect(b.rect)}, {b.row}, {b.col}}},"
        )
        for b in CONTROL_BUTTON_SPECS
    )

    return (
        "// AUTO-GENERATED FILE - DO NOT EDIT BY HAND.\n"
        "// Source of truth: z1_monitor/displays/touch_layout.py\n"
        "// Regenerate via:  python -m z1_monitor.displays.touch_layout --write\n"
        "#pragma once\n"
        "\n"
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "\n"
        "namespace z1_layout {\n"
        "\n"
        f"constexpr int16_t kBaseWidth = {BASE_WIDTH};\n"
        f"constexpr int16_t kBaseHeight = {BASE_HEIGHT};\n"
        "\n"
        "struct Rect {\n"
        "  int16_t x0;\n"
        "  int16_t y0;\n"
        "  int16_t x1;\n"
        "  int16_t y1;\n"
        "\n"
        "  constexpr int16_t width() const { return static_cast<int16_t>(x1 - x0); }\n"
        "  constexpr int16_t height() const { return static_cast<int16_t>(y1 - y0); }\n"
        "  constexpr int16_t cx() const { return static_cast<int16_t>((x0 + x1) / 2); }\n"
        "  constexpr int16_t cy() const { return static_cast<int16_t>((y0 + y1) / 2); }\n"
        "  constexpr bool contains(int16_t x, int16_t y, int16_t pad = 0) const {\n"
        "    return x >= static_cast<int16_t>(x0 - pad) &&\n"
        "           x < static_cast<int16_t>(x1 + pad) &&\n"
        "           y >= static_cast<int16_t>(y0 - pad) &&\n"
        "           y < static_cast<int16_t>(y1 + pad);\n"
        "  }\n"
        "};\n"
        "\n"
        "constexpr int16_t scaleX(int16_t x, int16_t w) {\n"
        "  if (w == kBaseWidth) {\n"
        "    return x;\n"
        "  }\n"
        "  const int32_t num = static_cast<int32_t>(x) * static_cast<int32_t>(w);\n"
        "  if (num >= 0) {\n"
        "    return static_cast<int16_t>((num + (kBaseWidth / 2)) / kBaseWidth);\n"
        "  }\n"
        "  return static_cast<int16_t>(-((-num + (kBaseWidth / 2)) / kBaseWidth));\n"
        "}\n"
        "\n"
        "constexpr int16_t scaleY(int16_t y, int16_t h) {\n"
        "  if (h == kBaseHeight) {\n"
        "    return y;\n"
        "  }\n"
        "  const int32_t num = static_cast<int32_t>(y) * static_cast<int32_t>(h);\n"
        "  if (num >= 0) {\n"
        "    return static_cast<int16_t>((num + (kBaseHeight / 2)) / kBaseHeight);\n"
        "  }\n"
        "  return static_cast<int16_t>(-((-num + (kBaseHeight / 2)) / kBaseHeight));\n"
        "}\n"
        "\n"
        "constexpr Rect scaleRect(Rect r, int16_t w, int16_t h) {\n"
        "  if (w == kBaseWidth && h == kBaseHeight) {\n"
        "    return r;\n"
        "  }\n"
        "  return Rect{\n"
        "      scaleX(r.x0, w),\n"
        "      scaleY(r.y0, h),\n"
        "      scaleX(r.x1, w),\n"
        "      scaleY(r.y1, h),\n"
        "  };\n"
        "}\n"
        "\n"
        "constexpr int16_t scaleFontPx(int16_t basePx, int16_t w, int16_t h) {\n"
        "  if (basePx <= 0) {\n"
        "    return 0;\n"
        "  }\n"
        "  if (w == kBaseWidth && h == kBaseHeight) {\n"
        "    return basePx;\n"
        "  }\n"
        "  const int32_t lhs = static_cast<int32_t>(w) * static_cast<int32_t>(kBaseHeight);\n"
        "  const int32_t rhs = static_cast<int32_t>(h) * static_cast<int32_t>(kBaseWidth);\n"
        "  const int32_t scaled =\n"
        "      (lhs <= rhs)\n"
        "          ? ((static_cast<int32_t>(basePx) * static_cast<int32_t>(w) + (kBaseWidth / 2)) / kBaseWidth)\n"
        "          : ((static_cast<int32_t>(basePx) * static_cast<int32_t>(h) + (kBaseHeight / 2)) / kBaseHeight);\n"
        "  const int32_t minPx = (static_cast<int32_t>(basePx) + 1) / 2;\n"
        "  const int32_t clamped = (scaled < minPx) ? minPx : scaled;\n"
        "  return static_cast<int16_t>(clamped < 1 ? 1 : clamped);\n"
        "}\n"
        "\n"
        "enum class ControlActionId : uint8_t {\n"
        "  HoldResume = 0,\n"
        "  FeedDown = 1,\n"
        "  FeedReset = 2,\n"
        "  FeedUp = 3,\n"
        "  SpeedDown = 4,\n"
        "  SpeedReset = 5,\n"
        "  SpeedUp = 6,\n"
        "  Abort = 7,\n"
        "  JogMode = 8,\n"
        "  Unlock = 9,\n"
        "};\n"
        "\n"
        "struct TabDef {\n"
        "  uint8_t index;\n"
        "  const char* id;\n"
        "  const char* label;\n"
        "  int16_t x0;\n"
        "  int16_t x1;\n"
        "};\n"
        "\n"
        "struct ControlButtonDef {\n"
        "  const char* id;\n"
        "  const char* label;\n"
        "  const char* sublabel;\n"
        "  const char* apiAction;\n"
        "  ControlActionId actionId;\n"
        "  Rect rect;\n"
        "  uint8_t row;\n"
        "  uint8_t col;\n"
        "};\n"
        "\n"
        f"constexpr Rect kHeaderRect = {_cpp_rect(HEADER_RECT)};\n"
        f"constexpr Rect kHeaderOfflineRect = {_cpp_rect(HEADER_OFFLINE_RECT)};\n"
        f"constexpr Rect kHeaderGripRect = {_cpp_rect(HEADER_GRIP_RECT)};\n"
        f"constexpr Rect kHeaderBatteryRect = {_cpp_rect(HEADER_BATTERY_RECT)};\n"
        f"constexpr Rect kTabBarRect = {_cpp_rect(TAB_BAR_RECT)};\n"
        f"constexpr Rect kContentRect = {_cpp_rect(CONTENT_RECT)};\n"
        f"constexpr Rect kPreviewCrosshairRect = {_cpp_rect(PREVIEW_CROSSHAIR_RECT)};\n"
        f"constexpr Rect kCameraViewportRect = {_cpp_rect(CAMERA_VIEWPORT_RECT)};\n"
        f"constexpr Rect kCameraZoomRect = {_cpp_rect(CAMERA_ZOOM_RECT)};\n"
        f"constexpr Rect kCameraGlareRect = {_cpp_rect(CAMERA_GLARE_RECT)};\n"
        f"constexpr Rect kCameraModeRect = {_cpp_rect(CAMERA_MODE_RECT)};\n"
        f"constexpr Rect kCameraRefreshRect = {_cpp_rect(CAMERA_REFRESH_RECT)};\n"
        f"constexpr Rect kControlLeftPanelRect = {_cpp_rect(CONTROL_LEFT_PANEL_RECT)};\n"
        f"constexpr Rect kControlRightPanelRect = {_cpp_rect(CONTROL_RIGHT_PANEL_RECT)};\n"
        f"constexpr Rect kControlReservedTopRightRect = {_cpp_rect(CONTROL_RESERVED_TOP_RIGHT_RECT)};\n"
        f"constexpr Rect kControlReservedBottomRect = {_cpp_rect(CONTROL_RESERVED_BOTTOM_RECT)};\n"
        "\n"
        f"constexpr Rect kControlHoldRect = {_cpp_rect(CONTROL_HOLD_RECT)};\n"
        f"constexpr Rect kControlAbortRect = {_cpp_rect(CONTROL_ABORT_RECT)};\n"
        f"constexpr Rect kControlFeedDecRect = {_cpp_rect(CONTROL_FEED_DEC_RECT)};\n"
        f"constexpr Rect kControlFeedResetRect = {_cpp_rect(CONTROL_FEED_RESET_RECT)};\n"
        f"constexpr Rect kControlFeedIncRect = {_cpp_rect(CONTROL_FEED_INC_RECT)};\n"
        f"constexpr Rect kControlSpeedDecRect = {_cpp_rect(CONTROL_SPEED_DEC_RECT)};\n"
        f"constexpr Rect kControlSpeedResetRect = {_cpp_rect(CONTROL_SPEED_RESET_RECT)};\n"
        f"constexpr Rect kControlSpeedIncRect = {_cpp_rect(CONTROL_SPEED_INC_RECT)};\n"
        f"constexpr Rect kControlJogRect = {_cpp_rect(CONTROL_JOG_RECT)};\n"
        f"constexpr Rect kControlUnlockRect = {_cpp_rect(CONTROL_UNLOCK_RECT)};\n"
        f"constexpr Rect kControlReservedBottomRightRect = {_cpp_rect(CONTROL_RESERVED_BOTTOM_RIGHT_RECT)};\n"
        "\n"
        f"constexpr size_t kTabCount = {len(TAB_SPECS)};\n"
        "constexpr TabDef kTabs[kTabCount] = {\n"
        f"{tab_rows}\n"
        "};\n"
        f"constexpr int16_t kTabX[kTabCount + 1] = {{{tab_x_csv}}};\n"
        "\n"
        f"constexpr size_t kControlButtonCount = {len(CONTROL_BUTTON_SPECS)};\n"
        "constexpr ControlButtonDef kControlButtons[kControlButtonCount] = {\n"
        f"{btn_rows}\n"
        "};\n"
        "\n"
        "inline int tabIndexAt(int16_t x, int16_t y, int16_t w = kBaseWidth, int16_t h = kBaseHeight) {\n"
        "  const Rect tabBar = scaleRect(kTabBarRect, w, h);\n"
        "  if (!tabBar.contains(x, y)) {\n"
        "    return -1;\n"
        "  }\n"
        "  for (size_t i = 0; i < kTabCount; ++i) {\n"
        "    const int16_t sx0 = scaleX(kTabs[i].x0, w);\n"
        "    const int16_t sx1 = scaleX(kTabs[i].x1, w);\n"
        "    if (x >= sx0 && x < sx1) {\n"
        "      return static_cast<int>(kTabs[i].index);\n"
        "    }\n"
        "  }\n"
        "  return -1;\n"
        "}\n"
        "\n"
        "inline const ControlButtonDef* hitTestControlButton(\n"
        "    int16_t x,\n"
        "    int16_t y,\n"
        "    int16_t w = kBaseWidth,\n"
        "    int16_t h = kBaseHeight,\n"
        "    int16_t pad = 0) {\n"
        "  for (size_t i = 0; i < kControlButtonCount; ++i) {\n"
        "    const Rect r = scaleRect(kControlButtons[i].rect, w, h);\n"
        "    if (r.contains(x, y, pad)) {\n"
        "      return &kControlButtons[i];\n"
        "    }\n"
        "  }\n"
        "  return nullptr;\n"
        "}\n"
        "\n"
        "}  // namespace z1_layout\n"
    )


def write_cpp_layout_header(output_path: Path = DEFAULT_CPP_HEADER_PATH) -> Path:
    """Write the generated C++17 header with normalized LF newlines."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(generate_cpp_layout_header(), encoding="utf-8", newline="\n")
    return output_path


def _main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate C++17 touch display layout header from touch_layout.py."
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help=f"Write generated header to {DEFAULT_CPP_HEADER_PATH}",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_CPP_HEADER_PATH,
        help="Optional custom output path when used with --write.",
    )
    args = parser.parse_args(argv)
    if args.write:
        written = write_cpp_layout_header(args.output)
        print(f"Wrote {written}")
        return 0
    print(generate_cpp_layout_header(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
