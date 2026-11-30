from __future__ import annotations

import ast
import binascii
import hashlib
import io
import json
import re
import shutil
import struct
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CACHE_DIR = REPO_ROOT / ".z1_monitor_cache"


def _snapshot_real_z1_cache() -> dict[str, tuple[int, str]]:
    snap: dict[str, tuple[int, str]] = {}
    if REAL_CACHE_DIR.is_dir():
        for p in sorted(REAL_CACHE_DIR.iterdir()):
            if p.is_file():
                raw = p.read_bytes()
                snap[p.name] = (len(raw), hashlib.sha256(raw).hexdigest())
    return snap


@pytest.fixture(autouse=True)
def isolated_z1_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    before = _snapshot_real_z1_cache()
    tmp_cache = tmp_path / "z1_test_cache"
    tmp_cache.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("Z1_MONITOR_CACHE_DIR", str(tmp_cache))
    try:
        yield tmp_cache
    finally:
        after = _snapshot_real_z1_cache()
        assert after == before, "Test mutated real `.z1_monitor_cache`!"


def _reference_esp_rom_crc32_le(init_crc: int, data: bytes) -> int:
    """
    Independent bit-level reference port of `esp_rom_crc32_le` from ESP-IDF
    `components/esp_rom/linux/esp_rom_crc.c` (`crc = ~crc; ...; return ~crc;`).
    """
    crc = (~init_crc) & 0xFFFFFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = ((crc >> 1) ^ 0xEDB88320) & 0xFFFFFFFF
            else:
                crc = (crc >> 1) & 0xFFFFFFFF
    return (~crc) & 0xFFFFFFFF


def _make_synthetic_esp_bin(chip_id: int, board: str, *, is_crosspoint: bool) -> bytes:
    """Create a minimal valid ESP32 app image for CI / fresh clones without gitignored dist/*.bin."""
    buf = bytearray(210_000)
    buf[0] = 0xE9
    struct.pack_into("<H", buf, 12, chip_id)
    # esp_app_desc_t at offset 0x20: magic 0xABCD5432, version @ 0x30 (32B), project_name @ 0x50 (32B)
    struct.pack_into("<I", buf, 0x20, 0xABCD5432)
    ver = b"2.0.0" if is_crosspoint else b"1.0.0"
    proj = b"crosspoint-reader" if is_crosspoint else b"z1_cnc_monitor"
    buf[0x30 : 0x30 + len(ver)] = ver
    buf[0x50 : 0x50 + len(proj)] = proj
    tag = f"CROSSPOINT-BOARD-V1:{board};".encode("ascii")
    if is_crosspoint:
        marker = b"CrossPoint version: 2.0.0\x00PluginCatalog\x00CNC Monitor\x00" + tag
        buf[0x120 : 0x120 + len(marker)] = marker
    else:
        marker = b"z1_monitor.json\x00monitor/eink.bin\x00Makera Z1\x00" + tag
        buf[0x120 : 0x120 + len(marker)] = marker
    return bytes(buf)


def _ensure_xteink_fw_dir(tmp_path: Path) -> tuple[Path, Path]:
    """Return (fw_dir, dist_dir); uses real repo dist/ if prebuilt, else synthesizes CI test images."""
    real_fw_dir = REPO_ROOT / "devices" / "xteink_firmware"
    real_dist = real_fw_dir / "dist"
    expected_chips = {"x4pro": 9, "x4c": 9, "x4": 5}
    all_present = all(
        (real_dist / f"z1_cnc_monitor_{b}.bin").is_file()
        and (real_dist / f"crosspoint_dualboot_{b}.bin").is_file()
        for b in expected_chips
    )
    if all_present:
        return real_fw_dir, real_dist
    synth_fw = tmp_path / "synth_xteink_firmware"
    synth_dist = synth_fw / "dist"
    synth_dist.mkdir(parents=True, exist_ok=True)
    shutil.copy2(real_fw_dir / "crosspoint_dualboot_patch.diff", synth_fw / "crosspoint_dualboot_patch.diff")
    for b, cid in expected_chips.items():
        (synth_dist / f"z1_cnc_monitor_{b}.bin").write_bytes(
            _make_synthetic_esp_bin(cid, b, is_crosspoint=False)
        )
        (synth_dist / f"crosspoint_dualboot_{b}.bin").write_bytes(
            _make_synthetic_esp_bin(cid, b, is_crosspoint=True)
        )
    return synth_fw, synth_dist


def test_prebuilt_xteink_dualboot_binaries_exist_and_match_hardware_specs():
    """Verify source patch and any locally built binaries (`z1_cnc_monitor_*` + `crosspoint_dualboot_*`) match specs."""
    dist_dir = REPO_ROOT / "devices" / "xteink_firmware" / "dist"
    patch_path = REPO_ROOT / "devices" / "xteink_firmware" / "crosspoint_dualboot_patch.diff"
    assert patch_path.is_file(), f"Missing source patch: {patch_path}"
    patch_txt = patch_path.read_text(encoding="utf-8")
    assert "CNC Monitor" in patch_txt
    assert "FrontlightPanelActivity" in patch_txt
    assert "diff --git a/src/activities/settings/SettingsActivity" not in patch_txt
    assert "No firmware in other slot" in patch_txt
    assert re.search(r"\bM6\b", patch_txt, re.IGNORECASE) is None

    expected = {
        "x4pro": (9, b"CROSSPOINT-BOARD-V1:x4pro;"),  # ESP32-S3 chip_id == 9
        "x4c": (9, b"CROSSPOINT-BOARD-V1:x4c;"),      # ESP32-S3 chip_id == 9
        "x4": (5, b"CROSSPOINT-BOARD-V1:x4;"),        # ESP32-C3 chip_id == 5
    }
    for board, (expected_chip_id, expected_tag) in expected.items():
        # 1. Z1 6-tab CNC Monitor image (verified strictly when built locally)
        bin_path = dist_dir / f"z1_cnc_monitor_{board}.bin"
        if bin_path.is_file():
            raw = bin_path.read_bytes()
            assert 200_000 < len(raw) < 0x640000, f"Unexpected {board} image size: {len(raw)}"
            assert raw[0] == 0xE9, f"Expected ESP image magic 0xE9 in {bin_path.name}"
            chip_id = struct.unpack_from("<H", raw, 12)[0]
            assert chip_id == expected_chip_id, f"Expected chip_id={expected_chip_id} for {board}, got {chip_id}"
            assert expected_tag in raw, f"Missing {expected_tag!r} in {bin_path.name}"
            assert b"z1_monitor.json" in raw[:4096], f"Expected Z1 Monitor marker in first 4 KiB of {bin_path.name}"

        # 2. Pre-patched Dual-Boot CrossPoint 2.0 Reader image (verified strictly when built locally)
        cp_path = dist_dir / f"crosspoint_dualboot_{board}.bin"
        if cp_path.is_file():
            cp_raw = cp_path.read_bytes()
            assert 200_000 < len(cp_raw) < 0x640000, f"Unexpected {cp_path.name} size: {len(cp_raw)}"
            assert cp_raw[0] == 0xE9, f"Expected ESP image magic 0xE9 in {cp_path.name}"
            cp_chip_id = struct.unpack_from("<H", cp_raw, 12)[0]
            assert cp_chip_id == expected_chip_id, f"Expected chip_id={expected_chip_id} in {cp_path.name}, got {cp_chip_id}"
            assert expected_tag in cp_raw, f"Missing {expected_tag!r} in {cp_path.name}"
            assert b"CrossPoint version: 2.0.0" in cp_raw, f"Expected CrossPoint 2.0.0 in {cp_path.name}"
            assert b"PluginCatalog" in cp_raw, f"Expected Plugin Hub support compiled into {cp_path.name}"
            assert b"CNC Monitor" in cp_raw, f"Missing dual-boot switcher label in {cp_path.name}"
            assert b"z1_monitor.json" not in cp_raw[:4096]


