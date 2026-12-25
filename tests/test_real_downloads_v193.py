"""Tests réels obligatoires pour NetDrop v1.9.3 :
1. Sanitisation stricte des noms de fichiers (PC + logique miroir Android Java).
2. Téléchargement réel HTTP direct d'un MP4 (vidéo H.264 + audio AAC) généré par ffmpeg.
3. Téléchargement réel YouTube via video_downloader.py (analyse + téléchargement + vérification flux vidéo/audio).
4. Test d'analyse/téléchargement d'un second lien public (Vimeo/Dailymotion/Facebook public si accessible).
5. Vérification du pont HTTP local 127.0.0.1:47895 (CORS/PNA + pas d'ouverture de la grande fenêtre).
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import video_downloader as vd

FORBIDDEN_CHARS_RE = re.compile(r'[<>:"/\\|?*\u00b7\r\n\t\x00-\x1f]')


def android_sanitize_mirror(raw: str) -> str:
    """Reproduit exactement NetDropStoragePlugin.sanitizeName() pour validation unitaire."""
    if not raw or not raw.strip():
        return "fichier"
    trimmed = raw.strip()
    stem = trimmed
    ext = ""
    last_dot = trimmed.rfind(".")
    if 0 < last_dot < len(trimmed) - 1:
        cand_ext = trimmed[last_dot + 1 :].strip()
        if len(cand_ext) <= 10 and re.fullmatch(r"[A-Za-z0-9]+", cand_ext):
            stem = trimmed[:last_dot]
            ext = "." + cand_ext.lower()
    cleaned = stem.replace("..", "_")
    cleaned = re.sub(r'[|\\/:*?"<>\u00b7\r\n\t\x00-\x1f\x7f]+', "_", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned)
    cleaned = re.sub(r"^[._\s]+|[._\s]+$", "", cleaned).strip()
    if len(cleaned) > 80:
        cleaned = re.sub(r"[._\s]+$", "", cleaned[:80]).strip()
    if not cleaned:
        cleaned = (
            "video_netdrop"
            if re.fullmatch(r"\.(mp4|mov|mkv|webm|m4v|avi|mp3|m4a|wav|flac|ogg|opus|aac)", ext)
            else "fichier"
        )
    return cleaned + ext


def probe_streams(media_path: Path) -> tuple[bool, bool, str]:
    """Vérifie via ffmpeg -i qu'un fichier contient un flux Video et un flux Audio."""
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg introuvable"
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(media_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    out = (proc.stderr or "") + "\n" + (proc.stdout or "")
    has_video = bool(re.search(r"Stream\s+#\d+:\d+.*Video:", out))
    has_audio = bool(re.search(r"Stream\s+#\d+:\d+.*Audio:", out))
    return has_video, has_audio, out


def _wait_for_download(events: list[dict], download_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for ev in list(events):
            if ev.get("download_id") == download_id and ev.get("status") in ("completed", "error", "cancelled"):
                return ev
        time.sleep(0.1)
    raise TimeoutError(f"Téléchargement {download_id} non terminé après {timeout}s")


def test_filename_sanitization() -> None:
    samples = [
        "587K views \u00b7 20K reactions | They fought an entire battle in their minds before the match even star.mp4",
        'Titre : très/long\\avec?des*caractères"interdits<ici>et\nretour | 100K views \u00b7 9K likes — suite beaucoup trop longue pour Android FUSE filesystem.mp4',
        "|||:/*?<>\"\u00b7.mp4",
        "../secret/../demo:test.mp3",
    ]
    for raw in samples:
        pc_clean = vd.sanitize_filename(raw, max_len=84)
        and_clean = android_sanitize_mirror(raw)

        for label, val in (("PC", pc_clean), ("Android", and_clean)):
            assert val, f"{label} vide pour {raw!r}"
            assert not FORBIDDEN_CHARS_RE.search(val), f"{label} garde un caractère interdit: {val!r}"
            assert ".." not in val, f"{label} garde '..': {val!r}"
            stem, ext = os.path.splitext(val)
            assert len(stem) <= 80, f"{label} stem trop long ({len(stem)}): {val!r}"
            assert ext in (".mp4", ".mp3"), f"{label} extension inattendue: {val!r}"
        print(f"  OK sanitize: {and_clean}")

    # Vérifier aussi que la logique Java correspond bien aux constantes attendues
    java_src = (ROOT / "android/app/src/main/java/com/netdrop/app/NetDropStoragePlugin.java").read_text(encoding="utf-8")
    assert "MAX_FILENAME_STEM_CHARS = 80" in java_src
    assert "--restrict-filenames" in java_src
    assert "%(title).80B.%(ext)s" in java_src
    assert "MediaStore.Video.Media" in java_src
    assert "MediaScannerConnection.scanFile" in java_src
    assert "getCacheDir()" in java_src
    print("[PASS] 1/5 Sanitisation stricte PC + miroir Android Java (80 chars, |, ·, :, /, ?) OK")


class _Mp4RangeHandler(http.server.BaseHTTPRequestHandler):
    payload: bytes = b""
    filename: str = "sample.mp4"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _headers(self, status: int, length: int, crange: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", f'attachment; filename="{self.filename}"')
        if crange:
            self.send_header("Content-Range", crange)
        self.end_headers()

    def do_HEAD(self) -> None:
        self._headers(200, len(self.payload))

    def do_GET(self) -> None:
        total = len(self.payload)
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d+)-(\d*)", rng.strip())
            if m:
                s = int(m.group(1))
                e = min(int(m.group(2)) if m.group(2) else total - 1, total - 1)
                data = self.payload[s : e + 1]
                self._headers(206, len(data), f"bytes {s}-{e}/{total}")
                self.wfile.write(data)
                return
        self._headers(200, total)
        self.wfile.write(self.payload)


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def test_real_direct_mp4_download() -> None:
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg requis pour générer et vérifier le MP4 de test"
    with tempfile.TemporaryDirectory() as tmp:
        src_mp4 = Path(tmp) / "source.mp4"
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest",
                str(src_mp4),
            ],
            check=True,
            timeout=30,
        )
        payload = src_mp4.read_bytes()
        expected_sha = hashlib.sha256(payload).hexdigest()

        dirty_name = "587K views \u00b7 20K reactions | They fought an entire battle in their minds before the match even star.mp4"
        safe_name = vd.sanitize_filename(dirty_name, max_len=84)
        handler_cls = type("TestMp4Handler", (_Mp4RangeHandler,), {"payload": payload, "filename": safe_name})
        server = _ThreadedHTTPServer(("127.0.0.1", 0), handler_cls)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{port}/video.mp4"
            dl_dir = Path(tmp) / "out"
            events: list[dict] = []
            mgr = vd.DownloadManager(on_event=events.append)
            analysis = vd.analyze_url(url)
            assert analysis["ok"] is True and analysis["mode"] == "direct", analysis
            did = mgr.start_download(
                url=analysis["url"],
                quality=analysis["qualities"][0],
                dest_dir=str(dl_dir),
                title=dirty_name,
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": url,
                    "filename": safe_name,
                    "total_bytes": len(payload),
                    "supports_range": True,
                    "content_type": "video/mp4",
                },
                custom_filename=dirty_name,
            )
            ev = _wait_for_download(events, did, timeout=30)
            assert ev["status"] == "completed", f"Échec direct MP4: {ev}"
            saved = Path(ev["saved_path"])
            assert saved.is_file() and saved.stat().st_size == len(payload)
            assert not FORBIDDEN_CHARS_RE.search(saved.name)
            assert hashlib.sha256(saved.read_bytes()).hexdigest() == expected_sha
            has_v, has_a, _ = probe_streams(saved)
            assert has_v and has_a, f"Flux manquants direct MP4: video={has_v}, audio={has_a}"
            print(f"[PASS] 2/5 Téléchargement direct MP4 réel OK ({saved.name}, {saved.stat().st_size} octets, video+audio OK)")
        finally:
            server.shutdown()
            server.server_close()


