"""Tests NetDrop v1.9.8 :
1. Gestion du faux positif 'This video is DRM protected' dans video_downloader.py :
   - Détection (is_drm_protected_error / is_youtube_retryable_error).
   - Aucun profil 'tv' ni 'tv_embedded' dans YOUTUBE_PLAYER_CLIENT_PROFILES.
   - Reprise automatique sur le client suivant après vidage cache + suppression des .part.
   - Message français clair si tous les clients renvoient un vrai DRM.
2. Détection du runtime JavaScript + remote_components=['ejs:github'] (API Python et CLI).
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


def test_drm_profiles_and_detection() -> None:
    err_drm = "ERROR: [youtube] QGEIi6J6Qfc: This video is DRM protected"
    assert vd.is_drm_protected_error(err_drm) is True
    assert vd.is_youtube_retryable_error(err_drm) is True
    assert vd.format_ytdlp_error(err_drm) == "Cette vidéo est protégée par DRM et ne peut pas être téléchargée."

    # Aucun profil ne doit activer 'tv' ni 'tv_embedded'
    assert vd.YOUTUBE_PLAYER_CLIENT_PROFILES == [
        ["web_embedded", "default", "-tv", "-tv_downgraded"],
        ["web"],
        ["web_safari"],
        ["mweb"],
    ]
    for profile in vd.YOUTUBE_PLAYER_CLIENT_PROFILES:
        assert "tv" not in profile, f"Profil contient 'tv': {profile}"
        assert "tv_embedded" not in profile, f"Profil contient 'tv_embedded': {profile}"
    print("[PASS] 1/4 Détection DRM + message FR + profils sans tv/tv_embedded OK")


def test_drm_false_positive_recovery() -> None:
    err_drm = "ERROR: [youtube] QGEIi6J6Qfc: This video is DRM protected"
    seen_clients: list[list[str]] = []
    cache_removes: list[int] = []
    part_exists_on_retry: list[bool] = []

    class FakeCache:
        def remove(self):
            cache_removes.append(1)

    class FakeYoutubeDLDrm:
        def __init__(self, opts):
            self.opts = opts
            self.cache = FakeCache()
            clients = ((opts.get("extractor_args") or {}).get("youtube") or {}).get("player_client") or []
            seen_clients.append(list(clients))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            stage_dir = Path(self.opts["outtmpl"]).parent
            part_file = stage_dir / "drm_stuck.mp4.part"
            if len(seen_clients) > 1:
                part_exists_on_retry.append(part_file.exists())
            if len(seen_clients) == 1:
                part_file.write_bytes(b"partial")
                raise RuntimeError(err_drm)
            final_f = stage_dir / "recovered_drm.mp4"
            final_f.write_bytes(b"\x00" * 32768)
            return {"title": "Recovered DRM", "requested_downloads": [{"filepath": str(final_f)}]}

    fake_mod = type("FakeYtDlpDrm", (), {"YoutubeDL": FakeYoutubeDLDrm})
    events: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        mgr = vd.DownloadManager(on_event=events.append)
        with mock.patch.object(vd, "find_external_ytdlp", return_value=None), \
             mock.patch.object(mgr, "_try_fast_youtube_direct_download", return_value=None), \
             mock.patch.object(vd, "_clear_ytdlp_cache", side_effect=lambda ydl=None: (ydl.cache.remove() if ydl else cache_removes.append(1))), \
             mock.patch.object(vd, "ensure_universal_mp4", side_effect=lambda src, st, emit_status=None: src), \
             mock.patch.dict(sys.modules, {"yt_dlp": fake_mod}):
            did = mgr.start_download(
                url="https://www.youtube.com/watch?v=QGEIi6J6Qfc",
                quality=vd.default_quality_options()[0],
                dest_dir=tmp,
                title="DRM Retry Demo",
                mode="ytdlp",
            )
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if any(e.get("download_id") == did and e.get("status") in ("completed", "error") for e in events):
                    break
                time.sleep(0.05)

    assert any(e.get("status") == "completed" for e in events), f"Attendu completed: {events[-3:]}"
    assert seen_clients == [
        ["web_embedded", "default", "-tv", "-tv_downgraded"],
        ["web"],
    ], f"Séquence inattendue: {seen_clients}"
    assert len(cache_removes) >= 2, f"Cache non vidé sur DRM: {cache_removes}"
    assert part_exists_on_retry == [False], f".part non supprimé avant retry: {part_exists_on_retry}"
    print("[PASS] 2/4 Récupération faux positif DRM (cache vidé + .part supprimé + retry client #2) OK")


def test_real_drm_french_error_message() -> None:
    err_drm = "ERROR: [youtube] REALDRM1234: This video is DRM protected"
    seen_clients: list[list[str]] = []

    class FakeYoutubeDLAllDrm:
        def __init__(self, opts):
            self.opts = opts
            self.cache = type("C", (), {"remove": lambda s: None})()
            clients = ((opts.get("extractor_args") or {}).get("youtube") or {}).get("player_client") or []
            seen_clients.append(list(clients))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            raise RuntimeError(err_drm)

    fake_mod = type("FakeYtDlpAllDrm", (), {"YoutubeDL": FakeYoutubeDLAllDrm})
    events: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        mgr = vd.DownloadManager(on_event=events.append)
        with mock.patch.object(vd, "find_external_ytdlp", return_value=None), \
             mock.patch.object(mgr, "_try_fast_youtube_direct_download", return_value=None), \
             mock.patch.object(vd, "_clear_ytdlp_cache"), \
             mock.patch.dict(sys.modules, {"yt_dlp": fake_mod}):
            did = mgr.start_download(
                url="https://www.youtube.com/watch?v=REALDRM1234",
                quality=vd.default_quality_options()[0],
                dest_dir=tmp,
                title="Real DRM Demo",
                mode="ytdlp",
            )
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if any(e.get("download_id") == did and e.get("status") in ("completed", "error") for e in events):
                    break
                time.sleep(0.05)

    errs = [e for e in events if e.get("status") == "error"]
    assert errs, f"Attendu error, reçu: {events[-3:]}"
    assert seen_clients == vd.YOUTUBE_PLAYER_CLIENT_PROFILES
    assert errs[-1]["error"] == "Cette vidéo est protégée par DRM et ne peut pas être téléchargée."
    assert errs[-1]["segments"][0]["status"] == "Erreur : Vidéo protégée par DRM"
    print("[PASS] 3/4 Vrai DRM sur 4 profils => message français exact + statut segment OK")


def test_js_runtime_detection_and_wiring() -> None:
    fake_rt = {"node": {"path": r"C:\Program Files\nodejs\node.exe"}}
    with mock.patch.object(vd, "_detect_js_runtimes", return_value=fake_rt):
        opts = vd._apply_js_runtime_to_ydl_opts({})
        assert opts["js_runtimes"] == fake_rt
        assert opts["remote_components"] == ["ejs:github"]

        cmd = vd._apply_js_runtime_to_cli_cmd(["yt-dlp"])
        assert "--js-runtimes" in cmd
        assert r"node:C:\Program Files\nodejs\node.exe" in cmd
        assert "--remote-components" in cmd
        assert "ejs:github" in cmd

    # Vérifie que la détection réelle trouve au moins node sur cette machine ou retourne un dict propre
    detected = vd._detect_js_runtimes()
    assert isinstance(detected, dict)
    print(f"[PASS] 4/4 JS runtime wiring OK (détecté localement: {list(detected.keys())})")


if __name__ == "__main__":
    test_drm_profiles_and_detection()
    test_drm_false_positive_recovery()
    test_real_drm_french_error_message()
    test_js_runtime_detection_and_wiring()
    print("\nALL V1.9.8 DRM & JS RUNTIME TESTS PASSED!")
