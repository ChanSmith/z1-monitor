"""Unit & visual-regression tests for the Xteink X4 / X4 Pro 800x480 E-Ink renderer."""
from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path
import re

import numpy as np
import pytest

from z1_monitor.core.models import (
    ConnectionStatus,
    JobProgress,
    MachineTelemetry,
    MonitorStatus,
    NextToolChange,
    SegmentProgress,
    ToolStageProgress,
)
from z1_monitor.displays import xteink_eink as eink_mod
from z1_monitor.displays.xteink_eink import (
    CAMERA_BUTTON_RECTS,
    CAMERA_GLARE_RECT,
    CAMERA_MODE_RECT,
    CAMERA_REFRESH_RECT,
    CAMERA_VIEWPORT_RECT,
    CAMERA_ZOOM_RECT,
    CONTROL_ABORT_RECT,
    CONTROL_BUTTON_RECTS,
    CONTROL_FEED_DEC_RECT,
    CONTROL_FEED_INC_RECT,
    CONTROL_FEED_RESET_RECT,
    CONTROL_HOLD_RECT,
    CONTROL_JOG_RECT,
    CONTROL_SPEED_DEC_RECT,
    CONTROL_SPEED_INC_RECT,
    CONTROL_SPEED_RESET_RECT,
    CONTROL_UNLOCK_RECT,
    EINK_HEIGHT,
    EINK_RAW_BYTES,
    EINK_WIDTH,
    HEADER_BATTERY_RECT,
    HEADER_GRIP_RECT,
    HEADER_OFFLINE_RECT,
    PREVIEW_CROSSHAIR_RECT,
    TAB_X,
    VALID_EINK_VIEWS,
    clear_eink_camera_cache,
    get_cached_eink_camera_bitmap,
    render_eink_canvas,
    render_eink_png_bytes,
    render_eink_raw_1bit,
)


