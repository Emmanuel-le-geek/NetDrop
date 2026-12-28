"""Tests de non-régression : masquage des badges techniques ffmpeg/yt-dlp et MAJ silencieuse."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import video_downloader as vd  # noqa: E402


def test_no_technical_badges_in_ui_sources() -> None:
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    dlg_src = (ROOT / "download_dialogs.py").read_text(encoding="utf-8")

    forbidden = (
        "lbl_ffmpeg_status",
        "btn_install_ffmpeg",
        "btn_update_ytdlp",
        "ffmpeg prêt",
        "ffmpeg absent",
        "Installer ffmpeg",
        "Mettre à jour yt-dlp",
        "yt-dlp {ver}",
        "(ffmpeg)",
    )
    for token in forbidden:
        assert token not in app_src, f"Terme technique interdit trouvé dans app.py : {token!r}"
        assert token not in dlg_src, f"Terme technique interdit trouvé dans download_dialogs.py : {token!r}"

    assert "Vérifier la mise à jour du moteur vidéo" in app_src
    assert "Moteur à jour" in app_src
    assert "Mise à jour installée" in app_src

    # Vérifier aussi que web-mobile ne contient aucune mention visible ffmpeg / yt-dlp
    for p in (ROOT / "web-mobile").glob("*"):
        if p.suffix in (".html", ".css", ".js"):
            txt = p.read_text(encoding="utf-8", errors="ignore").lower()
            assert "ffmpeg" not in txt, f"ffmpeg trouvé dans {p.name}"
            assert "yt-dlp" not in txt, f"yt-dlp trouvé dans {p.name}"
    print("[OK] Aucun badge ou libellé ffmpeg/yt-dlp visible dans l'interface PC/Android")


def test_format_ytdlp_error_sanitized() -> None:
    samples = [
        "",
        "ERROR: [youtube] xyz: The page needs to be reloaded.",
        "Sign in to confirm you're not a bot",
        "yt-dlp crashed while invoking ffmpeg muxer",
        "ERROR: yt_dlp internal error with FFmpeg",
    ]
    for s in samples:
        out = vd.format_ytdlp_error(s, cookies_mode="none", url="https://www.youtube.com/watch?v=abc")
        low = out.lower()
        assert "yt-dlp" not in low and "yt_dlp" not in low, f"Fuite yt-dlp : {out!r}"
        assert "ffmpeg" not in low, f"Fuite ffmpeg : {out!r}"
    print("[OK] format_ytdlp_error nettoie toutes les mentions yt-dlp / ffmpeg")


def test_silent_engine_update_interval() -> None:
    assert 3 * 24 * 3600 <= app.ENGINE_UPDATE_INTERVAL_SECONDS <= 7 * 24 * 3600

    class _FakeApp:
        def __init__(self, last_ts: float) -> None:
            self.config_data = {"last_engine_update_check": last_ts}

        _should_run_silent_engine_check = app.NetDropApp._should_run_silent_engine_check

    now = time.time()
    assert _FakeApp(0.0)._should_run_silent_engine_check() is True
    assert _FakeApp(now - 3600)._should_run_silent_engine_check() is False
    assert _FakeApp(now - app.ENGINE_UPDATE_INTERVAL_SECONDS - 10)._should_run_silent_engine_check() is True
    print("[OK] Intervalle de vérification silencieuse du moteur vidéo validé")


if __name__ == "__main__":
    test_no_technical_badges_in_ui_sources()
    test_format_ytdlp_error_sanitized()
    test_silent_engine_update_interval()
    print("\nALL DOWNLOADER UI CLEANUP TESTS PASSED!")
