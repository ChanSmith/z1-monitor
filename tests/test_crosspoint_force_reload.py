from __future__ import annotations

import datetime as dt
import io
import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List
import zipfile

from fastapi.testclient import TestClient
import pytest

from z1_monitor.app import create_app
from z1_monitor.core.models import MonitorStatus, SdTransferProgress
from z1_monitor.core.protocol import Z1TransferError, Z1TransferRejectedError
from z1_monitor.core.service import MonitorService
from z1_monitor.displays import crosspoint as crosspoint_mod


REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT / "devices" / "xteink_crosspoint_plugin"
URL_SAFE_ID_RE = re.compile(r"^[a-z0-9-]+$")
M6_RE = re.compile(r"\bM6\b", re.IGNORECASE)


def _make_isolated_service(tmp_path: Path, name: str = "xp_reload") -> MonitorService:
    sub = tmp_path / name
    sub.mkdir(parents=True, exist_ok=True)
    return MonitorService(
        start_discovery=False,
        uploads_dir=sub / "uploads",
        persistence_path=sub / "monitor_connection.json",
    )


def test_crosspoint_device_json_readme_and_version_sync_contract(tmp_path: Path) -> None:
    """
    Verify `devices/xteink_crosspoint_plugin/` schema, size budgets, zero `"M6"` strings,
    and byte-exact synchronization between disk files, `.version_state.json`, and `plugin.zip`.
    """
    manifest_bytes_before = (PLUGIN_DIR / "manifest.json").read_bytes()
    state_bytes_before = (PLUGIN_DIR / ".version_state.json").read_bytes()

    dev_raw = (PLUGIN_DIR / "device.json").read_bytes()
    assert 0 < len(dev_raw) <= 8192
    dev_doc = json.loads(dev_raw.decode("utf-8"))

    browse = dev_doc["browse"]
    assert browse["format"] == "json"
    assert browse["url"] == "http://{cfg.host}:{cfg.port}/api/monitor/crosspoint/catalog.json"
    assert browse["page_size"] == 10
    fields = browse["fields"]
    assert fields == {
        "id": "id",
        "title": "title",
        "author": "author",
        "description": "description",
        "url": "download_url",
        "details_url": "details_url",
        "details_format": "details_format",
    }

    dl = dev_doc["download"]
    assert dl["url"] == "http://{cfg.host}:{cfg.port}/api/monitor/crosspoint/detail?item={id}&fetch=1"
    assert "{item.id}" not in dl["url"]
    assert dl["method"] == "GET"
    assert dl["dest_dir"] == "/.crosspoint/plugins/z1-monitor/snapshots"
    assert dl["filename"] == "z1_status_snapshot.html"

    sleep_ev = dev_doc["events"]["sleep.enter"]
    assert "toast" not in sleep_ev
    assert sleep_ev["download"]["dest"] == "/sleep.bmp"

    readme_raw = (PLUGIN_DIR / "README.md").read_bytes()
    assert 0 < len(readme_raw) <= 16384
    readme_txt = readme_raw.decode("utf-8")
    assert "Force Reload .NC" in readme_txt
    assert "Fetch" in readme_txt

    cfg_raw = (PLUGIN_DIR / "config.json").read_bytes()
    assert 0 < len(cfg_raw) <= 2048 and cfg_raw.endswith(b"\n")
    cfg_doc = json.loads(cfg_raw.decode("utf-8"))
    assert all(type(v) in (str, int) for v in cfg_doc.values())

    for fname in ("manifest.json", "device.json", "config.json", "plugin.js", "README.md"):
        content_txt = (PLUGIN_DIR / fname).read_text(encoding="utf-8")
        assert M6_RE.search(content_txt) is None, f"Raw M6 jargon found in {fname}"

    expected_sha = crosspoint_mod.compute_crosspoint_plugin_content_sha256(PLUGIN_DIR)
    state_doc = json.loads(state_bytes_before.decode("utf-8"))
    manifest_doc = json.loads(manifest_bytes_before.decode("utf-8"))
    assert state_doc["version"] == manifest_doc["version"]
    assert state_doc["content_sha256"] == expected_sha

    sync_res = crosspoint_mod.sync_crosspoint_plugin_version(PLUGIN_DIR)
    assert sync_res["bumped"] is False
    assert sync_res["version"] == manifest_doc["version"]
    assert (PLUGIN_DIR / "manifest.json").read_bytes() == manifest_bytes_before
    assert (PLUGIN_DIR / ".version_state.json").read_bytes() == state_bytes_before

    svc = _make_isolated_service(tmp_path, "zip_check")
    try:
        client = TestClient(create_app(service=svc))
        r_zip = client.get("/api/monitor/crosspoint/plugin.zip")
        assert r_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
            for fname in ("manifest.json", "device.json", "plugin.js", "README.md"):
                assert zf.read(f"z1-monitor/{fname}") == (PLUGIN_DIR / fname).read_bytes()
            zip_cfg = json.loads(zf.read("z1-monitor/config.json").decode("utf-8"))
            assert all(type(v) in (str, int) for v in zip_cfg.values())
    finally:
        svc.shutdown()

    assert (PLUGIN_DIR / "manifest.json").read_bytes() == manifest_bytes_before
    assert (PLUGIN_DIR / ".version_state.json").read_bytes() == state_bytes_before


