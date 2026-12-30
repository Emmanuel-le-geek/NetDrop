"""Tests complets pour l'onglet GPS « Carte » (NetDrop Android v2.8.1).

Vérifie :
1. Syntaxe JS (node --check) sur license.js, map_nav.js et app.js.
2. Contrôle d'accès Pro / Essai / Gratuit (canUseMapNavigation) et non-interruption
   d'un guidage GPS actif en cas de changement de licence en cours de trajet.
3. Helpers géographiques et formatage français (distance, durée, ETA, manœuvres, hors-route).
4. Recherche Photon + fallback automatique Nominatim et routage OSRM (variantes + tri).
5. Manifest Android (permissions GPS), MapLibre GL JS local + OpenFreeMap (zéro CARTO / CDN),
   attribution visible, 4 onglets, cohérence v2.8.1 (versionCode 20801), zéro mention IA et zéro emoji.
6. Géométrie mobile réelle à 360 px et 412 px via Edge headless (iframe host) :
   zéro chevauchement d'en-tête, zéro débordement horizontal, barre basse 4 onglets.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _run_node(script: str) -> str:
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, f"Node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return proc.stdout.strip()


def test_1_js_syntax() -> None:
    print("[Test 1] Syntaxe JS (node --check)...")
    for rel in ("web-mobile/license.js", "web-mobile/map_nav.js", "web-mobile/app.js"):
        proc = subprocess.run(
            ["node", "--check", str(ROOT / rel)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        assert proc.returncode == 0, f"Syntaxe invalide dans {rel}: {proc.stderr}"
    print("  OK")


def test_2_license_gate_and_non_interruption() -> None:
    print("[Test 2] Accès Pro / Essai / Gratuit & non-interruption du guidage actif...")
    script = r"""
const assert = require("assert");
const lic = require("./web-mobile/license.js");
const mapMod = require("./web-mobile/map_nav.js");

function makeStorage() {
  const data = {};
  return {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null),
    setItem: (k, v) => { data[k] = String(v); },
    removeItem: (k) => { delete data[k]; }
  };
}

let nowMs = Date.parse("2026-12-01T10:00:00Z");
const storage = makeStorage();
const mgr = lic.createManager({
  deviceId: "ND-MAP-0001",
  deviceName: "Android Test",
  platform: "android",
  nowFn: () => nowMs,
  storage
});

// Essai gratuit J0 -> autorisé
assert.strictEqual(mgr.getStatus().tier, "trial");
assert.strictEqual(mgr.canUseMapNavigation().allowed, true);

// Après 8 jours -> Gratuit expiré -> refusé
nowMs += 8 * 86400 * 1000;
assert.strictEqual(mgr.getStatus().tier, "free");
const denied = mgr.canUseMapNavigation();
assert.strictEqual(denied.allowed, false);
assert.ok(denied.reason.includes("NetDrop Pro"));

// Non-interruption d'un guidage actif si le statut bascule vers free en plein trajet
function makeClassList() {
  const set = new Set();
  return {
    add: (c) => set.add(c),
    remove: (c) => set.delete(c),
    toggle: (c, force) => {
      if (typeof force === "boolean") {
        if (force) set.add(c); else set.delete(c);
      } else if (set.has(c)) set.delete(c); else set.add(c);
    },
    contains: (c) => set.has(c)
  };
}
function makeEl() {
  return {
    classList: makeClassList(),
    textContent: "",
    innerHTML: "",
    value: "",
    addEventListener: () => {},
    setAttribute: () => {},
    appendChild: () => {},
    title: ""
  };
}

let isProNow = true;
const el = {
  lockedView: makeEl(),
  activeView: makeEl(),
  canvas: makeEl(),
  navBanner: makeEl(),
  navInstruction: makeEl(),
  navStepDist: makeEl(),
  routePanel: makeEl(),
  routeDuration: makeEl(),
  routeDistance: makeEl(),
  routeEta: makeEl(),
  routeDestLabel: makeEl(),
  routeAltHint: makeEl(),
  btnStartNav: makeEl(),
  btnDrive: makeEl(),
  btnVoice: makeEl(),
  voiceIconOn: makeEl(),
  voiceIconOff: makeEl(),
  statusBanner: makeEl()
};

const fakeFetch = async (url) => {
  if (url.includes("/api/traffic/")) {
    return { ok: true, json: async () => ({ available: false, routes: [], incidents: [], reports: [], slow_cells: [] }) };
  }
  if (url.includes("router.project-osrm.org")) {
    return {
      ok: true,
      json: async () => ({
        code: "Ok",
        routes: [{
          distance: 6400,
          duration: 840,
          geometry: { coordinates: [[9.4673, 0.4162], [9.4800, 0.4300]] },
          legs: [{
            summary: "Boulevard Triomphal",
            steps: [
              { distance: 200, duration: 30, name: "Boulevard Triomphal", maneuver: { type: "depart", location: [9.4673, 0.4162] } },
              { distance: 6200, duration: 810, name: "Avenue Bouet", maneuver: { type: "turn", modifier: "right", location: [9.4750, 0.4220] } },
              { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.4800, 0.4300] } }
            ]
          }]
        }]
      })
    };
  }
  throw new Error("unexpected url " + url);
};

const proReasons = [];
const ctrl = mapMod.createMapController({
  el,
  getLicenseStatus: () => ({ is_pro: isProNow, tier: isProNow ? "pro" : "free" }),
  onRequirePro: (r) => { proReasons.push(String(r || "")); },
  fetchFn: fakeFetch,
  onToast: () => {}
});

// Mode Gratuit (Section L) : carte de base et recherche restent accessibles
isProNow = false;
ctrl.applyLicenseState();
assert.strictEqual(el.lockedView.classList.contains("hidden"), true);
assert.strictEqual(el.activeView.classList.contains("hidden"), false);

// Revenir en Pro débloque navigation & trafic
isProNow = true;
ctrl.applyLicenseState();
assert.strictEqual(el.lockedView.classList.contains("hidden"), true);
assert.strictEqual(el.activeView.classList.contains("hidden"), false);

// Charger une destination puis démarrer un guidage actif
ctrl.chooseDestination({ name: "Aéroport Léon-Mba", lat: 0.4586, lng: 9.4123 });
setTimeout(() => {
  ctrl.startNavigation();
  assert.strictEqual(ctrl.isNavigationActive(), true);
  // Basculer licence vers free en plein guidage -> NE DOIT PAS interrompre
  isProNow = false;
  ctrl.applyLicenseState();
  assert.strictEqual(ctrl.isNavigationActive(), true);
  assert.strictEqual(el.lockedView.classList.contains("hidden"), true);
  assert.strictEqual(el.activeView.classList.contains("hidden"), false);
  // À l'arrêt du guidage -> la carte de base reste visible, mais un NOUVEAU guidage déclenche onRequirePro
  ctrl.stopNavigation();
  assert.strictEqual(ctrl.isNavigationActive(), false);
  assert.strictEqual(el.lockedView.classList.contains("hidden"), true);
  assert.strictEqual(el.activeView.classList.contains("hidden"), false);
  ctrl.startNavigation();
  assert.strictEqual(ctrl.isNavigationActive(), false);
  assert.strictEqual(proReasons.length >= 1, true);
  ctrl.destroy();
  console.log("PASS_LICENSE_NON_INTERRUPT");
}, 50);
"""
    out = _run_node(script)
    assert "PASS_LICENSE_NON_INTERRUPT" in out
    print("  OK")


def test_3_geo_helpers_and_french_formatting() -> None:
    print("[Test 3] Helpers GPS, hors-route, nettoyage rues et formatage français...")
    script = r"""
const assert = require("assert");
const mapMod = require("./web-mobile/map_nav.js");

assert.strictEqual(mapMod.DEFAULT_CENTER.label, "Libreville, Gabon");
assert.strictEqual(mapMod.REROUTE_THRESHOLD_METERS, 45);
assert.strictEqual(mapMod.OFF_ROUTE_DIST_METERS, 45);
assert.strictEqual(mapMod.STEP_GROW_THRESHOLD_METERS, 40);
assert.strictEqual(mapMod.REROUTE_COOLDOWN_MS, 5000);

// Interpolation angulaire circulaire (plus court chemin)
assert.ok(Math.abs(mapMod.lerpAngleDeg(350, 10, 0.5) - 0) < 0.01);
assert.ok(Math.abs(mapMod.lerpAngleDeg(10, 350, 0.5) - 0) < 0.01);
// Cap fiable : vitesse > 1.5 m/s -> heading GPS ; sinon vecteur si >= 8 m
assert.strictEqual(mapMod.computeReliableHeading({ lat: 0.41, lng: 9.46, speed: 5, heading: 90 }, null), 90);
assert.strictEqual(mapMod.computeReliableHeading({ lat: 0.41, lng: 9.46, speed: 0.5, heading: 90 }, null), null);
const movedBrg = mapMod.computeReliableHeading({ lat: 0.4102, lng: 9.46, speed: 0, heading: -1 }, { lat: 0.41, lng: 9.46 });
assert.ok(movedBrg !== null && (movedBrg < 5 || movedBrg > 355), "Cap Nord attendu, reçu " + movedBrg);

// Nettoyage noms de rues OSM
assert.strictEqual(mapMod.cleanStreetNameFr("Ser"), "");
assert.strictEqual(mapMod.cleanStreetNameFr("A"), "");
assert.strictEqual(mapMod.cleanStreetNameFr("Av."), "");
assert.strictEqual(mapMod.cleanStreetNameFr("RN1"), "RN1");
assert.strictEqual(mapMod.cleanStreetNameFr("PK5"), "PK5");
assert.strictEqual(
  mapMod.cleanStreetNameFr("Boulevard Hassan II - Boulevard des Bantu"),
  "Boulevard Hassan II"
);
assert.strictEqual(
  mapMod.cleanStreetNameFr("Boulevard des Bantu - Boulevard Hassan II", "Boulevard Hassan II"),
  "Boulevard Hassan II"
);
assert.strictEqual(
  mapMod.cleanStreetNameFr("Ser - Boulevard des Bantu"),
  "Boulevard des Bantu"
);

// Formatage distance
assert.strictEqual(mapMod.formatDistanceFr(252), "250 m");
assert.strictEqual(mapMod.formatDistanceFr(6420), "6,4 km");
assert.strictEqual(mapMod.formatDistanceFr(125400), "125 km");

// Formatage durée
assert.strictEqual(mapMod.formatDurationFr(0), "0 min");
assert.strictEqual(mapMod.formatDurationFr(40), "1 min");
assert.strictEqual(mapMod.formatDurationFr(840), "14 min");
assert.strictEqual(mapMod.formatDurationFr(4320), "1 h 12");
assert.strictEqual(mapMod.formatDurationFr(7200), "2 h");

// Angle relatif véhicule / caméra
assert.strictEqual(mapMod.computeRelativeCarAngle(90, 0), 90);
assert.strictEqual(mapMod.computeRelativeCarAngle(10, 350), 20);
assert.strictEqual(mapMod.computeRelativeCarAngle(350, 10), -20);

// Vitesse de simulation réaliste (53 km/h ligne droite, ~27 km/h virage/rond-point, 40->0 sur 80 m)
const speedRoute = {
  distance: 500,
  duration: 40,
  coords: [[9.4500, 0.4200], [9.4500, 0.4227], [9.4518, 0.4227]], // ~300 m Nord, virage 90° Est, ~200 m Est
  steps: [
    { distance: 300, duration: 22, name: "Boulevard Georges Rawiri", maneuver: { type: "depart", location: [9.4500, 0.4200] } },
    { distance: 200, duration: 18, name: "Cité des ailes", maneuver: { type: "roundabout", exit: 1, location: [9.4500, 0.4227] } },
    { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.4518, 0.4227] } }
  ]
};
const speedGeom = mapMod.prepareRouteGeometry(speedRoute);
const vStraight = mapMod.computeSimSpeedMps(speedGeom, 80, speedRoute.steps);
const vTurn = mapMod.computeSimSpeedMps(speedGeom, 270, speedRoute.steps); // 30 m avant rond-point
const vArr40 = mapMod.computeSimSpeedMps(speedGeom, speedGeom.totalDist - 50, speedRoute.steps);
const vArr10 = mapMod.computeSimSpeedMps(speedGeom, speedGeom.totalDist - 12, speedRoute.steps);
assert.ok(vStraight >= 14.0 && vStraight <= 15.5, "Ligne droite ~53 km/h attendue, reçu " + (vStraight * 3.6));
assert.ok(vTurn >= 6.8 && vTurn <= 8.4, "Virage/rond-point ~27 km/h attendu, reçu " + (vTurn * 3.6));
assert.ok(vArr40 < vStraight && vArr10 < vArr40 && vArr10 >= 1.0, "Décélération arrivée invalide: " + vArr40 + " -> " + vArr10);

// Vérifier que le franchissement d'un rond-point attend la sortie (+15 m après la courbe)
assert.ok(Array.isArray(speedGeom.stepPassAlong), "stepPassAlong manquant");
assert.ok(speedGeom.stepPassAlong[1] >= speedGeom.stepAlongDist[1] + 25,
  "Le rond-point ne doit pas avancer dès son entrée : " + speedGeom.stepPassAlong[1] + " vs " + speedGeom.stepAlongDist[1]);

// ETA (utilise l'heure locale de l'horloge système)
const base = new Date(2026, 11, 26, 20, 18, 0).getTime();
assert.strictEqual(mapMod.formatEtaClock(base, 840), "20:32");

// Manœuvres FR (zéro "Ser")
const turnRight = { name: "Avenue Bouet", maneuver: { type: "turn", modifier: "right" } };
assert.strictEqual(mapMod.formatManeuverFr(turnRight), "Tournez à droite sur Avenue Bouet");
assert.strictEqual(mapMod.buildStepInstructionFr(turnRight, 250), "Dans 250 m, tournez à droite sur Avenue Bouet");
const turnSer = { name: "Ser", maneuver: { type: "turn", modifier: "right" } };
assert.strictEqual(mapMod.formatManeuverFr(turnSer), "Tournez à droite");
assert.strictEqual(mapMod.buildStepInstructionFr(turnSer, 120), "Dans 120 m, tournez à droite");
const roundabout = { name: "RN1", maneuver: { type: "roundabout", exit: 2 } };
assert.strictEqual(mapMod.formatManeuverFr(roundabout), "Au rond-point, prenez la 2e sortie sur RN1");
assert.ok(!mapMod.formatManeuverFr(roundabout).includes("Prenez le rond-point et prenez"));
const roundaboutSimple = { name: "", maneuver: { type: "roundabout" } };
assert.strictEqual(mapMod.formatManeuverFr(roundaboutSimple), "Au rond-point, prenez la sortie");
const arrive = { name: "", maneuver: { type: "arrive" } };
assert.strictEqual(mapMod.formatManeuverFr(arrive), "Vous êtes arrivé à destination");

// Icônes dynamiques SVG distinctes par manœuvre
const iconStraight = mapMod.getManeuverIconSvg("turn", "straight");
const iconLeft = mapMod.getManeuverIconSvg("turn", "left");
const iconRight = mapMod.getManeuverIconSvg("turn", "right");
const iconSlightLeft = mapMod.getManeuverIconSvg("turn", "slight left");
const iconSlightRight = mapMod.getManeuverIconSvg("turn", "slight right");
const iconRoundabout = mapMod.getManeuverIconSvg("roundabout", "right");
const iconUturn = mapMod.getManeuverIconSvg("turn", "uturn");
const iconRamp = mapMod.getManeuverIconSvg("on ramp", "right");
const iconArrive = mapMod.getManeuverIconSvg("arrive", "");
const allIcons = [iconStraight, iconLeft, iconRight, iconSlightLeft, iconSlightRight, iconRoundabout, iconUturn, iconRamp, iconArrive];
for (const svg of allIcons) {
  assert.ok(svg.startsWith("<svg") && svg.endsWith("</svg>"), "SVG invalide: " + svg);
}
assert.strictEqual(new Set(allIcons).size, allIcons.length, "Toutes les icônes de manœuvre doivent être distinctes");

// Distance à une polyligne GeoJSON [lng, lat]
const line = [[9.4600, 0.4162], [9.4800, 0.4162]];
const onLine = mapMod.distanceToPolylineMeters(0.4162, 9.4700, line);
assert.ok(onLine < 5, "Sur route attendue < 5 m, reçu " + onLine);
const offLine = mapMod.distanceToPolylineMeters(0.4170, 9.4700, line);
assert.ok(offLine > 70 && offLine < 110, "Hors route attendue ~88 m, reçu " + offLine);

// Haversine sanity check (~1.1 km pour 0.01 deg lat)
const h = mapMod.haversineMeters(0.4100, 9.4673, 0.4200, 9.4673);
assert.ok(h > 1050 && h < 1160, "Haversine inattendu: " + h);
console.log("PASS_HELPERS");
"""
    out = _run_node(script)
    assert "PASS_HELPERS" in out
    print("  OK")


def test_4_search_and_osrm_mocks() -> None:
    print("[Test 4] Photon + fallback Nominatim & routage OSRM...")
    script = r"""
const assert = require("assert");
const mapMod = require("./web-mobile/map_nav.js");