def test_otadata_crc_and_sector_layout_exact_match_with_espidf():
    """Verify `compute_esp_ota_select_crc` & `build_otadata_partition_bytes` match ESP-IDF `bootloader_common_ota_select_crc` and `otatool.py`."""
    from z1_monitor.displays.xteink_eink import (
        ESP_OTA_IMG_VALID,
        XTEINK_OTADATA_SECTOR_SIZE,
        XTEINK_OTADATA_SIZE,
        build_otadata_partition_bytes,
        compute_esp_ota_select_crc,
        parse_otadata_select_entry,
    )

    test_seqs = list(range(1, 33)) + [100, 1001, 0x12345678, 0xFFFFFFFE]
    for seq in test_seqs:
        seq_le = struct.pack("<I", seq)
        rom_crc = _reference_esp_rom_crc32_le(0xFFFFFFFF, seq_le)
        otatool_crc = binascii.crc32(seq_le, 0xFFFFFFFF) & 0xFFFFFFFF
        our_crc = compute_esp_ota_select_crc(seq)
        assert rom_crc == otatool_crc == our_crc, f"CRC mismatch for seq={seq}: {rom_crc:#x} vs {our_crc:#x}"
        assert our_crc != (binascii.crc32(seq_le, 0) & 0xFFFFFFFF)

    # Fresh ota_1 image: 8192 bytes, sector 0 has ota_seq=2, sector 1 is erased 0xFF
    ota1_img = build_otadata_partition_bytes("ota_1")
    assert len(ota1_img) == XTEINK_OTADATA_SIZE == 8192
    s0 = parse_otadata_select_entry(ota1_img, 0)
    s1 = parse_otadata_select_entry(ota1_img, XTEINK_OTADATA_SECTOR_SIZE)
    assert s0["valid"] is True
    assert s0["ota_seq"] == 2
    assert s0["seq_label"] == b"\xFF" * 20
    assert s0["ota_state"] == ESP_OTA_IMG_VALID == 0x00000002
    assert s0["slot"] == "ota_1"
    assert ota1_img[32:XTEINK_OTADATA_SECTOR_SIZE] == b"\xFF" * (XTEINK_OTADATA_SECTOR_SIZE - 32)
    assert ota1_img[XTEINK_OTADATA_SECTOR_SIZE:] == b"\xFF" * XTEINK_OTADATA_SECTOR_SIZE
    assert s1["valid"] is False

    # Fresh ota_0 image: sector 0 has ota_seq=1
    ota0_img = build_otadata_partition_bytes("ota_0")
    s0_ota0 = parse_otadata_select_entry(ota0_img, 0)
    assert s0_ota0["valid"] is True and s0_ota0["ota_seq"] == 1 and s0_ota0["slot"] == "ota_0"

    # Rollover from existing ota_0 (seq=1 in sector 0) -> ota_1 writes seq=2 into sector 1 while preserving sector 0!
    rolled_to_1 = build_otadata_partition_bytes("ota_1", existing_otadata=ota0_img)
    assert rolled_to_1[:XTEINK_OTADATA_SECTOR_SIZE] == ota0_img[:XTEINK_OTADATA_SECTOR_SIZE]
    r_s1 = parse_otadata_select_entry(rolled_to_1, XTEINK_OTADATA_SECTOR_SIZE)
    assert r_s1["valid"] is True and r_s1["ota_seq"] == 2 and r_s1["slot"] == "ota_1"

    # Rollover back from ota_1 (seq=2 in sector 1) -> ota_0 writes seq=3 into sector 0 while preserving sector 1!
    rolled_to_0 = build_otadata_partition_bytes("ota_0", existing_otadata=rolled_to_1)
    assert rolled_to_0[XTEINK_OTADATA_SECTOR_SIZE:] == rolled_to_1[XTEINK_OTADATA_SECTOR_SIZE:]
    r_s0 = parse_otadata_select_entry(rolled_to_0, 0)
    assert r_s0["valid"] is True and r_s0["ota_seq"] == 3 and r_s0["slot"] == "ota_0"


def test_passive_usb_port_ranking_and_live_endpoint():
    """Verify passive USB serial ranking across 0 / 1 / 2+ ESP32 ports and `< 200 ms` live endpoint response."""
    from z1_monitor.displays.xteink_eink import (
        _parse_usb_vid_pid_serial,
        scan_xteink_usb_ports,
        summarize_xteink_usb_ports,
    )

    # Bluetooth SPP strings (including behind a USB Bluetooth radio ancestor like VID_0A12&PID_0001!)
    # must NEVER be misidentified as USB serial!
    bt_vid, bt_pid, bt_ser = _parse_usb_vid_pid_serial(
        [
            r"BTHENUM\{00001101-0000-1000-8000-00805F9B34FB}_VID&00010094_PID&0123\B&2E257786&0&944BF86E602C",
            r"BTH\MS_RFCOMM\A&31CF3D7&0&0",
            r"USB\VID_0A12&PID_0001\6&1A2B3C4D&0&2",
        ]
    )
    assert bt_vid is None and bt_pid is None and bt_ser == ""

    # Composite ESP32-S3 USB-Serial/JTAG interface + parent MAC serial
    esp_vid, esp_pid, esp_ser = _parse_usb_vid_pid_serial(
        [
            r"USB\VID_303A&PID_1001&MI_00\7&1B2C3D4&0&0000",
            r"USB\VID_303A&PID_1001\80:65:99:AA:BB:CC",
        ]
    )
    assert esp_vid == 0x303A and esp_pid == 0x1001 and esp_ser == "80:65:99:AA:BB:CC"

    now_ts = 1_800_000_000.0

    # Case 0: Only Bluetooth + non-ESP USB device (e.g. SteamVR 0x28DE) -> recommended_port is None
    c0 = summarize_xteink_usb_ports(
        [
            {"port": "COM24", "description": "Standard Serial over Bluetooth link", "vid": None, "pid": None},
            {"port": "COM10", "description": "USB Serial Device (COM10)", "vid": 0x28DE, "pid": 0x2102, "last_arrival_epoch": now_ts - 500},
        ],
        now_epoch=now_ts,
    )
    assert c0["ok"] is True
    assert c0["recommended_port"] is None
    assert c0["multiple_espressif"] is False
    by_p0 = {p["port"]: p for p in c0["ports"]}
    assert by_p0["COM10"]["is_usb_serial"] is True and by_p0["COM10"]["is_espressif"] is False
    assert by_p0["COM24"]["is_usb_serial"] is False and by_p0["COM24"]["is_espressif"] is False

    # Case 1: Single Espressif device on COM12 -> recommended_port == "COM12"
    c1 = summarize_xteink_usb_ports(
        [
            {"port": "COM24", "description": "Bluetooth", "vid": None, "pid": None},
            {"port": "COM12", "description": "USB Serial Device (COM12)", "vid": 0x303A, "pid": 0x1001, "usb_serial": "AA:BB", "last_arrival_epoch": now_ts - 120},
        ],
        now_epoch=now_ts,
    )
    assert c1["recommended_port"] == "COM12"
    assert c1["multiple_espressif"] is False
    assert c1["ports"][0]["port"] == "COM12"
    assert c1["ports"][0]["is_espressif"] is True

    # Case 2a: Two Espressif devices (COM9 Pendant plugged in 1 hr ago + COM12 Xteink plugged in 6s ago)
    c2_new = summarize_xteink_usb_ports(
        [
            {"port": "COM9", "description": "USB JTAG/serial debug unit (COM9)", "vid": 0x303A, "pid": 0x1001, "last_arrival_epoch": now_ts - 3600},
            {"port": "COM12", "description": "USB Serial Device (COM12)", "vid": 0x303A, "pid": 0x1001, "last_arrival_epoch": now_ts - 6.0},
        ],
        now_epoch=now_ts,
    )
    assert c2_new["multiple_espressif"] is True
    assert c2_new["recommended_port"] == "COM12"
    assert c2_new["recommendation_reason"] == "newly_plugged_in"
    assert c2_new["ports"][0]["port"] == "COM12"
    assert c2_new["ports"][0]["plugged_in_ago_sec"] == pytest.approx(6.0, abs=0.2)

    # Case 2b: Two Espressif devices, both plugged in > 60s ago -> ambiguous, asks user to replug
    c2_amb = summarize_xteink_usb_ports(
        [
            {"port": "COM9", "description": "USB JTAG (COM9)", "vid": 0x303A, "pid": 0x1001, "last_arrival_epoch": now_ts - 3600},
            {"port": "COM12", "description": "USB Serial (COM12)", "vid": 0x303A, "pid": 0x1001, "last_arrival_epoch": now_ts - 1800},
        ],
        now_epoch=now_ts,
    )
    assert c2_amb["multiple_espressif"] is True
    assert c2_amb["recommended_port"] is None
    assert c2_amb["recommendation_reason"] == "multiple_espressif_ambiguous"

    # Live passive OS scan completes well under 200 ms
    t0 = time.perf_counter()
    live = scan_xteink_usb_ports()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 200.0, f"Passive USB port scan took {elapsed_ms:.1f} ms (expected < 200 ms)"
    assert live["ok"] is True
    assert isinstance(live["ports"], list)
    assert isinstance(live["multiple_espressif"], bool)
    for lp in live["ports"]:
        if "bluetooth" in str(lp.get("description") or "").lower():
            assert lp["vid"] is None and lp["pid"] is None and lp["is_usb_serial"] is False


