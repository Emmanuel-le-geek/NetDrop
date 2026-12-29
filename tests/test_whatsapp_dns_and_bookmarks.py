"""Tests unitaires : DNS système WebView2, assainissement favoris et liste blanche WhatsApp."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import browser_adblock as ba
import browser_view as bv
import filter_lists as fl


class TestWhatsAppDnsAndBookmarks(unittest.TestCase):
    def test_webview2_browser_arguments_use_system_dns(self) -> None:
        args = bv.WEBVIEW2_BROWSER_ARGUMENTS
        tokens = args.split()
        disable_flags = [t for t in tokens if t.startswith("--disable-features=")]
        self.assertEqual(len(disable_flags), 1, "Chromium ne doit recevoir qu'un seul --disable-features=...")
        disabled = set(disable_flags[0].split("=", 1)[1].split(","))
        self.assertIn("ElasticOverscroll", disabled)
        self.assertIn("AsyncDns", disabled)
        self.assertNotIn("--host-resolver-rules", args)
        self.assertNotIn("--proxy-server", args)
        self.assertNotIn("--dns-", args)

    def test_sanitize_bookmark_url_strips_invisible_and_validates_scheme(self) -> None:
        self.assertEqual(
            ba.sanitize_bookmark_url("\ufeff\u200b https://web.whatsapp.com/\u200c\u200d\r\n\t "),
            "https://web.whatsapp.com/",
        )
        self.assertEqual(
            ba.sanitize_bookmark_url("http://example.com/\x00\x1f\x7ftest"),
            "http://example.com/test",
        )
        self.assertEqual(ba.sanitize_bookmark_url("javascript:alert(1)"), "")
        self.assertEqual(ba.sanitize_bookmark_url("ftp://example.com/file"), "")
        self.assertEqual(ba.sanitize_bookmark_url("https://"), "")
        self.assertEqual(ba.sanitize_bookmark_url("https://bad host.com/"), "")
        self.assertEqual(ba.sanitize_bookmark_url(""), "")

    def test_normalize_browser_input_strips_invisible_chars(self) -> None:
        self.assertEqual(
            bv.normalize_browser_input("\ufeffhttps://web.whatsapp.com/\u200b "),
            "https://web.whatsapp.com/",
        )

    def test_browser_datastore_auto_cleans_dirty_bookmarks_on_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "browser_data.json"
            raw = {
                "adblock_enabled": True,
                "adblock_whitelist": [],
                "bookmarks": [
                    {"title": "\ufeffWhatsApp\u200b", "url": "\ufeffhttps://web.whatsapp.com/\u200b\n"},
                    {"title": "Bad", "url": "javascript:alert(1)"},
                    {"title": "YouTube", "url": "https://www.youtube.com/"},
                ],
                "history": [],
            }
            store_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

            store = ba.BrowserDataStore(path=store_path)
            bms = store.get_bookmarks()
            self.assertEqual(
                bms,
                [
                    {"title": "WhatsApp", "url": "https://web.whatsapp.com/"},
                    {"title": "YouTube", "url": "https://www.youtube.com/"},
                ],
            )
            persisted = json.loads(store_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["bookmarks"], bms)
            self.assertTrue(store.is_bookmarked("\u200bhttps://web.whatsapp.com"))
            self.assertFalse(store.toggle_bookmark("javascript:void(0)", "JS"))
            self.assertTrue(store.toggle_bookmark("\ufeffhttps://example.org/\u200d", "Example"))
            self.assertTrue(store.is_bookmarked("https://example.org/"))
            store.remove_bookmark("\u200bhttps://example.org/")
            self.assertFalse(store.is_bookmarked("https://example.org/"))

    def test_whatsapp_whitelisted_http_and_wss_while_shield_stays_on(self) -> None:
        ad = ba.AdBlocker(enabled=True)
        for u in (
            "https://web.whatsapp.com/",
            "https://web.whatsapp.com/favicon.ico",
            "https://static.whatsapp.net/rsrc.php/v3/y1/r/test.js",
            "https://g.whatsapp.net/",
            "wss://web.whatsapp.com/ws/chat",
            "ws://web.whatsapp.com/ws/chat",
            "https://whatsapp.com/",
        ):
            self.assertTrue(ba.is_builtin_safe_url(u), f"Doit être sûr: {u}")
            self.assertFalse(ad.is_ad_domain(u), f"Ne doit pas être domaine pub: {u}")
            self.assertFalse(ad.is_ad_url(u, "https://web.whatsapp.com/"), f"Ne doit pas être bloqué: {u}")

        self.assertFalse(ad.should_block_popup("https://web.whatsapp.com/send?phone=241000000", "https://example.com"))
        # Le bouclier ne passe PAS en mode orange "Pause" sur WhatsApp
        self.assertFalse(ad.is_whitelisted("https://web.whatsapp.com/"))
        # Les pubs classiques restent bloquées
        self.assertTrue(ad.is_ad_url("https://googleads.g.doubleclick.net/pagead/ads", "https://example.com"))
        self.assertTrue(ad.is_ad_url("https://popads.net/pop.js", "https://example.com"))
        # Même si une liste tierce contenait whatsapp.com, la sanitization la retire
        sanitized = fl._sanitize_loaded_snapshot({
            "domains": ["web.whatsapp.com", "whatsapp.com", "static.whatsapp.net", "doubleclick.net"],
            "exceptions": [],
        })
        self.assertEqual(sanitized["domains"], ["doubleclick.net"])
        self.assertIn("web.whatsapp.com", sanitized["exceptions"])
        self.assertIn("whatsapp.com", sanitized["exceptions"])
        self.assertIn("whatsapp.net", sanitized["exceptions"])

    def test_should_retry_dns_navigation_once_per_url(self) -> None:
        url = "https://web.whatsapp.com/"
        self.assertTrue(bv.should_retry_dns_navigation("HostNameNotResolved", url, ""))
        self.assertFalse(bv.should_retry_dns_navigation("HostNameNotResolved", url, url))
        self.assertTrue(bv.should_retry_dns_navigation("HostNameNotResolved", "https://example.com/", url))
        self.assertFalse(bv.should_retry_dns_navigation("Disconnected", url, ""))
        self.assertFalse(bv.should_retry_dns_navigation("CannotConnect", url, ""))
        self.assertFalse(bv.should_retry_dns_navigation("HostNameNotResolved", "javascript:alert(1)", ""))


if __name__ == "__main__":
    unittest.main()