def _make_stress_status(
    *,
    state: str = "Run",
    waiting_tool: bool = False,
    feed_ov: float = 250.0,
    spindle_ov: float = 100.0,
    overall_pct: float = 100.0,
) -> MonitorStatus:
    """Build a realistic worst-case stress status with long job/tool/op strings and 2-digit hours."""
    segs = [
        SegmentProgress(
            index=0,
            name='Bulk Roughing (1/8" Flat) - Extra Long Precision Pass',
            tool_number=1,
            tool_name='3.175x12mm (1/8") Flat Endmill (Carbide 2-Flute)',
            base_duration_sec=3661.0,
            scaled_duration_sec=3661.0,
            scaled_remaining_sec=0.0,
            status="completed",
            progress_pct=100.0,
            requires_tool_change=False,
        ),
        SegmentProgress(
            index=1,
            name='Semi-Finish 3D Relief Contouring (1/16" Tapered Ballnose)',
            tool_number=2,
            tool_name='1.588x15mm (1/16") Tapered Ballnose R0.25mm Coated',
            base_duration_sec=45234.0,
            scaled_duration_sec=45234.0,
            scaled_remaining_sec=45234.0,  # 12:33:54 (long HH:MM:SS!)
            status="waiting_tool" if waiting_tool else "active",
            progress_pct=42.5,
            requires_tool_change=True,
        ),
        SegmentProgress(
            index=2,
            name='Micro Detail Engraving Pass - Obverse Starfield',
            tool_number=3,
            tool_name='0.2mm 15° V-Bit Engraving Cutter (DLC Coated)',
            base_duration_sec=4125.0,
            scaled_duration_sec=4125.0,
            scaled_remaining_sec=4125.0,
            status="upcoming",
            progress_pct=0.0,
            requires_tool_change=True,
        ),
        SegmentProgress(
            index=3,
            name='Edge Chamfer & Rim Deburr (90° Spot Drill)',
            tool_number=4,
            tool_name='3.175mm 90° Chamfer Mill / Spot Drill',
            base_duration_sec=920.0,
            scaled_duration_sec=920.0,
            scaled_remaining_sec=920.0,
            status="upcoming",
            progress_pct=0.0,
            requires_tool_change=True,
        ),
        SegmentProgress(
            index=4,
            name='Final Perimeter Cutout & Tab Cleanup Pass',
            tool_number=1,
            tool_name='3.175x12mm (1/8") Flat Endmill (Carbide 2-Flute)',
            base_duration_sec=1285.0,
            scaled_duration_sec=1285.0,
            scaled_remaining_sec=1285.0,
            status="upcoming",
            progress_pct=0.0,
            requires_tool_change=True,
        ),
    ]
    tools = [
        ToolStageProgress(
            tool_number=1,
            tool_name='3.175x12mm (1/8") Flat Endmill (Carbide 2-Flute)',
            op_count=2,
            status="completed",
            estimated_sec=3661.0,
            scaled_remaining_sec=0.0,
        ),
        ToolStageProgress(
            tool_number=2,
            tool_name='1.588x15mm (1/16") Tapered Ballnose R0.25mm Coated',
            op_count=2,
            status="waiting_tool" if waiting_tool else "active",
            estimated_sec=45234.0,
            scaled_remaining_sec=45234.0,
        ),
        ToolStageProgress(
            tool_number=3,
            tool_name='0.2mm 15° V-Bit Engraving Cutter (DLC Coated)',
            op_count=1,
            status="upcoming",
            estimated_sec=4125.0,
            scaled_remaining_sec=4125.0,
        ),
        ToolStageProgress(
            tool_number=4,
            tool_name='3.175mm 90° Chamfer Mill / Spot Drill',
            op_count=1,
            status="upcoming",
            estimated_sec=920.0,
            scaled_remaining_sec=920.0,
        ),
    ]
    return MonitorStatus(
        connection=ConnectionStatus(mode="demo", connected=True, host="127.0.0.1"),
        machine=MachineTelemetry(
            state="Tool" if waiting_tool else state,
            active_tool=2,
            target_tool=3,
            feed_override_pct=feed_ov,
            spindle_override_pct=spindle_ov,
            elapsed_sec=43199.0,  # 11:59:59
            file_pct=overall_pct,
            wpos=(-123.456, 234.567, -12.345),
        ),
        job=JobProgress(
            loaded=True,
            title="death_star_coin_obverse - 2mm version.nc",
            filename="death_star_coin_obverse - 2mm version.nc",
            overall_pct=overall_pct,
            base_total_sec=55225.0,
            scaled_total_sec=55225.0,
            scaled_remaining_sec=51564.0,
            current_segment_index=1,
            current_op_name='Bulk Roughing (1/8" Flat) - Extra Long Precision Pass',
            active_tool_name='3.175x12mm (1/8") Flat Endmill (Carbide 2-Flute)',
            stock_diameter_mm=40.0,
        ),
        next_tool_change=NextToolChange(
            has_upcoming=True,
            waiting_now=waiting_tool,
            eta_sec=0.0 if waiting_tool else 45234.0,
            next_tool_number=3,
            next_tool_name='0.2mm 15° V-Bit Engraving Cutter (DLC Coated)',
            next_op_name='Micro Detail Engraving Pass - Obverse Starfield',
            remaining_tool_changes=3,
        ),
        segments=segs,
        tools=tools,
    )


def test_zero_coincam_and_m6_strings_in_xteink_eink_source() -> None:
    """Ensure zero user-facing 'CoinCAM' branding or raw 'M6' G-code jargon in xteink_eink.py."""
    src_path = Path(eink_mod.__file__).resolve()
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            assert "coincam" not in val.lower(), f"Found forbidden 'CoinCAM' string in xteink_eink.py: {val!r}"
            assert not re.search(r"\bM6\b", val), f"Found forbidden 'M6' string in xteink_eink.py: {val!r}"