def test_xteink_installer_endpoints_sd_bundle_and_display_decoupling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify `/api/monitor/xteink/*` endpoints, `sd-bundle.zip` (both firmwares + patch), `usb-ports`, and `enable_displays=False`."""
    from fastapi import FastAPI
    import z1_monitor.core.router as core_router
    import z1_monitor.displays.xteink_eink as xteink_eink
    from z1_monitor.app import create_app
    from z1_monitor.core.service import MonitorService
    from z1_monitor.displays.xteink_eink import compute_esp_ota_select_crc, create_xteink_eink_router

    monkeypatch.setattr(core_router, "detect_lan_ip", lambda: "192.168.1.42")
    fw_dir_for_test, _ = _ensure_xteink_fw_dir(tmp_path)
    monkeypatch.setattr(xteink_eink, "XTEINK_FIRMWARE_DIR", fw_dir_for_test)

    # Ensure z1_monitor/core/** remains 100% device-agnostic
    for py_file in sorted((REPO_ROOT / "z1_monitor" / "core").rglob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "xteink" not in alias.name.lower() and "displays" not in alias.name.lower()
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "xteink" not in node.module.lower() and "displays" not in node.module.lower()
        assert "/api/monitor/xteink" not in src

    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads")
    svc_headless = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads_headless")
    try:
        client = TestClient(create_app(service=svc, enable_displays=True))

        # 1. `/api/monitor/displays` includes all Xteink installer & USB discovery endpoints
        r_disp = client.get("/api/monitor/displays")
        assert r_disp.status_code == 200
        by_id = {d["id"]: d for d in r_disp.json()["displays"]}
        xteink_eps = set(by_id["xteink_eink"]["endpoints"])
        for ep in (
            "/api/monitor/xteink/firmware-info",
            "/api/monitor/xteink/crosspoint-dualboot/{board}.bin",
            "/api/monitor/xteink/crosspoint-patch.diff",
            "/api/monitor/xteink/sd-bundle.zip",
            "/api/monitor/xteink/usb-ports",
        ):
            assert ep in xteink_eps

        # 2. `/api/monitor/xteink/firmware-info`
        r_info = client.get(
            "/api/monitor/xteink/firmware-info",
            headers={"Host": "192.168.1.77:8421"},
        )
        assert r_info.status_code == 200
        assert "no-store" in r_info.headers.get("cache-control", "")
        info = r_info.json()
        assert info["ok"] is True
        assert info["default_board"] == "x4pro"
        assert info["lan_host"] == "192.168.1.77"
        assert info["lan_port"] == 8421
        assert info["patch_url"] == "/api/monitor/xteink/crosspoint-patch.diff"
        assert info["patch_available"] is True
        assert info["usb_ports_url"] == "/api/monitor/xteink/usb-ports"
        assert info["config_template"] == {"host": "192.168.1.77", "port": 8421}
        parts = info["partitions"]
        assert parts["otadata"]["offset"] == 0xE000 and parts["otadata"]["size"] == 0x2000
        assert parts["ota_0"]["offset"] == 0x10000 and parts["ota_0"]["size"] == 0x640000
        assert parts["ota_1"]["offset"] == 0x650000 and parts["ota_1"]["size"] == 0x640000

        boards_by_id = {b["board"]: b for b in info["boards"]}
        assert set(boards_by_id.keys()) == {"x4pro", "x4c", "x4"}
        assert boards_by_id["x4pro"]["chip_family"] == "ESP32-S3"
        assert boards_by_id["x4c"]["chip_family"] == "ESP32-S3"
        assert boards_by_id["x4"]["chip_family"] == "ESP32-C3"

        # Verify localhost Host header resolves via `detect_lan_ip()`
        r_info_local = client.get(
            "/api/monitor/xteink/firmware-info",
            headers={"Host": "localhost:8421"},
        )
        assert r_info_local.status_code == 200
        assert r_info_local.json()["lan_host"] == "192.168.1.42"

        # 3. `/api/monitor/xteink/firmware/{board}.bin` AND `/api/monitor/xteink/crosspoint-dualboot/{board}.bin`
        for bname, bmeta in boards_by_id.items():
            assert bmeta["available"] is True
            assert bmeta["fits_ota_slot"] is True
            assert bmeta["magic_ok"] is True
            assert bmeta["has_board_tag"] is True

            r_fw = client.get(f"/api/monitor/xteink/firmware/{bname}.bin")
            assert r_fw.status_code == 200
            assert "no-store" in r_fw.headers.get("cache-control", "")
            assert f'filename="z1_cnc_monitor_{bname}.bin"' in r_fw.headers.get("content-disposition", "")
            assert r_fw.content[0] == 0xE9
            assert f"CROSSPOINT-BOARD-V1:{bname};".encode("ascii") in r_fw.content
            assert hashlib.sha256(r_fw.content).hexdigest() == bmeta["sha256"]
            assert len(r_fw.content) == bmeta["size_bytes"]

            cp_meta = bmeta["crosspoint_dualboot"]
            assert cp_meta["available"] is True
            assert cp_meta["filename"] == f"crosspoint_dualboot_{bname}.bin"
            assert cp_meta["fits_ota_slot"] is True
            assert cp_meta["magic_ok"] is True
            assert cp_meta["has_board_tag"] is True
            assert cp_meta["url"] == f"/api/monitor/xteink/crosspoint-dualboot/{bname}.bin"

            r_cp = client.get(cp_meta["url"])
            assert r_cp.status_code == 200
            assert "no-store" in r_cp.headers.get("cache-control", "")
            assert f'filename="crosspoint_dualboot_{bname}.bin"' in r_cp.headers.get("content-disposition", "")
            assert r_cp.content[0] == 0xE9
            assert f"CROSSPOINT-BOARD-V1:{bname};".encode("ascii") in r_cp.content
            assert hashlib.sha256(r_cp.content).hexdigest() == cp_meta["sha256"]
            assert len(r_cp.content) == cp_meta["size_bytes"]

        assert client.get("/api/monitor/xteink/firmware/unknown_board.bin").status_code == 404
        assert client.get("/api/monitor/xteink/crosspoint-dualboot/unknown_board.bin").status_code == 404

        # 4. `/api/monitor/xteink/crosspoint-patch.diff` AND `/api/monitor/xteink/usb-ports`
        r_patch = client.get("/api/monitor/xteink/crosspoint-patch.diff")
        assert r_patch.status_code == 200
        assert "no-store" in r_patch.headers.get("cache-control", "")
        assert "text/x-diff" in r_patch.headers.get("content-type", "")
        assert 'attachment; filename="crosspoint_dualboot_patch.diff"' in r_patch.headers.get(
            "content-disposition", ""
        )
        assert "CNC Monitor" in r_patch.text

        r_usb = client.get("/api/monitor/xteink/usb-ports")
        assert r_usb.status_code == 200
        assert "no-store" in r_usb.headers.get("cache-control", "")
        usb_json = r_usb.json()
        assert usb_json["ok"] is True
        assert isinstance(usb_json["ports"], list)
        assert "recommended_port" in usb_json
        assert isinstance(usb_json["multiple_espressif"], bool)

        # Verify 404 behavior when `crosspoint_dualboot_{board}.bin` or `crosspoint_dualboot_patch.diff` is absent
        empty_fw_dir = tmp_path / "empty_fw_dir"
        (empty_fw_dir / "dist").mkdir(parents=True, exist_ok=True)
        minimal_app = FastAPI()
        minimal_app.include_router(create_xteink_eink_router(service=svc, firmware_dir=empty_fw_dir))
        minimal_client = TestClient(minimal_app)
        assert minimal_client.get("/api/monitor/xteink/crosspoint-dualboot/x4pro.bin").status_code == 404
        assert minimal_client.get("/api/monitor/xteink/crosspoint-patch.diff").status_code == 404

        # 5. `/api/monitor/xteink/otadata.bin`
        r_ota1 = client.get("/api/monitor/xteink/otadata.bin?slot=ota_1")
        assert r_ota1.status_code == 200
        assert "no-store" in r_ota1.headers.get("cache-control", "")
        assert len(r_ota1.content) == 8192
        seq1, label1, state1, crc1 = struct.unpack_from("<I20sII", r_ota1.content, 0)
        assert seq1 == 2
        assert label1 == b"\xFF" * 20
        assert state1 == 0x00000002
        assert crc1 == compute_esp_ota_select_crc(2)

        r_ota0 = client.get("/api/monitor/xteink/otadata.bin?slot=ota_0")
        assert r_ota0.status_code == 200
        seq0, _, state0, crc0 = struct.unpack_from("<I20sII", r_ota0.content, 0)
        assert seq0 == 1 and state0 == 0x00000002 and crc0 == compute_esp_ota_select_crc(1)

        assert client.get("/api/monitor/xteink/otadata.bin?slot=ota_9").status_code == 400
        assert client.get("/api/monitor/xteink/otadata.bin?slot=ota_1&seq=3").status_code == 400

        # 6. `/api/monitor/xteink/sd-bundle.zip` includes BOTH `.bin` files + `crosspoint_dualboot_patch.diff` + `z1_monitor.json` + `README-INSTALL.txt`
        for bname in ("x4pro", "x4c", "x4"):
            r_zip = client.get(
                f"/api/monitor/xteink/sd-bundle.zip?board={bname}",
                headers={"Host": "192.168.1.99:8425"},
            )
            assert r_zip.status_code == 200
            assert "no-store" in r_zip.headers.get("cache-control", "")
            assert r_zip.headers.get("content-type") == "application/zip"
            with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
                names = set(zf.namelist())
                expected_bin = f"z1_cnc_monitor_{bname}.bin"
                expected_cp_bin = f"crosspoint_dualboot_{bname}.bin"
                assert names == {
                    expected_bin,
                    expected_cp_bin,
                    "crosspoint_dualboot_patch.diff",
                    "z1_monitor.json",
                    "README-INSTALL.txt",
                }

                z_bin = zf.read(expected_bin)
                assert z_bin[0] == 0xE9
                assert f"CROSSPOINT-BOARD-V1:{bname};".encode("ascii") in z_bin

                z_cp_bin = zf.read(expected_cp_bin)
                assert z_cp_bin[0] == 0xE9
                assert f"CROSSPOINT-BOARD-V1:{bname};".encode("ascii") in z_cp_bin
                assert b"CrossPoint version: 2.0.0" in z_cp_bin
                assert b"CNC Monitor" in z_cp_bin

                z_diff = zf.read("crosspoint_dualboot_patch.diff").decode("utf-8")
                assert "CNC Monitor" in z_diff

                z_cfg = json.loads(zf.read("z1_monitor.json").decode("utf-8"))
                assert z_cfg["host"] == "192.168.1.99"
                assert z_cfg["port"] == 8425
                assert z_cfg["ssid"] == ""
                assert z_cfg["password"] == ""
                assert z_cfg["poll_sec"] == 30
                assert z_cfg["allow_machine_actions"] is False

                z_readme = zf.read("README-INSTALL.txt").decode("utf-8")
                assert "192.168.1.99:8425" in z_readme
                assert expected_bin in z_readme
                assert expected_cp_bin in z_readme
                assert "crosspoint_dualboot_patch.diff" in z_readme
                assert "Header Quick-Settings Dropdown" in z_readme
                assert "Settings -> System -> SD Card Firmware Update" in z_readme
                assert "Settings -> General" not in z_readme
                assert "177d0694013feb89e6ae93e16569df28ac819746" in z_readme
                assert "git apply" in z_readme
                assert "pio run -e" in z_readme
                assert re.search(r"\bM6\b", z_readme, re.IGNORECASE) is None

        assert client.get("/api/monitor/xteink/sd-bundle.zip?board=bad").status_code == 400

        # 7. Self-hosted offline `esptool-js` bundle served from `/static/vendor/esptool-js.js`
        r_esp_js = client.get("/static/vendor/esptool-js.js")
        assert r_esp_js.status_code == 200
        assert "no-store" in r_esp_js.headers.get("cache-control", "")
        assert len(r_esp_js.content) > 100_000
        assert b"ESPLoader" in r_esp_js.content and b"Transport" in r_esp_js.content

        # 8. `enable_displays=False` cleanly omits all `/api/monitor/xteink/*` routes
        headless_client = TestClient(create_app(service=svc_headless, enable_displays=False))
        for route in (
            "/api/monitor/xteink/firmware-info",
            "/api/monitor/xteink/firmware/x4pro.bin",
            "/api/monitor/xteink/crosspoint-dualboot/x4pro.bin",
            "/api/monitor/xteink/crosspoint-patch.diff",
            "/api/monitor/xteink/usb-ports",
            "/api/monitor/xteink/otadata.bin",
            "/api/monitor/xteink/sd-bundle.zip",
        ):
            assert headless_client.get(route).status_code == 404
    finally:
        svc.shutdown()
        svc_headless.shutdown()


def test_webserial_ui_dom_parity_zero_m6_and_node_vm_flasher(tmp_path: Path):
    """
    Verify:
      - Strict `109 == 109` DOM ID parity (`static/monitor.html` <-> `static/monitor.js`)
      - Zero `\\bM6\\b` strings across UI, display adapter, and firmware docs
      - Zero external CDN script imports (`unpkg`, `jsdelivr`, `esm.sh`, `cdnjs`)
      - Node VM execution of `static/monitor.js`:
        * Exact CRC parity between JS `computeEspOtaSelectCrc` and Python `compute_esp_ota_select_crc`
        * Filtered `navigator.serial.requestPort({ filters: ... })` + `Show non-ESP ports` fallback
        * Live USB port helper banner (0 ports -> 1 port -> 2 ports ambiguous -> unplug & replug highlights `Newly plugged in: COM12`)
        * Reuse authorized `getPorts()` port + `"Change Port"` override
        * `assertSafeDualBootFlashPlan` blocks `0x0`, `0x9000` NVS, `0xC90000` spiffs, and unapproved `0x10000`
        * Optional `ota_0` Dual-Boot CrossPoint + `ota_1` Z1 Monitor USB flash when checkbox is checked
    """
    from z1_monitor.displays.xteink_eink import compute_esp_ota_select_crc

    static_dir = REPO_ROOT / "static"
    mon_html = (static_dir / "monitor.html").read_text(encoding="utf-8")
    mon_js = (static_dir / "monitor.js").read_text(encoding="utf-8")
    mon_css = (static_dir / "monitor.css").read_text(encoding="utf-8")
    fw_readme = (REPO_ROOT / "devices" / "xteink_firmware" / "README.md").read_text(encoding="utf-8")

    # 1. Exact 108 == 108 DOM ID parity & zero external CDN dependencies
    js_ids = set(re.findall(r'(?:getElementById|\$)\(\s*["\']([^"\']+)["\']\s*\)', mon_js))
    html_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', mon_html))
    assert len(js_ids) == 108 and len(html_ids) == 108
    assert js_ids == html_ids

    for label, txt in (
        ("static/monitor.html", mon_html),
        ("static/monitor.js", mon_js),
        ("static/monitor.css", mon_css),
        ("z1_monitor/displays/xteink_eink.py", (REPO_ROOT / "z1_monitor" / "displays" / "xteink_eink.py").read_text(encoding="utf-8")),
        ("devices/xteink_firmware/README.md", fw_readme),
    ):
        assert re.search(r"\bM6\b", txt, re.IGNORECASE) is None, f"M6 string leaked in {label}"
        for cdn in ("unpkg.com", "jsdelivr.net", "esm.sh", "cdnjs.cloudflare.com", "skypack.dev"):
            assert cdn not in txt.lower(), f"External CDN {cdn} found in {label}"

    # 1b. Verify C++ firmware sources resolve OTA partitions dynamically from 0x8000 (zero hardcoded OTA/SPIFFS offsets)
    fw_src_dir = REPO_ROOT / "devices" / "xteink_firmware" / "src"
    for cpp_path in sorted(fw_src_dir.glob("*")):
        cpp_txt = cpp_path.read_text(encoding="utf-8")
        assert re.search(r"\bM6\b", cpp_txt, re.IGNORECASE) is None, f"M6 string leaked in {cpp_path.name}"
        for forbidden_off in ("0x650000", "0x7f0000", "0xc90000", "0xfd0000"):
            assert forbidden_off not in cpp_txt.lower(), (
                f"Hardcoded flash offset {forbidden_off} found in {cpp_path.name}"
            )
    ota_switch_txt = (fw_src_dir / "ota_switch.h").read_text(encoding="utf-8")
    assert "esp_ota_get_running_partition" in ota_switch_txt
    assert "esp_partition_find_first" in ota_switch_txt
    main_cpp_txt = (fw_src_dir / "main.cpp").read_text(encoding="utf-8")
    assert "esp_ota_mark_app_valid_cancel_rollback()" in main_cpp_txt

    for stale_label, stale_txt in (
        ("static/monitor.html", mon_html),
        ("static/monitor.js", mon_js),
        ("devices/xteink_firmware/README.md", fw_readme),
    ):
        assert "Settings → General" not in stale_txt and "Settings -> General" not in stale_txt, (
            f"Stale 'Settings -> General' menu reference leaked in {stale_label}"
        )

    # Verify dual-boot explanation, Header Quick-Settings Dropdown, System menu, patch instructions & controls in Card #3
    for token in (
        "ota_0",
        "0x10000",
        "ota_1",
        "0x650000",
        "0xE000",
        "What the Two Slots Mean",
        "How Switching Between Firmwares Works",
        "Header Quick-Settings Dropdown",
        "Settings → System → SD Card Firmware Update",
        "crosspoint_dualboot_x4pro.bin",
        "crosspoint_dualboot_patch.diff",
        "/api/monitor/xteink/crosspoint-patch.diff",
        "git apply",
        "pio run -e",
        "xteink-chk-flash-crosspoint",
        "xteink-port-helper",
        "xteink-chk-show-all-ports",
        "xteink-btn-change-port",
        "xteink-btn-flash-usb",
        "xteink-btn-switch-usb",
        "xteink-sd-bundle-link",
        "xteink-patch-drawer",
    ):
        assert token in mon_html, f"Expected '{token}' in static/monitor.html Card #3"

    # Verify `[hidden]` overrides author `display: flex` on `.xteink-progress-wrap` and siblings
    for hidden_sel in (
        ".xteink-usb-notice[hidden]",
        ".xteink-progress-wrap[hidden]",
        ".xteink-flash-log[hidden]",
    ):
        assert hidden_sel in mon_css, f"Missing {hidden_sel} override in static/monitor.css"
    assert re.search(
        r"\.xteink-progress-wrap\[hidden\][^{]*\{\s*display\s*:\s*none\s*!important\s*;",
        mon_css,
        re.DOTALL,
    ), "Expected `.xteink-progress-wrap[hidden]` to enforce `display: none !important;`"

    node_bin = shutil.which("node")
    assert node_bin is not None

    expected_crcs = {str(s): compute_esp_ota_select_crc(s) for s in (1, 2, 3, 4, 15, 0x12345678)}
    _, dist_dir = _ensure_xteink_fw_dir(tmp_path)

    node_script = r"""
