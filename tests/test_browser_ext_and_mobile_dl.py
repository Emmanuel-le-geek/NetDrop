"""Tests pour le pont HTTP extension navigateur (127.0.0.1:47895),
l'extension Manifest V3, le protocole P2P dl_video et l'onglet Télécharger Android.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import video_downloader as vd
from p2p_engine import P2PEngine


def test_browser_bridge_server() -> None:
    events: list[dict] = []
    # Refuser toute écoute non-loopback
    try:
        vd.BrowserBridgeServer(app_version="1.8.0", on_enqueue=events.append, host="0.0.0.0")
        raise AssertionError("Le pont HTTP ne doit pas accepter 0.0.0.0")
    except ValueError:
        pass

    bridge = vd.BrowserBridgeServer(app_version="1.10.0", on_enqueue=events.append, host="127.0.0.1", port=0)
    assert bridge.start() is True
    try:
        base = f"http://127.0.0.1:{bridge.bound_port}"

        # GET /status
        with urllib.request.urlopen(f"{base}/status", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"
            data = json.loads(resp.read().decode("utf-8"))
            assert data == {"ok": True, "app": "netdrop", "version": "1.10.0"}

        # OPTIONS preflight CORS
        req_opt = urllib.request.Request(f"{base}/enqueue", method="OPTIONS")
        with urllib.request.urlopen(req_opt, timeout=5) as resp:
            assert resp.status == 204
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"
            assert resp.headers.get("Access-Control-Allow-Private-Network") == "true"
            assert resp.headers.get("Content-Length") == "0"

        # POST /enqueue valide
        body = json.dumps({
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "title": "Demo Video",
            "source": "browser_ext",
        }).encode("utf-8")
        req_ok = urllib.request.Request(
            f"{base}/enqueue",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True and data["queued"] is True

        assert len(events) == 1
        assert events[0]["type"] == "browser_enqueue"
        assert events[0]["url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        assert events[0]["title"] == "Demo Video"
        assert events[0]["source"] == "browser_ext"

        # POST /enqueue invalide -> 400
        bad_body = json.dumps({"url": "javascript:alert(1)"}).encode("utf-8")
        req_bad = urllib.request.Request(
            f"{base}/enqueue",
            data=bad_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_bad, timeout=5)
            raise AssertionError("Devait retourner 400 pour URL invalide")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400

        print("[PASS] BrowserBridgeServer (127.0.0.1 strict, /status, /enqueue, CORS, 400) OK")
    finally:
        bridge.stop()


def test_extension_manifest_and_js_syntax() -> None:
    ext_dir = ROOT / "browser-extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert manifest["version"] == "1.10.0"
    for perm in ("activeTab", "tabs", "contextMenus", "storage"):
        assert perm in manifest["permissions"], f"Permission manquante: {perm}"
    assert "http://127.0.0.1:47895/*" in manifest["host_permissions"]
    assert "http://localhost:47895/*" in manifest["host_permissions"]
    assert "<all_urls>" in manifest["host_permissions"]
    bg_js = (ext_dir / "background.js").read_text(encoding="utf-8")
    assert "http://127.0.0.1:47895" in bg_js and "http://localhost:47895" in bg_js
    for icon in ("icon16.png", "icon48.png", "icon128.png"):
        assert (ext_dir / "icons" / icon).is_file()

    # Vérification syntaxique JS avec node --check
    for rel in (
        "browser-extension/background.js",
        "browser-extension/content.js",
        "browser-extension/popup.js",
        "web-mobile/p2p_client.js",
        "web-mobile/app.js",
    ):
        proc = subprocess.run(["node", "--check", str(ROOT / rel)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Syntax error in {rel}:\n{proc.stderr}"

    print("[PASS] Manifest V3, icons & node --check on extension + mobile JS OK")


def test_p2p_dl_video_handler() -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.sent: list[dict] = []
            self.readyState = "open"

        def send(self, raw: str) -> None:
            self.sent.append(json.loads(raw))

    events: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        eng = P2PEngine(
            device_id="ND-PC-0001",
            device_name="PC-Test",
            signaling_url="wss://127.0.0.1:1",
            receive_dir=tmp,
            peers=["ND-MOB-0001"],
            remote_access_enabled=False,  # Important: dl_video doit marcher même si l'explorateur est OFF
            on_event=events.append,
        )

        # 1) Pair non appairé -> refus
        ch_unpaired = FakeChannel()
        asyncio.run(eng._handle_fs_rpc(
            "ND-STRANGER",
            "Inconnu",
            ch_unpaired,  # type: ignore[arg-type]
            json.dumps({
                "type": "dl_video",
                "req_id": "r1",
                "url": "https://www.youtube.com/watch?v=abc",
                "quality": "1080p",
                "send_back": True,
            }),
        ))
        assert len(ch_unpaired.sent) == 1
        assert ch_unpaired.sent[0]["ok"] is False

        # 2) Pair appairé -> accepté et événement remote_dl_request émis
        ch_ok = FakeChannel()
        asyncio.run(eng._handle_fs_rpc(
            "ND-MOB-0001",
            "Pixel",
            ch_ok,  # type: ignore[arg-type]
            json.dumps({
                "type": "dl_video",
                "req_id": "r2",
                "url": "https://www.youtube.com/watch?v=abc",
                "quality": "720p",
                "send_back": True,
            }),
        ))
        assert len(ch_ok.sent) == 1
        assert ch_ok.sent[0]["ok"] is True
        assert ch_ok.sent[0]["accepted"] is True
        dl_events = [e for e in events if e.get("type") == "remote_dl_request"]
        assert len(dl_events) == 1
        assert dl_events[0]["quality"] == "720p"
        assert dl_events[0]["send_back"] is True
        assert dl_events[0]["peer_id"] == "ND-MOB-0001"

    print("[PASS] P2P dl_video RPC auth (paired allowed, stranger denied) OK")


def test_android_share_intent_and_mobile_download_wiring() -> None:
    manifest = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    assert "android.intent.action.SEND" in manifest
    assert 'android:mimeType="text/plain"' in manifest
    assert 'android:extractNativeLibs="true"' in manifest

    gradle = (ROOT / "android/app/build.gradle").read_text(encoding="utf-8")
    assert "io.github.junkfood02.youtubedl-android:library:0.18.1" in gradle
    assert "io.github.junkfood02.youtubedl-android:ffmpeg:0.18.1" in gradle
    assert "useLegacyPackaging = true" in gradle
    assert "'arm64-v8a'" in gradle and "'armeabi-v7a'" in gradle

    vars_gradle = (ROOT / "android/variables.gradle").read_text(encoding="utf-8")
    assert "minSdkVersion = 24" in vars_gradle

    main_java = (ROOT / "android/app/src/main/java/com/netdrop/app/MainActivity.java").read_text(encoding="utf-8")
    assert "onNewIntent" in main_java
    assert "handleSharedIntentText" in main_java

    plugin_java = (ROOT / "android/app/src/main/java/com/netdrop/app/NetDropStoragePlugin.java").read_text(encoding="utf-8")
    assert "YoutubeDLRequest" in plugin_java
    for sym in (
        "getPendingSharedUrl",
        "sharedUrlReceived",
        "readClipboard",
        "downloadDirectUrl",
        "cancelDirectDownload",
        "downloadPlatformUrl",
        "cancelPlatformDownload",
        "MediaStore.Video.Media",
        "MediaStore.Images.Media",
        "MediaStore.Audio.Media",
        "DIRECTORY_MOVIES",
        "DIRECTORY_PICTURES",
        "DIRECTORY_MUSIC",
        "MediaStore.MediaColumns.IS_PENDING",
        "MediaScannerConnection.scanFile",
        "--restrict-filenames",
        "%(title).80B.%(ext)s",
        "MAX_FILENAME_STEM_CHARS = 80",
        "\\u00b7",
        "copyFileToMediaStoreUri",
        "video_netdrop",
    ):
        assert sym in plugin_java, f"Manquant dans NetDropStoragePlugin.java: {sym}"
    assert "getCacheDir()" in plugin_java
    assert plugin_java.count("--restrict-filenames") >= 2, "Missing --restrict-filenames on primary or -f best retry"
    assert "resolver.delete(candidateUri" in plugin_java and "Downloads/NetDrop/" in plugin_java

    index_html = (ROOT / "web-mobile/index.html").read_text(encoding="utf-8")
    assert 'data-tab="tab-download"' in index_html
    assert 'id="input-dl-url"' in index_html
    assert 'id="select-dl-mode"' in index_html
    assert 'value="phone" selected' in index_html
    assert 'id="chk-dl-sendback"' in index_html
    assert 'id="select-dl-quality"' in index_html
    # Vérifier le fix du chevauchement de l'en-tête mobile
    assert 'id="lbl-version">P2P WebRTC<' in index_html

    print("[PASS] Android ACTION_SEND Share Intent, native direct download & mobile tab-download verified")


def test_pc_ui_browser_enqueue_and_remote_dl_events() -> None:
    import app

    ui = app.NetDropApp(start_minimized_cli=True)
    try:
        ui.update_idletasks()
        assert hasattr(ui, "browser_bridge")
        assert hasattr(ui, "btn_open_extension")

        # Tester browser_enqueue sans lancer réellement yt-dlp sur Internet (mode onglet direct)
        ui.config_data["show_download_popups"] = False
        called_analyze = []
        ui._dl_analyze_clicked = lambda: called_analyze.append(True)  # type: ignore[method-assign]
        ui._show_window = lambda: None  # type: ignore[method-assign]
        ui._handle_engine_event({
            "type": "browser_enqueue",
            "url": "https://vimeo.com/123456",
            "title": "Test Vimeo",
            "source": "browser_ext",
        })
        assert ui.tabs.get() == "Télécharger"
        assert ui.entry_dl_url.get() == "https://vimeo.com/123456"
        assert called_analyze == [True]

        # Tester remote_dl_request avec send_back=True
        started_args = []
        ui.downloader.start_download = lambda **kw: (started_args.append(kw) or "dl-remote-1")  # type: ignore[method-assign]
        ui._handle_engine_event({
            "type": "remote_dl_request",
            "peer_id": "ND-MOB-9999",
            "peer_name": "Pixel 8",
            "url": "https://www.youtube.com/watch?v=test",
            "quality": "1080p",
            "send_back": True,
        })
        assert len(started_args) == 1
        assert started_args[0]["quality"]["id"] == "1080p"
        assert ui._remote_dl_sendback.get("dl-remote-1") == {
            "peer_id": "ND-MOB-9999",
            "peer_name": "Pixel 8",
        }
        print("[PASS] PC UI browser_enqueue & remote_dl_request wiring OK")
    finally:
        ui.shutdown()


if __name__ == "__main__":
    test_browser_bridge_server()
    test_extension_manifest_and_js_syntax()
    test_p2p_dl_video_handler()
    test_android_share_intent_and_mobile_download_wiring()
    test_pc_ui_browser_enqueue_and_remote_dl_events()
    print("[PASS] Tous les tests extension navigateur & Télécharger Android sont passés.")