def test_header_battery_rect_overrides_and_grip_cue() -> None:
    """Verify top header battery rect `[706..794), y=[4..40)`, offline rect clearance, and grip cue."""
    st = _make_stress_status(feed_ov=250.0, spindle_ov=100.0)
    fixed_epoch = datetime(2026, 11, 22, 23, 59, 0).timestamp()

    bx0, by0, bx1, by1 = HEADER_BATTERY_RECT
    assert (bx0, by0, bx1, by1) == (706, 4, 794, 40)
    assert HEADER_OFFLINE_RECT == (8, 6, 166, 38)
    gx0, gy0, gx1, gy1 = HEADER_GRIP_RECT

    for view_name in VALID_EINK_VIEWS:
        cv_no_bat = render_eink_canvas(st, view=view_name, bat=-1, chg=0, now_epoch=fixed_epoch)
        cv_bat = render_eink_canvas(st, view=view_name, bat=100, chg=1, now_epoch=fixed_epoch)

        assert cv_no_bat.shape == (EINK_HEIGHT, EINK_WIDTH)
        # When bat < 0, reserved battery rect MUST be 100% solid black (ready for firmware local stamp)
        assert int(np.count_nonzero(cv_no_bat[by0:by1, bx0:bx1] == 1)) == 0, (
            f"view={view_name}: battery rect must be clean black when bat=-1"
        )
        # When bat=100, chg=1, battery icon + '100%+' MUST render white ink strictly inside [706..794)
        assert int(np.count_nonzero(cv_bat[by0:by1, bx0:bx1] == 1)) > 120, (
            f"view={view_name}: battery indicator did not render inside HEADER_BATTERY_RECT"
        )
        # Clean black gutter separating overrides (<=694) from battery rect (>=706)
        assert int(np.count_nonzero(cv_bat[4:38, 696:705] == 1)) == 0, (
            f"view={view_name}: override text bled into battery gutter x=[696..705)"
        )
        # Clean black gutter separating left offline rect (<=166) from center job title (>=174)
        assert int(np.count_nonzero(cv_bat[4:38, 166:174] == 1)) == 0, (
            f"view={view_name}: text bled across offline-pill gutter x=[166..174)"
        )
        # Subtle white drag-handle grip bar at bottom edge of header
        assert np.all(cv_bat[gy0:gy1, gx0:gx1] == 1), f"view={view_name}: missing header drag grip cue"


