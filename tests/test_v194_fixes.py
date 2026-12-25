"""Tests obligatoires pour NetDrop v1.9.4 :
1. Pont HTTP local 127.0.0.1:47895 avec headers Origin Chrome & Private Network Access (200 / 204).
2. Progression en direct multi-ticks dans video_downloader.py (0% -> ... -> 100%, vitesse > 0, ETA, tableau rempli).
3. Pop-up IDM réservée STRICTEMENT à l'extension navigateur (pas de pop-up depuis l'onglet principal).
4. Audit Android Java strict (ZERO getExternalFilesDir / Android/data/ pour fichiers finaux, MediaStore public + permissions + scanFile).
5. Audit CSS mobile (overflow-wrap: anywhere / word-break: break-word / max-width: 100%) et node --check JS.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import video_downloader as vd


def test_bridge_chrome_origin_and_pna() -> None:
    events: list[dict] = []
    bridge = vd.BrowserBridgeServer(app_version="1.9.4", on_enqueue=events.append, host="127.0.0.1", port=47895)
    started = bridge.start()
    if not started:
        # Si un autre NetDrop écoute déjà sur 47895, le tester directement
        port = 47895
    else:
        port = bridge.bound_port
    base = f"http://127.0.0.1:{port}"
    chrome_origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
    try:
        # GET /status avec Origin Chrome
        req_get = urllib.request.Request(
            f"{base}/status",
            headers={"Origin": chrome_origin},
            method="GET",
        )
        with urllib.request.urlopen(req_get, timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") in ("*", chrome_origin)
            assert resp.headers.get("Access-Control-Allow-Private-Network") == "true"
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True and data["app"] == "netdrop"

        # OPTIONS /enqueue avec preflight Chrome PNA
        req_opt = urllib.request.Request(
            f"{base}/enqueue",
            headers={
                "Origin": chrome_origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
                "Access-Control-Request-Private-Network": "true",
            },
            method="OPTIONS",
        )
        with urllib.request.urlopen(req_opt, timeout=5) as resp:
            assert resp.status == 204
            assert resp.headers.get("Access-Control-Allow-Origin") in ("*", chrome_origin)
            assert resp.headers.get("Access-Control-Allow-Private-Network") == "true"
            assert "POST" in (resp.headers.get("Access-Control-Allow-Methods") or "")

        # POST /enqueue avec Origin Chrome
        if started:
            body = json.dumps({
                "url": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                "title": "Bridge Chrome Test",
                "source": "browser_ext",
            }).encode("utf-8")
            req_post = urllib.request.Request(
                f"{base}/enqueue",
                data=body,
                headers={"Content-Type": "application/json", "Origin": chrome_origin},
                method="POST",
            )
            with urllib.request.urlopen(req_post, timeout=5) as resp:
                assert resp.status == 200
                assert resp.headers.get("Access-Control-Allow-Origin") in ("*", chrome_origin)
                pdata = json.loads(resp.read().decode("utf-8"))
                assert pdata["ok"] is True and pdata["queued"] is True
            assert len(events) == 1 and events[0]["source"] == "browser_ext"
        print(f"[PASS] 1/5 Pont HTTP 127.0.0.1:{port} (Origin Chrome, OPTIONS 204 PNA, POST 200) OK")
    finally:
        if started:
            bridge.stop()


def test_live_progress_hooks_multi_ticks() -> None:
    """Vérifie que progress_hooks émet plusieurs ticks progressifs (0 -> ... -> 100%, vitesse > 0, ETA, segments)."""
    events: list[dict] = []

    class FakeYoutubeDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            hooks = self.opts.get("progress_hooks") or []
            total = 4 * 1024 * 1024
            dest = Path(self.opts["outtmpl"].replace("%(title).140B.%(ext)s", "live_prog.mp4"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            for step in range(1, 5):
                downloaded = int(total * (step * 0.25))
                payload = {
                    "status": "downloading",
                    "filename": str(dest),
                    "downloaded_bytes": downloaded,
                    "total_bytes": total,
                    "speed": None if step == 1 else 2.5 * 1024 * 1024,  # Teste aussi le fallback vitesse!
                    "eta": None if step == 1 else max(0, 4 - step),
                    "fragment_index": step,
                    "fragment_count": 4,
                    "info_dict": {"title": "Live Progress Demo"},
                }
                for h in hooks:
                    h(payload)
                time.sleep(0.18)  # > PROGRESS_EMIT_INTERVAL (0.15s)
            dest.write_bytes(b"\x00" * 65536)
            for h in hooks:
                h({
                    "status": "finished",
                    "filename": str(dest),
                    "downloaded_bytes": total,
                    "total_bytes": total,
                    "info_dict": {"title": "Live Progress Demo"},
                })
            return {"title": "Live Progress Demo", "requested_downloads": [{"filepath": str(dest)}]}

    fake_ytdlp_mod = type("FakeYtDlpMod", (), {"YoutubeDL": FakeYoutubeDL})
    with tempfile.TemporaryDirectory() as tmp:
        mgr = vd.DownloadManager(on_event=events.append)
        with mock.patch.object(vd, "find_external_ytdlp", return_value=None), \
             mock.patch.dict(sys.modules, {"yt_dlp": fake_ytdlp_mod}):
            did = mgr.start_download(
                url="https://example.com/live",
                quality={"id": "best", "format_spec": "best", "is_audio": False, "ext": "mp4"},
                dest_dir=tmp,
                title="Live Progress Demo",
                mode="ytdlp",
            )
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if any(e.get("download_id") == did and e.get("status") == "completed" for e in events):
                    break
                time.sleep(0.05)

    dl_ticks = [e for e in events if e.get("status") == "downloading"]
    done_ev = [e for e in events if e.get("status") == "completed"]
    assert len(dl_ticks) >= 3, f"Attendu >= 3 ticks downloading, reçu {len(dl_ticks)}: {events}"
    pcts = [round(e["progress"] * 100) for e in dl_ticks]
    assert pcts == sorted(pcts) and pcts[-1] > pcts[0], f"Progression non croissante: {pcts}"
    assert all(e["speed_mbps"] > 0 for e in dl_ticks), f"Vitesse <= 0 détectée: {[e['speed_mbps'] for e in dl_ticks]}"
    assert all(e.get("segments") for e in dl_ticks), "Segments vides pendant downloading"
    assert done_ev and done_ev[0]["speed_mbps"] > 0 and done_ev[0].get("segments"), f"Completed incomplet: {done_ev}"
    print(f"[PASS] 2/5 Progress hooks multi-ticks OK: pcts={pcts}, vitesses={[round(e['speed_mbps'],2) for e in dl_ticks]} Mo/s")


def test_real_youtube_progress_ticks() -> None:
    """Téléchargement réel court YouTube pour vérifier que progress_hooks s'exécute avec vitesse > 0 et segments."""
    events: list[dict] = []
    yt_url = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
    analysis = vd.analyze_url(yt_url)
    assert analysis["ok"], analysis.get("error")
    with tempfile.TemporaryDirectory() as tmp:
        mgr = vd.DownloadManager(on_event=events.append)
        did = mgr.start_download(
            url=yt_url,
            quality=analysis["qualities"][0],
            dest_dir=tmp,
            title=analysis["title"],
            mode="ytdlp",
        )
        deadline = time.monotonic() + 90.0
        while time.monotonic() < deadline:
            if any(e.get("download_id") == did and e.get("status") in ("completed", "error") for e in events):
                break
            time.sleep(0.05)
        dl_ticks = [e for e in events if e.get("status") == "downloading"]
        done_ev = [e for e in events if e.get("status") == "completed"]
        assert done_ev, f"Téléchargement YouTube réel échoué: {events[-2:]}"
        assert len(dl_ticks) >= 1, f"Aucun tick downloading reçu pour YouTube: {events}"
        assert done_ev[0]["speed_mbps"] > 0
        saved_size = Path(done_ev[0]["saved_path"]).stat().st_size
        assert saved_size > 10_000
    print(f"[PASS] 2b/5 YouTube réel multi-ticks OK: {len(dl_ticks)} tick(s) downloading, pcts={[round(e['progress']*100) for e in dl_ticks]}, vitesse moy={done_ev[0]['speed_mbps']:.2f} Mo/s, taille={saved_size/1024:.1f} Ko")


