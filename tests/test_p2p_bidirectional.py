"""Test bidirectionnel obligatoire NetDrop P2P (Android <-> PC).

Vérifie AVANT chaque build / release :
1. Suite 1 : Transfert WebRTC réel bidirectionnel (768 Ko Android -> PC et 768 Ko PC -> Android)
   avec vrai SignalingServer + vrai P2PEngine + pair mobile simulé (incl. candidat ICE anticipé
   et type "ice-candidate"), contrôle des candidats SDP distants (échec immédiat si remote=[aucun]),
   ouverture DataChannel et vérification SHA-256 identique dans les deux sens.
2. Suite 2 : Tests Node.js sur web-mobile/p2p_client.js (extraction a=candidate: depuis SDP aiortc,
   résumé jamais "aucun", tampon _earlyIce / pendingCandidates, types ice_candidate / candidate /
   ice-candidate, badge "Connecté" non tronqué).
3. Suite 3 : Test E2E réel dans Chromium headless (si Chrome/Edge présent sur la machine) exécutant
   le vrai web-mobile/p2p_client.js face au vrai P2PEngine PC dans les deux sens (512 Ko), avec
   contrôle strict de l'absence de remote=[aucun], présence de datachannel_open et SHA-256 identique.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.sdp import candidate_from_sdp
from websockets.asyncio.client import connect

from p2p_engine import (
    P2PEngine,
    extract_sdp_candidates,
    summarize_candidate_types,
)
from signaling_server import SignalingServer

WEB_DIR = ROOT / "web-mobile"
SUITE1_FILE_SIZE = 768 * 1024  # 768 Ko
SUITE3_FILE_SIZE = 512 * 1024  # 512 Ko
CHUNK_SIZE = 32 * 1024

CHROME_CANDIDATES = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path("/usr/bin/google-chrome"),
    Path("/usr/bin/chromium"),
    Path("/usr/bin/chromium-browser"),
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def find_browser() -> Optional[Path]:
    for cand in CHROME_CANDIDATES:
        if cand.exists():
            return cand
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


class SignalingThread:
    def __init__(self) -> None:
        self.server = SignalingServer(host="127.0.0.1", port=0)
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.stop_event: Optional[asyncio.Event] = None
        self.thread = threading.Thread(target=self._run, name="TestSigServer", daemon=True)

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.server.bound_port}"

    def start(self) -> None:
        self.thread.start()
        assert self.ready.wait(timeout=5.0), "SignalingServer failed to start"

    def stop(self) -> None:
        if self.stop_event is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.stop_event.set)
        self.thread.join(timeout=5.0)

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.stop_event = asyncio.Event()
        self.loop.run_until_complete(self._main())

    async def _main(self) -> None:
        await self.server.start()
        self.ready.set()
        assert self.stop_event is not None
        await self.stop_event.wait()
        await self.server.stop()


class EventCollector:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: list[dict[str, Any]] = []

    def __call__(self, event: dict[str, Any]) -> None:
        with self.lock:
            self.events.append(event)

    def wait_for(self, predicate, timeout: float = 30.0, desc: str = "event") -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                for ev in self.events:
                    if predicate(ev):
                        return ev
            time.sleep(0.05)
        raise TimeoutError(f"Timeout waiting for {desc} after {timeout}s")

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.events)


async def _run_simulated_android_peer(
    ws_url: str,
    android_id: str,
    pc_id: str,
    upload_name: str,
    upload_bytes: bytes,
    upload_sha: str,
    timeout: float = 35.0,
) -> dict[str, Any]:
    """Simule un client Android WebRTC : envoie upload_bytes vers PC, puis reçoit un fichier depuis PC."""
    result: dict[str, Any] = {
        "a2p_remote_cands": [],
        "a2p_dc_open": False,
        "a2p_transfer_done": False,
        "p2a_remote_cands": [],
        "p2a_dc_open": False,
        "p2a_received_bytes": b"",
        "p2a_file_name": "",
        "p2a_sha256": "",
        "p2a_done": False,
        "ice_failures": [],
    }
    upload_tid = uuid.uuid4().hex
    cfg = RTCConfiguration(iceServers=[])

    async with connect(ws_url, open_timeout=10) as ws:
        await ws.send(
            json.dumps(
                {
                    "type": "register",
                    "peer_id": android_id,
                    "name": "Android-Sim",
                    "device_type": "mobile",
                    "peers": [pc_id],
                }
            )
        )

        # Attendre la présence en ligne du PC
        async def _recv_json() -> dict[str, Any]:
            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
            return json.loads(raw)

        # ------------------------------------------------------------------
        # Direction 1 : Android -> PC (768 Ko)
        # ------------------------------------------------------------------
        pc_a2p = RTCPeerConnection(configuration=cfg)
        dc_a2p = pc_a2p.createDataChannel("netdrop", ordered=True)
        dc_open_ev = asyncio.Event()
        control_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        @dc_a2p.on("open")
        def _on_a2p_open() -> None:
            result["a2p_dc_open"] = True
            dc_open_ev.set()

        @dc_a2p.on("message")
        def _on_a2p_msg(msg: Any) -> None:
            if isinstance(msg, str):
                control_q.put_nowait(json.loads(msg))

        @pc_a2p.on("iceconnectionstatechange")
        def _on_a2p_ice() -> None:
            if pc_a2p.iceConnectionState == "failed":
                result["ice_failures"].append("a2p:ice=failed")

        # Envoyer un candidat trickle anticipé avec type "ice-candidate" (tiret) AVANT l'offre
        # pour valider le relais signaling_server + le tampon _early_ice du PC
        dummy_cand = "foundation1 1 udp 2122260223 127.0.0.1 54321 typ host"
        await ws.send(
            json.dumps(
                {
                    "type": "ice-candidate",
                    "to": pc_id,
                    "transfer_id": upload_tid,
                    "payload": {"candidate": dummy_cand, "sdpMid": "0", "sdpMLineIndex": 0},
                }
            )
        )

        offer = await pc_a2p.createOffer()
        await pc_a2p.setLocalDescription(offer)
        await ws.send(
            json.dumps(
                {
                    "type": "offer",
                    "to": pc_id,
                    "transfer_id": upload_tid,
                    "payload": {"sdp": pc_a2p.localDescription.sdp, "type": pc_a2p.localDescription.type},
                }
            )
        )

        # Attendre answer du PC
        while True:
            msg = await _recv_json()
            if msg.get("type") == "answer" and msg.get("transfer_id") == upload_tid:
                ans_payload = msg.get("payload") or {}
                ans_sdp = str(ans_payload.get("sdp") or "")
                cands = extract_sdp_candidates(ans_sdp)
                result["a2p_remote_cands"] = [c["type"] for c in cands]
                assert len(cands) > 0, "ECHEC Android->PC: remote=[aucun] dans le SDP answer du PC!"
                await pc_a2p.setRemoteDescription(
                    RTCSessionDescription(sdp=ans_sdp, type=ans_payload["type"])
                )
                break
            if msg.get("type") == "error":
                raise AssertionError(f"Erreur signalisation Android->PC: {msg}")

        await asyncio.wait_for(dc_open_ev.wait(), timeout=20.0)

        manifest = {
            "is_folder": False,
            "root_name": upload_name,
            "total_bytes": len(upload_bytes),
            "files": [{"index": 0, "rel_path": upload_name, "size": len(upload_bytes)}],
        }
        dc_a2p.send(
            json.dumps(
                {
                    "type": "transfer_init",
                    "transfer_id": upload_tid,
                    "sender_id": android_id,
                    "sender_name": "Android-Sim",
                    "manifest": manifest,
                }
            )
        )
        ready = await asyncio.wait_for(control_q.get(), timeout=15.0)
        assert ready.get("type") == "transfer_ready", f"Attendu transfer_ready, reçu {ready}"

        dc_a2p.send(json.dumps({"type": "file_start", "index": 0, "offset": 0, "chunk_size": CHUNK_SIZE}))
        for off in range(0, len(upload_bytes), CHUNK_SIZE):
            dc_a2p.send(upload_bytes[off : off + CHUNK_SIZE])
            if off % (256 * 1024) == 0:
                await asyncio.sleep(0.005)
        dc_a2p.send(json.dumps({"type": "file_end", "index": 0, "sha256": upload_sha}))

        got_ack = False
        got_done = False
        deadline = time.monotonic() + 25.0
        while not (got_ack and got_done) and time.monotonic() < deadline:
            cmsg = await asyncio.wait_for(control_q.get(), timeout=15.0)
            if cmsg.get("type") == "file_ack":
                assert cmsg.get("ok") is True, f"file_ack en échec: {cmsg}"
                got_ack = True
            elif cmsg.get("type") == "transfer_done":
                assert cmsg.get("ok") is True, f"transfer_done en échec: {cmsg}"
                got_done = True
        assert got_ack and got_done, "Android->PC incomplet (ack/done manquant)"
        result["a2p_transfer_done"] = True
        await asyncio.sleep(0.2)
        await pc_a2p.close()

        # ------------------------------------------------------------------
        # Direction 2 : PC -> Android (768 Ko) — en attente de l'offre PC
        # ------------------------------------------------------------------
        p2a_done_ev = asyncio.Event()
        pc_p2a: Optional[RTCPeerConnection] = None
        recv_buf = bytearray()
        expected_sha_p2a = ""
        pending_p2a_ice: list[dict[str, Any]] = []
        p2a_remote_set = False

        while not p2a_done_ev.is_set():
            msg = await _recv_json()
            mtype = msg.get("type")
            tid = str(msg.get("transfer_id") or "")

            if mtype in ("ice_candidate", "ice-candidate", "candidate"):
                payload = msg.get("payload") or {}
                if pc_p2a is not None and p2a_remote_set and payload.get("candidate"):
                    cleaned = str(payload["candidate"]).replace("candidate:", "").strip()
                    if cleaned:
                        cobj = candidate_from_sdp(cleaned)
                        cobj.sdpMid = payload.get("sdpMid", "0")
                        cobj.sdpMLineIndex = payload.get("sdpMLineIndex", 0)
                        await pc_p2a.addIceCandidate(cobj)
                else:
                    pending_p2a_ice.append(payload)
                continue

            if mtype == "offer":
                offer_payload = msg.get("payload") or {}
                offer_sdp = str(offer_payload.get("sdp") or "")
                cands = extract_sdp_candidates(offer_sdp)
                result["p2a_remote_cands"] = [c["type"] for c in cands]
                assert len(cands) > 0, "ECHEC PC->Android: remote=[aucun] dans le SDP offer du PC!"

                pc_p2a = RTCPeerConnection(configuration=cfg)

                @pc_p2a.on("iceconnectionstatechange")
                def _on_p2a_ice() -> None:
                    if pc_p2a is not None and pc_p2a.iceConnectionState == "failed":
                        result["ice_failures"].append("p2a:ice=failed")

                @pc_p2a.on("datachannel")
                def _on_p2a_dc(ch) -> None:
                    result["p2a_dc_open"] = True

                    @ch.on("message")
                    def _on_p2a_msg(data: Any) -> None:
                        nonlocal expected_sha_p2a
                        if isinstance(data, (bytes, bytearray, memoryview)):
                            recv_buf.extend(bytes(data))
                            return
                        if not isinstance(data, str):
                            return
                        ctl = json.loads(data)
                        ct = ctl.get("type")
                        if ct == "transfer_init":
                            m = ctl.get("manifest") or {}
                            result["p2a_file_name"] = str(m.get("root_name") or "")
                            ch.send(
                                json.dumps(
                                    {
                                        "type": "transfer_ready",
                                        "transfer_id": tid,
                                        "resume_file_index": 0,
                                        "resume_offset": 0,
                                    }
                                )
                            )
                        elif ct == "file_end":
                            expected_sha_p2a = str(ctl.get("sha256") or "").lower()
                            got_sha = sha256_bytes(bytes(recv_buf)).lower()
                            result["p2a_sha256"] = got_sha
                            result["p2a_received_bytes"] = bytes(recv_buf)
                            ok = got_sha == expected_sha_p2a
                            ch.send(json.dumps({"type": "file_ack", "index": int(ctl.get("index", 0)), "ok": ok}))
                            ch.send(json.dumps({"type": "transfer_done", "transfer_id": tid, "ok": ok}))
                            result["p2a_done"] = ok
                            p2a_done_ev.set()

                await pc_p2a.setRemoteDescription(
                    RTCSessionDescription(sdp=offer_sdp, type=offer_payload["type"])
                )
                p2a_remote_set = True
                for item in pending_p2a_ice:
                    if item.get("candidate"):
                        cleaned = str(item["candidate"]).replace("candidate:", "").strip()
                        if cleaned:
                            cobj = candidate_from_sdp(cleaned)
                            cobj.sdpMid = item.get("sdpMid", "0")
                            cobj.sdpMLineIndex = item.get("sdpMLineIndex", 0)
                            await pc_p2a.addIceCandidate(cobj)
                pending_p2a_ice.clear()

                answer = await pc_p2a.createAnswer()
                await pc_p2a.setLocalDescription(answer)
                await ws.send(
                    json.dumps(
                        {
                            "type": "answer",
                            "to": pc_id,
                            "transfer_id": tid,
                            "payload": {
                                "sdp": pc_p2a.localDescription.sdp,
                                "type": pc_p2a.localDescription.type,
                            },
                        }
                    )
                )

                # Attendre fin de transfert PC -> Android
                await asyncio.wait_for(p2a_done_ev.wait(), timeout=30.0)
                await asyncio.sleep(0.3)
                await pc_p2a.close()
                break

    return result


def test_suite1_bidirectional_aiortc() -> None:
    print("[SUITE 1] Transfert bidirectionnel WebRTC (768 Ko Android <-> PC)...")
    tmp = Path(tempfile.mkdtemp(prefix="nd_bidi_s1_"))
    recv_dir = tmp / "pc_recv"
    send_dir = tmp / "pc_send"
    recv_dir.mkdir()
    send_dir.mkdir()

    sig = SignalingThread()
    ev_pc = EventCollector()
    pc_engine = P2PEngine(
        device_id="ND-PC00-BIDI",
        device_name="PC-Bidi",
        signaling_url="ws://127.0.0.1:0",
        receive_dir=str(recv_dir),
        peers=["ND-ANDR-BIDI"],
        stun_servers=[],
        enable_lan=False,
        on_event=ev_pc,
    )

    try:
        sig.start()
        pc_engine.signaling_url = sig.url
        pc_engine.start()

        ev_pc.wait_for(lambda e: e.get("type") == "signaling_status" and e.get("status") == "connected", 15.0, "PC connected")

        a2p_bytes = os.urandom(SUITE1_FILE_SIZE)
        a2p_sha = sha256_bytes(a2p_bytes)
        p2a_bytes = os.urandom(SUITE1_FILE_SIZE)
        p2a_file = send_dir / "pc_to_android_768k.bin"
        p2a_file.write_bytes(p2a_bytes)
        p2a_sha = sha256_bytes(p2a_bytes)

        async def _drive() -> dict[str, Any]:
            android_task = asyncio.create_task(
                _run_simulated_android_peer(
                    ws_url=sig.url,
                    android_id="ND-ANDR-BIDI",
                    pc_id="ND-PC00-BIDI",
                    upload_name="android_to_pc_768k.bin",
                    upload_bytes=a2p_bytes,
                    upload_sha=a2p_sha,
                )
            )
            # Attendre que la direction Android -> PC soit reçue par le PC
            deadline = time.monotonic() + 30.0
            got_a2p = False
            while time.monotonic() < deadline:
                if any(e.get("type") == "transfer_completed" and e.get("direction") == "receive" for e in ev_pc.snapshot()):
                    got_a2p = True
                    break
                if android_task.done():
                    android_task.result()  # propagate exception if failed
                await asyncio.sleep(0.1)
            assert got_a2p, "ECHEC Android->PC: transfer_completed non reçu côté PC"

            # Lancer la direction PC -> Android
            pc_engine.send_paths([str(p2a_file)], ["ND-ANDR-BIDI"], peer_names={"ND-ANDR-BIDI": "Android-Sim"})
            return await asyncio.wait_for(android_task, timeout=40.0)

        res = asyncio.run(_drive())
        assert not res["ice_failures"], f"Echecs ICE détectés: {res['ice_failures']}"
        assert res["a2p_dc_open"] and res["a2p_transfer_done"], "Direction Android->PC incomplète"
        assert res["a2p_remote_cands"], "Android->PC remote=[aucun]"

        a2p_ev = ev_pc.wait_for(
            lambda e: e.get("type") == "transfer_completed" and e.get("direction") == "receive",
            10.0,
            "PC receive completed",
        )
        saved_a2p = Path(a2p_ev["saved_path"])
        assert saved_a2p.exists(), f"Fichier reçu introuvable: {saved_a2p}"
        assert sha256_file(saved_a2p) == a2p_sha, "SHA-256 Android->PC différent!"

        assert res["p2a_dc_open"] and res["p2a_done"], "Direction PC->Android incomplète"
        assert res["p2a_remote_cands"], "PC->Android remote=[aucun]"
        assert res["p2a_sha256"] == p2a_sha, "SHA-256 PC->Android différent!"
        assert len(res["p2a_received_bytes"]) == SUITE1_FILE_SIZE

        ev_pc.wait_for(
            lambda e: e.get("type") == "transfer_completed" and e.get("direction") == "send",
            10.0,
            "PC send completed",
        )

        print(
            f"  [PASS] Android -> PC : {SUITE1_FILE_SIZE // 1024} Ko, "
            f"remote=[{summarize_candidate_types(res['a2p_remote_cands'])}], "
            f"SHA-256={a2p_sha[:16]}..."
        )
        print(
            f"  [PASS] PC -> Android : {SUITE1_FILE_SIZE // 1024} Ko, "
            f"remote=[{summarize_candidate_types(res['p2a_remote_cands'])}], "
            f"SHA-256={p2a_sha[:16]}..."
        )
    finally:
        pc_engine.stop()
        sig.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def test_suite2_js_protocol_node() -> None:
    print("[SUITE 2] Validation web-mobile/p2p_client.js (Node.js)...")
    node = shutil.which("node")
    assert node is not None, "Node.js requis pour valider web-mobile/p2p_client.js"

    script = r"""
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const {
  NetDropP2PClient,
  extractCandidatesFromSdp,
  summarizeCandidateCounts
} = require(path.resolve("web-mobile/p2p_client.js"));

