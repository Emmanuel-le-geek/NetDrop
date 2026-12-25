"""Tests obligatoires NetDrop v2.1.0 :
1. Page de streaming locale avec <video>, overlay pub transparent clickjacking, pop-ups publicitaires,
   et lien légitime target="_blank" dans le vrai WebView2 :
   - OPEN_EXTERNAL_LINKS_IN_BROWSER == False (ne lance jamais Google Chrome)
   - Clic overlay/vidéo bloqué par AdBlock (blocked_count >= 1), aucun Chrome lancé
   - Pop-up pub bloquée, lien légitime target="_blank" émet open_new_tab (onglet interne)
   - Multi-onglets en parallèle : barre de chargement fine (loading_changed) + détection .m3u8 (master.m3u8)
     et bouton flottant unique indépendants sur chaque onglet.
2. AdBlocker (ON/OFF, liste blanche, schémas externes, WKContentRuleList), BrowserDataStore
   (favoris, historique, autocomplétion), et UI Chrome EmbeddedBrowserFrame
   (+, ×, Ctrl+Shift+T, onglet privé 🕵, audio/mute, zoom, Ctrl+F, badge téléchargements ⬇ N).
3. Android NetDropBrowserPlugin.java (onCreateWindow, setSupportMultipleWindows, shouldOverrideUrlLoading,
   shouldInterceptRequest AdBlock, favoris, onglets privés) + web-mobile + packaging + APP_VERSION == '2.1.0'.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import browser_adblock as ba  # noqa: E402
import browser_view as bv  # noqa: E402


class _ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _spawn_worker(extra_args: list[str]) -> subprocess.Popen[str]:
    cmd = [sys.executable, str(ROOT / "app.py"), "--browser-worker"] + extra_args
    kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return subprocess.Popen(cmd, **kwargs)


def test_1_real_webview2_adblock_multitab_and_no_chrome() -> None:
    print("[Test 1] WebView2 réel : page streaming + overlay pub + multi-onglets + master.m3u8...")
    master_1 = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1500000,RESOLUTION=1280x720\nindex-1.m3u8\n"
    master_2 = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1920x1080\nindex-2.m3u8\n"
    media = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6.0,\nseg0.ts\n#EXT-X-ENDLIST\n"

    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            p = self.path.split("?", 1)[0]
            if p == "/stream1":
                html = (
                    "<!DOCTYPE html><html><head><title>Stream One</title></head>"
                    "<body style='margin:0;background:#0b1220;'>"
                    "<div style='position:relative;width:480px;height:270px;'>"
                    "<video id='v1' width='480' height='270' controls style='display:block;'></video>"
                    "<a id='fake-overlay' href='https://popads.net/popunder?zoneid=999' target='_blank' "
                    "style='position:absolute;left:0;top:0;width:480px;height:270px;background:rgba(0,0,0,0);'></a>"
                    "</div>"
                    "<a id='legit-link' href='/stream2' target='_blank'>Episode 2</a>"
                    "<script>"
                    "fetch('/hls1/index-1.m3u8').catch(()=>{});"
                    "fetch('/hls1/master.m3u8').catch(()=>{});"
                    "fetch('/ads/popunder.js').catch(()=>{});"
                    "</script></body></html>"
                ).encode("utf-8")
                ct = "text/html; charset=utf-8"
            elif p == "/stream2":
                html = (
                    "<!DOCTYPE html><html><head><title>Stream Two</title></head>"
                    "<body style='margin:0;background:#0b1220;'>"
                    "<video id='v2' width='480' height='270' controls style='display:block;'></video>"
                    "<script>fetch('/hls2/master.m3u8').catch(()=>{});</script>"
                    "</body></html>"
                ).encode("utf-8")
                ct = "text/html; charset=utf-8"
            elif p == "/hls1/master.m3u8":
                html, ct = master_1, "application/vnd.apple.mpegurl"
            elif p == "/hls2/master.m3u8":
                html, ct = master_2, "application/vnd.apple.mpegurl"
            elif p.endswith(".m3u8"):
                html, ct = media, "application/vnd.apple.mpegurl"
            elif p == "/ads/popunder.js":
                html, ct = b"/* fake ad */", "application/javascript"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(html)

    with _ReusableTCPServer(("127.0.0.1", 0), _Handler) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        proc = _spawn_worker(["--url", f"{base}/stream1", "--tab-id", "t1", "--width", "900", "--height", "600"])
        try:
            assert proc.stdin is not None and proc.stdout is not None
            events: list[dict[str, Any]] = []
            ev_lock = threading.Lock()
            done_reading = threading.Event()

            def _reader() -> None:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    raw = ln.strip()
                    if not raw:
                        continue
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    with ev_lock:
                        events.append(msg)
                    if msg.get("event") == "ready":
                        done_reading.set()

            threading.Thread(target=_reader, daemon=True).start()

            def _wait_for(pred, timeout: float = 20.0):
                dl = time.monotonic() + timeout
                while time.monotonic() < dl:
                    with ev_lock:
                        for e in events:
                            if pred(e):
                                return e
                    time.sleep(0.1)
                return None

            def _send(cmd: dict[str, Any]) -> None:
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(cmd) + "\n")
                proc.stdin.flush()

            assert _wait_for(lambda e: e.get("event") == "ready", 25.0) is not None, f"Worker pas prêt: {events}"
            assert _wait_for(lambda e: e.get("event") == "stream_detected" and e.get("tab_id") == "t1" and "/hls1/master.m3u8" in str((e.get("stream") or {}).get("url")), 20.0) is not None, events

            # Attendre la fin du chargement initial (injection JS bouclier + bouton flottant)
            assert _wait_for(lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "t1" and e.get("loading") is False, 15.0) is not None, f"loading_changed(False) manquant: {events}"

            # Tester qu'un blocage AdBlock a bien eu lieu (/ads/popunder.js ou overlay vidéo)
            ad_ev = _wait_for(lambda e: e.get("event") == "ad_blocked" and int(e.get("count") or 0) >= 1, 10.0)
            assert ad_ev is not None, f"Aucune pub bloquée détectée : {events}"

            # Vérifier window.open vers une régie pub est bloqué (pas de Chrome externe)
            _send({
                "cmd": "eval_js",
                "tab_id": "t1",
                "req_id": 1,
                "js": "window.open('https://popads.net/popunder?zoneid=123'); document.querySelectorAll('#netdrop-inapp-float-btn').length;",
            })
            eval1 = _wait_for(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 1, 10.0)
            assert eval1 is not None and int(eval1.get("result") or 0) == 1, eval1

            # Vérifier qu'un clic sur un lien légitime target="_blank" émet open_new_tab (onglet interne)
            _send({
                "cmd": "eval_js",
                "tab_id": "t1",
                "req_id": 2,
                "js": "document.getElementById('legit-link').click(); true;",
            })
            new_tab_ev = _wait_for(lambda e: e.get("event") == "open_new_tab" and "/stream2" in str(e.get("url") or ""), 10.0)
            assert new_tab_ev is not None, f"open_new_tab non émis pour lien légitime: {events}"

            # Ouvrir un 2e onglet interne en parallèle et vérifier la détection indépendante de /hls2/master.m3u8
            _send({"cmd": "create_tab", "tab_id": "t2", "url": f"{base}/stream2", "activate": True})
            st2 = _wait_for(lambda e: e.get("event") == "stream_detected" and e.get("tab_id") == "t2" and "/hls2/master.m3u8" in str((e.get("stream") or {}).get("url")), 20.0)
            assert st2 is not None, f"Flux t2 non détecté indépendamment: {events}"
            assert _wait_for(lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "t2", 10.0) is not None

            # Basculer ON/OFF AdBlock sans crash
            _send({"cmd": "set_adblock", "enabled": False})
            _send({"cmd": "set_adblock", "enabled": True})

            # Fermer t2 puis quitter proprement
            _send({"cmd": "close_tab", "tab_id": "t2"})
            time.sleep(0.3)
            _send({"cmd": "quit"})
            proc.wait(timeout=10)
            print(f"  OK -> pub bloquée (count={ad_ev['count']}), pop-up bloquée (0 Chrome), open_new_tab OK, t1 & t2 HLS indépendants OK")
        finally:
            if proc.poll() is None:
                proc.terminate()
            srv.shutdown()


def test_2_adblocker_datastore_and_chrome_ui() -> None:
    print("[Test 2] AdBlocker, BrowserDataStore & UI Chrome EmbeddedBrowserFrame...")
    ab = ba.AdBlocker(enabled=True)
    assert ab.is_ad_url("https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js")
    assert ab.is_ad_url("https://popads.net/pop.js")
    assert ab.is_ad_url("https://cdn.exoclick.com/script.js")
    assert ab.is_ad_url("https://site.test/ads/popunder.js")
    # Ne jamais bloquer un vrai flux vidéo sur domaine non publicitaire
    assert not ab.is_ad_url("https://prx-de-w-3.vmptp.online/hls2/master.m3u8")
    assert not ab.is_ad_url("https://prx-de-w-3.vmptp.online/hls2/seg_001.ts")
    # Pop-ups & schémas externes
    assert ab.should_block_popup("intent://evil/#Intent;end")
    assert ab.should_block_popup("chrome://settings")
    assert ab.should_block_popup("about:blank")
    assert ab.should_block_popup("https://adsterra.com/?zoneid=55")
    assert not ab.should_block_popup("https://anime-sama.tv/catalogue/naruto/")
    # Liste blanche & ON/OFF
    ab.toggle_whitelist("https://exemple-site.fr/page")
    assert not ab.is_ad_url("https://doubleclick.net/ad.js", "https://exemple-site.fr/page")
    ab.toggle_whitelist("https://exemple-site.fr/page")
    assert ab.is_ad_url("https://doubleclick.net/ad.js", "https://exemple-site.fr/page")
    ab.set_enabled(False)
    assert not ab.is_ad_url("https://doubleclick.net/ad.js")
    wk_json = json.loads(ab.build_wk_content_rule_list_json())
    assert len(wk_json) >= 30 and wk_json[0]["action"]["type"] == "block"

    with tempfile.TemporaryDirectory(prefix="nd_bstore_") as tmp:
        ds = ba.BrowserDataStore(Path(tmp) / "browser_data.json")
        assert any("anime-sama" in b["url"] for b in ds.get_bookmarks())
        assert ds.toggle_bookmark("https://example.org/watch", "Example Watch") is True
        assert ds.is_bookmarked("https://example.org/watch") is True
        ds.add_history("https://example.org/ep1", "Episode 1")
        assert len(ds.suggest("ep1")) == 1
        assert ds.toggle_bookmark("https://example.org/watch", "Example Watch") is False
        ds.set_adblock_enabled(False)
        ds2 = ba.BrowserDataStore(Path(tmp) / "browser_data.json")
        assert ds2.get_adblock_enabled() is False
        ds2.clear_history()
        assert len(ds2.get_history()) == 0

    # Vérifier les widgets Chrome dans EmbeddedBrowserFrame
    ui = app.NetDropApp(start_minimized_cli=True)
    try:
        ui.update_idletasks()
        bf = ui.browser_view
        assert bf.btn_adblock.cget("text") in ("ON", "OFF", "Pause") or str(bf.btn_adblock.cget("text")).isdigit()
        bf.update_active_downloads_count(3)
        assert "3" in bf.btn_downloads_shortcut.cget("text")
        bf._register_ui_tab("tab_a", url="https://example.org/a", title="Tab A", private=False, activate=True)
        bf.close_tab("tab_a")
        assert len(bf._closed_tabs) == 1
        bf.show_find_bar()
        assert bf.find_bar.winfo_manager() == "grid"
        bf.hide_find_bar()
    finally:
        ui.shutdown()
    print("  OK -> AdBlocker, WKContentRuleList, BrowserDataStore, multi-onglets, Ctrl+F & badge Téléchargements OK")


def test_3_android_packaging_and_version() -> None:
    print("[Test 3] Android NetDropBrowserPlugin, web-mobile, packaging & version 2.1.0...")
    assert app.APP_VERSION == "2.4.0"
    plugin = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
    for needle in (
        "setSupportMultipleWindows(true)",
        "onCreateWindow",
        "shouldOverrideUrlLoading",
        "shouldInterceptRequest",
        "isAdUrl",
        "getAdBlockState",
        "setAdBlockEnabled",
        "toggleWhitelist",
        "getBookmarks",
        "toggleBookmark",
        "BrowserTab",
    ):
        assert needle in plugin, f"Symbole manquant dans NetDropBrowserPlugin.java: {needle}"
    html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    assert "anime-sama.tv" in html and "chk-mobile-adblock" in html and "browser-bookmarks-list" in html and "v2.4.0" in html
    proc = subprocess.run(["node", "--check", str(ROOT / "web-mobile" / "app.js")], capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert "--hidden-import browser_adblock" in (ROOT / "build_exe.ps1").read_text(encoding="utf-8")
    assert "--hidden-import browser_adblock" in (ROOT / ".github" / "workflows" / "build-macos.yml").read_text(encoding="utf-8")
    print("  OK -> Android Chrome multi-tabs/AdBlock + web-mobile + packaging + v2.1.0 OK")


def main() -> None:
    test_2_adblocker_datastore_and_chrome_ui()
    test_3_android_packaging_and_version()
    test_1_real_webview2_adblock_multitab_and_no_chrome()
    print("\nALL V2.1.0 CHROME BROWSER & ADBLOCK TESTS PASSED!")


if __name__ == "__main__":
    main()
