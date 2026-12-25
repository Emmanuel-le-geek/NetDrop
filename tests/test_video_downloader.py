"""Tests automatisés pour video_downloader.py et l'onglet 'Télécharger' de NetDrop."""

from __future__ import annotations

import hashlib
import http.server
import os
import re
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import video_downloader as vd


class _RangeHTTPHandler(http.server.BaseHTTPRequestHandler):
    payload: bytes = b""
    allow_range: bool = True
    filename: str = "sample_test.bin"
    range_requests_seen: int = 0

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _send_headers(self, status: int, content_len: int, content_range: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(content_len))
        self.send_header("Content-Disposition", f'attachment; filename="{self.filename}"')
        if self.allow_range:
            self.send_header("Accept-Ranges", "bytes")
        else:
            self.send_header("Accept-Ranges", "none")
        if content_range:
            self.send_header("Content-Range", content_range)
        self.end_headers()

    def do_HEAD(self) -> None:
        self._send_headers(200, len(self.payload))

    def do_GET(self) -> None:
        range_hdr = self.headers.get("Range")
        total = len(self.payload)
        if self.allow_range and range_hdr:
            m = re.match(r"bytes=(\d+)-(\d*)", range_hdr.strip())
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else (total - 1)
                end = min(end, total - 1)
                chunk = self.payload[start : end + 1]
                type(self).range_requests_seen += 1
                self._send_headers(206, len(chunk), content_range=f"bytes {start}-{end}/{total}")
                self.wfile.write(chunk)
                return

        self._send_headers(200, total)
        self.wfile.write(self.payload)


