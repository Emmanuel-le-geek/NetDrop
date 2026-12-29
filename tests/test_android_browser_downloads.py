"""Tests de validation du téléchargeur universel WebView Android (NetDropBrowserPlugin)."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
FILE_PATHS = ROOT / "android" / "app" / "src" / "main" / "res" / "xml" / "file_paths.xml"
BROWSER_JAVA = ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropBrowserPlugin.java"
STORAGE_JAVA = ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java"
APP_JS = ROOT / "web-mobile" / "app.js"
STYLES_CSS = ROOT / "web-mobile" / "styles.css"


def _strip_java_strings_and_comments(src: str) -> str:
    """Supprime commentaires et chaînes littérales Java pour vérifier l'équilibre des accolades."""
    out = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                i += 1
            i += 2
            continue
        if c in ('"', "'"):
            quote = c
            i += 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                    continue
                if src[i] == quote:
                    i += 1
                    break
                i += 1
            out.append(" ")
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _assert_balanced(path: Path, src: str) -> None:
    stripped = _strip_java_strings_and_comments(src)
    pairs = {"(": ")", "{": "}", "[": "]"}
    closing = {v: k for k, v in pairs.items()}
    stack: list[str] = []
    for ch in stripped:
        if ch in pairs:
            stack.append(ch)
        elif ch in closing:
            assert stack and stack[-1] == closing[ch], f"Délimiteur non équilibré dans {path.name} près de '{ch}'"
            stack.pop()
    assert not stack, f"Délimiteurs non fermés dans {path.name}: {stack}"


def test_1_manifest_and_fileprovider() -> None:
    print("[Test 1] Permissions AndroidManifest.xml & FileProvider...")
    xml = MANIFEST.read_text(encoding="utf-8")
    assert "android.permission.POST_NOTIFICATIONS" in xml
    assert "android.permission.REQUEST_INSTALL_PACKAGES" in xml
    assert 'android:authorities="${applicationId}.fileprovider"' in xml
    assert "@xml/file_paths" in xml
    assert FILE_PATHS.exists()
    fp = FILE_PATHS.read_text(encoding="utf-8")
    assert "<external-path" in fp and "<cache-path" in fp
    print("  OK")


