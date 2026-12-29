"""Tests de résilience 4G (heartbeat 15s / pong 6s / backoff 8s / online reset) et Carte 3D (badge persistant, filtre GPS aberrant, tuiles, arrivée 60 m)."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

from tests.test_android_security_and_ux import _check_balanced_braces

ROOT = Path(__file__).resolve().parent.parent
WEB_MOBILE = ROOT / "web-mobile"
ANDROID_JAVA = ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app"


class Test4GSignalingAndMapResilience(unittest.TestCase):
    def test_persistent_traffic_badge_and_aberrant_gps_and_arrival_runtime(self) -> None:
        js_code = r"""
const assert = require("assert");
const mapMod = require("./web-mobile/map_nav.js");

// (a) Badge trafic jamais null / vide après retour API null, undefined, "" ou recalcul
assert.deepStrictEqual(mapMod.resolveSafeTrafficStatus(null, { text: "Fluide", tone: "free" }), { text: "Fluide", tone: "free" });
assert.deepStrictEqual(mapMod.resolveSafeTrafficStatus(undefined, { text: "+4 min trafic", tone: "moderate" }), { text: "+4 min trafic", tone: "moderate" });
assert.deepStrictEqual(mapMod.resolveSafeTrafficStatus({ text: "", tone: "" }, { text: "Bouchon", tone: "heavy" }), { text: "Bouchon", tone: "heavy" });
assert.deepStrictEqual(mapMod.resolveSafeTrafficStatus(null, null), { text: "Estimation", tone: "estimate" });
assert.deepStrictEqual(
  mapMod.resolvePersistentTrafficBadge(null, null, { text: "Ralenti", tone: "moderate" }, true),
  { text: "Ralenti", tone: "moderate" }
);
assert.strictEqual(mapMod.OFF_ROUTE_DIST_METERS, 45);
assert.strictEqual(mapMod.ARRIVAL_CROW_FLIES_RADIUS_M, 60);

// (b) Rejet saut GPS aberrant (> 120 m en < 1 s) & mauvaise précision (> 50 m)
const prev = { lat: 0.4162, lng: 9.4673, accuracy: 8 };
const badJump = { lat: 0.4180, lng: 9.4673, accuracy: 10 }; // ~200 m en 800 ms
const badAcc = { lat: 0.4163, lng: 9.4674, accuracy: 85 };
const goodMove = { lat: 0.4163, lng: 9.4673, accuracy: 12 }; // ~11 m en 1000 ms
assert.strictEqual(mapMod.isAberrantGpsFix(prev, badJump, 800), true);
assert.strictEqual(mapMod.isAberrantGpsFix(prev, badAcc, 1000), true);
assert.strictEqual(mapMod.isAberrantGpsFix(prev, goodMove, 1000), false);

// Vérifie que le contrôleur ignore un saut aberrant sans bouger currentPos
const ctrl = mapMod.createMapController({ el: {}, getLicenseStatus: () => ({ is_pro: true }), onToast: () => {} });
ctrl.ingestPosition({ latitude: 0.4162, longitude: 9.4673, accuracy: 8, speed: 8, heading: 0 });
const snap1 = ctrl.getStateSnapshot();
ctrl.ingestPosition({ latitude: 0.4190, longitude: 9.4673, accuracy: 8, speed: 8, heading: 0 });
const snap2 = ctrl.getStateSnapshot();
assert.strictEqual(snap2.fixCount, snap1.fixCount);
assert.strictEqual(snap2.currentPos.lat, snap1.currentPos.lat);

console.log("MAP_RESILIENCE_NODE_OK");
"""
        res = subprocess.run(["node", "-e", js_code], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"stderr={res.stderr}\nstdout={res.stdout}")
        self.assertIn("MAP_RESILIENCE_NODE_OK", res.stdout)

    def test_4g_signaling_backoff_heartbeat_and_online_reset_runtime(self) -> None:
        js_code = r"""
const assert = require("assert");
const p2p = require("./web-mobile/p2p_client.js");

assert.strictEqual(p2p.SIGNALING_PING_INTERVAL_MS, 15000);
assert.strictEqual(p2p.SIGNALING_PONG_TIMEOUT_MS, 6000);
assert.strictEqual(p2p.SIGNALING_CONNECT_TIMEOUT_MS, 20000);
assert.strictEqual(p2p.SIGNALING_BACKOFF_MAX_MS, 8000);
assert.strictEqual(p2p.computeReconnectDelayMs(0), 1000);
assert.strictEqual(p2p.computeReconnectDelayMs(1), 2000);
assert.strictEqual(p2p.computeReconnectDelayMs(2), 4000);
assert.strictEqual(p2p.computeReconnectDelayMs(3), 8000);
assert.strictEqual(p2p.computeReconnectDelayMs(10), 8000);
assert.strictEqual(
  p2p.deriveHealthUrlFromSignaling("wss://netdrop-signaling.onrender.com/ws"),
  "https://netdrop-signaling.onrender.com/health"
);

// Simule _scheduleReconnect + reset immédiat via forceReconnect("online")
const cli = new p2p.NetDropP2PClient({
  signalingUrl: "wss://netdrop-signaling.onrender.com/ws",
  deviceId: "ND-TEST-0001",
  deviceName: "Test"
});
cli._stopped = false;
const delays = [];
const origSetTimeout = global.setTimeout;
global.setTimeout = (fn, ms) => { delays.push(ms); return { unref: () => {} }; };
try {
  cli._scheduleReconnect();
  cli._scheduleReconnect();
  cli._scheduleReconnect();
  cli._scheduleReconnect();
  cli._scheduleReconnect();
  assert.deepStrictEqual(delays, [1000, 2000, 4000, 8000, 8000]);

  let reconnected = false;
  cli._connectSignaling = () => { reconnected = true; };
  cli.forceReconnect("online");
  assert.strictEqual(cli._backoffMs, 1000);
  assert.strictEqual(cli._reconnectAttempt, 0);
  assert.strictEqual(reconnected, true);
} finally {
  global.setTimeout = origSetTimeout;
}

console.log("P2P_BACKOFF_NODE_OK");
"""
        res = subprocess.run(["node", "-e", js_code], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"stderr={res.stderr}\nstdout={res.stdout}")
        self.assertIn("P2P_BACKOFF_NODE_OK", res.stdout)

    def test_source_and_android_tile_cache_and_network_callback_invariants(self) -> None:
        map_js = (WEB_MOBILE / "map_nav.js").read_text(encoding="utf-8")
        self.assertIn("maxTileCacheSize: 512", map_js)
        self.assertIn("refreshExpiredTiles: false", map_js)
        self.assertIn("fadeDuration: 0", map_js)
        self.assertIn("onNetworkRestored", map_js)
        self.assertIn("Vous êtes arrivé à ", map_js)

        html = (WEB_MOBILE / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="btn-sig-status"', html)

        main_java = (ANDROID_JAVA / "MainActivity.java").read_text(encoding="utf-8")
        self.assertEqual(_check_balanced_braces(main_java), 0)
        self.assertIn("WebSettings.LOAD_DEFAULT", main_java)

        storage_java = (ANDROID_JAVA / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
        self.assertEqual(_check_balanced_braces(storage_java), 0)
        self.assertIn("ConnectivityManager.NetworkCallback", storage_java)
        self.assertIn('"networkChanged"', storage_java)


if __name__ == "__main__":
    unittest.main()
