"""Tests obligatoires NetDrop v2.6.0 :
1. Navigateur intégré WebView2 réel avec iframe cross-origin (2 ports locaux distincts
   simulant anime-sama.tv + ansembed.net) :
   - Le bouton flottant #netdrop-inapp-float-btn NE DÉPASSE PAS à droite (rect.right <= innerWidth, width <= 180)
   - Clic sur le bouton flottant (via window.chrome.webview.postMessage) -> download_request
     contenant le VRAI master.m3u8 + Referer + titre de la page
   - Clic sur le bouton "Télécharger" de la barre d'outils -> download_request (avec et sans flux détecté)
   - Ouverture réelle de DownloadInfoDialog et démarrage propre.
2. Stabilité au pixel près (0 px de décalage) de l'interface navigateur :
   - Barre d'onglets (38px), barre d'outils (44px), barre de favoris (30px)
   - Position & largeur de entry_url et btn_new_tab (+) figées lors des transitions
     HLS ON/OFF, AdBlock ON/42/OFF, Téléchargements 0/5, titre 60 car., chargement True/False.
3. Icônes vectorielles colorées (dégradé, halo, rotation) + relief Glass 3D PC & Mobile
   + vérification Android NetDropBrowserPlugin.java & version 2.6.0.
"""

from __future__ import annotations

import http.server
import json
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
import ui_icons  # noqa: E402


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


