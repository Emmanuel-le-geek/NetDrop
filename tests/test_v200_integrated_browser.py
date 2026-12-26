"""Tests obligatoires NetDrop v2.0.0 :
1. WebView2 réel PC (sous-processus --browser-worker --self-test) : charge Google + YouTube sans écran blanc
   et exporte netdrop_cookies.txt dans %APPDATA%\\NetDrop\\browser_profile.
2. Page HTML locale avec <video> + HLS 12 segments (H.264/AAC) dans le vrai WebView2 :
   interception prioritaire de master.m3u8 + Referer + titre, bouton flottant unique (count == 1),
   téléchargement complet à 100 % en 6 connexions parallèles, vérification probe_media_codecs() (h264/yuv420p/aac)
   et suppression automatique du fichier de test.
3. Intégration UI PC (onglet Navigateur + conservation onglets existants + pont 47895 + cookies 'netdrop'),
   Android (NetDropBrowserPlugin enregistré, 5 onglets, syntaxe JS web-mobile, CSS sans débordement),
   et APP_VERSION == '2.0.0'.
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
import browser_view as bv  # noqa: E402
import video_downloader as vd  # noqa: E402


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


def test_1_real_webview2_google_youtube_and_cookies() -> None:
    print("[Test 1] WebView2 réel : chargement Google + YouTube + export cookies dédié...")
    proc = _spawn_worker(["--self-test", "--width", "900", "--height", "600"])
    try:
        self_test_res: dict[str, Any] | None = None
        deadline = time.monotonic() + 60
        assert proc.stdout is not None
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get("event") == "self_test_result":
                self_test_res = dict(msg.get("result") or {})
                break
        proc.wait(timeout=10)
        assert self_test_res is not None, f"Pas de résultat self_test (stderr={proc.stderr.read() if proc.stderr else ''})"
        assert self_test_res.get("ok") is True, f"Self-test WebView2 échoué: {self_test_res}"
        pages = self_test_res.get("pages") or {}
        assert pages["google"]["title"] and pages["google"]["html_len"] > 200, pages
        assert pages["youtube"]["title"] and pages["youtube"]["html_len"] > 200, pages
        ck_path = Path(str(self_test_res.get("cookies_path") or vd.get_browser_cookies_txt_path()))
        assert ck_path == vd.get_browser_cookies_txt_path()
        assert ck_path.is_file() and ck_path.stat().st_size > 100, f"Cookies non exportés ou vides: {ck_path} ({ck_path.stat().st_size if ck_path.exists() else 0} o)"
        cookie_lines = [ln for ln in ck_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip() and not ln.startswith("#")]
        assert len(cookie_lines) >= 1, f"Aucune ligne de cookie réelle exportée: {ck_path}"
        if sys.platform == "win32":
            assert "appdata" in str(ck_path).lower() and "browser_profile" in str(ck_path).lower()

        # Vérifie que _apply_cookies_to_ydl_opts utilise bien netdrop_cookies.txt
        opts_nd = vd._apply_cookies_to_ydl_opts({}, cookies_mode="netdrop")
        assert opts_nd.get("cookiefile") == str(ck_path), opts_nd
        opts_auto = vd._apply_cookies_to_ydl_opts({}, cookies_mode="none")
        assert opts_auto.get("cookiefile") == str(ck_path), opts_auto
        print(
            f"  OK -> Google='{pages['google']['title']}' ({pages['google']['html_len']} chars), "
            f"YouTube='{pages['youtube']['title']}' ({pages['youtube']['html_len']} chars), "
            f"cookies={ck_path.stat().st_size} o"
        )
    finally:
        if proc.poll() is None:
            proc.terminate()


def test_2_real_webview2_hls_intercept_unique_button_and_6conn_download() -> None:
    print("[Test 2] WebView2 réel : interception master.m3u8, bouton unique, HLS 6 connexions H.264/AAC...")
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg requis"
    with tempfile.TemporaryDirectory(prefix="netdrop_v200_hls_") as tmp:
        work = Path(tmp)
        seg_ts = work / "seg.ts"
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=0.7",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=0.7",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-b:a", "96k",
                "-f", "mpegts", str(seg_ts),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        seg_bytes = seg_ts.read_bytes()
        lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:2", "#EXT-X-MEDIA-SEQUENCE:0"]
        for i in range(12):
            lines.append("#EXTINF:0.700,")
            lines.append(f"seg_{i:03d}.ts")
        lines.append("#EXT-X-ENDLIST")
        media_txt = ("\n".join(lines) + "\n").encode("utf-8")
        master_txt = (
            "#EXTM3U\n"
            "#EXT-X-VERSION:3\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=640x360\n"
            "index-v1-a1.m3u8\n"
        ).encode("utf-8")

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                p = self.path.split("?", 1)[0]
                if p == "/watch":
                    html = (
                        "<!DOCTYPE html><html><head><title>Test Video NetDrop v2</title></head>"
                        "<body style='margin:0;background:#0b1220;'>"
                        "<video id='v' width='480' height='270' controls style='display:block;'></video>"
                        "<script>"
                        "fetch('/hls/index-v1-a1.m3u8').then(r=>r.text()).catch(()=>{});"
                        "setTimeout(()=>fetch('/hls/master.m3u8').then(r=>r.text()).catch(()=>{}), 250);"
                        "</script></body></html>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return
                if p == "/hls/master.m3u8":
                    data, ct = master_txt, "application/vnd.apple.mpegurl"
                elif p == "/hls/index-v1-a1.m3u8":
                    data, ct = media_txt, "application/vnd.apple.mpegurl"
                elif re.search(r"/hls/seg_\d+\.ts$", p):
                    data, ct = seg_bytes, "video/mp2t"
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

        with _ReusableTCPServer(("127.0.0.1", 0), _Handler) as srv:
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            watch_url = f"http://127.0.0.1:{port}/watch"
            proc = _spawn_worker(["--url", watch_url, "--width", "900", "--height", "600"])
            try:
                assert proc.stdout is not None and proc.stdin is not None
                dl_payload: dict[str, Any] | None = None
                float_count = -1
                saw_master = False
                deadline = time.monotonic() + 30
                requested_dl = False
                while time.monotonic() < deadline:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    try:
                        msg = json.loads(line.strip())
                    except Exception:
                        continue
                    ev = msg.get("event")
                    if ev == "stream_detected":
                        st = msg.get("stream") or {}
                        if "master.m3u8" in str(st.get("url") or ""):
                            saw_master = True
                            if not requested_dl:
                                requested_dl = True
                                time.sleep(0.9)
                                proc.stdin.write(json.dumps({
                                    "cmd": "eval_js",
                                    "req_id": 1,
                                    "js": "document.querySelectorAll('#netdrop-inapp-float-btn').length",
                                }) + "\n")
                                proc.stdin.flush()
                    elif ev == "eval_result" and msg.get("req_id") == 1:
                        float_count = int(msg.get("result") or 0)
                        proc.stdin.write(json.dumps({"cmd": "download_current"}) + "\n")
                        proc.stdin.flush()
                    elif ev == "download_request":
                        dl_payload = dict(msg.get("payload") or {})
                        proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                        proc.stdin.flush()
                        break

                proc.wait(timeout=10)
                assert saw_master, "master.m3u8 non intercepté par WebView2"
                assert float_count == 1, f"Attendu 1 bouton flottant unique, reçu {float_count}"
                assert dl_payload is not None, "Aucun download_request reçu"
                assert dl_payload["url"].endswith("/hls/master.m3u8"), dl_payload
                assert dl_payload["master_url"].endswith("/hls/master.m3u8"), dl_payload
                assert dl_payload["title"] == "Test Video NetDrop v2", dl_payload
                assert str(dl_payload.get("http_headers", {}).get("Referer", "")).startswith(watch_url), dl_payload

                # Télécharger le flux intercepté avec 6 connexions parallèles + barre lisse
                events: list[dict[str, Any]] = []
                ev_lock = threading.Lock()
                mgr = vd.DownloadManager(on_event=lambda e: (ev_lock.acquire(), events.append(e), ev_lock.release()))
                did = mgr.start_download(
                    url=dl_payload["url"],
                    quality={"id": "best", "label": "Direct", "format_spec": "best", "is_audio": False, "ext": "mp4"},
                    dest_dir=str(work),
                    title=dl_payload["title"],
                    mode="hls",
                    custom_filename="webview_hls_test.mp4",
                    http_headers=dl_payload.get("http_headers") or {},
                )
                done_ev: dict[str, Any] | None = None
                dl_deadline = time.monotonic() + 60
                while time.monotonic() < dl_deadline:
                    with ev_lock:
                        hits = [e for e in events if e.get("download_id") == did and e.get("status") in ("completed", "error", "cancelled")]
                        if hits:
                            done_ev = hits[-1]
                            break
                    time.sleep(0.1)
                assert done_ev is not None and done_ev.get("status") == "completed", done_ev
                prog_evs = [e for e in events if e.get("download_id") == did and e.get("type") == "download_progress" and e.get("status") == "downloading"]
                max_conns = max((len(e.get("segments") or []) for e in prog_evs), default=0)
                assert max_conns >= 6, f"Attendu >= 6 connexions parallèles, reçu {max_conns}"
                pcts = [float(e.get("progress") or 0.0) for e in prog_evs]
                assert all(pcts[i] <= pcts[i + 1] + 1e-6 for i in range(len(pcts) - 1)), f"Progression non monotone: {pcts}"

                out_mp4 = Path(done_ev["saved_path"])
                assert out_mp4.is_file() and out_mp4.stat().st_size > 0
                info = vd.probe_media_codecs(out_mp4)
                assert info["video_codec"] == "h264" and info["pix_fmt"] == "yuv420p" and info["audio_codec"] == "aac", info
                out_size = out_mp4.stat().st_size
                out_mp4.unlink()
                assert not out_mp4.exists()
                print(
                    f"  OK -> master.m3u8 priorisé, floatBtn={float_count}, conns={max_conns}, "
                    f"H.264/AAC ({out_size} o), fichier test supprimé"
                )
            finally:
                if proc.poll() is None:
                    proc.terminate()
                srv.shutdown()


def test_3_pc_ui_and_android_integration() -> None:
    print("[Test 3] Intégration UI PC, Android NetDropBrowserPlugin, CSS & version 2.0.0...")
    assert app.APP_VERSION == "2.8.0"

    # Utilitaires browser_view
    assert bv.normalize_browser_input("https://example.com") == "https://example.com"
    assert bv.normalize_browser_input("youtube.com") == "https://youtube.com"
    assert "google.com/search?q=netdrop+test" in bv.normalize_browser_input("netdrop test")
    st = bv.StreamTracker()
    st.reset_for_page("https://site.test/watch")
    st.record("https://cdn.test/hls/index-v1-a1.m3u8")
    st.record("https://cdn.test/hls/master.m3u8")
    p = st.resolve_download_payload(explicit_title="Episode 1")
    assert p["url"] == "https://cdn.test/hls/master.m3u8" and p["master_url"] == "https://cdn.test/hls/master.m3u8"

    # UI PC (tous les onglets conservés + Navigateur + Cookies NetDrop + pont 47895)
    ui = app.NetDropApp(start_minimized_cli=True)
    try:
        ui.update_idletasks()
        for tab_name in ("Envoyer", "Téléphone", "Télécharger", "Navigateur", "Explorateur", "Appareils", "Paramètres"):
            assert tab_name in ui.tabs._tab_dict, f"Onglet manquant: {tab_name}"
        assert hasattr(ui, "browser_view")
        assert "Navigateur intégré NetDrop" in list(ui.menu_yt_cookies.cget("values"))
        assert ui.browser_bridge.bound_port == 47895 or ui.browser_bridge.last_error
    finally:
        ui.shutdown()

    # Android plugin + MainActivity + 5 onglets + syntaxe JS
    main_java = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "MainActivity.java").read_text(encoding="utf-8")
    assert "registerPlugin(NetDropBrowserPlugin.class)" in main_java
    plugin_java = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
    for token in ("shouldInterceptRequest", "CookieManager", "MediaStore", "browserDownloadRequested", "getHistory", "clearHistory"):
        assert token in plugin_java or token in (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8"), token
    index_html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    assert 'id="tab-browser"' in index_html and 'data-tab="tab-browser"' in index_html and "v2.8.0" in index_html
    styles_css = (ROOT / "web-mobile" / "styles.css").read_text(encoding="utf-8")
    assert ("grid-template-columns: repeat(4, minmax(0, 1fr));" in styles_css or "grid-template-columns: repeat(3, minmax(0, 1fr));" in styles_css or "grid-template-columns: repeat(3, 1fr);" in styles_css) and "overflow-x: hidden;" in styles_css
    proc = subprocess.run(["node", "--check", str(ROOT / "web-mobile" / "app.js")], capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr

    # Packaging PyInstaller
    build_ps1 = (ROOT / "build_exe.ps1").read_text(encoding="utf-8")
    assert "--collect-all webview" in build_ps1 and "--hidden-import browser_view" in build_ps1
    mac_yml = (ROOT / ".github" / "workflows" / "build-macos.yml").read_text(encoding="utf-8")
    assert "--collect-all webview" in mac_yml and "--hidden-import browser_view" in mac_yml
    print("  OK -> PC 7 onglets + pont 47895 + cookies 'netdrop' + Android NetDropBrowserPlugin + JS/CSS/packaging OK")


def main() -> None:
    test_3_pc_ui_and_android_integration()
    test_1_real_webview2_google_youtube_and_cookies()
    test_2_real_webview2_hls_intercept_unique_button_and_6conn_download()
    print("\nALL V2.0.0 INTEGRATED BROWSER TESTS PASSED!")


if __name__ == "__main__":
    main()
