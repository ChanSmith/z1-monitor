from __future__ import annotations

from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from z1_monitor.app import create_app
from z1_monitor.core.service import MonitorService
import z1_monitor.displays as displays_pkg
from z1_monitor.displays import touch_layout as tl
from z1_monitor.displays import xteink_eink as eink

REPO_ROOT = Path(__file__).resolve().parent.parent
CPP_HEADER_PATH = REPO_ROOT / "devices" / "shared" / "z1_touch_layout.h"


def test_cpp_header_matches_generator_byte_for_byte() -> None:
    """`devices/shared/z1_touch_layout.h` must match `generate_cpp_layout_header()` byte-for-byte."""
    assert CPP_HEADER_PATH.is_file(), f"Missing generated header: {CPP_HEADER_PATH}"
    expected = tl.generate_cpp_layout_header()
    actual = CPP_HEADER_PATH.read_text(encoding="utf-8")
    assert actual == expected
    # Deterministic: calling twice yields identical output with no timestamps
    assert tl.generate_cpp_layout_header() == expected
    # Pure C++17 header-only invariants (no Arduino/ESP-IDF deps, no raw M6 jargon)
    assert "#pragma once" in actual
    assert "#include <stdint.h>" in actual
    assert "#include <stddef.h>" in actual
    assert "Arduino.h" not in actual
    assert "M6" not in actual
    for symbol in (
        "namespace z1_layout",
        "kBaseWidth = 800",
        "kBaseHeight = 480",
        "scaleRect(",
        "scaleX(",
        "scaleY(",
        "scaleFontPx(",
        "enum class ControlActionId",
        "struct TabDef",
        "struct ControlButtonDef",
        "kHeaderRect",
        "kHeaderOfflineRect",
        "kHeaderGripRect",
        "kHeaderBatteryRect",
        "kTabBarRect",
        "kContentRect",
        "kPreviewCrosshairRect",
        "kCameraViewportRect",
        "kCameraZoomRect",
        "kCameraGlareRect",
        "kCameraModeRect",
        "kCameraRefreshRect",
        "kControlLeftPanelRect",
        "kControlRightPanelRect",
        "kControlHoldRect",
        "kControlAbortRect",
        "kControlFeedDecRect",
        "kControlFeedResetRect",
        "kControlFeedIncRect",
        "kControlSpeedDecRect",
        "kControlSpeedResetRect",
        "kControlSpeedIncRect",
        "kControlJogRect",
        "kControlUnlockRect",
        "kTabCount = 7",
        "kControlButtonCount = 10",
        "tabIndexAt(",
        "hitTestControlButton(",
    ):
        assert symbol in actual, f"Expected symbol {symbol!r} in generated header"


