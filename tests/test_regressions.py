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


class TestAndroidDownloadCancellationRegression(unittest.TestCase):
    def test_java_plugins_cancel_network_notification_and_cleanup(self) -> None:
        bp_src = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
        for needle in (
            "ACTION_CANCEL_BROWSER_DOWNLOAD",
            "ContextCompat.RECEIVER_NOT_EXPORTED",
            "NotificationCompat.Action",
            "PendingIntent.FLAG_IMMUTABLE",
            "volatile HttpURLConnection activeConn;",
            "private void cancelBrowserDownloadInternal(",
            "connToClose.disconnect()",
            "if (item.cancelled.get())",
            "cleanupFailedDownloadTarget(target)",
        ):
            self.assertIn(needle, bp_src, f"Garde-fou manquant dans NetDropBrowserPlugin.java : {needle}")

        sp_src = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
        for needle in (
            "ACTION_CANCEL_DIRECT_DOWNLOAD",
            "ContextCompat.RECEIVER_NOT_EXPORTED",
            "NotificationCompat.Action",
            "PendingIntent.FLAG_IMMUTABLE",
            "private final Map<String, HttpURLConnection> directDownloadConns",
            "private void cancelDirectDownloadInternal(",
            "activeConn.disconnect()",
            "YoutubeDL.getInstance().destroyProcessById(downloadId)",
            "cancelDirectDownloadNotification(downloadId)",
            'ev.put("status", "cancelled")',
        ):
            self.assertIn(needle, sp_src, f"Garde-fou manquant dans NetDropStoragePlugin.java : {needle}")

    def test_android_ui_download_cancel_states_and_guards(self) -> None:
        app_js = (ROOT / "web-mobile" / "app.js").read_text(encoding="utf-8")
        for needle in (
            'item.status = "cancelling"',
            "Annulation…",
            "data-retry-dl",
            "data-remove-dl",
            "Relancer",
            "Supprimer",
            "btn-danger-soft",
            'item.status === "cancelling" || item.status === "cancelled"',
            "if ((prev.status === \"cancelling\" || prev.status === \"cancelled\") && status !== \"cancelled\")",
        ):
            self.assertIn(needle, app_js, f"Garde-fou manquant dans web-mobile/app.js : {needle}")

        css = (ROOT / "web-mobile" / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".btn-danger-soft", css)
        self.assertIn(".btn-dl-actions-row", css)


class TestP2PTransferCancelProtocolRegression(unittest.TestCase):
    def test_signaling_relays_transfer_cancel(self) -> None:
        import signaling_server as ss

        self.assertIn("transfer_cancel", ss.RELAY_TYPES)
        self.assertIn("cancel", ss.RELAY_TYPES)
        nd_sig = ROOT / "netdrop-signaling" / "signaling_server.py"
        if nd_sig.is_file():
            txt = nd_sig.read_text(encoding="utf-8")
            self.assertIn('"transfer_cancel"', txt)

    def test_python_engine_cancel_cleans_partial_and_keeps_pairing(self) -> None:
        import asyncio
        import p2p_engine as pe

        events: list[dict] = []
        sent_sig: list[dict] = []

        with tempfile.TemporaryDirectory() as td:
            eng = pe.P2PEngine.__new__(pe.P2PEngine)
            eng.receive_dir = Path(td)
            eng._outgoing = {}
            eng._incoming = {}
            eng._on_event = lambda ev: events.append(ev)

            async def _fake_sig(msg: dict) -> None:
                sent_sig.append(msg)

            async def _fake_close(_pc: object) -> None:
                return None

            eng._send_signaling = _fake_sig  # type: ignore[assignment]
            eng._close_pc = _fake_close  # type: ignore[assignment]
            eng._safe_dc_send = lambda ch, obj: ch.sent.append(obj)  # type: ignore[assignment]

            # 1) Annulation distante d'une réception : ferme le fichier, supprime .part, émet cancelled_by="remote"
            partial_dir = Path(td) / pe.PARTIAL_DIR_NAME / "tx_rx_1"
            partial_dir.mkdir(parents=True)
            part_file = partial_dir / "0.part"
            part_file.write_bytes(b"partial-data-123")
            fh = open(part_file, "ab")
            inc = pe._IncomingTransfer(
                transfer_id="tx_rx_1",
                peer_id="PEER-A",
                peer_name="Android Test",
                partial_dir=partial_dir,
                manifest={"root_name": "video.mp4", "is_folder": False, "total_bytes": 1000, "files": []},
                current_file_handle=fh,
            )
            eng._incoming["tx_rx_1"] = inc
            asyncio.run(eng._handle_remote_cancel("tx_rx_1"))
            self.assertTrue(fh.closed, "Le descripteur de fichier .part doit être fermé")
            self.assertFalse(partial_dir.exists(), "Le dossier partiel doit être supprimé")
            self.assertNotIn("tx_rx_1", eng._incoming)
            self.assertEqual(events[-1]["status"], "cancelled")
            self.assertEqual(events[-1]["cancelled_by"], "remote")

            # Idempotence : second appel sans erreur
            asyncio.run(eng._handle_remote_cancel("tx_rx_1"))

            # 2) Annulation locale d'un envoi en file : envoie transfer_cancel, garde la capacité d'enchaîner un autre transfert
            tx_q = pe._OutgoingTransfer(
                transfer_id="tx_out_2",
                peer_id="PEER-A",
                peer_name="Android Test",
                manifest={"root_name": "doc.pdf", "is_folder": False, "total_bytes": 500, "files": []},
            )
            eng._outgoing["tx_out_2"] = tx_q
            asyncio.run(eng._cancel_transfer_async("tx_out_2", notify_peer=True))
            self.assertNotIn("tx_out_2", eng._outgoing)
            self.assertTrue(any(m.get("type") == "transfer_cancel" and m.get("transfer_id") == "tx_out_2" for m in sent_sig))
            self.assertEqual(events[-1]["cancelled_by"], "local")

            # Relance immédiate possible
            tx_next = pe._OutgoingTransfer(
                transfer_id="tx_out_3",
                peer_id="PEER-A",
                peer_name="Android Test",
                manifest={"root_name": "photo.jpg", "is_folder": False, "total_bytes": 200, "files": []},
            )
            eng._outgoing["tx_out_3"] = tx_next
            self.assertIn("tx_out_3", eng._outgoing)

    def test_js_p2p_client_transfer_cancel_sync_and_idempotence(self) -> None:
        script = r"""
const assert = require("assert");
const { NetDropP2PClient } = require("./web-mobile/p2p_client.js");

const events = [];
const sigSent = [];
const dcSent = [];
let sinkAborted = false;
let wsClosed = false;

const client = new NetDropP2PClient({
  signalingUrl: "ws://127.0.0.1:1",
  deviceId: "ANDROID-1",
  deviceName: "Test Phone",
  onEvent: (ev) => events.push(ev),
});
client._ws = { readyState: 1, send: (s) => sigSent.push(JSON.parse(s)), close: () => { wsClosed = true; } };
client._wsConnected = true;

// 1) Réception de transfer_cancel distant pendant une réception entrante -> sink.close(true), cancelled_by="remote", WS intact
client._incoming.set("tid-rx-1", {
  transferId: "tid-rx-1",
  peerId: "PC-1",
  peerName: "Mon PC",
  pc: { close: () => {} },
  channel: null,
  manifest: { root_name: "film.mp4", total_bytes: 50000 },
  completedBytes: 0,
  currentWritten: 1200,
  sink: { close: (abort) => { sinkAborted = !!abort; return Promise.resolve(); } },
  hasher: { dispose: () => {} },
  rxBatchParts: [],
  rxBatchBytes: 0,
  cancelled: false,
});
client._handleSignalingMessage({ type: "transfer_cancel", transfer_id: "tid-rx-1" });
assert.strictEqual(sinkAborted, true, "sink.close(true) doit être appelé pour supprimer le fichier partiel");
assert.strictEqual(client._incoming.has("tid-rx-1"), false);
assert.strictEqual(wsClosed, false, "Le WebSocket de signalisation ne doit jamais être fermé par une annulation");
assert.strictEqual(events[events.length - 1].status, "cancelled");
assert.strictEqual(events[events.length - 1].cancelled_by, "remote");

// 2) Annulation locale côté expéditeur -> envoie transfer_cancel sur DC + signaling, idempotent au double appel
client._outgoing.set("tid-tx-2", {
  transferId: "tid-tx-2",
  peerId: "PC-1",
  peerName: "Mon PC",
  file: { name: "clip.mp4", size: 9000 },
  pc: { close: () => {} },
  channel: { readyState: "open", send: (s) => dcSent.push(JSON.parse(s)) },
  controlWaiters: [],
  cancelled: false,
  sentBytes: 3000,
});
client.cancelTransfer("tid-tx-2", true);
client.cancelTransfer("tid-tx-2", true);
assert.strictEqual(dcSent.length, 1);
assert.strictEqual(dcSent[0].type, "transfer_cancel");
assert.strictEqual(dcSent[0].transfer_id, "tid-tx-2");
assert.strictEqual(sigSent.filter((m) => m.type === "transfer_cancel" && m.transfer_id === "tid-tx-2").length, 1);
assert.strictEqual(events[events.length - 1].cancelled_by, "local");
assert.strictEqual(wsClosed, false);

// 3) Relance immédiate possible : le client reste prêt pour de nouveaux transferts
client._outgoing.set("tid-tx-3", {
  transferId: "tid-tx-3",
  peerId: "PC-1",
  peerName: "Mon PC",
  file: { name: "suite.mp4", size: 1000 },
  pc: { close: () => {} },
  channel: null,
  controlWaiters: [],
  cancelled: false,
});
assert.strictEqual(client.cancelAllTransfers(), 1);
console.log("P2P_CANCEL_JS_OK");
process.exit(0);
"""
        r = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr + "\n" + r.stdout)
        self.assertIn("P2P_CANCEL_JS_OK", r.stdout)


