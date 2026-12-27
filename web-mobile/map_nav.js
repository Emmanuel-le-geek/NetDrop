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

  var SRC_ROUTES_ALT = "nd-routes-alt";
  var SRC_ROUTES_TRAVERSED = "nd-routes-traversed";
  var SRC_ROUTES_PRIMARY = "nd-routes-primary";
  var SRC_GPS_ACCURACY = "nd-gps-accuracy";
  var SRC_TRAFFIC_LIGHTS = "nd-traffic-lights";
  var SRC_LIBREVILLE_PLACES = "nd-libreville-places";
  var LAYER_3D_BUILDINGS = "nd-3d-buildings";
  var LAYER_POI_LABELS = "nd-poi-labels";
  var LAYER_LIBREVILLE_PLACES = "nd-libreville-places-layer";
  var LIBREVILLE_PLACES_URL = "libreville_places.json";
  var LAYER_ROUTES_ALT_CASING = "nd-routes-alt-casing";
  var LAYER_ROUTES_ALT = "nd-routes-alt-layer";
  var LAYER_ROUTES_TRAVERSED = "nd-routes-traversed-layer";
  var LAYER_ROUTES_PRIMARY_GLOW = "nd-routes-primary-glow";
  var LAYER_ROUTES_PRIMARY = "nd-routes-primary-layer";
  var LAYER_ROUTES_PRIMARY_CORE = "nd-routes-primary-core";
  var LAYER_GPS_ACCURACY_FILL = "nd-gps-accuracy-fill";
  var LAYER_GPS_ACCURACY_LINE = "nd-gps-accuracy-line";
  var LAYER_TRAFFIC_LIGHTS = "nd-traffic-lights-layer";

  var OFF_ROUTE_DIST_METERS = 35;
  var STEP_GROW_THRESHOLD_METERS = 40;
  var REROUTE_THRESHOLD_METERS = OFF_ROUTE_DIST_METERS;
  var REROUTE_COOLDOWN_MS = 5000;
  var MAX_RELIABLE_ACCURACY_M = 50;
  var WEAK_GPS_ACCURACY_M = 30;
  var INTERP_DURATION_MS = 850;
  var SIM_TICK_MS = 200;
  var SIM_STEP_METERS = 3.0; // ~54 km/h
  var EARTH_RADIUS_M = 6371000;

  var trafficLightCache = Object.create(null);
  var librevillePlacesCache = null;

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

    // Ralentissement à ~27 km/h à l'approche d'un rond-point ou virage serré (< 60 m)
    var turnTarget = straightTarget;
    var stepAlong = Array.isArray(geom.stepAlongDist) ? geom.stepAlongDist : [];
    var stepList = Array.isArray(steps) ? steps : [];
    for (var s = 0; s < stepList.length; s++) {
      var st = stepList[s];
      var sa = stepAlong[s];
      if (!isFinite(sa)) continue;
      var ahead = sa - curDist;
      if (ahead < -15 || ahead > 60) continue;
      var man = (st && st.maneuver) || {};
      var typ = String(man.type || "").toLowerCase();
      var mod = String(man.modifier || "").toLowerCase();
      if (
        typ === "roundabout" || typ === "rotary" ||
        mod === "left" || mod === "right" ||
        mod === "sharp left" || mod === "sharp right" || mod === "uturn"
      ) {
        turnTarget = 7.5; // ~27 km/h
        break;
      }
    }

    if (turnTarget === straightTarget) {
      var pNow = samplePointAtDistance(geom, curDist);
      var pAhead = samplePointAtDistance(geom, Math.min(geom.totalDist, curDist + 40));
      if (pNow && pAhead) {
        var delta = Math.abs(computeRelativeCarAngle(pAhead.bearing, pNow.bearing));
        if (delta >= 35) turnTarget = 7.5;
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
    for (var ps = 0; ps < steps.length; ps++) {
      var pMan = (steps[ps] && steps[ps].maneuver) || {};
      var pType = String(pMan.type || "").toLowerCase();
      var startAlong = stepAlongDist[ps];
      if (pType === "arrive") {
        stepPassAlong.push(totalDist);
      } else if (pType === "roundabout" || pType === "rotary") {
        var nextSt = steps[ps + 1];
        var nextType = nextSt && nextSt.maneuver ? String(nextSt.maneuver.type || "").toLowerCase() : "";
        if (nextType === "exit roundabout" || nextType === "exit rotary") {
          stepPassAlong.push(Math.min(totalDist, stepAlongDist[ps + 1] + 15));
        } else {
          var stepDistNum = Number((steps[ps] && steps[ps].distance) || 0);
          var scanEnd = Math.min(totalDist, startAlong + Math.min(110, Math.max(30, stepDistNum - 5)));
          var lastCurveAlong = startAlong;
          var prevSegBrg = null;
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
              if (bDiff >= 15) lastCurveAlong = segA;
            }
            prevSegBrg = brg;
          }
          var minRbSpan = Math.min(35, Math.max(15, stepDistNum * 0.4));
          stepPassAlong.push(Math.min(totalDist, Math.max(startAlong + minRbSpan, lastCurveAlong + 15)));
        }
      } else {
        stepPassAlong.push(Math.min(totalDist, startAlong + 8));
      }
    }

    return {
      coords: coords,
      cumDist: cumDist,
      totalDist: totalDist,
      stepAlongDist: stepAlongDist,
      stepPassAlong: stepPassAlong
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

  function formatManeuverFr(step, currentRoadContext) {
    if (!step || typeof step !== "object") return "Continuez sur l'itinéraire";
    var man = step.maneuver || {};
    var type = String(man.type || "").toLowerCase();
    var mod = String(man.modifier || "").toLowerCase();
    var street = cleanStreetNameFr(step.name, currentRoadContext);
    var onStreet = street ? " sur " + street : "";

    if (type === "arrive") return "Vous êtes arrivé à destination";
    if (type === "depart") {
      return street ? "Démarrez sur " + street : "Démarrez sur l'itinéraire";
    }
    if (type === "roundabout" || type === "rotary") {
      var exit = Number(man.exit || 0);
      var exitTxt = exit > 0
        ? "prenez la " + exit + (exit === 1 ? "re" : "e") + " sortie"
        : "prenez la sortie";
      return "Au rond-point, " + exitTxt + onStreet;
    }
    if (type === "exit roundabout" || type === "exit rotary") {
      return "Au rond-point, prenez la sortie" + onStreet;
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
          return {
            id: idx,
            distance: Number(r.distance || 0),
            duration: Number(r.duration || 0),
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

    function syncFloatingOffsets(routeVisible) {
      var hasPanel = Boolean(routeVisible);
      var parent = el.canvas && el.canvas.parentNode;
      if (parent && typeof parent.querySelector === "function") {
        var attrib = parent.querySelector(".map-attribution");
        if (attrib && attrib.classList) attrib.classList.toggle("has-route-panel", hasPanel);
        var fab = parent.querySelector(".map-fab-stack");
        if (fab && fab.classList) fab.classList.toggle("has-route-panel", hasPanel);
      }
    }

    function syncCarMarkerVisual() {
      var zoom = (map && typeof map.getZoom === "function")
        ? map.getZoom()
        : (navigationActive ? 17 : 13.5);
      var pitch = (map && typeof map.getPitch === "function")
        ? map.getPitch()
        : ((navigationActive && is3DMode) ? 60 : 0);
      var isCompact = (zoom < 14.5) || (!navigationActive && pitch < 10);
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
      return is3DMode
        ? { top: 240, bottom: 130, left: 20, right: 20 }
        : { top: 140, bottom: 130, left: 20, right: 20 };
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

        // POI utiles (stations, pharmacies, hôpitaux, écoles)
        if (vecSourceId && !map.getLayer(LAYER_POI_LABELS)) {
          try {
            map.addLayer({
              id: LAYER_POI_LABELS,
              type: "symbol",
              source: vecSourceId,
              "source-layer": "poi",
              minzoom: 14.5,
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

        // Couche locale vérifiée des quartiers et carrefours de Libreville
        if (!map.getSource(SRC_LIBREVILLE_PLACES)) {
          map.addSource(SRC_LIBREVILLE_PLACES, {
            type: "geojson",
            data: librevillePlacesCache || emptyFeatureCollection()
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
                "text-size": ["interpolate", ["linear"], ["zoom"], 12, 11, 15, 13, 17, 13.5],
                "text-transform": "uppercase",
                "text-letter-spacing": 0.05,
                "text-padding": 6,
                "symbol-sort-key": ["coalesce", ["get", "priority"], 1],
                "text-pitch-alignment": "viewport",
                "text-rotation-alignment": "viewport",
                "text-allow-overlap": false,
                "text-optional": true
              },
              paint: {
                "text-color": ["case", ["==", ["get", "kind"], "landmark"], "#CBD5E1", "#E2E8F0"],
                "text-opacity": 0.9,
                "text-halo-color": "#0B0F17",
                "text-halo-width": 2.0,
                "text-halo-blur": 0.5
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
        syncAccuracyCircle();
        syncRouteSources();
      });

      map.on("pitch", sync3dUiFromMap);
      map.on("pitchend", sync3dUiFromMap);
      map.on("zoom", syncCarMarkerVisual);
      map.on("moveend", function () {
        sync3dUiFromMap();
        syncCarMarkerVisual();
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
      activeRouteGeom = routes[idx] ? prepareRouteGeometry(routes[idx]) : null;
      progressAlongDist = 0;
      lastProj = null;
      traversedCoords = [];
      remainingCoords = routes[idx] ? routes[idx].coords.slice() : [];
      currentStepIndex = 0;
      lastMainRoadName = "";
      minStepDistSeen = Infinity;
      consecutiveOffRoute = 0;
      consecutiveStepGrow = 0;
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

      fixCount += 1;
      updateWeakGpsBadge(acc);

      var fix = {
        lat: lat,
        lng: lng,
        accuracy: acc,
        speed: isFinite(speed) ? speed : 0,
        heading: isFinite(rawHeading) ? rawHeading : -1
      };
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

      var visualLat = lat;
      var visualLng = lng;
      var segTangent = null;
      var onRouteSnap = false;
      var isSharpCurve = false;
      if (navigationActive && activeRouteGeom && activeRouteGeom.coords.length >= 2) {
        var projPreview = projectOntoPolyline(lat, lng, activeRouteGeom, progressAlongDist);
        if (projPreview && isFinite(projPreview.segBearing)) {
          segTangent = projPreview.segBearing;
          var rawTurnDelta = Math.abs(computeRelativeCarAngle(projPreview.segBearing, smoothedBearing));
          isSharpCurve = rawTurnDelta > 35;
          if (projPreview.perpDist <= OFF_ROUTE_DIST_METERS) {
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
        if (driveMode) {
          map.easeTo({
            center: [visualLng, visualLat],
            zoom: Math.max(map.getZoom(), is3DMode ? 17 : 16.5),
            pitch: is3DMode ? 60 : 0,
            bearing: cameraBearing,
            padding: getDriveCameraPadding(),
            duration: simulationActive ? SIM_TICK_MS : 750
          });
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
              map.easeTo({
                center: [pos.coords.longitude, pos.coords.latitude],
                zoom: Math.max(map.getZoom(), is3DMode ? 16.5 : 16),
                pitch: is3DMode ? 45 : 0,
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
                  zoom: Math.max(map.getZoom(), is3DMode ? 16.5 : 16),
                  pitch: is3DMode ? 45 : 0,
                  duration: 450
                });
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
      lastCameraAction = {
        mode: "fitBounds",
        pitch: 0,
        includesVehicle: Boolean(currentPos),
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
      if (currentPos && isFinite(currentPos.lat) && isFinite(currentPos.lng)) {
        bounds.extend([currentPos.lng, currentPos.lat]);
      }
      map.fitBounds(bounds, {
        padding: { top: 82, right: 56, bottom: 185, left: 40 },
        maxZoom: 16.5,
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
      if (!active) return { dist: 0, dur: 0 };
      if (!navigationActive || !activeRouteGeom || activeRouteGeom.totalDist <= 0) {
        return { dist: active.distance, dur: active.duration };
      }
      var remDist = Math.max(0, activeRouteGeom.totalDist - progressAlongDist);
      if (arrived || remDist <= 15) {
        return { dist: 0, dur: 0 };
      }
      var ratio = remDist / Math.max(1, activeRouteGeom.totalDist);
      var remDur = Number(active.duration || 0) * ratio;
      return { dist: remDist, dur: remDur };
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
      if (el.routeDuration) el.routeDuration.textContent = formatDurationFr(metrics.dur);
      if (el.routeDistance) el.routeDistance.textContent = formatDistanceFr(metrics.dist);
      if (el.routeEta) el.routeEta.textContent = lastEtaStr;
      if (el.routeDestLabel) el.routeDestLabel.textContent = destination.name;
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
      lastStepDist = distMeters != null ? Number(distMeters) : null;
      lastBannerAction = String(actionText || "");
      var man = (stepObj && stepObj.maneuver) || {};
      var iconSvg = getManeuverIconSvg(man.type, man.modifier);
      lastBannerIconSvg = iconSvg;
      if (!el.navBanner) return;
      if (!navigationActive) {
        el.navBanner.classList.add("hidden");
        return;
      }
      if (el.navStepDist) {
        var showDist = distMeters != null && isFinite(Number(distMeters)) && Number(distMeters) > 0;
        el.navStepDist.textContent = showDist ? formatDistanceFr(distMeters) : "";
        el.navStepDist.classList.toggle("hidden", !showDist);
      }
      if (el.navInstruction) el.navInstruction.textContent = actionText;
      if (el.navBannerIcon) el.navBannerIcon.innerHTML = iconSvg;
      el.navBanner.classList.remove("hidden");
    }

    function triggerReroute() {
      if (simulationActive || !destination || !currentPos) return;
      var nowMs = nowFn();
      if (nowMs - lastRerouteMs < REROUTE_COOLDOWN_MS) return;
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
      fetchOsrmRoutes(currentPos, destination, {
        fetchFn: fetchFn,
        bearing: bearingOpt,
        signal: myCtrl ? myCtrl.signal : undefined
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
          setActiveRouteIndex(0);
          showStatus("", false);
          renderRoutes(false);
          updateNavigationProgress();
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
      var proj = projectOntoPolyline(currentPos.lat, currentPos.lng, activeRouteGeom, progressAlongDist);
      lastProj = proj;

      if (proj.perpDist <= OFF_ROUTE_DIST_METERS && proj.alongDist >= progressAlongDist && (proj.alongDist - progressAlongDist) <= 450) {
        progressAlongDist = proj.alongDist;
        var split = splitPolylineAtProgress(activeRouteGeom.coords, proj.segIdx, proj.projLng, proj.projLat);
        traversedCoords = split.traversed;
        remainingCoords = split.remaining;
        syncRouteSources();
      }

      if (isReliableFix && !simulationActive) {
        if (proj.perpDist > OFF_ROUTE_DIST_METERS) consecutiveOffRoute += 1;
        else consecutiveOffRoute = 0;
      }

      var steps = Array.isArray(active.steps) ? active.steps : [];
      if (steps.length === 0) {
        hideTurnMarker();
        updateNavBanner("Suivez l'itinéraire tracé sur la carte", null, null);
        updateRoutePanel();
        if (isReliableFix && !simulationActive && consecutiveOffRoute >= 2) triggerReroute();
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
        if (progressAlongDist >= passAlong) {
          currentStepIndex = nextIdx;
          minStepDistSeen = Infinity;
          consecutiveStepGrow = 0;
          lastSpokenKey = "";
        } else {
          break;
        }
      }
      lastMainRoadName = cleanStreetNameFr(steps[currentStepIndex] && steps[currentStepIndex].name, lastMainRoadName) || lastMainRoadName;

      var remTotalDist = Math.max(0, activeRouteGeom.totalDist - progressAlongDist);
      var upcomingIdx = Math.min(currentStepIndex + 1, steps.length - 1);
      var upcoming = steps[upcomingIdx];
      var uAlong = activeRouteGeom.stepAlongDist[upcomingIdx];
      var uLoc = upcoming.maneuver && upcoming.maneuver.location;
      var distAlongToStep = isFinite(uAlong)
        ? Math.max(0, uAlong - progressAlongDist)
        : (uLoc ? haversineMeters(currentPos.lat, currentPos.lng, uLoc[1], uLoc[0]) : 0);

      // Unifier exactement la distance bandeau/panneau sur le dernier segment jusqu'à l'épingle
      if (upcoming.maneuver && upcoming.maneuver.type === "arrive") {
        distAlongToStep = remTotalDist;
      }

      var checkStepDist = (proj.perpDist > OFF_ROUTE_DIST_METERS && uLoc)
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

      if (remTotalDist <= 15 || (upcoming.maneuver && upcoming.maneuver.type === "arrive" && distAlongToStep <= 15)) {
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
        updateNavBanner("Vous êtes arrivé à destination", 0, { maneuver: { type: "arrive" } });
        if (lastSpokenKey !== "arrived") {
          lastSpokenKey = "arrived";
          speakFr("Vous êtes arrivé à destination");
        }
        updateRoutePanel();
        return;
      }

      syncTurnMarker(upcoming, distAlongToStep);
      var conciseAction = formatManeuverFr(upcoming, lastMainRoadName);
      var spokenInstruction = buildStepInstructionFr(upcoming, distAlongToStep);
      updateNavBanner(conciseAction, distAlongToStep, upcoming);

      if (distAlongToStep <= 55 && lastSpokenKey !== upcomingIdx + "_50") {
        lastSpokenKey = upcomingIdx + "_50";
        speakFr(conciseAction);
      } else if (distAlongToStep <= 260 && distAlongToStep > 100 && lastSpokenKey !== upcomingIdx + "_250") {
        lastSpokenKey = upcomingIdx + "_250";
        speakFr(spokenInstruction);
      }

      updateRoutePanel();

      if (isReliableFix && !simulationActive && (consecutiveOffRoute >= 2 || consecutiveStepGrow >= 2)) {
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
        applyLicenseState();
        return;
      }
      navigationActive = true;
      arrived = false;
      setActiveRouteIndex(activeRouteIndex);
      driveMode = true;
      updateDriveButton();
      sync3dUi(is3DMode);
      setKeepScreenAwake(true, wakeLockRef);
      if (!simulationActive) startWatch();
      if (currentPos && map) {
        map.easeTo({
          center: [currentPos.lng, currentPos.lat],
          zoom: is3DMode ? 17 : 16.5,
          pitch: is3DMode ? 60 : 0,
          bearing: cameraBearing,
          padding: getDriveCameraPadding(),
          duration: 600
        });
      }
      syncRouteSources();
      var firstStep = active.steps && active.steps[1] ? active.steps[1] : (active.steps && active.steps[0]);
      var introAction = firstStep ? formatManeuverFr(firstStep) : "Guidage démarré";
      var introSpoken = firstStep ? buildStepInstructionFr(firstStep, firstStep.distance || 0) : "Guidage démarré";
      syncTurnMarker(firstStep, firstStep ? firstStep.distance : 0);
      updateNavBanner(introAction, firstStep ? firstStep.distance : null, firstStep);
      updateSpeedBadge(currentPos ? currentPos.speed : 0);
      speakFr("Guidage démarré. " + introSpoken);
      updateRoutePanel();
      if (etaRefreshTimer) clearInterval(etaRefreshTimer);
      etaRefreshTimer = setInterval(function () {
        if (navigationActive) updateRoutePanel();
      }, 30000);
    }

    function stopSimulation(resumeRealGps) {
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
        applyLicenseState();
        return;
      }
      if (!activeRouteGeom) activeRouteGeom = prepareRouteGeometry(active);
      if (!activeRouteGeom || activeRouteGeom.totalDist <= 0) return;

      stopWatch();
      preSimPos = currentPos ? Object.assign({}, currentPos) : null;
      simStartPos = samplePointAtDistance(activeRouteGeom, 0);
      arrived = false;
      simulationActive = true;
      simDistMeters = 0;
      simCurrentSpeedMps = 14.7;
      is3DMode = true;
      sync3dUi(true);
      syncSimButton();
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
          updateNavBanner("Vous êtes arrivé à destination", 0, { maneuver: { type: "arrive" } });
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
      hideTurnMarker();
      if (wasSim) {
        restoreMarkerAfterSim();
      }
      recenterCameraAfterStop();
      if (etaRefreshTimer) {
        clearInterval(etaRefreshTimer);
        etaRefreshTimer = null;
      }
      if (synth) {
        try { synth.cancel(); } catch (_e) {}
      }
      traversedCoords = [];
      remainingCoords = routes[activeRouteIndex] ? routes[activeRouteIndex].coords.slice() : [];
      syncRouteSources();
      updateNavBanner("", null, null);
      updateRoutePanel();
      if (wasSim) startWatch();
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
      stopSimulation(false);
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
        var bearingOpt = lastReliableHeading !== null ? lastReliableHeading : undefined;
        return fetchOsrmRoutes(startPt, destination, { fetchFn: fetchFn, bearing: bearingOpt });
      }).then(function (res) {
        routes = res.routes;
        setActiveRouteIndex(0);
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
      activeRouteGeom = null;
      traversedCoords = [];
      remainingCoords = [];
      activeRouteIndex = 0;
      trafficLightsCount = 0;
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
          if (navigationActive) {
            driveMode = true;
            setKeepScreenAwake(true, wakeLockRef);
            if (currentPos && map) {
              map.easeTo({
                center: [currentPos.lng, currentPos.lat],
                zoom: Math.max(map.getZoom(), is3DMode ? 17 : 16.5),
                pitch: is3DMode ? 60 : 0,
                bearing: smoothedBearing,
                padding: getDriveCameraPadding(),
                duration: 500
              });
            }
          } else {
            locateUser(true);
          }
        });
      }
      if (el.btnToggle3d) {
        el.btnToggle3d.addEventListener("click", function () {
          toggle3D();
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
    }

    function onTabActivated() {
      applyLicenseState();
      var st = getLicenseStatus();
      if (!st || !st.is_pro) {
        if (!navigationActive) return;
      }
      if (ensureMapInitialized()) {
        setTimeout(resizeMap, 90);
        if (!currentPos && !simulationActive) locateUser(true);
        if (!simulationActive) startWatch();
      }
    }

    function destroy() {
      stopNavigation();
      stopWatch();
      cancelMarkerInterp();
      if (searchTimer) clearTimeout(searchTimer);
      hideTurnMarker();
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
    syncSimButton();
    bindEvents();
    applyLicenseState();

    return {
      onTabActivated: onTabActivated,
      applyLicenseState: applyLicenseState,
      isNavigationActive: function () { return navigationActive; },
      isSimulationActive: function () { return simulationActive; },
      toggle3D: toggle3D,
      locateUser: locateUser,
      ingestPosition: updateUserPosition,
      chooseDestination: chooseDestination,
      startNavigation: startNavigation,
      stopNavigation: stopNavigation,
      startSimulation: startSimulation,
      stopSimulation: function () { stopSimulation(true); },
      clearDestination: clearDestination,
      getStateSnapshot: function () {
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
    STEP_GROW_THRESHOLD_METERS: STEP_GROW_THRESHOLD_METERS,
    REROUTE_THRESHOLD_METERS: REROUTE_THRESHOLD_METERS,
    REROUTE_COOLDOWN_MS: REROUTE_COOLDOWN_MS,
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
    splitPolylineAtProgress: splitPolylineAtProgress,
    formatDistanceFr: formatDistanceFr,
    formatDurationFr: formatDurationFr,
    formatEtaClock: formatEtaClock,
    cleanStreetNameFr: cleanStreetNameFr,
    getManeuverIconSvg: getManeuverIconSvg,
    formatManeuverFr: formatManeuverFr,
    buildStepInstructionFr: buildStepInstructionFr,
    searchDestinations: searchDestinations,
    fetchOsrmRoutes: fetchOsrmRoutes,
    createMapController: createMapController
  };

  if (typeof root !== "undefined") root.NetDropMap = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
