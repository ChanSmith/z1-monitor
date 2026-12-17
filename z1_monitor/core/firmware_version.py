from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SOURCE_SUFFIXES = frozenset({".h", ".hpp", ".c", ".cpp", ".cc", ".ino"})
_GENERATED_HEADER_NAME = "fw_version_gen.h"

_FW_VERSION_SYNC_LOCK = threading.Lock()
_STAT_CACHE_LOCK = threading.Lock()
_STAT_CACHE: Dict[str, Tuple[Tuple[Tuple[str, int, int], ...], str]] = {}

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class FirmwareSpec:
    id: str
    rel_dir: str
    aliases: Tuple[str, ...]
    default_version: str
    shared_files: Tuple[str, ...] = ()


FIRMWARE_SPECS: Tuple[FirmwareSpec, ...] = (
    FirmwareSpec(
        id="xteink",
        rel_dir="devices/xteink_firmware",
        aliases=("xteink", "x4pro", "x4c", "x4"),
        default_version="1.2.0",
        shared_files=("devices/shared/z1_touch_layout.h",),
    ),
    FirmwareSpec(
        id="touch7",
        rel_dir="devices/esp32_touch_7",
        aliases=("touch7", "waveshare_s3_touch_7"),
        default_version="1.1.0",
        shared_files=("devices/shared/z1_touch_layout.h",),
    ),
    FirmwareSpec(
        id="pendant",
        rel_dir="devices/esp32_pendant",
        aliases=("pendant", "esp32s3_pendant"),
        default_version="1.1.0",
        shared_files=(),
    ),
)

_ALIAS_TO_SPEC: Dict[str, FirmwareSpec] = {
    alias.lower(): spec
    for spec in FIRMWARE_SPECS
    for alias in (spec.id, *spec.aliases)
}


def resolve_firmware_spec(device_or_id: str) -> Optional[FirmwareSpec]:
    key = str(device_or_id or "").strip().lower()
    return _ALIAS_TO_SPEC.get(key)


def resolve_firmware_spec_for_dir(fw_dir: Path, repo_root: Optional[Path] = None) -> Optional[FirmwareSpec]:
    root = Path(repo_root).resolve() if repo_root is not None else _DEFAULT_REPO_ROOT
    target = Path(fw_dir).resolve()
    for spec in FIRMWARE_SPECS:
        if (root / spec.rel_dir).resolve() == target:
            return spec
    return None


def _parse_semver_tuple(ver: str) -> Tuple[int, int, int]:
    if not isinstance(ver, str) or not _SEMVER_RE.match(ver):
        raise ValueError(f"Invalid firmware version {ver!r} (expected strict MAJOR.MINOR.PATCH)")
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


def collect_firmware_source_files(
    fw_dir: Path,
    *,
    shared_files: Sequence[str] = (),
    repo_root: Optional[Path] = None,
) -> List[Tuple[str, Path]]:
    """
    Collect deterministic `(canonical_rel_key, absolute_path)` entries for every
    tracked firmware source file (`platformio.ini`, `src/**/*`, `include/**/*`,
    and configured shared headers), excluding the auto-generated `fw_version_gen.h`.
    """
    root_dir = Path(fw_dir).resolve()
    repo = Path(repo_root).resolve() if repo_root is not None else _DEFAULT_REPO_ROOT
    entries: List[Tuple[str, Path]] = []

    pio_ini = root_dir / "platformio.ini"
    if pio_ini.is_file():
        entries.append(("platformio.ini", pio_ini))

    for sub in ("src", "include"):
        sub_dir = root_dir / sub
        if not sub_dir.is_dir():
            continue
        for fpath in sorted(sub_dir.rglob("*")):
            if not fpath.is_file():
                continue
            if fpath.name == _GENERATED_HEADER_NAME:
                continue
            if fpath.suffix.lower() not in _SOURCE_SUFFIXES:
                continue
            rel = fpath.relative_to(root_dir).as_posix()
            entries.append((rel, fpath))

    for rel_shared in sorted(set(shared_files)):
        sp = (repo / rel_shared).resolve()
        if sp.is_file():
            entries.append((f"shared/{Path(rel_shared).as_posix()}", sp))

    entries.sort(key=lambda item: item[0])
    return entries


