from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping, Sequence
import functools
import json
from pathlib import Path
import struct
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import zlib

from fastapi import APIRouter, Body, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
import numpy as np
from pydantic import BaseModel
from starlette.requests import HTTPConnection

from .auth import AUTH_MANAGER, MonitorAuthManager, detect_public_ip, is_local_request
from .camera import (
    DEFAULT_ROI_RECT,
    clamp_rect,
    compute_delta_bbox,
    decode_and_process_rgb,
    encode_rgb_array,
    pack_camera_patch_header,
    parse_rect,
)
from .protocol import (
    Z1SoftLimitError,
    Z1TransferCancelledError,
    Z1TransferError,
    Z1TransferRejectedError,
)
from .service import MONITOR_SERVICE, MonitorService, detect_lan_ip

_ORIG_DETECT_LAN_IP = detect_lan_ip


def _call_detect_lan_ip() -> str:
    """Resolve LAN IPv4 while honoring monkeypatches on router modules in tests."""
    for mod_name in ("z1_monitor.router", "z1_monitor.core.router"):
        mod = sys.modules.get(mod_name)
        fn = getattr(mod, "detect_lan_ip", None) if mod is not None else None
        if callable(fn) and fn is not _ORIG_DETECT_LAN_IP:
            return str(fn())
    return detect_lan_ip()


class ConnectRequest(BaseModel):
    host: str
    port: int = 2222
    auto_reconnect: bool = True


class SelectJobRequest(BaseModel):
    filename: str


class SdDownloadRequest(BaseModel):
    path: str
    select: bool = True


class SdReloadRequest(BaseModel):
    path: Optional[str] = None
    select: bool = True
    wait_sec: float = 1.5


def _parse_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


class MachineActionRequest(BaseModel):
    action: str
    value: Optional[int] = None
    dx: Optional[float] = None
    dy: Optional[float] = None
    dz: Optional[float] = None
    x: Optional[float] = None
    y: Optional[float] = None
    z: Optional[float] = None
    feed: Optional[float] = None
    target: Optional[str] = None


class ScheduledPauseRequest(BaseModel):
    segment_index: Optional[int] = None
    enabled: Optional[bool] = None
    action: Optional[str] = None


class DemoControlRequest(BaseModel):
    action: str
    speed_mult: Optional[float] = None
    speed: Optional[float] = None
    override_pct: Optional[float] = None
    feed_override_pct: Optional[float] = None
    spindle_override_pct: Optional[float] = None
    seek_pct: Optional[float] = None
    pct: Optional[float] = None
    value: Optional[float] = None


class CameraControlRequest(BaseModel):
    action: str
    host: Optional[str] = None
    port: Optional[int] = None


class AuthPairRequest(BaseModel):
    public_key_spki_b64: str
    label: str = "Android Device"
    device_id: str = ""


class AuthChallengeRequest(BaseModel):
    key_id: Optional[str] = None
    public_key_spki_b64: Optional[str] = None


class AuthVerifyRequest(BaseModel):
    challenge_id: str
    key_id: str
    signature_b64: str


def resolve_lan_host_and_port(request: Request, default_port: int = 8421) -> Tuple[str, int]:
    host_hdr = (request.headers.get("host") or "").strip()
    port_part = ""
    if host_hdr.startswith("["):
        end_idx = host_hdr.find("]")
        if end_idx != -1:
            host_part = host_hdr[1:end_idx].strip()
            rest = host_hdr[end_idx + 1 :].strip()
            if rest.startswith(":"):
                port_part = rest[1:].strip()
        else:
            host_part = host_hdr.strip("[]")
    elif host_hdr.count(":") == 1:
        host_part, port_part = host_hdr.rsplit(":", 1)
        host_part = host_part.strip()
        port_part = port_part.strip()
    else:
        host_part = host_hdr

    if not port_part and request.url.port:
        port_part = str(request.url.port)

    host_low = host_part.strip("[]").lower().rstrip(".")
    if (
        not host_low
        or host_low in ("localhost", "0.0.0.0", "::1", "::", "testserver")
        or host_low.startswith("127.")
        or host_low.endswith(".local")
        or ":" in host_low
    ):
        host_part = _call_detect_lan_ip()

    port_int = int(default_port)
    if port_part.isdigit():
        parsed = int(port_part)
        if 1 <= parsed <= 65535:
            port_int = parsed
    elif not port_part and (request.url.scheme or "http").lower() == "https":
        port_int = 443
    return host_part, port_int


def resolve_lan_base_url(request: Request, default_port: int = 8421) -> str:
    scheme = (request.url.scheme or "http").lower()
    lan_host, lan_port = resolve_lan_host_and_port(request, default_port=default_port)
    if (scheme == "http" and lan_port == 80) or (scheme == "https" and lan_port == 443):
        return f"{scheme}://{lan_host}"
    return f"{scheme}://{lan_host}:{lan_port}"


_MONITOR_PWA_MANIFEST: Dict[str, Any] = {
    "id": "/monitor",
    "name": "Makera Z1 Job & Tool Monitor",
    "short_name": "Z1 Monitor",
    "description": "Live Makera Z1 CNC countdown, tool-change alerts, and multi-ESP32 companion monitor.",
    "start_url": "/monitor",
    "scope": "/monitor",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#0c0f14",
    "theme_color": "#0c0f14",
    "icons": [
        {
            "src": "/api/monitor/icon-192.png",
            "sizes": "192x192",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": "/api/monitor/icon-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": "/api/monitor/icon-512-maskable.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "maskable",
        },
    ],
}

_MONITOR_PWA_SW_JS = (
    'self.addEventListener("install", () => self.skipWaiting());\n'
    'self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));\n'
    'self.addEventListener("fetch", (e) => {\n'
    '  if (e.request.method !== "GET") return;\n'
    "  e.respondWith(fetch(e.request));\n"
    "});\n"
)


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


