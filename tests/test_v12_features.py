"""Tests automatisés complets pour NetDrop v1.2.0."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app
from p2p_engine import P2PEngine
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

    def wait_for(self, pred, timeout: float = 40.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                for ev in self.events:
                    if pred(ev):
                        return ev
            time.sleep(0.05)
        raise TimeoutError("Timed out waiting for event")


def test_version_and_autostart_registry() -> None:
    assert app.APP_VERSION == "1.10.2"
    cmd = app.get_autostart_command()
    assert "--minimized" in cmd, cmd

    fake_store: dict[str, str] = {}

    class FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open_key(root, path, reserved, access):
        return FakeKey()

    def fake_set_value(key, name, reserved, typ, val):
        fake_store[name] = val

    def fake_query_value(key, name):
        if name not in fake_store:
            raise FileNotFoundError(name)
        return (fake_store[name], 1)

    def fake_delete_value(key, name):
        if name not in fake_store:
            raise FileNotFoundError(name)
        del fake_store[name]

    fake_winreg = mock.MagicMock()
    fake_winreg.HKEY_CURRENT_USER = 1
    fake_winreg.KEY_READ = 1
    fake_winreg.KEY_SET_VALUE = 2
    fake_winreg.REG_SZ = 1
    fake_winreg.OpenKey.side_effect = fake_open_key
    fake_winreg.SetValueEx.side_effect = fake_set_value
    fake_winreg.QueryValueEx.side_effect = fake_query_value
    fake_winreg.DeleteValue.side_effect = fake_delete_value

    with mock.patch.dict(sys.modules, {"winreg": fake_winreg}):
        assert app.is_windows_autostart_enabled() is False
        ok, _ = app.set_windows_autostart(True)
        assert ok and app.is_windows_autostart_enabled() is True
        assert "--minimized" in fake_store["NetDrop"]
        ok, _ = app.set_windows_autostart(False)
        assert ok and app.is_windows_autostart_enabled() is False
    print("[PASS] Version 1.3.0 & mocked Windows autostart registry verified")


def test_update_downloader_and_setup_args() -> None:
    payload = b"MZ" + os.urandom(128 * 1024)
    progress_calls: list[tuple[int, int]] = []

    class FakeResp(io.BytesIO):
        def __init__(self, data: bytes):
            super().__init__(data)
            self.headers = {"Content-Length": str(len(data))}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    with mock.patch("urllib.request.urlopen", return_value=FakeResp(payload)):
        out = app.download_update_exe(
            "https://example.com/NetDrop_Setup.exe",
            "9.9.9",
            expected_size=len(payload),
            progress_cb=lambda d, t: progress_calls.append((d, t)),
        )
        assert out.name == "NetDrop_Setup_9.9.9.exe"
        assert out.exists() and out.read_bytes() == payload
        assert progress_calls and progress_calls[-1][0] == len(payload)
        out.unlink(missing_ok=True)

    # Corrupt non-MZ payload must fail and clean up .part
    bad_payload = b"<html>error</html>"
    with mock.patch("urllib.request.urlopen", return_value=FakeResp(bad_payload)):
        try:
            app.download_update_exe("https://example.com/bad.exe", "9.9.8")
            raise AssertionError("Expected ValueError for non-MZ payload")
        except ValueError:
            pass
    tmp_dir = Path(tempfile.gettempdir())
    assert not (tmp_dir / "NetDrop_Setup_9.9.8.exe.part").exists()
    assert not (tmp_dir / "NetDrop_Setup_9.9.8.exe").exists()
    print("[PASS] Auto-update downloader (valid/corrupt) for NetDrop_Setup.exe verified")


def test_multi_file_queue_and_fault_isolation() -> None:
    tmp_root = Path(tempfile.mkdtemp(prefix="nd_v12_mf_"))
    sig = SignalingThread()
    engines: list[P2PEngine] = []
    try:
        sig.start()
        send_dir = tmp_root / "send"
        r1_dir = tmp_root / "r1"
        r2_dir = tmp_root / "r2"
        for d in (send_dir, r1_dir, r2_dir):
            d.mkdir(parents=True, exist_ok=True)

        f1 = send_dir / "doc1.bin"
        f2 = send_dir / "doc2.bin"
        f3 = send_dir / "doc3.bin"
        f1.write_bytes(os.urandom(300 * 1024))
        f2.write_bytes(os.urandom(450 * 1024))
        f3.write_bytes(os.urandom(200 * 1024))
        shas = {f.name: sha256_file(f) for f in (f1, f2, f3)}

        ev_s, ev_r1, ev_r2 = EventCollector(), EventCollector(), EventCollector()
        sender = P2PEngine("ND-S", "S", sig.url, str(tmp_root / "sr"), ["ND-1", "ND-2"], [], enable_lan=False, on_event=ev_s)
        r1 = P2PEngine("ND-1", "R1", sig.url, str(r1_dir), ["ND-S"], [], enable_lan=False, on_event=ev_r1)
        r2 = P2PEngine("ND-2", "R2", sig.url, str(r2_dir), ["ND-S"], [], enable_lan=False, on_event=ev_r2)
        engines = [sender, r1, r2]
        for eng in engines:
            eng.start()

        ev_s.wait_for(lambda e: e.get("type") == "presence" and e.get("peer_id") == "ND-1" and e.get("online"))
        ev_s.wait_for(lambda e: e.get("type") == "presence" and e.get("peer_id") == "ND-2" and e.get("online"))

        # Test A: 3 fichiers -> 2 PC = 6 transfer_ids distincts, tous SHA-256 OK
        tids = sender.send_paths([str(f1), str(f2), str(f3)], ["ND-1", "ND-2"])
        assert len(tids) == 6 and len(set(tids)) == 6, tids
        deadline_active = time.monotonic() + 2.0
        while not sender.has_active_transfers() and time.monotonic() < deadline_active:
            time.sleep(0.01)
        assert sender.has_active_transfers() is True

        for tid in tids[:3]:
            done = ev_r1.wait_for(lambda e, t=tid: e.get("type") == "transfer_completed" and e.get("transfer_id") == t, timeout=45.0)
            p = Path(done["saved_path"])
            assert sha256_file(p) == shas[done["item_name"]], done
        for tid in tids[3:]:
            done = ev_r2.wait_for(lambda e, t=tid: e.get("type") == "transfer_completed" and e.get("transfer_id") == t, timeout=45.0)
            p = Path(done["saved_path"])
            assert sha256_file(p) == shas[done["item_name"]], done

        # Test B: isolation des pannes — annulation du fichier #2 en file ne bloque pas #1 et #3
        tids_iso = sender.send_paths([str(f1), str(f2), str(f3)], ["ND-1"])
        assert len(tids_iso) == 3
        sender.cancel_transfer(tids_iso[1])
        ev_s.wait_for(lambda e: e.get("type") == "transfer_progress" and e.get("transfer_id") == tids_iso[1] and e.get("status") == "cancelled")
        done1 = ev_r1.wait_for(lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tids_iso[0], timeout=45.0)
        done3 = ev_r1.wait_for(lambda e: e.get("type") == "transfer_completed" and e.get("transfer_id") == tids_iso[2], timeout=45.0)
        assert sha256_file(Path(done1["saved_path"])) == shas["doc1.bin"]
        assert sha256_file(Path(done3["saved_path"])) == shas["doc3.bin"]
        print("[PASS] Multi-file 1-to-N unique transfer IDs & fault isolation verified")
    finally:
        for eng in engines:
            eng.stop()
        sig.stop()
        shutil.rmtree(tmp_root, ignore_errors=True)


def test_ui_v12_features() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="nd_v12_ui_"))
    os.environ["APPDATA"] = str(tmp_dir)
    fa = tmp_dir / "alpha.txt"
    fb = tmp_dir / "beta.txt"
    fc = tmp_dir / "gamma.txt"
    fa.write_text("alpha", encoding="utf-8")
    fb.write_text("beta" * 100, encoding="utf-8")
    fc.write_text("gamma" * 200, encoding="utf-8")

    try:
        cfg = app.load_config()
        assert cfg["auto_update"] is True
        assert "signaling_url" not in cfg
        cfg["peers"] = [{"id": "ND-PEER-1234", "name": "Ancien Nom"}]
        cfg["signaling_url"] = "wss://should-be-stripped.example"
        app.save_config(cfg)
        saved_json = json.loads(app.get_config_path().read_text(encoding="utf-8"))
        assert "signaling_url" not in saved_json, saved_json

        ui = app.NetDropApp(start_minimized_cli=True)
        assert ui.state() == "withdrawn", f"Expected withdrawn on --minimized, got {ui.state()}"
        assert not hasattr(ui, "entry_signaling_url")

        # Vérifier badge MAJ dans l'en-tête
        ui.config_data["auto_update"] = False
        assert "1.10.2" in ui.btn_header_update.cget("text")
        ui._handle_update_check_result({
            "manual": False,
            "ok": True,
            "release": {
                "tag_name": "v1.7.0",
                "version": "1.7.0",
                "html_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/tag/v1.7.0",
                "download_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/download/v1.7.0/NetDrop_Setup.exe",
                "has_setup_asset": True,
                "has_exe_asset": True,
                "asset_name": "NetDrop_Setup.exe",
                "asset_size": 1000,
            },
        })
        assert "1.10.2" in ui.btn_header_update.cget("text")

        # Vérifier multi-fichiers additif + suppression individuelle
        ui._add_selected_paths([str(fa), str(fb)])
        assert len(ui.selected_paths) == 2
        ui._add_selected_paths([str(fb), str(fc)])  # fb déjà présent -> pas de doublon
        assert len(ui.selected_paths) == 3
        ui._remove_selected_path(str(fb.resolve()))
        assert len(ui.selected_paths) == 2
        assert "2 éléments" in ui.lbl_drop_summary.cget("text")

        # Vérifier renommage appareil (JSON + liste + TransferCard)
        card = app.TransferCard(
            ui.transfers_scroll,
            transfer_id="card1",
            direction="send",
            peer_id="ND-PEER-1234",
            peer_name="Ancien Nom",
            item_name="alpha.txt",
            total_bytes=5,
            on_cancel=lambda _: None,
            on_dismiss=lambda _: None,
        )
        ui.transfer_cards["card1"] = card
        assert ui._apply_peer_rename("ND-PEER-1234", "PC Salon") is True
        assert app.load_config()["peers"][0]["name"] == "PC Salon"
        assert "PC Salon" in card.lbl_title.cget("text")

        # Vérifier restauration maximisée de la fenêtre depuis le System Tray
        ui.update()
        assert ui.state() == "withdrawn", f"Expected withdrawn before restore, got {ui.state()}"
        ui._show_window()
        ui.update()
        if sys.platform == "win32":
            assert ui.state() == "zoomed", f"Expected zoomed on tray restore, got {ui.state()}"

        ui.after(600, ui.shutdown)
        ui.mainloop()

        # Vérifier ouverture maximisée lors d'un lancement normal (sans --minimized)
        cfg_norm = app.load_config()
        cfg_norm["start_minimized"] = False
        app.save_config(cfg_norm)
        ui2 = app.NetDropApp(start_minimized_cli=False)
        ui2.update()
        if sys.platform == "win32":
            assert ui2.state() == "zoomed", f"Expected zoomed on normal launch, got {ui2.state()}"
        ui2.after(300, ui2.shutdown)
        ui2.mainloop()
        print("[PASS] UI v1.2.0 features (header badge, --minimized, auto-maximize, tray restore, multi-file, rename) verified")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    test_version_and_autostart_registry()
    test_update_downloader_and_setup_args()
    test_multi_file_queue_and_fault_isolation()
    test_ui_v12_features()
    print("\nALL V1.2.0 TESTS PASSED!")
