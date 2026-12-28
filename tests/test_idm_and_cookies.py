"""Tests pour les cookies YouTube anti-bot, le retry player_client,
la pause/reprise/limiteur/segments et les 2 pop-ups IDM de NetDrop v1.9.0.
"""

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


class _SlowRangeHandler(http.server.BaseHTTPRequestHandler):
    payload: bytes = b""
    delay_per_chunk: float = 0.0

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _headers(self, status: int, length: int, crange: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", 'attachment; filename="idm_test.bin"')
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
                e = int(m.group(2)) if m.group(2) else total - 1
                e = min(e, total - 1)
                data = self.payload[s : e + 1]
                self._headers(206, len(data), f"bytes {s}-{e}/{total}")
                step = 64 * 1024
                for off in range(0, len(data), step):
                    try:
                        self.wfile.write(data[off : off + step])
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        return
                    if self.delay_per_chunk > 0:
                        time.sleep(self.delay_per_chunk)
                return
        self._headers(200, total)
        self.wfile.write(self.payload)


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def test_youtube_cookies_and_bot_errors() -> None:
    bot_msg = "ERROR: [youtube] xyz: Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies"
    assert vd.is_youtube_bot_error(bot_msg) is True
    friendly_bot = vd.format_ytdlp_error(bot_msg, cookies_mode="none")
    assert "Cookies de session" in friendly_bot and "cookies.txt" in friendly_bot

    lock_msg = "Could not copy Chrome cookie database. Permission denied."
    assert vd.is_cookie_db_locked_error(lock_msg) is True
    friendly_lock = vd.format_ytdlp_error(lock_msg, cookies_mode="chrome")
    assert "Chrome" in friendly_lock and "verrouillée" in friendly_lock and "cookies.txt" in friendly_lock

    with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as tf:
        tf.write(b"# Netscape HTTP Cookie File\n")
        cookie_path = tf.name
    try:
        opts_b = vd._apply_cookies_to_ydl_opts({}, "edge", "", alt_clients=False)
        assert opts_b["cookiesfrombrowser"] == ("edge",)

        opts_f = vd._apply_cookies_to_ydl_opts({}, "file", cookie_path, alt_clients=True)
        assert opts_f["cookiefile"] == cookie_path
        assert opts_f["extractor_args"] == {"youtube": {"player_client": ["web"]}}

        opts_p = vd._apply_cookies_to_ydl_opts({}, "none", "", player_clients=["android_vr"])
        assert opts_p["extractor_args"] == {"youtube": {"player_client": ["android_vr"]}}

        cmd_b = vd._apply_cookies_to_cli_cmd(["yt-dlp"], "firefox", "", alt_clients=True)
        assert "--cookies-from-browser" in cmd_b and "firefox" in cmd_b
        assert "--extractor-args" in cmd_b

        cmd_f = vd._apply_cookies_to_cli_cmd(["yt-dlp"], "file", cookie_path, alt_clients=False)
        assert "--cookies" in cmd_f and cookie_path in cmd_f
    finally:
        Path(cookie_path).unlink(missing_ok=True)

    # Test boucle de fallback 3 profils YouTube sur "The page needs to be reloaded." + anti-bot
    reload_msg = "ERROR: [youtube] xyz: The page needs to be reloaded."
    assert vd.is_youtube_reload_error(reload_msg) is True
    assert vd.is_youtube_retryable_error(reload_msg) is True
    friendly_reload = vd.format_ytdlp_error(reload_msg, cookies_mode="none")
    assert "moteur vidéo" in friendly_reload and "Paramètres" in friendly_reload and "Cookies de session" in friendly_reload
    assert "yt-dlp" not in friendly_reload.lower() and "ffmpeg" not in friendly_reload.lower()

    seen_profiles: list = []

    def _fake_extract(url, cookies_mode="none", cookies_file="", alt_clients=False, player_clients=None):
        seen_profiles.append(list(player_clients) if player_clients else None)
        if len(seen_profiles) == 1:
            raise RuntimeError(reload_msg)
        if len(seen_profiles) == 2:
            raise RuntimeError(bot_msg)
        return {
            "title": "Recovered Video",
            "duration": 60,
            "extractor_key": "Youtube",
            "formats": [{"vcodec": "avc1", "height": 1080}],
        }

    with mock.patch.object(vd, "_extract_ytdlp_info", side_effect=_fake_extract):
        res = vd.analyze_url("https://www.youtube.com/watch?v=abc", cookies_mode="none")
    assert res["ok"] is True
    assert res["title"] == "Recovered Video"
    assert seen_profiles == [
        ["web_embedded", "default", "-tv", "-tv_downgraded"],
        ["web"],
        ["web_safari"],
    ], f"Séquence fallback inattendue: {seen_profiles}"

    # Vérifier le repli format='best' sur 'Requested format is not available'
    fmt_err = "ERROR: [youtube] xyz: Requested format is not available. Use --list-formats for a list of available formats"
    assert vd.is_format_unavailable_error(fmt_err) is True
    assert vd.is_youtube_retryable_error(fmt_err) is True

    # Vérifier cookies_profile dans _apply_cookies_to_ydl_opts / _apply_cookies_to_cli_cmd
    opts_prof = vd._apply_cookies_to_ydl_opts({}, "chrome", "", cookies_profile="/tmp/fake_profile")
    assert opts_prof["cookiesfrombrowser"] == ("chrome", "/tmp/fake_profile")
    cmd_prof = vd._apply_cookies_to_cli_cmd(["yt-dlp"], "chrome", "", cookies_profile="/tmp/fake_profile")
    assert "chrome:/tmp/fake_profile" in cmd_prof

    # Vérifier _try_copy_chromium_cookies_profile (cas copiable + cas absent + cas verrouillé)
    import shutil
    with tempfile.TemporaryDirectory() as fake_ud:
        ud_path = Path(fake_ud)
        ck_path = ud_path / "Default" / "Network" / "Cookies"
        ck_path.parent.mkdir(parents=True, exist_ok=True)
        ck_path.write_bytes(b"SQLITE_FAKE_COOKIES")
        (ud_path / "Local State").write_text('{"os_crypt":{}}', encoding="utf-8")

        with mock.patch.object(vd, "_find_chromium_user_data_dir", return_value=ud_path):
            copied = vd._try_copy_chromium_cookies_profile("chrome")
            assert copied is not None and copied.is_dir()
            assert (copied / "Default" / "Network" / "Cookies").read_bytes() == b"SQLITE_FAKE_COOKIES"
            assert (copied / "Local State").is_file()
            shutil.rmtree(copied, ignore_errors=True)

            # Simuler un verrouillage PermissionError sur Windows
            with mock.patch.object(vd.shutil, "copy2", side_effect=PermissionError("locked")):
                assert vd._try_copy_chromium_cookies_profile("chrome") is None

        # Cas dossier inexistant
        with mock.patch.object(vd, "_find_chromium_user_data_dir", return_value=None):
            assert vd._try_copy_chromium_cookies_profile("chrome") is None

    print("[PASS] YouTube cookies, DB lock copy fallback, format='best' & 3-tier player_client fallback OK")


def test_pause_resume_queue_segments_and_limiter() -> None:
    payload = os.urandom(4 * 1024 * 1024 + 321)  # ~4 MiB (> 2 MiB)
    expected_sha = hashlib.sha256(payload).hexdigest()

    handler_cls = type("SlowRangeTest", (_SlowRangeHandler,), {
        "payload": payload,
        "delay_per_chunk": 0.015,
    })
    server = _ThreadedHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{port}/idm_test.bin"
        with tempfile.TemporaryDirectory() as tmp:
            events: list[dict] = []
            mgr = vd.DownloadManager(on_event=events.append)

            # 1) Test file d'attente ("Plus tard")
            q_did = mgr.queue_download(
                url=url,
                quality={"id": "direct"},
                dest_dir=tmp,
                title="queued_item.bin",
                mode="direct",
                custom_filename="queued_item.bin",
                category="Autres",
            )
            assert any(e.get("download_id") == q_did and e.get("status") == "queued" for e in events)

            # 2) Test démarrage, segments, pause, puis reprise jusqu'à SHA-256 complet
            direct_info = {
                "ok": True,
                "url": url,
                "filename": "idm_test.bin",
                "total_bytes": len(payload),
                "supports_range": True,
                "content_type": "application/octet-stream",
            }
            did = mgr.start_download(
                url=url,
                quality={"id": "direct"},
                dest_dir=tmp,
                title="idm_test.bin",
                mode="direct",
                direct_info=direct_info,
                custom_filename="idm_test.bin",
                rate_limit_bps=2 * 1024 * 1024,
            )
            # Attendre au moins un événement downloading avec segments
            deadline = time.monotonic() + 8.0
            saw_segments = False
            while time.monotonic() < deadline:
                for ev in list(events):
                    if ev.get("download_id") == did and ev.get("status") == "downloading" and ev.get("segments"):
                        saw_segments = True
                        assert ev.get("can_resume") is True
                        break
                if saw_segments:
                    break
                time.sleep(0.05)
            assert saw_segments, "Aucun événement de segments reçu"

            # Pause!
            mgr.pause_download(did)
            deadline = time.monotonic() + 8.0
            paused_ok = False
            while time.monotonic() < deadline:
                if any(e.get("download_id") == did and e.get("status") == "paused" for e in list(events)):
                    paused_ok = True
                    break
                time.sleep(0.05)
            assert paused_ok, "Événement paused non reçu"

            # Vérifier que les fichiers de reprise (.ndpart / .ndpart.json ou .netdrop_dl_) ont été conservés
            assert any(
                p.name.endswith(".ndpart") or p.name.endswith(".ndpart.json") or p.name.startswith(".netdrop_dl_")
                for p in Path(tmp).iterdir()
            ), "Fichiers de reprise supprimés en pause !"

            # Retirer limite et reprendre!
            mgr.set_rate_limit(did, 0)
            assert mgr.resume_download(did) is True
            deadline = time.monotonic() + 20.0
            done_ev = None
            while time.monotonic() < deadline:
                for ev in list(events):
                    if ev.get("download_id") == did and ev.get("status") in ("completed", "error"):
                        done_ev = ev
                        break
                if done_ev is not None:
                    break
                time.sleep(0.05)
            assert done_ev is not None and done_ev["status"] == "completed", f"Reprise échouée: {done_ev}"
            saved = Path(done_ev["saved_path"])
            assert hashlib.sha256(saved.read_bytes()).hexdigest() == expected_sha
            print("[PASS] Queue ('Plus tard'), multi-segments, Pause/Reprendre, rate limiter & SHA-256 OK")
    finally:
        server.shutdown()
        server.server_close()


def test_idm_dialogs_and_app_wiring() -> None:
    import app
    import download_dialogs as dd

    ui = app.NetDropApp(start_minimized_cli=True)
    try:
        ui.update_idletasks()
        assert hasattr(ui, "menu_yt_cookies")
        assert hasattr(ui, "btn_cookies_help")
        assert hasattr(ui, "_dl_show_cookies_help")
        assert hasattr(ui, "chk_show_dl_popups")

        # Changement de cookies sauvegardé et transmis au DownloadManager
        ui._dl_on_cookies_changed("Firefox")
        assert ui.downloader.get_cookies_config()[0] == "firefox"
        ui._dl_on_cookies_changed("Aucun (Auto)")
        assert ui.downloader.get_cookies_config()[0] == "none"

        # Test DownloadInfoDialog
        info_dlg = dd.DownloadInfoDialog(
            master=ui,
            url="https://www.youtube.com/watch?v=demo123",
            default_dir=str(Path.home() / "Downloads"),
            qualities=vd.default_quality_options(),
            categories=list(dd.DEFAULT_CATEGORIES),
            category_paths={},
            initial_title="Demo Clip",
            initial_filesize=42 * 1024 * 1024,
        )
        info_dlg.update_idletasks()
        assert "42,00 Mo" in info_dlg.lbl_filesize.cget("text")
        info_dlg.apply_analysis({
            "ok": True,
            "mode": "ytdlp",
            "title": "Demo Analysed",
            "duration_str": "02:30",
            "filesize": 128 * 1024 * 1024,
            "qualities": vd.default_quality_options(),
        })
        assert "128,00 Mo" in info_dlg.lbl_filesize.cget("text")
        info_dlg.destroy()

        # Test DownloadProgressDialog (3 onglets, titre dynamique, Canvas segmenté, toggle détails)
        rate_calls: list[int] = []
        pdlg = dd.DownloadProgressDialog(
            master=ui,
            download_id="dl-ui-1",
            url="https://example.com/file.mp4",
            filename="file.mp4",
            peers=[{"id": "ND-1234", "name": "PC Bureau"}],
            on_pause=lambda _d: None,
            on_resume=lambda _d: None,
            on_cancel=lambda _d: None,
            on_rate_limit=lambda _d, bps: rate_calls.append(bps),
            on_open_file=lambda _p: None,
            on_open_folder=lambda _p: None,
            on_close=lambda _d: None,
        )
        pdlg.update_idletasks()
        pdlg.update_state({
            "status": "downloading",
            "title": "file.mp4",
            "progress": 0.45,
            "downloaded_bytes": 45 * 1024 * 1024,
            "total_bytes": 100 * 1024 * 1024,
            "speed_mbps": 5.2,
            "eta_seconds": 10.5,
            "can_resume": True,
            "segments": [
                {"id": 1, "downloaded": 25 * 1024 * 1024, "total": 50 * 1024 * 1024, "status": "Réception des données…"},
                {"id": 2, "downloaded": 20 * 1024 * 1024, "total": 50 * 1024 * 1024, "status": "Réception des données…"},
            ],
        })
        assert "45% • file.mp4" == pdlg.title()
        assert pdlg.lbl_resume.cget("text") == "Oui"
        assert len(pdlg._seg_row_widgets) == 2

        # Limiteur de vitesse
        pdlg.var_limit_enabled.set(True)
        pdlg.entry_limit_val.delete(0, "end")
        pdlg.entry_limit_val.insert(0, "2")
        pdlg.var_limit_unit.set("Mo/s")
        pdlg._apply_rate_limit()
        assert rate_calls[-1] == 2 * 1024 * 1024

        # Toggle Cacher / Afficher les détails
        pdlg._toggle_details()
        assert "Afficher" in pdlg.btn_toggle_details.cget("text")
        pdlg._toggle_details()
        assert "Cacher" in pdlg.btn_toggle_details.cget("text")

        # Options à l'achèvement
        pdlg.var_open_folder.set(True)
        opts = pdlg.get_completion_options()
        assert opts["open_folder"] is True
        pdlg.destroy()

        # browser_enqueue ouvre UNIQUEMENT DownloadInfoDialog (sans appeler _show_window ni changer d'onglet)
        ui.config_data["show_download_popups"] = True
        ui.tabs.set("Envoyer")
        show_called = []
        ui._show_window = lambda: show_called.append(True)  # type: ignore[method-assign]
        with mock.patch.object(vd, "analyze_url", return_value={"ok": False, "error": "skip"}):
            ui._handle_engine_event({
                "type": "browser_enqueue",
                "url": "https://vimeo.com/999888",
                "title": "Vimeo Test",
                "source": "browser_ext",
            })
        assert show_called == [], "Ne doit PAS restaurer la grande fenêtre principale !"
        assert ui.tabs.get() == "Envoyer", "Ne doit PAS changer l'onglet actif !"
        dlg_ref = ui._active_info_dialogs.get("https://vimeo.com/999888")
        assert dlg_ref is not None and dlg_ref.winfo_exists()
        assert str(dlg_ref.transient() or "") == "", "La pop-up doit être indépendante (transient=None)"
        dlg_ref.destroy()

        print("[PASS] Pop-ups IDM (Info + Progression 3 onglets + Canvas + Limiteur + Cookies UI) OK")
    finally:
        ui.shutdown()


if __name__ == "__main__":
    test_youtube_cookies_and_bot_errors()
    test_pause_resume_queue_segments_and_limiter()
    test_idm_dialogs_and_app_wiring()
    print("[PASS] Tous les tests v1.9.0 (cookies YouTube + pop-ups IDM) sont passés.")
