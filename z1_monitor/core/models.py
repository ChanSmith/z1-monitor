from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional


def _opt_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    return float(val)


def _opt_int(val: Any) -> Optional[int]:
    if val is None:
        return None
    return int(val)


def _opt_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    return str(val)


def _coerce_xyz(val: Any) -> List[float]:
    if isinstance(val, Sequence) and not isinstance(val, (str, bytes, bytearray)):
        coords = [float(v) if v is not None else 0.0 for v in list(val)[:3]]
        while len(coords) < 3:
            coords.append(0.0)
        return coords
    return [0.0, 0.0, 0.0]


@dataclass
class ConnectionStatus:
    mode: str = "disconnected"
    host: str = ""
    port: int = 2222
    connected: bool = False
    last_seen_ms: Optional[int | float] = None
    error: Optional[str] = None
    sd_transfer_backoff: bool = False
    poll_interval_sec: float = 2.0
    background_mode: bool = False
    persisted_auto_reconnect: bool = False
    saved_host: str = ""
    saved_port: int = 2222
    saved_device_name: str = ""

    @property
    def is_active(self) -> bool:
        return bool(self.connected) and self.mode.strip().lower() != "disconnected"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "host": self.host,
            "port": self.port,
            "connected": self.connected,
            "last_seen_ms": self.last_seen_ms,
            "error": self.error,
            "sd_transfer_backoff": self.sd_transfer_backoff,
            "poll_interval_sec": float(self.poll_interval_sec),
            "background_mode": bool(self.background_mode),
            "persisted_auto_reconnect": bool(self.persisted_auto_reconnect),
            "saved_host": str(self.saved_host),
            "saved_port": int(self.saved_port),
            "saved_device_name": str(self.saved_device_name),
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> ConnectionStatus:
        if not data:
            return cls()
        raw_seen = data.get("last_seen_ms")
        seen_val: Optional[int | float]
        if raw_seen is None:
            seen_val = None
        elif isinstance(raw_seen, int) and not isinstance(raw_seen, bool):
            seen_val = raw_seen
        else:
            seen_val = float(raw_seen)
        raw_port = data.get("port")
        raw_poll = data.get("poll_interval_sec")
        raw_saved_port = data.get("saved_port")
        return cls(
            mode=str(data.get("mode") or "disconnected"),
            host=str(data.get("host") or ""),
            port=int(raw_port) if raw_port is not None else 2222,
            connected=bool(data.get("connected", False)),
            last_seen_ms=seen_val,
            error=_opt_str(data.get("error")),
            sd_transfer_backoff=bool(data.get("sd_transfer_backoff", False)),
            poll_interval_sec=float(raw_poll) if raw_poll is not None else 2.0,
            background_mode=bool(data.get("background_mode", False)),
            persisted_auto_reconnect=bool(data.get("persisted_auto_reconnect", False)),
            saved_host=str(data.get("saved_host") or ""),
            saved_port=int(raw_saved_port) if raw_saved_port is not None else 2222,
            saved_device_name=str(data.get("saved_device_name") or ""),
        )

    @classmethod
    def ensure(cls, value: ConnectionStatus | Mapping[str, Any] | None) -> ConnectionStatus:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected ConnectionStatus or Mapping, got {type(value)!r}")


@dataclass
class DiscoveredMachineSnapshot:
    name: str = "Makera Z1"
    ip: str = ""
    port: int = 2222
    busy: bool = False
    version: str = ""
    age_sec: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "ip": self.ip,
            "port": self.port,
            "busy": self.busy,
            "version": self.version,
            "age_sec": self.age_sec,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DiscoveredMachineSnapshot:
        raw_port = data.get("port")
        return cls(
            name=str(data.get("name") or "Makera Z1"),
            ip=str(data.get("ip") or ""),
            port=int(raw_port) if raw_port is not None else 2222,
            busy=bool(data.get("busy", False)),
            version=str(data.get("version") or ""),
            age_sec=float(data.get("age_sec") or 0.0),
        )

    @classmethod
    def ensure(cls, value: DiscoveredMachineSnapshot | Mapping[str, Any]) -> DiscoveredMachineSnapshot:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected DiscoveredMachineSnapshot or Mapping, got {type(value)!r}")


@dataclass
class MachineTelemetry:
    state: str = "Idle"
    active_tool: int = -1
    target_tool: Optional[int] = None
    tlo_mm: float = 0.0
    rpm: float = 0.0
    target_rpm: float = 0.0
    feed_cur: float = 0.0
    feed_req: float = 0.0
    feed_override_pct: float = 100.0
    spindle_override_pct: float = 100.0
    wpos: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    mpos: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    played_lines: int = 0
    file_pct: float = 0.0
    elapsed_sec: float = 0.0
    sd_filename: Optional[str] = None
    est_sec_reported: Optional[float] = None
    model_id: Optional[int] = None
    blowing_mode: bool = False
    light_on: Optional[bool] = None

    def __post_init__(self) -> None:
        self.wpos = _coerce_xyz(self.wpos)
        self.mpos = _coerce_xyz(self.mpos)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "active_tool": self.active_tool,
            "target_tool": self.target_tool,
            "tlo_mm": self.tlo_mm,
            "rpm": self.rpm,
            "target_rpm": self.target_rpm,
            "feed_cur": self.feed_cur,
            "feed_req": self.feed_req,
            "feed_override_pct": self.feed_override_pct,
            "spindle_override_pct": self.spindle_override_pct,
            "wpos": list(self.wpos),
            "mpos": list(self.mpos),
            "played_lines": self.played_lines,
            "file_pct": self.file_pct,
            "elapsed_sec": self.elapsed_sec,
            "sd_filename": self.sd_filename,
            "est_sec_reported": self.est_sec_reported,
            "model_id": self.model_id,
            "blowing_mode": bool(self.blowing_mode),
            "light_on": self.light_on,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> MachineTelemetry:
        if not data:
            return cls()
        raw_act = data.get("active_tool")
        raw_fov = data.get("feed_override_pct")
        raw_sov = data.get("spindle_override_pct")
        raw_light = data.get("light_on")
        return cls(
            state=str(data.get("state") or "Idle"),
            active_tool=int(raw_act) if raw_act is not None else -1,
            target_tool=_opt_int(data.get("target_tool")),
            tlo_mm=float(data.get("tlo_mm") or 0.0),
            rpm=float(data.get("rpm") or 0.0),
            target_rpm=float(data.get("target_rpm") or 0.0),
            feed_cur=float(data.get("feed_cur") or 0.0),
            feed_req=float(data.get("feed_req") or 0.0),
            feed_override_pct=float(raw_fov) if raw_fov else 100.0,
            spindle_override_pct=float(raw_sov) if raw_sov else 100.0,
            wpos=_coerce_xyz(data.get("wpos")),
            mpos=_coerce_xyz(data.get("mpos")),
            played_lines=int(data.get("played_lines") or 0),
            file_pct=float(data.get("file_pct") or 0.0),
            elapsed_sec=float(data.get("elapsed_sec") or 0.0),
            sd_filename=_opt_str(data.get("sd_filename")),
            est_sec_reported=_opt_float(data.get("est_sec_reported")),
            model_id=_opt_int(data.get("model_id")),
            blowing_mode=bool(data.get("blowing_mode", False)),
            light_on=None if raw_light is None else bool(raw_light),
        )

    @classmethod
    def ensure(cls, value: MachineTelemetry | Mapping[str, Any] | None) -> MachineTelemetry:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected MachineTelemetry or Mapping, got {type(value)!r}")


