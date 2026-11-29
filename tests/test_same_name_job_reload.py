from __future__ import annotations

import ast
import base64
import hashlib
import json
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Dict, List, Optional, Tuple

import pytest

from z1_monitor.core import models as core_models
from z1_monitor.core.models import SdJobVerification
from z1_monitor.core.protocol import (
    ConsoleLineAssembler,
    FILE_BLOCK_BYTES,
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
    PTYPE_LOAD_FINISH,
    PTYPE_LOAD_INFO,
    PTYPE_NORMAL_INFO,
    PTYPE_STATUS_RES,
    PoliteCoexistenceTracker,
    build_frame,
)
from z1_monitor.core.service import MonitorService
from z1_monitor.core.timeline import parse_nc_timeline

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CACHE_DIR = REPO_ROOT / ".z1_monitor_cache"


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
                        # Ignore live background server UDP `:3333` state transitions (`device_version`/`updated_at`)
                        # while strictly guarding `host`, `port`, `desired_connected`, `device_name`, `model_id`!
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


def _build_nc_bytes(
    title: str,
    *,
    move_lines: int = 120,
    tool_num: int = 1,
    z_depth: float = -0.200,
    second_tool_num: Optional[int] = None,
    thumbnail_bytes: int = 0,
    pad_to_size: Optional[int] = None,
) -> bytes:
    lines: List[str] = [
        ";@MKR|BEGIN",
        f"; Program  : {title}",
        f";@MKR|TOOL|number={tool_num}|diameter=3.175|name=Tool T{tool_num} Endmill",
    ]
    if second_tool_num is not None:
        lines.append(
            f";@MKR|TOOL|number={second_tool_num}|diameter=1.0|name=Tool T{second_tool_num} Finisher"
        )
    lines.extend(
        [
            f";@MKR|TOOLPATH|number=1|tool_number={tool_num}|name=Primary Pass",
            *(
                [f";@MKR|TOOLPATH|number=2|tool_number={second_tool_num}|name=Secondary Pass"]
                if second_tool_num is not None
                else []
            ),
            ";@MKR|END",
            "G90 G21",
            ";@MKR|TOOLPATH_START|toolpath_number=1",
            f"T{tool_num} M6",
            "S12000 M3",
            "G0 X0.000 Y0.000 Z5.000",
            f"G1 Z{z_depth:.3f} F180.0",
        ]
    )
    split_idx = move_lines // 2 if second_tool_num is not None else move_lines
    for idx in range(split_idx):
        x_val = float(idx % 25) * 0.65
        y_val = float(idx // 25) * 0.65
        lines.append(f"G1 X{x_val:.4f} Y{y_val:.4f} Z{z_depth:.4f} F420.0")

    if second_tool_num is not None:
        lines.extend(
            [
                "G0 Z5.000",
                "M5",
                ";@MKR|TOOLPATH_START|toolpath_number=2",
                f"T{second_tool_num} M6",
                "S12000 M3",
                "G0 X0.000 Y0.000 Z3.000",
            ]
        )
        for idx in range(split_idx, move_lines):
            x_val = float(idx % 25) * 0.55
            y_val = float(idx // 25) * 0.55
            lines.append(f"G1 X{x_val:.4f} Y{y_val:.4f} Z{z_depth - 0.05:.4f} F320.0")

    lines.extend(["G0 Z5.000", "M5", "M30"])
    if thumbnail_bytes > 0:
        b64_blob = base64.b64encode(b"\x89PNG" + (b"A" * max(16, thumbnail_bytes))).decode("ascii")
        lines.append(";(thumbnail_image_begin)")
        for off in range(0, len(b64_blob), 100):
            lines.append(";" + b64_blob[off : off + 100])
        lines.append(";(thumbnail_image_end)")

    raw = ("\n".join(lines) + "\n").encode("utf-8")
    if pad_to_size is not None and len(raw) < pad_to_size:
        deficit = pad_to_size - len(raw)
        if deficit >= 2:
            pad_line = ";" + ("P" * (deficit - 2)) + "\n"
            raw += pad_line.encode("utf-8")
        else:
            raw = raw[:-1] + b" \n"
        assert len(raw) == pad_to_size
    return raw


class _MockZ1SameNameServer:
    """Loopback Makera Z1 TCP :2222 server tracking exact 0xA2/0xB0..0xB5 framing."""

    def __init__(self) -> None:
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port: int = self.srv.getsockname()[1]

        self.lock = threading.Lock()
        self.stop_evt = threading.Event()
        self.sd_files: Dict[str, Tuple[bytes, str]] = {}  # path -> (bytes, timestamp)
        self.status_payload: bytes = (
            b"<Idle|MPos:0,0,0|WPos:0,0,5|F:0,0,100|S:0,0,100|T:1,0,-1>"
        )
        self.progress_payload: bytes = b"Not currently playing\n"
        self.zero_md5: bool = False
        self.suppress_early_end_ack: bool = False
        self.reject_b0_in_run: bool = False
        self.reject_ls_in_run: bool = False

        self.ctrl_multi_payloads: List[bytes] = []
        self.file_starts: List[str] = []
        self.blocks_requested: List[Tuple[str, int]] = []
        self.end_frames: int = 0
        self.can_frames: int = 0
        self.open_transfer_leak_errors: List[str] = []
        self._active_conn: Optional[socket.socket] = None
        self._thread = threading.Thread(target=self._serve, name="mock-z1-same-name", daemon=True)
        self._thread.start()

    def set_sd_file(self, sd_path: str, data: bytes, timestamp: str = "20261117220000") -> None:
        with self.lock:
            self.sd_files[sd_path] = (bytes(data), timestamp)

    def push_frames(self, *frames: bytes) -> None:
        with self.lock:
            conn = self._active_conn
        assert conn is not None, "Mock Z1 has no active client socket"
        for frm in frames:
            conn.sendall(frm)

    def close(self) -> None:
        self.stop_evt.set()
        try:
            self.srv.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        self.srv.settimeout(0.2)
        try:
            while not self.stop_evt.is_set():
                try:
                    conn, _ = self.srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                dec = FrameStreamDecoder()
                dl_open = False
                dl_path = ""
                dl_buf = b""
                with conn:
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.settimeout(0.15)
                    with self.lock:
                        self._active_conn = conn
                        init_st = self.status_payload
                    conn.sendall(build_frame(PTYPE_STATUS_RES, init_st))
                    while not self.stop_evt.is_set():
                        try:
                            chunk = conn.recv(8192)
                            if not chunk:
                                break
                        except socket.timeout:
                            continue
                        except OSError:
                            break
                        for fr in dec.feed(chunk):
                            if fr.ptype == PTYPE_CTRL_SINGLE and fr.payload == b"?":
                                with self.lock:
                                    cur_st = self.status_payload
                                conn.sendall(build_frame(PTYPE_STATUS_RES, cur_st))
                            elif fr.ptype == PTYPE_CTRL_MULTI:
                                with self.lock:
                                    self.ctrl_multi_payloads.append(fr.payload)
                                    cur_st = self.status_payload
                                    cur_pr = self.progress_payload
                                    rej_ls = self.reject_ls_in_run and cur_st.startswith(b"<Run|")
                                    sd_snap = dict(self.sd_files)
                                cmd_txt = fr.payload.decode("utf-8", errors="replace")
                                if cmd_txt == "progress":
                                    conn.sendall(build_frame(PTYPE_NORMAL_INFO, cur_pr))
                                elif cmd_txt.startswith("ls -s "):
                                    if rej_ls:
                                        conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"E_STATES"))
                                    else:
                                        req_dir = cmd_txt[6:].strip().rstrip("/") or "/sd/gcodes"
                                        ls_lines: List[str] = []
                                        for p_key, (b_data, ts_val) in sorted(sd_snap.items()):
                                            if p_key.startswith(req_dir + "/"):
                                                rel_nm = p_key[len(req_dir) + 1 :]
                                                if "/" not in rel_nm:
                                                    nm_enc = rel_nm.replace(" ", "\x01")
                                                    ls_lines.append(f"{nm_enc} {len(b_data)} {ts_val}\r\n")
                                        body = "".join(ls_lines).encode("utf-8")
                                        if body:
                                            conn.sendall(build_frame(PTYPE_LOAD_INFO, body))
                                        conn.sendall(build_frame(PTYPE_LOAD_FINISH, b""))
                            elif fr.ptype == PTYPE_FILE_START:
                                cmd_s = fr.payload.decode("utf-8", errors="replace")
                                req_p = (
                                    cmd_s.strip().split(" ", 1)[1]
                                    if cmd_s.strip().startswith("download ")
                                    else cmd_s.strip()
                                )
                                with self.lock:
                                    if dl_open:
                                        self.open_transfer_leak_errors.append(
                                            f"Second 0xB0 ({req_p}) arrived while {dl_path} still open!"
                                        )
                                    self.file_starts.append(req_p)
                                    cur_st = self.status_payload
                                    rej_b0 = self.reject_b0_in_run and cur_st.startswith(b"<Run|")
                                    entry = self.sd_files.get(req_p)
                                    use_zero_md5 = self.zero_md5
                                if not cmd_s.endswith("\n"):
                                    conn.sendall(build_frame(PTYPE_FILE_CAN, b"Missing LF on 0xB0"))
                                elif dl_open:
                                    conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"E_STATES"))
                                elif rej_b0:
                                    conn.sendall(build_frame(PTYPE_NORMAL_INFO, b"E_STATES"))
                                elif entry is None:
                                    conn.sendall(build_frame(PTYPE_FILE_CAN, b"File not found"))
                                else:
                                    dl_open = True
                                    dl_path = req_p
                                    dl_buf = entry[0]
                                    md5_ascii = (
                                        (b"0" * 32)
                                        if use_zero_md5
                                        else hashlib.md5(dl_buf).hexdigest().encode("ascii")
                                    )
                                    conn.sendall(build_frame(PTYPE_FILE_MD5, md5_ascii))
                            elif fr.ptype == PTYPE_FILE_VIEW:
                                n_blk = max(1, (len(dl_buf) + FILE_BLOCK_BYTES - 1) // FILE_BLOCK_BYTES)
                                conn.sendall(
                                    build_frame(
                                        PTYPE_FILE_VIEW,
                                        struct.pack(">IH", n_blk, FILE_BLOCK_BYTES),
                                    )
                                )
                            elif fr.ptype == PTYPE_FILE_DATA and len(fr.payload) >= 4:
                                (seq,) = struct.unpack(">I", fr.payload[:4])
                                with self.lock:
                                    self.blocks_requested.append((dl_path, seq))
                                off = (seq - 1) * FILE_BLOCK_BYTES
                                blk = dl_buf[off : off + FILE_BLOCK_BYTES]
                                conn.sendall(build_frame(PTYPE_FILE_DATA, struct.pack(">I", seq) + blk))
                            elif fr.ptype == PTYPE_FILE_END:
                                n_blk = max(1, (len(dl_buf) + FILE_BLOCK_BYTES - 1) // FILE_BLOCK_BYTES)
                                with self.lock:
                                    self.end_frames += 1
                                    last_seq = (
                                        self.blocks_requested[-1][1]
                                        if self.blocks_requested and self.blocks_requested[-1][0] == dl_path
                                        else 0
                                    )
                                    suppress = self.suppress_early_end_ack and last_seq < n_blk
                                if not suppress:
                                    dl_open = False
                                    conn.sendall(build_frame(PTYPE_FILE_END, b"ok\r\n"))
                            elif fr.ptype == PTYPE_FILE_CAN:
                                dl_open = False
                                with self.lock:
                                    self.can_frames += 1
        finally:
            try:
                self.srv.close()
            except OSError:
                pass


# =============================================================================
# 1. Protocol Prefix-Chunk Verification, Clean 0xB4/0xB5 Handle Reset & Timeline
# =============================================================================


def test_verify_or_download_protocol_and_zero_crlf_invariants() -> None:
    # Zero device-specific display imports in `z1_monitor/core/**`
    core_dir = REPO_ROOT / "z1_monitor" / "core"
    for py_path in sorted(core_dir.glob("*.py")):
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "displays" not in alias.name, f"Forbidden display import in {py_path}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "displays" not in node.module, f"Forbidden display import in {py_path}: {node.module}"

    # 1A. Timeline cumulative byte-offset curve (including large tail PNG thumbnail) & tool guard
    nc_with_thumb = _build_nc_bytes(
        "Medallion With Tail Thumbnail",
        move_lines=400,
        tool_num=3,
        thumbnail_bytes=48000,
    )
    tl = parse_nc_timeline(nc_with_thumb, filename="cube.nc")
    assert tl.raw_size_bytes == len(nc_with_thumb)
    # Near end of motion (line 410, right before 48 KB thumbnail), line ratio is ~42%, byte % is much smaller!
    raw_lines_keep = nc_with_thumb.splitlines(keepends=True)
    exact_pct_at_350 = (sum(len(l) for l in raw_lines_keep[:350]) / len(nc_with_thumb)) * 100.0
    est_pct_at_350 = tl.expected_file_pct(350)
    assert est_pct_at_350 is not None
    assert abs(est_pct_at_350 - exact_pct_at_350) < 0.8
    # Tool boundary guard: None near initial M6 (line <= ~35), 3 in steady cut
    assert tl.expected_tool_at_line(15) is None
    assert tl.expected_tool_at_line(200) == 3

    # SdJobVerification model round-trip & __all__ export
    assert "SdJobVerification" in core_models.__all__
    ver_m = SdJobVerification(
        verified=True,
        epoch=4,
        sd_path="/sd/gcodes/cube.nc",
        local_sha256="abc123",
        size_bytes=len(nc_with_thumb),
        sd_md5="0123456789abcdef0123456789abcdef",
        prefix_blocks_read=4,
    )
    assert SdJobVerification.ensure(ver_m.to_dict()) == ver_m

    # Coalesced single 0x90 packet (`File opened: ... Size:` + `file: ..., 0.0 % complete`)
    # preserves `size_bytes` and `restarted_or_opened`!
    coal_tracker = PoliteCoexistenceTracker()
    coal_console = ConsoleLineAssembler()
    _, coal_prog, _ = coal_tracker.on_frame(
        MakeraFrame(
            PTYPE_NORMAL_INFO,
            (
                b"File opened:/sd/gcodes/x.nc Size:50000\n"
                b"file: /sd/gcodes/x.nc, 0.0 % complete, elapsed time: 00:00:00\n"
            ),
        ),
        coal_console,
        now_mono=1.0,
    )
    assert coal_prog is not None
    assert coal_prog.size_bytes == 50000
    assert coal_prog.pct == 0.0
    assert coal_prog.restarted_or_opened is True
    assert coal_tracker.sd_size_bytes == 50000

    # 1B. Multi-block (> 4 blocks = ~65 KB) prefix-chunk probe + clean handle close on real wire protocol
    v1_bytes = _build_nc_bytes("Large Relief V1", move_lines=1650, tool_num=1, z_depth=-0.200)
    assert len(v1_bytes) > 6 * FILE_BLOCK_BYTES  # >= 7 blocks (> 4 prefix blocks!)

    # Same-byte-length prefix edit (first chunk differs, total byte length identical!)
    v2_same_size_prefix = _build_nc_bytes(
        "Large Relief V2",
        move_lines=1650,
        tool_num=1,
        z_depth=-0.450,
        pad_to_size=len(v1_bytes),
    )
    assert len(v2_same_size_prefix) == len(v1_bytes)
    assert v2_same_size_prefix[:FILE_BLOCK_BYTES] != v1_bytes[:FILE_BLOCK_BYTES]

    # Same-byte-length tail-only edit (first 4 blocks 100% identical, only tail bytes differ!)
    tail_target = b"G0 Z5.000\nM5\nM30\n"
    tail_replacement = b"G0 Z8.500\nM5\nM30\n"
    assert len(tail_target) == len(tail_replacement)
    assert v1_bytes.endswith(tail_target)
    v3_same_size_tail = v1_bytes[: -len(tail_target)] + tail_replacement
    assert len(v3_same_size_tail) == len(v1_bytes)
    assert v3_same_size_tail[: 4 * FILE_BLOCK_BYTES] == v1_bytes[: 4 * FILE_BLOCK_BYTES]

    mock = _MockZ1SameNameServer()
    mock.set_sd_file("/sd/gcodes/relief.nc", v1_bytes)
    cli = MakeraZ1TcpMonitorClient()
    try:
        cli.connect("127.0.0.1", port=mock.port, auto_reconnect=False)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and not cli.connected:
            time.sleep(0.02)
        assert cli.connected is True

        # Identical cached bytes -> reads ONLY blocks 1..4, closes cleanly via 0xB4, matched=True!
        r_match = cli.verify_or_download_sd_file("/sd/gcodes/relief.nc", v1_bytes, prefix_blocks=4)
        assert r_match.matched is True
        assert r_match.prefix_blocks_read == 4
        assert r_match.total_blocks >= 7
        assert r_match.full_bytes is None
        assert [seq for _, seq in mock.blocks_requested] == [1, 2, 3, 4]
        assert mock.open_transfer_leak_errors == []

        # Immediate second 0xB0 probe when firmware suppresses early 0xB4 ack -> falls back to 0xB5 cleanly!
        mock.suppress_early_end_ack = True
        mock.blocks_requested.clear()
        r_match2 = cli.verify_or_download_sd_file("/sd/gcodes/relief.nc", v1_bytes, prefix_blocks=4)
        assert r_match2.matched is True
        assert mock.can_frames >= 1
        assert mock.open_transfer_leak_errors == []
        mock.suppress_early_end_ack = False

        # Same-size prefix edit -> catches "prefix_mismatch" at block 4 and finishes blocks 5..N in ONE 0xB0!
        starts_before = len(mock.file_starts)
        mock.set_sd_file("/sd/gcodes/relief.nc", v2_same_size_prefix)
        mock.blocks_requested.clear()
        r_prefix_diff = cli.verify_or_download_sd_file("/sd/gcodes/relief.nc", v1_bytes, prefix_blocks=4)
        assert r_prefix_diff.matched is False
        assert r_prefix_diff.mismatch_reason == "prefix_mismatch"
        assert r_prefix_diff.full_bytes == v2_same_size_prefix
        assert len(mock.file_starts) == starts_before + 1  # Single 0xB0 session!
        assert [seq for _, seq in mock.blocks_requested] == list(range(1, r_prefix_diff.total_blocks + 1))

        # Same-size tail-only edit -> catches "md5_mismatch" via 0xB1 and finishes full download in ONE 0xB0!
        starts_before = len(mock.file_starts)
        mock.set_sd_file("/sd/gcodes/relief.nc", v3_same_size_tail)
        mock.blocks_requested.clear()
        r_tail_diff = cli.verify_or_download_sd_file("/sd/gcodes/relief.nc", v1_bytes, prefix_blocks=4)
        assert r_tail_diff.matched is False
        assert r_tail_diff.mismatch_reason == "md5_mismatch"
        assert r_tail_diff.full_bytes == v3_same_size_tail
        assert len(mock.file_starts) == starts_before + 1
        assert mock.open_transfer_leak_errors == []
    finally:
        cli.disconnect()
        mock.close()


# =============================================================================
# 2. First Load: Stale vs Identical Same-Name Cached .NC & Anti-Loop Guarantee
# =============================================================================


def test_first_load_same_name_stale_vs_identical_and_anti_loop(tmp_path: Path) -> None:
    uploads_dir = tmp_path / "first_load_uploads"
    v1_bytes = _build_nc_bytes("Coin Obverse V1", move_lines=1500, tool_num=1, z_depth=-0.15)
    v2_bytes = _build_nc_bytes(
        "Coin Obverse V2 Deep",
        move_lines=1500,
        tool_num=1,
        second_tool_num=2,
        z_depth=-0.40,
    )
    assert len(v1_bytes) > 5 * FILE_BLOCK_BYTES

    mock = _MockZ1SameNameServer()
    mock.set_sd_file("/sd/gcodes/knot - OBVERSE.nc", v1_bytes)

    # 2A. First load with IDENTICAL cached .nc -> probes <= 4 chunks once, no full download, zero loop!
    svc_match = MonitorService(start_discovery=False, uploads_dir=uploads_dir, auto_sd_download=True)
    svc_match.AUTO_VERIFY_SETTLE_SEC = 0.03
    try:
        svc_match.register_gcode("knot - OBVERSE.nc", v1_bytes, source="upload", select=True, persist=True)
        time.sleep(0.01)
        svc_match.connect("127.0.0.1", port=mock.port, auto_reconnect=False)

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not svc_match.get_sd_verification_model().verified:
            time.sleep(0.02)

        ver_info = svc_match.get_sd_verification_model()
        assert ver_info.verified is True
        assert ver_info.prefix_blocks_read == 4
        assert [seq for _, seq in mock.blocks_requested] == [1, 2, 3, 4]  # Did NOT pull blocks 5..N!
        assert svc_match.get_status()["job"]["source"] == "upload"  # Preserved local entry!
        assert mock.file_starts == ["/sd/gcodes/knot - OBVERSE.nc"]

        # Push multiple Idle status polls -> strictly ZERO additional 0xB0 requests (anti-loop!)
        for _ in range(5):
            mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
            time.sleep(0.03)
        assert mock.file_starts == ["/sd/gcodes/knot - OBVERSE.nc"]
    finally:
        svc_match.shutdown()

    # 2B. First load with STALE same-name cached .nc (even when firmware returns 0*32 MD5 & tail changed,
    #     plus when prefix changed!) -> detects mismatch, downloads V2 & updates timeline!
    mock.file_starts.clear()
    mock.blocks_requested.clear()
    mock.set_sd_file("/sd/gcodes/knot - OBVERSE.nc", v2_bytes)

    svc_stale = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "stale_uploads",
        auto_sd_download=True,
    )
    svc_stale.AUTO_VERIFY_SETTLE_SEC = 0.03
    try:
        svc_stale.register_gcode("knot - OBVERSE.nc", v1_bytes, source="upload", select=True, persist=True)
        assert svc_stale.get_status()["job"]["title"] == "Coin Obverse V1"
        assert svc_stale.get_status()["job"]["tool_count"] == 1

        time.sleep(0.01)
        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:1,1,-0.2|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:18,2.0,6>"
            )
            mock.progress_payload = (
                b"file: /sd/gcodes/knot\x01-\x01OBVERSE.nc, 2.0 % complete, elapsed time: 00:00:06\n"
            )
        svc_stale.connect("127.0.0.1", port=mock.port, auto_reconnect=False)

        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            st = svc_stale.get_status()
            if st["job"]["title"] == "Coin Obverse V2 Deep":
                break
            time.sleep(0.03)

        assert st["job"]["loaded"] is True
        assert st["job"]["filename"] == "knot - OBVERSE.nc"
        assert st["job"]["title"] == "Coin Obverse V2 Deep"
        assert st["job"]["tool_count"] == 2
        assert st["job"]["source"] == "sd_download"
        assert mock.file_starts == ["/sd/gcodes/knot - OBVERSE.nc"]

        # Subsequent Run ticks MUST NOT re-download in a loop!
        for _ in range(5):
            mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
            time.sleep(0.03)
        assert mock.file_starts == ["/sd/gcodes/knot - OBVERSE.nc"]

        # Verify 0xA2 `progress` command had ZERO \r or \n!
        assert len(mock.ctrl_multi_payloads) >= 1
        for raw_cmd in mock.ctrl_multi_payloads:
            assert b"\r" not in raw_cmd and b"\n" not in raw_cmd
    finally:
        svc_stale.shutdown()
        mock.close()