// 1. Extraction a=candidate: depuis SDP aiortc réel
const aiortcSdp = [
  "v=0",
  "m=application 63816 UDP/DTLS/SCTP webrtc-datachannel",
  "a=candidate:e269a88f7616afc9338b51450d61182d 1 udp 2130706431 192.168.1.136 63816 typ host",
  "a=candidate:238c532837cea9c14d67ea23edd69b8b 1 udp 1694498815 160.119.168.99 63816 typ srflx raddr 192.168.1.136 rport 63816",
  "a=end-of-candidates"
].join("\r\n");

const cands = extractCandidatesFromSdp(aiortcSdp);
assert.strictEqual(cands.length, 2, "Doit extraire 2 candidats depuis le SDP aiortc");
assert.ok(cands[0].startsWith("candidate:"), "Candidat doit commencer par candidate:");
assert.strictEqual(summarizeCandidateCounts(["host", "srflx"]), "host,srflx (2)");
assert.notStrictEqual(summarizeCandidateCounts(["host", "srflx"]), "aucun");

// 2. Tampon _earlyIce et support de ice_candidate / ice-candidate / candidate
const client = new NetDropP2PClient({ deviceId: "ND-TEST-JS", deviceName: "TestJS", onEvent: () => {} });
client._handleSignalingMessage({
  type: "ice-candidate",
  transfer_id: "tid_early_1",
  payload: { candidate: "f1 1 udp 2122260223 192.168.1.20 50000 typ host", sdpMid: "0", sdpMLineIndex: 0 }
});
client._handleSignalingMessage({
  type: "candidate",
  transfer_id: "tid_early_1",
  payload: { candidate: "f2 1 udp 2122260223 192.168.1.21 50001 typ host", sdpMid: "0", sdpMLineIndex: 0 }
});
client._handleSignalingMessage({
  type: "ice_candidate",
  transfer_id: "tid_early_1",
  payload: { candidate: "f3 1 udp 1694498815 160.119.168.99 50002 typ srflx", sdpMid: "0", sdpMLineIndex: 0 }
});
const buffered = client._earlyIce.get("tid_early_1") || [];
assert.strictEqual(buffered.length, 3, "Les 3 variantes ICE doivent être tamponnées dans _earlyIce");