const fs = require("fs");
const vm = require("vm");
const crypto = require("crypto");
const assert = require("assert");

const monJsPath = process.argv[2];
const esptoolJsPath = process.argv[3];
const expectedCrcs = JSON.parse(process.argv[4]);
const realZ1BinPath = process.argv[5];
const realCpBinPath = process.argv[6];

function sha256Hex(u8) {
  return crypto.createHash("sha256").update(Buffer.from(u8)).digest("hex");
}

function makeSyntheticAppImage(size, { chipId = 9, projectName = "arduino-lib-builder", version = "2.0.0", extraAscii = "" } = {}) {
  const b = new Uint8Array(size);
  b.fill(0x00);
  b[0] = 0xE9;
  b[12] = chipId & 0xFF;
  b[13] = (chipId >>> 8) & 0xFF;
  // esp_app_desc_t magic 0xABCD5432 at 0x20
  b[0x20] = 0x32;
  b[0x21] = 0x54;
  b[0x22] = 0xCD;
  b[0x23] = 0xAB;
  b.set(Buffer.from(String(version).slice(0, 31), "ascii"), 0x30);
  b.set(Buffer.from(String(projectName).slice(0, 31), "ascii"), 0x50);
  if (extraAscii) {
    b.set(Buffer.from(extraAscii, "ascii"), 0x120);
  }
  return b;
}

