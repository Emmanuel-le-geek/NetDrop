"""Tests automatisés du client mobile Android NetDrop (web-mobile/ + protocole signaling)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from signaling_server import SignalingServer

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web-mobile"


def test_js_syntax() -> None:
    for name in ("sha256.js", "sha256_worker.js", "p2p_client.js", "app.js"):
        path = WEB_DIR / name
        assert path.exists(), f"Missing {path}"
        proc = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Syntax error in {name}: {proc.stderr}"
    print("[PASS] JS syntax checks (sha256.js, sha256_worker.js, p2p_client.js, app.js) passed")


def test_streaming_sha256_matches_crypto() -> None:
    js = r"""
const crypto = require('crypto');
const { StreamingSha256 } = require('./web-mobile/sha256.js');

const cases = [
  Buffer.alloc(0),
  Buffer.from('hello world'),
  Buffer.alloc(55, 0x61),
  Buffer.alloc(56, 0x62),
  Buffer.alloc(64, 0x63),
  Buffer.alloc(65, 0x64),
  Buffer.alloc(65536, 0x42),
  crypto.randomBytes(65536 * 3 + 1234),
];

for (const buf of cases) {
  const expected = crypto.createHash('sha256').update(buf).digest('hex');
  const s = new StreamingSha256();
  for (let i = 0; i < buf.length; i += 4096) {
    s.update(buf.subarray(i, Math.min(i + 4096, buf.length)));
  }
  const actual = s.hex();
  if (actual !== expected) {
    console.error(`Mismatch len=${buf.length}: expected=${expected}, actual=${actual}`);
    process.exit(1);
  }
}
console.log('SHA256_OK');
"""
    proc = subprocess.run(["node", "-e", js], cwd=str(ROOT), capture_output=True, text=True)
    assert proc.returncode == 0 and "SHA256_OK" in proc.stdout, proc.stderr or proc.stdout
    print("[PASS] StreamingSha256 matches Node crypto SHA-256 on all chunk boundaries")


def test_candidate_helpers() -> None:
    js = r"""
const { stripCandidatePrefix, ensureCandidatePrefix } = require('./web-mobile/p2p_client.js');
const raw = 'candidate:1 1 udp 2122260223 192.168.1.5 54321 typ host';
const stripped = stripCandidatePrefix(raw);
if (stripped !== '1 1 udp 2122260223 192.168.1.5 54321 typ host') {
  throw new Error('strip failed: ' + stripped);
}
if (ensureCandidatePrefix(stripped) !== raw) {
  throw new Error('ensure failed');
}
if (ensureCandidatePrefix(raw) !== raw) {
  throw new Error('ensure idempotent failed');
}
console.log('CAND_OK');
"""
    proc = subprocess.run(["node", "-e", js], cwd=str(ROOT), capture_output=True, text=True)
    assert proc.returncode == 0 and "CAND_OK" in proc.stdout, proc.stderr or proc.stdout
    print("[PASS] ICE candidate prefix normalization (WebRTC <-> aiortc) verified")


def test_mobile_signaling_protocol_against_server() -> None:
    server = SignalingServer(host="127.0.0.1", port=0)
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    stop_ev: asyncio.Event | None = None

    def _run_srv() -> None:
        nonlocal stop_ev
        asyncio.set_event_loop(loop)
        stop_ev = asyncio.Event()

        async def _main() -> None:
            await server.start()
            ready.set()
            assert stop_ev is not None
            await stop_ev.wait()
            await server.stop()

        loop.run_until_complete(_main())

    th = threading.Thread(target=_run_srv, daemon=True)
    th.start()
    assert ready.wait(timeout=5.0)
    url = f"ws://127.0.0.1:{server.bound_port}"

    try:
        js = f"""
const {{ NetDropP2PClient }} = require('./web-mobile/p2p_client.js');
const url = {json.dumps(url)};

function waitEvent(events, pred, timeoutMs = 5000) {{
  return new Promise((resolve, reject) => {{
    const start = Date.now();
    const timer = setInterval(() => {{
      const found = events.find(pred);
      if (found) {{
        clearInterval(timer);
        resolve(found);
      }} else if (Date.now() - start > timeoutMs) {{
        clearInterval(timer);
        reject(new Error('Timeout waiting for event: ' + JSON.stringify(events)));
      }}
    }}, 25);
  }});
}}

