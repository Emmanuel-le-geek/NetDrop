"""Tests complets pour les 4 correctifs Facebook Reel / flux direct / erreurs / autocomplétion.

Vérifie :
1. Classification des erreurs yt-dlp :
   - URL Facebook (reel/1894559398525465) 18+ / connexion -> message Facebook français,
     ZÉRO mention de « YouTube ».
   - URL Instagram login required -> message Instagram français, ZÉRO mention de « YouTube ».
   - URL YouTube anti-bot -> message YouTube mentionnant « Cookies de session ».
2. Interception flux direct scontent*.fbcdn.net (browser-extension/background.js + browser_view.py) :
   - Détection progressive MP4, suppression bytestart/byteend, transmission Cookie/Referer/User-Agent.
   - Détection DASH vidéo-only -> bascule automatique sur page_url pour yt-dlp.
3. Sondage HTTP taille réelle (HEAD Content-Length + fallback 206 Range / Content-Range)
   et nom de fichier .mp4 propre (jamais bare « Facebook »), + affichage DownloadInfoDialog.
4. Garantie H.264 + AAC .mp4 après téléchargement vidéo direct.
5. Fermeture automatique du menu d'autocomplétion de la barre d'adresse :
   Escape, fin de navigation (loading_changed=False) et clic extérieur.
"""

from __future__ import annotations

import base64
import http.server
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import browser_view as bv
import download_dialogs as dd
import video_downloader as vd


def test_1_error_classification_no_youtube_leak() -> None:
    print("[Test 1] Classification erreurs Facebook / Instagram / YouTube...")
    fb_url = "https://www.facebook.com/reel/1894559398525465"
    fb_err = (
        "ERROR: [facebook] 1894559398525465: Log in to view this 18+ content. "
        "Use --cookies-from-browser or --cookies for the authentication."
    )
    msg_fb = vd.format_ytdlp_error(fb_err, cookies_mode="none", url=fb_url)
    assert "youtube" not in msg_fb.lower(), f"Fuite YouTube sur erreur Facebook : {msg_fb}"
    assert "Cette vidéo Facebook nécessite une connexion (contenu restreint ou 18+)" in msg_fb
    assert "cookies.txt" in msg_fb

    # Même sans url explicite, le tag [facebook] doit empêcher toute mention de YouTube
    msg_fb_tag = vd.format_ytdlp_error(fb_err, cookies_mode="none")
    assert "youtube" not in msg_fb_tag.lower(), f"Fuite YouTube via tag [facebook] : {msg_fb_tag}"

    # Instagram
    ig_url = "https://www.instagram.com/reel/ABC123xyz/"
    ig_err = "ERROR: [instagram] ABC123xyz: Requested content is not available, login required."
    msg_ig = vd.format_ytdlp_error(ig_err, cookies_mode="none", url=ig_url)
    assert "youtube" not in msg_ig.lower(), f"Fuite YouTube sur erreur Instagram : {msg_ig}"
    assert "Instagram" in msg_ig and "Cookies de session" in msg_ig

    # YouTube -> doit garder le message YouTube mais avec « Cookies de session »
    yt_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    yt_err = "ERROR: [youtube] dQw4w9WgXcQ: Sign in to confirm you're not a bot. Use --cookies-from-browser"
    msg_yt = vd.format_ytdlp_error(yt_err, cookies_mode="none", url=yt_url)
    assert "YouTube demande une vérification anti-bot" in msg_yt
    assert "Cookies de session" in msg_yt
    assert "Cookies YouTube" not in msg_yt

    # UI app.py renommée + zéro mention d'IA dans les libellés ajoutés
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert 'text="Cookies de session :"' in app_src
    assert 'text="Cookies YouTube :"' not in app_src
    assert "Aide — Cookies de session (cookies.txt)" in app_src
    print("  OK")


def test_2_fbcdn_interception_extension_and_tracker() -> None:
    print("[Test 2] Interception scontent*.fbcdn.net (extension JS + StreamTracker)...")
    # 2a) Syntaxe & logique JS background.js
    chk = subprocess.run(["node", "--check", str(ROOT / "browser-extension" / "background.js")], capture_output=True, text=True)
    assert chk.returncode == 0, chk.stderr

    prog_efg = base64.urlsafe_b64encode(b'{"vencode_tag":"xpv_progressive.FACEBOOK..C3.720"}').decode("ascii").rstrip("=")
    dash_efg = base64.urlsafe_b64encode(b'{"vencode_tag":"dash_r2evevp9-r1gen2vp9_q90_video"}').decode("ascii").rstrip("=")
    prog_url = f"https://scontent-cdg4-1.xx.fbcdn.net/o1/v/t2/f2/m69/video.mp4?efg={prog_efg}&bytestart=0&byteend=65535"
    dash_url = f"https://scontent-cdg4-1.xx.fbcdn.net/o1/v/t2/f2/m69/seg.mp4?efg={dash_efg}&bytestart=0&byteend=1024"

    node_script = f"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const code = fs.readFileSync("browser-extension/background.js", "utf8");
