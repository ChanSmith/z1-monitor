from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter

from .core.auth import MonitorAuthManager
from .core.router import (
    ConnectRequest,
    DemoControlRequest,
    MachineActionRequest,
    SdDownloadRequest,
    SelectJobRequest,
    create_core_monitor_router,
    resolve_lan_base_url,
    resolve_lan_host_and_port,
)
from .core.service import MONITOR_SERVICE, MonitorService, detect_lan_ip
from .displays import mount_display_adapters
from .displays.crosspoint import (
    CROSSPOINT_PLUGIN_DIR,
    _build_crosspoint_catalog,
    _build_crosspoint_config_json_bytes,
    _build_crosspoint_detail_html,
    _build_crosspoint_plugin_hub_catalog,
    _build_crosspoint_plugin_hub_details_html,
    _build_crosspoint_plugin_zip_bytes,
    _format_elapsed_duration,
    _format_finish_time,
    _format_remaining_duration,
    compute_crosspoint_plugin_content_sha256,
    create_crosspoint_router,
    sync_crosspoint_plugin_version,
)
from .displays.xteink_eink import create_xteink_eink_router


def create_monitor_router(
    service: Optional[MonitorService] = None,
    static_dir: Optional[Path | str] = None,
    plugin_dir: Optional[Path | str] = None,
    enable_displays: bool = True,
    auth_manager: Optional[MonitorAuthManager] = None,
) -> APIRouter:
    """
    Create the unified Makera Z1 Monitor FastAPI router combining the device-agnostic
    core API (`z1_monitor.core.router`) with pluggable companion display adapters
    (`z1_monitor.displays`).
    """
    svc = service or MONITOR_SERVICE
    display_registry: List[Dict[str, Any]] = []
    router = create_core_monitor_router(
        service=svc,
        static_dir=Path(static_dir) if static_dir is not None else None,
        display_registry=display_registry,
        auth_manager=auth_manager,
    )
    if enable_displays:
        mount_display_adapters(
            router,
            service=svc,
            plugin_dir=plugin_dir,
            registry_out=display_registry,
        )
    return router


__all__ = [
    "CROSSPOINT_PLUGIN_DIR",
    "ConnectRequest",
    "DemoControlRequest",
    "MachineActionRequest",
    "SdDownloadRequest",
    "SelectJobRequest",
    "_build_crosspoint_catalog",
    "_build_crosspoint_config_json_bytes",
    "_build_crosspoint_detail_html",
    "_build_crosspoint_plugin_hub_catalog",
    "_build_crosspoint_plugin_hub_details_html",
    "_build_crosspoint_plugin_zip_bytes",
    "_format_elapsed_duration",
    "_format_finish_time",
    "_format_remaining_duration",
    "compute_crosspoint_plugin_content_sha256",
    "create_core_monitor_router",
    "create_crosspoint_router",
    "create_monitor_router",
    "create_xteink_eink_router",
    "detect_lan_ip",
    "resolve_lan_base_url",
    "resolve_lan_host_and_port",
    "sync_crosspoint_plugin_version",
]
