from __future__ import annotations

import base64
import datetime as dt
import hashlib
import inspect
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import socket
import struct
import tempfile
import threading
import time
import urllib.parse
import zlib
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import numpy as np

from .camera import Z1CameraManager, generate_demo_jpeg
from .models import (
    CompanionClientInfo,
    CompanionLinks,
    ConnectionStatus,
    DemoStatus,
    DiscoveredMachineSnapshot,
    EXPECTED_FIRMWARE_VERSION,
    EXPECTED_FIRMWARE_VERSIONS,
    JobProgress,
    MachineTelemetry,
    MonitorStatus,
    NextToolChange,
    NotificationStatus,
    PluginHubCatalog,
    PluginHubCompatibility,
    PluginHubDetails,
    PluginHubEntry,
    RegisteredJobSummary,
    ScheduledPauseInfo,
    SdJobVerification,
    SdTransferProgress,
    SegmentProgress,
    ToolStageProgress,
)
from .protocol import (
    FILE_BLOCK_BYTES,
    FRAME_CYCLE_RESUME,
    OVERRIDE_STEP_PCT,
    SOFT_LIMIT_EPS_MM,
    DiscoveredMachine,
    MakeraZ1TcpMonitorClient,
    PoliteCoexistenceTracker,
    ProgressReply,
    Z1DiscoveryScanner,
    Z1SoftLimitError,
    Z1Telemetry,
    Z1TransferCancelledError,
    Z1TransferError,
    Z1TransferRejectedError,
    Z1TravelLimits,
    clamp_override_pct,
    normalize_sd_gcode_path,
)
from .timeline import (
    WIRELESS_PROBE_TOOL_NAME,
    GcodePreflightBounds,
    JobTimeline,
    TimelineSegment,
    clean_job_title,
    compute_gcode_preflight_bounds,
    parse_nc_timeline,
)

logger = logging.getLogger(__name__)


def _png_chunk_rgba(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _generate_builtin_coin_thumbnail_b64(width: int = 320, height: int = 240) -> str:
    """
    Pure-NumPy + zlib procedural brass medallion preview PNG (zero Pillow dependency)
    so the built-in 3-tool demo job showcases `.nc` thumbnail extraction out of the box.
    """
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    cx, cy = width * 0.5, height * 0.5
    rad = height * 0.44
    dx = (xx - cx) / rad
    dy = (cy - yy) / rad
    r = np.hypot(dx, dy)
    theta = np.arctan2(dy, dx)

    img = np.zeros((height, width, 4), dtype=np.uint8)
    img[:, :, 0] = 17
    img[:, :, 1] = 21
    img[:, :, 2] = 29
    img[:, :, 3] = 255

    inside = r <= 1.0
    # Concentric coin rim + star/laurel relief waves
    rim = np.exp(-((r - 0.92) / 0.045) ** 2) * 0.35
    inner_ring = np.exp(-((r - 0.72) / 0.025) ** 2) * 0.22
    star = np.clip(1.0 - r / 0.62, 0.0, 1.0) * (0.5 + 0.5 * np.cos(8.0 * theta)) * 0.42
    dome = np.clip(1.0 - (r / 0.88) ** 2, 0.0, 1.0) * 0.30
    z = rim + inner_ring + star + dome

    dz_y, dz_x = np.gradient(z, 1.0 / rad)
    nx = -dz_x * 0.35
    ny = dz_y * 0.35
    nz = np.ones_like(z)
    inv = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz + 1e-9)
    nx *= inv
    ny *= inv
    nz *= inv

    shade = np.clip(nx * (-0.45) + ny * 0.55 + nz * 0.70, 0.0, 1.0)
    spec = np.clip(nx * (-0.25) + ny * 0.32 + nz * 0.91, 0.0, 1.0) ** 20.0

    r_ch = np.clip(45.0 + 178.0 * shade + 55.0 * spec, 0.0, 255.0).astype(np.uint8)
    g_ch = np.clip(36.0 + 146.0 * shade + 50.0 * spec, 0.0, 255.0).astype(np.uint8)
    b_ch = np.clip(18.0 + 74.0 * shade + 42.0 * spec, 0.0, 255.0).astype(np.uint8)

    img[:, :, 0] = np.where(inside, r_ch, img[:, :, 0])
    img[:, :, 1] = np.where(inside, g_ch, img[:, :, 1])
    img[:, :, 2] = np.where(inside, b_ch, img[:, :, 2])

    scanlines = np.empty((height, width * 4 + 1), dtype=np.uint8)
    scanlines[:, 0] = 0
    scanlines[:, 1:] = img.reshape(height, width * 4)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk_rgba(b"IHDR", ihdr)
        + _png_chunk_rgba(b"IDAT", zlib.compress(scanlines.tobytes(), level=6))
        + _png_chunk_rgba(b"IEND", b"")
    )
    return base64.b64encode(png_bytes).decode("ascii")


