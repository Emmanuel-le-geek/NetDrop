"""Tests obligatoires pour NetDrop v1.9.5 :
1. Codec universel H.264 (yuv420p) + AAC via ffprobe :
   - Téléchargement YouTube réel (QGEli6J6Qfc ou repli jNQXAC9IVRw) + vérification ffprobe h264/yuv420p/aac.
   - Re-téléchargement avec titre contenant '—' et '!' + renommage automatique '(1)' sans erreur.
   - Conversion automatique d'un fichier VP9/Opus (.webm) -> MP4 H.264 (yuv420p) + AAC.
2. Barre de progression ultra-lisse (~33 FPS lerp) + vitesse EMA + animation converting/merging.
3. Extension navigateur persistante (key fixe, scripting, onStartup/onInstalled réinjection, __NETDROP_CLEANUP__,
   retry service worker, redémarrage pont HTTP 127.0.0.1:47895 + _verify_browser_bridge_async).
4. Audit Android Java (vcodec^=avc1, acodec^=mp4a, -S vcodec:h264) & CSS mobile (transition: width 0.2s linear).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import video_downloader as vd


def _wait_done(events: list[dict], did: str, timeout: float = 240.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for ev in list(events):
            if ev.get("download_id") == did and ev.get("status") in ("completed", "error", "cancelled"):
                return ev
        time.sleep(0.1)
    raise TimeoutError(f"Download {did} timed out after {timeout}s")


def test_real_youtube_h264_aac_and_unicode_rename() -> None:
    ffprobe = vd.find_ffprobe()
    assert ffprobe, "ffprobe introuvable"
    candidates = [
        "https://www.youtube.com/watch?v=QGEli6J6Qfc",
        "https://www.youtube.com/watch?v=jNQXAC9IVRw",
    ]
    chosen_url = ""
    analysis = None
    for cand in candidates:
        res = vd.analyze_url(cand)
        if res.get("ok"):
            chosen_url = cand
            analysis = res
            break
        print(f"  [INFO] Analyse {cand} indisponible: {res.get('error', '')[:160]}")
    assert analysis and chosen_url, "Aucune vidéo YouTube accessible pour le test réel"
    print(f"  Vidéo sélectionnée : {chosen_url} — {analysis['title']} ({analysis['duration_str']})")

    q_opt = next((q for q in analysis["qualities"] if q["id"] in ("480p", "720p", "best")), analysis["qualities"][0])
    unicode_name = "Test Codec — Incroyable ! Demo.mp4"

    with tempfile.TemporaryDirectory() as tmp:
        events: list[dict] = []
        mgr = vd.DownloadManager(on_event=events.append)

        # 1er téléchargement avec titre contenant '—' et '!'
        did1 = mgr.start_download(
            url=chosen_url,
            quality=q_opt,
            dest_dir=tmp,
            title=analysis["title"],
            mode="ytdlp",
            custom_filename=unicode_name,
        )
        ev1 = _wait_done(events, did1, timeout=240.0)
        assert ev1["status"] == "completed", f"1er téléchargement échoué: {ev1}"
        f1 = Path(ev1["saved_path"])
        assert f1.is_file() and f1.stat().st_size > 10_000, f"Fichier introuvable ou vide: {f1}"
        assert "Impossible de localiser" not in (ev1.get("error") or "")

        # Vérification ffprobe détaillée
        codecs1 = vd.probe_media_codecs(f1)
        print(f"  [ffprobe] {f1.name} ({f1.stat().st_size / 1024:.1f} Ko) => {codecs1}")
        assert codecs1["has_video"] and codecs1["video_codec"] == "h264", f"Video codec non H.264: {codecs1}"
        assert codecs1["pix_fmt"] in ("yuv420p", "yuvj420p"), f"pix_fmt non yuv420p: {codecs1}"
        if codecs1["has_audio"]:
            assert codecs1["audio_codec"] == "aac", f"Audio codec non AAC: {codecs1}"

        # 2e téléchargement au même nom -> doit renommer automatiquement en (1) sans erreur
        did2 = mgr.start_download(
            url=chosen_url,
            quality=q_opt,
            dest_dir=tmp,
            title=analysis["title"],
            mode="ytdlp",
            custom_filename=unicode_name,
        )
        ev2 = _wait_done(events, did2, timeout=240.0)
        assert ev2["status"] == "completed", f"2e téléchargement échoué: {ev2}"
        f2 = Path(ev2["saved_path"])
        assert f2.is_file() and f2 != f1 and "(1)" in f2.name, f"Renommage (1) attendu, obtenu: {f2}"
        # Aucun dossier .netdrop_yt_* résiduel
        leftover = [p for p in Path(tmp).iterdir() if p.name.startswith(".netdrop_yt_")]
        assert not leftover, f"Dossiers temporaires non nettoyés: {leftover}"
        print(f"[PASS] 1/4 YouTube réel H.264+AAC (ffprobe OK) + Unicode '—'/'!' + renommage '(1)' OK ({f2.name})")


def test_vp9_opus_auto_transcode_to_h264_aac() -> None:
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg introuvable"
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        webm = stage / "vp9_sample.webm"
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                "-c:v", "libvpx-vp9", "-b:v", "200k", "-deadline", "realtime",
                "-c:a", "libopus", "-b:a", "64k",
                str(webm),
            ],
            check=True,
            timeout=60,
        )
        before = vd.probe_media_codecs(webm)
        assert before["video_codec"] == "vp9" and before["audio_codec"] == "opus", f"Source inattendue: {before}"

        statuses: list[str] = []
        out_mp4 = vd.ensure_universal_mp4(webm, stage, emit_status=statuses.append)
        assert "converting" in statuses, f"Attendu status='converting', reçu: {statuses}"
        assert out_mp4.is_file() and out_mp4.suffix == ".mp4"
        after = vd.probe_media_codecs(out_mp4)
        assert after["video_codec"] == "h264" and after["pix_fmt"] in ("yuv420p", "yuvj420p"), after
        assert after["audio_codec"] == "aac", after
        print(f"[PASS] 1b/4 Transcodage auto VP9/Opus -> MP4 H.264 (yuv420p) + AAC OK ({after})")


def test_smooth_progress_animation_and_ema() -> None:
    import app

    ui = app.NetDropApp(start_minimized_cli=True)
    try:
        ui.update_idletasks()
        card = app.DownloadCard(
            ui.downloads_scroll,
            download_id="smooth-1",
            title="Smooth Test.mp4",
            total_bytes=10_000_000,
            mode="ytdlp",
            on_cancel=lambda _d: None,
            on_dismiss=lambda _d: None,
            on_send_pc=lambda _p: None,
            on_send_phone=lambda _p: None,
        )
        card.update_state({
            "status": "downloading",
            "title": "Smooth Test.mp4",
            "progress": 0.60,
            "downloaded_bytes": 6_000_000,
            "total_bytes": 10_000_000,
            "speed_mbps": 4.0,
            "eta_seconds": 1.0,
        })
        # Simuler plusieurs ticks d'animation lerp
        samples = [card._display_progress]
        for _ in range(8):
            card._animate_progress()
            samples.append(card._display_progress)
        card._stop_progress_anim()
        assert len(set(round(s, 3) for s in samples)) >= 5, f"Interpolation non progressive: {samples}"
        assert samples[0] < samples[-1] <= 0.60

        # Vérifier moyenne glissante vitesse EMA (attendre > 50 ms entre deux ticks downloading)
        time.sleep(0.06)
        card.update_state({
            "status": "downloading",
            "title": "Smooth Test.mp4",
            "progress": 0.70,
            "downloaded_bytes": 7_000_000,
            "total_bytes": 10_000_000,
            "speed_mbps": 10.0,
            "eta_seconds": 0.3,
        })
        # EMA: 0.35 * 10 + 0.65 * 4 = 6.1 (pas un saut brutal à 10.0)
        assert 5.5 < card._smooth_speed < 6.7, f"EMA vitesse inattendue: {card._smooth_speed}"

        # Phase converting : la barre reste animée entre 0.94 et 0.99
        card.update_state({"status": "converting", "title": "Smooth Test.mp4", "progress": 0.96})
        conv_vals = []
        for _ in range(6):
            card._animate_progress()
            conv_vals.append(card._display_progress)
        card._stop_progress_anim()
        assert len(set(round(v, 4) for v in conv_vals)) >= 3 and all(0.93 <= v <= 0.995 for v in conv_vals), conv_vals
        card.destroy()

        # Idem sur DownloadProgressDialog
        pdlg = ui._open_progress_dialog("smooth-dlg", "https://example.com/v.mp4", "v.mp4")
        pdlg.update_state({
            "status": "downloading",
            "title": "v.mp4",
            "progress": 0.50,
            "downloaded_bytes": 5_000_000,
            "total_bytes": 10_000_000,
            "speed_mbps": 2.0,
            "eta_seconds": 2.5,
        })
        ds = [pdlg._display_progress]
        for _ in range(6):
            pdlg._animate_progress()
            ds.append(pdlg._display_progress)
        pdlg._stop_progress_anim()
        assert len(set(round(s, 3) for s in ds)) >= 4, ds
        pdlg.destroy()
        print(f"[PASS] 2/4 Barre ultra-lisse lerp ({[round(x,2) for x in samples[:5]]}...), EMA={card._smooth_speed:.2f} Mo/s & anim converting OK")
    finally:
        ui.shutdown()


def test_persistent_extension_and_bridge_restart() -> None:
    ext_dir = ROOT / "browser-extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest.get("key") and len(manifest["key"]) > 200, "Clé fixe 'key' manquante dans manifest.json"
    assert "scripting" in manifest["permissions"], "Permission 'scripting' manquante"

    bg = (ext_dir / "background.js").read_text(encoding="utf-8")
    assert "chrome.runtime.onInstalled.addListener" in bg
    assert "chrome.runtime.onStartup.addListener" in bg
    assert "reinjectVideoTabs" in bg
    assert "let isConnected" not in bg and "var isConnected" not in bg

    cs = (ext_dir / "content.js").read_text(encoding="utf-8")
    assert "__NETDROP_CLEANUP__" in cs
    assert "context invalidated" in cs.lower()
    assert "retryCount < 2" in cs

    for js_file in [ext_dir / "background.js", ext_dir / "content.js", ext_dir / "popup.js", ROOT / "web-mobile/app.js"]:
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Erreur JS {js_file}: {proc.stderr}"

    # Vérifier redémarrage propre du pont HTTP 127.0.0.1:47895 (stop -> start -> /status & /enqueue)
    events: list[dict] = []
    b = vd.BrowserBridgeServer(app_version="2.9.2", on_enqueue=events.append, host="127.0.0.1", port=47895)
    assert b.start() is True
    try:
        with urllib.request.urlopen("http://127.0.0.1:47895/status", timeout=3) as r:
            assert r.status == 200 and json.loads(r.read())["ok"] is True
        b.stop()
        assert b.start() is True
        with urllib.request.urlopen("http://127.0.0.1:47895/status", timeout=3) as r:
            assert r.status == 200 and json.loads(r.read())["version"] == "2.9.2"
        req = urllib.request.Request(
            "http://127.0.0.1:47895/enqueue",
            data=json.dumps({"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw", "source": "browser_ext"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as r:
            assert r.status == 200 and json.loads(r.read())["queued"] is True
        assert len(events) == 1
    finally:
        b.stop()

    print("[PASS] 3/4 Extension persistante (key fixe, scripting, onStartup, cleanup, retry) & restart pont OK")


def test_android_h264_and_mobile_css() -> None:
    plugin_java = (ROOT / "android/app/src/main/java/com/netdrop/app/NetDropStoragePlugin.java").read_text(encoding="utf-8")
    assert "vcodec^=avc1" in plugin_java
    assert "acodec^=mp4a" in plugin_java
    assert "vcodec!=av01" in plugin_java and "vcodec!=vp9" in plugin_java
    assert 'FORMAT_SORT_UNIVERSAL = "vcodec:h264,acodec:aac,ext:mp4"' in plugin_java
    assert '"--merge-output-format", "mp4"' in plugin_java
    assert "MediaExtractor" in plugin_java
    assert "ensureUniversalMp4(" in plugin_java
    assert '"libx264"' in plugin_java and '"yuv420p"' in plugin_java and '"23"' in plugin_java
    assert '"aac"' in plugin_java and '"128k"' in plugin_java and '"+faststart"' in plugin_java
    assert '"copy"' in plugin_java
    assert "NETDROP_CODEC:" in plugin_java and "codecLog" in plugin_java

    app_js = (ROOT / "web-mobile/app.js").read_text(encoding="utf-8")
    assert "ev.codecLog" in app_js and "res.codecSummary" in app_js

    css = (ROOT / "web-mobile/styles.css").read_text(encoding="utf-8")
    assert "transition: width 0.2s linear;" in css or "transition: width 0.2s ease;" in css
    print("[PASS] 4/4 Android H.264/AAC format priority, AV1/VP9 exclusion, FFmpeg transcode & codec logging OK")


if __name__ == "__main__":
    test_vp9_opus_auto_transcode_to_h264_aac()
    test_real_youtube_h264_aac_and_unicode_rename()
    test_smooth_progress_animation_and_ema()
    test_persistent_extension_and_bridge_restart()
    test_android_h264_and_mobile_css()
    print("\nALL V1.9.5 TESTS PASSED!")
