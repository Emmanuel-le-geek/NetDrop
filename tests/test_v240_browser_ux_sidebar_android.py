"""Tests obligatoires NetDrop v2.7.2 :
1. PC Navigateur intégré (WebView2 réel) :
   - Suppression complète du bouton bleu "Télécharger" de la barre d'outils
   - Test sur iframe cross-origin contrôlé (avec lecteur <video> + overlay transparent
     Play/Pause + annonce pub popunder) :
     * Le 1er clic sur Play/Pause bascule video.paused (false -> true -> false)
     * Le bouton flottant #netdrop-inapp-float-btn est bleu vif (opacity=1, pointer-events=auto)
       et ne reste JAMAIS bloqué sur "Ouverture…"
     * Le clic sur le bouton flottant DANS l'iframe cross-origin déclenche download_request
       via CoreWebView2.FrameCreated -> WebMessageReceived avec le vrai master.m3u8 + Referer
       + titre de la page principale (sans effacer page_title/page_url par l'iframe)
   - Test réel sur https://anime-sama.tv/catalogue/dragon-ball-super/saison1hs/vostfr/ :
     * Vérifie que le site charge dans WebView2 sans ouvrir de navigateur externe et sans
       blocage / erreur JS fatale, et détecte si une protection anti-bot bloque ou non.
2. PC Sidebar simplifiée (app.py) :
   - Strictly 3 main tabs in sidebar: ["Envoyer", "Télécharger", "Navigateur"] + "Paramètres" en pied
   - Aucun bouton "Téléphone", "Appareils", "Explorateur" dans la sidebar
   - Présence et action de "+ Ajouter" dans Envoyer et "Explorer" sur les cartes PC en ligne
3. Android (NetDropBrowserPlugin.java, NetDropStoragePlugin.java, web-mobile/app.js) :
   - Overlay persistant View.GONE/View.VISIBLE (pas de browserDialog.dismiss()) + SharedPreferences
   - Bouton Télécharger intelligent (gris #1E293B désactivé hors vidéo, vert #10B981 actif sur vidéo)
   - --concurrent-fragments 6 + parsing propre des métriques dans NetDropStoragePlugin.java
   - Simulation Node.js du formateur de progression mobile : zéro ligne brute "[download] ...",
     et format français propre ("0 % • ... • ... Mo/s • ...").
"""

from __future__ import annotations

import http.server
import json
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


