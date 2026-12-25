"""Tests automatisés de la mise à jour silencieuse Inno Setup (NetDrop_Setup.exe)."""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app


def test_fetch_latest_release_selects_setup_only() -> None:
    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    # Cas 1 : Release contenant à la fois NetDrop.exe et NetDrop_Setup.exe -> doit prendre NetDrop_Setup.exe
    payload_both = json.dumps(
        {
            "tag_name": "v1.3.0",
            "html_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/tag/v1.3.0",
            "body": "Notes v1.3.0",
            "assets": [
                {
                    "name": "NetDrop.exe",
                    "size": 1000,
                    "browser_download_url": "https://example.com/NetDrop.exe",
                },
                {
                    "name": "NetDrop_Setup.exe",
                    "size": 2000,
                    "browser_download_url": "https://example.com/NetDrop_Setup.exe",
                },
            ],
        }
    ).encode("utf-8")
    with mock.patch("urllib.request.urlopen", return_value=FakeResp(payload_both)):
        rel = app.fetch_latest_release()
        assert rel["has_setup_asset"] is True
        assert rel["asset_name"] == "NetDrop_Setup.exe"
        assert rel["asset_size"] == 2000
        assert rel["download_url"] == "https://example.com/NetDrop_Setup.exe"

    # Cas 2 : Ancienne release ne contenant que NetDrop.exe portable -> ignorée !
    payload_portable_only = json.dumps(
        {
            "tag_name": "v1.2.1",
            "html_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/tag/v1.2.1",
            "assets": [
                {
                    "name": "NetDrop.exe",
                    "size": 1000,
                    "browser_download_url": "https://example.com/NetDrop.exe",
                }
            ],
        }
    ).encode("utf-8")
    with mock.patch("urllib.request.urlopen", return_value=FakeResp(payload_portable_only)):
        rel = app.fetch_latest_release()
        assert rel["has_setup_asset"] is False
        assert rel["has_exe_asset"] is False
    print("[PASS] fetch_latest_release strictly selects NetDrop_Setup.exe")


def test_version_comparison_anti_loop() -> None:
    assert app.APP_VERSION == "1.10.1"
    assert app.is_newer_version("v1.10.2", "1.10.1") is True
    assert app.is_newer_version("v2.0.0", "1.10.1") is True
    assert app.is_newer_version("v1.10.1", "1.10.1") is False
    assert app.is_newer_version("1.10.1", "1.10.1") is False
    assert app.is_newer_version("v1.10.0", "1.10.1") is False
    assert app.parse_version("v1.2.1") == (1, 2, 1)
    assert app.parse_version("v1.3.0") > app.parse_version("v1.2.1")
    print("[PASS] Numeric tuple version comparison (anti-loop) verified")


def test_download_setup_exact_size_and_cleanup() -> None:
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
            "https://example.com/NetDrop_Setup.exe",
            "1.4.0",
            expected_size=len(valid_bytes),
            progress_cb=lambda d, t: seen.append((d, t)),
        )
        assert out.name == "NetDrop_Setup_1.4.0.exe"
        assert out.exists() and out.read_bytes() == valid_bytes
        assert seen and seen[-1] == (len(valid_bytes), len(valid_bytes))
        out.unlink(missing_ok=True)

    # Taille différente de celle annoncée par GitHub -> doit échouer et nettoyer
    wrong_bytes = b"MZ" + b"x" * 1024
    with mock.patch("urllib.request.urlopen", return_value=FakeResp(wrong_bytes, advertised=len(wrong_bytes))):
        try:
            app.download_update_exe("https://example.com/NetDrop_Setup.exe", "1.4.1", expected_size=50000)
            raise AssertionError("Expected ValueError for size mismatch")
        except ValueError:
            pass
    tmp_dir = Path(tempfile.gettempdir())
    assert not (tmp_dir / "NetDrop_Setup_1.4.1.exe.part").exists()
    assert not (tmp_dir / "NetDrop_Setup_1.4.1.exe").exists()
    print("[PASS] download_update_exe exact size check & cleanup verified")


def test_launch_windows_setup_update() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nd_setup_launch_"))
    fake_setup = tmp / "NetDrop_Setup_1.4.0.exe"
    fake_setup.write_bytes(b"MZ_SETUP")
    try:
        with mock.patch("app.sys.frozen", True, create=True), \
             mock.patch("app.subprocess.Popen") as popen_mock:
            ok, msg = app.launch_windows_setup_update(fake_setup, start_minimized=True)
            assert ok is True, msg
            args = popen_mock.call_args.args[0]
            assert args[0] == str(fake_setup.resolve())
            assert "/VERYSILENT" in args
            assert "/SUPPRESSMSGBOXES" in args
            assert "/NORESTART" in args
            assert "/CLOSEAPPLICATIONS" in args
            assert "/AUTOSTART" in args
            assert "/MINIMIZED" in args
            assert popen_mock.call_args.kwargs.get("close_fds") is True

        # Mode dev non compilé -> refus propre sans exécuter
        with mock.patch("app.sys.frozen", False, create=True):
            ok, msg = app.launch_windows_setup_update(fake_setup)
            assert ok is False
        print("[PASS] launch_windows_setup_update silent flags verified")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_inapp_update_dialog_and_exit() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="nd_dlg_130_"))
    os.environ["APPDATA"] = str(tmp_dir)
    try:
        ui = app.NetDropApp(start_minimized_cli=True)
        ui.config_data["auto_update"] = False
        release = {
            "tag_name": "v2.0.0",
            "version": "2.0.0",
            "html_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/tag/v2.0.0",
            "download_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/download/v2.0.0/NetDrop_Setup.exe",
            "asset_name": "NetDrop_Setup.exe",
            "asset_size": 58 * 1024 * 1024,
            "has_setup_asset": True,
            "has_exe_asset": True,
            "notes": "- Installation silencieuse Inno Setup",
        }
        ui._handle_update_check_result({"manual": True, "ok": True, "release": release})
        assert ui._update_dialog is not None and ui._update_dialog.winfo_exists()
        ui._update_dialog.set_progress(29 * 1024 * 1024, 58 * 1024 * 1024, 50)
        assert "50%" in ui._update_dialog.lbl_status.cget("text")

        # Vérifier que _apply_downloaded_update appelle os._exit(0) en mode frozen
        fake_setup = tmp_dir / "NetDrop_Setup_1.4.0.exe"
        fake_setup.write_bytes(b"MZ_FAKE")
        with mock.patch("app.sys.frozen", True, create=True), \
             mock.patch("app.launch_windows_setup_update", return_value=(True, "Installation de la mise à jour...")) as l_mock, \
             mock.patch("app.os._exit") as exit_mock:
            ui._apply_downloaded_update(fake_setup)
            assert l_mock.called
            exit_mock.assert_called_once_with(0)
            assert "Installation de la mise à jour" in ui.lbl_update_status.cget("text")

        ui._update_dialog._handle_close()
        ui.destroy()
        print("[PASS] In-app UpdateDialog & clean os._exit(0) handoff verified")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    test_fetch_latest_release_selects_setup_only()
    test_version_comparison_anti_loop()
    test_download_setup_exact_size_and_cleanup()
    test_launch_windows_setup_update()
    test_inapp_update_dialog_and_exit()
    print("\nALL INNO SETUP UPDATER TESTS PASSED!")