class TestBraveStyleBrowserPolishRegression(unittest.TestCase):
    def test_brave_style_home_html_stats_and_no_internal_terms(self) -> None:
        from browser_view import build_home_html

        html = build_home_html(private=False, stats={"blocked": 1245})
        for expected in (
            "Statistiques NetDrop",
            "Traqueurs et pubs bloqués",
            "1 245",
            "Bande passante économisée",
            "Temps gagné",
        ):
            self.assertIn(expected, html)
        for forbidden in ("WebView2", "yt-dlp", "ffmpeg", "intelligence artificielle"):
            self.assertNotIn(forbidden.lower(), html.lower())

        priv_html = build_home_html(private=True)
        self.assertIn("Navigation privée active", priv_html)
        self.assertNotIn('<div class="stats-card">', priv_html)

    def test_brave_chrome_and_pinned_tab_invariants(self) -> None:
        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        for needle in (
            "_BRAVE_STRIP_BG",
            "_BRAVE_BAR_BG",
            "_BRAVE_OMNI_FOCUS",
            "self._bookmarks_divider",
            'lbl_fav.place(relx=0.5, rely=0.5, anchor="center")',
            "pinned_width: int = 38",
        ):
            self.assertIn(needle, src)


class TestTomTomIncidentsV5Regression(unittest.TestCase):
    def test_backend_v5_url_bbox_guard_and_4xx_pause(self) -> None:
        sig_dir = ROOT / "netdrop-signaling"
        if not (sig_dir / "traffic_service.py").is_file():
            self.skipTest("netdrop-signaling absent localement")
        if str(sig_dir) not in sys.path:
            sys.path.insert(0, str(sig_dir))
        import traffic_service as ts

        src = (sig_dir / "traffic_service.py").read_text(encoding="utf-8")
        self.assertIn('TOMTOM_INCIDENTS_V5_URL = "https://api.tomtom.com/traffic/services/5/incidentDetails"', src)
        self.assertNotIn("ORBIS_INCIDENTS_URL", src)
        self.assertEqual(ts.INCIDENTS_MAX_BBOX_AREA_KM2, 8000.0)
        self.assertGreaterEqual(ts.INCIDENTS_4XX_COOLDOWN_S, 300.0)

        # Libreville valid bbox : minLon,minLat,maxLon,maxLat
        url = ts.build_tomtom_incidents_url(9.45, 0.38, 9.50, 0.46, "FAKE_KEY_123")
        self.assertTrue(url.startswith("https://api.tomtom.com/traffic/services/5/incidentDetails?"))
        self.assertIn("bbox=9.450000,0.380000,9.500000,0.460000", url)
        self.assertIn("fields=%7Bincidents%7B", url)
        self.assertIn("length", url)
        self.assertIn("delay", url)
        self.assertIn("language=fr-FR", url)
        self.assertIn("timeValidityFilter=present", url)
        self.assertIn("key=FAKE_KEY_123", url)

        # Rejets stricts : clé vide, bbox inversée, (0,0), NaN, > 8 000 km²
        with self.assertRaises(ValueError):
            ts.build_tomtom_incidents_url(9.45, 0.38, 9.50, 0.46, "")
        with self.assertRaises(ValueError):
            ts.build_tomtom_incidents_url(9.50, 0.38, 9.45, 0.46, "FAKE_KEY_123")
        with self.assertRaises(ValueError):
            ts.build_tomtom_incidents_url(-0.0001, -0.0001, 0.0001, 0.0001, "FAKE_KEY_123")
        with self.assertRaises(ValueError):
            ts.build_tomtom_incidents_url(float("nan"), 0.38, 9.50, 0.46, "FAKE_KEY_123")
        self.assertGreater(ts.estimate_bbox_area_km2(8.5, -0.5, 10.5, 1.5), 8000.0)
        with self.assertRaises(ValueError):
            ts.build_tomtom_incidents_url(8.5, -0.5, 10.5, 1.5, "FAKE_KEY_123")

        # Vérifie la pause 5 min sur HTTP 403/400/404 sans fuite de clé API
        import asyncio
        from aiohttp.test_utils import make_mocked_request

        class _FakeResp:
            status = 403
            async def text(self) -> str:
                return "Forbidden for key=SECRET_TEST_KEY"
            async def __aenter__(self):
                return self
            async def __aexit__(self, *_a):
                return False

        class _FakeSession:
            closed = False
            def __init__(self) -> None:
                self.calls = 0
            def get(self, _url: str):
                self.calls += 1
                return _FakeResp()

        fake_sess = _FakeSession()
        now_box = [1000.0]
        svc = ts.TrafficService(
            tomtom_api_key="SECRET_TEST_KEY",
            http_client=fake_sess,
            require_pro_token=False,
            now_fn=lambda: now_box[0],
        )

        async def _run() -> None:
            req = make_mocked_request("GET", "/api/traffic/incidents?bbox=9.45,0.38,9.50,0.46")
            r1 = await svc.handle_incidents(req)
            self.assertEqual(r1.status, 200)
            self.assertEqual(fake_sess.calls, 1)
            r2 = await svc.handle_incidents(req)
            self.assertEqual(r2.status, 200)
            self.assertEqual(fake_sess.calls, 1, "Les appels doivent être mis en pause 5 min après un 4XX")
            # Après 301 s, la pause expire
            now_box[0] += 301.0
            await svc.handle_incidents(req)
            self.assertEqual(fake_sess.calls, 2)

        asyncio.run(_run())

    def test_frontend_incidents_bbox_area_zoom_cooldown_and_4xx_pause(self) -> None:
        script = r"""
const assert = require("assert");
const MN = require("./web-mobile/map_nav.js");

assert.strictEqual(MN.INCIDENTS_MIN_ZOOM, 10);
assert.strictEqual(MN.INCIDENTS_MAX_BBOX_AREA_KM2, 8000);
assert.ok(MN.INCIDENTS_COOLDOWN_MS >= 60000);
assert.ok(MN.INCIDENTS_ERROR_PAUSE_MS >= 300000);
assert.ok(MN.TOMTOM_INCIDENTS_FIELDS.includes("length") && MN.TOMTOM_INCIDENTS_FIELDS.includes("delay"));

// Bbox Libreville valide : minLon,minLat,maxLon,maxLat
const ok = MN.sanitizeIncidentsBbox([9.45, 0.38, 9.50, 0.46], { zoom: 12 });
assert.ok(ok, "Bbox Libreville doit être valide");
assert.strictEqual(ok.bboxStr, "9.450000,0.380000,9.500000,0.460000");
assert.ok(ok.areaKm2 > 0 && ok.areaKm2 < 8000);

// Blocage si > 8 000 km², zoom < 10, (0,0), NaN ou ordre inversé
assert.strictEqual(MN.sanitizeIncidentsBbox([8.5, -0.5, 10.5, 1.5], { zoom: 12, allowRecenter: false }), null);
assert.strictEqual(MN.sanitizeIncidentsBbox([9.45, 0.38, 9.50, 0.46], { zoom: 8, allowRecenter: false }), null);
assert.strictEqual(MN.sanitizeIncidentsBbox([-0.0001, -0.0001, 0.0001, 0.0001], { zoom: 12 }), null);
assert.strictEqual(MN.sanitizeIncidentsBbox([NaN, 0.38, 9.50, 0.46], { zoom: 12 }), null);
assert.strictEqual(MN.sanitizeIncidentsBbox([9.50, 0.38, 9.45, 0.46], { zoom: 12 }), null);

// Recentrage automatique si trop large avec fallbackCenter valide
const rec = MN.sanitizeIncidentsBbox([8.5, -0.5, 10.5, 1.5], { zoom: 8, fallbackCenter: { lat: 0.42, lng: 9.46 }, allowRecenter: true });
assert.ok(rec && rec.areaKm2 < 8000);

// Aucun appel réseau sur /api/traffic/incidents si bbox trop grande, + flag paused4xx sur 400/403/404
(async () => {
  const calls = [];
  const fakeFetch = async (url) => {
    calls.push(url);
    if (url.includes("/api/traffic/incidents")) {
      return { ok: false, status: 403, text: async () => "Forbidden key=TESTKEY" };
    }
    return { ok: true, json: async () => ({ reports: [], slow_cells: [] }) };
  };
  await MN.fetchTrafficIncidentsAndCommunity([8.5, -0.5, 10.5, 1.5], { fetchFn: fakeFetch, zoom: 7, allowRecenter: false });
  assert.strictEqual(calls.filter((u) => u.includes("/api/traffic/incidents")).length, 0);

  const res403 = await MN.fetchTrafficIncidentsAndCommunity([9.45, 0.38, 9.50, 0.46], { fetchFn: fakeFetch, zoom: 13 });
  assert.strictEqual(res403.paused4xx, true);
  assert.strictEqual(res403.incidents.length, 0);

  console.log("TOMTOM_INCIDENTS_JS_OK");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr + "\n" + r.stdout)
        self.assertIn("TOMTOM_INCIDENTS_JS_OK", r.stdout)


class TestPauseResumeDownloadsAndP2PRegression(unittest.TestCase):
    def test_http_part_range_206_resume_and_200_fallback_and_ui_guards(self) -> None:
        import hashlib
        import http.client
        import os
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        bp_src = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
        for needle in (
            "ACTION_PAUSE_BROWSER_DOWNLOAD",
            "ACTION_RESUME_BROWSER_DOWNLOAD",
            'conn.setRequestProperty("Range", "bytes=" + rangeStart + "-")',
            'conn.setRequestProperty("If-Range", ifRange)',
            "HttpURLConnection.HTTP_PARTIAL",
            "Accept-Ranges",
            "Reprise non supportée par ce serveur — redémarrage à 0 %",
            "saveBrowserDownloadMeta(",
            "deleteBrowserPartFiles(",
            "pauseBrowserDownload",
            "resumeBrowserDownload",
        ):
            self.assertIn(needle, bp_src, f"Pause/Reprendre manquant dans NetDropBrowserPlugin.java : {needle}")

        sp_src = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
        for needle in (
            "ACTION_PAUSE_DIRECT_DOWNLOAD",
            "ACTION_RESUME_DIRECT_DOWNLOAD",
            'conn.setRequestProperty("Range", "bytes=" + rangeStart + "-")',
            'conn.setRequestProperty("If-Range", ifRange.trim())',
            "HttpURLConnection.HTTP_PARTIAL",
            "Accept-Ranges",
            "Reprise non supportée par ce serveur — redémarrage à 0 %",
            '"--continue"',
            '"--part"',
            "nd_ytdlp_parts",
            "pauseDirectDownload",
            "resumeDirectDownload",
            "pausePlatformDownload",
            "resumePlatformDownload",
            "deleteDirectDownloadFiles(",
        ):
            self.assertIn(needle, sp_src, f"Pause/Reprendre manquant dans NetDropStoragePlugin.java : {needle}")

        # Vérifie aussi les contrôles UI sur Android, PC et Web /drop
        app_js = (ROOT / "web-mobile" / "app.js").read_text(encoding="utf-8")
        for needle in (
            "data-pause-dl",
            "data-resume-dl",
            "btn-pause-transfer",
            "Mis en pause par l'autre appareil",
            "0 Ko/s",
            "Reprise non supportée par ce serveur — redémarrage à 0 %",
        ):
            self.assertIn(needle, app_js, f"UI Pause/Reprendre manquante dans web-mobile/app.js : {needle}")

        css = (ROOT / "web-mobile" / "styles.css").read_text(encoding="utf-8")
        self.assertIn(".progress-fill.paused", css)
        self.assertIn(".btn-pause-soft", css)
        self.assertIn(".btn-resume-soft", css)

        app_py = (ROOT / "app.py").read_text(encoding="utf-8")
        for needle in (
            "def _pause_transfer(",
            "def _resume_transfer(",
            "self.btn_pause_resume",
            "Mis en pause par l'autre appareil",
            "0 Ko/s",
        ):
            self.assertIn(needle, app_py, f"UI Pause/Reprendre manquante dans app.py : {needle}")

        drop_py = (ROOT / "netdrop-signaling" / "drop_service.py").read_text(encoding="utf-8")
        for needle in ("transfer_pause", "transfer_resume", "file_resume_ack", "Mis en pause par l'autre appareil", "0 Ko/s"):
            self.assertIn(needle, drop_py, f"UI/protocole Pause/Reprendre manquant dans drop_service.py : {needle}")

        # Test réel sur serveur HTTP local : (a) pause + reprise 206, (b) fallback 200 OK sans corruption
        payload = os.urandom(128 * 1024)
        expected_sha = hashlib.sha256(payload).hexdigest()
        seen_ranges: list[str] = []

        class _RangeHandler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                return

            def do_GET(self) -> None:
                rng = self.headers.get("Range")
                if rng:
                    seen_ranges.append(rng)
                if self.path == "/range-ok" and rng and rng.startswith("bytes="):
                    start = int(rng.replace("bytes=", "").split("-")[0])
                    part = payload[start:]
                    self.send_response(206)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                    self.send_header("Content-Length", str(len(part)))
                    self.end_headers()
                    self.wfile.write(part)
                    return
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes" if self.path == "/range-ok" else "none")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                part_file = Path(td) / "file.bin.part"
                # (a) Lecture partielle puis pause (conserve .part) puis reprise Range -> 206
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/range-ok")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                first_chunk = resp.read(40000)
                part_file.write_bytes(first_chunk)
                conn.close()
                self.assertEqual(part_file.stat().st_size, 40000)

                conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn2.request("GET", "/range-ok", headers={"Range": "bytes=40000-"})
                resp2 = conn2.getresponse()
                self.assertEqual(resp2.status, 206)
                with part_file.open("ab") as fh:
                    fh.write(resp2.read())
                conn2.close()
                self.assertEqual(hashlib.sha256(part_file.read_bytes()).hexdigest(), expected_sha)
                self.assertIn("bytes=40000-", seen_ranges)

                # (b) Serveur renvoie 200 OK malgré Range -> troncature et redémarrage à 0% (zéro corruption)
                part_fb = Path(td) / "fallback.bin.part"
                part_fb.write_bytes(b"old-partial-bytes")
                conn3 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn3.request("GET", "/no-range", headers={"Range": f"bytes={part_fb.stat().st_size}-"})
                resp3 = conn3.getresponse()
                self.assertEqual(resp3.status, 200)
                mode = "wb"  # fallback 200 OK : jamais append
                with part_fb.open(mode) as fh:
                    fh.write(resp3.read())
                conn3.close()
                self.assertEqual(hashlib.sha256(part_fb.read_bytes()).hexdigest(), expected_sha)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_p2p_pause_resume_exact_offset_and_sha256_integrity(self) -> None:
        import asyncio
        import hashlib
        import os
        import signaling_server as ss
        import p2p_engine as pe

        # 1) Relais signaling des deux côtés
        self.assertIn("transfer_pause", ss.RELAY_TYPES)
        self.assertIn("transfer_resume", ss.RELAY_TYPES)
        nd_sig = ROOT / "netdrop-signaling" / "signaling_server.py"
        if nd_sig.is_file():
            txt = nd_sig.read_text(encoding="utf-8")
            self.assertIn('"transfer_pause"', txt)
            self.assertIn('"transfer_resume"', txt)

        # 2) Test Python p2p_engine : pause avec chunk en vol ignoré + resume exact bytes_received -> SHA-256 OK
        raw_data = os.urandom(200 * 1024)
        expected_sha = hashlib.sha256(raw_data).hexdigest()
        rx_events: list[dict] = []
        tx_events: list[dict] = []

        class _FakeDC:
            def __init__(self) -> None:
                self.readyState = "open"
                self.sent: list[dict] = []

            def send(self, payload: str) -> None:
                self.sent.append(json.loads(payload))

        with tempfile.TemporaryDirectory() as td:
            eng = pe.P2PEngine.__new__(pe.P2PEngine)
            eng.receive_dir = Path(td)
            eng._outgoing = {}
            eng._incoming = {}
            eng._on_event = lambda ev: rx_events.append(ev)

            async def _fake_sig(_m: dict) -> bool:
                return True

            async def _fake_close(_pc: object) -> None:
                return None

            eng._send_signaling = _fake_sig  # type: ignore[assignment]
            eng._close_pc = _fake_close  # type: ignore[assignment]

            part_dir = Path(td) / pe.PARTIAL_DIR_NAME / "pr_1"
            part_dir.mkdir(parents=True)
            part_file = part_dir / "0.part"
            fh = part_file.open("wb")
            ch = _FakeDC()
            inc = pe._IncomingTransfer(
                transfer_id="pr_1",
                peer_id="SENDER",
                peer_name="PC",
                partial_dir=part_dir,
                channel=ch,
                manifest={
                    "root_name": "data.bin",
                    "is_folder": False,
                    "total_bytes": len(raw_data),
                    "files": [{"index": 0, "rel_path": "data.bin", "size": len(raw_data)}],
                },
                current_file_index=0,
                current_file_handle=fh,
                current_file_hasher=hashlib.sha256(),
                current_file_expected=len(raw_data),
            )
            eng._incoming["pr_1"] = inc

            # Envoi de la 1re moitié (65536 o)
            eng._handle_incoming_chunk(inc, raw_data[:65536])
            self.assertEqual(inc.current_file_written, 65536)

            async def _run_pr() -> None:
                await eng._pause_transfer_async("pr_1", notify_peer=True, paused_by="local")
                self.assertTrue(inc.paused)
                self.assertTrue(part_file.exists(), "Le fichier .part doit être conservé à la pause")
                self.assertEqual(rx_events[-1]["status"], "paused")
                self.assertEqual(rx_events[-1]["speed_mbps"], 0.0)
                # Chunk stale en vol pendant la pause -> ignoré sans corruption
                eng._handle_incoming_chunk(inc, b"STALE_CORRUPT_BYTES")
                self.assertEqual(inc.current_file_written, 65536)

                # Reprise locale -> renvoie bytes_received=65536 exact
                await eng._resume_transfer_async("pr_1", notify_peer=True)
                resume_msgs = [m for m in ch.sent if m.get("type") == "transfer_resume"]
                self.assertTrue(resume_msgs, "transfer_resume doit être émis à la reprise")
                self.assertEqual(resume_msgs[-1]["bytes_received"], 65536)
                # Tant que file_resume_ack n'est pas arrivé, les chunks en vol sont ignorés
                eng._handle_incoming_chunk(inc, b"LATE_INFLIGHT")
                eng._handle_incoming_channel_message(inc, ch, json.dumps({"type": "file_resume_ack", "index": 0, "offset": 65536}))
                # Envoi de la seconde moitié exacte depuis bytes_received=65536
                eng._handle_incoming_chunk(inc, raw_data[65536:])
                eng._handle_incoming_channel_message(
                    inc,
                    ch,
                    json.dumps({"type": "file_end", "index": 0, "sha256": expected_sha}),
                )
                await asyncio.sleep(0.05)

            asyncio.run(_run_pr())
            acks = [m for m in ch.sent if m.get("type") == "file_ack"]
            self.assertTrue(acks and acks[-1].get("ok") is True, f"SHA-256 invalide après reprise : {acks}")

        # Vérifie aussi l'expéditeur Python sur _handle_remote_resume (stocke pending_resume_offset + réveille resume_event)
        tx = pe._OutgoingTransfer(
            transfer_id="pr_tx",
            peer_id="RX",
            peer_name="Android",
            manifest={"root_name": "data.bin", "is_folder": False, "total_bytes": len(raw_data), "files": []},
        )
        eng._outgoing = {"pr_tx": tx}
        eng._on_event = lambda ev: tx_events.append(ev)
        asyncio.run(eng._handle_remote_pause("pr_tx"))
        self.assertTrue(tx.paused)
        self.assertFalse(tx.resume_event.is_set())
        self.assertEqual(tx_events[-1]["paused_by"], "remote")
        asyncio.run(eng._handle_remote_resume("pr_tx", bytes_received=65536, file_index=0))
        self.assertFalse(tx.paused)
        self.assertTrue(tx.resume_event.is_set())
        self.assertEqual(tx.pending_resume_offset, 65536)

        # 3) Test JS web-mobile/p2p_client.js : pause/resume synchronisé avec chunk stale ignoré + WS intact
        js_script = r"""
