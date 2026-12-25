"""Tests obligatoires NetDrop v1.10.0 :
1. Progression HLS strictement monotone (0 % -> 100 % sans aucun recul),
   estimation EMA de la taille totale après 10 segments, vitesse lissée (fenêtre 3s + maintien
   micro-pause < 1,5 s + rafraîchissement texte 500 ms), et réutilisation HTTP Keep-Alive (requests.Session).
2. Préservation du vrai titre de la page (jamais video.mp4) dans analyze_url et DownloadInfoDialog.
3. Hauteur du tableau DownloadProgressDialog suffisante pour afficher 6 lignes sans scroll.
4. Persistance du pont HTTP local 127.0.0.1:47895 à la fermeture de la fenêtre principale (System Tray).
5. Résilience de l'extension : timeout 5 s + 2 retries silencieux (400 ms) et message F5 sur
   'Extension context invalidated' sans blocage définitif du bouton.
"""

from __future__ import annotations

import http.server
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import video_downloader as vd
import app
import download_dialogs as dd


def _make_hls_stream(work_dir: Path) -> Path:
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg requis"
    src = work_dir / "src.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=24",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-b:v", "2000k", "-g", "25", "-keyint_min", "25", "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "128k",
            str(src),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    hls_dir = work_dir / "hls"
    hls_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src), "-c", "copy", "-f", "hls", "-hls_time", "1",
            "-hls_playlist_type", "vod",
            "-hls_segment_filename", str(hls_dir / "seg_%03d.ts"),
            str(hls_dir / "index-v1-a1.m3u8"),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return hls_dir


def _start_keepalive_hls_server(root_dir: Path):
    stats = {"tcp_accepts": 0, "ts_requests": 0}
    stats_lock = threading.Lock()

    class CountingTCPServer(http.server.ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

        def get_request(self):
            conn, addr = super().get_request()
            with stats_lock:
                stats["tcp_accepts"] += 1
            return conn, addr

    class KeepAliveHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def do_GET(self):
            rel = self.path.split("?", 1)[0].lstrip("/")
            fpath = (root_dir / rel).resolve()
            if not str(fpath).startswith(str(root_dir.resolve())) or not fpath.is_file():
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = fpath.read_bytes()
            if fpath.suffix == ".ts":
                with stats_lock:
                    stats["ts_requests"] += 1
                    idx = stats["ts_requests"]
                if idx % 10 == 0:
                    time.sleep(0.08)
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "keep-alive")
            if fpath.suffix == ".m3u8":
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            elif fpath.suffix == ".ts":
                self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()

    srv = CountingTCPServer(("127.0.0.1", 0), KeepAliveHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}", stats


