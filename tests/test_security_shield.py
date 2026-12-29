"""Tests unitaires : Bouclier NetDrop PC (Zone.Identifier, strip_tracking_params, anti-phishing, anti-traqueurs)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from security_shield import (
    SecurityThreatShield,
    apply_mark_of_the_web,
    build_threat_warning_html,
    is_risky_download_path,
    is_safe_whitelisted_url,
    is_tracker_request,
    is_youtube_essential_url,
    read_mark_of_the_web,
    sanitize_host_url_for_motw,
    strip_tracking_params,
)
from browser_adblock import AdBlocker, is_youtube_media_safe_url


class TestMarkOfTheWeb(unittest.TestCase):
    def test_sanitize_host_url_strips_secrets_and_query(self) -> None:
        raw = "https://user:secret@cdn.example.com/files/setup.exe?token=abc123&sig=xyz#dl"
        clean = sanitize_host_url_for_motw(raw)
        self.assertEqual(clean, "https://cdn.example.com/files/setup.exe")
        self.assertNotIn("secret", clean)
        self.assertNotIn("token", clean)

    def test_write_and_read_zone_identifier_on_ntfs(self) -> None:
        if sys.platform != "win32":
            self.skipTest("NTFS ADS Zone.Identifier testé uniquement sous Windows.")
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "test_setup.exe"
            f.write_bytes(b"MZfake")
            ok = apply_mark_of_the_web(
                f,
                host_url="https://example.com/downloads/test_setup.exe?token=secret",
                referrer_url="https://example.com/page?utm_source=test",
            )
            self.assertTrue(ok)
            content = read_mark_of_the_web(f)
            self.assertIn("[ZoneTransfer]", content)
            self.assertIn("ZoneId=3", content)
            self.assertIn("HostUrl=https://example.com/downloads/test_setup.exe", content)
            self.assertNotIn("secret", content)

    def test_risky_extensions_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "app.exe"
            exe.write_bytes(b"x")
            txt = Path(td) / "notes.txt"
            txt.write_bytes(b"x")
            rar = Path(td) / "archive.rar"
            rar.write_bytes(b"x")
            self.assertTrue(is_risky_download_path(exe))
            self.assertTrue(is_risky_download_path(rar))
            self.assertFalse(is_risky_download_path(txt))


class TestTrackingParamStripping(unittest.TestCase):
    def test_strips_tracking_params_and_preserves_legit_params(self) -> None:
        url = (
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&id=42"
            "&utm_source=fb&utm_medium=social&utm_campaign=launch"
            "&utm_term=video&utm_content=top&fbclid=AAA&gclid=BBB&yclid=CCC&mc_eid=DDD#t=10"
        )
        cleaned, removed = strip_tracking_params(url)
        self.assertEqual(removed, 9)
        self.assertIn("v=dQw4w9WgXcQ", cleaned)
        self.assertIn("id=42", cleaned)
        self.assertTrue(cleaned.endswith("#t=10"))
        for bad in ("utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "yclid", "mc_eid"):
            self.assertNotIn(bad, cleaned)

    def test_unchanged_when_no_tracking_params(self) -> None:
        url = "https://example.com/item?id=99&page=2"
        cleaned, removed = strip_tracking_params(url)
        self.assertEqual(removed, 0)
        self.assertEqual(cleaned, url)


class TestThreatShieldAndTrackers(unittest.TestCase):
    def test_blocks_threat_domain_and_respects_whitelist_and_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            shield = SecurityThreatShield(cache_path=Path(td) / "threat_domains.json")
            shield.set_domains_for_testing([
                "evil-phishing.example",
                "malware-drop.test",
                "web.whatsapp.com",
                "challenges.cloudflare.com",
            ])
            bad, dom = shield.is_threat_url("https://login.evil-phishing.example/verify")
            self.assertTrue(bad)
            self.assertEqual(dom, "evil-phishing.example")

            # Jamais bloquer les domaines critiques
            for safe in (
                "https://web.whatsapp.com/",
                "https://challenges.cloudflare.com/turnstile",
                "https://www.tiktok.com/@user/video/123",
                "https://www.youtube.com/watch?v=123",
            ):
                self.assertTrue(is_safe_whitelisted_url(safe))
                is_b, _ = shield.is_threat_url(safe)
                self.assertFalse(is_b)

            # Page d'avertissement rouge
            html_page = build_threat_warning_html("https://evil-phishing.example/login", "evil-phishing.example")
            self.assertIn("Site dangereux bloqué par NetDrop", html_page)
            self.assertIn("Retour en sécurité", html_page)
            self.assertIn("Continuer malgré le risque", html_page)

            # Contournement session temporaire
            shield.allow_host_for_session("https://evil-phishing.example/login")
            bad_after, _ = shield.is_threat_url("https://evil-phishing.example/login")
            self.assertFalse(bad_after)

    def test_tracker_request_blocks_third_party_only_and_whitelists_safe(self) -> None:
        self.assertTrue(is_tracker_request("https://www.google-analytics.com/analytics.js", "https://news.example.org/"))
        self.assertTrue(is_tracker_request("https://connect.facebook.net/en_US/fbevents.js", "https://shop.example.org/"))
        self.assertFalse(is_tracker_request("https://challenges.cloudflare.com/api.js", "https://shop.example.org/"))
        self.assertFalse(is_tracker_request("https://static.whatsapp.net/rsrc.php", "https://web.whatsapp.com/"))
        self.assertFalse(is_tracker_request("https://analytics.google.com/collect", "https://web.whatsapp.com/"))

    def test_youtube_media_and_thumbnail_cdns_always_allowed(self) -> None:
        yt_page = "https://www.youtube.com/watch?v=cHvK8MsQLcE"
        blocker = AdBlocker(enabled=True)
        # Même si un filtre distant contenait /api/stats/ ou /player_ias, les URLs critiques SPA YouTube restent autorisées
        blocker._path_tokens = blocker._path_tokens + ("/api/stats/", "/player_ias")
        with tempfile.TemporaryDirectory() as td:
            shield = SecurityThreatShield(cache_path=Path(td) / "threat_domains.json")
            shield.set_domains_for_testing(["i.ytimg.com", "rr1---sn.googlevideo.com", "yt3.ggpht.com"])
            essentials = (
                "https://i.ytimg.com/vi/cHvK8MsQLcE/hqdefault.jpg",
                "https://s.ytimg.com/yts/jsbin/player_ias-vfl/base.js",
                "https://www.youtube.com/s/player/9a1b2c3d/player_ias.vflset/fr_FR/base.js",
                "https://rr1---sn-4g5ednsy.googlevideo.com/videoplayback?expire=123",
                "https://yt3.ggpht.com/ytc/avatar=s68-c-k-c0x00ffffff-no-rj",
                "https://www.youtube.com/youtubei/v1/player?key=abc",
                "https://www.youtube.com/youtubei/v1/next?key=abc",
                "https://www.youtube.com/api/stats/playback?cpn=xyz",
                "https://www.youtube.com/api/stats/qoe?cpn=xyz",
            )
            for u in essentials:
                with self.subTest(url=u):
                    self.assertTrue(is_youtube_essential_url(u))
                    self.assertTrue(is_youtube_media_safe_url(u))
                    self.assertFalse(is_tracker_request(u, yt_page))
                    self.assertFalse(blocker.is_ad_url(u, yt_page))
                    bad, _ = shield.is_threat_url(u)
                    self.assertFalse(bad)

            # Les vrais domaines publicitaires/traqueurs externes restent bloqués sur YouTube
            self.assertTrue(blocker.is_ad_url("https://googleads.g.doubleclick.net/pagead/ads", yt_page))
            self.assertTrue(is_tracker_request("https://www.google-analytics.com/g/collect", yt_page))

    def test_packaging_includes_security_shield(self) -> None:
        spec = (ROOT / "NetDrop.spec").read_text(encoding="utf-8")
        rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        mac = (ROOT / ".github" / "workflows" / "build-macos.yml").read_text(encoding="utf-8")
        self.assertIn("'security_shield'", spec)
        self.assertIn("--hidden-import security_shield", rel)
        self.assertIn("--hidden-import security_shield", mac)


if __name__ == "__main__":
    unittest.main()