// 3. Vérification déduplication des candidats distants sur un tx actif
const txMock = {
  pc: null,
  pendingCandidates: [],
  localCandTypes: [],
  remoteCandTypes: [],
  seenRemoteCands: new Set()
};
client._outgoing.set("tid_tx_1", txMock);
client._handleSignalingMessage({
  type: "ice-candidate",
  transfer_id: "tid_tx_1",
  payload: { candidate: "candidate:f1 1 udp 2122260223 192.168.1.20 50000 typ host", sdpMid: "0", sdpMLineIndex: 0 }
});
client._handleSignalingMessage({
  type: "ice_candidate",
  transfer_id: "tid_tx_1",
  payload: { candidate: "f1 1 udp 2122260223 192.168.1.20 50000 typ host", sdpMid: "0", sdpMLineIndex: 0 }
});
assert.strictEqual(txMock.remoteCandTypes.length, 1, "Un candidat dupliqué ne doit pas être compté deux fois");
assert.strictEqual(txMock.pendingCandidates.length, 2, "Candidats avant remoteDescription doivent être mis en file");

// 4. Vérification libellé compact header Android
const appJs = fs.readFileSync(path.resolve("web-mobile/app.js"), "utf8");
assert.ok(!appJs.includes('sigLabel.textContent = "Serveur connecté"'), "Le badge tronqué Serveur connecté doit être remplacé par Connecté");
assert.ok(appJs.includes('sigLabel.textContent = "Connecté"'), "Le badge header doit afficher Connecté");

