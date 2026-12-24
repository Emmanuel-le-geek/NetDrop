"""Tests automatisés de la découverte automatique à proximité (UDP 47892 + même IP publique)."""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import websockets

import app
import p2p_engine
from lan_discovery import NEARBY_UDP_PORT, NearbyDiscoveryService
from signaling_server import SignalingServer

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web-mobile"


def find_free_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def test_udp_nearby_discovery_and_ttl_expiry() -> None:
    udp_port = find_free_udp_port()
    found_ev = threading.Event()
    gone_ev = threading.Event()

    def on_changed(devs: dict) -> None:
        if "ND-NEAR-MOB1" in devs:
            found_ev.set()
        elif found_ev.is_set() and "ND-NEAR-MOB1" not in devs:
            gone_ev.set()

    svc = NearbyDiscoveryService(
        device_id="ND-NEAR-PC01",
        device_name="PC-Bureau",
        device_type="pc",
        app_version=app.APP_VERSION,
        http_port=47891,
        udp_port=udp_port,
        announce_interval=0.4,
        peer_ttl=1.0,
        on_nearby_changed=on_changed,
    )
    assert svc.start() is True
    try:
        # Simuler une annonce UDP d'un téléphone Android sur le réseau local
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        pkt = json.dumps(
            {
                "app": "netdrop",
                "action": "announce",
                "id": "ND-NEAR-MOB1",
                "name": "Galaxy-Test",
                "type": "mobile",
                "version": app.APP_VERSION,
                "http_port": 0,
            }
        ).encode("utf-8")
        sock.sendto(pkt, ("127.0.0.1", udp_port))
        sock.close()

        assert found_ev.wait(3.0), "Nearby UDP announcement not detected"
        devs = svc.get_nearby_devices()
        assert "ND-NEAR-MOB1" in devs
        assert devs["ND-NEAR-MOB1"]["name"] == "Galaxy-Test"
        assert devs["ND-NEAR-MOB1"]["type"] == "mobile"
        assert devs["ND-NEAR-MOB1"]["source"] == "udp"

        # Vérifier expiration automatique après silence > TTL
        assert gone_ev.wait(4.0), "Silent nearby device was not pruned after TTL"
        assert "ND-NEAR-MOB1" not in svc.get_nearby_devices()
        print("[PASS] UDP 47892 nearby discovery, metadata & automatic TTL expiry verified")
    finally:
        svc.stop()


def test_signaling_same_public_ip_fallback() -> None:
    async def _run() -> None:
        srv = SignalingServer(host="127.0.0.1", port=0)
        await srv.start()
        url = f"ws://127.0.0.1:{srv.bound_port}"
        try:
            async with (
                websockets.connect(url, additional_headers={"X-Forwarded-For": "203.0.113.10"}) as ws_a,
                websockets.connect(url, additional_headers={"X-Forwarded-For": "203.0.113.10"}) as ws_b,
                websockets.connect(url, additional_headers={"X-Forwarded-For": "198.51.100.77"}) as ws_c,
            ):
                await ws_a.send(json.dumps({"type": "register", "peer_id": "ND-IP-A", "name": "PC-Home", "device_type": "pc", "version": "1.6.5", "http_port": 47891, "peers": []}))
                await ws_b.send(json.dumps({"type": "register", "peer_id": "ND-IP-B", "name": "Pixel-Home", "device_type": "mobile", "version": "1.6.5", "http_port": 0, "peers": []}))
                await ws_c.send(json.dumps({"type": "register", "peer_id": "ND-IP-C", "name": "PC-Remote", "device_type": "pc", "version": "1.6.5", "http_port": 47891, "peers": []}))
                await asyncio.sleep(0.25)

                await ws_a.send(json.dumps({"type": "scan_nearby"}))
                found_b = False
                saw_c = False
                got_after_scan = 0
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and not found_b:
                    raw = await asyncio.wait_for(ws_a.recv(), timeout=2.0)
                    msg = json.loads(raw)
                    if msg.get("type") == "nearby_peers":
                        got_after_scan += 1
                        ids = {p["id"] for p in msg.get("peers") or []}
                        if "ND-IP-B" in ids:
                            found_b = True
                        if "ND-IP-C" in ids:
                            saw_c = True
                assert got_after_scan >= 1
                assert found_b is True, "Expected same-IP peer ND-IP-B in nearby_peers"
                assert saw_c is False, "Different-IP peer ND-IP-C must NOT appear in nearby_peers"
        finally:
            await srv.stop()

    asyncio.run(_run())
    print("[PASS] SignalingServer same-public-IP fallback (X-Forwarded-For + isolation) verified")


