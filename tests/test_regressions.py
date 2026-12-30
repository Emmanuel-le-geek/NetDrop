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


if __name__ == "__main__":
    unittest.main()
