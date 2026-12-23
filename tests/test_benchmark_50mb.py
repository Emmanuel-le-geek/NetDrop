"""Benchmark local 50 Mo : PC <-> PC (aiortc) et PC -> Chrome/Android (web-mobile/p2p_client.js)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import p2p_engine
from p2p_engine import P2PEngine
from signaling_server import SignalingServer

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web-mobile"

FILE_SIZE = 50 * 1024 * 1024  # 50 Mio (52 428 800 octets)

CHROME_CANDIDATES = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
)


def find_browser() -> Path | None:
    for cand in CHROME_CANDIDATES:
        if cand.exists():
            return cand
    return None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def create_50mb_file(path: Path) -> str:
    h = hashlib.sha256()
    block_1mb = os.urandom(1024 * 1024)
    with path.open("wb") as fh:
        for i in range(50):
            blk = bytes([i & 255]) + block_1mb[1:]
            fh.write(blk)
            h.update(blk)
    assert path.stat().st_size == FILE_SIZE
    return h.hexdigest()


def start_local_signaling() -> tuple[SignalingServer, asyncio.AbstractEventLoop, asyncio.Event, threading.Thread]:
    loop = asyncio.new_event_loop()
    sig = SignalingServer(host="127.0.0.1", port=0)
    ready = threading.Event()
    stop_ev: asyncio.Event | None = None

    def _run() -> None:
        nonlocal stop_ev
        asyncio.set_event_loop(loop)
        stop_ev = asyncio.Event()

        async def _main() -> None:
            await sig.start()
            ready.set()
            assert stop_ev is not None
            await stop_ev.wait()
            await sig.stop()

        loop.run_until_complete(_main())

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    assert ready.wait(5.0)
    assert stop_ev is not None
    return sig, loop, stop_ev, th


def bench_pc_to_pc(src_file: Path, expected_sha: str, tmp: Path) -> dict:
    recv_dir = tmp / "pc_pc_recv"
    recv_dir.mkdir(exist_ok=True)
    sig, sig_loop, sig_stop, sig_thread = start_local_signaling()
    ws_url = f"ws://127.0.0.1:{sig.bound_port}"

    tx_start: float | None = None
    tx_done_ev = threading.Event()
    rx_done_ev = threading.Event()
    rx_event: dict = {}
    tx_event: dict = {}
    dc_errors: list[str] = []
    progress_count_tx = 0
    progress_count_rx = 0
    rx_ready = threading.Event()
    tx_ready = threading.Event()
    peer_online = threading.Event()

    def on_rx(ev: dict) -> None:
        nonlocal progress_count_rx, rx_event
        t = ev.get("type")
        if t == "signaling_status" and ev.get("status") == "connected":
            rx_ready.set()
        elif t == "transfer_progress":
            if ev.get("status") == "transferring":
                progress_count_rx += 1
            elif ev.get("status") == "failed":
                dc_errors.append(f"RX: {ev.get('error')}")
        elif t == "transfer_completed" and ev.get("direction") == "receive":
            rx_event = dict(ev)
            rx_done_ev.set()

    def on_tx(ev: dict) -> None:
        nonlocal tx_start, progress_count_tx, tx_event
        t = ev.get("type")
        if t == "signaling_status" and ev.get("status") == "connected":
            tx_ready.set()
        elif t == "presence" and ev.get("peer_id") == "ND-BENC-RX01" and ev.get("online"):
            peer_online.set()
        elif t == "presence_snapshot":
            info = (ev.get("statuses") or {}).get("ND-BENC-RX01") or {}
            if info.get("online"):
                peer_online.set()
        elif t == "transfer_progress":
            if ev.get("status") == "transferring":
                if tx_start is None:
                    tx_start = time.monotonic()
                progress_count_tx += 1
            elif ev.get("status") == "failed":
                dc_errors.append(f"TX: {ev.get('error')}")
        elif t == "transfer_completed" and ev.get("direction") == "send":
            tx_event = dict(ev)
            tx_done_ev.set()

    rx = P2PEngine(
        device_id="ND-BENC-RX01",
        device_name="PC-RX",
        signaling_url=ws_url,
        receive_dir=str(recv_dir),
        peers=["ND-BENC-TX01"],
        stun_servers=["stun:stun.l.google.com:19302"],
        on_event=on_rx,
    )
    tx = P2PEngine(
        device_id="ND-BENC-TX01",
        device_name="PC-TX",
        signaling_url=ws_url,
        receive_dir=str(tmp / "pc_tx_unused"),
        peers=["ND-BENC-RX01"],
        stun_servers=["stun:stun.l.google.com:19302"],
        on_event=on_tx,
    )

    try:
        rx.start()
        tx.start()
        assert rx_ready.wait(10.0) and tx_ready.wait(10.0)
        assert peer_online.wait(10.0)

        t0 = time.monotonic()
        tx.send_paths([str(src_file)], ["ND-BENC-RX01"], {"ND-BENC-RX01": "PC-RX"})
        assert rx_done_ev.wait(180.0), f"PC->PC timeout. errors={dc_errors}"
        assert tx_done_ev.wait(30.0), f"PC->PC TX done timeout. errors={dc_errors}"
        t1 = time.monotonic()

        saved = Path(str(rx_event.get("saved_path") or ""))
        assert saved.exists() and saved.stat().st_size == FILE_SIZE
        sha_ok = sha256_file(saved) == expected_sha
        assert sha_ok, "PC->PC SHA-256 mismatch!"
        assert not dc_errors, f"PC->PC errors: {dc_errors}"

        wall_s = t1 - (tx_start or t0)
        avg_mbps = (FILE_SIZE / (1024 * 1024)) / max(0.001, wall_s)
        emitted_chunk = tx_event.get("chunk_size") or rx_event.get("chunk_size") or p2p_engine.CHUNK_SIZE
        ice_pair = tx_event.get("ice_pair") or rx_event.get("ice_pair") or "unknown"
        assert ice_pair != "unknown", f"Expected real ICE pair type, got {ice_pair}"
        return {
            "mode": "PC <-> PC (50 Mo)",
            "duration_s": round(wall_s, 3),
            "total_wall_s": round(t1 - t0, 3),
            "avg_speed_mbps": round(avg_mbps, 2),
            "chunk_size": int(emitted_chunk),
            "max_message_size": tx_event.get("max_message_size"),
            "ice_pair": ice_pair,
            "ice_pair_rx": rx_event.get("ice_pair"),
            "emitted_tx_speed": tx_event.get("avg_speed_mbps"),
            "emitted_tx_duration": tx_event.get("duration_seconds"),
            "progress_events_tx": progress_count_tx,
            "progress_events_rx": progress_count_rx,
            "sha256_ok": sha_ok,
            "dc_errors": len(dc_errors),
        }
    finally:
        tx.stop()
        rx.stop()
        sig_loop.call_soon_threadsafe(sig_stop.set)
        sig_thread.join(timeout=5.0)


def bench_pc_to_chrome(src_file: Path, expected_sha: str, tmp: Path) -> dict:
    browser = find_browser()
    assert browser is not None, "Aucun navigateur Chromium trouvé."

    sink_dir = tmp / "mobile_sink"
    sink_dir.mkdir(exist_ok=True)
    sig, sig_loop, sig_stop, sig_thread = start_local_signaling()
    ws_url = f"ws://127.0.0.1:{sig.bound_port}"

    chrome_diag: list[dict] = []
    chrome_received: list[dict] = []
    chrome_errors: list[dict] = []
    chrome_rx_ev: dict = {}
    chrome_progress_events = 0
    sink_files: dict[str, Path] = {}
    sink_handles: dict[str, object] = {}
    sink_lock = threading.Lock()
    chrome_got_file = threading.Event()
    chrome_rx_done = threading.Event()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(WEB_DIR), **kwargs)

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/bench.html":
                html = f"""<!doctype html><html><body>
