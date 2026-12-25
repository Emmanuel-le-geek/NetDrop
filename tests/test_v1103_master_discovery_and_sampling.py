"""Tests obligatoires NetDrop v1.10.3 :
1. Sniff #EXT-X-STREAM-INF dans browser-extension/background.js (URL obfusquée -> isMaster=true, score=110).
2. Découverte automatique d'un master.m3u8 frère/parent en préservant le token (?t=sig123) et priorité AVERAGE-BANDWIDTH.
3. Échantillonnage parallèle sur 4 points répartis (10 %, 35 %, 60 %, 85 %) au lieu des premiers segments d'intro.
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
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import video_downloader as vd  # noqa: E402


class _ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_media_playlist(seg_count: int = 200, seg_dur: float = 6.875, prefix: str = "seg_") -> str:
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        "#EXT-X-TARGETDURATION:7",
        "#EXT-X-MEDIA-SEQUENCE:0",
    ]
    for i in range(seg_count):
        lines.append(f"#EXTINF:{seg_dur:.3f},")
        lines.append(f"{prefix}{i}.ts")
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def test_1_extension_ext_x_stream_inf_sniff() -> None:
    print("[Test 1] Extension background.js : sniff #EXT-X-STREAM-INF sur URL obfusquée...")
    manifest = json.loads((ROOT / "browser-extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "1.10.5", f"Version inattendue: {manifest['version']}"

    alpha_m3u8 = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=4800000,RESOLUTION=1920x1080\n"
        "index-v1-a1.m3u8\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=2400000,RESOLUTION=1280x720\n"
        "index-v2-a1.m3u8\n"
    ).encode("utf-8")
    media_m3u8 = _make_media_playlist(10, 6.0).encode("utf-8")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def do_GET(self) -> None:
            if self.path.startswith("/hls/alpha.m3u8"):
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(alpha_m3u8)))
                self.end_headers()
                self.wfile.write(alpha_m3u8)
                return
            if self.path.startswith("/hls/index-v1-a1.m3u8"):
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(media_m3u8)))
                self.end_headers()
                self.wfile.write(media_m3u8)
                return
            self.send_response(404)
            self.end_headers()

    with _ReusableTCPServer(("127.0.0.1", 0), _Handler) as srv:
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        bg_path = str(ROOT / "browser-extension" / "background.js").replace("\\", "\\\\")
        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const captured = {{ onCompleted: null, onMessage: null, enqueued: null }};
const realFetch = globalThis.fetch;

const sandbox = {{
  console,
  URL,
  AbortController,
  setTimeout,
  clearTimeout,
  Promise,
  Date,
  Math,
  Map,
  Set,
  Array,
  Object,
  String,
  Number,
  Boolean,
  RegExp,
  JSON,
  fetch: async (url, opts) => {{
    if (String(url).includes(':47895/enqueue')) {{
      captured.enqueued = JSON.parse(opts.body);
      return {{ ok: true, status: 200, json: async () => ({{ ok: true }}) }};
    }}
    return realFetch(url, opts);
  }},
  chrome: {{
    notifications: {{ create: () => {{}} }},
    storage: {{ local: {{ get: (_k, cb) => cb({{ showFloatingButton: true }}), set: () => {{}} }} }},
    contextMenus: {{ removeAll: (cb) => cb(), create: () => {{}}, onClicked: {{ addListener: () => {{}} }} }},
    scripting: {{}},
    tabs: {{
      query: async () => [],
      get: (_id, cb) => cb({{ id: 42, url: 'https://example.org/watch/ep1', title: 'Firefly Wedding Ep 1' }}),
      onRemoved: {{ addListener: () => {{}} }},
      onUpdated: {{ addListener: () => {{}} }},
    }},
    webRequest: {{
      onBeforeSendHeaders: {{ addListener: () => {{}} }},
      onCompleted: {{ addListener: (fn) => {{ captured.onCompleted = fn; }} }},
      onErrorOccurred: {{ addListener: () => {{}} }},
    }},
    runtime: {{
      lastError: null,
      onInstalled: {{ addListener: () => {{}} }},
      onStartup: {{ addListener: () => {{}} }},
      onMessage: {{ addListener: (fn) => {{ captured.onMessage = fn; }} }},
    }},
  }},
}};

const code = fs.readFileSync('{bg_path}', 'utf8');
vm.runInNewContext(code, sandbox, {{ filename: 'background.js' }});

(async () => {{
  const mediaUrl = 'http://127.0.0.1:{port}/hls/index-v1-a1.m3u8?t=abc';
  const alphaUrl = 'http://127.0.0.1:{port}/hls/alpha.m3u8?t=abc';

  captured.onCompleted({{
    tabId: 42,
    requestId: 'r1',
    url: mediaUrl,
    statusCode: 200,
    initiator: 'https://example.org',
    responseHeaders: [{{ name: 'content-type', value: 'application/vnd.apple.mpegurl' }}],
  }});
  captured.onCompleted({{
    tabId: 42,
    requestId: 'r2',
    url: alphaUrl,
    statusCode: 200,
    initiator: 'https://example.org',
    responseHeaders: [{{ name: 'content-type', value: 'application/vnd.apple.mpegurl' }}],
  }});

  await new Promise((r) => setTimeout(r, 350));

  const res = await new Promise((resolve) => {{
    captured.onMessage(
      {{ type: 'enqueue', url: 'https://example.org/watch/ep1', title: 'Firefly Wedding Ep 1', notifyOnFail: false }},
      {{ tab: {{ id: 42, url: 'https://example.org/watch/ep1', title: 'Firefly Wedding Ep 1' }} }},
      resolve
    );
  }});

  console.log(JSON.stringify({{ res, enqueued: captured.enqueued }}));
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, timeout=10)
        assert proc.returncode == 0, f"Node harness failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        enq = out["enqueued"]
        assert out["res"]["ok"] is True, out
        assert enq["url"].endswith("/hls/alpha.m3u8?t=abc"), f"URL prioritaire inattendue: {enq}"
        assert enq["master_url"].endswith("/hls/alpha.m3u8?t=abc"), f"master_url inattendu: {enq}"
        assert enq["media_url"].endswith("/hls/index-v1-a1.m3u8?t=abc"), f"media_url inattendu: {enq}"
        print(f"  OK -> master sniffé & priorisé: {enq['url']}")
        srv.shutdown()


def test_2_sibling_master_discovery_and_avg_bandwidth() -> None:
    print("[Test 2] Découverte automatique master.m3u8 frère & parent (token préservé + AVERAGE-BANDWIDTH)...")
    media_text = _make_media_playlist(200, 6.875)  # total = 1375.0s = 22:55
    master_text = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=5500000,AVERAGE-BANDWIDTH=4800000,RESOLUTION=1920x1080\n"
        "index-v1-a1.m3u8?t=sig123\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=2900000,AVERAGE-BANDWIDTH=2400000,RESOLUTION=1280x720\n"
        "index-v2-a1.m3u8?t=sig123\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=1400000,AVERAGE-BANDWIDTH=1100000,RESOLUTION=854x480\n"
        "index-v3-a1.m3u8?t=sig123\n"
    )
    parent_master_text = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=5000000,AVERAGE-BANDWIDTH=4000000,RESOLUTION=1920x1080\n"
        "sub/index-v1-a1.m3u8?t=sig123\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=2000000,AVERAGE-BANDWIDTH=1600000,RESOLUTION=1280x720\n"
        "sub/index-v2-a1.m3u8?t=sig123\n"
    )

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.query != "t=sig123":
                self.send_response(403)
                self.end_headers()
                return
            if parsed.path in (
                "/hls2/01/03039/video/index-v1-a1.m3u8",
                "/hls2/01/video/sub/index-v1-a1.m3u8",
            ):
                data = media_text.encode("utf-8")
            elif parsed.path == "/hls2/01/03039/video/master.m3u8":
                data = master_text.encode("utf-8")
            elif parsed.path == "/hls2/01/video/master.m3u8":
                data = parent_master_text.encode("utf-8")
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with _ReusableTCPServer(("127.0.0.1", 0), _Handler) as srv:
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        # Cas A : master.m3u8 dans le même dossier
        sub_url = f"http://127.0.0.1:{port}/hls2/01/03039/video/index-v1-a1.m3u8?t=sig123"
        res = vd.analyze_url(sub_url)
        assert res["ok"] is True, res
        assert res["mode"] == "hls", res
        assert res["url"].endswith("/hls2/01/03039/video/master.m3u8?t=sig123"), res["url"]
        labels = [q["label"] for q in res["qualities"]]
        assert labels == [
            "1080p MP4 (HLS)",
            "720p MP4 (HLS)",
            "480p MP4 (HLS)",
            "Audio MP3 (320 kbps)",
        ], labels
        expected_1080 = int(round((4_800_000 / 8.0) * 1375.0))
        assert res["filesize"] == expected_1080, f"Attendu {expected_1080}, reçu {res['filesize']}"
        assert res["filesize_is_estimate"] is True
        print(f"  OK frère -> {labels} | 1080p = {res['filesize'] / (1024*1024):.2f} Mo (AVERAGE-BANDWIDTH)")

        # Cas B : master.m3u8 dans le dossier parent (../master.m3u8)
        nested_url = f"http://127.0.0.1:{port}/hls2/01/video/sub/index-v1-a1.m3u8?t=sig123"
        res_p = vd.analyze_url(nested_url)
        assert res_p["ok"] is True, res_p
        assert res_p["url"].endswith("/hls2/01/video/master.m3u8?t=sig123"), res_p["url"]
        labels_p = [q["label"] for q in res_p["qualities"]]
        assert labels_p == ["1080p MP4 (HLS)", "720p MP4 (HLS)", "Audio MP3 (320 kbps)"], labels_p
        expected_p = int(round((4_000_000 / 8.0) * 1375.0))
        assert res_p["filesize"] == expected_p, f"Attendu {expected_p}, reçu {res_p['filesize']}"
        print(f"  OK parent -> {labels_p} | 1080p = {res_p['filesize'] / (1024*1024):.2f} Mo")
        srv.shutdown()


def test_3_distributed_4_point_sampling() -> None:
    print("[Test 3] Échantillonnage parallèle 4 points (10 %, 35 %, 60 %, 85 %) sur 200 segments...")
    lock = threading.Lock()
    requested_indices: list[tuple[str, int]] = []
    tiny_size = 50 * 1024
    real_size = 3_500_000

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def _seg_idx(self) -> int:
            m = re.search(r"seg_(\d+)\.ts", self.path)
            return int(m.group(1)) if m else -1

        def do_HEAD(self) -> None:
            idx = self._seg_idx()
            if idx < 0:
                self.send_response(404)
                self.end_headers()
                return
            with lock:
                requested_indices.append(("HEAD", idx))
            size = tiny_size if idx <= 4 else real_size
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Content-Length", str(size))
            self.end_headers()

        def do_GET(self) -> None:
            idx = self._seg_idx()
            if idx < 0:
                self.send_response(404)
                self.end_headers()
                return
            with lock:
                requested_indices.append(("GET", idx))
            size = tiny_size if idx <= 4 else real_size
            # Renvoie une charge utile compacte mais annonce le Content-Length réel
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            try:
                self.wfile.write(b"\x47" * min(size, 64 * 1024))
            except OSError:
                pass

    with _ReusableTCPServer(("127.0.0.1", 0), _Handler) as srv:
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        segments = [
            {"url": f"http://127.0.0.1:{port}/seg_{i}.ts", "duration": 6.875, "key": None, "byte_range": None}
            for i in range(200)
        ]

        # Test avec HEAD uniquement
        est_bytes, det_h = vd._probe_hls_size_and_resolution(
            segments, None, total_duration=1375.0, probe_resolution=False
        )
        sampled = {idx for _m, idx in requested_indices}
        assert sampled == {20, 70, 120, 170}, f"Indices inattendus: {sampled}"
        true_bytes = 200 * real_size  # 700_000_000 o (~667.57 MiB)
        rel_err = abs(est_bytes - true_bytes) / true_bytes
        assert rel_err <= 0.05, f"Estimation trop éloignée: {est_bytes} vs {true_bytes} (err={rel_err:.2%})"
        assert det_h == 0
        print(
            f"  OK HEAD -> indices={sorted(sampled)} | estimé={est_bytes/(1024*1024):.2f} Mo "
            f"(réel={true_bytes/(1024*1024):.2f} Mo, écart={rel_err:.2%})"
        )

        # Vérifie que probe_resolution=True utilise bien le 1er index distribué (20), pas 0
        requested_indices.clear()
        est_bytes2, _ = vd._probe_hls_size_and_resolution(
            segments, None, total_duration=1375.0, probe_resolution=True
        )
        get_idxs = {idx for m, idx in requested_indices if m == "GET"}
        all_idxs = {idx for _m, idx in requested_indices}
        assert all_idxs == {20, 70, 120, 170}, f"Indices inattendus (probe_res=True): {all_idxs}"
        assert 20 in get_idxs, f"GET résolution attendu sur index 20, reçu: {requested_indices}"
        assert abs(est_bytes2 - true_bytes) / true_bytes <= 0.05
        print(f"  OK probe_resolution=True -> GET sur index 20, indices={sorted(all_idxs)}")
        srv.shutdown()


def main() -> None:
    test_1_extension_ext_x_stream_inf_sniff()
    test_2_sibling_master_discovery_and_avg_bandwidth()
    test_3_distributed_4_point_sampling()
    print("\nALL V1.10.3 MASTER DISCOVERY & SAMPLING TESTS PASSED!")


if __name__ == "__main__":
    main()