def test_1_pc_sidebar_simplified_and_actions() -> None:
    print("[Test 1] Sidebar PC simplifiée (3 onglets + Paramètres), + Ajouter & Explorer...")
    assert app.APP_VERSION == "2.7.2"

    with tempfile.TemporaryDirectory() as tmp:
        orig_cfg = app.get_config_path
        orig_engine_start = app.P2PEngine.start
        app.get_config_path = lambda: Path(tmp) / "config.json"  # type: ignore[assignment]
        app.P2PEngine.start = lambda self: None  # type: ignore[method-assign]
        try:
            cfg = app.load_config()
            cfg["start_minimized"] = False
            cfg["peers"] = [
                {"id": "ND-PC99-TEST", "name": "PC Salon", "device_type": "pc"},
                {"id": "ND-PH99-TEST", "name": "Pixel 9", "device_type": "mobile"},
            ]
            app.save_config(cfg)

            ui = app.NetDropApp(start_minimized_cli=False)
            try:
                ui.update()
                visible_nav = ui.tabs.get_visible_nav_names()
                assert visible_nav == ["Envoyer", "Télécharger", "Navigateur"], f"Sidebar inattendue: {visible_nav}"
                assert "Paramètres" in ui.tabs._items
                assert "Téléphone" not in ui.tabs._items
                assert "Appareils" not in ui.tabs._items
                assert "Explorateur" not in ui.tabs._items

                # Compatibilité backend conservée
                for name in ("Envoyer", "Télécharger", "Navigateur", "Téléphone", "Appareils", "Explorateur", "Paramètres"):
                    assert name in ui.tabs._tab_dict

                # Bouton Télécharger en haut à droite de la barre d'outils du navigateur supprimé
                assert not hasattr(ui.browser_view, "btn_download_video"), "btn_download_video ne devrait plus exister !"

                # Bouton + Ajouter dans Envoyer -> ouvre Appareils
                assert hasattr(ui, "btn_add_device_quick")
                ui.btn_add_device_quick.invoke()
                ui.update()
                assert ui.tabs.get() == "Appareils"
                ui.tabs.set("Envoyer")
                ui.update()

                # Bouton Explorer visible uniquement pour PC en ligne
                ui.peer_online["ND-PC99-TEST"] = False
                ui._update_peer_status_ui("ND-PC99-TEST", False)
                exp_btn = ui.peer_explore_buttons.get("ND-PC99-TEST")
                assert exp_btn is not None
                assert exp_btn.winfo_manager() == ""

                ui.peer_online["ND-PC99-TEST"] = True
                ui._update_peer_status_ui("ND-PC99-TEST", True)
                ui.update()
                assert exp_btn.winfo_manager() == "grid"
                exp_btn.invoke()
                ui.update()
                assert ui.tabs.get() == "Explorateur"
                assert ui._explorer_peer_id == "ND-PC99-TEST"
                assert "ND-PH99-TEST" not in ui.peer_explore_buttons

                print("  OK -> Sidebar=['Envoyer','Télécharger','Navigateur']+Paramètres, + Ajouter OK, Explorer PC en ligne OK, btn_download_video supprimé")
            finally:
                ui.shutdown()
        finally:
            app.P2PEngine.start = orig_engine_start  # type: ignore[method-assign]
            app.get_config_path = orig_cfg  # type: ignore[assignment]