# =============================================================================
# 3. State Transitions: Idle->Run, Tool->Run, Tool->Hold->Run, Tool->Idle->Run
# =============================================================================


def test_idle_to_run_and_tool_change_transitions_reload_same_name_job(tmp_path: Path) -> None:
    uploads_dir = tmp_path / "transition_uploads"
    v1 = _build_nc_bytes("Knot Pass V1", move_lines=300, tool_num=1, second_tool_num=2, z_depth=-0.15)
    v2 = _build_nc_bytes("Knot Pass V2 Idle Edit", move_lines=420, tool_num=1, second_tool_num=2, z_depth=-0.25)
    v3 = _build_nc_bytes("Knot Pass V3 Tool Swap Edit", move_lines=520, tool_num=1, second_tool_num=2, z_depth=-0.35)
    v4 = _build_nc_bytes("Knot Pass V4 Tool-Hold-Run Edit", move_lines=620, tool_num=1, second_tool_num=2, z_depth=-0.45)
    v5 = _build_nc_bytes("Knot Pass V5 Tool-Idle-Run Edit", move_lines=720, tool_num=1, second_tool_num=2, z_depth=-0.55)

    mock = _MockZ1SameNameServer()
    mock.set_sd_file("/sd/gcodes/knot.nc", v1)

    svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir, auto_sd_download=True)
    svc.AUTO_VERIFY_SETTLE_SEC = 0.03
    svc.tcp_client.tracker.progress_min_interval_sec = 0.2
    try:
        svc.register_gcode("knot.nc", v1, source="upload", select=True, persist=True)
        time.sleep(0.01)
        svc.connect("127.0.0.1", port=mock.port, auto_reconnect=False)

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not svc.get_sd_verification_model().verified:
            time.sleep(0.02)
        assert svc.get_status()["job"]["title"] == "Knot Pass V1"

        # 3A. User modifies `/sd/gcodes/knot.nc` on machine while Idle, then starts job (`Idle -> Run`)
        #     emitting an initial `File opened:/sd/gcodes/knot.nc Size:<len(v2)>` console line!
        mock.set_sd_file("/sd/gcodes/knot.nc", v2)
        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:1,2,-0.25|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:20,4.0,5>"
            )
            mock.progress_payload = (
                b"file: /sd/gcodes/knot.nc, 4.0 % complete, elapsed time: 00:00:05\n"
            )
        mock.push_frames(
            build_frame(
                PTYPE_NORMAL_INFO,
                f"File opened:/sd/gcodes/knot.nc Size:{len(v2)}\n".encode("utf-8"),
            ),
            build_frame(PTYPE_STATUS_RES, mock.status_payload),
        )

        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            if svc.get_status()["job"]["title"] == "Knot Pass V2 Idle Edit":
                break
            time.sleep(0.03)
        assert svc.get_status()["job"]["title"] == "Knot Pass V2 Idle Edit"

        # 3B. Machine pauses for Tool Change (`Run -> Tool`), user edits `knot.nc` under same name
        #     (different byte length `len(v3) != len(v2)` even though `File opened:` earlier set `len(v2)`!),
        #     then resumes (`Tool -> Run`) -> downloads `v3` ONCE and NEVER loops on subsequent `0x81` ticks!
        with mock.lock:
            mock.status_payload = (
                b"<Tool|MPos:0,0,15|WPos:0,0,15|F:0,0,100|S:0,0,100|T:1,0,2|P:215,50.0,60>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
        time.sleep(0.06)

        mock.set_sd_file("/sd/gcodes/knot.nc", v3)
        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:1,1,-0.35|F:320,320,100|S:12000,12000,100|T:2,0,-1|P:310,57.0,62>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))

        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            if svc.get_status()["job"]["title"] == "Knot Pass V3 Tool Swap Edit":
                break
            time.sleep(0.03)
        assert svc.get_status()["job"]["title"] == "Knot Pass V3 Tool Swap Edit"
        starts_after_v3 = len(mock.file_starts)
        for _ in range(6):
            mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
            time.sleep(0.12)  # Span > 0.7s past 0.5s sd_transfer_active_until window!
        assert len(mock.file_starts) == starts_after_v3

        # 3C. `Tool -> Hold -> Run` (armed in Tool, stepped through Hold before Run)!
        with mock.lock:
            mock.status_payload = (
                b"<Tool|MPos:0,0,15|WPos:0,0,15|F:0,0,100|S:0,0,100|T:1,0,2|P:260,50.0,70>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
        time.sleep(0.06)
        with mock.lock:
            mock.status_payload = (
                b"<Hold|MPos:0,0,15|WPos:0,0,15|F:0,0,100|S:0,0,100|T:2,0,-1|P:261,50.0,71>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
        time.sleep(0.06)

        mock.set_sd_file("/sd/gcodes/knot.nc", v4)
        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:2,2,-0.45|F:320,320,100|S:12000,12000,100|T:2,0,-1|P:265,43.0,73>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))

        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            if svc.get_status()["job"]["title"] == "Knot Pass V4 Tool-Hold-Run Edit":
                break
            time.sleep(0.03)
        assert svc.get_status()["job"]["title"] == "Knot Pass V4 Tool-Hold-Run Edit"

        # 3D. `Tool -> Idle -> Run` (user aborts at tool change, edits same-name job, restarts)!
        with mock.lock:
            mock.status_payload = (
                b"<Tool|MPos:0,0,15|WPos:0,0,15|F:0,0,100|S:0,0,100|T:1,0,2|P:310,50.0,80>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
        time.sleep(0.05)
        with mock.lock:
            mock.status_payload = (
                b"<Idle|MPos:0,0,5|WPos:0,0,5|F:0,0,100|S:0,0,100|T:1,0,-1>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
        time.sleep(0.05)

        mock.set_sd_file("/sd/gcodes/knot.nc", v5)
        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:1,1,-0.55|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:15,2.0,3>"
            )
            mock.progress_payload = (
                b"file: /sd/gcodes/knot.nc, 2.0 % complete, elapsed time: 00:00:03\n"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))

        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            if svc.get_status()["job"]["title"] == "Knot Pass V5 Tool-Idle-Run Edit":
                break
            time.sleep(0.03)
        assert svc.get_status()["job"]["title"] == "Knot Pass V5 Tool-Idle-Run Edit"

        # 3E. Unsolicited Studio SD transfer frames (`0xB0`..`0xB4`) while Idle invalidate sync latch
        #     and reload V6 automatically once polite Studio backoff expires!
        v6 = _build_nc_bytes("Knot Pass V6 Studio Upload", move_lines=780, tool_num=1, second_tool_num=2, z_depth=-0.60)
        with mock.lock:
            mock.status_payload = (
                b"<Idle|MPos:0,0,5|WPos:0,0,5|F:0,0,100|S:0,0,100|T:1,0,-1>"
            )
        svc.tcp_client.tracker.sd_backoff_sec = 0.12
        mock.set_sd_file("/sd/gcodes/knot.nc", v6)
        mock.push_frames(
            build_frame(PTYPE_STATUS_RES, mock.status_payload),
            build_frame(PTYPE_NORMAL_INFO, b"upload /sd/gcodes/knot.nc\n"),
        )
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if svc.get_status()["job"]["title"] == "Knot Pass V6 Studio Upload":
                break
            time.sleep(0.03)
        assert svc.get_status()["job"]["title"] == "Knot Pass V6 Studio Upload"
        assert mock.open_transfer_leak_errors == []
    finally:
        svc.shutdown()
        mock.close()


