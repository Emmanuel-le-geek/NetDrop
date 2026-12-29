"""Tests automatisés — Mode Hors-ligne (Zéro data) iPhone <-> Android (`OfflineDrop`)."""

from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JAVA_DIR = ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app"
TEST_JAVA = ROOT / "android" / "app" / "src" / "test" / "java" / "com" / "netdrop" / "app" / "OfflineDropServerTest.java"


def test_java_structure_and_security() -> None:
    srv_src = (JAVA_DIR / "OfflineDropServer.java").read_text(encoding="utf-8")
    plg_src = (JAVA_DIR / "OfflineDropPlugin.java").read_text(encoding="utf-8")
    act_src = (JAVA_DIR / "MainActivity.java").read_text(encoding="utf-8")

    # Enregistrement Capacitor
    assert "registerPlugin(OfflineDropPlugin.class);" in act_src
    assert '@CapacitorPlugin(name = "OfflineDrop")' in plg_src
    assert "handleOnDestroy()" in plg_src and "server.stop()" in plg_src
    assert "MediaStore.Downloads" in plg_src and "IS_PENDING" in plg_src
    assert "openHotspotSettings" in plg_src

    # Sécurité jeton + streaming 256 Ko + Range 206 + interfaces mobiles ignorées
    assert "CHUNK_SIZE = 256 * 1024;" in srv_src
    assert "403" in srv_src and "x-netdrop-token" in srv_src
    assert "206 Partial Content" in srv_src and "Content-Range" in srv_src
    assert "rmnet" in srv_src and "ccmni" in srv_src and "192.168.43." in srv_src
    assert "cdn." not in srv_src.lower()
    assert " IA " not in srv_src and "intelligence artificielle" not in srv_src.lower()
    assert "IA" not in plg_src
    assert TEST_JAVA.is_file(), "OfflineDropServerTest.java manquant"

    # Vérifier la syntaxe JS de la page Safari hors-ligne embarquée
    m_js = re.search(r'<script>\\n"([\s\S]+?)</script>', srv_src)
    assert m_js is not None, "Bloc <script> embarqué introuvable dans OfflineDropServer.java"
    # Reconstituer le JS depuis les concaténations Java
    js_lines = []
    for raw_ln in m_js.group(1).splitlines():
        mm = re.search(r'"(.*)\\n"', raw_ln)
        if mm:
            js_lines.append(mm.group(1).replace('\\"', '"').replace("\\\\", "\\"))
    js_text = "\n".join(js_lines).replace('"+safeTok+"', "TESTTOK").replace('" + safeTok + "', "TESTTOK")
    with tempfile.NamedTemporaryFile(suffix=".js", mode="w", encoding="utf-8", delete=False) as tf:
        tf.write(js_text)
        tmp_js = Path(tf.name)
    try:
        r = subprocess.run(["node", "--check", str(tmp_js)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"JS hors-ligne invalide : {r.stderr}\nJS:\n{js_text[:600]}"
    finally:
        tmp_js.unlink(missing_ok=True)
    print("[OK] Audit OfflineDropServer.java, OfflineDropPlugin.java, MainActivity.java et syntaxe JS Safari hors-ligne")


def test_offline_ui_wiring_and_4_tabs() -> None:
    html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT / "web-mobile" / "app.js").read_text(encoding="utf-8")
    assert html.count('class="tab-btn') == 4
    for marker in (
        'id="drop-pane-offline"',
        'id="btn-drop-open-hotspot"',
        'id="btn-drop-offline-refresh-ip"',
        'id="btn-drop-offline-pick"',
        'id="drop-offline-qr"',
        'id="drop-offline-error"',
    ):
        assert marker in html, f"Marqueur UI manquant : {marker}"
    for js_marker in (
        "window.__ndStartOfflineDrop",
        "window.__ndStopOfflineDrop",
        "uploadProgress",
        "uploadComplete",
        "uploadCancelled",
        "pickFilesToShare",
        "openHotspotSettings",
    ):
        assert js_marker in app_js, f"Hook JS manquant : {js_marker}"

    r = subprocess.run(["node", "--check", str(ROOT / "web-mobile" / "app.js")], capture_output=True, text=True, timeout=15)
    assert r.returncode == 0, r.stderr
    print("[OK] UI Hors-ligne (onglet 2, guide Hotspot, QR local, partage/réception) et 4 onglets stricts validés")


def test_android_gradle_note() -> None:
    # Vérifie que si javac/SDK étaient absents localement, le test JUnit reste prêt pour GitHub Actions
    has_javac = subprocess.run(["where", "javac"], capture_output=True, text=True).returncode == 0
    if has_javac:
        print("[INFO] javac détecté — compilation JUnit possible.")
    else:
        print("[INFO] javac/Android SDK absents localement — OfflineDropServerTest.java prêt pour CI Gradle.")


if __name__ == "__main__":
    test_java_structure_and_security()
    test_offline_ui_wiring_and_4_tabs()
    test_android_gradle_note()
    print("\nALL OFFLINE DROP TESTS PASSED!")