@dataclass
class JobProgress:
    loaded: bool = False
    filename: Optional[str] = None
    title: str = ""
    source: Optional[str] = None
    total_lines: int = 0
    tool_count: int = 0
    active_tool_name: str = ""
    stock_diameter_mm: float = 40.0
    base_total_sec: float = 0.0
    scaled_total_sec: float = 0.0
    scaled_remaining_sec: Optional[float] = 0.0
    overall_pct: float = 0.0
    current_segment_index: int = 0
    current_op_name: str = ""
    current_op_remaining_sec: float = 0.0
    current_op_pct: float = 0.0
    has_thumbnail: bool = False
    thumbnail_data_url: Optional[str] = None
    header_time_sec: Optional[float] = None
    download_url: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "loaded": self.loaded,
            "filename": self.filename,
            "title": self.title,
            "source": self.source,
            "total_lines": self.total_lines,
            "tool_count": self.tool_count,
            "active_tool_name": self.active_tool_name,
            "stock_diameter_mm": self.stock_diameter_mm,
            "base_total_sec": self.base_total_sec,
            "scaled_total_sec": self.scaled_total_sec,
            "scaled_remaining_sec": self.scaled_remaining_sec,
            "overall_pct": self.overall_pct,
            "current_segment_index": self.current_segment_index,
            "current_op_name": self.current_op_name,
            "current_op_remaining_sec": self.current_op_remaining_sec,
            "current_op_pct": self.current_op_pct,
            "has_thumbnail": self.has_thumbnail,
            "thumbnail_data_url": self.thumbnail_data_url,
            "header_time_sec": self.header_time_sec,
            "download_url": self.download_url,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> JobProgress:
        if not data:
            return cls()
        loaded = bool(data.get("loaded", False))
        if "scaled_remaining_sec" in data:
            rem_sec = _opt_float(data.get("scaled_remaining_sec"))
        else:
            rem_sec = None if loaded else 0.0
        thumb_url = _opt_str(data.get("thumbnail_data_url") or data.get("thumbnail_png_b64"))
        has_thumb = bool(data.get("has_thumbnail", bool(thumb_url)))
        raw_stock = data.get("stock_diameter_mm")
        return cls(
            loaded=loaded,
            filename=_opt_str(data.get("filename")),
            title=str(data.get("title") or ""),
            source=_opt_str(data.get("source")),
            total_lines=int(data.get("total_lines") or 0),
            tool_count=int(data.get("tool_count") or 0),
            active_tool_name=str(data.get("active_tool_name") or ""),
            stock_diameter_mm=float(raw_stock) if raw_stock else 40.0,
            base_total_sec=float(data.get("base_total_sec") or 0.0),
            scaled_total_sec=float(data.get("scaled_total_sec") or 0.0),
            scaled_remaining_sec=rem_sec,
            overall_pct=float(data.get("overall_pct") or 0.0),
            current_segment_index=int(data.get("current_segment_index") or 0),
            current_op_name=str(data.get("current_op_name") or ""),
            current_op_remaining_sec=float(data.get("current_op_remaining_sec") or 0.0),
            current_op_pct=float(data.get("current_op_pct") or 0.0),
            has_thumbnail=has_thumb,
            thumbnail_data_url=thumb_url,
            header_time_sec=_opt_float(data.get("header_time_sec")),
            download_url=_opt_str(data.get("download_url")),
        )

    @classmethod
    def ensure(cls, value: JobProgress | Mapping[str, Any] | None) -> JobProgress:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected JobProgress or Mapping, got {type(value)!r}")


@dataclass
class NextToolChange:
    has_upcoming: bool = False
    waiting_now: bool = False
    eta_sec: Optional[float] = None
    at_line: Optional[int] = None
    next_tool_number: Optional[int] = None
    next_tool_name: Optional[str] = None
    next_op_name: Optional[str] = None
    remaining_tool_changes: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "has_upcoming": self.has_upcoming,
            "waiting_now": self.waiting_now,
            "eta_sec": self.eta_sec,
            "at_line": self.at_line,
            "next_tool_number": self.next_tool_number,
            "next_tool_name": self.next_tool_name,
            "next_op_name": self.next_op_name,
            "remaining_tool_changes": self.remaining_tool_changes,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> NextToolChange:
        if not data:
            return cls()
        return cls(
            has_upcoming=bool(data.get("has_upcoming", False)),
            waiting_now=bool(data.get("waiting_now", False)),
            eta_sec=_opt_float(data.get("eta_sec")),
            at_line=_opt_int(data.get("at_line")),
            next_tool_number=_opt_int(data.get("next_tool_number")),
            next_tool_name=_opt_str(data.get("next_tool_name")),
            next_op_name=_opt_str(data.get("next_op_name")),
            remaining_tool_changes=int(data.get("remaining_tool_changes") or 0),
        )

    @classmethod
    def ensure(cls, value: NextToolChange | Mapping[str, Any] | None) -> NextToolChange:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected NextToolChange or Mapping, got {type(value)!r}")


