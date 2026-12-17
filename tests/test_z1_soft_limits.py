from __future__ import annotations

import hashlib
import json
import socket
import struct
import threading
import time
from typing import Dict, List, Tuple

import pytest
from fastapi.testclient import TestClient

from z1_monitor.app import create_app
from z1_monitor.core.protocol import (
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
    Z1TravelLimits,
    build_frame,
)
from z1_monitor.core.service import MonitorService
from z1_monitor.core.timeline import compute_gcode_preflight_bounds


def _start_mock_z1_server(
    mpos: Tuple[float, float, float] = (-100.0, -100.0, -30.0),
    wpos: Tuple[float, float, float] = (0.0, 0.0, 5.0),
):
    """Minimal mock Makera Z1 TCP server tracking console commands & SD uploads."""
    sd_files: Dict[str, bytes] = {}
    commands_log: List[str] = []
    mock_state = {
        "state": "Idle",
        "mpos": list(mpos),
        "wpos": list(wpos),
    }
    stop_evt = threading.Event()

    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv_sock.bind(("127.0.0.1", 0))
    srv_port = srv_sock.getsockname()[1]
    srv_sock.listen(2)
    srv_sock.settimeout(0.2)

    def _status_frame() -> bytes:
        mx, my, mz = mock_state["mpos"]
        wx, wy, wz = mock_state["wpos"]
        payload = (
            f"<{mock_state['state']}|MPos:{mx:.3f},{my:.3f},{mz:.3f}"
            f"|WPos:{wx:.3f},{wy:.3f},{wz:.3f}|F:0,0,100|S:0,0,100,0,28.0,29.0,0,0,0,0|T:1,0.0>"
        )
        return build_frame(PTYPE_STATUS_RES, payload.encode("utf-8"))

    def _loop() -> None:
        while not stop_evt.is_set():
            try:
                conn, _ = srv_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.1)
            dec = FrameStreamDecoder()
            upload_path: str | None = None
            upload_buf = bytearray()
            upload_blocks = 0
            upload_next_seq = 0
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
                                    conn.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", upload_next_seq)))
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    return srv_sock, srv_port, stop_evt, thread, mock_state, commands_log, sd_files


def _connect_service(svc: MonitorService, port: int) -> None:
    svc.connect("127.0.0.1", port, auto_reconnect=False)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not (svc.tcp_client.connected and svc._live_telem.has_mpos):
        time.sleep(0.02)
    assert svc.tcp_client.connected is True
    assert svc._live_telem.has_mpos is True


def test_preflight_gcode_bounds_g90_g91_g20_g53_and_arcs() -> None:
    """Verify G90/G91, G20 inch scaling, G53 machine moves, and G2/G3 arc cardinal extrema."""
    nc = (
        "; Test preflight parser\n"
        "G21 G90 G54\n"
        "G0 X-10 Y-5 Z5\n"
        "G1 X10 Y5 Z-1.5 F400\n"
        "G3 X10 Y5 I-10 J0\n"  # Full circle centered at (0, 5) with R=10 -> X in [-10, 10], Y in [-5, 15]
        "G91\n"
        "G0 Z3\n"  # Relative +3 from Z=-1.5 -> Z=+1.5 (not > 5)
        "G90\n"
        "G53 G0 Z0\n"  # Direct machine-space retract, must NOT pollute work Z bounds
    )
    b = compute_gcode_preflight_bounds(nc)
    assert b.xmin == pytest.approx(-10.0)
    assert b.xmax == pytest.approx(10.0)
    assert b.ymin == pytest.approx(-5.0)
    assert b.ymax == pytest.approx(15.0)
    assert b.zmin == pytest.approx(-1.5)
    assert b.zmax == pytest.approx(5.0)
    assert b.g53_zmin == pytest.approx(0.0)
    assert b.g53_zmax == pytest.approx(0.0)
    assert b.has_g90 is True
    assert b.has_g91 is True
    assert b.ends_in_g91 is False
    assert b.wcs_codes == ("G54",)

    # Inch mode (G20): X1.0 -> 25.4 mm
    b_in = compute_gcode_preflight_bounds("G20\nG90\nG0 X1.0 Y-2.0 Z0.5\n")
    assert b_in.xmin == pytest.approx(25.4)
    assert b_in.ymin == pytest.approx(-50.8)
    assert b_in.zmax == pytest.approx(12.7)