console.log("  [PASS] Node.js SDP extraction, _earlyIce, ice-candidate et déduplication OK");
"""
    proc = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    if proc.returncode != 0:
        raise AssertionError(f"Suite 2 Node.js échouée:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    print(proc.stdout.strip())


def test_suite3_chromium_bidi() -> None:
    browser = find_browser()
    if browser is None:
        print("[SUITE 3] IGNOREE (aucun Chrome/Edge trouvé sur cette machine CI)")
        return

    print(f"[SUITE 3] Test E2E Chromium réel ({browser.name}) <-> P2PEngine (512 Ko bidirectionnel)...")
    tmp = Path(tempfile.mkdtemp(prefix="nd_bidi_s3_"))
    recv_dir = tmp / "pc_recv"
    send_dir = tmp / "pc_send"
    sink_dir = tmp / "mobile_sink"
    for d in (recv_dir, send_dir, sink_dir):
        d.mkdir(parents=True, exist_ok=True)

    p2a_bytes = os.urandom(SUITE3_FILE_SIZE)
    p2a_file = send_dir / "pc_to_chrome_512k.bin"
    p2a_file.write_bytes(p2a_bytes)
    p2a_sha = sha256_bytes(p2a_bytes)

    a2p_expected_bytes = bytes(((i * 37 + 13) & 255) for i in range(SUITE3_FILE_SIZE))
    a2p_expected_sha = sha256_bytes(a2p_expected_bytes)

    sig = SignalingThread()
    sig.start()
    ws_url = sig.url

    diag_logs: list[str] = []
    errors: list[str] = []
    chrome_received: list[dict[str, Any]] = []
    sink_files: dict[str, Path] = {}
    sink_handles: dict[str, Any] = {}
    sink_lock = threading.Lock()
    chrome_got_file = threading.Event()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(WEB_DIR), **kwargs)

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/bidi_test.html":
                html = f"""<!doctype html><html><body>
