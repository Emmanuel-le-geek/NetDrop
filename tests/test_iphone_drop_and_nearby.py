"""Tests automatisés — Transfert iPhone / Proximité (QR WebRTC local & radar même Wi-Fi)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_qrcode_gen_local_svg() -> None:
    script = r"""
const assert = require("assert");
const qr = require("./web-mobile/qrcode_gen.js");
for (const url of [
  "https://netdrop-signaling.onrender.com/drop/Ab12Cd34Ef",
  "http://192.168.43.1:8787/?token=A1B2C3D4"
]) {
  const mat = qr.encodeMatrix(url);
  assert.ok(mat && mat.size >= 21 && mat.size <= 57, "Taille QR invalide: " + mat.size);
  const svg = qr.toSvg(url, 210);
  assert.ok(svg.startsWith('<svg xmlns="http://www.w3.org/2000/svg"'), "SVG invalide");
  assert.ok(svg.includes('fill="#0B0F17"') && svg.includes('fill="#FFFFFF"'), "Contraste QR invalide");
}
console.log("[OK] qrcode_gen.js génère des QR Codes SVG locaux valides (HTTPS /drop et HTTP offline)");
"""
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"Échec qrcode_gen.js: {proc.stderr or proc.stdout}"
    print(proc.stdout.strip())


def test_js_syntax_and_drop_events() -> None:
    for rel in ("web-mobile/qrcode_gen.js", "web-mobile/p2p_client.js", "web-mobile/app.js"):
        r = subprocess.run(["node", "--check", str(ROOT / rel)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"Syntaxe JS invalide dans {rel}: {r.stderr}"

    script = r"""
const assert = require("assert");
const { NetDropP2PClient } = require("./web-mobile/p2p_client.js");
const emitted = [];
const sent = [];
const c = new NetDropP2PClient({ deviceId: "ND-TEST-0001", deviceName: "Test", onEvent: (e) => emitted.push(e) });
c._sendSignaling = (m) => { sent.push(m); return true; };
assert.strictEqual(c.createDropSession(), true);
assert.strictEqual(sent[0].type, "create_drop_session");
c._handleSignalingMessage({ type: "drop_session_created", session_id: "XYZ123", url: "https://netdrop-signaling.onrender.com/drop/XYZ123", expires_in: 600 });
c._handleSignalingMessage({ type: "drop_peer_joined", session_id: "XYZ123", peer_id: "ND-WEB-IOS9", name: "iPhone (Safari)", device_type: "mobile" });
assert.strictEqual(emitted[0].type, "drop_session_created");
assert.strictEqual(emitted[1].type, "drop_peer_joined");
assert.strictEqual(c._peerNames.get("ND-WEB-IOS9"), "iPhone (Safari)");
console.log("[OK] p2p_client.js gère create_drop_session / drop_session_created / drop_peer_joined");
"""
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"Échec p2p_client drop events: {proc.stderr or proc.stdout}"
    print(proc.stdout.strip())


def test_ui_structure_4_tabs_and_no_ai() -> None:
    html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    assert html.count('class="tab-btn') == 4, "La barre basse Android doit rester strictement à 4 onglets !"
    assert 'id="btn-open-iphone-drop"' in html
    assert "iPhone / Sans appli (QR)" in html
    assert 'id="send-nearby-box"' in html
    assert "À proximité (même Wi-Fi)" in html
    assert 'id="iphone-drop-modal"' in html
    assert "Avec Internet (Rapide)" in html
    assert "Hors-ligne (Zéro data)" in html
    assert 'src="qrcode_gen.js"' in html
    assert " IA " not in html and "intelligence artificielle" not in html.lower()

    app_py = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "self.send_nearby_frame" in app_py
    assert "def _send_to_nearby_peer" in app_py
    assert "À proximité (même Wi-Fi)" in app_py
    print("[OK] UI Android (4 onglets stricts, QR + Proximité) et PC (À proximité) conformes")


if __name__ == "__main__":
    test_qrcode_gen_local_svg()
    test_js_syntax_and_drop_events()
    test_ui_structure_4_tabs_and_no_ai()
    print("\nALL IPHONE DROP & NEARBY TESTS PASSED!")