def test_z1_soft_limits_reject_out_of_bounds_without_probe_and_allow_in_bounds() -> None:
    """
    With auto_z_probe=False (M495 skipped), out-of-bounds jobs on X, Y, or Z must be
    rejected with HTTP 400 BEFORE `play` (and before upload), while in-bounds jobs proceed.
    """
    # WCS offset = MPos - WPos = (-100, -100, -35)
    # Default Makera Z1 soft limits: X [-200, 0], Y [-200, 0], Z [-100, 0]
    srv_sock, srv_port, stop_evt, thread, mock_state, commands_log, _ = _start_mock_z1_server(
        mpos=(-100.0, -100.0, -30.0),
        wpos=(0.0, 0.0, 5.0),
    )
    svc = MonitorService(start_discovery=False)
    app = create_app(service=svc, enable_displays=False)
    try:
        with TestClient(app) as client:
            _connect_service(svc, srv_port)

            # 1. In-bounds coin subset with auto_z_probe=False -> proceeds and sends `play`!
            commands_log.clear()
            in_bounds_nc = "G21\nG90\nG54\nG0 Z5\nG0 X-20 Y-20\nG1 X20 Y20 Z-2 F400\nM30\n"
            r_ok = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "subset_ok.nc",
                    "content": in_bounds_nc,
                    "auto_z_probe": False,
                    "auto_blow": False,
                    "start": True,
                },
            )
            assert r_ok.status_code == 200, r_ok.text
            assert r_ok.json()["started"] is True
            assert any(c.startswith("play ") for c in commands_log)

            # 2. Out-of-bounds on X (+X > 0: wcs_off_x=-100, X=115 -> m_x=+15 > 0) with auto_z_probe=False
            commands_log.clear()
            oob_x_nc = "G21\nG90\nG54\nG0 X115 Y0 Z-1\nM30\n"
            r_oob_x = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "oob_x.nc",
                    "content": oob_x_nc,
                    "auto_z_probe": False,
                    "start": True,
                },
            )
            assert r_oob_x.status_code == 400, r_oob_x.text
            body_x = r_oob_x.json()
            assert body_x["ok"] is False
            assert body_x["soft_limit_exceeded"] is True
            assert "X" in body_x["error"]
            assert "[-200.000, 0.000]" in body_x["error"]
            assert commands_log == []  # Aborted BEFORE upload or play!

            # 3. Out-of-bounds on Y (-Y < -200) and Z (+Z > 0) with auto_z_probe=False
            commands_log.clear()
            oob_yz_nc = "G21\nG90\nG54\nG0 X0 Y-110 Z40\nM30\n"
            r_oob_yz = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "oob_yz.nc",
                    "content": oob_yz_nc,
                    "auto_z_probe": False,
                    "start": True,
                },
            )
            assert r_oob_yz.status_code == 400, r_oob_yz.text
            body_yz = r_oob_yz.json()
            axes = {v["axis"] for v in body_yz["violations"]}
            assert axes == {"Y", "Z"}
            assert not any(c.startswith("play ") for c in commands_log)
            assert commands_log == []

            # 4. Out-of-bounds via G91 relative move with auto_z_probe=False
            commands_log.clear()
            oob_g91_nc = "G21\nG91\nG0 X120\nG90\nM30\n"
            r_g91 = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "oob_g91.nc",
                    "content": oob_g91_nc,
                    "auto_z_probe": False,
                    "start": True,
                },
            )
            assert r_g91.status_code == 400, r_g91.text
            assert r_g91.json()["soft_limit_exceeded"] is True
            assert commands_log == []

            # 5. Out-of-bounds via direct G53 machine-coordinate move
            commands_log.clear()
            oob_g53_nc = "G21\nG90\nG53 G0 Z10\nM30\n"
            r_g53 = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "oob_g53.nc",
                    "content": oob_g53_nc,
                    "auto_z_probe": False,
                    "start": True,
                },
            )
            assert r_g53.status_code == 400, r_g53.text
            assert any(v["axis"] == "Z (G53)" for v in r_g53.json()["violations"])
            assert commands_log == []

            # 6. Explicit multipart `bbox` field overrides & catches OOB before upload/play
            commands_log.clear()
            r_bbox = client.post(
                "/api/z1/jobs",
                files={"file": ("bbox_oob.nc", b"G21\nG90\nG0 X0 Y0 Z0\nM30\n", "text/plain")},
                data={
                    "auto_z_probe": "false",
                    "start": "true",
                    "bbox": json.dumps(
                        {"xmin": -20.0, "xmax": 130.0, "ymin": -20.0, "ymax": 20.0, "zmin": -2.0, "zmax": 5.0}
                    ),
                },
            )
            assert r_bbox.status_code == 400, r_bbox.text
            assert r_bbox.json()["soft_limit_exceeded"] is True
            assert any(v["axis"] == "X" for v in r_bbox.json()["violations"])
            assert commands_log == []

            # 7. Out-of-bounds with auto_z_probe=True (including OOB probe target) also rejected before M495/play
            commands_log.clear()
            r_probe_oob = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "probe_oob.nc",
                    "content": in_bounds_nc,
                    "auto_z_probe": True,
                    "xmin": 90.0,
                    "ymin": 0.0,
                    "z_probe_offset_x": 20.0,  # probe_x=110 -> m_x=+10 > 0
                    "z_probe_offset_y": 0.0,
                    "start": True,
                },
            )
            assert r_probe_oob.status_code == 400, r_probe_oob.text
            assert any(v["axis"] == "X (probe)" for v in r_probe_oob.json()["violations"])
            assert commands_log == []

            # 8. Async endpoint also rejects out-of-bounds immediately with HTTP 400
            commands_log.clear()
            r_async_oob = client.post(
                "/api/z1/jobs?async=1",
                json={
                    "filename": "async_oob.nc",
                    "content": oob_x_nc,
                    "auto_z_probe": False,
                    "start": True,
                },
            )
            assert r_async_oob.status_code == 400, r_async_oob.text
            assert r_async_oob.json()["soft_limit_exceeded"] is True
            assert commands_log == []

            # 9. Upload-only (start=False) skips motion soft-limit check so users can stage files before zeroing
            commands_log.clear()
            r_stage = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "stage_only.nc",
                    "content": oob_x_nc,
                    "auto_z_probe": False,
                    "start": False,
                },
            )
            assert r_stage.status_code == 200, r_stage.text
            assert r_stage.json()["started"] is False
            assert not any(c.startswith("play ") for c in commands_log)
    finally:
        svc.shutdown()
        stop_evt.set()
        try:
            srv_sock.close()
        except OSError:
            pass
        thread.join(timeout=2.0)


