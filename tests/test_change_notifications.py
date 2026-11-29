from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Dict, List, Optional, Tuple

from fastapi.testclient import TestClient
import pytest

from z1_monitor.app import create_app
from z1_monitor.core import models as core_models
from z1_monitor.core import service as service_mod
from z1_monitor.core.models import NotificationStatus
from z1_monitor.core.protocol import (
    FILE_BLOCK_BYTES,
    FrameStreamDecoder,
    PTYPE_CTRL_MULTI,
    PTYPE_FILE_DATA,
    PTYPE_FILE_END,
    PTYPE_FILE_MD5,
    PTYPE_FILE_START,
    PTYPE_FILE_VIEW,
    PTYPE_NORMAL_INFO,
    PTYPE_STATUS_RES,
    build_frame,
    parse_status_payload,
)
from z1_monitor.core.service import MonitorService, detect_lan_broadcast_ip

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CACHE_DIR = REPO_ROOT / ".z1_monitor_cache"

VALID_REASONS = frozenset(
    {
        "connection_change",
        "job_started",
        "job_completed",
        "tool_change",
        "state_change",
        "job_loaded",
        "job_reloaded",
        "override_change",
    }
)


def _snapshot_cache_dir(cache_dir: Path) -> Dict[str, object]:
    if not cache_dir.exists():
        return {}
    out: Dict[str, object] = {}
    for p in sorted(cache_dir.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(cache_dir))
            raw = p.read_bytes()
            if p.name == "monitor_connection.json":
                try:
                    doc = json.loads(raw.decode("utf-8"))
                    if isinstance(doc, dict):
                        doc.pop("device_version", None)
                        doc.pop("updated_at", None)
                        out[rel] = doc
                        continue
                except Exception:
                    pass
            out[rel] = raw
    return out


@pytest.fixture(autouse=True)
def isolated_z1_monitor_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    before = _snapshot_cache_dir(REAL_CACHE_DIR)
    monkeypatch.setenv("Z1_MONITOR_CACHE_DIR", str(tmp_path / "isolated_cache_env"))
    yield
    after = _snapshot_cache_dir(REAL_CACHE_DIR)
    assert after == before, "Tests MUST NEVER modify .z1_monitor_cache!"


def _make_sample_nc(title: str, *, tool1: int = 1, tool2: Optional[int] = 2, lines_per_op: int = 40) -> str:
    out = [
        ";@MKR|BEGIN",
        f"; Program  : {title}",
        f";@MKR|TOOL|number={tool1}|diameter=3.175|name=Tool T{tool1} Flat",
    ]
    if tool2 is not None:
        out.append(f";@MKR|TOOL|number={tool2}|diameter=1.0|name=Tool T{tool2} Detail")
    out.append(f";@MKR|TOOLPATH|number=1|tool_number={tool1}|name=Roughing Pass")
    if tool2 is not None:
        out.append(f";@MKR|TOOLPATH|number=2|tool_number={tool2}|name=Finishing Pass")
    out.extend(
        [
            ";@MKR|END",
            "G90 G21",
            ";@MKR|TOOLPATH_START|toolpath_number=1",
            f"T{tool1} M6",
            "S12000 M3",
            "G0 X0.0 Y0.0 Z5.0",
            "G1 Z-0.3 F150.0",
        ]
    )
    for idx in range(lines_per_op):
        out.append(f"G1 X{float(idx % 10):.3f} Y{float(idx // 10):.3f} Z-0.300 F400.0")
    if tool2 is not None:
        out.extend(
            [
                "G0 Z5.0",
                "M5",
                ";@MKR|TOOLPATH_START|toolpath_number=2",
                f"T{tool2} M6",
                "S12000 M3",
                "G0 X0.0 Y0.0 Z3.0",
                "G1 Z-0.15 F120.0",
            ]
        )
        for idx in range(lines_per_op):
            out.append(f"G1 X{float(idx % 10) * 0.5:.3f} Y{float(idx // 10) * 0.5:.3f} Z-0.150 F320.0")
    out.extend(["G0 Z5.0", "M05", "M02"])
    return "\n".join(out) + "\n"


