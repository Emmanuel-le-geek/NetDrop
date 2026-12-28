"""Tests de l'interception native des liens WhatsApp et schémas externes sur Android."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_main_activity_intercepts_external_schemes() -> None:
    print("[Test 1] MainActivity.java : BridgeWebViewClient & schémas externes...")
    java_src = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "MainActivity.java").read_text(encoding="utf-8")
    assert "extends BridgeActivity" in java_src
    assert "new BridgeWebViewClient(this.bridge)" in java_src
    assert "shouldOverrideUrlLoading(WebView view, WebResourceRequest request)" in java_src
    assert "shouldOverrideUrlLoading(WebView view, String url)" in java_src

    for prefix in (
        "whatsapp://",
        "https://wa.me/",
        "http://wa.me/",
        "https://api.whatsapp.com/",
        "tel:",
        "mailto:",
        "sms:",
        "geo:",
        "https://www.google.com/maps/",
        "intent://",
    ):
        assert f'"{prefix}"' in java_src, f"Préfixe manquant dans MainActivity.java : {prefix}"

    assert "Intent.FLAG_ACTIVITY_NEW_TASK" in java_src
    assert "Intent.URI_INTENT_SCHEME" in java_src
    assert "ActivityNotFoundException" in java_src
    assert "https://api.whatsapp.com/send" in java_src
    assert "WhatsApp n'est pas installé sur cet appareil" in java_src
    assert "browser_fallback_url" in java_src
    assert "return openExternalUrl(MainActivity.this, url);" in java_src
    print("  OK")


def test_manifest_queries_and_plugin_method() -> None:
    print("[Test 2] AndroidManifest.xml <queries> & NetDropStoragePlugin.openExternalUrl...")
    manifest = (ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "<queries>" in manifest and "</queries>" in manifest
    assert 'android:name="com.whatsapp"' in manifest
    assert 'android:name="com.whatsapp.w4b"' in manifest
    assert 'android:scheme="whatsapp"' in manifest
    assert 'android:scheme="https"' in manifest
    assert 'android:name="android.intent.action.VIEW"' in manifest

    plugin = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
    assert "public void openExternalUrl(PluginCall call)" in plugin
    assert "MainActivity.openExternalUrl(getContext(), url)" in plugin
    print("  OK")


def test_web_mobile_safe_external_open_and_encoding() -> None:
    print("[Test 3] web-mobile : openExternalUrlSafe, encodage wa.me & zéro window.location.href...")
    app_js = (ROOT / "web-mobile" / "app.js").read_text(encoding="utf-8")
    map_js = (ROOT / "web-mobile" / "map_nav.js").read_text(encoding="utf-8")
    assert "function openExternalUrlSafe(url)" in app_js
    assert "plugin.openExternalUrl({ url: target })" in app_js
    assert 'window.open(target, "_blank", "noopener,noreferrer")' in app_js
    assert "window.NetDropOpenExternalUrl = openExternalUrlSafe;" in app_js
    assert "openExternalUrlSafe(url);" in app_js
    assert "root.NetDropOpenExternalUrl(url)" in map_js
    assert not re.search(r"window\.location(?:\.href)?\s*=\s*.*(?:wa\.me|whatsapp)", app_js, re.I)

    # Vérifier le format exact de l'URL générée par license.js via Node.js
    js_check = r"""
const assert = require("assert");
const lic = require("./web-mobile/license.js");
const mem = {};
const storage = { getItem: k => mem[k] || null, setItem: (k, v) => { mem[k] = String(v); }, removeItem: k => { delete mem[k]; } };
const mgr = lic.createManager({ deviceId: "ND-WA-01", storage });
mem["netdrop_license_state_v1"] = JSON.stringify(Object.assign(JSON.parse(mem["netdrop_license_state_v1"]), {
  cached_config: { support_whatsapp: "+241 77 76 46 30" }
}));
const mgr2 = lic.createManager({ deviceId: "ND-WA-01", storage });
const url = mgr2.buildWhatsappPurchaseUrl({
  plan: "plus_monthly",
  label: "Plus",
  price: 2000,
  currency: "FCFA",
  duration_days: 30,
  max_devices: 2
});
assert.ok(url.startsWith("https://wa.me/24177764630?text="), "URL invalide: " + url);
const decoded = decodeURIComponent(url.split("?text=")[1]);
assert.ok(decoded.includes("Plus") && decoded.includes("2 000 FCFA") && decoded.includes("ND-WA-01"), decoded);
console.log("WA_URL_OK");
"""
    proc = subprocess.run(["node", "-e", js_check], cwd=str(ROOT), capture_output=True, text=True, check=True)
    assert "WA_URL_OK" in proc.stdout

    # Zéro mention d'IA
    java_src = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "MainActivity.java").read_text(encoding="utf-8")
    assert not re.search(r"\b(IA|AI|intelligence artificielle)\b", java_src)
    print("  OK")


def main() -> None:
    test_main_activity_intercepts_external_schemes()
    test_manifest_queries_and_plugin_method()
    test_web_mobile_safe_external_open_and_encoding()
    print("\nALL ANDROID EXTERNAL LINKS (WHATSAPP) TESTS PASSED!")


if __name__ == "__main__":
    main()
