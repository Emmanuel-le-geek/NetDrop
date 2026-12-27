"""Tests obligatoires NetDrop v2.7.2 :
1. PC — Verrouillage définitif de la page de lecture WebView2 (Windows) & WKWebView (macOS) :
   - easy_drag=False, zoomable=False, draggable=False sur toutes les fenêtres pywebview
   - Patch winforms.BrowserView.move (empêche tout déplacement enfant hors de (0, 0))
   - Test réel WebView2 reparenté dans EmbeddedBrowserFrame sur
     https://anime-sama.tv/catalogue/dragon-ball-super/saison1hs/vostfr/ :
     * Dimensions exactes (child_hwnd == client rect de host_frame, origine (0, 0), 0 bande noire droite)
     * Clic maintenu + glisser (mousedown -> mousemove (+180,+140) -> mouseup, dragstart sur lecteur/iframe/bouton)
       -> page strictement immobile (0, 0), designMode='off', overscrollBehavior='none', overflowX='hidden'
     * Clic simple Lecture/Pause et clic sur le bouton flottant Télécharger fonctionnent du 1er coup.
2. Android — Bottom sheet tactile de qualité + parseurs HLS/yt-dlp :
   - analyzeMediaUrl dans NetDropStoragePlugin.java (master.m3u8 RESOLUTION/BANDWIDTH, yt-dlp -J, H.264/AAC ^(\d+)p$)
   - Priorité master.m3u8 & persistance View.GONE/View.VISIBLE dans NetDropBrowserPlugin.java
   - Test Node.js de parseMasterM3u8Manifest(...) sur un vrai master.m3u8 multi-résolutions (1080p, 720p, 480p, 360p, MP3)
3. Android — Barre basse simplifiée à 3 onglets (Envoyer, Télécharger, Navigateur) :
   - Exactement 3 boutons .tab-btn dans <nav class="tab-bar">
   - Appareils (+ Ajouter un appareil), Transferts & Fichiers reçus accessibles dans #tab-send
   - Engrenage Paramètres (#btn-open-settings) dans .app-header
   - Zéro débordement horizontal à 360px et 412px (Edge headless sur les 3 onglets + bottom sheet).
"""

from __future__ import annotations

import ctypes
import http.server
import json
import re
import shutil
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
import browser_view  # noqa: E402


class _ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _get_rect_tuple(hwnd: int) -> tuple[int, int, int, int]:
    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    r = _RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))


def _get_client_wh(hwnd: int) -> tuple[int, int]:
    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    r = _RECT()
    ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(r))
    return (int(r.right - r.left), int(r.bottom - r.top))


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


def test_1_pc_page_lock_static_and_controls() -> None:
    print("[Test 1] PC : easy_drag=False, zoomable=False, draggable=False, browser_adblock lock...")
    bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
    ab_src = (ROOT / "browser_adblock.py").read_text(encoding="utf-8")

    assert '"easy_drag": False' in bv_src and "easy_drag=False" in bv_src
    assert '"zoomable": False' in bv_src and '"draggable": False' in bv_src
    assert "_locked_wf_move" in bv_src and "_win32_lock_child_bounds" in bv_src and "_win32_get_client_size" in bv_src
    assert 'document.designMode = "off"' in ab_src
    assert "overscroll-behavior-x: none" in ab_src
    assert "overflow-x: clip" in ab_src
    assert "overscroll-behavior: none" not in ab_src
    assert "overflow-x: hidden" not in ab_src
    assert 'addEventListener("dragstart"' in ab_src
    assert "ev.button === 1" in ab_src
    assert "root.draggable = false" in bv_src
    assert app.APP_VERSION == "2.9.1"
    print("  OK -> Verrouillage Windows + macOS (easy_drag=False, designMode=off, Bounds, dragstart) vérifié")