def compute_firmware_content_sha256(
    fw_dir: Path,
    *,
    shared_files: Sequence[str] = (),
    repo_root: Optional[Path] = None,
) -> str:
    """Compute a deterministic SHA-256 over all tracked firmware source files."""
    files = collect_firmware_source_files(fw_dir, shared_files=shared_files, repo_root=repo_root)
    hasher = hashlib.sha256()
    for rel_key, fpath in files:
        raw_bytes = fpath.read_bytes()
        rel_bytes = rel_key.encode("utf-8")
        hasher.update(b"fwfile\x00")
        hasher.update(f"{len(rel_bytes)}\x00".encode("ascii"))
        hasher.update(rel_bytes)
        hasher.update(b"\x00")
        hasher.update(f"{len(raw_bytes)}\x00".encode("ascii"))
        hasher.update(raw_bytes)
        hasher.update(b"\x00")
    return hasher.hexdigest()


def _render_version_header(version: str, content_sha256: str) -> str:
    return (
        "// Auto-generated by z1_monitor/core/firmware_version.py — DO NOT EDIT MANUALLY.\n"
        "#pragma once\n"
        f'#define Z1_FW_VERSION "{version}"\n'
        f'#define Z1_FW_CONTENT_SHA8 "{content_sha256[:8]}"\n'
    )


def _ensure_header_matches(header_path: Path, version: str, content_sha256: str) -> bool:
    desired = _render_version_header(version, content_sha256)
    if header_path.is_file():
        try:
            if header_path.read_text(encoding="utf-8") == desired:
                return False
        except OSError:
            pass
    _atomic_write_utf8(header_path, desired)
    return True