def test_firewall_includes_udp_47892() -> None:
    captured_cmds: list[str] = []

    def fake_run(cmd, **kwargs):
        captured_cmds.append(" ".join(cmd) if isinstance(cmd, list) else str(cmd))
        m = mock.MagicMock()
        m.returncode = 0
        m.stdout = ""
        m.stderr = ""
        return m

    with (
        mock.patch.object(p2p_engine.sys, "platform", "win32"),
        mock.patch.object(p2p_engine, "is_windows_admin", return_value=True),
        mock.patch.object(p2p_engine.subprocess, "run", side_effect=fake_run),
    ):
        ok, msg = p2p_engine.add_windows_firewall_rules(sys.executable)
        assert ok is True, msg
        joined = "\n".join(captured_cmds)
        assert f"localport={NEARBY_UDP_PORT}" in joined and "protocol=UDP" in joined, joined
    print("[PASS] Windows Firewall rule adds explicit UDP 47892 inbound/outbound")


def test_ui_nearby_add_ignore_and_android_wiring() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="nd_nearby_ui_"))
    app.get_config_path = lambda: tmp_dir / "config.json"  # type: ignore[assignment]
    try:
        ui = app.NetDropApp(start_minimized_cli=True)
        ui._handle_engine_event(
            {
                "type": "nearby_devices_updated",
                "devices": {
                    "ND-AUTO-9999": {
                        "id": "ND-AUTO-9999",
                        "name": "Pixel Proche",
                        "type": "mobile",
                        "version": "1.6.5",
                        "ip": "192.168.1.99",
                        "http_port": 0,
                        "source": "udp",
                    },
                    "ND-IGNR-1111": {
                        "id": "ND-IGNR-1111",
                        "name": "PC Ignoré",
                        "type": "pc",
                        "version": "1.6.5",
                        "ip": "192.168.1.88",
                        "http_port": 47891,
                        "source": "udp",
                    },
                },
            }
        )
        ui._add_nearby_device(ui.nearby_devices["ND-AUTO-9999"])
        saved_peers = app.load_config()["peers"]
        assert any(p["id"] == "ND-AUTO-9999" and p["name"] == "Pixel Proche" and p["device_type"] == "mobile" for p in saved_peers)

        ui._ignore_nearby_device("ND-IGNR-1111")
        assert "ND-IGNR-1111" in app.load_config()["ignored_nearby_ids"]
        ui._reset_ignored_nearby()
        assert app.load_config()["ignored_nearby_ids"] == []

        ui.after(200, ui.shutdown)
        ui.mainloop()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    # Android & JS syntax checks
    java = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
    assert "scanNearbyDevices" in java and "announceNearby" in java and "47892" in java and "MulticastLock" in java
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert "btn-scan-nearby" in html and "nearby-devices-list" in html and "onrender.com" not in html
    for f in ("p2p_client.js", "app.js"):
        proc = subprocess.run(["node", "--check", str(WEB_DIR / f)], capture_output=True, text=True)
        assert proc.returncode == 0, f"JS syntax error in {f}: {proc.stderr}"
    print("[PASS] PC nearby UI (+ Ajouter / Masquer) & Android UDP 47892 + same-IP wiring verified")


if __name__ == "__main__":
    test_udp_nearby_discovery_and_ttl_expiry()
    test_signaling_same_public_ip_fallback()
    test_firewall_includes_udp_47892()
    test_ui_nearby_add_ignore_and_android_wiring()
    print("\nALL NEARBY DISCOVERY TESTS PASSED!")
