(function () {
  "use strict";

  const FLOAT_ID = "netdrop-float-btn-root";

  // Nettoyage propre lors d'une réinjection ou d'un rechargement de l'extension
  if (typeof window.__NETDROP_CLEANUP__ === "function") {
    try {
      window.__NETDROP_CLEANUP__();
    } catch (_err) {
      // ignore
    }
  }

  function removeDuplicateButtons(keepNode = null) {
    try {
      const nodes = document.querySelectorAll(`#${FLOAT_ID}, [data-netdrop-ui="1"]`);
      for (const node of nodes) {
        if (keepNode && node === keepNode) continue;
        if (node && node.parentNode) {
          node.parentNode.removeChild(node);
        }
      }
    } catch (_err) {
      // ignore
    }
  }

  removeDuplicateButtons(null);

  const MIN_WIDTH = 250;
  const MIN_HEIGHT = 140;
  const PLATFORM_RE =
    /(?:^|\.)(?:youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|instagram\.com|vimeo\.com|twitter\.com|x\.com|twitch\.tv|dailymotion\.com)$/i;
  const DIRECT_VIDEO_RE = /\.(?:mp4|webm|mov|m4v|mkv|m3u8|mpd)(?:[?#]|$)/i;

  let featureEnabled = true;
  let dismissedForUrl = new Set();
  let lastUrl = location.href;
  let activeVideo = null;
  let floatWrap = null;
  let mainBtn = null;
  let mainLabel = null;
  let statusResetTimer = null;
  let scanScheduled = false;
  let claimAllowed = true;
  let lastClaimCheckAt = 0;
  let lastStreamCheckAt = 0;
  let detectedStreamUrl = "";

  function isKnownVideoPlatform() {
    return PLATFORM_RE.test(location.hostname.replace(/^www\./i, ""));
  }

  function resolveTargetUrl(videoEl) {
    if (isKnownVideoPlatform()) {
      return location.href;
    }
    if (detectedStreamUrl && /^https?:\/\//i.test(detectedStreamUrl)) {
      return detectedStreamUrl;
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
    const existing = document.getElementById(FLOAT_ID);
    if (floatWrap && existing === floatWrap) {
      removeDuplicateButtons(floatWrap);
      return floatWrap;
    }
    if (existing) {
      removeDuplicateButtons(existing);
      floatWrap = existing;
      mainBtn = existing.querySelector(".netdrop-float-main");
      mainLabel = mainBtn ? mainBtn.querySelector("span") : null;
      return floatWrap;
    }

    removeDuplicateButtons(null);

    floatWrap = document.createElement("div");
    floatWrap.id = FLOAT_ID;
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
      hideButton(true);
    });

    floatWrap.appendChild(mainBtn);
    floatWrap.appendChild(closeBtn);
    document.documentElement.appendChild(floatWrap);
    return floatWrap;
  }

  function hideButton(releaseClaim = false) {
    if (floatWrap) {
      floatWrap.classList.add("nd-hidden");
    }
    if (releaseClaim) {
      try {
        if (chrome && chrome.runtime && chrome.runtime.id) {
          chrome.runtime.sendMessage({ type: "release_float_button" }, () => {
            void chrome.runtime.lastError;
          });
        }
      } catch (_err) {
        // ignore
      }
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

  function refreshDetectedStream() {
    if (isKnownVideoPlatform()) {
      detectedStreamUrl = "";
      return;
    }
    const now = Date.now();
    if (now - lastStreamCheckAt < 1200) return;
    lastStreamCheckAt = now;
    try {
      if (!chrome || !chrome.runtime || !chrome.runtime.id) return;
      chrome.runtime.sendMessage({ type: "get_detected_stream" }, (resp) => {
        if (chrome.runtime.lastError) return;
        const stream = resp && resp.stream ? resp.stream : null;
        if (stream && stream.url) {
          detectedStreamUrl = String(stream.url);
          if (mainBtn) {
            const labelKind = stream.kind === "hls" ? "HLS .m3u8" : (stream.kind === "dash" ? "DASH .mpd" : "Vidéo directe");
            mainBtn.title = `Envoyer le flux ${labelKind} détecté vers NetDrop PC`;
          }
        }
      });
    } catch (_err) {
      // ignore
    }
  }

  function requestFrameClaim(best, area) {
    const now = Date.now();
    if (now - lastClaimCheckAt < 1000) return;
    lastClaimCheckAt = now;
    try {
      if (!chrome || !chrome.runtime || !chrome.runtime.id) {
        claimAllowed = true;
        return;
      }
      chrome.runtime.sendMessage(
        {
          type: "claim_float_button",
          hasVideo: Boolean(best && best.tagName === "VIDEO"),
          area: Math.round(area || 0),
        },
        (resp) => {
          if (chrome.runtime.lastError) {
            claimAllowed = true;
            return;
          }
          claimAllowed = !(resp && resp.allow === false);
          if (!claimAllowed) {
            hideButton(false);
          }
        }
      );
    } catch (_err) {
      claimAllowed = true;
    }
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
          referer: location.href,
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
      hideButton(true);
      return;
    }

    if (location.href !== lastUrl) {
      lastUrl = location.href;
      detectedStreamUrl = "";
    }

    const best = findBestVideoElement();
    activeVideo = best;
    if (!best) {
      hideButton(true);
      return;
    }

    const rect = best.getBoundingClientRect();
    requestFrameClaim(best, rect.width * rect.height);
    if (!claimAllowed) {
      hideButton(false);
      return;
    }

    const wrap = ensureButton();
    wrap.classList.remove("nd-hidden");

    const top = Math.max(8, Math.min(window.innerHeight - 40, rect.top + 10));
    const right = Math.max(8, window.innerWidth - rect.right + 10);
    wrap.style.top = `${Math.round(top)}px`;
    wrap.style.right = `${Math.round(right)}px`;
    refreshDetectedStream();
  }

  function scheduleScan() {
    if (scanScheduled) return;
    scanScheduled = true;
    requestAnimationFrame(() => {
      scanScheduled = false;
      positionButton();
    });
  }

  // Charger le réglage utilisateur & écouter les ordres inter-frames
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
    if (chrome.runtime && chrome.runtime.onMessage) {
      chrome.runtime.onMessage.addListener((msg) => {
        if (msg && msg.type === "hide_float_button") {
          claimAllowed = false;
          hideButton(false);
        }
      });
    }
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
      detectedStreamUrl = "";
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
    removeDuplicateButtons(null);
    floatWrap = null;
  };
})();
