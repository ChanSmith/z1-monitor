from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
import logging
import math
import struct
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from websockets.sync.client import connect as ws_sync_connect

logger = logging.getLogger(__name__)

_JPEG_SOF_MARKERS = frozenset({0xC0, 0xC1, 0xC2, 0xC3})

CAMERA_PATCH_MAGIC = b"Z1"
CAMERA_PATCH_VERSION = 1
CAMERA_PATCH_FLAG_KEYFRAME = 0x01
CAMERA_PATCH_FLAG_RGB565 = 0x02
CAMERA_PATCH_HEADER_STRUCT = struct.Struct("<2sBBHHHH")
CAMERA_PATCH_HEADER_SIZE = CAMERA_PATCH_HEADER_STRUCT.size  # 12 bytes
DEFAULT_ROI_RECT: Tuple[int, int, int, int] = (160, 120, 320, 240)


def _build_antiglare_luts() -> Dict[str, np.ndarray]:
    """
    Precompute lookup tables for fast, spatially-adaptive CNC enclosure anti-glare:
    - Base illumination curve: lifts deep dark enclosure shadows (< 0.30),
      anchors midtones without washing out dark wasteboards, and pulls bright
      LED specular glare (> 0.48) down to a comfortable matte ceiling.
    - Amplitude-gated local detail LUTs (511 entries for diff in [-255..255]):
      amplifies subtle engraving / workpiece / laser-marking micro-contrast in
      glare zones while tapering smoothly back to 1.0x on steep step edges so
      dark/bright halos do not form.
    - Channel-aware clip-blend weight: blends unclipped min(R,G,B) (e.g. blue on
      brass/copper) into luminance detail when R/G approach 255.
    - Final smooth soft-knee output roll-off above 185 -> 222 to eliminate bright
      border overshoot along clipped specular regions.
    """
    u = np.arange(256, dtype=np.float32) / 255.0

    shadow_lift = 0.13 * np.power(np.clip(1.0 - u / 0.30, 0.0, 1.0), 1.5)
    glare_excess = np.clip(u - 0.48, 0.0, 0.52)
    base_tone = (u + shadow_lift - 0.34 * np.power(glare_excess / 0.52, 1.35)).astype(np.float32)
    glare_zone = np.clip((u - 0.42) / 0.40, 0.0, 1.0).astype(np.float32)

    d_val = np.arange(-255, 256, dtype=np.float32) / 255.0
    hi_gate = d_val / (1.0 + 81.0 * d_val * d_val)
    mid_gate = d_val / (1.0 + 25.0 * d_val * d_val)

    d_hi_base_i16 = np.rint(255.0 * (d_val + 0.45 * hi_gate)).astype(np.int16)
    d_hi_glare_i16 = np.rint(255.0 * (2.35 * hi_gate)).astype(np.int16)
    d_mid_base = (d_val + 0.15 * mid_gate).astype(np.float32)
    d_mid_glare = (0.65 * mid_gate).astype(np.float32)

    clip_w_q8 = np.rint(
        102.0 * np.clip((np.arange(256, dtype=np.float32) - 210.0) * (1.0 / 45.0), 0.0, 1.0)
    ).astype(np.int16)

    chroma_lut = np.clip(
        np.rint(128.0 + (np.arange(256, dtype=np.float32) - 128.0) * 1.15), 0, 255
    ).astype(np.uint8)

    y_raw = np.arange(512, dtype=np.float32)
    knee = 185.0
    ceiling = 222.0
    scale = 55.0
    soft_hi = knee + (ceiling - knee) * np.tanh((y_raw - knee) / scale)
    final_y_lut = np.clip(
        np.rint(np.where(y_raw > knee, soft_hi, y_raw)), 0, 255
    ).astype(np.uint8)

    return {
        "base_tone": base_tone,
        "glare_zone": glare_zone,
        "d_hi_base_i16": d_hi_base_i16,
        "d_hi_glare_i16": d_hi_glare_i16,
        "d_mid_base": d_mid_base,
        "d_mid_glare": d_mid_glare,
        "clip_w_q8": clip_w_q8,
        "chroma": chroma_lut,
        "final_y": final_y_lut,
    }


_ANTIGLARE_LUTS: Dict[str, np.ndarray] = _build_antiglare_luts()