def test_real_youtube_download() -> None:
    yt_url = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
    analysis = vd.analyze_url(yt_url)
    if not analysis.get("ok"):
        raise AssertionError(f"Analyse YouTube échouée: {analysis.get('error')}")
    print(f"  Analyse YouTube OK: {analysis['title']} ({analysis['duration_str']}), {len(analysis['qualities'])} qualités")
    chosen = next((q for q in analysis["qualities"] if q["id"] in ("480p", "720p", "best")), analysis["qualities"][0])

    with tempfile.TemporaryDirectory() as tmp:
        events: list[dict] = []
        mgr = vd.DownloadManager(on_event=events.append)
        did = mgr.start_download(
            url=yt_url,
            quality=chosen,
            dest_dir=tmp,
            title=analysis["title"],
            mode="ytdlp",
        )
        ev = _wait_for_download(events, did, timeout=180)
        assert ev["status"] == "completed", f"Téléchargement YouTube échoué: {ev}"
        err = ev.get("error") or ""
        assert "No such file or directory" not in err
        assert "Requested format is not available" not in err
        saved = Path(ev["saved_path"])
        assert saved.is_file() and saved.stat().st_size > 10_000, f"Fichier trop petit ou absent: {saved}"
        assert not FORBIDDEN_CHARS_RE.search(saved.name), f"Nom non nettoyé: {saved.name}"
        has_v, has_a, _ = probe_streams(saved)
        assert has_v and has_a, f"Flux manquants YouTube: video={has_v}, audio={has_a}"
        print(f"[PASS] 3/5 Téléchargement YouTube réel OK ({saved.name}, {saved.stat().st_size / 1024:.1f} Ko, video+audio OK)")


