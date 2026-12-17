from __future__ import annotations

import base64
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import zipfile
import zlib

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
import numpy as np

from ..core.camera import (
    DEFAULT_ROI_RECT as _CAM_DEFAULT_ROI_RECT,
    Z1CameraManager,
    decode_and_process_rgb,
)
from ..core.models import (
    JobProgress,
    MachineTelemetry,
    MonitorStatus,
    NextToolChange,
    ScheduledPauseInfo,
    SdTransferProgress,
    SegmentProgress,
    SleepRenderContext,
    ToolStageProgress,
    collapse_segments_to_tool_stages,
)
from ..core.router import (
    _call_detect_lan_ip as _core_detect_lan_ip,
    resolve_lan_base_url,
    resolve_lan_host_and_port,
)
from ..core.service import MONITOR_SERVICE, MonitorService, detect_lan_ip
from .touch_layout import (
    BASE_HEIGHT as _LAYOUT_BASE_HEIGHT,
    BASE_WIDTH as _LAYOUT_BASE_WIDTH,
    CAMERA_BUTTON_RECTS as _LAYOUT_CAMERA_BUTTON_RECTS,
    CAMERA_GLARE_RECT as _LAYOUT_CAMERA_GLARE_RECT,
    CAMERA_MODE_RECT as _LAYOUT_CAMERA_MODE_RECT,
    CAMERA_REFRESH_RECT as _LAYOUT_CAMERA_REFRESH_RECT,
    CAMERA_VIEWPORT_RECT as _LAYOUT_CAMERA_VIEWPORT_RECT,
    CAMERA_ZOOM_RECT as _LAYOUT_CAMERA_ZOOM_RECT,
    CONTROL_ABORT_RECT as _LAYOUT_CONTROL_ABORT_RECT,
    CONTROL_BUTTON_RECTS as _LAYOUT_CONTROL_BUTTON_RECTS,
    CONTROL_FEED_DEC_RECT as _LAYOUT_CONTROL_FEED_DEC_RECT,
    CONTROL_FEED_INC_RECT as _LAYOUT_CONTROL_FEED_INC_RECT,
    CONTROL_FEED_RESET_RECT as _LAYOUT_CONTROL_FEED_RESET_RECT,
    CONTROL_HOLD_RECT as _LAYOUT_CONTROL_HOLD_RECT,
    CONTROL_JOG_RECT as _LAYOUT_CONTROL_JOG_RECT,
    CONTROL_SPEED_DEC_RECT as _LAYOUT_CONTROL_SPEED_DEC_RECT,
    CONTROL_SPEED_INC_RECT as _LAYOUT_CONTROL_SPEED_INC_RECT,
    CONTROL_SPEED_RESET_RECT as _LAYOUT_CONTROL_SPEED_RESET_RECT,
    CONTROL_UNLOCK_RECT as _LAYOUT_CONTROL_UNLOCK_RECT,
    HEADER_BATTERY_RECT as _LAYOUT_HEADER_BATTERY_RECT,
    HEADER_GRIP_RECT as _LAYOUT_HEADER_GRIP_RECT,
    HEADER_OFFLINE_RECT as _LAYOUT_HEADER_OFFLINE_RECT,
    PREVIEW_CROSSHAIR_RECT as _LAYOUT_PREVIEW_CROSSHAIR_RECT,
    TAB_IDS as _LAYOUT_TAB_IDS,
    TAB_LABELS as _LAYOUT_TAB_LABELS,
    TAB_X as _LAYOUT_TAB_X,
)

_ORIG_DETECT_LAN_IP = detect_lan_ip

EINK_WIDTH = _LAYOUT_BASE_WIDTH
EINK_HEIGHT = _LAYOUT_BASE_HEIGHT
EINK_RAW_BYTES = (EINK_WIDTH * EINK_HEIGHT) // 8  # 48,000 bytes

VALID_EINK_VIEWS = _LAYOUT_TAB_IDS
TAB_X: Tuple[int, ...] = _LAYOUT_TAB_X
TAB_LABELS: Tuple[str, ...] = _LAYOUT_TAB_LABELS

# Shared pixel geometry sourced from `z1_monitor/displays/touch_layout.py`
HEADER_BATTERY_RECT: Tuple[int, int, int, int] = _LAYOUT_HEADER_BATTERY_RECT.as_tuple()
HEADER_OFFLINE_RECT: Tuple[int, int, int, int] = _LAYOUT_HEADER_OFFLINE_RECT.as_tuple()
HEADER_GRIP_RECT: Tuple[int, int, int, int] = _LAYOUT_HEADER_GRIP_RECT.as_tuple()
PREVIEW_CROSSHAIR_RECT: Tuple[int, int, int, int] = _LAYOUT_PREVIEW_CROSSHAIR_RECT.as_tuple()
CAMERA_VIEWPORT_RECT: Tuple[int, int, int, int] = _LAYOUT_CAMERA_VIEWPORT_RECT.as_tuple()
CAMERA_ZOOM_RECT: Tuple[int, int, int, int] = _LAYOUT_CAMERA_ZOOM_RECT.as_tuple()
CAMERA_GLARE_RECT: Tuple[int, int, int, int] = _LAYOUT_CAMERA_GLARE_RECT.as_tuple()
CAMERA_MODE_RECT: Tuple[int, int, int, int] = _LAYOUT_CAMERA_MODE_RECT.as_tuple()
CAMERA_REFRESH_RECT: Tuple[int, int, int, int] = _LAYOUT_CAMERA_REFRESH_RECT.as_tuple()
CAMERA_BUTTON_RECTS: Tuple[Tuple[int, int, int, int], ...] = tuple(
    r.as_tuple() for r in _LAYOUT_CAMERA_BUTTON_RECTS
)
CONTROL_HOLD_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_HOLD_RECT.as_tuple()
CONTROL_ABORT_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_ABORT_RECT.as_tuple()
CONTROL_FEED_DEC_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_FEED_DEC_RECT.as_tuple()
CONTROL_FEED_RESET_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_FEED_RESET_RECT.as_tuple()
CONTROL_FEED_INC_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_FEED_INC_RECT.as_tuple()
CONTROL_SPEED_DEC_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_SPEED_DEC_RECT.as_tuple()
CONTROL_SPEED_RESET_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_SPEED_RESET_RECT.as_tuple()
CONTROL_SPEED_INC_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_SPEED_INC_RECT.as_tuple()
CONTROL_JOG_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_JOG_RECT.as_tuple()
CONTROL_UNLOCK_RECT: Tuple[int, int, int, int] = _LAYOUT_CONTROL_UNLOCK_RECT.as_tuple()
CONTROL_BUTTON_RECTS: Tuple[Tuple[int, int, int, int], ...] = tuple(
    r.as_tuple() for r in _LAYOUT_CONTROL_BUTTON_RECTS
)

_GCODE_EXT_STRIP_RE = re.compile(r"\.(?:nc|gcode|ngc|tap|cnc)$", re.IGNORECASE)
_LEADING_T_BADGE_STRIP_RE = re.compile(r"^(?:\[\s*T\d+\s*\]\s*)+", re.IGNORECASE)
_LEADING_NOW_STRIP_RE = re.compile(r"^NOW\s*:\s*", re.IGNORECASE)

# 8x8 Bayer ordered dither threshold matrix normalized to (0..1)
_BAYER_8X8 = (
    np.array(
        [
            [0, 32, 8, 40, 2, 34, 10, 42],
            [48, 16, 56, 24, 50, 18, 58, 26],
            [12, 44, 4, 36, 14, 46, 6, 38],
            [60, 28, 52, 20, 62, 30, 54, 22],
            [3, 35, 11, 43, 1, 33, 9, 41],
            [51, 19, 59, 27, 49, 17, 57, 25],
            [15, 47, 7, 39, 13, 45, 5, 37],
            [63, 31, 55, 23, 61, 29, 53, 21],
        ],
        dtype=np.float32,
    )
    + 0.5
) / 64.0

# Small LRU cache for decoded grayscale `.nc` PNG thumbnails: key -> float32 (H, W) in [0, 1]
_THUMB_CACHE: "OrderedDict[Tuple[int, str, str], np.ndarray]" = OrderedDict()
_THUMB_CACHE_MAX = 6

# Periodic 1-bit Bayer-dithered camera cache for E-Ink `view="camera"`:
# key = (id(cam), width, height, zoom_flag, glare_flag) -> (frame_seq, updated_mono, bitmap_01)
_EINK_CAM_CACHE_LOCK = threading.Lock()
_EINK_CAM_CACHE: "OrderedDict[Tuple[int, int, int, int, int], Tuple[int, float, np.ndarray]]" = OrderedDict()
_EINK_CAM_CACHE_MAX = 12
_EINK_CAM_CACHE_REFRESH_SEC = 2.5
_EINK_CAM_COLD_WAIT_SEC = 2.5
_EINK_CAM_COOLDOWN_SEC = 180.0
_EINK_CAM_TARGET_W = 492
_EINK_CAM_TARGET_H = 368

