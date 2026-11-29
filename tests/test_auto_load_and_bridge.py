from __future__ import annotations

import hashlib
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Dict, List, Optional

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from z1_monitor.core.protocol import (
    ConsoleLineAssembler,
    FILE_BLOCK_BYTES,
    FRAME_PROGRESS_CMD,
    FrameStreamDecoder,
    MakeraFrame,
    MakeraZ1TcpMonitorClient,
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
    PoliteCoexistenceTracker,
    ProgressReply,
    Z1TransferError,
    Z1TransferRejectedError,
    build_frame,
    parse_progress_line,
    parse_status_payload,
)
from z1_monitor.core.router import create_core_monitor_router
from z1_monitor.core.service import MonitorService
from z1_monitor.router import create_monitor_router

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CACHE_DIR = REPO_ROOT / ".z1_monitor_cache"


def _snapshot_cache_dir(cache_dir: Path) -> Dict[str, bytes]:
    if not cache_dir.exists():
        return {}
    out: Dict[str, bytes] = {}
    for p in sorted(cache_dir.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(cache_dir))] = p.read_bytes()
    return out


@pytest.fixture(autouse=True)
def isolated_z1_monitor_cache(tmp_path: Path, monkeypatch: pytest.TempPatching):
    before = _snapshot_cache_dir(REAL_CACHE_DIR)
    monkeypatch.setenv("Z1_MONITOR_CACHE_DIR", str(tmp_path / "isolated_cache_env"))
    yield
    after = _snapshot_cache_dir(REAL_CACHE_DIR)
    assert after == before, "Tests MUST NEVER modify .z1_monitor_cache!"


def _make_sample_nc(title: str, move_lines: int = 20, crlf: bool = False) -> bytes:
    lines = [
        "; CoinCAM G-code Export",
        f"; Program  : {title}",
        ";@MKR|TOOL|number=1|diameter=3.175|name=3.175mm Flat Endmill",
        ";@MKR|TOOLPATH|number=1|tool_number=1|name=Roughing Pass",
        "G21 G90 G17",
        "T1 M6",
        "S12000 M3",
        ";@MKR|TOOLPATH_START|toolpath_number=1",
        "G0 X0.000 Y0.000 Z5.000",
        "G1 Z-0.200 F200.0",
    ]
    for idx in range(move_lines):
        lines.append(f"G1 X{float(idx % 15):.3f} Y{float(idx // 15):.3f} Z-0.200 F500.0")
    lines.extend(["G0 Z5.000", "M5", "M30"])
    sep = "\r\n" if crlf else "\n"
    return (sep.join(lines) + sep).encode("utf-8")


# =============================================================================
# 1. Protocol: Progress Size Parsing, Back-to-Back Regression & Bare E_STATES
# =============================================================================


