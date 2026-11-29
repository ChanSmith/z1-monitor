from __future__ import annotations

import argparse
import asyncio
import atexit
import os
import threading
import webbrowser

import uvicorn

from z1_monitor.__main__ import _serve_dual, default_persistence_path
from z1_monitor.app import create_app
from z1_monitor.core.auth import AUTH_MANAGER
from z1_monitor.core.service import MONITOR_SERVICE, detect_lan_ip


def main() -> None:
    default_port = int(os.environ.get("Z1_MONITOR_PORT") or "8421")
    default_tls_port = int(os.environ.get("Z1_MONITOR_TLS_PORT") or "8443")
    parser = argparse.ArgumentParser(
        description="Launch the Makera Z1 Live CNC Monitor & Multi-ESP32 Display Server"
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument(
        "--port",
        type=int,
        default=default_port,
        help=f"Bind port (default: {default_port} or Z1_MONITOR_PORT)",
    )
    parser.add_argument(
        "--tls-port",
        type=int,
        default=default_tls_port,
        help=f"Pinned-TLS HTTPS bind port (default: {default_tls_port} or Z1_MONITOR_TLS_PORT)",
    )
    parser.add_argument(
        "--tls",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable the remote Pinned-TLS HTTPS listener (default: enabled; use --no-tls to disable)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open the web monitor in the default browser on launch",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable Uvicorn auto-reload for development",
    )
    args = parser.parse_args()

    lan_ip = detect_lan_ip()
    local_url = f"http://{args.host}:{args.port}/monitor"
    print(f"Makera Z1 Monitor starting on {local_url}")
    print(f"Phone / ESP32 LAN URL:        http://{lan_ip}:{args.port}/monitor")
    print(f"Compact ESP32 Summary JSON:   http://{lan_ip}:{args.port}/api/monitor/summary")
    print(f"Real-time ESP32 WebSocket:    ws://{lan_ip}:{args.port}/api/monitor/ws")

    if not args.no_browser and not args.reload:
        threading.Timer(1.0, lambda: webbrowser.open(local_url)).start()

    if args.reload:
        # Let the uvicorn reload worker own persistence, TCP :2222 auto-reconnect,
        # UDP :3333 discovery, and (when enabled) the companion Pinned-TLS HTTPS listener.
        os.environ["Z1_MONITOR_TLS_PORT"] = str(args.tls_port)
        os.environ["Z1_MONITOR_TLS_HOST"] = str(args.host)
        os.environ["Z1_MONITOR_RELOAD_TLS"] = "1" if args.tls else "0"
        MONITOR_SERVICE.shutdown()
        uvicorn.run(
            "z1_monitor.app:create_app",
            factory=True,
            host=args.host,
            port=args.port,
            reload=True,
        )
        return

    persistence_path = default_persistence_path()
    MONITOR_SERVICE.configure_persistence(persistence_path, auto_restore=True)
    AUTH_MANAGER.configure_cache_dir(persistence_path.parent, tls_port=args.tls_port)
    atexit.register(MONITOR_SERVICE.shutdown)

    app = create_app()
    if not args.tls:
        uvicorn.run(app, host=args.host, port=args.port)
        return

    cert_path, key_path, tls_fp = AUTH_MANAGER.ensure_tls_identity(extra_san_ips=[lan_ip])
    print(f"Remote Pinned-TLS HTTPS port: https://0.0.0.0:{args.tls_port} (forward this port)")
    print(f"Pinned TLS SHA-256:           {tls_fp}")
    asyncio.run(
        _serve_dual(
            app=app,
            host=args.host,
            http_port=args.port,
            tls_port=args.tls_port,
            cert_path=cert_path,
            key_path=key_path,
        )
    )


if __name__ == "__main__":
    main()