def _build_builtin_demo_nc() -> Tuple[str, str]:
    """
    Build a realistic 4-operation, 3-tool Makera Z1 brass medallion `.nc` job
    (Op 1 & Op 2 share T1, Op 3 swaps to T2 Ball Nose, Op 4 swaps to T3 V-Bit).
    """
    thumb_b64 = _generate_builtin_coin_thumbnail_b64()
    lines: List[str] = [
        ";@MKR|BEGIN",
        ";@MKR|SCHEMA|v=1.0.0",
        ";@MKR|MACHINE|id=Z1|name=Makera Z1",
        ";@MKR|MATERIAL|id=|name3=other|name1=Copper Alloys|name2=Brass",
        ";@MKR|STOCK|id=cuboid|length=40|width=40|height=3|diameter=40",
        ";@MKR|ORIGIN|id=2|type_name=topCenter|x=0|y=0|z=1.5",
        ";@MKR|CAM|id=CoinCAM|name=CoinCAM|v=1.0.0",
        ";@MKR|UNIT|value=mm",
        ";@MKR|MAXFEEDRATE|value=1500",
        ';@MKR|TOOL|number=1|id=|name=3.175mm (1/8") Flat Endmill (Metal)|type=Flat End|diameter=3.175|tipdiameter=3.175',
        ";@MKR|TOOL|number=2|id=|name=3.175*1.0*3mm Ball Nose (Metal)|type=Ball Nose|diameter=1.0|tipdiameter=0",
        ";@MKR|TOOL|number=3|id=|name=3.175*0.1mm*15deg Engraving V-Bit|type=Engraving|diameter=3.175|tipdiameter=0.1",
        ";@MKR|TOOLPATH|number=1|tool_number=1|name=Face Blank Top",
        ";@MKR|TOOLPATH|number=2|tool_number=1|name=Adaptive Roughing",
        ";@MKR|TOOLPATH|number=3|tool_number=2|name=3D Relief Finishing",
        ";@MKR|TOOLPATH|number=4|tool_number=3|name=Micro Engraving & Rim Chamfer",
        ";@MKR|END",
        "; Program  : CoinCAM Demo Medallion 40mm",
        "",
        "G90 G21",
        ";@MKR|TOOLPATH_START|toolpath_number=1",
        '; T1-3.175mm (1/8") Flat Endmill (Metal)',
        "T1 M6",
        "M7",
        "G0 X-18.0000 Y-18.0000",
        "S12000 M3",
        "G4 P1.5",
        "G0 Z15.0000",
        "G0 Z3.0000",
        "G1 Z-0.1000 F120.0",
    ]
    # Op 1 (~36s): Facing raster passes with T1
    for i in range(-16, 17, 4):
        y = float(i)
        x_span = math.sqrt(max(4.0, 19.0 * 19.0 - y * y))
        if (i // 4) % 2 == 0:
            lines.append(f"G1 X{-x_span:.3f} Y{y:.3f} F420.0")
            lines.append(f"G1 X{x_span:.3f} Y{y:.3f}")
        else:
            lines.append(f"G1 X{x_span:.3f} Y{y:.3f} F420.0")
            lines.append(f"G1 X{-x_span:.3f} Y{y:.3f}")
    lines.append("G0 Z5.0000")

    # Op 2 (~65s): Same tool T1 (no tool swap!) Adaptive Roughing
    lines.extend(
        [
            ";@MKR|TOOLPATH_START|toolpath_number=2",
            "; Operation: Adaptive Roughing",
            "G0 X-15.0000 Y0.0000",
            "S12000 M3",
            "G1 Z-0.6500 F120.0",
        ]
    )
    for ring_r in (4.0, 7.5, 11.0, 14.5, 17.5):
        for step in range(25):
            ang = (2.0 * math.pi * step) / 24.0
            lines.append(f"G1 X{ring_r * math.cos(ang):.3f} Y{ring_r * math.sin(ang):.3f} Z-0.6500 F360.0")
    lines.extend(["G0 Z5.0000", "M9", "M5"])

    # Op 3 (~95s): Tool swap #1 -> T2 Ball Nose 3D Relief Finishing
    lines.extend(
        [
            ";@MKR|TOOLPATH_START|toolpath_number=3",
            "; T2-3.175*1.0*3mm Ball Nose (Metal)",
            "T2 M6",
            "M7",
            "G0 X0.0000 Y0.0000",
            "S12000 M3",
            "G4 P1.5",
            "G0 Z15.0000",
            "G0 Z3.0000",
            "G1 Z-0.4500 F150.0",
        ]
    )
    for step in range(1, 145):
        frac = step / 144.0
        r = 17.8 * frac
        ang = 12.0 * math.pi * frac
        z = -0.55 + 0.25 * math.cos(6.0 * frac * math.pi)
        lines.append(f"G1 X{r * math.cos(ang):.3f} Y{r * math.sin(ang):.3f} Z{z:.3f} F380.0")
    lines.extend(["G0 Z5.0000", "M9", "M5"])

    # Op 4 (~52s): Tool swap #2 -> T3 Engraving & Rim Chamfer
    lines.extend(
        [
            ";@MKR|TOOLPATH_START|toolpath_number=4",
            "; T3-3.175*0.1mm*15deg Engraving V-Bit",
            "T3 M6",
            "M7",
            "G0 X19.5000 Y0.0000",
            "S12000 M3",
            "G4 P1.5",
            "G0 Z15.0000",
            "G0 Z3.0000",
            "G1 Z-0.2500 F100.0",
        ]
    )
    for rad in (9.5, 15.2, 19.6):
        lines.append(f"G0 Z2.0000")
        lines.append(f"G0 X{rad:.3f} Y0.0000")
        lines.append(f"G1 Z-0.2800 F100.0")
        for step in range(1, 37):
            ang = (2.0 * math.pi * step) / 36.0
            lines.append(f"G1 X{rad * math.cos(ang):.3f} Y{rad * math.sin(ang):.3f} Z-0.2800 F260.0")
    lines.extend(
        [
            "G0 Z5.0000",
            "M9",
            "M05",
            "G28",
            "M02",
            ";(thumbnail_image_begin)",
        ]
    )
    for idx in range(0, len(thumb_b64), 100):
        lines.append(";" + thumb_b64[idx : idx + 100])
    lines.append(";(thumbnail_image_end)")

    return "coincam_demo_medallion_40mm.nc", "\n".join(lines) + "\n"


def _build_secondary_demo_sd_nc() -> Tuple[str, str]:
    """Build a second virtual SD `.nc` file for Demo mode SD listing & download testing."""
    lines: List[str] = [
        ";@MKR|BEGIN",
        ";@MKR|MACHINE|id=Z1|name=Makera Z1",
        ";@MKR|STOCK|id=cuboid|length=40|width=40|height=3|diameter=40",
        ";@MKR|MAXFEEDRATE|value=1500",
        ';@MKR|TOOL|number=1|id=|name=3.175mm (1/8") Flat Endmill (Metal)|type=Flat End|diameter=3.175|tipdiameter=3.175',
        ";@MKR|TOOL|number=2|id=|name=0.2mm 30deg Engraving V-Bit|type=Engraving|diameter=3.175|tipdiameter=0.2",
        ";@MKR|TOOLPATH|number=1|tool_number=1|name=Roughing Pocket",
        ";@MKR|TOOLPATH|number=2|tool_number=2|name=Fine Crest Detail",
        ";@MKR|END",
        "; Program  : Liberty Eagle 40mm - REVERSE",
        "G90 G21",
        ";@MKR|TOOLPATH_START|toolpath_number=1",
        "T1 M6",
        "S12000 M3",
        "G0 X-14.0 Y-14.0 Z5.0",
        "G1 Z-0.4 F150.0",
        "G1 X14.0 Y-14.0 F400.0",
        "G1 X14.0 Y14.0",
        "G1 X-14.0 Y14.0",
        "G1 X-14.0 Y-14.0",
        "G0 Z5.0",
        "M5",
        ";@MKR|TOOLPATH_START|toolpath_number=2",
        "T2 M6",
        "S12000 M3",
        "G0 X0.0 Y0.0 Z3.0",
        "G1 Z-0.25 F120.0",
        "G1 X12.0 Y0.0 F280.0",
        "G1 X0.0 Y12.0",
        "G1 X-12.0 Y0.0",
        "G1 X0.0 Y-12.0",
        "G0 Z5.0",
        "M05",
        "M02",
    ]
    return "liberty_reverse_40mm.nc", "\n".join(lines) + "\n"


def _format_mm_ss(sec: Optional[float]) -> str:
    if sec is None or math.isnan(sec) or math.isinf(sec):
        return "--:--"
    total = max(0, int(round(float(sec))))
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _job_download_url(filename: str) -> str:
    safe = urllib.parse.quote(os.path.basename(str(filename or "job.nc").replace("\\", "/")), safe="._-")
    return f"/api/monitor/jobs/{safe}/raw"


def detect_lan_ip() -> str:
    """Best-effort local LAN IPv4 detection without sending any network packets."""
    sock: Optional[socket.socket] = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127.") and ip != "0.0.0.0":
            return ip
    except OSError:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    try:
        for addr in socket.gethostbyname_ex(socket.gethostname())[2]:
            if addr and not addr.startswith("127.") and addr != "0.0.0.0":
                return addr
    except OSError:
        pass
    return "127.0.0.1"


_NOTIFY_M6_WORD_RE = re.compile(r"(?i)\bm6\b")
_NOTIFY_M6_SUB_RE = re.compile(r"(?i)m6")


def detect_lan_broadcast_ip(lan_ip: Optional[str] = None) -> str:
    """Resolve `<detected_lan_ipv4_prefix>.255`, falling back to `255.255.255.255` when offline."""
    candidate = str(lan_ip if lan_ip is not None else detect_lan_ip()).strip()
    try:
        ip_obj = ipaddress.IPv4Address(candidate)
        if (
            not ip_obj.is_loopback
            and not ip_obj.is_unspecified
            and not ip_obj.is_multicast
            and str(ip_obj) != "255.255.255.255"
        ):
            octets = str(ip_obj).split(".")
            if len(octets) == 4:
                return f"{octets[0]}.{octets[1]}.{octets[2]}.255"
    except ValueError:
        pass
    return "255.255.255.255"


def _sanitize_notify_job_label(raw_job: Optional[str], max_chars: int = 48) -> str:
    cleaned = (
        str(raw_job or "")
        .replace("\x01", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\t", " ")
        .strip()
    )
    if not cleaned:
        return ""
    cleaned = _NOTIFY_M6_WORD_RE.sub("ToolSwap", cleaned)
    cleaned = _NOTIFY_M6_SUB_RE.sub("TS", cleaned)
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 0x20)
    cleaned = " ".join(cleaned.split())
    return cleaned[: max(0, int(max_chars))]


def _resolve_default_notify_port(explicit_port: Optional[int]) -> int:
    if explicit_port is not None and not isinstance(explicit_port, bool):
        port = int(explicit_port)
        if 0 <= port <= 65535:
            return port
        raise ValueError(f"Invalid notify_port {explicit_port!r} (expected 0..65535)")
    env_raw = (os.environ.get("Z1_MONITOR_NOTIFY_PORT") or "").strip()
    if env_raw:
        try:
            port = int(env_raw)
            if 0 <= port <= 65535:
                return port
        except ValueError:
            pass
    return 8422


@dataclass(frozen=True)
class _BigChangeDigest:
    mode: str
    connected: bool
    state: str
    state_low: str
    active_tool: int
    raw_target_tool: int
    waiting_tool: bool
    next_tool_number: int
    active_job_key: str
    job_loaded: bool
    job_filename_key: str
    active_job_reload_gen: int
    feed_ov_int: int
    spindle_ov_int: int
    overall_pct: float
    file_pct: float
    job_label: str
    jog_ok: bool = False
    scheduled_pause_armed: Tuple[int, ...] = ()
    scheduled_pause_triggered: bool = False

    @property
    def effective_target_tool(self) -> int:
        if self.next_tool_number >= 0:
            return self.next_tool_number
        if self.raw_target_tool >= 0:
            return self.raw_target_tool
        return -1


@dataclass(frozen=True)
class _ScheduledUdpSend:
    due_mono: float
    datagram: bytes
    seq: int
    is_repeat: bool = False


@dataclass
class RegisteredJobEntry:
    filename: str
    source: str  # "builtin" | "upload" | "coincam" | "sd_download" | "cache"
    timeline: JobTimeline
    registered_at: float
    raw_bytes: bytes = b""
    raw_size_bytes: int = 0
    source_path: Optional[Path] = None
    sha256: str = ""

    def __post_init__(self) -> None:
        if self.raw_size_bytes <= 0 and self.raw_bytes:
            self.raw_size_bytes = len(self.raw_bytes)
        if not self.sha256 and self.raw_bytes:
            self.sha256 = hashlib.sha256(self.raw_bytes).hexdigest()


@dataclass(frozen=True)
class _VerifiedJobFingerprint:
    sd_path_low: str
    local_sha256: str
    size_bytes: int
    sd_md5: Optional[str] = None
    sd_timestamp: str = ""
    prefix_blocks_read: int = 0


@dataclass(frozen=True)
class _AutoSdTaskSpec:
    action: str  # "download" | "verify"
    norm_sd_path: str
    state_bucket: str
    expected_size_bytes: Optional[int] = None
    settle_sec: float = 0.0
    triggered_by_mismatch: bool = False
    mismatch_kind: str = ""
    idle_candidate_only: bool = False


class MonitorService:
    """
    Central coordinator for Makera Z1 Live Job & Tool-Change Monitoring:
    - Live TCP :2222 polite multi-client connection + UDP :3333 LAN discovery
    - Framed CNC `/sd/gcodes/` directory listing & `.nc` download
    - In-memory & persisted `.nc` job registry with automatic SD filename matching
    - Interactive Demo Simulator with dynamic feed/spindle override scaling & tool-change pause/resume
    """

    MAX_REGISTERED_JOBS = 24
    MAX_AUTO_SD_ATTEMPTS = 3
    AUTO_SD_BACKOFF_SEC: Tuple[float, ...] = (10.0, 30.0, 90.0)
    AUTO_VERIFY_SETTLE_SEC: float = 0.20
    AUTO_VERIFY_PREFIX_BLOCKS: int = 4
    FILE_PCT_MISMATCH_TOLERANCE: float = 9.0
    FILE_PCT_MISMATCH_CONSECUTIVE: int = 2
    TOOL_MISMATCH_CONSECUTIVE: int = 3
    UI_ACTIVE_WINDOW_SEC: float = 13.0
    INTERACTIVE_POLL_SEC: float = 2.0
    BACKGROUND_ACTIVE_POLL_SEC: float = 5.0
    BACKGROUND_IDLE_POLL_SEC: float = 12.0
    ACTION_BURST_POLL_SEC: float = 0.75
    ACTION_BURST_WINDOW_SEC: float = 8.0
    SCHEDULED_PAUSE_NEAR_POLL_SEC: float = 0.5
    SCHEDULED_PAUSE_NEAR_WINDOW_SEC: float = 20.0
    PERSISTENCE_SCHEMA_VERSION: int = 1
    DEFAULT_NOTIFY_PORT: int = 8422
    MAX_NOTIFY_CLIENTS: int = 32
    NOTIFY_CLIENT_TTL_SEC: float = 1200.0
    NOTIFY_REPEAT_DELAY_SEC: float = 0.180
    NOTIFY_OVERRIDE_DEBOUNCE_SEC: float = 0.40
    NOTIFY_MAX_DATAGRAM_BYTES: int = 220
    _ACTIVE_CNC_STATES = frozenset({"run", "hold", "pause", "tool", "wait", "door", "home", "check", "jog"})
    _ONGOING_LIVE_CNC_STATES = frozenset({"run", "hold", "pause", "tool", "wait", "door"})

    def __init__(
        self,
        start_discovery: bool = True,
        uploads_dir: Optional[Union[Path, str]] = None,
        persistence_path: Optional[Union[Path, str]] = None,
        auto_sd_download: bool = True,
        *,
        notify_port: Optional[int] = None,
        enable_lan_notify: Optional[bool] = None,
        enable_subnet_broadcast: Optional[bool] = None,
        udp_sender: Optional[Callable[[bytes, Tuple[str, int]], Any]] = None,
        loopback_target: Optional[Tuple[str, int]] = None,
        notify_repeat_delay_sec: Optional[float] = None,
        override_debounce_sec: Optional[float] = None,
        soft_limits: Optional[Z1TravelLimits] = None,
        enable_soft_limit_check: Optional[bool] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._soft_limits: Z1TravelLimits = soft_limits if soft_limits is not None else Z1TravelLimits.from_env()
        if enable_soft_limit_check is None:
            env_sl = (os.environ.get("Z1_MONITOR_SOFT_LIMITS_ENABLED") or "true").strip().lower()
            self._enable_soft_limit_check: bool = env_sl not in ("0", "false", "no", "off")
        else:
            self._enable_soft_limit_check = bool(enable_soft_limit_check)
        self._persist_io_lock = threading.Lock()
        self._listeners_lock = threading.Lock()
        self._listeners: List[Tuple[Callable[..., Any], bool]] = []
        self._notify_evt = threading.Event()
        self._auto_sd_download: bool = bool(auto_sd_download)

        # Hybrid UDP Unicast + Subnet Broadcast Big-Change Push State (UDP :8422)
        self._notify_clients_lock = threading.Lock()
        self._udp_queue_lock = threading.Lock()
        self._udp_notify_evt = threading.Event()
        self._notify_boot_id: str = secrets.token_hex(4)
        self._notify_port: int = _resolve_default_notify_port(notify_port)
        self._udp_sender: Optional[Callable[[bytes, Tuple[str, int]], Any]] = udp_sender
        self._loopback_target: Optional[Tuple[str, int]] = (
            (str(loopback_target[0]).strip(), int(loopback_target[1]))
            if loopback_target is not None
            else None
        )
        if enable_lan_notify is None:
            resolved_enable_notify = bool(
                start_discovery or udp_sender is not None or self._loopback_target is not None
            )
            if self._notify_port <= 0 and self._loopback_target is None and udp_sender is None:
                resolved_enable_notify = False
        else:
            resolved_enable_notify = bool(enable_lan_notify)
        self._enable_lan_notify: bool = resolved_enable_notify
        if enable_subnet_broadcast is None:
            if self._loopback_target is not None and udp_sender is None:
                self._enable_subnet_broadcast: bool = False
            else:
                self._enable_subnet_broadcast = bool(self._enable_lan_notify and self._notify_port > 0)
        else:
            self._enable_subnet_broadcast = bool(enable_subnet_broadcast and self._notify_port > 0)
        self._notify_repeat_delay_sec: float = (
            max(0.0, float(notify_repeat_delay_sec))
            if notify_repeat_delay_sec is not None
            else self.NOTIFY_REPEAT_DELAY_SEC
        )
        self._override_debounce_sec: float = (
            max(0.0, float(override_debounce_sec))
            if override_debounce_sec is not None
            else self.NOTIFY_OVERRIDE_DEBOUNCE_SEC
        )
        self._notify_clients: "OrderedDict[str, Tuple[int, float]]" = OrderedDict()
        self._notify_seq: int = 0
        self._last_notify_reason: str = ""
        self._active_job_reload_gen: int = 0
        self._notify_initialized: bool = False
        self._last_big_change_digest: Optional[_BigChangeDigest] = None
        self._last_override_emit_mono: float = -1e9
        self._pending_override_due_mono: Optional[float] = None
        self._last_manual_jog_mono: float = -1e9
        self._udp_send_queue: List[_ScheduledUdpSend] = []
        self._udp_sock: Optional[socket.socket] = None

        # Persisted `.nc` uploads / CNC-downloaded jobs directory (outside `.z1_monitor_cache`)
        if uploads_dir is not None:
            self._uploads_dir = Path(uploads_dir)
        else:
            self._uploads_dir = Path(tempfile.gettempdir()) / "z1_monitor_uploads"

        # .NC Job Registry, Staged Mid-Cut Bridge Updates & Demo Virtual SD
        self._jobs: "OrderedDict[str, RegisteredJobEntry]" = OrderedDict()
        self._staged_bridge_jobs: Dict[str, RegisteredJobEntry] = {}
        self._active_job_key: Optional[str] = None
        self._last_register_meta: Tuple[bool, str] = (False, "")
        self._demo_sd_files: "OrderedDict[str, Tuple[str, bytes]]" = OrderedDict()

        # UI Activity & Adaptive Background Poll Cadence
        self._last_ui_activity_mono: Optional[float] = None
        self._action_fast_poll_until_mono: float = -1e9
        self._scheduled_pause_job_key: Optional[str] = None
        self._scheduled_pause_segments: set[int] = set()
        self._triggered_scheduled_pause: Optional[Dict[str, Any]] = None
        self._companion_clients: Dict[str, CompanionClientInfo] = {}
        self._background_mode: bool = False
        self._effective_poll_sec: float = self.INTERACTIVE_POLL_SEC

        # Connection Persistence State (strict no-op on disk when `_persistence_path is None`)
        self._persistence_path: Optional[Path] = None
        self._persisted_jobs_dir: Optional[Path] = None
        self._persisted_desired_connected: bool = False
        self._saved_host: str = ""
        self._saved_port: int = 2222
        self._saved_device_name: str = ""
        self._saved_device_version: str = ""
        self._saved_model_id: Optional[int] = None
        self._saved_last_job_filename: str = ""

        # Live Z1 Telemetry, Auto-SD Session State & TCP/UDP Clients
        self._live_mode: bool = False
        self._live_telem = Z1Telemetry()
        self._live_light_on: Optional[bool] = None
        self._live_light_diagnose_requested: bool = False
        self._live_sd_filename: Optional[str] = None
        self._live_sd_path: Optional[str] = None
        self._live_sd_size_bytes: Optional[int] = None
        self._live_sd_from_tracker: bool = False
        self._live_est_sec: Optional[float] = None
        self._sd_transfer_progress: SdTransferProgress = SdTransferProgress()
        self._z1_job_submit_lock = threading.Lock()
        self._z1_job_tasks: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._z1_active_job_id: Optional[str] = None
        self._z1_active_cancel_evt: Optional[threading.Event] = None
        self._auto_sd_inflight: bool = False
        self._auto_sd_rejected: set[Tuple[str, str]] = set()
        self._auto_sd_failures: Dict[str, Tuple[int, float]] = {}
        self._auto_sd_synced: Optional[Tuple[str, int, Optional[int]]] = None
        self._sd_verify_epoch: int = 1
        self._verified_job_state: Optional[Tuple[int, _VerifiedJobFingerprint]] = None
        self._reverify_on_next_run: bool = True
        self._deferred_idle_or_tool_verify: bool = False
        self._force_completed_idle_verify: bool = False
        self._last_tracker_ext_sd_seq: int = 0
        self._last_machine_sync_trigger_walltime: float = 0.0
        self._pct_mismatch_streak: int = 0
        self._tool_mismatch_streak: int = 0
        self._suppressed_pct_mismatch_key: Optional[Tuple[int, str]] = None
        self._suppressed_tool_mismatch_key: Optional[Tuple[int, str]] = None
        self._monotonic_elapsed_sec: float = 0.0
        self._monotonic_mode: str = "disconnected"
        self._monotonic_job_key: Optional[str] = None
        self._monotonic_prev_state: str = "Disconnected"

        self.discovery = Z1DiscoveryScanner(
            udp_port=3333,
            ttl_sec=15.0,
            on_machine_seen=self._on_machine_seen,
        )
        if start_discovery:
            self.discovery.start()

        self.tcp_client = MakeraZ1TcpMonitorClient(
            on_telemetry=self._on_live_telemetry,
            on_progress=self._on_live_progress,
            on_connection_change=self._on_live_connection_change,
            on_before_poll=self._on_before_tcp_poll,
            on_diagnose=self._on_live_diagnose,
        )

        # Demo Simulator State
        self._demo_active: bool = False
        self._demo_paused: bool = False
        self._demo_speed_mult: float = 1.0
        self._demo_feed_override_pct: float = 100.0
        self._demo_spindle_override_pct: float = 100.0
        self._demo_light_on: bool = True
        self._demo_state: str = "Idle"
        self._demo_t_base: float = 0.0
        self._demo_line: int = 0
        self._demo_elapsed_sec: float = 0.0
        self._demo_active_tool: int = -1
        self._demo_target_tool: Optional[int] = None
        self._demo_pending_swap_seg: Optional[int] = None
        self._demo_completed_swaps: set[int] = set()
        self._demo_last_tick_mono: float = time.monotonic()

        # Populate virtual SD & register built-in 3-tool medallion sample job for Demo mode
        # (select=False so cold-start never shows a fake demo job when no real job is loaded)
        demo_fname, demo_nc = _build_builtin_demo_nc()
        sec_fname, sec_nc = _build_secondary_demo_sd_nc()
        self._demo_sd_files[self._norm_key(demo_fname)] = (demo_fname, demo_nc.encode("utf-8"))
        self._demo_sd_files[self._norm_key(sec_fname)] = (sec_fname, sec_nc.encode("utf-8"))
        self.register_gcode(demo_fname, demo_nc, source="builtin", select=False, persist=False)

        with self._lock:
            self._last_big_change_digest = self._capture_big_change_digest_locked()
            self._notify_initialized = True

        self._demo_stop_evt = threading.Event()
        self._demo_thread = threading.Thread(target=self._demo_ticker_loop, name="z1-demo-sim", daemon=True)
        self._demo_thread.start()
        self._notify_thread = threading.Thread(
            target=self._listener_dispatch_loop,
            name="z1-listener-pub",
            daemon=True,
        )
        self._notify_thread.start()
        self._udp_notify_thread = threading.Thread(
            target=self._udp_notify_loop,
            name="z1-udp-notify",
            daemon=True,
        )
        self._udp_notify_thread.start()

        if persistence_path is not None:
            self.configure_persistence(persistence_path, auto_restore=True)

        self._demo_cam_tick: int = 0
        self.camera_manager = Z1CameraManager(
            host_resolver=self._resolve_camera_host,
            demo_frame_provider=self._provide_demo_camera_frame,
        )

    def _resolve_camera_host(self) -> str:
        with self._lock:
            tcp_host = str(getattr(self.tcp_client, "host", "") or "").strip()
            return tcp_host or str(self._saved_host or "").strip()

    def _provide_demo_camera_frame(self) -> Optional[bytes]:
        with self._lock:
            if not self._demo_active:
                return None
            self._demo_cam_tick += 1
            tick = self._demo_cam_tick
            state = self._demo_state
            job_key = self._active_job_key
            entry = self._jobs.get(job_key) if job_key else None
            job_name = entry.filename if entry is not None else ""
            pct = 0.0
            if entry is not None and len(entry.timeline.t_cum) > 0:
                total_sec = float(entry.timeline.t_cum[-1])
                if total_sec > 0.0:
                    pct = max(0.0, min(100.0, (self._demo_t_base / total_sec) * 100.0))
        return generate_demo_jpeg(
            640,
            480,
            tick=tick,
            state_text=state,
            progress_pct=pct,
            job_name=job_name,
        )

    def shutdown(self) -> None:
        self._demo_stop_evt.set()
        self._notify_evt.set()
        self._udp_notify_evt.set()
        self.camera_manager.shutdown()
        self.stop_demo()
        self.tcp_client.disconnect()
        self.discovery.stop()
        self._close_udp_notify_socket()

    # ------------------------------------------------------------------
    # Lightweight Non-Blocking Pub/Sub Listener Support (WebSocket / Push)
    # ------------------------------------------------------------------
    @staticmethod
    def _listener_accepts_arg(callback: Callable[..., Any]) -> bool:
        try:
            sig = inspect.signature(callback)
            for param in sig.parameters.values():
                if param.kind in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                ):
                    return True
            return False
        except (TypeError, ValueError):
            return True

    def add_listener(self, callback: Callable[..., Any]) -> Callable[[], None]:
        """Register a non-blocking listener notified with compact summary updates."""
        if not callable(callback):
            raise TypeError("Listener callback must be callable")
        takes_arg = self._listener_accepts_arg(callback)
        with self._listeners_lock:
            if not any(existing is callback for existing, _ in self._listeners):
                self._listeners.append((callback, takes_arg))
        return lambda: self.remove_listener(callback)

    def remove_listener(self, callback: Callable[..., Any]) -> None:
        """Unregister a previously added listener callback."""
        with self._listeners_lock:
            self._listeners = [(cb, takes_arg) for cb, takes_arg in self._listeners if cb is not callback]

    def _notify_listeners(self) -> None:
        self._record_big_change_if_needed()
        if self._listeners:
            self._notify_evt.set()

    def _listener_dispatch_loop(self) -> None:
        while not self._demo_stop_evt.is_set():
            self._notify_evt.wait()
            if self._demo_stop_evt.is_set():
                break
            self._notify_evt.clear()
            with self._listeners_lock:
                snapshot = list(self._listeners)
            if not snapshot:
                continue
            try:
                summary = self.get_compact_summary()
            except Exception:
                continue
            for cb, takes_arg in snapshot:
                try:
                    if takes_arg:
                        cb(summary)
                    else:
                        cb()
                except Exception:
                    logger.debug("MonitorService listener callback failed", exc_info=True)

    # ------------------------------------------------------------------
    # Hybrid UDP Unicast + LAN Subnet Broadcast Big-Change Push (:8422)
    # ------------------------------------------------------------------
    @property
    def notify_port(self) -> int:
        return self._notify_port

    @property
    def enable_lan_notify(self) -> bool:
        return self._enable_lan_notify

    @property
    def notify_boot_id(self) -> str:
        return self._notify_boot_id

    @property
    def notify_seq(self) -> int:
        with self._lock:
            return self._notify_seq

    @property
    def last_notify_reason(self) -> str:
        with self._lock:
            return self._last_notify_reason

    def _prune_notify_clients_locked(self, now_mono: float) -> None:
        cutoff = now_mono - self.NOTIFY_CLIENT_TTL_SEC
        expired = [ip for ip, (_port, seen) in self._notify_clients.items() if seen < cutoff]
        for ip in expired:
            self._notify_clients.pop(ip, None)

    def note_companion_client(
        self,
        client_ip: str,
        notify_port_header: Optional[Union[str, int]] = None,
        *,
        now_mono: Optional[float] = None,
    ) -> bool:
        """
        Record a companion client's IPv4 address and UDP wakeup port (`X-Z1-Notify-Port`,
        defaulting to `self.notify_port`). Loopback / `testclient` callers are excluded
        unless a valid `X-Z1-Notify-Port: <1024..65535>` header is explicitly provided;
        `X-Z1-Notify-Port: 0` opts out and removes any existing entry.
        """
        now = time.monotonic() if now_mono is None else float(now_mono)
        raw_hdr = ""
        if notify_port_header is not None and not isinstance(notify_port_header, bool):
            raw_hdr = str(notify_port_header).strip()

        opted_out = False
        valid_explicit_port = False
        target_port = self._notify_port
        if raw_hdr != "":
            try:
                parsed_port = int(raw_hdr)
                if parsed_port == 0:
                    opted_out = True
                elif 1024 <= parsed_port <= 65535:
                    target_port = parsed_port
                    valid_explicit_port = True
            except ValueError:
                pass

        raw_host = str(client_ip or "").strip()
        if not raw_host:
            return False
        host_low = raw_host.lower()

        is_loopback_client = False
        canonical_ip = ""
        if host_low in ("testclient", "localhost"):
            is_loopback_client = True
            canonical_ip = "127.0.0.1"
        else:
            try:
                ip_obj = ipaddress.ip_address(raw_host.split("%")[0])
                if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
                    ip_obj = ip_obj.ipv4_mapped
                if ip_obj.is_loopback:
                    is_loopback_client = True
                    canonical_ip = "127.0.0.1"
                elif isinstance(ip_obj, ipaddress.IPv4Address):
                    if (
                        ip_obj.is_unspecified
                        or ip_obj.is_multicast
                        or str(ip_obj) == "255.255.255.255"
                    ):
                        return False
                    canonical_ip = str(ip_obj)
                else:
                    return False
            except ValueError:
                return False

        with self._notify_clients_lock:
            self._prune_notify_clients_locked(now)
            if opted_out:
                self._notify_clients.pop(canonical_ip, None)
                return False
            if is_loopback_client and not valid_explicit_port:
                return False
            if not (1024 <= target_port <= 65535):
                return False
            self._notify_clients[canonical_ip] = (target_port, now)
            self._notify_clients.move_to_end(canonical_ip)
            while len(self._notify_clients) > self.MAX_NOTIFY_CLIENTS:
                self._notify_clients.popitem(last=False)
            return True

    def get_tracked_clients(self, now_mono: Optional[float] = None) -> Dict[str, int]:
        """Return `{client_ip: udp_port}` for all non-expired tracked companion clients."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        with self._notify_clients_lock:
            self._prune_notify_clients_locked(now)
            return {ip: port for ip, (port, _seen) in self._notify_clients.items()}

    def get_notification_status_model(self, now_mono: Optional[float] = None) -> NotificationStatus:
        tracked = self.get_tracked_clients(now_mono=now_mono)
        with self._lock:
            seq = self._notify_seq
            last_reason = self._last_notify_reason
        return NotificationStatus(
            udp_port=self._notify_port,
            enabled=self._enable_lan_notify,
            subnet_broadcast=self._enable_subnet_broadcast,
            tracked_clients=len(tracked),
            client_ttl_sec=self.NOTIFY_CLIENT_TTL_SEC,
            max_clients=self.MAX_NOTIFY_CLIENTS,
            boot=self._notify_boot_id,
            seq=seq,
            last_reason=last_reason,
        )

    def get_notification_status(self, now_mono: Optional[float] = None) -> Dict[str, Any]:
        return self.get_notification_status_model(now_mono=now_mono).to_dict()

    def _capture_big_change_digest_locked(self) -> _BigChangeDigest:
        entry = self._get_active_entry_locked()
        if self._demo_active:
            mode = "demo"
            connected = True
            state = str(self._demo_state or "Idle").strip() or "Idle"
            active_tool = int(self._demo_active_tool)
            raw_target_opt = self._demo_target_tool
            feed_ov_int = int(round(self._demo_feed_override_pct or 100.0))
            spindle_ov_int = int(round(self._demo_spindle_override_pct or 100.0))
            played_lines = max(0, int(self._demo_line))
            tl_demo = entry.timeline if entry is not None else None
            file_pct = (
                round((self._demo_t_base / tl_demo.base_total_sec) * 100.0, 2)
                if (tl_demo is not None and tl_demo.base_total_sec > 1e-6)
                else 0.0
            )
        elif self._live_mode:
            mode = "live"
            connected = bool(self.tcp_client.connected)
            lt = self._live_telem
            state = str(lt.state or "Idle").strip() or "Idle"
            active_tool = int(lt.active_tool) if lt.active_tool is not None else -1
            raw_target_opt = lt.target_tool
            feed_ov_int = int(round(lt.feed_override_pct or 100.0))
            spindle_ov_int = int(round(lt.spindle_override_pct or 100.0))
            played_lines = max(0, int(lt.played_lines or 0))
            file_pct = round(float(lt.file_pct or 0.0), 2)
        else:
            mode = "disconnected"
            connected = False
            state = "Idle"
            active_tool = -1
            raw_target_opt = None
            feed_ov_int = 100
            spindle_ov_int = 100
            played_lines = 0
            file_pct = 0.0

        state_low = state.lower()
        raw_target_tool = (
            int(raw_target_opt)
            if (raw_target_opt is not None and int(raw_target_opt) >= 0)
            else -1
        )
        live_unmatched_sd = (
            mode == "live"
            and bool(self._live_sd_filename)
            and (
                entry is None
                or self._norm_key(entry.filename) != self._norm_key(self._live_sd_filename)
            )
        )

        if entry is not None and not live_unmatched_sd:
            tl = entry.timeline
            n_lines = tl.total_lines
            base_total = tl.base_total_sec
            eff_line = int(played_lines or 0)
            if eff_line <= 0 and file_pct > 0.0 and n_lines > 0:
                eff_line = int(round((min(100.0, max(0.0, float(file_pct))) / 100.0) * n_lines))
            eff_line = max(0, min(n_lines, eff_line))
            is_idle_unstarted = (
                eff_line <= 0
                and float(file_pct or 0.0) <= 0.0
                and state_low in ("idle", "sleep", "disconnected", "")
            )
            is_completed = (
                not is_idle_unstarted
                and n_lines > 0
                and (eff_line >= n_lines or float(file_pct or 0.0) >= 100.0)
                and state_low in ("idle", "completed", "done")
            )
            if is_completed:
                eff_line = n_lines
                overall_pct = 100.0
            elif is_idle_unstarted:
                overall_pct = 0.0
            elif base_total > 1e-6:
                t_done = float(tl.t_cum[eff_line]) if len(tl.t_cum) > eff_line else 0.0
                overall_pct = max(0.0, min(100.0, (t_done / base_total) * 100.0))
            else:
                overall_pct = max(0.0, min(100.0, float(file_pct or 0.0)))

            cur_seg_idx = 0
            if tl.segments:
                if is_completed:
                    cur_seg_idx = len(tl.segments) - 1
                elif eff_line > 0:
                    for idx, seg in enumerate(tl.segments):
                        if seg.start_line <= eff_line <= seg.end_line:
                            cur_seg_idx = idx
                            break
                        if eff_line > seg.end_line:
                            cur_seg_idx = idx

            if state_low == "tool":
                waiting_tool = True
                cur_seg = tl.segments[cur_seg_idx] if tl.segments else None
                if raw_target_tool >= 0:
                    ntc_num = raw_target_tool
                elif (
                    cur_seg is not None
                    and cur_seg.tool_number is not None
                    and cur_seg.tool_number > 0
                ):
                    ntc_num = int(cur_seg.tool_number)
                else:
                    ntc_num = -1
            elif not is_completed:
                waiting_tool = False
                ntc_num = -1
                for seg in tl.segments:
                    if seg.requires_tool_change and (seg.tool_change_line or seg.start_line) > eff_line:
                        if seg.tool_number is not None and seg.tool_number > 0:
                            ntc_num = int(seg.tool_number)
                        break
            else:
                waiting_tool = False
                ntc_num = -1

            job_loaded = True
            job_filename_key = self._norm_key(entry.filename)
            active_job_key = str(self._active_job_key or job_filename_key)
            raw_job_label = entry.filename or tl.job_title or ""
        else:
            job_loaded = False
            overall_pct = file_pct
            waiting_tool = state_low == "tool"
            ntc_num = raw_target_tool if state_low == "tool" else -1
            job_filename_key = (
                self._norm_key(self._live_sd_filename) if self._live_sd_filename else ""
            )
            active_job_key = str(self._active_job_key or "")
            raw_job_label = self._live_sd_filename or ""

        sp_armed: Tuple[int, ...] = ()
        sp_triggered = False
        if job_loaded and job_filename_key:
            if self._scheduled_pause_job_key == job_filename_key and self._scheduled_pause_segments:
                sp_armed = tuple(sorted(self._scheduled_pause_segments))
            trig = self._triggered_scheduled_pause
            if trig is not None and trig.get("job_key") == job_filename_key:
                sp_triggered = True

        return _BigChangeDigest(
            mode=mode,
            connected=connected,
            state=state,
            state_low=state_low,
            active_tool=active_tool,
            raw_target_tool=raw_target_tool,
            waiting_tool=waiting_tool,
            next_tool_number=ntc_num,
            active_job_key=active_job_key,
            job_loaded=job_loaded,
            job_filename_key=job_filename_key,
            active_job_reload_gen=self._active_job_reload_gen,
            feed_ov_int=feed_ov_int,
            spindle_ov_int=spindle_ov_int,
            overall_pct=overall_pct,
            file_pct=file_pct,
            job_label=_sanitize_notify_job_label(raw_job_label, max_chars=48),
            jog_ok=bool(self._can_manual_jog_locked()) if connected else False,
            scheduled_pause_armed=sp_armed,
            scheduled_pause_triggered=sp_triggered,
        )

    @staticmethod
    def _classify_big_change(prev: _BigChangeDigest, cur: _BigChangeDigest) -> Optional[str]:
        if prev.mode != cur.mode or prev.connected != cur.connected:
            return "connection_change"
        if cur.scheduled_pause_triggered and not prev.scheduled_pause_triggered:
            return "scheduled_pause"
        if prev.state_low != cur.state_low:
            if cur.state_low == "tool":
                return "tool_change"
            if prev.state_low in ("idle", "sleep") and cur.state_low == "run":
                return "job_started"
            if (
                prev.state_low == "run"
                and cur.state_low in ("idle", "sleep", "completed", "done")
                and max(cur.overall_pct, cur.file_pct, prev.overall_pct, prev.file_pct) >= 99.0
            ):
                return "job_completed"
            return "state_change"
        if prev.jog_ok != cur.jog_ok:
            return "state_change"
        if (
            prev.scheduled_pause_armed != cur.scheduled_pause_armed
            or prev.scheduled_pause_triggered != cur.scheduled_pause_triggered
        ):
            return "scheduled_pause"
        if (
            prev.active_job_key != cur.active_job_key
            or prev.job_loaded != cur.job_loaded
            or prev.job_filename_key != cur.job_filename_key
        ):
            return "job_loaded"
        if prev.active_job_reload_gen != cur.active_job_reload_gen:
            return "job_reloaded"
        if (
            prev.active_tool != cur.active_tool
            or prev.raw_target_tool != cur.raw_target_tool
            or prev.waiting_tool != cur.waiting_tool
            or prev.next_tool_number != cur.next_tool_number
        ):
            return "tool_change"
        if prev.feed_ov_int != cur.feed_ov_int or prev.spindle_ov_int != cur.spindle_ov_int:
            return "override_change"
        return None

    def _build_notify_datagram(self, seq: int, reason: str, digest: _BigChangeDigest) -> bytes:
        job_str = _sanitize_notify_job_label(digest.job_label, max_chars=48)
        state_str = _sanitize_notify_job_label(digest.state, max_chars=24) or "Idle"
        while True:
            doc = {
                "z1_event": 1,
                "boot": self._notify_boot_id,
                "seq": int(seq),
                "reason": reason,
                "mode": digest.mode,
                "connected": bool(digest.connected),
                "state": state_str,
                "job": job_str,
                "tool": int(digest.active_tool),
                "target_tool": int(digest.effective_target_tool),
                "waiting_tool": bool(digest.waiting_tool),
            }
            encoded = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            if len(encoded) <= self.NOTIFY_MAX_DATAGRAM_BYTES or not job_str:
                return encoded
            job_str = job_str[:-1].rstrip()

    def _record_big_change_if_needed(
        self,
        now_mono: Optional[float] = None,
        *,
        flush_pending_override: bool = False,
    ) -> None:
        wake_udp = False
        enqueued_pair: Optional[Tuple[_ScheduledUdpSend, Optional[_ScheduledUdpSend]]] = None

        with self._lock:
            if not self._notify_initialized:
                return
            now = time.monotonic() if now_mono is None else float(now_mono)
            cur = self._capture_big_change_digest_locked()
            prev = self._last_big_change_digest
            if prev is None:
                self._last_big_change_digest = cur
                return

            reason = self._classify_big_change(prev, cur)
            if reason is None:
                self._pending_override_due_mono = None
                return

            if reason == "override_change" and not flush_pending_override:
                if (
                    self._override_debounce_sec > 0.0
                    and (now - self._last_override_emit_mono) < self._override_debounce_sec
                ):
                    self._pending_override_due_mono = (
                        self._last_override_emit_mono + self._override_debounce_sec
                    )
                    wake_udp = True
                    reason = None

            if reason is not None:
                if reason == "override_change":
                    self._last_override_emit_mono = now
                self._pending_override_due_mono = None
                self._last_big_change_digest = cur
                self._notify_seq += 1
                seq = self._notify_seq
                self._last_notify_reason = reason
                if self._enable_lan_notify:
                    datagram = self._build_notify_datagram(seq=seq, reason=reason, digest=cur)
                    first_send = _ScheduledUdpSend(
                        due_mono=now,
                        datagram=datagram,
                        seq=seq,
                        is_repeat=False,
                    )
                    repeat_send = (
                        _ScheduledUdpSend(
                            due_mono=now + self._notify_repeat_delay_sec,
                            datagram=datagram,
                            seq=seq,
                            is_repeat=True,
                        )
                        if self._notify_repeat_delay_sec > 0.0
                        else None
                    )
                    enqueued_pair = (first_send, repeat_send)
                    wake_udp = True

        if enqueued_pair is not None:
            with self._udp_queue_lock:
                self._udp_send_queue.append(enqueued_pair[0])
                if enqueued_pair[1] is not None:
                    self._udp_send_queue.append(enqueued_pair[1])
                self._udp_send_queue.sort(key=lambda item: item.due_mono)
        if wake_udp:
            self._udp_notify_evt.set()

    def _get_or_open_udp_notify_socket(self) -> Optional[socket.socket]:
        sock = self._udp_sock
        if sock is not None:
            return sock
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setblocking(False)
            self._udp_sock = sock
            return sock
        except OSError:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            self._udp_sock = None
            return None

    def _close_udp_notify_socket(self) -> None:
        sock = self._udp_sock
        self._udp_sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _collect_udp_targets(self, now_mono: float) -> Tuple[List[Tuple[str, int]], Optional[Tuple[str, int]]]:
        seen_targets: set[Tuple[str, int]] = set()
        unicast_targets: List[Tuple[str, int]] = []
        if self._loopback_target is not None:
            lb_host, lb_port = self._loopback_target
            if lb_host and 1 <= lb_port <= 65535:
                seen_targets.add((lb_host, lb_port))
                unicast_targets.append((lb_host, lb_port))

        with self._notify_clients_lock:
            self._prune_notify_clients_locked(now_mono)
            client_items = list(self._notify_clients.items())

        for ip, (port, _seen) in client_items:
            pair = (ip, port)
            if 1 <= port <= 65535 and pair not in seen_targets:
                seen_targets.add(pair)
                unicast_targets.append(pair)

        bcast_target: Optional[Tuple[str, int]] = None
        if self._enable_subnet_broadcast and 1 <= self._notify_port <= 65535:
            bcast_ip = detect_lan_broadcast_ip()
            bcast_pair = (bcast_ip, self._notify_port)
            if bcast_pair not in seen_targets:
                bcast_target = bcast_pair

        return unicast_targets, bcast_target

    def _transmit_udp_datagram(self, datagram: bytes) -> None:
        if not self._enable_lan_notify:
            return
        now = time.monotonic()
        unicast_targets, bcast_target = self._collect_udp_targets(now)
        sender = self._udp_sender
        if sender is not None:
            for addr in unicast_targets:
                try:
                    sender(datagram, addr)
                except Exception:
                    logger.debug("Custom udp_sender failed for %r", addr, exc_info=True)
            if bcast_target is not None:
                try:
                    sender(datagram, bcast_target)
                except Exception:
                    logger.debug("Custom udp_sender broadcast failed for %r", bcast_target, exc_info=True)
            return

        if not unicast_targets and bcast_target is None:
            return
        sock = self._get_or_open_udp_notify_socket()
        if sock is None:
            return
        for addr in unicast_targets:
            try:
                sock.sendto(datagram, addr)
            except OSError:
                pass
        if bcast_target is not None:
            try:
                sock.sendto(datagram, bcast_target)
            except OSError:
                if bcast_target[0] != "255.255.255.255":
                    try:
                        sock.sendto(datagram, ("255.255.255.255", bcast_target[1]))
                    except OSError:
                        pass

    def _udp_notify_loop(self) -> None:
        while not self._demo_stop_evt.is_set():
            now = time.monotonic()

            pending_ov_due: Optional[float]
            with self._lock:
                pending_ov_due = self._pending_override_due_mono

            if pending_ov_due is not None and now >= pending_ov_due:
                self._record_big_change_if_needed(now_mono=now, flush_pending_override=True)
                now = time.monotonic()
                with self._lock:
                    pending_ov_due = self._pending_override_due_mono

            due_batch: List[_ScheduledUdpSend] = []
            next_send_due: Optional[float] = None
            with self._udp_queue_lock:
                while self._udp_send_queue and self._udp_send_queue[0].due_mono <= now + 0.002:
                    due_batch.append(self._udp_send_queue.pop(0))
                if self._udp_send_queue:
                    next_send_due = self._udp_send_queue[0].due_mono

            for item in due_batch:
                if self._demo_stop_evt.is_set():
                    return
                self._transmit_udp_datagram(item.datagram)

            if due_batch:
                continue

            next_wake: Optional[float] = pending_ov_due
            if next_send_due is not None:
                next_wake = (
                    next_send_due if next_wake is None else min(next_wake, next_send_due)
                )

            if next_wake is None:
                self._udp_notify_evt.wait()
                self._udp_notify_evt.clear()
            else:
                wait_sec = max(0.0, next_wake - time.monotonic())
                if self._udp_notify_evt.wait(timeout=wait_sec):
                    self._udp_notify_evt.clear()

    # ------------------------------------------------------------------
    # Connection Persistence & Adaptive Background Polling
    # ------------------------------------------------------------------
    def _build_persistence_payload_locked(self) -> Optional[Dict[str, Any]]:
        if self._persistence_path is None:
            return None
        payload: Dict[str, Any] = {
            "version": self.PERSISTENCE_SCHEMA_VERSION,
            "host": str(self._saved_host or ""),
            "port": int(self._saved_port or 2222),
            "desired_connected": bool(self._persisted_desired_connected),
            "device_name": str(self._saved_device_name or ""),
            "device_version": str(self._saved_device_version or ""),
            "model_id": self._saved_model_id,
            "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if self._saved_last_job_filename:
            payload["last_job_filename"] = str(self._saved_last_job_filename)
        return payload

    def _persist_cached_job_file(self, clean_name: str, raw_bytes: bytes) -> None:
        """Persist a real `.nc` job copy under `<cache_dir>/cached_jobs/` so cold restarts
        can instantly re-pair an active Z1 job without waiting for a full SD download."""
        with self._lock:
            jobs_dir = self._persisted_jobs_dir
        if jobs_dir is None or not clean_name or not raw_bytes:
            return
        try:
            jobs_dir.mkdir(parents=True, exist_ok=True)
            dst = jobs_dir / clean_name
            dst.write_bytes(raw_bytes)
            # Prune oldest cached `.nc` files beyond 12 to keep cache bounded
            files = sorted(
                (p for p in jobs_dir.iterdir() if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old_p in files[12:]:
                try:
                    old_p.unlink()
                except OSError:
                    pass
        except OSError as exc:
            logger.debug("Skipping cached_jobs write for %s: %s", clean_name, exc)

    def _write_persistence_snapshot(self, payload: Optional[Dict[str, Any]]) -> None:
        if payload is None:
            return
        with self._lock:
            target_path = self._persistence_path
        if target_path is None:
            return
        encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        with self._persist_io_lock:
            tmp_path: Optional[Path] = None
            try:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=str(target_path.parent),
                    prefix=f".{target_path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as fp:
                    tmp_path = Path(fp.name)
                    fp.write(encoded)
                    fp.flush()
                    try:
                        os.fsync(fp.fileno())
                    except OSError:
                        pass
                for attempt in range(3):
                    try:
                        os.replace(tmp_path, target_path)
                        break
                    except PermissionError:
                        if attempt >= 2:
                            raise
                        time.sleep(0.01)
            except OSError as exc:
                logger.warning("Failed to persist Z1 monitor connection state to %s: %s", target_path, exc)
            finally:
                if tmp_path is not None and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

    def _enrich_saved_device_from_discovery_locked(self, host: str, port: int) -> bool:
        changed = False
        if not host:
            return False
        for m in self.discovery.list_machines():
            if str(m.get("ip") or "") == host:
                m_name = str(m.get("name") or "").strip()
                m_ver = str(m.get("version") or "").strip()
                if m_name and m_name != self._saved_device_name:
                    self._saved_device_name = m_name
                    changed = True
                if m_ver and m_ver != self._saved_device_version:
                    self._saved_device_version = m_ver
                    changed = True
                break
        return changed

    def configure_persistence(
        self,
        persistence_path: Union[Path, str],
        auto_restore: bool = True,
    ) -> bool:
        target = Path(persistence_path)
        doc: Optional[Dict[str, Any]] = None
        if target.is_file():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    doc = loaded
            except (OSError, ValueError, TypeError) as exc:
                logger.warning("Ignoring unreadable monitor_connection.json at %s: %s", target, exc)

        restore_target: Optional[Tuple[str, int]] = None
        jobs_dir = target.parent / "cached_jobs"
        saved_last_job = ""
        with self._lock:
            self._persistence_path = target
            self._persisted_jobs_dir = jobs_dir
            if doc is not None:
                host = str(doc.get("host") or "").strip()
                raw_port = doc.get("port")
                try:
                    port = int(raw_port) if raw_port is not None and not isinstance(raw_port, bool) else 2222
                except (ValueError, TypeError):
                    port = 2222
                if not (1 <= port <= 65535):
                    port = 2222

                raw_model = doc.get("model_id")
                model_id: Optional[int] = None
                if raw_model is not None and not isinstance(raw_model, bool):
                    try:
                        model_id = int(raw_model)
                    except (ValueError, TypeError):
                        model_id = None

                desired = bool(doc.get("desired_connected", False)) and bool(host) and port != 82
                saved_last_job = str(doc.get("last_job_filename") or "").strip()
                self._saved_host = host
                self._saved_port = port
                self._saved_device_name = str(doc.get("device_name") or "").strip()
                self._saved_device_version = str(doc.get("device_version") or "").strip()
                self._saved_model_id = model_id
                self._saved_last_job_filename = saved_last_job
                self._persisted_desired_connected = desired
                if auto_restore and desired:
                    restore_target = (host, port)

        # Pre-load cached `.nc` files into registry (select=False!) so no job is shown by default
        # on cold-start, yet a matching active CNC job re-pairs immediately upon connection.
        if jobs_dir.is_dir():
            try:
                cached_files = sorted(
                    (p for p in jobs_dir.iterdir() if p.is_file()),
                    key=lambda p: (
                        0 if (saved_last_job and self._norm_key(p.name) == self._norm_key(saved_last_job)) else 1,
                        -p.stat().st_mtime,
                    ),
                )
                for p in cached_files[:12]:
                    try:
                        raw_b = p.read_bytes()
                        if not raw_b:
                            continue
                        safe_nm = self._safe_filename(p.name)
                        k = self._norm_key(safe_nm)
                        tl_cached = parse_nc_timeline(raw_b, filename=safe_nm)
                        entry_cached = RegisteredJobEntry(
                            filename=safe_nm,
                            source="cache",
                            timeline=tl_cached,
                            registered_at=p.stat().st_mtime,
                            raw_bytes=raw_b,
                            raw_size_bytes=len(raw_b),
                            source_path=p,
                        )
                        with self._lock:
                            if k not in self._jobs:
                                self._store_job_entry_locked(k, entry_cached)
                    except OSError:
                        continue
            except OSError:
                pass

        if restore_target is not None:
            try:
                self.connect(restore_target[0], restore_target[1], auto_reconnect=True)
                return True
            except ValueError as exc:
                logger.warning("Skipping invalid persisted Z1 connection target %r: %s", restore_target, exc)
                return False
        return False

    def _trigger_action_poll_burst_locked(self, now_mono: Optional[float] = None) -> None:
        """Briefly accelerate Z1 TCP status polling after a remote command so multi-step
        transitions (Run->Hold, Abort->Idle + spindle spindown unlocking jog_ok) propagate fast."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        self._action_fast_poll_until_mono = max(
            self._action_fast_poll_until_mono,
            now + self.ACTION_BURST_WINDOW_SEC,
        )
        self._refresh_poll_cadence_locked(now)
        self.tcp_client.wake_poll()

    def _refresh_poll_cadence_locked(
        self,
        now_mono: Optional[float] = None,
        tracker: Optional[PoliteCoexistenceTracker] = None,
    ) -> Tuple[float, bool]:
        now = time.monotonic() if now_mono is None else float(now_mono)
        ui_active = (
            self._last_ui_activity_mono is not None
            and (now - self._last_ui_activity_mono) <= self.UI_ACTIVE_WINDOW_SEC
        )
        in_action_burst = self._live_mode and now < self._action_fast_poll_until_mono
        if in_action_burst:
            poll_sec = self.ACTION_BURST_POLL_SEC
            bg_mode = not ui_active
        elif not self._live_mode or ui_active:
            poll_sec = self.INTERACTIVE_POLL_SEC
            bg_mode = False
        else:
            bg_mode = True
            state_low = str(self._live_telem.state or "Idle").strip().lower()
            has_job = (
                self.tcp_client.tracker.prev_has_p_field
                or self._live_telem.has_p_field
                or (tracker is not None and tracker.prev_has_p_field)
            )
            if state_low in self._ACTIVE_CNC_STATES or has_job:
                poll_sec = self.BACKGROUND_ACTIVE_POLL_SEC
            else:
                poll_sec = self.BACKGROUND_IDLE_POLL_SEC

        near_sp_eta = self._nearest_scheduled_pause_eta_locked()
        if (
            self._live_mode
            and near_sp_eta is not None
            and near_sp_eta <= self.SCHEDULED_PAUSE_NEAR_WINDOW_SEC
        ):
            poll_sec = min(poll_sec, self.SCHEDULED_PAUSE_NEAR_POLL_SEC)

        self._effective_poll_sec = poll_sec
        self._background_mode = bg_mode
        self.tcp_client.tracker.set_poll_interval(poll_sec)
        if tracker is not None and tracker is not self.tcp_client.tracker:
            tracker.set_poll_interval(poll_sec)
        return poll_sec, bg_mode

    # ------------------------------------------------------------------
    # Scheduled Pause After Operation Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _is_segment_pause_eligible(segments: Sequence[Any], idx: int) -> bool:
        if idx < 0 or idx >= len(segments) - 1:
            return False
        seg = segments[idx]
        if str(getattr(seg, "status", "upcoming") or "upcoming").lower() == "completed":
            return False
        next_seg = segments[idx + 1]
        if bool(getattr(next_seg, "requires_tool_change", False)):
            return False
        return True

    @staticmethod
    def _segment_pause_ineligible_reason(segments: Sequence[Any], idx: int) -> str:
        if idx < 0 or idx >= len(segments):
            return f"Operation index {idx} out of range"
        if idx >= len(segments) - 1:
            return "Cannot schedule a pause after the final operation"
        seg = segments[idx]
        if str(getattr(seg, "status", "upcoming") or "upcoming").lower() == "completed":
            return f"Operation '{getattr(seg, 'name', '') or f'Op {idx + 1}'}' is already completed"
        next_seg = segments[idx + 1]
        if bool(getattr(next_seg, "requires_tool_change", False)):
            return "Next operation already pauses for a tool change"
        return "Operation is not eligible for a scheduled pause"

    def _clear_scheduled_pauses_locked(self, *, clear_triggered: bool = True) -> None:
        self._scheduled_pause_segments.clear()
        self._scheduled_pause_job_key = None
        if clear_triggered:
            self._triggered_scheduled_pause = None

    def _ensure_scheduled_pause_job_locked(self, job_key: Optional[str]) -> None:
        if not job_key:
            self._clear_scheduled_pauses_locked(clear_triggered=True)
            return
        if self._scheduled_pause_job_key is not None and self._scheduled_pause_job_key != job_key:
            self._scheduled_pause_segments.clear()
            self._triggered_scheduled_pause = None
        self._scheduled_pause_job_key = job_key

    def _nearest_scheduled_pause_eta_locked(self) -> Optional[float]:
        if not self._live_mode or not self._scheduled_pause_segments:
            return None
        state_low = str(self._live_telem.state or "").strip().lower()
        if state_low != "run":
            return None
        entry = self._get_active_entry_locked()
        if entry is None:
            return None
        job_key = self._norm_key(entry.filename)
        if self._scheduled_pause_job_key != job_key:
            return None
        if self._live_sd_filename and self._norm_key(self._live_sd_filename) != job_key:
            return None
        tl = entry.timeline
        if not tl.segments or tl.total_lines <= 0 or len(tl.t_cum) == 0:
            return None
        eff_line = int(self._live_telem.played_lines or 0)
        if eff_line <= 0 and float(self._live_telem.file_pct or 0.0) > 0.0:
            eff_line = int(round((min(100.0, max(0.0, float(self._live_telem.file_pct))) / 100.0) * tl.total_lines))
        eff_line = max(0, min(tl.total_lines, eff_line))
        t_now = float(tl.t_cum[eff_line])
        ov_factor = max(0.1, float(self._live_telem.feed_override_pct or 100.0) / 100.0)
        best_eta: Optional[float] = None
        for idx in sorted(self._scheduled_pause_segments):
            if 0 <= idx < len(tl.segments):
                end_ln = max(0, min(tl.total_lines, int(tl.segments[idx].end_line)))
                t_end = float(tl.t_cum[end_ln])
                eta = max(0.0, (t_end - t_now) / ov_factor)
                if best_eta is None or eta < best_eta:
                    best_eta = eta
        return best_eta

    def _check_live_scheduled_pause_locked(
        self,
        telem: Z1Telemetry,
        prev_state_low: str,
        now_mono: float,
    ) -> bool:
        """
        Inspect live telemetry against armed operation-end pauses.
        Returns True when the caller should send `suspend` (`0xA2 b"suspend"`) to pause the Z1.
        """
        state_low = str(telem.state or "Idle").strip().lower()
        trig = self._triggered_scheduled_pause
        if trig is not None:
            if state_low in ("hold", "pause"):
                trig["observed_hold"] = True
            elif state_low in ("idle", "sleep", "tool", "alarm", "disconnected"):
                self._triggered_scheduled_pause = None
            elif state_low == "run":
                if trig.get("observed_hold") or prev_state_low in ("hold", "pause"):
                    self._triggered_scheduled_pause = None
                elif (now_mono - float(trig.get("triggered_mono") or 0.0)) > 5.0:
                    self._triggered_scheduled_pause = None

        if state_low != "run" or not self._scheduled_pause_segments:
            return False

        entry = self._get_active_entry_locked()
        if entry is None:
            return False
        job_key = self._norm_key(entry.filename)
        if self._scheduled_pause_job_key != job_key:
            return False
        if self._live_sd_filename and self._norm_key(self._live_sd_filename) != job_key:
            return False

        tl = entry.timeline
        if not tl.segments or tl.total_lines <= 0:
            return False
        eff_line = int(telem.played_lines or 0)
        if eff_line <= 0 and float(telem.file_pct or 0.0) > 0.0:
            eff_line = int(round((min(100.0, max(0.0, float(telem.file_pct))) / 100.0) * tl.total_lines))
        eff_line = max(0, min(tl.total_lines, eff_line))
        if eff_line <= 0:
            return False

        for idx in sorted(self._scheduled_pause_segments):
            if idx < 0 or idx >= len(tl.segments) - 1:
                self._scheduled_pause_segments.discard(idx)
                continue
            seg = tl.segments[idx]
            if eff_line >= int(seg.end_line):
                # Disarm this pause (and any earlier missed armed indices) and trigger safe suspend
                for old_idx in [i for i in self._scheduled_pause_segments if i <= idx]:
                    self._scheduled_pause_segments.discard(old_idx)
                self._triggered_scheduled_pause = {
                    "segment_index": int(seg.index),
                    "segment_name": str(seg.name or f"Op {seg.index + 1}"),
                    "job_key": job_key,
                    "triggered_mono": now_mono,
                    "observed_hold": False,
                }
                self._trigger_action_poll_burst_locked(now_mono)
                return True
        return False

    def set_scheduled_pause(
        self,
        *,
        segment_index: Optional[int] = None,
        enabled: Optional[bool] = None,
        action: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Arm, disarm, toggle, or clear automatic safe-pause (`suspend`) triggers at the
        end of specific operations in the active `.nc` job timeline.
        """
        now = time.monotonic()
        with self._lock:
            if self._demo_active:
                self._advance_demo_locked(now)
            entry = self._get_active_entry_locked()
            live_unmatched_sd = (
                self._live_mode
                and bool(self._live_sd_filename)
                and (
                    entry is None
                    or self._norm_key(entry.filename) != self._norm_key(self._live_sd_filename)
                )
            )
            if live_unmatched_sd:
                raise RuntimeError("Active CNC job timeline is still syncing; try again once loaded")
            if entry is None or not entry.timeline.segments:
                raise RuntimeError("No job timeline loaded")

            job_key = self._norm_key(entry.filename)
            self._ensure_scheduled_pause_job_locked(job_key)
            tl = entry.timeline

            if self._demo_active:
                played_ln = self._demo_line
                file_pct = (
                    (self._demo_t_base / tl.base_total_sec) * 100.0
                    if tl.base_total_sec > 1e-6
                    else 0.0
                )
                elapsed_s = self._demo_elapsed_sec
                feed_ov = self._demo_feed_override_pct or 100.0
                mach_state = self._demo_state or "Idle"
                act_t = self._demo_active_tool
                targ_t = self._demo_target_tool
            elif self._live_mode:
                lt = self._live_telem
                played_ln = int(lt.played_lines or 0)
                file_pct = float(lt.file_pct or 0.0)
                elapsed_s = float(lt.elapsed_sec or 0.0)
                feed_ov = float(lt.feed_override_pct or 100.0)
                mach_state = str(lt.state or "Idle")
                act_t = int(lt.active_tool) if lt.active_tool is not None else -1
                targ_t = lt.target_tool
            else:
                played_ln = 0
                file_pct = 0.0
                elapsed_s = 0.0
                feed_ov = 100.0
                mach_state = "Idle"
                act_t = -1
                targ_t = None

            eval_res = tl.evaluate_progress_model(
                played_line=played_ln,
                pct=file_pct,
                elapsed_s=elapsed_s,
                feed_override_pct=feed_ov,
                state=mach_state,
                active_tool=act_t,
                target_tool=targ_t,
            )
            segs = eval_res.segments
            act_low = str(action or "").strip().lower()

            if act_low in ("clear", "clear_all", "clear_scheduled_pauses"):
                self._scheduled_pause_segments.clear()
                self._refresh_poll_cadence_locked(now)
                res_payload: Dict[str, Any] = {
                    "ok": True,
                    "action": "clear_all",
                    "armed_segments": [],
                }
            else:
                if act_low in ("toggle_current", "toggle_pause_after_current"):
                    target_idx = int(eval_res.current_segment_index)
                    res_action = "toggle_pause_after_current"
                else:
                    if segment_index is None or isinstance(segment_index, bool):
                        raise ValueError("Expected 'segment_index' or action='toggle_current'|'clear_all'")
                    target_idx = int(segment_index)
                    res_action = "set_scheduled_pause"

                if target_idx < 0 or target_idx >= len(segs):
                    raise ValueError(f"Operation index {target_idx} out of range (0..{len(segs) - 1})")

                want_enabled = (
                    (target_idx not in self._scheduled_pause_segments)
                    if enabled is None
                    else bool(enabled)
                )
                if want_enabled and not self._is_segment_pause_eligible(segs, target_idx):
                    raise RuntimeError(self._segment_pause_ineligible_reason(segs, target_idx))

                if want_enabled:
                    self._scheduled_pause_segments.add(target_idx)
                else:
                    self._scheduled_pause_segments.discard(target_idx)

                self._refresh_poll_cadence_locked(now)
                if self._live_mode and self.tcp_client.connected:
                    self.tcp_client.wake_poll()

                res_payload = {
                    "ok": True,
                    "action": res_action,
                    "segment_index": target_idx,
                    "segment_name": segs[target_idx].name,
                    "enabled": want_enabled,
                    "armed_segments": sorted(self._scheduled_pause_segments),
                }

        self._notify_listeners()
        self._notify_evt.set()
        return res_payload

    def _on_before_tcp_poll(self, tracker: PoliteCoexistenceTracker, now_mono: float) -> None:
        promoted = False
        auto_dl_spec: Optional[_AutoSdTaskSpec] = None
        with self._lock:
            self._sync_tracker_external_sd_activity_locked(tracker)
            self._refresh_poll_cadence_locked(now_mono, tracker=tracker)
            promoted, auto_dl_spec = self._reconcile_live_job_locked(now_mono)
        if promoted:
            self._notify_listeners()
        if auto_dl_spec is not None:
            self._spawn_auto_sd_task(auto_dl_spec)

    def record_companion_client(
        self,
        *,
        device: str,
        fw_version: Optional[str],
        client_ip: str = "",
        now_epoch: Optional[float] = None,
    ) -> CompanionClientInfo:
        """Record a polling companion display and detect firmware version mismatches."""
        dev_clean = re.sub(r"[^a-zA-Z0-9._-]", "", str(device or "unknown").strip())[:32] or "unknown"
        dev_low = dev_clean.lower()
        from .firmware_version import get_expected_firmware_version

        fallback_ver = EXPECTED_FIRMWARE_VERSIONS.get(dev_low, EXPECTED_FIRMWARE_VERSION)
        expected = get_expected_firmware_version(dev_low, fallback=fallback_ver)
        raw_fw = str(fw_version or "").strip()
        if not raw_fw:
            reported = "legacy"
            mismatch = True
        else:
            reported = raw_fw.lstrip("vV")[:24] or "legacy"
            mismatch = reported != expected.lstrip("vV")
        ip_clean = str(client_ip or "").strip()[:48]
        ts = float(now_epoch) if now_epoch is not None else time.time()
        info = CompanionClientInfo(
            device=dev_clean,
            ip=ip_clean,
            fw_version=reported,
            expected_version=expected,
            mismatch=mismatch,
            last_seen_epoch=ts,
        )
        key = f"{dev_low}@{ip_clean or 'local'}"
        with self._lock:
            # When a device upgrades from pre-versioning ("legacy") firmware to versioned firmware
            # at the same IP, immediately evict the stale legacy entry so the warning clears right away.
            if reported != "legacy":
                stale_legacy = [
                    k
                    for k, v in self._companion_clients.items()
                    if v.ip == ip_clean and v.fw_version == "legacy"
                ]
                for k in stale_legacy:
                    self._companion_clients.pop(k, None)
            self._companion_clients[key] = info
            cutoff = ts - 600.0
            stale = [k for k, v in self._companion_clients.items() if v.last_seen_epoch < cutoff]
            for k in stale:
                self._companion_clients.pop(k, None)
        return info

    def _list_companion_clients_locked(self, now_epoch: Optional[float] = None) -> List[CompanionClientInfo]:
        from .firmware_version import get_expected_firmware_version

        ts = float(now_epoch) if now_epoch is not None else time.time()
        cutoff = ts - 600.0
        stale = [k for k, v in self._companion_clients.items() if v.last_seen_epoch < cutoff]
        for k in stale:
            self._companion_clients.pop(k, None)
        out: List[CompanionClientInfo] = []
        for v in self._companion_clients.values():
            dev_low = v.device.lower()
            fallback_ver = EXPECTED_FIRMWARE_VERSIONS.get(dev_low, EXPECTED_FIRMWARE_VERSION)
            live_exp = get_expected_firmware_version(dev_low, fallback=fallback_ver)
            live_mismatch = (v.fw_version == "legacy") or (v.fw_version.lstrip("vV") != live_exp.lstrip("vV"))
            out.append(
                CompanionClientInfo(
                    device=v.device,
                    ip=v.ip,
                    fw_version=v.fw_version,
                    expected_version=live_exp,
                    mismatch=live_mismatch,
                    last_seen_epoch=v.last_seen_epoch,
                )
            )
        return sorted(out, key=lambda c: c.last_seen_epoch, reverse=True)

    def note_ui_activity(self) -> None:
        now = time.monotonic()
        should_wake = False
        with self._lock:
            was_bg = self._background_mode or (
                self._last_ui_activity_mono is None
                or (now - self._last_ui_activity_mono) > self.UI_ACTIVE_WINDOW_SEC
            )
            self._last_ui_activity_mono = now
            self._refresh_poll_cadence_locked(now)
            if self._live_mode:
                last_rx = self.tcp_client.tracker.last_status_rx_mono
                if was_bg or not self.tcp_client.connected or (now - last_rx) > 2.0:
                    should_wake = True
        if should_wake:
            self.tcp_client.wake_poll()

    def _on_machine_seen(self, machine: DiscoveredMachine) -> None:
        wake_now = False
        dhcp_target: Optional[Tuple[str, int]] = None
        persist_snapshot: Optional[Dict[str, Any]] = None

        machines = self.discovery.list_machines()
        with self._lock:
            if not self._live_mode:
                return
            if not self.tcp_client.connected:
                if machine.ip == self.tcp_client.host:
                    wake_now = True
                elif (
                    self._persisted_desired_connected
                    and self.tcp_client.consecutive_failures >= 2
                    and bool(self._saved_device_name)
                    and machine.name == self._saved_device_name
                    and machine.ip != self.tcp_client.host
                ):
                    matching = [
                        m for m in machines if str(m.get("name") or "") == self._saved_device_name
                    ]
                    target_port = int(machine.port or self._saved_port or 2222)
                    if len(matching) == 1 and target_port != 82:
                        dhcp_target = (machine.ip, target_port)
            elif machine.ip == self.tcp_client.host:
                changed = False
                if machine.name and machine.name != self._saved_device_name:
                    self._saved_device_name = machine.name
                    changed = True
                if machine.version and machine.version != self._saved_device_version:
                    self._saved_device_version = machine.version
                    changed = True
                if changed and self._persistence_path is not None and self._persisted_desired_connected:
                    persist_snapshot = self._build_persistence_payload_locked()

        if persist_snapshot is not None:
            self._write_persistence_snapshot(persist_snapshot)
        if wake_now:
            self.tcp_client.wake_poll()
        elif dhcp_target is not None:
            self.connect(dhcp_target[0], dhcp_target[1], auto_reconnect=True)

    # ------------------------------------------------------------------
    # .NC Job Registry & CNC SD File Management
    # ------------------------------------------------------------------
    @staticmethod
    def _norm_key(filename: str) -> str:
        base = os.path.basename(str(filename or "job.nc").replace("\\", "/")).strip()
        return (base or "job.nc").lower()

    @staticmethod
    def _safe_filename(filename: str) -> str:
        base = os.path.basename(str(filename or "job.nc").replace("\\", "/")).strip()
        cleaned = "".join(ch if (ch.isalnum() or ch in "._- ()") else "_" for ch in base).strip()
        return cleaned or "job.nc"

    @property
    def _demo_current_line(self) -> int:
        return self._demo_line

    @_demo_current_line.setter
    def _demo_current_line(self, value: int) -> None:
        self._demo_line = max(0, int(value))

    def _has_ongoing_active_job_locked(self) -> bool:
        if self._demo_active:
            demo_st = str(self._demo_state or "Idle").strip().lower()
            if demo_st in self._ACTIVE_CNC_STATES or (self._demo_paused and self._demo_line > 0):
                return True
            return False

        if self._live_mode and self.tcp_client.connected and not self._demo_active:
            state_low = str(self._live_telem.state or "Idle").strip().lower()
            if state_low in self._ONGOING_LIVE_CNC_STATES:
                return True
            if (
                (bool(self._live_sd_filename) or self._live_telem.has_p_field)
                and self._live_telem.file_pct > 0.0
                and not (state_low in {"idle", "sleep"} and self._live_telem.file_pct >= 99.9)
            ):
                return True
        return False

    def _store_job_entry_locked(self, key: str, entry: RegisteredJobEntry) -> None:
        if key in self._jobs:
            self._jobs.move_to_end(key)
        self._jobs[key] = entry
        self._demo_sd_files[key] = (entry.filename, entry.raw_bytes)
        while len(self._jobs) > self.MAX_REGISTERED_JOBS:
            evict_key: Optional[str] = None
            for cand_k, cand_e in self._jobs.items():
                if cand_k == key or cand_k == self._active_job_key:
                    continue
                if cand_e.source == "builtin" and len(self._jobs) > 2:
                    continue
                evict_key = cand_k
                break
            if evict_key is None:
                for cand_k in self._jobs.keys():
                    if cand_k != key and cand_k != self._active_job_key:
                        evict_key = cand_k
                        break
            if evict_key is None:
                break
            del self._jobs[evict_key]

    def _promote_staged_bridge_jobs_locked(self, target_key: Optional[str] = None) -> bool:
        if not self._staged_bridge_jobs:
            return False
        if target_key is not None:
            staged = self._staged_bridge_jobs.pop(target_key, None)
            if staged is None:
                return False
            was_active = self._active_job_key == target_key
            self._store_job_entry_locked(target_key, staged)
            if was_active:
                self._active_job_reload_gen += 1
            return True
        keys = list(self._staged_bridge_jobs.keys())
        promoted_active = False
        for k in keys:
            staged = self._staged_bridge_jobs.pop(k, None)
            if staged is not None:
                if self._active_job_key == k:
                    promoted_active = True
                self._store_job_entry_locked(k, staged)
        if promoted_active:
            self._active_job_reload_gen += 1
        return bool(keys)

    @staticmethod
    def _state_bucket_for(state_low: str) -> str:
        st = str(state_low or "idle").strip().lower()
        if st in {"idle", "sleep"}:
            return "idle"
        if st == "tool":
            return "tool"
        if st in {"hold", "pause", "door", "wait"}:
            return "hold"
        return "run"

    def _discard_path_rejections_locked(self, path_key: str, *, include_idle: bool = True) -> None:
        for bkt in ("active", "run", "tool", "hold"):
            self._auto_sd_rejected.discard((path_key, bkt))
        if include_idle:
            self._auto_sd_rejected.discard((path_key, "idle"))

    def _invalidate_sd_verify_locked(self, *, clear_all_rejections: bool = True) -> None:
        self._sd_verify_epoch += 1
        self._verified_job_state = None
        self._auto_sd_synced = None
        self._pct_mismatch_streak = 0
        self._tool_mismatch_streak = 0
        self._suppressed_pct_mismatch_key = None
        self._suppressed_tool_mismatch_key = None
        if clear_all_rejections:
            self._auto_sd_rejected.clear()
            self._auto_sd_failures.clear()

    def _clear_auto_sd_session_locked(self) -> None:
        self._invalidate_sd_verify_locked(clear_all_rejections=True)

    def _set_authoritative_sd_size_locked(self, clean_name: str, size_bytes: int) -> None:
        sz = int(size_bytes)
        if self._live_sd_filename and self._norm_key(self._live_sd_filename) == self._norm_key(clean_name):
            self._live_sd_size_bytes = sz
        if (
            self.tcp_client.tracker.sd_filename
            and self._norm_key(self.tcp_client.tracker.sd_filename) == self._norm_key(clean_name)
        ):
            self.tcp_client.tracker.sd_size_bytes = sz

    def _can_run_polite_ls_fallback_locked(self, start_ext_seq: int) -> bool:
        if not self._live_mode or not self.tcp_client.connected or self._demo_active:
            return False
        cur_ext = int(getattr(self.tcp_client.tracker, "external_sd_activity_seq", 0))
        if cur_ext != start_ext_seq:
            return False
        # Our own completed/rejected 0xB0 RPC sets a +0.5s guard; external Studio SD activity sets >= +3.0s
        if self.tcp_client.tracker.sd_transfer_active_until > (time.monotonic() + 0.65):
            return False
        return True

    def _sync_tracker_external_sd_activity_locked(self, tracker: PoliteCoexistenceTracker) -> None:
        ext_seq = int(getattr(tracker, "external_sd_activity_seq", 0))
        if ext_seq != self._last_tracker_ext_sd_seq:
            self._last_tracker_ext_sd_seq = ext_seq
            self._last_machine_sync_trigger_walltime = time.time()
            self._live_sd_size_bytes = None
            tracker.sd_size_bytes = None
            self.tcp_client.tracker.sd_size_bytes = None
            self._invalidate_sd_verify_locked(clear_all_rejections=True)

    def _is_auto_sd_already_synced_locked(
        self,
        norm_sd_path: str,
        active_entry: Optional[RegisteredJobEntry],
    ) -> bool:
        if self._auto_sd_synced is None or active_entry is None or not self._live_sd_filename:
            return False
        sync_path_low, sync_dl_size, sync_live_size = self._auto_sd_synced
        if sync_path_low != norm_sd_path.lower():
            return False
        if self._norm_key(active_entry.filename) != self._norm_key(self._live_sd_filename):
            return False
        if active_entry.raw_size_bytes != sync_dl_size:
            return False
        if self._live_sd_size_bytes is not None:
            if self._live_sd_size_bytes != sync_dl_size and self._live_sd_size_bytes != sync_live_size:
                return False
        return True

    def _is_job_verified_for_epoch_locked(
        self,
        norm_sd_path: str,
        active_entry: Optional[RegisteredJobEntry],
    ) -> bool:
        if self._verified_job_state is None or active_entry is None:
            return False
        v_epoch, fp = self._verified_job_state
        if v_epoch != self._sd_verify_epoch:
            return False
        if fp.sd_path_low != norm_sd_path.lower():
            return False
        if fp.local_sha256 != active_entry.sha256:
            return False
        if fp.size_bytes != active_entry.raw_size_bytes:
            return False
        if self._live_sd_size_bytes is not None and self._live_sd_size_bytes != fp.size_bytes:
            return False
        return True

    def get_sd_verification_model(self) -> SdJobVerification:
        """Return typed snapshot of the active SD file verification state."""
        with self._lock:
            active_entry = self._get_active_entry_locked()
            if self._verified_job_state is None or active_entry is None:
                return SdJobVerification(verified=False, epoch=self._sd_verify_epoch)
            v_epoch, fp = self._verified_job_state
            is_ver = (
                v_epoch == self._sd_verify_epoch
                and fp.local_sha256 == active_entry.sha256
                and fp.size_bytes == active_entry.raw_size_bytes
            )
            return SdJobVerification(
                verified=is_ver,
                epoch=v_epoch,
                sd_path=fp.sd_path_low,
                local_sha256=fp.local_sha256,
                size_bytes=fp.size_bytes,
                sd_md5=fp.sd_md5,
                sd_timestamp=fp.sd_timestamp,
                prefix_blocks_read=fp.prefix_blocks_read,
            )

    def _update_live_mismatch_streaks_locked(self, telem: Z1Telemetry) -> None:
        state_low = str(telem.state or "Idle").strip().lower()
        active_entry = self._get_active_entry_locked()
        if (
            not self._live_sd_filename
            or active_entry is None
            or self._norm_key(active_entry.filename) != self._norm_key(self._live_sd_filename)
            or not telem.has_p_field
            or state_low not in self._ONGOING_LIVE_CNC_STATES
        ):
            self._pct_mismatch_streak = 0
            self._tool_mismatch_streak = 0
            return

        cur_key = (self._sd_verify_epoch, active_entry.sha256)
        tl = active_entry.timeline
        played_lines = max(0, int(telem.played_lines or 0))
        file_pct = float(telem.file_pct or 0.0)

        if (
            self._suppressed_pct_mismatch_key != cur_key
            and played_lines >= 25
            and 2.0 <= file_pct <= 98.0
            and tl.total_lines >= 80
        ):
            win = tl.expected_file_pct_window(played_lines, lookback_lines=8, lookahead_lines=40)
            if win is not None:
                lo_pct, hi_pct = win
                tol = self.FILE_PCT_MISMATCH_TOLERANCE
                if file_pct < (lo_pct - tol) or file_pct > (hi_pct + tol):
                    self._pct_mismatch_streak += 1
                else:
                    self._pct_mismatch_streak = 0
            else:
                self._pct_mismatch_streak = 0
        else:
            self._pct_mismatch_streak = 0

        if self._suppressed_tool_mismatch_key != cur_key and state_low == "run" and telem.active_tool > 0:
            exp_tool = tl.expected_tool_at_line(played_lines, boundary_guard_lines=25)
            if exp_tool is not None and exp_tool != telem.active_tool:
                self._tool_mismatch_streak += 1
            elif exp_tool is not None:
                self._tool_mismatch_streak = 0
        else:
            self._tool_mismatch_streak = 0

    def _can_schedule_auto_sd_locked(
        self,
        norm_sd_path: str,
        state_bucket: str,
        now_mono: float,
    ) -> bool:
        if not self._auto_sd_download or not self.tcp_client.connected:
            return False
        if (
            self._auto_sd_inflight
            or self._sd_transfer_progress.active
            or self.tcp_client.tracker.in_sd_backoff(now_mono)
        ):
            return False
        path_key = norm_sd_path.lower()
        if (path_key, state_bucket) in self._auto_sd_rejected:
            return False
        if state_bucket != "idle" and (path_key, "active") in self._auto_sd_rejected:
            return False
        fail_cnt, next_retry_mono = self._auto_sd_failures.get(path_key, (0, 0.0))
        if fail_cnt >= self.MAX_AUTO_SD_ATTEMPTS or now_mono < next_retry_mono:
            return False
        return True

    def _reconcile_live_job_locked(
        self,
        now_mono: Optional[float] = None,
    ) -> Tuple[bool, Optional[_AutoSdTaskSpec]]:
        if not self._live_mode or self._demo_active:
            return False, None

        now = time.monotonic() if now_mono is None else float(now_mono)
        state_low = str(self._live_telem.state or "Idle").strip().lower()
        state_bucket = self._state_bucket_for(state_low)

        # Sub-case 1: Idle with no active playing SD filename — verify pre-existing non-builtin
        # job on first load (connect) or right after an external Studio SD upload!
        if not self._live_sd_filename:
            if state_low not in {"idle", "sleep"} or self._live_telem.has_p_field:
                return False, None
            active_entry = self._get_active_entry_locked()
            if (
                active_entry is None
                or active_entry.source == "builtin"
                or active_entry.registered_at > (self._last_machine_sync_trigger_walltime + 1e-3)
            ):
                return False, None
            try:
                _, idle_sd_path = normalize_sd_gcode_path(active_entry.filename)
            except ValueError:
                return False, None
            if self._is_job_verified_for_epoch_locked(idle_sd_path, active_entry):
                return False, None
            if not self._can_schedule_auto_sd_locked(idle_sd_path, "idle", now):
                return False, None
            self._auto_sd_inflight = True
            return (
                False,
                _AutoSdTaskSpec(
                    action="verify",
                    norm_sd_path=idle_sd_path,
                    state_bucket="idle",
                    expected_size_bytes=None,
                    settle_sec=self.AUTO_VERIFY_SETTLE_SEC,
                    triggered_by_mismatch=False,
                    idle_candidate_only=True,
                ),
            )

        raw_completed_idle = (
            state_low in {"idle", "sleep"}
            and self._live_telem.has_p_field
            and self._live_telem.file_pct >= 99.9
        )
        is_completed_idle = raw_completed_idle and not self._force_completed_idle_verify

        target_key = self._norm_key(self._live_sd_filename)
        raw_sd_ref = self._live_sd_path or self._live_sd_filename
        try:
            _, norm_sd_path = normalize_sd_gcode_path(raw_sd_ref)
        except ValueError:
            return False, None

        active_entry = self._get_active_entry_locked()
        epoch_verified = self._is_job_verified_for_epoch_locked(norm_sd_path, active_entry)
        played_lines = max(0, int(self._live_telem.played_lines or 0))

        mismatch_kind: Optional[str] = None
        if active_entry is None or (
            active_entry.source == "builtin" and self._norm_key(active_entry.filename) != target_key
        ):
            mismatch_kind = "unloaded"
        elif self._norm_key(active_entry.filename) != target_key:
            mismatch_kind = "filename"
        elif not is_completed_idle:
            if (
                self._live_sd_size_bytes is not None
                and active_entry.raw_size_bytes != self._live_sd_size_bytes
            ):
                mismatch_kind = "detail_size"
            elif (
                played_lines > 0
                and active_entry.timeline.total_lines > 0
                and played_lines > active_entry.timeline.total_lines
            ):
                mismatch_kind = "detail_lines"
            elif self._pct_mismatch_streak >= self.FILE_PCT_MISMATCH_CONSECUTIVE:
                mismatch_kind = "detail_pct_curve"
            elif self._tool_mismatch_streak >= self.TOOL_MISMATCH_CONSECUTIVE:
                mismatch_kind = "detail_tool"
            elif not epoch_verified:
                mismatch_kind = "verify_prefix"

        if mismatch_kind is None:
            return False, None

        # When verifying a same-name job or checking telemetry curve/tool divergence, probe SD directly!
        if mismatch_kind in ("verify_prefix", "detail_pct_curve", "detail_tool"):
            if is_completed_idle or not self._can_schedule_auto_sd_locked(norm_sd_path, state_bucket, now):
                return False, None
            is_live_mismatch = mismatch_kind in ("detail_pct_curve", "detail_tool")
            self._auto_sd_inflight = True
            return (
                False,
                _AutoSdTaskSpec(
                    action="verify",
                    norm_sd_path=norm_sd_path,
                    state_bucket=state_bucket,
                    expected_size_bytes=self._live_sd_size_bytes,
                    settle_sec=0.0 if is_live_mismatch else self.AUTO_VERIFY_SETTLE_SEC,
                    triggered_by_mismatch=is_live_mismatch,
                    mismatch_kind=mismatch_kind,
                    idle_candidate_only=False,
                ),
            )

        stale_entry = active_entry if mismatch_kind in ("detail_size", "detail_lines") else None
        if stale_entry is not None:
            # Invalidate verified/synced latches, while NEVER clearing `_auto_sd_rejected` or
            # `_auto_sd_failures` inside level-triggered `_reconcile_live_job_locked`!
            self._verified_job_state = None
            self._auto_sd_synced = None

        req_size = self._live_sd_size_bytes

        def _cand_valid(cand: RegisteredJobEntry) -> bool:
            if stale_entry is not None:
                if cand is stale_entry or cand.raw_bytes == stale_entry.raw_bytes:
                    return False
            if self._norm_key(cand.filename) != target_key:
                return False
            if req_size is not None and cand.raw_size_bytes != req_size:
                return False
            if played_lines > 0 and cand.timeline.total_lines < played_lines:
                return False
            return True

        def _maybe_verify_promoted_cand(cand: RegisteredJobEntry) -> Optional[_AutoSdTaskSpec]:
            if is_completed_idle or self._is_job_verified_for_epoch_locked(norm_sd_path, cand):
                return None
            if not self._can_schedule_auto_sd_locked(norm_sd_path, state_bucket, now):
                return None
            self._auto_sd_inflight = True
            return _AutoSdTaskSpec(
                action="verify",
                norm_sd_path=norm_sd_path,
                state_bucket=state_bucket,
                expected_size_bytes=self._live_sd_size_bytes,
                settle_sec=self.AUTO_VERIFY_SETTLE_SEC,
                triggered_by_mismatch=False,
                idle_candidate_only=False,
            )

        # Step A — Try Cache First (instant UI pairing + background prefix-chunk verify!)
        prev_active_key = self._active_job_key
        staged_cand = self._staged_bridge_jobs.get(target_key)
        if staged_cand is not None and _cand_valid(staged_cand):
            self._staged_bridge_jobs.pop(target_key, None)
            self._store_job_entry_locked(target_key, staged_cand)
            self._active_job_key = target_key
            if prev_active_key == target_key:
                self._active_job_reload_gen += 1
            return True, _maybe_verify_promoted_cand(staged_cand)

        mem_cand = self._jobs.get(target_key)
        if mem_cand is not None and _cand_valid(mem_cand):
            self._active_job_key = target_key
            if prev_active_key == target_key and stale_entry is not None:
                self._active_job_reload_gen += 1
            return True, _maybe_verify_promoted_cand(mem_cand)

        disk_dirs: List[Path] = []
        if self._persisted_jobs_dir is not None and self._persisted_jobs_dir.is_dir():
            disk_dirs.append(self._persisted_jobs_dir)
        if self._uploads_dir.is_dir():
            disk_dirs.append(self._uploads_dir)

        for search_dir in disk_dirs:
            try:
                for p in search_dir.iterdir():
                    if not p.is_file() or self._norm_key(p.name) != target_key:
                        continue
                    if req_size is not None:
                        try:
                            if p.stat().st_size != req_size:
                                continue
                        except OSError:
                            continue
                    try:
                        disk_bytes = p.read_bytes()
                    except OSError:
                        continue
                    if not disk_bytes:
                        continue
                    if stale_entry is not None and disk_bytes == stale_entry.raw_bytes:
                        continue
                    safe_nm = self._safe_filename(p.name)
                    tl_disk = parse_nc_timeline(disk_bytes, filename=safe_nm)
                    disk_entry = RegisteredJobEntry(
                        filename=safe_nm,
                        source="cache",
                        timeline=tl_disk,
                        registered_at=time.time(),
                        raw_bytes=disk_bytes,
                        raw_size_bytes=len(disk_bytes),
                        source_path=p,
                    )
                    if _cand_valid(disk_entry):
                        self._store_job_entry_locked(target_key, disk_entry)
                        self._active_job_key = target_key
                        if prev_active_key == target_key:
                            self._active_job_reload_gen += 1
                        return True, _maybe_verify_promoted_cand(disk_entry)
            except OSError:
                pass

        # Step B — Auto-Download from Machine SD Card (background daemon thread)
        if is_completed_idle or not self._can_schedule_auto_sd_locked(norm_sd_path, state_bucket, now):
            return False, None

        self._auto_sd_inflight = True
        return (
            False,
            _AutoSdTaskSpec(
                action="download",
                norm_sd_path=norm_sd_path,
                state_bucket=state_bucket,
                expected_size_bytes=self._live_sd_size_bytes,
                settle_sec=0.0,
                triggered_by_mismatch=False,
                idle_candidate_only=False,
            ),
        )

    def _spawn_auto_sd_download(
        self,
        norm_sd_path: str,
        state_bucket: str,
        expected_size_bytes: Optional[int],
    ) -> None:
        self._spawn_auto_sd_task(
            _AutoSdTaskSpec(
                action="download",
                norm_sd_path=norm_sd_path,
                state_bucket=state_bucket,
                expected_size_bytes=expected_size_bytes,
            )
        )

    def _spawn_auto_sd_task(self, spec: _AutoSdTaskSpec) -> None:
        norm_sd_path = spec.norm_sd_path
        state_bucket = spec.state_bucket
        expected_size_bytes = spec.expected_size_bytes
        path_key = norm_sd_path.lower()

        def _auto_dl_worker() -> None:
            followup_spec: Optional[_AutoSdTaskSpec] = None
            followup_promoted = False
            try:
                with self._lock:
                    start_epoch = self._sd_verify_epoch
                    start_ext_seq = int(
                        getattr(self.tcp_client.tracker, "external_sd_activity_seq", 0)
                    )

                if spec.settle_sec > 0.0:
                    deadline = time.monotonic() + float(spec.settle_sec)
                    while time.monotonic() < deadline:
                        if self._demo_stop_evt.wait(min(0.02, max(0.0, deadline - time.monotonic()))):
                            return
                        with self._lock:
                            if not self._live_mode or self._demo_active:
                                return
                            if self._live_sd_filename:
                                try:
                                    _, cur_p = normalize_sd_gcode_path(
                                        self._live_sd_path or self._live_sd_filename
                                    )
                                except ValueError:
                                    return
                                if cur_p.lower() != path_key:
                                    return
                            elif not spec.idle_candidate_only and self._sd_verify_epoch != start_epoch:
                                return

                with self._lock:
                    if (
                        not self._live_mode
                        or not self.tcp_client.connected
                        or self._demo_active
                        or self._sd_transfer_progress.active
                        or self.tcp_client.tracker.in_sd_backoff()
                    ):
                        return

                    if spec.action == "download":
                        cached_entry = None
                    else:
                        if spec.idle_candidate_only:
                            st_now = str(self._live_telem.state or "Idle").strip().lower()
                            if self._live_sd_filename or st_now not in {"idle", "sleep"}:
                                return
                            cached_entry = self._get_active_entry_locked()
                            if (
                                cached_entry is None
                                or cached_entry.source == "builtin"
                                or normalize_sd_gcode_path(cached_entry.filename)[1].lower() != path_key
                            ):
                                return
                        else:
                            if not self._live_sd_filename:
                                return
                            _, cur_live_path = normalize_sd_gcode_path(
                                self._live_sd_path or self._live_sd_filename
                            )
                            if cur_live_path.lower() != path_key:
                                return
                            cached_entry = self._get_active_entry_locked()
                            if (
                                cached_entry is None
                                or self._norm_key(cached_entry.filename)
                                != self._norm_key(self._live_sd_filename)
                            ):
                                cached_entry = None

                        if (
                            cached_entry is not None
                            and not spec.triggered_by_mismatch
                            and self._is_job_verified_for_epoch_locked(norm_sd_path, cached_entry)
                        ):
                            return

                    cur_state_low = str(self._live_telem.state or "Idle").strip().lower()
                    eff_bucket = self._state_bucket_for(cur_state_low)
                    known_sz = self._live_sd_size_bytes
                    verify_epoch_snap = self._sd_verify_epoch

                if spec.action == "download" or cached_entry is None or not cached_entry.raw_bytes:
                    res = self.download_sd_file(norm_sd_path, select=True, max_attempts=1)
                    dl_size = int(res.get("size_bytes") or 0)
                    with self._lock:
                        self._force_completed_idle_verify = False
                        self._auto_sd_failures.pop(path_key, None)
                        self._discard_path_rejections_locked(path_key, include_idle=True)
                        live_sz = (
                            self._live_sd_size_bytes
                            if self._live_sd_size_bytes is not None
                            else expected_size_bytes
                        )
                        self._auto_sd_synced = (path_key, dl_size, live_sz)
                    return

                # Prefix-chunk + MD5/size verification (`0xB0`->`0xB1`->`0xB2`->first N `0xB3` chunks)
                clean_name, _ = normalize_sd_gcode_path(norm_sd_path)
                cached_bytes = cached_entry.raw_bytes
                cached_sha = cached_entry.sha256
                activated_xfer_ui = False

                def _on_verify_dl_progress(
                    done_blocks: int,
                    total_blocks: int,
                    bytes_rx: int,
                    attempt: int,
                    total_retries: int,
                ) -> None:
                    nonlocal activated_xfer_ui
                    activated_xfer_ui = True
                    pct_val = (
                        round(min(100.0, max(0.0, (float(done_blocks) / float(total_blocks)) * 100.0)), 1)
                        if total_blocks > 0
                        else 0.0
                    )
                    with self._lock:
                        self._sd_transfer_progress = SdTransferProgress(
                            active=True,
                            direction="download",
                            stage="downloading",
                            filename=clean_name,
                            sd_path=norm_sd_path,
                            done_blocks=int(done_blocks),
                            total_blocks=int(total_blocks),
                            bytes_downloaded=int(bytes_rx),
                            bytes_total=int(known_sz or (int(total_blocks) * FILE_BLOCK_BYTES if total_blocks > 0 else 0)),
                            pct=pct_val,
                            attempt=int(attempt),
                            max_attempts=1,
                            retries=int(total_retries),
                        )
                    self._notify_listeners()

                try:
                    vres = self.tcp_client.verify_or_download_sd_file(
                        norm_sd_path,
                        cached_bytes,
                        prefix_blocks=self.AUTO_VERIFY_PREFIX_BLOCKS,
                        known_sd_size=known_sz,
                        download_on_mismatch=True,
                        header_timeout_sec=4.0 if spec.idle_candidate_only else 10.0,
                        max_attempts=1,
                        on_progress=_on_verify_dl_progress,
                    )
                finally:
                    if activated_xfer_ui:
                        with self._lock:
                            prev_p = self._sd_transfer_progress
                            self._sd_transfer_progress = SdTransferProgress(
                                active=False,
                                filename=prev_p.filename,
                                sd_path=prev_p.sd_path,
                                done_blocks=prev_p.done_blocks,
                                total_blocks=prev_p.total_blocks,
                                bytes_downloaded=prev_p.bytes_downloaded,
                                pct=prev_p.pct,
                                attempt=prev_p.attempt,
                                max_attempts=prev_p.max_attempts,
                                retries=prev_p.retries,
                            )
                        self._notify_listeners()

                if vres.matched:
                    ls_ts = ""
                    # If file > prefix_blocks and firmware sent 0*32 placeholder MD5 with unknown SD size,
                    # check exact byte size via `ls -s` (`0xA2`, no \r\n) so tail-only size edits are caught!
                    if (
                        vres.total_blocks > vres.prefix_blocks_read
                        and vres.expected_md5 is None
                        and known_sz is None
                    ):
                        with self._lock:
                            allow_ls = self._can_run_polite_ls_fallback_locked(start_ext_seq)
                        if allow_ls:
                            sd_dir = os.path.dirname(norm_sd_path) or "/sd/gcodes"
                            try:
                                entries = self.tcp_client.list_sd_files(
                                    sd_dir, timeout_sec=1.5, max_attempts=1
                                )
                                matched_entry = next(
                                    (
                                        e
                                        for e in entries
                                        if e.path.lower() == path_key
                                        or self._norm_key(e.name) == self._norm_key(clean_name)
                                    ),
                                    None,
                                )
                                if matched_entry is not None:
                                    ls_ts = matched_entry.timestamp
                                    if (
                                        matched_entry.size_bytes > 0
                                        and matched_entry.size_bytes != len(cached_bytes)
                                    ):
                                        with self._lock:
                                            self._set_authoritative_sd_size_locked(
                                                clean_name, matched_entry.size_bytes
                                            )
                                        self.download_sd_file(norm_sd_path, select=True, max_attempts=1)
                                        return
                            except Z1TransferError:
                                pass

                    with self._lock:
                        self._force_completed_idle_verify = False
                        self._auto_sd_failures.pop(path_key, None)
                        self._discard_path_rejections_locked(path_key, include_idle=True)
                        self._set_authoritative_sd_size_locked(clean_name, len(cached_bytes))
                        fp = _VerifiedJobFingerprint(
                            sd_path_low=path_key,
                            local_sha256=cached_sha,
                            size_bytes=len(cached_bytes),
                            sd_md5=vres.expected_md5,
                            sd_timestamp=ls_ts,
                            prefix_blocks_read=vres.prefix_blocks_read,
                        )
                        self._verified_job_state = (verify_epoch_snap, fp)
                        self._auto_sd_synced = (
                            path_key,
                            len(cached_bytes),
                            self._live_sd_size_bytes if self._live_sd_size_bytes is not None else len(cached_bytes),
                        )
                        if spec.triggered_by_mismatch:
                            if spec.mismatch_kind == "detail_tool":
                                self._suppressed_tool_mismatch_key = (verify_epoch_snap, cached_sha)
                                self._tool_mismatch_streak = 0
                            else:
                                self._suppressed_pct_mismatch_key = (verify_epoch_snap, cached_sha)
                                self._pct_mismatch_streak = 0
                    return

                # Mismatch detected during prefix/MD5/geometry check -> register freshly downloaded bytes!
                if vres.full_bytes is not None:
                    new_raw = vres.full_bytes
                    self.register_gcode_text(
                        filename=clean_name,
                        content=new_raw,
                        source="sd_download",
                        select=True,
                        persist=True,
                        force_select=True,
                    )
                    new_sha = hashlib.sha256(new_raw).hexdigest()
                    with self._lock:
                        self._force_completed_idle_verify = False
                        self._auto_sd_failures.pop(path_key, None)
                        self._discard_path_rejections_locked(path_key, include_idle=True)
                        self._pct_mismatch_streak = 0
                        self._tool_mismatch_streak = 0
                        self._suppressed_pct_mismatch_key = None
                        self._suppressed_tool_mismatch_key = None
                        self._set_authoritative_sd_size_locked(clean_name, len(new_raw))
                        fp_new = _VerifiedJobFingerprint(
                            sd_path_low=path_key,
                            local_sha256=new_sha,
                            size_bytes=len(new_raw),
                            sd_md5=vres.expected_md5 or hashlib.md5(new_raw).hexdigest().lower(),
                            prefix_blocks_read=vres.prefix_blocks_read,
                        )
                        self._verified_job_state = (self._sd_verify_epoch, fp_new)
                        self._auto_sd_synced = (path_key, len(new_raw), len(new_raw))
                    return
            except Z1TransferRejectedError as exc:
                eff_bkt = state_bucket
                with self._lock:
                    cur_st = str(self._live_telem.state or "Idle").strip().lower()
                    eff_bkt = self._state_bucket_for(cur_st)
                    self._auto_sd_rejected.add((path_key, eff_bkt))
                    if eff_bkt != "idle":
                        self._deferred_idle_or_tool_verify = True
                    else:
                        self._force_completed_idle_verify = False
                if not spec.idle_candidate_only:
                    logger.info("Auto SD verify/download rejected for %s (%s): %s", norm_sd_path, eff_bkt, exc)
                # When `0xB0` is rejected with `E_STATES` mid-Run on a same-name active job,
                # fall back politely to `ls -s` (`0xA2`, no \r\n) to detect SD byte-size changes!
                clean_nm_rej, _ = normalize_sd_gcode_path(norm_sd_path)
                with self._lock:
                    act_on_rej = self._get_active_entry_locked()
                    same_active_on_rej = bool(
                        act_on_rej is not None
                        and self._norm_key(act_on_rej.filename) == self._norm_key(clean_nm_rej)
                    )
                    allow_ls_rej = self._can_run_polite_ls_fallback_locked(start_ext_seq)
                if same_active_on_rej and allow_ls_rej and not spec.idle_candidate_only and eff_bkt != "idle":
                    sd_dir = os.path.dirname(norm_sd_path) or "/sd/gcodes"
                    try:
                        entries = self.tcp_client.list_sd_files(sd_dir, timeout_sec=0.8, max_attempts=1)
                        matched_entry = next(
                            (
                                e
                                for e in entries
                                if e.path.lower() == path_key
                                or self._norm_key(e.name) == self._norm_key(clean_nm_rej)
                            ),
                            None,
                        )
                        if matched_entry is not None and matched_entry.size_bytes > 0:
                            with self._lock:
                                cur_act = self._get_active_entry_locked()
                                if cur_act is not None and cur_act.raw_size_bytes != matched_entry.size_bytes:
                                    self._set_authoritative_sd_size_locked(
                                        clean_nm_rej, matched_entry.size_bytes
                                    )
                    except Z1TransferError:
                        pass
            except Z1TransferError as exc:
                with self._lock:
                    prev_cnt, _ = self._auto_sd_failures.get(path_key, (0, 0.0))
                    new_cnt = prev_cnt + 1
                    backoff_idx = min(new_cnt - 1, len(self.AUTO_SD_BACKOFF_SEC) - 1)
                    delay_sec = self.AUTO_SD_BACKOFF_SEC[backoff_idx]
                    self._auto_sd_failures[path_key] = (new_cnt, time.monotonic() + delay_sec)
                logger.warning(
                    "Auto SD download attempt %d/%d failed for %s: %s (cooldown %.0fs)",
                    new_cnt,
                    self.MAX_AUTO_SD_ATTEMPTS,
                    norm_sd_path,
                    exc,
                    delay_sec,
                )
            except Exception:
                logger.debug("Unexpected error in auto SD download worker", exc_info=True)
            finally:
                with self._lock:
                    self._auto_sd_inflight = False
                    if self._live_mode and not self._demo_active:
                        followup_promoted, followup_spec = self._reconcile_live_job_locked()
                if followup_promoted:
                    self._notify_listeners()
                if followup_spec is not None:
                    self._spawn_auto_sd_task(followup_spec)

        t = threading.Thread(target=_auto_dl_worker, name="z1-auto-sd-dl", daemon=True)
        t.start()

    def register_gcode_with_meta(
        self,
        filename: str,
        content: str | bytes,
        source: str = "upload",
        select: bool = True,
        persist: bool = True,
        source_path: Optional[Path | str] = None,
        force_select: bool = False,
    ) -> Tuple[JobTimeline, bool, str]:
        clean_name = self._safe_filename(filename)
        if isinstance(content, (bytes, bytearray, memoryview)):
            raw_bytes = bytes(content)
        else:
            raw_bytes = str(content).encode("utf-8")
        raw_size_bytes = len(raw_bytes)
        timeline = parse_nc_timeline(raw_bytes, filename=clean_name)
        norm_key = self._norm_key(clean_name)
        src_norm = str(source or "upload").strip() or "upload"
        src_low = src_norm.lower()

        resolved_path: Optional[Path] = Path(source_path) if source_path is not None else None
        if persist:
            try:
                self._uploads_dir.mkdir(parents=True, exist_ok=True)
                disk_target = self._uploads_dir / clean_name
                disk_target.write_bytes(raw_bytes)
                resolved_path = disk_target
            except OSError:
                pass

        new_entry = RegisteredJobEntry(
            filename=clean_name,
            source=src_norm,
            timeline=timeline,
            registered_at=time.time(),
            raw_bytes=raw_bytes,
            raw_size_bytes=raw_size_bytes,
            source_path=resolved_path,
        )

        cached_only = False
        with self._lock:
            prev_active_entry = self._get_active_entry_locked()
            prev_active_key = self._active_job_key
            prev_was_live_unmatched = (
                self._live_mode
                and not self._demo_active
                and bool(self._live_sd_filename)
                and (
                    prev_active_entry is None
                    or self._norm_key(prev_active_entry.filename) != self._norm_key(self._live_sd_filename)
                )
            )
            ongoing = self._has_ongoing_active_job_locked()
            if not ongoing and self._staged_bridge_jobs:
                self._promote_staged_bridge_jobs_locked()

            if ongoing and not force_select and (src_low in {"coincam", "bridge"} or not select):
                cur_active = self._get_active_entry_locked()
                is_live_match_unloaded = (
                    self._live_mode
                    and self.tcp_client.connected
                    and not self._demo_active
                    and bool(self._live_sd_filename)
                    and self._norm_key(self._live_sd_filename) == norm_key
                    and (
                        cur_active is None
                        or self._active_job_key != norm_key
                        or cur_active.source == "builtin"
                    )
                )
                if is_live_match_unloaded:
                    self._staged_bridge_jobs.pop(norm_key, None)
                    self._store_job_entry_locked(norm_key, new_entry)
                    self._active_job_key = norm_key
                    cached_only = False
                elif norm_key == self._active_job_key and src_low != "sd_download":
                    self._staged_bridge_jobs[norm_key] = new_entry
                    self._demo_sd_files[norm_key] = (clean_name, raw_bytes)
                    cached_only = True
                else:
                    self._staged_bridge_jobs.pop(norm_key, None)
                    self._store_job_entry_locked(norm_key, new_entry)
                    cached_only = True
            else:
                self._staged_bridge_jobs.pop(norm_key, None)
                self._store_job_entry_locked(norm_key, new_entry)
                if select or force_select:
                    self._active_job_key = norm_key
                    if self._demo_active:
                        self._reset_demo_progress_locked(timeline)
                elif (
                    self._live_mode
                    and not self._demo_active
                    and self._live_sd_filename
                    and self._norm_key(self._live_sd_filename) == norm_key
                ):
                    self._active_job_key = norm_key
                cached_only = bool(not select and not force_select and self._active_job_key != norm_key)

            persist_snapshot: Optional[Dict[str, Any]] = None
            if src_low != "builtin" and not cached_only and self._active_job_key == norm_key:
                if self._saved_last_job_filename != clean_name:
                    self._saved_last_job_filename = clean_name
                    persist_snapshot = self._build_persistence_payload_locked()

            if (
                not cached_only
                and not prev_was_live_unmatched
                and prev_active_entry is not None
                and prev_active_key == norm_key
                and self._active_job_key == norm_key
            ):
                self._active_job_reload_gen += 1

            self._last_register_meta = (cached_only, clean_name)

        if persist and src_low != "builtin":
            self._persist_cached_job_file(clean_name, raw_bytes)
        if persist_snapshot is not None:
            self._write_persistence_snapshot(persist_snapshot)
        self._notify_listeners()
        return timeline, cached_only, clean_name

    def register_gcode(
        self,
        filename: str,
        content: str | bytes,
        source: str = "upload",
        select: bool = True,
        persist: bool = True,
        source_path: Optional[Path | str] = None,
        force_select: bool = False,
    ) -> JobTimeline:
        timeline, _, _ = self.register_gcode_with_meta(
            filename=filename,
            content=content,
            source=source,
            select=select,
            persist=persist,
            source_path=source_path,
            force_select=force_select,
        )
        return timeline

    def register_gcode_text(
        self,
        filename: str,
        content: str | bytes,
        source: str = "upload",
        select: bool = True,
        persist: bool = True,
        source_path: Optional[Path | str] = None,
        force_select: bool = False,
    ) -> JobTimeline:
        """Register `.nc` G-code text/bytes in MonitorService (with optional `_uploads_dir` persistence)."""
        return self.register_gcode(
            filename=filename,
            content=content,
            source=source,
            select=select,
            persist=persist,
            source_path=source_path,
            force_select=force_select,
        )

    def get_job_raw(self, filename: str) -> Optional[Tuple[str, bytes]]:
        """Retrieve `(safe_filename, raw_bytes)` for any registered or persisted `.nc` job."""
        clean_name = self._safe_filename(filename)
        key = self._norm_key(clean_name)
        with self._lock:
            if self._staged_bridge_jobs and not self._has_ongoing_active_job_locked():
                self._promote_staged_bridge_jobs_locked()
            entry = self._jobs.get(key)
            if entry is not None:
                if entry.raw_bytes:
                    return entry.filename, entry.raw_bytes
                if entry.source_path is not None and entry.source_path.is_file():
                    try:
                        return entry.filename, entry.source_path.read_bytes()
                    except OSError:
                        pass
            staged = self._staged_bridge_jobs.get(key)
            if staged is not None and staged.raw_bytes:
                return staged.filename, staged.raw_bytes
            if self._uploads_dir.is_dir():
                disk_candidate = self._uploads_dir / clean_name
                if disk_candidate.is_file():
                    try:
                        return clean_name, disk_candidate.read_bytes()
                    except OSError:
                        pass
                try:
                    for p in self._uploads_dir.iterdir():
                        if p.is_file() and self._norm_key(p.name) == key:
                            return self._safe_filename(p.name), p.read_bytes()
                except OSError:
                    pass
        return None

    def _list_job_models_locked(self) -> List[RegisteredJobSummary]:
        if self._staged_bridge_jobs and not self._has_ongoing_active_job_locked():
            self._promote_staged_bridge_jobs_locked()
        active_entry = self._get_active_entry_locked()
        active_key = self._norm_key(active_entry.filename) if active_entry is not None else None
        return [
            RegisteredJobSummary(
                filename=j.filename,
                title=j.timeline.job_title,
                source=j.source,
                total_lines=j.timeline.total_lines,
                base_total_sec=round(j.timeline.base_total_sec, 1),
                tool_count=len(j.timeline.tools),
                segment_count=len(j.timeline.segments),
                has_thumbnail=j.timeline.has_thumbnail,
                size_bytes=j.raw_size_bytes or len(j.raw_bytes),
                is_selected=self._norm_key(j.filename) == active_key,
                download_url=_job_download_url(j.filename),
            )
            for j in reversed(list(self._jobs.values()))
        ]

    def list_job_models(self) -> List[RegisteredJobSummary]:
        """List all registered local/downloaded `.nc` jobs as typed `RegisteredJobSummary` models."""
        with self._lock:
            return self._list_job_models_locked()

    def list_jobs(self) -> List[Dict[str, Any]]:
        """List all registered local/downloaded `.nc` jobs with download URLs."""
        return [j.to_dict() for j in self.list_job_models()]

    def list_sd_files(self) -> Dict[str, Any]:
        """List `.nc`/`.gcode` files on the Makera Z1 `/sd/gcodes/` card (Live TCP :2222 or Demo)."""
        with self._lock:
            if self._demo_active:
                self._advance_demo_locked(time.monotonic())
                active_entry = self._get_active_entry_locked()
                active_sd_name = active_entry.filename if active_entry is not None else None
                state = self._demo_state
                loaded_keys = set(self._jobs.keys())
                demo_items = list(self._demo_sd_files.values())
                files_out: List[Dict[str, Any]] = []
                for fname, raw_b in demo_items:
                    k = self._norm_key(fname)
                    is_act = bool(active_sd_name and k == self._norm_key(active_sd_name))
                    files_out.append(
                        {
                            "name": fname,
                            "path": f"/sd/gcodes/{fname}",
                            "size_bytes": len(raw_b),
                            "is_active": is_act,
                            "already_loaded": k in loaded_keys,
                        }
                    )
                files_out.sort(key=lambda item: (0 if item["is_active"] else 1, str(item["name"]).lower()))
                return {
                    "ok": True,
                    "mode": "demo",
                    "active_sd_filename": active_sd_name,
                    "machine_state": state,
                    "files": files_out,
                }
            is_live_conn = self._live_mode and self.tcp_client.connected

        if not is_live_conn:
            raise Z1TransferRejectedError("Not connected to CNC")

        sd_entries = self.tcp_client.list_sd_files("/sd/gcodes")
        with self._lock:
            active_sd_name = self._live_sd_filename
            state = self._live_telem.state
            loaded_keys = set(self._jobs.keys())

        files_out = []
        for entry in sd_entries:
            k = self._norm_key(entry.name)
            is_act = bool(active_sd_name and k == self._norm_key(active_sd_name))
            files_out.append(
                {
                    "name": entry.name,
                    "path": entry.path,
                    "size_bytes": entry.size_bytes,
                    "is_active": is_act,
                    "already_loaded": k in loaded_keys,
                }
            )
        files_out.sort(key=lambda item: (0 if item["is_active"] else 1))
        return {
            "ok": True,
            "mode": "live",
            "active_sd_filename": active_sd_name,
            "machine_state": state,
            "files": files_out,
        }

    def download_sd_file(
        self,
        path: str,
        select: bool = True,
        *,
        max_attempts: int = 3,
    ) -> Dict[str, Any]:
        """Download a `.nc` file from CNC `/sd/gcodes/` (Live TCP :2222 or Demo), persist & register it."""
        clean_name, sd_path = normalize_sd_gcode_path(path)
        key = self._norm_key(clean_name)
        max_dl_attempts = max(1, int(max_attempts))

        with self._lock:
            is_demo = self._demo_active
            is_live_conn = self._live_mode and self.tcp_client.connected
            demo_raw: Optional[bytes] = None
            if is_demo:
                if key in self._demo_sd_files:
                    clean_name, demo_raw = self._demo_sd_files[key]
                elif key in self._jobs:
                    clean_name = self._jobs[key].filename
                    demo_raw = self._jobs[key].raw_bytes

        if is_demo:
            if demo_raw is None:
                raise Z1TransferRejectedError(f"SD file not found on CNC: {sd_path}")
            raw_bytes = demo_raw
            final_attempt = 1
            final_retries = 0
        elif is_live_conn:
            with self._lock:
                self._sd_transfer_progress = SdTransferProgress(
                    active=True,
                    direction="download",
                    stage="downloading",
                    filename=clean_name,
                    sd_path=sd_path,
                    done_blocks=0,
                    total_blocks=0,
                    bytes_downloaded=0,
                    bytes_total=0,
                    pct=0.0,
                    attempt=1,
                    max_attempts=max_dl_attempts,
                    retries=0,
                )
            self._notify_listeners()

            def _on_sd_dl_progress(
                done_blocks: int,
                total_blocks: int,
                bytes_rx: int,
                attempt: int,
                total_retries: int,
            ) -> None:
                pct_val = (
                    round(min(100.0, max(0.0, (float(done_blocks) / float(total_blocks)) * 100.0)), 1)
                    if total_blocks > 0
                    else 0.0
                )
                with self._lock:
                    self._sd_transfer_progress = SdTransferProgress(
                        active=True,
                        direction="download",
                        stage="downloading",
                        filename=clean_name,
                        sd_path=sd_path,
                        done_blocks=int(done_blocks),
                        total_blocks=int(total_blocks),
                        bytes_downloaded=int(bytes_rx),
                        bytes_total=int(total_blocks) * FILE_BLOCK_BYTES if total_blocks > 0 else 0,
                        pct=pct_val,
                        attempt=int(attempt),
                        max_attempts=max_dl_attempts,
                        retries=int(total_retries),
                    )
                self._notify_listeners()

            try:
                raw_bytes = self.tcp_client.download_sd_file(
                    sd_path,
                    max_attempts=max_dl_attempts,
                    on_progress=_on_sd_dl_progress,
                )
            finally:
                with self._lock:
                    prev_p = self._sd_transfer_progress
                    self._sd_transfer_progress = SdTransferProgress(
                        active=False,
                        filename=prev_p.filename,
                        sd_path=prev_p.sd_path,
                        done_blocks=prev_p.done_blocks,
                        total_blocks=prev_p.total_blocks,
                        bytes_downloaded=prev_p.bytes_downloaded,
                        pct=prev_p.pct,
                        attempt=prev_p.attempt,
                        max_attempts=prev_p.max_attempts,
                        retries=prev_p.retries,
                    )
                    final_attempt = self._sd_transfer_progress.attempt
                    final_retries = self._sd_transfer_progress.retries
                self._notify_listeners()
        else:
            raise Z1TransferRejectedError("Not connected to CNC")

        timeline = self.register_gcode_text(
            filename=clean_name,
            content=raw_bytes,
            source="sd_download",
            select=bool(select),
            persist=True,
            force_select=bool(select),
        )
        if is_live_conn:
            path_key = sd_path.lower()
            dl_sha = hashlib.sha256(raw_bytes).hexdigest()
            dl_md5 = hashlib.md5(raw_bytes).hexdigest().lower()
            with self._lock:
                self._force_completed_idle_verify = False
                self._auto_sd_failures.pop(path_key, None)
                self._discard_path_rejections_locked(path_key, include_idle=True)
                self._pct_mismatch_streak = 0
                self._tool_mismatch_streak = 0
                self._suppressed_pct_mismatch_key = None
                self._suppressed_tool_mismatch_key = None
                self._set_authoritative_sd_size_locked(clean_name, len(raw_bytes))
                self._auto_sd_synced = (path_key, len(raw_bytes), self._live_sd_size_bytes)
                self._verified_job_state = (
                    self._sd_verify_epoch,
                    _VerifiedJobFingerprint(
                        sd_path_low=path_key,
                        local_sha256=dl_sha,
                        size_bytes=len(raw_bytes),
                        sd_md5=dl_md5,
                        prefix_blocks_read=max(1, (len(raw_bytes) + 8191) // 8192) if raw_bytes else 0,
                    ),
                )

        return {
            "ok": True,
            "filename": clean_name,
            "sd_path": sd_path,
            "job_title": timeline.job_title,
            "size_bytes": len(raw_bytes),
            "line_count": timeline.total_lines,
            "download_url": _job_download_url(clean_name),
            "attempt": final_attempt,
            "retries": final_retries,
        }

    def request_sd_reload(
        self,
        path: Optional[str] = None,
        select: bool = True,
        wait_sec: float = 1.5,
    ) -> Dict[str, Any]:
        """
        Force a fresh `.nc` re-download from the CNC SD card (bypassing local cache and
        clearing any prior auto-download rejection/cooldown), waiting up to `wait_sec`
        before returning `"started"` while the background daemon thread completes.
        """
        with self._lock:
            if self._sd_transfer_progress.active:
                return {
                    "ok": True,
                    "state": "in_progress",
                    "filename": self._sd_transfer_progress.filename,
                    "path": self._sd_transfer_progress.sd_path,
                    "sd_transfer": self._sd_transfer_progress.to_dict(),
                }

            is_demo = self._demo_active
            is_live_conn = self._live_mode and self.tcp_client.connected and not self._demo_active

            if path is not None:
                clean_basename, norm_path = normalize_sd_gcode_path(path)
                if not is_demo and not is_live_conn:
                    raise Z1TransferRejectedError("Not connected to CNC")
            else:
                if is_live_conn:
                    candidate = self._live_sd_path or self._live_sd_filename
                    if not candidate:
                        active_entry = self._get_active_entry_locked()
                        if active_entry is not None and active_entry.source != "builtin":
                            candidate = active_entry.filename
                    if not candidate:
                        raise Z1TransferRejectedError("No active CNC SD file to reload")
                    clean_basename, norm_path = normalize_sd_gcode_path(candidate)
                elif is_demo:
                    active_entry = self._get_active_entry_locked()
                    candidate = (
                        active_entry.filename
                        if active_entry is not None
                        else _build_builtin_demo_nc()[0]
                    )
                    clean_basename, norm_path = normalize_sd_gcode_path(candidate)
                else:
                    raise Z1TransferRejectedError("Not connected to CNC")

            path_key = norm_path.lower()
            self._discard_path_rejections_locked(path_key, include_idle=True)
            self._auto_sd_failures.pop(path_key, None)
            if self._auto_sd_synced is not None and self._auto_sd_synced[0] == path_key:
                self._auto_sd_synced = None
            if self._verified_job_state is not None and self._verified_job_state[1].sd_path_low == path_key:
                self._verified_job_state = None

            if is_live_conn:
                self._sd_transfer_progress = SdTransferProgress(
                    active=True,
                    direction="download",
                    stage="downloading",
                    filename=clean_basename,
                    sd_path=norm_path,
                    done_blocks=0,
                    total_blocks=0,
                    bytes_downloaded=0,
                    bytes_total=0,
                    pct=0.0,
                    attempt=1,
                    max_attempts=3,
                    retries=0,
                )

        done_evt = threading.Event()
        outcome: Dict[str, Any] = {}

        def _reload_worker() -> None:
            try:
                outcome["result"] = self.download_sd_file(norm_path, select=bool(select))
            except BaseException as exc:
                with self._lock:
                    if self._sd_transfer_progress.active and self._sd_transfer_progress.sd_path == norm_path:
                        prev_p = self._sd_transfer_progress
                        self._sd_transfer_progress = SdTransferProgress(
                            active=False,
                            filename=prev_p.filename,
                            sd_path=prev_p.sd_path,
                            done_blocks=prev_p.done_blocks,
                            total_blocks=prev_p.total_blocks,
                            bytes_downloaded=prev_p.bytes_downloaded,
                            pct=prev_p.pct,
                            attempt=prev_p.attempt,
                            max_attempts=prev_p.max_attempts,
                            retries=prev_p.retries,
                        )
                outcome["error"] = exc
            finally:
                done_evt.set()

        worker_thread = threading.Thread(target=_reload_worker, name="z1-sd-reload", daemon=True)
        worker_thread.start()

        finished = done_evt.wait(timeout=max(0.0, float(wait_sec)))
        if finished:
            err = outcome.get("error")
            if err is not None:
                if isinstance(err, BaseException):
                    raise err
            res = outcome["result"]
            with self._lock:
                xfer_dict = self._sd_transfer_progress.to_dict()
            return {
                "ok": True,
                "state": "completed",
                "filename": res.get("filename", clean_basename),
                "path": res.get("sd_path", norm_path),
                "result": res,
                "sd_transfer": xfer_dict,
            }

        with self._lock:
            xfer_dict = self._sd_transfer_progress.to_dict()
        return {
            "ok": True,
            "state": "started",
            "filename": clean_basename,
            "path": norm_path,
            "sd_transfer": xfer_dict,
        }

    def select_job(self, filename: str) -> bool:
        key = self._norm_key(filename)
        persist_snapshot: Optional[Dict[str, Any]] = None
        persist_file: Optional[Tuple[str, bytes]] = None
        with self._lock:
            if key not in self._jobs:
                return False
            prev_key = self._active_job_key
            self._active_job_key = key
            entry = self._jobs[key]
            if prev_key == key:
                self._active_job_reload_gen += 1
            if prev_key != key or self._demo_active:
                self._clear_scheduled_pauses_locked(clear_triggered=True)
            if self._demo_active:
                self._reset_demo_progress_locked(entry.timeline)
            elif prev_key != key and not (self._live_mode and self._live_sd_filename):
                self._reset_monotonic_elapsed_locked(0.0, mode=None, job_key=key, prev_state="Idle")
            if entry.source != "builtin":
                if entry.raw_bytes:
                    persist_file = (entry.filename, entry.raw_bytes)
                if self._saved_last_job_filename != entry.filename:
                    self._saved_last_job_filename = entry.filename
                    persist_snapshot = self._build_persistence_payload_locked()
        if persist_file is not None:
            self._persist_cached_job_file(persist_file[0], persist_file[1])
        if persist_snapshot is not None:
            self._write_persistence_snapshot(persist_snapshot)
        self._notify_listeners()
        return True

    def _get_active_entry_locked(self) -> Optional[RegisteredJobEntry]:
        if self._active_job_key and self._active_job_key in self._jobs:
            return self._jobs[self._active_job_key]
        return None

    def _reset_monotonic_elapsed_locked(
        self,
        new_floor: float = 0.0,
        mode: Optional[str] = None,
        job_key: Optional[str] = None,
        prev_state: str = "Idle",
    ) -> None:
        self._monotonic_elapsed_sec = max(0.0, float(new_floor))
        if mode is not None:
            self._monotonic_mode = mode
        self._monotonic_job_key = job_key
        self._monotonic_prev_state = prev_state

    def _resolve_monotonic_elapsed_locked(
        self,
        *,
        conn_mode: str,
        raw_state: str,
        sd_filename: Optional[str],
        raw_elapsed_sec: float,
        file_pct: float,
        played_lines: int,
    ) -> float:
        """
        Enforce a monotonic `elapsed_sec` high-water mark per active job run so clock
        skew or coarse CNC telemetry updates never make elapsed time jump backwards,
        while resetting cleanly on job changes, Idle->Run starts, or real job resets.
        """
        raw_elap = max(0.0, float(raw_elapsed_sec or 0.0))
        pct_val = max(0.0, float(file_pct or 0.0))
        lines_val = max(0, int(played_lines or 0))
        state_norm = str(raw_state or "Idle").strip() or "Idle"
        state_low = state_norm.lower()
        cur_job_key = self._norm_key(sd_filename) if sd_filename else None

        if conn_mode == "disconnected":
            self._reset_monotonic_elapsed_locked(0.0, mode="disconnected", job_key=None, prev_state="Disconnected")
            return 0.0

        # Mode switch (disconnected <-> live <-> demo)
        if conn_mode != self._monotonic_mode:
            self._monotonic_mode = conn_mode
            self._monotonic_job_key = cur_job_key
            self._monotonic_elapsed_sec = raw_elap
            self._monotonic_prev_state = state_norm
            return self._monotonic_elapsed_sec

        # Job filename changed from one known job to another
        if cur_job_key and self._monotonic_job_key and cur_job_key != self._monotonic_job_key:
            self._monotonic_job_key = cur_job_key
            self._monotonic_elapsed_sec = raw_elap
            self._monotonic_prev_state = state_norm
            return self._monotonic_elapsed_sec
        if cur_job_key and self._monotonic_job_key is None:
            self._monotonic_job_key = cur_job_key

        prev_low = str(self._monotonic_prev_state or "").strip().lower()

        # Machine sitting idle with zeroed telemetry
        if state_low in ("idle", "sleep") and raw_elap <= 0.5 and pct_val <= 0.5 and lines_val <= 1:
            self._monotonic_elapsed_sec = raw_elap
            self._monotonic_prev_state = state_norm
            return self._monotonic_elapsed_sec

        # Brand-new job starting from Idle / Disconnected / Complete
        if (
            prev_low in ("idle", "sleep", "disconnected", "complete", "completed", "done")
            and state_low not in ("idle", "sleep", "disconnected")
            and raw_elap < 5.0
        ):
            self._monotonic_elapsed_sec = raw_elap
            self._monotonic_prev_state = state_norm
            return self._monotonic_elapsed_sec

        # Real mid-run job restart (elapsed dropped > 10s alongside SD % & played_lines resetting near 0)
        if (
            raw_elap < (self._monotonic_elapsed_sec - 10.0)
            and pct_val <= 5.0
            and lines_val <= 10
        ):
            self._monotonic_elapsed_sec = raw_elap
            self._monotonic_prev_state = state_norm
            return self._monotonic_elapsed_sec

        self._monotonic_elapsed_sec = max(self._monotonic_elapsed_sec, raw_elap)
        self._monotonic_prev_state = state_norm
        return self._monotonic_elapsed_sec

    # ------------------------------------------------------------------
    # Live Makera Z1 Connection & Callbacks
    # ------------------------------------------------------------------
    def connect(self, host: str, port: int = 2222, auto_reconnect: bool = True) -> None:
        clean_host = str(host or "").strip()
        if not clean_host:
            raise ValueError("Host IP/hostname is required")
        port_int = int(port)
        if port_int == 82:
            raise ValueError("Refusing port 82 (camera ws_video is single-client only; use TCP port 2222)")

        persist_snapshot: Optional[Dict[str, Any]] = None
        with self._lock:
            if self._demo_active:
                self.stop_demo()
            self._live_mode = True
            self._live_telem = Z1Telemetry()
            self._live_sd_filename = None
            self._live_sd_path = None
            self._live_sd_size_bytes = None
            self._live_sd_from_tracker = False
            self._live_est_sec = None
            self._reverify_on_next_run = True
            self._deferred_idle_or_tool_verify = False
            self._force_completed_idle_verify = False
            self._last_tracker_ext_sd_seq = 0
            self._last_machine_sync_trigger_walltime = time.time()
            self._clear_auto_sd_session_locked()
            self._reset_monotonic_elapsed_locked(0.0, mode="live", job_key=None, prev_state="Disconnected")
            if self._persistence_path is not None and bool(auto_reconnect):
                if not self._saved_host or (clean_host == self._saved_host and port_int == self._saved_port):
                    self._saved_host = clean_host
                    self._saved_port = port_int
                    self._persisted_desired_connected = True
                    self._enrich_saved_device_from_discovery_locked(clean_host, port_int)
                    persist_snapshot = self._build_persistence_payload_locked()
            self._refresh_poll_cadence_locked(time.monotonic())

        if persist_snapshot is not None:
            self._write_persistence_snapshot(persist_snapshot)
        self.tcp_client.connect(host=clean_host, port=port_int, auto_reconnect=auto_reconnect)
        self._notify_listeners()

    def disconnect(self, persist: bool = True) -> None:
        self.tcp_client.disconnect()
        persist_snapshot: Optional[Dict[str, Any]] = None
        with self._lock:
            self._live_mode = False
            self._live_telem = Z1Telemetry()
            self._live_sd_filename = None
            self._live_sd_path = None
            self._live_sd_size_bytes = None
            self._live_sd_from_tracker = False
            self._live_est_sec = None
            self._sd_transfer_progress = SdTransferProgress()
            self._deferred_idle_or_tool_verify = False
            self._force_completed_idle_verify = False
            self._clear_auto_sd_session_locked()
            if self._staged_bridge_jobs and not self._has_ongoing_active_job_locked():
                self._promote_staged_bridge_jobs_locked()
            self._reset_monotonic_elapsed_locked(0.0, mode="disconnected", job_key=None, prev_state="Disconnected")
            if persist:
                self._persisted_desired_connected = False
                if self._persistence_path is not None:
                    if not self._saved_host and self.tcp_client.host:
                        self._saved_host = self.tcp_client.host
                        self._saved_port = self.tcp_client.port or 2222
                    persist_snapshot = self._build_persistence_payload_locked()
            self._refresh_poll_cadence_locked(time.monotonic())
        if persist_snapshot is not None:
            self._write_persistence_snapshot(persist_snapshot)
        self._notify_listeners()

    def _on_live_diagnose(self, diag: Dict[str, Any], tracker: PoliteCoexistenceTracker) -> None:
        _ = tracker
        changed = False
        with self._lock:
            if "light_on" in diag:
                new_val = bool(diag["light_on"])
                if self._live_light_on != new_val:
                    self._live_light_on = new_val
                    changed = True
                self._live_light_diagnose_requested = True
        if changed:
            self._notify_listeners()
            self._notify_evt.set()

    def _on_live_telemetry(self, telem: Z1Telemetry, tracker: PoliteCoexistenceTracker) -> None:
        persist_snapshot: Optional[Dict[str, Any]] = None
        auto_dl_spec: Optional[_AutoSdTaskSpec] = None
        should_request_diag = False
        should_send_scheduled_suspend = False
        now = time.monotonic()
        with self._lock:
            if tracker.light_on is not None:
                self._live_light_on = bool(tracker.light_on)
            elif (
                self._live_light_on is None
                and not self._live_light_diagnose_requested
                and tracker.last_poll_tx_mono > 0.0
                and not tracker.in_sd_backoff(now)
            ):
                self._live_light_diagnose_requested = True
                should_request_diag = True
            self._sync_tracker_external_sd_activity_locked(tracker)
            prev_telem = self._live_telem
            prev_state_low = str(prev_telem.state or "Idle").strip().lower()
            state_low = str(telem.state or "Idle").strip().lower()
            telem_regressed = (
                prev_telem.has_p_field
                and telem.has_p_field
                and (
                    (telem.played_lines + 5 < prev_telem.played_lines)
                    or (telem.elapsed_sec + 5.0 < prev_telem.elapsed_sec)
                    or (
                        telem.played_lines <= 20
                        and (telem.file_pct + 2.0 < prev_telem.file_pct)
                    )
                )
            )

            if state_low in ("idle", "sleep", "tool", "disconnected"):
                self._reverify_on_next_run = True

            if tracker.sd_filename:
                prev_sd = self._live_sd_filename
                self._live_sd_from_tracker = True
                self._live_sd_filename = tracker.sd_filename
                if tracker.sd_path:
                    self._live_sd_path = tracker.sd_path
                if prev_sd and self._norm_key(prev_sd) != self._norm_key(tracker.sd_filename):
                    self._live_sd_size_bytes = tracker.sd_size_bytes
                    self._clear_auto_sd_session_locked()
                    self._clear_scheduled_pauses_locked(clear_triggered=True)
                elif self._live_sd_size_bytes is None and tracker.sd_size_bytes is not None:
                    self._live_sd_size_bytes = int(tracker.sd_size_bytes)
            elif self._live_sd_from_tracker:
                self._live_sd_filename = None
                self._live_sd_path = None
                self._live_sd_size_bytes = None
                self._live_est_sec = None
                self._live_sd_from_tracker = False
                self._force_completed_idle_verify = False
                self._clear_auto_sd_session_locked()
                self._clear_scheduled_pauses_locked(clear_triggered=True)
            elif self._live_sd_filename is not None and not telem.has_p_field and state_low in ("idle", "sleep"):
                self._live_sd_filename = None
                self._live_sd_path = None
                self._live_sd_size_bytes = None
                self._live_est_sec = None
                self._force_completed_idle_verify = False
                self._clear_auto_sd_session_locked()
                self._clear_scheduled_pauses_locked(clear_triggered=True)

            if state_low in ("idle", "sleep"):
                if self._auto_sd_rejected:
                    self._auto_sd_rejected = {
                        pair for pair in self._auto_sd_rejected if pair[1] == "idle"
                    }
                if self._deferred_idle_or_tool_verify:
                    self._deferred_idle_or_tool_verify = False
                    self._force_completed_idle_verify = True
                    self._last_machine_sync_trigger_walltime = time.time()
                    self._invalidate_sd_verify_locked(clear_all_rejections=True)
            elif state_low == "tool":
                if self._deferred_idle_or_tool_verify:
                    self._deferred_idle_or_tool_verify = False
                    self._live_sd_size_bytes = None
                    tracker.sd_size_bytes = None
                    self.tcp_client.tracker.sd_size_bytes = None
                    self._invalidate_sd_verify_locked(clear_all_rejections=False)
                    self._auto_sd_rejected = {
                        pair for pair in self._auto_sd_rejected if pair[1] not in ("tool", "active")
                    }
                elif prev_state_low != "tool":
                    self._live_sd_size_bytes = None
                    tracker.sd_size_bytes = None
                    self.tcp_client.tracker.sd_size_bytes = None
                    self._auto_sd_rejected = {
                        pair for pair in self._auto_sd_rejected if pair[1] not in ("tool", "active")
                    }
                    if self._verified_job_state is None:
                        self._sd_verify_epoch += 1
            elif state_low == "run" and self._reverify_on_next_run:
                self._reverify_on_next_run = False
                self._deferred_idle_or_tool_verify = False
                self._force_completed_idle_verify = False
                if prev_state_low != "run":
                    self._live_sd_size_bytes = None
                    tracker.sd_size_bytes = None
                    self.tcp_client.tracker.sd_size_bytes = None
                    self._invalidate_sd_verify_locked(clear_all_rejections=True)

            if telem_regressed:
                self._clear_auto_sd_session_locked()
                self._clear_scheduled_pauses_locked(clear_triggered=True)
                if self._live_sd_filename:
                    self._promote_staged_bridge_jobs_locked(self._norm_key(self._live_sd_filename))

            clamped_elap = self._resolve_monotonic_elapsed_locked(
                conn_mode="live",
                raw_state=telem.state,
                sd_filename=self._live_sd_filename,
                raw_elapsed_sec=telem.elapsed_sec,
                file_pct=telem.file_pct,
                played_lines=telem.played_lines,
            )
            telem.elapsed_sec = clamped_elap
            self._live_telem = telem
            self._update_live_mismatch_streaks_locked(telem)
            should_send_scheduled_suspend = self._check_live_scheduled_pause_locked(
                telem,
                prev_state_low,
                now,
            )

            if self._staged_bridge_jobs and not self._has_ongoing_active_job_locked():
                self._promote_staged_bridge_jobs_locked()

            if (
                telem.model_id is not None
                and self._persistence_path is not None
                and self._persisted_desired_connected
                and self._saved_model_id != telem.model_id
            ):
                self._saved_model_id = int(telem.model_id)
                persist_snapshot = self._build_persistence_payload_locked()
            self._refresh_poll_cadence_locked(now, tracker=tracker)
            _, auto_dl_spec = self._reconcile_live_job_locked(now)
        if should_send_scheduled_suspend:
            try:
                sent_sp = self.tcp_client.send_realtime_control("suspend")
                if not sent_sp:
                    logger.warning("Scheduled pause triggered, but TCP :2222 suspend send returned False")
            except Exception as exc:
                logger.warning("Failed to send scheduled pause suspend command: %s", exc)
        if should_request_diag:
            try:
                self.tcp_client.request_diagnose()
            except Exception:
                pass
        if persist_snapshot is not None:
            self._write_persistence_snapshot(persist_snapshot)
        if auto_dl_spec is not None:
            self._spawn_auto_sd_task(auto_dl_spec)
        self._notify_listeners()

    def _on_live_progress(self, prog: ProgressReply, tracker: PoliteCoexistenceTracker) -> None:
        auto_dl_spec: Optional[_AutoSdTaskSpec] = None
        now = time.monotonic()
        with self._lock:
            self._sync_tracker_external_sd_activity_locked(tracker)
            if prog.playing and prog.filename:
                raw_fn = str(prog.filename).replace("\x01", " ").strip()
                clean_fn = os.path.basename(raw_fn.replace("\\", "/")) or raw_fn
                sd_path_val = prog.sd_path or (raw_fn if raw_fn.startswith("/sd/") else tracker.sd_path)
                prev_sd = self._live_sd_filename
                same_job = bool(prev_sd and self._norm_key(prev_sd) == self._norm_key(clean_fn))
                is_open_or_restart = bool(
                    getattr(prog, "restarted_or_opened", False) or prog.pct is None
                )
                if not same_job or is_open_or_restart:
                    self._clear_auto_sd_session_locked()
                    self._clear_scheduled_pauses_locked(clear_triggered=True)

                self._live_sd_filename = clean_fn
                if sd_path_val:
                    self._live_sd_path = sd_path_val
                elif not same_job:
                    self._live_sd_path = None

                if prog.size_bytes is not None:
                    if self._live_sd_size_bytes is not None and self._live_sd_size_bytes != int(prog.size_bytes):
                        self._clear_auto_sd_session_locked()
                    self._live_sd_size_bytes = int(prog.size_bytes)
                    tracker.sd_size_bytes = int(prog.size_bytes)
                    if (
                        self.tcp_client.tracker.sd_filename
                        and self._norm_key(self.tcp_client.tracker.sd_filename) == self._norm_key(clean_fn)
                    ):
                        self.tcp_client.tracker.sd_size_bytes = int(prog.size_bytes)
                elif tracker.sd_size_bytes is not None and (
                    not tracker.sd_filename or self._norm_key(tracker.sd_filename) == self._norm_key(clean_fn)
                ):
                    self._live_sd_size_bytes = int(tracker.sd_size_bytes)
                elif not same_job or is_open_or_restart:
                    self._live_sd_size_bytes = None

                self._live_est_sec = prog.est_sec
                match_key = self._norm_key(clean_fn)

                # On passive start/restart notifications (`is_open_or_restart`), promote any staged bridge update
                if is_open_or_restart and match_key in self._staged_bridge_jobs:
                    self._promote_staged_bridge_jobs_locked(match_key)

                if prev_sd and not same_job:
                    self._reset_monotonic_elapsed_locked(
                        prog.elapsed_sec or 0.0,
                        mode="live",
                        job_key=match_key,
                        prev_state=self._live_telem.state,
                    )
                elif prog.elapsed_sec is not None and self._live_telem.elapsed_sec <= 0.0:
                    self._live_telem.elapsed_sec = self._resolve_monotonic_elapsed_locked(
                        conn_mode="live",
                        raw_state=self._live_telem.state,
                        sd_filename=self._live_sd_filename,
                        raw_elapsed_sec=prog.elapsed_sec,
                        file_pct=prog.pct if prog.pct is not None else self._live_telem.file_pct,
                        played_lines=self._live_telem.played_lines,
                    )

                _, auto_dl_spec = self._reconcile_live_job_locked(now)
            elif not prog.playing:
                if self._live_sd_filename is not None:
                    self._live_sd_filename = None
                    self._live_sd_path = None
                    self._live_sd_size_bytes = None
                    self._live_sd_from_tracker = False
                    self._live_est_sec = None
                    self._clear_auto_sd_session_locked()
                    self._clear_scheduled_pauses_locked(clear_triggered=True)
                if self._staged_bridge_jobs and not self._has_ongoing_active_job_locked():
                    self._promote_staged_bridge_jobs_locked()
        if auto_dl_spec is not None:
            self._spawn_auto_sd_task(auto_dl_spec)
        self._notify_listeners()

    def _on_live_connection_change(self, connected: bool, error: Optional[str]) -> None:
        _ = error
        persist_snapshot: Optional[Dict[str, Any]] = None
        now = time.monotonic()
        with self._lock:
            self._live_light_diagnose_requested = False
            if not connected:
                self._live_light_on = None
                self._triggered_scheduled_pause = None
            if connected and self._live_mode:
                self._reverify_on_next_run = True
                self._last_tracker_ext_sd_seq = int(
                    getattr(self.tcp_client.tracker, "external_sd_activity_seq", 0)
                )
                self._last_machine_sync_trigger_walltime = time.time()
                self._invalidate_sd_verify_locked(clear_all_rejections=True)
                host = self.tcp_client.host
                port = self.tcp_client.port or 2222
                same_endpoint = host == self._saved_host and port == self._saved_port
                if not same_endpoint:
                    self._saved_device_name = ""
                    self._saved_device_version = ""
                    self._saved_model_id = None
                self._saved_host = host
                self._saved_port = port
                self._enrich_saved_device_from_discovery_locked(host, port)
                if self._persistence_path is not None and self.tcp_client.auto_reconnect:
                    self._persisted_desired_connected = True
                    persist_snapshot = self._build_persistence_payload_locked()
            self._refresh_poll_cadence_locked(now)
        if persist_snapshot is not None:
            self._write_persistence_snapshot(persist_snapshot)
        self._notify_listeners()

    # ------------------------------------------------------------------
    # Interactive Demo Simulator
    # ------------------------------------------------------------------
    def _reset_demo_progress_locked(self, timeline: JobTimeline) -> None:
        self._demo_t_base = 0.0
        self._demo_elapsed_sec = 0.0
        self._demo_completed_swaps = set()
        self._demo_pending_swap_seg = None
        self._demo_target_tool = None
        self._clear_scheduled_pauses_locked(clear_triggered=True)
        first_seg = timeline.segments[0] if timeline.segments else None
        self._demo_active_tool = (
            first_seg.tool_number
            if (first_seg is not None and first_seg.tool_number is not None)
            else 1
        )
        start_ln = 1
        if first_seg is not None and first_seg.tool_change_line and not first_seg.requires_tool_change:
            start_ln = min(timeline.total_lines, first_seg.tool_change_line + 1)
        self._demo_line = max(1, start_ln) if timeline.total_lines > 0 else 0
        self._demo_state = "Run" if timeline.total_lines > 0 else "Idle"
        self._demo_last_tick_mono = time.monotonic()
        self._reset_monotonic_elapsed_locked(
            0.0,
            mode="demo" if self._demo_active else self._monotonic_mode,
            job_key=self._active_job_key,
            prev_state=self._demo_state,
        )

    def start_demo(self, speed_mult: Optional[float] = None) -> None:
        if self._live_mode:
            self.disconnect(persist=False)
        with self._lock:
            if self._staged_bridge_jobs and not self._has_ongoing_active_job_locked():
                self._promote_staged_bridge_jobs_locked()
            entry = self._get_active_entry_locked()
            if entry is None:
                demo_key = self._norm_key("coincam_demo_medallion_40mm.nc")
                if demo_key in self._jobs:
                    self._active_job_key = demo_key
                    entry = self._jobs[demo_key]
                else:
                    demo_fname, demo_nc = _build_builtin_demo_nc()
                    self.register_gcode(demo_fname, demo_nc, source="builtin", select=True, persist=False)
                    entry = self._get_active_entry_locked()
            assert entry is not None
            self._demo_active = True
            self._demo_paused = False
            if speed_mult is not None and float(speed_mult) > 0:
                self._demo_speed_mult = max(0.1, min(200.0, float(speed_mult)))
            self._reset_demo_progress_locked(entry.timeline)
        self._notify_listeners()

    def stop_demo(self) -> None:
        with self._lock:
            self._demo_active = False
            self._demo_paused = False
            self._demo_state = "Idle"
            self._demo_t_base = 0.0
            self._demo_line = 0
            self._demo_elapsed_sec = 0.0
            self._demo_target_tool = None
            self._demo_pending_swap_seg = None
            self._demo_completed_swaps.clear()
            self._clear_scheduled_pauses_locked(clear_triggered=True)
            active_now = self._get_active_entry_locked()
            if active_now is not None and active_now.source == "builtin":
                self._active_job_key = None
            if self._staged_bridge_jobs:
                self._promote_staged_bridge_jobs_locked()
            self._reset_monotonic_elapsed_locked(0.0, mode="disconnected", job_key=None, prev_state="Idle")
        self._notify_listeners()

    def demo_pause(self, paused: Optional[bool] = None, state_label: str = "Pause") -> None:
        with self._lock:
            if not self._demo_active:
                return
            self._advance_demo_locked(time.monotonic())
            if self._demo_state == "Tool":
                return
            next_paused = (not self._demo_paused) if paused is None else bool(paused)
            self._demo_paused = next_paused
            if next_paused and self._demo_state in ("Run", "Pause", "Hold"):
                self._demo_state = state_label
            elif not next_paused and self._demo_state in ("Pause", "Hold"):
                self._demo_state = "Run"
                self._triggered_scheduled_pause = None
            self._demo_last_tick_mono = time.monotonic()
        self._notify_listeners()

    _FEED_OVERRIDE_ACTIONS = frozenset({"feed_up", "feed_down", "feed_reset", "feed_set"})
    _SPINDLE_OVERRIDE_ACTIONS = frozenset(
        {
            "spindle_up",
            "spindle_down",
            "spindle_reset",
            "spindle_set",
            "speed_up",
            "speed_down",
            "speed_reset",
            "speed_set",
        }
    )

    def _can_manual_jog_locked(self, now_mono: Optional[float] = None) -> bool:
        """
        Return True when manual jog / goto commands are safe to execute:
        - Demo mode: Idle, Hold, Pause, or Paused.
        - Live TCP :2222 mode: Connected, spindle stopped (`rpm < 10`), and either:
          * In Hold / Pause state (allows moving the tool out of the way to access
            the workpiece during a paused job; Makera Z1 `resume` restores XYZ), OR
          * No active SD job running AND in Idle / Check / Jog (or briefly in Run
            immediately following our own manual jog command so rapid taps and
            continuous joystick pulses do not self-lockout).
        """
        if self._demo_active:
            return self._demo_state.strip().lower() in ("idle", "hold", "pause") or bool(self._demo_paused)
        if not (self._live_mode and self.tcp_client.connected):
            return False
        state_low = str(getattr(self._live_telem, "state", "") or "").strip().lower()
        spindle_running = float(getattr(self._live_telem, "rpm", 0.0) or 0.0) >= 10.0
        if spindle_running:
            return False
        if state_low in ("hold", "pause"):
            return True
        has_active_job = (
            bool(self._live_sd_filename)
            or bool(getattr(self._live_telem, "has_p_field", False))
            or int(getattr(self._live_telem, "played_lines", 0) or 0) > 0
            or float(getattr(self._live_telem, "file_pct", 0.0) or 0.0) > 0.0
        )
        if has_active_job:
            return False
        if state_low in ("idle", "check", "jog"):
            return True
        if state_low == "run":
            now = time.monotonic() if now_mono is None else now_mono
            return (now - self._last_manual_jog_mono) <= 10.0
        return False

    def machine_action(
        self,
        action: str,
        value: Optional[int] = None,
        *,
        dx: Optional[float] = None,
        dy: Optional[float] = None,
        dz: Optional[float] = None,
        x: Optional[float] = None,
        y: Optional[float] = None,
        z: Optional[float] = None,
        feed: Optional[float] = None,
        target: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Execute remote CNC hold/resume or real-time feed/spindle override command:
        - Demo mode:
          * 'hold' pauses demo (State='Hold'), 'resume' resumes demo or tool-change wait.
          * 'feed_up' / 'feed_down' / 'feed_reset' / 'feed_set' update demo feed override (10..300%).
          * 'spindle_up' / 'spindle_down' / 'spindle_reset' / 'spindle_set' (and 'speed_*' aliases)
            update demo spindle override (10..300%).
        - Live TCP :2222 mode:
          * 'hold' / 'resume' sends 0xA1 '!' or '~'.
          * feed/spindle overrides send 0xA2 'M220 S<pct>' / 'M223 S<pct>' (no trailing newline),
            optimistically update live telemetry, and wake listeners/poller.
        - Disconnected: raises RuntimeError (mapped to HTTP 409).
        """
        act = str(action or "").strip().lower()
        is_feed_ov = act in self._FEED_OVERRIDE_ACTIONS
        is_spindle_ov = act in self._SPINDLE_OVERRIDE_ACTIONS
        is_motion = act in ("jog", "goto", "quick_move")
        is_tc_confirm = act in ("confirm_tool_change", "tool_change_confirm")
        is_light = act in ("light_on", "light_off", "light_toggle")
        is_sched_pause = act in ("toggle_pause_after_current", "clear_scheduled_pauses")
        if (
            act not in ("hold", "suspend", "resume", "abort", "unlock")
            and not is_feed_ov
            and not is_spindle_ov
            and not is_motion
            and not is_tc_confirm
            and not is_light
            and not is_sched_pause
        ):
            raise ValueError(
                f"Unsupported machine action '{action}'. Expected 'hold', 'suspend', 'resume', 'abort', "
                "'unlock', 'confirm_tool_change', 'light_on', 'light_off', 'light_toggle', "
                "'toggle_pause_after_current', 'clear_scheduled_pauses', "
                "'jog', 'goto', 'quick_move', or feed/spindle override action."
            )

        if is_sched_pause:
            return self.set_scheduled_pause(action=act)

        if act in ("feed_set", "spindle_set", "speed_set") and (value is None or isinstance(value, bool)):
            raise ValueError(f"Machine action '{act}' requires an integer 'value' (10..300).")

        def _compute_target(current_raw: Any) -> int:
            try:
                cur_f = float(current_raw) if current_raw is not None else 100.0
            except (TypeError, ValueError):
                cur_f = 100.0
            cur_int = int(round(cur_f)) if cur_f > 0 else 100
            if act in ("feed_up", "spindle_up", "speed_up"):
                return clamp_override_pct(cur_int + OVERRIDE_STEP_PCT)
            if act in ("feed_down", "spindle_down", "speed_down"):
                return clamp_override_pct(cur_int - OVERRIDE_STEP_PCT)
            if act in ("feed_reset", "spindle_reset", "speed_reset"):
                return 100
            return clamp_override_pct(int(value))  # type: ignore[arg-type]

        with self._lock:
            if self._demo_active:
                if act in ("hold", "suspend"):
                    self.demo_pause(paused=True, state_label="Hold")
                    return {"ok": True, "action": act, "mode": "demo"}
                if act == "resume":
                    if self._demo_state.lower() == "tool":
                        self.demo_resume_tool_change()
                    else:
                        self.demo_pause(paused=False)
                    return {"ok": True, "action": act, "mode": "demo"}
                if act == "abort":
                    self.stop_demo()
                    return {"ok": True, "action": act, "mode": "demo"}
                if act == "unlock":
                    if self._demo_state.strip().lower() in ("alarm", "hold", "pause"):
                        self._demo_state = "Idle"
                        self._demo_paused = True
                    return {"ok": True, "action": act, "mode": "demo"}
                if is_tc_confirm:
                    if self._demo_state.strip().lower() != "tool":
                        raise RuntimeError(
                            f"Machine is not waiting for a tool change (current state: '{self._demo_state}')"
                        )
                    self.demo_resume_tool_change()
                    return {"ok": True, "action": "confirm_tool_change", "mode": "demo"}
                if is_light:
                    if act == "light_on":
                        self._demo_light_on = True
                    elif act == "light_off":
                        self._demo_light_on = False
                    else:
                        self._demo_light_on = not bool(self._demo_light_on)
                    self._notify_listeners()
                    self._notify_evt.set()
                    return {"ok": True, "action": act, "light_on": self._demo_light_on, "mode": "demo"}
                if act in ("jog", "goto", "quick_move"):
                    if self._demo_state.strip().lower() not in ("idle", "hold", "pause") and not self._demo_paused:
                        raise RuntimeError("Jog / Goto / Quick Move is only allowed while CNC is Idle or Hold/Paused")
                    from .protocol import (
                        build_goto_frames,
                        build_jog_frames,
                        build_quick_move_frame,
                        normalize_quick_move_target,
                    )
                    if act == "jog":
                        build_jog_frames(dx=dx, dy=dy, dz=dz, feed=float(feed or 600.0))
                        return {"ok": True, "action": act, "mode": "demo"}
                    if act == "goto":
                        build_goto_frames(x=x, y=y, z=z, feed=float(feed or 1000.0))
                        return {"ok": True, "action": act, "mode": "demo"}
                    canon_target, gcode = normalize_quick_move_target(target)
                    build_quick_move_frame(canon_target)
                    return {
                        "ok": True,
                        "action": "quick_move",
                        "target": canon_target,
                        "gcode": gcode,
                        "mode": "demo",
                    }
                if is_feed_ov:
                    target_pct = _compute_target(self._demo_feed_override_pct)
                    self.demo_set_override(target_pct)
                    return {"ok": True, "action": act, "mode": "demo", "value": target_pct}
                target_pct = _compute_target(self._demo_spindle_override_pct)
                self.demo_set_spindle_override(target_pct)
                return {"ok": True, "action": act, "mode": "demo", "value": target_pct}

            if self._live_mode and self.tcp_client.connected:
                if is_tc_confirm:
                    cur_st = str(getattr(self._live_telem, "state", "") or "").strip()
                    if cur_st.lower() != "tool":
                        raise RuntimeError(
                            f"Machine is not waiting for a tool change (current state: '{cur_st or 'Idle'}')"
                        )
                    sent = self.tcp_client.send_realtime_control("confirm_tool_change")
                    if not sent:
                        raise RuntimeError("Makera Z1 TCP :2222 socket is not connected")
                    self._trigger_action_poll_burst_locked()
                    self._notify_listeners()
                    self._notify_evt.set()
                    return {"ok": True, "action": "confirm_tool_change", "mode": "live"}
                if is_light:
                    if act == "light_on":
                        target_light = True
                    elif act == "light_off":
                        target_light = False
                    else:
                        # Makera Z1 defaults to lights ON at boot; if state is unknown, toggle OFF first
                        cur_light = self._live_light_on if self._live_light_on is not None else True
                        target_light = not bool(cur_light)
                    applied_light = self.tcp_client.set_light(target_light)
                    self._live_light_on = bool(applied_light)
                    self._live_light_diagnose_requested = True
                    try:
                        self.tcp_client.request_diagnose()
                    except Exception:
                        pass
                    self._trigger_action_poll_burst_locked()
                    self._notify_listeners()
                    self._notify_evt.set()
                    return {"ok": True, "action": act, "light_on": self._live_light_on, "mode": "live"}
                if act in ("hold", "suspend", "resume", "abort", "unlock"):
                    cur_st_low = str(getattr(self._live_telem, "state", "") or "").strip().lower()
                    sent = self.tcp_client.send_realtime_control(act)
                    if not sent:
                        raise RuntimeError("Makera Z1 TCP :2222 socket is not connected")
                    if act == "resume" and cur_st_low == "hold":
                        # GRBL feed-hold (`!`) reports `<Hold|...>` and clears on `~` (0xA1)
                        self.tcp_client._send_packet(FRAME_CYCLE_RESUME)
                    if act in ("resume", "unlock"):
                        self._triggered_scheduled_pause = None
                    elif act == "abort":
                        self._clear_scheduled_pauses_locked(clear_triggered=True)
                    self._trigger_action_poll_burst_locked()
                    self._notify_listeners()
                    self._notify_evt.set()
                    return {"ok": True, "action": act, "mode": "live"}
                if act in ("jog", "goto", "quick_move"):
                    now_jog = time.monotonic()
                    if not self._can_manual_jog_locked(now_jog):
                        raise RuntimeError(
                            f"Jog / Goto / Quick Move blocked while CNC state is '{self._live_telem.state}' "
                            "(must be Idle or Hold/Pause with spindle stopped)"
                        )
                    self._last_manual_jog_mono = now_jog
                    extra_res: Dict[str, Any] = {}
                    if act == "jog":
                        self.tcp_client.send_jog(
                            dx=dx, dy=dy, dz=dz, feed=float(feed if feed is not None else 1500.0)
                        )
                    elif act == "goto":
                        self.tcp_client.send_goto(
                            x=x, y=y, z=z, feed=float(feed if feed is not None else 1500.0)
                        )
                    else:
                        from .protocol import normalize_quick_move_target

                        canon_target, _ = normalize_quick_move_target(target)
                        gcode = self.tcp_client.send_quick_move(canon_target)
                        extra_res = {"target": canon_target, "gcode": gcode}
                    self._trigger_action_poll_burst_locked()
                    self._notify_listeners()
                    self._notify_evt.set()
                    return {"ok": True, "action": act, "mode": "live", **extra_res}
                if is_feed_ov:
                    target_pct = _compute_target(getattr(self._live_telem, "feed_override_pct", 100.0))
                    applied = self.tcp_client.set_feed_override(target_pct)
                    applied_pct = (
                        int(applied)
                        if isinstance(applied, (int, float)) and not isinstance(applied, bool)
                        else target_pct
                    )
                    self._live_telem.feed_override_pct = float(applied_pct)
                else:
                    target_pct = _compute_target(getattr(self._live_telem, "spindle_override_pct", 100.0))
                    applied = self.tcp_client.set_spindle_override(target_pct)
                    applied_pct = (
                        int(applied)
                        if isinstance(applied, (int, float)) and not isinstance(applied, bool)
                        else target_pct
                    )
                    self._live_telem.spindle_override_pct = float(applied_pct)
                self._trigger_action_poll_burst_locked()
                self._notify_listeners()
                self._notify_evt.set()
                return {"ok": True, "action": act, "mode": "live", "value": applied_pct}

        raise RuntimeError("Makera Z1 is disconnected (connect on TCP :2222 or start Demo mode first)")

    def get_z1_api_status(self) -> Dict[str, Any]:
        """Compact machine status contract for local CoinCAM integration (`GET /api/z1/status`)."""
        with self._lock:
            is_conn = bool(self._live_mode and self.tcp_client.connected)
            if not is_conn:
                return {
                    "connected": False,
                    "state": "Disconnected",
                    "tool_waiting": False,
                    "auto_blow": False,
                    "current_file": None,
                }
            lt = self._live_telem
            state_str = str(getattr(lt, "state", "") or "Idle").strip() or "Idle"
            tool_waiting = state_str.lower() == "tool"
            auto_blow = bool(getattr(lt, "blowing_mode", False))
            sd_path = getattr(self.tcp_client.tracker, "sd_path", None)
            sd_name = self._live_sd_filename or getattr(self.tcp_client.tracker, "sd_filename", None)
            current_file: Optional[str] = None
            if sd_path:
                current_file = str(sd_path)
            elif sd_name:
                current_file = f"/sd/gcodes/{sd_name}"
            return {
                "connected": True,
                "state": state_str,
                "tool_waiting": tool_waiting,
                "auto_blow": auto_blow,
                "current_file": current_file,
            }

    @property
    def soft_limits(self) -> Z1TravelLimits:
        with self._lock:
            return self._soft_limits

    def set_soft_limits(self, limits: Z1TravelLimits, *, enabled: Optional[bool] = None) -> None:
        if not isinstance(limits, Z1TravelLimits):
            raise TypeError("limits must be a Z1TravelLimits instance")
        with self._lock:
            self._soft_limits = limits
            if enabled is not None:
                self._enable_soft_limit_check = bool(enabled)

    @staticmethod
    def _normalize_job_bbox(bbox: Optional[Dict[str, Any]]) -> Optional[Dict[str, Optional[float]]]:
        if bbox is None:
            return None
        if isinstance(bbox, str):
            raw_str = bbox.strip()
            if not raw_str:
                return None
            try:
                bbox = json.loads(raw_str)
            except Exception as exc:
                raise ValueError(f"Invalid JSON in 'bbox': {exc}") from exc
        if not isinstance(bbox, dict):
            raise ValueError("Field 'bbox' must be a JSON object with xmin/xmax/ymin/ymax/zmin/zmax")

        parsed: Dict[str, Optional[float]] = {
            "xmin": None,
            "xmax": None,
            "ymin": None,
            "ymax": None,
            "zmin": None,
            "zmax": None,
        }
        for key in parsed:
            if key in bbox and bbox[key] is not None and str(bbox[key]).strip() != "":
                val = bbox[key]
                if isinstance(val, bool):
                    raise ValueError(f"Invalid boolean for bbox.{key}")
                try:
                    fval = float(val)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Invalid float for bbox.{key}: {val!r}") from exc
                if not math.isfinite(fval):
                    raise ValueError(f"Non-finite float for bbox.{key}")
                parsed[key] = fval

        for axis, lo_k, hi_k in (("X", "xmin", "xmax"), ("Y", "ymin", "ymax"), ("Z", "zmin", "zmax")):
            lo_v, hi_v = parsed[lo_k], parsed[hi_k]
            if lo_v is not None and hi_v is not None and lo_v > hi_v:
                raise ValueError(f"Invalid bbox for {axis}: {lo_k} ({lo_v}) > {hi_k} ({hi_v})")
        return parsed

    def _validate_z1_job_args(
        self,
        *,
        filename: str,
        content: bytes | str,
        xmin: float,
        ymin: float,
        z_probe_offset_x: float,
        z_probe_offset_y: float,
        auto_blow_power: Optional[int],
        bbox: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str, bytes, Optional[int], Optional[Dict[str, Optional[float]]]]:
        raw_base = os.path.basename(str(filename or "").replace("\\", "/")).strip()
        clean_name, remote_path = normalize_sd_gcode_path(raw_base, default_dir="/sd/gcodes")
        raw_bytes = (
            bytes(content) if isinstance(content, (bytes, bytearray, memoryview)) else str(content).encode("utf-8")
        )
        if not raw_bytes:
            raise ValueError("Uploaded .nc file is empty")

        for label, val in (
            ("xmin", xmin),
            ("ymin", ymin),
            ("z_probe_offset_x", z_probe_offset_x),
            ("z_probe_offset_y", z_probe_offset_y),
        ):
            fval = float(val)
            if not math.isfinite(fval):
                raise ValueError(f"Invalid non-finite float for '{label}'")

        pwr_int: Optional[int] = None
        if auto_blow_power is not None:
            if isinstance(auto_blow_power, bool):
                raise ValueError("auto_blow_power must be an integer 0..100")
            pwr_int = int(auto_blow_power)
            if pwr_int < 0 or pwr_int > 100:
                raise ValueError(f"auto_blow_power must be between 0 and 100 (got {pwr_int})")

        norm_bbox = self._normalize_job_bbox(bbox)
        return clean_name, remote_path, raw_bytes, pwr_int, norm_bbox

    def _validate_z1_job_soft_limits(
        self,
        *,
        raw_bytes: bytes,
        auto_z_probe: bool,
        xmin: float = 0.0,
        ymin: float = 0.0,
        z_probe_offset_x: float = 0.0,
        z_probe_offset_y: float = 0.0,
        bbox: Optional[Dict[str, Optional[float]]] = None,
    ) -> None:
        """
        Pre-flight 3D soft-limit / travel-envelope validation before starting a Z1 job.
        Projects work-coordinate G-code bounds (or explicit `bbox`) into machine coordinates
        using live telemetry `wcs_offset = MPos - WPos` and validates against `self._soft_limits`.
        Also validates `G53` machine-coordinate moves and (when `auto_z_probe=True`) the XY probe
        target, and checks `G90`/`G54` modal safety.
        """
        with self._lock:
            if not self._enable_soft_limit_check:
                return
            limits = self._soft_limits
            lt = self._live_telem
            mpos = list(getattr(lt, "mpos", []) or [])
            wpos = list(getattr(lt, "wpos", []) or [])
            has_mpos = bool(getattr(lt, "has_mpos", False))
            has_wpos = bool(getattr(lt, "has_wpos", False))
            has_raw = bool(getattr(lt, "raw", ""))

        if len(mpos) < 3 or len(wpos) < 3:
            return
        if not all(math.isfinite(float(v)) for v in (*mpos[:3], *wpos[:3])):
            return

        # Skip only when live telemetry has never reported MPos/WPos yet.
        has_live_coords = (has_mpos and has_wpos) or has_raw or any(
            abs(float(v)) > 1e-9 for v in (*mpos[:3], *wpos[:3])
        )
        if not has_live_coords:
            return

        wcs_off = (
            float(mpos[0]) - float(wpos[0]),
            float(mpos[1]) - float(wpos[1]),
            float(mpos[2]) - float(wpos[2]),
        )

        preflight: GcodePreflightBounds = compute_gcode_preflight_bounds(
            raw_bytes,
            initial_wpos=(float(wpos[0]), float(wpos[1]), float(wpos[2])),
        )

        non_g54_wcs = [c for c in preflight.wcs_codes if c != "G54"]
        if non_g54_wcs:
            logger.warning(
                "Pre-flight soft-limit check: G-code references non-G54 WCS (%s); "
                "live MPos-WPos offset reflects the currently active WCS.",
                ", ".join(non_g54_wcs),
            )
        if preflight.ends_in_g91:
            logger.warning(
                "Pre-flight soft-limit check: G-code leaves controller in incremental G91 mode without restoring G90."
            )

        work_bounds = preflight.work_bbox_dict()
        if bbox is not None:
            for k, v in bbox.items():
                if v is not None:
                    work_bounds[k] = float(v)

        violations: List[Dict[str, object]] = []
        details: List[str] = []
        eps = SOFT_LIMIT_EPS_MM

        axis_specs = (
            ("X", 0, "xmin", "xmax", limits.x_min, limits.x_max),
            ("Y", 1, "ymin", "ymax", limits.y_min, limits.y_max),
            ("Z", 2, "zmin", "zmax", limits.z_min, limits.z_max),
        )
        for axis, idx, lo_k, hi_k, lim_min, lim_max in axis_specs:
            g_lo = work_bounds.get(lo_k)
            g_hi = work_bounds.get(hi_k)
            if g_lo is None and g_hi is None:
                continue
            if g_lo is None:
                g_lo = g_hi
            if g_hi is None:
                g_hi = g_lo
            assert g_lo is not None and g_hi is not None
            m_lo = wcs_off[idx] + float(g_lo)
            m_hi = wcs_off[idx] + float(g_hi)
            over_low = max(0.0, lim_min - m_lo) if m_lo < (lim_min - eps) else 0.0
            over_high = max(0.0, m_hi - lim_max) if m_hi > (lim_max + eps) else 0.0
            if over_low > 0.0 or over_high > 0.0:
                violations.append(
                    {
                        "axis": axis,
                        "gcode_min": round(float(g_lo), 4),
                        "gcode_max": round(float(g_hi), 4),
                        "wcs_offset": round(wcs_off[idx], 4),
                        "machine_min": round(m_lo, 4),
                        "machine_max": round(m_hi, 4),
                        "limit_min": round(lim_min, 4),
                        "limit_max": round(lim_max, 4),
                        "exceeded_low_mm": round(over_low, 4),
                        "exceeded_high_mm": round(over_high, 4),
                    }
                )
                over_parts = []
                if over_low > 0.0:
                    over_parts.append(f"-{over_low:.3f} mm below min")
                if over_high > 0.0:
                    over_parts.append(f"+{over_high:.3f} mm above max")
                details.append(
                    f"{axis} projected machine range [{m_lo:.3f}, {m_hi:.3f}] mm "
                    f"exceeds travel limits [{lim_min:.3f}, {lim_max:.3f}] mm ({', '.join(over_parts)})"
                )

        # Also validate any direct G53 machine-coordinate moves in the file.
        for axis, g53_lo, g53_hi, lim_min, lim_max in (
            ("X", preflight.g53_xmin, preflight.g53_xmax, limits.x_min, limits.x_max),
            ("Y", preflight.g53_ymin, preflight.g53_ymax, limits.y_min, limits.y_max),
            ("Z", preflight.g53_zmin, preflight.g53_zmax, limits.z_min, limits.z_max),
        ):
            if g53_lo is None and g53_hi is None:
                continue
            m_lo = float(g53_lo if g53_lo is not None else g53_hi)
            m_hi = float(g53_hi if g53_hi is not None else g53_lo)
            over_low = max(0.0, lim_min - m_lo) if m_lo < (lim_min - eps) else 0.0
            over_high = max(0.0, m_hi - lim_max) if m_hi > (lim_max + eps) else 0.0
            if over_low > 0.0 or over_high > 0.0:
                violations.append(
                    {
                        "axis": f"{axis} (G53)",
                        "machine_min": round(m_lo, 4),
                        "machine_max": round(m_hi, 4),
                        "limit_min": round(lim_min, 4),
                        "limit_max": round(lim_max, 4),
                        "exceeded_low_mm": round(over_low, 4),
                        "exceeded_high_mm": round(over_high, 4),
                    }
                )
                details.append(
                    f"{axis} (G53) machine move [{m_lo:.3f}, {m_hi:.3f}] mm "
                    f"exceeds travel limits [{lim_min:.3f}, {lim_max:.3f}] mm"
                )

        # When auto_z_probe=True, also check the XY probe point (xmin + ox, ymin + oy).
        if auto_z_probe:
            probe_x = float(xmin) + float(z_probe_offset_x)
            probe_y = float(ymin) + float(z_probe_offset_y)
            for axis, idx, p_work, lim_min, lim_max in (
                ("X", 0, probe_x, limits.x_min, limits.x_max),
                ("Y", 1, probe_y, limits.y_min, limits.y_max),
            ):
                p_mach = wcs_off[idx] + p_work
                over_low = max(0.0, lim_min - p_mach) if p_mach < (lim_min - eps) else 0.0
                over_high = max(0.0, p_mach - lim_max) if p_mach > (lim_max + eps) else 0.0
                if over_low > 0.0 or over_high > 0.0:
                    violations.append(
                        {
                            "axis": f"{axis} (probe)",
                            "work_pos": round(p_work, 4),
                            "wcs_offset": round(wcs_off[idx], 4),
                            "machine_min": round(p_mach, 4),
                            "machine_max": round(p_mach, 4),
                            "limit_min": round(lim_min, 4),
                            "limit_max": round(lim_max, 4),
                            "exceeded_low_mm": round(over_low, 4),
                            "exceeded_high_mm": round(over_high, 4),
                        }
                    )
                    details.append(
                        f"{axis} Z-probe target {p_mach:.3f} mm "
                        f"exceeds travel limits [{lim_min:.3f}, {lim_max:.3f}] mm"
                    )

        if violations:
            axes_str = ", ".join(str(v["axis"]) for v in violations)
            msg = (
                f"Pre-flight soft-limit check failed (auto_z_probe={bool(auto_z_probe)}): "
                f"job exceeds Makera Z1 travel envelope on {axes_str} — "
                + "; ".join(details)
                + ". Re-zero WCS (G54) or adjust stock/toolpath bounds before starting."
            )
            raise Z1SoftLimitError(msg, violations=violations)

    def _require_z1_connected_idle(self) -> None:
        with self._lock:
            if not (self._live_mode and self.tcp_client.connected):
                raise Z1TransferRejectedError("Makera Z1 is not connected")
            cur_state = str(getattr(self._live_telem, "state", "") or "").strip() or "Unknown"
            if cur_state.lower() != "idle":
                raise Z1TransferRejectedError(
                    f"Makera Z1 must be Idle to submit/start a job (current state: {cur_state})"
                )

    def _run_z1_job_submission(
        self,
        *,
        clean_name: str,
        remote_path: str,
        raw_bytes: bytes,
        auto_z_probe: bool,
        xmin: float,
        ymin: float,
        z_probe_offset_x: float,
        z_probe_offset_y: float,
        auto_blow: bool,
        pwr_int: Optional[int],
        start: bool,
        job_id: str,
        cancel_event: threading.Event,
        bbox: Optional[Dict[str, Optional[float]]] = None,
        on_task_update: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        total_bytes = len(raw_bytes)
        total_blocks_est = math.ceil(total_bytes / FILE_BLOCK_BYTES) if total_bytes else 0
        last_notify_mono = 0.0
        last_notify_pct = -10.0

        def _set_xfer(
            *,
            active: bool,
            stage: str,
            done_blocks: int = 0,
            total_blocks: int = total_blocks_est,
            bytes_done: int = 0,
            pct: float = 0.0,
            cancelable: bool = True,
            force_notify: bool = False,
        ) -> None:
            nonlocal last_notify_mono, last_notify_pct
            now_m = time.monotonic()
            with self._lock:
                self._sd_transfer_progress = SdTransferProgress(
                    active=active,
                    direction="upload",
                    stage=stage,
                    filename=clean_name,
                    sd_path=remote_path,
                    done_blocks=int(done_blocks),
                    total_blocks=int(total_blocks),
                    bytes_downloaded=int(bytes_done),
                    bytes_total=int(total_bytes),
                    pct=round(float(pct), 1),
                    attempt=1,
                    max_attempts=1,
                    retries=0,
                    job_id=job_id if active else None,
                    cancelable=bool(cancelable and active),
                )
            if on_task_update is not None:
                on_task_update(
                    {
                        "stage": stage,
                        "blocks_done": int(done_blocks),
                        "blocks_total": int(total_blocks),
                        "bytes_sent": int(bytes_done),
                        "bytes_total": int(total_bytes),
                        "pct": round(float(pct), 1),
                        "cancelable": bool(cancelable and active),
                    }
                )
            if force_notify or (now_m - last_notify_mono) >= 0.35 or abs(float(pct) - last_notify_pct) >= 2.0:
                last_notify_mono = now_m
                last_notify_pct = float(pct)
                self._notify_listeners()

        try:
            self._require_z1_connected_idle()

            if cancel_event.is_set():
                raise Z1TransferCancelledError("Upload cancelled")

            _set_xfer(active=True, stage="checking_md5", done_blocks=0, bytes_done=0, pct=0.0, cancelable=True, force_notify=True)
            local_md5 = hashlib.md5(raw_bytes).hexdigest().lower()
            remote_md5 = self.tcp_client.get_sd_file_md5(remote_path, cancel_event=cancel_event)

            if cancel_event.is_set():
                raise Z1TransferCancelledError("Upload cancelled")

            if remote_md5 is not None and remote_md5 == local_md5:
                uploaded = False
                _set_xfer(
                    active=True,
                    stage="starting" if start else "completed",
                    done_blocks=total_blocks_est,
                    total_blocks=total_blocks_est,
                    bytes_done=total_bytes,
                    pct=100.0,
                    cancelable=False,
                    force_notify=True,
                )
            else:
                _set_xfer(active=True, stage="uploading", done_blocks=0, bytes_done=0, pct=0.0, cancelable=True, force_notify=True)

                def _on_upload_progress(seq: int, total_blks: int, bytes_sent: int) -> None:
                    pct_val = (
                        min(100.0, max(0.0, (float(bytes_sent) / float(total_bytes)) * 100.0))
                        if total_bytes > 0
                        else (min(100.0, max(0.0, (float(seq) / float(total_blks)) * 100.0)) if total_blks > 0 else 0.0)
                    )
                    _set_xfer(
                        active=True,
                        stage="uploading",
                        done_blocks=seq,
                        total_blocks=total_blks,
                        bytes_done=bytes_sent,
                        pct=pct_val,
                        cancelable=True,
                        force_notify=(seq == 0 or seq >= total_blks),
                    )

                self.tcp_client.upload_sd_file(
                    remote_path,
                    raw_bytes,
                    on_progress=_on_upload_progress,
                    cancel_event=cancel_event,
                )
                uploaded = True

            if cancel_event.is_set():
                raise Z1TransferCancelledError("Upload cancelled")

            # Pair the exact unmodified `.nc` timeline locally in z1-monitor immediately
            try:
                self.register_gcode_with_meta(
                    filename=clean_name,
                    content=raw_bytes,
                    source="z1_upload",
                    select=True,
                    persist=True,
                    force_select=True,
                )
            except Exception as exc:
                logger.warning("Local timeline registration failed after upload of %s: %s", clean_name, exc)

            started = False
            if start:
                _set_xfer(
                    active=True,
                    stage="starting",
                    done_blocks=total_blocks_est,
                    total_blocks=total_blocks_est,
                    bytes_done=total_bytes,
                    pct=100.0,
                    cancelable=False,
                    force_notify=True,
                )
                self._require_z1_connected_idle()
                self._validate_z1_job_soft_limits(
                    raw_bytes=raw_bytes,
                    auto_z_probe=bool(auto_z_probe),
                    xmin=float(xmin),
                    ymin=float(ymin),
                    z_probe_offset_x=float(z_probe_offset_x),
                    z_probe_offset_y=float(z_probe_offset_y),
                    bbox=bbox,
                )
                self.tcp_client.start_sd_job(
                    remote_path,
                    auto_blow=bool(auto_blow),
                    auto_blow_power=pwr_int,
                    auto_z_probe=bool(auto_z_probe),
                    xmin=float(xmin),
                    ymin=float(ymin),
                    z_probe_offset_x=float(z_probe_offset_x),
                    z_probe_offset_y=float(z_probe_offset_y),
                )
                started = True
                with self._lock:
                    self._live_sd_filename = clean_name
                    self._live_telem.blowing_mode = bool(auto_blow)
                self._notify_evt.set()

            return {
                "ok": True,
                "remote_path": remote_path,
                "filename": clean_name,
                "uploaded": uploaded,
                "skipped_md5": not uploaded,
                "started": started,
            }
        finally:
            with self._lock:
                if self._sd_transfer_progress.active and self._sd_transfer_progress.direction == "upload":
                    prev_p = self._sd_transfer_progress
                    self._sd_transfer_progress = SdTransferProgress(
                        active=False,
                        direction="upload",
                        stage="",
                        filename=prev_p.filename,
                        sd_path=prev_p.sd_path,
                        done_blocks=prev_p.done_blocks,
                        total_blocks=prev_p.total_blocks,
                        bytes_downloaded=prev_p.bytes_downloaded,
                        bytes_total=prev_p.bytes_total,
                        pct=prev_p.pct,
                        attempt=prev_p.attempt,
                        max_attempts=prev_p.max_attempts,
                        retries=prev_p.retries,
                        job_id=None,
                        cancelable=False,
                    )
                if self._z1_active_job_id == job_id:
                    self._z1_active_job_id = None
                    self._z1_active_cancel_evt = None
            self._notify_listeners()

    def submit_z1_job(
        self,
        *,
        filename: str,
        content: bytes | str,
        auto_z_probe: bool = True,
        xmin: float = 0.0,
        ymin: float = 0.0,
        z_probe_offset_x: float = 0.0,
        z_probe_offset_y: float = 0.0,
        auto_blow: bool = True,
        auto_blow_power: Optional[int] = None,
        start: bool = True,
        bbox: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Synchronously upload an unmodified `.nc` job to Makera Z1 `/sd/gcodes/<filename>`
        (skipping upload if remote MD5 matches) and optionally start it with:
          1. `M331.1` / `M331.1 S<power>` / `M332.1` (Auto-Blow)
          2. `buffer M495 X<xmin>Y<ymin>O<ox>F<oy>` (optional Auto Z-Probe)
          3. `play /sd/gcodes/<filename>`
        Guards that Z1 is connected, strictly `Idle`, within soft-limit travel bounds
        when `start=True`, and no other upload is active.
        """
        clean_name, remote_path, raw_bytes, pwr_int, norm_bbox = self._validate_z1_job_args(
            filename=filename,
            content=content,
            xmin=xmin,
            ymin=ymin,
            z_probe_offset_x=z_probe_offset_x,
            z_probe_offset_y=z_probe_offset_y,
            auto_blow_power=auto_blow_power,
            bbox=bbox,
        )
        self._require_z1_connected_idle()
        if start:
            self._validate_z1_job_soft_limits(
                raw_bytes=raw_bytes,
                auto_z_probe=bool(auto_z_probe),
                xmin=xmin,
                ymin=ymin,
                z_probe_offset_x=z_probe_offset_x,
                z_probe_offset_y=z_probe_offset_y,
                bbox=norm_bbox,
            )

        if not self._z1_job_submit_lock.acquire(blocking=False):
            raise Z1TransferRejectedError("Another job upload is already in progress on Makera Z1")

        job_id = secrets.token_hex(8)
        cancel_evt = threading.Event()
        with self._lock:
            self._z1_active_job_id = job_id
            self._z1_active_cancel_evt = cancel_evt
        try:
            return self._run_z1_job_submission(
                clean_name=clean_name,
                remote_path=remote_path,
                raw_bytes=raw_bytes,
                auto_z_probe=auto_z_probe,
                xmin=xmin,
                ymin=ymin,
                z_probe_offset_x=z_probe_offset_x,
                z_probe_offset_y=z_probe_offset_y,
                auto_blow=auto_blow,
                pwr_int=pwr_int,
                start=start,
                job_id=job_id,
                cancel_event=cancel_evt,
                bbox=norm_bbox,
            )
        finally:
            self._z1_job_submit_lock.release()

    def start_z1_job_async(
        self,
        *,
        filename: str,
        content: bytes | str,
        auto_z_probe: bool = True,
        xmin: float = 0.0,
        ymin: float = 0.0,
        z_probe_offset_x: float = 0.0,
        z_probe_offset_y: float = 0.0,
        auto_blow: bool = True,
        auto_blow_power: Optional[int] = None,
        start: bool = True,
        bbox: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Start an asynchronous Makera Z1 job upload (+ optional start) in a background thread.
        Returns immediately with a `job_id` for polling via `get_z1_job_task(job_id)` and
        cancellation via `cancel_z1_job_task(job_id)`.
        """
        clean_name, remote_path, raw_bytes, pwr_int, norm_bbox = self._validate_z1_job_args(
            filename=filename,
            content=content,
            xmin=xmin,
            ymin=ymin,
            z_probe_offset_x=z_probe_offset_x,
            z_probe_offset_y=z_probe_offset_y,
            auto_blow_power=auto_blow_power,
            bbox=bbox,
        )
        self._require_z1_connected_idle()
        if start:
            self._validate_z1_job_soft_limits(
                raw_bytes=raw_bytes,
                auto_z_probe=bool(auto_z_probe),
                xmin=xmin,
                ymin=ymin,
                z_probe_offset_x=z_probe_offset_x,
                z_probe_offset_y=z_probe_offset_y,
                bbox=norm_bbox,
            )

        if not self._z1_job_submit_lock.acquire(blocking=False):
            raise Z1TransferRejectedError("Another job upload is already in progress on Makera Z1")

        job_id = secrets.token_hex(8)
        cancel_evt = threading.Event()
        total_bytes = len(raw_bytes)
        total_blocks = math.ceil(total_bytes / FILE_BLOCK_BYTES) if total_bytes else 0
        now_ts = time.time()
        initial_task: Dict[str, Any] = {
            "ok": True,
            "job_id": job_id,
            "status": "checking_md5",
            "stage": "checking_md5",
            "filename": clean_name,
            "remote_path": remote_path,
            "bytes_sent": 0,
            "bytes_total": total_bytes,
            "blocks_done": 0,
            "blocks_total": total_blocks,
            "pct": 0.0,
            "uploaded": False,
            "skipped_md5": False,
            "started": False,
            "cancelled": False,
            "cancel_requested": False,
            "cancelable": True,
            "error": None,
            "status_code": None,
            "created_at": now_ts,
            "updated_at": now_ts,
        }

        with self._lock:
            self._z1_active_job_id = job_id
            self._z1_active_cancel_evt = cancel_evt
            self._z1_job_tasks[job_id] = dict(initial_task)
            while len(self._z1_job_tasks) > 25:
                oldest_id = next(iter(self._z1_job_tasks))
                if oldest_id == job_id:
                    break
                self._z1_job_tasks.pop(oldest_id, None)

        def _update_task(patch: Dict[str, Any]) -> None:
            with self._lock:
                task = self._z1_job_tasks.get(job_id)
                if task is None:
                    return
                task.update(patch)
                stage = str(patch.get("stage") or task.get("stage") or "")
                if task.get("status") not in ("completed", "cancelled", "failed") and stage in (
                    "checking_md5",
                    "uploading",
                    "starting",
                ):
                    task["status"] = stage
                task["updated_at"] = time.time()

        def _worker() -> None:
            try:
                res = self._run_z1_job_submission(
                    clean_name=clean_name,
                    remote_path=remote_path,
                    raw_bytes=raw_bytes,
                    auto_z_probe=auto_z_probe,
                    xmin=xmin,
                    ymin=ymin,
                    z_probe_offset_x=z_probe_offset_x,
                    z_probe_offset_y=z_probe_offset_y,
                    auto_blow=auto_blow,
                    pwr_int=pwr_int,
                    start=start,
                    job_id=job_id,
                    cancel_event=cancel_evt,
                    bbox=norm_bbox,
                    on_task_update=_update_task,
                )
                with self._lock:
                    task = self._z1_job_tasks.get(job_id)
                    if task is not None:
                        task.update(
                            {
                                "ok": True,
                                "status": "completed",
                                "stage": "completed",
                                "pct": 100.0,
                                "bytes_sent": total_bytes,
                                "blocks_done": total_blocks,
                                "uploaded": bool(res.get("uploaded", False)),
                                "skipped_md5": bool(res.get("skipped_md5", not res.get("uploaded", False))),
                                "started": bool(res.get("started", False)),
                                "cancelled": False,
                                "cancelable": False,
                                "error": None,
                                "status_code": 200,
                                "updated_at": time.time(),
                            }
                        )
            except Z1TransferCancelledError as exc:
                with self._lock:
                    task = self._z1_job_tasks.get(job_id)
                    if task is not None:
                        task.update(
                            {
                                "ok": False,
                                "status": "cancelled",
                                "stage": "cancelled",
                                "cancelled": True,
                                "cancelable": False,
                                "error": str(exc) or "Upload cancelled",
                                "status_code": 499,
                                "updated_at": time.time(),
                            }
                        )
            except Z1SoftLimitError as exc:
                with self._lock:
                    task = self._z1_job_tasks.get(job_id)
                    if task is not None:
                        task.update(
                            {
                                "ok": False,
                                "status": "failed",
                                "stage": "failed",
                                "cancelable": False,
                                "error": str(exc) or "Pre-flight soft-limit check failed",
                                "status_code": 400,
                                "soft_limit_exceeded": True,
                                "violations": list(exc.violations),
                                "updated_at": time.time(),
                            }
                        )
            except Z1TransferRejectedError as exc:
                with self._lock:
                    task = self._z1_job_tasks.get(job_id)
                    if task is not None:
                        task.update(
                            {
                                "ok": False,
                                "status": "failed",
                                "stage": "failed",
                                "cancelable": False,
                                "error": str(exc) or "Makera Z1 rejected job submission",
                                "status_code": 409,
                                "updated_at": time.time(),
                            }
                        )
            except Z1TransferError as exc:
                with self._lock:
                    task = self._z1_job_tasks.get(job_id)
                    if task is not None:
                        task.update(
                            {
                                "ok": False,
                                "status": "failed",
                                "stage": "failed",
                                "cancelable": False,
                                "error": str(exc) or "Makera Z1 transfer failed",
                                "status_code": 502,
                                "updated_at": time.time(),
                            }
                        )
            except Exception as exc:
                with self._lock:
                    task = self._z1_job_tasks.get(job_id)
                    if task is not None:
                        task.update(
                            {
                                "ok": False,
                                "status": "failed",
                                "stage": "failed",
                                "cancelable": False,
                                "error": str(exc) or "Unexpected upload failure",
                                "status_code": 500,
                                "updated_at": time.time(),
                            }
                        )
            finally:
                self._z1_job_submit_lock.release()

        t = threading.Thread(target=_worker, name=f"z1-upload-{job_id[:6]}", daemon=True)
        t.start()
        return dict(initial_task)

    def get_z1_job_task(self, job_id: str) -> Optional[Dict[str, Any]]:
        clean_id = str(job_id or "").strip()
        if not clean_id:
            return None
        with self._lock:
            task = self._z1_job_tasks.get(clean_id)
            return dict(task) if task is not None else None

    def cancel_z1_job_task(self, job_id: Optional[str] = None) -> Dict[str, Any]:
        """Request cooperative cancellation of an active Z1 SD upload."""
        with self._lock:
            target_id = str(job_id or "").strip() or (self._z1_active_job_id or "")
            if not target_id:
                raise Z1TransferRejectedError("No active upload to cancel")
            if self._z1_active_job_id == target_id and self._z1_active_cancel_evt is not None:
                self._z1_active_cancel_evt.set()
                task = self._z1_job_tasks.get(target_id)
                cur_status = "cancelling"
                if task is not None:
                    task["cancel_requested"] = True
                    task["updated_at"] = time.time()
                    cur_status = str(task.get("status") or "uploading")
                return {
                    "ok": True,
                    "job_id": target_id,
                    "cancelling": True,
                    "status": cur_status,
                }
            task = self._z1_job_tasks.get(target_id)
            if task is not None:
                return {
                    "ok": True,
                    "job_id": target_id,
                    "cancelling": False,
                    "status": str(task.get("status") or "completed"),
                }
        raise KeyError(f"Unknown Z1 job id: {target_id}")

    def confirm_tool_change(self) -> Dict[str, Any]:
        """
        Send `M490.2` to clear firmware `tool_waiting` state when Makera Z1 is paused
        for a manual tool change. Raises `Z1TransferRejectedError` (-> 409) otherwise.
        """
        with self._lock:
            if not (self._live_mode and self.tcp_client.connected):
                raise Z1TransferRejectedError("Makera Z1 is not connected")
            cur_state = str(getattr(self._live_telem, "state", "") or "").strip() or "Idle"
            if cur_state.lower() != "tool":
                raise Z1TransferRejectedError(
                    f"Makera Z1 is not waiting for a manual tool change (current state: {cur_state})"
                )

        replies = self.tcp_client.confirm_tool_change()
        self._notify_listeners()
        self._notify_evt.set()
        return {
            "ok": True,
            "confirmed": True,
            "replies": replies,
        }

    def demo_set_override(self, pct: float) -> None:
        with self._lock:
            if self._demo_active:
                self._advance_demo_locked(time.monotonic())
            self._demo_feed_override_pct = max(10.0, min(300.0, float(pct)))
        self._notify_listeners()

    def demo_set_spindle_override(self, pct: float) -> None:
        with self._lock:
            if self._demo_active:
                self._advance_demo_locked(time.monotonic())
            self._demo_spindle_override_pct = max(10.0, min(300.0, float(pct)))
        self._notify_listeners()

    def demo_set_speed(self, speed_mult: float) -> None:
        with self._lock:
            if self._demo_active:
                self._advance_demo_locked(time.monotonic())
            self._demo_speed_mult = max(0.1, min(200.0, float(speed_mult)))
        self._notify_listeners()

    def demo_resume_tool_change(self) -> None:
        with self._lock:
            if not self._demo_active:
                return
            entry = self._get_active_entry_locked()
            if entry is None:
                return
            tl = entry.timeline
            if self._demo_state == "Tool":
                if self._demo_pending_swap_seg is not None:
                    self._demo_completed_swaps.add(self._demo_pending_swap_seg)
                    seg = tl.segments[self._demo_pending_swap_seg]
                    if seg.tool_number is not None:
                        self._demo_active_tool = seg.tool_number
                    tc_ln = seg.tool_change_line or seg.start_line
                    self._demo_line = min(tl.total_lines, tc_ln + 1)
                    self._demo_t_base = max(self._demo_t_base, float(tl.t_cum[self._demo_line]))
                elif self._demo_target_tool is not None:
                    self._demo_active_tool = self._demo_target_tool
                self._demo_target_tool = None
                self._demo_pending_swap_seg = None
                self._demo_paused = False
                self._demo_state = "Run"
                self._triggered_scheduled_pause = None
                self._demo_last_tick_mono = time.monotonic()
        self._notify_listeners()

    def demo_jump_to_tool_change(self) -> None:
        with self._lock:
            if not self._demo_active:
                self.start_demo()
            entry = self._get_active_entry_locked()
            if entry is None:
                return
            tl = entry.timeline
            now = time.monotonic()
            self._advance_demo_locked(now)

            # If currently paused at a tool swap, complete it first so Jump moves to the NEXT one
            if self._demo_state == "Tool":
                self.demo_resume_tool_change()

            for seg in tl.segments:
                if seg.requires_tool_change and seg.index not in self._demo_completed_swaps:
                    tc_ln = min(tl.total_lines, max(1, seg.tool_change_line or seg.start_line))
                    if tc_ln >= self._demo_line:
                        tc_t = float(tl.t_cum[tc_ln])
                        dt_base = max(0.0, tc_t - self._demo_t_base)
                        ov_factor = max(0.1, self._demo_feed_override_pct / 100.0)
                        self._demo_elapsed_sec += dt_base / ov_factor
                        self._demo_t_base = tc_t
                        self._demo_line = tc_ln
                        self._demo_state = "Tool"
                        self._demo_paused = False
                        self._demo_target_tool = seg.tool_number
                        self._demo_pending_swap_seg = seg.index
                        self._demo_last_tick_mono = now
                        self._notify_listeners()
                        return

            # If no further tool changes exist, jump to end of job
            self.demo_seek_pct(100.0)

    def demo_seek_pct(self, pct: float) -> None:
        with self._lock:
            if not self._demo_active:
                return
            entry = self._get_active_entry_locked()
            if entry is None:
                return
            tl = entry.timeline
            clamped = max(0.0, min(100.0, float(pct)))
            base_tot = tl.base_total_sec
            target_t = (clamped / 100.0) * base_tot
            ov_factor = max(0.1, self._demo_feed_override_pct / 100.0)

            if clamped >= 99.99 or tl.total_lines == 0:
                self._demo_t_base = base_tot
                self._demo_line = tl.total_lines
                self._demo_elapsed_sec = base_tot / ov_factor
                self._demo_completed_swaps = {s.index for s in tl.segments if s.requires_tool_change}
                if tl.segments and tl.segments[-1].tool_number is not None:
                    self._demo_active_tool = tl.segments[-1].tool_number
                self._demo_target_tool = None
                self._demo_pending_swap_seg = None
                self._demo_paused = False
                self._demo_state = "Idle"
                self._clear_scheduled_pauses_locked(clear_triggered=True)
                self._demo_last_tick_mono = time.monotonic()
                if self._staged_bridge_jobs:
                    self._promote_staged_bridge_jobs_locked()
                self._reset_monotonic_elapsed_locked(
                    self._demo_elapsed_sec,
                    mode="demo",
                    job_key=self._norm_key(entry.filename),
                    prev_state=self._demo_state,
                )
                self._notify_listeners()
                return

            line = int(np.searchsorted(tl.t_cum, target_t, side="left"))
            line = max(1, min(tl.total_lines, line))
            self._demo_t_base = target_t
            self._demo_line = line
            self._demo_elapsed_sec = target_t / ov_factor
            self._demo_completed_swaps = {
                s.index
                for s in tl.segments
                if s.requires_tool_change and (s.tool_change_line or s.start_line) <= line
            }
            cur_tool = self._demo_active_tool
            for s in tl.segments:
                if s.start_line <= line and s.tool_number is not None:
                    cur_tool = s.tool_number
            self._demo_active_tool = cur_tool
            self._demo_target_tool = None
            self._demo_pending_swap_seg = None
            self._triggered_scheduled_pause = None
            for old_idx in [
                i
                for i in self._scheduled_pause_segments
                if i < 0 or i >= len(tl.segments) - 1 or int(tl.segments[i].end_line) <= line
            ]:
                self._scheduled_pause_segments.discard(old_idx)
            self._demo_state = "Pause" if self._demo_paused else "Run"
            self._demo_last_tick_mono = time.monotonic()
            self._reset_monotonic_elapsed_locked(
                self._demo_elapsed_sec,
                mode="demo",
                job_key=self._norm_key(entry.filename),
                prev_state=self._demo_state,
            )
        self._notify_listeners()

    def _advance_demo_locked(self, now_mono: float) -> None:
        if not self._demo_active:
            return
        dt_wall = max(0.0, now_mono - self._demo_last_tick_mono)
        self._demo_last_tick_mono = now_mono
        if dt_wall <= 0.0 or self._demo_paused or self._demo_state != "Run":
            return

        entry = self._get_active_entry_locked()
        if entry is None or entry.timeline.total_lines == 0:
            self._demo_state = "Idle"
            return

        tl = entry.timeline
        base_tot = tl.base_total_sec
        ov_factor = max(0.1, self._demo_feed_override_pct / 100.0)
        sim_dt = dt_wall * self._demo_speed_mult
        next_t_base = self._demo_t_base + sim_dt * ov_factor

        # Find earliest boundary reached in this tick: un-completed tool change OR armed scheduled pause
        cur_job_key = self._norm_key(entry.filename)
        next_tc_hit: Optional[Tuple[float, int, TimelineSegment]] = None
        for seg in tl.segments:
            if seg.requires_tool_change and seg.index not in self._demo_completed_swaps:
                tc_ln = min(tl.total_lines, max(1, seg.tool_change_line or seg.start_line))
                tc_t = float(tl.t_cum[tc_ln])
                if tc_ln >= self._demo_line and next_t_base >= tc_t - 1e-6:
                    next_tc_hit = (tc_t, tc_ln, seg)
                    break

        next_sp_hit: Optional[Tuple[float, int, TimelineSegment]] = None
        if self._scheduled_pause_segments and self._scheduled_pause_job_key == cur_job_key:
            for idx in sorted(self._scheduled_pause_segments):
                if 0 <= idx < len(tl.segments) - 1:
                    seg = tl.segments[idx]
                    sp_ln = min(tl.total_lines, max(1, int(seg.end_line)))
                    sp_t = float(tl.t_cum[sp_ln])
                    if sp_ln >= self._demo_line and next_t_base >= sp_t - 1e-6:
                        next_sp_hit = (sp_t, sp_ln, seg)
                        break

        if next_sp_hit is not None and (next_tc_hit is None or next_sp_hit[0] <= next_tc_hit[0] + 1e-6):
            sp_t, sp_ln, seg = next_sp_hit
            used_base = max(0.0, sp_t - self._demo_t_base)
            self._demo_elapsed_sec += used_base / ov_factor
            self._demo_t_base = sp_t
            self._demo_line = sp_ln
            for old_idx in [i for i in self._scheduled_pause_segments if i <= seg.index]:
                self._scheduled_pause_segments.discard(old_idx)
            self._triggered_scheduled_pause = {
                "segment_index": int(seg.index),
                "segment_name": str(seg.name or f"Op {seg.index + 1}"),
                "job_key": cur_job_key,
                "triggered_mono": now_mono,
                "observed_hold": True,
            }
            self._demo_paused = True
            self._demo_state = "Hold"
            return

        if next_tc_hit is not None:
            tc_t, tc_ln, seg = next_tc_hit
            used_base = max(0.0, tc_t - self._demo_t_base)
            self._demo_elapsed_sec += used_base / ov_factor
            self._demo_t_base = tc_t
            self._demo_line = tc_ln
            self._demo_state = "Tool"
            self._demo_target_tool = seg.tool_number
            self._demo_pending_swap_seg = seg.index
            return

        if next_t_base >= base_tot:
            used_base = max(0.0, base_tot - self._demo_t_base)
            self._demo_elapsed_sec += used_base / ov_factor
            self._demo_t_base = base_tot
            self._demo_line = tl.total_lines
            if tl.segments and tl.segments[-1].tool_number is not None:
                self._demo_active_tool = tl.segments[-1].tool_number
            self._demo_state = "Idle"
            self._clear_scheduled_pauses_locked(clear_triggered=True)
            if self._staged_bridge_jobs:
                self._promote_staged_bridge_jobs_locked()
            return

        self._demo_t_base = next_t_base
        self._demo_elapsed_sec += sim_dt
        line = int(np.searchsorted(tl.t_cum, next_t_base, side="right")) - 1
        self._demo_line = max(1, min(tl.total_lines, line))
        for seg in tl.segments:
            if seg.start_line <= self._demo_line <= seg.end_line and seg.tool_number is not None:
                self._demo_active_tool = seg.tool_number
                break

    def _demo_ticker_loop(self) -> None:
        while not self._demo_stop_evt.wait(0.1):
            ticked = False
            with self._lock:
                if self._demo_active and not self._demo_paused and self._demo_state == "Run":
                    self._advance_demo_locked(time.monotonic())
                    ticked = True
            if ticked:
                self._notify_listeners()

    # ------------------------------------------------------------------
    # Status & Companion Snapshots
    # ------------------------------------------------------------------
    def get_status_model(self, base_url: Optional[str] = None) -> MonitorStatus:
        """Build a typed `MonitorStatus` snapshot of current CNC & timeline state."""
        now = time.monotonic()
        discovered_models = [DiscoveredMachineSnapshot.ensure(d) for d in self.discovery.list_machines()]

        with self._lock:
            if self._demo_active:
                self._advance_demo_locked(now)
            if self._staged_bridge_jobs and not self._has_ongoing_active_job_locked():
                self._promote_staged_bridge_jobs_locked()

            poll_sec, bg_mode = self._refresh_poll_cadence_locked(now)
            persisted_reconn = bool(
                self._persistence_path is not None and self._persisted_desired_connected
            )
            saved_host = str(self._saved_host or "")
            saved_port = int(self._saved_port or 2222)
            saved_dev_name = str(self._saved_device_name or "")

            entry = self._get_active_entry_locked()
            tl = entry.timeline if entry is not None else None

            if self._demo_active:
                conn_mode = "demo"
                conn_model = ConnectionStatus(
                    mode="demo",
                    host="demo-simulator",
                    port=2222,
                    connected=True,
                    last_seen_ms=0,
                    error=None,
                    sd_transfer_backoff=False,
                    poll_interval_sec=self.INTERACTIVE_POLL_SEC,
                    background_mode=False,
                    persisted_auto_reconnect=persisted_reconn,
                    saved_host=saved_host,
                    saved_port=saved_port,
                    saved_device_name=saved_dev_name,
                )
                is_run = self._demo_state == "Run" and not self._demo_paused
                ang = self._demo_t_base * 0.9
                rad = 14.0 * (0.3 + 0.7 * ((self._demo_t_base % 30.0) / 30.0))
                wx = round(rad * math.cos(ang), 3) if is_run else 0.0
                wy = round(rad * math.sin(ang), 3) if is_run else 0.0
                wz = round(-0.35 + 0.15 * math.sin(ang * 2.3), 3) if is_run else (15.0 if self._demo_state == "Tool" else 5.0)
                file_pct = (
                    round((self._demo_t_base / tl.base_total_sec) * 100.0, 2)
                    if (tl is not None and tl.base_total_sec > 1e-6)
                    else 0.0
                )
                req_feed = 380.0
                cur_feed = round(req_feed * (self._demo_feed_override_pct / 100.0), 1) if is_run else 0.0
                spindle_ov = round(self._demo_spindle_override_pct, 1)
                demo_sd_name = entry.filename if entry is not None else None
                clamped_demo_elap = self._resolve_monotonic_elapsed_locked(
                    conn_mode="demo",
                    raw_state=self._demo_state,
                    sd_filename=demo_sd_name,
                    raw_elapsed_sec=self._demo_elapsed_sec,
                    file_pct=file_pct,
                    played_lines=self._demo_line,
                )
                mach_model = MachineTelemetry(
                    state=self._demo_state,
                    active_tool=self._demo_active_tool,
                    target_tool=self._demo_target_tool,
                    tlo_mm=-24.15,
                    rpm=round(12000.0 * (spindle_ov / 100.0), 1) if is_run else 0.0,
                    target_rpm=12000.0 if is_run else 0.0,
                    feed_cur=cur_feed,
                    feed_req=req_feed if is_run else 0.0,
                    feed_override_pct=round(self._demo_feed_override_pct, 1),
                    spindle_override_pct=spindle_ov,
                    wpos=[wx, wy, wz],
                    mpos=[round(wx + 100.0, 3), round(wy - 80.0, 3), round(wz - 35.0, 3)],
                    played_lines=self._demo_line,
                    file_pct=file_pct,
                    elapsed_sec=round(clamped_demo_elap, 1),
                    sd_filename=demo_sd_name,
                    est_sec_reported=round(tl.base_total_sec, 1) if tl is not None else None,
                    model_id=3,
                    light_on=bool(self._demo_light_on),
                )
            elif self._live_mode:
                conn_mode = "live"
                last_rx = self.tcp_client.last_frame_rx_mono
                seen_ms = round(max(0.0, (now - last_rx) * 1000.0), 0) if last_rx is not None else None
                conn_model = ConnectionStatus(
                    mode="live",
                    host=self.tcp_client.host,
                    port=self.tcp_client.port,
                    connected=self.tcp_client.connected,
                    last_seen_ms=seen_ms,
                    error=self.tcp_client.last_error,
                    sd_transfer_backoff=self.tcp_client.tracker.in_sd_backoff(now),
                    poll_interval_sec=float(poll_sec),
                    background_mode=bool(bg_mode),
                    persisted_auto_reconnect=persisted_reconn,
                    saved_host=saved_host,
                    saved_port=saved_port,
                    saved_device_name=saved_dev_name,
                )
                lt = self._live_telem
                clamped_live_elap = self._resolve_monotonic_elapsed_locked(
                    conn_mode="live",
                    raw_state=lt.state,
                    sd_filename=self._live_sd_filename,
                    raw_elapsed_sec=lt.elapsed_sec,
                    file_pct=lt.file_pct,
                    played_lines=lt.played_lines,
                )
                mach_model = MachineTelemetry(
                    state=lt.state,
                    active_tool=lt.active_tool,
                    target_tool=lt.target_tool,
                    tlo_mm=round(lt.tlo_mm, 4),
                    rpm=round(lt.rpm, 1),
                    target_rpm=round(lt.target_rpm, 1),
                    feed_cur=round(lt.feed_cur, 1),
                    feed_req=round(lt.feed_req, 1),
                    feed_override_pct=round(lt.feed_override_pct, 1),
                    spindle_override_pct=round(lt.spindle_override_pct, 1),
                    wpos=list(lt.wpos),
                    mpos=list(lt.mpos),
                    played_lines=lt.played_lines,
                    file_pct=round(lt.file_pct, 2),
                    elapsed_sec=round(clamped_live_elap, 1),
                    sd_filename=self._live_sd_filename,
                    est_sec_reported=self._live_est_sec,
                    model_id=lt.model_id,
                    blowing_mode=bool(getattr(lt, "blowing_mode", False)),
                    light_on=self._live_light_on,
                )
            else:
                conn_mode = "disconnected"
                self._reset_monotonic_elapsed_locked(0.0, mode="disconnected", job_key=None, prev_state="Disconnected")
                conn_model = ConnectionStatus(
                    mode="disconnected",
                    host=self.tcp_client.host or "",
                    port=self.tcp_client.port or 2222,
                    connected=False,
                    last_seen_ms=None,
                    error=self.tcp_client.last_error,
                    sd_transfer_backoff=False,
                    poll_interval_sec=self.INTERACTIVE_POLL_SEC,
                    background_mode=False,
                    persisted_auto_reconnect=persisted_reconn,
                    saved_host=saved_host,
                    saved_port=saved_port,
                    saved_device_name=saved_dev_name,
                )
                mach_model = MachineTelemetry()

            # Evaluate timeline progress (matching live SD job if loaded, or previewing selected job)
            live_unmatched_sd = (
                conn_mode == "live"
                and bool(self._live_sd_filename)
                and (entry is None or self._norm_key(entry.filename) != self._norm_key(self._live_sd_filename))
            )

            if tl is not None and not live_unmatched_sd:
                assert entry is not None
                eval_res = tl.evaluate_progress_model(
                    played_line=mach_model.played_lines,
                    pct=mach_model.file_pct,
                    elapsed_s=mach_model.elapsed_sec,
                    feed_override_pct=mach_model.feed_override_pct or 100.0,
                    state=mach_model.state or "Idle",
                    active_tool=mach_model.active_tool,
                    target_tool=mach_model.target_tool,
                )
                job_model = JobProgress(
                    loaded=True,
                    filename=entry.filename,
                    title=tl.job_title,
                    source=entry.source,
                    total_lines=tl.total_lines,
                    tool_count=len(tl.tools),
                    active_tool_name=eval_res.active_tool_name,
                    stock_diameter_mm=round(float(tl.stock_diameter_mm), 2),
                    base_total_sec=eval_res.base_total_sec,
                    scaled_total_sec=eval_res.scaled_total_sec,
                    scaled_remaining_sec=eval_res.total_remaining_sec,
                    overall_pct=eval_res.overall_progress_pct,
                    current_segment_index=eval_res.current_segment_index,
                    current_op_name=eval_res.current_op_name,
                    current_op_remaining_sec=eval_res.current_op_remaining_sec,
                    current_op_pct=eval_res.current_op_pct,
                    has_thumbnail=tl.has_thumbnail,
                    thumbnail_data_url=tl.thumbnail_data_url,
                    header_time_sec=tl.header_time_sec,
                    download_url=_job_download_url(entry.filename),
                )
                next_tc = eval_res.next_tool_change
                segments_out: List[SegmentProgress] = eval_res.segments
                tools_out: List[ToolStageProgress] = eval_res.tools

                cur_job_key = self._norm_key(entry.filename)
                active_armed = (
                    self._scheduled_pause_segments
                    if self._scheduled_pause_job_key == cur_job_key
                    else set()
                )
                for seg_item in segments_out:
                    elig = self._is_segment_pause_eligible(segments_out, seg_item.index)
                    seg_item.pause_after_eligible = elig
                    seg_item.pause_after = bool(elig and seg_item.index in active_armed)

                armed_indices = [s.index for s in segments_out if s.pause_after]
                cur_seg_idx = job_model.current_segment_index
                cur_seg_obj = (
                    segments_out[cur_seg_idx]
                    if 0 <= cur_seg_idx < len(segments_out)
                    else None
                )
                next_sp_seg = next((s for s in segments_out if s.pause_after), None)
                next_sp_eta: Optional[float] = None
                next_op_after_sp: Optional[str] = None
                if next_sp_seg is not None:
                    eta_sum = sum(
                        max(0.0, float(s.scaled_remaining_sec))
                        for s in segments_out[: next_sp_seg.index + 1]
                        if (s.status or "upcoming") != "completed"
                    )
                    next_sp_eta = round(eta_sum, 1)
                    if next_sp_seg.index + 1 < len(segments_out):
                        next_op_after_sp = segments_out[next_sp_seg.index + 1].name or None

                trig = self._triggered_scheduled_pause
                trig_active = bool(trig is not None and trig.get("job_key") == cur_job_key)
                scheduled_pause_model = ScheduledPauseInfo(
                    armed_segments=armed_indices,
                    has_upcoming=next_sp_seg is not None,
                    current_op_armed=bool(cur_seg_obj.pause_after) if cur_seg_obj is not None else False,
                    current_op_eligible=bool(cur_seg_obj.pause_after_eligible) if cur_seg_obj is not None else False,
                    next_segment_index=next_sp_seg.index if next_sp_seg is not None else None,
                    next_segment_name=(next_sp_seg.name or None) if next_sp_seg is not None else None,
                    next_op_after_pause=next_op_after_sp,
                    at_line=next_sp_seg.end_line if next_sp_seg is not None else None,
                    eta_sec=next_sp_eta,
                    triggered_now=trig_active,
                    triggered_segment_index=int(trig["segment_index"]) if trig_active and trig is not None else None,
                    triggered_segment_name=str(trig["segment_name"]) if trig_active and trig is not None else None,
                )
            else:
                # Fallback telemetry-only mode when live Z1 plays an SD file not yet downloaded locally
                st_low = (mach_model.state or "").lower()
                targ_t = mach_model.target_tool
                act_t_live = mach_model.active_tool
                rem_est: Optional[float] = None
                if self._live_est_sec is not None:
                    rem_est = round(max(0.0, self._live_est_sec - mach_model.elapsed_sec), 1)
                live_title = (
                    clean_job_title(None, fallback_filename=self._live_sd_filename)
                    if self._live_sd_filename
                    else ""
                )
                job_model = JobProgress(
                    loaded=False,
                    filename=self._live_sd_filename,
                    title=live_title,
                    source="sd_live" if self._live_sd_filename else None,
                    total_lines=0,
                    tool_count=0,
                    active_tool_name=(
                        WIRELESS_PROBE_TOOL_NAME
                        if act_t_live == 0
                        else (f"Tool T{act_t_live}" if act_t_live > 0 else "")
                    ),
                    stock_diameter_mm=40.0,
                    base_total_sec=self._live_est_sec or 0.0,
                    scaled_total_sec=self._live_est_sec or 0.0,
                    scaled_remaining_sec=rem_est or 0.0,
                    overall_pct=mach_model.file_pct,
                    current_segment_index=0,
                    current_op_name=live_title or "Machining",
                    current_op_remaining_sec=rem_est or 0.0,
                    current_op_pct=mach_model.file_pct,
                    has_thumbnail=False,
                    thumbnail_data_url=None,
                    header_time_sec=self._live_est_sec,
                    download_url=None,
                )
                if st_low == "tool":
                    next_tc = NextToolChange(
                        has_upcoming=True,
                        waiting_now=True,
                        eta_sec=0.0,
                        at_line=mach_model.played_lines or None,
                        next_tool_number=targ_t,
                        next_tool_name=(
                            WIRELESS_PROBE_TOOL_NAME
                            if targ_t == 0
                            else (f"Tool T{targ_t}" if targ_t is not None else "Manual Tool")
                        ),
                        next_op_name="Auto Z-Probe" if targ_t == 0 else (live_title or None),
                        remaining_tool_changes=1,
                    )
                else:
                    next_tc = NextToolChange()
                segments_out = []
                tools_out = []
                scheduled_pause_model = ScheduledPauseInfo()

            reg_jobs = self._list_job_models_locked()
            demo_model = DemoStatus(
                active=self._demo_active,
                paused=self._demo_paused,
                speed_mult=self._demo_speed_mult,
                feed_override_pct=round(self._demo_feed_override_pct, 1),
                spindle_override_pct=round(self._demo_spindle_override_pct, 1),
            )
            sd_transfer_model = SdTransferProgress.from_dict(self._sd_transfer_progress.to_dict())
            jog_ok_flag = self._can_manual_jog_locked()
            companion_clients_out = self._list_companion_clients_locked()

        resolved_base = (base_url or "http://127.0.0.1:8421").rstrip("/")
        lan_links = CompanionLinks.from_base_url(resolved_base)
        companion_links = CompanionLinks.from_base_url(resolved_base)
        self._record_big_change_if_needed(now_mono=now)

        return MonitorStatus(
            connection=conn_model,
            discovered=discovered_models,
            machine=mach_model,
            job=job_model,
            registered_jobs=reg_jobs,
            demo=demo_model,
            next_tool_change=next_tc,
            scheduled_pause=scheduled_pause_model,
            segments=segments_out,
            tools=tools_out,
            lan_urls=lan_links,
            companion=companion_links,
            sd_transfer=sd_transfer_model,
            jog_ok=jog_ok_flag,
            expected_firmware_version=EXPECTED_FIRMWARE_VERSION,
            companion_clients=companion_clients_out,
        )

    def get_status(self, base_url: Optional[str] = None) -> Dict[str, Any]:
        return self.get_status_model(base_url=base_url).to_dict()

    def get_compact_summary(self, device: Optional[str] = None) -> Dict[str, Any]:
        """Ultra-compact (<1.2 KB) JSON telemetry summary for ESP32 / Xteink X4 Pro firmware."""
        from .firmware_version import get_expected_firmware_version

        st = self.get_status_model()
        conn = st.connection
        mach = st.machine
        job = st.job
        ntc = st.next_tool_change
        segs = st.segments
        tools_list = st.tools

        is_conn = conn.is_active
        state_str = (mach.state or "Idle") if is_conn else "Disconnected"
        wx = round(mach.wpos[0], 3)
        wy = round(mach.wpos[1], 3)
        wz = round(mach.wpos[2], 3)

        max_ops = 8
        cur_idx = job.current_segment_index
        if len(segs) <= max_ops:
            vis_segs = segs
        else:
            win_start = max(0, min(len(segs) - max_ops, cur_idx - 2))
            vis_segs = segs[win_start : win_start + max_ops]

        ops_compact: List[Dict[str, Any]] = []
        for idx, s in enumerate(vis_segs):
            st_seg = s.status or "upcoming"
            op_item: Dict[str, Any] = {
                "i": int(s.index),
                "t": s.tool_number if s.tool_number is not None else (idx + 1),
                "name": (s.name or f"Op {idx + 1}")[:24],
                "eta": int(round(s.scaled_remaining_sec)),
                "done": st_seg == "completed",
                "active": st_seg in ("active", "waiting_tool"),
            }
            if s.pause_after:
                op_item["pa"] = True
            if s.pause_after_eligible:
                op_item["pe"] = True
            ops_compact.append(op_item)

        max_tools = 6
        if len(tools_list) <= max_tools:
            vis_tools = tools_list
        else:
            act_t_idx = next(
                (i for i, ti in enumerate(tools_list) if ti.status in ("active", "waiting_tool")),
                0,
            )
            t_start = max(0, min(len(tools_list) - max_tools, act_t_idx - 2))
            vis_tools = tools_list[t_start : t_start + max_tools]

        tools_compact: List[Dict[str, Any]] = []
        for ti in vis_tools:
            t_status = ti.status or "upcoming"
            st_code = 2 if t_status == "completed" else (1 if t_status in ("active", "waiting_tool") else 0)
            tools_compact.append(
                {
                    "t": f"T{ti.tool_number}",
                    "name": (ti.tool_name or "")[:30],
                    "eta": _format_mm_ss(ti.scaled_remaining_sec),
                    "st": st_code,
                }
            )

        tc_t = ntc.next_tool_number
        job_title_str = job.title or ""
        if not job_title_str and job.filename:
            job_title_str = clean_job_title(None, fallback_filename=job.filename)

        with self._lock:
            jog_ok_flag = self._can_manual_jog_locked()

        dev_low = str(device or "").strip().lower()
        fallback_fw = EXPECTED_FIRMWARE_VERSIONS.get(dev_low, EXPECTED_FIRMWARE_VERSION)
        expected_fw = (
            get_expected_firmware_version(dev_low, fallback=fallback_fw)
            if dev_low
            else EXPECTED_FIRMWARE_VERSION
        )
        sp = st.scheduled_pause
        summary: Dict[str, Any] = {
            "m": is_conn,
            "st": state_str,
            "jog_ok": jog_ok_flag,
            "fw": expected_fw,
            "auto_blow": bool(mach.blowing_mode),
            "light_on": mach.light_on,
            "t": max(0, mach.active_tool),
            "tt": job.tool_count,
            "t_name": (job.active_tool_name or "")[:34],
            "rpm": int(round(mach.rpm)),
            "fmm": int(round(mach.feed_cur)),
            "ov": int(round(mach.feed_override_pct or 100.0)),
            "sov": int(round(mach.spindle_override_pct or 100.0)),
            "pct": int(round(job.overall_pct)),
            "elap": int(round(mach.elapsed_sec)),
            "rem": int(round(job.scaled_remaining_sec or 0.0)),
            "job": job_title_str[:34],
            "op": (job.current_op_name or "")[:30],
            "tc_wait": ntc.waiting_now or state_str.lower() == "tool",
            "tc_has": ntc.has_upcoming,
            "tc_eta": max(0, int(round(ntc.eta_sec))) if ntc.eta_sec is not None else 0,
            "tc_t": tc_t if tc_t is not None else 0,
            "tc_name": (ntc.next_tool_name or "")[:28],
            "tc_left": ntc.remaining_tool_changes,
            "wx": wx,
            "wy": wy,
            "wz": wz,
            "stock_d": round(job.stock_diameter_mm or 40.0, 1),
            "xfer": bool(st.sd_transfer.active),
            "tools": tools_compact,
            "ops": ops_compact,
        }
        # Omit false/inactive scheduled-pause keys to preserve strict <1200 B ESP32 SRAM budget
        if sp.has_upcoming:
            summary["sp_has"] = True
            summary["sp_eta"] = max(0, int(round(sp.eta_sec))) if sp.eta_sec is not None else 0
            if sp.next_segment_index is not None:
                summary["sp_seg"] = int(sp.next_segment_index)
        if sp.current_op_armed:
            summary["sp_cur"] = True
        if sp.current_op_eligible:
            summary["sp_cur_ok"] = True
        if sp.triggered_now:
            summary["sp_wait"] = True
            if sp.triggered_segment_index is not None:
                summary["sp_seg"] = int(sp.triggered_segment_index)
        if sp.has_upcoming or sp.triggered_now:
            sp_label = sp.triggered_segment_name if sp.triggered_now else sp.next_segment_name
            if sp_label:
                summary["sp_op"] = str(sp_label)[:24]
        if st.sd_transfer.active:
            xfer = st.sd_transfer
            summary["xfer_dir"] = "ul" if xfer.direction == "upload" else "dl"
            summary["xfer_pct"] = int(round(xfer.pct))
            summary["xfer_file"] = (xfer.filename or "")[:28]
            summary["xfer_stage"] = (xfer.stage or ("uploading" if xfer.direction == "upload" else "downloading"))[:16]
            summary["xfer_done"] = int(xfer.bytes_downloaded)
            summary["xfer_tot"] = int(xfer.bytes_total)

        # Guarantee compact payload stays strictly under 1200 bytes (even with spaced JSON) for ESP32 SRAM buffers
        while len(json.dumps(summary).encode("utf-8")) >= 1180 and len(summary["ops"]) > 4:
            summary["ops"].pop()
        while len(json.dumps(summary).encode("utf-8")) >= 1180 and len(summary["tools"]) > 3:
            summary["tools"].pop()
        while len(json.dumps(summary).encode("utf-8")) >= 1180 and len(summary["ops"]) > 2:
            summary["ops"].pop()
        if len(json.dumps(summary).encode("utf-8")) >= 1180 and "sp_op" in summary:
            summary.pop("sp_op", None)
        return summary


MONITOR_SERVICE = MonitorService(start_discovery=True)