@dataclass
class ScheduledPauseInfo:
    armed_segments: List[int] = field(default_factory=list)
    has_upcoming: bool = False
    current_op_armed: bool = False
    current_op_eligible: bool = False
    next_segment_index: Optional[int] = None
    next_segment_name: Optional[str] = None
    next_op_after_pause: Optional[str] = None
    at_line: Optional[int] = None
    eta_sec: Optional[float] = None
    triggered_now: bool = False
    triggered_segment_index: Optional[int] = None
    triggered_segment_name: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "armed_segments": [int(i) for i in self.armed_segments],
            "has_upcoming": bool(self.has_upcoming),
            "current_op_armed": bool(self.current_op_armed),
            "current_op_eligible": bool(self.current_op_eligible),
            "next_segment_index": self.next_segment_index,
            "next_segment_name": self.next_segment_name,
            "next_op_after_pause": self.next_op_after_pause,
            "at_line": self.at_line,
            "eta_sec": self.eta_sec,
            "triggered_now": bool(self.triggered_now),
            "triggered_segment_index": self.triggered_segment_index,
            "triggered_segment_name": self.triggered_segment_name,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> ScheduledPauseInfo:
        if not data:
            return cls()
        raw_armed = data.get("armed_segments") or []
        return cls(
            armed_segments=sorted({int(i) for i in raw_armed if i is not None}),
            has_upcoming=bool(data.get("has_upcoming", False)),
            current_op_armed=bool(data.get("current_op_armed", False)),
            current_op_eligible=bool(data.get("current_op_eligible", False)),
            next_segment_index=_opt_int(data.get("next_segment_index")),
            next_segment_name=_opt_str(data.get("next_segment_name")),
            next_op_after_pause=_opt_str(data.get("next_op_after_pause")),
            at_line=_opt_int(data.get("at_line")),
            eta_sec=_opt_float(data.get("eta_sec")),
            triggered_now=bool(data.get("triggered_now", False)),
            triggered_segment_index=_opt_int(data.get("triggered_segment_index")),
            triggered_segment_name=_opt_str(data.get("triggered_segment_name")),
        )

    @classmethod
    def ensure(cls, value: ScheduledPauseInfo | Mapping[str, Any] | None) -> ScheduledPauseInfo:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected ScheduledPauseInfo or Mapping, got {type(value)!r}")


@dataclass
class SegmentProgress:
    index: int = 0
    name: str = ""
    tool_number: Optional[int] = None
    tool_name: str = ""
    start_line: int = 0
    end_line: int = 0
    tool_change_line: Optional[int] = None
    requires_tool_change: bool = False
    start_cum_sec: float = 0.0
    end_cum_sec: float = 0.0
    scaled_start_cum_sec: float = 0.0
    scaled_end_cum_sec: float = 0.0
    base_duration_sec: float = 0.0
    scaled_duration_sec: float = 0.0
    scaled_remaining_sec: float = 0.0
    progress_pct: float = 0.0
    status: str = "upcoming"
    pause_after: bool = False
    pause_after_eligible: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "tool_number": self.tool_number,
            "tool_name": self.tool_name,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "tool_change_line": self.tool_change_line,
            "requires_tool_change": self.requires_tool_change,
            "start_cum_sec": self.start_cum_sec,
            "end_cum_sec": self.end_cum_sec,
            "scaled_start_cum_sec": self.scaled_start_cum_sec,
            "scaled_end_cum_sec": self.scaled_end_cum_sec,
            "base_duration_sec": self.base_duration_sec,
            "scaled_duration_sec": self.scaled_duration_sec,
            "scaled_remaining_sec": self.scaled_remaining_sec,
            "progress_pct": self.progress_pct,
            "status": self.status,
            "pause_after": bool(self.pause_after),
            "pause_after_eligible": bool(self.pause_after_eligible),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SegmentProgress:
        base_dur = float(data.get("base_duration_sec") or 0.0)
        raw_scaled = data.get("scaled_duration_sec")
        scaled_dur = float(raw_scaled) if raw_scaled is not None else base_dur
        start_cum = float(data.get("start_cum_sec") or 0.0)
        end_cum = float(data.get("end_cum_sec") or 0.0)
        raw_s_start = data.get("scaled_start_cum_sec")
        raw_s_end = data.get("scaled_end_cum_sec")
        return cls(
            index=int(data.get("index") or 0),
            name=str(data.get("name") or ""),
            tool_number=_opt_int(data.get("tool_number")),
            tool_name=str(data.get("tool_name") or ""),
            start_line=int(data.get("start_line") or 0),
            end_line=int(data.get("end_line") or 0),
            tool_change_line=_opt_int(data.get("tool_change_line")),
            requires_tool_change=bool(data.get("requires_tool_change", False)),
            start_cum_sec=start_cum,
            end_cum_sec=end_cum,
            scaled_start_cum_sec=float(raw_s_start) if raw_s_start is not None else start_cum,
            scaled_end_cum_sec=float(raw_s_end) if raw_s_end is not None else end_cum,
            base_duration_sec=base_dur,
            scaled_duration_sec=scaled_dur,
            scaled_remaining_sec=float(data.get("scaled_remaining_sec") or 0.0),
            progress_pct=float(data.get("progress_pct") or 0.0),
            status=str(data.get("status") or "upcoming"),
            pause_after=bool(data.get("pause_after", False)),
            pause_after_eligible=bool(data.get("pause_after_eligible", False)),
        )

    @classmethod
    def ensure(cls, value: SegmentProgress | Mapping[str, Any]) -> SegmentProgress:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected SegmentProgress or Mapping, got {type(value)!r}")