def sync_firmware_version(
    target: str | Path,
    *,
    state_path: Optional[Path] = None,
    write_header: bool = True,
    repo_root: Optional[Path] = None,
    default_version: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Thread-safe content-hash patch version sync for an ESP32 firmware directory
    (mirroring `sync_crosspoint_plugin_version`).

    Automatically increments `MAJOR.MINOR.PATCH -> MAJOR.MINOR.(PATCH + 1)` when
    any tracked firmware source file changes, and keeps `.version_state.json` and
    `src/fw_version_gen.h` synchronized without unnecessary disk writes.
    """
    repo = Path(repo_root).resolve() if repo_root is not None else _DEFAULT_REPO_ROOT
    spec: Optional[FirmwareSpec] = None
    if isinstance(target, Path):
        fw_dir = target.resolve()
        spec = resolve_firmware_spec_for_dir(fw_dir, repo_root=repo)
    else:
        spec = resolve_firmware_spec(target)
        if spec is not None:
            fw_dir = (repo / spec.rel_dir).resolve()
        else:
            fw_dir = Path(target).resolve()
            spec = resolve_firmware_spec_for_dir(fw_dir, repo_root=repo)

    fw_id = spec.id if spec is not None else fw_dir.name
    seed_version = default_version or (spec.default_version if spec is not None else "1.0.0")
    shared_files = spec.shared_files if spec is not None else ()

    if not fw_dir.is_dir():
        raise FileNotFoundError(f"Firmware directory not found: {fw_dir}")

    resolved_state_path = (
        Path(state_path).resolve() if state_path is not None else (fw_dir / ".version_state.json")
    )
    header_path = fw_dir / "src" / _GENERATED_HEADER_NAME

    with _FW_VERSION_SYNC_LOCK:
        current_sha256 = compute_firmware_content_sha256(
            fw_dir, shared_files=shared_files, repo_root=repo
        )

        recorded_version: Optional[str] = None
        recorded_sha256: Optional[str] = None
        if resolved_state_path.is_file():
            try:
                raw_state = json.loads(resolved_state_path.read_text(encoding="utf-8"))
                if isinstance(raw_state, dict):
                    rv = raw_state.get("version")
                    rs = raw_state.get("content_sha256")
                    if (
                        isinstance(rv, str)
                        and _SEMVER_RE.match(rv)
                        and isinstance(rs, str)
                        and _SHA256_HEX_RE.match(rs.lower())
                    ):
                        recorded_version = rv
                        recorded_sha256 = rs.lower()
            except (OSError, ValueError, TypeError):
                recorded_version = None
                recorded_sha256 = None

        # Case 1: No valid state file yet -> seed baseline without bumping
        if recorded_version is None or recorded_sha256 is None:
            _parse_semver_tuple(seed_version)
            state_payload = {
                "firmware": fw_id,
                "version": seed_version,
                "content_sha256": current_sha256,
            }
            _atomic_write_utf8(
                resolved_state_path,
                json.dumps(state_payload, indent=2, ensure_ascii=False) + "\n",
            )
            if write_header and (fw_dir / "src").is_dir():
                _ensure_header_matches(header_path, seed_version, current_sha256)
            return {
                "firmware": fw_id,
                "bumped": False,
                "previous_version": seed_version,
                "version": seed_version,
                "content_sha256": current_sha256,
            }

        # Case 2: Content unchanged -> pure no-op (only regenerate header if missing/drifted)
        if current_sha256 == recorded_sha256:
            if write_header and (fw_dir / "src").is_dir():
                _ensure_header_matches(header_path, recorded_version, current_sha256)
            return {
                "firmware": fw_id,
                "bumped": False,
                "previous_version": recorded_version,
                "version": recorded_version,
                "content_sha256": current_sha256,
            }

        # Case 3: Content changed -> auto-increment patch version!
        maj, minor, patch = _parse_semver_tuple(recorded_version)
        next_version = f"{maj}.{minor}.{patch + 1}"
        state_payload = {
            "firmware": fw_id,
            "version": next_version,
            "content_sha256": current_sha256,
        }
        _atomic_write_utf8(
            resolved_state_path,
            json.dumps(state_payload, indent=2, ensure_ascii=False) + "\n",
        )
        if write_header and (fw_dir / "src").is_dir():
            _ensure_header_matches(header_path, next_version, current_sha256)
        return {
            "firmware": fw_id,
            "bumped": True,
            "previous_version": recorded_version,
            "version": next_version,
            "content_sha256": current_sha256,
        }


def _stat_fingerprint(
    fw_dir: Path,
    *,
    shared_files: Sequence[str] = (),
    repo_root: Optional[Path] = None,
) -> Tuple[Tuple[str, int, int], ...]:
    items: List[Tuple[str, int, int]] = []
    for rel_key, fpath in collect_firmware_source_files(
        fw_dir, shared_files=shared_files, repo_root=repo_root
    ):
        try:
            st = fpath.stat()
            items.append((rel_key, st.st_mtime_ns, st.st_size))
        except OSError:
            pass
    state_file = fw_dir / ".version_state.json"
    if state_file.is_file():
        try:
            st = state_file.stat()
            items.append((".version_state.json", st.st_mtime_ns, st.st_size))
        except OSError:
            pass
    return tuple(items)


def get_expected_firmware_version(
    device: str,
    *,
    fallback: str = "1.1.0",
    repo_root: Optional[Path] = None,
) -> str:
    """
    Return the live expected firmware version for `device`, automatically syncing
    via content-hash whenever any tracked firmware source file changes on disk.
    Uses a fast stat fingerprint cache so normal HTTP polls incur negligible overhead.
    """
    spec = resolve_firmware_spec(device)
    if spec is None:
        return fallback
    repo = Path(repo_root).resolve() if repo_root is not None else _DEFAULT_REPO_ROOT
    fw_dir = (repo / spec.rel_dir).resolve()
    if not fw_dir.is_dir():
        return spec.default_version

    cache_key = f"{repo}:{spec.id}"
    fp = _stat_fingerprint(fw_dir, shared_files=spec.shared_files, repo_root=repo)
    with _STAT_CACHE_LOCK:
        cached = _STAT_CACHE.get(cache_key)
        if cached is not None and cached[0] == fp:
            return cached[1]

    info = sync_firmware_version(spec.id, write_header=True, repo_root=repo)
    ver = str(info["version"])
    fp_after = _stat_fingerprint(fw_dir, shared_files=spec.shared_files, repo_root=repo)
    with _STAT_CACHE_LOCK:
        _STAT_CACHE[cache_key] = (fp_after, ver)
    return ver


def sync_all_firmware_versions(repo_root: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Sync all known companion ESP32 firmware directories and return per-firmware results."""
    repo = Path(repo_root).resolve() if repo_root is not None else _DEFAULT_REPO_ROOT
    out: Dict[str, Dict[str, Any]] = {}
    for spec in FIRMWARE_SPECS:
        fw_dir = (repo / spec.rel_dir).resolve()
        if fw_dir.is_dir():
            out[spec.id] = sync_firmware_version(spec.id, write_header=True, repo_root=repo)
    return out


__all__ = [
    "FIRMWARE_SPECS",
    "FirmwareSpec",
    "collect_firmware_source_files",
    "compute_firmware_content_sha256",
    "get_expected_firmware_version",
    "resolve_firmware_spec",
    "resolve_firmware_spec_for_dir",
    "sync_all_firmware_versions",
    "sync_firmware_version",
]