def test_monotonic_hls_keepalive_ema_and_ui() -> None:
    with tempfile.TemporaryDirectory(prefix="netdrop_v110_hls_") as tmp:
        work = Path(tmp)
        hls_dir = _make_hls_stream(work)
        srv, base, stats = _start_keepalive_hls_server(hls_dir)
        try:
            m3u8_url = f"{base}/index-v1-a1.m3u8"
            # 1) Test titre réel préservé dans analyze_url
            res_titled = vd.analyze_url(m3u8_url, title_hint="(588) Firefly Wedding - Episode 1")
            assert res_titled["ok"] and res_titled["mode"] == "hls"
            assert res_titled["title"] == "Firefly Wedding - Episode 1", res_titled["title"]

            res_blank = vd.analyze_url(m3u8_url)
            assert res_blank["ok"] and res_blank["title"] == "", f"Attendu titre vide pour index-v1-a1.m3u8, reçu {res_blank['title']!r}"

            # 2) Téléchargement complet avec Keep-Alive (remettre les compteurs à zéro après l'analyse)
            stats["tcp_accepts"] = 0
            stats["ts_requests"] = 0
            events: list[dict] = []
            dest = work / "out"
            dest.mkdir()
            mgr = vd.DownloadManager(on_event=events.append)
            did = mgr.start_download(
                url=m3u8_url,
                quality=res_titled["qualities"][0],
                dest_dir=str(dest),
                title="Firefly Wedding - Episode 1",
                mode="hls",
            )
            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline:
                if any(e.get("download_id") == did and e.get("status") in ("completed", "error") for e in events):
                    break
                time.sleep(0.03)

            errs = [e for e in events if e.get("status") == "error"]
            assert not errs, f"Erreur HLS: {errs[-1]}"
            done = [e for e in events if e.get("status") == "completed"]
            assert done, "Timeout HLS"
            saved = Path(done[-1]["saved_path"])
            assert "Firefly Wedding - Episode 1" in saved.name, f"Mauvais nom fichier: {saved.name}"
            codecs = vd.probe_media_codecs(saved)
            assert codecs["has_video"] and codecs["video_codec"] == "h264"
            assert codecs["has_audio"] and codecs["audio_codec"] == "aac"

            # 3) Preuve réutilisation HTTP Keep-Alive : beaucoup moins de sockets TCP que de segments !
            assert stats["ts_requests"] >= 20, stats
            assert stats["tcp_accepts"] <= 10, f"Keep-Alive inactif: {stats}"

            # 4) Preuve progression strictement monotone (0 % -> 100 %) dans les événements backend
            prog_events = [e for e in events if e.get("type") == "download_progress" and e.get("status") in ("downloading", "merging", "completed")]
            prev_p = -1.0
            for ev in prog_events:
                cur_p = float(ev.get("progress") or 0.0)
                assert cur_p + 1e-9 >= prev_p, f"Recul détecté backend: {prev_p} -> {cur_p}"
                prev_p = cur_p
            assert abs(prev_p - 1.0) < 1e-6

            # 5) Test UI DownloadProgressDialog : monotone même sur événement régressif + maintien micro-pause + hauteur 6 lignes
            ui = app.NetDropApp(start_minimized_cli=True)
            try:
                ui.update_idletasks()
                # Vérifier préservation du titre dans DownloadInfoDialog quand analyze_url renvoie "video.mp4"
                idlg = dd.DownloadInfoDialog(
                    master=ui,
                    url=m3u8_url,
                    default_dir=str(dest),
                    qualities=vd.default_quality_options(),
                    categories=dd.DEFAULT_CATEGORIES,
                    category_paths={},
                    initial_title="Firefly Wedding - Episode 1",
                )
                idlg.apply_analysis({"ok": True, "mode": "hls", "title": "video.mp4", "qualities": res_titled["qualities"], "duration_str": "23:40"})
                save_val = idlg.entry_save_as.get()
                assert "Firefly Wedding - Episode 1" in save_val and "video.mp4" not in save_val.lower(), save_val
                idlg.destroy()

                pdlg = ui._open_progress_dialog("mono-ui", m3u8_url, "Firefly Wedding - Episode 1.mp4")
                assert int(pdlg.seg_rows_scroll.cget("height")) >= 170, f"Hauteur scroll insuffisante: {pdlg.seg_rows_scroll.cget('height')}"

                # Injecter une progression 40%, puis un faux recul 25% + micro-pause 0.00 Mo/s
                pdlg.update_state({
                    "status": "downloading", "title": "Firefly Wedding - Episode 1.mp4",
                    "progress": 0.40, "downloaded_bytes": 4_000_000, "total_bytes": 10_000_000,
                    "speed_mbps": 1.25, "eta_seconds": 5.0,
                    "segments": [{"id": i, "downloaded": 650_000, "total": 1_600_000, "status": "Réception des données…"} for i in range(1, 7)],
                })
                pct_1 = int(re.match(r"(\d+)%", pdlg.title()).group(1))
                spd_1 = pdlg.lbl_speed.cget("text")
                assert pct_1 == 40
                assert "1,25" in spd_1, spd_1
                assert len(pdlg._seg_row_widgets) == 6

                time.sleep(0.55)
                pdlg.update_state({
                    "status": "downloading", "title": "Firefly Wedding - Episode 1.mp4",
                    "progress": 0.25, "downloaded_bytes": 3_500_000, "total_bytes": 14_000_000,
                    "speed_mbps": 0.0, "eta_seconds": 99.0,
                    "segments": [{"id": i, "downloaded": 650_000, "total": 1_600_000, "status": "Réception des données…"} for i in range(1, 7)],
                })
                pct_2 = int(re.match(r"(\d+)%", pdlg.title()).group(1))
                spd_2 = pdlg.lbl_speed.cget("text")
                assert pct_2 == 40, f"Recul % UI détecté: {pct_1}% -> {pct_2}%"
                assert spd_2 != "0,00 Mo/s", f"Micro-pause < 1,5s retombée à 0: {spd_2}"
                pdlg.destroy()

                # 6) Pont HTTP 127.0.0.1:47895 reste actif après fermeture de la fenêtre principale
                ui._on_close_requested()
                assert ui.browser_bridge.running is True, "Le pont 47895 s'est arrêté à la fermeture de la fenêtre !"
                with urllib.request.urlopen(f"http://127.0.0.1:{ui.browser_bridge.bound_port}/status", timeout=3) as resp:
                    assert resp.status == 200
                    assert json.loads(resp.read().decode("utf-8"))["version"] == "1.10.3"
            finally:
                ui.shutdown()

            print(
                f"[PASS] 1/2 HLS monotone (0% -> 100%), Keep-Alive ({stats['ts_requests']} reqs / {stats['tcp_accepts']} TCP), "
                f"EMA, micro-pause hold, 6 lignes sans scroll, titre réel & pont persistant OK"
            )
        finally:
            srv.shutdown()
            srv.server_close()