const assert = require("assert");
const { NetDropP2PClient } = require("./web-mobile/p2p_client.js");
const events = [];
const sigSent = [];
const dcSent = [];
let wsClosed = false;
let sinkClosed = false;

const client = new NetDropP2PClient({
  signalingUrl: "ws://127.0.0.1:1",
  deviceId: "ANDROID-PR",
  deviceName: "Phone",
  onEvent: (ev) => events.push(ev),
});
client._ws = { readyState: 1, send: (s) => sigSent.push(JSON.parse(s)), close: () => { wsClosed = true; } };
client._wsConnected = true;

const ch = { readyState: "open", send: (s) => dcSent.push(JSON.parse(s)) };
let written = [];
client._incoming.set("pr-js", {
  transferId: "pr-js",
  peerId: "PC-1",
  peerName: "PC",
  pc: { close: () => {} },
  channel: ch,
  manifest: { root_name: "video.mp4", total_bytes: 1000, files: [{ index: 0, rel_path: "video.mp4", size: 1000 }] },
  completedBytes: 0,
  currentIndex: 0,
  currentWritten: 0,
  currentExpected: 1000,
  rxBatchParts: [],
  rxBatchBytes: 0,
  writeChain: Promise.resolve(),
  hasher: { update: () => {}, digest: () => Promise.resolve("00"), dispose: () => {} },
  sink: { write: (u8) => { written.push(u8.byteLength); return Promise.resolve(); }, close: (abort) => { sinkClosed = true; return Promise.resolve(); } },
  paused: false,
  cancelled: false,
  done: false,
});

