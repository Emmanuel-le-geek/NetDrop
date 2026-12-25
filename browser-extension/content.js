(function () {
  "use strict";

  // Nettoyage propre lors d'une réinjection ou d'un rechargement de l'extension
  if (typeof window.__NETDROP_CLEANUP__ === "function") {
    try {
      window.__NETDROP_CLEANUP__();
    } catch (_err) {
      // ignore
    }
  }

  const MIN_WIDTH = 250;
  const MIN_HEIGHT = 140;
  const PLATFORM_RE =
    /(?:^|\.)(?:youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|instagram\.com|vimeo\.com|twitter\.com|x\.com|twitch\.tv|dailymotion\.com)$/i;
  const DIRECT_VIDEO_RE = /\.(?:mp4|webm|mov|m4v|mkv|m3u8)(?:[?#]|$)/i;

  let featureEnabled = true;
  let dismissedForUrl = new Set();
  let lastUrl = location.href;
  let activeVideo = null;
  let floatWrap = null;
  let mainBtn = null;
  let mainLabel = null;
  let statusResetTimer = null;
  let scanScheduled = false;

  function isKnownVideoPlatform() {
    return PLATFORM_RE.test(location.hostname.replace(/^www\./i, ""));
  }

  function resolveTargetUrl(videoEl) {
    if (isKnownVideoPlatform()) {
      return location.href;
    }
    if (videoEl) {
      const src = videoEl.currentSrc || videoEl.src || "";
      if (/^https?:\/\//i.test(src) && DIRECT_VIDEO_RE.test(src)) {
        return src;
      }
      const sourceEl = videoEl.querySelector("source[src]");
      if (sourceEl) {
        const s = sourceEl.getAttribute("src") || "";
        if (/^https?:\/\//i.test(s) && DIRECT_VIDEO_RE.test(s)) {
          return s;
        }
      }
    }
    return location.href;
  }

  function findBestVideoElement() {
    const candidates = Array.from(document.querySelectorAll("video"));
    let best = null;
    let bestArea = 0;

    for (const v of candidates) {
      const rect = v.getBoundingClientRect();
      if (rect.width < MIN_WIDTH || rect.height < MIN_HEIGHT) continue;
      if (rect.bottom <= 20 || rect.top >= window.innerHeight - 20) continue;
      if (rect.right <= 20 || rect.left >= window.innerWidth - 20) continue;
      const area = rect.width * rect.height;
      if (area > bestArea) {
        bestArea = area;
        best = v;
      }
    }

    // Secours pour les conteneurs de lecteurs connus (YouTube, X, etc.)
    if (!best && isKnownVideoPlatform()) {
      const selectors = [
        "#movie_player",
        "ytd-player",
        '[data-testid="videoPlayer"]',
        ".vp-video-wrapper",
      ];
      for (const sel of selectors) {
        const el = document.querySelector(sel);
        if (!el) continue;
        const rect = el.getBoundingClientRect();
        if (rect.width >= MIN_WIDTH && rect.height >= MIN_HEIGHT && rect.bottom > 20 && rect.top < window.innerHeight - 20) {
          return el;
        }
      }
    }

    return best;
  }

  function ensureButton() {
    if (floatWrap) return floatWrap;

    floatWrap = document.createElement("div");
    floatWrap.className = "netdrop-float-btn nd-hidden";
    floatWrap.setAttribute("data-netdrop-ui", "1");

    mainBtn = document.createElement("button");
    mainBtn.type = "button";
    mainBtn.className = "netdrop-float-main";
    mainBtn.title = "Envoyer cette vidéo vers NetDrop PC";
    mainBtn.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">' +
      '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/>' +
      "</svg>";

    mainLabel = document.createElement("span");
    mainLabel.textContent = "Télécharger avec NetDrop";
    mainBtn.appendChild(mainLabel);

    mainBtn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      sendCurrentVideo();
    });

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "netdrop-float-close";
    closeBtn.title = "Masquer ce bouton sur cette page";
    closeBtn.textContent = "×";
    closeBtn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      dismissedForUrl.add(location.href);
      hideButton();
    });

    floatWrap.appendChild(mainBtn);
    floatWrap.appendChild(closeBtn);
    document.documentElement.appendChild(floatWrap);
    return floatWrap;
  }

  function hideButton() {
    if (floatWrap) {
      floatWrap.classList.add("nd-hidden");
    }
  }

  function setButtonFeedback(text, cssClass) {
    if (!floatWrap || !mainLabel) return;
    if (statusResetTimer) clearTimeout(statusResetTimer);
    floatWrap.classList.remove("nd-sent", "nd-error");
    if (cssClass) floatWrap.classList.add(cssClass);
    mainLabel.textContent = text;
    statusResetTimer = setTimeout(() => {
      floatWrap.classList.remove("nd-sent", "nd-error");
      mainLabel.textContent = "Télécharger avec NetDrop";
    }, 2600);
  }

  function sendCurrentVideo(retryCount = 0) {
    const targetUrl = resolveTargetUrl(activeVideo);
    setButtonFeedback("Envoi…", "");
    try {
      if (!chrome || !chrome.runtime || !chrome.runtime.id) {
        if (mainBtn) mainBtn.title = "Extension rechargée — actualisez cet onglet.";
        setButtonFeedback("Actualisez la page", "nd-error");
        return;
      }
      chrome.runtime.sendMessage(
        {
          type: "enqueue",
          url: targetUrl,
          title: document.title || "",
          source: "browser_ext",
          notifyOnFail: true,
        },
        (resp) => {
          const lastErr = chrome.runtime.lastError;
          if (lastErr) {
            const msg = String(lastErr.message || "");
            if (/context invalidated/i.test(msg)) {
              if (mainBtn) mainBtn.title = "Extension rechargée — actualisez cet onglet.";
              setButtonFeedback("Actualisez la page", "nd-error");
              return;
            }
            if (retryCount < 2 && /could not establish connection|receiving end does not exist|message port closed/i.test(msg)) {
              setTimeout(() => sendCurrentVideo(retryCount + 1), 400);
              return;
            }
            if (mainBtn) mainBtn.title = `Erreur extension : ${msg}`;
            console.warn("[NetDrop] sendMessage error:", msg);
            setButtonFeedback("Réessayez", "nd-error");
            return;
          }
          if (!resp || !resp.ok) {
            const detail = (resp && resp.detail) ? String(resp.detail) : "";
            if (retryCount < 1 && !(resp && resp.offline)) {
              setTimeout(() => sendCurrentVideo(retryCount + 1), 400);
              return;
            }
            const label = (resp && resp.offline) ? "Ouvrez NetDrop PC" : "Réessayez";
            if (mainBtn) mainBtn.title = detail ? `NetDrop : ${detail}` : ((resp && resp.error) || label);
            console.warn("[NetDrop] enqueue failed:", resp);
            setButtonFeedback(label, "nd-error");
            return;
          }
          if (mainBtn) mainBtn.title = "Envoyer cette vidéo vers NetDrop PC";
          setButtonFeedback("Envoyé ✓", "nd-sent");
        }
      );
    } catch (err) {
      const msg = String((err && err.message) || err || "");
      if (/context invalidated/i.test(msg)) {
        if (mainBtn) mainBtn.title = "Extension rechargée — actualisez cet onglet.";
        setButtonFeedback("Actualisez la page", "nd-error");
      } else {
        if (mainBtn) mainBtn.title = `Erreur extension : ${msg}`;
        setButtonFeedback("Réessayez", "nd-error");
      }
    }
  }

  function positionButton() {
    if (!featureEnabled || dismissedForUrl.has(location.href)) {
      hideButton();
      return;
    }

    if (location.href !== lastUrl) {
      lastUrl = location.href;
    }

    const best = findBestVideoElement();
    activeVideo = best;
    if (!best) {
      hideButton();
      return;
    }

    const rect = best.getBoundingClientRect();
    const wrap = ensureButton();
    wrap.classList.remove("nd-hidden");

    const top = Math.max(8, Math.min(window.innerHeight - 40, rect.top + 10));
    const right = Math.max(8, window.innerWidth - rect.right + 10);
    wrap.style.top = `${Math.round(top)}px`;
    wrap.style.right = `${Math.round(right)}px`;
  }

  function scheduleScan() {
    if (scanScheduled) return;
    scanScheduled = true;
    requestAnimationFrame(() => {
      scanScheduled = false;
      positionButton();
    });
  }

  // Charger le réglage utilisateur
  try {
    chrome.storage.local.get(["showFloatingButton"], (res) => {
      if (typeof res.showFloatingButton === "boolean") {
        featureEnabled = res.showFloatingButton;
      }
      scheduleScan();
    });
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && changes.showFloatingButton) {
        featureEnabled = Boolean(changes.showFloatingButton.newValue);
        scheduleScan();
      }
    });
  } catch (_err) {
    // ignore
  }

  // Événements de navigation dynamique SPA (YouTube, TikTok, X, etc.)
  window.addEventListener("scroll", scheduleScan, { passive: true });
  window.addEventListener("resize", scheduleScan, { passive: true });
  window.addEventListener("popstate", scheduleScan);
  window.addEventListener("hashchange", scheduleScan);
  window.addEventListener("yt-navigate-finish", () => {
    setTimeout(scheduleScan, 350);
  });

  const observer = new MutationObserver(() => scheduleScan());
  if (document.documentElement) {
    observer.observe(document.documentElement, { childList: true, subtree: true });
  }

  // Vérification périodique légère pour les lecteurs chargés dynamiquement
  const pollTimer = setInterval(() => {
    if (location.href !== lastUrl) {
      lastUrl = location.href;
    }
    positionButton();
  }, 1500);

  window.__NETDROP_CLEANUP__ = () => {
    try { clearInterval(pollTimer); } catch (_e) {}
    try { observer.disconnect(); } catch (_e) {}
    try { if (statusResetTimer) clearTimeout(statusResetTimer); } catch (_e) {}
    try { window.removeEventListener("scroll", scheduleScan); } catch (_e) {}
    try { window.removeEventListener("resize", scheduleScan); } catch (_e) {}
    try { window.removeEventListener("popstate", scheduleScan); } catch (_e) {}
    try { window.removeEventListener("hashchange", scheduleScan); } catch (_e) {}
    try { if (floatWrap && floatWrap.parentNode) floatWrap.parentNode.removeChild(floatWrap); } catch (_e) {}
    floatWrap = null;
  };
})();
