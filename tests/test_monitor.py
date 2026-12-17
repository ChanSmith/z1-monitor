from __future__ import annotations

import ast
import hashlib
import io
import json
import math
import os
import struct
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CACHE_DIR = REPO_ROOT / ".z1_monitor_cache"


def _snapshot_real_z1_cache() -> dict[str, tuple[int, str]]:
    """Record (size, sha256) of files in `.z1_monitor_cache` so pytest guarantees zero mutation."""
    snap: dict[str, tuple[int, str]] = {}
    if REAL_CACHE_DIR.is_dir():
        for p in sorted(REAL_CACHE_DIR.iterdir()):
            if p.is_file():
                raw = p.read_bytes()
                snap[p.name] = (len(raw), hashlib.sha256(raw).hexdigest())
    else:
        conn_file = REAL_CACHE_DIR / "monitor_connection.json"
        if conn_file.exists():
            raw = conn_file.read_bytes()
            snap["monitor_connection.json"] = (len(raw), hashlib.sha256(raw).hexdigest())
    return snap


def _assert_zero_coincam_in_z1_monitor() -> None:
    """Guarantee zero `coincam` imports exist in `z1_monitor/**` or active `sys.modules`."""
    loaded_coincam = [m for m in sys.modules if m == "coincam" or m.startswith("coincam.")]
    assert not loaded_coincam, f"Standalone z1-monitor tests must never import coincam: {loaded_coincam}"

    pkg_dir = REPO_ROOT / "z1_monitor"
    if pkg_dir.is_dir():
        for py_path in sorted(pkg_dir.rglob("*.py")):
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not (
                            alias.name == "coincam" or alias.name.startswith("coincam.")
                        ), f"Forbidden coincam import in {py_path}: {alias.name}"
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert not (
                        node.module == "coincam" or node.module.startswith("coincam.")
                    ), f"Forbidden coincam from-import in {py_path}: {node.module}"


def _patch_detect_lan_ip(monkeypatch: pytest.MonkeyPatch, ip: str = "192.168.1.42") -> None:
    """Pin `detect_lan_ip` across core and display modules for deterministic offline Host-header tests."""
    import importlib

    for mod_name in (
        "z1_monitor.core.service",
        "z1_monitor.core.router",
        "z1_monitor.displays.crosspoint",
        "z1_monitor.router",
        "z1_monitor.service",
    ):
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        if hasattr(mod, "detect_lan_ip"):
            monkeypatch.setattr(mod, "detect_lan_ip", lambda _ip=ip: _ip)


def _make_synthetic_rgba_thumbnail_png(width: int = 800, height: int = 600) -> bytes:
    """Create a deterministic 800x600 RGBA PNG coin relief thumbnail without CoinCAM dependencies."""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    cx, cy = width * 0.5, height * 0.5
    rr = np.hypot(xx - cx, yy - cy)
    radius = min(width, height) * 0.40
    coin = np.clip(1.0 - (rr / radius) ** 2, 0.0, 1.0)
    rings = 0.5 + 0.5 * np.sin(rr * 0.12)
    shade = np.clip(28.0 + 195.0 * coin * (0.65 + 0.35 * rings), 0.0, 255.0).astype(np.uint8)
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[..., 0] = shade
    rgba[..., 1] = np.clip((shade.astype(np.int32) * 220) // 255, 0, 255).astype(np.uint8)
    rgba[..., 2] = np.clip((shade.astype(np.int32) * 165) // 255, 0, 255).astype(np.uint8)
    rgba[..., 3] = np.where(rr <= radius * 1.05, 255, 210).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def isolated_z1_monitor_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Guard `.z1_monitor_cache/monitor_connection.json` and enforce zero `coincam` imports."""
    before = _snapshot_real_z1_cache()
    tmp_cache = tmp_path / "z1_monitor_test_cache"
    tmp_cache.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("Z1_MONITOR_CACHE_DIR", str(tmp_cache))
    _assert_zero_coincam_in_z1_monitor()
    try:
        yield tmp_cache
    finally:
        _assert_zero_coincam_in_z1_monitor()
        after = _snapshot_real_z1_cache()
        assert after == before, "Running pytest modified files inside real `.z1_monitor_cache`!"


def test_makera_z1_monitor_protocol_timeline_eink_and_routes(tmp_path: Path):
    """
    #86 / #90 / #92 Regression:
      - `coincam.monitor.protocol`: `build_frame` + 1-byte streaming `FrameStreamDecoder` (resilient to
        garbage & bad CRC), `parse_status_payload`, `parse_progress_line`, and `parse_discovery_datagram`.
      - `coincam.monitor.timeline`: `parse_nc_timeline` multi-tool M6 ETA countdown, dynamic
        `feed_override_pct` scaling (`50%` -> 2x, `200%` -> 0.5x), and `State="Tool"` immediate alert.
      - `coincam.monitor.eink`: `800×480` 1-bit PNG + exact `48,000`-byte `SSD1677` raw 1-bit buffer.
      - FastAPI routes mounted on `coincam.server.app` (`/monitor`, `/api/monitor/status`,
        `/api/monitor/summary`, `/api/monitor/eink.png`, `/api/monitor/eink.bin`,
        `/api/monitor/crosspoint/catalog.json`, `/api/monitor/crosspoint/detail`), CoinCAM export
        auto-registration (`source="coincam"`), and `static/monitor.js` + `static/monitor.html` parity.
    """
    import re
    import shutil
    import subprocess

    from z1_monitor.displays.xteink_eink import EINK_RAW_BYTES, render_eink_png_bytes, render_eink_raw_1bit
    from z1_monitor.core.protocol import (
        FRAME_PROGRESS_CMD,
        FrameStreamDecoder,
        PTYPE_CTRL_MULTI,
        PTYPE_NORMAL_INFO,
        PTYPE_STATUS_RES,
        build_frame,
        parse_discovery_datagram,
        parse_progress_line,
        parse_status_payload,
    )
    from z1_monitor.app import create_app
    from z1_monitor.core.service import MonitorService, _build_builtin_demo_nc
    from z1_monitor.core.timeline import parse_nc_timeline

    # --- 1. Binary Frame Codec & Telemetry Parsers ---
    f1 = build_frame(
        PTYPE_STATUS_RES,
        b"<Run|MPos:1.25,-2.50,-10.125|WPos:0.50,-1.00,-0.45|F:360,300,120|S:12000,12000,100,0,34.5|T:1,12.34,2|P:185,42.5,95|C:5>",
    )
    f_bad = bytearray(build_frame(PTYPE_NORMAL_INFO, b"corrupted\n"))
    f_bad[-3] ^= 0xFF  # flip CRC byte
    f2 = build_frame(
        PTYPE_NORMAL_INFO,
        b"file: /sd/gcodes/coin_obverse.nc, 42.5 % complete, elapsed time: 00:01:35, est time: 00:02:10\n",
    )
    f3 = FRAME_PROGRESS_CMD

    stream = b"\x00\xffgarbage\x86" + f1 + bytes(f_bad) + b"noise" + f2 + f3
    decoder = FrameStreamDecoder()
    decoded = []
    for byte_val in stream:
        decoded.extend(decoder.feed(bytes([byte_val])))

    assert decoder.crc_errors == 1
    assert [fr.ptype for fr in decoded] == [PTYPE_STATUS_RES, PTYPE_NORMAL_INFO, PTYPE_CTRL_MULTI]
    assert decoded[2].payload == b"progress"

    telem = parse_status_payload(decoded[0].payload)
    assert telem is not None
    assert telem.state == "Run"
    assert telem.wpos == [0.5, -1.0, -0.45]
    assert telem.feed_cur == 360.0 and telem.feed_req == 300.0 and telem.feed_override_pct == 120.0
    assert telem.rpm == 12000.0 and telem.spindle_temp_c == 34.5
    assert telem.active_tool == 1 and telem.target_tool == 2
    assert telem.has_p_field is True and telem.played_lines == 185 and telem.file_pct == 42.5
    assert telem.elapsed_sec == 95.0 and telem.model_id == 5

    prog = parse_progress_line(decoded[1].payload.decode("utf-8"))
    assert prog is not None and prog.playing is True
    assert prog.filename == "coin_obverse.nc"
    assert prog.pct == 42.5 and prog.elapsed_sec == 95.0 and prog.est_sec == 130.0
    idle_prog = parse_progress_line("Not currently playing")
    assert idle_prog is not None and idle_prog.playing is False

    disc = parse_discovery_datagram(b"Makera Z1,192.168.1.88,2222,1,v2.1.4")
    assert disc is not None
    assert disc.name == "Makera Z1" and disc.ip == "192.168.1.88" and disc.port == 2222
    assert disc.busy is True and disc.version == "v2.1.4"

    # --- 2. Timeline Engine, M6 Tool-Change ETA & Feed Override Scaling ---
    demo_fname, demo_nc = _build_builtin_demo_nc()
    tl = parse_nc_timeline(demo_nc, filename=demo_fname)
    assert len(tl.segments) == 4
    assert tl.has_thumbnail is True
    # Op 1 (T1) & Op 2 (T1) share T1; Op 3 (T2) and Op 4 (T3) require M6 tool swaps!
    assert [seg.tool_number for seg in tl.segments] == [1, 1, 2, 3]
    assert tl.segments[1].requires_tool_change is False
    assert tl.segments[2].requires_tool_change is True
    assert tl.segments[3].requires_tool_change is True

    mid_op1_line = (tl.segments[0].start_line + tl.segments[0].end_line) // 2
    ev_100 = tl.evaluate_progress(played_line=mid_op1_line, feed_override_pct=100.0, state="Run", active_tool=1)
    ev_50 = tl.evaluate_progress(played_line=mid_op1_line, feed_override_pct=50.0, state="Run", active_tool=1)
    ev_200 = tl.evaluate_progress(played_line=mid_op1_line, feed_override_pct=200.0, state="Run", active_tool=1)

    ntc_100 = ev_100["next_tool_change"]
    ntc_50 = ev_50["next_tool_change"]
    ntc_200 = ev_200["next_tool_change"]
    assert ntc_100["has_upcoming"] is True
    assert ntc_100["next_tool_number"] == 2
    assert ntc_100["remaining_tool_changes"] == 2
    assert ntc_100["eta_sec"] > 5.0
    assert abs(ntc_50["eta_sec"] - 2.0 * ntc_100["eta_sec"]) < 0.05
    assert abs(ntc_200["eta_sec"] - 0.5 * ntc_100["eta_sec"]) < 0.05
    assert abs(ev_50["total_remaining_sec"] - 2.0 * ev_100["total_remaining_sec"]) < 0.05

    # Immediate M6 pause alert when machine enters `State="Tool"`
    m6_line_t2 = tl.segments[2].tool_change_line or tl.segments[2].start_line
    ev_tool = tl.evaluate_progress(
        played_line=m6_line_t2, feed_override_pct=100.0, state="Tool", active_tool=1, target_tool=2
    )
    assert ev_tool["next_tool_change"]["waiting_now"] is True
    assert ev_tool["next_tool_change"]["next_tool_number"] == 2
    assert ev_tool["next_tool_change"]["eta_sec"] == 0.0

    # --- 3. E-Ink Renderer (800x480 1-bit PNG & 48,000B Raw Buffer) + FastAPI Routes ---
    t1_svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "t1_uploads")
    client = TestClient(create_app(service=t1_svc))
    try:
        r_page = client.get("/monitor")
        assert r_page.status_code == 200
        assert "text/html" in r_page.headers["content-type"]

        r_st = client.get("/api/monitor/status")
        assert r_st.status_code == 200
        st_json = r_st.json()
        assert "connection" in st_json and "machine" in st_json and "next_tool_change" in st_json

        png_eink = render_eink_png_bytes(st_json)
        raw_eink = render_eink_raw_1bit(st_json)
        assert len(raw_eink) == EINK_RAW_BYTES == 48_000
        with Image.open(io.BytesIO(png_eink)) as eimg:
            assert eimg.size == (800, 480)
            earr = np.asarray(eimg)
            assert int(np.count_nonzero(earr == 0)) > 1000  # crisp black ink pixels
            assert int(np.count_nonzero(earr > 0)) > 100_000  # white paper background

        r_sum = client.get("/api/monitor/summary")
        assert r_sum.status_code == 200
        assert len(r_sum.content) < 2048
        sum_json = r_sum.json()
        assert "st" in sum_json and "m" in sum_json and "pct" in sum_json

        r_epng = client.get("/api/monitor/eink.png")
        assert r_epng.status_code == 200 and r_epng.headers["content-type"] == "image/png"
        with Image.open(io.BytesIO(r_epng.content)) as ep_im:
            assert ep_im.size == (800, 480)

        r_ebin = client.get("/api/monitor/eink.bin")
        assert r_ebin.status_code == 200
        assert len(r_ebin.content) == 48_000
        assert r_ebin.headers.get("X-Eink-Width") == "800"
        assert r_ebin.headers.get("X-Eink-Height") == "480"

        r_cat = client.get("/api/monitor/crosspoint/catalog.json")
        assert r_cat.status_code == 200
        cat_json = r_cat.json()
        assert cat_json["title"] == "Makera Z1 Live Monitor"
        assert len(cat_json["items"]) >= 3

        r_det = client.get("/api/monitor/crosspoint/detail")
        assert r_det.status_code == 200 and "Makera Z1 Job Monitor" in r_det.text

        # Verify HTTP bridge `POST /api/monitor/load-nc` registers `.nc` with `source="coincam"`
        exp_fname = "Z1AutoRegTest_obverse.nc"
        bridge_nc = (
            "; CoinCAM G-code Export\n"
            "; Program  : Z1AutoRegTest - OBVERSE\n"
            "; Stock    : Ø14.0mm x 3.0mm\n"
            ";@MKR|TOOL|number=1|diameter=3.175|name=3.175mm Flat Endmill\n"
            "G21 G90 G17\n"
            "T1 M6\n"
            "S12000 M3\n"
            "G0 X0.000 Y0.000 Z5.000\n"
            "G1 Z-0.100 F300.0\n"
            "G1 X4.000 Y0.000 F600.0\n"
            "M5\n"
            "M30\n"
        )
        r_load = client.post(
            "/api/monitor/load-nc",
            json={
                "filename": exp_fname,
                "content": bridge_nc,
                "source": "coincam",
                "select": True,
            },
        )
        assert r_load.status_code == 200
        load_json = r_load.json()
        assert load_json["job"]["filename"] == exp_fname
        assert load_json["job"]["source"] == "coincam"

        r_st_after = client.get("/api/monitor/status").json()
        reg_jobs = r_st_after.get("registered_jobs", [])
        matched = [j for j in reg_jobs if j["filename"] == exp_fname]
        assert len(matched) == 1 and matched[0]["source"] == "coincam"
    finally:
        t1_svc.stop_demo()
        t1_svc.select_job(demo_fname)
        t1_svc.shutdown()

    # --- 4. Frontend `static/monitor.js` ESM Syntax & `static/monitor.html` DOM Parity ---
    node_bin = shutil.which("node")
    assert node_bin is not None
    static_dir = Path(__file__).resolve().parent.parent / "static"
    mon_js = (static_dir / "monitor.js").read_bytes()
    mon_html = (static_dir / "monitor.html").read_text(encoding="utf-8")

    chk_mon = subprocess.run(
        [node_bin, "--input-type=module", "--check"],
        input=mon_js,
        capture_output=True,
    )
    assert chk_mon.returncode == 0, f"static/monitor.js syntax error: {chk_mon.stderr.decode('utf-8', 'replace')}"

    js_ids = set(re.findall(r'(?:getElementById|\$)\(\s*["\']([^"\']+)["\']\s*\)', mon_js.decode("utf-8")))
    html_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', mon_html))
    missing_ids = js_ids - html_ids
    assert not missing_ids, f"IDs referenced in monitor.js missing from monitor.html: {sorted(missing_ids)}"


def test_xteink_x4pro_4views_summary_machine_action_and_firmware_contract(tmp_path: Path):
    """
    Regression suite (#102, #103, #104, #105, updated for #109-#112 6-view v2 contract):
    1. All 6 `800x480` 1-bit e-ink views (`overview`, `clock`, `tools`, `ops`, `preview`, `control`) via
       `/api/monitor/eink.bin` (48,000B MSB-first) and `/api/monitor/eink.png`, query params
       (`view`, `bat`, `bat_mv`, `chg`, `sel_op`, `show_pos`), 6-tab bar inversion at `y=[436..480)`,
       pure-NumPy PNG thumbnail Bayer dithering, and `X-Z1-State`/`X-Z1-Tool-Wait`/`X-Z1-Tool-Count`/`X-Z1-Op-Count` headers.
    2. `/api/monitor/summary` <1.2 KB JSON schema & type parity with `xteink_firmware/src/main.cpp`.
    3. `/api/monitor/machine-action` (`hold` / `resume`) across Disconnected (409), invalid (400),
       Demo mode (Hold/Resume + tool swap resume), and Live loopback TCP `0xA1` `'!'`/`'~'` frames.
    4. `xteink_firmware/` source/config/PlatformIO artifact integrity & `static/monitor.{html,js}`
       6-view switcher + 100% DOM ID parity.
    """
    import re
    import socket
    import threading
    from z1_monitor.app import create_app
    from z1_monitor.displays.xteink_eink import (
        EINK_HEIGHT,
        EINK_RAW_BYTES,
        EINK_WIDTH,
        TAB_X,
        VALID_EINK_VIEWS,
        decode_png_grayscale_numpy,
        render_eink_canvas,
    )
    from z1_monitor.core.protocol import (
        FRAME_ABORT_CMD,
        FRAME_RESUME_CMD,
        FRAME_SUSPEND_CMD,
        PTYPE_STATUS_RES,
        build_frame,
    )
    from z1_monitor.core.service import MONITOR_SERVICE, MonitorService, _build_builtin_demo_nc

    # Verify pure-NumPy RFC-2083 PNG grayscale decoder on an 800x600 RGBA PNG thumbnail
    rgba_png = _make_synthetic_rgba_thumbnail_png(800, 600)
    luma = decode_png_grayscale_numpy(rgba_png)
    assert luma is not None
    assert luma.shape == (600, 800)
    assert luma.dtype == np.float32
    assert 0.0 <= float(luma.min()) < float(luma.max()) <= 1.0

    demo_fname, _ = _build_builtin_demo_nc()
    t2_svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "t2_uploads")
    client = TestClient(create_app(service=t2_svc))
    try:
        # Ensure clean disconnected state first
        t2_svc.disconnect()
        t2_svc.stop_demo()
        t2_svc.select_job(demo_fname)

        # Disconnected headers & 409/400 machine-action guards
        r_disc_bin = client.get("/api/monitor/eink.bin?view=overview")
        assert r_disc_bin.status_code == 200
        assert len(r_disc_bin.content) == EINK_RAW_BYTES == 48_000
        assert r_disc_bin.headers.get("X-Z1-State") == "Disconnected"
        assert r_disc_bin.headers.get("X-Z1-Tool-Wait") == "0"
        assert r_disc_bin.headers.get("X-Z1-Tool-Count") == "3"
        assert r_disc_bin.headers.get("X-Z1-Op-Count") == "4"

        r_act_409 = client.post("/api/monitor/machine-action", json={"action": "hold"})
        assert r_act_409.status_code == 409
        r_act_400 = client.post("/api/monitor/machine-action", json={"action": "jog_z"})
        assert r_act_400.status_code == 400

        # Start Demo simulator -> State="Run", then freeze clock (`pause`) during HTTP bin/png pixel comparison
        r_start = client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 1.0})
        assert r_start.status_code == 200
        r_run_hdr = client.get("/api/monitor/eink.bin?view=overview")
        assert r_run_hdr.headers.get("X-Z1-State") == "Run"
        assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": 18.0}).status_code == 200
        assert client.post("/api/monitor/demo", json={"action": "pause"}).status_code == 200

        # --- 1. Verify all 7 E-Ink Views (`eink.bin` & `eink.png`), 7-Tab Bar & Query Params ---
        assert VALID_EINK_VIEWS == ("overview", "clock", "tools", "ops", "preview", "camera", "control")
        assert TAB_X == (0, 114, 228, 342, 457, 571, 685, 800)
        bin_by_view = {}
        for tab_idx, vname in enumerate(VALID_EINK_VIEWS):
            q = f"view={vname}&bat=84&bat_mv=4060&chg=1&sel_op=1"
            rb = client.get(f"/api/monitor/eink.bin?{q}")
            rp = client.get(f"/api/monitor/eink.png?{q}")
            assert rb.status_code == 200 and rp.status_code == 200
            assert len(rb.content) == 48_000
            for resp in (rb, rp):
                assert resp.headers.get("X-Eink-Width") == "800"
                assert resp.headers.get("X-Eink-Height") == "480"
                assert resp.headers.get("X-Eink-Format") == "1bit-msb-white1"
                assert resp.headers.get("X-Z1-State") == "Pause"
                assert resp.headers.get("X-Z1-Tool-Wait") == "0"
                assert resp.headers.get("X-Z1-Tool-Count") == "3"
                assert resp.headers.get("X-Z1-Op-Count") == "4"

            bin_by_view[vname] = rb.content
            unpacked = np.unpackbits(np.frombuffer(rb.content, dtype=np.uint8), bitorder="big").reshape(
                EINK_HEIGHT, EINK_WIDTH
            )
            with Image.open(io.BytesIO(rp.content)) as pim:
                assert pim.size == (800, 480)
                parr = (np.asarray(pim) > 0).astype(np.uint8)
            assert np.array_equal(unpacked, parr), f"eink.bin vs eink.png pixel mismatch on view={vname}"

            # Bottom touch tab bar at y=[436..480) across TAB_X = [0, 114, 228, 342, 457, 571, 685, 800]
            for t_i in range(len(VALID_EINK_VIEWS)):
                tx0, tx1 = TAB_X[t_i] + 6, TAB_X[t_i + 1] - 6
                tab_patch = unpacked[440:476, tx0:tx1]
                white_frac = float(tab_patch.mean())
                if t_i == tab_idx:
                    assert white_frac < 0.45, f"Active tab {t_i} ({vname}) should be inverted black, got {white_frac:.2f}"
                else:
                    assert white_frac > 0.65, f"Inactive tab {t_i} ({vname}) should be white, got {white_frac:.2f}"

        assert client.post("/api/monitor/demo", json={"action": "resume"}).status_code == 200

        # All 7 views must render distinct 800x480 framebuffers
        assert len(set(bin_by_view.values())) == len(VALID_EINK_VIEWS)

        # Battery badge in shared top header (`HEADER_BATTERY_RECT`) & `sel_op` row highlight in `overview` and `ops`
        st_snap = client.get("/api/monitor/status").json()
        cv_no_bat = render_eink_canvas(st_snap, view="control", bat=-1, chg=0, sel_op=-1)
        cv_with_bat = render_eink_canvas(st_snap, view="control", bat=84, chg=1, sel_op=-1)
        assert not np.array_equal(cv_no_bat[4:40, 706:794], cv_with_bat[4:40, 706:794])

        cv_ov_none = render_eink_canvas(st_snap, view="overview", bat=84, chg=1, sel_op=-1)
        cv_ov_sel1 = render_eink_canvas(st_snap, view="overview", bat=84, chg=1, sel_op=1)
        assert not np.array_equal(cv_ov_none[300:430, :], cv_ov_sel1[300:430, :])

        cv_ops_none = render_eink_canvas(st_snap, view="ops", bat=84, chg=0, sel_op=-1)
        cv_ops_sel2 = render_eink_canvas(st_snap, view="ops", bat=84, chg=0, sel_op=2)
        assert not np.array_equal(cv_ops_none[50:426, :], cv_ops_sel2[50:426, :])

        # --- 2. `/api/monitor/summary` Schema & Size Parity with `xteink_firmware/src/main.cpp` ---
        r_sum = client.get("/api/monitor/summary")
        assert r_sum.status_code == 200
        assert len(r_sum.content) < 1200, f"Expected summary JSON < 1.2 KB, got {len(r_sum.content)} B"
        sdoc = r_sum.json()
        expected_types = {
            "m": bool,
            "st": str,
            "t": int,
            "t_name": str,
            "tt": int,
            "rpm": int,
            "ov": int,
            "sov": int,
            "pct": int,
            "elap": int,
            "rem": int,
            "job": str,
            "op": str,
            "tc_wait": bool,
            "tc_has": bool,
            "tc_eta": int,
            "tc_t": int,
            "tc_name": str,
            "tc_left": int,
            "wx": (int, float),
            "wy": (int, float),
            "wz": (int, float),
            "stock_d": (int, float),
            "tools": list,
            "ops": list,
        }
        for k, typ in expected_types.items():
            assert k in sdoc, f"Missing summary key '{k}' required by xteink_firmware"
            assert isinstance(sdoc[k], typ), f"Summary key '{k}' expected {typ}, got {type(sdoc[k])}"
        assert 1 <= len(sdoc["tools"]) <= 8
        for t_item in sdoc["tools"]:
            assert isinstance(t_item["t"], str) and t_item["t"].startswith("T")
            assert isinstance(t_item["name"], str)
            assert isinstance(t_item["eta"], str)
            assert t_item["st"] in (0, 1, 2)
        assert 1 <= len(sdoc["ops"]) <= 10
        for op_item in sdoc["ops"]:
            assert isinstance(op_item["t"], int)
            assert isinstance(op_item["name"], str)
            assert isinstance(op_item["eta"], int)
            assert isinstance(op_item["done"], bool)
            assert isinstance(op_item["active"], bool)

        # --- 3. Demo `machine-action` (`hold` -> `resume`, and `Tool` wait -> `resume`) ---
        r_hold = client.post("/api/monitor/machine-action", json={"action": "hold"})
        assert r_hold.status_code == 200
        assert r_hold.json()["machine"]["state"] == "Hold"

        r_res = client.post("/api/monitor/machine-action", json={"action": "resume"})
        assert r_res.status_code == 200
        assert r_res.json()["machine"]["state"] == "Run"

        r_jmp = client.post("/api/monitor/demo", json={"action": "jump_next_tool"})
        assert r_jmp.status_code == 200
        r_m6_bin = client.get("/api/monitor/eink.bin?view=clock")
        assert r_m6_bin.headers.get("X-Z1-State") == "Tool"
        assert r_m6_bin.headers.get("X-Z1-Tool-Wait") == "1"

        r_res_m6 = client.post("/api/monitor/machine-action", json={"action": "resume"})
        assert r_res_m6.status_code == 200
        assert r_res_m6.json()["machine"]["state"] == "Run"
        assert r_res_m6.json()["machine"]["active_tool"] == 2
    finally:
        t2_svc.stop_demo()
        t2_svc.select_job(demo_fname)
        t2_svc.shutdown()

    # --- 3b. Live TCP :2222 `machine_action` (`0xA1` `'!'` & `'~'`) on Ephemeral Loopback Socket ---
    rx_wire = bytearray()
    rx_done = threading.Event()
    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(1)
    mock_port = srv_sock.getsockname()[1]
    assert mock_port not in (8420, 8421) and mock_port != 82

    def _mock_z1_peer():
        srv_sock.settimeout(3.0)
        try:
            conn_s, _ = srv_sock.accept()
            with conn_s:
                conn_s.settimeout(2.0)
                conn_s.sendall(build_frame(PTYPE_STATUS_RES, b"<Run|MPos:0,0,0|WPos:1.5,-2.0,-0.3|F:300,300,100|S:12000,12000,100|T:1,0,-1>"))
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline and (
                    FRAME_SUSPEND_CMD not in rx_wire
                    or FRAME_RESUME_CMD not in rx_wire
                    or FRAME_ABORT_CMD not in rx_wire
                ):
                    try:
                        chunk = conn_s.recv(256)
                        if not chunk:
                            break
                        rx_wire.extend(chunk)
                    except socket.timeout:
                        break
                rx_done.set()
        finally:
            srv_sock.close()

    peer_t = threading.Thread(target=_mock_z1_peer, daemon=True)
    peer_t.start()
    iso_svc = MonitorService(start_discovery=False)
    try:
        iso_svc.connect("127.0.0.1", port=mock_port, auto_reconnect=False)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and not iso_svc.tcp_client.connected:
            time.sleep(0.02)
        assert iso_svc.tcp_client.connected is True
        assert iso_svc.machine_action("hold") == {"ok": True, "action": "hold", "mode": "live"}
        assert iso_svc.machine_action("resume") == {"ok": True, "action": "resume", "mode": "live"}
        assert iso_svc.machine_action("abort") == {"ok": True, "action": "abort", "mode": "live"}
        rx_done.wait(timeout=2.0)
        assert FRAME_SUSPEND_CMD in rx_wire
        assert FRAME_RESUME_CMD in rx_wire
        assert FRAME_ABORT_CMD in rx_wire
    finally:
        iso_svc.disconnect()
        peer_t.join(timeout=2.0)

    # --- 4. `xteink_firmware/` Source, Config & Compiled `.pio` Artifact Integrity ---
    repo_root = Path(__file__).resolve().parent.parent
    fw_dir = repo_root / "devices" / "xteink_firmware"
    required_fw_files = [
        "platformio.ini",
        "partitions.csv",
        "z1_monitor.example.json",
        "crosspoint_dualboot_patch.diff",
        "README.md",
        "src/main.cpp",
        "src/epd_ssd1677.h",
        "src/input_xteink.h",
        "src/config_store.h",
        "src/ota_switch.h",
    ]
    for rel_path in required_fw_files:
        fpath = fw_dir / rel_path
        assert fpath.is_file() and fpath.stat().st_size > 0, f"Missing or empty firmware file: {rel_path}"

    cfg_example = json.loads((fw_dir / "z1_monitor.example.json").read_text(encoding="utf-8"))
    assert cfg_example["port"] == 8421
    assert cfg_example["allow_machine_actions"] is False
    assert "host" in cfg_example and cfg_example.get("poll_sec") == 30

    pio_ini = (fw_dir / "platformio.ini").read_text(encoding="utf-8")
    for env_sec in ("[env:x4pro]", "[env:x4c]", "[env:x4]"):
        assert env_sec in pio_ini
    assert "ArduinoJson" in pio_ini and "partitions.csv" in pio_ini

    main_cpp = (fw_dir / "src/main.cpp").read_text(encoding="utf-8")
    shared_layout_h = (repo_root / "devices" / "shared" / "z1_touch_layout.h").read_text(encoding="utf-8")
    assert "z1_touch_layout.h" in main_cpp
    fw_combined = main_cpp + "\n" + shared_layout_h
    for token in (
        "/api/monitor/eink.bin",
        "/api/monitor/summary",
        "/api/monitor/machine-action",
        "X-Z1-State",
        "X-Z1-Tool-Wait",
        "X-Z1-Tool-Count",
        "X-Z1-Op-Count",
        "show_pos=",
        '"overview"',
        '"clock"',
        '"tools"',
        '"ops"',
        '"preview"',
        '"control"',
    ):
        assert token in fw_combined, f"Expected '{token}' in xteink_firmware/src/main.cpp or devices/shared/z1_touch_layout.h"

    for env_name in ("x4pro", "x4c", "x4"):
        fw_bin_path = fw_dir / ".pio" / "build" / env_name / "firmware.bin"
        if not fw_bin_path.is_file():
            continue
        fw_bytes = fw_bin_path.read_bytes()
        assert len(fw_bytes) > 200_000
        assert fw_bytes[0] == 0xE9, f"Expected ESP32 magic 0xE9 in {env_name}/firmware.bin"
        marker = f"CROSSPOINT-BOARD-V1:{env_name};".encode("ascii")
        assert marker in fw_bytes, f"Missing {marker!r} in {env_name}/firmware.bin"

    # --- 5. `static/monitor.html` & `static/monitor.js` 6-View Companion Switcher + DOM Parity ---
    static_dir = repo_root / "static"
    mon_js_text = (static_dir / "monitor.js").read_text(encoding="utf-8")
    mon_html_text = (static_dir / "monitor.html").read_text(encoding="utf-8")
    js_ids = set(re.findall(r'(?:getElementById|\$)\(\s*["\']([^"\']+)["\']\s*\)', mon_js_text))
    html_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', mon_html_text))
    assert len(js_ids) >= 95 and len(html_ids) >= 95
    assert not (js_ids - html_ids), f"Missing IDs in monitor.html: {sorted(js_ids - html_ids)}"
    html_eink_views = re.findall(r'data-eink-view=["\']([^"\']+)["\']', mon_html_text)
    assert tuple(html_eink_views) == VALID_EINK_VIEWS + ("sleep",)


def test_z1_sd_download_6view_calm_eink_clean_ui_and_firmware_v2(tmp_path):
    """
    End-to-end regression suite (#109, #110, #111, #112):
    1. Makera Z1 SD File Listing (`GET /api/monitor/sd-files`), `.NC` Download
       (`POST /api/monitor/sd-download`), and Local Attachment Export
       (`GET /api/monitor/jobs/{filename}/raw`) in Disconnected (409), Demo mode, AND against a
       loopback mock Z1 TCP `:2222` server speaking the real `0xA2`/`0x83`/`0x84` + `0xB0..0xB6`
       wire protocol (including multi-block chunking, `0xB6` retry recovery, MD5 verification,
       `0xB5` busy rejection -> 409, and clean `job.title` extraction never ending in `.nc`).
    2. 6-View `800x480` E-Ink Renderer (`overview`, `clock`, `tools`, `ops`, `preview`, `control` +
       legacy aliases `checklist`==`tools`, `xymap`==`preview`, `actions`==`control`), 6-tab bar
       inversion `[0, 133, 267, 400, 533, 667, 800]`, static `preview` (`show_pos=0` bit-identical
       under changing `wpos`/`rpm`/`feed` vs `show_pos=1` crosshair), calm top bar (`y=[0..44)`
       bit-identical under changing live `rpm`/`feed` at 100% overrides, updating on `spindle_override_pct`
       `100`->`120`), `tools` vs `ops` schedule collapse, `(x+y)%2` stipple grey on completed rows,
       `control` left-box vertical border integrity (`x=[18..392)` with zero overflow past `x=392`),
       and zero `"M6"` strings in CrossPoint `/catalog.json` & `/detail`.
    3. Web Monitor Frontend (`static/monitor.{html,css,js}` + `static/app.js` `node --check`, 100%
       DOM ID parity, no `"Concurrent Monitoring Ready"`, zero `"M6"` strings, collapsed
       `<details id="demoSimDrawer">`, and 6 `[data-eink-view]` tabs).
    4. Xteink X4 Pro / X4 firmware v2 6-view contract, zero `"M6"` UI strings, and compiled
       `.pio/build/{x4pro,x4c,x4}/firmware.bin` artifacts (`0xE9` magic + `CROSSPOINT-BOARD-V1`).
    """
    import copy
    import hashlib
    import re
    import shutil
    import socket
    import struct
    import subprocess
    import threading

    from fastapi import FastAPI
    from z1_monitor.displays.xteink_eink import (
        EINK_HEIGHT,
        EINK_RAW_BYTES,
        EINK_WIDTH,
        TAB_X,
        VALID_EINK_VIEWS,
        render_eink_canvas,
    )
    from z1_monitor.core.protocol import (
        FrameStreamDecoder,
        PTYPE_CTRL_MULTI,
        PTYPE_CTRL_SINGLE,
        PTYPE_FILE_CAN,
        PTYPE_FILE_DATA,
        PTYPE_FILE_END,
        PTYPE_FILE_MD5,
        PTYPE_FILE_RETRY,
        PTYPE_FILE_START,
        PTYPE_FILE_VIEW,
        PTYPE_LOAD_FINISH,
        PTYPE_LOAD_INFO,
        PTYPE_NORMAL_INFO,
        PTYPE_STATUS_RES,
        build_frame,
    )
    from z1_monitor.router import create_monitor_router
    from z1_monitor.core.service import MonitorService, _build_builtin_demo_nc

    builtin_demo_fname, _ = _build_builtin_demo_nc()
    # Isolated MonitorService + FastAPI app so tests never touch port 8421 or global `.z1_monitor_cache`
    uploads_dir = tmp_path / "monitor_uploads"
    iso_svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir, auto_sd_download=False)
    iso_app = FastAPI()
    iso_app.include_router(create_monitor_router(iso_svc))
    client = TestClient(iso_app)

    # =========================================================================
    # 1A. Disconnected Guards & Demo Mode SD Listing / Download / Raw Export
    # =========================================================================
    r_sd_disc = client.get("/api/monitor/sd-files")
    assert r_sd_disc.status_code == 409
    assert r_sd_disc.json()["ok"] is False

    r_dl_disc = client.post("/api/monitor/sd-download", json={"path": "/sd/gcodes/liberty_reverse_40mm.nc"})
    assert r_dl_disc.status_code == 409
    assert r_dl_disc.json()["ok"] is False

    r_raw_404 = client.get("/api/monitor/jobs/does_not_exist_999.nc/raw")
    assert r_raw_404.status_code == 404

    # Start Demo mode and verify virtual SD listing + download + raw `.nc` attachment
    assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 1.0}).status_code == 200
    assert client.post("/api/monitor/sd-download", json={"path": "../outside.nc"}).status_code == 400
    assert client.post("/api/monitor/sd-download", json={"path": "   "}).status_code == 400
    assert client.post("/api/monitor/sd-download", json={"path": "/sd/gcodes/missing_on_sd.nc"}).status_code == 409

    r_sd_demo = client.get("/api/monitor/sd-files")
    assert r_sd_demo.status_code == 200
    sd_demo_json = r_sd_demo.json()
    assert sd_demo_json["ok"] is True
    assert sd_demo_json["mode"] == "demo"
    demo_sd_names = {f["name"]: f for f in sd_demo_json["files"]}
    assert builtin_demo_fname in demo_sd_names
    assert "liberty_reverse_40mm.nc" in demo_sd_names
    assert demo_sd_names[builtin_demo_fname]["is_active"] is True
    assert demo_sd_names["liberty_reverse_40mm.nc"]["already_loaded"] is False

    r_dl_demo = client.post(
        "/api/monitor/sd-download",
        json={"path": "/sd/gcodes/liberty_reverse_40mm.nc", "select": True},
    )
    assert r_dl_demo.status_code == 200
    dl_demo_json = r_dl_demo.json()
    assert dl_demo_json["ok"] is True
    assert dl_demo_json["filename"] == "liberty_reverse_40mm.nc"
    assert dl_demo_json["job_title"] == "Liberty Eagle 40mm - REVERSE"
    assert not dl_demo_json["job_title"].lower().endswith(".nc")
    assert dl_demo_json["status"]["job"]["filename"] == "liberty_reverse_40mm.nc"
    assert dl_demo_json["status"]["job"]["title"] == "Liberty Eagle 40mm - REVERSE"
    assert (uploads_dir / "liberty_reverse_40mm.nc").is_file()

    r_raw_demo = client.get("/api/monitor/jobs/liberty_reverse_40mm.nc/raw")
    assert r_raw_demo.status_code == 200
    assert "text/plain" in r_raw_demo.headers.get("content-type", "")
    cdisp_demo = r_raw_demo.headers.get("content-disposition", "")
    assert "attachment" in cdisp_demo and "liberty_reverse_40mm.nc" in cdisp_demo
    assert b"; Program  : Liberty Eagle 40mm - REVERSE" in r_raw_demo.content
    assert r_raw_demo.content == (uploads_dir / "liberty_reverse_40mm.nc").read_bytes()

    assert client.post("/api/monitor/demo", json={"action": "stop"}).status_code == 200

    # =========================================================================
    # 1B. Live Loopback Mock Z1 TCP `:2222` Server (SD List + Multi-Block Download)
    # =========================================================================
    # Build a >20 KB multi-block `.nc` file (3 x 8192B blocks) with 4 ops across 3 tools
    nc_lines = [
        "; CoinCAM G-code Export",
        "; Program  : Sovereign Lion 38mm - OBVERSE",
        "; Stock    : Ø38.0mm x 3.2mm",
        ";@MKR|MAXFEED|3000",
        ";@MKR|TIME|seconds=540.0",
        ";@MKR|TOOL|number=1|diameter=3.175|name=3.175mm (1/8\") Flat Endmill (Metal)",
        ";@MKR|TOOL|number=2|diameter=1.000|name=3.175*1.0*3mm Ball Nose (Metal)",
        ";@MKR|TOOL|number=3|diameter=0.100|name=3.175*0.1mm*15deg Engraving V-Bit",
        ";@MKR|TOOLPATH|number=1|tool_number=1|Face Blank Top",
        ";@MKR|TOOLPATH|number=2|tool_number=1|Adaptive Pocket Clearing",
        ";@MKR|TOOLPATH|number=3|tool_number=2|3D Lion Relief Finishing",
        ";@MKR|TOOLPATH|number=4|tool_number=3| Rim Legend Micro Engraving",
        "G21 G90 G17",
        "T1 M6",
        "S12000 M3",
        ";@MKR|TOOLPATH_START|number=1|name=Face Blank Top",
    ]
    for i in range(220):
        x_pos = -15.0 + (i % 30) * 1.0
        y_pos = -12.0 + (i // 30) * 3.0
        nc_lines.append(f"G1 X{x_pos:.3f} Y{y_pos:.3f} Z-0.100 F650.0")
    nc_lines.append(";@MKR|TOOLPATH_END|number=1")
    nc_lines.append(";@MKR|TOOLPATH_START|number=2|name=[T1] Adaptive Pocket Clearing")
    for i in range(220):
        x_pos = -14.0 + (i % 28) * 1.0
        y_pos = -11.0 + (i // 28) * 2.8
        nc_lines.append(f"G1 X{x_pos:.3f} Y{y_pos:.3f} Z-0.450 F520.0")
    nc_lines.append(";@MKR|TOOLPATH_END|number=2")
    nc_lines.append("T2 M6")
    nc_lines.append(";@MKR|TOOLPATH_START|number=3|name=[T2] 3D Lion Relief Finishing")
    for i in range(220):
        x_pos = -13.0 + (i % 25) * 1.05
        y_pos = -10.0 + (i // 25) * 2.5
        nc_lines.append(f"G1 X{x_pos:.3f} Y{y_pos:.3f} Z-0.620 F420.0")
    nc_lines.append(";@MKR|TOOLPATH_END|number=3")
    nc_lines.append("T3 M6")
    nc_lines.append(";@MKR|TOOLPATH_START|number=4|name=[T3] Rim Legend Micro Engraving")
    for i in range(160):
        x_pos = -12.0 + (i % 20) * 1.2
        y_pos = -9.0 + (i // 20) * 2.2
        nc_lines.append(f"G1 X{x_pos:.3f} Y{y_pos:.3f} Z-0.680 F280.0")
    nc_lines.append(";@MKR|TOOLPATH_END|number=4")
    nc_lines.append("M5")
    nc_lines.append("M30")
    live_nc_bytes = ("\r\n".join(nc_lines) + "\r\n").encode("utf-8")
    assert len(live_nc_bytes) > 18_000  # Guarantees 3 blocks at 8192 B/block

    # Second SD file without `; Program :` header to verify clean extension-stripped stem fallback
    plain_nc_bytes = (
        b"G21 G90\nT1 M6\nG0 X0 Y0 Z5\nG1 Z-0.2 F200\nG1 X10 Y0 F400\nG1 X10 Y10 F400\nM5\nM30\n"
    )
    mock_sd_files = {
        "/sd/gcodes/medallion_multi_block.nc": live_nc_bytes,
        "/sd/gcodes/eagle_crest_2026.nc": plain_nc_bytes,
    }

    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(1)
    mock_port = srv_sock.getsockname()[1]
    assert mock_port not in (8420, 8421, 82)
    stop_peer = threading.Event()
    retry_injected = {"done": False}
    ctrl_multi_rx: list[bytes] = []
    file_start_rx: list[bytes] = []

    def _mock_z1_sd_server():
        srv_sock.settimeout(4.0)
        try:
            conn_s, _ = srv_sock.accept()
        except socket.timeout:
            srv_sock.close()
            return
        decoder = FrameStreamDecoder()
        active_dl_bytes = b""
        block_size = 8192
        try:
            with conn_s:
                conn_s.settimeout(0.25)
                conn_s.sendall(
                    build_frame(
                        PTYPE_STATUS_RES,
                        b"<Run|MPos:0,0,0|WPos:2.50,-1.75,-0.45|F:520,520,100|S:12000,12000,100|T:1,0,-1|P:310,36.0,145>",
                    )
                )
                while not stop_peer.is_set():
                    try:
                        chunk = conn_s.recv(4096)
                        if not chunk:
                            break
                    except socket.timeout:
                        continue
                    for fr in decoder.feed(chunk):
                        if fr.ptype == PTYPE_CTRL_SINGLE and fr.payload == b"?":
                            conn_s.sendall(
                                build_frame(
                                    PTYPE_STATUS_RES,
                                    b"<Run|MPos:0,0,0|WPos:2.50,-1.75,-0.45|F:520,520,100|S:12000,12000,100|T:1,0,-1|P:310,36.0,145>",
                                )
                            )
                        elif fr.ptype == PTYPE_CTRL_MULTI:
                            ctrl_multi_rx.append(fr.payload)
                            # Match MakeraZ1Firmware SerialConsole.cpp:192 + SimpleShell.cpp:426:
                            # ANY trailing/embedded \r or \n in 0xA2 fails shift_parameter() and emits Unsupported command!
                            if b"\r" in fr.payload or b"\n" in fr.payload:
                                conn_s.sendall(
                                    build_frame(
                                        PTYPE_NORMAL_INFO,
                                        b"error:Unsupported command - " + fr.payload + b"\n",
                                    )
                                )
                            elif fr.payload == b"progress":
                                conn_s.sendall(
                                    build_frame(
                                        PTYPE_NORMAL_INFO,
                                        b"file: /sd/gcodes/medallion_multi_block.nc, 36.0 % complete, elapsed time: 00:02:25, est time: 00:04:15\n",
                                    )
                                )
                            elif fr.payload == b"ls -s /sd/gcodes":
                                listing_chunk_1 = (
                                    f"medallion_multi_block.nc {len(live_nc_bytes)} 20261113221500\r\n"
                                    "readme_notes.txt 512 20261110090000\r\n"
                                ).encode("utf-8")
                                listing_chunk_2 = (
                                    f"eagle_crest_2026.nc {len(plain_nc_bytes)} 20261112183000\r\n"
                                    "busy_locked.nc 4096\r\n"
                                ).encode("utf-8")
                                conn_s.sendall(build_frame(PTYPE_LOAD_INFO, listing_chunk_1))
                                conn_s.sendall(build_frame(PTYPE_LOAD_INFO, listing_chunk_2))
                                conn_s.sendall(build_frame(PTYPE_LOAD_FINISH, b""))
                            else:
                                conn_s.sendall(
                                    build_frame(
                                        PTYPE_NORMAL_INFO,
                                        b"error:Unsupported command - " + fr.payload + b"\n",
                                    )
                                )
                        elif fr.ptype == PTYPE_FILE_START:
                            file_start_rx.append(fr.payload)
                            if not fr.payload.endswith(b"\n"):
                                conn_s.sendall(build_frame(PTYPE_FILE_CAN, b"PTYPE_FILE_START requires trailing LF"))
                                continue
                            dl_cmd = fr.payload[:-1].decode("utf-8", errors="replace")
                            req_path = dl_cmd.split(" ", 1)[1] if dl_cmd.startswith("download ") else ""
                            if req_path.endswith("busy_locked.nc") or req_path not in mock_sd_files:
                                conn_s.sendall(build_frame(PTYPE_FILE_CAN, b"SD file locked or missing"))
                            else:
                                active_dl_bytes = mock_sd_files[req_path]
                                md5_hex = hashlib.md5(active_dl_bytes).hexdigest().encode("ascii")
                                conn_s.sendall(build_frame(PTYPE_FILE_MD5, md5_hex))
                        elif fr.ptype == PTYPE_FILE_VIEW:
                            n_blocks = (len(active_dl_bytes) + block_size - 1) // block_size
                            conn_s.sendall(build_frame(PTYPE_FILE_VIEW, struct.pack(">IH", n_blocks, block_size)))
                        elif fr.ptype == PTYPE_FILE_DATA and len(fr.payload) >= 4:
                            (seq_num,) = struct.unpack(">I", fr.payload[:4])
                            # Inject one `0xB6` retry request on block 2 to exercise retry recovery
                            if seq_num == 2 and not retry_injected["done"]:
                                retry_injected["done"] = True
                                conn_s.sendall(build_frame(PTYPE_FILE_RETRY, struct.pack(">I", seq_num)))
                            else:
                                start_off = (seq_num - 1) * block_size
                                blk = active_dl_bytes[start_off : start_off + block_size]
                                conn_s.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", seq_num) + blk))
                        elif fr.ptype == PTYPE_FILE_END:
                            conn_s.sendall(build_frame(PTYPE_FILE_END, b""))
        finally:
            srv_sock.close()

    peer_thread = threading.Thread(target=_mock_z1_sd_server, daemon=True)
    peer_thread.start()
    try:
        r_conn = client.post(
            "/api/monitor/connect",
            json={"host": "127.0.0.1", "port": mock_port, "auto_reconnect": False},
        )
        assert r_conn.status_code == 200
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            st_live = client.get("/api/monitor/status").json()
            if (
                st_live["connection"]["connected"]
                and st_live["machine"]["sd_filename"] == "medallion_multi_block.nc"
            ):
                break
            time.sleep(0.05)
        assert st_live["connection"]["connected"] is True
        assert st_live["machine"]["sd_filename"] == "medallion_multi_block.nc"
        assert st_live["job"]["loaded"] is False
        assert st_live["job"]["source"] == "sd_live"

        # Live SD directory listing (`0xA2` `ls -s` -> `0x83` + `0x84`)
        r_ls = client.get("/api/monitor/sd-files")
        assert r_ls.status_code == 200
        ls_json = r_ls.json()
        assert ls_json["ok"] is True
        assert ls_json["mode"] == "live"
        by_name = {f["name"]: f for f in ls_json["files"]}
        assert "readme_notes.txt" not in by_name  # Non-G-code filtered out
        assert set(by_name.keys()) == {"medallion_multi_block.nc", "eagle_crest_2026.nc", "busy_locked.nc"}
        assert by_name["medallion_multi_block.nc"]["size_bytes"] == len(live_nc_bytes)
        assert by_name["medallion_multi_block.nc"]["is_active"] is True

        # Rejected SD transfer (`0xB5` PTYPE_FILE_CAN) -> HTTP 409
        r_rej = client.post("/api/monitor/sd-download", json={"path": "/sd/gcodes/busy_locked.nc"})
        assert r_rej.status_code == 409
        assert r_rej.json()["ok"] is False

        # Fallback `job.title` when `.nc` has NO `; Program :` header -> stripped stem, never `.nc`
        r_dl_plain = client.post(
            "/api/monitor/sd-download",
            json={"path": "/sd/gcodes/eagle_crest_2026.nc", "select": True},
        )
        assert r_dl_plain.status_code == 200
        plain_title = r_dl_plain.json()["job_title"]
        assert plain_title == "eagle_crest_2026"
        assert not plain_title.lower().endswith(".nc")

        # Multi-block SD `.nc` download (`0xB0`->`0xB1`->`0xB2`->3x`0xB3` w/ `0xB6` retry->`0xB4` + MD5 check)
        r_dl_live = client.post(
            "/api/monitor/sd-download",
            json={"path": "/sd/gcodes/medallion_multi_block.nc", "select": True},
        )
        assert r_dl_live.status_code == 200
        dl_live = r_dl_live.json()
        assert retry_injected["done"] is True
        assert dl_live["ok"] is True
        assert dl_live["filename"] == "medallion_multi_block.nc"
        assert dl_live["size_bytes"] == len(live_nc_bytes)
        assert dl_live["job_title"] == "Sovereign Lion 38mm - OBVERSE"
        assert not dl_live["job_title"].lower().endswith(".nc")
        assert dl_live["status"]["job"]["loaded"] is True
        assert dl_live["status"]["job"]["source"] == "sd_download"
        assert dl_live["status"]["job"]["title"] == "Sovereign Lion 38mm - OBVERSE"

        # Download raw `.nc` locally via `GET /api/monitor/jobs/{filename}/raw`
        r_raw_live = client.get("/api/monitor/jobs/medallion_multi_block.nc/raw")
        assert r_raw_live.status_code == 200
        assert r_raw_live.content == live_nc_bytes
        cdisp_live = r_raw_live.headers.get("content-disposition", "")
        assert "attachment" in cdisp_live and "medallion_multi_block.nc" in cdisp_live

        # Verify exact wire framing: 0xA2 payloads carry zero \r/\n while 0xB0 payloads end with \n
        assert ctrl_multi_rx == [b"progress", b"ls -s /sd/gcodes"]
        assert len(file_start_rx) == 3
        assert all(p.endswith(b"\n") and p.startswith(b"download /sd/gcodes/") for p in file_start_rx)
    finally:
        stop_peer.set()
        iso_svc.disconnect()
        peer_thread.join(timeout=2.0)

    # =========================================================================
    # 2. 6-View `800x480` E-Ink Renderer, Static Preview, Calm Top Bar & Stipple
    # =========================================================================
    iso_svc.select_job(_build_builtin_demo_nc()[0])
    assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 1.0}).status_code == 200
    # Seek to 58%: T1 (2 ops: Face Blank Top + Adaptive Roughing) is completed; T2 (3D Relief Finishing) is active!
    assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": 58.0}).status_code == 200
    assert client.post("/api/monitor/demo", json={"action": "pause"}).status_code == 200

    # 2A. Canonical 6 views + legacy aliases (`checklist`==`tools`, `xymap`==`preview`, `actions`==`control`)
    raw_by_view = {}
    for tab_idx, vname in enumerate(VALID_EINK_VIEWS):
        rb = client.get(f"/api/monitor/eink.bin?view={vname}&bat=78&chg=0")
        rp = client.get(f"/api/monitor/eink.png?view={vname}&bat=78&chg=0")
        assert rb.status_code == 200 and rp.status_code == 200
        assert len(rb.content) == EINK_RAW_BYTES == 48_000
        assert rb.headers.get("X-Z1-Tool-Count") == "3"
        assert rb.headers.get("X-Z1-Op-Count") == "4"
        raw_by_view[vname] = rb.content

        arr_bin = np.unpackbits(np.frombuffer(rb.content, dtype=np.uint8), bitorder="big").reshape(
            EINK_HEIGHT, EINK_WIDTH
        )
        with Image.open(io.BytesIO(rp.content)) as pim:
            arr_png = (np.asarray(pim) > 0).astype(np.uint8)
        assert np.array_equal(arr_bin, arr_png), f"Bit-exact parity failed on view={vname}"

        # Verify 7-tab bar inversion at `y = [436..480)` across `TAB_X = [0, 114, 228, 342, 457, 571, 685, 800]`
        for t_i in range(len(VALID_EINK_VIEWS)):
            tx0, tx1 = TAB_X[t_i] + 6, TAB_X[t_i + 1] - 6
            white_frac = float(arr_bin[440:476, tx0:tx1].mean())
            if t_i == tab_idx:
                assert white_frac < 0.45
            else:
                assert white_frac > 0.65

    assert len(set(raw_by_view.values())) == len(VALID_EINK_VIEWS)

    for alias_name, canonical_name in (("checklist", "tools"), ("xymap", "preview"), ("actions", "control")):
        r_alias = client.get(f"/api/monitor/eink.bin?view={alias_name}&bat=78&chg=0")
        assert r_alias.status_code == 200
        assert r_alias.content == raw_by_view[canonical_name], f"Legacy alias {alias_name} != {canonical_name}"

    # Verify HTTP `show_pos=0` default vs `show_pos=1` crosshair on `view=preview`
    r_prev_default = client.get("/api/monitor/eink.bin?view=preview")
    r_prev_pos0 = client.get("/api/monitor/eink.bin?view=preview&show_pos=0")
    r_prev_pos1 = client.get("/api/monitor/eink.bin?view=preview&show_pos=1")
    assert r_prev_default.content == r_prev_pos0.content
    assert r_prev_pos0.content != r_prev_pos1.content

    st_base = client.get("/api/monitor/status").json()

    # 2B. Static `preview` (`show_pos=0`): changing `wpos`, `rpm`, or `feed` produces BIT-IDENTICAL 800x480 pixels!
    st_prev_a = copy.deepcopy(st_base)
    st_prev_b = copy.deepcopy(st_base)
    st_prev_a["machine"].update({"wpos": [0.0, 0.0, 0.0], "rpm": 0.0, "feed_cur": 0.0, "feed_req": 0.0})
    st_prev_b["machine"].update({"wpos": [7.25, -6.40, -1.35], "rpm": 11985.0, "feed_cur": 742.0, "feed_req": 750.0})
    cv_prev_0a = render_eink_canvas(st_prev_a, view="preview", show_pos=0)
    cv_prev_0b = render_eink_canvas(st_prev_b, view="preview", show_pos=0)
    assert np.array_equal(cv_prev_0a, cv_prev_0b)
    cv_prev_1b = render_eink_canvas(st_prev_b, view="preview", show_pos=1)
    assert not np.array_equal(cv_prev_0b, cv_prev_1b)

    # 2C. Calm Top Bar (`y = [0..44)`): live `rpm` (`0` vs `9876`) & `feed` changes at 100% overrides produce BIT-IDENTICAL pixels!
    st_top_a = copy.deepcopy(st_base)
    st_top_b = copy.deepcopy(st_base)
    st_top_a["machine"].update(
        {"rpm": 0.0, "feed_cur": 0.0, "feed_req": 0.0, "feed_override_pct": 100.0, "spindle_override_pct": 100.0}
    )
    st_top_b["machine"].update(
        {
            "rpm": 9876.0,
            "feed_cur": 689.0,
            "feed_req": 700.0,
            "feed_override_pct": 100.0,
            "spindle_override_pct": 100.0,
        }
    )
    for vname in VALID_EINK_VIEWS:
        ca = render_eink_canvas(st_top_a, view=vname)
        cb = render_eink_canvas(st_top_b, view=vname)
        assert np.array_equal(ca[0:44, :], cb[0:44, :]), f"Top bar y=[0..44) changed with RPM/feed on view={vname}"

    st_top_sov = copy.deepcopy(st_top_a)
    st_top_sov["machine"]["spindle_override_pct"] = 120.0
    cv_top_100 = render_eink_canvas(st_top_a, view="overview")
    cv_top_120 = render_eink_canvas(st_top_sov, view="overview")
    assert not np.array_equal(cv_top_100[0:44, 550:800], cv_top_120[0:44, 550:800])

    # 2D. `tools` collapse vs `ops` full list + 1-bit `(x+y)%2` stipple grey on completed rows
    assert len(st_base["tools"]) == 3
    assert len(st_base["segments"]) == 4
    assert st_base["tools"][0]["tool_number"] == 1
    assert st_base["tools"][0]["op_count"] == 2
    assert st_base["tools"][0]["status"] == "completed"
    assert st_base["segments"][0]["status"] == "completed"
    for seg in st_base["segments"]:
        assert not seg["name"].startswith("[T"), f"Duplicate [T#] prefix leaked into op name: {seg['name']}"

    cv_tools = render_eink_canvas(st_base, view="tools")
    cv_ops = render_eink_canvas(st_base, view="ops")
    cv_ov = render_eink_canvas(st_base, view="overview")
    for vlabel, canv, y0, y1, x0, x1 in (
        ("tools_row0", cv_tools, 96, 134, 116, 680),
        ("ops_row0", cv_ops, 95, 112, 50, 660),
        ("overview_row0", cv_ov, 306, 322, 48, 660),
    ):
        patch = canv[y0:y1, x0:x1]
        yy, xx = np.mgrid[y0:y1, x0:x1]
        even_blacks = int(np.count_nonzero((patch == 0) & (((xx + yy) & 1) == 0)))
        odd_blacks = int(np.count_nonzero((patch == 0) & (((xx + yy) & 1) == 1)))
        horiz_alt = int(np.count_nonzero((patch[:, :-2] == 0) & (patch[:, 1:-1] == 1) & (patch[:, 2:] == 0)))
        assert even_blacks > 40, f"Expected stipple ink pixels in {vlabel}, got {even_blacks}"
        assert odd_blacks == 0, f"Stipple parity violated in {vlabel}: odd_blacks={odd_blacks}"
        assert horiz_alt > 15, f"Expected horizontal black/white alternation in {vlabel}, got {horiz_alt}"

    # 2E. `control` view left box (`x=[18..392), y=[56..424)`) border intact & zero text overflow past `x=392`
    st_ctrl = copy.deepcopy(st_base)
    st_ctrl["machine"]["wpos"] = [-123.456, -98.765, -45.678]
    st_ctrl["machine"]["mpos"] = [-223.456, -198.765, -145.678]
    cv_ctrl = render_eink_canvas(st_ctrl, view="control", bat=91, chg=1)
    assert np.all(cv_ctrl[56:424, 18:20] == 0), "Control left-box left vertical border broken"
    assert np.all(cv_ctrl[56:424, 390:392] == 0), "Control left-box right vertical border broken"
    assert np.all(cv_ctrl[56:424, 392:408] == 1), "Control left-box text overflowed past x=392 into gutter"

    # 2F. Summary fields (`sov`, `t_name`, `tools`, `ops`) & CrossPoint zero `"M6"` strings across all job states
    s_json = client.get("/api/monitor/summary").json()
    assert {"sov", "t_name", "tools", "ops"}.issubset(s_json.keys())
    assert not s_json["job"].lower().endswith(".nc")
    assert len(s_json["tools"]) == 3 and len(s_json["ops"]) == 4

    for pct_val, jump_tool in ((15.0, False), (None, True), (92.0, False)):
        if jump_tool:
            assert client.post("/api/monitor/demo", json={"action": "jump_next_tool"}).status_code == 200
        else:
            assert client.post("/api/monitor/demo", json={"action": "resume"}).status_code == 200
            assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": pct_val}).status_code == 200
            assert client.post("/api/monitor/demo", json={"action": "pause"}).status_code == 200
        cat_txt = client.get("/api/monitor/crosspoint/catalog.json").text
        det_txt = client.get("/api/monitor/crosspoint/detail").text
        assert re.search(r"\bM6\b", cat_txt, re.IGNORECASE) is None, f"M6 leaked in catalog.json: {cat_txt}"
        assert re.search(r"\bM6\b", det_txt, re.IGNORECASE) is None, f"M6 leaked in detail HTML: {det_txt}"

    assert client.post("/api/monitor/demo", json={"action": "stop"}).status_code == 200

    # =========================================================================
    # 3. Web Monitor Frontend (`static/monitor.{html,css,js}` + `static/app.js`)
    # =========================================================================
    repo_root = Path(__file__).resolve().parent.parent
    static_dir = repo_root / "static"
    node_bin = shutil.which("node")
    assert node_bin is not None

    for js_rel in ("monitor.js",):
        chk = subprocess.run(
            [node_bin, "--input-type=module", "--check"],
            input=(static_dir / js_rel).read_bytes(),
            capture_output=True,
        )
        assert chk.returncode == 0, f"Syntax error in static/{js_rel}: {chk.stderr.decode('utf-8', 'replace')}"

    mon_html = (static_dir / "monitor.html").read_text(encoding="utf-8")
    mon_js = (static_dir / "monitor.js").read_text(encoding="utf-8")
    mon_css = (static_dir / "monitor.css").read_text(encoding="utf-8")

    js_ids = set(re.findall(r'(?:getElementById|\$)\(\s*["\']([^"\']+)["\']\s*\)', mon_js))
    html_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', mon_html))
    assert not (js_ids - html_ids), f"DOM IDs missing in monitor.html: {sorted(js_ids - html_ids)}"
    for required_ui_id in (
        "btnBrowseCncFiles",
        "btnLoadActiveSdJob",
        "btnDownloadLocalNc",
        "cncFilesPanel",
        "cncFilesList",
        "btnEinkTogglePos",
        "demoSimDrawer",
        "timelineTrack",
        "segmentsList",
    ):
        assert required_ui_id in html_ids and required_ui_id in js_ids

    for label, content in (("monitor.html", mon_html), ("monitor.js", mon_js), ("monitor.css", mon_css)):
        assert "Concurrent Monitoring Ready" not in content, f"Stale subtitle found in {label}"
        assert re.search(r"\bM6\b", content, re.IGNORECASE) is None, f"M6 jargon leaked in {label}"

    drawer_match = re.search(r'<details\b[^>]*\bid=["\']demoSimDrawer["\'][^>]*>', mon_html)
    assert drawer_match is not None, "Demo simulator must be inside <details id='demoSimDrawer'>"
    assert re.search(r"\bopen\b", drawer_match.group(0), re.IGNORECASE) is None, "demoSimDrawer must be collapsed by default"

    eink_tabs = re.findall(r'data-eink-view=["\']([^"\']+)["\']', mon_html)
    assert tuple(eink_tabs) == ("overview", "clock", "tools", "ops", "preview", "camera", "control", "sleep")
    assert tuple(eink_tabs) == VALID_EINK_VIEWS + ("sleep",)
    for sleep_ui_id in ("btnEinkViewSleep", "btnEinkSleepFmt", "linkDownloadCrosspointPlugin", "urlSleepBmp"):
        assert sleep_ui_id in html_ids and sleep_ui_id in js_ids

    # =========================================================================
    # 4. Firmware Contract & Zero `"M6"` Audit Across Plugin + Firmware
    # =========================================================================
    for rel_doc in (
        "devices/xteink_crosspoint_plugin/manifest.json",
        "devices/xteink_crosspoint_plugin/config.json",
        "devices/xteink_crosspoint_plugin/device.json",
        "devices/xteink_crosspoint_plugin/plugin.js",
        "devices/xteink_crosspoint_plugin/README.md",
        "devices/xteink_firmware/README.md",
        "devices/xteink_firmware/src/main.cpp",
        "devices/xteink_firmware/src/epd_ssd1677.h",
        "devices/xteink_firmware/src/config_store.h",
        "devices/xteink_firmware/src/input_xteink.h",
        "devices/xteink_firmware/src/ota_switch.h",
    ):
        txt = (repo_root / rel_doc).read_text(encoding="utf-8")
        assert re.search(r"\bM6\b", txt, re.IGNORECASE) is None, f"M6 string leaked in {rel_doc}"

    epd_hdr = (repo_root / "devices/xteink_firmware/src/epd_ssd1677.h").read_text(encoding="utf-8")
    assert "z1_layout::kTabs" in epd_hdr
    touch_layout_hdr = (repo_root / "devices/shared/z1_touch_layout.h").read_text(encoding="utf-8")
    assert "{0, 114, 228, 342, 457, 571, 685, 800}" in touch_layout_hdr

    # =========================================================================
    # 5. CrossPoint `sleep.enter` `48,062`-Byte BMP, Sleep PNG & `plugin.zip` (#118-#123)
    # =========================================================================
    import zipfile

    st_comp = client.get("/api/monitor/status").json()
    comp_meta = st_comp.get("companion") or {}
    for comp_key in ("sleep_bmp_url", "sleep_png_url", "crosspoint_plugin_zip_url"):
        assert comp_key in comp_meta and comp_meta[comp_key], f"Missing companion.{comp_key}"

    # Start Demo running with upcoming tool swap so wall-clock ETA & completion render live
    assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 1.0}).status_code == 200
    assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": 22.0}).status_code == 200
    assert client.post("/api/monitor/demo", json={"action": "pause"}).status_code == 200
    # Test running state in-memory via resume + fixed `now_epoch`
    assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 0.0001}).status_code == 200
    assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": 22.0}).status_code == 200

    epoch_t0 = 1794611640.0  # Fixed deterministic epoch
    epoch_t1 = epoch_t0 + 2700.0  # +45 minutes -> distinct wall-clock timestamps

    bmp_by_orient = {}
    for orient_val in ("landscape", "landscape_ccw", "portrait"):
        r_bmp = client.get(
            f"/api/monitor/sleep.bmp?orient={orient_val}&fmt=12h&ts=0&now_epoch={epoch_t0}"
        )
        assert r_bmp.status_code == 200
        assert "image/bmp" in r_bmp.headers.get("content-type", "")
        assert "no-store" in r_bmp.headers.get("cache-control", "")
        bmp_data = r_bmp.content
        # Exact `screenReady` fast-path size: 14 (BM) + 40 (DIB) + 8 (palette) + 48,000 (480x800 1-bit) = 48,062 B
        assert len(bmp_data) == 48_062, f"Expected 48,062 B for orient={orient_val}, got {len(bmp_data)}"
        assert bmp_data[:2] == b"BM"
        bf_size, _, _, bf_off_bits = struct.unpack_from("<IHHI", bmp_data, 2)
        assert bf_size == 48_062 and bf_off_bits == 62
        (
            bi_size,
            bi_width,
            bi_height,
            bi_planes,
            bi_bit_count,
            bi_compression,
            bi_size_image,
        ) = struct.unpack_from("<IiiHHII", bmp_data, 14)
        assert bi_size == 40
        assert bi_width == 480 and abs(bi_height) == 800
        assert bi_planes == 1 and bi_bit_count == 1 and bi_compression == 0
        assert bi_size_image in (0, 48_000)
        # 2-color palette at offset 54..62: entry 0 black (0,0,0), entry 1 white (255,255,255)
        assert bmp_data[54:57] == b"\x00\x00\x00"
        assert bmp_data[58:61] == b"\xff\xff\xff"
        with Image.open(io.BytesIO(bmp_data)) as bim:
            assert bim.size == (480, 800)
        bmp_by_orient[orient_val] = bmp_data

    # All 3 orientations (`landscape` CW, `landscape_ccw` CCW, `portrait` upright) produce distinct pixels
    assert len(set(bmp_by_orient.values())) == 3

    # Deterministic `now_epoch` & `fmt=12h` vs `fmt=24h` update rendered wall-clock timestamps cleanly
    r_bmp_24h = client.get(f"/api/monitor/sleep.bmp?orient=landscape&fmt=24h&now_epoch={epoch_t0}")
    r_bmp_later = client.get(f"/api/monitor/sleep.bmp?orient=landscape&fmt=12h&now_epoch={epoch_t1}")
    assert len(r_bmp_24h.content) == 48_062 and len(r_bmp_later.content) == 48_062
    assert r_bmp_24h.content != bmp_by_orient["landscape"]
    assert r_bmp_later.content != bmp_by_orient["landscape"]

    # Verify `/api/monitor/sleep.png` default (`preview_landscape` -> `800x480`, NO bottom tab bar) & `portrait` (`480x800`)
    r_spng_land = client.get(f"/api/monitor/sleep.png?fmt=12h&now_epoch={epoch_t0}")
    assert r_spng_land.status_code == 200 and r_spng_land.headers.get("content-type") == "image/png"
    with Image.open(io.BytesIO(r_spng_land.content)) as sp_im:
        assert sp_im.size == (800, 480)
        sp_arr = (np.asarray(sp_im) > 0).astype(np.uint8)
    # Zero bottom touch tab bar clutter: no tab slice in y=[436..480) is inverted solid black
    for t_i in range(len(VALID_EINK_VIEWS)):
        tx0, tx1 = TAB_X[t_i] + 6, TAB_X[t_i + 1] - 6
        assert float(sp_arr[440:476, tx0:tx1].mean()) > 0.65, "Sleep screen must NOT render an inverted bottom touch tab bar"

    r_spng_port = client.get(f"/api/monitor/sleep.png?orient=portrait&fmt=24h&now_epoch={epoch_t0}")
    assert r_spng_port.status_code == 200
    with Image.open(io.BytesIO(r_spng_port.content)) as sp_port_im:
        assert sp_port_im.size == (480, 800)

    # Also exercise final-tool, tool-change wait, and disconnected states on `sleep.bmp` without error
    assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": 91.0}).status_code == 200
    assert len(client.get(f"/api/monitor/sleep.bmp?now_epoch={epoch_t0}").content) == 48_062
    assert client.post("/api/monitor/demo", json={"action": "jump_next_tool"}).status_code == 200
    assert len(client.get(f"/api/monitor/sleep.bmp?now_epoch={epoch_t0}").content) == 48_062
    assert client.post("/api/monitor/demo", json={"action": "stop"}).status_code == 200
    assert len(client.get(f"/api/monitor/sleep.bmp?now_epoch={epoch_t0}").content) == 48_062

    # Verify `GET /api/monitor/crosspoint/plugin.zip` package structure, limits & types
    r_zip = client.get("/api/monitor/crosspoint/plugin.zip")
    assert r_zip.status_code == 200
    assert "application/zip" in r_zip.headers.get("content-type", "")
    assert "z1-monitor-crosspoint-plugin.zip" in r_zip.headers.get("content-disposition", "")

    with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
        z_names = set(zf.namelist())
        expected_zip_members = {
            "z1-monitor/manifest.json",
            "z1-monitor/device.json",
            "z1-monitor/config.json",
            "z1-monitor/plugin.js",
            "z1-monitor/README.md",
        }
        assert expected_zip_members.issubset(z_names), f"Missing zip entries: {expected_zip_members - z_names}"
        for z_member in z_names:
            top_folder = z_member.split("/", 1)[0]
            assert top_folder == "z1-monitor"
            assert len(top_folder.encode("utf-8")) <= 23  # CrossPoint PluginEvents char name[24] limit!
            raw_member = zf.read(z_member)
            if not z_member.endswith("/"):
                member_txt = raw_member.decode("utf-8")
                assert re.search(r"\bM6\b", member_txt, re.IGNORECASE) is None, f"M6 leaked in zip:{z_member}"

        manifest_raw = zf.read("z1-monitor/manifest.json")
        manifest_doc = json.loads(manifest_raw.decode("utf-8"))
        assert manifest_doc["name"] == "z1-monitor"
        assert "crosspoint" in manifest_doc["compatibility"]["firmware_family"]
        assert manifest_doc["compatibility"]["plugin_api_min"] == 1

        device_raw = zf.read("z1-monitor/device.json")
        assert len(device_raw) <= 8192  # CrossPoint 8 KB device.json limit
        device_doc = json.loads(device_raw.decode("utf-8"))
        assert device_doc["config"]["file"] == "config.json"
        assert "{cfg.host}" in device_doc["browse"]["url"] and "{cfg.port}" in device_doc["browse"]["url"]
        sleep_ev = device_doc["events"]["sleep.enter"]
        assert sleep_ev["download"]["dest"] == "/sleep.bmp"
        assert "/api/monitor/sleep.bmp" in sleep_ev["download"]["url"]

        cfg_raw = zf.read("z1-monitor/config.json")
        assert len(cfg_raw) <= 2048  # CrossPoint 2 KB config.json limit
        cfg_doc = json.loads(cfg_raw.decode("utf-8"))
        assert {"host", "port", "orient", "fmt"}.issubset(cfg_doc.keys())
        for ck, cv in cfg_doc.items():
            # CrossPoint PluginHttp::variantToString supports ONLY JSON strings & integers (NOT bool or float!)
            assert type(cv) in (str, int), f"config.json key '{ck}' must be str or int (not bool/float), got {type(cv)}"
        assert isinstance(cfg_doc["host"], str) and len(cfg_doc["host"]) > 0
        assert type(cfg_doc["port"]) is int and cfg_doc["port"] > 0

        readme_raw = zf.read("z1-monitor/README.md")
        assert 0 < len(readme_raw) <= 16384  # CrossPoint 16 KB README.md limit

        plugin_js_raw = zf.read("z1-monitor/plugin.js")
        chk_pjs = subprocess.run([node_bin, "--check"], input=plugin_js_raw, capture_output=True)
        assert chk_pjs.returncode == 0, f"plugin.js syntax error: {chk_pjs.stderr.decode('utf-8', 'replace')}"
        assert b"CrossPoint.registerPlugin" in plugin_js_raw


def test_monotonic_elapsed_calm_poll_sleep_dates_battery_and_degree_glyph(tmp_path):
    """
    End-to-end regression suite (#129, #132, #135, #138, #141):
    1. Monotonic `elapsed_sec` & Calm Web Monitor Polling:
       - `MonitorService` clamps jittery/non-monotonic live CNC `<Time:...>` telemetry
         (`40 -> 43 -> 41 -> 42 -> 45` across `Run`/`Hold`) so `status["machine"]["elapsed_sec"]`
         and `summary["elap"]` never decrease (`40 -> 43 -> 43 -> 43 -> 45`), while properly
         resetting `elapsed_sec` on a brand-new job from `Idle`, job filename change, real mid-run
         restart, `start_demo()`, or backward `demo` `seek_pct()`.
       - `static/monitor.js` passes `node --input-type=module --check`, maintains 100% exact DOM ID
         parity with `static/monitor.html`, defaults to calm `>= 3000` ms polling, and enforces
         monotonic client-side elapsed clamping (`monotonicElapsedSec` / `Math.max`).
    2. E-Ink Firmware Low Default Refresh Rate (`30000` ms / `30s`), Configurability & Superscript `'°'`:
       - `xteink_firmware/src/config_store.h` defaults `pollMs` to `30000` and parses `"poll_sec"` /
         `"refresh_sec"` / `"poll_ms"` with `lastCfgPoll` NVS tracking; `z1_monitor.example.json` sets
         `"poll_sec": 30`; `src/main.cpp` cycles `15s/30s/60s/2m/5m/5s` with zero `"M6"` strings;
         `src/epd_ssd1677.h` renders UTF-8 `0xC2 0xB0` / `0xB0` (`'°'`) as a raised superscript hollow
         ring strictly in rows `0..2`; all 3 `.pio/build/{x4pro,x4c,x4}/firmware.bin` are freshly built.
    3. Superscript Degree Glyph `'°'` Pixel Verification (`coincam/monitor/eink.py`):
       - Rendering `"30°"` vs `"30o"` places `'°'` ink strictly in the upper rows of the glyph cell
         with zero ink in the lower baseline rows occupied by lowercase `'o'`.
    4. CrossPoint Sleep Plugin, Battery `%` (`?bat=84`), Calendar/Midnight Dates & Router Timestamps:
       - `xteink_crosspoint_plugin/*` & `/api/monitor/crosspoint/plugin.zip` match, omit `"toast"` in
         `device.json`, configure `quickResumeSleepScreen: 0` + `sleepScreen: 2`, and forward `?bat=`.
       - `GET /api/monitor/sleep.bmp?bat=84` & `sleep.png?bat=84` render the reader battery badge.
       - Sleep `captured_str` always includes calendar date + time; same-day completion/swap omits
         the date while cross-midnight completion/swap includes the next day's date without overflowing.
       - `/api/monitor/crosspoint/catalog.json`, `/detail`, and `render_eink_canvas(..., now_epoch=...)`
         preserve user router helpers and include wall-clock finish + generated-at timestamps.
    """
    import copy
    import datetime as dt
    import io
    import json
    import re
    import shutil
    import subprocess
    import zipfile
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from PIL import Image

    import z1_monitor.displays.xteink_eink as eink_mod
    import z1_monitor.displays.crosspoint as crosspoint_mod
    import z1_monitor.router as router_mod
    from z1_monitor.core.protocol import (
        PoliteCoexistenceTracker,
        ProgressReply,
        parse_status_payload,
    )
    from z1_monitor.core.service import MonitorService, _build_builtin_demo_nc

    uploads_dir = tmp_path / "z1_uploads_sync"
    iso_svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir)
    test_app = FastAPI()
    test_app.include_router(router_mod.create_monitor_router(service=iso_svc))
    client = TestClient(test_app)

    try:
        # =====================================================================
        # 1A. Backend Calm Poll Cadence & Live `<Time:...>` Monotonic `elapsed_sec`
        # =====================================================================
        tracker = PoliteCoexistenceTracker()
        assert tracker.poll_silence_sec >= 2.0

        t_num = parse_status_payload(b"<Run|MPos:0,0,0|WPos:1,2,-0.3|P:120,25.0|Time:43>")
        assert t_num is not None and t_num.elapsed_sec == pytest.approx(43.0)
        t_hms = parse_status_payload(b"<Hold|MPos:0,0,0|WPos:1,2,-0.3|P:129,26.7|Time:00:00:41,00:04:10>")
        assert t_hms is not None and t_hms.elapsed_sec == pytest.approx(41.0)

        # Simulate active live TCP mode on `iso_svc` without opening external ports
        with iso_svc._lock:
            iso_svc._live_mode = True
            iso_svc.tcp_client._connected = True
            iso_svc._reset_monotonic_elapsed_locked(
                0.0, mode="live", job_key=None, prev_state="Disconnected"
            )

        iso_svc._on_live_progress(
            ProgressReply(
                playing=True,
                filename=f"/sd/gcodes/{_build_builtin_demo_nc()[0]}",
                pct=25.0,
                elapsed_sec=40.0,
                est_sec=160.0,
            ),
            tracker,
        )

        # Feed jittery non-monotonic `<Time:...>` sequence: 40 -> 43 -> 41 -> 42 (Hold) -> 45
        jitter_frames = [
            b"<Run|MPos:0,0,0|WPos:2.0,-1.0,-0.3|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:120,25.0|Time:40>",
            b"<Run|MPos:0,0,0|WPos:2.2,-1.1,-0.3|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:128,26.5|Time:43>",
            b"<Run|MPos:0,0,0|WPos:2.3,-1.1,-0.3|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:129,26.7|Time:41>",
            b"<Hold|MPos:0,0,0|WPos:2.3,-1.1,-0.3|F:0,420,100|S:0,12000,100|T:1,0,-1|P:129,26.7|Time:42>",
            b"<Run|MPos:0,0,0|WPos:2.6,-1.2,-0.3|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:135,28.0|Time:45>",
        ]
        observed_status_elap = []
        observed_summary_elap = []
        for raw_frame in jitter_frames:
            parsed = parse_status_payload(raw_frame)
            assert parsed is not None
            iso_svc._on_live_telemetry(parsed, tracker)
            st_cur = client.get("/api/monitor/status").json()
            sm_cur = client.get("/api/monitor/summary").json()
            observed_status_elap.append(st_cur["machine"]["elapsed_sec"])
            observed_summary_elap.append(sm_cur["elap"])

        assert observed_status_elap == [40.0, 43.0, 43.0, 43.0, 45.0]
        assert observed_summary_elap == [40, 43, 43, 43, 45]

        # Real mid-run restart (elapsed drops > 10s alongside file_pct <= 5% and played_lines <= 10) -> resets!
        restart_frame = parse_status_payload(
            b"<Run|MPos:0,0,0|WPos:0,0,3.0|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:3,0.5|Time:2>"
        )
        assert restart_frame is not None
        iso_svc._on_live_telemetry(restart_frame, tracker)
        assert client.get("/api/monitor/status").json()["machine"]["elapsed_sec"] == pytest.approx(2.0)
        assert client.get("/api/monitor/summary").json()["elap"] == 2

        # Advance to 35s, then transition through Idle -> brand-new job starting at 1.4s -> resets!
        mid_frame = parse_status_payload(
            b"<Run|MPos:0,0,0|WPos:4,2,-0.3|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:110,22.0|Time:35>"
        )
        assert mid_frame is not None
        iso_svc._on_live_telemetry(mid_frame, tracker)
        assert client.get("/api/monitor/status").json()["machine"]["elapsed_sec"] == pytest.approx(35.0)

        idle_done_frame = parse_status_payload(
            b"<Idle|MPos:0,0,0|WPos:0,0,5.0|F:0,0,100|S:0,0,100|T:1,0,-1|P:400,100.0|Time:180>"
        )
        assert idle_done_frame is not None
        iso_svc._on_live_telemetry(idle_done_frame, tracker)

        new_job_from_idle = parse_status_payload(
            b"<Run|MPos:0,0,0|WPos:0,0,3.0|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:20,8.0|Time:1.4>"
        )
        assert new_job_from_idle is not None
        iso_svc._on_live_telemetry(new_job_from_idle, tracker)
        assert client.get("/api/monitor/status").json()["machine"]["elapsed_sec"] == pytest.approx(1.4)

        # Job filename change (`coincam_demo_medallion_40mm.nc` at 50s -> `liberty_reverse_40mm.nc` at 4s) -> resets!
        high_frame = parse_status_payload(
            b"<Run|MPos:0,0,0|WPos:5,1,-0.3|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:160,34.0|Time:50>"
        )
        assert high_frame is not None
        iso_svc._on_live_telemetry(high_frame, tracker)
        assert client.get("/api/monitor/status").json()["machine"]["elapsed_sec"] == pytest.approx(50.0)

        iso_svc._on_live_progress(
            ProgressReply(
                playing=True,
                filename="/sd/gcodes/liberty_reverse_40mm.nc",
                pct=12.0,
                elapsed_sec=4.0,
                est_sec=90.0,
            ),
            tracker,
        )
        switched_frame = parse_status_payload(
            b"<Run|MPos:0,0,0|WPos:1,1,-0.2|F:400,400,100|S:12000,12000,100|T:1,0,-1|P:12,12.0|Time:4>"
        )
        assert switched_frame is not None
        iso_svc._on_live_telemetry(switched_frame, tracker)
        assert client.get("/api/monitor/status").json()["machine"]["elapsed_sec"] == pytest.approx(4.0)

        with iso_svc._lock:
            iso_svc.tcp_client._connected = False
        iso_svc.disconnect()

        # Demo mode: seeking forward then seeking backward + starting a brand-new demo run resets elapsed_sec!
        iso_svc.select_job(_build_builtin_demo_nc()[0])
        assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 0.001}).status_code == 200
        assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": 70.0}).status_code == 200
        assert client.post("/api/monitor/demo", json={"action": "pause"}).status_code == 200
        elap_at_70 = client.get("/api/monitor/status").json()["machine"]["elapsed_sec"]
        assert elap_at_70 > 100.0

        assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": 12.0}).status_code == 200
        elap_at_12 = client.get("/api/monitor/status").json()["machine"]["elapsed_sec"]
        assert 5.0 < elap_at_12 < 50.0, f"Backward demo seek did not reset elapsed_sec: {elap_at_12}"

        assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 0.001}).status_code == 200
        assert client.post("/api/monitor/demo", json={"action": "pause"}).status_code == 200
        elap_restarted = client.get("/api/monitor/status").json()["machine"]["elapsed_sec"]
        assert elap_restarted < 1.0, f"Restarting demo job did not reset elapsed_sec: {elap_restarted}"

        # =====================================================================
        # 1B. Web Monitor Frontend (`static/monitor.{html,js}`) Calm Poll & Monotonic JS
        # =====================================================================
        repo_root = Path(__file__).resolve().parent.parent
        static_dir = repo_root / "static"
        node_bin = shutil.which("node")
        assert node_bin is not None

        mon_js_bytes = (static_dir / "monitor.js").read_bytes()
        chk_mjs = subprocess.run([node_bin, "--input-type=module", "--check"], input=mon_js_bytes, capture_output=True)
        assert chk_mjs.returncode == 0, chk_mjs.stderr.decode("utf-8", "replace")

        mon_js = mon_js_bytes.decode("utf-8")
        mon_html = (static_dir / "monitor.html").read_text(encoding="utf-8")
        js_ids = set(re.findall(r'(?:getElementById|\$)\(\s*["\']([^"\']+)["\']\s*\)', mon_js))
        html_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', mon_html))
        assert js_ids == html_ids, (
            f"DOM ID mismatch! Missing in HTML: {sorted(js_ids - html_ids)}, "
            f"Unused in HTML: {sorted(html_ids - js_ids)}"
        )
        assert "pollRateSelect" in js_ids

        m_def_poll = re.search(r"DEFAULT_POLL_INTERVAL_MS\s*=\s*(\d+)", mon_js)
        m_idle_poll = re.search(r"IDLE_POLL_INTERVAL_MS\s*=\s*(\d+)", mon_js)
        assert m_def_poll is not None and int(m_def_poll.group(1)) >= 3000
        assert m_idle_poll is not None and int(m_idle_poll.group(1)) >= 3000
        assert "monotonicElapsedSec" in mon_js
        assert "Math.max(state.monotonicElapsedSec" in mon_js
        assert "clampSteadyCountdown" in mon_js

        # Execute client-side `resolveMonotonicTimings` + `clampSteadyCountdown` in Node VM
        node_mon_harness = """
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

let code = fs.readFileSync(process.argv[1], "utf8").replace(/\\binit\\(\\)\\s*;\\s*$/, "");
const dummyEl = () => ({
  textContent: "", value: "", hidden: false, disabled: false, open: false,
  style: {}, dataset: {},
  classList: { add() {}, remove() {}, toggle() {} },
  addEventListener() {}, appendChild() {}, setAttribute() {}, removeAttribute() {},
  getBoundingClientRect: () => ({ left: 0, width: 100 }),
});
const ctx = vm.createContext({
  assert,
  document: {
    getElementById: dummyEl,
    querySelectorAll: () => [],
    documentElement: { setAttribute() {}, removeAttribute() {} },
  },
  window: { location: { search: "", origin: "http://127.0.0.1:8421" } },
  localStorage: { getItem: () => null, setItem() {} },
  performance: { now: () => 1000 },
  URLSearchParams,
  Number, Math, String, Array, Object, Boolean, Date, JSON, RegExp,
  setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1,
});
vm.runInContext(code, ctx);
vm.runInContext(`
  assert.strictEqual(DEFAULT_POLL_INTERVAL_MS, 3000);
  assert.strictEqual(IDLE_POLL_INTERVAL_MS, 4000);
  const mkSt = (st, elap, pct, rem = 200) => ({
    connection: { mode: "live", connected: true },
    machine: { state: st, elapsed_sec: elap, file_pct: pct, feed_override_pct: 100 },
    job: { loaded: true, filename: "coin.nc", overall_pct: pct, current_segment_index: 0, scaled_remaining_sec: rem },
    next_tool_change: { at_line: 150, eta_sec: rem },
    demo: { active: false, speed_mult: 1 },
  });
  // Local 1s ticks advance 40 -> 41 -> 42, then server poll arrives late with 41: NEVER drops!
  assert.strictEqual(resolveMonotonicTimings(mkSt("Run", 40, 20), 0).displayedElapsed, 40);
  assert.strictEqual(resolveMonotonicTimings(mkSt("Run", 40, 20), 2).displayedElapsed, 42);
  assert.strictEqual(resolveMonotonicTimings(mkSt("Run", 41, 20.5), 0).displayedElapsed, 42);
  assert.strictEqual(resolveMonotonicTimings(mkSt("Hold", 40, 20.5), 3).displayedElapsed, 42);
  assert.strictEqual(computeLiveDeltaSec(mkSt("Hold", 42, 20.5), 5), 0);
  assert.strictEqual(computeLiveDeltaSec(mkSt("Run", 42, 20.5), 99), 4); // capped at pollIntervalSec + 1.0
  assert.strictEqual(resolveMonotonicTimings(mkSt("Run", 45, 22), 0).displayedElapsed, 45);
  // Upward 1-2s poll-phase countdown bounce is clamped steady during Run
  const c1 = clampSteadyCountdown(200, 2, mkSt("Run", 45, 22, 200), "heroCountdownCeilSec");
  const c2 = clampSteadyCountdown(199.5, 0, mkSt("Run", 46, 22.5, 199.5), "heroCountdownCeilSec");
  assert.strictEqual(c1, 198);
  assert.strictEqual(c2, 198);
  // Backward seek / reset (>8s drop + pct drop) resets monotonicElapsedSec cleanly
  assert.strictEqual(resolveMonotonicTimings(mkSt("Run", 10, 5), 0).displayedElapsed, 10);
`, ctx);
"""
        run_mon_vm = subprocess.run(
            [node_bin, "-e", node_mon_harness, str(static_dir / "monitor.js")],
            capture_output=True,
            text=True,
        )
        assert run_mon_vm.returncode == 0, f"monitor.js VM check failed: {run_mon_vm.stderr}"

        # =====================================================================
        # 2. E-Ink Firmware Low Default Refresh Rate (`30s`), Config & Superscript `'°'`
        # =====================================================================
        fw_dir = repo_root / "devices" / "xteink_firmware"
        cfg_hdr = (fw_dir / "src/config_store.h").read_text(encoding="utf-8")
        assert re.search(r"kDefaultPollMs\s*=\s*30000\b", cfg_hdr) is not None
        assert len(re.findall(r"\buint32_t\s+pollMs\s*=\s*30000\s*;", cfg_hdr)) >= 2
        for cfg_tok in ('"poll_sec"', '"refresh_sec"', '"poll_ms"', '"lastCfgPoll"', '"poll_v2"'):
            assert cfg_tok in cfg_hdr, f"Missing {cfg_tok} in config_store.h"

        ex_cfg = json.loads((fw_dir / "z1_monitor.example.json").read_text(encoding="utf-8"))
        assert ex_cfg.get("poll_sec") == 30
        assert ex_cfg.get("screen_refresh_sec") == 60
        assert ex_cfg.get("idle_sleep_min") == 120

        fw_main = (fw_dir / "src/main.cpp").read_text(encoding="utf-8")
        for preset_tok in (
            "10000", "30000", "60000", "300000", "600000",
            "1800000", "3600000", "7200000", "14400000", "28800000",
            "REFRESH INTERVAL: %s",
        ):
            assert preset_tok in fw_main, f"Missing {preset_tok} in xteink_firmware/src/main.cpp"

        epd_hdr = (fw_dir / "src/epd_ssd1677.h").read_text(encoding="utf-8")
        assert "kDegreeGlyphIdx = 95" in epd_hdr
        assert "0xC2" in epd_hdr and "0xB0" in epd_hdr
        m_deg_cols = re.search(
            r"\{\s*(0x[0-9A-Fa-f]+)\s*,\s*(0x[0-9A-Fa-f]+)\s*,\s*(0x[0-9A-Fa-f]+)\s*,\s*(0x[0-9A-Fa-f]+)\s*,\s*(0x[0-9A-Fa-f]+)\s*\}\s*,\s*//\s*95:",
            epd_hdr,
        )
        assert m_deg_cols is not None, "Missing kDegreeGlyphIdx (95) glyph definition in epd_ssd1677.h"
        deg_cols = [int(g, 16) for g in m_deg_cols.groups()]
        assert any((b & 0x07) != 0 for b in deg_cols), "Firmware '°' glyph has no ink in top rows 0..2"
        assert all((b & 0x78) == 0 for b in deg_cols), (
            f"Firmware '°' glyph leaked ink into lower rows 3..6: {[hex(b) for b in deg_cols]}"
        )

        latest_src_mtime = max(
            p.stat().st_mtime
            for p in (
                fw_dir / "src/main.cpp",
                fw_dir / "src/config_store.h",
                fw_dir / "src/epd_ssd1677.h",
                fw_dir / "src/input_xteink.h",
                fw_dir / "src/ota_switch.h",
            )
        )
        for env_name in ("x4pro", "x4c", "x4"):
            bin_path = fw_dir / ".pio" / "build" / env_name / "firmware.bin"
            if not bin_path.is_file():
                continue
            assert bin_path.stat().st_mtime >= latest_src_mtime - 1.0, (
                f"Stale firmware.bin for {env_name}: bin mtime < src mtime"
            )
            fw_raw = bin_path.read_bytes()
            assert fw_raw[0] == 0xE9
            assert f"CROSSPOINT-BOARD-V1:{env_name};".encode("ascii") in fw_raw

        for fw_rel in (
            "z1_monitor.example.json",
            "README.md",
            "src/main.cpp",
            "src/config_store.h",
            "src/epd_ssd1677.h",
        ):
            assert re.search(r"\bM6\b", (fw_dir / fw_rel).read_text(encoding="utf-8"), re.IGNORECASE) is None

        # =====================================================================
        # 3. Pixel-Level Superscript Degree Glyph `'°'` vs `'o'` (`eink.py`, #135)
        # =====================================================================
        assert "°" in eink_mod._normalize_text("0.1mm×30° V-Bit")
        assert "o" not in eink_mod._normalize_text("30°")

        # 3A. 5x7 font at scale=2 (`14 px` tall glyph cell, 3rd char at x = 2 * 12 = 24..34)
        cv_deg_2x = np.ones((20, 60), dtype=np.uint8)
        cv_low_2x = np.ones((20, 60), dtype=np.uint8)
        eink_mod._draw_text(cv_deg_2x, 0, 2, "30°", scale=2, color=0)
        eink_mod._draw_text(cv_low_2x, 0, 2, "30o", scale=2, color=0)
        assert np.array_equal(cv_deg_2x[:, :24], cv_low_2x[:, :24])  # "30" prefix identical
        deg_cell_2x = cv_deg_2x[2:16, 24:34]  # 14 rows (`y = 0..13` of glyph cell)
        low_cell_2x = cv_low_2x[2:16, 24:34]
        assert int(np.count_nonzero(deg_cell_2x[:6, :] == 0)) > 0  # Upper rows (0..2 * 2) have ring ink
        assert int(np.count_nonzero(deg_cell_2x[6:, :] == 0)) == 0  # Lower rows (3..6 * 2) 100% blank!
        assert int(np.count_nonzero(low_cell_2x[6:, :] == 0)) > 0  # Lowercase 'o' sits in lower baseline rows
        assert int(np.count_nonzero(low_cell_2x[:4, :] == 0)) == 0  # Lowercase 'o' has zero ink at top rows

        # 3B. Medium 7x10 font (`10 px` tall glyph cell, 3rd char at x = 2 * 8 = 16..23)
        cv_deg_med = np.ones((16, 48), dtype=np.uint8)
        cv_low_med = np.ones((16, 48), dtype=np.uint8)
        eink_mod._draw_text(cv_deg_med, 0, 2, "30°", scale=1, color=0, medium_7x10=True)
        eink_mod._draw_text(cv_low_med, 0, 2, "30o", scale=1, color=0, medium_7x10=True)
        deg_cell_med = cv_deg_med[2:12, 16:23]  # 10 rows (`y = 0..9` of 7x10 cell)
        low_cell_med = cv_low_med[2:12, 16:23]
        assert int(np.count_nonzero(deg_cell_med[:4, :] == 0)) > 0  # Upper rows 0..3 have hollow ring ink
        assert int(np.count_nonzero(deg_cell_med[4:, :] == 0)) == 0  # Lower rows 4..9 100% blank!
        assert int(np.count_nonzero(low_cell_med[4:, :] == 0)) > 0  # Lowercase 'o' occupies baseline rows

        # =====================================================================
        # 4. CrossPoint Plugin, Battery `%`, Sleep Calendar/Midnight Dates & Router (#132, #138, #141)
        # =====================================================================
        plugin_dir = repo_root / "devices" / "xteink_crosspoint_plugin"
        dev_disk = json.loads((plugin_dir / "device.json").read_text(encoding="utf-8"))
        assert "toast" not in dev_disk["events"]["sleep.enter"], (
            "device.json sleep.enter must NOT set 'toast' (prevents popup burn-in on Quick Resume)"
        )
        pjs_disk = (plugin_dir / "plugin.js").read_text(encoding="utf-8")
        assert "quickResumeSleepScreen" in pjs_disk
        assert "probeDeviceBatteryPct" in pjs_disk

        r_pzip = client.get("/api/monitor/crosspoint/plugin.zip")
        assert r_pzip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_pzip.content), "r") as zf:
            for fname in ("manifest.json", "device.json", "plugin.js", "README.md"):
                assert zf.read(f"z1-monitor/{fname}") == (plugin_dir / fname).read_bytes()
            z_cfg = json.loads(zf.read("z1-monitor/config.json").decode("utf-8"))
            assert all(type(v) in (str, int) for v in z_cfg.values())

        # Start Demo at 20% in deterministic frozen Run state (`_demo_speed_mult = 0.0`)
        assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 0.1}).status_code == 200
        assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": 20.0}).status_code == 200
        with iso_svc._lock:
            iso_svc._demo_speed_mult = 0.0
            iso_svc._advance_demo_locked(iso_svc._demo_last_tick_mono + 0.001)

        # 4A. Sleep battery `%` badge (`?bat=84` vs omitted vs invalid `?bat=abc` / `?bat=-1`)
        afternoon_dt = dt.datetime(2026, 11, 14, 14, 15, 0).astimezone()
        epoch_afternoon = afternoon_dt.timestamp()

        r_sbmp_no_bat = client.get(f"/api/monitor/sleep.bmp?orient=landscape&fmt=12h&now_epoch={epoch_afternoon}")
        r_sbmp_bat84 = client.get(
            f"/api/monitor/sleep.bmp?orient=landscape&fmt=12h&bat=84&now_epoch={epoch_afternoon}"
        )
        r_sbmp_bad_bat = client.get(
            f"/api/monitor/sleep.bmp?orient=landscape&fmt=12h&bat=invalid&now_epoch={epoch_afternoon}"
        )
        assert r_sbmp_no_bat.status_code == 200 and len(r_sbmp_no_bat.content) == 48_062
        assert r_sbmp_bat84.status_code == 200 and len(r_sbmp_bat84.content) == 48_062
        assert r_sbmp_bad_bat.status_code == 200 and r_sbmp_bad_bat.content == r_sbmp_no_bat.content
        assert r_sbmp_bat84.content != r_sbmp_no_bat.content

        r_spng_no_bat = client.get(f"/api/monitor/sleep.png?fmt=12h&now_epoch={epoch_afternoon}")
        r_spng_bat84 = client.get(f"/api/monitor/sleep.png?fmt=12h&bat=84&now_epoch={epoch_afternoon}")
        assert r_spng_no_bat.status_code == 200 and r_spng_bat84.status_code == 200
        with Image.open(io.BytesIO(r_spng_no_bat.content)) as im_nb, Image.open(
            io.BytesIO(r_spng_bat84.content)
        ) as im_b84:
            arr_nb = (np.asarray(im_nb) > 0).astype(np.uint8)
            arr_b84 = (np.asarray(im_b84) > 0).astype(np.uint8)
        # Top header [0..48) has extra white battery icon + "84%" pixels when bat=84, while body [48..480) is unchanged!
        assert not np.array_equal(arr_nb[0:48, :], arr_b84[0:48, :])
        assert int(np.count_nonzero(arr_b84[0:48, :] == 1)) > int(np.count_nonzero(arr_nb[0:48, :] == 1))
        assert np.array_equal(arr_nb[48:, :], arr_b84[48:, :])

        # Portrait sleep PNG with `bat=84` also renders header battery badge cleanly
        r_spng_port_nb = client.get(f"/api/monitor/sleep.png?orient=portrait&fmt=24h&now_epoch={epoch_afternoon}")
        r_spng_port_b84 = client.get(
            f"/api/monitor/sleep.png?orient=portrait&fmt=24h&bat=84&now_epoch={epoch_afternoon}"
        )
        assert r_spng_port_nb.status_code == 200 and r_spng_port_b84.status_code == 200
        assert r_spng_port_nb.content != r_spng_port_b84.content

        # 4B. Sleep Calendar Date (`captured_str`) & Same-Day vs Cross-Midnight Completion (#141)
        st_run = copy.deepcopy(client.get("/api/monitor/status").json())
        st_run["connection"]["mode"] = "live"
        st_run["connection"]["connected"] = True
        st_run["machine"]["state"] = "Run"
        st_run["job"]["loaded"] = True
        st_run["job"]["scaled_remaining_sec"] = 2700.0  # 45m remaining
        st_run["next_tool_change"]["has_upcoming"] = True
        st_run["next_tool_change"]["waiting_now"] = False
        st_run["next_tool_change"]["eta_sec"] = 1200.0  # 20m until next tool swap

        # Case 1: Same calendar day (`Nov 14, 14:15` + 20m / + 45m -> `2:35 PM` / `3:00 PM`, NO date in targets!)
        ctx_same = eink_mod._extract_sleep_context(
            st_run, clock_fmt="12h", now_epoch=epoch_afternoon, bat=84
        )
        assert ctx_same["captured_str"] == "NOV 14, 2:15 PM"
        assert ctx_same["tc_wall_str"] == "2:35 PM"
        assert ctx_same["done_wall_str"] == "3:00 PM"
        assert "NOV" not in ctx_same["tc_wall_str"] and "NOV" not in ctx_same["done_wall_str"]

        # Case 2: Cross-midnight (`Nov 14, 23:45` + 20m -> `NOV 15, 12:05 AM`, + 45m -> `NOV 15, 12:30 AM`!)
        late_night_dt = dt.datetime(2026, 11, 14, 23, 45, 0).astimezone()
        epoch_late = late_night_dt.timestamp()
        ctx_mid_12h = eink_mod._extract_sleep_context(
            st_run, clock_fmt="12h", now_epoch=epoch_late, bat=84
        )
        assert ctx_mid_12h["captured_str"] == "NOV 14, 11:45 PM"
        assert ctx_mid_12h["tc_wall_str"] == "NOV 15, 12:05 AM"
        assert ctx_mid_12h["done_wall_str"] == "NOV 15, 12:30 AM"

        ctx_mid_24h = eink_mod._extract_sleep_context(
            st_run, clock_fmt="24h", now_epoch=epoch_late, bat=84
        )
        assert ctx_mid_24h["captured_str"] == "NOV 14, 23:45"
        assert ctx_mid_24h["tc_wall_str"] == "NOV 15, 00:05"
        assert ctx_mid_24h["done_wall_str"] == "NOV 15, 00:30"

        # Verify pixel-level non-overflow across both `preview_landscape` (`800x480`) and `portrait` (`480x800`)
        # when rendering cross-midnight dates ("NOV 15, 12:05 AM" / "NOV 15, 12:30 AM") + battery 100%!
        for final_stage in (False, True):
            st_check = copy.deepcopy(st_run)
            if final_stage:
                st_check["next_tool_change"]["has_upcoming"] = False
            cv_land_mid = eink_mod.render_sleep_screen_1bit(
                st_check, orient="preview_landscape", clock_fmt="12h", now_epoch=epoch_late, bat=100
            )
            assert cv_land_mid.shape == (480, 800)
            # Outer left/right margins (`x < 20` and `x >= 780` below header `y >= 52`) stay 100% pure white!
            assert np.all(cv_land_mid[52:480, 0:20] == 1), "Cross-midnight text overflowed left margin in 800x480"
            assert np.all(cv_land_mid[52:480, 780:800] == 1), "Cross-midnight text overflowed right margin in 800x480"
            # Gutter between bottom-left completion card (`lx1=524`) and bottom-right card (`rx0=538`) stays pure white!
            assert np.all(cv_land_mid[376:462, 524:538] == 1), "Cross-midnight completion card overflowed into x=[524..538) gutter"

            cv_port_mid = eink_mod.render_sleep_screen_1bit(
                st_check, orient="portrait", clock_fmt="12h", now_epoch=epoch_late, bat=100
            )
            assert cv_port_mid.shape == (800, 480)
            # Outer portrait margins (`x < 18` and `x >= 462` below header `y >= 86`) stay 100% pure white!
            assert np.all(cv_port_mid[86:800, 0:18] == 1), "Cross-midnight text overflowed left margin in 480x800"
            assert np.all(cv_port_mid[86:800, 462:480] == 1), "Cross-midnight text overflowed right margin in 480x800"

            bmp_mid = eink_mod.render_sleep_bmp_bytes(
                st_check, orient="landscape", clock_fmt="12h", now_epoch=epoch_late, bat=100
            )
            assert len(bmp_mid) == 48_062

        # 4C. Router User Helpers, CrossPoint Catalog/Detail Timestamps & Live E-Ink `now_epoch` (#138)
        cp_helpers = crosspoint_mod if hasattr(crosspoint_mod, "_format_finish_time") else router_mod
        for helper_fn in ("_format_finish_time", "_format_remaining_duration", "_format_elapsed_duration"):
            assert callable(getattr(cp_helpers, helper_fn, None)), f"Missing CrossPoint helper {helper_fn}"

        r_cat = client.get("/api/monitor/crosspoint/catalog.json")
        r_det = client.get("/api/monitor/crosspoint/detail")
        assert r_cat.status_code == 200 and r_det.status_code == 200
        cat_doc = r_cat.json()
        cat_raw = r_cat.text
        det_raw = r_det.text
        assert "Next Tool Swap at " in cat_raw
        assert "Finish at " in cat_raw
        assert "Generated " in cat_raw
        assert "Next Tool Change at " in det_raw
        assert "<b>Finish:</b>" in det_raw and "<b>Generated:</b>" in det_raw
        assert re.search(r"\bM6\b", cat_raw, re.IGNORECASE) is None
        assert re.search(r"\bM6\b", det_raw, re.IGNORECASE) is None
        assert len(cat_doc["items"]) >= 5

        # Live 6-view `render_eink_canvas(..., now_epoch=...)` & HTTP `/api/monitor/eink.bin?now_epoch=...`:
        # Views showing remaining durations (`overview`, `clock`, `tools`, `ops`, `control`) update their
        # wall-clock finish / generated-at (`AS OF` / `UPDATED`) timestamps when `now_epoch` advances,
        # while `preview` (`show_pos=0`) remains static!
        epoch_a = epoch_afternoon
        epoch_b = epoch_afternoon + 2700.0  # +45 minutes
        for timed_view in ("overview", "clock", "tools", "ops", "control"):
            c_a = eink_mod.render_eink_canvas(st_run, view=timed_view, now_epoch=epoch_a)
            c_b = eink_mod.render_eink_canvas(st_run, view=timed_view, now_epoch=epoch_b)
            assert not np.array_equal(c_a, c_b), (
                f"Expected view={timed_view} to render wall-clock/generated-at timestamp varying with now_epoch"
            )
            r_eb_a = client.get(f"/api/monitor/eink.bin?view={timed_view}&now_epoch={epoch_a}")
            r_eb_b = client.get(f"/api/monitor/eink.bin?view={timed_view}&now_epoch={epoch_b}")
            assert r_eb_a.status_code == 200 and len(r_eb_a.content) == 48_000
            assert r_eb_a.content != r_eb_b.content

        c_prev_a = eink_mod.render_eink_canvas(st_run, view="preview", show_pos=0, now_epoch=epoch_a)
        c_prev_b = eink_mod.render_eink_canvas(st_run, view="preview", show_pos=0, now_epoch=epoch_b)
        assert np.array_equal(c_prev_a, c_prev_b)
    finally:
        iso_svc.shutdown()


def test_monitor_typed_dataclasses_and_dict_parity(tmp_path):
    """
    Verify typed `@dataclass` models in `coincam/monitor/models.py` (#145/#147):
      1. Public exports in `coincam.monitor` & `coincam.monitor.models`, `is_dataclass` checks,
         `MonitorStatus.to_dict()` / `.from_dict()` / `.ensure(...)` coercion & `TypeError` guard.
      2. `JobTimeline.evaluate_progress_model()` vs `.evaluate_progress()` and
         `MonitorService.get_status_model()` vs `.get_status()` / `.list_job_models()`.
      3. Typed `SleepRenderContext` from `_extract_sleep_context()` (attribute + mapping parity).
      4. Bit-exact `np.array_equal` canvas & byte parity between `MonitorStatus` dataclass and
         raw `Dict[str, Any]` across all 6 live e-ink views, all 4 sleep orientations, and
         router helpers (`_format_finish_time`, `_format_remaining_duration`,
         `_format_elapsed_duration`, `_build_crosspoint_catalog`, `_build_crosspoint_detail_html`).
    """
    import dataclasses
    import datetime as dt
    import pytest

    import z1_monitor as monitor_pkg
    from z1_monitor.displays import xteink_eink as eink_mod
    from z1_monitor import models as models_mod
    from z1_monitor.displays import crosspoint as crosspoint_mod
    from z1_monitor import router as router_mod
    from z1_monitor.core.service import MonitorService

    expected_dataclasses = (
        "ConnectionStatus",
        "DiscoveredMachineSnapshot",
        "MachineTelemetry",
        "JobProgress",
        "NextToolChange",
        "SegmentProgress",
        "ToolStageProgress",
        "TimelineEvaluation",
        "RegisteredJobSummary",
        "DemoStatus",
        "CompanionLinks",
        "MonitorStatus",
        "SleepRenderContext",
    )
    for cls_name in expected_dataclasses:
        cls_obj = getattr(models_mod, cls_name, None)
        assert cls_obj is not None and dataclasses.is_dataclass(cls_obj), f"{cls_name} must be a @dataclass"
        assert getattr(monitor_pkg, cls_name, None) is cls_obj, f"{cls_name} must be exported in coincam.monitor"
    assert callable(getattr(monitor_pkg, "collapse_segments_to_tool_stages", None))

    svc = MonitorService(start_discovery=False)
    try:
        svc.start_demo(speed_mult=0.1)
        svc.demo_seek_pct(35.0)
        with svc._lock:
            svc._demo_speed_mult = 0.0
            svc._advance_demo_locked(svc._demo_last_tick_mono + 0.001)
            active_entry = svc._get_active_entry_locked()
            assert active_entry is not None
            tl = active_entry.timeline

        # Timeline model vs dict parity
        eval_model = tl.evaluate_progress_model(
            played_line=svc._demo_line,
            pct=35.0,
            elapsed_s=svc._demo_elapsed_sec,
            feed_override_pct=110.0,
            state="Run",
            active_tool=svc._demo_active_tool,
        )
        eval_dict = tl.evaluate_progress(
            played_line=svc._demo_line,
            pct=35.0,
            elapsed_s=svc._demo_elapsed_sec,
            feed_override_pct=110.0,
            state="Run",
            active_tool=svc._demo_active_tool,
        )
        assert isinstance(eval_model, models_mod.TimelineEvaluation)
        assert eval_model.to_dict() == eval_dict
        assert all(isinstance(s, models_mod.SegmentProgress) for s in eval_model.segments)
        assert all(isinstance(t, models_mod.ToolStageProgress) for t in eval_model.tools)

        # RegisteredJobSummary list parity
        job_models = svc.list_job_models()
        assert len(job_models) >= 1 and all(isinstance(j, models_mod.RegisteredJobSummary) for j in job_models)
        assert [j.to_dict() for j in job_models] == svc.list_jobs()

        # MonitorStatus model vs dict & round-trip coercion
        base_url = "http://192.168.1.50:8421"
        st_model = svc.get_status_model(base_url=base_url)
        st_dict = svc.get_status(base_url=base_url)
        assert isinstance(st_model, models_mod.MonitorStatus)
        assert st_model.available_jobs == st_model.registered_jobs
        assert st_model.connection.is_active is True
        assert st_model.to_dict() == st_dict

        assert models_mod.MonitorStatus.ensure(st_model) is st_model
        coerced_from_dict = models_mod.MonitorStatus.ensure(st_dict)
        assert isinstance(coerced_from_dict, models_mod.MonitorStatus)
        assert coerced_from_dict == st_model
        assert coerced_from_dict.to_dict() == st_dict
        assert isinstance(models_mod.MonitorStatus.ensure(None), models_mod.MonitorStatus)
        with pytest.raises(TypeError):
            models_mod.MonitorStatus.ensure("invalid-not-a-mapping")  # type: ignore[arg-type]

        # Typed SleepRenderContext parity (attribute access + mapping protocol + Cross-Midnight)
        dt_fixed = dt.datetime(2026, 11, 14, 23, 50, 0).astimezone()
        epoch_fixed = dt_fixed.timestamp()
        ctx_from_dc = eink_mod._extract_sleep_context(st_model, clock_fmt="12h", now_epoch=epoch_fixed, bat=77)
        ctx_from_dict = eink_mod._extract_sleep_context(st_dict, clock_fmt="12h", now_epoch=epoch_fixed, bat=77)
        assert isinstance(ctx_from_dc, models_mod.SleepRenderContext)
        assert dataclasses.is_dataclass(ctx_from_dc)
        assert ctx_from_dc == ctx_from_dict
        assert ctx_from_dc.to_dict() == ctx_from_dict.to_dict()
        assert ctx_from_dc.bat == 77
        assert ctx_from_dc.captured_str == "NOV 14, 11:50 PM"
        assert ctx_from_dc["captured_str"] == ctx_from_dc.captured_str
        assert ctx_from_dc.get("done_wall_str") == ctx_from_dc.done_wall_str
        assert ctx_from_dc.get("nonexistent_field", "fallback") == "fallback"

        # Bit-exact canvas & binary parity: `MonitorStatus` vs `Dict[str, Any]` across all 6 live views
        for view_name in eink_mod.VALID_EINK_VIEWS:
            cv_dc = eink_mod.render_eink_canvas(
                st_model, view=view_name, bat=82, bat_mv=4010, chg=1, now_epoch=epoch_fixed
            )
            cv_dt = eink_mod.render_eink_canvas(
                st_dict, view=view_name, bat=82, bat_mv=4010, chg=1, now_epoch=epoch_fixed
            )
            assert np.array_equal(cv_dc, cv_dt), f"Canvas mismatch for live view={view_name}"
            raw_dc = eink_mod.render_eink_raw_1bit(st_model, view=view_name, bat=82, now_epoch=epoch_fixed)
            raw_dt = eink_mod.render_eink_raw_1bit(st_dict, view=view_name, bat=82, now_epoch=epoch_fixed)
            assert len(raw_dc) == 48_000 and raw_dc == raw_dt

        # Bit-exact sleep screen & BMP parity across all 4 sleep orientations + clock formats
        for orient in ("landscape", "landscape_ccw", "portrait", "preview_landscape"):
            for fmt in ("12h", "24h"):
                sc_dc = eink_mod.render_sleep_screen_1bit(
                    st_model, orient=orient, clock_fmt=fmt, now_epoch=epoch_fixed, bat=84
                )
                sc_dt = eink_mod.render_sleep_screen_1bit(
                    st_dict, orient=orient, clock_fmt=fmt, now_epoch=epoch_fixed, bat=84
                )
                assert np.array_equal(sc_dc, sc_dt), f"Sleep canvas mismatch orient={orient} fmt={fmt}"
        bmp_dc = eink_mod.render_sleep_bmp_bytes(
            st_model, orient="landscape", clock_fmt="12h", now_epoch=epoch_fixed, bat=84
        )
        bmp_dt = eink_mod.render_sleep_bmp_bytes(
            st_dict, orient="landscape", clock_fmt="12h", now_epoch=epoch_fixed, bat=84
        )
        assert len(bmp_dc) == 48_062 and bmp_dc == bmp_dt

        # Router helpers & CrossPoint builders accept both typed dataclasses and raw dicts
        cp_mod = crosspoint_mod if hasattr(crosspoint_mod, "_format_finish_time") else router_mod
        assert cp_mod._format_finish_time(st_model.job, dt_now=dt_fixed) == cp_mod._format_finish_time(
            st_dict["job"], dt_now=dt_fixed
        )
        assert cp_mod._format_remaining_duration(st_model.job) == cp_mod._format_remaining_duration(
            st_dict["job"]
        )
        if st_model.segments:
            assert cp_mod._format_finish_time(
                st_model.segments[0], dt_now=dt_fixed
            ) == cp_mod._format_finish_time(st_dict["segments"][0], dt_now=dt_fixed)
        if st_model.tools:
            assert cp_mod._format_finish_time(
                st_model.tools[0], dt_now=dt_fixed
            ) == cp_mod._format_finish_time(st_dict["tools"][0], dt_now=dt_fixed)
        assert cp_mod._format_elapsed_duration(st_model.machine) == cp_mod._format_elapsed_duration(
            st_dict["machine"]
        )

        cat_dc = cp_mod._build_crosspoint_catalog(st_model, base_url)
        cat_dt = cp_mod._build_crosspoint_catalog(st_dict, base_url)
        assert [it["id"] for it in cat_dc["items"]] == [it["id"] for it in cat_dt["items"]]
        det_dc = cp_mod._build_crosspoint_detail_html(st_model)
        det_dt = cp_mod._build_crosspoint_detail_html(st_dict)
        assert "Ordered Tool Sheet" in det_dc and "Ordered Tool Sheet" in det_dt
    finally:
        svc.shutdown()


def test_crosspoint_plugin_hub_custom_repository_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    End-to-end contract & regression tests for CoinCAM's CrossPoint Plugin Hub v1
    custom repository (`/api/monitor/crosspoint/hub/*`, #152/#153/#154/#155):
      1. Typed Plugin Hub dataclasses (`PluginHubCompatibility`, `PluginHubDetails`,
         `PluginHubEntry`, `PluginHubCatalog`) & `CompanionLinks.crosspoint_hub_catalog_url`
         exposed in `status["companion"]` and `status["lan_urls"]`.
      2. v1 `crosspoint-plugin-hub` schema on `/api/monitor/crosspoint/hub/catalog.json`,
         `/community-catalog.json`, `/hub`, and `/hub/` with direct `200 OK` (ZERO 3xx
         redirects under `follow_redirects=False` so CrossPoint `POST /api/relay` succeeds),
         `GET`/`HEAD`/`OPTIONS`, `Cache-Control: no-store`, CORS (`*`), and PNA (`true`),
         while keeping `/api/monitor/crosspoint/catalog.json` (`"items"` CNC job browse feed)
         100% non-colliding.
      3. `plugins[0]` validation (`name == "z1-monitor"`, `< 24` B, strict `MAJOR.MINOR.PATCH`
         `version`, `author == "CoinCAM"`, string `compatibility.firmware_family == "crosspoint"`,
         `plugin_api_min == 1`, numeric LAN IPv4 `base` ending with `/` across `localhost`,
         `127.0.0.1`, `[::1]`, `0.0.0.0`, and `.local` `Host` headers, `details.url` HTML <= 24 KiB).
      4. Simulated `pluginhub/plugin.js` first-install vs update (`config.json` preservation),
         per-file `GET`/`HEAD`/`OPTIONS` checks, strict `404` traversal/allowlist boundaries,
         and live disk hot-reload + list-form `firmware_family` normalization via `plugin_dir=tmp_plugin_dir`.
      5. Frontend `static/monitor.js` & `xteink_crosspoint_plugin/plugin.js` syntax, 100% DOM ID
         parity (`urlCrosspointHubCatalog`), and Node VM URL binding checks.
    """
    import dataclasses
    import ipaddress
    import re
    import shutil
    import subprocess
    from urllib.parse import urlparse

    from fastapi import FastAPI

    from z1_monitor import models as models_mod
    from z1_monitor.displays import crosspoint as crosspoint_mod
    from z1_monitor import router as router_mod
    from z1_monitor.core.service import MonitorService, detect_lan_ip

    repo_root = Path(__file__).resolve().parent.parent
    real_plugin_dir = repo_root / "devices" / "xteink_crosspoint_plugin"
    static_dir = repo_root / "static"

    # -------------------------------------------------------------------------
    # 1. Typed Plugin Hub Dataclasses & Companion URL Wiring
    # -------------------------------------------------------------------------
    for cls_name in (
        "PluginHubCompatibility",
        "PluginHubDetails",
        "PluginHubEntry",
        "PluginHubCatalog",
    ):
        cls_obj = getattr(models_mod, cls_name, None)
        assert cls_obj is not None and dataclasses.is_dataclass(cls_obj), f"Missing @dataclass {cls_name}"
        with pytest.raises(TypeError):
            cls_obj.ensure("not-a-mapping")  # type: ignore[arg-type]

    # Critical contract trap: list-form `firmware_family` / `requires` MUST serialize as CSV `str`, never `list`
    compat_from_list = models_mod.PluginHubCompatibility.from_dict(
        {"firmware_family": ["crosspoint"], "plugin_api_min": 1, "requires": ["wifi", "sd"]}
    )
    compat_dict = compat_from_list.to_dict()
    assert type(compat_dict["firmware_family"]) is str and compat_dict["firmware_family"] == "crosspoint"
    assert type(compat_dict["requires"]) is str and compat_dict["requires"] == "wifi,sd"
    assert type(compat_dict["plugin_api_min"]) is int and compat_dict["plugin_api_min"] == 1

    links = models_mod.CompanionLinks.from_base_url("http://192.168.1.42:8421/")
    assert links.crosspoint_hub_catalog_url == "http://192.168.1.42:8421/api/monitor/crosspoint/hub/catalog.json"
    assert models_mod.CompanionLinks.from_dict(links.to_dict()) == links

    # Real `detect_lan_ip()` returns a valid IPv4 literal; pin router's `detect_lan_ip` to a
    # deterministic RFC1918 LAN IPv4 so Host-header normalization is verified even offline.
    real_detected_ip = detect_lan_ip()
    assert isinstance(ipaddress.ip_address(real_detected_ip), ipaddress.IPv4Address)
    _patch_detect_lan_ip(monkeypatch, "192.168.1.42")

    # Verify the standalone `create_app()` serves the Hub catalog directly with zero redirects
    from z1_monitor.app import create_app

    app_svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "hub_app_uploads")
    try:
        main_client = TestClient(create_app(service=app_svc))
        r_main_hub = main_client.get(
            "/api/monitor/crosspoint/hub/catalog.json",
            headers={"Host": "localhost:8421"},
            follow_redirects=False,
        )
        assert r_main_hub.status_code == 200
        assert r_main_hub.json()["schema_version"] == 1
    finally:
        app_svc.shutdown()

    iso_svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "hub_uploads")
    try:
        hub_app = FastAPI()
        hub_app.include_router(router_mod.create_monitor_router(service=iso_svc))
        client = TestClient(hub_app)

        # Verify `/api/monitor/status` exposes `crosspoint_hub_catalog_url` in both `companion` & `lan_urls`
        st_resp = client.get("/api/monitor/status", headers={"Host": "localhost:8421"})
        assert st_resp.status_code == 200
        st_json = st_resp.json()
        expected_hub_url = "http://192.168.1.42:8421/api/monitor/crosspoint/hub/catalog.json"
        assert st_json["companion"]["crosspoint_hub_catalog_url"] == expected_hub_url
        assert st_json["lan_urls"]["crosspoint_hub_catalog_url"] == expected_hub_url
        assert st_json["companion"]["crosspoint_catalog"] == "http://192.168.1.42:8421/api/monitor/crosspoint/catalog.json"

        # ---------------------------------------------------------------------
        # 2. Catalog Index Endpoints, Zero 3xx Redirects, Headers & Non-Collision
        # ---------------------------------------------------------------------
        hub_index_paths = (
            "/api/monitor/crosspoint/hub/catalog.json",
            "/api/monitor/crosspoint/hub/community-catalog.json",
            "/api/monitor/crosspoint/hub",
            "/api/monitor/crosspoint/hub/",
        )
        canonical_doc = None
        for idx_path in hub_index_paths:
            r_get = client.get(idx_path, headers={"Host": "localhost:8421"}, follow_redirects=False)
            r_head = client.head(idx_path, headers={"Host": "localhost:8421"}, follow_redirects=False)
            r_opt = client.options(idx_path, headers={"Host": "localhost:8421"}, follow_redirects=False)

            for method_lbl, resp in (("GET", r_get), ("HEAD", r_head), ("OPTIONS", r_opt)):
                assert resp.status_code == 200, (
                    f"{method_lbl} {idx_path} returned {resp.status_code} (must be direct 200 OK, zero 3xx!)"
                )
                assert resp.headers.get("access-control-allow-origin") == "*"
                assert resp.headers.get("access-control-allow-private-network") == "true"
                allow_methods = (resp.headers.get("access-control-allow-methods") or "").upper()
                for m_tok in ("GET", "HEAD", "OPTIONS"):
                    assert m_tok in allow_methods
                assert "no-store" in (resp.headers.get("cache-control") or "").lower()

            assert len(r_get.content) > 0 and len(r_get.content) <= 1024 * 1024
            assert r_head.content == b""
            assert int(r_head.headers["content-length"]) == len(r_get.content)

            doc = r_get.json()
            assert doc["schema_version"] == 1
            assert isinstance(doc["name"], str) and len(doc["name"].strip()) > 0
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", doc["generated_at"]) is not None
            assert isinstance(doc["plugins"], list) and len(doc["plugins"]) == 1
            assert "items" not in doc, "Plugin Hub catalog must use 'plugins', never 'items'"
            if canonical_doc is None:
                canonical_doc = doc
            else:
                assert doc["plugins"] == canonical_doc["plugins"]

        # Verify on-device `device.json` CNC job browse feed at `/api/monitor/crosspoint/catalog.json` is untouched
        r_job_browse = client.get("/api/monitor/crosspoint/catalog.json", follow_redirects=False)
        assert r_job_browse.status_code == 200
        job_browse_doc = r_job_browse.json()
        assert isinstance(job_browse_doc.get("items"), list) and len(job_browse_doc["items"]) >= 2
        assert "plugins" not in job_browse_doc

        # ---------------------------------------------------------------------
        # 3. Validate `plugins[0]` Against `PLUGIN_HUB_CONTRACT.md` & `pluginhub/plugin.js`
        # ---------------------------------------------------------------------
        assert canonical_doc is not None
        entry = canonical_doc["plugins"][0]
        assert entry["name"] == "z1-monitor"
        assert re.fullmatch(r"^[a-z0-9][a-z0-9-]{0,63}$", entry["name"]) is not None
        assert len(entry["name"].encode("utf-8")) < 24
        assert isinstance(entry["title"], str) and len(entry["title"].strip()) > 0
        assert entry["author"] == "ChanSmith"
        real_repo_mf = json.loads((real_plugin_dir / "manifest.json").read_text(encoding="utf-8"))
        repo_ver = real_repo_mf["version"]
        assert re.fullmatch(r"^\d+\.\d+\.\d+$", repo_ver) is not None
        repo_maj, repo_min, repo_pat = (int(x) for x in repo_ver.split("."))
        assert (repo_maj, repo_min, repo_pat) >= (1, 2, 0)
        next_hub_ver = f"{repo_maj}.{repo_min}.{repo_pat + 1}"

        assert re.fullmatch(r"^\d+\.\d+\.\d+$", entry["version"]) is not None
        assert not entry["version"].startswith("v")
        assert entry["version"] == repo_ver

        # Plugin catalogs must NEVER include theme/wallpaper v2 fields (`sha256`, `bytes`, `asset_url`)
        for forbidden_key in ("sha256", "bytes", "size", "asset_url"):
            assert forbidden_key not in entry

        assert isinstance(entry["compatibility"], dict)
        assert type(entry["compatibility"]["firmware_family"]) is str
        assert entry["compatibility"]["firmware_family"] == "crosspoint"
        assert type(entry["compatibility"]["plugin_api_min"]) is int
        assert entry["compatibility"]["plugin_api_min"] == 1

        expected_files = ["manifest.json", "device.json", "config.json", "plugin.js", "README.md"]
        assert entry["files"] == expected_files
        assert "token.json" not in [f.lower() for f in entry["files"]]
        assert all("/" not in f and "\\" not in f and not f.startswith(".") for f in entry["files"])

        # Verify `base` is ALWAYS an absolute `http://<numeric-lan-ipv4>:<port>/.../z1-monitor/` ending in `/`
        # across loopback, IPv6, wildcard, and `.local` mDNS Host headers!
        for test_host in (
            "localhost:8421",
            "127.0.0.1:8421",
            "[::1]:8421",
            "0.0.0.0:8421",
            "mypc.local:8421",
            "10.24.36.48:9123",
            "10.24.36.48:80",
        ):
            r_h = client.get(
                "/api/monitor/crosspoint/hub/catalog.json",
                headers={"Host": test_host},
                follow_redirects=False,
            )
            assert r_h.status_code == 200
            p0 = r_h.json()["plugins"][0]
            base_str = p0["base"]
            assert base_str.startswith("http://") and base_str.endswith("/api/monitor/crosspoint/hub/plugins/z1-monitor/")
            parsed_base = urlparse(base_str)
            assert parsed_base.hostname is not None
            ip_obj = ipaddress.ip_address(parsed_base.hostname)
            assert isinstance(ip_obj, ipaddress.IPv4Address) and not ip_obj.is_loopback
            if test_host == "10.24.36.48:9123":
                assert base_str == "http://10.24.36.48:9123/api/monitor/crosspoint/hub/plugins/z1-monitor/"
            elif test_host == "10.24.36.48:80":
                assert base_str == "http://10.24.36.48/api/monitor/crosspoint/hub/plugins/z1-monitor/"
            else:
                assert base_str == "http://192.168.1.42:8421/api/monitor/crosspoint/hub/plugins/z1-monitor/"

        # Validate `details.url` HTML (`<= 24 KiB`, `GET`/`HEAD`/`OPTIONS`, zero `"M6"`)
        assert isinstance(entry.get("details"), dict)
        assert entry["details"]["format"] == "html"
        details_path = urlparse(entry["details"]["url"]).path
        assert details_path == "/api/monitor/crosspoint/hub/plugins/z1-monitor/details.html"
        r_det_get = client.get(details_path, follow_redirects=False)
        r_det_head = client.head(details_path, follow_redirects=False)
        r_det_opt = client.options(details_path, follow_redirects=False)
        assert r_det_get.status_code == 200 and r_det_head.status_code == 200 and r_det_opt.status_code == 200
        assert "text/html" in (r_det_get.headers.get("content-type") or "").lower()
        assert 0 < len(r_det_get.content) <= 24 * 1024
        assert r_det_head.content == b"" and int(r_det_head.headers["content-length"]) == len(r_det_get.content)
        det_html = r_det_get.text
        assert entry["title"] in det_html and entry["version"] in det_html and "ChanSmith" in det_html
        assert re.search(r"\bM6\b", det_html, re.IGNORECASE) is None
        assert client.get("/api/monitor/crosspoint/hub/plugins/unknown-plugin/details.html").status_code == 404

        # ---------------------------------------------------------------------
        # 4. Simulate `pluginhub/plugin.js` Loose-File Fetch, Security & Live Version Bump
        # ---------------------------------------------------------------------
        for rel in entry["files"]:
            asset_path = f"/api/monitor/crosspoint/hub/plugins/z1-monitor/{rel}"
            ra_get = client.get(asset_path, headers={"Host": "mypc.local:8421"}, follow_redirects=False)
            ra_head = client.head(asset_path, headers={"Host": "mypc.local:8421"}, follow_redirects=False)
            ra_opt = client.options(asset_path, headers={"Host": "mypc.local:8421"}, follow_redirects=False)
            assert ra_get.status_code == 200 and ra_head.status_code == 200 and ra_opt.status_code == 200
            assert len(ra_get.content) > 0, f"Hub file {rel} returned 0 bytes (ESP32 HttpDownloader rejects 0 B!)"
            assert ra_head.content == b""
            assert int(ra_head.headers["content-length"]) == len(ra_get.content)
            assert ra_get.headers.get("access-control-allow-origin") == "*"
            assert ra_get.headers.get("access-control-allow-private-network") == "true"
            assert "no-store" in (ra_get.headers.get("cache-control") or "").lower()

            if rel == "config.json":
                assert len(ra_get.content) <= 2048
                assert ra_get.content.endswith(b"\n")
                cfg_doc = ra_get.json()
                assert set(cfg_doc.keys()) >= {"host", "port", "orient", "fmt"}
                assert all(type(v) in (str, int) for v in cfg_doc.values()), (
                    f"config.json must contain strictly str/int values (no bool/float): {cfg_doc!r}"
                )
                assert cfg_doc["host"] == "192.168.1.42"
                assert isinstance(ipaddress.ip_address(cfg_doc["host"]), ipaddress.IPv4Address)
                assert cfg_doc["port"] == 8421
                assert cfg_doc["orient"] in ("landscape", "landscape_ccw", "portrait")
                assert cfg_doc["fmt"] in ("12h", "24h")
            elif rel == "manifest.json":
                mf_doc = ra_get.json()
                assert mf_doc["name"] == "z1-monitor"
                assert mf_doc["version"] == entry["version"]
                assert mf_doc["author"] == "ChanSmith"
                assert mf_doc["files"] == entry["files"]
                assert ra_get.content == (real_plugin_dir / rel).read_bytes()
            else:
                assert ra_get.content == (real_plugin_dir / rel).read_bytes()
                if rel == "README.md":
                    assert len(ra_get.content) <= 16 * 1024
                    assert re.search(r"\bM6\b", ra_get.text, re.IGNORECASE) is None
                elif rel == "device.json":
                    assert len(ra_get.content) <= 8 * 1024

        # Security boundary checks: unknown plugin, `token.json`, FAT aliases, path traversal, unindexed files
        for bad_url in (
            "/api/monitor/crosspoint/hub/plugins/other-plugin/manifest.json",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/token.json",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/TOKEN~1.JSO",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/CONFIG~1.JSO",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/../router.py",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/%2e%2e/router.py",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/%2e%2e%2frouter.py",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/..%5crouter.py",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/.hidden",
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/not-in-manifest.txt",
        ):
            r_bad = client.get(bad_url, follow_redirects=False)
            assert r_bad.status_code == 404, f"Expected 404 for {bad_url}, got {r_bad.status_code}"

        # Temporary `plugin_dir` copy: simulate `pluginhub/plugin.js` install -> live `1.2.0` -> `1.2.1`
        # version bump + list-form `["crosspoint"]` compatibility normalization WITHOUT recreating the router!
        tmp_plugin_dir = tmp_path / "tmp_xteink_plugin"
        shutil.copytree(real_plugin_dir, tmp_plugin_dir)
        # Drop an unindexed file inside `tmp_plugin_dir` to prove disk files outside `manifest.json["files"]` 404
        (tmp_plugin_dir / "secret_extra.txt").write_text("do not serve", encoding="utf-8")

        tmp_app = FastAPI()
        tmp_app.include_router(router_mod.create_monitor_router(service=iso_svc, plugin_dir=tmp_plugin_dir))
        tmp_client = TestClient(tmp_app)

        assert (
            tmp_client.get(
                "/api/monitor/crosspoint/hub/plugins/z1-monitor/secret_extra.txt",
                follow_redirects=False,
            ).status_code
            == 404
        )

        # Step A: First install (`sd_dir/config.json` absent -> downloads all 5 files incl. pre-filled `config.json`)
        cat_v120 = tmp_client.get(
            "/api/monitor/crosspoint/hub/catalog.json",
            headers={"Host": "localhost:8421"},
            follow_redirects=False,
        ).json()
        p_v120 = cat_v120["plugins"][0]
        assert p_v120["version"] == repo_ver

        sd_dir = tmp_path / "mock_sd_crosspoint_plugins" / p_v120["name"]
        sd_dir.mkdir(parents=True, exist_ok=True)
        for rel in p_v120["files"]:
            if rel.lower() == "config.json" and (sd_dir / "config.json").is_file():
                continue
            rel_url_path = urlparse(p_v120["base"] + rel).path
            r_dl = tmp_client.get(rel_url_path, headers={"Host": "localhost:8421"}, follow_redirects=False)
            assert r_dl.status_code == 200 and len(r_dl.content) > 0
            (sd_dir / rel).write_bytes(r_dl.content)

        installed_cfg_initial = json.loads((sd_dir / "config.json").read_text(encoding="utf-8"))
        assert installed_cfg_initial["host"] == "192.168.1.42" and installed_cfg_initial["port"] == 8421

        # User customizes `config.json` on the reader SD card
        custom_user_cfg = {"host": "192.168.1.200", "port": 9420, "orient": "portrait", "fmt": "24h"}
        (sd_dir / "config.json").write_text(json.dumps(custom_user_cfg, indent=2) + "\n", encoding="utf-8")

        # Step B: Bump `manifest.json["version"]` to `next_hub_ver` AND set list-form `"firmware_family": ["crosspoint"]`
        # + update `plugin.js` on disk WITHOUT recreating `tmp_app` or `tmp_client`!
        mf_tmp = json.loads((tmp_plugin_dir / "manifest.json").read_text(encoding="utf-8"))
        mf_tmp["version"] = next_hub_ver
        mf_tmp["compatibility"] = {"firmware_family": ["crosspoint"], "plugin_api_min": 1}
        (tmp_plugin_dir / "manifest.json").write_text(json.dumps(mf_tmp, indent=2) + "\n", encoding="utf-8")
        updated_pjs = (tmp_plugin_dir / "plugin.js").read_text(encoding="utf-8") + f"\n// v{next_hub_ver} live update\n"
        (tmp_plugin_dir / "plugin.js").write_text(updated_pjs, encoding="utf-8")

        cat_v121 = tmp_client.get(
            "/api/monitor/crosspoint/hub/catalog.json",
            headers={"Host": "localhost:8421"},
            follow_redirects=False,
        ).json()
        p_v121 = cat_v121["plugins"][0]
        assert p_v121["version"] == next_hub_ver, "Hub catalog.json did not reflect live manifest.json version bump!"
        assert type(p_v121["compatibility"]["firmware_family"]) is str
        assert p_v121["compatibility"]["firmware_family"] == "crosspoint"
        assert p_v121["compatibility"]["plugin_api_min"] == 1

        mf_live_resp = tmp_client.get(
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/manifest.json",
            follow_redirects=False,
        )
        assert mf_live_resp.status_code == 200
        assert mf_live_resp.json()["version"] == next_hub_ver

        det_live_resp = tmp_client.get(
            "/api/monitor/crosspoint/hub/plugins/z1-monitor/details.html",
            follow_redirects=False,
        )
        assert det_live_resp.status_code == 200 and next_hub_ver in det_live_resp.text

        # Simulate `pluginhub/plugin.js` Update (`next_hub_ver` > installed `repo_ver`, `sd_dir/config.json` exists -> preserved!)
        installed_mf_before = json.loads((sd_dir / "manifest.json").read_text(encoding="utf-8"))
        assert tuple(int(x) for x in p_v121["version"].split(".")) > tuple(
            int(x) for x in installed_mf_before["version"].split(".")
        )
        preserved_files: list[str] = []
        for rel in p_v121["files"]:
            if rel.lower() == "config.json" and (sd_dir / "config.json").is_file():
                preserved_files.append(rel)
                continue
            rel_url_path = urlparse(p_v121["base"] + rel).path
            r_upd = tmp_client.get(rel_url_path, headers={"Host": "localhost:8421"}, follow_redirects=False)
            assert r_upd.status_code == 200 and len(r_upd.content) > 0
            (sd_dir / rel).write_bytes(r_upd.content)

        assert preserved_files == ["config.json"]
        assert json.loads((sd_dir / "config.json").read_text(encoding="utf-8")) == custom_user_cfg
        assert json.loads((sd_dir / "manifest.json").read_text(encoding="utf-8"))["version"] == next_hub_ver
        assert f"// v{next_hub_ver} live update" in (sd_dir / "plugin.js").read_text(encoding="utf-8")

        # Step C: Reject malformed `manifest.json` rules (`v`-prefixed version, `token.json` in files, 0-byte asset)
        for bad_patch in (
            {"version": "v1.2.1"},
            {"files": ["manifest.json", "device.json", "token.json"]},
        ):
            bad_mf = {**mf_tmp, **bad_patch}
            (tmp_plugin_dir / "manifest.json").write_text(json.dumps(bad_mf), encoding="utf-8")
            assert (
                tmp_client.get("/api/monitor/crosspoint/hub/catalog.json", follow_redirects=False).status_code
                == 500
            )
        # Restore valid manifest, then test 0-byte asset rejection
        (tmp_plugin_dir / "manifest.json").write_text(json.dumps(mf_tmp), encoding="utf-8")
        (tmp_plugin_dir / "README.md").write_bytes(b"")
        assert (
            tmp_client.get("/api/monitor/crosspoint/hub/catalog.json", follow_redirects=False).status_code
            == 500
        )

        # ---------------------------------------------------------------------
        # 5. Frontend & Static Asset Verification (`monitor.js`, `monitor.html`, `plugin.js`)
        # ---------------------------------------------------------------------
        node_bin = shutil.which("node")
        assert node_bin is not None

        mon_js_bytes = (static_dir / "monitor.js").read_bytes()
        chk_mon = subprocess.run(
            [node_bin, "--input-type=module", "--check"],
            input=mon_js_bytes,
            capture_output=True,
        )
        assert chk_mon.returncode == 0, chk_mon.stderr.decode("utf-8", "replace")

        chk_plug = subprocess.run(
            [node_bin, "--check", str(real_plugin_dir / "plugin.js")],
            capture_output=True,
            text=True,
        )
        assert chk_plug.returncode == 0, chk_plug.stderr

        mon_js = mon_js_bytes.decode("utf-8")
        mon_html = (static_dir / "monitor.html").read_text(encoding="utf-8")
        js_ids = set(re.findall(r'(?:getElementById|\$)\(\s*["\']([^"\']+)["\']\s*\)', mon_js))
        html_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', mon_html))
        copy_targets = set(re.findall(r'\bdata-copy-target=["\']([^"\']+)["\']', mon_html))
        assert js_ids == html_ids
        assert "urlCrosspointHubCatalog" in html_ids
        assert "urlCrosspointHubCatalog" in copy_targets
        assert "/api/monitor/crosspoint/hub/catalog.json" in mon_html
        assert re.search(r"\bM6\b", mon_html, re.IGNORECASE) is None
        assert re.search(r"\bM6\b", mon_js, re.IGNORECASE) is None

        # Verify `renderJobLoaderAndUrls(status)` populates `els.urlCrosspointHubCatalog.textContent`
        node_hub_ui_harness = """
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

let code = fs.readFileSync(process.argv[1], "utf8").replace(/\\binit\\(\\)\\s*;\\s*$/, "");
const elMap = new Map();
const getEl = (id) => {
  if (!elMap.has(id)) {
    elMap.set(id, {
      id, textContent: "", value: "", href: "", hidden: false, disabled: false, open: false,
      style: {}, dataset: {},
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener() {}, appendChild() {}, setAttribute() {}, removeAttribute() {},
      getAttribute: () => null,
      getBoundingClientRect: () => ({ left: 0, width: 100 }),
    });
  }
  return elMap.get(id);
};
const ctx = vm.createContext({
  assert,
  document: {
    getElementById: getEl,
    createElement: (tag) => getEl("__created_" + tag),
    querySelectorAll: () => [],
    documentElement: { setAttribute() {}, removeAttribute() {} },
  },
  window: { location: { search: "", origin: "http://192.168.1.42:8421" } },
  localStorage: { getItem: () => null, setItem() {} },
  performance: { now: () => 1000 },
  URLSearchParams,
  Number, Math, String, Array, Object, Boolean, Date, JSON, RegExp,
  setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1,
});
vm.runInContext(code, ctx);
vm.runInContext(`
  renderJobLoaderAndUrls({
    job: { loaded: false },
    companion: { crosspoint_hub_catalog_url: "http://192.168.1.42:8421/api/monitor/crosspoint/hub/catalog.json" },
    lan_urls: { crosspoint_catalog: "http://192.168.1.42:8421/api/monitor/crosspoint/catalog.json" },
  });
  assert.strictEqual(
    els.urlCrosspointHubCatalog.textContent,
    "http://192.168.1.42:8421/api/monitor/crosspoint/hub/catalog.json"
  );
  assert.strictEqual(
    els.urlCrosspointCatalog.textContent,
    "http://192.168.1.42:8421/api/monitor/crosspoint/catalog.json"
  );

  // Fallback to lan_urls.crosspoint_hub_catalog_url, then origin fallback
  renderJobLoaderAndUrls({
    job: { loaded: false },
    companion: {},
    lan_urls: { crosspoint_hub_catalog_url: "http://10.0.0.5:8421/api/monitor/crosspoint/hub/catalog.json" },
  });
  assert.strictEqual(
    els.urlCrosspointHubCatalog.textContent,
    "http://10.0.0.5:8421/api/monitor/crosspoint/hub/catalog.json"
  );

  renderJobLoaderAndUrls({ job: { loaded: false }, companion: {}, lan_urls: {} });
  assert.strictEqual(
    els.urlCrosspointHubCatalog.textContent,
    "http://192.168.1.42:8421/api/monitor/crosspoint/hub/catalog.json"
  );
`, ctx);
"""
        run_hub_vm = subprocess.run(
            [node_bin, "-e", node_hub_ui_harness, str(static_dir / "monitor.js")],
            capture_output=True,
            text=True,
        )
        assert run_hub_vm.returncode == 0, f"monitor.js Hub URL VM check failed: {run_hub_vm.stderr}"
    finally:
        iso_svc.shutdown()


def test_crosspoint_plugin_auto_patch_version_bump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    End-to-end unit & integration verification for CrossPoint Plugin Auto Patch Version Bump:
    1. Repo baseline invariants (`xteink_crosspoint_plugin/manifest.json` == `"1.2.0"`,
       `.version_state.json` matches exact `compute_crosspoint_plugin_content_sha256`,
       `.version_state.json` returns `404` on Hub loose-file routes and is excluded from `plugin.zip`).
    2. Startup auto-patch bump (`create_monitor_router`) using isolated `tmp_path` copies:
       first-run state seeding without bump, repeat-startup idempotency, unbumped `plugin.js` edit
       bumping `"1.2.0"` -> `"1.2.1"`, and zero double-bump on subsequent startup.
    3. Live refresh auto-patch bump without server restart across `catalog.json`, `manifest.json`,
       `details.html`, and `plugin.zip` when `device.json`, `README.md`, or non-`version` fields
       in `manifest.json` change.
    4. Manual minor (`"1.3.0"`) and major (`"2.0.0"`) version bumps respected without extra `+1`,
       recording the new hash so the next unbumped edit bumps `"1.3.0"` -> `"1.3.1"` / `"2.0.0"` -> `"2.0.1"`.
    5. Invalid/corrupt `manifest.json` (`"v..."` or malformed JSON) returns `500` without mutating
       or corrupting `manifest.json` or `.version_state.json`, and router startup tolerates invalid/missing dirs.
    """
    from fastapi import FastAPI
    import re
    import shutil

    from z1_monitor.displays import crosspoint as crosspoint_mod
    from z1_monitor import router as router_mod
    from z1_monitor.core.service import MonitorService

    _patch_detect_lan_ip(monkeypatch, "192.168.1.42")

    repo_root = Path(__file__).resolve().parent.parent
    real_plugin_dir = repo_root / "devices" / "xteink_crosspoint_plugin"
    real_manifest_path = real_plugin_dir / "manifest.json"
    real_state_path = real_plugin_dir / ".version_state.json"
    real_readme_path = real_plugin_dir / "README.md"

    real_manifest_before = real_manifest_path.read_bytes()
    real_state_before = real_state_path.read_bytes()

    iso_svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "ver_bump_uploads")
    try:
        # ---------------------------------------------------------------------
        # 1. Verify Repo Baseline (`xteink_crosspoint_plugin/`)
        # ---------------------------------------------------------------------
        assert real_manifest_path.is_file()
        assert real_state_path.is_file()

        real_mf_doc = json.loads(real_manifest_path.read_text(encoding="utf-8"))
        assert real_mf_doc["name"] == "z1-monitor"
        v0 = real_mf_doc["version"]
        assert re.fullmatch(r"^\d+\.\d+\.\d+$", v0) is not None
        v0_maj, v0_min, v0_pat = (int(x) for x in v0.split("."))
        assert (v0_maj, v0_min, v0_pat) >= (1, 2, 0)
        v1 = f"{v0_maj}.{v0_min}.{v0_pat + 1}"
        v2 = f"{v0_maj}.{v0_min}.{v0_pat + 2}"
        v3 = f"{v0_maj}.{v0_min}.{v0_pat + 3}"
        v4 = f"{v0_maj}.{v0_min}.{v0_pat + 4}"
        v_minor_base = f"{v0_maj}.{v0_min + 1}.0"
        v_minor_patch = f"{v0_maj}.{v0_min + 1}.1"
        v_major_base = f"{v0_maj + 1}.0.0"
        v_major_patch = f"{v0_maj + 1}.0.1"

        expected_real_sha = (getattr(router_mod, 'compute_crosspoint_plugin_content_sha256', None) or crosspoint_mod.compute_crosspoint_plugin_content_sha256)(real_plugin_dir)
        assert re.fullmatch(r"^[0-9a-f]{64}$", expected_real_sha) is not None

        real_state_doc = json.loads(real_state_path.read_text(encoding="utf-8"))
        assert real_state_doc == {
            "plugin": "z1-monitor",
            "version": v0,
            "content_sha256": expected_real_sha,
        }

        # README.md contract checks (<= 16 KB, zero "M6", documents auto patch bump)
        readme_bytes = real_readme_path.read_bytes()
        assert 0 < len(readme_bytes) <= 16 * 1024
        readme_txt = readme_bytes.decode("utf-8")
        assert re.search(r"\bM6\b", readme_txt, re.IGNORECASE) is None
        assert "1.2.1" in readme_txt

        # Verify `.version_state.json` is NEVER served via Hub loose-file routes and NEVER inside `plugin.zip`
        base_app = FastAPI()
        base_app.include_router(router_mod.create_monitor_router(service=iso_svc, plugin_dir=real_plugin_dir))
        base_client = TestClient(base_app)

        for method_fn in (base_client.get, base_client.head):
            r_state = method_fn(
                "/api/monitor/crosspoint/hub/plugins/z1-monitor/.version_state.json",
                follow_redirects=False,
            )
            assert r_state.status_code == 404

        r_real_zip = base_client.get("/api/monitor/crosspoint/plugin.zip", follow_redirects=False)
        assert r_real_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_real_zip.content), "r") as zf:
            zip_names = zf.namelist()
            assert not any(".version_state.json" in n for n in zip_names)
            assert json.loads(zf.read("z1-monitor/manifest.json").decode("utf-8"))["version"] == v0

        # Confirm repo baseline files remained byte-for-byte untouched
        assert real_manifest_path.read_bytes() == real_manifest_before
        assert real_state_path.read_bytes() == real_state_before

        # ---------------------------------------------------------------------
        # 2. Isolated `tmp_plugin_dir`: Startup Auto-Patch Bump (`create_monitor_router`)
        # ---------------------------------------------------------------------
        tmp_plugin_dir = tmp_path / "tmp_plugin_auto_ver"
        shutil.copytree(real_plugin_dir, tmp_plugin_dir)
        tmp_manifest = tmp_plugin_dir / "manifest.json"
        tmp_state = tmp_plugin_dir / ".version_state.json"
        tmp_plugin_js = tmp_plugin_dir / "plugin.js"
        tmp_device_json = tmp_plugin_dir / "device.json"
        tmp_readme = tmp_plugin_dir / "README.md"
        tmp_config_json = tmp_plugin_dir / "config.json"

        # Remove `.version_state.json` first to verify fresh-baseline seeding at `v0` without bumping
        tmp_state.unlink()
        assert not tmp_state.exists()

        def _make_client_for_startup() -> TestClient:
            t_app = FastAPI()
            t_app.include_router(router_mod.create_monitor_router(service=iso_svc, plugin_dir=tmp_plugin_dir))
            return TestClient(t_app)

        startup_client_1 = _make_client_for_startup()
        assert tmp_state.is_file()
        assert json.loads(tmp_manifest.read_text(encoding="utf-8"))["version"] == v0
        seeded_sha = (getattr(router_mod, 'compute_crosspoint_plugin_content_sha256', None) or crosspoint_mod.compute_crosspoint_plugin_content_sha256)(tmp_plugin_dir)
        assert json.loads(tmp_state.read_text(encoding="utf-8")) == {
            "plugin": "z1-monitor",
            "version": v0,
            "content_sha256": seeded_sha,
        }
        assert (
            startup_client_1.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"]
            == v0
        )

        # Repeat startup when no files changed -> stays `v0` (pure no-op)
        startup_client_2 = _make_client_for_startup()
        noop_sync = (getattr(router_mod, 'sync_crosspoint_plugin_version', None) or crosspoint_mod.sync_crosspoint_plugin_version)(tmp_plugin_dir)
        assert noop_sync["bumped"] is False
        assert noop_sync["version"] == v0
        assert json.loads(tmp_manifest.read_text(encoding="utf-8"))["version"] == v0
        assert (
            startup_client_2.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"]
            == v0
        )

        # Modify `plugin.js` WITHOUT touching `manifest.json`, then simulate server startup
        tmp_plugin_js.write_text(
            tmp_plugin_js.read_text(encoding="utf-8") + "\n// startup auto-bump test edit\n",
            encoding="utf-8",
        )
        assert json.loads(tmp_manifest.read_text(encoding="utf-8"))["version"] == v0

        startup_client_3 = _make_client_for_startup()
        assert json.loads(tmp_manifest.read_text(encoding="utf-8"))["version"] == v1
        sha_after_pjs = (getattr(router_mod, 'compute_crosspoint_plugin_content_sha256', None) or crosspoint_mod.compute_crosspoint_plugin_content_sha256)(tmp_plugin_dir)
        assert sha_after_pjs != seeded_sha
        assert json.loads(tmp_state.read_text(encoding="utf-8")) == {
            "plugin": "z1-monitor",
            "version": v1,
            "content_sha256": sha_after_pjs,
        }
        cat_121 = startup_client_3.get("/api/monitor/crosspoint/hub/catalog.json").json()
        assert cat_121["plugins"][0]["version"] == v1

        # Subsequent startup with no further edits stays at `v1` (no double-bump!)
        startup_client_4 = _make_client_for_startup()
        assert json.loads(tmp_manifest.read_text(encoding="utf-8"))["version"] == v1
        assert (
            startup_client_4.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"]
            == v1
        )

        # ---------------------------------------------------------------------
        # 3. Live Refresh Auto-Patch Bump (Without Recreating Router / Server Restart)
        # ---------------------------------------------------------------------
        live_client = startup_client_4

        # 3a. Edit `device.json` while router is running -> `GET .../hub/catalog.json` bumps `v1` -> `v2`
        dev_doc = json.loads(tmp_device_json.read_text(encoding="utf-8"))
        dev_doc["catalog_note"] = "live device.json refresh check"
        tmp_device_json.write_text(json.dumps(dev_doc, indent=2) + "\n", encoding="utf-8")

        r_cat_122 = live_client.get("/api/monitor/crosspoint/hub/catalog.json", follow_redirects=False)
        assert r_cat_122.status_code == 200
        assert r_cat_122.json()["plugins"][0]["version"] == v2
        assert json.loads(tmp_manifest.read_text(encoding="utf-8"))["version"] == v2

        # Repeat GETs on catalog.json, manifest.json, details.html, and plugin.zip stay at `v2`
        assert live_client.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"] == v2
        assert (
            live_client.get("/api/monitor/crosspoint/hub/plugins/z1-monitor/manifest.json").json()["version"]
            == v2
        )
        assert v2 in live_client.get("/api/monitor/crosspoint/hub/plugins/z1-monitor/details.html").text
        r_zip_122 = live_client.get("/api/monitor/crosspoint/plugin.zip")
        assert r_zip_122.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_zip_122.content), "r") as zf:
            assert not any(".version_state.json" in n for n in zf.namelist())
            assert json.loads(zf.read("z1-monitor/manifest.json").decode("utf-8"))["version"] == v2

        # 3b. Edit `README.md` while running -> hitting loose `manifest.json` first bumps `v2` -> `v3`
        tmp_readme.write_text(
            tmp_readme.read_text(encoding="utf-8") + "\n<!-- live readme edit -->\n",
            encoding="utf-8",
        )
        r_mf_123 = live_client.get("/api/monitor/crosspoint/hub/plugins/z1-monitor/manifest.json")
        assert r_mf_123.status_code == 200
        assert r_mf_123.json()["version"] == v3
        assert live_client.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"] == v3

        # 3c. Edit non-`version` field in `manifest.json` (`description`) while running ->
        # hitting `plugin.zip` first bumps `v3` -> `v4` and stays `v4` on repeat GETs
        mf_desc_edit = json.loads(tmp_manifest.read_text(encoding="utf-8"))
        assert mf_desc_edit["version"] == v3
        mf_desc_edit["description"] = mf_desc_edit["description"] + " [Updated metadata]"
        tmp_manifest.write_text(json.dumps(mf_desc_edit, indent=2) + "\n", encoding="utf-8")

        r_zip_124 = live_client.get("/api/monitor/crosspoint/plugin.zip")
        assert r_zip_124.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_zip_124.content), "r") as zf:
            zip_mf_124 = json.loads(zf.read("z1-monitor/manifest.json").decode("utf-8"))
            assert zip_mf_124["version"] == v4
            assert zip_mf_124["description"].endswith("[Updated metadata]")
        assert json.loads(tmp_manifest.read_text(encoding="utf-8"))["version"] == v4
        assert live_client.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"] == v4

        # ---------------------------------------------------------------------
        # 4. Manual Minor & Major Version Bumps Respected
        # ---------------------------------------------------------------------
        # 4a. Modify `plugin.js` AND manually set `manifest.json["version"] = v_minor_base`
        tmp_plugin_js.write_text(
            tmp_plugin_js.read_text(encoding="utf-8") + f"\n// manual minor v{v_minor_base} feature\n",
            encoding="utf-8",
        )
        mf_130 = json.loads(tmp_manifest.read_text(encoding="utf-8"))
        mf_130["version"] = v_minor_base
        tmp_manifest.write_text(json.dumps(mf_130, indent=2) + "\n", encoding="utf-8")

        manual_client_130 = _make_client_for_startup()
        assert json.loads(tmp_manifest.read_text(encoding="utf-8"))["version"] == v_minor_base
        state_130 = json.loads(tmp_state.read_text(encoding="utf-8"))
        assert state_130["version"] == v_minor_base
        assert state_130["content_sha256"] == (getattr(router_mod, 'compute_crosspoint_plugin_content_sha256', None) or crosspoint_mod.compute_crosspoint_plugin_content_sha256)(tmp_plugin_dir)
        assert (
            manual_client_130.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"]
            == v_minor_base
        )

        # Next unbumped edit to `plugin.js` bumps `v_minor_base` -> `v_minor_patch`
        tmp_plugin_js.write_text(
            tmp_plugin_js.read_text(encoding="utf-8") + f"\n// follow-up unbumped patch after {v_minor_base}\n",
            encoding="utf-8",
        )
        sync_131 = (getattr(router_mod, 'sync_crosspoint_plugin_version', None) or crosspoint_mod.sync_crosspoint_plugin_version)(tmp_plugin_dir)
        assert sync_131["bumped"] is True
        assert sync_131["previous_version"] == v_minor_base
        assert sync_131["version"] == v_minor_patch
        assert json.loads(tmp_manifest.read_text(encoding="utf-8"))["version"] == v_minor_patch

        # 4b. Modify `config.json` AND manually set `manifest.json["version"] = v_major_base`
        cfg_200 = json.loads(tmp_config_json.read_text(encoding="utf-8"))
        cfg_200["fmt"] = "24h"
        tmp_config_json.write_text(json.dumps(cfg_200, indent=2) + "\n", encoding="utf-8")
        mf_200 = json.loads(tmp_manifest.read_text(encoding="utf-8"))
        mf_200["version"] = v_major_base
        tmp_manifest.write_text(json.dumps(mf_200, indent=2) + "\n", encoding="utf-8")

        sync_200 = (getattr(router_mod, 'sync_crosspoint_plugin_version', None) or crosspoint_mod.sync_crosspoint_plugin_version)(tmp_plugin_dir)
        assert sync_200["bumped"] is False
        assert sync_200["previous_version"] == v_minor_patch
        assert sync_200["version"] == v_major_base
        assert (
            manual_client_130.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"]
            == v_major_base
        )

        # Next unbumped edit bumps `v_major_base` -> `v_major_patch`
        tmp_plugin_js.write_text(
            tmp_plugin_js.read_text(encoding="utf-8") + f"\n// follow-up unbumped patch after {v_major_base}\n",
            encoding="utf-8",
        )
        assert (
            manual_client_130.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"]
            == v_major_patch
        )

        # ---------------------------------------------------------------------
        # 5. Invalid Manifest Safety (`500` on Hub/Zip Without Corrupting Files)
        # ---------------------------------------------------------------------
        saved_valid_mf_bytes = tmp_manifest.read_bytes()
        saved_valid_state_bytes = tmp_state.read_bytes()

        # 5a. `v`-prefixed version in `manifest.json`
        bad_ver_doc = json.loads(saved_valid_mf_bytes.decode("utf-8"))
        bad_ver_doc["version"] = f"v{v_major_patch}"
        bad_ver_raw = (json.dumps(bad_ver_doc, indent=2) + "\n").encode("utf-8")
        tmp_manifest.write_bytes(bad_ver_raw)

        assert manual_client_130.get("/api/monitor/crosspoint/hub/catalog.json").status_code == 500
        assert (
            manual_client_130.get("/api/monitor/crosspoint/hub/plugins/z1-monitor/manifest.json").status_code
            == 500
        )
        assert manual_client_130.get("/api/monitor/crosspoint/plugin.zip").status_code == 500
        # Neither `manifest.json` nor `.version_state.json` was overwritten!
        assert tmp_manifest.read_bytes() == bad_ver_raw
        assert tmp_state.read_bytes() == saved_valid_state_bytes

        # 5b. Truncated / invalid JSON in `manifest.json` (e.g. mid-save in editor)
        truncated_raw = b'{"name": "z1-monitor", "version": '
        tmp_manifest.write_bytes(truncated_raw)
        assert manual_client_130.get("/api/monitor/crosspoint/hub/catalog.json").status_code == 500
        assert manual_client_130.get("/api/monitor/crosspoint/plugin.zip").status_code == 500
        assert tmp_manifest.read_bytes() == truncated_raw
        assert tmp_state.read_bytes() == saved_valid_state_bytes

        # Startup with corrupt `manifest.json` or nonexistent `plugin_dir` never crashes router creation
        _make_client_for_startup()
        missing_app = FastAPI()
        missing_app.include_router(
            router_mod.create_monitor_router(service=iso_svc, plugin_dir=tmp_path / "does_not_exist")
        )
        assert TestClient(missing_app).get("/api/monitor/crosspoint/hub/catalog.json").status_code == 500

        # Restoring valid `manifest.json` immediately recovers `200 OK`
        tmp_manifest.write_bytes(saved_valid_mf_bytes)
        assert (
            manual_client_130.get("/api/monitor/crosspoint/hub/catalog.json").json()["plugins"][0]["version"]
            == v_major_patch
        )

        # Final check: real repo files were never mutated!
        assert real_manifest_path.read_bytes() == real_manifest_before
        assert real_state_path.read_bytes() == real_state_before
    finally:
        iso_svc.shutdown()


def test_companion_copy_buttons_and_pwa_installability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    End-to-end verification for Companion Modal Copy Buttons (#167/#168) and
    Phone PWA Manifest, Crisp PNG Icons, Service Worker & Guide Card 1 (#169/#170):
    1. Syntax & DOM Parity:
       - `node --input-type=module --check < static/monitor.js` passes.
       - 100% DOM ID parity (`109 == 109`) between `static/monitor.js` and `static/monitor.html`.
       - Every `data-copy-target` in `static/monitor.html` points to an existing element ID
         (`urlWebApp`, `urlSleepBmp`, `urlCrosspointHubCatalog`, `urlCrosspointCatalog`,
         `urlSummaryJson`, `urlEinkBin`).
    2. Behavioral Copy Tests across all 4 Real-World Clipboard Environments (Node VM + TestClient):
       - (1) HTTP LAN Insecure Context (`window.isSecureContext = false`, `navigator.clipboard = undefined`):
         synchronously invokes `document.execCommand("copy")` inside `.modal-dialog` on all 6 buttons
         with exact expected URL, sets `"Copied ✓"` + `is-copied`, restores `"Copy"` after `1500ms`,
         and preserves `"Copy"` under rapid double-clicks.
       - (2) Embedded Webview / Restricted Secure Context (`isSecureContext = true`, `writeText`
         rejects with `NotAllowedError`): falls back to `document.execCommand("copy")` and shows `"Copied ✓"`.
       - (3) Normal Secure Context (`isSecureContext = true`, `writeText` resolves): writes exact URL
         via `navigator.clipboard.writeText` without calling `execCommand`, and shows `"Copied ✓"`.
       - (4) Total Lockout (`navigator.clipboard` unavailable AND `execCommand("copy")` returns `false`):
         selects `targetEl` via `window.getSelection()` + `createRange().selectNodeContents(targetEl)`,
         displays `"Ctrl+C to copy"` for `1800ms`, normalizes relative `/api/...` paths to
         `${window.location.origin}/api/...`, and supports click-to-select on `.url-copy-row code`.
    3. Standalone `create_standalone_app()` `Cache-Control: no-store` Parity on `/monitor` & `/static/*`.
    4. PWA Manifest, PNG App Icons (`180`, `192`, `512`, `512-maskable`), Service Worker & HTML Wiring.
    """
    import re
    import shutil
    import subprocess

    from z1_monitor.displays import crosspoint as crosspoint_mod
    from z1_monitor import router as router_mod
    from z1_monitor.app import create_app

    _patch_detect_lan_ip(monkeypatch, "192.168.1.42")

    repo_root = Path(__file__).resolve().parent.parent
    static_dir = repo_root / "static"
    real_plugin_dir = repo_root / "devices" / "xteink_crosspoint_plugin"
    manifest_before = (real_plugin_dir / "manifest.json").read_bytes()
    state_before = (real_plugin_dir / ".version_state.json").read_bytes()

    # -------------------------------------------------------------------------
    # 1. Syntax, CSS, HTML PWA Wiring & 100% DOM Parity (`109 == 109`)
    # -------------------------------------------------------------------------
    node_bin = shutil.which("node")
    assert node_bin is not None

    mon_js_bytes = (static_dir / "monitor.js").read_bytes()
    chk_mon = subprocess.run(
        [node_bin, "--input-type=module", "--check"],
        input=mon_js_bytes,
        capture_output=True,
    )
    assert chk_mon.returncode == 0, chk_mon.stderr.decode("utf-8", "replace")

    mon_js = mon_js_bytes.decode("utf-8")
    mon_html = (static_dir / "monitor.html").read_text(encoding="utf-8")
    mon_css = (static_dir / "monitor.css").read_text(encoding="utf-8")

    js_ids = set(re.findall(r'(?:getElementById|\$)\(\s*["\']([^"\']+)["\']\s*\)', mon_js))
    html_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', mon_html))
    assert len(js_ids) == 108 and len(html_ids) == 108, (
        f"Expected 108 == 108 DOM IDs, got js={len(js_ids)} html={len(html_ids)} "
        f"diff={js_ids.symmetric_difference(html_ids)}"
    )
    assert js_ids == html_ids

    copy_targets_list = re.findall(r'\bdata-copy-target=["\']([^"\']+)["\']', mon_html)
    expected_copy_targets = {
        "urlWebApp",
        "urlSleepBmp",
        "urlCrosspointHubCatalog",
        "urlCrosspointCatalog",
        "urlSummaryJson",
        "urlEinkBin",
    }
    assert len(copy_targets_list) == 6
    assert set(copy_targets_list) == expected_copy_targets
    assert expected_copy_targets.issubset(html_ids)

    # CSS `.btn.is-copied` dark mode + `[data-theme="eink"]` high-contrast styling
    assert ".btn.is-copied" in mon_css
    assert '[data-theme="eink"] .btn.is-copied' in mon_css

    # HTML `<head>` PWA links, SW registration, and separated Android Chrome vs iOS Safari Guide Card 1
    assert '<link rel="manifest" href="/api/monitor/manifest.webmanifest"' in mon_html
    assert 'href="/api/monitor/icon-192.png"' in mon_html and 'sizes="192x192"' in mon_html
    assert 'rel="apple-touch-icon"' in mon_html and 'href="/api/monitor/icon-180.png"' in mon_html
    assert 'navigator.serviceWorker.register("/api/monitor/sw.js", { scope: "/monitor" })' in mon_html
    assert "window.isSecureContext" in mon_html

    guide1_match = re.search(
        r"<h4>\s*1\.\s*Phone Home-Screen App.*?</h4>\s*<ol>(.*?)</ol>",
        mon_html,
        flags=re.DOTALL,
    )
    assert guide1_match is not None, "Missing Guide Card 1 (`1. Phone Home-Screen App`) in monitor.html!"
    guide1_body = guide1_match.group(1)
    assert "Android Chrome:" in guide1_body
    assert "⋮" in guide1_body and "Add to Home screen" in guide1_body
    assert "chrome://flags/#unsafely-treat-insecure-origin-as-secure" in guide1_body
    assert "iOS Safari:" in guide1_body and "Share" in guide1_body and "Add to Home Screen" in guide1_body
    assert "iOS Safari or Android Chrome" not in mon_html

    # -------------------------------------------------------------------------
    # 2. Standalone App `Cache-Control: no-store` + PWA Endpoints (`manifest`, `icons`, `sw.js`)
    # -------------------------------------------------------------------------
    from z1_monitor.core.service import MonitorService

    t8_svc_a = MonitorService(start_discovery=False, uploads_dir=tmp_path / "t8_uploads_a")
    t8_svc_b = MonitorService(start_discovery=False, uploads_dir=tmp_path / "t8_uploads_b")
    main_client = TestClient(create_app(service=t8_svc_a))
    standalone_client = TestClient(create_app(service=t8_svc_b))

    for label, cli in (("main", main_client), ("standalone", standalone_client)):
        for nocache_path in ("/monitor", "/static/monitor.js", "/static/monitor.css"):
            r_nc = cli.get(nocache_path, follow_redirects=False)
            assert r_nc.status_code == 200, f"{label} {nocache_path} returned {r_nc.status_code}"
            cc_hdr = (r_nc.headers.get("cache-control") or "").lower()
            assert "no-store" in cc_hdr, f"{label} {nocache_path} missing Cache-Control: no-store ({cc_hdr!r})"

        # 2a. Web App Manifest (`/api/monitor/manifest.webmanifest`)
        r_mf = cli.get("/api/monitor/manifest.webmanifest", follow_redirects=False)
        assert r_mf.status_code == 200
        assert (r_mf.headers.get("content-type") or "").lower().startswith("application/manifest+json")
        assert "no-store" in (r_mf.headers.get("cache-control") or "").lower()
        pwa_mf = r_mf.json()
        assert pwa_mf["id"] == "/monitor"
        assert pwa_mf["start_url"] == "/monitor"
        assert pwa_mf["scope"] == "/monitor"
        assert pwa_mf["display"] == "standalone"
        assert pwa_mf["background_color"] == "#0c0f14"
        assert pwa_mf["theme_color"] == "#0c0f14"
        icon_tuples = {
            (ic["src"], ic["sizes"], ic["type"], ic["purpose"]) for ic in pwa_mf.get("icons", [])
        }
        assert icon_tuples == {
            ("/api/monitor/icon-192.png", "192x192", "image/png", "any"),
            ("/api/monitor/icon-512.png", "512x512", "image/png", "any"),
            ("/api/monitor/icon-512-maskable.png", "512x512", "image/png", "maskable"),
        }

        # 2b. Service Worker (`/api/monitor/sw.js`)
        r_sw = cli.get("/api/monitor/sw.js", follow_redirects=False)
        assert r_sw.status_code == 200
        assert "javascript" in (r_sw.headers.get("content-type") or "").lower()
        assert r_sw.headers.get("service-worker-allowed") == "/monitor"
        assert "no-store" in (r_sw.headers.get("cache-control") or "").lower()
        sw_path = tmp_path / f"sw_{label}.js"
        sw_path.write_text(r_sw.text, encoding="utf-8")
        chk_sw = subprocess.run([node_bin, "--check", str(sw_path)], capture_output=True, text=True)
        assert chk_sw.returncode == 0, chk_sw.stderr
        assert 'addEventListener("install"' in r_sw.text
        assert 'addEventListener("activate"' in r_sw.text
        assert 'addEventListener("fetch"' in r_sw.text

    # 2c. PNG App Icons (`180x180`, `192x192`, `512x512`, `512x512` maskable)
    decoded_icons: dict[str, np.ndarray] = {}
    for icon_route, expected_dim in (
        ("/api/monitor/icon-180.png", (180, 180)),
        ("/api/monitor/icon-192.png", (192, 192)),
        ("/api/monitor/icon-512.png", (512, 512)),
        ("/api/monitor/icon-512-maskable.png", (512, 512)),
    ):
        r_ic = standalone_client.get(icon_route, follow_redirects=False)
        assert r_ic.status_code == 200
        assert (r_ic.headers.get("content-type") or "").lower().startswith("image/png")
        assert "no-store" in (r_ic.headers.get("cache-control") or "").lower()
        raw_png = r_ic.content
        assert raw_png[:8] == b"\x89PNG\r\n\x1a\n"
        assert raw_png[12:16] == b"IHDR"
        ihdr_w, ihdr_h = struct.unpack(">II", raw_png[16:24])
        assert (ihdr_w, ihdr_h) == expected_dim

        pil_im = Image.open(io.BytesIO(raw_png))
        assert pil_im.size == expected_dim
        assert pil_im.mode == "RGBA"
        decoded_icons[icon_route] = np.asarray(pil_im)

    # Maskable 512 icon keeps medallion strictly inside central 80% safe zone (radius <= 0.40 * 512 = 204.8 px)
    maskable_arr = decoded_icons["/api/monitor/icon-512-maskable.png"]
    any_512_arr = decoded_icons["/api/monitor/icon-512.png"]
    assert tuple(int(v) for v in maskable_arr[0, 0]) == (12, 15, 20, 255)
    # At x=256, y=42 (distance ~213.5 px > 204.8 px safe-zone boundary), maskable is pure #0c0f14 while `any` has amber ring
    assert tuple(int(v) for v in maskable_arr[42, 256, :3]) == (12, 15, 20)
    assert int(any_512_arr[42, 256, 0]) > 200

    # -------------------------------------------------------------------------
    # 3. Node VM Behavioral Harness: All 4 Clipboard Environments against `static/monitor.js`
    # -------------------------------------------------------------------------
    status_payload = standalone_client.get(
        "/api/monitor/status",
        headers={"Host": "192.168.1.42:8421"},
    ).json()
    status_json_path = tmp_path / "monitor_status_sample.json"
    status_json_path.write_text(json.dumps(status_payload), encoding="utf-8")

    node_copy_vm_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const monitorJsPath = process.argv[1];
const statusJsonPath = process.argv[2];
const sampleStatus = JSON.parse(fs.readFileSync(statusJsonPath, "utf8"));

// Strip auto-invoked `init();` so we control `bindEvents()` and `renderJobLoaderAndUrls()` deterministically
const code = fs.readFileSync(monitorJsPath, "utf8").replace(/\binit\(\)\s*;\s*$/, "");

// Controllable fake clock & timers
let nextTimerId = 1;
const timers = new Map();
function fakeSetTimeout(fn, ms) {
  const id = nextTimerId++;
  timers.set(id, { fn, remaining: Number(ms) || 0 });
  return id;
}
function fakeClearTimeout(id) {
  timers.delete(id);
}
function advanceTimers(deltaMs) {
  for (const [id, entry] of Array.from(timers.entries())) {
    entry.remaining -= deltaMs;
    if (entry.remaining <= 0) {
      timers.delete(id);
      entry.fn();
    }
  }
}

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...names) => names.forEach((n) => set.add(n)),
    remove: (...names) => names.forEach((n) => set.delete(n)),
    toggle: (n, force) => {
      const shouldAdd = force === undefined ? !set.has(n) : Boolean(force);
      if (shouldAdd) set.add(n);
      else set.delete(n);
      return shouldAdd;
    },
    contains: (n) => set.has(n),
  };
}

function matchesSimpleSelector(el, selector) {
  if (!el || !selector) return false;
  if (selector === "[data-copy-target]") {
    return Boolean(el.dataset && el.dataset.copyTarget);
  }
  if (selector === ".modal-dialog") {
    return el.classList && el.classList.contains("modal-dialog");
  }
  if (selector === ".url-copy-row code") {
    if (String(el.tagName || "").toUpperCase() !== "CODE") return false;
    let p = el.parentElement;
    while (p) {
      if (p.classList && p.classList.contains("url-copy-row")) return true;
      p = p.parentElement;
    }
    return false;
  }
  return false;
}

const elMap = new Map();
function makeElement(tagName, opts = {}) {
  const attrs = new Map();
  const listeners = new Map();
  const el = {
    tagName: String(tagName || "DIV").toUpperCase(),
    id: opts.id || "",
    textContent: opts.textContent || "",
    innerHTML: "",
    value: "",
    href: "",
    download: "",
    src: "",
    hidden: false,
    disabled: false,
    open: false,
    readOnly: false,
    style: {},
    dataset: { ...(opts.dataset || {}) },
    classList: makeClassList(opts.classes || []),
    parentElement: opts.parentElement || null,
    parentNode: opts.parentElement || null,
    children: [],
    focused: false,
    focusCalls: 0,
    selectCalls: 0,
    selectedRange: null,
    appendChild(child) {
      if (child.parentNode && child.parentNode.children) {
        const idx = child.parentNode.children.indexOf(child);
        if (idx >= 0) child.parentNode.children.splice(idx, 1);
      }
      child.parentElement = el;
      child.parentNode = el;
      el.children.push(child);
      return child;
    },
    removeChild(child) {
      const idx = el.children.indexOf(child);
      if (idx >= 0) el.children.splice(idx, 1);
      child.parentElement = null;
      child.parentNode = null;
      return child;
    },
    remove() {
      if (el.parentNode && typeof el.parentNode.removeChild === "function") {
        el.parentNode.removeChild(el);
      }
    },
    setAttribute(k, v) {
      attrs.set(k, String(v));
      if (k === "data-copy-target") el.dataset.copyTarget = String(v);
    },
    getAttribute(k) {
      if (k === "data-copy-target" && el.dataset.copyTarget) return el.dataset.copyTarget;
      return attrs.has(k) ? attrs.get(k) : null;
    },
    removeAttribute(k) {
      attrs.delete(k);
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    closest(selector) {
      let cur = el;
      while (cur) {
        if (matchesSimpleSelector(cur, selector)) return cur;
        cur = cur.parentElement;
      }
      return null;
    },
    focus() {
      el.focused = true;
      el.focusCalls += 1;
      docMock.activeElement = el;
    },
    select() {
      el.selectCalls += 1;
    },
    setSelectionRange(start, end) {
      el.selectedRange = [start, end];
    },
    getBoundingClientRect: () => ({ left: 0, width: 200 }),
    _listeners: listeners,
  };
  if (el.id) elMap.set(el.id, el);
  return el;
}

const docBody = makeElement("BODY");
const modalDialog = makeElement("DIV", { classes: ["modal-dialog"] });
docBody.appendChild(modalDialog);

const initialTargets = [
  ["urlWebApp", "/monitor"],
  ["urlSleepBmp", "/api/monitor/sleep.bmp?orient=landscape&fmt=12h"],
  ["urlCrosspointHubCatalog", "/api/monitor/crosspoint/hub/catalog.json"],
  ["urlCrosspointCatalog", "/api/monitor/crosspoint/catalog.json"],
  ["urlSummaryJson", "/api/monitor/summary"],
  ["urlEinkBin", "/api/monitor/eink.bin"],
];

const copyButtons = new Map();
const codeElements = new Map();
for (const [id, initPath] of initialTargets) {
  const row = makeElement("DIV", { classes: ["url-copy-row"] });
  const codeEl = makeElement("CODE", { id, textContent: initPath });
  const btn = makeElement("BUTTON", {
    textContent: "Copy",
    classes: ["btn", "btn-sm"],
    dataset: { copyTarget: id },
  });
  const btnInnerSpan = makeElement("SPAN", { textContent: "Copy" });
  btn.appendChild(btnInnerSpan);
  row.appendChild(codeEl);
  row.appendChild(btn);
  modalDialog.appendChild(row);
  copyButtons.set(id, { btn, btnInnerSpan, codeEl });
  codeElements.set(id, codeEl);
}

const prevFocusedInput = makeElement("INPUT", { id: "inputHost" });
docBody.appendChild(prevFocusedInput);

let execCommandResult = true;
const execCommandCalls = [];
const selectionState = {
  removedCount: 0,
  ranges: [],
};

const selectionObj = {
  removeAllRanges() {
    selectionState.removedCount += 1;
    selectionState.ranges = [];
  },
  addRange(r) {
    selectionState.ranges.push(r);
  },
};

const docListeners = new Map();
const docMock = {
  body: docBody,
  documentElement: makeElement("HTML"),
  activeElement: prevFocusedInput,
  getElementById(id) {
    if (!elMap.has(id)) {
      elMap.set(id, makeElement("DIV", { id }));
    }
    return elMap.get(id);
  },
  createElement(tag) {
    return makeElement(tag);
  },
  querySelectorAll() {
    return [];
  },
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
  execCommand(cmd) {
    const active = docMock.activeElement;
    execCommandCalls.push({
      cmd,
      activeTag: active ? active.tagName : null,
      value: active ? active.value : null,
      readOnly: active ? active.readOnly : null,
      readonlyAttr: active ? active.getAttribute("readonly") : null,
      ariaHidden: active ? active.getAttribute("aria-hidden") : null,
      parentIsModal: active ? active.parentNode === modalDialog : false,
      display: active && active.style ? active.style.display : undefined,
      visibility: active && active.style ? active.style.visibility : undefined,
      opacity: active && active.style ? active.style.opacity : undefined,
      position: active && active.style ? active.style.position : undefined,
      selectCalls: active ? active.selectCalls : 0,
      selectedRange: active ? active.selectedRange : null,
    });
    return execCommandResult;
  },
  createRange() {
    const range = {
      selectedNode: null,
      selectNodeContents(node) {
        range.selectedNode = node;
      },
    };
    return range;
  },
  getSelection: () => selectionObj,
};

const winMock = {
  isSecureContext: false,
  location: { search: "", origin: "http://192.168.1.42:8421" },
  navigator: {},
  getSelection: () => selectionObj,
};

const ctx = vm.createContext({
  document: docMock,
  window: winMock,
  navigator: winMock.navigator,
  localStorage: { getItem: () => null, setItem() {} },
  performance: { now: () => 1000 },
  URLSearchParams,
  Number,
  Math,
  String,
  Array,
  Object,
  Boolean,
  Date,
  JSON,
  RegExp,
  Promise,
  setTimeout: fakeSetTimeout,
  clearTimeout: fakeClearTimeout,
  setInterval: () => 1,
  alert() {},
});

vm.runInContext(code, ctx);
vm.runInContext("bindEvents();", ctx);

const clickHandlers = docListeners.get("click") || [];
assert.strictEqual(clickHandlers.length, 1, "Expected exactly 1 delegated click listener on document");

function fireClick(target) {
  return clickHandlers[0]({ target });
}

(async () => {
  // Populate all 6 companion URLs from real FastAPI `/api/monitor/status` response
  ctx.__sampleStatus = sampleStatus;
  vm.runInContext("renderJobLoaderAndUrls(__sampleStatus);", ctx);

  const expectedPopulatedUrls = {
    urlWebApp: "http://192.168.1.42:8421/monitor",
    urlSleepBmp: "http://192.168.1.42:8421/api/monitor/sleep.bmp",
    urlCrosspointHubCatalog: "http://192.168.1.42:8421/api/monitor/crosspoint/hub/catalog.json",
    urlCrosspointCatalog: "http://192.168.1.42:8421/api/monitor/crosspoint/catalog.json",
    urlSummaryJson: "http://192.168.1.42:8421/api/monitor/summary",
    urlEinkBin: "http://192.168.1.42:8421/api/monitor/eink.bin",
  };

  // =========================================================================
  // ENV 1: HTTP LAN Insecure Context (`isSecureContext = false`, `navigator.clipboard = undefined`)
  // =========================================================================
  winMock.isSecureContext = false;
  ctx.navigator = {};
  winMock.navigator = ctx.navigator;
  execCommandResult = true;

  for (const [id, expectedUrl] of Object.entries(expectedPopulatedUrls)) {
    const { btn, btnInnerSpan, codeEl } = copyButtons.get(id);
    assert.strictEqual(codeEl.textContent, expectedUrl);

    docMock.activeElement = prevFocusedInput;
    const prevFocusBefore = prevFocusedInput.focusCalls;
    const beforeCalls = execCommandCalls.length;

    // Click via inner child span on odd items and button directly on even items to verify `.closest("[data-copy-target]")`
    const clickTarget = beforeCalls % 2 === 1 ? btnInnerSpan : btn;
    const clickPromise = fireClick(clickTarget);

    // MUST invoke `document.execCommand("copy")` SYNCHRONOUSLY before awaiting microtasks!
    assert.strictEqual(
      execCommandCalls.length,
      beforeCalls + 1,
      `Expected synchronous execCommand('copy') on HTTP LAN for ${id}`
    );
    const lastCall = execCommandCalls[execCommandCalls.length - 1];
    assert.strictEqual(lastCall.cmd, "copy");
    assert.strictEqual(lastCall.activeTag, "TEXTAREA");
    assert.strictEqual(lastCall.value, expectedUrl);
    assert.strictEqual(lastCall.readOnly, true);
    assert.strictEqual(lastCall.readonlyAttr, "");
    assert.strictEqual(lastCall.ariaHidden, "true");
    assert.strictEqual(lastCall.parentIsModal, true);
    assert.notStrictEqual(lastCall.display, "none");
    assert.notStrictEqual(lastCall.visibility, "hidden");
    assert.strictEqual(lastCall.opacity, "0");
    assert.strictEqual(lastCall.position, "fixed");
    assert.ok(lastCall.selectCalls >= 1);
    assert.deepStrictEqual(lastCall.selectedRange, [0, expectedUrl.length]);

    // Temporary `<textarea>` removed immediately & focus restored to `prevFocusedInput`
    assert.strictEqual(
      modalDialog.children.some((c) => c.tagName === "TEXTAREA"),
      false,
      "Temporary textarea was not cleaned up from modalDialog!"
    );
    assert.strictEqual(prevFocusedInput.focusCalls, prevFocusBefore + 1);

    const ok = await clickPromise;
    assert.strictEqual(ok, true);
    assert.strictEqual(btn.textContent, "Copied ✓");
    assert.strictEqual(btn.classList.contains("is-copied"), true);

    advanceTimers(1499);
    assert.strictEqual(btn.textContent, "Copied ✓");
    assert.strictEqual(btn.classList.contains("is-copied"), true);
    advanceTimers(1);
    assert.strictEqual(btn.textContent, "Copy");
    assert.strictEqual(btn.classList.contains("is-copied"), false);
  }

  // Rapid double-click idempotency check (must NOT overwrite `origLabel` with `"Copied ✓"`)
  {
    const { btn } = copyButtons.get("urlCrosspointHubCatalog");
    await fireClick(btn);
    assert.strictEqual(btn.textContent, "Copied ✓");
    assert.strictEqual(btn.dataset.origLabel, "Copy");
    advanceTimers(800);
    assert.strictEqual(btn.textContent, "Copied ✓");

    // Second click while `"Copied ✓"` is still active!
    await fireClick(btn);
    assert.strictEqual(btn.dataset.origLabel, "Copy");
    assert.strictEqual(btn.textContent, "Copied ✓");
    // 800ms later (1600ms after click #1, 800ms after click #2): first timer was cleared so still `"Copied ✓"`!
    advanceTimers(800);
    assert.strictEqual(btn.textContent, "Copied ✓");
    assert.strictEqual(btn.classList.contains("is-copied"), true);
    // Remaining 700ms completes second 1500ms window -> restores `"Copy"` cleanly!
    advanceTimers(700);
    assert.strictEqual(btn.textContent, "Copy");
    assert.strictEqual(btn.classList.contains("is-copied"), false);
  }

  // =========================================================================
  // ENV 2: Embedded Webview / Restricted Secure Context (`writeText` rejects `NotAllowedError`)
  // =========================================================================
  {
    const writeTextCalls = [];
    winMock.isSecureContext = true;
    ctx.navigator = {
      clipboard: {
        writeText(txt) {
          writeTextCalls.push(txt);
          const err = new Error("Write permission denied.");
          err.name = "NotAllowedError";
          return Promise.reject(err);
        },
      },
    };
    winMock.navigator = ctx.navigator;
    execCommandResult = true;

    const { btn } = copyButtons.get("urlCrosspointHubCatalog");
    const execBefore = execCommandCalls.length;
    const copied = await fireClick(btn);
    assert.strictEqual(copied, true);
    assert.deepStrictEqual(writeTextCalls, [
      "http://192.168.1.42:8421/api/monitor/crosspoint/hub/catalog.json",
    ]);
    assert.strictEqual(execCommandCalls.length, execBefore + 1);
    assert.strictEqual(
      execCommandCalls[execCommandCalls.length - 1].value,
      "http://192.168.1.42:8421/api/monitor/crosspoint/hub/catalog.json"
    );
    assert.strictEqual(btn.textContent, "Copied ✓");
    assert.strictEqual(btn.classList.contains("is-copied"), true);
    advanceTimers(1500);
    assert.strictEqual(btn.textContent, "Copy");
    assert.strictEqual(btn.classList.contains("is-copied"), false);
  }

  // =========================================================================
  // ENV 3: Normal Secure Context (`isSecureContext = true`, `writeText` resolves)
  // =========================================================================
  {
    const writeTextCalls = [];
    winMock.isSecureContext = true;
    ctx.navigator = {
      clipboard: {
        writeText(txt) {
          writeTextCalls.push(txt);
          return Promise.resolve();
        },
      },
    };
    winMock.navigator = ctx.navigator;
    execCommandResult = true;

    const { btn } = copyButtons.get("urlSleepBmp");
    const execBefore = execCommandCalls.length;
    const copied = await fireClick(btn);
    assert.strictEqual(copied, true);
    assert.deepStrictEqual(writeTextCalls, [
      "http://192.168.1.42:8421/api/monitor/sleep.bmp",
    ]);
    // Must NOT touch fallback `execCommand` when `navigator.clipboard.writeText` succeeds
    assert.strictEqual(execCommandCalls.length, execBefore);
    assert.strictEqual(btn.textContent, "Copied ✓");
    assert.strictEqual(btn.classList.contains("is-copied"), true);
    advanceTimers(1500);
    assert.strictEqual(btn.textContent, "Copy");
    assert.strictEqual(btn.classList.contains("is-copied"), false);
  }

  // =========================================================================
  // ENV 4: Total Lockout (`clipboard` unavailable AND `execCommand("copy") === false`)
  //        + Pre-poll Relative `/api/...` Normalization + Direct `<code>` Click Selection
  // =========================================================================
  {
    winMock.isSecureContext = false;
    ctx.navigator = {};
    winMock.navigator = ctx.navigator;
    execCommandResult = false;

    const { btn, codeEl } = copyButtons.get("urlSummaryJson");
    // Simulate clicking BEFORE first status poll when `<code>` still holds bare relative `/api/monitor/summary`
    codeEl.textContent = "/api/monitor/summary";
    selectionState.ranges = [];
    const execBefore = execCommandCalls.length;

    const copied = await fireClick(btn);
    assert.strictEqual(copied, false);
    assert.strictEqual(execCommandCalls.length, execBefore + 1);
    // Relative `/api/monitor/summary` MUST be normalized to `${window.location.origin}/api/monitor/summary`!
    assert.strictEqual(
      execCommandCalls[execCommandCalls.length - 1].value,
      "http://192.168.1.42:8421/api/monitor/summary"
    );
    // Must select `codeEl` contents via `window.getSelection()` and display `"Ctrl+C to copy"`!
    assert.strictEqual(selectionState.ranges.length, 1);
    assert.strictEqual(selectionState.ranges[0].selectedNode, codeEl);
    assert.strictEqual(btn.textContent, "Ctrl+C to copy");
    assert.strictEqual(btn.classList.contains("is-copied"), false);

    advanceTimers(1799);
    assert.strictEqual(btn.textContent, "Ctrl+C to copy");
    advanceTimers(1);
    assert.strictEqual(btn.textContent, "Copy");

    // Clicking directly on `.url-copy-row code` selects its text range
    const hubCodeEl = codeElements.get("urlCrosspointHubCatalog");
    selectionState.ranges = [];
    await fireClick(hubCodeEl);
    assert.strictEqual(selectionState.ranges.length, 1);
    assert.strictEqual(selectionState.ranges[0].selectedNode, hubCodeEl);
  }
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    run_copy_vm = subprocess.run(
        [node_bin, "-e", node_copy_vm_script, str(static_dir / "monitor.js"), str(status_json_path)],
        capture_output=True,
        text=True,
    )
    assert run_copy_vm.returncode == 0, f"Copy VM harness failed:\n{run_copy_vm.stderr}\n{run_copy_vm.stdout}"

    t8_svc_a.shutdown()
    t8_svc_b.shutdown()

    # Verify `devices/xteink_crosspoint_plugin/` remained 100% untouched
    assert (real_plugin_dir / "manifest.json").read_bytes() == manifest_before
    assert (real_plugin_dir / ".version_state.json").read_bytes() == state_before




def test_z1_ctrl_multi_no_newline_one_shot_progress_and_x01_decoding():
    """
    Regression suite (#184 / #185 / #186) for Makera Z1 MDI `'Unsupported command - progress'` fix:
      1. `PTYPE_CTRL_MULTI` (`0xA2`) framing carries ZERO `\r` or `\n` bytes:
         - `FRAME_PROGRESS_CMD` -> `b"progress"` (8 bytes), `FRAME_MODEL_CMD` -> `b"model"`,
           `FRAME_DIAGNOSE_CMD` -> `b"diagnose"`, `build_ctrl_multi_frame("progress\r\n")` -> `b"progress"`.
         - `MakeraZ1TcpMonitorClient.list_sd_files` transmits `b"ls -s /sd/gcodes"` (no `\n`),
           whereas `download_sd_file` (`PTYPE_FILE_START` `0xB0`) keeps trailing `\n`.
      2. One-shot rising-edge guarantee (zero 5s spam):
         - 100 consecutive `0x81 <Run|...|P:120,35.0,60>` frames across 600 simulated seconds with NO
           `file: ...` reply emit `FRAME_PROGRESS_CMD` strictly ONCE, resetting only after `P:` disappears
           (`Idle`) and a new job begins.
      3. Rate-limit window preservation (`< 5.0s`):
         - `P:` false -> true -> false -> true within `< 5.0s` preserves the second job's pending one-shot
           query across `progress_min_interval_sec` and fires it at most once when the 5s cooldown expires.
      4. Permanent `Unsupported command` latch:
         - `0x90` `b"error:Unsupported command - progress\n"` and `b"Unsupported command - progress\n"`
           latch `tracker.progress_unsupported == True` so subsequent `Idle -> Run` jobs emit zero queries.
      5. Smoothieware/Makera `\x01` space decoding & passive `File opened:` / `Job restarted:` sniffing
         in `parse_progress_line`, `parse_sd_ls_output`, `normalize_sd_gcode_path`, and `PoliteCoexistenceTracker`.
    """
    import socket
    import threading

    from z1_monitor.core.protocol import (
        ConsoleLineAssembler,
        FRAME_DIAGNOSE_CMD,
        FRAME_MODEL_CMD,
        FRAME_PROGRESS_CMD,
        FrameStreamDecoder,
        MakeraFrame,
        MakeraZ1TcpMonitorClient,
        PTYPE_CTRL_MULTI,
        PTYPE_FILE_CAN,
        PTYPE_FILE_DATA,
        PTYPE_FILE_END,
        PTYPE_FILE_MD5,
        PTYPE_FILE_START,
        PTYPE_FILE_VIEW,
        PTYPE_LOAD_FINISH,
        PTYPE_LOAD_INFO,
        PTYPE_NORMAL_INFO,
        PTYPE_STATUS_RES,
        PoliteCoexistenceTracker,
        Z1TransferRejectedError,
        build_ctrl_multi_frame,
        build_frame,
        normalize_sd_gcode_path,
        parse_progress_line,
        parse_sd_ls_output,
    )

    # =========================================================================
    # 1. `PTYPE_CTRL_MULTI` (`0xA2`) Framing & Loopback Wire Verification
    # =========================================================================
    dec = FrameStreamDecoder()
    frames = dec.feed(
        FRAME_PROGRESS_CMD
        + FRAME_MODEL_CMD
        + FRAME_DIAGNOSE_CMD
        + build_ctrl_multi_frame("progress\r\n")
        + build_ctrl_multi_frame(b"progress\n")
        + build_ctrl_multi_frame("ls -s /sd/gcodes\r\n")
    )
    assert len(frames) == 6
    assert all(f.ptype == PTYPE_CTRL_MULTI for f in frames)
    assert frames[0].payload == b"progress" and len(frames[0].payload) == 8
    assert frames[1].payload == b"model" and len(frames[1].payload) == 5
    assert frames[2].payload == b"diagnose" and len(frames[2].payload) == 8
    assert frames[3].payload == b"progress"
    assert frames[4].payload == b"progress"
    assert frames[5].payload == b"ls -s /sd/gcodes"
    for f in frames:
        assert b"\r" not in f.payload and b"\n" not in f.payload

    # Strict mock Z1 `:2222` server mirroring MakeraZ1Firmware `SerialConsole.cpp:192` + `SimpleShell.cpp:426`
    spaced_nc = b"G21 G90\nT1 M6\nG0 X0 Y0 Z5\nG1 Z-0.2 F200\nM5\nM30\n"
    strict_ctrl_rx: list[bytes] = []
    strict_file_start_rx: list[bytes] = []
    stop_srv = threading.Event()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv_port = srv.getsockname()[1]
    assert srv_port not in (8420, 8421, 82)

    def _strict_z1_firmware_peer():
        srv.settimeout(3.0)
        try:
            conn_s, _ = srv.accept()
        except socket.timeout:
            srv.close()
            return
        peer_dec = FrameStreamDecoder()
        try:
            with conn_s:
                conn_s.settimeout(0.2)
                conn_s.sendall(build_frame(PTYPE_STATUS_RES, b"<Idle|MPos:0,0,0|WPos:0,0,5.0|F:0,0,100|S:0,0,100>"))
                while not stop_srv.is_set():
                    try:
                        chunk = conn_s.recv(4096)
                        if not chunk:
                            break
                    except socket.timeout:
                        continue
                    for fr in peer_dec.feed(chunk):
                        if fr.ptype == PTYPE_CTRL_MULTI:
                            strict_ctrl_rx.append(fr.payload)
                            if b"\r" in fr.payload or b"\n" in fr.payload:
                                conn_s.sendall(
                                    build_frame(
                                        PTYPE_NORMAL_INFO,
                                        b"error:Unsupported command - " + fr.payload + b"\n",
                                    )
                                )
                            elif fr.payload == b"ls -s /sd/gcodes":
                                ls_payload = (
                                    f"01\x01rough\x01pass.nc {len(spaced_nc)} 20261114131500\r\n"
                                ).encode("utf-8")
                                conn_s.sendall(build_frame(PTYPE_LOAD_INFO, ls_payload))
                                conn_s.sendall(build_frame(PTYPE_LOAD_FINISH, b""))
                            else:
                                conn_s.sendall(
                                    build_frame(
                                        PTYPE_NORMAL_INFO,
                                        b"error:Unsupported command - " + fr.payload + b"\n",
                                    )
                                )
                        elif fr.ptype == PTYPE_FILE_START:
                            strict_file_start_rx.append(fr.payload)
                            if fr.payload != b"download /sd/gcodes/01 rough pass.nc\n":
                                conn_s.sendall(build_frame(PTYPE_FILE_CAN, b"Expected trailing LF download path"))
                            else:
                                md5_hex = hashlib.md5(spaced_nc).hexdigest().encode("ascii")
                                conn_s.sendall(build_frame(PTYPE_FILE_MD5, md5_hex))
                        elif fr.ptype == PTYPE_FILE_VIEW:
                            conn_s.sendall(build_frame(PTYPE_FILE_VIEW, struct.pack(">IH", 1, 8192)))
                        elif fr.ptype == PTYPE_FILE_DATA and len(fr.payload) >= 4:
                            (seq_num,) = struct.unpack(">I", fr.payload[:4])
                            conn_s.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", seq_num) + spaced_nc))
                        elif fr.ptype == PTYPE_FILE_END:
                            conn_s.sendall(build_frame(PTYPE_FILE_END, b""))
        finally:
            srv.close()

    srv_thread = threading.Thread(target=_strict_z1_firmware_peer, daemon=True)
    srv_thread.start()
    tcp_cli = MakeraZ1TcpMonitorClient()
    try:
        tcp_cli.connect("127.0.0.1", port=srv_port, auto_reconnect=False)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and not tcp_cli.connected:
            time.sleep(0.02)
        assert tcp_cli.connected is True

        entries = tcp_cli.list_sd_files("/sd/gcodes")
        assert strict_ctrl_rx == [b"ls -s /sd/gcodes"]
        assert len(entries) == 1
        assert entries[0].name == "01 rough pass.nc"
        assert entries[0].path == "/sd/gcodes/01 rough pass.nc"
        assert entries[0].size_bytes == len(spaced_nc)

        dl_bytes = tcp_cli.download_sd_file("/sd/gcodes/01\x01rough\x01pass.nc")
        assert dl_bytes == spaced_nc
        assert strict_file_start_rx == [b"download /sd/gcodes/01 rough pass.nc\n"]

        # Prove the strict mock server actively rejects a legacy newline-terminated 0xA2 frame
        tcp_cli._send_packet(build_frame(PTYPE_CTRL_MULTI, b"progress\n"))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not tcp_cli.tracker.progress_unsupported:
            time.sleep(0.02)
        assert tcp_cli.tracker.progress_unsupported is True
    finally:
        stop_srv.set()
        tcp_cli.disconnect()
        srv_thread.join(timeout=2.0)

    # =========================================================================
    # 2. One-Shot Rising-Edge Guarantee (100 Frames / 600s -> Emitted Once!)
    # =========================================================================
    tracker = PoliteCoexistenceTracker(poll_silence_sec=2.0, progress_min_interval_sec=5.0)
    console = ConsoleLineAssembler()
    tracker.reset(now_mono=0.0)

    run_p_frame = MakeraFrame(
        ptype=PTYPE_STATUS_RES,
        payload=b"<Run|MPos:0,0,0|WPos:1.5,-1.0,-0.4|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:120,35.0,60>",
    )
    idle_frame = MakeraFrame(
        ptype=PTYPE_STATUS_RES,
        payload=b"<Idle|MPos:0,0,0|WPos:0,0,5.0|F:0,0,100|S:0,0,100|T:1,0,-1>",
    )

    progress_tx_times: list[float] = []
    for step in range(100):
        t_sim = 6.0 * (step + 1)  # 6s..600s (every step exceeds the 5.0s interval!)
        tracker.on_frame(run_p_frame, console, now_mono=t_sim)
        if step == 2:
            # Even if firmware replies "Not currently playing" during startup/abort window, NEVER re-arm!
            tracker.on_frame(
                MakeraFrame(ptype=PTYPE_NORMAL_INFO, payload=b"Not currently playing\n"),
                console,
                now_mono=t_sim + 0.05,
            )
        for out_pkt in tracker.next_outbound_frames(now_mono=t_sim + 0.1):
            if out_pkt == FRAME_PROGRESS_CMD:
                progress_tx_times.append(t_sim + 0.1)

    assert len(progress_tx_times) == 1, (
        f"Expected exactly 1 FRAME_PROGRESS_CMD across 600s of P: frames, got {len(progress_tx_times)}: {progress_tx_times}"
    )
    assert progress_tx_times[0] == pytest.approx(6.1)
    assert tracker.progress_queried_for_job is True
    assert tracker.need_progress_query is False

    # Transition to `Idle` (P: disappears) -> resets one-shot state cleanly without sending `progress`
    tracker.on_frame(idle_frame, console, now_mono=606.0)
    assert tracker.progress_queried_for_job is False
    assert tracker.need_progress_query is False
    assert FRAME_PROGRESS_CMD not in tracker.next_outbound_frames(now_mono=606.1)

    # Start a brand-new job after Idle -> fires ONCE again, and never repeats over another 20 frames (120s)
    job2_tx_count = 0
    for step in range(20):
        t_sim = 612.0 + 6.0 * step
        tracker.on_frame(run_p_frame, console, now_mono=t_sim)
        for out_pkt in tracker.next_outbound_frames(now_mono=t_sim + 0.1):
            if out_pkt == FRAME_PROGRESS_CMD:
                job2_tx_count += 1
    assert job2_tx_count == 1

    # =========================================================================
    # 3. Rate-Limit Window Preservation (`P:` false -> true -> false -> true < 5.0s)
    # =========================================================================
    rl_tracker = PoliteCoexistenceTracker(poll_silence_sec=2.0, progress_min_interval_sec=5.0)
    rl_console = ConsoleLineAssembler()
    rl_tracker.reset(now_mono=10.0)

    # Job 1 starts at t=11.0 -> sends immediate one-shot query
    rl_tracker.on_frame(run_p_frame, rl_console, now_mono=11.0)
    assert rl_tracker.next_outbound_frames(now_mono=11.0) == [FRAME_PROGRESS_CMD]
    rl_tracker.on_frame(
        MakeraFrame(
            ptype=PTYPE_NORMAL_INFO,
            payload=b"file: /sd/gcodes/job_one.nc, 5.0 % complete, elapsed time: 00:00:02\n",
        ),
        rl_console,
        now_mono=11.2,
    )
    assert rl_tracker.sd_filename == "job_one.nc"

    # Job 1 stops (`Idle`) at t=12.0 (`P:` true -> false)
    rl_tracker.on_frame(idle_frame, rl_console, now_mono=12.0)
    assert rl_tracker.sd_filename is None
    assert rl_tracker.next_outbound_frames(now_mono=12.0) == []

    # Job 2 starts at t=13.0 (`< 5.0s` since t=11.0!) -> rate-limited, pending query MUST NOT be lost!
    rl_tracker.on_frame(run_p_frame, rl_console, now_mono=13.0)
    assert rl_tracker.need_progress_query is True
    assert rl_tracker.next_outbound_frames(now_mono=13.0) == []
    assert rl_tracker.need_progress_query is True

    # Subsequent `Run|...|P:` frames at t=14.0, 15.0, 15.9 during cooldown keep `need_progress_query == True`
    for t_wait in (14.0, 15.0, 15.9):
        rl_tracker.on_frame(run_p_frame, rl_console, now_mono=t_wait)
        assert rl_tracker.next_outbound_frames(now_mono=t_wait) == []
        assert rl_tracker.need_progress_query is True

    # Cooldown expires at t=16.0 (`16.0 - 11.0 == 5.0s`) -> fires ONCE and never again for Job 2!
    rl_tracker.on_frame(run_p_frame, rl_console, now_mono=16.0)
    assert rl_tracker.next_outbound_frames(now_mono=16.0) == [FRAME_PROGRESS_CMD]
    assert rl_tracker.need_progress_query is False

    for step in range(15):
        t_after = 22.0 + 6.0 * step
        rl_tracker.on_frame(run_p_frame, rl_console, now_mono=t_after)
        assert FRAME_PROGRESS_CMD not in rl_tracker.next_outbound_frames(now_mono=t_after)

    # =========================================================================
    # 4. `Unsupported command` Permanent Latch Across Subsequent `Idle -> Run` Jobs
    # =========================================================================
    for err_payload in (
        b"error:Unsupported command - progress\n",
        b"Unsupported command - progress\n",
    ):
        u_tracker = PoliteCoexistenceTracker(poll_silence_sec=2.0, progress_min_interval_sec=5.0)
        u_console = ConsoleLineAssembler()
        u_tracker.reset(now_mono=0.0)

        # Arm pending query on Job 1, then receive unsupported error
        u_tracker.on_frame(run_p_frame, u_console, now_mono=1.0)
        u_tracker.on_frame(MakeraFrame(ptype=PTYPE_NORMAL_INFO, payload=err_payload), u_console, now_mono=1.1)
        assert u_tracker.progress_unsupported is True
        assert u_tracker.need_progress_query is False
        assert FRAME_PROGRESS_CMD not in u_tracker.next_outbound_frames(now_mono=1.2)

        # Cycle through multiple subsequent `Idle -> Run` jobs across 120s -> ZERO `FRAME_PROGRESS_CMD`!
        for cycle in range(5):
            t_base = 20.0 * (cycle + 1)
            u_tracker.on_frame(idle_frame, u_console, now_mono=t_base)
            assert u_tracker.progress_unsupported is True
            u_tracker.on_frame(run_p_frame, u_console, now_mono=t_base + 1.0)
            assert u_tracker.need_progress_query is False
            assert FRAME_PROGRESS_CMD not in u_tracker.next_outbound_frames(now_mono=t_base + 1.1)

    # =========================================================================
    # 5. `\x01` Space Decoding & Passive `File opened:` / `Job restarted:` Sniffing
    # =========================================================================
    p_std = parse_progress_line(
        "file: /sd/gcodes/coin\x01obverse\x01v2.nc, 42.5 % complete, elapsed time: 00:01:35, est time: 00:02:10"
    )
    assert p_std is not None and p_std.playing is True
    assert p_std.sd_path == "/sd/gcodes/coin obverse v2.nc"
    assert p_std.filename == "coin obverse v2.nc"
    assert p_std.pct == pytest.approx(42.5)
    assert p_std.elapsed_sec == pytest.approx(95.0)
    assert p_std.est_sec == pytest.approx(130.0)

    p_m23 = parse_progress_line("File opened:/sd/gcodes/01\x01beskar\x01signet.nc Size:98304")
    assert p_m23 is not None and p_m23.playing is True
    assert p_m23.sd_path == "/sd/gcodes/01 beskar signet.nc"
    assert p_m23.filename == "01 beskar signet.nc"

    p_restart = parse_progress_line("Job restarted: /sd/gcodes/liberty\x01reverse\x0140mm.nc.")
    assert p_restart is not None and p_restart.playing is True
    assert p_restart.sd_path == "/sd/gcodes/liberty reverse 40mm.nc"
    assert p_restart.filename == "liberty reverse 40mm.nc"

    clean_nm, norm_p = normalize_sd_gcode_path("/sd/gcodes/01\x01beskar\x01signet.nc")
    assert clean_nm == "01 beskar signet.nc"
    assert norm_p == "/sd/gcodes/01 beskar signet.nc"

    ls_parsed = parse_sd_ls_output(
        "01\x01rough\x01pass.nc 24576 20261114130000\r\n"
        "coin\x01finish\x01pass.nc 65536\r\n"
        "/sd/gcodes/rim\x01detail.gcode 4096\r\n"
        "notes\x01readme.txt 128\r\n"
    )
    assert [(e.name, e.path, e.size_bytes, e.timestamp) for e in ls_parsed] == [
        ("01 rough pass.nc", "/sd/gcodes/01 rough pass.nc", 24576, "20261114130000"),
        ("coin finish pass.nc", "/sd/gcodes/coin finish pass.nc", 65536, ""),
        ("rim detail.gcode", "/sd/gcodes/rim detail.gcode", 4096, ""),
    ]

    # Passive `0x90` `Job restarted:` / `File opened:` populates `sd_filename` so rising-edge `P:` skips `progress`
    p_tracker = PoliteCoexistenceTracker()
    p_console = ConsoleLineAssembler()
    p_tracker.reset(now_mono=0.0)
    _, passive_rep, _ = p_tracker.on_frame(
        MakeraFrame(ptype=PTYPE_NORMAL_INFO, payload=b"Job restarted: /sd/gcodes/passive\x01coin.nc.\n"),
        p_console,
        now_mono=1.0,
    )
    assert passive_rep is not None and passive_rep.filename == "passive coin.nc"
    assert p_tracker.sd_filename == "passive coin.nc"
    p_tracker.on_frame(run_p_frame, p_console, now_mono=1.2)
    assert p_tracker.need_progress_query is False
    assert FRAME_PROGRESS_CMD not in p_tracker.next_outbound_frames(now_mono=1.3)


def test_sd_download_1113_block_9mb_sliding_progress_and_live_status(tmp_path):
    """
    Verify downloading a 1,113-block (~9.11 MB) `.nc` file over TCP :2222:
      1. Streams all 1,113 x 8,192-byte blocks cleanly with sliding progress timeout (no 15s cap),
         validating exact MD5 + byte-for-byte equality across all 9,113,825 bytes.
      2. Exposes live `status["sd_transfer"]` (`active=True`, `done_blocks`, `total_blocks == 1113`,
         `pct`, `bytes_downloaded`, `attempt=1`, `max_attempts=3`) during concurrent `GET /api/monitor/status`
         at block 264/1113, and resets `active=False` on completion while keeping final block/byte totals.
      3. Keeps `PoliteCoexistenceTracker` completely silent (zero `?` or `progress` frames) throughout
         header MD5 computation and 1,113-block streaming.
    """
    import hashlib
    import socket
    import struct
    import threading
    import time

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from z1_monitor.core.models import MonitorStatus, SdTransferProgress
    from z1_monitor.core.protocol import (
        FILE_BLOCK_BYTES,
        FrameStreamDecoder,
        PTYPE_CTRL_MULTI,
        PTYPE_CTRL_SINGLE,
        PTYPE_FILE_CAN,
        PTYPE_FILE_DATA,
        PTYPE_FILE_END,
        PTYPE_FILE_MD5,
        PTYPE_FILE_START,
        PTYPE_FILE_VIEW,
        PTYPE_STATUS_RES,
        build_frame,
    )
    from z1_monitor.router import create_monitor_router
    from z1_monitor.core.service import MonitorService

    # Verify SdTransferProgress & MonitorStatus.sd_transfer round-trip serialization
    sample_xfer = SdTransferProgress(
        active=True,
        filename="helmet_reverse_finish_only.nc",
        done_blocks=267,
        total_blocks=1113,
        bytes_downloaded=267 * FILE_BLOCK_BYTES,
        pct=24.0,
        attempt=2,
        max_attempts=3,
        retries=1,
    )
    st_round = MonitorStatus.from_dict(MonitorStatus(sd_transfer=sample_xfer).to_dict())
    assert st_round.sd_transfer == sample_xfer
    assert SdTransferProgress.ensure(sample_xfer.to_dict()) == sample_xfer

    # Construct a realistic 1,113-block (~9.11 MB) `.nc` file (`1112 * 8192 + 4321 == 9,113,825` bytes)
    target_total_blocks = 1113
    target_size_bytes = (target_total_blocks - 1) * FILE_BLOCK_BYTES + 4321
    header_lines = [
        "; CoinCAM G-code Export",
        "; Program  : Helmet Reverse Finish Only",
        "; Stock    : Ø40.0mm x 3.5mm",
        ";@MKR|MAXFEED|3000",
        ";@MKR|TIME|seconds=3820.0",
        ";@MKR|TOOL|number=1|diameter=0.800|name=3.175*0.8*3mm Tapered Ball Nose",
        ";@MKR|TOOL|number=2|diameter=0.200|name=3.175*0.2mm*15deg Detail V-Bit",
        ";@MKR|TOOLPATH|number=1|tool_number=1|3D Reverse Relief Finish",
        ";@MKR|TOOLPATH|number=2|tool_number=2|Micro Crest Engraving",
        "G21 G90 G17",
        "T1 M6",
        "S12000 M3",
        ";@MKR|TOOLPATH_START|number=1|name=[T1] 3D Reverse Relief Finish",
    ]
    for i in range(180):
        header_lines.append(f"G1 X{-15.0 + (i % 30) * 1.0:.3f} Y{-12.0 + (i // 30) * 3.5:.3f} Z-0.420 F620.0")
    header_lines.extend(
        [
            ";@MKR|TOOLPATH_END|number=1",
            "T2 M6",
            ";@MKR|TOOLPATH_START|number=2|name=[T2] Micro Crest Engraving",
        ]
    )
    for i in range(120):
        header_lines.append(f"G1 X{-10.0 + (i % 20) * 1.0:.3f} Y{-8.0 + (i // 20) * 2.5:.3f} Z-0.560 F340.0")
    header_lines.append(";@MKR|TOOLPATH_END|number=2")
    footer_bytes = b"M5\r\nM30\r\n"

    buf = bytearray(("\r\n".join(header_lines) + "\r\n").encode("utf-8"))
    blk_idx = 0
    # Pad with distinct block-indexed comment lines so every single 8 KB block has unique MD5-sensitive content
    while len(buf) + len(footer_bytes) < target_size_bytes:
        rem = target_size_bytes - len(footer_bytes) - len(buf)
        if rem <= 96:
            buf.extend(b";" + b"#" * max(0, rem - 3) + b"\r\n" if rem >= 3 else b";" * rem)
            break
        chunk_line = f";BLK_{blk_idx:05d}_" + ("A9F3C7E1" * 98) + "\r\n"
        raw_ln = chunk_line.encode("ascii")
        if len(raw_ln) > rem:
            buf.extend(b";" + b"X" * max(0, rem - 3) + b"\r\n")
            break
        buf.extend(raw_ln)
        blk_idx += 1
    buf.extend(footer_bytes)
    large_nc_bytes = bytes(buf)
    assert len(large_nc_bytes) == target_size_bytes
    assert (len(large_nc_bytes) + FILE_BLOCK_BYTES - 1) // FILE_BLOCK_BYTES == target_total_blocks
    expected_md5 = hashlib.md5(large_nc_bytes).hexdigest()

    uploads_dir = tmp_path / "large_sd_uploads"
    iso_svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir)
    iso_app = FastAPI()
    iso_app.include_router(create_monitor_router(iso_svc))
    client = TestClient(iso_app)

    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(1)
    mock_port = srv_sock.getsockname()[1]
    assert mock_port not in (8420, 8421, 82)

    stop_peer = threading.Event()
    paused_mid_stream = threading.Event()
    resume_mid_stream = threading.Event()
    intrusive_frames_during_xfer: list[tuple[int, bytes]] = []
    progress_callbacks: list[tuple[int, int, int, int, int]] = []

    def _mock_large_z1_server() -> None:
        srv_sock.settimeout(4.0)
        try:
            conn_s, _ = srv_sock.accept()
        except socket.timeout:
            srv_sock.close()
            return
        dec = FrameStreamDecoder()
        in_xfer = False
        try:
            with conn_s:
                conn_s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                conn_s.settimeout(0.25)
                conn_s.sendall(
                    build_frame(
                        PTYPE_STATUS_RES,
                        b"<Idle|MPos:0,0,0|WPos:0.00,0.00,5.00|F:0,0,100|S:0,0,100|T:1,0,-1>",
                    )
                )
                while not stop_peer.is_set():
                    try:
                        chunk = conn_s.recv(16384)
                        if not chunk:
                            break
                    except socket.timeout:
                        continue
                    for fr in dec.feed(chunk):
                        if in_xfer and fr.ptype in (PTYPE_CTRL_SINGLE, PTYPE_CTRL_MULTI):
                            intrusive_frames_during_xfer.append((fr.ptype, fr.payload))
                        if fr.ptype == PTYPE_CTRL_SINGLE and fr.payload == b"?":
                            conn_s.sendall(
                                build_frame(
                                    PTYPE_STATUS_RES,
                                    b"<Idle|MPos:0,0,0|WPos:0.00,0.00,5.00|F:0,0,100|S:0,0,100|T:1,0,-1>",
                                )
                            )
                        elif fr.ptype == PTYPE_FILE_START:
                            if fr.payload != b"download /sd/gcodes/helmet_reverse_finish_only.nc\n":
                                conn_s.sendall(build_frame(PTYPE_FILE_CAN, b"Unexpected SD download path"))
                            else:
                                in_xfer = True
                                # Simulate brief MD5 calculation delay on 9.1 MB SD file
                                time.sleep(0.08)
                                conn_s.sendall(build_frame(PTYPE_FILE_MD5, expected_md5.encode("ascii")))
                        elif fr.ptype == PTYPE_FILE_VIEW:
                            conn_s.sendall(
                                build_frame(
                                    PTYPE_FILE_VIEW,
                                    struct.pack(">IH", target_total_blocks, FILE_BLOCK_BYTES),
                                )
                            )
                        elif fr.ptype == PTYPE_FILE_DATA and len(fr.payload) >= 4:
                            (seq_num,) = struct.unpack(">I", fr.payload[:4])
                            if seq_num == 265 and not paused_mid_stream.is_set():
                                # Block 264 (`264 % 8 == 0`) has just been processed by MonitorService!
                                paused_mid_stream.set()
                                resume_mid_stream.wait(timeout=3.0)
                            start_off = (seq_num - 1) * FILE_BLOCK_BYTES
                            blk = large_nc_bytes[start_off : start_off + FILE_BLOCK_BYTES]
                            conn_s.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", seq_num) + blk))
                        elif fr.ptype == PTYPE_FILE_END:
                            in_xfer = False
                            conn_s.sendall(build_frame(PTYPE_FILE_END, b"ok\r\n"))
        finally:
            srv_sock.close()

    peer_t = threading.Thread(target=_mock_large_z1_server, daemon=True)
    peer_t.start()
    try:
        r_conn = client.post(
            "/api/monitor/connect",
            json={"host": "127.0.0.1", "port": mock_port, "auto_reconnect": False},
        )
        assert r_conn.status_code == 200
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if client.get("/api/monitor/status").json()["connection"]["connected"]:
                break
            time.sleep(0.03)

        # Also wrap tcp_client.download_sd_file's on_progress via a spy while calling POST /api/monitor/sd-download
        orig_dl = iso_svc.tcp_client.download_sd_file

        def _spy_download_sd_file(*args, **kwargs):
            orig_cb = kwargs.get("on_progress")

            def _wrapped_cb(done_b, total_b, bytes_rx, att, retries_cnt):
                progress_callbacks.append((done_b, total_b, bytes_rx, att, retries_cnt))
                if orig_cb is not None:
                    orig_cb(done_b, total_b, bytes_rx, att, retries_cnt)

            kwargs["on_progress"] = _wrapped_cb
            return orig_dl(*args, **kwargs)

        iso_svc.tcp_client.download_sd_file = _spy_download_sd_file  # type: ignore[method-assign]

        dl_holder: dict[str, object] = {}

        def _run_post_dl() -> None:
            dl_holder["resp"] = client.post(
                "/api/monitor/sd-download",
                json={"path": "/sd/gcodes/helmet_reverse_finish_only.nc", "select": True},
            )

        dl_thread = threading.Thread(target=_run_post_dl, daemon=True)
        dl_thread.start()

        assert paused_mid_stream.wait(timeout=8.0), "Timed out waiting for stream to reach block 265/1113"
        st_mid = client.get("/api/monitor/status").json()
        xfer_mid = st_mid["sd_transfer"]
        assert xfer_mid["active"] is True
        assert xfer_mid["filename"] == "helmet_reverse_finish_only.nc"
        assert xfer_mid["total_blocks"] == 1113
        assert xfer_mid["done_blocks"] == 264
        assert xfer_mid["bytes_downloaded"] == 264 * FILE_BLOCK_BYTES
        assert xfer_mid["pct"] == pytest.approx(round((264.0 / 1113.0) * 100.0, 1))
        assert xfer_mid["attempt"] == 1
        assert xfer_mid["max_attempts"] == 3
        assert xfer_mid["retries"] == 0

        resume_mid_stream.set()
        dl_thread.join(timeout=20.0)
        assert not dl_thread.is_alive(), "1,113-block SD download thread did not finish"

        r_dl = dl_holder["resp"]
        assert r_dl.status_code == 200  # type: ignore[union-attr]
        dl_json = r_dl.json()  # type: ignore[union-attr]
        assert dl_json["ok"] is True
        assert dl_json["filename"] == "helmet_reverse_finish_only.nc"
        assert dl_json["job_title"] == "Helmet Reverse Finish Only"
        assert dl_json["size_bytes"] == len(large_nc_bytes)
        assert dl_json["attempt"] == 1
        assert dl_json["retries"] == 0

        # Completion status must reset `active == False` while preserving final 1113/1113 totals
        st_done = dl_json["status"]["sd_transfer"]
        assert st_done["active"] is False
        assert st_done["done_blocks"] == 1113
        assert st_done["total_blocks"] == 1113
        assert st_done["bytes_downloaded"] == len(large_nc_bytes)
        assert st_done["pct"] == pytest.approx(100.0)

        # Verify on_progress fired cleanly from (0, 1113) through (1113, 1113)
        assert progress_callbacks[0] == (0, 1113, 0, 1, 0)
        assert progress_callbacks[1] == (1, 1113, FILE_BLOCK_BYTES, 1, 0)
        assert progress_callbacks[-1] == (1113, 1113, len(large_nc_bytes), 1, 0)

        # Verify zero background `?` / `progress` frames interfered during the transfer
        assert intrusive_frames_during_xfer == []

        # Verify exact byte-for-byte & MD5 equality on persisted `.nc`
        r_raw = client.get("/api/monitor/jobs/helmet_reverse_finish_only.nc/raw")
        assert r_raw.status_code == 200
        assert len(r_raw.content) == len(large_nc_bytes)
        assert hashlib.md5(r_raw.content).hexdigest() == expected_md5
        assert r_raw.content == large_nc_bytes
    finally:
        resume_mid_stream.set()
        stop_peer.set()
        iso_svc.shutdown()
        peer_t.join(timeout=2.0)


def test_sd_download_per_block_stall_duplicate_out_of_order_and_0xb6_recovery():
    """
    Verify per-block recovery inside a single SD download session (`max_block_retries=5`):
      a) Silent packet drop on Step 2 (`0xB2` `FILE_VIEW`) and on block 3 (`0xB3(3)`) ->
         `stall_window` expires, client automatically re-requests and recovers cleanly.
      b) Duplicate late `rx_seq < seq` frames on block 5 (`rx_seq=4`, `rx_seq=2` with bogus bytes)
         followed by real `seq=5` -> ignored without corrupting output or burning retries.
      c) Out-of-order `rx_seq > seq` frame on block 6 (`rx_seq=9`) + truncated `< 4`-byte frame
         on block 8 -> re-requests expected `seq` and recovers cleanly without aborting.
      d) Multiple `0xB6` (`PTYPE_FILE_RETRY`) frames (`3 < max_block_retries=5`) on block 7 ->
         re-requests `0xB3(7)` and recovers cleanly with exact MD5-verified bytes.
    """
    import hashlib
    import socket
    import struct
    import threading
    import time

    from z1_monitor.core.protocol import (
        FILE_BLOCK_BYTES,
        FrameStreamDecoder,
        MakeraZ1TcpMonitorClient,
        PTYPE_FILE_DATA,
        PTYPE_FILE_END,
        PTYPE_FILE_MD5,
        PTYPE_FILE_RETRY,
        PTYPE_FILE_START,
        PTYPE_FILE_VIEW,
        build_frame,
    )

    n_blocks = 10
    target_bytes = b"".join(
        f";BLOCK={b:02d}\r\n".encode("ascii") + bytes(((b * 31 + i) % 90 + 32 for i in range(8180)))
        for b in range(1, n_blocks)
    ) + b";FINAL_BLOCK_10\r\nG0 Z10.0\r\nM5\r\nM30\r\n"
    assert (len(target_bytes) + FILE_BLOCK_BYTES - 1) // FILE_BLOCK_BYTES == n_blocks
    expected_md5 = hashlib.md5(target_bytes).hexdigest().encode("ascii")

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv_port = srv.getsockname()[1]
    stop_srv = threading.Event()

    file_start_rx: list[bytes] = []
    view_reqs = 0
    block_req_counts: dict[int, int] = {}

    def _glitchy_z1_peer() -> None:
        nonlocal view_reqs
        srv.settimeout(3.0)
        try:
            conn_s, _ = srv.accept()
        except socket.timeout:
            srv.close()
            return
        dec = FrameStreamDecoder()
        try:
            with conn_s:
                conn_s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                conn_s.settimeout(0.2)
                while not stop_srv.is_set():
                    try:
                        chunk = conn_s.recv(4096)
                        if not chunk:
                            break
                    except socket.timeout:
                        continue
                    for fr in dec.feed(chunk):
                        if fr.ptype == PTYPE_FILE_START:
                            file_start_rx.append(fr.payload)
                            conn_s.sendall(build_frame(PTYPE_FILE_MD5, expected_md5))
                        elif fr.ptype == PTYPE_FILE_VIEW:
                            view_reqs += 1
                            if view_reqs == 1:
                                # Silent drop on first 0xB2 request to test FILE_VIEW stall retry
                                continue
                            conn_s.sendall(
                                build_frame(PTYPE_FILE_VIEW, struct.pack(">IH", n_blocks, FILE_BLOCK_BYTES))
                            )
                        elif fr.ptype == PTYPE_FILE_DATA and len(fr.payload) >= 4:
                            (seq_num,) = struct.unpack(">I", fr.payload[:4])
                            cnt = block_req_counts.get(seq_num, 0) + 1
                            block_req_counts[seq_num] = cnt
                            start_off = (seq_num - 1) * FILE_BLOCK_BYTES
                            real_blk = target_bytes[start_off : start_off + FILE_BLOCK_BYTES]

                            if seq_num == 3 and cnt == 1:
                                # (a) Silent packet drop on block 3 -> triggers stall_window re-request
                                continue
                            if seq_num == 5 and cnt == 1:
                                # (b) Duplicate late rx_seq < seq frames followed immediately by real seq=5
                                conn_s.sendall(
                                    build_frame(PTYPE_FILE_DATA, struct.pack(">I", 4) + b"DUPLICATE_OLD_4")
                                )
                                conn_s.sendall(
                                    build_frame(PTYPE_FILE_DATA, struct.pack(">I", 2) + b"DUPLICATE_OLD_2")
                                )
                                conn_s.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", 5) + real_blk))
                                continue
                            if seq_num == 6 and cnt == 1:
                                # (c) Out-of-order rx_seq > seq frame -> triggers re-request of seq=6
                                conn_s.sendall(
                                    build_frame(PTYPE_FILE_DATA, struct.pack(">I", 9) + b"OUT_OF_ORDER_9")
                                )
                                continue
                            if seq_num == 7 and cnt <= 3:
                                # (d) 3 consecutive 0xB6 PTYPE_FILE_RETRY frames (< max_block_retries=5)
                                conn_s.sendall(build_frame(PTYPE_FILE_RETRY, struct.pack(">I", seq_num)))
                                continue
                            if seq_num == 8 and cnt == 1:
                                # Malformed < 4-byte 0xB3 frame -> triggers re-request of seq=8
                                conn_s.sendall(build_frame(PTYPE_FILE_DATA, b"\x00\x08"))
                                continue

                            conn_s.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", seq_num) + real_blk))
                        elif fr.ptype == PTYPE_FILE_END:
                            conn_s.sendall(build_frame(PTYPE_FILE_END, b"ok\r\n"))
        finally:
            srv.close()

    peer_t = threading.Thread(target=_glitchy_z1_peer, daemon=True)
    peer_t.start()
    tcp_cli = MakeraZ1TcpMonitorClient()
    progress_events: list[tuple[int, int, int, int, int]] = []
    try:
        tcp_cli.connect("127.0.0.1", port=srv_port, auto_reconnect=False)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and not tcp_cli.connected:
            time.sleep(0.02)
        assert tcp_cli.connected is True

        dl_bytes = tcp_cli.download_sd_file(
            "/sd/gcodes/glitch_recovery_test.nc",
            block_timeout_sec=0.15,
            max_block_retries=5,
            max_attempts=2,
            on_progress=lambda d, t, b, a, r: progress_events.append((d, t, b, a, r)),
        )
        assert dl_bytes == target_bytes
        assert hashlib.md5(dl_bytes).hexdigest().encode("ascii") == expected_md5

        # Recovered completely inside Attempt 1!
        assert len(file_start_rx) == 1
        assert view_reqs == 2
        assert block_req_counts[3] == 2  # 1 silent drop + 1 recovery
        assert block_req_counts[5] == 1  # duplicate rx_seq < seq ignored without burning a retry!
        assert block_req_counts[6] == 2  # 1 out-of-order rx_seq > seq + 1 recovery
        assert block_req_counts[7] == 4  # 3 x 0xB6 PTYPE_FILE_RETRY + 1 recovery
        assert block_req_counts[8] == 2  # 1 truncated <4B frame + 1 recovery

        # Cumulative block retries = 1 (view) + 1 (blk3) + 0 (blk5) + 1 (blk6) + 3 (blk7) + 1 (blk8) == 7
        assert progress_events[-1] == (n_blocks, n_blocks, len(target_bytes), 1, 7)
    finally:
        stop_srv.set()
        tcp_cli.disconnect()
        peer_t.join(timeout=2.0)


def test_sd_download_whole_session_auto_retry_disconnect_md5_rejection_and_fast_timeout(tmp_path):
    """
    Verify whole-session auto-retry (`max_attempts = 3`) & fast-failure invariants:
      1. Mid-stream TCP socket drop at block 5/12 on attempt 1 -> `MakeraZ1TcpMonitorClient`
         auto-reconnects on TCP :2222 and succeeds transparently on attempt 2 via
         `POST /api/monitor/sd-download` (`attempt == 2`, exact verified bytes).
      2. Corrupt block/MD5 mismatch on attempt 1 -> auto-retries and succeeds on attempt 2 (`attempt == 2`).
      3. `Z1TransferRejectedError` (`0xB5` `PTYPE_FILE_CAN` on `0xB0` open / missing file) is NEVER
         retried (`file_start` count == 1, fast HTTP 409).
      4. Explicit small `timeout_sec=0.4` with `max_attempts=2` fails fast (`< 2.5s`) with
         `Z1TransferError` mentioning `(after 2 attempts: ...)` when server stalls permanently.
      5. `list_sd_files` auto-retries transient timeout (`max_attempts=2`) while never retrying
         `Z1TransferRejectedError`.
    """
    import hashlib
    import socket
    import struct
    import threading
    import time

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from z1_monitor.core.protocol import (
        FILE_BLOCK_BYTES,
        FrameStreamDecoder,
        PTYPE_CTRL_MULTI,
        PTYPE_CTRL_SINGLE,
        PTYPE_FILE_CAN,
        PTYPE_FILE_DATA,
        PTYPE_FILE_END,
        PTYPE_FILE_MD5,
        PTYPE_FILE_START,
        PTYPE_FILE_VIEW,
        PTYPE_LOAD_ERROR,
        PTYPE_LOAD_FINISH,
        PTYPE_LOAD_INFO,
        PTYPE_STATUS_RES,
        Z1TransferError,
        Z1TransferRejectedError,
        build_frame,
    )
    from z1_monitor.router import create_monitor_router
    from z1_monitor.core.service import MonitorService

    # Build a 12-block (~94 KB) valid `.nc` file
    lines_12 = [
        "; CoinCAM G-code Export",
        "; Program  : Midstream Reconnect Crest 12B",
        ";@MKR|TIME|seconds=420.0",
        ";@MKR|TOOL|number=1|diameter=1.000|name=1.0mm Ball Nose",
        "G21 G90 G17",
        "T1 M6",
        "S12000 M3",
    ]
    for i in range(160):
        lines_12.append(f"G1 X{-12.0 + (i % 24) * 1.0:.3f} Y{-10.0 + (i // 24) * 3.0:.3f} Z-0.350 F500.0")
    while sum(len(x) + 2 for x in lines_12) < 11 * FILE_BLOCK_BYTES + 3200:
        lines_12.append(f";PAD_{len(lines_12):05d}_" + ("B7D4E2" * 16))
    lines_12.extend(["M5", "M30"])
    nc_12_bytes = ("\r\n".join(lines_12) + "\r\n").encode("utf-8")
    assert (len(nc_12_bytes) + FILE_BLOCK_BYTES - 1) // FILE_BLOCK_BYTES == 12
    nc_12_md5 = hashlib.md5(nc_12_bytes).hexdigest().encode("ascii")

    corrupt_test_bytes = (
        b"; Program  : MD5 Retry Medallion\r\nG21 G90\r\nT1 M6\r\n"
        + (b"G1 X5.000 Y-5.000 Z-0.250 F450.0\r\n" * 600)
        + b"M5\r\nM30\r\n"
    )
    assert len(corrupt_test_bytes) > 2 * FILE_BLOCK_BYTES
    corrupt_test_md5 = hashlib.md5(corrupt_test_bytes).hexdigest().encode("ascii")

    uploads_dir = tmp_path / "retry_sd_uploads"
    iso_svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir)
    iso_app = FastAPI()
    iso_app.include_router(create_monitor_router(iso_svc))
    client = TestClient(iso_app)

    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(4)
    mock_port = srv_sock.getsockname()[1]
    assert mock_port not in (8420, 8421, 82)

    stop_peer = threading.Event()
    rx_lock = threading.Lock()
    file_start_by_path: dict[str, int] = {}
    ls_by_dir: dict[str, int] = {}
    accepted_conns = 0

    def _multi_conn_z1_server() -> None:
        nonlocal accepted_conns
        srv_sock.settimeout(0.25)
        try:
            while not stop_peer.is_set():
                try:
                    conn_s, _ = srv_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                accepted_conns += 1
                dec = FrameStreamDecoder()
                active_path = ""
                active_attempt = 0
                active_bytes = b""
                drop_conn_now = False
                with conn_s:
                    conn_s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn_s.settimeout(0.2)
                    try:
                        conn_s.sendall(
                            build_frame(
                                PTYPE_STATUS_RES,
                                b"<Idle|MPos:0,0,0|WPos:0,0,5.0|F:0,0,100|S:0,0,100|T:1,0,-1>",
                            )
                        )
                    except OSError:
                        continue
                    while not stop_peer.is_set() and not drop_conn_now:
                        try:
                            chunk = conn_s.recv(4096)
                            if not chunk:
                                break
                        except socket.timeout:
                            continue
                        except OSError:
                            break
                        for fr in dec.feed(chunk):
                            if fr.ptype == PTYPE_CTRL_SINGLE and fr.payload == b"?":
                                conn_s.sendall(
                                    build_frame(
                                        PTYPE_STATUS_RES,
                                        b"<Idle|MPos:0,0,0|WPos:0,0,5.0|F:0,0,100|S:0,0,100|T:1,0,-1>",
                                    )
                                )
                            elif fr.ptype == PTYPE_CTRL_MULTI and fr.payload.startswith(b"ls -s "):
                                dir_s = fr.payload[6:].decode("utf-8", errors="replace")
                                with rx_lock:
                                    ls_cnt = ls_by_dir.get(dir_s, 0) + 1
                                    ls_by_dir[dir_s] = ls_cnt
                                if dir_s == "/sd/locked_dir":
                                    conn_s.sendall(build_frame(PTYPE_LOAD_ERROR, b"Could not open directory"))
                                elif dir_s == "/sd/flaky_dir" and ls_cnt == 1:
                                    # Silent timeout on attempt 1 -> should succeed on attempt 2!
                                    continue
                                else:
                                    conn_s.sendall(
                                        build_frame(
                                            PTYPE_LOAD_INFO,
                                            f"reconnect_12b.nc {len(nc_12_bytes)} 20261114140000\r\n".encode("utf-8"),
                                        )
                                    )
                                    conn_s.sendall(build_frame(PTYPE_LOAD_FINISH, b""))
                            elif fr.ptype == PTYPE_FILE_START:
                                dl_cmd = fr.payload.decode("utf-8", errors="replace").strip()
                                req_path = dl_cmd.split(" ", 1)[1] if dl_cmd.startswith("download ") else ""
                                with rx_lock:
                                    att_num = file_start_by_path.get(req_path, 0) + 1
                                    file_start_by_path[req_path] = att_num
                                active_path = req_path
                                active_attempt = att_num

                                if req_path.endswith("missing_or_locked.nc"):
                                    conn_s.sendall(build_frame(PTYPE_FILE_CAN, b"SD file missing or locked"))
                                elif req_path.endswith("permanent_stall.nc"):
                                    # Never reply -> triggers deterministic fast timeout
                                    continue
                                elif req_path.endswith("reconnect_12b.nc"):
                                    active_bytes = nc_12_bytes
                                    conn_s.sendall(build_frame(PTYPE_FILE_MD5, nc_12_md5))
                                elif req_path.endswith("corrupt_once.nc"):
                                    active_bytes = corrupt_test_bytes
                                    conn_s.sendall(build_frame(PTYPE_FILE_MD5, corrupt_test_md5))
                                else:
                                    conn_s.sendall(build_frame(PTYPE_FILE_CAN, b"Unknown file"))
                            elif fr.ptype == PTYPE_FILE_VIEW:
                                n_b = (len(active_bytes) + FILE_BLOCK_BYTES - 1) // FILE_BLOCK_BYTES
                                conn_s.sendall(
                                    build_frame(PTYPE_FILE_VIEW, struct.pack(">IH", n_b, FILE_BLOCK_BYTES))
                                )
                            elif fr.ptype == PTYPE_FILE_DATA and len(fr.payload) >= 4:
                                (seq_num,) = struct.unpack(">I", fr.payload[:4])
                                if active_path.endswith("reconnect_12b.nc") and active_attempt == 1 and seq_num == 5:
                                    # Abruptly drop TCP socket midway at block 5/12 on Attempt 1!
                                    drop_conn_now = True
                                    break
                                start_off = (seq_num - 1) * FILE_BLOCK_BYTES
                                blk = bytearray(active_bytes[start_off : start_off + FILE_BLOCK_BYTES])
                                if active_path.endswith("corrupt_once.nc") and active_attempt == 1 and seq_num == 2:
                                    # Flip one byte on Attempt 1 so Step 4 MD5 check catches corruption & retries!
                                    blk[0] ^= 0xFF
                                conn_s.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", seq_num) + bytes(blk)))
                            elif fr.ptype == PTYPE_FILE_END:
                                conn_s.sendall(build_frame(PTYPE_FILE_END, b"ok\r\n"))
        finally:
            srv_sock.close()

    peer_t = threading.Thread(target=_multi_conn_z1_server, daemon=True)
    peer_t.start()
    try:
        r_conn = client.post(
            "/api/monitor/connect",
            json={"host": "127.0.0.1", "port": mock_port, "auto_reconnect": True},
        )
        assert r_conn.status_code == 200
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if client.get("/api/monitor/status").json()["connection"]["connected"]:
                break
            time.sleep(0.03)

        # ---------------------------------------------------------------------
        # 1. Mid-stream TCP disconnect at block 5/12 -> auto-reconnects & succeeds on Attempt 2
        # ---------------------------------------------------------------------
        r_reconn = client.post(
            "/api/monitor/sd-download",
            json={"path": "/sd/gcodes/reconnect_12b.nc", "select": True},
        )
        assert r_reconn.status_code == 200
        reconn_json = r_reconn.json()
        assert reconn_json["ok"] is True
        assert reconn_json["attempt"] == 2
        assert reconn_json["size_bytes"] == len(nc_12_bytes)
        assert reconn_json["job_title"] == "Midstream Reconnect Crest 12B"
        assert reconn_json["status"]["sd_transfer"]["active"] is False
        assert reconn_json["status"]["sd_transfer"]["attempt"] == 2
        assert file_start_by_path["/sd/gcodes/reconnect_12b.nc"] == 2
        assert accepted_conns >= 2
        assert client.get("/api/monitor/jobs/reconnect_12b.nc/raw").content == nc_12_bytes

        # ---------------------------------------------------------------------
        # 2. Corrupt MD5 on Attempt 1 -> auto-retries & succeeds cleanly on Attempt 2
        # ---------------------------------------------------------------------
        r_md5_retry = client.post(
            "/api/monitor/sd-download",
            json={"path": "/sd/gcodes/corrupt_once.nc", "select": True},
        )
        assert r_md5_retry.status_code == 200
        md5_json = r_md5_retry.json()
        assert md5_json["ok"] is True
        assert md5_json["attempt"] == 2
        assert md5_json["size_bytes"] == len(corrupt_test_bytes)
        assert file_start_by_path["/sd/gcodes/corrupt_once.nc"] == 2
        assert client.get("/api/monitor/jobs/corrupt_once.nc/raw").content == corrupt_test_bytes

        # ---------------------------------------------------------------------
        # 3. Rejected `0xB5` (`PTYPE_FILE_CAN`) is NEVER retried (1 `0xB0`, fast HTTP 409)
        # ---------------------------------------------------------------------
        t_rej0 = time.monotonic()
        r_rej = client.post(
            "/api/monitor/sd-download",
            json={"path": "/sd/gcodes/missing_or_locked.nc", "select": True},
        )
        t_rej_elapsed = time.monotonic() - t_rej0
        assert r_rej.status_code == 409
        assert r_rej.json()["ok"] is False
        assert file_start_by_path["/sd/gcodes/missing_or_locked.nc"] == 1
        assert t_rej_elapsed < 1.0

        # ---------------------------------------------------------------------
        # 4. Explicit small `timeout_sec=0.4` with `max_attempts=2` fails fast (< 2.5s)
        # ---------------------------------------------------------------------
        t_stall0 = time.monotonic()
        with pytest.raises(Z1TransferError) as exc_info:
            iso_svc.tcp_client.download_sd_file(
                "/sd/gcodes/permanent_stall.nc",
                timeout_sec=0.4,
                max_attempts=2,
            )
        t_stall_elapsed = time.monotonic() - t_stall0
        assert "(after 2 attempts:" in str(exc_info.value)
        assert file_start_by_path["/sd/gcodes/permanent_stall.nc"] == 2
        assert t_stall_elapsed < 2.5, f"Expected fast timeout < 2.5s, took {t_stall_elapsed:.2f}s"

        # ---------------------------------------------------------------------
        # 5. `list_sd_files` transient timeout retry (`max_attempts=2`) vs non-retried `0x85` error
        # ---------------------------------------------------------------------
        flaky_entries = iso_svc.tcp_client.list_sd_files("/sd/flaky_dir", timeout_sec=0.5, max_attempts=2)
        assert len(flaky_entries) == 1
        assert flaky_entries[0].name == "reconnect_12b.nc"
        assert ls_by_dir["/sd/flaky_dir"] == 2

        with pytest.raises(Z1TransferRejectedError):
            iso_svc.tcp_client.list_sd_files("/sd/locked_dir", timeout_sec=0.5, max_attempts=2)
        assert ls_by_dir["/sd/locked_dir"] == 1
    finally:
        stop_peer.set()
        iso_svc.shutdown()
        peer_t.join(timeout=2.0)


def test_monitor_adaptive_background_poll_rate_and_instant_ui_wake(tmp_path):
    """
    Verify adaptive background TCP :2222 refresh rate, Xteink/CrossPoint non-UI endpoints,
    and instant `wake_poll()` when `/monitor` UI wakes:
      1. `PoliteCoexistenceTracker().poll_silence_sec >= 2.0`, `ConnectionStatus` round-trip
         (`to_dict()` / `from_dict()` / `ensure()`), and bare `MonitorService(start_discovery=False)`
         without `persistence_path` performs zero disk I/O and spawns zero TCP threads.
      2. Active UI (`GET /api/monitor/status` with `X-Z1-UI: 1` or default):
         `background_mode is False` and `poll_interval_sec == 2.0`.
      3. No visible UI activity for > 13.0s while `GET /api/monitor/status` (`X-Z1-UI: 0`),
         `/api/monitor/summary`, `/api/monitor/eink.bin`, and `/api/monitor/sleep.bmp` are called:
         - Connection stays connected (`connected is True`), `background_mode is True`.
         - `Idle` state -> `poll_interval_sec == 12.0` (and outbound `?` polls respect 12.0s window).
         - `Run`, `Hold`, and `Tool` states -> `poll_interval_sec == 5.0`.
      4. Instant UI wake: calling `GET /api/monitor/status` (`X-Z1-UI: 1` or default) immediately
         restores `background_mode is False`, `poll_interval_sec == 2.0`, and emits an immediate
         `0xA1 ?` poll via `wake_poll()` when prior status is > 2.0s old without waiting 12.0s.
    """
    import socket
    import threading
    import time

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from z1_monitor.core.models import ConnectionStatus
    from z1_monitor.core.protocol import (
        FRAME_STATUS_POLL,
        FrameStreamDecoder,
        PoliteCoexistenceTracker,
        PTYPE_CTRL_SINGLE,
        PTYPE_STATUS_RES,
        build_frame,
    )
    from z1_monitor.router import create_monitor_router
    from z1_monitor.core.service import MonitorService

    # 1. Dataclass & tracker invariants + bare service zero-I/O / zero-TCP-thread check
    base_tracker = PoliteCoexistenceTracker()
    assert base_tracker.poll_silence_sec >= 2.0
    assert base_tracker.effective_poll_silence_sec == pytest.approx(2.0)
    base_tracker.set_poll_interval(12.0)
    assert base_tracker.effective_poll_silence_sec == pytest.approx(12.0)
    base_tracker.set_poll_interval(None)
    assert base_tracker.effective_poll_silence_sec == pytest.approx(2.0)

    sample_conn = ConnectionStatus(
        mode="live",
        host="192.168.1.88",
        port=2222,
        connected=True,
        last_seen_ms=145,
        error=None,
        sd_transfer_backoff=False,
        poll_interval_sec=5.0,
        background_mode=True,
        persisted_auto_reconnect=True,
        saved_host="192.168.1.88",
        saved_port=2222,
        saved_device_name="Makera Z1 Studio",
    )
    assert ConnectionStatus.from_dict(sample_conn.to_dict()) == sample_conn
    assert ConnectionStatus.ensure(sample_conn.to_dict()) == sample_conn

    bare_svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "bare_uploads")
    try:
        assert bare_svc._persistence_path is None
        assert bare_svc.tcp_client._thread is None
        assert bare_svc.tcp_client.connected is False
    finally:
        bare_svc.shutdown()

    # 2. Loopback mock Z1 TCP :2222 server + FastAPI TestClient
    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(2)
    mock_port = srv_sock.getsockname()[1]

    stop_peer = threading.Event()
    rx_lock = threading.Lock()
    poll_rx_times: list[float] = []
    poll_rx_evt = threading.Event()
    current_z1_payload = [b"<Idle|MPos:0,0,0|WPos:0,0,5.0|F:0,0,100|S:0,0,100|T:1,0,-1|C:3>"]

    def _mock_z1_peer() -> None:
        srv_sock.settimeout(0.2)
        try:
            while not stop_peer.is_set():
                try:
                    conn_s, _ = srv_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                dec = FrameStreamDecoder()
                with conn_s:
                    conn_s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn_s.settimeout(0.15)
                    try:
                        conn_s.sendall(build_frame(PTYPE_STATUS_RES, current_z1_payload[0]))
                    except OSError:
                        continue
                    while not stop_peer.is_set():
                        try:
                            chunk = conn_s.recv(4096)
                            if not chunk:
                                break
                        except socket.timeout:
                            continue
                        except OSError:
                            break
                        for fr in dec.feed(chunk):
                            if fr.ptype == PTYPE_CTRL_SINGLE and fr.payload == b"?":
                                with rx_lock:
                                    poll_rx_times.append(time.monotonic())
                                    poll_rx_evt.set()
                                conn_s.sendall(build_frame(PTYPE_STATUS_RES, current_z1_payload[0]))
        finally:
            srv_sock.close()

    peer_t = threading.Thread(target=_mock_z1_peer, daemon=True)
    peer_t.start()

    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "bg_poll_uploads")
    test_app = FastAPI()
    test_app.include_router(create_monitor_router(svc))
    client = TestClient(test_app)

    try:
        r_conn = client.post(
            "/api/monitor/connect",
            json={"host": "127.0.0.1", "port": mock_port, "auto_reconnect": True},
        )
        assert r_conn.status_code == 200
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            st0 = client.get("/api/monitor/status", headers={"X-Z1-UI": "1"}).json()
            if st0["connection"]["connected"]:
                break
            time.sleep(0.03)
        assert st0["connection"]["connected"] is True
        assert st0["connection"]["background_mode"] is False
        assert st0["connection"]["poll_interval_sec"] == pytest.approx(2.0)

        # Default header (omitted X-Z1-UI) also counts as active visible UI
        st_default = client.get("/api/monitor/status").json()
        assert st_default["connection"]["background_mode"] is False
        assert st_default["connection"]["poll_interval_sec"] == pytest.approx(2.0)

        # Age UI activity > 13.0s -> Idle background mode (12.0s), stays connected!
        with svc._lock:
            svc._last_ui_activity_mono = time.monotonic() - 20.0

        st_bg_idle = client.get("/api/monitor/status", headers={"X-Z1-UI": "0"}).json()
        assert st_bg_idle["connection"]["connected"] is True
        assert st_bg_idle["connection"]["background_mode"] is True
        assert st_bg_idle["connection"]["poll_interval_sec"] == pytest.approx(12.0)
        assert svc.tcp_client.tracker.effective_poll_silence_sec == pytest.approx(12.0)

        # Xteink & CrossPoint endpoints NEVER wake UI out of calm 12.0s background mode
        assert client.get("/api/monitor/summary").status_code == 200
        assert client.get("/api/monitor/eink.bin").status_code == 200
        assert client.get("/api/monitor/sleep.bmp").status_code == 200
        st_still_bg = client.get("/api/monitor/status?ui=0").json()
        assert st_still_bg["connection"]["connected"] is True
        assert st_still_bg["connection"]["background_mode"] is True
        assert st_still_bg["connection"]["poll_interval_sec"] == pytest.approx(12.0)

        # Verify tracker & live socket respect the 12.0s calm silence window when status is 5.0s old (< 12.0s)
        now_calm = time.monotonic()
        svc.tcp_client.tracker.last_status_rx_mono = now_calm - 5.0
        svc.tcp_client.tracker.last_poll_tx_mono = now_calm - 5.0
        assert svc.tcp_client.tracker.next_outbound_frames(now_mono=now_calm) == []
        with rx_lock:
            polls_before_quiet = len(poll_rx_times)
        time.sleep(0.45)  # >= 2 TCP loop ticks (0.2s each)
        with rx_lock:
            polls_after_quiet = len(poll_rx_times)
        assert polls_after_quiet == polls_before_quiet, (
            "Background Idle mode polled TCP :2222 before 12.0s calm window expired!"
        )
        # Once > 12.0s has elapsed in Idle background mode, tracker emits `0xA1 ?`
        probe_tracker = PoliteCoexistenceTracker()
        probe_tracker.reset(now_mono=100.0)
        probe_tracker.set_poll_interval(12.0)
        assert probe_tracker.next_outbound_frames(now_mono=111.9) == []
        assert probe_tracker.next_outbound_frames(now_mono=112.1) == [FRAME_STATUS_POLL]

        # Active CNC states (`Run`, `Hold`, `Tool`) in background mode -> 5.0s poll interval
        for active_raw, expected_state in (
            (b"<Run|MPos:0,0,0|WPos:1,2,-0.3|F:400,400,100|S:12000,12000,100|T:1,0,-1|P:50,15.0|Time:12>", "Run"),
            (b"<Hold|MPos:0,0,0|WPos:1,2,-0.3|F:0,400,100|S:0,12000,100|T:1,0,-1|P:50,15.0|Time:12>", "Hold"),
            (b"<Tool|MPos:0,0,0|WPos:0,0,15.0|F:0,0,100|S:0,0,100|T:1,2,-1|P:80,35.0|Time:28>", "Tool"),
        ):
            current_z1_payload[0] = active_raw
            telem_obj, _, _ = svc.tcp_client.tracker.on_frame(
                type("F", (), {"ptype": PTYPE_STATUS_RES, "payload": active_raw})(),  # type: ignore[arg-type]
                 None,  # type: ignore[arg-type]
                now_mono=time.monotonic(),
            )
            assert telem_obj is not None
            svc._on_live_telemetry(telem_obj, svc.tcp_client.tracker)
            st_bg_act = client.get("/api/monitor/status", headers={"X-Z1-UI": "0"}).json()
            assert st_bg_act["machine"]["state"] == expected_state
            assert st_bg_act["connection"]["connected"] is True
            assert st_bg_act["connection"]["background_mode"] is True
            assert st_bg_act["connection"]["poll_interval_sec"] == pytest.approx(5.0)
            assert svc.tcp_client.tracker.effective_poll_silence_sec == pytest.approx(5.0)

        # Return to Idle in background mode (12.0s), with last status 4.5s old (> 2.0s, < 12.0s)
        idle_raw = b"<Idle|MPos:0,0,0|WPos:0,0,5.0|F:0,0,100|S:0,0,100|T:1,0,-1|C:3>"
        current_z1_payload[0] = idle_raw
        idle_telem, _, _ = svc.tcp_client.tracker.on_frame(
            type("F", (), {"ptype": PTYPE_STATUS_RES, "payload": idle_raw})(),  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            now_mono=time.monotonic(),
        )
        assert idle_telem is not None
        svc._on_live_telemetry(idle_telem, svc.tcp_client.tracker)
        assert client.get("/api/monitor/status", headers={"X-Z1-UI": "0"}).json()["connection"][
            "poll_interval_sec"
        ] == pytest.approx(12.0)

        now_pre_wake = time.monotonic()
        svc.tcp_client.tracker.last_status_rx_mono = now_pre_wake - 4.5
        svc.tcp_client.tracker.last_poll_tx_mono = now_pre_wake - 4.5
        with rx_lock:
            before_wake_polls = len(poll_rx_times)
            poll_rx_evt.clear()

        # Instant UI wake: GET /api/monitor/status with X-Z1-UI: 1 restores 2.0s AND immediately polls `?`!
        t_wake0 = time.monotonic()
        st_woken = client.get("/api/monitor/status", headers={"X-Z1-UI": "1"}).json()
        assert st_woken["connection"]["connected"] is True
        assert st_woken["connection"]["background_mode"] is False
        assert st_woken["connection"]["poll_interval_sec"] == pytest.approx(2.0)
        assert poll_rx_evt.wait(timeout=0.8), "UI wake did not emit immediate 0xA1 `?` poll via wake_poll()!"
        assert (time.monotonic() - t_wake0) < 0.8
        with rx_lock:
            assert len(poll_rx_times) >= before_wake_polls + 1
    finally:
        stop_peer.set()
        svc.shutdown()
        peer_t.join(timeout=2.0)


def test_monitor_startup_persistence_and_auto_reconnect_lifecycle(tmp_path):
    """
    Verify `.coincam_cache/monitor_connection.json` atomic persistence & startup auto-reconnect:
      1. Connecting `svc1` (`persistence_path=state_file`) to loopback mock Z1 atomically writes
         `desired_connected == True`, `host == "127.0.0.1"`, `port == mock_port`, and exposes
         `persisted_auto_reconnect == True`.
      2. `svc1.start_demo()` and `svc1.shutdown()` both preserve `desired_connected == True` on disk.
      3. `svc2.configure_persistence(state_file, auto_restore=True)` automatically reconnects in the
         background while mock Z1 is running without any `/api/monitor/connect` call.
      4. Powered-off CNC at server startup + UDP :3333 instant wake: with mock TCP server stopped,
         `svc3.configure_persistence(state_file, auto_restore=True)` returns in < 0.2s (non-blocking),
         enters live auto-reconnect (`mode == "live"`, `connected == False`, `persisted_auto_reconnect == True`),
         and upon starting mock TCP server + receiving UDP :3333 discovery (`on_machine_seen`),
         reconnects in < 1.5s even from deep backoff!
      5. Explicit `POST /api/monitor/disconnect` (`svc3.disconnect(persist=True)`) writes
         `desired_connected == False` while retaining `saved_host`/`saved_port`/`saved_device_name`,
         and starting `svc4` with `configure_persistence(state_file, auto_restore=True)` stays
         `disconnected` with `saved_host == "127.0.0.1"`.
    """
    import json
    import socket
    import threading
    import time

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from z1_monitor.core.protocol import (
        FrameStreamDecoder,
        PTYPE_CTRL_SINGLE,
        PTYPE_STATUS_RES,
        build_frame,
    )
    from z1_monitor.router import create_monitor_router
    from z1_monitor.core.service import MonitorService

    state_file = tmp_path / "monitor_connection.json"

    class _ControllableMockZ1:
        def __init__(self, bind_port: int = 0) -> None:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.sock.bind(("127.0.0.1", bind_port))
            self.sock.listen(4)
            self.port: int = self.sock.getsockname()[1]
            self.stop_evt = threading.Event()
            self._conns: list[socket.socket] = []
            self._lock = threading.Lock()
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

        def _run(self) -> None:
            self.sock.settimeout(0.15)
            try:
                while not self.stop_evt.is_set():
                    try:
                        conn_s, _ = self.sock.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    with self._lock:
                        self._conns.append(conn_s)
                    dec = FrameStreamDecoder()
                    with conn_s:
                        conn_s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        conn_s.settimeout(0.15)
                        try:
                            conn_s.sendall(
                                build_frame(
                                    PTYPE_STATUS_RES,
                                    b"<Idle|MPos:0,0,0|WPos:0,0,5.0|F:0,0,100|S:0,0,100|T:1,0,-1|C:3>",
                                )
                            )
                        except OSError:
                            continue
                        while not self.stop_evt.is_set():
                            try:
                                chunk = conn_s.recv(4096)
                                if not chunk:
                                    break
                            except socket.timeout:
                                continue
                            except OSError:
                                break
                            for fr in dec.feed(chunk):
                                if fr.ptype == PTYPE_CTRL_SINGLE and fr.payload == b"?":
                                    conn_s.sendall(
                                        build_frame(
                                            PTYPE_STATUS_RES,
                                            b"<Idle|MPos:0,0,0|WPos:0,0,5.0|F:0,0,100|S:0,0,100|T:1,0,-1|C:3>",
                                        )
                                    )
            finally:
                try:
                    self.sock.close()
                except OSError:
                    pass

        def close(self) -> None:
            self.stop_evt.set()
            try:
                self.sock.close()
            except OSError:
                pass
            with self._lock:
                conns = list(self._conns)
                self._conns.clear()
            for c in conns:
                try:
                    c.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    c.close()
                except OSError:
                    pass
            self.thread.join(timeout=2.0)

    mock1 = _ControllableMockZ1(0)
    mock_port = mock1.port
    mock2: _ControllableMockZ1 | None = None
    svc1 = MonitorService(start_discovery=False, uploads_dir=tmp_path / "u1", persistence_path=state_file)
    svc2: MonitorService | None = None
    svc3: MonitorService | None = None
    svc4: MonitorService | None = None

    try:
        # 1. Connect svc1 -> verify atomic state_file creation & persisted_auto_reconnect
        svc1.connect("127.0.0.1", port=mock_port, auto_reconnect=True)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not svc1.tcp_client.connected:
            time.sleep(0.03)
        assert svc1.tcp_client.connected is True

        # Wait briefly for telemetry (`Ver:3` -> `model_id == 3`) to land as well
        deadline_ver = time.monotonic() + 1.0
        while time.monotonic() < deadline_ver and svc1.get_status()["machine"]["model_id"] != 3:
            time.sleep(0.02)

        assert state_file.is_file()
        assert list(tmp_path.glob("*.tmp")) == []
        saved_doc1 = json.loads(state_file.read_text(encoding="utf-8"))
        assert saved_doc1["desired_connected"] is True
        assert saved_doc1["host"] == "127.0.0.1"
        assert saved_doc1["port"] == mock_port
        assert saved_doc1["model_id"] == 3
        st1 = svc1.get_status()
        assert st1["connection"]["persisted_auto_reconnect"] is True
        assert st1["connection"]["saved_host"] == "127.0.0.1"
        assert st1["connection"]["saved_port"] == mock_port

        # Verify `start_demo()` does NOT clear `desired_connected == True` on disk
        svc1.start_demo(speed_mult=1.0)
        st1_demo = svc1.get_status()
        assert st1_demo["connection"]["mode"] == "demo"
        assert st1_demo["connection"]["persisted_auto_reconnect"] is True
        assert json.loads(state_file.read_text(encoding="utf-8"))["desired_connected"] is True

        # Reconnect live, then `shutdown()` (simulating server stop/restart) -> preserves desired_connected!
        svc1.connect("127.0.0.1", port=mock_port, auto_reconnect=True)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not svc1.tcp_client.connected:
            time.sleep(0.03)
        assert svc1.tcp_client.connected is True
        svc1.shutdown()
        assert json.loads(state_file.read_text(encoding="utf-8"))["desired_connected"] is True

        # 2. Construct svc2 & configure_persistence -> auto-reconnects without `/api/monitor/connect`!
        svc2 = MonitorService(start_discovery=False, uploads_dir=tmp_path / "u2")
        restored2 = svc2.configure_persistence(state_file, auto_restore=True)
        assert restored2 is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not svc2.tcp_client.connected:
            time.sleep(0.03)
        st2 = svc2.get_status()
        assert st2["connection"]["mode"] == "live"
        assert st2["connection"]["connected"] is True
        assert st2["connection"]["host"] == "127.0.0.1"
        assert st2["connection"]["port"] == mock_port
        assert st2["connection"]["persisted_auto_reconnect"] is True
        svc2.shutdown()

        # 3. Powered-off CNC at server startup + UDP :3333 instant wake
        mock1.close()
        svc3 = MonitorService(start_discovery=False, uploads_dir=tmp_path / "u3")
        t_cfg0 = time.monotonic()
        restored3 = svc3.configure_persistence(state_file, auto_restore=True)
        cfg_elapsed = time.monotonic() - t_cfg0
        assert restored3 is True
        assert cfg_elapsed < 0.2, f"configure_persistence blocked startup for {cfg_elapsed:.3f}s!"

        st3_init = svc3.get_status()
        assert st3_init["connection"]["mode"] == "live"
        assert st3_init["connection"]["connected"] is False
        assert st3_init["connection"]["persisted_auto_reconnect"] is True

        # Pre-seed failure count to 8 so once initial closed-port connect attempt fails,
        # `_run_loop` parks in the 10.0s deep backoff sleep — proving UDP :3333 wakes it in < 1.5s!
        svc3.tcp_client.consecutive_failures = 8
        deadline_fail = time.monotonic() + 4.0
        while time.monotonic() < deadline_fail and svc3.tcp_client.consecutive_failures < 9:
            time.sleep(0.03)
        assert svc3.tcp_client.consecutive_failures >= 9
        time.sleep(0.05)  # Ensure worker thread is parked inside `_wake_evt.wait(10.0)`

        mock2 = _ControllableMockZ1(mock_port)
        t_power_on = time.monotonic()
        parsed_disc = svc3.discovery.ingest_datagram(
            f"Makera Z1 Shop,127.0.0.1,{mock_port},0,1.2.4".encode("utf-8"),
            sender_ip="127.0.0.1",
        )
        assert parsed_disc is not None and parsed_disc.ip == "127.0.0.1"
        deadline_wake = time.monotonic() + 1.5
        while time.monotonic() < deadline_wake and not svc3.tcp_client.connected:
            time.sleep(0.02)
        wake_connect_sec = time.monotonic() - t_power_on
        assert svc3.tcp_client.connected is True, (
            f"svc3 did not auto-connect within 1.5s after UDP :3333 discovery wake (took {wake_connect_sec:.2f}s)"
        )
        assert wake_connect_sec < 1.5

        # 4. Explicit `POST /api/monitor/disconnect` clears auto-reconnect while retaining saved_host
        app3 = FastAPI()
        app3.include_router(create_monitor_router(svc3))
        client3 = TestClient(app3)
        r_disc = client3.post("/api/monitor/disconnect", json={})
        assert r_disc.status_code == 200
        st3_disc = r_disc.json()
        assert st3_disc["connection"]["mode"] == "disconnected"
        assert st3_disc["connection"]["connected"] is False
        assert st3_disc["connection"]["persisted_auto_reconnect"] is False
        assert st3_disc["connection"]["saved_host"] == "127.0.0.1"
        assert st3_disc["connection"]["saved_port"] == mock_port
        assert st3_disc["connection"]["saved_device_name"] == "Makera Z1 Shop"

        saved_doc_disc = json.loads(state_file.read_text(encoding="utf-8"))
        assert saved_doc_disc["desired_connected"] is False
        assert saved_doc_disc["host"] == "127.0.0.1"
        assert saved_doc_disc["port"] == mock_port
        assert saved_doc_disc["device_name"] == "Makera Z1 Shop"
        svc3.shutdown()

        # Starting svc4 after explicit Disconnect stays disconnected while exposing saved_host for UI prefill
        svc4 = MonitorService(start_discovery=False, uploads_dir=tmp_path / "u4")
        restored4 = svc4.configure_persistence(state_file, auto_restore=True)
        assert restored4 is False
        assert svc4.tcp_client._thread is None
        st4 = svc4.get_status()
        assert st4["connection"]["mode"] == "disconnected"
        assert st4["connection"]["connected"] is False
        assert st4["connection"]["persisted_auto_reconnect"] is False
        assert st4["connection"]["saved_host"] == "127.0.0.1"
        assert st4["connection"]["saved_port"] == mock_port
        assert st4["connection"]["saved_device_name"] == "Makera Z1 Shop"
    finally:
        for s in (svc1, svc2, svc3, svc4):
            if s is not None:
                s.shutdown()
        mock1.close()
        if mock2 is not None:
            mock2.close()


def test_monitor_frontend_visibility_wake_and_saved_host_prefill():
    """
    Verify `static/monitor.js` syntax, 109 == 109 DOM ID parity with `static/monitor.html`,
    zero unload-disconnect hooks, visibility-aware polling (`X-Z1-UI` header, 0 polls when hidden
    with sound OFF, 6000ms calm poll when hidden with sound ON, instant poll on visible wake),
    and `#inputHost` prefill from `status.connection.saved_host` when `localStorage` is empty.
    """
    import re
    import shutil
    import subprocess
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent
    static_dir = repo_root / "static"
    node_bin = shutil.which("node")
    assert node_bin is not None

    mon_js_path = static_dir / "monitor.js"
    mon_html_path = static_dir / "monitor.html"
    mon_js_bytes = mon_js_path.read_bytes()

    # 1. ES Module syntax check & exact 109 == 109 DOM ID parity
    chk = subprocess.run(
        [node_bin, "--input-type=module", "--check"],
        input=mon_js_bytes,
        capture_output=True,
    )
    assert chk.returncode == 0, chk.stderr.decode("utf-8", "replace")

    mon_js = mon_js_bytes.decode("utf-8")
    mon_html = mon_html_path.read_text(encoding="utf-8")
    js_ids = set(re.findall(r'(?:getElementById|\$)\(\s*["\']([^"\']+)["\']\s*\)', mon_js))
    html_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', mon_html))
    assert len(js_ids) == 108 and len(html_ids) == 108
    assert js_ids == html_ids
    assert "beforeunload" not in mon_js
    assert "pagehide" not in mon_js

    # 2. Node VM behavioral test for visibilitychange, X-Z1-UI headers, and saved_host prefill
    node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

let code = fs.readFileSync(process.argv[1], "utf8").replace(/\binit\(\)\s*;\s*$/, "");

const elements = new Map();
function makeEl(id = "") {
  const attrs = new Map();
  const listeners = new Map();
  const classes = new Set();
  return {
    id,
    textContent: "",
    innerHTML: "",
    value: "",
    hidden: false,
    disabled: false,
    open: false,
    selected: false,
    title: "",
    style: {},
    dataset: {},
    files: [],
    className: "",
    classList: {
      add(...names) { names.forEach((n) => classes.add(n)); },
      remove(...names) { names.forEach((n) => classes.delete(n)); },
      toggle(n, force) {
        const on = force === undefined ? !classes.has(n) : Boolean(force);
        if (on) classes.add(n); else classes.delete(n);
        return on;
      },
      contains(n) { return classes.has(n); },
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type, evt = {}) {
      for (const fn of listeners.get(type) || []) fn(evt);
    },
    appendChild() {},
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) { attrs.delete(k); },
    focus() {},
    click() {},
    closest() { return null; },
    getBoundingClientRect: () => ({ left: 0, width: 100 }),
  };
}

function getEl(id) {
  if (!elements.has(id)) elements.set(id, makeEl(id));
  return elements.get(id);
}

const docListeners = new Map();
const docObj = {
  hidden: false,
  getElementById: getEl,
  createElement: (tag) => makeEl(tag),
  querySelectorAll: () => [],
  documentElement: { setAttribute() {}, removeAttribute() {} },
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
  dispatch(type) {
    for (const fn of docListeners.get(type) || []) fn();
  },
};

let nextTimerId = 1;
const activeTimers = new Map();
function mockSetTimeout(fn, ms) {
  const id = nextTimerId++;
  activeTimers.set(id, { fn, ms });
  return id;
}
function mockClearTimeout(id) {
  activeTimers.delete(id);
}

const fetchCalls = [];
let statusPayload = {
  connection: {
    mode: "disconnected",
    host: "",
    port: 2222,
    connected: false,
    poll_interval_sec: 2.0,
    background_mode: false,
    persisted_auto_reconnect: false,
    saved_host: "192.168.1.88",
    saved_port: 2222,
    saved_device_name: "Makera Z1 Bench",
  },
  machine: { state: "Idle", elapsed_sec: 0, file_pct: 0, feed_override_pct: 100, wpos: [0, 0, 5] },
  job: { loaded: false, filename: null, overall_pct: 0 },
  next_tool_change: { waiting_now: false, has_upcoming: false },
  segments: [],
  tools: [],
  discovered: [],
  available_jobs: [],
  demo: { active: false, paused: false, speed_mult: 1 },
};

async function mockFetch(url, opts = {}) {
  fetchCalls.push({ url, opts });
  return {
    ok: true,
    status: 200,
    json: async () => JSON.parse(JSON.stringify(statusPayload)),
  };
}

const storage = new Map();
const ctx = vm.createContext({
  assert,
  console,
  document: docObj,
  window: { location: { search: "", origin: "http://127.0.0.1:8421" } },
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
  },
  performance: { now: () => 1000 },
  fetch: mockFetch,
  URLSearchParams,
  Number, Math, String, Array, Object, Boolean, Date, JSON, RegExp, Error, Promise,
  setTimeout: mockSetTimeout,
  clearTimeout: mockClearTimeout,
  setInterval: () => 999,
});

vm.runInContext(code, ctx);

(async () => {
  const flush = () => new Promise((r) => setImmediate(r));

  // Start app with empty localStorage & visible document (`document.hidden = false`)
  vm.runInContext("init();", ctx);
  await flush();
  await flush();

  // (a) Initial visible poll sent `"X-Z1-UI": "1"` and prefilled `#inputHost` from `saved_host`!
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fetchCalls[0].url, "/api/monitor/status");
  assert.strictEqual(fetchCalls[0].opts.headers["X-Z1-UI"], "1");
  assert.strictEqual(getEl("inputHost").value, "192.168.1.88");
  assert.strictEqual(getEl("inputPort").value, "2222");
  assert.ok(getEl("connDetailText").textContent.includes("Makera Z1 Bench"));
  assert.strictEqual(activeTimers.size, 1, "Visible UI should have 1 scheduled poll timer");

  // (b) Hide tab with `soundEnabled = false` -> clears poll timer (0 background HTTP polls!)
  docObj.hidden = true;
  docObj.dispatch("visibilitychange");
  await flush();
  assert.strictEqual(vm.runInContext("state.pollTimerId", ctx), null);
  assert.strictEqual(activeTimers.size, 0, "Hidden tab with sound OFF must schedule 0 poll timers");
  assert.strictEqual(fetchCalls.length, 1, "Hiding tab must not trigger a poll or disconnect");

  // (c) Enable sound alerts while hidden -> schedules calm 6000ms timer with `"X-Z1-UI": "0"`
  vm.runInContext("state.soundEnabled = true;", ctx);
  docObj.dispatch("visibilitychange");
  await flush();
  const soundTimerId = vm.runInContext("state.pollTimerId", ctx);
  assert.notStrictEqual(soundTimerId, null);
  assert.strictEqual(activeTimers.get(soundTimerId).ms, 6000);

  // Execute the scheduled hidden sound-alert timer callback -> verifies `"X-Z1-UI": "0"`
  const timerEntry = activeTimers.get(soundTimerId);
  activeTimers.delete(soundTimerId);
  await timerEntry.fn();
  await flush();
  assert.strictEqual(fetchCalls.length, 2);
  assert.strictEqual(fetchCalls[1].opts.headers["X-Z1-UI"], "0");

  // Turn sound back OFF while hidden -> clears timer again
  vm.runInContext("state.soundEnabled = false;", ctx);
  docObj.dispatch("visibilitychange");
  await flush();
  assert.strictEqual(vm.runInContext("state.pollTimerId", ctx), null);
  assert.strictEqual(activeTimers.size, 0);

  // (d) Wake tab (`document.hidden = false`) -> immediate poll with `"X-Z1-UI": "1"` + resumes active timer!
  statusPayload.connection = {
    ...statusPayload.connection,
    mode: "live",
    host: "192.168.1.88",
    connected: false,
    persisted_auto_reconnect: true,
  };
  docObj.hidden = false;
  docObj.dispatch("visibilitychange");
  await flush();
  await flush();
  assert.strictEqual(fetchCalls.length, 3);
  assert.strictEqual(fetchCalls[2].opts.headers["X-Z1-UI"], "1");
  assert.notStrictEqual(vm.runInContext("state.pollTimerId", ctx), null);
  assert.strictEqual(getEl("btnDisconnect").disabled, false);
  assert.ok(getEl("connDetailText").textContent.includes("Auto-reconnect standing by"));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    res = subprocess.run(
        [node_bin, "-e", node_script, str(mon_js_path)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"Node VM monitor.js test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"



def test_z1_monitor_zero_coincam_imports_and_display_adapter_registry(tmp_path: Path):
    """
    Standalone `z1-monitor` multi-ESP32 architecture & decoupling contract:
      1. Zero `coincam` imports or references exist anywhere inside `z1_monitor/**`.
      2. `z1_monitor/core/router.py` is 100% device-agnostic (zero Xteink / CrossPoint imports
         or `/eink.*`, `/sleep.*`, `/crosspoint/*` route handlers).
      3. `GET /api/monitor/displays` lists registered companion display adapters (`xteink_eink`
         and `crosspoint`) with their IDs, names, descriptions, and endpoints.
      4. `create_app(enable_displays=False)` cleanly serves core CNC status, compact ESP32 summary,
         `/healthz`, and `GET /` -> `/monitor` redirect while omitting all display-specific routes (404).
    """
    import ast

    from z1_monitor.app import create_app
    from z1_monitor.core.service import MonitorService
    import z1_monitor.displays as displays_pkg

    pkg_dir = REPO_ROOT / "z1_monitor"
    py_files = sorted(pkg_dir.rglob("*.py"))
    assert len(py_files) >= 10, f"Expected modular z1_monitor package, found {len(py_files)} .py files"

    for py_file in py_files:
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not (
                        alias.name == "coincam" or alias.name.startswith("coincam.")
                    ), f"Forbidden coincam import in {py_file}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not (
                    node.module == "coincam" or node.module.startswith("coincam.")
                ), f"Forbidden coincam from-import in {py_file}: {node.module}"

    # Verify `z1_monitor/core/router.py` has zero Xteink or CrossPoint coupling
    core_router_path = pkg_dir / "core" / "router.py"
    assert core_router_path.is_file()
    core_router_src = core_router_path.read_text(encoding="utf-8")
    core_router_tree = ast.parse(core_router_src, filename=str(core_router_path))
    for node in ast.walk(core_router_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "xteink" not in alias.name.lower() and "crosspoint" not in alias.name.lower()
                assert "displays" not in alias.name.lower()
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert "xteink" not in node.module.lower() and "crosspoint" not in node.module.lower()
    for display_route_tok in (
        "/api/monitor/eink.bin",
        "/api/monitor/eink.png",
        "/api/monitor/sleep.bmp",
        "/api/monitor/sleep.png",
        "/api/monitor/crosspoint/catalog.json",
        "/api/monitor/crosspoint/hub",
    ):
        assert display_route_tok not in core_router_src, (
            f"Display route {display_route_tok} must live in z1_monitor/displays/, not core/router.py!"
        )

    # Verify pluggable DisplayAdapterSpec registry exports
    assert hasattr(displays_pkg, "DisplayAdapterSpec")
    assert hasattr(displays_pkg, "DEFAULT_DISPLAY_ADAPTERS")
    assert hasattr(displays_pkg, "mount_display_adapters")
    adapter_ids = [spec.id for spec in displays_pkg.DEFAULT_DISPLAY_ADAPTERS]
    assert "xteink_eink" in adapter_ids
    assert "crosspoint" in adapter_ids

    svc_full = MonitorService(start_discovery=False, uploads_dir=tmp_path / "disp_full")
    svc_core = MonitorService(start_discovery=False, uploads_dir=tmp_path / "disp_core")
    try:
        # Full app (`enable_displays=True` default): serves core + display adapters
        full_client = TestClient(create_app(service=svc_full, enable_displays=True))
        r_health = full_client.get("/healthz")
        assert r_health.status_code == 200
        r_root = full_client.get("/", follow_redirects=False)
        assert r_root.status_code in (301, 302, 303, 307, 308)
        assert r_root.headers.get("location", "").endswith("/monitor")

        r_disp = full_client.get("/api/monitor/displays")
        assert r_disp.status_code == 200
        disp_payload = r_disp.json()
        disp_list = disp_payload["displays"] if isinstance(disp_payload, dict) and "displays" in disp_payload else disp_payload
        assert isinstance(disp_list, list)
        by_id = {d["id"]: d for d in disp_list}
        assert {"xteink_eink", "crosspoint"}.issubset(by_id.keys())
        for req_id in ("xteink_eink", "crosspoint"):
            entry = by_id[req_id]
            assert isinstance(entry.get("name"), str) and entry["name"]
            assert isinstance(entry.get("description"), str) and entry["description"]
            assert isinstance(entry.get("endpoints"), list) and len(entry["endpoints"]) >= 2

        assert full_client.get("/api/monitor/eink.bin").status_code == 200
        assert full_client.get("/api/monitor/sleep.bmp").status_code == 200

        # Headless/core-only app (`enable_displays=False`): serves core telemetry & summary without display routes
        core_client = TestClient(create_app(service=svc_core, enable_displays=False))
        assert core_client.get("/healthz").status_code == 200
        assert core_client.get("/api/monitor/status").status_code == 200
        r_core_sum = core_client.get("/api/monitor/summary")
        assert r_core_sum.status_code == 200
        assert len(r_core_sum.content) < 1200
        assert "st" in r_core_sum.json() and "pct" in r_core_sum.json()

        r_core_disp = core_client.get("/api/monitor/displays")
        assert r_core_disp.status_code == 200
        core_disp_json = r_core_disp.json()
        core_disp_items = (
            core_disp_json["displays"]
            if isinstance(core_disp_json, dict) and "displays" in core_disp_json
            else core_disp_json
        )
        assert core_disp_items == []

        for unmounted_route in (
            "/api/monitor/eink.bin",
            "/api/monitor/eink.png",
            "/api/monitor/sleep.bmp",
            "/api/monitor/sleep.png",
            "/api/monitor/crosspoint/catalog.json",
            "/api/monitor/crosspoint/hub/catalog.json",
        ):
            assert core_client.get(unmounted_route).status_code == 404, (
                f"Expected {unmounted_route} to be unmounted (404) when enable_displays=False"
            )
    finally:
        svc_full.shutdown()
        svc_core.shutdown()


def test_z1_monitor_websocket_summary_push_and_machine_action(tmp_path: Path):
    """
    Real-time ESP32 WebSocket stream (`WS /api/monitor/ws`):
      1. Connecting via `TestClient.websocket_connect("/api/monitor/ws")` immediately pushes
         an initial `< 1.2 KB` compact summary JSON frame (`st`, `m`, `pct`, `wx`, `wy`, `wz`, `tools`, `ops`).
      2. Live CNC telemetry updates (`_on_live_telemetry` / `demo` state updates) push updated
         compact summary frames to connected WebSocket clients automatically via `MonitorService` pub/sub.
      3. Sending `{"action": "hold"}` and `{"action": "resume"}` over the WebSocket executes
         machine Feed Hold & Cycle Resume and pushes/returns the updated `"Hold"` -> `"Run"` state!
    """
    from z1_monitor.app import create_app
    from z1_monitor.core.protocol import PoliteCoexistenceTracker, parse_status_payload
    from z1_monitor.core.service import MonitorService

    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "ws_uploads")
    app = create_app(service=svc)
    client = TestClient(app)

    def _recv_until(ws, predicate, max_msgs: int = 8) -> dict:
        last_doc: dict = {}
        for _ in range(max_msgs):
            msg = ws.receive_json()
            assert isinstance(msg, dict)
            # Unwrap if wrapped in envelope, or accept direct compact summary / ack
            summary_candidate = msg.get("summary") if isinstance(msg.get("summary"), dict) else msg
            last_doc = summary_candidate
            if predicate(msg, summary_candidate):
                return summary_candidate
        raise AssertionError(f"WebSocket condition not met within {max_msgs} messages; last={last_doc!r}")

    try:
        # Start Demo mode paused at 25%, then set running at ultra-calm speed so state == "Run"
        svc.start_demo(speed_mult=0.001)
        svc.demo_seek_pct(25.0)

        with client.websocket_connect("/api/monitor/ws") as ws:
            # 1. Immediate initial compact summary payload on connect
            init_msg = ws.receive_json()
            init_sum = init_msg.get("summary") if isinstance(init_msg.get("summary"), dict) else init_msg
            assert len(json.dumps(init_sum).encode("utf-8")) < 1200
            assert init_sum["m"] is True
            assert init_sum["st"] == "Run"
            assert 20 <= init_sum["pct"] <= 30
            assert "wx" in init_sum and "wy" in init_sum and "wz" in init_sum

            # 2. WebSocket machine action round-trip: `{"action": "hold"}` -> `"Hold"`, `{"action": "resume"}` -> `"Run"`
            ws.send_json({"action": "hold"})
            hold_sum = _recv_until(
                ws,
                lambda raw, sm: sm.get("st") == "Hold" or (raw.get("ok") is True and svc.get_compact_summary()["st"] == "Hold"),
            )
            assert svc.get_compact_summary()["st"] == "Hold"
            if "st" in hold_sum:
                assert hold_sum["st"] == "Hold"

            ws.send_json({"action": "resume"})
            res_sum = _recv_until(
                ws,
                lambda raw, sm: sm.get("st") == "Run" or (raw.get("ok") is True and svc.get_compact_summary()["st"] == "Run"),
            )
            assert svc.get_compact_summary()["st"] == "Run"
            if "st" in res_sum:
                assert res_sum["st"] == "Run"

            # 3. Live CNC telemetry push over real loopback TCP :2222 -> MonitorService pub/sub -> WebSocket
            import socket
            import threading
            from z1_monitor.core.protocol import PTYPE_STATUS_RES, build_frame

            svc.stop_demo()
            srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv_sock.bind(("127.0.0.1", 0))
            srv_sock.listen(1)
            ws_mock_port = srv_sock.getsockname()[1]
            stop_ws_peer = threading.Event()
            send_second_frame = threading.Event()

            def _ws_live_z1_peer() -> None:
                srv_sock.settimeout(3.0)
                try:
                    conn_s, _ = srv_sock.accept()
                except socket.timeout:
                    srv_sock.close()
                    return
                try:
                    with conn_s:
                        conn_s.sendall(
                            build_frame(
                                PTYPE_STATUS_RES,
                                b"<Run|MPos:0,0,0|WPos:1.00,-2.00,-0.30|F:400,400,100|S:12000,12000,100|T:1,0,-1|P:90,22.0|Time:40>",
                            )
                        )
                        if send_second_frame.wait(timeout=3.0):
                            conn_s.sendall(
                                build_frame(
                                    PTYPE_STATUS_RES,
                                    b"<Run|MPos:0,0,0|WPos:12.34,-5.67,-0.85|F:480,480,100|S:12000,12000,100|T:2,0,-1|P:210,64.0|Time:118>",
                                )
                            )
                        stop_ws_peer.wait(timeout=2.0)
                finally:
                    srv_sock.close()

            ws_peer_t = threading.Thread(target=_ws_live_z1_peer, daemon=True)
            ws_peer_t.start()
            try:
                svc.connect("127.0.0.1", port=ws_mock_port, auto_reconnect=False)
                first_live = _recv_until(
                    ws,
                    lambda _raw, sm: sm.get("m") is True and sm.get("st") == "Run" and abs(float(sm.get("wx", 0.0)) - 1.0) < 0.05,
                )
                assert first_live["t"] == 1

                send_second_frame.set()
                pushed_live = _recv_until(
                    ws,
                    lambda _raw, sm: sm.get("m") is True and sm.get("st") == "Run" and abs(float(sm.get("wx", 0.0)) - 12.34) < 0.05,
                )
                assert pushed_live["m"] is True
                assert pushed_live["st"] == "Run"
                assert pushed_live["t"] == 2
                assert pushed_live["wx"] == pytest.approx(12.34, abs=0.05)
                assert pushed_live["wy"] == pytest.approx(-5.67, abs=0.05)
                assert pushed_live["wz"] == pytest.approx(-0.85, abs=0.05)
            finally:
                stop_ws_peer.set()
                svc.disconnect()
                ws_peer_t.join(timeout=2.0)
    finally:
        svc.shutdown()


def test_override_frame_builders_and_clamping():
    from z1_monitor.core.protocol import (
        OVERRIDE_MAX_PCT,
        OVERRIDE_MIN_PCT,
        OVERRIDE_STEP_PCT,
        PTYPE_CTRL_MULTI,
        FrameStreamDecoder,
        build_feed_override_frame,
        build_spindle_override_frame,
        clamp_override_pct,
    )

    assert OVERRIDE_MIN_PCT == 10
    assert OVERRIDE_MAX_PCT == 300
    assert OVERRIDE_STEP_PCT == 10
    assert clamp_override_pct(-5) == 10
    assert clamp_override_pct(100) == 100
    assert clamp_override_pct(999) == 300

    dec = FrameStreamDecoder()
    f_feed = dec.feed(build_feed_override_frame(110))
    assert len(f_feed) == 1
    assert f_feed[0].ptype == PTYPE_CTRL_MULTI
    assert f_feed[0].payload == b"M220 S110"
    assert not f_feed[0].payload.endswith((b"\r", b"\n"))

    f_feed_lo = dec.feed(build_feed_override_frame(1))
    assert f_feed_lo[0].payload == b"M220 S10"
    f_feed_hi = dec.feed(build_feed_override_frame(500))
    assert f_feed_hi[0].payload == b"M220 S300"

    f_spindle = dec.feed(build_spindle_override_frame(90))
    assert len(f_spindle) == 1
    assert f_spindle[0].ptype == PTYPE_CTRL_MULTI
    assert f_spindle[0].payload == b"M223 S90"
    assert not f_spindle[0].payload.endswith((b"\r", b"\n"))

    f_spindle_lo = dec.feed(build_spindle_override_frame(0))
    assert f_spindle_lo[0].payload == b"M223 S10"
    f_spindle_hi = dec.feed(build_spindle_override_frame(450))
    assert f_spindle_hi[0].payload == b"M223 S300"

    from z1_monitor.core.protocol import MakeraZ1TcpMonitorClient

    cli = MakeraZ1TcpMonitorClient()
    with pytest.raises(RuntimeError):
        cli.set_feed_override(110)
    with pytest.raises(RuntimeError):
        cli.set_spindle_override(90)

    sent_frames: list[bytes] = []
    cli._send_packet = lambda pkt: (sent_frames.append(pkt) or True)  # type: ignore[method-assign]
    assert cli.set_feed_override(125) == 125
    assert cli.set_feed_override(999) == 300
    assert cli.set_spindle_override(85) == 85
    assert cli.set_spindle_override(-10) == 10
    decoded = [dec.feed(pkt)[0] for pkt in sent_frames]
    assert [(f.ptype, f.payload) for f in decoded] == [
        (PTYPE_CTRL_MULTI, b"M220 S125"),
        (PTYPE_CTRL_MULTI, b"M220 S300"),
        (PTYPE_CTRL_MULTI, b"M223 S85"),
        (PTYPE_CTRL_MULTI, b"M223 S10"),
    ]


def test_machine_action_feed_and_spindle_overrides_demo_live_and_ws(tmp_path: Path):
    from unittest.mock import MagicMock
    from z1_monitor.app import create_app
    from z1_monitor.core.service import MonitorService

    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads")
    try:
        app = create_app(service=svc, enable_displays=False)
        client = TestClient(app)

        # Disconnected: override action -> 409; missing value for *_set -> 400
        assert client.post("/api/monitor/machine-action", json={"action": "feed_up"}).status_code == 409
        assert client.post("/api/monitor/machine-action", json={"action": "feed_set"}).status_code == 400
        assert client.post("/api/monitor/machine-action", json={"action": "spindle_set"}).status_code == 400
        assert client.post("/api/monitor/machine-action", json={"action": "speed_set"}).status_code == 400

        # --- Demo mode ---
        svc.start_demo(speed_mult=1.0)
        r = client.post("/api/monitor/machine-action", json={"action": "feed_up"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["action"] == "feed_up"
        assert body["value"] == 110
        assert body["machine"]["feed_override_pct"] == pytest.approx(110.0)

        r = client.post("/api/monitor/machine-action", json={"action": "feed_down"})
        assert r.status_code == 200
        assert r.json()["value"] == 100

        r = client.post("/api/monitor/machine-action", json={"action": "feed_set", "value": 999})
        assert r.status_code == 200
        assert r.json()["value"] == 300
        assert r.json()["machine"]["feed_override_pct"] == pytest.approx(300.0)

        r = client.post("/api/monitor/machine-action", json={"action": "feed_reset"})
        assert r.status_code == 200
        assert r.json()["value"] == 100
        assert r.json()["machine"]["feed_override_pct"] == pytest.approx(100.0)

        r = client.post("/api/monitor/machine-action", json={"action": "spindle_up"})
        assert r.status_code == 200
        assert r.json()["value"] == 110
        assert r.json()["machine"]["spindle_override_pct"] == pytest.approx(110.0)

        r = client.post("/api/monitor/machine-action", json={"action": "spindle_down"})
        assert r.status_code == 200
        assert r.json()["value"] == 100

        r = client.post("/api/monitor/machine-action", json={"action": "spindle_set", "value": 5})
        assert r.status_code == 200
        assert r.json()["value"] == 10
        assert r.json()["machine"]["spindle_override_pct"] == pytest.approx(10.0)

        r = client.post("/api/monitor/machine-action", json={"action": "spindle_reset"})
        assert r.status_code == 200
        assert r.json()["value"] == 100

        # speed_* aliases
        assert client.post("/api/monitor/machine-action", json={"action": "speed_up"}).json()["value"] == 110
        assert client.post("/api/monitor/machine-action", json={"action": "speed_down"}).json()["value"] == 100
        assert client.post("/api/monitor/machine-action", json={"action": "speed_set", "value": 140}).json()["value"] == 140
        assert client.post("/api/monitor/machine-action", json={"action": "speed_reset"}).json()["value"] == 100

        # WebSocket override action with value
        with client.websocket_connect("/api/monitor/ws") as ws:
            _ = ws.receive_json()

            def _recv_until(pred, max_frames: int = 8):
                last_msg = None
                for _ in range(max_frames):
                    last_msg = ws.receive_json()
                    if pred(last_msg):
                        return last_msg
                return last_msg

            ws.send_json({"action": "feed_set", "value": 130})
            sm = _recv_until(lambda m: m.get("ov") == 130)
            assert sm is not None and sm["ov"] == 130
            ws.send_json({"action": "spindle_up"})
            sm2 = _recv_until(lambda m: m.get("sov") == 110)
            assert sm2 is not None and sm2["sov"] == 110

        svc.stop_demo()

        # --- Mock Live Z1Client mode ---
        mock_tcp = MagicMock()
        mock_tcp.connected = True
        mock_tcp.host = "192.168.1.50"
        mock_tcp.port = 2222
        mock_tcp.last_error = None
        mock_tcp.last_frame_rx_mono = None
        mock_tcp.tracker.in_sd_backoff.return_value = False
        mock_tcp.set_feed_override.side_effect = lambda pct: max(10, min(300, int(pct)))
        mock_tcp.set_spindle_override.side_effect = lambda pct: max(10, min(300, int(pct)))
        orig_tcp = svc.tcp_client
        try:
            svc.tcp_client = mock_tcp
            svc._live_mode = True
            svc._live_telem.state = "Run"
            svc._live_telem.feed_override_pct = 100.0
            svc._live_telem.spindle_override_pct = 100.0

            svc._notify_evt.clear()
            r = client.post("/api/monitor/machine-action", json={"action": "feed_up"})
            assert r.status_code == 200
            assert r.json()["value"] == 110
            mock_tcp.set_feed_override.assert_called_with(110)
            assert svc._live_telem.feed_override_pct == pytest.approx(110.0)
            assert r.json()["machine"]["feed_override_pct"] == pytest.approx(110.0)

            r = client.post("/api/monitor/machine-action", json={"action": "feed_down"})
            assert r.status_code == 200
            assert r.json()["value"] == 100
            mock_tcp.set_feed_override.assert_called_with(100)

            r = client.post("/api/monitor/machine-action", json={"action": "feed_set", "value": 150})
            assert r.status_code == 200
            assert r.json()["value"] == 150
            mock_tcp.set_feed_override.assert_called_with(150)

            r = client.post("/api/monitor/machine-action", json={"action": "feed_reset"})
            assert r.status_code == 200
            assert r.json()["value"] == 100
            mock_tcp.set_feed_override.assert_called_with(100)

            r = client.post("/api/monitor/machine-action", json={"action": "spindle_up"})
            assert r.status_code == 200
            assert r.json()["value"] == 110
            mock_tcp.set_spindle_override.assert_called_with(110)
            assert svc._live_telem.spindle_override_pct == pytest.approx(110.0)

            r = client.post("/api/monitor/machine-action", json={"action": "spindle_down"})
            assert r.status_code == 200
            assert r.json()["value"] == 100
            mock_tcp.set_spindle_override.assert_called_with(100)

            r = client.post("/api/monitor/machine-action", json={"action": "spindle_set", "value": 80})
            assert r.status_code == 200
            assert r.json()["value"] == 80
            mock_tcp.set_spindle_override.assert_called_with(80)

            r = client.post("/api/monitor/machine-action", json={"action": "spindle_reset"})
            assert r.status_code == 200
            assert r.json()["value"] == 100
            mock_tcp.set_spindle_override.assert_called_with(100)
        finally:
            svc._live_mode = False
            svc.tcp_client = orig_tcp
    finally:
        svc.shutdown()


def test_jog_goto_protocol_and_safety_guard(tmp_path):
    """Verify Smoothieware G91/G90 jog/goto framing, summary `fmm`, and strict Idle-only safety guard."""
    from unittest.mock import MagicMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from z1_monitor.router import create_monitor_router
    from z1_monitor.core.service import MonitorService
    from z1_monitor.protocol import (
        build_ctrl_multi_frame,
        build_goto_frames,
        build_jog_frames,
    )

    jog_frames = build_jog_frames(dx=1.5, dy=-0.25, dz=None, feed=600.0)
    assert jog_frames == (
        build_ctrl_multi_frame(b"G91"),
        build_ctrl_multi_frame(b"G0 X1.5 Y-0.25 F600"),
        build_ctrl_multi_frame(b"G90"),
    )
    # Ensure NO trailing \r or \n on any 0xA2 command payload
    for f in jog_frames:
        assert b"\r" not in f[5:-4] and b"\n" not in f[5:-4]

    with pytest.raises(ValueError):
        build_jog_frames(dx=75.0, feed=600.0)  # Exceeds 50 mm single-step safety cap

    goto_frames = build_goto_frames(x=12.5, y=None, z=-2.0, feed=300.0)
    assert goto_frames == (
        build_ctrl_multi_frame(b"G90"),
        build_ctrl_multi_frame(b"G0 X12.5 Z-2 F300"),
    )

    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "jog_uploads")
    try:
        app = FastAPI()
        app.include_router(create_monitor_router(svc))
        client = TestClient(app)

        mock_tcp = MagicMock()
        mock_tcp.connected = True
        mock_tcp.host = "192.168.1.50"
        mock_tcp.port = 2222
        mock_tcp.last_error = None
        mock_tcp.last_frame_rx_mono = None
        mock_tcp.tracker.in_sd_backoff.return_value = False
        orig_tcp = svc.tcp_client
        try:
            svc.tcp_client = mock_tcp
            svc._live_mode = True
            svc._live_telem.state = "Run"
            svc._live_telem.feed_cur = 842.6
            svc._live_telem.rpm = 18000.0

            # Compact summary exposes actual live feed (mm/min) as `fmm`
            summary = client.get("/api/monitor/summary").json()
            assert summary["fmm"] == 843
            assert summary["rpm"] == 18000

            # Safety guard: jog and goto MUST be rejected (HTTP 409) when CNC is not Idle
            r_run_jog = client.post("/api/monitor/machine-action", json={"action": "jog", "dx": 1.0, "feed": 600})
            assert r_run_jog.status_code == 409
            mock_tcp.send_jog.assert_not_called()

            r_run_goto = client.post("/api/monitor/machine-action", json={"action": "goto", "x": 10.0, "feed": 600})
            assert r_run_goto.status_code == 409
            mock_tcp.send_goto.assert_not_called()

            # When Idle, jog and goto succeed and call send_jog / send_goto
            svc._live_telem.state = "Idle"
            svc._live_telem.rpm = 0.0
            assert client.get("/api/monitor/summary").json()["jog_ok"] is True

            r_idle_jog = client.post(
                "/api/monitor/machine-action",
                json={"action": "jog", "dx": -2.5, "dy": 0.5, "feed": 600},
            )
            assert r_idle_jog.status_code == 200
            mock_tcp.send_jog.assert_called_once_with(dx=-2.5, dy=0.5, dz=None, feed=600.0)

            # While Z1 briefly reports Run during our own manual jog (no active job, rpm=0),
            # consecutive jog pulses MUST NOT self-lockout!
            svc._live_telem.state = "Run"
            assert client.get("/api/monitor/summary").json()["jog_ok"] is True
            r_cont_jog = client.post(
                "/api/monitor/machine-action",
                json={"action": "jog", "dx": -1.0, "feed": 600},
            )
            assert r_cont_jog.status_code == 200

            # If a real job/spindle starts, jog_ok immediately flips False and blocks with 409
            svc._live_telem.rpm = 12000.0
            assert client.get("/api/monitor/summary").json()["jog_ok"] is False
            r_busy_jog = client.post(
                "/api/monitor/machine-action",
                json={"action": "jog", "dx": -1.0, "feed": 600},
            )
            assert r_busy_jog.status_code == 409

            # When paused in Hold or Pause with spindle stopped (even with an active SD job loaded!),
            # jogging MUST be allowed so the tool can be moved out of the way to access the workpiece.
            svc._live_sd_filename = "coin_obverse.nc"
            svc._live_telem.has_p_field = True
            svc._live_telem.played_lines = 450
            svc._live_telem.file_pct = 25.0
            for paused_st in ("Hold", "Pause"):
                svc._live_telem.state = paused_st
                svc._live_telem.rpm = 0.0
                assert client.get("/api/monitor/summary").json()["jog_ok"] is True
                mock_tcp.send_jog.reset_mock()
                r_hold_jog = client.post(
                    "/api/monitor/machine-action",
                    json={"action": "jog", "dz": 15.0, "feed": 600},
                )
                assert r_hold_jog.status_code == 200
                mock_tcp.send_jog.assert_called_once_with(dx=None, dy=None, dz=15.0, feed=600.0)
                # Still blocked if spindle is spinning (>= 10 RPM)!
                svc._live_telem.rpm = 5000.0
                assert client.get("/api/monitor/summary").json()["jog_ok"] is False
                assert (
                    client.post(
                        "/api/monitor/machine-action",
                        json={"action": "jog", "dz": 5.0, "feed": 600},
                    ).status_code
                    == 409
                )

            # Clear paused job flags before Idle goto test
            svc._live_sd_filename = None
            svc._live_telem.has_p_field = False
            svc._live_telem.played_lines = 0
            svc._live_telem.file_pct = 0.0
            svc._live_telem.state = "Idle"
            svc._live_telem.rpm = 0.0
            r_idle_goto = client.post(
                "/api/monitor/machine-action",
                json={"action": "goto", "z": 5.0, "feed": 300},
            )
            assert r_idle_goto.status_code == 200
            mock_tcp.send_goto.assert_called_once_with(x=None, y=None, z=5.0, feed=300.0)

            # Unlock ($X) works even when machine is in Alarm state
            svc._live_telem.state = "Alarm"
            mock_tcp.send_realtime_control.return_value = True
            r_unlock = client.post("/api/monitor/machine-action", json={"action": "unlock"})
            assert r_unlock.status_code == 200
            mock_tcp.send_realtime_control.assert_called_with("unlock")
        finally:
            svc._live_mode = False
            svc.tcp_client = orig_tcp
    finally:
        svc.shutdown()


def test_z1_job_upload_start_and_tool_change_protocol_builders():
    """Verify Z1 auto-blow, buffered M495 (O+F), play, M490.2, MD5 parsing, and blowing_mode telemetry."""
    import pytest

    from z1_monitor.core.protocol import (
        FRAME_CONFIRM_TOOL_CHANGE_CMD,
        FrameStreamDecoder,
        PTYPE_CTRL_MULTI,
        build_auto_blow_frame,
        build_buffer_zprobe_frame,
        build_play_frame,
        encode_sd_path_for_console,
        parse_md5sum_output,
        parse_status_payload,
    )

    def _decode_one(raw: bytes) -> tuple[int, bytes]:
        dec = FrameStreamDecoder()
        frames = dec.feed(raw)
        assert len(frames) == 1
        return frames[0].ptype, frames[0].payload

    # Auto-blow frames (0xA2, NO trailing newline)
    assert _decode_one(build_auto_blow_frame(True)) == (PTYPE_CTRL_MULTI, b"M331.1")
    assert _decode_one(build_auto_blow_frame(True, 75)) == (PTYPE_CTRL_MULTI, b"M331.1 S75")
    assert _decode_one(build_auto_blow_frame(True, 0)) == (PTYPE_CTRL_MULTI, b"M331.1 S0")
    assert _decode_one(build_auto_blow_frame(False)) == (PTYPE_CTRL_MULTI, b"M332.1")
    with pytest.raises(ValueError):
        build_auto_blow_frame(True, 101)
    with pytest.raises(ValueError):
        build_auto_blow_frame(True, -1)

    # Buffered M495 ALWAYS includes BOTH O and F (even at 0,0) to prevent 4th-axis zprobe_abs!
    assert _decode_one(build_buffer_zprobe_frame(0.0, 0.0, 0.0, 0.0)) == (
        PTYPE_CTRL_MULTI,
        b"buffer M495 X0Y0O0F0",
    )
    assert _decode_one(build_buffer_zprobe_frame(-12.5, 8.25, 5.0, -3.5)) == (
        PTYPE_CTRL_MULTI,
        b"buffer M495 X-12.5Y8.25O5F-3.5",
    )

    # Space -> \x01 encoding for console SD paths
    assert encode_sd_path_for_console("/sd/gcodes/coin obverse.nc") == "/sd/gcodes/coin\x01obverse.nc"
    assert _decode_one(build_play_frame("/sd/gcodes/coin obverse.nc")) == (
        PTYPE_CTRL_MULTI,
        b"play /sd/gcodes/coin\x01obverse.nc",
    )
    assert _decode_one(FRAME_CONFIRM_TOOL_CHANGE_CMD) == (PTYPE_CTRL_MULTI, b"M490.2")

    # MD5 parser accepts real 32-hex digests and rejects stock placeholder & all-zero
    valid_md5 = "0123456789abcdef0123456789abcdef"
    assert parse_md5sum_output(f"{valid_md5} /sd/gcodes/coin.nc\r\n") == valid_md5
    assert parse_md5sum_output("default_md5_hash_value_32_bytes_ /sd/gcodes/coin.nc\n") is None
    assert parse_md5sum_output("00000000000000000000000000000000 /sd/gcodes/coin.nc\n") is None
    assert parse_md5sum_output("File not found: /sd/gcodes/coin.nc\r\n") is None

    # Status telemetry parses blowing_mode at S: index 6
    t_off = parse_status_payload("<Idle|WPos:0,0,0|S:0.0,0.0,100.0,0,28.5,30.0,0,0,0,0|T:1,0.0>")
    assert t_off is not None and t_off.blowing_mode is False
    t_on = parse_status_payload("<Run|WPos:1,2,3|S:12000.0,12000.0,100.0,0,34.0,31.0,1,0,0,0|T:1,0.0>")
    assert t_on is not None and t_on.blowing_mode is True


def test_z1_direct_job_api_and_tool_change_confirm_end_to_end(tmp_path):
    """
    End-to-end loopback TCP :2222 integration test for:
      - GET /api/z1/status
      - POST /api/z1/jobs (MD5 check, 0xB0-0xB6 framed upload + retry, MD5 skip,
        M331.1/M332.1 + buffer M495 X..Y..O..F.. + play sequence, multipart & JSON,
        Idle safety guard, ALARM/ERROR handling)
      - POST /api/z1/tool-change/confirm (M490.2 + 409 guard when not waiting)
    """
    import hashlib
    import socket
    import struct
    import threading
    import time

    from fastapi.testclient import TestClient

    from z1_monitor.app import create_app
    from z1_monitor.core.protocol import (
        FILE_BLOCK_BYTES,
        FrameStreamDecoder,
        PTYPE_CTRL_MULTI,
        PTYPE_CTRL_SINGLE,
        PTYPE_FILE_CAN,
        PTYPE_FILE_DATA,
        PTYPE_FILE_END,
        PTYPE_FILE_MD5,
        PTYPE_FILE_RETRY,
        PTYPE_FILE_START,
        PTYPE_FILE_VIEW,
        PTYPE_LOAD_FINISH,
        PTYPE_LOAD_INFO,
        PTYPE_NORMAL_INFO,
        PTYPE_STATUS_RES,
        build_frame,
    )
    from z1_monitor.core.service import MonitorService

    # Multi-block (~18 KB) unmodified .nc payload with spaces in filename
    nc_body = (
        "; CoinCAM obverse relief\n"
        "G21\nG90\nT1 M6\nM3 S12000\n"
        + "".join(f"G1 X{i * 0.1:.3f} Y{i * 0.05:.3f} Z-0.250 F400\n" for i in range(600))
        + "M5\nM30\n"
    ).encode("utf-8")
    assert len(nc_body) > FILE_BLOCK_BYTES * 2

    sd_files: dict[str, bytes] = {}
    commands_log: list[str] = []
    mock_state = {
        "state": "Idle",
        "blowing_mode": 0,
        "fail_next_buffer_alarm": False,
        "force_retry_once": True,
    }
    stop_evt = threading.Event()

    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv_sock.bind(("127.0.0.1", 0))
    srv_port = srv_sock.getsockname()[1]
    srv_sock.listen(2)
    srv_sock.settimeout(0.2)

    def _status_frame() -> bytes:
        st = mock_state["state"]
        blow = mock_state["blowing_mode"]
        payload = f"<{st}|MPos:-100.0,-100.0,-20.0|WPos:0.0,0.0,0.0|F:0,0,100|S:0,0,100,0,28.0,29.0,{blow},0,0,0|T:1,0.0>"
        return build_frame(PTYPE_STATUS_RES, payload.encode("utf-8"))

    def _server_loop() -> None:
        while not stop_evt.is_set():
            try:
                conn, _ = srv_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.2)
            dec = FrameStreamDecoder()
            upload_path: str | None = None
            upload_buf = bytearray()
            upload_blocks = 0
            upload_next_seq = 0
            retried_block_2 = False
            try:
                conn.sendall(_status_frame())
                while not stop_evt.is_set():
                    try:
                        chunk = conn.recv(16384)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    for frm in dec.feed(chunk):
                        if frm.ptype == PTYPE_CTRL_SINGLE and frm.payload == b"?":
                            conn.sendall(_status_frame())
                        elif frm.ptype == PTYPE_CTRL_MULTI:
                            cmd = frm.payload.decode("utf-8", errors="replace")
                            commands_log.append(cmd)
                            if cmd.startswith("md5sum "):
                                parts = cmd.split(" ")
                                path_dec = parts[1].replace("\x01", " ")
                                if path_dec in sd_files:
                                    digest = hashlib.md5(sd_files[path_dec]).hexdigest().lower()
                                    conn.sendall(build_frame(PTYPE_LOAD_INFO, f"{digest} {parts[1]}\r\n".encode("utf-8")))
                                    conn.sendall(build_frame(PTYPE_LOAD_FINISH, b""))
                                else:
                                    conn.sendall(
                                        build_frame(PTYPE_NORMAL_INFO, f"File not found: {path_dec}\r\n".encode("utf-8"))
                                    )
                            elif cmd.startswith("M331.1"):
                                mock_state["blowing_mode"] = 1
                                conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"ok\r\n"))
                            elif cmd == "M332.1":
                                mock_state["blowing_mode"] = 0
                                conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"ok\r\n"))
                            elif cmd.startswith("buffer "):
                                if mock_state["fail_next_buffer_alarm"]:
                                    mock_state["fail_next_buffer_alarm"] = False
                                    conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"ALARM: Probe not triggered\r\n"))
                                else:
                                    arg = cmd[len("buffer ") :]
                                    conn.sendall(
                                        build_frame(PTYPE_NORMAL_INFO, f"Command buffered: {arg}\r\n".encode("utf-8"))
                                    )
                            elif cmd.startswith("play "):
                                play_path = cmd[len("play ") :].replace("\x01", " ")
                                if play_path in sd_files:
                                    sz = len(sd_files[play_path])
                                    conn.sendall(
                                        build_frame(
                                            PTYPE_NORMAL_INFO,
                                            f"File opened:{play_path} Size:{sz}\r\n".encode("utf-8"),
                                        )
                                    )
                                else:
                                    conn.sendall(
                                        build_frame(PTYPE_NORMAL_INFO, f"File not found: {play_path}\r\n".encode("utf-8"))
                                    )
                            elif cmd == "M490.2":
                                mock_state["state"] = "Run"
                                conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"ok\r\n"))
                            else:
                                conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"ok\r\n"))
                        elif frm.ptype == PTYPE_FILE_START:
                            txt = frm.payload.decode("utf-8", errors="replace").strip()
                            commands_log.append(f"FILE_START:{txt}")
                            if txt.startswith("upload "):
                                upload_path = txt[len("upload ") :].replace("\x01", " ")
                                upload_buf = bytearray()
                                upload_blocks = 0
                                upload_next_seq = 0
                            elif txt.startswith("download "):
                                dl_path = txt[len("download ") :].replace("\x01", " ")
                                if dl_path in sd_files:
                                    digest = hashlib.md5(sd_files[dl_path]).hexdigest().lower()
                                    conn.sendall(build_frame(PTYPE_FILE_MD5, digest.encode("ascii")))
                                else:
                                    conn.sendall(
                                        build_frame(
                                            PTYPE_FILE_CAN,
                                            f"Error: failed to open file [{dl_path}]!\r\n".encode("utf-8"),
                                        )
                                    )
                        elif frm.ptype == PTYPE_FILE_MD5 and upload_path is not None:
                            # Ask client for file geometry (0xB2)
                            conn.sendall(build_frame(PTYPE_FILE_VIEW, b""))
                        elif frm.ptype == PTYPE_FILE_VIEW and upload_path is not None:
                            upload_blocks, _blk_sz = struct.unpack(">IH", frm.payload[:6])
                            if upload_blocks == 0:
                                sd_files[upload_path] = b""
                                upload_path = None
                                conn.sendall(build_frame(PTYPE_FILE_END, b""))
                            else:
                                upload_next_seq = 1
                                conn.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", 1)))
                        elif frm.ptype == PTYPE_FILE_DATA and upload_path is not None:
                            (seq,) = struct.unpack(">I", frm.payload[:4])
                            if seq == 2 and mock_state["force_retry_once"] and not retried_block_2:
                                retried_block_2 = True
                                mock_state["force_retry_once"] = False
                                conn.sendall(build_frame(PTYPE_FILE_RETRY, b""))
                                continue
                            if seq == upload_next_seq:
                                upload_buf.extend(frm.payload[4:])
                                if upload_next_seq >= upload_blocks:
                                    sd_files[upload_path] = bytes(upload_buf)
                                    upload_path = None
                                    conn.sendall(build_frame(PTYPE_FILE_END, b""))
                                else:
                                    upload_next_seq += 1
                                    conn.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", upload_next_seq)))
                        elif frm.ptype == PTYPE_FILE_CAN:
                            upload_path = None
                            conn.sendall(build_frame(PTYPE_FILE_CAN, b"Info: canceled by remote!\r\n"))
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    srv_thread = threading.Thread(target=_server_loop, daemon=True)
    srv_thread.start()

    svc = MonitorService(start_discovery=False)
    app = create_app(service=svc, enable_displays=False)
    try:
        with TestClient(app) as client:
            # 1. Disconnected guard
            r_disc = client.get("/api/z1/status")
            assert r_disc.status_code == 200
            assert r_disc.json() == {
                "connected": False,
                "state": "Disconnected",
                "tool_waiting": False,
                "auto_blow": False,
                "current_file": None,
            }
            r_disc_job = client.post(
                "/api/z1/jobs",
                json={"filename": "coin.nc", "content": "G0 X0\n"},
            )
            assert r_disc_job.status_code == 409
            assert client.post("/api/z1/tool-change/confirm").status_code == 409

            # Connect to mock Z1
            svc.connect("127.0.0.1", srv_port, auto_reconnect=False)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not svc.tcp_client.connected:
                time.sleep(0.02)
            assert svc.tcp_client.connected is True

            r_idle = client.get("/api/z1/status")
            assert r_idle.status_code == 200
            assert r_idle.json()["connected"] is True
            assert r_idle.json()["state"] == "Idle"
            assert r_idle.json()["tool_waiting"] is False
            assert r_idle.json()["auto_blow"] is False

            # 2. Multipart upload + start (file not on SD -> uploaded=True, retry exercised, byte-exact unmodified)
            commands_log.clear()
            r_sub = client.post(
                "/api/z1/jobs",
                files={"file": ("coin obverse.nc", nc_body, "text/plain")},
                data={
                    "auto_z_probe": "true",
                    "xmin": "10.0",
                    "ymin": "-5.0",
                    "z_probe_offset_x": "2.5",
                    "z_probe_offset_y": "3.0",
                    "auto_blow": "true",
                    "auto_blow_power": "80",
                    "start": "true",
                },
            )
            assert r_sub.status_code == 200, r_sub.text
            body_sub = r_sub.json()
            assert body_sub == {
                "ok": True,
                "remote_path": "/sd/gcodes/coin obverse.nc",
                "filename": "coin obverse.nc",
                "uploaded": True,
                "skipped_md5": False,
                "started": True,
            }
            # Exact unmodified bytes stored on mock Z1 SD!
            assert sd_files["/sd/gcodes/coin obverse.nc"] == nc_body
            # Exact ordered command sequence!
            assert commands_log == [
                "FILE_START:download /sd/gcodes/coin\x01obverse.nc",
                "FILE_START:upload /sd/gcodes/coin\x01obverse.nc",
                "M331.1 S80",
                "buffer M495 X10Y-5O2.5F3",
                "play /sd/gcodes/coin\x01obverse.nc",
            ]

            # 3. Resubmit same file via JSON file_path -> MD5 matches -> uploaded=False!
            local_nc = tmp_path / "coin obverse.nc"
            local_nc.write_bytes(nc_body)
            commands_log.clear()
            r_skip = client.post(
                "/api/z1/jobs",
                json={
                    "file_path": str(local_nc),
                    "auto_z_probe": False,
                    "auto_blow": False,
                    "start": True,
                },
            )
            assert r_skip.status_code == 200, r_skip.text
            assert r_skip.json() == {
                "ok": True,
                "remote_path": "/sd/gcodes/coin obverse.nc",
                "filename": "coin obverse.nc",
                "uploaded": False,
                "skipped_md5": True,
                "started": True,
            }
            assert commands_log == [
                "FILE_START:download /sd/gcodes/coin\x01obverse.nc",
                "M332.1",
                "play /sd/gcodes/coin\x01obverse.nc",
            ]

            # 4. start=False uploads only without sending M331/buffer/play
            commands_log.clear()
            r_up_only = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "reverse.nc",
                    "content": "G21\nG0 Z5\nM30\n",
                    "start": False,
                },
            )
            assert r_up_only.status_code == 200
            assert r_up_only.json() == {
                "ok": True,
                "remote_path": "/sd/gcodes/reverse.nc",
                "filename": "reverse.nc",
                "uploaded": True,
                "skipped_md5": False,
                "started": False,
            }
            assert commands_log == [
                "FILE_START:download /sd/gcodes/reverse.nc",
                "FILE_START:upload /sd/gcodes/reverse.nc",
            ]

            # 5. ALARM response during `buffer M495` aborts before `play` and returns 409!
            commands_log.clear()
            mock_state["fail_next_buffer_alarm"] = True
            r_alarm = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "reverse.nc",
                    "content": "G21\nG0 Z5\nM30\n",
                    "auto_z_probe": True,
                    "auto_blow": True,
                    "start": True,
                },
            )
            assert r_alarm.status_code == 409
            assert "ALARM:" in r_alarm.json()["detail"]
            assert not any(c.startswith("play ") for c in commands_log)

            # 6. Safety guard: reject job when machine is Run / Alarm / Hold
            svc._live_telem.state = "Run"
            commands_log.clear()
            r_busy = client.post(
                "/api/z1/jobs",
                json={"filename": "reverse.nc", "content": "G0 X0\n"},
            )
            assert r_busy.status_code == 409
            assert commands_log == []

            # 7. Tool-change confirm: 409 when not Tool, 200 + M490.2 when Tool!
            assert client.post("/api/z1/tool-change/confirm").status_code == 409

            svc._live_telem.state = "Tool"
            svc._live_telem.blowing_mode = True
            r_tc_st = client.get("/api/z1/status").json()
            assert r_tc_st["tool_waiting"] is True
            assert r_tc_st["auto_blow"] is True

            commands_log.clear()
            r_tc_ok = client.post("/api/z1/tool-change/confirm")
            assert r_tc_ok.status_code == 200, r_tc_ok.text
            assert r_tc_ok.json()["ok"] is True
            assert r_tc_ok.json()["confirmed"] is True
            assert commands_log == ["M490.2"]

            # Also verify /api/monitor/machine-action confirm_tool_change
            svc._live_telem.state = "Tool"
            commands_log.clear()
            r_act_tc = client.post("/api/monitor/machine-action", json={"action": "confirm_tool_change"})
            assert r_act_tc.status_code == 200
            assert commands_log == ["M490.2"]
    finally:
        stop_evt.set()
        svc.shutdown()
        try:
            srv_sock.close()
        except OSError:
            pass
        srv_thread.join(timeout=2.0)


def test_standalone_static_engine_and_relative_routes():
    """
    Verify:
      1. FastAPI serves relative static assets (/monitor.css, /monitor.js, /z1_standalone.js,
         /vendor/esptool-js.js) with no-store headers so static/monitor.html works identically on
         both FastAPI /monitor and GitHub Pages.
      2. static/z1_standalone.js MD5, CRC16-XMODEM, binary framing, M331.1/M495(O+F)/play,
         blowing_mode telemetry, .NC timeline parsing, and offline Demo simulator all work
         100% client-side in Node with zero server dependencies.
      3. Open-source MIT LICENSE, THIRD_PARTY_LICENSES.md, and GitHub Pages workflow exist.
    """
    import json
    from pathlib import Path
    import subprocess

    from fastapi.testclient import TestClient

    from z1_monitor.app import create_app
    from z1_monitor.core.service import MonitorService

    repo_root = Path(__file__).resolve().parent.parent
    assert (repo_root / "LICENSE").is_file()
    lic_txt = (repo_root / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in lic_txt and "ChanSmith + Antigravity" in lic_txt
    assert (repo_root / "THIRD_PARTY_LICENSES.md").is_file()
    assert (repo_root / ".github" / "workflows" / "pages.yml").is_file()

    svc = MonitorService(start_discovery=False)
    app = create_app(service=svc, enable_displays=False)
    try:
        with TestClient(app) as client:
            for path in ("/monitor.css", "/monitor.js", "/z1_standalone.js", "/vendor/esptool-js.js"):
                r = client.get(path)
                assert r.status_code == 200, f"{path} failed: {r.status_code}"
                assert "no-store" in (r.headers.get("cache-control") or "")
    finally:
        svc.shutdown()

    node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const crypto = require("crypto");

const src = fs.readFileSync("static/z1_standalone.js", "utf8");
const ctx = vm.createContext({
  console,
  TextEncoder,
  TextDecoder,
  Uint8Array,
  Uint16Array,
  Uint32Array,
  Float64Array,
  DataView,
  performance: { now: () => Date.now() },
  setTimeout,
  clearTimeout,
  setInterval,
  clearInterval,
});
ctx.globalThis = ctx;
vm.runInContext(src, ctx, { filename: "z1_standalone.js" });

const Z = ctx.Z1Standalone;
assert(Z, "Z1Standalone exported");

// 1. RFC 1321 MD5 parity with Node crypto
for (const sample of ["", "abc", "Makera Z1 CNC 12345\nG0 X10 Y20\n"]) {
  const expected = crypto.createHash("md5").update(sample).digest("hex");
  assert.strictEqual(Z.md5Hex(sample), expected);
}

// 2. Binary frame encode/decode round-trip + M331.1 / buffer M495 (O+F) / play
const dec = new Z.FrameStreamDecoder();
const fBlow = Z.buildAutoBlowFrame(true, 75);
const fProbe = Z.buildBufferZprobeFrame(10, -5, 2.5, 3);
const fPlay = Z.buildPlayFrame("/sd/gcodes/coin obverse.nc");
const combined = new Uint8Array(fBlow.length + fProbe.length + fPlay.length);
combined.set(fBlow, 0);
combined.set(fProbe, fBlow.length);
combined.set(fPlay, fBlow.length + fProbe.length);
const decoded = dec.feed(combined);
assert.strictEqual(decoded.length, 3);
assert.strictEqual(Buffer.from(decoded[0].payload).toString("utf8"), "M331.1 S75");
assert.strictEqual(Buffer.from(decoded[1].payload).toString("utf8"), "buffer M495 X10Y-5O2.5F3");
assert.strictEqual(Buffer.from(decoded[2].payload).toString("utf8"), "play /sd/gcodes/coin\x01obverse.nc");

// 3. Status blowing_mode + MD5 placeholder rejection
const stOn = Z.parseStatusPayload("<Tool|WPos:1,2,3|S:0,0,100,0,30,30,1,0,0,0|T:1,0,2>");
assert.strictEqual(stOn.state, "Tool");
assert.strictEqual(stOn.blowing_mode, true);
assert.strictEqual(Z.parseMd5sumOutput("default_md5_hash_value_32_bytes_ /sd/gcodes/a.nc\n"), null);
assert.strictEqual(
  Z.parseMd5sumOutput("0123456789abcdef0123456789abcdef /sd/gcodes/a.nc\n"),
  "0123456789abcdef0123456789abcdef"
);
assert.strictEqual(
  Z.parseMd5sumOutput("b66caa6121c39f971ff5d97b5158b57e/sd/gcodes/goto-pack-pos-z1.nc\r\n"),
  "b66caa6121c39f971ff5d97b5158b57e"
);

// 4. StandaloneMonitorBackend offline Demo + .NC timeline + confirm_tool_change
const backend = new Z.StandaloneMonitorBackend();
backend.demoAction("start");
let s = backend.getStatus();
assert.strictEqual(s.connection.mode, "demo");
assert.strictEqual(s.job.loaded, true);
assert(s.segments.length >= 3, "demo job has multiple operations");

backend.demoAction("jump_next_tool");
s = backend.getStatus();
assert.strictEqual(s.machine.state, "Tool");
assert.strictEqual(s.next_tool_change.waiting_now, true);

backend.machineAction({ action: "confirm_tool_change" });
s = backend.getStatus();
assert.strictEqual(s.machine.state, "Run");

// 5. Standalone USB canManualJog allows Hold/Pause with active job when spindle stopped, blocks if rpm >= 10
const usbCli = new Z.Z1WebSerialClient();
usbCli.connected = true;
usbCli.sdFilename = "coin.nc";
usbCli.telem.has_p_field = true;
usbCli.telem.played_lines = 100;
usbCli.telem.file_pct = 20;
usbCli.telem.state = "Hold";
usbCli.telem.rpm = 0;
assert.strictEqual(usbCli.canManualJog(), true);
usbCli.telem.state = "Pause";
assert.strictEqual(usbCli.canManualJog(), true);
usbCli.telem.rpm = 5000;
assert.strictEqual(usbCli.canManualJog(), false);
console.log(JSON.stringify({ ok: true, segments: s.segments.length }));
"""
    proc = subprocess.run(
        ["node", "-e", node_script],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"Node standalone engine test failed:\n{proc.stderr}\n{proc.stdout}"
    parsed_out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert parsed_out["ok"] is True


def test_z1_async_upload_progress_cancel_and_bidirectional_displays():
    """
    End-to-end verification of:
      1. `parse_md5sum_output()` on real Makera Z1 space-less `<32-hex>/sd/...` replies.
      2. `POST /api/z1/jobs?async=1` (202 Accepted) + `GET /api/z1/jobs/{job_id}` polling
         + live bidirectional `sd_transfer` in `/api/monitor/status` and `/api/monitor/summary`.
      3. Concurrent upload busy guard (`409 Conflict`).
      4. Mid-upload cancellation via `POST /api/z1/jobs/{job_id}/cancel` (sends `0xB5`,
         transitions to `cancelled`, never runs `play`, clears `sd_transfer.active`).
      5. Server-rendered E-Ink (`xteink_eink.py`) & CrossPoint (`crosspoint.py`) rendering
         for active upload and download transfers.
    """
    import hashlib
    import socket
    import struct
    import threading
    import time

    from fastapi.testclient import TestClient

    from z1_monitor.app import create_app
    from z1_monitor.core.models import MonitorStatus, SdTransferProgress
    from z1_monitor.core.protocol import (
        FILE_BLOCK_BYTES,
        FrameStreamDecoder,
        PTYPE_CTRL_MULTI,
        PTYPE_CTRL_SINGLE,
        PTYPE_FILE_CAN,
        PTYPE_FILE_DATA,
        PTYPE_FILE_END,
        PTYPE_FILE_MD5,
        PTYPE_FILE_START,
        PTYPE_FILE_VIEW,
        PTYPE_NORMAL_INFO,
        PTYPE_STATUS_RES,
        build_frame,
        parse_md5sum_output,
    )
    from z1_monitor.core.service import MonitorService
    from z1_monitor.displays.crosspoint import _build_crosspoint_catalog, _build_crosspoint_detail_html
    from z1_monitor.displays.xteink_eink import render_eink_canvas, render_sleep_bmp_bytes

    # 1. Real Makera Z1 space-less md5sum reply parsing
    assert (
        parse_md5sum_output("b66caa6121c39f971ff5d97b5158b57e/sd/gcodes/goto-pack-pos-z1.nc\r\n")
        == "b66caa6121c39f971ff5d97b5158b57e"
    )
    assert parse_md5sum_output("default_md5_hash_value_32_bytes_/sd/gcodes/a.nc\r\n") is None
    assert parse_md5sum_output("0" * 32 + "/sd/gcodes/a.nc\r\n") is None

    # 2. Mock Z1 TCP server with controllable pause on block 2 for deterministic polling & cancel
    sd_files: dict[str, bytes] = {}
    commands_log: list[str] = []
    cancel_frames_rx = 0
    pause_on_block_2 = threading.Event()
    reached_block_2 = threading.Event()
    release_block_2 = threading.Event()
    stop_evt = threading.Event()

    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv_sock.bind(("127.0.0.1", 0))
    srv_port = srv_sock.getsockname()[1]
    srv_sock.listen(2)
    srv_sock.settimeout(0.2)

    def _srv_loop() -> None:
        nonlocal cancel_frames_rx
        while not stop_evt.is_set():
            try:
                conn, _ = srv_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.05)
            dec = FrameStreamDecoder()
            upload_path: str | None = None
            upload_buf = bytearray()
            upload_blocks = 0
            upload_next_seq = 0
            try:
                conn.sendall(
                    build_frame(
                        PTYPE_STATUS_RES,
                        b"<Idle|MPos:-100.0,-100.0,-20.0|WPos:0.0,0.0,0.0|S:0,0,100,0,25,25,0,0,0,0|T:1,0,0>",
                    )
                )
                while not stop_evt.is_set():
                    try:
                        chunk = conn.recv(16384)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    for frm in dec.feed(chunk):
                        if frm.ptype == PTYPE_CTRL_SINGLE and frm.payload == b"?":
                            conn.sendall(
                                build_frame(
                                    PTYPE_STATUS_RES,
                                    b"<Idle|MPos:-100.0,-100.0,-20.0|WPos:0.0,0.0,0.0|S:0,0,100,0,25,25,0,0,0,0|T:1,0,0>",
                                )
                            )
                        elif frm.ptype == PTYPE_CTRL_MULTI:
                            cmd = frm.payload.decode("utf-8", errors="replace")
                            commands_log.append(cmd)
                            if cmd.startswith("buffer "):
                                arg = cmd[len("buffer ") :]
                                conn.sendall(
                                    build_frame(PTYPE_NORMAL_INFO, f"Command buffered: {arg}\r\n".encode("utf-8"))
                                )
                            elif cmd.startswith("play "):
                                conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"File opened:ok\r\n"))
                            else:
                                conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"ok\r\n"))
                        elif frm.ptype == PTYPE_FILE_START:
                            txt = frm.payload.decode("utf-8", errors="replace").strip()
                            commands_log.append(f"FILE_START:{txt}")
                            if txt.startswith("download "):
                                dl_path = txt[len("download ") :].replace("\x01", " ")
                                if dl_path in sd_files:
                                    digest = hashlib.md5(sd_files[dl_path]).hexdigest().lower()
                                    conn.sendall(build_frame(PTYPE_FILE_MD5, digest.encode("ascii")))
                                else:
                                    conn.sendall(build_frame(PTYPE_FILE_CAN, b"Error: failed to open file!\r\n"))
                            elif txt.startswith("upload "):
                                upload_path = txt[len("upload ") :].replace("\x01", " ")
                                upload_buf = bytearray()
                                upload_blocks = 0
                                upload_next_seq = 0
                        elif frm.ptype == PTYPE_FILE_MD5 and upload_path is not None:
                            conn.sendall(build_frame(PTYPE_FILE_VIEW, b""))
                        elif frm.ptype == PTYPE_FILE_VIEW and upload_path is not None:
                            upload_blocks, _ = struct.unpack(">IH", frm.payload[:6])
                            upload_next_seq = 1
                            conn.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", 1)))
                        elif frm.ptype == PTYPE_FILE_DATA and upload_path is not None:
                            (seq,) = struct.unpack(">I", frm.payload[:4])
                            if seq == upload_next_seq:
                                upload_buf.extend(frm.payload[4:])
                                if upload_next_seq >= upload_blocks:
                                    sd_files[upload_path] = bytes(upload_buf)
                                    upload_path = None
                                    conn.sendall(build_frame(PTYPE_FILE_END, b""))
                                else:
                                    upload_next_seq += 1
                                    if upload_next_seq == 2 and pause_on_block_2.is_set():
                                        reached_block_2.set()
                                        # Wait until test either releases or cancels (0xB5)
                                        wait_until = time.monotonic() + 3.0
                                        while time.monotonic() < wait_until and not release_block_2.is_set():
                                            try:
                                                c2 = conn.recv(1024)
                                                if c2:
                                                    for f2 in dec.feed(c2):
                                                        if f2.ptype == PTYPE_FILE_CAN:
                                                            cancel_frames_rx += 1
                                                            upload_path = None
                                                            conn.sendall(build_frame(PTYPE_FILE_CAN, b"Info: canceled!\r\n"))
                                                            release_block_2.set()
                                                            break
                                            except socket.timeout:
                                                pass
                                        if upload_path is None:
                                            continue
                                    conn.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", upload_next_seq)))
                        elif frm.ptype == PTYPE_FILE_CAN:
                            cancel_frames_rx += 1
                            upload_path = None
                            conn.sendall(build_frame(PTYPE_FILE_CAN, b"Info: canceled by remote!\r\n"))
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    t = threading.Thread(target=_srv_loop, daemon=True)
    t.start()

    svc = MonitorService(start_discovery=False)
    app = create_app(service=svc, enable_displays=False)
    big_nc = ("G1 X1 Y1 F500\n" * 1600).encode("utf-8")  # > 2 blocks (>16 KB)
    assert len(big_nc) > FILE_BLOCK_BYTES * 2

    try:
        with TestClient(app) as client:
            svc.connect("127.0.0.1", srv_port, auto_reconnect=False)
            dl = time.monotonic() + 3.0
            while time.monotonic() < dl and not svc.tcp_client.connected:
                time.sleep(0.02)
            assert svc.tcp_client.connected is True

            # A) Async upload paused mid-flight -> verify progress, busy 409, and Cancel!
            pause_on_block_2.set()
            r_start = client.post(
                "/api/z1/jobs?async=1",
                files={"file": ("cancel_me.nc", big_nc, "text/plain")},
                data={"start": "true", "auto_z_probe": "false", "auto_blow": "true"},
            )
            assert r_start.status_code == 202, r_start.text
            job_id = r_start.json()["job_id"]
            assert reached_block_2.wait(timeout=3.0), "upload did not reach block 2"

            # Verify live progress in /api/z1/jobs/{job_id}, /api/monitor/status, and /api/monitor/summary
            r_poll = client.get(f"/api/z1/jobs/{job_id}").json()
            assert r_poll["status"] == "uploading"
            assert r_poll["bytes_sent"] >= FILE_BLOCK_BYTES
            assert r_poll["bytes_total"] == len(big_nc)
            assert r_poll["cancelable"] is True

            st_mid = client.get("/api/monitor/status").json()
            assert st_mid["sd_transfer"]["active"] is True
            assert st_mid["sd_transfer"]["direction"] == "upload"
            assert st_mid["sd_transfer"]["cancelable"] is True
            assert st_mid["sd_transfer"]["bytes_total"] == len(big_nc)

            sum_mid = client.get("/api/monitor/summary").json()
            assert sum_mid["xfer"] is True
            assert sum_mid["xfer_dir"] == "ul"
            assert sum_mid["xfer_tot"] == len(big_nc)
            assert len(client.get("/api/monitor/summary").content) < 1200

            # Concurrent submit while busy -> 409 Conflict
            r_dup = client.post(
                "/api/z1/jobs?async=1",
                json={"filename": "other.nc", "content": "G0 X0\n"},
            )
            assert r_dup.status_code == 409

            # Cancel active upload -> sends 0xB5, never calls play
            r_can = client.post(f"/api/z1/jobs/{job_id}/cancel")
            assert r_can.status_code == 200
            assert r_can.json()["cancelling"] is True

            dl2 = time.monotonic() + 3.0
            final_can = None
            while time.monotonic() < dl2:
                final_can = client.get(f"/api/z1/jobs/{job_id}").json()
                if final_can["status"] in ("cancelled", "completed", "failed"):
                    break
                time.sleep(0.05)
            assert final_can is not None and final_can["status"] == "cancelled"
            assert final_can["cancelled"] is True
            assert cancel_frames_rx >= 1
            assert not any(c.startswith("play ") for c in commands_log)
            assert client.get("/api/monitor/status").json()["sd_transfer"]["active"] is False

            # B) Full async upload + start -> completes cleanly
            pause_on_block_2.clear()
            release_block_2.clear()
            reached_block_2.clear()
            commands_log.clear()
            r_ok = client.post(
                "/api/z1/jobs?async=1",
                files={"file": ("coin_async.nc", big_nc, "text/plain")},
                data={"start": "true", "auto_z_probe": "true", "auto_blow": "true"},
            )
            assert r_ok.status_code == 202
            jid2 = r_ok.json()["job_id"]
            dl3 = time.monotonic() + 3.0
            final_ok = None
            while time.monotonic() < dl3:
                final_ok = client.get(f"/api/z1/jobs/{jid2}").json()
                if final_ok["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.05)
            assert final_ok is not None and final_ok["status"] == "completed", final_ok
            assert final_ok["uploaded"] is True
            assert final_ok["skipped_md5"] is False
            assert final_ok["started"] is True
            assert sd_files["/sd/gcodes/coin_async.nc"] == big_nc

            # Unknown job_id -> 404
            assert client.get("/api/z1/jobs/does_not_exist").status_code == 404
    finally:
        stop_evt.set()
        release_block_2.set()
        svc.shutdown()
        try:
            srv_sock.close()
        except OSError:
            pass
        t.join(timeout=2.0)

    # 3. Verify E-Ink & CrossPoint renders handle active upload & download transfers cleanly
    for direction, stage in (("upload", "uploading"), ("download", "downloading")):
        st_obj = MonitorStatus(
            sd_transfer=SdTransferProgress(
                active=True,
                direction=direction,
                stage=stage,
                filename="coin_obverse.nc",
                done_blocks=50,
                total_blocks=100,
                bytes_downloaded=409600,
                bytes_total=819200,
                pct=50.0,
                cancelable=(direction == "upload"),
            )
        )
        for view in ("overview", "clock"):
            frame = render_eink_canvas(st_obj, view=view)
            assert frame.shape == (480, 800)
        bmp_l = render_sleep_bmp_bytes(st_obj, orient="landscape")
        bmp_p = render_sleep_bmp_bytes(st_obj, orient="portrait")
        assert bmp_l[:2] == b"BM" and bmp_p[:2] == b"BM"
        cat = _build_crosspoint_catalog(st_obj, "http://127.0.0.1:8421")
        assert any(("UPLOADING" if direction == "upload" else "SYNCING") in str(it.get("title", "")) for it in cat["items"])
        html = _build_crosspoint_detail_html(st_obj)
        assert ("SD Upload" if direction == "upload" else "SD Download") in html


def test_t0_wireless_probe_tool_change_not_mislabeled_as_first_tool():
    """
    Regression test for pre-job Auto Z-Probe (`M495`) tool change to T0 (Wireless Probe):
    When Makera Z1 enters `Tool` state with `target_tool=0` at `played_lines=0`,
    `z1-monitor` must report `T0` as `Wireless Probe` (`Auto Z-Probe`) rather than
    falling back to the first cutting tool's name (e.g. T21) from the `.nc` header.
    """
    from z1_monitor.core.protocol import Z1Telemetry
    from z1_monitor.core.service import MonitorService
    from z1_monitor.core.timeline import parse_nc_timeline

    nc = "\n".join(
        [
            ";@MKR|BEGIN",
            ";@MKR|TOOL|number=21|name=1/16\" x 3/16\" Square end mill|type=Flat End|diameter=1.5875",
            ";@MKR|TOOL|number=3|name=Diamond Drag Bit|type=Engraving|diameter=0.1",
            ";@MKR|TOOLPATH|number=1|tool_number=21|name=[T21]Face Blank Top",
            ";@MKR|TOOLPATH|number=2|tool_number=3|name=[T3]Anisotropic Engrave",
            ";@MKR|END",
            "G90 G21",
            ";@MKR|TOOLPATH_START|toolpath_number=1",
            "T21 M6",
            "S12000 M3",
            "G0 X0 Y0 Z5",
            "G1 Z-0.1 F200",
            "G1 X10 Y0 F800",
            ";@MKR|TOOLPATH_START|toolpath_number=2",
            "M5",
            "T3 M6",
            "G0 X0 Y0 Z5",
            "G1 Z-0.05 F150",
            "G1 X5 Y5 F600",
            "M05",
            "M02",
        ]
    )
    tl = parse_nc_timeline(nc, filename="snowflakes_test_1_reverse.nc")

    # 1. Machine requests T0 (Wireless Probe) before Op 1 (played_line=0, active_tool=3)
    ev_probe = tl.evaluate_progress_model(
        played_line=0,
        pct=0.0,
        state="Tool",
        active_tool=3,
        target_tool=0,
    )
    ntc = ev_probe.next_tool_change
    assert ntc.waiting_now is True
    assert ntc.next_tool_number == 0
    assert ntc.next_tool_name == "Wireless Probe"
    assert ntc.next_op_name == "Auto Z-Probe"
    assert ntc.at_line is None
    assert ntc.remaining_tool_changes >= 2

    # 2. While T0 is actively probing (`Run` with active_tool=0)
    ev_probing = tl.evaluate_progress_model(
        played_line=0,
        pct=0.0,
        state="Run",
        active_tool=0,
        target_tool=None,
    )
    assert ev_probing.active_tool_name == "Wireless Probe"

    # 3. Normal cutting tool swap to T21 still resolves T21's exact name from .nc
    ev_t21 = tl.evaluate_progress_model(
        played_line=9,
        pct=5.0,
        state="Tool",
        active_tool=0,
        target_tool=21,
    )
    assert ev_t21.next_tool_change.next_tool_number == 21
    assert ev_t21.next_tool_change.next_tool_name == '1/16" x 3/16" Square end mill'
    assert ev_t21.next_tool_change.next_op_name == "Face Blank Top"

    # 4. Unknown target tool (e.g. T99 not in .nc) must not be mislabeled as T21
    ev_t99 = tl.evaluate_progress_model(
        played_line=0,
        pct=0.0,
        state="Tool",
        active_tool=3,
        target_tool=99,
    )
    assert ev_t99.next_tool_change.next_tool_number == 99
    assert ev_t99.next_tool_change.next_tool_name == "Tool T99"

    # 5. MonitorService big-change digest preserves target_tool=0 (does not fall back to T21)
    svc = MonitorService(enable_subnet_broadcast=False)
    svc.register_gcode("snowflakes_test_1_reverse.nc", nc, source="coincam", select=True, persist=False)
    with svc._lock:
        svc._live_mode = True
        svc._live_sd_filename = "snowflakes_test_1_reverse.nc"
        svc._live_telem = Z1Telemetry(
            state="Tool",
            raw_state="Tool",
            active_tool=3,
            target_tool=0,
            played_lines=0,
            file_pct=0.0,
        )
        digest = svc._capture_big_change_digest_locked()
    assert digest.waiting_tool is True
    assert digest.raw_target_tool == 0
    assert digest.next_tool_number == 0
    assert digest.effective_target_tool == 0


def test_quick_move_m496_protocol_service_router_and_ws(tmp_path):
    """
    Verify Makera Z1 M496.x Quick Move presets end-to-end:
      1. Exact 0xA2 (`PTYPE_CTRL_MULTI`) framing with NO trailing \\r/\\n for all 4 presets
         (`clearance` -> M496.1, `work_origin` -> M496.2, `anchor1` -> M496.3, `anchor2` -> M496.4).
      2. Demo mode HTTP `/api/monitor/machine-action`: allowed when Idle or Hold/Paused, blocked
         while actively running (HTTP 409), invalid target rejected (HTTP 400).
      3. Live TCP mode: sends exact M496.x frames when Idle or Hold/Pause with spindle stopped,
         blocks when spindle >= 10 RPM or actively cutting.
      4. WebSocket `/api/monitor/ws` forwards `{"action": "quick_move", "target": "..."}`.
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from z1_monitor.core.protocol import (
        FrameStreamDecoder,
        PTYPE_CTRL_MULTI,
        Z1Telemetry,
        build_quick_move_frame,
        normalize_quick_move_target,
    )
    from z1_monitor.router import create_monitor_router
    from z1_monitor.core.service import MonitorService

    expected = {
        "clearance": b"M496.1",
        "work_origin": b"M496.2",
        "anchor1": b"M496.3",
        "anchor2": b"M496.4",
    }
    for target, gcode_bytes in expected.items():
        canon, gcode_str = normalize_quick_move_target(target)
        assert canon == target
        assert gcode_str.encode("ascii") == gcode_bytes
        raw_frame = build_quick_move_frame(target)
        decoded = FrameStreamDecoder().feed(raw_frame)
        assert len(decoded) == 1
        assert decoded[0].ptype == PTYPE_CTRL_MULTI
        assert decoded[0].payload == gcode_bytes
        assert not decoded[0].payload.endswith((b"\r", b"\n"))

    assert normalize_quick_move_target("M496.1") == ("clearance", "M496.1")
    assert normalize_quick_move_target("work-origin") == ("work_origin", "M496.2")
    assert normalize_quick_move_target("anchor_1") == ("anchor1", "M496.3")
    assert normalize_quick_move_target("anchor-2") == ("anchor2", "M496.4")
    with pytest.raises(ValueError):
        normalize_quick_move_target("home")

    svc = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "qm_uploads",
        enable_subnet_broadcast=False,
    )
    app = FastAPI()
    app.include_router(create_monitor_router(svc))
    client = TestClient(app)

    # Demo mode: running -> blocked (409), paused/hold -> allowed (200), invalid target -> 400
    svc.start_demo(speed_mult=1.0)
    r_run = client.post("/api/monitor/machine-action", json={"action": "quick_move", "target": "clearance"})
    assert r_run.status_code == 409

    r_hold = client.post("/api/monitor/machine-action", json={"action": "hold"})
    assert r_hold.status_code == 200
    for target, gcode_bytes in expected.items():
        r_ok = client.post("/api/monitor/machine-action", json={"action": "quick_move", "target": target})
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["ok"] is True
        assert body["action"] == "quick_move"
        assert body["target"] == target
        assert body["gcode"] == gcode_bytes.decode("ascii")

    r_bad = client.post("/api/monitor/machine-action", json={"action": "quick_move", "target": "bogus"})
    assert r_bad.status_code == 400

    # WebSocket quick_move in paused demo mode
    with client.websocket_connect("/api/monitor/ws") as ws:
        _ = ws.receive_json()
        ws.send_json({"action": "quick_move", "target": "work_origin"})
        reply = ws.receive_json()
        assert reply.get("ok") is not False

    svc.stop_demo()

    # Live TCP mode verification (captured packets)
    sent_frames: list[bytes] = []
    svc._live_mode = True
    svc.tcp_client.connected = True
    svc.tcp_client._send_packet = lambda pkt: (sent_frames.append(pkt) or True)  # type: ignore[method-assign]
    svc.tcp_client.wake_poll = lambda: None  # type: ignore[method-assign]

    # Allowed in Hold/Pause even with an active SD job as long as spindle is stopped
    svc._live_sd_filename = "coin_job.nc"
    svc._live_telem = Z1Telemetry(state="Pause", raw_state="Pause", rpm=0.0, file_pct=42.0)
    r_live = client.post("/api/monitor/machine-action", json={"action": "quick_move", "target": "clearance"})
    assert r_live.status_code == 200
    assert r_live.json()["gcode"] == "M496.1"
    assert len(sent_frames) == 1
    fr = FrameStreamDecoder().feed(sent_frames[-1])[0]
    assert fr.ptype == PTYPE_CTRL_MULTI and fr.payload == b"M496.1"

    # Blocked while spindle spinning >= 10 RPM even in Pause
    svc._live_telem = Z1Telemetry(state="Pause", raw_state="Pause", rpm=12000.0, file_pct=42.0)
    r_spin = client.post("/api/monitor/machine-action", json={"action": "quick_move", "target": "anchor1"})
    assert r_spin.status_code == 409

    # Allowed in Idle with no active job
    svc._live_sd_filename = ""
    svc._live_telem = Z1Telemetry(state="Idle", raw_state="Idle", rpm=0.0, file_pct=0.0)
    r_idle = client.post("/api/monitor/machine-action", json={"action": "quick_move", "target": "anchor2"})
    assert r_idle.status_code == 200
    fr2 = FrameStreamDecoder().feed(sent_frames[-1])[0]
    assert fr2.ptype == PTYPE_CTRL_MULTI and fr2.payload == b"M496.4"


def test_firmware_version_handshake_and_mismatch_warnings(tmp_path):
    """
    Verify bidirectional companion firmware version reporting and mismatch detection:
      1. All ESP32 firmware sources match `EXPECTED_FIRMWARE_VERSION`.
      2. Legacy Xteink requests (`X-Z1-UI: 0` with no `X-Z1-FW-Version`) trigger `X-Z1-FW-Mismatch: 1`,
         record a mismatched companion client in `/api/monitor/status`, and paint the `FW OUTDATED`
         strip on the server-rendered Control view.
      3. Matching requests (`X-Z1-FW-Version: <expected>`) clear the mismatch flag (`X-Z1-FW-Mismatch: 0`).
      4. `/api/monitor/summary` includes `"fw"` and stays strictly `< 1200` bytes.
    """
    from pathlib import Path
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from z1_monitor.core.firmware_version import get_expected_firmware_version
    from z1_monitor.core.models import EXPECTED_FIRMWARE_VERSION
    from z1_monitor.core.service import MonitorService
    from z1_monitor.router import create_monitor_router

    expected_xteink_fw = get_expected_firmware_version("x4pro")
    expected_touch7_fw = get_expected_firmware_version("touch7")
    expected_pendant_fw = get_expected_firmware_version("pendant")
    repo_root = Path(__file__).resolve().parents[1]
    assert 'kFirmwareVersion = Z1_FW_VERSION;' in (
        repo_root / "devices/xteink_firmware/src/main.cpp"
    ).read_text(encoding="utf-8")
    assert f'#define Z1_FW_VERSION "{expected_xteink_fw}"' in (
        repo_root / "devices/xteink_firmware/src/fw_version_gen.h"
    ).read_text(encoding="utf-8")
    assert 'kFirmwareVersion = Z1_FW_VERSION;' in (
        repo_root / "devices/esp32_touch_7/src/z1_client.h"
    ).read_text(encoding="utf-8")
    assert f'#define Z1_FW_VERSION "{expected_touch7_fw}"' in (
        repo_root / "devices/esp32_touch_7/src/fw_version_gen.h"
    ).read_text(encoding="utf-8")
    assert 'http.addHeader("X-Z1-FW-Version", Z1_FW_VERSION);' in (
        repo_root / "devices/esp32_pendant/src/main.cpp"
    ).read_text(encoding="utf-8")
    assert f'#define Z1_FW_VERSION "{expected_pendant_fw}"' in (
        repo_root / "devices/esp32_pendant/src/fw_version_gen.h"
    ).read_text(encoding="utf-8")

    svc = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "fw_uploads",
        enable_subnet_broadcast=False,
    )
    app = FastAPI()
    app.include_router(create_monitor_router(svc))
    client = TestClient(app)

    # 1. Legacy Xteink polling /api/monitor/eink.bin without X-Z1-FW-Version
    r_leg = client.get("/api/monitor/eink.bin?view=control", headers={"X-Z1-UI": "0"})
    assert r_leg.status_code == 200
    assert r_leg.headers.get("x-z1-expected-fw") == expected_xteink_fw
    assert r_leg.headers.get("x-z1-fw-mismatch") == "1"
    assert r_leg.headers.get("x-z1-jog-ok") == "0"
    assert r_leg.headers.get("x-z1-jog-reason") == "OFFLINE"

    st_leg = client.get("/api/monitor/status").json()
    assert st_leg["expected_firmware_version"] == EXPECTED_FIRMWARE_VERSION
    assert any(c["device"] == "xteink" and c["fw_version"] == "legacy" and c["mismatch"] for c in st_leg["companion_clients"])

    # 2. Up-to-date Xteink polling with X-Z1-FW-Version + X-Z1-Device
    r_cur = client.get(
        "/api/monitor/eink.bin?view=control",
        headers={
            "X-Z1-UI": "0",
            "X-Z1-FW-Version": expected_xteink_fw,
            "X-Z1-Device": "x4pro",
        },
    )
    assert r_cur.status_code == 200
    assert r_cur.headers.get("x-z1-fw-mismatch") == "0"
    # Legacy control frame had FW OUTDATED strip -> bytes differ from up-to-date frame
    assert r_cur.content != r_leg.content
    # Upgrading from legacy ("xteink") to versioned ("x4pro") at the same IP evicts the stale legacy entry
    st_cur = client.get("/api/monitor/status").json()
    assert not any(c["mismatch"] for c in st_cur["companion_clients"])
    assert any(c["device"] == "x4pro" and c["fw_version"] == expected_xteink_fw for c in st_cur["companion_clients"])

    # 3. Stale Waveshare 7" polling /api/monitor/summary
    r_sum_old = client.get(
        "/api/monitor/summary",
        headers={"X-Z1-UI": "0", "X-Z1-FW-Version": "1.0.0", "X-Z1-Device": "touch7"},
    )
    assert r_sum_old.status_code == 200
    assert r_sum_old.headers.get("x-z1-fw-mismatch") == "1"
    assert len(r_sum_old.content) < 1200
    assert r_sum_old.json()["fw"] == expected_touch7_fw

    # 4. Up-to-date Waveshare 7" clears mismatch
    r_sum_ok = client.get(
        "/api/monitor/summary",
        headers={"X-Z1-UI": "0", "X-Z1-FW-Version": expected_touch7_fw, "X-Z1-Device": "touch7"},
    )
    assert r_sum_ok.status_code == 200
    assert r_sum_ok.headers.get("x-z1-fw-mismatch") == "0"


def test_firmware_content_hash_auto_version_bump(tmp_path: Path):
    """Verify firmware content-hash auto-versioning mirrors CrossPoint plugin sync."""
    from z1_monitor.core.firmware_version import sync_firmware_version

    fw_dir = tmp_path / "mock_fw"
    (fw_dir / "src").mkdir(parents=True)
    (fw_dir / "platformio.ini").write_text("[env:test]\n", encoding="utf-8")
    main_cpp = fw_dir / "src" / "main.cpp"
    main_cpp.write_text('#include "fw_version_gen.h"\nint x = 1;\n', encoding="utf-8")

    # 1. Initial seed -> writes baseline version without bumping
    r1 = sync_firmware_version(fw_dir, default_version="1.2.0")
    assert r1["bumped"] is False
    assert r1["version"] == "1.2.0"
    gen_h = fw_dir / "src" / "fw_version_gen.h"
    assert '#define Z1_FW_VERSION "1.2.0"' in gen_h.read_text(encoding="utf-8")

    # 2. Unchanged sources -> pure no-op (does not bump, does not touch header mtime)
    mtime_before = gen_h.stat().st_mtime_ns
    r2 = sync_firmware_version(fw_dir, default_version="1.2.0")
    assert r2["bumped"] is False
    assert r2["version"] == "1.2.0"
    assert gen_h.stat().st_mtime_ns == mtime_before

    # 3. Edit source file -> auto-increments patch version 1.2.0 -> 1.2.1 & updates header
    main_cpp.write_text('#include "fw_version_gen.h"\nint x = 2;\n', encoding="utf-8")
    r3 = sync_firmware_version(fw_dir, default_version="1.2.0")
    assert r3["bumped"] is True
    assert r3["previous_version"] == "1.2.0"
    assert r3["version"] == "1.2.1"
    assert '#define Z1_FW_VERSION "1.2.1"' in gen_h.read_text(encoding="utf-8")
    assert r3["content_sha256"] != r1["content_sha256"]

    # 4. Subsequent sync with no further edits -> no-op at 1.2.1
    r4 = sync_firmware_version(fw_dir, default_version="1.2.0")
    assert r4["bumped"] is False
    assert r4["version"] == "1.2.1"


def test_xteink_eink_countdown_headers_and_battery_power_management(tmp_path: Path):
    """Verify /api/monitor/eink.bin countdown/job-active headers and Xteink battery-saving firmware invariants."""
    from fastapi.testclient import TestClient

    from z1_monitor.app import create_app
    from z1_monitor.core.service import MonitorService

    svc = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "xteink_uploads",
        enable_subnet_broadcast=False,
    )
    app = create_app(service=svc, enable_displays=True)
    client = TestClient(app)

    # 1. Disconnected/idle: X-Z1-Job-Active=0 and X-Z1-Remain-Sec=-1
    r_idle = client.get("/api/monitor/eink.bin?view=overview", headers={"X-Z1-UI": "0"})
    assert r_idle.status_code == 200
    assert r_idle.headers.get("x-z1-job-active") == "0"
    assert r_idle.headers.get("x-z1-remain-sec") == "-1"
    assert r_idle.headers.get("x-z1-tc-has") == "0"
    assert r_idle.headers.get("x-z1-sd-transfer") == "0"

    # 2. Active Demo Run at 20%: exposes positive remaining time, tool-change ETA, and job-active=1
    assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 1.0}).status_code == 200
    assert client.post("/api/monitor/demo", json={"action": "seek_pct", "pct": 20.0}).status_code == 200

    r_run = client.get("/api/monitor/eink.bin?view=overview", headers={"X-Z1-UI": "0"})
    assert r_run.status_code == 200
    assert r_run.headers.get("x-z1-job-active") == "1"
    assert int(r_run.headers.get("x-z1-remain-sec", "-1")) > 0
    assert int(r_run.headers.get("x-z1-pct", "0")) >= 15
    assert r_run.headers.get("x-z1-job-name")
    assert r_run.headers.get("x-z1-tc-has") == "1"
    assert int(r_run.headers.get("x-z1-tc-eta-sec", "-1")) > 0

    # 3. Verify Xteink firmware sources enforce the battery-saving & offline-sleep invariants
    repo_root = Path(__file__).resolve().parents[1]
    fw_dir = repo_root / "devices" / "xteink_firmware"
    cfg_hdr = (fw_dir / "src/config_store.h").read_text(encoding="utf-8")
    in_hdr = (fw_dir / "src/input_xteink.h").read_text(encoding="utf-8")
    web_hdr = (fw_dir / "src/web_config.h").read_text(encoding="utf-8")
    main_cpp = (fw_dir / "src/main.cpp").read_text(encoding="utf-8")

    assert "kMinPollSec = 10;" in cfg_hdr
    assert "kMaxPollSec = 28800;" in cfg_hdr
    assert "kDefaultScreenRefreshSec = 60;" in cfg_hdr
    assert "kDefaultIdleSleepMin = 120;" in cfg_hdr
    assert "pollPowerHoldNow" in in_hdr
    assert "enterLightSleepSlice" in in_hdr
    assert "esp_sleep_enable_timer_wakeup" in in_hdr
    assert "poll_mode" in web_hdr and "screen_refresh_sec" in web_hdr and "poll_dyn_div" in web_hdr
    assert "stampLocalCountdownInPlace" in main_cpp
    assert "enterTimedDeepSleepCycle" in main_cpp
    assert "triggerImmediateLiveRefresh" in main_cpp
    assert "g_consecNetFails >= 2" in main_cpp
    assert 'stampHeaderStatusPill(cv, "SLEEP")' in main_cpp


def test_post_action_fast_poll_burst_and_jog_ok_udp_push(tmp_path: Path):
    """Verify server accelerates Z1 TCP polling after actions (including abort) and pushes jog_ok transitions."""
    import time as _time
    from z1_monitor.core.service import MonitorService, _BigChangeDigest

    svc = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "burst_uploads",
        enable_subnet_broadcast=False,
    )
    woke_calls = []

    class _FakeTcp:
        def __init__(self, real_tracker):
            self.connected = True
            self.tracker = real_tracker
            self.sent_actions = []

        def send_realtime_control(self, act: str) -> bool:
            self.sent_actions.append(act)
            return True

        def wake_poll(self) -> None:
            woke_calls.append(_time.monotonic())

    fake_tcp = _FakeTcp(svc.tcp_client.tracker)
    svc.tcp_client = fake_tcp  # type: ignore[assignment]
    svc._live_mode = True
    svc._live_telem.state = "Run"

    # 1. Abort triggers wake_poll() AND enters the 0.75s fast-poll burst window
    res = svc.machine_action("abort")
    assert res["ok"] is True
    assert "abort" in fake_tcp.sent_actions
    assert len(woke_calls) == 1
    with svc._lock:
        poll_sec, _ = svc._refresh_poll_cadence_locked()
        assert poll_sec == MonitorService.ACTION_BURST_POLL_SEC
        # Once the 8s burst window expires, cadence returns to calm background polling
        poll_after, _ = svc._refresh_poll_cadence_locked(
            now_mono=svc._action_fast_poll_until_mono + 1.0
        )
        assert poll_after >= MonitorService.INTERACTIVE_POLL_SEC

    # 2. Spindle spindown flipping jog_ok False -> True while already Idle emits a state_change push
    d_spinning = _BigChangeDigest(
        mode="live", connected=True, state="Idle", state_low="idle",
        active_tool=1, raw_target_tool=-1, waiting_tool=False, next_tool_number=-1,
        active_job_key="", job_loaded=False, job_filename_key="", active_job_reload_gen=0,
        feed_ov_int=100, spindle_ov_int=100, overall_pct=0.0, file_pct=0.0,
        job_label="", jog_ok=False,
    )
    d_stopped = _BigChangeDigest(
        mode="live", connected=True, state="Idle", state_low="idle",
        active_tool=1, raw_target_tool=-1, waiting_tool=False, next_tool_number=-1,
        active_job_key="", job_loaded=False, job_filename_key="", active_job_reload_gen=0,
        feed_ov_int=100, spindle_ov_int=100, overall_pct=0.0, file_pct=0.0,
        job_label="", jog_ok=True,
    )
    assert MonitorService._classify_big_change(d_spinning, d_stopped) == "state_change"
    assert MonitorService._classify_big_change(d_stopped, d_stopped) is None


def test_scheduled_pause_after_operation_lifecycle_and_displays(tmp_path: Path):
    """
    End-to-end verification of Scheduled Pause After Operation:
      1. Eligibility rules: active/upcoming non-final ops NOT followed by a tool change are eligible;
         completed ops, ops before a tool change, and the final op are ineligible (HTTP 409).
      2. Multi-op arming, demo auto-triggering Hold at seg.end_line (preserving later armed ops),
         and auto-clearing triggered_now on resume.
      3. Live TCP mode: 0.5s boundary fast-poll cadence within 20s, automatic `suspend` dispatch at
         seg.end_line, and clearing all armed pauses on job switch / abort.
      4. Compact `/api/monitor/summary` stays < 1200 B even with scheduled-pause fields active,
         and `/api/monitor/eink.bin` exposes X-Z1-Sp-* headers and renders armed/triggered views.
    """
    import time as _time
    from fastapi.testclient import TestClient

    from z1_monitor.app import create_app
    from z1_monitor.core.protocol import PoliteCoexistenceTracker, Z1Telemetry
    from z1_monitor.core.service import MonitorService

    svc = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "sp_uploads",
        enable_subnet_broadcast=False,
    )
    app = create_app(service=svc, enable_displays=True)
    client = TestClient(app)

    # 1. Built-in 4-op demo job: Op 0 (T1) -> Op 1 (T1, no swap) -> Op 2 (T2 swap) -> Op 3 (T3 swap)
    assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 1.0}).status_code == 200
    st0 = client.get("/api/monitor/status").json()
    segs0 = st0["segments"]
    assert len(segs0) == 4
    assert segs0[0]["pause_after_eligible"] is True
    assert segs0[1]["pause_after_eligible"] is False  # followed by T2 tool change
    assert segs0[2]["pause_after_eligible"] is False  # followed by T3 tool change
    assert segs0[3]["pause_after_eligible"] is False  # final op
    assert st0["scheduled_pause"]["current_op_eligible"] is True
    assert st0["scheduled_pause"]["current_op_armed"] is False

    # Rejecting ineligible op returns HTTP 409
    r_bad = client.post("/api/monitor/scheduled-pause", json={"segment_index": 1, "enabled": True})
    assert r_bad.status_code == 409
    r_last = client.post("/api/monitor/scheduled-pause", json={"segment_index": 3, "enabled": True})
    assert r_last.status_code == 409

    # 2. Register a custom 4-op same-tool job so multiple ops (0, 1, 2) are eligible simultaneously
    nc_lines = [
        ";@MKR|BEGIN",
        ";@MKR|TOOL|number=1|name=3.175mm Flat Endmill",
        ";@MKR|TOOLPATH|number=1|tool_number=1|name=Face Top",
        ";@MKR|TOOLPATH|number=2|tool_number=1|name=Inner Pocket",
        ";@MKR|TOOLPATH|number=3|tool_number=1|name=Outer Contour",
        ";@MKR|TOOLPATH|number=4|tool_number=1|name=Edge Chamfer",
        ";@MKR|END",
        "G90 G21",
        ";@MKR|TOOLPATH_START|toolpath_number=1",
        "T1 M6",
        "S12000 M3",
        "G0 X0 Y0 Z5",
        "G1 X30 Y0 F180",
        "G1 X0 Y10 F180",
        "G0 Z5",
        ";@MKR|TOOLPATH_START|toolpath_number=2",
        "G1 X30 Y10 F180",
        "G1 X0 Y20 F180",
        "G0 Z5",
        ";@MKR|TOOLPATH_START|toolpath_number=3",
        "G1 X30 Y20 F180",
        "G1 X0 Y30 F180",
        "G0 Z5",
        ";@MKR|TOOLPATH_START|toolpath_number=4",
        "G1 X30 Y30 F180",
        "G0 Z5",
        "M5",
        "M2",
    ]
    svc.register_gcode("multi_same_tool.nc", "\n".join(nc_lines) + "\n", source="upload", select=True, persist=False)
    assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 0.01}).status_code == 200

    # Arm pauses after Op 0 (via toggle_current) AND Op 2 (explicit segment_index)
    r_tog = client.post("/api/monitor/machine-action", json={"action": "toggle_pause_after_current"})
    assert r_tog.status_code == 200
    assert r_tog.json()["scheduled_pause"]["armed_segments"] == [0]
    assert r_tog.json()["scheduled_pause"]["current_op_armed"] is True

    r_arm2 = client.post("/api/monitor/scheduled-pause", json={"segment_index": 2, "enabled": True})
    assert r_arm2.status_code == 200
    sp_armed = r_arm2.json()["scheduled_pause"]
    assert sp_armed["armed_segments"] == [0, 2]
    assert sp_armed["has_upcoming"] is True
    assert sp_armed["next_segment_index"] == 0
    assert sp_armed["next_segment_name"] == "Face Top"
    assert sp_armed["next_op_after_pause"] == "Inner Pocket"
    assert sp_armed["eta_sec"] > 0

    # Summary JSON includes sp_* fields AND remains strictly < 1200 bytes (even spaced)
    sum_resp = client.get("/api/monitor/summary")
    assert sum_resp.status_code == 200
    sum_doc = sum_resp.json()
    assert len(json.dumps(sum_doc).encode("utf-8")) < 1200
    assert sum_doc["sp_has"] is True
    assert sum_doc["sp_cur"] is True
    assert sum_doc["sp_cur_ok"] is True
    assert sum_doc["sp_seg"] == 0
    assert sum_doc["ops"][0].get("pa") is True
    assert sum_doc["ops"][2].get("pa") is True

    # E-Ink headers and renders expose armed scheduled pause
    eink_armed = client.get("/api/monitor/eink.bin?view=overview", headers={"X-Z1-UI": "0"})
    assert eink_armed.status_code == 200 and len(eink_armed.content) == 48000
    assert eink_armed.headers.get("x-z1-sp-has") == "1"
    assert int(eink_armed.headers.get("x-z1-sp-eta-sec", "-1")) > 0
    assert eink_armed.headers.get("x-z1-sp-cur") == "1"
    assert eink_armed.headers.get("x-z1-sp-cur-ok") == "1"
    for v in ("clock", "ops", "control"):
        rv = client.get(f"/api/monitor/eink.bin?view={v}", headers={"X-Z1-UI": "0"})
        assert rv.status_code == 200 and len(rv.content) == 48000

    # Advance demo past Op 0 end -> automatically pauses into Hold, disarms Op 0, keeps Op 2 armed!
    with svc._lock:
        svc._demo_speed_mult = 50.0
        svc._advance_demo_locked(svc._demo_last_tick_mono + 2.0)
    st_trig = client.get("/api/monitor/status").json()
    assert st_trig["machine"]["state"] == "Hold"
    assert st_trig["scheduled_pause"]["triggered_now"] is True
    assert st_trig["scheduled_pause"]["triggered_segment_index"] == 0
    assert st_trig["scheduled_pause"]["triggered_segment_name"] == "Face Top"
    assert st_trig["scheduled_pause"]["armed_segments"] == [2]

    eink_trig = client.get("/api/monitor/eink.bin?view=overview", headers={"X-Z1-UI": "0"})
    assert eink_trig.status_code == 200 and eink_trig.headers.get("x-z1-sp-wait") == "1"
    assert eink_trig.content != eink_armed.content

    # Resuming clears triggered_now while keeping Op 2 armed
    r_res = client.post("/api/monitor/machine-action", json={"action": "resume"})
    assert r_res.status_code == 200
    assert r_res.json()["scheduled_pause"]["triggered_now"] is False
    assert r_res.json()["scheduled_pause"]["armed_segments"] == [2]

    # 3. Live TCP mode: 0.5s boundary fast-poll + automatic suspend at seg.end_line + clear on abort
    svc.stop_demo()
    sent_actions: list[str] = []

    class _FakeTcp:
        def __init__(self, real_tracker):
            self.connected = True
            self.host = "192.168.1.50"
            self.port = 2222
            self.auto_reconnect = True
            self.last_frame_rx_mono = _time.monotonic()
            self.last_error = None
            self.tracker = real_tracker

        def send_realtime_control(self, act: str) -> bool:
            sent_actions.append(act)
            return True

        def wake_poll(self) -> None:
            pass

        def disconnect(self) -> None:
            self.connected = False

    fake_tcp = _FakeTcp(PoliteCoexistenceTracker())
    svc.tcp_client = fake_tcp  # type: ignore[assignment]
    svc._live_mode = True
    svc._live_sd_filename = "multi_same_tool.nc"
    svc.select_job("multi_same_tool.nc")

    entry = svc._jobs[svc._norm_key("multi_same_tool.nc")]
    seg0 = entry.timeline.segments[0]
    svc._live_telem = Z1Telemetry(
        state="Run",
        raw_state="Run",
        has_p_field=True,
        played_lines=max(1, seg0.end_line - 2),
        file_pct=20.0,
        feed_override_pct=100.0,
    )

    # Arm pause after Op 0 in live mode -> within 20s window, poll interval tightens to 0.5s
    r_live_arm = client.post("/api/monitor/scheduled-pause", json={"segment_index": 0, "enabled": True})
    assert r_live_arm.status_code == 200
    with svc._lock:
        poll_near, _ = svc._refresh_poll_cadence_locked()
        assert poll_near == MonitorService.SCHEDULED_PAUSE_NEAR_POLL_SEC

    # Telemetry reaches seg0.end_line -> immediately dispatches `suspend`!
    telem_end = Z1Telemetry(
        state="Run",
        raw_state="Run",
        has_p_field=True,
        played_lines=seg0.end_line,
        file_pct=28.0,
        feed_override_pct=100.0,
    )
    svc._on_live_telemetry(telem_end, fake_tcp.tracker)
    assert "suspend" in sent_actions
    st_live_trig = client.get("/api/monitor/status").json()
    assert st_live_trig["scheduled_pause"]["triggered_now"] is True
    assert st_live_trig["scheduled_pause"]["armed_segments"] == []

    # Machine transitions to Hold -> triggered_now stays active until resumed
    telem_hold = Z1Telemetry(state="Hold", raw_state="Hold", has_p_field=True, played_lines=seg0.end_line, file_pct=28.0)
    svc._on_live_telemetry(telem_hold, fake_tcp.tracker)
    assert client.get("/api/monitor/status").json()["scheduled_pause"]["triggered_now"] is True

    # Machine resumes Run -> triggered_now clears automatically
    telem_run2 = Z1Telemetry(state="Run", raw_state="Run", has_p_field=True, played_lines=seg0.end_line + 1, file_pct=30.0)
    svc._on_live_telemetry(telem_run2, fake_tcp.tracker)
    assert client.get("/api/monitor/status").json()["scheduled_pause"]["triggered_now"] is False

    # Arm Op 2, then Abort -> clears all armed pauses
    assert client.post("/api/monitor/scheduled-pause", json={"segment_index": 2, "enabled": True}).status_code == 200
    assert client.post("/api/monitor/machine-action", json={"action": "abort"}).status_code == 200
    assert client.get("/api/monitor/status").json()["scheduled_pause"]["armed_segments"] == []


def test_cold_start_no_default_demo_job_persisted_job_reloads_on_match_and_sse_events(tmp_path: Path):
    """
    Verify cold-start behavior & SSE live push:
      1. Fresh MonitorService has NO job loaded by default (`job.loaded is False`, not the demo medallion).
      2. Starting Demo mode selects the built-in medallion job; stopping Demo clears it back to unloaded.
      3. Real persisted `.nc` jobs survive a cold restart in `<cache_dir>/cached_jobs/` without being
         auto-selected while idle, and immediately re-pair when live Z1 telemetry reports the same SD file.
      4. `GET /api/monitor/events?max_events=1` streams `text/event-stream` compact summary JSON.
    """
    from fastapi.testclient import TestClient

    from z1_monitor.app import create_app
    from z1_monitor.core.protocol import PoliteCoexistenceTracker, Z1Telemetry
    from z1_monitor.core.service import MonitorService

    persist_json = tmp_path / "cache" / "monitor_connection.json"
    svc1 = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "u1",
        persistence_path=persist_json,
        auto_sd_download=False,
        enable_subnet_broadcast=False,
    )
    try:
        # 1. Cold start -> no job loaded by default
        st_init = svc1.get_status()
        assert st_init["job"]["loaded"] is False
        assert st_init["job"]["filename"] is None

        # 2. Demo start loads built-in medallion; demo stop returns cleanly to unloaded
        svc1.start_demo(speed_mult=1.0)
        assert svc1.get_status()["job"]["loaded"] is True
        assert svc1.get_status()["job"]["filename"] == "coincam_demo_medallion_40mm.nc"
        svc1.stop_demo()
        assert svc1.get_status()["job"]["loaded"] is False

        # 3. Load a real job -> persisted into `<cache_dir>/cached_jobs/`
        real_nc = (
            ";@MKR|BEGIN\n"
            ";@MKR|TOOL|number=1|name=3.175mm Flat Endmill\n"
            ";@MKR|TOOLPATH|number=1|tool_number=1|name=Face Eagle\n"
            ";@MKR|END\n"
            "G90 G21\nT1 M6\nS12000 M3\nG1 X20 Y0 F300\nG0 Z5\nM5\nM2\n"
        )
        svc1.register_gcode("eagle_obverse.nc", real_nc, source="upload", select=True, persist=True)
        assert svc1.get_status()["job"]["loaded"] is True
        assert (tmp_path / "cache" / "cached_jobs" / "eagle_obverse.nc").is_file()
    finally:
        svc1.shutdown()

    # 4. Cold-start a fresh MonitorService using the same persistence file (simulating server restart)
    svc2 = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "u2",
        persistence_path=persist_json,
        auto_sd_download=False,
        enable_subnet_broadcast=False,
    )
    try:
        # Still NO job loaded by default until CNC confirms it is running the same file
        st_cold = svc2.get_status()
        assert st_cold["job"]["loaded"] is False
        assert st_cold["job"]["filename"] is None

        # Simulate Z1 reporting active SD file `eagle_obverse.nc` -> instant reload from cache!
        svc2._live_mode = True
        svc2.tcp_client.connected = True
        svc2._live_sd_filename = "eagle_obverse.nc"
        svc2._on_live_telemetry(
            Z1Telemetry(state="Run", raw_state="Run", has_p_field=True, played_lines=3, file_pct=25.0),
            PoliteCoexistenceTracker(),
        )
        st_paired = svc2.get_status()
        assert st_paired["job"]["loaded"] is True
        assert st_paired["job"]["filename"] == "eagle_obverse.nc"

        # 5. SSE `/api/monitor/events` pushes valid compact summary JSON immediately
        client = TestClient(create_app(service=svc2, enable_displays=False))
        r_sse = client.get("/api/monitor/events?max_events=1", headers={"X-Z1-Device": "android"})
        assert r_sse.status_code == 200
        assert "text/event-stream" in (r_sse.headers.get("content-type") or "")
        data_lines = [ln[5:].strip() for ln in r_sse.text.splitlines() if ln.startswith("data:")]
        assert len(data_lines) == 1
        sse_doc = json.loads(data_lines[0])
        assert sse_doc["m"] is True
        assert sse_doc["st"] == "Run"
        assert "eagle" in sse_doc["job"].lower()
        assert len(data_lines[0].encode("utf-8")) < 1200
    finally:
        svc2.shutdown()