def test_crosspoint_catalog_force_reload_entry_states_and_dict_parity(tmp_path: Path) -> None:
    """
    Verify `force-reload-nc` appears at Row 3 (Page 1), updates title/description across
    idle, loaded-job, and active `sd_transfer` states, populates `download_url` on every row,
    and preserves exact `MonitorStatus` vs `dict` determinism.
    """
    fixed_now = dt.datetime(2026, 11, 14, 18, 15, 0).astimezone()
    base_url = "http://192.168.1.42:8421"

    svc = _make_isolated_service(tmp_path, "cat_parity")
    try:
        # 1. Idle / unloaded state (clear built-in selection to verify unloaded fallback title)
        st_unloaded = MonitorStatus()
        cat_idle = crosspoint_mod._build_crosspoint_catalog(st_unloaded, base_url, dt_now=fixed_now)
        assert cat_idle == crosspoint_mod._build_crosspoint_catalog(
            st_unloaded.to_dict(), base_url, dt_now=fixed_now
        )
        assert len(cat_idle["items"]) >= 3
        row3_idle = cat_idle["items"][2]
        assert row3_idle["id"] == "force-reload-nc"
        assert row3_idle["title"] == "[ACTION] Force Reload .NC from CNC"
        assert row3_idle["author"] == "Press Fetch to re-download .nc from machine"
        assert "Source: none" in row3_idle["description"]
        assert row3_idle["details_url"] == f"{base_url}/api/monitor/crosspoint/detail?item=force-reload-nc"
        assert "fetch=1" not in row3_idle["details_url"]
        assert (
            row3_idle["download_url"]
            == f"{base_url}/api/monitor/crosspoint/detail?item=force-reload-nc&fetch=1"
        )

        # 2. Active Demo job state -> Row 3 on Page 1 (`index == 2 < page_size == 10`)
        svc.start_demo(speed_mult=0.0001)
        svc.demo_seek_pct(25.0)
        st_demo = svc.get_status_model(base_url=base_url)
        st_demo_dict = st_demo.to_dict()

        cat_dc = crosspoint_mod._build_crosspoint_catalog(st_demo, base_url, dt_now=fixed_now)
        cat_dt = crosspoint_mod._build_crosspoint_catalog(st_demo_dict, base_url, dt_now=fixed_now)
        assert cat_dc == cat_dt

        ids = [it["id"] for it in cat_dc["items"]]
        assert ids[1] == "machine-telemetry"
        assert ids[2] == "force-reload-nc"
        assert ids.index("force-reload-nc") < 10  # Guaranteed Page 1 visibility!

        for item in cat_dc["items"]:
            assert URL_SAFE_ID_RE.match(item["id"]), f"Non-URL-safe catalog id: {item['id']!r}"
            assert item["download_url"] == (
                f"{base_url}/api/monitor/crosspoint/detail?item={item['id']}&fetch=1"
            )
            assert item["details_format"] == "html"
            assert M6_RE.search(json.dumps(item)) is None

        expected_fname = st_demo.machine.sd_filename or st_demo.job.filename
        assert expected_fname
        assert cat_dc["items"][2]["title"] == f"[ACTION] Force Reload .NC ({expected_fname})"

        # 3. Active SD transfer state -> `[SYNCING <pct>%] Reloading <filename>`
        st_sync = MonitorStatus.from_dict(st_demo_dict)
        st_sync.sd_transfer = SdTransferProgress(
            active=True,
            filename="eagle_relief_obv.nc",
            done_blocks=12,
            total_blocks=28,
            bytes_downloaded=98304,
            pct=42.8,
        )
        cat_sync = crosspoint_mod._build_crosspoint_catalog(st_sync, base_url, dt_now=fixed_now)
        assert cat_sync == crosspoint_mod._build_crosspoint_catalog(
            st_sync.to_dict(), base_url, dt_now=fixed_now
        )
        assert cat_sync["items"][2]["title"] == "[SYNCING 43%] Reloading eagle_relief_obv.nc"
        assert "12/28 blocks" in cat_sync["items"][2]["description"]

        # Fallback when `sd_transfer.filename` is None
        st_sync_noname = MonitorStatus.from_dict(st_demo_dict)
        st_sync_noname.sd_transfer = SdTransferProgress(active=True, filename=None, pct=15.0)
        cat_sync_noname = crosspoint_mod._build_crosspoint_catalog(
            st_sync_noname, base_url, dt_now=fixed_now
        )
        assert cat_sync_noname["items"][2]["title"] == "[SYNCING 15%] Reloading CNC file"

        # 4. `_build_crosspoint_detail_html` 1-arg backward compatibility + notice support + dict parity
        det_1arg_dc = crosspoint_mod._build_crosspoint_detail_html(st_demo, dt_now=fixed_now)
        det_1arg_dt = crosspoint_mod._build_crosspoint_detail_html(st_demo_dict, dt_now=fixed_now)
        assert det_1arg_dc == det_1arg_dt
        assert M6_RE.search(det_1arg_dc) is None

        det_with_tuple = crosspoint_mod._build_crosspoint_detail_html(
            st_demo,
            notice=("Reload Banner", "Triggered at M6 boundary cleanly"),
            dt_now=fixed_now,
        )
        assert "<h2>Reload Banner</h2>" in det_with_tuple
        assert M6_RE.search(det_with_tuple) is None
    finally:
        svc.shutdown()