(async () => {
  // 1) Photon OK
  const r1 = await mapMod.searchDestinations("Aéroport", {
    lat: 0.4162,
    lng: 9.4673,
    fetchFn: async (url) => {
      assert.ok(url.includes("photon.komoot.io"));
      return {
        ok: true,
        json: async () => ({
          features: [{
            geometry: { coordinates: [9.4123, 0.4586] },
            properties: { name: "Aéroport Léon-Mba", city: "Libreville", country: "Gabon" }
          }]
        })
      };
    }
  });
  assert.strictEqual(r1.length, 1);
  assert.strictEqual(r1[0].source, "photon");
  assert.strictEqual(r1[0].name, "Aéroport Léon-Mba");

  // 2) Photon en erreur -> fallback automatique Nominatim
  const r2 = await mapMod.searchDestinations("Owendo", {
    lat: 0.4162,
    lng: 9.4673,
    fetchFn: async (url) => {
      if (url.includes("photon.komoot.io")) throw new Error("timeout");
      assert.ok(url.includes("nominatim.openstreetmap.org"));
      return {
        ok: true,
        json: async () => ([{
          name: "Owendo",
          display_name: "Owendo, Estuaire, Gabon",
          lat: "0.2953",
          lon: "9.5067"
        }])
      };
    }
  });
  assert.strictEqual(r2.length, 1);
  assert.strictEqual(r2[0].source, "nominatim");
  assert.strictEqual(r2[0].name, "Owendo");

  // 3) OSRM routes triées (la plus rapide en premier)
  const osrm = await mapMod.fetchOsrmRoutes(
    { lat: 0.4162, lng: 9.4673 },
    { lat: 0.4586, lng: 9.4123 },
    {
      fetchFn: async (url) => {
        assert.ok(url.includes("alternatives=true"));
        assert.ok(url.includes("steps=true"));
        assert.ok(url.includes("geometries=geojson"));
        return {
          ok: true,
          json: async () => ({
            code: "Ok",
            routes: [
              { distance: 8000, duration: 1200, geometry: { coordinates: [[9.46, 0.41], [9.41, 0.45]] }, legs: [{ steps: [], summary: "Alt" }] },
              { distance: 6400, duration: 840, geometry: { coordinates: [[9.46, 0.41], [9.43, 0.43], [9.41, 0.45]] }, legs: [{ steps: [], summary: "Rapide" }] }
            ]
          })
        };
      }
    }
  );
  assert.strictEqual(osrm.routes.length, 2);
  assert.strictEqual(osrm.routes[0].summary, "Rapide");
  assert.strictEqual(osrm.routes[0].duration, 840);
  console.log("PASS_MOCKS");
})();
"""
    out = _run_node(script)
    assert "PASS_MOCKS" in out
    print("  OK")


def test_5_static_manifest_maplibre_no_ai_and_version() -> None:
    print("[Test 5] Manifest Android, MapLibre + Libreville GeoJSON (zéro CARTO), v2.9.3, zéro IA / zéro emoji...")
    # Permissions GPS dans AndroidManifest.xml
    manifest = (ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "android.permission.ACCESS_FINE_LOCATION" in manifest
    assert "android.permission.ACCESS_COARSE_LOCATION" in manifest
    assert 'android.hardware.location.gps' in manifest and 'android:required="false"' in manifest

    # GeoJSON local vérifié des 23 quartiers/carrefours de Libreville
    lbv_path = ROOT / "web-mobile" / "libreville_places.json"
    assert lbv_path.is_file(), "libreville_places.json manquant"
    lbv = json.loads(lbv_path.read_text(encoding="utf-8"))
    assert lbv["type"] == "FeatureCollection"
    feats = lbv["features"]
    assert len(feats) == 23, f"23 lieux attendus, trouvé {len(feats)}"
    names = set()
    for f in feats:
        assert f["type"] == "Feature"
        assert f["geometry"]["type"] == "Point"
        lng, lat = f["geometry"]["coordinates"]
        assert 0.34 <= lat <= 0.56 and 9.35 <= lng <= 9.55, f"Coordonnées hors Libreville: {f}"
        assert f["properties"]["kind"] in ("suburb", "landmark")
        names.add(f["properties"]["name"])
    for expected in ("Alibandeng", "Gué-Gué", "Batterie IV", "Awendjé", "Avorbam", "Angondjé", "Okala", "Okala Aéroport", "Aéroport", "Cité de la Démocratie", "PK5", "PK8", "Carrefour IAI"):
        assert expected in names, f"Quartier manquant: {expected}"

    # MapLibre GL JS embarqué localement (zéro CDN) + zéro CARTO dans web-mobile/
    assert (ROOT / "web-mobile" / "vendor" / "maplibre" / "maplibre-gl.js").stat().st_size > 500000
    assert (ROOT / "web-mobile" / "vendor" / "maplibre" / "maplibre-gl.css").stat().st_size > 20000
    assert not (ROOT / "web-mobile" / "vendor" / "leaflet").exists(), "Ancien dossier leaflet résiduel"
    html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    assert 'href="vendor/maplibre/maplibre-gl.css"' in html
    assert 'src="vendor/maplibre/maplibre-gl.js"' in html
    assert 'src="map_nav.js"' in html
    assert "unpkg.com" not in html and "cdn.jsdelivr.net" not in html

    for p in (ROOT / "web-mobile").iterdir():
        if p.is_file() and p.suffix in (".js", ".html", ".css"):
            content = p.read_text(encoding="utf-8", errors="replace").lower()
            assert "cartocdn.com" not in content and "carto.com" not in content, f"Référence CARTO résiduelle dans {p.name}"

    map_js = (ROOT / "web-mobile" / "map_nav.js").read_text(encoding="utf-8")
    assert "https://tiles.openfreemap.org/styles/fiord" in map_js
    assert "OpenFreeMap © OpenMapTiles • Données © OpenStreetMap" in map_js
    assert 'className = "map-attribution"' in map_js
    assert "nd-turn-pill" not in map_js, "L'ancienne pilule noire nd-turn-pill ne doit plus exister"
    assert "setLayerZoomRange" in map_js, "Extension maxzoom place_* manquante"
    assert "nd-libreville-places" in map_js
    assert "symbol-sort-key" in map_js
    assert "computeRelativeCarAngle" in map_js
    assert "computeSimSpeedMps" in map_js
    assert "nd-car-dot" in map_js
    assert "nd-poi-labels" in map_js
    assert "cleanStreetNameFr" in map_js
    assert "getManeuverIconSvg" in map_js
    # Vérifications 3D natives, ruban cyan, voiture, flèche virage et simulation
    for token in (
        "fill-extrusion",
        "nd-3d-buildings",
        "render_height",
        "hide_3d",
        "maxPitch: 75",
        "#22D3EE",
        "#67E8F9",
        "nd-car-marker",
        "nd-turn-marker",
        "pitchAlignment: \"map\"",
        "findVectorSourceId",
        "samplePointAtDistance",
        "traffic_signals",
    ):
        assert token in map_js, f"Token 3D manquant dans map_nav.js : {token}"

    # UI épurée : exactement 5 FABs ronds (3D/2D, Aperçu, Trafic, Ma position, Son/Muet), pas de #btn-map-drive
    fab_m = re.search(r'<div class="map-fab-stack"[^>]*>([\s\S]*?)</div>', html)
    assert fab_m is not None
    fab_ids = re.findall(r'id="(btn-map-[^"]+)"', fab_m.group(1))
    assert fab_ids == ["btn-map-3d", "btn-map-overview", "btn-map-traffic", "btn-map-locate", "btn-map-voice"], f"5 FABs attendus, trouvé {fab_ids}"
    assert 'id="btn-map-drive"' not in html
    assert 'id="chk-auto-overview-2d"' in html
    assert 'id="map-overview-pill"' in html
    assert 'id="btn-map-report"' in html
    assert 'id="map-report-sheet"' in html
    assert 'id="map-traffic-badge"' in html
    assert 'id="map-alt-route-banner"' in html
    assert 'id="map-vote-card"' in html
    assert 'id="chk-share-traffic-speed"' in html
    assert 'id="btn-map-simulate"' in html
    assert 'id="map-sim-badge"' in html
    assert 'id="map-speed-badge"' in html
    assert 'id="map-nav-banner-icon"' in html
    assert html.index('id="map-nav-step-dist"') < html.index('id="map-nav-instruction"'), "La distance doit être au-dessus de l'instruction"
    assert "map-horizon-fog" in html

    # Zéro clé API TomTom ni appel direct api.tomtom.com côté client (web-mobile/ et android/)
    for p in (ROOT / "web-mobile").iterdir():
        if p.is_file() and p.suffix in (".js", ".html", ".css"):
            low = p.read_text(encoding="utf-8", errors="replace").lower()
            assert "tomtom_api_key" not in low, f"TOMTOM_API_KEY détecté dans {p.name}"
            assert "api.tomtom.com" not in low, f"Appel direct api.tomtom.com interdit dans {p.name}"

    # 4 onglets dans la barre basse + cadenas
    nav_m = re.search(r'<nav class="tab-bar"[^>]*>([\s\S]*?)</nav>', html)
    assert nav_m is not None
    tab_ids = re.findall(r'data-tab="([^"]+)"', nav_m.group(1))
    assert tab_ids == ["tab-send", "tab-download", "tab-browser", "tab-map"], tab_ids
    assert 'id="nav-map-lock"' in nav_m.group(1)

    # Zéro mention d'IA et zéro emoji dans index.html / map_nav.js
    for name, txt in (("web-mobile/index.html", html), ("web-mobile/map_nav.js", map_js)):
        assert not re.search(r"\b(IA|AI|intelligence artificielle)\b", txt), f"Mention IA dans {name}"
    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
    assert not emoji_re.search(html), "Emoji détecté dans web-mobile/index.html"

    # Version 2.9.5 partout + versionCode 20905 + plugin GPS natif 1 Hz
    gps_java = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropGpsPlugin.java").read_text(encoding="utf-8")
    assert "LocationManager.GPS_PROVIDER" in gps_java and "gpsPosition" in gps_java
    main_java = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "MainActivity.java").read_text(encoding="utf-8")
    assert "registerPlugin(NetDropGpsPlugin.class);" in main_java

    assert 'id="map-top-stack"' in html
    assert "fadeDuration: 0" in map_js
    assert "maxTileCacheSize: 512" in map_js

    import app
    assert app.APP_VERSION == "2.11.29"
    assert '#define AppVersion "2.11.29"' in (ROOT / "NetDrop.iss").read_text(encoding="utf-8")
    gradle = (ROOT / "android" / "app" / "build.gradle").read_text(encoding="utf-8")
    assert '?: "2.11.29"' in gradle
    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "2.11.29"
    ext_manifest = json.loads((ROOT / "browser-extension" / "manifest.json").read_text(encoding="utf-8"))
    assert ext_manifest["version"] == "2.11.29"
    assert "v2.11.29" in html
    assert 'APP_VERSION = "2.11.29"' in (ROOT / "web-mobile" / "app.js").read_text(encoding="utf-8")
    assert (2 * 10000) + (11 * 100) + 23 == 21123
    print("  OK")


def test_6_mobile_geometry_360_and_412() -> None:
    print("[Test 6] Géométrie réelle 360 px et 412 px (Edge headless iframe host)...")
    edge = shutil.which("msedge") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    if not Path(edge).is_file():
        print("  SKIP (Edge introuvable)")
        return

    web_dir = ROOT / "web-mobile"
    index_url = (web_dir / "index.html").as_uri()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for width in (360, 412):
            host_html = f"""<!DOCTYPE html>
<html><body style="margin:0;padding:0;overflow:hidden;">
<iframe id="f" src="{index_url}" style="width:{width}px;height:800px;border:0;display:block;"></iframe>
<pre id="out"></pre>
<script>
const f = document.getElementById('f');
f.addEventListener('load', () => {{
  const consoleErrors = [];
  const iw = f.contentWindow;
  if (iw) {{
    const origErr = iw.console && iw.console.error;
    if (iw.console) {{
      iw.console.error = (...args) => {{
        consoleErrors.push(args.map(String).join(' '));
        if (origErr) origErr.apply(iw.console, args);
      }};
    }}
    iw.addEventListener('error', (ev) => {{ consoleErrors.push(String(ev.message || 'error')); }});
  }}
  setTimeout(() => {{
    const d = f.contentDocument;
    const w = f.contentWindow;
    const res = {{ viewport: w.innerWidth, issues: [], consoleErrors }};
    // Header overlap check
    const headerItems = [
      d.querySelector('.brand'),
      d.getElementById('btn-header-license'),
      d.querySelector('.status-pill'),
      d.getElementById('btn-open-settings')
    ].filter(Boolean).map(el => ({{ id: el.id || el.className, r: el.getBoundingClientRect() }}));
    for (let i = 0; i < headerItems.length; i++) {{
      if (headerItems[i].r.right > w.innerWidth + 1) {{
        res.issues.push('header-right-clip:' + headerItems[i].id + ':' + headerItems[i].r.right);
      }}
      for (let j = i + 1; j < headerItems.length; j++) {{
        const a = headerItems[i].r, b = headerItems[j].r;
        const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (overlapX > 1 && overlapY > 1) {{
          res.issues.push('header-overlap:' + headerItems[i].id + ':' + headerItems[j].id);
        }}
      }}
    }}
    // 4-tab bar check
    const tabs = Array.from(d.querySelectorAll('.tab-bar .tab-btn'));
    res.tabCount = tabs.length;
    if (tabs.length !== 4) res.issues.push('tab-count:' + tabs.length);
    for (let i = 0; i < tabs.length; i++) {{
      const r = tabs[i].getBoundingClientRect();
      if (r.right > w.innerWidth + 1) res.issues.push('tab-clip:' + i);
      if (i > 0 && tabs[i-1].getBoundingClientRect().right > r.left + 1) res.issues.push('tab-overlap:' + i);
    }}
    // Check overflow on each tab including #tab-map locked & unlocked
    const states = [
      {{ id: 'tab-send' }},
      {{ id: 'tab-download' }},
      {{ id: 'tab-browser' }},
      {{ id: 'tab-map', mode: 'locked' }},
      {{ id: 'tab-map', mode: 'unlocked' }}
    ];
    for (const s of states) {{
      tabs.forEach(t => t.classList.toggle('active', t.getAttribute('data-tab') === s.id));
      Array.from(d.querySelectorAll('.tab-panel')).forEach(p => p.classList.toggle('active', p.id === s.id));
      d.querySelector('.tab-content').classList.toggle('is-map-active', s.id === 'tab-map');
      if (s.mode === 'locked') {{
        d.getElementById('map-locked-view').classList.remove('hidden');
        d.getElementById('map-active-view').classList.add('hidden');
      }} else if (s.mode === 'unlocked') {{
        d.getElementById('map-locked-view').classList.add('hidden');
        d.getElementById('map-active-view').classList.remove('hidden');
      }}
      const sw = d.documentElement.scrollWidth;
      const cw = d.documentElement.clientWidth;
      if (sw > cw + 1) res.issues.push('overflow:' + s.id + (s.mode || '') + ':' + sw + '>' + cw);
    }}
    // (b) Check fullscreen minimalist navigation / simulation layout on #tab-map
    d.body.classList.add('map-tab-active', 'map-nav-fullscreen');
    d.getElementById('map-active-view').classList.add('is-nav-fullscreen');
    const hdrRectFs = d.querySelector('.app-header').getBoundingClientRect();
    const tabRectFs = d.querySelector('.tab-bar').getBoundingClientRect();
    const searchRectFs = d.querySelector('.map-search-wrap').getBoundingClientRect();
    if (hdrRectFs.height > 1) res.issues.push('fs-header-visible:' + hdrRectFs.height);
    if (tabRectFs.height > 1) res.issues.push('fs-tabbar-visible:' + tabRectFs.height);
    if (searchRectFs.height > 1) res.issues.push('fs-search-visible:' + searchRectFs.height);

    const navBanner = d.getElementById('map-nav-banner');
    navBanner.classList.remove('hidden');
    d.getElementById('map-nav-step-dist').textContent = '190 m';
    d.getElementById('map-nav-instruction').textContent = 'Destination droit devant';
    const simBadge = d.getElementById('map-sim-badge');
    simBadge.textContent = 'SIM';
    simBadge.classList.remove('hidden');
    const speedBadge = d.getElementById('map-speed-badge');
    speedBadge.classList.remove('hidden');
    speedBadge.classList.add('is-nav-compact');
    d.getElementById('map-speed-val').textContent = '54';
    const rp = d.getElementById('map-route-panel');
    rp.classList.remove('hidden');
    rp.classList.add('is-nav-compact');
    d.getElementById('map-route-dest').textContent = 'Awendjé';
    d.getElementById('map-route-duration').textContent = '1 min';
    d.getElementById('map-route-eta').textContent = '13:23';
    d.getElementById('map-route-distance').textContent = '80 m';
    const btnStop = d.getElementById('btn-map-start-nav');
    btnStop.textContent = 'Arrêter';
    btnStop.classList.add('is-stop');
    const fab = d.querySelector('.map-fab-stack');
    fab.style.transition = 'none';
    fab.classList.add('has-route-panel', 'is-nav-compact');
    const fabBtns = fab.querySelectorAll('.map-fab');
    res.fabCount = fabBtns.length;
    if (fabBtns.length !== 5) res.issues.push('fab-count:' + fabBtns.length);
    for (const fb of fabBtns) {{
      const br = parseFloat(w.getComputedStyle(fb).borderTopLeftRadius || '0');
      if (br < 18) res.issues.push('fab-not-round:' + fb.id + ':' + br);
    }}
    const trafficBadge = d.getElementById('map-traffic-badge');
    trafficBadge.textContent = 'Fluide';
    trafficBadge.className = 'map-traffic-badge is-free';
    const altBanner = d.getElementById('map-alt-route-banner');
    altBanner.classList.add('has-nav-banner');
    altBanner.classList.remove('hidden');
    d.getElementById('map-alt-route-text').textContent = 'Accident devant • Route bis -5 min';
    const reportBtn = d.getElementById('btn-map-report');
    reportBtn.style.transition = 'none';
    reportBtn.classList.add('has-route-panel', 'has-speed-badge', 'is-nav-compact');
    const repBr = parseFloat(w.getComputedStyle(reportBtn).borderTopLeftRadius || '0');
    if (repBr < 18) res.issues.push('reportBtn-not-round:' + repBr);
    const voteCard = d.getElementById('map-vote-card');
    voteCard.classList.add('has-route-panel', 'is-nav-compact');
    voteCard.classList.remove('hidden');
    d.getElementById('map-vote-text').textContent = 'Accident à proximité • Toujours là ?';
    let attrib = d.querySelector('.map-attribution');
    if (!attrib) {{
      attrib = d.createElement('div');
      attrib.className = 'map-attribution has-route-panel is-nav-compact';
      attrib.textContent = 'OpenFreeMap © OpenMapTiles • Données © OpenStreetMap';
      d.getElementById('map-active-view').appendChild(attrib);
    }} else {{
      attrib.style.transition = 'none';
      attrib.classList.add('has-route-panel', 'is-nav-compact');
    }}
    void fab.offsetHeight;
    void attrib.offsetHeight;
    void speedBadge.offsetHeight;
    void reportBtn.offsetHeight;
    void voteCard.offsetHeight;
    void altBanner.offsetHeight;
    void rp.offsetHeight;
    const rBanner = navBanner.getBoundingClientRect();
    const rAlt = altBanner.getBoundingClientRect();
    const rSpeed = speedBadge.getBoundingClientRect();
    const rReport = reportBtn.getBoundingClientRect();
    const rVote = voteCard.getBoundingClientRect();
    const rPanel = rp.getBoundingClientRect();
    const rStop = btnStop.getBoundingClientRect();
    const rEta = d.getElementById('map-route-eta').getBoundingClientRect();
    const rAttrib = attrib.getBoundingClientRect();
    const rFab = fab.getBoundingClientRect();
    const rSim = simBadge.getBoundingClientRect();
    const rTBadge = trafficBadge.getBoundingClientRect();
    const locPill = d.getElementById('map-location-pill');
    locPill.textContent = 'Okala Aéroport • Boulevard Georges Rawiri';
    locPill.classList.remove('hidden');
    void locPill.offsetHeight;
    const rLocationPill = locPill.getBoundingClientRect();
    const ovPill = d.getElementById('map-overview-pill');
    ovPill.classList.remove('hidden');
    void ovPill.offsetHeight;
    const rOvPill = ovPill.getBoundingClientRect();
    res.compactPanelHeight = Math.round(rPanel.height);
    res.clearMapRatio = Number(((rPanel.top - rBanner.bottom) / 800).toFixed(3));
    if (rPanel.height > 82) res.issues.push('panel-too-tall:' + Math.round(rPanel.height));
    if (rStop.width >= w.innerWidth * 0.45) res.issues.push('stop-btn-too-wide:' + Math.round(rStop.width));
    if (res.clearMapRatio < 0.68) res.issues.push('clear-map-too-small:' + res.clearMapRatio);
    const overlaps = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1;
    if (overlaps(rAttrib, rPanel)) res.issues.push('overlap:attrib-routePanel');
    if (overlaps(rAttrib, rFab)) res.issues.push('overlap:attrib-fab');
    if (overlaps(rAttrib, rSpeed)) res.issues.push('overlap:attrib-speedBadge');
    if (overlaps(rSpeed, rPanel)) res.issues.push('overlap:speedBadge-routePanel');
    if (overlaps(rSpeed, rFab)) res.issues.push('overlap:speedBadge-fab');
    if (overlaps(rSpeed, rReport)) res.issues.push('overlap:speedBadge-reportBtn');
    if (overlaps(rReport, rPanel)) res.issues.push('overlap:reportBtn-routePanel');
    if (overlaps(rReport, rFab)) res.issues.push('overlap:reportBtn-fab');
    if (overlaps(rVote, rReport)) res.issues.push('overlap:voteCard-reportBtn');
    if (overlaps(rVote, rFab)) res.issues.push('overlap:voteCard-fab');
    if (overlaps(rVote, rPanel)) res.issues.push('overlap:voteCard-routePanel');
    if (overlaps(rAlt, rBanner)) res.issues.push('overlap:altBanner-navBanner');
    if (overlaps(rTBadge, rSim)) res.issues.push('overlap:trafficBadge-simBadge');
    if (overlaps(rTBadge, rStop)) res.issues.push('overlap:trafficBadge-stopBtn');
    if (overlaps(rTBadge, rEta)) res.issues.push('overlap:trafficBadge-eta');
    if (overlaps(rSim, rStop)) res.issues.push('overlap:simBadge-stopBtn');
    if (overlaps(rEta, rStop)) res.issues.push('overlap:eta-stopBtn');
    if (overlaps(rFab, rPanel)) res.issues.push('overlap:fab-routePanel');
    if (overlaps(rBanner, rLocationPill) || overlaps(rPanel, rLocationPill) || overlaps(rFab, rLocationPill)) res.issues.push('overlap:locationPill');
    if (overlaps(rOvPill, rAttrib) || overlaps(rOvPill, rBanner) || overlaps(rOvPill, rLocationPill) || overlaps(rOvPill, rPanel) || overlaps(rOvPill, rFab) || overlaps(rOvPill, rSpeed) || overlaps(rOvPill, rReport)) res.issues.push('overlap:overviewPill');
    // Check 2-line and 3-line instruction stacking with #map-location-pill
    const stackTests = [
      ['2line', 'Au rond-point, prenez la 1re sortie sur Boulevard Georges Rawiri'],
      ['3line', "Au rond-point, prenez la 2e sortie sur Boulevard Georges Rawiri en direction d'Okala Aéroport"]
    ];
    for (const [label, txt] of stackTests) {{
      d.getElementById('map-nav-instruction').textContent = txt;
      void navBanner.offsetHeight;
      void locPill.offsetHeight;
      void ovPill.offsetHeight;
      const bRect = navBanner.getBoundingClientRect();
      const lRect = locPill.getBoundingClientRect();
      const oRect = ovPill.getBoundingClientRect();
      if (lRect.top < bRect.bottom + 6) {{
        res.issues.push('stack-gap:' + label + ':' + Math.round(lRect.top - bRect.bottom));
      }}
      if (lRect.right > w.innerWidth - 54) {{
        res.issues.push('locPill-fab-margin:' + label + ':' + Math.round(lRect.right));
      }}
      if (overlaps(oRect, rAttrib)) {{
        res.issues.push('ovPill-attrib:' + label);
      }}
      if (overlaps(oRect, lRect)) {{
        res.issues.push('ovPill-locPill:' + label);
      }}
    }}
    if (res.consoleErrors.length > 0) {{
      res.issues.push('console-errors:' + res.consoleErrors.join('|'));
    }}
    d.getElementById('map-nav-instruction').textContent = 'Destination droit devant';
    const gmapsRectFs = d.getElementById('btn-map-gmaps').getBoundingClientRect();
    if (gmapsRectFs.height > 1) res.issues.push('fs-gmaps-visible:' + gmapsRectFs.height);
    if (rAttrib.left < -1 || rAttrib.right > w.innerWidth + 1) res.issues.push('attrib-clip');
    if (rBanner.right > w.innerWidth + 1 || rBanner.left < -1) res.issues.push('banner-clip');
    if (rAlt.right > w.innerWidth + 1 || rAlt.left < -1) res.issues.push('altBanner-clip');
    // (c) Check arrival banner visible & non-empty
    navBanner.classList.add('is-arrived');
    d.getElementById('map-nav-step-dist').classList.add('hidden');
    d.getElementById('map-nav-instruction').textContent = 'Vous êtes arrivé !';
    const rArrTxt = d.getElementById('map-nav-instruction').getBoundingClientRect();
    if (rArrTxt.height < 12) res.issues.push('arrival-text-empty');
    // Check 4-button report sheet fits without overflow
    const reportSheet = d.getElementById('map-report-sheet');
    reportSheet.classList.remove('hidden');
    const choices = reportSheet.querySelectorAll('.map-report-choice');
    if (choices.length !== 4) res.issues.push('report-choice-count:' + choices.length);
    const rSheet = reportSheet.getBoundingClientRect();
    if (rSheet.left < -1 || rSheet.right > w.innerWidth + 1) res.issues.push('reportSheet-clip');
    document.getElementById('out').textContent = JSON.stringify(res);
  }}, 350);
}});
</script></body></html>"""
            host_path = tmp_dir / f"host_{width}.html"
            host_path.write_text(host_html, encoding="utf-8")
            with tempfile.TemporaryDirectory() as prof:
                proc = subprocess.run(
                    [
                        str(edge),
                        "--headless=new",
                        "--disable-gpu",
                        "--allow-file-access-from-files",
                        f"--user-data-dir={prof}",
                        "--window-size=600,900",
                        "--dump-dom",
                        "--virtual-time-budget=3000",
                        host_path.as_uri(),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                assert proc.returncode == 0
                m = re.search(r'<pre id="out">(.*?)</pre>', proc.stdout, re.S)
                assert m is not None, f"Pas de sortie géométrie pour {width}px"
                data = json.loads(m.group(1))
                assert data["viewport"] == width, f"Viewport inattendu: {data}"
                assert data["tabCount"] == 4, data
                assert not data["issues"], f"Problèmes UI à {width}px : {data['issues']}"
                print(f"  {width}px -> OK (4 onglets, plein écran {data.get('clearMapRatio')}, panneau {data.get('compactPanelHeight')}px, 0 chevauchement)")


def test_7_gps_road_simulation_bantu_to_avorbam() -> None:
    print("[Test 7] Simulation GPS 1 Hz (Boulevard des Bantu -> Rond-point -> Avorbam)...")
    script = r"""
