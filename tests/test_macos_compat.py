"""Tests de compatibilité macOS (arm64 / x86_64) pour NetDrop v1.5.0."""

from __future__ import annotations

import io
import json
import os
import plistlib
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app
import p2p_engine


def test_macos_config_path() -> None:
    fake_home = Path(tempfile.mkdtemp(prefix="nd_mac_home_"))
    try:
        with mock.patch("app.sys.platform", "darwin"), \
             mock.patch("app.Path.home", return_value=fake_home):
            cfg_path = app.get_config_path()
            assert cfg_path == fake_home / "Library" / "Application Support" / "NetDrop" / "config.json", cfg_path
        print("[PASS] macOS config path verified")
    finally:
        shutil.rmtree(fake_home, ignore_errors=True)


def test_macos_launch_agent_plist() -> None:
    fake_home = Path(tempfile.mkdtemp(prefix="nd_mac_la_"))
    try:
        with mock.patch("app.sys.platform", "darwin"), \
             mock.patch("app.Path.home", return_value=fake_home):
            plist_path = app.get_macos_launch_agent_path()
            assert plist_path == fake_home / "Library" / "LaunchAgents" / "com.netdrop.app.plist"
            assert app.is_autostart_enabled() is False

            ok, msg = app.set_autostart(True)
            assert ok is True, msg
            assert plist_path.exists()
            assert app.is_autostart_enabled() is True

            with plist_path.open("rb") as fh:
                data = plistlib.load(fh)
            assert data["Label"] == "com.netdrop.app"
            assert data["RunAtLoad"] is True
            assert data["KeepAlive"] is False
            assert "--minimized" in data["ProgramArguments"]

            ok, msg = app.set_autostart(False)
            assert ok is True, msg
            assert not plist_path.exists()
            assert app.is_autostart_enabled() is False
        print("[PASS] macOS LaunchAgent plist creation/deletion verified")
    finally:
        shutil.rmtree(fake_home, ignore_errors=True)


def test_macos_fetch_latest_release_arch_selection() -> None:
    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    payload = json.dumps(
        {
            "tag_name": "v1.6.0",
            "html_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/tag/v1.6.0",
            "body": "Release multiplateforme",
            "assets": [
                {
                    "name": "NetDrop_Setup.exe",
                    "size": 5000,
                    "browser_download_url": "https://example.com/NetDrop_Setup.exe",
                },
                {
                    "name": "NetDrop-macOS-arm64.dmg",
                    "size": 3000,
                    "browser_download_url": "https://example.com/NetDrop-macOS-arm64.dmg",
                },
                {
                    "name": "NetDrop-macOS-x86_64.dmg",
                    "size": 4000,
                    "browser_download_url": "https://example.com/NetDrop-macOS-x86_64.dmg",
                },
            ],
        }
    ).encode("utf-8")

    with mock.patch("app.sys.platform", "darwin"), \
         mock.patch("app.platform.machine", return_value="arm64"), \
         mock.patch("urllib.request.urlopen", return_value=FakeResp(payload)):
        rel = app.fetch_latest_release()
        assert rel["has_setup_asset"] is True
        assert rel["asset_name"] == "NetDrop-macOS-arm64.dmg"
        assert rel["asset_size"] == 3000
        assert rel["platform_asset_type"] == "dmg"

    with mock.patch("app.sys.platform", "darwin"), \
         mock.patch("app.platform.machine", return_value="x86_64"), \
         mock.patch("urllib.request.urlopen", return_value=FakeResp(payload)):
        rel = app.fetch_latest_release()
        assert rel["has_setup_asset"] is True
        assert rel["asset_name"] == "NetDrop-macOS-x86_64.dmg"
        assert rel["asset_size"] == 4000
        assert rel["platform_asset_type"] == "dmg"

    # Vérifier qu'une release sans .dmg correspondant est ignorée sur macOS
    win_only = json.dumps(
        {
            "tag_name": "v1.6.0",
            "html_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/tag/v1.6.0",
            "assets": [
                {
                    "name": "NetDrop_Setup.exe",
                    "size": 5000,
                    "browser_download_url": "https://example.com/NetDrop_Setup.exe",
                }
            ],
        }
    ).encode("utf-8")
    with mock.patch("app.sys.platform", "darwin"), \
         mock.patch("app.platform.machine", return_value="arm64"), \
         mock.patch("urllib.request.urlopen", return_value=FakeResp(win_only)):
        rel = app.fetch_latest_release()
        assert rel["has_setup_asset"] is False
    print("[PASS] macOS arch-specific DMG selection verified")