def test_protocol_progress_size_back_to_back_and_e_states() -> None:
    # 1A. parse_progress_line Size:<int> parsing
    p_open = parse_progress_line("File opened:/sd/gcodes/coin\x01obverse.nc Size:49152")
    assert p_open is not None
    assert p_open.playing is True
    assert p_open.sd_path == "/sd/gcodes/coin obverse.nc"
    assert p_open.filename == "coin obverse.nc"
    assert p_open.size_bytes == 49152

    p_open_comma = parse_progress_line("File opened: /sd/gcodes/sub/part_b.nc, Size: 8192")
    assert p_open_comma is not None
    assert p_open_comma.sd_path == "/sd/gcodes/sub/part_b.nc"
    assert p_open_comma.filename == "part_b.nc"
    assert p_open_comma.size_bytes == 8192

    p_prog = parse_progress_line(
        "file: /sd/gcodes/coin obverse.nc, 25.0 % complete, elapsed time: 00:00:40, est time: 00:02:00"
    )
    assert p_prog is not None and p_prog.size_bytes is None

    # 1B. PoliteCoexistenceTracker sd_size_bytes lifecycle + back-to-back job regression
    tracker = PoliteCoexistenceTracker(poll_silence_sec=2.0, progress_min_interval_sec=5.0)
    console = ConsoleLineAssembler()
    tracker.reset(now_mono=0.0)

    # Passive File opened sets sd_filename, sd_path, sd_size_bytes
    _, prog1, _ = tracker.on_frame(
        MakeraFrame(PTYPE_NORMAL_INFO, b"File opened:/sd/gcodes/job_alpha.nc Size:12345\n"),
        console,
        now_mono=1.0,
    )
    assert prog1 is not None and prog1.size_bytes == 12345
    assert tracker.sd_filename == "job_alpha.nc"
    assert tracker.sd_path == "/sd/gcodes/job_alpha.nc"
    assert tracker.sd_size_bytes == 12345

    # Subsequent `file:` line for the SAME filename without Size preserves sd_size_bytes
    tracker.on_frame(
        MakeraFrame(
            PTYPE_NORMAL_INFO,
            b"file: /sd/gcodes/job_alpha.nc, 50.0 % complete, elapsed time: 00:01:20\n",
        ),
        console,
        now_mono=2.0,
    )
    assert tracker.sd_size_bytes == 12345

    # Active cut progresses to line 240, 78.5%, 110s
    tracker.on_frame(
        MakeraFrame(
            PTYPE_STATUS_RES,
            b"<Run|MPos:0,0,0|WPos:1,2,-0.3|F:500,500,100|S:12000,12000,100|T:1,0,-1|P:240,78.5,110>",
        ),
        console,
        now_mono=3.0,
    )
    assert tracker.sd_filename == "job_alpha.nc"
    assert FRAME_PROGRESS_CMD not in tracker.next_outbound_frames(now_mono=3.1)

    # Minor <Time:...> jitter (110s -> 108s) MUST NOT falsely trigger back-to-back reset
    tracker.on_frame(
        MakeraFrame(
            PTYPE_STATUS_RES,
            b"<Run|MPos:0,0,0|WPos:1,2,-0.3|F:500,500,100|S:12000,12000,100|T:1,0,-1|P:241,78.8,108>",
        ),
        console,
        now_mono=4.0,
    )
    assert tracker.sd_filename == "job_alpha.nc"
    assert tracker.sd_size_bytes == 12345
    assert tracker.need_progress_query is False

    # Back-to-back Job 2 starts WITHOUT any Idle poll in between (P regresses to line 8, 2.5%, 3s)!
    tracker.on_frame(
        MakeraFrame(
            PTYPE_STATUS_RES,
            b"<Run|MPos:0,0,0|WPos:0,0,2.0|F:400,400,100|S:12000,12000,100|T:1,0,-1|P:8,2.5,3>",
        ),
        console,
        now_mono=10.0,
    )
    assert tracker.sd_filename is None
    assert tracker.sd_path is None
    assert tracker.sd_size_bytes is None
    assert tracker.need_progress_query is True

    tx_frames = tracker.next_outbound_frames(now_mono=10.1)
    assert FRAME_PROGRESS_CMD in tx_frames
    # Invariant: 0xA2 `progress` payload has ZERO \r or \n
    assert b"\r" not in b"progress" and b"\n" not in b"progress"
    assert FRAME_PROGRESS_CMD == build_frame(PTYPE_CTRL_MULTI, b"progress")

    # Reply with Job 2 `file:` (no Size) -> sd_filename updates, sd_size_bytes stays None
    tracker.on_frame(
        MakeraFrame(
            PTYPE_NORMAL_INFO,
            b"file: /sd/gcodes/job_beta.nc, 4.0 % complete, elapsed time: 00:00:05\n",
        ),
        console,
        now_mono=10.2,
    )
    assert tracker.sd_filename == "job_beta.nc"
    assert tracker.sd_path == "/sd/gcodes/job_beta.nc"
    assert tracker.sd_size_bytes is None

    # 1C. Bare 0x90 `E_STATES` (even WITHOUT trailing newline) aborts immediately with Z1TransferRejectedError
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop_evt = threading.Event()
    rx_cmds: List[bytes] = []

    def _e_states_peer() -> None:
        srv.settimeout(3.0)
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            srv.close()
            return
        dec = FrameStreamDecoder()
        try:
            with conn:
                conn.settimeout(0.2)
                while not stop_evt.is_set():
                    try:
                        data = conn.recv(4096)
                        if not data:
                            break
                    except socket.timeout:
                        continue
                    for fr in dec.feed(data):
                        if fr.ptype in (PTYPE_CTRL_MULTI, PTYPE_FILE_START):
                            rx_cmds.append(fr.payload)
                            # Bare E_STATES with NO newline!
                            conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"E_STATES"))
        finally:
            srv.close()

    t = threading.Thread(target=_e_states_peer, daemon=True)
    t.start()
    cli = MakeraZ1TcpMonitorClient()
    try:
        cli.connect("127.0.0.1", port=port, auto_reconnect=False)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and not cli.connected:
            time.sleep(0.02)
        assert cli.connected is True

        t0 = time.monotonic()
        with pytest.raises(Z1TransferRejectedError, match="E_STATES"):
            cli.list_sd_files("/sd/gcodes", timeout_sec=6.0, max_attempts=3)
        assert (time.monotonic() - t0) < 1.5  # Immediate abort, zero retry/timeout stall!
        assert rx_cmds == [b"ls -s /sd/gcodes"]

        t1 = time.monotonic()
        with pytest.raises(Z1TransferRejectedError, match="E_STATES"):
            cli.download_sd_file("/sd/gcodes/locked.nc", header_timeout_sec=6.0, max_attempts=3)
        assert (time.monotonic() - t1) < 1.5
        assert len(rx_cmds) == 2
    finally:
        stop_evt.set()
        cli.disconnect()
        t.join(timeout=2.0)


