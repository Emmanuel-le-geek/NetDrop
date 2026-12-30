"""Suite rapide anti-régression permanente NetDrop.

Exécution :
    python -m unittest tests/test_regressions.py -v
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browser_adblock import AdBlocker, is_youtube_media_safe_url
from browser_view import (
    SitePermissionsStore,
    _normalize_origin,
    apply_origin_permissions_to_webview,
    normalize_site_origin,
)
from security_shield import (
    SecurityThreatShield,
    is_safe_whitelisted_url,
    is_tracker_request,
    is_youtube_essential_url,
    is_youtube_media_whitelisted_url,
    strip_tracking_params,
)


class _FakeProfile:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def SetPermissionStateAsync(self, kind: object, origin: str, state: object) -> None:
        self.calls.append((str(kind), str(origin), str(state)))


class _FakeWebView2:
    def __init__(self) -> None:
        self.Profile = _FakeProfile()
        self.cdp_calls: list[tuple[str, dict]] = []

    def CallDevToolsProtocolMethodAsync(self, method: str, params_json: str) -> None:
        self.cdp_calls.append((str(method), json.loads(params_json or "{}")))


class TestAntiRegressionRulesFiles(unittest.TestCase):
    def test_rules_and_mirror_exist_and_list_protected_fixes(self) -> None:
        rule_path = ROOT / ".agent" / "rules" / "anti-regression.md"
        mirror_path = ROOT / "PROTECTED_FIXES.md"
        self.assertTrue(rule_path.is_file(), f"Fichier manquant : {rule_path}")
        self.assertTrue(mirror_path.is_file(), f"Fichier manquant : {mirror_path}")

        rule_txt = rule_path.read_text(encoding="utf-8")
        mirror_txt = mirror_path.read_text(encoding="utf-8")

        self.assertIn("trigger: always_on", rule_txt)
        for token in (
            "ytimg.com",
            "_normalize_origin",
            "Awen",
            "Avor",
            "Heading-Up",
            "netdrop.pages.dev",
            "NetDrop.exe",
            "tests/test_regressions.py",
        ):
            self.assertIn(token, rule_txt, f"Mot-clé '{token}' absent de .agent/rules/anti-regression.md")
            self.assertIn(token, mirror_txt, f"Mot-clé '{token}' absent de PROTECTED_FIXES.md")


class TestYouTubeThumbnailWhitelistRegression(unittest.TestCase):
    def test_ytimg_ggpht_and_signed_params_never_blocked_or_stripped(self) -> None:
        yt_page = "https://www.youtube.com/"
        thumb = "https://i.ytimg.com/vi/adPub123456/hq720.jpg?sqp=-oaymwEc&rs=AOn4CL"
        urls = [
            thumb,
            "https://ytimg.com/vi/adPub123456/default.jpg?sqp=-oaymwEc&rs=AOn4CL",
            "https://i1.ytimg.com/vi/adsPub999/mqdefault.jpg?sqp=-oaymwEc&rs=AOn4CL",
            "https://i9.ytimg.com/vi_webp/pubAd0001/maxresdefault.webp?sqp=-oaymwEc&rs=AOn4CL",
            "https://yt3.ggpht.com/ytc/adpub_avatar=s68-c-k",
            "https://rr1---sn-4g5ednsy.googlevideo.com/videoplayback?expire=123&id=adpub",
        ]

        blocker = AdBlocker(enabled=True)
        blocker._path_tokens = blocker._path_tokens + ("ad", "ads", "pub", "/vi/", "/hq720")

        with tempfile.TemporaryDirectory() as td:
            shield = SecurityThreatShield(cache_path=Path(td) / "threat_domains.json")
            shield.set_domains_for_testing([
                "ytimg.com",
                "i.ytimg.com",
                "i1.ytimg.com",
                "i9.ytimg.com",
                "yt3.ggpht.com",
                "rr1---sn-4g5ednsy.googlevideo.com",
            ])

            for u in urls:
                with self.subTest(url=u):
                    self.assertTrue(is_youtube_media_whitelisted_url(u))
                    self.assertTrue(is_youtube_essential_url(u))
                    self.assertTrue(is_safe_whitelisted_url(u))
                    self.assertTrue(is_youtube_media_safe_url(u))
                    self.assertFalse(blocker.is_ad_domain(u))
                    self.assertFalse(blocker.is_ad_url(u, yt_page))
                    self.assertFalse(is_tracker_request(u, yt_page))
                    is_bad, _ = shield.is_threat_url(u)
                    self.assertFalse(is_bad)

        cleaned, removed = strip_tracking_params(thumb)
        self.assertEqual(removed, 0)
        self.assertEqual(cleaned, thumb)
        self.assertIn("sqp=-oaymwEc", cleaned)
        self.assertIn("rs=AOn4CL", cleaned)

        # Les vraies publicités restent bloquées
        self.assertTrue(blocker.is_ad_url("https://googleads.g.doubleclick.net/pagead/ads", yt_page))
        self.assertTrue(blocker.is_ad_url("https://www.youtube.com/api/stats/ads?ns=yt", yt_page))

    def test_zero_com_fast_path_and_youtube_carveout(self) -> None:
        bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        req_start = bv_src.index("def _patched_web_resource_request(")
        req_snippet = bv_src[req_start : req_start + 1200]
        self.assertIn("if is_youtube_media_whitelisted_url(req_uri):", req_snippet)
        self.assertLess(req_snippet.index("is_youtube_media_whitelisted_url(req_uri)"), req_snippet.index("req_ref ="))

        resp_start = bv_src.index("def _on_resp_received(")
        resp_snippet = bv_src[resp_start : resp_start + 450]
        self.assertIn("is_youtube_media_whitelisted_url(req_uri)", resp_snippet)
        self.assertIn("def _patched_web_resource_response(", bv_src)

        ab_src = (ROOT / "browser_adblock.py").read_text(encoding="utf-8")
        self.assertIn("if (isYouTubePage() || isMetaAppPage())", ab_src)
        self.assertIn("recoverYouTubeThumbnails", ab_src)


class TestPermissionPersistenceAndStaRegression(unittest.TestCase):
    def test_normalize_origin_and_store_persistence(self) -> None:
        self.assertEqual(_normalize_origin("https://web.whatsapp.com/send?phone=123"), "https://web.whatsapp.com")
        self.assertEqual(normalize_site_origin("https://web.whatsapp.com:443/"), "https://web.whatsapp.com")
        self.assertEqual(_normalize_origin("http://example.com:80/test"), "http://example.com")
        self.assertEqual(_normalize_origin("HTTP://LOCALHOST:8080/watch?v=1"), "http://localhost:8080")
        self.assertEqual(_normalize_origin("about:blank"), "")

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "site_permissions.json"
            store = SitePermissionsStore(path=p)
            self.assertTrue(store.set("https://web.whatsapp.com/chat", "Notifications", "allow"))
            self.assertTrue(store.set("https://www.youtube.com/watch?v=abc", "Camera", "allow"))
            self.assertTrue(store.set("https://www.youtube.com/watch?v=abc", "Microphone", "allow"))

            raw = json.loads(p.read_text(encoding="utf-8"))
            self.assertIn("https://web.whatsapp.com", raw)
            self.assertNotIn("https://web.whatsapp.com/", raw)

            reloaded = SitePermissionsStore(path=p)
            self.assertEqual(reloaded.get("https://web.whatsapp.com/", "Notifications"), "allow")
            self.assertEqual(reloaded.get("https://www.youtube.com/shorts/1", "Camera"), "allow")
            self.assertEqual(reloaded.get("https://www.youtube.com/shorts/1", "Microphone"), "allow")

    def test_triple_sync_and_no_cmd_loop_evaluate_js_deadlock(self) -> None:
        cwv = _FakeWebView2()
        res = apply_origin_permissions_to_webview(
            cwv,
            "https://web.whatsapp.com/send?phone=123",
            {"Notifications": "allow", "Camera": "allow", "Microphone": "allow"},
        )
        self.assertEqual(res["origin"], "https://web.whatsapp.com")
        self.assertEqual(
            cwv.Profile.calls,
            [
                ("Notifications", "https://web.whatsapp.com", "Allow"),
                ("Camera", "https://web.whatsapp.com", "Allow"),
                ("Microphone", "https://web.whatsapp.com", "Allow"),
            ],
        )
        self.assertEqual(
            cwv.cdp_calls,
            [
                (
                    "Browser.grantPermissions",
                    {
                        "origin": "https://web.whatsapp.com",
                        "permissions": ["notifications", "videoCapture", "audioCapture"],
                    },
                )
            ],
        )

        cwv_reset = _FakeWebView2()
        apply_origin_permissions_to_webview(
            cwv_reset,
            "https://www.youtube.com/watch?v=abc",
            {"Notifications": "deny"},
            all_perms_by_origin={
                "https://web.whatsapp.com": {"Notifications": "allow"},
                "https://www.youtube.com": {"Notifications": "deny"},
            },
        )
        self.assertEqual(cwv_reset.cdp_calls[0], ("Browser.resetPermissions", {}))
        self.assertEqual(
            cwv_reset.cdp_calls[1],
            ("Browser.grantPermissions", {"origin": "https://web.whatsapp.com", "permissions": ["notifications"]}),
        )

        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        for needle in (
            "perm_args.SavesInProfile = True",
            "perm_args.Handled = True",
            "pa.SavesInProfile = True",
            "pa.Handled = True",
            "def _run_on_tab_ui(",
            "def _exec_js_nonblocking(",
        ):
            self.assertIn(needle, src)

        cmd_start = src.index("def _cmd_loop() -> None:")
        cmd_end = (
            src.index("def _on_worker_exit(", cmd_start)
            if "def _on_worker_exit(" in src[cmd_start:]
            else src.index('elif action == "download_current"', cmd_start)
        )
        cmd_body = src[cmd_start:cmd_end]
        for sym in (
            'elif action == "back"',
            'elif action == "forward"',
            'elif action == "reload"',
            'elif action == "stop"',
            'elif action == "set_native_float_overlay"',
            'elif action == "set_adblock"',
            'elif action == "set_mute"',
            'elif action == "set_zoom"',
        ):
            idx = cmd_body.index(sym)
            next_idx = cmd_body.find("\n                elif action", idx + len(sym))
            chunk = cmd_body[idx : (next_idx if next_idx > 0 else len(cmd_body))]
            self.assertNotIn("evaluate_js(", chunk, f"{sym} ne doit jamais appeler evaluate_js() en synchrone")


class TestAndroidMap3DRegressions(unittest.TestCase):
    def test_map_nav_js_syntax(self) -> None:
        map_js = ROOT / "web-mobile" / "map_nav.js"
        r = subprocess.run(["node", "--check", str(map_js)], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_map_search_keyboard_gps_heading_up_and_traffic(self) -> None:
        map_js = ROOT / "web-mobile" / "map_nav.js"
        styles_css = ROOT / "web-mobile" / "styles.css"

        # Vérifications statiques CSS / JS
        css = styles_css.read_text(encoding="utf-8")
        self.assertRegex(css, r"body\.map-search-focused\s+\.tab-bar\s*\{[^}]*display:\s*none\s*!important;")
        self.assertIn("body.map-search-focused .map-fab-stack", css)
        self.assertIn("@media (max-height: 480px)", css)

        js_src = map_js.read_text(encoding="utf-8")
        for needle in (
            "proj.alongDist >= progressAlongDist",
            'rotationAlignment: "map"',
            'pitchAlignment: "map"',
            'y="7.8"',
            'fill="#DC2626"',
            'map.getLayer(LAYER_TRAFFIC_TILES)',
            'LAYER_ROUTE_TRAFFIC_SEGMENTS',
        ):
            self.assertIn(needle, js_src, f"Garde-fou manquant dans web-mobile/map_nav.js : {needle}")

        script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function makeClassList(initial = []) {
  const s = new Set(initial);
  return {
    add: (...cs) => cs.forEach((c) => String(c).split(/\s+/).filter(Boolean).forEach((k) => s.add(k))),
    remove: (...cs) => cs.forEach((c) => String(c).split(/\s+/).filter(Boolean).forEach((k) => s.delete(k))),
    toggle: (c, force) => {
      const next = typeof force === "boolean" ? force : !s.has(c);
      if (next) s.add(c); else s.delete(c);
      return next;
    },
    contains: (c) => s.has(c),
  };
}

function makeEl(id = "", initialClasses = []) {
  const listeners = {};
  let _innerHtml = "";
  const el = {
    id,
    value: "",
    textContent: "",
    className: "",
    disabled: false,
    children: [],
    style: {},
    classList: makeClassList(initialClasses),
    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatch: (ev, data) => { (listeners[ev] || []).forEach((fn) => fn(data || {})); },
    appendChild: (c) => { el.children.push(c); return c; },
    querySelectorAll: () => [],
    setAttribute: () => {},
    removeAttribute: () => {},
    getAttribute: () => "",
    getBoundingClientRect: () => ({ width: 360, height: 640 }),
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
  // 1. Recherche biaisée Libreville : "Awen" -> Awendjé, "Avor" -> Avorbam
  assert.strictEqual(MN.DEFAULT_CENTER.label, "Libreville, Gabon");
  const hangingFetch = () => new Promise(() => {});

  const t0 = Date.now();
  const resAwen = await MN.searchDestinations("Awen", {
    lat: 0.497, lng: 9.393, fetchFn: hangingFetch, searchTimeoutMs: 120, nominatimTimeoutMs: 120,
  });
  assert.ok(Date.now() - t0 < 600, "Timeout Awen trop long");
  assert.ok(resAwen.length > 0 && resAwen[0].name === "Awendjé", "Awen doit renvoyer Awendjé en #1");

  const t1 = Date.now();
  const resAvor = await MN.searchDestinations("Avor", {
    lat: 0.497, lng: 9.393, fetchFn: hangingFetch, searchTimeoutMs: 120, nominatimTimeoutMs: 120,
  });
  assert.ok(Date.now() - t1 < 600, "Timeout Avor trop long");
  assert.ok(resAvor.length > 0 && resAvor[0].name === "Avorbam", "Avor doit renvoyer Avorbam en #1");

  // 2. Overlay clavier (body.map-search-focused)
  const kbCtrl = MN.createMapController({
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
  kbCtrl.runSearch("Awen");
  assert.strictEqual(byId["map-search-results"].classList.contains("hidden"), false, "Résultats locaux doivent s'ouvrir à 0 ms");
  assert.strictEqual(byId["map-search-results"].children[0].children[0].textContent, "Awendjé");
  doc.activeElement = byId["input-map-search"];
  byId["input-map-search"].dispatch("focus");
  assert.strictEqual(doc.body.classList.contains("map-search-focused"), true);
  byId["map-canvas"].dispatch("pointerdown");
  assert.strictEqual(byId["map-search-results"].classList.contains("hidden"), true);
  assert.strictEqual(doc.body.classList.contains("map-search-focused"), false);
  doc.activeElement = byId["input-map-search"];
  byId["input-map-search"].dispatch("focus");
  byId["btn-map-search-clear"].dispatch("click");
  assert.strictEqual(doc.body.classList.contains("map-search-focused"), false);
  kbCtrl.destroy();

  // 3. Filtrage GPS anti-saut arrière + non-recul de la distance restante
  const prevFix = { lat: 0.4700, lng: 9.4030, accuracy: 8 };
  assert.strictEqual(MN.isAberrantGpsFix(prevFix, { lat: 0.4701, lng: 9.4030, accuracy: 80 }, 1000), true);
  assert.strictEqual(MN.isAberrantGpsFix(prevFix, { lat: 0.4716, lng: 9.4030, accuracy: 8 }, 1000), true);
  assert.strictEqual(MN.isAberrantGpsFix(prevFix, { lat: 0.47012, lng: 9.4030, accuracy: 8 }, 1000), false);

  assert.strictEqual(MN.evaluateHighwayMapMatch({ perpDist: 38, segBearing: 180 }, 195, 14, 35).locked, true);
  assert.strictEqual(MN.evaluateHighwayMapMatch({ perpDist: 45, segBearing: 180 }, 180, 14, 35).locked, false);
  assert.strictEqual(MN.evaluateHighwayMapMatch({ perpDist: 38, segBearing: 180 }, 240, 14, 35).locked, false);

  const blvdCoords = [
    [9.40300, 0.48000],
    [9.40300, 0.47000],
    [9.40300, 0.46000],
    [9.40300, 0.45000],
    [9.40300, 0.43800],
  ];
  const blvdSteps = [
    { distance: 4670, duration: 420, name: "Boulevard des Bantu", maneuver: { type: "depart", location: [9.40300, 0.48000] } },
    { distance: 0, duration: 0, name: "", maneuver: { type: "arrive", location: [9.40300, 0.43800] } },
  ];
  let nowMs = 1000000;
  const navEl = {
    lockedView: makeEl(), activeView: makeEl(), canvas: makeEl(),
    navBanner: makeEl(), navBannerIcon: makeEl(), navInstruction: makeEl(), navStepDist: makeEl(),
    routePanel: makeEl(), routeDuration: makeEl(), routeDistance: makeEl(),
    routeEta: makeEl(), routeDestLabel: makeEl(), routeAltHint: makeEl(), trafficBadge: makeEl(),
    btnStartNav: makeEl(), btnToggle3d: makeEl(), btnTraffic: makeEl(),
  };
  const navCtrl = MN.createMapController({
    el: navEl,
    getLicenseStatus: () => ({ is_pro: true, tier: "pro" }),
    nowFn: () => nowMs,
    fetchFn: async (url) => {
      if (url.includes("/api/traffic/")) return { ok: true, json: async () => ({ available: false, routes: [], incidents: [], reports: [], slow_cells: [] }) };
      return {
        ok: true,
        json: async () => ({
          code: "Ok",
          routes: [{ distance: 4670, duration: 240, geometry: { coordinates: blvdCoords }, legs: [{ steps: blvdSteps, summary: "Boulevard des Bantu" }] }],
        }),
      };
    },
    onToast: () => {},
  });
  navCtrl.ingestPosition({ latitude: 0.48000, longitude: 9.40300, accuracy: 6, speed: 12, heading: 180 });
  navCtrl.chooseDestination({ name: "PK5", lat: 0.43800, lng: 9.40300 });
  await new Promise((r) => setTimeout(r, 60));
  navCtrl.startNavigation();
  nowMs += 1500;
  navCtrl.ingestPosition({ latitude: 0.4760, longitude: 9.40300, accuracy: 6, speed: 14, heading: 180 });
  const distBeforeBack = navEl.routeDistance.textContent;
  nowMs += 1000;
  navCtrl.ingestPosition({ latitude: 0.4775, longitude: 9.40300, accuracy: 6, speed: 14, heading: 180 });
  assert.strictEqual(navEl.routeDistance.textContent, distBeforeBack, "La distance restante ne doit pas reculer");
  navCtrl.destroy();

  // 4. Mode 3D Heading-Up
  assert.strictEqual(MN.computeRelativeCarAngle(180, 180), 0);
  assert.strictEqual(MN.computeRelativeCarAngle(90, 90), 0);
  assert.strictEqual(MN.computeRelativeCarAngle(10, 350), 20);
  assert.strictEqual(MN.computeRelativeCarAngle(350, 10), -20);

  // 5. Couche trafic visible & badge persistant
  assert.ok(MN.LAYER_TRAFFIC_TILES && MN.LAYER_ROUTE_TRAFFIC_SEGMENTS);
  const routeObj = {
    provider: "osrm",
    trafficLive: false,
    distance: 4670,
    duration: 450,
    coords: blvdCoords,
  };
  const geom = MN.prepareRouteGeometry(routeObj);
  const feats = MN.buildRouteTrafficOverlayFeatures(
    routeObj,
    geom,
    { segIdx: 0, alongDist: 800, projLng: 9.40300, projLat: 0.47280 },
    [],
    "heavy"
  );
  assert.ok(feats.length >= 1, "Au moins 1 segment trafic doit être généré");
  const segColor = feats[0].properties && feats[0].properties.color;
  assert.ok(segColor === "#F59E0B" || segColor === "#EF4444", "Couleur trafic inattendue: " + segColor);
  const trafficBadge = MN.resolvePersistentTrafficBadge(null, {}, null, true);
  assert.strictEqual(trafficBadge && trafficBadge.text, "Estimation");
  assert.strictEqual(trafficBadge && trafficBadge.tone, "estimate");

  console.log("MAP_REGRESSIONS_OK");
  process.exit(0);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        r = subprocess.run(["node", "-e", script, str(map_js)], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr + "\n" + r.stdout)
        self.assertIn("MAP_REGRESSIONS_OK", r.stdout)


class TestDistributionAndWebsiteRegressions(unittest.TestCase):
    def test_no_portable_exe_and_official_pages_dev_url(self) -> None:
        portable_re = re.compile(r"(?<!_)NetDrop\.exe", re.IGNORECASE)
        checked_files = [
            ROOT / "README.md",
            ROOT / "docs" / "index.html",
            ROOT / "docs" / "script.js",
            ROOT / "docs" / "styles.css",
        ]
        for path in checked_files:
            content = path.read_text(encoding="utf-8")
            self.assertIsNone(
                portable_re.search(content),
                f"Référence portable interdite 'NetDrop.exe' trouvée dans {path.name}",
            )

        for prod_file in (ROOT / "README.md", ROOT / "docs" / "index.html", ROOT / "docs" / "script.js"):
            content = prod_file.read_text(encoding="utf-8")
            self.assertNotIn(
                "emmanuel-le-geek.github.io/NetDrop",
                content,
                f"Ancienne URL GitHub Pages trouvée dans {prod_file.name}",
            )
            self.assertIn("NetDrop_Setup.exe", content)
            self.assertIn("NetDrop.apk", content)

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        index_html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        self.assertIn("https://netdrop.pages.dev", readme)
        for tag in (
            'rel="canonical" href="https://netdrop.pages.dev/"',
            'property="og:url" content="https://netdrop.pages.dev/"',
            'property="og:image" content="https://netdrop.pages.dev/assets/og-card.png"',
            'name="twitter:url" content="https://netdrop.pages.dev/"',
            'name="twitter:image" content="https://netdrop.pages.dev/assets/og-card.png"',
        ):
            self.assertIn(tag, index_html, f"Balise manquante dans docs/index.html : {tag}")


if __name__ == "__main__":
    unittest.main()