def test_crosspoint_detail_vs_fetch_endpoint_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify HTTP endpoint behavior on `GET /api/monitor/crosspoint/detail`:
      - Viewing Details (`fetch=0` or omitted) NEVER triggers `request_sd_reload`.
      - Pressing Fetch on non-action rows (`?item=machine-telemetry&fetch=1`) NEVER triggers reload.
      - Pressing Fetch on `force-reload-nc` (`?item=force-reload-nc&fetch=1`) calls
        `svc.request_sd_reload(select=True, wait_sec=1.5)` and maps:
          * `completed` -> 200 OK HTML confirmation
          * `started` / `in_progress` -> 200 OK fast non-blocking HTML notice
          * `ValueError` -> 400 non-empty HTML (> 200 B)
          * `Z1TransferRejectedError` -> 409 non-empty HTML (> 200 B)
          * `Z1TransferError` -> 502 non-empty HTML (> 200 B)
    """
    svc = _make_isolated_service(tmp_path, "endpoint_matrix")
    try:
        svc.start_demo(speed_mult=0.0001)
        svc.demo_seek_pct(30.0)

        calls: List[Dict[str, Any]] = []
        mode_box: Dict[str, Any] = {
            "behavior": "completed",
            "filename": "coincam_demo_medallion_40mm.nc",
        }

        def _stub_request_sd_reload(
            path: str | None = None,
            select: bool = True,
            wait_sec: float = 1.5,
        ) -> Dict[str, Any]:
            calls.append({"path": path, "select": select, "wait_sec": wait_sec})
            beh = mode_box["behavior"]
            if beh == "completed":
                return {
                    "ok": True,
                    "state": "completed",
                    "filename": mode_box["filename"],
                    "path": f"/sd/gcodes/{mode_box['filename']}",
                    "sd_transfer": svc._sd_transfer_progress.to_dict(),
                }
            if beh in ("started", "in_progress"):
                with svc._lock:
                    svc._sd_transfer_progress = SdTransferProgress(
                        active=True,
                        filename=mode_box["filename"],
                        done_blocks=4,
                        total_blocks=40,
                        bytes_downloaded=32768,
                        pct=10.0,
                    )
                return {
                    "ok": True,
                    "state": beh,
                    "filename": mode_box["filename"],
                    "path": f"/sd/gcodes/{mode_box['filename']}",
                    "sd_transfer": svc._sd_transfer_progress.to_dict(),
                }
            if beh == "value_error":
                raise ValueError("Invalid SD path ../bad.nc")
            if beh == "rejected":
                raise Z1TransferRejectedError("E_STATES: CNC busy at M6 pause or disconnected")
            if beh == "transfer_error":
                raise Z1TransferError("Socket timed out reading SD block 7")
            raise AssertionError(f"Unexpected behavior: {beh}")

        monkeypatch.setattr(svc, "request_sd_reload", _stub_request_sd_reload, raising=False)
        client = TestClient(create_app(service=svc))

        # 1. Simulate CrossPoint catalog browse + template expansion
        r_cat = client.get("/api/monitor/crosspoint/catalog.json")
        assert r_cat.status_code == 200
        assert "no-store" in (r_cat.headers.get("cache-control") or "").lower()
        cat_items = r_cat.json()["items"]
        reload_item = next(it for it in cat_items if it["id"] == "force-reload-nc")
        assert cat_items.index(reload_item) == 2

        # 2. Plain `/detail`, Details view (`fetch` omitted / `fetch=0`), and other rows with `fetch=1`
        for non_trigger_url in (
            "/api/monitor/crosspoint/detail",
            "/api/monitor/crosspoint/detail?item=force-reload-nc",
            "/api/monitor/crosspoint/detail?item=force-reload-nc&fetch=0",
            "/api/monitor/crosspoint/detail?item=machine-telemetry&fetch=1",
            "/api/monitor/crosspoint/detail?item=op-0&fetch=1",
        ):
            r_nt = client.get(non_trigger_url)
            assert r_nt.status_code == 200
            assert len(r_nt.content) > 200
            assert "no-store" in (r_nt.headers.get("cache-control") or "").lower()
            assert M6_RE.search(r_nt.text) is None
        assert calls == [], "Viewing Details or fetching non-action rows MUST NOT trigger SD reload!"

        r_details_help = client.get("/api/monitor/crosspoint/detail?item=force-reload-nc")
        assert "[ACTION] Force Reload .NC" in r_details_help.text
        assert "Fetch" in r_details_help.text

        # 3. `fetch=1` -> `completed` (200 OK)
        mode_box["behavior"] = "completed"
        r_done = client.get("/api/monitor/crosspoint/detail?item=force-reload-nc&fetch=1")
        assert r_done.status_code == 200
        assert len(calls) == 1
        assert calls[-1] == {"path": None, "select": True, "wait_sec": 1.5}
        assert "Reloaded coincam_demo_medallion_40mm.nc from CNC SD" in r_done.text
        assert len(r_done.content) > 200
        assert M6_RE.search(r_done.text) is None

        # 4. `fetch=1` -> `started` & `in_progress` (200 OK fast non-blocking response)
        for bg_state in ("started", "in_progress"):
            mode_box["behavior"] = bg_state
            t0 = time.monotonic()
            r_bg = client.get("/api/monitor/crosspoint/detail?item=force-reload-nc&fetch=1")
            elapsed = time.monotonic() - t0
            assert r_bg.status_code == 200
            assert elapsed < 1.0
            assert "Re-downloading coincam_demo_medallion_40mm.nc from CNC SD in background..." in r_bg.text
            assert len(r_bg.content) > 200
            assert M6_RE.search(r_bg.text) is None

        # While `sd_transfer.active` is True, `catalog.json` reflects `[SYNCING 10%]`
        r_cat_sync = client.get("/api/monitor/crosspoint/catalog.json")
        sync_row = next(it for it in r_cat_sync.json()["items"] if it["id"] == "force-reload-nc")
        assert sync_row["title"] == "[SYNCING 10%] Reloading coincam_demo_medallion_40mm.nc"

        with svc._lock:
            svc._sd_transfer_progress = SdTransferProgress()

        # 5. Error mappings (`ValueError` -> 400, `Z1TransferRejectedError` -> 409, `Z1TransferError` -> 502)
        for beh, exp_code, exp_heading in (
            ("value_error", 400, "CNC SD Reload Invalid Path"),
            ("rejected", 409, "CNC SD Reload Unavailable"),
            ("transfer_error", 502, "CNC SD Reload Failed"),
        ):
            mode_box["behavior"] = beh
            r_err = client.get("/api/monitor/crosspoint/detail?item=force-reload-nc&fetch=1")
            assert r_err.status_code == exp_code
            assert len(r_err.content) > 200, "Error HTML body must exceed 200 B for CrossPoint HttpDownloader"
            assert exp_heading in r_err.text
            assert "Makera Z1 Job Monitor" in r_err.text
            assert "no-store" in (r_err.headers.get("cache-control") or "").lower()
            assert M6_RE.search(r_err.text) is None
    finally:
        svc.shutdown()


def test_crosspoint_force_reload_end_to_end_with_monitor_service(tmp_path: Path) -> None:
    """
    End-to-end integration test exercising CrossPoint's `device.json` download URL template
    against a real isolated `MonitorService` (disconnected -> 409, Demo active -> 200 OK).
    """
    if not hasattr(MonitorService, "request_sd_reload"):
        pytest.skip("MonitorService.request_sd_reload not yet merged from core-author")

    dev_doc = json.loads((PLUGIN_DIR / "device.json").read_text(encoding="utf-8"))
    dl_template = dev_doc["download"]["url"]

    svc = _make_isolated_service(tmp_path, "e2e_service")
    try:
        client = TestClient(create_app(service=svc))

        # Expand CrossPoint's `download.url` template for `id="force-reload-nc"`
        expanded_url = (
            dl_template.replace("http://{cfg.host}:{cfg.port}", "")
            .replace("{id}", "force-reload-nc")
        )
        assert expanded_url == "/api/monitor/crosspoint/detail?item=force-reload-nc&fetch=1"

        # 1. Disconnected -> `request_sd_reload` raises `Z1TransferRejectedError` -> HTTP 409
        r_disc = client.get(expanded_url)
        assert r_disc.status_code == 409
        assert len(r_disc.content) > 200
        assert M6_RE.search(r_disc.text) is None

        # 2. Demo mode active -> `request_sd_reload` reloads demo SD `.nc` -> HTTP 200
        assert client.post("/api/monitor/demo", json={"action": "start", "speed_mult": 0.1}).status_code == 200
        r_ok = client.get(expanded_url)
        assert r_ok.status_code == 200
        assert len(r_ok.content) > 200
        assert "Reloaded " in r_ok.text or "Re-downloading " in r_ok.text
        assert M6_RE.search(r_ok.text) is None
    finally:
        svc.shutdown()