# =============================================================================
# 2. Feature 2: CoinCAM Bridge Auto-Export Caching Without Clobbering Active Cut
# =============================================================================


def test_bridge_auto_export_caching_and_staging_guards(tmp_path: Path) -> None:
    uploads_dir = tmp_path / "bridge_uploads"
    svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir, auto_sd_download=False)
    app = FastAPI()
    app.include_router(create_monitor_router(svc))
    client = TestClient(app)

    try:
        obv_crlf = _make_sample_nc("Roman Denarius - OBVERSE", move_lines=30, crlf=True)
        rev_lf = _make_sample_nc("Roman Denarius - REVERSE", move_lines=25, crlf=False)
        obv_v2 = _make_sample_nc("Roman Denarius - OBVERSE V2", move_lines=55, crlf=False)

        # 2A. Exact raw_bytes & raw_size_bytes preservation when bytes are registered
        svc.register_gcode("denarius_obverse.nc", obv_crlf, source="upload", select=True, persist=True)
        raw_pair = svc.get_job_raw("denarius_obverse.nc")
        assert raw_pair is not None and raw_pair[1] == obv_crlf
        assert (uploads_dir / "denarius_obverse.nc").read_bytes() == obv_crlf

        # 2B. Disconnected / Idle standby: bridge export (`nc_text` alias) selects immediately (`cached_only=False`)
        r_idle_exp = client.post(
            "/api/monitor/load-nc",
            json={
                "filename": "idle_selected.nc",
                "nc_text": rev_lf.decode("utf-8"),
                "source": "coincam",
                "select": True,
            },
        )
        assert r_idle_exp.status_code == 200
        j_idle = r_idle_exp.json()
        assert j_idle["cached_only"] is False
        assert j_idle["loaded_filename"] == "idle_selected.nc"
        assert j_idle["job"]["filename"] == "idle_selected.nc"

        # 2C. Start ongoing Demo cut on `denarius_obverse.nc`
        assert svc.select_job("denarius_obverse.nc") is True
        svc.start_demo(speed_mult=0.01)
        svc.demo_seek_pct(40.0)
        svc.demo_pause(paused=True)  # Paused mid-cut at 40% IS an ongoing active job!

        st_before = client.get("/api/monitor/status").json()
        orig_total_lines = st_before["job"]["total_lines"]
        assert st_before["job"]["filename"] == "denarius_obverse.nc"

        # Different-filename bridge export (`denarius_reverse.nc`) caches WITHOUT switching active job
        r_diff = client.post(
            "/api/monitor/load-nc",
            json={
                "filename": "denarius_reverse.nc",
                "content": rev_lf.decode("utf-8"),
                "source": "coincam",
                "select": True,
            },
        )
        assert r_diff.status_code == 200
        j_diff = r_diff.json()
        assert j_diff["cached_only"] is True
        assert j_diff["loaded_filename"] == "denarius_reverse.nc"
        assert j_diff["job"]["filename"] == "denarius_obverse.nc"
        assert (uploads_dir / "denarius_reverse.nc").is_file()
        reg_names = {j["filename"] for j in j_diff["registered_jobs"]}
        assert "denarius_reverse.nc" in reg_names

        # Same-filename mid-cut bridge re-export (`denarius_obverse.nc` V2) stages WITHOUT mutating active timeline!
        r_same = client.post(
            "/api/monitor/load-nc",
            json={
                "filename": "denarius_obverse.nc",
                "content": obv_v2.decode("utf-8"),
                "source": "coincam",
                "select": True,
            },
        )
        assert r_same.status_code == 200
        j_same = r_same.json()
        assert j_same["cached_only"] is True
        assert j_same["loaded_filename"] == "denarius_obverse.nc"
        assert j_same["job"]["filename"] == "denarius_obverse.nc"
        assert j_same["job"]["title"] == "Roman Denarius - OBVERSE"
        assert j_same["job"]["total_lines"] == orig_total_lines
        assert (uploads_dir / "denarius_obverse.nc").read_bytes() == obv_v2

        # Finish the ongoing Demo cut (`seek_pct(100.0)` -> Idle) -> staged V2 promotes automatically!
        svc.demo_seek_pct(100.0)
        st_promoted = client.get("/api/monitor/status").json()
        assert st_promoted["job"]["filename"] == "denarius_obverse.nc"
        assert st_promoted["job"]["title"] == "Roman Denarius - OBVERSE V2"
        assert st_promoted["job"]["total_lines"] > orig_total_lines

        # Explicit `force_select=True` overrides mid-cut guard even during active cut (multipart test)
        svc.start_demo(speed_mult=0.01)
        r_force = client.post(
            "/api/monitor/load-nc",
            data={"source": "coincam", "select": "true", "force_select": "true"},
            files={"file": ("denarius_reverse.nc", rev_lf, "text/plain")},
        )
        assert r_force.status_code == 200
        j_force = r_force.json()
        assert j_force["cached_only"] is False
        assert j_force["job"]["filename"] == "denarius_reverse.nc"
        svc.stop_demo()

        # 2D. Unloaded live match exception: Live Z1 cutting `unloaded_live.nc` -> CoinCAM export pairs immediately!
        unloaded_nc = _make_sample_nc("Live Matched Export", move_lines=22)
        with svc._lock:
            svc._live_mode = True
            svc.tcp_client.connected = True
            svc._live_sd_filename = "unloaded_live.nc"
            svc._live_telem = parse_status_payload(
                b"<Run|MPos:0,0,0|WPos:1,1,-0.2|F:400,400,100|S:12000,12000,100|T:1,0,-1|P:12,35.0,18>"
            ) or svc._live_telem

        st_unmatched = client.get("/api/monitor/status").json()
        assert st_unmatched["job"]["loaded"] is False

        r_pair = client.post(
            "/api/monitor/load-nc",
            json={
                "filename": "unloaded_live.nc",
                "content": unloaded_nc.decode("utf-8"),
                "source": "coincam",
                "select": True,
            },
        )
        assert r_pair.status_code == 200
        j_pair = r_pair.json()
        assert j_pair["cached_only"] is False
        assert j_pair["job"]["loaded"] is True
        assert j_pair["job"]["filename"] == "unloaded_live.nc"
        assert j_pair["job"]["title"] == "Live Matched Export"
    finally:
        with svc._lock:
            svc.tcp_client.connected = False
        svc.shutdown()