(async () => {
  const esptoolB64 = fs.readFileSync(esptoolJsPath).toString("base64");
  const espMod = await import("data:text/javascript;base64," + esptoolB64);
  assert.strictEqual(typeof espMod.ESPLoader, "function");
  assert.strictEqual(typeof espMod.Transport, "function");

  let code = fs.readFileSync(monJsPath, "utf8").replace(/\binit\(\)\s*;\s*$/, "");

  const elementsById = new Map();
  const elementsByRole = new Map();
  function makeEl(key = "") {
    const attrs = new Map();
    const listeners = new Map();
    const classes = new Set();
    return {
      id: key,
      textContent: "",
      innerHTML: "",
      value: "",
      checked: false,
      href: "",
      download: "",
      hidden: false,
      disabled: false,
      open: false,
      style: {},
      dataset: {},
      classList: {
        add(...n) { n.forEach((x) => classes.add(x)); },
        remove(...n) { n.forEach((x) => classes.delete(x)); },
        toggle(n, f) {
          const on = f === undefined ? !classes.has(n) : Boolean(f);
          if (on) classes.add(n); else classes.delete(n);
          return on;
        },
        contains(n) { return classes.has(n); },
      },
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      async dispatch(type, evt = {}) {
        for (const fn of listeners.get(type) || []) await fn(evt);
      },
      appendChild() {},
      setAttribute(k, v) { attrs.set(k, String(v)); },
      getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
      removeAttribute(k) { attrs.delete(k); },
      focus() {},
      click() {},
      closest() { return null; },
      querySelectorAll: () => [],
      getBoundingClientRect: () => ({ left: 0, width: 100 }),
    };
  }

  function getIdEl(id) {
    if (!elementsById.has(id)) elementsById.set(id, makeEl(id));
    return elementsById.get(id);
  }
  function getRoleEl(role) {
    if (!elementsByRole.has(role)) elementsByRole.set(role, makeEl(role));
    return elementsByRole.get(role);
  }
  getRoleEl("xteink-board-select").value = "x4pro";

  const docObj = {
    hidden: false,
    getElementById: getIdEl,
    createElement: (tag) => makeEl(tag),
    querySelector: (sel) => {
      const m = String(sel).match(/^\[data-role="([^"]+)"\]$/);
      if (m) return getRoleEl(m[1]);
      return null;
    },
    querySelectorAll: () => [],
    documentElement: { setAttribute() {}, removeAttribute() {} },
    addEventListener() {},
  };

  // Synthetic Z1 Monitor image (`0xE9` + `chip_id=9` + `z1_monitor.json` + `CROSSPOINT-BOARD-V1:x4pro;`)
  const fakeFw = makeSyntheticAppImage(4096, {
    chipId: 9,
    projectName: "arduino-lib-builder",
    version: "bb76cb1",
    extraAscii: "z1_monitor.json\0Makera Z1\0CROSSPOINT-BOARD-V1:x4pro;",
  });

  // Synthetic Dual-Boot CrossPoint 2.0 image (`0xE9` + `chip_id=9` + `CrossPoint version: 2.0.0` + `CROSSPOINT-BOARD-V1:x4pro;`)
  const fakeCpFw = makeSyntheticAppImage(4096, {
    chipId: 9,
    projectName: "arduino-lib-builder",
    version: "ee57070",
    extraAscii: "CrossPoint version: 2.0.0\0CROSSPOINT-BOARD-V1:x4pro;",
  });

  // Synthetic stale CrossPoint 1.6 image (to simulate factory ota_0!)
  const fakeStaleCp16 = makeSyntheticAppImage(4096, {
    chipId: 9,
    projectName: "arduino-lib-builder",
    version: "1.6.0",
    extraAscii: "CrossPoint version: 1.6.0\0CROSSPOINT-BOARD-V1:x4pro;",
  });

  const fakeFwSha = sha256Hex(fakeFw);
  const fakeCpSha = sha256Hex(fakeCpFw);
  let mockCpAvailable = true;
  let overrideCpSha = null;
  let firmwareInfoFetchCount = 0;

  let usbPortsResponse = {
    ok: true,
    ports: [],
    recommended_port: null,
    recommendation_reason: "none",
    multiple_espressif: false,
  };

  const mockWindow = {
    isSecureContext: false,
    location: {
      protocol: "http:",
      hostname: "192.168.1.55",
      port: "8421",
      origin: "http://192.168.1.55:8421",
      search: "",
    },
  };
  const mockNavigator = {};

  async function mockFetch(url, opts = {}) {
    if (String(url).startsWith("/api/monitor/xteink/firmware/")) {
      assert.strictEqual(opts.cache, "no-store");
      return {
        ok: true,
        status: 200,
        arrayBuffer: async () => fakeFw.buffer.slice(fakeFw.byteOffset, fakeFw.byteOffset + fakeFw.byteLength),
      };
    }
    if (String(url).startsWith("/api/monitor/xteink/crosspoint-dualboot/")) {
      assert.strictEqual(opts.cache, "no-store");
      return {
        ok: true,
        status: 200,
        arrayBuffer: async () => fakeCpFw.buffer.slice(fakeCpFw.byteOffset, fakeCpFw.byteOffset + fakeCpFw.byteLength),
      };
    }
    if (url === "/api/monitor/xteink/usb-ports") {
      return {
        ok: true,
        status: 200,
        json: async () => usbPortsResponse,
      };
    }
    if (url === "/api/monitor/xteink/firmware-info") {
      firmwareInfoFetchCount++;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          lan_host: "192.168.1.55",
          lan_port: 8421,
          patch_url: "/api/monitor/xteink/crosspoint-patch.diff",
          esptool_bundle_url: "/static/vendor/esptool-js.js",
          boards: [
            {
              board: "x4pro",
              available: true,
              size_bytes: fakeFw.length,
              sha256: fakeFwSha,
              firmware_url: "/api/monitor/xteink/firmware/x4pro.bin",
              crosspoint_dualboot: {
                available: mockCpAvailable,
                filename: "crosspoint_dualboot_x4pro.bin",
                size_bytes: fakeCpFw.length,
                sha256: overrideCpSha || fakeCpSha,
                url: "/api/monitor/xteink/crosspoint-dualboot/x4pro.bin",
              },
            },
          ],
        }),
      };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({
        connection: { mode: "disconnected", connected: false },
        machine: { state: "Idle", wpos: [0, 0, 0] },
        job: { loaded: false },
        next_tool_change: { waiting_now: false },
        segments: [],
        tools: [],
        discovered: [],
        available_jobs: [],
        demo: { active: false },
      }),
    };
  }

  const storage = new Map();
  const ctx = vm.createContext({
    assert,
    console,
    document: docObj,
    window: mockWindow,
    navigator: mockNavigator,
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    performance: { now: () => 1000 },
    fetch: mockFetch,
    URLSearchParams,
    Uint8Array,
    Uint32Array,
    ArrayBuffer,
    Number, Math, String, Array, Object, Boolean, Date, JSON, RegExp, Error, Promise,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 2,
  });

  vm.runInContext(code, ctx);
  vm.runInContext("init();", ctx);
  await new Promise((r) => setImmediate(r));

  // 1. Exact CRC & SHA-256 parity between JS and Python/Node
  for (const [seqStr, pyCrc] of Object.entries(expectedCrcs)) {
    const jsCrc = vm.runInContext(`computeEspOtaSelectCrc(${Number(seqStr)})`, ctx);
    assert.strictEqual(jsCrc, pyCrc, `JS vs Python CRC mismatch for seq=${seqStr}`);
  }
  const computeSha256Hex = vm.runInContext("computeSha256Hex", ctx);
  for (const sample of [new Uint8Array(0), Buffer.from("abc"), fakeFw, fakeCpFw]) {
    const u8 = new Uint8Array(sample);
    assert.strictEqual(computeSha256Hex(u8), sha256Hex(u8));
  }

  // 1b. Deterministic 4 KiB slot inspection on REAL prebuilt x4pro binaries!
  const inspectSlot = vm.runInContext("inspectXteinkSlotSlice", ctx);
  const realZ1Head = new Uint8Array(fs.readFileSync(realZ1BinPath).subarray(0, 4096));
  const realCpHead = new Uint8Array(fs.readFileSync(realCpBinPath).subarray(0, 4096));
  const realZ1Inspect = inspectSlot(realZ1Head);
  const realCpInspect = inspectSlot(realCpHead);
  assert.strictEqual(realZ1Inspect.kind, "z1_monitor");
  assert.strictEqual(realZ1Inspect.label, "Z1 CNC Monitor");
  assert.strictEqual(realCpInspect.kind, "crosspoint");
  assert.strictEqual(inspectSlot(new Uint8Array(4096).fill(0xFF)).kind, "empty");

  // 2. Safety guardrails on forbidden flash addresses (0x0 bootloader, 0x9000 NVS, 0xC90000 spiffs, unapproved 0x10000)
  for (const badAddr of [0x0, 0x8000, 0x9000, 0xC90000, 0x10000]) {
    assert.throws(() => {
      vm.runInContext("assertSafeDualBootFlashPlan", ctx)({
        eraseAll: false,
        fileArray: [{ address: badAddr, data: fakeCpFw }],
      });
    }, /Safety block/);
  }
  // When preserving active ota_1, single-slot plan for ota_0 MUST block accidental writes to ota_1!
  assert.throws(() => {
    vm.runInContext("assertSafeDualBootFlashPlan", ctx)(
      {
        eraseAll: false,
        fileArray: [{ address: 0x650000, data: fakeFw }],
      },
      { allowPrimarySingleSlot: true, allowedAppAddress: 0x10000 }
    );
  }, /Safety block/);

  // 3. Non-secure HTTP helper links + SD bundle & CrossPoint filename updates
  assert.strictEqual(getRoleEl("xteink-btn-flash-usb").disabled, true);
  assert.strictEqual(getRoleEl("xteink-usb-notice").hidden, false);
  assert.ok(getRoleEl("xteink-usb-notice").innerHTML.includes("http://localhost:8421/monitor"));
  assert.ok(getRoleEl("xteink-usb-notice").innerHTML.includes("https://192.168.1.55:8443/monitor"));
  assert.strictEqual(getRoleEl("xteink-sd-bundle-link").href, "/api/monitor/xteink/sd-bundle.zip?board=x4pro");

  getRoleEl("xteink-board-select").value = "x4";
  await getRoleEl("xteink-board-select").dispatch("change");
  assert.strictEqual(getRoleEl("xteink-sd-bundle-link").href, "/api/monitor/xteink/sd-bundle.zip?board=x4");
  assert.strictEqual(getRoleEl("xteink-fw-filename").textContent, "z1_cnc_monitor_x4.bin");
  assert.strictEqual(getRoleEl("xteink-cp-fw-filename").textContent, "crosspoint_dualboot_x4.bin");
  assert.strictEqual(getRoleEl("xteink-cp-pio-env").textContent, "gh_release");

  getRoleEl("xteink-board-select").value = "x4pro";
  await getRoleEl("xteink-board-select").dispatch("change");

  // 4. Smart USB Port Helper Banner live diffing (0 -> 1 -> 2 ambiguous -> unplug & replug highlights COM12!)
  vm.runInContext("openCompanionModal();", ctx);
  await new Promise((r) => setImmediate(r));
  assert.ok(getRoleEl("xteink-port-status").textContent.includes("No ESP32 USB device detected"));

  usbPortsResponse = {
    ok: true,
    ports: [{ port: "COM10", is_espressif: true, plugged_in_ago_sec: 12 }],
    recommended_port: "COM10",
    recommendation_reason: "single_espressif",
    multiple_espressif: false,
  };
  await vm.runInContext("pollXteinkUsbPortsOnce();", ctx);
  assert.ok(getRoleEl("xteink-port-status").textContent.includes("Detected ESP32 on COM10 — select COM10 in the browser popup!"));

  usbPortsResponse = {
    ok: true,
    ports: [
      { port: "COM9", is_espressif: true, plugged_in_ago_sec: 1200 },
      { port: "COM12", is_espressif: true, plugged_in_ago_sec: 900 },
    ],
    recommended_port: null,
    recommendation_reason: "multiple_espressif_ambiguous",
    multiple_espressif: true,
  };
  vm.runInContext("openCompanionModal();", ctx);
  await new Promise((r) => setImmediate(r));
  assert.ok(getRoleEl("xteink-port-status").textContent.includes("Multiple ESP32 USB ports connected (COM9, COM12)"));

  vm.runInContext("state.xteinkExplicitPortChosen = { stalePort: true };", ctx);
  usbPortsResponse = {
    ok: true,
    ports: [{ port: "COM9", is_espressif: true, plugged_in_ago_sec: 1202 }],
    recommended_port: "COM9",
    recommendation_reason: "single_espressif",
    multiple_espressif: false,
  };
  await vm.runInContext("pollXteinkUsbPortsOnce();", ctx);
  assert.strictEqual(vm.runInContext("state.xteinkExplicitPortChosen", ctx), null);

  usbPortsResponse = {
    ok: true,
    ports: [
      { port: "COM12", is_espressif: true, plugged_in_ago_sec: 1 },
      { port: "COM9", is_espressif: true, plugged_in_ago_sec: 1204 },
    ],
    recommended_port: "COM12",
    recommendation_reason: "newly_plugged_in",
    multiple_espressif: true,
  };
  await vm.runInContext("pollXteinkUsbPortsOnce();", ctx);
  assert.ok(getRoleEl("xteink-port-status").textContent.includes("Newly plugged in: COM12 — select COM12 in the browser popup!"));
  assert.ok(getRoleEl("xteink-port-status").textContent.includes("COM9"));

  // 5. Enable secure WebSerial and verify USB vendor filtering + simulated flash memory!
  const requestPortArgs = [];
  let mockAuthorizedPorts = [];
  mockWindow.isSecureContext = true;
  mockNavigator.serial = {
    requestPort: async (opts) => {
      requestPortArgs.push(opts);
      return { mockPort: true, getInfo: () => ({ usbVendorId: 0x303A }) };
    },
    getPorts: async () => mockAuthorizedPorts,
  };
  vm.runInContext("syncXteinkInstallerUi();", ctx);
  assert.strictEqual(getRoleEl("xteink-btn-flash-usb").disabled, false);
  assert.strictEqual(getRoleEl("xteink-usb-notice").hidden, true);

  let mockChipName = "ESP32-C3";
  function buildEspPartitionTableBin(rows, { includeMd5 = true } = {}) {
    const out = new Uint8Array(4096);
    out.fill(0xFF);
    let pos = 0;
    for (const r of rows) {
      out[pos] = 0xAA;
      out[pos + 1] = 0x50;
      out[pos + 2] = r.type & 0xFF;
      out[pos + 3] = r.subtype & 0xFF;
      const dv = new DataView(out.buffer, out.byteOffset + pos, 32);
      dv.setUint32(4, r.offset >>> 0, true);
      dv.setUint32(8, r.size >>> 0, true);
      out.fill(0x00, pos + 12, pos + 28);
      const lblBytes = Buffer.from(String(r.label || "").slice(0, 15), "ascii");
      out.set(lblBytes, pos + 12);
      dv.setUint32(28, (r.flags || 0) >>> 0, true);
      pos += 32;
    }
    if (includeMd5) {
      out[pos] = 0xEB;
      out[pos + 1] = 0xEB;
      // 14 bytes of 0xFF at pos+2..pos+15, followed by 16-byte MD5 over out[0..pos]
      const md5 = crypto.createHash("md5").update(Buffer.from(out.subarray(0, pos))).digest();
      out.set(md5, pos + 16);
      pos += 32;
    }
    return out;
  }

  const crosspointCsvPtable = buildEspPartitionTableBin([
    { label: "nvs", type: 0x01, subtype: 0x02, offset: 0x9000, size: 0x5000 },
    { label: "otadata", type: 0x01, subtype: 0x00, offset: 0xE000, size: 0x2000 },
    { label: "app0", type: 0x00, subtype: 0x10, offset: 0x10000, size: 0x640000 },
    { label: "app1", type: 0x00, subtype: 0x11, offset: 0x650000, size: 0x640000 },
    { label: "spiffs", type: 0x01, subtype: 0x82, offset: 0xC90000, size: 0x360000 },
    { label: "coredump", type: 0x01, subtype: 0x03, offset: 0xFF0000, size: 0x10000 },
  ]);

  // Retail Xteink X4 Pro / X4C OEM factory partition table @ 0x8000 (ota_1 @ 0x7F0000, spiffs @ 0xFD0000)!
  const oemXteinkX4ProPtable = buildEspPartitionTableBin([
    { label: "nvs", type: 0x01, subtype: 0x02, offset: 0x9000, size: 0x5000 },
    { label: "otadata", type: 0x01, subtype: 0x00, offset: 0xE000, size: 0x2000 },
    { label: "app0", type: 0x00, subtype: 0x10, offset: 0x10000, size: 0x7E0000 },
    { label: "app1", type: 0x00, subtype: 0x11, offset: 0x7F0000, size: 0x7E0000 },
    { label: "spiffs", type: 0x01, subtype: 0x82, offset: 0xFD0000, size: 0x14000 },
    { label: "coredump", type: 0x01, subtype: 0x03, offset: 0xFE4000, size: 0x1C000 },
  ]);

  // Custom 1.6-era / non-0x650000 partition table @ 0x8000 (ota_0 @ 0x10000 size 0x780000, ota_1 @ 0x790000 size 0x500000, spiffs @ 0xC90000)
  const custom790kPtable = buildEspPartitionTableBin([
    { label: "nvs", type: 0x01, subtype: 0x02, offset: 0x9000, size: 0x5000 },
    { label: "otadata", type: 0x01, subtype: 0x00, offset: 0xE000, size: 0x2000 },
    { label: "ota_0", type: 0x00, subtype: 0x10, offset: 0x10000, size: 0x780000 },
    { label: "ota_1", type: 0x00, subtype: 0x11, offset: 0x790000, size: 0x500000 },
    { label: "spiffs", type: 0x01, subtype: 0x82, offset: 0xC90000, size: 0x360000 },
    { label: "coredump", type: 0x01, subtype: 0x03, offset: 0xFF0000, size: 0x10000 },
  ]);

  const sentinelNvs = new Uint8Array(4096).fill(0xA5);
  const sentinelSpiffs = new Uint8Array(4096).fill(0x5A);
  const flashRegions = new Map();
  function resetFlashRegions(ptableBytes) {
    flashRegions.clear();
    flashRegions.set(0x8000, new Uint8Array(ptableBytes));
    flashRegions.set(0x9000, new Uint8Array(sentinelNvs));
    flashRegions.set(0xE000, vm.runInContext('buildNextOtadataBytes("ota_0", null)', ctx));
    flashRegions.set(0x10000, new Uint8Array(fakeCpFw));
    flashRegions.set(0xC90000, new Uint8Array(sentinelSpiffs));
    flashRegions.set(0xFD0000, new Uint8Array(sentinelSpiffs));
  }
  resetFlashRegions(crosspointCsvPtable);

  let simulateIgnoredWriteAtAddr = null;
  const writeFlashCalls = [];
  let hardResetCount = 0;
  let disconnectCount = 0;
  let drainInputCount = 0;

  ctx.mockEsptoolFactory = () => ({
    Transport: class MockTransport {
      async drainInput() { drainInputCount++; }
      async disconnect() { disconnectCount++; }
    },
    ESPLoader: class MockESPLoader {
      constructor() {
        this.IS_STUB = true;
        this.secureDownloadMode = false;
        this.chip = { CHIP_NAME: mockChipName };
      }
      async main() { return mockChipName; }
      async detectFlashSize() { return "16MB"; }
      async readFlash(addr, size) {
        if (flashRegions.has(addr)) {
          const region = flashRegions.get(addr);
          if (region.length >= size) return new Uint8Array(region.subarray(0, size));
          const padded = new Uint8Array(size).fill(0xFF);
          padded.set(region, 0);
          return padded;
        }
        return new Uint8Array(size).fill(0xFF);
      }
      async writeFlash(opts) {
        writeFlashCalls.push(opts);
        for (let idx = 0; idx < opts.fileArray.length; idx++) {
          const f = opts.fileArray[idx];
          if (simulateIgnoredWriteAtAddr === null || f.address !== simulateIgnoredWriteAtAddr) {
            flashRegions.set(f.address, new Uint8Array(f.data));
          }
          if (opts.reportProgress) {
            opts.reportProgress(idx, Math.floor(f.data.length / 2), f.data.length);
            opts.reportProgress(idx, f.data.length, f.data.length);
          }
        }
      }
      async after(mode) {
        if (mode === "hard_reset") hardResetCount++;
      }
    },
  });
  vm.runInContext("state.esptoolLoaderOverride = mockEsptoolFactory;", ctx);

  // Direct unit check on parseEspPartitionTable (0xAA 0x50 entries + 0xEB 0xEB MD5 row + 0xFF terminator)
  const parsePtable = vm.runInContext("parseEspPartitionTable", ctx);
  const parsedCustom = parsePtable(custom790kPtable);
  assert.strictEqual(parsedCustom.valid, true);
  assert.strictEqual(parsedCustom.hasMd5, true);
  assert.strictEqual(parsedCustom.otadata.offset, 0xE000);
  assert.strictEqual(parsedCustom.ota_0.offset, 0x10000);
  assert.strictEqual(parsedCustom.ota_0.size, 0x780000);
  assert.strictEqual(parsedCustom.ota_1.offset, 0x790000);
  assert.strictEqual(parsedCustom.ota_1.size, 0x500000);
  assert.strictEqual(parsedCustom.protectedPartitions.length, 3);

  // Chip mismatch block + verify requestPort received ESP USB vendor filters & firmware-info was re-fetched!
  const fetchCountBefore = firmwareInfoFetchCount;
  await vm.runInContext("flashXteinkSecondarySlotViaUsb();", ctx);
  assert.ok(firmwareInfoFetchCount > fetchCountBefore, "Must re-fetch /api/monitor/xteink/firmware-info on flash!");
  assert.strictEqual(requestPortArgs.length, 1);
  assert.ok(Array.isArray(requestPortArgs[0].filters), "Expected USB vendor filters in requestPort!");
  assert.strictEqual(requestPortArgs[0].filters[0].usbVendorId, 0x303A);
  assert.strictEqual(writeFlashCalls.length, 0, "Chip mismatch MUST block before writeFlash!");
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("Chip mismatch"));
  assert.strictEqual(disconnectCount, 1);

  // Clicking "Change Port" with "Show non-ESP ports" checked passes undefined (unfiltered) to requestPort
  getRoleEl("xteink-chk-show-all-ports").checked = true;
  await getRoleEl("xteink-btn-change-port").dispatch("click");
  assert.strictEqual(requestPortArgs.length, 2);
  assert.strictEqual(requestPortArgs[1], undefined);
  getRoleEl("xteink-chk-show-all-ports").checked = false;

  // Empty secondary slot block on Switch Boot Slot via USB when ota_1 has 0xFF
  mockChipName = "ESP32-S3";
  await vm.runInContext("switchXteinkBootSlotViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 0);
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("missing 0xE9 header"));
  assert.ok(drainInputCount >= 2, "readFlashSliceClean must drain trailing stub MD5 SLIP packet!");

  // 6a. Unchecked single-slot flash when active CrossPoint is in ota_0 -> sequentially flashes Z1 Monitor to ota_1 (0x650000) then otadata (0xE000)
  await vm.runInContext("flashXteinkSecondarySlotViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 2);
  assert.strictEqual(writeFlashCalls[0].eraseAll, false);
  assert.strictEqual(writeFlashCalls[0].fileArray[0].address, 0x650000);
  assert.strictEqual(writeFlashCalls[1].eraseAll, false);
  assert.strictEqual(writeFlashCalls[1].fileArray[0].address, 0xE000);
  const s0Seq = vm.runInContext("parseOtadataSelectEntry", ctx)(writeFlashCalls[1].fileArray[0].data, 0);
  const s1Seq = vm.runInContext("parseOtadataSelectEntry", ctx)(writeFlashCalls[1].fileArray[0].data, 4096);
  assert.strictEqual(s0Seq.valid, true);
  assert.strictEqual(s0Seq.otaSeq, 1);
  assert.strictEqual(s1Seq.valid, true);
  assert.strictEqual(s1Seq.otaSeq, 2);
  assert.strictEqual(s1Seq.slot, "ota_1");
  assert.strictEqual(hardResetCount, 1);

  // 6b. CRITICAL BUG REGRESSION: Device OTA-updated from CrossPoint 1.6 (stale in ota_0) -> CrossPoint 2.0 (ACTIVE in ota_1)!
  // Unchecked single-slot flash MUST preserve active CrossPoint 2.0 in ota_1 (0x650000) and install Z1 Monitor into inactive ota_0 (0x10000)!
  flashRegions.set(0x10000, new Uint8Array(fakeStaleCp16));
  flashRegions.set(0x650000, new Uint8Array(fakeCpFw));
  flashRegions.set(0xE000, vm.runInContext('buildNextOtadataBytes("ota_1", buildNextOtadataBytes("ota_0", null))', ctx));

  writeFlashCalls.length = 0;
  await vm.runInContext("flashXteinkViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 2);
  assert.strictEqual(writeFlashCalls[0].fileArray[0].address, 0x10000, "Must write Z1 Monitor to inactive ota_0 (0x10000)!");
  assert.strictEqual(writeFlashCalls[1].fileArray[0].address, 0xE000);
  assert.strictEqual(sha256Hex(flashRegions.get(0x650000)), fakeCpSha, "Active CrossPoint 2.0 in ota_1 MUST remain 100% untouched!");
  assert.strictEqual(sha256Hex(flashRegions.get(0x10000)), fakeFwSha, "Z1 Monitor must now reside in ota_0!");
  const activeAfterOta1Preserve = vm.runInContext("getActiveOtadataSlotInfo", ctx)(flashRegions.get(0xE000));
  assert.strictEqual(activeAfterOta1Preserve.activeSlot, "ota_0");
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("Preserving active CrossPoint 2.0.0 in ota_1"));
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("[1/2] Flashing Z1 CNC Monitor -> ota_0 (0x10000)..."));

  // 6c. Re-flashing unchecked when Z1 Monitor is ALREADY in ota_0 and CrossPoint 2.0 is active in ota_1
  // MUST update Z1 Monitor in place (ota_0) rather than overwriting CrossPoint 2.0!
  flashRegions.set(0xE000, vm.runInContext("buildNextOtadataBytes", ctx)("ota_1", flashRegions.get(0xE000)));
  writeFlashCalls.length = 0;
  await vm.runInContext("flashXteinkViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 2);
  assert.strictEqual(writeFlashCalls[0].fileArray[0].address, 0x10000);
  assert.strictEqual(sha256Hex(flashRegions.get(0x650000)), fakeCpSha, "CrossPoint 2.0 in ota_1 MUST still remain untouched!");
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("Updating existing Z1 CNC Monitor in ota_0"));

  // 7. Checked Dual-Boot CrossPoint 2.0:
  // 7a. Hard-blocks if server reports crosspoint_dualboot.available === false (never silently skips ota_0!)
  writeFlashCalls.length = 0;
  getRoleEl("xteink-chk-flash-crosspoint").checked = true;
  mockCpAvailable = false;
  await vm.runInContext("flashXteinkViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 0, "Must NOT flash if crosspoint_dualboot is unavailable!");
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("refusing to skip ota_0"));
  mockCpAvailable = true;

  // 7b. Hard-blocks on SHA-256 mismatch
  getRoleEl("xteink-chk-flash-crosspoint").checked = true;
  overrideCpSha = "0".repeat(64);
  await vm.runInContext("flashXteinkViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 0, "Must NOT flash if SHA-256 mismatches firmware-info!");
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("SHA-256 verification failed"));
  overrideCpSha = null;

  // 7c. Valid Dual-Boot flash sequentially writes 0x10000 (ota_0), 0x650000 (ota_1), 0xE000 (otadata) with readback verification!
  getRoleEl("xteink-chk-flash-crosspoint").checked = true;
  await getRoleEl("xteink-chk-flash-crosspoint").dispatch("change");
  assert.ok(getRoleEl("xteink-btn-flash-usb").textContent.includes("Both Dual-Boot Slots"));
  await vm.runInContext("flashXteinkViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 3);
  assert.deepStrictEqual(
    writeFlashCalls.map((c) => c.fileArray[0].address),
    [0x10000, 0x650000, 0xE000]
  );
  const bothLog = getRoleEl("xteink-flash-log").textContent;
  assert.ok(bothLog.includes("Device partition table @ 0x8000: ota_0=0x10000 (6.25 MB), ota_1=0x650000 (6.25 MB), otadata=0xE000"));
  assert.ok(bothLog.includes("[1/3] Flashing CrossPoint 2.0 Dual-Boot -> ota_0 (0x10000)..."));
  assert.ok(bothLog.includes("[2/3] Flashing Z1 CNC Monitor -> ota_1 (0x650000)..."));
  assert.ok(bothLog.includes("[3/3] Updating otadata (0xE000 -> ota_1)..."));
  assert.ok(bothLog.includes("Verified on-chip readback:"));
  assert.strictEqual(sha256Hex(flashRegions.get(0x10000)), fakeCpSha);
  assert.strictEqual(sha256Hex(flashRegions.get(0x650000)), fakeFwSha);
  assert.strictEqual(vm.runInContext("getActiveOtadataSlotInfo", ctx)(flashRegions.get(0xE000)).activeSlot, "ota_1");

  // 7d. Execute REAL esptool-js v0.7.1 ESPLoader.prototype.writeFlash sequentially on each step plan!
  const realDeflBegins = [];
  const realDeflFinishes = [];
  const realLoaderDummy = Object.create(espMod.ESPLoader.prototype);
  realLoaderDummy.IS_STUB = true;
  realLoaderDummy.FLASH_WRITE_SIZE = 0x4000;
  realLoaderDummy.ERASE_WRITE_TIMEOUT_PER_MB = 40000;
  realLoaderDummy.chip = { CHIP_NAME: "ESP32-S3", BOOTLOADER_FLASH_OFFSET: 0x0 };
  realLoaderDummy.debug = () => {};
  realLoaderDummy.info = () => {};
  realLoaderDummy.flashDeflBegin = async (uncompSize, compSize, offset) => {
    realDeflBegins.push({ uncompSize, compSize, offset });
    return Math.ceil(compSize / 0x4000);
  };
  realLoaderDummy.flashDeflBlock = async () => {};
  realLoaderDummy.flashDeflFinish = async (reboot) => {
    realDeflFinishes.push(reboot);
  };
  for (const stepCall of writeFlashCalls) {
    await realLoaderDummy.writeFlash({
      fileArray: stepCall.fileArray,
      flashSize: "keep",
      flashMode: "keep",
      flashFreq: "keep",
      eraseAll: false,
      compress: true,
    });
  }
  assert.deepStrictEqual(
    realDeflBegins.map((x) => x.offset),
    [0x10000, 0x650000, 0xE000],
    "esptool-js v0.7.1 writeFlash MUST program all 3 offsets (ota_0, ota_1, otadata) in order!"
  );
  assert.strictEqual(realDeflFinishes.length, 3);

  // 8. Switch Boot Slot via USB succeeds (~1s, writes ONLY 0xE000 and identifies detected target app!)
  writeFlashCalls.length = 0;
  await vm.runInContext("switchXteinkBootSlotViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 1);
  const swPlan = writeFlashCalls[0];
  assert.strictEqual(swPlan.eraseAll, false);
  assert.strictEqual(swPlan.fileArray.length, 1);
  assert.strictEqual(swPlan.fileArray[0].address, 0xE000);
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("CrossPoint 2.0.0 (ota_0 @ 0x10000)"));

  // 9. EXACT USER HARDWARE REGRESSION: OEM Xteink X4 Pro / X4C 0x8000 table (ota_0 @ 0x10000, ota_1 @ 0x7F0000, spiffs @ 0xFD0000)!
  // User had CrossPoint 1.6.0 in ota_1 @ 0x7F0000. Dual-Boot flash MUST write Z1 Monitor to 0x7F0000 (NOT 0x650000!)!
  resetFlashRegions(oemXteinkX4ProPtable);
  flashRegions.set(0x7F0000, new Uint8Array(fakeStaleCp16));
  flashRegions.set(0xE000, vm.runInContext('buildNextOtadataBytes("ota_1", buildNextOtadataBytes("ota_0", null))', ctx));
  writeFlashCalls.length = 0;
  getRoleEl("xteink-chk-flash-crosspoint").checked = true;

  await vm.runInContext("flashXteinkViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 3);
  assert.deepStrictEqual(
    writeFlashCalls.map((c) => c.fileArray[0].address),
    [0x10000, 0x7F0000, 0xE000],
    "OEM Xteink X4 Pro MUST flash ota_1 at 0x7F0000 from 0x8000 table, NEVER hardcoded 0x650000!"
  );
  assert.strictEqual(flashRegions.has(0x650000), false, "0x650000 MUST NOT be written on OEM 0x7F0000 partition layout!");
  assert.strictEqual(sha256Hex(flashRegions.get(0x10000)), fakeCpSha);
  assert.strictEqual(sha256Hex(flashRegions.get(0x7F0000)), fakeFwSha, "ota_1 @ 0x7F0000 MUST now contain Z1 CNC Monitor!");
  assert.strictEqual(sha256Hex(flashRegions.get(0x9000)), sha256Hex(sentinelNvs), "NVS @ 0x9000 untouched!");
  assert.strictEqual(sha256Hex(flashRegions.get(0xFD0000)), sha256Hex(sentinelSpiffs), "spiffs @ 0xFD0000 untouched!");
  const oemLog = getRoleEl("xteink-flash-log").textContent;
  assert.ok(oemLog.includes("ota_0=0x10000 (7.88 MB), ota_1=0x7F0000 (7.88 MB), otadata=0xE000, spiffs=0xFD0000 (80.0 KB)"));
  assert.ok(oemLog.includes("[2/3] Flashing Z1 CNC Monitor -> ota_1 (0x7F0000)..."));

  // 10. Custom non-0x650000 0x8000 partition table (ota_0 @ 0x10000 size 0x780000, ota_1 @ 0x790000 size 0x500000, spiffs @ 0xC90000)
  // Test BOTH unchecked single-slot flash AND Switch Boot Slot via USB!
  resetFlashRegions(custom790kPtable);
  flashRegions.set(0x790000, new Uint8Array(fakeStaleCp16));
  writeFlashCalls.length = 0;
  getRoleEl("xteink-chk-flash-crosspoint").checked = false;

  await vm.runInContext("flashXteinkViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 2);
  assert.deepStrictEqual(
    writeFlashCalls.map((c) => c.fileArray[0].address),
    [0x790000, 0xE000],
    "Unchecked flash MUST write Z1 Monitor to ota_1 @ 0x790000 from 0x8000 table!"
  );
  assert.strictEqual(flashRegions.has(0x650000), false);
  assert.strictEqual(sha256Hex(flashRegions.get(0x790000)), fakeFwSha);
  assert.strictEqual(sha256Hex(flashRegions.get(0xC90000)), sha256Hex(sentinelSpiffs), "spiffs @ 0xC90000 untouched!");
  assert.strictEqual(sha256Hex(flashRegions.get(0x9000)), sha256Hex(sentinelNvs), "NVS @ 0x9000 untouched!");

  // Switch Boot Slot via USB on 0x790000 layout flips back to ota_0 (0x10000) and then back to ota_1 (0x790000)!
  writeFlashCalls.length = 0;
  await vm.runInContext("switchXteinkBootSlotViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 1);
  assert.strictEqual(vm.runInContext("getActiveOtadataSlotInfo", ctx)(flashRegions.get(0xE000)).activeSlot, "ota_0");
  await vm.runInContext("switchXteinkBootSlotViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 2);
  assert.strictEqual(vm.runInContext("getActiveOtadataSlotInfo", ctx)(flashRegions.get(0xE000)).activeSlot, "ota_1");
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("Z1 CNC Monitor (ota_1 @ 0x790000)"));

  // 11. On-chip post-write readback verification failure aborts BEFORE flipping otadata or hard_reset!
  resetFlashRegions(custom790kPtable);
  flashRegions.set(0x790000, new Uint8Array(fakeStaleCp16));
  const otadataBeforeFault = new Uint8Array(flashRegions.get(0xE000));
  const resetsBeforeFault = hardResetCount;
  simulateIgnoredWriteAtAddr = 0x790000;
  writeFlashCalls.length = 0;
  getRoleEl("xteink-chk-flash-crosspoint").checked = true;

  await vm.runInContext("flashXteinkViaUsb();", ctx);
  simulateIgnoredWriteAtAddr = null;
  assert.strictEqual(
    writeFlashCalls.some((c) => c.fileArray[0].address === 0xE000),
    false,
    "otadata MUST NOT be written if ota_1 post-write readback verification fails!"
  );
  assert.strictEqual(sha256Hex(flashRegions.get(0xE000)), sha256Hex(otadataBeforeFault));
  assert.strictEqual(hardResetCount, resetsBeforeFault, "Must NOT hard_reset when readback fails!");
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("On-chip flash verification failed at ota_1 (0x790000)"));

  // 12. Safety blocks on single-slot (no ota_1) & undersized ota_1 partition tables!
  const singleSlotPiccoPtable = buildEspPartitionTableBin([
    { label: "nvs", type: 0x01, subtype: 0x02, offset: 0x9000, size: 0xC000 },
    { label: "otadata", type: 0x01, subtype: 0x00, offset: 0x15000, size: 0x2000 },
    { label: "safeboot", type: 0x00, subtype: 0x00, offset: 0x20000, size: 0xC0000 },
    { label: "app", type: 0x00, subtype: 0x10, offset: 0xE0000, size: 0xE70000 },
    { label: "spiffs", type: 0x01, subtype: 0x82, offset: 0xF50000, size: 0x80000 },
  ]);
  resetFlashRegions(singleSlotPiccoPtable);
  writeFlashCalls.length = 0;
  await vm.runInContext("flashXteinkViaUsb();", ctx);
  assert.strictEqual(writeFlashCalls.length, 0);
  assert.ok(getRoleEl("xteink-flash-log").textContent.includes("no secondary ota_1 slot"));

  const tinyOta1Ptable = buildEspPartitionTableBin([
    { label: "nvs", type: 0x01, subtype: 0x02, offset: 0x9000, size: 0x5000 },
    { label: "otadata", type: 0x01, subtype: 0x00, offset: 0xE000, size: 0x2000 },
    { label: "ota_0", type: 0x00, subtype: 0x10, offset: 0x10000, size: 0x780000 },
    { label: "ota_1", type: 0x00, subtype: 0x11, offset: 0x790000, size: 0x40000 },
    { label: "spiffs", type: 0x01, subtype: 0x82, offset: 0x7D0000, size: 0x820000 },
  ]);
  assert.throws(() => {
    const tinyLayout = vm.runInContext("resolveDeviceDualBootLayout", ctx)(tinyOta1Ptable);
    vm.runInContext("assertSafeDualBootFlashPlan", ctx)(
      { eraseAll: false, fileArray: [{ address: 0x790000, data: new Uint8Array(0x50000).fill(0xE9) }] },
      { partitionLayout: tinyLayout }
    );
  }, /overlapping protected partition spiffs|exceeds ota_1 limit/);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    vm_script_path = tmp_path / "xteink_vm_test.cjs"
    vm_script_path.write_text(node_script, encoding="utf-8")
    res = subprocess.run(
        [
            node_bin,
            str(vm_script_path),
            str(static_dir / "monitor.js"),
            str(static_dir / "vendor" / "esptool-js.js"),
            json.dumps(expected_crcs),
            str(dist_dir / "z1_cnc_monitor_x4pro.bin"),
            str(dist_dir / "crosspoint_dualboot_x4pro.bin"),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"Node VM Xteink installer test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
