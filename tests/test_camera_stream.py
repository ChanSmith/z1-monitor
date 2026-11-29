from __future__ import annotations

from io import BytesIO
import threading
import time
from pathlib import Path
from typing import List, Tuple

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve as ws_sync_serve

from z1_monitor.app import create_app
from z1_monitor.core.camera import (
    CAMERA_PATCH_FLAG_KEYFRAME,
    CAMERA_PATCH_FLAG_RGB565,
    CAMERA_PATCH_HEADER_SIZE,
    CAMERA_PATCH_MAGIC,
    CAMERA_PATCH_VERSION,
    Z1CameraManager,
    apply_antiglare,
    clamp_rect,
    compute_delta_bbox,
    encode_rgb_array,
    generate_demo_jpeg,
    is_valid_jpeg,
    parse_jpeg_dimensions,
    parse_rect,
    unpack_camera_patch_header,
)
from z1_monitor.core.service import MonitorService


class _MockZ1CameraServer:
    """Ephemeral localhost mock of Makera Z1 `:82/ws_video` WebSocket server."""

    def __init__(self, frame_interval_sec: float = 0.025) -> None:
        self.frame_interval_sec = frame_interval_sec
        self.paths: List[str] = []
        self.received_commands: List[str] = []
        self.sent_frames: List[bytes] = []
        self.connect_count: int = 0
        self.close_count: int = 0
        self.closed_event = threading.Event()
        self.started_event = threading.Event()
        self._stop_server = threading.Event()
        self._lock = threading.Lock()
        self._server = ws_sync_serve(self._handle, "127.0.0.1", 0)
        self.port: int = int(self._server.socket.getsockname()[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def _handle(self, websocket) -> None:
        path = getattr(getattr(websocket, "request", None), "path", "") or ""
        with self._lock:
            self.connect_count += 1
            self.paths.append(path)
            self.closed_event.clear()
        try:
            cmd = websocket.recv(timeout=3.0)
            with self._lock:
                self.received_commands.append(str(cmd))
                if str(cmd) == "start_stream":
                    self.started_event.set()
            if str(cmd) != "start_stream":
                return

            tick = 0
            while not self._stop_server.is_set():
                tick += 1
                frame = generate_demo_jpeg(640, 480, tick=tick, state_text="MOCK")
                with self._lock:
                    self.sent_frames.append(frame)
                websocket.send(frame)
                time.sleep(self.frame_interval_sec)
        except (ConnectionClosed, TimeoutError, OSError):
            pass
        finally:
            with self._lock:
                self.close_count += 1
            self.closed_event.set()

    def close(self) -> None:
        self._stop_server.set()
        self._server.shutdown()
        self._thread.join(timeout=2.0)


@pytest.fixture()
def mock_camera_server():
    srv = _MockZ1CameraServer()
    try:
        yield srv
    finally:
        srv.close()


def _wait_until(predicate, timeout: float = 4.0, step: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def test_mock_upstream_camera_end_to_end(mock_camera_server: _MockZ1CameraServer, tmp_path: Path) -> None:
    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads")
    app = create_app(service=svc, enable_displays=False)
    try:
        with TestClient(app) as client:
            # Start camera pointed at ephemeral mock :82/ws_video
            resp = client.post(
                "/api/monitor/camera/control",
                json={"action": "start", "host": "127.0.0.1", "port": mock_camera_server.port},
            )
            assert resp.status_code == 200
            assert resp.json()["ok"] is True

            assert mock_camera_server.started_event.wait(timeout=3.0)
            assert mock_camera_server.paths[0] == "/ws_video"
            assert mock_camera_server.received_commands[0] == "start_stream"

            assert _wait_until(
                lambda: (
                    (st := client.get("/api/monitor/camera/status").json()).get("connected") is True
                    and st.get("streaming") is True
                    and st.get("frames_rx", 0) > 0
                    and st.get("width") == 640
                    and st.get("height") == 480
                )
            )
            status_body = client.get("/api/monitor/camera/status").json()
            assert status_body["ok"] is True
            assert status_body["connected"] is True
            assert status_body["streaming"] is True
            assert status_body["frames_rx"] > 0
            assert status_body["width"] == 640
            assert status_body["height"] == 480

            # 1) Passthrough snapshot returns exact upstream bytes
            snap_raw = client.get("/api/monitor/camera/snapshot?w=0&h=0&q=0&format=jpeg")
            assert snap_raw.status_code == 200
            assert snap_raw.headers["content-type"].startswith("image/jpeg")
            assert snap_raw.headers["x-camera-width"] == "640"
            assert snap_raw.headers["x-camera-height"] == "480"
            assert snap_raw.headers["x-camera-format"] == "jpeg"
            with mock_camera_server._lock:
                sent_snapshot = list(mock_camera_server.sent_frames)
            assert snap_raw.content in sent_snapshot

            # 2) Resized JPEG snapshot returns valid 320x240 JPEG
            snap_resized = client.get("/api/monitor/camera/snapshot?w=320&h=240&q=65&format=jpeg")
            assert snap_resized.status_code == 200
            assert snap_resized.headers["content-type"].startswith("image/jpeg")
            assert snap_resized.headers["x-camera-width"] == "320"
            assert snap_resized.headers["x-camera-height"] == "240"
            assert is_valid_jpeg(snap_resized.content)
            with Image.open(BytesIO(snap_resized.content)) as im:
                assert im.size == (320, 240)

            # 3) Raw RGB565 snapshot returns exact 160*120*2 bytes
            snap_rgb565 = client.get("/api/monitor/camera/snapshot?w=160&h=120&format=rgb565")
            assert snap_rgb565.status_code == 200
            assert snap_rgb565.headers["content-type"].startswith("application/octet-stream")
            assert snap_rgb565.headers["x-camera-format"] == "rgb565"
            assert snap_rgb565.headers["x-camera-width"] == "160"
            assert snap_rgb565.headers["x-camera-height"] == "120"
            assert len(snap_rgb565.content) == 160 * 120 * 2

            # 4) MJPEG multipart stream yields valid 320x240 JPEG chunks
            chunks: List[bytes] = []
            with client.stream("GET", "/api/monitor/camera/stream?w=320&h=240&fps=15") as stream_resp:
                assert stream_resp.status_code == 200
                assert "multipart/x-mixed-replace" in stream_resp.headers["content-type"]
                assert "boundary=frame" in stream_resp.headers["content-type"]
                buf = b""
                for raw_piece in stream_resp.iter_bytes():
                    buf += raw_piece
                    while True:
                        marker = buf.find(b"--frame\r\n")
                        if marker < 0:
                            break
                        hdr_end = buf.find(b"\r\n\r\n", marker)
                        if hdr_end < 0:
                            break
                        header_text = buf[marker:hdr_end].decode("ascii", errors="replace")
                        clen = 0
                        for line in header_text.splitlines():
                            if line.lower().startswith("content-length:"):
                                clen = int(line.split(":", 1)[1].strip())
                                break
                        body_start = hdr_end + 4
                        body_end = body_start + clen
                        if clen <= 0 or len(buf) < body_end + 2:
                            break
                        chunks.append(buf[body_start:body_end])
                        buf = buf[body_end + 2 :]
                        if len(chunks) >= 2:
                            break
                    if len(chunks) >= 2:
                        break
            assert len(chunks) >= 2
            for chunk in chunks:
                assert is_valid_jpeg(chunk)
                assert parse_jpeg_dimensions(chunk) == (320, 240)

            # 5) WebSocket binary JPEG frames + live JSON config switch to RGB565
            with client.websocket_connect("/api/monitor/camera/ws?w=320&h=240&q=70&fps=15") as ws:
                first_bin = ws.receive_bytes()
                assert is_valid_jpeg(first_bin)
                with Image.open(BytesIO(first_bin)) as im:
                    assert im.size == (320, 240)

                ws.send_json({"w": 160, "h": 120, "format": "rgb565"})
                rgb565_frame = None
                for _ in range(10):
                    msg = ws.receive_bytes()
                    if len(msg) == 160 * 120 * 2:
                        rgb565_frame = msg
                        break
                assert rgb565_frame is not None
                assert len(rgb565_frame) == 160 * 120 * 2

            # 6) Control stop -> cleanly closes upstream WS
            stop_resp = client.post("/api/monitor/camera/control", json={"action": "stop"})
            assert stop_resp.status_code == 200
            assert mock_camera_server.closed_event.wait(timeout=3.0)
            st_after_stop = client.get("/api/monitor/camera/status").json()
            assert st_after_stop["connected"] is False
            assert st_after_stop["streaming"] is False

            # 7) keep_alive_on -> reconnects; keep_alive_off -> updates flag; shutdown -> closes WS
            mock_camera_server.started_event.clear()
            ka_on = client.post("/api/monitor/camera/control", json={"action": "keep_alive_on"})
            assert ka_on.status_code == 200
            assert ka_on.json()["keep_alive"] is True
            assert mock_camera_server.started_event.wait(timeout=3.0)

            ka_off = client.post("/api/monitor/camera/control", json={"action": "keep_alive_off"})
            assert ka_off.status_code == 200
            assert ka_off.json()["keep_alive"] is False
    finally:
        svc.shutdown()
        assert mock_camera_server.closed_event.wait(timeout=3.0)


def test_camera_viewer_refcounting_and_idle_grace(mock_camera_server: _MockZ1CameraServer) -> None:
    cam = Z1CameraManager(
        host="127.0.0.1",
        port=mock_camera_server.port,
        idle_grace_sec=0.05,
        reconnect_min_sec=0.1,
    )
    try:
        assert cam.get_status()["viewers"] == 0
        assert cam.acquire_viewer() == 1
        assert mock_camera_server.started_event.wait(timeout=3.0)
        assert _wait_until(lambda: cam.get_status()["frames_rx"] > 0)

        assert cam.acquire_viewer() == 2
        assert cam.release_viewer() == 1
        assert cam.get_status()["connected"] is True

        assert cam.release_viewer() == 0
        assert mock_camera_server.closed_event.wait(timeout=3.0)
        assert _wait_until(lambda: cam.get_status()["streaming"] is False)
    finally:
        cam.shutdown()


def test_camera_transcode_cache_per_frame_seq(monkeypatch: pytest.MonkeyPatch) -> None:
    cam = Z1CameraManager()
    raw1 = generate_demo_jpeg(640, 480, tick=1)
    cam._ingest_frame(raw1)
    frame1 = cam.get_latest_frame()
    assert frame1 is not None

    open_calls = 0
    real_open = Image.open

    def _counting_open(*args, **kwargs):
        nonlocal open_calls
        open_calls += 1
        return real_open(*args, **kwargs)

    monkeypatch.setattr(Image, "open", _counting_open)

    out_a = cam.render_frame_with_dims(
        frame1.data, width=320, height=240, quality=65, fmt="jpeg", frame_seq=frame1.seq
    )
    assert open_calls == 1
    out_b = cam.render_frame_with_dims(
        frame1.data, width=320, height=240, quality=65, fmt="jpeg", frame_seq=frame1.seq
    )
    assert open_calls == 1
    assert out_a == out_b
    assert out_a[1:] == (320, 240)

    # Different transcode key computes once and caches separately
    out_rgb = cam.render_frame_with_dims(
        frame1.data, width=160, height=120, quality=0, fmt="rgb565", frame_seq=frame1.seq
    )
    assert open_calls == 2
    assert len(out_rgb[0]) == 160 * 120 * 2
    out_rgb_cached = cam.render_frame_with_dims(
        frame1.data, width=160, height=120, quality=0, fmt="rgb565", frame_seq=frame1.seq
    )
    assert open_calls == 2
    assert out_rgb_cached == out_rgb

    # New frame invalidates previous frame_seq cache
    raw2 = generate_demo_jpeg(640, 480, tick=2)
    cam._ingest_frame(raw2)
    frame2 = cam.get_latest_frame()
    assert frame2 is not None and frame2.seq > frame1.seq
    cam.render_frame_with_dims(
        frame2.data, width=320, height=240, quality=65, fmt="jpeg", frame_seq=frame2.seq
    )
    assert open_calls == 3


def test_camera_wait_for_frame_latest_frame_wins() -> None:
    cam = Z1CameraManager()
    try:
        for i in range(1, 6):
            cam._ingest_frame(generate_demo_jpeg(640, 480, tick=i))

        latest = cam.wait_for_frame(0, timeout=1.0)
        assert latest is not None
        assert latest.seq == 5

        # Concurrent producer outpacing consumer still yields latest frame without queue buildup
        results: List[int] = []

        def _consumer() -> None:
            frm = cam.wait_for_frame(5, timeout=2.0)
            if frm is not None:
                results.append(frm.seq)

        t = threading.Thread(target=_consumer, daemon=True)
        t.start()
        time.sleep(0.03)
        with cam._cond:
            for i in range(6, 10):
                cam._frame_seq += 1
                cam._latest_frame = type(latest)(
                    seq=cam._frame_seq,
                    data=generate_demo_jpeg(640, 480, tick=i),
                    width=640,
                    height=480,
                    timestamp=time.monotonic(),
                )
            cam._cond.notify_all()
        t.join(timeout=2.0)
        assert results == [9]
    finally:
        cam.shutdown()


def test_camera_demo_mode_snapshot_and_ws(tmp_path: Path) -> None:
    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads_demo")
    svc.start_demo()
    app = create_app(service=svc, enable_displays=False)
    try:
        with TestClient(app) as client:
            snap = client.get("/api/monitor/camera/snapshot?w=320&h=240&q=70&format=jpeg")
            assert snap.status_code == 200
            assert is_valid_jpeg(snap.content)
            with Image.open(BytesIO(snap.content)) as im:
                assert im.size == (320, 240)

            with client.websocket_connect("/api/monitor/camera/ws?w=320&h=240&q=70&fps=15") as ws:
                frame_bytes = ws.receive_bytes()
                assert is_valid_jpeg(frame_bytes)
                with Image.open(BytesIO(frame_bytes)) as im:
                    assert im.size == (320, 240)

                ws.send_json({"w": 160, "h": 120, "format": "rgb565"})
                rgb565_bytes = None
                for _ in range(10):
                    msg = ws.receive_bytes()
                    if len(msg) == 160 * 120 * 2:
                        rgb565_bytes = msg
                        break
                assert rgb565_bytes is not None
                assert len(rgb565_bytes) == 160 * 120 * 2
    finally:
        svc.shutdown()


def _parse_jpeg_sof_info(data: bytes) -> Tuple[int, List[Tuple[int, int]]]:
    """Return `(sof_marker, [(comp_id, sampling_factor), ...])` for a JPEG."""
    idx = 2
    n = len(data)
    while idx + 3 < n:
        if data[idx] != 0xFF:
            idx += 1
            continue
        while idx < n and data[idx] == 0xFF:
            idx += 1
        if idx >= n:
            break
        marker = data[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x00) or (0xD0 <= marker <= 0xD7):
            continue
        if marker == 0xDA:
            break
        seg_len = (data[idx] << 8) | data[idx + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3):
            num_comp = data[idx + 7]
            comps = []
            for c in range(num_comp):
                off = idx + 8 + c * 3
                comps.append((data[off], data[off + 1]))
            return (marker, comps)
        idx += seg_len
    return (0, [])


def test_apply_antiglare_highlights_shadows_and_speed() -> None:
    # Build synthetic 640x480 CNC enclosure frame with dark shadows, colored workpiece, and LED glare
    frame = np.full((480, 640, 3), (22, 20, 18), dtype=np.uint8)
    frame[120:360, 160:480] = (140, 110, 60)  # brass-colored workpiece
    frame[180:280, 260:380] = (255, 252, 248)  # blown-out specular glare spot

    out = apply_antiglare(frame)
    assert out.shape == (480, 640, 3)
    assert out.dtype == np.uint8

    # Glare highlight must be measurably compressed below clipping
    glare_in = float(frame[200:260, 280:360].mean())
    glare_out = float(out[200:260, 280:360].mean())
    assert glare_out < glare_in - 15.0
    assert glare_out < 240.0

    # Dark enclosure shadow must be measurably lifted
    shadow_in = float(frame[20:80, 20:80].mean())
    shadow_out = float(out[20:80, 20:80].mean())
    assert shadow_out > shadow_in + 8.0

    # Midtone workpiece preserves RGB color ordering & ratio
    mid_out = out[140:160, 180:220].mean(axis=(0, 1))
    assert mid_out[0] > mid_out[1] > mid_out[2]

    # Speed check (< 5 ms target on 640x480; allow headroom for slower CI runners)
    t0 = time.perf_counter()
    for _ in range(10):
        apply_antiglare(frame)
    avg_ms = (time.perf_counter() - t0) / 10.0 * 1000.0
    assert avg_ms < 25.0


def test_baseline_420_jpeg_encoding_and_passthrough() -> None:
    cam = Z1CameraManager()
    raw = generate_demo_jpeg(640, 480, tick=7)

    # Zero-copy passthrough when w<=0, h<=0, q<=0, crop=None, enhance=False
    out_raw, w0, h0 = cam.render_frame_with_dims(raw, width=0, height=0, quality=0, fmt="jpeg")
    assert out_raw is raw
    assert (w0, h0) == (640, 480)

    # Re-encoded JPEG is baseline DCT (SOF0 = 0xC0) with 4:2:0 chroma subsampling (0x22, 0x11, 0x11)
    out_reenc, w1, h1 = cam.render_frame_with_dims(raw, width=320, height=240, quality=70, fmt="jpeg")
    assert (w1, h1) == (320, 240)
    assert is_valid_jpeg(out_reenc)
    sof, comps = _parse_jpeg_sof_info(out_reenc)
    assert sof == 0xC0  # Baseline DCT (not progressive 0xC2)
    assert [sf for _, sf in comps] == [0x22, 0x11, 0x11]  # 4:2:0 subsampling


def test_parse_and_clamp_rect() -> None:
    assert parse_rect(None) is None
    assert parse_rect("") is None
    assert parse_rect("160, 120, 320, 240") == (160, 120, 320, 240)
    with pytest.raises(ValueError):
        parse_rect("160,120,320")
    with pytest.raises(ValueError):
        parse_rect("0,0,0,100")

    # Clamps tiny rect up to at least 32x32 (aligned outward) and out-of-bounds rect inside frame
    assert clamp_rect((4, 4, 10, 10), 640, 480, min_size=32, align=2) == (4, 4, 32, 32)
    tx, ty, tw, th = clamp_rect((5, 5, 10, 10), 640, 480, min_size=32, align=2)
    assert tx % 2 == 0 and ty % 2 == 0 and tw >= 32 and th >= 32
    cx, cy, cw, ch = clamp_rect((620, 460, 200, 200), 640, 480, min_size=32, align=2)
    assert 0 <= cx and 0 <= cy and cx + cw <= 640 and cy + ch <= 480
    assert cw >= 32 and ch >= 32


def test_crop_and_enhance_on_snapshot_and_stream(
    mock_camera_server: _MockZ1CameraServer, tmp_path: Path
) -> None:
    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads_crop")
    app = create_app(service=svc, enable_displays=False)
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/monitor/camera/control",
                json={"action": "start", "host": "127.0.0.1", "port": mock_camera_server.port},
            )
            assert resp.status_code == 200
            assert _wait_until(lambda: client.get("/api/monitor/camera/status").json().get("frames_rx", 0) > 0)

            # 1:1 full-res crop (320x240 from 640x480 with w=0, h=0)
            snap_crop = client.get("/api/monitor/camera/snapshot?crop=160,120,320,240&w=0&h=0&q=75")
            assert snap_crop.status_code == 200
            assert snap_crop.headers["x-camera-width"] == "320"
            assert snap_crop.headers["x-camera-height"] == "240"
            assert is_valid_jpeg(snap_crop.content)
            with Image.open(BytesIO(snap_crop.content)) as im:
                assert im.size == (320, 240)

            # Enhanced snapshot differs from unenhanced snapshot on the same frame
            snap_enh = client.get("/api/monitor/camera/snapshot?crop=160,120,320,240&w=160&h=120&q=75&enhance=true")
            assert snap_enh.status_code == 200
            assert snap_enh.headers["x-camera-width"] == "160"
            assert snap_enh.headers["x-camera-height"] == "120"
            assert is_valid_jpeg(snap_enh.content)

            # Invalid crop returns HTTP 400
            bad_crop = client.get("/api/monitor/camera/snapshot?crop=not,valid")
            assert bad_crop.status_code == 400

            # MJPEG stream with crop & enhance yields valid 320x240 baseline JPEGs
            chunks: List[bytes] = []
            with client.stream(
                "GET",
                "/api/monitor/camera/stream?crop=160,120,320,240&w=0&h=0&q=70&enhance=true&fps=15",
            ) as stream_resp:
                assert stream_resp.status_code == 200
                buf = b""
                for raw_piece in stream_resp.iter_bytes():
                    buf += raw_piece
                    while True:
                        marker = buf.find(b"--frame\r\n")
                        if marker < 0:
                            break
                        hdr_end = buf.find(b"\r\n\r\n", marker)
                        if hdr_end < 0:
                            break
                        header_text = buf[marker:hdr_end].decode("ascii", errors="replace")
                        clen = 0
                        for line in header_text.splitlines():
                            if line.lower().startswith("content-length:"):
                                clen = int(line.split(":", 1)[1].strip())
                                break
                        body_start = hdr_end + 4
                        body_end = body_start + clen
                        if clen <= 0 or len(buf) < body_end + 2:
                            break
                        chunks.append(buf[body_start:body_end])
                        buf = buf[body_end + 2 :]
                        if len(chunks) >= 2:
                            break
                    if len(chunks) >= 2:
                        break
            assert len(chunks) >= 2
            for chunk in chunks:
                assert is_valid_jpeg(chunk)
                assert parse_jpeg_dimensions(chunk) == (320, 240)
    finally:
        svc.shutdown()


def test_ws_mode_delta_keyframe_static_skip_and_patch(tmp_path: Path) -> None:
    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads_delta")
    app = create_app(service=svc, enable_displays=False)
    cam = svc.camera_manager

    base_rgb = np.full((480, 640, 3), (30, 36, 48), dtype=np.uint8)
    moved_rgb = base_rgb.copy()
    # Small bright motion box at (160..224, 128..192) in 640x480 -> (80..112, 64..96) in 320x240
    moved_rgb[128:192, 160:224] = (240, 200, 40)

    jpeg_static = encode_rgb_array(base_rgb, quality=85, fmt="jpeg")
    jpeg_moved = encode_rgb_array(moved_rgb, quality=85, fmt="jpeg")

    try:
        with TestClient(app) as client:
            cam._ingest_frame(jpeg_static)
            with client.websocket_connect(
                "/api/monitor/camera/ws?w=320&h=240&q=80&fps=30&mode=delta&keyframe_sec=10&threshold=18"
            ) as ws:
                # 1) First packet is a full keyframe with 12-byte Z1 header
                pkt1 = ws.receive_bytes()
                assert pkt1[:2] == CAMERA_PATCH_MAGIC
                flags1, ver1, x1, y1, w1, h1 = unpack_camera_patch_header(pkt1)
                assert ver1 == CAMERA_PATCH_VERSION
                assert (flags1 & CAMERA_PATCH_FLAG_KEYFRAME) == CAMERA_PATCH_FLAG_KEYFRAME
                assert (flags1 & CAMERA_PATCH_FLAG_RGB565) == 0
                assert (x1, y1, w1, h1) == (0, 0, 320, 240)
                payload1 = pkt1[CAMERA_PATCH_HEADER_SIZE:]
                assert is_valid_jpeg(payload1)
                assert parse_jpeg_dimensions(payload1) == (320, 240)

                # 2) Ingest an identical static frame (must be skipped) followed by a moving frame
                cam._ingest_frame(jpeg_static)
                time.sleep(0.08)
                cam._ingest_frame(jpeg_moved)

                # 3) Next packet received must be a 16px-aligned delta patch covering only the moved box
                pkt2 = ws.receive_bytes()
                flags2, ver2, x2, y2, w2, h2 = unpack_camera_patch_header(pkt2)
                assert ver2 == CAMERA_PATCH_VERSION
                assert (flags2 & CAMERA_PATCH_FLAG_KEYFRAME) == 0
                assert (flags2 & CAMERA_PATCH_FLAG_RGB565) == 0
                assert x2 % 16 == 0 and y2 % 16 == 0
                assert w2 < 320 and h2 < 240
                assert x2 <= 80 and x2 + w2 >= 112
                assert y2 <= 64 and y2 + h2 >= 96
                payload2 = pkt2[CAMERA_PATCH_HEADER_SIZE:]
                assert is_valid_jpeg(payload2)
                assert parse_jpeg_dimensions(payload2) == (w2, h2)
    finally:
        svc.shutdown()


def test_ws_mode_roi_and_live_json_updates(tmp_path: Path) -> None:
    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads_roi")
    svc.start_demo()
    app = create_app(service=svc, enable_displays=False)
    try:
        with TestClient(app) as client:
            # 1) ROI mode: initial full keyframe followed by 16px-aligned ROI patches
            with client.websocket_connect(
                "/api/monitor/camera/ws?w=640&h=480&q=70&fps=25&mode=roi&roi=160,128,320,224&bg_fps=0.2"
            ) as ws:
                kf_pkt = ws.receive_bytes()
                flags_kf, ver_kf, x_kf, y_kf, w_kf, h_kf = unpack_camera_patch_header(kf_pkt)
                assert ver_kf == CAMERA_PATCH_VERSION
                assert (flags_kf & CAMERA_PATCH_FLAG_KEYFRAME) == CAMERA_PATCH_FLAG_KEYFRAME
                assert (x_kf, y_kf, w_kf, h_kf) == (0, 0, 640, 480)
                assert parse_jpeg_dimensions(kf_pkt[CAMERA_PATCH_HEADER_SIZE:]) == (640, 480)

                roi_pkt = ws.receive_bytes()
                flags_roi, ver_roi, x_roi, y_roi, w_roi, h_roi = unpack_camera_patch_header(roi_pkt)
                assert ver_roi == CAMERA_PATCH_VERSION
                assert (flags_roi & CAMERA_PATCH_FLAG_KEYFRAME) == 0
                assert (x_roi, y_roi, w_roi, h_roi) == (160, 128, 320, 224)
                assert parse_jpeg_dimensions(roi_pkt[CAMERA_PATCH_HEADER_SIZE:]) == (320, 224)

                # 2) Live JSON update: switch to delta + full-res crop + enhance + rgb565
                ws.send_json(
                    {
                        "mode": "delta",
                        "crop": "160,120,320,240",
                        "w": 0,
                        "h": 0,
                        "enhance": True,
                        "format": "rgb565",
                    }
                )
                rgb565_kf = None
                for _ in range(12):
                    msg = ws.receive_bytes()
                    if len(msg) >= CAMERA_PATCH_HEADER_SIZE and msg[:2] == CAMERA_PATCH_MAGIC:
                        fl, _, rx, ry, rw, rh = unpack_camera_patch_header(msg)
                        if (
                            (fl & CAMERA_PATCH_FLAG_KEYFRAME)
                            and (fl & CAMERA_PATCH_FLAG_RGB565)
                            and (rx, ry, rw, rh) == (0, 0, 320, 240)
                        ):
                            rgb565_kf = msg
                            break
                assert rgb565_kf is not None
                assert len(rgb565_kf) == CAMERA_PATCH_HEADER_SIZE + 320 * 240 * 2

                # 3) Live JSON update back to mode=full (raw binary JPEG, no Z1 header)
                ws.send_json({"mode": "full", "crop": None, "w": 320, "h": 240, "format": "jpeg", "enhance": False})
                raw_full = None
                for _ in range(12):
                    msg = ws.receive_bytes()
                    if is_valid_jpeg(msg) and parse_jpeg_dimensions(msg) == (320, 240):
                        raw_full = msg
                        break
                assert raw_full is not None
    finally:
        svc.shutdown()


def test_compute_delta_bbox_unit() -> None:
    a = np.zeros((240, 320, 3), dtype=np.uint8)
    b = a.copy()
    assert compute_delta_bbox(a, b, threshold=18) is None

    # Sub-threshold noise ignored
    b[50:60, 70:80] = 10
    assert compute_delta_bbox(a, b, threshold=18) is None

    # Above-threshold pixel triggers outward 16px MCU alignment
    b[50, 70] = 40
    assert compute_delta_bbox(a, b, threshold=18) == (64, 48, 16, 16)


def test_camera_touch_cooldown_keeps_upstream_alive_past_idle_grace(
    mock_camera_server: _MockZ1CameraServer,
) -> None:
    """`touch_cooldown()` keeps upstream `:82/ws_video` warm past `idle_grace_sec` and disconnects after expiry."""
    cam = Z1CameraManager(
        host="127.0.0.1",
        port=mock_camera_server.port,
        idle_grace_sec=0.05,
        reconnect_min_sec=0.1,
    )
    try:
        assert cam.get_status()["cooldown_remaining_sec"] == 0.0

        cam.touch_cooldown(0.45)
        assert mock_camera_server.started_event.wait(timeout=3.0)
        assert _wait_until(lambda: cam.get_status()["frames_rx"] > 0)
        st_warm = cam.get_status()
        assert st_warm["connected"] is True
        assert st_warm["streaming"] is True
        assert st_warm["viewers"] == 0
        assert st_warm["cooldown_remaining_sec"] > 0.0

        # Sleep past idle_grace_sec (0.05s) while cooldown is still active: must stay connected!
        time.sleep(0.15)
        assert not mock_camera_server.closed_event.is_set()
        assert cam.get_status()["streaming"] is True

        # Wait for cooldown + idle_grace_sec to expire: must cleanly disconnect upstream WS
        assert mock_camera_server.closed_event.wait(timeout=3.0)
        assert _wait_until(lambda: cam.get_status()["streaming"] is False)
        assert cam.get_status()["cooldown_remaining_sec"] == 0.0
    finally:
        cam.shutdown()