# Custom 15x15 1-bit top-bar override icons (white-on-black header)
# 1. Feed Override: 4-way Move cross icon (vertical + horizontal shafts + N/S/E/W arrowheads)
_ICON_FEED_MOVE_15X15 = np.array(
    [
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0],
        [0, 1, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 1, 0],
        [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
        [0, 1, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 1, 0],
        [0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
    ],
    dtype=bool,
)

# 2. Speed Override: Vertical spindle shaft (`|`) with curved rotation arrow around it
_ICON_SPEED_SPINDLE_15X15 = np.array(
    [
        [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 1, 1, 1, 0, 1, 0, 1, 1, 1, 0, 0, 0],
        [0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0],
        [0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0],
        [0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 1, 1, 1, 1],
        [0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 1, 0],
        [0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0],
        [0, 0, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
    ],
    dtype=bool,
)

# Crisp 5x7 ASCII + custom CNC icon glyphs (each row is 5-bit int, MSB on left: 0b10000 = col 0)
_FONT_5X7: Dict[str, Tuple[int, int, int, int, int, int, int]] = {
    "\x01": (0b00000, 0b00001, 0b00010, 0b10100, 0b01000, 0b00000, 0b00000),
    "\x02": (0b10000, 0b11000, 0b11100, 0b11110, 0b11100, 0b11000, 0b10000),
    "\x03": (0b11111, 0b01010, 0b00100, 0b00100, 0b01010, 0b11111, 0b00000),
    "\x04": (0b01110, 0b10011, 0b11110, 0b00100, 0b01000, 0b10000, 0b00000),
    " ": (0, 0, 0, 0, 0, 0, 0),
    "!": (0x04, 0x04, 0x04, 0x04, 0x04, 0x00, 0x04),
    '"': (0x0A, 0x0A, 0x0A, 0x00, 0x00, 0x00, 0x00),
    "#": (0x0A, 0x0A, 0x1F, 0x0A, 0x1F, 0x0A, 0x0A),
    "$": (0x04, 0x0F, 0x14, 0x0E, 0x05, 0x1E, 0x04),
    "%": (0x18, 0x19, 0x02, 0x04, 0x08, 0x13, 0x03),
    "&": (0x0C, 0x12, 0x14, 0x08, 0x15, 0x12, 0x0D),
    "'": (0x04, 0x04, 0x08, 0x00, 0x00, 0x00, 0x00),
    "(": (0x02, 0x04, 0x08, 0x08, 0x08, 0x04, 0x02),
    ")": (0x08, 0x04, 0x02, 0x02, 0x02, 0x04, 0x08),
    "*": (0x00, 0x04, 0x15, 0x0E, 0x15, 0x04, 0x00),
    "+": (0x00, 0x04, 0x04, 0x1F, 0x04, 0x04, 0x00),
    ",": (0x00, 0x00, 0x00, 0x00, 0x06, 0x04, 0x08),
    "-": (0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00),
    ".": (0x00, 0x00, 0x00, 0x00, 0x00, 0x06, 0x06),
    "/": (0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x00),
    "0": (0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E),
    "1": (0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "2": (0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F),
    "3": (0x1F, 0x02, 0x04, 0x06, 0x01, 0x11, 0x0E),
    "4": (0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02),
    "5": (0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E),
    "6": (0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E),
    "7": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08),
    "8": (0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E),
    "9": (0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C),
    ":": (0x00, 0x06, 0x06, 0x00, 0x06, 0x06, 0x00),
    ";": (0x00, 0x06, 0x06, 0x00, 0x06, 0x04, 0x08),
    "<": (0x02, 0x04, 0x08, 0x10, 0x08, 0x04, 0x02),
    "=": (0x00, 0x00, 0x1F, 0x00, 0x1F, 0x00, 0x00),
    ">": (0x08, 0x04, 0x02, 0x01, 0x02, 0x04, 0x08),
    "?": (0x0E, 0x11, 0x01, 0x06, 0x04, 0x00, 0x04),
    "@": (0x0E, 0x11, 0x17, 0x15, 0x17, 0x10, 0x0E),
    "A": (0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "B": (0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E),
    "C": (0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E),
    "D": (0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E),
    "E": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F),
    "F": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10),
    "G": (0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F),
    "H": (0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "I": (0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "J": (0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C),
    "K": (0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11),
    "L": (0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F),
    "M": (0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11),
    "N": (0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11),
    "O": (0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E),
    "P": (0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10),
    "Q": (0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D),
    "R": (0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11),
    "S": (0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E),
    "T": (0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04),
    "U": (0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E),
    "V": (0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04),
    "W": (0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11),
    "X": (0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11),
    "Y": (0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04),
    "Z": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F),
    "[": (0x0E, 0x08, 0x08, 0x08, 0x08, 0x08, 0x0E),
    "\\": (0x00, 0x10, 0x08, 0x04, 0x02, 0x01, 0x00),
    "]": (0x0E, 0x02, 0x02, 0x02, 0x02, 0x02, 0x0E),
    "^": (0x04, 0x0A, 0x11, 0x00, 0x00, 0x00, 0x00),
    "_": (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1F),
    "`": (0x08, 0x04, 0x02, 0x00, 0x00, 0x00, 0x00),
    "a": (0x00, 0x00, 0x0E, 0x01, 0x0F, 0x11, 0x0F),
    "b": (0x10, 0x10, 0x1E, 0x11, 0x11, 0x11, 0x1E),
    "c": (0x00, 0x00, 0x0E, 0x10, 0x10, 0x11, 0x0E),
    "d": (0x01, 0x01, 0x0F, 0x11, 0x11, 0x11, 0x0F),
    "e": (0x00, 0x00, 0x0E, 0x11, 0x1F, 0x10, 0x0E),
    "f": (0x06, 0x09, 0x08, 0x1C, 0x08, 0x08, 0x08),
    "g": (0x00, 0x0F, 0x11, 0x11, 0x0F, 0x01, 0x0E),
    "h": (0x10, 0x10, 0x1E, 0x11, 0x11, 0x11, 0x11),
    "i": (0x04, 0x00, 0x0C, 0x04, 0x04, 0x04, 0x0E),
    "j": (0x02, 0x00, 0x06, 0x02, 0x02, 0x12, 0x0C),
    "k": (0x10, 0x10, 0x12, 0x14, 0x18, 0x14, 0x12),
    "l": (0x0C, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "m": (0x00, 0x00, 0x1A, 0x15, 0x15, 0x11, 0x11),
    "n": (0x00, 0x00, 0x1E, 0x11, 0x11, 0x11, 0x11),
    "o": (0x00, 0x00, 0x0E, 0x11, 0x11, 0x11, 0x0E),
    "p": (0x00, 0x00, 0x1E, 0x11, 0x1E, 0x10, 0x10),
    "q": (0x00, 0x00, 0x0F, 0x11, 0x0F, 0x01, 0x01),
    "r": (0x00, 0x00, 0x16, 0x19, 0x10, 0x10, 0x10),
    "s": (0x00, 0x00, 0x0F, 0x10, 0x0E, 0x01, 0x1E),
    "t": (0x08, 0x08, 0x1C, 0x08, 0x08, 0x09, 0x06),
    "u": (0x00, 0x00, 0x11, 0x11, 0x11, 0x13, 0x0D),
    "v": (0x00, 0x00, 0x11, 0x11, 0x11, 0x0A, 0x04),
    "w": (0x00, 0x00, 0x11, 0x11, 0x15, 0x15, 0x0A),
    "x": (0x00, 0x00, 0x11, 0x0A, 0x04, 0x0A, 0x11),
    "y": (0x00, 0x00, 0x11, 0x11, 0x0F, 0x01, 0x0E),
    "z": (0x00, 0x00, 0x1F, 0x02, 0x04, 0x08, 0x1F),
    "{": (0x02, 0x04, 0x04, 0x08, 0x04, 0x04, 0x02),
    "|": (0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04),
    "}": (0x08, 0x04, 0x04, 0x02, 0x04, 0x04, 0x08),
    "~": (0x00, 0x00, 0x08, 0x15, 0x02, 0x00, 0x00),
    "°": (0x0C, 0x12, 0x0C, 0x00, 0x00, 0x00, 0x00),
}

# Pre-bake 7x5 bool matrices AND intermediate 10x7 (`1.5x`) matrices for multi-line fitting
_GLYPH_MATRICES: Dict[str, np.ndarray] = {}
_GLYPH_MATRICES_7X10: Dict[str, np.ndarray] = {}
_ROW_MAP_10 = np.array([0, 0, 1, 2, 3, 3, 4, 5, 6, 6], dtype=np.int32)
_COL_MAP_7 = np.array([0, 1, 1, 2, 3, 3, 4], dtype=np.int32)

for _ch, _rows in _FONT_5X7.items():
    _mat = np.zeros((7, 5), dtype=bool)
    for _r, _bits in enumerate(_rows):
        for _c in range(5):
            if _bits & (1 << (4 - _c)):
                _mat[_r, _c] = True
    _GLYPH_MATRICES[_ch] = _mat
    _GLYPH_MATRICES_7X10[_ch] = _mat[_ROW_MAP_10[:, None], _COL_MAP_7[None, :]]

# True superscript hollow ring for '°' in 7x10 (ink strictly in upper rows 0..3, rows 4..9 empty)
_GLYPH_MATRICES_7X10["°"] = np.array(
    [
        [0, 0, 1, 1, 0, 0, 0],
        [0, 1, 0, 0, 1, 0, 0],
        [0, 1, 0, 0, 1, 0, 0],
        [0, 0, 1, 1, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0],
    ],
    dtype=bool,
)

_UNICODE_ICON_MAP = {
    "✓": "\x01",
    "✔": "\x01",
    "▶": "\x02",
    "►": "\x02",
    "⏳": "\x03",
    "🔧": "\x04",
    "º": "°",
    "˚": "°",
    "×": "x",
    "—": "-",
    "–": "-",
    "·": ".",
    "→": ">",
    "Ø": "D",
    "ø": "d",
}


def normalize_eink_view(view: Optional[str]) -> str:
    """
    Resolve canonical 7-view slug (`overview`, `clock`, `tools`, `ops`, `preview`, `camera`, `control`),
    preserving legacy aliases: `checklist -> tools`, `xymap -> preview`, `cam/video -> camera`, `actions -> control`.
    """
    v = str(view or "overview").strip().lower()
    if v in ("clock", "big_clock", "bigclock", "1"):
        return "clock"
    if v in ("tools", "checklist", "tool_sheet", "toolsheet", "2"):
        return "tools"
    if v in ("ops", "operations", "3"):
        return "ops"
    if v in ("preview", "xymap", "xy", "coin_xy", "coinxy", "4"):
        return "preview"
    if v in ("camera", "cam", "video", "5"):
        return "camera"
    if v in ("control", "actions", "device", "6"):
        return "control"
    return "overview"


def _clean_display_title(raw_title: Optional[str], fallback_filename: Optional[str] = None) -> str:
    s = str(raw_title or "").strip()
    if not s and fallback_filename:
        base = str(fallback_filename).replace("\\", "/").split("/")[-1].strip()
        s = base
    while s and _GCODE_EXT_STRIP_RE.search(s):
        s = _GCODE_EXT_STRIP_RE.sub("", s).strip()
    return s or "No Job"


def _clean_op_display(raw_op: Optional[str], fallback: str = "Machining") -> str:
    s = str(raw_op or "").strip()
    s = _LEADING_NOW_STRIP_RE.sub("", s).strip()
    s = _LEADING_T_BADGE_STRIP_RE.sub("", s).strip()
    while s and _GCODE_EXT_STRIP_RE.search(s):
        s = _GCODE_EXT_STRIP_RE.sub("", s).strip()
    return s or fallback


def _normalize_text(text: str) -> str:
    out: List[str] = []
    for ch in str(text or ""):
        if ch in _GLYPH_MATRICES:
            out.append(ch)
        elif ch in _UNICODE_ICON_MAP:
            out.append(_UNICODE_ICON_MAP[ch])
        elif ch.upper() in _GLYPH_MATRICES:
            out.append(ch.upper())
        else:
            out.append(" ")
    return "".join(out)


def _measure_text(
    text: str,
    scale: int = 1,
    spacing: int = 1,
    medium_7x10: bool = False,
    bold: bool = False,
) -> int:
    norm = _normalize_text(text)
    if not norm:
        return 0
    bold_pad = (2 if (not medium_7x10 and scale >= 8) else 1) if bold else 0
    if medium_7x10:
        step = 7 + spacing
        return len(norm) * step - spacing + bold_pad
    step = (5 + spacing) * scale
    return len(norm) * step - (spacing * scale) + bold_pad


def _truncate_to_px(
    text: str,
    max_px: int,
    scale: int = 1,
    spacing: int = 1,
    medium_7x10: bool = False,
    bold: bool = False,
) -> str:
    norm = _normalize_text(text)
    if _measure_text(norm, scale=scale, spacing=spacing, medium_7x10=medium_7x10, bold=bold) <= max_px:
        return norm
    bold_pad = (2 if (not medium_7x10 and scale >= 8) else 1) if bold else 0
    eff_max = max(1, int(max_px) - bold_pad)
    if medium_7x10:
        step = 7 + spacing
        max_chars = max(1, (eff_max + spacing) // max(1, step))
    else:
        step = (5 + spacing) * scale
        max_chars = max(1, (eff_max + spacing * scale) // max(1, step))
    if max_chars <= 3:
        return norm[:max_chars]
    return norm[: max_chars - 2] + ".."


def _split_wrap_tokens(text: str) -> List[str]:
    norm = _normalize_text(text).strip()
    if not norm:
        return []
    words = norm.split()
    tokens: List[str] = []
    for w in words:
        if len(w) <= 18:
            tokens.append(w)
            continue
        # Allow breaking long CNC tool geometry strings cleanly after `*`, `/`, `-`
        parts = re.findall(r"[^*/-]+(?:[*/-]+|$)", w)
        tokens.extend(p for p in parts if p)
    return tokens


def _wrap_text_lines(
    text: str,
    max_px: int,
    scale: int = 2,
    spacing: int = 1,
    max_lines: int = 2,
    medium_7x10: bool = False,
    bold: bool = False,
) -> Tuple[List[str], bool]:
    """Word-wrap `text` into up to `max_lines` lines; returns `(lines, truncated)`."""
    tokens = _split_wrap_tokens(text)
    if not tokens:
        return [], False

    lines: List[str] = []
    cur = ""
    truncated = False

    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        sep = "" if (not cur or cur.endswith(("*", "/", "-"))) else " "
        cand = f"{cur}{sep}{tok}" if cur else tok
        if _measure_text(cand, scale=scale, spacing=spacing, medium_7x10=medium_7x10, bold=bold) <= max_px:
            cur = cand
            idx += 1
            continue

        if not cur:
            # Single token wider than max_px
            if len(lines) + 1 >= max_lines:
                lines.append(
                    _truncate_to_px(
                        tok, max_px, scale=scale, spacing=spacing, medium_7x10=medium_7x10, bold=bold
                    )
                )
                truncated = True
                return lines, truncated
            # Slice prefix that fits on current line
            bold_pad = (2 if (not medium_7x10 and scale >= 8) else 1) if bold else 0
            eff_max = max(1, int(max_px) - bold_pad)
            step = (7 + spacing) if medium_7x10 else ((5 + spacing) * scale)
            n_fit = max(1, eff_max // max(1, step))
            lines.append(tok[:n_fit])
            tokens[idx] = tok[n_fit:]
            continue

        if len(lines) + 1 >= max_lines:
            rem_text = cur + " " + " ".join(tokens[idx:])
            lines.append(
                _truncate_to_px(
                    rem_text, max_px, scale=scale, spacing=spacing, medium_7x10=medium_7x10, bold=bold
                )
            )
            truncated = True
            return lines, truncated

        lines.append(cur)
        cur = ""

    if cur:
        lines.append(cur)
    return lines[:max_lines], truncated


def _draw_rect(
    canvas: np.ndarray,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    color: int = 0,
    thickness: int = 0,
) -> None:
    """Draw filled (`thickness<=0`) or outlined (`thickness>0`) rectangle (`0=black`, `1=white`)."""
    h, w = canvas.shape
    xa = max(0, min(w, int(x0)))
    xb = max(0, min(w, int(x1)))
    ya = max(0, min(h, int(y0)))
    yb = max(0, min(h, int(y1)))
    if xb <= xa or yb <= ya:
        return
    if thickness <= 0:
        canvas[ya:yb, xa:xb] = color
    else:
        t = int(thickness)
        canvas[ya : min(yb, ya + t), xa:xb] = color
        canvas[max(ya, yb - t) : yb, xa:xb] = color
        canvas[ya:yb, xa : min(xb, xa + t)] = color
        canvas[ya:yb, max(xa, xb - t) : xb] = color


def _draw_hatched_rect(
    canvas: np.ndarray,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    period: int = 4,
) -> None:
    """Anti-flicker geometric 45-degree diagonal hatch (`0=black` stripes on `1=white`)."""
    h, w = canvas.shape
    xa = max(0, min(w, int(x0)))
    xb = max(0, min(w, int(x1)))
    ya = max(0, min(h, int(y0)))
    yb = max(0, min(h, int(y1)))
    if xb <= xa or yb <= ya:
        return
    yy, xx = np.ogrid[ya:yb, xa:xb]
    mask = ((xx + yy) % period) == 0
    sub = canvas[ya:yb, xa:xb]
    sub[mask] = 0


def _draw_circle_outline(
    canvas: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
    thickness: int = 2,
    color: int = 0,
) -> None:
    if radius <= 0:
        return
    h, w = canvas.shape
    x0 = max(0, cx - radius - thickness)
    x1 = min(w, cx + radius + thickness + 1)
    y0 = max(0, cy - radius - thickness)
    y1 = min(h, cy + radius + thickness + 1)
    if x1 <= x0 or y1 <= y0:
        return
    yy, xx = np.ogrid[y0:y1, x0:x1]
    dist = np.hypot(xx - cx, yy - cy)
    ring = (dist >= max(0.0, radius - thickness + 0.35)) & (dist <= radius + 0.65)
    sub = canvas[y0:y1, x0:x1]
    sub[ring] = color


def _draw_dot(canvas: np.ndarray, cx: int, cy: int, radius: int = 4, color: int = 0) -> None:
    """Draw a crisp filled circular dot `●` (`color=0` black, `color=1` white)."""
    if radius <= 0:
        return
    h, w = canvas.shape
    x0 = max(0, cx - radius - 1)
    x1 = min(w, cx + radius + 2)
    y0 = max(0, cy - radius - 1)
    y1 = min(h, cy + radius + 2)
    if x1 <= x0 or y1 <= y0:
        return
    yy, xx = np.ogrid[y0:y1, x0:x1]
    mask = ((xx - cx) ** 2 + (yy - cy) ** 2) <= ((radius + 0.35) ** 2)
    sub = canvas[y0:y1, x0:x1]
    sub[mask] = color


def _blit_icon_mask(canvas: np.ndarray, x: int, y: int, mask: np.ndarray, color: int = 1) -> None:
    ih, iw = mask.shape
    h, w = canvas.shape
    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(w, x + iw)
    y1 = min(h, y + ih)
    if x1 <= x0 or y1 <= y0:
        return
    sub_mask = mask[y0 - y : y1 - y, x0 - x : x1 - x]
    sub_canvas = canvas[y0:y1, x0:x1]
    sub_canvas[sub_mask] = color


def _draw_text(
    canvas: np.ndarray,
    x: int,
    y: int,
    text: str,
    scale: int = 1,
    color: int = 0,
    bold: bool = False,
    spacing: int = 1,
    align: str = "left",
    grey: bool = False,
    medium_7x10: bool = False,
) -> int:
    """
    Render bitmap text onto `canvas`. When `grey=True`, applies a 1-bit checkerboard
    stipple mask (`(px + py) % 2 == 0`) so completed items appear cleanly greyed out.
    """
    norm = _normalize_text(text)
    if not norm:
        return x
    total_w = _measure_text(norm, scale=scale, spacing=spacing, medium_7x10=medium_7x10)
    if align == "right":
        cur_x = int(x - total_w)
    elif align == "center":
        cur_x = int(x - total_w // 2)
    else:
        cur_x = int(x)

    h, w = canvas.shape
    if medium_7x10:
        gh = 10
        gw = 7
        step = 7 + spacing
        bold_offsets = (0, 1) if (bold and not grey) else (0,)
    else:
        gh = 7 * scale
        gw = 5 * scale
        step = (5 + spacing) * scale
        bold_offsets = (0, 1, 2) if (bold and not grey and scale >= 8) else ((0, 1) if (bold and not grey) else (0,))

    for ch in norm:
        mat = _GLYPH_MATRICES_7X10.get(ch) if medium_7x10 else _GLYPH_MATRICES.get(ch)
        if mat is not None and cur_x + gw + 2 > 0 and cur_x < w and y + gh > 0 and y < h:
            scaled = mat if (medium_7x10 or scale == 1) else np.repeat(np.repeat(mat, scale, axis=0), scale, axis=1)
            ch_bold_offsets = (0,) if (ch == "°" and not medium_7x10 and scale == 1) else bold_offsets
            for dx_bold in ch_bold_offsets:
                bx0 = cur_x + dx_bold
                bx1 = bx0 + gw
                by0 = y
                by1 = y + gh
                cx0 = max(0, bx0)
                cy0 = max(0, by0)
                cx1 = min(w, bx1)
                cy1 = min(h, by1)
                if cx1 > cx0 and cy1 > cy0:
                    sub_mask = scaled[cy0 - by0 : cy1 - by0, cx0 - bx0 : cx1 - bx0]
                    if grey:
                        yy, xx = np.ogrid[cy0:cy1, cx0:cx1]
                        draw_mask = sub_mask & (((xx + yy) & 1) == 0)
                    else:
                        draw_mask = sub_mask
                    sub_canvas = canvas[cy0:cy1, cx0:cx1]
                    sub_canvas[draw_mask] = color
        cur_x += step
    return cur_x


def _draw_wrapped_fit(
    canvas: np.ndarray,
    x: int,
    y: int,
    text: str,
    max_px: int,
    max_lines: int = 2,
    preferred_scale: int = 2,
    color: int = 0,
    bold: bool = False,
    grey: bool = False,
    align: str = "left",
) -> int:
    """
    Draw `text` word-wrapped up to `max_lines`, automatically stepping down from
    `scale=2` (`10x14`) -> intermediate `7x10` -> `scale=1` (`5x7`) if needed so full
    tool names and operation names fit cleanly without getting cut off.
    Returns the next `y` coordinate below the rendered lines.
    """
    eff_bold = bold and not grey
    lines, trunc = _wrap_text_lines(
        text, max_px=max_px, scale=preferred_scale, max_lines=max_lines, bold=eff_bold
    )
    use_medium = False
    use_scale = preferred_scale
    line_step = 7 * preferred_scale + 4

    if trunc and preferred_scale >= 2:
        med_lines, med_trunc = _wrap_text_lines(
            text, max_px=max_px, scale=1, max_lines=max_lines, medium_7x10=True, bold=eff_bold
        )
        if not med_trunc or len("".join(med_lines)) > len("".join(lines)):
            lines = med_lines
            trunc = med_trunc
            use_medium = True
            use_scale = 1
            line_step = 13

        if trunc:
            s1_lines, _ = _wrap_text_lines(
                text, max_px=max_px, scale=1, max_lines=max_lines, medium_7x10=False, bold=eff_bold
            )
            if len("".join(s1_lines)) > len("".join(lines)):
                lines = s1_lines
                use_medium = False
                use_scale = 1
                line_step = 10

    cur_y = y
    for ln in lines:
        _draw_text(
            canvas,
            x,
            cur_y,
            ln,
            scale=use_scale,
            color=color,
            bold=bold,
            align=align,
            grey=grey,
            medium_7x10=use_medium,
        )
        cur_y += line_step
    return cur_y


def format_duration_clock(seconds: Optional[float]) -> str:
    if seconds is None:
        return "--:--"
    s = max(0, int(round(float(seconds))))
    hrs = s // 3600
    mins = (s % 3600) // 60
    secs = s % 60
    if hrs > 0:
        return f"{hrs:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


# ----------------------------------------------------------------------------
# Pure-NumPy + zlib PNG Decoder (RFC 2083 Filters 0..4, Zero Pillow Dependency)
# ----------------------------------------------------------------------------
def decode_png_grayscale_numpy(png_bytes: bytes) -> Optional[np.ndarray]:
    """
    Decode an 8-bit (or 1-bit) Grayscale / RGB / Palette / Gray+Alpha / RGBA PNG
    into a normalized 2D float32 luminance array in [0.0, 1.0] using ONLY NumPy + `zlib`.
    Supports all 5 PNG scanline filters (0=None, 1=Sub, 2=Up, 3=Average, 4=Paeth).
    """
    if not png_bytes or len(png_bytes) < 33 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return None

    offset = 8
    n_len = len(png_bytes)
    width = 0
    height = 0
    bit_depth = 0
    color_type = 0
    interlace = 0
    palette: Optional[np.ndarray] = None
    trns_alpha: Optional[np.ndarray] = None
    idat_parts: List[bytes] = []

    try:
        while offset + 8 <= n_len:
            c_len, c_type = struct.unpack(">I4s", png_bytes[offset : offset + 8])
            data_start = offset + 8
            data_end = data_start + c_len
            if data_end + 4 > n_len:
                break
            c_data = png_bytes[data_start:data_end]
            offset = data_end + 4

            if c_type == b"IHDR":
                if len(c_data) < 13:
                    return None
                width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(
                    ">IIBBBBB", c_data[:13]
                )
                if width <= 0 or height <= 0 or comp != 0 or filt != 0 or interlace != 0:
                    return None
            elif c_type == b"PLTE":
                if len(c_data) >= 3:
                    n_pal = len(c_data) // 3
                    palette = np.frombuffer(c_data[: n_pal * 3], dtype=np.uint8).reshape(n_pal, 3)
            elif c_type == b"tRNS":
                trns_alpha = np.frombuffer(c_data, dtype=np.uint8)
            elif c_type == b"IDAT":
                idat_parts.append(c_data)
            elif c_type == b"IEND":
                break

        if width <= 0 or height <= 0 or not idat_parts:
            return None

        raw = zlib.decompress(b"".join(idat_parts))

        if bit_depth == 1 and color_type == 0:
            row_bytes = (width + 7) // 8
            if len(raw) < height * (1 + row_bytes):
                return None
            raw_rows = np.frombuffer(raw[: height * (1 + row_bytes)], dtype=np.uint8).reshape(
                height, 1 + row_bytes
            )
            bits = np.unpackbits(raw_rows[:, 1:], axis=1, bitorder="big")[:, :width]
            return bits.astype(np.float32)

        if bit_depth != 8:
            return None

        channels_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
        if color_type not in channels_map:
            return None
        bpp = channels_map[color_type]
        stride = width * bpp
        if len(raw) < height * (1 + stride):
            return None

        recon = np.zeros((height, stride), dtype=np.uint8)
        raw_mv = memoryview(raw)

        for y in range(height):
            base = y * (1 + stride)
            ftype = raw[base]
            row_slice = raw_mv[base + 1 : base + 1 + stride]

            if ftype == 0:
                recon[y] = np.frombuffer(row_slice, dtype=np.uint8)
            elif ftype == 1:
                row_arr = np.frombuffer(row_slice, dtype=np.uint8).reshape(width, bpp)
                recon[y] = np.cumsum(row_arr, axis=0, dtype=np.uint32).astype(np.uint8).reshape(stride)
            elif ftype == 2:
                row_arr = np.frombuffer(row_slice, dtype=np.uint8)
                if y == 0:
                    recon[y] = row_arr
                else:
                    recon[y] = ((row_arr.astype(np.uint16) + recon[y - 1].astype(np.uint16)) & 0xFF).astype(
                        np.uint8
                    )
            elif ftype == 3:
                out_b = bytearray(stride)
                prev_b = recon[y - 1].tobytes() if y > 0 else bytes(stride)
                for i in range(stride):
                    a = out_b[i - bpp] if i >= bpp else 0
                    b = prev_b[i]
                    out_b[i] = (row_slice[i] + ((a + b) >> 1)) & 0xFF
                recon[y] = np.frombuffer(out_b, dtype=np.uint8)
            elif ftype == 4:
                out_b = bytearray(stride)
                prev_b = recon[y - 1].tobytes() if y > 0 else bytes(stride)
                for i in range(stride):
                    a = out_b[i - bpp] if i >= bpp else 0
                    b = prev_b[i]
                    c = prev_b[i - bpp] if i >= bpp else 0
                    p = a + b - c
                    pa = p - a if p >= a else a - p
                    pb = p - b if p >= b else b - p
                    pc = p - c if p >= c else c - p
                    pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                    out_b[i] = (row_slice[i] + pr) & 0xFF
                recon[y] = np.frombuffer(out_b, dtype=np.uint8)
            else:
                recon[y] = np.frombuffer(row_slice, dtype=np.uint8)

        if color_type == 0:
            return recon.reshape(height, width).astype(np.float32) / 255.0
        if color_type == 4:
            ga = recon.reshape(height, width, 2).astype(np.float32) / 255.0
            return ga[:, :, 0] * ga[:, :, 1] + (1.0 - ga[:, :, 1])
        if color_type == 2:
            rgb = recon.reshape(height, width, 3).astype(np.float32) / 255.0
            return 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
        if color_type == 6:
            rgba = recon.reshape(height, width, 4).astype(np.float32) / 255.0
            luma = 0.299 * rgba[:, :, 0] + 0.587 * rgba[:, :, 1] + 0.114 * rgba[:, :, 2]
            alpha = rgba[:, :, 3]
            return luma * alpha + (1.0 - alpha)
        if color_type == 3 and palette is not None:
            idx_img = np.clip(recon.reshape(height, width), 0, len(palette) - 1)
            rgb = palette[idx_img].astype(np.float32) / 255.0
            luma = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
            if trns_alpha is not None and len(trns_alpha) > 0:
                alpha_lut = np.ones(len(palette), dtype=np.float32)
                n_a = min(len(palette), len(trns_alpha))
                alpha_lut[:n_a] = trns_alpha[:n_a].astype(np.float32) / 255.0
                a_img = alpha_lut[idx_img]
                return luma * a_img + (1.0 - a_img)
            return luma
    except Exception:
        return None
    return None


def _get_job_thumbnail_luma(job: JobProgress | Mapping[str, Any]) -> Optional[np.ndarray]:
    job_model = JobProgress.ensure(job)
    data_url = (job_model.thumbnail_data_url or "").strip()
    if not data_url:
        return None
    if "," in data_url and data_url.lower().startswith("data:"):
        b64_str = data_url.split(",", 1)[1].strip()
    else:
        b64_str = data_url

    if len(b64_str) < 24:
        return None

    cache_key = (len(b64_str), b64_str[:64], b64_str[-64:])
    cached = _THUMB_CACHE.get(cache_key)
    if cached is not None:
        _THUMB_CACHE.move_to_end(cache_key)
        return cached

    try:
        png_bytes = base64.b64decode(b64_str, validate=False)
    except Exception:
        return None

    luma = decode_png_grayscale_numpy(png_bytes)
    if luma is not None:
        _THUMB_CACHE[cache_key] = luma
        while len(_THUMB_CACHE) > _THUMB_CACHE_MAX:
            _THUMB_CACHE.popitem(last=False)
    return luma


def _resolve_ordered_tools(
    status: MonitorStatus,
    segments: Sequence[SegmentProgress],
) -> List[ToolStageProgress]:
    """Return `status.tools`, or collapse consecutive `segments` by tool number if omitted."""
    if status.tools:
        return list(status.tools)
    return collapse_segments_to_tool_stages(segments)


def _resolve_active_tool_name(
    machine: MachineTelemetry,
    job: JobProgress,
    segments: Sequence[SegmentProgress],
    tools: Sequence[ToolStageProgress],
) -> str:
    explicit = (job.active_tool_name or "").strip()
    if explicit:
        return explicit
    if machine.active_tool == 0:
        return "Wireless Probe"
    for t_entry in tools:
        if t_entry.status in ("active", "waiting_tool") and t_entry.tool_name:
            return t_entry.tool_name
    cur_idx = job.current_segment_index
    if 0 <= cur_idx < len(segments) and segments[cur_idx].tool_name:
        return segments[cur_idx].tool_name
    act_t = machine.active_tool
    if act_t > 0:
        for t_entry in tools:
            if t_entry.tool_number == act_t and t_entry.tool_name:
                return t_entry.tool_name
        return f"Tool T{act_t}"
    if tools and tools[-1].tool_name:
        return tools[-1].tool_name
    return "Active Tool"


# ----------------------------------------------------------------------------
# Shared Chrome: Calm Top Header `[0..44)` + 6-Tab Touch Bar `[436..480)`
# ----------------------------------------------------------------------------
def _draw_shared_top_header(
    canvas: np.ndarray,
    mode: str,
    connected: bool,
    state_up: str,
    waiting_tool: bool,
    job_title: str,
    feed_ov: int,
    spindle_ov: int,
    bat: int = -1,
    chg: int = 0,
) -> None:
    """
    Shared 44px top header `[0..44)` across all 6 views:
      - Left (`x=14..162`, inside `HEADER_OFFLINE_RECT = [8..166)`): Status ONLY
        (`OFFLINE`, `IDLE`, `RUN`, `TOOL CHANGE`, `HOLD`, `PAUSE`, `HALT`, `ALARM`)
      - Center (`min_x >= 174`, `max_x = fd_icon_x - 16`): `job_title` (never `.nc`),
        with subtle `24x2` pull-down grip bar at `HEADER_GRIP_RECT = [388..412), y=[40..42)`
      - Right-of-center: Custom `15x15` 4-way Feed Move icon + `{feed_ov}%` (right-aligned `<= 613`)
        and Speed Spindle icon + `{spindle_ov}%` (right-aligned `694`)
      - Far-right (`HEADER_BATTERY_RECT = [706..794), y=[4..40)`): Battery icon + `{bat}%{+}`
        when `0 <= bat <= 100`, or left clean black so firmware can unconditionally stamp
        live local CW2017 battery `%` on any framebuffer (even when offline).
    """
    _draw_rect(canvas, 0, 0, EINK_WIDTH, 44, color=0)

    if mode == "disconnected" or not connected:
        status_txt = "OFFLINE"
    elif waiting_tool or state_up == "TOOL":
        status_txt = "TOOL CHANGE"
    elif state_up in ("IDLE", "RUN", "HOLD", "PAUSE", "HALT", "ALARM", "HOME", "WAIT", "SLEEP"):
        status_txt = state_up
    else:
        status_txt = state_up or "IDLE"

    status_fit = _truncate_to_px(status_txt, 148, scale=2, bold=True)
    left_end_x = _draw_text(canvas, 14, 15, status_fit, scale=2, color=1, bold=True)

    # Far-right Battery indicator inside reserved rect x=[706..794), y=[4..40)
    bat_x0, _, bat_x1, _ = HEADER_BATTERY_RECT
    if 0 <= int(bat) <= 100:
        bat_val = int(bat)
        bat_lbl = f"{bat_val}%{'+' if chg else ''}"
        bw = _measure_text(bat_lbl, scale=2, bold=True)
        bat_text_right = bat_x1 - 4  # 790
        _draw_text(canvas, bat_text_right, 15, bat_lbl, scale=2, color=1, bold=True, align="right")
        icon_x1 = bat_text_right - bw - 4
        icon_x0 = icon_x1 - 20
        if icon_x0 >= bat_x0:
            _draw_rect(canvas, icon_x0, 15, icon_x1 - 2, 29, color=1, thickness=2)
            _draw_rect(canvas, icon_x1 - 2, 19, icon_x1, 25, color=1)
            fill_px = int(round((12 * bat_val) / 100.0))
            if fill_px > 0:
                _draw_rect(canvas, icon_x0 + 3, 18, icon_x0 + 3 + fill_px, 26, color=1)

    # Overrides shifted left of Battery rect: Speed right-aligned at 694, Feed right-aligned at <= 613
    sp_right_x = 694
    sp_txt = f"{int(spindle_ov)}%"
    sp_w = _measure_text(sp_txt, scale=2, bold=True)
    _draw_text(canvas, sp_right_x, 15, sp_txt, scale=2, color=1, bold=True, align="right")
    sp_icon_x = sp_right_x - sp_w - 5 - 15
    _blit_icon_mask(canvas, sp_icon_x, 14, _ICON_SPEED_SPINDLE_15X15, color=1)

    fd_right_x = min(613, sp_icon_x - 14)
    fd_txt = f"{int(feed_ov)}%"
    fd_w = _measure_text(fd_txt, scale=2, bold=True)
    _draw_text(canvas, fd_right_x, 15, fd_txt, scale=2, color=1, bold=True, align="right")
    fd_icon_x = fd_right_x - fd_w - 5 - 15
    _blit_icon_mask(canvas, fd_icon_x, 14, _ICON_FEED_MOVE_15X15, color=1)

    # Center: Clean job_title strictly within [min_x .. max_x] (leaving left [8..166) free for offline pill)
    min_x = max(left_end_x + 16, HEADER_OFFLINE_RECT[2] + 8)
    max_x = fd_icon_x - 16
    avail_w = max(48, max_x - min_x)

    title_clean = _clean_display_title(job_title)
    if _measure_text(title_clean, scale=2, bold=True) <= avail_w:
        use_med = False
        fitted_title = title_clean
        tw = _measure_text(fitted_title, scale=2, bold=True)
        ty = 15
    elif _measure_text(title_clean, medium_7x10=True, bold=True) <= avail_w:
        use_med = True
        fitted_title = title_clean
        tw = _measure_text(fitted_title, medium_7x10=True, bold=True)
        ty = 17
    else:
        use_med = True
        fitted_title = _truncate_to_px(title_clean, avail_w, medium_7x10=True, bold=True)
        tw = _measure_text(fitted_title, medium_7x10=True, bold=True)
        ty = 17

    # Prefer screen center x=400 if it fits cleanly without overlapping either side
    ideal_left = 400 - (tw // 2)
    clamped_left = max(min_x, min(max_x - tw, ideal_left))
    _draw_text(canvas, clamped_left, ty, fitted_title, scale=2, color=1, bold=True, medium_7x10=use_med)

    # Subtle pull-down drag-handle cue for CrossPoint-style Header Quick-Settings Dropdown
    gx0, gy0, gx1, gy1 = HEADER_GRIP_RECT
    _draw_rect(canvas, gx0, gy0, gx1, gy1, color=1)


def _draw_bottom_touch_tab_bar(canvas: np.ndarray, active_tab: int) -> None:
    """
    Exact Xteink X4 Pro 7-tab bottom touch bar at `y = [436..480)` matching firmware pixel-for-pixel:
      TAB_X = [0, 114, 228, 342, 457, 571, 685, 800]
      OVERVIEW | CLOCK | TOOLS | OPS | PREVIEW | CAMERA | CONTROL
    """
    _draw_rect(canvas, 0, 436, EINK_WIDTH, EINK_HEIGHT, color=1)
    _draw_rect(canvas, 0, 436, EINK_WIDTH, 438, color=0)

    for idx, lbl in enumerate(TAB_LABELS):
        x0 = TAB_X[idx]
        x1 = TAB_X[idx + 1]
        cx = (x0 + x1) // 2
        if idx > 0:
            _draw_rect(canvas, x0, 436, x0 + 1, EINK_HEIGHT, color=0)
        if idx == active_tab:
            _draw_rect(canvas, x0 + 2, 439, x1 - 2, 478, color=0)
            _draw_text(canvas, cx, 454, lbl, scale=1, color=1, bold=True, align="center", medium_7x10=True)
        else:
            _draw_text(canvas, cx, 454, lbl, scale=1, color=0, bold=False, align="center", medium_7x10=True)


def _draw_segmented_timeline_bar(
    canvas: np.ndarray,
    segments: Sequence[SegmentProgress],
    overall_pct: float,
    x0: int,
    y0: int,
    bar_w: int,
    bar_h: int,
    draw_tc_flags: bool = True,
) -> None:
    y1 = y0 + bar_h
    _draw_rect(canvas, x0, y0, x0 + bar_w, y1, color=0, thickness=2)

    if segments:
        weights = [
            max(0.01, float(s.scaled_duration_sec or s.base_duration_sec or 1.0))
            for s in segments
        ]
        min_seg_px = min(18, max(6, bar_w // max(1, len(segments) * 2)))
        rem_px = max(0, bar_w - min_seg_px * len(segments))
        w_sum = sum(weights)
        widths = [min_seg_px + int(round((w / w_sum) * rem_px)) for w in weights]
        widths[-1] += bar_w - sum(widths)

        cur_x = x0
        flag_positions: List[Tuple[int, str]] = []
        for idx, (seg, sw) in enumerate(zip(segments, widths)):
            sx0 = cur_x
            sx1 = cur_x + max(2, sw)
            seg_status = seg.status or "upcoming"
            seg_pct = max(0.0, min(100.0, seg.progress_pct))

            if seg_status == "completed":
                _draw_hatched_rect(canvas, sx0 + 2, y0 + 2, sx1 - 1, y1 - 2, period=3)
            elif seg_status in ("active", "waiting_tool"):
                fill_w = int(round(((sx1 - sx0 - 2) * seg_pct) / 100.0))
                if fill_w > 0:
                    _draw_rect(canvas, sx0 + 1, y0 + 2, sx0 + 1 + fill_w, y1 - 2, color=0)
                ph_x = min(sx1 - 2, max(sx0 + 1, sx0 + 1 + fill_w))
                _draw_rect(canvas, ph_x - 1, y0 - 2, ph_x + 2, y1 + 2, color=0)

            if idx > 0:
                _draw_rect(canvas, sx0 - 1, y0, sx0 + 1, y1, color=0)

            if draw_tc_flags and seg.requires_tool_change:
                t_n = seg.tool_number
                lbl = f"T{t_n}" if t_n is not None else "SWAP"
                flag_positions.append((sx0, lbl))

            if draw_tc_flags and getattr(seg, "pause_after", False) and idx < len(segments) - 1:
                flag_positions.append((sx1, "PAUSE"))

            cur_x = sx1

        if draw_tc_flags and flag_positions:
            flag_positions.sort(key=lambda item: item[0])
            last_flag_right = x0 + 2
            for fx, flbl in flag_positions:
                _draw_rect(canvas, fx - 1, y0 - 13, fx + 1, y0, color=0)
                fw = _measure_text(flbl, scale=1) + 8
                tx = max(last_flag_right, min(x0 + bar_w - fw, fx - fw // 2))
                if tx + fw <= x0 + bar_w:
                    _draw_rect(canvas, tx, y0 - 14, tx + fw, y0 - 2, color=0)
                    _draw_text(canvas, tx + 4, y0 - 11, flbl, scale=1, color=1)
                    last_flag_right = tx + fw + 4
    else:
        fill_w = int(round(((bar_w - 4) * max(0.0, min(100.0, overall_pct))) / 100.0))
        if fill_w > 0:
            _draw_rect(canvas, x0 + 2, y0 + 2, x0 + 2 + fill_w, y1 - 2, color=0)


_EINK_M6_RE = re.compile(r"\bM6\b", re.IGNORECASE)


def _format_eink_bytes_pair(done_bytes: int, total_bytes: int) -> str:
    done = max(0, int(done_bytes or 0))
    total = max(0, int(total_bytes or 0))
    if total >= 1024 * 1024:
        return f"{done / (1024.0 * 1024.0):.1f}/{total / (1024.0 * 1024.0):.1f}MB"
    if total >= 1024:
        return f"{done / 1024.0:.0f}/{total / 1024.0:.0f}KB"
    if total > 0:
        return f"{done}/{total}B"
    if done >= 1024 * 1024:
        return f"{done / (1024.0 * 1024.0):.1f}MB"
    if done >= 1024:
        return f"{done / 1024.0:.0f}KB"
    if done > 0:
        return f"{done}B"
    return ""


def _format_eink_transfer_copy(sd_xfer: SdTransferProgress) -> Tuple[str, str, float, bool]:
    """
    Build concise, high-contrast 1-bit labels for an active SD upload or download:
    returns `(left_label, right_label, pct, is_indeterminate)`.
    """
    is_upload = str(sd_xfer.direction or "").strip().lower() == "upload"
    stage = str(sd_xfer.stage or "").strip().lower()
    raw_name = str(sd_xfer.filename or sd_xfer.sd_path or "").replace("\\", "/").split("/")[-1].strip()
    clean_name = _EINK_M6_RE.sub("Tool Change", raw_name)

    done_blocks = max(0, int(sd_xfer.done_blocks or 0))
    total_blocks = max(0, int(sd_xfer.total_blocks or 0))
    bytes_done = max(0, int(sd_xfer.bytes_downloaded or 0))
    bytes_total = max(0, int(sd_xfer.bytes_total or 0))

    pct = max(0.0, min(100.0, float(sd_xfer.pct or 0.0)))
    if pct <= 0.0:
        if total_blocks > 0:
            pct = max(0.0, min(100.0, (done_blocks / total_blocks) * 100.0))
        elif bytes_total > 0:
            pct = max(0.0, min(100.0, (bytes_done / bytes_total) * 100.0))

    bytes_str = _format_eink_bytes_pair(bytes_done, bytes_total)
    blocks_str = f"{done_blocks}/{total_blocks}" if total_blocks > 0 else ""
    detail_str = bytes_str or blocks_str
    pct_int = int(round(pct))
    is_indeterminate = False

    if is_upload:
        if stage == "checking_md5":
            prefix = "CHECKING MD5"
            right_lbl = f"({detail_str})" if detail_str else "MD5 CHECK"
            is_indeterminate = pct <= 0.0
        elif stage == "starting":
            prefix = "STARTING JOB"
            right_lbl = f"{pct_int}%" if pct > 0.0 else "STARTING"
            is_indeterminate = pct <= 0.0
        else:
            prefix = "UPLOADING TO Z1"
            right_lbl = f"{pct_int}% ({detail_str})" if detail_str else f"{pct_int}%"
            is_indeterminate = total_blocks <= 0 and bytes_total <= 0 and pct <= 0.0
    else:
        prefix = "DOWNLOADING FROM Z1"
        right_lbl = f"{pct_int}% ({detail_str})" if detail_str else f"{pct_int}%"
        is_indeterminate = total_blocks <= 0 and bytes_total <= 0 and pct <= 0.0

    left_lbl = f"{prefix}: {clean_name}" if clean_name else prefix
    return left_lbl, right_lbl, pct, is_indeterminate


def _draw_sd_transfer_banner(
    canvas: np.ndarray,
    sd_xfer: SdTransferProgress,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
) -> None:
    """
    Render a high-contrast 1-bit bidirectional SD transfer progress banner + progress bar
    inside `[x0..x1), [y0..y1)` (designed for heights >= 44 px on 800px-wide views).
    """
    left_lbl, right_lbl, pct, is_indeterminate = _format_eink_transfer_copy(sd_xfer)
    box_h = max(44, int(y1 - y0))
    hdr_h = min(24, max(20, box_h // 2))

    # Crisp white card + 2px black frame + inverted black top header strip
    _draw_rect(canvas, x0, y0, x1, y1, color=1)
    _draw_rect(canvas, x0, y0, x1, y1, color=0, thickness=2)
    _draw_rect(canvas, x0, y0, x1, y0 + hdr_h, color=0)

    # Fit header text: prefer scale=2 (14px tall), fall back to medium_7x10 (10px tall) if tight
    inner_w = max(80, (x1 - x0) - 20)
    right_w_s2 = _measure_text(right_lbl, scale=2, bold=True)
    use_med = right_w_s2 > int(inner_w * 0.48) or hdr_h < 22
    if use_med:
        rw = _measure_text(right_lbl, medium_7x10=True, bold=True)
        ty = y0 + max(4, (hdr_h - 10) // 2)
        _draw_text(
            canvas,
            x1 - 10,
            ty,
            _truncate_to_px(right_lbl, int(inner_w * 0.55), medium_7x10=True, bold=True),
            scale=1,
            color=1,
            bold=True,
            align="right",
            medium_7x10=True,
        )
        left_max = max(40, inner_w - min(rw, int(inner_w * 0.55)) - 14)
        _draw_text(
            canvas,
            x0 + 10,
            ty,
            _truncate_to_px(left_lbl, left_max, medium_7x10=True, bold=True),
            scale=1,
            color=1,
            bold=True,
            medium_7x10=True,
        )
    else:
        ty = y0 + max(3, (hdr_h - 14) // 2)
        _draw_text(canvas, x1 - 10, ty, right_lbl, scale=2, color=1, bold=True, align="right")
        left_max = max(60, inner_w - right_w_s2 - 14)
        _draw_text(
            canvas,
            x0 + 10,
            ty,
            _truncate_to_px(left_lbl, left_max, scale=2, bold=True),
            scale=2,
            color=1,
            bold=True,
        )

    # High-contrast progress bar in lower half of the banner
    bar_x0 = x0 + 8
    bar_x1 = x1 - 8
    bar_y0 = y0 + hdr_h + 4
    bar_y1 = y1 - 5
    if bar_y1 - bar_y0 >= 8 and bar_x1 - bar_x0 >= 24:
        _draw_rect(canvas, bar_x0, bar_y0, bar_x1, bar_y1, color=0, thickness=2)
        inner_bar_w = max(0, (bar_x1 - bar_x0) - 4)
        if is_indeterminate:
            _draw_hatched_rect(canvas, bar_x0 + 2, bar_y0 + 2, bar_x1 - 2, bar_y1 - 2, period=4)
        else:
            fill_w = int(round((inner_bar_w * max(0.0, min(100.0, pct))) / 100.0))
            if fill_w > 0:
                _draw_rect(canvas, bar_x0 + 2, bar_y0 + 2, bar_x0 + 2 + fill_w, bar_y1 - 2, color=0)


def _draw_sd_transfer_card_portrait(
    canvas: np.ndarray,
    sd_xfer: SdTransferProgress,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
) -> None:
    """Render a portrait (`444 x 108`) high-contrast 1-bit SD transfer progress card."""
    left_lbl, right_lbl, pct, is_indeterminate = _format_eink_transfer_copy(sd_xfer)
    is_upload = str(sd_xfer.direction or "").strip().lower() == "upload"
    stage = str(sd_xfer.stage or "").strip().lower()
    if is_upload:
        hdr_title = (
            "CHECKING MD5 ON Z1"
            if stage == "checking_md5"
            else ("STARTING JOB ON Z1" if stage == "starting" else "UPLOADING TO Z1 SD")
        )
    else:
        hdr_title = "DOWNLOADING FROM Z1"

    _draw_rect(canvas, x0, y0, x1, y1, color=1)
    _draw_rect(canvas, x0, y0, x1, y1, color=0, thickness=2)
    _draw_rect(canvas, x0, y0, x1, y0 + 30, color=0)

    inner_w = max(80, (x1 - x0) - 24)
    pct_str = "MD5" if (is_upload and stage == "checking_md5" and pct <= 0) else (
        "START" if (is_upload and stage == "starting" and pct <= 0) else f"{int(round(pct))}%"
    )
    pct_w = _measure_text(pct_str, scale=2, bold=True)
    _draw_text(canvas, x1 - 12, y0 + 8, pct_str, scale=2, color=1, bold=True, align="right")
    _draw_text(
        canvas,
        x0 + 12,
        y0 + 8,
        _truncate_to_px(hdr_title, max(60, inner_w - pct_w - 10), scale=2, bold=True),
        scale=2,
        color=1,
        bold=True,
    )

    raw_name = str(sd_xfer.filename or sd_xfer.sd_path or "CNC file").replace("\\", "/").split("/")[-1].strip()
    clean_name = _EINK_M6_RE.sub("Tool Change", raw_name) or "CNC file"
    bytes_str = _format_eink_bytes_pair(sd_xfer.bytes_downloaded, sd_xfer.bytes_total)
    sub_line = f"{clean_name}  ({bytes_str})" if bytes_str else clean_name
    _draw_text(
        canvas,
        x0 + 14,
        y0 + 40,
        _truncate_to_px(sub_line, inner_w, medium_7x10=True, bold=True),
        scale=1,
        color=0,
        bold=True,
        medium_7x10=True,
    )

    bar_x0, bar_y0, bar_x1, bar_y1 = x0 + 14, y0 + 62, x1 - 14, y1 - 14
    _draw_rect(canvas, bar_x0, bar_y0, bar_x1, bar_y1, color=0, thickness=2)
    inner_bar_w = max(0, (bar_x1 - bar_x0) - 4)
    if is_indeterminate:
        _draw_hatched_rect(canvas, bar_x0 + 2, bar_y0 + 2, bar_x1 - 2, bar_y1 - 2, period=4)
    else:
        fill_w = int(round((inner_bar_w * max(0.0, min(100.0, pct))) / 100.0))
        if fill_w > 0:
            _draw_rect(canvas, bar_x0 + 2, bar_y0 + 2, bar_x0 + 2 + fill_w, bar_y1 - 2, color=0)


# ----------------------------------------------------------------------------
# View 0: OVERVIEW (`y = [44..436)`)
#   - `[52..182)`: Calm Tool Change Countdown / Final Tool Hero
#   - `[188..236)`: Wide ELAPSED, REMAINING, and integer PROGRESS % cards (NO XYZ / TOOL card)
#   - `[242..294)`: Proportional Segmented Timeline Bar with `T#` swap flags
#   - `[300..430)`: 5 Operation Rows (`26 px`/row) with `●` on active & stipple grey on completed
# ----------------------------------------------------------------------------
def _render_view_overview(
    canvas: np.ndarray,
    machine: MachineTelemetry,
    job: JobProgress,
    ntc: NextToolChange,
    segments: Sequence[SegmentProgress],
    tools: Sequence[ToolStageProgress],
    state_up: str,
    waiting_tool: bool,
    sel_op: int,
    dt_now: datetime,
    sd_transfer: Optional[SdTransferProgress] = None,
    scheduled_pause: Optional[ScheduledPauseInfo] = None,
) -> None:
    panel_x0, panel_y0, panel_x1, panel_y1 = 18, 52, 782, 182
    sp = scheduled_pause or ScheduledPauseInfo()
    has_upcoming = ntc.has_upcoming
    sp_triggered = (not waiting_tool) and bool(sp.triggered_now)
    sp_sooner = (
        (not waiting_tool)
        and (not sp_triggered)
        and bool(sp.has_upcoming)
        and sp.eta_sec is not None
        and (not has_upcoming or ntc.eta_sec is None or float(sp.eta_sec) <= float(ntc.eta_sec))
    )
    next_t_num = ntc.next_tool_number
    next_t_name = ntc.next_tool_name or "Manual Tool"
    next_op_name = _clean_op_display(ntc.next_op_name, fallback="Resume Pass")
    rem_swaps = ntc.remaining_tool_changes
    overall_pct = job.overall_pct
    cur_op_clean = _clean_op_display(job.current_op_name, fallback="Idle")
    active_tool_full = _resolve_active_tool_name(machine, job, segments, tools)
    now_wall_str = format_wall_clock_time(dt_now, "12h")
    rem_job_sec = job.scaled_remaining_sec if job.loaded else None
    done_wall_str = (
        format_wall_clock_time(dt_now + timedelta(seconds=max(0.0, float(rem_job_sec))), "12h")
        if rem_job_sec is not None
        else "--:--"
    )

    if waiting_tool:
        _draw_rect(canvas, panel_x0, panel_y0, panel_x1, panel_y1, color=0)
        _draw_rect(canvas, panel_x0 + 4, panel_y0 + 4, panel_x1 - 4, panel_y1 - 4, color=1, thickness=2)

        t_badge = f"T{next_t_num}" if next_t_num is not None else "TOOL"
        hdr = _truncate_to_px("ACTION REQUIRED: MANUAL TOOL CHANGE", 724, scale=2, bold=True)
        main_lbl = _truncate_to_px(f"INSERT {t_badge}: {next_t_name}".strip(), 720, scale=3, bold=True)
        sub_lbl = _truncate_to_px(f"NEXT: {next_op_name}  |  AS OF {now_wall_str}", 724, scale=2)

        _draw_text(canvas, 400, panel_y0 + 14, hdr, scale=2, color=1, bold=True, align="center")
        _draw_text(canvas, 400, panel_y0 + 50, main_lbl, scale=3, color=1, bold=True, align="center")
        _draw_text(canvas, 400, panel_y0 + 96, sub_lbl, scale=2, color=1, align="center")
    elif sp_triggered:
        _draw_rect(canvas, panel_x0, panel_y0, panel_x1, panel_y1, color=0)
        _draw_rect(canvas, panel_x0 + 4, panel_y0 + 4, panel_x1 - 4, panel_y1 - 4, color=1, thickness=2)

        done_op_lbl = _clean_op_display(sp.triggered_segment_name, fallback="Operation")
        hdr = _truncate_to_px("SCHEDULED PAUSE TRIGGERED", 724, scale=2, bold=True)
        main_lbl = _truncate_to_px(f"PAUSED AFTER: {done_op_lbl}", 720, scale=3, bold=True)
        sub_lbl = _truncate_to_px(f"INSPECT TO RESUME OR ABORT  |  AS OF {now_wall_str}", 724, scale=2)

        _draw_text(canvas, 400, panel_y0 + 14, hdr, scale=2, color=1, bold=True, align="center")
        _draw_text(canvas, 400, panel_y0 + 50, main_lbl, scale=3, color=1, bold=True, align="center")
        _draw_text(canvas, 400, panel_y0 + 96, sub_lbl, scale=2, color=1, align="center")
    elif sp_sooner:
        _draw_rect(canvas, panel_x0, panel_y0, panel_x1, panel_y1, color=0, thickness=3)
        _draw_rect(canvas, 404, panel_y0 + 10, 406, panel_y1 - 10, color=0)

        sp_eta_val = max(0.0, float(sp.eta_sec or 0.0))
        sp_wall_str = format_wall_clock_time(dt_now + timedelta(seconds=sp_eta_val), "12h")
        _draw_text(canvas, panel_x0 + 16, panel_y0 + 10, "SCHEDULED PAUSE", scale=2, color=0, bold=True)
        eta_str = format_duration_clock(sp.eta_sec)
        digit_scale = _fit_scale_max(eta_str, 360, candidates=(7, 6, 5, 4, 3))
        _draw_text(canvas, panel_x0 + 16, panel_y0 + 40, eta_str, scale=digit_scale, color=0, bold=True)
        _draw_text(
            canvas,
            panel_x0 + 16,
            panel_y0 + 108,
            _truncate_to_px(f"AT {sp_wall_str}  |  AS OF {now_wall_str}", 358, medium_7x10=True, bold=True),
            scale=1,
            color=0,
            bold=True,
            medium_7x10=True,
        )

        p_tag = "AUTO PAUSE"
        tag_w = _measure_text(p_tag, scale=2, bold=True) + 16
        _draw_rect(canvas, 420, panel_y0 + 10, 420 + tag_w, panel_y0 + 34, color=0)
        _draw_text(canvas, 428, panel_y0 + 15, p_tag, scale=2, color=1, bold=True)

        armed_cnt = len(sp.armed_segments)
        cnt_lbl = _truncate_to_px(f"{armed_cnt} ARMED", max(60, 766 - (420 + tag_w + 10)), scale=2)
        _draw_text(canvas, 766, panel_y0 + 15, cnt_lbl, scale=2, color=0, align="right")

        sp_op_clean = _clean_op_display(sp.next_segment_name, fallback=cur_op_clean)
        next_y = _draw_wrapped_fit(
            canvas,
            420,
            panel_y0 + 42,
            f"AFTER: {sp_op_clean}",
            max_px=342,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=True,
        )
        op_y = max(panel_y0 + 82, min(panel_y0 + 88, next_y + 2))
        _draw_rect(canvas, 420, op_y - 4, 766, op_y - 3, color=0)
        before_lbl = (
            f"BEFORE: {_clean_op_display(sp.next_op_after_pause, fallback='Next Op')}"
            if sp.next_op_after_pause
            else cur_op_clean
        )
        _draw_wrapped_fit(
            canvas,
            420,
            op_y,
            before_lbl,
            max_px=342,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=False,
        )
    elif has_upcoming:
        _draw_rect(canvas, panel_x0, panel_y0, panel_x1, panel_y1, color=0, thickness=3)
        _draw_rect(canvas, 404, panel_y0 + 10, 406, panel_y1 - 10, color=0)

        eta_sec_val = max(0.0, float(ntc.eta_sec or 0.0))
        tc_wall_str = format_wall_clock_time(dt_now + timedelta(seconds=eta_sec_val), "12h")
        _draw_text(canvas, panel_x0 + 16, panel_y0 + 10, "NEXT TOOL CHANGE", scale=2, color=0, bold=True)
        eta_str = format_duration_clock(ntc.eta_sec)
        digit_scale = _fit_scale_max(eta_str, 360, candidates=(7, 6, 5, 4, 3))
        _draw_text(canvas, panel_x0 + 16, panel_y0 + 40, eta_str, scale=digit_scale, color=0, bold=True)
        _draw_text(
            canvas,
            panel_x0 + 16,
            panel_y0 + 108,
            _truncate_to_px(f"AT {tc_wall_str}  |  AS OF {now_wall_str}", 358, medium_7x10=True, bold=True),
            scale=1,
            color=0,
            bold=True,
            medium_7x10=True,
        )

        t_tag = _truncate_to_px(f"NEXT: T{next_t_num}" if next_t_num is not None else "NEXT TOOL", 160, scale=2, bold=True)
        tag_w = _measure_text(t_tag, scale=2, bold=True) + 16
        _draw_rect(canvas, 420, panel_y0 + 10, 420 + tag_w, panel_y0 + 34, color=0)
        _draw_text(canvas, 428, panel_y0 + 15, t_tag, scale=2, color=1, bold=True)

        swaps_max_px = max(60, 766 - (420 + tag_w + 10))
        swaps_lbl = _truncate_to_px(f"{rem_swaps} SWAP{'S' if rem_swaps != 1 else ''} LEFT", swaps_max_px, scale=2)
        _draw_text(canvas, 766, panel_y0 + 15, swaps_lbl, scale=2, color=0, align="right")

        next_y = _draw_wrapped_fit(
            canvas,
            420,
            panel_y0 + 42,
            next_t_name,
            max_px=342,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=True,
        )
        op_y = max(panel_y0 + 82, min(panel_y0 + 88, next_y + 2))
        _draw_rect(canvas, 420, op_y - 4, 766, op_y - 3, color=0)
        _draw_wrapped_fit(
            canvas,
            420,
            op_y,
            cur_op_clean,
            max_px=342,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=False,
        )
    else:
        _draw_rect(canvas, panel_x0, panel_y0, panel_x1, panel_y1, color=0, thickness=2)
        _draw_rect(canvas, 404, panel_y0 + 10, 406, panel_y1 - 10, color=0)

        rem_sec = rem_job_sec
        if overall_pct >= 99.9 and state_up == "IDLE":
            hdr_lbl = "JOB COMPLETE"
            eta_str = "00:00"
            meta_line = f"AS OF {now_wall_str}"
        else:
            hdr_lbl = "FINAL TOOL"
            eta_str = format_duration_clock(rem_sec)
            meta_line = (
                f"FINISH {done_wall_str}  |  AS OF {now_wall_str}"
                if rem_sec is not None
                else f"AS OF {now_wall_str}"
            )

        digit_scale = _fit_scale_max(eta_str, 360, candidates=(7, 6, 5, 4, 3))
        _draw_text(canvas, panel_x0 + 16, panel_y0 + 10, hdr_lbl, scale=2, color=0, bold=True)
        _draw_text(canvas, panel_x0 + 16, panel_y0 + 40, eta_str, scale=digit_scale, color=0, bold=True)
        _draw_text(
            canvas,
            panel_x0 + 16,
            panel_y0 + 108,
            _truncate_to_px(meta_line, 358, medium_7x10=True, bold=True),
            scale=1,
            color=0,
            bold=True,
            medium_7x10=True,
        )

        # Right side: Active Tool's Full Name + full current operation name (NO "ACTIVE: T#", NO "NOW:", NO "NO TOOL CHANGES REMAIN")
        after_tool_y = _draw_wrapped_fit(
            canvas,
            420,
            panel_y0 + 16,
            active_tool_full,
            max_px=342,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=True,
        )
        sep_y = max(panel_y0 + 62, min(panel_y0 + 74, after_tool_y + 4))
        _draw_rect(canvas, 420, sep_y, 766, sep_y + 1, color=0)
        _draw_wrapped_fit(
            canvas,
            420,
            sep_y + 8,
            cur_op_clean,
            max_px=342,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=False,
        )

    # Wide Metric Cards (`y = [188..236)` — or active SD Upload / Download Progress Banner)
    if sd_transfer is not None and sd_transfer.active:
        _draw_sd_transfer_banner(canvas, sd_transfer, x0=18, y0=188, x1=782, y1=236)
    else:
        elap_s = format_duration_clock(machine.elapsed_sec)
        rem_s = format_duration_clock(rem_job_sec)
        pct_int = f"{int(round(overall_pct))}%"

        wide_cards = [
            (18, 276, "ELAPSED", elap_s, ""),
            (290, 548, "REMAINING", rem_s, f"FIN {done_wall_str}" if rem_job_sec is not None else ""),
            (562, 782, "PROGRESS", pct_int, f"AS OF {now_wall_str}"),
        ]
        for cx0, cx1, ctitle, cval, cmeta in wide_cards:
            card_w = cx1 - cx0
            _draw_rect(canvas, cx0, 188, cx1, 236, color=0, thickness=2)
            title_w = _measure_text(ctitle, scale=1, bold=True)
            _draw_text(canvas, cx0 + 12, 194, ctitle, scale=1, color=0, bold=True)
            if cmeta:
                meta_max = max(24, card_w - 22 - title_w - 8)
                _draw_text(
                    canvas,
                    cx1 - 10,
                    194,
                    _truncate_to_px(cmeta, meta_max, scale=1),
                    scale=1,
                    color=0,
                    bold=False,
                    align="right",
                )
            _draw_text(
                canvas,
                cx0 + 12,
                207,
                _truncate_to_px(cval, card_w - 24, scale=3, bold=True),
                scale=3,
                color=0,
                bold=True,
            )

    # Proportional Segmented Timeline Bar (`y = [242..294)`)
    _draw_segmented_timeline_bar(
        canvas,
        segments,
        overall_pct,
        x0=18,
        y0=258,
        bar_w=764,
        bar_h=28,
        draw_tc_flags=True,
    )

    # 5 Operation Rows (`y = [300..430)`, 5 rows x 26 px)
    max_rows = 5
    cur_idx = job.current_segment_index
    if len(segments) <= max_rows:
        win_start = 0
    else:
        win_start = max(0, min(len(segments) - max_rows, cur_idx - 1))
    vis_segments = segments[win_start : win_start + max_rows]

    sel_vis_row = -1
    if 0 <= sel_op < len(vis_segments):
        sel_vis_row = sel_op
    elif 0 <= sel_op < len(segments):
        for r_i, sg in enumerate(vis_segments):
            if sg.index == sel_op:
                sel_vis_row = r_i
                break

    _draw_rect(canvas, 18, 297, 782, 298, color=0)
    if vis_segments:
        for row_i, seg in enumerate(vis_segments):
            ry = 300 + row_i * 26
            st = seg.status or "upcoming"
            is_done = st == "completed"
            is_curr = st in ("active", "waiting_tool")
            is_sel = row_i == sel_vis_row

            if is_sel:
                _draw_rect(canvas, 18, ry, 782, ry + 25, color=0, thickness=2)
            elif is_curr:
                _draw_rect(canvas, 18, ry, 782, ry + 25, color=0, thickness=1)

            # Solid dot ONLY next to the active operation
            if is_curr:
                _draw_dot(canvas, 30, ry + 12, radius=4, color=0)

            t_n = seg.tool_number
            t_str = f"T{t_n}" if t_n is not None else "T1"
            _draw_text(canvas, 48, ry + 6, t_str, scale=2, color=0, bold=is_curr, grey=is_done)

            dur_str = format_duration_clock(seg.scaled_remaining_sec) if not is_done else ""
            dur_w = _measure_text(dur_str, scale=2, bold=is_curr) if dur_str else 0
            op_max_px = max(120, (774 - dur_w - 14) - 104) if dur_str else (774 - 104)
            op_title = _clean_op_display(seg.name, fallback=f"Pass {seg.index + 1}")
            _draw_text(
                canvas,
                104,
                ry + 6,
                _truncate_to_px(op_title, op_max_px, scale=2, bold=is_curr),
                scale=2,
                color=0,
                bold=is_curr,
                grey=is_done,
            )

            # Completed rows above active have NO "DONE"/"[DONE]" label; active & upcoming show MM:SS
            if dur_str:
                _draw_text(
                    canvas,
                    774,
                    ry + 6,
                    dur_str,
                    scale=2,
                    color=0,
                    bold=is_curr,
                    align="right",
                )
    else:
        _draw_text(
            canvas,
            400,
            354,
            "LOAD PROJECT OR DOWNLOAD FROM CNC SD",
            scale=2,
            color=0,
            align="center",
        )


# ----------------------------------------------------------------------------
# View 1: CLOCK (`y = [44..436)`)
#   - Calm giant `scale=9` countdown, segmented progress bar, active/next tool full name,
#     clean Elapsed & Remaining (zero G-code jargon, zero fluctuating RPM/XYZ)
# ----------------------------------------------------------------------------
def _render_view_clock(
    canvas: np.ndarray,
    machine: MachineTelemetry,
    job: JobProgress,
    ntc: NextToolChange,
    segments: Sequence[SegmentProgress],
    tools: Sequence[ToolStageProgress],
    state_up: str,
    waiting_tool: bool,
    dt_now: datetime,
    sd_transfer: Optional[SdTransferProgress] = None,
    scheduled_pause: Optional[ScheduledPauseInfo] = None,
) -> None:
    sp = scheduled_pause or ScheduledPauseInfo()
    has_upcoming = ntc.has_upcoming
    sp_triggered = (not waiting_tool) and bool(sp.triggered_now)
    sp_sooner = (
        (not waiting_tool)
        and (not sp_triggered)
        and bool(sp.has_upcoming)
        and sp.eta_sec is not None
        and (not has_upcoming or ntc.eta_sec is None or float(sp.eta_sec) <= float(ntc.eta_sec))
    )
    next_t_num = ntc.next_tool_number
    next_t_name = ntc.next_tool_name or "Manual Tool"
    next_op_name = _clean_op_display(ntc.next_op_name, fallback="Resume Pass")
    rem_swaps = ntc.remaining_tool_changes
    overall_pct = job.overall_pct
    rem_job_sec = job.scaled_remaining_sec if job.loaded else None
    active_tool_full = _resolve_active_tool_name(machine, job, segments, tools)
    cur_op_clean = _clean_op_display(job.current_op_name, fallback="Idle")
    now_wall_str = format_wall_clock_time(dt_now, "12h")
    done_wall_str = (
        format_wall_clock_time(dt_now + timedelta(seconds=max(0.0, float(rem_job_sec))), "12h")
        if rem_job_sec is not None
        else "--:--"
    )
    tc_wall_str = format_wall_clock_time(
        dt_now + timedelta(seconds=max(0.0, float(ntc.eta_sec or 0.0))), "12h"
    )
    sp_wall_str = format_wall_clock_time(
        dt_now + timedelta(seconds=max(0.0, float(sp.eta_sec or 0.0))), "12h"
    )

    if waiting_tool:
        headline = "TOOL CHANGE REQUIRED NOW"
        clock_str = "00:00"
        wall_meta = f"PAUSED FOR TOOL SWAP  |  AS OF {now_wall_str}"
    elif sp_triggered:
        headline = "PAUSED AFTER OPERATION"
        clock_str = "PAUSED"
        done_op_lbl = _clean_op_display(sp.triggered_segment_name, fallback="Operation")
        wall_meta = f"COMPLETED {done_op_lbl}  |  AS OF {now_wall_str}"
    elif sp_sooner:
        headline = "SCHEDULED PAUSE"
        clock_str = format_duration_clock(sp.eta_sec)
        wall_meta = f"PAUSE AT {sp_wall_str}  |  FINISH AT {done_wall_str}  |  AS OF {now_wall_str}"
    elif has_upcoming:
        headline = "NEXT TOOL CHANGE"
        clock_str = format_duration_clock(ntc.eta_sec)
        wall_meta = f"SWAP AT {tc_wall_str}  |  FINISH AT {done_wall_str}  |  AS OF {now_wall_str}"
    elif overall_pct >= 99.9 and state_up == "IDLE":
        headline = "JOB COMPLETE"
        clock_str = "00:00"
        wall_meta = f"AS OF {now_wall_str}"
    else:
        headline = "FINAL TOOL - TIME REMAINING"
        clock_str = format_duration_clock(rem_job_sec)
        wall_meta = (
            f"EST. FINISH AT {done_wall_str}  |  AS OF {now_wall_str}"
            if rem_job_sec is not None
            else f"AS OF {now_wall_str}"
        )

    _draw_text(
        canvas,
        400,
        60,
        _truncate_to_px(headline, 752, scale=3, bold=True),
        scale=3,
        color=0,
        bold=True,
        align="center",
    )
    clock_scale = _fit_scale_max(clock_str, 752, candidates=(9, 8, 7, 6, 5))
    _draw_text(canvas, 400, 106, clock_str, scale=clock_scale, color=0, bold=True, align="center")

    _draw_segmented_timeline_bar(
        canvas,
        segments,
        overall_pct,
        x0=24,
        y0=198,
        bar_w=752,
        bar_h=28,
        draw_tc_flags=True,
    )

    elap_str = format_duration_clock(machine.elapsed_sec)
    rem_str = format_duration_clock(rem_job_sec)
    pct_int = int(round(overall_pct))
    _draw_text(canvas, 28, 234, f"ELAPSED  {elap_str}", scale=2, color=0, bold=True)
    _draw_text(canvas, 400, 234, f"PROGRESS  {pct_int}%", scale=2, color=0, bold=True, align="center")
    _draw_text(canvas, 772, 234, f"REMAINING  {rem_str}", scale=2, color=0, bold=True, align="right")
    _draw_text(
        canvas,
        400,
        255,
        _truncate_to_px(wall_meta, 744, medium_7x10=True, bold=True),
        scale=1,
        color=0,
        bold=True,
        align="center",
        medium_7x10=True,
    )

    bx0, by0, bx1, by1 = 24, 274, 776, 424
    if waiting_tool:
        _draw_rect(canvas, bx0, by0, bx1, by1, color=0)
        _draw_rect(canvas, bx0 + 4, by0 + 4, bx1 - 4, by1 - 4, color=1, thickness=2)
        t_lbl = f"INSERT T{next_t_num}: {next_t_name}" if next_t_num is not None else next_t_name
        _draw_wrapped_fit(canvas, 48, by0 + 22, t_lbl, max_px=700, max_lines=2, preferred_scale=3, color=1, bold=True)
        sub = f"UPCOMING PASS: {next_op_name}   ({rem_swaps} swap{'s' if rem_swaps != 1 else ''} left)"
        _draw_text(canvas, 48, by0 + 104, _truncate_to_px(sub, 704, scale=2), scale=2, color=1)
    elif sp_triggered:
        _draw_rect(canvas, bx0, by0, bx1, by1, color=0)
        _draw_rect(canvas, bx0 + 4, by0 + 4, bx1 - 4, by1 - 4, color=1, thickness=2)
        done_op_lbl = _clean_op_display(sp.triggered_segment_name, fallback="Operation")
        _draw_wrapped_fit(
            canvas,
            48,
            by0 + 22,
            f"PAUSED AFTER: {done_op_lbl}",
            max_px=700,
            max_lines=2,
            preferred_scale=3,
            color=1,
            bold=True,
        )
        _draw_text(
            canvas,
            48,
            by0 + 104,
            _truncate_to_px("SPINDLE STOPPED & Z RETRACTED - RESUME OR ABORT", 704, scale=2),
            scale=2,
            color=1,
        )
    elif sd_transfer is not None and sd_transfer.active:
        tool_by1 = 368
        _draw_rect(canvas, bx0, by0, bx1, tool_by1, color=0, thickness=2)
        if has_upcoming:
            t_hdr = _truncate_to_px(
                f"NEXT TOOL: T{next_t_num}  ({rem_swaps} SWAP{'S' if rem_swaps != 1 else ''} LEFT)",
                708,
                scale=2,
                bold=True,
            )
            _draw_text(canvas, 44, by0 + 12, t_hdr, scale=2, color=0, bold=True)
            _draw_wrapped_fit(
                canvas, 44, by0 + 36, next_t_name, max_px=708, max_lines=2, preferred_scale=2, color=0, bold=True
            )
        else:
            _draw_text(canvas, 44, by0 + 12, "ACTIVE TOOL", scale=2, color=0, bold=True)
            _draw_wrapped_fit(
                canvas, 44, by0 + 36, active_tool_full, max_px=708, max_lines=2, preferred_scale=2, color=0, bold=True
            )
        _draw_sd_transfer_banner(canvas, sd_transfer, x0=bx0, y0=376, x1=bx1, y1=by1)
    elif has_upcoming:
        _draw_rect(canvas, bx0, by0, bx1, by1, color=0, thickness=2)
        t_hdr = _truncate_to_px(
            f"NEXT TOOL: T{next_t_num}  ({rem_swaps} SWAP{'S' if rem_swaps != 1 else ''} LEFT)",
            708,
            scale=2,
            bold=True,
        )
        _draw_text(canvas, 44, by0 + 16, t_hdr, scale=2, color=0, bold=True)
        _draw_wrapped_fit(canvas, 44, by0 + 44, next_t_name, max_px=708, max_lines=2, preferred_scale=2, color=0, bold=True)
        _draw_rect(canvas, 44, by0 + 88, 756, by0 + 89, color=0)
        _draw_wrapped_fit(canvas, 44, by0 + 98, cur_op_clean, max_px=708, max_lines=2, preferred_scale=2, color=0, bold=False)
    else:
        _draw_rect(canvas, bx0, by0, bx1, by1, color=0, thickness=2)
        _draw_text(canvas, 44, by0 + 16, "ACTIVE TOOL", scale=2, color=0, bold=True)
        _draw_wrapped_fit(
            canvas, 44, by0 + 44, active_tool_full, max_px=708, max_lines=2, preferred_scale=2, color=0, bold=True
        )
        _draw_rect(canvas, 44, by0 + 88, 756, by0 + 89, color=0)
        _draw_wrapped_fit(canvas, 44, by0 + 98, cur_op_clean, max_px=708, max_lines=2, preferred_scale=2, color=0, bold=False)


# ----------------------------------------------------------------------------
# View 2: TOOLS (`y = [44..436)`) — Ordered Tool Sheet
#   - Shows ONLY the ordered collapsed tool list (`status.tools`), NOT separate operations!
#   - Generous row height (`56 px`/tool, up to 6 rows in `y = [84..424)`) with `●` on active tool,
#     `grey=True` stipple on completed tools, `T#` badge, and 2-line wrapped full tool name (~580px)
# ----------------------------------------------------------------------------
def _render_view_tools(
    canvas: np.ndarray,
    job: JobProgress,
    ntc: NextToolChange,
    tools: Sequence[ToolStageProgress],
    dt_now: datetime,
) -> None:
    _draw_text(canvas, 20, 56, "ORDERED TOOL SCHEDULE", scale=2, color=0, bold=True)
    swaps = ntc.remaining_tool_changes
    now_wall_str = format_wall_clock_time(dt_now, "12h")
    rem_job_sec = job.scaled_remaining_sec if job.loaded else None
    if rem_job_sec is not None:
        done_wall_str = format_wall_clock_time(dt_now + timedelta(seconds=max(0.0, float(rem_job_sec))), "12h")
        right_meta = (
            f"{swaps} SWAP{'S' if swaps != 1 else ''} LEFT  |  "
            f"FIN {done_wall_str}  |  AS OF {now_wall_str}"
        )
    else:
        right_meta = (
            f"{len(tools)} TOOL{'S' if len(tools) != 1 else ''}  |  "
            f"{swaps} SWAP{'S' if swaps != 1 else ''}  |  AS OF {now_wall_str}"
        )
    _draw_text(
        canvas,
        780,
        58,
        _truncate_to_px(right_meta, 488, medium_7x10=True, bold=True),
        scale=1,
        color=0,
        bold=True,
        align="right",
        medium_7x10=True,
    )
    _draw_rect(canvas, 18, 80, 782, 82, color=0)

    if not tools:
        _draw_rect(canvas, 24, 108, 776, 248, color=0, thickness=2)
        _draw_text(canvas, 400, 152, "NO TOOL SCHEDULE LOADED", scale=3, color=0, bold=True, align="center")
        _draw_text(
            canvas,
            400,
            196,
            "LOAD A PROJECT OR DOWNLOAD ACTIVE JOB FROM CNC SD",
            scale=2,
            color=0,
            align="center",
        )
        return

    max_rows = 6
    act_idx = next((i for i, t in enumerate(tools) if t.status in ("active", "waiting_tool")), 0)
    if len(tools) <= max_rows:
        win_start = 0
    else:
        win_start = max(0, min(len(tools) - max_rows, act_idx - 2))
    vis_tools = tools[win_start : win_start + max_rows]

    row_h = 56
    for row_i, t_item in enumerate(vis_tools):
        ry = 86 + row_i * row_h
        st = t_item.status or "upcoming"
        is_done = st == "completed"
        is_curr = st in ("active", "waiting_tool")

        if is_curr:
            _draw_rect(canvas, 18, ry, 782, ry + row_h - 4, color=0, thickness=2)
            _draw_dot(canvas, 34, ry + (row_h - 4) // 2, radius=5, color=0)
        else:
            _draw_rect(canvas, 18, ry + row_h - 4, 782, ry + row_h - 3, color=0)

        t_num = t_item.tool_number or 1
        t_badge = f"T{t_num}"
        if is_curr:
            _draw_rect(canvas, 50, ry + 12, 102, ry + 40, color=0)
            _draw_text(canvas, 76, ry + 19, t_badge, scale=2, color=1, bold=True, align="center")
        else:
            _draw_rect(canvas, 50, ry + 12, 102, ry + 40, color=0, thickness=1)
            _draw_text(canvas, 76, ry + 19, t_badge, scale=2, color=0, bold=False, align="center", grey=is_done)

        t_name = t_item.tool_name or f"Tool T{t_num}"
        op_count = t_item.op_count or 1
        pass_note = f"({op_count} pass{'es' if op_count != 1 else ''})"
        full_desc = f"{t_name}  {pass_note}" if op_count > 1 else t_name

        dur_str = (
            format_duration_clock(float(t_item.scaled_remaining_sec or t_item.estimated_sec or 0.0))
            if not is_done
            else ""
        )
        dur_w = _measure_text(dur_str, scale=2, bold=is_curr) if dur_str else 0
        # 2-line wrapped Full Tool Name & Geometry strictly clear of right-aligned duration
        desc_max_px = max(140, (772 - dur_w - 16) - 116) if dur_str else (772 - 116)
        _draw_wrapped_fit(
            canvas,
            116,
            ry + 10,
            full_desc,
            max_px=desc_max_px,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=is_curr,
            grey=is_done,
        )

        if dur_str:
            _draw_text(
                canvas,
                772,
                ry + 19,
                dur_str,
                scale=2,
                color=0,
                bold=is_curr,
                align="right",
            )


# ----------------------------------------------------------------------------
# View 3: OPS (`y = [44..436)`) — Full Operation Details
#   - `[50..82)`: Top detail/inspector bar for `sel_op` or active op
#   - `[86..426)`: Up to 10 rows x 34 px with `●` on active op, `grey=True` stipple on completed
# ----------------------------------------------------------------------------
def _render_view_ops(
    canvas: np.ndarray,
    job: JobProgress,
    segments: Sequence[SegmentProgress],
    sel_op: int,
    dt_now: datetime,
) -> None:
    max_rows = 10
    cur_idx = job.current_segment_index
    if len(segments) <= max_rows:
        win_start = 0
    else:
        win_start = max(0, min(len(segments) - max_rows, cur_idx - 3))
    vis_segments = segments[win_start : win_start + max_rows]

    inspected_seg: Optional[SegmentProgress] = None
    sel_vis_row = -1
    if 0 <= sel_op < len(vis_segments):
        sel_vis_row = sel_op
        inspected_seg = vis_segments[sel_op]
    elif 0 <= sel_op < len(segments):
        inspected_seg = segments[sel_op]
        for r_i, sg in enumerate(vis_segments):
            if sg.index == sel_op:
                sel_vis_row = r_i
                break
    elif 0 <= cur_idx < len(segments):
        inspected_seg = segments[cur_idx]

    now_wall_str = format_wall_clock_time(dt_now, "12h")

    # Top detail/inspector bar `y = [50..82)`
    _draw_rect(canvas, 18, 50, 782, 82, color=0, thickness=2)
    if inspected_seg is not None:
        s_idx = inspected_seg.index + 1
        s_t = inspected_seg.tool_number
        t_lbl = f"T{s_t}" if s_t is not None else "T1"
        s_tname = inspected_seg.tool_name or "Tool"
        hdr_left = f"#{s_idx} {t_lbl} {s_tname}"
        if inspected_seg.status == "completed":
            hdr_right = f"DONE  |  AS OF {now_wall_str}"
        else:
            seg_rem = max(0.0, inspected_seg.scaled_remaining_sec)
            seg_fin = format_wall_clock_time(dt_now + timedelta(seconds=seg_rem), "12h")
            hdr_right = f"FIN {seg_fin}  |  AS OF {now_wall_str}"
        hdr_right = _truncate_to_px(hdr_right, 340, medium_7x10=True, bold=True)
        rw = _measure_text(hdr_right, medium_7x10=True, bold=True)
        _draw_text(
            canvas,
            28,
            59,
            _truncate_to_px(hdr_left, max(120, 728 - rw), scale=2, bold=True),
            scale=2,
            color=0,
            bold=True,
        )
        _draw_text(canvas, 772, 61, hdr_right, scale=1, color=0, bold=True, align="right", medium_7x10=True)
    else:
        _draw_text(canvas, 28, 59, "OPERATIONS", scale=2, color=0, bold=True)
        _draw_text(canvas, 772, 61, f"AS OF {now_wall_str}", scale=1, color=0, bold=True, align="right", medium_7x10=True)

    if not vis_segments:
        _draw_rect(canvas, 24, 108, 776, 248, color=0, thickness=2)
        _draw_text(canvas, 400, 162, "NO OPERATIONS LOADED", scale=3, color=0, bold=True, align="center")
        return

    # Up to 10 rows x 34 px (`y = [86..426)`)
    for row_i, seg in enumerate(vis_segments):
        ry = 86 + row_i * 34
        st = seg.status or "upcoming"
        is_done = st == "completed"
        is_curr = st in ("active", "waiting_tool")
        is_sel = row_i == sel_vis_row

        if is_sel:
            _draw_rect(canvas, 18, ry, 782, ry + 32, color=0, thickness=2)
        elif is_curr:
            _draw_rect(canvas, 18, ry, 782, ry + 32, color=0, thickness=1)
        else:
            _draw_rect(canvas, 18, ry + 32, 782, ry + 33, color=0)

        # Solid dot ONLY on active op
        if is_curr:
            _draw_dot(canvas, 32, ry + 16, radius=4, color=0)

        t_n = seg.tool_number
        t_str = f"T{t_n}" if t_n is not None else "T1"
        _draw_text(canvas, 50, ry + 9, t_str, scale=2, color=0, bold=is_curr, grey=is_done)

        dur_str = format_duration_clock(seg.scaled_remaining_sec) if not is_done else ""
        dur_w = _measure_text(dur_str, scale=2, bold=is_curr) if dur_str else 0
        pause_armed = bool(getattr(seg, "pause_after", False))
        badge_w = 0
        if pause_armed:
            p_lbl = "PAUSE"
            badge_w = _measure_text(p_lbl, scale=1, bold=True) + 12
            bx1 = (774 - dur_w - 8) if dur_str else 774
            bx0 = bx1 - badge_w
            _draw_rect(canvas, bx0, ry + 7, bx1, ry + 25, color=0)
            _draw_text(canvas, bx0 + 6, ry + 12, p_lbl, scale=1, color=1, bold=True)
            badge_w += 10
        op_max_px = max(100, (774 - dur_w - badge_w - 14) - 108) if (dur_str or badge_w) else (774 - 108)
        op_name = _clean_op_display(seg.name, fallback=f"Pass {(seg.index or row_i) + 1}")
        _draw_text(
            canvas,
            108,
            ry + 9,
            _truncate_to_px(op_name, op_max_px, scale=2, bold=is_curr),
            scale=2,
            color=0,
            bold=is_curr,
            grey=is_done,
        )

        if dur_str:
            _draw_text(
                canvas,
                774,
                ry + 9,
                dur_str,
                scale=2,
                color=0,
                bold=is_curr,
                align="right",
            )


# ----------------------------------------------------------------------------
# View 4: PREVIEW (`y = [44..436)`) — Centered Static 1-Bit Coin Preview
#   - `cx=400, cy=240, radius=178` inside `y = [50..430)`
#   - Crosshair DISABLED by default (`show_pos=0`) so PREVIEW is 100% static!
# ----------------------------------------------------------------------------
def _blit_bayer_coin_preview(
    canvas: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
    luma_img: Optional[np.ndarray],
) -> None:
    """
    Render `luma_img` onto the circular coin blank `(cx, cy, radius)` using 8x8 Bayer
    ordered dithering, or draw a clean geometric coin datum blank when `luma_img` is None.
    """
    if luma_img is not None and luma_img.ndim == 2 and luma_img.shape[0] >= 8 and luma_img.shape[1] >= 8:
        sh, sw = luma_img.shape
        corners = np.array(
            [luma_img[0, 0], luma_img[0, -1], luma_img[-1, 0], luma_img[-1, -1]], dtype=np.float32
        )
        bg_val = float(np.median(corners))
        fg_mask = np.abs(luma_img - bg_val) > 0.055
        min_dim = float(min(sh, sw))

        if int(np.count_nonzero(fg_mask)) > int(0.05 * sh * sw):
            ys, xs = np.nonzero(fg_mask)
            y_min, y_max = float(ys.min()), float(ys.max())
            x_min, x_max = float(xs.min()), float(xs.max())
            span = max(y_max - y_min, x_max - x_min) * 0.5
            if 0.22 * min_dim <= span <= 0.52 * min_dim:
                src_cx = 0.5 * (x_min + x_max)
                src_cy = 0.5 * (y_min + y_max)
                src_r = max(4.0, span * 1.01)
            else:
                src_cx = sw * 0.5
                src_cy = sh * 0.5
                src_r = min_dim * 0.45
        else:
            src_cx = sw * 0.5
            src_cy = sh * 0.5
            src_r = min_dim * 0.45

        diam = 2 * radius
        x0 = cx - radius
        y0 = cy - radius
        dy = (np.arange(diam, dtype=np.float32) - radius + 0.5)[:, None]
        dx = (np.arange(diam, dtype=np.float32) - radius + 0.5)[None, :]
        dist = np.hypot(dx, dy)
        inside = dist <= (radius - 2.0)

        sx = np.clip(np.round(src_cx + (dx / float(radius)) * src_r).astype(np.int32), 0, sw - 1)
        sy = np.clip(np.round(src_cy + (dy / float(radius)) * src_r).astype(np.int32), 0, sh - 1)
        sampled = luma_img[sy, sx]

        vals = sampled[inside]
        if vals.size > 16:
            lo = float(np.percentile(vals, 4.0))
            hi = float(np.percentile(vals, 97.0))
            if hi - lo > 0.04:
                sampled = np.clip((sampled - lo) / (hi - lo), 0.0, 1.0)
                sampled = np.power(sampled, 0.88) * 0.90 + 0.06

        by = (np.arange(y0, y0 + diam) & 7)[:, None]
        bx = (np.arange(x0, x0 + diam) & 7)[None, :]
        thresh = _BAYER_8X8[by, bx]
        dither_bits = (sampled >= thresh).astype(np.uint8)

        sub = canvas[y0 : y0 + diam, x0 : x0 + diam]
        sub[inside] = dither_bits[inside]

        _draw_circle_outline(canvas, cx, cy, radius, thickness=3, color=0)
    else:
        _draw_circle_outline(canvas, cx, cy, radius, thickness=3, color=0)
        _draw_circle_outline(canvas, cx, cy, int(round(radius * 0.88)), thickness=1, color=0)
        _draw_circle_outline(canvas, cx, cy, int(round(radius * 0.50)), thickness=1, color=0)
        for px in range(cx - radius + 6, cx + radius - 5, 4):
            canvas[cy, px : px + 2] = 0
        for py in range(cy - radius + 6, cy + radius - 5, 4):
            canvas[py : py + 2, cx] = 0


def _draw_halo_crosshair(canvas: np.ndarray, tx: int, ty: int) -> None:
    """High-contrast white-halo + black target bullseye readable over any Bayer dither pattern."""
    _draw_rect(canvas, tx - 20, ty - 2, tx + 21, ty + 3, color=1)
    _draw_rect(canvas, tx - 2, ty - 20, tx + 3, ty + 21, color=1)
    _draw_circle_outline(canvas, tx, ty, 9, thickness=4, color=1)

    _draw_rect(canvas, tx - 19, ty - 1, tx - 5, ty + 2, color=0)
    _draw_rect(canvas, tx + 6, ty - 1, tx + 20, ty + 2, color=0)
    _draw_rect(canvas, tx - 1, ty - 19, tx + 2, ty - 5, color=0)
    _draw_rect(canvas, tx - 1, ty + 6, tx + 2, ty + 20, color=0)
    _draw_circle_outline(canvas, tx, ty, 8, thickness=2, color=0)
    _draw_rect(canvas, tx - 2, ty - 2, tx + 3, ty + 3, color=0)


def _draw_crosshair_glyph(canvas: np.ndarray, cx: int, cy: int, color: int = 0) -> None:
    """Crisp 22x22 target crosshair glyph for the PREVIEW XY toggle pill."""
    _draw_circle_outline(canvas, cx, cy, 7, thickness=2, color=color)
    _draw_rect(canvas, cx - 11, cy - 1, cx - 4, cy + 1, color=color)
    _draw_rect(canvas, cx + 5, cy - 1, cx + 12, cy + 1, color=color)
    _draw_rect(canvas, cx - 1, cy - 11, cx + 1, cy - 4, color=color)
    _draw_rect(canvas, cx - 1, cy + 5, cx + 1, cy + 12, color=color)
    _draw_rect(canvas, cx - 1, cy - 1, cx + 2, cy + 2, color=color)


def _render_view_preview(
    canvas: np.ndarray,
    machine: MachineTelemetry,
    job: JobProgress,
    show_pos: int = 0,
) -> None:
    cx, cy, radius = 400, 240, 178

    luma = _get_job_thumbnail_luma(job)
    _blit_bayer_coin_preview(canvas, cx, cy, radius, luma)

    # Top-right XY crosshair toggle pill (`PREVIEW_CROSSHAIR_RECT = (616, 56, 784, 102)`)
    pos_on = bool(int(show_pos))
    px0, py0, px1, py1 = PREVIEW_CROSSHAIR_RECT
    if pos_on:
        _draw_rect(canvas, px0, py0, px1, py1, color=0)
        pill_fg = 1
        pill_lbl = "XY: ON"
    else:
        _draw_rect(canvas, px0, py0, px1, py1, color=1)
        _draw_rect(canvas, px0, py0, px1, py1, color=0, thickness=2)
        pill_fg = 0
        pill_lbl = "XY: OFF"

    glyph_w = 23
    gap_w = 12
    lbl_w = _measure_text(pill_lbl, scale=2, bold=True)
    content_x0 = px0 + max(8, ((px1 - px0) - (glyph_w + gap_w + lbl_w)) // 2)
    pill_cy = (py0 + py1) // 2
    _draw_crosshair_glyph(canvas, content_x0 + 11, pill_cy, color=pill_fg)
    _draw_text(
        canvas,
        content_x0 + glyph_w + gap_w,
        pill_cy - 7,
        pill_lbl,
        scale=2,
        color=pill_fg,
        bold=True,
    )

    stock_d = max(10.0, float(job.stock_diameter_mm or 40.0))
    _draw_text(
        canvas,
        24,
        410,
        _truncate_to_px(f"STOCK {stock_d:0.1f} MM", 190, scale=2),
        scale=2,
        color=0,
        bold=False,
    )

    if pos_on:
        wx = machine.wpos[0]
        wy = machine.wpos[1]
        half_span = max(5.0, stock_d * 0.5)

        tx = cx + int(round((wx / half_span) * radius))
        ty = cy - int(round((wy / half_span) * radius))
        tx = max(cx - radius + 6, min(cx + radius - 6, tx))
        ty = max(cy - radius + 6, min(cy + radius - 6, ty))
        _draw_halo_crosshair(canvas, tx, ty)

        pos_lbl = _truncate_to_px(f"X {wx:+.2f}  Y {wy:+.2f}", 290, scale=2, bold=True)
        _draw_text(canvas, 776, 410, pos_lbl, scale=2, color=0, bold=True, align="right")


# ----------------------------------------------------------------------------
# View 5: CAMERA (`y = [44..436)`) — 1-Bit Bayer-Dithered Live Camera + Controls
#   - Left viewport (`CAMERA_VIEWPORT_RECT = [16..592), [54..426)`): 576x372 frame
#   - Right controls (`x = [604..784)`): ZOOM, GLARE, AUTO POLL, REFRESH NOW
# ----------------------------------------------------------------------------
def dither_rgb_to_1bit(rgb: np.ndarray) -> np.ndarray:
    """Convert an `(H, W, 3)` uint8 RGB image to 1-bit `{0, 1}` using 8x8 Bayer ordered dithering."""
    arr = np.asarray(rgb, dtype=np.float32)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"Expected RGB array of shape (H, W, 3), got {arr.shape!r}")
    h, w = int(arr.shape[0]), int(arr.shape[1])
    if h == 0 or w == 0:
        return np.ones((h, w), dtype=np.uint8)
    luma = (0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]) / 255.0
    bayer = np.tile(_BAYER_8X8, (h // 8 + 1, w // 8 + 1))[:h, :w]
    return (luma >= bayer).astype(np.uint8)


def clear_eink_camera_cache() -> None:
    """Clear the cached 1-bit Bayer-dithered camera frames."""
    with _EINK_CAM_CACHE_LOCK:
        _EINK_CAM_CACHE.clear()


def get_cached_eink_camera_bitmap(
    cam: Z1CameraManager,
    *,
    width: int = _EINK_CAM_TARGET_W,
    height: int = _EINK_CAM_TARGET_H,
    cam_zoom: bool = False,
    cam_glare: bool = True,
    max_age_sec: float = _EINK_CAM_CACHE_REFRESH_SEC,
    cold_wait_sec: float = _EINK_CAM_COLD_WAIT_SEC,
) -> Optional[np.ndarray]:
    """
    Return a cached 1-bit Bayer-dithered camera bitmap `(H, W)` uint8 `{0, 1}`.

    - On a warm stream, returns instantaneously from cache if `frame_seq` is unchanged
      or was refreshed within `max_age_sec` (default 2.5s).
    - On a cold stream (`latest is None`), waits up to `cold_wait_sec` (default 2.5s)
      for the first frame before falling back to `None`.
    """
    latest = cam.get_latest_frame()
    if latest is None and cold_wait_sec > 0.0:
        latest = cam.wait_for_frame(0, timeout=float(cold_wait_sec))
    if latest is None:
        return None

    w_eff = max(16, int(width))
    h_eff = max(16, int(height))
    zoom_flag = 1 if cam_zoom else 0
    glare_flag = 1 if cam_glare else 0
    cache_key = (id(cam), w_eff, h_eff, zoom_flag, glare_flag)
    now = time.monotonic()

    with _EINK_CAM_CACHE_LOCK:
        cached = _EINK_CAM_CACHE.get(cache_key)
        if cached is not None:
            cached_seq, cached_mono, cached_bmp = cached
            if cached_seq == latest.seq or (max_age_sec > 0.0 and (now - cached_mono) < max_age_sec):
                _EINK_CAM_CACHE.move_to_end(cache_key)
                return cached_bmp

    try:
        rgb = decode_and_process_rgb(
            latest.data,
            width=w_eff,
            height=h_eff,
            crop=_CAM_DEFAULT_ROI_RECT if cam_zoom else None,
            enhance=bool(cam_glare),
        )
        bitmap = dither_rgb_to_1bit(rgb)
    except Exception:
        return None

    with _EINK_CAM_CACHE_LOCK:
        _EINK_CAM_CACHE[cache_key] = (latest.seq, now, bitmap)
        _EINK_CAM_CACHE.move_to_end(cache_key)
        while len(_EINK_CAM_CACHE) > _EINK_CAM_CACHE_MAX:
            _EINK_CAM_CACHE.popitem(last=False)
    return bitmap


def get_eink_camera_bitmap_for_service(
    svc: MonitorService,
    st: MonitorStatus,
    *,
    cam_zoom: bool = False,
    cam_glare: bool = True,
) -> Optional[np.ndarray]:
    """
    Touch the 180s camera cooldown when *svc* is live/demo (never when disconnected/shutdown)
    and return the periodic cached 1-bit Bayer-dithered camera bitmap.
    """
    cam = getattr(svc, "camera_manager", None)
    if cam is None:
        return None
    if st.connection.is_active:
        cam.touch_cooldown(_EINK_CAM_COOLDOWN_SEC)
        return get_cached_eink_camera_bitmap(
            cam,
            cam_zoom=cam_zoom,
            cam_glare=cam_glare,
        )
    if cam.get_latest_frame() is not None:
        return get_cached_eink_camera_bitmap(
            cam,
            cam_zoom=cam_zoom,
            cam_glare=cam_glare,
            cold_wait_sec=0.0,
        )
    return None


def _format_cam_poll_label(cam_poll: int) -> str:
    sec = max(0, int(cam_poll))
    if sec <= 0:
        return "AUTO: MANUAL"
    if sec >= 60 and (sec % 60) == 0:
        return f"AUTO: {sec // 60}M"
    return f"AUTO: {sec}S"


def _render_view_camera(
    canvas: np.ndarray,
    cam_zoom: int = 0,
    cam_glare: int = 1,
    cam_poll: int = 0,
    camera_bitmap: Optional[np.ndarray] = None,
) -> None:
    vx0, vy0, vx1, vy1 = CAMERA_VIEWPORT_RECT
    _draw_rect(canvas, vx0, vy0, vx1, vy1, color=1)
    _draw_rect(canvas, vx0, vy0, vx1, vy1, color=0, thickness=2)

    inner_x0, inner_y0 = vx0 + 2, vy0 + 2
    inner_x1, inner_y1 = vx1 - 2, vy1 - 2
    inner_w = inner_x1 - inner_x0
    inner_h = inner_y1 - inner_y0

    if camera_bitmap is not None and camera_bitmap.ndim == 2 and camera_bitmap.size > 0:
        bmp = (np.asarray(camera_bitmap) > 0).astype(np.uint8)
        bh, bw = int(bmp.shape[0]), int(bmp.shape[1])
        if bw > inner_w:
            sx0 = (bw - inner_w) // 2
            bmp = bmp[:, sx0 : sx0 + inner_w]
            bw = inner_w
        if bh > inner_h:
            sy0 = (bh - inner_h) // 2
            bmp = bmp[sy0 : sy0 + inner_h, :]
            bh = inner_h
        dx = inner_x0 + (inner_w - bw) // 2
        dy = inner_y0 + (inner_h - bh) // 2
        canvas[dy : dy + bh, dx : dx + bw] = bmp
    else:
        vcx = (vx0 + vx1) // 2
        vcy = (vy0 + vy1) // 2
        _draw_text(canvas, vcx, vcy - 22, "CAMERA OFFLINE", scale=3, color=0, bold=True, align="center")
        _draw_text(canvas, vcx, vcy + 14, "TAP REFRESH", scale=2, color=0, bold=False, align="center")

    zoom_on = bool(int(cam_zoom))
    glare_on = bool(int(cam_glare))

    def _draw_cam_button(rect: Tuple[int, int, int, int], label: str, inverted: bool = False) -> None:
        bx0, by0, bx1, by1 = rect
        bcx = (bx0 + bx1) // 2
        bh = by1 - by0
        inner_btn_w = (bx1 - bx0) - 14
        if inverted:
            _draw_rect(canvas, bx0, by0, bx1, by1, color=0)
            _draw_rect(canvas, bx0 + 3, by0 + 3, bx1 - 3, by1 - 3, color=1, thickness=1)
            fg = 1
        else:
            _draw_rect(canvas, bx0, by0, bx1, by1, color=1)
            _draw_rect(canvas, bx0, by0, bx1, by1, color=0, thickness=2)
            fg = 0
        fit_lbl = _truncate_to_px(label, inner_btn_w, scale=2, bold=True)
        _draw_text(
            canvas,
            bcx,
            by0 + (bh - 14) // 2,
            fit_lbl,
            scale=2,
            color=fg,
            bold=True,
            align="center",
        )

    _draw_cam_button(CAMERA_ZOOM_RECT, "ZOOM: 2X" if zoom_on else "ZOOM: 1X", inverted=zoom_on)
    _draw_cam_button(CAMERA_GLARE_RECT, "GLARE: ON" if glare_on else "GLARE: OFF", inverted=glare_on)
    _draw_cam_button(CAMERA_MODE_RECT, _format_cam_poll_label(int(cam_poll)), inverted=False)
    _draw_cam_button(CAMERA_REFRESH_RECT, "REFRESH NOW", inverted=False)


# ----------------------------------------------------------------------------
# View 6: CONTROL (`y = [44..436)`) — Live Work Coordinates + CNC Machine Controls
#   - Left panel (`x = [18..392), y = [56..424)`): LIVE WORK COORDINATES + separate progress lines
#   - Right panel (`x = [408..782), y = [56..424)`): MACHINE CONTROLS (100% CNC-only)
# ----------------------------------------------------------------------------
def _render_view_control(
    canvas: np.ndarray,
    machine: MachineTelemetry,
    job: JobProgress,
    segments: Sequence[SegmentProgress],
    tools: Sequence[ToolStageProgress],
    state_up: str,
    waiting_tool: bool,
    dt_now: datetime,
    bat: int = -1,
    chg: int = 0,
    show_pos: int = 0,
    qm_reason: Optional[str] = None,
    fw_mismatch: bool = False,
    scheduled_pause: Optional[ScheduledPauseInfo] = None,
) -> None:
    # Left Panel: `x = [18..392), y = [56..424)` (`374 px` wide)
    lx0, ly0, lx1, ly1 = 18, 56, 392, 424
    _draw_rect(canvas, lx0, ly0, lx1, ly1, color=0, thickness=2)
    _draw_rect(canvas, lx0, ly0, lx1, 90, color=0)
    _draw_text(canvas, lx0 + 14, 66, "LIVE WORK COORDINATES", scale=2, color=1, bold=True)

    wx = machine.wpos[0]
    wy = machine.wpos[1]
    wz = machine.wpos[2]

    # Strictly clamp within `max_px = 340` (`32 + 340 = 372 < 390`) so text NEVER overflows `x=392`
    _draw_text(canvas, 32, 108, _truncate_to_px(f"X: {wx:+8.3f} mm", 340, scale=3, bold=True), scale=3, color=0, bold=True)
    _draw_text(canvas, 32, 150, _truncate_to_px(f"Y: {wy:+8.3f} mm", 340, scale=3, bold=True), scale=3, color=0, bold=True)
    _draw_text(canvas, 32, 192, _truncate_to_px(f"Z: {wz:+8.3f} mm", 340, scale=3, bold=True), scale=3, color=0, bold=True)

    _draw_rect(canvas, 32, 236, 378, 238, color=0)

    overall_pct = job.overall_pct
    elap_str = format_duration_clock(machine.elapsed_sec)
    rem_job_sec = job.scaled_remaining_sec if job.loaded else None
    rem_str = format_duration_clock(rem_job_sec)
    now_wall_str = format_wall_clock_time(dt_now, "12h")
    rem_line = (
        f"REM: {rem_str} (FIN {format_wall_clock_time(dt_now + timedelta(seconds=max(0.0, float(rem_job_sec))), '12h')})"
        if rem_job_sec is not None
        else f"REMAINING: {rem_str}"
    )
    active_tool_full = _resolve_active_tool_name(machine, job, segments, tools)
    cur_op_clean = _clean_op_display(job.current_op_name, fallback="Idle")

    # Separate lines with compact spacing so Pause-After-Op button fits cleanly at `y=[370..416)`
    _draw_text(
        canvas,
        32,
        244,
        _truncate_to_px(f"DONE: {overall_pct:0.1f}%  |  ELAP: {elap_str}", 342, medium_7x10=True, bold=True),
        scale=1,
        color=0,
        bold=True,
        medium_7x10=True,
    )
    _draw_text(
        canvas,
        32,
        264,
        _truncate_to_px(rem_line, 342, medium_7x10=True, bold=True),
        scale=1,
        color=0,
        bold=True,
        medium_7x10=True,
    )
    _draw_text(
        canvas,
        32,
        284,
        _truncate_to_px(f"UPDATED: {now_wall_str}", 342, medium_7x10=True, bold=True),
        scale=1,
        color=0,
        bold=True,
        medium_7x10=True,
    )
    _draw_wrapped_fit(
        canvas,
        32,
        306,
        active_tool_full,
        max_px=342,
        max_lines=1,
        preferred_scale=2,
        color=0,
        bold=False,
    )
    _draw_wrapped_fit(
        canvas,
        32,
        334,
        cur_op_clean,
        max_px=342,
        max_lines=1,
        preferred_scale=2,
        color=0,
        bold=False,
    )

    # Right Panel: `x = [408..782), y = [56..424)` — 100% CNC-Only Machine Controls
    # Battery `%` lives in the shared top header (`HEADER_BATTERY_RECT`), and XY toggle lives on PREVIEW.
    _ = (bat, chg, show_pos)
    rx0, ry0, rx1, ry1 = 408, 56, 782, 424
    _draw_rect(canvas, rx0, ry0, rx1, ry1, color=0, thickness=2)
    _draw_rect(canvas, rx0, ry0, rx1, 90, color=0)
    _draw_text(canvas, rx0 + 14, 66, "MACHINE CONTROLS", scale=2, color=1, bold=True)

    is_paused = waiting_tool or state_up in ("HOLD", "PAUSE", "TOOL", "DOOR", "WAIT")
    hold_title = "RESUME" if is_paused else "HOLD"
    hold_sub = "CONTINUE CUT" if is_paused else "PAUSE FEED"
    feed_ov = int(round(machine.feed_override_pct or 100.0))
    spindle_ov = int(round(machine.spindle_override_pct or 100.0))

    def _draw_cnc_button(
        rect: Tuple[int, int, int, int],
        title: str,
        sublabel: Optional[str] = None,
        inverted: bool = False,
        disabled: bool = False,
    ) -> None:
        bx0, by0, bx1, by1 = rect
        bcx = (bx0 + bx1) // 2
        bh = by1 - by0
        inner_w = (bx1 - bx0) - 12
        if disabled:
            _draw_rect(canvas, bx0, by0, bx1, by1, color=1)
            # Checkerboard stippled 2px border so disabled button looks cleanly greyed out on 1-bit E-Ink
            for px in range(bx0, bx1):
                for t in range(2):
                    if ((px + by0 + t) & 1) == 0:
                        canvas[by0 + t, px] = 0
                    if ((px + by1 - 1 - t) & 1) == 0:
                        canvas[by1 - 1 - t, px] = 0
            for py in range(by0, by1):
                for t in range(2):
                    if ((bx0 + t + py) & 1) == 0:
                        canvas[py, bx0 + t] = 0
                    if ((bx1 - 1 - t + py) & 1) == 0:
                        canvas[py, bx1 - 1 - t] = 0
            fg = 0
        elif inverted:
            _draw_rect(canvas, bx0, by0, bx1, by1, color=0)
            _draw_rect(canvas, bx0 + 3, by0 + 3, bx1 - 3, by1 - 3, color=1, thickness=1)
            fg = 1
        else:
            _draw_rect(canvas, bx0, by0, bx1, by1, color=1)
            _draw_rect(canvas, bx0, by0, bx1, by1, color=0, thickness=2)
            fg = 0

        title_fit = _truncate_to_px(title, inner_w, scale=2, bold=not disabled)
        if sublabel:
            _draw_text(
                canvas,
                bcx,
                by0 + 14,
                title_fit,
                scale=2,
                color=fg,
                bold=not disabled,
                align="center",
                grey=disabled,
            )
            sub_med = _measure_text(sublabel, medium_7x10=True) <= inner_w
            _draw_text(
                canvas,
                bcx,
                by0 + 38,
                _truncate_to_px(sublabel, inner_w, scale=1, medium_7x10=sub_med),
                scale=1,
                color=fg,
                bold=False,
                align="center",
                medium_7x10=sub_med,
                grey=disabled,
            )
        else:
            _draw_text(
                canvas,
                bcx,
                by0 + (bh - 14) // 2,
                title_fit,
                scale=2,
                color=fg,
                bold=not disabled,
                align="center",
                grey=disabled,
            )

    # Row 1 (`y=98..162`): Left = HOLD / RESUME (becomes RESUME when paused/held); Right = ABORT (stop job)
    _draw_cnc_button(CONTROL_HOLD_RECT, hold_title, sublabel=hold_sub, inverted=is_paused)
    _draw_cnc_button(CONTROL_ABORT_RECT, "ABORT", sublabel="STOP JOB")

    # Row 2 (`y=174..238`): Feed Override (`-10%` | `FEED {feed_ov}% / RESET 100%` | `+10%`)
    _draw_cnc_button(CONTROL_FEED_DEC_RECT, "-10%")
    _draw_cnc_button(CONTROL_FEED_RESET_RECT, f"FEED {feed_ov}%", sublabel="RESET 100%")
    _draw_cnc_button(CONTROL_FEED_INC_RECT, "+10%")

    # Row 3 (`y=250..314`): Speed Override (`-10%` | `SPEED {spindle_ov}% / RESET 100%` | `+10%`)
    _draw_cnc_button(CONTROL_SPEED_DEC_RECT, "-10%")
    _draw_cnc_button(CONTROL_SPEED_RESET_RECT, f"SPEED {spindle_ov}%", sublabel="RESET 100%")
    _draw_cnc_button(CONTROL_SPEED_INC_RECT, "+10%")

    # Row 4 (`y=326..390`): Left = QUICK MOVE (greyed out with reason when CNC not ready); Right = UNLOCK
    if qm_reason:
        _draw_cnc_button(CONTROL_JOG_RECT, "QUICK MOVE", sublabel=qm_reason, disabled=True)
    else:
        _draw_cnc_button(CONTROL_JOG_RECT, "QUICK MOVE")
    _draw_cnc_button(
        CONTROL_UNLOCK_RECT,
        "UNLOCK",
        sublabel="CLEAR ALARM",
        inverted=(state_up == "ALARM"),
    )

    # Left panel bottom button (`x=[28..382), y=[370..416)`): Pause After Current Op toggle
    sp = scheduled_pause or ScheduledPauseInfo()
    sp_armed = bool(sp.current_op_armed)
    sp_elig = bool(sp.current_op_eligible)
    _draw_cnc_button(
        (28, 370, 382, 416),
        "PAUSE AFTER OP: ON" if sp_armed else "PAUSE AFTER OP",
        sublabel="TAP TO CANCEL" if sp_armed else ("AUTO HOLD AT OP END" if sp_elig else "UNAVAILABLE FOR OP"),
        inverted=sp_armed,
        disabled=(not sp_armed and not sp_elig),
    )

    if fw_mismatch:
        _draw_rect(canvas, rx0 + 10, 396, rx1 - 10, 418, color=0)
        _draw_text(
            canvas,
            (rx0 + rx1) // 2,
            402,
            "FW OUTDATED - UPDATE XTEINK",
            scale=1,
            color=1,
            bold=True,
            align="center",
            medium_7x10=True,
        )


# ----------------------------------------------------------------------------
# Public Render & Encoder Entrypoints
# ----------------------------------------------------------------------------
def render_eink_canvas(
    status: MonitorStatus | Mapping[str, Any],
    view: str = "overview",
    bat: int = -1,
    bat_mv: int = 0,
    chg: int = 0,
    sel_op: int = -1,
    show_pos: int = 0,
    now_epoch: Optional[float] = None,
    cam_zoom: int = 0,
    cam_glare: int = 1,
    cam_poll: int = 0,
    camera_bitmap: Optional[np.ndarray] = None,
    fw_mismatch: bool = False,
) -> np.ndarray:
    """
    Render an 800x480 1-bit monochrome (`uint8` `1=white`, `0=black`) Xteink X4
    dashboard across all 7 calm views (`overview`, `clock`, `tools`, `ops`, `preview`, `camera`, `control`).
    """
    _ = bat_mv
    if str(view or "").strip().lower() == "sleep":
        return render_sleep_screen_1bit(
            status,
            orient="preview_landscape",
            clock_fmt="12h",
            now_epoch=now_epoch,
            bat=int(bat),
        )
    canvas = np.ones((EINK_HEIGHT, EINK_WIDTH), dtype=np.uint8)
    dt_now = (
        datetime.fromtimestamp(float(now_epoch)).astimezone()
        if now_epoch is not None
        else datetime.now().astimezone()
    )

    st = MonitorStatus.ensure(status)
    conn = st.connection
    machine = st.machine
    job = st.job
    ntc = st.next_tool_change
    segments = st.segments
    tools = _resolve_ordered_tools(st, segments)

    mode = (conn.mode or "disconnected").lower()
    connected = conn.is_active
    raw_state = machine.state or "Idle"
    state_up = raw_state.upper()
    waiting_tool = ntc.waiting_now or state_up == "TOOL"

    feed_ov = int(round(machine.feed_override_pct or 100.0))
    spindle_ov = int(round(machine.spindle_override_pct or 100.0))

    raw_job_title = (job.title or "").strip()
    fallback_fname = (job.filename or machine.sd_filename or "").strip()
    job_title = _clean_display_title(raw_job_title, fallback_filename=fallback_fname)

    norm_view = normalize_eink_view(view)
    tab_idx = VALID_EINK_VIEWS.index(norm_view)

    _draw_shared_top_header(
        canvas,
        mode=mode,
        connected=connected,
        state_up=state_up,
        waiting_tool=waiting_tool,
        job_title=job_title,
        feed_ov=feed_ov,
        spindle_ov=spindle_ov,
        bat=int(bat),
        chg=int(chg),
    )

    if norm_view == "clock":
        _render_view_clock(
            canvas,
            machine,
            job,
            ntc,
            segments,
            tools,
            state_up,
            waiting_tool,
            dt_now,
            sd_transfer=st.sd_transfer,
            scheduled_pause=st.scheduled_pause,
        )
    elif norm_view == "tools":
        _render_view_tools(canvas, job, ntc, tools, dt_now)
    elif norm_view == "ops":
        _render_view_ops(canvas, job, segments, int(sel_op), dt_now)
    elif norm_view == "preview":
        _render_view_preview(canvas, machine, job, show_pos=int(show_pos))
    elif norm_view == "camera":
        _render_view_camera(
            canvas,
            cam_zoom=int(cam_zoom),
            cam_glare=int(cam_glare),
            cam_poll=int(cam_poll),
            camera_bitmap=camera_bitmap,
        )
    elif norm_view == "control":
        _render_view_control(
            canvas,
            machine,
            job,
            segments,
            tools,
            state_up,
            waiting_tool,
            dt_now,
            bat=int(bat),
            chg=int(chg),
            show_pos=int(show_pos),
            qm_reason=_quick_move_block_reason(st),
            fw_mismatch=fw_mismatch,
            scheduled_pause=st.scheduled_pause,
        )
    else:
        _render_view_overview(
            canvas,
            machine,
            job,
            ntc,
            segments,
            tools,
            state_up,
            waiting_tool,
            int(sel_op),
            dt_now,
            sd_transfer=st.sd_transfer,
            scheduled_pause=st.scheduled_pause,
        )

    _draw_bottom_touch_tab_bar(canvas, active_tab=tab_idx)
    return canvas


def render_eink_raw_1bit(
    status: MonitorStatus | Mapping[str, Any],
    view: str = "overview",
    bat: int = -1,
    bat_mv: int = 0,
    chg: int = 0,
    sel_op: int = -1,
    show_pos: int = 0,
    now_epoch: Optional[float] = None,
    cam_zoom: int = 0,
    cam_glare: int = 1,
    cam_poll: int = 0,
    camera_bitmap: Optional[np.ndarray] = None,
    fw_mismatch: bool = False,
) -> bytes:
    """
    Encode `800x480` 1-bit monochrome screen into exact 48,000 bytes (`800 * 480 // 8`)
    row-major MSB-first (`1=white`, `0=black`) for Xteink X4 `SSD1677` partial refresh.
    """
    canvas = render_eink_canvas(
        status,
        view=view,
        bat=bat,
        bat_mv=bat_mv,
        chg=chg,
        sel_op=sel_op,
        show_pos=show_pos,
        now_epoch=now_epoch,
        cam_zoom=cam_zoom,
        cam_glare=cam_glare,
        cam_poll=cam_poll,
        camera_bitmap=camera_bitmap,
        fw_mismatch=fw_mismatch,
    )
    packed = np.packbits(canvas, axis=1, bitorder="big")
    raw = packed.tobytes()
    assert len(raw) == EINK_RAW_BYTES
    return raw


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_1bit_png_bytes(canvas_01: np.ndarray) -> bytes:
    """
    Pure-NumPy + `zlib` encoder producing a crisp 1-bit grayscale PNG for any `(H, W)`
    binary canvas (`1=white`, `0=black`), with zero Pillow or external font dependencies.
    """
    arr = (np.asarray(canvas_01) > 0).astype(np.uint8)
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D canvas array, got shape={arr.shape!r}")
    height, width = arr.shape
    packed = np.packbits(arr, axis=1, bitorder="big")  # shape (H, ceil(W/8))
    row_bytes = packed.shape[1]
    scanlines = np.empty((height, row_bytes + 1), dtype=np.uint8)
    scanlines[:, 0] = 0  # PNG filter type 0 (None)
    scanlines[:, 1:] = packed

    ihdr = struct.pack(">IIBBBBB", int(width), int(height), 1, 0, 0, 0, 0)
    idat = zlib.compress(scanlines.tobytes(), level=6)

    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def encode_1bit_bmp_bytes(canvas_01: np.ndarray) -> bytes:
    """
    Encode a 2D binary canvas (`0=black`, `1=white`) into an uncompressed 1-bit Windows BMP
    (`BITMAPINFOHEADER` `biSize=40`, `biPlanes=1`, `biBitCount=1`, `biCompression=0`, 2-color
    palette, bottom-up 4-byte-aligned MSB-first rows).

    For `480 x 800` (`canvas_01.shape == (800, 480)`), `row_stride == 60` and total size is
    exact `48,062` bytes (`14 + 40 + 8 + 48,000`), hitting CrossPoint Reader's `SleepActivity`
    `screenReady` fast path with zero SD-cache conversion or grayscale multi-pass overhead.
    """
    arr = (np.asarray(canvas_01) > 0).astype(np.uint8)
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D canvas array, got shape={arr.shape!r}")
    height, width = arr.shape
    row_stride = ((width + 31) // 32) * 4
    image_size = row_stride * height
    header_offset = 14 + 40 + 8
    file_size = header_offset + image_size

    # Bottom-up scanline order (`biHeight > 0` for maximum viewer + CrossPoint Bitmap.cpp compatibility)
    bottom_up = arr[::-1, :]
    packed = np.packbits(bottom_up, axis=1, bitorder="big")
    if packed.shape[1] < row_stride:
        padded = np.zeros((height, row_stride), dtype=np.uint8)
        padded[:, : packed.shape[1]] = packed
        packed = padded

    file_hdr = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, header_offset)
    dib_hdr = struct.pack(
        "<IiiHHIIiiII",
        40,  # biSize
        int(width),  # biWidth
        int(height),  # biHeight (positive = bottom-up)
        1,  # biPlanes
        1,  # biBitCount
        0,  # biCompression (BI_RGB)
        int(image_size),  # biSizeImage
        2835,  # biXPelsPerMeter (~72 DPI)
        2835,  # biYPelsPerMeter (~72 DPI)
        2,  # biClrUsed
        2,  # biClrImportant
    )
    # Index 0 = Black (B,G,R,0), Index 1 = White (B,G,R,0)
    palette = b"\x00\x00\x00\x00\xff\xff\xff\x00"
    return file_hdr + dib_hdr + palette + packed.tobytes()


_MONTH_ABBR: Tuple[str, ...] = (
    "JAN",
    "FEB",
    "MAR",
    "APR",
    "MAY",
    "JUN",
    "JUL",
    "AUG",
    "SEP",
    "OCT",
    "NOV",
    "DEC",
)


def _coerce_local_dt(dt_or_epoch: Any) -> datetime:
    if isinstance(dt_or_epoch, datetime):
        return dt_or_epoch
    return datetime.fromtimestamp(float(dt_or_epoch))


def format_wall_clock_time(dt_val: Any, clock_fmt: str = "12h") -> str:
    """Format local wall-clock time as `11:14 PM` (`12h`, no leading zero) or `23:14` (`24h`)."""
    dt_obj = _coerce_local_dt(dt_val)
    fmt = str(clock_fmt or "12h").strip().lower()
    if fmt in ("24h", "24"):
        return f"{dt_obj.hour:02d}:{dt_obj.minute:02d}"
    hr12 = dt_obj.hour % 12 or 12
    ampm = "PM" if dt_obj.hour >= 12 else "AM"
    return f"{hr12}:{dt_obj.minute:02d} {ampm}"


def format_sleep_date_time(dt_val: Any, clock_fmt: str = "12h") -> str:
    """Format calendar date + wall-clock time as `NOV 14, 11:14 PM` (`12h`) or `NOV 14, 23:14` (`24h`)."""
    dt_obj = _coerce_local_dt(dt_val)
    month_lbl = _MONTH_ABBR[max(0, min(11, int(dt_obj.month) - 1))]
    return f"{month_lbl} {int(dt_obj.day)}, {format_wall_clock_time(dt_obj, clock_fmt=clock_fmt)}"


def format_sleep_target_time(dt_target: Any, dt_now: Any, clock_fmt: str = "12h") -> str:
    """
    Format sleep-screen completion / tool-swap wall-clock time:
    - Same calendar day as `dt_now`: omit the date (`2:42 AM` / `02:42`)
    - Different calendar day (crosses midnight): include the date (`NOV 15, 12:28 AM` / `NOV 15, 00:28`)
    """
    tgt_obj = _coerce_local_dt(dt_target)
    now_obj = _coerce_local_dt(dt_now)
    if tgt_obj.date() == now_obj.date():
        return format_wall_clock_time(tgt_obj, clock_fmt=clock_fmt)
    return format_sleep_date_time(tgt_obj, clock_fmt=clock_fmt)


def _fit_scale_max(
    text: str,
    max_px: int,
    candidates: Tuple[int, ...] = (8, 6, 5, 4, 3, 2, 1),
    bold: bool = True,
) -> int:
    for sc in candidates:
        extra = 2 if (bold and sc >= 8) else (1 if bold else 0)
        if _measure_text(text, scale=sc) + extra <= max_px:
            return sc
    return candidates[-1]


def normalize_sleep_orient(orient: Optional[str], default: str = "landscape") -> str:
    """Normalize sleep-screen orientation (`landscape`, `landscape_ccw`, `portrait`, `preview_landscape`)."""
    o = str(orient or default).strip().lower()
    if o in ("landscape", "landscape_cw", "cw"):
        return "landscape"
    if o in ("landscape_ccw", "ccw"):
        return "landscape_ccw"
    if o in ("portrait", "vertical"):
        return "portrait"
    if o in ("preview_landscape", "preview", "landscape_upright", "upright"):
        return "preview_landscape"
    return normalize_sleep_orient(default, default="landscape") if o != default else "landscape"


def _extract_sleep_context(
    status: MonitorStatus | Mapping[str, Any],
    clock_fmt: str,
    now_epoch: Optional[float],
    bat: int = -1,
) -> SleepRenderContext:
    dt_now = (
        datetime.fromtimestamp(float(now_epoch)).astimezone()
        if now_epoch is not None
        else datetime.now().astimezone()
    )
    captured_str = format_sleep_date_time(dt_now, clock_fmt=clock_fmt)
    captured_time_only = format_wall_clock_time(dt_now, clock_fmt=clock_fmt)

    st = MonitorStatus.ensure(status)
    conn = st.connection
    machine = st.machine
    job = st.job
    ntc = st.next_tool_change
    segments = list(st.segments)
    tools = _resolve_ordered_tools(st, segments)

    connected = conn.is_active
    raw_state = machine.state or "Idle"
    state_up = raw_state.upper()
    waiting_tool = connected and (ntc.waiting_now or state_up == "TOOL")
    has_upcoming = ntc.has_upcoming
    job_loaded = job.loaded

    feed_ov = int(round(machine.feed_override_pct or 100.0))
    spindle_ov = int(round(machine.spindle_override_pct or 100.0))

    raw_job_title = (job.title or "").strip()
    fallback_fname = (job.filename or machine.sd_filename or "").strip()
    job_title = _clean_display_title(raw_job_title, fallback_filename=fallback_fname)

    overall_pct = max(0.0, min(100.0, float(job.overall_pct or machine.file_pct or 0.0)))
    pct_int = int(round(overall_pct))
    elapsed_sec = max(0.0, machine.elapsed_sec)
    rem_job_sec = max(0.0, float(job.scaled_remaining_sec or 0.0))
    scaled_total_sec = max(0.0, float(job.scaled_total_sec or job.base_total_sec or 0.0))
    eta_tc_sec = max(0.0, float(ntc.eta_sec or 0.0))

    dt_tc = dt_now + timedelta(seconds=eta_tc_sec)
    dt_done = dt_now + timedelta(seconds=rem_job_sec)
    tc_wall_str = format_sleep_target_time(dt_tc, dt_now, clock_fmt=clock_fmt)
    done_wall_str = format_sleep_target_time(dt_done, dt_now, clock_fmt=clock_fmt)

    next_t_num = ntc.next_tool_number
    if next_t_num is None and waiting_tool:
        next_t_num = machine.target_tool
    next_t_name = ntc.next_tool_name or (
        "Wireless Probe"
        if next_t_num == 0
        else (f"Tool T{next_t_num}" if next_t_num is not None else "Manual Tool")
    )
    next_op_name = _clean_op_display(ntc.next_op_name, fallback="Next Pass")
    rem_swaps = max(0, ntc.remaining_tool_changes)

    active_tool_full = _resolve_active_tool_name(machine, job, segments, tools)
    cur_op_clean = _clean_op_display(job.current_op_name, fallback=job_title)

    if not connected:
        header_status = "OFFLINE"
    elif waiting_tool:
        header_status = "TOOL CHANGE"
    elif state_up in ("IDLE", "RUN", "HOLD", "PAUSE", "HALT", "ALARM", "HOME", "WAIT", "SLEEP"):
        header_status = state_up
    else:
        header_status = state_up or "IDLE"

    bat_clamped = int(bat) if (bat is not None and 0 <= int(bat) <= 100) else -1

    return SleepRenderContext(
        dt_now=dt_now,
        captured_str=captured_str,
        captured_time_only=captured_time_only,
        bat=bat_clamped,
        connected=connected,
        state_up=state_up,
        waiting_tool=waiting_tool,
        has_upcoming=has_upcoming,
        job_loaded=job_loaded,
        feed_ov=feed_ov,
        spindle_ov=spindle_ov,
        job_title=job_title,
        overall_pct=overall_pct,
        pct_int=pct_int,
        elapsed_sec=elapsed_sec,
        rem_job_sec=rem_job_sec,
        scaled_total_sec=scaled_total_sec,
        tc_wall_str=tc_wall_str,
        done_wall_str=done_wall_str,
        next_t_num=next_t_num,
        next_t_name=next_t_name,
        next_op_name=next_op_name,
        rem_swaps=rem_swaps,
        active_tool_full=active_tool_full,
        cur_op_clean=cur_op_clean,
        header_status=header_status,
        segments=segments,
        tools=tools,
    )


def _render_sleep_landscape_800x480(
    ctx: SleepRenderContext,
    sd_transfer: Optional[SdTransferProgress] = None,
) -> np.ndarray:
    """Render an upright `800 x 480` (`shape=(480, 800)`) static sleep snapshot with NO bottom tab bar."""
    canvas = np.ones((EINK_HEIGHT, EINK_WIDTH), dtype=np.uint8)

    # 1. Top Header Bar [0..48) with prominent inverted CAPTURED badge (+ optional reader battery %)
    _draw_rect(canvas, 0, 0, EINK_WIDTH, 48, color=0)
    left_end = _draw_text(canvas, 16, 17, ctx.header_status, scale=2, color=1, bold=True)

    cap_badge_txt = f"CAPTURED {ctx.captured_str}"
    cap_w = _measure_text(cap_badge_txt, medium_7x10=True)
    pill_x1 = 786
    pill_x0 = pill_x1 - cap_w - 18
    _draw_rect(canvas, pill_x0, 9, pill_x1, 39, color=1)
    _draw_text(
        canvas,
        (pill_x0 + pill_x1) // 2,
        19,
        cap_badge_txt,
        scale=1,
        color=0,
        bold=True,
        align="center",
        medium_7x10=True,
    )

    right_bound_x = pill_x0 - 16
    bat_val = ctx.bat
    if 0 <= bat_val <= 100:
        bat_lbl = f"{bat_val}%"
        bw = _measure_text(bat_lbl, scale=2)
        bat_text_x1 = pill_x0 - 14
        icon_x1 = bat_text_x1 - bw - 5
        icon_x0 = icon_x1 - 22
        if icon_x0 >= left_end + 14:
            _draw_text(canvas, bat_text_x1, 17, bat_lbl, scale=2, color=1, bold=True, align="right")
            _draw_rect(canvas, icon_x0, 16, icon_x1 - 2, 32, color=1, thickness=2)
            _draw_rect(canvas, icon_x1 - 2, 21, icon_x1, 27, color=1)
            fill_px = int(round((14 * bat_val) / 100.0))
            if fill_px > 0:
                _draw_rect(canvas, icon_x0 + 3, 19, icon_x0 + 3 + fill_px, 29, color=1)
            right_bound_x = icon_x0 - 16

    min_title_x = left_end + 16
    max_title_x = right_bound_x
    avail_w = max_title_x - min_title_x
    if avail_w >= 48:
        title = ctx.job_title
        if _measure_text(title, scale=2) <= avail_w:
            tw = _measure_text(title, scale=2)
            tx = max(min_title_x, min(max_title_x - tw, (min_title_x + max_title_x - tw) // 2))
            _draw_text(canvas, tx, 17, title, scale=2, color=1, bold=True)
        elif _measure_text(title, medium_7x10=True) <= avail_w:
            tw = _measure_text(title, medium_7x10=True)
            tx = max(min_title_x, min(max_title_x - tw, (min_title_x + max_title_x - tw) // 2))
            _draw_text(canvas, tx, 19, title, scale=1, color=1, bold=True, medium_7x10=True)
        else:
            fit_t = _truncate_to_px(title, avail_w, medium_7x10=True)
            tw = _measure_text(fit_t, medium_7x10=True)
            tx = max(min_title_x, min(max_title_x - tw, (min_title_x + max_title_x - tw) // 2))
            _draw_text(canvas, tx, 19, fit_t, scale=1, color=1, bold=True, medium_7x10=True)

    # 2. Hero Point-in-Time Card [60..286)
    hx0, hy0, hx1, hy1 = 20, 60, 780, 286
    if ctx.waiting_tool:
        _draw_rect(canvas, hx0, hy0, hx1, hy1, color=0, thickness=3)
        _draw_rect(canvas, hx0, hy0, hx1, hy0 + 46, color=0)
        _draw_text(
            canvas,
            400,
            hy0 + 16,
            "TOOL CHANGE REQUIRED NOW",
            scale=2,
            color=1,
            bold=True,
            align="center",
        )
        t_lbl = f"T{ctx.next_t_num}" if ctx.next_t_num is not None else "TOOL"
        _draw_text(canvas, 400, 120, f"LOAD {t_lbl}", scale=7, color=0, bold=True, align="center")
        _draw_wrapped_fit(
            canvas,
            400,
            184,
            ctx.next_t_name,
            max_px=700,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=True,
            align="center",
        )
        sub_alert = f"PAUSED (CAPTURED {ctx.captured_str})  -  NEXT: {ctx.next_op_name}"
        _draw_wrapped_fit(
            canvas,
            400,
            252,
            sub_alert,
            max_px=710,
            max_lines=1,
            preferred_scale=2,
            color=0,
            bold=False,
            align="center",
        )
    elif ctx.connected and ctx.state_up == "RUN" and ctx.has_upcoming:
        _draw_rect(canvas, hx0, hy0, hx1, hy1, color=0, thickness=2)
        _draw_text(canvas, 400, 74, "NEXT TOOL CHANGE AT", scale=2, color=0, bold=True, align="center")
        tc_sc = _fit_scale_max(ctx.tc_wall_str, 708, candidates=(8, 6, 5, 4, 3, 2))
        tc_y = 104 if tc_sc >= 7 else (112 if tc_sc >= 5 else 122)
        _draw_text(canvas, 400, tc_y, ctx.tc_wall_str, scale=tc_sc, color=0, bold=True, align="center")
        _draw_rect(canvas, 48, 174, 752, 176, color=0)
        t_prefix = f"T{ctx.next_t_num}  " if ctx.next_t_num is not None else ""
        _draw_wrapped_fit(
            canvas,
            400,
            188,
            f"{t_prefix}{ctx.next_t_name}",
            max_px=700,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=True,
            align="center",
        )
        swaps = ctx.rem_swaps
        swaps_txt = f"{swaps} TOOL SWAP{'S' if swaps != 1 else ''} LEFT"
        _draw_wrapped_fit(
            canvas,
            400,
            252,
            f"UPCOMING: {ctx.next_op_name}  ({swaps_txt})",
            max_px=710,
            max_lines=1,
            preferred_scale=2,
            color=0,
            bold=False,
            align="center",
        )
    elif ctx.connected and ctx.state_up == "RUN" and ctx.job_loaded:
        _draw_rect(canvas, hx0, hy0, hx1, hy1, color=0, thickness=2)
        _draw_text(canvas, 400, 74, "ESTIMATED COMPLETION AT", scale=2, color=0, bold=True, align="center")
        done_sc = _fit_scale_max(ctx.done_wall_str, 708, candidates=(8, 6, 5, 4, 3, 2))
        done_y = 104 if done_sc >= 7 else (112 if done_sc >= 5 else 122)
        _draw_text(canvas, 400, done_y, ctx.done_wall_str, scale=done_sc, color=0, bold=True, align="center")
        _draw_rect(canvas, 48, 174, 752, 176, color=0)
        _draw_wrapped_fit(
            canvas,
            400,
            188,
            ctx.active_tool_full,
            max_px=700,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=True,
            align="center",
        )
        _draw_wrapped_fit(
            canvas,
            400,
            252,
            ctx.cur_op_clean,
            max_px=710,
            max_lines=1,
            preferred_scale=2,
            color=0,
            bold=False,
            align="center",
        )
    else:
        _draw_rect(canvas, hx0, hy0, hx1, hy1, color=0, thickness=2)
        if not ctx.connected:
            eyebrow = f"SLEEP SNAPSHOT  -  CAPTURED {ctx.captured_str}"
            hero_txt = "MONITOR OFFLINE"
            hero_scale = 5
            line1 = (
                f"LOADED JOB: {ctx.job_title}"
                if ctx.job_loaded
                else "Connect to Makera Z1 on Wi-Fi or start Demo Simulator"
            )
            line2 = (
                f"{len(ctx.tools)} TOOLS  -  EST. RUN {format_duration_clock(ctx.scaled_total_sec)}"
                if ctx.job_loaded
                else "Updates automatically on every CrossPoint sleep transition"
            )
        elif ctx.state_up in ("HOLD", "PAUSE", "WAIT", "HALT", "ALARM"):
            eyebrow = "CNC ALARM / HALTED" if ctx.state_up in ("HALT", "ALARM") else "CNC FEED HOLD / PAUSED"
            hero_txt = f"PAUSED AT {ctx.captured_str}"
            hero_scale = _fit_scale_max(hero_txt, 708, candidates=(4, 3, 2))
            if ctx.has_upcoming and ctx.next_t_num is not None:
                line1 = f"NEXT TOOL: T{ctx.next_t_num}  {ctx.next_t_name}"
            elif ctx.job_loaded:
                line1 = ctx.active_tool_full
            else:
                line1 = ctx.job_title
            line2 = (
                f"+{format_duration_clock(ctx.rem_job_sec)} AFTER RESUME  ({ctx.pct_int}% DONE)"
                if ctx.job_loaded
                else f"CAPTURED {ctx.captured_str}"
            )
        elif ctx.job_loaded and ctx.overall_pct >= 99.9:
            eyebrow = f"FINISHED SNAPSHOT  -  CAPTURED {ctx.captured_str}"
            hero_txt = "JOB COMPLETE"
            hero_scale = 6
            line1 = ctx.job_title
            line2 = f"100% DONE  -  ELAPSED {format_duration_clock(ctx.elapsed_sec)}"
        elif ctx.state_up == "RUN":
            eyebrow = f"RUNNING ON Z1  -  CAPTURED {ctx.captured_str}"
            hero_txt = f"{ctx.pct_int}% DONE"
            hero_scale = 6
            line1 = ctx.job_title
            line2 = "Load active .NC job in Z1 Monitor for wall-clock finish"
        else:
            eyebrow = f"STANDBY SNAPSHOT  -  CAPTURED {ctx.captured_str}"
            hero_txt = "CNC IDLE"
            hero_scale = 6
            line1 = (
                f"READY: {ctx.job_title} ({len(ctx.tools)} TOOLS)"
                if ctx.job_loaded
                else "Machine idle - ready for next CNC job"
            )
            line2 = (
                f"EST. RUN {format_duration_clock(ctx.scaled_total_sec)}  ({ctx.pct_int}% DONE)"
                if ctx.job_loaded
                else f"CAPTURED {ctx.captured_str}"
            )

        _draw_text(canvas, 400, 76, _truncate_to_px(eyebrow, 720, scale=2), scale=2, color=0, bold=True, align="center")
        hero_y = 114 if hero_scale >= 5 else (124 if hero_scale >= 4 else 132)
        _draw_text(canvas, 400, hero_y, hero_txt, scale=hero_scale, color=0, bold=True, align="center")
        _draw_rect(canvas, 48, 178, 752, 180, color=0)
        _draw_wrapped_fit(
            canvas,
            400,
            192,
            line1,
            max_px=700,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=True,
            align="center",
        )
        _draw_wrapped_fit(
            canvas,
            400,
            252,
            line2,
            max_px=710,
            max_lines=1,
            preferred_scale=2,
            color=0,
            bold=False,
            align="center",
        )

    # 3. Proportional Segmented Timeline Bar [304..364) (or Active SD Upload / Download Progress Banner)
    if sd_transfer is not None and sd_transfer.active:
        _draw_sd_transfer_banner(canvas, sd_transfer, x0=20, y0=306, x1=780, y1=360)
    else:
        _draw_segmented_timeline_bar(
            canvas,
            ctx.segments,
            ctx.overall_pct,
            x0=20,
            y0=322,
            bar_w=760,
            bar_h=34,
            draw_tc_flags=True,
        )

    # 4. Bottom Completion & Progress Cards [376..462) (NO bottom touch tab bar!)
    lx0, ly0, lx1, ly1 = 20, 376, 524, 462
    _draw_rect(canvas, lx0, ly0, lx1, ly1, color=0, thickness=2)
    if ctx.waiting_tool:
        _draw_text(
            canvas,
            lx0 + 16,
            ly0 + 12,
            _truncate_to_px(f"POST-SWAP FINISH  (AS OF {ctx.captured_time_only})", 468, scale=1),
            scale=1,
            color=0,
            bold=True,
        )
        rem_txt = f"+{format_duration_clock(ctx.rem_job_sec)} AFTER RESUME"
        rem_sc = 3 if _measure_text(rem_txt, scale=3) <= (lx1 - lx0 - 32) else 2
        _draw_text(canvas, lx0 + 16, ly0 + 36, rem_txt, scale=rem_sc, color=0, bold=True)
    elif ctx.connected and ctx.state_up == "RUN" and ctx.has_upcoming:
        _draw_text(canvas, lx0 + 16, ly0 + 12, "EST. COMPLETION AT", scale=2, color=0, bold=True)
        done_card_sc = _fit_scale_max(ctx.done_wall_str, 364, candidates=(4, 3, 2))
        done_card_y = ly0 + 38 if done_card_sc >= 4 else ly0 + 44
        _draw_text(canvas, lx0 + 16, done_card_y, ctx.done_wall_str, scale=done_card_sc, color=0, bold=True)
        _draw_text(
            canvas,
            lx1 - 16,
            ly0 + 48,
            f"{len(ctx.tools)} TOOLS",
            scale=2,
            color=0,
            bold=True,
            align="right",
        )
    elif ctx.connected and ctx.state_up == "RUN" and ctx.job_loaded:
        _draw_text(canvas, lx0 + 16, ly0 + 12, "FINAL TOOL STAGE", scale=2, color=0, bold=True)
        _draw_text(canvas, lx0 + 16, ly0 + 42, "FINAL TOOL  -  0 SWAPS LEFT", scale=2, color=0, bold=True)
    elif ctx.state_up in ("HOLD", "PAUSE", "WAIT") and ctx.job_loaded:
        _draw_text(
            canvas,
            lx0 + 16,
            ly0 + 12,
            _truncate_to_px(f"REMAINING AFTER RESUME  (AS OF {ctx.captured_time_only})", 468, scale=1),
            scale=1,
            color=0,
            bold=True,
        )
        _draw_text(
            canvas,
            lx0 + 16,
            ly0 + 36,
            f"+{format_duration_clock(ctx.rem_job_sec)} LEFT",
            scale=3,
            color=0,
            bold=True,
        )
    else:
        _draw_text(canvas, lx0 + 16, ly0 + 12, "SNAPSHOT CAPTURED AT", scale=1, color=0, bold=True)
        cap_card_sc = _fit_scale_max(ctx.captured_str, 468, candidates=(4, 3, 2))
        cap_card_y = ly0 + 36 if cap_card_sc >= 4 else ly0 + 42
        _draw_text(canvas, lx0 + 16, cap_card_y, ctx.captured_str, scale=cap_card_sc, color=0, bold=True)

    rx0, ry0, rx1, ry1 = 538, 376, 780, 462
    _draw_rect(canvas, rx0, ry0, rx1, ry1, color=0, thickness=2)
    _draw_text(canvas, rx0 + 14, ry0 + 12, "PROGRESS & OVERRIDES", scale=1, color=0, bold=True)
    _draw_text(canvas, rx0 + 14, ry0 + 36, f"{ctx.pct_int}%", scale=4, color=0, bold=True)
    _draw_text(canvas, rx1 - 14, ry0 + 34, f"F {ctx.feed_ov}%", scale=2, color=0, bold=True, align="right")
    _draw_text(canvas, rx1 - 14, ry0 + 56, f"S {ctx.spindle_ov}%", scale=2, color=0, bold=True, align="right")

    return canvas


def _render_sleep_portrait_480x800(
    ctx: SleepRenderContext,
    sd_transfer: Optional[SdTransferProgress] = None,
) -> np.ndarray:
    """Render a native upright `480 x 800` (`shape=(800, 480)`) portrait sleep snapshot."""
    pw, ph = EINK_HEIGHT, EINK_WIDTH  # 480 x 800
    canvas = np.ones((ph, pw), dtype=np.uint8)

    # 1. Two-row Top Header [0..82)
    _draw_rect(canvas, 0, 0, pw, 82, color=0)
    left_end = _draw_text(canvas, 14, 14, ctx.header_status, scale=2, color=1, bold=True)

    cap_txt = f"CAPTURED {ctx.captured_str}"
    pill_x1 = pw - 14
    cw = _measure_text(cap_txt, medium_7x10=True)
    pill_x0 = pill_x1 - cw - 14
    _draw_rect(canvas, pill_x0, 9, pill_x1, 35, color=1)
    _draw_text(
        canvas,
        (pill_x0 + pill_x1) // 2,
        17,
        cap_txt,
        scale=1,
        color=0,
        bold=True,
        align="center",
        medium_7x10=True,
    )

    bat_val = ctx.bat
    if 0 <= bat_val <= 100:
        bat_lbl = f"{bat_val}%"
        bw = _measure_text(bat_lbl, medium_7x10=True)
        bat_text_x1 = pill_x0 - 10
        icon_x1 = bat_text_x1 - bw - 4
        icon_x0 = icon_x1 - 18
        if icon_x0 >= left_end + 8:
            _draw_text(
                canvas,
                bat_text_x1,
                17,
                bat_lbl,
                scale=1,
                color=1,
                bold=True,
                align="right",
                medium_7x10=True,
            )
            _draw_rect(canvas, icon_x0, 16, icon_x1 - 2, 28, color=1, thickness=2)
            _draw_rect(canvas, icon_x1 - 2, 20, icon_x1, 24, color=1)
            fill_px = int(round((10 * bat_val) / 100.0))
            if fill_px > 0:
                _draw_rect(canvas, icon_x0 + 3, 19, icon_x0 + 3 + fill_px, 25, color=1)

    title_fit = _truncate_to_px(ctx.job_title, pw - 28, scale=2)
    _draw_text(canvas, pw // 2, 52, title_fit, scale=2, color=1, bold=True, align="center")

    # 2. Hero Point-in-Time Card [98..412)
    hx0, hy0, hx1, hy1 = 18, 98, pw - 18, 412
    cx = pw // 2
    if ctx.waiting_tool:
        _draw_rect(canvas, hx0, hy0, hx1, hy1, color=0, thickness=3)
        _draw_rect(canvas, hx0, hy0, hx1, hy0 + 46, color=0)
        _draw_text(canvas, cx, hy0 + 16, "TOOL CHANGE REQUIRED NOW", scale=2, color=1, bold=True, align="center")
        t_lbl = f"T{ctx.next_t_num}" if ctx.next_t_num is not None else "TOOL"
        _draw_text(canvas, cx, 168, f"LOAD {t_lbl}", scale=6, color=0, bold=True, align="center")
        _draw_wrapped_fit(
            canvas,
            cx,
            234,
            ctx.next_t_name,
            max_px=408,
            max_lines=3,
            preferred_scale=2,
            color=0,
            bold=True,
            align="center",
        )
        _draw_wrapped_fit(
            canvas,
            cx,
            344,
            f"PAUSED (CAPTURED {ctx.captured_str})",
            max_px=408,
            max_lines=1,
            preferred_scale=2,
            color=0,
            bold=False,
            align="center",
        )
        _draw_wrapped_fit(
            canvas,
            cx,
            374,
            f"NEXT: {ctx.next_op_name}",
            max_px=408,
            max_lines=1,
            preferred_scale=2,
            color=0,
            bold=False,
            align="center",
        )
    elif ctx.connected and ctx.state_up == "RUN" and ctx.has_upcoming:
        _draw_rect(canvas, hx0, hy0, hx1, hy1, color=0, thickness=2)
        _draw_text(canvas, cx, 118, "NEXT TOOL CHANGE AT", scale=2, color=0, bold=True, align="center")
        tc_sc = _fit_scale_max(ctx.tc_wall_str, 408, candidates=(6, 5, 4, 3, 2))
        tc_y = 156 if tc_sc >= 5 else 164
        _draw_text(canvas, cx, tc_y, ctx.tc_wall_str, scale=tc_sc, color=0, bold=True, align="center")
        _draw_rect(canvas, 38, 220, pw - 38, 222, color=0)
        t_prefix = f"T{ctx.next_t_num}  " if ctx.next_t_num is not None else ""
        _draw_wrapped_fit(
            canvas,
            cx,
            240,
            f"{t_prefix}{ctx.next_t_name}",
            max_px=408,
            max_lines=3,
            preferred_scale=2,
            color=0,
            bold=True,
            align="center",
        )
        swaps = ctx.rem_swaps
        _draw_wrapped_fit(
            canvas,
            cx,
            350,
            f"NEXT: {ctx.next_op_name}",
            max_px=408,
            max_lines=1,
            preferred_scale=2,
            color=0,
            bold=False,
            align="center",
        )
        _draw_text(
            canvas,
            cx,
            380,
            f"{swaps} TOOL SWAP{'S' if swaps != 1 else ''} LEFT",
            scale=2,
            color=0,
            bold=False,
            align="center",
        )
    elif ctx.connected and ctx.state_up == "RUN" and ctx.job_loaded:
        _draw_rect(canvas, hx0, hy0, hx1, hy1, color=0, thickness=2)
        _draw_text(canvas, cx, 118, "ESTIMATED COMPLETION AT", scale=2, color=0, bold=True, align="center")
        done_sc = _fit_scale_max(ctx.done_wall_str, 408, candidates=(6, 5, 4, 3, 2))
        done_y = 156 if done_sc >= 5 else 164
        _draw_text(canvas, cx, done_y, ctx.done_wall_str, scale=done_sc, color=0, bold=True, align="center")
        _draw_rect(canvas, 38, 220, pw - 38, 222, color=0)
        _draw_wrapped_fit(
            canvas,
            cx,
            240,
            ctx.active_tool_full,
            max_px=408,
            max_lines=3,
            preferred_scale=2,
            color=0,
            bold=True,
            align="center",
        )
        _draw_wrapped_fit(
            canvas,
            cx,
            356,
            ctx.cur_op_clean,
            max_px=408,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=False,
            align="center",
        )
    else:
        _draw_rect(canvas, hx0, hy0, hx1, hy1, color=0, thickness=2)
        if not ctx.connected:
            eyebrow = "STATIC SLEEP SNAPSHOT"
            hero_txt = "MONITOR OFFLINE"
            hero_sc = 4
            sub1 = f"CAPTURED {ctx.captured_str}"
            sub2 = f"JOB: {ctx.job_title}" if ctx.job_loaded else "Connect Makera Z1 on Wi-Fi"
        elif ctx.state_up in ("HOLD", "PAUSE", "WAIT", "HALT", "ALARM"):
            eyebrow = "CNC FEED HOLD / PAUSED"
            hero_txt = f"PAUSED AT {ctx.captured_str}"
            hero_sc = _fit_scale_max(hero_txt, 408, candidates=(3, 2, 1))
            sub1 = ctx.active_tool_full if ctx.job_loaded else ctx.job_title
            sub2 = (
                f"+{format_duration_clock(ctx.rem_job_sec)} AFTER RESUME"
                if ctx.job_loaded
                else f"{ctx.pct_int}% DONE"
            )
        elif ctx.job_loaded and ctx.overall_pct >= 99.9:
            eyebrow = "FINISHED SNAPSHOT"
            hero_txt = "JOB COMPLETE"
            hero_sc = 4
            sub1 = ctx.job_title
            sub2 = f"CAPTURED {ctx.captured_str}"
        else:
            eyebrow = "STANDBY SNAPSHOT"
            hero_txt = "CNC IDLE"
            hero_sc = 5
            sub1 = f"READY: {ctx.job_title}" if ctx.job_loaded else "Machine idle"
            sub2 = f"CAPTURED {ctx.captured_str}"

        _draw_text(canvas, cx, 120, eyebrow, scale=2, color=0, bold=True, align="center")
        hero_y = 168 if hero_sc >= 4 else 178
        _draw_text(canvas, cx, hero_y, hero_txt, scale=hero_sc, color=0, bold=True, align="center")
        _draw_rect(canvas, 38, 232, pw - 38, 234, color=0)
        _draw_wrapped_fit(
            canvas,
            cx,
            254,
            sub1,
            max_px=408,
            max_lines=3,
            preferred_scale=2,
            color=0,
            bold=True,
            align="center",
        )
        _draw_wrapped_fit(
            canvas,
            cx,
            356,
            sub2,
            max_px=408,
            max_lines=2,
            preferred_scale=2,
            color=0,
            bold=False,
            align="center",
        )

    # 3. Timeline Card [428..536) (or Active SD Upload / Download Progress Card)
    if sd_transfer is not None and sd_transfer.active:
        _draw_sd_transfer_card_portrait(canvas, sd_transfer, x0=18, y0=428, x1=pw - 18, y1=536)
    else:
        _draw_rect(canvas, 18, 428, pw - 18, 536, color=0, thickness=2)
        _draw_text(canvas, 34, 444, "JOB TIMELINE", scale=2, color=0, bold=True)
        _draw_text(canvas, pw - 34, 444, f"{ctx.pct_int}% DONE", scale=2, color=0, bold=True, align="right")
        _draw_segmented_timeline_bar(
            canvas,
            ctx.segments,
            ctx.overall_pct,
            x0=34,
            y0=484,
            bar_w=pw - 68,
            bar_h=34,
            draw_tc_flags=True,
        )

    # 4. Secondary Completion Card [552..680)
    _draw_rect(canvas, 18, 552, pw - 18, 680, color=0, thickness=2)
    if ctx.waiting_tool:
        _draw_text(canvas, cx, 570, "POST-SWAP FINISH ESTIMATE", scale=2, color=0, bold=True, align="center")
        _draw_text(
            canvas,
            cx,
            612,
            f"+{format_duration_clock(ctx.rem_job_sec)} AFTER RESUME",
            scale=3,
            color=0,
            bold=True,
            align="center",
        )
    elif ctx.connected and ctx.state_up == "RUN" and ctx.has_upcoming:
        _draw_text(canvas, cx, 570, "EST. COMPLETION AT", scale=2, color=0, bold=True, align="center")
        done_sec_sc = _fit_scale_max(ctx.done_wall_str, 408, candidates=(5, 4, 3, 2))
        done_sec_y = 608 if done_sec_sc >= 5 else 614
        _draw_text(canvas, cx, done_sec_y, ctx.done_wall_str, scale=done_sec_sc, color=0, bold=True, align="center")
    elif ctx.connected and ctx.state_up == "RUN" and ctx.job_loaded:
        _draw_text(canvas, cx, 572, "FINAL TOOL STAGE", scale=2, color=0, bold=True, align="center")
        _draw_text(canvas, cx, 614, "NO TOOL SWAPS REMAIN", scale=3, color=0, bold=True, align="center")
    else:
        _draw_text(canvas, cx, 572, "SNAPSHOT CAPTURED AT", scale=2, color=0, bold=True, align="center")
        cap_sec_sc = _fit_scale_max(ctx.captured_str, 408, candidates=(5, 4, 3, 2))
        cap_sec_y = 608 if cap_sec_sc >= 5 else 614
        _draw_text(canvas, cx, cap_sec_y, ctx.captured_str, scale=cap_sec_sc, color=0, bold=True, align="center")

    # 5. Overrides & Tool Summary Card [696..782)
    _draw_rect(canvas, 18, 696, pw - 18, 782, color=0, thickness=2)
    _draw_text(canvas, 34, 714, f"FEED OVERRIDE: {ctx.feed_ov}%", scale=2, color=0, bold=True)
    _draw_text(canvas, 34, 744, f"SPEED OVERRIDE: {ctx.spindle_ov}%", scale=2, color=0, bold=True)
    _draw_text(canvas, pw - 34, 729, f"{len(ctx.tools)} TOOLS", scale=2, color=0, bold=True, align="right")

    return canvas


def render_sleep_screen_1bit(
    status: MonitorStatus | Mapping[str, Any],
    *,
    orient: str = "landscape",
    clock_fmt: str = "12h",
    now_epoch: Optional[float] = None,
    bat: int = -1,
) -> np.ndarray:
    """
    Render a static point-in-time sleep snapshot (`uint8` `1=white`, `0=black`) with NO bottom
    touch tab bar, showing Captured Date+Time + Wall-Clock Next Tool Change / Est. Completion Time:
      - `orient="landscape"` (`"landscape_cw"`): `800x480` rotated 90 deg CW -> `(800, 480)` (`480x800` BMP)
      - `orient="landscape_ccw"`: `800x480` rotated 90 deg CCW -> `(800, 480)` (`480x800` BMP)
      - `orient="portrait"`: native upright `480x800` -> `(800, 480)` (`480x800` BMP)
      - `orient="preview_landscape"`: upright unrotated `800x480` -> `(480, 800)` for browser preview
    """
    norm_orient = normalize_sleep_orient(orient, default="landscape")
    st_model = MonitorStatus.ensure(status)
    sd_xfer = st_model.sd_transfer
    ctx = _extract_sleep_context(st_model, clock_fmt=clock_fmt, now_epoch=now_epoch, bat=bat)

    if norm_orient == "portrait":
        return np.ascontiguousarray(_render_sleep_portrait_480x800(ctx, sd_transfer=sd_xfer))

    land = _render_sleep_landscape_800x480(ctx, sd_transfer=sd_xfer)
    if norm_orient == "preview_landscape":
        return np.ascontiguousarray(land)
    if norm_orient == "landscape_ccw":
        return np.ascontiguousarray(np.rot90(land, k=1))
    # Default `"landscape"` (`"landscape_cw"`): rotate 90 deg CW into 480x800 for CrossPoint SleepActivity
    return np.ascontiguousarray(np.rot90(land, k=-1))


def render_sleep_bmp_bytes(
    status: MonitorStatus | Mapping[str, Any],
    *,
    orient: str = "landscape",
    clock_fmt: str = "12h",
    now_epoch: Optional[float] = None,
    bat: int = -1,
) -> bytes:
    """Render CrossPoint `/sleep.bmp` (`48,062`-byte 1-bit `480x800` `screenReady` BMP by default)."""
    canvas = render_sleep_screen_1bit(
        status,
        orient=orient,
        clock_fmt=clock_fmt,
        now_epoch=now_epoch,
        bat=bat,
    )
    return encode_1bit_bmp_bytes(canvas)


def render_sleep_png_bytes(
    status: MonitorStatus | Mapping[str, Any],
    *,
    orient: str = "preview_landscape",
    clock_fmt: str = "12h",
    now_epoch: Optional[float] = None,
    bat: int = -1,
) -> bytes:
    """Render 1-bit PNG preview of the sleep snapshot (`800x480` upright by default for web UI)."""
    canvas = render_sleep_screen_1bit(
        status,
        orient=orient,
        clock_fmt=clock_fmt,
        now_epoch=now_epoch,
        bat=bat,
    )
    return encode_1bit_png_bytes(canvas)


def render_eink_png_bytes(
    status: MonitorStatus | Mapping[str, Any],
    view: str = "overview",
    bat: int = -1,
    bat_mv: int = 0,
    chg: int = 0,
    sel_op: int = -1,
    show_pos: int = 0,
    now_epoch: Optional[float] = None,
    cam_zoom: int = 0,
    cam_glare: int = 1,
    cam_poll: int = 0,
    camera_bitmap: Optional[np.ndarray] = None,
) -> bytes:
    """
    Pure-NumPy + `zlib` encoder producing a crisp 1-bit grayscale 800x480 PNG
    with zero Pillow or external font dependencies.
    """
    canvas = render_eink_canvas(
        status,
        view=view,
        bat=bat,
        bat_mv=bat_mv,
        chg=chg,
        sel_op=sel_op,
        show_pos=show_pos,
        now_epoch=now_epoch,
        cam_zoom=cam_zoom,
        cam_glare=cam_glare,
        cam_poll=cam_poll,
        camera_bitmap=camera_bitmap,
    )
    return encode_1bit_png_bytes(canvas)


_NO_STORE_HEADERS: Dict[str, str] = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"
}

XTEINK_FIRMWARE_DIR: Path = (
    Path(__file__).resolve().parents[2] / "devices" / "xteink_firmware"
)

XTEINK_FLASH_SIZE_BYTES = 0x1000000  # 16 MB
XTEINK_NVS_OFFSET = 0x9000
XTEINK_NVS_SIZE = 0x5000
XTEINK_OTADATA_OFFSET = 0xE000
XTEINK_OTADATA_SIZE = 0x2000  # 8,192 bytes (2 x 4 KiB SPI flash sectors)
XTEINK_OTADATA_SECTOR_SIZE = 0x1000
XTEINK_OTA_0_OFFSET = 0x10000
XTEINK_OTA_0_SIZE = 0x640000  # 6,553,600 bytes (6.25 MB)
XTEINK_OTA_1_OFFSET = 0x650000
XTEINK_OTA_1_SIZE = 0x640000  # 6,553,600 bytes (6.25 MB)
XTEINK_SPIFFS_OFFSET = 0xC90000
XTEINK_SPIFFS_SIZE = 0x360000

ESP_IMAGE_MAGIC = 0xE9
ESP_OTA_IMG_VALID = 0x00000002
ESP_OTA_IMG_INVALID = 0x00000003
ESP_OTA_IMG_ABORTED = 0x00000004

XTEINK_BOARD_SPECS: Dict[str, Dict[str, Any]] = {
    "x4pro": {
        "board": "x4pro",
        "name": "Xteink X4 Pro (ESP32-S3 Touch)",
        "chip_family": "ESP32-S3",
        "chip_id": 9,
        "board_tag": "CROSSPOINT-BOARD-V1:x4pro;",
        "filename": "z1_cnc_monitor_x4pro.bin",
        "crosspoint_dualboot_filename": "crosspoint_dualboot_x4pro.bin",
        "crosspoint_pio_env": "x4pro-gh_release",
        "default": True,
    },
    "x4c": {
        "board": "x4c",
        "name": "Xteink X4 Classic (ESP32-S3 Buttons)",
        "chip_family": "ESP32-S3",
        "chip_id": 9,
        "board_tag": "CROSSPOINT-BOARD-V1:x4c;",
        "filename": "z1_cnc_monitor_x4c.bin",
        "crosspoint_dualboot_filename": "crosspoint_dualboot_x4c.bin",
        "crosspoint_pio_env": "x4c-gh_release",
        "default": False,
    },
    "x4": {
        "board": "x4",
        "name": "Xteink X4 / X3 (ESP32-C3)",
        "chip_family": "ESP32-C3",
        "chip_id": 5,
        "board_tag": "CROSSPOINT-BOARD-V1:x4;",
        "filename": "z1_cnc_monitor_x4.bin",
        "crosspoint_dualboot_filename": "crosspoint_dualboot_x4.bin",
        "crosspoint_pio_env": "gh_release",
        "default": False,
    },
}

ESPRESSIF_USB_VID = 0x303A
ESP_UART_BRIDGE_VIDS: Tuple[int, ...] = (0x303A, 0x1A86, 0x10C4, 0x0403)
_WIN_FILETIME_UNIX_EPOCH_OFFSET = 116444736000000000  # 100-ns ticks between 1601-01-01 and 1970-01-01
_USB_VID_PID_RE = re.compile(
    r"(?:^|\\)(?:USB|FTDIBUS)\\VID_([0-9A-Fa-f]{4})[&+]PID_([0-9A-Fa-f]{4})(?:[\\+]|&MI_[0-9A-Fa-f]{2}\\)"
)
_USB_PARENT_SERIAL_RE = re.compile(
    r"^USB\\VID_[0-9A-Fa-f]{4}&PID_[0-9A-Fa-f]{4}\\([^\\&]+)$",
    re.IGNORECASE,
)
_FTDI_SERIAL_RE = re.compile(
    r"^FTDIBUS\\VID_[0-9A-Fa-f]{4}\+PID_[0-9A-Fa-f]{4}\+([^\\&]+)",
    re.IGNORECASE,
)
_COM_PORT_NUM_RE = re.compile(r"^COM(\d+)$", re.IGNORECASE)


def _resolve_xteink_lan_host_and_port(request: Request, default_port: int = 8421) -> Tuple[str, int]:
    lan_host, lan_port = resolve_lan_host_and_port(request, default_port=default_port)
    if callable(detect_lan_ip) and detect_lan_ip is not _ORIG_DETECT_LAN_IP:
        host_hdr = (request.headers.get("host") or "").strip().lower()
        base_hdr = host_hdr.rsplit(":", 1)[0] if host_hdr.count(":") == 1 else host_hdr
        if not base_hdr or base_hdr in ("localhost", "testserver", "0.0.0.0", "::1") or base_hdr.startswith("127."):
            lan_host = str(detect_lan_ip())
    return lan_host, lan_port


def compute_esp_ota_select_crc(ota_seq: int) -> int:
    """
    Exact bit-identical match for ESP-IDF's `bootloader_common_ota_select_crc` and
    `esp_rom_crc32_le(UINT32_MAX, &ota_seq, 4)` (and Espressif `otatool.py`):
    initializes `zlib.crc32` with `0xFFFFFFFF` so internal shift register starts at `~0xFFFFFFFF == 0`.
    """
    seq_u32 = int(ota_seq) & 0xFFFFFFFF
    return zlib.crc32(struct.pack("<I", seq_u32), 0xFFFFFFFF) & 0xFFFFFFFF


def normalize_ota_slot_name(slot: Optional[str]) -> Tuple[str, int]:
    s = str(slot or "ota_1").strip().lower()
    if s in ("ota_0", "app0", "0"):
        return "ota_0", 0
    if s in ("ota_1", "app1", "1"):
        return "ota_1", 1
    raise ValueError(f"Invalid OTA slot {slot!r} (expected 'ota_0' or 'ota_1')")


def build_otadata_select_entry(ota_seq: int, ota_state: int = ESP_OTA_IMG_VALID) -> bytes:
    """Pack a 32-byte `esp_ota_select_entry_t` (`<I20sII`)."""
    seq_u32 = int(ota_seq) & 0xFFFFFFFF
    if seq_u32 == 0 or seq_u32 == 0xFFFFFFFF:
        raise ValueError(f"ota_seq must be in 1..0xFFFFFFFE, got {ota_seq!r}")
    state_u32 = int(ota_state) & 0xFFFFFFFF
    crc_u32 = compute_esp_ota_select_crc(seq_u32)
    return struct.pack("<I20sII", seq_u32, b"\xFF" * 20, state_u32, crc_u32)


def parse_otadata_select_entry(buf: bytes | memoryview, offset: int = 0) -> Dict[str, Any]:
    """Parse and validate a 32-byte `esp_ota_select_entry_t` from an `otadata` buffer."""
    if len(buf) < offset + 32:
        return {"valid": False, "ota_seq": 0xFFFFFFFF, "ota_state": 0xFFFFFFFF, "crc": 0xFFFFFFFF}
    ota_seq, seq_label, ota_state, crc = struct.unpack_from("<I20sII", buf, offset)
    expected_crc = compute_esp_ota_select_crc(ota_seq)
    valid = (
        ota_seq != 0xFFFFFFFF
        and ota_state not in (ESP_OTA_IMG_INVALID, ESP_OTA_IMG_ABORTED)
        and crc == expected_crc
    )
    slot_idx = ((ota_seq - 1) % 2) if (valid and ota_seq >= 1) else None
    return {
        "valid": valid,
        "ota_seq": ota_seq,
        "seq_label": bytes(seq_label),
        "ota_state": ota_state,
        "crc": crc,
        "expected_crc": expected_crc,
        "slot": f"ota_{slot_idx}" if slot_idx is not None else None,
    }


def build_otadata_partition_bytes(
    slot: str = "ota_1",
    seq: Optional[int] = None,
    existing_otadata: Optional[bytes] = None,
) -> bytes:
    """
    Build an exact 8,192-byte (`0x2000`) ESP-IDF `otadata` partition image matching
    `devices/xteink_firmware/src/ota_switch.h` and `bootloader_common_ota_select_crc`.
    When `existing_otadata` (8 KiB) is provided, preserves the active 4 KiB sector untouched
    for power-loss rollback safety and writes the next monotonic `ota_seq` into the inactive sector.
    """
    canonical_slot, dest_idx = normalize_ota_slot_name(slot)

    write_offset = 0
    out = bytearray(b"\xFF" * XTEINK_OTADATA_SIZE)

    if existing_otadata is not None and len(existing_otadata) >= XTEINK_OTADATA_SIZE:
        out[:] = existing_otadata[:XTEINK_OTADATA_SIZE]
        s0 = parse_otadata_select_entry(out, 0)
        s1 = parse_otadata_select_entry(out, XTEINK_OTADATA_SECTOR_SIZE)
        cur_seq = 0
        if s0["valid"] and s1["valid"]:
            if s0["ota_seq"] >= s1["ota_seq"]:
                cur_seq = s0["ota_seq"]
                write_offset = XTEINK_OTADATA_SECTOR_SIZE
            else:
                cur_seq = s1["ota_seq"]
                write_offset = 0
        elif s0["valid"]:
            cur_seq = s0["ota_seq"]
            write_offset = XTEINK_OTADATA_SECTOR_SIZE
        elif s1["valid"]:
            cur_seq = s1["ota_seq"]
            write_offset = 0

        if seq is None:
            next_seq = cur_seq + 1
            if ((next_seq - 1) % 2) != dest_idx:
                next_seq += 1
        else:
            next_seq = int(seq)
        out[write_offset : write_offset + XTEINK_OTADATA_SECTOR_SIZE] = (
            b"\xFF" * XTEINK_OTADATA_SECTOR_SIZE
        )
    else:
        if seq is None:
            next_seq = 2 if canonical_slot == "ota_1" else 1
        else:
            next_seq = int(seq)

    if next_seq < 1 or next_seq >= 0xFFFFFFFF:
        raise ValueError(f"ota_seq out of valid range: {next_seq!r}")
    if ((next_seq - 1) % 2) != dest_idx:
        raise ValueError(
            f"ota_seq={next_seq} maps to ota_{(next_seq - 1) % 2}, expected {canonical_slot}"
        )

    entry = build_otadata_select_entry(next_seq, ota_state=ESP_OTA_IMG_VALID)
    out[write_offset : write_offset + 32] = entry
    return bytes(out)


def resolve_xteink_firmware_path(
    board: str,
    firmware_dir: Optional[Path | str] = None,
) -> Optional[Path]:
    b = str(board or "").strip().lower()
    spec = XTEINK_BOARD_SPECS.get(b)
    if spec is None:
        return None
    root = Path(firmware_dir).resolve() if firmware_dir is not None else XTEINK_FIRMWARE_DIR
    candidates = [
        cand
        for cand in (
            root / ".pio" / "build" / b / "firmware.bin",
            root / "dist" / spec["filename"],
        )
        if cand.is_file() and cand.stat().st_size > 0
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def resolve_xteink_crosspoint_dualboot_path(
    board: str,
    firmware_dir: Optional[Path | str] = None,
) -> Optional[Path]:
    """Locate pre-patched CrossPoint Reader dual-boot `.bin` for `board` (`x4pro`, `x4c`, `x4`)."""
    b = str(board or "").strip().lower()
    spec = XTEINK_BOARD_SPECS.get(b)
    if spec is None:
        return None
    root = Path(firmware_dir).resolve() if firmware_dir is not None else XTEINK_FIRMWARE_DIR
    cand = root / "dist" / spec["crosspoint_dualboot_filename"]
    if cand.is_file() and cand.stat().st_size > 0:
        return cand
    return None


def resolve_xteink_crosspoint_patch_path(
    firmware_dir: Optional[Path | str] = None,
) -> Optional[Path]:
    """Locate `crosspoint_dualboot_patch.diff` inside `devices/xteink_firmware/`."""
    root = Path(firmware_dir).resolve() if firmware_dir is not None else XTEINK_FIRMWARE_DIR
    cand = root / "crosspoint_dualboot_patch.diff"
    if cand.is_file() and cand.stat().st_size > 0:
        return cand
    return None


def build_xteink_monitor_config_json_bytes(lan_host: str, lan_port: int) -> bytes:
    """
    Build pre-populated `/z1_monitor.json` matching `devices/xteink_firmware/src/config_store.h`.
    Leaving `ssid` and `password` empty triggers automatic Wi-Fi credential import from
    CrossPoint Reader's `/.crosspoint/wifi.json` (or ESP32 NVS saved station credentials).
    """
    doc: Dict[str, Any] = {
        "host": str(lan_host),
        "port": int(lan_port),
        "ssid": "",
        "password": "",
        "poll_sec": 30,
        "allow_machine_actions": False,
        "frontlight_pct": 0,
        "frontlight_warmth": 50,
        "idle_sleep_min": 15,
        "full_refresh_every": 20,
    }
    return (json.dumps(doc, indent=2) + "\n").encode("utf-8")


def build_xteink_sd_readme_text(
    board: str,
    lan_host: str,
    lan_port: int,
    has_crosspoint_dualboot: bool = True,
) -> str:
    spec = XTEINK_BOARD_SPECS[board]
    fname = spec["filename"]
    cp_fname = spec["crosspoint_dualboot_filename"]
    pio_env = spec["crosspoint_pio_env"]
    bname = spec["name"]
    cp_bundle_note = (
        f"  - `{cp_fname}`: Pre-patched CrossPoint 2.0 Reader with a `CNC Monitor` button in the\n"
        "      top Header Quick-Settings Dropdown (alongside Brightness / Warmth / Night / Orientation)\n"
        "      for instant ~2 s 2-way switching.\n"
        if has_crosspoint_dualboot
        else f"  - (Optional) `{cp_fname}`: Build from `crosspoint_dualboot_patch.diff` below\n"
        "      if you want ~2 s switching back from CrossPoint's Header Quick-Settings Dropdown.\n"
    )
    return (
        f"Makera Z1 CNC Dual-Boot Monitor — MicroSD Update Bundle ({bname})\n"
        "===========================================================================\n\n"
        "FILES INCLUDED IN THIS BUNDLE:\n"
        f"  - `{fname}`: Makera Z1 6-Tab CNC Shop Monitor (Overview, Clock, Tools, Ops, Preview, Control)\n"
        f"{cp_bundle_note}"
        "  - `crosspoint_dualboot_patch.diff`: Exact source patch for upstream CrossPoint Reader 2.0\n"
        f"  - `z1_monitor.json`: Pre-filled with this PC's LAN address (`{lan_host}:{lan_port}`)\n\n"
        "WHAT THE TWO SLOTS MEAN (SAFE DUAL-BOOT):\n"
        "  Your Xteink's 16 MB flash has two independent 6.25 MB firmware slots:\n"
        "    - Slot A (ota_0 @ 0x10000) and Slot B (ota_1 @ 0x650000)\n"
        "  A tiny 8 KB boot pointer (otadata @ 0xE000) selects which slot boots on power-up,\n"
        "  while your books & settings in spiffs (0xC90000), NVS (0x9000), and MicroSD stay untouched.\n\n"
        "---------------------------------------------------------------------------\n"
        "PART A — ZERO-COMPILE MICROSD INSTALL (NO USB CABLE OR COMPILER NEEDED)\n"
        "---------------------------------------------------------------------------\n"
        "Option A1 — Full ~2-Second 2-Way Dual-Boot (Recommended):\n"
        f"  1. Copy `{cp_fname}`, `{fname}`, and `z1_monitor.json` to the ROOT of your MicroSD card.\n"
        f"     - `z1_monitor.json` already points to `{lan_host}:{lan_port}`.\n"
        "     - Leave `ssid` and `password` blank if CrossPoint Reader is already on your Wi-Fi\n"
        "       (Z1 Monitor automatically imports Wi-Fi from `/.crosspoint/wifi.json`).\n"
        "  2. Insert the MicroSD card into your Xteink and install Dual-Boot CrossPoint 2.0 FIRST:\n"
        f"     Settings -> System -> SD Card Firmware Update -> select `{cp_fname}`.\n"
        "     Your Xteink reboots into Dual-Boot CrossPoint 2.0 (all books, plugins & settings preserved).\n"
        "  3. Now populate the opposite slot with Z1 Monitor from inside Dual-Boot CrossPoint 2.0:\n"
        f"     Settings -> System -> SD Card Firmware Update -> select `{fname}`.\n"
        "  4. Done! Both OTA slots are now loaded:\n"
        "     - Z1 Monitor -> CrossPoint (~2 s): Tap `CONTROL` -> `CROSSPOINT` (or hold Home / Back 1.5 s).\n"
        "     - CrossPoint -> Z1 Monitor (~2 s): Open the top Header Quick-Settings Dropdown\n"
        "       (tap/swipe the top header bar on X4 Pro, or hold Back on Home on X4C/X4,\n"
        "       where Brightness / Warmth / Night Mode / Orientation live) -> select `CNC Monitor`.\n\n"
        "Option A2 — Install Z1 Monitor Only (Keep Existing Stock CrossPoint Untouched):\n"
        f"  1. Copy `{fname}` and `z1_monitor.json` to the ROOT of your MicroSD card.\n"
        f"  2. In CrossPoint Reader, open `Settings -> System -> SD Card Firmware Update` -> select `{fname}`.\n"
        "  3. To return from stock CrossPoint to Z1 Monitor later, either re-select\n"
        f"     `{fname}` in `Settings -> System -> SD Card Firmware Update` (~12 s) or click\n"
        "     `Switch Boot Slot via USB` (~1 s) on `/monitor`.\n\n"
        "---------------------------------------------------------------------------\n"
        "PART B — BUILD PATCHED CROSSPOINT FROM SOURCE (`crosspoint_dualboot_patch.diff`)\n"
        "---------------------------------------------------------------------------\n"
        "If you prefer to patch and compile CrossPoint Reader yourself with PlatformIO:\n"
        "  1. Clone upstream CrossPoint Reader and pin the verified commit:\n"
        "       git clone -c core.autocrlf=false --recurse-submodules https://github.com/crosspoint-reader/crosspoint-reader.git\n"
        "       cd crosspoint-reader\n"
        "       git checkout 177d0694013feb89e6ae93e16569df28ac819746\n"
        "       git submodule update --init --recursive\n"
        "  2. Apply the included dual-boot menu patch (`crosspoint_dualboot_patch.diff`):\n"
        "       git apply /path/to/crosspoint_dualboot_patch.diff\n"
        f"  3. Build the firmware for {bname} (`{pio_env}`):\n"
        f"       pio run -e {pio_env}\n"
        "     (All Xteink targets: `x4pro-gh_release` for X4 Pro, `x4c-gh_release` for X4 Classic,\n"
        "      `gh_release` for X4 / X3.)\n"
        f"  4. Copy `.pio/build/{pio_env}/firmware.bin` to your MicroSD root as `{cp_fname}`\n"
        "     and follow Option A1 above (or flash via USB on `/monitor`).\n"
    )


def build_xteink_sd_bundle_zip_bytes(
    board: str,
    lan_host: str,
    lan_port: int,
    firmware_dir: Optional[Path | str] = None,
) -> Tuple[str, bytes]:
    b = str(board or "").strip().lower()
    spec = XTEINK_BOARD_SPECS.get(b)
    if spec is None:
        raise ValueError(f"Unknown Xteink board {board!r} (expected one of: x4pro, x4c, x4)")
    fw_path = resolve_xteink_firmware_path(b, firmware_dir=firmware_dir)
    if fw_path is None:
        raise FileNotFoundError(f"Prebuilt firmware binary not found for board '{b}'")

    cp_path = resolve_xteink_crosspoint_dualboot_path(b, firmware_dir=firmware_dir)
    patch_path = resolve_xteink_crosspoint_patch_path(firmware_dir=firmware_dir)
    if patch_path is None and firmware_dir is not None:
        patch_path = resolve_xteink_crosspoint_patch_path(firmware_dir=None)

    fw_bytes = fw_path.read_bytes()
    cfg_bytes = build_xteink_monitor_config_json_bytes(lan_host=lan_host, lan_port=lan_port)
    readme_bytes = build_xteink_sd_readme_text(
        b,
        lan_host=lan_host,
        lan_port=lan_port,
        has_crosspoint_dualboot=(cp_path is not None),
    ).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(spec["filename"], fw_bytes)
        if cp_path is not None:
            zf.writestr(spec["crosspoint_dualboot_filename"], cp_path.read_bytes())
        if patch_path is not None:
            zf.writestr("crosspoint_dualboot_patch.diff", patch_path.read_bytes())
        zf.writestr("z1_monitor.json", cfg_bytes)
        zf.writestr("README-INSTALL.txt", readme_bytes)
    zip_filename = f"z1-monitor-xteink-{b}-sd-bundle.zip"
    return zip_filename, buf.getvalue()


# ----------------------------------------------------------------------------
# 100% Passive Host USB Serial Port Discovery (NEVER opens any serial handle!)
# ----------------------------------------------------------------------------
_BLUETOOTH_INSTANCE_PREFIXES: Tuple[str, ...] = (
    "BTHENUM\\",
    "BTH\\",
    "BTHLE\\",
    "BTHLEDEVICE\\",
)


def _is_bluetooth_instance_id(raw_id: str) -> bool:
    return str(raw_id or "").strip().upper().startswith(_BLUETOOTH_INSTANCE_PREFIXES)


def _parse_usb_vid_pid_serial(instance_ids: Sequence[str]) -> Tuple[Optional[int], Optional[int], str]:
    vid: Optional[int] = None
    pid: Optional[int] = None
    usb_serial = ""
    for raw_id in instance_ids:
        s = str(raw_id or "").strip()
        if not s:
            continue
        # Stop before any USB Bluetooth radio ancestor (e.g. BTHENUM -> BTH -> USB\VID_0A12)!
        if _is_bluetooth_instance_id(s):
            return None, None, ""
        if vid is None:
            m_vp = _USB_VID_PID_RE.search(s)
            if m_vp:
                vid = int(m_vp.group(1), 16)
                pid = int(m_vp.group(2), 16)
        if not usb_serial:
            m_ser = _USB_PARENT_SERIAL_RE.match(s)
            if m_ser:
                usb_serial = m_ser.group(1).strip()
            else:
                m_ftdi = _FTDI_SERIAL_RE.match(s)
                if m_ftdi:
                    usb_serial = m_ftdi.group(1).strip()
    return vid, pid, usb_serial


def _port_sort_number(port_name: str) -> int:
    m = _COM_PORT_NUM_RE.match(str(port_name or "").strip())
    if m:
        return int(m.group(1))
    digits = re.findall(r"\d+", str(port_name or ""))
    return int(digits[-1]) if digits else 9999


def _enum_windows_com_ports_passive(now_ts: float) -> List[Dict[str, Any]]:
    """
    Enumerate currently attached Windows COM ports in ~3-8 ms via `setupapi.dll`,
    `cfgmgr32.dll`, and `winreg` WITHOUT calling `CreateFileW` or opening any port
    (guaranteeing connected ESP32 USB-JTAG devices like `COM9` are NEVER reset).
    """
    import ctypes
    import ctypes.wintypes as wt
    import winreg

    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    cfgmgr32 = ctypes.WinDLL("cfgmgr32", use_last_error=True)

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("ClassGuid", GUID),
            ("DevInst", wt.DWORD),
            (
                "Reserved",
                ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else wt.ULONG,
            ),
        ]

    class DEVPROPKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wt.ULONG)]

    guid_devinterface_comport = GUID(
        0x86E0D1E0,
        0x8089,
        0x11D0,
        (ctypes.c_ubyte * 8)(0x9C, 0xE4, 0x08, 0x00, 0x3E, 0x30, 0x1F, 0x73),
    )
    guid_devclass_ports = GUID(
        0x4D36E978,
        0xE325,
        0x11CE,
        (ctypes.c_ubyte * 8)(0xBF, 0xC1, 0x08, 0x00, 0x2B, 0xE1, 0x03, 0x18),
    )
    devpkey_last_arrival = DEVPROPKEY(
        GUID(
            0x83DA6326,
            0x97A6,
            0x4088,
            (ctypes.c_ubyte * 8)(0x94, 0x53, 0xA1, 0x92, 0x3F, 0x57, 0x3B, 0x29),
        ),
        102,
    )
    devpkey_friendly_name = DEVPROPKEY(
        GUID(
            0xA45C254E,
            0xDF1C,
            0x4EFD,
            (ctypes.c_ubyte * 8)(0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0),
        ),
        14,
    )
    devpkey_device_desc = DEVPROPKEY(
        GUID(
            0xA45C254E,
            0xDF1C,
            0x4EFD,
            (ctypes.c_ubyte * 8)(0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0),
        ),
        2,
    )
    devpkey_instance_id = DEVPROPKEY(
        GUID(
            0x78C34FC8,
            0x104A,
            0x4ACA,
            (ctypes.c_ubyte * 8)(0x9E, 0xA4, 0x52, 0x4D, 0x52, 0x99, 0x6E, 0x57),
        ),
        256,
    )

    digcf_present = 0x02
    digcf_deviceinterface = 0x10
    dics_flag_global = 0x01
    direg_dev = 0x01
    key_read = 0x20019
    devprop_type_filetime = 0x10
    invalid_handle = ctypes.c_void_p(-1).value

    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wt.LPCWSTR, wt.HWND, wt.DWORD]
    setupapi.SetupDiEnumDeviceInfo.argtypes = [
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(SP_DEVINFO_DATA),
    ]
    setupapi.SetupDiEnumDeviceInfo.restype = wt.BOOL
    setupapi.SetupDiOpenDevRegKey.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(SP_DEVINFO_DATA),
        wt.DWORD,
        wt.DWORD,
        wt.DWORD,
        wt.DWORD,
    ]
    setupapi.SetupDiOpenDevRegKey.restype = ctypes.c_void_p
    setupapi.SetupDiGetDevicePropertyW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(SP_DEVINFO_DATA),
        ctypes.POINTER(DEVPROPKEY),
        ctypes.POINTER(wt.ULONG),
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(wt.DWORD),
        wt.DWORD,
    ]
    setupapi.SetupDiGetDevicePropertyW.restype = wt.BOOL
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    setupapi.SetupDiDestroyDeviceInfoList.restype = wt.BOOL

    cfgmgr32.CM_Get_Parent.argtypes = [ctypes.POINTER(wt.DWORD), wt.DWORD, wt.ULONG]
    cfgmgr32.CM_Get_Parent.restype = wt.DWORD
    cfgmgr32.CM_Get_Device_IDW.argtypes = [wt.DWORD, wt.LPWSTR, wt.ULONG, wt.ULONG]
    cfgmgr32.CM_Get_Device_IDW.restype = wt.DWORD
    cfgmgr32.CM_Get_DevNode_PropertyW.argtypes = [
        wt.DWORD,
        ctypes.POINTER(DEVPROPKEY),
        ctypes.POINTER(wt.ULONG),
        ctypes.c_void_p,
        ctypes.POINTER(wt.ULONG),
        wt.ULONG,
    ]
    cfgmgr32.CM_Get_DevNode_PropertyW.restype = wt.DWORD

    def _read_devnode_arrival_epoch(dev_inst: int) -> Optional[float]:
        ptype = wt.ULONG()
        ft = ctypes.c_uint64()
        sz = wt.ULONG(8)
        cr = cfgmgr32.CM_Get_DevNode_PropertyW(
            dev_inst,
            ctypes.byref(devpkey_last_arrival),
            ctypes.byref(ptype),
            ctypes.byref(ft),
            ctypes.byref(sz),
            0,
        )
        if cr == 0 and ptype.value == devprop_type_filetime and ft.value > _WIN_FILETIME_UNIX_EPOCH_OFFSET:
            epoch = (ft.value - _WIN_FILETIME_UNIX_EPOCH_OFFSET) / 10_000_000.0
            if 946684800.0 <= epoch <= now_ts + 300.0:
                return round(epoch, 3)
        return None

    by_port: Dict[str, Dict[str, Any]] = {}

    for guid_obj, flags in (
        (guid_devinterface_comport, digcf_present | digcf_deviceinterface),
        (guid_devclass_ports, digcf_present),
    ):
        h_info = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid_obj), None, None, flags)
        if not h_info or h_info == invalid_handle:
            continue
        try:
            idx = 0
            dev = SP_DEVINFO_DATA()
            dev.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
            while setupapi.SetupDiEnumDeviceInfo(h_info, idx, ctypes.byref(dev)):
                idx += 1
                port_name = ""
                h_key = setupapi.SetupDiOpenDevRegKey(
                    h_info, ctypes.byref(dev), dics_flag_global, 0, direg_dev, key_read
                )
                if h_key and h_key != invalid_handle:
                    try:
                        val, _ = winreg.QueryValueEx(int(h_key), "PortName")
                        port_name = str(val or "").strip().upper()
                    except OSError:
                        port_name = ""
                    finally:
                        try:
                            winreg.CloseKey(int(h_key))
                        except OSError:
                            pass

                if not _COM_PORT_NUM_RE.match(port_name) or port_name in by_port:
                    continue

                def _get_prop_str(pkey: DEVPROPKEY) -> str:
                    ptype = wt.ULONG()
                    req = wt.DWORD()
                    buf = ctypes.create_unicode_buffer(512)
                    ok = setupapi.SetupDiGetDevicePropertyW(
                        h_info,
                        ctypes.byref(dev),
                        ctypes.byref(pkey),
                        ctypes.byref(ptype),
                        buf,
                        ctypes.sizeof(buf),
                        ctypes.byref(req),
                        0,
                    )
                    return buf.value.strip() if ok else ""

                desc = _get_prop_str(devpkey_friendly_name) or _get_prop_str(devpkey_device_desc) or port_name
                inst_chain: List[str] = []
                own_inst = _get_prop_str(devpkey_instance_id)
                if own_inst:
                    inst_chain.append(own_inst)

                arrival_candidates: List[float] = []
                own_arr = _read_devnode_arrival_epoch(dev.DevInst)
                if own_arr is not None:
                    arrival_candidates.append(own_arr)

                cur_inst = dev.DevInst
                if not _is_bluetooth_instance_id(own_inst):
                    for _ in range(3):
                        parent_inst = wt.DWORD()
                        if cfgmgr32.CM_Get_Parent(ctypes.byref(parent_inst), cur_inst, 0) != 0:
                            break
                        pbuf = ctypes.create_unicode_buffer(512)
                        if cfgmgr32.CM_Get_Device_IDW(parent_inst.value, pbuf, 512, 0) == 0 and pbuf.value:
                            p_id = pbuf.value.strip()
                            if _is_bluetooth_instance_id(p_id):
                                break
                            inst_chain.append(p_id)
                            if p_id.upper().startswith(("USB\\", "FTDIBUS\\")):
                                p_arr = _read_devnode_arrival_epoch(parent_inst.value)
                                if p_arr is not None:
                                    arrival_candidates.append(p_arr)
                        cur_inst = parent_inst.value

                vid, pid, usb_serial = _parse_usb_vid_pid_serial(inst_chain)
                arrival_epoch = max(arrival_candidates) if arrival_candidates else None
                by_port[port_name] = {
                    "port": port_name,
                    "description": desc,
                    "vid": vid,
                    "pid": pid,
                    "usb_serial": usb_serial,
                    "is_usb_serial": vid is not None,
                    "last_arrival_epoch": arrival_epoch,
                }
        finally:
            setupapi.SetupDiDestroyDeviceInfoList(h_info)

    # Passive SERIALCOMM fallback for drivers that register only in DEVICEMAP
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as sc_key:
            i = 0
            while True:
                try:
                    dev_path, val, _ = winreg.EnumValue(sc_key, i)
                    i += 1
                except OSError:
                    break
                pname = str(val or "").strip().upper()
                if _COM_PORT_NUM_RE.match(pname) and pname not in by_port:
                    upper_dev = str(dev_path or "").upper()
                    looks_usb = any(
                        tok in upper_dev for tok in ("USBSER", "VCP", "SILABSER", "FTDIBUS", "WCHCDC")
                    )
                    by_port[pname] = {
                        "port": pname,
                        "description": f"Serial Port ({pname})",
                        "vid": None,
                        "pid": None,
                        "usb_serial": "",
                        "is_usb_serial": looks_usb,
                        "last_arrival_epoch": None,
                    }
    except OSError:
        pass

    return list(by_port.values())


def _enum_posix_serial_ports_passive(now_ts: float) -> List[Dict[str, Any]]:
    """Passive sysfs / devfs USB serial enumeration for Linux & macOS (never opens TTYs)."""
    results: List[Dict[str, Any]] = []
    try:
        from serial.tools import list_ports  # type: ignore

        for p in list_ports.comports():
            dev_path = str(getattr(p, "device", "") or "").strip()
            if not dev_path:
                continue
            vid = getattr(p, "vid", None)
            pid = getattr(p, "pid", None)
            arr_epoch: Optional[float] = None
            try:
                st = Path(dev_path).stat()
                if 946684800.0 <= st.st_mtime <= now_ts + 300.0:
                    arr_epoch = round(float(st.st_mtime), 3)
            except OSError:
                pass
            results.append(
                {
                    "port": dev_path,
                    "description": str(getattr(p, "description", "") or dev_path),
                    "vid": int(vid) if isinstance(vid, int) else None,
                    "pid": int(pid) if isinstance(pid, int) else None,
                    "usb_serial": str(getattr(p, "serial_number", "") or ""),
                    "is_usb_serial": vid is not None,
                    "last_arrival_epoch": arr_epoch,
                }
            )
        return results
    except Exception:
        pass

    sys_tty = Path("/sys/class/tty")
    if sys_tty.is_dir():
        for entry in sorted(sys_tty.iterdir()):
            name = entry.name
            if not name.startswith(("ttyACM", "ttyUSB")):
                continue
            dev_node = Path("/dev") / name
            arr_epoch = None
            try:
                st = dev_node.stat()
                arr_epoch = round(float(st.st_mtime), 3)
            except OSError:
                pass
            vid = None
            pid = None
            usb_serial = ""
            desc = name
            try:
                cur = (entry / "device").resolve()
                for _ in range(4):
                    vf = cur / "idVendor"
                    pf = cur / "idProduct"
                    if vf.is_file() and pf.is_file():
                        vid = int(vf.read_text(encoding="utf-8").strip(), 16)
                        pid = int(pf.read_text(encoding="utf-8").strip(), 16)
                        sf = cur / "serial"
                        pr = cur / "product"
                        if sf.is_file():
                            usb_serial = sf.read_text(encoding="utf-8", errors="ignore").strip()
                        if pr.is_file():
                            desc = pr.read_text(encoding="utf-8", errors="ignore").strip() or name
                        break
                    if cur.parent == cur:
                        break
                    cur = cur.parent
            except OSError:
                pass
            results.append(
                {
                    "port": str(dev_node),
                    "description": desc,
                    "vid": vid,
                    "pid": pid,
                    "usb_serial": usb_serial,
                    "is_usb_serial": vid is not None or name.startswith(("ttyACM", "ttyUSB")),
                    "last_arrival_epoch": arr_epoch,
                }
            )
    return results


def summarize_xteink_usb_ports(
    raw_ports: Sequence[Mapping[str, Any]],
    now_epoch: Optional[float] = None,
    recent_window_sec: float = 60.0,
) -> Dict[str, Any]:
    """
    Normalize and rank passively discovered serial ports so `/monitor` can guide the
    user to the exact Xteink COM port (even when another ESP32 like a Waveshare pendant
    is already plugged into the same PC).
    """
    now_ts = float(now_epoch) if now_epoch is not None else time.time()
    normalized: List[Dict[str, Any]] = []

    for item in raw_ports:
        port = str(item.get("port") or "").strip()
        if not port:
            continue
        raw_vid = item.get("vid")
        raw_pid = item.get("pid")
        vid = int(raw_vid) if isinstance(raw_vid, int) else None
        pid = int(raw_pid) if isinstance(raw_pid, int) else None
        arr_raw = item.get("last_arrival_epoch")
        arr_epoch = float(arr_raw) if isinstance(arr_raw, (int, float)) else None
        ago_sec = round(max(0.0, now_ts - arr_epoch), 1) if arr_epoch is not None else None
        is_espressif = vid == ESPRESSIF_USB_VID
        is_esp_bridge = vid in ESP_UART_BRIDGE_VIDS
        is_usb_serial = bool(item.get("is_usb_serial")) or (vid is not None)
        normalized.append(
            {
                "port": port,
                "description": str(item.get("description") or port),
                "vid": vid,
                "pid": pid,
                "vid_hex": f"0x{vid:04x}" if vid is not None else None,
                "pid_hex": f"0x{pid:04x}" if pid is not None else None,
                "usb_serial": str(item.get("usb_serial") or ""),
                "is_espressif": is_espressif,
                "is_esp_bridge": is_esp_bridge,
                "is_usb_serial": is_usb_serial,
                "last_arrival_epoch": round(arr_epoch, 3) if arr_epoch is not None else None,
                "plugged_in_ago_sec": ago_sec,
            }
        )

    normalized.sort(
        key=lambda p: (
            0 if p["is_espressif"] else (1 if p["is_esp_bridge"] else (2 if p["is_usb_serial"] else 3)),
            -(p["last_arrival_epoch"] if p["last_arrival_epoch"] is not None else -1.0),
            _port_sort_number(p["port"]),
            p["port"],
        )
    )

    esp_ports = [p for p in normalized if p["is_espressif"]]
    multiple_espressif = len(esp_ports) > 1
    recommended_port: Optional[str] = None
    recommendation_reason = "none"

    if len(esp_ports) == 1:
        recommended_port = esp_ports[0]["port"]
        recommendation_reason = "single_espressif"
    elif len(esp_ports) > 1:
        newest = esp_ports[0]
        second = esp_ports[1]
        newest_ago = newest["plugged_in_ago_sec"]
        newest_ep = newest["last_arrival_epoch"]
        second_ep = second["last_arrival_epoch"]
        if (
            newest_ago is not None
            and newest_ago <= recent_window_sec
            and newest_ep is not None
            and (second_ep is None or (newest_ep - second_ep) >= 2.0)
        ):
            recommended_port = newest["port"]
            recommendation_reason = "newly_plugged_in"
        else:
            recommended_port = None
            recommendation_reason = "multiple_espressif_ambiguous"
    else:
        bridge_ports = [p for p in normalized if p["is_esp_bridge"]]
        if len(bridge_ports) == 1:
            recommended_port = bridge_ports[0]["port"]
            recommendation_reason = "single_esp_bridge"

    return {
        "ok": True,
        "ports": normalized,
        "recommended_port": recommended_port,
        "recommendation_reason": recommendation_reason,
        "multiple_espressif": multiple_espressif,
    }


def scan_xteink_usb_ports(now_epoch: Optional[float] = None) -> Dict[str, Any]:
    """Passively enumerate host serial ports without opening any serial handle."""
    now_ts = float(now_epoch) if now_epoch is not None else time.time()
    if sys.platform == "win32":
        raw_ports = _enum_windows_com_ports_passive(now_ts)
    else:
        raw_ports = _enum_posix_serial_ports_passive(now_ts)
    return summarize_xteink_usb_ports(raw_ports, now_epoch=now_ts)


def _quick_move_block_reason(st: MonitorStatus) -> Optional[str]:
    """Return short uppercase reason why Quick Move is blocked, or None when ready."""
    if bool(st.jog_ok):
        return None
    if not st.connection.is_active:
        return "OFFLINE"
    st_up = str(st.machine.state or "").strip().upper()
    if st_up == "ALARM":
        return "UNLOCK FIRST"
    if float(st.machine.rpm or 0.0) >= 10.0:
        return "SPINDLE ON"
    return "IDLE/HOLD ONLY"


def _build_eink_headers(
    st: MonitorStatus | Mapping[str, Any],
    *,
    expected_fw: Optional[str] = None,
    fw_mismatch: bool = False,
) -> Dict[str, str]:
    from ..core.firmware_version import get_expected_firmware_version
    from ..core.models import EXPECTED_FIRMWARE_VERSION, EXPECTED_FIRMWARE_VERSIONS

    st_model = MonitorStatus.ensure(st)
    conn = st_model.connection
    mach = st_model.machine
    job = st_model.job
    ntc = st_model.next_tool_change
    z1_state = (mach.state or "Idle") if conn.is_active else "Disconnected"
    tc_wait = "1" if (ntc.waiting_now or mach.state.lower() == "tool") else "0"
    qm_reason = _quick_move_block_reason(st_model)
    default_xteink_fw = get_expected_firmware_version(
        "xteink",
        fallback=EXPECTED_FIRMWARE_VERSIONS.get("xteink", EXPECTED_FIRMWARE_VERSION),
    )
    job_active = bool(
        conn.is_active
        and job.loaded
        and z1_state.lower() in ("run", "hold", "pause", "tool", "door")
    )
    remain_sec = (
        int(round(max(0.0, float(job.scaled_remaining_sec))))
        if (job_active and job.scaled_remaining_sec is not None)
        else -1
    )
    tc_eta_sec = (
        int(round(max(0.0, float(ntc.eta_sec))))
        if (job_active and ntc.has_upcoming and ntc.eta_sec is not None)
        else -1
    )
    sp = st_model.scheduled_pause
    sp_eta_sec = (
        int(round(max(0.0, float(sp.eta_sec))))
        if (job_active and sp.has_upcoming and sp.eta_sec is not None)
        else -1
    )
    elapsed_sec = int(round(max(0.0, float(mach.elapsed_sec or 0.0))))
    job_title_clean = _clean_display_title(job.filename) if job.loaded else ""
    job_title_hdr = "".join(ch if 32 <= ord(ch) < 127 else " " for ch in job_title_clean).strip()[:48]
    return {
        **_NO_STORE_HEADERS,
        "X-Eink-Width": "800",
        "X-Eink-Height": "480",
        "X-Eink-Format": "1bit-msb-white1",
        "X-Z1-State": z1_state,
        "X-Z1-Tool-Wait": tc_wait,
        "X-Z1-Jog-Ok": "0" if qm_reason else "1",
        "X-Z1-Jog-Reason": qm_reason or "",
        "X-Z1-Expected-FW": str(expected_fw or default_xteink_fw),
        "X-Z1-FW-Mismatch": "1" if fw_mismatch else "0",
        "X-Z1-Op-Count": str(len(st_model.segments)),
        "X-Z1-Tool-Count": str(len(st_model.tools)),
        "X-Z1-Remain-Sec": str(remain_sec),
        "X-Z1-Tc-Eta-Sec": str(tc_eta_sec),
        "X-Z1-Tc-Has": "1" if (job_active and ntc.has_upcoming) else "0",
        "X-Z1-Sp-Has": "1" if (job_active and sp.has_upcoming) else "0",
        "X-Z1-Sp-Eta-Sec": str(sp_eta_sec),
        "X-Z1-Sp-Wait": "1" if sp.triggered_now else "0",
        "X-Z1-Sp-Cur": "1" if sp.current_op_armed else "0",
        "X-Z1-Sp-Cur-Ok": "1" if sp.current_op_eligible else "0",
        "X-Z1-Elapsed-Sec": str(elapsed_sec),
        "X-Z1-Job-Active": "1" if job_active else "0",
        "X-Z1-Pct": str(max(0, min(100, int(round(float(job.overall_pct or 0.0)))))),
        "X-Z1-Sd-Transfer": "1" if (st_model.sd_transfer and st_model.sd_transfer.active) else "0",
        "X-Z1-Job-Name": job_title_hdr,
    }


def create_xteink_eink_router(
    service: Optional[MonitorService] = None,
    firmware_dir: Optional[Path | str] = None,
) -> APIRouter:
    """Create the Xteink X4 / X4 Pro 800x480 1-bit e-ink display & dual-boot installer sub-router."""
    svc = service or MONITOR_SERVICE
    router = APIRouter(tags=["z1-monitor-xteink"])

    @router.get("/api/monitor/eink.png")
    def get_monitor_eink_png(
        request: Request,
        view: str = "overview",
        bat: int = -1,
        bat_mv: int = 0,
        chg: int = 0,
        sel_op: int = -1,
        show_pos: int = 0,
        now_epoch: Optional[float] = None,
        cam_zoom: int = 0,
        cam_glare: int = 1,
        cam_poll: int = 0,
    ) -> Response:
        st = svc.get_status_model(base_url=resolve_lan_base_url(request))
        clamped_bat = max(-1, min(100, int(bat)))
        clamped_mv = max(0, min(10000, int(bat_mv)))
        clamped_chg = 1 if int(chg) else 0
        clamped_sel = max(-1, min(999, int(sel_op)))
        clamped_pos = 1 if int(show_pos) else 0
        clamped_zoom = 1 if int(cam_zoom) else 0
        clamped_glare = 1 if int(cam_glare) else 0
        clamped_poll = max(0, min(3600, int(cam_poll)))
        cam_bmp = (
            get_eink_camera_bitmap_for_service(
                svc,
                st,
                cam_zoom=bool(clamped_zoom),
                cam_glare=bool(clamped_glare),
            )
            if normalize_eink_view(view) == "camera"
            else None
        )
        png_bytes = render_eink_png_bytes(
            st,
            view=view,
            bat=clamped_bat,
            bat_mv=clamped_mv,
            chg=clamped_chg,
            sel_op=clamped_sel,
            show_pos=clamped_pos,
            now_epoch=now_epoch,
            cam_zoom=clamped_zoom,
            cam_glare=clamped_glare,
            cam_poll=clamped_poll,
            camera_bitmap=cam_bmp,
        )
        return Response(content=png_bytes, media_type="image/png", headers=_build_eink_headers(st))

    @router.get("/api/monitor/eink.bin")
    def get_monitor_eink_bin(
        request: Request,
        view: str = "overview",
        bat: int = -1,
        bat_mv: int = 0,
        chg: int = 0,
        sel_op: int = -1,
        show_pos: int = 0,
        now_epoch: Optional[float] = None,
        cam_zoom: int = 0,
        cam_glare: int = 1,
        cam_poll: int = 0,
    ) -> Response:
        st = svc.get_status_model(base_url=resolve_lan_base_url(request))
        clamped_bat = max(-1, min(100, int(bat)))
        clamped_mv = max(0, min(10000, int(bat_mv)))
        clamped_chg = 1 if int(chg) else 0
        clamped_sel = max(-1, min(999, int(sel_op)))
        clamped_pos = 1 if int(show_pos) else 0
        clamped_zoom = 1 if int(cam_zoom) else 0
        clamped_glare = 1 if int(cam_glare) else 0
        clamped_poll = max(0, min(3600, int(cam_poll)))
        cam_bmp = (
            get_eink_camera_bitmap_for_service(
                svc,
                st,
                cam_zoom=bool(clamped_zoom),
                cam_glare=bool(clamped_glare),
            )
            if normalize_eink_view(view) == "camera"
            else None
        )
        fw_hdr = (request.headers.get("x-z1-fw-version") or "").strip()
        dev_hdr = (request.headers.get("x-z1-device") or "").strip()
        is_device_poll = (request.headers.get("x-z1-ui") == "0") or bool(fw_hdr) or bool(dev_hdr)
        fw_mismatch = False
        expected_fw = None
        if is_device_poll:
            client_ip = request.client.host if request.client else ""
            info = svc.record_companion_client(
                device=dev_hdr or "xteink",
                fw_version=fw_hdr or None,
                client_ip=client_ip,
            )
            fw_mismatch = info.mismatch
            expected_fw = info.expected_version
        raw_bytes = render_eink_raw_1bit(
            st,
            view=view,
            bat=clamped_bat,
            bat_mv=clamped_mv,
            chg=clamped_chg,
            sel_op=clamped_sel,
            show_pos=clamped_pos,
            now_epoch=now_epoch,
            cam_zoom=clamped_zoom,
            cam_glare=clamped_glare,
            cam_poll=clamped_poll,
            camera_bitmap=cam_bmp,
            fw_mismatch=fw_mismatch,
        )
        return Response(
            content=raw_bytes,
            media_type="application/octet-stream",
            headers=_build_eink_headers(st, expected_fw=expected_fw, fw_mismatch=fw_mismatch),
        )

    @router.get("/api/monitor/xteink/firmware-info")
    def get_xteink_firmware_info(request: Request) -> JSONResponse:
        lan_host, lan_port = _resolve_xteink_lan_host_and_port(request)
        patch_path = resolve_xteink_crosspoint_patch_path(firmware_dir=firmware_dir)
        boards_list: List[Dict[str, Any]] = []
        for board_key in ("x4pro", "x4c", "x4"):
            spec = XTEINK_BOARD_SPECS[board_key]
            fw_path = resolve_xteink_firmware_path(board_key, firmware_dir=firmware_dir)
            available = fw_path is not None
            size_bytes = 0
            sha256_hex = ""
            has_board_tag = False
            magic_ok = False
            if fw_path is not None:
                raw = fw_path.read_bytes()
                size_bytes = len(raw)
                sha256_hex = hashlib.sha256(raw).hexdigest()
                magic_ok = size_bytes > 0 and raw[0] == ESP_IMAGE_MAGIC
                has_board_tag = spec["board_tag"].encode("ascii") in raw

            cp_filename = spec["crosspoint_dualboot_filename"]
            cp_path = resolve_xteink_crosspoint_dualboot_path(board_key, firmware_dir=firmware_dir)
            cp_available = cp_path is not None
            cp_size_bytes = 0
            cp_sha256_hex = ""
            cp_magic_ok = False
            cp_has_board_tag = False
            if cp_path is not None:
                cp_raw = cp_path.read_bytes()
                cp_size_bytes = len(cp_raw)
                cp_sha256_hex = hashlib.sha256(cp_raw).hexdigest()
                cp_magic_ok = cp_size_bytes > 0 and cp_raw[0] == ESP_IMAGE_MAGIC
                cp_has_board_tag = spec["board_tag"].encode("ascii") in cp_raw

            boards_list.append(
                {
                    "board": board_key,
                    "name": spec["name"],
                    "chip_family": spec["chip_family"],
                    "chip_id": spec["chip_id"],
                    "board_tag": spec["board_tag"],
                    "filename": spec["filename"],
                    "default": spec["default"],
                    "available": available,
                    "size_bytes": size_bytes,
                    "sha256": sha256_hex,
                    "magic_ok": magic_ok,
                    "has_board_tag": has_board_tag,
                    "fits_ota_slot": available and (0 < size_bytes <= XTEINK_OTA_1_SIZE),
                    "firmware_url": f"/api/monitor/xteink/firmware/{board_key}.bin",
                    "sd_bundle_url": f"/api/monitor/xteink/sd-bundle.zip?board={board_key}",
                    "crosspoint_dualboot": {
                        "available": cp_available,
                        "filename": cp_filename,
                        "size_bytes": cp_size_bytes,
                        "sha256": cp_sha256_hex,
                        "magic_ok": cp_magic_ok,
                        "has_board_tag": cp_has_board_tag,
                        "fits_ota_slot": cp_available and (0 < cp_size_bytes <= XTEINK_OTA_0_SIZE),
                        "url": f"/api/monitor/xteink/crosspoint-dualboot/{board_key}.bin",
                    },
                }
            )

        payload: Dict[str, Any] = {
            "ok": True,
            "default_board": "x4pro",
            "lan_host": lan_host,
            "lan_port": lan_port,
            "config_template": {
                "host": lan_host,
                "port": lan_port,
            },
            "partitions": {
                "flash_size": XTEINK_FLASH_SIZE_BYTES,
                "flash_size_hex": hex(XTEINK_FLASH_SIZE_BYTES),
                "nvs": {
                    "offset": XTEINK_NVS_OFFSET,
                    "offset_hex": f"0x{XTEINK_NVS_OFFSET:X}",
                    "size": XTEINK_NVS_SIZE,
                    "size_hex": f"0x{XTEINK_NVS_SIZE:X}",
                },
                "otadata": {
                    "offset": XTEINK_OTADATA_OFFSET,
                    "offset_hex": f"0x{XTEINK_OTADATA_OFFSET:X}",
                    "size": XTEINK_OTADATA_SIZE,
                    "size_hex": f"0x{XTEINK_OTADATA_SIZE:X}",
                },
                "ota_0": {
                    "offset": XTEINK_OTA_0_OFFSET,
                    "offset_hex": f"0x{XTEINK_OTA_0_OFFSET:X}",
                    "size": XTEINK_OTA_0_SIZE,
                    "size_hex": f"0x{XTEINK_OTA_0_SIZE:X}",
                    "label": "app0",
                    "role": "CrossPoint Reader (Primary Slot)",
                },
                "ota_1": {
                    "offset": XTEINK_OTA_1_OFFSET,
                    "offset_hex": f"0x{XTEINK_OTA_1_OFFSET:X}",
                    "size": XTEINK_OTA_1_SIZE,
                    "size_hex": f"0x{XTEINK_OTA_1_SIZE:X}",
                    "label": "app1",
                    "role": "Z1 CNC Monitor (Secondary Dual-Boot Slot)",
                },
                "spiffs": {
                    "offset": XTEINK_SPIFFS_OFFSET,
                    "offset_hex": f"0x{XTEINK_SPIFFS_OFFSET:X}",
                    "size": XTEINK_SPIFFS_SIZE,
                    "size_hex": f"0x{XTEINK_SPIFFS_SIZE:X}",
                },
            },
            "boards": boards_list,
            "patch_url": "/api/monitor/xteink/crosspoint-patch.diff",
            "patch_available": patch_path is not None,
            "usb_ports_url": "/api/monitor/xteink/usb-ports",
            "otadata_urls": {
                "ota_1": "/api/monitor/xteink/otadata.bin?slot=ota_1",
                "ota_0": "/api/monitor/xteink/otadata.bin?slot=ota_0",
            },
            "esptool_bundle_url": "/static/vendor/esptool-js.js",
        }
        return JSONResponse(content=payload, headers=_NO_STORE_HEADERS)

    @router.get("/api/monitor/xteink/firmware/{board}.bin")
    def get_xteink_firmware_bin(board: str) -> Response:
        b = str(board or "").strip().lower()
        spec = XTEINK_BOARD_SPECS.get(b)
        if spec is None:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown Xteink board '{board}' (expected x4pro, x4c, or x4)",
            )
        fw_path = resolve_xteink_firmware_path(b, firmware_dir=firmware_dir)
        if fw_path is None:
            raise HTTPException(
                status_code=404,
                detail=f"Firmware image for '{b}' is not built yet",
            )
        raw = fw_path.read_bytes()
        sha256_hex = hashlib.sha256(raw).hexdigest()
        headers = {
            **_NO_STORE_HEADERS,
            "Content-Disposition": f'attachment; filename="{spec["filename"]}"',
            "X-Xteink-Board": b,
            "X-Xteink-Chip-Family": spec["chip_family"],
            "X-Xteink-Sha256": sha256_hex,
        }
        return Response(content=raw, media_type="application/octet-stream", headers=headers)

    @router.get("/api/monitor/xteink/crosspoint-dualboot/{board}.bin")
    def get_xteink_crosspoint_dualboot_bin(board: str) -> Response:
        b = str(board or "").strip().lower()
        spec = XTEINK_BOARD_SPECS.get(b)
        if spec is None:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown Xteink board '{board}' (expected x4pro, x4c, or x4)",
            )
        cp_path = resolve_xteink_crosspoint_dualboot_path(b, firmware_dir=firmware_dir)
        if cp_path is None:
            raise HTTPException(
                status_code=404,
                detail=f"Dual-boot CrossPoint image for '{b}' is not built yet",
            )
        raw = cp_path.read_bytes()
        sha256_hex = hashlib.sha256(raw).hexdigest()
        headers = {
            **_NO_STORE_HEADERS,
            "Content-Disposition": f'attachment; filename="{spec["crosspoint_dualboot_filename"]}"',
            "X-Xteink-Board": b,
            "X-Xteink-Chip-Family": spec["chip_family"],
            "X-Xteink-Sha256": sha256_hex,
        }
        return Response(content=raw, media_type="application/octet-stream", headers=headers)

    @router.get("/api/monitor/xteink/crosspoint-patch.diff")
    def get_xteink_crosspoint_patch_diff() -> Response:
        patch_path = resolve_xteink_crosspoint_patch_path(firmware_dir=firmware_dir)
        if patch_path is None:
            raise HTTPException(
                status_code=404,
                detail="crosspoint_dualboot_patch.diff not found",
            )
        raw = patch_path.read_bytes()
        headers = {
            **_NO_STORE_HEADERS,
            "Content-Disposition": 'attachment; filename="crosspoint_dualboot_patch.diff"',
        }
        return Response(
            content=raw,
            media_type="text/x-diff; charset=utf-8",
            headers=headers,
        )

    @router.get("/api/monitor/xteink/usb-ports")
    def get_xteink_usb_ports() -> JSONResponse:
        payload = scan_xteink_usb_ports()
        return JSONResponse(content=payload, headers=_NO_STORE_HEADERS)

    @router.get("/api/monitor/xteink/otadata.bin")
    def get_xteink_otadata_bin(
        slot: str = "ota_1",
        seq: Optional[int] = None,
    ) -> Response:
        try:
            canonical_slot, _ = normalize_ota_slot_name(slot)
            otadata_bytes = build_otadata_partition_bytes(slot=canonical_slot, seq=seq)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        headers = {
            **_NO_STORE_HEADERS,
            "Content-Disposition": f'attachment; filename="otadata_{canonical_slot}.bin"',
            "X-Xteink-Ota-Slot": canonical_slot,
        }
        return Response(content=otadata_bytes, media_type="application/octet-stream", headers=headers)

    @router.get("/api/monitor/xteink/sd-bundle.zip")
    def get_xteink_sd_bundle_zip(request: Request, board: str = "x4pro") -> Response:
        b = str(board or "").strip().lower()
        if b not in XTEINK_BOARD_SPECS:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown Xteink board '{board}' (expected x4pro, x4c, or x4)",
            )
        lan_host, lan_port = _resolve_xteink_lan_host_and_port(request)
        try:
            zip_fname, zip_bytes = build_xteink_sd_bundle_zip_bytes(
                board=b,
                lan_host=lan_host,
                lan_port=lan_port,
                firmware_dir=firmware_dir,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        headers = {
            **_NO_STORE_HEADERS,
            "Content-Disposition": f'attachment; filename="{zip_fname}"',
            "X-Xteink-Board": b,
        }
        return Response(content=zip_bytes, media_type="application/zip", headers=headers)

    return router