<script>
let _hid = 0;
window.Capacitor = {{
  isNativePlatform: () => true,
  Plugins: {{
    NetDropStorage: {{
      setKeepScreenOn: () => Promise.resolve({{}}),
      openFile: ({{ fileName }}) => {{
        const id = 'h' + (++_hid);
        return fetch('/sink/open', {{ method: 'POST', body: JSON.stringify({{ id, fileName }}) }}).then(r => r.json());
      }},
      appendChunk: ({{ handleId, base64 }}) =>
        fetch('/sink/append', {{ method: 'POST', body: JSON.stringify({{ handleId, base64 }}) }}).then(() => ({{}})),
      closeFile: ({{ handleId, abort }}) =>
        fetch('/sink/close', {{ method: 'POST', body: JSON.stringify({{ handleId, abort }}) }}).then(r => r.json()),
    }}
  }}
}};
</script>
<script src="/sha256.js"></script>
<script src="/p2p_client.js"></script>
<script>
const post = (obj) => fetch('/log', {{ method: 'POST', body: JSON.stringify(obj) }}).catch(() => {{}});
window.onerror = (m) => post({{ kind: 'error', msg: String(m) }});
const client = new NetDropP2PClient({{
  deviceId: 'ND-MOBI-BIDI',
  deviceName: 'ChromeBidi',
  signalingUrl: {json.dumps(ws_url)},
  peers: ['ND-PC00-BIDI3'],
  stunServers: [],
  onEvent: (ev) => {{
    if (ev.type === 'diag_log') {{
      post({{ kind: 'diag', level: ev.level, message: ev.message }});
    }} else if (ev.type === 'file_received') {{
      post({{ kind: 'file_received', name: ev.file_name, size: ev.size, sha256: ev.sha256, saved_path: ev.saved_path }});
    }} else if (ev.type === 'transfer_progress' && ev.status === 'failed') {{
      post({{ kind: 'error', msg: ev.error }});
    }} else if (ev.type === 'signaling_status' && ev.status === 'connected') {{
      const bytes = new Uint8Array({SUITE3_FILE_SIZE});
      for (let i = 0; i < bytes.length; i++) bytes[i] = (i * 37 + 13) & 255;
      const f = new File([bytes], 'chrome_to_pc_512k.bin', {{ type: 'application/octet-stream' }});
      setTimeout(() => client.sendFiles([f], ['ND-PC00-BIDI3'], {{ 'ND-PC00-BIDI3': 'PC' }}), 500);
    }}
  }}
}});
client.start();
</script></body></html>""".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html)
                return
            super().do_GET()

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(n)
            body = json.loads(raw.decode("utf-8")) if raw else {}

            if self.path == "/sink/open":
                hid = str(body["id"])
                fname = Path(str(body["fileName"])).name
                dest = sink_dir / fname
                with sink_lock:
                    sink_files[hid] = dest
                    sink_handles[hid] = dest.open("wb")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"handleId": hid, "savedPath": str(dest), "contentUri": "", "storageTier": "test"}).encode("utf-8"))
                return

            if self.path == "/sink/append":
                hid = str(body["handleId"])
                data = base64.b64decode(body["base64"])
                with sink_lock:
                    fh = sink_handles.get(hid)
                    if fh is not None:
                        fh.write(data)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return

            if self.path == "/sink/close":
                hid = str(body["handleId"])
                abort = bool(body.get("abort"))
                with sink_lock:
                    fh = sink_handles.pop(hid, None)
                    dest = sink_files.get(hid)
                    if fh is not None:
                        fh.flush()
                        fh.close()
                    if abort and dest is not None:
                        dest.unlink(missing_ok=True)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"savedPath": str(dest or ""), "contentUri": "", "storageTier": "test"}).encode("utf-8"))
                return

            if self.path == "/log":
                kind = body.get("kind")
                if kind == "diag":
                    diag_logs.append(f"[{body.get('level')}] {body.get('message')}")
                elif kind == "error":
                    errors.append(str(body.get("msg") or ""))
                elif kind == "file_received":
                    chrome_received.append(body)
                    chrome_got_file.set()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return

            self.send_response(404)
            self.end_headers()

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    http_port = httpd.server_address[1]
    http_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    http_thread.start()

    ev_pc = EventCollector()
    pc_engine = P2PEngine(
        device_id="ND-PC00-BIDI3",
        device_name="PC-Bidi3",
        signaling_url=ws_url,
        receive_dir=str(recv_dir),
        peers=["ND-MOBI-BIDI"],
        stun_servers=[],
        enable_lan=False,
        on_event=ev_pc,
    )
    pc_engine.start()

    user_data = tmp / "chrome_profile"
    chrome_proc = subprocess.Popen(
        [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            f"--user-data-dir={user_data}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=WebRtcHideLocalIpsWithMdns",
            "--enforce-webrtc-ip-permission-check=false",
            "--autoplay-policy=no-user-gesture-required",
            f"http://127.0.0.1:{http_port}/bidi_test.html",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        ev_pc.wait_for(lambda e: e.get("type") == "signaling_status" and e.get("status") == "connected", 15.0, "PC connected")

        # 1. Chrome -> PC (512 Ko)
        try:
            a2p_ev = ev_pc.wait_for(
                lambda e: e.get("type") == "transfer_completed" and e.get("direction") == "receive",
                timeout=60.0,
                desc="Chrome->PC receive completed",
            )
        except TimeoutError:
            raise AssertionError(
                f"Timeout Chrome->PC! errors={errors} diag={diag_logs[-20:]} "
                f"pc_events={[e.get('type') for e in ev_pc.snapshot()[-15:]]}"
            )
        saved_a2p = Path(a2p_ev["saved_path"])
        assert saved_a2p.exists(), f"Fichier Chrome->PC manquant: {saved_a2p}"
        assert sha256_file(saved_a2p) == a2p_expected_sha, "SHA-256 Chrome->PC différent!"

        # 2. PC -> Chrome (512 Ko)
        pc_engine.send_paths([str(p2a_file)], ["ND-MOBI-BIDI"], peer_names={"ND-MOBI-BIDI": "ChromeBidi"})
        assert chrome_got_file.wait(timeout=45.0), f"Timeout PC->Chrome! errors={errors} diag={diag_logs[-10:]}"
        ev_pc.wait_for(
            lambda e: e.get("type") == "transfer_completed" and e.get("direction") == "send",
            timeout=20.0,
            desc="PC->Chrome send completed",
        )

        rec = chrome_received[0]
        saved_p2a = Path(rec["saved_path"])
        assert saved_p2a.exists(), f"Fichier PC->Chrome manquant: {saved_p2a}"
        assert rec["sha256"].lower() == p2a_sha.lower(), "SHA-256 rapporté par Chrome différent!"
        assert sha256_file(saved_p2a) == p2a_sha, "SHA-256 sur disque Chrome différent!"

        # Vérifications strictes sur les logs diagnostics
        assert not errors, f"Erreurs détectées dans Chrome: {errors}"
        joined = "\n".join(diag_logs)
        assert "remote=[aucun]" not in joined, f"remote=[aucun] détecté dans les logs!\n{joined}"
        assert "answer_received" in joined and "remote=[" in joined, f"answer_received sans remote=[]!\n{joined}"
        assert "offer_received" in joined, f"offer_received manquant!\n{joined}"
        assert joined.count("datachannel_open") >= 1, f"datachannel_open manquant!\n{joined}"

        print(f"  [PASS] Chrome -> PC : {SUITE3_FILE_SIZE // 1024} Ko, SHA-256={a2p_expected_sha[:16]}...")
        print(f"  [PASS] PC -> Chrome : {SUITE3_FILE_SIZE // 1024} Ko, SHA-256={p2a_sha[:16]}...")
        for line in diag_logs:
            if any(k in line for k in ("offer_sent", "answer_received", "offer_received", "answer_sent", "datachannel_open")):
                print(f"    {line}")
    finally:
        chrome_proc.terminate()
        try:
            chrome_proc.wait(timeout=5)
        except Exception:
            chrome_proc.kill()
        pc_engine.stop()
        httpd.shutdown()
        httpd.server_close()
        sig.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def test_suite4_lan_streaming_cancel_and_fallback() -> None:
    print("[SUITE 4] LAN streaming 6 Mo, annulation instantanée (<500 ms) & fallback timeout (<6 s)...")
    import socket
    from lan_transfer import LanHttpServer

    node = shutil.which("node")
    assert node is not None, "Node.js requis pour valider web-mobile/lan_client.js"

    # (d) Vérification CSS .btn-cancel et capacitor.config.json
    styles_css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
    assert ".transfer-card .btn-cancel" in styles_css
    assert "white-space: nowrap;" in styles_css
    assert "flex-shrink: 0;" in styles_css
    assert "min-width: max-content;" in styles_css
    cap_cfg = json.loads((ROOT / "capacitor.config.json").read_text(encoding="utf-8"))
    assert cap_cfg.get("android", {}).get("allowMixedContent") is True, "allowMixedContent doit être true pour LAN HTTP"

    tmp = Path(tempfile.mkdtemp(prefix="nd_lan_s4_"))
    recv_dir = tmp / "pc_recv"
    recv_dir.mkdir(parents=True, exist_ok=True)
    lan_events: list[dict[str, Any]] = []

    lan_srv = LanHttpServer(
        device_id="ND-LAN-S4",
        device_name="PC-LAN-S4",
        device_type="pc",
        receive_dir=recv_dir,
        port=0,
        on_event=lan_events.append,
    )
    lan_port = lan_srv.start()

    # Serveur TCP noir/silencieux (accepte la connexion mais ne répond jamais)
    blackhole = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blackhole.bind(("127.0.0.1", 0))
    blackhole.listen(4)
    bh_port = blackhole.getsockname()[1]
    bh_stop = threading.Event()
    bh_conns: list[socket.socket] = []

    def _accept_loop() -> None:
        blackhole.settimeout(0.2)
        while not bh_stop.is_set():
            try:
                conn, _ = blackhole.accept()
                bh_conns.append(conn)
            except socket.timeout:
                continue
            except OSError:
                break

    bh_thread = threading.Thread(target=_accept_loop, daemon=True)
    bh_thread.start()

    try:
        script = f"""