# =============================================================================
# 4. Live Progress Mismatch Indicators & Graceful Run-State E_STATES Recovery
# =============================================================================


def test_live_progress_mismatch_indicators_and_e_states_graceful_fallback(tmp_path: Path) -> None:
    uploads_dir = tmp_path / "mismatch_uploads"
    v1_t1 = _build_nc_bytes("Crest V1 T1 Short", move_lines=220, tool_num=1, z_depth=-0.20)
    v2_long = _build_nc_bytes("Crest V2 Double Length", move_lines=900, tool_num=1, z_depth=-0.25)
    v3_t2 = _build_nc_bytes("Crest V3 Tool T2 Engraving", move_lines=900, tool_num=2, z_depth=-0.10)
    v4_locked_edit = _build_nc_bytes("Crest V4 Deferred After E_STATES", move_lines=1050, tool_num=2, z_depth=-0.12)

    mock = _MockZ1SameNameServer()
    mock.set_sd_file("/sd/gcodes/crest.nc", v1_t1)

    svc = MonitorService(start_discovery=False, uploads_dir=uploads_dir, auto_sd_download=True)
    svc.AUTO_VERIFY_SETTLE_SEC = 0.03
    svc.tcp_client.tracker.progress_min_interval_sec = 0.2
    try:
        svc.register_gcode("crest.nc", v1_t1, source="upload", select=True, persist=True)
        time.sleep(0.01)
        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:1,1,-0.2|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:40,18.0,12>"
            )
            mock.progress_payload = (
                b"file: /sd/gcodes/crest.nc, 18.0 % complete, elapsed time: 00:00:12\n"
            )
        svc.connect("127.0.0.1", port=mock.port, auto_reconnect=False)

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not svc.get_sd_verification_model().verified:
            time.sleep(0.02)
        assert svc.get_status()["job"]["title"] == "Crest V1 T1 Short"

        # 4A. `(played_lines, file_pct)` curve mismatch:
        # Cached `v1_t1` has ~232 lines (so line 120 expects ~51% file_pct).
        # Machine actually has 900-line `v2_long` (so line 120 reports `13.0%` file_pct -> >35% divergence!).
        mock.set_sd_file("/sd/gcodes/crest.nc", v2_long)
        starts_before = len(mock.file_starts)

        # Single divergent poll (streak == 1 < 2) MUST NOT trigger yet!
        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:2,2,-0.25|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:120,13.0,30>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
        time.sleep(0.06)
        assert len(mock.file_starts) == starts_before

        # Second consecutive divergent poll (streak == 2) -> triggers verification & reloads `v2_long`!
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if svc.get_status()["job"]["title"] == "Crest V2 Double Length":
                break
            time.sleep(0.03)
        assert svc.get_status()["job"]["title"] == "Crest V2 Double Length"

        # 4B. Active tool contradiction (`active_tool=2` in steady Run when cached `v2_long` only uses T1):
        mock.set_sd_file("/sd/gcodes/crest.nc", v3_t2)
        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:3,3,-0.1|F:420,420,100|S:12000,12000,100|T:2,0,-1|P:200,22.0,55>"
            )
        for _ in range(3):
            mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
            time.sleep(0.04)

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if svc.get_status()["job"]["title"] == "Crest V3 Tool T2 Engraving":
                break
            time.sleep(0.03)
        assert svc.get_status()["job"]["title"] == "Crest V3 Tool T2 Engraving"

        # 4B-bis. Anti-loop guarantee on quirky telemetry when SD file is ALREADY byte-identical:
        # Push divergent `file_pct` (85% at line 200 of 900) while SD still holds exact `v3_t2` ->
        # probes SD once, confirms match, suppresses repeat triggers on subsequent divergent ticks!
        starts_before_quirk = len(mock.file_starts)
        quirky_status = (
            b"<Run|MPos:0,0,0|WPos:3,3,-0.1|F:420,420,100|S:12000,12000,100|T:2,0,-1|P:200,88.0,58>"
        )
        with mock.lock:
            mock.status_payload = quirky_status
        mock.push_frames(build_frame(PTYPE_STATUS_RES, quirky_status))
        time.sleep(0.04)
        mock.push_frames(build_frame(PTYPE_STATUS_RES, quirky_status))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(mock.file_starts) < starts_before_quirk + 1:
            time.sleep(0.03)
        time.sleep(0.08)
        assert len(mock.file_starts) == starts_before_quirk + 1
        # Further quirky ticks MUST NOT re-probe in an infinite loop!
        for _ in range(5):
            mock.push_frames(build_frame(PTYPE_STATUS_RES, quirky_status))
            time.sleep(0.04)
        assert len(mock.file_starts) == starts_before_quirk + 1

        # 4C-1. Deferred post-`E_STATES` recovery on `Run -> Tool` (`#57` Bug 3A):
        # `_verified_job_state` is ALREADY latched on `v3_t2`, then `detail_tool` (`T1 != T2`) fires mid-Run
        # while `0xB0` is rejected with `E_STATES` -> ZERO blind retries over >0.80s in `Run`, and
        # immediate deferred reload when entering `Tool`!
        v4_tool_deferred = _build_nc_bytes("Crest V4 Deferred On Tool", move_lines=960, tool_num=1, z_depth=-0.11)
        mock.reject_b0_in_run = True
        mock.set_sd_file("/sd/gcodes/crest.nc", v4_tool_deferred, timestamp="20261117235800")
        starts_before_tool_def = len(mock.file_starts)

        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:4,4,-0.11|F:420,420,100|S:12000,12000,100|T:1,0,-1|P:300,32.0,90>"
            )
        for _ in range(3):
            mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
            time.sleep(0.04)

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(mock.file_starts) < starts_before_tool_def + 1:
            time.sleep(0.03)
        # Span 0.85s (> 0.75s, well past protocol.py's 0.5s sd_transfer_active_until!) during `Run`:
        # MUST stay strictly 1 `0xB0` attempt (zero 0.5s blind-retry loop!)!
        for _ in range(7):
            mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
            time.sleep(0.125)
        assert len(mock.file_starts) == starts_before_tool_def + 1
        assert any(cmd == b"ls -s /sd/gcodes" for cmd in mock.ctrl_multi_payloads)

        # Transition `Run -> Tool` -> deferred verify runs immediately during `Tool` and loads `v4_tool_deferred`!
        with mock.lock:
            mock.status_payload = (
                b"<Tool|MPos:0,0,15|WPos:0,0,15|F:0,0,100|S:0,0,100|T:1,0,2|P:310,33.0,95>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if svc.get_status()["job"]["title"] == "Crest V4 Deferred On Tool":
                break
            time.sleep(0.03)
        assert svc.get_status()["job"]["title"] == "Crest V4 Deferred On Tool"

        # 4C-2. Graceful `E_STATES` handling on `detail_lines` during `Run` + deferred recovery on
        #       real Z1 `<Idle|...|P:N,100.0>` completion frame (`is_completed_idle == True`, `#57` Bug 2 & 3B)!
        mock.set_sd_file("/sd/gcodes/crest.nc", v4_locked_edit, timestamp="20261117235900")
        starts_before_estates = len(mock.file_starts)

        with mock.lock:
            mock.status_payload = (
                b"<Run|MPos:0,0,0|WPos:4,4,-0.12|F:420,420,100|S:12000,12000,100|T:2,0,-1|P:1010,95.0,180>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(mock.file_starts) < starts_before_estates + 1:
            time.sleep(0.03)
        # Wait 0.85s (> 0.75s) across repeated `Run` frames & 0.2s background ticks -> strictly 1 `0xB0`!
        for _ in range(7):
            mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
            time.sleep(0.125)
        assert len(mock.file_starts) == starts_before_estates + 1
        for cmd in mock.ctrl_multi_payloads:
            assert b"\r" not in cmd and b"\n" not in cmd

        # Real Z1 completion frame (`<Idle|...|P:1050,100.0,195>` where `has_p_field` & `file_pct >= 99.9`):
        # `_force_completed_idle_verify` reloads `v4_locked_edit` ONCE and stops!
        with mock.lock:
            mock.status_payload = (
                b"<Idle|MPos:0,0,5|WPos:0,0,5|F:0,0,100|S:0,0,100|T:2,0,-1|P:1050,100.0,195>"
            )
        mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if svc.get_status()["job"]["title"] == "Crest V4 Deferred After E_STATES":
                break
            time.sleep(0.03)
        assert svc.get_status()["job"]["title"] == "Crest V4 Deferred After E_STATES"
        starts_after_comp = len(mock.file_starts)
        for _ in range(5):
            mock.push_frames(build_frame(PTYPE_STATUS_RES, mock.status_payload))
            time.sleep(0.12)
        assert len(mock.file_starts) == starts_after_comp
        assert mock.open_transfer_leak_errors == []
    finally:
        svc.shutdown()
        mock.close()


def test_placeholder_zero_md5_with_tail_size_edit_uses_ls_fallback(tmp_path: Path) -> None:
    """When firmware sends `0`*32 for `0xB1` MD5 and file > 4 blocks has a tail-only size edit, `ls -s` catches it."""
    v1 = _build_nc_bytes("Zero MD5 Relief V1", move_lines=1500, tool_num=1)
    # Append extra lines at the very tail (after block 4) so blocks 1..4 are 100% identical!
    v2_tail_added = v1[:-4] + (b"G1 X1.0000 Y1.0000 Z-0.2000 F400.0\n" * 45) + b"M30\n"
    assert v2_tail_added[: 4 * FILE_BLOCK_BYTES] == v1[: 4 * FILE_BLOCK_BYTES]
    # Keep same block count (within same 8192B final block) so ONLY exact byte size differs!
    if (len(v1) + FILE_BLOCK_BYTES - 1) // FILE_BLOCK_BYTES != (
        len(v2_tail_added) + FILE_BLOCK_BYTES - 1
    ) // FILE_BLOCK_BYTES:
        v2_tail_added = v1[:-4] + b"G1 X1.0 Y1.0\nM30\n"
    assert len(v2_tail_added) != len(v1)
    assert v2_tail_added[: 4 * FILE_BLOCK_BYTES] == v1[: 4 * FILE_BLOCK_BYTES]

    mock = _MockZ1SameNameServer()
    mock.zero_md5 = True
    mock.set_sd_file("/sd/gcodes/zero_md5_job.nc", v2_tail_added)

    svc = MonitorService(
        start_discovery=False,
        uploads_dir=tmp_path / "zero_md5_uploads",
        auto_sd_download=True,
    )
    svc.AUTO_VERIFY_SETTLE_SEC = 0.03
    try:
        svc.register_gcode("zero_md5_job.nc", v1, source="upload", select=True, persist=True)
        orig_lines = svc.get_status()["job"]["total_lines"]
        time.sleep(0.01)
        svc.connect("127.0.0.1", port=mock.port, auto_reconnect=False)

        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            st = svc.get_status()
            if st["job"]["total_lines"] > orig_lines:
                break
            time.sleep(0.03)

        assert st["job"]["source"] == "sd_download"
        assert st["job"]["total_lines"] > orig_lines
        assert b"ls -s /sd/gcodes" in mock.ctrl_multi_payloads
        assert mock.open_transfer_leak_errors == []
    finally:
        svc.shutdown()
        mock.close()
