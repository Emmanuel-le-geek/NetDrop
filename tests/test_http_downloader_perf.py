"""Tests de performance du téléchargeur HTTP multi-connexions haute latence."""
from __future__ import annotations

import hashlib
import http.server
import os
import socket
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import video_downloader as vd


class _RangeServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, payload: bytes, throttle_bps_per_conn: int = 0, return_429_after: int = 0) -> None:
        self.payload = payload
        self.throttle_bps = throttle_bps_per_conn
        self.return_429_after = return_429_after
        self.range_req_count = 0
        self.seen_accept_encoding: list[str] = []
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _RangeHandler)


class _RangeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _fmt: str, *_args: object) -> None:
        return

    def do_HEAD(self) -> None:
        srv: _RangeServer = self.server  # type: ignore[assignment]
        self.send_response(200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(srv.payload)))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()

    def do_GET(self) -> None:
        srv: _RangeServer = self.server  # type: ignore[assignment]
        ae = str(self.headers.get("Accept-Encoding") or "")
        rng = str(self.headers.get("Range") or "")
        with srv.lock:
            srv.seen_accept_encoding.append(ae)
            if rng:
                srv.range_req_count += 1
                rc = srv.range_req_count
            else:
                rc = 0
        if srv.return_429_after > 0 and rc > srv.return_429_after:
            self.send_response(429)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        total = len(srv.payload)
        start, end = 0, total - 1
        code = 200
        if rng.startswith("bytes="):
            spec = rng[6:].split(",", 1)[0]
            s_part, e_part = spec.split("-", 1)
            start = int(s_part) if s_part else 0
            end = int(e_part) if e_part else total - 1
            end = min(end, total - 1)
            code = 206
        data = srv.payload[start : end + 1]
        self.send_response(code)
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        if srv.throttle_bps > 0:
            step = max(8192, srv.throttle_bps // 10)
            off = 0
            while off < len(data):
                blk = data[off : off + step]
                try:
                    self.wfile.write(blk)
                    self.wfile.flush()
                except OSError:
                    return
                off += len(blk)
                time.sleep(len(blk) / float(srv.throttle_bps))
        else:
            try:
                self.wfile.write(data)
            except OSError:
                return


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def test_1_socket_tuning_and_constants() -> None:
    print("[Test 1] Tuning TCP (SO_RCVBUF=4 Mo, TCP_NODELAY=1, pool_maxsize>=32, Accept-Encoding: identity)...")
    assert vd.SOCKET_RCVBUF_BYTES >= 2 * 1024 * 1024
    assert 256 * 1024 <= vd.HTTP_CHUNK_SIZE <= 512 * 1024
    assert vd.HTTP_POOL_MIN_SIZE >= 32
    opts = vd._build_socket_options()
    assert (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1) in opts
    assert (socket.SOL_SOCKET, socket.SO_RCVBUF, vd.SOCKET_RCVBUF_BYTES) in opts
    sess = vd._build_high_latency_session(pool_size=32)
    try:
        assert sess.headers.get("Accept-Encoding") == "identity"
        adapter = sess.get_adapter("https://example.com")
        assert adapter._pool_maxsize >= 32
    finally:
        sess.close()

    dm = vd.DownloadManager(on_event=lambda _e: None)
    assert dm.get_direct_connections_mode() == "auto"
    assert dm.get_direct_connections() == 8
    assert dm.set_direct_connections(16) == 16
    assert dm.get_direct_connections_mode() == "fixed"
    assert dm.set_direct_connections(24) == 24
    assert dm.set_direct_connections("auto") == "auto"
    assert dm.get_direct_connections_mode() == "auto"
    print("  OK")


def test_2_16_workers_lock_free_disk_sha256() -> None:
    print("[Test 2] 16 workers concurrents sans verrou disque global -> SHA-256 strictement identique (12 Mo)...")
    payload = os.urandom(12 * 1024 * 1024)
    expected = _sha256_bytes(payload)
    srv = _RangeServer(payload)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/big_file.bin"
        dm = vd.DownloadManager(on_event=lambda _e: None)
        with tempfile.TemporaryDirectory() as tmp:
            out = dm._download_direct_http(
                download_id="perf_16w",
                url=url,
                dest_dir=Path(tmp),
                display_title="big_file.bin",
                direct_info={"ok": True, "url": url, "filename": "big_file.bin", "total_bytes": len(payload), "supports_range": True, "range_probed": True},
                cancel_ev=threading.Event(),
                max_workers_override=16,
            )
            assert out.is_file()
            assert _sha256_file(out) == expected
            assert srv.range_req_count >= 16, f"Attendu >=16 requêtes Range, obtenu {srv.range_req_count}"
            assert all(ae == "identity" for ae in srv.seen_accept_encoding), f"Accept-Encoding non identity : {set(srv.seen_accept_encoding)}"
    finally:
        srv.shutdown()
        srv.server_close()
    print("  OK")


def test_3_auto_scale_8_to_16() -> None:
    print("[Test 3] Auto-scaling 8 -> 16 sur serveur lent + SHA-256 exact...")
    payload = os.urandom(6 * 1024 * 1024)
    expected = _sha256_bytes(payload)
    # 150 Ko/s/connexion -> < 250 Ko/s/seg donc auto-scaling 8 -> 16 déclenché après 0.35 s
    srv = _RangeServer(payload, throttle_bps_per_conn=150 * 1024)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    events: list[dict[str, object]] = []
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/slow_swiss.bin"
        dm = vd.DownloadManager(on_event=events.append)
        dm.set_direct_connections("auto")
        with tempfile.TemporaryDirectory() as tmp:
            out = dm._download_direct_http(
                download_id="perf_auto",
                url=url,
                dest_dir=Path(tmp),
                display_title="slow_swiss.bin",
                direct_info={"ok": True, "url": url, "filename": "slow_swiss.bin", "total_bytes": len(payload), "supports_range": True, "range_probed": True},
                cancel_ev=threading.Event(),
                auto_scale_eval_seconds=0.35,
            )
            assert out.is_file()
            assert _sha256_file(out) == expected
            assert srv.range_req_count > 8, f"L'auto-scaling 8->16 devait ouvrir >8 requêtes Range, obtenu {srv.range_req_count}"
    finally:
        srv.shutdown()
        srv.server_close()
    print(f"  OK ({srv.range_req_count} requêtes Range dynamiques, SHA-256 exact)")


def test_4_rate_limit_step_down() -> None:
    print("[Test 4] Step-down propre sur HTTP 429 sans corruption...")
    payload = os.urandom(5 * 1024 * 1024)
    expected = _sha256_bytes(payload)
    # Renvoie 429 uniquement sur la 9e requête Range, puis réussit à nouveau
    srv = _RangeServer(payload)
    orig_do_get = _RangeHandler.do_GET
    hits = {"done": False}

    def _flaky_get(self_h: _RangeHandler) -> None:
        if not hits["done"] and str(self_h.headers.get("Range") or "") and srv.range_req_count >= 5:
            hits["done"] = True
            self_h.send_response(429)
            self_h.send_header("Content-Length", "0")
            self_h.end_headers()
            return
        orig_do_get(self_h)

    _RangeHandler.do_GET = _flaky_get  # type: ignore[method-assign]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/rl_file.bin"
        dm = vd.DownloadManager(on_event=lambda _e: None)
        dm.set_direct_connections("auto")
        with tempfile.TemporaryDirectory() as tmp:
            out = dm._download_direct_http(
                download_id="perf_429",
                url=url,
                dest_dir=Path(tmp),
                display_title="rl_file.bin",
                direct_info={"ok": True, "url": url, "filename": "rl_file.bin", "total_bytes": len(payload), "supports_range": True, "range_probed": True},
                cancel_ev=threading.Event(),
                auto_scale_eval_seconds=0.25,
            )
            assert hits["done"]
            assert out.is_file()
            assert _sha256_file(out) == expected
    finally:
        _RangeHandler.do_GET = orig_do_get  # type: ignore[method-assign]
        srv.shutdown()
        srv.server_close()
    print("  OK")


def main() -> None:
    test_1_socket_tuning_and_constants()
    test_2_16_workers_lock_free_disk_sha256()
    test_3_auto_scale_8_to_16()
    test_4_rate_limit_step_down()
    print("\nALL HTTP DOWNLOADER HIGH-LATENCY PERF TESTS PASSED!")


if __name__ == "__main__":
    main()
