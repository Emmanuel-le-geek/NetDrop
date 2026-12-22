"""Tests automatisés complets pour l'Explorateur de fichiers distant 100% P2P (NetDrop v1.4.0)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app
from p2p_engine import P2PEngine, resolve_shared_path, validate_single_name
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
        assert self.ready.wait(timeout=5.0)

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
        self.events: list[dict] = []

    def __call__(self, ev: dict) -> None:
        with self.lock:
            self.events.append(ev)

    def wait_for(self, pred, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                for ev in self.events:
                    if pred(ev):
                        return ev
            time.sleep(0.05)
        raise TimeoutError("Timed out waiting for event")

    def snapshot(self) -> list[dict]:
        with self.lock:
            return list(self.events)


def test_path_sandbox_security() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nd_sb_"))
    try:
        share = tmp / "Share"
        share_evil = tmp / "Share2"
        secret = tmp / "secret.txt"
        share.mkdir()
        share_evil.mkdir()
        secret.write_text("top secret", encoding="utf-8")
        roots = [{"name": "Partage", "path": str(share)}]

        # Chemin valide
        p, r = resolve_shared_path(str(share / "sub"), roots)
        assert r == share.resolve()

        # Traversée '..' interdite
        for bad in (
            str(share / ".." / "secret.txt"),
            str(share_evil / "hack.txt"),
            str(secret),
            "",
            str(share / "bad\x00name"),
        ):
            try:
                resolve_shared_path(bad, roots)
                raise AssertionError(f"Should have denied {bad!r}")
            except PermissionError:
                pass

        # Noms invalides
        assert validate_single_name("Reportage_2026") == "Reportage_2026"
        for bad_name in ("", ".", "..", "a/b", "a\\b", "c:d", "bad*name", "end.", "end "):
            try:
                validate_single_name(bad_name)
                raise AssertionError(f"Should have rejected name {bad_name!r}")
            except ValueError:
                pass
        print("[PASS] Path sandbox & filename validation verified")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_remote_explorer_e2e() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nd_exp_e2e_"))
    sig = SignalingThread()
    engines: list[P2PEngine] = []
    try:
        sig.start()
        host_recv = tmp / "host_recv"
        host_share = tmp / "host_share"
        cli_recv = tmp / "cli_recv"
        cli_send = tmp / "cli_send"
        for d in (host_recv, host_share, cli_recv, cli_send):
            d.mkdir(parents=True, exist_ok=True)

        # Préparer contenu initial dans host_share
        (host_share / "Z_Dossier").mkdir()
        (host_share / "A_Dossier").mkdir()
        (host_share / "readme.txt").write_text("Salut explorateur!", encoding="utf-8")
        upload_src = cli_send / "clip_test.bin"
        upload_src.write_bytes(os.urandom(256 * 1024))
        upload_sha = sha256_file(upload_src)

        ev_h, ev_c = EventCollector(), EventCollector()
        host = P2PEngine(
            device_id="ND-HOST",
            device_name="Host-PC",
            signaling_url=sig.url,
            receive_dir=str(host_recv),
            peers=["ND-CLI"],
            stun_servers=[],
            remote_access_enabled=False,
            remote_allow_delete=False,
            shared_roots=[{"name": "Mes Fichiers", "path": str(host_share)}],
            remote_allowed_peers=[],
            on_event=ev_h,
        )
        cli = P2PEngine(
            device_id="ND-CLI",
            device_name="Client-PC",
            signaling_url=sig.url,
            receive_dir=str(cli_recv),
            peers=["ND-HOST"],
            stun_servers=[],
            on_event=ev_c,
        )
        engines = [host, cli]
        host.start()
        cli.start()

        ev_c.wait_for(lambda e: (
            (e.get("type") == "presence" and e.get("peer_id") == "ND-HOST" and e.get("online"))
            or (e.get("type") == "presence_snapshot" and e.get("statuses", {}).get("ND-HOST", {}).get("online"))
        ))

        # 1. Refusé quand remote_access_enabled=False
        res = cli.fs_request("ND-HOST", "fs_list_roots")
        assert res["ok"] is False and "désactivé" in res["error"].lower(), res

        # 2. Refusé quand ND-CLI n'est pas dans remote_allowed_peers
        host.update_config(remote_access_enabled=True, remote_allowed_peers=[])
        res = cli.fs_request("ND-HOST", "fs_list_roots")
        assert res["ok"] is False and "autorisé" in res["error"].lower(), res

        # 3. Autoriser ND-CLI et tester toutes les opérations
        host.update_config(remote_allowed_peers=["ND-CLI"])
        res_roots = cli.fs_request("ND-HOST", "fs_list_roots")
        assert res_roots["ok"] is True and len(res_roots["roots"]) == 1, res_roots
        assert res_roots["allow_delete"] is False

        root_path = res_roots["roots"][0]["path"]
        res_dir = cli.fs_request("ND-HOST", "fs_list_dir", {"path": root_path})
        assert res_dir["ok"] is True and res_dir["parent"] is None
        names = [e["name"] for e in res_dir["entries"]]
        assert names == ["A_Dossier", "Z_Dossier", "readme.txt"], names  # Dossiers d'abord

        # Tentative de sortie hors racine bloquée en P2P
        res_trav = cli.fs_request("ND-HOST", "fs_list_dir", {"path": str(host_share / "..")})
        assert res_trav["ok"] is False, res_trav

        # mkdir
        res_mk = cli.fs_request("ND-HOST", "fs_mkdir", {"path": root_path, "name": "Reportages"})
        assert res_mk["ok"] is True, res_mk
        rep_dir = Path(res_mk["created_path"])
        assert rep_dir.exists() and rep_dir.is_dir()

        # fs_upload_here (target_dir = Reportages)
        tids = cli.send_paths([str(upload_src)], ["ND-HOST"], target_dir=str(rep_dir))
        done_up = ev_h.wait_for(lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tids[0], timeout=30.0)
        saved_up = Path(done_up["saved_path"])
        assert saved_up.parent.resolve() == rep_dir.resolve(), saved_up
        assert sha256_file(saved_up) == upload_sha

        # fs_rename
        res_ren = cli.fs_request("ND-HOST", "fs_rename", {"path": str(saved_up), "new_name": "rush_final.bin"})
        assert res_ren["ok"] is True, res_ren
        renamed_path = Path(res_ren["new_path"])
        assert renamed_path.exists() and renamed_path.name == "rush_final.bin"

        # fs_download
        res_dl = cli.fs_request("ND-HOST", "fs_download", {"path": str(renamed_path)})
        assert res_dl["ok"] is True and res_dl["transfer_ids"], res_dl
        dl_tid = res_dl["transfer_ids"][0]
        done_dl = ev_c.wait_for(lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == dl_tid, timeout=30.0)
        assert sha256_file(Path(done_dl["saved_path"])) == upload_sha

        # fs_delete bloqué tant que remote_allow_delete=False
        res_del_no = cli.fs_request("ND-HOST", "fs_delete", {"path": str(renamed_path)})
        assert res_del_no["ok"] is False and "désactivée" in res_del_no["error"].lower(), res_del_no
        assert renamed_path.exists()

        # fs_delete autorisé quand remote_allow_delete=True
        host.update_config(remote_allow_delete=True)
        res_del_ok = cli.fs_request("ND-HOST", "fs_delete", {"path": str(renamed_path)})
        assert res_del_ok["ok"] is True, res_del_ok
        assert not renamed_path.exists()

        # Vérifier la présence des événements d'activité côté hôte
        acts = {e.get("action") for e in ev_h.snapshot() if e.get("type") == "remote_fs_activity"}
        assert {"fs_list_roots", "fs_list_dir", "fs_mkdir", "fs_upload_here", "fs_rename", "fs_download", "fs_delete"}.issubset(acts), acts
        print("[PASS] End-to-end WebRTC P2P Explorer (all RPCs + security + activity) verified")
    finally:
        for eng in engines:
            eng.stop()
        sig.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def test_explorer_ui_defaults() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nd_exp_ui_"))
    os.environ["APPDATA"] = str(tmp)
    try:
        cfg = app.load_config()
        assert cfg["remote_access_enabled"] is False
        assert cfg["remote_allow_delete"] is False
        assert cfg["remote_notify_access"] is True
        assert isinstance(cfg["shared_roots"], list) and len(cfg["shared_roots"]) >= 1

        cfg["peers"] = [{"id": "ND-EDDY-01", "name": "Eddy Bureau"}]
        app.save_config(cfg)

        ui = app.NetDropApp(start_minimized_cli=True)
        assert ui.var_remote_access.get() is False
        assert ui.var_remote_delete.get() is False
        assert ui._peer_allow_vars["ND-EDDY-01"].get() is False
        assert ui.tab_explorer is not None

        # Simuler réponse fs_list_dir et vérifier le fil d'Ariane + bouton Supprimer
        ui._explorer_peer_id = "ND-EDDY-01"
        ui._handle_fs_rpc_result({
            "action": "fs_list_dir",
            "res": {
                "ok": True,
                "path": r"D:\Reportages",
                "parent": r"D:\\",
                "allow_delete": False,
                "entries": [{"name": "video.mp4", "path": r"D:\Reportages\video.mp4", "is_dir": False, "size": 1024, "mtime": time.time()}],
            },
        })
        assert "Eddy Bureau" in ui.lbl_explorer_path.cget("text")
        assert "Reportages" in ui.lbl_explorer_path.cget("text")
        assert ui.btn_exp_delete.winfo_manager() == ""

        ui.after(600, ui.shutdown)
        ui.mainloop()
        print("[PASS] Explorateur UI tab & secure defaults verified")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_path_sandbox_security()
    test_remote_explorer_e2e()
    test_explorer_ui_defaults()
    print("\nALL REMOTE EXPLORER TESTS PASSED!")