const ctx = {{
  URL, console, Map, Set, Date, Math, Object, Array, String, Number, Boolean, RegExp, JSON,
  Promise, setTimeout, clearTimeout, atob: (s) => Buffer.from(s, "base64").toString("binary"),
  fetch: async () => ({{ ok: true, json: async () => ({{ ok: true }}), text: async () => "" }}),
  chrome: {{
    webRequest: {{ onBeforeSendHeaders: {{ addListener() {{}} }}, onCompleted: {{ addListener() {{}} }}, onErrorOccurred: {{ addListener() {{}} }} }},
    tabs: {{ onRemoved: {{ addListener() {{}} }}, onUpdated: {{ addListener() {{}} }}, get: (id, cb) => cb(null) }},
    runtime: {{ onInstalled: {{ addListener() {{}} }}, onStartup: {{ addListener() {{}} }}, onMessage: {{ addListener() {{}} }} }},
    contextMenus: {{ removeAll: (cb) => cb(), create() {{}}, onClicked: {{ addListener() {{}} }} }},
    storage: {{ local: {{ get: (_, cb) => cb({{}}), set() {{}} }} }},
    notifications: {{ create() {{}} }},
    scripting: null,
  }},
}};
vm.createContext(ctx);
vm.runInContext(code, ctx);