def _wait_until(predicate, timeout_sec: float = 2.0, poll_sec: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(poll_sec)
    return bool(predicate())


def test_notify_config_test_isolation_and_static_invariants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. AST verify z1_monitor/core/*.py remains 100% device-agnostic (zero displays imports)
    core_dir = REPO_ROOT / "z1_monitor" / "core"
    for py_file in sorted(core_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "displays" not in alias.name, f"Forbidden import in {py_file}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "displays" not in node.module, f"Forbidden from-import in {py_file}: {node.module}"

    assert "NotificationStatus" in core_models.__all__
    ns_roundtrip = NotificationStatus.ensure(
        {
            "udp_port": 8422,
            "enabled": True,
            "subnet_broadcast": True,
            "tracked_clients": 2,
            "boot": "a1b2c3d4",
            "seq": 5,
            "last_reason": "tool_change",
        }
    )
    assert ns_roundtrip.to_dict()["seq"] == 5

    # 2. Verify zero "M6" strings in devices/README.md
    readme_text = (REPO_ROOT / "devices" / "README.md").read_text(encoding="utf-8")
    assert "M6" not in readme_text and "m6" not in readme_text
    assert "8422" in readme_text and "z1_event" in readme_text

    # 3. Default test isolation: start_discovery=False -> enable_lan_notify=False (zero LAN packets!)
    svc_default = MonitorService(start_discovery=False, uploads_dir=tmp_path / "u1")
    svc_other = MonitorService(start_discovery=False, uploads_dir=tmp_path / "u2")
    try:
        assert svc_default.notify_port == 8422
        assert svc_default.enable_lan_notify is False
        assert len(svc_default.notify_boot_id) == 8
        int(svc_default.notify_boot_id, 16)  # valid 8-char hex
        assert svc_default.notify_boot_id != svc_other.notify_boot_id
        assert svc_default.notify_seq == 0
        assert svc_default.last_notify_reason == ""

        # Even when big changes occur, no UDP socket is opened when enable_lan_notify=False
        svc_default.start_demo(speed_mult=1.0)
        svc_default.stop_demo()
        assert svc_default._udp_sock is None
        assert svc_default.notify_seq >= 2
    finally:
        svc_default.shutdown()
        svc_other.shutdown()

    # 4. Z1_MONITOR_NOTIFY_PORT env var and explicit notify_port arg
    monkeypatch.setenv("Z1_MONITOR_NOTIFY_PORT", "9422")
    svc_env = MonitorService(start_discovery=False, uploads_dir=tmp_path / "u3")
    svc_arg = MonitorService(start_discovery=False, uploads_dir=tmp_path / "u4", notify_port=9555)
    try:
        assert svc_env.notify_port == 9422
        assert svc_arg.notify_port == 9555
    finally:
        svc_env.shutdown()
        svc_arg.shutdown()


def test_recent_client_tracking_ttl_lru_and_routes(tmp_path: Path) -> None:
    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads")
    try:
        t0 = 1000.0
        # Loopback / testclient excluded unless valid X-Z1-Notify-Port (1024..65535) is sent
        assert svc.note_companion_client("127.0.0.1", now_mono=t0) is False
        assert svc.note_companion_client("::1", now_mono=t0) is False
        assert svc.note_companion_client("testclient", now_mono=t0) is False
        assert svc.note_companion_client("127.0.0.1", "80", now_mono=t0) is False
        assert svc.get_tracked_clients(now_mono=t0) == {}

        # Non-loopback LAN clients tracked with default port 8422 or custom X-Z1-Notify-Port
        assert svc.note_companion_client("192.168.1.24", now_mono=t0) is True
        assert svc.note_companion_client("::ffff:192.168.1.25", "8555", now_mono=t0 + 1.0) is True
        # Invalid port string on LAN client falls back to svc.notify_port (8422)
        assert svc.note_companion_client("192.168.1.26", "invalid", now_mono=t0 + 2.0) is True
        assert svc.get_tracked_clients(now_mono=t0 + 3.0) == {
            "192.168.1.24": 8422,
            "192.168.1.25": 8555,
            "192.168.1.26": 8422,
        }

        # X-Z1-Notify-Port: 0 opts out and removes already-tracked client
        assert svc.note_companion_client("192.168.1.25", "0", now_mono=t0 + 4.0) is False
        assert "192.168.1.25" not in svc.get_tracked_clients(now_mono=t0 + 4.0)

        # Survives 180 s Idle poll comfortably, expires past 1200.0 s (20 min) TTL
        assert "192.168.1.24" in svc.get_tracked_clients(now_mono=t0 + 180.0)
        assert "192.168.1.24" in svc.get_tracked_clients(now_mono=t0 + 1199.5)
        assert "192.168.1.24" not in svc.get_tracked_clients(now_mono=t0 + 1201.0)

        # Bounded map: max 32 clients with oldest-seen LRU eviction
        base_t = 5000.0
        for idx in range(1, 36):
            ip = f"10.0.0.{idx}"
            assert svc.note_companion_client(ip, 8422 + idx, now_mono=base_t + idx) is True
        tracked_32 = svc.get_tracked_clients(now_mono=base_t + 40.0)
        assert len(tracked_32) == 32
        assert "10.0.0.1" not in tracked_32
        assert "10.0.0.2" not in tracked_32
        assert "10.0.0.3" not in tracked_32
        assert tracked_32["10.0.0.4"] == 8426
        assert tracked_32["10.0.0.35"] == 8457

        # FastAPI router automatic tracking & /api/monitor/displays diagnostics
        svc_http = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads_http")
        try:
            client = TestClient(create_app(service=svc_http, enable_displays=True))
            # Plain testclient without X-Z1-Notify-Port -> not tracked
            assert client.get("/api/monitor/summary").status_code == 200
            assert client.get("/api/monitor/status?ui=0").status_code == 200
            assert svc_http.get_tracked_clients() == {}

            # Reverse-proxied request with X-Z1-Notify-Port -> ignored
            assert (
                client.get(
                    "/api/monitor/summary",
                    headers={"X-Z1-Notify-Port": "18422", "X-Forwarded-For": "203.0.113.9"},
                ).status_code
                == 401
            )
            assert svc_http.get_tracked_clients() == {}

            # PWA icon / manifest -> ignored even with X-Z1-Notify-Port
            assert (
                client.get(
                    "/api/monitor/manifest.webmanifest",
                    headers={"X-Z1-Notify-Port": "18422"},
                ).status_code
                == 200
            )
            assert svc_http.get_tracked_clients() == {}

            # Companion display endpoint (eink.bin) with X-Z1-Notify-Port -> tracked!
            assert (
                client.get(
                    "/api/monitor/eink.bin",
                    headers={"X-Z1-Notify-Port": "18422"},
                ).status_code
                == 200
            )
            assert svc_http.get_tracked_clients() == {"127.0.0.1": 18422}

            # Update port on /api/monitor/displays & verify notifications metadata block
            r_disp = client.get(
                "/api/monitor/displays",
                headers={"X-Z1-Notify-Port": "18423"},
            )
            assert r_disp.status_code == 200
            notif = r_disp.json()["notifications"]
            assert notif["udp_port"] == 8422
            assert notif["enabled"] is False
            assert notif["tracked_clients"] == 1
            assert notif["boot"] == svc_http.notify_boot_id
            assert notif["seq"] == 0
            assert notif["last_reason"] == ""
            assert svc_http.get_tracked_clients() == {"127.0.0.1": 18423}

            # Opt out via X-Z1-Notify-Port: 0
            assert (
                client.get("/api/monitor/summary", headers={"X-Z1-Notify-Port": "0"}).status_code
                == 200
            )
            assert svc_http.get_tracked_clients() == {}
        finally:
            svc_http.shutdown()
    finally:
        svc.shutdown()


def test_hybrid_unicast_broadcast_datagram_schema_and_repeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert detect_lan_broadcast_ip("192.168.1.100") == "192.168.1.255"
    assert detect_lan_broadcast_ip("10.42.7.100") == "10.42.7.255"
    assert detect_lan_broadcast_ip("127.0.0.1") == "255.255.255.255"
    assert detect_lan_broadcast_ip("") == "255.255.255.255"

    monkeypatch.setattr(service_mod, "detect_lan_ip", lambda: "192.168.1.100")

    sent: List[Tuple[float, bytes, Tuple[str, int]]] = []
    sent_lock = threading.Lock()

    def _capture_udp(data: bytes, addr: Tuple[str, int]) -> None:
        with sent_lock:
            sent.append((time.monotonic(), data, addr))

    svc = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "uploads",
        udp_sender=_capture_udp,
        notify_port=8422,
        notify_repeat_delay_sec=0.18,
    )
    try:
        assert svc.enable_lan_notify is True
        svc.note_companion_client("192.168.1.24", 8422)
        svc.note_companion_client("192.168.1.50", 9422)

        # Register a job with "M6" in filename and > 48 chars to verify sanitization & <= 220 B limit
        long_m6_name = "helmet_M6_reverse_m6_super_detailed_relief_medallion_2026_edition.nc"
        svc.register_gcode(long_m6_name, _make_sample_nc("Helmet M6 Relief"), select=True, persist=False)

        # Expect initial send (2 unicast + 1 subnet broadcast = 3) + 180ms repeat (3) = 6 sends
        assert _wait_until(lambda: len(sent) >= 6, timeout_sec=1.5)
        with sent_lock:
            snap = list(sent)
        assert len(snap) == 6

        first_wave = snap[:3]
        repeat_wave = snap[3:]
        first_addrs = {addr for (_ts, _b, addr) in first_wave}
        repeat_addrs = {addr for (_ts, _b, addr) in repeat_wave}
        expected_addrs = {
            ("192.168.1.24", 8422),
            ("192.168.1.50", 9422),
            ("192.168.1.255", 8422),
        }
        assert first_addrs == expected_addrs
        assert repeat_addrs == expected_addrs

        # Repeat datagram bytes are 100% identical (same boot + seq = 1) and ~180ms after initial wave
        raw_dgram = first_wave[0][1]
        for _ts, b, _addr in snap:
            assert b == raw_dgram
        dt_repeat = repeat_wave[0][0] - first_wave[0][0]
        assert 0.12 <= dt_repeat <= 0.60

        # Verify <= 220 B single-line UTF-8 JSON and exact field contract
        assert len(raw_dgram) <= 220
        assert b"\n" not in raw_dgram and b"\r" not in raw_dgram
        doc = json.loads(raw_dgram.decode("utf-8"))
        assert set(doc.keys()) == {
            "z1_event",
            "boot",
            "seq",
            "reason",
            "mode",
            "connected",
            "state",
            "job",
            "tool",
            "target_tool",
            "waiting_tool",
        }
        assert doc["z1_event"] == 1
        assert doc["boot"] == svc.notify_boot_id
        assert doc["seq"] == 1
        assert doc["reason"] == "job_loaded"
        assert doc["mode"] == "disconnected"
        assert doc["connected"] is False
        assert doc["state"] == "Idle"
        assert 0 < len(doc["job"]) <= 48
        assert "m6" not in doc["job"].lower()
        assert doc["tool"] == -1
        assert doc["target_tool"] == 2
        assert doc["waiting_tool"] is False
    finally:
        svc.shutdown()


def test_big_change_triggers_vs_silent_progress_and_cached_only(tmp_path: Path) -> None:
    events: List[Dict[str, object]] = []
    ev_lock = threading.Lock()
    dedup_state = {"boot": "", "seq": 0}

    def _capture_unique(data: bytes, addr: Tuple[str, int]) -> None:
        if addr != ("255.255.255.255", 8422) and not addr[0].endswith(".255"):
            return
        doc = json.loads(data.decode("utf-8"))
        assert len(data) <= 220
        assert doc["reason"] in VALID_REASONS
        with ev_lock:
            b_id = str(doc["boot"])
            sq = int(doc["seq"])
            if sq > 0 and (b_id != dedup_state["boot"] or sq > int(dedup_state["seq"])):
                dedup_state["boot"] = b_id
                dedup_state["seq"] = sq
                events.append(doc)

    svc = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "uploads",
        auto_sd_download=False,
        udp_sender=_capture_unique,
        notify_repeat_delay_sec=0.05,
        override_debounce_sec=0.25,
    )
    try:
        client = TestClient(create_app(service=svc, enable_displays=False))

        # Load initial 2-tool job "helmet_reverse.nc" while disconnected -> job_loaded (seq=1)
        nc_v1 = _make_sample_nc("Helmet Reverse V1", tool1=7, tool2=15, lines_per_op=50)
        svc.register_gcode("helmet_reverse.nc", nc_v1, source="upload", select=True, persist=True)
        assert _wait_until(lambda: len(events) == 1)
        assert events[-1]["reason"] == "job_loaded"
        assert events[-1]["job"] == "helmet_reverse.nc"

        # Simulate live connection coming online -> connection_change
        with svc._lock:
            svc._live_mode = True
            svc.tcp_client.connected = True
        svc._on_live_connection_change(True, None)
        assert _wait_until(lambda: len(events) == 2)
        assert events[-1]["reason"] == "connection_change"
        assert events[-1]["mode"] == "live"
        assert events[-1]["connected"] is True

        tracker = svc.tcp_client.tracker
        tracker.sd_filename = "helmet_reverse.nc"
        tracker.sd_path = "/sd/gcodes/helmet_reverse.nc"

        # Idle -> Run transition -> job_started
        t_start = parse_status_payload(
            "<Run|MPos:0,0,0|WPos:0,0,5|F:400,400,100|S:12000,12000,100|T:7,-24.0|P:12,5.0,2>"
        )
        assert t_start is not None
        svc._on_live_telemetry(t_start, tracker)
        assert _wait_until(lambda: len(events) == 3)
        assert events[-1]["reason"] == "job_started"
        assert events[-1]["state"] == "Run"
        assert events[-1]["tool"] == 7
        assert events[-1]["target_tool"] == 15
        assert events[-1]["waiting_tool"] is False

        # MUST NOT TRIGGER: 20 routine cutting progress ticks (lines, pct, elapsed, wpos, rpm, <0.4% float ov) + SD blocks
        count_before_ticks = len(events)
        for step in range(1, 21):
            ln = 12 + step * 2
            pct = 5.0 + step * 1.8
            elap = 2.0 + step * 3.0
            telem_tick = parse_status_payload(
                f"<Run|MPos:{step},1,2|WPos:{step * 0.5:.2f},-1.2,-0.3|F:400,400,100.2|"
                f"S:{11980 + step},12000,99.8|T:7,-24.0|P:{ln},{pct:.1f},{elap:.0f}>"
            )
            assert telem_tick is not None
            svc._on_live_telemetry(telem_tick, tracker)

        # Simulate SD block progress updates -> MUST NOT trigger
        with svc._lock:
            svc._sd_transfer_progress.active = True
            svc._sd_transfer_progress.done_blocks = 3
            svc._sd_transfer_progress.total_blocks = 10
        svc._notify_listeners()
        with svc._lock:
            svc._sd_transfer_progress.active = False
        svc._notify_listeners()

        # MUST NOT TRIGGER: mid-cut CoinCAM upload returning cached_only=True
        nc_staged = _make_sample_nc("Helmet Reverse Staged", tool1=7, tool2=15, lines_per_op=55)
        r_load_cached = client.post(
            "/api/monitor/load-nc",
            json={
                "filename": "helmet_reverse.nc",
                "content": nc_staged,
                "source": "coincam",
                "select": True,
            },
        )
        assert r_load_cached.status_code == 200
        assert r_load_cached.json()["cached_only"] is True

        time.sleep(0.12)
        assert len(events) == count_before_ticks, f"Unexpected chatter during ticks/cached_only: {events[count_before_ticks:]}"

        # Run -> Tool transition -> tool_change with waiting_tool=True
        t_tool = parse_status_payload(
            "<Tool|MPos:0,0,15|WPos:0,0,15|F:0,400,100|S:0,0,100|T:7,-24.0,15|P:60,52.0,75>"
        )
        assert t_tool is not None
        svc._on_live_telemetry(t_tool, tracker)
        assert _wait_until(lambda: len(events) == count_before_ticks + 1)
        assert events[-1]["reason"] == "tool_change"
        assert events[-1]["state"] == "Tool"
        assert events[-1]["tool"] == 7
        assert events[-1]["target_tool"] == 15
        assert events[-1]["waiting_tool"] is True

        # Tool -> Run after swap to T15 -> state_change
        t_resumed = parse_status_payload(
            "<Run|MPos:0,0,1|WPos:0,0,-0.15|F:320,320,100|S:12000,12000,100|T:15,-21.5|P:68,58.0,90>"
        )
        assert t_resumed is not None
        svc._on_live_telemetry(t_resumed, tracker)
        assert _wait_until(lambda: len(events) == count_before_ticks + 2)
        assert events[-1]["reason"] == "state_change"
        assert events[-1]["state"] == "Run"
        assert events[-1]["tool"] == 15
        assert events[-1]["waiting_tool"] is False

        # Rapid burst of 6 feed override updates within 30ms -> leading + 1 coalesced trailing (non-spamming!)
        ov_base = len(events)
        for ov_pct in (110, 115, 120, 125, 130, 135):
            t_ov = parse_status_payload(
                f"<Run|MPos:0,0,1|WPos:0,0,-0.15|F:320,320,{ov_pct}|S:12000,12000,100|T:15,-21.5|P:70,60.0,95>"
            )
            assert t_ov is not None
            svc._on_live_telemetry(t_ov, tracker)
        assert _wait_until(lambda: len(events) >= ov_base + 2, timeout_sec=1.2)
        time.sleep(0.15)
        ov_events = events[ov_base:]
        assert 1 <= len(ov_events) <= 2
        assert all(e["reason"] == "override_change" for e in ov_events)

        # Run -> Idle at >= 99% -> job_completed (also promotes staged bridge job cleanly)
        done_base = len(events)
        t_done = parse_status_payload(
            "<Idle|MPos:0,0,5|WPos:0,0,5|F:0,0,135|S:0,0,100|T:15,-21.5|P:118,100.0,160>"
        )
        assert t_done is not None
        svc._on_live_telemetry(t_done, tracker)
        assert _wait_until(lambda: len(events) >= done_base + 1)
        assert events[-1]["reason"] == "job_completed"
        assert events[-1]["state"] == "Idle"

        # Clear P: field as Z1 sits Idle ready for next run
        t_idle_ready = parse_status_payload(
            "<Idle|MPos:0,0,5|WPos:0,0,5|F:0,0,135|S:0,0,100|T:3,-21.5>"
        )
        assert t_idle_ready is not None
        svc._on_live_telemetry(t_idle_ready, tracker)
        assert _wait_until(lambda: len(events) >= done_base + 2)

        # Same-name reload when selected via load-nc while Idle -> job_reloaded
        reload_base = len(events)
        nc_v3 = _make_sample_nc("Helmet Reverse V3", tool1=3, tool2=9, lines_per_op=45)
        r_reload = client.post(
            "/api/monitor/load-nc",
            json={
                "filename": "helmet_reverse.nc",
                "content": nc_v3,
                "source": "upload",
                "select": True,
            },
        )
        assert r_reload.status_code == 200
        assert r_reload.json()["cached_only"] is False
        assert _wait_until(lambda: len(events) == reload_base + 1)
        assert events[-1]["reason"] == "job_reloaded"
        assert events[-1]["job"] == "helmet_reverse.nc"
        assert events[-1]["target_tool"] == 9

        # Re-selecting the already-active job via select-job -> job_reloaded
        assert client.post("/api/monitor/select-job", json={"filename": "helmet_reverse.nc"}).status_code == 200
        assert _wait_until(lambda: len(events) == reload_base + 2)
        assert events[-1]["reason"] == "job_reloaded"

        # Demo mode SD download & reload-nc on the same active job -> job_reloaded
        pre_demo_cnt = len(events)
        svc.start_demo(speed_mult=0.05)
        assert _wait_until(lambda: len(events) >= pre_demo_cnt + 1 and events[-1]["mode"] == "demo")
        sd_reload_base = len(events)
        r_sd_dl = client.post(
            "/api/monitor/sd-download",
            json={"path": "/sd/gcodes/helmet_reverse.nc", "select": True},
        )
        assert r_sd_dl.status_code == 200
        assert _wait_until(lambda: len(events) == sd_reload_base + 1)
        assert events[-1]["reason"] == "job_reloaded"

        r_sd_rel = client.post(
            "/api/monitor/reload-nc",
            json={"path": "/sd/gcodes/helmet_reverse.nc", "select": True, "wait_sec": 1.5},
        )
        assert r_sd_rel.status_code == 200
        assert _wait_until(lambda: len(events) == sd_reload_base + 2)
        assert events[-1]["reason"] == "job_reloaded"

        # Verify strict seq monotonicity across the entire lifecycle
        seqs = [int(e["seq"]) for e in events]
        assert seqs == list(range(1, len(events) + 1))
    finally:
        svc.shutdown()


def test_same_name_sd_verify_mismatch_triggers_job_reloaded(tmp_path: Path) -> None:
    """Verify automatic 4-chunk SD prefix mismatch replacement emits `reason == 'job_reloaded'`."""
    nc_old = _make_sample_nc("Coin Relief Old", tool1=1, tool2=2, lines_per_op=40).encode("utf-8")
    nc_new = _make_sample_nc("Coin Relief Edited", tool1=1, tool2=4, lines_per_op=65).encode("utf-8")

    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.bind(("127.0.0.1", 0))
    server_sock.listen(4)
    z1_port = server_sock.getsockname()[1]
    stop_srv = threading.Event()

    def _mock_z1_server() -> None:
        server_sock.settimeout(0.2)
        while not stop_srv.is_set():
            try:
                conn, _ = server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(0.2)
                dec = FrameStreamDecoder()
                sent_blocks = 0
                total_blocks = max(1, (len(nc_new) + FILE_BLOCK_BYTES - 1) // FILE_BLOCK_BYTES)
                while not stop_srv.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    for frame in dec.feed(chunk):
                        if frame.ptype == 0xA1 and frame.payload == b"?":
                            conn.sendall(
                                build_frame(
                                    PTYPE_STATUS_RES,
                                    b"<Idle|MPos:0,0,0|WPos:0,0,5|F:0,0,100|S:0,0,100|T:1,-20.0>",
                                )
                            )
                        elif frame.ptype == PTYPE_CTRL_MULTI and frame.payload == b"progress":
                            conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"Not currently playing\n"))
                        elif frame.ptype == PTYPE_FILE_START:
                            md5_hex = hashlib.md5(nc_new).hexdigest().encode("ascii")
                            conn.sendall(build_frame(PTYPE_FILE_MD5, md5_hex))
                        elif frame.ptype == PTYPE_FILE_VIEW:
                            conn.sendall(
                                build_frame(
                                    PTYPE_FILE_VIEW,
                                    struct.pack(">IH", total_blocks, FILE_BLOCK_BYTES),
                                )
                            )
                        elif frame.ptype == PTYPE_FILE_DATA and len(frame.payload) >= 4:
                            (blk_seq,) = struct.unpack(">I", frame.payload[:4])
                            off = (blk_seq - 1) * FILE_BLOCK_BYTES
                            sl = nc_new[off : off + FILE_BLOCK_BYTES]
                            conn.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", blk_seq) + sl))
                        elif frame.ptype == PTYPE_FILE_END:
                            conn.sendall(build_frame(PTYPE_FILE_END, b"ok\r\n"))

    srv_thread = threading.Thread(target=_mock_z1_server, daemon=True)
    srv_thread.start()

    reasons: List[Tuple[str, Dict[str, object]]] = []
    r_lock = threading.Lock()

    def _on_udp(data: bytes, addr: Tuple[str, int]) -> None:
        if addr != ("255.255.255.255", 8422) and not addr[0].endswith(".255"):
            return
        doc = json.loads(data.decode("utf-8"))
        with r_lock:
            if not reasons or reasons[-1][1]["seq"] != doc["seq"]:
                reasons.append((str(doc["reason"]), doc))

    svc = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "uploads_sd",
        auto_sd_download=True,
        udp_sender=_on_udp,
        notify_repeat_delay_sec=0.0,
    )
    try:
        svc.register_gcode("coin_relief.nc", nc_old, source="sd_download", select=True, persist=True)
        assert _wait_until(lambda: any(r == "job_loaded" for r, _ in reasons))

        svc.connect("127.0.0.1", z1_port, auto_reconnect=False)
        assert _wait_until(lambda: any(r == "job_reloaded" for r, _ in reasons), timeout_sec=4.0)
        reload_doc = [doc for r, doc in reasons if r == "job_reloaded"][-1]
        assert reload_doc["job"] == "coin_relief.nc"
        assert reload_doc["target_tool"] == 4
    finally:
        svc.shutdown()
        stop_srv.set()
        server_sock.close()


def test_real_loopback_udp_socket_delivery_dedup_and_restart(tmp_path: Path) -> None:
    """End-to-end real OS `SOCK_DGRAM` loopback delivery, 180ms repeat dedup, and new-boot restart."""
    rx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx_sock.bind(("127.0.0.1", 0))
    rx_sock.settimeout(0.05)
    ephemeral_port = rx_sock.getsockname()[1]

    raw_packets: List[Tuple[float, Dict[str, object]]] = []
    deduped_events: List[Dict[str, object]] = []
    stop_rx = threading.Event()

    def _pendant_udp_receiver() -> None:
        last_boot = ""
        last_seq = 0
        while not stop_rx.is_set():
            try:
                data, _sender = rx_sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            assert len(data) <= 220
            doc = json.loads(data.decode("utf-8"))
            if doc.get("z1_event") != 1:
                continue
            raw_packets.append((time.monotonic(), doc))
            boot = str(doc.get("boot") or "")
            seq = int(doc.get("seq") or 0)
            if seq > 0 and (boot != last_boot or seq > last_seq):
                last_boot = boot
                last_seq = seq
                deduped_events.append(doc)

    rx_thread = threading.Thread(target=_pendant_udp_receiver, daemon=True)
    rx_thread.start()

    svc1 = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "u_loop1",
        enable_lan_notify=True,
        enable_subnet_broadcast=False,
        notify_repeat_delay_sec=0.18,
    )
    svc2: Optional[MonitorService] = None
    try:
        svc1.register_gcode("second_job.nc", _make_sample_nc("Second Job"), select=False, persist=False)
        client1 = TestClient(create_app(service=svc1, enable_displays=False))

        # Companion registers its UDP listener port via X-Z1-Notify-Port header
        r_sum = client1.get(
            "/api/monitor/summary",
            headers={"X-Z1-UI": "0", "X-Z1-Notify-Port": str(ephemeral_port)},
        )
        assert r_sum.status_code == 200

        # 1. Switch job -> instant (<100ms) UDP wakeup + 180ms repeat
        t_trigger = time.monotonic()
        assert client1.post("/api/monitor/select-job", json={"filename": "second_job.nc"}).status_code == 200
        assert _wait_until(lambda: len(deduped_events) == 1, timeout_sec=0.5)
        wakeup_latency_ms = (raw_packets[0][0] - t_trigger) * 1000.0
        assert wakeup_latency_ms < 250.0
        assert deduped_events[0]["reason"] == "job_loaded"
        assert deduped_events[0]["seq"] == 1
        assert deduped_events[0]["job"] == "second_job.nc"

        # Wait for the 180ms repeat packet and verify deduplication kept deduped_events == 1
        assert _wait_until(lambda: len(raw_packets) >= 2, timeout_sec=1.0)
        assert len(deduped_events) == 1
        assert raw_packets[0][1] == raw_packets[1][1]

        # 2. Demo start -> jump_next_tool -> stop -> seq 2, 3, 4
        assert client1.post("/api/monitor/demo", json={"action": "start", "speed_mult": 0.1}).status_code == 200
        assert client1.post("/api/monitor/demo", json={"action": "jump_next_tool"}).status_code == 200
        assert client1.post("/api/monitor/demo", json={"action": "stop"}).status_code == 200
        assert _wait_until(lambda: len(deduped_events) == 4, timeout_sec=1.0)
        assert [int(e["seq"]) for e in deduped_events] == [1, 2, 3, 4]
        assert deduped_events[2]["reason"] == "tool_change"
        assert deduped_events[2]["waiting_tool"] is True
        boot1 = str(deduped_events[0]["boot"])
        svc1.shutdown()

        # 3. Simulate z1-monitor server restart (new boot ID, seq resets to 1 -> client accepts seq=1!)
        svc2 = MonitorService(
            start_discovery=False,
            uploads_dir=tmp_path / "u_loop2",
            loopback_target=("127.0.0.1", ephemeral_port),
            notify_repeat_delay_sec=0.05,
        )
        assert svc2.notify_boot_id != boot1
        svc2.register_gcode("after_restart.nc", _make_sample_nc("After Restart"), select=True, persist=False)
        assert _wait_until(lambda: len(deduped_events) == 5, timeout_sec=1.0)
        assert deduped_events[4]["boot"] == svc2.notify_boot_id
        assert deduped_events[4]["seq"] == 1
        assert deduped_events[4]["reason"] == "job_loaded"
    finally:
        svc1.shutdown()
        if svc2 is not None:
            svc2.shutdown()
        stop_rx.set()
        rx_sock.close()