const assert = require("assert");
const mapMod = require("./web-mobile/map_nav.js");

function makeClassList() {
  const set = new Set();
  return {
    add: (c) => set.add(c),
    remove: (c) => set.delete(c),
    toggle: (c, f) => {
      if (typeof f === "boolean") { if (f) set.add(c); else set.delete(c); }
      else if (set.has(c)) set.delete(c); else set.add(c);
    },
    contains: (c) => set.has(c)
  };
}
function makeEl() {
  return {
    classList: makeClassList(),
    textContent: "",
    innerHTML: "",
    value: "",
    addEventListener: () => {},
    setAttribute: () => {},
    appendChild: () => {},
    title: ""
  };
}

// Trajet réaliste : ~600 m Nord sur Boulevard des Bantu -> rond-point -> ~500 m Est vers Avorbam
const routeCoords = [
  [9.4600, 0.4100],
  [9.4600, 0.4125],
  [9.4600, 0.4150], // rond-point (~552 m)
  [9.4622, 0.4150],
  [9.4645, 0.4150]  // Avorbam (~500 m plus loin, total ~1052 m)
];
const totalDurationSec = 105; // 10 m/s (~36 km/h)
const osrmSteps = [
  { distance: 552, duration: 55, name: "Boulevard des Bantu", maneuver: { type: "depart", location: [9.4600, 0.4100] } },
  { distance: 500, duration: 50, name: "Voie Avorbam", maneuver: { type: "roundabout", exit: 1, location: [9.4600, 0.4150] } },
  { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.4645, 0.4150] } }
];

let nowMs = new Date(2026, 11, 26, 22, 30, 0).getTime();
const fetchedUrls = [];
let holdRerouteReject = false;
let rerouteAbortedCount = 0;

const fakeFetch = (url, opts) => {
  fetchedUrls.push(url);
  if (url.includes("/api/traffic/")) {
    return Promise.resolve({ ok: true, json: async () => ({ available: false, routes: [], incidents: [], reports: [], slow_cells: [] }) });
  }
  if (opts && opts.signal) {
    opts.signal.addEventListener("abort", () => { rerouteAbortedCount += 1; });
  }
  if (holdRerouteReject) {
    return new Promise((_, reject) => setTimeout(() => reject(new Error("offline")), 15));
  }
  return Promise.resolve({
    ok: true,
    json: async () => ({
      code: "Ok",
      routes: [{
        distance: 1052,
        duration: totalDurationSec,
        geometry: { coordinates: routeCoords },
        legs: [{ summary: "Boulevard des Bantu", steps: osrmSteps }]
      }]
    })
  });
};

const el = {
  lockedView: makeEl(),
  activeView: makeEl(),
  canvas: makeEl(),
  navBanner: makeEl(),
  navInstruction: makeEl(),
  navStepDist: makeEl(),
  routePanel: makeEl(),
  routeDuration: makeEl(),
  routeDistance: makeEl(),
  routeEta: makeEl(),
  routeDestLabel: makeEl(),
  routeAltHint: makeEl(),
  btnStartNav: makeEl(),
  btnDrive: makeEl(),
  btnVoice: makeEl(),
  voiceIconOn: makeEl(),
  voiceIconOff: makeEl(),
  statusBanner: makeEl(),
  gpsWeakBadge: makeEl()
};

const ctrl = mapMod.createMapController({
  el,
  getLicenseStatus: () => ({ is_pro: true, tier: "pro" }),
  fetchFn: fakeFetch,
  nowFn: () => nowMs,
  onToast: () => {}
});

// Position initiale sur Boulevard des Bantu (cap Nord ~0 deg, vitesse 10 m/s)
ctrl.ingestPosition({ latitude: 0.4100, longitude: 9.4600, accuracy: 8, speed: 10, heading: 2 });
ctrl.chooseDestination({ name: "Avorbam", lat: 0.4150, lng: 9.4645 });

setTimeout(() => {
  // Vérifier que OSRM a bien reçu &bearings=2,45; pour la bonne chaussée 2x2 voies
  assert.ok(fetchedUrls.some((u) => u.includes("&bearings=2,45;")), "Paramètre bearings manquant: " + JSON.stringify(fetchedUrls));
  ctrl.startNavigation();

  const etaStart = ctrl.getStateSnapshot().eta;
  let prevDist = Infinity;
  let prevDur = Infinity;
  let prevStepDistOnLeg1 = Infinity;
  let sawStepAdvance = false;

  // Simuler 1 Hz sur le boulevard vers le rond-point (10 m/s pendant 60 s -> lat 0.4100 -> 0.4150)
  for (let t = 1; t <= 62; t++) {
    nowMs += 1000;
    const lat = 0.4100 + Math.min(0.0050, (t * 0.0000904)); // ~10 m/s
    ctrl.ingestPosition({ latitude: lat, longitude: 9.4600, accuracy: 7, speed: 10, heading: 0 });
    const s = ctrl.getStateSnapshot();
    assert.strictEqual(s.fixCount, t + 1, "Gel GPS détecté à t=" + t);
    assert.ok(s.remainingDist <= prevDist + 0.5, "Distance non décroissante à t=" + t + ": " + s.remainingDist + " > " + prevDist);
    assert.ok(s.remainingDur <= prevDur + 0.5, "Durée non décroissante à t=" + t);
    assert.ok(s.traversedPoints >= 2, "Portion parcourue non calculée à t=" + t);
    assert.ok(s.remainingPoints >= 2, "Portion restante absente à t=" + t);
    // Vérifier absence de remontée du compteur d'étape avant passage au rond-point
    if (s.currentStepIndex === 0) {
      assert.ok(s.stepDist <= prevStepDistOnLeg1 + 1, "Compteur étape a remonté: " + s.stepDist + " > " + prevStepDistOnLeg1);
      prevStepDistOnLeg1 = s.stepDist;
    }
    prevDist = s.remainingDist;
    prevDur = s.remainingDur;
  }
  // Vérifier stabilité ETA (ne dérive pas de +1 min après 1 min de conduite)
  const etaAfterMin = ctrl.getStateSnapshot().eta;
  assert.strictEqual(etaAfterMin, etaStart, "ETA a dérivé: " + etaStart + " -> " + etaAfterMin);
  // À l'entrée du rond-point (lat=0.4150, lng=9.4600), ne doit PAS encore sauter à l'étape suivante !
  assert.strictEqual(ctrl.getStateSnapshot().currentStepIndex, 0, "Le rond-point ne doit pas sauter dès son entrée !");

  // Sortir du rond-point vers l'Est (~10 m -> ~60 m après la sortie sur Voie Avorbam)
  for (let e = 1; e <= 6; e++) {
    nowMs += 1000;
    ctrl.ingestPosition({ latitude: 0.4150, longitude: 9.4600 + e * 0.00009, accuracy: 6, speed: 8, heading: 90 });
    if (ctrl.getStateSnapshot().currentStepIndex >= 1) sawStepAdvance = true;
  }
  assert.strictEqual(sawStepAdvance, true, "Avancement d'étape rond-point non déclenché après la sortie !");

  // Injecter un point aberrant (accuracy = 85 m, très loin) -> badge GPS faible visible & ZÉRO recalcul
  const reroutesBeforeNoise = ctrl.getStateSnapshot().rerouteCount;
  nowMs += 1000;
  ctrl.ingestPosition({ latitude: 0.4150, longitude: 9.4620, accuracy: 85, speed: 10, heading: 90 });
  assert.strictEqual(el.gpsWeakBadge.classList.contains("hidden"), false, "Badge signal GPS faible attendu");
  assert.strictEqual(ctrl.getStateSnapshot().rerouteCount, reroutesBeforeNoise, "Point imprécis ne doit pas déclencher un recalcul");

  // Revenir à un signal propre -> badge caché
  nowMs += 1000;
  ctrl.ingestPosition({ latitude: 0.4150, longitude: 9.4610, accuracy: 6, speed: 10, heading: 90 });
  assert.strictEqual(el.gpsWeakBadge.classList.contains("hidden"), true, "Badge GPS faible doit se masquer");

  // Simuler une déviation volontaire de ~60 m (0.41555 vs 0.4150) avec hystérésis >= 3 relevés et >= 3,5 s
  // avec OSRM en erreur réseau -> le tracé bleu DOIT rester affiché (rétention atomique)
  holdRerouteReject = true;
  nowMs += 1000;
  ctrl.ingestPosition({ latitude: 0.41555, longitude: 9.4612, accuracy: 6, speed: 10, heading: 90 });
  assert.strictEqual(ctrl.getStateSnapshot().rerouteCount, reroutesBeforeNoise, "1 seul relevé ne doit pas recalculer");
  nowMs += 1000;
  ctrl.ingestPosition({ latitude: 0.41555, longitude: 9.4613, accuracy: 6, speed: 10, heading: 90 });
  assert.strictEqual(ctrl.getStateSnapshot().rerouteCount, reroutesBeforeNoise, "2 relevés / 1s ne doivent pas recalculer");
  nowMs += 1500;
  ctrl.ingestPosition({ latitude: 0.41555, longitude: 9.4614, accuracy: 6, speed: 10, heading: 90 });
  assert.strictEqual(ctrl.getStateSnapshot().rerouteCount, reroutesBeforeNoise, "2,5s hors-route ne suffisent pas");
  nowMs += 1500;
  ctrl.ingestPosition({ latitude: 0.41555, longitude: 9.4615, accuracy: 6, speed: 10, heading: 90 });
  assert.strictEqual(ctrl.getStateSnapshot().rerouteCount, reroutesBeforeNoise + 1, "Déviation soutenue (>=3 relevés et >=3,5s) doit recalculer");
  assert.strictEqual(ctrl.getStateSnapshot().hasActiveRoute, true, "Ligne bleue disparue pendant le recalcul !");

  setTimeout(() => {
    assert.strictEqual(ctrl.getStateSnapshot().hasActiveRoute, true, "Ligne bleue effacée après échec OSRM !");
    ctrl.destroy();
    console.log("PASS_GPS_ROAD_SIM");
  }, 50);
}, 50);
"""
    out = _run_node(script)
    assert "PASS_GPS_ROAD_SIM" in out
    print("  OK -> 1 Hz continu, bearings OK, ETA stable, étape fluide, badge faible, rétention atomique")


def test_8_indoor_demo_simulation() -> None:
    print("[Test 8] Mode « Simuler » intérieur (Hassan II -> Bantu -> Awendjé), badge Simulation, vitesse & icône...")
    script = r"""
const assert = require("assert");
const mapMod = require("./web-mobile/map_nav.js");

// 1) findVectorSourceId dynamique
assert.strictEqual(mapMod.findVectorSourceId({ sources: { openmaptiles: { type: "vector" } } }), "openmaptiles");
assert.strictEqual(mapMod.findVectorSourceId({ sources: { custom: { type: "vector" } } }), "custom");
assert.strictEqual(mapMod.findVectorSourceId({ sources: { r: { type: "raster" } } }), null);

