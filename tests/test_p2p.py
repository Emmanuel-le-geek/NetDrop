"""Tests end-to-end automatisés pour NetDrop (SignalingServer + P2PEngine WebRTC)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from p2p_engine import PARTIAL_DIR_NAME, P2PEngine
from signaling_server import SignalingServer


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class SignalingThread:
    def __init__(self) -> None:
        self.server = SignalingServer(host="127.0.0.1", port=0)
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.stop_event: asyncio.Event | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.server.bound_port}"

    def start(self) -> None:
        self.thread.start()
        assert self.ready.wait(timeout=5.0), "SignalingServer failed to start"

    def stop(self) -> None:
        if self.stop_event is not None:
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

    def wait_for(self, predicate, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                for ev in self.events:
                    if predicate(ev):
                        return ev
            time.sleep(0.05)
        raise TimeoutError("Timed out waiting for matching event")

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.events)


def run_all_tests() -> None:
    tmp_root = Path(tempfile.mkdtemp(prefix="netdrop_test_"))
    sig = SignalingThread()
    engines: list[P2PEngine] = []

    try:
        sig.start()
        print(f"[INFO] SignalingServer listening on {sig.url}")

        recv1_dir = tmp_root / "recv1"
        recv2_dir = tmp_root / "recv2"
        send_dir = tmp_root / "send"
        for d in (recv1_dir, recv2_dir, send_dir):
            d.mkdir(parents=True, exist_ok=True)

        ev_s = EventCollector()
        ev_r1 = EventCollector()
        ev_r2 = EventCollector()

        sender = P2PEngine(
            device_id="ND-SEND-0001",
            device_name="Sender-PC",
            signaling_url=sig.url,
            receive_dir=str(tmp_root / "send_recv"),
            peers=["ND-RECV-0001", "ND-RECV-0002"],
            stun_servers=[],
            enable_lan=False,
            on_event=ev_s,
        )
        r1 = P2PEngine(
            device_id="ND-RECV-0001",
            device_name="Recv-PC-1",
            signaling_url=sig.url,
            receive_dir=str(recv1_dir),
            peers=["ND-SEND-0001"],
            stun_servers=[],
            enable_lan=False,
            on_event=ev_r1,
        )
        r2 = P2PEngine(
            device_id="ND-RECV-0002",
            device_name="Recv-PC-2",
            signaling_url=sig.url,
            receive_dir=str(recv2_dir),
            peers=["ND-SEND-0001"],
            stun_servers=[],
            enable_lan=False,
            on_event=ev_r2,
        )
        engines = [sender, r1, r2]
        for eng in engines:
            eng.start()

        # Vérifier la présence en ligne
        ev_s.wait_for(lambda e: e.get("type") == "presence" and e.get("peer_id") == "ND-RECV-0001" and e.get("online"))
        ev_s.wait_for(lambda e: e.get("type") == "presence" and e.get("peer_id") == "ND-RECV-0002" and e.get("online"))
        assert sender.is_peer_online("ND-RECV-0001")
        assert sender.is_peer_online("ND-RECV-0002")
        print("[PASS] Presence online notifications verified")

        # ------------------------------------------------------------------
        # Test 1: Transfert simultané 1 vers 2 + SHA-256 + métriques
        # ------------------------------------------------------------------
        big_file = send_dir / "payload_3mb.bin"
        big_file.write_bytes(os.urandom(3 * 1024 * 1024))
        expected_sha = sha256_file(big_file)

        tids = sender.send_paths([str(big_file)], ["ND-RECV-0001", "ND-RECV-0002"])
        assert len(tids) == 2

        done_r1 = ev_r1.wait_for(lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tids[0], timeout=45.0)
        done_r2 = ev_r2.wait_for(lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tids[1], timeout=45.0)
        ev_s.wait_for(lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tids[0], timeout=45.0)
        ev_s.wait_for(lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tids[1], timeout=45.0)

        assert sha256_file(Path(done_r1["saved_path"])) == expected_sha
        assert sha256_file(Path(done_r2["saved_path"])) == expected_sha
        progress_evs = [
            e for e in ev_s.snapshot()
            if e.get("type") == "transfer_progress" and e.get("status") == "transferring"
        ]
        assert len(progress_evs) >= 1, "Expected at least one transferring progress event"
        print("[PASS] Test 1: Simultaneous 1-to-2 file transfer + SHA-256 verified")

        # ------------------------------------------------------------------
        # Test 2: Transfert de dossier imbriqué (avec fichier vide)
        # ------------------------------------------------------------------
        folder = send_dir / "mon_dossier"
        (folder / "sous_dossier").mkdir(parents=True)
        f_a = folder / "a.txt"
        f_b = folder / "sous_dossier" / "b.bin"
        f_empty = folder / "vide.txt"
        f_a.write_text("Bonjour NetDrop P2P!\n" * 50, encoding="utf-8")
        f_b.write_bytes(os.urandom(512 * 1024))
        f_empty.write_bytes(b"")

        tid_folder = sender.send_paths([str(folder)], ["ND-RECV-0001"])[0]
        done_folder = ev_r1.wait_for(
            lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tid_folder,
            timeout=45.0,
        )
        ev_s.wait_for(lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tid_folder, timeout=45.0)
        saved_root = Path(done_folder["saved_path"])
        assert sha256_file(saved_root / "a.txt") == sha256_file(f_a)
        assert sha256_file(saved_root / "sous_dossier" / "b.bin") == sha256_file(f_b)
        assert (saved_root / "vide.txt").exists() and (saved_root / "vide.txt").stat().st_size == 0
        print("[PASS] Test 2: Nested folder transfer (including empty file) + SHA-256 verified")

        # ------------------------------------------------------------------
        # Test 3: Annulation en plein vol + nettoyage .netdrop_partial
        # ------------------------------------------------------------------
        huge_file = send_dir / "cancel_16mb.bin"
        huge_file.write_bytes(os.urandom(16 * 1024 * 1024))
        tid_cancel = sender.send_paths([str(huge_file)], ["ND-RECV-0002"])[0]

        ev_r2.wait_for(
            lambda e: e.get("type") == "transfer_progress"
            and e.get("transfer_id") == tid_cancel
            and e.get("transferred_bytes", 0) > 256 * 1024,
            timeout=30.0,
        )
        sender.cancel_transfer(tid_cancel)
        ev_s.wait_for(
            lambda e: e.get("type") == "transfer_progress"
            and e.get("transfer_id") == tid_cancel
            and e.get("status") == "cancelled",
            timeout=15.0,
        )
        partial_cancel = recv2_dir / PARTIAL_DIR_NAME / tid_cancel
        deadline_rm = time.monotonic() + 5.0
        while partial_cancel.exists() and time.monotonic() < deadline_rm:
            time.sleep(0.1)
        assert not partial_cancel.exists(), f"Partial dir was not cleaned up: {partial_cancel}"
        print("[PASS] Test 3: Cancellation + partial directory cleanup verified")

        # ------------------------------------------------------------------
        # Test 4: Coupure réseau simulée et reprise automatique
        # ------------------------------------------------------------------
        resume_file = send_dir / "resume_8mb.bin"
        resume_file.write_bytes(os.urandom(8 * 1024 * 1024))
        expected_resume_sha = sha256_file(resume_file)

        tid_resume = sender.send_paths([str(resume_file)], ["ND-RECV-0001"])[0]
        ev_r1.wait_for(
            lambda e: e.get("type") == "transfer_progress"
            and e.get("transfer_id") == tid_resume
            and e.get("transferred_bytes", 0) >= 512 * 1024,
            timeout=30.0,
        )

        # Forcer la fermeture de la RTCPeerConnection active côté expéditeur sans bloquer
        assert sender._loop is not None
        tx = sender._outgoing.get(tid_resume)
        if tx is not None and tx.pc is not None:
            pc_to_close = tx.pc
            sender._loop.call_soon_threadsafe(lambda: asyncio.create_task(pc_to_close.close()))
            print("[INFO] Simulated mid-transfer network drop")

        # Vérifier la détection de reconnexion puis la réussite complète avec le même transfer_id
        ev_s.wait_for(
            lambda e: e.get("type") == "transfer_progress"
            and e.get("transfer_id") == tid_resume
            and e.get("status") == "reconnecting",
            timeout=15.0,
        )
        done_resume = ev_r1.wait_for(
            lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tid_resume,
            timeout=60.0,
        )
        ev_s.wait_for(
            lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tid_resume,
            timeout=60.0,
        )
        assert sha256_file(Path(done_resume["saved_path"])) == expected_resume_sha
        print("[PASS] Test 4: Forced drop -> automatic reconnect & resume -> SHA-256 verified")

        print("\nALL P2P TESTS PASSED!")
    finally:
        for eng in engines:
            try:
                eng.stop()
            except Exception:
                pass
        sig.stop()
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    run_all_tests()
