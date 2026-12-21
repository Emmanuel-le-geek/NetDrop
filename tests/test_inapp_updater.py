"""Tests automatisés du système de mise à jour 100% intégré (in-app) de NetDrop."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app


def test_is_dir_writable() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nd_perm_"))
    try:
        assert app.is_dir_writable(tmp) is True
        with mock.patch("pathlib.Path.open", side_effect=PermissionError("Access denied")):
            assert app.is_dir_writable(tmp) is False
        assert app.is_dir_writable(tmp / "does_not_exist") is False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[PASS] is_dir_writable verified")


def test_download_update_exe_completeness_and_cleanup() -> None:
    class FakeResp(io.BytesIO):
        def __init__(self, data: bytes, advertised: int | None = None):
            super().__init__(data)
            self.headers = {"Content-Length": str(advertised if advertised is not None else len(data))}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    valid_bytes = b"MZ" + os.urandom(96 * 1024)
    seen: list[tuple[int, int]] = []
    with mock.patch("urllib.request.urlopen", return_value=FakeResp(valid_bytes)):
        out = app.download_update_exe(
            "https://example.com/NetDrop.exe",
            "2.0.0",
            expected_size=len(valid_bytes),
            progress_cb=lambda d, t: seen.append((d, t)),
        )
        assert out.exists() and out.read_bytes() == valid_bytes
        assert seen and seen[-1] == (len(valid_bytes), len(valid_bytes))
        out.unlink(missing_ok=True)

    # Téléchargement tronqué : doit échouer et supprimer les fichiers temporaires
    short_bytes = b"MZ" + b"x" * 1024
    with mock.patch("urllib.request.urlopen", return_value=FakeResp(short_bytes, advertised=len(short_bytes))):
        try:
            app.download_update_exe("https://example.com/NetDrop.exe", "2.0.1", expected_size=50000)
            raise AssertionError("Expected ValueError for truncated update")
        except ValueError:
            pass
    tmp_dir = Path(tempfile.gettempdir())
    assert not (tmp_dir / "NetDrop_update_2.0.1.exe.part").exists()
    assert not (tmp_dir / "NetDrop_update_2.0.1.exe").exists()
    print("[PASS] download_update_exe completeness & cleanup verified")


def test_real_bat_replacement_with_spaces_and_accents() -> None:
    if sys.platform != "win32":
        return

    base = Path(tempfile.mkdtemp(prefix="nd_bat_"))
    target_dir = base / "NetDrop Test Éléments"
    target_dir.mkdir(parents=True, exist_ok=True)
    target_exe = target_dir / "NetDrop.exe"
    new_exe = base / "NetDrop_update_Édition.exe"
    bat_path = base / "netdrop_updater.bat"

    old_payload = b"MZ_OLD_VERSION"
    new_payload = b"MZ_NEW_VERSION_121_OK"
    target_exe.write_bytes(old_payload)
    new_exe.write_bytes(new_payload)

    try:
        script = app.build_update_bat_script(
            new_exe=new_exe,
            current_exe=target_exe,
            pid=999999,  # PID inexistant -> remplace immédiatement
            relaunch_args=["--minimized"],
            relaunch=False,
        )
        bat_path.write_text(script, encoding="utf-8")
        subprocess.run(["cmd.exe", "/C", str(bat_path)], timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

        # Laisser un court instant à l'auto-suppression finale du .bat
        deadline = time.monotonic() + 3.0
        while bat_path.exists() and time.monotonic() < deadline:
            time.sleep(0.1)

        assert target_exe.read_bytes() == new_payload, f"Expected replaced bytes, got {target_exe.read_bytes()!r}"
        assert not new_exe.exists(), "Temp update exe should have been moved/deleted"
        assert not bat_path.exists(), "Updater .bat should have self-deleted"
        print("[PASS] Real Windows .bat replacement with spaces & accents + self-delete verified")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_launch_windows_self_update_permissions() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nd_launch_"))
    fake_new = tmp / "NetDrop_update_1.2.2.exe"
    fake_cur = tmp / "NetDrop.exe"
    fake_new.write_bytes(b"MZ_NEW")
    fake_cur.write_bytes(b"MZ_OLD")

    try:
        # Cas 1 : dossier accessible en écriture -> Popen détaché sans console
        with mock.patch("app.sys.frozen", True, create=True), \
             mock.patch("app.sys.executable", str(fake_cur)), \
             mock.patch("app.is_dir_writable", return_value=True), \
             mock.patch("app.subprocess.Popen") as popen_mock:
            ok, msg, bat_path = app.launch_windows_self_update(fake_new, ["--minimized"])
            assert ok is True, msg
            assert popen_mock.called
            kwargs = popen_mock.call_args.kwargs
            expected_flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
            assert (kwargs.get("creationflags", 0) & expected_flags) == expected_flags
            assert kwargs.get("close_fds") is True
            assert bat_path.exists()
            bat_path.unlink(missing_ok=True)

        # Cas 2 : dossier protégé (Program Files) -> élévation ShellExecuteW UAC acceptée
        with mock.patch("app.sys.frozen", True, create=True), \
             mock.patch("app.sys.executable", str(fake_cur)), \
             mock.patch("app.is_dir_writable", return_value=False), \
             mock.patch("app.is_windows_admin", return_value=False), \
             mock.patch("app.ctypes.windll.shell32.ShellExecuteW", return_value=42) as se_mock:
            ok, msg, bat_path = app.launch_windows_self_update(fake_new)
            assert ok is True, msg
            assert se_mock.called
            assert se_mock.call_args.args[1] == "runas"
            bat_path.unlink(missing_ok=True)

        # Cas 3 : élévation UAC annulée -> nettoyage du .bat et retour propre
        with mock.patch("app.sys.frozen", True, create=True), \
             mock.patch("app.sys.executable", str(fake_cur)), \
             mock.patch("app.is_dir_writable", return_value=False), \
             mock.patch("app.is_windows_admin", return_value=False), \
             mock.patch("app.ctypes.windll.shell32.ShellExecuteW", return_value=5):
            ok, msg, bat_path = app.launch_windows_self_update(fake_new)
            assert ok is False and "administrateur" in msg.lower()
            assert not bat_path.exists()

        print("[PASS] launch_windows_self_update (writable, UAC allow, UAC cancel) verified")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_inapp_update_dialog_ui() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="nd_dlg_"))
    os.environ["APPDATA"] = str(tmp_dir)
    try:
        ui = app.NetDropApp(start_minimized_cli=True)
        ui.config_data["auto_update"] = False
        release = {
            "tag_name": "v1.3.0",
            "version": "1.3.0",
            "html_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/tag/v1.3.0",
            "download_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/download/v1.3.0/NetDrop.exe",
            "asset_size": 58 * 1024 * 1024,
            "has_exe_asset": True,
            "notes": "- Amélioration vitesse P2P\n- Correctif mineur",
        }
        ui._handle_update_check_result({"manual": True, "ok": True, "release": release})
        assert ui._update_dialog is not None and ui._update_dialog.winfo_exists()
        ui._update_dialog.set_progress(29 * 1024 * 1024, 58 * 1024 * 1024, 50)
        assert "50%" in ui._update_dialog.lbl_status.cget("text")
        assert "Mettre à jour maintenant" in ui.btn_banner_install.cget("text")
        ui._update_dialog._handle_close()
        assert ui._update_dialog is None
        ui.after(600, ui.shutdown)
        ui.mainloop()
        print("[PASS] In-app UpdateDialog modal & live progress verified")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    test_is_dir_writable()
    test_download_update_exe_completeness_and_cleanup()
    test_real_bat_replacement_with_spaces_and_accents()
    test_launch_windows_self_update_permissions()
    test_inapp_update_dialog_ui()
    print("\nALL IN-APP UPDATER TESTS PASSED!")
