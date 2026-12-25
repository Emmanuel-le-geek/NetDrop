"use strict";

const BRIDGE_BASES = ["http://127.0.0.1:47895", "http://localhost:47895"];
const MENU_ID = "netdrop-download-media";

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

async function enqueueUrl(url, title = "", source = "browser_ext", showNotifOnFail = true) {
  const cleanUrl = String(url || "").trim();
  if (!/^https?:\/\//i.test(cleanUrl)) {
    return { ok: false, error: "URL invalide (http:// ou https:// requis).", detail: "URL non http/https" };
  }
  let lastErr = "";
  const body = JSON.stringify({
    url: cleanUrl,
    title: String(title || "").trim(),
    source: String(source || "browser_ext"),
  });
  for (let attempt = 0; attempt < 2; attempt++) {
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
          4500
        );
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.ok) {
          return { ok: true, queued: true, url: cleanUrl, base };
        }
        lastErr = data.error || `HTTP ${resp.status} sur ${base}`;
      } catch (err) {
        lastErr = String((err && err.message) || err || `Connexion refusée sur ${base}`);
      }
    }
    if (attempt === 0) await sleepMs(500);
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

const VIDEO_HOST_RE =
  /(?:^|\.)(?:youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|instagram\.com|vimeo\.com|twitter\.com|x\.com|twitch\.tv|dailymotion\.com)$/i;

async function reinjectVideoTabs() {
  if (!chrome.scripting || !chrome.tabs) return;
  try {
    const tabs = await chrome.tabs.query({ url: ["http://*/*", "https://*/*"] });
    for (const tab of tabs) {
      if (!tab || typeof tab.id !== "number" || !tab.url) continue;
      let host = "";
      try {
        host = new URL(tab.url).hostname.replace(/^www\./i, "");
      } catch (_err) {
        continue;
      }
      if (!VIDEO_HOST_RE.test(host)) continue;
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
  const res = await enqueueUrl(candidateUrl, title, "context_menu", true);
  if (res.ok) {
    notifyUser("NetDrop", "Lien envoyé à NetDrop PC pour analyse.");
  }
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!message || typeof message !== "object") return false;

  if (message.type === "status") {
    checkBridgeStatus().then(sendResponse);
    return true;
  }

  if (message.type === "enqueue") {
    enqueueUrl(
      message.url,
      message.title || "",
      message.source || "browser_ext",
      message.notifyOnFail !== false
    ).then(sendResponse);
    return true;
  }

  return false;
});