const assert = require("assert");
const crypto = require("crypto");
const path = require("path");
global.StreamingSha256 = require(path.resolve("web-mobile/sha256.js")).StreamingSha256;
const lan = require(path.resolve("web-mobile/lan_client.js"));

async function run() {{
  assert.strictEqual(lan.LAN_CONNECT_TIMEOUT_MS, 5000, "Timeout LAN par défaut doit être 5000 ms");

  // (a) Annulation instantanée pendant 'Connexion...' (< 500 ms)
  const cancelEvents = [];
  let cancelAt = 0;
  let cancelSeenAt = 0;
  const dummyFile = {{
    name: "big_758mb_sim.mp4",
    size: 758 * 1024 * 1024,
    arrayBuffer: () => {{ throw new Error("INTERDIT: arrayBuffer() complet ne doit jamais être appelé!"); }},
    slice: () => {{ throw new Error("slice ne doit pas être lu pendant Connexion..."); }}
  }};
  const hCancel = lan.sendFileLanHttp(
    dummyFile,
    {{ device_id: "ND-BH", device_name: "PC-BH", ip: "127.0.0.1", http_port: {bh_port} }},
    {{ deviceId: "ND-ANDR", deviceName: "Android" }},
    (ev) => {{
      cancelEvents.push(ev.status);
      if (ev.status === "cancelled" && !cancelSeenAt) cancelSeenAt = Date.now();
    }}
  );
  await new Promise((r) => setTimeout(r, 100));
  cancelAt = Date.now();
  hCancel.abort();
  let gotCancelErr = false;
  try {{ await hCancel.promise; }} catch (e) {{ gotCancelErr = Boolean(e && e.cancelled); }}
  assert.strictEqual(gotCancelErr, true, "La promesse doit rejeter avec cancelled=true");
  assert.ok(cancelSeenAt > 0, "status='cancelled' doit être émis");
  assert.ok((cancelSeenAt - cancelAt) < 500, "Annulation trop lente: " + (cancelSeenAt - cancelAt) + " ms");
  assert.ok(!cancelEvents.includes("failed"), "Aucun 'failed' ne doit suivre 'cancelled'");
  console.log("  [PASS] (a) Annulation pendant Connexion... en " + (cancelSeenAt - cancelAt) + " ms");

  // (b) Fallback timeout LAN strict (<= 6 s) sur hôte silencieux
  const t0 = Date.now();
  const toEvents = [];
  const hTo = lan.sendFileLanHttp(
    dummyFile,
    {{ device_id: "ND-BH", device_name: "PC-BH", ip: "127.0.0.1", http_port: {bh_port} }},
    {{ deviceId: "ND-ANDR", deviceName: "Android" }},
    (ev) => toEvents.push(ev.status)
  );
  let toErr = null;
  try {{ await hTo.promise; }} catch (e) {{ toErr = e; }}
  const elapsedMs = Date.now() - t0;
  assert.ok(toErr && !toErr.cancelled, "Le timeout doit déclencher une erreur non annulée (bascule WebRTC)");
  assert.ok(elapsedMs >= 4500 && elapsedMs < 6000, "Timeout LAN hors bornes (attendu ~5s): " + elapsedMs + " ms");
  assert.ok(toEvents.includes("failed"), "status='failed' attendu après timeout");
  console.log("  [PASS] (b) Timeout LAN strict déclenché en " + (elapsedMs / 1000).toFixed(2) + " s (bascule WebRTC prête)");

  // (c) Streaming par chunks (6 Mo) vers vrai LanHttpServer PC + SHA-256 vérifié
  const totalBytes = 6 * 1024 * 1024;
  const buf = Buffer.allocUnsafe(totalBytes);
  for (let i = 0; i < totalBytes; i += 4096) {{
    buf.writeUInt32LE((i * 2654435761) >>> 0, i);
  }}
  const expectedSha = crypto.createHash("sha256").update(buf).digest("hex");
  let sliceCalls = 0;
  const streamFile = {{
    name: "stream_6mb.bin",
    size: totalBytes,
    arrayBuffer: () => {{ throw new Error("INTERDIT: file.arrayBuffer() complet appelé!"); }},
    slice: (start, end) => {{
      sliceCalls += 1;
      const part = buf.subarray(start, end);
      return {{
        arrayBuffer: async () => part.buffer.slice(part.byteOffset, part.byteOffset + part.byteLength)
      }};
    }}
  }};
  const streamEvents = [];
  const hStream = lan.sendFileLanHttp(
    streamFile,
    {{ device_id: "ND-LAN-S4", device_name: "PC-LAN-S4", ip: "127.0.0.1", http_port: {lan_port} }},
    {{ deviceId: "ND-ANDR", deviceName: "Android" }},
    (ev) => {{
      if (ev.type === "transfer_progress") streamEvents.push({{ status: ev.status, bytes: ev.transferred_bytes }});
    }},
    {{ chunkSize: 1024 * 1024 }}
  );
  const res = await hStream.promise;
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.sha256.toLowerCase(), expectedSha.toLowerCase(), "SHA-256 LAN chunked différent!");
  assert.strictEqual(sliceCalls, 6, "Doit lire exactement 6 chunks de 1 Mo, got " + sliceCalls);
  assert.ok(streamEvents.some((e) => e.status === "transferring" && e.bytes > 0 && e.bytes < totalBytes), "Progression intermédiaire manquante");
  console.log("  [PASS] (c) Streaming 6 Mo (" + sliceCalls + " chunks de 1 Mo), SHA-256=" + expectedSha.slice(0, 16) + "...");

  // (c2) Vérification /upload/cancel côté serveur (suppression du .part)
  const cancelTid = "lan_cancel_verify_1";
  const rInit = await fetch("http://127.0.0.1:{lan_port}/upload/init", {{
    method: "POST",
    headers: {{
      "X-NetDrop-Transfer-Id": cancelTid,
      "X-NetDrop-Filename": "abort.bin",
      "X-NetDrop-Total-Bytes": "2048"
    }}
  }});
  assert.strictEqual(rInit.status, 200);
  const rCan = await fetch("http://127.0.0.1:{lan_port}/upload/cancel", {{
    method: "POST",
    headers: {{ "X-NetDrop-Transfer-Id": cancelTid }}
  }});
  assert.strictEqual(rCan.status, 200);
}}

run().catch((err) => {{ console.error(err); process.exit(1); }});
"""
        proc = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"Suite 4 échouée:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        print(proc.stdout.strip())

        partial_left = recv_dir / ".netdrop_partial" / "lan_cancel_verify_1"
        assert not partial_left.exists(), f"Le dossier partiel annulé existe encore : {partial_left}"
        saved_files = [p for p in recv_dir.iterdir() if p.is_file()]
        assert len(saved_files) == 1 and saved_files[0].stat().st_size == 6 * 1024 * 1024
        print("  [PASS] (d) Nettoyage /upload/cancel, CSS .btn-cancel & Capacitor allowMixedContent OK")
    finally:
        bh_stop.set()
        for c in bh_conns:
            try:
                c.close()
            except Exception:
                pass
        try:
            blackhole.close()
        except Exception:
            pass
        bh_thread.join(timeout=2.0)
        lan_srv.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    test_suite1_bidirectional_aiortc()
    test_suite2_js_protocol_node()
    test_suite3_chromium_bidi()
    test_suite4_lan_streaming_cancel_and_fallback()
    print("\nALL BIDIRECTIONAL P2P & LAN TESTS PASSED!")


if __name__ == "__main__":
    main()