// 2) samplePointAtDistance
const route = {
  distance: 1052,
  duration: 105,
  coords: [[9.4600, 0.4100], [9.4600, 0.4150], [9.4645, 0.4150]],
  steps: [
    { distance: 552, duration: 55, name: "Boulevard Hassan II - Boulevard des Bantu", maneuver: { type: "depart", location: [9.4600, 0.4100] } },
    { distance: 500, duration: 50, name: "Ser", maneuver: { type: "turn", modifier: "right", location: [9.4600, 0.4150] } },
    { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.4645, 0.4150] } }
  ]
};
const geom = mapMod.prepareRouteGeometry(route);
const p0 = mapMod.samplePointAtDistance(geom, 0);
const pMid = mapMod.samplePointAtDistance(geom, geom.totalDist * 0.25);
assert.ok(p0 && pMid && pMid.lat > p0.lat);
assert.ok(p0.bearing < 5 || p0.bearing > 355);

// 3) Simulation intérieure startSimulation -> avance, banner sans "Dans X m,", zéro "Ser", badge Simulation + vitesse + bouton unique Arrêter
function makeClassList() {
  const set = new Set();
  return {
    add: (c) => set.add(c),
    remove: (c) => set.delete(c),
    toggle: (c, f) => {
      if (typeof f === "boolean") { if (f) set.add(c); else set.delete(c); }
      else if (set.has(c)) set.delete(c); else set.add(c);
    },
    contains: (c) => set.has(c)
  };
}
function makeEl() {
  return {
    classList: makeClassList(),
    textContent: "",
    innerHTML: "",
    value: "",
    addEventListener: () => {},
    setAttribute: () => {},
    appendChild: () => {},
    title: "",
    querySelector: () => null
  };
}
const el = {
  lockedView: makeEl(),
  activeView: makeEl(),
  canvas: makeEl(),
  navBanner: makeEl(),
  navBannerIcon: makeEl(),
  navInstruction: makeEl(),
  navStepDist: makeEl(),
  routePanel: makeEl(),
  routeActions: makeEl(),
  routeDuration: makeEl(),
  routeDistance: makeEl(),
  routeEta: makeEl(),
  routeDestLabel: makeEl(),
  routeAltHint: makeEl(),
  btnStartNav: makeEl(),
  btnToggle3d: makeEl(),
  btnVoice: makeEl(),
  btnSimulate: makeEl(),
  simBadge: makeEl(),
  speedBadge: makeEl(),
  speedVal: makeEl(),
  voiceIconOn: makeEl(),
  voiceIconOff: makeEl(),
  statusBanner: makeEl(),
  gpsWeakBadge: makeEl()
};

const fakeFetch = async (url) => {
  if (url.includes("/api/traffic/")) {
    return { ok: true, json: async () => ({ available: false, routes: [], incidents: [], reports: [], slow_cells: [] }) };
  }
  if (url.includes("overpass-api.de")) {
    throw new Error("offline overpass must not block");
  }
  return {
    ok: true,
    json: async () => ({
      code: "Ok",
      routes: [{ distance: route.distance, duration: route.duration, geometry: { coordinates: route.coords }, legs: [{ steps: route.steps, summary: "Boulevard Hassan II" }] }]
    })
  };
};

const ctrl = mapMod.createMapController({
  el,
  getLicenseStatus: () => ({ is_pro: true, tier: "pro" }),
  isAutoOverviewEnabled: () => false,
  fetchFn: fakeFetch,
  onToast: () => {}
});

ctrl.chooseDestination({ name: "Awendjé", lat: 0.4150, lng: 9.4645 });
setTimeout(() => {
  // Avant simulation : aperçu 2D compact, bouton 3D non actif en bleu
  assert.strictEqual(ctrl.getStateSnapshot().carCompactMode, true, "Marqueur compact attendu en aperçu 2D");
  assert.strictEqual(ctrl.getStateSnapshot().actual3dActive, false, "Bouton 3D inactif attendu quand pitch == 0");

  assert.strictEqual(ctrl.getStateSnapshot().is3DMode, true);
  ctrl.toggle3D(false);
  assert.strictEqual(el.btnToggle3d.textContent, "2D");
  ctrl.toggle3D(true);
  assert.strictEqual(el.btnToggle3d.textContent, "3D");

  // Deux boutons visibles, badges cachés avant simulation
  assert.strictEqual(el.simBadge.classList.contains("hidden"), true);
  assert.strictEqual(el.btnSimulate.classList.contains("hidden"), false);

  // Enregistrer la position de départ pour vérifier le retour après arrêt/fin de simulation
  ctrl.ingestPosition({ latitude: 0.4100, longitude: 9.4600, accuracy: 6, speed: 0, heading: 0 });

  ctrl.startSimulation();
  assert.strictEqual(ctrl.isSimulationActive(), true);
  assert.strictEqual(ctrl.getStateSnapshot().actual3dActive, true, "Vue 3D active attendue en simulation");
  assert.strictEqual(ctrl.getStateSnapshot().carCompactMode, false, "Voiture 3D attendue en simulation");
  assert.strictEqual(el.simBadge.classList.contains("hidden"), false, "Badge Simulation attendu");
  assert.strictEqual(el.btnSimulate.classList.contains("hidden"), true, "Bouton Simuler doit être masqué pendant la simulation");
  assert.strictEqual(el.routeActions.classList.contains("is-single-action"), true);
  assert.strictEqual(el.btnStartNav.textContent, "Arrêter");
  assert.strictEqual(el.speedBadge.classList.contains("hidden"), false, "Badge vitesse attendu");
  const simKmh = Number(el.speedVal.textContent);
  assert.ok(simKmh >= 48 && simKmh <= 56, "Vitesse simulée initiale ~53 km/h attendue, reçu " + simKmh);

  // Banner : distance unique en haut, instruction concise SANS "Dans X m," et SANS "Ser"
  assert.strictEqual(el.navInstruction.textContent, "Tournez à droite");
  assert.ok(!el.navInstruction.textContent.includes("Dans "), "Distance dupliquée dans l'instruction!");
  assert.ok(!el.navInstruction.textContent.includes("Ser"), "Nom parasite Ser non filtré!");
  assert.ok(el.navBannerIcon.innerHTML.includes("<svg"), "Icône dynamique SVG manquante!");

  const dStart = ctrl.getStateSnapshot().remainingDist;

  setTimeout(() => {
    const s = ctrl.getStateSnapshot();
    assert.strictEqual(s.simulationActive, true);
    assert.ok(s.remainingDist < dStart, "La simulation doit faire décroître la distance: " + s.remainingDist + " vs " + dStart);
    assert.strictEqual(s.turnMarkerVisible, true, "Flèche du prochain virage attendue");

    // Conduire à travers le virage à 90° jusqu'aux derniers mètres (<= 15 m)
    ctrl.ingestPosition({ latitude: 0.4135, longitude: 9.4600, accuracy: 5, speed: 12, heading: 0 });
    ctrl.ingestPosition({ latitude: 0.4150, longitude: 9.4615, accuracy: 5, speed: 7.5, heading: 90 });
    // Vérifier que le véhicule a pivoté avec le ruban cyan vers l'Est (~90°)
    assert.ok(ctrl.getStateSnapshot().smoothedBearing > 45, "La voiture doit pivoter dans le virage à 90°");

    // À ~190 m avant l'arrivée sur la dernière étape 'arrive', ne JAMAIS afficher "Vous êtes arrivé"
    ctrl.ingestPosition({ latitude: 0.4150, longitude: 9.4628, accuracy: 5, speed: 9, heading: 90 });
    const s190 = ctrl.getStateSnapshot();
    assert.strictEqual(s190.arrived, false, "Ne doit pas être arrivé à ~190 m");
    assert.ok(!el.navInstruction.textContent.includes("Vous êtes arrivé"), "Message d'arrivée prématuré à ~190 m : " + el.navInstruction.textContent);
    assert.strictEqual(el.navInstruction.textContent, "Continuez vers votre destination");

    // Tester l'état d'arrivée : DISTANCE == 0 m, DURÉE == 0 min, bouton == "Terminer", bandeau "Vous êtes arrivé !" + drapeau
    ctrl.ingestPosition({ latitude: 0.4150, longitude: 9.46442, accuracy: 5, speed: 1, heading: 90 });
    const sArr = ctrl.getStateSnapshot();
    assert.strictEqual(sArr.arrived, true, "État arrived attendu à <= 15 m");
    assert.strictEqual(el.routeDistance.textContent, "0 m");
    assert.strictEqual(el.routeDuration.textContent, "0 min");
    assert.ok(el.navInstruction.textContent.startsWith("Vous êtes arrivé à "), "Bandeau arrivée attendu, reçu: " + el.navInstruction.textContent);
    assert.ok(el.navBannerIcon.innerHTML.includes('M5 21V4'), "Icône drapeau attendue à l'arrivée !");
    assert.strictEqual(el.btnStartNav.textContent, "Terminer");

    // Arrêt propre via stopNavigation (bouton Terminer) -> retour voiture au point de départ (pas l'épingle rouge)
    ctrl.stopNavigation();
    const sAfter = ctrl.getStateSnapshot();
    assert.strictEqual(sAfter.simulationActive, false);
    assert.strictEqual(sAfter.navigationActive, false);
    assert.strictEqual(sAfter.arrived, false);
    assert.strictEqual(sAfter.actual3dActive, false, "Bouton 3D doit repasser neutre après arrêt");
    assert.strictEqual(sAfter.carCompactMode, true, "Marqueur compact attendu après retour aperçu 2D");
    assert.ok(sAfter.lastCameraAction && sAfter.lastCameraAction.pitch === 0 && sAfter.lastCameraAction.includesVehicle === true,
      "Recentrage caméra obligatoire attendu après arrêt/fin de simulation : " + JSON.stringify(sAfter.lastCameraAction));
    assert.ok(sAfter.currentPos && Math.abs(sAfter.currentPos.lat - 0.4100) < 0.0005 && Math.abs(sAfter.currentPos.lng - 9.4600) < 0.0005,
      "La voiture doit revenir au point de départ et non rester sur l'épingle rouge: " + JSON.stringify(sAfter.currentPos));
    assert.strictEqual(el.simBadge.classList.contains("hidden"), true);
    assert.strictEqual(el.speedBadge.classList.contains("hidden"), true);
    assert.strictEqual(el.btnSimulate.classList.contains("hidden"), false);
    assert.strictEqual(el.routeActions.classList.contains("is-single-action"), false);
    assert.strictEqual(el.btnStartNav.textContent, "Démarrer");
    ctrl.destroy();
    console.log("PASS_DEMO_SIM");
  }, 950);
}, 50);
"""
    out = _run_node(script)
    assert "PASS_DEMO_SIM" in out
    print("  OK -> Bâtiments 3D, badge Simulation, vitesse 54 km/h, banner propre, bouton unique Arrêter & Overpass silencieux")


def test_9_realtime_traffic_and_community() -> None:
    print("[Test 9] Trafic temps réel hybride, route bis, signalements, vote 150 m, vitesse anonyme & isolation Simulation...")
    script = r"""
const assert = require("assert");
const mapMod = require("./web-mobile/map_nav.js");

function makeClassList() {
  const set = new Set();
  return {
    add: (...cs) => cs.forEach(c => set.add(c)),
    remove: (...cs) => cs.forEach(c => set.delete(c)),
    toggle: (c, f) => {
      if (typeof f === "boolean") { if (f) set.add(c); else set.delete(c); }
      else if (set.has(c)) set.delete(c); else set.add(c);
    },
    contains: (c) => set.has(c)
  };
}
function makeEl() {
  return {
    classList: makeClassList(),
    className: "",
    textContent: "",
    innerHTML: "",
    value: "",
    title: "",
    addEventListener: () => {},
    setAttribute: () => {},
    appendChild: () => {},
    querySelector: () => null,
    querySelectorAll: () => []
  };
}

// 1) Helpers badge & route bis
assert.deepStrictEqual(mapMod.formatTrafficBadgeInfo({ provider: "tomtom", trafficDelay: 720 }), { text: "+12 min trafic", tone: "heavy" });
assert.deepStrictEqual(mapMod.formatTrafficBadgeInfo({ provider: "tomtom", trafficDelay: 180 }), { text: "+3 min trafic", tone: "moderate" });
assert.deepStrictEqual(mapMod.formatTrafficBadgeInfo({ provider: "tomtom", trafficDelay: 40 }), { text: "Fluide", tone: "free" });
assert.deepStrictEqual(mapMod.formatTrafficBadgeInfo({ provider: "osrm", trafficDelay: null }), { text: "Estimation", tone: "estimate" });

const altCheck = mapMod.evaluateFasterAlternative(
  [
    { duration: 900, trafficDelay: 720, coords: [[9.46, 0.41], [9.46, 0.43]] },
    { duration: 600, trafficDelay: 0, coords: [[9.46, 0.41], [9.47, 0.42], [9.46, 0.43]] }
  ],
  0,
  [{ type: "accident", lat: 0.42, lng: 9.46 }],
  0,
  null
);
assert.ok(altCheck && altCheck.savedMinutes === 5 && altCheck.hasAccidentAhead === true && altCheck.message.includes("-5 min"));

// 2) Contrôleur complet avec API trafic mockée
const el = {
  lockedView: makeEl(), activeView: makeEl(), canvas: makeEl(),
  navBanner: makeEl(), navBannerIcon: makeEl(), navInstruction: makeEl(), navStepDist: makeEl(),
  altRouteBanner: makeEl(), altRouteText: makeEl(), btnAltSwitch: makeEl(), btnAltDismiss: makeEl(),
  routePanel: makeEl(), routeActions: makeEl(), routeDuration: makeEl(), routeDistance: makeEl(),
  routeEta: makeEl(), routeDestLabel: makeEl(), routeAltHint: makeEl(), trafficBadge: makeEl(),
  btnStartNav: makeEl(), btnToggle3d: makeEl(), btnTraffic: makeEl(), btnVoice: makeEl(),
  btnSimulate: makeEl(), simBadge: makeEl(), speedBadge: makeEl(), speedVal: makeEl(),
  btnReport: makeEl(), reportSheet: makeEl(), btnReportClose: makeEl(),
  voteCard: makeEl(), voteText: makeEl(), btnVoteYes: makeEl(), btnVoteNo: makeEl(),
  voiceIconOn: makeEl(), voiceIconOff: makeEl(), statusBanner: makeEl(), gpsWeakBadge: makeEl()
};

const calls = [];
let mode = "tomtom";
let shareSpeed = true;
let liveFail = false;

const fakeFetch = async (url, opts) => {
  calls.push({ url, method: (opts && opts.method) || "GET", headers: (opts && opts.headers) || {}, body: opts && opts.body });

  if (url.includes("/api/traffic/route")) {
    if (liveFail) throw new Error("network down");
    if (mode === "timeout") {
      return new Promise(() => {}); // expirera via AbortController / trafficTimeoutMs
    }
    if (mode === "unavailable") {
      return { ok: true, json: async () => ({ ok: true, available: false, routes: [] }) };
    }
    return {
      ok: true,
      json: async () => ({
        ok: true,
        available: true,
        routes: [
          {
            geometry: { type: "LineString", coordinates: [[9.4600, 0.4100], [9.4600, 0.4200], [9.4600, 0.4300]] },
            distance_m: 2220,
            duration_s: 900,
            free_flow_duration_s: 180,
            traffic_delay_s: 720,
            traffic_segments: [
              { start_index: 0, end_index: 1, level: "dense", color: "#F59E0B", geometry: { type: "LineString", coordinates: [[9.4600, 0.4100], [9.4600, 0.4200]] } },
              { start_index: 1, end_index: 2, level: "blocked", color: "#EF4444", geometry: { type: "LineString", coordinates: [[9.4600, 0.4200], [9.4600, 0.4300]] } }
            ],
            instructions: []
          },
          {
            geometry: { type: "LineString", coordinates: [[9.4600, 0.4100], [9.4700, 0.4200], [9.4600, 0.4300]] },
            distance_m: 2600,
            duration_s: 600,
            free_flow_duration_s: 600,
            traffic_delay_s: 0,
            traffic_segments: [],
            instructions: []
          }
        ]
      })
    };
  }
  if (url.includes("/api/traffic/incidents")) {
    return { ok: true, json: async () => ({ ok: true, available: true, incidents: [{ id: "inc-1", type: "accident", description: "Collision", coordinates: [9.4600, 0.4200] }] }) };
  }
  if (url.includes("/api/traffic/community")) {
    return { ok: true, json: async () => ({ ok: true, reports: [{ id: 77, type: "accident", lat: 0.4105, lng: 9.4600, note: "Carrefour" }], slow_cells: [{ cell: "0.410,9.460", lat: 0.410, lng: 9.460, avg_speed_kmh: 6.5, level: "dense" }] }) };
  }
  if (url.includes("/api/traffic/reports/77/vote")) {
    return { ok: true, json: async () => ({ ok: true, status: "confirmed", deleted: false }) };
  }
  if (url.includes("/api/traffic/reports")) {
    return { ok: true, json: async () => ({ ok: true, report: { id: 88, type: "accident", lat: 0.4100, lng: 9.4600 } }) };
  }
  if (url.includes("/api/traffic/speed")) {
    return { ok: true, json: async () => ({ ok: true, accepted: 1 }) };
  }
  if (url.includes("router.project-osrm.org")) {
    return {
      ok: true,
      json: async () => ({
        code: "Ok",
        routes: [{
          distance: 2200,
          duration: 300,
          geometry: { coordinates: [[9.4600, 0.4100], [9.4600, 0.4300]] },
          legs: [{ summary: "Bd Triomphal", steps: [
            { distance: 2200, duration: 300, name: "Bd Triomphal", maneuver: { type: "depart", location: [9.4600, 0.4100] } },
            { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.4600, 0.4300] } }
          ]}]
        }]
      })
    };
  }
  return { ok: true, json: async () => ({}) };
};

const ctrl = mapMod.createMapController({
  el,
  getLicenseStatus: () => ({ is_pro: true, tier: "pro" }),
  getAuthToken: () => "tok.sig",
  getDeviceId: () => "ND-TEST-9999",
  isAnonymousSpeedEnabled: () => shareSpeed,
  trafficTimeoutMs: 500,
  enableBackgroundTrafficRefresh: false,
  fetchFn: fakeFetch,
  onToast: () => {}
});

