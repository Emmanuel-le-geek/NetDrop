"""Test E2E bidirectionnel réel : Chrome (web-mobile/p2p_client.js) <-> Python aiortc (p2p_engine.py)."""

from __future__ import annotations

import asyncio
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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from p2p_engine import P2PEngine
from signaling_server import SignalingServer

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web-mobile"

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


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_chrome_aiortc_bidirectional() -> None:
    browser = find_browser()
    assert browser is not None, "Aucun navigateur Chromium trouvé pour le test E2E."

    tmp = Path(tempfile.mkdtemp(prefix="nd_e2e_cr_"))
    recv_dir = tmp / "pc_recv"
    send_dir = tmp / "pc_send"
    recv_dir.mkdir()
    send_dir.mkdir()

    # Fichier PC -> Mobile (300 Ko)
    pc_payload = os.urandom(300 * 1024)
    pc_file = send_dir / "from_pc.bin"
    pc_file.write_bytes(pc_payload)
    pc_sha = sha256_bytes(pc_payload)

    # Serveur de signalisation local
    sig_loop = asyncio.new_event_loop()
    sig = SignalingServer(host="127.0.0.1", port=0)
    sig_ready = threading.Event()
    sig_stop: asyncio.Event | None = None

    def _run_sig() -> None:
        nonlocal sig_stop
        asyncio.set_event_loop(sig_loop)
        sig_stop = asyncio.Event()

        async def _main() -> None:
            await sig.start()
            sig_ready.set()
            assert sig_stop is not None
            await sig_stop.wait()
            await sig.stop()

        sig_loop.run_until_complete(_main())

    sig_thread = threading.Thread(target=_run_sig, daemon=True)
    sig_thread.start()
    assert sig_ready.wait(5.0)
    ws_url = f"ws://127.0.0.1:{sig.bound_port}"

    chrome_diag: list[dict] = []
    chrome_received: list[dict] = []
    chrome_errors: list[dict] = []
    chrome_got_file = threading.Event()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(WEB_DIR), **kwargs)

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/test.html":
                html = f"""<!doctype html><html><body>
<script src="/sha256.js"></script>
<script src="/p2p_client.js"></script>
<script>
const post = (obj) => fetch('/log', {{ method: 'POST', body: JSON.stringify(obj) }}).catch(() => {{}});
window.onerror = (m) => post({{ kind: 'error', msg: String(m) }});
const client = new NetDropP2PClient({{
  deviceId: 'ND-MOBI-E2E1',
  deviceName: 'ChromeE2E',
  signalingUrl: {json.dumps(ws_url)},
  peers: ['ND-PC00-E2E1'],
  stunServers: ['stun:stun.l.google.com:19302'],
  onEvent: (ev) => {{
    if (ev.type === 'diag_log') {{
      post({{ kind: 'diag', level: ev.level, message: ev.message }});
    }} else if (ev.type === 'file_received') {{
      post({{ kind: 'file_received', name: ev.file_name, size: ev.size, sha256: ev.sha256 }});
    }} else if (ev.type === 'transfer_progress' && ev.status === 'failed') {{
      post({{ kind: 'error', msg: ev.error }});
    }} else if (ev.type === 'signaling_status' && ev.status === 'connected') {{
      const bytes = new Uint8Array(250 * 1024);
      for (let i = 0; i < bytes.length; i++) bytes[i] = (i * 37 + 13) & 255;
      const f = new File([bytes], 'from_mobile.bin', {{ type: 'application/octet-stream' }});
      setTimeout(() => client.sendFiles([f], ['ND-PC00-E2E1'], {{ 'ND-PC00-E2E1': 'PC' }}), 600);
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
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            kind = body.get("kind")
            if kind == "diag":
                chrome_diag.append(body)
            elif kind == "file_received":
                chrome_received.append(body)
                chrome_got_file.set()
            elif kind == "error":
                chrome_errors.append(body)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    http_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    pc_got_file = threading.Event()
    pc_sent_done = threading.Event()
    pc_errors: list[str] = []
    pc_saw_mobile_type = threading.Event()

    def on_pc(ev: dict) -> None:
        if ev.get("type") == "presence" and ev.get("peer_id") == "ND-MOBI-E2E1" and ev.get("device_type") == "mobile":
            pc_saw_mobile_type.set()
        elif ev.get("type") == "presence_snapshot":
            info = (ev.get("statuses") or {}).get("ND-MOBI-E2E1") or {}
            if info.get("device_type") == "mobile":
                pc_saw_mobile_type.set()
        if ev.get("type") == "transfer_completed" and ev.get("direction") == "receive":
            pc_got_file.set()
        elif ev.get("type") == "transfer_completed" and ev.get("direction") == "send":
            pc_sent_done.set()
        elif ev.get("type") == "transfer_progress" and ev.get("status") == "failed":
            pc_errors.append(str(ev.get("error") or "failed"))

    pc = P2PEngine(
        "ND-PC00-E2E1",
        "PC",
        ws_url,
        str(recv_dir),
        ["ND-MOBI-E2E1"],
        stun_servers=["stun:stun.l.google.com:19302"],
        on_event=on_pc,
    )
    pc.start()

    chrome_proc = subprocess.Popen(
        [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            f"--user-data-dir={tmp / 'profile'}",
            f"http://127.0.0.1:{http_port}/test.html",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        # 1) Mobile -> PC (250 Ko, chunks 16 Ko côté Chrome -> aiortc)
        assert pc_got_file.wait(30.0), f"Mobile->PC failed. errors={chrome_errors}, pc_errors={pc_errors}, diag={chrome_diag}"
        assert pc_saw_mobile_type.wait(5.0), "PC did not receive device_type='mobile' from SignalingServer!"
        expected_mobile = bytes((i * 37 + 13) & 255 for i in range(250 * 1024))
        got_path = recv_dir / "from_mobile.bin"
        assert got_path.exists(), f"Missing {got_path}"
        assert got_path.read_bytes() == expected_mobile, "Mobile->PC content mismatch!"
        print("[PASS] device_type='mobile' propagated via SignalingServer -> P2PEngine")
        print("[PASS] Chrome -> Python aiortc (250 KiB, 16 KiB chunks, SHA-256 verified)")

        # Vérifier aussi le parsing des candidats ICE bruts (str) et le rejet propre de end-of-candidates
        raw_cand = P2PEngine._deserialize_candidate("candidate:123 1 udp 2122260223 192.168.1.20 50000 typ host")
        assert raw_cand is not None and raw_cand.sdpMid == "0" and raw_cand.sdpMLineIndex == 0
        assert P2PEngine._deserialize_candidate("") is None
        assert P2PEngine._deserialize_candidate({"candidate": "", "endOfCandidates": True}) is None
        print("[PASS] Raw string ICE candidate & empty end-of-candidates handling verified")

        # 2) PC -> Mobile (300 Ko, chunks 32 Ko côté aiortc -> Chrome)
        pc.send_paths([str(pc_file)], ["ND-MOBI-E2E1"], {"ND-MOBI-E2E1": "ChromeE2E"})
        assert pc_sent_done.wait(25.0), f"PC->Mobile send failed. pc_errors={pc_errors}, chrome_errors={chrome_errors}"
        assert chrome_got_file.wait(10.0), f"Chrome did not emit file_received. diag={chrome_diag}"
        rec = chrome_received[0]
        assert rec["name"] == "from_pc.bin"
        assert rec["size"] == len(pc_payload)
        assert rec["sha256"] == pc_sha, f"SHA mismatch: {rec['sha256']} != {pc_sha}"
        print("[PASS] Python aiortc -> Chrome (300 KiB, 32 KiB chunks, SHA-256 verified)")

        # 3) Diagnostic logs emitted properly
        joined = "\n".join(d["message"] for d in chrome_diag)
        assert "iceConnectionState=" in joined, f"Missing iceConnectionState diag log: {joined}"
        assert "DataChannel" in joined, f"Missing DataChannel diag log: {joined}"
        assert not chrome_errors, f"Unexpected Chrome errors: {chrome_errors}"
        assert not pc_errors, f"Unexpected PC errors: {pc_errors}"
        print(f"[PASS] Diagnostic logs verified ({len(chrome_diag)} entries emitted)")
    finally:
        chrome_proc.terminate()
        try:
            chrome_proc.wait(5)
        except Exception:
            chrome_proc.kill()
        pc.stop()
        httpd.shutdown()
        if sig_stop is not None:
            sig_loop.call_soon_threadsafe(sig_stop.set)
        sig_thread.join(timeout=5.0)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_chrome_aiortc_bidirectional()
    print("\nALL CHROME <-> AIORTC E2E TESTS PASSED!")
