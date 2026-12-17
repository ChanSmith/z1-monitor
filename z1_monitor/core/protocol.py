from __future__ import annotations

import hashlib
import logging
import math
import os
import queue
import re
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

FRAME_HEADER = b"\x86\x68"
FRAME_TAIL = b"\x55\xaa"

PTYPE_STATUS_RES = 0x81
PTYPE_DIAG_RES = 0x82
PTYPE_LOAD_INFO = 0x83
PTYPE_LOAD_FINISH = 0x84
PTYPE_LOAD_ERROR = 0x85
PTYPE_NORMAL_INFO = 0x90
PTYPE_CTRL_SINGLE = 0xA1
PTYPE_CTRL_MULTI = 0xA2
PTYPE_FILE_START = 0xB0
PTYPE_FILE_MD5 = 0xB1
PTYPE_FILE_VIEW = 0xB2
PTYPE_FILE_DATA = 0xB3
PTYPE_FILE_END = 0xB4
PTYPE_FILE_CAN = 0xB5
PTYPE_FILE_RETRY = 0xB6

FILE_BLOCK_BYTES = 8192
SD_TRANSFER_PTYPES = frozenset(range(0xB0, 0xB7))
SD_LOAD_PTYPES = frozenset((PTYPE_LOAD_INFO, PTYPE_LOAD_FINISH, PTYPE_LOAD_ERROR))

OVERRIDE_MIN_PCT = 10
OVERRIDE_MAX_PCT = 300
OVERRIDE_STEP_PCT = 10

# Default Makera Z1 3-axis travel envelope in machine coordinates (MPos, mm).
# Home (0, 0, 0) is at rear-right-top; reachable work area lies in negative space
# (X: 200 mm, Y: 200 mm, Z: 100 mm). Override via Z1TravelLimits or env vars.
DEFAULT_Z1_SOFT_LIMIT_X_MIN_MM = -200.0
DEFAULT_Z1_SOFT_LIMIT_X_MAX_MM = 0.0
DEFAULT_Z1_SOFT_LIMIT_Y_MIN_MM = -200.0
DEFAULT_Z1_SOFT_LIMIT_Y_MAX_MM = 0.0
DEFAULT_Z1_SOFT_LIMIT_Z_MIN_MM = -100.0
DEFAULT_Z1_SOFT_LIMIT_Z_MAX_MM = 0.0
SOFT_LIMIT_EPS_MM = 1e-3


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        return val if math.isfinite(val) else default
    except ValueError:
        return default


@dataclass(frozen=True)
class Z1TravelLimits:
    """Configurable Makera Z1 machine-coordinate (MPos) soft-limit travel bounds in mm."""

    x_min: float = DEFAULT_Z1_SOFT_LIMIT_X_MIN_MM
    x_max: float = DEFAULT_Z1_SOFT_LIMIT_X_MAX_MM
    y_min: float = DEFAULT_Z1_SOFT_LIMIT_Y_MIN_MM
    y_max: float = DEFAULT_Z1_SOFT_LIMIT_Y_MAX_MM
    z_min: float = DEFAULT_Z1_SOFT_LIMIT_Z_MIN_MM
    z_max: float = DEFAULT_Z1_SOFT_LIMIT_Z_MAX_MM

    def __post_init__(self) -> None:
        for axis, lo, hi in (
            ("X", self.x_min, self.x_max),
            ("Y", self.y_min, self.y_max),
            ("Z", self.z_min, self.z_max),
        ):
            if not (math.isfinite(lo) and math.isfinite(hi)):
                raise ValueError(f"Non-finite soft-limit bounds for {axis}: [{lo}, {hi}]")
            if lo >= hi:
                raise ValueError(f"Invalid soft-limit bounds for {axis}: min ({lo}) must be < max ({hi})")

    @classmethod
    def from_env(cls) -> "Z1TravelLimits":
        return cls(
            x_min=_env_float("Z1_MONITOR_SOFT_LIMIT_X_MIN", DEFAULT_Z1_SOFT_LIMIT_X_MIN_MM),
            x_max=_env_float("Z1_MONITOR_SOFT_LIMIT_X_MAX", DEFAULT_Z1_SOFT_LIMIT_X_MAX_MM),
            y_min=_env_float("Z1_MONITOR_SOFT_LIMIT_Y_MIN", DEFAULT_Z1_SOFT_LIMIT_Y_MIN_MM),
            y_max=_env_float("Z1_MONITOR_SOFT_LIMIT_Y_MAX", DEFAULT_Z1_SOFT_LIMIT_Y_MAX_MM),
            z_min=_env_float("Z1_MONITOR_SOFT_LIMIT_Z_MIN", DEFAULT_Z1_SOFT_LIMIT_Z_MIN_MM),
            z_max=_env_float("Z1_MONITOR_SOFT_LIMIT_Z_MAX", DEFAULT_Z1_SOFT_LIMIT_Z_MAX_MM),
        )

    def axis_bounds(self, axis: str) -> Tuple[float, float]:
        key = axis.upper()
        if key == "X":
            return (self.x_min, self.x_max)
        if key == "Y":
            return (self.y_min, self.y_max)
        if key == "Z":
            return (self.z_min, self.z_max)
        raise ValueError(f"Unknown axis: {axis!r}")

    def to_dict(self) -> Dict[str, float]:
        return {
            "x_min": float(self.x_min),
            "x_max": float(self.x_max),
            "y_min": float(self.y_min),
            "y_max": float(self.y_max),
            "z_min": float(self.z_min),
            "z_max": float(self.z_max),
        }


def clamp_override_pct(pct: int | float) -> int:
    """Clamp a feed or spindle override percentage to Makera Z1's valid 10..300% range."""
    return max(OVERRIDE_MIN_PCT, min(OVERRIDE_MAX_PCT, int(round(float(pct)))))


class Z1SoftLimitError(ValueError):
    """Raised when a Z1 job's projected machine coordinates exceed soft-limit travel bounds."""

    def __init__(
        self,
        message: str,
        *,
        violations: Optional[List[Dict[str, object]]] = None,
    ) -> None:
        super().__init__(message)
        self.violations: List[Dict[str, object]] = list(violations or [])


class Z1TransferError(RuntimeError):
    """Raised on Makera Z1 SD transfer timeout, framing, or checksum failure."""


class Z1TransferRejectedError(Z1TransferError):
    """Raised when the CNC rejects an SD list/download/upload (offline, missing file, or busy)."""


class Z1TransferCancelledError(Z1TransferRejectedError):
    """Raised when an active SD upload/download is explicitly cancelled by the user."""


def _build_crc16_xmodem_table() -> Tuple[int, ...]:
    table = []
    for i in range(256):
        crc = i << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
        table.append(crc)
    return tuple(table)


_CRC16_TABLE = _build_crc16_xmodem_table()


def crc16_xmodem(data: bytes | bytearray | memoryview) -> int:
    """Compute CRC-16/XMODEM (poly 0x1021, init 0x0000) over `data`."""
    crc = 0x0000
    tbl = _CRC16_TABLE
    for b in data:
        crc = ((crc << 8) & 0xFFFF) ^ tbl[((crc >> 8) ^ b) & 0xFF]
    return crc


def build_frame(ptype: int, payload: bytes | bytearray = b"") -> bytes:
    """
    Build a native Makera Z1 binary wire frame:
    [0x86 0x68] [uint16 BE len = 1 + len(payload) + 2] [uint8 ptype] [payload]
    [uint16 BE CRC16-XMODEM over len+ptype+payload] [0x55 0xAA]
    """
    if not (0 <= ptype <= 0xFF):
        raise ValueError(f"ptype out of uint8 range: {ptype}")
    payload_bytes = bytes(payload)
    length = 1 + len(payload_bytes) + 2
    if length > 0xFFFF:
        raise ValueError(f"Frame payload too large ({len(payload_bytes)} bytes)")
    body = struct.pack(">HB", length, ptype) + payload_bytes
    crc = crc16_xmodem(body)
    return FRAME_HEADER + body + struct.pack(">H", crc) + FRAME_TAIL


def build_ctrl_multi_frame(cmd: bytes | bytearray | memoryview | str) -> bytes:
    """
    Build a Makera Z1 `PTYPE_CTRL_MULTI` (`0xA2`) console command frame.
    Matches OEM Makera framing: `0xA2` payloads MUST NOT be newline-terminated
    (LPC1768 `SerialConsole.cpp` assigns the exact payload length and `shift_parameter`
    splits only on `' '`, so a trailing `\\r` or `\\n` causes `Unsupported command`).
    """
    raw = cmd.encode("utf-8") if isinstance(cmd, str) else bytes(cmd)
    payload = raw.rstrip(b"\r\n")
    return build_frame(PTYPE_CTRL_MULTI, payload)


def build_feed_override_frame(pct: int) -> bytes:
    """Build a Makera Z1 `0xA2` feed-rate override frame (`M220 S<pct>`, no trailing newline)."""
    clamped = clamp_override_pct(pct)
    return build_ctrl_multi_frame(f"M220 S{clamped}")


def build_spindle_override_frame(pct: int) -> bytes:
    """Build a Makera Z1 `0xA2` spindle-speed override frame (`M223 S<pct>`, no trailing newline)."""
    clamped = clamp_override_pct(pct)
    return build_ctrl_multi_frame(f"M223 S{clamped}")


JOG_MAX_STEP_MM = 50.0
JOG_MIN_FEED_MM_MIN = 30.0
JOG_MAX_FEED_MM_MIN = 2500.0


def _format_gcode_num(val: float) -> str:
    s = f"{float(val):.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def build_jog_frames(
    dx: Optional[float] = None,
    dy: Optional[float] = None,
    dz: Optional[float] = None,
    feed: Optional[float] = 600.0,
) -> Tuple[bytes, bytes, bytes]:
    """
    Build safe Makera Z1 / Smoothieware relative jog MDI frames (`0xA2`, no trailing newline),
    matching Makera Studio's native `G91` / `G0 ...` / `G90` jog sequence:
      1. `G91` (relative mode)
      2. `G0 [X<dx>] [Y<dy>] [Z<dz>] [F<feed>]` (clamped per-step <= 50 mm, feed 30..2500 mm/min)
      3. `G90` (always restore absolute mode)
    """
    parts: List[str] = ["G0"]
    for axis, val in (("X", dx), ("Y", dy), ("Z", dz)):
        if val is not None:
            fval = float(val)
            if abs(fval) > JOG_MAX_STEP_MM:
                raise ValueError(f"Jog step {axis}={fval} mm exceeds safety limit (+/-{JOG_MAX_STEP_MM} mm)")
            if abs(fval) >= 1e-4:
                parts.append(f"{axis}{_format_gcode_num(fval)}")
    if len(parts) == 1:
        raise ValueError("Jog requires at least one non-zero axis delta (dx, dy, or dz)")
    if feed is not None:
        clamped_feed = max(JOG_MIN_FEED_MM_MIN, min(JOG_MAX_FEED_MM_MIN, float(feed)))
        parts.append(f"F{_format_gcode_num(clamped_feed)}")
    return (
        build_ctrl_multi_frame("G91"),
        build_ctrl_multi_frame(" ".join(parts)),
        build_ctrl_multi_frame("G90"),
    )


def build_goto_frames(
    x: Optional[float] = None,
    y: Optional[float] = None,
    z: Optional[float] = None,
    feed: Optional[float] = 1000.0,
) -> Tuple[bytes, bytes]:
    """
    Build safe Makera Z1 / Smoothieware absolute goto MDI frames (`0xA2`, no trailing newline):
      1. `G90` (absolute work coordinate mode)
      2. `G0 [X<x>] [Y<y>] [Z<z>] [F<feed>]`
    """
    parts: List[str] = ["G0"]
    for axis, val in (("X", x), ("Y", y), ("Z", z)):
        if val is not None:
            fval = float(val)
            if abs(fval) > 1000.0:
                raise ValueError(f"Goto coordinate {axis}={fval} mm out of range (+/-1000 mm)")
            parts.append(f"{axis}{_format_gcode_num(fval)}")
    if len(parts) == 1:
        raise ValueError("Goto requires at least one target coordinate (x, y, or z)")
    if feed is not None:
        clamped_feed = max(JOG_MIN_FEED_MM_MIN, min(JOG_MAX_FEED_MM_MIN, float(feed)))
        parts.append(f"F{_format_gcode_num(clamped_feed)}")
    return (
        build_ctrl_multi_frame("G90"),
        build_ctrl_multi_frame(" ".join(parts)),
    )


QUICK_MOVE_TARGETS: Dict[str, str] = {
    "clearance": "M496.1",
    "work_origin": "M496.2",
    "anchor1": "M496.3",
    "anchor2": "M496.4",
}

_QUICK_MOVE_ALIASES: Dict[str, str] = {
    "clearance": "clearance",
    "park": "clearance",
    "m496.1": "clearance",
    "work_origin": "work_origin",
    "work-origin": "work_origin",
    "workorigin": "work_origin",
    "origin": "work_origin",
    "m496.2": "work_origin",
    "anchor1": "anchor1",
    "anchor_1": "anchor1",
    "anchor-1": "anchor1",
    "m496.3": "anchor1",
    "anchor2": "anchor2",
    "anchor_2": "anchor2",
    "anchor-2": "anchor2",
    "m496.4": "anchor2",
}


def normalize_quick_move_target(target: Optional[str]) -> Tuple[str, str]:
    """Validate and normalize a Makera Z1 M496.x quick-move preset target."""
    raw = str(target or "").strip().lower()
    canon = _QUICK_MOVE_ALIASES.get(raw)
    if canon is None:
        valid = ", ".join(QUICK_MOVE_TARGETS.keys())
        raise ValueError(f"Unsupported quick_move target '{target}'. Expected one of: {valid}")
    return canon, QUICK_MOVE_TARGETS[canon]