def test_xteink_eink_constants_match_touch_layout_100_percent() -> None:
    """`xteink_eink.py` must re-export exact geometry from `touch_layout.py`."""
    assert eink.EINK_WIDTH == tl.BASE_WIDTH == 800
    assert eink.EINK_HEIGHT == tl.BASE_HEIGHT == 480
    assert eink.VALID_EINK_VIEWS == tl.TAB_IDS == (
        "overview",
        "clock",
        "tools",
        "ops",
        "preview",
        "camera",
        "control",
    )
    assert eink.TAB_X == tl.TAB_X == (0, 114, 228, 342, 457, 571, 685, 800)
    assert eink.TAB_LABELS == tl.TAB_LABELS == (
        "OVERVIEW",
        "CLOCK",
        "TOOLS",
        "OPS",
        "PREVIEW",
        "CAMERA",
        "CONTROL",
    )

    assert eink.HEADER_OFFLINE_RECT == tl.HEADER_OFFLINE_RECT.as_tuple() == (8, 6, 166, 38)
    assert eink.HEADER_GRIP_RECT == tl.HEADER_GRIP_RECT.as_tuple() == (388, 40, 412, 42)
    assert eink.HEADER_BATTERY_RECT == tl.HEADER_BATTERY_RECT.as_tuple() == (706, 4, 794, 40)
    assert eink.PREVIEW_CROSSHAIR_RECT == tl.PREVIEW_CROSSHAIR_RECT.as_tuple() == (616, 56, 784, 102)
    assert eink.CAMERA_VIEWPORT_RECT == tl.CAMERA_VIEWPORT_RECT.as_tuple() == (16, 54, 592, 426)
    assert eink.CAMERA_ZOOM_RECT == tl.CAMERA_ZOOM_RECT.as_tuple() == (604, 56, 784, 114)
    assert eink.CAMERA_GLARE_RECT == tl.CAMERA_GLARE_RECT.as_tuple() == (604, 126, 784, 184)
    assert eink.CAMERA_MODE_RECT == tl.CAMERA_MODE_RECT.as_tuple() == (604, 196, 784, 254)
    assert eink.CAMERA_REFRESH_RECT == tl.CAMERA_REFRESH_RECT.as_tuple() == (604, 266, 784, 324)
    assert eink.CAMERA_BUTTON_RECTS == tuple(r.as_tuple() for r in tl.CAMERA_BUTTON_RECTS)
    assert eink.CONTROL_HOLD_RECT == tl.CONTROL_HOLD_RECT.as_tuple() == (418, 98, 591, 162)
    assert eink.CONTROL_ABORT_RECT == tl.CONTROL_ABORT_RECT.as_tuple() == (599, 98, 772, 162)
    assert eink.CONTROL_FEED_DEC_RECT == tl.CONTROL_FEED_DEC_RECT.as_tuple() == (418, 174, 486, 238)
    assert eink.CONTROL_FEED_RESET_RECT == tl.CONTROL_FEED_RESET_RECT.as_tuple() == (494, 174, 696, 238)
    assert eink.CONTROL_FEED_INC_RECT == tl.CONTROL_FEED_INC_RECT.as_tuple() == (704, 174, 772, 238)
    assert eink.CONTROL_SPEED_DEC_RECT == tl.CONTROL_SPEED_DEC_RECT.as_tuple() == (418, 250, 486, 314)
    assert eink.CONTROL_SPEED_RESET_RECT == tl.CONTROL_SPEED_RESET_RECT.as_tuple() == (494, 250, 696, 314)
    assert eink.CONTROL_SPEED_INC_RECT == tl.CONTROL_SPEED_INC_RECT.as_tuple() == (704, 250, 772, 314)
    assert eink.CONTROL_JOG_RECT == tl.CONTROL_JOG_RECT.as_tuple() == (418, 326, 591, 390)
    assert eink.CONTROL_UNLOCK_RECT == tl.CONTROL_UNLOCK_RECT.as_tuple() == (599, 326, 772, 390)
    assert eink.CONTROL_BUTTON_RECTS == tuple(r.as_tuple() for r in tl.CONTROL_BUTTON_RECTS)


def test_rect_and_layout_scaling_resolutions() -> None:
    """Verify exact identity at 800x480 and proportional contiguous scaling at 1024x600 & 1280x800."""
    # Identity at 800x480
    assert tl.HEADER_RECT.scale(800, 480) == tl.HEADER_RECT
    assert tl.CONTROL_HOLD_RECT.scale(800, 480) == tl.CONTROL_HOLD_RECT
    assert tl.compute_font_scale(800, 480) == pytest.approx(1.0)
    assert tl.compute_font_scale(200, 120) == pytest.approx(0.5)  # clamped >= 0.5

    # 1024x600 (1.28x X, 1.25x Y -> font_scale = 1.25)
    assert tl.compute_font_scale(1024, 600) == pytest.approx(1.25)
    h_1024 = tl.HEADER_RECT.scale(1024, 600)
    c_1024 = tl.CONTENT_RECT.scale(1024, 600)
    t_1024 = tl.TAB_BAR_RECT.scale(1024, 600)
    assert h_1024 == tl.Rect(0, 0, 1024, 55)
    assert c_1024 == tl.Rect(0, 55, 1024, 545)
    assert t_1024 == tl.Rect(0, 545, 1024, 600)
    assert h_1024.y1 == c_1024.y0 and c_1024.y1 == t_1024.y0

    # 1280x800 (1.6x X, 1.6667x Y -> font_scale = 1.6)
    assert tl.compute_font_scale(1280, 800) == pytest.approx(1.6)
    h_1280 = tl.HEADER_RECT.scale(1280, 800)
    c_1280 = tl.CONTENT_RECT.scale(1280, 800)
    t_1280 = tl.TAB_BAR_RECT.scale(1280, 800)
    assert h_1280.x0 == 0 and h_1280.x1 == 1280 and h_1280.y0 == 0
    assert h_1280.y1 == c_1280.y0
    assert c_1280.y1 == t_1280.y0
    assert t_1280.y1 == 800

    # Tab boundaries stay contiguous from 0 to w at all target resolutions
    for w, h in ((800, 480), (1024, 600), (1280, 800)):
        payload = tl.build_touch_layout_payload(w, h)
        assert payload["tab_x"][0] == 0
        assert payload["tab_x"][-1] == w
        assert len(payload["tabs"]) == 7
        assert len(payload["control_buttons"]) == 10
        for i in range(6):
            assert payload["tabs"][i]["x1"] == payload["tabs"][i + 1]["x0"]


