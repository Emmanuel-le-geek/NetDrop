"""Tests de non-régression pour le filtrage strict du sniffer média Facebook.

Vérifie :
(a) Rejet strict des URLs d'images / proxys d'images Facebook (external.*.fbcdn.net/emg1/v/t13/...,
    scontent*.fbcdn.net/v/t39..., /t45., &url=.../image/..., image/*, text/html, application/json)
    dans browser_view.py, browser-extension/background.js et video_downloader.py.
(b) Acceptation des vrais flux video.*.fbcdn.net/...mp4 (video/mp4 & application/octet-stream),
    nettoyage bytestart/byteend, et des permaliens canoniques /watch/?v=..., /reel/..., /videos/...
(c) Résolution du post canonique sur une page de recherche Facebook (zéro nom
    « résultats de la recherche _ Facebook.mp4 »).
(d) Garde-fou analyze_url sur HTTP 400/403 et Content-Type: image/* (bascule automatique vers
    le post canonique via yt-dlp, ou message français clair sans ERROR: [generic]).
"""

from __future__ import annotations

import http.server
import socketserver
import subprocess
import sys
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import browser_view as bv
import video_downloader as vd

BAD_IMAGE_PROXY = (
    "https://external.flbv3-1.fna.fbcdn.net/emg1/v/t13/12619890013791500334"
    "?_nc_oc=test&url=https://images.lesindesradios.fr/medias/test/image/Capture.png"
)
BAD_SCONTENT_T39 = "https://scontent.flbv3-1.fna.fbcdn.net/v/t39.30808-6/412345678_987654321_n.jpg?stp=dst-jpg"
BAD_SCONTENT_T45 = "https://scontent-cdg4-1.xx.fbcdn.net/v/t45.1600-4/999999_thumb"
BAD_BARE_V = "https://scontent-cdg4-1.xx.fbcdn.net/v/t1.15752-9/photo_without_ext"
BAD_ENCODED_IMG = "https://proxy.example.com/fetch?url=https%3A%2F%2Fcdn.example.com%2Fimage%2Fcover.webp"

GOOD_VIDEO_FBCDN = "https://video.flbv3-1.fna.fbcdn.net/o1/v/t2/f2/m69/real_clip.mp4?bytestart=0&byteend=65535"
GOOD_VIDEO_FBCDN_OCTET = "https://video-cdg4-1.xx.fbcdn.net/v/t42.1790-2/123456789_video.mp4"
GOOD_CANON_WATCH = "https://www.facebook.com/watch/?v=123456789012345"
GOOD_CANON_REEL = "https://www.facebook.com/reel/987654321098765"
GOOD_CANON_VIDEOS = "https://www.facebook.com/SomePage/videos/555666777888999/"
SEARCH_PAGE = "https://www.facebook.com/search/videos/?q=libreville"


def test_1_python_strict_filter() -> None:
    print("[Test 1] Filtrage strict Python (browser_view.py + video_downloader.py)...")
    for bad in (BAD_IMAGE_PROXY, BAD_SCONTENT_T39, BAD_SCONTENT_T45, BAD_BARE_V, BAD_ENCODED_IMG):
        assert bv.is_image_or_proxy_url(bad) is True, f"bv doit rejeter : {bad}"
        assert vd.is_image_or_proxy_url(bad) is True, f"vd doit rejeter : {bad}"
        assert bv.is_fbcdn_video_url(bad) is False, f"bv.is_fbcdn_video_url doit rejeter : {bad}"
        assert vd.is_fbcdn_direct_url(bad) is False, f"vd.is_fbcdn_direct_url doit rejeter : {bad}"

    # Content-Type strict
    assert bv.is_allowed_media_content_type("image/png", GOOD_VIDEO_FBCDN) is False
    assert bv.is_allowed_media_content_type("image/jpeg", GOOD_VIDEO_FBCDN) is False
    assert bv.is_allowed_media_content_type("text/html; charset=utf-8", GOOD_VIDEO_FBCDN) is False
    assert bv.is_allowed_media_content_type("application/json", GOOD_VIDEO_FBCDN) is False
    assert bv.is_allowed_media_content_type("video/mp4", GOOD_VIDEO_FBCDN) is True
    assert bv.is_allowed_media_content_type("application/vnd.apple.mpegurl", "https://cdn.test/master.m3u8") is True
    assert bv.is_allowed_media_content_type("application/octet-stream", GOOD_VIDEO_FBCDN_OCTET) is True
    assert bv.is_allowed_media_content_type("application/octet-stream", BAD_IMAGE_PROXY) is False

    # Vrais flux vidéo acceptés
    assert bv.is_fbcdn_video_url(GOOD_VIDEO_FBCDN, "video/mp4") is True
    assert bv.is_fbcdn_video_url(GOOD_VIDEO_FBCDN_OCTET, "application/octet-stream") is True
    assert vd.is_fbcdn_direct_url(GOOD_VIDEO_FBCDN, "video/mp4") is True
    assert vd.is_fbcdn_direct_url(GOOD_VIDEO_FBCDN_OCTET, "application/octet-stream") is True

    # Permaliens canoniques Facebook acceptés
    for canon in (GOOD_CANON_WATCH, GOOD_CANON_REEL, GOOD_CANON_VIDEOS):
        assert bv.is_facebook_canonical_video_url(canon) is True
        assert vd.is_facebook_canonical_video_url(canon) is True
    assert bv.is_facebook_search_or_feed_url(SEARCH_PAGE) is True
    assert bv.is_facebook_search_or_feed_url(GOOD_CANON_WATCH) is False

    # StreamTracker purge si Content-Type = image/*
    tr = bv.StreamTracker()
    tr.reset_for_page(SEARCH_PAGE)
    assert tr.record(BAD_IMAGE_PROXY, content_type="image/png") is None
    assert tr.record(GOOD_VIDEO_FBCDN, content_type="video/mp4") is not None
    # Si le serveur répond image/jpeg ensuite, l'entrée doit être purgée
    assert tr.record(GOOD_VIDEO_FBCDN, content_type="image/jpeg") is None
    assert tr.get_best() is None
    print("  OK")