def test_control_tab_hitbox_contract_and_no_duplicate_battery() -> None:
    """Verify CONTROL tab matches exact 8-button CNC-only hitboxes, reserved bottom whitespace, and no duplicate panel battery."""
    assert CONTROL_HOLD_RECT == (418, 98, 591, 162)
    assert CONTROL_ABORT_RECT == (599, 98, 772, 162)
    assert CONTROL_FEED_DEC_RECT == (418, 174, 486, 238)
    assert CONTROL_FEED_RESET_RECT == (494, 174, 696, 238)
    assert CONTROL_FEED_INC_RECT == (704, 174, 772, 238)
    assert CONTROL_SPEED_DEC_RECT == (418, 250, 486, 314)
    assert CONTROL_SPEED_RESET_RECT == (494, 250, 696, 314)
    assert CONTROL_SPEED_INC_RECT == (704, 250, 772, 314)
    assert CONTROL_JOG_RECT == (418, 326, 591, 390)
    assert CONTROL_UNLOCK_RECT == (599, 326, 772, 390)
    assert CONTROL_BUTTON_RECTS == (
        CONTROL_HOLD_RECT,
        CONTROL_ABORT_RECT,
        CONTROL_FEED_DEC_RECT,
        CONTROL_FEED_RESET_RECT,
        CONTROL_FEED_INC_RECT,
        CONTROL_SPEED_DEC_RECT,
        CONTROL_SPEED_RESET_RECT,
        CONTROL_SPEED_INC_RECT,
        CONTROL_JOG_RECT,
        CONTROL_UNLOCK_RECT,
    )
    st = _make_stress_status()
    fixed_epoch = datetime(2026, 11, 22, 23, 59, 0).timestamp()
    cv_no_bat = render_eink_canvas(st, view="control", bat=-1, chg=0, show_pos=0, now_epoch=fixed_epoch)
    cv_with_bat = render_eink_canvas(st, view="control", bat=84, chg=1, show_pos=0, now_epoch=fixed_epoch)

    # Right panel header [56:90, 408:782] must be identical regardless of bat (battery moved to top header)
    assert np.array_equal(cv_no_bat[56:90, 408:782], cv_with_bat[56:90, 408:782])

    # Every button border in CONTROL_BUTTON_RECTS must be drawn cleanly with inner padding
    # (Button 8 = QUICK MOVE is stipple-greyed when jog_ok is False during active Run, and solid when jog_ok is True)
    for idx, (bx0, by0, bx1, by1) in enumerate(CONTROL_BUTTON_RECTS):
        if idx == 8 and not st.jog_ok:
            assert 0.40 <= float(np.mean(cv_with_bat[by0 : by0 + 2, bx0:bx1] == 0)) <= 0.60, (
                "Disabled QUICK MOVE top border should be stippled grey"
            )
            assert 0.40 <= float(np.mean(cv_with_bat[by1 - 2 : by1, bx0:bx1] == 0)) <= 0.60, (
                "Disabled QUICK MOVE bottom border should be stippled grey"
            )
        else:
            assert np.all(cv_with_bat[by0 : by0 + 2, bx0:bx1] == 0), f"Button {idx} missing top border"
            assert np.all(cv_with_bat[by1 - 2 : by1, bx0:bx1] == 0), f"Button {idx} missing bottom border"
            assert np.all(cv_with_bat[by0:by1, bx0 : bx0 + 2] == 0), f"Button {idx} missing left border"
            assert np.all(cv_with_bat[by0:by1, bx1 - 2 : bx1] == 0), f"Button {idx} missing right border"
        # Clean white inner margin just inside left/right borders (zero text overflow)
        assert int(np.count_nonzero(cv_with_bat[by0 + 2 : by1 - 2, bx0 + 2 : bx0 + 5] == 0)) == 0, (
            f"Button {idx} text collided with left border"
        )
        assert int(np.count_nonzero(cv_with_bat[by0 + 2 : by1 - 2, bx1 - 5 : bx1 - 2] == 0)) == 0, (
            f"Button {idx} text collided with right border"
        )

    # When jog_ok=True, QUICK MOVE button (Button 8) must render with crisp solid black borders
    st_jog = _make_stress_status(state="Hold")
    st_jog.jog_ok = True
    cv_jog = render_eink_canvas(st_jog, view="control", bat=84, chg=1, show_pos=0, now_epoch=fixed_epoch)
    jx0, jy0, jx1, jy1 = CONTROL_JOG_RECT
    assert np.all(cv_jog[jy0 : jy0 + 2, jx0:jx1] == 0), "Enabled QUICK MOVE missing solid top border"
    assert np.all(cv_jog[jy1 - 2 : jy1, jx0:jx1] == 0), "Enabled QUICK MOVE missing solid bottom border"

    # Clean white gutters between rows y=[162..174), y=[238..250) and override columns x=[486..494), x=[696..704)
    assert int(np.count_nonzero(cv_with_bat[162:174, 418:772] == 0)) == 0, "CONTROL row 1-2 gutter overflow"
    assert int(np.count_nonzero(cv_with_bat[238:250, 418:772] == 0)) == 0, "CONTROL row 2-3 gutter overflow"
    assert int(np.count_nonzero(cv_with_bat[174:314, 486:494] == 0)) == 0, "CONTROL col 1-2 gutter overflow"
    assert int(np.count_nonzero(cv_with_bat[174:314, 696:704] == 0)) == 0, "CONTROL col 2-3 gutter overflow"

    # Clean white gutters between Row 1 HOLD-ABORT x=[591..599) and Row 4 JOG-UNLOCK x=[591..599)
    assert int(np.count_nonzero(cv_with_bat[98:162, 591:599] == 0)) == 0, "CONTROL Row 1 HOLD-ABORT gutter overflow"
    assert int(np.count_nonzero(cv_with_bat[326:390, 591:599] == 0)) == 0, "CONTROL Row 4 JOG-UNLOCK gutter overflow"

    # Paused / Hold state must invert CONTROL_HOLD_RECT (solid black with white text)
    st_hold = _make_stress_status(state="Hold")
    cv_hold = render_eink_canvas(st_hold, view="control", bat=84, chg=1, show_pos=0, now_epoch=fixed_epoch)
    hx0, hy0, hx1, hy1 = CONTROL_HOLD_RECT
    assert np.mean(cv_hold[hy0:hy1, hx0:hx1] == 0) > 0.70