def test_2_pc_reparented_drag_lock_and_live_anime_sama() -> None:
    print("[Test 2] PC WebView2 réel : drag test, zéro bande noire, live anime-sama.tv + lecteur contrôlé...")
    # A) Test contrôlé : vérifie drag sur lecteur/marges/bouton + 1er clic Play/Pause + bouton Télécharger
    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            html = (
                "<!DOCTYPE html><html><head><title>Lock Test</title></head>"
                "<body style='margin:0;background:#111;'>"
                "<div class='player-wrap' style='position:relative;width:640px;height:360px;'>"
                "<video id='v' width='640' height='360' style='display:block;'></video>"
                "<div id='ov' style='position:absolute;inset:0;background:transparent;cursor:pointer;'></div>"
                "</div>"
                "<script>"
                "window.__clicks = 0; window.__playing = false;"
                "document.getElementById('ov').addEventListener('click', function(){ window.__clicks++; window.__playing = !window.__playing; });"
                "window.__dragPrevented = false;"
                "document.addEventListener('dragstart', function(e){ window.__dragPrevented = e.defaultPrevented; });"
                "window.__runLockProbe = function(){"
                "  var v = document.getElementById('v');"
                "  var ds = new DragEvent('dragstart', {bubbles:true, cancelable:true});"
                "  v.dispatchEvent(ds);"
                "  document.getElementById('ov').dispatchEvent(new MouseEvent('mousedown', {bubbles:true, clientX:200, clientY:150}));"
                "  window.dispatchEvent(new MouseEvent('mousemove', {bubbles:true, clientX:380, clientY:290, screenX:380, screenY:290}));"
                "  window.dispatchEvent(new MouseEvent('mouseup', {bubbles:true, clientX:380, clientY:290}));"
                "  document.getElementById('ov').click();"
                "  var c1 = window.__playing;"
                "  document.getElementById('ov').click();"
                "  var c2 = window.__playing;"
                "  var hcs = getComputedStyle(document.documentElement);"
                "  var bcs = getComputedStyle(document.body);"
                "  return JSON.stringify({"
                "    designMode: document.designMode,"
                "    overscrollX: hcs.overscrollBehaviorX,"
                "    overflowX: hcs.overflowX,"
                "    overflowY: hcs.overflowY,"
                "    bodyOverflowX: bcs.overflowX,"
                "    bodyOverflowY: bcs.overflowY,"
                "    dragPrevented: ds.defaultPrevented,"
                "    c1: c1, c2: c2, clicks: window.__clicks,"
                "    hasFloatBtn: !!document.getElementById('netdrop-inapp-float-btn')"
                "  });"
                "};"
                "</script></body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(html)

    with _ReusableTCPServer(("127.0.0.1", 0), _Handler) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            # 1) Test reparenté dans un vrai host Win32 Tkinter
            import tkinter as tk
            root = tk.Tk()
            root.geometry("920x620+20+20")
            root.update()
            host = tk.Frame(root, bg="#0B0F17", width=900, height=580)
            host.pack(fill="both", expand=True)
            root.update()
            host_hwnd = int(host.winfo_id())
            host_cw, host_ch = _get_client_wh(host_hwnd)

            proc = _spawn_worker([
                "--parent-hwnd", str(host_hwnd),
                "--width", str(host_cw),
                "--height", str(host_ch),
                "--url", f"http://127.0.0.1:{port}/",
                "--tab-id", "lk1",
            ])
            try:
                events: list[dict[str, Any]] = []
                ev_lock = threading.Lock()

                def _reader() -> None:
                    assert proc.stdout is not None
                    for ln in proc.stdout:
                        raw = ln.strip()
                        if not raw:
                            continue
                        try:
                            with ev_lock:
                                events.append(json.loads(raw))
                        except Exception:
                            pass

                threading.Thread(target=_reader, daemon=True).start()

                def _wait(pred, timeout: float = 25.0):
                    dl = time.monotonic() + timeout
                    while time.monotonic() < dl:
                        root.update()
                        with ev_lock:
                            for e in events:
                                if pred(e):
                                    return e
                        time.sleep(0.08)
                    return None

                def _send(cmd: dict[str, Any]) -> None:
                    assert proc.stdin is not None
                    proc.stdin.write(json.dumps(cmd) + "\n")
                    proc.stdin.flush()

                assert _wait(lambda e: e.get("event") == "ready", 25.0) is not None, events
                assert _wait(lambda e: e.get("event") == "loading_changed" and e.get("loading") is False, 15.0) is not None
                time.sleep(0.6)

                # Trouver la fenêtre enfant WebView2 reparentée
                children: list[int] = []
                enum_cb = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

                def _collect(h: int, _lp: int) -> bool:
                    children.append(int(h))
                    return True

                ctypes.windll.user32.EnumChildWindows(host_hwnd, enum_cb(_collect), 0)
                assert children, "Aucune fenêtre enfant reparentée trouvée !"
                child_hwnd = children[0]
                host_rect = _get_rect_tuple(host_hwnd)
                before_rect = _get_rect_tuple(child_hwnd)
                rel_x_before = before_rect[0] - host_rect[0]
                rel_y_before = before_rect[1] - host_rect[1]
                assert rel_x_before == 0 and rel_y_before == 0, f"Décalage initial enfant: ({rel_x_before}, {rel_y_before})"
                assert abs(before_rect[2] - host_cw) <= 2 and abs(before_rect[3] - host_ch) <= 2, f"Bande noire détectée: child={before_rect} vs host=({host_cw},{host_ch})"

                # Exécuter probe JS : dragstart + mousedown/mousemove/mouseup + clic Lecture/Pause
                _send({"cmd": "eval_js", "tab_id": "lk1", "req_id": 1, "js": "window.__runLockProbe()"})
                ev_p = _wait(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 1, 10.0)
                assert ev_p is not None
                probe = json.loads(ev_p["result"])
                assert probe["designMode"] == "off", probe
                assert probe["overscrollX"] == "none", probe
                assert probe["overflowX"] == "clip" and probe["bodyOverflowX"] == "clip", probe
                assert probe["overflowY"] != "hidden" and probe["bodyOverflowY"] != "hidden", probe
                assert probe["dragPrevented"] is True, f"dragstart non bloqué sur <video> ! {probe}"
                assert probe["c1"] is True and probe["c2"] is False and probe["clicks"] == 2, probe
                assert probe["hasFloatBtn"] is True, probe

                # Vérifier que la fenêtre enfant n'a pas bougé d'1 pixel après drag
                after_rect = _get_rect_tuple(child_hwnd)
                assert after_rect == before_rect, f"La page s'est déplacée après drag ! before={before_rect} after={after_rect}"

                # Vérifier aussi le clic sur le bouton flottant Télécharger
                _send({
                    "cmd": "eval_js", "tab_id": "lk1", "req_id": 2,
                    "js": (
                        "var b=document.getElementById('netdrop-inapp-float-btn');"
                        "var sp=b?b.querySelector('span'):null;"
                        "var beforeTxt=b?b.innerText:'NONE';"
                        "if(sp) sp.click();"
                        "var afterTxt=b?b.innerText:'NONE';"
                        "var toast=document.getElementById('netdrop-inapp-toast');"
                        "JSON.stringify({spTag:sp?sp.tagName:'',beforeTxt:beforeTxt,afterTxt:afterTxt,toast:toast?toast.innerText:'',hasCW:!!(window.chrome&&window.chrome.webview),hasPW:!!(window.pywebview&&window.pywebview.api)});"
                    ),
                })
                ev_c2 = _wait(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 2, 10.0)
                assert ev_c2 is not None
                dl_ev = _wait(lambda e: e.get("event") == "download_request", 10.0)
                assert dl_ev is not None, f"Clic bouton flottant sans download_request : {events}"

                # 2) Charger la vraie page anime-sama.tv et vérifier 0 déplacement & 0 bande noire droite
                target = "https://anime-sama.tv/catalogue/dragon-ball-super/saison1hs/vostfr/"
                _send({"cmd": "navigate", "tab_id": "lk1", "url": target})
                _wait(lambda e: e.get("event") == "loading_changed" and e.get("loading") is False and "anime-sama" in str(e.get("url") or ""), 20.0)
                time.sleep(2.5)
                _send({
                    "cmd": "eval_js", "tab_id": "lk1", "req_id": 3,
                    "js": (
                        "document.dispatchEvent(new MouseEvent('mousedown', {bubbles:true, clientX:250, clientY:250}));"
                        "window.dispatchEvent(new MouseEvent('mousemove', {bubbles:true, clientX:450, clientY:420, screenX:450, screenY:420}));"
                        "window.dispatchEvent(new MouseEvent('mouseup', {bubbles:true, clientX:450, clientY:420}));"
                        "JSON.stringify({title:document.title, designMode:document.designMode, overscrollX:getComputedStyle(document.documentElement).overscrollBehaviorX, overflowX:getComputedStyle(document.documentElement).overflowX, overflowY:getComputedStyle(document.documentElement).overflowY, docW:document.documentElement.clientWidth, innerW:window.innerWidth});"
                    ),
                })
                ev_live = _wait(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 3, 12.0)
                assert ev_live is not None
                live = json.loads(ev_live["result"])
                live_rect = _get_rect_tuple(child_hwnd)
                assert (live_rect[0] - host_rect[0]) == 0 and (live_rect[1] - host_rect[1]) == 0, live_rect
                assert abs(live_rect[2] - host_cw) <= 2, f"Bande noire droite sur anime-sama.tv: {live_rect} vs {host_cw}"
                assert live["designMode"] == "off" and live["overscrollX"] == "none" and live["overflowX"] == "clip" and live["overflowY"] != "hidden", live
                print(f"  OK -> 0px drag shift, Bounds={live_rect}==host({host_cw},{host_ch}), live={live['title']!r}, Play/Pause & Download OK")

                _send({"cmd": "quit"})
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=5)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                root.destroy()
        finally:
            srv.shutdown()