def test_2_extension_js_strict_filter_and_search_resolution() -> None:
    print("[Test 2] Filtrage strict extension JS (background.js + content.js)...")
    for js_file in ("background.js", "content.js"):
        chk = subprocess.run(["node", "--check", str(ROOT / "browser-extension" / js_file)], capture_output=True, text=True)
        assert chk.returncode == 0, f"{js_file}: {chk.stderr}"

    script = f"""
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

// Rejet strict des URLs images / proxys Facebook
const badUrls = [
  {BAD_IMAGE_PROXY!r},
  {BAD_SCONTENT_T39!r},
  {BAD_SCONTENT_T45!r},
  {BAD_BARE_V!r},
  {BAD_ENCODED_IMG!r},
];
for (const u of badUrls) {{
  assert.strictEqual(ctx.isImageOrProxyUrl(u), true, "Doit rejeter " + u);
  assert.strictEqual(ctx.isFacebookCdnVideoUrl(u), false, "Ne doit pas considérer comme vidéo " + u);
  assert.strictEqual(ctx.isCandidateMediaUrl(u), false, "Candidat invalide " + u);
}}

// Vrais flux vidéo acceptés
assert.strictEqual(ctx.isFacebookCdnVideoUrl({GOOD_VIDEO_FBCDN!r}, "video/mp4"), true);
assert.strictEqual(ctx.isFacebookCdnVideoUrl({GOOD_VIDEO_FBCDN_OCTET!r}, "application/octet-stream"), true);
assert.strictEqual(ctx.isAllowedMediaContentType("image/png", {GOOD_VIDEO_FBCDN!r}), false);
assert.strictEqual(ctx.isAllowedMediaContentType("text/html", {GOOD_VIDEO_FBCDN!r}), false);
assert.strictEqual(ctx.isAllowedMediaContentType("application/json", {GOOD_VIDEO_FBCDN!r}), false);

// Résolution sur page de recherche Facebook -> permalien canonique prioritaire
ctx.handleBeforeSendHeaders({{
  tabId: 42, requestId: "r_bad",
  url: {BAD_IMAGE_PROXY!r},
  requestHeaders: [{{ name: "Referer", value: {SEARCH_PAGE!r} }}],
}});
assert.strictEqual(ctx.getBestStreamForTab(42), null, "Le proxy image ne doit jamais être enregistré");

ctx.resolveEnqueueTarget(
  {{ url: {BAD_IMAGE_PROXY!r}, postUrl: {GOOD_CANON_WATCH!r}, title: "résultats de la recherche | Facebook" }},
  {{ tab: {{ id: 42, url: {SEARCH_PAGE!r}, title: "résultats de la recherche | Facebook" }} }}
).then((res) => {{
  assert.strictEqual(res.url, {GOOD_CANON_WATCH!r}, "Doit résoudre vers le post canonique /watch/?v=...");
  assert.strictEqual(res.meta.page_url, {GOOD_CANON_WATCH!r});
  console.log("PASS_FB_SNIFFER_JS");
}}).catch((e) => {{ console.error(e); process.exit(1); }});
"""
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0 and "PASS_FB_SNIFFER_JS" in proc.stdout, proc.stdout + "\n" + proc.stderr
    print("  OK")