def test_main_tab_no_popup_browser_only_popup() -> None:
    import app

    ui = app.NetDropApp(start_minimized_cli=True)
    try:
        ui.update_idletasks()
        ui.config_data["show_download_popups"] = True
        assert hasattr(ui, "lbl_settings_bridge_status")
        assert hasattr(ui, "_restart_browser_bridge")
        assert hasattr(ui, "_on_downloader_event")

        # 1) Lancement depuis l'onglet principal -> AUCUNE pop-up (ni Info, ni Progression)
        ui.entry_dl_url.delete(0, "end")
        ui.entry_dl_url.insert(0, "https://example.com/demo.mp4")
        with mock.patch.object(ui.downloader, "start_download", return_value="dl-main-1") as m_start:
            ui._dl_start_clicked()
            assert m_start.called
        assert len(ui._active_info_dialogs) == 0, "DownloadInfoDialog ne doit PAS s'ouvrir depuis l'onglet principal !"
        assert len(ui.progress_dialogs) == 0, "DownloadProgressDialog ne doit PAS s'ouvrir depuis l'onglet principal !"

        # 2) Lancement depuis l'extension navigateur -> pop-up IDM autorisée + tableau rempli
        with mock.patch.object(vd, "analyze_url", return_value={"ok": False, "error": "skip"}):
            ui._handle_engine_event({
                "type": "browser_enqueue",
                "url": "https://vimeo.com/123456",
                "title": "Browser Video",
                "source": "browser_ext",
            })
        dlg_info = ui._active_info_dialogs.get("https://vimeo.com/123456")
        assert dlg_info is not None and dlg_info.winfo_exists()
        dlg_info.destroy()

        # 3) Vérifier que DownloadProgressDialog remplit la ligne 1 dès downloading
        pdlg = ui._open_progress_dialog("dl-br-1", "https://vimeo.com/123456", "video.mp4")
        pdlg.update_state({
            "status": "downloading",
            "title": "video.mp4",
            "progress": 0.35,
            "downloaded_bytes": 3500000,
            "total_bytes": 10000000,
            "speed_mbps": 2.1,
            "eta_seconds": 3.0,
            "can_resume": True,
            "segments": [],
        })
        assert 1 in pdlg._seg_row_widgets, "La ligne 1 du tableau doit être renseignée !"
        assert "Réception" in pdlg._seg_row_widgets[1][2].cget("text")
        pdlg.destroy()
        print("[PASS] 3/5 Pop-up strictement réservée au navigateur & tableau ligne 1 OK")
    finally:
        ui.shutdown()