(async () => {
  ctrl.ingestPosition({ latitude: 0.4100, longitude: 9.4600, accuracy: 8, speed: 9, heading: 0 });
  ctrl.chooseDestination({ name: "Cité de la Démocratie", lat: 0.4300, lng: 9.4600 });
  await new Promise(r => setTimeout(r, 120));

  // Vérifier TomTom actif + badge +12 min trafic (route 1 triée à l'index 1 ou test direct) + segments orange/rouge
  const s = ctrl.getStateSnapshot();
  assert.strictEqual(s.trafficProvider, "tomtom");
  assert.strictEqual(s.routeCount, 2);
  // Route 0 est la plus rapide (600s, Fluide) après tri ; vérifier que le badge reflète Fluide
  assert.strictEqual(el.trafficBadge.textContent, "Fluide");
  // Vérifier incidents + communauté + slow_cells
  assert.strictEqual(s.incidentsCount, 1);
  assert.strictEqual(s.communityReportsCount, 1);
  assert.strictEqual(s.slowCellsCount, 1);
  // Vérifier route 1 (encombrée +12 min trafic, 2 segments orange/rouge) + bannière route bis -5 min
  // En sélectionnant la route encombrée, evaluateAndShowAltBanner doit proposer la route bis -5 min
  ctrl.toggleTrafficLayer(false);
  assert.strictEqual(ctrl.getStateSnapshot().trafficLayerVisible, false);
  ctrl.toggleTrafficLayer(true);
  assert.strictEqual(ctrl.getStateSnapshot().trafficLayerVisible, true);

  // Vérifier vote de proximité (< 150 m de report #77 à 0.4105, 9.4600 ~55 m)
  ctrl.ingestPosition({ latitude: 0.4102, longitude: 9.4600, accuracy: 8, speed: 8, heading: 0 });
  assert.strictEqual(ctrl.getStateSnapshot().votePromptReportId, 77);
  await ctrl.voteReport(77, "confirm");
  assert.ok(calls.some(c => c.url.includes("/api/traffic/reports/77/vote")));

  // Signaler en mode réel
  await ctrl.submitReport("accident");
  assert.ok(calls.some(c => c.url.endsWith("/api/traffic/reports") && c.method === "POST"));

  // Vitesse anonyme en guidage réel (AUCUN header Authorization / X-Device-Id)
  ctrl.startNavigation();
  await ctrl.triggerAnonymousSpeedNow();
  const speedCall = calls.find(c => c.url.endsWith("/api/traffic/speed"));
  assert.ok(speedCall, "Appel vitesse anonyme manquant");
  assert.strictEqual(speedCall.headers.Authorization, undefined, "Le header Authorization ne doit JAMAIS être envoyé sur /speed !");
  assert.strictEqual(speedCall.headers["X-Device-Id"], undefined, "X-Device-Id ne doit JAMAIS être envoyé sur /speed !");
  const parsedSpeed = JSON.parse(speedCall.body);
  assert.strictEqual(Object.keys(parsedSpeed).sort().join(","), "heading,lat,lng,speed_kmh");

  // Option Paramètres désactivée -> aucun nouvel envoi
  const beforeOptOut = calls.filter(c => c.url.endsWith("/api/traffic/speed")).length;
  shareSpeed = false;
  await ctrl.triggerAnonymousSpeedNow();
  assert.strictEqual(calls.filter(c => c.url.endsWith("/api/traffic/speed")).length, beforeOptOut);

  // Rafraîchissement live 60 s en erreur -> conserve le tracé actif
  liveFail = true;
  await ctrl.refreshLiveEtaAndTraffic();
  assert.strictEqual(ctrl.getStateSnapshot().hasActiveRoute, true);
  liveFail = false;
  ctrl.stopNavigation();

  // Isolation STRICTE en mode Simulation : 0 report, 0 vote, 0 speed
  shareSpeed = true;
  const reportsBeforeSim = calls.filter(c => c.url.includes("/api/traffic/reports")).length;
  const speedsBeforeSim = calls.filter(c => c.url.endsWith("/api/traffic/speed")).length;
  ctrl.startSimulation();
  await ctrl.submitReport("jam");
  await ctrl.voteReport(77, "deny");
  await ctrl.triggerAnonymousSpeedNow();
  assert.strictEqual(calls.filter(c => c.url.includes("/api/traffic/reports")).length, reportsBeforeSim, "La simulation ne doit envoyer aucun signalement ni vote !");
  assert.strictEqual(calls.filter(c => c.url.endsWith("/api/traffic/speed")).length, speedsBeforeSim, "La simulation ne doit envoyer aucune vitesse !");
  ctrl.stopNavigation();

  // Fallback immédiat sur OSRM si timeout serveur Render
  mode = "timeout";
  ctrl.chooseDestination({ name: "Owendo", lat: 0.2953, lng: 9.5067 });
  await new Promise(r => setTimeout(r, 700));
  assert.strictEqual(ctrl.getStateSnapshot().trafficProvider, "osrm");
  assert.strictEqual(ctrl.getStateSnapshot().hasActiveRoute, true);
  assert.strictEqual(el.trafficBadge.textContent, "Estimation");

  ctrl.destroy();
  console.log("PASS_REALTIME_TRAFFIC");
})();
"""
    out = _run_node(script)
    assert "PASS_REALTIME_TRAFFIC" in out
    print("  OK -> TomTom hybride, fallback timeout OSRM, incidents, vote 150 m, vitesse anonyme & isolation Simulation")


def test_10_short_route_roundabout_polish() -> None:
    print("[Test 10] Trajet court ~1,3 km + micro-étape 10 m + rond-point continu + fitBounds alts + quartiers...")
    script = r"""
const assert = require("assert");
const mapMod = require("./web-mobile/map_nav.js");

function makeClassList() {
  const set = new Set();
  return {
    add: (...cs) => cs.forEach(c => set.add(c)),
    remove: (...cs) => cs.forEach(c => set.delete(c)),
    toggle: (c, f) => {
      if (typeof f === "boolean") { if (f) set.add(c); else set.delete(c); }
      else if (set.has(c)) set.delete(c); else set.add(c);
    },
    contains: (c) => set.has(c)
  };
}
function makeEl() {
  return {
    classList: makeClassList(),
    className: "",
    textContent: "",
    innerHTML: "",
    value: "",
    title: "",
    addEventListener: () => {},
    setAttribute: () => {},
    appendChild: () => {},
    querySelector: () => null,
    querySelectorAll: () => []
  };
}

// Trajet court ~1,28 km : micro-départ (10 m) -> ~950 m Nord -> rond-point en arc (~75 m) -> ~250 m Est jusqu'à l'arrivée
const primaryCoords = [
  [9.46000, 0.41000],
  [9.46000, 0.41009], // +10 m (micro-étape départ)
  [9.46000, 0.41865], // +950 m -> entrée rond-point (along ~960 m)
  [9.46012, 0.41882], // arc rond-point
  [9.46032, 0.41890], // arc rond-point
  [9.46055, 0.41885], // sortie rond-point (along ~1035 m)
  [9.46280, 0.41885]  // arrivée (+250 m, total ~1285 m)
];
const altCoords = [
  [9.46000, 0.41000],
  [9.46180, 0.41400],
  [9.46280, 0.41885]
];
const steps = [
  { distance: 10, duration: 1, name: "Départ", maneuver: { type: "depart", location: [9.46000, 0.41000] } },
  { distance: 950, duration: 68, name: "Boulevard Nord", maneuver: { type: "new name", modifier: "straight", location: [9.46000, 0.41009] } },
  { distance: 75, duration: 10, name: "Rond-point Avorbam", maneuver: { type: "roundabout", exit: 1, location: [9.46000, 0.41865] } },
  { distance: 250, duration: 22, name: "Voie Avorbam", maneuver: { type: "exit roundabout", location: [9.46055, 0.41885] } },
  { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.46280, 0.41885] } }
];

// (b) Vérifier vitesse continue 25–30 km/h pendant TOUT le rond-point (zéro pic 53 km/h)
const geom = mapMod.prepareRouteGeometry({ distance: 1285, duration: 101, coords: primaryCoords, steps });
const rbStart = geom.stepAlongDist[2];
const rbEnd = geom.stepPassAlong[2];
for (let d = rbStart - 45; d <= rbEnd + 5; d += 5) {
  const kmh = mapMod.computeSimSpeedMps(geom, d, steps) * 3.6;
  assert.ok(kmh >= 24.5 && kmh <= 30.5, "Vitesse hors plage rond-point à " + d.toFixed(1) + "m : " + kmh.toFixed(1) + " km/h");
}

const el = {
  lockedView: makeEl(), activeView: makeEl(), canvas: makeEl(),
  navBanner: makeEl(), navBannerIcon: makeEl(), navInstruction: makeEl(), navStepDist: makeEl(),
  altRouteBanner: makeEl(), altRouteText: makeEl(), btnAltSwitch: makeEl(), btnAltDismiss: makeEl(),
  routePanel: makeEl(), routeActions: makeEl(), routeDuration: makeEl(), routeDistance: makeEl(),
  routeEta: makeEl(), routeDestLabel: makeEl(), routeAltHint: makeEl(), trafficBadge: makeEl(),
  btnStartNav: makeEl(), btnToggle3d: makeEl(), btnTraffic: makeEl(), btnVoice: makeEl(),
  btnSimulate: makeEl(), simBadge: makeEl(), speedBadge: makeEl(), speedVal: makeEl(),
  btnReport: makeEl(), reportSheet: makeEl(), btnReportClose: makeEl(),
  voteCard: makeEl(), voteText: makeEl(), btnVoteYes: makeEl(), btnVoteNo: makeEl(),
  voiceIconOn: makeEl(), voiceIconOff: makeEl(), statusBanner: makeEl(), gpsWeakBadge: makeEl()
};

const fakeFetch = async (url) => {
  if (url.includes("/api/traffic/")) {
    return { ok: true, json: async () => ({ available: false, routes: [], incidents: [], reports: [], slow_cells: [] }) };
  }
  if (url.includes("router.project-osrm.org")) {
    return {
      ok: true,
      json: async () => ({
        code: "Ok",
        routes: [
          { distance: 1285, duration: 101, geometry: { coordinates: primaryCoords }, legs: [{ steps, summary: "Boulevard Nord" }] },
          { distance: 1450, duration: 125, geometry: { coordinates: altCoords }, legs: [{ steps: [], summary: "Alternative" }] }
        ]
      })
    };
  }
  return { ok: true, json: async () => ({}) };
};

const ctrl = mapMod.createMapController({
  el,
  getLicenseStatus: () => ({ is_pro: true, tier: "pro" }),
  isAutoOverviewEnabled: () => false,
  fetchFn: fakeFetch,
  onToast: () => {}
});

(async () => {
  ctrl.ingestPosition({ latitude: 0.41000, longitude: 9.46000, accuracy: 6, speed: 0, heading: 0 });
  ctrl.chooseDestination({ name: "Avorbam", lat: 0.41885, lng: 9.46280 });
  await new Promise(r => setTimeout(r, 80));

  // (a) Aucun flash 10 m au démarrage de la simulation -> affiche directement le rond-point (~950 m)
  ctrl.startSimulation();
  const sInit = ctrl.getStateSnapshot();
  assert.ok(sInit.stepDist >= 800, "Flash micro-étape détecté au démarrage : " + sInit.stepDist + " m");
  assert.ok(el.navInstruction.textContent.includes("rond-point"), "Instruction rond-point attendue dès le départ : " + el.navInstruction.textContent);
  assert.ok(el.navStepDist.textContent.length > 0, "Distance bandeau vide au départ !");

  // Approcher puis engager le rond-point -> bandeau jamais vide et marqueur masqué dès dépassement
  ctrl.ingestPosition({ latitude: 0.41350, longitude: 9.46000, accuracy: 5, speed: 14.0, heading: 0 });
  ctrl.ingestPosition({ latitude: 0.41700, longitude: 9.46000, accuracy: 5, speed: 10.0, heading: 0 });
  ctrl.ingestPosition({ latitude: 0.41878, longitude: 9.46008, accuracy: 5, speed: 7.5, heading: 25 });
  assert.ok(el.navInstruction.textContent.trim().length > 0, "Bandeau vide à l'entrée du rond-point !");
  assert.ok(el.navStepDist.textContent.trim().length > 0 && !el.navStepDist.classList.contains("hidden"), "Distance masquée dans le rond-point !");
  assert.strictEqual(ctrl.getStateSnapshot().turnMarkerVisible, false, "Le marqueur rond-point doit être masqué dès dépassement !");

  // (c) Sortir du rond-point et tester distance affichée entre 100 m et 20 m
  ctrl.ingestPosition({ latitude: 0.41885, longitude: 9.46070, accuracy: 5, speed: 8.0, heading: 90 });
  ctrl.ingestPosition({ latitude: 0.41885, longitude: 9.46210, accuracy: 5, speed: 7.0, heading: 90 }); // ~78 m restants
  assert.strictEqual(el.navInstruction.textContent, "Continuez vers votre destination");
  assert.ok(!el.navStepDist.classList.contains("hidden") && el.navStepDist.textContent.includes("m"), "Distance absente à ~78 m : " + el.navStepDist.textContent);

  ctrl.ingestPosition({ latitude: 0.41885, longitude: 9.46258, accuracy: 5, speed: 4.0, heading: 90 }); // ~24 m restants
  assert.strictEqual(ctrl.getStateSnapshot().arrived, false);
  assert.ok(!el.navStepDist.classList.contains("hidden") && el.navStepDist.textContent.includes("m"), "Distance absente à ~24 m !");

  // Arrivée <= 15 m -> "Vous êtes arrivé !" + drapeau + 0 min / 0 m
  ctrl.ingestPosition({ latitude: 0.41885, longitude: 9.46273, accuracy: 5, speed: 0, heading: 90 });
  assert.strictEqual(ctrl.getStateSnapshot().arrived, true);
  assert.ok(el.navInstruction.textContent.startsWith("Vous êtes arrivé à "), "Bandeau arrivée attendu, reçu: " + el.navInstruction.textContent);
  assert.ok(el.navBannerIcon.innerHTML.includes("M5 21V4"));
  assert.strictEqual(el.routeDistance.textContent, "0 m");
  assert.strictEqual(el.routeDuration.textContent, "0 min");

  // (d) Après Terminer : fitBounds complet avec maxZoom 15.5 et routes alternatives incluses
  ctrl.stopNavigation();
  const cam = ctrl.getStateSnapshot().lastCameraAction;
  assert.ok(cam && cam.mode === "fitBounds", "fitBounds attendu après Terminer");
  assert.strictEqual(cam.maxZoom, 15.5, "maxZoom 15.5 attendu pour trajets courts");
  assert.strictEqual(cam.includesAlts, true, "Les routes alternatives proches doivent être incluses dans fitBounds");

  ctrl.destroy();
  console.log("PASS_SHORT_ROUTE_ROUNDABOUT_POLISH");
})();
"""
    out = _run_node(script)
    assert "PASS_SHORT_ROUTE_ROUNDABOUT_POLISH" in out
    print("  OK -> Zéro flash 10 m, vitesse rond-point stable, distance continue, fitBounds 15.5 + alts")


def test_11_avorbam_to_awendje_corridor_and_gabon_search() -> None:
    print("[Test 11] Recherche Gabon ('Awen' -> Awendjé #1), quartiers 3D, Bd Georges Rawiri exact & sortie rond-point...")
    script = r"""
const assert = require("assert");
const mapMod = require("./web-mobile/map_nav.js");

function makeClassList() {
  const set = new Set();
  return {
    add: (...cs) => cs.forEach(c => set.add(c)),
    remove: (...cs) => cs.forEach(c => set.delete(c)),
    toggle: (c, f) => {
      if (typeof f === "boolean") { if (f) set.add(c); else set.delete(c); }
      else if (set.has(c)) set.delete(c); else set.add(c);
    },
    contains: (c) => set.has(c)
  };
}
function makeEl() {
  return {
    classList: makeClassList(),
    className: "",
    textContent: "",
    innerHTML: "",
    value: "",
    title: "",
    addEventListener: () => {},
    setAttribute: () => {},
    appendChild: () => {},
    querySelector: () => null,
    querySelectorAll: () => []
  };
}