class _ThreadedTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _wait_for_terminal_event(events: list[dict], download_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for ev in list(events):
            if ev.get("download_id") == download_id and ev.get("status") in ("completed", "error", "cancelled"):
                return ev
        time.sleep(0.05)
    raise AssertionError(f"Timeout en attendant la fin de {download_id}")


def test_tools_detection() -> None:
    ff = vd.find_ffmpeg()
    ver = vd.get_ytdlp_version()
    assert ver and ver != "inconnue", f"Version yt-dlp invalide: {ver}"
    print(f"[OK] yt-dlp={ver}, ffmpeg={ff or 'absent'}")


def test_analyze_url_mocked_ytdlp() -> None:
    fake_info = {
        "title": "Demo 4K Video",
        "duration": 185,
        "uploader": "TestChannel",
        "extractor_key": "Youtube",
        "formats": [
            {"vcodec": "avc1", "height": 2160, "filesize": 500_000_000},
            {"vcodec": "avc1", "height": 1080, "filesize": 150_000_000},
            {"vcodec": "avc1", "height": 720, "filesize": 80_000_000},
            {"vcodec": "avc1", "height": 480, "filesize": 40_000_000},
            {"vcodec": "none", "acodec": "mp4a", "height": None},
        ],
    }
    with mock.patch.object(vd, "_extract_ytdlp_info", return_value=fake_info):
        res = vd.analyze_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert res["ok"] is True
    assert res["mode"] == "ytdlp"
    assert res["title"] == "Demo 4K Video"
    assert res["duration_str"] == "03:05"
    labels = [q["label"] for q in res["qualities"]]
    assert "Meilleure qualité (MP4 H.264)" in labels
    assert "4K (2160p MP4 H.264)" in labels
    assert "1080p MP4 (H.264)" in labels
    assert "720p MP4 (H.264)" in labels
    assert "480p MP4 (H.264)" in labels
    assert "Audio MP3 (320 kbps)" in labels
    print("[OK] analyze_url (yt-dlp mocked 4K/1080p/720p/480p/MP3)")


def test_direct_multi_conn_and_resume() -> None:
    payload = os.urandom(6 * 1024 * 1024 + 137)  # ~6 MiB (> 2 MiB threshold)
    expected_sha = hashlib.sha256(payload).hexdigest()

    handler_cls = type("RangeHandlerTest", (_RangeHTTPHandler,), {
        "payload": payload,
        "allow_range": True,
        "filename": "video_6mb.mp4",
        "range_requests_seen": 0,
    })
    server = _ThreadedTCPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{port}/video_6mb.mp4"
        analysis = vd.analyze_url(url)
        assert analysis["ok"] is True
        assert analysis["mode"] == "direct"
        assert analysis["supports_range"] is True
        assert analysis["filesize"] == len(payload)

        with tempfile.TemporaryDirectory() as tmp:
            events: list[dict] = []
            mgr = vd.DownloadManager(on_event=events.append)
            did = mgr.start_download(
                url=url,
                quality=analysis["qualities"][0],
                dest_dir=tmp,
                title=analysis["title"],
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": url,
                    "filename": "video_6mb.mp4",
                    "total_bytes": len(payload),
                    "supports_range": True,
                    "content_type": "application/octet-stream",
                },
            )
            term = _wait_for_terminal_event(events, did)
            assert term["status"] == "completed", f"Échec: {term}"
            saved = Path(term["saved_path"])
            assert saved.is_file()
            assert hashlib.sha256(saved.read_bytes()).hexdigest() == expected_sha
            assert handler_cls.range_requests_seen >= 2, "Doit utiliser plusieurs connexions Range"
            # Vérifie que le dossier temporaire .netdrop_dl_* est bien nettoyé
            assert not any(p.name.startswith(".netdrop_dl_") for p in Path(tmp).iterdir())
            saved.unlink()

            # Test de reprise (resume) depuis un segment partiel préexistant
            key_hash = hashlib.sha1(f"{url}|{Path(tmp).resolve()}|video_6mb.mp4".encode("utf-8")).hexdigest()[:12]
            resume_dir = Path(tmp) / f".netdrop_dl_{key_hash}"
            resume_dir.mkdir(parents=True, exist_ok=True)
            num_workers = min(vd.MAX_CONNECTIONS, max(2, len(payload) // (1024 * 1024)))
            seg_size = len(payload) // num_workers
            # Pré-remplir le segment 0 en entier et la moitié du segment 1
            (resume_dir / "meta.json").write_text(
                f'{{"url": "{url}", "total_bytes": {len(payload)}, "num_workers": {num_workers}, "filename": "video_6mb.mp4"}}',
                encoding="utf-8",
            )
            (resume_dir / "part.0").write_bytes(payload[:seg_size])
            half = seg_size // 2
            (resume_dir / "part.1").write_bytes(payload[seg_size : seg_size + half])

            events2: list[dict] = []
            mgr2 = vd.DownloadManager(on_event=events2.append)
            did2 = mgr2.start_download(
                url=url,
                quality=analysis["qualities"][0],
                dest_dir=tmp,
                title="video_6mb.mp4",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": url,
                    "filename": "video_6mb.mp4",
                    "total_bytes": len(payload),
                    "supports_range": True,
                    "content_type": "application/octet-stream",
                },
            )
            term2 = _wait_for_terminal_event(events2, did2)
            assert term2["status"] == "completed", f"Reprise échouée: {term2}"
            saved2 = Path(term2["saved_path"])
            assert hashlib.sha256(saved2.read_bytes()).hexdigest() == expected_sha
            assert not resume_dir.exists()
            print(f"[OK] direct multi-connexions ({handler_cls.range_requests_seen} Range reqs) + reprise SHA-256 validés")
    finally:
        server.shutdown()
        server.server_close()


def test_direct_single_stream_fallback() -> None:
    payload = os.urandom(512 * 1024 + 91)
    expected_sha = hashlib.sha256(payload).hexdigest()

    handler_cls = type("SingleHandlerTest", (_RangeHTTPHandler,), {
        "payload": payload,
        "allow_range": False,
        "filename": "archive_test.zip",
    })
    server = _ThreadedTCPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{port}/archive_test.zip"
        with tempfile.TemporaryDirectory() as tmp:
            events: list[dict] = []
            mgr = vd.DownloadManager(on_event=events.append)
            did = mgr.start_download(url=url, quality={"id": "direct"}, dest_dir=tmp, mode="direct")
            term = _wait_for_terminal_event(events, did)
            assert term["status"] == "completed", f"Single stream échoué: {term}"
            saved = Path(term["saved_path"])
            assert saved.name == "archive_test.zip"
            assert hashlib.sha256(saved.read_bytes()).hexdigest() == expected_sha
            print("[OK] fallback HTTP mono-flux validé")
    finally:
        server.shutdown()
        server.server_close()


def test_ui_download_tab_smoke() -> None:
    import app

    with tempfile.TemporaryDirectory() as tmp:
        fake_file = Path(tmp) / "clip_telecharge.mp4"
        fake_file.write_bytes(b"video-bytes-demo")

        ui = app.NetDropApp(start_minimized_cli=True)
        try:
            ui.update_idletasks()
            # Vérifier la présence de l'onglet et des widgets clés
            assert hasattr(ui, "tab_download")
            assert hasattr(ui, "entry_dl_url")
            assert hasattr(ui, "btn_dl_analyze")
            assert hasattr(ui, "btn_dl_start")
            assert hasattr(ui, "btn_update_ytdlp")
            assert hasattr(ui, "menu_dl_quality")

            # Simuler la progression puis fin d'un téléchargement dans DownloadCard
            ui._handle_engine_event({
                "type": "download_progress",
                "download_id": "dl-smoke-1",
                "title": "clip_telecharge.mp4",
                "status": "downloading",
                "progress": 0.5,
                "downloaded_bytes": 8,
                "total_bytes": 16,
                "speed_mbps": 4.2,
                "eta_seconds": 1.0,
                "mode": "direct_multi",
            })
            assert "dl-smoke-1" in ui.download_cards

            ui._handle_engine_event({
                "type": "download_progress",
                "download_id": "dl-smoke-1",
                "title": "clip_telecharge.mp4",
                "status": "completed",
                "progress": 1.0,
                "downloaded_bytes": 16,
                "total_bytes": 16,
                "saved_path": str(fake_file),
                "mode": "direct_multi",
            })
            ui.update_idletasks()

            card = ui.download_cards["dl-smoke-1"]
            assert card.saved_path == str(fake_file)

            # Tester "Envoyer vers un appareil" -> onglet Envoyer
            ui._dl_send_to_pc(str(fake_file))
            assert str(fake_file.resolve()) in ui.selected_paths
            assert ui.tabs.get() == "Envoyer"

            # Tester "Téléphone" -> onglet Téléphone
            ui._dl_send_to_phone(str(fake_file))
            assert str(fake_file.resolve()) in ui.phone_selected_paths
            assert ui.tabs.get() == "Téléphone"

            print("[OK] Smoke test UI onglet 'Télécharger' + envoi PC/Téléphone validé")
        finally:
            ui.shutdown()


if __name__ == "__main__":
    test_tools_detection()
    test_analyze_url_mocked_ytdlp()
    test_direct_multi_conn_and_resume()
    test_direct_single_stream_fallback()
    test_ui_download_tab_smoke()
    print("[PASS] Tous les tests video_downloader & onglet Télécharger sont passés.")