// 1) Flux progressif fbcdn.net -> bytestart/byteend retirés + Cookie transmis
ctx.handleBeforeSendHeaders({{
  tabId: 10, requestId: "r1",
  url: "{prog_url}",
  requestHeaders: [
    {{ name: "Referer", value: "https://www.facebook.com/reel/1894559398525465" }},
    {{ name: "User-Agent", value: "TestUA/1.0" }},
    {{ name: "Cookie", value: "c_user=123; xs=abc" }},
  ],
}});
ctx.resolveEnqueueTarget(
  {{ url: "https://www.facebook.com/reel/1894559398525465", title: "Facebook" }},
  {{ tab: {{ id: 10, url: "https://www.facebook.com/reel/1894559398525465", title: "Facebook" }} }}
).then((res) => {{
  assert.ok(res.url.startsWith("https://scontent-cdg4-1.xx.fbcdn.net/o1/v/t2/f2/m69/video.mp4"));
  assert.ok(!res.url.includes("bytestart=") && !res.url.includes("byteend="));
  assert.strictEqual(res.meta.headers.Cookie, "c_user=123; xs=abc");
  assert.strictEqual(res.meta.headers.Referer, "https://www.facebook.com/reel/1894559398525465");
  assert.strictEqual(res.meta.page_url, "https://www.facebook.com/reel/1894559398525465");

  // 2) Flux DASH vidéo-only -> bascule sur page_url pour yt-dlp
  ctx.handleBeforeSendHeaders({{
    tabId: 11, requestId: "r2",
    url: "{dash_url}",
    requestHeaders: [
      {{ name: "Referer", value: "https://www.facebook.com/reel/1894559398525465" }},
      {{ name: "Cookie", value: "c_user=123; xs=abc" }},
    ],
  }});
  return ctx.resolveEnqueueTarget(
    {{ url: "https://www.facebook.com/reel/1894559398525465", title: "Facebook" }},
    {{ tab: {{ id: 11, url: "https://www.facebook.com/reel/1894559398525465", title: "Facebook" }} }}
  );
}}).then((res2) => {{
  assert.strictEqual(res2.url, "https://www.facebook.com/reel/1894559398525465");
  assert.strictEqual(res2.meta.headers.Cookie, "c_user=123; xs=abc");
  console.log("PASS_EXT_FBCDN");
}}).catch((e) => {{ console.error(e); process.exit(1); }});
"""
    proc = subprocess.run(["node", "-e", node_script], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0 and "PASS_EXT_FBCDN" in proc.stdout, proc.stdout + "\n" + proc.stderr

    # 2b) browser_view.StreamTracker
    tr = bv.StreamTracker()
    tr.reset_for_page("https://www.facebook.com/reel/1894559398525465")
    tr.set_page_title("Facebook")
    rec_prog = tr.record(prog_url, content_type="video/mp4", referer="https://www.facebook.com/", cookie="c_user=1; xs=2")
    assert rec_prog is not None and rec_prog["kind"] == "direct" and rec_prog["is_dash"] is False
    assert "bytestart=" not in rec_prog["url"] and "byteend=" not in rec_prog["url"]
    pay_prog = tr.resolve_download_payload("https://www.facebook.com/reel/1894559398525465", "Facebook")
    assert pay_prog["url"].startswith("https://scontent-cdg4-1.xx.fbcdn.net/")
    assert pay_prog["http_headers"]["Cookie"] == "c_user=1; xs=2"

    tr2 = bv.StreamTracker()
    tr2.reset_for_page("https://www.facebook.com/reel/1894559398525465")
    rec_dash = tr2.record(dash_url, content_type="video/mp4", referer="https://www.facebook.com/", cookie="c_user=1; xs=2")
    assert rec_dash is not None and rec_dash["is_dash"] is True
    pay_dash = tr2.resolve_download_payload("https://www.facebook.com/reel/1894559398525465", "Facebook")
    assert pay_dash["url"] == "https://www.facebook.com/reel/1894559398525465"
    print("  OK")


def test_3_size_probe_clean_mp4_and_h264_guarantee() -> None:
    print("[Test 3] Sondage taille réelle (HEAD + 206 Range), nom .mp4 propre & H.264/AAC...")
    total_size = 4_613_734  # ~4,40 Mo
    seen_reqs: list[tuple[str, str, str, str]] = []
    mode_ref = {"head_405": False}

    class _MockHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            pass

        def do_HEAD(self):
            seen_reqs.append(("HEAD", self.path, self.headers.get("Cookie", ""), self.headers.get("Referer", "")))
            if mode_ref["head_405"]:
                self.send_response(405)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(total_size))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()

        def do_GET(self):
            seen_reqs.append(("GET", self.path, self.headers.get("Cookie", ""), self.headers.get("Referer", "")))
            if self.headers.get("Range") == "bytes=0-0":
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Range", f"bytes 0-0/{total_size}")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(b"\x00")
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", "16")
            self.end_headers()
            self.wfile.write(b"\x00" * 16)

    httpd = socketserver.TCPServer(("127.0.0.1", 0), _MockHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        raw_url = f"http://127.0.0.1:{port}/o1/v/t2/f2/m69/video.mp4?bytestart=0&byteend=1024"
        hdrs = {"Cookie": "c_user=99", "Referer": "https://www.facebook.com/reel/1894559398525465"}

        # A) HEAD 200 Content-Length
        p1 = vd._probe_direct_url(raw_url, headers=hdrs)
        assert p1["ok"] is True and p1["total_bytes"] == total_size and p1["supports_range"] is True
        assert "bytestart=" not in seen_reqs[0][1] and seen_reqs[0][2] == "c_user=99"

        # B) Fallback GET Range: bytes=0-0 (206 Content-Range) quand HEAD -> 405
        mode_ref["head_405"] = True
        seen_reqs.clear()
        p2 = vd._probe_direct_url(raw_url, headers=hdrs)
        assert p2["ok"] is True and p2["total_bytes"] == total_size and p2["supports_range"] is True
        assert any(r[0] == "GET" for r in seen_reqs)

        # C) Nom de fichier .mp4 propre (jamais "Facebook" nu)
        clean_name = vd.build_clean_video_filename(
            "Facebook",
            url="https://scontent.xx.fbcdn.net/o1/v/t2/f2/m69/abc",
            page_url="https://www.facebook.com/reel/1894559398525465",
            ext="mp4",
        )
        assert clean_name == "Facebook_reel_1894559398525465.mp4", clean_name
        assert dd._safe_filename_from_title("Facebook", "mp4", page_url="https://www.facebook.com/reel/1894559398525465") == "Facebook_reel_1894559398525465.mp4"

        # D) DownloadInfoDialog affiche la vraie taille (pas Inconnue) + chemin .mp4
        import customtkinter as ctk
        root = ctk.CTk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dlg = dd.DownloadInfoDialog(
                    master=root,
                    url=raw_url,
                    default_dir=tmp,
                    qualities=vd.default_quality_options(),
                    categories=["Vidéos", "Autres"],
                    category_paths={},
                    initial_title="Facebook",
                    initial_page_url="https://www.facebook.com/reel/1894559398525465",
                    analyzing=True,
                )
                dlg.apply_analysis({
                    "ok": True,
                    "mode": "direct",
                    "url": raw_url,
                    "title": clean_name,
                    "direct_filename": clean_name,
                    "duration_str": "—",
                    "filesize": total_size,
                    "supports_range": True,
                    "qualities": [{"id": "direct", "label": "Fichier direct (multi-connexions)", "format_spec": "direct", "is_audio": False, "ext": "mp4"}],
                })
                root.update_idletasks()
                size_lbl = dlg.lbl_filesize.cget("text")
                save_val = dlg.entry_save_as.get()
                assert "Inconnue" not in size_lbl and "4,40" in size_lbl, f"Taille inattendue : {size_lbl}"
                assert save_val.endswith("Facebook_reel_1894559398525465.mp4"), f"Chemin inattendu : {save_val}"
                dlg.destroy()
        finally:
            root.destroy()

        # E) Vérification garantie H.264 + AAC via mock ensure_universal_mp4
        with tempfile.TemporaryDirectory() as tmp:
            tmp_mp4 = Path(tmp) / "clip.mp4"
            tmp_mp4.write_bytes(b"fake_vp9_mp4")
            events = []
            dm = vd.DownloadManager(on_event=events.append)
            with mock.patch.object(dm, "_download_direct_http", return_value=tmp_mp4), \
                 mock.patch.object(vd, "probe_media_codecs", return_value={"ok": True, "video_codec": "vp9", "audio_codec": "opus", "has_audio": True}), \
                 mock.patch.object(vd, "ensure_universal_mp4", return_value=tmp_mp4) as ens_mock:
                dm._run_task(
                    download_id="t-h264",
                    url=raw_url,
                    quality={"id": "direct", "ext": "mp4"},
                    dest_dir=tmp,
                    display_title="clip.mp4",
                    mode="direct",
                    direct_info=None,
                    custom_filename="clip.mp4",
                    cancel_ev=threading.Event(),
                    pause_ev=threading.Event(),
                    limiter=vd._SharedRateLimiter(0),
                )
                assert ens_mock.called, "ensure_universal_mp4 devait être appelé pour un flux non H.264/AAC"
    finally:
        httpd.shutdown()
    print("  OK")


def test_4_autocomplete_dropdown_auto_close() -> None:
    print("[Test 4] Fermeture auto du menu d'autocomplétion (Escape, fin nav, clic extérieur)...")
    import customtkinter as ctk
    root = ctk.CTk()
    root.withdraw()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            panel = bv.EmbeddedBrowserFrame(root, on_download_request=lambda _p: None)
            panel.data_store = bv.BrowserDataStore(Path(tmp) / "bdata.json")
            panel.data_store.add_history("https://www.facebook.com/reel/1894559398525465", "Facebook Reel")
            panel.data_store.add_history("https://www.facebook.com/watch", "Facebook Watch")
            panel.pack(fill="both", expand=True)
            root.update_idletasks()

            def _open_suggest():
                panel.entry_url.delete(0, "end")
                panel.entry_url.insert(0, "face")
                ev = mock.Mock(keysym="e")
                panel._on_url_keyrelease(ev)
                root.update_idletasks()
                assert panel._suggest_win is not None and panel._suggest_win.winfo_exists()

            # 1) Escape
            _open_suggest()
            res = panel._on_url_escape()
            assert res == "break" and panel._suggest_win is None

            # 2) Fin de navigation (loading_changed loading=False)
            _open_suggest()
            panel._handle_worker_event({"event": "loading_changed", "tab_id": panel._active_tab_id, "loading": False}, False)
            assert panel._suggest_win is None

            # 3) Clic en dehors de entry_url
            _open_suggest()
            outside_ev = mock.Mock(widget=panel.bookmarks_bar)
            panel._on_global_click(outside_ev)
            assert panel._suggest_win is None

            panel.shutdown()
    finally:
        root.destroy()
    print("  OK")


def main() -> None:
    test_1_error_classification_no_youtube_leak()
    test_2_fbcdn_interception_extension_and_tracker()
    test_3_size_probe_clean_mp4_and_h264_guarantee()
    test_4_autocomplete_dropdown_auto_close()
    print("\nALL FACEBOOK DIRECT, ERROR CLASSIFICATION & AUTOCOMPLETE TESTS PASSED!")


if __name__ == "__main__":
    main()