def test_1_webview2_cross_origin_buttons_and_bounds() -> None:
    print("[Test 1] WebView2 réel : iframe cross-origin, bouton flottant non coupé, 2 boutons Télécharger...")
    master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1800000,RESOLUTION=1920x1080\nindex.m3u8\n"
    media = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6.0,\nseg0.ts\n#EXT-X-ENDLIST\n"

    # Serveur 2 = lecteur embed cross-origin (simule ansembed.net)
    class _EmbedHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            p = self.path.split("?", 1)[0]
            if p == "/embed":
                html = (
                    "<!DOCTYPE html><html><head><title>Embed</title></head>"
                    "<body style='margin:0;background:#000;'>"
                    "<video id='v' width='640' height='360' controls></video>"
                    "<script>"
                    "fetch('/hls/index.m3u8').catch(()=>{});"
                    "fetch('/hls/master.m3u8').catch(()=>{});"
                    "</script></body></html>"
                ).encode("utf-8")
                ct = "text/html; charset=utf-8"
            elif p == "/hls/master.m3u8":
                html, ct = master, "application/vnd.apple.mpegurl"
            elif p.endswith(".m3u8"):
                html, ct = media, "application/vnd.apple.mpegurl"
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

    with _ReusableTCPServer(("127.0.0.1", 0), _EmbedHandler) as embed_srv:
        embed_port = embed_srv.server_address[1]
        threading.Thread(target=embed_srv.serve_forever, daemon=True).start()

        # Serveur 1 = page principale (simule anime-sama.tv)
        class _HostHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                p = self.path.split("?", 1)[0]
                if p == "/episode1":
                    html = (
                        "<!DOCTYPE html><html><head><title>Dragon Ball Super - Episode 1</title></head>"
                        "<body style='margin:0;background:#0b0f17;'>"
                        "<video id='mainv' width='640' height='360' controls style='display:block;'></video>"
                        f"<iframe id='emb' src='http://127.0.0.1:{embed_port}/embed' width='640' height='360' frameborder='0'></iframe>"
                        "</body></html>"
                    ).encode("utf-8")
                elif p == "/plain":
                    html = (
                        "<!DOCTYPE html><html><head><title>Page Sans Flux</title></head>"
                        "<body><h1>Simple page</h1></body></html>"
                    ).encode("utf-8")
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(html)

        with _ReusableTCPServer(("127.0.0.1", 0), _HostHandler) as host_srv:
            host_port = host_srv.server_address[1]
            threading.Thread(target=host_srv.serve_forever, daemon=True).start()

            proc = _spawn_worker(["--url", f"http://127.0.0.1:{host_port}/episode1", "--tab-id", "t1", "--width", "760", "--height", "540"])
            try:
                assert proc.stdin is not None and proc.stdout is not None
                events: list[dict[str, Any]] = []
                ev_lock = threading.Lock()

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

                assert _wait_for(lambda e: e.get("event") == "ready", 25.0) is not None, events
                assert _wait_for(lambda e: e.get("event") == "loading_changed" and e.get("loading") is False, 15.0) is not None, events
                st = _wait_for(lambda e: e.get("event") == "stream_detected" and "/hls/master.m3u8" in str((e.get("stream") or {}).get("url")), 15.0)
                assert st is not None, f"master.m3u8 non capté depuis iframe cross-origin : {events}"

                # Vérifier position et bornes du bouton flottant (NE DOIT PAS dépasser à droite)
                _send({
                    "cmd": "eval_js",
                    "tab_id": "t1",
                    "req_id": 10,
                    "js": "var b=document.getElementById('netdrop-inapp-float-btn'); var r=b?b.getBoundingClientRect():null; JSON.stringify({exists:!!b,w:r?r.width:0,right:r?r.right:0,iw:window.innerWidth,top:r?r.top:0});",
                })
                ev_box = _wait_for(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 10, 10.0)
                assert ev_box is not None, events
                box = json.loads(ev_box["result"])
                assert box["exists"] is True, box
                assert box["w"] <= 180.5, f"Bouton flottant trop large : {box}"
                assert box["right"] <= box["iw"] - 6, f"Bouton flottant coupé à droite : {box}"
                assert box["top"] >= 8 and box["top"] <= 20, box

                # 1) Clic sur le bouton flottant -> doit émettre download_request avec master.m3u8 + Referer + titre
                _send({
                    "cmd": "eval_js",
                    "tab_id": "t1",
                    "req_id": 11,
                    "js": "var sp=document.querySelector('#netdrop-inapp-float-btn span'); sp && sp.click(); true;",
                })
                dl_float = _wait_for(lambda e: e.get("event") == "download_request" and e.get("req_id") is None, 10.0)
                assert dl_float is not None, f"Clic bouton flottant sans download_request : {events}"
                pl_f = dl_float.get("payload") or {}
                assert "/hls/master.m3u8" in str(pl_f.get("url")), pl_f
                assert "Dragon Ball Super" in str(pl_f.get("title")), pl_f
                assert str(pl_f.get("http_headers", {}).get("Referer") or ""), pl_f

                # 2) Clic sur bouton barre d'outils (download_current) -> download_request avec req_id
                _send({"cmd": "download_current", "tab_id": "t1", "req_id": 77})
                dl_tb = _wait_for(lambda e: e.get("event") == "download_request" and e.get("req_id") == 77, 10.0)
                assert dl_tb is not None, f"Bouton barre d'outils sans download_request : {events}"
                assert "/hls/master.m3u8" in str((dl_tb.get("payload") or {}).get("url")), dl_tb

                # 3) Page sans flux -> bascule automatiquement sur l'URL de la page courante
                _send({"cmd": "navigate", "tab_id": "t1", "url": f"http://127.0.0.1:{host_port}/plain"})
                assert _wait_for(lambda e: e.get("event") == "url_changed" and "/plain" in str(e.get("url") or ""), 15.0) is not None
                _send({"cmd": "download_current", "tab_id": "t1", "req_id": 88})
                dl_plain = _wait_for(lambda e: e.get("event") == "download_request" and e.get("req_id") == 88, 10.0)
                assert dl_plain is not None and f"http://127.0.0.1:{host_port}/plain" in str((dl_plain.get("payload") or {}).get("url")), dl_plain

                _send({"cmd": "quit"})
                proc.wait(timeout=10)
                print(f"  OK -> floatBtn={box}, floatClick=master.m3u8+title+Referer, toolbarClick=OK, fallbackPageURL=OK")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                host_srv.shutdown()
        embed_srv.shutdown()


