from __future__ import annotations

from collections.abc import Mapping
import datetime as dt
import hashlib
import html
import io
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import zipfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ..core.models import (
    JobProgress,
    MachineTelemetry,
    MonitorStatus,
    PluginHubCatalog,
    PluginHubCompatibility,
    PluginHubDetails,
    PluginHubEntry,
    SegmentProgress,
    ToolStageProgress,
)
from ..core.protocol import Z1TransferError, Z1TransferRejectedError
from ..core.router import _call_detect_lan_ip as _core_detect_lan_ip, resolve_lan_base_url, resolve_lan_host_and_port
from ..core.service import MONITOR_SERVICE, MonitorService, detect_lan_ip

_ORIG_DETECT_LAN_IP = detect_lan_ip


def _call_detect_lan_ip() -> str:
    if callable(detect_lan_ip) and detect_lan_ip is not _ORIG_DETECT_LAN_IP:
        return str(detect_lan_ip())
    return _core_detect_lan_ip()
from .xteink_eink import (
    encode_1bit_bmp_bytes,
    encode_1bit_png_bytes,
    format_duration_clock,
    format_wall_clock_time,
    normalize_sleep_orient,
    render_sleep_screen_1bit,
)

CROSSPOINT_PLUGIN_DIR: Path = (
    Path(__file__).resolve().parents[2] / "devices" / "xteink_crosspoint_plugin"
)

logger = logging.getLogger(__name__)
_PLUGIN_VERSION_SYNC_LOCK = threading.Lock()
_PLUGIN_HUB_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_PLUGIN_HUB_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_FORBIDDEN_HUB_FILENAMES = frozenset({"token.json", "token~1.jso", "config~1.jso"})


