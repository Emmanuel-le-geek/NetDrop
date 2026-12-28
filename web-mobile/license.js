/* NetDrop — Module de licences, essai gratuit 7 jours et quotas (Android WebView + Node.js)
 * Vérification cryptographique hors ligne Ed25519 via tweetnacl (clé publique uniquement ;
 * aucune clé privée n'est embarquée dans l'application).
 */
(function (root) {
  "use strict";

  var LICENSE_SERVER_URL = "https://netdrop-signaling.onrender.com";
  var LICENSE_PUBLIC_KEY_B64 = "BF0SFSQMs6QMrYIIaq8A31fAqj6EX2n3ZKRaCx56Exw=";
  var TRIAL_DAYS = 7;
  var OFFLINE_GRACE_HOURS = 72;
  var AUTO_CHECK_INTERVAL_MS = 12 * 3600 * 1000;
  var HTTP_TIMEOUT_MS = 60000;
  var CLOCK_ROLLBACK_TOLERANCE_MS = 5 * 60 * 1000;
  var STORAGE_KEY = "netdrop_license_state_v1";
  var TRIAL_HMAC_SALT = "NetDrop::TrialIntegrity::v1::8e4f9a2c";

  var EUR_XAF_RATE = 655.957;

  var DEFAULT_OFFERS = [
    {
      plan: "starter_monthly", label: "Essentiel", price: 1000, annual_price: 10000,
      currency: "FCFA", duration_days: 30, max_devices: 1,
      live_traffic_enabled: false, daily_traffic_route_quota: 2,
      extra_device_price: 750, extra_device_period: "mois",
      device_note: "1 appareil (PC ou téléphone)",
      extra_device_note: "+750 FCFA/mois par appareil supplémentaire",
      highlighted: false, badge: ""
    },
    {
      plan: "plus_monthly", label: "Plus", price: 2000, regular_price: 2500, annual_price: 25000,
      currency: "FCFA", duration_days: 30, max_devices: 2,
      live_traffic_enabled: true, daily_traffic_route_quota: 30,
      device_note: "2 appareils (ex. 1 PC + 1 téléphone)",
      traffic_note: "Trafic GPS en direct actif sur 1 téléphone à la fois",
      highlighted: true, badge: "Populaire"
    },
    {
      plan: "business_monthly", label: "Bureau / Cyber", price: 10000, annual_price: 90000,
      currency: "FCFA", duration_days: 30, max_devices: 15,
      live_traffic_enabled: false, daily_traffic_route_quota: 0,
      extra_device_price: 500, extra_device_period: "mois",
      device_note: "Jusqu'à 15 postes",
      extra_device_note: "+500 FCFA/mois par poste supplémentaire",
      highlighted: false, badge: ""
    },
    {
      plan: "enterprise_annual", label: "Entreprise Annuel", price: 90000,
      currency: "FCFA", duration_days: 365, max_devices: 15,
      live_traffic_enabled: false, daily_traffic_route_quota: 0,
      extra_device_price: 5000, extra_device_period: "an",
      device_note: "15 postes inclus",
      extra_device_note: "+5 000 FCFA/an par poste supplémentaire",
      highlighted: true, badge: "Meilleure valeur"
    },
    {
      plan: "fleet_monthly", label: "Flotte", price: 1500,
      currency: "FCFA", duration_days: 30, max_devices: 1,
      live_traffic_enabled: true, daily_traffic_route_quota: 50,
      min_vehicles: 5,
      device_note: "1 appareil par véhicule (dès 5 véhicules)",
      traffic_note: "Trafic GPS en direct inclus (50 trajets/j)",
      highlighted: false, badge: ""
    }
  ];

  var DEFAULT_FREE_LIMITS = {
    max_devices: 1,
    p2p_transfers_per_day: 5,
    p2p_max_file_mb: 500,
    max_paired_devices: 2,
    video_downloads_per_day: 3,
    video_max_height: 720,
    video_max_concurrent: 1,
    browser_unlimited: true,
    live_traffic_enabled: false,
    daily_traffic_route_quota: 0
  };

  var PLAN_LABELS_FR = {
    starter_monthly: "Essentiel",
    starter_annual: "Essentiel Annuel",
    plus_monthly: "Plus",
    plus_annual: "Plus Annuel",
    business_monthly: "Bureau / Cyber",
    enterprise_annual: "Entreprise Annuel",
    fleet_monthly: "Flotte",
    lifetime: "À vie",
    trial: "Essai gratuit 7 jours",
    monthly: "Mensuel",
    quarterly: "Trimestriel",
    yearly: "Annuel"
  };

  function formatEurApprox(fcfa) {
    var val = Math.max(0, Number(fcfa || 0)) / EUR_XAF_RATE;
    if (val >= 10) return "~" + Math.round(val) + " €";
    var r = Math.round(val * 10) / 10;
    if (Math.abs(r - Math.round(r)) < 0.05) return "~" + Math.round(r) + " €";
    return "~" + r.toFixed(2).replace(".", ",") + " €";
  }

  function normalizeWhatsappDigits(raw) {
    var digits = String(raw || "").replace(/[^0-9]/g, "");
    if (digits.indexOf("00") === 0) digits = digits.slice(2);
    if ((digits.length === 8 || digits.length === 9) && digits.charAt(0) === "0") {
      digits = "241" + digits.slice(1);
    }
    return digits;
  }

  var TERMINAL_CHECK_ERRORS = {
    revoked: true,
    license_revoked: true,
    expired: true,
    license_expired: true,
    invalid_token: true,
    device_mismatch: true,
    not_found: true,
    license_not_found: true,
    device_not_registered: true
  };

  function getNacl(override) {
    if (override) return override;
    if (root && root.nacl) return root.nacl;
    if (typeof require === "function") {
      try { return require("./nacl-fast.min.js"); } catch (_e) {}
    }
    return null;
  }

  function getSha256Ctor(override) {
    if (override) return override;
    if (root && root.StreamingSha256) return root.StreamingSha256;
    if (typeof require === "function") {
      try {
        var mod = require("./sha256.js");
        if (mod && mod.StreamingSha256) return mod.StreamingSha256;
      } catch (_e) {}
    }
    return null;
  }

  function utf8Encode(str) {
    var s = String(str || "");
    if (typeof TextEncoder !== "undefined") {
      return new TextEncoder().encode(s);
    }
    var out = [];
    for (var i = 0; i < s.length; i++) {
      var code = s.charCodeAt(i);
      if (code < 0x80) out.push(code);
      else if (code < 0x800) out.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
      else if (code >= 0xd800 && code <= 0xdbff && i + 1 < s.length) {
        var next = s.charCodeAt(++i);
        var cp = 0x10000 + (((code & 0x3ff) << 10) | (next & 0x3ff));
        out.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 0x3f), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
      } else {
        out.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 0x3f), 0x80 | (code & 0x3f));
      }
    }
    return new Uint8Array(out);
  }

  function utf8Decode(bytes) {
    if (typeof TextDecoder !== "undefined") {
      return new TextDecoder("utf-8").decode(bytes);
    }
    var s = "";
    for (var i = 0; i < bytes.length; i++) {
      s += String.fromCharCode(bytes[i]);
    }
    return decodeURIComponent(escape(s));
  }

  function base64ToBytes(b64) {
    var clean = String(b64 || "").trim().replace(/-/g, "+").replace(/_/g, "/");
    while (clean.length % 4 !== 0) clean += "=";
    if (typeof Buffer !== "undefined") {
      return new Uint8Array(Buffer.from(clean, "base64"));
    }
    var bin = atob(clean);
    var out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function hexToBytes(hex) {
    var out = new Uint8Array(hex.length / 2);
    for (var i = 0; i < out.length; i++) {
      out[i] = parseInt(hex.substr(i * 2, 2), 16);
    }
    return out;
  }

  function sha256Bytes(bytes, ShaCtor) {
    var Ctor = getSha256Ctor(ShaCtor);
    if (!Ctor) throw new Error("StreamingSha256 indisponible.");
    var h = new Ctor();
    h.update(bytes);
    return hexToBytes(h.hex());
  }

  function hmacSha256Hex(keyStr, msgStr, ShaCtor) {
    var Ctor = getSha256Ctor(ShaCtor);
    if (!Ctor) return "";
    var keyBytes = utf8Encode(keyStr);
    if (keyBytes.length > 64) keyBytes = sha256Bytes(keyBytes, Ctor);
    var kPad = new Uint8Array(64);
    kPad.set(keyBytes);
    var oPad = new Uint8Array(64);
    var iPad = new Uint8Array(64);
    for (var i = 0; i < 64; i++) {
      oPad[i] = kPad[i] ^ 0x5c;
      iPad[i] = kPad[i] ^ 0x36;
    }
    var inner = new Ctor();
    inner.update(iPad);
    inner.update(utf8Encode(msgStr));
    var innerBytes = hexToBytes(inner.hex());

    var outer = new Ctor();
    outer.update(oPad);
    outer.update(innerBytes);
    return outer.hex();
  }

  function normalizeLicenseCode(raw) {
    var text = String(raw || "").trim().toUpperCase().replace(/[\u2013\u2014\u2212]/g, "-").replace(/\s+/g, "");
    var compact = text.replace(/[^A-Z0-9]/g, "");
    if (compact.indexOf("NDPRO") === 0 && compact.length === 17) {
      var b = compact.slice(5);
      return "ND-PRO-" + b.slice(0, 4) + "-" + b.slice(4, 8) + "-" + b.slice(8, 12);
    }
    if (text.indexOf("-") === -1 && compact.length === 12) {
      return "ND-PRO-" + compact.slice(0, 4) + "-" + compact.slice(4, 8) + "-" + compact.slice(8, 12);
    }
    return text.replace(/-+/g, "-").replace(/^-|-$/g, "");
  }

  function formatLicenseKeyInput(raw) {
    var text = String(raw || "").toUpperCase().replace(/[\u2013\u2014\u2212]/g, "-");
    var compact = text.replace(/[^A-Z0-9]/g, "");
    if (!compact) return "";
    var body = "";
    if (compact.indexOf("NDPRO") === 0) {
      body = compact.slice(5, 17);
    } else if (compact.indexOf("NDP") === 0 && compact.length <= 5) {
      if (compact.length <= 2) return compact;
      return "ND-" + compact.slice(2);
    } else if (compact === "N" || compact === "ND") {
      return compact;
    } else {
      body = compact.slice(0, 12);
    }
    var groups = [];
    for (var i = 0; i < body.length; i += 4) groups.push(body.slice(i, i + 4));
    return groups.length ? "ND-PRO-" + groups.join("-") : "ND-PRO-";
  }

  function maskLicenseKey(code) {
    var norm = normalizeLicenseCode(code);
    var compact = norm.replace(/[^A-Z0-9]/g, "");
    var last4 = compact.length >= 4 ? compact.slice(-4) : compact;
    return "ND-PRO-****-****-" + (last4 || "****");
  }

  function formatPriceFcfa(price, currency) {
    var num = Math.max(0, Math.round(Number(price || 0)));
    var str = String(num).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
    return str + " " + String(currency || "FCFA");
  }

  function parseIsoMs(raw) {
    if (!raw || typeof raw !== "string") return null;
    var ms = Date.parse(raw.trim());
    return isFinite(ms) ? ms : null;
  }

  function utcDateKey(ms) {
    return new Date(ms).toISOString().slice(0, 10);
  }

  function enrichOffers(rawOffers) {
    if (!Array.isArray(rawOffers) || !rawOffers.length) {
      return DEFAULT_OFFERS.map(function (o) { return Object.assign({}, o); });
    }
    var out = [];
    for (var i = 0; i < rawOffers.length; i++) {
      var item = rawOffers[i];
      if (!item || typeof item !== "object" || !item.plan) continue;
      var plan = String(item.plan);
      var hl = plan === "plus_monthly" || plan === "enterprise_annual";
      var badge = plan === "plus_monthly" ? "Populaire" : (plan === "enterprise_annual" ? "Meilleure valeur" : "");
      out.push(Object.assign({}, item, {
        plan: plan,
        label: String(item.label || PLAN_LABELS_FR[plan] || plan),
        price: Number(item.price || 0),
        currency: String(item.currency || "FCFA"),
        duration_days: (plan === "lifetime" || item.duration_days === null || typeof item.duration_days === "undefined") ? null : Number(item.duration_days),
        max_devices: Number(item.max_devices || 1),
        highlighted: typeof item.highlighted === "boolean" ? item.highlighted : hl,
        badge: typeof item.badge === "string" ? item.badge : badge
      }));
    }
    return out.length ? out : DEFAULT_OFFERS.map(function (o) { return Object.assign({}, o); });
  }

  function verifyEd25519Token(token, publicKeyB64, expectedDeviceId, naclOverride) {
    var parts = String(token || "").trim().split(".");
    if (parts.length !== 2 || !parts[0] || !parts[1]) {
      throw new Error("Format de jeton de licence invalide.");
    }
    var naclLib = getNacl(naclOverride);
    if (!naclLib || !naclLib.sign || !naclLib.sign.detached || typeof naclLib.sign.detached.verify !== "function") {
      throw new Error("Vérificateur Ed25519 indisponible.");
    }
    var bodyBytes;
    var sigBytes;
    var pubBytes;
    try {
      bodyBytes = base64ToBytes(parts[0]);
      sigBytes = base64ToBytes(parts[1]);
      pubBytes = base64ToBytes(publicKeyB64 || LICENSE_PUBLIC_KEY_B64);
    } catch (_e) {
      throw new Error("Encodage base64url du jeton invalide.");
    }
    if (pubBytes.length !== 32) throw new Error("Clé publique Ed25519 invalide.");
    if (sigBytes.length !== 64) throw new Error("Signature Ed25519 invalide.");
    if (!naclLib.sign.detached.verify(bodyBytes, sigBytes, pubBytes)) {
      throw new Error("Signature Ed25519 invalide.");
    }
    var payload;
    try {
      payload = JSON.parse(utf8Decode(bodyBytes));
    } catch (_e) {
      throw new Error("Contenu JSON du jeton invalide.");
    }
    if (!payload || typeof payload !== "object") throw new Error("Contenu du jeton invalide.");
    if (expectedDeviceId !== null && typeof expectedDeviceId !== "undefined") {
      if (String(payload.device_id || "") !== String(expectedDeviceId)) {
        throw new Error("Ce jeton appartient à un autre appareil.");
      }
    }
    return payload;
  }

  function translateServerError(code, serverMsg, payload) {
    var err = String(code || "").trim().toLowerCase();
    if (err === "invalid_code" || err === "not_found" || err === "license_not_found") {
      return "Clé introuvable ou invalide. Vérifiez le format ND-PRO-XXXX-XXXX-XXXX.";
    }
    if (err === "revoked" || err === "license_revoked") {
      return "Cette licence a été révoquée. Contactez le support pour assistance.";
    }
    if (err === "expired" || err === "license_expired") {
      return "Cette licence a expiré. Renouvelez votre abonnement pour continuer en mode Pro.";
    }
    if (err === "max_devices_reached" || err === "device_limit_reached") {
      var list = (payload && Array.isArray(payload.devices)) ? payload.devices : [];
      var names = list.map(function (d) {
        if (!d) return "";
        var n = String(d.device_name || d.device_id || "").trim();
        var p = String(d.platform || "").trim();
        return n ? (p ? n + " (" + p + ")" : n) : "";
      }).filter(Boolean);
      var suffix = names.length ? " Appareils actifs : " + names.join(", ") + "." : "";
      return "Nombre maximal d'appareils atteint pour cette clé." + suffix + " Désactivez un ancien appareil pour libérer une place.";
    }
    if (err === "device_swap_limit_reached") {
      return "Limite de 2 changements d'appareil par période de 30 jours atteinte. En cas de perte ou de panne, contactez le support WhatsApp.";
    }
    if (err === "rate_limited") {
      return payload && payload.retry_after
        ? "Trop de tentatives. Réessayez dans " + payload.retry_after + " s."
        : "Trop de tentatives. Patientez une minute puis réessayez.";
    }
    if (err === "device_mismatch") {
      return "Cette licence est associée à un autre appareil.";
    }
    return serverMsg ? String(serverMsg) : "Impossible de vérifier la licence pour le moment.";
  }

  function createMemoryStorage() {
    var data = {};
    return {
      getItem: function (k) { return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null; },
      setItem: function (k, v) { data[k] = String(v); },
      removeItem: function (k) { delete data[k]; }
    };
  }

  function createManager(opts) {
    var cfg = opts || {};
    var deviceId = String(cfg.deviceId || "").trim();
    var deviceName = String(cfg.deviceName || deviceId).trim();
    var platform = String(cfg.platform || "android").trim().toLowerCase();
    var serverUrl = String(cfg.serverUrl || LICENSE_SERVER_URL).replace(/\/+$/, "");
    var publicKeyB64 = String(cfg.publicKeyB64 || LICENSE_PUBLIC_KEY_B64).trim();
    var nowFn = typeof cfg.nowFn === "function" ? cfg.nowFn : function () { return Date.now(); };
    var fetchFn = typeof cfg.fetchFn === "function" ? cfg.fetchFn : (typeof fetch === "function" ? fetch.bind(root) : null);
    var storage = cfg.storage || (typeof localStorage !== "undefined" ? localStorage : createMemoryStorage());
    var naclLib = getNacl(cfg.nacl);
    var shaCtor = getSha256Ctor(cfg.StreamingSha256);
    var lastCheckOffline = false;
    var state = {};

    function computeTrialHmacFor(targetId, firstIso) {
      return hmacSha256Hex(TRIAL_HMAC_SALT + targetId, firstIso, shaCtor);
    }

    function computeTrialHmac(firstIso) {
      return computeTrialHmacFor(deviceId, firstIso);
    }

    function mirrorPreferences(rawJson) {
      try {
        var cap = root && root.Capacitor;
        if (cap && cap.isNativePlatform && cap.isNativePlatform() && cap.Plugins && cap.Plugins.Preferences) {
          cap.Plugins.Preferences.set({ key: STORAGE_KEY, value: rawJson }).catch(function () {});
        }
      } catch (_e) {}
    }

    function saveState() {
      try {
        var raw = JSON.stringify(state);
        storage.setItem(STORAGE_KEY, raw);
        mirrorPreferences(raw);
      } catch (_e) {}
    }

    function loadOrInit() {
      var loaded = {};
      try {
        var raw = storage.getItem(STORAGE_KEY);
        if (raw) {
          var parsed = JSON.parse(raw);
          if (parsed && typeof parsed === "object") loaded = parsed;
        }
      } catch (_e) {}

      state = loaded;
      var nowMs = Number(nowFn());
      var nowIso = new Date(nowMs).toISOString();
      var dirty = false;

      var storedDev = String(state.device_id || "").trim();
      if (!storedDev) {
        state.device_id = deviceId;
        dirty = true;
      } else if (storedDev !== deviceId) {
        var firstIso = String(state.first_launch_utc || "").trim();
        var storedHmac = String(state.trial_hmac || "").trim();
        if (firstIso && storedHmac && storedHmac === computeTrialHmacFor(storedDev, firstIso)) {
          // Réassociation défensive sans modifier first_launch_utc (aucune prolongation d'essai)
          state.device_id = deviceId;
          state.trial_hmac = computeTrialHmacFor(deviceId, firstIso);
          delete state.token;
          delete state.last_verified_utc;
          dirty = true;
        }
      }
      if (!state.first_launch_utc) {
        state.first_launch_utc = nowIso;
        state.trial_hmac = computeTrialHmac(nowIso);
        dirty = true;
      }
      if (!state.max_seen_utc) {
        state.max_seen_utc = nowIso;
        dirty = true;
      }
      if (!state.daily_counters || typeof state.daily_counters !== "object") {
        state.daily_counters = { date: utcDateKey(nowMs), p2p_sent: 0, video_downloads: 0 };
        dirty = true;
      }
      if (!state.cached_config || typeof state.cached_config !== "object") {
        state.cached_config = {};
        dirty = true;
      }
      if (dirty) saveState();
    }

    function getEffectiveNow(updateMax) {
      var rawNow = Number(nowFn());
      var maxSeen = parseIsoMs(state.max_seen_utc);
      var rollback = Boolean(state.clock_rollback_detected);
      var dirty = false;
      var effNow = rawNow;

      if (maxSeen !== null) {
        if (rawNow < maxSeen - CLOCK_ROLLBACK_TOLERANCE_MS) {
          rollback = true;
          if (!state.clock_rollback_detected) {
            state.clock_rollback_detected = true;
            dirty = true;
          }
          effNow = maxSeen;
        } else {
          effNow = Math.max(rawNow, maxSeen);
          if (updateMax && rawNow > maxSeen) {
            state.max_seen_utc = new Date(rawNow).toISOString();
            dirty = true;
          }
        }
      } else if (updateMax) {
        state.max_seen_utc = new Date(rawNow).toISOString();
        dirty = true;
      }
      if (dirty) saveState();
      return { nowMs: effNow, rollback: rollback };
    }

    function ensureDailyCounters(effMs) {
      var today = utcDateKey(effMs);
      if (!state.daily_counters || state.daily_counters.date !== today) {
        state.daily_counters = { date: today, p2p_sent: 0, video_downloads: 0 };
        saveState();
      }
      return state.daily_counters;
    }

    function getFreeLimits() {
      var cached = state.cached_config && state.cached_config.free_limits;
      var limits = Object.assign({}, DEFAULT_FREE_LIMITS);
      if (cached && typeof cached === "object") {
        ["p2p_transfers_per_day", "p2p_max_file_mb", "max_paired_devices", "video_downloads_per_day", "video_max_height", "video_max_concurrent"].forEach(function (k) {
          if (typeof cached[k] !== "undefined" && cached[k] !== null) {
            var n = Number(cached[k]);
            if (isFinite(n)) limits[k] = Math.floor(n);
          }
        });
        if (typeof cached.browser_unlimited === "boolean") limits.browser_unlimited = cached.browser_unlimited;
      }
      return limits;
    }

    function isTrialIntact() {
      var firstIso = String(state.first_launch_utc || "").trim();
      var stored = String(state.trial_hmac || "").trim();
      var firstMs = parseIsoMs(firstIso);
      if (firstMs === null || !stored) return { intact: false, firstMs: null };
      var expected = computeTrialHmac(firstIso);
      if (!expected || stored !== expected) return { intact: false, firstMs: firstMs };
      return { intact: true, firstMs: firstMs };
    }

    function getStatus() {
      var eff = getEffectiveNow(true);
      var counters = ensureDailyCounters(eff.nowMs);
      var freeLimits = getFreeLimits();
      var cachedCfg = state.cached_config || {};
      var offers = enrichOffers(cachedCfg.offers);
      var supportWhatsapp = String(cachedCfg.support_whatsapp || "").trim();
      var rawPm = cachedCfg.payment_methods;
      var paymentMethods = {
        whatsapp: rawPm && typeof rawPm === "object" ? Boolean(rawPm.whatsapp) : Boolean(supportWhatsapp),
        singpay: rawPm && typeof rawPm === "object" ? Boolean(rawPm.singpay) : false,
        lemonsqueezy: rawPm && typeof rawPm === "object" ? Boolean(rawPm.lemonsqueezy) : false
      };

      var trialInfo = isTrialIntact();
      var trialTampered = !trialInfo.intact;
      var trialDaysLeft = 0;
      if (trialInfo.intact && trialInfo.firstMs !== null) {
        var trialEndMs = trialInfo.firstMs + TRIAL_DAYS * 86400 * 1000;
        var rem = trialEndMs - eff.nowMs;
        if (rem > 0) trialDaysLeft = Math.max(1, Math.ceil(rem / (86400 * 1000)));
      }

      var token = String(state.token || "").trim();
      var lastVerMs = parseIsoMs(state.last_verified_utc);
      var offlineGraceExpired = false;
      var tokenExpired = false;

      if (token) {
        try {
          var payload = verifyEd25519Token(token, publicKeyB64, deviceId, naclLib);
          var isLifetime = payload.expires_at === null || typeof payload.expires_at === "undefined";
          var expMs = isLifetime ? null : parseIsoMs(payload.expires_at);
          var notExpired = isLifetime || (expMs !== null && expMs > eff.nowMs);

          if (!notExpired) {
            tokenExpired = true;
          } else if (lastVerMs === null) {
            offlineGraceExpired = true;
          } else {
            var ageHours = Math.max(0, (eff.nowMs - lastVerMs) / (3600 * 1000));
            if (ageHours <= OFFLINE_GRACE_HOURS) {
              var plan = String(payload.plan || "starter_monthly");
              var planLabel = PLAN_LABELS_FR[plan] || plan;
              var offlineGrace = Boolean(lastCheckOffline || ageHours >= 12.5);
              return {
                tier: "pro",
                is_pro: true,
                offline_grace: offlineGrace,
                offline_grace_expired: false,
                offline_grace_hours_left: Math.round(Math.max(0, OFFLINE_GRACE_HOURS - ageHours) * 10) / 10,
                token_expired: false,
                trial_days_left: 0,
                trial_tampered: trialTampered,
                clock_rollback_detected: eff.rollback,
                plan: plan,
                plan_label: planLabel,
                expires_at: isLifetime ? null : payload.expires_at,
                is_lifetime: isLifetime,
                max_devices: Number(payload.max_devices || 2),
                devices_used: Number(payload.devices_used || 1),
                masked_key: String(state.masked_key || "ND-PRO-****-****-" + (payload.code_last4 || "****")),
                device_id: deviceId,
                free_limits: freeLimits,
                daily_p2p_used: Number(counters.p2p_sent || 0),
                daily_video_used: Number(counters.video_downloads || 0),
                offers: offers,
                support_whatsapp: supportWhatsapp,
                payment_methods: paymentMethods,
                badge_text: offlineGrace ? "Pro (HL)" : "Pro",
                last_verified_utc: state.last_verified_utc
              };
            } else {
              offlineGraceExpired = true;
            }
          }
        } catch (_e) {
          tokenExpired = false;
        }
      }

      if (trialDaysLeft > 0) {
        return {
          tier: "trial",
          is_pro: true,
          offline_grace: false,
          offline_grace_expired: offlineGraceExpired,
          offline_grace_hours_left: 0,
          token_expired: tokenExpired,
          trial_days_left: trialDaysLeft,
          trial_tampered: trialTampered,
          clock_rollback_detected: eff.rollback,
          plan: "trial",
          plan_label: "Essai gratuit 7 jours",
          expires_at: trialInfo.firstMs ? new Date(trialInfo.firstMs + TRIAL_DAYS * 86400 * 1000).toISOString() : null,
          is_lifetime: false,
          max_devices: Number(freeLimits.max_paired_devices || 2),
          devices_used: 1,
          masked_key: "",
          device_id: deviceId,
          free_limits: freeLimits,
          daily_p2p_used: Number(counters.p2p_sent || 0),
          daily_video_used: Number(counters.video_downloads || 0),
          offers: offers,
          support_whatsapp: supportWhatsapp,
          payment_methods: paymentMethods,
          badge_text: "Essai " + trialDaysLeft + " j",
          last_verified_utc: state.last_verified_utc || null
        };
      }

      return {
        tier: "free",
        is_pro: false,
        offline_grace: false,
        offline_grace_expired: offlineGraceExpired,
        offline_grace_hours_left: 0,
        token_expired: tokenExpired,
        trial_days_left: 0,
        trial_tampered: trialTampered,
        clock_rollback_detected: eff.rollback,
        plan: "free",
        plan_label: "Version gratuite",
        expires_at: null,
        is_lifetime: false,
        max_devices: Number(freeLimits.max_paired_devices || 2),
        devices_used: 1,
        masked_key: String(state.masked_key || ""),
        device_id: deviceId,
        free_limits: freeLimits,
        daily_p2p_used: Number(counters.p2p_sent || 0),
        daily_video_used: Number(counters.video_downloads || 0),
        offers: offers,
        support_whatsapp: supportWhatsapp,
        payment_methods: paymentMethods,
        badge_text: "Pro",
        last_verified_utc: state.last_verified_utc || null
      };
    }

    function canSendP2p(fileSizesBytes) {
      var st = getStatus();
      if (st.is_pro) return { allowed: true, reason: "" };
      var limits = st.free_limits;
      if (st.daily_p2p_used >= limits.p2p_transfers_per_day) {
        return {
          allowed: false,
          reason: "Limite gratuite atteinte : " + st.daily_p2p_used + "/" + limits.p2p_transfers_per_day + " transferts P2P envoyés aujourd'hui. Passez à NetDrop Pro pour envoyer en illimité."
        };
      }
      var maxBytes = limits.p2p_max_file_mb * 1024 * 1024;
      var largest = 0;
      (Array.isArray(fileSizesBytes) ? fileSizesBytes : []).forEach(function (s) {
        var n = Number(s || 0);
        if (n > largest) largest = n;
      });
      if (largest > maxBytes) {
        return {
          allowed: false,
          reason: "Fichier trop volumineux pour la version gratuite (" + Math.round(largest / (1024 * 1024)) + " Mo > " + limits.p2p_max_file_mb + " Mo). Passez à NetDrop Pro pour envoyer sans limite de taille."
        };
      }
      return { allowed: true, reason: "" };
    }

    function recordP2pSend() {
      var eff = getEffectiveNow(true);
      var c = ensureDailyCounters(eff.nowMs);
      c.p2p_sent = Number(c.p2p_sent || 0) + 1;
      saveState();
    }

    function canAddDevice(currentPairedCount) {
      var st = getStatus();
      if (Number(currentPairedCount || 0) >= st.max_devices) {
        return {
          allowed: false,
          reason: st.tier === "pro"
            ? "Limite atteinte pour votre offre " + st.plan_label + " (" + currentPairedCount + "/" + st.max_devices + " appareils)."
            : "Limite atteinte : " + currentPairedCount + "/" + st.max_devices + " appareils appairés maximum en version gratuite/essai. Passez à NetDrop Pro pour en ajouter davantage."
        };
      }
      return { allowed: true, reason: "" };
    }

    function canStartVideoDownload(requestedHeight, activeDownloadsCount, isQueueOrBatch) {
      var st = getStatus();
      if (st.is_pro) return { allowed: true, reason: "" };
      var limits = st.free_limits;
      if (isQueueOrBatch) {
        return { allowed: false, reason: "La file d'attente et le téléchargement par lot sont réservés à NetDrop Pro." };
      }
      if (Number(activeDownloadsCount || 0) >= limits.video_max_concurrent) {
        return {
          allowed: false,
          reason: "Limite gratuite atteinte : " + limits.video_max_concurrent + " téléchargement vidéo simultané maximum. Attendez la fin du téléchargement en cours ou passez à NetDrop Pro."
        };
      }
      if (st.daily_video_used >= limits.video_downloads_per_day) {
        return {
          allowed: false,
          reason: "Limite gratuite atteinte : " + st.daily_video_used + "/" + limits.video_downloads_per_day + " téléchargements vidéo effectués aujourd'hui. Passez à NetDrop Pro pour télécharger sans limite."
        };
      }
      if (requestedHeight && Number(requestedHeight) > limits.video_max_height) {
        return {
          allowed: false,
          reason: "La résolution " + Number(requestedHeight) + "p est réservée à NetDrop Pro (version gratuite limitée à " + limits.video_max_height + "p)."
        };
      }
      return { allowed: true, reason: "" };
    }

    function recordVideoDownload() {
      var eff = getEffectiveNow(true);
      var c = ensureDailyCounters(eff.nowMs);
      c.video_downloads = Number(c.video_downloads || 0) + 1;
      saveState();
    }

    function canUseMapNavigation() {
      var st = getStatus();
      if (st.is_pro) return { allowed: true, reason: "" };
      return {
        allowed: false,
        reason: "La navigation GPS « Carte » (itinéraires, heure d'arrivée et guidage vocal) est réservée à NetDrop Pro. Activez une clé ou choisissez une offre pour débloquer cette fonctionnalité."
      };
    }

    function httpRequest(method, path, bodyObj) {
      if (!fetchFn) {
        return Promise.reject(new Error("fetch indisponible"));
      }
      var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
      var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, HTTP_TIMEOUT_MS) : null;
      var reqOpts = {
        method: method,
        headers: { "Content-Type": "application/json" }
      };
      if (ctrl) reqOpts.signal = ctrl.signal;
      if (bodyObj) reqOpts.body = JSON.stringify(bodyObj);
      return fetchFn(serverUrl + path, reqOpts)
        .then(function (resp) {
          return resp.json().catch(function () { return {}; }).then(function (data) {
            return { status: resp.status, data: (data && typeof data === "object") ? data : {} };
          });
        })
        .finally(function () {
          if (timer) clearTimeout(timer);
        });
    }

    function fetchConfig() {
      return httpRequest("GET", "/api/license/config")
        .then(function (res) {
          if (res.status === 200 && res.data.ok) {
            state.cached_config = {
              offers: res.data.offers,
              free_limits: res.data.free_limits,
              support_whatsapp: String(res.data.support_whatsapp || "").trim(),
              payment_methods: res.data.payment_methods,
              trial_days: res.data.trial_days || TRIAL_DAYS,
              currency: res.data.currency || "FCFA",
              updated_at: new Date(Number(nowFn())).toISOString()
            };
            saveState();
            return { ok: true, status: getStatus() };
          }
          return { ok: false, error: "server_error", message: "Impossible d'actualiser les offres." };
        })
        .catch(function () {
          return { ok: false, error: "network_error", message: "Serveur temporairement inaccessible (réveil en cours possible)." };
        });
    }

    function activate(code, overrideName) {
      var normCode = normalizeLicenseCode(code);
      if (!normCode || normCode.length < 8) {
        return Promise.resolve({
          ok: false,
          error: "invalid_code",
          message: "Veuillez saisir une clé valide au format ND-PRO-XXXX-XXXX-XXXX."
        });
      }
      var effName = String(overrideName || deviceName || deviceId).trim();
      return httpRequest("POST", "/api/license/activate", {
        code: normCode,
        device_id: deviceId,
        device_name: effName,
        platform: platform
      })
        .then(function (res) {
          if (res.status === 200 && res.data.ok && res.data.token) {
            var token = String(res.data.token).trim();
            try {
              verifyEd25519Token(token, publicKeyB64, deviceId, naclLib);
            } catch (err) {
              return { ok: false, error: "invalid_token", message: "Réponse de licence rejetée : " + String((err && err.message) || err) };
            }
            var eff = getEffectiveNow(true);
            deviceName = effName;
            state.token = token;
            state.masked_key = maskLicenseKey(normCode);
            state.last_verified_utc = new Date(eff.nowMs).toISOString();
            lastCheckOffline = false;
            saveState();
            return { ok: true, status: getStatus(), message: "Licence NetDrop Pro activée avec succès !" };
          }
          var errCode = String(res.data.error || ("http_" + res.status));
          return {
            ok: false,
            error: errCode,
            message: translateServerError(errCode, res.data.message, res.data),
            devices: res.data.devices
          };
        })
        .catch(function () {
          return {
            ok: false,
            error: "network_error",
            message: "Impossible de joindre le serveur de licences. Vérifiez votre connexion (le serveur gratuit peut prendre jusqu'à 60 s pour se réveiller)."
          };
        });
    }

    function check() {
      var token = String(state.token || "").trim();
      if (!token) return Promise.resolve({ ok: true, offline: false, status: getStatus() });
      return httpRequest("POST", "/api/license/check", { token: token, device_id: deviceId })
        .then(function (res) {
          if (res.status === 200 && res.data.ok && res.data.token) {
            var newToken = String(res.data.token).trim();
            try {
              verifyEd25519Token(newToken, publicKeyB64, deviceId, naclLib);
            } catch (err) {
              return { ok: false, offline: false, error: "invalid_token", message: String((err && err.message) || err), status: getStatus() };
            }
            var eff = getEffectiveNow(true);
            state.token = newToken;
            state.last_verified_utc = new Date(eff.nowMs).toISOString();
            lastCheckOffline = false;
            saveState();
            return { ok: true, offline: false, status: getStatus() };
          }
          var errCode = String(res.data.error || "").trim().toLowerCase();
          if (res.status === 401 || res.status === 403 || res.status === 404 || TERMINAL_CHECK_ERRORS[errCode]) {
            delete state.token;
            delete state.last_verified_utc;
            lastCheckOffline = false;
            saveState();
            return {
              ok: false,
              offline: false,
              error: errCode || "revoked",
              message: translateServerError(errCode, res.data.message, res.data),
              status: getStatus()
            };
          }
          lastCheckOffline = true;
          return {
            ok: false,
            offline: true,
            error: errCode || ("http_" + res.status),
            message: "Serveur temporairement indisponible. Mode hors ligne maintenu (72 h max).",
            status: getStatus()
          };
        })
        .catch(function () {
          lastCheckOffline = true;
          return {
            ok: false,
            offline: true,
            error: "network_error",
            message: "Mode hors ligne : votre licence reste active pendant le délai de grâce (72 h).",
            status: getStatus()
          };
        });
    }

    function deactivate() {
      var token = String(state.token || "").trim();
      if (!token) return Promise.resolve({ ok: true, status: getStatus(), message: "Aucune licence active sur cet appareil." });
      return httpRequest("POST", "/api/license/deactivate", { token: token, device_id: deviceId })
        .then(function (res) {
          var errCode = String(res.data.error || "").trim().toLowerCase();
          if ((res.status === 200 && res.data.ok) || res.status === 401 || res.status === 403 || res.status === 404 || TERMINAL_CHECK_ERRORS[errCode]) {
            delete state.token;
            delete state.last_verified_utc;
            delete state.masked_key;
            lastCheckOffline = false;
            saveState();
            return { ok: true, status: getStatus(), message: "Appareil désactivé. Cette place est maintenant libre." };
          }
          return { ok: false, error: errCode || ("http_" + res.status), message: translateServerError(errCode, res.data.message, res.data) };
        })
        .catch(function () {
          return {
            ok: false,
            error: "network_error",
            message: "Impossible de joindre le serveur pour désactiver cet appareil. Réessayez avec une connexion internet."
          };
        });
    }

    function buildWhatsappPurchaseUrl(offer) {
      var st = getStatus();
      var digits = normalizeWhatsappDigits(st.support_whatsapp || "");
      if (!digits) return "";
      var label = String((offer && (offer.label || offer.plan)) || "NetDrop Pro");
      var priceStr = formatPriceFcfa(offer ? offer.price : 0, offer ? offer.currency : "FCFA");
      var eurStr = formatEurApprox(offer ? offer.price : 0);
      var maxDev = Number((offer && offer.max_devices) || 1);
      var durStr = (!offer || offer.duration_days === null || typeof offer.duration_days === "undefined")
        ? "À vie"
        : Number(offer.duration_days) + " jours";
      var msg =
        "Bonjour, je souhaite activer l'offre NetDrop Pro « " + label + " » (" +
        priceStr + " / " + eurStr + " — " + durStr + " — " + maxDev + " appareil" + (maxDev > 1 ? "s" : "") + ").\n" +
        "Gabon : Airtel Money / Moov Money • Hors Gabon : paiement international.\n" +
        "ID appareil : " + deviceId;
      return "https://wa.me/" + digits + "?text=" + encodeURIComponent(msg);
    }

    loadOrInit();

    return {
      updateIdentity: function (newId, newName) {
        if (newId) deviceId = String(newId).trim();
        if (newName) deviceName = String(newName).trim();
      },
      getStatus: getStatus,
      canSendP2p: canSendP2p,
      recordP2pSend: recordP2pSend,
      canAddDevice: canAddDevice,
      canStartVideoDownload: canStartVideoDownload,
      recordVideoDownload: recordVideoDownload,
      canUseMapNavigation: canUseMapNavigation,
      fetchConfig: fetchConfig,
      activate: activate,
      check: check,
      deactivate: deactivate,
      buildWhatsappPurchaseUrl: buildWhatsappPurchaseUrl,
      getAuthToken: function () { return String(state.token || "").trim(); }
    };
  }

  var api = {
    LICENSE_SERVER_URL: LICENSE_SERVER_URL,
    LICENSE_PUBLIC_KEY_B64: LICENSE_PUBLIC_KEY_B64,
    TRIAL_DAYS: TRIAL_DAYS,
    OFFLINE_GRACE_HOURS: OFFLINE_GRACE_HOURS,
    AUTO_CHECK_INTERVAL_MS: AUTO_CHECK_INTERVAL_MS,
    DEFAULT_OFFERS: DEFAULT_OFFERS,
    DEFAULT_FREE_LIMITS: DEFAULT_FREE_LIMITS,
    formatLicenseKeyInput: formatLicenseKeyInput,
    normalizeLicenseCode: normalizeLicenseCode,
    maskLicenseKey: maskLicenseKey,
    EUR_XAF_RATE: EUR_XAF_RATE,
    formatPriceFcfa: formatPriceFcfa,
    formatEurApprox: formatEurApprox,
    normalizeWhatsappDigits: normalizeWhatsappDigits,
    verifyEd25519Token: verifyEd25519Token,
    createManager: createManager
  };

  if (typeof root !== "undefined") root.NetDropLicense = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
