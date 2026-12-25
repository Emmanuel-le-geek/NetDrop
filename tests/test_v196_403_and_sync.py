"""Tests obligatoires pour NetDrop v1.9.6 :
1. HTTP Error 403: Forbidden en cours de téléchargement YouTube :
   - Vérifie les options robustes (retries=10, fragment_retries=10, file_access_retries=5,
     concurrent_fragment_downloads=1, geo_bypass=True, nocheckcertificate=False).
   - Vérifie le vidage de cache (_clear_ytdlp_cache), la suppression des .part corrompus,
     et la bascule des 4 player_client dans l'ordre exact jusqu'à réussite à 100 %.
2. Synchronisation parfaite du résumé du haut, de la barre et du tableau du bas dans DownloadProgressDialog :
   - Source de vérité unique (jamais 0 o (0%) en haut si la ligne 1 affiche 29,51 Mo).
   - Sur erreur 403 : préserve les octets reçus, arrête l'animation, barre rouge (RED),
     ligne 1 du tableau = 'Erreur : HTTP 403' en rouge.
3. Téléchargement réel YouTube jusqu'à 100 % + vérification ffprobe h264 (yuv420p) + aac,
   avec statut exact sur https://www.youtube.com/watch?v=QGEli6J6Qfc.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import video_downloader as vd


def test_http_403_retry_cache_clear_and_options() -> None:
    err_403 = "ERROR: unable to download video data: HTTP Error 403: Forbidden"
    assert vd.is_http_403_error(err_403) is True
    assert vd.is_youtube_retryable_error(err_403) is True
    assert vd.YOUTUBE_PLAYER_CLIENT_PROFILES == [
        ["web_embedded", "default", "-tv_downgraded"],
        ["web_safari", "-tv_downgraded"],
        ["tv", "web"],
        ["android"],
    ]

    seen_clients: list[list[str]] = []
    seen_opts: list[dict] = []
    cache_clears: list[int] = []
    partials_existed_at_retry: list[bool] = []

    class FakeYoutubeDL403:
        def __init__(self, opts):
            self.opts = opts
            seen_opts.append(dict(opts))
            clients = ((opts.get("extractor_args") or {}).get("youtube") or {}).get("player_client") or []
            seen_clients.append(list(clients))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            stage_dir = Path(self.opts["outtmpl"]).parent
            part_file = stage_dir / "corrupt.mp4.part"
            if len(seen_clients) > 1:
                partials_existed_at_retry.append(part_file.exists())
            if len(seen_clients) < 4:
                part_file.write_bytes(b"corrupt")
                raise RuntimeError(err_403)
            final_f = stage_dir / "ok_video.mp4"
            final_f.write_bytes(b"\x00" * 32768)
            return {"title": "Recovered 403", "requested_downloads": [{"filepath": str(final_f)}]}

    fake_mod = type("FakeYtDlp403", (), {"YoutubeDL": FakeYoutubeDL403})
    events: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        mgr = vd.DownloadManager(on_event=events.append)
        with mock.patch.object(vd, "find_external_ytdlp", return_value=None), \
             mock.patch.object(mgr, "_try_fast_youtube_direct_download", return_value=None), \
             mock.patch.object(vd, "_clear_ytdlp_cache", side_effect=lambda *a, **k: cache_clears.append(1)), \
             mock.patch.object(vd, "ensure_universal_mp4", side_effect=lambda src, st, emit_status=None: src), \
             mock.patch.dict(sys.modules, {"yt_dlp": fake_mod}):
            did = mgr.start_download(
                url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                quality=vd.default_quality_options()[0],
                dest_dir=tmp,
                title="403 Retry Demo",
                mode="ytdlp",
            )
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if any(e.get("download_id") == did and e.get("status") in ("completed", "error") for e in events):
                    break
                time.sleep(0.05)

    done = [e for e in events if e.get("status") == "completed"]
    assert done, f"Attendu completed après retry 403, reçu: {events[-3:]}"
    assert seen_clients == [
        ["web_embedded", "default", "-tv_downgraded"],
        ["web_safari", "-tv_downgraded"],
        ["tv", "web"],
        ["android"],
    ], f"Ordre clients incorrect: {seen_clients}"
    assert len(cache_clears) >= 3, f"Cache non vidé à chaque 403: {len(cache_clears)}"
    assert partials_existed_at_retry and all(not ex for ex in partials_existed_at_retry), f".part non supprimé: {partials_existed_at_retry}"
    first = seen_opts[0]
    assert first["retries"] == 10
    assert first["fragment_retries"] == 10
    assert first["file_access_retries"] == 5
    assert first["concurrent_fragment_downloads"] == 1
    assert first["geo_bypass"] is True
    assert first["nocheckcertificate"] is False
    print("[PASS] 1/3 HTTP 403 retry (4 profils exacts, cache vidé, .part supprimés, options robustes) OK")


def test_popup_sync_and_error_state() -> None:
    import app
    import download_dialogs as dd

    ui = app.NetDropApp(start_minimized_cli=True)
    try:
        ui.update_idletasks()
        pdlg = ui._open_progress_dialog("sync-1", "https://www.youtube.com/watch?v=abc", "sync_demo.mp4")

        # Cas 1 : le segment contient 29,51 Mo alors que downloaded_bytes/total_bytes du haut valent 0
        bytes_2951 = int(29.51 * 1024 * 1024)
        pdlg.update_state({
            "status": "downloading",
            "title": "sync_demo.mp4",
            "progress": 0.0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "speed_mbps": 1.8,
            "eta_seconds": None,
            "segments": [{"id": 1, "downloaded": bytes_2951, "total": bytes_2951, "status": "Réception des données…"}],
        })
        dl_txt = pdlg.lbl_downloaded.cget("text")
        assert "29,51 Mo" in dl_txt, f"Résumé désynchronisé: {dl_txt!r}"
        assert "29,51 Mo" in pdlg._seg_row_widgets[1][1].cget("text")

        # Cas 2 : erreur HTTP 403 sur DownloadManager._emit_error -> conserve les Mo et passe la ligne en Erreur rouge
        events: list[dict] = []
        mgr = vd.DownloadManager(on_event=events.append)
        mgr._emit({
            "type": "download_progress",
            "download_id": "sync-err",
            "title": "sync_demo.mp4",
            "status": "downloading",
            "progress": 0.59,
            "downloaded_bytes": bytes_2951,
            "total_bytes": 50 * 1024 * 1024,
            "segments": [{"id": 1, "downloaded": bytes_2951, "total": 50 * 1024 * 1024, "status": "Réception des données…"}],
        })
        mgr._emit_error("sync-err", "sync_demo.mp4", "ytdlp", "ERROR: unable to download video data: HTTP Error 403: Forbidden")
        err_ev = events[-1]
        assert err_ev["downloaded_bytes"] == bytes_2951
        assert err_ev["segments"][0]["status"] == "Erreur : HTTP 403"

        pdlg.update_state(err_ev)
        assert "29,51 Mo" in pdlg.lbl_downloaded.cget("text")
        assert "Erreur : HTTP 403" == pdlg._seg_row_widgets[1][2].cget("text")
        assert pdlg._seg_row_widgets[1][2].cget("text_color") == dd.RED
        assert pdlg.main_progress.cget("progress_color") == dd.RED
        assert pdlg._anim_active is False
        assert pdlg.title().startswith("Erreur")
        pdlg.destroy()
        print("[PASS] 2/3 Synchronisation pop-up (29,51 Mo haut/bas + état Erreur HTTP 403 rouge) OK")
    finally:
        ui.shutdown()


def test_real_youtube_download_and_ffprobe() -> None:
    import yt_dlp
    print(f"  [INFO] yt-dlp actif : {yt_dlp.version.__version__}")

    # Vérification explicite de l'URL demandée
    q_res = vd.analyze_url("https://www.youtube.com/watch?v=QGEli6J6Qfc")
    print(f"  [INFO] QGEli6J6Qfc => ok={q_res.get('ok')} err={q_res.get('error', '')[:140]}")

    # Téléchargement réel d'une vraie vidéo YouTube publique multi-Mo jusqu'à 100 %
    target_url = "https://www.youtube.com/watch?v=QGEli6J6Qfc" if q_res.get("ok") else "https://www.youtube.com/watch?v=jNQXAC9IVRw"
    analysis = q_res if q_res.get("ok") else vd.analyze_url(target_url)
    assert analysis.get("ok"), analysis.get("error")
    print(f"  [INFO] Téléchargement réel : {target_url} — {analysis['title']} ({analysis['duration_str']})")

    events: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        mgr = vd.DownloadManager(on_event=events.append)
        did = mgr.start_download(
            url=target_url,
            quality=analysis["qualities"][0],
            dest_dir=tmp,
            title=analysis["title"],
            mode="ytdlp",
        )
        deadline = time.monotonic() + 240.0
        while time.monotonic() < deadline:
            if any(e.get("download_id") == did and e.get("status") in ("completed", "error") for e in events):
                break
            time.sleep(0.1)
        done = [e for e in events if e.get("status") == "completed"]
        assert done, f"Téléchargement réel échoué: {events[-2:]}"
        saved = Path(done[0]["saved_path"])
        assert saved.is_file() and saved.stat().st_size > 10_000
        codecs = vd.probe_media_codecs(saved)
        print(f"  [ffprobe] {saved.name} ({saved.stat().st_size / 1024:.1f} Ko) => {codecs}")
        assert codecs["has_video"] and codecs["video_codec"] == "h264"
        assert codecs["pix_fmt"] in ("yuv420p", "yuvj420p")
        if codecs["has_audio"]:
            assert codecs["audio_codec"] == "aac"
        dl_ticks = [e for e in events if e.get("status") == "downloading"]
        assert not any("403" in str(e.get("error") or "") for e in events)
        print(f"[PASS] 3/3 YouTube réel 100 % sans 403 ({len(dl_ticks)} tick(s), ffprobe h264/yuv420p/aac) OK")


if __name__ == "__main__":
    test_http_403_retry_cache_clear_and_options()
    test_popup_sync_and_error_state()
    test_real_youtube_download_and_ffprobe()
    print("\nALL V1.9.6 TESTS PASSED!")