@dataclass
class ToolStageProgress:
    order: int = 1
    tool_number: int = 1
    tool_name: str = ""
    op_count: int = 1
    estimated_sec: float = 0.0
    scaled_remaining_sec: float = 0.0
    progress_pct: float = 0.0
    status: str = "upcoming"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "order": self.order,
            "tool_number": self.tool_number,
            "tool_name": self.tool_name,
            "op_count": self.op_count,
            "estimated_sec": self.estimated_sec,
            "scaled_remaining_sec": self.scaled_remaining_sec,
            "progress_pct": self.progress_pct,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ToolStageProgress:
        raw_t = data.get("tool_number")
        t_num = int(raw_t) if raw_t is not None else 1
        raw_order = data.get("order")
        raw_ops = data.get("op_count")
        return cls(
            order=int(raw_order) if raw_order is not None else 1,
            tool_number=t_num,
            tool_name=str(data.get("tool_name") or ""),
            op_count=int(raw_ops) if raw_ops is not None else 1,
            estimated_sec=float(data.get("estimated_sec") or 0.0),
            scaled_remaining_sec=float(data.get("scaled_remaining_sec") or 0.0),
            progress_pct=float(data.get("progress_pct") or 0.0),
            status=str(data.get("status") or "upcoming"),
        )

    @classmethod
    def ensure(cls, value: ToolStageProgress | Mapping[str, Any]) -> ToolStageProgress:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected ToolStageProgress or Mapping, got {type(value)!r}")


def collapse_segments_to_tool_stages(
    segments: Sequence[SegmentProgress],
    tool_names: Optional[Mapping[int, str]] = None,
) -> List[ToolStageProgress]:
    """Collapse consecutive operation segments sharing the same tool into ordered tool stages."""
    if not segments:
        return []

    groups: List[List[SegmentProgress]] = []
    for seg in segments:
        if groups:
            prev = groups[-1][0]
            same_tool = (
                seg.tool_number is not None
                and prev.tool_number is not None
                and seg.tool_number == prev.tool_number
            ) or (
                seg.tool_number is None
                and prev.tool_number is None
                and seg.tool_name == prev.tool_name
            )
            if same_tool:
                groups[-1].append(seg)
                continue
        groups.append([seg])

    out: List[ToolStageProgress] = []
    for order_idx, grp in enumerate(groups, start=1):
        raw_tnum = grp[0].tool_number
        t_num_int = int(raw_tnum) if raw_tnum is not None else 1
        t_name_str = (
            (tool_names.get(t_num_int, "") if (tool_names and raw_tnum is not None) else "")
            or grp[0].tool_name
            or f"Tool T{t_num_int}"
        )
        est_sec = sum(float(item.scaled_duration_sec or item.base_duration_sec) for item in grp)
        rem_sec = sum(float(item.scaled_remaining_sec) for item in grp)
        statuses = [item.status for item in grp]
        if "waiting_tool" in statuses:
            grp_status = "waiting_tool"
        elif "active" in statuses:
            grp_status = "active"
        elif all(st == "completed" for st in statuses):
            grp_status = "completed"
        elif any(st == "completed" for st in statuses):
            grp_status = "active"
        else:
            grp_status = "upcoming"

        if grp_status == "completed":
            grp_pct = 100.0
        elif grp_status == "upcoming":
            grp_pct = 0.0
        elif est_sec > 1e-6:
            grp_pct = max(0.0, min(100.0, ((est_sec - rem_sec) / est_sec) * 100.0))
        else:
            grp_pct = sum(float(item.progress_pct) for item in grp) / max(1, len(grp))

        out.append(
            ToolStageProgress(
                order=order_idx,
                tool_number=t_num_int,
                tool_name=t_name_str,
                op_count=len(grp),
                estimated_sec=round(est_sec, 2),
                scaled_remaining_sec=round(rem_sec, 2),
                progress_pct=round(grp_pct, 1),
                status=grp_status,
            )
        )
    return out


@dataclass
class TimelineEvaluation:
    played_line: int = 0
    base_total_sec: float = 0.0
    scaled_total_sec: float = 0.0
    total_remaining_sec: float = 0.0
    overall_progress_pct: float = 0.0
    current_segment_index: int = 0
    current_op_name: str = ""
    current_op_remaining_sec: float = 0.0
    current_op_pct: float = 0.0
    active_tool_name: str = ""
    feed_scale: float = 1.0
    next_tool_change: NextToolChange = field(default_factory=NextToolChange)
    scheduled_pause: ScheduledPauseInfo = field(default_factory=ScheduledPauseInfo)
    segments: List[SegmentProgress] = field(default_factory=list)
    tools: List[ToolStageProgress] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "played_line": self.played_line,
            "base_total_sec": self.base_total_sec,
            "scaled_total_sec": self.scaled_total_sec,
            "total_remaining_sec": self.total_remaining_sec,
            "overall_progress_pct": self.overall_progress_pct,
            "current_segment_index": self.current_segment_index,
            "current_op_name": self.current_op_name,
            "current_op_remaining_sec": self.current_op_remaining_sec,
            "current_op_pct": self.current_op_pct,
            "active_tool_name": self.active_tool_name,
            "feed_scale": self.feed_scale,
            "next_tool_change": self.next_tool_change.to_dict(),
            "scheduled_pause": self.scheduled_pause.to_dict(),
            "segments": [s.to_dict() for s in self.segments],
            "tools": [t.to_dict() for t in self.tools],
        }


@dataclass
class RegisteredJobSummary:
    filename: str = "job.nc"
    title: str = "Untitled Job"
    source: str = "upload"
    total_lines: int = 0
    base_total_sec: float = 0.0
    tool_count: int = 0
    segment_count: int = 0
    has_thumbnail: bool = False
    size_bytes: int = 0
    is_selected: bool = False
    download_url: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "filename": self.filename,
            "title": self.title,
            "source": self.source,
            "total_lines": self.total_lines,
            "base_total_sec": self.base_total_sec,
            "tool_count": self.tool_count,
            "segment_count": self.segment_count,
            "has_thumbnail": self.has_thumbnail,
            "size_bytes": self.size_bytes,
            "is_selected": self.is_selected,
            "download_url": self.download_url,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RegisteredJobSummary:
        return cls(
            filename=str(data.get("filename") or "job.nc"),
            title=str(data.get("title") or "Untitled Job"),
            source=str(data.get("source") or "upload"),
            total_lines=int(data.get("total_lines") or 0),
            base_total_sec=float(data.get("base_total_sec") or 0.0),
            tool_count=int(data.get("tool_count") or 0),
            segment_count=int(data.get("segment_count") or 0),
            has_thumbnail=bool(data.get("has_thumbnail", False)),
            size_bytes=int(data.get("size_bytes") or 0),
            is_selected=bool(data.get("is_selected", False)),
            download_url=str(data.get("download_url") or ""),
        )

    @classmethod
    def ensure(cls, value: RegisteredJobSummary | Mapping[str, Any]) -> RegisteredJobSummary:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected RegisteredJobSummary or Mapping, got {type(value)!r}")