<script>
let _hid = 0;
window.Capacitor = {{
  isNativePlatform: () => true,
  Plugins: {{
    NetDropStorage: {{
      setKeepScreenOn: () => Promise.resolve({{}}),
      openFile: ({{ fileName }}) => {{
        const id = 'h' + (++_hid);
        return fetch('/sink/open', {{ method: 'POST', body: JSON.stringify({{ id, fileName }}) }})
          .then(r => r.json());
      }},
      appendChunk: ({{ handleId, base64 }}) =>
        fetch('/sink/append', {{ method: 'POST', body: JSON.stringify({{ handleId, base64 }}) }}).then(() => ({{}})),
      closeFile: ({{ handleId, abort }}) =>
        fetch('/sink/close', {{ method: 'POST', body: JSON.stringify({{ handleId, abort }}) }}).then(r => r.json()),
    }}
  }}
}};
</script>
<script src="/sha256.js"></script>
<script src="/p2p_client.js"></script>
<script>
const post = (obj) => fetch('/log', {{ method: 'POST', body: JSON.stringify(obj) }}).catch(() => {{}});
window.onerror = (m) => post({{ kind: 'error', msg: String(m) }});
let _progCount = 0;
const client = new NetDropP2PClient({{
  deviceId: 'ND-MOBI-BN01',
  deviceName: 'ChromeBench',
  signalingUrl: {json.dumps(ws_url)},
  peers: ['ND-PC00-BN01'],
  stunServers: ['stun:stun.l.google.com:19302'],
  onEvent: (ev) => {{
    if (ev.type === 'diag_log') {{
      post({{ kind: 'diag', level: ev.level, message: ev.message }});
    }} else if (ev.type === 'transfer_progress' && ev.status === 'transferring') {{
      _progCount++;
    }} else if (ev.type === 'transfer_completed' && ev.direction === 'receive') {{
      post({{ kind: 'rx_done', ev, progCount: _progCount }});
    }} else if (ev.type === 'file_received') {{
      post({{ kind: 'file_received', name: ev.file_name, size: ev.size, sha256: ev.sha256 }});
    }} else if (ev.type === 'transfer_progress' && ev.status === 'failed') {{
      post({{ kind: 'error', msg: ev.error }});
    }}
  }}
}});
client.start();
</script></body></html>""".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html)
                return
            super().do_GET()

        def do_POST(self):
            nonlocal chrome_rx_ev, chrome_progress_events
            n = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(n)
            body = json.loads(raw.decode("utf-8")) if raw else {}

            if self.path == "/sink/open":
                hid = str(body["id"])
                fname = Path(str(body["fileName"])).name
                dest = sink_dir / fname
                with sink_lock:
                    sink_files[hid] = dest
                    sink_handles[hid] = dest.open("wb", buffering=1024 * 1024)
                resp = json.dumps({
                    "handleId": hid,
                    "savedPath": f"Downloads/NetDrop/{fname}",
                    "contentUri": f"content://media/external/downloads/{hid}",
                    "storageTier": "mediastore",
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(resp)
                return

            if self.path == "/sink/append":
                hid = str(body["handleId"])
                data = base64.b64decode(body.get("base64") or "")
                with sink_lock:
                    fh = sink_handles.get(hid)
                    if fh is not None:
                        fh.write(data)  # type: ignore[union-attr]
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return

            if self.path == "/sink/close":
                hid = str(body["handleId"])
                abort = bool(body.get("abort", False))
                with sink_lock:
                    fh = sink_handles.pop(hid, None)
                    dest = sink_files.get(hid)
                    if fh is not None:
                        fh.flush()  # type: ignore[union-attr]
                        fh.close()  # type: ignore[union-attr]
                    if abort and dest is not None:
                        dest.unlink(missing_ok=True)
                resp = json.dumps({
                    "savedPath": f"Downloads/NetDrop/{dest.name}" if dest else "",
                    "contentUri": f"content://media/external/downloads/{hid}",
                    "storageTier": "mediastore",
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(resp)
                return

            kind = body.get("kind")
            if kind == "diag":
                chrome_diag.append(body)
            elif kind == "file_received":
                chrome_received.append(body)
                chrome_got_file.set()
            elif kind == "rx_done":
                chrome_rx_ev = dict(body.get("ev") or {})
                chrome_progress_events = int(body.get("progCount") or 0)
                chrome_rx_done.set()
            elif kind == "error":
                chrome_errors.append(body)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

    class ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
        daemon_threads = True

    httpd = ThreadedTCPServer(("127.0.0.1", 0), Handler)
    http_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    tx_start: float | None = None
    tx_done_ev = threading.Event()
    tx_event: dict = {}
    pc_errors: list[str] = []
    progress_count_tx = 0
    mobile_online = threading.Event()
    pc_ready = threading.Event()

    def on_pc(ev: dict) -> None:
        nonlocal tx_start, progress_count_tx, tx_event
        t = ev.get("type")
        if t == "signaling_status" and ev.get("status") == "connected":
            pc_ready.set()
        elif t == "presence" and ev.get("peer_id") == "ND-MOBI-BN01" and ev.get("online"):
            mobile_online.set()
        elif t == "presence_snapshot":
            info = (ev.get("statuses") or {}).get("ND-MOBI-BN01") or {}
            if info.get("online"):
                mobile_online.set()
        elif t == "transfer_progress":
            if ev.get("status") == "transferring":
                if tx_start is None:
                    tx_start = time.monotonic()
                progress_count_tx += 1
            elif ev.get("status") == "failed":
                pc_errors.append(str(ev.get("error") or "failed"))
        elif t == "transfer_completed" and ev.get("direction") == "send":
            tx_event = dict(ev)
            tx_done_ev.set()

    pc = P2PEngine(
        device_id="ND-PC00-BN01",
        device_name="PC-Bench",
        signaling_url=ws_url,
        receive_dir=str(tmp / "pc_chrome_unused"),
        peers=["ND-MOBI-BN01"],
        stun_servers=["stun:stun.l.google.com:19302"],
        on_event=on_pc,
    )
    pc.start()
    assert pc_ready.wait(10.0)

    chrome_profile = tmp / "chrome_profile"
    chrome_proc = subprocess.Popen(
        [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--no-first-run",
            f"--user-data-dir={chrome_profile}",
            f"http://127.0.0.1:{http_port}/bench.html",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        assert mobile_online.wait(20.0), "Chrome client never came online."
        t0 = time.monotonic()
        pc.send_paths([str(src_file)], ["ND-MOBI-BN01"], {"ND-MOBI-BN01": "ChromeBench"})
        assert tx_done_ev.wait(180.0), f"PC->Chrome timeout. pc_errors={pc_errors}, chrome_errors={chrome_errors}, diag={chrome_diag[-10:]}"
        assert chrome_got_file.wait(15.0), f"Chrome did not emit file_received. diag={chrome_diag[-10:]}"
        t1 = time.monotonic()
        chrome_rx_done.wait(5.0)

        rec = chrome_received[0]
        disk_file = sink_dir / src_file.name
        assert disk_file.exists() and disk_file.stat().st_size == FILE_SIZE
        sha_ok = (rec["sha256"] == expected_sha) and (sha256_file(disk_file) == expected_sha)
        assert sha_ok, f"PC->Chrome SHA mismatch: {rec['sha256']} vs {expected_sha}"

        joined = "\n".join(d["message"] for d in chrome_diag)
        dc_err = ("Erreur DataChannel" in joined) or bool(chrome_errors) or bool(pc_errors)
        assert not dc_err, f"PC->Chrome errors: pc={pc_errors}, chrome={chrome_errors}, diag={joined[-600:]}"

        wall_s = t1 - (tx_start or t0)
        avg_mbps = (FILE_SIZE / (1024 * 1024)) / max(0.001, wall_s)
        emitted_chunk = tx_event.get("chunk_size") or chrome_rx_ev.get("chunk_size") or p2p_engine.CHUNK_SIZE
        ice_pair_tx = tx_event.get("ice_pair") or "unknown"
        ice_pair_rx = chrome_rx_ev.get("ice_pair") or "unknown"
        assert ice_pair_tx != "unknown", f"Expected real ICE pair type on PC TX, got {ice_pair_tx}"
        return {
            "mode": "PC -> Chrome/Android (50 Mo)",
            "duration_s": round(wall_s, 3),
            "total_wall_s": round(t1 - t0, 3),
            "avg_speed_mbps": round(avg_mbps, 2),
            "chunk_size": int(emitted_chunk),
            "max_message_size": tx_event.get("max_message_size"),
            "max_message_size_rx": chrome_rx_ev.get("max_message_size"),
            "ice_pair": ice_pair_tx,
            "ice_pair_rx": ice_pair_rx,
            "emitted_tx_speed": tx_event.get("avg_speed_mbps"),
            "emitted_tx_duration": tx_event.get("duration_seconds"),
            "emitted_rx_speed": chrome_rx_ev.get("avg_speed_mbps"),
            "progress_events_tx": progress_count_tx,
            "progress_events_rx": chrome_progress_events,
            "sha256_ok": sha_ok,
            "dc_errors": 0,
        }
    finally:
        chrome_proc.terminate()
        try:
            chrome_proc.wait(5)
        except Exception:
            chrome_proc.kill()
        pc.stop()
        httpd.shutdown()
        sig_loop.call_soon_threadsafe(sig_stop.set)
        sig_thread.join(timeout=5.0)


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nd_bench_50m_"))
    try:
        src = tmp / "bench_50mb.bin"
        expected_sha = create_50mb_file(src)
        res_pc = bench_pc_to_pc(src, expected_sha, tmp)
        res_mob = bench_pc_to_chrome(src, expected_sha, tmp)
        print("\n=== BENCHMARK 50 Mo ===")
        print(json.dumps([res_pc, res_mob], indent=2, ensure_ascii=False))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