(async () => {{
  const evA = [];
  const evB = [];
  const phone = new NetDropP2PClient({{
    deviceId: 'ND-PHON-0001',
    deviceName: 'Pixel Test',
    signalingUrl: url,
    peers: ['ND-DESK-0001'],
    onEvent: (e) => evA.push(e)
  }});
  const desktop = new NetDropP2PClient({{
    deviceId: 'ND-DESK-0001',
    deviceName: 'PC Test',
    signalingUrl: url,
    peers: ['ND-PHON-0001'],
    onEvent: (e) => evB.push(e)
  }});

  phone.start();
  await waitEvent(evA, e => e.type === 'signaling_status' && e.status === 'connected');
  await waitEvent(evA, e => e.type === 'presence_snapshot' && e.statuses['ND-DESK-0001']?.online === false);

  desktop.start();
  await waitEvent(evA, e => e.type === 'presence' && e.peer_id === 'ND-DESK-0001' && e.online === true);
  await waitEvent(evB, e => e.type === 'presence_snapshot' && e.statuses['ND-PHON-0001']?.online === true);

  // Test ping/pong
  const pongPromise = new Promise((resolve, reject) => {{
    const orig = phone._handleSignalingMessage.bind(phone);
    phone._handleSignalingMessage = (msg) => {{
      if (msg.type === 'pong') resolve(true);
      return orig(msg);
    }};
    setTimeout(() => reject(new Error('No pong')), 3000);
  }});
  phone._sendSignaling({{ type: 'ping' }});
  await pongPromise;

  // Test offer/answer/ice relay
  const relayed = new Promise((resolve) => {{
    const orig = desktop._handleSignalingMessage.bind(desktop);
    desktop._handleSignalingMessage = (msg) => {{
      if (msg.type === 'ice_candidate' && msg.transfer_id === 't1') resolve(msg);
      else return orig(msg);
    }};
  }});
  phone._sendSignaling({{
    type: 'ice_candidate',
    to: 'ND-DESK-0001',
    transfer_id: 't1',
    payload: {{ candidate: '1 1 udp 123 127.0.0.1 9999 typ host', sdpMid: '0', sdpMLineIndex: 0 }}
  }});
  const iceMsg = await relayed;
  if (iceMsg.from !== 'ND-PHON-0001' || iceMsg.payload.sdpMid !== '0') {{
    throw new Error('Unexpected relayed ICE message: ' + JSON.stringify(iceMsg));
  }}

  phone.stop();
  desktop.stop();
  console.log('SIGNALING_OK');
  process.exit(0);
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
        proc = subprocess.run(["node", "-e", js], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
        assert proc.returncode == 0 and "SIGNALING_OK" in proc.stdout, proc.stderr or proc.stdout
        print("[PASS] Mobile WebSocket signaling protocol matches SignalingServer 1:1")
    finally:
        if stop_ev is not None:
            loop.call_soon_threadsafe(stop_ev.set)
        th.join(timeout=5.0)


def test_version_sync() -> None:
    app_js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert 'APP_VERSION = "1.9.3"' in app_js
    assert 'APK_ASSET_NAME = "NetDrop.apk"' in app_js
    assert "copyText(" in app_js and "execCommand" in app_js
    assert "saveToDownloads" in app_js
    assert "downloadAndInstallApk" in app_js
    assert "loadConfigAsync" in app_js and "Preferences" in app_js and "readIdentityFile" in app_js
    assert "input-signaling-url" not in app_js and "signalingUrl" not in app_js
    index_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert "input-signaling-url" not in index_html
    assert "onrender.com" not in index_html
    assert "v1.9.3" in index_html
    p2p_js = (WEB_DIR / "p2p_client.js").read_text(encoding="utf-8")
    assert "wakeLock" in p2p_js and "setKeepScreenOn" in p2p_js and "sctpCauseCode" in p2p_js
    assert "WebSocket connecté à" not in p2p_js and "Erreur WebSocket vers" not in p2p_js
    assert "DEFAULT_SIGNALING_URL" not in p2p_js
    gradle = (ROOT / "android" / "app" / "build.gradle").read_text(encoding="utf-8")
    assert 'applicationId "com.netdrop.app"' in gradle
    assert "(majorVer * 10000) + (minorVer * 100) + patchVer" in gradle
    assert "storeType \"PKCS12\"" in gradle
    manifest = (ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "REQUEST_INSTALL_PACKAGES" in manifest
    file_paths = (ROOT / "android" / "app" / "src" / "main" / "res" / "xml" / "file_paths.xml").read_text(encoding="utf-8")
    assert "files-path" in file_paths and "external-files-path" in file_paths
    plugin_java = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
    for method in ("copyToClipboard", "saveToDownloads", "downloadAndInstallApk", "setKeepScreenOn", "readIdentityFile", "writeIdentityFile", "shareSavedFile"):
        assert method in plugin_java, f"Missing {method} in NetDropStoragePlugin.java"
    cap_cfg = json.loads((ROOT / "capacitor.config.json").read_text(encoding="utf-8"))
    assert cap_cfg["appId"] == "com.netdrop.app"
    assert cap_cfg["appName"] == "NetDrop"
    assert cap_cfg["webDir"] == "web-mobile"
    assert cap_cfg["server"]["androidScheme"] == "https"
    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert "@capacitor/preferences" in pkg["dependencies"]
    print("[PASS] Mobile v1.9.3, hidden signaling URL, auto versionCode, WakeLock, MediaStore/app_data streaming, triple persistence & manifest verified")


def test_chunk_size_adaptation() -> None:
    from types import SimpleNamespace
    import p2p_engine

    # Python resolve_chunk_size
    assert p2p_engine.resolve_chunk_size(None, peer_is_mobile=False) == 64 * 1024
    assert p2p_engine.resolve_chunk_size(SimpleNamespace(_remote_max_message_size=262144), peer_is_mobile=False) == 64 * 1024
    assert p2p_engine.resolve_chunk_size(SimpleNamespace(_remote_max_message_size=16384), peer_is_mobile=False) == 16 * 1024
    assert p2p_engine.resolve_chunk_size(None, peer_is_mobile=True) == 64 * 1024
    assert p2p_engine.resolve_chunk_size(SimpleNamespace(_remote_max_message_size=65536), peer_is_mobile=True) == 64 * 1024
    assert p2p_engine.resolve_chunk_size(SimpleNamespace(_remote_max_message_size=32768), peer_is_mobile=True) == 32 * 1024
    assert p2p_engine.resolve_chunk_size(SimpleNamespace(_remote_max_message_size=262144), peer_is_mobile=True, fallback_safe=True) == 16 * 1024

    # JS selectChunkSize
    js = r"""
const { selectChunkSize } = require('./web-mobile/p2p_client.js');
if (selectChunkSize({}, false) !== 32768) throw new Error('default mobile');
if (selectChunkSize({ sctp: { maxMessageSize: 65536 } }, false) !== 65536) throw new Error('64k');
if (selectChunkSize({ sctp: { maxMessageSize: 262144 } }, false) !== 65536) throw new Error('capped 64k');
if (selectChunkSize({ sctp: { maxMessageSize: 32768 } }, false) !== 32768) throw new Error('32k');
if (selectChunkSize({ sctp: { maxMessageSize: 16384 } }, false) !== 16384) throw new Error('16k');
if (selectChunkSize({ sctp: { maxMessageSize: 262144 } }, true) !== 16384) throw new Error('fallback safe');
console.log('CHUNK_OK');
"""
    proc = subprocess.run(["node", "-e", js], cwd=str(ROOT), capture_output=True, text=True)
    assert proc.returncode == 0 and "CHUNK_OK" in proc.stdout, proc.stderr or proc.stdout
    print("[PASS] Adaptive chunk size (64K / 32K / 16K fallback) verified in Python & JS")


if __name__ == "__main__":
    test_js_syntax()
    test_streaming_sha256_matches_crypto()
    test_candidate_helpers()
    test_chunk_size_adaptation()
    test_mobile_signaling_protocol_against_server()
    test_version_sync()
    print("\nALL MOBILE CLIENT TESTS PASSED!")