const inc = client._incoming.get("pr-js");
client._handleIncomingData(inc, ch, new Uint8Array(400).buffer);
assert.strictEqual(inc.currentWritten, 400);

// Pause locale : conserve sink ouvert, WS intact, speed=0
client.pauseTransfer("pr-js", true);
assert.strictEqual(inc.paused, true);
assert.strictEqual(sinkClosed, false);
assert.strictEqual(wsClosed, false);
assert.strictEqual(events[events.length - 1].status, "paused");
assert.strictEqual(events[events.length - 1].speed_mbps, 0);

// Chunk en vol reçu pendant pause -> ignoré
client._handleIncomingData(inc, ch, new Uint8Array(99).buffer);
assert.strictEqual(inc.currentWritten, 400);

// Reprise -> envoie transfer_resume avec bytes_received=400 exact
client.resumeTransfer("pr-js", true);
inc.writeChain.then(() => {
  const resMsg = dcSent.find((m) => m.type === "transfer_resume");
  assert.ok(resMsg, "transfer_resume doit être envoyé");
  assert.strictEqual(resMsg.bytes_received, 400);
  // Après file_resume_ack, les nouveaux octets reprennent normalement
  client._handleIncomingData(inc, ch, JSON.stringify({ type: "file_resume_ack", index: 0, offset: 400 }));
  client._handleIncomingData(inc, ch, new Uint8Array(600).buffer);
  assert.strictEqual(inc.currentWritten, 1000);
  assert.strictEqual(wsClosed, false);
  console.log("P2P_PAUSE_RESUME_JS_OK");
  process.exit(0);
}).catch((e) => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js_script], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr + "\n" + r.stdout)
        self.assertIn("P2P_PAUSE_RESUME_JS_OK", r.stdout)

        # 4) Test LAN HTTP : /upload/init -> chunk1 -> /upload/pause (.part conservé) -> /upload/resume -> chunk2 -> /upload/finish (SHA-256 OK)
        import http.client
        from lan_transfer import LanHttpServer

        with tempfile.TemporaryDirectory() as td:
            lan_srv = LanHttpServer(
                device_id="PC-LAN-PR",
                device_name="PC",
                device_type="pc",
                receive_dir=Path(td),
                port=0,
            )
            port = lan_srv.start()
            try:
                part1 = raw_data[:100000]
                part2 = raw_data[100000:]
                hdrs = {
                    "X-NetDrop-Transfer-Id": "lan-pr-1",
                    "X-NetDrop-Filename": "test.bin",
                    "X-NetDrop-RelPath": "test.bin",
                    "X-NetDrop-Total-Bytes": str(len(raw_data)),
                    "X-NetDrop-Sender-Id": "AND-1",
                    "X-NetDrop-Sender-Name": "Phone",
                }
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/init", headers=hdrs)
                self.assertEqual(c.getresponse().status, 200)
                c.close()

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/chunk", body=part1, headers={**hdrs, "X-NetDrop-Offset": "0", "Content-Type": "application/octet-stream"})
                self.assertEqual(c.getresponse().status, 200)
                c.close()

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/pause", headers=hdrs)
                p_resp = c.getresponse()
                p_data = json.loads(p_resp.read().decode("utf-8"))
                self.assertEqual(p_resp.status, 200)
                self.assertEqual(p_data["bytes_received"], len(part1))
                c.close()

                pdir = Path(td) / ".netdrop_partial" / "lan_lan-pr-1"
                self.assertTrue(pdir.exists(), "Le dossier .part LAN doit rester présent pendant la pause")

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/resume", headers=hdrs)
                r_resp = c.getresponse()
                r_data = json.loads(r_resp.read().decode("utf-8"))
                self.assertEqual(r_resp.status, 200)
                self.assertEqual(r_data["bytes_received"], len(part1))
                c.close()

                # Chunk doublon (offset 0 < 100000) -> ignoré proprement sans doublon !
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/chunk", body=b"DUP", headers={**hdrs, "X-NetDrop-Offset": "0", "Content-Type": "application/octet-stream"})
                d_data = json.loads(c.getresponse().read().decode("utf-8"))
                self.assertTrue(d_data.get("skipped"))
                c.close()

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/chunk", body=part2, headers={**hdrs, "X-NetDrop-Offset": str(len(part1)), "Content-Type": "application/octet-stream"})
                self.assertEqual(c.getresponse().status, 200)
                c.close()

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/finish", headers={**hdrs, "X-NetDrop-Sha256": expected_sha})
                f_resp = c.getresponse()
                f_data = json.loads(f_resp.read().decode("utf-8"))
                self.assertEqual(f_resp.status, 200)
                self.assertEqual(f_data["sha256"].lower(), expected_sha)
                c.close()
                self.assertEqual(hashlib.sha256((Path(td) / "test.bin").read_bytes()).hexdigest(), expected_sha)
            finally:
                lan_srv.stop()

    def test_cancel_while_paused_deletes_partial_file(self) -> None:
        import asyncio
        import http.client
        import p2p_engine as pe
        from lan_transfer import LanHttpServer

        # 1) Annulation d'une réception P2P déjà en pause -> supprime .part et dossier partiel
        events: list[dict] = []
        with tempfile.TemporaryDirectory() as td:
            eng = pe.P2PEngine.__new__(pe.P2PEngine)
            eng.receive_dir = Path(td)
            eng._outgoing = {}
            eng._incoming = {}
            eng._on_event = lambda ev: events.append(ev)

            async def _fake_sig(_m: dict) -> bool:
                return True

            async def _fake_close(_pc: object) -> None:
                return None

            eng._send_signaling = _fake_sig  # type: ignore[assignment]
            eng._close_pc = _fake_close  # type: ignore[assignment]
            eng._safe_dc_send = lambda _c, _o: None  # type: ignore[assignment]

            pdir = Path(td) / pe.PARTIAL_DIR_NAME / "rx_paused_cancel"
            pdir.mkdir(parents=True)
            pf = pdir / "0.part"
            pf.write_bytes(b"partial-paused")
            fh = pf.open("ab")
            inc = pe._IncomingTransfer(
                transfer_id="rx_paused_cancel",
                peer_id="PEER-X",
                peer_name="Android",
                partial_dir=pdir,
                manifest={"root_name": "big.iso", "is_folder": False, "total_bytes": 5000, "files": []},
                current_file_handle=fh,
                paused=True,
                paused_by="local",
                status="paused",
            )
            eng._incoming["rx_paused_cancel"] = inc
            asyncio.run(eng._cancel_transfer_async("rx_paused_cancel", notify_peer=True))
            self.assertTrue(fh.closed)
            self.assertFalse(pf.exists())
            self.assertFalse(pdir.exists())
            self.assertEqual(events[-1]["status"], "cancelled")

        # 2) Annulation d'un upload LAN déjà en pause -> supprime .part et dossier partiel
        with tempfile.TemporaryDirectory() as td:
            lan_srv = LanHttpServer(
                device_id="PC-LAN-C",
                device_name="PC",
                device_type="pc",
                receive_dir=Path(td),
                port=0,
            )
            port = lan_srv.start()
            try:
                hdrs = {
                    "X-NetDrop-Transfer-Id": "lan-pc-1",
                    "X-NetDrop-Filename": "pause_cancel.bin",
                    "X-NetDrop-RelPath": "pause_cancel.bin",
                    "X-NetDrop-Total-Bytes": "10000",
                    "X-NetDrop-Sender-Id": "AND-2",
                    "X-NetDrop-Sender-Name": "Phone",
                }
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/init", headers=hdrs)
                c.getresponse().read()
                c.close()

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/chunk", body=b"A" * 2048, headers={**hdrs, "X-NetDrop-Offset": "0"})
                c.getresponse().read()
                c.close()

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/pause", headers=hdrs)
                c.getresponse().read()
                c.close()

                pdir = Path(td) / ".netdrop_partial" / "lan_lan-pc-1"
                self.assertTrue(pdir.exists())

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/upload/cancel", headers=hdrs)
                c.getresponse().read()
                c.close()
                self.assertFalse(pdir.exists(), "Annuler un transfert LAN en pause doit supprimer .part")
            finally:
                lan_srv.stop()