@functools.lru_cache(maxsize=16)
def _build_monitor_pwa_icon_png(size: int, maskable: bool = False) -> bytes:
    """
    Deterministic pure-Python/NumPy RGBA PNG icon builder producing crisp dark/amber
    Makera Z1 medallion icons (`#0c0f14` background, concentric amber/gold rings;
    when `maskable=True`, keeps all medallion artwork comfortably inside the central
    80% safe zone).
    """
    s = int(size)
    if s < 16 or s > 1024:
        raise ValueError(f"Invalid PWA icon size {size!r} (expected 16..1024)")

    c = (s - 1) * 0.5
    yy, xx = np.ogrid[:s, :s]
    dx = (xx - c).astype(np.float32)
    dy = (yy - c).astype(np.float32)
    dist = np.hypot(dx, dy)

    r_outer = (0.34 if maskable else 0.435) * float(s)

    def _aa_disk(radius: float) -> np.ndarray:
        return np.clip(radius - dist + 0.5, 0.0, 1.0)

    def _blend(dst: np.ndarray, color_rgb: Tuple[float, float, float] | np.ndarray, mask: np.ndarray) -> None:
        m = mask[..., np.newaxis]
        dst[:] = dst * (1.0 - m) + color_rgb * m

    rgb = np.empty((s, s, 3), dtype=np.float32)
    rgb[..., 0] = 12.0
    rgb[..., 1] = 15.0
    rgb[..., 2] = 20.0

    diag = np.clip((-dx - dy) / max(1.0, 2.0 * r_outer), -1.0, 1.0)
    amber_grad = np.empty((s, s, 3), dtype=np.float32)
    amber_grad[..., 0] = np.clip(245.0 + 10.0 * diag, 217.0, 253.0)
    amber_grad[..., 1] = np.clip(158.0 + 30.0 * diag, 119.0, 200.0)
    amber_grad[..., 2] = np.clip(11.0 + 20.0 * np.maximum(0.0, diag), 6.0, 48.0)

    _blend(rgb, amber_grad, _aa_disk(r_outer))

    bevel_mask = _aa_disk(0.955 * r_outer) * (1.0 - _aa_disk(0.895 * r_outer)) * 0.45
    _blend(rgb, np.array([253.0, 224.0, 71.0], dtype=np.float32), bevel_mask)

    _blend(rgb, np.array([12.0, 15.0, 20.0], dtype=np.float32), _aa_disk(0.72 * r_outer))

    inner_ring_mask = _aa_disk(0.57 * r_outer) * (1.0 - _aa_disk(0.45 * r_outer))
    _blend(rgb, np.array([251.0, 191.0, 36.0], dtype=np.float32), inner_ring_mask)

    _blend(rgb, amber_grad, _aa_disk(0.22 * r_outer))
    _blend(rgb, np.array([253.0, 224.0, 71.0], dtype=np.float32), _aa_disk(0.09 * r_outer) * 0.65)

    rgba = np.empty((s, s, 4), dtype=np.uint8)
    rgba[..., :3] = np.clip(np.rint(rgb), 0.0, 255.0).astype(np.uint8)
    rgba[..., 3] = 255

    raw_rows = np.empty((s, s * 4 + 1), dtype=np.uint8)
    raw_rows[:, 0] = 0
    raw_rows[:, 1:] = rgba.reshape(s, s * 4)

    ihdr = struct.pack(">IIBBBBB", s, s, 8, 6, 0, 0, 0)
    compressed = zlib.compress(raw_rows.tobytes(), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def create_core_monitor_router(
    service: Optional[MonitorService] = None,
    static_dir: Optional[Path | str] = None,
    display_registry: Optional[List[Dict[str, Any]]] = None,
    auth_manager: Optional[MonitorAuthManager] = None,
) -> APIRouter:
    """
    Create a 100% device-agnostic FastAPI APIRouter serving core CNC telemetry,
    job timeline management, Web PWA assets, and real-time ESP32 WebSocket push.
    """
    svc = service or MONITOR_SERVICE
    auth = auth_manager or AUTH_MANAGER
    repo_root = Path(__file__).resolve().parent.parent.parent
    resolved_static = (
        Path(static_dir).resolve()
        if static_dir is not None
        else (repo_root / "static")
    )
    registered_displays: List[Dict[str, Any]] = (
        display_registry if display_registry is not None else []
    )

    _pwa_skip_exact = frozenset({"/api/monitor/manifest.webmanifest", "/api/monitor/sw.js"})

    def _track_companion_client(conn: HTTPConnection) -> None:
        if conn.scope.get("type") != "http":
            return
        if str(conn.scope.get("method") or "GET").upper() != "GET":
            return
        path = conn.url.path
        if (
            not path.startswith("/api/monitor/")
            or path in _pwa_skip_exact
            or path.startswith("/api/monitor/icon-")
            or path.startswith("/api/monitor/auth/")
        ):
            return
        for proxy_hdr in ("x-forwarded-for", "forwarded", "cf-connecting-ip", "x-real-ip"):
            if conn.headers.get(proxy_hdr):
                return
        client_host = (conn.client.host if conn.client else "") or ""
        if not client_host:
            return
        svc.note_companion_client(
            client_ip=client_host,
            notify_port_header=conn.headers.get("X-Z1-Notify-Port"),
        )

    router = APIRouter(
        tags=["z1-monitor-core"],
        dependencies=[Depends(_track_companion_client)],
    )
    no_store = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}

    def _is_interactive_ui_request(request: Request) -> bool:
        hdr_ui = (request.headers.get("X-Z1-UI") or "").strip()
        qry_ui = (request.query_params.get("ui") or "").strip()
        return hdr_ui != "0" and qry_ui != "0"

    @router.get("/monitor", include_in_schema=False)
    def serve_monitor_page(request: Request) -> Response:
        if _is_interactive_ui_request(request):
            svc.note_ui_activity()
        html_path = resolved_static / "monitor.html"
        if not html_path.is_file():
            return HTMLResponse(
                "<!doctype html><html><body><h1>Makera Z1 Monitor</h1>"
                "<p><code>static/monitor.html</code> not found.</p></body></html>",
                status_code=404,
            )
        return FileResponse(str(html_path), media_type="text/html", headers=no_store)

    @router.get("/monitor.css", include_in_schema=False)
    def serve_monitor_css() -> Response:
        p = resolved_static / "monitor.css"
        if not p.is_file():
            raise HTTPException(status_code=404, detail="monitor.css not found")
        return FileResponse(str(p), media_type="text/css; charset=utf-8", headers=no_store)

    @router.get("/monitor.js", include_in_schema=False)
    def serve_monitor_js() -> Response:
        p = resolved_static / "monitor.js"
        if not p.is_file():
            raise HTTPException(status_code=404, detail="monitor.js not found")
        return FileResponse(str(p), media_type="application/javascript; charset=utf-8", headers=no_store)

    @router.get("/z1_standalone.js", include_in_schema=False)
    def serve_z1_standalone_js() -> Response:
        p = resolved_static / "z1_standalone.js"
        if not p.is_file():
            raise HTTPException(status_code=404, detail="z1_standalone.js not found")
        return FileResponse(str(p), media_type="application/javascript; charset=utf-8", headers=no_store)

    @router.get("/vendor/{asset_path:path}", include_in_schema=False)
    def serve_vendor_asset(asset_path: str) -> Response:
        vendor_root = (resolved_static / "vendor").resolve()
        candidate = (vendor_root / asset_path).resolve()
        if not str(candidate).startswith(str(vendor_root)) or not candidate.is_file():
            raise HTTPException(status_code=404, detail="Vendor asset not found")
        media = "application/javascript; charset=utf-8" if candidate.suffix == ".js" else "application/octet-stream"
        return FileResponse(str(candidate), media_type=media, headers=no_store)

    @router.get("/api/monitor/manifest.webmanifest", include_in_schema=False)
    def get_monitor_pwa_manifest() -> Response:
        payload = json.dumps(_MONITOR_PWA_MANIFEST, indent=2) + "\n"
        return Response(
            content=payload,
            media_type="application/manifest+json",
            headers=no_store,
        )

    @router.get("/api/monitor/sw.js", include_in_schema=False)
    def get_monitor_pwa_service_worker() -> Response:
        return Response(
            content=_MONITOR_PWA_SW_JS,
            media_type="application/javascript; charset=utf-8",
            headers={**no_store, "Service-Worker-Allowed": "/monitor"},
        )

    @router.get("/api/monitor/icon-180.png", include_in_schema=False)
    def get_monitor_icon_180() -> Response:
        return Response(
            content=_build_monitor_pwa_icon_png(180, False),
            media_type="image/png",
            headers=no_store,
        )

    @router.get("/api/monitor/icon-192.png", include_in_schema=False)
    def get_monitor_icon_192() -> Response:
        return Response(
            content=_build_monitor_pwa_icon_png(192, False),
            media_type="image/png",
            headers=no_store,
        )

    @router.get("/api/monitor/icon-512.png", include_in_schema=False)
    def get_monitor_icon_512() -> Response:
        return Response(
            content=_build_monitor_pwa_icon_png(512, False),
            media_type="image/png",
            headers=no_store,
        )

    @router.get("/api/monitor/icon-512-maskable.png", include_in_schema=False)
    def get_monitor_icon_512_maskable() -> Response:
        return Response(
            content=_build_monitor_pwa_icon_png(512, True),
            media_type="image/png",
            headers=no_store,
        )

    @router.get("/api/monitor/status")
    def get_monitor_status(request: Request) -> JSONResponse:
        from .models import EXPECTED_FIRMWARE_VERSION

        if _is_interactive_ui_request(request):
            svc.note_ui_activity()
        fw_hdr = (request.headers.get("x-z1-fw-version") or "").strip()
        dev_hdr = (request.headers.get("x-z1-device") or "").strip()
        resp_headers = {
            **no_store,
            "X-Z1-Expected-FW": EXPECTED_FIRMWARE_VERSION,
            "X-Z1-FW-Mismatch": "0",
        }
        if fw_hdr or dev_hdr:
            client_ip = request.client.host if request.client else ""
            info = svc.record_companion_client(
                device=dev_hdr or "companion",
                fw_version=fw_hdr or None,
                client_ip=client_ip,
            )
            resp_headers["X-Z1-Expected-FW"] = info.expected_version
            resp_headers["X-Z1-FW-Mismatch"] = "1" if info.mismatch else "0"
        data = svc.get_status(base_url=resolve_lan_base_url(request))
        return JSONResponse(content=data, headers=resp_headers)

    @router.get("/api/monitor/summary")
    def get_monitor_summary(request: Request) -> Response:
        from .models import EXPECTED_FIRMWARE_VERSION

        fw_hdr = (request.headers.get("x-z1-fw-version") or "").strip()
        dev_hdr = (request.headers.get("x-z1-device") or "").strip()
        resp_headers = {
            **no_store,
            "X-Z1-Expected-FW": EXPECTED_FIRMWARE_VERSION,
            "X-Z1-FW-Mismatch": "0",
        }
        if fw_hdr or dev_hdr:
            client_ip = request.client.host if request.client else ""
            info = svc.record_companion_client(
                device=dev_hdr or "companion",
                fw_version=fw_hdr or None,
                client_ip=client_ip,
            )
            resp_headers["X-Z1-Expected-FW"] = info.expected_version
            resp_headers["X-Z1-FW-Mismatch"] = "1" if info.mismatch else "0"
        compact = json.dumps(svc.get_compact_summary(device=dev_hdr or None), separators=(",", ":"))
        return Response(content=compact, media_type="application/json", headers=resp_headers)

    @router.get("/api/monitor/events")
    async def get_monitor_events(
        request: Request,
        max_events: int = 0,
    ) -> StreamingResponse:
        """
        Real-time Server-Sent Events (`text/event-stream`) pushing compact `<1.2 KB`
        summary JSON frames whenever `MonitorService` state, telemetry, or active job changes.
        Works over both LAN HTTP and Remote Pinned-TLS HTTPS with zero extra client dependencies.
        """
        dev_hdr = (request.headers.get("x-z1-device") or "").strip() or None
        fw_hdr = (request.headers.get("x-z1-fw-version") or "").strip()
        if fw_hdr or dev_hdr:
            client_ip = request.client.host if request.client else ""
            svc.record_companion_client(
                device=dev_hdr or "companion",
                fw_version=fw_hdr or None,
                client_ip=client_ip,
            )

        loop = asyncio.get_running_loop()
        update_event = asyncio.Event()
        closed = False

        def _on_service_update(_summary: Optional[Mapping[str, Any]] = None) -> None:
            if not closed:
                try:
                    loop.call_soon_threadsafe(update_event.set)
                except RuntimeError:
                    pass

        svc.add_listener(_on_service_update)

        async def _event_stream():
            nonlocal closed
            sent_count = 0
            last_text = ""
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    text = json.dumps(
                        svc.get_compact_summary(device=dev_hdr),
                        separators=(",", ":"),
                    )
                    if text != last_text:
                        last_text = text
                        sent_count += 1
                        yield f"event: summary\ndata: {text}\n\n"
                        if max_events > 0 and sent_count >= max_events:
                            break
                    try:
                        await asyncio.wait_for(update_event.wait(), timeout=15.0)
                        update_event.clear()
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            break
                        yield ": keepalive\n\n"
            except asyncio.CancelledError:
                pass
            finally:
                closed = True
                svc.remove_listener(_on_service_update)

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={
                **no_store,
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    @router.get("/api/monitor/displays")
    def get_monitor_displays() -> JSONResponse:
        return JSONResponse(
            content={
                "ok": True,
                "count": len(registered_displays),
                "displays": list(registered_displays),
                "notifications": svc.get_notification_status(),
                "core_endpoints": {
                    "summary": "/api/monitor/summary",
                    "events": "/api/monitor/events",
                    "websocket": "/api/monitor/ws",
                    "status": "/api/monitor/status",
                    "machine_action": "/api/monitor/machine-action",
                    "scheduled_pause": "/api/monitor/scheduled-pause",
                },
            },
            headers=no_store,
        )

    @router.websocket("/api/monitor/ws")
    async def monitor_websocket(websocket: WebSocket) -> None:
        if not is_local_request(websocket, tls_port=auth.tls_port):  # type: ignore[arg-type]
            auth_hdr = (websocket.headers.get("authorization") or "").strip()
            tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
            if not tok:
                tok = (websocket.query_params.get("token") or "").strip()
            if not auth.validate_token(tok):
                await websocket.close(code=4401)
                return
        await websocket.accept()
        loop = asyncio.get_running_loop()
        update_event = asyncio.Event()
        send_lock = asyncio.Lock()
        closed = False
        last_sent_text = ""

        def _on_service_update(_summary: Optional[Mapping[str, Any]] = None) -> None:
            if not closed:
                try:
                    loop.call_soon_threadsafe(update_event.set)
                except RuntimeError:
                    pass

        svc.add_listener(_on_service_update)

        async def _send_summary(force: bool = False, extra: Optional[Dict[str, Any]] = None) -> None:
            nonlocal last_sent_text
            async with send_lock:
                summary = svc.get_compact_summary()
                if extra:
                    text = json.dumps({**summary, **extra}, separators=(",", ":"))
                else:
                    text = json.dumps(summary, separators=(",", ":"))
                if not force and text == last_sent_text:
                    return
                await websocket.send_text(text)
                if not extra:
                    last_sent_text = text

        async def _sender_loop() -> None:
            while not closed:
                try:
                    await asyncio.wait_for(update_event.wait(), timeout=1.0)
                    timed_out = False
                except asyncio.TimeoutError:
                    timed_out = True
                update_event.clear()
                if closed:
                    break
                await _send_summary(force=timed_out)

        async def _receiver_loop() -> None:
            while not closed:
                raw_msg = await websocket.receive_text()
                if not raw_msg or not raw_msg.strip():
                    continue
                try:
                    payload = json.loads(raw_msg)
                except ValueError:
                    await _send_summary(force=True, extra={"ok": False, "error": "Invalid JSON"})
                    continue
                if not isinstance(payload, dict):
                    continue
                act = str(payload.get("action") or "").strip().lower()
                if not act:
                    if payload.get("ping"):
                        await _send_summary(force=True)
                    continue
                raw_val = payload.get("value")
                val_arg: Optional[int] = None
                if raw_val is not None:
                    if isinstance(raw_val, bool):
                        await _send_summary(force=True, extra={"ok": False, "error": "Invalid 'value' for action"})
                        continue
                    try:
                        val_arg = int(raw_val)
                    except (TypeError, ValueError):
                        await _send_summary(force=True, extra={"ok": False, "error": "Invalid 'value' for action"})
                        continue
                target_arg = payload.get("target")
                try:
                    svc.machine_action(
                        act,
                        value=val_arg,
                        target=str(target_arg) if target_arg is not None else None,
                    )
                except (ValueError, RuntimeError) as exc:
                    await _send_summary(force=True, extra={"ok": False, "error": str(exc)})
                else:
                    update_event.clear()
                    await _send_summary(force=True)

        try:
            await _send_summary(force=True)
            sender_task = asyncio.create_task(_sender_loop())
            receiver_task = asyncio.create_task(_receiver_loop())
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc is not None and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
        except WebSocketDisconnect:
            pass
        finally:
            closed = True
            svc.remove_listener(_on_service_update)

    @router.get("/api/monitor/sd-files")
    def get_monitor_sd_files() -> JSONResponse:
        try:
            data = svc.list_sd_files()
        except Z1TransferRejectedError as exc:
            msg = str(exc) or "Not connected to CNC"
            return JSONResponse(
                status_code=409,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except Z1TransferError as exc:
            msg = str(exc) or "Failed to list CNC SD files"
            return JSONResponse(
                status_code=502,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        return JSONResponse(content=data, headers=no_store)

    @router.post("/api/monitor/sd-download")
    def post_monitor_sd_download(req: SdDownloadRequest, request: Request) -> JSONResponse:
        try:
            data = svc.download_sd_file(path=req.path, select=req.select)
        except ValueError as exc:
            msg = str(exc) or "Invalid SD file path"
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except Z1TransferRejectedError as exc:
            msg = str(exc) or "CNC rejected SD file download"
            return JSONResponse(
                status_code=409,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except Z1TransferError as exc:
            msg = str(exc) or "CNC SD file download timed out or failed"
            return JSONResponse(
                status_code=502,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        data["status"] = svc.get_status(base_url=resolve_lan_base_url(request))
        return JSONResponse(content=data, headers=no_store)

    @router.post("/api/monitor/reload-nc")
    def post_monitor_reload_nc(
        request: Request,
        req: Optional[SdReloadRequest] = Body(default=None),
    ) -> JSONResponse:
        eff_req = req if req is not None else SdReloadRequest()
        try:
            reload_res = svc.request_sd_reload(
                path=eff_req.path,
                select=eff_req.select,
                wait_sec=eff_req.wait_sec,
            )
        except ValueError as exc:
            msg = str(exc) or "Invalid SD file path"
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except Z1TransferRejectedError as exc:
            msg = str(exc) or "CNC rejected SD file reload"
            return JSONResponse(
                status_code=409,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except Z1TransferError as exc:
            msg = str(exc) or "CNC SD file reload timed out or failed"
            return JSONResponse(
                status_code=502,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        payload = {
            "ok": True,
            **reload_res,
            "status": svc.get_status(base_url=resolve_lan_base_url(request)),
        }
        return JSONResponse(content=payload, headers=no_store)

    @router.get("/api/monitor/jobs")
    def get_monitor_jobs() -> JSONResponse:
        return JSONResponse(content={"ok": True, "jobs": svc.list_jobs()}, headers=no_store)

    @router.get("/api/monitor/jobs/{filename}/raw")
    def get_monitor_job_raw(filename: str) -> Response:
        decoded = urllib.parse.unquote(filename)
        found = svc.get_job_raw(decoded)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Job '{decoded}' not found")
        safe_name, raw_bytes = found
        disp_name = safe_name.replace('"', "").replace("\r", "").replace("\n", "")
        headers = {
            **no_store,
            "Content-Disposition": f'attachment; filename="{disp_name}"',
        }
        return Response(
            content=raw_bytes,
            media_type="text/plain; charset=utf-8",
            headers=headers,
        )

    @router.post("/api/monitor/connect")
    def post_monitor_connect(req: ConnectRequest, request: Request) -> JSONResponse:
        try:
            svc.connect(host=req.host, port=req.port, auto_reconnect=req.auto_reconnect)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(content=svc.get_status(base_url=resolve_lan_base_url(request)), headers=no_store)

    @router.post("/api/monitor/disconnect")
    def post_monitor_disconnect(request: Request) -> JSONResponse:
        svc.disconnect()
        return JSONResponse(content=svc.get_status(base_url=resolve_lan_base_url(request)), headers=no_store)

    @router.post("/api/monitor/load-nc")
    async def post_monitor_load_nc(request: Request) -> JSONResponse:
        ctype = (request.headers.get("content-type") or "").lower()
        filename = "uploaded_job.nc"
        source = "upload"
        select = True
        force_select = False
        content: str | bytes = ""

        if "multipart/form-data" in ctype:
            form = await request.form()
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                raise HTTPException(status_code=400, detail="Missing 'file' field in multipart upload")
            filename = getattr(upload, "filename", None) or filename
            content = await upload.read()
            if "source" in form:
                source = str(form["source"])
            if "select" in form:
                select = _parse_bool(form.get("select"), True)
            if "force_select" in form:
                force_select = _parse_bool(form.get("force_select"), False)
        else:
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {exc}") from exc
            if not isinstance(body, dict) or ("content" not in body and "nc_text" not in body):
                raise HTTPException(status_code=400, detail="Expected JSON {filename, content}")
            filename = str(body.get("filename") or filename)
            raw_content = (
                body.get("content")
                if "content" in body and body.get("content") is not None
                else body.get("nc_text")
            )
            content = str(raw_content or "")
            source = str(body.get("source") or "upload")
            select = _parse_bool(body.get("select"), True)
            force_select = _parse_bool(body.get("force_select"), False)

        if not content:
            raise HTTPException(status_code=400, detail="Uploaded .nc file is empty")

        _, cached_only, loaded_filename = svc.register_gcode_with_meta(
            filename=filename,
            content=content,
            source=source,
            select=select,
            persist=True,
            force_select=force_select,
        )
        status_payload = svc.get_status(base_url=resolve_lan_base_url(request))
        status_payload["cached_only"] = bool(cached_only)
        status_payload["loaded_filename"] = str(loaded_filename)
        return JSONResponse(content=status_payload, headers=no_store)

    @router.post("/api/monitor/select-job")
    def post_monitor_select_job(req: SelectJobRequest, request: Request) -> JSONResponse:
        ok = svc.select_job(req.filename)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Job '{req.filename}' not found in registry")
        return JSONResponse(content=svc.get_status(base_url=resolve_lan_base_url(request)), headers=no_store)

    @router.post("/api/monitor/machine-action")
    def post_monitor_machine_action(req: MachineActionRequest, request: Request) -> JSONResponse:
        try:
            res = svc.machine_action(
                req.action,
                value=req.value,
                dx=req.dx,
                dy=req.dy,
                dz=req.dz,
                x=req.x,
                y=req.y,
                z=req.z,
                feed=req.feed,
                target=req.target,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        payload = svc.get_status(base_url=resolve_lan_base_url(request))
        payload["ok"] = True
        payload["action"] = res["action"]
        if "value" in res and res["value"] is not None:
            payload["value"] = res["value"]
        if "target" in res and res["target"] is not None:
            payload["target"] = res["target"]
        if "gcode" in res and res["gcode"] is not None:
            payload["gcode"] = res["gcode"]
        if "light_on" in res and res["light_on"] is not None:
            payload["light_on"] = bool(res["light_on"])
        if "armed_segments" in res:
            payload["armed_segments"] = list(res["armed_segments"])
        return JSONResponse(content=payload, headers=no_store)

    @router.post("/api/monitor/scheduled-pause")
    def post_monitor_scheduled_pause(req: ScheduledPauseRequest, request: Request) -> JSONResponse:
        try:
            res = svc.set_scheduled_pause(
                segment_index=req.segment_index,
                enabled=req.enabled,
                action=req.action,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        payload = svc.get_status(base_url=resolve_lan_base_url(request))
        payload["ok"] = True
        payload["action"] = res.get("action", "set_scheduled_pause")
        payload["armed_segments"] = list(res.get("armed_segments", []))
        if "segment_index" in res:
            payload["segment_index"] = res["segment_index"]
        if "enabled" in res:
            payload["enabled"] = bool(res["enabled"])
        return JSONResponse(content=payload, headers=no_store)

    @router.post("/api/monitor/demo")
    def post_monitor_demo(req: DemoControlRequest, request: Request) -> JSONResponse:
        act = (req.action or "").strip().lower()
        speed_arg = req.speed_mult if req.speed_mult is not None else req.speed
        ov_arg = (
            req.override_pct
            if req.override_pct is not None
            else (
                req.feed_override_pct
                if req.feed_override_pct is not None
                else (req.pct if req.pct is not None else req.value)
            )
        )
        sov_arg = (
            req.spindle_override_pct
            if req.spindle_override_pct is not None
            else (
                req.override_pct
                if req.override_pct is not None
                else (req.pct if req.pct is not None else req.value)
            )
        )
        seek_arg = req.seek_pct if req.seek_pct is not None else (req.pct if req.pct is not None else req.value)

        if act == "start":
            svc.start_demo(speed_mult=speed_arg)
        elif act == "stop":
            svc.stop_demo()
        elif act == "pause":
            svc.demo_pause(paused=True)
        elif act == "resume":
            svc.demo_pause(paused=False)
        elif act == "toggle_pause":
            svc.demo_pause(paused=None)
        elif act in ("resume_tool", "swap_done", "resume_tool_change"):
            svc.demo_resume_tool_change()
        elif act in ("jump_next_tool", "jump_to_tool_change", "next_tool"):
            svc.demo_jump_to_tool_change()
        elif act == "set_override":
            if ov_arg is None:
                raise HTTPException(status_code=400, detail="override_pct is required for set_override")
            svc.demo_set_override(float(ov_arg))
        elif act == "set_spindle_override":
            if sov_arg is None:
                raise HTTPException(status_code=400, detail="spindle_override_pct is required for set_spindle_override")
            svc.demo_set_spindle_override(float(sov_arg))
        elif act == "set_speed":
            if speed_arg is None and req.value is None:
                raise HTTPException(status_code=400, detail="speed_mult is required for set_speed")
            svc.demo_set_speed(float(speed_arg if speed_arg is not None else req.value))  # type: ignore[arg-type]
        elif act == "seek_pct":
            if seek_arg is None:
                raise HTTPException(status_code=400, detail="pct is required for seek_pct")
            svc.demo_seek_pct(float(seek_arg))
        else:
            raise HTTPException(status_code=400, detail=f"Unknown demo action: '{req.action}'")

        return JSONResponse(content=svc.get_status(base_url=resolve_lan_base_url(request)), headers=no_store)

    def _normalize_cam_format(fmt: str) -> str:
        fmt_norm = (fmt or "jpeg").strip().lower()
        if fmt_norm == "jpg":
            fmt_norm = "jpeg"
        if fmt_norm not in ("jpeg", "rgb565"):
            raise HTTPException(status_code=400, detail=f"Unsupported camera format: '{fmt}'")
        return fmt_norm

    def _parse_cam_rect_http(spec: Optional[str], name: str) -> Optional[Tuple[int, int, int, int]]:
        try:
            return parse_rect(spec)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid {name} rect: {exc}") from exc

    @router.get("/api/monitor/camera/status")
    def get_monitor_camera_status() -> JSONResponse:
        return JSONResponse(content={"ok": True, **svc.camera_manager.get_status()}, headers=no_store)

    @router.post("/api/monitor/camera/control")
    def post_monitor_camera_control(req: CameraControlRequest) -> JSONResponse:
        cam = svc.camera_manager
        act = str(req.action or "").strip().lower()
        if act == "start":
            cam.start(host=req.host, port=req.port)
        elif act == "stop":
            cam.stop()
        elif act == "keep_alive_on":
            if req.host is not None or req.port is not None:
                cam.set_host(req.host or "", port=req.port)
            cam.set_keep_alive(True)
        elif act == "keep_alive_off":
            cam.set_keep_alive(False)
        else:
            raise HTTPException(status_code=400, detail=f"Unknown camera action: '{req.action}'")
        return JSONResponse(content={"ok": True, **cam.get_status()}, headers=no_store)

    @router.get("/api/monitor/camera/snapshot")
    async def get_monitor_camera_snapshot(
        w: int = 0,
        h: int = 0,
        q: int = 75,
        format: str = "jpeg",
        crop: Optional[str] = None,
        enhance: bool = False,
    ) -> Response:
        fmt_norm = _normalize_cam_format(format)
        crop_rect = _parse_cam_rect_http(crop, "crop")
        cam = svc.camera_manager
        cam.acquire_viewer()
        try:
            frame = cam.get_latest_frame()
            if frame is None:
                frame = await asyncio.to_thread(cam.wait_for_frame, 0, 3.0)
            if frame is None:
                raise HTTPException(status_code=503, detail="Camera frame unavailable")
            data, out_w, out_h = await asyncio.to_thread(
                cam.render_frame_with_dims,
                frame.data,
                width=w,
                height=h,
                quality=q,
                fmt=fmt_norm,
                crop=crop_rect,
                enhance=bool(enhance),
                frame_seq=frame.seq,
            )
            media_type = "application/octet-stream" if fmt_norm == "rgb565" else "image/jpeg"
            headers = {
                **no_store,
                "X-Camera-Width": str(out_w),
                "X-Camera-Height": str(out_h),
                "X-Camera-Seq": str(frame.seq),
                "X-Camera-Format": fmt_norm,
            }
            return Response(content=data, media_type=media_type, headers=headers)
        finally:
            cam.release_viewer()

    @router.get("/api/monitor/camera/stream")
    async def get_monitor_camera_stream(
        request: Request,
        w: int = 0,
        h: int = 0,
        q: int = 75,
        fps: float = 12.0,
        format: str = "jpeg",
        crop: Optional[str] = None,
        enhance: bool = False,
    ) -> StreamingResponse:
        fmt_norm = _normalize_cam_format(format)
        crop_rect = _parse_cam_rect_http(crop, "crop")
        enh_flag = bool(enhance)
        target_fps = max(0.5, min(30.0, float(fps)))
        min_interval = 1.0 / target_fps
        content_type = b"application/octet-stream" if fmt_norm == "rgb565" else b"image/jpeg"
        cam = svc.camera_manager
        cam.acquire_viewer()

        async def _mjpeg_generator():
            last_seq = 0
            last_sent_mono = 0.0
            try:
                while not await request.is_disconnected():
                    frame = await asyncio.to_thread(cam.wait_for_frame, last_seq, 2.0)
                    if frame is None:
                        continue
                    now = time.monotonic()
                    if last_sent_mono > 0.0:
                        rem = min_interval - (now - last_sent_mono)
                        if rem > 0.0:
                            await asyncio.sleep(rem)
                            latest = cam.get_latest_frame()
                            if latest is not None and latest.seq > frame.seq:
                                frame = latest
                    last_seq = frame.seq
                    last_sent_mono = time.monotonic()
                    data, _, _ = await asyncio.to_thread(
                        cam.render_frame_with_dims,
                        frame.data,
                        width=w,
                        height=h,
                        quality=q,
                        fmt=fmt_norm,
                        crop=crop_rect,
                        enhance=enh_flag,
                        frame_seq=frame.seq,
                    )
                    header = (
                        b"--frame\r\n"
                        b"Content-Type: " + content_type + b"\r\n"
                        b"Content-Length: " + str(len(data)).encode("ascii") + b"\r\n"
                        b"X-Camera-Seq: " + str(frame.seq).encode("ascii") + b"\r\n\r\n"
                    )
                    yield header + data + b"\r\n"
            finally:
                cam.release_viewer()

        return StreamingResponse(
            _mjpeg_generator(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers=no_store,
        )

    @router.websocket("/api/monitor/camera/ws")
    async def monitor_camera_websocket(
        websocket: WebSocket,
        w: int = 320,
        h: int = 240,
        q: int = 70,
        fps: float = 12.0,
        format: str = "jpeg",
        mode: str = "full",
        crop: Optional[str] = None,
        roi: str = "160,120,320,240",
        enhance: bool = False,
        bg_fps: float = 0.5,
        keyframe_sec: float = 4.0,
        threshold: int = 18,
    ) -> None:
        if not is_local_request(websocket, tls_port=auth.tls_port):  # type: ignore[arg-type]
            auth_hdr = (websocket.headers.get("authorization") or "").strip()
            tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
            if not tok:
                tok = (websocket.query_params.get("token") or "").strip()
            if not auth.validate_token(tok):
                await websocket.close(code=4401)
                return

        fmt_init = (format or "jpeg").strip().lower()
        if fmt_init == "jpg":
            fmt_init = "jpeg"
        if fmt_init not in ("jpeg", "rgb565"):
            await websocket.close(code=4400)
            return

        mode_init = (mode or "full").strip().lower()
        if mode_init not in ("full", "delta", "roi"):
            await websocket.close(code=4400)
            return

        try:
            crop_init = parse_rect(crop)
            roi_init = parse_rect(roi) or DEFAULT_ROI_RECT
        except ValueError:
            await websocket.close(code=4400)
            return

        await websocket.accept()
        cam = svc.camera_manager
        cam.acquire_viewer()
        closed = False
        cfg: Dict[str, Any] = {
            "w": int(w),
            "h": int(h),
            "q": int(q),
            "fps": max(0.5, min(30.0, float(fps))),
            "format": fmt_init,
            "mode": mode_init,
            "crop": crop_init,
            "roi": roi_init,
            "enhance": bool(enhance),
            "bg_fps": max(0.1, min(5.0, float(bg_fps))),
            "keyframe_sec": max(0.2, min(60.0, float(keyframe_sec))),
            "threshold": max(1, min(255, int(threshold))),
            "version": 0,
        }

        def _render_patch_packet(
            raw_jpeg: bytes,
            snap_cfg: Dict[str, Any],
            prev_rgb: Optional[np.ndarray],
            need_keyframe: bool,
        ) -> Tuple[Optional[bytes], Optional[np.ndarray], bool]:
            """
            Render a 12-byte-prefixed binary packet for `delta` or `roi` mode.
            Returns `(packet_bytes_or_None, updated_prev_rgb, sent_keyframe)`.
            """
            cur_rgb = decode_and_process_rgb(
                raw_jpeg,
                width=int(snap_cfg["w"]),
                height=int(snap_cfg["h"]),
                crop=snap_cfg["crop"],
                enhance=bool(snap_cfg["enhance"]),
            )
            fh, fw = int(cur_rgb.shape[0]), int(cur_rgb.shape[1])
            cur_fmt = str(snap_cfg["format"])
            is_rgb565 = cur_fmt == "rgb565"
            cur_q = int(snap_cfg["q"])
            cur_mode = str(snap_cfg["mode"])

            if cur_mode == "delta":
                force_kf = need_keyframe or prev_rgb is None or prev_rgb.shape != cur_rgb.shape
                if not force_kf:
                    bbox = compute_delta_bbox(
                        prev_rgb,
                        cur_rgb,
                        threshold=int(snap_cfg["threshold"]),
                    )
                    if bbox is None:
                        return (None, prev_rgb, False)
                    px, py, pw, ph = bbox
                    if (pw * ph) > 0.60 * (fw * fh):
                        force_kf = True
                    else:
                        patch_rgb = cur_rgb[py : py + ph, px : px + pw]
                        payload = encode_rgb_array(patch_rgb, quality=cur_q, fmt=cur_fmt)
                        hdr = pack_camera_patch_header(
                            px,
                            py,
                            pw,
                            ph,
                            is_keyframe=False,
                            is_rgb565=is_rgb565,
                        )
                        prev_rgb[py : py + ph, px : px + pw] = patch_rgb
                        return (hdr + payload, prev_rgb, False)

                payload = encode_rgb_array(cur_rgb, quality=cur_q, fmt=cur_fmt)
                hdr = pack_camera_patch_header(
                    0,
                    0,
                    fw,
                    fh,
                    is_keyframe=True,
                    is_rgb565=is_rgb565,
                )
                return (hdr + payload, cur_rgb.copy(), True)

            # mode == "roi"
            if need_keyframe:
                payload = encode_rgb_array(cur_rgb, quality=cur_q, fmt=cur_fmt)
                hdr = pack_camera_patch_header(
                    0,
                    0,
                    fw,
                    fh,
                    is_keyframe=True,
                    is_rgb565=is_rgb565,
                )
                return (hdr + payload, None, True)

            rx, ry, rw, rh = clamp_rect(snap_cfg["roi"], fw, fh, min_size=32, align=16)
            patch_rgb = cur_rgb[ry : ry + rh, rx : rx + rw]
            payload = encode_rgb_array(patch_rgb, quality=cur_q, fmt=cur_fmt)
            hdr = pack_camera_patch_header(
                rx,
                ry,
                rw,
                rh,
                is_keyframe=False,
                is_rgb565=is_rgb565,
            )
            return (hdr + payload, None, False)

        async def _sender_loop() -> None:
            last_seq = 0
            last_sent_mono = 0.0
            last_kf_mono = 0.0
            last_cfg_ver = -1
            prev_rgb: Optional[np.ndarray] = None

            while not closed:
                frame = await asyncio.to_thread(cam.wait_for_frame, last_seq, 1.0)
                if closed:
                    break
                if frame is None:
                    continue
                min_interval = 1.0 / float(cfg["fps"])
                now = time.monotonic()
                if last_sent_mono > 0.0:
                    rem = min_interval - (now - last_sent_mono)
                    if rem > 0.0:
                        await asyncio.sleep(rem)
                        if closed:
                            break
                        latest = cam.get_latest_frame()
                        if latest is not None and latest.seq > frame.seq:
                            frame = latest
                last_seq = frame.seq
                snap_cfg = dict(cfg)
                cur_ver = int(snap_cfg["version"])
                cur_mode = str(snap_cfg["mode"])

                if cur_mode == "full":
                    prev_rgb = None
                    last_kf_mono = 0.0
                    last_cfg_ver = cur_ver
                    last_sent_mono = time.monotonic()
                    data, _, _ = await asyncio.to_thread(
                        cam.render_frame_with_dims,
                        frame.data,
                        width=int(snap_cfg["w"]),
                        height=int(snap_cfg["h"]),
                        quality=int(snap_cfg["q"]),
                        fmt=str(snap_cfg["format"]),
                        crop=snap_cfg["crop"],
                        enhance=bool(snap_cfg["enhance"]),
                        frame_seq=frame.seq,
                    )
                    await websocket.send_bytes(data)
                    continue

                now_send = time.monotonic()
                if cur_ver != last_cfg_ver:
                    prev_rgb = None
                    last_kf_mono = 0.0
                    last_cfg_ver = cur_ver

                if cur_mode == "delta":
                    need_kf = (
                        prev_rgb is None
                        or last_kf_mono <= 0.0
                        or (now_send - last_kf_mono) >= float(snap_cfg["keyframe_sec"])
                    )
                else:  # roi
                    bg_interval = 1.0 / float(snap_cfg["bg_fps"])
                    need_kf = last_kf_mono <= 0.0 or (now_send - last_kf_mono) >= bg_interval

                packet, prev_rgb, sent_kf = await asyncio.to_thread(
                    _render_patch_packet,
                    frame.data,
                    snap_cfg,
                    prev_rgb,
                    need_kf,
                )
                if packet is None:
                    continue
                last_sent_mono = now_send
                if sent_kf:
                    last_kf_mono = now_send
                await websocket.send_bytes(packet)

        async def _receiver_loop() -> None:
            while not closed:
                raw_msg = await websocket.receive_text()
                if not raw_msg or not raw_msg.strip():
                    continue
                try:
                    payload = json.loads(raw_msg)
                except ValueError:
                    continue
                if not isinstance(payload, dict):
                    continue
                changed_visual = False
                if "w" in payload:
                    try:
                        new_w = int(payload["w"])
                        if new_w != cfg["w"]:
                            cfg["w"] = new_w
                            changed_visual = True
                    except (TypeError, ValueError):
                        pass
                if "h" in payload:
                    try:
                        new_h = int(payload["h"])
                        if new_h != cfg["h"]:
                            cfg["h"] = new_h
                            changed_visual = True
                    except (TypeError, ValueError):
                        pass
                if "q" in payload:
                    try:
                        cfg["q"] = int(payload["q"])
                    except (TypeError, ValueError):
                        pass
                if "fps" in payload:
                    try:
                        cfg["fps"] = max(0.5, min(30.0, float(payload["fps"])))
                    except (TypeError, ValueError):
                        pass
                if "bg_fps" in payload:
                    try:
                        cfg["bg_fps"] = max(0.1, min(5.0, float(payload["bg_fps"])))
                    except (TypeError, ValueError):
                        pass
                if "keyframe_sec" in payload:
                    try:
                        cfg["keyframe_sec"] = max(0.2, min(60.0, float(payload["keyframe_sec"])))
                    except (TypeError, ValueError):
                        pass
                if "threshold" in payload:
                    try:
                        cfg["threshold"] = max(1, min(255, int(payload["threshold"])))
                    except (TypeError, ValueError):
                        pass
                if "format" in payload:
                    fmt_up = str(payload["format"] or "").strip().lower()
                    if fmt_up == "jpg":
                        fmt_up = "jpeg"
                    if fmt_up in ("jpeg", "rgb565") and fmt_up != cfg["format"]:
                        cfg["format"] = fmt_up
                        changed_visual = True
                if "mode" in payload:
                    mode_up = str(payload["mode"] or "").strip().lower()
                    if mode_up in ("full", "delta", "roi") and mode_up != cfg["mode"]:
                        cfg["mode"] = mode_up
                        changed_visual = True
                if "enhance" in payload:
                    enh_up = _parse_bool(payload["enhance"], bool(cfg["enhance"]))
                    if enh_up != cfg["enhance"]:
                        cfg["enhance"] = enh_up
                        changed_visual = True
                if "crop" in payload:
                    try:
                        crop_up = parse_rect(payload["crop"])
                        if crop_up != cfg["crop"]:
                            cfg["crop"] = crop_up
                            changed_visual = True
                    except ValueError:
                        pass
                if "roi" in payload:
                    try:
                        roi_up = parse_rect(payload["roi"])
                        if roi_up is not None and roi_up != cfg["roi"]:
                            cfg["roi"] = roi_up
                            changed_visual = True
                    except ValueError:
                        pass
                if changed_visual:
                    cfg["version"] = int(cfg["version"]) + 1

        try:
            sender_task = asyncio.create_task(_sender_loop())
            receiver_task = asyncio.create_task(_receiver_loop())
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc is not None and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
        except WebSocketDisconnect:
            pass
        finally:
            closed = True
            cam.release_viewer()

    @router.get("/api/monitor/auth/info")
    def get_monitor_auth_info(request: Request) -> JSONResponse:
        local = is_local_request(request, tls_port=auth.tls_port)
        pub_ip = detect_public_ip() if local else None
        suggested_url = f"https://{pub_ip}:{auth.tls_port}" if pub_ip else ""
        return JSONResponse(
            content={
                "ok": True,
                "is_local": local,
                "tls_port": auth.tls_port,
                "tls_fingerprint_sha256": auth.get_tls_fingerprint(),
                "suggested_remote_url": suggested_url,
            },
            headers=no_store,
        )

    @router.post("/api/monitor/auth/pair")
    def post_monitor_auth_pair(req: AuthPairRequest, request: Request) -> JSONResponse:
        if not is_local_request(request, tls_port=auth.tls_port):
            raise HTTPException(
                status_code=403,
                detail="Device pairing is only allowed over a direct local network connection",
            )
        try:
            res = auth.pair_device(
                public_key_spki_b64=req.public_key_spki_b64,
                label=req.label,
                device_id=req.device_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(content=res, headers=no_store)

    @router.get("/api/monitor/auth/keys")
    def get_monitor_auth_keys(request: Request) -> JSONResponse:
        if not is_local_request(request, tls_port=auth.tls_port):
            raise HTTPException(
                status_code=403,
                detail="Key management is only available on a direct local network connection",
            )
        return JSONResponse(
            content={
                "ok": True,
                "keys": auth.list_keys(),
                "tls_port": auth.tls_port,
                "tls_fingerprint_sha256": auth.get_tls_fingerprint(),
            },
            headers=no_store,
        )

    @router.delete("/api/monitor/auth/keys/{key_id}")
    def delete_monitor_auth_key(key_id: str, request: Request) -> JSONResponse:
        if not is_local_request(request, tls_port=auth.tls_port):
            raise HTTPException(
                status_code=403,
                detail="Key management is only available on a direct local network connection",
            )
        removed = auth.revoke_key(key_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"Key '{key_id}' not found")
        return JSONResponse(
            content={"ok": True, "revoked": key_id, "keys": auth.list_keys()},
            headers=no_store,
        )

    @router.post("/api/monitor/auth/challenge")
    def post_monitor_auth_challenge(req: AuthChallengeRequest) -> JSONResponse:
        try:
            res = auth.create_challenge(
                key_id=req.key_id,
                public_key_spki_b64=req.public_key_spki_b64,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return JSONResponse(content=res, headers=no_store)

    @router.post("/api/monitor/auth/verify")
    def post_monitor_auth_verify(req: AuthVerifyRequest) -> JSONResponse:
        try:
            res = auth.verify_challenge(
                challenge_id=req.challenge_id,
                key_id=req.key_id,
                signature_b64=req.signature_b64,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return JSONResponse(content=res, headers=no_store)

    # ------------------------------------------------------------------
    # Direct Makera Z1 Job Submission & Tool-Change API (for CoinCAM)
    # ------------------------------------------------------------------
    @router.get("/api/z1/status")
    def get_z1_status() -> JSONResponse:
        return JSONResponse(content=svc.get_z1_api_status(), headers=no_store)

    def _parse_float_field(val: Any, name: str, default: float = 0.0) -> float:
        if val is None or (isinstance(val, str) and not val.strip()):
            return float(default)
        if isinstance(val, bool):
            raise ValueError(f"Field '{name}' must be a number")
        try:
            f = float(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid float for '{name}': {val!r}") from exc
        return f

    def _parse_opt_int_field(val: Any, name: str) -> Optional[int]:
        if val is None or (isinstance(val, str) and not val.strip()):
            return None
        if isinstance(val, bool):
            raise ValueError(f"Field '{name}' must be an integer")
        try:
            return int(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid integer for '{name}': {val!r}") from exc

    @router.post("/api/z1/jobs")
    async def post_z1_jobs(request: Request) -> JSONResponse:
        ctype = (request.headers.get("content-type") or "").lower()
        filename = ""
        raw_content: bytes = b""
        auto_z_probe = True
        xmin = 0.0
        ymin = 0.0
        z_probe_offset_x = 0.0
        z_probe_offset_y = 0.0
        auto_blow = True
        auto_blow_power: Optional[int] = None
        start = True
        bbox: Optional[Any] = None
        async_mode = _parse_bool(
            request.query_params.get("async") or request.query_params.get("async_mode"),
            False,
        )

        try:
            if "multipart/form-data" in ctype:
                form = await request.form()
                upload = form.get("file")
                if upload is None or not hasattr(upload, "read"):
                    raise ValueError("Missing 'file' field in multipart upload")
                filename = str(form.get("filename") or getattr(upload, "filename", None) or "").strip()
                raw_content = await upload.read()
                auto_z_probe = _parse_bool(form.get("auto_z_probe"), True)
                xmin = _parse_float_field(form.get("xmin"), "xmin", 0.0)
                ymin = _parse_float_field(form.get("ymin"), "ymin", 0.0)
                z_probe_offset_x = _parse_float_field(form.get("z_probe_offset_x"), "z_probe_offset_x", 0.0)
                z_probe_offset_y = _parse_float_field(form.get("z_probe_offset_y"), "z_probe_offset_y", 0.0)
                auto_blow = _parse_bool(form.get("auto_blow"), True)
                auto_blow_power = _parse_opt_int_field(form.get("auto_blow_power"), "auto_blow_power")
                start = _parse_bool(form.get("start"), True)
                if form.get("bbox") is not None:
                    raw_bbox = str(form.get("bbox") or "").strip()
                    if raw_bbox:
                        bbox = raw_bbox
                if form.get("async") is not None or form.get("async_mode") is not None:
                    async_mode = _parse_bool(form.get("async") or form.get("async_mode"), async_mode)
            else:
                try:
                    body = await request.json()
                except Exception as exc:
                    raise ValueError(f"Invalid JSON payload: {exc}") from exc
                if not isinstance(body, dict):
                    raise ValueError("Expected JSON object payload")

                filename = str(body.get("filename") or "").strip()
                if "content_b64" in body and body.get("content_b64") is not None:
                    try:
                        raw_content = base64.b64decode(str(body["content_b64"]), validate=True)
                    except Exception as exc:
                        raise ValueError(f"Invalid base64 in 'content_b64': {exc}") from exc
                elif "content" in body and body.get("content") is not None:
                    raw_content = str(body["content"]).encode("utf-8")
                elif "nc_text" in body and body.get("nc_text") is not None:
                    raw_content = str(body["nc_text"]).encode("utf-8")
                elif "file_path" in body or "path" in body:
                    local_path_raw = str(body.get("file_path") or body.get("path") or "").strip()
                    if not local_path_raw:
                        raise ValueError("Empty 'file_path' provided")
                    local_path = Path(local_path_raw)
                    if not local_path.is_file():
                        raise ValueError(f"Local file not found: {local_path_raw}")
                    raw_content = local_path.read_bytes()
                    if not filename:
                        filename = local_path.name
                else:
                    raise ValueError("Expected 'file' (multipart) or JSON with 'content', 'content_b64', or 'file_path'")

                auto_z_probe = _parse_bool(body.get("auto_z_probe"), True)
                xmin = _parse_float_field(body.get("xmin"), "xmin", 0.0)
                ymin = _parse_float_field(body.get("ymin"), "ymin", 0.0)
                z_probe_offset_x = _parse_float_field(body.get("z_probe_offset_x"), "z_probe_offset_x", 0.0)
                z_probe_offset_y = _parse_float_field(body.get("z_probe_offset_y"), "z_probe_offset_y", 0.0)
                auto_blow = _parse_bool(body.get("auto_blow"), True)
                auto_blow_power = _parse_opt_int_field(body.get("auto_blow_power"), "auto_blow_power")
                start = _parse_bool(body.get("start"), True)
                if "bbox" in body and body.get("bbox") is not None:
                    bbox = body.get("bbox")
                if "async" in body or "async_mode" in body:
                    async_mode = _parse_bool(body.get("async") if "async" in body else body.get("async_mode"), async_mode)

            if not filename:
                raise ValueError("Missing 'filename'")
            if not raw_content:
                raise ValueError("Uploaded .nc file is empty")
        except ValueError as exc:
            msg = str(exc) or "Invalid job submission request"
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )

        try:
            if async_mode:
                res = svc.start_z1_job_async(
                    filename=filename,
                    content=raw_content,
                    auto_z_probe=auto_z_probe,
                    xmin=xmin,
                    ymin=ymin,
                    z_probe_offset_x=z_probe_offset_x,
                    z_probe_offset_y=z_probe_offset_y,
                    auto_blow=auto_blow,
                    auto_blow_power=auto_blow_power,
                    start=start,
                    bbox=bbox,
                )
                return JSONResponse(status_code=202, content=res, headers=no_store)

            res = await asyncio.to_thread(
                svc.submit_z1_job,
                filename=filename,
                content=raw_content,
                auto_z_probe=auto_z_probe,
                xmin=xmin,
                ymin=ymin,
                z_probe_offset_x=z_probe_offset_x,
                z_probe_offset_y=z_probe_offset_y,
                auto_blow=auto_blow,
                auto_blow_power=auto_blow_power,
                start=start,
                bbox=bbox,
            )
        except Z1SoftLimitError as exc:
            msg = str(exc) or "Pre-flight soft-limit check failed"
            return JSONResponse(
                status_code=400,
                content={
                    "ok": False,
                    "error": msg,
                    "detail": msg,
                    "soft_limit_exceeded": True,
                    "violations": list(exc.violations),
                },
                headers=no_store,
            )
        except ValueError as exc:
            msg = str(exc) or "Invalid job parameters"
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except Z1TransferCancelledError as exc:
            msg = str(exc) or "Upload cancelled"
            return JSONResponse(
                status_code=409,
                content={"ok": False, "cancelled": True, "error": msg, "detail": msg},
                headers=no_store,
            )
        except Z1TransferRejectedError as exc:
            msg = str(exc) or "Makera Z1 rejected job submission"
            return JSONResponse(
                status_code=409,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except Z1TransferError as exc:
            msg = str(exc) or "Makera Z1 transfer failed"
            return JSONResponse(
                status_code=502,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        return JSONResponse(content=res, headers=no_store)

    @router.post("/api/z1/jobs/cancel")
    def post_z1_cancel_active_job() -> JSONResponse:
        try:
            res = svc.cancel_z1_job_task(None)
        except Z1TransferRejectedError as exc:
            msg = str(exc) or "No active upload to cancel"
            return JSONResponse(
                status_code=409,
                content={"ok": False, "cancelling": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except KeyError as exc:
            msg = str(exc)
            return JSONResponse(
                status_code=404,
                content={"ok": False, "cancelling": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        return JSONResponse(content=res, headers=no_store)

    @router.get("/api/z1/jobs/{job_id}")
    def get_z1_job_status(job_id: str) -> JSONResponse:
        task = svc.get_z1_job_task(job_id)
        if task is None:
            msg = f"Unknown Z1 job id: {job_id}"
            return JSONResponse(
                status_code=404,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        return JSONResponse(content=task, headers=no_store)

    @router.post("/api/z1/jobs/{job_id}/cancel")
    def post_z1_cancel_job(job_id: str) -> JSONResponse:
        try:
            res = svc.cancel_z1_job_task(job_id)
        except Z1TransferRejectedError as exc:
            msg = str(exc) or "No active upload to cancel"
            return JSONResponse(
                status_code=409,
                content={"ok": False, "cancelling": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except KeyError as exc:
            msg = str(exc)
            return JSONResponse(
                status_code=404,
                content={"ok": False, "cancelling": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        return JSONResponse(content=res, headers=no_store)

    @router.post("/api/z1/tool-change/confirm")
    async def post_z1_confirm_tool_change() -> JSONResponse:
        try:
            res = await asyncio.to_thread(svc.confirm_tool_change)
        except Z1TransferRejectedError as exc:
            msg = str(exc) or "Makera Z1 is not waiting for a manual tool change"
            return JSONResponse(
                status_code=409,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        except Z1TransferError as exc:
            msg = str(exc) or "Failed to confirm tool change on Makera Z1"
            return JSONResponse(
                status_code=502,
                content={"ok": False, "error": msg, "detail": msg},
                headers=no_store,
            )
        return JSONResponse(content=res, headers=no_store)

    return router


__all__ = [
    "CameraControlRequest",
    "ConnectRequest",
    "DemoControlRequest",
    "MachineActionRequest",
    "SdDownloadRequest",
    "SdReloadRequest",
    "SelectJobRequest",
    "create_core_monitor_router",
    "detect_lan_ip",
    "resolve_lan_base_url",
    "resolve_lan_host_and_port",
]
