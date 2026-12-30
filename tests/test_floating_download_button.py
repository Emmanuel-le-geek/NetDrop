"""Tests unitaires : bouton flottant Télécharger (YouTube/Shorts/TikTok/Facebook/Instagram/DIRECT & navigation SPA)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browser_view import (
    EmbeddedBrowserFrame,
    is_supported_video_page_url,
    resolve_floating_button_state,
    should_show_floating_download_button,
)


class TestFloatingDownloadButtonDetector(unittest.TestCase):
    def test_supported_video_pages_return_true(self) -> None:
        supported = (
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://m.youtube.com/watch?v=abc123&t=42s",
            "https://www.youtube.com/shorts/abc123XYZ",
            "https://youtu.be/dQw4w9WgXcQ",
            "https://www.tiktok.com/@creator/video/7345678901234567890",
            "https://vm.tiktok.com/ZM6abc123/",
            "https://www.facebook.com/reel/1894559398525465",
            "https://fb.watch/xyz123/",
            "https://www.facebook.com/user/videos/123456789",
            "https://www.facebook.com/watch/?v=987654321",
            "https://www.instagram.com/reel/Cxyz123/",
            "https://www.instagram.com/p/Cxyz123/",
        )
        for url in supported:
            with self.subTest(url=url):
                self.assertTrue(is_supported_video_page_url(url))
                self.assertTrue(should_show_floating_download_button(url, has_direct_stream=False))

    def test_direct_stream_always_shows_button(self) -> None:
        self.assertTrue(should_show_floating_download_button("https://example.org/player", has_direct_stream=True))

    def test_non_video_pages_return_false(self) -> None:
        unsupported = (
            "https://www.youtube.com/",
            "https://www.youtube.com/results?search_query=music",
            "https://www.youtube.com/watch",
            "https://www.youtube.com/shorts/",
            "https://web.whatsapp.com/",
            "https://www.google.com/",
            "about:blank",
            "",
        )
        for url in unsupported:
            with self.subTest(url=url):
                self.assertFalse(is_supported_video_page_url(url))
                self.assertFalse(should_show_floating_download_button(url, has_direct_stream=False))

    def test_spa_dismissal_is_scoped_to_current_video_and_click_uses_active_url(self) -> None:
        captured: list[dict[str, object]] = []
        fake = EmbeddedBrowserFrame.__new__(EmbeddedBrowserFrame)
        fake._active_tab_id = "tab_1"
        fake._float_dl_url = "https://www.youtube.com/watch?v=OLD"
        fake._tabs = {
            "tab_1": {
                "id": "tab_1",
                "url": "https://www.youtube.com/watch?v=VIDEO_A",
                "title": "Vidéo A - YouTube",
                "stream": None,
                "float_dismissed_url": "",
            }
        }
        fake._on_download_request = lambda payload: captured.append(dict(payload))
        fake._hide_floating_download_button = lambda: None  # type: ignore[method-assign]

        # Clic sur vidéo A
        EmbeddedBrowserFrame._on_floating_download_clicked(fake)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[-1]["url"], "https://www.youtube.com/watch?v=VIDEO_A")

        # Masquer sur vidéo A
        EmbeddedBrowserFrame._dismiss_floating_download_button(fake)
        self.assertEqual(fake._tabs["tab_1"]["float_dismissed_url"], "https://www.youtube.com/watch?v=VIDEO_A")

        # Navigation SPA vers vidéo B : le bouton redevient éligible et cible vidéo B
        fake._tabs["tab_1"]["url"] = "https://www.youtube.com/watch?v=VIDEO_B"
        fake._tabs["tab_1"]["title"] = "Vidéo B - YouTube"
        self.assertNotEqual(fake._tabs["tab_1"]["float_dismissed_url"], fake._tabs["tab_1"]["url"])
        EmbeddedBrowserFrame._on_floating_download_clicked(fake)
        self.assertEqual(captured[-1]["url"], "https://www.youtube.com/watch?v=VIDEO_B")

    def test_trusted_types_and_history_changed_source_invariants(self) -> None:
        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        self.assertIn("HistoryChanged", src)
        self.assertIn("SourceChanged", src)
        self.assertIn('tab["handlers"].append((cwv, "HistoryChanged", _on_history_changed))', src)
        self.assertNotIn("dlSpan.innerHTML", src)
        self.assertIn('document.createElementNS(SVG_NS, "svg")', src)
        self.assertIn("yt-navigate-start", src)
        self.assertIn("yt-navigate-finish", src)
        self.assertIn("set_native_float_overlay", src)
        self.assertIn("def _sync_floating_download_button(", src)
        self.assertIn("self._destroy_floating_download_button()", src)
        self.assertIn("Télécharger avec NetDrop", src)
        self.assertIn("rgba(15, 20, 30, 0.86)", src)
        self.assertIn("rgba(255, 255, 255, 0.22)", src)
        self.assertIn("netdrop_download_video", src)
        self.assertIn("#movie_player", src)
        self.assertIn("document.fullscreenElement", src)
        self.assertIn("--autoplay-policy=no-user-gesture-required", src)
        self.assertIn("PerformanceObserver", src)
        self.assertNotIn("window.fetch =", src)
        self.assertNotIn("XMLHttpRequest.prototype.open =", src)
        self.assertNotIn('fg_color="#2563EB", corner_radius=16', src)
        self.assertIn('self._send_all({"cmd": "set_native_float_overlay", "enabled": False})', src)
        self.assertIn("window.__ndNativeFloatOverlay = ", src)
        self.assertIn("def _on_host_focus_in(", src)

        adblock_src = (ROOT / "browser_adblock.py").read_text(encoding="utf-8")
        self.assertIn("function handleYouTubeAdIfShowing()", adblock_src)
        self.assertIn("function kickstartYouTubeSpaPlayback()", adblock_src)
        self.assertIn("ad-showing", adblock_src)

    def test_youtube_watch_plus_direct_stream_renders_exactly_one_button(self) -> None:
        yt_url = "https://www.youtube.com/watch?v=cHvK8MsQLcE"
        st_native = resolve_floating_button_state(yt_url, has_direct_stream=True, native_overlay=True)
        self.assertTrue(st_native["show_native"])
        self.assertFalse(st_native["show_dom"])
        self.assertEqual(st_native["active_count"], 1)
        self.assertEqual(st_native["target_url"], yt_url)

        st_dom = resolve_floating_button_state(yt_url, has_direct_stream=True, native_overlay=False)
        self.assertFalse(st_dom["show_native"])
        self.assertTrue(st_dom["show_dom"])
        self.assertEqual(st_dom["active_count"], 1)

        st_dismissed = resolve_floating_button_state(yt_url, has_direct_stream=True, dismissed_url=yt_url, native_overlay=True)
        self.assertEqual(st_dismissed["active_count"], 0)

        st_hidden = resolve_floating_button_state(yt_url, has_direct_stream=True, visible=False, native_overlay=True)
        self.assertEqual(st_hidden["active_count"], 0)


if __name__ == "__main__":
    unittest.main()