def test_touch_layout_route_and_display_adapter_registration(tmp_path: Path) -> None:
    """Verify `/api/monitor/touch-layout` mounting, scaling, headers, and `enable_displays=False`."""
    adapter_ids = [spec.id for spec in displays_pkg.DEFAULT_DISPLAY_ADAPTERS]
    assert "touch_layout" in adapter_ids

    svc_full = MonitorService(start_discovery=False, uploads_dir=tmp_path / "tl_full")
    svc_core = MonitorService(start_discovery=False, uploads_dir=tmp_path / "tl_core")
    try:
        full_client = TestClient(create_app(service=svc_full, enable_displays=True))

        r_800 = full_client.get("/api/monitor/touch-layout?w=800&h=480")
        assert r_800.status_code == 200
        assert "no-store" in r_800.headers.get("cache-control", "")
        data_800 = r_800.json()
        assert data_800["width"] == 800
        assert data_800["height"] == 480
        assert data_800["font_scale"] == pytest.approx(1.0)
        assert data_800["rects"]["header"] == {
            "x0": 0,
            "y0": 0,
            "x1": 800,
            "y1": 44,
            "w": 800,
            "h": 44,
        }
        assert data_800["rects"]["camera_viewport"] == {
            "x0": 16,
            "y0": 54,
            "x1": 592,
            "y1": 426,
            "w": 576,
            "h": 372,
        }
        assert data_800["rects"]["camera_zoom"]["x0"] == 604
        assert data_800["rects"]["camera_glare"]["y0"] == 126
        assert data_800["rects"]["camera_mode"]["y0"] == 196
        assert data_800["rects"]["camera_refresh"]["y0"] == 266
        assert [b["action"] for b in data_800["control_buttons"]] == [
            "hold",
            "abort",
            "feed_down",
            "feed_reset",
            "feed_up",
            "spindle_down",
            "spindle_reset",
            "spindle_up",
            "jog_mode",
            "unlock",
        ]

        r_1024 = full_client.get("/api/monitor/touch-layout?w=1024&h=600")
        assert r_1024.status_code == 200
        data_1024 = r_1024.json()
        assert data_1024["width"] == 1024
        assert data_1024["height"] == 600
        assert data_1024["font_scale"] == pytest.approx(1.25)
        assert data_1024["rects"]["tab_bar"]["y0"] == 545
        assert data_1024["rects"]["tab_bar"]["y1"] == 600
        assert data_1024["tab_x"][-1] == 1024

        # Verify adapter is reported by /api/monitor/displays
        r_disp = full_client.get("/api/monitor/displays")
        assert r_disp.status_code == 200
        disp_ids = {d["id"] for d in r_disp.json()["displays"]}
        assert "touch_layout" in disp_ids

        # Omitted when enable_displays=False
        core_client = TestClient(create_app(service=svc_core, enable_displays=False))
        assert core_client.get("/api/monitor/touch-layout").status_code == 404
    finally:
        svc_full.shutdown()
        svc_core.shutdown()
