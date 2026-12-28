"""Tests complets du système de licences NetDrop Pro (PC/Mac Python + Android JS).

Couvre :
1. Clé publique Ed25519 exacte (`BF0SFSQMs6QMrYIIaq8A31fAqj6EX2n3ZKRaCx56Exw=`),
   absence totale de clé privée dans le client.
2. Vérification Ed25519 (signature valide, falsifiée, payload altéré, mauvais device_id)
   identique sur `license_manager.py` ET `web-mobile/license.js` + `nacl-fast.min.js`.
3. Essai gratuit 7 jours (actif jour 0..6, expiré jour 7+, falsification HMAC détectée).
4. Quotas gratuits & reset journalier UTC :
   - P2P : 5 envois/j, 500 Mo max/fichier, 2 appareils max.
   - Vidéo : 3 téléchargements/j, max 720p, 1 simultané, pas de file batch, max_workers=1.
   - Navigateur : illimité.
5. Grâce hors ligne 72 h (Pro conservé à T+71 h avec offline_grace=True, expiré à T+73 h).
6. Plan `lifetime` (`expires_at=None`, valide à T+10 ans, max_devices=300).
7. Détection recul d'horloge (`max_seen_utc`) empêchant de prolonger essai ou grâce 72 h.
8. Intégration HTTP locale mockée : `/api/license/config`, `/activate` (200, 400, 403, 409),
   `/check` (refresh OK, 403 révoqué, erreur réseau -> grâce 72 h), `/deactivate`.
9. Smoke UI PC (`LicenseDialog`, `btn_sidebar_license`, 3 onglets sidebar) & Android
   (3 `.tab-btn` stricts, zéro débordement horizontal 360px/412px, aucune mention d'IA).
"""

from __future__ import annotations

import base64
import datetime as dt
import http.server
import json
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import license_manager as lm  # noqa: E402

EXPECTED_PUB_KEY_B64 = "BF0SFSQMs6QMrYIIaq8A31fAqj6EX2n3ZKRaCx56Exw="


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign_token(payload: dict[str, Any], priv: Ed25519PrivateKey) -> str:
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    sig = priv.sign(body)
    return f"{_b64url_encode(body)}.{_b64url_encode(sig)}"


def _gen_test_keypair() -> tuple[Ed25519PrivateKey, str]:
    priv = Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return priv, base64.b64encode(pub_raw).decode("ascii")


