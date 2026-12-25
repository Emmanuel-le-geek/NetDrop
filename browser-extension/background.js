"use strict";

const BRIDGE_BASE = "http://127.0.0.1:47895";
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

async function checkBridgeStatus() {
  try {
    const resp = await fetchWithTimeout(`${BRIDGE_BASE}/status`, { method: "GET" }, 2000);
    if (!resp.ok) {
      return { ok: false, connected: false, version: "" };
    }
    const data = await resp.json();
    return {
      ok: Boolean(data && data.ok),
      connected: Boolean(data && data.ok),
      version: String((data && data.version) || ""),
    };
  } catch (_err) {
    return { ok: false, connected: false, version: "" };
  }
}

async function enqueueUrl(url, title = "", source = "browser_ext", showNotifOnFail = true) {
  const cleanUrl = String(url || "").trim();
  if (!/^https?:\/\//i.test(cleanUrl)) {
    return { ok: false, error: "URL invalide (http:// ou https:// requis)." };
  }
  try {
    const resp = await fetchWithTimeout(
      `${BRIDGE_BASE}/enqueue`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: cleanUrl,
          title: String(title || "").trim(),
          source: String(source || "browser_ext"),
        }),
      },
      4000
    );
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      return { ok: false, error: data.error || `Erreur HTTP ${resp.status}` };
    }
    return { ok: true, queued: true, url: cleanUrl };
  } catch (_err) {
    if (showNotifOnFail) {
      notifyUser(
        "NetDrop PC non détecté",
        "Ouvrez NetDrop sur votre PC pour lancer le téléchargement."
      );
    }
    return {
      ok: false,
      offline: true,
      error: "Ouvrez NetDrop sur votre PC pour lancer le téléchargement.",
    };
  }
}

chrome.runtime.onInstalled.addListener(() => {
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
