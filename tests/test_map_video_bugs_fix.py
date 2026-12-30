"""Tests de non-régression pour les bugs observés dans XRecorder_20261230_02.mp4 (Carte Android) :
1. Recherche locale instantanée (0 ms) + timeout strict 4G sur Photon/Nominatim + état "Recherche en cours…".
2. Suivi caméra fluide en conduite libre (!navigationActive && routes.length === 0), orienté dans le sens de marche.
3. Mode saisie recherche clavier ouvert (body.map-search-focused) + masquage .tab-bar / FABs + filet @media max-height: 480px.
"""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAP_JS = ROOT / "web-mobile" / "map_nav.js"
STYLES_CSS = ROOT / "web-mobile" / "styles.css"


class TestMapVideoBugsFix(unittest.TestCase):
    def test_node_syntax(self) -> None:
        r = subprocess.run(["node", "--check", str(MAP_JS)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_search_instant_local_and_strict_4g_timeout(self) -> None:
        script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function makeClassList(initial = []) {
  const s = new Set(initial);
  return {
    add: (...cs) => cs.forEach((c) => s.add(c)),
    remove: (...cs) => cs.forEach((c) => s.delete(c)),
    toggle: (c, force) => {
      const next = typeof force === "boolean" ? force : !s.has(c);
      if (next) s.add(c); else s.delete(c);
      return next;
    },
    contains: (c) => s.has(c),
  };
}

function makeEl(id, initialClasses = []) {
  const listeners = {};
  let _innerHtml = "";
  const el = {
    id,
    value: "",
    textContent: "",
    children: [],
    style: {},
    classList: makeClassList(initialClasses),
    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatch: (ev, data) => { (listeners[ev] || []).forEach((fn) => fn(data || {})); },
    appendChild: (c) => { el.children.push(c); return c; },
    querySelectorAll: () => [],
    blur: () => { if (doc.activeElement === el) doc.activeElement = null; },
    parentNode: { classList: makeClassList(), querySelector: () => null, appendChild: () => {} },
  };
  Object.defineProperty(el, "innerHTML", {
    get: () => _innerHtml,
    set: (v) => { _innerHtml = String(v || ""); if (_innerHtml === "") el.children = []; },
  });
  return el;
}

const byId = {
  "input-map-search": makeEl("input-map-search"),
  "btn-map-search-clear": makeEl("btn-map-search-clear", ["hidden"]),
  "map-search-results": makeEl("map-search-results", ["hidden"]),
  "map-canvas": makeEl("map-canvas"),
  "btn-map-locate": makeEl("btn-map-locate"),
  "btn-map-3d": makeEl("btn-map-3d"),
};

const doc = {
  body: { classList: makeClassList() },
  activeElement: null,
  getElementById: (id) => byId[id] || null,
  createElement: (tag) => makeEl(tag),
  querySelector: () => null,
};

const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  setInterval,
  clearInterval,
  Date,
  Math,
  Promise,
  JSON,
  Object,
  Array,
  Number,
  String,
  Boolean,
  RegExp,
  Error,
  Map,
  Set,
  AbortController,
  document: doc,
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  navigator: { onLine: true, geolocation: null },
  window: null,
  addEventListener: () => {},
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const MN = sandbox.NetDropMap;

(async () => {
  // 1) searchDestinations avec réseau bloqué à l'infini -> doit résoudre rapidement avec Awendjé / Avorbam en #1
  const hangingFetch = () => new Promise(() => {});
  const t0 = Date.now();
  const resAwen = await MN.searchDestinations("Awen", {
    lat: 0.497,
    lng: 9.393,
    fetchFn: hangingFetch,
    searchTimeoutMs: 120,
    nominatimTimeoutMs: 120,
  });
  const dtAwen = Date.now() - t0;
  assert.ok(dtAwen < 600, "Timeout Awen trop long: " + dtAwen + "ms");
  assert.ok(resAwen.length > 0, "Awen doit retourner des résultats locaux");
  assert.strictEqual(resAwen[0].name, "Awendjé");

  const t1 = Date.now();
  const resAvor = await MN.searchDestinations("Avor", {
    lat: 0.497,
    lng: 9.393,
    fetchFn: hangingFetch,
    searchTimeoutMs: 120,
    nominatimTimeoutMs: 120,
  });
  const dtAvor = Date.now() - t1;
  assert.ok(dtAvor < 600, "Timeout Avor trop long: " + dtAvor + "ms");
  assert.ok(resAvor.length > 0, "Avor doit retourner des résultats locaux");
  assert.strictEqual(resAvor[0].name, "Avorbam");

  // 2) runSearch affiche Awendjé immédiatement (avant la résolution réseau) et "Recherche en cours…" pour Paris
  const ctrl = MN.createMapController({
    el: {
      searchInput: byId["input-map-search"],
      btnSearchClear: byId["btn-map-search-clear"],
      searchResults: byId["map-search-results"],
      canvas: byId["map-canvas"],
      btnLocate: byId["btn-map-locate"],
      btnToggle3d: byId["btn-map-3d"],
    },
    fetchFn: hangingFetch,
    searchTimeoutMs: 120,
    nominatimTimeoutMs: 120,
    getLicenseStatus: () => ({ is_pro: true, tier: "plus_monthly" }),
  });
  ctrl.runSearch("Awen");
  assert.strictEqual(byId["map-search-results"].classList.contains("hidden"), false, "Résultats locaux doivent s'ouvrir à 0 ms");
  assert.strictEqual(byId["map-search-results"].children[0].children[0].textContent, "Awendjé");

  ctrl.runSearch("Paris");
  assert.strictEqual(byId["map-search-results"].classList.contains("hidden"), false);
  assert.ok(byId["map-search-results"].children[0].textContent.includes("Recherche en cours"), "Doit afficher un indicateur pendant l'attente réseau");

  // 3) Clavier ouvert : focus -> body.map-search-focused, blur -> retiré, pointerdown sur carte -> ferme et retire
  doc.activeElement = byId["input-map-search"];
  byId["input-map-search"].dispatch("focus");
  assert.strictEqual(doc.body.classList.contains("map-search-focused"), true);

  byId["map-canvas"].dispatch("pointerdown");
  assert.strictEqual(byId["map-search-results"].classList.contains("hidden"), true);
  assert.strictEqual(doc.body.classList.contains("map-search-focused"), false);

  doc.activeElement = byId["input-map-search"];
  byId["input-map-search"].dispatch("focus");
  assert.strictEqual(doc.body.classList.contains("map-search-focused"), true);
  byId["btn-map-search-clear"].dispatch("click");
  assert.strictEqual(doc.body.classList.contains("map-search-focused"), false);

  console.log("SEARCH_AND_KEYBOARD_OK", { dtAwen, dtAvor });
  process.exit(0);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        r = subprocess.run(["node", "-e", script, str(MAP_JS)], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr + "\n" + r.stdout)
        self.assertIn("SEARCH_AND_KEYBOARD_OK", r.stdout)

    def test_free_drive_smooth_camera_follow_and_user_pan(self) -> None:
        script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const easeCalls = [];
function FakeMap(opts) {
  this.zoom = opts.zoom || 16.5;
  this.pitch = opts.pitch || 50;
  this.bearing = opts.bearing || 0;
  this.handlers = {};
}
FakeMap.prototype.on = function (ev, fn) { (this.handlers[ev] = this.handlers[ev] || []).push(fn); };
FakeMap.prototype.getZoom = function () { return this.zoom; };
FakeMap.prototype.getPitch = function () { return this.pitch; };
FakeMap.prototype.getBearing = function () { return this.bearing; };
FakeMap.prototype.setLayoutProperty = function () {};
FakeMap.prototype.getLayer = function () { return null; };
FakeMap.prototype.getSource = function () { return null; };
FakeMap.prototype.addSource = function () {};
FakeMap.prototype.addLayer = function () {};
FakeMap.prototype.getStyle = function () { return { sources: {}, layers: [] }; };
FakeMap.prototype.resize = function () {};
FakeMap.prototype.remove = function () {};
FakeMap.prototype.easeTo = function (o) {
  easeCalls.push(o);
  if (o.zoom != null) this.zoom = o.zoom;
  if (o.pitch != null) this.pitch = o.pitch;
  if (o.bearing != null) this.bearing = o.bearing;
};

function FakeMarker() { this.el = { classList: { toggle: () => {} }, style: {}, querySelector: () => null }; }
FakeMarker.prototype.setLngLat = function () { return this; };
FakeMarker.prototype.setRotation = function () { return this; };
FakeMarker.prototype.addTo = function () { return this; };
FakeMarker.prototype.getElement = function () { return this.el; };
FakeMarker.prototype.remove = function () {};

function makeClassList() {
  const s = new Set();
  return {
    add: (...cs) => cs.forEach((c) => s.add(c)),
    remove: (...cs) => cs.forEach((c) => s.delete(c)),
    toggle: (c, f) => { const n = typeof f === "boolean" ? f : !s.has(c); if (n) s.add(c); else s.delete(c); return n; },
    contains: (c) => s.has(c),
  };
}

function makeEl() {
  const listeners = {};
  return {
    value: "",
    textContent: "",
    innerHTML: "",
    style: {},
    classList: makeClassList(),
    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatch: (ev, d) => { (listeners[ev] || []).forEach((fn) => fn(d || {})); },
    parentNode: { classList: makeClassList(), querySelector: () => null, appendChild: () => {} },
  };
}

const canvas = makeEl();
const btnLocate = makeEl();
const btn3d = makeEl();

const doc = {
  body: { classList: makeClassList() },
  getElementById: () => null,
  createElement: () => makeEl(),
  querySelector: () => null,
};

let fakeNow = 1000;
const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  setInterval: () => 1,
  clearInterval: () => {},
  Date,
  Math,
  Promise,
  JSON,
  Object,
  Array,
  Number,
  String,
  Boolean,
  RegExp,
  Error,
  Map,
  Set,
  document: doc,
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  navigator: { onLine: true, geolocation: null },
  maplibregl: { Map: FakeMap, Marker: FakeMarker },
  window: null,
  addEventListener: () => {},
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

const ctrl = sandbox.NetDropMap.createMapController({
  el: { canvas, btnLocate, btnToggle3d: btn3d },
  nowFn: () => fakeNow,
  getLicenseStatus: () => ({ is_pro: true, tier: "plus_monthly" }),
  fetchFn: () => Promise.resolve({ ok: true, json: () => Promise.resolve({}) }),
});

ctrl.onTabActivated();

// 1) Conduite libre en mouvement (speed = 10 m/s = 36 km/h, heading = 145 deg)
fakeNow = 2000;
ctrl.ingestPosition({ latitude: 0.497, longitude: 9.393, accuracy: 8, speed: 10, heading: 145 });
assert.ok(easeCalls.length >= 1, "La caméra doit suivre le véhicule en conduite libre");
const movingCall = easeCalls[easeCalls.length - 1];
assert.ok(typeof movingCall.bearing === "number", "La caméra doit s'orienter dans le sens de marche quand speed >= 2.2 m/s");
assert.strictEqual(movingCall.pitch, 50);

// 2) Après pan manuel de l'utilisateur -> l'auto-suivi s'arrête
const countBeforePan = easeCalls.length;
ctrl.enterUserPan();
fakeNow = 3500;
ctrl.ingestPosition({ latitude: 0.496, longitude: 9.394, accuracy: 8, speed: 10, heading: 145 });
assert.strictEqual(easeCalls.length, countBeforePan, "En mode user_pan, la caméra ne doit pas forcer le recentrage");

// 3) Reprise du suivi via returnToFollow3D -> suit de nouveau
ctrl.returnToFollow3D("recenter");
const countAfterRecenter = easeCalls.length;
fakeNow = 5000;
ctrl.ingestPosition({ latitude: 0.495, longitude: 9.395, accuracy: 8, speed: 10, heading: 150 });
assert.ok(easeCalls.length > countAfterRecenter, "Le suivi fluide doit reprendre après recentrage");

console.log("FREE_DRIVE_FOLLOW_OK", { easeCount: easeCalls.length, bearing: movingCall.bearing });
"""
        r = subprocess.run(["node", "-e", script, str(MAP_JS)], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr + "\n" + r.stdout)
        self.assertIn("FREE_DRIVE_FOLLOW_OK", r.stdout)

    def test_css_keyboard_safe_rules(self) -> None:
        css = STYLES_CSS.read_text(encoding="utf-8")
        for needle in (
            "body.map-search-focused .tab-bar",
            "body.map-search-focused .map-fab-stack",
            "body.map-search-focused .map-report-fab",
            "body.map-search-focused .map-search-results",
            "@media (max-height: 480px)",
        ):
            self.assertIn(needle, css)


if __name__ == "__main__":
    unittest.main()