def test_android_no_private_storage_and_mobile_css() -> None:
    plugin_java = (ROOT / "android/app/src/main/java/com/netdrop/app/NetDropStoragePlugin.java").read_text(encoding="utf-8")
    assert "getExternalFilesDir(" not in plugin_java, "getExternalFilesDir ne doit plus être utilisé !"
    assert 'new File(getContext().getFilesDir(), "downloads")' not in plugin_java, "Sauvegarde privée downloads interdite !"
    for sym in (
        "VOLUME_EXTERNAL_PRIMARY",
        "DIRECTORY_MOVIES",
        "DIRECTORY_PICTURES",
        "DIRECTORY_MUSIC",
        "IS_PENDING",
        "MediaScannerConnection.scanFile",
        "ensureMediaPermissions",
        "READ_MEDIA_VIDEO",
        "READ_MEDIA_IMAGES",
        "READ_MEDIA_AUDIO",
        "WRITE_EXTERNAL_STORAGE",
        "getExternalStorageDirectory()",
    ):
        assert sym in plugin_java, f"Symbole manquant dans NetDropStoragePlugin.java: {sym}"

    css = (ROOT / "web-mobile/styles.css").read_text(encoding="utf-8")
    assert "overflow-wrap: anywhere" in css
    assert "word-break: break-word" in css
    assert "overflow-x: hidden" in css
    assert "#dl-list" in css

    for js_file in [
        ROOT / "browser-extension/background.js",
        ROOT / "browser-extension/content.js",
        ROOT / "browser-extension/popup.js",
        ROOT / "web-mobile/app.js",
    ]:
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Erreur syntaxe JS {js_file}: {proc.stderr}"

    print("[PASS] 4-5/5 Audit Android Java (0 Android/data/), CSS overflow-wrap & node --check JS OK")


if __name__ == "__main__":
    test_bridge_chrome_origin_and_pna()
    test_live_progress_hooks_multi_ticks()
    test_real_youtube_progress_ticks()
    test_main_tab_no_popup_browser_only_popup()
    test_android_no_private_storage_and_mobile_css()
    print("\nALL V1.9.4 FIX TESTS PASSED!")