def test_preview_crosshair_toggle_pill_contract() -> None:
    """Verify PREVIEW_CROSSHAIR_RECT renders crisp OFF (outlined) and ON (inverted) pills clear of the coin circle."""
    assert PREVIEW_CROSSHAIR_RECT == (616, 56, 784, 102)
    st = _make_stress_status()
    fixed_epoch = datetime(2026, 11, 22, 23, 59, 0).timestamp()
    px0, py0, px1, py1 = PREVIEW_CROSSHAIR_RECT

    cv_off = render_eink_canvas(st, view="preview", bat=84, chg=1, show_pos=0, now_epoch=fixed_epoch)
    cv_on = render_eink_canvas(st, view="preview", bat=84, chg=1, show_pos=1, now_epoch=fixed_epoch)

    # OFF state: 2px black border, predominantly white interior with crisp black glyph + text
    assert np.all(cv_off[py0 : py0 + 2, px0:px1] == 0)
    assert np.all(cv_off[py1 - 2 : py1, px0:px1] == 0)
    assert np.all(cv_off[py0:py1, px0 : px0 + 2] == 0)
    assert np.all(cv_off[py0:py1, px1 - 2 : px1] == 0)
    assert np.mean(cv_off[py0 + 2 : py1 - 2, px0 + 2 : px1 - 2] == 1) > 0.70
    assert int(np.count_nonzero(cv_off[py0 + 4 : py1 - 4, px0 + 4 : px1 - 4] == 0)) > 80

    # ON state: solid black inverted pill with crisp white glyph + text
    assert np.mean(cv_on[py0:py1, px0:px1] == 0) > 0.75
    assert int(np.count_nonzero(cv_on[py0 + 4 : py1 - 4, px0 + 4 : px1 - 4] == 1)) > 80

    # Clean white margin between coin circle (rightmost x <= 578) and toggle pill (x >= 616)
    assert int(np.count_nonzero(cv_off[py0:py1, 582:614] == 0)) == 0
    assert int(np.count_nonzero(cv_on[py0:py1, 582:614] == 0)) == 0


@pytest.mark.parametrize("view_name", VALID_EINK_VIEWS)
def test_zero_text_overflow_under_stress_strings(view_name: str) -> None:
    """Verify zero ink bleeds past outer margins or card gutters across all 6 views under long stress strings."""
    st = _make_stress_status(feed_ov=250.0, spindle_ov=100.0, overall_pct=100.0)
    fixed_epoch = datetime(2026, 11, 22, 23, 59, 0).timestamp()

    cv = render_eink_canvas(st, view=view_name, bat=100, chg=1, sel_op=1, show_pos=1, now_epoch=fixed_epoch)
    raw = render_eink_raw_1bit(st, view=view_name, bat=100, chg=1, sel_op=1, show_pos=1, now_epoch=fixed_epoch)
    png = render_eink_png_bytes(st, view=view_name, bat=100, chg=1, sel_op=1, show_pos=1, now_epoch=fixed_epoch)

    assert len(raw) == EINK_RAW_BYTES
    assert png.startswith(b"\x89PNG\r\n\x1a\n")

    # Outer left/right margins in body region y=[44..436) must stay 100% clean white (no bleed past x=18 or x=782)
    assert int(np.count_nonzero(cv[44:436, 0:16] == 0)) == 0, f"view={view_name}: left margin overflow"
    assert int(np.count_nonzero(cv[44:436, 784:800] == 0)) == 0, f"view={view_name}: right margin overflow"

    if view_name == "control":
        # Center gutter between left work-coords panel (<=392) and right controls panel (>=408) must be 100% white
        assert int(np.count_nonzero(cv[56:424, 393:407] == 0)) == 0, "CONTROL center gutter overflow"
    elif view_name == "tools":
        # Gutter between tool description and right-aligned HH:MM:SS duration (12:33:54 starts at x=677)
        # Row 1 (active tool with 12:33:54) is at y=[142..194)
        assert int(np.count_nonzero(cv[146:188, 663:675] == 0)) == 0, (
            "TOOLS view: tool description collided with HH:MM:SS duration column"
        )
    elif view_name == "overview":
        # Gutters between the 3 wide metric cards at y=[188..236): x=[277..289) and x=[549..561)
        assert int(np.count_nonzero(cv[188:236, 277:289] == 0)) == 0, "OVERVIEW metric card gutter 1 overflow"
        assert int(np.count_nonzero(cv[188:236, 549:561] == 0)) == 0, "OVERVIEW metric card gutter 2 overflow"
        # Center divider gutter inside hero card (divider at x=404..406)
        assert int(np.count_nonzero(cv[62:172, 399:404] == 0)) == 0, "OVERVIEW hero left text bled into divider"
        assert int(np.count_nonzero(cv[62:172, 406:418] == 0)) == 0, "OVERVIEW hero right text bled into divider"


