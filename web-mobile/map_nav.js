/* NetDrop Mobile — Navigation GPS « Carte » (MapLibre GL JS + OpenFreeMap, réservée à NetDrop Pro) */
(function (root) {
  "use strict";

  var DEFAULT_CENTER = { lat: 0.4162, lng: 9.4673, label: "Libreville, Gabon" };
  var OPENFREEMAP_STYLE_URL = "https://tiles.openfreemap.org/styles/fiord";
  var OPENFREEMAP_ATTRIBUTION = "OpenFreeMap © OpenMapTiles • Données © OpenStreetMap";
  var OSM_FALLBACK_STYLE = {
    version: 8,
    sources: {
      "osm-raster": {
        type: "raster",
        tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
        tileSize: 256,
        attribution: "© OpenStreetMap"
      }
    },
    layers: [
      {
        id: "osm-raster-layer",
        type: "raster",
        source: "osm-raster",
        minzoom: 0,
        maxzoom: 19
      }
    ]
  };
  var PHOTON_API = "https://photon.komoot.io/api/";
  var NOMINATIM_API = "https://nominatim.openstreetmap.org/search";
  var OSRM_API = "https://router.project-osrm.org/route/v1/driving/";

  var SRC_ROUTES_ALT = "nd-routes-alt";
  var SRC_ROUTES_PRIMARY = "nd-routes-primary";
  var SRC_GPS_ACCURACY = "nd-gps-accuracy";
  var LAYER_ROUTES_ALT = "nd-routes-alt-layer";
  var LAYER_ROUTES_PRIMARY_GLOW = "nd-routes-primary-glow";
  var LAYER_ROUTES_PRIMARY = "nd-routes-primary-layer";
  var LAYER_GPS_ACCURACY_FILL = "nd-gps-accuracy-fill";
  var LAYER_GPS_ACCURACY_LINE = "nd-gps-accuracy-line";

  var REROUTE_THRESHOLD_METERS = 55;
  var REROUTE_COOLDOWN_MS = 12000;
  var EARTH_RADIUS_M = 6371000;

  function toRad(deg) {
    return (Number(deg) * Math.PI) / 180;
  }

  function haversineMeters(lat1, lng1, lat2, lng2) {
    var dLat = toRad(lat2 - lat1);
    var dLng = toRad(lng2 - lng1);
    var a =
      Math.sin(dLat / 2) * Math.sin(dLat / 2) +
      Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) *
      Math.sin(dLng / 2) * Math.sin(dLng / 2);
    var c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
    return EARTH_RADIUS_M * c;
  }

  function normalizePoint(pt) {
    if (!pt) return null;
    if (Array.isArray(pt) && pt.length >= 2) {
      // GeoJSON order: [lng, lat]
      var lng = Number(pt[0]);
      var lat = Number(pt[1]);
      if (!isFinite(lat) || !isFinite(lng)) return null;
      return { lat: lat, lng: lng };
    }
    if (typeof pt === "object") {
      var oLat = Number(pt.lat);
      var oLng = Number(pt.lng != null ? pt.lng : pt.lon);
      if (!isFinite(oLat) || !isFinite(oLng)) return null;
      return { lat: oLat, lng: oLng };
    }
    return null;
  }

  function distanceToSegmentMeters(pLat, pLng, aLat, aLng, bLat, bLng) {
    var cosLat = Math.cos(toRad(pLat));
    var kx = cosLat * 111320;
    var ky = 110540;
    var ax = (aLng - pLng) * kx;
    var ay = (aLat - pLat) * ky;
    var bx = (bLng - pLng) * kx;
    var by = (bLat - pLat) * ky;
    var dx = bx - ax;
    var dy = by - ay;
    var lenSq = dx * dx + dy * dy;
    if (lenSq <= 0.0001) return Math.sqrt(ax * ax + ay * ay);
    var t = -(ax * dx + ay * dy) / lenSq;
    if (t < 0) t = 0;
    else if (t > 1) t = 1;
    var cx = ax + t * dx;
    var cy = ay + t * dy;
    return Math.sqrt(cx * cx + cy * cy);
  }

  function distanceToPolylineMeters(lat, lng, coords) {
    if (!Array.isArray(coords) || coords.length === 0) return Infinity;
    var p0 = normalizePoint(coords[0]);
    if (!p0) return Infinity;
    if (coords.length === 1) return haversineMeters(lat, lng, p0.lat, p0.lng);
    var minDist = Infinity;
    var prev = p0;
    for (var i = 1; i < coords.length; i++) {
      var curr = normalizePoint(coords[i]);
      if (!curr) continue;
      var d = distanceToSegmentMeters(lat, lng, prev.lat, prev.lng, curr.lat, curr.lng);
      if (d < minDist) minDist = d;
      prev = curr;
    }
    return minDist;
  }

  function buildCircleGeoJson(lat, lng, radiusMeters) {
    var r = Math.min(Math.max(Number(radiusMeters) || 20, 8), 250);
    var steps = 32;
    var ring = [];
    var cosLat = Math.max(0.1, Math.cos(toRad(lat)));
    for (var i = 0; i <= steps; i++) {
      var angle = (i / steps) * 2 * Math.PI;
      var dLat = (r * Math.sin(angle)) / 110540;
      var dLng = (r * Math.cos(angle)) / (111320 * cosLat);
      ring.push([lng + dLng, lat + dLat]);
    }
    return {
      type: "FeatureCollection",
      features: [{
        type: "Feature",
        properties: {},
        geometry: { type: "Polygon", coordinates: [ring] }
      }]
    };
  }

  function emptyFeatureCollection() {
    return { type: "FeatureCollection", features: [] };
  }

  function formatDistanceFr(meters) {
    var m = Number(meters);
    if (!isFinite(m) || m < 0) return "—";
    if (m < 1000) {
      var rounded = Math.max(0, Math.round(m / 10) * 10);
      return rounded + " m";
    }
    var km = m / 1000;
    if (km >= 100) return Math.round(km) + " km";
    return km.toFixed(1).replace(".", ",") + " km";
  }

  function formatDurationFr(seconds) {
    var s = Number(seconds);
    if (!isFinite(s) || s < 0) return "—";
    var totalMin = Math.max(1, Math.round(s / 60));
    if (totalMin < 60) return totalMin + " min";
    var h = Math.floor(totalMin / 60);
    var m = totalMin % 60;
    if (m === 0) return h + " h";
    return h + " h " + (m < 10 ? "0" + m : m);
  }

  function formatEtaClock(nowMs, durationSeconds) {
    var base = Number(nowMs);
    var dur = Number(durationSeconds);
    if (!isFinite(base) || !isFinite(dur) || dur < 0) return "--:--";
    var dt = new Date(base + dur * 1000);
    var hh = dt.getHours();
    var mm = dt.getMinutes();
    return (hh < 10 ? "0" + hh : hh) + ":" + (mm < 10 ? "0" + mm : mm);
  }

  function formatModifierFr(modifier) {
    var mod = String(modifier || "").toLowerCase();
    if (mod === "left") return "à gauche";
    if (mod === "right") return "à droite";
    if (mod === "slight left") return "légèrement à gauche";
    if (mod === "slight right") return "légèrement à droite";
    if (mod === "sharp left") return "franchement à gauche";
    if (mod === "sharp right") return "franchement à droite";
    if (mod === "uturn") return "demi-tour";
    return "tout droit";
  }

  function formatManeuverFr(step) {
    if (!step || typeof step !== "object") return "Continuez sur l'itinéraire";
    var man = step.maneuver || {};
    var type = String(man.type || "").toLowerCase();
    var mod = String(man.modifier || "").toLowerCase();
    var street = String(step.name || "").trim();
    var onStreet = street ? " sur " + street : "";

    if (type === "arrive") return "Vous êtes arrivé à destination";
    if (type === "depart") {
      return street ? "Démarrez sur " + street : "Démarrez sur l'itinéraire";
    }
    if (type === "roundabout" || type === "rotary") {
      var exit = Number(man.exit || 0);
      var exitTxt = exit > 0 ? " et prenez la " + exit + (exit === 1 ? "re" : "e") + " sortie" : "";
      return "Prenez le rond-point" + exitTxt + onStreet;
    }
    if (type === "exit roundabout" || type === "exit rotary") {
      return "Sortez du rond-point" + onStreet;
    }
    if (type === "fork") {
      return "Restez " + formatModifierFr(mod) + onStreet;
    }
    if (type === "merge") {
      return "Insérez-vous " + formatModifierFr(mod) + onStreet;
    }
    if (type === "on ramp" || type === "off ramp") {
      return "Prenez la bretelle " + formatModifierFr(mod) + onStreet;
    }
    if (type === "turn" || type === "end of road" || type === "new name") {
      if (mod === "uturn") return "Faites demi-tour" + onStreet;
      if (mod === "straight" || !mod) return "Continuez tout droit" + onStreet;
      return "Tournez " + formatModifierFr(mod) + onStreet;
    }
    return street ? "Continuez sur " + street : "Continuez tout droit";
  }

  function buildStepInstructionFr(step, distMeters) {
    var action = formatManeuverFr(step);
    var d = Number(distMeters);
    if (!isFinite(d) || d <= 20) return action;
    var man = (step && step.maneuver) || {};
    if (String(man.type || "").toLowerCase() === "arrive" && d <= 40) {
      return "Vous êtes arrivé à destination";
    }
    var lowered = action.charAt(0).toLowerCase() + action.slice(1);
    return "Dans " + formatDistanceFr(d) + ", " + lowered;
  }

  function normalizePhotonFeature(feat) {
    if (!feat || !feat.geometry || !Array.isArray(feat.geometry.coordinates)) return null;
    var lng = Number(feat.geometry.coordinates[0]);
    var lat = Number(feat.geometry.coordinates[1]);
    if (!isFinite(lat) || !isFinite(lng)) return null;
    var p = feat.properties || {};
    var name = String(p.name || p.street || p.city || p.state || p.country || "").trim();
    if (!name) return null;
    var parts = [];
    if (p.street && p.street !== name) parts.push(p.street);
    if (p.district && p.district !== name) parts.push(p.district);
    if (p.city && p.city !== name) parts.push(p.city);
    else if (p.state && p.state !== name) parts.push(p.state);
    if (p.country) parts.push(p.country);
    return {
      name: name,
      subtitle: parts.join(", "),
      lat: lat,
      lng: lng,
      source: "photon"
    };
  }

  function normalizeNominatimItem(item) {
    if (!item) return null;
    var lat = Number(item.lat);
    var lng = Number(item.lon);
    if (!isFinite(lat) || !isFinite(lng)) return null;
    var display = String(item.display_name || "").trim();
    var chunks = display.split(",").map(function (c) { return c.trim(); }).filter(Boolean);
    var name = String(item.name || chunks[0] || display).trim();
    if (!name) return null;
    var subtitle = chunks.slice(chunks[0] === name ? 1 : 0, 4).join(", ");
    return {
      name: name,
      subtitle: subtitle,
      lat: lat,
      lng: lng,
      source: "nominatim"
    };
  }

  function searchDestinations(query, options) {
    var q = String(query || "").trim();
    if (q.length < 2) return Promise.resolve([]);
    var opts = options || {};
    var fetchFn = opts.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    if (!fetchFn) return Promise.reject(new Error("Réseau indisponible."));
    var limit = Math.max(1, Math.min(10, Number(opts.limit || 6)));
    var lat = isFinite(Number(opts.lat)) ? Number(opts.lat) : DEFAULT_CENTER.lat;
    var lng = isFinite(Number(opts.lng)) ? Number(opts.lng) : DEFAULT_CENTER.lng;

    var photonUrl =
      PHOTON_API +
      "?q=" + encodeURIComponent(q) +
      "&lang=fr&limit=" + limit +
      "&lat=" + lat.toFixed(4) +
      "&lon=" + lng.toFixed(4);

    function tryNominatim() {
      var viewbox = [
        (lng - 1.5).toFixed(3),
        (lat + 1.5).toFixed(3),
        (lng + 1.5).toFixed(3),
        (lat - 1.5).toFixed(3)
      ].join(",");
      var nomUrl =
        NOMINATIM_API +
        "?format=jsonv2&q=" + encodeURIComponent(q) +
        "&accept-language=fr&limit=" + limit +
        "&viewbox=" + encodeURIComponent(viewbox);
      return fetchFn(nomUrl, { headers: { Accept: "application/json" } })
        .then(function (resp) {
          if (!resp || !resp.ok) throw new Error("Recherche indisponible");
          return resp.json();
        })
        .then(function (arr) {
          if (!Array.isArray(arr)) return [];
          return arr.map(normalizeNominatimItem).filter(Boolean).slice(0, limit);
        });
    }

    return fetchFn(photonUrl, { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp || !resp.ok) throw new Error("Photon indisponible");
        return resp.json();
      })
      .then(function (data) {
        var features = data && Array.isArray(data.features) ? data.features : [];
        var list = features.map(normalizePhotonFeature).filter(Boolean).slice(0, limit);
        if (list.length > 0) return list;
        return tryNominatim();
      })
      .catch(function () {
        return tryNominatim();
      });
  }

  function fetchOsrmRoutes(origin, dest, options) {
    var o = normalizePoint(origin);
    var d = normalizePoint(dest);
    if (!o || !d) return Promise.reject(new Error("Coordonnées d'itinéraire invalides."));
    var opts = options || {};
    var fetchFn = opts.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    if (!fetchFn) return Promise.reject(new Error("Réseau indisponible."));

    var url =
      OSRM_API +
      o.lng.toFixed(6) + "," + o.lat.toFixed(6) + ";" +
      d.lng.toFixed(6) + "," + d.lat.toFixed(6) +
      "?alternatives=true&steps=true&overview=full&geometries=geojson";

    return fetchFn(url, { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp || !resp.ok) throw new Error("Serveur d'itinéraires indisponible");
        return resp.json();
      })
      .then(function (data) {
        if (!data || data.code !== "Ok" || !Array.isArray(data.routes) || data.routes.length === 0) {
          throw new Error("Aucun itinéraire routier trouvé pour cette destination.");
        }
        var routes = data.routes.map(function (r, idx) {
          var coords = (r.geometry && Array.isArray(r.geometry.coordinates))
            ? r.geometry.coordinates
            : [];
          var legs = Array.isArray(r.legs) ? r.legs : [];
          var steps = [];
          legs.forEach(function (leg) {
            if (leg && Array.isArray(leg.steps)) {
              leg.steps.forEach(function (st) { steps.push(st); });
            }
          });
          var summary = legs[0] && legs[0].summary ? String(legs[0].summary) : "";
          return {
            id: idx,
            distance: Number(r.distance || 0),
            duration: Number(r.duration || 0),
            coords: coords,
            steps: steps,
            summary: summary
          };
        });
        routes.sort(function (a, b) { return a.duration - b.duration; });
        return { routes: routes, origin: o, dest: d };
      });
  }

  function createArrowEl() {
    var wrap = document.createElement("div");
    wrap.className = "nd-gps-marker";
    wrap.innerHTML =
      '<svg width="34" height="34" viewBox="0 0 32 32" fill="none">' +
      '<circle cx="16" cy="16" r="13" fill="rgba(59,130,246,0.22)" stroke="rgba(147,197,253,0.75)" stroke-width="1.5"/>' +
      '<path d="M16 5L23.5 23L16 19L8.5 23L16 5Z" fill="#3B82F6" stroke="#FFFFFF" stroke-width="2" stroke-linejoin="round"/>' +
      '</svg>';
    return wrap;
  }

  function createDestEl() {
    var wrap = document.createElement("div");
    wrap.className = "nd-dest-marker";
    wrap.innerHTML =
      '<svg width="28" height="34" viewBox="0 0 28 34" fill="none">' +
      '<path d="M14 2C7.37 2 2 7.37 2 14C2 22.5 14 32 14 32C14 32 26 22.5 26 14C26 7.37 20.63 2 14 2Z" fill="#EF4444" stroke="#FFFFFF" stroke-width="2"/>' +
      '<circle cx="14" cy="14" r="5" fill="#FFFFFF"/>' +
      '</svg>';
    return wrap;
  }

  function setKeepScreenAwake(enabled, wakeLockRef) {
    var on = Boolean(enabled);
    try {
      var cap = root && root.Capacitor;
      var nativeStorage = cap && cap.Plugins && cap.Plugins.NetDropStorage;
      if (nativeStorage && nativeStorage.setKeepScreenOn) {
        nativeStorage.setKeepScreenOn({ enabled: on }).catch(function () {});
      }
    } catch (_e) {}
    try {
      var nav = root && root.navigator;
      if (on && nav && nav.wakeLock && typeof nav.wakeLock.request === "function") {
        if (!wakeLockRef.sentinel) {
          nav.wakeLock.request("screen")
            .then(function (s) { wakeLockRef.sentinel = s; })
            .catch(function () {});
        }
      } else if (!on && wakeLockRef.sentinel) {
        wakeLockRef.sentinel.release().catch(function () {});
        wakeLockRef.sentinel = null;
      }
    } catch (_e) {}
  }

  function createMapController(opts) {
    var cfg = opts || {};
    var el = cfg.el || {};
    var getLicenseStatus = typeof cfg.getLicenseStatus === "function"
      ? cfg.getLicenseStatus
      : function () { return { is_pro: false, tier: "free" }; };
    var onToast = typeof cfg.onToast === "function" ? cfg.onToast : function () {};
    var fetchFn = cfg.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    var synth = cfg.speechSynthesis || (root && root.speechSynthesis) || null;

    var map = null;
    var mapReady = false;
    var usingOsmFallback = false;
    var styleLoadedOnce = false;

    var userMarker = null;
    var destMarker = null;
    var currentPos = null;
    var currentHeading = 0;
    var watchHandle = null;
    var watchType = "";
    var wakeLockRef = { sentinel: null };

    var destination = null;
    var routes = [];
    var activeRouteIndex = 0;
    var navigationActive = false;
    var driveMode = false;
    var voiceEnabled = true;
    var currentStepIndex = 0;
    var lastSpokenKey = "";
    var lastRerouteMs = 0;
    var rerouting = false;
    var searchTimer = null;
    var searchSeq = 0;
    var etaRefreshTimer = null;

    function showStatus(msg, isError) {
      if (!el.statusBanner) return;
      if (!msg) {
        el.statusBanner.textContent = "";
        el.statusBanner.classList.add("hidden");
        return;
      }
      el.statusBanner.textContent = msg;
      el.statusBanner.classList.toggle("is-error", Boolean(isError));
      el.statusBanner.classList.remove("hidden");
    }

    function speakFr(text) {
      if (!voiceEnabled || !text || !synth || typeof root.SpeechSynthesisUtterance !== "function") return;
      try {
        synth.cancel();
        var utter = new root.SpeechSynthesisUtterance(String(text));
        utter.lang = "fr-FR";
        utter.rate = 1.0;
        synth.speak(utter);
      } catch (_e) {}
    }

    function updateVoiceButton() {
      if (!el.btnVoice) return;
      el.btnVoice.classList.toggle("is-active", voiceEnabled);
      el.btnVoice.classList.toggle("is-muted", !voiceEnabled);
      el.btnVoice.setAttribute("aria-label", voiceEnabled ? "Couper le guidage vocal" : "Activer le guidage vocal");
      el.btnVoice.title = voiceEnabled ? "Son activé" : "Muet";
      if (el.voiceIconOn && el.voiceIconOff) {
        el.voiceIconOn.classList.toggle("hidden", !voiceEnabled);
        el.voiceIconOff.classList.toggle("hidden", voiceEnabled);
      }
    }

    function updateDriveButton() {
      if (!el.btnDrive) return;
      el.btnDrive.classList.toggle("is-active", driveMode);
      el.btnDrive.title = driveMode ? "Vue conduite active" : "Activer la vue conduite";
    }

    function resizeMap() {
      if (!map) return;
      try { map.resize(); } catch (_e) {}
    }

    function applyLicenseState() {
      var st = getLicenseStatus();
      var allowed = Boolean(st && st.is_pro);
      // Ne jamais interrompre un guidage GPS déjà démarré
      if (navigationActive) {
        if (el.lockedView) el.lockedView.classList.add("hidden");
        if (el.activeView) el.activeView.classList.remove("hidden");
        return;
      }
      if (el.lockedView) el.lockedView.classList.toggle("hidden", allowed);
      if (el.activeView) el.activeView.classList.toggle("hidden", !allowed);
      if (allowed && map) {
        setTimeout(resizeMap, 80);
      }
    }

    function ensureOverlayLayers() {
      if (!map || !mapReady) return;
      try {
        if (!map.getSource(SRC_GPS_ACCURACY)) {
          map.addSource(SRC_GPS_ACCURACY, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_GPS_ACCURACY_FILL)) {
          map.addLayer({
            id: LAYER_GPS_ACCURACY_FILL,
            type: "fill",
            source: SRC_GPS_ACCURACY,
            paint: { "fill-color": "#3B82F6", "fill-opacity": 0.14 }
          });
        }
        if (!map.getLayer(LAYER_GPS_ACCURACY_LINE)) {
          map.addLayer({
            id: LAYER_GPS_ACCURACY_LINE,
            type: "line",
            source: SRC_GPS_ACCURACY,
            paint: { "line-color": "#3B82F6", "line-width": 1.2, "line-opacity": 0.45 }
          });
        }

        if (!map.getSource(SRC_ROUTES_ALT)) {
          map.addSource(SRC_ROUTES_ALT, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_ROUTES_ALT)) {
          map.addLayer({
            id: LAYER_ROUTES_ALT,
            type: "line",
            source: SRC_ROUTES_ALT,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": "#64748B", "line-width": 5, "line-opacity": 0.78 }
          });
        }

        if (!map.getSource(SRC_ROUTES_PRIMARY)) {
          map.addSource(SRC_ROUTES_PRIMARY, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_ROUTES_PRIMARY_GLOW)) {
          map.addLayer({
            id: LAYER_ROUTES_PRIMARY_GLOW,
            type: "line",
            source: SRC_ROUTES_PRIMARY,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": "#2563EB", "line-width": 11, "line-opacity": 0.28 }
          });
        }
        if (!map.getLayer(LAYER_ROUTES_PRIMARY)) {
          map.addLayer({
            id: LAYER_ROUTES_PRIMARY,
            type: "line",
            source: SRC_ROUTES_PRIMARY,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": "#3B82F6", "line-width": 6, "line-opacity": 0.97 }
          });
        }
      } catch (_e) {}
    }

    function switchToOsmFallback() {
      if (!map || usingOsmFallback) return;
      usingOsmFallback = true;
      mapReady = false;
      if (el.canvas) el.canvas.classList.add("nd-osm-fallback");
      try {
        map.setStyle(OSM_FALLBACK_STYLE);
      } catch (_e) {
        return;
      }
      showStatus("Fond de carte de secours activé (OpenStreetMap).", false);
      setTimeout(function () {
        if (el.statusBanner && !el.statusBanner.classList.contains("is-error")) {
          showStatus("", false);
        }
      }, 3500);
    }

    function syncAccuracyCircle() {
      if (!map || !mapReady || !currentPos) return;
      var src = map.getSource(SRC_GPS_ACCURACY);
      if (src) {
        src.setData(buildCircleGeoJson(currentPos.lat, currentPos.lng, currentPos.accuracy));
      }
    }

    function syncRouteSources() {
      if (!map || !mapReady) return;
      var altFeatures = [];
      var primFeatures = [];
      routes.forEach(function (route, idx) {
        if (!Array.isArray(route.coords) || route.coords.length < 2) return;
        var feat = {
          type: "Feature",
          properties: { routeIndex: idx },
          geometry: { type: "LineString", coordinates: route.coords }
        };
        if (idx === activeRouteIndex) primFeatures.push(feat);
        else altFeatures.push(feat);
      });
      var altSrc = map.getSource(SRC_ROUTES_ALT);
      if (altSrc) altSrc.setData({ type: "FeatureCollection", features: altFeatures });
      var primSrc = map.getSource(SRC_ROUTES_PRIMARY);
      if (primSrc) primSrc.setData({ type: "FeatureCollection", features: primFeatures });
    }

    function syncDestMarker() {
      if (!map || !root.maplibregl) return;
      if (!destination) {
        if (destMarker) {
          destMarker.remove();
          destMarker = null;
        }
        return;
      }
      if (!destMarker) {
        destMarker = new root.maplibregl.Marker({ element: createDestEl(), anchor: "bottom" })
          .setLngLat([destination.lng, destination.lat])
          .addTo(map);
      } else {
        destMarker.setLngLat([destination.lng, destination.lat]);
      }
    }

    function ensureMapInitialized() {
      if (map || !el.canvas) return Boolean(map);
      if (!root.maplibregl || typeof root.maplibregl.Map !== "function") {
        showStatus("Module cartographique indisponible sur cet appareil.", true);
        return false;
      }
      var startLat = currentPos ? currentPos.lat : DEFAULT_CENTER.lat;
      var startLng = currentPos ? currentPos.lng : DEFAULT_CENTER.lng;
      try {
        map = new root.maplibregl.Map({
          container: el.canvas,
          style: OPENFREEMAP_STYLE_URL,
          center: [startLng, startLat],
          zoom: currentPos ? 15 : 13,
          minZoom: 1,
          maxZoom: 19,
          maxPitch: 60,
          attributionControl: false
        });
      } catch (_e) {
        showStatus("Accélération graphique indisponible pour la carte sur cet appareil.", true);
        return false;
      }

      // Attribution unique, lisible et conforme (évite la duplication source + custom)
      if (el.canvas) {
        var existingAttrib = el.canvas.parentNode && el.canvas.parentNode.querySelector(".map-attribution");
        if (!existingAttrib && el.canvas.parentNode) {
          var attribEl = document.createElement("div");
          attribEl.className = "map-attribution";
          attribEl.innerHTML =
            '<a href="https://openfreemap.org" target="_blank" rel="noopener">OpenFreeMap</a> ' +
            '© <a href="https://www.openmaptiles.org/" target="_blank" rel="noopener">OpenMapTiles</a> ' +
            '• Données © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>';
          el.canvas.parentNode.appendChild(attribEl);
        }
      }

      map.on("style.load", function () {
        mapReady = true;
        styleLoadedOnce = true;
        ensureOverlayLayers();
        syncAccuracyCircle();
        syncRouteSources();
      });

      map.on("click", LAYER_ROUTES_ALT, function (ev) {
        var feat = ev && ev.features && ev.features[0];
        if (!feat || !feat.properties) return;
        var idx = Number(feat.properties.routeIndex);
        if (isFinite(idx)) selectRoute(idx);
      });

      map.on("mouseenter", LAYER_ROUTES_ALT, function () {
        try { map.getCanvas().style.cursor = "pointer"; } catch (_e) {}
      });
      map.on("mouseleave", LAYER_ROUTES_ALT, function () {
        try { map.getCanvas().style.cursor = ""; } catch (_e) {}
      });

      map.on("error", function () {
        if (!styleLoadedOnce && !usingOsmFallback) {
          switchToOsmFallback();
        }
      });

      return true;
    }

    function updateUserPosition(coords) {
      if (!coords) return;
      var lat = Number(coords.latitude != null ? coords.latitude : coords.lat);
      var lng = Number(coords.longitude != null ? coords.longitude : coords.lng);
      if (!isFinite(lat) || !isFinite(lng)) return;
      var acc = Number(coords.accuracy || 20);
      var heading = Number(coords.heading);
      if (isFinite(heading) && heading >= 0) currentHeading = heading;
      currentPos = { lat: lat, lng: lng, accuracy: acc };

      if (map && root.maplibregl) {
        var lngLat = [lng, lat];
        if (!userMarker) {
          userMarker = new root.maplibregl.Marker({
            element: createArrowEl(),
            anchor: "center",
            rotationAlignment: "map"
          })
            .setLngLat(lngLat)
            .setRotation(currentHeading)
            .addTo(map);
        } else {
          userMarker.setLngLat(lngLat);
          userMarker.setRotation(currentHeading);
        }
        syncAccuracyCircle();
        if (driveMode) {
          map.easeTo({
            center: lngLat,
            zoom: Math.max(map.getZoom(), 17),
            pitch: 48,
            bearing: currentHeading,
            duration: 450
          });
        }
      }

      if (navigationActive && routes.length > 0) {
        updateNavigationProgress();
      }
    }

    function getCapacitorGeolocation() {
      var cap = root && root.Capacitor;
      return cap && cap.Plugins && cap.Plugins.Geolocation ? cap.Plugins.Geolocation : null;
    }

    function friendlyGeoError(err) {
      var msg = String((err && err.message) || "").toLowerCase();
      var code = err && err.code;
      if (code === 1 || msg.indexOf("denied") !== -1 || msg.indexOf("permission") !== -1) {
        return "Autorisation GPS refusée. Activez la localisation dans les paramètres du téléphone.";
      }
      if (code === 2 || msg.indexOf("disabled") !== -1 || msg.indexOf("unavailable") !== -1) {
        return "GPS désactivé ou indisponible. Activez la localisation pour vous situer.";
      }
      if (code === 3 || msg.indexOf("timeout") !== -1) {
        return "Signal GPS trop faible (délai dépassé). Réessayez en extérieur.";
      }
      return "Impossible d'obtenir votre position GPS pour le moment.";
    }

    function locateUser(centerMap) {
      var capGeo = getCapacitorGeolocation();
      if (capGeo && typeof capGeo.requestPermissions === "function") {
        return capGeo.checkPermissions()
          .then(function (perm) {
            if (perm && (perm.location === "granted" || perm.coarseLocation === "granted")) return perm;
            return capGeo.requestPermissions();
          })
          .then(function (perm) {
            if (perm && perm.location !== "granted" && perm.coarseLocation !== "granted") {
              throw { code: 1, message: "denied" };
            }
            return capGeo.getCurrentPosition({ enableHighAccuracy: true, timeout: 12000, maximumAge: 5000 });
          })
          .then(function (pos) {
            if (!pos || !pos.coords) throw new Error("Position vide");
            showStatus("", false);
            updateUserPosition(pos.coords);
            if (centerMap && map) {
              map.easeTo({
                center: [pos.coords.longitude, pos.coords.latitude],
                zoom: Math.max(map.getZoom(), 16),
                duration: 450
              });
            }
            return currentPos;
          })
          .catch(function (err) {
            showStatus(friendlyGeoError(err), true);
            return null;
          });
      }

      if (root.navigator && root.navigator.geolocation) {
        return new Promise(function (resolve) {
          root.navigator.geolocation.getCurrentPosition(
            function (pos) {
              showStatus("", false);
              updateUserPosition(pos.coords);
              if (centerMap && map) {
                map.easeTo({
                  center: [pos.coords.longitude, pos.coords.latitude],
                  zoom: Math.max(map.getZoom(), 16),
                  duration: 450
                });
              }
              resolve(currentPos);
            },
            function (err) {
              showStatus(friendlyGeoError(err), true);
              resolve(null);
            },
            { enableHighAccuracy: true, timeout: 12000, maximumAge: 5000 }
          );
        });
      }

      showStatus("Géolocalisation non prise en charge sur cet appareil.", true);
      return Promise.resolve(null);
    }

    function startWatch() {
      if (watchHandle !== null) return;
      var capGeo = getCapacitorGeolocation();
      if (capGeo && typeof capGeo.watchPosition === "function") {
        watchType = "capacitor";
        capGeo.watchPosition({ enableHighAccuracy: true, timeout: 15000, maximumAge: 2000 }, function (pos, err) {
          if (err) {
            if (!currentPos) showStatus(friendlyGeoError(err), true);
            return;
          }
          if (pos && pos.coords) {
            showStatus("", false);
            updateUserPosition(pos.coords);
          }
        }).then(function (id) {
          watchHandle = id;
        }).catch(function () {
          watchHandle = null;
        });
        return;
      }
      if (root.navigator && root.navigator.geolocation) {
        watchType = "browser";
        watchHandle = root.navigator.geolocation.watchPosition(
          function (pos) {
            if (pos && pos.coords) {
              showStatus("", false);
              updateUserPosition(pos.coords);
            }
          },
          function (err) {
            if (!currentPos) showStatus(friendlyGeoError(err), true);
          },
          { enableHighAccuracy: true, timeout: 15000, maximumAge: 2000 }
        );
      }
    }

    function stopWatch() {
      if (watchHandle === null) return;
      var capGeo = getCapacitorGeolocation();
      if (watchType === "capacitor" && capGeo && typeof capGeo.clearWatch === "function") {
        capGeo.clearWatch({ id: watchHandle }).catch(function () {});
      } else if (watchType === "browser" && root.navigator && root.navigator.geolocation) {
        root.navigator.geolocation.clearWatch(watchHandle);
      }
      watchHandle = null;
      watchType = "";
    }

    function fitPrimaryRouteBounds() {
      if (!map || !root.maplibregl) return;
      var primary = routes[activeRouteIndex];
      if (!primary || !Array.isArray(primary.coords) || primary.coords.length < 2) return;
      var bounds = new root.maplibregl.LngLatBounds(primary.coords[0], primary.coords[0]);
      for (var i = 1; i < primary.coords.length; i++) {
        bounds.extend(primary.coords[i]);
      }
      map.fitBounds(bounds, {
        padding: { top: 82, right: 56, bottom: 130, left: 40 },
        maxZoom: 16,
        duration: 500
      });
    }

    function renderRoutes(fitBounds) {
      syncRouteSources();
      if (fitBounds) fitPrimaryRouteBounds();
      updateRoutePanel();
    }

    function estimateRemainingMetrics() {
      var active = routes[activeRouteIndex];
      if (!active) return { dist: 0, dur: 0 };
      if (!navigationActive || !currentPos || !active.steps || active.steps.length === 0) {
        return { dist: active.distance, dur: active.duration };
      }
      var remDist = 0;
      var remDur = 0;
      for (var i = currentStepIndex; i < active.steps.length; i++) {
        remDist += Number(active.steps[i].distance || 0);
        remDur += Number(active.steps[i].duration || 0);
      }
      if (remDist <= 0) {
        remDist = destination ? haversineMeters(currentPos.lat, currentPos.lng, destination.lat, destination.lng) : 0;
      }
      return { dist: remDist, dur: remDur };
    }

    function updateRoutePanel() {
      if (!el.routePanel) return;
      var active = routes[activeRouteIndex];
      if (!active || !destination) {
        el.routePanel.classList.add("hidden");
        return;
      }
      var metrics = estimateRemainingMetrics();
      if (el.routeDuration) el.routeDuration.textContent = formatDurationFr(metrics.dur);
      if (el.routeDistance) el.routeDistance.textContent = formatDistanceFr(metrics.dist);
      if (el.routeEta) el.routeEta.textContent = formatEtaClock(Date.now(), metrics.dur);
      if (el.routeDestLabel) el.routeDestLabel.textContent = destination.name;
      if (el.routeAltHint) {
        if (routes.length > 1) {
          el.routeAltHint.textContent = "Itinéraire " + (activeRouteIndex + 1) + "/" + routes.length + " • Touchez une route grise pour changer";
          el.routeAltHint.classList.remove("hidden");
        } else {
          el.routeAltHint.classList.add("hidden");
        }
      }
      if (el.btnStartNav) {
        el.btnStartNav.textContent = navigationActive ? "Arrêter" : "Démarrer";
        el.btnStartNav.classList.toggle("is-stop", navigationActive);
      }
      el.routePanel.classList.remove("hidden");
    }

    function updateNavBanner(text, distMeters) {
      if (!el.navBanner) return;
      if (!navigationActive) {
        el.navBanner.classList.add("hidden");
        return;
      }
      if (el.navInstruction) el.navInstruction.textContent = text;
      if (el.navStepDist) el.navStepDist.textContent = distMeters != null ? formatDistanceFr(distMeters) : "";
      el.navBanner.classList.remove("hidden");
    }

    function updateNavigationProgress() {
      var active = routes[activeRouteIndex];
      if (!active || !currentPos) return;

      // Off-route check with cooldown
      var offDist = distanceToPolylineMeters(currentPos.lat, currentPos.lng, active.coords);
      if (offDist > REROUTE_THRESHOLD_METERS && !rerouting && Date.now() - lastRerouteMs >= REROUTE_COOLDOWN_MS && destination) {
        lastRerouteMs = Date.now();
        rerouting = true;
        showStatus("Recalcul de l'itinéraire…", false);
        speakFr("Recalcul de l'itinéraire");
        fetchOsrmRoutes(currentPos, destination, { fetchFn: fetchFn })
          .then(function (res) {
            rerouting = false;
            routes = res.routes;
            activeRouteIndex = 0;
            currentStepIndex = 0;
            lastSpokenKey = "";
            showStatus("", false);
            renderRoutes(false);
            updateNavigationProgress();
          })
          .catch(function () {
            rerouting = false;
            showStatus("Hors itinéraire : connexion requise pour recalculer.", true);
          });
        return;
      }

      var steps = Array.isArray(active.steps) ? active.steps : [];
      if (steps.length === 0) {
        updateNavBanner("Suivez l'itinéraire tracé sur la carte", null);
        updateRoutePanel();
        return;
      }

      // Advance step pointer if closer to next maneuver
      while (currentStepIndex < steps.length - 1) {
        var nextMan = steps[currentStepIndex + 1].maneuver;
        if (!nextMan || !Array.isArray(nextMan.location)) break;
        var dNext = haversineMeters(currentPos.lat, currentPos.lng, nextMan.location[1], nextMan.location[0]);
        if (dNext < 30) {
          currentStepIndex += 1;
          lastSpokenKey = "";
        } else {
          break;
        }
      }

      var upcomingIdx = Math.min(currentStepIndex + 1, steps.length - 1);
      var upcoming = steps[upcomingIdx];
      var uLoc = upcoming.maneuver && upcoming.maneuver.location;
      var distToStep = uLoc ? haversineMeters(currentPos.lat, currentPos.lng, uLoc[1], uLoc[0]) : 0;

      if (upcoming.maneuver && upcoming.maneuver.type === "arrive" && distToStep <= 35) {
        updateNavBanner("Vous êtes arrivé à destination", 0);
        if (lastSpokenKey !== "arrived") {
          lastSpokenKey = "arrived";
          speakFr("Vous êtes arrivé à destination");
        }
        updateRoutePanel();
        return;
      }

      var instruction = buildStepInstructionFr(upcoming, distToStep);
      updateNavBanner(instruction, distToStep);

      if (distToStep <= 55 && lastSpokenKey !== upcomingIdx + "_50") {
        lastSpokenKey = upcomingIdx + "_50";
        speakFr(formatManeuverFr(upcoming));
      } else if (distToStep <= 260 && distToStep > 100 && lastSpokenKey !== upcomingIdx + "_250") {
        lastSpokenKey = upcomingIdx + "_250";
        speakFr(instruction);
      }

      updateRoutePanel();
    }

    function selectRoute(idx) {
      if (idx < 0 || idx >= routes.length) return;
      activeRouteIndex = idx;
      currentStepIndex = 0;
      lastSpokenKey = "";
      renderRoutes(false);
      if (navigationActive) updateNavigationProgress();
    }

    function startNavigation() {
      var active = routes[activeRouteIndex];
      if (!active || !destination) return;
      var st = getLicenseStatus();
      if (!st || !st.is_pro) {
        applyLicenseState();
        return;
      }
      navigationActive = true;
      currentStepIndex = 0;
      lastSpokenKey = "";
      driveMode = true;
      updateDriveButton();
      setKeepScreenAwake(true, wakeLockRef);
      startWatch();
      if (currentPos && map) {
        map.easeTo({
          center: [currentPos.lng, currentPos.lat],
          zoom: 17,
          pitch: 48,
          bearing: currentHeading,
          duration: 500
        });
      }
      var firstStep = active.steps && active.steps[1] ? active.steps[1] : (active.steps && active.steps[0]);
      var intro = firstStep ? buildStepInstructionFr(firstStep, firstStep.distance || 0) : "Guidage démarré";
      updateNavBanner(intro, firstStep ? firstStep.distance : null);
      speakFr("Guidage démarré. " + intro);
      updateRoutePanel();
      if (etaRefreshTimer) clearInterval(etaRefreshTimer);
      etaRefreshTimer = setInterval(function () {
        if (navigationActive) updateRoutePanel();
      }, 30000);
    }

    function stopNavigation() {
      navigationActive = false;
      driveMode = false;
      updateDriveButton();
      setKeepScreenAwake(false, wakeLockRef);
      if (map) {
        try { map.easeTo({ pitch: 0, bearing: 0, duration: 400 }); } catch (_e) {}
      }
      if (etaRefreshTimer) {
        clearInterval(etaRefreshTimer);
        etaRefreshTimer = null;
      }
      if (synth) {
        try { synth.cancel(); } catch (_e) {}
      }
      updateNavBanner("", null);
      updateRoutePanel();
      applyLicenseState();
    }

    function clearSearchResults() {
      if (!el.searchResults) return;
      el.searchResults.innerHTML = "";
      el.searchResults.classList.add("hidden");
    }

    function renderSearchResults(items) {
      if (!el.searchResults) return;
      el.searchResults.innerHTML = "";
      if (!items || items.length === 0) {
        var empty = document.createElement("div");
        empty.className = "map-search-empty";
        empty.textContent = "Aucun lieu trouvé pour cette recherche.";
        el.searchResults.appendChild(empty);
        el.searchResults.classList.remove("hidden");
        return;
      }
      items.forEach(function (item) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "map-search-item";
        var nameEl = document.createElement("div");
        nameEl.className = "map-search-name";
        nameEl.textContent = item.name;
        btn.appendChild(nameEl);
        if (item.subtitle) {
          var subEl = document.createElement("div");
          subEl.className = "map-search-sub";
          subEl.textContent = item.subtitle;
          btn.appendChild(subEl);
        }
        btn.addEventListener("click", function () {
          chooseDestination(item);
        });
        el.searchResults.appendChild(btn);
      });
      el.searchResults.classList.remove("hidden");
    }

    function chooseDestination(item) {
      if (!item) return;
      destination = { name: item.name, subtitle: item.subtitle || "", lat: item.lat, lng: item.lng };
      if (el.searchInput) el.searchInput.value = item.name;
      if (el.btnSearchClear) el.btnSearchClear.classList.remove("hidden");
      clearSearchResults();
      ensureMapInitialized();
      syncDestMarker();
      showStatus("Calcul de l'itinéraire…", false);
      var originPromise = currentPos ? Promise.resolve(currentPos) : locateUser(false);
      originPromise.then(function (orig) {
        var startPt = orig || DEFAULT_CENTER;
        if (!orig) {
          onToast("Position GPS indisponible : départ estimé depuis Libreville.");
        }
        return fetchOsrmRoutes(startPt, destination, { fetchFn: fetchFn });
      }).then(function (res) {
        routes = res.routes;
        activeRouteIndex = 0;
        currentStepIndex = 0;
        lastSpokenKey = "";
        showStatus("", false);
        renderRoutes(true);
      }).catch(function (err) {
        showStatus((err && err.message) || "Impossible de calculer l'itinéraire (vérifiez la connexion).", true);
      });
    }

    function clearDestination() {
      stopNavigation();
      destination = null;
      routes = [];
      activeRouteIndex = 0;
      syncRouteSources();
      syncDestMarker();
      if (el.searchInput) el.searchInput.value = "";
      if (el.btnSearchClear) el.btnSearchClear.classList.add("hidden");
      clearSearchResults();
      updateRoutePanel();
      showStatus("", false);
    }

    function runSearch(query) {
      var q = String(query || "").trim();
      if (q.length < 2) {
        clearSearchResults();
        return;
      }
      var mySeq = ++searchSeq;
      var bias = currentPos || DEFAULT_CENTER;
      searchDestinations(q, { lat: bias.lat, lng: bias.lng, fetchFn: fetchFn, limit: 6 })
        .then(function (items) {
          if (mySeq !== searchSeq) return;
          renderSearchResults(items);
        })
        .catch(function () {
          if (mySeq !== searchSeq) return;
          showStatus("Recherche impossible : vérifiez votre connexion internet.", true);
        });
    }

    function bindEvents() {
      if (el.searchInput) {
        el.searchInput.addEventListener("input", function () {
          var val = el.searchInput.value;
          if (el.btnSearchClear) el.btnSearchClear.classList.toggle("hidden", !val.trim());
          if (searchTimer) clearTimeout(searchTimer);
          searchTimer = setTimeout(function () { runSearch(val); }, 380);
        });
        el.searchInput.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter") {
            ev.preventDefault();
            if (searchTimer) clearTimeout(searchTimer);
            runSearch(el.searchInput.value);
          }
        });
      }
      if (el.btnSearchClear) {
        el.btnSearchClear.addEventListener("click", clearDestination);
      }
      if (el.btnLocate) {
        el.btnLocate.addEventListener("click", function () {
          locateUser(true);
        });
      }
      if (el.btnDrive) {
        el.btnDrive.addEventListener("click", function () {
          driveMode = !driveMode;
          updateDriveButton();
          setKeepScreenAwake(driveMode || navigationActive, wakeLockRef);
          if (driveMode && currentPos && map) {
            map.easeTo({
              center: [currentPos.lng, currentPos.lat],
              zoom: Math.max(map.getZoom(), 17),
              pitch: 48,
              bearing: currentHeading,
              duration: 500
            });
          } else if (driveMode) {
            locateUser(true);
          } else if (map) {
            try { map.easeTo({ pitch: 0, bearing: 0, duration: 400 }); } catch (_e) {}
          }
        });
      }
      if (el.btnVoice) {
        el.btnVoice.addEventListener("click", function () {
          voiceEnabled = !voiceEnabled;
          updateVoiceButton();
          if (!voiceEnabled && synth) {
            try { synth.cancel(); } catch (_e) {}
          }
          onToast(voiceEnabled ? "Guidage vocal activé" : "Guidage vocal coupé");
        });
      }
      if (el.btnStartNav) {
        el.btnStartNav.addEventListener("click", function () {
          if (navigationActive) stopNavigation();
          else startNavigation();
        });
      }
    }

    function onTabActivated() {
      applyLicenseState();
      var st = getLicenseStatus();
      if (!st || !st.is_pro) {
        if (!navigationActive) return;
      }
      if (ensureMapInitialized()) {
        setTimeout(resizeMap, 90);
        if (!currentPos) locateUser(true);
        startWatch();
      }
    }

    function destroy() {
      stopNavigation();
      stopWatch();
      if (searchTimer) clearTimeout(searchTimer);
      if (userMarker) {
        try { userMarker.remove(); } catch (_e) {}
        userMarker = null;
      }
      if (destMarker) {
        try { destMarker.remove(); } catch (_e) {}
        destMarker = null;
      }
      if (map) {
        try { map.remove(); } catch (_e) {}
        map = null;
      }
    }

    updateVoiceButton();
    updateDriveButton();
    bindEvents();
    applyLicenseState();

    return {
      onTabActivated: onTabActivated,
      applyLicenseState: applyLicenseState,
      isNavigationActive: function () { return navigationActive; },
      locateUser: locateUser,
      chooseDestination: chooseDestination,
      startNavigation: startNavigation,
      stopNavigation: stopNavigation,
      clearDestination: clearDestination,
      destroy: destroy
    };
  }

  var api = {
    DEFAULT_CENTER: DEFAULT_CENTER,
    OPENFREEMAP_STYLE_URL: OPENFREEMAP_STYLE_URL,
    OPENFREEMAP_ATTRIBUTION: OPENFREEMAP_ATTRIBUTION,
    REROUTE_THRESHOLD_METERS: REROUTE_THRESHOLD_METERS,
    REROUTE_COOLDOWN_MS: REROUTE_COOLDOWN_MS,
    haversineMeters: haversineMeters,
    distanceToPolylineMeters: distanceToPolylineMeters,
    formatDistanceFr: formatDistanceFr,
    formatDurationFr: formatDurationFr,
    formatEtaClock: formatEtaClock,
    formatManeuverFr: formatManeuverFr,
    buildStepInstructionFr: buildStepInstructionFr,
    searchDestinations: searchDestinations,
    fetchOsrmRoutes: fetchOsrmRoutes,
    createMapController: createMapController
  };

  if (typeof root !== "undefined") root.NetDropMap = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