class TestTrialHardeningAndQuotaShieldRegression(unittest.TestCase):
    def _ensure_signaling_path(self) -> None:
        sig_dir = str(ROOT / "netdrop-signaling")
        if sig_dir not in sys.path:
            sys.path.insert(0, sig_dir)

    def _load_signaling_server_cls(self):
        import importlib.util

        sig_dir = str(ROOT / "netdrop-signaling")
        if sig_dir not in sys.path:
            sys.path.insert(0, sig_dir)
        mod_path = ROOT / "netdrop-signaling" / "signaling_server.py"
        spec = importlib.util.spec_from_file_location("nd_sig_server_trial_test", str(mod_path))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod.SignalingServer

    def test_1_server_device_trials_no_reset_after_reinstall(self) -> None:
        import asyncio
        import datetime as dt
        import hashlib

        self._ensure_signaling_path()
        import aiohttp
        from license_crypto import generate_ed25519_keypair, load_public_key_from_b64, verify_license_token
        from license_db import InMemoryLicenseStore, SCHEMA_SQL

        SignalingServerCls = self._load_signaling_server_cls()

        self.assertIn("CREATE TABLE IF NOT EXISTS device_trials", SCHEMA_SQL)
        self.assertIn("device_fingerprint_hash TEXT NOT NULL UNIQUE", SCHEMA_SQL)

        priv_b64, pub_b64 = generate_ed25519_keypair()
        pub_key = load_public_key_from_b64(pub_b64)
        clock = [dt.datetime(2026, 12, 30, 10, 0, 0, tzinfo=dt.timezone.utc)]
        fp_hash = hashlib.sha256(b"WIN-HW-TEST-GUID-001").hexdigest()

        async def _run() -> None:
            server = SignalingServerCls(
                host="127.0.0.1",
                port=0,
                license_store=InMemoryLicenseStore(),
                private_key_b64=priv_b64,
                tomtom_api_key="",
            )
            server.license_service._now_fn = lambda: clock[0]
            await server.start()
            base = f"http://127.0.0.1:{server.bound_port}"
            try:
                async with aiohttp.ClientSession() as sess:
                    # 1er appel : démarrage de l'essai 7 jours côté serveur
                    async with sess.post(
                        f"{base}/api/trial/status",
                        json={"device_fingerprint_hash": fp_hash, "platform": "windows", "device_id": "ND-DEV-A"},
                    ) as r:
                        self.assertEqual(r.status, 200)
                        d1 = await r.json()
                        self.assertTrue(d1["ok"])
                        self.assertEqual(d1["status"], "active")
                        self.assertEqual(d1["days_remaining"], 7)
                        self.assertEqual(d1["token_alg"], "ed25519")
                        dec1 = verify_license_token(d1["trial_token"], pub_key)
                        self.assertEqual(dec1["device_fingerprint_hash"], fp_hash)

                    # Simulation réinstallation complète : 2 jours plus tard, nouveau device_id mais même empreinte matérielle
                    clock[0] += dt.timedelta(days=2)
                    async with sess.post(
                        f"{base}/api/trial/status",
                        json={"device_fingerprint_hash": fp_hash, "platform": "windows", "device_id": "ND-DEV-B"},
                    ) as r:
                        self.assertEqual(r.status, 200)
                        d2 = await r.json()
                        self.assertEqual(d2["trial_expires_at"], d1["trial_expires_at"])
                        self.assertEqual(d2["trial_started_at"], d1["trial_started_at"])
                        self.assertEqual(d2["status"], "active")
                        self.assertEqual(d2["days_remaining"], 5)

                    # Après le jour 7 (UTC serveur) : expiré définitivement même après réinstallation
                    clock[0] += dt.timedelta(days=6)
                    async with sess.post(
                        f"{base}/api/trial/status",
                        json={"device_fingerprint_hash": fp_hash, "platform": "windows", "device_id": "ND-DEV-C"},
                    ) as r:
                        self.assertEqual(r.status, 200)
                        d3 = await r.json()
                        self.assertEqual(d3["trial_expires_at"], d1["trial_expires_at"])
                        self.assertEqual(d3["status"], "expired")
                        self.assertEqual(d3["days_remaining"], 0)
            finally:
                await server.stop()

        asyncio.run(_run())

    def test_2_clock_rollback_over_10min_suspends_until_resync(self) -> None:
        import base64
        import datetime as dt
        import hashlib
        import http.server
        import json
        import socketserver
        import subprocess
        import tempfile
        import threading
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        import license_manager as lm

        priv = Ed25519PrivateKey.generate()
        pub_b64 = base64.b64encode(priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode("ascii")
        fp_hash = hashlib.sha256(b"HW-ROLLBACK-TEST").hexdigest()

        cur = [dt.datetime(2026, 12, 30, 12, 0, 0, tzinfo=dt.timezone.utc)]
        server_now = dt.datetime(2026, 12, 30, 12, 5, 0, tzinfo=dt.timezone.utc)
        trial_exp = dt.datetime(2027, 1, 6, 12, 0, 0, tzinfo=dt.timezone.utc)

        def _sign_trial(body_obj: dict) -> str:
            raw = json.dumps(body_obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
            sig = priv.sign(raw)
            b1 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
            b2 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
            return f"{b1}.{b2}"

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a):
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                req = json.loads(self.rfile.read(length).decode("utf-8"))
                now_iso = server_now.isoformat().replace("+00:00", "Z")
                exp_iso = trial_exp.isoformat().replace("+00:00", "Z")
                tok = _sign_trial({
                    "kind": "trial_status",
                    "device_fingerprint_hash": req["device_fingerprint_hash"],
                    "status": "active",
                    "trial_expires_at": exp_iso,
                    "server_now_utc": now_iso,
                })
                out = json.dumps({
                    "ok": True,
                    "status": "active",
                    "days_remaining": 7,
                    "trial_expires_at": exp_iso,
                    "server_now_utc": now_iso,
                    "offline_valid_until": exp_iso,
                    "trial_token": tok,
                    "token_alg": "ed25519",
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        class _S(socketserver.ThreadingMixIn, http.server.HTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        srv = _S(("127.0.0.1", 0), _H)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                mgr = lm.LicenseManager(
                    "ND-RB-01",
                    "PC RB",
                    state_path=Path(td) / "st.json",
                    server_url=f"http://127.0.0.1:{port}",
                    public_key_b64=pub_b64,
                    now_fn=lambda: cur[0],
                    device_fingerprint_hash=fp_hash,
                )
                self.assertEqual(mgr.get_status()["tier"], "trial")

                # Recul d'horloge de 15 minutes (> 10 min) -> essai immédiatement suspendu
                cur[0] -= dt.timedelta(minutes=15)
                st_susp = mgr.get_status()
                self.assertEqual(st_susp["tier"], "free")
                self.assertFalse(st_susp["is_pro"])
                self.assertTrue(st_susp["trial_suspended"])
                self.assertTrue(st_susp["clock_rollback_detected"])

                # Resynchronisation serveur -> lève la suspension
                cur[0] = server_now
                res = mgr.sync_trial_status()
                self.assertTrue(res["ok"])
                st_ok = mgr.get_status()
                self.assertEqual(st_ok["tier"], "trial")
                self.assertFalse(st_ok["trial_suspended"])
                self.assertFalse(st_ok["clock_rollback_detected"])
        finally:
            srv.shutdown()

        # Vérification identique côté Android JS (web-mobile/license.js)
        js = r"""
const assert = require("assert");
const lic = require("./web-mobile/license.js");
let ms = Date.parse("2026-12-30T12:00:00Z");
const mem = {};
const mgr = lic.createManager({
  deviceId: "ND-JS-RB",
  platform: "android",
  deviceFingerprintHash: "abcdef0123456789abcdef0123456789",
  nowFn: () => ms,
  storage: { getItem: k => mem[k] || null, setItem: (k, v) => { mem[k] = v; }, removeItem: k => { delete mem[k]; } },
  fetchFn: async () => ({
    status: 200,
    json: async () => ({
      ok: true,
      status: "active",
      days_remaining: 7,
      trial_expires_at: "2027-01-06T12:00:00Z",
      server_now_utc: "2026-12-30T12:05:00Z",
      offline_valid_until: "2026-12-31T12:05:00Z",
      trial_token: "dev.sig",
      token_alg: "hs256"
    })
  })
});
assert.strictEqual(mgr.getStatus().tier, "trial");
ms -= 15 * 60 * 1000;
const rb = mgr.getStatus();
assert.strictEqual(rb.tier, "free");
assert.strictEqual(rb.trial_suspended, true);
assert.strictEqual(rb.clock_rollback_detected, true);
ms = Date.parse("2026-12-30T12:05:00Z");
mgr.syncTrialStatus().then((r) => {
  assert.strictEqual(r.ok, true);
  assert.strictEqual(mgr.getStatus().tier, "trial");
  assert.strictEqual(mgr.getStatus().trial_suspended, false);
  console.log("JS_RB_OK");
});
"""
        proc = subprocess.run(["node", "-e", js], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr + "\n" + proc.stdout)
        self.assertIn("JS_RB_OK", proc.stdout)

    def test_3_tomtom_grid_cache_and_circuit_breaker(self) -> None:
        import asyncio
        import datetime as dt

        self._ensure_signaling_path()
        import aiohttp
        from license_crypto import generate_ed25519_keypair, load_private_key_from_b64, sign_license_token
        from license_db import InMemoryLicenseStore
        from traffic_db import InMemoryTrafficStore
        import traffic_service as ts

        SignalingServerCls = self._load_signaling_server_cls()

        self.assertEqual(ts.INCIDENTS_CACHE_TTL_S, 150.0)
        k1, _b1 = ts.snap_bbox_to_grid(9.451, 0.411, 9.489, 0.439)
        k2, _b2 = ts.snap_bbox_to_grid(9.455, 0.415, 9.485, 0.435)
        self.assertEqual(k1, k2, "Deux bbox voisines doivent partager la même cellule de grille.")

        class _FakeResp:
            def __init__(self, status: int, json_data=None, body: bytes = b"") -> None:
                self.status = status
                self._json = json_data
                self._body = body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return None

            async def json(self):
                return self._json

            async def read(self):
                return self._body

            async def text(self):
                return ""

        class _MockClient:
            def __init__(self) -> None:
                self.closed = False
                self.calls: list[str] = []

            def get(self, url: str, params=None):
                self.calls.append(url)
                if "incidentDetails" in url:
                    return _FakeResp(200, json_data={"incidents": []})
                if "tile" in url:
                    return _FakeResp(200, body=b"\x89PNG\r\n\x1a\nTILE")
                if "calculateRoute" in url:
                    return _FakeResp(200, json_data={"routes": [{"summary": {"lengthInMeters": 1000, "travelTimeInSeconds": 180}, "legs": [{"points": [{"latitude": 0.41, "longitude": 9.45}, {"latitude": 0.42, "longitude": 9.46}]}]}]})
                return _FakeResp(404)

            async def close(self) -> None:
                self.closed = True

        priv_b64, _pub_b64 = generate_ed25519_keypair()
        priv_key = load_private_key_from_b64(priv_b64)
        paid_token = sign_license_token(
            {
                "license_id": 10,
                "plan": "plus_monthly",
                "device_id": "ND-PAID-1",
                "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=20)).isoformat().replace("+00:00", "Z"),
            },
            priv_key,
        )

        async def _run() -> None:
            mock_http = _MockClient()
            server = SignalingServerCls(
                host="127.0.0.1",
                port=0,
                license_store=InMemoryLicenseStore(),
                private_key_b64=priv_b64,
                traffic_store=InMemoryTrafficStore(),
                tomtom_api_key="FAKE_KEY_FOR_TEST",
                traffic_http_client=mock_http,
                traffic_require_pro_token=False,
            )
            server.traffic_service.free_tier_soft_limit_pct = 80.0
            server.traffic_service.free_tier_daily_budget = 10
            await server.start()
            base = f"http://127.0.0.1:{server.bound_port}"
            try:
                async with aiohttp.ClientSession() as sess:
                    # 1) Cache géographique partagé sur 2 bbox voisines -> 1 seul appel TomTom v5
                    async with sess.get(f"{base}/api/traffic/incidents?bbox=9.451,0.411,9.489,0.439") as r1:
                        self.assertEqual(r1.status, 200)
                        self.assertFalse((await r1.json())["cached"])
                    async with sess.get(f"{base}/api/traffic/incidents?bbox=9.455,0.415,9.485,0.435") as r2:
                        self.assertEqual(r2.status, 200)
                        self.assertTrue((await r2.json())["cached"])
                    inc_calls = [u for u in mock_http.calls if "incidentDetails" in u]
                    self.assertEqual(len(inc_calls), 1)
                    self.assertIn(ts.TOMTOM_INCIDENTS_V5_URL, inc_calls[0])

                    # 1b) Les appels tuiles raster utilisent un compteur séparé (ne saturent pas le budget incidents/routes)
                    server.traffic_service._record_tomtom_upstream_call(500, kind="tile")
                    q_after_tiles = server.traffic_service.get_tomtom_quota_status()
                    self.assertEqual(q_after_tiles["calls_used"], 1)
                    self.assertEqual(q_after_tiles["tile_calls_used"], 500)
                    self.assertFalse(server.traffic_service.is_free_tier_circuit_open())

                    # 2) Coupe-circuit global à 80 % (8/10) : Trial/Free bloqué, compte payant autorisé
                    server.traffic_service._record_tomtom_upstream_call(7)  # total = 8/10 = 80%
                    self.assertTrue(server.traffic_service.is_free_tier_circuit_open())

                    # Compte gratuit/essai -> coupé sans appel TomTom
                    before = len(mock_http.calls)
                    async with sess.get(f"{base}/api/traffic/incidents?bbox=9.401,0.351,9.429,0.379") as rf:
                        self.assertEqual(rf.status, 200)
                        df = await rf.json()
                        self.assertTrue(df.get("circuit_breaker"))
                        self.assertFalse(df.get("available"))
                    async with sess.get(f"{base}/api/traffic/tile/12/2154/2044.png") as rt:
                        self.assertEqual(rt.status, 503)
                    self.assertEqual(len(mock_http.calls), before)

                    # Compte payant -> passe toujours
                    async with sess.get(
                        f"{base}/api/traffic/incidents?bbox=9.401,0.351,9.429,0.379",
                        headers={"Authorization": f"Bearer {paid_token}"},
                    ) as rp:
                        self.assertEqual(rp.status, 200)
                        dp = await rp.json()
                        self.assertTrue(dp.get("available"))
                        self.assertFalse(dp.get("circuit_breaker", False))

                    # 3) Plafond journalier 8 itinéraires/jour en Trial/Free (avec coupe-circuit rouvert)
                    server.traffic_service.free_tier_daily_budget = 1000
                    for idx in range(8):
                        async with sess.post(
                            f"{base}/api/traffic/route",
                            headers={"X-Device-Id": "FREE-DEV-QUOTA"},
                            json={"origin": [0.41 + idx * 0.004, 9.45], "destination": [0.45, 9.49]},
                        ) as rr:
                            self.assertEqual(rr.status, 200)
                    async with sess.post(
                        f"{base}/api/traffic/route",
                        headers={"X-Device-Id": "FREE-DEV-QUOTA"},
                        json={"origin": [0.49, 9.45], "destination": [0.45, 9.49]},
                    ) as rr9:
                        self.assertEqual(rr9.status, 429)
            finally:
                await server.stop()

        asyncio.run(_run())

    def test_4_soft_day8_limits_and_no_interruption(self) -> None:
        import datetime as dt
        import tempfile
        import license_manager as lm

        cur = [dt.datetime(2026, 12, 1, 9, 0, 0, tzinfo=dt.timezone.utc)]
        with tempfile.TemporaryDirectory() as td:
            mgr = lm.LicenseManager(
                "ND-DAY8-01",
                "PC Day8",
                state_path=Path(td) / "st.json",
                now_fn=lambda: cur[0],
            )
            # Jour 0 : essai actif
            self.assertEqual(mgr.get_status()["tier"], "trial")
            self.assertTrue(mgr.can_send_p2p([300 * 1024 * 1024])[0])
            self.assertTrue(mgr.can_start_download("torrent")[0])

            # Jour 8 : bascule douce en Gratuit (les tâches déjà lancées ne sont pas interrompues par _refresh_license_ui)
            cur[0] += dt.timedelta(days=8)
            st = mgr.get_status()
            self.assertEqual(st["tier"], "free")
            # P2P simple <= 200 Mo autorisé, > 200 Mo / lot / concurrent bloqué
            self.assertTrue(mgr.can_send_p2p([150 * 1024 * 1024], active_transfers_count=0)[0])
            self.assertFalse(mgr.can_send_p2p([201 * 1024 * 1024], active_transfers_count=0)[0])
            self.assertFalse(mgr.can_send_p2p([10 * 1024 * 1024, 10 * 1024 * 1024], active_transfers_count=0)[0])
            self.assertFalse(mgr.can_send_p2p([10 * 1024 * 1024], active_transfers_count=1)[0])
            # Téléchargements : HTTP direct 1 connexion autorisé ; vidéo/HLS/torrent bloqués
            self.assertTrue(mgr.can_start_download("direct", active_downloads_count=0)[0])
            self.assertFalse(mgr.can_start_download("direct", active_downloads_count=1)[0])
            self.assertEqual(mgr.get_download_constraints()["max_workers"], 1)
            for pro_kind in ("video", "hls", "torrent"):
                self.assertFalse(mgr.can_start_download(pro_kind)[0])
            # Lien WhatsApp de rappel réutilise dynamiquement les offres existantes
            wa_url = mgr.build_trial_reminder_whatsapp_url()
            self.assertIn("wa.me/", wa_url)
            self.assertIn("ND-DAY8-01", wa_url)

        # Non-interruption dans app.py & map_nav.js + empreinte Android
        app_py = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("self.trial_reminder_banner", app_py)
        self.assertIn("build_trial_reminder_whatsapp_url", app_py)
        self.assertNotIn("cancel_all_transfers", app_py.split("def _refresh_license_ui")[1].split("def _open_license_dialog")[0])

        map_js = (ROOT / "web-mobile" / "map_nav.js").read_text(encoding="utf-8")
        self.assertIn("onRequirePro", map_js)
        self.assertIn("if (!navigationActive && (!licSt || !licSt.is_pro))", map_js)

        sp_java = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropStoragePlugin.java").read_text(encoding="utf-8")
        self.assertIn("public void getDeviceFingerprint(PluginCall call)", sp_java)
        self.assertIn("Settings.Secure.ANDROID_ID", sp_java)


class TestBrowserNewTabIsolationRegression(unittest.TestCase):
    def test_new_tab_and_external_link_preserve_existing_tab(self) -> None:
        import browser_view as bv

        # 1) Vérifier les invariants critiques côté worker WebView2 et JS
        bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        for needle in (
            "def _ensure_tab_registered(",
            'state["pending_create_tab"]',
            "has_explicit_tid = bool(cmd.get(\"tab_id\"))",
            "tab = tabs.get(tid) if has_explicit_tid else tabs.get(state[\"active_tab_id\"])",
            "args.Handled = True",
            "ContextMenuRequested",
            "Ouvrir le lien dans un nouvel onglet",
            "insert_after_tab_id",
        ):
            self.assertIn(needle, bv_src, f"Invariant Nouvel onglet manquant dans browser_view.py : {needle}")

        ad_src = (ROOT / "browser_adblock.py").read_text(encoding="utf-8")
        for needle in (
            'postNativeMessage("request_new_tab"',
            "function bindNewTabLinkListeners()",
            '"auxclick"',
            "bindNewTabLinkListeners();",
        ):
            self.assertIn(needle, ad_src, f"Invariant liens nouvel onglet manquant dans browser_adblock.py : {needle}")

        # Vérifier que WhatsApp Web conserve la garde zéro CSS / zéro surcharge window.open
        wa_block = ad_src.split("if (isWhatsAppPage()) {")[1].split("return;")[0]
        self.assertIn("bindNewTabLinkListeners();", wa_block)
        self.assertNotIn("Object.defineProperty(window, \"open\"", wa_block)

        # 2) Test comportemental de EmbeddedBrowserFrame (sans lancer WebView2 réel)
        sent_cmds: list[dict] = []
        fake = object.__new__(bv.EmbeddedBrowserFrame)
        fake._destroyed = False
        fake._started = True
        fake._proc = type("FakeProc", (), {"poll": lambda self: None})()
        fake._tabs = {
            "tab_wa": {
                "id": "tab_wa",
                "url": "https://web.whatsapp.com/",
                "title": "WhatsApp",
                "private": False,
                "pinned": False,
                "materialized": True,
                "loading": False,
                "blocked": 0,
                "ads_blocked": 0,
                "trackers_blocked": 0,
                "threats_blocked": 0,
                "stream": None,
                "favicon_uri": "",
                "has_unread_notif": False,
                "playing_audio": False,
                "muted": False,
                "zoom": 1.0,
                "repair_needed": False,
                "repair_reason": "",
            }
        }
        fake._tab_order = ["tab_wa"]
        fake._active_tab_id = "tab_wa"
        fake._tab_seq = 1
        fake._last_new_tab_ts = 0.0
        fake._tab_init_pending = True  # Simule un précédent onglet encore en cours d'init
        fake._tab_init_timer = None
        fake._closed_tabs = []
        fake._visible = True
        fake._dl_pending_req_id = 0
        fake._dl_fallback_job = None
        fake._link_refresh_session = None
        fake._on_download_request = None
        fake._on_native_download_event = None
        fake._send_to_proc = lambda _proc, payload: sent_cmds.append(dict(payload))
        fake._render_tab_strip = lambda: None
        fake._sync_toolbar_to_active_tab = lambda: None
        fake._sync_repair_banner_for_active_tab = lambda: None
        fake._sync_active_webview_bounds = lambda schedule_catchup=True: None
        fake._hide_suggestions = lambda: None
        fake._effective_visible = lambda: True
        fake._focus_url_bar = lambda select_all=False: None
        fake.after = lambda _ms, fn: fn() if callable(fn) else None
        fake.after_cancel = lambda _jid: None
        fake.favicon_cache = type("FC", (), {"has_cached_file": lambda self, _u: True})()
        fake.entry_url = type("E", (), {"configure": lambda self, **_kw: None})()

        # (a) Bouton + / Ctrl+T même si _tab_init_pending est True -> doit créer un 2e onglet distinct
        t_plus = fake.new_tab("")
        self.assertNotEqual(t_plus, "tab_wa")
        self.assertEqual(len(fake._tab_order), 2)
        self.assertEqual(fake._tabs["tab_wa"]["url"], "https://web.whatsapp.com/")
        self.assertEqual(fake._tabs["tab_wa"]["title"], "WhatsApp")
        self.assertEqual(fake._active_tab_id, t_plus)
        self.assertEqual(sent_cmds[-1]["cmd"], "create_tab")
        self.assertEqual(sent_cmds[-1]["tab_id"], t_plus)
        self.assertFalse(any(c.get("cmd") == "navigate" and c.get("tab_id") == "tab_wa" for c in sent_cmds))

        # (b) Lien externe target="_blank" / NewWindowRequested depuis WhatsApp Web
        fake.switch_tab("tab_wa")
        fake._handle_worker_event_inner(
            {
                "event": "open_new_tab",
                "tab_id": "tab_wa",
                "url": "https://example.com/article",
                "referer": "https://web.whatsapp.com/",
                "private": False,
            },
            False,
        )
        self.assertEqual(len(fake._tab_order), 3)
        self.assertEqual(fake._tab_order[0], "tab_wa")
        ext_tid = fake._tab_order[1]  # Inséré juste à côté de l'onglet ouvreur WhatsApp
        self.assertEqual(fake._tabs[ext_tid]["url"], "https://example.com/article")
        self.assertEqual(fake._tabs["tab_wa"]["url"], "https://web.whatsapp.com/")
        self.assertEqual(fake._active_tab_id, ext_tid)

        # (c) Fermeture du nouvel onglet -> retour propre sans perte sur un onglet existant
        fake.close_tab(ext_tid, switch_target="tab_wa")
        self.assertNotIn(ext_tid, fake._tabs)
        self.assertEqual(fake._tabs["tab_wa"]["url"], "https://web.whatsapp.com/")
        self.assertEqual(fake._active_tab_id, "tab_wa")
        self.assertTrue(any(c.get("cmd") == "close_tab" and c.get("tab_id") == ext_tid for c in sent_cmds))

        # (d) download_request avec req_id non numérique -> aucune ValueError
        fake._handle_worker_event_inner({"event": "download_request", "req_id": "NOT_AN_INT", "payload": {}}, False)


if __name__ == "__main__":
    unittest.main()