def apply_antiglare(rgb: np.ndarray) -> np.ndarray:
    """
    Fast, spatially-adaptive anti-glare, dehaze, and local detail recovery for
    CNC enclosure video (pure NumPy + Pillow, ~16-18 ms at 640x480).

    - Suppresses intense overhead LED specular glare locally without flattening
      or washing out the surrounding enclosure.
    - Removes optical veiling haze when bright glare lifts the black floor.
    - Recovers subtle metallic surface/engraving detail in near-clipped zones
      using channel-aware effective luminance (`min(R,G,B)` blend) and
      amplitude-gated (halo-free) multi-scale local contrast boost.
    - Gently lifts deep enclosure shadows and restores chroma washed out by glare.
    - Preserves exact `(H, W, 3)` `uint8` shape.
    """
    arr = np.asarray(rgb, dtype=np.uint8)
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(f"Expected RGB array of shape (H, W, 3), got {arr.shape!r}")
    h, w, _ = arr.shape
    if h == 0 or w == 0:
        return arr.copy()

    # 1. C-speed RGB -> YCbCr decomposition via Pillow
    ycbcr = np.array(Image.fromarray(arr, mode="RGB").convert("YCbCr"), dtype=np.uint8)
    y_u8 = ycbcr[:, :, 0]

    # 2. Channel-aware effective luma: when brightest channel nears clipping,
    #    blend unclipped min(R,G,B) (e.g. blue channel on brass) to retain texture.
    r_u8, g_u8, b_u8 = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    c_min_u8 = np.minimum(np.minimum(r_u8, g_u8), b_u8)
    c_max_u8 = np.maximum(np.maximum(r_u8, g_u8), b_u8)

    y_eff_i16 = y_u8.astype(np.int16)
    diff_min = c_min_u8.astype(np.int16)
    diff_min -= y_eff_i16
    diff_min *= _ANTIGLARE_LUTS["clip_w_q8"][c_max_u8]
    diff_min >>= 8
    y_eff_i16 += diff_min
    np.clip(y_eff_i16, 0, 255, out=y_eff_i16)
    y_eff_u8 = y_eff_i16.astype(np.uint8)

    # 3. Multi-scale blur pyramid at 1/4 and 1/12 resolution
    w4 = max(1, min(w, max(4, w // 4)))
    h4 = max(1, min(h, max(4, h // 4)))
    w12 = max(1, min(w, max(4, w // 12)))
    h12 = max(1, min(h, max(4, h // 12)))

    y_im = Image.fromarray(y_u8, mode="L")
    y_mid_sm = Image.fromarray(y_eff_u8, mode="L").resize((w4, h4), Image.Resampling.BILINEAR)
    if w4 >= 4 and h4 >= 4:
        y_mid_sm = y_mid_sm.filter(ImageFilter.BoxBlur(1.5))
    l_bg_sm = y_im.resize((w12, h12), Image.Resampling.BILINEAR)
    if w12 >= 4 and h12 >= 4:
        l_bg_sm = l_bg_sm.filter(ImageFilter.BoxBlur(3.5))

    l_mid_q = np.asarray(y_mid_sm, dtype=np.uint8)
    l_bg_q = np.asarray(l_bg_sm.resize((w4, h4), Image.Resampling.BILINEAR), dtype=np.uint8)

    # Detect optical veiling glare (raised black floor caused by lens flare)
    step = 16 if (h >= 32 and w >= 32) else 1
    p02, p95 = np.percentile(y_u8[::step, ::step], (2.0, 95.0))
    base_q = _ANTIGLARE_LUTS["base_tone"][l_bg_q].copy()
    if p95 > 210.0 and p02 > 34.0:
        veil = min(0.11, float(p02 - 34.0) * (0.55 / 255.0))
        base_q -= veil
        base_q *= 1.0 / (1.0 - veil * 0.7)
        np.clip(base_q, 0.0, 0.92, out=base_q)

    glare_q = _ANTIGLARE_LUTS["glare_zone"][l_bg_q]
    d_mid_idx = l_mid_q.astype(np.int16) - l_bg_q.astype(np.int16) + 255
    low_y_q = (
        base_q
        + _ANTIGLARE_LUTS["d_mid_base"][d_mid_idx]
        + glare_q * _ANTIGLARE_LUTS["d_mid_glare"][d_mid_idx]
    )
    np.clip(low_y_q, 0.0, 1.0, out=low_y_q)

    # Pack all 3 smooth 1/4-res planes into one RGB image for a single C-speed upscale
    packed_q = np.empty((h4, w4, 3), dtype=np.uint8)
    packed_q[:, :, 0] = l_mid_q
    packed_q[:, :, 1] = np.rint(low_y_q * 255.0).astype(np.uint8)
    packed_q[:, :, 2] = np.rint(glare_q * 255.0).astype(np.uint8)
    packed_up = np.asarray(
        Image.fromarray(packed_q, mode="RGB").resize((w, h), Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )

    # 4. Full-res int16 halo-free detail boost + final soft-knee highlight roll-off
    d_hi_idx = y_eff_i16
    d_hi_idx -= packed_up[:, :, 0]
    d_hi_idx += 255

    glare_boost = _ANTIGLARE_LUTS["d_hi_glare_i16"][d_hi_idx] * packed_up[:, :, 2].astype(np.int16)
    glare_boost >>= 8

    y_out_i16 = packed_up[:, :, 1].astype(np.int16)
    y_out_i16 += _ANTIGLARE_LUTS["d_hi_base_i16"][d_hi_idx]
    y_out_i16 += glare_boost
    np.clip(y_out_i16, 0, 511, out=y_out_i16)

    # 5. Reassemble YCbCr with mild chroma recovery and convert back to RGB in C
    chroma_lut = _ANTIGLARE_LUTS["chroma"]
    ycbcr[:, :, 0] = _ANTIGLARE_LUTS["final_y"][y_out_i16]
    ycbcr[:, :, 1] = chroma_lut[ycbcr[:, :, 1]]
    ycbcr[:, :, 2] = chroma_lut[ycbcr[:, :, 2]]
    return np.asarray(Image.fromarray(ycbcr, mode="YCbCr").convert("RGB"), dtype=np.uint8)


def parse_rect(spec: Optional[str | Sequence[int]]) -> Optional[Tuple[int, int, int, int]]:
    """Parse `'x,y,w,h'` string or 4-int sequence into `(x, y, w, h)`."""
    if spec is None:
        return None
    if isinstance(spec, str):
        s = spec.strip()
        if not s or s.lower() in ("none", "null"):
            return None
        parts = [p.strip() for p in s.split(",")]
        if len(parts) != 4:
            raise ValueError(f"Expected 'x,y,w,h' rect, got {spec!r}")
        try:
            x, y, w, h = (int(p) for p in parts)
        except ValueError as exc:
            raise ValueError(f"Invalid integer in rect {spec!r}") from exc
    elif isinstance(spec, Sequence) and not isinstance(spec, (bytes, bytearray)):
        if len(spec) != 4:
            raise ValueError(f"Expected 4-element rect, got {spec!r}")
        try:
            x, y, w, h = (int(v) for v in spec)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid integer in rect {spec!r}") from exc
    else:
        raise ValueError(f"Unsupported rect value: {spec!r}")

    if w <= 0 or h <= 0:
        raise ValueError(f"Rect width and height must be positive, got {(x, y, w, h)!r}")
    return (x, y, w, h)


def clamp_rect(
    rect: Tuple[int, int, int, int],
    frame_w: int,
    frame_h: int,
    *,
    min_size: int = 32,
    align: int = 2,
) -> Tuple[int, int, int, int]:
    """
    Clamp `(x, y, w, h)` safely into `[0, frame_w] x [0, frame_h]`, enforcing
    at least `min(min_size, frame_dim)` and outward alignment to `align` pixels.
    """
    fw = max(1, int(frame_w))
    fh = max(1, int(frame_h))
    eff_min_w = min(max(1, int(min_size)), fw)
    eff_min_h = min(max(1, int(min_size)), fh)
    a = max(1, int(align))

    x, y, w, h = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    x = max(0, min(x, fw - eff_min_w))
    y = max(0, min(y, fh - eff_min_h))
    w = max(eff_min_w, min(w, fw - x))
    h = max(eff_min_h, min(h, fh - y))

    if a > 1:
        x0 = (x // a) * a
        y0 = (y // a) * a
        x1 = min(fw, ((x + w + a - 1) // a) * a)
        y1 = min(fh, ((y + h + a - 1) // a) * a)
        if (x1 - x0) < eff_min_w:
            x1 = min(fw, x0 + eff_min_w)
            if (x1 - x0) < eff_min_w:
                x0 = max(0, ((fw - eff_min_w) // a) * a)
                x1 = fw
        if (y1 - y0) < eff_min_h:
            y1 = min(fh, y0 + eff_min_h)
            if (y1 - y0) < eff_min_h:
                y0 = max(0, ((fh - eff_min_h) // a) * a)
                y1 = fh
        return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))

    return (x, y, w, h)


def pack_camera_patch_header(
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    is_keyframe: bool,
    is_rgb565: bool,
) -> bytes:
    """Pack the 12-byte little-endian Z1 binary patch header."""
    flags = 0
    if is_keyframe:
        flags |= CAMERA_PATCH_FLAG_KEYFRAME
    if is_rgb565:
        flags |= CAMERA_PATCH_FLAG_RGB565
    return CAMERA_PATCH_HEADER_STRUCT.pack(
        CAMERA_PATCH_MAGIC,
        flags,
        CAMERA_PATCH_VERSION,
        max(0, min(65535, int(x))),
        max(0, min(65535, int(y))),
        max(0, min(65535, int(w))),
        max(0, min(65535, int(h))),
    )


def unpack_camera_patch_header(data: bytes) -> Tuple[int, int, int, int, int, int]:
    """
    Unpack the 12-byte Z1 binary patch header.

    Returns `(flags, version, x, y, w, h)`. Raises `ValueError` if invalid.
    """
    if len(data) < CAMERA_PATCH_HEADER_SIZE:
        raise ValueError("Packet shorter than 12-byte Z1 patch header")
    magic, flags, version, x, y, w, h = CAMERA_PATCH_HEADER_STRUCT.unpack_from(data, 0)
    if magic != CAMERA_PATCH_MAGIC:
        raise ValueError(f"Invalid Z1 patch header magic: {magic!r}")
    return (flags, version, x, y, w, h)


def compute_delta_bbox(
    prev_rgb: np.ndarray,
    cur_rgb: np.ndarray,
    *,
    threshold: int = 18,
) -> Optional[Tuple[int, int, int, int]]:
    """
    Compute 16-pixel MCU-aligned bounding box `(x, y, w, h)` of pixels where
    `abs(cur_rgb - prev_rgb) > threshold` in any RGB channel.

    Returns `None` when no pixels exceed *threshold*.
    """
    if prev_rgb.shape != cur_rgb.shape or cur_rgb.ndim != 3:
        h, w = cur_rgb.shape[:2]
        return (0, 0, int(w), int(h))

    thr = max(1, min(255, int(threshold)))
    diff = np.maximum(cur_rgb, prev_rgb) - np.minimum(cur_rgb, prev_rgb)
    changed = np.any(diff > thr, axis=2)
    if not np.any(changed):
        return None

    h, w = changed.shape
    ys = np.flatnonzero(changed.any(axis=1))
    xs = np.flatnonzero(changed.any(axis=0))
    x0 = int(xs[0]) & ~15
    y0 = int(ys[0]) & ~15
    x1 = min(w, (int(xs[-1]) + 1 + 15) & ~15)
    y1 = min(h, (int(ys[-1]) + 1 + 15) & ~15)
    return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def encode_rgb_array(rgb: np.ndarray, *, quality: int = 75, fmt: str = "jpeg") -> bytes:
    """
    Encode an `(H, W, 3)` uint8 RGB array as ESP32-optimal baseline 4:2:0 JPEG
    or little-endian RGB565 (`<u2`).
    """
    fmt_norm = (fmt or "jpeg").strip().lower()
    if fmt_norm == "jpg":
        fmt_norm = "jpeg"
    if fmt_norm == "jpeg":
        q_eff = clamp_quality(quality) if int(quality) > 0 else 75
        buf = BytesIO()
        Image.fromarray(rgb, mode="RGB").save(
            buf,
            format="JPEG",
            quality=q_eff,
            subsampling=2,
            optimize=False,
            progressive=False,
        )
        return buf.getvalue()
    if fmt_norm == "rgb565":
        arr = np.asarray(rgb, dtype=np.uint16)
        rgb565 = (
            ((arr[:, :, 0] & 0xF8) << 8)
            | ((arr[:, :, 1] & 0xFC) << 3)
            | (arr[:, :, 2] >> 3)
        )
        return rgb565.astype("<u2").tobytes()
    raise ValueError(f"Unsupported camera format: {fmt!r}")


def decode_and_process_rgb(
    raw_jpeg: bytes,
    *,
    width: int = 0,
    height: int = 0,
    crop: Optional[Tuple[int, int, int, int]] = None,
    enhance: bool = False,
) -> np.ndarray:
    """
    Decode *raw_jpeg* to RGB, optionally apply native-res `crop` BEFORE optional
    `width`/`height` resize and optional `apply_antiglare` enhancement.
    """
    w_req = clamp_dimension(width) if int(width) > 0 else 0
    h_req = clamp_dimension(height) if int(height) > 0 else 0

    with Image.open(BytesIO(raw_jpeg)) as im:
        rgb = im.convert("RGB") if im.mode != "RGB" else im
        if crop is not None:
            src_w, src_h = rgb.size
            cx, cy, cw, ch = clamp_rect(crop, src_w, src_h, min_size=32, align=2)
            rgb = rgb.crop((cx, cy, cx + cw, cy + ch))

        src_w, src_h = rgb.size
        if w_req > 0 and h_req > 0:
            out_w, out_h = w_req, h_req
        elif w_req > 0:
            out_w = w_req
            out_h = max(1, round(src_h * (w_req / max(1, src_w))))
        elif h_req > 0:
            out_h = h_req
            out_w = max(1, round(src_w * (h_req / max(1, src_h))))
        else:
            out_w, out_h = src_w, src_h

        if (out_w, out_h) != (src_w, src_h):
            rgb = rgb.resize((out_w, out_h), Image.Resampling.BILINEAR)

        arr = np.asarray(rgb, dtype=np.uint8)
        if not arr.flags.writeable:
            arr = arr.copy()

    if enhance:
        arr = apply_antiglare(arr)
    return arr


@dataclass(frozen=True)
class CameraFrame:
    """Single raw JPEG frame captured from the upstream camera or demo generator."""

    seq: int
    data: bytes
    width: int
    height: int
    timestamp: float


def is_valid_jpeg(data: bytes) -> bool:
    """Return True if *data* starts with JPEG SOI (FFD8) and ends with EOI (FFD9)."""
    return len(data) >= 4 and data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"


def parse_jpeg_dimensions(data: bytes) -> Tuple[int, int]:
    """Extract (width, height) from JPEG SOF markers without full image decode."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return (0, 0)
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
        if marker == 0xDA:  # Start of Scan; SOF must appear before SOS
            break
        if idx + 2 > n:
            break
        seg_len = (data[idx] << 8) | data[idx + 1]
        if seg_len < 2 or idx + seg_len > n:
            break
        if marker in _JPEG_SOF_MARKERS and seg_len >= 7:
            height = (data[idx + 3] << 8) | data[idx + 4]
            width = (data[idx + 5] << 8) | data[idx + 6]
            return (width, height)
        idx += seg_len
    return (0, 0)


def clamp_dimension(value: int, min_val: int = 64, max_val: int = 1280) -> int:
    """Clamp requested positive image dimension into safe bounds."""
    return max(min_val, min(max_val, int(value)))


def clamp_quality(value: int, min_val: int = 20, max_val: int = 95) -> int:
    """Clamp JPEG encoding quality into [20, 95]."""
    return max(min_val, min(max_val, int(value)))


def generate_demo_jpeg(
    width: int = 640,
    height: int = 480,
    *,
    tick: int = 0,
    state_text: str = "DEMO",
    progress_pct: float = 0.0,
    job_name: str = "",
) -> bytes:
    """Render a lightweight synthetic 640x480 JPEG frame for demo mode & tests."""
    w = max(64, int(width))
    h = max(64, int(height))
    img = Image.new("RGB", (w, h), (16, 20, 28))
    draw = ImageDraw.Draw(img)

    # Subtle alignment grid
    for gx in range(0, w, 80):
        draw.line([(gx, 0), (gx, h)], fill=(28, 35, 48), width=1)
    for gy in range(0, h, 80):
        draw.line([(0, gy), (w, gy)], fill=(28, 35, 48), width=1)

    # Simulated workpiece circle
    cx_base = w // 2
    cy_base = h // 2
    radius = min(w, h) // 4
    draw.ellipse(
        [cx_base - radius, cy_base - radius, cx_base + radius, cy_base + radius],
        outline=(180, 140, 60),
        width=2,
    )

    # Moving spindle crosshair
    angle = tick * 0.14
    cx = int(cx_base + math.cos(angle) * (radius * 0.55))
    cy = int(cy_base + math.sin(angle * 1.3) * (radius * 0.45))
    draw.line([(cx - 18, cy), (cx + 18, cy)], fill=(80, 220, 140), width=2)
    draw.line([(cx, cy - 18), (cx, cy + 18)], fill=(80, 220, 140), width=2)
    draw.ellipse([cx - 6, cy - 6, cx + 6, cy + 6], outline=(80, 220, 140), width=2)

    # Header & status overlay
    ts_str = time.strftime("%H:%M:%S")
    header = f"Z1 CAM [{state_text}]  {ts_str}  #{tick}"
    draw.rectangle([12, 12, w - 12, 42], fill=(24, 30, 42), outline=(52, 64, 84))
    draw.text((22, 21), header, fill=(230, 236, 245))

    if job_name:
        draw.text((22, 50), job_name[:48], fill=(160, 175, 195))

    # Progress bar at bottom
    pct = max(0.0, min(100.0, float(progress_pct)))
    bar_x0, bar_y0, bar_x1, bar_y1 = 20, h - 34, w - 20, h - 16
    draw.rectangle([bar_x0, bar_y0, bar_x1, bar_y1], fill=(26, 32, 44), outline=(64, 78, 100))
    fill_w = int((bar_x1 - bar_x0 - 2) * (pct / 100.0))
    if fill_w > 0:
        draw.rectangle([bar_x0 + 1, bar_y0 + 1, bar_x0 + 1 + fill_w, bar_y1 - 1], fill=(64, 175, 115))
    draw.text((bar_x0 + 8, bar_y0 + 3), f"{pct:.1f}%", fill=(235, 240, 248))

    buf = BytesIO()
    img.save(buf, format="JPEG", quality=75, subsampling=2, optimize=False, progressive=False)
    return buf.getvalue()


class Z1CameraManager:
    """
    Device-agnostic upstream WebSocket camera manager for Makera Z1 (`:82/ws_video`).

    Features:
    - On-demand + refcounted streaming (`acquire_viewer` / `release_viewer`) with
      configurable `idle_grace_sec` and explicit `keep_alive` override.
    - Latest-frame-wins `wait_for_frame` using `threading.Condition` (never queues stale frames).
    - Zero-overhead raw JPEG passthrough plus cached Pillow/NumPy resizing and
      little-endian RGB565 conversion for embedded displays.
    - Synthetic demo frame support via `demo_frame_provider`.
    """

    def __init__(
        self,
        *,
        host: str = "",
        port: int = 82,
        idle_grace_sec: float = 5.0,
        reconnect_min_sec: float = 1.0,
        reconnect_max_sec: float = 15.0,
        demo_fps: float = 15.0,
        host_resolver: Optional[Callable[[], str]] = None,
        demo_frame_provider: Optional[Callable[[], Optional[bytes]]] = None,
        ws_connect: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._cond = threading.Condition()
        self._host: str = str(host or "").strip()
        self._port: int = int(port) if int(port) > 0 else 82
        self._idle_grace_sec: float = max(0.0, float(idle_grace_sec))
        self._reconnect_min_sec: float = max(0.1, float(reconnect_min_sec))
        self._reconnect_max_sec: float = max(self._reconnect_min_sec, float(reconnect_max_sec))
        self._demo_fps: float = max(1.0, float(demo_fps))
        self._host_resolver = host_resolver
        self._demo_frame_provider = demo_frame_provider
        self._ws_connect = ws_connect or ws_sync_connect

        self._viewers: int = 0
        self._keep_alive: bool = False
        self._manual_active: bool = False
        self._cooldown_until_mono: float = 0.0
        self._idle_since_mono: Optional[float] = None
        self._shutdown: bool = False

        self._connected: bool = False
        self._streaming: bool = False
        self._last_error: str = ""
        self._frame_seq: int = 0
        self._latest_frame: Optional[CameraFrame] = None
        self._frames_rx: int = 0
        self._frame_times: deque[float] = deque(maxlen=30)
        self._frame_sizes: deque[int] = deque(maxlen=30)

        self._transcode_cache_seq: int = 0
        self._transcode_cache: Dict[
            Tuple[int, int, int, str, Optional[Tuple[int, int, int, int]], bool],
            Tuple[bytes, int, int],
        ] = {}

        self._active_ws: Any = None
        self._worker_thread: Optional[threading.Thread] = None

    def _resolve_host_locked(self) -> str:
        if self._host:
            return self._host
        if self._host_resolver is not None:
            try:
                resolved = str(self._host_resolver() or "").strip()
                if resolved:
                    return resolved
            except Exception:
                pass
        return ""

    def _is_actively_requested_locked(self, now: Optional[float] = None) -> bool:
        if self._viewers > 0 or self._keep_alive or self._manual_active:
            return True
        if self._cooldown_until_mono > 0.0:
            t = time.monotonic() if now is None else now
            if t < self._cooldown_until_mono:
                return True
        return False

    def _should_stream_locked(self) -> bool:
        if self._shutdown:
            return False
        now = time.monotonic()
        if self._is_actively_requested_locked(now):
            return True
        idle_start = self._idle_since_mono
        if self._cooldown_until_mono > 0.0:
            if idle_start is None or self._cooldown_until_mono > idle_start:
                idle_start = self._cooldown_until_mono
        if idle_start is not None:
            return (now - idle_start) < self._idle_grace_sec
        return False

    def _close_active_ws_locked(self) -> None:
        ws = self._active_ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def _ensure_worker_locked(self) -> None:
        if not self._should_stream_locked():
            return
        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                name="z1-camera-ws",
                daemon=True,
            )
            self._worker_thread.start()

    def set_host(self, host: str, port: Optional[int] = None) -> None:
        clean_host = str(host or "").strip()
        new_port = int(port) if port is not None and int(port) > 0 else None
        with self._cond:
            changed = clean_host != self._host or (new_port is not None and new_port != self._port)
            self._host = clean_host
            if new_port is not None:
                self._port = new_port
            if changed:
                self._close_active_ws_locked()
            self._cond.notify_all()

    def set_keep_alive(self, enabled: bool) -> None:
        with self._cond:
            self._keep_alive = bool(enabled)
            if self._keep_alive:
                self._idle_since_mono = None
                self._ensure_worker_locked()
            elif not self._is_actively_requested_locked():
                self._idle_since_mono = time.monotonic()
                if self._idle_grace_sec <= 0.0:
                    self._close_active_ws_locked()
            self._cond.notify_all()

    def touch_cooldown(self, cooldown_sec: float = 180.0) -> None:
        """Keep the upstream camera warm for at least *cooldown_sec* seconds (e.g. for E-Ink polling)."""
        dur = max(0.0, float(cooldown_sec))
        if dur <= 0.0:
            return
        now = time.monotonic()
        with self._cond:
            if self._shutdown:
                return
            self._cooldown_until_mono = max(self._cooldown_until_mono, now + dur)
            self._idle_since_mono = None
            self._ensure_worker_locked()
            self._cond.notify_all()

    def acquire_viewer(self) -> int:
        with self._cond:
            self._viewers += 1
            self._idle_since_mono = None
            self._ensure_worker_locked()
            self._cond.notify_all()
            return self._viewers

    def release_viewer(self) -> int:
        with self._cond:
            self._viewers = max(0, self._viewers - 1)
            if not self._is_actively_requested_locked():
                self._idle_since_mono = time.monotonic()
                if self._idle_grace_sec <= 0.0:
                    self._close_active_ws_locked()
            self._cond.notify_all()
            return self._viewers

    def start(self, host: Optional[str] = None, port: Optional[int] = None) -> None:
        with self._cond:
            if host is not None:
                clean_host = str(host).strip()
                if clean_host != self._host:
                    self._host = clean_host
                    self._close_active_ws_locked()
            if port is not None and int(port) > 0:
                p = int(port)
                if p != self._port:
                    self._port = p
                    self._close_active_ws_locked()
            self._manual_active = True
            self._idle_since_mono = None
            self._ensure_worker_locked()
            self._cond.notify_all()

    def stop(self) -> None:
        thread_to_join: Optional[threading.Thread] = None
        with self._cond:
            self._manual_active = False
            self._keep_alive = False
            self._cooldown_until_mono = 0.0
            self._idle_since_mono = None
            self._close_active_ws_locked()
            if self._worker_thread is not None and self._worker_thread.is_alive():
                if threading.current_thread() is not self._worker_thread:
                    thread_to_join = self._worker_thread
            self._cond.notify_all()
        if thread_to_join is not None:
            thread_to_join.join(timeout=2.0)

    def shutdown(self) -> None:
        with self._cond:
            self._shutdown = True
            self._cond.notify_all()
        self.stop()

    def _ingest_frame(self, raw_jpeg: bytes) -> None:
        now = time.monotonic()
        w, h = parse_jpeg_dimensions(raw_jpeg)
        with self._cond:
            if (w <= 0 or h <= 0) and self._latest_frame is not None:
                w = self._latest_frame.width
                h = self._latest_frame.height
            self._frame_seq += 1
            self._frames_rx += 1
            self._frame_times.append(now)
            self._frame_sizes.append(len(raw_jpeg))
            self._latest_frame = CameraFrame(
                seq=self._frame_seq,
                data=raw_jpeg,
                width=w,
                height=h,
                timestamp=now,
            )
            self._transcode_cache_seq = self._frame_seq
            self._transcode_cache.clear()
            self._cond.notify_all()

    def _get_demo_frame(self) -> Optional[bytes]:
        if self._demo_frame_provider is None:
            return None
        try:
            data = self._demo_frame_provider()
        except Exception:
            return None
        if data is not None and is_valid_jpeg(data):
            return data
        return None

    def _sleep_interruptible(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        with self._cond:
            while self._should_stream_locked():
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(timeout=rem)

    def _worker_loop(self) -> None:
        backoff = self._reconnect_min_sec
        demo_interval = 1.0 / self._demo_fps

        while True:
            with self._cond:
                if not self._should_stream_locked():
                    self._connected = False
                    self._streaming = False
                    self._active_ws = None
                    self._cond.notify_all()
                    return
                target_host = self._resolve_host_locked()
                target_port = self._port

            demo_bytes = self._get_demo_frame()
            if demo_bytes is not None:
                with self._cond:
                    self._connected = True
                    self._streaming = True
                    self._last_error = ""
                self._ingest_frame(demo_bytes)
                backoff = self._reconnect_min_sec
                self._sleep_interruptible(demo_interval)
                continue

            if not target_host:
                with self._cond:
                    self._connected = False
                    self._streaming = False
                    self._last_error = "No Z1 host configured"
                    self._cond.notify_all()
                self._sleep_interruptible(0.5)
                continue

            uri = f"ws://{target_host}:{target_port}/ws_video"
            ws = None
            try:
                ws = self._ws_connect(
                    uri,
                    open_timeout=5.0,
                    close_timeout=1.0,
                    max_size=4 * 1024 * 1024,
                )
                with self._cond:
                    if not self._should_stream_locked():
                        try:
                            ws.close()
                        except Exception:
                            pass
                        continue
                    self._active_ws = ws
                    self._connected = True
                    self._last_error = ""
                    self._cond.notify_all()

                ws.send("start_stream")
                with self._cond:
                    self._streaming = True
                    self._cond.notify_all()
                backoff = self._reconnect_min_sec

                while True:
                    with self._cond:
                        if not self._should_stream_locked():
                            break
                        cur_host = self._resolve_host_locked()
                        if cur_host != target_host or self._port != target_port:
                            break
                    if self._demo_frame_provider is not None and self._get_demo_frame() is not None:
                        break

                    try:
                        msg = ws.recv(timeout=0.5)
                    except TimeoutError:
                        continue

                    if isinstance(msg, (bytes, bytearray)):
                        raw = bytes(msg)
                        if is_valid_jpeg(raw):
                            self._ingest_frame(raw)
            except Exception as exc:
                with self._cond:
                    if self._should_stream_locked():
                        self._last_error = str(exc) or exc.__class__.__name__
            finally:
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
                with self._cond:
                    if self._active_ws is ws:
                        self._active_ws = None
                    self._connected = False
                    self._streaming = False
                    self._cond.notify_all()

            with self._cond:
                if not self._should_stream_locked():
                    continue
            self._sleep_interruptible(backoff)
            backoff = min(self._reconnect_max_sec, backoff * 1.5)

    def wait_for_frame(self, last_seq: int, timeout: float = 2.0) -> Optional[CameraFrame]:
        """Block until a frame newer than *last_seq* arrives, returning the latest frame."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while self._frame_seq <= last_seq and not self._shutdown:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return None
                self._cond.wait(timeout=rem)
            if self._shutdown or self._frame_seq <= last_seq:
                return None
            return self._latest_frame

    def get_latest_frame(self) -> Optional[CameraFrame]:
        with self._cond:
            return self._latest_frame

    def render_frame_with_dims(
        self,
        raw_jpeg: bytes,
        *,
        width: int = 0,
        height: int = 0,
        quality: int = 75,
        fmt: str = "jpeg",
        crop: Optional[Tuple[int, int, int, int]] = None,
        enhance: bool = False,
        frame_seq: Optional[int] = None,
    ) -> Tuple[bytes, int, int]:
        """
        Transform *raw_jpeg* according to optional native `crop`, target
        dimensions, `enhance` (anti-glare), quality, and format.

        - Passthrough: `fmt=="jpeg"`, `width<=0`, `height<=0`, `quality<=0`,
          `crop is None`, and `not enhance` returns `raw_jpeg` untouched with
          zero decode/re-encode overhead.
        - `fmt=="jpeg"`: encodes baseline 4:2:0 JPEG (`subsampling=2, optimize=False, progressive=False`).
        - `fmt=="rgb565"`: outputs little-endian 16-bit RGB565 (`<u2`) bytes.
        """
        fmt_norm = (fmt or "jpeg").strip().lower()
        if fmt_norm == "jpg":
            fmt_norm = "jpeg"
        if fmt_norm not in ("jpeg", "rgb565"):
            raise ValueError(f"Unsupported camera format: {fmt!r}")

        w_req = clamp_dimension(width) if int(width) > 0 else 0
        h_req = clamp_dimension(height) if int(height) > 0 else 0
        q_raw = int(quality)
        crop_norm = (
            (int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3]))
            if crop is not None
            else None
        )
        enh_flag = bool(enhance)

        if (
            fmt_norm == "jpeg"
            and w_req == 0
            and h_req == 0
            and q_raw <= 0
            and crop_norm is None
            and not enh_flag
        ):
            w0, h0 = parse_jpeg_dimensions(raw_jpeg)
            return (raw_jpeg, w0, h0)

        q_eff = clamp_quality(q_raw) if (fmt_norm == "jpeg" and q_raw > 0) else (0 if fmt_norm == "rgb565" else 75)
        cache_key = (w_req, h_req, q_eff, fmt_norm, crop_norm, enh_flag)

        if frame_seq is not None:
            with self._cond:
                if frame_seq == self._transcode_cache_seq:
                    cached = self._transcode_cache.get(cache_key)
                    if cached is not None:
                        return cached

        rgb_arr = decode_and_process_rgb(
            raw_jpeg,
            width=w_req,
            height=h_req,
            crop=crop_norm,
            enhance=enh_flag,
        )
        out_h, out_w = int(rgb_arr.shape[0]), int(rgb_arr.shape[1])
        out_bytes = encode_rgb_array(rgb_arr, quality=q_eff, fmt=fmt_norm)

        result = (out_bytes, out_w, out_h)
        if frame_seq is not None:
            with self._cond:
                if frame_seq == self._transcode_cache_seq:
                    self._transcode_cache[cache_key] = result
        return result

    def render_frame(
        self,
        raw_jpeg: bytes,
        *,
        width: int = 0,
        height: int = 0,
        quality: int = 75,
        fmt: str = "jpeg",
        crop: Optional[Tuple[int, int, int, int]] = None,
        enhance: bool = False,
    ) -> bytes:
        data, _, _ = self.render_frame_with_dims(
            raw_jpeg,
            width=width,
            height=height,
            quality=quality,
            fmt=fmt,
            crop=crop,
            enhance=enhance,
        )
        return data

    def get_status(self) -> Dict[str, Any]:
        now = time.monotonic()
        with self._cond:
            host = self._resolve_host_locked()
            port = self._port
            latest = self._latest_frame
            source_fps = 0.0
            if len(self._frame_times) >= 2:
                span = self._frame_times[-1] - self._frame_times[0]
                if span > 0:
                    source_fps = round((len(self._frame_times) - 1) / span, 2)
            avg_bytes = (
                round(sum(self._frame_sizes) / len(self._frame_sizes), 1)
                if self._frame_sizes
                else 0.0
            )
            last_age = round(max(0.0, now - latest.timestamp), 3) if latest is not None else None
            cooldown_rem = (
                round(max(0.0, self._cooldown_until_mono - now), 2)
                if self._cooldown_until_mono > now
                else 0.0
            )
            return {
                "connected": self._connected,
                "streaming": self._streaming,
                "host": host,
                "port": port,
                "viewers": self._viewers,
                "keep_alive": self._keep_alive,
                "cooldown_remaining_sec": cooldown_rem,
                "frames_rx": self._frames_rx,
                "source_fps": source_fps,
                "avg_frame_bytes": avg_bytes,
                "width": latest.width if latest is not None else 0,
                "height": latest.height if latest is not None else 0,
                "last_error": self._last_error,
                "last_frame_age_sec": last_age,
            }


__all__ = [
    "CAMERA_PATCH_FLAG_KEYFRAME",
    "CAMERA_PATCH_FLAG_RGB565",
    "CAMERA_PATCH_HEADER_SIZE",
    "CAMERA_PATCH_HEADER_STRUCT",
    "CAMERA_PATCH_MAGIC",
    "CAMERA_PATCH_VERSION",
    "CameraFrame",
    "DEFAULT_ROI_RECT",
    "Z1CameraManager",
    "apply_antiglare",
    "clamp_dimension",
    "clamp_quality",
    "clamp_rect",
    "compute_delta_bbox",
    "decode_and_process_rgb",
    "encode_rgb_array",
    "generate_demo_jpeg",
    "is_valid_jpeg",
    "pack_camera_patch_header",
    "parse_jpeg_dimensions",
    "parse_rect",
    "unpack_camera_patch_header",
]