def test_3_search_resolution_and_analyze_guardrail() -> None:
    print("[Test 3] Résolution page de recherche + garde-fou analyze_url (image / HTTP 400 / 403)...")
    # StreamTracker sur page de recherche avec permalien canonique
    tr = bv.StreamTracker()
    tr.reset_for_page(SEARCH_PAGE)
    tr.set_page_title("résultats de la recherche | Facebook")
    tr.record(GOOD_VIDEO_FBCDN, content_type="video/mp4", referer=SEARCH_PAGE, cookie="c_user=1")
    pay = tr.resolve_download_payload(
        explicit_url=BAD_IMAGE_PROXY,
        explicit_title="résultats de la recherche | Facebook",
        explicit_referer=SEARCH_PAGE,
        explicit_post_url=GOOD_CANON_WATCH,
    )
    assert pay["url"] == GOOD_CANON_WATCH
    assert pay["page_url"] == GOOD_CANON_WATCH

    # Nom de fichier propre (jamais "résultats de la recherche _ Facebook.mp4")
    fname = vd.build_clean_video_filename(
        "résultats de la recherche | Facebook",
        url=GOOD_VIDEO_FBCDN,
        page_url=GOOD_CANON_WATCH,
        ext="mp4",
    )
    assert "recherche" not in fname.lower(), f"Nom générique interdit : {fname}"
    assert fname == "Facebook_watch_123456789012345.mp4", fname

    # analyze_url rejette directement le proxy image (sans post canonique)
    res_img = vd.analyze_url(BAD_IMAGE_PROXY)
    assert res_img["ok"] is False
    assert "image" in res_img["error"].lower()
    assert "generic" not in res_img["error"].lower()

    # analyze_url bascule automatiquement sur le post canonique via yt-dlp si URL image + page_url canonique
    fake_info = {
        "title": "Ma vraie vidéo Facebook",
        "duration": 45,
        "formats": [{"format_id": "18", "ext": "mp4", "height": 720, "vcodec": "avc1", "acodec": "mp4a"}],
    }
    with mock.patch.object(vd, "_extract_ytdlp_info", return_value=fake_info) as m_ext:
        res_fb = vd.analyze_url(BAD_IMAGE_PROXY, page_url=GOOD_CANON_WATCH)
        assert res_fb["ok"] is True and res_fb["mode"] == "ytdlp"
        assert res_fb["url"] == GOOD_CANON_WATCH
        assert res_fb["title"] == "Ma vraie vidéo Facebook"
        assert m_ext.call_args[0][0] == GOOD_CANON_WATCH

    # Serveur local renvoyant HTTP 400 et image/png -> bloqué proprement
    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            pass

        def do_HEAD(self):
            if "img" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", "123")
                self.end_headers()
                return
            self.send_response(400)
            self.end_headers()

        def do_GET(self):
            self.do_HEAD()

    httpd = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        err_400_url = f"http://127.0.0.1:{port}/video.mp4"
        img_ct_url = f"http://127.0.0.1:{port}/img.mp4"

        p400 = vd._probe_direct_url(err_400_url)
        assert p400["ok"] is False and p400["status_code"] == 400
        a400 = vd.analyze_url(err_400_url)
        assert a400["ok"] is False and "HTTP 400" in a400["error"]

        pimg = vd._probe_direct_url(img_ct_url)
        assert pimg["ok"] is False and pimg["is_image"] is True
        aimg = vd.analyze_url(img_ct_url)
        assert aimg["ok"] is False and "image" in aimg["error"].lower()

        # Bascule automatique HTTP 400 -> post Facebook canonique via yt-dlp
        with mock.patch.object(vd, "_extract_ytdlp_info", return_value=fake_info) as m_ext2:
            a400_fb = vd.analyze_url(err_400_url, page_url=GOOD_CANON_REEL)
            assert a400_fb["ok"] is True and a400_fb["url"] == GOOD_CANON_REEL
            assert m_ext2.call_args[0][0] == GOOD_CANON_REEL
    finally:
        httpd.shutdown()
        httpd.server_close()

    print("  OK")


def main() -> None:
    test_1_python_strict_filter()
    test_2_extension_js_strict_filter_and_search_resolution()
    test_3_search_resolution_and_analyze_guardrail()
    print("\nALL FACEBOOK MEDIA SNIFFER TESTS PASSED!")


if __name__ == "__main__":
    main()