def _build_crosspoint_config_json_bytes(plugin_dir: Path, lan_host: str, lan_port: int) -> bytes:
    """
    Build a dynamic CrossPoint `config.json` payload (`<= 2 KB`, `> 0` bytes, trailing `\\n`,
    strictly `str`/`int` values only) pre-populated with Z1 Monitor's numeric LAN IPv4 & port.
    """
    base_cfg: Dict[str, Any] = {
        "host": str(lan_host),
        "port": int(lan_port),
        "orient": "landscape",
        "fmt": "12h",
    }
    cfg_src_path = plugin_dir / "config.json"
    if cfg_src_path.is_file():
        try:
            loaded = json.loads(cfg_src_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for k, v in loaded.items():
                    if k in ("host", "port"):
                        continue
                    if type(v) in (str, int):
                        base_cfg[k] = v
                if base_cfg.get("orient") not in ("landscape", "landscape_ccw", "portrait"):
                    base_cfg["orient"] = "landscape"
                if base_cfg.get("fmt") not in ("12h", "24h"):
                    base_cfg["fmt"] = "12h"
        except Exception:
            pass

    base_cfg["host"] = str(lan_host)
    base_cfg["port"] = int(lan_port)

    # Strictly strings and integers only (PluginHttp::variantToString ignores booleans/floats)
    sanitized_cfg = {k: v for k, v in base_cfg.items() if type(v) in (str, int)}
    cfg_payload = (json.dumps(sanitized_cfg, indent=2) + "\n").encode("utf-8")
    if len(cfg_payload) == 0 or len(cfg_payload) > 2048:
        raise ValueError(
            f"Generated CrossPoint config.json size ({len(cfg_payload)} B) outside 1..2048 B limit"
        )
    return cfg_payload


def _parse_semver_tuple(ver: str) -> Tuple[int, int, int]:
    if not isinstance(ver, str) or not _PLUGIN_HUB_VERSION_RE.match(ver):
        raise ValueError(
            f"Invalid CrossPoint plugin version {ver!r} (expected strict MAJOR.MINOR.PATCH)"
        )
    major_s, minor_s, patch_s = ver.split(".")
    return (int(major_s), int(minor_s), int(patch_s))


def _atomic_write_utf8(target_path: Path, content: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    payload = content.encode("utf-8")
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(target_path.parent),
            prefix=f".{target_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fp:
            tmp_path = Path(fp.name)
            fp.write(payload)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _is_safe_hub_relpath(rel: str, plugin_name: str) -> bool:
    if not isinstance(rel, str) or not (1 <= len(rel) <= 180):
        return False
    if rel != rel.strip():
        return False
    if rel.startswith(("/", "\\", ".")) or rel.endswith(("/", ".", " ")):
        return False
    if "\\" in rel or "\x00" in rel:
        return False
    if rel.lower().startswith(f"{plugin_name.lower()}.crosspoint-plugin/"):
        return False
    parts = rel.split("/")
    for seg in parts:
        if not seg or seg in (".", "..") or seg != seg.strip():
            return False
        if seg.startswith(".") or seg.endswith((".", " ")):
            return False
        seg_low = seg.lower()
        if seg_low in _FORBIDDEN_HUB_FILENAMES:
            return False
    return True


def _read_and_validate_manifest_raw(
    plugin_dir: Path,
) -> Tuple[Path, Dict[str, Any], Dict[str, Any]]:
    root_dir = Path(plugin_dir).resolve()
    manifest_path = root_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing CrossPoint plugin manifest: {manifest_path}")
    raw_bytes = manifest_path.read_bytes()
    if len(raw_bytes) == 0:
        raise ValueError("CrossPoint manifest.json is empty")
    try:
        doc = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Invalid JSON in CrossPoint manifest.json: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError("CrossPoint manifest.json root must be a JSON object")

    name = doc.get("name")
    if not isinstance(name, str) or not _PLUGIN_HUB_NAME_RE.match(name) or len(name.encode("utf-8")) >= 24:
        raise ValueError(f"Invalid CrossPoint plugin name: {name!r}")

    title = str(doc.get("title") or "").strip()
    if not title:
        raise ValueError("CrossPoint manifest.json requires a non-empty 'title'")

    version = doc.get("version")
    if not isinstance(version, str) or not _PLUGIN_HUB_VERSION_RE.match(version):
        raise ValueError(
            f"Invalid CrossPoint plugin version {version!r} (expected strict MAJOR.MINOR.PATCH)"
        )

    raw_files = doc.get("files")
    if not isinstance(raw_files, list) or not (1 <= len(raw_files) <= 64):
        raise ValueError("CrossPoint manifest.json 'files' must be a non-empty list (1..64 items)")

    validated_files: List[str] = []
    seen_fat_keys: set[str] = set()
    for item in raw_files:
        if not isinstance(item, str) or not _is_safe_hub_relpath(item, name):
            raise ValueError(f"Unsafe or invalid plugin file path in manifest.json: {item!r}")
        fat_key = item.lower()
        if fat_key in seen_fat_keys:
            raise ValueError(f"Duplicate file entry in manifest.json: {item!r}")
        seen_fat_keys.add(fat_key)

        fpath = (root_dir / item).resolve()
        try:
            fpath.relative_to(root_dir)
        except ValueError as exc:
            raise ValueError(f"Plugin file escapes plugin directory: {item!r}") from exc
        if not fpath.is_file():
            raise FileNotFoundError(f"Missing CrossPoint plugin file listed in manifest.json: {fpath}")
        if fpath.stat().st_size <= 0:
            raise ValueError(f"CrossPoint plugin file is 0 bytes: {fpath}")
        validated_files.append(item)

    if "manifest.json" not in validated_files:
        raise ValueError("CrossPoint manifest.json 'files' must include 'manifest.json'")
    if "device.json" not in validated_files and "plugin.js" not in validated_files:
        raise ValueError(
            "CrossPoint manifest.json 'files' must include at least one of 'device.json' or 'plugin.js'"
        )

    raw_compat = doc.get("compatibility")
    compat = (
        PluginHubCompatibility.ensure(raw_compat)
        if isinstance(raw_compat, Mapping)
        else PluginHubCompatibility()
    )

    description = str(doc.get("description") or "").strip()
    author = str(doc.get("author") or "ChanSmith").strip() or "ChanSmith"

    validated = {
        "name": name,
        "title": title,
        "description": description,
        "author": author,
        "version": version,
        "files": validated_files,
        "compatibility": compat,
    }
    return root_dir, doc, validated


def _compute_validated_plugin_content_sha256(
    root_dir: Path,
    doc: Mapping[str, Any],
    validated_files: List[str],
) -> str:
    hasher = hashlib.sha256()
    manifest_without_version = json.dumps(
        {k: v for k, v in doc.items() if k != "version"},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    hasher.update(b"manifest.json\x00")
    hasher.update(f"{len(manifest_without_version)}\x00".encode("ascii"))
    hasher.update(manifest_without_version)
    hasher.update(b"\x00")

    for rel_name in sorted(f for f in validated_files if f != "manifest.json"):
        fpath = (root_dir / rel_name).resolve()
        raw_bytes = fpath.read_bytes()
        rel_bytes = rel_name.encode("utf-8")
        hasher.update(b"file\x00")
        hasher.update(f"{len(rel_bytes)}\x00".encode("ascii"))
        hasher.update(rel_bytes)
        hasher.update(b"\x00")
        hasher.update(f"{len(raw_bytes)}\x00".encode("ascii"))
        hasher.update(raw_bytes)
        hasher.update(b"\x00")

    return hasher.hexdigest()


def compute_crosspoint_plugin_content_sha256(plugin_dir: Path) -> str:
    """
    Compute a deterministic SHA-256 digest of `plugin_dir` covering `manifest.json`
    (excluding `"version"`) and every other relative file listed in `manifest["files"]`
    in sorted order (hashing both relative filename and exact raw file bytes).
    """
    root_dir, doc, validated = _read_and_validate_manifest_raw(Path(plugin_dir))
    return _compute_validated_plugin_content_sha256(root_dir, doc, validated["files"])


def sync_crosspoint_plugin_version(
    plugin_dir: Path,
    state_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Thread-safe content-hash patch version sync for a CrossPoint plugin directory.
    Automatically increments `MAJOR.MINOR.PATCH -> MAJOR.MINOR.(PATCH + 1)` when any
    plugin file changes without a manual version bump, while respecting manual minor/major/patch
    edits in `manifest.json`.
    """
    with _PLUGIN_VERSION_SYNC_LOCK:
        root_dir, doc, validated = _read_and_validate_manifest_raw(Path(plugin_dir))
        resolved_state_path = (
            Path(state_path).resolve()
            if state_path is not None
            else (root_dir / ".version_state.json")
        )
        name = validated["name"]
        current_version = validated["version"]
        cur_tuple = _parse_semver_tuple(current_version)
        current_sha256 = _compute_validated_plugin_content_sha256(
            root_dir, doc, validated["files"]
        )

        recorded_version: Optional[str] = None
        recorded_sha256: Optional[str] = None
        if resolved_state_path.is_file():
            try:
                raw_state = json.loads(resolved_state_path.read_text(encoding="utf-8"))
                if isinstance(raw_state, dict) and raw_state.get("plugin") == name:
                    rv = raw_state.get("version")
                    rs = raw_state.get("content_sha256")
                    if (
                        isinstance(rv, str)
                        and _PLUGIN_HUB_VERSION_RE.match(rv)
                        and isinstance(rs, str)
                        and _SHA256_HEX_RE.match(rs.lower())
                    ):
                        recorded_version = rv
                        recorded_sha256 = rs.lower()
            except (OSError, ValueError, TypeError):
                recorded_version = None
                recorded_sha256 = None

        # Case 1: No valid state file on disk yet -> seed baseline without bumping
        if recorded_version is None or recorded_sha256 is None:
            state_payload = {
                "plugin": name,
                "version": current_version,
                "content_sha256": current_sha256,
            }
            _atomic_write_utf8(
                resolved_state_path,
                json.dumps(state_payload, indent=2, ensure_ascii=False) + "\n",
            )
            return {
                "bumped": False,
                "previous_version": current_version,
                "version": current_version,
                "content_sha256": current_sha256,
            }

        rec_tuple = _parse_semver_tuple(recorded_version)

        # Case 2: Unchanged content & version -> pure no-op (zero disk writes)
        if current_sha256 == recorded_sha256 and cur_tuple == rec_tuple:
            return {
                "bumped": False,
                "previous_version": recorded_version,
                "version": current_version,
                "content_sha256": current_sha256,
            }

        # Case 3: User manually bumped manifest.json["version"] -> respect manual version
        if cur_tuple > rec_tuple:
            state_payload = {
                "plugin": name,
                "version": current_version,
                "content_sha256": current_sha256,
            }
            _atomic_write_utf8(
                resolved_state_path,
                json.dumps(state_payload, indent=2, ensure_ascii=False) + "\n",
            )
            return {
                "bumped": False,
                "previous_version": recorded_version,
                "version": current_version,
                "content_sha256": current_sha256,
            }

        # Case 4: Content changed without a version bump -> auto-increment patch version
        if current_sha256 != recorded_sha256 and cur_tuple <= rec_tuple:
            base_major, base_minor, base_patch = max(cur_tuple, rec_tuple)
            new_version = f"{base_major}.{base_minor}.{base_patch + 1}"
            doc["version"] = new_version
            manifest_path = root_dir / "manifest.json"
            _atomic_write_utf8(
                manifest_path,
                json.dumps(doc, indent=2, ensure_ascii=False) + "\n",
            )
            state_payload = {
                "plugin": name,
                "version": new_version,
                "content_sha256": current_sha256,
            }
            _atomic_write_utf8(
                resolved_state_path,
                json.dumps(state_payload, indent=2, ensure_ascii=False) + "\n",
            )
            logger.info(
                "Auto-bumped CrossPoint plugin '%s' patch version (%s -> %s, content_sha256=%s)",
                name,
                recorded_version,
                new_version,
                current_sha256[:12],
            )
            return {
                "bumped": True,
                "previous_version": current_version,
                "version": new_version,
                "content_sha256": current_sha256,
            }

        # Case 5: Content unchanged & user intentionally downgraded/reset manifest.json["version"]
        state_payload = {
            "plugin": name,
            "version": current_version,
            "content_sha256": current_sha256,
        }
        _atomic_write_utf8(
            resolved_state_path,
            json.dumps(state_payload, indent=2, ensure_ascii=False) + "\n",
        )
        return {
            "bumped": False,
            "previous_version": recorded_version,
            "version": current_version,
            "content_sha256": current_sha256,
        }


def _load_validated_crosspoint_manifest(plugin_dir: Path) -> Dict[str, Any]:
    _, _, validated = _read_and_validate_manifest_raw(plugin_dir)
    sync_res = sync_crosspoint_plugin_version(plugin_dir)
    validated["version"] = sync_res["version"]
    return validated


def _build_crosspoint_plugin_zip_bytes(plugin_dir: Path, lan_host: str, lan_port: int) -> bytes:
    """
    Build an in-memory `.zip` archive with root folder `z1-monitor/` (10 bytes <= 23-byte
    CrossPoint event-plugin limit) and `config.json` pre-populated with detected LAN IPv4 & port.
    Reads all plugin assets dynamically from `plugin_dir` on every request and syncs patch version.
    """
    root_dir, _, validated = _read_and_validate_manifest_raw(plugin_dir)
    sync_crosspoint_plugin_version(root_dir)
    plugin_name = validated["name"]
    plugin_files = list(validated["files"])

    cfg_payload = _build_crosspoint_config_json_bytes(
        root_dir, lan_host=lan_host, lan_port=lan_port
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname in plugin_files:
            arcname = f"{plugin_name}/{fname}"
            if fname == "config.json":
                zf.writestr(arcname, cfg_payload)
            else:
                fpath = root_dir / fname
                if not fpath.is_file():
                    raise FileNotFoundError(f"Missing CrossPoint plugin asset: {fpath}")
                zf.writestr(arcname, fpath.read_bytes())
    return buf.getvalue()


def _build_crosspoint_plugin_hub_catalog(plugin_dir: Path, base_url: str) -> PluginHubCatalog:
    """
    Build a CrossPoint Plugin Hub v1 catalog (`schema_version: 1`) fresh from `plugin_dir` on disk.
    """
    validated = _load_validated_crosspoint_manifest(plugin_dir)
    root = str(base_url or "").strip().rstrip("/")
    if not root:
        root = f"http://{_call_detect_lan_ip()}:8421"
    plugin_name = validated["name"]
    plugin_base = f"{root}/api/monitor/crosspoint/hub/plugins/{plugin_name}/"
    details_url = f"{plugin_base}details.html"
    generated_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    entry = PluginHubEntry(
        name=plugin_name,
        title=validated["title"],
        description=validated["description"],
        author=validated["author"],
        version=validated["version"],
        base=plugin_base,
        files=list(validated["files"]),
        compatibility=validated["compatibility"],
        details=PluginHubDetails(url=details_url, format="html"),
    )
    return PluginHubCatalog(
        name="Z1 Monitor Local Plugin Hub",
        schema_version=1,
        generated_at=generated_at,
        plugins=[entry],
    )


def _build_crosspoint_plugin_hub_details_html(plugin_dir: Path) -> str:
    validated = _load_validated_crosspoint_manifest(plugin_dir)
    compat: PluginHubCompatibility = validated["compatibility"]
    files_li = "".join(f"<li><code>{html.escape(f)}</code></li>" for f in validated["files"])
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(validated['title'])}</title></head><body>"
        f"<h1>{html.escape(validated['title'])}</h1>"
        f"<p><b>Plugin ID:</b> <code>{html.escape(validated['name'])}</code> | "
        f"<b>Version:</b> {html.escape(validated['version'])} | "
        f"<b>Author:</b> {html.escape(validated['author'])}</p>"
        f"<p>{html.escape(validated['description'])}</p>"
        f"<p><b>Compatibility:</b> {html.escape(compat.firmware_family)} "
        f"(Plugin API &ge; {compat.plugin_api_min})</p>"
        "<h3>Included Files</h3>"
        f"<ul>{files_li}</ul>"
        "<p>First install pre-populates <code>config.json</code> with Z1 Monitor's LAN IPv4 address "
        "and port; subsequent updates preserve your existing SD <code>config.json</code>.</p>"
        "</body></html>"
    )


def _hub_asset_media_type(filename: str) -> str:
    low = filename.lower()
    if low.endswith(".json"):
        return "application/json"
    if low.endswith(".js") or low.endswith(".mjs"):
        return "application/javascript; charset=utf-8"
    if low.endswith(".md"):
        return "text/markdown; charset=utf-8"
    if low.endswith(".html") or low.endswith(".htm"):
        return "text/html; charset=utf-8"
    if low.endswith(".css"):
        return "text/css; charset=utf-8"
    return "text/plain; charset=utf-8"


def _parse_optional_bat(raw_bat: Optional[str]) -> int:
    """Safely parse optional battery `%` query param (`0..100`), returning `-1` when absent/invalid."""
    if raw_bat is None:
        return -1
    txt = str(raw_bat).strip()
    if not txt:
        return -1
    try:
        val = int(round(float(txt)))
    except (ValueError, TypeError):
        return -1
    return val if 0 <= val <= 100 else -1


TimedProgressItem = JobProgress | SegmentProgress | ToolStageProgress | Mapping[str, Any]


def _extract_scaled_remaining_sec(job_or_segment: TimedProgressItem) -> Optional[float]:
    if isinstance(job_or_segment, Mapping):
        raw = job_or_segment.get("scaled_remaining_sec")
        return float(raw) if raw is not None else None
    return job_or_segment.scaled_remaining_sec


def _format_finish_time(
    job_or_segment: TimedProgressItem,
    dt_now: Optional[dt.datetime] = None,
) -> str:
    rem = _extract_scaled_remaining_sec(job_or_segment)
    if rem is None:
        return "--:--"
    base_dt = dt_now if dt_now is not None else dt.datetime.now().astimezone()
    end_time = base_dt + dt.timedelta(seconds=max(0.0, float(rem)))
    return format_wall_clock_time(end_time)


def _format_remaining_duration(job_or_segment: TimedProgressItem) -> str:
    rem = _extract_scaled_remaining_sec(job_or_segment)
    if rem is None:
        return "--:--"
    return format_duration_clock(rem)


def _format_elapsed_duration(mach: MachineTelemetry | Mapping[str, Any]) -> str:
    elap = mach.get("elapsed_sec") if isinstance(mach, Mapping) else mach.elapsed_sec
    if elap is None:
        return "--:--"
    return format_duration_clock(elap)


_M6_JARGON_RE = re.compile(r"\bM6\b", re.IGNORECASE)


def _sanitize_no_m6(text: str) -> str:
    return _M6_JARGON_RE.sub("Tool Change", str(text or ""))


def _format_crosspoint_transfer_bytes(done_bytes: int, total_bytes: int) -> str:
    done = max(0, int(done_bytes or 0))
    total = max(0, int(total_bytes or 0))
    if total >= 1024 * 1024:
        return f"{done / (1024.0 * 1024.0):.1f}/{total / (1024.0 * 1024.0):.1f} MB"
    if total >= 1024:
        return f"{done / 1024.0:.0f}/{total / 1024.0:.0f} KB"
    if total > 0:
        return f"{done}/{total} B"
    if done >= 1024 * 1024:
        return f"{done / (1024.0 * 1024.0):.1f} MB"
    if done >= 1024:
        return f"{done / 1024.0:.0f} KB"
    if done > 0:
        return f"{done} B"
    return ""


def _resolve_transfer_display_name(sd_xfer: Any, fallback: str = "CNC file") -> str:
    raw = str(getattr(sd_xfer, "filename", None) or getattr(sd_xfer, "sd_path", None) or "").strip()
    if raw:
        raw = raw.replace("\\", "/").split("/")[-1].strip()
    return _sanitize_no_m6(raw or fallback)


def _build_crosspoint_catalog(
    status: MonitorStatus | Mapping[str, Any],
    request_base: str,
    dt_now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    st_model = MonitorStatus.ensure(status)
    conn = st_model.connection
    mach = st_model.machine
    job = st_model.job
    ntc = st_model.next_tool_change
    segs = st_model.segments
    sd_xfer = st_model.sd_transfer
    job_title = job.title or job.filename or "Idle"

    resolved_now = dt_now if dt_now is not None else dt.datetime.now().astimezone()
    generated_str = format_wall_clock_time(resolved_now)
    job_elapsed = _format_elapsed_duration(mach)
    job_remaining = _format_remaining_duration(job)
    job_finish = _format_finish_time(job, dt_now=resolved_now)

    detail_url = f"{request_base}/api/monitor/crosspoint/detail"
    items: List[Dict[str, Any]] = []

    # Row 1: Primary Tool-Change Countdown / Alert
    if ntc.waiting_now or mach.state.lower() == "tool":
        t_num = ntc.next_tool_number
        t_lbl = f"T{t_num}" if t_num is not None else "Tool"
        items.append(
            {
                "id": "tool-alert",
                "title": f"[ALERT] INSERT {t_lbl} NOW!",
                "author": ntc.next_tool_name or t_lbl,
                "description": (
                    f"Paused at Tool Change for {ntc.next_op_name or 'next pass'}. "
                    f"Swap tool & resume. (Generated {generated_str})"
                ),
                "details_url": detail_url,
                "details_format": "html",
                "download_url": f"{detail_url}?item=tool-alert&fetch=1",
            }
        )
    elif ntc.has_upcoming:
        eta_sec = max(0.0, float(ntc.eta_sec or 0.0))
        eta = format_duration_clock(eta_sec)
        tc_wall = format_wall_clock_time(resolved_now + dt.timedelta(seconds=eta_sec))
        t_num = ntc.next_tool_number
        swaps = ntc.remaining_tool_changes
        items.append(
            {
                "id": "next-tool",
                "title": f"Next Tool Swap at {tc_wall} (in {eta}) -> T{t_num}",
                "author": f"{ntc.next_tool_name or ''} ({swaps} swap{'s' if swaps != 1 else ''} left)",
                "description": f"Upcoming pass: {ntc.next_op_name or ''} | Generated {generated_str}",
                "details_url": detail_url,
                "details_format": "html",
                "download_url": f"{detail_url}?item=next-tool&fetch=1",
            }
        )
    else:
        active_tool_desc = (
            (job.active_tool_name or f"Active T{mach.active_tool}")
            if mach.active_tool >= 0
            else "No tool swaps left"
        )
        items.append(
            {
                "id": "final-tool",
                "title": f"Final Tool Active - Finish at {job_finish}",
                "author": active_tool_desc,
                "description": f"Current: {job.current_op_name or job_title} | Generated {generated_str}",
                "details_url": detail_url,
                "details_format": "html",
                "download_url": f"{detail_url}?item=final-tool&fetch=1",
            }
        )

    # Row 2: Machine State & Overrides
    mode_tag = conn.mode.upper()
    feed_ov = int(round(mach.feed_override_pct or 100.0))
    spindle_ov = int(round(mach.spindle_override_pct or 100.0))
    items.append(
        {
            "id": "machine-telemetry",
            "title": f"State: {mach.state} ({mode_tag}) | {job.overall_pct:.1f}%",
            "author": f"Feed {feed_ov}% | Speed {spindle_ov}%",
            "description": (
                f"Elapsed {job_elapsed} | "
                f"Remaining {job_remaining} | "
                f"Finish at {job_finish} | "
                f"Generated {generated_str}"
            ),
            "details_url": detail_url,
            "details_format": "html",
            "download_url": f"{detail_url}?item=machine-telemetry&fetch=1",
        }
    )

    # Row 3: Force Reload .NC Action / Live Bidirectional SD Transfer Status
    target_fname = (mach.sd_filename or (job.filename if job.loaded else "") or "").strip()
    source_lbl = _sanitize_no_m6(str(job.source or "none"))
    reload_author = "Press Fetch to re-download .nc from machine"
    if sd_xfer.active:
        xfer_fname = _resolve_transfer_display_name(sd_xfer, fallback="CNC file")
        is_upload = str(sd_xfer.direction or "").strip().lower() == "upload"
        xfer_stage = str(sd_xfer.stage or "").strip().lower()
        bytes_txt = _format_crosspoint_transfer_bytes(sd_xfer.bytes_downloaded, sd_xfer.bytes_total)
        bytes_part = f" ({bytes_txt})" if bytes_txt else ""
        if is_upload:
            if xfer_stage == "checking_md5":
                reload_title = f"[CHECKING MD5] {xfer_fname}"
                reload_author = "Checking MD5 on Makera Z1 SD card"
                reload_desc = (
                    f"Source: {source_lbl} | Checking MD5 for {xfer_fname} on CNC SD"
                    f"{bytes_part} (Generated {generated_str})"
                )
            elif xfer_stage == "starting":
                reload_title = f"[STARTING] {xfer_fname}"
                reload_author = "Starting uploaded job on Makera Z1"
                reload_desc = (
                    f"Source: {source_lbl} | Starting job {xfer_fname} on CNC SD"
                    f"{bytes_part} (Generated {generated_str})"
                )
            else:
                reload_title = f"[UPLOADING {sd_xfer.pct:.0f}%] {xfer_fname}"
                reload_author = "Uploading .nc file to Makera Z1 SD card"
                reload_desc = (
                    f"Source: {source_lbl} | Uploading {sd_xfer.done_blocks}/{sd_xfer.total_blocks} blocks "
                    f"({sd_xfer.pct:.0f}%){bytes_part} to CNC SD (Generated {generated_str})"
                )
        else:
            reload_title = f"[SYNCING {sd_xfer.pct:.0f}%] Reloading {xfer_fname}"
            reload_desc = (
                f"Source: {source_lbl} | Downloading {sd_xfer.done_blocks}/{sd_xfer.total_blocks} blocks "
                f"({sd_xfer.pct:.0f}%){bytes_part} from CNC SD (Generated {generated_str})"
            )
    elif target_fname:
        reload_title = f"[ACTION] Force Reload .NC ({_sanitize_no_m6(target_fname)})"
        reload_desc = (
            f"Source: {source_lbl} | Select & press Fetch to pull fresh .nc from CNC SD "
            f"(Generated {generated_str})"
        )
    else:
        reload_title = "[ACTION] Force Reload .NC from CNC"
        reload_desc = (
            f"Source: {source_lbl} | Select & press Fetch to pull fresh .nc from CNC SD "
            f"(Generated {generated_str})"
        )
    items.append(
        {
            "id": "force-reload-nc",
            "title": reload_title,
            "author": reload_author,
            "description": reload_desc,
            "details_url": f"{detail_url}?item=force-reload-nc",
            "details_format": "html",
            "download_url": f"{detail_url}?item=force-reload-nc&fetch=1",
        }
    )

    # Rows 4..N: Operation Timeline Passes
    for seg in segs[:12]:
        st = seg.status
        prefix = (
            "[DONE]"
            if st == "completed"
            else ("[TOOL!]" if st == "waiting_tool" else ("[NOW]" if st == "active" else "[NEXT]"))
        )
        t_str = f"T{seg.tool_number}" if seg.tool_number is not None else "--"
        if st == "completed":
            description = "Done"
        else:
            description = (
                f"Remaining: {_format_remaining_duration(seg)} | "
                f"Finish: {_format_finish_time(seg, dt_now=resolved_now)} | "
                f"{seg.progress_pct:.0f}% complete (Generated {generated_str})"
            )
        op_id = f"op-{seg.index}"
        items.append(
            {
                "id": op_id,
                "title": f"{prefix} {seg.name}",
                "author": f"{t_str} - {seg.tool_name}",
                "description": description,
                "details_url": detail_url,
                "details_format": "html",
                "download_url": f"{detail_url}?item={op_id}&fetch=1",
            }
        )

    return {
        "title": "Makera Z1 Live Monitor",
        "items": items,
    }


def _build_crosspoint_detail_html(
    status: MonitorStatus | Mapping[str, Any],
    notice_html: str = "",
    *,
    notice: Optional[Tuple[str, str]] = None,
    dt_now: Optional[dt.datetime] = None,
) -> str:
    st_model = MonitorStatus.ensure(status)
    conn = st_model.connection
    mach = st_model.machine
    job = st_model.job
    ntc = st_model.next_tool_change
    segs = st_model.segments
    tools = st_model.tools
    sd_xfer = st_model.sd_transfer
    wpos = mach.wpos
    job_title = job.title or job.filename or mach.sd_filename or "None"

    resolved_now = dt_now if dt_now is not None else dt.datetime.now().astimezone()
    generated_str = format_wall_clock_time(resolved_now)
    job_elapsed = _format_elapsed_duration(mach)
    job_remaining = _format_remaining_duration(job)
    job_finish = _format_finish_time(job, dt_now=resolved_now)

    if notice is not None and not notice_html:
        n_heading, n_body = notice
        notice_block = (
            f"<h2>{html.escape(_sanitize_no_m6(n_heading))}</h2>"
            f"<p>{html.escape(_sanitize_no_m6(n_body))}</p><hr>"
        )
    elif notice_html:
        cleaned_notice = _sanitize_no_m6(notice_html)
        notice_block = (
            cleaned_notice if cleaned_notice.rstrip().endswith("<hr>") else f"{cleaned_notice}<hr>"
        )
    else:
        notice_block = ""

    if ntc.waiting_now or mach.state.lower() == "tool":
        hero = (
            f"<h2>! TOOL CHANGE REQUIRED !</h2>"
            f"<p><b>Insert T{ntc.next_tool_number}:</b> {html.escape(ntc.next_tool_name or '')}<br>"
            f"<b>Next Pass:</b> {html.escape(ntc.next_op_name or '')} "
            f"(Generated {html.escape(generated_str)})</p>"
        )
    elif ntc.has_upcoming:
        eta_sec = max(0.0, float(ntc.eta_sec or 0.0))
        tc_wall = format_wall_clock_time(resolved_now + dt.timedelta(seconds=eta_sec))
        hero = (
            f"<h2>Next Tool Change at {html.escape(tc_wall)} (in {format_duration_clock(eta_sec)})</h2>"
            f"<p><b>Next Tool:</b> T{ntc.next_tool_number} — {html.escape(ntc.next_tool_name or '')}<br>"
            f"<b>Upcoming Pass:</b> {html.escape(ntc.next_op_name or '')} "
            f"({ntc.remaining_tool_changes} swap(s) remaining | Generated {html.escape(generated_str)})</p>"
        )
    else:
        hero = (
            f"<h2>Final Tool Active — Finish at {html.escape(job_finish)}</h2>"
            f"<p>Active Tool: {html.escape(job.active_tool_name or 'Final Tool')} "
            f"(Generated {html.escape(generated_str)})</p>"
        )

    tool_rows_html = []
    for t_entry in tools:
        t_st = (t_entry.status or "upcoming").upper()
        if t_entry.status == "completed":
            t_rem_info = "DONE"
        else:
            t_rem_s = format_duration_clock(t_entry.scaled_remaining_sec)
            t_fin_s = _format_finish_time(t_entry, dt_now=resolved_now)
            t_rem_info = f"left {t_rem_s}, finish {t_fin_s}, as of {generated_str}"
        tool_rows_html.append(
            f"<li><b>[{t_st}]</b> T{t_entry.tool_number} — "
            f"{html.escape(t_entry.tool_name or '')} ({html.escape(t_rem_info)})</li>"
        )
    tools_block = (
        f"<h3>Ordered Tool Sheet</h3><ol>{''.join(tool_rows_html)}</ol><hr>"
        if tool_rows_html
        else ""
    )

    rows_html = []
    for seg in segs:
        st = (seg.status or "upcoming").upper()
        rem = "DONE" if seg.status == "completed" else f", {_format_remaining_duration(seg)} Remaining"
        fin = (
            ""
            if seg.status == "completed"
            else f", Finish at {_format_finish_time(seg, dt_now=resolved_now)} (as of {generated_str})"
        )
        tc_mark = " [Tool Swap]" if seg.requires_tool_change else ""
        rows_html.append(
            f"<li><b>[{st}]</b> {html.escape(seg.name)}{tc_mark} — "
            f"T{seg.tool_number} ({seg.progress_pct:.0f}%{html.escape(rem)}{html.escape(fin)})</li>"
        )

    ops_block = f"<ol>{''.join(rows_html)}</ol>" if rows_html else "<p>No .nc timeline loaded locally.</p>"

    transfer_block = ""
    if sd_xfer.active:
        xfer_fname = _resolve_transfer_display_name(sd_xfer, fallback="CNC file")
        is_upload = str(sd_xfer.direction or "").strip().lower() == "upload"
        xfer_stage = str(sd_xfer.stage or "").strip().lower()
        bytes_txt = _format_crosspoint_transfer_bytes(sd_xfer.bytes_downloaded, sd_xfer.bytes_total)
        bytes_part = f", {bytes_txt}" if bytes_txt else ""
        if is_upload:
            if xfer_stage == "checking_md5":
                transfer_block = (
                    f"<p><b>SD Upload:</b> Checking MD5 on CNC SD for "
                    f"<b>{html.escape(xfer_fname)}</b>"
                    f"{html.escape(f' ({bytes_txt})' if bytes_txt else '')} "
                    f"(Generated {html.escape(generated_str)})</p>"
                )
            elif xfer_stage == "starting":
                transfer_block = (
                    f"<p><b>SD Upload:</b> Starting job <b>{html.escape(xfer_fname)}</b> on CNC SD"
                    f"{html.escape(f' ({bytes_txt})' if bytes_txt else '')} "
                    f"(Generated {html.escape(generated_str)})</p>"
                )
            else:
                transfer_block = (
                    f"<p><b>SD Upload:</b> Uploading <b>{html.escape(xfer_fname)}</b> to CNC SD — "
                    f"{sd_xfer.pct:.0f}% ({sd_xfer.done_blocks}/{sd_xfer.total_blocks} blocks"
                    f"{html.escape(bytes_part)})</p>"
                )
        else:
            transfer_block = (
                f"<p><b>SD Download:</b> Downloading <b>{html.escape(xfer_fname)}</b> from CNC SD — "
                f"{sd_xfer.pct:.0f}% ({sd_xfer.done_blocks}/{sd_xfer.total_blocks} blocks"
                f"{html.escape(bytes_part)})</p>"
            )

    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>Makera Z1 Snapshot</title></head><body>"
        "<h1>Makera Z1 Job Monitor</h1>"
        f"{notice_block}"
        f"{transfer_block}"
        f"{hero}<hr>"
        f"<p><b>Mode:</b> {html.escape(conn.mode.upper())} | "
        f"<b>State:</b> {html.escape(mach.state)} | "
        f"<b>Job:</b> {html.escape(job_title)}</p>"
        f"<p><b>Progress:</b> {job.overall_pct:.1f}% | "
        f"<b>Elapsed:</b> {html.escape(job_elapsed)} | "
        f"<b>Remaining:</b> {html.escape(job_remaining)} | "
        f"<b>Finish:</b> {html.escape(job_finish)} | "
        f"<b>Generated:</b> {html.escape(generated_str)}</p>"
        f"<p><b>Active Tool:</b> T{mach.active_tool} | "
        f"<b>Feed Override:</b> {int(round(mach.feed_override_pct))}% | "
        f"<b>Speed Override:</b> {int(round(mach.spindle_override_pct or 100.0))}% | "
        f"<b>WPos:</b> X{wpos[0]:+.2f} Y{wpos[1]:+.2f} Z{wpos[2]:+.2f}</p>"
        "<hr>"
        f"{tools_block}"
        "<h3>Operations Timeline</h3>"
        f"{ops_block}"
        "</body></html>"
    )


def create_crosspoint_router(
    service: Optional[MonitorService] = None,
    plugin_dir: Optional[Path | str] = None,
) -> APIRouter:
    """
    Create the CrossPoint Reader companion sub-router serving 1-bit sleep bitmaps,
    job catalog/detail views, zip installer, and Plugin Hub v1 custom repository.
    """
    svc = service or MONITOR_SERVICE
    resolved_plugin_dir = (
        Path(plugin_dir).resolve()
        if plugin_dir is not None
        else CROSSPOINT_PLUGIN_DIR
    )
    try:
        sync_crosspoint_plugin_version(resolved_plugin_dir)
    except (FileNotFoundError, ValueError, OSError) as exc:
        logger.warning(
            "Skipping CrossPoint plugin version sync at router startup for %s: %s",
            resolved_plugin_dir,
            exc,
        )

    router = APIRouter(tags=["z1-monitor-crosspoint"])
    no_store = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}
    hub_headers = {
        **no_store,
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        "Access-Control-Allow-Headers": "*",
        "Access-Control-Allow-Private-Network": "true",
    }

    def _hub_response(
        request: Request,
        payload_bytes: bytes,
        media_type: str,
        status_code: int = 200,
    ) -> Response:
        headers = {
            **hub_headers,
            "Content-Length": str(len(payload_bytes)),
        }
        body = b"" if request.method == "HEAD" else payload_bytes
        return Response(
            content=body,
            status_code=status_code,
            media_type=media_type,
            headers=headers,
        )

    def _hub_error_response(request: Request, status_code: int, detail: str) -> Response:
        err_bytes = json.dumps({"detail": detail}).encode("utf-8")
        return _hub_response(
            request,
            payload_bytes=err_bytes,
            media_type="application/json",
            status_code=status_code,
        )

    @router.get("/api/monitor/sleep.bmp")
    def get_monitor_sleep_bmp(
        request: Request,
        orient: str = "landscape",
        fmt: str = "12h",
        ts: Optional[str] = None,
        bat: Optional[str] = None,
        now_epoch: Optional[float] = None,
    ) -> Response:
        # CrossPoint passes `{event.ts}` which is `"0"` when reader RTC is unset;
        # always use server wall-clock unless explicit `now_epoch` is provided.
        _ = ts
        norm_orient = normalize_sleep_orient(orient, default="landscape")
        norm_fmt = "24h" if str(fmt or "12h").strip().lower() in ("24h", "24") else "12h"
        resolved_bat = _parse_optional_bat(bat)
        st = svc.get_status_model(base_url=resolve_lan_base_url(request))
        canvas = render_sleep_screen_1bit(
            st,
            orient=norm_orient,
            clock_fmt=norm_fmt,
            now_epoch=now_epoch,
            bat=resolved_bat,
        )
        bmp_bytes = encode_1bit_bmp_bytes(canvas)
        h, w = canvas.shape
        headers = {
            **no_store,
            "X-Sleep-Width": str(w),
            "X-Sleep-Height": str(h),
            "X-Sleep-Orient": norm_orient,
        }
        return Response(content=bmp_bytes, media_type="image/bmp", headers=headers)

    @router.get("/api/monitor/sleep.png")
    def get_monitor_sleep_png(
        request: Request,
        orient: str = "preview_landscape",
        fmt: str = "12h",
        ts: Optional[str] = None,
        bat: Optional[str] = None,
        now_epoch: Optional[float] = None,
    ) -> Response:
        _ = ts
        norm_orient = normalize_sleep_orient(orient, default="preview_landscape")
        norm_fmt = "24h" if str(fmt or "12h").strip().lower() in ("24h", "24") else "12h"
        resolved_bat = _parse_optional_bat(bat)
        st = svc.get_status_model(base_url=resolve_lan_base_url(request))
        canvas = render_sleep_screen_1bit(
            st,
            orient=norm_orient,
            clock_fmt=norm_fmt,
            now_epoch=now_epoch,
            bat=resolved_bat,
        )
        png_bytes = encode_1bit_png_bytes(canvas)
        h, w = canvas.shape
        headers = {
            **no_store,
            "X-Sleep-Width": str(w),
            "X-Sleep-Height": str(h),
            "X-Sleep-Orient": norm_orient,
        }
        return Response(content=png_bytes, media_type="image/png", headers=headers)

    @router.get("/api/monitor/crosspoint/plugin.zip")
    def get_crosspoint_plugin_zip(request: Request) -> Response:
        lan_host, lan_port = resolve_lan_host_and_port(request)
        try:
            zip_bytes = _build_crosspoint_plugin_zip_bytes(
                resolved_plugin_dir, lan_host=lan_host, lan_port=lan_port
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        headers = {
            **no_store,
            "Content-Disposition": 'attachment; filename="z1-monitor-crosspoint-plugin.zip"',
        }
        return Response(content=zip_bytes, media_type="application/zip", headers=headers)

    @router.get("/api/monitor/crosspoint/catalog.json")
    def get_crosspoint_catalog(request: Request) -> JSONResponse:
        req_base = str(request.base_url).rstrip("/")
        st = svc.get_status_model(base_url=resolve_lan_base_url(request))
        return JSONResponse(content=_build_crosspoint_catalog(st, req_base), headers=no_store)

    @router.get("/api/monitor/crosspoint/detail")
    def get_crosspoint_detail(
        request: Request,
        item: Optional[str] = None,
        fetch: int = 0,
    ) -> HTMLResponse:
        lan_base = resolve_lan_base_url(request)
        norm_item = (item or "").strip()

        if norm_item == "force-reload-nc":
            if int(fetch) == 1:
                status_code = 200
                try:
                    reload_res = svc.request_sd_reload(select=True, wait_sec=1.5)
                    state = str((reload_res or {}).get("state") or "completed").strip().lower()
                    st = svc.get_status_model(base_url=lan_base)
                    fname = _sanitize_no_m6(
                        str((reload_res or {}).get("filename") or "").strip()
                        or st.sd_transfer.filename
                        or st.job.filename
                        or st.machine.sd_filename
                        or "CNC file"
                    )
                    if state in ("started", "in_progress"):
                        pct_suffix = (
                            f" ({st.sd_transfer.pct:.0f}% transferred)"
                            if st.sd_transfer.active
                            else ""
                        )
                        notice_html = (
                            "<h2>CNC SD Reload In Progress</h2>"
                            f"<p><b>Re-downloading {html.escape(fname)} from CNC SD in background...</b>"
                            f"{html.escape(pct_suffix)} Refresh the catalog in a few seconds to view the updated timeline.</p>"
                        )
                    else:
                        notice_html = (
                            "<h2>CNC SD Reload Complete</h2>"
                            f"<p><b>Reloaded {html.escape(fname)} from CNC SD</b> "
                            "and selected its fresh G-code timeline.</p>"
                        )
                except ValueError as exc:
                    status_code = 400
                    st = svc.get_status_model(base_url=lan_base)
                    err_msg = _sanitize_no_m6(str(exc) or "Invalid SD file path.")
                    notice_html = (
                        "<h2>CNC SD Reload Invalid Path</h2>"
                        f"<p><b>Could not reload .nc file:</b> {html.escape(err_msg)}</p>"
                    )
                except Z1TransferRejectedError as exc:
                    status_code = 409
                    st = svc.get_status_model(base_url=lan_base)
                    err_msg = _sanitize_no_m6(
                        str(exc) or "CNC rejected SD reload or is currently disconnected."
                    )
                    notice_html = (
                        "<h2>CNC SD Reload Unavailable</h2>"
                        f"<p><b>Could not reload .nc from CNC SD:</b> {html.escape(err_msg)}</p>"
                    )
                except Z1TransferError as exc:
                    status_code = 502
                    st = svc.get_status_model(base_url=lan_base)
                    err_msg = _sanitize_no_m6(str(exc) or "CNC SD transfer failed.")
                    notice_html = (
                        "<h2>CNC SD Reload Failed</h2>"
                        f"<p><b>SD transfer error:</b> {html.escape(err_msg)}</p>"
                    )
                return HTMLResponse(
                    content=_build_crosspoint_detail_html(st, notice_html=notice_html),
                    status_code=status_code,
                    headers=no_store,
                )

            st = svc.get_status_model(base_url=lan_base)
            if st.sd_transfer.active and str(st.sd_transfer.direction or "").strip().lower() == "upload":
                up_fname = _resolve_transfer_display_name(st.sd_transfer, fallback="CNC file")
                up_stage = str(st.sd_transfer.stage or "").strip().lower()
                up_bytes = _format_crosspoint_transfer_bytes(
                    st.sd_transfer.bytes_downloaded, st.sd_transfer.bytes_total
                )
                up_bytes_suffix = f" ({up_bytes})" if up_bytes else ""
                if up_stage == "checking_md5":
                    up_detail = f"Checking MD5 on CNC SD for <b>{html.escape(up_fname)}</b>{html.escape(up_bytes_suffix)}."
                elif up_stage == "starting":
                    up_detail = f"Starting uploaded job <b>{html.escape(up_fname)}</b> on Makera Z1{html.escape(up_bytes_suffix)}."
                else:
                    up_detail = (
                        f"Uploading <b>{html.escape(up_fname)}</b> to Makera Z1 SD card: "
                        f"<b>{st.sd_transfer.pct:.0f}%</b> ({st.sd_transfer.done_blocks}/{st.sd_transfer.total_blocks} blocks"
                        f"{html.escape(f', {up_bytes}' if up_bytes else '')})."
                    )
                notice_html = f"<h2>CNC SD Upload In Progress</h2><p>{up_detail}</p>"
            else:
                target_fname = _sanitize_no_m6(
                    st.machine.sd_filename
                    or (st.job.filename if st.job.loaded else "")
                    or "the active .nc file"
                )
                notice_html = (
                    "<h2>Force Reload .NC from CNC</h2>"
                    "<p>Opening <b>Details</b> does not start a transfer. To force Z1 Monitor to "
                    f"re-download <b>{html.escape(target_fname)}</b> from the Makera Z1 SD card, "
                    "return to the catalog menu, highlight <b>[ACTION] Force Reload .NC</b>, "
                    "and press <b>Fetch</b>.</p>"
                )
            return HTMLResponse(
                content=_build_crosspoint_detail_html(st, notice_html=notice_html),
                status_code=200,
                headers=no_store,
            )

        st = svc.get_status_model(base_url=lan_base)
        return HTMLResponse(content=_build_crosspoint_detail_html(st), headers=no_store)

    def _serve_crosspoint_hub_catalog(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(content=b"", status_code=200, headers=hub_headers)
        base_url = resolve_lan_base_url(request)
        try:
            catalog_model = _build_crosspoint_plugin_hub_catalog(
                resolved_plugin_dir, base_url=base_url
            )
        except (FileNotFoundError, ValueError) as exc:
            return _hub_error_response(request, 500, str(exc))
        payload = (json.dumps(catalog_model.to_dict(), indent=2) + "\n").encode("utf-8")
        return _hub_response(request, payload, media_type="application/json")

    @router.api_route(
        "/api/monitor/crosspoint/hub/catalog.json",
        methods=["GET", "HEAD", "OPTIONS"],
    )
    def get_crosspoint_hub_catalog(request: Request) -> Response:
        return _serve_crosspoint_hub_catalog(request)

    @router.api_route(
        "/api/monitor/crosspoint/hub/community-catalog.json",
        methods=["GET", "HEAD", "OPTIONS"],
    )
    def get_crosspoint_hub_community_catalog(request: Request) -> Response:
        return _serve_crosspoint_hub_catalog(request)

    @router.api_route(
        "/api/monitor/crosspoint/hub",
        methods=["GET", "HEAD", "OPTIONS"],
    )
    def get_crosspoint_hub_root(request: Request) -> Response:
        return _serve_crosspoint_hub_catalog(request)

    @router.api_route(
        "/api/monitor/crosspoint/hub/",
        methods=["GET", "HEAD", "OPTIONS"],
        include_in_schema=False,
    )
    def get_crosspoint_hub_root_slash(request: Request) -> Response:
        return _serve_crosspoint_hub_catalog(request)

    @router.api_route(
        "/api/monitor/crosspoint/hub/plugins/{plugin_id}",
        methods=["GET", "HEAD", "OPTIONS"],
        include_in_schema=False,
    )
    def get_crosspoint_hub_plugin_root(plugin_id: str, request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(content=b"", status_code=200, headers=hub_headers)
        return _hub_error_response(request, 404, f"Plugin file not specified for '{plugin_id}'")

    @router.api_route(
        "/api/monitor/crosspoint/hub/plugins/{plugin_id}/details.html",
        methods=["GET", "HEAD", "OPTIONS"],
    )
    def get_crosspoint_hub_plugin_details(plugin_id: str, request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(content=b"", status_code=200, headers=hub_headers)
        try:
            validated = _load_validated_crosspoint_manifest(resolved_plugin_dir)
        except (FileNotFoundError, ValueError) as exc:
            return _hub_error_response(request, 500, str(exc))
        if plugin_id != validated["name"]:
            return _hub_error_response(request, 404, f"Plugin '{plugin_id}' not found")
        details_bytes = _build_crosspoint_plugin_hub_details_html(resolved_plugin_dir).encode("utf-8")
        return _hub_response(request, details_bytes, media_type="text/html; charset=utf-8")

    @router.api_route(
        "/api/monitor/crosspoint/hub/plugins/{plugin_id}/{filename:path}",
        methods=["GET", "HEAD", "OPTIONS"],
    )
    def get_crosspoint_hub_plugin_file(
        plugin_id: str,
        filename: str,
        request: Request,
    ) -> Response:
        if request.method == "OPTIONS":
            return Response(content=b"", status_code=200, headers=hub_headers)

        raw_path_bytes = request.scope.get("raw_path") or b""
        raw_path_str = raw_path_bytes.decode("latin-1", errors="ignore")
        unquoted_raw = urllib.parse.unquote(raw_path_str)
        if "\\" in raw_path_str or "\\" in unquoted_raw:
            return _hub_error_response(request, 404, "Plugin file not found")
        if any(seg in (".", "..") for seg in unquoted_raw.split("/") if seg):
            return _hub_error_response(request, 404, "Plugin file not found")

        try:
            validated = _load_validated_crosspoint_manifest(resolved_plugin_dir)
        except (FileNotFoundError, ValueError) as exc:
            return _hub_error_response(request, 500, str(exc))

        if plugin_id != validated["name"]:
            return _hub_error_response(request, 404, f"Plugin '{plugin_id}' not found")

        if not _is_safe_hub_relpath(filename, validated["name"]):
            return _hub_error_response(request, 404, f"Plugin file '{filename}' not found")

        if filename not in validated["files"]:
            return _hub_error_response(request, 404, f"Plugin file '{filename}' not allowlisted")

        root_dir = resolved_plugin_dir.resolve()
        fpath = (root_dir / filename).resolve()
        try:
            fpath.relative_to(root_dir)
        except ValueError:
            return _hub_error_response(request, 404, f"Plugin file '{filename}' not found")
        if not fpath.is_file():
            return _hub_error_response(request, 404, f"Plugin file '{filename}' not found")

        try:
            if filename == "config.json":
                lan_host, lan_port = resolve_lan_host_and_port(request)
                asset_bytes = _build_crosspoint_config_json_bytes(
                    root_dir, lan_host=lan_host, lan_port=lan_port
                )
            else:
                asset_bytes = fpath.read_bytes()
        except (OSError, ValueError) as exc:
            return _hub_error_response(request, 500, str(exc))

        if len(asset_bytes) == 0:
            return _hub_error_response(request, 500, f"Plugin file '{filename}' is empty")

        return _hub_response(
            request,
            asset_bytes,
            media_type=_hub_asset_media_type(filename),
        )

    return router