@dataclass
class DemoStatus:
    active: bool = False
    paused: bool = False
    speed_mult: float = 1.0
    feed_override_pct: float = 100.0
    spindle_override_pct: float = 100.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "active": self.active,
            "paused": self.paused,
            "speed_mult": self.speed_mult,
            "feed_override_pct": self.feed_override_pct,
            "spindle_override_pct": self.spindle_override_pct,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> DemoStatus:
        if not data:
            return cls()
        raw_speed = data.get("speed_mult")
        raw_fov = data.get("feed_override_pct")
        raw_sov = data.get("spindle_override_pct")
        return cls(
            active=bool(data.get("active", False)),
            paused=bool(data.get("paused", False)),
            speed_mult=float(raw_speed) if raw_speed is not None else 1.0,
            feed_override_pct=float(raw_fov) if raw_fov else 100.0,
            spindle_override_pct=float(raw_sov) if raw_sov else 100.0,
        )

    @classmethod
    def ensure(cls, value: DemoStatus | Mapping[str, Any] | None) -> DemoStatus:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected DemoStatus or Mapping, got {type(value)!r}")


@dataclass
class CompanionLinks:
    web_app: str = ""
    summary_json: str = ""
    eink_png: str = ""
    eink_bin: str = ""
    sleep_bmp_url: str = ""
    sleep_png_url: str = ""
    crosspoint_catalog: str = ""
    crosspoint_hub_catalog_url: str = ""
    crosspoint_plugin_zip_url: str = ""

    @classmethod
    def from_base_url(cls, base_url: str) -> CompanionLinks:
        root = str(base_url or "").rstrip("/")
        return cls(
            web_app=f"{root}/monitor",
            summary_json=f"{root}/api/monitor/summary",
            eink_png=f"{root}/api/monitor/eink.png",
            eink_bin=f"{root}/api/monitor/eink.bin",
            sleep_bmp_url=f"{root}/api/monitor/sleep.bmp",
            sleep_png_url=f"{root}/api/monitor/sleep.png",
            crosspoint_catalog=f"{root}/api/monitor/crosspoint/catalog.json",
            crosspoint_hub_catalog_url=f"{root}/api/monitor/crosspoint/hub/catalog.json",
            crosspoint_plugin_zip_url=f"{root}/api/monitor/crosspoint/plugin.zip",
        )

    def to_dict(self) -> Dict[str, str]:
        return {
            "web_app": self.web_app,
            "summary_json": self.summary_json,
            "eink_png": self.eink_png,
            "eink_bin": self.eink_bin,
            "sleep_bmp_url": self.sleep_bmp_url,
            "sleep_png_url": self.sleep_png_url,
            "crosspoint_catalog": self.crosspoint_catalog,
            "crosspoint_hub_catalog_url": self.crosspoint_hub_catalog_url,
            "crosspoint_plugin_zip_url": self.crosspoint_plugin_zip_url,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> CompanionLinks:
        if not data:
            return cls()
        return cls(
            web_app=str(data.get("web_app") or ""),
            summary_json=str(data.get("summary_json") or ""),
            eink_png=str(data.get("eink_png") or ""),
            eink_bin=str(data.get("eink_bin") or ""),
            sleep_bmp_url=str(data.get("sleep_bmp_url") or ""),
            sleep_png_url=str(data.get("sleep_png_url") or ""),
            crosspoint_catalog=str(data.get("crosspoint_catalog") or ""),
            crosspoint_hub_catalog_url=str(data.get("crosspoint_hub_catalog_url") or ""),
            crosspoint_plugin_zip_url=str(data.get("crosspoint_plugin_zip_url") or ""),
        )

    @classmethod
    def ensure(cls, value: CompanionLinks | Mapping[str, Any] | None) -> CompanionLinks:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected CompanionLinks or Mapping, got {type(value)!r}")


@dataclass
class SdTransferProgress:
    active: bool = False
    direction: str = "download"  # "download" | "upload"
    stage: str = ""  # "", "downloading", "checking_md5", "uploading", "starting"
    filename: Optional[str] = None
    done_blocks: int = 0
    total_blocks: int = 0
    bytes_downloaded: int = 0
    bytes_total: int = 0
    pct: float = 0.0
    attempt: int = 1
    max_attempts: int = 3
    retries: int = 0
    sd_path: Optional[str] = None
    job_id: Optional[str] = None
    cancelable: bool = False

    def to_dict(self) -> Dict[str, Any]:
        direction = "upload" if str(self.direction or "").lower() == "upload" else "download"
        bytes_done = int(self.bytes_downloaded)
        return {
            "active": bool(self.active),
            "direction": direction,
            "stage": str(self.stage or ""),
            "filename": self.filename,
            "sd_path": self.sd_path,
            "done_blocks": int(self.done_blocks),
            "total_blocks": int(self.total_blocks),
            "bytes_downloaded": bytes_done,
            "bytes_transferred": bytes_done,
            "bytes_total": int(self.bytes_total),
            "pct": round(float(self.pct), 1),
            "attempt": int(self.attempt),
            "max_attempts": int(self.max_attempts),
            "retries": int(self.retries),
            "job_id": self.job_id,
            "cancelable": bool(self.cancelable),
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> SdTransferProgress:
        if not data:
            return cls()
        raw_attempt = data.get("attempt")
        raw_max_attempts = data.get("max_attempts")
        raw_dir = str(data.get("direction") or "download").strip().lower()
        direction = "upload" if raw_dir == "upload" else "download"
        raw_bytes = data.get("bytes_downloaded")
        if raw_bytes is None:
            raw_bytes = data.get("bytes_transferred")
        return cls(
            active=bool(data.get("active", False)),
            direction=direction,
            stage=str(data.get("stage") or ""),
            filename=_opt_str(data.get("filename")),
            done_blocks=max(0, int(data.get("done_blocks") or 0)),
            total_blocks=max(0, int(data.get("total_blocks") or 0)),
            bytes_downloaded=max(0, int(raw_bytes or 0)),
            bytes_total=max(0, int(data.get("bytes_total") or 0)),
            pct=max(0.0, min(100.0, float(data.get("pct") or 0.0))),
            attempt=max(1, int(raw_attempt)) if raw_attempt is not None else 1,
            max_attempts=max(1, int(raw_max_attempts)) if raw_max_attempts is not None else 3,
            retries=max(0, int(data.get("retries") or 0)),
            sd_path=_opt_str(data.get("sd_path")),
            job_id=_opt_str(data.get("job_id")),
            cancelable=bool(data.get("cancelable", False)),
        )

    @classmethod
    def ensure(cls, value: SdTransferProgress | Mapping[str, Any] | None) -> SdTransferProgress:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected SdTransferProgress or Mapping, got {type(value)!r}")


@dataclass
class SdJobVerification:
    verified: bool = False
    epoch: int = 0
    sd_path: Optional[str] = None
    local_sha256: str = ""
    size_bytes: int = 0
    sd_md5: Optional[str] = None
    sd_timestamp: str = ""
    prefix_blocks_read: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "verified": bool(self.verified),
            "epoch": int(self.epoch),
            "sd_path": self.sd_path,
            "local_sha256": str(self.local_sha256 or ""),
            "size_bytes": int(self.size_bytes),
            "sd_md5": self.sd_md5,
            "sd_timestamp": str(self.sd_timestamp or ""),
            "prefix_blocks_read": int(self.prefix_blocks_read),
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> SdJobVerification:
        if not data:
            return cls()
        return cls(
            verified=bool(data.get("verified", False)),
            epoch=max(0, int(data.get("epoch") or 0)),
            sd_path=_opt_str(data.get("sd_path")),
            local_sha256=str(data.get("local_sha256") or ""),
            size_bytes=max(0, int(data.get("size_bytes") or 0)),
            sd_md5=_opt_str(data.get("sd_md5")),
            sd_timestamp=str(data.get("sd_timestamp") or ""),
            prefix_blocks_read=max(0, int(data.get("prefix_blocks_read") or 0)),
        )

    @classmethod
    def ensure(cls, value: SdJobVerification | Mapping[str, Any] | None) -> SdJobVerification:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected SdJobVerification or Mapping, got {type(value)!r}")


EXPECTED_FIRMWARE_VERSION: str = "1.1.0"
EXPECTED_XTEINK_FIRMWARE_VERSION: str = "1.2.0"
EXPECTED_FIRMWARE_VERSIONS: Dict[str, str] = {
    "xteink": EXPECTED_XTEINK_FIRMWARE_VERSION,
    "x4pro": EXPECTED_XTEINK_FIRMWARE_VERSION,
    "x4c": EXPECTED_XTEINK_FIRMWARE_VERSION,
    "x4": EXPECTED_XTEINK_FIRMWARE_VERSION,
    "touch7": EXPECTED_FIRMWARE_VERSION,
    "waveshare_s3_touch_7": EXPECTED_FIRMWARE_VERSION,
    "pendant": EXPECTED_FIRMWARE_VERSION,
    "esp32s3_pendant": EXPECTED_FIRMWARE_VERSION,
}


@dataclass
class CompanionClientInfo:
    device: str = "unknown"
    ip: str = ""
    fw_version: str = "legacy"
    expected_version: str = EXPECTED_FIRMWARE_VERSION
    mismatch: bool = False
    last_seen_epoch: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "device": self.device,
            "ip": self.ip,
            "fw_version": self.fw_version,
            "expected_version": self.expected_version,
            "mismatch": bool(self.mismatch),
            "last_seen_epoch": round(float(self.last_seen_epoch or 0.0), 1),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CompanionClientInfo:
        return cls(
            device=str(data.get("device") or "unknown"),
            ip=str(data.get("ip") or ""),
            fw_version=str(data.get("fw_version") or "legacy"),
            expected_version=str(data.get("expected_version") or EXPECTED_FIRMWARE_VERSION),
            mismatch=bool(data.get("mismatch", False)),
            last_seen_epoch=float(data.get("last_seen_epoch") or 0.0),
        )

    @classmethod
    def ensure(cls, item: CompanionClientInfo | Mapping[str, Any]) -> CompanionClientInfo:
        if isinstance(item, cls):
            return item
        return cls.from_dict(item)


@dataclass
class MonitorStatus:
    connection: ConnectionStatus = field(default_factory=ConnectionStatus)
    discovered: List[DiscoveredMachineSnapshot] = field(default_factory=list)
    machine: MachineTelemetry = field(default_factory=MachineTelemetry)
    job: JobProgress = field(default_factory=JobProgress)
    registered_jobs: List[RegisteredJobSummary] = field(default_factory=list)
    demo: DemoStatus = field(default_factory=DemoStatus)
    next_tool_change: NextToolChange = field(default_factory=NextToolChange)
    scheduled_pause: ScheduledPauseInfo = field(default_factory=ScheduledPauseInfo)
    segments: List[SegmentProgress] = field(default_factory=list)
    tools: List[ToolStageProgress] = field(default_factory=list)
    lan_urls: CompanionLinks = field(default_factory=CompanionLinks)
    companion: CompanionLinks = field(default_factory=CompanionLinks)
    sd_transfer: SdTransferProgress = field(default_factory=SdTransferProgress)
    jog_ok: bool = False
    expected_firmware_version: str = EXPECTED_FIRMWARE_VERSION
    companion_clients: List[CompanionClientInfo] = field(default_factory=list)

    @property
    def available_jobs(self) -> List[RegisteredJobSummary]:
        return self.registered_jobs

    def to_dict(self) -> Dict[str, Any]:
        reg_dicts = [j.to_dict() for j in self.registered_jobs]
        return {
            "connection": self.connection.to_dict(),
            "discovered": [d.to_dict() for d in self.discovered],
            "machine": self.machine.to_dict(),
            "job": self.job.to_dict(),
            "registered_jobs": reg_dicts,
            "available_jobs": list(reg_dicts),
            "demo": self.demo.to_dict(),
            "next_tool_change": self.next_tool_change.to_dict(),
            "scheduled_pause": self.scheduled_pause.to_dict(),
            "segments": [s.to_dict() for s in self.segments],
            "tools": [t.to_dict() for t in self.tools],
            "lan_urls": self.lan_urls.to_dict(),
            "companion": self.companion.to_dict(),
            "sd_transfer": self.sd_transfer.to_dict(),
            "jog_ok": bool(self.jog_ok),
            "expected_firmware_version": str(self.expected_firmware_version or EXPECTED_FIRMWARE_VERSION),
            "companion_clients": [c.to_dict() for c in self.companion_clients],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MonitorStatus:
        raw_jobs = data.get("registered_jobs")
        if raw_jobs is None:
            raw_jobs = data.get("available_jobs")
        lan_raw = data.get("lan_urls")
        comp_raw = data.get("companion")
        lan_links = CompanionLinks.ensure(lan_raw if lan_raw is not None else comp_raw)
        comp_links = CompanionLinks.ensure(comp_raw if comp_raw is not None else lan_raw)
        return cls(
            connection=ConnectionStatus.ensure(data.get("connection")),
            discovered=[DiscoveredMachineSnapshot.ensure(d) for d in (data.get("discovered") or [])],
            machine=MachineTelemetry.ensure(data.get("machine")),
            job=JobProgress.ensure(data.get("job")),
            registered_jobs=[RegisteredJobSummary.ensure(j) for j in (raw_jobs or [])],
            demo=DemoStatus.ensure(data.get("demo")),
            next_tool_change=NextToolChange.ensure(data.get("next_tool_change")),
            scheduled_pause=ScheduledPauseInfo.ensure(data.get("scheduled_pause")),
            segments=[SegmentProgress.ensure(s) for s in (data.get("segments") or [])],
            tools=[ToolStageProgress.ensure(t) for t in (data.get("tools") or [])],
            lan_urls=lan_links,
            companion=comp_links,
            sd_transfer=SdTransferProgress.ensure(data.get("sd_transfer")),
            jog_ok=bool(data.get("jog_ok", False)),
            expected_firmware_version=str(
                data.get("expected_firmware_version") or EXPECTED_FIRMWARE_VERSION
            ),
            companion_clients=[
                CompanionClientInfo.ensure(c) for c in (data.get("companion_clients") or [])
            ],
        )

    @classmethod
    def ensure(cls, status: MonitorStatus | Mapping[str, Any] | None) -> MonitorStatus:
        """Coerce either an existing `MonitorStatus` dataclass or a raw status `Mapping` into `MonitorStatus`."""
        if isinstance(status, cls):
            return status
        if status is None:
            return cls()
        if isinstance(status, Mapping):
            return cls.from_dict(status)
        raise TypeError(f"Expected MonitorStatus or Mapping, got {type(status)!r}")


@dataclass
class NotificationStatus:
    udp_port: int = 8422
    enabled: bool = False
    subnet_broadcast: bool = False
    tracked_clients: int = 0
    client_ttl_sec: float = 1200.0
    max_clients: int = 32
    boot: str = ""
    seq: int = 0
    last_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "udp_port": int(self.udp_port),
            "enabled": bool(self.enabled),
            "subnet_broadcast": bool(self.subnet_broadcast),
            "tracked_clients": int(self.tracked_clients),
            "client_ttl_sec": float(self.client_ttl_sec),
            "max_clients": int(self.max_clients),
            "boot": str(self.boot),
            "seq": int(self.seq),
            "last_reason": str(self.last_reason),
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> NotificationStatus:
        if not data:
            return cls()
        raw_port = data.get("udp_port")
        raw_ttl = data.get("client_ttl_sec")
        raw_max = data.get("max_clients")
        raw_seq = data.get("seq")
        return cls(
            udp_port=int(raw_port) if raw_port is not None else 8422,
            enabled=bool(data.get("enabled", False)),
            subnet_broadcast=bool(data.get("subnet_broadcast", False)),
            tracked_clients=int(data.get("tracked_clients") or 0),
            client_ttl_sec=float(raw_ttl) if raw_ttl is not None else 1200.0,
            max_clients=int(raw_max) if raw_max is not None else 32,
            boot=str(data.get("boot") or ""),
            seq=int(raw_seq) if raw_seq is not None else 0,
            last_reason=str(data.get("last_reason") or ""),
        )

    @classmethod
    def ensure(cls, value: NotificationStatus | Mapping[str, Any] | None) -> NotificationStatus:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected NotificationStatus or Mapping, got {type(value)!r}")


# =============================================================================
# Companion Display Render Context & CrossPoint Plugin Hub v1 Dataclasses
# =============================================================================


@dataclass
class SleepRenderContext:
    dt_now: datetime
    captured_str: str
    captured_time_only: str
    bat: int = -1
    connected: bool = False
    state_up: str = "IDLE"
    waiting_tool: bool = False
    has_upcoming: bool = False
    job_loaded: bool = False
    feed_ov: int = 100
    spindle_ov: int = 100
    job_title: str = "No Job"
    overall_pct: float = 0.0
    pct_int: int = 0
    elapsed_sec: float = 0.0
    rem_job_sec: float = 0.0
    scaled_total_sec: float = 0.0
    tc_wall_str: str = "--:--"
    done_wall_str: str = "--:--"
    next_t_num: Optional[int] = None
    next_t_name: str = "Manual Tool"
    next_op_name: str = "Next Pass"
    rem_swaps: int = 0
    active_tool_full: str = "Active Tool"
    cur_op_clean: str = "No Job"
    header_status: str = "OFFLINE"
    segments: List[SegmentProgress] = field(default_factory=list)
    tools: List[ToolStageProgress] = field(default_factory=list)

    def __getitem__(self, key: str) -> Any:
        if hasattr(self, key) and not key.startswith("_"):
            return getattr(self, key)
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        if hasattr(self, key) and not key.startswith("_"):
            return getattr(self, key)
        return default

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dt_now": self.dt_now,
            "captured_str": self.captured_str,
            "captured_time_only": self.captured_time_only,
            "bat": self.bat,
            "connected": self.connected,
            "state_up": self.state_up,
            "waiting_tool": self.waiting_tool,
            "has_upcoming": self.has_upcoming,
            "job_loaded": self.job_loaded,
            "feed_ov": self.feed_ov,
            "spindle_ov": self.spindle_ov,
            "job_title": self.job_title,
            "overall_pct": self.overall_pct,
            "pct_int": self.pct_int,
            "elapsed_sec": self.elapsed_sec,
            "rem_job_sec": self.rem_job_sec,
            "scaled_total_sec": self.scaled_total_sec,
            "tc_wall_str": self.tc_wall_str,
            "done_wall_str": self.done_wall_str,
            "next_t_num": self.next_t_num,
            "next_t_name": self.next_t_name,
            "next_op_name": self.next_op_name,
            "rem_swaps": self.rem_swaps,
            "active_tool_full": self.active_tool_full,
            "cur_op_clean": self.cur_op_clean,
            "header_status": self.header_status,
            "segments": [s.to_dict() for s in self.segments],
            "tools": [t.to_dict() for t in self.tools],
        }


def _normalize_hub_csv_str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    if isinstance(val, str):
        parts = [part.strip() for part in val.split(",") if part.strip()]
        return ",".join(parts) if parts else default
    if isinstance(val, Sequence) and not isinstance(val, (bytes, bytearray)):
        parts = [str(item).strip() for item in val if item is not None and str(item).strip()]
        return ",".join(parts) if parts else default
    cleaned = str(val).strip()
    return cleaned or default


@dataclass
class PluginHubCompatibility:
    firmware_family: str = "crosspoint"
    plugin_api_min: int = 1
    requires: Optional[str] = None

    def __post_init__(self) -> None:
        self.firmware_family = _normalize_hub_csv_str(self.firmware_family, default="crosspoint")
        self.plugin_api_min = max(1, int(self.plugin_api_min))
        if self.requires is not None:
            norm_req = _normalize_hub_csv_str(self.requires, default="")
            self.requires = norm_req or None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "firmware_family": str(self.firmware_family),
            "plugin_api_min": int(self.plugin_api_min),
        }
        if self.requires:
            out["requires"] = str(self.requires)
        return out

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> PluginHubCompatibility:
        if not data:
            return cls()
        raw_min = data.get("plugin_api_min")
        raw_req = data.get("requires")
        return cls(
            firmware_family=_normalize_hub_csv_str(data.get("firmware_family"), default="crosspoint"),
            plugin_api_min=int(raw_min) if raw_min is not None else 1,
            requires=_normalize_hub_csv_str(raw_req, default="") or None if raw_req is not None else None,
        )

    @classmethod
    def ensure(
        cls, value: PluginHubCompatibility | Mapping[str, Any] | None
    ) -> PluginHubCompatibility:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected PluginHubCompatibility or Mapping, got {type(value)!r}")


@dataclass
class PluginHubDetails:
    url: str = ""
    format: str = "html"

    def to_dict(self) -> Dict[str, str]:
        return {
            "url": self.url,
            "format": self.format,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> PluginHubDetails:
        if not data:
            return cls()
        return cls(
            url=str(data.get("url") or ""),
            format=str(data.get("format") or "html"),
        )

    @classmethod
    def ensure(cls, value: PluginHubDetails | Mapping[str, Any] | None) -> PluginHubDetails:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected PluginHubDetails or Mapping, got {type(value)!r}")


@dataclass
class PluginHubEntry:
    name: str = "z1-monitor"
    title: str = "Makera Z1 CNC Monitor"
    description: str = ""
    author: str = "CoinCAM"
    version: str = "1.2.0"
    base: str = ""
    files: List[str] = field(default_factory=list)
    compatibility: Optional[PluginHubCompatibility] = field(default_factory=PluginHubCompatibility)
    details: Optional[PluginHubDetails] = None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "author": self.author,
            "version": self.version,
            "base": self.base,
            "files": list(self.files),
        }
        if self.compatibility is not None:
            out["compatibility"] = self.compatibility.to_dict()
        if self.details is not None:
            out["details"] = self.details.to_dict()
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PluginHubEntry:
        raw_compat = data.get("compatibility")
        raw_details = data.get("details")
        raw_files = data.get("files") or []
        return cls(
            name=str(data.get("name") or "z1-monitor"),
            title=str(data.get("title") or "Makera Z1 CNC Monitor"),
            description=str(data.get("description") or ""),
            author=str(data.get("author") or "CoinCAM"),
            version=str(data.get("version") or "1.2.0"),
            base=str(data.get("base") or ""),
            files=[str(f) for f in raw_files],
            compatibility=PluginHubCompatibility.ensure(raw_compat) if raw_compat is not None else None,
            details=PluginHubDetails.ensure(raw_details) if raw_details is not None else None,
        )

    @classmethod
    def ensure(cls, value: PluginHubEntry | Mapping[str, Any]) -> PluginHubEntry:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected PluginHubEntry or Mapping, got {type(value)!r}")


@dataclass
class PluginHubCatalog:
    name: str = "CoinCAM Local Plugin Hub"
    schema_version: int = 1
    generated_at: str = ""
    plugins: List[PluginHubEntry] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "schema_version": int(self.schema_version),
            "generated_at": self.generated_at,
            "plugins": [p.to_dict() for p in self.plugins],
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> PluginHubCatalog:
        if not data:
            return cls()
        raw_ver = data.get("schema_version")
        return cls(
            name=str(data.get("name") or "CoinCAM Local Plugin Hub"),
            schema_version=int(raw_ver) if raw_ver is not None else 1,
            generated_at=str(data.get("generated_at") or ""),
            plugins=[PluginHubEntry.ensure(p) for p in (data.get("plugins") or [])],
        )

    @classmethod
    def ensure(cls, value: PluginHubCatalog | Mapping[str, Any] | None) -> PluginHubCatalog:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls.from_dict(value)
        raise TypeError(f"Expected PluginHubCatalog or Mapping, got {type(value)!r}")


__all__ = [
    "CompanionLinks",
    "ConnectionStatus",
    "DemoStatus",
    "DiscoveredMachineSnapshot",
    "JobProgress",
    "MachineTelemetry",
    "MonitorStatus",
    "NextToolChange",
    "NotificationStatus",
    "PluginHubCatalog",
    "PluginHubCompatibility",
    "PluginHubDetails",
    "PluginHubEntry",
    "RegisteredJobSummary",
    "ScheduledPauseInfo",
    "SdJobVerification",
    "SdTransferProgress",
    "SegmentProgress",
    "SleepRenderContext",
    "TimelineEvaluation",
    "ToolStageProgress",
    "collapse_segments_to_tool_stages",
]