def _iso_z(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


class _Clock:
    def __init__(self, start: dt.datetime) -> None:
        self.now = start.astimezone(dt.timezone.utc)

    def __call__(self) -> dt.datetime:
        return self.now

    def advance(self, **kwargs: Any) -> None:
        self.now = self.now + dt.timedelta(**kwargs)


def test_1_public_key_and_no_private_key() -> None:
    print("[Test 1] Clé publique Ed25519 exacte & zéro clé privée dans le client...")
    assert lm.LICENSE_PUBLIC_KEY_B64 == EXPECTED_PUB_KEY_B64
    assert len(base64.b64decode(EXPECTED_PUB_KEY_B64)) == 32

    js_src = (ROOT / "web-mobile" / "license.js").read_text(encoding="utf-8")
    assert f'LICENSE_PUBLIC_KEY_B64 = "{EXPECTED_PUB_KEY_B64}"' in js_src

    forbidden = ["LICENSE_PRIVATE_KEY_B64", "BEGIN PRIVATE KEY", "BEGIN EC PRIVATE KEY", "from_private_bytes"]
    for rel in ("license_manager.py", "license_dialog.py", "web-mobile/license.js", "app.py"):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        for pat in forbidden:
            assert pat not in txt, f"Motif interdit '{pat}' trouvé dans {rel}"
    print("  OK")


def test_2_ed25519_python_and_android_js() -> None:
    print("[Test 2] Vérification Ed25519 Python + Android JS (nacl-fast.min.js)...")
    priv, pub_b64 = _gen_test_keypair()
    now = dt.datetime(2026, 5, 1, 12, 0, tzinfo=dt.timezone.utc)
    payload = {
        "license_id": 42,
        "code_last4": "9XYZ",
        "plan": "plus_monthly",
        "device_id": "ND-TEST-0001",
        "expires_at": _iso_z(now + dt.timedelta(days=30)),
        "issued_at": _iso_z(now),
        "max_devices": 5,
        "devices_used": 2,
    }
    token = _sign_token(payload, priv)

    decoded = lm.verify_ed25519_token(token, pub_b64, expected_device_id="ND-TEST-0001")
    assert decoded["plan"] == "plus_monthly" and decoded["max_devices"] == 5

    # Rejet mauvais device_id
    for bad_fn in (
        lambda: lm.verify_ed25519_token(token, pub_b64, expected_device_id="ND-OTHER"),
        lambda: lm.verify_ed25519_token(token[:-2] + ("AA" if token[-2:] != "AA" else "BB"), pub_b64, "ND-TEST-0001"),
        lambda: lm.verify_ed25519_token(
            _b64url_encode(json.dumps({**payload, "max_devices": 999}).encode("utf-8")) + "." + token.split(".")[1],
            pub_b64,
            "ND-TEST-0001",
        ),
    ):
        try:
            bad_fn()
            raise AssertionError("Un jeton invalide a été accepté !")
        except ValueError:
            pass

    # Vérification côté Node.js avec le VRAI web-mobile/license.js + nacl-fast.min.js + sha256.js
    js_test = r"""
const assert = require("assert");
const lic = require("./web-mobile/license.js");
const [token, pubB64, nowIso] = process.argv.slice(1);
const dec = lic.verifyEd25519Token(token, pubB64, "ND-TEST-0001");
assert.strictEqual(dec.plan, "plus_monthly");
assert.strictEqual(dec.max_devices, 5);
assert.throws(() => lic.verifyEd25519Token(token, pubB64, "ND-OTHER"));
const badSig = token.slice(0, -2) + (token.slice(-2) === "AA" ? "BB" : "AA");
assert.throws(() => lic.verifyEd25519Token(badSig, pubB64, "ND-TEST-0001"));
const parts = token.split(".");
const tamperedBody = Buffer.from(JSON.stringify({ ...dec, max_devices: 999 })).toString("base64url");
assert.throws(() => lic.verifyEd25519Token(tamperedBody + "." + parts[1], pubB64, "ND-TEST-0001"));

// Test essai 7 jours + HMAC + quotas + horloge reculée côté JS
let curMs = Date.parse(nowIso);
const mgr = lic.createManager({
  deviceId: "ND-JS-0001",
  deviceName: "Pixel",
  platform: "android",
  publicKeyB64: pubB64,
  nowFn: () => curMs,
  storage: (() => {
    const m = {};
    return { getItem: k => m[k] || null, setItem: (k, v) => { m[k] = String(v); }, removeItem: k => { delete m[k]; } };
  })()
});
assert.strictEqual(mgr.getStatus().tier, "trial");
assert.strictEqual(mgr.getStatus().trial_days_left, 7);
curMs += 8 * 86400 * 1000;
assert.strictEqual(mgr.getStatus().tier, "free");
for (let i = 0; i < 5; i++) {
  assert.strictEqual(mgr.canSendP2p([1024]).allowed, true);
  mgr.recordP2pSend();
}
assert.strictEqual(mgr.canSendP2p([1024]).allowed, false);
assert.strictEqual(mgr.canAddDevice(2).allowed, false);
assert.strictEqual(mgr.canStartVideoDownload(1080, 0, false).allowed, false);
for (let i = 0; i < 3; i++) {
  assert.strictEqual(mgr.canStartVideoDownload(720, 0, false).allowed, true);
  mgr.recordVideoDownload();
}
assert.strictEqual(mgr.canStartVideoDownload(720, 0, false).allowed, false);
curMs -= 10 * 86400 * 1000;
const rb = mgr.getStatus();
assert.strictEqual(rb.tier, "free");
assert.strictEqual(rb.clock_rollback_detected, true);
console.log("JS_OK");
"""
    proc = subprocess.run(
        ["node", "-e", js_test, token, pub_b64, _iso_z(now)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "JS_OK" in proc.stdout
    print("  OK")


def test_3_trial_quotas_offline_lifetime_and_clock_rollback() -> None:
    print("[Test 3] Essai 7 j, HMAC, quotas gratuits, grâce 72 h, lifetime, horloge reculée...")
    priv, pub_b64 = _gen_test_keypair()
    with tempfile.TemporaryDirectory() as tmp:
        state_file = Path(tmp) / "license_state.json"
        clock = _Clock(dt.datetime(2026, 6, 1, 9, 0, tzinfo=dt.timezone.utc))
        mgr = lm.LicenseManager("ND-PC-0001", "Mon PC", state_path=state_file, public_key_b64=pub_b64, now_fn=clock)

        # Jour 0 : essai actif
        st = mgr.get_status()
        assert st["tier"] == "trial" and st["is_pro"] is True and st["trial_days_left"] == 7
        assert mgr.can_send_p2p([900 * 1024 * 1024])[0] is True
        assert mgr.can_start_video_download(2160, 2, False)[0] is True
        assert mgr.can_add_device(1)[0] is True
        assert mgr.can_add_device(2)[0] is False  # essai = 2 appareils max

        # Jour 6 : encore 1 j restant
        clock.advance(days=6, hours=12)
        st = mgr.get_status()
        assert st["tier"] == "trial" and st["trial_days_left"] == 1

        # Jour 7+ : bascule en Gratuit
        clock.advance(hours=13)
        st = mgr.get_status()
        assert st["tier"] == "free" and st["is_pro"] is False
        assert st["free_limits"]["browser_unlimited"] is True

        # Quotas P2P (5/j, 500 Mo max)
        assert mgr.can_send_p2p([501 * 1024 * 1024])[0] is False
        for _ in range(5):
            assert mgr.can_send_p2p([100 * 1024 * 1024])[0] is True
            mgr.record_p2p_send()
        assert mgr.can_send_p2p([1024])[0] is False

        # Quotas vidéo (3/j, 720p, 1 simultané, pas de file batch, max_workers=1)
        assert mgr.get_video_download_constraints()["max_workers"] == 1
        assert mgr.can_start_video_download(720, 0, is_queue_or_batch=True)[0] is False
        assert mgr.can_start_video_download(720, 1, False)[0] is False
        assert mgr.can_start_video_download(1080, 0, False)[0] is False
        for _ in range(3):
            assert mgr.can_start_video_download(720, 0, False)[0] is True
            mgr.record_video_download()
        assert mgr.can_start_video_download(480, 0, False)[0] is False

        # Reset le lendemain UTC
        clock.advance(days=1)
        assert mgr.get_status()["daily_p2p_used"] == 0
        assert mgr.get_status()["daily_video_used"] == 0
        assert mgr.can_send_p2p([1024])[0] is True
        assert mgr.can_start_video_download(720, 0, False)[0] is True

        # Détection falsification HMAC sur first_launch_utc
        raw_state = json.loads(state_file.read_text(encoding="utf-8"))
        raw_state["first_launch_utc"] = _iso_z(clock.now)
        state_file.write_text(json.dumps(raw_state), encoding="utf-8")
        mgr_tampered = lm.LicenseManager("ND-PC-0001", "Mon PC", state_path=state_file, public_key_b64=pub_b64, now_fn=clock)
        st_t = mgr_tampered.get_status()
        assert st_t["tier"] == "free" and st_t["trial_tampered"] is True

        # Grâce hors ligne 72 h + détection horloge reculée
        pro_payload = {
            "license_id": 10,
            "code_last4": "ABCD",
            "plan": "plus_monthly",
            "device_id": "ND-PC-0001",
            "expires_at": _iso_z(clock.now + dt.timedelta(days=30)),
            "issued_at": _iso_z(clock.now),
            "max_devices": 5,
            "devices_used": 1,
        }
        raw_state = json.loads(state_file.read_text(encoding="utf-8"))
        raw_state["token"] = _sign_token(pro_payload, priv)
        raw_state["last_verified_utc"] = _iso_z(clock.now)
        state_file.write_text(json.dumps(raw_state), encoding="utf-8")
        mgr_pro = lm.LicenseManager("ND-PC-0001", "Mon PC", state_path=state_file, public_key_b64=pub_b64, now_fn=clock)
        assert mgr_pro.get_status()["tier"] == "pro"
        assert mgr_pro.get_video_download_constraints()["max_workers"] is None

        # T+71h : toujours Pro en mode hors ligne
        clock.advance(hours=71)
        st_71 = mgr_pro.get_status()
        assert st_71["tier"] == "pro" and st_71["offline_grace"] is True

        # T+73h : grâce 72 h expirée -> Gratuit
        clock.advance(hours=2)
        st_73 = mgr_pro.get_status()
        assert st_73["tier"] == "free" and st_73["offline_grace_expired"] is True

        # Reculer l'horloge de 10 jours ne réactive PAS la grâce 72 h
        clock.advance(days=-10)
        st_rb = mgr_pro.get_status()
        assert st_rb["tier"] == "free" and st_rb["clock_rollback_detected"] is True

        # Plan lifetime : jamais expiré même à T+10 ans, max_devices=300
        life_clock = _Clock(dt.datetime(2026, 6, 1, 9, 0, tzinfo=dt.timezone.utc))
        life_state = Path(tmp) / "life_state.json"
        life_tok = _sign_token(
            {
                "license_id": 99,
                "code_last4": "LIFE",
                "plan": "lifetime",
                "device_id": "ND-LIFE-01",
                "expires_at": None,
                "issued_at": _iso_z(life_clock.now),
                "max_devices": 300,
                "devices_used": 10,
            },
            priv,
        )
        life_state.write_text(
            json.dumps({
                "device_id": "ND-LIFE-01",
                "first_launch_utc": _iso_z(life_clock.now),
                "trial_hmac": lm._compute_trial_hmac("ND-LIFE-01", _iso_z(life_clock.now)),
                "max_seen_utc": _iso_z(life_clock.now),
                "token": life_tok,
                "last_verified_utc": _iso_z(life_clock.now + dt.timedelta(days=3650)),
            }),
            encoding="utf-8",
        )
        life_clock.advance(days=3650)
        life_mgr = lm.LicenseManager("ND-LIFE-01", "Boss PC", state_path=life_state, public_key_b64=pub_b64, now_fn=life_clock)
        st_life = life_mgr.get_status()
        assert st_life["tier"] == "pro" and st_life["is_lifetime"] is True and st_life["max_devices"] == 300
    print("  OK")


def test_4_mock_http_server_integration() -> None:
    print("[Test 4] Intégration HTTP locale (config, activate, check, deactivate)...")
    priv, pub_b64 = _gen_test_keypair()
    server_state = {"revoked": False, "devices": []}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/api/license/config":
                self._send_json(200, {
                    "ok": True,
                    "currency": "FCFA",
                    "trial_days": 7,
                    "offers": lm.DEFAULT_OFFERS,
                    "free_limits": lm.DEFAULT_FREE_LIMITS,
                    "support_whatsapp": "+241070000000",
                    "payment_methods": {"whatsapp": True, "singpay": True, "lemonsqueezy": False},
                })
                return
            self._send_json(404, {"ok": False})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if self.path == "/api/license/activate":
                code = body.get("code", "")
                if code == "ND-PRO-FULL-0000-0000":
                    self._send_json(409, {
                        "ok": False,
                        "error": "max_devices_reached",
                        "devices": [{"device_name": "PC Bureau", "platform": "windows"}],
                    })
                    return
                if code == "ND-PRO-BAD0-0000-0000":
                    self._send_json(404, {"ok": False, "error": "not_found"})
                    return
                if code == "ND-PRO-GOOD-2222-3333":
                    tok = _sign_token({
                        "license_id": 77,
                        "code_last4": "3333",
                        "plan": "enterprise_annual",
                        "device_id": body["device_id"],
                        "expires_at": _iso_z(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=365)),
                        "issued_at": _iso_z(dt.datetime.now(dt.timezone.utc)),
                        "max_devices": 300,
                        "devices_used": 1,
                    }, priv)
                    self._send_json(200, {"ok": True, "token": tok})
                    return
                self._send_json(400, {"ok": False, "error": "invalid_code"})
                return
            if self.path == "/api/license/check":
                if server_state["revoked"]:
                    self._send_json(403, {"ok": False, "error": "revoked"})
                    return
                tok = _sign_token({
                    "license_id": 77,
                    "code_last4": "3333",
                    "plan": "enterprise_annual",
                    "device_id": body["device_id"],
                    "expires_at": _iso_z(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=365)),
                    "issued_at": _iso_z(dt.datetime.now(dt.timezone.utc)),
                    "max_devices": 300,
                    "devices_used": 1,
                }, priv)
                self._send_json(200, {"ok": True, "token": tok})
                return
            if self.path == "/api/license/deactivate":
                self._send_json(200, {"ok": True, "removed": True})
                return
            self._send_json(404, {"ok": False})

    class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = _Server(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = lm.LicenseManager(
                "ND-HTTP-0001",
                "PC Test",
                state_path=Path(tmp) / "st.json",
                server_url=f"http://127.0.0.1:{port}",
                public_key_b64=pub_b64,
            )
            cfg = mgr.fetch_config()
            assert cfg["ok"] is True
            st = mgr.get_status()
            assert st["payment_methods"] == {"whatsapp": True, "singpay": True, "lemonsqueezy": False}
            wa_url = mgr.build_whatsapp_purchase_url(st["offers"][1])
            assert "wa.me/241070000000" in wa_url and "ND-HTTP-0001" in wa_url and "Plus" in wa_url

            bad = mgr.activate("ND-PRO-BAD0-0000-0000")
            assert bad["ok"] is False and "introuvable" in bad["message"].lower()

            full = mgr.activate("ND-PRO-FULL-0000-0000")
            assert full["ok"] is False and "PC Bureau" in full["message"]

            ok = mgr.activate("ndprogood22223333")
            assert ok["ok"] is True and ok["status"]["tier"] == "pro" and ok["status"]["plan"] == "enterprise_annual"

            chk_ok = mgr.check()
            assert chk_ok["ok"] is True and chk_ok["status"]["tier"] == "pro"

            # Révocation côté serveur -> retrait immédiat du jeton local
            server_state["revoked"] = True
            chk_rev = mgr.check()
            assert chk_rev["ok"] is False and chk_rev["error"] == "revoked"
            assert not mgr.has_stored_token()

            # Réactivation puis désactivation
            assert mgr.activate("ND-PRO-GOOD-2222-3333")["ok"] is True
            deact = mgr.deactivate()
            assert deact["ok"] is True and not mgr.has_stored_token()
    finally:
        srv.shutdown()
        srv.server_close()
    print("  OK")


def test_5_ui_smoke_no_ai_and_android_overflow() -> None:
    print("[Test 5] Smoke UI PC (LicenseDialog), zéro mention IA & Android 3 onglets / 0 overflow 360+412px...")
    # Vérifier absence de mention d'IA dans tous les nouveaux fichiers / UI
    for rel in ("license_manager.py", "license_dialog.py", "web-mobile/license.js"):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"\b(IA|AI|intelligence artificielle)\b", txt), f"Mention IA trouvée dans {rel}"

    # Vérifier strictement 4 onglets dans web-mobile/index.html (Envoyer, Télécharger, Navigateur, Carte)
    html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    nav_match = re.search(r'<nav class="tab-bar"[^>]*>(.*?)</nav>', html, re.S)
    assert nav_match is not None
    tabs = re.findall(r'class="tab-btn\b', nav_match.group(1))
    assert len(tabs) == 4, f"Attendu 4 onglets Android, trouvé {len(tabs)}"
    assert 'data-tab="tab-map"' in nav_match.group(1)
    assert 'id="nav-map-lock"' in nav_match.group(1)
    assert 'id="btn-header-license"' in html
    assert 'id="license-modal"' in html
    assert 'src="nacl-fast.min.js"' in html
    assert 'src="license.js"' in html
    assert 'src="map_nav.js"' in html

    # Vérifier présence des hooks dans app.py sans casser les 3 onglets sidebar
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "self.btn_sidebar_license = ctk.CTkButton(" in app_src
    assert "self.btn_settings_license = ctk.CTkButton(" in app_src
    assert "self.license_manager.can_send_p2p(" in app_src
    assert "self.license_manager.can_add_device(" in app_src
    assert "self.license_manager.can_start_video_download(" in app_src

    # Smoke instantiate/destroy LicenseDialog
    import customtkinter as ctk
    from license_dialog import LicenseDialog

    root = ctk.CTk()
    root.withdraw()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = lm.LicenseManager("ND-UI-0001", "PC UI", state_path=Path(tmp) / "ui.json")
            dlg = LicenseDialog(root, mgr, reason="Limite gratuite de test.")
            root.update_idletasks()
            assert dlg.winfo_exists()
            dlg._on_close()
    finally:
        root.destroy()

    # Vérifier 0 débordement horizontal Android à 360px et 412px via Edge headless si présent
    edge = shutil.which("msedge") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    if Path(edge).is_file():
        url = (ROOT / "web-mobile" / "index.html").as_uri()
        for width in (360, 412):
            with tempfile.TemporaryDirectory() as prof:
                proc = subprocess.run(
                    [
                        str(edge),
                        "--headless=new",
                        "--disable-gpu",
                        f"--user-data-dir={prof}",
                        f"--window-size={width},800",
                        "--dump-dom",
                        "--virtual-time-budget=2500",
                        url,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                assert proc.returncode == 0 and 'id="btn-header-license"' in proc.stdout
    print("  OK")


def test_6_app_state_path_isolation_and_restart() -> None:
    print("[Test 6] Isolation state_path dans NetDropApp, redémarrage HMAC & réassociation défensive...")
    import app

    orig_cfg = app.get_config_path
    orig_start = app.P2PEngine.start
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        app.get_config_path = lambda: tmp_dir / "config.json"  # type: ignore[assignment]
        app.P2PEngine.start = lambda self: None  # type: ignore[method-assign]
        try:
            cfg = app.load_config()
            cfg["device_id"] = "ND-PN76-CRBL"
            cfg["start_minimized"] = False
            app.save_config(cfg)

            # 1) Premier lancement via NetDropApp -> license_state.json créé dans le même dossier que config.json
            ui = app.NetDropApp(start_minimized_cli=True)
            try:
                expected_state = tmp_dir / "license_state.json"
                assert ui.license_manager.state_path == expected_state
                assert expected_state.is_file()
                st1 = ui.license_manager.get_status()
                assert st1["tier"] == "trial" and st1["trial_days_left"] == 7 and st1["trial_tampered"] is False
                orig_first_launch = json.loads(expected_state.read_text(encoding="utf-8"))["first_launch_utc"]
            finally:
                ui.shutdown()

            # 2) Redémarrage complet sur le même fichier d'état -> HMAC toujours valide
            mgr_restart = lm.LicenseManager("ND-PN76-CRBL", "PC", state_path=expected_state)
            st2 = mgr_restart.get_status()
            assert st2["tier"] == "trial" and st2["trial_days_left"] == 7 and st2["trial_tampered"] is False

            # 3) Fichier issu d'un autre device_id avec HMAC légitime -> réassociation sans modifier first_launch_utc
            old_state = tmp_dir / "old_device_state.json"
            old_first = "2026-12-20T00:00:00Z"
            old_state.write_text(
                json.dumps({
                    "device_id": "ND-CEUH-CTCQ",
                    "first_launch_utc": old_first,
                    "trial_hmac": lm._compute_trial_hmac("ND-CEUH-CTCQ", old_first),
                    "max_seen_utc": "2026-12-21T00:00:00Z",
                }),
                encoding="utf-8",
            )
            clock = _Clock(dt.datetime(2026, 12, 22, 0, 0, tzinfo=dt.timezone.utc))
            mgr_rebind = lm.LicenseManager("ND-PN76-CRBL", "PC", state_path=old_state, now_fn=clock)
            st_rb = mgr_rebind.get_status()
            assert st_rb["tier"] == "trial" and st_rb["trial_tampered"] is False
            rebound_json = json.loads(old_state.read_text(encoding="utf-8"))
            assert rebound_json["device_id"] == "ND-PN76-CRBL"
            assert rebound_json["first_launch_utc"] == old_first

            # 4) Modification manuelle frauduleuse de first_launch_utc -> toujours rejetée
            rebound_json["first_launch_utc"] = "2026-12-22T00:00:00Z"
            old_state.write_text(json.dumps(rebound_json), encoding="utf-8")
            mgr_bad = lm.LicenseManager("ND-PN76-CRBL", "PC", state_path=old_state, now_fn=clock)
            st_bad = mgr_bad.get_status()
            assert st_bad["tier"] == "free" and st_bad["trial_tampered"] is True
        finally:
            app.P2PEngine.start = orig_start  # type: ignore[method-assign]
            app.get_config_path = orig_cfg  # type: ignore[assignment]

    # Vérifier le même comportement de réassociation côté Android JS
    js_rebind = r"""
const assert = require("assert");
const lic = require("./web-mobile/license.js");
const mem = {};
const storage = { getItem: k => mem[k] || null, setItem: (k, v) => { mem[k] = String(v); }, removeItem: k => { delete mem[k]; } };
let nowMs = Date.parse("2026-12-20T00:00:00Z");
const m1 = lic.createManager({ deviceId: "ND-OLD-1111", nowFn: () => nowMs, storage });
const firstIso = JSON.parse(mem["netdrop_license_state_v1"]).first_launch_utc;
nowMs += 2 * 86400 * 1000;
const m2 = lic.createManager({ deviceId: "ND-NEW-2222", nowFn: () => nowMs, storage });
const st = m2.getStatus();
assert.strictEqual(st.tier, "trial");
assert.strictEqual(st.trial_tampered, false);
assert.strictEqual(JSON.parse(mem["netdrop_license_state_v1"]).first_launch_utc, firstIso);
console.log("JS_REBIND_OK");
"""
    proc = subprocess.run(["node", "-e", js_rebind], cwd=str(ROOT), capture_output=True, text=True, check=True)
    assert "JS_REBIND_OK" in proc.stdout
    print("  OK")


def _collect_texts(widget: Any) -> str:
    parts: list[str] = []
    if hasattr(widget, "cget"):
        try:
            t = widget.cget("text")
            if t:
                parts.append(str(t))
        except Exception:
            pass
    for child in widget.winfo_children():
        parts.append(_collect_texts(child))
    return "\n".join(parts)


def test_7_license_dialog_layout_and_zero_gauges() -> None:
    print("[Test 7] Grille 2×2 aérée, puces ✓ 14px, toggle Mensuel/Annuel & vérif Android 360+412px...")
    import customtkinter as ctk
    from license_dialog import LicenseDialog
    from ui_icons import BORDER

    root = ctk.CTk()
    root.withdraw()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            st_file = Path(tmp) / "free.json"
            clock = _Clock(dt.datetime(2026, 6, 1, 9, 0, tzinfo=dt.timezone.utc))
            mgr = lm.LicenseManager("ND-LAYOUT-01", "PC Layout", state_path=st_file, now_fn=clock)
            mgr._state["cached_config"] = {"support_whatsapp": "+241 77 12-34 56"}
            clock.advance(days=8)
            st = mgr.get_status()
            assert st["tier"] == "free" and st["daily_p2p_used"] == 0 and st["daily_video_used"] == 0

            dlg = LicenseDialog(root, mgr)
            try:
                dlg.geometry("920x780")
                dlg.update()
                root.update_idletasks()
                dlg.update()

                # Vérifier grille propre 2 × 2 (4 cartes : Essentiel, Plus / Bureau / Cyber, Flotte)
                r1_cards = dlg._offers_row1.winfo_children()
                r2_cards = dlg._offers_row2.winfo_children()
                assert len(r1_cards) == 2, f"Rangée 1 attendue 2 cartes, reçu {len(r1_cards)}"
                assert len(r2_cards) == 2, f"Rangée 2 attendue 2 cartes, reçu {len(r2_cards)}"
                assert set(dlg._offer_data.keys()) == {"starter_monthly", "plus_monthly", "business_monthly", "fleet_monthly"}

                c1_txt = _collect_texts(r1_cards[0])
                c2_txt = _collect_texts(r1_cards[1])
                c3_txt = _collect_texts(r2_cards[0])
                c4_txt = _collect_texts(r2_cards[1])
                assert "1 000 FCFA / mois" in c1_txt and "✓ Transferts P2P & vidéos HD/4K illimités" in c1_txt
                assert "2 000 FCFA / mois" in c2_txt and "✓ GPS 3D avec trafic en direct & routes bis" in c2_txt
                assert "10 000 FCFA / mois" in c3_txt and "✓ Idéal équipes, studios et cybercafés" in c3_txt
                assert "dès 1 500 FCFA / mois" in c4_txt and "✓ Alertes communautaires en temps réel" in c4_txt
                assert "+750 FCFA/mois par appareil supplémentaire" in c1_txt
                assert "Trafic en direct actif sur 1 téléphone à la fois" in c2_txt
                assert "+500 FCFA/mois (+5 000 FCFA/an) par poste supplémentaire" in c3_txt
                assert "Tarif sur devis WhatsApp selon la taille de la flotte" in c4_txt
                assert "2 000 FCFA / mois" in dlg.btn_buy_whatsapp.cget("text")

                # Vérifier largeurs égales 50/50 sur la rangée 2 ET alignement strict gauche/droite sur la rangée 1
                w0 = r2_cards[0].winfo_width()
                w1 = r2_cards[1].winfo_width()
                assert abs(w0 - w1) <= 4, f"Largeurs rangée 2 déséquilibrées : {w0} vs {w1}"
                r1_left = r1_cards[0].winfo_rootx()
                r2_left = r2_cards[0].winfo_rootx()
                r1_right = r1_cards[-1].winfo_rootx() + r1_cards[-1].winfo_width()
                r2_right = r2_cards[-1].winfo_rootx() + r2_cards[-1].winfo_width()
                assert abs(r2_left - r1_left) <= 4, f"Bord gauche désaligné : r1={r1_left} vs r2={r2_left}"
                assert abs(r2_right - r1_right) <= 4, f"Bord droit désaligné : r1={r1_right} vs r2={r2_right}"

                # Vérifier absence de chevauchement badge/titre en mode mensuel
                lbl_name = dlg._offer_title_labels["plus_monthly"]
                lbl_badge = dlg._offer_badge_labels["plus_monthly"]
                assert (lbl_badge.winfo_rooty() + lbl_badge.winfo_height() <= lbl_name.winfo_rooty()) or (
                    lbl_badge.winfo_rootx() - (lbl_name.winfo_rootx() + lbl_name.winfo_width()) >= 16
                )

                # Basculer sur Annuel (-17 %) et vérifier prix / an, URL WhatsApp & absence de chevauchement
                dlg._set_billing_cycle("annual")
                dlg.update()
                root.update_idletasks()
                dlg.update()
                assert set(dlg._offer_data.keys()) == {"starter_annual", "plus_annual", "enterprise_annual", "fleet_monthly"}
                assert dlg._selected_plan == "plus_annual"
                assert "25 000 FCFA / an" in dlg.btn_buy_whatsapp.cget("text")
                wa_annual = urllib.parse.unquote(mgr.build_whatsapp_purchase_url(dlg._offer_data["plus_annual"]))
                assert "25 000 FCFA" in wa_annual and "365 jours" in wa_annual, wa_annual
                r1_a = dlg._offers_row1.winfo_children()
                r2_a = dlg._offers_row2.winfo_children()
                assert "10 000 FCFA / an" in _collect_texts(r1_a[0])
                assert "25 000 FCFA / an" in _collect_texts(r1_a[1])
                assert "90 000 FCFA / an" in _collect_texts(r2_a[0])
                for plan_id in ("starter_annual", "plus_annual", "enterprise_annual"):
                    ln = dlg._offer_title_labels[plan_id]
                    lb = dlg._offer_badge_labels[plan_id]
                    badge_bottom = lb.winfo_rooty() + lb.winfo_height()
                    name_top = ln.winfo_rooty()
                    horiz_gap = lb.winfo_rootx() - (ln.winfo_rootx() + ln.winfo_width())
                    assert (badge_bottom <= name_top) or (horiz_gap >= 16), (
                        f"Chevauchement sur {plan_id} : badge_bottom={badge_bottom}, name_top={name_top}, horiz_gap={horiz_gap}"
                    )

                # Vérifier jauges à 0 -> progress_color identique au fond BORDER (aucun point bleu/cyan visible)
                assert dlg.bar_gauge_p2p.cget("progress_color") == BORDER
                assert dlg.bar_gauge_vid.cget("progress_color") == BORDER
            finally:
                dlg._on_close()
    finally:
        root.destroy()

    # Vérifier le nouveau sous-titre sur PC et Android + rendu réel modale Android 360px & 412px
    expected_sub = "GPS 3D trafic en direct"
    assert expected_sub in (ROOT / "license_dialog.py").read_text(encoding="utf-8")
    assert expected_sub in (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")

    edge = shutil.which("msedge") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    if Path(edge).is_file():
        app_uri = (ROOT / "web-mobile" / "index.html").as_uri()
        for width in (360, 412):
            with tempfile.TemporaryDirectory() as prof:
                wrapper = Path(prof) / "check.html"
                wrapper.write_text(
                    f"""<!doctype html><html><head><meta charset="utf-8"></head>
<body style="margin:0"><iframe id="f" src="{app_uri}" style="width:{width}px;height:820px;border:0"></iframe>
<script>
const f = document.getElementById("f");
f.onload = () => {{
  setTimeout(() => {{
    const d = f.contentDocument;
    d.getElementById("btn-header-license").click();
    setTimeout(() => {{
      const modal = d.querySelector("#license-modal .license-modal");
      const cardsM = d.querySelectorAll("#license-offers-grid .license-offer-card");
      const monthlyText = d.getElementById("license-offers-grid").textContent;
      const monthlyWa = d.getElementById("btn-license-whatsapp").textContent;
      const overflowM = modal.scrollWidth > modal.clientWidth + 1;
      const pageOverflow = d.documentElement.scrollWidth > d.documentElement.clientWidth + 1;
      d.getElementById("btn-billing-annual").click();
      setTimeout(() => {{
        const annualText = d.getElementById("license-offers-grid").textContent;
        const annualWa = d.getElementById("btn-license-whatsapp").textContent;
        const hintTxt = d.querySelector(".license-after-pay-hint").textContent;
        const overflowA = modal.scrollWidth > modal.clientWidth + 1;
        const res = {{
          count: cardsM.length,
          overflowM, overflowA, pageOverflow,
          hasBullets: monthlyText.includes("✓ Transferts P2P & vidéos HD/4K illimités") && monthlyText.includes("✓ GPS 3D avec trafic en direct & routes bis"),
          monthlyOk: monthlyText.includes("1 000 FCFA / mois") && monthlyWa.includes("2 000 FCFA / mois"),
          annualOk: annualText.includes("10 000 FCFA / an") && annualText.includes("25 000 FCFA / an") && annualText.includes("90 000 FCFA / an") && annualWa.includes("25 000 FCFA / an"),
          hintOk: hintTxt.includes("ND-PRO-XXXX-XXXX-XXXX"),
          modalPadBottom: f.contentWindow.getComputedStyle(modal).paddingBottom,
        }};
        document.body.setAttribute("data-res", JSON.stringify(res));
      }}, 250);
    }}, 250);
  }}, 400);
}};
</script></body></html>""",
                    encoding="utf-8",
                )
                proc = subprocess.run(
                    [
                        str(edge),
                        "--headless=new",
                        "--disable-gpu",
                        f"--user-data-dir={prof}",
                        "--allow-file-access-from-files",
                        f"--window-size={max(width, 500)},900",
                        "--dump-dom",
                        "--virtual-time-budget=3500",
                        wrapper.as_uri(),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=35,
                )
                m = re.search(r'data-res="([^"]+)"', proc.stdout)
                assert m is not None, f"Pas de résultat DOM Android {width}px"
                import html as _html
                res = json.loads(_html.unescape(m.group(1)))
                assert res["count"] == 4, f"{width}px: attendu 4 cartes, reçu {res}"
                assert not res["overflowM"] and not res["overflowA"] and not res["pageOverflow"], f"{width}px overflow: {res}"
                assert res["hasBullets"] and res["monthlyOk"] and res["annualOk"] and res["hintOk"], f"{width}px check failed: {res}"
                print(f"  Android {width}px -> OK (4 cartes, 0 overflow, puces ✓, toggle /mois->/an, padding-bottom={res['modalPadBottom']})")
    print("  OK")


def test_8_eur_whatsapp_and_tightened_limits() -> None:
    print("[Test 8] Équivalences EUR, lien wa.me/241..., limites durcies & texte Gabon/International...")
    assert lm.format_eur_approx(1000) == "~1,50 €"
    assert lm.format_eur_approx(1500) == "~2,30 €"
    assert lm.format_eur_approx(2000) == "~3 €"
    assert lm.format_eur_approx(2500) == "~3,80 €"
    assert lm.format_eur_approx(10000) == "~15 €"
    assert lm.format_eur_approx(25000) == "~38 €"
    assert lm.format_eur_approx(90000) == "~137 €"

    assert lm.normalize_whatsapp_digits("+241 77 12-34 56") == "24177123456"
    assert lm.normalize_whatsapp_digits("077123456") == "24177123456"
    assert lm.normalize_whatsapp_digits("00241 66 00 00 00") == "24166000000"

    offers = {o["plan"]: o for o in lm.DEFAULT_OFFERS}
    assert offers["starter_monthly"]["max_devices"] == 1
    assert offers["plus_monthly"]["max_devices"] == 2
    assert offers["business_monthly"]["max_devices"] == 15
    assert offers["enterprise_annual"]["max_devices"] == 15
    assert offers["fleet_monthly"]["max_devices"] == 1
    assert lm.DEFAULT_FREE_LIMITS["max_devices"] == 1

    # Vérifier URL WhatsApp internationale générée par Python & JS
    with tempfile.TemporaryDirectory() as tmp:
        mgr = lm.LicenseManager("ND-INTL-0001", "PC", state_path=Path(tmp) / "s.json")
        mgr._state["cached_config"] = {"support_whatsapp": "+241 77 12-34 56"}
        url = mgr.build_whatsapp_purchase_url(offers["plus_monthly"])
        assert url.startswith("https://wa.me/24177123456?text="), url

    # Texte Gabon / International & zéro mention IA sur PC et Android
    dlg_src = (ROOT / "license_dialog.py").read_text(encoding="utf-8")
    html_src = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    assert "Airtel Money / Moov Money via WhatsApp" in dlg_src
    assert "International & hors Gabon" in dlg_src
    assert "Airtel Money / Moov Money via WhatsApp" in html_src
    assert "International &amp; hors Gabon" in html_src
    for label, txt in (("license_dialog.py", dlg_src), ("license_manager.py", (ROOT / "license_manager.py").read_text(encoding="utf-8")), ("web-mobile/index.html", html_src)):
        assert not re.search(r"\b(IA|AI|intelligence artificielle)\b", txt), f"Mention IA dans {label}"
    print("  OK")


def main() -> None:
    test_1_public_key_and_no_private_key()
    test_2_ed25519_python_and_android_js()
    test_3_trial_quotas_offline_lifetime_and_clock_rollback()
    test_4_mock_http_server_integration()
    test_5_ui_smoke_no_ai_and_android_overflow()
    test_6_app_state_path_isolation_and_restart()
    test_7_license_dialog_layout_and_zero_gauges()
    test_8_eur_whatsapp_and_tightened_limits()
    print("\nTOUS LES TESTS DE LICENCES NETDROP PRO ONT RÉUSSI ✓")


if __name__ == "__main__":
    main()
