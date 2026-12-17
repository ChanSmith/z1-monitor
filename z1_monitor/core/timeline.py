from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .models import (
    NextToolChange,
    SegmentProgress,
    TimelineEvaluation,
    collapse_segments_to_tool_stages,
)

_WORD_RE = re.compile(r"([A-Z])([+-]?(?:\d+\.?\d*|\.\d+))")
_PAREN_COMMENT_RE = re.compile(r"\(([^)]*)\)")
_SEMI_PROGRAM_RE = re.compile(r"^;\s*(?:Program|Project|Title)\s*:\s*(.+)$", re.IGNORECASE)
_PAREN_PROGRAM_RE = re.compile(r"^\s*(?:Program|Project|Title)\s*:\s*(.+)$", re.IGNORECASE)
_SEMI_TOOL_COMMENT_RE = re.compile(r"^;\s*T(\d+)\s*[-:]\s*(.+)$", re.IGNORECASE)
_SEMI_OP_COMMENT_RE = re.compile(r"^;\s*Operation\s*:\s*(.+)$", re.IGNORECASE)
_SEMI_TOOL_REQ_RE = re.compile(r"Tool\s+Req\s*:\s*T(\d+)\s*:\s*(.+)$", re.IGNORECASE)
_SEMI_STOCK_DIA_RE = re.compile(
    r"(?:Blank|Stock)[^0-9\n]*(?:D|Dia|Diameter)\s*[=:]?\s*([0-9]+(?:\.[0-9]+)?)",
    re.IGNORECASE,
)
_PAREN_OP_RE = re.compile(r"^\s*Operation\s*:\s*(.+)$", re.IGNORECASE)
_PAREN_TOOL_RE = re.compile(r"^\s*Tool\s*:\s*T(\d+)\s*[-:]\s*(.+)$", re.IGNORECASE)
_LEADING_T_BADGE_RE = re.compile(r"^(?:\[\s*T\d+\s*\]\s*)+", re.IGNORECASE)
_GCODE_EXT_RE = re.compile(r"\.(?:nc|gcode|ngc|tap|cnc)$", re.IGNORECASE)

DEFAULT_RAPID_FEED_MM_MIN = 2500.0
DEFAULT_CUT_FEED_MM_MIN = 500.0
BYTE_OFFSET_STRIDE = 64


def clean_job_title(raw_title: Optional[str], fallback_filename: str = "") -> str:
    """
    Produce a clean human-facing job/project title with `.nc`/`.gcode`/`.ngc`/`.tap`
    extensions stripped so file extensions never leak into UI/e-ink headers.
    """
    candidate = str(raw_title or "").strip()
    if not candidate and fallback_filename:
        candidate = Path(str(fallback_filename).replace("\\", "/")).name.strip()
    while candidate and _GCODE_EXT_RE.search(candidate):
        candidate = _GCODE_EXT_RE.sub("", candidate).strip()
    if not candidate and fallback_filename:
        base = os.path.basename(str(fallback_filename).replace("\\", "/"))
        candidate = os.path.splitext(base)[0].strip()
    return candidate or "Untitled Job"


def _clean_op_name(name: Optional[str], strip_tool_badge: bool = True, fallback: str = "Machining") -> str:
    s = str(name or "").strip()
    if strip_tool_badge and s:
        s = _LEADING_T_BADGE_RE.sub("", s).strip()
    return s or fallback


WIRELESS_PROBE_TOOL_NAME = "Wireless Probe"


@dataclass
class TimelineSegment:
    index: int
    name: str
    tool_number: Optional[int]
    tool_name: str
    start_line: int
    end_line: int
    tool_change_line: Optional[int]
    base_duration_sec: float
    start_cum_sec: float
    end_cum_sec: float
    requires_tool_change: bool


