"""Test E2E bidirectionnel réel (incl. fichier 32 Mo) : Chrome (web-mobile/p2p_client.js) <-> Python aiortc (p2p_engine.py)."""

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

LARGE_FILE_SIZE = 32 * 1024 * 1024  # 32 Mo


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


def test_chrome_aiortc_bidirectional_and_32mb() -> None:
    browser = find_browser()
    assert browser is not None, "Aucun navigateur Chromium trouvé pour le test E2E."

    tmp = Path(tempfile.mkdtemp(prefix="nd_e2e_32m_"))
    recv_dir = tmp / "pc_recv"
    send_dir = tmp / "pc_send"
    sink_dir = tmp / "mobile_sink"
    recv_dir.mkdir()
    send_dir.mkdir()
    sink_dir.mkdir()

    # Fichier 32 Mo PC -> Mobile (streaming réel sur disque)
    pc_file = send_dir / "large_32mb.bin"
    h_pc = hashlib.sha256()
    block_1mb = os.urandom(1024 * 1024)
    with pc_file.open("wb") as fh:
        for i in range(32):
            # Varier légèrement chaque bloc de 1 Mo tout en restant rapide
            chunk = bytes([i & 255]) + block_1mb[1:]
            fh.write(chunk)
            h_pc.update(chunk)
    pc_sha = h_pc.hexdigest()
    assert pc_file.stat().st_size == LARGE_FILE_SIZE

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
    wakelock_events: list[bool] = []
    sink_files: dict[str, Path] = {}
    sink_handles: dict[str, object] = {}
    sink_lock = threading.Lock()
    chrome_got_file = threading.Event()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(WEB_DIR), **kwargs)

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/test.html":
                html = f"""<!doctype html><html><body>
<script>
// Simule le plugin natif Android NetDropStorage (MediaStore streaming sur disque + FLAG_KEEP_SCREEN_ON)
let _hid = 0;
window.Capacitor = {{
  isNativePlatform: () => true,
  Plugins: {{
    NetDropStorage: {{
      setKeepScreenOn: ({{ enabled }}) => fetch('/wakelock', {{ method: 'POST', body: JSON.stringify({{ enabled }}) }}).then(() => ({{}})),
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
      post({{ kind: 'file_received', name: ev.file_name, size: ev.size, sha256: ev.sha256, saved_path: ev.saved_path }});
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
            raw = self.rfile.read(n)
            body = json.loads(raw.decode("utf-8")) if raw else {}

            if self.path == "/wakelock":
                wakelock_events.append(bool(body.get("enabled")))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return

            if self.path == "/sink/open":
                hid = str(body["id"])
                fname = Path(str(body["fileName"])).name
                dest = sink_dir / fname
                with sink_lock:
                    sink_files[hid] = dest
                    sink_handles[hid] = dest.open("wb")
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

        # Vérifier parsing candidat ICE brut & rejet propre de end-of-candidates
        raw_cand = P2PEngine._deserialize_candidate("candidate:123 1 udp 2122260223 192.168.1.20 50000 typ host")
        assert raw_cand is not None and raw_cand.sdpMid == "0" and raw_cand.sdpMLineIndex == 0
        assert P2PEngine._deserialize_candidate("") is None
        assert P2PEngine._deserialize_candidate({"candidate": "", "endOfCandidates": True}) is None
        print("[PASS] Raw string ICE candidate & empty end-of-candidates handling verified")

        # 2) PC -> Mobile : FICHIER DE 32 Mo (streaming MediaStore mocké + batched writes + SHA-256 incrémental)
        print("[INFO] Starting 32 MB PC -> Chrome streaming transfer...", flush=True)
        pc.send_paths([str(pc_file)], ["ND-MOBI-E2E1"], {"ND-MOBI-E2E1": "ChromeE2E"})
        assert pc_sent_done.wait(120.0), f"PC->Mobile 32MB send failed. pc_errors={pc_errors}, chrome_errors={chrome_errors}, diag={chrome_diag[-10:]}"
        assert chrome_got_file.wait(15.0), f"Chrome did not emit file_received for 32MB. diag={chrome_diag[-10:]}"

        rec = chrome_received[0]
        assert rec["name"] == "large_32mb.bin"
        assert rec["size"] == LARGE_FILE_SIZE
        assert rec["sha256"] == pc_sha, f"SHA mismatch: {rec['sha256']} != {pc_sha}"

        disk_file = sink_dir / "large_32mb.bin"
        assert disk_file.exists() and disk_file.stat().st_size == LARGE_FILE_SIZE
        assert sha256_file(disk_file) == pc_sha, "Streamed disk file SHA-256 mismatch!"
        print("[PASS] Python aiortc -> Chrome (32 MB streamed to disk, SHA-256 verified byte-for-byte)")

        # 3) Vérifier absence totale de "Erreur DataChannel" et "Stockage natif indisponible" + WakeLock
        joined = "\n".join(d["message"] for d in chrome_diag)
        assert "Erreur DataChannel" not in joined, f"Unexpected DataChannel error in diag: {joined}"
        assert "Stockage natif indisponible" not in joined, f"Unexpected storage fallback in diag: {joined}"
        assert "onrender.com" not in joined, f"Signaling URL leaked in diag: {joined}"
        assert "ws://" not in joined and "wss://" not in joined, f"WebSocket URL leaked in diag: {joined}"
        assert "Connexion au relais établie" in joined, f"Expected neutral relay message in diag: {joined}"
        assert not chrome_errors, f"Unexpected Chrome errors: {chrome_errors}"
        assert not pc_errors, f"Unexpected PC errors: {pc_errors}"
        assert True in wakelock_events, f"WakeLock never acquired: {wakelock_events}"
        # Attendre le release du WakeLock après la pause gracieuse de 450 ms
        import time
        deadline = time.monotonic() + 3.0
        while (not wakelock_events or wakelock_events[-1] is not False) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert wakelock_events[-1] is False, f"WakeLock never released: {wakelock_events}"
        print(f"[PASS] Zero DataChannel/storage errors, WakeLock acquired & released ({wakelock_events}), {len(chrome_diag)} diag entries")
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
    test_chrome_aiortc_bidirectional_and_32mb()
    print("\nALL 32 MB CHROME <-> AIORTC E2E TESTS PASSED!")