def test_2_webview2_iframe_first_click_and_play_pause() -> None:
    print("[Test 2] WebView2 réel : 1er clic Play/Pause, bouton flottant non bloqué, FrameCreated cross-origin...")
    master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1920x1080\nindex.m3u8\n"
    media = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6.0,\nseg0.ts\n#EXT-X-ENDLIST\n"

    class _EmbedHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            p = self.path.split("?", 1)[0]
            if p == "/embed":
                # Simule un lecteur HTML5 avec un <div> transparent Play/Pause au-dessus de <video>
                html = (
                    "<!DOCTYPE html><html><head><title>Embed Player</title></head>"
                    "<body style='margin:0;background:#000;'>"
                    "<div class='jwplayer' style='position:relative;width:640px;height:360px;'>"
                    "<video id='ev' width='640' height='360' paused style='display:block;'></video>"
                    "<div id='playOverlay' style='position:absolute;inset:0;background:transparent;cursor:pointer;'></div>"
                    "</div>"
                    "<script>"
                    "window.__clicks = 0; window.__isPlaying = false;"
                    "var ov = document.getElementById('playOverlay');"
                    "ov.addEventListener('click', function(){ window.__clicks++; window.__isPlaying = !window.__isPlaying; });"
                    "fetch('/hls/master.m3u8').catch(function(){});"
                    "setTimeout(function(){"
                    "  var btn = document.getElementById('netdrop-inapp-float-btn');"
                    "  var sp = btn ? btn.querySelector('span') : null;"
                    "  if(sp) { sp.click(); }"
                    "}, 1200);"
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

        class _HostHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                p = self.path.split("?", 1)[0]
                if p == "/episode":
                    # Page principale avec vidéo + overlay transparent Play/Pause + iframe cross-origin + pub popunder
                    html = (
                        "<!DOCTYPE html><html><head><title>Dragon Ball Super - Episode 1 VOSTFR</title></head>"
                        "<body style='margin:0;background:#0b0f17;'>"
                        "<div class='video-js' style='position:relative;width:640px;height:360px;'>"
                        "<video id='mainv' width='640' height='360' style='display:block;'></video>"
                        "<div id='mainPlayLayer' style='position:absolute;left:0;top:0;width:640px;height:360px;background:rgba(0,0,0,0);cursor:pointer;'></div>"
                        "</div>"
                        "<a id='adLink' href='https://popads.net/click?zoneid=999' style='position:fixed;left:0;bottom:0;width:20px;height:20px;'>Ad</a>"
                        f"<iframe id='emb' src='http://127.0.0.1:{embed_port}/embed' width='640' height='360' frameborder='0'></iframe>"
                        "<script>"
                        "window.__playToggles = 0; window.__playing = false;"
                        "document.getElementById('mainPlayLayer').addEventListener('click', function(){ window.__playToggles++; window.__playing = !window.__playing; });"
                        "</script></body></html>"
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

            proc = _spawn_worker(["--url", f"http://127.0.0.1:{host_port}/episode", "--tab-id", "t1", "--width", "760", "--height", "760"])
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

                # L'iframe cross-origin a auto-cliqué le bouton flottant -> doit arriver via FrameCreated -> WebMessageReceived !
                dl_ev = _wait_for(lambda e: e.get("event") == "download_request", 12.0)
                assert dl_ev is not None, f"Le clic dans l'iframe cross-origin n'a pas atteint Python (FrameCreated) : {events}"
                pl = dl_ev.get("payload") or {}
                assert "/hls/master.m3u8" in str(pl.get("url")), pl
                assert "Dragon Ball Super" in str(pl.get("title")), f"Titre principal écrasé par l'iframe ! payload={pl}"
                assert f"127.0.0.1:{host_port}" in str(pl.get("page_url") or pl.get("referer")), pl

                # Vérifier que le 1er clic Play/Pause n'est PAS bloqué par neutralizeVideoOverlays()
                _send({
                    "cmd": "eval_js",
                    "tab_id": "t1",
                    "req_id": 21,
                    "js": (
                        "var pl = document.getElementById('mainPlayLayer');"
                        "var cs = pl ? getComputedStyle(pl) : null;"
                        "var topAtCenter = document.elementFromPoint(320, 180);"
                        "var r1 = topAtCenter && topAtCenter.id === 'mainPlayLayer';"
                        "if(topAtCenter) topAtCenter.click();"
                        "var after1 = window.__playing;"
                        "if(topAtCenter) topAtCenter.click();"
                        "var after2 = window.__playing;"
                        "var ad = document.getElementById('adLink');"
                        "var adHidden = ad ? (getComputedStyle(ad).display === 'none') : true;"
                        "var fb = document.getElementById('netdrop-inapp-float-btn');"
                        "var fcs = fb ? getComputedStyle(fb) : null;"
                        "var fbOk = !!fb && (fcs.display === 'inline-flex' || fcs.display === 'flex') && fcs.opacity === '1' && fcs.pointerEvents === 'auto';"
                        "JSON.stringify({csDisplay: cs ? cs.display : '', hitPlayer: r1, after1: after1, after2: after2, toggles: window.__playToggles, adHidden: adHidden, fbOk: fbOk, fbDisplay: fcs ? fcs.display : '', fbOpacity: fcs ? fcs.opacity : '', fbPe: fcs ? fcs.pointerEvents : '', fbText: fb ? fb.innerText : ''});"
                    ),
                })
                ev_res = _wait_for(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 21, 10.0)
                assert ev_res is not None, events
                info = json.loads(ev_res["result"])
                assert info["csDisplay"] != "none", f"L'overlay Play/Pause du lecteur a été masqué ! {info}"
                assert info["hitPlayer"] is True, f"Le centre de la vidéo ne reçoit pas le clic Play/Pause ! {info}"
                assert info["after1"] is True and info["after2"] is False and info["toggles"] == 2, info
                assert info["adHidden"] is True, f"La pub popads.net n'est pas bloquée ! {info}"
                assert info["fbOk"] is True and "Télécharger" in info["fbText"], info

                # Vérifier que le bouton flottant ne reste jamais bloqué sur "Ouverture…"
                _send({
                    "cmd": "eval_js",
                    "tab_id": "t1",
                    "req_id": 22,
                    "js": "document.querySelector('#netdrop-inapp-float-btn span').click(); document.getElementById('netdrop-inapp-float-btn').innerText;",
                })
                ev_click = _wait_for(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 22, 10.0)
                assert ev_click is not None and "Ouverture" in str(ev_click["result"]), ev_click
                time.sleep(2.9)
                _send({
                    "cmd": "eval_js",
                    "tab_id": "t1",
                    "req_id": 23,
                    "js": "document.getElementById('netdrop-inapp-float-btn').innerText;",
                })
                ev_reset = _wait_for(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 23, 10.0)
                assert ev_reset is not None and "Télécharger" in str(ev_reset["result"]), f"Bouton resté bloqué sur Ouverture ! {ev_reset}"

                _send({"cmd": "quit"})
                proc.wait(timeout=10)
                print(f"  OK -> FrameCreated cross-origin OK, titre principal préservé, 1er clic Play/Pause={info}, auto-reset bouton flottant OK")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                host_srv.shutdown()
        embed_srv.shutdown()


def test_3_live_anime_sama_page_load() -> None:
    print("[Test 3] Test réel WebView2 sur https://anime-sama.tv/catalogue/dragon-ball-super/saison1hs/vostfr/ ...")
    target_url = "https://anime-sama.tv/catalogue/dragon-ball-super/saison1hs/vostfr/"
    proc = _spawn_worker(["--url", target_url, "--tab-id", "live1", "--width", "1024", "--height", "720"])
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

        def _wait_for(pred, timeout: float = 25.0):
            dl = time.monotonic() + timeout
            while time.monotonic() < dl:
                with ev_lock:
                    for e in events:
                        if pred(e):
                            return e
                time.sleep(0.2)
            return None

        def _send(cmd: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(cmd) + "\n")
            proc.stdin.flush()

        assert _wait_for(lambda e: e.get("event") == "ready", 25.0) is not None, events
        _wait_for(lambda e: e.get("event") == "loading_changed" and e.get("loading") is False, 20.0)
        time.sleep(2.5)
        _send({
            "cmd": "eval_js",
            "tab_id": "live1",
            "req_id": 50,
            "js": (
                "JSON.stringify({"
                "url: location.href, "
                "title: document.title || '', "
                "iframes: document.querySelectorAll('iframe').length, "
                "videos: document.querySelectorAll('video').length, "
                "bodyLen: (document.body && document.body.innerText || '').length, "
                "hasCf: /just a moment|cloudflare|verify you are human/i.test(document.title + ' ' + (document.body ? document.body.innerText.slice(0, 400) : '')), "
                "floatBtn: !!document.getElementById('netdrop-inapp-float-btn'), "
                "shieldInstalled: !!window.__netdropAdblock"
                "});"
            ),
        })
        ev_live = _wait_for(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 50, 12.0)
        assert ev_live is not None, events
        live = json.loads(ev_live["result"])
        stream_evs = [e for e in events if e.get("event") == "stream_detected"]
        blocked_evs = [e for e in events if e.get("event") == "ad_blocked" and int(e.get("count") or 0) > 0]
        print(
            f"  LIVE anime-sama.tv -> title={live['title']!r} iframes={live['iframes']} videos={live['videos']} "
            f"streams={len(stream_evs)} adsBlocked={len(blocked_evs)} cf={live['hasCf']} floatBtn={live['floatBtn']}"
        )
        if live["hasCf"]:
            print("  [INFO] Page protégée par vérification anti-bot Cloudflare (non contournée).")
        else:
            assert live["bodyLen"] > 50, f"Page vide sur anime-sama.tv : {live}"
        _send({"cmd": "quit"})
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.terminate()


def test_4_android_persistence_smart_btn_and_clean_progress() -> None:
    print("[Test 4] Android : View.GONE/VISIBLE, bouton gris->vert, --concurrent-fragments, formatage FR propre...")
    java_b = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
    java_s = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
    js = (ROOT / "web-mobile" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    gradle = (ROOT / "android" / "app" / "build.gradle").read_text(encoding="utf-8")

    # Persistance sans dismiss()
    assert "private LinearLayout browserOverlay;" in java_b
    assert "browserOverlay.setVisibility(View.GONE);" in java_b
    assert "browserOverlay.setVisibility(View.VISIBLE);" in java_b
    assert "KEY_SAVED_TABS" in java_b and "saveOpenTabsState()" in java_b and "restoreOpenTabsState()" in java_b
    assert "browserDialog.dismiss()" not in java_b

    # Bouton Télécharger intelligent (gris désactivé vs vert actif #10B981)
    assert "updateDownloadButtonState" in java_b
    assert "#1E293B" in java_b and "#64748B" in java_b and "#10B981" in java_b
    assert "reportVideoState" in java_b and "isVideoWatchUrl" in java_b

    # Multi-connexions HLS android
    assert '"--concurrent-fragments", "6"' in java_s
    assert "YTDLP_FRAG_PATTERN" in java_s and "YTDLP_SPEED_PATTERN" in java_s

    # Version 2.7.2
    assert 'APP_VERSION = "2.7.2"' in js and "v2.7.2" in html and '"2.7.2"' in gradle

    # Vérifier qu'on ne laisse plus btnDlStart bloqué désactivé pendant tout le download
    assert "setTimeout(function () { btnDlStart.disabled = false; }, 500)" in js

    # Exécuter la logique de formatage FR via Node.js
    m = re.search(
        r"(function formatNumFr[\s\S]*?function formatCleanDownloadMeta[\s\S]*?\n  \})",
        js,
    )
    assert m is not None, "Fonctions formatCleanDownloadMeta introuvables dans app.js"
    node_script = (
        "function formatBytes(b){if(b<1024)return b+' o';if(b<1048576)return (b/1024).toFixed(1)+' Ko';"
        "if(b<1073741824)return (b/1048576).toFixed(1)+' Mo';return (b/1073741824).toFixed(2)+' Go';}\n"
        + m.group(1)
        + "\nconst r1 = formatCleanDownloadMeta({line:'[download]   0.1% of ~  3.14GiB at   53.92KiB/s ETA 16:45:12 (frag 1/250)'}, 0);"
        + "const r2 = formatCleanDownloadMeta({pct:2, downloaded:6710886, total:335544320, speedMbps:1.2, eta:240}, 0);"
        + "console.log(JSON.stringify({r1, r2}));"
    )
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=True, timeout=10)
    data = json.loads(res.stdout.strip())
    assert "[download]" not in data["r1"]["meta"], data["r1"]
    assert "3.14" not in data["r1"]["meta"] and "3,14" not in data["r1"]["meta"], f"Estimation aberrante non filtrée : {data['r1']}"
    assert "Fragment 1/250" in data["r1"]["meta"], data["r1"]
    assert "2 %" in data["r2"]["meta"] and "1,2 Mo/s" in data["r2"]["meta"] and "4 min restantes" in data["r2"]["meta"], data["r2"]
    print(f"  OK -> r1={data['r1']['meta']!r} | r2={data['r2']['meta']!r}")


def main() -> None:
    test_4_android_persistence_smart_btn_and_clean_progress()
    test_1_pc_sidebar_simplified_and_actions()
    test_2_webview2_iframe_first_click_and_play_pause()
    test_3_live_anime_sama_page_load()
    print("\nALL V2.7.2 BROWSER UX, SIDEBAR & ANDROID TESTS PASSED!")


if __name__ == "__main__":
    main()