def test_2_browser_plugin_universal_downloader() -> None:
    print("[Test 2] NetDropBrowserPlugin.java : DownloadListener, cookies, blob:, data:, pop-ups & Ouvrir...")
    java = BROWSER_JAVA.read_text(encoding="utf-8")
    _assert_balanced(BROWSER_JAVA, java)

    # Imports critiques vérifiés
    for imp in (
        "import android.Manifest;",
        "import android.app.NotificationChannel;",
        "import android.app.NotificationManager;",
        "import android.app.PendingIntent;",
        "import android.content.Intent;",
        "import android.media.MediaScannerConnection;",
        "import android.os.Environment;",
        "import android.provider.MediaStore;",
        "import android.provider.Settings;",
        "import android.util.Base64;",
        "import android.webkit.DownloadListener;",
        "import android.webkit.MimeTypeMap;",
        "import android.webkit.URLUtil;",
        "import androidx.core.app.NotificationCompat;",
        "import androidx.core.content.ContextCompat;",
        "import androidx.core.content.FileProvider;",
        "import java.net.HttpURLConnection;",
        "import java.net.URLDecoder;",
        "import java.util.UUID;",
        "import java.util.concurrent.ExecutorService;",
        "import java.util.concurrent.Executors;",
        "import java.util.concurrent.atomic.AtomicBoolean;",
        "import java.util.regex.Matcher;",
    ):
        assert imp in java, f"Import manquant : {imp}"

    # DownloadListener branché sur les onglets ET sur tmp dans onCreateWindow
    assert java.count("setDownloadListener(") >= 2, "setDownloadListener doit être présent sur les onglets et onCreateWindow"

    # Cookies, Referer, User-Agent, URLUtil.guessFileName
    assert "cm.getCookie(url)" in java
    assert "tab.webView.getUrl()" in java
    assert "URLUtil.guessFileName(url, contentDisposition, effMime)" in java
    assert "CD_FILENAME_STAR_RE" in java

    # Scoped Storage Downloads/NetDrop/
    assert "MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)" in java
    assert 'Environment.DIRECTORY_DOWNLOADS + "/NetDrop"' in java
    assert "MediaStore.MediaColumns.IS_PENDING" in java

    # Support blob: et data:
    for sym in ("startBlobDownload", "beginBlobDownload", "appendBlobChunk", "finishBlobDownload", "failBlobDownload", "startDataUriDownload"):
        assert sym in java, f"Symbole blob/data manquant : {sym}"

    # Blocage renforcé pop-ups paris sportifs / redirecteurs + non-blocage des redirections légitimes
    for dom in ("1xbet.", "betwinner.", "melbet.", "1win.", "wpadmngr.com", "effectivegatecpm.com"):
        assert dom in java, f"Domaine pub manquant : {dom}"
    assert "DOWNLOAD_FILE_EXT_RE" in java
    assert re.search(
        r"shouldOverrideUrlLoading\(WebView view, WebResourceRequest request\)\s*\{[\s\S]{0,4000}return false;",
        java,
    ), "shouldOverrideUrlLoading doit laisser suivre HTTP/HTTPS"

    # Bouton ↓ toujours actif + badge + toast Téléchargé : + Ouvrir via FileProvider
    assert "btnDownload.setEnabled(true);" in java
    assert 'notifyListeners("browserOpenDownloads"' in java
    assert 'notifyListeners("browserFileDownloadEvent"' in java
    assert '"Téléchargé : "' in java
    assert 'downloadToastOpenBtn.setText("Ouvrir")' in java
    assert "FileProvider.getUriForFile(" in java
    assert "Intent.FLAG_GRANT_READ_URI_PERMISSION" in java
    assert "Intent.ACTION_VIEW" in java
    assert "Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES" in java

    # @PluginMethod exposés sans doublon
    methods = re.findall(r"@PluginMethod\s+public\s+void\s+(\w+)\s*\(", java)
    assert len(methods) == len(set(methods)), f"Méthodes @PluginMethod dupliquées : {methods}"
    for required in ("cancelBrowserDownload", "openBrowserDownload", "getBrowserDownloads"):
        assert required in methods, f"@PluginMethod manquant : {required}"

    # Zéro doublon de @JavascriptInterface
    js_ifaces = re.findall(r"@JavascriptInterface\s+public\s+\w+\s+(\w+)\s*\(", java)
    assert len(js_ifaces) == len(set(js_ifaces)), f"@JavascriptInterface dupliqués : {js_ifaces}"
    print("  OK")


def test_3_storage_plugin_apk_open() -> None:
    print("[Test 3] NetDropStoragePlugin.java : import Locale & ouverture directe APK...")
    src = STORAGE_JAVA.read_text(encoding="utf-8")
    _assert_balanced(STORAGE_JAVA, src)
    assert "import java.util.Locale;" in src
    assert 'boolean isApk = "application/vnd.android.package-archive".equals(lowerMime)' in src
    assert "if (isApk) {\n                getContext().startActivity(intent);" in src
    print("  OK")


def test_4_mobile_ui_and_js_syntax() -> None:
    print("[Test 4] web-mobile/app.js & styles.css : syntaxe, événements, Annuler/Ouvrir, zéro IA...")
    proc = subprocess.run(["node", "--check", str(APP_JS)], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"node --check failed:\n{proc.stderr}"

    js = APP_JS.read_text(encoding="utf-8")
    assert 'bp.addListener("browserOpenDownloads"' in js
    assert 'bp.addListener("browserFileDownloadEvent"' in js
    assert "bp.cancelBrowserDownload(" in js
    assert "bp.openBrowserDownload(" in js
    assert "nativePlugin.openSavedFile(" in js
    assert 'data-open-dl="' in js
    assert 'data-cancel-dl="' in js
    assert 'Téléchargé : ' in js

    css = STYLES_CSS.read_text(encoding="utf-8")
    assert ".btn-dl-action" in css
    assert "flex-wrap: nowrap;" in css

    # Aucune mention d'IA dans les nouveaux libellés visibles
    for forbidden in ("intelligence artificielle", "openai", "chatgpt", "gemini"):
        assert forbidden not in js.lower()
    print("  OK")


def main() -> None:
    test_1_manifest_and_fileprovider()
    test_2_browser_plugin_universal_downloader()
    test_3_storage_plugin_apk_open()
    test_4_mobile_ui_and_js_syntax()
    print("\nALL ANDROID BROWSER UNIVERSAL DOWNLOAD TESTS PASSED!")


if __name__ == "__main__":
    main()