@dataclass
class JobTimeline:
    filename: str
    total_lines: int
    t_cum: np.ndarray  # float32 array of shape (total_lines + 1,), 1-based line indexing
    segments: List[TimelineSegment]
    tools: Dict[int, str] = field(default_factory=dict)
    job_title: str = ""
    max_feedrate: float = DEFAULT_RAPID_FEED_MM_MIN
    header_time_sec: Optional[float] = None
    raw_kinematic_sec: float = 0.0
    header_ratio: Optional[float] = None
    calibration_ratio: float = 1.0
    stock_diameter_mm: float = 40.0
    thumbnail_png_b64: Optional[str] = None
    m6_lines: List[Tuple[int, int]] = field(default_factory=list)  # [(line_no, tool_num)]
    raw_size_bytes: int = 0
    byte_cum_sampled: Optional[np.ndarray] = None
    byte_sample_stride: int = BYTE_OFFSET_STRIDE

    def __post_init__(self) -> None:
        self.job_title = clean_job_title(self.job_title, fallback_filename=self.filename)

    @property
    def base_total_sec(self) -> float:
        return float(self.t_cum[-1]) if len(self.t_cum) > 0 else 0.0

    @property
    def has_thumbnail(self) -> bool:
        return bool(self.thumbnail_png_b64)

    @property
    def thumbnail_data_url(self) -> Optional[str]:
        if not self.thumbnail_png_b64:
            return None
        return f"data:image/png;base64,{self.thumbnail_png_b64}"

    def expected_byte_offset(self, line_no: int) -> Optional[float]:
        """Interpolate cumulative raw byte offset at 1-based `line_no` (`0..total_lines`)."""
        if (
            self.raw_size_bytes <= 0
            or self.total_lines <= 0
            or self.byte_cum_sampled is None
            or len(self.byte_cum_sampled) == 0
        ):
            return None
        ln = max(0, min(self.total_lines, int(line_no or 0)))
        if ln <= 0:
            return 0.0
        if ln >= self.total_lines:
            return float(self.raw_size_bytes)
        stride = max(1, int(self.byte_sample_stride or BYTE_OFFSET_STRIDE))
        b_idx = ln // stride
        if b_idx + 1 >= len(self.byte_cum_sampled):
            return float(self.byte_cum_sampled[-1])
        b_start_line = b_idx * stride
        b_end_line = min(self.total_lines, (b_idx + 1) * stride)
        b0 = float(self.byte_cum_sampled[b_idx])
        b1 = float(self.byte_cum_sampled[b_idx + 1])
        span = max(1, b_end_line - b_start_line)
        return b0 + ((ln - b_start_line) / float(span)) * (b1 - b0)

    def expected_file_pct(self, played_line: int) -> Optional[float]:
        """Return expected Smoothieware/Makera byte-based `file_pct` (`0..100`) at `played_line`."""
        if self.total_lines <= 0:
            return None
        ln = max(0, min(self.total_lines, int(played_line or 0)))
        byte_off = self.expected_byte_offset(ln)
        if byte_off is not None and self.raw_size_bytes > 0:
            return max(0.0, min(100.0, (byte_off / float(self.raw_size_bytes)) * 100.0))
        return max(0.0, min(100.0, (float(ln) / float(self.total_lines)) * 100.0))

    def expected_file_pct_window(
        self,
        played_line: int,
        lookback_lines: int = 8,
        lookahead_lines: int = 40,
    ) -> Optional[Tuple[float, float]]:
        """
        Return `(min_pct, max_pct)` expected for `played_line` accounting for planner queue
        lookahead (`[played_line - lookback_lines, played_line + lookahead_lines]`).
        """
        if self.total_lines <= 0:
            return None
        ln = max(0, min(self.total_lines, int(played_line or 0)))
        lo_ln = max(0, ln - max(0, int(lookback_lines)))
        hi_ln = min(self.total_lines, ln + max(0, int(lookahead_lines)))
        p_lo = self.expected_file_pct(lo_ln)
        p_hi = self.expected_file_pct(hi_ln)
        if p_lo is None or p_hi is None:
            return None
        return (min(p_lo, p_hi), max(p_lo, p_hi))

    def expected_tool_at_line(
        self,
        played_line: int,
        boundary_guard_lines: int = 25,
    ) -> Optional[int]:
        """
        Return expected active `tool_number` at 1-based `played_line` when safely away from
        initial setup and all tool-change boundaries; returns `None` if ambiguous or near swap.
        """
        if not self.tools or self.total_lines <= 0:
            return None
        ln = int(played_line or 0)
        if ln <= 0 or ln > self.total_lines:
            return None
        guard = max(1, int(boundary_guard_lines))

        boundaries: List[int] = [tc_ln for tc_ln, _ in self.m6_lines]
        for seg in self.segments:
            if seg.tool_change_line is not None:
                boundaries.append(seg.tool_change_line)
            if seg.requires_tool_change:
                boundaries.append(seg.start_line)

        if self.m6_lines:
            first_tc = min(tc_ln for tc_ln, _ in self.m6_lines)
            if ln <= first_tc + guard:
                return None
        elif ln <= guard:
            return None

        for b_ln in boundaries:
            if abs(ln - b_ln) <= guard:
                return None

        for seg in self.segments:
            if seg.start_line <= ln <= seg.end_line:
                return seg.tool_number
        return None

    def evaluate_progress_model(
        self,
        played_line: int = 0,
        pct: float = 0.0,
        elapsed_s: float = 0.0,
        feed_override_pct: float = 100.0,
        state: str = "Idle",
        active_tool: Optional[int] = None,
        target_tool: Optional[int] = None,
    ) -> TimelineEvaluation:
        """
        Evaluate real-time operation progress and exact next-tool-change countdown,
        rescaling all remaining times by `100.0 / max(feed_override_pct, 10.0)`.
        """
        _ = elapsed_s
        n_lines = self.total_lines
        base_total = self.base_total_sec
        scale = 100.0 / max(float(feed_override_pct if feed_override_pct else 100.0), 10.0)
        state_norm = (state or "Idle").strip()
        state_low = state_norm.lower()

        # Resolve effective 1-based G-code line index
        eff_line = int(played_line or 0)
        if eff_line <= 0 and pct > 0.0 and n_lines > 0:
            eff_line = int(round((min(100.0, max(0.0, float(pct))) / 100.0) * n_lines))
        eff_line = max(0, min(n_lines, eff_line))

        is_idle_unstarted = (
            eff_line <= 0
            and float(pct or 0.0) <= 0.0
            and state_low in ("idle", "sleep", "disconnected", "")
        )
        is_completed = (
            not is_idle_unstarted
            and n_lines > 0
            and (eff_line >= n_lines or float(pct or 0.0) >= 100.0)
            and state_low in ("idle", "completed", "done")
        )

        if is_completed:
            eff_line = n_lines
            t_done_base = base_total
        elif is_idle_unstarted:
            t_done_base = 0.0
        else:
            t_done_base = float(self.t_cum[eff_line]) if len(self.t_cum) > eff_line else 0.0

        total_remaining_base = max(0.0, base_total - t_done_base)
        total_remaining_sec = total_remaining_base * scale
        scaled_total_sec = base_total * scale

        if is_completed:
            overall_pct = 100.0
        elif is_idle_unstarted:
            overall_pct = 0.0
        elif base_total > 1e-6:
            overall_pct = max(0.0, min(100.0, (t_done_base / base_total) * 100.0))
        else:
            overall_pct = max(0.0, min(100.0, float(pct or 0.0)))

        # Locate active segment
        cur_seg_idx = 0
        if self.segments:
            if is_completed:
                cur_seg_idx = len(self.segments) - 1
            elif eff_line > 0:
                for idx, seg in enumerate(self.segments):
                    if seg.start_line <= eff_line <= seg.end_line:
                        cur_seg_idx = idx
                        break
                    if eff_line > seg.end_line:
                        cur_seg_idx = idx

        # Build per-segment live statuses
        seg_models: List[SegmentProgress] = []
        current_op_name = ""
        current_op_remaining_sec = 0.0
        current_op_pct = 0.0

        for idx, seg in enumerate(self.segments):
            seg_base = max(0.0, seg.base_duration_sec)
            seg_scaled_dur = seg_base * scale

            if is_idle_unstarted:
                seg_status = "upcoming"
                seg_pct = 0.0
                seg_rem = seg_scaled_dur
            elif is_completed or idx < cur_seg_idx:
                seg_status = "completed"
                seg_pct = 100.0
                seg_rem = 0.0
            elif idx > cur_seg_idx:
                seg_status = "upcoming"
                seg_pct = 0.0
                seg_rem = seg_scaled_dur
            else:
                seg_status = "waiting_tool" if state_low == "tool" else "active"
                done_in_seg = max(0.0, min(seg_base, t_done_base - seg.start_cum_sec))
                rem_in_seg = max(0.0, seg.end_cum_sec - max(t_done_base, seg.start_cum_sec))
                seg_rem = rem_in_seg * scale
                if seg_base > 1e-6:
                    seg_pct = max(0.0, min(100.0, (done_in_seg / seg_base) * 100.0))
                else:
                    span_lines = max(1, seg.end_line - seg.start_line + 1)
                    seg_pct = max(0.0, min(100.0, ((eff_line - seg.start_line) / span_lines) * 100.0))
                current_op_name = seg.name
                current_op_remaining_sec = seg_rem
                current_op_pct = seg_pct

            seg_models.append(
                SegmentProgress(
                    index=seg.index,
                    name=seg.name,
                    tool_number=seg.tool_number,
                    tool_name=seg.tool_name,
                    start_line=seg.start_line,
                    end_line=seg.end_line,
                    tool_change_line=seg.tool_change_line,
                    requires_tool_change=seg.requires_tool_change,
                    start_cum_sec=round(seg.start_cum_sec, 2),
                    end_cum_sec=round(seg.end_cum_sec, 2),
                    scaled_start_cum_sec=round(seg.start_cum_sec * scale, 2),
                    scaled_end_cum_sec=round(seg.end_cum_sec * scale, 2),
                    base_duration_sec=round(seg_base, 2),
                    scaled_duration_sec=round(seg_scaled_dur, 2),
                    scaled_remaining_sec=round(seg_rem, 2),
                    progress_pct=round(seg_pct, 1),
                    status=seg_status,
                )
            )

        if self.segments and is_idle_unstarted:
            current_op_name = self.segments[0].name
            current_op_remaining_sec = self.segments[0].base_duration_sec * scale
            current_op_pct = 0.0
        elif self.segments and is_completed:
            current_op_name = self.segments[-1].name
            current_op_remaining_sec = 0.0
            current_op_pct = 100.0

        # Compute next_tool_change
        upcoming_tc_segments = [
            seg
            for seg in self.segments
            if seg.requires_tool_change and (seg.tool_change_line or seg.start_line) > eff_line
        ]

        if state_low == "tool":
            cur_seg = self.segments[cur_seg_idx] if self.segments else None
            t_num = (
                int(target_tool)
                if (target_tool is not None and int(target_tool) >= 0)
                else (cur_seg.tool_number if cur_seg is not None else None)
            )
            if t_num == 0:
                t_name = self.tools.get(0, "") or WIRELESS_PROBE_TOOL_NAME
                op_name = "Auto Z-Probe"
                at_line = eff_line if eff_line > 0 else None
                later_changes = list(upcoming_tc_segments)
            else:
                t_name = (
                    self.tools.get(t_num, "")
                    if t_num is not None
                    else ""
                )
                if not t_name and cur_seg is not None and (t_num is None or cur_seg.tool_number == t_num):
                    t_name = cur_seg.tool_name
                op_name = cur_seg.name if cur_seg is not None else None
                at_line = eff_line or (cur_seg.tool_change_line if cur_seg is not None else None)
                later_changes = [
                    seg
                    for seg in upcoming_tc_segments
                    if cur_seg is None or seg.index > cur_seg.index
                ]
            next_tool_change = NextToolChange(
                has_upcoming=True,
                waiting_now=True,
                eta_sec=0.0,
                at_line=at_line,
                next_tool_number=t_num,
                next_tool_name=t_name or (f"Tool T{t_num}" if t_num is not None else "Manual Tool"),
                next_op_name=op_name,
                remaining_tool_changes=1 + len(later_changes),
            )
        elif not is_completed and upcoming_tc_segments:
            tc_seg = upcoming_tc_segments[0]
            tc_line = min(n_lines, max(0, tc_seg.tool_change_line or tc_seg.start_line))
            t_tc_base = float(self.t_cum[tc_line]) if len(self.t_cum) > tc_line else tc_seg.start_cum_sec
            eta_sec = max(0.0, t_tc_base - t_done_base) * scale
            next_tool_change = NextToolChange(
                has_upcoming=True,
                waiting_now=False,
                eta_sec=round(eta_sec, 2),
                at_line=tc_line,
                next_tool_number=tc_seg.tool_number,
                next_tool_name=tc_seg.tool_name,
                next_op_name=tc_seg.name,
                remaining_tool_changes=len(upcoming_tc_segments),
            )
        else:
            next_tool_change = NextToolChange()

        # Resolve active_tool_name from current segment / machine active tool
        cur_seg_obj = self.segments[cur_seg_idx] if (self.segments and 0 <= cur_seg_idx < len(self.segments)) else None
        resolved_active_tool_name = ""
        if active_tool is not None and int(active_tool) == 0:
            resolved_active_tool_name = self.tools.get(0, "") or WIRELESS_PROBE_TOOL_NAME
        elif active_tool is not None and int(active_tool) > 0 and int(active_tool) in self.tools:
            resolved_active_tool_name = self.tools[int(active_tool)]
        elif cur_seg_obj is not None and cur_seg_obj.tool_name:
            resolved_active_tool_name = cur_seg_obj.tool_name
        elif active_tool is not None and int(active_tool) > 0:
            resolved_active_tool_name = f"Tool T{int(active_tool)}"

        ordered_tools = collapse_segments_to_tool_stages(seg_models, tool_names=self.tools)

        return TimelineEvaluation(
            played_line=eff_line,
            base_total_sec=round(base_total, 2),
            scaled_total_sec=round(scaled_total_sec, 2),
            total_remaining_sec=round(total_remaining_sec, 2),
            overall_progress_pct=round(overall_pct, 2),
            current_segment_index=cur_seg_idx,
            current_op_name=current_op_name,
            current_op_remaining_sec=round(current_op_remaining_sec, 2),
            current_op_pct=round(current_op_pct, 1),
            active_tool_name=resolved_active_tool_name,
            feed_scale=round(scale, 4),
            next_tool_change=next_tool_change,
            segments=seg_models,
            tools=ordered_tools,
        )

    def evaluate_progress(
        self,
        played_line: int = 0,
        pct: float = 0.0,
        elapsed_s: float = 0.0,
        feed_override_pct: float = 100.0,
        state: str = "Idle",
        active_tool: Optional[int] = None,
        target_tool: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self.evaluate_progress_model(
            played_line=played_line,
            pct=pct,
            elapsed_s=elapsed_s,
            feed_override_pct=feed_override_pct,
            state=state,
            active_tool=active_tool,
            target_tool=target_tool,
        ).to_dict()


def _clean_tool_label(name: str, tool_num: Optional[int] = None) -> str:
    s = (name or "").strip()
    # Strip trailing metadata brackets like `[flat, D=3.175mm]` if overly verbose
    if "[" in s and s.endswith("]"):
        s = s[: s.rfind("[")].strip()
    if s:
        return s
    return f"Tool T{tool_num}" if tool_num is not None else "Unknown Tool"


def _parse_mkr_kv(parts: List[str]) -> Dict[str, str]:
    kv: Dict[str, str] = {}
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            kv[k.strip()] = v.strip()
    return kv


def _compute_arc_distance_3d(
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    cw: bool,
    i_off: Optional[float],
    j_off: Optional[float],
    r_val: Optional[float],
) -> float:
    chord_xy = math.hypot(x1 - x0, y1 - y0)
    dz = z1 - z0
    if i_off is not None or j_off is not None:
        cx = x0 + (i_off or 0.0)
        cy = y0 + (j_off or 0.0)
        radius = 0.5 * (math.hypot(x0 - cx, y0 - cy) + math.hypot(x1 - cx, y1 - cy))
        if radius > 1e-6:
            if chord_xy < 1e-6:
                arc_xy = 2.0 * math.pi * radius
            else:
                a0 = math.atan2(y0 - cy, x0 - cx)
                a1 = math.atan2(y1 - cy, x1 - cx)
                da = (a0 - a1) if cw else (a1 - a0)
                while da <= 0.0:
                    da += 2.0 * math.pi
                arc_xy = radius * da
            return math.hypot(arc_xy, dz)
    elif r_val is not None and abs(r_val) > 1e-6 and chord_xy > 1e-6:
        radius = abs(r_val)
        sin_half = min(1.0, 0.5 * chord_xy / radius)
        ang = 2.0 * math.asin(sin_half)
        if r_val < 0:
            ang = 2.0 * math.pi - ang
        return math.hypot(radius * ang, dz)
    return math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + dz * dz)