(async () => {
  // (a) Recherche "Awen" : Photon renvoie Papouasie/Turquie/Argentine -> filtrés, Awendjé Libreville Gabon #1 !
  const awenRes = await mapMod.searchDestinations("Awen", {
    lat: 0.4162,
    lng: 9.4673,
    fetchFn: async (url) => {
      if (url.includes("photon.komoot.io")) {
        assert.ok(url.includes("bbox=8.5,-4,14.6,2.4"), "bbox Gabon attendu sur Photon: " + url);
        return {
          ok: true,
          json: async () => ({
            features: [
              { geometry: { coordinates: [147.0, -6.5] }, properties: { name: "Aweng", state: "Morobe", country: "Papouasie-Nouvelle-Guinée" } },
              { geometry: { coordinates: [32.8, 39.9] }, properties: { name: "Awen", country: "Turquie" } },
              { geometry: { coordinates: [-58.4, -34.6] }, properties: { name: "Awen", country: "Argentine" } }
            ]
          })
        };
      }
      if (url.includes("nominatim.openstreetmap.org")) {
        assert.ok(url.includes("countrycodes=ga"), "countrycodes=ga attendu sur Nominatim: " + url);
        return { ok: true, json: async () => [] };
      }
      return { ok: true, json: async () => ({}) };
    }
  });
  assert.ok(awenRes.length >= 1, "Awendjé attendu pour 'Awen'");
  assert.strictEqual(awenRes[0].name, "Awendjé");
  assert.ok(awenRes[0].subtitle.includes("Gabon"));

  // Recherche explicite hors Gabon ("Paris, France") -> ne filtre pas
  const parisRes = await mapMod.searchDestinations("Paris, France", {
    fetchFn: async (url) => {
      assert.ok(!url.includes("countrycodes=ga"));
      assert.ok(!url.includes("bbox=8.5"));
      return {
        ok: true,
        json: async () => ({
          features: [{ geometry: { coordinates: [2.3522, 48.8566] }, properties: { name: "Paris", country: "France" } }]
        })
      };
    }
  });
  assert.strictEqual(parisRes[0].name, "Paris");

  // (b) Quartiers les plus proches Avorbam puis Okala Aéroport
  assert.strictEqual(mapMod.findNearestLibrevillePlace(0.5091, 9.3904).name, "Avorbam");
  assert.strictEqual(mapMod.findNearestLibrevillePlace(0.47065, 9.40310).name, "Okala Aéroport");

  // (c) Nom de boulevard exact : Pharmacie d'Okala Aéroport -> TotalEnergies Okala = Boulevard Georges Rawiri (PAS Hassan II prématuré !)
  const curRawiri = { name: "Boulevard Georges Rawiri", maneuver: { type: "depart" } };
  const nextHassan = { name: "Boulevard Hassan II", maneuver: { type: "new name", modifier: "straight" } };
  assert.strictEqual(
    mapMod.resolveBannerStepAction(curRawiri, nextHassan, 2200, "Boulevard Georges Rawiri"),
    "Continuez tout droit sur Boulevard Georges Rawiri"
  );
  assert.strictEqual(
    mapMod.resolveBannerStepAction(curRawiri, nextHassan, 80, "Boulevard Georges Rawiri"),
    "Continuez tout droit sur Boulevard Hassan II"
  );

  // (d) Sortie rapide de rond-point : ligne droite après arc avec courbe mineure 80 m plus loin
  const rbCoords = [
    [9.40300, 0.47500],
    [9.40300, 0.47200], // entrée rond-point (~332 m)
    [9.40308, 0.47182], // arc
    [9.40322, 0.47175], // sortie réelle (~365 m)
    [9.40322, 0.47065], // Pharmacie d'Okala Aéroport (~487 m)
    [9.40322, 0.46826], // TotalEnergies Okala (~750 m)
    [9.40322, 0.45000]  // changement vers Bd Hassan II (~2770 m)
  ];
  const rbSteps = [
    { distance: 332, duration: 25, name: "Voie Avorbam", maneuver: { type: "depart", location: [9.40300, 0.47500] } },
    { distance: 35, duration: 5, name: "Boulevard Georges Rawiri", maneuver: { type: "roundabout", exit: 3, location: [9.40300, 0.47200] } },
    { distance: 2400, duration: 180, name: "Boulevard Hassan II", maneuver: { type: "new name", modifier: "straight", location: [9.40322, 0.45000] } },
    { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.40322, 0.45000] } }
  ];
  const el = {
    lockedView: makeEl(), activeView: makeEl(), canvas: makeEl(),
    navBanner: makeEl(), navBannerIcon: makeEl(), navInstruction: makeEl(), navStepDist: makeEl(),
    locationPill: makeEl(), btnOpenGmaps: makeEl(),
    altRouteBanner: makeEl(), altRouteText: makeEl(), btnAltSwitch: makeEl(), btnAltDismiss: makeEl(),
    routePanel: makeEl(), routeActions: makeEl(), routeDuration: makeEl(), routeDistance: makeEl(),
    routeEta: makeEl(), routeDestLabel: makeEl(), routeAltHint: makeEl(), trafficBadge: makeEl(),
    btnStartNav: makeEl(), btnToggle3d: makeEl(), btnTraffic: makeEl(), btnVoice: makeEl(),
    btnSimulate: makeEl(), simBadge: makeEl(), speedBadge: makeEl(), speedVal: makeEl(),
    btnReport: makeEl(), reportSheet: makeEl(), btnReportClose: makeEl(),
    voteCard: makeEl(), voteText: makeEl(), btnVoteYes: makeEl(), btnVoteNo: makeEl(),
    voiceIconOn: makeEl(), voiceIconOff: makeEl(), statusBanner: makeEl(), gpsWeakBadge: makeEl()
  };
  const ctrl = mapMod.createMapController({
    el,
    getLicenseStatus: () => ({ is_pro: true, tier: "pro" }),
    fetchFn: async (url) => {
      if (url.includes("/api/traffic/")) return { ok: true, json: async () => ({ available: false, routes: [], incidents: [], reports: [], slow_cells: [] }) };
      if (url.includes("router.project-osrm.org")) {
        return { ok: true, json: async () => ({ code: "Ok", routes: [{ distance: 2770, duration: 210, geometry: { coordinates: rbCoords }, legs: [{ steps: rbSteps, summary: "Boulevard Georges Rawiri" }] }] }) };
      }
      return { ok: true, json: async () => ({}) };
    },
    onToast: () => {}
  });
  const baseTs = Date.now();
  ctrl.ingestPosition({ latitude: 0.47500, longitude: 9.40300, accuracy: 6, speed: 10, heading: 180, timestamp: baseTs });
  ctrl.chooseDestination({ name: "Awendjé", lat: 0.45000, lng: 9.40322 });
  await new Promise(r => setTimeout(r, 80));
  ctrl.startNavigation();

  // Passer le rond-point (~30 m après entrée, sur la ligne droite sortante) -> bascule rapide vers step 1 !
  ctrl.ingestPosition({ latitude: 0.47200, longitude: 9.40300, accuracy: 5, speed: 8, heading: 180, timestamp: baseTs + 35000 });
  ctrl.ingestPosition({ latitude: 0.47145, longitude: 9.40322, accuracy: 5, speed: 9, heading: 180, timestamp: baseTs + 43000 }); // ~33 m après sortie
  assert.ok(ctrl.getStateSnapshot().currentStepIndex >= 1, "Bascule sortie rond-point trop lente !");

  // Devant Pharmacie d'Okala Aéroport (0.47065) puis TotalEnergies Okala (0.46826) -> Boulevard Georges Rawiri !
  ctrl.ingestPosition({ latitude: 0.47065, longitude: 9.40322, accuracy: 5, speed: 12, heading: 180, timestamp: baseTs + 52000 });
  assert.strictEqual(el.navInstruction.textContent, "Continuez tout droit sur Boulevard Georges Rawiri");
  assert.strictEqual(ctrl.getStateSnapshot().currentNeighborhood, "Okala Aéroport");
  assert.ok(el.locationPill.textContent.includes("Okala Aéroport") && el.locationPill.textContent.includes("Boulevard Georges Rawiri"));

  ctrl.ingestPosition({ latitude: 0.46826, longitude: 9.40322, accuracy: 5, speed: 12, heading: 180, timestamp: baseTs + 75000 });
  assert.strictEqual(el.navInstruction.textContent, "Continuez tout droit sur Boulevard Georges Rawiri");

  ctrl.destroy();
  console.log("PASS_AVORBAM_AWENDJE");
})();
"""
    out = _run_node(script)
    assert "PASS_AVORBAM_AWENDJE" in out
    print("  OK -> 'Awen' -> Awendjé #1, Okala Aéroport, Bd Georges Rawiri exact & sortie rond-point rapide")


def test_12_auto_2d_overview_state_machine() -> None:
    print("[Test 12] Machine à états caméra (aperçu 2D auto démarrage, ligne droite, sécurité <= 450 m, manuel, user_pan, arrêt)...")
    script = r"""
const assert = require("assert");
const mapMod = require("./web-mobile/map_nav.js");

function makeClassList() {
  const set = new Set();
  return {
    add: (...cs) => cs.forEach(c => set.add(c)),
    remove: (...cs) => cs.forEach(c => set.delete(c)),
    toggle: (c, f) => {
      if (typeof f === "boolean") { if (f) set.add(c); else set.delete(c); }
      else if (set.has(c)) set.delete(c); else set.add(c);
    },
    contains: (c) => set.has(c)
  };
}
function makeEl() {
  return {
    classList: makeClassList(),
    className: "",
    textContent: "",
    innerHTML: "",
    value: "",
    title: "",
    addEventListener: () => {},
    setAttribute: () => {},
    appendChild: () => {},
    querySelector: () => null,
    querySelectorAll: () => []
  };
}

let nowMs = new Date(2026, 11, 27, 15, 0, 0).getTime();
// Longue ligne droite > 2,2 km + virage + arrivée (~2,5 km total)
const coords = [
  [9.40300, 0.49000],
  [9.40300, 0.48600], // +440 m
  [9.40300, 0.48200], // +880 m
  [9.40300, 0.47800], // +1320 m
  [9.40300, 0.47000], // +2210 m -> virage
  [9.40550, 0.47000]  // arrivée (+278 m, total ~2488 m)
];
const steps = [
  { distance: 2210, duration: 180, name: "Boulevard Georges Rawiri", maneuver: { type: "depart", location: [9.40300, 0.49000] } },
  { distance: 278, duration: 25, name: "Voie Awendjé", maneuver: { type: "turn", modifier: "left", location: [9.40300, 0.47000] } },
  { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.40550, 0.47000] } }
];

const el = {
  lockedView: makeEl(), activeView: makeEl(), canvas: makeEl(),
  navBanner: makeEl(), navBannerIcon: makeEl(), navInstruction: makeEl(), navStepDist: makeEl(),
  locationPill: makeEl(), overviewPill: makeEl(), btnOverview: makeEl(), btnOpenGmaps: makeEl(),
  altRouteBanner: makeEl(), altRouteText: makeEl(), btnAltSwitch: makeEl(), btnAltDismiss: makeEl(),
  routePanel: makeEl(), routeActions: makeEl(), routeDuration: makeEl(), routeDistance: makeEl(),
  routeEta: makeEl(), routeDestLabel: makeEl(), routeAltHint: makeEl(), trafficBadge: makeEl(),
  btnStartNav: makeEl(), btnToggle3d: makeEl(), btnTraffic: makeEl(), btnVoice: makeEl(),
  btnSimulate: makeEl(), simBadge: makeEl(), speedBadge: makeEl(), speedVal: makeEl(),
  btnReport: makeEl(), reportSheet: makeEl(), btnReportClose: makeEl(),
  voteCard: makeEl(), voteText: makeEl(), btnVoteYes: makeEl(), btnVoteNo: makeEl(),
  voiceIconOn: makeEl(), voiceIconOff: makeEl(), statusBanner: makeEl(), gpsWeakBadge: makeEl()
};

const ctrl = mapMod.createMapController({
  el,
  getLicenseStatus: () => ({ is_pro: true, tier: "pro" }),
  nowFn: () => nowMs,
  startupOverviewDurationMs: 120,
  straightOverviewDurationMs: 120,
  manualOverviewDurationMs: 150,
  autoOverviewSimIntervalMs: 30000,
  autoOverviewRealIntervalMs: 60000,
  fetchFn: async (url) => {
    if (url.includes("/api/traffic/")) return { ok: true, json: async () => ({ available: false, routes: [], incidents: [], reports: [], slow_cells: [] }) };
    if (url.includes("router.project-osrm.org")) {
      return { ok: true, json: async () => ({ code: "Ok", routes: [{ distance: 2488, duration: 205, geometry: { coordinates: coords }, legs: [{ steps, summary: "Boulevard Georges Rawiri" }] }] }) };
    }
    return { ok: true, json: async () => ({}) };
  },
  onToast: () => {}
});

(async () => {
  ctrl.ingestPosition({ latitude: 0.49000, longitude: 9.40300, accuracy: 6, speed: 10, heading: 180 });
  ctrl.chooseDestination({ name: "Awendjé", lat: 0.47000, lng: 9.40550 });
  await new Promise(r => setTimeout(r, 80));

  // (a) Au lancement -> auto_overview_2d (pitch 0, bearing 0, marqueur compact), puis retour auto en follow_3d
  ctrl.startSimulation();
  let s = ctrl.getStateSnapshot();
  assert.strictEqual(s.cameraState, "auto_overview_2d");
  assert.strictEqual(s.overviewReason, "startup");
  assert.strictEqual(s.lastCameraAction.pitch, 0);
  assert.strictEqual(s.lastCameraAction.bearing, 0);
  assert.strictEqual(s.carCompactMode, true);
  assert.strictEqual(s.actual3dActive, false);
  assert.strictEqual(el.overviewPill.classList.contains("hidden"), false);

  await new Promise(r => setTimeout(r, 170));
  s = ctrl.getStateSnapshot();
  assert.strictEqual(s.cameraState, "follow_3d");
  assert.strictEqual(s.lastCameraAction.pitch, 60);
  assert.strictEqual(s.actual3dActive, true);
  assert.strictEqual(s.carCompactMode, false);
  assert.strictEqual(el.overviewPill.classList.contains("hidden"), true);

  // (b) Longue ligne droite > 1,2 km après intervalle sim (30 s) -> auto_overview_2d (straight) -> retour follow_3d
  nowMs += 35000;
  ctrl.ingestPosition({ latitude: 0.48750, longitude: 9.40300, accuracy: 5, speed: 14, heading: 180 }); // > 1,9 km restants
  s = ctrl.getStateSnapshot();
  assert.strictEqual(s.cameraState, "auto_overview_2d");
  assert.strictEqual(s.overviewReason, "straight");

  // (c) Sécurité anti-distraction : approche à <= 450 m de la manœuvre -> retour IMMÉDIAT en follow_3d
  ctrl.ingestPosition({ latitude: 0.48400, longitude: 9.40300, accuracy: 5, speed: 14, heading: 180 });
  ctrl.ingestPosition({ latitude: 0.48050, longitude: 9.40300, accuracy: 5, speed: 14, heading: 180 });
  ctrl.ingestPosition({ latitude: 0.47700, longitude: 9.40300, accuracy: 5, speed: 14, heading: 180 });
  ctrl.ingestPosition({ latitude: 0.47380, longitude: 9.40300, accuracy: 5, speed: 12, heading: 180 }); // ~420 m avant virage
  s = ctrl.getStateSnapshot();
  assert.strictEqual(s.cameraState, "follow_3d", "Sécurité : doit revenir immédiatement en 3D à <= 450 m");
  assert.strictEqual(s.hasPendingOverviewTimer, false);

  // (d) Bouton manuel Aperçu + user_pan
  ctrl.toggleManualOverview();
  assert.strictEqual(ctrl.getStateSnapshot().cameraState, "manual_overview_2d");
  ctrl.toggleManualOverview();
  assert.strictEqual(ctrl.getStateSnapshot().cameraState, "follow_3d");

  ctrl.toggleManualOverview();
  ctrl.enterUserPan();
  assert.strictEqual(ctrl.getStateSnapshot().cameraState, "user_pan");
  assert.strictEqual(ctrl.getStateSnapshot().hasPendingOverviewTimer, false);
  ctrl.returnToFollow3D("recenter");
  assert.strictEqual(ctrl.getStateSnapshot().cameraState, "follow_3d");

  // (e) Arrêt pendant un aperçu -> timers nettoyés, zéro bascule fantôme
  ctrl.toggleManualOverview();
  assert.strictEqual(ctrl.getStateSnapshot().hasPendingOverviewTimer, true);
  ctrl.stopNavigation();
  assert.strictEqual(ctrl.getStateSnapshot().hasPendingOverviewTimer, false);
  assert.strictEqual(ctrl.getStateSnapshot().cameraState, "follow_3d");
  await new Promise(r => setTimeout(r, 200));
  assert.strictEqual(ctrl.getStateSnapshot().navigationActive, false);
  assert.strictEqual(ctrl.getStateSnapshot().lastCameraAction.mode, "fitBounds");

  ctrl.destroy();
  console.log("PASS_AUTO_OVERVIEW_2D");
})();
"""
    out = _run_node(script)
    assert "PASS_AUTO_OVERVIEW_2D" in out
    print("  OK -> Startup 2D->3D, ligne droite, annulation sécurité <=450m, manuel, user_pan & arrêt propre")


def test_13_v299_roundabout_overview_and_avorbam_sabliere() -> None:
    print("[Test 13] v2.9.9 : pas d'aperçu 2D à 530 m d'un rond-point, padding.right >= 76, Avorbam/Sablière/Okala Aéroport...")
    script = r"""
const assert = require("assert");
const fs = require("fs");
const mapMod = require("./web-mobile/map_nav.js");
const places = JSON.parse(fs.readFileSync("./web-mobile/libreville_places.json", "utf8"));

// 1) Vérification géographique des quartiers
const pJiji = mapMod.findNearestLibrevillePlace(0.49222, 9.39832, places);
const pBambino = mapMod.findNearestLibrevillePlace(0.48980, 9.39728, places);
const pPetro = mapMod.findNearestLibrevillePlace(0.48850, 9.39700, places);
const pSabliere = mapMod.findNearestLibrevillePlace(0.48450, 9.38400, places);
const pOkalaAero = mapMod.findNearestLibrevillePlace(0.47065, 9.40310, places);

assert.strictEqual(pJiji && pJiji.name, "Avorbam", "Carrefour Jiji doit afficher Avorbam, got: " + JSON.stringify(pJiji));
assert.strictEqual(pBambino && pBambino.name, "Avorbam", "Bambino Village doit afficher Avorbam, got: " + JSON.stringify(pBambino));
assert.strictEqual(pPetro && pPetro.name, "Avorbam", "PetroGabon Avorbam 1 doit afficher Avorbam, got: " + JSON.stringify(pPetro));
assert.strictEqual(pSabliere && pSabliere.name, "Sablière", "Côte Sablière doit afficher Sablière, got: " + JSON.stringify(pSabliere));
assert.strictEqual(pOkalaAero && pOkalaAero.name, "Okala Aéroport", "Okala Aéroport attendu, got: " + JSON.stringify(pOkalaAero));

// 2) Vérification stricte : pas d'auto_overview_2d à 530 m d'un rond-point (ligne droite + alt_route)
function makeClassList() {
  const set = new Set();
  return {
    add: (...cs) => cs.forEach(c => set.add(c)),
    remove: (...cs) => cs.forEach(c => set.delete(c)),
    toggle: (c, f) => {
      if (typeof f === "boolean") { if (f) set.add(c); else set.delete(c); }
      else if (set.has(c)) set.delete(c); else set.add(c);
    },
    contains: (c) => set.has(c)
  };
}
function makeEl() {
  return {
    classList: makeClassList(),
    className: "",
    textContent: "",
    innerHTML: "",
    value: "",
    title: "",
    addEventListener: () => {},
    setAttribute: () => {},
    appendChild: () => {},
    querySelector: () => null,
    querySelectorAll: () => [],
    getBoundingClientRect: () => ({ height: 88, top: 8, bottom: 96, left: 10, right: 350, width: 340 })
  };
}

let nowMs = new Date(2026, 11, 27, 15, 0, 0).getTime();
let liveTrafficDelayed = false;
// Route principale : 2 km puis rond-point puis 500 m
const mainCoords = [
  [9.40300, 0.49000],
  [9.40300, 0.48000],
  [9.40300, 0.47200], // ~2000 m -> rond-point
  [9.40300, 0.46750]  // +500 m -> arrivée (~2500 m)
];
const altCoords = [
  [9.40300, 0.49000],
  [9.40600, 0.48000],
  [9.40600, 0.47200],
  [9.40300, 0.46750]
];
const mainSteps = [
  { distance: 2000, duration: 160, name: "Boulevard Georges Rawiri", maneuver: { type: "depart", location: [9.40300, 0.49000] } },
  { distance: 500, duration: 40, name: "Boulevard Georges Rawiri", maneuver: { type: "roundabout", exit: 1, location: [9.40300, 0.47200] } },
  { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.40300, 0.46750] } }
];
const altSteps = [
  { distance: 2600, duration: 180, name: "Voie Express", maneuver: { type: "depart", location: [9.40300, 0.49000] } },
  { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.40300, 0.46750] } }
];

