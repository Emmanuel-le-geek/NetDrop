"""Tests statiques et logiques : Bouclier NetDrop Android (Safe Browsing, anti-phishing, traqueurs, APK, TikTok, Partage, Localisation Carte)."""

from __future__ import annotations

import re
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ANDROID_MAIN = ROOT / "android" / "app" / "src" / "main"
JAVA_DIR = ANDROID_MAIN / "java" / "com" / "netdrop" / "app"
WEB_MOBILE = ROOT / "web-mobile"


def _check_balanced_braces(java_src: str) -> int:
    """Retourne le solde d'accolades hors chaînes et commentaires (0 = équilibré)."""
    depth = 0
    i = 0
    n = len(java_src)
    in_line_comment = False
    in_block_comment = False
    in_str = False
    in_char = False
    while i < n:
        ch = java_src[i]
        nxt = java_src[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
        elif in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 1
        elif in_str:
            if ch == "\\":
                i += 1
            elif ch == '"':
                in_str = False
        elif in_char:
            if ch == "\\":
                i += 1
            elif ch == "'":
                in_char = False
        else:
            if ch == "/" and nxt == "/":
                in_line_comment = True
                i += 1
            elif ch == "/" and nxt == "*":
                in_block_comment = True
                i += 1
            elif ch == '"':
                in_str = True
            elif ch == "'":
                in_char = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth < 0:
                    return depth
        i += 1
    return depth


class TestAndroidSecurityShield(unittest.TestCase):
    def test_manifest_enables_safe_browsing(self) -> None:
        manifest_path = ANDROID_MAIN / "AndroidManifest.xml"
        tree = ET.parse(manifest_path)
        root = tree.getroot()
        ns = "{http://schemas.android.com/apk/res/android}"
        app = root.find("application")
        self.assertIsNotNone(app)
        metas = app.findall("meta-data") if app is not None else []
        found = any(
            m.attrib.get(f"{ns}name") == "android.webkit.WebView.EnableSafeBrowsing"
            and m.attrib.get(f"{ns}value") == "true"
            for m in metas
        )
        self.assertTrue(found, "EnableSafeBrowsing=true manquant dans AndroidManifest.xml")

    def test_security_shield_java_structure_and_rules(self) -> None:
        src = (JAVA_DIR / "SecurityShield.java").read_text(encoding="utf-8")
        self.assertEqual(_check_balanced_braces(src), 0, "Accolades déséquilibrées dans SecurityShield.java")
        for dom in (
            "challenges.cloudflare.com",
            "recaptcha.net",
            "hcaptcha.com",
            "web.whatsapp.com",
            "whatsapp.net",
            "youtube.com",
            "tiktok.com",
            "tiktokcdn.com",
            "tiktokcdn-us.com",
            "tiktokv.com",
            "byteoversea.com",
        ):
            self.assertIn(f'"{dom}"', src)
        for param in ("utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "yclid", "mc_eid"):
            self.assertIn(f'"{param}"', src)
        self.assertIn("Site dangereux bloqué par NetDrop", src)
        self.assertIn("Retour en sécurité", src)
        self.assertIn("Continuer malgré le risque", src)
        self.assertIn("phishing.army", src)
        self.assertIn("urlhaus.abuse.ch", src)

    def test_browser_plugin_security_hardening_and_apk_warning(self) -> None:
        src = (JAVA_DIR / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
        self.assertEqual(_check_balanced_braces(src), 0, "Accolades déséquilibrées dans NetDropBrowserPlugin.java")
        self.assertIn("import android.webkit.SafeBrowsingResponse;", src)
        self.assertIn("import android.app.AlertDialog;", src)
        self.assertIn("ws.setSafeBrowsingEnabled(true);", src)
        self.assertIn("public void onSafeBrowsingHit(", src)
        self.assertIn("callback.showInterstitial(true);", src)
        self.assertIn("MIXED_CONTENT_COMPATIBILITY_MODE", src)
        self.assertIn("ws.setAllowFileAccessFromFileURLs(false);", src)
        self.assertIn("ws.setAllowUniversalAccessFromFileURLs(false);", src)
        self.assertIn("cm.setAcceptThirdPartyCookies(wv, !isPrivate && (!adblockEnabled || shouldAllowThirdPartyCookiesForUrl(norm)));", src)
        self.assertIn("Téléchargement bloqué : source signalée comme dangereuse", src)
        self.assertIn("N'installez ce fichier que si vous faites confiance à ", src)
        self.assertIn("Pubs bloquées : ", src)
        self.assertIn("Traqueurs bloqués : ", src)
        self.assertIn("Menaces bloquées : ", src)
        self.assertIn("Protection Safe Browsing : Active", src)
        self.assertIn("public void getShieldSummary(", src)
        self.assertNotIn('btnShield = makeNavButton("🛡"', src)

    def test_web_mobile_apk_badge_has_no_emojis(self) -> None:
        app_js = (WEB_MOBILE / "app.js").read_text(encoding="utf-8")
        css = (WEB_MOBILE / "styles.css").read_text(encoding="utf-8")
        self.assertIn("badge-android-app", app_js)
        self.assertIn("Application Android", app_js)
        self.assertIn(".badge-android-app", css)
        # Vérifier l'absence d'emojis dans le bloc ajouté
        self.assertNotIn("🛡", app_js)
        self.assertNotIn("📱", app_js)


class TestAndroidTikTokShareAndLocationPrompt(unittest.TestCase):
    def test_tiktok_app_scheme_interception_and_clean_ua(self) -> None:
        src = (JAVA_DIR / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
        self.assertEqual(_check_balanced_braces(src), 0)
        self.assertIn("private static String cleanChromeAndroidUserAgent(", src)
        self.assertIn("ws.setUserAgentString(cleanedUa);", src)
        self.assertIn("private static String resolveAppSchemeFallback(", src)
        self.assertIn('s.browser_fallback_url=', src)
        self.assertIn('uri.getQueryParameter("params_url")', src)
        self.assertIn("private static boolean isTikTokOrSafeMediaHost(", src)
        for dom in ("tiktok.com", "tiktokcdn.com", "tiktokcdn-us.com", "tiktokv.com", "byteoversea.com"):
            self.assertIn(f'"{dom}"', src)
        self.assertIn("ws.setMediaPlaybackRequiresUserGesture(false);", src)

    def test_share_to_netdrop_manifest_java_and_js(self) -> None:
        manifest_src = (ANDROID_MAIN / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertIn('android:name="android.intent.action.SEND"', manifest_src)
        self.assertIn('android:name="android.intent.action.SEND_MULTIPLE"', manifest_src)
        self.assertIn('android:mimeType="*/*"', manifest_src)

        main_src = (JAVA_DIR / "MainActivity.java").read_text(encoding="utf-8")
        self.assertEqual(_check_balanced_braces(main_src), 0)
        self.assertIn("Intent.ACTION_SEND_MULTIPLE", main_src)
        self.assertIn("OpenableColumns.DISPLAY_NAME", main_src)
        self.assertIn("shared_incoming", main_src)
        self.assertIn("NetDropStoragePlugin.handleSharedIncomingFiles(imported);", main_src)

        storage_src = (JAVA_DIR / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
        self.assertEqual(_check_balanced_braces(storage_src), 0)
        self.assertIn("public static void handleSharedIncomingFiles(", storage_src)
        self.assertIn("public void consumePendingSharedFiles(", storage_src)
        self.assertIn("public void readSharedFileChunk(", storage_src)
        self.assertIn("getCanonicalFile()", storage_src)
        self.assertIn("sharedFilesReceived", storage_src)

        app_js = (WEB_MOBILE / "app.js").read_text(encoding="utf-8")
        self.assertIn("function createNativeSharedFileHandle(", app_js)
        self.assertIn("function ingestSharedNativeFiles(", app_js)
        self.assertIn('switchToTab("tab-send")', app_js)
        self.assertIn("fichier(s) prêt(s) à envoyer via NetDrop", app_js)
        self.assertIn("consumePendingSharedFiles", app_js)

    def test_first_open_map_location_prompt_and_gps_plugin(self) -> None:
        gps_src = (JAVA_DIR / "NetDropGpsPlugin.java").read_text(encoding="utf-8")
        self.assertEqual(_check_balanced_braces(gps_src), 0)
        self.assertIn('alias = "location"', gps_src)
        self.assertIn("public void checkLocationStatus(", gps_src)
        self.assertIn("public void requestLocationPermission(", gps_src)
        self.assertIn("public void openLocationSettings(", gps_src)
        self.assertIn("Settings.ACTION_LOCATION_SOURCE_SETTINGS", gps_src)
        self.assertNotIn("com.google.android.gms", gps_src)

        html = (WEB_MOBILE / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="map-location-modal"', html)
        self.assertIn("Activer la localisation ?", html)
        self.assertIn(
            "Autorisez NetDrop à accéder à votre position pour afficher votre emplacement en direct et calculer vos trajets sur la carte.",
            html,
        )
        self.assertIn('id="btn-map-loc-refuse"', html)
        self.assertIn('id="btn-map-loc-ok"', html)

        map_js = (WEB_MOBILE / "map_nav.js").read_text(encoding="utf-8")
        self.assertIn('"location_prompt_dismissed"', map_js)
        self.assertIn("checkLocationPermissionGranted()", map_js)
        self.assertIn("handleLocationModalOk()", map_js)
        self.assertIn("showLocationModal(true)", map_js)


if __name__ == "__main__":
    unittest.main()