def test_7_tab_bar_zero_border_collisions() -> None:
    """Verify all 7 bottom tabs fit cleanly inside ~114px each with generous inner gutters."""
    assert len(VALID_EINK_VIEWS) == 7
    assert TAB_X == (0, 114, 228, 342, 457, 571, 685, 800)
    st = _make_stress_status()
    fixed_epoch = datetime(2026, 11, 22, 23, 59, 0).timestamp()

    for tab_idx, vname in enumerate(VALID_EINK_VIEWS):
        cv = render_eink_canvas(st, view=vname, bat=84, chg=1, now_epoch=fixed_epoch)
        for t_i in range(7):
            x0, x1 = TAB_X[t_i], TAB_X[t_i + 1]
            patch = cv[440:476, x0 + 6 : x1 - 6]
            white_frac = float(patch.mean())
            if t_i == tab_idx:
                assert white_frac < 0.45, f"Active tab {t_i} ({vname}) must be inverted"
                # Clean solid-black horizontal padding inside active fill (zero text touching borders)
                assert int(np.count_nonzero(cv[442:475, x0 + 3 : x0 + 10] == 1)) == 0
                assert int(np.count_nonzero(cv[442:475, x1 - 10 : x1 - 3] == 1)) == 0
            else:
                assert white_frac > 0.65, f"Inactive tab {t_i} ({vname}) must be white"
                # Clean white horizontal padding inside inactive tab (zero text touching dividers)
                assert int(np.count_nonzero(cv[442:475, x0 + 3 : x0 + 10] == 0)) == 0
                assert int(np.count_nonzero(cv[442:475, x1 - 10 : x1 - 3] == 0)) == 0