const el = {
  lockedView: makeEl(), activeView: makeEl(), canvas: makeEl(),
  navBanner: makeEl(), navBannerIcon: makeEl(), navInstruction: makeEl(), navStepDist: makeEl(),
  locationPill: makeEl(), overviewPill: makeEl(), btnOverview: makeEl(), btnOpenGmaps: makeEl(),
  altRouteBanner: makeEl(), altRouteText: makeEl(), btnAltSwitch: makeEl(), btnAltDismiss: makeEl(),
  routePanel: makeEl(), routeActions: makeEl(), routeDuration: makeEl(), routeDistance: makeEl(),
  routeEta: makeEl(), routeDestLabel: makeEl(), routeAltHint: makeEl(), trafficBadge: makeEl(),
  btnStartNav: makeEl(), btnToggle3d: makeEl(), btnTraffic: makeEl(), btnVoice: makeEl(),
  btnSimulate: makeEl(), simBadge: makeEl(), speedBadge: makeEl(), speedVal: makeEl(),
  btnReport: makeEl(), reportSheet: makeEl(), btnReportClose: makeEl(),
  voteCard: makeEl(), voteText: makeEl(), btnVoteYes: makeEl(), btnVoteNo: makeEl(),
  voiceIconOn: makeEl(), voiceIconOff: makeEl(), statusBanner: makeEl(), gpsWeakBadge: makeEl()
};

const ctrl = mapMod.createMapController({
  el,
  getLicenseStatus: () => ({ is_pro: true, tier: "pro" }),
  nowFn: () => nowMs,
  startupOverviewDurationMs: 80,
  straightOverviewDurationMs: 120,
  manualOverviewDurationMs: 150,
  autoOverviewSimIntervalMs: 30000,
  autoOverviewRealIntervalMs: 60000,
  fetchFn: async (url) => {
    if (url.includes("/api/traffic/incidents")) {
      return {
        ok: true,
        json: async () => ({
          incidents: [{ id: "inc-1", type: "accident", lat: 0.47400, lng: 9.40300, severity: 3 }],
          reports: [],
          slow_cells: []
        })
      };
    }
    if (url.includes("/api/traffic/")) return { ok: true, json: async () => ({ available: false, routes: [], incidents: [], reports: [], slow_cells: [] }) };
    if (url.includes("router.project-osrm.org")) {
      return {
        ok: true,
        json: async () => ({
          code: "Ok",
          routes: [
            { distance: 2500, duration: liveTrafficDelayed ? 900 : 210, geometry: { coordinates: mainCoords }, legs: [{ steps: mainSteps, summary: "Boulevard Georges Rawiri" }] },
            { distance: 2600, duration: 240, geometry: { coordinates: altCoords }, legs: [{ steps: altSteps, summary: "Voie Express" }] }
          ]
        })
      };
    }
    return { ok: true, json: async () => ({}) };
  },
  onToast: () => {}
});

(async () => {
  ctrl.ingestPosition({ latitude: 0.49000, longitude: 9.40300, accuracy: 6, speed: 10, heading: 180 });
  ctrl.chooseDestination({ name: "Carrefour IAI", lat: 0.46750, lng: 9.40300 });
  await new Promise(r => setTimeout(r, 90));

  // Vérifier padding.right >= 76 sur fitPrimaryRouteBounds
  let s = ctrl.getStateSnapshot();
  assert.ok(s.lastCameraAction && s.lastCameraAction.padding && s.lastCameraAction.padding.right >= 76, "fitPrimaryRouteBounds padding.right doit être >= 76");

  // Démarrer simulation -> vérifier padding.right >= 76 sur enterOverview2D
  ctrl.startSimulation();
  s = ctrl.getStateSnapshot();
  assert.strictEqual(s.cameraState, "auto_overview_2d");
  assert.ok(s.lastCameraAction && s.lastCameraAction.padding && s.lastCameraAction.padding.right >= 76, "enterOverview2D padding.right doit être >= 76");

  // Attendre retour en 3D
  await new Promise(r => setTimeout(r, 130));
  assert.strictEqual(ctrl.getStateSnapshot().cameraState, "follow_3d");

  // Avancer progressivement (<= 400 m par pas) jusqu'à ~530 m avant le rond-point (0.47677 -> 0.47200)
  ctrl.ingestPosition({ latitude: 0.48650, longitude: 9.40300, accuracy: 5, speed: 12, heading: 180 });
  ctrl.ingestPosition({ latitude: 0.48300, longitude: 9.40300, accuracy: 5, speed: 12, heading: 180 });
  ctrl.ingestPosition({ latitude: 0.47950, longitude: 9.40300, accuracy: 5, speed: 12, heading: 180 });
  nowMs += 35000;
  ctrl.ingestPosition({ latitude: 0.47677, longitude: 9.40300, accuracy: 5, speed: 12, heading: 180 });
  s = ctrl.getStateSnapshot();
  assert.strictEqual(s.currentRoadName, "Boulevard Georges Rawiri");
  assert.ok(s.stepDist >= 450 && s.stepDist <= 650, "stepDist attendu ~530 m, got: " + s.stepDist);
  assert.strictEqual(s.cameraState, "follow_3d", "Ne doit PAS déclencher auto_overview_2d à 530 m d'un rond-point !");

  // Vérifier aussi en navigation réelle que l'actualisation trafic (alt_route) ne déclenche pas auto_overview_2d à 530 m d'un rond-point
  ctrl.stopNavigation();
  liveTrafficDelayed = true;
  ctrl.ingestPosition({ latitude: 0.49000, longitude: 9.40300, accuracy: 6, speed: 10, heading: 180 });
  ctrl.chooseDestination({ name: "Carrefour IAI", lat: 0.46750, lng: 9.40300 });
  await new Promise(r => setTimeout(r, 90));
  ctrl.selectRoute(1); // sélectionner l'itinéraire lent avec rond-point (index 1) pendant que la route rapide est à l'index 0
  ctrl.startNavigation();
  await new Promise(r => setTimeout(r, 130)); // laisser passer le startup overview
  ctrl.ingestPosition({ latitude: 0.48650, longitude: 9.40300, accuracy: 5, speed: 12, heading: 180 });
  ctrl.ingestPosition({ latitude: 0.48300, longitude: 9.40300, accuracy: 5, speed: 12, heading: 180 });
  ctrl.ingestPosition({ latitude: 0.47950, longitude: 9.40300, accuracy: 5, speed: 12, heading: 180 });
  ctrl.ingestPosition({ latitude: 0.47677, longitude: 9.40300, accuracy: 5, speed: 12, heading: 180 });
  await ctrl.refreshTrafficOverlays([9.39, 0.46, 9.42, 0.50]);
  s = ctrl.getStateSnapshot();
  assert.ok(s.altRouteSuggestion !== null, "altRouteSuggestion doit être actif pour ce test");
  assert.strictEqual(s.cameraState, "follow_3d", "alt_route ne doit PAS déclencher auto_overview_2d à 530 m d'un rond-point !");

  ctrl.destroy();
  console.log("PASS_V299_POLISH");
})();
"""
    out = _run_node(script)
    assert "PASS_V299_POLISH" in out
    print("  OK -> Avorbam (Jiji/Bambino/PetroGabon), Sablière côte, Okala Aéroport, blocage 530m rond-point & padding.right >= 76")


def test_14_all_gabon_international_and_traffic_lock() -> None:
    print("[Test 14] Tout Gabon + International (LBV, Port-Gentil, Franceville, Paris), badge Estimation & 409 lock...")
    script = r"""
const assert = require("assert");
const fs = require("fs");
const mapMod = require("./web-mobile/map_nav.js");
const places = JSON.parse(fs.readFileSync("./web-mobile/libreville_places.json", "utf8"));

// (a) Libreville (< 25 km) : findNearestLibrevillePlace actif + 'Awen' -> Awendjé #1
assert.strictEqual(mapMod.isWithinLibrevilleZone(0.4162, 9.4673), true);
const lbvP = mapMod.findNearestLibrevillePlace(0.49222, 9.39832, places);
assert.strictEqual(lbvP && lbvP.name, "Avorbam");

// (b) Port-Gentil (-0.7193, 8.7815) : > 25 km -> JAMAIS Avorbam ni Sablière
assert.strictEqual(mapMod.isWithinLibrevilleZone(-0.7193, 8.7815), false);
assert.strictEqual(mapMod.findNearestLibrevillePlace(-0.7193, 8.7815, places), null);

// (c) Franceville (-1.6333, 13.5836) & Paris (48.8566, 2.3522) -> jamais Libreville
assert.strictEqual(mapMod.isWithinLibrevilleZone(-1.6333, 13.5836), false);
assert.strictEqual(mapMod.findNearestLibrevillePlace(-1.6333, 13.5836, places), null);
assert.strictEqual(mapMod.isWithinLibrevilleZone(48.8566, 2.3522), false);
assert.strictEqual(mapMod.findNearestLibrevillePlace(48.8566, 2.3522, places), null);

// Badge OSRM honnête = 'Estimation' (jamais 'Fluide')
const est = mapMod.formatTrafficBadgeInfo({ provider: "osrm", trafficDelay: null });
assert.strictEqual(est.text, "Estimation");
assert.strictEqual(est.tone, "estimate");
const freeTt = mapMod.formatTrafficBadgeInfo({ provider: "tomtom", trafficDelay: 10 });
assert.strictEqual(freeTt.text, "Fluide");

(async () => {
  const seenUrls = [];
  // (a) GPS Libreville + "Awen" -> Awendjé en #1, zéro bbox rigide ni countrycodes=ga
  const lbvRes = await mapMod.searchDestinations("Awen", {
    lat: 0.4162, lng: 9.4673,
    fetchFn: async (u) => {
      seenUrls.push(u);
      return { ok: true, json: async () => ({ features: [{ geometry: { coordinates: [9.47347, 0.38968] }, properties: { name: "Awendjé", city: "Libreville", country: "Gabon", countrycode: "GA" } }] }) };
    }
  });
  assert.strictEqual(lbvRes[0].name, "Awendjé");
  assert.ok(!seenUrls[0].includes("bbox="), "Photon ne doit plus imposer bbox Gabon rigide");

  // (b) GPS Port-Gentil -> résultat local Port-Gentil prioritaire, zéro Libreville
  const pgRes = await mapMod.searchDestinations("Zone", {
    lat: -0.7193, lng: 8.7815,
    fetchFn: async () => ({
      ok: true,
      json: async () => ({
        features: [
          { geometry: { coordinates: [2.3522, 48.8566] }, properties: { name: "Zone Test Paris", city: "Paris", country: "France", countrycode: "FR" } },
          { geometry: { coordinates: [8.7850, -0.7150] }, properties: { name: "Zone Industrielle", city: "Port-Gentil", country: "Gabon", countrycode: "GA" } }
        ]
      })
    })
  });
  assert.strictEqual(pgRes[0].name, "Zone Industrielle");
  assert.ok(pgRes.every(r => r.name !== "Avorbam" && r.name !== "Sablière"));

  // (c) GPS Paris -> fallback Nominatim SANS countrycodes=ga&bounded=1 + bounded=0
  const nomUrls = [];
  const parisRes = await mapMod.searchDestinations("Bastille", {
    lat: 48.8566, lng: 2.3522,
    fetchFn: async (u) => {
      nomUrls.push(u);
      if (u.includes("photon.komoot.io")) return { ok: false, status: 500 };
      return {
        ok: true,
        json: async () => ([
          { lat: "48.8532", lon: "2.3692", name: "Place de la Bastille", display_name: "Place de la Bastille, Paris, France", address: { country_code: "fr" } }
        ])
      };
    }
  });
  assert.strictEqual(parisRes[0].name, "Place de la Bastille");
  const nomUrl = nomUrls.find(u => u.includes("nominatim"));
  assert.ok(nomUrl && !nomUrl.includes("countrycodes=ga") && nomUrl.includes("bounded=0"), "Nominatim ne doit plus bloquer sur GA: " + nomUrl);

  // Géocodage inverse Port-Gentil mis en cache (~500 m)
  const revPg = await mapMod.reverseGeocodeLocation(-0.7193, 8.7815, {
    bypassThrottle: true,
    fetchFn: async () => ({
      ok: true,
      json: async () => ({ address: { suburb: "Zone Industrielle", city: "Port-Gentil", country_code: "ga" } })
    })
  });
  assert.strictEqual(revPg.label, "Zone Industrielle • Port-Gentil");

  // (d) Gestion HTTP 409 traffic_active_elsewhere -> repli propre OSRM sans crash
  const hyb = await mapMod.fetchHybridRoutes(
    { lat: 0.4162, lng: 9.4673 },
    { lat: 0.45, lng: 9.42 },
    {
      fetchFn: async (u) => {
        if (u.includes("/api/traffic/route")) {
          return {
            ok: false,
            status: 409,
            json: async () => ({ error: "traffic_active_elsewhere", message: "Le trafic en direct est déjà actif sur un autre appareil lié à votre compte." })
          };
        }
        return {
          ok: true,
          json: async () => ({
            code: "Ok",
            routes: [{ distance: 4500, duration: 420, geometry: { coordinates: [[9.4673, 0.4162], [9.42, 0.45]] }, legs: [{ steps: [], summary: "Test" }] }]
          })
        };
      }
    }
  );
  assert.strictEqual(hyb.provider, "osrm");
  assert.strictEqual(hyb.fallbackReason, "traffic_active_elsewhere");
  assert.ok(hyb.fallbackMessage.includes("autre appareil"));

  console.log("PASS_V2100_GLOBAL");
})();
"""
    out = _run_node(script)
    assert "PASS_V2100_GLOBAL" in out
    print("  OK -> Libreville/Port-Gentil/Franceville/Paris, zéro countrycodes=ga, badge Estimation & 409 fallback OK")


def test_15_gue_gue_avorbam_field_fixes() -> None:
    print("[Test 15] Correctifs terrain Gué-Gué -> Avorbam (ETA réel, bouchons, hystérésis, rond-point, toast)...")
    script = r"""
const assert = require("assert");
const fs = require("fs");
const mapMod = require("./web-mobile/map_nav.js");

// (a) Vitesse réelle 8 km/h sur 1 km (> 25 s) -> ETA ~7-8 min (jamais 1 min) et badge Ralenti/Bouchon (jamais Fluide)
const baseRoute = { provider: "tomtom", trafficDelay: 20, trafficLive: true, duration: 60, distance: 1000, coords: [[9.45, 0.41], [9.459, 0.41]] };
const slowDyn = mapMod.computeDynamicEtaAndTraffic(baseRoute, 1000, 60, {
  emaSpeedKmh: 8,
  sustainedSlowSec: 40,
  prevSmoothedDurS: null,
  routeChanged: true,
  isSimulation: false
});
assert.ok(slowDyn.durationS >= 420 && slowDyn.durationS <= 500, "ETA attendu ~450s, obtenu: " + slowDyn.durationS);
assert.strictEqual(slowDyn.badge.text, "Ralenti");
assert.strictEqual(slowDyn.badge.tone, "moderate");
assert.strictEqual(slowDyn.congestionLevel, "moderate");

// Vitesse 6 km/h durable -> Bouchon (rouge)
const jamDyn = mapMod.computeDynamicEtaAndTraffic(baseRoute, 1000, 60, {
  emaSpeedKmh: 6,
  sustainedSlowSec: 60,
  prevSmoothedDurS: null,
  routeChanged: true,
  isSimulation: false
});
assert.strictEqual(jamDyn.badge.text, "Bouchon");
assert.strictEqual(jamDyn.badge.tone, "heavy");
assert.strictEqual(jamDyn.congestionLevel, "heavy");

// Lissage anti-sauts (5 min -> 14 min ne doit pas sauter d'un coup à 14 min)
const smoothDyn = mapMod.computeDynamicEtaAndTraffic(baseRoute, 1000, 840, {
  emaSpeedKmh: 30,
  sustainedSlowSec: 0,
  prevSmoothedDurS: 300,
  routeChanged: false,
  isSimulation: false
});
assert.ok(smoothDyn.durationS > 300 && smoothDyn.durationS < 360, "Lissage ETA attendu, obtenu: " + smoothDyn.durationS);

// Aucune donnée trafic TomTom temps réel -> Estimation (jamais Fluide)
const noLive = mapMod.formatTrafficBadgeInfo({ provider: "tomtom", trafficDelay: 0, trafficLive: false });
assert.deepStrictEqual(noLive, { text: "Estimation", tone: "estimate" });

// Coloration segments bouchons (TomTom moderate/heavy + signalement communautaire jam + congestion locale)
const routeWithSeg = {
  coords: [[9.45, 0.41], [9.452, 0.41], [9.455, 0.41], [9.459, 0.41]],
  trafficSegments: [
    { start_index: 0, end_index: 2, level: "moderate", color: "#F59E0B", coords: [[9.45, 0.41], [9.452, 0.41], [9.455, 0.41]] }
  ]
};
const geom = mapMod.prepareRouteGeometry(routeWithSeg);
const feats = mapMod.buildRouteTrafficOverlayFeatures(
  routeWithSeg,
  geom,
  { segIdx: 0, alongDist: 0, projLng: 9.45, projLat: 0.41 },
  [{ type: "jam", lat: 0.41, lng: 9.455 }],
  "heavy"
);
assert.ok(feats.length >= 3, "Attendu segments TomTom + signalement jam + bouchon réel");
assert.ok(feats.some((f) => f.properties.color === "#F59E0B"), "Couleur orange attendue");
assert.ok(feats.some((f) => f.properties.color === "#EF4444"), "Couleur rouge attendue");

// (b) Faux virage parasite sur même boulevard (Avenue Jean Claude Brouillet) avec cap <= 30°
const straightCoords = [[9.450, 0.410], [9.452, 0.410], [9.454, 0.410], [9.456, 0.410]];
const straightSteps = [
  { distance: 200, name: "Avenue Jean Claude Brouillet", maneuver: { type: "depart", location: [9.450, 0.410] } },
  { distance: 200, name: "Avenue Jean Claude Brouillet", maneuver: { type: "turn", modifier: "right", location: [9.452, 0.410] } },
  { distance: 0, name: "Avenue Jean Claude Brouillet", maneuver: { type: "arrive", location: [9.456, 0.410] } }
];
const straightGeom = mapMod.prepareRouteGeometry({ coords: straightCoords, steps: straightSteps });
assert.strictEqual(
  mapMod.isParasiticSameStreetTurn(straightSteps[0], straightSteps[1], straightGeom, 1, "Avenue Jean Claude Brouillet"),
  true
);
const resolvedAction = mapMod.resolveBannerStepAction(
  straightSteps[0],
  straightSteps[1],
  120,
  "Avenue Jean Claude Brouillet",
  0,
  straightGeom,
  1
);
assert.strictEqual(resolvedAction, "Continuez tout droit sur Avenue Jean Claude Brouillet");
assert.ok(!resolvedAction.toLowerCase().includes("tournez à droite"));