# =============================================================================
# 3. Feature 1: Auto-Load Cache First (Memory + Disk) & Background SD Download
# =============================================================================


def test_auto_load_cache_first_then_sd_download_and_mismatch_recovery(tmp_path: Path) -> None:
    uploads_dir = tmp_path / "auto_uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)

    # Pre-seed disk cache ONLY (not in memory `_jobs`) with `disk_cached_crest.nc`
    disk_nc_bytes = _make_sample_nc("Disk Cached Crest", move_lines=35)
    (uploads_dir / "Disk_Cached_Crest.nc").write_bytes(disk_nc_bytes)

    # SD-only files served by mock Z1 TCP :2222 server
    sd_sub_bytes = _make_sample_nc("Subfolder Auto Pulled Relief", move_lines=45)
    sd_updated_same_name_bytes = _make_sample_nc("Updated Larger Relief V2", move_lines=90)
    stale_local_same_name_bytes = _make_sample_nc("Stale Short Relief V1", move_lines=10)

    sd_files: Dict[str, bytes] = {
        "/sd/gcodes/sub/auto_pulled.nc": sd_sub_bytes,
        "/sd/gcodes/same_name_job.nc": sd_updated_same_name_bytes,
    }

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    port = srv.getsockname()[1]

    stop_evt = threading.Event()
    rx_lock = threading.Lock()
    file_starts: List[str] = []
    state_Lock_payload = {
        "status": b"<Idle|MPos:0,0,0|WPos:0,0,5|F:0,0,100|S:0,0,100|T:1,0,-1>",
        "progress": b"Not currently playing\n",
        "reject_paths": set(),
        "stall_paths": set(),
    }
    active_conn: List[socket.socket] = []

    def _mock_z1() -> None:
        srv.settimeout(0.25)
        try:
            while not stop_evt.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                dec = FrameStreamDecoder()
                dl_buf = b""
                with conn:
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.settimeout(0.15)
                    with rx_lock:
                        active_conn[:] = [conn]
                        init_st = state_Lock_payload["status"]
                    conn.sendall(build_frame(PTYPE_STATUS_RES, init_st))
                    while not stop_evt.is_set():
                        try:
                            chunk = conn.recv(4096)
                            if not chunk:
                                break
                        except socket.timeout:
                            continue
                        except OSError:
                            break
                        for fr in dec.feed(chunk):
                            if fr.ptype == PTYPE_CTRL_SINGLE and fr.payload == b"?":
                                with rx_lock:
                                    cur_st = state_Lock_payload["status"]
                                conn.sendall(build_frame(PTYPE_STATUS_RES, cur_st))
                            elif fr.ptype == PTYPE_CTRL_MULTI and fr.payload == b"progress":
                                with rx_lock:
                                    cur_pr = state_Lock_payload["progress"]
                                conn.sendall(build_frame(PTYPE_NORMAL_INFO, cur_pr))
                            elif fr.ptype == PTYPE_FILE_START:
                                cmd = fr.payload.decode("utf-8", errors="replace").strip()
                                req_p = cmd.split(" ", 1)[1] if cmd.startswith("download ") else cmd
                                with rx_lock:
                                    file_starts.append(req_p)
                                    is_rej = req_p in state_Lock_payload["reject_paths"]
                                    is_stall = req_p in state_Lock_payload["stall_paths"]
                                if is_rej:
                                    conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"E_STATES"))
                                elif is_stall:
                                    continue
                                elif req_p in sd_files:
                                    dl_buf = sd_files[req_p]
                                    md5_hex = hashlib.md5(dl_buf).hexdigest().encode("ascii")
                                    conn.sendall(build_frame(PTYPE_FILE_MD5, md5_hex))
                                else:
                                    conn.sendall(build_frame(PTYPE_FILE_CAN, b"File not found"))
                            elif fr.ptype == PTYPE_FILE_VIEW:
                                n_blk = max(1, (len(dl_buf) + FILE_BLOCK_BYTES - 1) // FILE_BLOCK_BYTES)
                                conn.sendall(
                                    build_frame(PTYPE_FILE_VIEW, struct.pack(">IH", n_blk, FILE_BLOCK_BYTES))
                                )
                            elif fr.ptype == PTYPE_FILE_DATA and len(fr.payload) >= 4:
                                (seq,) = struct.unpack(">I", fr.payload[:4])
                                off = (seq - 1) * FILE_BLOCK_BYTES
                                conn.sendall(
                                    build_frame(
                                        PTYPE_FILE_DATA,
                                        struct.pack(">I", seq) + dl_buf[off : off + FILE_BLOCK_BYTES],
                                    )
                                )
                            elif fr.ptype == PTYPE_FILE_END:
                                conn.sendall(build_frame(PTYPE_FILE_END, b"ok\r\n"))
        finally:
            srv.close()

    peer_t = threading.Thread(target=_mock_z1, daemon=True)
    peer_t.start()

    svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir, auto_sd_download=True)
    try:
        svc.connect("127.0.0.1", port=port, auto_reconnect=False)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not svc.tcp_client.connected:
            time.sleep(0.02)
        assert svc.tcp_client.connected is True

        def _push_machine_frames(*frames: bytes) -> None:
            with rx_lock:
                sock = active_conn[0]
            for raw in frames:
                sock.sendall(raw)

        # 3A. Step A Disk Cache Hit: machine opens `disk_cached_crest.nc` -> pairs from disk with ZERO 0xB0!
        with rx_lock:
            state_Lock_payload["status"] = (
                b"<Run|MPos:0,0,0|WPos:1,1,-0.2|F:500,500,100|S:12000,12000,100|T:1,0,-1|P:15,25.0,12>"
            )
            state_Lock_payload["progress"] = (
                f"File opened:/sd/gcodes/disk_cached_crest.nc Size:{len(disk_nc_bytes)}\n".encode("utf-8")
            )
        _push_machine_frames(
            build_frame(PTYPE_NORMAL_INFO, state_Lock_payload["progress"]),
            build_frame(PTYPE_STATUS_RES, state_Lock_payload["status"]),
        )

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            st = svc.get_status()
            if st["job"]["filename"] == "Disk_Cached_Crest.nc" and st["job"]["loaded"]:
                break
            time.sleep(0.03)
        assert st["job"]["loaded"] is True
        assert st["job"]["title"] == "Disk Cached Crest"
        assert file_starts == []  # Zero :2222 SD download traffic!

        # 3B. Step B Auto SD Download on Unloaded Subfolder Job (deferred first by Studio SD backoff!)
        svc.tcp_client.tracker.sd_transfer_active_until = time.monotonic() + 0.35
        with rx_lock:
            state_Lock_payload["status"] = (
                b"<Run|MPos:0,0,0|WPos:2,2,-0.2|F:500,500,100|S:12000,12000,100|T:1,0,-1|P:18,30.0,20>"
            )
            state_Lock_payload["progress"] = (
                b"file: /sd/gcodes/sub/auto_pulled.nc, 30.0 % complete, elapsed time: 00:00:20\n"
            )
        _push_machine_frames(
            build_frame(PTYPE_NORMAL_INFO, state_Lock_payload["progress"]),
            build_frame(PTYPE_STATUS_RES, state_Lock_payload["status"]),
        )
        time.sleep(0.1)
        # Still in 0.35s polite Studio SD backoff -> deferred!
        assert file_starts == []

        # Once backoff expires, poll loop automatically triggers background SD download!
        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            st = svc.get_status()
            if st["job"]["filename"] == "auto_pulled.nc" and st["job"]["loaded"]:
                break
            time.sleep(0.04)
        assert st["job"]["loaded"] is True
        assert st["job"]["source"] == "sd_download"
        assert st["job"]["title"] == "Subfolder Auto Pulled Relief"
        assert file_starts == ["/sd/gcodes/sub/auto_pulled.nc"]

        # Subsequent telemetry ticks MUST NOT re-download in a loop
        for _ in range(4):
            _push_machine_frames(build_frame(PTYPE_STATUS_RES, state_Lock_payload["status"]))
            time.sleep(0.04)
        assert file_starts == ["/sd/gcodes/sub/auto_pulled.nc"]

        # 3C. File Detail Mismatch (same filename `same_name_job.nc`, local stale has ~23 lines, machine at P:65!)
        svc.register_gcode(
            "same_name_job.nc",
            stale_local_same_name_bytes,
            source="upload",
            select=True,
            persist=True,
        )
        stale_tl_lines = svc.get_status()["job"]["total_lines"]
        assert stale_tl_lines < 40

        with rx_lock:
            state_Lock_payload["status"] = (
                b"<Run|MPos:0,0,0|WPos:3,1,-0.2|F:500,500,100|S:12000,12000,100|T:1,0,-1|P:65,62.0,45>"
            )
            state_Lock_payload["progress"] = (
                b"file: /sd/gcodes/same_name_job.nc, 62.0 % complete, elapsed time: 00:00:45\n"
            )
        _push_machine_frames(
            build_frame(PTYPE_NORMAL_INFO, state_Lock_payload["progress"]),
            build_frame(PTYPE_STATUS_RES, state_Lock_payload["status"]),
        )

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            st = svc.get_status()
            if st["job"]["title"] == "Updated Larger Relief V2":
                break
            time.sleep(0.04)
        assert st["job"]["filename"] == "same_name_job.nc"
        assert st["job"]["title"] == "Updated Larger Relief V2"
        assert st["job"]["total_lines"] > 80
        assert file_starts == ["/sd/gcodes/sub/auto_pulled.nc", "/sd/gcodes/same_name_job.nc"]

        # 3D. Z1TransferRejectedError (`E_STATES`) during active cut does NOT blind-retry across polls
        with rx_lock:
            state_Lock_payload["reject_paths"].add("/sd/gcodes/busy_cut.nc")
            state_Lock_payload["status"] = (
                b"<Run|MPos:0,0,0|WPos:1,1,-0.2|F:500,500,100|S:12000,12000,100|T:1,0,-1|P:10,15.0,8>"
            )
            state_Lock_payload["progress"] = (
                b"file: /sd/gcodes/busy_cut.nc, 15.0 % complete, elapsed time: 00:00:08\n"
            )
        _push_machine_frames(
            build_frame(PTYPE_NORMAL_INFO, state_Lock_payload["progress"]),
            build_frame(PTYPE_STATUS_RES, state_Lock_payload["status"]),
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and "/sd/gcodes/busy_cut.nc" not in file_starts:
            time.sleep(0.03)
        assert file_starts.count("/sd/gcodes/busy_cut.nc") == 1

        # Send several more Run telemetry frames -> still strictly 1 attempt (no blind-retry!)
        for _ in range(5):
            _push_machine_frames(build_frame(PTYPE_STATUS_RES, state_Lock_payload["status"]))
            time.sleep(0.05)
        assert file_starts.count("/sd/gcodes/busy_cut.nc") == 1
    finally:
        stop_evt.set()
        svc.shutdown()
        peer_t.join(timeout=2.0)


def test_auto_sd_transient_error_exponential_cooldown(tmp_path: Path, monkeypatch: pytest.TempPatching) -> None:
    uploads_dir = tmp_path / "cooldown_uploads"
    svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir, auto_sd_download=True)
    calls: List[int] = []

    def _failing_dl(path: str, select: bool = True, *, max_attempts: int = 3):
        calls.append(max_attempts)
        raise Z1TransferError("Simulated transient socket timeout")

    monkeypatch.setattr(svc, "download_sd_file", _failing_dl)
    try:
        with svc._lock:
            svc._live_mode = True
            svc.tcp_client.connected = True
            svc._live_telem = parse_status_payload(
                b"<Run|MPos:0,0,0|WPos:0,0,-0.1|F:400,400,100|S:12000,12000,100|T:1,0,-1|P:10,20.0,10>"
            ) or svc._live_telem

        tracker = PoliteCoexistenceTracker()
        # Attempt 1 fires with max_attempts=1 and sets 10s backoff
        svc._on_live_progress(
            ProgressReply(playing=True, sd_path="/sd/gcodes/flaky.nc", filename="flaky.nc", pct=20.0),
            tracker,
        )
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and len(calls) < 1:
            time.sleep(0.02)
        time.sleep(0.05)
        assert calls == [1]

        # Immediate tick within 10s cooldown -> suppressed!
        svc._on_live_telemetry(svc._live_telem, tracker)
        time.sleep(0.05)
        assert calls == [1]

        # Fast-forward monotonic cooldowns across attempts 2 and 3, then verify cap at 3 attempts!
        for expected_total in (2, 3):
            with svc._lock:
                cnt, _ = svc._auto_sd_failures["/sd/gcodes/flaky.nc"]
                svc._auto_sd_failures["/sd/gcodes/flaky.nc"] = (cnt, time.monotonic() - 1.0)
            svc._on_live_telemetry(svc._live_telem, tracker)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline and len(calls) < expected_total:
                time.sleep(0.02)
            time.sleep(0.05)
            assert calls == [1] * expected_total

        # Attempt 4 is suppressed even if cooldown timestamp has passed (max 3 per job session)
        with svc._lock:
            cnt, _ = svc._auto_sd_failures["/sd/gcodes/flaky.nc"]
            assert cnt == 3
            svc._auto_sd_failures["/sd/gcodes/flaky.nc"] = (cnt, time.monotonic() - 1.0)
        svc._on_live_telemetry(svc._live_telem, tracker)
        time.sleep(0.08)
        assert len(calls) == 3
    finally:
        with svc._lock:
            svc.tcp_client.connected = False
        svc.shutdown()


