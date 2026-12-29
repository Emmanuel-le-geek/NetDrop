(function () {
  "use strict";

  var REPO = "Emmanuel-le-geek/NetDrop";
  var API_LATEST = "https://api.github.com/repos/" + REPO + "/releases/latest";
  var BASE_DL = "https://github.com/" + REPO + "/releases/latest/download/";

  // Whitelist stricte : aucune version portable exposée
  var ALLOWED_ASSETS = {
    windows: {
      name: "NetDrop_Setup.exe",
      url: BASE_DL + "NetDrop_Setup.exe",
      size: 0
    },
    android: {
      name: "NetDrop.apk",
      url: BASE_DL + "NetDrop.apk",
      size: 0
    },
    macArm: {
      name: "NetDrop-macOS-arm64.dmg",
      url: BASE_DL + "NetDrop-macOS-arm64.dmg",
      size: 0
    },
    macIntel: {
      name: "NetDrop-macOS-x86_64.dmg",
      url: BASE_DL + "NetDrop-macOS-x86_64.dmg",
      size: 0
    }
  };

  function formatSizeMb(bytes) {
    var b = Number(bytes);
    if (!isFinite(b) || b <= 0) return "";
    var mb = b / (1024 * 1024);
    return mb.toFixed(1).replace(".", ",") + " Mo";
  }

  function detectOS() {
    var ua = (navigator.userAgent || "").toLowerCase();
    var plat = (navigator.platform || "").toLowerCase();
    if (/android/.test(ua)) return "android";
    if (/iphone|ipad|ipod/.test(ua)) return "ios";
    if (/mac/.test(plat) || /mac os x/.test(ua)) return "macos";
    if (/win/.test(plat) || /windows/.test(ua)) return "windows";
    return "windows";
  }

  function setText(id, value) {
    var el = document.getElementById(id);
    if (el && value) el.textContent = value;
  }

  function setHref(id, url) {
    var el = document.getElementById(id);
    if (el && url) el.setAttribute("href", url);
  }

  function applyPrimaryCTA(os) {
    var labelEl = document.getElementById("hero-primary-label");
    var metaEl = document.getElementById("hero-primary-meta");
    var btnEl = document.getElementById("hero-primary-dl");
    var navCta = document.getElementById("nav-cta-dl");

    var map = {
      windows: {
        label: "Télécharger pour Windows",
        asset: ALLOWED_ASSETS.windows,
        fallbackMeta: "NetDrop_Setup.exe • Windows 10 / 11"
      },
      android: {
        label: "Télécharger pour Android",
        asset: ALLOWED_ASSETS.android,
        fallbackMeta: "NetDrop.apk • Android 8+"
      },
      macos: {
        label: "Télécharger pour macOS",
        asset: ALLOWED_ASSETS.macArm,
        fallbackMeta: "NetDrop-macOS-arm64.dmg • Apple Silicon"
      },
      ios: {
        label: "Partager avec iPhone via QR",
        asset: { url: "#telecharger", size: 0 },
        fallbackMeta: "Aucune application requise sur iPhone"
      }
    };

    var chosen = map[os] || map.windows;
    if (labelEl) labelEl.textContent = chosen.label;
    if (btnEl) btnEl.setAttribute("href", chosen.asset.url);
    if (navCta && os !== "ios") navCta.setAttribute("href", chosen.asset.url);

    if (metaEl) {
      var sz = formatSizeMb(chosen.asset.size);
      metaEl.textContent = sz ? chosen.fallbackMeta + " • " + sz : chosen.fallbackMeta;
    }

    var cards = document.querySelectorAll("[data-os-card]");
    cards.forEach(function (card) {
      var targetOs = card.getAttribute("data-os-card");
      card.classList.toggle("is-recommended", targetOs === os);
    });
  }

  function applyReleaseData(versionTag, publishedAt) {
    if (versionTag) {
      var clean = versionTag.charAt(0).toLowerCase() === "v" ? versionTag : "v" + versionTag;
      setText("release-version-badge", clean);
      setText("nav-version-badge", clean);
      setText("dl-section-version", clean);
    }

    if (publishedAt) {
      try {
        var dt = new Date(publishedAt);
        var formatted = dt.toLocaleDateString("fr-FR", {
          day: "numeric",
          month: "long",
          year: "numeric"
        });
        setText("release-date-label", "Publiée le " + formatted + " • Liens directs officiels mis à jour automatiquement.");
      } catch (_err) {
        // ignore
      }
    }

    setHref("dl-win-btn", ALLOWED_ASSETS.windows.url);
    setHref("dl-and-btn", ALLOWED_ASSETS.android.url);
    setHref("dl-mac-arm-btn", ALLOWED_ASSETS.macArm.url);
    setHref("dl-mac-intel-btn", ALLOWED_ASSETS.macIntel.url);
    setHref("link-win-secondary", ALLOWED_ASSETS.windows.url);
    setHref("link-and-secondary", ALLOWED_ASSETS.android.url);
    setHref("link-mac-secondary", ALLOWED_ASSETS.macArm.url);

    var winSz = formatSizeMb(ALLOWED_ASSETS.windows.size);
    var andSz = formatSizeMb(ALLOWED_ASSETS.android.size);
    var macArmSz = formatSizeMb(ALLOWED_ASSETS.macArm.size);
    var macIntelSz = formatSizeMb(ALLOWED_ASSETS.macIntel.size);

    if (winSz) setText("size-win", winSz);
    if (andSz) setText("size-and", andSz);
    if (macArmSz) setText("size-mac-arm", macArmSz);
    if (macIntelSz) setText("size-mac-intel", macIntelSz);
    if (macArmSz || macIntelSz) setText("size-mac", macArmSz || macIntelSz);

    applyPrimaryCTA(detectOS());
  }

  function fetchLatestRelease() {
    if (typeof fetch !== "function") return;
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    var timer = controller ? setTimeout(function () { controller.abort(); }, 5000) : null;

    fetch(API_LATEST, controller ? { signal: controller.signal } : undefined)
      .then(function (resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.json();
      })
      .then(function (data) {
        if (!data || typeof data !== "object") return;
        var assets = Array.isArray(data.assets) ? data.assets : [];
        assets.forEach(function (a) {
          var name = String((a && a.name) || "");
          var url = String((a && a.browser_download_url) || "");
          var size = Number((a && a.size) || 0);
          if (!url || !/^https:\/\//i.test(url)) return;

          // Filtrage strict : ignorer tout binaire portable
          if (name === ALLOWED_ASSETS.windows.name) {
            ALLOWED_ASSETS.windows.url = url;
            ALLOWED_ASSETS.windows.size = size;
          } else if (name === ALLOWED_ASSETS.android.name) {
            ALLOWED_ASSETS.android.url = url;
            ALLOWED_ASSETS.android.size = size;
          } else if (name === ALLOWED_ASSETS.macArm.name) {
            ALLOWED_ASSETS.macArm.url = url;
            ALLOWED_ASSETS.macArm.size = size;
          } else if (name === ALLOWED_ASSETS.macIntel.name) {
            ALLOWED_ASSETS.macIntel.url = url;
            ALLOWED_ASSETS.macIntel.size = size;
          }
        });
        applyReleaseData(String(data.tag_name || ""), String(data.published_at || ""));
      })
      .catch(function () {
        // Repli propre hors-ligne : les liens /releases/latest/download/ restent actifs
      })
      .finally(function () {
        if (timer) clearTimeout(timer);
      });
  }

  function setupPreviewImage() {
    var img = document.getElementById("hero-preview-img");
    var mockup = document.getElementById("hero-preview-mockup");
    if (!img || !mockup) return;

    function showReal() {
      img.classList.remove("is-hidden");
      mockup.classList.add("is-hidden");
    }

    function showMockup() {
      img.classList.add("is-hidden");
      mockup.classList.remove("is-hidden");
    }

    img.addEventListener("load", function () {
      if (img.naturalWidth > 0) showReal();
    });
    img.addEventListener("error", showMockup);

    if (img.complete) {
      if (img.naturalWidth > 0) showReal();
      else showMockup();
    }
  }

  function setupMobileMenu() {
    var toggle = document.getElementById("nav-toggle");
    var links = document.getElementById("nav-links");
    if (!toggle || !links) return;

    toggle.addEventListener("click", function () {
      var open = links.classList.toggle("is-open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });

    links.querySelectorAll("a").forEach(function (a) {
      a.addEventListener("click", function () {
        links.classList.remove("is-open");
        toggle.setAttribute("aria-expanded", "false");
      });
    });
  }

  function setupScrollReveal() {
    var els = document.querySelectorAll(".reveal");
    if (!els.length) return;
    if (typeof IntersectionObserver !== "function") {
      els.forEach(function (el) { el.classList.add("is-visible"); });
      return;
    }
    var obs = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          obs.unobserve(entry.target);
        }
      });
    }, { threshold: 0.1 });
    els.forEach(function (el) { obs.observe(el); });
  }

  setText("copy-year", String(new Date().getFullYear()));
  applyPrimaryCTA(detectOS());
  setupPreviewImage();
  setupMobileMenu();
  setupScrollReveal();
  fetchLatestRelease();
})();