def build_quick_move_frame(target: str) -> bytes:
    """
    Build a Makera Z1 `0xA2` (`PTYPE_CTRL_MULTI`) M496.x quick-move frame with NO trailing newline:
      - `clearance`   -> `M496.1` (lifts Z to clearance, moves XY to clearance park)
      - `work_origin` -> `M496.2` (lifts Z to clearance, moves XY to active WCS X0 Y0)
      - `anchor1`     -> `M496.3` (lifts Z to clearance, moves XY to Anchor 1)
      - `anchor2`     -> `M496.4` (lifts Z to clearance, moves XY to Anchor 2)
    """
    _, gcode = normalize_quick_move_target(target)
    return build_ctrl_multi_frame(gcode)


def encode_sd_path_for_console(sd_path: str) -> str:
    """Replace spaces with `\\x01` as required by Makera Z1 / Smoothieware console commands."""
    return str(sd_path or "").replace("\\", "/").replace(" ", "\x01")


def build_light_frame(on: bool = True) -> bytes:
    """
    Build a Makera Z1 `0xA2` enclosure work-light frame (no trailing newline):
      - ON:  `M821`
      - OFF: `M822`
    Toggles `switch.light` directly without stalling the motion queue.
    """
    return build_ctrl_multi_frame("M821" if on else "M822")


FRAME_LIGHT_ON = build_light_frame(True)
FRAME_LIGHT_OFF = build_light_frame(False)


def build_auto_blow_frame(enable: bool = True, power: Optional[int] = None) -> bytes:
    """
    Build a Makera Z1 `0xA2` auto-blow modal flag frame (no trailing newline):
      - Enable: `M331.1` (or `M331.1 S<0-100>` when power is provided)
      - Disable: `M332.1`
    """
    if not enable:
        return build_ctrl_multi_frame("M332.1")
    if power is not None:
        if isinstance(power, bool):
            raise ValueError("auto_blow_power must be an integer 0..100")
        pwr = int(power)
        if pwr < 0 or pwr > 100:
            raise ValueError(f"auto_blow_power out of range (expected 0..100, got {pwr})")
        return build_ctrl_multi_frame(f"M331.1 S{pwr}")
    return build_ctrl_multi_frame("M331.1")


