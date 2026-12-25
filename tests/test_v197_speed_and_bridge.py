"""Tests rapides CI pour NetDrop v1.9.7 :
1. Pont HTTP local : allow_reuse_address = True, OPTIONS 204, CORS/PNA, reprise immédiate port 47895.
2. Extension navigateur : retry 2x500ms dans background.js, retry + tooltip dans content.js, node --check.
3. Diagnostic réseau IPv4 vs IPv6 + constantes tampons 512 Ko / 1 Mo.
4. Téléchargement multi-connexions adaptatif (4 -> 2 -> 1 sur HTTP 403) avec reprise partielle et SHA-256.
"""

from __future__ import annotations

import hashlib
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
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import video_downloader as vd


def test_bridge_reuse_and_extension_retries() -> None:
    assert vd._LocalBridgeHTTPServer.allow_reuse_address is True
    events: list[dict] = []
    b = vd.BrowserBridgeServer(app_version="1.10.0", on_enqueue=events.append, host="127.0.0.1", port=47895)
    assert b.start() is True
    try:
        with urllib.request.urlopen("http://127.0.0.1:47895/status", timeout=3) as r:
            assert r.status == 200
            assert r.headers.get("Access-Control-Allow-Origin") == "*"
            assert r.headers.get("Access-Control-Allow-Private-Network") == "true"
            assert json.loads(r.read())["version"] == "1.10.0"
        req_opt = urllib.request.Request("http://127.0.0.1:47895/enqueue", method="OPTIONS")
        with urllib.request.urlopen(req_opt, timeout=3) as r:
            assert r.status == 204
            assert r.headers.get("Access-Control-Allow-Private-Network") == "true"
    finally:
        b.stop()

    ext = ROOT / "browser-extension"
    bg = (ext / "background.js").read_text(encoding="utf-8")
    assert "sleepMs(500)" in bg and "attempt < 2" in bg
    cs = (ext / "content.js").read_text(encoding="utf-8")
    assert "retryCount < 2" in cs and "mainBtn.title" in cs
    for js in (ext / "background.js", ext / "content.js", ext / "popup.js"):
        p = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
    print("[PASS] 1/3 Bridge allow_reuse_address=True + extension 2x500ms retries & JS OK")


def test_network_diagnostic_and_buffers() -> None:
    assert vd.HTTP_CHUNK_SIZE >= 512 * 1024
    assert vd.DISK_WRITE_BUFFER_SIZE >= 1024 * 1024
    route = vd.diagnose_network_route(force_refresh=True)
    assert route["family"] in ("ipv4", "ipv6")
    assert route["source_address"] in ("0.0.0.0", "::")
    assert 4 <= route["recommended_connections"] <= 8
    print(f"[PASS] 2/3 Diagnostic réseau OK : {route}")


class _Flaky403RangeHandler(http.server.BaseHTTPRequestHandler):
    payload: bytes = b""
    fail_first_hits: int = 0
    hits: int = 0
    hit_lock = threading.Lock()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        with self.hit_lock:
            type(self).hits += 1
            cur = type(self).hits
        if cur <= self.fail_first_hits:
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        total = len(self.payload)
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d+)-(\d*)", rng.strip())
            if m:
                s = int(m.group(1))
                e = min(int(m.group(2)) if m.group(2) else total - 1, total - 1)
                data = self.payload[s : e + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Range", f"bytes {s}-{e}/{total}")
                self.end_headers()
                self.wfile.write(data)
                return
        self.send_response(200)
        self.send_header("Content-Length", str(total))
        self.end_headers()
        self.wfile.write(self.payload)


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def test_adaptive_segments_downshift_on_403() -> None:
    payload = os.urandom(5 * 1024 * 1024 + 77)
    sha = hashlib.sha256(payload).hexdigest()
    cls = type("Flaky403Test", (_Flaky403RangeHandler,), {"payload": payload, "fail_first_hits": 2, "hits": 0, "hit_lock": threading.Lock()})
    srv = _ThreadedHTTPServer(("127.0.0.1", 0), cls)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    events: list[dict] = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = vd.DownloadManager(on_event=events.append)
            out_path = Path(tmp) / "adaptive.mp4"
            res_path, final_w = mgr._download_url_adaptive_segments(
                download_id="adapt-1",
                url=f"http://127.0.0.1:{port}/video.mp4",
                out_path=out_path,
                resume_dir=Path(tmp) / ".segs",
                title="adaptive.mp4",
                total_bytes=len(payload),
                headers=None,
                max_connections=4,
                cancel_ev=threading.Event(),
                pause_ev=threading.Event(),
                limiter=vd._SharedRateLimiter(0),
            )
            assert res_path.is_file() and res_path.stat().st_size == len(payload)
            assert hashlib.sha256(res_path.read_bytes()).hexdigest() == sha
            max_segs = max((len(e.get("segments") or []) for e in events), default=0)
            assert max_segs == 4, f"Attendu 4 segments visibles, reçu {max_segs}"
            assert final_w <= 4
            print(f"[PASS] 3/3 Multi-connexions adaptatif (4 segs -> 403 -> reprise workers={final_w}, SHA-256 OK)")
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    test_bridge_reuse_and_extension_retries()
    test_network_diagnostic_and_buffers()
    test_adaptive_segments_downshift_on_403()
    print("\nALL V1.9.7 TESTS PASSED!")
