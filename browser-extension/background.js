"use strict";

const BRIDGE_BASES = ["http://127.0.0.1:47895", "http://localhost:47895"];
const MENU_ID = "netdrop-download-media";
const MAX_STREAMS_PER_TAB = 25;
const CLAIM_TTL_MS = 4000;

const VIDEO_HOST_RE =
  /(?:^|\.)(?:youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|instagram\.com|vimeo\.com|twitter\.com|x\.com|twitch\.tv|dailymotion\.com)$/i;

const MEDIA_STREAM_URL_RE =
  /(?:\.m3u8(?:\?|$|#)|\.mpd(?:\?|$|#)|\/master\.m3u8|\/index[^/?#]*\.m3u8|\/playlist\.m3u8|\.(?:mp4|webm|mov)(?:\?|$|#))/i;

const IGNORE_SEGMENT_RE =
  /(?:\.ts(?:\?|$|#)|\.m4s(?:\?|$|#)|\.m4v(?:\?|$|#)|\.m4a(?:\?|$|#)|\/init\.mp4|googlevideo\.com\/videoplayback|doubleclick\.net|googlesyndication|\/ads\/)/i;

const MEDIA_CONTENT_TYPE_RE =
  /^(?:video\/|audio\/|application\/vnd\.apple\.mpegurl|application\/x-mpegurl|application\/dash\+xml)/i;

const FBCDN_VIDEO_HOST_RE = /^video[-.].*\.fbcdn\.net$/i;
const FBCDN_SCONTENT_HOST_RE = /^scontent.*\.fbcdn\.net$/i;
const FBCDN_EXTERNAL_HOST_RE = /^external\..*\.fbcdn\.net$/i;
const FBCDN_ANY_HOST_RE = /(?:^|\.)fbcdn\.net$/i;
const FB_PAGE_HOST_RE = /(?:^|\.)(?:facebook\.com|fb\.watch|fb\.com)$/i;
const STATIC_ASSET_EXT_RE = /\.(?:jpe?g|png|webp|gif|svg|css|js|woff2?|ico|avif|bmp)(?:[?#]|$)/i;
const IMAGE_PROXY_PATH_RE = /(?:\/emg1\/|\/t13\/|\/t45\.|\/t39\.|\/t1\.|\/t51\.|\/images?\/)/i;
const VIDEO_EXT_RE = /\.(?:mp4|webm|mov|m3u8|mpd)(?:[?#]|$)/i;
const FB_CANONICAL_VIDEO_RE =
  /(?:facebook\.com\/(?:watch\/?\?(?:.*&)?v=\d+|reel\/\d+|[^/?#]+\/videos\/\d+|videos\/\d+|permalink\.php\?|story\.php\?)|fb\.watch\/[A-Za-z0-9_-]+)/i;
const FB_SEARCH_OR_FEED_RE = /facebook\.com\/(?:search(?:\/|$|\?)|$|home\.php|\?)/i;

function isFacebookPageUrl(url) {
  if (!url) return false;
  try {
    const host = new URL(url).hostname.replace(/^www\./i, "");
    return FB_PAGE_HOST_RE.test(host);
  } catch (_err) {
    return false;
  }
}

function isFacebookCanonicalVideoUrl(url) {
  if (!url || !/^https?:\/\//i.test(url)) return false;
  return FB_CANONICAL_VIDEO_RE.test(String(url));
}

function isFacebookSearchOrFeedUrl(url) {
  if (!isFacebookPageUrl(url)) return false;
  if (isFacebookCanonicalVideoUrl(url)) return false;
  return FB_SEARCH_OR_FEED_RE.test(String(url));
}

function isImageOrProxyUrl(url) {
  if (!url || !/^https?:\/\//i.test(url)) return false;
  try {
    const parsed = new URL(String(url));
    const host = (parsed.hostname || "").toLowerCase();
    const path = parsed.pathname || "";
    if (FBCDN_EXTERNAL_HOST_RE.test(host)) return true;
    if (IMAGE_PROXY_PATH_RE.test(path)) return true;
    if (STATIC_ASSET_EXT_RE.test(path)) return true;
    for (const [k, v] of parsed.searchParams.entries()) {
      const kl = String(k || "").toLowerCase();
      if (kl === "url" || kl === "src" || kl === "u" || kl === "uri" || kl === "image" || kl === "img") {
        let decoded = String(v || "");
        try {
          decoded = decodeURIComponent(decoded);
        } catch (_e) {
          // ignore
        }
        if (/\/images?\//i.test(decoded) || STATIC_ASSET_EXT_RE.test(decoded)) {
          return true;
        }
      }
    }
  } catch (_err) {
    // ignore
  }
  return false;
}

function isAllowedMediaContentType(contentType, url = "") {
  const rawCt = String(contentType || "").split(";", 1)[0].trim().toLowerCase();
  if (!rawCt) return null;
  if (
    rawCt.startsWith("image/") ||
    rawCt.startsWith("text/") ||
    rawCt.startsWith("font/") ||
    rawCt === "application/json" ||
    rawCt === "application/javascript" ||
    rawCt === "application/x-javascript"
  ) {
    return false;
  }
  if (
    rawCt.startsWith("video/") ||
    rawCt.startsWith("audio/") ||
    rawCt === "application/vnd.apple.mpegurl" ||
    rawCt === "application/x-mpegurl" ||
    rawCt === "application/dash+xml"
  ) {
    return true;
  }
  if (rawCt === "application/octet-stream") {
    if (!url || isImageOrProxyUrl(url)) return false;
    try {
      const parsed = new URL(String(url));
      const host = (parsed.hostname || "").toLowerCase();
      const path = parsed.pathname || "";
      if (FBCDN_VIDEO_HOST_RE.test(host)) return true;
      if (VIDEO_EXT_RE.test(path)) return true;
      if (FBCDN_SCONTENT_HOST_RE.test(host) && /\/o1\/v\/t2\/.*\.(?:mp4|webm|mov)$/i.test(path)) {
        return true;
      }
    } catch (_err) {
      return false;
    }
    return false;
  }
  return false;
}

function isFacebookCdnVideoUrl(url, contentType = "") {
  if (!url || !/^https?:\/\//i.test(url)) return false;
  if (isImageOrProxyUrl(url)) return false;
  if (isAllowedMediaContentType(contentType, url) === false) return false;
  try {
    const parsed = new URL(url);
    const host = (parsed.hostname || "").toLowerCase();
    if (!FBCDN_ANY_HOST_RE.test(host)) return false;
    const p = parsed.pathname || "";
    const rawCt = String(contentType || "").split(";", 1)[0].trim().toLowerCase();
    if (FBCDN_VIDEO_HOST_RE.test(host)) {
      return VIDEO_EXT_RE.test(p) || /\/o1\/v\/t2\//i.test(p) || /\/v\/t42\./i.test(p) || rawCt.startsWith("video/");
    }
    if (FBCDN_SCONTENT_HOST_RE.test(host)) {
      return rawCt.startsWith("video/") || /\/o1\/v\/t2\/.*\.(?:mp4|webm|mov)$/i.test(p);
    }
    return false;
  } catch (_err) {
    return false;
  }
}

function stripPartialByteParams(url) {
  if (!url || !/^https?:\/\//i.test(url)) return String(url || "");
  try {
    const parsed = new URL(url);
    if (!parsed.searchParams.has("bytestart") && !parsed.searchParams.has("byteend")) {
      return String(url);
    }
    parsed.searchParams.delete("bytestart");
    parsed.searchParams.delete("byteend");
    return parsed.toString();
  } catch (_err) {
    return String(url);
  }
}

function isFacebookDashVideoOnly(url) {
  if (!isFacebookCdnVideoUrl(url)) return false;
  const low = String(url || "").toLowerCase();
  try {
    const parsed = new URL(url);
    const efgRaw = parsed.searchParams.get("efg") || "";
    let efgDecoded = efgRaw;
    if (efgRaw) {
      try {
        efgDecoded = atob(efgRaw.replace(/-/g, "+").replace(/_/g, "/"));
      } catch (_e) {
        // fallback raw
      }
    }
    const efgLow = String(efgDecoded || "").toLowerCase();
    if (efgLow.includes("progressive")) return false;
    if (efgLow.includes("dash_") || (efgLow.includes("_video") && !efgLow.includes("audio"))) {
      return true;
    }
    if (parsed.searchParams.has("bytestart") || parsed.searchParams.has("byteend")) {
      return true;
    }
  } catch (_err) {
    // ignore
  }
  return low.includes("dash_");
}

// Map<tabId, Array<StreamEntry>>
const tabMediaStreams = new Map();
// Map<requestId, {referer, origin, userAgent, url, tabId}>
const requestHeadersByReqId = new Map();
// Map<tabId, {frameId, isTop, hasVideo, area, ts}>
const activeButtonFrameByTab = new Map();
// Set<`${tabId}|${url}`> pour éviter de re-sniffer la même playlist HLS
const masterSniffedUrls = new Set();

function isMasterUrlByPattern(url) {
  return /\/(?:master|playlist)\.m3u8/i.test(String(url || ""));
}

function clearMasterSniffCacheForTab(tabId) {
  const prefix = `${tabId}|`;
  for (const key of Array.from(masterSniffedUrls)) {
    if (key.startsWith(prefix)) masterSniffedUrls.delete(key);
  }
}

function notifyUser(title, message) {
  try {
    chrome.notifications.create({
      type: "basic",
      iconUrl: "icons/icon128.png",
      title,
      message,
    });
  } catch (_err) {
    // Ignore si notifications non disponibles
  }
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 2500) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

function sleepMs(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function isKnownVideoPlatformUrl(url) {
  if (!url) return false;
  try {
    const host = new URL(url).hostname.replace(/^www\./i, "");
    return VIDEO_HOST_RE.test(host);
  } catch (_err) {
    return false;
  }
}

function extractHeaderValue(headers, targetName) {
  if (!Array.isArray(headers)) return "";
  const low = targetName.toLowerCase();
  for (const h of headers) {
    if (h && typeof h.name === "string" && h.name.toLowerCase() === low) {
      return String(h.value || "").trim();
    }
  }
  return "";
}

function detectStreamKind(url, contentType = "") {
  const lowUrl = String(url || "").toLowerCase();
  const lowCt = String(contentType || "").toLowerCase();
  if (/\.m3u8(?:[?#]|$)/i.test(lowUrl) || /mpegurl|vnd\.apple\.mpegurl/i.test(lowCt)) {
    return "hls";
  }
  if (/\.mpd(?:[?#]|$)/i.test(lowUrl) || /dash\+xml/i.test(lowCt)) {
    return "dash";
  }
  if (/\.(?:mp4|webm|mov)(?:[?#]|$)/i.test(lowUrl) || /video\/(?:mp4|webm)/i.test(lowCt) || isFacebookCdnVideoUrl(url)) {
    return "direct";
  }
  return "";
}

function scoreMediaStream(url, kind, isMaster = false, isDash = false) {
  const low = String(url || "").toLowerCase();
  if (kind === "hls" || /\.m3u8(?:[?#]|$)/i.test(low)) {
    if (isMaster || isMasterUrlByPattern(low)) return 110;
    if (/\/(?:index[^/?#]*|chunklist[^/?#]*)\.m3u8/i.test(low)) return 100;
    return 90;
  }
  if (kind === "dash" || /\.mpd(?:[?#]|$)/i.test(low)) return 85;
  if (kind === "direct") {
    if (isDash) return 40;
    if (isFacebookCdnVideoUrl(url)) return 78;
    return 70;
  }
  return 0;
}

function getHlsPairForTab(tabId) {
  if (typeof tabId !== "number" || tabId < 0) return { master: null, media: null };
  const list = tabMediaStreams.get(tabId);
  if (!list || !list.length) return { master: null, media: null };
  let master = null;
  let media = null;
  for (const item of list) {
    if (!item || item.kind !== "hls") continue;
    if (Boolean(item.isMaster) || isMasterUrlByPattern(item.url)) {
      if (!master || item.timestamp >= master.timestamp) master = item;
    } else {
      if (!media || item.timestamp >= media.timestamp) media = item;
    }
  }
  return { master, media };
}

function isCandidateMediaUrl(url, contentType = "") {
  if (!url || !/^https?:\/\//i.test(url)) return false;
  if (isImageOrProxyUrl(url)) return false;
  if (isAllowedMediaContentType(contentType, url) === false) return false;
  if (IGNORE_SEGMENT_RE.test(url)) return false;
  return MEDIA_STREAM_URL_RE.test(url) || isFacebookCdnVideoUrl(url, contentType);
}

function purgeMediaStream(tabId, url) {
  if (typeof tabId !== "number" || tabId < 0 || !url) return;
  const list = tabMediaStreams.get(tabId);
  if (!list || !list.length) return;
  const stripped = stripPartialByteParams(url);
  for (let i = list.length - 1; i >= 0; i--) {
    if (list[i].url === url || list[i].url === stripped) {
      list.splice(i, 1);
    }
  }
}

function buildHeadersDict(referer, origin, userAgent, cookie = "") {
  const out = {};
  if (referer) out.Referer = referer;
  if (origin) out.Origin = origin;
  if (userAgent) out["User-Agent"] = userAgent;
  if (cookie) out.Cookie = cookie;
  return out;
}

function recordMediaStream(tabId, url, kind, meta = {}) {
  if (typeof tabId !== "number" || tabId < 0) return;
  if (!url || !/^https?:\/\//i.test(url)) return;
  if (isImageOrProxyUrl(url)) {
    purgeMediaStream(tabId, url);
    return;
  }
  const ct = meta.contentType || "";
  if (isAllowedMediaContentType(ct, url) === false) {
    purgeMediaStream(tabId, url);
    return;
  }
  if (IGNORE_SEGMENT_RE.test(url)) return;

  const effKind = kind || detectStreamKind(url, ct);
  if (!effKind) return;

  const isDash = effKind === "direct" && isFacebookDashVideoOnly(url);
  const storeUrl = (effKind === "direct" && isFacebookCdnVideoUrl(url, ct))
    ? stripPartialByteParams(url)
    : url;

  const referer = String(meta.referer || "").trim();
  const origin = String(meta.origin || "").trim();
  const userAgent = String(meta.userAgent || "").trim();
  const cookie = String(meta.cookie || "").trim();
  const headers = buildHeadersDict(referer, origin, userAgent, cookie);

  let list = tabMediaStreams.get(tabId);
  if (!list) {
    list = [];
    tabMediaStreams.set(tabId, list);
  }

  const now = Date.now();
  const existingIdx = list.findIndex((item) => item.url === storeUrl);
  const urlIsMaster = effKind === "hls" && isMasterUrlByPattern(storeUrl);
  const prevIsMaster = existingIdx >= 0 ? Boolean(list[existingIdx].isMaster) : false;
  const isMaster = Boolean(meta.isMaster || urlIsMaster || prevIsMaster);
  const score = scoreMediaStream(storeUrl, effKind, isMaster, isDash);
  if (score <= 0) return;

  if (existingIdx >= 0) {
    const prev = list[existingIdx];
    list[existingIdx] = {
      url: storeUrl,
      kind: effKind,
      isMaster,
      isDash: Boolean(prev.isDash && isDash),
      score: Math.max(prev.score, score),
      referer: referer || prev.referer || "",
      origin: origin || prev.origin || "",
      userAgent: userAgent || prev.userAgent || "",
      cookie: cookie || prev.cookie || "",
      headers: Object.keys(headers).length ? { ...prev.headers, ...headers } : prev.headers,
      timestamp: now,
    };
    return;
  }

  list.push({
    url: storeUrl,
    kind: effKind,
    isMaster,
    isDash,
    score,
    referer,
    origin,
    userAgent,
    cookie,
    headers,
    timestamp: now,
  });

  if (list.length > MAX_STREAMS_PER_TAB) {
    list.sort((a, b) => b.score - a.score || b.timestamp - a.timestamp);
    list.length = MAX_STREAMS_PER_TAB;
  }
}

function getBestStreamForTab(tabId) {
  if (typeof tabId !== "number" || tabId < 0) return null;
  const list = tabMediaStreams.get(tabId);
  if (!list || !list.length) return null;
  const sorted = [...list].sort((a, b) => b.score - a.score || b.timestamp - a.timestamp);
  return sorted[0] || null;
}

function pruneReqCache() {
  if (requestHeadersByReqId.size > 500) {
    const keys = Array.from(requestHeadersByReqId.keys()).slice(0, 250);
    for (const k of keys) requestHeadersByReqId.delete(k);
  }
}

function handleBeforeSendHeaders(details) {
  if (!details || typeof details.url !== "string") return;
  const referer = extractHeaderValue(details.requestHeaders, "referer");
  const origin = extractHeaderValue(details.requestHeaders, "origin");
  const userAgent = extractHeaderValue(details.requestHeaders, "user-agent");
  const cookie = extractHeaderValue(details.requestHeaders, "cookie");
  const tabId = typeof details.tabId === "number" ? details.tabId : -1;

  if (details.requestId) {
    requestHeadersByReqId.set(details.requestId, {
      referer,
      origin,
      userAgent,
      cookie,
      url: details.url,
      tabId,
    });
    pruneReqCache();
  }

  if (tabId >= 0 && isCandidateMediaUrl(details.url)) {
    const kind = detectStreamKind(details.url, "");
    const fallbackRef = referer || details.initiator || details.documentUrl || "";
    recordMediaStream(tabId, details.url, kind, {
      referer: fallbackRef,
      origin,
      userAgent,
      cookie,
    });
  }
}

async function probeIfMasterM3u8(tabId, url) {
  if (typeof tabId !== "number" || tabId < 0) return;
  if (!url || !/^https?:\/\//i.test(url)) return;
  if (isMasterUrlByPattern(url)) return;
  const list = tabMediaStreams.get(tabId);
  if (list) {
    const existing = list.find((item) => item.url === url);
    if (existing && existing.isMaster) return;
  }
  const cacheKey = `${tabId}|${url}`;
  if (masterSniffedUrls.has(cacheKey)) return;
  if (masterSniffedUrls.size > 500) {
    const keys = Array.from(masterSniffedUrls).slice(0, 250);
    for (const k of keys) masterSniffedUrls.delete(k);
  }
  masterSniffedUrls.add(cacheKey);
  try {
    const resp = await fetchWithTimeout(
      url,
      { method: "GET", credentials: "omit", cache: "no-store" },
      1500
    );
    if (!resp || !resp.ok) return;
    const text = await resp.text();
    if (/#EXT-X-STREAM-INF/i.test(text || "")) {
      recordMediaStream(tabId, url, "hls", { isMaster: true });
    }
  } catch (_err) {
    // Ignore CORS / timeout / réseau
  }
}

function handleWebRequestCompleted(details) {
  if (!details || typeof details.url !== "string") return;
  const saved = details.requestId ? requestHeadersByReqId.get(details.requestId) : null;
  if (details.requestId) {
    requestHeadersByReqId.delete(details.requestId);
  }

  const tabId = typeof details.tabId === "number" ? details.tabId : -1;
  if (tabId < 0) return;

  const statusCode = Number(details.statusCode || 0);
  if (statusCode && (statusCode < 200 || statusCode >= 300)) return;

  const contentType = extractHeaderValue(details.responseHeaders, "content-type");
  if (isImageOrProxyUrl(details.url) || isAllowedMediaContentType(contentType, details.url) === false) {
    purgeMediaStream(tabId, details.url);
    return;
  }
  const urlMatch = isCandidateMediaUrl(details.url, contentType);
  const ctMatch = !IGNORE_SEGMENT_RE.test(details.url) && isAllowedMediaContentType(contentType, details.url) === true;

  if (urlMatch || ctMatch) {
    const kind = detectStreamKind(details.url, contentType);
    const referer =
      (saved && saved.referer) || details.initiator || details.documentUrl || "";
    const origin = (saved && saved.origin) || "";
    const userAgent = (saved && saved.userAgent) || "";
    const cookie = (saved && saved.cookie) || "";
    recordMediaStream(tabId, details.url, kind, {
      referer,
      origin,
      userAgent,
      cookie,
      contentType,
    });
    if (kind === "hls" && !isMasterUrlByPattern(details.url)) {
      probeIfMasterM3u8(tabId, details.url).catch(() => {});
    }
  }
}

function handleWebRequestError(details) {
  if (details && details.requestId) {
    requestHeadersByReqId.delete(details.requestId);
  }
}

function setupWebRequestListeners() {
  if (!chrome || !chrome.webRequest) return;
  const filter = { urls: ["<all_urls>"] };

  if (chrome.webRequest.onBeforeSendHeaders) {
    try {
      chrome.webRequest.onBeforeSendHeaders.addListener(
        handleBeforeSendHeaders,
        filter,
        ["requestHeaders", "extraHeaders"]
      );
    } catch (_err) {
      try {
        chrome.webRequest.onBeforeSendHeaders.addListener(
          handleBeforeSendHeaders,
          filter,
          ["requestHeaders"]
        );
      } catch (_err2) {
        // ignore
      }
    }
  }

  if (chrome.webRequest.onCompleted) {
    try {
      chrome.webRequest.onCompleted.addListener(
        handleWebRequestCompleted,
        filter,
        ["responseHeaders"]
      );
    } catch (_err) {
      try {
        chrome.webRequest.onCompleted.addListener(handleWebRequestCompleted, filter);
      } catch (_err2) {
        // ignore
      }
    }
  }

  if (chrome.webRequest.onErrorOccurred) {
    try {
      chrome.webRequest.onErrorOccurred.addListener(handleWebRequestError, filter);
    } catch (_err) {
      // ignore
    }
  }
}

async function checkBridgeStatus() {
  let lastErr = "";
  for (let attempt = 0; attempt < 2; attempt++) {
    for (const base of BRIDGE_BASES) {
      try {
        const resp = await fetchWithTimeout(
          `${base}/status`,
          { method: "GET", mode: "cors", credentials: "omit", cache: "no-store" },
          3500
        );
        if (!resp.ok) {
          lastErr = `HTTP ${resp.status} sur ${base}`;
          continue;
        }
        const data = await resp.json();
        if (data && data.ok) {
          return {
            ok: true,
            connected: true,
            version: String(data.version || ""),
            base,
            detail: "",
          };
        }
        lastErr = `Réponse inattendue de ${base}`;
      } catch (err) {
        lastErr = String((err && err.message) || err || `Connexion refusée sur ${base}`);
      }
    }
    if (attempt === 0) await sleepMs(500);
  }
  return { ok: false, connected: false, version: "", base: "", detail: lastErr };
}

async function enqueueUrl(url, title = "", source = "browser_ext", showNotifOnFail = true, extraMeta = {}) {
  const cleanUrl = String(url || "").trim();
  if (!/^https?:\/\//i.test(cleanUrl)) {
    return { ok: false, error: "URL invalide (http:// ou https:// requis).", detail: "URL non http/https" };
  }
  let lastErr = "";
  const payload = {
    url: cleanUrl,
    title: String(title || "").trim(),
    source: String(source || "browser_ext"),
  };
  if (extraMeta && typeof extraMeta === "object") {
    if (extraMeta.referer) payload.referer = String(extraMeta.referer).trim();
    if (extraMeta.user_agent) payload.user_agent = String(extraMeta.user_agent).trim();
    if (extraMeta.page_url) payload.page_url = String(extraMeta.page_url).trim();
    if (extraMeta.master_url) payload.master_url = String(extraMeta.master_url).trim();
    if (extraMeta.media_url) payload.media_url = String(extraMeta.media_url).trim();
    if (extraMeta.headers && typeof extraMeta.headers === "object") {
      payload.headers = extraMeta.headers;
    }
  }
  const body = JSON.stringify(payload);
  for (let attempt = 0; attempt < 3; attempt++) {
    for (const base of BRIDGE_BASES) {
      try {
        const resp = await fetchWithTimeout(
          `${base}/enqueue`,
          {
            method: "POST",
            mode: "cors",
            credentials: "omit",
            headers: { "Content-Type": "application/json" },
            body,
            cache: "no-store",
          },
          5000
        );
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.ok) {
          return { ok: true, queued: true, url: cleanUrl, base, referer: payload.referer || "" };
        }
        lastErr = data.error || `HTTP ${resp.status} sur ${base}`;
      } catch (err) {
        lastErr = String((err && err.message) || err || `Connexion refusée sur ${base}`);
      }
    }
    if (attempt < 2) await sleepMs(400);
  }
  const st = await checkBridgeStatus().catch(() => null);
  const exactDetail = (st && st.connected)
    ? `Pont actif mais /enqueue a échoué : ${lastErr}`
    : (lastErr || (st && st.detail) || "Connexion refusée sur 127.0.0.1:47895");
  if (showNotifOnFail) {
    notifyUser(
      "NetDrop PC — Erreur pont local",
      st && st.connected ? exactDetail : `Ouvrez NetDrop sur votre PC (${exactDetail}).`
    );
  }
  return {
    ok: false,
    offline: !(st && st.connected),
    error: st && st.connected ? "Erreur d'envoi vers NetDrop PC." : "Ouvrez NetDrop sur votre PC pour lancer le téléchargement.",
    detail: exactDetail,
  };
}

function cleanPageTitle(rawTitle) {
  let t = String(rawTitle || "").trim();
  t = t.replace(/^\(\d+\)\s*/, "").trim();
  if (/^(?:embed|player|video|index|master|playlist)$/i.test(t)) return "";
  return t;
}

async function resolveEnqueueTarget(message, sender) {
  const senderTab = sender && sender.tab ? sender.tab : null;
  let tabId = senderTab && typeof senderTab.id === "number" ? senderTab.id : -1;
  if (tabId < 0 && typeof message.tabId === "number") {
    tabId = message.tabId;
  }

  let tabUrl = senderTab && senderTab.url ? senderTab.url : "";
  let tabTitle = senderTab && senderTab.title ? senderTab.title : "";
  if (tabId >= 0 && (!tabUrl || !tabTitle) && chrome.tabs && chrome.tabs.get) {
    try {
      const tabInfo = await new Promise((resolve) => {
        chrome.tabs.get(tabId, (t) => resolve(chrome.runtime.lastError ? null : t));
      });
      if (tabInfo) {
        tabUrl = tabInfo.url || tabUrl;
        tabTitle = tabInfo.title || tabTitle;
      }
    } catch (_err) {
      // ignore
    }
  }

  const rawUrl = String(message.url || "").trim();
  const postUrl = isFacebookCanonicalVideoUrl(message.postUrl || "") ? String(message.postUrl).trim() : "";
  const isFacebook = isFacebookPageUrl(tabUrl) || isFacebookPageUrl(rawUrl) || Boolean(postUrl);
  const isKnownPlatform = isKnownVideoPlatformUrl(tabUrl) || isKnownVideoPlatformUrl(rawUrl);
  const bestStream = (!isKnownPlatform || isFacebook) ? getBestStreamForTab(tabId) : null;
  const hlsPair = !isKnownPlatform ? getHlsPairForTab(tabId) : { master: null, media: null };
  const bestTitle = cleanPageTitle(message.title) || cleanPageTitle(tabTitle) || tabTitle || message.title || "";

  if (isFacebook) {
    const referer = (bestStream && bestStream.referer) || message.referer || tabUrl || "";
    const userAgent = (bestStream && bestStream.userAgent) || "";
    const headers = { ...((bestStream && bestStream.headers) || {}) };
    if (referer && !headers.Referer) headers.Referer = referer;
    if (userAgent && !headers["User-Agent"]) headers["User-Agent"] = userAgent;
    if (bestStream && bestStream.cookie && !headers.Cookie) headers.Cookie = bestStream.cookie;
    const canonicalPage = postUrl || tabUrl || rawUrl;

    if (isFacebookSearchOrFeedUrl(tabUrl) && postUrl) {
      return {
        url: postUrl,
        title: bestTitle,
        meta: {
          referer,
          user_agent: userAgent,
          page_url: postUrl,
          headers,
        },
      };
    }

    if (bestStream && bestStream.url && !bestStream.isDash && !isImageOrProxyUrl(bestStream.url)) {
      return {
        url: stripPartialByteParams(bestStream.url),
        title: bestTitle,
        meta: {
          referer,
          user_agent: userAgent,
          page_url: canonicalPage,
          headers,
        },
      };
    }
    return {
      url: postUrl || (isImageOrProxyUrl(rawUrl) ? canonicalPage : (tabUrl || rawUrl)),
      title: bestTitle,
      meta: {
        referer,
        user_agent: userAgent,
        page_url: canonicalPage,
        headers,
      },
    };
  }

  if (bestStream && bestStream.url && !isFacebook) {
    const primaryStream = hlsPair.master || bestStream;
    const referer = primaryStream.referer || bestStream.referer || message.referer || tabUrl || "";
    const userAgent = primaryStream.userAgent || bestStream.userAgent || "";
    const headers = { ...(bestStream.headers || {}), ...(primaryStream.headers || {}) };
    if (referer && !headers.Referer) headers.Referer = referer;
    if (userAgent && !headers["User-Agent"]) headers["User-Agent"] = userAgent;
    const meta = {
      referer,
      user_agent: userAgent,
      page_url: tabUrl || rawUrl,
      headers,
    };
    if (hlsPair.master && hlsPair.master.url) meta.master_url = hlsPair.master.url;
    if (hlsPair.media && hlsPair.media.url) meta.media_url = hlsPair.media.url;
    return {
      url: primaryStream.url,
      title: bestTitle,
      meta,
    };
  }

  const fallbackRef = String(message.referer || tabUrl || "").trim();
  const fallbackHeaders = {};
  if (fallbackRef) fallbackHeaders.Referer = fallbackRef;
  return {
    url: rawUrl,
    title: bestTitle,
    meta: {
      referer: fallbackRef,
      page_url: tabUrl || rawUrl,
      headers: fallbackHeaders,
    },
  };
}

function handleClaimFloatButton(message, sender) {
  const tabId = sender && sender.tab && typeof sender.tab.id === "number" ? sender.tab.id : -1;
  if (tabId < 0) return { allow: true };
  const frameId = sender && typeof sender.frameId === "number" ? sender.frameId : 0;
  const isTop = frameId === 0;
  const hasVideo = Boolean(message.hasVideo);
  const area = Number(message.area || 0);
  const now = Date.now();

  const cur = activeButtonFrameByTab.get(tabId);
  if (cur && cur.frameId !== frameId && (now - cur.ts) < CLAIM_TTL_MS) {
    // Préférer une frame ayant une vraie balise <video> (notamment un iframe lecteur),
    // puis la plus grande surface.
    let takeOver = false;
    if (hasVideo && !cur.hasVideo) {
      takeOver = true;
    } else if (hasVideo === cur.hasVideo) {
      if (!isTop && cur.isTop && hasVideo) {
        takeOver = true;
      } else if (isTop === cur.isTop && area > cur.area * 1.1) {
        takeOver = true;
      }
    }
    if (!takeOver) {
      return { allow: false };
    }
    // Demander à l'ancienne frame de masquer son bouton immédiatement
    if (chrome.tabs && chrome.tabs.sendMessage) {
      try {
        chrome.tabs.sendMessage(tabId, { type: "hide_float_button" }, { frameId: cur.frameId }, () => {
          void chrome.runtime.lastError;
        });
      } catch (_err) {
        // ignore
      }
    }
  }

  activeButtonFrameByTab.set(tabId, { frameId, isTop, hasVideo, area, ts: now });
  return { allow: true };
}

function handleReleaseFloatButton(sender) {
  const tabId = sender && sender.tab && typeof sender.tab.id === "number" ? sender.tab.id : -1;
  const frameId = sender && typeof sender.frameId === "number" ? sender.frameId : 0;
  if (tabId < 0) return;
  const cur = activeButtonFrameByTab.get(tabId);
  if (cur && cur.frameId === frameId) {
    activeButtonFrameByTab.delete(tabId);
  }
}

async function reinjectVideoTabs() {
  if (!chrome.scripting || !chrome.tabs) return;
  try {
    const tabs = await chrome.tabs.query({ url: ["http://*/*", "https://*/*"] });
    for (const tab of tabs) {
      if (!tab || typeof tab.id !== "number" || !tab.url) continue;
      if (!isKnownVideoPlatformUrl(tab.url)) continue;
      try {
        await chrome.scripting.insertCSS({ target: { tabId: tab.id }, files: ["content.css"] });
      } catch (_cssErr) {
        // Ignore les onglets protégés
      }
      try {
        await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["content.js"] });
      } catch (_jsErr) {
        // Ignore les onglets protégés
      }
    }
  } catch (_err) {
    // ignore
  }
}

function setupContextMenuAndDefaults() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: "Télécharger cette vidéo / ce lien avec NetDrop",
      contexts: ["page", "video", "link"],
    });
  });
  chrome.storage.local.get(["showFloatingButton"], (res) => {
    if (typeof res.showFloatingButton === "undefined") {
      chrome.storage.local.set({ showFloatingButton: true });
    }
  });
}

setupWebRequestListeners();

if (chrome.tabs && chrome.tabs.onRemoved) {
  chrome.tabs.onRemoved.addListener((tabId) => {
    tabMediaStreams.delete(tabId);
    activeButtonFrameByTab.delete(tabId);
    clearMasterSniffCacheForTab(tabId);
  });
}

if (chrome.tabs && chrome.tabs.onUpdated) {
  chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
    if (changeInfo && (changeInfo.status === "loading" || changeInfo.url)) {
      if (changeInfo.url) {
        tabMediaStreams.delete(tabId);
        activeButtonFrameByTab.delete(tabId);
        clearMasterSniffCacheForTab(tabId);
      } else if (changeInfo.status === "loading") {
        activeButtonFrameByTab.delete(tabId);
      }
    }
  });
}

chrome.runtime.onInstalled.addListener(() => {
  setupContextMenuAndDefaults();
  reinjectVideoTabs();
  checkBridgeStatus().catch(() => {});
});

chrome.runtime.onStartup.addListener(() => {
  setupContextMenuAndDefaults();
  reinjectVideoTabs();
  checkBridgeStatus().catch(() => {});
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== MENU_ID) return;
  const candidateUrl = info.srcUrl || info.linkUrl || info.pageUrl || (tab && tab.url) || "";
  const title = (tab && tab.title) || "";
  const resolved = await resolveEnqueueTarget(
    { url: candidateUrl, title, tabId: tab && tab.id, referer: (tab && tab.url) || "" },
    { tab }
  );
  const res = await enqueueUrl(resolved.url, resolved.title, "context_menu", true, resolved.meta);
  if (res.ok) {
    notifyUser("NetDrop", "Flux envoyé à NetDrop PC pour analyse.");
  }
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || typeof message !== "object") return false;

  if (message.type === "status") {
    checkBridgeStatus().then(sendResponse);
    return true;
  }

  if (message.type === "get_detected_stream") {
    const tabId = sender && sender.tab && typeof sender.tab.id === "number"
      ? sender.tab.id
      : (typeof message.tabId === "number" ? message.tabId : -1);
    sendResponse({ ok: true, stream: getBestStreamForTab(tabId) });
    return false;
  }

  if (message.type === "claim_float_button") {
    sendResponse(handleClaimFloatButton(message, sender));
    return false;
  }

  if (message.type === "release_float_button") {
    handleReleaseFloatButton(sender);
    sendResponse({ ok: true });
    return false;
  }

  if (message.type === "enqueue") {
    resolveEnqueueTarget(message, sender)
      .then((resolved) =>
        enqueueUrl(
          resolved.url,
          resolved.title,
          message.source || "browser_ext",
          message.notifyOnFail !== false,
          resolved.meta
        )
      )
      .then(sendResponse);
    return true;
  }

  return false;
});
