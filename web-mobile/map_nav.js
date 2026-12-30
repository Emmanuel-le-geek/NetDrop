/* NetDrop Mobile — Navigation GPS 3D « Carte » (MapLibre GL JS + OpenFreeMap, réservée à NetDrop Pro) */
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
  var OVERPASS_API = "https://overpass-api.de/api/interpreter";
  var TRAFFIC_SERVER_URL = "https://netdrop-signaling.onrender.com";
  var TRAFFIC_ROUTE_TIMEOUT_MS = 8000;
  var LIVE_ETA_REFRESH_MS = 60000;
  var SPEED_SAMPLE_INTERVAL_MS = 18000;
  var INCIDENT_VOTE_RADIUS_M = 150;
  var INCIDENT_VOTE_DURATION_MS = 8000;
  var ALT_ROUTE_MIN_SAVINGS_S = 180;
  var TRAFFIC_LEVEL_COLORS = {
    moderate: "#F59E0B",
    slow: "#F59E0B",
    dense: "#F59E0B",
    heavy: "#EF4444",
    jam: "#EF4444",
    blocked: "#EF4444",
    closed: "#B91C1C"
  };

  var REAL_SPEED_EMA_TAU_S = 45;
  var SLOW_SPEED_THRESHOLD_KMH = 15;
  var JAM_SPEED_THRESHOLD_KMH = 8;
  var SUSTAINED_SLOW_MIN_SEC = 25;
  var OFF_ROUTE_MIN_FIXES = 3;
  var OFF_ROUTE_MIN_DURATION_MS = 3500;
  var ETA_MAX_STEP_DELTA_S = 60;
  var ETA_SMOOTH_ALPHA = 0.25;
  var URBAN_FREE_FLOW_MAX_KMH = 38;
  var LOCAL_CONGESTION_ZONE_M = 1000;
  var LIVE_CONGESTION_OVERLAY_AHEAD_M = 450;
  var HIGHWAY_LOCK_DIST_METERS = 40;
  var HIGHWAY_LOCK_MAX_HEADING_DIFF_DEG = 35;

  var SRC_ROUTES_ALT = "nd-routes-alt";
  var SRC_ROUTES_TRAVERSED = "nd-routes-traversed";
  var SRC_ROUTES_PRIMARY = "nd-routes-primary";
  var SRC_ROUTE_TRAFFIC_SEGMENTS = "nd-route-traffic-segments";
  var SRC_TRAFFIC_TILES = "nd-traffic-tiles";
  var SRC_SLOW_CELLS = "nd-traffic-slow-cells";
  var SRC_GPS_ACCURACY = "nd-gps-accuracy";
  var SRC_TRAFFIC_LIGHTS = "nd-traffic-lights";
  var SRC_LIBREVILLE_PLACES = "nd-libreville-places";
  var LAYER_3D_BUILDINGS = "nd-3d-buildings";
  var LAYER_POI_LABELS = "nd-poi-labels";
  var LAYER_LIBREVILLE_PLACES = "nd-libreville-places-layer";
  var LIBREVILLE_PLACES_URL = "libreville_places.json";
  var LAYER_TRAFFIC_TILES = "nd-traffic-tiles-layer";
  var LAYER_SLOW_CELLS = "nd-traffic-slow-cells-layer";
  var LAYER_ROUTES_ALT_CASING = "nd-routes-alt-casing";
  var LAYER_ROUTES_ALT = "nd-routes-alt-layer";
  var LAYER_ROUTES_TRAVERSED = "nd-routes-traversed-layer";
  var LAYER_ROUTES_PRIMARY_GLOW = "nd-routes-primary-glow";
  var LAYER_ROUTES_PRIMARY = "nd-routes-primary-layer";
  var LAYER_ROUTES_PRIMARY_CORE = "nd-routes-primary-core";
  var LAYER_ROUTE_TRAFFIC_SEGMENTS = "nd-route-traffic-segments-layer";
  var LAYER_GPS_ACCURACY_FILL = "nd-gps-accuracy-fill";
  var LAYER_GPS_ACCURACY_LINE = "nd-gps-accuracy-line";
  var LAYER_TRAFFIC_LIGHTS = "nd-traffic-lights-layer";

  var OFF_ROUTE_DIST_METERS = 45;
  var STEP_GROW_THRESHOLD_METERS = 40;
  var REROUTE_THRESHOLD_METERS = OFF_ROUTE_DIST_METERS;
  var REROUTE_COOLDOWN_MS = 5000;
  var MAX_RELIABLE_ACCURACY_M = 50;
  var MAX_GPS_JUMP_METERS_1S = 120;
  var ARRIVAL_CROW_FLIES_RADIUS_M = 60;
  var WEAK_GPS_ACCURACY_M = 30;
  var INTERP_DURATION_MS = 850;
  var SIM_TICK_MS = 200;
  var DEFAULT_TRAFFIC_STATUS = { text: "Estimation", tone: "estimate" };

  function isAberrantGpsFix(prevFix, nextFix, dtMs) {
    if (!nextFix) return true;
    var acc = Number(nextFix.accuracy);
    if (prevFix && isFinite(acc) && acc > MAX_RELIABLE_ACCURACY_M) {
      return true;
    }
    if (prevFix && isFinite(Number(prevFix.lat)) && isFinite(Number(prevFix.lng))) {
      var jumpM = haversineMeters(Number(prevFix.lat), Number(prevFix.lng), Number(nextFix.lat), Number(nextFix.lng));
      var dt = Number(dtMs);
      if (isFinite(dt) && dt > 0 && dt < 1500 && jumpM > MAX_GPS_JUMP_METERS_1S) {
        return true;
      }
    }
    return false;
  }

  function resolveSafeTrafficStatus(nextBadge, lastTrafficStatus) {
    if (nextBadge && typeof nextBadge === "object") {
      var txt = String(nextBadge.text || "").trim();
      if (txt) {
        return { text: txt, tone: String(nextBadge.tone || "estimate").trim() || "estimate" };
      }
    } else if (typeof nextBadge === "string" && nextBadge.trim()) {
      return { text: nextBadge.trim(), tone: "estimate" };
    }
    if (lastTrafficStatus && typeof lastTrafficStatus === "object" && String(lastTrafficStatus.text || "").trim()) {
      return {
        text: String(lastTrafficStatus.text).trim(),
        tone: String(lastTrafficStatus.tone || "estimate").trim() || "estimate"
      };
    }
    return { text: DEFAULT_TRAFFIC_STATUS.text, tone: DEFAULT_TRAFFIC_STATUS.tone };
  }
  var SIM_STEP_METERS = 3.0; // ~54 km/h
  var EARTH_RADIUS_M = 6371000;

  var CAMERA_STATE_FOLLOW_3D = "follow_3d";
  var CAMERA_STATE_AUTO_OVERVIEW_2D = "auto_overview_2d";
  var CAMERA_STATE_MANUAL_OVERVIEW_2D = "manual_overview_2d";
  var CAMERA_STATE_USER_PAN = "user_pan";
  var STARTUP_OVERVIEW_DURATION_MS = 3500;
  var STRAIGHT_OVERVIEW_DURATION_MS = 5000;
  var ALT_ROUTE_OVERVIEW_DURATION_MS = 6000;
  var MANUAL_OVERVIEW_DURATION_MS = 8000;
  var AUTO_OVERVIEW_REAL_INTERVAL_MS = 60000;
  var AUTO_OVERVIEW_SIM_INTERVAL_MS = 30000;
  var OVERVIEW_CANCEL_STEP_DIST_M = 450;
  var OVERVIEW_CANCEL_REM_DIST_M = 300;
  var OVERVIEW_TRIGGER_STEP_DIST_M = 1200;
  var OVERVIEW_TRIGGER_REM_DIST_M = 1000;

  var trafficLightCache = Object.create(null);
  var librevillePlacesCache = null;

  var GABON_BBOX = { minLng: 8.5, minLat: -4.0, maxLng: 14.6, maxLat: 2.4 };
  var LIBREVILLE_RADIUS_M = 25000;
  var REVERSE_GEOCODE_MIN_INTERVAL_MS = 30000;
  var GPS_COUNTRY_STORAGE_KEY = "netdrop_gps_country_v1";
  var reverseGeocodeCache = Object.create(null);
  var lastReverseGeocodeAtMs = 0;
  var detectedCountryCache = null;

  function loadDetectedCountryCache() {
    if (detectedCountryCache) return detectedCountryCache;
    try {
      if (root && root.localStorage) {
        var raw = root.localStorage.getItem(GPS_COUNTRY_STORAGE_KEY);
        if (raw) {
          var parsed = JSON.parse(raw);
          if (parsed && typeof parsed.code === "string" && isFinite(Number(parsed.lat)) && isFinite(Number(parsed.lng))) {
            detectedCountryCache = {
              code: parsed.code.toLowerCase(),
              lat: Number(parsed.lat),
              lng: Number(parsed.lng)
            };
            return detectedCountryCache;
          }
        }
      }
    } catch (_e) {}
    return null;
  }

  function saveDetectedCountryCache(code, lat, lng) {
    var cleanCode = String(code || "").trim().toLowerCase().slice(0, 2);
    if (!cleanCode || !isFinite(Number(lat)) || !isFinite(Number(lng))) return;
    detectedCountryCache = { code: cleanCode, lat: Number(lat), lng: Number(lng) };
    try {
      if (root && root.localStorage) {
        root.localStorage.setItem(GPS_COUNTRY_STORAGE_KEY, JSON.stringify(detectedCountryCache));
      }
    } catch (_e) {}
  }

  function isWithinLibrevilleZone(lat, lng) {
    var la = Number(lat);
    var ln = Number(lng);
    if (!isFinite(la) || !isFinite(ln)) return false;
    return haversineMeters(la, ln, DEFAULT_CENTER.lat, DEFAULT_CENTER.lng) < LIBREVILLE_RADIUS_M;
  }

  function inferCountryCodeSync(lat, lng, explicitCode) {
    var exp = String(explicitCode || "").trim().toLowerCase().slice(0, 2);
    if (exp) return exp;
    var la = Number(lat);
    var ln = Number(lng);
    if (!isFinite(la) || !isFinite(ln)) return "ga";
    var cached = loadDetectedCountryCache();
    if (cached && haversineMeters(la, ln, cached.lat, cached.lng) < 40000) {
      return cached.code;
    }
    if (isPointInGabon(la, ln)) return "ga";
    return "";
  }

  function reverseGridKey(lat, lng) {
    return (Math.round(Number(lat) * 200) / 200).toFixed(3) + "," + (Math.round(Number(lng) * 200) / 200).toFixed(3);
  }

  function formatReversePlaceLabel(neighborhood, city) {
    var n = String(neighborhood || "").trim();
    var c = String(city || "").trim();
    if (n && c && stripAccentsLower(n) !== stripAccentsLower(c)) return n + " • " + c;
    return n || c || "";
  }

  function reverseGeocodeLocation(lat, lng, opts) {
    var la = Number(lat);
    var ln = Number(lng);
    if (!isFinite(la) || !isFinite(ln)) return Promise.resolve(null);
    var options = opts || {};
    var gridKey = reverseGridKey(la, ln);
    if (reverseGeocodeCache[gridKey]) {
      return Promise.resolve(reverseGeocodeCache[gridKey]);
    }
    var fetchFn = options.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    if (!fetchFn) return Promise.resolve(null);
    var nowFnOpt = options.nowFn || function () { return Date.now(); };
    var nowMs = Number(nowFnOpt());
    if (!options.bypassThrottle && lastReverseGeocodeAtMs > 0 && (nowMs - lastReverseGeocodeAtMs) < REVERSE_GEOCODE_MIN_INTERVAL_MS) {
      return Promise.resolve(null);
    }
    lastReverseGeocodeAtMs = nowMs;

    var nomUrl =
      NOMINATIM_API.replace(/\/search$/, "/reverse") +
      "?format=jsonv2&lat=" + la.toFixed(5) +
      "&lon=" + ln.toFixed(5) +
      "&zoom=14&accept-language=fr&addressdetails=1";

    return fetchFn(nomUrl, { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp || !resp.ok) throw new Error("Nominatim reverse indisponible");
        return resp.json();
      })
      .then(function (data) {
        var addr = (data && data.address) || {};
        var neighborhood = String(addr.suburb || addr.quarter || addr.neighbourhood || addr.city_district || addr.borough || "").trim();
        var city = String(addr.city || addr.town || addr.village || addr.municipality || addr.county || "").trim();
        var cc = String(addr.country_code || "").trim().toLowerCase().slice(0, 2);
        var info = {
          countryCode: cc,
          neighborhood: neighborhood,
          city: city,
          label: formatReversePlaceLabel(neighborhood, city)
        };
        if (info.countryCode) saveDetectedCountryCache(info.countryCode, la, ln);
        reverseGeocodeCache[gridKey] = info;
        return info;
      })
      .catch(function () {
        var photonRev = PHOTON_API.replace(/\/api\/?$/, "/reverse") + "?lat=" + la.toFixed(5) + "&lon=" + ln.toFixed(5) + "&lang=fr";
        return fetchFn(photonRev, { headers: { Accept: "application/json" } })
          .then(function (r2) {
            if (!r2 || !r2.ok) return null;
            return r2.json();
          })
          .then(function (d2) {
            var f = d2 && Array.isArray(d2.features) && d2.features[0];
            if (!f || !f.properties) return null;
            var p = f.properties;
            var neighborhood = String(p.district || p.suburb || p.locality || "").trim();
            var city = String(p.city || p.town || p.village || p.state || "").trim();
            var cc = String(p.countrycode || "").trim().toLowerCase().slice(0, 2);
            var info = {
              countryCode: cc,
              neighborhood: neighborhood,
              city: city,
              label: formatReversePlaceLabel(neighborhood, city)
            };
            if (info.countryCode) saveDetectedCountryCache(info.countryCode, la, ln);
            reverseGeocodeCache[gridKey] = info;
            return info;
          })
          .catch(function () {
            return null;
          });
      });
  }
  var DEFAULT_LIBREVILLE_PLACES = {
    type: "FeatureCollection",
    features: [
      { type: "Feature", properties: { name: "Avorbam", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.39366, 0.49748] } },
      { type: "Feature", properties: { name: "Angondjé", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.41439, 0.52882] } },
      { type: "Feature", properties: { name: "Sablière", kind: "suburb", priority: 1, radius_m: 900 }, geometry: { type: "Point", coordinates: [9.38350, 0.48450] } },
      { type: "Feature", properties: { name: "Okala", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.40942, 0.48691] } },
      { type: "Feature", properties: { name: "Okala Aéroport", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.40310, 0.47065] } },
      { type: "Feature", properties: { name: "Aéroport", kind: "landmark", priority: 1 }, geometry: { type: "Point", coordinates: [9.41131, 0.46202] } },
      { type: "Feature", properties: { name: "Alibandeng", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.42752, 0.45590] } },
      { type: "Feature", properties: { name: "Charbonnages", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.44624, 0.43617] } },
      { type: "Feature", properties: { name: "Gué-Gué", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.43471, 0.43527] } },
      { type: "Feature", properties: { name: "Cité de la Démocratie", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.45593, 0.43337] } },
      { type: "Feature", properties: { name: "Batterie IV", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.42879, 0.41923] } },
      { type: "Feature", properties: { name: "Louis", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.43283, 0.41060] } },
      { type: "Feature", properties: { name: "Mont-Bouët", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.44932, 0.40174] } },
      { type: "Feature", properties: { name: "Awendjé", kind: "suburb", priority: 1 }, geometry: { type: "Point", coordinates: [9.47347, 0.38968] } }
    ]
  };
  var FOREIGN_COUNTRY_RE = /\b(france|paris|lyon|marseille|cameroun|cameroon|douala|yaounde|congo|brazzaville|kinshasa|senegal|dakar|cote d'ivoire|abidjan|maroc|casablanca|rabat|belgique|bruxelles|suisse|geneve|canada|montreal|usa|etats-unis|new york|espagne|madrid|italie|rome|allemagne|berlin|turquie|turkey|istanbul|argentine|argentina|papouasie|chine|dubai|togo|benin|nigeria|ghana|londres|london)\b/i;

  function stripAccentsLower(str) {
    var s = String(str || "").toLowerCase();
    if (typeof s.normalize === "function") {
      s = s.normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    }
    return s.replace(/\s+/g, " ").trim();
  }

  function isPointInGabon(lat, lng) {
    var la = Number(lat);
    var ln = Number(lng);
    return isFinite(la) && isFinite(ln) &&
      la >= GABON_BBOX.minLat && la <= GABON_BBOX.maxLat &&
      ln >= GABON_BBOX.minLng && ln <= GABON_BBOX.maxLng;
  }

  function isGabonResult(item) {
    if (!item) return false;
    var sub = stripAccentsLower(item.subtitle || "");
    if (sub.indexOf("gabon") !== -1) return true;
    return isPointInGabon(item.lat, item.lng);
  }

  function queryMentionsForeignCountry(q) {
    return FOREIGN_COUNTRY_RE.test(stripAccentsLower(q));
  }

  function getActiveLibrevillePlaces(placesOverride) {
    if (placesOverride && Array.isArray(placesOverride.features)) return placesOverride.features;
    if (librevillePlacesCache && Array.isArray(librevillePlacesCache.features)) return librevillePlacesCache.features;
    return DEFAULT_LIBREVILLE_PLACES.features;
  }

  function findNearestLibrevillePlace(lat, lng, placesOverride, maxDistMeters) {
    var la = Number(lat);
    var ln = Number(lng);
    if (!isFinite(la) || !isFinite(ln)) return null;
    if (!isWithinLibrevilleZone(la, ln)) return null;
    var maxD = maxDistMeters != null ? Number(maxDistMeters) : 2500;
    var feats = getActiveLibrevillePlaces(placesOverride);
    var best = null;
    for (var i = 0; i < feats.length; i++) {
      var f = feats[i];
      if (!f || !f.geometry || !Array.isArray(f.geometry.coordinates)) continue;
      var props = f.properties || {};
      var flng = Number(f.geometry.coordinates[0]);
      var flat = Number(f.geometry.coordinates[1]);
      var d = haversineMeters(la, ln, flat, flng);
      var featMaxD = (props.radius_m != null && isFinite(Number(props.radius_m)))
        ? Math.min(maxD, Number(props.radius_m))
        : maxD;
      if (d > featMaxD) continue;
      if (!best || d < best.distMeters) {
        best = { name: String(props.name || ""), kind: String(props.kind || "suburb"), distMeters: d };
      }
    }
    return best;
  }

  function searchLocalLibrevillePlaces(q, limit) {
    var qn = stripAccentsLower(q);
    if (qn.length < 2) return [];
    var feats = getActiveLibrevillePlaces(null);
    var matches = [];
    for (var i = 0; i < feats.length; i++) {
      var f = feats[i];
      if (!f || !f.geometry || !Array.isArray(f.geometry.coordinates)) continue;
      var name = String((f.properties && f.properties.name) || "").trim();
      if (!name) continue;
      var nn = stripAccentsLower(name);
      var idx = nn.indexOf(qn);
      if (idx === -1) continue;
      matches.push({
        name: name,
        subtitle: "Libreville, Gabon",
        lat: Number(f.geometry.coordinates[1]),
        lng: Number(f.geometry.coordinates[0]),
        source: "local",
        _score: idx === 0 ? 0 : 1
      });
    }
    matches.sort(function (a, b) {
      if (a._score !== b._score) return a._score - b._score;
      return a.name.localeCompare(b.name);
    });
    return matches.slice(0, limit || 6).map(function (m) {
      return { name: m.name, subtitle: m.subtitle, lat: m.lat, lng: m.lng, source: m.source };
    });
  }

  function loadLibrevillePlaces(fetchFn) {
    if (librevillePlacesCache) return Promise.resolve(librevillePlacesCache);
    if (!fetchFn) return Promise.resolve(null);
    return fetchFn(LIBREVILLE_PLACES_URL, { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp || !resp.ok) return null;
        return resp.json();
      })
      .then(function (data) {
        if (data && data.type === "FeatureCollection" && Array.isArray(data.features)) {
          librevillePlacesCache = data;
          return data;
        }
        return null;
      })
      .catch(function () {
        return null;
      });
  }

  function toRad(deg) {
    return (Number(deg) * Math.PI) / 180;
  }

  function toDeg(rad) {
    return (Number(rad) * 180) / Math.PI;
  }

  function normalizeAngle360(deg) {
    var a = Number(deg);
    if (!isFinite(a)) return 0;
    a = a % 360;
    return a < 0 ? a + 360 : a;
  }

  function bearingDegrees(lat1, lng1, lat2, lng2) {
    var p1 = toRad(lat1);
    var p2 = toRad(lat2);
    var dLng = toRad(lng2 - lng1);
    var y = Math.sin(dLng) * Math.cos(p2);
    var x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dLng);
    return normalizeAngle360(toDeg(Math.atan2(y, x)));
  }

  function lerpAngleDeg(fromDeg, toDeg, t) {
    var a = normalizeAngle360(fromDeg);
    var b = normalizeAngle360(toDeg);
    var diff = ((b - a + 540) % 360) - 180;
    return normalizeAngle360(a + diff * t);
  }

  function computeRelativeCarAngle(routeHeading, cameraBearing) {
    return ((Number(routeHeading || 0) - Number(cameraBearing || 0) + 540) % 360) - 180;
  }

  function computeSimSpeedMps(geom, distMeters, steps) {
    var straightTarget = 14.7; // ~53 km/h
    if (!geom || !isFinite(geom.totalDist) || geom.totalDist <= 0) return straightTarget;
    var curDist = Math.max(0, Number(distMeters || 0));
    var remToEnd = Math.max(0, geom.totalDist - curDist);

    // Décélération progressive 40 -> 0 km/h sur les 80 derniers mètres avant l'arrivée
    var arrivalTarget = straightTarget;
    if (remToEnd <= 0.5) {
      return 0;
    }
    if (remToEnd <= 80) {
      var frac = Math.max(0, Math.min(1, (remToEnd - 10) / 70));
      arrivalTarget = 1.2 + frac * (11.1 - 1.2); // 11.1 m/s = ~40 km/h
    }

    // Ralentissement continu à ~27 km/h à l'approche et pendant TOUT le rond-point / virage serré
    var turnTarget = straightTarget;
    var stepAlong = Array.isArray(geom.stepAlongDist) ? geom.stepAlongDist : [];
    var stepPass = Array.isArray(geom.stepPassAlong) ? geom.stepPassAlong : [];
    var stepList = Array.isArray(steps) ? steps : [];
    for (var s = 0; s < stepList.length; s++) {
      var st = stepList[s];
      var sa = stepAlong[s];
      if (!isFinite(sa)) continue;
      var man = (st && st.maneuver) || {};
      var typ = String(man.type || "").toLowerCase();
      var mod = String(man.modifier || "").toLowerCase();
      var pass = isFinite(stepPass[s]) ? stepPass[s] : (sa + 45);
      if (typ === "roundabout" || typ === "rotary" || typ === "exit roundabout" || typ === "exit rotary") {
        if (curDist >= sa - 60 && curDist <= pass + 10) {
          turnTarget = 7.5; // ~27 km/h continu sur approche + anneau + sortie
          break;
        }
      } else if (
        mod === "left" || mod === "right" ||
        mod === "sharp left" || mod === "sharp right" || mod === "uturn"
      ) {
        if (curDist >= sa - 60 && curDist <= sa + 18) {
          turnTarget = 7.5; // ~27 km/h
          break;
        }
      }
    }

    if (turnTarget === straightTarget) {
      var pNow = samplePointAtDistance(geom, curDist);
      if (pNow) {
        var lookDists = [15, 30, 40];
        for (var ld = 0; ld < lookDists.length; ld++) {
          var pAhead = samplePointAtDistance(geom, Math.min(geom.totalDist, curDist + lookDists[ld]));
          if (pAhead) {
            var delta = Math.abs(computeRelativeCarAngle(pAhead.bearing, pNow.bearing));
            if (delta >= 28) {
              turnTarget = 7.5;
              break;
            }
          }
        }
      }
    }

    return Math.min(straightTarget, turnTarget, arrivalTarget);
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

  function findVectorSourceId(style) {
    if (!style || !style.sources || typeof style.sources !== "object") return null;
    if (style.sources.openmaptiles && style.sources.openmaptiles.type === "vector") return "openmaptiles";
    if (style.sources.openfreemap && style.sources.openfreemap.type === "vector") return "openfreemap";
    var keys = Object.keys(style.sources);
    for (var i = 0; i < keys.length; i++) {
      var s = style.sources[keys[i]];
      if (s && s.type === "vector") return keys[i];
    }
    return null;
  }

  function findFirstSymbolLayerId(style) {
    if (!style || !Array.isArray(style.layers)) return undefined;
    for (var i = 0; i < style.layers.length; i++) {
      if (style.layers[i] && style.layers[i].type === "symbol") return style.layers[i].id;
    }
    return undefined;
  }

  function computeReliableHeading(currFix, prevValidFix) {
    if (!currFix) return null;
    var speed = Number(currFix.speed);
    var heading = Number(currFix.heading);
    if (isFinite(speed) && speed > 1.5 && isFinite(heading) && heading >= 0 && heading < 360) {
      return normalizeAngle360(heading);
    }
    if (prevValidFix) {
      var moved = haversineMeters(prevValidFix.lat, prevValidFix.lng, currFix.lat, currFix.lng);
      if (moved >= 8) {
        return bearingDegrees(prevValidFix.lat, prevValidFix.lng, currFix.lat, currFix.lng);
      }
    }
    return null;
  }

  function normalizePoint(pt) {
    if (!pt) return null;
    if (Array.isArray(pt) && pt.length >= 2) {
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

  function projectPointOntoSegment(pLat, pLng, aLat, aLng, bLat, bLng) {
    var cosLat = Math.max(0.1, Math.cos(toRad(pLat)));
    var kx = cosLat * 111320;
    var ky = 110540;
    var ax = (aLng - pLng) * kx;
    var ay = (aLat - pLat) * ky;
    var bx = (bLng - pLng) * kx;
    var by = (bLat - pLat) * ky;
    var dx = bx - ax;
    var dy = by - ay;
    var lenSq = dx * dx + dy * dy;
    var t = 0;
    if (lenSq > 0.0001) {
      t = -(ax * dx + ay * dy) / lenSq;
      if (t < 0) t = 0;
      else if (t > 1) t = 1;
    }
    var cx = ax + t * dx;
    var cy = ay + t * dy;
    return {
      dist: Math.sqrt(cx * cx + cy * cy),
      t: t,
      projLat: aLat + (bLat - aLat) * t,
      projLng: aLng + (bLng - aLng) * t
    };
  }

  function distanceToSegmentMeters(pLat, pLng, aLat, aLng, bLat, bLng) {
    return projectPointOntoSegment(pLat, pLng, aLat, aLng, bLat, bLng).dist;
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

  function prepareRouteGeometry(route) {
    var coords = (route && Array.isArray(route.coords)) ? route.coords : [];
    var cumDist = [0];
    var totalDist = 0;
    for (var i = 1; i < coords.length; i++) {
      var a = normalizePoint(coords[i - 1]);
      var b = normalizePoint(coords[i]);
      var seg = (a && b) ? haversineMeters(a.lat, a.lng, b.lat, b.lng) : 0;
      totalDist += seg;
      cumDist.push(totalDist);
    }

    var steps = (route && Array.isArray(route.steps)) ? route.steps : [];
    var stepAlongDist = [];
    var searchCursor = 0;
    for (var s = 0; s < steps.length; s++) {
      var loc = steps[s] && steps[s].maneuver && steps[s].maneuver.location;
      if (!Array.isArray(loc) || loc.length < 2 || coords.length < 2) {
        stepAlongDist.push(s === 0 ? 0 : Math.min(totalDist, stepAlongDist[s - 1] + Number((steps[s] && steps[s].distance) || 0)));
        continue;
      }
      var mLng = Number(loc[0]);
      var mLat = Number(loc[1]);
      var bestDist = Infinity;
      var bestAlong = searchCursor;
      for (var j = 1; j < coords.length; j++) {
        if (cumDist[j] < searchCursor - 25) continue;
        var pa = normalizePoint(coords[j - 1]);
        var pb = normalizePoint(coords[j]);
        if (!pa || !pb) continue;
        var proj = projectPointOntoSegment(mLat, mLng, pa.lat, pa.lng, pb.lat, pb.lng);
        var along = cumDist[j - 1] + proj.t * (cumDist[j] - cumDist[j - 1]);
        if (along < searchCursor - 5) continue;
        if (proj.dist < bestDist) {
          bestDist = proj.dist;
          bestAlong = along;
          if (bestDist < 3) break;
        }
      }
      if (bestDist === Infinity) {
        bestAlong = s === 0 ? 0 : Math.min(totalDist, stepAlongDist[s - 1] + Number((steps[s] && steps[s].distance) || 0));
      }
      searchCursor = Math.max(searchCursor, bestAlong);
      stepAlongDist.push(searchCursor);
    }

    var stepPassAlong = [];
    var stepExitInfo = [];
    for (var ps = 0; ps < steps.length; ps++) {
      var pMan = (steps[ps] && steps[ps].maneuver) || {};
      var pType = String(pMan.type || "").toLowerCase();
      var startAlong = stepAlongDist[ps];
      if (pType === "arrive") {
        stepPassAlong.push(totalDist);
        stepExitInfo.push(null);
      } else if (pType === "roundabout" || pType === "rotary") {
        var nextSt = steps[ps + 1];
        var nextType = nextSt && nextSt.maneuver ? String(nextSt.maneuver.type || "").toLowerCase() : "";
        if (nextType === "exit roundabout" || nextType === "exit rotary") {
          // Propager le numéro de sortie vers l'étape exit roundabout si absent
          if (pMan.exit != null && Number(pMan.exit) > 0 && nextSt.maneuver && !(Number(nextSt.maneuver.exit) > 0)) {
            nextSt.maneuver.exit = Number(pMan.exit);
          }
          var exitAlong = Math.min(totalDist, stepAlongDist[ps + 1]);
          var exitPt = samplePointAtDistance({ coords: coords, cumDist: cumDist, totalDist: totalDist }, Math.min(totalDist, exitAlong + 15));
          stepPassAlong.push(Math.min(totalDist, exitAlong + 6));
          stepExitInfo.push({ inflectionAlong: exitAlong, exitBearing: exitPt ? exitPt.bearing : 0 });
        } else {
          var stepDistNum = Number((steps[ps] && steps[ps].distance) || 0);
          var scanEnd = Math.min(totalDist, startAlong + Math.min(80, Math.max(30, stepDistNum - 5)));
          var inflectionAlong = startAlong;
          var straightRunStart = null;
          var prevSegBrg = null;
          var exitBearing = 0;
          for (var k = 1; k < coords.length; k++) {
            var segA = cumDist[k - 1];
            var segB = cumDist[k];
            if (segB < startAlong) continue;
            if (segA > scanEnd) break;
            var ca = normalizePoint(coords[k - 1]);
            var cb = normalizePoint(coords[k]);
            if (!ca || !cb) continue;
            var brg = bearingDegrees(ca.lat, ca.lng, cb.lat, cb.lng);
            if (prevSegBrg !== null) {
              var bDiff = Math.abs(((brg - prevSegBrg + 540) % 360) - 180);
              if (bDiff >= 15) {
                inflectionAlong = segA;
                exitBearing = brg;
                straightRunStart = null;
              } else if (segA >= startAlong + 15 && bDiff < 12) {
                if (straightRunStart === null) straightRunStart = segA;
                if (segB - straightRunStart >= 18) {
                  exitBearing = brg;
                  break;
                }
              }
            } else {
              exitBearing = brg;
            }
            prevSegBrg = brg;
          }
          var minRbSpan = Math.min(28, Math.max(18, stepDistNum * 0.35));
          stepPassAlong.push(Math.min(totalDist, Math.max(startAlong + minRbSpan, inflectionAlong + 10)));
          stepExitInfo.push({ inflectionAlong: inflectionAlong, exitBearing: exitBearing });
        }
      } else {
        stepPassAlong.push(Math.min(totalDist, startAlong + 8));
        stepExitInfo.push(null);
      }
    }

    return {
      coords: coords,
      cumDist: cumDist,
      totalDist: totalDist,
      stepAlongDist: stepAlongDist,
      stepPassAlong: stepPassAlong,
      stepExitInfo: stepExitInfo
    };
  }

  function samplePointAtDistance(geom, distMeters) {
    if (!geom || !Array.isArray(geom.coords) || geom.coords.length === 0) return null;
    var coords = geom.coords;
    var cumDist = geom.cumDist;
    if (coords.length === 1) {
      var only = normalizePoint(coords[0]);
      return only ? { lat: only.lat, lng: only.lng, bearing: 0 } : null;
    }
    var target = Math.max(0, Math.min(Number(geom.totalDist || 0), Number(distMeters || 0)));
    for (var i = 1; i < coords.length; i++) {
      var d0 = cumDist[i - 1];
      var d1 = cumDist[i];
      if (target <= d1 || i === coords.length - 1) {
        var a = normalizePoint(coords[i - 1]);
        var b = normalizePoint(coords[i]);
        if (!a || !b) return null;
        var span = Math.max(0.001, d1 - d0);
        var t = Math.max(0, Math.min(1, (target - d0) / span));
        return {
          lat: a.lat + (b.lat - a.lat) * t,
          lng: a.lng + (b.lng - a.lng) * t,
          bearing: bearingDegrees(a.lat, a.lng, b.lat, b.lng)
        };
      }
    }
    return null;
  }

  function scanPolylineWindow(lat, lng, geom, minAlong, maxAlong) {
    var coords = geom.coords;
    var cumDist = geom.cumDist;
    var best = null;
    for (var i = 1; i < coords.length; i++) {
      var segStart = cumDist[i - 1];
      var segEnd = cumDist[i];
      if (maxAlong != null && segStart > maxAlong) continue;
      if (minAlong != null && segEnd < minAlong) continue;
      var a = normalizePoint(coords[i - 1]);
      var b = normalizePoint(coords[i]);
      if (!a || !b) continue;
      var proj = projectPointOntoSegment(lat, lng, a.lat, a.lng, b.lat, b.lng);
      var along = segStart + proj.t * (segEnd - segStart);
      if (!best || proj.dist < best.perpDist) {
        best = {
          perpDist: proj.dist,
          alongDist: along,
          segIdx: i - 1,
          projLat: proj.projLat,
          projLng: proj.projLng,
          segBearing: bearingDegrees(a.lat, a.lng, b.lat, b.lng)
        };
      }
    }
    return best;
  }

  function projectOntoPolyline(lat, lng, geom, minAlongDist) {
    if (!geom || !Array.isArray(geom.coords) || geom.coords.length === 0) {
      return { perpDist: Infinity, alongDist: 0, segIdx: 0, projLat: lat, projLng: lng, segBearing: 0 };
    }
    if (geom.coords.length === 1) {
      var p0 = normalizePoint(geom.coords[0]);
      return {
        perpDist: p0 ? haversineMeters(lat, lng, p0.lat, p0.lng) : Infinity,
        alongDist: 0,
        segIdx: 0,
        projLat: p0 ? p0.lat : lat,
        projLng: p0 ? p0.lng : lng,
        segBearing: 0
      };
    }
    var minA = Number(minAlongDist || 0);
    if (minA > 0) {
      var windowed = scanPolylineWindow(lat, lng, geom, Math.max(0, minA - 40), minA + 450);
      if (windowed && windowed.perpDist <= 45) return windowed;
    }
    return scanPolylineWindow(lat, lng, geom, null, null) || {
      perpDist: Infinity,
      alongDist: minA,
      segIdx: 0,
      projLat: lat,
      projLng: lng,
      segBearing: 0
    };
  }

  function evaluateHighwayMapMatch(proj, vehicleHeadingDeg, speedMs, baseSnapDistM) {
    var parsedBase = Number(baseSnapDistM);
    var baseDist = isFinite(parsedBase) && parsedBase > 0 ? parsedBase : OFF_ROUTE_DIST_METERS;
    if (!proj || !isFinite(proj.perpDist)) {
      return { locked: false, highwayLocked: false, headingDiffDeg: null, lockDistM: baseDist };
    }
    var headingDiffDeg = null;
    if (
      vehicleHeadingDeg != null &&
      isFinite(Number(vehicleHeadingDeg)) &&
      Number(vehicleHeadingDeg) >= 0 &&
      isFinite(proj.segBearing)
    ) {
      headingDiffDeg = Math.abs(computeRelativeCarAngle(Number(vehicleHeadingDeg), proj.segBearing));
    }
    var headingCoherent = headingDiffDeg !== null && headingDiffDeg < HIGHWAY_LOCK_MAX_HEADING_DIFF_DEG;
    var lockDistM = headingCoherent ? Math.max(baseDist, HIGHWAY_LOCK_DIST_METERS) : baseDist;
    var locked = proj.perpDist <= lockDistM;
    var highwayLocked = headingCoherent && proj.perpDist <= HIGHWAY_LOCK_DIST_METERS;
    return {
      locked: locked,
      highwayLocked: highwayLocked,
      headingDiffDeg: headingDiffDeg,
      lockDistM: lockDistM
    };
  }

  function splitPolylineAtProgress(coords, segIdx, projLng, projLat) {
    if (!Array.isArray(coords) || coords.length < 2) {
      return { traversed: [], remaining: coords || [] };
    }
    var idx = Math.max(0, Math.min(coords.length - 2, Number(segIdx || 0)));
    var splitPt = [Number(projLng), Number(projLat)];
    var traversed = coords.slice(0, idx + 1);
    traversed.push(splitPt);
    var remaining = [splitPt].concat(coords.slice(idx + 1));
    return { traversed: traversed, remaining: remaining };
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
    if (s <= 0) return "0 min";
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

  var VALID_SHORT_ROAD_RE = /^(RN|N|D|A)\d+[A-Z]?$/i;
  var VALID_PK_RE = /^PK\d+$/i;
  var JUNK_STREET_STUBS = { ser: true, av: true, bd: true, st: true, rd: true, rte: true, rue: true, vo: true, ch: true };

  function cleanSingleStreetPart(part) {
    var s = String(part || "").replace(/\s+/g, " ").trim();
    if (!s) return "";
    if (VALID_SHORT_ROAD_RE.test(s) || VALID_PK_RE.test(s)) return s;
    var lettersOnly = s.replace(/[^A-Za-zÀ-ÖØ-öø-ÿ]/g, "");
    if (s.length <= 3 || lettersOnly.length <= 3) return "";
    if (JUNK_STREET_STUBS[s.toLowerCase().replace(/\.$/, "")]) return "";
    return s;
  }

  function cleanStreetNameFr(rawName, preferredRoadName) {
    var raw = String(rawName || "").replace(/\s+/g, " ").trim();
    if (!raw) return "";
    var rawParts = raw.split(/\s*(?:\s[-–—]\s|[;/|])\s*/);
    var cleanedParts = [];
    var seen = Object.create(null);
    for (var i = 0; i < rawParts.length; i++) {
      var part = cleanSingleStreetPart(rawParts[i]);
      if (!part) continue;
      var key = part.toLowerCase();
      if (seen[key]) continue;
      seen[key] = true;
      cleanedParts.push(part);
    }
    if (cleanedParts.length === 0) return "";
    var chosen = cleanedParts[0];
    if (cleanedParts.length > 1) {
      var pref = preferredRoadName ? cleanSingleStreetPart(preferredRoadName) : "";
      if (pref) {
        var prefLow = pref.toLowerCase();
        for (var p = 0; p < cleanedParts.length; p++) {
          if (cleanedParts[p].toLowerCase() === prefLow) {
            chosen = cleanedParts[p];
            break;
          }
        }
      } else if (chosen.length <= 4 && cleanedParts[1].length > chosen.length) {
        chosen = cleanedParts[1];
      }
    }
    if (chosen.length > 42) {
      chosen = chosen.slice(0, 40).trim() + "…";
    }
    return chosen;
  }

  function normalizeStreetCompareKey(name) {
    var s = String(name || "").toLowerCase();
    try {
      s = s.normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    } catch (_e) {}
    return s.replace(/[^a-z0-9]+/g, " ").trim();
  }

  function computeStepTurnAngleDeg(routeGeom, stepIdx) {
    if (!routeGeom || !Array.isArray(routeGeom.coords) || routeGeom.coords.length < 3 || !Array.isArray(routeGeom.stepAlongDist)) {
      return null;
    }
    var along = Number(routeGeom.stepAlongDist[stepIdx]);
    if (!isFinite(along)) return null;
    var pBefore = samplePointAtDistance(routeGeom, Math.max(0, along - 25));
    var pAfter = samplePointAtDistance(routeGeom, Math.min(routeGeom.totalDist, along + 25));
    if (!pBefore || !pAfter || !isFinite(pBefore.bearing) || !isFinite(pAfter.bearing)) return null;
    return Math.abs(computeRelativeCarAngle(pAfter.bearing, pBefore.bearing));
  }

  function isParasiticSameStreetTurn(currentStep, upcomingStep, routeGeom, upcomingIdx, lastMainRoadName) {
    if (!upcomingStep || !upcomingStep.maneuver) return false;
    var uType = String(upcomingStep.maneuver.type || "").toLowerCase();
    var uMod = String(upcomingStep.maneuver.modifier || "").toLowerCase();
    if (uMod === "uturn" || uMod === "straight" || !uMod) return false;
    if (uType !== "turn" && uType !== "new name" && uType !== "continue" && uType !== "fork" && uType !== "on ramp" && uType !== "off ramp") return false;
    var curRoad = cleanStreetNameFr(currentStep && currentStep.name, lastMainRoadName);
    var nextRoad = cleanStreetNameFr(upcomingStep.name, "");
    var kCur = curRoad ? normalizeStreetCompareKey(curRoad) : "";
    var kNext = nextRoad ? normalizeStreetCompareKey(nextRoad) : "";
    var sameStreet = Boolean(kCur && kNext && kCur === kNext);
    var turnDeg = computeStepTurnAngleDeg(routeGeom, upcomingIdx);
    var isParallelRamp = (uType === "fork" || uType === "on ramp" || uType === "off ramp") && (uMod === "slight right" || uMod === "slight left");
    if (isParallelRamp && (turnDeg === null || turnDeg <= 22) && (sameStreet || Number(upcomingStep.distance || 0) <= 80)) {
      return true;
    }
    if (!sameStreet) return false;
    if (turnDeg === null) return true;
    return turnDeg <= 30;
  }

  function formatManeuverFr(step, currentRoadContext, distMeters, fallbackExit) {
    if (!step || typeof step !== "object") return "Continuez sur l'itinéraire";
    var man = step.maneuver || {};
    var type = String(man.type || "").toLowerCase();
    var mod = String(man.modifier || "").toLowerCase();
    var street = cleanStreetNameFr(step.name, currentRoadContext);
    var onStreet = street ? " sur " + street : "";

    if (type === "arrive") {
      if (distMeters != null && isFinite(Number(distMeters)) && Number(distMeters) > 15) {
        return "Continuez vers votre destination";
      }
      return "Vous êtes arrivé à destination";
    }
    if (type === "depart") {
      return street ? "Démarrez sur " + street : "Démarrez sur l'itinéraire";
    }
    if (type === "roundabout" || type === "rotary") {
      var exit = Number(man.exit || fallbackExit || 0);
      var exitTxt = exit > 0
        ? "prenez la " + exit + (exit === 1 ? "re" : "e") + " sortie"
        : "prenez la sortie";
      return "Au rond-point, " + exitTxt + onStreet;
    }
    if (type === "exit roundabout" || type === "exit rotary") {
      var exitOut = Number(man.exit || fallbackExit || 0);
      var exitOutTxt = exitOut > 0
        ? "prenez la " + exitOut + (exitOut === 1 ? "re" : "e") + " sortie"
        : "prenez la sortie";
      return "Au rond-point, " + exitOutTxt + onStreet;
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

  function resolveBannerStepAction(currentStep, upcomingStep, distAlongToStep, lastMainRoadName, fallbackExit, routeGeom, upcomingIdx) {
    var currentRoad = cleanStreetNameFr(currentStep && currentStep.name, lastMainRoadName);
    if (isParasiticSameStreetTurn(currentStep, upcomingStep, routeGeom, upcomingIdx, lastMainRoadName)) {
      var sameRoad = cleanStreetNameFr(upcomingStep && upcomingStep.name, currentRoad || lastMainRoadName);
      return sameRoad ? "Continuez tout droit sur " + sameRoad : "Continuez tout droit";
    }
    var man = (upcomingStep && upcomingStep.maneuver) || {};
    var uType = String(man.type || "").toLowerCase();
    var uMod = String(man.modifier || "").toLowerCase();
    var isStraightCont =
      uType === "new name" ||
      uType === "continue" ||
      ((uType === "turn" || uType === "end of road") && (!uMod || uMod === "straight"));
    // Tant que la voiture roule sur la voie courante (> 120 m avant un changement de nom), afficher le nom réel sous la voiture
    if (isStraightCont && isFinite(Number(distAlongToStep)) && Number(distAlongToStep) > 120 && currentRoad) {
      return "Continuez tout droit sur " + currentRoad;
    }
    return formatManeuverFr(upcomingStep, currentRoad || lastMainRoadName, distAlongToStep, fallbackExit);
  }

  function getManeuverIconSvg(type, modifier) {
    var t = String(type || "").toLowerCase();
    var mod = String(modifier || "").toLowerCase();
    var open = '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">';
    var inner = "";
    if (t === "arrive") {
      inner = '<path d="M5 21V4"/><path d="M5 4h11l-2 4 2 4H5"/>';
    } else if (t === "roundabout" || t === "rotary" || t === "exit roundabout" || t === "exit rotary") {
      inner = '<circle cx="11" cy="13" r="4"/><path d="M11 21v-4"/><path d="M11 9V5l4 3-4 2"/><path d="M15 11l4-4"/><polyline points="15 7 19 7 19 11"/>';
    } else if (t === "on ramp" || t === "off ramp" || t === "fork" || t === "merge") {
      if (mod.indexOf("left") !== -1) {
        inner = '<path d="M15 20V11L7 5"/><polyline points="12 5 7 5 7 10"/><path d="M15 11V4" opacity="0.45"/>';
      } else {
        inner = '<path d="M9 20V11l8-6"/><polyline points="12 5 17 5 17 10"/><path d="M9 11V4" opacity="0.45"/>';
      }
    } else if (mod === "uturn") {
      inner = '<path d="M16 20V9a4 4 0 0 0-8 0v9"/><polyline points="4 14 8 18 12 14"/>';
    } else if (mod === "sharp left") {
      inner = '<path d="M16 20v-7L7 19"/><polyline points="7 13 7 19 13 19"/>';
    } else if (mod === "sharp right") {
      inner = '<path d="M8 20v-7l9 6"/><polyline points="17 13 17 19 11 19"/>';
    } else if (mod === "left") {
      inner = '<path d="M16 20v-8a2 2 0 0 0-2-2H6"/><polyline points="10 6 6 10 10 14"/>';
    } else if (mod === "right") {
      inner = '<path d="M8 20v-8a2 2 0 0 1 2-2h8"/><polyline points="14 6 18 10 14 14"/>';
    } else if (mod === "slight left") {
      inner = '<path d="M15 20v-5.5a4 4 0 0 0-1.2-2.8L7 5"/><polyline points="12 5 7 5 7 10"/>';
    } else if (mod === "slight right") {
      inner = '<path d="M9 20v-5.5a4 4 0 0 1 1.2-2.8L17 5"/><polyline points="12 5 17 5 17 10"/>';
    } else {
      inner = '<path d="M12 20V5"/><polyline points="7 10 12 5 17 10"/>';
    }
    return open + inner + "</svg>";
  }

  function buildStepInstructionFr(step, distMeters) {
    var action = formatManeuverFr(step, "", distMeters);
    var d = Number(distMeters);
    var man = (step && step.maneuver) || {};
    if (String(man.type || "").toLowerCase() === "arrive") {
      if (!isFinite(d) || d <= 15) return "Vous êtes arrivé !";
      return "Dans " + formatDistanceFr(d) + ", vous atteindrez votre destination";
    }
    if (!isFinite(d) || d <= 20) return action;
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
      countryCode: String(p.countrycode || "").trim().toLowerCase().slice(0, 2),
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
    var addr = item.address || {};
    return {
      name: name,
      subtitle: subtitle,
      lat: lat,
      lng: lng,
      countryCode: String(addr.country_code || "").trim().toLowerCase().slice(0, 2),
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
    var photonTimeoutMs = Math.max(50, Number(opts.searchTimeoutMs || 3500));
    var nominatimTimeoutMs = Math.max(50, Number(opts.nominatimTimeoutMs || 4000));
    var hasGps = isFinite(Number(opts.lat)) && isFinite(Number(opts.lng));
    var lat = hasGps ? Number(opts.lat) : DEFAULT_CENTER.lat;
    var lng = hasGps ? Number(opts.lng) : DEFAULT_CENTER.lng;
    var inLibreville = !hasGps || isWithinLibrevilleZone(lat, lng);
    var activeCountry = inferCountryCodeSync(lat, lng, opts.countryCode);
    var mentionsForeign = queryMentionsForeignCountry(q);
    var qNorm = stripAccentsLower(q);
    var fetchLimit = Math.min(15, limit + 4);

    // Biais GPS dynamique sans jamais bloquer un pays ou une ville distante
    var photonUrl =
      PHOTON_API +
      "?q=" + encodeURIComponent(q) +
      "&lang=fr&limit=" + fetchLimit +
      "&lat=" + lat.toFixed(4) +
      "&lon=" + lng.toFixed(4);

    function scoreItem(it) {
      var n = stripAccentsLower(it.name || "");
      var cc = String(it.countryCode || "").toLowerCase();
      if (!cc && isPointInGabon(it.lat, it.lng)) cc = "ga";
      var sameCountry = Boolean(activeCountry && cc && cc === activeCountry);
      var prefixMatch = n.indexOf(qNorm) === 0;
      var distKm = haversineMeters(lat, lng, Number(it.lat), Number(it.lng)) / 1000;
      var score = 0;
      if (prefixMatch) score += 1000;
      if (!mentionsForeign && sameCountry) score += 500;
      if (!mentionsForeign) score += Math.max(0, 200 - Math.min(200, distKm));
      if (it.source === "local" && inLibreville) score += 120;
      return score;
    }

    function mergeAndRank(remoteList) {
      var list = Array.isArray(remoteList) ? remoteList.slice() : [];
      var shouldAddLocalLbv = inLibreville && !mentionsForeign;
      var remoteHasPrefix = list.some(function (it) {
        return stripAccentsLower(it.name || "").indexOf(qNorm) === 0;
      });
      if (shouldAddLocalLbv && (list.length === 0 || !remoteHasPrefix)) {
        var localMatches = searchLocalLibrevillePlaces(q, limit).map(function (m) {
          return Object.assign({ countryCode: "ga" }, m);
        });
        var seen = Object.create(null);
        list.forEach(function (it) { seen[stripAccentsLower(it.name)] = true; });
        localMatches.forEach(function (loc) {
          if (!seen[stripAccentsLower(loc.name)]) {
            list.push(loc);
            seen[stripAccentsLower(loc.name)] = true;
          }
        });
      }
      list.sort(function (a, b) { return scoreItem(b) - scoreItem(a); });
      return list.slice(0, limit);
    }

    function tryNominatim() {
      var viewbox = [(lng - 1.5).toFixed(3), (lat + 1.5).toFixed(3), (lng + 1.5).toFixed(3), (lat - 1.5).toFixed(3)].join(",");
      var nomUrl =
        NOMINATIM_API +
        "?format=jsonv2&q=" + encodeURIComponent(q) +
        "&accept-language=fr&addressdetails=1&limit=" + fetchLimit +
        "&bounded=0&viewbox=" + encodeURIComponent(viewbox);
      return fetchWithTimeout(fetchFn, nomUrl, { headers: { Accept: "application/json" } }, nominatimTimeoutMs)
        .then(function (resp) {
          if (!resp || !resp.ok) throw new Error("Recherche indisponible");
          return resp.json();
        })
        .then(function (arr) {
          if (!Array.isArray(arr)) return [];
          return arr.map(normalizeNominatimItem).filter(Boolean);
        });
    }

    function fallbackNominatimOrLocal() {
      return tryNominatim()
        .then(function (nomList) {
          return mergeAndRank(nomList);
        })
        .catch(function () {
          return mergeAndRank([]);
        });
    }

    return fetchWithTimeout(fetchFn, photonUrl, { headers: { Accept: "application/json" } }, photonTimeoutMs)
      .then(function (resp) {
        if (!resp || !resp.ok) throw new Error("Photon indisponible");
        return resp.json();
      })
      .then(function (data) {
        var features = data && Array.isArray(data.features) ? data.features : [];
        var list = features.map(normalizePhotonFeature).filter(Boolean);
        var merged = mergeAndRank(list);
        if (merged.length > 0) return merged;
        return fallbackNominatimOrLocal();
      })
      .catch(function () {
        return fallbackNominatimOrLocal();
      });
  }

  function calibrateUrbanDurationS(distanceM, rawDurationS, route) {
    var rawS = Math.max(0, Number(rawDurationS || 0));
    if (route && route.provider === "tomtom" && route.trafficLive !== false) {
      return rawS;
    }
    var distM = Math.max(0, Number(distanceM || 0));
    if (distM <= 0) return rawS;
    var minUrbanS = Math.round(distM / (URBAN_FREE_FLOW_MAX_KMH / 3.6));
    return Math.max(rawS, minUrbanS);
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

    var brg = Number(opts.bearing);
    if (opts.bearing !== null && opts.bearing !== undefined && isFinite(brg) && brg >= 0 && brg < 360) {
      url += "&bearings=" + (Math.round(brg) % 360) + ",45;";
    }

    var reqOpts = { headers: { Accept: "application/json" } };
    if (opts.signal) reqOpts.signal = opts.signal;

    return fetchFn(url, reqOpts)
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
          var distM = Number(r.distance || 0);
          var rawDur = Number(r.duration || 0);
          return {
            id: idx,
            distance: distM,
            duration: calibrateUrbanDurationS(distM, rawDur, { provider: "osrm", trafficLive: false }),
            rawOsrmDuration: rawDur,
            coords: coords,
            steps: steps,
            summary: summary
          };
        }).filter(function (r) { return Array.isArray(r.coords) && r.coords.length >= 2; });
        if (routes.length === 0) {
          throw new Error("Géométrie d'itinéraire invalide.");
        }
        routes.sort(function (a, b) { return a.duration - b.duration; });
        return { routes: routes, origin: o, dest: d };
      });
  }

  function fetchTrafficLightsAlongRoute(geom, fetchFn) {
    if (!geom || !Array.isArray(geom.coords) || geom.coords.length < 2 || !fetchFn) {
      return Promise.resolve([]);
    }
    var minLat = Infinity, maxLat = -Infinity, minLng = Infinity, maxLng = -Infinity;
    for (var i = 0; i < geom.coords.length; i++) {
      var lng = geom.coords[i][0], lat = geom.coords[i][1];
      if (lat < minLat) minLat = lat;
      if (lat > maxLat) maxLat = lat;
      if (lng < minLng) minLng = lng;
      if (lng > maxLng) maxLng = lng;
    }
    var s = (minLat - 0.002).toFixed(3);
    var w = (minLng - 0.002).toFixed(3);
    var n = (maxLat + 0.002).toFixed(3);
    var e = (maxLng + 0.002).toFixed(3);
    var cacheKey = s + "," + w + "," + n + "," + e;
    if (trafficLightCache[cacheKey]) {
      return Promise.resolve(trafficLightCache[cacheKey]);
    }

    var query = '[out:json][timeout:4];node["highway"="traffic_signals"](' + s + ',' + w + ',' + n + ',' + e + ');out body;';
    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { try { ctrl.abort(); } catch (_e) {} }, 4000) : null;
    var reqOpts = {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: "data=" + encodeURIComponent(query)
    };
    if (ctrl) reqOpts.signal = ctrl.signal;

    return fetchFn(OVERPASS_API, reqOpts)
      .then(function (resp) {
        if (!resp || !resp.ok) return [];
        return resp.json();
      })
      .then(function (data) {
        var els = data && Array.isArray(data.elements) ? data.elements : [];
        var near = els.filter(function (el) {
          return el && isFinite(el.lat) && isFinite(el.lon) && distanceToPolylineMeters(el.lat, el.lon, geom.coords) <= 25;
        }).slice(0, 40).map(function (el) {
          return {
            type: "Feature",
            properties: {},
            geometry: { type: "Point", coordinates: [el.lon, el.lat] }
          };
        });
        trafficLightCache[cacheKey] = near;
        return near;
      })
      .catch(function () {
        return [];
      })
      .finally(function () {
        if (timer) clearTimeout(timer);
      });
  }

  function buildTrafficHeaders(token, deviceId) {
    var hdrs = { Accept: "application/json" };
    var cleanTok = String(token || "").trim();
    var cleanDev = String(deviceId || "").trim();
    if (cleanTok) hdrs.Authorization = "Bearer " + cleanTok;
    if (cleanDev) hdrs["X-Device-Id"] = cleanDev;
    return hdrs;
  }

  function getIncidentLabelFr(type) {
    var t = String(type || "").toLowerCase();
    if (t === "accident") return "Accident";
    if (t === "jam") return "Bouchon";
    if (t === "closure" || t === "roadworks") return "Travaux / Barré";
    if (t === "police") return "Contrôle";
    if (t === "hazard") return "Danger";
    return "Alerte";
  }

  function getIncidentIconSvg(type) {
    var t = String(type || "").toLowerCase();
    var open = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round">';
    if (t === "accident") {
      return open + '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>';
    }
    if (t === "closure" || t === "roadworks") {
      return open + '<rect x="3" y="10" width="18" height="6" rx="1"/><path d="M7 10V6"/><path d="M17 10V6"/><line x1="8" y1="10" x2="6" y2="16"/><line x1="14" y1="10" x2="12" y2="16"/></svg>';
    }
    if (t === "police") {
      return open + '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><circle cx="12" cy="11" r="2.2"/></svg>';
    }
    return open + '<path d="M5 17h14v-5l-2-5H7l-2 5v5z"/><circle cx="7.5" cy="17.5" r="1.4"/><circle cx="16.5" cy="17.5" r="1.4"/></svg>';
  }

  function formatTrafficBadgeInfo(route, liveState) {
    if (!route) return null;
    if (
      liveState &&
      !liveState.isSimulation &&
      Number(liveState.sustainedSlowSec || 0) >= SUSTAINED_SLOW_MIN_SEC &&
      liveState.emaSpeedKmh != null &&
      isFinite(Number(liveState.emaSpeedKmh)) &&
      Number(liveState.emaSpeedKmh) > 0 &&
      Number(liveState.emaSpeedKmh) < SLOW_SPEED_THRESHOLD_KMH
    ) {
      var ema = Number(liveState.emaSpeedKmh);
      if (ema < JAM_SPEED_THRESHOLD_KMH || (Number(liveState.sustainedSlowSec) >= 90 && ema < 10)) {
        return { text: "Bouchon", tone: "heavy" };
      }
      return { text: "Ralenti", tone: "moderate" };
    }
    if (route.provider !== "tomtom" || route.trafficLive === false || route.trafficDelay == null || !isFinite(Number(route.trafficDelay))) {
      return { text: "Estimation", tone: "estimate" };
    }
    var delayS = Math.max(0, Number(route.trafficDelay));
    if (delayS >= 120) {
      var mins = Math.max(2, Math.round(delayS / 60));
      return {
        text: "+" + mins + " min trafic",
        tone: delayS >= 600 ? "heavy" : "moderate"
      };
    }
    return { text: "Fluide", tone: "free" };
  }

  function resolvePersistentTrafficBadge(route, liveState, lastBadge, isNavActive) {
    var fresh = formatTrafficBadgeInfo(route, liveState);
    if (fresh && fresh.text) {
      return resolveSafeTrafficStatus(fresh, lastBadge);
    }
    if (isNavActive) {
      return resolveSafeTrafficStatus(null, lastBadge);
    }
    return null;
  }

  function computeDynamicEtaAndTraffic(route, remDistM, baseRemDurS, liveState) {
    var distM = Math.max(0, Number(remDistM || 0));
    var baseDur = calibrateUrbanDurationS(distM, Math.max(0, Number(baseRemDurS || 0)), route);
    var st = liveState || {};
    var congestionLevel = "";
    var targetDur = baseDur;

    if (
      !st.isSimulation &&
      distM > 60 &&
      Number(st.sustainedSlowSec || 0) >= SUSTAINED_SLOW_MIN_SEC &&
      st.emaSpeedKmh != null &&
      isFinite(Number(st.emaSpeedKmh)) &&
      Number(st.emaSpeedKmh) > 0 &&
      Number(st.emaSpeedKmh) < SLOW_SPEED_THRESHOLD_KMH
    ) {
      var emaKmh = Number(st.emaSpeedKmh);
      var effSpeedMs = Math.max(1.8, emaKmh / 3.6);
      var congestedDist = Math.min(distM, LOCAL_CONGESTION_ZONE_M);
      var freeTailDist = Math.max(0, distM - congestedDist);
      var tailRatio = distM > 0 ? (freeTailDist / distM) : 0;
      var blendedDur = (congestedDist / effSpeedMs) + (baseDur * tailRatio);
      targetDur = Math.max(baseDur, blendedDur);
      congestionLevel = (emaKmh < JAM_SPEED_THRESHOLD_KMH || (Number(st.sustainedSlowSec) >= 90 && emaKmh < 10))
        ? "heavy"
        : "moderate";
    }

    var finalDur = targetDur;
    if (
      !st.routeChanged &&
      st.prevSmoothedDurS != null &&
      isFinite(Number(st.prevSmoothedDurS)) &&
      Number(st.prevSmoothedDurS) > 0 &&
      distM > 60
    ) {
      var prev = Number(st.prevSmoothedDurS);
      var rawDelta = targetDur - prev;
      var clampedDelta = Math.max(-ETA_MAX_STEP_DELTA_S, Math.min(ETA_MAX_STEP_DELTA_S, rawDelta));
      finalDur = Math.max(0, prev + clampedDelta * ETA_SMOOTH_ALPHA);
    }

    return {
      durationS: finalDur,
      badge: formatTrafficBadgeInfo(route, st),
      congestionLevel: congestionLevel
    };
  }

  function buildRouteTrafficOverlayFeatures(activeRt, activeRouteGeom, lastProj, communityReports, liveCongestionLevel) {
    var features = [];
    if (!activeRt || !Array.isArray(activeRt.coords) || activeRt.coords.length < 2) return features;
    var curSegIdx = (lastProj && isFinite(lastProj.segIdx)) ? Number(lastProj.segIdx) : -1;
    var curAlong = (lastProj && isFinite(lastProj.alongDist)) ? Number(lastProj.alongDist) : 0;

    // 1. Segments trafic renvoyés par TomTom
    var segs = Array.isArray(activeRt.trafficSegments) ? activeRt.trafficSegments : [];
    for (var s = 0; s < segs.length; s++) {
      var sg = segs[s];
      if (!sg || !Array.isArray(sg.coords) || sg.coords.length < 2) continue;
      var drawCoords = sg.coords;
      if (curSegIdx >= 0 && sg.end_index <= curSegIdx) continue;
      if (curSegIdx >= 0 && sg.start_index < curSegIdx) {
        var sliced = activeRt.coords.slice(curSegIdx + 1, Math.min(activeRt.coords.length, sg.end_index + 1));
        drawCoords = [[lastProj.projLng, lastProj.projLat]].concat(sliced);
      }
      if (drawCoords.length < 2) continue;
      features.push({
        type: "Feature",
        properties: {
          level: sg.level,
          color: sg.color || TRAFFIC_LEVEL_COLORS[sg.level] || "#F59E0B"
        },
        geometry: { type: "LineString", coordinates: drawCoords }
      });
    }

    // 2. Signalements communautaires (bouchon / accident / route fermée) sur l'itinéraire actif
    if (activeRouteGeom && activeRouteGeom.totalDist > 0 && Array.isArray(communityReports)) {
      for (var r = 0; r < communityReports.length; r++) {
        var rep = communityReports[r];
        if (!rep) continue;
        var rType = String(rep.type || "").toLowerCase();
        if (rType !== "jam" && rType !== "accident" && rType !== "closure") continue;
        var rLat = Number(rep.lat);
        var rLng = Number(rep.lng);
        if (!isFinite(rLat) || !isFinite(rLng)) continue;
        var rProj = projectOntoPolyline(rLat, rLng, activeRouteGeom, 0);
        if (!rProj || rProj.perpDist > 60) continue;
        if (rProj.alongDist + 125 < curAlong) continue;
        var segStart = Math.max(curAlong, rProj.alongDist - 125);
        var segEnd = Math.min(activeRouteGeom.totalDist, rProj.alongDist + 125);
        var repCoords = [];
        for (var d = segStart; d <= segEnd; d += 35) {
          var sp = samplePointAtDistance(activeRouteGeom, d);
          if (sp) repCoords.push([sp.lng, sp.lat]);
        }
        var endPt = samplePointAtDistance(activeRouteGeom, segEnd);
        if (endPt) repCoords.push([endPt.lng, endPt.lat]);
        if (repCoords.length >= 2) {
          features.push({
            type: "Feature",
            properties: {
              level: rType === "jam" ? "heavy" : "blocked",
              color: rType === "closure" ? "#B91C1C" : (rType === "accident" ? "#EF4444" : "#F59E0B")
            },
            geometry: { type: "LineString", coordinates: repCoords }
          });
        }
      }
    }

    // 3. Coloration locale en cas de bouchon/ralentissement constaté à vitesse réelle
    if ((liveCongestionLevel === "moderate" || liveCongestionLevel === "heavy") && activeRouteGeom && activeRouteGeom.totalDist > 0) {
      var lStart = curAlong;
      var lEnd = Math.min(activeRouteGeom.totalDist, curAlong + LIVE_CONGESTION_OVERLAY_AHEAD_M);
      var liveCoords = [];
      for (var ld = lStart; ld <= lEnd; ld += 40) {
        var lp = samplePointAtDistance(activeRouteGeom, ld);
        if (lp) liveCoords.push([lp.lng, lp.lat]);
      }
      var lEndPt = samplePointAtDistance(activeRouteGeom, lEnd);
      if (lEndPt) liveCoords.push([lEndPt.lng, lEndPt.lat]);
      if (liveCoords.length >= 2) {
        features.push({
          type: "Feature",
          properties: {
            level: liveCongestionLevel,
            color: liveCongestionLevel === "heavy" ? "#EF4444" : "#F59E0B"
          },
          geometry: { type: "LineString", coordinates: liveCoords }
        });
      }
    }

    return features;
  }

  function normalizeTomTomProxyRoute(routeObj, idx) {
    if (!routeObj || typeof routeObj !== "object") return null;
    var coords = (routeObj.geometry && Array.isArray(routeObj.geometry.coordinates))
      ? routeObj.geometry.coordinates
      : (Array.isArray(routeObj.coords) ? routeObj.coords : []);
    if (!Array.isArray(coords) || coords.length < 2) return null;

    var rawSegs = Array.isArray(routeObj.traffic_segments) ? routeObj.traffic_segments : [];
    var trafficSegments = rawSegs.map(function (seg) {
      if (!seg || typeof seg !== "object") return null;
      var level = String(seg.level || "dense").toLowerCase();
      if (!TRAFFIC_LEVEL_COLORS[level]) return null;
      var sCoords = (seg.geometry && Array.isArray(seg.geometry.coordinates))
        ? seg.geometry.coordinates
        : coords.slice(Number(seg.start_index || 0), Number(seg.end_index || 0) + 1);
      if (!Array.isArray(sCoords) || sCoords.length < 2) return null;
      return {
        start_index: Number(seg.start_index || 0),
        end_index: Number(seg.end_index || 0),
        level: level,
        color: TRAFFIC_LEVEL_COLORS[level] || String(seg.color || "#F59E0B"),
        delay_s: Number(seg.delay_s || 0),
        magnitude: Number(seg.magnitude || 0),
        coords: sCoords
      };
    }).filter(Boolean);

    var rawIns = Array.isArray(routeObj.instructions) ? routeObj.instructions : [];
    var steps = rawIns.map(function (ins, sIdx) {
      if (!ins || typeof ins !== "object") return null;
      var manRaw = String(ins.maneuver || "").toUpperCase();
      var type = "turn";
      var modifier = "straight";
      var exitNum = Number(ins.roundabout_exit || ins.roundaboutExitNumber || ins.exit || 0);
      if (sIdx === 0 || manRaw.indexOf("DEPART") !== -1) type = "depart";
      else if (manRaw.indexOf("ARRIVE") !== -1) type = "arrive";
      else if (manRaw.indexOf("ROUNDABOUT_EXIT") !== -1 || manRaw.indexOf("EXIT_ROUNDABOUT") !== -1) type = "exit roundabout";
      else if (manRaw.indexOf("ROUNDABOUT") !== -1) type = "roundabout";
      else if (manRaw.indexOf("UTURN") !== -1) modifier = "uturn";
      else if (manRaw.indexOf("SLIGHT_LEFT") !== -1) modifier = "slight left";
      else if (manRaw.indexOf("SLIGHT_RIGHT") !== -1) modifier = "slight right";
      else if (manRaw.indexOf("SHARP_LEFT") !== -1) modifier = "sharp left";
      else if (manRaw.indexOf("SHARP_RIGHT") !== -1) modifier = "sharp right";
      else if (manRaw.indexOf("LEFT") !== -1) modifier = "left";
      else if (manRaw.indexOf("RIGHT") !== -1) modifier = "right";
      if (!exitNum && (type === "roundabout" || type === "exit roundabout") && ins.message) {
        var mEx = String(ins.message).match(/(\d+)\s*(?:re|ère|ere|e|ème|eme|st|nd|rd|th)?\s*(?:sortie|exit)/i);
        if (mEx) exitNum = Number(mEx[1] || 0);
      }
      var manObj = {
        type: type,
        modifier: modifier,
        location: Array.isArray(ins.point) && ins.point.length >= 2 ? ins.point : undefined
      };
      if (exitNum > 0) manObj.exit = exitNum;
      return {
        distance: Number(ins.distance_m || 0),
        duration: Number(ins.travel_time_s || 0),
        name: String(ins.street || ""),
        rawMessage: String(ins.message || ""),
        maneuver: manObj
      };
    }).filter(Boolean);

    var durS = Number(routeObj.duration_s || 0);
    var delayS = Number(routeObj.traffic_delay_s || 0);
    var freeS = routeObj.free_flow_duration_s != null ? Number(routeObj.free_flow_duration_s) : Math.max(0, durS - delayS);

    return {
      id: idx,
      distance: Number(routeObj.distance_m || 0),
      duration: durS,
      freeFlowDuration: freeS,
      trafficDelay: delayS,
      trafficLive: routeObj.traffic_live !== false,
      trafficSegments: trafficSegments,
      coords: coords,
      steps: steps,
      summary: String(routeObj.summary || ""),
      provider: "tomtom"
    };
  }

  function fetchWithTimeout(fetchFn, url, reqOpts, timeoutMs) {
    var ms = Math.max(50, Number(timeoutMs || TRAFFIC_ROUTE_TIMEOUT_MS));
    var hasAbort = typeof AbortController === "function";
    var ctrl = hasAbort ? new AbortController() : null;
    var extSignal = reqOpts && reqOpts.signal;
    var timedOut = false;
    var timer = null;
    var onExtAbort = null;
    var finalOpts = Object.assign({}, reqOpts || {});
    if (ctrl) finalOpts.signal = ctrl.signal;
    if (extSignal && ctrl) {
      if (extSignal.aborted) {
        try { ctrl.abort(); } catch (_e) {}
      } else {
        onExtAbort = function () { try { ctrl.abort(); } catch (_e) {} };
        extSignal.addEventListener("abort", onExtAbort, { once: true });
      }
    }
    var timeoutPromise = new Promise(function (_, reject) {
      timer = setTimeout(function () {
        timedOut = true;
        if (ctrl) {
          try { ctrl.abort(); } catch (_e) {}
        }
        var err = new Error("Délai dépassé");
        err.name = "TimeoutError";
        reject(err);
      }, ms);
    });
    var reqPromise = Promise.resolve().then(function () {
      return fetchFn(url, finalOpts);
    });
    return Promise.race([reqPromise, timeoutPromise]).then(
      function (resp) {
        if (timer) clearTimeout(timer);
        if (extSignal && onExtAbort) extSignal.removeEventListener("abort", onExtAbort);
        return resp;
      },
      function (err) {
        if (timer) clearTimeout(timer);
        if (extSignal && onExtAbort) extSignal.removeEventListener("abort", onExtAbort);
        if (timedOut) {
          var tErr = new Error("Délai dépassé");
          tErr.name = "TimeoutError";
          throw tErr;
        }
        throw err;
      }
    );
  }

  function fetchTrafficProxyRoutes(origin, dest, options) {
    var o = normalizePoint(origin);
    var d = normalizePoint(dest);
    if (!o || !d) return Promise.reject(new Error("Coordonnées d'itinéraire invalides."));
    var opts = options || {};
    var fetchFn = opts.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    if (!fetchFn) return Promise.reject(new Error("Réseau indisponible."));
    var baseUrl = String(opts.trafficServerUrl || TRAFFIC_SERVER_URL).replace(/\/+$/, "");
    var timeoutMs = Number(opts.trafficTimeoutMs || TRAFFIC_ROUTE_TIMEOUT_MS);
    var headers = buildTrafficHeaders(opts.authToken, opts.deviceId);
    headers["Content-Type"] = "application/json";
    var body = {
      origin: [o.lat, o.lng],
      destination: [d.lat, d.lng],
      alternatives: true
    };
    if (opts.bearing !== null && opts.bearing !== undefined && isFinite(Number(opts.bearing))) {
      body.heading = Math.round(normalizeAngle360(opts.bearing));
    }
    return fetchWithTimeout(
      fetchFn,
      baseUrl + "/api/traffic/route",
      { method: "POST", headers: headers, body: JSON.stringify(body), signal: opts.signal },
      timeoutMs
    ).then(function (resp) {
      if (resp && resp.status === 409) {
        return resp.json().catch(function () { return {}; }).then(function (errData) {
          if (errData && errData.error === "traffic_active_elsewhere") {
            return {
              available: false,
              reason: "traffic_active_elsewhere",
              message: String(errData.message || "Le trafic en direct est déjà actif sur un autre appareil lié à votre compte."),
              routes: []
            };
          }
          throw new Error("Conflit trafic");
        });
      }
      if (!resp || !resp.ok) throw new Error("Proxy trafic indisponible");
      return resp.json();
    }).then(function (data) {
      if (data && data.reason === "traffic_active_elsewhere") return data;
      if (!data || data.available === false) {
        return { available: false, reason: (data && data.reason) || "traffic_not_configured", routes: [] };
      }
      var list = Array.isArray(data.routes)
        ? data.routes.map(normalizeTomTomProxyRoute).filter(Boolean)
        : [];
      if (list.length === 0) {
        return { available: false, reason: "empty_routes", routes: [] };
      }
      list.sort(function (a, b) { return a.duration - b.duration; });
      return { available: true, reason: null, routes: list, origin: o, dest: d, cached: Boolean(data.cached) };
    });
  }

  function fetchHybridRoutes(origin, dest, options) {
    var opts = options || {};
    var fetchFn = opts.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    if (!fetchFn) return Promise.reject(new Error("Réseau indisponible."));

    return fetchTrafficProxyRoutes(origin, dest, opts).then(function (tomtomRes) {
      if (tomtomRes && tomtomRes.available && tomtomRes.routes.length > 0) {
        var needsSteps = !Array.isArray(tomtomRes.routes[0].steps) || tomtomRes.routes[0].steps.length === 0;
        if (needsSteps && opts.enrichStepsWithOsrm !== false) {
          var enrichCtrl = typeof AbortController === "function" ? new AbortController() : null;
          var enrichTimer = enrichCtrl ? setTimeout(function () { try { enrichCtrl.abort(); } catch (_e) {} }, 3500) : null;
          return fetchOsrmRoutes(origin, dest, {
            fetchFn: fetchFn,
            bearing: opts.bearing,
            signal: enrichCtrl ? enrichCtrl.signal : undefined
          }).then(function (osrmRes) {
            if (enrichTimer) clearTimeout(enrichTimer);
            var osrmPrimary = osrmRes && osrmRes.routes && osrmRes.routes[0];
            var ttPrimary = tomtomRes.routes[0];
            if (osrmPrimary && Array.isArray(osrmPrimary.steps) && osrmPrimary.steps.length > 0) {
              var ratio = Math.abs(osrmPrimary.distance - ttPrimary.distance) / Math.max(1, ttPrimary.distance);
              if (ratio <= 0.30) {
                ttPrimary.steps = osrmPrimary.steps;
                if (!ttPrimary.summary && osrmPrimary.summary) ttPrimary.summary = osrmPrimary.summary;
              }
            }
            return {
              routes: tomtomRes.routes,
              origin: tomtomRes.origin,
              dest: tomtomRes.dest,
              provider: "tomtom",
              fallbackReason: null
            };
          }).catch(function () {
            if (enrichTimer) clearTimeout(enrichTimer);
            return {
              routes: tomtomRes.routes,
              origin: tomtomRes.origin,
              dest: tomtomRes.dest,
              provider: "tomtom",
              fallbackReason: null
            };
          });
        }
        return {
          routes: tomtomRes.routes,
          origin: tomtomRes.origin,
          dest: tomtomRes.dest,
          provider: "tomtom",
          fallbackReason: null
        };
      }
      var reason = (tomtomRes && tomtomRes.reason) || "unavailable";
      var reasonMsg = (tomtomRes && tomtomRes.message) || "";
      return fetchOsrmRoutes(origin, dest, opts).then(function (osrmRes) {
        osrmRes.routes.forEach(function (r) {
          r.provider = "osrm";
          r.trafficDelay = null;
          r.freeFlowDuration = r.duration;
          r.trafficSegments = [];
        });
        return {
          routes: osrmRes.routes,
          origin: osrmRes.origin,
          dest: osrmRes.dest,
          provider: "osrm",
          fallbackReason: reason,
          fallbackMessage: reasonMsg
        };
      });
    }).catch(function (err) {
      if (opts.signal && opts.signal.aborted) throw err;
      var reason = (err && err.name === "TimeoutError") ? "timeout" : "error";
      return fetchOsrmRoutes(origin, dest, opts).then(function (osrmRes) {
        osrmRes.routes.forEach(function (r) {
          r.provider = "osrm";
          r.trafficDelay = null;
          r.freeFlowDuration = r.duration;
          r.trafficSegments = [];
        });
        return {
          routes: osrmRes.routes,
          origin: osrmRes.origin,
          dest: osrmRes.dest,
          provider: "osrm",
          fallbackReason: reason
        };
      });
    });
  }

  function evaluateFasterAlternative(routeList, activeIdx, incidentList, progressDist, activeGeom) {
    if (!Array.isArray(routeList) || routeList.length < 2) return null;
    var active = routeList[activeIdx];
    if (!active || !isFinite(Number(active.duration))) return null;
    var remRatio = 1;
    if (activeGeom && activeGeom.totalDist > 0 && isFinite(Number(progressDist)) && Number(progressDist) > 0) {
      remRatio = Math.max(0.05, (activeGeom.totalDist - Number(progressDist)) / activeGeom.totalDist);
    }
    var bestIdx = -1;
    var bestSavedS = 0;
    for (var i = 0; i < routeList.length; i++) {
      if (i === activeIdx) continue;
      var cand = routeList[i];
      if (!cand || !Array.isArray(cand.coords) || cand.coords.length < 2) continue;
      var saved = (Number(active.duration) - Number(cand.duration)) * remRatio;
      if (saved > bestSavedS) {
        bestSavedS = saved;
        bestIdx = i;
      }
    }
    if (bestIdx === -1 || bestSavedS < ALT_ROUTE_MIN_SAVINGS_S) return null;

    var hasAccidentAhead = false;
    var hasMajorIncident = false;
    var remCoords = active.coords;
    if (Array.isArray(incidentList) && incidentList.length > 0 && Array.isArray(remCoords) && remCoords.length >= 2) {
      for (var k = 0; k < incidentList.length; k++) {
        var inc = incidentList[k];
        if (!inc) continue;
        var lat = inc.lat != null ? Number(inc.lat) : (Array.isArray(inc.coordinates) ? Number(inc.coordinates[1]) : NaN);
        var lng = inc.lng != null ? Number(inc.lng) : (Array.isArray(inc.coordinates) ? Number(inc.coordinates[0]) : NaN);
        if (!isFinite(lat) || !isFinite(lng)) continue;
        var typ = String(inc.type || "").toLowerCase();
        if (typ !== "accident" && typ !== "closure" && typ !== "jam" && typ !== "roadworks") continue;
        if (distanceToPolylineMeters(lat, lng, remCoords) <= 120) {
          hasMajorIncident = true;
          if (typ === "accident" || typ === "closure") hasAccidentAhead = true;
        }
      }
    }

    var savedMinutes = Math.max(3, Math.round(bestSavedS / 60));
    var prefix = hasAccidentAhead
      ? "Accident devant"
      : (hasMajorIncident || Number(active.trafficDelay || 0) >= 120 ? "Fort trafic devant" : "Itinéraire plus rapide");
    return {
      routeIndex: bestIdx,
      savedSeconds: Math.round(bestSavedS),
      savedMinutes: savedMinutes,
      hasAccidentAhead: hasAccidentAhead,
      message: prefix + " • Route bis -" + savedMinutes + " min"
    };
  }

  var INCIDENTS_MIN_ZOOM = 10;
  var INCIDENTS_MAX_BBOX_AREA_KM2 = 8000;
  var INCIDENTS_COOLDOWN_MS = 60000;
  var INCIDENTS_ERROR_PAUSE_MS = 300000;
  var TOMTOM_INCIDENTS_FIELDS = "{incidents{type,geometry{type,coordinates},properties{id,iconCategory,magnitudeOfDelay,events{description,code},from,to,length,delay}}}";

  function estimateBboxAreaKm2(bbox) {
    if (!Array.isArray(bbox) || bbox.length !== 4) return Infinity;
    var minLon = Number(bbox[0]);
    var minLat = Number(bbox[1]);
    var maxLon = Number(bbox[2]);
    var maxLat = Number(bbox[3]);
    if (!isFinite(minLon) || !isFinite(minLat) || !isFinite(maxLon) || !isFinite(maxLat)) return Infinity;
    var heightKm = Math.abs(maxLat - minLat) * 111.32;
    var midLat = (minLat + maxLat) / 2;
    var widthKm = Math.abs(maxLon - minLon) * 111.32 * Math.max(0, Math.cos(midLat * Math.PI / 180));
    return heightKm * widthKm;
  }

  function isDegenerateZeroCoord(lat, lng) {
    return Math.abs(Number(lat)) < 1e-5 && Math.abs(Number(lng)) < 1e-5;
  }

  function sanitizeIncidentsBbox(bbox, opts) {
    var o = opts || {};
    var zoom = o.zoom != null && isFinite(Number(o.zoom)) ? Number(o.zoom) : null;
    var fallback = o.fallbackCenter;
    var allowRecenter = o.allowRecenter !== false;
    var raw = bbox;
    if (typeof raw === "string") {
      raw = raw.split(",").map(function (p) { return Number(String(p || "").trim()); });
    }
    var valid = Array.isArray(raw) && raw.length === 4 && raw.every(function (v) { return isFinite(Number(v)); });
    var minLon = valid ? Number(raw[0]) : NaN;
    var minLat = valid ? Number(raw[1]) : NaN;
    var maxLon = valid ? Number(raw[2]) : NaN;
    var maxLat = valid ? Number(raw[3]) : NaN;
    if (
      !valid ||
      !(minLon >= -180 && minLon < maxLon && maxLon <= 180) ||
      !(minLat >= -90 && minLat < maxLat && maxLat <= 90) ||
      isDegenerateZeroCoord((minLat + maxLat) / 2, (minLon + maxLon) / 2)
    ) {
      return null;
    }
    var areaKm2 = estimateBboxAreaKm2([minLon, minLat, maxLon, maxLat]);
    var tooWide = (zoom !== null && zoom < INCIDENTS_MIN_ZOOM) || areaKm2 > INCIDENTS_MAX_BBOX_AREA_KM2;
    if (tooWide) {
      if (
        allowRecenter &&
        fallback &&
        isFinite(Number(fallback.lat)) &&
        isFinite(Number(fallback.lng)) &&
        !isDegenerateZeroCoord(fallback.lat, fallback.lng)
      ) {
        var fLat = Number(fallback.lat);
        var fLng = Number(fallback.lng);
        minLon = Math.max(-180, fLng - 0.12);
        maxLon = Math.min(180, fLng + 0.12);
        minLat = Math.max(-90, fLat - 0.12);
        maxLat = Math.min(90, fLat + 0.12);
        areaKm2 = estimateBboxAreaKm2([minLon, minLat, maxLon, maxLat]);
      } else {
        return null;
      }
    }
    var clamped = [minLon, minLat, maxLon, maxLat];
    return {
      bbox: clamped,
      bboxStr: minLon.toFixed(6) + "," + minLat.toFixed(6) + "," + maxLon.toFixed(6) + "," + maxLat.toFixed(6),
      areaKm2: areaKm2
    };
  }

  function fetchTrafficIncidentsAndCommunity(bbox, options) {
    var opts = options || {};
    var fetchFn = opts.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    if (!fetchFn || !bbox) return Promise.resolve({ incidents: [], reports: [], slowCells: [], paused4xx: false });
    var baseUrl = String(opts.trafficServerUrl || TRAFFIC_SERVER_URL).replace(/\/+$/, "");
    var headers = buildTrafficHeaders(opts.authToken, opts.deviceId);
    var sanitized = sanitizeIncidentsBbox(bbox, {
      zoom: opts.zoom,
      fallbackCenter: opts.fallbackCenter,
      allowRecenter: opts.allowRecenter
    });
    var communityBboxStr = sanitized
      ? sanitized.bboxStr
      : (Array.isArray(bbox) && bbox.length === 4 && bbox.every(function (v) { return isFinite(Number(v)); })
          ? bbox.map(function (v) { return Number(v).toFixed(6); }).join(",")
          : String(bbox));
    var paused4xx = false;

    var pInc = (!sanitized || opts.incidentsPaused)
      ? Promise.resolve([])
      : fetchWithTimeout(
          fetchFn,
          baseUrl + "/api/traffic/incidents?bbox=" + encodeURIComponent(sanitized.bboxStr),
          { headers: headers },
          7000
        ).then(function (r) {
          if (!r) return [];
          if (r.status === 400 || r.status === 403 || r.status === 404) {
            paused4xx = true;
            if (typeof r.text === "function") {
              r.text().then(function (txt) {
                var safe = String(txt || "").replace(/key=[^&\s"']+/gi, "key=[REDACTED]").slice(0, 300);
                if (typeof console !== "undefined" && console.debug) {
                  console.debug("[NetDropMap] /api/traffic/incidents HTTP " + r.status + " (pause 5 min):", safe);
                }
              }).catch(function () {});
            }
            return [];
          }
          if (!r.ok) return [];
          return r.json().then(function (d) {
            if (d && d.paused) paused4xx = true;
            return (d && Array.isArray(d.incidents)) ? d.incidents : [];
          });
        }).catch(function () { return []; });

    var pCom = fetchWithTimeout(
      fetchFn,
      baseUrl + "/api/traffic/community?bbox=" + encodeURIComponent(communityBboxStr),
      { headers: headers },
      7000
    ).then(function (r) {
      if (!r || !r.ok) return { reports: [], slowCells: [] };
      return r.json().then(function (d) {
        return {
          reports: (d && Array.isArray(d.reports)) ? d.reports : [],
          slowCells: (d && Array.isArray(d.slow_cells)) ? d.slowCells || d.slow_cells : []
        };
      });
    }).catch(function () { return { reports: [], slowCells: [] }; });

    return Promise.all([pInc, pCom]).then(function (pair) {
      return {
        incidents: pair[0] || [],
        reports: (pair[1] && pair[1].reports) || [],
        slowCells: (pair[1] && pair[1].slowCells) || [],
        paused4xx: paused4xx
      };
    });
  }

  function postCommunityReport(reportData, options) {
    var opts = options || {};
    var fetchFn = opts.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    if (!fetchFn) return Promise.reject(new Error("Réseau indisponible."));
    var baseUrl = String(opts.trafficServerUrl || TRAFFIC_SERVER_URL).replace(/\/+$/, "");
    var headers = buildTrafficHeaders(opts.authToken, opts.deviceId);
    headers["Content-Type"] = "application/json";
    return fetchWithTimeout(
      fetchFn,
      baseUrl + "/api/traffic/reports",
      { method: "POST", headers: headers, body: JSON.stringify(reportData) },
      8000
    ).then(function (resp) {
      if (!resp || !resp.ok) throw new Error("Impossible d'envoyer le signalement.");
      return resp.json();
    });
  }

  function postReportVote(reportId, vote, options) {
    var opts = options || {};
    var fetchFn = opts.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    if (!fetchFn) return Promise.reject(new Error("Réseau indisponible."));
    var baseUrl = String(opts.trafficServerUrl || TRAFFIC_SERVER_URL).replace(/\/+$/, "");
    var headers = buildTrafficHeaders(opts.authToken, opts.deviceId);
    headers["Content-Type"] = "application/json";
    return fetchWithTimeout(
      fetchFn,
      baseUrl + "/api/traffic/reports/" + encodeURIComponent(String(reportId)) + "/vote",
      { method: "POST", headers: headers, body: JSON.stringify({ vote: vote }) },
      6000
    ).then(function (resp) {
      if (!resp || !resp.ok) throw new Error("Vote impossible.");
      return resp.json();
    });
  }

  function postAnonymousSpeedSample(sample, options) {
    var opts = options || {};
    var fetchFn = opts.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    if (!fetchFn || !sample) return Promise.resolve({ ok: false });
    var baseUrl = String(opts.trafficServerUrl || TRAFFIC_SERVER_URL).replace(/\/+$/, "");
    // STRICTEMENT anonyme : aucun Authorization, aucun X-Device-Id, aucun identifiant utilisateur
    var payload = {
      lat: Number(sample.lat),
      lng: Number(sample.lng),
      heading: isFinite(Number(sample.heading)) ? Math.round(normalizeAngle360(sample.heading)) : 0,
      speed_kmh: Math.max(0, Math.min(250, Math.round(Number(sample.speed_kmh) * 10) / 10))
    };
    return fetchWithTimeout(
      fetchFn,
      baseUrl + "/api/traffic/speed",
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) },
      5000
    ).then(function (resp) {
      return resp && resp.ok ? resp.json() : { ok: false };
    }).catch(function () {
      return { ok: false };
    });
  }

  function createIncidentMarkerEl(item) {
    var wrap = document.createElement("div");
    var typ = String((item && item.type) || "jam").toLowerCase();
    wrap.className = "nd-incident-marker is-" + typ;
    wrap.title = getIncidentLabelFr(typ) + (item && item.description ? " — " + item.description : (item && item.note ? " — " + item.note : ""));
    wrap.innerHTML = getIncidentIconSvg(typ);
    return wrap;
  }

  // Marqueur hybride : voiture 3/4 arrière (navigation/zoom >= 14.5) + point GPS compact (aperçu 2D)
  function createCarMarkerEl() {
    var wrap = document.createElement("div");
    wrap.className = "nd-car-marker";
    wrap.innerHTML =
      '<div class="nd-car-3d">' +
      '<svg width="52" height="60" viewBox="0 0 52 60" fill="none">' +
      '<defs>' +
      '<linearGradient id="ndCarBody" x1="26" y1="7" x2="26" y2="51" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" stop-color="#FFFFFF"/>' +
      '<stop offset="68%" stop-color="#E2E8F0"/>' +
      '<stop offset="100%" stop-color="#CBD5E1"/>' +
      '</linearGradient>' +
      '<linearGradient id="ndCarRoof" x1="26" y1="18" x2="26" y2="34" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" stop-color="#FFFFFF"/>' +
      '<stop offset="100%" stop-color="#F1F5F9"/>' +
      '</linearGradient>' +
      '<linearGradient id="ndGlass" x1="26" y1="10" x2="26" y2="45" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" stop-color="#334155"/>' +
      '<stop offset="100%" stop-color="#0F172A"/>' +
      '</linearGradient>' +
      '</defs>' +
      '<ellipse cx="26" cy="34" rx="20" ry="22" fill="rgba(34,211,238,0.22)"/>' +
      '<ellipse cx="26" cy="35" rx="14.5" ry="18.5" fill="rgba(2,6,23,0.62)"/>' +
      '<rect x="9" y="16" width="3.5" height="9" rx="1.6" fill="#0F172A"/>' +
      '<rect x="39.5" y="16" width="3.5" height="9" rx="1.6" fill="#0F172A"/>' +
      '<rect x="9" y="34" width="3.8" height="10" rx="1.8" fill="#0F172A"/>' +
      '<rect x="39.2" y="34" width="3.8" height="10" rx="1.8" fill="#0F172A"/>' +
      '<path d="M12.5 14C12.5 9.2 16.5 6.8 26 6.8C35.5 6.8 39.5 9.2 39.5 14L40.4 45.2C40.4 49 37.6 51.6 33.4 51.6H18.6C14.4 51.6 11.6 49 11.6 45.2L12.5 14Z" fill="url(#ndCarBody)" stroke="#94A3B8" stroke-width="1"/>' +
      '<rect x="8.8" y="18.5" width="4.2" height="2.6" rx="1.2" fill="#E2E8F0" stroke="#94A3B8" stroke-width="0.6"/>' +
      '<rect x="39" y="18.5" width="4.2" height="2.6" rx="1.2" fill="#E2E8F0" stroke="#94A3B8" stroke-width="0.6"/>' +
      '<path d="M15.4 14.2C15.8 11.3 19.2 10 26 10C32.8 10 36.2 11.3 36.6 14.2L34.6 19.8H17.4L15.4 14.2Z" fill="url(#ndGlass)"/>' +
      '<rect x="16.5" y="20.4" width="19" height="14.2" rx="4.5" fill="url(#ndCarRoof)" stroke="#CBD5E1" stroke-width="0.8"/>' +
      '<path d="M16.2 35.6H35.8L37.4 43.2C37.4 44.5 36.1 45.5 34.4 45.5H17.6C15.9 45.5 14.6 44.5 14.6 43.2L16.2 35.6Z" fill="url(#ndGlass)"/>' +
      '<path d="M19 36.8H26.5L24.5 41.2H17.8L19 36.8Z" fill="rgba(148,163,184,0.22)"/>' +
      '<path d="M13.4 46.2H22.2V49.4H15.2C14 49.4 13.4 48.8 13.4 47.6V46.2Z" fill="#DC2626"/>' +
      '<path d="M29.8 46.2H38.6V47.6C38.6 48.8 38 49.4 36.8 49.4H29.8V46.2Z" fill="#DC2626"/>' +
      '<rect x="14.6" y="47" width="6.2" height="1.4" rx="0.7" fill="#FCA5A5"/>' +
      '<rect x="31.2" y="47" width="6.2" height="1.4" rx="0.7" fill="#FCA5A5"/>' +
      '<rect x="22.8" y="47.2" width="6.4" height="2.4" rx="0.8" fill="#475569"/>' +
      '<rect x="14.2" y="7.8" width="6.4" height="2.2" rx="1.1" fill="#E0F2FE" opacity="0.9"/>' +
      '<rect x="31.4" y="7.8" width="6.4" height="2.2" rx="1.1" fill="#E0F2FE" opacity="0.9"/>' +
      '</svg>' +
      '</div>' +
      '<div class="nd-car-dot">' +
      '<svg width="22" height="22" viewBox="0 0 24 24" fill="none">' +
      '<circle cx="12" cy="12" r="10" fill="#0284C7" stroke="#FFFFFF" stroke-width="2.2"/>' +
      '<path d="M12 5L16.5 16.5L12 13.8L7.5 16.5L12 5Z" fill="#FFFFFF"/>' +
      '</svg>' +
      '</div>';
    return wrap;
  }

  function getTurnArrowPath(modifier, type) {
    var mod = String(modifier || "").toLowerCase();
    var t = String(type || "").toLowerCase();
    if (t === "roundabout" || t === "rotary" || t === "exit roundabout" || t === "exit rotary") {
      return '<circle cx="11" cy="13" r="3.5"/><path d="M11 20v-3.5"/><path d="M14 11l4-4"/><polyline points="14.5 7 18 7 18 10.5"/>';
    }
    if (mod === "slight left") {
      return '<path d="M15 19v-5L8 7"/><polyline points="13 7 8 7 8 12"/>';
    }
    if (mod === "slight right") {
      return '<path d="M9 19v-5l7-7"/><polyline points="11 7 16 7 16 12"/>';
    }
    if (mod === "left" || mod === "sharp left") {
      return '<path d="M15 19v-7a2 2 0 0 0-2-2H7"/><polyline points="10 6 7 9.5 10 13"/>';
    }
    if (mod === "right" || mod === "sharp right") {
      return '<path d="M9 19v-7a2 2 0 0 1 2-2h6"/><polyline points="14 6 17 9.5 14 13"/>';
    }
    if (mod === "uturn") {
      return '<path d="M16 19V9a4 4 0 0 0-8 0v8"/><polyline points="5 14 8 17 11 14"/>';
    }
    return '<path d="M12 19V6"/><polyline points="7 11 12 6 17 11"/>';
  }

  function createTurnMarkerEl() {
    var wrap = document.createElement("div");
    wrap.className = "nd-turn-marker";
    wrap.innerHTML =
      '<div class="nd-turn-badge">' +
      '<svg class="nd-turn-svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#FFFFFF" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">' +
      getTurnArrowPath("straight", "turn") +
      '</svg></div>';
    return wrap;
  }

  function updateTurnMarkerEl(el, modifier, type) {
    if (!el) return;
    var svg = el.querySelector && el.querySelector(".nd-turn-svg");
    if (svg) svg.innerHTML = getTurnArrowPath(modifier, type);
  }

  function createDestEl() {
    var wrap = document.createElement("div");
    wrap.className = "nd-dest-marker";
    wrap.innerHTML =
      '<svg width="32" height="40" viewBox="0 0 32 40" fill="none">' +
      '<circle cx="16" cy="36" r="3.5" fill="#FFFFFF" stroke="#0F172A" stroke-width="2"/>' +
      '<path d="M16 2C9.37 2 4 7.37 4 14C4 22.8 16 33.5 16 33.5C16 33.5 28 22.8 28 14C28 7.37 22.63 2 16 2Z" fill="#EF4444" stroke="#FFFFFF" stroke-width="2.2"/>' +
      '<circle cx="16" cy="14" r="5" fill="#FFFFFF"/>' +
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
    var onRequirePro = typeof cfg.onRequirePro === "function" ? cfg.onRequirePro : function () {};
    var getAuthToken = typeof cfg.getAuthToken === "function" ? cfg.getAuthToken : function () { return ""; };
    var getDeviceId = typeof cfg.getDeviceId === "function" ? cfg.getDeviceId : function () { return ""; };
    var isAnonymousSpeedEnabled = typeof cfg.isAnonymousSpeedEnabled === "function"
      ? cfg.isAnonymousSpeedEnabled
      : function () { return true; };
    var isAutoOverviewEnabled = typeof cfg.isAutoOverviewEnabled === "function"
      ? cfg.isAutoOverviewEnabled
      : function () { return true; };
    var startupOverviewDurationMs = cfg.startupOverviewDurationMs != null ? Number(cfg.startupOverviewDurationMs) : STARTUP_OVERVIEW_DURATION_MS;
    var straightOverviewDurationMs = cfg.straightOverviewDurationMs != null ? Number(cfg.straightOverviewDurationMs) : STRAIGHT_OVERVIEW_DURATION_MS;
    var altOverviewDurationMs = cfg.altOverviewDurationMs != null ? Number(cfg.altOverviewDurationMs) : ALT_ROUTE_OVERVIEW_DURATION_MS;
    var manualOverviewDurationMs = cfg.manualOverviewDurationMs != null ? Number(cfg.manualOverviewDurationMs) : MANUAL_OVERVIEW_DURATION_MS;
    var autoOverviewRealIntervalMs = cfg.autoOverviewRealIntervalMs != null ? Number(cfg.autoOverviewRealIntervalMs) : AUTO_OVERVIEW_REAL_INTERVAL_MS;
    var autoOverviewSimIntervalMs = cfg.autoOverviewSimIntervalMs != null ? Number(cfg.autoOverviewSimIntervalMs) : AUTO_OVERVIEW_SIM_INTERVAL_MS;
    var trafficServerUrl = String(cfg.trafficServerUrl || TRAFFIC_SERVER_URL).replace(/\/+$/, "");
    var trafficTimeoutMs = Number(cfg.trafficTimeoutMs || TRAFFIC_ROUTE_TIMEOUT_MS);
    var liveRefreshMs = Number(cfg.liveRefreshMs || LIVE_ETA_REFRESH_MS);
    var speedIntervalMs = Number(cfg.speedIntervalMs || SPEED_SAMPLE_INTERVAL_MS);
    var enableBackgroundTrafficRefresh = cfg.enableBackgroundTrafficRefresh !== false;
    var fetchFn = cfg.fetchFn || (typeof fetch === "function" ? fetch.bind(root) : null);
    var nowFn = typeof cfg.nowFn === "function" ? cfg.nowFn : function () { return Date.now(); };
    var synth = cfg.speechSynthesis || (root && root.speechSynthesis) || null;

    var map = null;
    var mapReady = false;
    var usingOsmFallback = false;
    var styleLoadedOnce = false;
    var has3dBuildings = false;
    var is3DMode = true;
    var trafficLightsCount = 0;

    var userMarker = null;
    var destMarker = null;
    var turnMarker = null;
    var turnMarkerEl = null;
    var currentPos = null;
    var prevValidFix = null;
    var currentHeading = 0;
    var smoothedBearing = 0;
    var cameraBearing = 0;
    var vehicleHeading = 0;
    var lastCarRelAngle = 0;
    var carCompactMode = true;
    var actual3dActive = false;
    var lastCameraAction = null;
    var lastMainRoadName = "";
    var lastReliableHeading = null;
    var watchHandle = null;
    var watchType = "";
    var wakeLockRef = { sentinel: null };

    // Interpolation fluide RAF
    var renderedPos = null;
    var interpStartPos = null;
    var interpTargetPos = null;
    var interpStartBearing = 0;
    var interpTargetBearing = 0;
    var interpStartMs = 0;
    var interpRafId = null;

    var destination = null;
    var routes = [];
    var activeRouteIndex = 0;
    var activeRouteGeom = null;
    var progressAlongDist = 0;
    var lastProj = null;
    var traversedCoords = [];
    var remainingCoords = [];
    var navigationActive = false;
    var arrived = false;
    var driveMode = false;
    var simulationActive = false;
    var simTimer = null;
    var simDistMeters = 0;
    var simCurrentSpeedMps = 14.7;
    var preSimPos = null;
    var simStartPos = null;
    var voiceEnabled = true;
    var currentStepIndex = 0;
    var minStepDistSeen = Infinity;
    var consecutiveOffRoute = 0;
    var consecutiveStepGrow = 0;
    var offRouteSinceMs = 0;
    var activeRoundaboutExit = 0;
    var realSpeedEmaKmh = null;
    var sustainedSlowSec = 0;
    var lastSpeedSampleMs = 0;
    var smoothedRemDurSec = null;
    var etaRouteResetFlag = true;
    var liveCongestionLevel = "";
    var lastSpokenKey = "";
    var lastRerouteMs = 0;
    var rerouting = false;
    var rerouteAbortCtrl = null;
    var rerouteCount = 0;
    var searchTimer = null;
    var searchSeq = 0;
    var etaRefreshTimer = null;
    var lastRemDist = 0;
    var lastRemDur = 0;
    var lastEtaStr = "--:--";
    var lastStepDist = null;
    var lastBannerAction = "";
    var lastBannerIconSvg = "";
    var currentSpeedKmh = 0;
    var fixCount = 0;

    // État trafic temps réel & signalements communautaires
    var trafficLayerVisible = true;
    var trafficProvider = "osrm";
    var trafficDelaySec = null;
    var trafficBadgeInfo = { text: DEFAULT_TRAFFIC_STATUS.text, tone: DEFAULT_TRAFFIC_STATUS.tone };
    var lastKnownTrafficBadge = { text: DEFAULT_TRAFFIC_STATUS.text, tone: DEFAULT_TRAFFIC_STATUS.tone };
    var lastAcceptedFix = null;
    var lastAcceptedFixMs = 0;
    var tileRetryTimer = null;
    var tileRetryCount = 0;
    var tomtomIncidents = [];
    var communityReports = [];
    var slowCells = [];
    var lastIncidentsFetchMs = 0;
    var incidentsPausedUntilMs = 0;
    var incidentMarkers = [];
    var altRouteSuggestion = null;
    var dismissedAltKey = "";
    var liveTrafficTimer = null;
    var speedTimer = null;
    var moveTrafficDebounce = null;
    var votePromptReport = null;
    var voteHideTimer = null;
    var promptedReportIds = Object.create(null);
    var anonymousSpeedSentCount = 0;
    var reportSheetOpen = false;
    var bgTrafficInFlight = false;
    var currentNeighborhood = "";
    var locationPillText = "";
    var currentRoadName = "";

    // Machine à états caméra (follow_3d | auto_overview_2d | manual_overview_2d | user_pan)
    var cameraState = CAMERA_STATE_FOLLOW_3D;
    var overviewReturnTimer = null;
    var overviewReason = "";
    var lastAutoOverviewEndMs = 0;
    var lastAutoAltOverviewKey = "";
    var programmaticMoveUntilMs = 0;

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

    function updateWeakGpsBadge(acc) {
      if (!el.gpsWeakBadge) return;
      var weak = !simulationActive && isFinite(Number(acc)) && Number(acc) > WEAK_GPS_ACCURACY_M;
      el.gpsWeakBadge.classList.toggle("hidden", !weak);
    }

    function updateSpeedBadge(speedMps) {
      var mps = Number(speedMps);
      var kmh = (isFinite(mps) && mps >= 0) ? Math.round(mps * 3.6) : 0;
      currentSpeedKmh = kmh;
      if (el.speedVal) el.speedVal.textContent = String(kmh);
      if (el.speedBadge) el.speedBadge.classList.toggle("hidden", !navigationActive);
    }

    function syncFullscreenNavUi() {
      var isFs = Boolean(navigationActive || simulationActive);
      var doc = root && root.document;
      if (doc && doc.body && doc.body.classList) {
        doc.body.classList.toggle("map-nav-fullscreen", isFs);
      }
      if (el.activeView && el.activeView.classList) {
        el.activeView.classList.toggle("is-nav-fullscreen", isFs);
      }
      if (el.routePanel && el.routePanel.classList) {
        el.routePanel.classList.toggle("is-nav-compact", isFs);
      }
      if (map) {
        setTimeout(resizeMap, 60);
      }
    }

    function syncFloatingOffsets(routeVisible) {
      var hasPanel = Boolean(routeVisible);
      var isCompact = Boolean(hasPanel && (navigationActive || simulationActive));
      var parent = el.canvas && el.canvas.parentNode;
      if (parent && typeof parent.querySelector === "function") {
        var attrib = parent.querySelector(".map-attribution");
        if (attrib && attrib.classList) {
          attrib.classList.toggle("has-route-panel", hasPanel);
          attrib.classList.toggle("is-nav-compact", isCompact);
        }
        var fab = parent.querySelector(".map-fab-stack");
        if (fab && fab.classList) {
          fab.classList.toggle("has-route-panel", hasPanel);
          fab.classList.toggle("is-nav-compact", isCompact);
        }
      }
      if (el.speedBadge && el.speedBadge.classList) {
        el.speedBadge.classList.toggle("is-nav-compact", isCompact);
      }
      if (el.btnReport && el.btnReport.classList) {
        el.btnReport.classList.toggle("has-route-panel", hasPanel);
        el.btnReport.classList.toggle("has-speed-badge", isCompact);
        el.btnReport.classList.toggle("is-nav-compact", isCompact);
        el.btnReport.classList.toggle("is-disabled-sim", simulationActive);
      }
      if (el.voteCard && el.voteCard.classList) {
        el.voteCard.classList.toggle("has-route-panel", hasPanel);
        el.voteCard.classList.toggle("is-nav-compact", isCompact);
      }
      if (el.altRouteBanner && el.altRouteBanner.classList) {
        el.altRouteBanner.classList.toggle("has-nav-banner", navigationActive);
      }
    }

    function syncTrafficButton() {
      if (!el.btnTraffic) return;
      el.btnTraffic.classList.toggle("is-active", trafficLayerVisible);
      el.btnTraffic.title = trafficLayerVisible ? "Masquer la couche trafic" : "Afficher la couche trafic";
    }

    function syncTrafficLayerVisibility() {
      syncTrafficButton();
      if (!map || !mapReady) return;
      var vis = trafficLayerVisible ? "visible" : "none";
      if (map.getLayer(LAYER_TRAFFIC_TILES)) {
        try { map.setLayoutProperty(LAYER_TRAFFIC_TILES, "visibility", vis); } catch (_e) {}
      }
      if (map.getLayer(LAYER_SLOW_CELLS)) {
        try { map.setLayoutProperty(LAYER_SLOW_CELLS, "visibility", vis); } catch (_e) {}
      }
      if (map.getLayer(LAYER_ROUTE_TRAFFIC_SEGMENTS)) {
        try { map.setLayoutProperty(LAYER_ROUTE_TRAFFIC_SEGMENTS, "visibility", vis); } catch (_e) {}
      }
    }

    function clearIncidentMarkers() {
      for (var i = 0; i < incidentMarkers.length; i++) {
        try { incidentMarkers[i].remove(); } catch (_e) {}
      }
      incidentMarkers = [];
    }

    function syncIncidentMarkers() {
      if (!map || !mapReady || !root.maplibregl) return;
      clearIncidentMarkers();
      var combined = [];
      for (var i = 0; i < communityReports.length; i++) {
        var r = communityReports[i];
        if (!r || !isFinite(Number(r.lat)) || !isFinite(Number(r.lng))) continue;
        combined.push({ id: "c-" + r.id, lat: Number(r.lat), lng: Number(r.lng), type: r.type, note: r.note, source: "community" });
      }
      for (var j = 0; j < tomtomIncidents.length; j++) {
        var inc = tomtomIncidents[j];
        if (!inc || !Array.isArray(inc.coordinates) || inc.coordinates.length < 2) continue;
        combined.push({ id: "t-" + inc.id, lng: Number(inc.coordinates[0]), lat: Number(inc.coordinates[1]), type: inc.type, description: inc.description, source: "tomtom" });
      }
      var capCount = Math.min(30, combined.length);
      for (var k = 0; k < capCount; k++) {
        var item = combined[k];
        var mEl = createIncidentMarkerEl(item);
        (function (it) {
          mEl.addEventListener("click", function () {
            var label = getIncidentLabelFr(it.type);
            var detail = it.note || it.description || (it.source === "community" ? "Signalement utilisateur" : "Info trafic");
            onToast(label + " • " + detail);
          });
        })(item);
        var mk = new root.maplibregl.Marker({ element: mEl, anchor: "center" })
          .setLngLat([item.lng, item.lat])
          .addTo(map);
        incidentMarkers.push(mk);
      }
    }

    function syncSlowCellsSource() {
      if (!map || !mapReady) return;
      var src = map.getSource(SRC_SLOW_CELLS);
      if (!src) return;
      var feats = (slowCells || []).map(function (c) {
        if (!c || !isFinite(Number(c.lat)) || !isFinite(Number(c.lng))) return null;
        return {
          type: "Feature",
          properties: { level: String(c.level || "dense"), avg_speed_kmh: Number(c.avg_speed_kmh || 0) },
          geometry: { type: "Point", coordinates: [Number(c.lng), Number(c.lat)] }
        };
      }).filter(Boolean);
      src.setData({ type: "FeatureCollection", features: feats });
    }

    function renderAltRouteBanner() {
      if (!el.altRouteBanner) return;
      if (!altRouteSuggestion) {
        el.altRouteBanner.classList.add("hidden");
        if (el.locationPill && locationPillText && (navigationActive || simulationActive)) {
          el.locationPill.classList.remove("hidden");
        }
        return;
      }
      if (el.altRouteText) el.altRouteText.textContent = altRouteSuggestion.message;
      el.altRouteBanner.classList.toggle("has-nav-banner", navigationActive);
      el.altRouteBanner.classList.remove("hidden");
      if (el.locationPill) el.locationPill.classList.add("hidden");
    }

    function readMapLibreVisiblePlace(lat, lng) {
      if (!map || !mapReady || typeof map.queryRenderedFeatures !== "function") return "";
      try {
        var feats = map.queryRenderedFeatures({ layers: ["place_suburb", "place_town", "place_city", "place_village", "place_other"].filter(function (id) { return map.getLayer && map.getLayer(id); }) }) || [];
        var best = null;
        for (var i = 0; i < feats.length; i++) {
          var f = feats[i];
          if (!f || !f.properties || !f.geometry || f.geometry.type !== "Point" || !Array.isArray(f.geometry.coordinates)) continue;
          var nm = String(f.properties["name:fr"] || f.properties.name || "").trim();
          if (!nm) continue;
          var d = haversineMeters(lat, lng, Number(f.geometry.coordinates[1]), Number(f.geometry.coordinates[0]));
          if (d <= 6000 && (!best || d < best.dist)) best = { name: nm, dist: d };
        }
        return best ? best.name : "";
      } catch (_e) {
        return "";
      }
    }

    function updateLocationPill(lat, lng, roadName) {
      var cleanRoad = cleanStreetNameFr(roadName || "", "");
      currentRoadName = cleanRoad;
      if (isWithinLibrevilleZone(lat, lng)) {
        var nearest = findNearestLibrevillePlace(lat, lng, null, 2500);
        currentNeighborhood = nearest ? nearest.name : "";
      } else {
        var gKey = reverseGridKey(lat, lng);
        var revCached = reverseGeocodeCache[gKey];
        if (revCached && revCached.label) {
          currentNeighborhood = revCached.label;
        } else {
          currentNeighborhood = readMapLibreVisiblePlace(lat, lng);
          if (!simulationActive && fetchFn) {
            reverseGeocodeLocation(lat, lng, { fetchFn: fetchFn, nowFn: nowFn }).then(function (info) {
              if (!info || !info.label) return;
              if (currentPos && isFinite(currentPos.lat) && !isWithinLibrevilleZone(currentPos.lat, currentPos.lng)) {
                currentNeighborhood = info.label;
                var pArr = [info.label];
                if (currentRoadName && stripAccentsLower(currentRoadName) !== stripAccentsLower(info.label)) {
                  pArr.push(currentRoadName);
                }
                locationPillText = pArr.join(" • ");
                if (el.locationPill && (navigationActive || simulationActive)) {
                  el.locationPill.textContent = locationPillText;
                  el.locationPill.classList.remove("hidden");
                }
              }
            }).catch(function () {});
          }
        }
      }
      var parts = [];
      if (currentNeighborhood) parts.push(currentNeighborhood);
      if (cleanRoad && stripAccentsLower(cleanRoad) !== stripAccentsLower(currentNeighborhood)) {
        parts.push(cleanRoad);
      }
      locationPillText = parts.join(" • ");
      if (!el.locationPill) return;
      var hideForAlt = Boolean(altRouteSuggestion && el.altRouteBanner && !el.altRouteBanner.classList.contains("hidden"));
      if ((!navigationActive && !simulationActive) || !locationPillText || hideForAlt) {
        el.locationPill.classList.add("hidden");
        return;
      }
      el.locationPill.textContent = locationPillText;
      el.locationPill.classList.remove("hidden");
    }

    function clearOverviewTimers() {
      if (overviewReturnTimer) {
        clearTimeout(overviewReturnTimer);
        overviewReturnTimer = null;
      }
      if (el.overviewPill) el.overviewPill.classList.add("hidden");
    }

    function syncOverviewUi() {
      var inOverview = cameraState === CAMERA_STATE_AUTO_OVERVIEW_2D || cameraState === CAMERA_STATE_MANUAL_OVERVIEW_2D;
      if (el.btnOverview) {
        el.btnOverview.classList.toggle("is-active", inOverview);
        el.btnOverview.title = inOverview ? "Revenir en vue 3D" : "Aperçu global 2D";
      }
      if (el.overviewPill) {
        if (inOverview && navigationActive) {
          el.overviewPill.textContent = cameraState === CAMERA_STATE_MANUAL_OVERVIEW_2D
            ? "Aperçu 2D • Retour 3D…"
            : "Aperçu trajet • Retour 3D…";
          el.overviewPill.classList.remove("hidden");
        } else {
          el.overviewPill.classList.add("hidden");
        }
      }
    }

    function computeOverviewCoords(scope) {
      var activeRt = routes[activeRouteIndex];
      var out = [];
      if (scope === "ahead" && activeRouteGeom && Array.isArray(activeRouteGeom.coords) && activeRouteGeom.coords.length >= 2) {
        var stepAlongList = Array.isArray(activeRouteGeom.stepAlongDist) ? activeRouteGeom.stepAlongDist : [];
        var upIdx = Math.min(currentStepIndex + 1, Math.max(0, stepAlongList.length - 1));
        var upAlong = (stepAlongList.length > 0 && isFinite(Number(stepAlongList[upIdx])))
          ? Number(stepAlongList[upIdx])
          : activeRouteGeom.totalDist;
        var targetAheadAlong = Math.min(
          activeRouteGeom.totalDist,
          Math.max(progressAlongDist + 1400, Math.min(progressAlongDist + 2800, upAlong))
        );
        var startPt = samplePointAtDistance(activeRouteGeom, progressAlongDist);
        if (startPt) out.push([startPt.lng, startPt.lat]);
        var cumD = activeRouteGeom.cumDist || [];
        for (var ci = 0; ci < activeRouteGeom.coords.length; ci++) {
          var cd = Number(cumD[ci] || 0);
          if (cd > progressAlongDist && cd < targetAheadAlong) {
            out.push(activeRouteGeom.coords[ci]);
          }
        }
        var endPt = samplePointAtDistance(activeRouteGeom, targetAheadAlong);
        if (endPt) out.push([endPt.lng, endPt.lat]);
        if (currentPos && isFinite(currentPos.lat) && isFinite(currentPos.lng)) {
          out.push([currentPos.lng, currentPos.lat]);
        }
        return out;
      }
      if (scope === "ahead" && remainingCoords.length >= 2) {
        out = remainingCoords.slice();
      } else if (scope === "alt" && altRouteSuggestion && routes[altRouteSuggestion.routeIndex]) {
        out = (remainingCoords.length >= 2 ? remainingCoords : (activeRt ? activeRt.coords : []))
          .concat(routes[altRouteSuggestion.routeIndex].coords || []);
      } else if (activeRt && Array.isArray(activeRt.coords)) {
        out = activeRt.coords.slice();
      }
      if (currentPos && isFinite(currentPos.lat) && isFinite(currentPos.lng)) {
        out.push([currentPos.lng, currentPos.lat]);
      }
      if (destination && isFinite(destination.lat) && isFinite(destination.lng)) {
        out.push([destination.lng, destination.lat]);
      }
      return out;
    }

    function returnToFollow3D(reason) {
      clearOverviewTimers();
      if (!navigationActive) {
        cameraState = CAMERA_STATE_FOLLOW_3D;
        overviewReason = "";
        syncOverviewUi();
        return;
      }
      cameraState = CAMERA_STATE_FOLLOW_3D;
      driveMode = true;
      is3DMode = true;
      overviewReason = "";
      lastAutoOverviewEndMs = nowFn();
      lastCameraAction = {
        mode: CAMERA_STATE_FOLLOW_3D,
        pitch: 60,
        bearing: cameraBearing,
        duration: 900,
        reason: reason || "timer",
        includesVehicle: Boolean(currentPos)
      };
      sync3dUi(true);
      syncCarMarkerVisual();
      syncOverviewUi();
      if (map && currentPos) {
        programmaticMoveUntilMs = nowFn() + 1050;
        try {
          map.easeTo({
            center: [currentPos.lng, currentPos.lat],
            zoom: 17,
            pitch: 60,
            bearing: cameraBearing,
            padding: getDriveCameraPadding(),
            duration: 900
          });
        } catch (_e) {}
      }
    }

    function enterOverview2D(targetState, options) {
      var opts2d = options || {};
      var durMs = Math.max(0, Number(opts2d.durationMs != null ? opts2d.durationMs : MANUAL_OVERVIEW_DURATION_MS));
      var scope = String(opts2d.scope || "full");
      var reason = String(opts2d.reason || "manual");
      clearOverviewTimers();
      cameraState = targetState;
      overviewReason = reason;
      driveMode = false;
      actual3dActive = false;
      carCompactMode = true;
      var pad = { top: 108, right: 76, bottom: 132, left: 48 };
      lastCameraAction = {
        mode: targetState,
        pitch: 0,
        bearing: 0,
        duration: 600,
        padding: pad,
        scope: scope,
        reason: reason,
        includesVehicle: Boolean(currentPos)
      };
      sync3dUi(false);
      syncCarMarkerVisual();
      syncOverviewUi();
      if (map && root.maplibregl) {
        var pts = computeOverviewCoords(scope);
        if (pts.length >= 2) {
          var bounds = new root.maplibregl.LngLatBounds(pts[0], pts[0]);
          for (var i = 1; i < pts.length; i++) {
            if (Array.isArray(pts[i]) && pts[i].length >= 2) bounds.extend(pts[i]);
          }
          programmaticMoveUntilMs = nowFn() + 750;
          try {
            if (typeof map.cameraForBounds === "function") {
              var cam = map.cameraForBounds(bounds, { padding: pad, maxZoom: 15.2 });
              if (cam) {
                map.easeTo({
                  center: cam.center,
                  zoom: cam.zoom,
                  pitch: 0,
                  bearing: 0,
                  duration: 600
                });
              } else {
                map.fitBounds(bounds, { padding: pad, maxZoom: 15.2, pitch: 0, bearing: 0, duration: 600 });
              }
            } else {
              map.fitBounds(bounds, { padding: pad, maxZoom: 15.2, pitch: 0, bearing: 0, duration: 600 });
            }
          } catch (_e) {}
        }
      }
      if (durMs > 0) {
        overviewReturnTimer = setTimeout(function () {
          overviewReturnTimer = null;
          returnToFollow3D("timer");
        }, durMs);
      }
    }

    function enterUserPan() {
      if (!navigationActive && routes.length > 0) return;
      clearOverviewTimers();
      cameraState = CAMERA_STATE_USER_PAN;
      driveMode = false;
      overviewReason = "user_pan";
      syncOverviewUi();
    }

    function toggleManualOverview() {
      if (!navigationActive) {
        fitPrimaryRouteBounds();
        return;
      }
      if (cameraState === CAMERA_STATE_MANUAL_OVERVIEW_2D) {
        returnToFollow3D("manual_toggle");
      } else {
        enterOverview2D(CAMERA_STATE_MANUAL_OVERVIEW_2D, {
          durationMs: manualOverviewDurationMs,
          scope: "full",
          reason: "manual"
        });
      }
    }

    function evaluateAndShowAltBanner() {
      var allIncidents = communityReports.concat(tomtomIncidents);
      var suggestion = evaluateFasterAlternative(routes, activeRouteIndex, allIncidents, progressAlongDist, activeRouteGeom);
      if (suggestion) {
        var key = suggestion.routeIndex + ":" + suggestion.savedMinutes;
        if (dismissedAltKey === key) {
          altRouteSuggestion = null;
        } else {
          altRouteSuggestion = suggestion;
          var actRt = routes[activeRouteIndex];
          var upStep = actRt && Array.isArray(actRt.steps) && actRt.steps.length > 0
            ? actRt.steps[Math.min(currentStepIndex + 1, actRt.steps.length - 1)]
            : null;
          var upType = String((upStep && upStep.maneuver && upStep.maneuver.type) || "").toLowerCase();
          var upIsRb = upType === "roundabout" || upType === "rotary";
          if (
            navigationActive &&
            !arrived &&
            isAutoOverviewEnabled() &&
            cameraState === CAMERA_STATE_FOLLOW_3D &&
            key !== lastAutoAltOverviewKey &&
            lastRemDist > OVERVIEW_TRIGGER_REM_DIST_M &&
            (lastStepDist == null || lastStepDist > OVERVIEW_TRIGGER_STEP_DIST_M) &&
            !upIsRb
          ) {
            lastAutoAltOverviewKey = key;
            enterOverview2D(CAMERA_STATE_AUTO_OVERVIEW_2D, {
              durationMs: altOverviewDurationMs,
              scope: "alt",
              reason: "alt_route"
            });
          }
        }
      } else {
        altRouteSuggestion = null;
      }
      renderAltRouteBanner();
    }

    function getCurrentMapBbox() {
      if (map && typeof map.getBounds === "function") {
        try {
          var b = map.getBounds();
          return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
        } catch (_e) {}
      }
      var ref = currentPos || DEFAULT_CENTER;
      return [ref.lng - 0.1, ref.lat - 0.1, ref.lng + 0.1, ref.lat + 0.1];
    }

    function refreshTrafficOverlays(bboxOverride, optsOverride) {
      var licSt = getLicenseStatus();
      if (!navigationActive && (!licSt || !licSt.is_pro)) {
        return Promise.resolve({ incidents: [], reports: [], slowCells: [] });
      }
      var o = optsOverride || {};
      var force = Boolean(o.force);
      var nowMs = nowFn();
      var bbox = bboxOverride || getCurrentMapBbox();
      var curZoom = (map && typeof map.getZoom === "function") ? map.getZoom() : null;
      var inCooldown = !force && lastIncidentsFetchMs > 0 && (nowMs - lastIncidentsFetchMs) < INCIDENTS_COOLDOWN_MS;
      var isPaused = nowMs < incidentsPausedUntilMs;
      var skipIncidents = inCooldown || isPaused;
      if (!skipIncidents) {
        lastIncidentsFetchMs = nowMs;
      }
      return fetchTrafficIncidentsAndCommunity(bbox, {
        fetchFn: fetchFn,
        trafficServerUrl: trafficServerUrl,
        authToken: getAuthToken(),
        deviceId: getDeviceId(),
        zoom: curZoom,
        fallbackCenter: currentPos || null,
        allowRecenter: navigationActive,
        incidentsPaused: skipIncidents
      }).then(function (data) {
        if (data && data.paused4xx) {
          incidentsPausedUntilMs = nowFn() + INCIDENTS_ERROR_PAUSE_MS;
        }
        if (!skipIncidents) {
          tomtomIncidents = data.incidents || [];
        }
        communityReports = data.reports || [];
        slowCells = data.slowCells || [];
        syncSlowCellsSource();
        syncIncidentMarkers();
        syncRouteSources();
        if (routes.length > 0) evaluateAndShowAltBanner();
        return data;
      }).catch(function () {
        return { incidents: [], reports: [], slowCells: [] };
      });
    }

    function toggleTrafficLayer(forceVal) {
      var nextVal = typeof forceVal === "boolean" ? forceVal : !trafficLayerVisible;
      if (nextVal) {
        var licSt = getLicenseStatus();
        if (!navigationActive && (!licSt || !licSt.is_pro)) {
          onRequirePro("Le trafic en direct et les incidents sont réservés à l'essai gratuit et à NetDrop Pro. La carte de base et la recherche restent gratuites.");
          return;
        }
      }
      trafficLayerVisible = nextVal;
      syncTrafficLayerVisibility();
      if (trafficLayerVisible) {
        refreshTrafficOverlays();
        onToast("Couche trafic affichée");
      } else {
        onToast("Couche trafic masquée");
      }
    }

    function hideVotePrompt() {
      if (voteHideTimer) {
        clearTimeout(voteHideTimer);
        voteHideTimer = null;
      }
      votePromptReport = null;
      if (el.voteCard) el.voteCard.classList.add("hidden");
    }

    function showVotePrompt(report) {
      if (!report || simulationActive) return;
      votePromptReport = report;
      promptedReportIds[String(report.id)] = true;
      var label = getIncidentLabelFr(report.type);
      if (el.voteText) el.voteText.textContent = label + " à proximité • Toujours là ?";
      if (el.voteCard) {
        el.voteCard.classList.toggle("has-route-panel", Boolean(routes[activeRouteIndex] && destination));
        el.voteCard.classList.remove("hidden");
      }
      if (voteHideTimer) clearTimeout(voteHideTimer);
      voteHideTimer = setTimeout(hideVotePrompt, INCIDENT_VOTE_DURATION_MS);
    }

    function checkNearbyCommunityReports() {
      if (simulationActive || !currentPos || votePromptReport || !communityReports.length) return;
      for (var i = 0; i < communityReports.length; i++) {
        var rep = communityReports[i];
        if (!rep || rep.id == null) continue;
        if (promptedReportIds[String(rep.id)]) continue;
        var lat = Number(rep.lat);
        var lng = Number(rep.lng);
        if (!isFinite(lat) || !isFinite(lng)) continue;
        var d = haversineMeters(currentPos.lat, currentPos.lng, lat, lng);
        if (d <= INCIDENT_VOTE_RADIUS_M) {
          showVotePrompt(rep);
          break;
        }
      }
    }

    function setReportSheetOpen(open) {
      if (open && simulationActive) {
        onToast("Signalement désactivé en mode Simulation.");
        return;
      }
      reportSheetOpen = Boolean(open);
      if (el.reportSheet) el.reportSheet.classList.toggle("hidden", !reportSheetOpen);
    }

    function submitReport(reportType) {
      if (simulationActive) {
        onToast("Signalement désactivé en mode Simulation.");
        return Promise.resolve({ ok: false, reason: "simulation_active" });
      }
      var rType = String(reportType || "").trim().toLowerCase();
      var pos = currentPos || DEFAULT_CENTER;
      setReportSheetOpen(false);
      return postCommunityReport(
        {
          type: rType,
          lat: pos.lat,
          lng: pos.lng,
          heading: lastReliableHeading !== null ? lastReliableHeading : undefined,
          severity: rType === "accident" || rType === "closure" ? 3 : 2
        },
        {
          fetchFn: fetchFn,
          trafficServerUrl: trafficServerUrl,
          authToken: getAuthToken(),
          deviceId: getDeviceId()
        }
      ).then(function (res) {
        if (res && res.report) {
          communityReports.unshift(res.report);
          promptedReportIds[String(res.report.id)] = true;
          syncIncidentMarkers();
        }
        onToast(getIncidentLabelFr(rType) + " signalé merci !");
        return res;
      }).catch(function () {
        onToast("Impossible d'envoyer le signalement pour le moment.");
        return { ok: false };
      });
    }

    function voteReport(reportId, vote) {
      if (simulationActive) return Promise.resolve({ ok: false, reason: "simulation_active" });
      hideVotePrompt();
      return postReportVote(reportId, vote, {
        fetchFn: fetchFn,
        trafficServerUrl: trafficServerUrl,
        authToken: getAuthToken(),
        deviceId: getDeviceId()
      }).then(function (res) {
        if (res && res.deleted) {
          communityReports = communityReports.filter(function (r) { return String(r.id) !== String(reportId); });
          syncIncidentMarkers();
          onToast("Alerte retirée merci !");
        } else {
          onToast(vote === "confirm" ? "Alerte confirmée merci !" : "Merci pour votre retour");
        }
        return res;
      }).catch(function () {
        onToast("Vote indisponible pour le moment.");
        return { ok: false };
      });
    }

    function switchToSuggestedAltRoute() {
      if (!altRouteSuggestion) return false;
      var idx = Number(altRouteSuggestion.routeIndex);
      if (!isFinite(idx) || idx < 0 || idx >= routes.length) return false;
      var savedMin = altRouteSuggestion.savedMinutes;
      altRouteSuggestion = null;
      dismissedAltKey = "";
      renderAltRouteBanner();
      selectRoute(idx);
      onToast("Route bis sélectionnée (-" + savedMin + " min)");
      return true;
    }

    function maybeSendAnonymousSpeed() {
      if (!navigationActive || simulationActive) return Promise.resolve({ ok: false });
      var doc = root && root.document;
      if (doc && doc.visibilityState === "hidden") return Promise.resolve({ ok: false });
      if (!isAnonymousSpeedEnabled()) return Promise.resolve({ ok: false });
      if (!currentPos) return Promise.resolve({ ok: false });
      if (isFinite(Number(currentPos.accuracy)) && Number(currentPos.accuracy) > MAX_RELIABLE_ACCURACY_M) {
        return Promise.resolve({ ok: false });
      }
      var speedKmhVal = Math.max(0, Number(currentPos.speed || 0) * 3.6);
      return postAnonymousSpeedSample(
        {
          lat: currentPos.lat,
          lng: currentPos.lng,
          heading: lastReliableHeading !== null ? lastReliableHeading : 0,
          speed_kmh: speedKmhVal
        },
        { fetchFn: fetchFn, trafficServerUrl: trafficServerUrl }
      ).then(function (res) {
        if (res && res.ok) anonymousSpeedSentCount += 1;
        return res;
      });
    }

    function stopLiveTrafficTimers() {
      if (liveTrafficTimer) {
        clearInterval(liveTrafficTimer);
        liveTrafficTimer = null;
      }
      if (speedTimer) {
        clearInterval(speedTimer);
        speedTimer = null;
      }
    }

    function refreshLiveEtaAndTraffic() {
      if (!navigationActive || simulationActive || !destination || !currentPos) return Promise.resolve(false);
      var myDest = destination;
      var bearingOpt = lastReliableHeading !== null ? lastReliableHeading : undefined;
      refreshTrafficOverlays();
      return fetchHybridRoutes(currentPos, myDest, {
        fetchFn: fetchFn,
        bearing: bearingOpt,
        trafficServerUrl: trafficServerUrl,
        trafficTimeoutMs: trafficTimeoutMs,
        authToken: getAuthToken(),
        deviceId: getDeviceId()
      }).then(function (res) {
        if (!navigationActive || simulationActive || destination !== myDest) return false;
        if (!res || !Array.isArray(res.routes) || res.routes.length === 0) return false;
        // Remplacement atomique sans supprimer le tracé affiché
        var prevActive = routes[activeRouteIndex];
        var nextRoutes = res.routes;
        var nextPrimary = nextRoutes[0];
        if (prevActive && res.provider === "tomtom") {
          if (nextPrimary.steps.length === 0 && Array.isArray(prevActive.steps) && prevActive.steps.length > 0) {
            nextPrimary.steps = prevActive.steps;
          }
        }
        routes = nextRoutes;
        trafficProvider = res.provider || "osrm";
        trafficDelaySec = nextPrimary.trafficDelay != null ? nextPrimary.trafficDelay : null;
        if (prevActive && nextPrimary.coords.length >= 2) {
          activeRouteGeom = prepareRouteGeometry(nextPrimary);
          var snap = projectOntoPolyline(currentPos.lat, currentPos.lng, activeRouteGeom, 0);
          progressAlongDist = snap.alongDist;
          var split = splitPolylineAtProgress(activeRouteGeom.coords, snap.segIdx, snap.projLng, snap.projLat);
          traversedCoords = split.traversed;
          remainingCoords = split.remaining;
        }
        syncRouteSources();
        updateRoutePanel();
        evaluateAndShowAltBanner();
        if (res.fallbackReason === "traffic_active_elsewhere") {
          var lockMsgLive = res.fallbackMessage || "Le trafic en direct est déjà actif sur un autre appareil lié à votre compte.";
          showStatus(lockMsgLive, true);
          onToast(lockMsgLive);
        }
        return true;
      }).catch(function () {
        return false;
      });
    }

    function scheduleBackgroundTrafficUpgrade(originPt, destObj, bearingOpt) {
      if (!enableBackgroundTrafficRefresh || bgTrafficInFlight || !destObj) return;
      bgTrafficInFlight = true;
      fetchTrafficProxyRoutes(originPt, destObj, {
        fetchFn: fetchFn,
        bearing: bearingOpt,
        trafficServerUrl: trafficServerUrl,
        trafficTimeoutMs: 25000,
        authToken: getAuthToken(),
        deviceId: getDeviceId()
      }).then(function (ttRes) {
        bgTrafficInFlight = false;
        if (!ttRes || !ttRes.available || ttRes.routes.length === 0) return;
        if (!destination || destination.lat !== destObj.lat || destination.lng !== destObj.lng) return;
        var prevPrimary = routes[activeRouteIndex];
        if (prevPrimary && ttRes.routes[0].steps.length === 0 && Array.isArray(prevPrimary.steps) && prevPrimary.steps.length > 0) {
          ttRes.routes[0].steps = prevPrimary.steps;
        }
        routes = ttRes.routes;
        trafficProvider = "tomtom";
        setActiveRouteIndex(0);
        renderRoutes(false);
        evaluateAndShowAltBanner();
      }).catch(function () {
        bgTrafficInFlight = false;
      });
    }

    function syncCarMarkerVisual() {
      var zoom = (map && typeof map.getZoom === "function")
        ? map.getZoom()
        : (navigationActive ? 17 : 13.5);
      var inOverview = cameraState === CAMERA_STATE_AUTO_OVERVIEW_2D || cameraState === CAMERA_STATE_MANUAL_OVERVIEW_2D;
      var pitch = inOverview
        ? 0
        : (map && typeof map.getPitch === "function"
          ? map.getPitch()
          : ((navigationActive && is3DMode) ? 60 : 0));
      var isCompact = inOverview || (zoom < 14.5) || (!navigationActive && pitch < 10);
      carCompactMode = isCompact;
      if (userMarker && typeof userMarker.getElement === "function") {
        var mEl = userMarker.getElement();
        if (mEl && mEl.classList) mEl.classList.toggle("is-compact", isCompact);
      }
    }

    function sync3dUi(explicitActive3d) {
      var actual3d = (typeof explicitActive3d === "boolean")
        ? explicitActive3d
        : (map && typeof map.getPitch === "function" ? map.getPitch() > 10 : (navigationActive && is3DMode));
      actual3dActive = actual3d;
      var parent = el.canvas && el.canvas.parentNode;
      if (parent && parent.classList) {
        parent.classList.toggle("is-3d-mode", actual3d);
      }
      if (el.btnToggle3d) {
        el.btnToggle3d.textContent = actual3d ? "3D" : "2D";
        el.btnToggle3d.classList.toggle("is-active", actual3d);
        el.btnToggle3d.title = actual3d ? "Passer en vue 2D" : "Passer en vue 3D";
      }
      if (map && mapReady && map.getLayer(LAYER_3D_BUILDINGS)) {
        try {
          map.setLayoutProperty(LAYER_3D_BUILDINGS, "visibility", actual3d ? "visible" : "none");
        } catch (_e) {}
      }
      syncCarMarkerVisual();
    }

    function sync3dUiFromMap() {
      if (map && typeof map.getPitch === "function") {
        sync3dUi(map.getPitch() > 10);
      } else {
        sync3dUi();
      }
    }

    function syncSimButton() {
      if (el.simBadge) {
        el.simBadge.classList.toggle("hidden", !simulationActive);
        el.simBadge.textContent = (navigationActive || simulationActive) ? "SIM" : "Simulation";
      }
      if (el.btnSimulate) {
        el.btnSimulate.classList.toggle("hidden", navigationActive);
        el.btnSimulate.textContent = "Simuler";
        el.btnSimulate.classList.remove("is-simulating");
      }
      if (el.routeActions) {
        el.routeActions.classList.toggle("is-single-action", navigationActive);
      }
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

    function getDriveCameraPadding() {
      var bannerH = 0;
      if (el.navBanner && (!el.navBanner.classList || !el.navBanner.classList.contains("hidden"))) {
        if (typeof el.navBanner.getBoundingClientRect === "function") {
          try { bannerH = Number(el.navBanner.getBoundingClientRect().height || 0); } catch (_e) {}
        }
        if (!bannerH && el.navBanner.offsetHeight) {
          bannerH = Number(el.navBanner.offsetHeight || 0);
        }
      }
      var extraTop = bannerH > 64 ? Math.min(72, Math.round(bannerH - 64)) : 0;
      return is3DMode
        ? { top: 240 + extraTop, bottom: 130, left: 20, right: 20 }
        : { top: 140 + extraTop, bottom: 130, left: 20, right: 20 };
    }

    function applyLicenseState() {
      // La carte de base et la recherche de lieux restent accessibles gratuitement.
      // Seules les fonctions trafic temps réel, incidents et guidage avancé sont réservées à l'essai/Pro.
      if (el.lockedView) el.lockedView.classList.add("hidden");
      if (el.activeView) el.activeView.classList.remove("hidden");
      var st = getLicenseStatus();
      if (!navigationActive && (!st || !st.is_pro)) {
        trafficLayerVisible = false;
        syncTrafficLayerVisibility();
      }
      if (map) {
        setTimeout(resizeMap, 80);
      }
    }

    function ensureOverlayLayers() {
      if (!map || !mapReady) return;
      try {
        var style = map.getStyle();
        var vecSourceId = findVectorSourceId(style);
        var firstSymbolId = findFirstSymbolLayerId(style);

        // Éclairage directionnel pour faire ressortir les façades 3D
        if (typeof map.setLight === "function") {
          try {
            map.setLight({
              anchor: "viewport",
              color: "#DBEAFE",
              intensity: 0.55,
              position: [1.5, 210, 35]
            });
          } catch (_e) {}
        }

        // Contraste renforcé des grands axes routiers (OpenFreeMap fiord)
        var roadPaints = [
          { id: "highway_major_casing", prop: "line-color", val: "#1E2638" },
          { id: "highway_major_inner", prop: "line-color", val: "#4C5A75" },
          { id: "highway_motorway_inner", prop: "line-color", val: "#556685" },
          { id: "highway_minor", prop: "line-color", val: "#333D52" },
          { id: "highway_name_other", prop: "text-color", val: "#CBD5E1" },
          { id: "highway_name_other", prop: "text-halo-color", val: "#0B0F17" },
          { id: "highway_name_other", prop: "text-halo-width", val: 1.6 }
        ];
        for (var rp = 0; rp < roadPaints.length; rp++) {
          var rule = roadPaints[rp];
          if (map.getLayer(rule.id)) {
            try { map.setPaintProperty(rule.id, rule.prop, rule.val); } catch (_e) {}
          }
        }

        // Étendre la visibilité des quartiers OSM aux zooms de conduite (13–19)
        var placeConfigs = [
          { id: "place_suburb", minz: 11, color: "#F1F5F9" },
          { id: "place_town", minz: 10, color: "#F1F5F9" },
          { id: "place_other", minz: 12, color: "#E2E8F0" },
          { id: "place_village", minz: 11, color: "#E2E8F0" }
        ];
        for (var pc = 0; pc < placeConfigs.length; pc++) {
          var pcfg = placeConfigs[pc];
          if (map.getLayer(pcfg.id)) {
            try {
              if (typeof map.setLayerZoomRange === "function") {
                map.setLayerZoomRange(pcfg.id, pcfg.minz, 19);
              }
              map.setPaintProperty(pcfg.id, "text-color", pcfg.color);
              map.setPaintProperty(pcfg.id, "text-halo-color", "#0B0F17");
              map.setPaintProperty(pcfg.id, "text-halo-width", 1.7);
              map.setPaintProperty(pcfg.id, "text-opacity", 0.94);
              map.setLayoutProperty(pcfg.id, "text-size", ["interpolate", ["linear"], ["zoom"], 12, 11, 16, 13.5]);
              map.setLayoutProperty(pcfg.id, "text-pitch-alignment", "viewport");
              map.setLayoutProperty(pcfg.id, "text-rotation-alignment", "viewport");
              map.setLayoutProperty(pcfg.id, "symbol-sort-key", 5);
            } catch (_e) {}
          }
        }

        // Bâtiments 3D extrudés (palette bleu-gris sombre éclairée)
        if (vecSourceId && !map.getLayer(LAYER_3D_BUILDINGS)) {
          try {
            map.addLayer(
              {
                id: LAYER_3D_BUILDINGS,
                type: "fill-extrusion",
                source: vecSourceId,
                "source-layer": "building",
                minzoom: 14.5,
                filter: ["!=", ["get", "hide_3d"], true],
                layout: { visibility: is3DMode ? "visible" : "none" },
                paint: {
                  "fill-extrusion-color": [
                    "interpolate",
                    ["linear"],
                    ["coalesce", ["get", "render_height"], 6],
                    0, "#2E3B56",
                    18, "#435578",
                    45, "#5B6F94"
                  ],
                  "fill-extrusion-height": [
                    "interpolate",
                    ["linear"],
                    ["zoom"],
                    14.5, 0,
                    15.2, ["coalesce", ["get", "render_height"], 6]
                  ],
                  "fill-extrusion-base": [
                    "interpolate",
                    ["linear"],
                    ["zoom"],
                    14.5, 0,
                    15.2, ["coalesce", ["get", "render_min_height"], 0]
                  ],
                  "fill-extrusion-opacity": 0.92,
                  "fill-extrusion-vertical-gradient": true
                }
              },
              firstSymbolId
            );
            has3dBuildings = true;
          } catch (_e) {
            has3dBuildings = false;
          }
        }

        // POI utiles (stations, pharmacies, hôpitaux, écoles) — allégés sous z15.5 pour laisser respirer les quartiers
        if (vecSourceId && !map.getLayer(LAYER_POI_LABELS)) {
          try {
            map.addLayer({
              id: LAYER_POI_LABELS,
              type: "symbol",
              source: vecSourceId,
              "source-layer": "poi",
              minzoom: 15.5,
              maxzoom: 18.5,
              filter: ["in", ["get", "class"], ["literal", ["fuel", "pharmacy", "hospital", "clinic", "school", "college", "university"]]],
              layout: {
                "text-field": ["coalesce", ["get", "name:fr"], ["get", "name"]],
                "text-font": ["Noto Sans Regular"],
                "text-size": 10.5,
                "symbol-sort-key": 10,
                "text-allow-overlap": false,
                "text-optional": true
              },
              paint: {
                "text-color": "#CBD5E1",
                "text-halo-color": "#0B0F17",
                "text-halo-width": 1.4
              }
            });
          } catch (_e) {}
        }

        if (!map.getSource(SRC_TRAFFIC_TILES)) {
          map.addSource(SRC_TRAFFIC_TILES, {
            type: "raster",
            tiles: [trafficServerUrl + "/api/traffic/tile/{z}/{x}/{y}.png"],
            tileSize: 256
          });
        }
        if (!map.getLayer(LAYER_TRAFFIC_TILES)) {
          try {
            map.addLayer(
              {
                id: LAYER_TRAFFIC_TILES,
                type: "raster",
                source: SRC_TRAFFIC_TILES,
                minzoom: 9,
                maxzoom: 19,
                layout: { visibility: trafficLayerVisible ? "visible" : "none" },
                paint: { "raster-opacity": 0.78 }
              },
              firstSymbolId
            );
          } catch (_e) {}
        }

        if (!map.getSource(SRC_SLOW_CELLS)) {
          map.addSource(SRC_SLOW_CELLS, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_SLOW_CELLS)) {
          map.addLayer({
            id: LAYER_SLOW_CELLS,
            type: "circle",
            source: SRC_SLOW_CELLS,
            layout: { visibility: trafficLayerVisible ? "visible" : "none" },
            paint: {
              "circle-radius": ["interpolate", ["linear"], ["zoom"], 11, 7, 16, 15],
              "circle-color": ["case", ["==", ["get", "level"], "blocked"], "#EF4444", "#F59E0B"],
              "circle-opacity": 0.42,
              "circle-blur": 0.35
            }
          });
        }

        if (!map.getSource(SRC_GPS_ACCURACY)) {
          map.addSource(SRC_GPS_ACCURACY, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_GPS_ACCURACY_FILL)) {
          map.addLayer({
            id: LAYER_GPS_ACCURACY_FILL,
            type: "fill",
            source: SRC_GPS_ACCURACY,
            paint: { "fill-color": "#22D3EE", "fill-opacity": 0.09 }
          });
        }
        if (!map.getLayer(LAYER_GPS_ACCURACY_LINE)) {
          map.addLayer({
            id: LAYER_GPS_ACCURACY_LINE,
            type: "line",
            source: SRC_GPS_ACCURACY,
            paint: { "line-color": "#22D3EE", "line-width": 1.0, "line-opacity": 0.28 }
          });
        }

        if (!map.getSource(SRC_ROUTES_ALT)) {
          map.addSource(SRC_ROUTES_ALT, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_ROUTES_ALT_CASING)) {
          map.addLayer({
            id: LAYER_ROUTES_ALT_CASING,
            type: "line",
            source: SRC_ROUTES_ALT,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": "#1E293B", "line-width": 8, "line-opacity": 0.65 }
          });
        }
        if (!map.getLayer(LAYER_ROUTES_ALT)) {
          map.addLayer({
            id: LAYER_ROUTES_ALT,
            type: "line",
            source: SRC_ROUTES_ALT,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": "#94A3B8", "line-width": 5, "line-opacity": 0.82 }
          });
        }

        if (!map.getSource(SRC_ROUTES_TRAVERSED)) {
          map.addSource(SRC_ROUTES_TRAVERSED, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_ROUTES_TRAVERSED)) {
          map.addLayer({
            id: LAYER_ROUTES_TRAVERSED,
            type: "line",
            source: SRC_ROUTES_TRAVERSED,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": "#475569", "line-width": 5, "line-opacity": 0.38 }
          });
        }

        // Ruban lumineux cyan (halo large + corps cyan vif + liseré central lumineux)
        if (!map.getSource(SRC_ROUTES_PRIMARY)) {
          map.addSource(SRC_ROUTES_PRIMARY, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_ROUTES_PRIMARY_GLOW)) {
          map.addLayer({
            id: LAYER_ROUTES_PRIMARY_GLOW,
            type: "line",
            source: SRC_ROUTES_PRIMARY,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": "#06B6D4", "line-width": 16, "line-opacity": 0.26, "line-blur": 4 }
          });
        }
        if (!map.getLayer(LAYER_ROUTES_PRIMARY)) {
          map.addLayer({
            id: LAYER_ROUTES_PRIMARY,
            type: "line",
            source: SRC_ROUTES_PRIMARY,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": "#22D3EE", "line-width": 7, "line-opacity": 0.98 }
          });
        }
        if (!map.getLayer(LAYER_ROUTES_PRIMARY_CORE)) {
          map.addLayer({
            id: LAYER_ROUTES_PRIMARY_CORE,
            type: "line",
            source: SRC_ROUTES_PRIMARY,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": "#67E8F9", "line-width": 2.2, "line-opacity": 0.9 }
          });
        }

        if (!map.getSource(SRC_ROUTE_TRAFFIC_SEGMENTS)) {
          map.addSource(SRC_ROUTE_TRAFFIC_SEGMENTS, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_ROUTE_TRAFFIC_SEGMENTS)) {
          map.addLayer({
            id: LAYER_ROUTE_TRAFFIC_SEGMENTS,
            type: "line",
            source: SRC_ROUTE_TRAFFIC_SEGMENTS,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: {
              "line-color": ["get", "color"],
              "line-width": 7.5,
              "line-opacity": 0.96
            }
          });
        }

        // Bonus léger : feux tricolores le long de l'itinéraire
        if (!map.getSource(SRC_TRAFFIC_LIGHTS)) {
          map.addSource(SRC_TRAFFIC_LIGHTS, { type: "geojson", data: emptyFeatureCollection() });
        }
        if (!map.getLayer(LAYER_TRAFFIC_LIGHTS)) {
          map.addLayer({
            id: LAYER_TRAFFIC_LIGHTS,
            type: "circle",
            source: SRC_TRAFFIC_LIGHTS,
            minzoom: 14,
            paint: {
              "circle-radius": 4.2,
              "circle-color": "#F59E0B",
              "circle-stroke-width": 1.6,
              "circle-stroke-color": "#0F172A"
            }
          });
        }

        // Couche locale vérifiée des quartiers de Libreville (au sommet des symboles pour rester visible en 3D)
        if (!map.getSource(SRC_LIBREVILLE_PLACES)) {
          map.addSource(SRC_LIBREVILLE_PLACES, {
            type: "geojson",
            data: librevillePlacesCache || DEFAULT_LIBREVILLE_PLACES
          });
        }
        if (!map.getLayer(LAYER_LIBREVILLE_PLACES)) {
          try {
            map.addLayer({
              id: LAYER_LIBREVILLE_PLACES,
              type: "symbol",
              source: SRC_LIBREVILLE_PLACES,
              minzoom: 11.5,
              maxzoom: 18.5,
              layout: {
                "text-field": ["get", "name"],
                "text-font": ["Noto Sans Regular"],
                "text-size": ["interpolate", ["linear"], ["zoom"], 12, 11.5, 14.5, 13, 16.5, 14],
                "text-transform": "uppercase",
                "text-letter-spacing": 0.05,
                "text-padding": 2,
                "symbol-sort-key": ["coalesce", ["get", "priority"], 0],
                "text-pitch-alignment": "viewport",
                "text-rotation-alignment": "viewport",
                "text-allow-overlap": true,
                "text-ignore-placement": false,
                "text-optional": false
              },
              paint: {
                "text-color": ["case", ["==", ["get", "kind"], "landmark"], "#E2E8F0", "#F1F5F9"],
                "text-opacity": 0.94,
                "text-halo-color": "#0B0F17",
                "text-halo-width": 2.2,
                "text-halo-blur": 0.4
              }
            });
          } catch (_e) {}
        }
        if (!librevillePlacesCache && fetchFn) {
          loadLibrevillePlaces(fetchFn).then(function (fc) {
            if (!fc || !map || !mapReady) return;
            var lpSrc = map.getSource(SRC_LIBREVILLE_PLACES);
            if (lpSrc) lpSrc.setData(fc);
          });
        }
      } catch (_e) {}
    }

    function switchToOsmFallback() {
      if (!map || usingOsmFallback) return;
      usingOsmFallback = true;
      mapReady = false;
      has3dBuildings = false;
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

    function syncAccuracyCircle(lat, lng, accuracy) {
      if (!map || !mapReady) return;
      var cLat = lat != null ? lat : (currentPos && currentPos.lat);
      var cLng = lng != null ? lng : (currentPos && currentPos.lng);
      var acc = accuracy != null ? accuracy : (currentPos && currentPos.accuracy);
      if (cLat == null || cLng == null) return;
      var drivingStyle = driveMode || navigationActive || simulationActive;
      var visualRadius = drivingStyle ? Math.min(Number(acc) || 12, 24) : Number(acc) || 20;
      try {
        if (map.getLayer(LAYER_GPS_ACCURACY_FILL)) {
          map.setPaintProperty(LAYER_GPS_ACCURACY_FILL, "fill-opacity", simulationActive ? 0.0 : (drivingStyle ? 0.06 : 0.10));
        }
        if (map.getLayer(LAYER_GPS_ACCURACY_LINE)) {
          map.setPaintProperty(LAYER_GPS_ACCURACY_LINE, "line-opacity", simulationActive ? 0.0 : (drivingStyle ? 0.20 : 0.30));
        }
      } catch (_e) {}
      var src = map.getSource(SRC_GPS_ACCURACY);
      if (src) {
        src.setData(buildCircleGeoJson(cLat, cLng, visualRadius));
      }
    }

    function syncRouteSources() {
      if (!map || !mapReady) return;
      var altFeatures = [];
      var primFeatures = [];
      var travFeatures = [];
      routes.forEach(function (route, idx) {
        if (!Array.isArray(route.coords) || route.coords.length < 2) return;
        if (idx === activeRouteIndex) {
          var primCoords = (navigationActive && remainingCoords.length >= 2) ? remainingCoords : route.coords;
          primFeatures.push({
            type: "Feature",
            properties: { routeIndex: idx },
            geometry: { type: "LineString", coordinates: primCoords }
          });
          if (navigationActive && traversedCoords.length >= 2) {
            travFeatures.push({
              type: "Feature",
              properties: { routeIndex: idx },
              geometry: { type: "LineString", coordinates: traversedCoords }
            });
          }
        } else if (!navigationActive) {
          altFeatures.push({
            type: "Feature",
            properties: { routeIndex: idx },
            geometry: { type: "LineString", coordinates: route.coords }
          });
        }
      });
      var altSrc = map.getSource(SRC_ROUTES_ALT);
      if (altSrc) altSrc.setData({ type: "FeatureCollection", features: altFeatures });
      var travSrc = map.getSource(SRC_ROUTES_TRAVERSED);
      if (travSrc) travSrc.setData({ type: "FeatureCollection", features: travFeatures });
      var primSrc = map.getSource(SRC_ROUTES_PRIMARY);
      if (primSrc) primSrc.setData({ type: "FeatureCollection", features: primFeatures });

      var segSrc = map.getSource(SRC_ROUTE_TRAFFIC_SEGMENTS);
      if (segSrc) {
        var activeRt = routes[activeRouteIndex];
        var segFeatures = buildRouteTrafficOverlayFeatures(
          activeRt,
          activeRouteGeom,
          navigationActive ? lastProj : null,
          communityReports,
          navigationActive && !simulationActive ? liveCongestionLevel : ""
        );
        segSrc.setData({ type: "FeatureCollection", features: segFeatures });
      }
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

    function hideTurnMarker() {
      if (turnMarker) {
        try { turnMarker.remove(); } catch (_e) {}
        turnMarker = null;
        turnMarkerEl = null;
      }
    }

    function syncTurnMarker(step, distMeters) {
      if (!navigationActive || !step || !step.maneuver || !Array.isArray(step.maneuver.location)) {
        hideTurnMarker();
        return;
      }
      if (String(step.maneuver.type || "").toLowerCase() === "arrive") {
        hideTurnMarker();
        return;
      }
      var lng = Number(step.maneuver.location[0]);
      var lat = Number(step.maneuver.location[1]);
      if (!isFinite(lat) || !isFinite(lng)) {
        hideTurnMarker();
        return;
      }
      var distTxt = formatDistanceFr(distMeters);
      var mod = step.maneuver.modifier || "";
      var type = step.maneuver.type || "turn";
      if (map && root.maplibregl && typeof document !== "undefined") {
        if (!turnMarkerEl) {
          turnMarkerEl = createTurnMarkerEl();
        }
        updateTurnMarkerEl(turnMarkerEl, mod, type);
        if (!turnMarker) {
          turnMarker = new root.maplibregl.Marker({ element: turnMarkerEl, anchor: "center" })
            .setLngLat([lng, lat])
            .addTo(map);
        } else {
          turnMarker.setLngLat([lng, lat]);
        }
      } else {
        // Fallback état logique pour les tests unitaires sans DOM MapLibre
        turnMarker = { virtual: true, lat: lat, lng: lng, modifier: mod, type: type };
      }
    }

    function loadTrafficLightsNonBlocking(geom) {
      if (!geom || !fetchFn) return;
      fetchTrafficLightsAlongRoute(geom, fetchFn).then(function (features) {
        trafficLightsCount = features.length;
        if (map && mapReady) {
          var src = map.getSource(SRC_TRAFFIC_LIGHTS);
          if (src) src.setData({ type: "FeatureCollection", features: features });
        }
      }).catch(function () {});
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
          zoom: currentPos ? 14.5 : 13.5,
          minZoom: 1,
          maxZoom: 19,
          maxPitch: 75,
          pitch: 0,
          fadeDuration: 0,
          maxTileCacheSize: 512,
          maxTileCacheZoomLevels: 8,
          refreshExpiredTiles: false,
          attributionControl: false
        });
      } catch (_e) {
        showStatus("Accélération graphique indisponible pour la carte sur cet appareil.", true);
        return false;
      }

      if (el.canvas && el.canvas.parentNode) {
        var existingAttrib = el.canvas.parentNode.querySelector(".map-attribution");
        if (!existingAttrib) {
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
        sync3dUiFromMap();
        syncTrafficLayerVisibility();
        syncSlowCellsSource();
        syncIncidentMarkers();
        syncAccuracyCircle();
        syncRouteSources();
        refreshTrafficOverlays();
      });

      map.on("pitch", sync3dUiFromMap);
      map.on("pitchend", sync3dUiFromMap);
      map.on("zoom", syncCarMarkerVisual);
      map.on("dragstart", function (ev) {
        if (ev && ev.originalEvent && nowFn() > programmaticMoveUntilMs) enterUserPan();
      });
      map.on("zoomstart", function (ev) {
        if (ev && ev.originalEvent && nowFn() > programmaticMoveUntilMs) enterUserPan();
      });
      map.on("moveend", function () {
        sync3dUiFromMap();
        syncCarMarkerVisual();
        if (moveTrafficDebounce) clearTimeout(moveTrafficDebounce);
        moveTrafficDebounce = setTimeout(function () {
          if (trafficLayerVisible || navigationActive) refreshTrafficOverlays();
        }, 900);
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

      function scheduleTileRetry() {
        if (!map || !styleLoadedOnce || tileRetryTimer || tileRetryCount >= 8) return;
        if (typeof navigator !== "undefined" && navigator.onLine === false) return;
        tileRetryTimer = setTimeout(function () {
          tileRetryTimer = null;
          if (!map || !styleLoadedOnce) return;
          if (typeof navigator !== "undefined" && navigator.onLine === false) return;
          tileRetryCount += 1;
          try {
            if (typeof map.triggerRepaint === "function") map.triggerRepaint();
            var stObj = typeof map.getStyle === "function" ? map.getStyle() : null;
            if (stObj && stObj.sources) {
              Object.keys(stObj.sources).forEach(function (srcId) {
                var def = stObj.sources[srcId];
                if (def && def.type === "vector") {
                  var srcInst = map.getSource(srcId);
                  if (srcInst && typeof srcInst.reload === "function") {
                    srcInst.reload();
                  }
                }
              });
            }
          } catch (_e) {}
        }, 4000);
      }

      map.on("error", function () {
        if (!styleLoadedOnce && !usingOsmFallback) {
          switchToOsmFallback();
        } else if (styleLoadedOnce) {
          scheduleTileRetry();
        }
      });

      return true;
    }

    function applyRenderedMarker(lat, lng, bearingDeg) {
      if (!map || !root.maplibregl) return;
      var lngLat = [lng, lat];
      if (!userMarker) {
        userMarker = new root.maplibregl.Marker({
          element: createCarMarkerEl(),
          anchor: "center",
          rotationAlignment: "map",
          pitchAlignment: "map"
        })
          .setLngLat(lngLat)
          .setRotation(bearingDeg)
          .addTo(map);
      } else {
        userMarker.setLngLat(lngLat);
        userMarker.setRotation(bearingDeg);
      }
      syncCarMarkerVisual();
      syncAccuracyCircle(lat, lng, currentPos ? currentPos.accuracy : 20);
    }

    function cancelMarkerInterp() {
      if (interpRafId !== null && typeof root.cancelAnimationFrame === "function") {
        root.cancelAnimationFrame(interpRafId);
      }
      interpRafId = null;
    }

    function animateMarkerTo(targetLat, targetLng, targetBearing, durationOverrideMs) {
      if (!renderedPos || typeof root.requestAnimationFrame !== "function") {
        renderedPos = { lat: targetLat, lng: targetLng };
        smoothedBearing = targetBearing;
        applyRenderedMarker(targetLat, targetLng, targetBearing);
        return;
      }
      cancelMarkerInterp();
      var durMs = durationOverrideMs != null ? durationOverrideMs : INTERP_DURATION_MS;
      interpStartPos = { lat: renderedPos.lat, lng: renderedPos.lng };
      interpTargetPos = { lat: targetLat, lng: targetLng };
      interpStartBearing = smoothedBearing;
      interpTargetBearing = targetBearing;
      interpStartMs = nowFn();

      function tick() {
        var elapsed = nowFn() - interpStartMs;
        var rawT = Math.max(0, Math.min(1, elapsed / durMs));
        var eased = 1 - Math.pow(1 - rawT, 3);
        var lat = interpStartPos.lat + (interpTargetPos.lat - interpStartPos.lat) * eased;
        var lng = interpStartPos.lng + (interpTargetPos.lng - interpStartPos.lng) * eased;
        var brg = lerpAngleDeg(interpStartBearing, interpTargetBearing, eased);
        renderedPos = { lat: lat, lng: lng };
        smoothedBearing = brg;
        applyRenderedMarker(lat, lng, brg);
        if (rawT < 1) {
          interpRafId = root.requestAnimationFrame(tick);
        } else {
          interpRafId = null;
        }
      }
      interpRafId = root.requestAnimationFrame(tick);
    }

    function setActiveRouteIndex(idx) {
      activeRouteIndex = idx;
      var activeRt = routes[idx] || null;
      activeRouteGeom = activeRt ? prepareRouteGeometry(activeRt) : null;
      trafficProvider = (activeRt && activeRt.provider) || trafficProvider || "osrm";
      trafficDelaySec = (activeRt && activeRt.trafficDelay != null) ? Number(activeRt.trafficDelay) : null;
      var curLiveState = {
        emaSpeedKmh: realSpeedEmaKmh,
        sustainedSlowSec: sustainedSlowSec,
        isSimulation: simulationActive
      };
      trafficBadgeInfo = resolveSafeTrafficStatus(
        resolvePersistentTrafficBadge(activeRt, curLiveState, lastKnownTrafficBadge, navigationActive),
        lastKnownTrafficBadge
      );
      lastKnownTrafficBadge = trafficBadgeInfo;
      progressAlongDist = 0;
      lastProj = null;
      traversedCoords = [];
      remainingCoords = routes[idx] ? routes[idx].coords.slice() : [];
      currentStepIndex = 0;
      lastMainRoadName = "";
      minStepDistSeen = Infinity;
      consecutiveOffRoute = 0;
      consecutiveStepGrow = 0;
      offRouteSinceMs = 0;
      activeRoundaboutExit = 0;
      smoothedRemDurSec = null;
      etaRouteResetFlag = true;
      lastSpokenKey = "";
      hideTurnMarker();
      if (activeRouteGeom) loadTrafficLightsNonBlocking(activeRouteGeom);
    }

    function updateUserPosition(coords) {
      if (!coords) return;
      var lat = Number(coords.latitude != null ? coords.latitude : coords.lat);
      var lng = Number(coords.longitude != null ? coords.longitude : coords.lng);
      if (!isFinite(lat) || !isFinite(lng)) return;
      var acc = Number(coords.accuracy != null ? coords.accuracy : 20);
      var speed = Number(coords.speed != null ? coords.speed : 0);
      var rawHeading = Number(coords.heading);
      var fixTs = Number(coords.timestamp);
      var fixNowMs = (isFinite(fixTs) && fixTs > 0) ? fixTs : nowFn();

      var fix = {
        lat: lat,
        lng: lng,
        accuracy: acc,
        speed: isFinite(speed) ? speed : 0,
        heading: isFinite(rawHeading) ? rawHeading : -1
      };
      updateWeakGpsBadge(acc);
      if (!simulationActive && lastAcceptedFix && isAberrantGpsFix(lastAcceptedFix, fix, fixNowMs - lastAcceptedFixMs)) {
        return;
      }
      lastAcceptedFix = fix;
      lastAcceptedFixMs = fixNowMs;
      fixCount += 1;
      var isReliableFix = !isFinite(acc) || acc <= MAX_RELIABLE_ACCURACY_M;
      var reliableHeading = isReliableFix ? computeReliableHeading(fix, prevValidFix) : null;
      if (reliableHeading !== null) {
        currentHeading = reliableHeading;
        lastReliableHeading = reliableHeading;
      }

      if (isReliableFix) {
        if (!prevValidFix || haversineMeters(prevValidFix.lat, prevValidFix.lng, lat, lng) >= 8) {
          prevValidFix = { lat: lat, lng: lng, accuracy: acc };
        }
      }

      currentPos = fix;
      updateSpeedBadge(fix.speed);

      // Suivi de la vitesse réelle lissée (EMA 45 s) & détection ralentissement durable (> 25 s à < 15 km/h)
      if (!simulationActive && isReliableFix && isFinite(fix.speed) && fix.speed >= 0) {
        var sampleNow = nowFn();
        var dtSec = lastSpeedSampleMs > 0 ? Math.max(0.2, Math.min(15, (sampleNow - lastSpeedSampleMs) / 1000)) : 1;
        lastSpeedSampleMs = sampleNow;
        var spKmh = fix.speed * 3.6;
        if (realSpeedEmaKmh === null) {
          realSpeedEmaKmh = spKmh;
        } else {
          var alphaEma = 1 - Math.exp(-dtSec / REAL_SPEED_EMA_TAU_S);
          realSpeedEmaKmh = realSpeedEmaKmh + alphaEma * (spKmh - realSpeedEmaKmh);
        }
        if (realSpeedEmaKmh > 0 && realSpeedEmaKmh < SLOW_SPEED_THRESHOLD_KMH) {
          sustainedSlowSec += dtSec;
        } else {
          sustainedSlowSec = Math.max(0, sustainedSlowSec - dtSec * 1.5);
        }
      }

      var visualLat = lat;
      var visualLng = lng;
      var segTangent = null;
      var onRouteSnap = false;
      var isSharpCurve = false;
      var effectiveSnapDist = Math.max(OFF_ROUTE_DIST_METERS, Math.min(50, (isFinite(acc) ? acc : 20) * 1.15));
      if (navigationActive && activeRouteGeom && activeRouteGeom.coords.length >= 2) {
        var projPreview = projectOntoPolyline(lat, lng, activeRouteGeom, progressAlongDist);
        if (projPreview && isFinite(projPreview.segBearing)) {
          segTangent = projPreview.segBearing;
          var rawTurnDelta = Math.abs(computeRelativeCarAngle(projPreview.segBearing, smoothedBearing));
          isSharpCurve = rawTurnDelta > 35;
          var headingForPreview = reliableHeading !== null ? reliableHeading : (lastReliableHeading !== null ? lastReliableHeading : null);
          var previewMatch = evaluateHighwayMapMatch(projPreview, headingForPreview, fix.speed, effectiveSnapDist);
          if (previewMatch.locked) {
            onRouteSnap = true;
            visualLat = projPreview.projLat;
            visualLng = projPreview.projLng;
            var lookDist = isSharpCurve ? 5 : 10;
            var lookAheadPt = samplePointAtDistance(activeRouteGeom, Math.min(activeRouteGeom.totalDist, projPreview.alongDist + lookDist));
            if (lookAheadPt && isFinite(lookAheadPt.bearing)) {
              segTangent = lerpAngleDeg(projPreview.segBearing, lookAheadPt.bearing, isSharpCurve ? 0.25 : 0.35);
            }
          }
        }
      }
      var vehAlpha = isSharpCurve ? 0.95 : (simulationActive ? 0.85 : 0.72);
      var camAlpha = isSharpCurve ? 0.52 : (simulationActive ? 0.30 : 0.28);
      var targetVehicleBearing = (onRouteSnap && segTangent !== null)
        ? lerpAngleDeg(smoothedBearing, segTangent, vehAlpha)
        : (reliableHeading !== null
          ? lerpAngleDeg(smoothedBearing, reliableHeading, simulationActive ? 0.65 : 0.45)
          : (segTangent !== null ? lerpAngleDeg(smoothedBearing, segTangent, 0.4) : smoothedBearing));
      vehicleHeading = targetVehicleBearing;
      cameraBearing = lerpAngleDeg(cameraBearing, targetVehicleBearing, camAlpha);
      var refCamBearing = (map && typeof map.getBearing === "function") ? map.getBearing() : cameraBearing;
      lastCarRelAngle = computeRelativeCarAngle(vehicleHeading, refCamBearing);

      if (map && root.maplibregl) {
        animateMarkerTo(visualLat, visualLng, targetVehicleBearing, simulationActive ? SIM_TICK_MS : INTERP_DURATION_MS);
        if (driveMode && cameraState === CAMERA_STATE_FOLLOW_3D) {
          programmaticMoveUntilMs = nowFn() + (simulationActive ? SIM_TICK_MS + 180 : 1000);
          map.easeTo({
            center: [visualLng, visualLat],
            zoom: Math.max(map.getZoom(), is3DMode ? 17 : 16.5),
            pitch: is3DMode ? 60 : 0,
            bearing: cameraBearing,
            padding: getDriveCameraPadding(),
            duration: simulationActive ? SIM_TICK_MS : 750
          });
        } else if (!navigationActive && routes.length === 0 && cameraState === CAMERA_STATE_FOLLOW_3D) {
          var isMovingFree = isFinite(fix.speed) && fix.speed >= 2.2 && reliableHeading !== null;
          programmaticMoveUntilMs = nowFn() + 900;
          if (is3DMode && isMovingFree) {
            map.easeTo({
              center: [visualLng, visualLat],
              zoom: Math.max(map.getZoom(), 16.5),
              pitch: 50,
              bearing: cameraBearing,
              padding: { top: 0, bottom: 90, left: 0, right: 0 },
              duration: 700
            });
          } else {
            map.easeTo({
              center: [visualLng, visualLat],
              pitch: is3DMode ? Math.max(map.getPitch(), 45) : 0,
              duration: 700
            });
          }
        }
        syncCarMarkerVisual();
      } else {
        renderedPos = { lat: visualLat, lng: visualLng };
        smoothedBearing = targetVehicleBearing;
        syncCarMarkerVisual();
      }

      if (navigationActive && routes.length > 0) {
        updateNavigationProgress();
      }
      if (!simulationActive) {
        checkNearbyCommunityReports();
      }
    }

    var LOCATION_PROMPT_DISMISSED_KEY = "location_prompt_dismissed";

    function isLocationPromptDismissed() {
      try {
        return root.localStorage && root.localStorage.getItem(LOCATION_PROMPT_DISMISSED_KEY) === "true";
      } catch (_e) {
        return false;
      }
    }

    function setLocationPromptDismissed(val) {
      try {
        if (!root.localStorage) return;
        if (val) root.localStorage.setItem(LOCATION_PROMPT_DISMISSED_KEY, "true");
        else root.localStorage.removeItem(LOCATION_PROMPT_DISMISSED_KEY);
      } catch (_e) {}
    }

    function showLocationModal(visible) {
      if (!el.locationModal) return;
      el.locationModal.classList.toggle("hidden", !visible);
    }

    function checkLocationPermissionGranted() {
      var nativeGps = getNativeGpsPlugin();
      if (nativeGps && typeof nativeGps.checkLocationStatus === "function") {
        return nativeGps.checkLocationStatus()
          .then(function (res) {
            return {
              granted: Boolean(res && res.permissionGranted),
              locationEnabled: Boolean(res && res.locationEnabled)
            };
          })
          .catch(function () { return { granted: false, locationEnabled: true }; });
      }
      var capGeo = getCapacitorGeolocation();
      if (capGeo && typeof capGeo.checkPermissions === "function") {
        return capGeo.checkPermissions()
          .then(function (perm) {
            var ok = Boolean(perm && (perm.location === "granted" || perm.coarseLocation === "granted"));
            return { granted: ok, locationEnabled: true };
          })
          .catch(function () { return { granted: false, locationEnabled: true }; });
      }
      return Promise.resolve({ granted: true, locationEnabled: true });
    }

    function handleLocationModalOk() {
      showLocationModal(false);
      var nativeGps = getNativeGpsPlugin();
      var reqPromise;
      if (nativeGps && typeof nativeGps.requestLocationPermission === "function") {
        reqPromise = nativeGps.requestLocationPermission();
      } else {
        var capGeo = getCapacitorGeolocation();
        reqPromise = (capGeo && typeof capGeo.requestPermissions === "function")
          ? capGeo.requestPermissions().then(function (p) {
              return {
                granted: Boolean(p && (p.location === "granted" || p.coarseLocation === "granted")),
                locationEnabled: true
              };
            })
          : Promise.resolve({ granted: true, locationEnabled: true });
      }
      reqPromise
        .then(function (res) {
          if (!res || !res.granted) {
            onToast("Autorisation de localisation refusée.");
            return;
          }
          setLocationPromptDismissed(false);
          if (res.locationEnabled === false && nativeGps && typeof nativeGps.openLocationSettings === "function") {
            onToast("Activez le GPS pour centrer la carte sur votre position.");
            nativeGps.openLocationSettings().catch(function () {});
          }
          locateUser(true);
          if (!simulationActive) startWatch();
        })
        .catch(function () {
          onToast("Impossible de demander la localisation.");
        });
    }

    function getNativeGpsPlugin() {
      var cap = root && root.Capacitor;
      return cap && cap.Plugins && cap.Plugins.NetDropGps ? cap.Plugins.NetDropGps : null;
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
      if (simulationActive) return Promise.resolve(currentPos);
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
            return capGeo.getCurrentPosition({ enableHighAccuracy: true, timeout: 10000, maximumAge: 0 });
          })
          .then(function (pos) {
            if (!pos || !pos.coords) throw new Error("Position vide");
            showStatus("", false);
            updateUserPosition(pos.coords);
            if (centerMap && map) {
              var isMovingLocCap = Boolean(is3DMode && currentPos && isFinite(currentPos.speed) && currentPos.speed >= 2.2);
              var locOptsCap = {
                center: [pos.coords.longitude, pos.coords.latitude],
                zoom: Math.max(map.getZoom(), is3DMode ? 16.5 : 16),
                pitch: is3DMode ? (isMovingLocCap ? 50 : 45) : 0,
                duration: 450
              };
              if (isMovingLocCap) {
                locOptsCap.bearing = cameraBearing;
                locOptsCap.padding = { top: 0, bottom: 90, left: 0, right: 0 };
              }
              programmaticMoveUntilMs = nowFn() + 600;
              map.easeTo(locOptsCap);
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
                var isMovingLocWeb = Boolean(is3DMode && currentPos && isFinite(currentPos.speed) && currentPos.speed >= 2.2);
                var locOptsWeb = {
                  center: [pos.coords.longitude, pos.coords.latitude],
                  zoom: Math.max(map.getZoom(), is3DMode ? 16.5 : 16),
                  pitch: is3DMode ? (isMovingLocWeb ? 50 : 45) : 0,
                  duration: 450
                };
                if (isMovingLocWeb) {
                  locOptsWeb.bearing = cameraBearing;
                  locOptsWeb.padding = { top: 0, bottom: 90, left: 0, right: 0 };
                }
                programmaticMoveUntilMs = nowFn() + 600;
                map.easeTo(locOptsWeb);
              }
              resolve(currentPos);
            },
            function (err) {
              showStatus(friendlyGeoError(err), true);
              resolve(null);
            },
            { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 }
          );
        });
      }

      showStatus("Géolocalisation non prise en charge sur cet appareil.", true);
      return Promise.resolve(null);
    }

    function startWatchFallback() {
      var capGeo = getCapacitorGeolocation();
      if (capGeo && typeof capGeo.watchPosition === "function") {
        watchType = "capacitor";
        capGeo.watchPosition(
          { enableHighAccuracy: true, timeout: 10000, maximumAge: 0, minimumUpdateInterval: 1000 },
          function (pos, err) {
            if (simulationActive) return;
            if (err) {
              if (!currentPos) showStatus(friendlyGeoError(err), true);
              return;
            }
            if (pos && pos.coords) {
              showStatus("", false);
              updateUserPosition(pos.coords);
            }
          }
        ).then(function (id) {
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
            if (simulationActive) return;
            if (pos && pos.coords) {
              showStatus("", false);
              updateUserPosition(pos.coords);
            }
          },
          function (err) {
            if (simulationActive) return;
            if (!currentPos) showStatus(friendlyGeoError(err), true);
          },
          { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 }
        );
      }
    }

    function startWatch() {
      if (simulationActive || watchHandle !== null) return;
      var nativeGps = getNativeGpsPlugin();
      if (nativeGps && typeof nativeGps.addListener === "function" && typeof nativeGps.startWatch === "function") {
        watchType = "native";
        var capGeo = getCapacitorGeolocation();
        var permPromise = (capGeo && typeof capGeo.checkPermissions === "function")
          ? capGeo.checkPermissions().then(function (perm) {
              if (perm && (perm.location === "granted" || perm.coarseLocation === "granted")) return perm;
              return capGeo.requestPermissions();
            })
          : Promise.resolve({ location: "granted" });

        watchHandle = "pending";
        permPromise.then(function () {
          return nativeGps.addListener("gpsPosition", function (pos) {
            if (simulationActive) return;
            if (pos && isFinite(Number(pos.latitude)) && isFinite(Number(pos.longitude))) {
              showStatus("", false);
              updateUserPosition(pos);
            }
          });
        }).then(function (listener) {
          watchHandle = listener;
          return nativeGps.startWatch({ intervalMs: 1000 });
        }).catch(function () {
          if (watchHandle && typeof watchHandle.remove === "function") {
            try { watchHandle.remove(); } catch (_e) {}
          }
          watchHandle = null;
          watchType = "";
          startWatchFallback();
        });
        return;
      }
      startWatchFallback();
    }

    function stopWatch() {
      if (watchHandle === null) return;
      if (watchType === "native") {
        var nativeGps = getNativeGpsPlugin();
        if (nativeGps && typeof nativeGps.stopWatch === "function") {
          nativeGps.stopWatch().catch(function () {});
        }
        if (watchHandle && typeof watchHandle.remove === "function") {
          try { watchHandle.remove(); } catch (_e) {}
        }
      } else if (watchType === "capacitor") {
        var capGeo = getCapacitorGeolocation();
        if (capGeo && typeof capGeo.clearWatch === "function") {
          capGeo.clearWatch({ id: watchHandle }).catch(function () {});
        }
      } else if (watchType === "browser" && root.navigator && root.navigator.geolocation) {
        root.navigator.geolocation.clearWatch(watchHandle);
      }
      watchHandle = null;
      watchType = "";
    }

    function fitPrimaryRouteBounds() {
      var primary = routes[activeRouteIndex];
      if (!primary || !Array.isArray(primary.coords) || primary.coords.length < 2) return;
      var pad = { top: 104, right: 76, bottom: 205, left: 46 };
      var maxDistForAlt = Math.max(Number(primary.distance || 0) * 1.8, Number(primary.distance || 0) + 1500);
      var includedAltCount = 0;
      for (var ra = 0; ra < routes.length; ra++) {
        if (ra === activeRouteIndex) continue;
        var altRt = routes[ra];
        if (!altRt || !Array.isArray(altRt.coords) || altRt.coords.length < 2) continue;
        if (Number(altRt.distance || 0) <= maxDistForAlt) includedAltCount += 1;
      }
      lastCameraAction = {
        mode: "fitBounds",
        pitch: 0,
        maxZoom: 15.5,
        padding: pad,
        includesVehicle: Boolean(currentPos),
        includesAlts: includedAltCount > 0,
        center: currentPos ? [currentPos.lng, currentPos.lat] : null
      };
      if (!map || !root.maplibregl) {
        sync3dUi(false);
        syncCarMarkerVisual();
        return;
      }
      if (typeof map.stop === "function") {
        try { map.stop(); } catch (_e) {}
      }
      var bounds = new root.maplibregl.LngLatBounds(primary.coords[0], primary.coords[0]);
      for (var i = 1; i < primary.coords.length; i++) {
        bounds.extend(primary.coords[i]);
      }
      for (var rIdx = 0; rIdx < routes.length; rIdx++) {
        if (rIdx === activeRouteIndex) continue;
        var alt = routes[rIdx];
        if (!alt || !Array.isArray(alt.coords) || alt.coords.length < 2) continue;
        if (Number(alt.distance || 0) > maxDistForAlt) continue;
        for (var j = 0; j < alt.coords.length; j++) {
          bounds.extend(alt.coords[j]);
        }
      }
      if (currentPos && isFinite(currentPos.lat) && isFinite(currentPos.lng)) {
        bounds.extend([currentPos.lng, currentPos.lat]);
      }
      map.fitBounds(bounds, {
        padding: pad,
        maxZoom: 15.5,
        pitch: 0,
        bearing: 0,
        duration: 500
      });
      sync3dUi(false);
      syncCarMarkerVisual();
    }

    function recenterCameraAfterStop() {
      if (map && typeof map.stop === "function") {
        try { map.stop(); } catch (_e) {}
      }
      if (routes[activeRouteIndex] && Array.isArray(routes[activeRouteIndex].coords) && routes[activeRouteIndex].coords.length >= 2) {
        fitPrimaryRouteBounds();
        return;
      }
      if (currentPos && isFinite(currentPos.lat) && isFinite(currentPos.lng)) {
        lastCameraAction = {
          mode: "center",
          pitch: 0,
          includesVehicle: true,
          center: [currentPos.lng, currentPos.lat]
        };
        if (map) {
          try {
            map.easeTo({
              center: [currentPos.lng, currentPos.lat],
              zoom: 14.5,
              pitch: 0,
              bearing: 0,
              padding: { top: 0, bottom: 0, left: 0, right: 0 },
              duration: 450
            });
          } catch (_e) {}
        }
      }
      sync3dUi(false);
      syncCarMarkerVisual();
    }

    function renderRoutes(fitBounds) {
      syncRouteSources();
      if (fitBounds) fitPrimaryRouteBounds();
      updateRoutePanel();
    }

    function estimateRemainingMetrics() {
      var active = routes[activeRouteIndex];
      if (!active) return { dist: 0, dur: 0, badge: null, congestionLevel: "" };
      var liveState = {
        emaSpeedKmh: realSpeedEmaKmh,
        sustainedSlowSec: sustainedSlowSec,
        prevSmoothedDurS: smoothedRemDurSec,
        routeChanged: etaRouteResetFlag,
        isSimulation: simulationActive
      };
      if (!navigationActive || !activeRouteGeom || activeRouteGeom.totalDist <= 0) {
        return {
          dist: active.distance,
          dur: active.duration,
          badge: formatTrafficBadgeInfo(active, liveState),
          congestionLevel: ""
        };
      }
      var remDist = Math.max(0, activeRouteGeom.totalDist - progressAlongDist);
      if (arrived || remDist <= 15) {
        return {
          dist: 0,
          dur: 0,
          badge: formatTrafficBadgeInfo(active, liveState),
          congestionLevel: ""
        };
      }
      var ratio = remDist / Math.max(1, activeRouteGeom.totalDist);
      var baseRemDur = Number(active.duration || 0) * ratio;
      var dyn = computeDynamicEtaAndTraffic(active, remDist, baseRemDur, liveState);
      smoothedRemDurSec = dyn.durationS;
      etaRouteResetFlag = false;
      return {
        dist: remDist,
        dur: dyn.durationS,
        badge: dyn.badge,
        congestionLevel: dyn.congestionLevel
      };
    }

    function updateRoutePanel() {
      if (!el.routePanel) return;
      var active = routes[activeRouteIndex];
      if (!active || !destination) {
        el.routePanel.classList.add("hidden");
        syncFloatingOffsets(false);
        return;
      }
      var metrics = estimateRemainingMetrics();
      lastRemDist = metrics.dist;
      lastRemDur = metrics.dur;
      lastEtaStr = formatEtaClock(nowFn(), metrics.dur);
      var prevLiveCong = liveCongestionLevel;
      liveCongestionLevel = metrics.congestionLevel || "";
      if (prevLiveCong !== liveCongestionLevel) {
        syncRouteSources();
      }
      if (el.routeDuration) el.routeDuration.textContent = formatDurationFr(metrics.dur);
      if (el.routeDistance) el.routeDistance.textContent = formatDistanceFr(metrics.dist);
      if (el.routeEta) el.routeEta.textContent = lastEtaStr;
      if (el.routeDestLabel) el.routeDestLabel.textContent = destination.name;
      var panelLiveState = {
        emaSpeedKmh: realSpeedEmaKmh,
        sustainedSlowSec: sustainedSlowSec,
        isSimulation: simulationActive
      };
      var resolvedBadge = (metrics.badge && metrics.badge.text)
        ? metrics.badge
        : resolvePersistentTrafficBadge(active, panelLiveState, lastKnownTrafficBadge, navigationActive);
      if (resolvedBadge && resolvedBadge.text) {
        lastKnownTrafficBadge = resolvedBadge;
        trafficBadgeInfo = resolvedBadge;
      } else if (!navigationActive) {
        trafficBadgeInfo = null;
      }
      trafficDelaySec = (active.trafficDelay != null) ? Number(active.trafficDelay) : null;
      if (el.trafficBadge) {
        if (trafficBadgeInfo && trafficBadgeInfo.text) {
          el.trafficBadge.textContent = trafficBadgeInfo.text;
          el.trafficBadge.className = "map-traffic-badge is-" + trafficBadgeInfo.tone;
        } else if (navigationActive) {
          var fallbackBadge = (lastKnownTrafficBadge && lastKnownTrafficBadge.text)
            ? lastKnownTrafficBadge
            : { text: "Estimation", tone: "estimate" };
          lastKnownTrafficBadge = fallbackBadge;
          trafficBadgeInfo = fallbackBadge;
          el.trafficBadge.textContent = fallbackBadge.text;
          el.trafficBadge.className = "map-traffic-badge is-" + fallbackBadge.tone;
        } else {
          el.trafficBadge.textContent = "";
          el.trafficBadge.className = "map-traffic-badge hidden";
        }
      }
      if (el.routeAltHint) {
        var hasRealAlt = !navigationActive && routes.length > 1 && routes.some(function (r, idx) {
          return idx !== activeRouteIndex && Array.isArray(r.coords) && r.coords.length >= 2;
        });
        if (hasRealAlt) {
          el.routeAltHint.textContent = "Itinéraire " + (activeRouteIndex + 1) + "/" + routes.length + " • Touchez une route grise pour changer";
          el.routeAltHint.classList.remove("hidden");
        } else {
          el.routeAltHint.classList.add("hidden");
        }
      }
      if (el.btnStartNav) {
        var btnLabel = arrived ? "Terminer" : (navigationActive ? "Arrêter" : "Démarrer");
        el.btnStartNav.textContent = btnLabel;
        el.btnStartNav.classList.toggle("is-stop", navigationActive);
      }
      syncSimButton();
      el.routePanel.classList.remove("hidden");
      syncFloatingOffsets(true);
    }

    function updateNavBanner(actionText, distMeters, stepObj) {
      var safeText = String(actionText || "").trim();
      if (arrived && !safeText) safeText = "Vous êtes arrivé !";
      // Mise à jour atomique : ne jamais vider le bandeau pendant une transition d'étape
      if (navigationActive && !arrived && !safeText && lastBannerAction) {
        safeText = lastBannerAction;
      }
      var man = (stepObj && stepObj.maneuver) || {};
      var iconSvg = (man && man.type) ? getManeuverIconSvg(man.type, man.modifier) : (lastBannerIconSvg || getManeuverIconSvg("turn", "straight"));
      var displayDist = distMeters;
      if (navigationActive && !arrived && (displayDist == null || !isFinite(Number(displayDist)) || Number(displayDist) <= 0)) {
        if (lastRemDist > 0) displayDist = lastRemDist;
      }
      lastStepDist = displayDist != null ? Number(displayDist) : null;
      lastBannerAction = safeText;
      lastBannerIconSvg = iconSvg;
      if (!el.navBanner) return;
      if (!navigationActive) {
        el.navBanner.classList.remove("is-arrived");
        el.navBanner.classList.add("hidden");
        return;
      }
      el.navBanner.classList.toggle("is-arrived", Boolean(arrived));
      if (el.navStepDist) {
        var showDist = !arrived && displayDist != null && isFinite(Number(displayDist)) && Number(displayDist) > 0;
        el.navStepDist.textContent = showDist ? formatDistanceFr(Math.max(10, Number(displayDist))) : "";
        el.navStepDist.classList.toggle("hidden", !showDist);
      }
      if (el.navInstruction && safeText) el.navInstruction.textContent = safeText;
      if (el.navBannerIcon && iconSvg) el.navBannerIcon.innerHTML = iconSvg;
      el.navBanner.classList.remove("hidden");
    }

    function skipMicroInitialSteps() {
      var active = routes[activeRouteIndex];
      if (!active || !Array.isArray(active.steps) || active.steps.length < 3 || !activeRouteGeom) return;
      var steps = active.steps;
      while (currentStepIndex + 2 < steps.length) {
        var nextIdx = currentStepIndex + 1;
        var nextMan = (steps[nextIdx] && steps[nextIdx].maneuver) || {};
        if (String(nextMan.type || "").toLowerCase() === "arrive") break;
        var alongNext = activeRouteGeom.stepAlongDist[nextIdx];
        var prevStepDist = Number((steps[currentStepIndex] && steps[currentStepIndex].distance) || 0);
        if ((isFinite(alongNext) && alongNext <= 15) || prevStepDist <= 15) {
          currentStepIndex = nextIdx;
        } else {
          break;
        }
      }
    }

    function triggerReroute() {
      if (simulationActive || !destination || !currentPos) return;
      var nowMs = nowFn();
      if (nowMs - lastRerouteMs < REROUTE_COOLDOWN_MS) return;
      if (cameraState === CAMERA_STATE_AUTO_OVERVIEW_2D) {
        returnToFollow3D("reroute");
      }
      if (rerouteAbortCtrl && typeof rerouteAbortCtrl.abort === "function") {
        try { rerouteAbortCtrl.abort(); } catch (_e) {}
      }
      rerouteAbortCtrl = typeof AbortController === "function" ? new AbortController() : null;
      lastRerouteMs = nowMs;
      rerouting = true;
      rerouteCount += 1;
      consecutiveOffRoute = 0;
      consecutiveStepGrow = 0;
      showStatus("Recalcul de l'itinéraire…", false);
      speakFr("Recalcul de l'itinéraire");

      var myCtrl = rerouteAbortCtrl;
      var bearingOpt = lastReliableHeading !== null ? lastReliableHeading : undefined;
      fetchHybridRoutes(currentPos, destination, {
        fetchFn: fetchFn,
        bearing: bearingOpt,
        signal: myCtrl ? myCtrl.signal : undefined,
        trafficServerUrl: trafficServerUrl,
        trafficTimeoutMs: trafficTimeoutMs,
        authToken: getAuthToken(),
        deviceId: getDeviceId()
      })
        .then(function (res) {
          if (myCtrl && rerouteAbortCtrl !== myCtrl) return;
          if (!res || !Array.isArray(res.routes) || res.routes.length === 0 || res.routes[0].coords.length < 2) {
            throw new Error("Itinéraire vide");
          }
          // Remplacement atomique : l'ancien tracé reste affiché jusqu'à validation
          rerouting = false;
          rerouteAbortCtrl = null;
          routes = res.routes;
          trafficProvider = res.provider || "osrm";
          setActiveRouteIndex(0);
          showStatus("", false);
          renderRoutes(false);
          updateNavigationProgress();
          evaluateAndShowAltBanner();
        })
        .catch(function (err) {
          if (myCtrl && rerouteAbortCtrl !== myCtrl) return;
          rerouting = false;
          rerouteAbortCtrl = null;
          if (err && err.name === "AbortError") return;
          showStatus("Hors itinéraire : connexion requise pour recalculer.", true);
        });
    }

    function updateNavigationProgress() {
      var active = routes[activeRouteIndex];
      if (!active || !currentPos) return;
      if (!activeRouteGeom) activeRouteGeom = prepareRouteGeometry(active);

      var isReliableFix = !isFinite(currentPos.accuracy) || currentPos.accuracy <= MAX_RELIABLE_ACCURACY_M;
      var effectiveSnapDist = Math.max(OFF_ROUTE_DIST_METERS, Math.min(50, (isFinite(currentPos.accuracy) ? currentPos.accuracy : 20) * 1.15));
      var proj = projectOntoPolyline(currentPos.lat, currentPos.lng, activeRouteGeom, progressAlongDist);
      lastProj = proj;
      var headingForMatch = lastReliableHeading !== null
        ? lastReliableHeading
        : (isFinite(currentPos.heading) && currentPos.heading >= 0 ? currentPos.heading : null);
      var routeMatch = evaluateHighwayMapMatch(proj, headingForMatch, currentPos.speed, effectiveSnapDist);

      if (routeMatch.locked && proj.alongDist >= progressAlongDist && (proj.alongDist - progressAlongDist) <= 450) {
        progressAlongDist = proj.alongDist;
        var split = splitPolylineAtProgress(activeRouteGeom.coords, proj.segIdx, proj.projLng, proj.projLat);
        traversedCoords = split.traversed;
        remainingCoords = split.remaining;
        syncRouteSources();
      }

      if (isReliableFix && !simulationActive) {
        if (!routeMatch.locked) {
          if (consecutiveOffRoute === 0 || offRouteSinceMs <= 0) offRouteSinceMs = nowFn();
          consecutiveOffRoute += 1;
        } else {
          consecutiveOffRoute = 0;
          consecutiveStepGrow = 0;
          offRouteSinceMs = 0;
        }
      }

      var remTotalDist = Math.max(0, activeRouteGeom.totalDist - progressAlongDist);
      var crowFliesDestM = (destination && isFinite(Number(destination.lat)) && isFinite(Number(destination.lng)))
        ? haversineMeters(currentPos.lat, currentPos.lng, Number(destination.lat), Number(destination.lng))
        : Infinity;
      var arrivedLabel = (destination && destination.name)
        ? ("Vous êtes arrivé à " + destination.name)
        : "Vous êtes arrivé !";
      if (arrived || remTotalDist <= 15 || (navigationActive && !simulationActive && isReliableFix && crowFliesDestM <= ARRIVAL_CROW_FLIES_RADIUS_M)) {
        arrived = true;
        progressAlongDist = activeRouteGeom.totalDist;
        lastRemDist = 0;
        lastRemDur = 0;
        if (simTimer) {
          clearInterval(simTimer);
          simTimer = null;
        }
        hideTurnMarker();
        updateSpeedBadge(0);
        updateNavBanner(arrivedLabel, 0, { maneuver: { type: "arrive" } });
        if (lastSpokenKey !== "arrived") {
          lastSpokenKey = "arrived";
          speakFr(arrivedLabel);
        }
        updateRoutePanel();
        return;
      }

      var steps = Array.isArray(active.steps) ? active.steps : [];
      if (steps.length === 0) {
        hideTurnMarker();
        updateNavBanner(remTotalDist <= 15 ? "Vous êtes arrivé !" : "Suivez l'itinéraire tracé sur la carte", remTotalDist, { maneuver: { type: "turn", modifier: "straight" } });
        updateRoutePanel();
        if (isReliableFix && !simulationActive && consecutiveOffRoute >= OFF_ROUTE_MIN_FIXES && offRouteSinceMs > 0 && (nowFn() - offRouteSinceMs) >= OFF_ROUTE_MIN_DURATION_MS) triggerReroute();
        return;
      }

      while (currentStepIndex < steps.length - 1) {
        var nextIdx = currentStepIndex + 1;
        var stepAlong = activeRouteGeom.stepAlongDist[nextIdx];
        var nextMan = steps[nextIdx].maneuver;
        var nextType = String((nextMan && nextMan.type) || "").toLowerCase();
        if (nextType === "arrive") break;
        var passAlong = (activeRouteGeom.stepPassAlong && isFinite(activeRouteGeom.stepPassAlong[nextIdx]))
          ? activeRouteGeom.stepPassAlong[nextIdx]
          : (stepAlong + 8);
        var exitInfo = activeRouteGeom.stepExitInfo && activeRouteGeom.stepExitInfo[nextIdx];
        var fastRbExit = false;
        if ((nextType === "roundabout" || nextType === "rotary") && exitInfo && isFinite(exitInfo.inflectionAlong)) {
          var brgDiff = Math.abs(computeRelativeCarAngle(proj.segBearing, exitInfo.exitBearing));
          if (progressAlongDist >= exitInfo.inflectionAlong + 10 && brgDiff <= 15) {
            fastRbExit = true;
          }
        }
        if (progressAlongDist >= passAlong || fastRbExit) {
          currentStepIndex = nextIdx;
          minStepDistSeen = Infinity;
          consecutiveStepGrow = 0;
          lastSpokenKey = "";
        } else {
          break;
        }
      }
      var curStepObj = steps[currentStepIndex];
      var freshStepRoad = cleanStreetNameFr(curStepObj && curStepObj.name, "");
      if (freshStepRoad) lastMainRoadName = freshStepRoad;
      updateLocationPill(currentPos.lat, currentPos.lng, freshStepRoad || lastMainRoadName);

      var upcomingIdx = Math.min(currentStepIndex + 1, steps.length - 1);
      var upcoming = steps[upcomingIdx];
      var uAlong = activeRouteGeom.stepAlongDist[upcomingIdx];
      var uPassAlong = (activeRouteGeom.stepPassAlong && isFinite(activeRouteGeom.stepPassAlong[upcomingIdx]))
        ? activeRouteGeom.stepPassAlong[upcomingIdx]
        : (isFinite(uAlong) ? uAlong + 8 : remTotalDist);
      var uLoc = upcoming.maneuver && upcoming.maneuver.location;
      var distAlongToStep = isFinite(uAlong)
        ? Math.max(0, uAlong - progressAlongDist)
        : (uLoc ? haversineMeters(currentPos.lat, currentPos.lng, uLoc[1], uLoc[0]) : 0);

      // Unifier exactement la distance bandeau/panneau sur le dernier segment jusqu'à l'épingle
      var uType = String((upcoming.maneuver && upcoming.maneuver.type) || "").toLowerCase();
      var isUpcomingArrive = uType === "arrive";
      var isUpcomingRoundabout = uType === "roundabout" || uType === "rotary" || uType === "exit roundabout" || uType === "exit rotary";
      if (isUpcomingRoundabout && upcoming.maneuver && Number(upcoming.maneuver.exit) > 0) {
        activeRoundaboutExit = Number(upcoming.maneuver.exit);
      } else if (!isUpcomingRoundabout) {
        activeRoundaboutExit = 0;
      }
      if (isUpcomingArrive) {
        distAlongToStep = remTotalDist;
      }

      // Dans un rond-point engagé, conserver une distance continue monotone sans jamais remonter ni afficher 0/vide
      var displayStepDist = distAlongToStep;
      if (isUpcomingRoundabout && isFinite(uAlong) && progressAlongDist >= uAlong && progressAlongDist < uPassAlong) {
        var remRbExit = Math.max(10, Math.round(uPassAlong - progressAlongDist));
        displayStepDist = (lastStepDist != null && isFinite(lastStepDist) && lastStepDist > 0)
          ? Math.min(lastStepDist, remRbExit)
          : remRbExit;
      } else if (!isUpcomingArrive && displayStepDist <= 0 && remTotalDist > 15) {
        displayStepDist = (lastStepDist != null && isFinite(lastStepDist) && lastStepDist > 0)
          ? Math.min(lastStepDist, Math.round(remTotalDist))
          : Math.max(10, Math.round(remTotalDist));
      }

      var checkStepDist = (!routeMatch.locked && uLoc)
        ? haversineMeters(currentPos.lat, currentPos.lng, uLoc[1], uLoc[0])
        : distAlongToStep;

      if (isReliableFix && !simulationActive) {
        if (checkStepDist < minStepDistSeen) {
          minStepDistSeen = checkStepDist;
          consecutiveStepGrow = 0;
        } else if (checkStepDist > minStepDistSeen + STEP_GROW_THRESHOLD_METERS) {
          consecutiveStepGrow += 1;
        } else {
          consecutiveStepGrow = 0;
        }
      }

      if (isUpcomingArrive && distAlongToStep <= 15) {
        arrived = true;
        progressAlongDist = activeRouteGeom.totalDist;
        lastRemDist = 0;
        lastRemDur = 0;
        if (simTimer) {
          clearInterval(simTimer);
          simTimer = null;
        }
        hideTurnMarker();
        updateSpeedBadge(0);
        updateNavBanner("Vous êtes arrivé !", 0, { maneuver: { type: "arrive" } });
        if (lastSpokenKey !== "arrived") {
          lastSpokenKey = "arrived";
          speakFr("Vous êtes arrivé à destination");
        }
        updateRoutePanel();
        return;
      }

      // Masquer le marqueur rond-point dès qu'il est dépassé par le véhicule
      if (isUpcomingRoundabout && isFinite(uAlong) && progressAlongDist > uAlong + 8) {
        hideTurnMarker();
      } else {
        syncTurnMarker(upcoming, displayStepDist);
      }
      var conciseAction = resolveBannerStepAction(
        curStepObj,
        upcoming,
        displayStepDist,
        lastMainRoadName,
        activeRoundaboutExit,
        activeRouteGeom,
        upcomingIdx
      );
      var spokenInstruction = buildStepInstructionFr(upcoming, displayStepDist);
      var isParasiticTurn = isParasiticSameStreetTurn(curStepObj, upcoming, activeRouteGeom, upcomingIdx, lastMainRoadName);
      var bannerStepObj = ((isUpcomingArrive && displayStepDist > 15) || isParasiticTurn)
        ? { maneuver: { type: "turn", modifier: "straight" } }
        : upcoming;
      updateNavBanner(conciseAction, displayStepDist, bannerStepObj);

      if (distAlongToStep <= 55 && lastSpokenKey !== upcomingIdx + "_50") {
        lastSpokenKey = upcomingIdx + "_50";
        speakFr(conciseAction);
      } else if (distAlongToStep <= 260 && distAlongToStep > 100 && lastSpokenKey !== upcomingIdx + "_250") {
        lastSpokenKey = upcomingIdx + "_250";
        speakFr(spokenInstruction);
      }

      updateRoutePanel();

      // Sécurité anti-distraction & déclencheur auto sur longue ligne droite
      if (cameraState === CAMERA_STATE_AUTO_OVERVIEW_2D) {
        var isNearSafetyRisk =
          displayStepDist <= OVERVIEW_CANCEL_STEP_DIST_M ||
          (isUpcomingRoundabout && displayStepDist <= 600) ||
          remTotalDist < OVERVIEW_CANCEL_REM_DIST_M ||
          rerouting;
        if (isNearSafetyRisk && overviewReason !== "startup") {
          returnToFollow3D("safety");
        } else if (isUpcomingRoundabout && displayStepDist <= OVERVIEW_CANCEL_STEP_DIST_M) {
          returnToFollow3D("safety");
        } else if (remTotalDist < OVERVIEW_CANCEL_REM_DIST_M) {
          returnToFollow3D("safety");
        }
      } else if (
        cameraState === CAMERA_STATE_FOLLOW_3D &&
        isAutoOverviewEnabled() &&
        !arrived &&
        !rerouting
      ) {
        var straightInterval = simulationActive ? autoOverviewSimIntervalMs : autoOverviewRealIntervalMs;
        var uModLow = String((upcoming.maneuver && upcoming.maneuver.modifier) || "").toLowerCase();
        var isSharpTurnAhead = (uModLow === "left" || uModLow === "right" || uModLow === "sharp left" || uModLow === "sharp right" || uModLow === "uturn") && displayStepDist <= OVERVIEW_TRIGGER_STEP_DIST_M;
        if (
          (nowFn() - lastAutoOverviewEndMs) >= straightInterval &&
          distAlongToStep > OVERVIEW_TRIGGER_STEP_DIST_M &&
          displayStepDist > OVERVIEW_TRIGGER_STEP_DIST_M &&
          remTotalDist > OVERVIEW_TRIGGER_REM_DIST_M &&
          !isUpcomingRoundabout &&
          !isSharpTurnAhead
        ) {
          enterOverview2D(CAMERA_STATE_AUTO_OVERVIEW_2D, {
            durationMs: straightOverviewDurationMs,
            scope: "ahead",
            reason: "straight"
          });
        }
      }

      var offRouteSustained = (
        consecutiveOffRoute >= OFF_ROUTE_MIN_FIXES &&
        offRouteSinceMs > 0 &&
        (nowFn() - offRouteSinceMs) >= OFF_ROUTE_MIN_DURATION_MS
      );
      var stepGrowSustained = (
        consecutiveStepGrow >= OFF_ROUTE_MIN_FIXES &&
        proj.perpDist > OFF_ROUTE_DIST_METERS &&
        offRouteSinceMs > 0 &&
        (nowFn() - offRouteSinceMs) >= OFF_ROUTE_MIN_DURATION_MS
      );
      if (isReliableFix && !simulationActive && (offRouteSustained || stepGrowSustained)) {
        triggerReroute();
      }
    }

    function selectRoute(idx) {
      if (idx < 0 || idx >= routes.length) return;
      setActiveRouteIndex(idx);
      renderRoutes(false);
      if (navigationActive) updateNavigationProgress();
    }

    function toggle3D(forceVal) {
      var curActive = (map && typeof map.getPitch === "function") ? map.getPitch() > 10 : actual3dActive;
      is3DMode = typeof forceVal === "boolean" ? forceVal : !curActive;
      sync3dUi(is3DMode);
      if (map) {
        try {
          var targetCenter = currentPos ? [currentPos.lng, currentPos.lat] : undefined;
          var opts3d = {
            pitch: is3DMode ? 60 : 0,
            duration: 500
          };
          if (is3DMode) {
            opts3d.zoom = Math.max(map.getZoom(), 16.5);
          }
          if (driveMode && targetCenter) {
            opts3d.center = targetCenter;
            opts3d.padding = getDriveCameraPadding();
          }
          map.easeTo(opts3d);
        } catch (_e) {}
      }
    }

    function restoreMarkerAfterSim() {
      var restorePt = preSimPos || simStartPos;
      if (!restorePt) return;
      cancelMarkerInterp();
      var rLat = Number(restorePt.lat);
      var rLng = Number(restorePt.lng);
      var rBrg = isFinite(Number(restorePt.bearing)) ? Number(restorePt.bearing) : (isFinite(Number(restorePt.heading)) ? Number(restorePt.heading) : 0);
      if (!isFinite(rLat) || !isFinite(rLng)) return;
      currentPos = {
        lat: rLat,
        lng: rLng,
        accuracy: isFinite(Number(restorePt.accuracy)) ? Number(restorePt.accuracy) : 10,
        speed: 0,
        heading: rBrg
      };
      renderedPos = { lat: rLat, lng: rLng };
      smoothedBearing = rBrg;
      vehicleHeading = rBrg;
      cameraBearing = rBrg;
      lastCarRelAngle = 0;
      if (map && root.maplibregl) {
        applyRenderedMarker(rLat, rLng, rBrg);
      }
      preSimPos = null;
      simStartPos = null;
    }

    function startNavigation() {
      var active = routes[activeRouteIndex];
      if (!active || !destination) return;
      var st = getLicenseStatus();
      if (!st || !st.is_pro) {
        onRequirePro("La navigation GPS et les itinéraires trafic avancés sont réservés à l'essai gratuit et à NetDrop Pro. La carte de base et la recherche restent accessibles.");
        return;
      }
      navigationActive = true;
      arrived = false;
      setActiveRouteIndex(activeRouteIndex);
      skipMicroInitialSteps();
      lastAutoOverviewEndMs = nowFn();
      lastAutoAltOverviewKey = "";
      driveMode = true;
      updateDriveButton();
      syncFullscreenNavUi();
      setKeepScreenAwake(true, wakeLockRef);
      if (!simulationActive) startWatch();
      if (isAutoOverviewEnabled() && startupOverviewDurationMs > 0) {
        enterOverview2D(CAMERA_STATE_AUTO_OVERVIEW_2D, {
          durationMs: startupOverviewDurationMs,
          scope: "full",
          reason: "startup"
        });
      } else {
        cameraState = CAMERA_STATE_FOLLOW_3D;
        sync3dUi(is3DMode);
        syncOverviewUi();
        if (currentPos && map) {
          programmaticMoveUntilMs = nowFn() + 700;
          map.easeTo({
            center: [currentPos.lng, currentPos.lat],
            zoom: is3DMode ? 17 : 16.5,
            pitch: is3DMode ? 60 : 0,
            bearing: cameraBearing,
            padding: getDriveCameraPadding(),
            duration: 600
          });
        }
      }
      syncRouteSources();
      var stepsList = Array.isArray(active.steps) ? active.steps : [];
      var introIdx = Math.min(currentStepIndex + 1, Math.max(0, stepsList.length - 1));
      var firstStep = stepsList.length > 0 ? stepsList[introIdx] : null;
      var remTotalInit = activeRouteGeom ? Math.max(0, activeRouteGeom.totalDist - progressAlongDist) : Number(active.distance || 0);
      var isFirstArrive = Boolean(firstStep && firstStep.maneuver && firstStep.maneuver.type === "arrive");
      var firstDist = isFirstArrive
        ? remTotalInit
        : (activeRouteGeom && isFinite(activeRouteGeom.stepAlongDist[introIdx])
          ? Math.max(0, activeRouteGeom.stepAlongDist[introIdx] - progressAlongDist)
          : (stepsList[currentStepIndex] ? Number(stepsList[currentStepIndex].distance || 0) : remTotalInit));
      var introAction = firstStep ? resolveBannerStepAction(stepsList[currentStepIndex], firstStep, firstDist, lastMainRoadName) : "Guidage démarré";
      var introSpoken = firstStep ? buildStepInstructionFr(firstStep, firstDist || 0) : "Guidage démarré";
      var introBannerStep = (isFirstArrive && firstDist !== null && firstDist > 15)
        ? { maneuver: { type: "turn", modifier: "straight" } }
        : firstStep;
      syncTurnMarker(firstStep, firstDist || 0);
      updateNavBanner(introAction, firstDist, introBannerStep);
      if (currentPos) {
        updateLocationPill(currentPos.lat, currentPos.lng, (stepsList[currentStepIndex] && stepsList[currentStepIndex].name) || lastMainRoadName);
      }
      updateSpeedBadge(currentPos ? currentPos.speed : 0);
      speakFr("Guidage démarré. " + introSpoken);
      updateRoutePanel();
      if (etaRefreshTimer) clearInterval(etaRefreshTimer);
      etaRefreshTimer = setInterval(function () {
        if (navigationActive) updateRoutePanel();
      }, 30000);
      stopLiveTrafficTimers();
      if (!simulationActive) {
        liveTrafficTimer = setInterval(function () {
          if (navigationActive && !simulationActive) refreshLiveEtaAndTraffic();
        }, liveRefreshMs);
        speedTimer = setInterval(function () {
          if (navigationActive && !simulationActive) maybeSendAnonymousSpeed();
        }, speedIntervalMs);
      }
    }

    function stopSimulation(resumeRealGps) {
      clearOverviewTimers();
      if (simTimer) {
        clearInterval(simTimer);
        simTimer = null;
      }
      var wasSim = simulationActive || Boolean(preSimPos || simStartPos);
      simulationActive = false;
      syncSimButton();
      if (resumeRealGps && wasSim) {
        restoreMarkerAfterSim();
        recenterCameraAfterStop();
        startWatch();
        onToast("Simulation arrêtée — retour au GPS");
      }
    }

    function startSimulation() {
      var active = routes[activeRouteIndex];
      if (!active || !destination) {
        onToast("Choisissez d'abord une destination.");
        return;
      }
      var st = getLicenseStatus();
      if (!st || !st.is_pro) {
        onRequirePro("La simulation d'itinéraire est réservée à l'essai gratuit et à NetDrop Pro.");
        return;
      }
      if (!activeRouteGeom) activeRouteGeom = prepareRouteGeometry(active);
      if (!activeRouteGeom || activeRouteGeom.totalDist <= 0) return;

      stopWatch();
      stopLiveTrafficTimers();
      setReportSheetOpen(false);
      hideVotePrompt();
      preSimPos = currentPos ? Object.assign({}, currentPos) : null;
      simStartPos = samplePointAtDistance(activeRouteGeom, 0);
      arrived = false;
      simulationActive = true;
      simDistMeters = 0;
      simCurrentSpeedMps = 14.7;
      is3DMode = true;
      sync3dUi(true);
      syncSimButton();
      realSpeedEmaKmh = null;
      sustainedSlowSec = 0;
      lastSpeedSampleMs = 0;
      smoothedRemDurSec = null;
      etaRouteResetFlag = true;
      liveCongestionLevel = "";
      activeRoundaboutExit = 0;
      offRouteSinceMs = 0;
      startNavigation();
      updateWeakGpsBadge(5);

      var firstPt = samplePointAtDistance(activeRouteGeom, 0);
      if (firstPt) {
        prevValidFix = { lat: firstPt.lat, lng: firstPt.lng, accuracy: 5 };
        smoothedBearing = firstPt.bearing;
        vehicleHeading = firstPt.bearing;
        cameraBearing = firstPt.bearing;
        updateUserPosition({
          latitude: firstPt.lat,
          longitude: firstPt.lng,
          accuracy: 5,
          speed: simCurrentSpeedMps,
          heading: firstPt.bearing
        });
      }

      if (simTimer) clearInterval(simTimer);
      simTimer = setInterval(function () {
        if (!simulationActive || !activeRouteGeom) {
          stopSimulation(false);
          return;
        }
        var targetMps = computeSimSpeedMps(activeRouteGeom, simDistMeters, active.steps);
        simCurrentSpeedMps += (targetMps - simCurrentSpeedMps) * 0.35;
        simDistMeters += Math.max(0.4, simCurrentSpeedMps * (SIM_TICK_MS / 1000));
        if (simDistMeters >= activeRouteGeom.totalDist) {
          simDistMeters = activeRouteGeom.totalDist;
          arrived = true;
          progressAlongDist = activeRouteGeom.totalDist;
          var endPt = samplePointAtDistance(activeRouteGeom, simDistMeters);
          if (endPt) {
            updateUserPosition({
              latitude: endPt.lat,
              longitude: endPt.lng,
              accuracy: 5,
              speed: 0,
              heading: endPt.bearing
            });
          }
          if (simTimer) {
            clearInterval(simTimer);
            simTimer = null;
          }
          hideTurnMarker();
          updateSpeedBadge(0);
          updateNavBanner("Vous êtes arrivé !", 0, { maneuver: { type: "arrive" } });
          updateRoutePanel();
          return;
        }
        var pt = samplePointAtDistance(activeRouteGeom, simDistMeters);
        if (pt) {
          updateUserPosition({
            latitude: pt.lat,
            longitude: pt.lng,
            accuracy: 5,
            speed: simCurrentSpeedMps,
            heading: pt.bearing
          });
        }
      }, SIM_TICK_MS);
    }

    function stopNavigation() {
      clearOverviewTimers();
      cameraState = CAMERA_STATE_FOLLOW_3D;
      overviewReason = "";
      syncOverviewUi();
      var wasSim = simulationActive || Boolean(preSimPos || simStartPos);
      stopSimulation(false);
      navigationActive = false;
      arrived = false;
      driveMode = false;
      updateDriveButton();
      updateSpeedBadge(0);
      setKeepScreenAwake(false, wakeLockRef);
      if (rerouteAbortCtrl && typeof rerouteAbortCtrl.abort === "function") {
        try { rerouteAbortCtrl.abort(); } catch (_e) {}
      }
      rerouteAbortCtrl = null;
      rerouting = false;
      realSpeedEmaKmh = null;
      sustainedSlowSec = 0;
      lastSpeedSampleMs = 0;
      smoothedRemDurSec = null;
      etaRouteResetFlag = true;
      liveCongestionLevel = "";
      activeRoundaboutExit = 0;
      offRouteSinceMs = 0;
      hideTurnMarker();
      if (wasSim) {
        restoreMarkerAfterSim();
      }
      recenterCameraAfterStop();
      if (etaRefreshTimer) {
        clearInterval(etaRefreshTimer);
        etaRefreshTimer = null;
      }
      stopLiveTrafficTimers();
      hideVotePrompt();
      setReportSheetOpen(false);
      locationPillText = "";
      if (el.locationPill) el.locationPill.classList.add("hidden");
      if (synth) {
        try { synth.cancel(); } catch (_e) {}
      }
      traversedCoords = [];
      remainingCoords = routes[activeRouteIndex] ? routes[activeRouteIndex].coords.slice() : [];
      syncRouteSources();
      syncFullscreenNavUi();
      updateNavBanner("", null, null);
      updateRoutePanel();
      if (wasSim) startWatch();
      applyLicenseState();
    }

    var searchBlurTimer = null;

    function setSearchFocusedUi(focused) {
      if (typeof document === "undefined" || !document.body || !document.body.classList) return;
      document.body.classList.toggle("map-search-focused", Boolean(focused));
    }

    function clearSearchResults() {
      if (!el.searchResults) return;
      el.searchResults.innerHTML = "";
      el.searchResults.classList.add("hidden");
    }

    function renderSearchLoading() {
      if (!el.searchResults) return;
      el.searchResults.innerHTML = "";
      var loading = document.createElement("div");
      loading.className = "map-search-empty";
      loading.textContent = "Recherche en cours…";
      el.searchResults.appendChild(loading);
      el.searchResults.classList.remove("hidden");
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
      stopSimulation(false);
      destination = { name: item.name, subtitle: item.subtitle || "", lat: item.lat, lng: item.lng };
      if (el.searchInput) {
        el.searchInput.value = item.name;
        if (typeof el.searchInput.blur === "function") el.searchInput.blur();
      }
      if (el.btnSearchClear) el.btnSearchClear.classList.remove("hidden");
      clearSearchResults();
      setSearchFocusedUi(false);
      ensureMapInitialized();
      syncDestMarker();
      showStatus("Calcul de l'itinéraire…", false);
      var originPromise = currentPos ? Promise.resolve(currentPos) : locateUser(false);
      originPromise.then(function (orig) {
        var startPt = orig || DEFAULT_CENTER;
        if (!orig) {
          onToast("Position GPS indisponible : départ estimé depuis Libreville.");
        }
        var bearingOpt = lastReliableHeading !== null ? lastReliableHeading : undefined;
        return fetchHybridRoutes(startPt, destination, {
          fetchFn: fetchFn,
          bearing: bearingOpt,
          trafficServerUrl: trafficServerUrl,
          trafficTimeoutMs: trafficTimeoutMs,
          authToken: getAuthToken(),
          deviceId: getDeviceId()
        }).then(function (res) {
          res._startPt = startPt;
          res._bearingOpt = bearingOpt;
          return res;
        });
      }).then(function (res) {
        routes = res.routes;
        trafficProvider = res.provider || "osrm";
        dismissedAltKey = "";
        setActiveRouteIndex(0);
        showStatus("", false);
        renderRoutes(true);
        evaluateAndShowAltBanner();
        refreshTrafficOverlays();
        if (res.fallbackReason === "traffic_active_elsewhere") {
          var lockMsg = res.fallbackMessage || "Le trafic en direct est déjà actif sur un autre appareil lié à votre compte.";
          showStatus(lockMsg, true);
          onToast(lockMsg);
        } else if (res.provider === "osrm" && res.fallbackReason === "timeout") {
          scheduleBackgroundTrafficUpgrade(res._startPt, destination, res._bearingOpt);
        }
      }).catch(function (err) {
        showStatus((err && err.message) || "Impossible de calculer l'itinéraire (vérifiez la connexion).", true);
      });
    }

    function clearDestination() {
      stopNavigation();
      destination = null;
      routes = [];
      activeRouteGeom = null;
      traversedCoords = [];
      remainingCoords = [];
      activeRouteIndex = 0;
      trafficLightsCount = 0;
      trafficProvider = "osrm";
      trafficDelaySec = null;
      trafficBadgeInfo = { text: DEFAULT_TRAFFIC_STATUS.text, tone: DEFAULT_TRAFFIC_STATUS.tone };
      lastKnownTrafficBadge = { text: DEFAULT_TRAFFIC_STATUS.text, tone: DEFAULT_TRAFFIC_STATUS.tone };
      altRouteSuggestion = null;
      dismissedAltKey = "";
      renderAltRouteBanner();
      hideTurnMarker();
      if (map && mapReady) {
        var tlSrc = map.getSource(SRC_TRAFFIC_LIGHTS);
        if (tlSrc) tlSrc.setData(emptyFeatureCollection());
      }
      syncRouteSources();
      syncDestMarker();
      if (el.searchInput) el.searchInput.value = "";
      if (el.btnSearchClear) el.btnSearchClear.classList.add("hidden");
      clearSearchResults();
      setSearchFocusedUi(false);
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
      var inLbvBias = isWithinLibrevilleZone(bias.lat, bias.lng);
      var localInstant = (inLbvBias && !queryMentionsForeignCountry(q))
        ? searchLocalLibrevillePlaces(q, 6).map(function (m) {
            return Object.assign({ countryCode: "ga" }, m);
          })
        : [];
      if (localInstant.length > 0) {
        renderSearchResults(localInstant);
      } else {
        renderSearchLoading();
      }
      searchDestinations(q, {
        lat: bias.lat,
        lng: bias.lng,
        fetchFn: fetchFn,
        limit: 6,
        searchTimeoutMs: cfg.searchTimeoutMs,
        nominatimTimeoutMs: cfg.nominatimTimeoutMs
      })
        .then(function (items) {
          if (mySeq !== searchSeq) return;
          if (Array.isArray(items) && items.length > 0) {
            renderSearchResults(items);
          } else if (localInstant.length === 0) {
            renderSearchResults([]);
          }
        })
        .catch(function () {
          if (mySeq !== searchSeq) return;
          if (localInstant.length === 0) {
            clearSearchResults();
            showStatus("Recherche impossible : vérifiez votre connexion internet.", true);
          }
        });
    }

    function bindEvents() {
      if (el.searchInput) {
        el.searchInput.addEventListener("focus", function () {
          if (searchBlurTimer) {
            clearTimeout(searchBlurTimer);
            searchBlurTimer = null;
          }
          setSearchFocusedUi(true);
          var val = String(el.searchInput.value || "").trim();
          if (val.length >= 2 && el.searchResults && el.searchResults.classList.contains("hidden")) {
            runSearch(val);
          }
        });
        el.searchInput.addEventListener("blur", function () {
          if (searchBlurTimer) clearTimeout(searchBlurTimer);
          searchBlurTimer = setTimeout(function () {
            searchBlurTimer = null;
            var activeEl = typeof document !== "undefined" ? document.activeElement : null;
            var resultsHidden = !el.searchResults || el.searchResults.classList.contains("hidden");
            if (activeEl !== el.searchInput && resultsHidden) {
              setSearchFocusedUi(false);
            }
          }, 180);
        });
        el.searchInput.addEventListener("input", function () {
          var val = el.searchInput.value;
          if (el.btnSearchClear) el.btnSearchClear.classList.toggle("hidden", !val.trim());
          if (searchTimer) clearTimeout(searchTimer);
          searchTimer = setTimeout(function () { runSearch(val); }, 220);
        });
        el.searchInput.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter") {
            ev.preventDefault();
            if (searchTimer) clearTimeout(searchTimer);
            runSearch(el.searchInput.value);
          }
        });
      }
      if (el.canvas) {
        var dismissSearchFromMap = function () {
          if (el.searchResults && !el.searchResults.classList.contains("hidden")) {
            clearSearchResults();
            if (el.searchInput && typeof el.searchInput.blur === "function") el.searchInput.blur();
            setSearchFocusedUi(false);
          }
        };
        el.canvas.addEventListener("pointerdown", dismissSearchFromMap);
      }
      if (el.btnSearchClear) {
        el.btnSearchClear.addEventListener("click", clearDestination);
      }
      if (el.btnLocRefuse) {
        el.btnLocRefuse.addEventListener("click", function () {
          setLocationPromptDismissed(true);
          showLocationModal(false);
        });
      }
      if (el.btnLocOk) {
        el.btnLocOk.addEventListener("click", function () {
          handleLocationModalOk();
        });
      }
      if (el.btnLocate) {
        el.btnLocate.addEventListener("click", function () {
          if (navigationActive) {
            setKeepScreenAwake(true, wakeLockRef);
            returnToFollow3D("recenter");
            return;
          }
          checkLocationPermissionGranted().then(function (st) {
            if (!st.granted) {
              showLocationModal(true);
            } else {
              cameraState = CAMERA_STATE_FOLLOW_3D;
              locateUser(true);
            }
          });
        });
      }
      if (el.btnToggle3d) {
        el.btnToggle3d.addEventListener("click", function () {
          if (cameraState === CAMERA_STATE_AUTO_OVERVIEW_2D || cameraState === CAMERA_STATE_MANUAL_OVERVIEW_2D) {
            returnToFollow3D("toggle_3d");
          } else {
            toggle3D();
          }
        });
      }
      if (el.btnOverview) {
        el.btnOverview.addEventListener("click", function () {
          toggleManualOverview();
        });
      }
      if (el.btnTraffic) {
        el.btnTraffic.addEventListener("click", function () {
          toggleTrafficLayer();
        });
      }
      if (el.btnReport) {
        el.btnReport.addEventListener("click", function () {
          setReportSheetOpen(!reportSheetOpen);
        });
      }
      if (el.btnReportClose) {
        el.btnReportClose.addEventListener("click", function () {
          setReportSheetOpen(false);
        });
      }
      if (el.reportSheet && typeof el.reportSheet.querySelectorAll === "function") {
        Array.prototype.forEach.call(el.reportSheet.querySelectorAll("[data-report-type]"), function (btn) {
          btn.addEventListener("click", function () {
            submitReport(btn.getAttribute("data-report-type"));
          });
        });
      }
      if (el.btnAltSwitch) {
        el.btnAltSwitch.addEventListener("click", function () {
          switchToSuggestedAltRoute();
        });
      }
      if (el.btnAltDismiss) {
        el.btnAltDismiss.addEventListener("click", function () {
          if (altRouteSuggestion) {
            dismissedAltKey = altRouteSuggestion.routeIndex + ":" + altRouteSuggestion.savedMinutes;
          }
          altRouteSuggestion = null;
          renderAltRouteBanner();
        });
      }
      if (el.btnVoteYes) {
        el.btnVoteYes.addEventListener("click", function () {
          if (votePromptReport) voteReport(votePromptReport.id, "confirm");
        });
      }
      if (el.btnVoteNo) {
        el.btnVoteNo.addEventListener("click", function () {
          if (votePromptReport) voteReport(votePromptReport.id, "deny");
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
              zoom: Math.max(map.getZoom(), is3DMode ? 17 : 16.5),
              pitch: is3DMode ? 60 : 0,
              bearing: smoothedBearing,
              padding: getDriveCameraPadding(),
              duration: 600
            });
          } else if (driveMode) {
            locateUser(true);
          } else if (map) {
            try {
              map.easeTo({ pitch: 0, bearing: 0, padding: { top: 0, bottom: 0, left: 0, right: 0 }, duration: 400 });
            } catch (_e) {}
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
      if (el.btnSimulate) {
        el.btnSimulate.addEventListener("click", function () {
          if (simulationActive) stopSimulation(true);
          else startSimulation();
        });
      }
      if (el.btnOpenGmaps) {
        el.btnOpenGmaps.addEventListener("click", function () {
          if (!destination || !isFinite(Number(destination.lat)) || !isFinite(Number(destination.lng))) return;
          var url = "https://www.google.com/maps/dir/?api=1&destination=" +
            encodeURIComponent(destination.lat + "," + destination.lng) + "&travelmode=driving";
          if (typeof root.NetDropOpenExternalUrl === "function") {
            root.NetDropOpenExternalUrl(url);
          } else if (typeof root.open === "function") {
            root.open(url, "_blank", "noopener,noreferrer");
          }
        });
      }
    }

    function onTabActivated() {
      applyLicenseState();
      syncFullscreenNavUi();
      if (ensureMapInitialized()) {
        setTimeout(resizeMap, 90);
        checkLocationPermissionGranted().then(function (permSt) {
          if (permSt.granted) {
            if (!currentPos && !simulationActive) locateUser(true);
            if (!simulationActive) startWatch();
          } else if (!isLocationPromptDismissed()) {
            showLocationModal(true);
          }
        });
      }
    }

    function destroy() {
      stopNavigation();
      stopWatch();
      stopLiveTrafficTimers();
      cancelMarkerInterp();
      if (searchTimer) clearTimeout(searchTimer);
      if (searchBlurTimer) clearTimeout(searchBlurTimer);
      if (moveTrafficDebounce) clearTimeout(moveTrafficDebounce);
      setSearchFocusedUi(false);
      hideVotePrompt();
      clearIncidentMarkers();
      hideTurnMarker();
      syncFullscreenNavUi();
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
    sync3dUi();
    syncTrafficButton();
    syncSimButton();
    bindEvents();
    applyLicenseState();
    if (!librevillePlacesCache && fetchFn) {
      loadLibrevillePlaces(fetchFn).then(function (fc) {
        if (!fc || !map || !mapReady) return;
        var lpSrc = map.getSource(SRC_LIBREVILLE_PLACES);
        if (lpSrc) lpSrc.setData(fc);
      });
    }

    function onNetworkRestored() {
      tileRetryCount = 0;
      if (!map || !styleLoadedOnce) return;
      try {
        if (typeof map.triggerRepaint === "function") map.triggerRepaint();
        var stObj = typeof map.getStyle === "function" ? map.getStyle() : null;
        if (stObj && stObj.sources) {
          Object.keys(stObj.sources).forEach(function (srcId) {
            var def = stObj.sources[srcId];
            if (def && def.type === "vector") {
              var srcInst = map.getSource(srcId);
              if (srcInst && typeof srcInst.reload === "function") {
                srcInst.reload();
              }
            }
          });
        }
      } catch (_e) {}
      if (trafficLayerVisible || navigationActive) {
        refreshTrafficOverlays();
      }
    }

    if (typeof root.addEventListener === "function") {
      root.addEventListener("online", onNetworkRestored);
    }

    return {
      onTabActivated: onTabActivated,
      onNetworkRestored: onNetworkRestored,
      applyLicenseState: applyLicenseState,
      isNavigationActive: function () { return navigationActive; },
      isSimulationActive: function () { return simulationActive; },
      toggle3D: toggle3D,
      toggleManualOverview: toggleManualOverview,
      enterUserPan: enterUserPan,
      returnToFollow3D: returnToFollow3D,
      toggleTrafficLayer: toggleTrafficLayer,
      submitReport: submitReport,
      voteReport: voteReport,
      refreshTrafficOverlays: refreshTrafficOverlays,
      refreshLiveEtaAndTraffic: refreshLiveEtaAndTraffic,
      selectRoute: selectRoute,
      switchToSuggestedAltRoute: switchToSuggestedAltRoute,
      triggerAnonymousSpeedNow: maybeSendAnonymousSpeed,
      locateUser: locateUser,
      ingestPosition: updateUserPosition,
      chooseDestination: chooseDestination,
      runSearch: runSearch,
      startNavigation: startNavigation,
      stopNavigation: stopNavigation,
      startSimulation: startSimulation,
      stopSimulation: function () { stopSimulation(true); },
      clearDestination: clearDestination,
      getStateSnapshot: function () {
        var activeRt = routes[activeRouteIndex];
        return {
          fixCount: fixCount,
          navigationActive: navigationActive,
          arrived: arrived,
          simulationActive: simulationActive,
          is3DMode: is3DMode,
          actual3dActive: actual3dActive,
          carCompactMode: carCompactMode,
          carRelAngle: lastCarRelAngle,
          lastCameraAction: lastCameraAction,
          startBtnText: el.btnStartNav ? el.btnStartNav.textContent : "",
          currentPos: currentPos ? { lat: currentPos.lat, lng: currentPos.lng } : null,
          has3dBuildings: has3dBuildings,
          turnMarkerVisible: Boolean(turnMarker),
          trafficLightsCount: trafficLightsCount,
          trafficLayerVisible: trafficLayerVisible,
          trafficProvider: trafficProvider,
          trafficDelaySec: trafficDelaySec,
          trafficBadgeText: trafficBadgeInfo ? trafficBadgeInfo.text : "",
          trafficSegmentsCount: (activeRt && Array.isArray(activeRt.trafficSegments)) ? activeRt.trafficSegments.length : 0,
          incidentsCount: tomtomIncidents.length,
          communityReportsCount: communityReports.length,
          slowCellsCount: slowCells.length,
          altRouteSuggestion: altRouteSuggestion ? Object.assign({}, altRouteSuggestion) : null,
          votePromptReportId: votePromptReport ? votePromptReport.id : null,
          anonymousSpeedSentCount: anonymousSpeedSentCount,
          currentNeighborhood: currentNeighborhood,
          locationPillText: locationPillText,
          currentRoadName: currentRoadName,
          cameraState: cameraState,
          overviewReason: overviewReason,
          hasPendingOverviewTimer: Boolean(overviewReturnTimer),
          routeCount: routes.length,
          hasActiveRoute: Boolean(routes[activeRouteIndex] && routes[activeRouteIndex].coords.length >= 2),
          progressAlongDist: progressAlongDist,
          remainingDist: lastRemDist,
          remainingDur: lastRemDur,
          eta: lastEtaStr,
          currentStepIndex: currentStepIndex,
          stepDist: lastStepDist,
          bannerAction: lastBannerAction,
          bannerIconSvg: lastBannerIconSvg,
          currentSpeedKmh: currentSpeedKmh,
          traversedPoints: traversedCoords.length,
          remainingPoints: remainingCoords.length,
          smoothedBearing: smoothedBearing,
          lastReliableHeading: lastReliableHeading,
          rerouteCount: rerouteCount,
          rerouting: rerouting,
          consecutiveOffRoute: consecutiveOffRoute,
          consecutiveStepGrow: consecutiveStepGrow,
          perpDist: lastProj ? lastProj.perpDist : null
        };
      },
      destroy: destroy
    };
  }

  var api = {
    DEFAULT_CENTER: DEFAULT_CENTER,
    OPENFREEMAP_STYLE_URL: OPENFREEMAP_STYLE_URL,
    OPENFREEMAP_ATTRIBUTION: OPENFREEMAP_ATTRIBUTION,
    LAYER_3D_BUILDINGS: LAYER_3D_BUILDINGS,
    LAYER_LIBREVILLE_PLACES: LAYER_LIBREVILLE_PLACES,
    LIBREVILLE_PLACES_URL: LIBREVILLE_PLACES_URL,
    OFF_ROUTE_DIST_METERS: OFF_ROUTE_DIST_METERS,
    HIGHWAY_LOCK_DIST_METERS: HIGHWAY_LOCK_DIST_METERS,
    HIGHWAY_LOCK_MAX_HEADING_DIFF_DEG: HIGHWAY_LOCK_MAX_HEADING_DIFF_DEG,
    STEP_GROW_THRESHOLD_METERS: STEP_GROW_THRESHOLD_METERS,
    REROUTE_THRESHOLD_METERS: REROUTE_THRESHOLD_METERS,
    REROUTE_COOLDOWN_MS: REROUTE_COOLDOWN_MS,
    URBAN_FREE_FLOW_MAX_KMH: URBAN_FREE_FLOW_MAX_KMH,
    LOCAL_CONGESTION_ZONE_M: LOCAL_CONGESTION_ZONE_M,
    LIVE_CONGESTION_OVERLAY_AHEAD_M: LIVE_CONGESTION_OVERLAY_AHEAD_M,
    bearingDegrees: bearingDegrees,
    lerpAngleDeg: lerpAngleDeg,
    computeRelativeCarAngle: computeRelativeCarAngle,
    computeSimSpeedMps: computeSimSpeedMps,
    findVectorSourceId: findVectorSourceId,
    computeReliableHeading: computeReliableHeading,
    haversineMeters: haversineMeters,
    distanceToPolylineMeters: distanceToPolylineMeters,
    prepareRouteGeometry: prepareRouteGeometry,
    samplePointAtDistance: samplePointAtDistance,
    projectOntoPolyline: projectOntoPolyline,
    evaluateHighwayMapMatch: evaluateHighwayMapMatch,
    splitPolylineAtProgress: splitPolylineAtProgress,
    formatDistanceFr: formatDistanceFr,
    formatDurationFr: formatDurationFr,
    formatEtaClock: formatEtaClock,
    cleanStreetNameFr: cleanStreetNameFr,
    resolveBannerStepAction: resolveBannerStepAction,
    isParasiticSameStreetTurn: isParasiticSameStreetTurn,
    calibrateUrbanDurationS: calibrateUrbanDurationS,
    computeDynamicEtaAndTraffic: computeDynamicEtaAndTraffic,
    buildRouteTrafficOverlayFeatures: buildRouteTrafficOverlayFeatures,
    OFF_ROUTE_MIN_FIXES: OFF_ROUTE_MIN_FIXES,
    OFF_ROUTE_MIN_DURATION_MS: OFF_ROUTE_MIN_DURATION_MS,
    SLOW_SPEED_THRESHOLD_KMH: SLOW_SPEED_THRESHOLD_KMH,
    SUSTAINED_SLOW_MIN_SEC: SUSTAINED_SLOW_MIN_SEC,
    findNearestLibrevillePlace: findNearestLibrevillePlace,
    isWithinLibrevilleZone: isWithinLibrevilleZone,
    reverseGeocodeLocation: reverseGeocodeLocation,
    LIBREVILLE_RADIUS_M: LIBREVILLE_RADIUS_M,
    isGabonResult: isGabonResult,
    getManeuverIconSvg: getManeuverIconSvg,
    formatManeuverFr: formatManeuverFr,
    buildStepInstructionFr: buildStepInstructionFr,
    searchDestinations: searchDestinations,
    fetchOsrmRoutes: fetchOsrmRoutes,
    TRAFFIC_SERVER_URL: TRAFFIC_SERVER_URL,
    TRAFFIC_ROUTE_TIMEOUT_MS: TRAFFIC_ROUTE_TIMEOUT_MS,
    LIVE_ETA_REFRESH_MS: LIVE_ETA_REFRESH_MS,
    SPEED_SAMPLE_INTERVAL_MS: SPEED_SAMPLE_INTERVAL_MS,
    INCIDENT_VOTE_RADIUS_M: INCIDENT_VOTE_RADIUS_M,
    ALT_ROUTE_MIN_SAVINGS_S: ALT_ROUTE_MIN_SAVINGS_S,
    LAYER_TRAFFIC_TILES: LAYER_TRAFFIC_TILES,
    LAYER_ROUTE_TRAFFIC_SEGMENTS: LAYER_ROUTE_TRAFFIC_SEGMENTS,
    buildTrafficHeaders: buildTrafficHeaders,
    getIncidentLabelFr: getIncidentLabelFr,
    getIncidentIconSvg: getIncidentIconSvg,
    formatTrafficBadgeInfo: formatTrafficBadgeInfo,
    resolvePersistentTrafficBadge: resolvePersistentTrafficBadge,
    resolveSafeTrafficStatus: resolveSafeTrafficStatus,
    isAberrantGpsFix: isAberrantGpsFix,
    DEFAULT_TRAFFIC_STATUS: DEFAULT_TRAFFIC_STATUS,
    MAX_GPS_JUMP_METERS_1S: MAX_GPS_JUMP_METERS_1S,
    ARRIVAL_CROW_FLIES_RADIUS_M: ARRIVAL_CROW_FLIES_RADIUS_M,
    normalizeTomTomProxyRoute: normalizeTomTomProxyRoute,
    fetchTrafficProxyRoutes: fetchTrafficProxyRoutes,
    fetchHybridRoutes: fetchHybridRoutes,
    evaluateFasterAlternative: evaluateFasterAlternative,
    INCIDENTS_MIN_ZOOM: INCIDENTS_MIN_ZOOM,
    INCIDENTS_MAX_BBOX_AREA_KM2: INCIDENTS_MAX_BBOX_AREA_KM2,
    INCIDENTS_COOLDOWN_MS: INCIDENTS_COOLDOWN_MS,
    INCIDENTS_ERROR_PAUSE_MS: INCIDENTS_ERROR_PAUSE_MS,
    TOMTOM_INCIDENTS_FIELDS: TOMTOM_INCIDENTS_FIELDS,
    estimateBboxAreaKm2: estimateBboxAreaKm2,
    sanitizeIncidentsBbox: sanitizeIncidentsBbox,
    fetchTrafficIncidentsAndCommunity: fetchTrafficIncidentsAndCommunity,
    postCommunityReport: postCommunityReport,
    postReportVote: postReportVote,
    postAnonymousSpeedSample: postAnonymousSpeedSample,
    createMapController: createMapController
  };

  if (typeof root !== "undefined") root.NetDropMap = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