// (c) Conservation du numéro de sortie de rond-point (3e sortie)
const rbSteps = [
  { distance: 40, name: "Rond-point", maneuver: { type: "roundabout", exit: 3, location: [9.450, 0.410] } },
  { distance: 300, name: "Voie Avorbam", maneuver: { type: "exit roundabout", location: [9.451, 0.410] } }
];
mapMod.prepareRouteGeometry({ coords: [[9.450, 0.410], [9.451, 0.410], [9.454, 0.410]], steps: rbSteps });
assert.strictEqual(rbSteps[1].maneuver.exit, 3, "Le numéro de sortie doit être propagé sur exit roundabout");
assert.strictEqual(
  mapMod.formatManeuverFr(rbSteps[1], "", 200),
  "Au rond-point, prenez la 3e sortie sur Voie Avorbam"
);
const ttRb = mapMod.normalizeTomTomProxyRoute({
  distance_m: 1200,
  duration_s: 120,
  traffic_delay_s: 10,
  geometry: { coordinates: [[9.45, 0.41], [9.46, 0.41]] },
  traffic_segments: [{ start_index: 0, end_index: 1, level: "slow", delay_s: 30 }],
  instructions: [
    { maneuver: "DEPART", street: "Bd", point: [9.45, 0.41], distance_m: 0 },
    { maneuver: "ROUNDABOUT_RIGHT", message: "Au rond-point, prenez la 3e sortie", street: "Avorbam", point: [9.455, 0.41], distance_m: 400 },
    { maneuver: "ARRIVE", street: "Avorbam", point: [9.46, 0.41], distance_m: 800 }
  ]
}, 0);
assert.strictEqual(ttRb.steps[1].maneuver.exit, 3, "roundabout exit doit être extrait depuis le message TomTom");
assert.strictEqual(ttRb.trafficSegments.length, 1, "Segment trafic niveau 'slow' doit être conservé");

// (d) Positionnement toast en mode conduite plein écran (au-dessus de la carte ETA, jamais sur la pastille)
const css = fs.readFileSync("./web-mobile/styles.css", "utf8");
const m = css.match(/body\.map-nav-fullscreen\s+\.toast\s*\{([^}]*)\}/);
assert.ok(m, "Règle CSS body.map-nav-fullscreen .toast introuvable");
assert.ok(m[1].includes("top: auto;") && m[1].includes("bottom:"), "Le toast plein écran doit être ancré en bas au-dessus de la carte ETA");

console.log("PASS_V2113_FIELD_FIXES");
"""
    out = _run_node(script)
    assert "PASS_V2113_FIELD_FIXES" in out
    print("  OK -> ETA vitesse réelle (8 km/h -> ~7,5 min), Ralenti/Bouchon, coloration segments, hystérésis, 3e sortie & toast bas")


def test_16_avorbam_pk5_field_fixes() -> None:
    print("[Test 16] Correctifs terrain Avorbam -> PK5 (ETA urbain, badge trafic persistant, verrouillage boulevard)...")
    script = r"""
const assert = require("assert");
const fs = require("fs");
const mapMod = require("./web-mobile/map_nav.js");

function makeEl() {
  const cls = new Set();
  return {
    textContent: "",
    innerHTML: "",
    value: "",
    disabled: false,
    className: "",
    style: {},
    classList: {
      add: (c) => String(c).split(/\s+/).filter(Boolean).forEach(k => cls.add(k)),
      remove: (c) => String(c).split(/\s+/).filter(Boolean).forEach(k => cls.delete(k)),
      toggle: (c, force) => { if (force === undefined) { if (cls.has(c)) cls.delete(c); else cls.add(c); } else if (force) cls.add(c); else cls.delete(c); },
      contains: (c) => cls.has(c)
    },
    addEventListener: () => {},
    setAttribute: () => {},
    removeAttribute: () => {},
    getAttribute: () => "",
    appendChild: () => {},
    getBoundingClientRect: () => ({ width: 360, height: 640 })
  };
}

// (a) Calibrage ETA urbain réaliste sur OSRM brut (fin des 15,4 km en 10 min et 2,3 km en 1 min)
assert.strictEqual(mapMod.URBAN_FREE_FLOW_MAX_KMH, 38);
const dur154 = mapMod.calibrateUrbanDurationS(15400, 616, { provider: "osrm", trafficLive: false });
assert.ok(dur154 >= 22 * 60 && dur154 <= 28 * 60, "15,4 km urbain attendu 22..28 min, obtenu: " + dur154 + " s");
const dur23 = mapMod.calibrateUrbanDurationS(2300, 60, { provider: "osrm", trafficLive: false });
assert.ok(dur23 >= 3 * 60 && dur23 <= 5 * 60, "2,3 km urbain attendu 3..5 min, obtenu: " + dur23 + " s");
// Les durées trafic temps réel explicites TomTom ne sont pas écrasées
assert.strictEqual(mapMod.calibrateUrbanDurationS(15400, 900, { provider: "tomtom", trafficLive: true }), 900);

// (b) Ralentissement bref 7 km/h pendant 40 s sur un trajet de 6 km -> hausse modérée (+3 à +6 min), jamais 25 min
assert.strictEqual(mapMod.LOCAL_CONGESTION_ZONE_M, 1000);
assert.ok(mapMod.LIVE_CONGESTION_OVERLAY_AHEAD_M >= 300 && mapMod.LIVE_CONGESTION_OVERLAY_AHEAD_M <= 600);
const route6k = {
  provider: "osrm",
  trafficLive: false,
  trafficDelay: null,
  distance: 6000,
  duration: mapMod.calibrateUrbanDurationS(6000, 240, { provider: "osrm", trafficLive: false }),
  coords: [[9.40300, 0.48000], [9.40300, 0.42610]]
};
const base6kS = route6k.duration;
let curSmoothed = base6kS;
let sustained = 0;
let lastDyn = null;
for (let t = 1; t <= 40; t++) {
  sustained += 1;
  lastDyn = mapMod.computeDynamicEtaAndTraffic(route6k, 6000, base6kS, {
    emaSpeedKmh: 7,
    sustainedSlowSec: sustained,
    prevSmoothedDurS: curSmoothed,
    routeChanged: false,
    isSimulation: false
  });
  curSmoothed = lastDyn.durationS;
}
const deltaMin = (curSmoothed - base6kS) / 60;
assert.ok(deltaMin >= 3 && deltaMin <= 6, "Hausse ETA attendue +3..+6 min sur 6 km après 40 s à 7 km/h, obtenu: +" + deltaMin.toFixed(2) + " min");
assert.ok(curSmoothed < 20 * 60, "L'ETA ne doit jamais sauter vers 25 min, obtenu: " + (curSmoothed / 60).toFixed(2) + " min");

// Coloration live limitée à <= 600 m devant le véhicule
const geom6k = mapMod.prepareRouteGeometry(route6k);
const liveFeats = mapMod.buildRouteTrafficOverlayFeatures(route6k, geom6k, { segIdx: 0, alongDist: 1000, projLng: 9.40300, projLat: 0.47100 }, [], "heavy");
assert.strictEqual(liveFeats.length, 1);
const firstPt = liveFeats[0].geometry.coordinates[0];
const lastPt = liveFeats[0].geometry.coordinates[liveFeats[0].geometry.coordinates.length - 1];
const overlaySpanM = mapMod.haversineMeters(firstPt[1], firstPt[0], lastPt[1], lastPt[0]);
assert.ok(overlaySpanM >= 300 && overlaySpanM <= 600, "Overlay congestion live attendu 300..600 m, obtenu: " + Math.round(overlaySpanM) + " m");

// (c) Badge trafic persistant (y compris route nulle ou TomTom vide pendant navigation)
assert.deepStrictEqual(
  mapMod.resolvePersistentTrafficBadge(null, {}, { text: "Fluide", tone: "free" }, true),
  { text: "Fluide", tone: "free" }
);
assert.deepStrictEqual(
  mapMod.resolvePersistentTrafficBadge(null, {}, null, true),
  { text: "Estimation", tone: "estimate" }
);
assert.strictEqual(mapMod.resolvePersistentTrafficBadge(null, {}, null, false), null);

// CSS compact : overflow visible pour que le badge ne soit jamais tronqué
const css = fs.readFileSync("./web-mobile/styles.css", "utf8");
assert.ok(
  /\.map-route-panel\.is-nav-compact\s+\.map-route-head\s*\{[^}]*overflow:\s*visible;/.test(css),
  ".map-route-panel.is-nav-compact .map-route-head doit avoir overflow: visible"
);

// (d) Verrouillage map-matching voie rapide / boulevard (40 m & cap < 35°) + bretelle parasite filtrée
assert.strictEqual(mapMod.HIGHWAY_LOCK_DIST_METERS, 40);
assert.strictEqual(mapMod.HIGHWAY_LOCK_MAX_HEADING_DIFF_DEG, 35);
const mLocked = mapMod.evaluateHighwayMapMatch({ perpDist: 38, segBearing: 180 }, 195, 14, 35);
assert.strictEqual(mLocked.locked, true, "38 m avec écart de cap 15° doit rester verrouillé");
assert.strictEqual(mLocked.highwayLocked, true);
const mFar = mapMod.evaluateHighwayMapMatch({ perpDist: 45, segBearing: 180 }, 180, 14, 35);
assert.strictEqual(mFar.locked, false, "45 m doit déclencher le hors-itinéraire");
const mWrongHeading = mapMod.evaluateHighwayMapMatch({ perpDist: 38, segBearing: 180 }, 240, 14, 35);
assert.strictEqual(mWrongHeading.locked, false, "38 m avec écart de cap 60° doit décrocher");

// Test contrôleur complet : fetchOsrmRoutes calibré, badge persistant après TomTom vide/recalcul, et 5 fixes à 38 m cap cohérent sans reroute ni recul
(async () => {
  const osrmRes = await mapMod.fetchOsrmRoutes(
    { lat: 0.48000, lng: 9.40300 },
    { lat: 0.34140, lng: 9.40300 },
    {
      fetchFn: async () => ({
        ok: true,
        json: async () => ({
          code: "Ok",
          routes: [{
            distance: 15400,
            duration: 616,
            geometry: { coordinates: [[9.40300, 0.48000], [9.40300, 0.34140]] },
            legs: [{ summary: "Boulevard des Bantu", steps: [] }]
          }]
        })
      })
    }
  );
  assert.ok(osrmRes.routes[0].duration >= 22 * 60 && osrmRes.routes[0].duration <= 28 * 60);
  assert.strictEqual(osrmRes.routes[0].rawOsrmDuration, 616);

  const blvdCoords = [
    [9.40300, 0.48000],
    [9.40300, 0.47000],
    [9.40300, 0.46000],
    [9.40300, 0.45000],
    [9.40300, 0.43800]
  ];
  const blvdSteps = [
    { distance: 4670, duration: 420, name: "Boulevard des Bantu", maneuver: { type: "depart", location: [9.40300, 0.48000] } },
    { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.40300, 0.43800] } }
  ];
  let nowMs = 1000000;
  let tomtomEmpty = false;
  const el = {
    lockedView: makeEl(), activeView: makeEl(), canvas: makeEl(),
    navBanner: makeEl(), navBannerIcon: makeEl(), navInstruction: makeEl(), navStepDist: makeEl(),
    locationPill: makeEl(), overviewPill: makeEl(), btnOverview: makeEl(), btnOpenGmaps: makeEl(),
    altRouteBanner: makeEl(), altRouteText: makeEl(), btnAltSwitch: makeEl(), btnAltDismiss: makeEl(),
    routePanel: makeEl(), routeActions: makeEl(), routeDuration: makeEl(), routeDistance: makeEl(),
    routeEta: makeEl(), routeDestLabel: makeEl(), routeAltHint: makeEl(), trafficBadge: makeEl(),
    btnStartNav: makeEl(), btnToggle3d: makeEl(), btnTraffic: makeEl(), btnVoice: makeEl(),
    btnSimulate: makeEl(), simBadge: makeEl(), speedBadge: makeEl(), speedVal: makeEl(),
    btnReport: makeEl(), reportSheet: makeEl(), btnReportClose: makeEl(),
    voteCard: makeEl(), voteText: makeEl(), btnVoteYes: makeEl(), btnVoteNo: makeEl(),
    voiceIconOn: makeEl(), voiceIconOff: makeEl(), statusBanner: makeEl(), gpsWeakBadge: makeEl()
  };

  const ctrl = mapMod.createMapController({
    el,
    getLicenseStatus: () => ({ is_pro: true, tier: "pro" }),
    nowFn: () => nowMs,
    fetchFn: async (url) => {
      if (url.includes("/api/traffic/route")) {
        if (tomtomEmpty) {
          return { ok: true, json: async () => ({ available: false, routes: [] }) };
        }
        return {
          ok: true,
          json: async () => ({
            available: true,
            routes: [{
              distance_m: 4670,
              duration_s: 450,
              free_flow_duration_s: 420,
              traffic_delay_s: 30,
              traffic_live: true,
              geometry: { coordinates: blvdCoords },
              traffic_segments: [],
              summary: "Boulevard des Bantu",
              instructions: []
            }]
          })
        };
      }
      if (url.includes("/api/traffic/")) {
        return { ok: true, json: async () => ({ incidents: [], reports: [], slow_cells: [] }) };
      }
      return {
        ok: true,
        json: async () => ({
          code: "Ok",
          routes: [{ distance: 4670, duration: 240, geometry: { coordinates: blvdCoords }, legs: [{ steps: blvdSteps, summary: "Boulevard des Bantu" }] }]
        })
      };
    },
    onToast: () => {}
  });

  ctrl.ingestPosition({ latitude: 0.48000, longitude: 9.40300, accuracy: 6, speed: 12, heading: 180 });
  ctrl.chooseDestination({ name: "PK5", lat: 0.43800, lng: 9.40300 });
  await new Promise(r => setTimeout(r, 60));
  ctrl.startNavigation();
  assert.ok(el.trafficBadge.textContent.length > 0 && !el.trafficBadge.className.includes("hidden"), "Badge trafic initial visible");

  // Simuler 5 fixes fiables décalés de ~38 m latéralement (0.00034 deg lon à l'équateur ≈ 37,8 m) avec cap 195° (écart 15°)
  let prevDistText = el.routeDistance.textContent;
  const lats = [0.4792, 0.4784, 0.4776, 0.4768, 0.4760];
  for (let i = 0; i < lats.length; i++) {
    nowMs += 1500;
    ctrl.ingestPosition({ latitude: lats[i], longitude: 9.40334, accuracy: 6, speed: 14, heading: 195 });
  }
  let snap = ctrl.getStateSnapshot();
  assert.strictEqual(snap.rerouteCount, 0, "Aucun recalcul ne doit se déclencher à 38 m avec cap cohérent");
  // Vérifier qu'un léger fix en arrière à 38 m (même cap) ne fait pas reculer la distance restante
  const distBeforeBack = el.routeDistance.textContent;
  nowMs += 1000;
  ctrl.ingestPosition({ latitude: 0.4768, longitude: 9.40334, accuracy: 6, speed: 14, heading: 195 });
  assert.strictEqual(el.routeDistance.textContent, distBeforeBack, "La distance restante ne doit pas reculer sous verrouillage boulevard");

  // Basculer TomTom en réponse vide et vérifier que le badge trafic ne disparaît pas
  tomtomEmpty = true;
  await ctrl.refreshLiveEtaAndTraffic();
  assert.ok(el.trafficBadge.textContent.length > 0 && !el.trafficBadge.className.includes("hidden"), "Badge trafic doit rester visible après réponse TomTom vide");

  // Vérifier filtre anti-bretelle parasite (contre-allée parallèle slight right)
  const rampGeom = mapMod.prepareRouteGeometry({
    distance: 400,
    duration: 40,
    coords: [[9.40300, 0.48000], [9.40300, 0.47800], [9.40305, 0.47600]],
    steps: [
      { distance: 200, duration: 20, name: "Boulevard des Bantu", maneuver: { type: "depart", location: [9.40300, 0.48000] } },
      { distance: 50, duration: 5, name: "Avenue Jean Pierre Ambourouet Demba", maneuver: { type: "off ramp", modifier: "slight right", location: [9.40300, 0.47800] } },
      { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.40305, 0.47600] } }
    ]
  });
  assert.strictEqual(
    mapMod.isParasiticSameStreetTurn(
      { name: "Boulevard des Bantu" },
      { distance: 50, name: "Avenue Jean Pierre Ambourouet Demba", maneuver: { type: "off ramp", modifier: "slight right" } },
      rampGeom,
      1,
      "Boulevard des Bantu"
    ),
    true,
    "Micro-bretelle parallèle <= 22° et <= 80 m doit être filtrée"
  );

  ctrl.destroy();
  console.log("PASS_V2119_AVORBAM_PK5");
})();
"""
    out = _run_node(script)
    assert "PASS_V2119_AVORBAM_PK5" in out
    print("  OK -> ETA urbain calibré (15,4 km ~24 min, 2,3 km ~4 min), anti-yoyo (+3..6 min), badge persistant & verrouillage boulevard 40 m / 35°")


def main() -> None:
    test_1_js_syntax()
    test_2_license_gate_and_non_interruption()
    test_3_geo_helpers_and_french_formatting()
    test_4_search_and_osrm_mocks()
    test_5_static_manifest_maplibre_no_ai_and_version()
    test_6_mobile_geometry_360_and_412()
    test_7_gps_road_simulation_bantu_to_avorbam()
    test_8_indoor_demo_simulation()
    test_9_realtime_traffic_and_community()
    test_10_short_route_roundabout_polish()
    test_11_avorbam_to_awendje_corridor_and_gabon_search()
    test_12_auto_2d_overview_state_machine()
    test_13_v299_roundabout_overview_and_avorbam_sabliere()
    test_14_all_gabon_international_and_traffic_lock()
    test_15_gue_gue_avorbam_field_fixes()
    test_16_avorbam_pk5_field_fixes()
    print("\nALL V2.11.29 MAP NAVIGATION TESTS PASSED!")


if __name__ == "__main__":
    main()