def test_z1_soft_limits_are_configurable() -> None:
    """Verify custom Z1TravelLimits can tighten or relax the machine envelope."""
    srv_sock, srv_port, stop_evt, thread, _, commands_log, _ = _start_mock_z1_server(
        mpos=(-50.0, -50.0, -20.0),
        wpos=(0.0, 0.0, 0.0),
    )
    custom_limits = Z1TravelLimits(
        x_min=-80.0,
        x_max=0.0,
        y_min=-80.0,
        y_max=0.0,
        z_min=-50.0,
        z_max=0.0,
    )
    svc = MonitorService(start_discovery=False, soft_limits=custom_limits)
    app = create_app(service=svc, enable_displays=False)
    try:
        with TestClient(app) as client:
            _connect_service(svc, srv_port)
            # X=-40 -> m_x = -90 < custom x_min (-80) -> rejected!
            r_rej = client.post(
                "/api/z1/jobs",
                json={
                    "filename": "custom_oob.nc",
                    "content": "G21\nG90\nG0 X-40 Y0 Z-5\nM30\n",
                    "auto_z_probe": False,
                    "start": True,
                },
            )
            assert r_rej.status_code == 400, r_rej.text
            assert "[-80.000, 0.000]" in r_rej.json()["error"]
            assert commands_log == []
    finally:
        svc.shutdown()
        stop_evt.set()
        try:
            srv_sock.close()
        except OSError:
            pass
        thread.join(timeout=2.0)