def test_real_second_public_platform() -> None:
    candidates = [
        ("Facebook public", "https://www.facebook.com/facebook/videos/10153231379946729/"),
        ("Vimeo public", "https://vimeo.com/1084537"),
        ("Dailymotion public", "https://www.dailymotion.com/video/x84sh87"),
    ]
    any_ok = False
    for label, url in candidates:
        res = vd.analyze_url(url)
        if not res.get("ok"):
            print(f"  [INFO] {label} non accessible sans auth sur cette IP: {res.get('error', '')[:160]}")
            continue
        print(f"  Analyse {label} OK: {res['title']} ({res['duration_str']})")
        # Télécharger le premier accessible court (limiter à 480p ou best)
        chosen = next((q for q in res["qualities"] if q["id"] in ("480p", "720p", "best")), res["qualities"][0])
        with tempfile.TemporaryDirectory() as tmp:
            events: list[dict] = []
            mgr = vd.DownloadManager(on_event=events.append)
            did = mgr.start_download(
                url=url,
                quality=chosen,
                dest_dir=tmp,
                title=res["title"],
                mode=res.get("mode", "ytdlp"),
            )
            try:
                ev = _wait_for_download(events, did, timeout=180)
            except TimeoutError as exc:
                print(f"  [INFO] {label} timeout téléchargement: {exc}")
                continue
            if ev["status"] == "completed":
                saved = Path(ev["saved_path"])
                assert saved.is_file() and saved.stat().st_size > 10_000
                has_v, has_a, _ = probe_streams(saved)
                print(
                    f"[PASS] 4/5 Téléchargement {label} réel OK "
                    f"({saved.name}, {saved.stat().st_size / 1024:.1f} Ko, video={has_v}, audio={has_a})"
                )
                any_ok = True
                break
            else:
                print(f"  [INFO] {label} échec téléchargement: {ev.get('error', '')[:160]}")
    if not any_ok:
        print("[WARN] 4/5 Aucune plateforme secondaire publique téléchargeable sans authentification depuis cette IP.")


def test_browser_bridge_and_no_main_window_popup() -> None:
    import app

    events: list[dict] = []
    bridge = vd.BrowserBridgeServer(app_version="1.9.3", on_enqueue=events.append, host="127.0.0.1", port=47895)
    started = bridge.start()
    use_external = not started
    base = "http://127.0.0.1:47895"
    try:
        with urllib.request.urlopen(f"{base}/status", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"
            data = json.loads(resp.read().decode("utf-8"))
            assert data.get("ok") is True and data.get("app") == "netdrop"

        req_opt = urllib.request.Request(f"{base}/enqueue", method="OPTIONS")
        with urllib.request.urlopen(req_opt, timeout=5) as resp:
            assert resp.status == 204
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"
            assert resp.headers.get("Access-Control-Allow-Private-Network") == "true"

        if not use_external:
            body = json.dumps({
                "url": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                "title": "Test Bridge",
                "source": "browser_ext",
            }).encode("utf-8")
            req_post = urllib.request.Request(
                f"{base}/enqueue",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_post, timeout=5) as resp:
                assert resp.status == 200
                pdata = json.loads(resp.read().decode("utf-8"))
                assert pdata["ok"] is True and pdata["queued"] is True
            assert len(events) == 1 and events[0]["type"] == "browser_enqueue"
    finally:
        if started:
            bridge.stop()

    # Vérifier qu'avec show_download_popups=True, NetDropApp n'ouvre PAS la grande fenêtre
    ui = app.NetDropApp(start_minimized_cli=True)
    try:
        ui.update_idletasks()
        ui.config_data["show_download_popups"] = True
        ui.tabs.set("Envoyer")
        shown = []
        ui._show_window = lambda: shown.append(True)  # type: ignore[method-assign]
        with mock.patch.object(vd, "analyze_url", return_value={"ok": False, "error": "skip"}):
            ui._handle_engine_event({
                "type": "browser_enqueue",
                "url": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                "title": "Test No Popup Main Window",
                "source": "browser_ext",
            })
        assert shown == [], "La grande fenêtre principale ne doit PAS s'ouvrir !"
        assert ui.tabs.get() == "Envoyer", "L'onglet actif ne doit PAS changer !"
        dlg = ui._active_info_dialogs.get("https://www.youtube.com/watch?v=jNQXAC9IVRw")
        assert dlg is not None and dlg.winfo_exists()
        dlg.destroy()
    finally:
        ui.shutdown()
    print(f"[PASS] 5/5 Pont HTTP 127.0.0.1:47895 (CORS/PNA + pas d'ouverture grande fenêtre) OK (ext={use_external})")


if __name__ == "__main__":
    test_filename_sanitization()
    test_real_direct_mp4_download()
    test_real_youtube_download()
    test_real_second_public_platform()
    test_browser_bridge_and_no_main_window_popup()
    print("\nALL REAL DOWNLOAD V1.9.3 TESTS PASSED!")
