"""Tests obligatoires NetDrop v1.9.9 :
1. Extension navigateur :
   - permission webRequest + version 1.9.9 + syntaxe JS valide.
   - Interception réelle du flux .m3u8 (index-v1-a1.m3u8) avec Referer + User-Agent,
     segments .ts ignorés, envoi du .m3u8 réel (au lieu de embed-...html) au pont local.
   - Déduplication du bouton flottant (#netdrop-float-btn-root unique + claim inter-frames).
2. BrowserBridgeServer :
   - Relai propre de referer, user_agent, headers et page_url dans browser_enqueue.
3. Téléchargeur HLS natif multi-connexions (6–8 threads parallèles) :
   - Playlist réelle H.264 (yuv420p) + AAC segmentée en 24 .ts via ffmpeg.
   - Serveur HTTP local exigeant Referer (sinon 403) et bridant chaque connexion à ~160 Ko/s.
   - Comparaison vitesse 1 connexion vs NetDrop 6 connexions (gain net >> 0,09 Mo/s).
   - Estimation de taille totale précise + ETA réaliste.
   - Tableau de DownloadProgressDialog affichant réellement les 6 lignes (N. 1 à N. 6).
   - Déchiffrement AES-128-CBC natif vérifié.
   - Vérification ffprobe finale : h264 (yuv420p) + aac.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import video_downloader as vd


def test_extension_webrequest_and_dedup() -> None:
    ext_dir = ROOT / "browser-extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "1.10.2"
    assert "webRequest" in manifest["permissions"]

    for fname in ("background.js", "content.js", "popup.js"):
        proc = subprocess.run(["node", "--check", str(ext_dir / fname)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Erreur syntaxe {fname}: {proc.stderr}"

    # Harness Node simulant chrome.webRequest + chrome.runtime + chrome.tabs sur anime-sama.tv
    node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const bgCode = fs.readFileSync(process.argv[1], "utf8");
const contentCode = fs.readFileSync(process.argv[2], "utf8");

// --- Mock background.js ---
const listeners = { beforeSend: null, completed: null, err: null, msg: null, tabRemoved: null, tabUpdated: null };
let capturedFetch = null;
const chromeBg = {
  runtime: {
    id: "test-ext-id",
    lastError: null,
    onInstalled: { addListener: () => {} },
    onStartup: { addListener: () => {} },
    onMessage: { addListener: (fn) => { listeners.msg = fn; } },
  },
  notifications: { create: () => {} },
  contextMenus: { removeAll: (cb) => cb && cb(), create: () => {}, onClicked: { addListener: () => {} } },
  storage: { local: { get: (_k, cb) => cb({ showFloatingButton: true }), set: () => {} }, onChanged: { addListener: () => {} } },
  tabs: {
    get: (tabId, cb) => cb({ id: tabId, url: "https://anime-sama.tv/catalogue/firefly-wedding/saison1/vf/", title: "Firefly Wedding S1 01 VF" }),
    query: async () => [],
    sendMessage: () => {},
    onRemoved: { addListener: (fn) => { listeners.tabRemoved = fn; } },
    onUpdated: { addListener: (fn) => { listeners.tabUpdated = fn; } },
  },
  scripting: { insertCSS: async () => {}, executeScript: async () => {} },
  webRequest: {
    onBeforeSendHeaders: { addListener: (fn) => { listeners.beforeSend = fn; } },
    onCompleted: { addListener: (fn) => { listeners.completed = fn; } },
    onErrorOccurred: { addListener: (fn) => { listeners.err = fn; } },
  },
};

const fetchMock = async (url, opts) => {
  capturedFetch = { url, body: opts && opts.body ? JSON.parse(opts.body) : null };
  return { ok: true, status: 200, json: async () => ({ ok: true, queued: true }) };
};

const bgCtx = vm.createContext({
  chrome: chromeBg,
  fetch: fetchMock,
  AbortController,
  setTimeout,
  clearTimeout,
  URL,
  console,
  Map,
  Set,
  Date,
  Array,
  Object,
  String,
  Number,
  Boolean,
  Promise,
  RegExp,
});
vm.runInContext(bgCode, bgCtx);

const m3u8Url = "https://prx-de-w-3.vmpto.online/hls2/01/03039/keodhw8zkq94_n/index-v1-a1.m3u8?t=22C9Uyjud3";
const tsUrl = "https://prx-de-w-3.vmpto.online/hls2/01/03039/keodhw8zkq94_n/seg-1-v1-a1.ts";
const embedRef = "https://aniembed.net/embed-keodhw8zkq94.html";

// 1) Simule requête m3u8 + segment ts
listeners.beforeSend({
  requestId: "req-1",
  tabId: 42,
  url: m3u8Url,
  requestHeaders: [
    { name: "Referer", value: embedRef },
    { name: "User-Agent", value: "TestAgent/1.0" },
  ],
});
listeners.completed({
  requestId: "req-1",
  tabId: 42,
  url: m3u8Url,
  statusCode: 200,
  responseHeaders: [{ name: "Content-Type", value: "application/vnd.apple.mpegurl" }],
});
listeners.completed({
  requestId: "req-2",
  tabId: 42,
  url: tsUrl,
  statusCode: 200,
  responseHeaders: [{ name: "Content-Type", value: "video/mp2t" }],
});

// 2) Clic sur Télécharger avec l'URL embed -> doit envoyer le VRAI .m3u8 + Referer !
(async () => {
  const resp = await new Promise((resolve) => {
    listeners.msg(
      { type: "enqueue", url: embedRef, title: "embed", source: "browser_ext" },
      { tab: { id: 42, url: "https://anime-sama.tv/catalogue/firefly-wedding/saison1/vf/", title: "Firefly Wedding S1 01 VF" }, frameId: 1 },
      resolve
    );
  });
  assert.strictEqual(resp.ok, true);
  assert.strictEqual(capturedFetch.body.url, m3u8Url, "Devait envoyer le .m3u8 réel !");
  assert.strictEqual(capturedFetch.body.referer, embedRef, "Devait transmettre le Referer !");
  assert.strictEqual(capturedFetch.body.user_agent, "TestAgent/1.0");
  assert.strictEqual(capturedFetch.body.headers.Referer, embedRef);
  assert.strictEqual(capturedFetch.body.title, "Firefly Wedding S1 01 VF");

  // 3) Sur YouTube, ne PAS remplacer la page par un flux fragmenté
  listeners.completed({
    requestId: "req-yt",
    tabId: 99,
    url: "https://cdn.example.com/playlist.m3u8",
    statusCode: 200,
    responseHeaders: [{ name: "Content-Type", value: "application/vnd.apple.mpegurl" }],
  });
  await new Promise((resolve) => {
    listeners.msg(
      { type: "enqueue", url: "https://www.youtube.com/watch?v=QGEIi6J6Qfc", title: "YT Video", source: "browser_ext" },
      { tab: { id: 99, url: "https://www.youtube.com/watch?v=QGEIi6J6Qfc", title: "YT Video" }, frameId: 0 },
      resolve
    );
  });
  assert.strictEqual(capturedFetch.body.url, "https://www.youtube.com/watch?v=QGEIi6J6Qfc");

  // 4) Arbitrage inter-frames : iframe avec <video> prend le dessus sur outer frame
  const cOuter = await new Promise((r) => listeners.msg({ type: "claim_float_button", hasVideo: false, area: 100000 }, { tab: { id: 42 }, frameId: 0 }, r));
  assert.strictEqual(cOuter.allow, true);
  const cIframe = await new Promise((r) => listeners.msg({ type: "claim_float_button", hasVideo: true, area: 300000 }, { tab: { id: 42 }, frameId: 1 }, r));
  assert.strictEqual(cIframe.allow, true);
  const cOuterAgain = await new Promise((r) => listeners.msg({ type: "claim_float_button", hasVideo: false, area: 100000 }, { tab: { id: 42 }, frameId: 0 }, r));
  assert.strictEqual(cOuterAgain.allow, false);

  // 5) Déduplication DOM dans content.js (#netdrop-float-btn-root unique même après double injection)
  const nodes = [];
  const makeNode = (tag) => {
    const n = {
      tagName: tag.toUpperCase(),
      id: "",
      className: "",
      style: {},
      title: "",
      textContent: "",
      innerHTML: "",
      attrs: {},
      children: [],
      parentNode: null,
      classList: {
        _s: new Set(),
        add(c) { this._s.add(c); },
        remove(c) { this._s.delete(c); },
      },
      setAttribute(k, v) { this.attrs[k] = v; },
      appendChild(ch) { ch.parentNode = this; this.children.push(ch); nodes.push(ch); },
      removeChild(ch) {
        const idx = nodes.indexOf(ch);
        if (idx >= 0) nodes.splice(idx, 1);
        const ci = this.children.indexOf(ch);
        if (ci >= 0) this.children.splice(ci, 1);
        ch.parentNode = null;
      },
      addEventListener() {},
      querySelector() { return null; },
      getBoundingClientRect() { return { top: 40, left: 40, right: 640, bottom: 400, width: 600, height: 360 }; },
    };
    return n;
  };
  const fakeVideo = makeNode("video");
  const rootEl = makeNode("html");
  const fakeDoc = {
    documentElement: rootEl,
    title: "Firefly Wedding S1 01 VF",
    createElement: makeNode,
    getElementById: (id) => nodes.find((n) => n.id === id) || null,
    querySelectorAll: (sel) => {
      if (sel === "video") return [fakeVideo];
      return nodes.filter((n) => n.id === "netdrop-float-btn-root" || n.attrs["data-netdrop-ui"] === "1");
    },
    querySelector: () => null,
  };
  const fakeWin = {
    innerWidth: 1280,
    innerHeight: 720,
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  const contentCtx = vm.createContext({
    window: fakeWin,
    document: fakeDoc,
    location: { href: embedRef, hostname: "aniembed.net" },
    chrome: {
      runtime: { id: "test-ext-id", lastError: null, sendMessage: (_m, cb) => cb && cb({ allow: true, stream: { url: m3u8Url, kind: "hls" } }), onMessage: { addListener: () => {} } },
      storage: { local: { get: (_k, cb) => cb({ showFloatingButton: true }) }, onChanged: { addListener: () => {} } },
    },
    requestAnimationFrame: (fn) => fn(),
    MutationObserver: class { observe() {} disconnect() {} },
    setInterval: () => 1,
    clearInterval: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    console,
    Date,
    Math,
    Set,
    Array,
    String,
    Boolean,
    Number,
  });
  vm.runInContext(contentCode, contentCtx);
  vm.runInContext(contentCode, contentCtx);
  const floatCount = nodes.filter((n) => n.id === "netdrop-float-btn-root" || n.attrs["data-netdrop-ui"] === "1").length;
  assert.strictEqual(floatCount, 1, `Attendu 1 seul bouton flottant, trouvé ${floatCount}`);
  console.log("[NODE_OK] m3u8+Referer captured, .ts ignored, YT untouched, iframe claim OK, floatCount=" + floatCount);
})().catch((e) => { console.error(e); process.exit(1); });
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(ext_dir / "background.js"), str(ext_dir / "content.js")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Échec harness Node:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    print(f"[PASS] 1/4 Extension webRequest .m3u8 + Referer + bouton unique OK ({proc.stdout.strip()})")


def test_bridge_forwards_headers() -> None:
    events: list[dict] = []
    bridge = vd.BrowserBridgeServer(app_version="1.10.2", on_enqueue=events.append, host="127.0.0.1", port=0)
    assert bridge.start() is True
    try:
        m3u8_url = "https://prx-de-w-3.vmpto.online/hls2/test/index-v1-a1.m3u8?t=xyz"
        body = json.dumps({
            "url": m3u8_url,
            "title": "Firefly Wedding S1 01 VF",
            "source": "browser_ext",
            "referer": "https://aniembed.net/embed-keodhw8zkq94.html",
            "user_agent": "NetDropTestUA/1.0",
            "headers": {"Referer": "https://aniembed.net/embed-keodhw8zkq94.html", "Origin": "https://aniembed.net"},
        }).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{bridge.bound_port}/enqueue",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
        assert len(events) == 1
        ev = events[0]
        assert ev["url"] == m3u8_url
        assert ev["referer"] == "https://aniembed.net/embed-keodhw8zkq94.html"
        assert ev["http_headers"]["Referer"] == "https://aniembed.net/embed-keodhw8zkq94.html"
        assert ev["http_headers"]["Origin"] == "https://aniembed.net"
        assert ev["http_headers"]["User-Agent"] == "NetDropTestUA/1.0"
        print("[PASS] 2/4 BrowserBridgeServer relaie referer/user_agent/origin/http_headers OK")
    finally:
        bridge.stop()


def _make_hls_fixture(work_dir: Path, encrypt_aes: bool = False) -> tuple[Path, Path, bytes]:
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg requis pour le test HLS réel"
    src_mp4 = work_dir / "source.mp4"
    # Générer ~24 secondes H.264 yuv420p + AAC (testsrc avec bruit pour avoir un débit réaliste ~250-350 Ko/s par segment)
    gen_cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=24",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=24",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-b:v", "2800k", "-maxrate", "3200k", "-bufsize", "4000k",
        "-g", "25", "-keyint_min", "25", "-sc_threshold", "0",
        "-c:a", "aac", "-b:a", "128k",
        str(src_mp4),
    ]
    res = subprocess.run(gen_cmd, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, f"Échec génération vidéo test: {res.stderr}"

    hls_dir = work_dir / ("hls_aes" if encrypt_aes else "hls_plain")
    hls_dir.mkdir(parents=True, exist_ok=True)
    key_bytes = os.urandom(16)
    seg_cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src_mp4),
        "-c", "copy",
        "-f", "hls",
        "-hls_time", "1",
        "-hls_playlist_type", "vod",
        "-hls_segment_filename", str(hls_dir / "seg_%03d.ts"),
        str(hls_dir / "index-v1-a1.m3u8"),
    ]
    res2 = subprocess.run(seg_cmd, capture_output=True, text=True, timeout=60)
    assert res2.returncode == 0, f"Échec segmentation HLS: {res2.stderr}"

    if encrypt_aes:
        (hls_dir / "enc.key").write_bytes(key_bytes)
        media_text = (hls_dir / "index-v1-a1.m3u8").read_text(encoding="utf-8")
        lines = media_text.splitlines()
        out_lines: list[str] = []
        seq = 0
        for ln in lines:
            out_lines.append(ln)
            if ln.startswith("#EXT-X-MEDIA-SEQUENCE:"):
                seq = int(ln.split(":", 1)[1].strip())
                out_lines.append('#EXT-X-KEY:METHOD=AES-128,URI="enc.key"')
            elif ln.endswith(".ts"):
                tf = hls_dir / ln.strip()
                raw = tf.read_bytes()
                pad = 16 - (len(raw) % 16)
                padded = raw + bytes([pad]) * pad
                iv = seq.to_bytes(16, byteorder="big")
                cipher = Cipher(algorithms.AES(key_bytes), modes.CBC(iv))
                enc = cipher.encryptor().update(padded) + cipher.encryptor().finalize()
                tf.write_bytes(enc)
                seq += 1
        (hls_dir / "index-v1-a1.m3u8").write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    master_m3u8 = hls_dir / "master.m3u8"
    master_m3u8.write_text(
        "#EXTM3U\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=640x360\n"
        "index-v1-a1.m3u8\n",
        encoding="utf-8",
    )
    return src_mp4, hls_dir, key_bytes


def _start_throttled_hls_server(root_dir: Path, required_referer: str, bytes_per_sec_per_conn: int):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            ref = self.headers.get("Referer") or ""
            if required_referer and required_referer not in ref:
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b"Forbidden: Referer missing")
                return
            rel = self.path.split("?", 1)[0].lstrip("/")
            fpath = (root_dir / rel).resolve()
            if not str(fpath).startswith(str(root_dir.resolve())) or not fpath.is_file():
                self.send_response(404)
                self.end_headers()
                return
            data = fpath.read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            if fpath.suffix == ".m3u8":
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            elif fpath.suffix == ".ts":
                self.send_header("Content-Type", "video/mp2t")
            else:
                self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            chunk_sz = 32 * 1024
            pos = 0
            while pos < len(data):
                piece = data[pos:pos + chunk_sz]
                self.wfile.write(piece)
                self.wfile.flush()
                pos += len(piece)
                if fpath.suffix == ".ts" and bytes_per_sec_per_conn > 0:
                    time.sleep(len(piece) / float(bytes_per_sec_per_conn))

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}"


def test_hls_6_connections_speedup_ui_and_ffprobe() -> None:
    import app

    required_ref = "https://aniembed.net/embed-keodhw8zkq94.html"
    with tempfile.TemporaryDirectory(prefix="netdrop_hls_test_") as tmp:
        work = Path(tmp)
        src_mp4, hls_dir, _ = _make_hls_fixture(work, encrypt_aes=False)
        true_size_bytes = sum(p.stat().st_size for p in hls_dir.glob("*.ts"))
        seg_files = sorted(hls_dir.glob("*.ts"))
        assert len(seg_files) >= 12, f"Trop peu de segments: {len(seg_files)}"

        # Serveur bridé à 200 Ko/s par connexion (simule le bridage anime-sama.tv)
        srv, base = _start_throttled_hls_server(hls_dir, required_ref, bytes_per_sec_per_conn=200 * 1024)
        try:
            master_url = f"{base}/master.m3u8"
            headers = {"Referer": required_ref, "User-Agent": "NetDropHLSTest/1.0"}

            # 1) Mesure rapide sur 1 connexion (2 premiers segments)
            t1 = time.monotonic()
            got_1 = 0
            for sf in seg_files[:2]:
                req = urllib.request.Request(f"{base}/{sf.name}", headers=headers)
                with urllib.request.urlopen(req, timeout=10) as r:
                    got_1 += len(r.read())
            single_mbps = (got_1 / (1024 * 1024)) / max(0.05, time.monotonic() - t1)

            # 2) Analyse HLS native
            analysis = vd.analyze_url(master_url, http_headers=headers)
            assert analysis["ok"] is True and analysis["mode"] == "hls", analysis

            # 3) Vérifier que sans Referer le serveur refuse (403)
            bad_analysis = vd.analyze_url(master_url, http_headers=None)
            assert bad_analysis["ok"] is False

            # 4) Téléchargement complet NetDrop 6 connexions parallèles
            events: list[dict] = []
            dest = work / "out"
            dest.mkdir()
            mgr = vd.DownloadManager(on_event=events.append)
            t_start = time.monotonic()
            did = mgr.start_download(
                url=master_url,
                quality=analysis["qualities"][0],
                dest_dir=str(dest),
                title="Firefly Wedding S1 01 VF",
                mode="hls",
                http_headers=headers,
            )
            deadline = time.monotonic() + 120.0
            while time.monotonic() < deadline:
                if any(e.get("download_id") == did and e.get("status") in ("completed", "error") for e in events):
                    break
                time.sleep(0.05)
            elapsed = time.monotonic() - t_start

            errs = [e for e in events if e.get("status") == "error"]
            assert not errs, f"Erreur HLS: {errs[-1]}"
            done = [e for e in events if e.get("status") == "completed"]
            assert done, "Timeout HLS"
            ev_done = done[-1]
            rinfo = ev_done.get("route_info") or {}
            assert rinfo.get("protocol") == "hls_multi"
            assert int(rinfo.get("connections") or 0) == 6, f"Attendu 6 connexions: {rinfo}"

            # Vérifier que les ticks de progression affichent 6 workers actifs > 0 octets
            dl_events = [e for e in events if e.get("status") == "downloading"]
            assert any(len(e.get("segments") or []) == 6 for e in dl_events)
            last_dl = dl_events[-1]
            assert len(last_dl["segments"]) == 6
            assert all(int(s["downloaded"]) > 0 for s in last_dl["segments"]), f"Worker vide: {last_dl['segments']}"

            # Vérifier estimation de taille totale (jamais aberrante type 2,30 Go)
            est_total = int(last_dl["total_bytes"])
            ratio = est_total / max(1, true_size_bytes)
            assert 0.65 <= ratio <= 1.45, f"Estimation taille imprécise: est={est_total}, réel={true_size_bytes}"

            # Vérifier vitesse nettement supérieure à 1 connexion (>> 0.09 Mo/s)
            saved = Path(ev_done["saved_path"])
            out_mb = saved.stat().st_size / (1024 * 1024)
            multi_mbps = (true_size_bytes / (1024 * 1024)) / max(0.05, elapsed)
            assert multi_mbps > single_mbps * 3.0, f"Gain insuffisant: 1-conn={single_mbps:.2f} Mo/s vs 6-conn={multi_mbps:.2f} Mo/s"

            # Vérifier ffprobe H.264 (yuv420p) + AAC
            codecs = vd.probe_media_codecs(saved)
            assert codecs["has_video"] and codecs["video_codec"] == "h264", codecs
            assert codecs["pix_fmt"] in ("yuv420p", "yuvj420p"), codecs
            assert codecs["has_audio"] and codecs["audio_codec"] == "aac", codecs

            # Vérifier que DownloadProgressDialog affiche réellement 6 lignes N. 1 à N. 6
            ui = app.NetDropApp(start_minimized_cli=True)
            try:
                ui.update_idletasks()
                pdlg = ui._open_progress_dialog(did, master_url, "Firefly Wedding S1 01 VF.mp4")
                pdlg.update_state(last_dl)
                assert len(pdlg._seg_row_widgets) == 6, f"Attendu 6 lignes UI, trouvé {len(pdlg._seg_row_widgets)}"
                pdlg.update_state(ev_done)
                assert len(pdlg._seg_row_widgets) == 6
                pdlg.destroy()
            finally:
                ui.shutdown()

            print(
                f"[PASS] 3/4 HLS 6 connexions OK : {len(seg_files)} segs, {out_mb:.2f} Mo en {elapsed:.2f}s "
                f"(1-conn={single_mbps:.2f} Mo/s -> 6-conn={multi_mbps:.2f} Mo/s, x{multi_mbps / single_mbps:.1f}), "
                f"est_ratio={ratio:.2f}, UI=6 lignes, ffprobe={codecs}"
            )
        finally:
            srv.shutdown()
            srv.server_close()


def test_hls_aes128_decryption() -> None:
    with tempfile.TemporaryDirectory(prefix="netdrop_hls_aes_") as tmp:
        work = Path(tmp)
        _, hls_dir, _ = _make_hls_fixture(work, encrypt_aes=True)
        srv, base = _start_throttled_hls_server(hls_dir, "", bytes_per_sec_per_conn=0)
        try:
            events: list[dict] = []
            dest = work / "out"
            dest.mkdir()
            mgr = vd.DownloadManager(on_event=events.append)
            did = mgr.start_download(
                url=f"{base}/index-v1-a1.m3u8",
                quality=vd.default_quality_options()[0],
                dest_dir=str(dest),
                title="Encrypted Anime Ep1",
                mode="hls",
            )
            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline:
                if any(e.get("download_id") == did and e.get("status") in ("completed", "error") for e in events):
                    break
                time.sleep(0.05)
            errs = [e for e in events if e.get("status") == "error"]
            assert not errs, f"Erreur HLS AES-128: {errs[-1]}"
            done = [e for e in events if e.get("status") == "completed"]
            assert done, "Timeout HLS AES-128"
            saved = Path(done[-1]["saved_path"])
            codecs = vd.probe_media_codecs(saved)
            assert codecs["has_video"] and codecs["video_codec"] == "h264", codecs
            assert codecs["has_audio"] and codecs["audio_codec"] == "aac", codecs
            print(f"[PASS] 4/4 HLS AES-128 déchiffrement natif + remux MP4 OK ({saved.stat().st_size / (1024*1024):.2f} Mo, {codecs})")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    test_extension_webrequest_and_dedup()
    test_bridge_forwards_headers()
    test_hls_6_connections_speedup_ui_and_ffprobe()
    test_hls_aes128_decryption()
    print("\nALL V1.9.9 HLS & EXTENSION TESTS PASSED!")