def build_buffer_zprobe_frame(
    xmin: float = 0.0,
    ymin: float = 0.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> bytes:
    """
    Build a Makera Z1 `0xA2` buffered pre-job Auto Z-Probe command:
      `buffer M495 X<xmin>Y<ymin>O<offset_x>F<offset_y>`
    Always emits BOTH `O` and `F` together so firmware never falls into 4th-axis
    `zprobe_abs = true` mode (ATCHandler.cpp checks `has_letter('F')` when `O` is set).
    """
    x_s = _format_gcode_num(float(xmin))
    y_s = _format_gcode_num(float(ymin))
    ox_s = _format_gcode_num(float(offset_x))
    oy_s = _format_gcode_num(float(offset_y))
    return build_ctrl_multi_frame(f"buffer M495 X{x_s}Y{y_s}O{ox_s}F{oy_s}")


def build_play_frame(sd_path: str) -> bytes:
    """Build a Makera Z1 `0xA2` SD playback start frame (`play /sd/gcodes/<name>`)."""
    _, norm_path = normalize_sd_gcode_path(sd_path)
    return build_ctrl_multi_frame(f"play {encode_sd_path_for_console(norm_path)}")


def parse_md5sum_output(raw_text: str) -> Optional[str]:
    """
    Extract a valid 32-char lowercase hex MD5 digest from `md5sum <path> -e` or
    `0xB1` (`PTYPE_FILE_MD5`) output. Handles both whitespace-separated and real
    Makera Z1 space-less `<32-hex>/sd/...` replies, while rejecting all-zeros
    (`0`*32) and stock Z1's 32-char non-hex placeholder
    `default_md5_hash_value_32_bytes_`.
    """
    if not raw_text:
        return None
    for raw_line in raw_text.splitlines():
        line = raw_line.replace("\x01", " ").strip()
        if not line:
            continue
        low = line.lower()
        if "file not found" in low or "error" in low or "could not open" in low:
            return None
        m = re.match(r"^([0-9a-f]{32})(?:$|[\s/\\])", low)
        if m:
            digest = m.group(1)
            if digest != ("0" * 32):
                return digest
    return None


FRAME_STATUS_POLL = build_frame(PTYPE_CTRL_SINGLE, b"?")
FRAME_FEED_HOLD = build_frame(PTYPE_CTRL_SINGLE, b"!")
FRAME_CYCLE_RESUME = build_frame(PTYPE_CTRL_SINGLE, b"~")
FRAME_ABORT = build_ctrl_multi_frame(b"abort")
FRAME_SUSPEND_CMD = build_ctrl_multi_frame(b"suspend")
FRAME_RESUME_CMD = build_ctrl_multi_frame(b"resume")
FRAME_ABORT_CMD = FRAME_ABORT
FRAME_UNLOCK_CMD = build_ctrl_multi_frame(b"$X")
FRAME_CONFIRM_TOOL_CHANGE_CMD = build_ctrl_multi_frame(b"M490.2")
FRAME_PROGRESS_CMD = build_ctrl_multi_frame(b"progress")
FRAME_MODEL_CMD = build_ctrl_multi_frame(b"model")
FRAME_DIAGNOSE_CMD = build_ctrl_multi_frame(b"diagnose")


@dataclass(frozen=True)
class MakeraFrame:
    ptype: int
    payload: bytes


class FrameStreamDecoder:
    """
    Streaming TCP byte-buffer extractor for Makera 0x8668...0x55AA frames.
    Resilient to arbitrary 1-byte or multi-packet TCP chunking, leading garbage,
    corrupted packets, and mid-frame reconnects.
    """

    MAX_BODY_LEN = 32768  # 8192B SD blocks are ~8200B; anything >32KB is corrupt

    def __init__(self) -> None:
        self._buf = bytearray()
        self.crc_errors: int = 0
        self.dropped_bytes: int = 0

    def reset(self) -> None:
        self._buf.clear()

    def feed(self, chunk: bytes | bytearray | memoryview) -> List[MakeraFrame]:
        if not chunk:
            return []
        self._buf.extend(chunk)
        out: List[MakeraFrame] = []
        buf = self._buf

        while True:
            n = len(buf)
            if n < 2:
                if n == 1 and buf[0] != 0x86:
                    self.dropped_bytes += 1
                    buf.clear()
                break

            idx = buf.find(FRAME_HEADER)
            if idx < 0:
                if buf[-1] == 0x86:
                    self.dropped_bytes += n - 1
                    del buf[:-1]
                else:
                    self.dropped_bytes += n
                    buf.clear()
                break

            if idx > 0:
                self.dropped_bytes += idx
                del buf[:idx]
                n = len(buf)

            if n < 4:
                break

            length = (buf[2] << 8) | buf[3]
            if length < 3 or length > self.MAX_BODY_LEN:
                # False header sync; step past 0x86 and scan again
                self.dropped_bytes += 1
                del buf[:1]
                continue

            total_size = 4 + length + 2
            if n < total_size:
                break

            if buf[total_size - 2] != 0x55 or buf[total_size - 1] != 0xAA:
                self.dropped_bytes += 1
                del buf[:1]
                continue

            crc_offset = 4 + length - 2
            expected_crc = (buf[crc_offset] << 8) | buf[crc_offset + 1]
            actual_crc = crc16_xmodem(memoryview(buf)[2:crc_offset])
            if actual_crc != expected_crc:
                self.crc_errors += 1
                self.dropped_bytes += 1
                del buf[:1]
                continue

            ptype = buf[4]
            payload = bytes(buf[5:crc_offset])
            del buf[:total_size]
            out.append(MakeraFrame(ptype=ptype, payload=payload))

        return out


@dataclass
class Z1Telemetry:
    state: str = "Idle"
    raw_state: str = "Idle"
    mpos: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    wpos: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    has_mpos: bool = False
    has_wpos: bool = False
    feed_cur: float = 0.0
    feed_req: float = 0.0
    feed_override_pct: float = 100.0
    rpm: float = 0.0
    target_rpm: float = 0.0
    spindle_override_pct: float = 100.0
    spindle_temp_c: Optional[float] = None
    blowing_mode: bool = False
    active_tool: int = -1
    tlo_mm: float = 0.0
    target_tool: Optional[int] = None
    has_p_field: bool = False
    played_lines: int = 0
    file_pct: float = 0.0
    elapsed_sec: float = 0.0
    model_id: Optional[int] = None
    halt_reason: Optional[int] = None
    raw: str = ""


def _parse_float_list(csv_text: str) -> List[float]:
    vals: List[float] = []
    for part in csv_text.split(","):
        s = part.strip()
        if not s:
            continue
        try:
            vals.append(float(s))
        except ValueError:
            vals.append(0.0)
    return vals


def parse_status_payload(payload: bytes | str) -> Optional[Z1Telemetry]:
    """
    Flexibly parse Makera Z1 0x81 `<State|MPos:...|WPos:...|F:...|S:...|T:...|P:...|C:...>`
    telemetry across firmware revisions without crashing on optional/extra fields.
    """
    text = payload.decode("utf-8", errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
    start = text.find("<")
    end = text.rfind(">")
    if start < 0 or end <= start:
        return None

    inner = text[start + 1 : end].strip()
    if not inner:
        return None

    parts = inner.split("|")
    raw_state = parts[0].strip() or "Idle"
    base_state = raw_state.split(":", 1)[0].strip() or "Idle"

    telem = Z1Telemetry(state=base_state, raw_state=raw_state, raw=text[start : end + 1])

    for token in parts[1:]:
        if ":" not in token:
            continue
        key, val_str = token.split(":", 1)
        key = key.strip()
        if key == "Time":
            first_part = val_str.split(",", 1)[0].strip()
            if ":" in first_part:
                telem.elapsed_sec = max(0.0, _hms_to_seconds(first_part))
            else:
                t_vals = _parse_float_list(val_str)
                if t_vals:
                    telem.elapsed_sec = max(0.0, t_vals[0])
            continue

        vals = _parse_float_list(val_str)
        if not vals:
            continue

        if key == "MPos":
            padded = (vals + [0.0, 0.0, 0.0])[:3]
            telem.mpos = [round(v, 4) for v in padded]
            telem.has_mpos = True
        elif key == "WPos":
            padded = (vals + [0.0, 0.0, 0.0])[:3]
            telem.wpos = [round(v, 4) for v in padded]
            telem.has_wpos = True
        elif key == "F":
            telem.feed_cur = vals[0]
            if len(vals) >= 2:
                telem.feed_req = vals[1]
            if len(vals) >= 3 and vals[2] > 0:
                telem.feed_override_pct = vals[2]
        elif key == "S":
            telem.rpm = vals[0]
            if len(vals) >= 2:
                telem.target_rpm = vals[1]
            if len(vals) >= 3 and vals[2] > 0:
                telem.spindle_override_pct = vals[2]
            if len(vals) >= 5:
                telem.spindle_temp_c = vals[4]
            if len(vals) >= 7:
                telem.blowing_mode = bool(int(round(vals[6])))
        elif key == "T":
            telem.active_tool = int(round(vals[0]))
            if len(vals) >= 2:
                telem.tlo_mm = vals[1]
            if len(vals) >= 3:
                targ = int(round(vals[2]))
                telem.target_tool = targ if targ >= 0 else None
        elif key == "P":
            telem.has_p_field = True
            telem.played_lines = max(0, int(round(vals[0])))
            if len(vals) >= 2:
                telem.file_pct = max(0.0, min(100.0, vals[1]))
            if len(vals) >= 3:
                telem.elapsed_sec = max(0.0, vals[2])
        elif key == "C":
            telem.model_id = int(round(vals[0]))
        elif key == "H":
            telem.halt_reason = int(round(vals[0]))

    return telem


def parse_diagnose_payload(payload: bytes | str) -> Dict[str, Any]:
    """
    Parse Makera Z1 `0x82` (`PTYPE_DIAG_RES`) diagnose telemetry string:
      `{S:...|L:...|V:...|F:...|G:<light_on>,...|T:...|C:...|E:...|P:...|I:...|RSSI:...}`
    Returns a dict with parsed fields (currently `light_on: Optional[bool]`).
    """
    text = payload.decode("utf-8", errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return {}
    inner = text[start + 1 : end].strip()
    if not inner:
        return {}
    result: Dict[str, Any] = {}
    for token in inner.split("|"):
        if ":" not in token:
            continue
        key, val_str = token.split(":", 1)
        key = key.strip()
        if key == "G":
            vals = _parse_float_list(val_str)
            if vals:
                result["light_on"] = bool(int(round(vals[0])))
    return result


class ConsoleLineAssembler:
    """Reassembles 0x90 (PTYPE_NORMAL_INFO) console text chunks across packets until LF."""

    def __init__(self, max_buffer_chars: int = 8192) -> None:
        self._buf = ""
        self._max_chars = max_buffer_chars

    def reset(self) -> None:
        self._buf = ""

    def feed(self, payload: bytes | str) -> List[str]:
        chunk = payload.decode("utf-8", errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
        if not chunk:
            return []
        self._buf += chunk
        if len(self._buf) > self._max_chars and "\n" not in self._buf:
            self._buf = self._buf[-self._max_chars :]

        lines: List[str] = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            cleaned = line.rstrip("\r").strip()
            if cleaned:
                lines.append(cleaned)
        return lines


@dataclass
class ProgressReply:
    playing: bool
    sd_path: Optional[str] = None
    filename: Optional[str] = None
    pct: Optional[float] = None
    elapsed_sec: Optional[float] = None
    est_sec: Optional[float] = None
    size_bytes: Optional[int] = None
    restarted_or_opened: bool = False


_PROGRESS_RE = re.compile(
    r"file:\s*(?P<path>.+?),\s*(?P<pct>[0-9]+(?:\.[0-9]+)?)\s*%\s*complete,\s*"
    r"elapsed\s+time:\s*(?P<elapsed>[0-9]+:[0-9]{2}:[0-9]{2})"
    r"(?:,\s*est\s+time:\s*(?P<est>[0-9]+:[0-9]{2}:[0-9]{2}))?",
    re.IGNORECASE,
)
_FILE_OPENED_RE = re.compile(
    r"file\s+opened:\s*(?P<path>.+?)(?:,|\s)+size:\s*(?P<size>\d+)",
    re.IGNORECASE,
)
_JOB_RESTARTED_RE = re.compile(
    r"job\s+restarted:\s*(?P<path>.+?)\s*$",
    re.IGNORECASE,
)


def _hms_to_seconds(hms: str) -> float:
    parts = hms.strip().split(":")
    if len(parts) != 3:
        return 0.0
    try:
        return float(int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2]))
    except ValueError:
        return 0.0


def parse_progress_line(line: str) -> Optional[ProgressReply]:
    """
    Parse `progress` and passive start/restart console output (`0x90`) from Makera Z1 Player:
      - `file: /sd/gcodes/<name>.nc, <pct> % complete, elapsed time: HH:MM:SS[, est time: HH:MM:SS]`
      - `File opened:<path> Size:<bytes>` (`M23`)
      - `Job restarted: <path>.`
      - `Not currently playing`
    Normalizes Smoothieware/Makera `\\x01` space encoding (`\\x01` -> `' '`).
    """
    s = (line or "").replace("\x01", " ").strip()
    if not s:
        return None
    if "not currently playing" in s.lower():
        return ProgressReply(playing=False)

    m = _PROGRESS_RE.search(s)
    if m:
        sd_path = m.group("path").strip()
        basename = os.path.basename(sd_path.replace("\\", "/")) or sd_path
        pct = float(m.group("pct"))
        elapsed_sec = _hms_to_seconds(m.group("elapsed"))
        est_grp = m.group("est")
        est_sec = _hms_to_seconds(est_grp) if est_grp else None
        return ProgressReply(
            playing=True,
            sd_path=sd_path,
            filename=basename,
            pct=pct,
            elapsed_sec=elapsed_sec,
            est_sec=est_sec,
        )

    m_open = _FILE_OPENED_RE.search(s)
    if m_open:
        sd_path = m_open.group("path").strip()
        if sd_path:
            basename = os.path.basename(sd_path.replace("\\", "/")) or sd_path
            raw_sz = m_open.group("size")
            sz_val = int(raw_sz) if raw_sz is not None else None
            return ProgressReply(
                playing=True,
                sd_path=sd_path,
                filename=basename,
                size_bytes=sz_val,
                restarted_or_opened=True,
            )

    m_restart = _JOB_RESTARTED_RE.search(s)
    if m_restart:
        sd_path = m_restart.group("path").strip().rstrip(".").strip()
        if sd_path:
            basename = os.path.basename(sd_path.replace("\\", "/")) or sd_path
            return ProgressReply(
                playing=True,
                sd_path=sd_path,
                filename=basename,
                restarted_or_opened=True,
            )

    return None


@dataclass
class DiscoveredMachine:
    name: str
    ip: str
    port: int = 2222
    busy: bool = False
    version: str = ""
    last_seen_mono: float = field(default_factory=time.monotonic)

    def to_dict(self, now_mono: Optional[float] = None) -> Dict[str, object]:
        now = time.monotonic() if now_mono is None else now_mono
        return {
            "name": self.name,
            "ip": self.ip,
            "port": self.port,
            "busy": self.busy,
            "version": self.version,
            "age_sec": round(max(0.0, now - self.last_seen_mono), 1),
        }


def parse_discovery_datagram(
    data: bytes | str,
    sender_ip: Optional[str] = None,
    now_mono: Optional[float] = None,
) -> Optional[DiscoveredMachine]:
    """
    Parse Makera Z1 1 Hz UDP 3333 broadcast CSV:
    `<name>,<ip>,<port>,<busy>[,<version>]`
    Note: `busy=1` is strictly advisory on Makera Z1 — TCP 2222 supports concurrent clients!
    """
    text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else str(data)
    text = text.replace("\x00", "").strip()
    if not text:
        return None

    parts = [p.strip() for p in text.split(",")]
    if len(parts) < 2:
        return None

    name = parts[0] or "Makera Z1"
    ip = parts[1] or (sender_ip or "")
    if not ip:
        return None

    port = 2222
    if len(parts) >= 3 and parts[2]:
        try:
            port = int(parts[2])
        except ValueError:
            port = 2222

    busy = False
    if len(parts) >= 4 and parts[3]:
        busy = parts[3].lower() in ("1", "true", "yes", "busy")

    version = parts[4] if len(parts) >= 5 else ""
    ts = time.monotonic() if now_mono is None else now_mono
    return DiscoveredMachine(
        name=name,
        ip=ip,
        port=port,
        busy=busy,
        version=version,
        last_seen_mono=ts,
    )


class Z1DiscoveryScanner:
    """Passive UDP 3333 listener caching discovered Makera Z1 machines on the LAN."""

    def __init__(
        self,
        udp_port: int = 3333,
        ttl_sec: float = 15.0,
        on_machine_seen: Optional[Callable[[DiscoveredMachine], None]] = None,
    ) -> None:
        self.udp_port = int(udp_port)
        self.ttl_sec = float(ttl_sec)
        self.on_machine_seen: Optional[Callable[[DiscoveredMachine], None]] = on_machine_seen
        self._lock = threading.Lock()
        self._machines: Dict[str, DiscoveredMachine] = {}
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.listening: bool = False
        self.bind_error: Optional[str] = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            t = threading.Thread(target=self._run, name="z1-udp-discovery", daemon=True)
            self._thread = t
            t.start()

    def stop(self) -> None:
        self._stop_evt.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)

    def ingest_datagram(self, data: bytes | str, sender_ip: Optional[str] = None) -> Optional[DiscoveredMachine]:
        m = parse_discovery_datagram(data, sender_ip=sender_ip)
        if m is not None:
            with self._lock:
                self._machines[f"{m.ip}:{m.port}"] = m
            cb = self.on_machine_seen
            if cb is not None:
                try:
                    cb(m)
                except Exception:
                    pass
        return m

    def list_machines(self) -> List[Dict[str, object]]:
        now = time.monotonic()
        with self._lock:
            stale = [k for k, m in self._machines.items() if (now - m.last_seen_mono) > self.ttl_sec]
            for k in stale:
                del self._machines[k]
            items = sorted(self._machines.values(), key=lambda m: (m.name.lower(), m.ip))
            return [m.to_dict(now_mono=now) for m in items]

    def _run(self) -> None:
        sock: Optional[socket.socket] = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_REUSEPORT"), 1)
                except OSError:
                    pass
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except OSError:
                pass
            sock.settimeout(0.5)
            sock.bind(("0.0.0.0", self.udp_port))
            self.listening = True
            self.bind_error = None
            while not self._stop_evt.is_set():
                try:
                    data, addr = sock.recvfrom(1024)
                except socket.timeout:
                    continue
                except OSError:
                    break
                sender_ip = addr[0] if isinstance(addr, tuple) and addr else None
                self.ingest_datagram(data, sender_ip=sender_ip)
        except OSError as exc:
            self.listening = False
            self.bind_error = str(exc)
        finally:
            self.listening = False
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


class PoliteCoexistenceTracker:
    """
    State machine implementing Makera Z1 polite multi-client coexistence on TCP :2222:
    - Never touches :82/ws_video.
    - Passively listens first; only emits `?` (0xA1) if > `poll_silence_sec` (2.0 s) has
      elapsed since the last inbound 0x81 frame AND not in SD-transfer backoff.
    - Backs off completely for 3.0 s whenever 0xB0-0xB6 SD upload/download frames are seen.
    - Sends strictly one-shot `progress` (0xA2, no trailing newline) on the rising edge of
      `P:` when `sd_filename` is unknown (rate-limited to >= 5.0 s between jobs, never
      repeated within a job, and permanently disabled if firmware reports unsupported).
    """

    def __init__(
        self,
        poll_silence_sec: float = 2.0,
        sd_backoff_sec: float = 3.0,
        progress_min_interval_sec: float = 5.0,
    ) -> None:
        self.poll_silence_sec = float(poll_silence_sec)
        self.poll_interval_override_sec: Optional[float] = None
        self.sd_backoff_sec = float(sd_backoff_sec)
        self.progress_min_interval_sec = float(progress_min_interval_sec)
        self.reset()

    @property
    def effective_poll_silence_sec(self) -> float:
        if self.poll_interval_override_sec is not None:
            return float(self.poll_interval_override_sec)
        return self.poll_silence_sec

    def set_poll_interval(self, sec: Optional[float]) -> None:
        if sec is None:
            self.poll_interval_override_sec = None
        else:
            self.poll_interval_override_sec = max(0.2, float(sec))

    def on_poll_sent(self, now_mono: Optional[float] = None) -> None:
        self.last_poll_tx_mono = time.monotonic() if now_mono is None else float(now_mono)

    def reset(self, now_mono: Optional[float] = None) -> None:
        now = time.monotonic() if now_mono is None else now_mono
        self.connected_mono: float = now
        self.last_status_rx_mono: float = now  # Passive-first grace window on connect
        self.last_poll_tx_mono: float = 0.0
        self.sd_transfer_active_until: float = 0.0
        self.external_sd_activity_seq: int = 0
        self.prev_state: str = "Idle"
        self.sd_filename_stale_after_idle: bool = False
        self.prev_has_p_field: bool = False
        self.prev_played_lines: int = 0
        self.prev_file_pct: float = 0.0
        self.prev_elapsed_sec: float = 0.0
        self.need_progress_query: bool = False
        self.progress_queried_for_job: bool = False
        self.progress_unsupported: bool = False
        self.last_progress_tx_mono: float = 0.0
        self.sd_filename: Optional[str] = None
        self.sd_path: Optional[str] = None
        self.sd_size_bytes: Optional[int] = None
        self.est_sec_reported: Optional[float] = None
        self.light_on: Optional[bool] = None

    def in_sd_backoff(self, now_mono: Optional[float] = None) -> bool:
        now = time.monotonic() if now_mono is None else now_mono
        return now < self.sd_transfer_active_until

    def on_frame(
        self,
        frame: MakeraFrame,
        console: ConsoleLineAssembler,
        now_mono: Optional[float] = None,
    ) -> Tuple[Optional[Z1Telemetry], Optional[ProgressReply], List[str]]:
        now = time.monotonic() if now_mono is None else now_mono

        if frame.ptype in SD_TRANSFER_PTYPES:
            self.sd_transfer_active_until = max(self.sd_transfer_active_until, now + self.sd_backoff_sec)
            self.external_sd_activity_seq += 1
            self.sd_size_bytes = None
            return None, None, []

        if frame.ptype == PTYPE_STATUS_RES:
            telem = parse_status_payload(frame.payload)
            if telem is not None:
                self.last_status_rx_mono = now
                cur_state_low = telem.state.lower()
                prev_state_low = self.prev_state.lower()
                if cur_state_low == "tool" and prev_state_low != "tool":
                    self.sd_size_bytes = None
                if telem.has_p_field:
                    if cur_state_low in ("idle", "sleep"):
                        if prev_state_low not in ("idle", "sleep", "disconnected") and self.sd_filename:
                            self.sd_filename_stale_after_idle = True

                    resumed_stale_from_idle = (
                        prev_state_low in ("idle", "sleep")
                        and cur_state_low not in ("idle", "sleep", "alarm")
                        and self.sd_filename_stale_after_idle
                    )
                    regressed = (
                        self.prev_has_p_field
                        and (
                            (telem.played_lines + 5 < self.prev_played_lines)
                            or (telem.elapsed_sec + 5.0 < self.prev_elapsed_sec)
                            or (
                                telem.played_lines <= 20
                                and (telem.file_pct + 2.0 < self.prev_file_pct)
                            )
                        )
                    ) or resumed_stale_from_idle
                    if regressed:
                        self.sd_filename = None
                        self.sd_path = None
                        self.sd_size_bytes = None
                        self.est_sec_reported = None
                        self.sd_filename_stale_after_idle = False
                        self.progress_queried_for_job = False
                        self.need_progress_query = False

                    if (
                        (not self.prev_has_p_field or regressed)
                        and not self.progress_queried_for_job
                        and not self.sd_filename
                        and not self.progress_unsupported
                        and telem.state != "Alarm"
                    ):
                        self.need_progress_query = True
                        self.progress_queried_for_job = True

                    self.prev_played_lines = telem.played_lines
                    self.prev_file_pct = telem.file_pct
                    self.prev_elapsed_sec = telem.elapsed_sec
                else:
                    if telem.state in ("Idle", "Sleep"):
                        self.sd_filename = None
                        self.sd_path = None
                        self.sd_size_bytes = None
                        self.est_sec_reported = None
                        self.sd_filename_stale_after_idle = False
                    self.progress_queried_for_job = False
                    self.need_progress_query = False
                    self.prev_played_lines = 0
                    self.prev_file_pct = 0.0
                    self.prev_elapsed_sec = 0.0
                self.prev_has_p_field = telem.has_p_field
                self.prev_state = telem.state
            return telem, None, []

        if frame.ptype == PTYPE_DIAG_RES:
            diag = parse_diagnose_payload(frame.payload)
            if "light_on" in diag:
                self.light_on = bool(diag["light_on"])
            return None, None, []

        if frame.ptype == PTYPE_NORMAL_INFO:
            lines = console.feed(frame.payload)
            prog_reply: Optional[ProgressReply] = None
            for ln in lines:
                low = ln.lower()
                if "unsupported command" in low and ("progress" in low or " - " not in low):
                    self.progress_unsupported = True
                    self.need_progress_query = False
                if "file size " in low or low.startswith("upload ") or low.startswith("download "):
                    self.sd_transfer_active_until = max(self.sd_transfer_active_until, now + self.sd_backoff_sec)
                    self.external_sd_activity_seq += 1
                    self.sd_size_bytes = None
                parsed = parse_progress_line(ln)
                if parsed is not None:
                    if (
                        prog_reply is not None
                        and prog_reply.playing
                        and parsed.playing
                        and prog_reply.filename
                        and parsed.filename
                        and prog_reply.filename.lower() == parsed.filename.lower()
                    ):
                        prog_reply = ProgressReply(
                            playing=True,
                            sd_path=parsed.sd_path or prog_reply.sd_path,
                            filename=parsed.filename,
                            pct=parsed.pct if parsed.pct is not None else prog_reply.pct,
                            elapsed_sec=(
                                parsed.elapsed_sec if parsed.elapsed_sec is not None else prog_reply.elapsed_sec
                            ),
                            est_sec=parsed.est_sec if parsed.est_sec is not None else prog_reply.est_sec,
                            size_bytes=(
                                parsed.size_bytes if parsed.size_bytes is not None else prog_reply.size_bytes
                            ),
                            restarted_or_opened=bool(
                                parsed.restarted_or_opened or prog_reply.restarted_or_opened
                            ),
                        )
                    else:
                        prog_reply = parsed
                    self.need_progress_query = False
                    if parsed.playing and parsed.filename:
                        prev_fn = self.sd_filename
                        same_fn = bool(prev_fn and prev_fn.lower() == parsed.filename.lower())
                        is_restart = "job restarted" in low
                        is_opened = "file opened" in low
                        self.sd_filename = parsed.filename
                        self.sd_path = parsed.sd_path
                        self.est_sec_reported = parsed.est_sec
                        self.sd_filename_stale_after_idle = False
                        if parsed.size_bytes is not None:
                            self.sd_size_bytes = parsed.size_bytes
                        elif not same_fn or is_restart:
                            self.sd_size_bytes = None
                        if is_opened or is_restart or not same_fn:
                            self.prev_played_lines = 0
                            self.prev_file_pct = parsed.pct if parsed.pct is not None else 0.0
                            self.prev_elapsed_sec = parsed.elapsed_sec if parsed.elapsed_sec is not None else 0.0
                    elif not parsed.playing:
                        self.sd_filename = None
                        self.sd_path = None
                        self.sd_size_bytes = None
                        self.est_sec_reported = None
                        self.sd_filename_stale_after_idle = False
                        self.prev_played_lines = 0
                        self.prev_file_pct = 0.0
                        self.prev_elapsed_sec = 0.0
            return None, prog_reply, lines

        return None, None, []

    def next_outbound_frames(self, now_mono: Optional[float] = None) -> List[bytes]:
        now = time.monotonic() if now_mono is None else now_mono
        if now < self.sd_transfer_active_until:
            return []

        eff_poll = self.effective_poll_silence_sec
        tx: List[bytes] = []
        if (
            (now - self.last_status_rx_mono) > eff_poll
            and (self.last_poll_tx_mono == 0.0 or (now - self.last_poll_tx_mono) >= eff_poll)
        ):
            tx.append(FRAME_STATUS_POLL)
            self.on_poll_sent(now)

        if (
            self.need_progress_query
            and not self.progress_unsupported
            and (
                self.last_progress_tx_mono == 0.0
                or (now - self.last_progress_tx_mono) >= self.progress_min_interval_sec
            )
        ):
            tx.append(FRAME_PROGRESS_CMD)
            self.last_progress_tx_mono = now
            self.need_progress_query = False
            self.progress_queried_for_job = True

        return tx


_GCODE_FILE_EXTS = (".nc", ".gcode", ".ngc", ".tap", ".cnc")
_LS_TS_RE = re.compile(r"^(?P<rest>.+?)\s+(?P<ts>\d{12,14})$")
_LS_SIZE_RE = re.compile(r"^(?P<rest>.+?)\s+(?P<size>\d+)$")
_LS_PREFIX_SIZE_RE = re.compile(r"^(?P<size>\d+)\s+(?P<rest>.+?)(?:\s+(?P<ts>\d{12,14}))?$")


@dataclass(frozen=True)
class SdFileEntry:
    name: str
    path: str
    size_bytes: int
    timestamp: str = ""


@dataclass(frozen=True)
class SdVerifyResult:
    matched: bool
    sd_path: str
    prefix_bytes: bytes
    prefix_blocks_read: int
    total_blocks: int
    block_size: int
    expected_md5: Optional[str] = None
    full_bytes: Optional[bytes] = None
    mismatch_reason: Optional[str] = None


def normalize_sd_gcode_path(path_or_name: str, default_dir: str = "/sd/gcodes") -> Tuple[str, str]:
    """Normalize either `foo.nc` or `/sd/gcodes/foo.nc` into `(clean_name, sd_path)`."""
    raw = str(path_or_name or "").replace("\x01", " ").replace("\\", "/").strip()
    if not raw or "\x00" in raw or "\r" in raw or "\n" in raw:
        raise ValueError("SD file path is required")
    parts = [p for p in raw.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"Invalid SD file path: {path_or_name!r}")
    clean_name = parts[-1].strip()
    if not clean_name or clean_name.startswith("."):
        raise ValueError(f"Invalid SD filename: {path_or_name!r}")
    if raw.startswith("/sd/"):
        sd_path = "/" + "/".join(parts)
    else:
        base_dir = "/" + "/".join(
            p for p in default_dir.replace("\x01", " ").replace("\\", "/").split("/") if p
        )
        sd_path = f"{base_dir}/{clean_name}"
    return clean_name, sd_path


def parse_sd_ls_output(raw_text: str, directory: str = "/sd/gcodes") -> List[SdFileEntry]:
    """
    Parse Makera Z1 / Carvera `ls -s /sd/gcodes` (`0x83` PTYPE_LOAD_INFO) output:
      `<name>[/] <size_bytes> <YYYYMMDDHHMMSS>\\r\\n`
      `<name>[/] <size_bytes>\\r\\n`
      `/sd/gcodes/<name> <size_bytes>\\r\\n`
      `<name>\\r\\n`
    Normalizes Smoothieware/Makera `\\x01` space encoding (`\\x01` -> `' '`) and filters to
    G-code files (`.nc`, `.gcode`, `.ngc`, `.tap`, `.cnc`), skipping directories, `.md5`/`.lz`
    sidecars, dot-files, and shell banners.
    """
    base_dir = "/" + "/".join(
        p for p in str(directory or "/sd/gcodes").replace("\x01", " ").replace("\\", "/").split("/") if p
    )
    entries: List[SdFileEntry] = []
    seen: set[str] = set()

    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.replace("\x01", " ").strip().lower()
        if low in (
            "ok",
            "begin file list",
            "end file list",
            "load directory finished.",
            "load directory finished",
            "could not open directory!",
            "could not open directory",
        ):
            continue
        if low.startswith("file:") or (line.startswith("<") and line.endswith(">")):
            continue

        ts_str = ""
        size_bytes = 0
        rest = line

        m_ts = _LS_TS_RE.match(rest)
        if m_ts:
            candidate_rest = m_ts.group("rest").strip()
            m_sz_after = _LS_SIZE_RE.match(candidate_rest)
            if m_sz_after:
                ts_str = m_ts.group("ts")
                size_bytes = int(m_sz_after.group("size"))
                rest = m_sz_after.group("rest").strip()

        if not ts_str:
            m_sz = _LS_SIZE_RE.match(rest)
            if m_sz:
                size_bytes = int(m_sz.group("size"))
                rest = m_sz.group("rest").strip()
            else:
                m_pre = _LS_PREFIX_SIZE_RE.match(rest)
                if m_pre:
                    size_bytes = int(m_pre.group("size"))
                    rest = m_pre.group("rest").strip()
                    ts_str = m_pre.group("ts") or ""

        rest_norm = rest.replace("\x01", " ").replace("\\", "/").strip()
        if not rest_norm or rest_norm.endswith("/"):
            continue

        basename = os.path.basename(rest_norm)
        if not basename or basename.startswith("."):
            continue
        if not basename.lower().endswith(_GCODE_FILE_EXTS):
            continue

        if rest_norm.startswith("/sd/"):
            sd_path = "/" + "/".join(p for p in rest_norm.split("/") if p)
        else:
            sd_path = f"{base_dir}/{basename}"

        dedup_key = basename.lower()
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        entries.append(
            SdFileEntry(
                name=basename,
                path=sd_path,
                size_bytes=max(0, int(size_bytes)),
                timestamp=ts_str,
            )
        )

    return entries


class MakeraZ1TcpMonitorClient:
    """
    Background TCP :2222 client for Makera Z1 with automatic reconnection,
    polite multi-client coexistence alongside Makera Studio & Makera App,
    and framed SD directory listing (`0x83`/`0x84`) + block download (`0xB0`-`0xB6`).
    Never connects to :82/ws_video.
    """

    _RPC_DISCONNECT_PTYPE = 0xFF

    def __init__(
        self,
        on_telemetry: Optional[Callable[[Z1Telemetry, PoliteCoexistenceTracker], None]] = None,
        on_progress: Optional[Callable[[ProgressReply, PoliteCoexistenceTracker], None]] = None,
        on_connection_change: Optional[Callable[[bool, Optional[str]], None]] = None,
        on_before_poll: Optional[Callable[[PoliteCoexistenceTracker, float], None]] = None,
        on_diagnose: Optional[Callable[[Dict[str, Any], PoliteCoexistenceTracker], None]] = None,
    ) -> None:
        self._on_telemetry = on_telemetry
        self._on_progress = on_progress
        self._on_connection_change = on_connection_change
        self._on_before_poll = on_before_poll
        self._on_diagnose = on_diagnose
        self._lock = threading.Lock()
        self._tx_lock = threading.Lock()
        self._rpc_lock = threading.Lock()
        self._rpc_queue: Optional[queue.Queue[MakeraFrame]] = None
        self._stop_evt = threading.Event()
        self._wake_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sock: Optional[socket.socket] = None

        self.host: str = ""
        self.port: int = 2222
        self.auto_reconnect: bool = True
        self.connected: bool = False
        self.consecutive_failures: int = 0
        self.last_error: Optional[str] = None
        self.last_frame_rx_mono: Optional[float] = None
        self.tracker = PoliteCoexistenceTracker()

    def connect(self, host: str, port: int = 2222, auto_reconnect: bool = True) -> None:
        clean_host = str(host or "").strip()
        if not clean_host:
            raise ValueError("Host IP/hostname is required")
        if int(port) == 82:
            raise ValueError("Refusing port 82 (camera ws_video is single-client only; use TCP port 2222)")

        self.disconnect()
        with self._lock:
            self.host = clean_host
            self.port = int(port)
            self.auto_reconnect = bool(auto_reconnect)
            self.consecutive_failures = 0
            self.last_error = None
            self._stop_evt.clear()
            self._wake_evt.clear()
            t = threading.Thread(target=self._run_loop, name="z1-tcp-monitor", daemon=True)
            self._thread = t
            t.start()

    def disconnect(self) -> None:
        self._stop_evt.set()
        self._wake_evt.set()
        with self._lock:
            sock = self._sock
            self._sock = None
            rpc_q = self._rpc_queue
        if rpc_q is not None:
            rpc_q.put(MakeraFrame(ptype=self._RPC_DISCONNECT_PTYPE, payload=b"Disconnected"))
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        self.connected = False

    def wake_poll(self) -> bool:
        """
        Wake any reconnect backoff sleep immediately and, if currently connected with
        telemetry older than 2.0 s and no active RPC or SD transfer backoff, send an
        immediate `0xA1 ?` status poll frame.
        """
        self._wake_evt.set()
        now = time.monotonic()
        with self._tx_lock:
            with self._lock:
                sock = self._sock
                is_conn = self.connected
                rpc_busy = self._rpc_queue is not None
            if (
                not is_conn
                or sock is None
                or rpc_busy
                or self.tracker.in_sd_backoff(now)
            ):
                return False
            if (
                (now - self.tracker.last_status_rx_mono) > 2.0
                and (
                    self.tracker.last_poll_tx_mono == 0.0
                    or (now - self.tracker.last_poll_tx_mono) >= 2.0
                )
            ):
                try:
                    sock.sendall(FRAME_STATUS_POLL)
                    self.tracker.on_poll_sent(now)
                    return True
                except OSError:
                    return False
        return False

    def _send_packet(self, pkt: bytes) -> bool:
        with self._tx_lock:
            with self._lock:
                sock = self._sock
                is_conn = self.connected
            if not is_conn or sock is None:
                return False
            try:
                sock.sendall(pkt)
                return True
            except OSError as exc:
                self.last_error = str(exc)
                return False

    def send_realtime_control(self, action: str) -> bool:
        """
        Send a Makera Z1 MDI (`0xA2` PTYPE_CTRL_MULTI, no trailing newline) job control command:
          - 'hold' / 'suspend' -> 0xA2 payload b'suspend' (safe spindle-stop & retract pause)
          - 'resume'           -> 0xA2 payload b'resume'  (safe spindle-start & resume)
          - 'abort'            -> 0xA2 payload b'abort'   (cleanly abort active SD job)
        """
        act = str(action or "").strip().lower()
        if act in ("hold", "suspend"):
            pkt = FRAME_SUSPEND_CMD
        elif act == "resume":
            pkt = FRAME_RESUME_CMD
        elif act == "abort":
            pkt = FRAME_ABORT_CMD
        elif act == "unlock":
            pkt = FRAME_UNLOCK_CMD
        elif act in ("confirm_tool_change", "tool_change_confirm"):
            pkt = FRAME_CONFIRM_TOOL_CHANGE_CMD
        else:
            raise ValueError(f"Unsupported control action: {action!r}")
        return self._send_packet(pkt)

    def set_feed_override(self, pct: int) -> int:
        """
        Send a Makera Z1 0xA2 `M220 S<pct>` feed-rate override frame (no trailing newline)
        and return the clamped integer percentage (`10..300`).
        """
        clamped = clamp_override_pct(pct)
        if not self._send_packet(build_feed_override_frame(clamped)):
            raise RuntimeError("Makera Z1 TCP :2222 socket is not connected")
        return clamped

    def set_spindle_override(self, pct: int) -> int:
        """
        Send a Makera Z1 0xA2 `M223 S<pct>` spindle-speed override frame (no trailing newline)
        and return the clamped integer percentage (`10..300`).
        """
        clamped = clamp_override_pct(pct)
        if not self._send_packet(build_spindle_override_frame(clamped)):
            raise RuntimeError("Makera Z1 TCP :2222 socket is not connected")
        return clamped

    def set_light(self, on: bool) -> bool:
        """
        Send a Makera Z1 `0xA2` enclosure light command (`M821` ON / `M822` OFF,
        no trailing newline) and return the requested boolean state.
        """
        target = bool(on)
        if not self._send_packet(build_light_frame(target)):
            raise RuntimeError("Makera Z1 TCP :2222 socket is not connected")
        self.tracker.light_on = target
        return target

    def request_diagnose(self) -> bool:
        """Politely request one `0x82` diagnose report (`diagnose`) unless in SD transfer backoff."""
        if self.tracker.in_sd_backoff():
            return False
        return self._send_packet(FRAME_DIAGNOSE_CMD)

    def _send_packet_sequence(self, frames: Tuple[bytes, ...], inter_frame_sec: float = 0.015) -> bool:
        with self._tx_lock:
            with self._lock:
                sock = self._sock
                is_conn = self.connected
            if not is_conn or sock is None:
                return False
            try:
                for idx, pkt in enumerate(frames):
                    sock.sendall(pkt)
                    if idx + 1 < len(frames) and inter_frame_sec > 0.0:
                        time.sleep(inter_frame_sec)
                return True
            except OSError as exc:
                self.last_error = str(exc)
                return False

    def send_jog(
        self,
        dx: Optional[float] = None,
        dy: Optional[float] = None,
        dz: Optional[float] = None,
        feed: Optional[float] = 600.0,
    ) -> bool:
        """Send Makera Z1 relative jog frames (`G91`, `G0 ... [F...]`, `G90`) cleanly over TCP :2222."""
        frames = build_jog_frames(dx=dx, dy=dy, dz=dz, feed=feed)
        if not self._send_packet_sequence(frames):
            raise RuntimeError("Makera Z1 TCP :2222 socket is not connected")
        return True

    def send_goto(
        self,
        x: Optional[float] = None,
        y: Optional[float] = None,
        z: Optional[float] = None,
        feed: Optional[float] = 1000.0,
    ) -> bool:
        """Send Makera Z1 absolute goto frames (`G90`, `G0 ... [F...]`) cleanly over TCP :2222."""
        frames = build_goto_frames(x=x, y=y, z=z, feed=feed)
        if not self._send_packet_sequence(frames):
            raise RuntimeError("Makera Z1 TCP :2222 socket is not connected")
        return True

    def send_quick_move(self, target: str) -> str:
        """Send a Makera Z1 `M496.x` quick-move preset frame (`0xA2`, no trailing newline) over TCP :2222."""
        _, gcode = normalize_quick_move_target(target)
        frame = build_ctrl_multi_frame(gcode)
        if not self._send_packet(frame):
            raise RuntimeError("Makera Z1 TCP :2222 socket is not connected")
        return gcode

    def list_sd_files(
        self,
        directory: str = "/sd/gcodes",
        timeout_sec: float = 8.0,
        max_attempts: int = 2,
    ) -> List[SdFileEntry]:
        """
        Query `/sd/gcodes` over TCP :2222 using `0xA2` `ls -s /sd/gcodes` (no trailing newline)
        and collect `0x83` (`PTYPE_LOAD_INFO`) chunks until `0x84` (`PTYPE_LOAD_FINISH`).
        Retries transient `Z1TransferError` timeouts/disconnects up to `max_attempts` times
        while never retrying `Z1TransferRejectedError`.
        """
        clean_dir = "/" + "/".join(
            p for p in str(directory or "/sd/gcodes").replace("\\", "/").split("/") if p and p != ".."
        )
        total_attempts = max(1, int(max_attempts))
        per_timeout = max(0.5, float(timeout_sec))

        def _list_once(attempt: int) -> List[SdFileEntry]:
            with self._rpc_lock:
                q: queue.Queue[MakeraFrame] = queue.Queue()
                with self._lock:
                    if not self.connected or self._sock is None:
                        if attempt == 1:
                            raise Z1TransferRejectedError("Not connected to CNC")
                        raise Z1TransferError("Not connected to CNC")
                    self._rpc_queue = q

                try:
                    if not self._send_packet(build_ctrl_multi_frame(f"ls -s {clean_dir}")):
                        if attempt == 1:
                            raise Z1TransferRejectedError("Not connected to CNC")
                        raise Z1TransferError("Not connected to CNC")

                    deadline = time.monotonic() + per_timeout
                    load_chunks: List[str] = []
                    normal_lines: List[str] = []
                    rpc_console = ConsoleLineAssembler()

                    while True:
                        rem = deadline - time.monotonic()
                        if rem <= 0.0:
                            if normal_lines:
                                break
                            raise Z1TransferError("Timed out waiting for CNC SD file list")

                        wait_slice = min(rem, 0.25 if normal_lines and not load_chunks else rem)
                        try:
                            frm = q.get(timeout=max(0.02, wait_slice))
                        except queue.Empty:
                            if normal_lines and not load_chunks:
                                break
                            continue

                        if frm.ptype == self._RPC_DISCONNECT_PTYPE:
                            raise Z1TransferError("CNC TCP connection closed during SD file listing")

                        if frm.ptype == PTYPE_LOAD_INFO:
                            load_chunks.append(frm.payload.decode("utf-8", errors="replace"))
                            continue

                        if frm.ptype == PTYPE_LOAD_FINISH:
                            txt = frm.payload.decode("utf-8", errors="replace")
                            if txt:
                                load_chunks.append(txt)
                            break

                        if frm.ptype == PTYPE_LOAD_ERROR:
                            err_txt = (
                                frm.payload.decode("utf-8", errors="replace").strip()
                                or "Could not open SD directory"
                            )
                            raise Z1TransferRejectedError(err_txt)

                        if frm.ptype == PTYPE_FILE_CAN:
                            raise Z1TransferRejectedError("CNC cancelled SD directory request")

                        if frm.ptype == PTYPE_NORMAL_INFO:
                            for ln in rpc_console.feed(frm.payload):
                                low = ln.lower()
                                if (
                                    "could not open directory" in low
                                    or "currently printing" in low
                                    or "currently playing" in low
                                    or "e_states" in low
                                    or low.startswith("error:")
                                ):
                                    raise Z1TransferRejectedError(ln)
                                if "load directory finished" in low or "end file list" in low:
                                    normal_lines.append(ln)
                                    raw_combined = "".join(load_chunks) + "\n" + "\n".join(normal_lines)
                                    return parse_sd_ls_output(raw_combined, directory=clean_dir)
                                if low == "ok" and normal_lines:
                                    raw_combined = "".join(load_chunks) + "\n" + "\n".join(normal_lines)
                                    return parse_sd_ls_output(raw_combined, directory=clean_dir)
                                normal_lines.append(ln)
                            buf_clean = rpc_console._buf.strip()
                            if buf_clean and "e_states" in buf_clean.lower():
                                rpc_console.reset()
                                raise Z1TransferRejectedError(buf_clean)

                    raw_combined = "".join(load_chunks)
                    if normal_lines:
                        raw_combined = (raw_combined + "\n" + "\n".join(normal_lines)).strip()
                    return parse_sd_ls_output(raw_combined, directory=clean_dir)
                finally:
                    with self._lock:
                        if self._rpc_queue is q:
                            self._rpc_queue = None

        last_exc: Optional[Z1TransferError] = None
        for attempt in range(1, total_attempts + 1):
            try:
                return _list_once(attempt)
            except Z1TransferRejectedError:
                raise
            except Z1TransferError as exc:
                last_exc = exc
                if attempt >= total_attempts:
                    break
                logger.warning(
                    "CNC SD file listing attempt %d/%d failed for %s: %s; retrying...",
                    attempt,
                    total_attempts,
                    clean_dir,
                    exc,
                )
                if not self.connected and self.auto_reconnect and not self._stop_evt.is_set():
                    wait_until = time.monotonic() + min(4.0, max(0.3, per_timeout))
                    while (
                        time.monotonic() < wait_until
                        and not self._stop_evt.is_set()
                        and not (self.connected and self._sock is not None)
                    ):
                        self._stop_evt.wait(0.05)
                else:
                    self._stop_evt.wait(min(0.4 * attempt, max(0.05, per_timeout * 0.2)))

        assert last_exc is not None
        if total_attempts > 1:
            raise Z1TransferError(f"{last_exc} (after {total_attempts} attempts: {last_exc})") from last_exc
        raise last_exc

    def _transfer_sd_file_internal(
        self,
        sd_path: str,
        timeout_sec: Optional[float] = None,
        max_bytes: int = 64 * 1024 * 1024,
        *,
        verify_against: Optional[bytes] = None,
        prefix_blocks: int = 4,
        known_sd_size: Optional[int] = None,
        download_on_mismatch: bool = True,
        header_timeout_sec: float = 20.0,
        block_timeout_sec: float = 2.5,
        max_block_retries: int = 5,
        max_attempts: int = 3,
        retry_backoff_sec: float = 1.0,
        reconnect_wait_sec: float = 4.0,
        on_progress: Optional[Callable[[int, int, int, int, int], None]] = None,
    ) -> SdVerifyResult:
        _, norm_path = normalize_sd_gcode_path(sd_path)
        total_attempts = max(1, int(max_attempts))
        block_retry_limit = max(0, int(max_block_retries))
        hdr_timeout = max(0.2, float(header_timeout_sec))
        blk_timeout = max(0.1, float(block_timeout_sec))
        explicit_timeout: Optional[float] = float(timeout_sec) if timeout_sec is not None else None
        total_block_retries = 0
        is_verify_mode = verify_against is not None
        cached_bytes: bytes = bytes(verify_against) if verify_against is not None else b""
        cached_len = len(cached_bytes)
        cached_md5 = hashlib.md5(cached_bytes).hexdigest().lower() if is_verify_mode else ""

        def _emit_progress(done_b: int, total_b: int, bytes_rx: int, att: int, retries_cnt: int) -> None:
            if on_progress is not None:
                try:
                    on_progress(int(done_b), int(total_b), int(bytes_rx), int(att), int(retries_cnt))
                except Exception:
                    pass

        def _close_sd_handle(
            q: queue.Queue[MakeraFrame],
            overall_deadline: float,
            early_close: bool,
        ) -> None:
            end_pkt = build_frame(PTYPE_FILE_END, b"")
            self._send_packet(end_pkt)
            close_wait = 0.6 if early_close else 1.0
            close_deadline = min(overall_deadline, time.monotonic() + close_wait)
            got_end_ack = False
            disconnected = False
            while time.monotonic() < close_deadline:
                try:
                    frm = q.get(timeout=max(0.02, close_deadline - time.monotonic()))
                except queue.Empty:
                    break
                if frm.ptype == PTYPE_FILE_END:
                    got_end_ack = True
                    break
                if frm.ptype == self._RPC_DISCONNECT_PTYPE:
                    disconnected = True
                    break
            if early_close and not got_end_ack and not disconnected:
                self._send_packet(build_frame(PTYPE_FILE_CAN, b""))
                drain_until = time.monotonic() + 0.1
                while time.monotonic() < drain_until:
                    try:
                        frm2 = q.get(timeout=max(0.01, drain_until - time.monotonic()))
                        if frm2.ptype in (PTYPE_FILE_END, PTYPE_FILE_CAN, self._RPC_DISCONNECT_PTYPE):
                            break
                    except queue.Empty:
                        break

        def _download_attempt(attempt: int) -> SdVerifyResult:
            nonlocal total_block_retries
            with self._rpc_lock:
                q: queue.Queue[MakeraFrame] = queue.Queue()
                with self._lock:
                    if not self.connected or self._sock is None:
                        if attempt == 1:
                            raise Z1TransferRejectedError("Not connected to CNC")
                        raise Z1TransferError("Not connected to CNC")
                    self._rpc_queue = q

                transfer_started = False
                transfer_closed = False
                rpc_console = ConsoleLineAssembler()
                attempt_start = time.monotonic()

                if explicit_timeout is not None:
                    overall_deadline = attempt_start + max(0.5, explicit_timeout)
                    header_wait = min(hdr_timeout, max(0.4, explicit_timeout * 0.6))
                    base_stall = min(blk_timeout, max(0.15, explicit_timeout * 0.25))
                else:
                    header_wait = hdr_timeout
                    base_stall = blk_timeout
                    overall_deadline = attempt_start + max(180.0, hdr_timeout + 60.0)

                def _stall_for_retry(r: int) -> float:
                    return base_stall * (1.0 + 0.45 * float(r))

                def _check_abort_frame(frm: MakeraFrame) -> None:
                    if frm.ptype == self._RPC_DISCONNECT_PTYPE:
                        raise Z1TransferError("CNC TCP connection closed during SD file download")
                    if frm.ptype in (PTYPE_FILE_CAN, PTYPE_LOAD_ERROR):
                        detail = frm.payload.decode("utf-8", errors="replace").strip()
                        raise Z1TransferRejectedError(
                            detail or f"CNC rejected SD download for {norm_path} (file missing or machine busy)"
                        )
                    if frm.ptype == PTYPE_NORMAL_INFO:
                        for ln in rpc_console.feed(frm.payload):
                            low = ln.lower()
                            if any(
                                phrase in low
                                for phrase in (
                                    "not found",
                                    "open failed",
                                    "could not open",
                                    "currently printing",
                                    "currently playing",
                                    "download failed",
                                    "busy",
                                    "e_states",
                                    "error:",
                                )
                            ):
                                raise Z1TransferRejectedError(ln)
                        buf_clean = rpc_console._buf.strip()
                        if buf_clean and "e_states" in buf_clean.lower():
                            rpc_console.reset()
                            raise Z1TransferRejectedError(buf_clean)

                try:
                    self.tracker.sd_transfer_active_until = max(
                        self.tracker.sd_transfer_active_until,
                        time.monotonic() + 10.0,
                    )
                    start_pkt = build_frame(PTYPE_FILE_START, f"download {norm_path}\n".encode("utf-8"))
                    if not self._send_packet(start_pkt):
                        if attempt == 1:
                            raise Z1TransferRejectedError("Not connected to CNC")
                        raise Z1TransferError("Not connected to CNC")
                    transfer_started = True

                    # Step 1: Wait for 0xB1 (PTYPE_FILE_MD5), keeping tracker silent while CNC computes MD5
                    expected_md5: Optional[str] = None
                    step1_deadline = min(overall_deadline, attempt_start + header_wait)
                    while True:
                        now = time.monotonic()
                        self.tracker.sd_transfer_active_until = max(
                            self.tracker.sd_transfer_active_until,
                            now + 10.0,
                        )
                        rem = step1_deadline - now
                        if rem <= 0.0:
                            raise Z1TransferError(f"Timed out waiting for CNC file header ({norm_path})")
                        try:
                            frm = q.get(timeout=min(rem, 0.5))
                        except queue.Empty:
                            continue
                        if frm.ptype == PTYPE_FILE_MD5:
                            md5_raw = frm.payload.decode("ascii", errors="ignore").strip().lower()
                            if (
                                len(md5_raw) == 32
                                and md5_raw != ("0" * 32)
                                and all(c in "0123456789abcdef" for c in md5_raw)
                            ):
                                expected_md5 = md5_raw
                            break
                        _check_abort_frame(frm)

                    # Step 2: Send 0xB2 (PTYPE_FILE_VIEW) and parse (blocks, block_size)
                    view_pkt = build_frame(PTYPE_FILE_VIEW, b"")
                    self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                    if not self._send_packet(view_pkt):
                        raise Z1TransferError("Lost CNC connection while requesting file geometry")

                    blocks = 0
                    block_size = FILE_BLOCK_BYTES
                    retries = 0
                    next_retry_at = time.monotonic() + _stall_for_retry(0)
                    while True:
                        now = time.monotonic()
                        self.tracker.sd_transfer_active_until = max(
                            self.tracker.sd_transfer_active_until,
                            now + 5.0,
                        )
                        rem = overall_deadline - now
                        if rem <= 0.0:
                            raise Z1TransferError(f"Timed out waiting for CNC block count ({norm_path})")
                        if now >= next_retry_at:
                            if retries >= block_retry_limit:
                                raise Z1TransferError(f"CNC stalled on file block geometry ({norm_path})")
                            retries += 1
                            total_block_retries += 1
                            self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                            if not self._send_packet(view_pkt):
                                raise Z1TransferError("Lost CNC connection while retrying file geometry")
                            next_retry_at = time.monotonic() + _stall_for_retry(retries)
                        try:
                            frm = q.get(timeout=min(rem, max(0.02, next_retry_at - time.monotonic())))
                        except queue.Empty:
                            continue
                        if frm.ptype == PTYPE_FILE_VIEW:
                            ascii_view = frm.payload.decode("ascii", errors="ignore").strip()
                            if re.fullmatch(r"\d+,\d+", ascii_view):
                                b_str, bs_str = ascii_view.split(",", 1)
                                blocks, block_size = int(b_str), int(bs_str)
                            elif len(frm.payload) >= 6:
                                blocks, block_size = struct.unpack(">IH", frm.payload[:6])
                            elif len(frm.payload) >= 4:
                                (blocks,) = struct.unpack(">I", frm.payload[:4])
                                block_size = FILE_BLOCK_BYTES
                            else:
                                if retries < block_retry_limit:
                                    retries += 1
                                    total_block_retries += 1
                                    self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                                    if not self._send_packet(view_pkt):
                                        raise Z1TransferError("Lost CNC connection while retrying file geometry")
                                    next_retry_at = time.monotonic() + _stall_for_retry(retries)
                                    continue
                                raise Z1TransferError(
                                    f"Malformed 0xB2 FILE_VIEW payload ({len(frm.payload)} bytes)"
                                )
                            if block_size <= 0:
                                block_size = FILE_BLOCK_BYTES
                            if blocks * block_size > max_bytes + block_size:
                                raise Z1TransferRejectedError(
                                    f"SD file exceeds maximum allowed size ({blocks * block_size} bytes)"
                                )
                            if explicit_timeout is None:
                                overall_deadline = time.monotonic() + max(180.0, float(blocks) * 1.2 + 60.0)
                            self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                            if not is_verify_mode:
                                _emit_progress(0, int(blocks), 0, attempt, total_block_retries)
                            break
                        if frm.ptype == PTYPE_FILE_RETRY:
                            if retries >= block_retry_limit:
                                raise Z1TransferError(f"CNC requested too many retries on file geometry ({norm_path})")
                            retries += 1
                            total_block_retries += 1
                            if explicit_timeout is None:
                                time.sleep(min(0.05 * retries, 0.25))
                            self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                            if not self._send_packet(view_pkt):
                                raise Z1TransferError("Lost CNC connection while retrying file geometry")
                            next_retry_at = time.monotonic() + _stall_for_retry(retries)
                            continue
                        _check_abort_frame(frm)

                    # Step 3: Pull blocks via 0xB3 (PTYPE_FILE_DATA)
                    probe_blocks = min(int(blocks), max(1, int(prefix_blocks))) if int(blocks) > 0 else 0
                    verify_decided = not is_verify_mode
                    mismatch_reason: Optional[str] = None
                    prefix_snap: bytes = b""
                    out = bytearray()

                    def _evaluate_verify_mismatch(cur_bytes: bytes, read_blocks: int) -> Optional[str]:
                        if read_blocks >= int(blocks):
                            if cur_bytes != cached_bytes:
                                return "content_mismatch"
                        else:
                            if cached_len < len(cur_bytes) or cur_bytes != cached_bytes[: len(cur_bytes)]:
                                return "prefix_mismatch"
                        if expected_md5 is not None and expected_md5 != cached_md5:
                            return "md5_mismatch"
                        if cached_len > 0:
                            exp_blks = max(1, (cached_len + block_size - 1) // block_size)
                            if int(blocks) != exp_blks:
                                return "block_count_mismatch"
                        if known_sd_size is not None and int(known_sd_size) != cached_len:
                            return "size_mismatch"
                        return None

                    if is_verify_mode and int(blocks) == 0:
                        mismatch_reason = _evaluate_verify_mismatch(b"", 0)
                        verify_decided = True
                        if mismatch_reason is None or not download_on_mismatch:
                            _close_sd_handle(q, overall_deadline, early_close=False)
                            transfer_closed = True
                            return SdVerifyResult(
                                matched=(mismatch_reason is None),
                                sd_path=norm_path,
                                prefix_bytes=b"",
                                prefix_blocks_read=0,
                                total_blocks=0,
                                block_size=block_size,
                                expected_md5=expected_md5,
                                full_bytes=(b"" if (mismatch_reason is not None and download_on_mismatch) else None),
                                mismatch_reason=mismatch_reason,
                            )

                    for seq in range(1, int(blocks) + 1):
                        req_pkt = build_frame(PTYPE_FILE_DATA, struct.pack(">I", seq))
                        self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                        if not self._send_packet(req_pkt):
                            raise Z1TransferError(f"Lost CNC connection at block {seq}/{blocks}")
                        retries = 0
                        next_retry_at = time.monotonic() + _stall_for_retry(0)
                        while True:
                            now = time.monotonic()
                            rem = overall_deadline - now
                            if rem <= 0.0:
                                raise Z1TransferError(
                                    f"Timed out downloading block {seq}/{blocks} of {norm_path}"
                                )
                            if now >= next_retry_at:
                                if retries >= block_retry_limit:
                                    raise Z1TransferError(
                                        f"CNC stalled at block {seq}/{blocks} of {norm_path}"
                                    )
                                retries += 1
                                total_block_retries += 1
                                self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                                if not self._send_packet(req_pkt):
                                    raise Z1TransferError(
                                        f"Lost CNC connection retrying block {seq}/{blocks}"
                                    )
                                next_retry_at = time.monotonic() + _stall_for_retry(retries)
                            try:
                                frm = q.get(timeout=min(rem, max(0.02, next_retry_at - time.monotonic())))
                            except queue.Empty:
                                continue

                            if frm.ptype == PTYPE_FILE_DATA:
                                if len(frm.payload) < 4:
                                    if retries >= block_retry_limit:
                                        raise Z1TransferError("Malformed 0xB3 FILE_DATA frame (< 4 bytes)")
                                    retries += 1
                                    total_block_retries += 1
                                    self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                                    if not self._send_packet(req_pkt):
                                        raise Z1TransferError(
                                            f"Lost CNC connection retrying block {seq}/{blocks}"
                                        )
                                    next_retry_at = time.monotonic() + _stall_for_retry(retries)
                                    continue
                                (rx_seq,) = struct.unpack(">I", frm.payload[:4])
                                if rx_seq < seq:
                                    # Duplicate late reply from an earlier retry; ignore without burning a retry
                                    continue
                                if rx_seq > seq:
                                    if retries >= block_retry_limit:
                                        raise Z1TransferError(
                                            f"Out-of-sequence SD block (expected {seq}, got {rx_seq})"
                                        )
                                    retries += 1
                                    total_block_retries += 1
                                    self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                                    if not self._send_packet(req_pkt):
                                        raise Z1TransferError(
                                            f"Lost CNC connection retrying block {seq}/{blocks}"
                                        )
                                    next_retry_at = time.monotonic() + _stall_for_retry(retries)
                                    continue
                                chunk_data = frm.payload[4:]
                                if len(out) + len(chunk_data) > max_bytes:
                                    raise Z1TransferRejectedError(f"SD file exceeds {max_bytes} bytes limit")
                                out.extend(chunk_data)
                                self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                                if not is_verify_mode or verify_decided:
                                    if seq == 1 or seq == int(blocks) or (seq % 8 == 0) or retries > 0:
                                        _emit_progress(seq, int(blocks), len(out), attempt, total_block_retries)
                                break

                            if frm.ptype == PTYPE_FILE_RETRY:
                                if retries >= block_retry_limit:
                                    raise Z1TransferError(f"CNC requested too many retries at block {seq}")
                                retries += 1
                                total_block_retries += 1
                                if explicit_timeout is None:
                                    time.sleep(min(0.05 * retries, 0.25))
                                self.tracker.sd_transfer_active_until = time.monotonic() + 5.0
                                if not self._send_packet(req_pkt):
                                    raise Z1TransferError(
                                        f"Lost CNC connection retrying block {seq}/{blocks}"
                                    )
                                next_retry_at = time.monotonic() + _stall_for_retry(retries)
                                continue

                            _check_abort_frame(frm)

                        if is_verify_mode and not verify_decided and seq >= probe_blocks:
                            prefix_snap = bytes(out)
                            mismatch_reason = _evaluate_verify_mismatch(prefix_snap, seq)
                            verify_decided = True
                            if mismatch_reason is None or not download_on_mismatch:
                                _close_sd_handle(q, overall_deadline, early_close=(seq < int(blocks)))
                                transfer_closed = True
                                return SdVerifyResult(
                                    matched=(mismatch_reason is None),
                                    sd_path=norm_path,
                                    prefix_bytes=prefix_snap,
                                    prefix_blocks_read=seq,
                                    total_blocks=int(blocks),
                                    block_size=block_size,
                                    expected_md5=expected_md5,
                                    full_bytes=None,
                                    mismatch_reason=mismatch_reason,
                                )
                            _emit_progress(seq, int(blocks), len(out), attempt, total_block_retries)

                    # Step 4: Send 0xB4 (PTYPE_FILE_END) to close SD file handle cleanly
                    _close_sd_handle(q, overall_deadline, early_close=False)
                    transfer_closed = True

                    raw_bytes = bytes(out)
                    if expected_md5 is not None:
                        actual_md5 = hashlib.md5(raw_bytes).hexdigest().lower()
                        if actual_md5 != expected_md5:
                            raise Z1TransferError(
                                f"SD download MD5 mismatch (expected {expected_md5}, got {actual_md5})"
                            )
                    return SdVerifyResult(
                        matched=(not is_verify_mode or mismatch_reason is None),
                        sd_path=norm_path,
                        prefix_bytes=prefix_snap if is_verify_mode else raw_bytes[: probe_blocks * block_size],
                        prefix_blocks_read=probe_blocks if is_verify_mode else int(blocks),
                        total_blocks=int(blocks),
                        block_size=block_size,
                        expected_md5=expected_md5,
                        full_bytes=raw_bytes,
                        mismatch_reason=mismatch_reason,
                    )
                except Exception:
                    if transfer_started and not transfer_closed:
                        self._send_packet(build_frame(PTYPE_FILE_CAN, b""))
                    raise
                finally:
                    with self._lock:
                        if self._rpc_queue is q:
                            self._rpc_queue = None

        last_exc: Optional[Z1TransferError] = None
        try:
            for attempt in range(1, total_attempts + 1):
                if attempt > 1 and not is_verify_mode:
                    _emit_progress(0, 0, 0, attempt, total_block_retries)
                try:
                    return _download_attempt(attempt)
                except Z1TransferRejectedError:
                    raise
                except Z1TransferError as exc:
                    last_exc = exc
                    if attempt >= total_attempts:
                        break
                    logger.warning(
                        "CNC SD download attempt %d/%d failed for %s: %s; retrying...",
                        attempt,
                        total_attempts,
                        norm_path,
                        exc,
                    )
                    self.tracker.sd_transfer_active_until = max(
                        self.tracker.sd_transfer_active_until,
                        time.monotonic() + max(5.0, float(reconnect_wait_sec) + 2.0),
                    )
                    if not self.connected:
                        if self.auto_reconnect and not self._stop_evt.is_set():
                            reconn_budget = (
                                max(0.1, float(reconnect_wait_sec))
                                if explicit_timeout is None
                                else min(max(0.1, float(reconnect_wait_sec)), max(0.2, explicit_timeout))
                            )
                            wait_until = time.monotonic() + reconn_budget
                            while (
                                time.monotonic() < wait_until
                                and not self._stop_evt.is_set()
                                and not (self.connected and self._sock is not None)
                            ):
                                self.tracker.sd_transfer_active_until = max(
                                    self.tracker.sd_transfer_active_until,
                                    time.monotonic() + 5.0,
                                )
                                self._stop_evt.wait(0.05)
                            if self.connected and not self._stop_evt.is_set():
                                self._stop_evt.wait(0.05 if explicit_timeout is not None else 0.15)
                        else:
                            sleep_s = (
                                min(float(retry_backoff_sec) * attempt, max(0.05, explicit_timeout * 0.25))
                                if explicit_timeout is not None
                                else min(0.2, max(0.0, float(retry_backoff_sec)))
                            )
                            self._stop_evt.wait(max(0.0, sleep_s))
                    else:
                        sleep_s = (
                            min(float(retry_backoff_sec) * attempt, max(0.05, explicit_timeout * 0.25))
                            if explicit_timeout is not None
                            else max(0.0, float(retry_backoff_sec) * attempt)
                        )
                        self._stop_evt.wait(max(0.0, sleep_s))
        finally:
            self.tracker.sd_transfer_active_until = time.monotonic() + 0.5

        assert last_exc is not None
        if total_attempts > 1:
            raise Z1TransferError(
                f"SD download failed for {norm_path} (after {total_attempts} attempts: {last_exc})"
            ) from last_exc
        raise last_exc

    def verify_or_download_sd_file(
        self,
        sd_path: str,
        cached_bytes: bytes,
        *,
        prefix_blocks: int = 4,
        known_sd_size: Optional[int] = None,
        download_on_mismatch: bool = True,
        timeout_sec: Optional[float] = None,
        max_bytes: int = 64 * 1024 * 1024,
        header_timeout_sec: float = 10.0,
        block_timeout_sec: float = 2.5,
        max_block_retries: int = 5,
        max_attempts: int = 1,
        retry_backoff_sec: float = 1.0,
        reconnect_wait_sec: float = 4.0,
        on_progress: Optional[Callable[[int, int, int, int, int], None]] = None,
    ) -> SdVerifyResult:
        """
        Download at least the first `prefix_blocks` chunks (`0xB0`->`0xB1`->`0xB2`->`0xB3`)
        of `sd_path` from Makera Z1 and compare prefix bytes, full-file MD5 (`0xB1`), and
        block geometry against `cached_bytes`. Closes cleanly with `0xB4` (`PTYPE_FILE_END`)
        on match, or seamlessly finishes downloading the remaining blocks on mismatch.
        """
        return self._transfer_sd_file_internal(
            sd_path,
            timeout_sec=timeout_sec,
            max_bytes=max_bytes,
            verify_against=bytes(cached_bytes),
            prefix_blocks=prefix_blocks,
            known_sd_size=known_sd_size,
            download_on_mismatch=download_on_mismatch,
            header_timeout_sec=header_timeout_sec,
            block_timeout_sec=block_timeout_sec,
            max_block_retries=max_block_retries,
            max_attempts=max_attempts,
            retry_backoff_sec=retry_backoff_sec,
            reconnect_wait_sec=reconnect_wait_sec,
            on_progress=on_progress,
        )

    def download_sd_file(
        self,
        sd_path: str,
        timeout_sec: Optional[float] = None,
        max_bytes: int = 64 * 1024 * 1024,
        *,
        header_timeout_sec: float = 20.0,
        block_timeout_sec: float = 2.5,
        max_block_retries: int = 5,
        max_attempts: int = 3,
        retry_backoff_sec: float = 1.0,
        reconnect_wait_sec: float = 4.0,
        on_progress: Optional[Callable[[int, int, int, int, int], None]] = None,
    ) -> bytes:
        """
        Download a `.nc` file from Makera Z1 `/sd/gcodes/` over TCP :2222 using the
        native Makera Studio `0xB0`-`0xB4` block transfer protocol with sliding per-block
        progress timeouts, progressive per-block retry backoff, and whole-session auto-retry:
          1. `0xB0` (`PTYPE_FILE_START`): `download /sd/gcodes/<name>.nc\\n`
          2. `0xB1` (`PTYPE_FILE_MD5`): 32-char ASCII hex MD5 (or `0`*32 placeholder)
          3. `0xB2` (`PTYPE_FILE_VIEW`): req `b""` -> resp `>IH` (`blocks`, `block_size`)
          4. `0xB3` (`PTYPE_FILE_DATA`): req `>I` `seq` (1..blocks) -> resp `>I` `seq` + data
          5. `0xB4` (`PTYPE_FILE_END`): req `b""` -> resp `b""` / `b"ok\\r\\n"`
        """
        res = self._transfer_sd_file_internal(
            sd_path,
            timeout_sec=timeout_sec,
            max_bytes=max_bytes,
            verify_against=None,
            header_timeout_sec=header_timeout_sec,
            block_timeout_sec=block_timeout_sec,
            max_block_retries=max_block_retries,
            max_attempts=max_attempts,
            retry_backoff_sec=retry_backoff_sec,
            reconnect_wait_sec=reconnect_wait_sec,
            on_progress=on_progress,
        )
        assert res.full_bytes is not None
        return res.full_bytes

    def send_console_command(
        self,
        command: str | bytes,
        *,
        expect_tokens: Tuple[str, ...] = ("ok",),
        timeout_sec: float = 5.0,
        allow_timeout_without_error: bool = False,
        frame_override: Optional[bytes] = None,
    ) -> List[str]:
        """
        Send a `0xA2` (`PTYPE_CTRL_MULTI`, no trailing newline) console/G-code command
        over TCP :2222 and wait for matching console acknowledgement lines while raising
        `Z1TransferRejectedError` immediately on any `ALARM:` / `ERROR:` / busy reply.
        """
        pkt = frame_override if frame_override is not None else build_ctrl_multi_frame(command)
        tokens_low = tuple(t.lower() for t in expect_tokens if t)

        def _is_error_line(line: str) -> bool:
            low = line.strip().lower()
            if not low:
                return False
            if low.startswith("alarm:") or low.startswith("error:") or " alarm:" in low or " error:" in low:
                return True
            return any(
                phrase in low
                for phrase in (
                    "currently printing",
                    "currently playing",
                    "file not found",
                    "could not open",
                    "open failed",
                    "e_states",
                    "unsupported command",
                    "not homed",
                    "halted",
                    "system halt",
                )
            ) or low.startswith("halt")

        with self._rpc_lock:
            q: queue.Queue[MakeraFrame] = queue.Queue()
            with self._lock:
                if not self.connected or self._sock is None:
                    raise Z1TransferRejectedError("Not connected to CNC")
                self._rpc_queue = q

            try:
                if not self._send_packet(pkt):
                    raise Z1TransferRejectedError("Not connected to CNC")

                deadline = time.monotonic() + max(0.2, float(timeout_sec))
                rpc_console = ConsoleLineAssembler()
                lines_out: List[str] = []

                while True:
                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        leftover = rpc_console._buf.strip()
                        if leftover:
                            if _is_error_line(leftover):
                                raise Z1TransferRejectedError(leftover)
                            lines_out.append(leftover)
                            if tokens_low and any(tok in leftover.lower() for tok in tokens_low):
                                return lines_out
                        if allow_timeout_without_error:
                            return lines_out
                        raise Z1TransferError(f"Timed out waiting for CNC reply to command")

                    try:
                        frm = q.get(timeout=min(rem, 0.25))
                    except queue.Empty:
                        continue

                    if frm.ptype == self._RPC_DISCONNECT_PTYPE:
                        raise Z1TransferError("CNC TCP connection closed during command")

                    if frm.ptype in (PTYPE_LOAD_ERROR, PTYPE_FILE_CAN):
                        detail = frm.payload.decode("utf-8", errors="replace").strip()
                        raise Z1TransferRejectedError(detail or "CNC rejected command")

                    if frm.ptype == PTYPE_NORMAL_INFO:
                        for ln in rpc_console.feed(frm.payload):
                            if _is_error_line(ln):
                                raise Z1TransferRejectedError(ln)
                            lines_out.append(ln)
                            low_ln = ln.lower()
                            if tokens_low and any(tok in low_ln for tok in tokens_low):
                                return lines_out
                        buf_clean = rpc_console._buf.strip()
                        if buf_clean and _is_error_line(buf_clean):
                            rpc_console.reset()
                            raise Z1TransferRejectedError(buf_clean)
            finally:
                with self._lock:
                    if self._rpc_queue is q:
                        self._rpc_queue = None

    def get_sd_file_md5(
        self,
        sd_path: str,
        *,
        timeout_sec: float = 10.0,
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[str]:
        """
        Query the MD5 digest of `sd_path` on the Makera Z1 SD card quickly using the
        native `0xB0` (`download`) -> `0xB1` (`PTYPE_FILE_MD5`) -> `0xB5` (`PTYPE_FILE_CAN`)
        header probe.

        Why `0xB0 download` instead of `md5sum -e`:
        On real Makera Z1 firmware, `md5sum <path> -e` hashes the file from scratch at
        ~445 KB/s and blocks the ESP32 for 30-50+ s on multi-MB relief `.nc` files,
        whereas `0xB0 download` serves the Z1's cached `/sd/gcodes/.md5/<basename>`
        sidecar in ~0.19 s and immediately returns `0xB5` (~0.20 s) when missing.
        """
        _, norm_path = normalize_sd_gcode_path(sd_path)
        encoded_path = encode_sd_path_for_console(norm_path)
        start_pkt = build_frame(PTYPE_FILE_START, f"download {encoded_path}\n".encode("utf-8"))

        with self._rpc_lock:
            q: queue.Queue[MakeraFrame] = queue.Queue()
            with self._lock:
                if not self.connected or self._sock is None:
                    raise Z1TransferRejectedError("Not connected to CNC")
                self._rpc_queue = q

            probe_started = False
            probe_closed = False
            try:
                if cancel_event is not None and cancel_event.is_set():
                    raise Z1TransferCancelledError("Upload cancelled")

                now = time.monotonic()
                self.tracker.sd_transfer_active_until = max(
                    self.tracker.sd_transfer_active_until,
                    now + 5.0,
                )
                if not self._send_packet(start_pkt):
                    raise Z1TransferRejectedError("Not connected to CNC")
                probe_started = True

                deadline = now + max(0.5, float(timeout_sec))
                rpc_console = ConsoleLineAssembler()

                def _drain_cancel_ack() -> None:
                    nonlocal probe_closed
                    if probe_closed or not probe_started:
                        return
                    self._send_packet(build_frame(PTYPE_FILE_CAN, b""))
                    probe_closed = True
                    ack_deadline = time.monotonic() + 0.35
                    while time.monotonic() < ack_deadline:
                        rem_ack = ack_deadline - time.monotonic()
                        if rem_ack <= 0.0:
                            break
                        try:
                            ack_frm = q.get(timeout=min(rem_ack, 0.08))
                        except queue.Empty:
                            break
                        if ack_frm.ptype in (PTYPE_FILE_CAN, PTYPE_FILE_END, self._RPC_DISCONNECT_PTYPE):
                            break

                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        _drain_cancel_ack()
                        raise Z1TransferCancelledError("Upload cancelled")
                    now = time.monotonic()
                    self.tracker.sd_transfer_active_until = max(
                        self.tracker.sd_transfer_active_until,
                        now + 5.0,
                    )
                    rem = deadline - now
                    if rem <= 0.0:
                        _drain_cancel_ack()
                        return None
                    try:
                        frm = q.get(timeout=min(rem, 0.2))
                    except queue.Empty:
                        continue

                    if frm.ptype == self._RPC_DISCONNECT_PTYPE:
                        probe_closed = True
                        raise Z1TransferError("CNC TCP connection closed during MD5 check")

                    if frm.ptype == PTYPE_FILE_MD5:
                        digest = parse_md5sum_output(frm.payload.decode("ascii", errors="ignore"))
                        _drain_cancel_ack()
                        return digest

                    if frm.ptype in (PTYPE_FILE_CAN, PTYPE_LOAD_ERROR):
                        probe_closed = True
                        reason = frm.payload.decode("utf-8", errors="replace").strip().lower()
                        if any(p in reason for p in ("currently printing", "currently playing", "e_states", "busy")):
                            raise Z1TransferRejectedError(
                                frm.payload.decode("utf-8", errors="replace").strip() or "CNC busy"
                            )
                        return None

                    if frm.ptype == PTYPE_NORMAL_INFO:
                        for ln in rpc_console.feed(frm.payload):
                            low = ln.lower()
                            if "file not found" in low or "could not open" in low or "failed to open" in low:
                                probe_closed = True
                                return None
                            if low.startswith("alarm:") or low.startswith("error:") or "e_states" in low:
                                probe_closed = True
                                raise Z1TransferRejectedError(ln)
            except Exception:
                if probe_started and not probe_closed:
                    self._send_packet(build_frame(PTYPE_FILE_CAN, b""))
                raise
            finally:
                self.tracker.sd_transfer_active_until = time.monotonic() + 0.35
                with self._lock:
                    if self._rpc_queue is q:
                        self._rpc_queue = None

    def upload_sd_file(
        self,
        sd_path: str,
        data: bytes | bytearray | memoryview,
        *,
        stall_timeout_sec: float = 35.0,
        overall_timeout_sec: Optional[float] = None,
        max_retries: int = 50,
        on_progress: Optional[Callable[[int, int, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, object]:
        """
        Upload raw `.nc` bytes (unmodified) to `sd_path` on Makera Z1 over TCP :2222
        using the native Makera Z1 framed transfer protocol (`0xB0`-`0xB6`):
          1. `0xB0` (`PTYPE_FILE_START`): `upload <encoded_path>\\n` (spaces -> `\\x01`)
          2. `0xB1` (`PTYPE_FILE_MD5`): 32-char lowercase hex MD5 ASCII bytes
          3. Respond to machine requests:
             - `0xB1` -> resend MD5
             - `0xB2` -> send `>IH` `(total_blocks, 8192)`
             - `0xB3` (`>I seq`) -> send `>I seq` + 8192B chunk
             - `0xB6` -> resend last frame
             - `0xB4` -> upload complete!
             - `0xB5` -> machine cancelled/rejected upload
        Supports immediate cooperative cancellation via `cancel_event` (sends `0xB5`).
        """
        _, norm_path = normalize_sd_gcode_path(sd_path)
        raw_bytes = bytes(data)
        local_md5 = hashlib.md5(raw_bytes).hexdigest().lower()
        md5_bytes = local_md5.encode("ascii")
        total_blocks = math.ceil(len(raw_bytes) / FILE_BLOCK_BYTES) if raw_bytes else 0
        encoded_path = encode_sd_path_for_console(norm_path)
        stall_sec = max(1.0, float(stall_timeout_sec))
        total_budget = (
            float(overall_timeout_sec)
            if overall_timeout_sec is not None
            else max(180.0, float(total_blocks) * 2.0 + 60.0)
        )

        with self._rpc_lock:
            q: queue.Queue[MakeraFrame] = queue.Queue()
            with self._lock:
                if not self.connected or self._sock is None:
                    raise Z1TransferRejectedError("Not connected to CNC")
                self._rpc_queue = q

            transfer_started = False
            transfer_done = False
            cancel_sent = False
            rpc_console = ConsoleLineAssembler()

            def _send_cancel_and_drain() -> None:
                nonlocal cancel_sent
                if cancel_sent or not transfer_started or transfer_done:
                    return
                cancel_sent = True
                self._send_packet(build_frame(PTYPE_FILE_CAN, b""))
                ack_deadline = time.monotonic() + 0.35
                while time.monotonic() < ack_deadline:
                    rem_ack = ack_deadline - time.monotonic()
                    if rem_ack <= 0.0:
                        break
                    try:
                        ack_frm = q.get(timeout=min(rem_ack, 0.08))
                    except queue.Empty:
                        break
                    if ack_frm.ptype in (PTYPE_FILE_CAN, PTYPE_FILE_END, self._RPC_DISCONNECT_PTYPE):
                        break

            try:
                if cancel_event is not None and cancel_event.is_set():
                    raise Z1TransferCancelledError("Upload cancelled")

                now = time.monotonic()
                overall_deadline = now + total_budget
                stall_deadline = now + stall_sec
                self.tracker.sd_transfer_active_until = max(
                    self.tracker.sd_transfer_active_until,
                    now + 10.0,
                )

                start_pkt = build_frame(PTYPE_FILE_START, f"upload {encoded_path}\n".encode("utf-8"))
                if not self._send_packet(start_pkt):
                    raise Z1TransferRejectedError("Not connected to CNC")
                transfer_started = True

                last_cmd = PTYPE_FILE_MD5
                last_payload = md5_bytes
                if not self._send_packet(build_frame(PTYPE_FILE_MD5, md5_bytes)):
                    raise Z1TransferError("Lost CNC connection while sending upload MD5")

                retries_used = 0
                bytes_sent = 0

                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        _send_cancel_and_drain()
                        raise Z1TransferCancelledError("Upload cancelled")

                    now = time.monotonic()
                    self.tracker.sd_transfer_active_until = max(
                        self.tracker.sd_transfer_active_until,
                        now + 10.0,
                    )
                    if now >= overall_deadline:
                        raise Z1TransferError(f"Upload timed out overall for {norm_path}")
                    if now >= stall_deadline:
                        raise Z1TransferError(f"Upload stalled waiting for CNC response ({norm_path})")

                    wait_for = min(overall_deadline - now, stall_deadline - now, 0.25)
                    try:
                        frm = q.get(timeout=max(0.02, wait_for))
                    except queue.Empty:
                        continue

                    if frm.ptype == self._RPC_DISCONNECT_PTYPE:
                        cancel_sent = True
                        raise Z1TransferError("CNC TCP connection closed during SD file upload")

                    if frm.ptype == PTYPE_NORMAL_INFO:
                        for ln in rpc_console.feed(frm.payload):
                            low = ln.lower()
                            if (
                                low.startswith("alarm:")
                                or low.startswith("error:")
                                or any(
                                    p in low
                                    for p in (
                                        "currently printing",
                                        "currently playing",
                                        "open failed",
                                        "could not open",
                                        "upload failed",
                                        "e_states",
                                        "busy",
                                    )
                                )
                            ):
                                raise Z1TransferRejectedError(ln)
                        continue

                    if frm.ptype == PTYPE_LOAD_ERROR:
                        reason = frm.payload.decode("utf-8", errors="replace").strip()
                        raise Z1TransferRejectedError(reason or f"CNC rejected upload for {norm_path}")

                    if frm.ptype < PTYPE_FILE_MD5:
                        continue

                    stall_deadline = time.monotonic() + stall_sec

                    if frm.ptype == PTYPE_FILE_CAN:
                        cancel_sent = True
                        reason = frm.payload.decode("utf-8", errors="replace").strip()
                        raise Z1TransferRejectedError(reason or f"CNC cancelled upload for {norm_path}")

                    if frm.ptype == PTYPE_FILE_RETRY:
                        retries_used += 1
                        if retries_used > max(1, int(max_retries)):
                            raise Z1TransferError(f"CNC requested too many upload retries ({norm_path})")
                        if not self._send_packet(build_frame(last_cmd, last_payload)):
                            raise Z1TransferError("Lost CNC connection during upload retry")
                        continue

                    if frm.ptype == PTYPE_FILE_MD5:
                        last_cmd = PTYPE_FILE_MD5
                        last_payload = md5_bytes
                        if not self._send_packet(build_frame(PTYPE_FILE_MD5, md5_bytes)):
                            raise Z1TransferError("Lost CNC connection while resending upload MD5")
                        continue

                    if frm.ptype == PTYPE_FILE_VIEW:
                        last_cmd = PTYPE_FILE_VIEW
                        last_payload = struct.pack(">IH", total_blocks, FILE_BLOCK_BYTES)
                        if not self._send_packet(build_frame(PTYPE_FILE_VIEW, last_payload)):
                            raise Z1TransferError("Lost CNC connection while sending upload geometry")
                        if on_progress is not None:
                            try:
                                on_progress(0, total_blocks, 0)
                            except Exception:
                                pass
                        continue

                    if frm.ptype == PTYPE_FILE_DATA:
                        if cancel_event is not None and cancel_event.is_set():
                            _send_cancel_and_drain()
                            raise Z1TransferCancelledError("Upload cancelled")
                        if len(frm.payload) < 4:
                            raise Z1TransferError("Malformed 0xB3 FILE_DATA request from CNC (< 4 bytes)")
                        (seq,) = struct.unpack(">I", frm.payload[:4])
                        if seq < 1 or (total_blocks > 0 and seq > total_blocks):
                            raise Z1TransferError(f"Invalid upload block sequence {seq} (total {total_blocks})")
                        start_off = (seq - 1) * FILE_BLOCK_BYTES
                        chunk = raw_bytes[start_off : start_off + FILE_BLOCK_BYTES]
                        last_cmd = PTYPE_FILE_DATA
                        last_payload = struct.pack(">I", seq) + chunk
                        if not self._send_packet(build_frame(PTYPE_FILE_DATA, last_payload)):
                            raise Z1TransferError(f"Lost CNC connection while uploading block {seq}/{total_blocks}")
                        bytes_sent = max(bytes_sent, min(len(raw_bytes), start_off + len(chunk)))
                        if on_progress is not None:
                            try:
                                on_progress(seq, total_blocks, bytes_sent)
                            except Exception:
                                pass
                        continue

                    if frm.ptype == PTYPE_FILE_END:
                        transfer_done = True
                        return {
                            "ok": True,
                            "remote_path": norm_path,
                            "md5": local_md5,
                            "bytes": len(raw_bytes),
                            "blocks": total_blocks,
                        }
            except Exception:
                _send_cancel_and_drain()
                raise
            finally:
                self.tracker.sd_transfer_active_until = time.monotonic() + 0.5
                with self._lock:
                    if self._rpc_queue is q:
                        self._rpc_queue = None

    def start_sd_job(
        self,
        sd_path: str,
        *,
        auto_blow: bool = True,
        auto_blow_power: Optional[int] = None,
        auto_z_probe: bool = True,
        xmin: float = 0.0,
        ymin: float = 0.0,
        z_probe_offset_x: float = 0.0,
        z_probe_offset_y: float = 0.0,
        cmd_timeout_sec: float = 5.0,
    ) -> Dict[str, object]:
        """
        Start an SD-resident `.nc` job on the Makera Z1 without modifying the file:
          1. Auto-Blow modal flag (`M331.1` / `M331.1 S<0-100>` / `M332.1`).
          2. Optional pre-job Auto Z-Probe (`buffer M495 X<xmin>Y<ymin>O<ox>F<oy>`),
             waiting for `Command buffered:` / `ok` BEFORE sending `play`.
          3. Start SD playback (`play /sd/gcodes/<filename>` with spaces -> `\\x01`).
        """
        clean_name, norm_path = normalize_sd_gcode_path(sd_path)
        blow_pkt = build_auto_blow_frame(enable=bool(auto_blow), power=auto_blow_power)
        probe_pkt = (
            build_buffer_zprobe_frame(
                xmin=xmin,
                ymin=ymin,
                offset_x=z_probe_offset_x,
                offset_y=z_probe_offset_y,
            )
            if auto_z_probe
            else None
        )
        play_pkt = build_play_frame(norm_path)

        # 1. Auto-Blow
        blow_replies = self.send_console_command(
            b"",
            frame_override=blow_pkt,
            expect_tokens=("ok",),
            timeout_sec=min(cmd_timeout_sec, 2.5),
            allow_timeout_without_error=True,
        )

        # 2. Pre-job Auto Z-Probe (must wait for 'Command buffered:' or 'ok' before play)
        probe_replies: List[str] = []
        if probe_pkt is not None:
            probe_replies = self.send_console_command(
                b"",
                frame_override=probe_pkt,
                expect_tokens=("command buffered:", "ok"),
                timeout_sec=cmd_timeout_sec,
                allow_timeout_without_error=False,
            )

        # 3. Start playback
        play_replies = self.send_console_command(
            b"",
            frame_override=play_pkt,
            expect_tokens=("file opened:", "playing", "ok"),
            timeout_sec=min(cmd_timeout_sec, 3.0),
            allow_timeout_without_error=True,
        )

        self.tracker.sd_filename = clean_name
        self.tracker.sd_path = norm_path
        self.tracker.sd_filename_stale_after_idle = False
        self.wake_poll()

        return {
            "ok": True,
            "remote_path": norm_path,
            "blow_replies": blow_replies,
            "probe_replies": probe_replies,
            "play_replies": play_replies,
        }

    def confirm_tool_change(self, timeout_sec: float = 2.5) -> List[str]:
        """Send `M490.2` (`0xA2`, no trailing newline) to exit manual tool-change wait."""
        replies = self.send_console_command(
            b"",
            frame_override=FRAME_CONFIRM_TOOL_CHANGE_CMD,
            expect_tokens=("ok",),
            timeout_sec=timeout_sec,
            allow_timeout_without_error=True,
        )
        self.wake_poll()
        return replies

    def _set_state(self, connected: bool, error: Optional[str]) -> None:
        self.connected = connected
        self.last_error = error
        if self._on_connection_change is not None:
            try:
                self._on_connection_change(connected, error)
            except Exception:
                pass

    def _run_loop(self) -> None:
        decoder = FrameStreamDecoder()
        console = ConsoleLineAssembler()

        while not self._stop_evt.is_set():
            self._wake_evt.clear()
            sock: Optional[socket.socket] = None
            try:
                sock = socket.create_connection((self.host, self.port), timeout=3.0)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(0.2)
                with self._lock:
                    if self._stop_evt.is_set():
                        sock.close()
                        break
                    self._sock = sock

                self.consecutive_failures = 0
                decoder.reset()
                console.reset()
                now = time.monotonic()
                self.tracker.reset(now_mono=now)
                self._set_state(True, None)

                while not self._stop_evt.is_set():
                    try:
                        chunk = sock.recv(4096)
                        if not chunk:
                            raise ConnectionError("Makera Z1 closed TCP connection")
                        now = time.monotonic()
                        self.last_frame_rx_mono = now
                        frames = decoder.feed(chunk)
                        with self._lock:
                            rpc_q = self._rpc_queue
                        for frm in frames:
                            if rpc_q is not None and frm.ptype != PTYPE_STATUS_RES:
                                rpc_q.put(frm)
                                continue
                            telem, prog, _ = self.tracker.on_frame(frm, console, now_mono=now)
                            if telem is not None and self._on_telemetry is not None:
                                self._on_telemetry(telem, self.tracker)
                            if prog is not None and self._on_progress is not None:
                                self._on_progress(prog, self.tracker)
                            if frm.ptype == PTYPE_DIAG_RES and self._on_diagnose is not None:
                                diag = parse_diagnose_payload(frm.payload)
                                if diag:
                                    self._on_diagnose(diag, self.tracker)
                    except socket.timeout:
                        pass

                    with self._lock:
                        rpc_busy = self._rpc_queue is not None
                    if not rpc_busy:
                        now = time.monotonic()
                        if self._on_before_poll is not None:
                            try:
                                self._on_before_poll(self.tracker, now)
                            except Exception:
                                pass
                        with self._tx_lock:
                            now = time.monotonic()
                            for pkt in self.tracker.next_outbound_frames(now_mono=now):
                                sock.sendall(pkt)

            except Exception as exc:
                self.consecutive_failures += 1
                if not self._stop_evt.is_set():
                    self._set_state(False, str(exc))
            finally:
                with self._lock:
                    if self._sock is sock:
                        self._sock = None
                    rpc_q = self._rpc_queue
                if rpc_q is not None:
                    rpc_q.put(MakeraFrame(ptype=self._RPC_DISCONNECT_PTYPE, payload=b"Disconnected"))
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

            if self._stop_evt.is_set() or not self.auto_reconnect:
                break
            now_backoff = time.monotonic()
            if now_backoff < self.tracker.sd_transfer_active_until + 2.0:
                reconn_delay = 0.4
            elif self.consecutive_failures <= 3:
                reconn_delay = 2.0
            elif self.consecutive_failures <= 8:
                reconn_delay = 5.0
            else:
                reconn_delay = 10.0
            self._wake_evt.wait(reconn_delay)
            if self._stop_evt.is_set():
                break

        self._set_state(False, self.last_error)


MakeraClient = MakeraZ1TcpMonitorClient