def test_macos_download_and_open_dmg() -> None:
    fake_home = Path(tempfile.mkdtemp(prefix="nd_mac_dmg_"))
    try:
        dmg_bytes = b"DMG_BINARY_DATA" + os.urandom(32 * 1024)

        class FakeResp(io.BytesIO):
            def __init__(self, data: bytes):
                super().__init__(data)
                self.headers = {"Content-Length": str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with mock.patch("app.sys.platform", "darwin"), \
             mock.patch("app.platform.machine", return_value="arm64"), \
             mock.patch("app.Path.home", return_value=fake_home), \
             mock.patch("urllib.request.urlopen", return_value=FakeResp(dmg_bytes)):
            out = app.download_update_exe(
                "https://example.com/NetDrop-macOS-arm64.dmg",
                "1.6.0",
                expected_size=len(dmg_bytes),
                asset_name="NetDrop-macOS-arm64.dmg",
            )
            assert out.parent == fake_home / "Downloads"
            assert out.name == "NetDrop-macOS-arm64-v1.6.0.dmg"
            assert out.exists() and out.read_bytes() == dmg_bytes

            with mock.patch("app.subprocess.Popen") as popen_mock:
                ok, msg = app.launch_macos_dmg_update(out)
                assert ok is True, msg
                popen_mock.assert_called_once_with(["open", str(out.resolve())], close_fds=True)

        # Erreur de taille -> exception & nettoyage
        with mock.patch("app.sys.platform", "darwin"), \
             mock.patch("app.Path.home", return_value=fake_home), \
             mock.patch("urllib.request.urlopen", return_value=FakeResp(b"short")):
            try:
                app.download_update_exe(
                    "https://example.com/NetDrop-macOS-arm64.dmg",
                    "1.6.1",
                    expected_size=99999,
                    asset_name="NetDrop-macOS-arm64.dmg",
                )
                raise AssertionError("Expected ValueError for size mismatch")
            except ValueError:
                pass
        assert not (fake_home / "Downloads" / "NetDrop-macOS-arm64-v1.6.1.dmg.part").exists()
        assert not (fake_home / "Downloads" / "NetDrop-macOS-arm64-v1.6.1.dmg").exists()
        print("[PASS] macOS DMG download (non-MZ) & open verified")
    finally:
        shutil.rmtree(fake_home, ignore_errors=True)


def test_macos_open_tray_and_notifications() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="nd_mac_ui_"))
    try:
        sample = tmp_dir / "file.txt"
        sample.write_text("ok", encoding="utf-8")
        with mock.patch("app.sys.platform", "darwin"), \
             mock.patch("app.subprocess.Popen") as popen_mock:
            app.open_in_explorer(str(sample))
            popen_mock.assert_called_once_with(["open", str(sample)])

        # _setup_tray doit être ignoré proprement sous macOS (sans thread pystray)
        fake_self = mock.MagicMock()
        fake_self._tray_icon = "sentinel"
        with mock.patch("app.sys.platform", "darwin"), \
             mock.patch("app.threading.Thread") as thread_mock:
            app.NetDropApp._setup_tray(fake_self)
            assert fake_self._tray_icon is None
            thread_mock.assert_not_called()

        # _notify doit utiliser osascript sous macOS
        fake_self._tray_icon = None
        with mock.patch("app.sys.platform", "darwin"), \
             mock.patch("app.subprocess.Popen") as popen_mock:
            app.NetDropApp._notify(fake_self, 'NetDrop "Test"', "Fichier reçu")
            assert popen_mock.called
            cmd = popen_mock.call_args.args[0]
            assert cmd[0] == "osascript" and cmd[1] == "-e"
            assert "display notification" in cmd[2]
        print("[PASS] macOS open_in_explorer, tray skip & osascript notifications verified")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_macos_list_local_drives() -> None:
    fake_vol = mock.MagicMock()
    fake_vol.name = "USB_DATA"
    fake_vol.is_dir.return_value = True
    fake_vol.__str__.return_value = "/Volumes/USB_DATA"

    fake_root_link = mock.MagicMock()
    fake_root_link.name = "Macintosh HD"
    fake_root_link.is_dir.return_value = True
    fake_root_link.__str__.return_value = "/Volumes/Macintosh HD"

    fake_usage = mock.MagicMock(free=1000, total=2000)

    orig_path = p2p_engine.Path

    def fake_path_ctor(arg):
        if arg == "/Volumes":
            m = mock.MagicMock()
            m.exists.return_value = True
            m.is_dir.return_value = True
            m.iterdir.return_value = [fake_root_link, fake_vol]
            return m
        return orig_path(arg)

    def fake_realpath(s):
        return "/" if s == "/Volumes/Macintosh HD" else s

    with mock.patch("p2p_engine.sys.platform", "darwin"), \
         mock.patch("p2p_engine.shutil.disk_usage", return_value=fake_usage), \
         mock.patch("p2p_engine.Path", side_effect=fake_path_ctor), \
         mock.patch("p2p_engine.os.path.realpath", side_effect=fake_realpath):
        drives = p2p_engine.list_local_drives()
        paths = [d["path"] for d in drives]
        assert paths == ["/", "/Volumes/USB_DATA"], paths
        assert drives[0]["name"] == "Macintosh HD (/)"
        assert drives[1]["name"] == "USB_DATA"
    print("[PASS] macOS list_local_drives verified")


if __name__ == "__main__":
    test_macos_config_path()
    test_macos_launch_agent_plist()
    test_macos_fetch_latest_release_arch_selection()
    test_macos_download_and_open_dmg()
    test_macos_open_tray_and_notifications()
    test_macos_list_local_drives()
    print("\nALL MACOS COMPATIBILITY TESTS PASSED!")