def test_2_zero_pixel_layout_shift_and_dialog_open() -> None:
    print("[Test 2] Stabilité 0px des barres du navigateur + ouverture DownloadInfoDialog...")
    with tempfile.TemporaryDirectory() as tmp:
        orig_cfg = app.get_config_path
        app.get_config_path = lambda: Path(tmp) / "config.json"  # type: ignore[assignment]
        try:
            ui = app.NetDropApp(start_minimized_cli=False)
            try:
                ui.deiconify()
                ui.geometry("1200x780+40+40")
                ui.tabs.set("Navigateur")
                ui.update()
                bf = ui.browser_view
                bf.update_idletasks()
                ui.update()

                # Mesures de référence
                def _snap() -> dict[str, int]:
                    bf.update_idletasks()
                    ui.update()
                    return {
                        "tab_h": bf.tab_strip.winfo_height(),
                        "nav_h": bf.nav_bar.winfo_height(),
                        "bm_h": bf.bookmarks_bar.winfo_height(),
                        "url_x": bf.entry_url.winfo_x(),
                        "url_w": bf.entry_url.winfo_width(),
                        "plus_x": bf.btn_new_tab.winfo_x(),
                        "host_y": bf.host_frame.winfo_y(),
                    }

                base = _snap()
                assert base["tab_h"] == 38, base
                assert base["nav_h"] == 44, base
                assert base["bm_h"] == 30, base

                # Déclencher toutes les transitions dynamiques possibles
                t = bf._tabs[bf._active_tab_id]
                t["title"] = "Dragon Ball Super - Episode 109 ULTRA INSTINCT VERY LONG TITLE 60+ CHARS"
                t["stream"] = {"url": "https://cdn.example/hls/master.m3u8", "kind": "hls", "is_master": True}
                t["blocked"] = 42
                t["loading"] = True
                bf._render_tab_strip()
                bf._sync_toolbar_to_active_tab()
                bf.update_active_downloads_count(5)
                bf.loading_bar.set(0.65)
                after_on = _snap()
                assert after_on == base, f"Décalage pixel détecté (ON) : base={base} != after={after_on}"

                # Transition inverse (OFF / 0 / titre court)
                t["title"] = "Home"
                t["stream"] = None
                t["blocked"] = 0
                t["loading"] = False
                bf._render_tab_strip()
                bf._sync_toolbar_to_active_tab()
                bf.update_active_downloads_count(0)
                bf.loading_bar.set(0.0)
                after_off = _snap()
                assert after_off == base, f"Décalage pixel détecté (OFF) : base={base} != after={after_off}"

                # Vérifier que browser_enqueue ouvre bien DownloadInfoDialog
                ui.config_data["show_download_popups"] = True
                ui._handle_engine_event({
                    "type": "browser_enqueue",
                    "url": "https://example.org/hls/master.m3u8",
                    "title": "Dragon Ball Super - Episode 1",
                    "source": "inapp_browser",
                    "http_headers": {"Referer": "https://anime-sama.tv/"},
                    "master_url": "https://example.org/hls/master.m3u8",
                })
                dlg = ui._active_info_dialogs.get("https://example.org/hls/master.m3u8")
                assert dlg is not None and dlg.winfo_exists(), "DownloadInfoDialog ne s'est pas ouverte !"
                dlg.destroy()

                print(f"  OK -> 0 px de décalage sur {base} + DownloadInfoDialog OK")
            finally:
                ui.shutdown()
        finally:
            app.get_config_path = orig_cfg  # type: ignore[assignment]


def test_3_3d_icons_glass_css_and_version() -> None:
    print("[Test 3] Icônes colorées dégradé/halo/rotation, Glass 3D PC/Android & v2.6.0...")
    assert app.APP_VERSION == "2.6.0"
    i_grad = ui_icons.get_pil_icon("download", 24, "#60A5FA", color_end="#2563EB", glow=True)
    i_rot = ui_icons.get_pil_icon("refresh", 24, "#60A5FA", color_end="#2563EB", rotation_deg=72)
    assert i_grad.size == (24, 24) and i_grad.getbbox() is not None
    assert i_rot.size == (24, 24) and i_rot.getbbox() is not None

    css = (ROOT / "web-mobile" / "styles.css").read_text(encoding="utf-8")
    html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    java = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
    assert "linear-gradient(180deg, #131D31 0%, #0B1120 100%)" in css
    assert "linear-gradient(180deg, #60A5FA 0%, #3B82F6 45%, #2563EB 100%)" in css
    assert "pulseGlow" in css and "iconBounce" in css
    assert "ndGradBlue" in html and "v2.6.0" in html
    assert "max-width:180px" in java and "#10B981" in java and "#052e16" not in java
    print("  OK -> Icônes 3D/dégradé/rotation, CSS Glass 3D Android, NetDropBrowserPlugin & v2.6.0 OK")


def main() -> None:
    test_3_3d_icons_glass_css_and_version()
    test_2_zero_pixel_layout_shift_and_dialog_open()
    test_1_webview2_cross_origin_buttons_and_bounds()
    print("\nALL V2.6.0 BROWSER DOWNLOAD, ZERO-SHIFT & GLASS 3D TESTS PASSED!")


if __name__ == "__main__":
    main()