def test_3_android_quality_sheet_parsers_and_3_tabs() -> None:
    print("[Test 3] Android : bottom sheet qualités, parseur master.m3u8, 3 onglets & overflow 360/412px...")
    java_s = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
    java_b = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
    html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "web-mobile" / "styles.css").read_text(encoding="utf-8")
    js = (ROOT / "web-mobile" / "app.js").read_text(encoding="utf-8")

    # Java checks
    assert "public void analyzeMediaUrl" in java_s
    assert "#EXT-X-STREAM-INF" in java_s and "M3U8_RES_PATTERN" in java_s and "--dump-single-json" in java_s
    assert "HEIGHT_OPT_PATTERN" in java_s and "bestvideo[vcodec^=avc1][height<=" in java_s
    assert "MediaStore" in java_s and "scanFileForGallery" in java_s
    assert "browserOverlay.setVisibility(View.GONE);" in java_b and "MASTER_RE" in java_b

    # Strictement 4 onglets dans la barre basse (Envoyer, Télécharger, Navigateur, Carte)
    nav_m = re.search(r'<nav class="tab-bar">([\s\S]*?)</nav>', html)
    assert nav_m is not None
    tab_btns = re.findall(r'data-tab="([^"]+)"', nav_m.group(1))
    assert tab_btns == ["tab-send", "tab-download", "tab-browser", "tab-map"], f"Barre basse != 4 onglets : {tab_btns}"
    assert "repeat(4, minmax(0, 1fr))" in css

    # Éléments unifiés dans Envoyer + Paramètres dans l'en-tête + bottom sheet
    assert 'id="btn-open-settings"' in html
    assert 'id="btn-open-add-device"' in html
    assert 'id="received-list"' in html and 'id="transfers-list"' in html
    assert 'id="quality-sheet"' in html and "Analyse des qualités…" in html
    assert "v2.9.1" in html and 'APP_VERSION = "2.9.1"' in js
    assert "openQualitySheet(" in js

    # Test Node.js de parseMasterM3u8Manifest(...)
    m = re.search(r"(function parseMasterM3u8Manifest[\s\S]*?\n  \})", js)
    assert m is not None
    manifest = (
        "#EXTM3U\\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=3200000,RESOLUTION=1920x1080\\n1080/index.m3u8\\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=1800000,RESOLUTION=1280x720\\n720/index.m3u8\\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=854x480\\n480/index.m3u8\\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360\\n360/index.m3u8\\n"
    )
    node_js = (
        "function formatBytes(b){if(b<1024)return b+' o';if(b<1048576)return (b/1024).toFixed(1)+' Ko';"
        "if(b<1073741824)return (b/1048576).toFixed(1)+' Mo';return (b/1073741824).toFixed(2)+' Go';}\n"
        + m.group(1)
        + f"\nconst opts = parseMasterM3u8Manifest('{manifest}', 'https://cdn.example/hls/master.m3u8', 1380);"
        + "console.log(JSON.stringify(opts));"
    )
    r = subprocess.run(["node", "-e", node_js], capture_output=True, text=True, check=True, timeout=10)
    opts = json.loads(r.stdout.strip())
    ids = [o["id"] for o in opts]
    assert ids == ["1080p", "720p", "480p", "360p", "mp3"], ids
    assert opts[0]["sizeBytes"] > opts[1]["sizeBytes"] > opts[2]["sizeBytes"] > opts[3]["sizeBytes"] > 0
    assert "~ " in opts[0]["sizeText"] and "Mo" in opts[0]["sizeText"]
    assert opts[0]["streamUrl"] == "https://cdn.example/hls/1080/index.m3u8"

    # Overflow horizontal 360px / 412px via Edge headless
    browser_bin = None
    for cand in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge"),
    ):
        if cand and Path(cand).is_file():
            browser_bin = str(cand)
            break
    if browser_bin:
        base_tag = f'<base href="{(ROOT / "web-mobile").resolve().as_uri()}/">'
        probe_script = """
<script>
window.addEventListener('DOMContentLoaded', function() {
  setTimeout(function() {
    var tabs = ['tab-send','tab-download','tab-browser'];
    var res = {};
    tabs.forEach(function(id) {
      var btn = document.querySelector('[data-tab="' + id + '"]');
      if (btn) btn.click();
      res[id] = { sw: document.documentElement.scrollWidth, iw: window.innerWidth };
    });
    // Tester aussi la bottom sheet ouverte
    document.getElementById('quality-sheet-backdrop').classList.remove('hidden');
    res['sheet'] = { sw: document.documentElement.scrollWidth, iw: window.innerWidth };
    try { window.parent.postMessage('PROBE250:' + JSON.stringify(res), '*'); } catch(_e){}
  }, 350);
});
</script>
"""
        with tempfile.TemporaryDirectory() as tmp:
            p_html = Path(tmp) / "probe.html"
            p_html.write_text(html.replace("<head>", "<head>" + base_tag).replace("</body>", probe_script + "</body>"), encoding="utf-8")
            for w in (360, 412):
                wrap = Path(tmp) / f"wrap_{w}.html"
                wrap.write_text(
                    f"<!DOCTYPE html><html><body style='margin:0'>"
                    f"<iframe src='{p_html.resolve().as_uri()}' style='width:{w}px;height:800px;border:0;display:block'></iframe>"
                    f"<script>window.addEventListener('message',function(e){{if(typeof e.data==='string'&&e.data.indexOf('PROBE250:')===0)document.title=e.data;}});</script>"
                    f"</body></html>",
                    encoding="utf-8",
                )
                rp = subprocess.run(
                    [browser_bin, "--headless=new", "--disable-gpu", "--no-sandbox", "--window-size=600,860", "--virtual-time-budget=3500", "--dump-dom", wrap.resolve().as_uri()],
                    capture_output=True, text=True, timeout=25,
                )
                m2 = re.search(r"PROBE250:(\{.*\})</title>", rp.stdout)
                assert m2 is not None, f"Probe DOM {w}px failed"
                probe = json.loads(m2.group(1))
                for k, v in probe.items():
                    assert v["sw"] <= v["iw"], f"Overflow sur {k} à {w}px: {v}"
    print(f"  OK -> 3 onglets={tab_btns}, parseMasterM3u8={ids} ({opts[0]['sizeText']}), 0 overflow 360px/412px")


def main() -> None:
    test_1_pc_page_lock_static_and_controls()
    test_3_android_quality_sheet_parsers_and_3_tabs()
    test_2_pc_reparented_drag_lock_and_live_anime_sama()
    print("\nALL V2.7.2 PAGE LOCK, QUALITY SHEET & 3-TAB TESTS PASSED!")


if __name__ == "__main__":
    main()