def test_camera_view_offline_dithered_buttons_and_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify E-Ink `view='camera'` layout, offline card, button toggles, Bayer dither cache, and route cooldown."""
    from fastapi.testclient import TestClient
    from PIL import Image
    from z1_monitor.app import create_app
    from z1_monitor.core.camera import Z1CameraManager, generate_demo_jpeg
    from z1_monitor.core.service import MonitorService

    assert CAMERA_VIEWPORT_RECT == (16, 54, 592, 426)
    assert CAMERA_ZOOM_RECT == (604, 56, 784, 114)
    assert CAMERA_GLARE_RECT == (604, 126, 784, 184)
    assert CAMERA_MODE_RECT == (604, 196, 784, 254)
    assert CAMERA_REFRESH_RECT == (604, 266, 784, 324)
    assert CAMERA_BUTTON_RECTS == (
        CAMERA_ZOOM_RECT,
        CAMERA_GLARE_RECT,
        CAMERA_MODE_RECT,
        CAMERA_REFRESH_RECT,
    )

    st = _make_stress_status()
    fixed_epoch = datetime(2026, 11, 22, 23, 59, 0).timestamp()

    # 1. Offline card + default buttons (zoom=0 outlined, glare=1 inverted, mode=MANUAL, refresh outlined)
    cv_off = render_eink_canvas(
        st, view="camera", bat=84, chg=1, now_epoch=fixed_epoch, cam_zoom=0, cam_glare=1, cam_poll=0
    )
    vx0, vy0, vx1, vy1 = CAMERA_VIEWPORT_RECT
    assert np.all(cv_off[vy0 : vy0 + 2, vx0:vx1] == 0)
    assert np.all(cv_off[vy1 - 2 : vy1, vx0:vx1] == 0)
    assert np.all(cv_off[vy0:vy1, vx0 : vx0 + 2] == 0)
    assert np.all(cv_off[vy0:vy1, vx1 - 2 : vx1] == 0)
    # Clean center gutter between viewport (592) and buttons (604)
    assert int(np.count_nonzero(cv_off[54:426, 592:604] == 0)) == 0
    # Clean vertical gutters between right-side buttons
    assert int(np.count_nonzero(cv_off[114:126, 604:784] == 0)) == 0
    assert int(np.count_nonzero(cv_off[184:196, 604:784] == 0)) == 0
    assert int(np.count_nonzero(cv_off[254:266, 604:784] == 0)) == 0

    # Zoom=0 outlined (mostly white), Glare=1 inverted (mostly black)
    zx0, zy0, zx1, zy1 = CAMERA_ZOOM_RECT
    gx0, gy0, gx1, gy1 = CAMERA_GLARE_RECT
    assert float(cv_off[zy0 + 2 : zy1 - 2, zx0 + 2 : zx1 - 2].mean()) > 0.70
    assert float(cv_off[gy0:gy1, gx0:gx1].mean()) < 0.30

    # Flip zoom=1 (inverted) and glare=0 (outlined) + poll=30s
    cv_z2 = render_eink_canvas(
        st, view="camera", bat=84, chg=1, now_epoch=fixed_epoch, cam_zoom=1, cam_glare=0, cam_poll=30
    )
    assert float(cv_z2[zy0:zy1, zx0:zx1].mean()) < 0.30
    assert float(cv_z2[gy0 + 2 : gy1 - 2, gx0 + 2 : gx1 - 2].mean()) > 0.70
    mx0, my0, mx1, my1 = CAMERA_MODE_RECT
    assert not np.array_equal(cv_off[my0:my1, mx0:mx1], cv_z2[my0:my1, mx0:mx1])

    # 2. Periodic 1-bit Bayer-dithered camera cache keyed by (zoom, glare)
    clear_eink_camera_cache()
    cam = Z1CameraManager()
    cam._ingest_frame(generate_demo_jpeg(640, 480, tick=10))

    open_calls = 0
    real_open = Image.open

    def _counting_open(*args, **kwargs):
        nonlocal open_calls
        open_calls += 1
        return real_open(*args, **kwargs)

    monkeypatch.setattr(Image, "open", _counting_open)

    bmp1 = get_cached_eink_camera_bitmap(cam, cam_zoom=False, cam_glare=True)
    assert bmp1 is not None and bmp1.shape == (368, 492)
    assert set(np.unique(bmp1).tolist()).issubset({0, 1})
    assert open_calls == 1

    # Immediate repeat returns cached bitmap with zero re-decode
    bmp1_cached = get_cached_eink_camera_bitmap(cam, cam_zoom=False, cam_glare=True)
    assert bmp1_cached is bmp1
    assert open_calls == 1

    # Different zoom key computes separately and differs visually
    bmp_zoom = get_cached_eink_camera_bitmap(cam, cam_zoom=True, cam_glare=True)
    assert bmp_zoom is not None and bmp_zoom.shape == (368, 492)
    assert open_calls == 2
    assert not np.array_equal(bmp1, bmp_zoom)

    # Rendering with live dithered bitmap differs from offline card
    cv_live = render_eink_canvas(
        st, view="camera", bat=84, chg=1, now_epoch=fixed_epoch, camera_bitmap=bmp1
    )
    assert not np.array_equal(cv_off[vy0 + 2 : vy1 - 2, vx0 + 2 : vx1 - 2], cv_live[vy0 + 2 : vy1 - 2, vx0 + 2 : vx1 - 2])

    # 3. HTTP route `/api/monitor/eink.bin?view=camera` touches 180s cooldown in demo mode
    monkeypatch.undo()
    clear_eink_camera_cache()
    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "eink_cam_demo")
    try:
        svc.start_demo()
        with TestClient(create_app(service=svc, enable_displays=True)) as client:
            r_bin = client.get("/api/monitor/eink.bin?view=camera&cam_zoom=0&cam_glare=1&cam_poll=60")
            assert r_bin.status_code == 200
            assert len(r_bin.content) == EINK_RAW_BYTES
            cam_st = svc.camera_manager.get_status()
            assert cam_st["cooldown_remaining_sec"] > 100.0
    finally:
        svc.shutdown()


def test_eink_bin_sleep_view_matches_plugin_sleep_screen() -> None:
    """`render_eink_raw_1bit(..., view='sleep')` must match the CrossPoint plugin sleep screen byte-for-byte."""
    st = _make_stress_status()
    fixed_epoch = datetime(2026, 11, 22, 23, 59, 0).timestamp()

    raw_sleep = render_eink_raw_1bit(st, view="sleep", bat=84, now_epoch=fixed_epoch)
    assert len(raw_sleep) == EINK_RAW_BYTES

    plugin_canvas = eink_mod.render_sleep_screen_1bit(
        st,
        orient="preview_landscape",
        clock_fmt="12h",
        now_epoch=fixed_epoch,
        bat=84,
    )
    expected_raw = np.packbits(plugin_canvas, axis=1, bitorder="big").tobytes()
    assert raw_sleep == expected_raw