def parse_nc_timeline(content: str | bytes, filename: str = "job.nc") -> JobTimeline:
    """
    Fast single-pass streaming parser for Makera Studio & CoinCAM `.nc` files.
    Extracts `;@MKR|` metadata, project title, operations, tools, tool swaps, embedded PNG
    thumbnail, and builds a float32 cumulative kinematic duration table `t_cum` of length `N_lines + 1`.
    """
    raw_bytes_in: Optional[bytes] = None
    if isinstance(content, (bytes, bytearray, memoryview)):
        raw_bytes_in = bytes(content)
        text = raw_bytes_in.decode("utf-8", errors="replace")
    else:
        text = str(content or "")

    raw_lines = text.splitlines(keepends=True)
    n_lines = len(raw_lines)
    dt_arr = np.zeros(n_lines + 1, dtype=np.float64)
    sampled_len = ((n_lines + BYTE_OFFSET_STRIDE - 1) // BYTE_OFFSET_STRIDE) + 1 if n_lines > 0 else 1
    byte_cum_sampled = np.zeros(sampled_len, dtype=np.int64)
    cum_bytes = 0
    byte_lines_exact: Optional[List[bytes]] = None
    if raw_bytes_in is not None:
        cand_blines = raw_bytes_in.splitlines(keepends=True)
        if len(cand_blines) == n_lines:
            byte_lines_exact = cand_blines

    tools: Dict[int, str] = {}
    mkr_toolpaths: Dict[int, Tuple[Optional[int], str]] = {}
    extracted_title: str = ""
    max_feedrate = DEFAULT_RAPID_FEED_MM_MIN
    header_time_sec: Optional[float] = None
    stock_diameter_mm: float = 40.0

    in_thumbnail = False
    thumb_chunks: List[str] = []

    # Modal kinematic machine state
    unit_scale = 1.0  # mm
    abs_mode = True
    modal_motion: Optional[int] = None  # 0, 1, 2, 3
    cur_feed = DEFAULT_CUT_FEED_MM_MIN
    cur_x = 0.0
    cur_y = 0.0
    cur_z = 5.0
    pos_known_xy = False
    pos_known_z = False

    # Segment builder tracking
    has_explicit_op_markers = False
    raw_segments: List[Dict[str, object]] = []
    current_seg: Optional[Dict[str, object]] = None
    pending_tool_comment: Optional[Tuple[int, str]] = None
    pending_op_comment: Optional[str] = None
    active_tool: Optional[int] = None
    m6_lines: List[Tuple[int, int]] = []

    def start_new_segment(
        line_no: int,
        name: str,
        tool_num: Optional[int] = None,
        tool_name: Optional[str] = None,
        explicit_swap_line: Optional[int] = None,
    ) -> Dict[str, object]:
        nonlocal current_seg
        if current_seg is not None:
            current_seg["end_line"] = max(int(current_seg["start_line"]), line_no - 1)
        resolved_tname = tool_name or (tools.get(tool_num, "") if tool_num is not None else "")
        cleaned_name = _clean_op_name(name, strip_tool_badge=(tool_num is not None), fallback="Machining")
        seg: Dict[str, object] = {
            "name": cleaned_name,
            "tool_number": tool_num,
            "tool_name": resolved_tname,
            "start_line": line_no,
            "end_line": n_lines,
            "tool_change_line": explicit_swap_line,
            "has_swap": explicit_swap_line is not None,
            "motion_lines": 0,
        }
        raw_segments.append(seg)
        current_seg = seg
        return seg

    for line_idx, raw in enumerate(raw_lines):
        line_no = line_idx + 1
        if byte_lines_exact is not None:
            cum_bytes += len(byte_lines_exact[line_idx])
        else:
            cum_bytes += len(raw) if raw.isascii() else len(raw.encode("utf-8"))
        if (line_no % BYTE_OFFSET_STRIDE) == 0:
            byte_cum_sampled[line_no // BYTE_OFFSET_STRIDE] = cum_bytes
        stripped = raw.strip()
        if not stripped:
            continue

        if in_thumbnail:
            if "thumbnail_image_end" in stripped:
                in_thumbnail = False
            elif stripped.startswith(";"):
                b64_part = stripped[1:].strip()
                if b64_part:
                    thumb_chunks.append(b64_part)
            continue

        if stripped.startswith(";"):
            if "thumbnail_image_begin" in stripped:
                in_thumbnail = True
                continue

            if stripped.startswith(";@MKR|"):
                parts = stripped[6:].split("|")
                tag = parts[0].strip().upper()
                kv = _parse_mkr_kv(parts[1:])
                if tag in ("JOB", "PROJECT", "PROGRAM") and not extracted_title:
                    for tk in ("title", "name", "project"):
                        if kv.get(tk):
                            extracted_title = kv[tk].strip()
                            break
                elif tag == "MAXFEEDRATE" and "value" in kv:
                    try:
                        v = float(kv["value"])
                        if v > 10.0:
                            max_feedrate = v
                    except ValueError:
                        pass
                elif tag == "TIME" and "seconds" in kv:
                    try:
                        v = float(kv["seconds"])
                        if v > 0.0:
                            header_time_sec = v
                    except ValueError:
                        pass
                elif tag == "STOCK":
                    for sk in ("diameter", "length", "width"):
                        if sk in kv:
                            try:
                                sv = float(kv[sk])
                                if sv > 1.0:
                                    stock_diameter_mm = sv
                                    break
                            except ValueError:
                                pass
                elif tag == "TOOL":
                    try:
                        t_num = int(kv.get("number", ""))
                        t_name = _clean_tool_label(kv.get("name", ""), t_num)
                        tools[t_num] = t_name
                    except ValueError:
                        pass
                elif tag == "TOOLPATH":
                    try:
                        tp_num = int(kv.get("number", ""))
                        tp_tool = int(kv["tool_number"]) if "tool_number" in kv and kv["tool_number"] else None
                        tp_name = _clean_op_name(
                            kv.get("name", f"Operation {tp_num}"),
                            strip_tool_badge=(tp_tool is not None),
                            fallback=f"Operation {tp_num}",
                        )
                        mkr_toolpaths[tp_num] = (tp_tool, tp_name)
                    except ValueError:
                        pass
                elif tag == "TOOLPATH_START":
                    has_explicit_op_markers = True
                    tp_num = 0
                    try:
                        tp_num = int(kv.get("toolpath_number", "0"))
                    except ValueError:
                        tp_num = len(raw_segments) + 1
                    tp_meta = mkr_toolpaths.get(tp_num)
                    t_num = tp_meta[0] if tp_meta else (active_tool)
                    op_name = tp_meta[1] if tp_meta else (pending_op_comment or f"Toolpath {tp_num}")
                    start_new_segment(line_no, op_name, tool_num=t_num)
                    pending_op_comment = None
                continue

            if not extracted_title:
                m_prog = _SEMI_PROGRAM_RE.match(stripped)
                if m_prog:
                    cand = m_prog.group(1).strip()
                    if cand:
                        extracted_title = cand
                    continue

            m_tc = _SEMI_TOOL_COMMENT_RE.match(stripped)
            if m_tc:
                t_num = int(m_tc.group(1))
                t_lbl = _clean_tool_label(m_tc.group(2), t_num)
                tools.setdefault(t_num, t_lbl)
                pending_tool_comment = (t_num, t_lbl)
                if current_seg is not None and current_seg["tool_number"] is None:
                    current_seg["tool_number"] = t_num
                    current_seg["tool_name"] = tools.get(t_num, t_lbl)
                    current_seg["name"] = _clean_op_name(str(current_seg["name"]), strip_tool_badge=True)
                continue

            m_tr = _SEMI_TOOL_REQ_RE.search(stripped)
            if m_tr:
                t_num = int(m_tr.group(1))
                t_lbl = _clean_tool_label(m_tr.group(2), t_num)
                tools.setdefault(t_num, t_lbl)
                continue

            m_sd = _SEMI_STOCK_DIA_RE.search(stripped)
            if m_sd:
                try:
                    sv = float(m_sd.group(1))
                    if sv > 1.0:
                        stock_diameter_mm = sv
                except ValueError:
                    pass

            m_op = _SEMI_OP_COMMENT_RE.match(stripped)
            if m_op:
                op_lbl = m_op.group(1).strip()
                if current_seg is not None and int(current_seg["motion_lines"]) == 0:
                    # Refine active segment title if TOOLPATH_START just opened it (never prepend [T#])
                    current_seg["name"] = _clean_op_name(
                        op_lbl,
                        strip_tool_badge=True,
                        fallback=str(current_seg["name"] or "Machining"),
                    )
                else:
                    has_explicit_op_markers = True
                    t_num_hint = pending_tool_comment[0] if pending_tool_comment else active_tool
                    start_new_segment(line_no, _clean_op_name(op_lbl, strip_tool_badge=True), tool_num=t_num_hint)
                continue

            continue

        # Fast path for standard space-delimited G0/G1 motion lines (99%+ of 3D relief G-code)
        if "(" not in stripped and ";" not in stripped and "M" not in stripped and "T" not in stripped and "G4" not in stripped and "G2" not in stripped and "G3" not in stripped and "G9" not in stripped:
            fast_ok = True
            fx: Optional[float] = None
            fy: Optional[float] = None
            fz: Optional[float] = None
            ff: Optional[float] = None
            fg: Optional[int] = None
            for tok in stripped.split():
                c0 = tok[0]
                if c0 in ("X", "x"):
                    try:
                        fx = float(tok[1:])
                    except ValueError:
                        fast_ok = False
                        break
                elif c0 in ("Y", "y"):
                    try:
                        fy = float(tok[1:])
                    except ValueError:
                        fast_ok = False
                        break
                elif c0 in ("Z", "z"):
                    try:
                        fz = float(tok[1:])
                    except ValueError:
                        fast_ok = False
                        break
                elif c0 in ("F", "f"):
                    try:
                        ff = float(tok[1:])
                    except ValueError:
                        fast_ok = False
                        break
                elif tok in ("G1", "G01", "g1", "g01"):
                    fg = 1
                elif tok in ("G0", "G00", "g0", "g00"):
                    fg = 0
                else:
                    fast_ok = False
                    break

            if fast_ok and (fx is not None or fy is not None or fz is not None or ff is not None or fg is not None):
                if ff is not None and ff > 0.0:
                    cur_feed = ff * unit_scale
                if fg is not None:
                    modal_motion = fg
                eff_m = fg if fg is not None else modal_motion
                if eff_m in (0, 1) and (fx is not None or fy is not None or fz is not None):
                    nx = (fx * unit_scale if abs_mode else cur_x + fx * unit_scale) if fx is not None else cur_x
                    ny = (fy * unit_scale if abs_mode else cur_y + fy * unit_scale) if fy is not None else cur_y
                    nz = (fz * unit_scale if abs_mode else cur_z + fz * unit_scale) if fz is not None else cur_z
                    if not pos_known_xy and (fx is not None or fy is not None) and eff_m == 0:
                        dist = math.hypot(nx if fx is not None else 0.0, ny if fy is not None else 0.0)
                    else:
                        dx = (nx - cur_x) if (pos_known_xy or fx is None) else 0.0
                        dy = (ny - cur_y) if (pos_known_xy or fy is None) else 0.0
                        dz = (nz - cur_z) if (pos_known_z or fz is None) else 0.0
                        dist = math.sqrt(dx * dx + dy * dy + dz * dz)
                    if fx is not None or fy is not None:
                        pos_known_xy = True
                    if fz is not None:
                        pos_known_z = True
                    cur_x, cur_y, cur_z = nx, ny, nz
                    feed_mm_min = max_feedrate if eff_m == 0 else max(1.0, cur_feed)
                    if dist > 1e-9:
                        dt_arr[line_no] = (dist / max(1.0, feed_mm_min)) * 60.0
                    if current_seg is None:
                        t_lbl = tools.get(active_tool, f"Tool T{active_tool}") if active_tool is not None else "Default Tool"
                        start_new_segment(line_no, "Machining", tool_num=active_tool, tool_name=t_lbl)
                    current_seg["motion_lines"] = int(current_seg["motion_lines"]) + 1
                continue

        # Handle parenthesized comments if present on line
        code_part = stripped
        if "(" in code_part:
            for pm in _PAREN_COMMENT_RE.finditer(code_part):
                p_txt = pm.group(1).strip()
                if not p_txt:
                    continue
                if not extracted_title:
                    m_pprog = _PAREN_PROGRAM_RE.match(p_txt)
                    if m_pprog:
                        cand = m_pprog.group(1).strip()
                        if cand:
                            extracted_title = cand
                        continue
                m_tr = _SEMI_TOOL_REQ_RE.search(p_txt)
                if m_tr:
                    t_num = int(m_tr.group(1))
                    tools.setdefault(t_num, _clean_tool_label(m_tr.group(2), t_num))
                    continue
                m_pt = _PAREN_TOOL_RE.match(p_txt)
                if m_pt:
                    t_num = int(m_pt.group(1))
                    t_lbl = _clean_tool_label(m_pt.group(2), t_num)
                    tools.setdefault(t_num, t_lbl)
                    pending_tool_comment = (t_num, t_lbl)
                    if current_seg is not None and current_seg["tool_number"] is None:
                        current_seg["tool_number"] = t_num
                        current_seg["tool_name"] = tools[t_num]
                        current_seg["name"] = _clean_op_name(str(current_seg["name"]), strip_tool_badge=True)
                    continue
                m_pop = _PAREN_OP_RE.match(p_txt)
                if m_pop:
                    has_explicit_op_markers = True
                    op_lbl = m_pop.group(1).strip()
                    start_new_segment(line_no, _clean_op_name(op_lbl, strip_tool_badge=True), tool_num=active_tool)
            code_part = _PAREN_COMMENT_RE.sub(" ", code_part)

        if ";" in code_part:
            code_part = code_part.split(";", 1)[0]

        code_upper = code_part.strip().upper()
        if not code_upper or code_upper == "%":
            continue

        words = _WORD_RE.findall(code_upper)
        if not words:
            continue

        g_codes: List[int] = []
        m_codes: List[int] = []
        t_word: Optional[int] = None
        x_val: Optional[float] = None
        y_val: Optional[float] = None
        z_val: Optional[float] = None
        i_val: Optional[float] = None
        j_val: Optional[float] = None
        r_val: Optional[float] = None
        f_val: Optional[float] = None
        p_val: Optional[float] = None
        s_val: Optional[float] = None

        for letter, num_str in words:
            val = float(num_str)
            if letter == "G":
                g_codes.append(int(round(val)))
            elif letter == "M":
                m_codes.append(int(round(val)))
            elif letter == "T":
                t_word = int(round(val))
            elif letter == "X":
                x_val = val
            elif letter == "Y":
                y_val = val
            elif letter == "Z":
                z_val = val
            elif letter == "I":
                i_val = val
            elif letter == "J":
                j_val = val
            elif letter == "R":
                r_val = val
            elif letter == "F":
                f_val = val
            elif letter == "P":
                p_val = val
            elif letter == "S":
                s_val = val

        for gc in g_codes:
            if gc == 20:
                unit_scale = 25.4
            elif gc == 21:
                unit_scale = 1.0
            elif gc == 90:
                abs_mode = True
            elif gc == 91:
                abs_mode = False

        if f_val is not None and f_val > 0.0:
            cur_feed = f_val * unit_scale

        if t_word is not None:
            active_tool = t_word

        if 6 in m_codes:
            swapped_tool = t_word if t_word is not None else (active_tool if active_tool is not None else 1)
            active_tool = swapped_tool
            m6_lines.append((line_no, swapped_tool))
            if pending_tool_comment and pending_tool_comment[0] == swapped_tool:
                tools.setdefault(swapped_tool, pending_tool_comment[1])

            if current_seg is None:
                t_lbl = tools.get(swapped_tool, f"Tool T{swapped_tool}")
                seg_title = t_lbl if not has_explicit_op_markers else "Setup / Initial Tool"
                start_new_segment(
                    line_no,
                    seg_title,
                    tool_num=swapped_tool,
                    tool_name=t_lbl,
                    explicit_swap_line=line_no,
                )
            elif not has_explicit_op_markers and int(current_seg["motion_lines"]) > 0:
                t_lbl = tools.get(swapped_tool, f"Tool T{swapped_tool}")
                start_new_segment(
                    line_no,
                    t_lbl,
                    tool_num=swapped_tool,
                    tool_name=t_lbl,
                    explicit_swap_line=line_no,
                )
            else:
                current_seg["tool_number"] = swapped_tool
                current_seg["tool_name"] = tools.get(swapped_tool, f"Tool T{swapped_tool}")
                current_seg["name"] = _clean_op_name(str(current_seg["name"]), strip_tool_badge=True)
                if current_seg["tool_change_line"] is None:
                    current_seg["tool_change_line"] = line_no
                current_seg["has_swap"] = True

        # Dwell G4
        line_dt = 0.0
        if 4 in g_codes:
            if s_val is not None and "M" not in code_upper:
                line_dt += max(0.0, s_val)
            elif p_val is not None:
                # Smoothieware/Makera: integer P >= 100 without decimal is ms, else seconds
                if p_val >= 100.0 and "." not in code_upper:
                    line_dt += p_val / 1000.0
                else:
                    line_dt += max(0.0, p_val)

        # Motion G0 / G1 / G2 / G3 / G38
        line_motion: Optional[int] = None
        is_probe_move = False
        for gc in g_codes:
            if gc in (0, 1, 2, 3):
                modal_motion = gc
                line_motion = gc
            elif gc == 38:
                is_probe_move = True
                line_motion = 1

        has_coords = (x_val is not None) or (y_val is not None) or (z_val is not None)
        eff_motion = line_motion if line_motion is not None else (modal_motion if has_coords else None)

        if eff_motion is not None and has_coords:
            nx = (x_val * unit_scale if abs_mode else cur_x + x_val * unit_scale) if x_val is not None else cur_x
            ny = (y_val * unit_scale if abs_mode else cur_y + y_val * unit_scale) if y_val is not None else cur_y
            nz = (z_val * unit_scale if abs_mode else cur_z + z_val * unit_scale) if z_val is not None else cur_z

            if not pos_known_xy and (x_val is not None or y_val is not None) and eff_motion == 0:
                # Initial entry rapid from unknown home XY: assume realistic ~25mm approach
                dx = nx - cur_x if pos_known_xy else (x_val * unit_scale if x_val is not None else 0.0)
                dy = ny - cur_y if pos_known_xy else (y_val * unit_scale if y_val is not None else 0.0)
                dist = math.hypot(dx, dy)
            elif eff_motion in (2, 3):
                dist = _compute_arc_distance_3d(
                    cur_x,
                    cur_y,
                    cur_z,
                    nx,
                    ny,
                    nz,
                    cw=(eff_motion == 2),
                    i_off=(i_val * unit_scale if i_val is not None else None),
                    j_off=(j_val * unit_scale if j_val is not None else None),
                    r_val=(r_val * unit_scale if r_val is not None else None),
                )
            else:
                dx = (nx - cur_x) if (pos_known_xy or x_val is None) else 0.0
                dy = (ny - cur_y) if (pos_known_xy or y_val is None) else 0.0
                dz = (nz - cur_z) if (pos_known_z or z_val is None) else 0.0
                dist = math.sqrt(dx * dx + dy * dy + dz * dz)

            if x_val is not None or y_val is not None:
                pos_known_xy = True
            if z_val is not None:
                pos_known_z = True
            cur_x, cur_y, cur_z = nx, ny, nz

            feed_mm_min = max_feedrate if eff_motion == 0 else max(1.0, cur_feed)
            if is_probe_move and cur_feed <= 0.0:
                feed_mm_min = 60.0
            if dist > 1e-9:
                line_dt += (dist / max(1.0, feed_mm_min)) * 60.0

            if current_seg is None:
                t_lbl = tools.get(active_tool, f"Tool T{active_tool}") if active_tool is not None else "Default Tool"
                seg_name = "Auto-Level / Probing" if is_probe_move else "Machining"
                start_new_segment(line_no, seg_name, tool_num=active_tool, tool_name=t_lbl)
            current_seg["motion_lines"] = int(current_seg["motion_lines"]) + 1
            if current_seg["tool_number"] is None and active_tool is not None:
                current_seg["tool_number"] = active_tool
                current_seg["tool_name"] = tools.get(active_tool, f"Tool T{active_tool}")
                current_seg["name"] = _clean_op_name(str(current_seg["name"]), strip_tool_badge=True)

        if line_dt > 0.0:
            dt_arr[line_no] = line_dt

    t_cum64 = np.cumsum(dt_arr)
    raw_kinematic_sec = float(t_cum64[-1]) if len(t_cum64) > 0 else 0.0

    # Store `;@MKR|TIME|seconds=...` ratio cleanly while preserving physical 3D dist/feed `t_cum`
    header_ratio: Optional[float] = None
    calibration_ratio = 1.0
    if header_time_sec is not None and raw_kinematic_sec > 1e-6:
        header_ratio = header_time_sec / raw_kinematic_sec

    t_cum = t_cum64.astype(np.float32)
    resolved_job_title = clean_job_title(extracted_title, fallback_filename=filename)

    if not raw_segments and n_lines > 0:
        t_num = next(iter(tools.keys()), None)
        t_name = tools.get(t_num, "") if t_num is not None else "Default Tool"
        raw_segments.append(
            {
                "name": resolved_job_title,
                "tool_number": t_num,
                "tool_name": t_name,
                "start_line": 1,
                "end_line": n_lines,
                "tool_change_line": None,
                "has_swap": False,
                "motion_lines": 0,
            }
        )

    # Merge any zero-motion preamble `"Setup / Initial Tool"` into the first real operation
    # if an explicit `TOOLPATH_START` immediately followed a pre-probe initial tool command without probing moves.
    if (
        len(raw_segments) >= 2
        and raw_segments[0]["name"] == "Setup / Initial Tool"
        and int(raw_segments[0]["motion_lines"]) == 0
    ):
        first_real = raw_segments[1]
        first_real["start_line"] = 1
        if first_real["tool_change_line"] is None:
            first_real["tool_change_line"] = raw_segments[0]["tool_change_line"]
        if first_real["tool_number"] is None:
            first_real["tool_number"] = raw_segments[0]["tool_number"]
            first_real["tool_name"] = raw_segments[0]["tool_name"]
        raw_segments.pop(0)

    if raw_segments:
        raw_segments[0]["start_line"] = 1
        raw_segments[-1]["end_line"] = n_lines

    segments: List[TimelineSegment] = []
    prev_tool: Optional[int] = None

    for idx, rs in enumerate(raw_segments):
        s_line = max(1, min(n_lines, int(rs["start_line"]))) if n_lines > 0 else 0
        e_line = max(s_line, min(n_lines, int(rs["end_line"]))) if n_lines > 0 else 0
        t_num = rs["tool_number"] if isinstance(rs["tool_number"], int) else None
        t_name = str(rs["tool_name"] or "")
        if not t_name and t_num is not None:
            t_name = tools.get(t_num, f"Tool T{t_num}")
        t_name = _clean_tool_label(t_name, t_num) if (t_name or t_num is not None) else "Tool"

        start_cum = float(t_cum[s_line - 1]) if s_line > 0 else 0.0
        end_cum = float(t_cum[e_line]) if e_line > 0 else 0.0
        base_dur = max(0.0, end_cum - start_cum)

        tc_line = rs["tool_change_line"] if isinstance(rs["tool_change_line"], int) else None
        has_swap = bool(rs.get("has_swap"))

        # Mid-job tool-change milestone: true whenever switching tools after a previous segment
        # or executing a tool swap after machining has already progressed (> 1.0 s into job).
        if idx == 0:
            tc_cum = float(t_cum[tc_line]) if tc_line is not None and tc_line <= n_lines else 0.0
            requires_tc = bool(has_swap and tc_cum > 1.0)
        else:
            tool_differs = (
                t_num is not None
                and prev_tool is not None
                and t_num != prev_tool
            )
            requires_tc = bool(has_swap or tool_differs)
            if requires_tc and tc_line is None:
                tc_line = s_line

        if t_num is not None:
            prev_tool = t_num

        clean_seg_name = _clean_op_name(
            str(rs["name"]),
            strip_tool_badge=(t_num is not None),
            fallback="Machining",
        )

        segments.append(
            TimelineSegment(
                index=idx,
                name=clean_seg_name,
                tool_number=t_num,
                tool_name=t_name,
                start_line=s_line,
                end_line=e_line,
                tool_change_line=tc_line,
                base_duration_sec=base_dur,
                start_cum_sec=start_cum,
                end_cum_sec=end_cum,
                requires_tool_change=requires_tc,
            )
        )

    if n_lines > 0:
        final_raw_bytes = len(raw_bytes_in) if raw_bytes_in is not None else cum_bytes
        byte_cum_sampled[-1] = final_raw_bytes
    else:
        final_raw_bytes = len(raw_bytes_in) if raw_bytes_in is not None else 0

    thumbnail_b64 = "".join(thumb_chunks) if thumb_chunks else None
    return JobTimeline(
        filename=filename,
        total_lines=n_lines,
        t_cum=t_cum,
        segments=segments,
        tools=tools,
        job_title=resolved_job_title,
        max_feedrate=max_feedrate,
        header_time_sec=header_time_sec,
        raw_kinematic_sec=raw_kinematic_sec,
        header_ratio=header_ratio,
        calibration_ratio=calibration_ratio,
        stock_diameter_mm=stock_diameter_mm,
        thumbnail_png_b64=thumbnail_b64,
        m6_lines=m6_lines,
        raw_size_bytes=final_raw_bytes,
        byte_cum_sampled=byte_cum_sampled,
        byte_sample_stride=BYTE_OFFSET_STRIDE,
    )


@dataclass(frozen=True)
class GcodePreflightBounds:
    """3D work-coordinate and G53 machine-coordinate motion bounds + G90/G54 modal summary."""

    xmin: Optional[float] = None
    xmax: Optional[float] = None
    ymin: Optional[float] = None
    ymax: Optional[float] = None
    zmin: Optional[float] = None
    zmax: Optional[float] = None
    g53_xmin: Optional[float] = None
    g53_xmax: Optional[float] = None
    g53_ymin: Optional[float] = None
    g53_ymax: Optional[float] = None
    g53_zmin: Optional[float] = None
    g53_zmax: Optional[float] = None
    has_g90: bool = False
    has_g91: bool = False
    ends_in_g91: bool = False
    wcs_codes: Tuple[str, ...] = ()

    def work_bbox_dict(self) -> Dict[str, Optional[float]]:
        return {
            "xmin": self.xmin,
            "xmax": self.xmax,
            "ymin": self.ymin,
            "ymax": self.ymax,
            "zmin": self.zmin,
            "zmax": self.zmax,
        }


def _update_arc_cardinal_extrema(
    sx: float,
    sy: float,
    ex: float,
    ey: float,
    cx: float,
    cy: float,
    cw: bool,
    xmin: float,
    xmax: float,
    ymin: float,
    ymax: float,
) -> Tuple[float, float, float, float]:
    """Expand XY bounds with any cardinal extrema (0, 90, 180, 270 deg) swept by a G2/G3 arc."""
    r = math.hypot(sx - cx, sy - cy)
    if r <= 1e-6:
        return xmin, xmax, ymin, ymax
    full_circle = math.hypot(ex - sx, ey - sy) <= 1e-6
    if full_circle:
        return (
            min(xmin, cx - r),
            max(xmax, cx + r),
            min(ymin, cy - r),
            max(ymax, cy + r),
        )
    two_pi = 2.0 * math.pi
    a0 = math.atan2(sy - cy, sx - cx)
    a1 = math.atan2(ey - cy, ex - cx)
    sweep = ((a0 - a1) % two_pi) if cw else ((a1 - a0) % two_pi)
    for theta, px, py in (
        (0.0, cx + r, cy),
        (0.5 * math.pi, cx, cy + r),
        (math.pi, cx - r, cy),
        (-0.5 * math.pi, cx, cy - r),
    ):
        delta = ((a0 - theta) % two_pi) if cw else ((theta - a0) % two_pi)
        if delta <= sweep + 1e-9:
            xmin = min(xmin, px)
            xmax = max(xmax, px)
            ymin = min(ymin, py)
            ymax = max(ymax, py)
    return xmin, xmax, ymin, ymax


def compute_gcode_preflight_bounds(
    content: bytes | str,
    *,
    initial_wpos: Optional[Tuple[float, float, float]] = None,
) -> GcodePreflightBounds:
    """
    Parse G-code work-coordinate (`G0`/`G1`/`G2`/`G3`) and machine-coordinate (`G53`)
    motion bounds in millimetres, honoring `G20`/`G21` units and `G90`/`G91` positioning.
    """
    text = content.decode("utf-8", errors="replace") if isinstance(content, (bytes, bytearray, memoryview)) else str(content or "")
    if not text:
        return GcodePreflightBounds()

    unit_scale = 1.0
    motion_mode: Optional[int] = None
    is_relative = False
    has_g90 = False
    has_g91 = False
    wcs_seen: List[str] = []

    cur_x: Optional[float] = None
    cur_y: Optional[float] = None
    cur_z: Optional[float] = None
    init_x = float(initial_wpos[0]) if initial_wpos is not None else 0.0
    init_y = float(initial_wpos[1]) if initial_wpos is not None else 0.0
    init_z = float(initial_wpos[2]) if initial_wpos is not None else 0.0

    xmin, xmax = math.inf, -math.inf
    ymin, ymax = math.inf, -math.inf
    zmin, zmax = math.inf, -math.inf

    g53_xmin, g53_xmax = math.inf, -math.inf
    g53_ymin, g53_ymax = math.inf, -math.inf
    g53_zmin, g53_zmax = math.inf, -math.inf

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";") or line.startswith("%"):
            continue
        if "(" in line:
            line = _PAREN_COMMENT_RE.sub(" ", line)
        semi = line.find(";")
        if semi != -1:
            line = line[:semi]
        code_upper = line.strip().upper()
        if not code_upper or code_upper == "%":
            continue

        words = _WORD_RE.findall(code_upper)
        if not words:
            continue

        is_g53_line = False
        non_work_line = False
        x_val: Optional[float] = None
        y_val: Optional[float] = None
        z_val: Optional[float] = None
        i_val: Optional[float] = None
        j_val: Optional[float] = None

        for letter, num_str in words:
            try:
                val = float(num_str)
            except ValueError:
                continue
            if not math.isfinite(val):
                continue
            if letter == "G":
                g_int = int(round(val))
                if abs(val - g_int) < 1e-6:
                    if g_int in (0, 1, 2, 3):
                        motion_mode = g_int
                    elif g_int == 20:
                        unit_scale = 25.4
                    elif g_int == 21:
                        unit_scale = 1.0
                    elif g_int == 90:
                        is_relative = False
                        has_g90 = True
                    elif g_int == 91:
                        is_relative = True
                        has_g91 = True
                    elif g_int == 80:
                        motion_mode = None
                    elif g_int == 53:
                        is_g53_line = True
                    elif 54 <= g_int <= 59:
                        wcs_lbl = f"G{g_int}"
                        if wcs_lbl not in wcs_seen:
                            wcs_seen.append(wcs_lbl)
                    elif g_int in (10, 28, 30, 92):
                        non_work_line = True
                elif int(val) == 38:
                    non_work_line = True
            elif letter == "X":
                x_val = val * unit_scale
            elif letter == "Y":
                y_val = val * unit_scale
            elif letter == "Z":
                z_val = val * unit_scale
            elif letter == "I":
                i_val = val * unit_scale
            elif letter == "J":
                j_val = val * unit_scale

        if non_work_line:
            continue

        if is_g53_line:
            if x_val is not None:
                g53_xmin = min(g53_xmin, x_val)
                g53_xmax = max(g53_xmax, x_val)
            if y_val is not None:
                g53_ymin = min(g53_ymin, y_val)
                g53_ymax = max(g53_ymax, y_val)
            if z_val is not None:
                g53_zmin = min(g53_zmin, z_val)
                g53_zmax = max(g53_zmax, z_val)
            continue

        if motion_mode in (0, 1, 2, 3) and (x_val is not None or y_val is not None or z_val is not None):
            prev_x = cur_x if cur_x is not None else init_x
            prev_y = cur_y if cur_y is not None else init_y
            prev_z = cur_z if cur_z is not None else init_z

            if x_val is not None:
                cur_x = (prev_x + x_val) if is_relative else x_val
                xmin = min(xmin, cur_x)
                xmax = max(xmax, cur_x)
            if y_val is not None:
                cur_y = (prev_y + y_val) if is_relative else y_val
                ymin = min(ymin, cur_y)
                ymax = max(ymax, cur_y)
            if z_val is not None:
                cur_z = (prev_z + z_val) if is_relative else z_val
                zmin = min(zmin, cur_z)
                zmax = max(zmax, cur_z)

            if motion_mode in (2, 3) and (i_val is not None or j_val is not None):
                ex = cur_x if cur_x is not None else prev_x
                ey = cur_y if cur_y is not None else prev_y
                cx = prev_x + (i_val or 0.0)
                cy = prev_y + (j_val or 0.0)
                xmin, xmax, ymin, ymax = _update_arc_cardinal_extrema(
                    prev_x,
                    prev_y,
                    ex,
                    ey,
                    cx,
                    cy,
                    cw=(motion_mode == 2),
                    xmin=xmin,
                    xmax=xmax,
                    ymin=ymin,
                    ymax=ymax,
                )

    def _opt_round(v: float) -> Optional[float]:
        return round(v, 4) if math.isfinite(v) else None

    return GcodePreflightBounds(
        xmin=_opt_round(xmin),
        xmax=_opt_round(xmax),
        ymin=_opt_round(ymin),
        ymax=_opt_round(ymax),
        zmin=_opt_round(zmin),
        zmax=_opt_round(zmax),
        g53_xmin=_opt_round(g53_xmin),
        g53_xmax=_opt_round(g53_xmax),
        g53_ymin=_opt_round(g53_ymin),
        g53_ymax=_opt_round(g53_ymax),
        g53_zmin=_opt_round(g53_zmin),
        g53_zmax=_opt_round(g53_zmax),
        has_g90=has_g90,
        has_g91=has_g91,
        ends_in_g91=is_relative,
        wcs_codes=tuple(wcs_seen),
    )


def compute_gcode_xyz_bbox(content: bytes | str) -> Dict[str, Optional[float]]:
    """Compute work-coordinate `{xmin, xmax, ymin, ymax, zmin, zmax}` in mm from G-code."""
    return compute_gcode_preflight_bounds(content).work_bbox_dict()
