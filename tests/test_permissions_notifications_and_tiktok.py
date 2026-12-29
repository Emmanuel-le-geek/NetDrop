"""Tests unitaires : permissions WebView2 (site_permissions.json), notifications/appels PC & anti-boucle TikTok Android."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browser_view import (
    PERMISSION_KIND_LABELS_FR,
    SitePermissionsStore,
    normalize_permission_kind,
    normalize_site_origin,
)
from tests.test_android_security_and_ux import _check_balanced_braces

ANDROID_JAVA = ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app"


class TestSitePermissionsStore(unittest.TestCase):
    def test_normalize_origin_and_permission_kind(self) -> None:
        self.assertEqual(normalize_site_origin("https://web.whatsapp.com/send?phone=123"), "https://web.whatsapp.com")
        self.assertEqual(normalize_site_origin("HTTP://LOCALHOST:8080/app"), "http://localhost:8080")
        self.assertEqual(normalize_site_origin("about:blank"), "")
        self.assertEqual(normalize_permission_kind("CoreWebView2PermissionKind.Notifications"), "Notifications")
        self.assertEqual(normalize_permission_kind("Microphone"), "Microphone")
        self.assertEqual(normalize_permission_kind("Camera"), "Camera")
        self.assertEqual(normalize_permission_kind("ClipboardRead"), "ClipboardRead")
        self.assertEqual(normalize_permission_kind("Geolocation"), "")
        self.assertEqual(PERMISSION_KIND_LABELS_FR["Camera"], "Caméra")

    def test_save_reload_remove_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "site_permissions.json"
            store = SitePermissionsStore(path=p)
            self.assertTrue(store.set("https://web.whatsapp.com/chat", "Notifications", "allow"))
            self.assertTrue(store.set("https://web.whatsapp.com", "Microphone", "allow"))
            self.assertTrue(store.set("https://web.whatsapp.com", "Camera", "deny"))
            self.assertTrue(store.set("https://discord.com/channels/1", "ClipboardRead", "allow"))
            self.assertFalse(store.set("https://example.com", "UnknownKind", "allow"))

            reloaded = SitePermissionsStore(path=p)
            self.assertEqual(reloaded.get("https://web.whatsapp.com", "Notifications"), "allow")
            self.assertEqual(reloaded.get("https://web.whatsapp.com", "Microphone"), "allow")
            self.assertEqual(reloaded.get("https://web.whatsapp.com", "Camera"), "deny")
            self.assertEqual(reloaded.get("https://discord.com", "ClipboardRead"), "allow")
            self.assertIsNone(reloaded.get("https://other.example", "Notifications"))

            self.assertTrue(reloaded.remove_origin("https://discord.com"))
            reloaded2 = SitePermissionsStore(path=p)
            self.assertIsNone(reloaded2.get("https://discord.com", "ClipboardRead"))
            self.assertEqual(reloaded2.get("https://web.whatsapp.com", "Notifications"), "allow")

            reloaded2.clear_all()
            reloaded3 = SitePermissionsStore(path=p)
            self.assertEqual(reloaded3.list_all(), {})

    def test_browser_view_and_app_notification_invariants(self) -> None:
        bv = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        app_src = (ROOT / "app.py").read_text(encoding="utf-8")
        for sym in (
            "PermissionRequested",
            "NotificationReceived",
            "FlashWindowEx",
            "has_unread_notif",
            "CoreWebView2MemoryUsageTargetLevel",
            "def _show_permission_prompt_dialog(",
            "def reload_site_permissions(",
            "window.Notification.__ndWrapped",
            "Permissions des sites",
        ):
            self.assertIn(sym, bv)
        for sym in (
            "def _focus_browser_tab_from_notification(",
            "def _show_clickable_web_toast(",
            "def _on_browser_web_notification(",
            "def _open_site_permissions_dialog(",
            "flash_window_taskbar",
            "Permissions des sites",
        ):
            self.assertIn(sym, app_src)


class TestAndroidTikTokAntiLoop(unittest.TestCase):
    def test_tiktok_domains_and_anti_loop_rules(self) -> None:
        bp = (ANDROID_JAVA / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
        sh = (ANDROID_JAVA / "SecurityShield.java").read_text(encoding="utf-8")
        self.assertEqual(_check_balanced_braces(bp), 0, "Accolades déséquilibrées dans NetDropBrowserPlugin.java")
        self.assertEqual(_check_balanced_braces(sh), 0, "Accolades déséquilibrées dans SecurityShield.java")

        for dom in (
            "tiktok.com",
            "tiktokcdn.com",
            "tiktokcdn-us.com",
            "tiktokcdn-eu.com",
            "tiktokv.com",
            "ttwstatic.com",
            "byteoversea.com",
            "ibytedtos.com",
        ):
            self.assertIn(f'"{dom}"', bp, f"Domaine TikTok manquant dans NetDropBrowserPlugin.java : {dom}")
            self.assertIn(f'"{dom}"', sh, f"Domaine TikTok manquant dans SecurityShield.java : {dom}")

        # Anti-boucle snssdk1340:// / tiktok:// / intent:// quand déjà sur tiktok.com
        self.assertIn("private static boolean shouldLoadAppSchemeFallback(", bp)
        self.assertIn("if (isTikTokOrSafeMediaHost(currentUrl))", bp)
        self.assertIn("3000L", bp)
        self.assertIn("shouldAllowThirdPartyCookiesForUrl(", bp)
        self.assertIn("!isTikTokOrSafeMediaHost(u)", bp)
        self.assertIn("if (isSafeWhitelistedHost(url)) return url;", sh)


if __name__ == "__main__":
    unittest.main()