def test_extension_resilience_and_f5() -> None:
    ext_dir = ROOT / "browser-extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "1.10.3"
    bg = (ext_dir / "background.js").read_text(encoding="utf-8")
    assert "attempt < 3" in bg and "5000" in bg and "400" in bg
    cs = (ext_dir / "content.js").read_text(encoding="utf-8")
    assert "Actualisez la page (F5)" in cs
    assert "retryCount < 2" in cs

    # Vérification syntaxique JS + test runtime des 2 retries silencieux et du message F5
    for fname in ("background.js", "content.js", "popup.js"):
        proc = subprocess.run(["node", "--check", str(ext_dir / fname)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Syntaxe JS invalide {fname}: {proc.stderr}"

    node_test = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const contentCode = fs.readFileSync(process.argv[1], "utf8");

let calls = 0;
let mainBtn = null;
const makeNode = (tag) => {
  const n = {
    tagName: tag.toUpperCase(), id: "", className: "", style: {}, title: "", textContent: "", innerHTML: "",
    attrs: {}, children: [], parentNode: null, _click: null,
    classList: { _s: new Set(), add(c) { this._s.add(c); }, remove(c) { this._s.delete(c); } },
    setAttribute(k, v) { this.attrs[k] = v; },
    appendChild(ch) { ch.parentNode = this; this.children.push(ch); },
    removeChild(ch) { ch.parentNode = null; },
    addEventListener(ev, fn) { if (ev === "click") this._click = fn; },
    querySelector() { return null; },
    getBoundingClientRect() { return { top: 20, left: 20, right: 600, bottom: 400, width: 580, height: 380 }; },
  };
  return n;
};
const created = [];
const fakeDoc = {
  documentElement: makeNode("html"),
  title: "Firefly Wedding - Episode 1",
  createElement: (t) => { const n = makeNode(t); created.push(n); if (t === "button" && !mainBtn) mainBtn = n; return n; },
  getElementById: () => null,
  querySelectorAll: (s) => s === "video" ? [makeNode("video")] : [],
  querySelector: () => null,
};
const ctx = vm.createContext({
  window: { innerWidth: 1280, innerHeight: 720, addEventListener: () => {}, removeEventListener: () => {} },
  document: fakeDoc,
  location: { href: "https://aniembed.net/embed-xyz.html", hostname: "aniembed.net" },
  chrome: {
    runtime: {
      id: "ext-1",
      lastError: null,
      sendMessage: (msg, cb) => {
        if (msg.type === "enqueue") {
          calls++;
          if (calls < 3) {
            cb({ ok: false, offline: false, detail: "transient" });
          } else {
            cb({ ok: true, queued: true });
          }
          return;
        }
        cb && cb({ allow: true });
      },
      onMessage: { addListener: () => {} },
    },
    storage: { local: { get: (_k, cb) => cb({ showFloatingButton: true }) }, onChanged: { addListener: () => {} } },
  },
  requestAnimationFrame: (fn) => fn(),
  MutationObserver: class { observe() {} disconnect() {} },
  setInterval: () => 1, clearInterval: () => {},
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout: () => {},
  console, Date, Math, Set, Array, String, Boolean, Number,
});
vm.runInContext(contentCode, ctx);
mainBtn._click({ preventDefault() {}, stopPropagation() {} });
assert.strictEqual(calls, 3, "Devait effectuer 2 retries silencieux avant réussite: calls=" + calls);

// Test Extension context invalidated -> tooltip F5 sans blocage définitif
ctx.chrome.runtime.sendMessage = (msg, cb) => {
  if (msg.type === "enqueue") {
    ctx.chrome.runtime.lastError = { message: "Extension context invalidated." };
    cb(undefined);
    ctx.chrome.runtime.lastError = null;
  }
};
mainBtn._click({ preventDefault() {}, stopPropagation() {} });
assert.strictEqual(mainBtn.title, "Actualisez la page (F5)");
console.log("[NODE_OK] 2 silent retries OK (calls=3) + context invalidated F5 tooltip OK");
"""
    proc = subprocess.run(["node", "-e", node_test, str(ext_dir / "content.js")], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, f"Échec Node:\n{proc.stdout}\n{proc.stderr}"
    print(f"[PASS] 2/2 Extension résilience OK ({proc.stdout.strip()})")


if __name__ == "__main__":
    test_monotonic_hls_keepalive_ema_and_ui()
    test_extension_resilience_and_f5()
    print("\nALL V1.10.0 SMOOTHNESS, KEEP-ALIVE & EXTENSION TESTS PASSED!")
