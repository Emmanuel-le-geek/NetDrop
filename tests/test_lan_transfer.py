"""Tests automatisés du mode Réseau local / Hors ligne (LAN) de NetDrop."""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lan_transfer import (
    LAN_PROTO,
    LanDiscoveryService,
    LanHttpServer,
    LanPeer,
    is_private_lan_ip,
    ping_lan_peer,
    send_manifest_lan_http,
)
from p2p_engine import P2PEngine, build_manifest
from signaling_server import SignalingServer

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web-mobile"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            blk = fh.read(1024 * 1024)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def find_free_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def test_lan_helpers_and_android_config() -> None:
    assert is_private_lan_ip("192.168.1.42") is True
    assert is_private_lan_ip("10.0.0.5") is True
    assert is_private_lan_ip("172.16.0.10") is True
    assert is_private_lan_ip("127.0.0.1") is True
    assert is_private_lan_ip("8.8.8.8") is False
    assert is_private_lan_ip("example.com") is False

    manifest = (ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert 'android:usesCleartextTraffic="true"' in manifest
    assert 'android:networkSecurityConfig="@xml/network_security_config"' in manifest
    assert "ACCESS_WIFI_STATE" in manifest
    assert "CHANGE_WIFI_MULTICAST_STATE" in manifest

    nsc = (ROOT / "android" / "app" / "src" / "main" / "res" / "xml" / "network_security_config.xml").read_text(encoding="utf-8")
    assert 'cleartextTrafficPermitted="true"' in nsc

    java = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
    assert "discoverLanPeers" in java and "getLocalIp" in java and "MulticastLock" in java

    for js_file in ("lan_client.js", "app.js"):
        proc = subprocess.run(["node", "--check", str(WEB_DIR / js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, f"JS syntax error in {js_file}: {proc.stderr}"

    index_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert "lan_client.js" in index_html
    assert "chk-lan-mode" in index_html and "btn-lan-scan" in index_html and "btn-lan-ping" in index_html
    print("[PASS] LAN helpers, Android cleartext/multicast config & JS syntax verified")


def test_http_ping_upload_50mb_and_security() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nd_lan_http_"))
    recv_dir = tmp / "recv"
    send_dir = tmp / "send"
    recv_dir.mkdir()
    send_dir.mkdir()
    events: list[dict] = []

    def auth_cb(sender_id: str, raw_target: str):
        return False, "Accès refusé par test.", None

    srv = LanHttpServer(
        device_id="ND-LAN0-RX01",
        device_name="PC-LAN-RX",
        device_type="pc",
        receive_dir=recv_dir,
        port=0,
        on_event=events.append,
        authorize_target_dir=auth_cb,
    )
    port = srv.start()
    try:
        # 1) /ping
        peer = ping_lan_peer("127.0.0.1", port=port)
        assert peer is not None and peer.device_id == "ND-LAN0-RX01" and peer.http_port == port

        # 2) Headers CORS & Private Network Access
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("OPTIONS", "/upload")
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 204
        assert resp.getheader("Access-Control-Allow-Origin") == "*"
        assert resp.getheader("Access-Control-Allow-Private-Network") == "true"
        conn.close()

        # 3) Rejet SHA-256 invalide (422 + aucun fichier laissé)
        bad_data = b"hello corrupted payload"
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/upload",
            body=bad_data,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Length": str(len(bad_data)),
                "X-NetDrop-Filename": "corrupt.bin",
                "X-NetDrop-Sha256": "0" * 64,
            },
        )
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status == 422
        assert not (recv_dir / "corrupt.bin").exists()

        # 4) Blocage path traversal (400) et target_dir non autorisé (403)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/upload",
            body=b"abc",
            headers={
                "Content-Length": "3",
                "X-NetDrop-RelPath": "../escape.txt",
            },
        )
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status == 400

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/upload",
            body=b"abc",
            headers={
                "Content-Length": "3",
                "X-NetDrop-Filename": "ok.txt",
                "X-NetDrop-Target-Dir": str(tmp),
            },
        )
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status == 403
        print("[PASS] LAN HTTP /ping, CORS/PNA, SHA-256 422 rejection & path traversal/403 verified")

        # 5) Transfert direct TCP/HTTP 50 Mo + SHA-256 + débit
        big_file = send_dir / "lan_50mb.bin"
        h = hashlib.sha256()
        blk = os.urandom(1024 * 1024)
        with big_file.open("wb") as fh:
            for i in range(50):
                b = bytes([i & 255]) + blk[1:]
                fh.write(b)
                h.update(b)
        expected_sha = h.hexdigest()

        manifest = build_manifest([str(big_file)])
        res = send_manifest_lan_http(
            manifest=manifest,
            peer=peer,
            sender_id="ND-LAN0-TX01",
            sender_name="PC-LAN-TX",
            transfer_id="lan_bench_50m",
            on_event=events.append,
        )
        assert res["ok"] is True
        saved = Path(str(res["saved_path"]))
        assert saved.exists() and saved.stat().st_size == 50 * 1024 * 1024
        assert sha256_file(saved) == expected_sha
        print(
            f"[PASS] LAN HTTP 50 Mo transfer: {res['avg_speed_mbps']:.2f} Mo/s "
            f"en {res['duration_seconds']:.3f}s (SHA-256 OK)"
        )

        # 6) Compatibilité client JS (lan_client.js RFC1918 + live ping/upload via Node)
        js = f"""
const lan = require('./web-mobile/lan_client.js');
if (!lan.isPrivateLanHost('192.168.0.10')) throw new Error('rfc1918 192');
if (!lan.isPrivateLanHost('10.1.2.3')) throw new Error('rfc1918 10');
if (!lan.isPrivateLanHost('172.20.1.5')) throw new Error('rfc1918 172');
if (lan.isPrivateLanHost('1.1.1.1')) throw new Error('public ip allowed!');
if (lan.parseLanEndpoint('https://evil.com') !== null) throw new Error('public domain allowed!');
(async () => {{
  const p = await lan.pingLanPeer('127.0.0.1', {port}, 2000);
  if (!p || p.device_id !== 'ND-LAN0-RX01') throw new Error('JS ping failed: ' + JSON.stringify(p));
  const payload = Buffer.from('NetDrop Android LAN test payload!');
  const crypto = require('crypto');
  const sha = crypto.createHash('sha256').update(payload).digest('hex');
  const r = await fetch('http://127.0.0.1:{port}/upload', {{
    method: 'POST',
    headers: {{
      'Content-Type': 'application/octet-stream',
      'X-NetDrop-Filename': encodeURIComponent('from_node_lan.txt'),
      'X-NetDrop-Sha256': sha,
      'X-NetDrop-Sender-Id': 'ND-MOBI-LAN1',
      'X-NetDrop-Sender-Name': 'AndroidLAN',
    }},
    body: payload,
  }});
  const body = await r.json();
  if (!r.ok || !body.ok || body.sha256 !== sha) throw new Error('JS upload failed: ' + JSON.stringify(body));
  console.log('NODE_LAN_OK');
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run(["node", "-e", js], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0 and "NODE_LAN_OK" in proc.stdout, proc.stderr or proc.stdout
        assert (recv_dir / "from_node_lan.txt").read_bytes() == b"NetDrop Android LAN test payload!"
        print("[PASS] JS lan_client.js RFC1918 guard, live /ping & /upload verified")
    finally:
        srv.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def test_udp_discovery_and_offline_auto_routing() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nd_lan_off_"))
    try:
        # 1) Découverte UDP (injection locale directe du paquet announce sur loopback)
        udp_port = find_free_udp_port()
        discovered_ev = threading.Event()
        disc = LanDiscoveryService(
            device_id="ND-DISC-A001",
            device_name="PC-A",
            device_type="pc",
            http_port=47891,
            discovery_port=udp_port,
            announce_interval=60.0,
            on_peers_changed=lambda peers: discovered_ev.set() if "ND-DISC-B001" in peers else None,
        )
        assert disc.start() is True
        try:
            sender_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            pkt = json.dumps(
                {
                    "proto": LAN_PROTO,
                    "type": "announce",
                    "device_id": "ND-DISC-B001",
                    "device_name": "Pixel-LAN",
                    "device_type": "mobile",
                    "http_port": 47891,
                }
            ).encode("utf-8")
            sender_sock.sendto(pkt, ("127.0.0.1", udp_port))
            sender_sock.close()
            assert discovered_ev.wait(3.0), "UDP announce not received"
            p = disc.get_peer("ND-DISC-B001")
            assert p is not None and p.device_name == "Pixel-LAN" and p.device_type == "mobile"
            print("[PASS] UDP LAN discovery (announce -> live peer map) verified")
        finally:
            disc.stop()

        # 2) Mode 100% HORS LIGNE : serveur de signalisation injoignable, routage auto LAN TCP/HTTP
        recv_dir = tmp / "offline_recv"
        send_file = tmp / "offline_file.bin"
        send_file.write_bytes(os.urandom(4 * 1024 * 1024))
        expected_sha = sha256_file(send_file)

        tx_done = threading.Event()
        rx_done = threading.Event()
        tx_ev: dict = {}
        rx_ev: dict = {}

        def on_tx(ev: dict) -> None:
            nonlocal tx_ev
            if ev.get("type") == "transfer_completed" and ev.get("direction") == "send":
                tx_ev = ev
                tx_done.set()

        def on_rx(ev: dict) -> None:
            nonlocal rx_ev
            if ev.get("type") == "transfer_completed" and ev.get("direction") == "receive":
                rx_ev = ev
                rx_done.set()

        offline_url = "ws://127.0.0.1:1"  # Volontairement injoignable (0 Internet / 0 Render)
        rx = P2PEngine(
            device_id="ND-OFFL-RX01",
            device_name="Offline-RX",
            signaling_url=offline_url,
            receive_dir=str(recv_dir),
            enable_lan=True,
            lan_discovery_port=find_free_udp_port(),
            lan_http_port=0,
            on_event=on_rx,
        )
        tx = P2PEngine(
            device_id="ND-OFFL-TX01",
            device_name="Offline-TX",
            signaling_url=offline_url,
            receive_dir=str(tmp / "tx_unused"),
            enable_lan=True,
            lan_discovery_port=find_free_udp_port(),
            lan_http_port=0,
            on_event=on_tx,
        )
        rx.start()
        tx.start()
        try:
            rx_info = rx.get_lan_info()
            reg = tx.ping_and_register_lan_peer("127.0.0.1", port=int(rx_info["http_port"]))
            assert reg is not None and reg["device_id"] == "ND-OFFL-RX01"
            assert tx.is_peer_reachable_lan("ND-OFFL-RX01") is True

            tx.send_paths([str(send_file)], ["ND-OFFL-RX01"], {"ND-OFFL-RX01": "Offline-RX"})
            assert rx_done.wait(15.0), "Offline LAN RX timeout"
            assert tx_done.wait(15.0), "Offline LAN TX timeout"
            assert tx_ev.get("transport") == "lan_http"
            assert rx_ev.get("transport") == "lan_http"
            saved = Path(str(rx_ev["saved_path"]))
            assert saved.exists() and sha256_file(saved) == expected_sha
            print(
                f"[PASS] 100% Offline auto-routing via LAN HTTP verified "
                f"({tx_ev['avg_speed_mbps']:.2f} Mo/s, transport=lan_http, SHA-256 OK)"
            )
        finally:
            tx.stop()
            rx.stop()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_lan_helpers_and_android_config()
    test_http_ping_upload_50mb_and_security()
    test_udp_discovery_and_offline_auto_routing()
    print("\nALL LAN / OFFLINE TESTS PASSED!")