# =============================================================================
# 4. request_sd_reload & POST /api/monitor/reload-nc Contract
# =============================================================================


def test_request_sd_reload_and_reload_nc_endpoint(tmp_path: Path) -> None:
    uploads_dir = tmp_path / "reload_uploads"
    svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir, auto_sd_download=False)
    app = FastAPI()
    app.include_router(create_core_monitor_router(svc))
    client = TestClient(app)

    # 4A. Disconnected -> 409; invalid path -> 400
    r_disc = client.post("/api/monitor/reload-nc")
    assert r_disc.status_code == 409
    assert "no-store" in r_disc.headers.get("cache-control", "")

    r_bad = client.post("/api/monitor/reload-nc", json={"path": "../escape.nc"})
    assert r_bad.status_code == 400

    # 4B. Demo mode -> immediate "completed" (on an isolated service so `svc`'s builtin job stays untouched)
    svc_demo = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "demo_reload_uploads",
        auto_sd_download=False,
    )
    try:
        demo_app = FastAPI()
        demo_app.include_router(create_core_monitor_router(svc_demo))
        demo_client = TestClient(demo_app)
        svc_demo.start_demo(speed_mult=0.01)
        r_demo = demo_client.post("/api/monitor/reload-nc", json={"select": True, "wait_sec": 1.5})
        assert r_demo.status_code == 200
        j_demo = r_demo.json()
        assert j_demo["ok"] is True
        assert j_demo["state"] == "completed"
        assert j_demo["filename"] == "coincam_demo_medallion_40mm.nc"
        assert j_demo["status"]["job"]["source"] == "sd_download"
        svc_demo.stop_demo()
    finally:
        svc_demo.shutdown()

    # 4C. Live mode: fast completed reload, slow background "started" + single-flight "in_progress", and 502 error
    fresh_sd_bytes = _make_sample_nc("Fresh Machine SD Reloaded", move_lines=40)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    port = srv.getsockname()[1]

    stop_evt = threading.Event()
    hold_transfer = threading.Event()
    release_transfer = threading.Event()
    entered_block_1 = threading.Event()
    drop_on_view = {"enabled": False}
    dl_requests: List[str] = []

    def _reload_z1_server() -> None:
        srv.settimeout(3.0)
        try:
            while not stop_evt.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                dec = FrameStreamDecoder()
                with conn:
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.settimeout(0.15)
                    conn.sendall(
                        build_frame(
                            PTYPE_STATUS_RES,
                            b"<Idle|MPos:0,0,0|WPos:0,0,5|F:0,0,100|S:0,0,100|T:1,0,-1>",
                        )
                    )
                    while not stop_evt.is_set():
                        try:
                            chunk = conn.recv(4096)
                            if not chunk:
                                break
                        except socket.timeout:
                            continue
                        except OSError:
                            break
                        for fr in dec.feed(chunk):
                            if fr.ptype == PTYPE_FILE_START:
                                cmd = fr.payload.decode("utf-8", errors="replace").strip()
                                req_p = cmd.split(" ", 1)[1] if cmd.startswith("download ") else cmd
                                dl_requests.append(req_p)
                                if drop_on_view["enabled"]:
                                    conn.close()
                                    break
                                md5_hex = hashlib.md5(fresh_sd_bytes).hexdigest().encode("ascii")
                                conn.sendall(build_frame(PTYPE_FILE_MD5, md5_hex))
                            elif fr.ptype == PTYPE_FILE_VIEW:
                                conn.sendall(build_frame(PTYPE_FILE_VIEW, struct.pack(">IH", 1, FILE_BLOCK_BYTES)))
                            elif fr.ptype == PTYPE_FILE_DATA and len(fr.payload) >= 4:
                                (seq,) = struct.unpack(">I", fr.payload[:4])
                                if hold_transfer.is_set():
                                    entered_block_1.set()
                                    release_transfer.wait(timeout=3.0)
                                conn.sendall(
                                    build_frame(PTYPE_FILE_DATA, struct.pack(">I", seq) + fresh_sd_bytes)
                                )
                            elif fr.ptype == PTYPE_FILE_END:
                                conn.sendall(build_frame(PTYPE_FILE_END, b"ok\r\n"))
        finally:
            srv.close()

    peer_t = threading.Thread(target=_reload_z1_server, daemon=True)
    peer_t.start()

    try:
        svc.connect("127.0.0.1", port=port, auto_reconnect=False)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not svc.tcp_client.connected:
            time.sleep(0.02)
        assert svc.tcp_client.connected is True

        # Live connected with ONLY builtin job and no _live_sd_filename -> 409
        svc.select_job("coincam_demo_medallion_40mm.nc")
        r_no_act = client.post("/api/monitor/reload-nc")
        assert r_no_act.status_code == 409

        # Register stale local `active_part.nc` + mark auto-rejected -> reload bypasses cache & clears rejection!
        svc.register_gcode(
            "active_part.nc",
            _make_sample_nc("Stale Local Cached Copy", move_lines=12),
            source="coincam",
            select=True,
            persist=True,
        )
        with svc._lock:
            svc._live_sd_filename = "active_part.nc"
            svc._live_sd_path = "/sd/gcodes/active_part.nc"
            svc._auto_sd_rejected.add(("/sd/gcodes/active_part.nc", "active"))

        r_fast = client.post("/api/monitor/reload-nc", json={"wait_sec": 1.5})
        assert r_fast.status_code == 200
        j_fast = r_fast.json()
        assert j_fast["state"] == "completed"
        assert j_fast["filename"] == "active_part.nc"
        assert j_fast["path"] == "/sd/gcodes/active_part.nc"
        assert j_fast["status"]["job"]["title"] == "Fresh Machine SD Reloaded"
        assert ("/sd/gcodes/active_part.nc", "active") not in svc._auto_sd_rejected

        # Slow transfer (`wait_sec=0.06`) -> returns "started" quickly; concurrent call returns "in_progress"!
        hold_transfer.set()
        release_transfer.clear()
        entered_block_1.clear()
        t_start = time.monotonic()
        r_slow = client.post("/api/monitor/reload-nc", json={"wait_sec": 0.06})
        elapsed = time.monotonic() - t_start
        assert r_slow.status_code == 200
        assert elapsed < 0.8
        j_slow = r_slow.json()
        assert j_slow["state"] == "started"
        assert j_slow["sd_transfer"]["active"] is True
        assert entered_block_1.wait(timeout=2.0)

        # Single-flight second call while transfer is active -> "in_progress" without starting 2nd 0xB0!
        dl_count_before = len(dl_requests)
        r_inprog = client.post("/api/monitor/reload-nc", json={"wait_sec": 1.5})
        assert r_inprog.status_code == 200
        assert r_inprog.json()["state"] == "in_progress"
        assert len(dl_requests) == dl_count_before

        release_transfer.set()
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and svc.get_status()["sd_transfer"]["active"]:
            time.sleep(0.03)
        assert svc.get_status()["sd_transfer"]["active"] is False
        hold_transfer.clear()
    finally:
        release_transfer.set()
        stop_evt.set()
        svc.shutdown()
        peer_t.join(timeout=2.0)


def test_reload_nc_endpoint_maps_transfer_error_to_502(
    tmp_path: Path, monkeypatch: pytest.TempPatching
) -> None:
    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "err_uploads", auto_sd_download=False)
    app = FastAPI()
    app.include_router(create_core_monitor_router(svc))
    client = TestClient(app)

    def _boom(*args, **kwargs):
        raise Z1TransferError("SD block stream timed out")

    monkeypatch.setattr(svc, "download_sd_file", _boom)
    try:
        with svc._lock:
            svc._live_mode = True
            svc.tcp_client.connected = True
            svc._live_sd_filename = "broken.nc"
        r_502 = client.post("/api/monitor/reload-nc", json={"wait_sec": 1.0})
        assert r_502.status_code == 502
        assert r_502.json()["ok"] is False
    finally:
        with svc._lock:
            svc.tcp_client.connected = False
        svc.shutdown()
