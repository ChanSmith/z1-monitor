from __future__ import annotations

import asyncio
import atexit
from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .core.auth import AUTH_MANAGER, MonitorAuthManager, is_local_request
from .core.service import MONITOR_SERVICE, MonitorService, detect_lan_ip
from .router import create_monitor_router

_NO_STORE_VALUE = "no-store, no-cache, must-revalidate, max-age=0"
_LOCAL_LAN_ORIGIN_REGEX = (
    r"^https?://("
    r"localhost|127\.0\.0\.1|\[::1\]|"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
    r"100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}|"
    r"[A-Za-z0-9-]+\.local"
    r")(:\d+)?$"
)
_REMOTE_PUBLIC_PATHS = frozenset(
    {
        "/healthz",
        "/api/monitor/auth/challenge",
        "/api/monitor/auth/verify",
    }
)


def _default_persistence_path() -> Path:
    repo_root = Path(__file__).resolve().parent.parent
    cache_dir = Path(
        os.environ.get("Z1_MONITOR_CACHE_DIR")
        or (repo_root / ".z1_monitor_cache")
    )
    return cache_dir / "monitor_connection.json"


def create_app(
    service: Optional[MonitorService] = None,
    static_dir: Optional[Path | str] = None,
    plugin_dir: Optional[Path | str] = None,
    enable_displays: bool = True,
    auth_manager: Optional[MonitorAuthManager] = None,
) -> FastAPI:
    """Build the standalone Makera Z1 Monitor & multi-ESP32 display FastAPI application."""
    svc = service or MONITOR_SERVICE
    auth = auth_manager or AUTH_MANAGER
    # Ensure persistence & auto-reconnect are active even when launched via
    # `uvicorn --reload` / `z1_monitor.app:create_app` factory worker subprocesses
    # (which bypass `run.py` / `__main__.py`). Never runs for isolated test services.
    if (
        service is None
        and "PYTEST_CURRENT_TEST" not in os.environ
        and getattr(svc, "_persistence_path", None) is None
    ):
        persistence_path = _default_persistence_path()
        svc.configure_persistence(persistence_path, auto_restore=True)
        if auth_manager is None:
            tls_port = int(os.environ.get("Z1_MONITOR_TLS_PORT") or "8443")
            auth.configure_cache_dir(persistence_path.parent, tls_port=tls_port)
        atexit.register(svc.shutdown)

    reload_tls_enabled = (
        service is None
        and "PYTEST_CURRENT_TEST" not in os.environ
        and os.environ.get("Z1_MONITOR_RELOAD_TLS") == "1"
    )

    lifespan_cm = None
    if reload_tls_enabled:
        @asynccontextmanager
        async def _reload_tls_lifespan(target_app: FastAPI):
            import uvicorn

            tls_host = (os.environ.get("Z1_MONITOR_TLS_HOST") or "0.0.0.0").strip() or "0.0.0.0"
            tls_port = int(os.environ.get("Z1_MONITOR_TLS_PORT") or "8443")
            lan_ip = detect_lan_ip()
            extra_ips = [ip for ip in {lan_ip, tls_host} if ip and ip not in ("0.0.0.0", "::")]
            cert_path, key_path, tls_fp = auth.ensure_tls_identity(extra_san_ips=extra_ips)
            print(f"Remote Pinned-TLS HTTPS port: https://{tls_host}:{tls_port} (forward this port)", flush=True)
            print(f"Pinned TLS SHA-256:           {tls_fp}", flush=True)
            tls_cfg = uvicorn.Config(
                target_app,
                host=tls_host,
                port=tls_port,
                ssl_certfile=str(cert_path),
                ssl_keyfile=str(key_path),
                log_level="info",
                lifespan="off",
            )
            tls_srv = uvicorn.Server(tls_cfg)
            tls_srv.install_signal_handlers = lambda: None  # type: ignore[method-assign]
            tls_task = asyncio.create_task(tls_srv.serve())
            try:
                yield
            finally:
                tls_srv.should_exit = True
                try:
                    await asyncio.wait_for(tls_task, timeout=5.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    tls_task.cancel()

        lifespan_cm = _reload_tls_lifespan

    app = FastAPI(
        title="Makera Z1 Live Job & Multi-ESP32 Display Monitor",
        version="1.0.0",
        lifespan=lifespan_cm,
    )
    extra_cors_origins = [
        o.strip()
        for o in (os.environ.get("Z1_MONITOR_CORS_ORIGINS") or "").split(",")
        if o.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=extra_cors_origins,
        allow_origin_regex=_LOCAL_LAN_ORIGIN_REGEX,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def enforce_remote_auth_and_no_cache(request: Request, call_next):
        path = request.url.path
        if (
            request.method != "OPTIONS"
            and path not in _REMOTE_PUBLIC_PATHS
            and not is_local_request(request, tls_port=auth.tls_port)
        ):
            auth_hdr = (request.headers.get("authorization") or "").strip()
            token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
            if not auth.validate_token(token):
                return JSONResponse(
                    status_code=401,
                    content={
                        "ok": False,
                        "error": "auth_required",
                        "auth_url": "/api/monitor/auth/challenge",
                    },
                    headers={"Cache-Control": _NO_STORE_VALUE},
                )

        response = await call_next(request)
        if path in ("/", "/monitor", "/monitor/", "/healthz") or path.startswith("/static"):
            response.headers["Cache-Control"] = _NO_STORE_VALUE
        return response

    repo_root = Path(__file__).resolve().parent.parent
    resolved_static = (
        Path(static_dir).resolve()
        if static_dir is not None
        else (repo_root / "static")
    )

    app.include_router(
        create_monitor_router(
            service=svc,
            static_dir=resolved_static,
            plugin_dir=plugin_dir,
            enable_displays=enable_displays,
            auth_manager=auth,
        )
    )

    if resolved_static.is_dir():
        app.mount("/static", StaticFiles(directory=str(resolved_static)), name="static")

    @app.get("/", include_in_schema=False)
    def root_redirect() -> RedirectResponse:
        return RedirectResponse(
            url="/monitor",
            headers={"Cache-Control": _NO_STORE_VALUE},
        )

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        return JSONResponse(
            content={"ok": True, "service": "z1-monitor"},
            headers={"Cache-Control": _NO_STORE_VALUE},
        )

    return app


create_standalone_app = create_app

__all__ = [
    "create_app",
    "create_standalone_app",
]
