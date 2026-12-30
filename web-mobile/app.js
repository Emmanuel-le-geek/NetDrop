/* NetDrop Mobile — Interface & orchestration (Android / Capacitor) */
(function () {
  "use strict";

  var APP_VERSION = "2.11.28";

  function svgIcon(name, size) {
    var s = size || 14;
    var base = '<svg class="ui-svg" width="' + s + '" height="' + s + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">';
    var paths = {
      file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>',
      monitor: '<rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>',
      smartphone: '<rect x="5" y="2" width="14" height="20" rx="2" ry="2"/><line x1="12" y1="18" x2="12.01" y2="18"/>',
      download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>',
      check: '<polyline points="20 6 9 17 4 12"/>',
      zap: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>'
    };
    return base + (paths[name] || paths.file) + '</svg>';
  }
  var GITHUB_REPO = "Emmanuel-le-geek/NetDrop";
  var GITHUB_RELEASES_API = "https://api.github.com/repos/" + GITHUB_REPO + "/releases/latest";
  var GITHUB_RELEASES_LIST_API = "https://api.github.com/repos/" + GITHUB_REPO + "/releases?per_page=15";
  var APK_ASSET_NAME = "NetDrop.apk";
  var STORAGE_KEY = "netdrop_mobile_config_v1";
  var RECEIVED_KEY = "netdrop_mobile_received_v1";

  function generateDeviceId() {
    var alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
    function part() {
      var s = "";
      for (var i = 0; i < 4; i++) {
        s += alphabet.charAt(Math.floor(Math.random() * alphabet.length));
      }
      return s;
    }
    return "ND-" + part() + "-" + part();
  }

  function parseVersion(verStr) {
    var cleaned = String(verStr || "").trim().replace(/^[vV]+/, "");
    var nums = cleaned.match(/\d+/g);
    return nums ? nums.map(function (n) { return parseInt(n, 10); }) : [0];
  }

  function isNewerVersion(latest, current) {
    var lp = parseVersion(latest);
    var cp = parseVersion(current);
    var width = Math.max(lp.length, cp.length);
    for (var i = 0; i < width; i++) {
      var a = lp[i] || 0;
      var b = cp[i] || 0;
      if (a > b) return true;
      if (a < b) return false;
    }
    return false;
  }

  function formatBytes(numBytes) {
    var n = Number(numBytes || 0);
    if (n < 1024) return n + " o";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " Ko";
    if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(2) + " Mo";
    return (n / (1024 * 1024 * 1024)).toFixed(2) + " Go";
  }

  function formatEta(seconds) {
    if (seconds == null || seconds < 0 || !isFinite(seconds)) return "—";
    var total = Math.round(seconds);
    if (total < 60) return total + " s";
    var m = Math.floor(total / 60);
    var s = total % 60;
    return m + "m " + ("0" + s).slice(-2) + "s";
  }

  function normalizeConfig(parsed) {
    if (!parsed || typeof parsed !== "object") return null;
    var id = String(parsed.deviceId || "").trim();
    if (!id) return null;
    return {
      deviceId: id,
      deviceName: parsed.deviceName || "Android",
      peers: Array.isArray(parsed.peers) ? parsed.peers : []
    };
  }

  function loadConfigLocal() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      return raw ? normalizeConfig(JSON.parse(raw)) : null;
    } catch (_err) {
      return null;
    }
  }

  function saveConfigLocal(cfg) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(cfg));
    } catch (_err) {
      // ignore
    }
  }

  function saveConfig(cfg) {
    var jsonStr = JSON.stringify(cfg);
    saveConfigLocal(cfg);
    try {
      var prefs = window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.Preferences;
      if (prefs && prefs.set) {
        prefs.set({ key: STORAGE_KEY, value: jsonStr }).catch(function () {});
      }
    } catch (_err) {
      // ignore
    }
    try {
      var nativeStorage = window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.NetDropStorage;
      if (nativeStorage && nativeStorage.writeIdentityFile) {
        nativeStorage.writeIdentityFile({ value: jsonStr }).catch(function () {});
      }
    } catch (_err) {
      // ignore
    }
  }

  // Triple persistance : @capacitor/preferences -> fichier natif Directory.Data -> localStorage
  function loadConfigAsync() {
    var prefs = window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.Preferences;
    var nativeStorage = window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.NetDropStorage;

    var p1 = prefs && prefs.get
      ? prefs.get({ key: STORAGE_KEY })
          .then(function (r) { return r && r.value ? normalizeConfig(JSON.parse(r.value)) : null; })
          .catch(function () { return null; })
      : Promise.resolve(null);

    return p1.then(function (fromPrefs) {
      if (fromPrefs) {
        saveConfig(fromPrefs);
        return fromPrefs;
      }
      var p2 = nativeStorage && nativeStorage.readIdentityFile
        ? nativeStorage.readIdentityFile()
            .then(function (r) { return r && r.value ? normalizeConfig(JSON.parse(r.value)) : null; })
            .catch(function () { return null; })
        : Promise.resolve(null);
      return p2.then(function (fromFile) {
        if (fromFile) {
          saveConfig(fromFile);
          return fromFile;
        }
        var fromLocal = loadConfigLocal();
        if (fromLocal) {
          saveConfig(fromLocal);
          return fromLocal;
        }
        var created = {
          deviceId: generateDeviceId(),
          deviceName: "Android",
          peers: []
        };
        saveConfig(created);
        return created;
      });
    });
  }

  function loadReceivedMeta() {
    try {
      var raw = localStorage.getItem(RECEIVED_KEY);
      var parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch (_err) {
      return [];
    }
  }

  function saveReceivedMeta(items) {
    try {
      var clean = items.slice(0, 100).map(function (it) {
        return {
          id: it.id,
          name: it.name,
          size: it.size,
          mimeType: it.mimeType,
          senderName: it.senderName,
          sha256: it.sha256,
          savedPath: it.savedPath,
          contentUri: it.contentUri,
          timestamp: it.timestamp
        };
      });
      localStorage.setItem(RECEIVED_KEY, JSON.stringify(clean));
    } catch (_err) {
      // ignore
    }
  }

  // État applicatif (initialisé depuis Preferences -> Directory.Data -> localStorage)
  var config = loadConfigLocal() || {
    deviceId: "",
    deviceName: "Android",
    peers: []
  };
  var peerOnline = new Map();
  var lanPeers = new Map();
  var activeLanTransfers = new Map();
  var trialBannerDismissed = false;
  var signalingConnected = false;
  var lanModeEnabled = localStorage.getItem("netdrop_lan_mode") !== "0";
  var manualLanIps = [];
  try {
    var savedLanIps = JSON.parse(localStorage.getItem("netdrop_lan_ips") || "[]");
    if (Array.isArray(savedLanIps)) manualLanIps = savedLanIps.filter(Boolean);
  } catch (_e) {}
  var selectedPeerIds = new Set();
  var selectedFiles = [];
  var transfers = new Map();
  var receivedItems = loadReceivedMeta();
  var blobUrlsById = new Map();
  var blobsById = new Map();
  var renameTargetId = null;
  var latestApkRelease = null;
  var updatingApk = false;

  // Éléments DOM
  var sigDot = document.getElementById("sig-dot");
  var sigLabel = document.getElementById("sig-label");
  var btnCheckUpdate = document.getElementById("btn-check-update");
  var lblVersion = document.getElementById("lbl-version");
  var updateBanner = document.getElementById("update-banner");
  var updateBannerText = document.getElementById("update-banner-text");
  var btnUpdateApk = document.getElementById("btn-update-apk");
  var updateProgressWrap = document.getElementById("update-progress-wrap");
  var updateProgressFill = document.getElementById("update-progress-fill");
  var updateProgressLabel = document.getElementById("update-progress-label");

  var fileInput = document.getElementById("file-input");
  var selectedSummary = document.getElementById("selected-summary");
  var selectedSummaryText = document.getElementById("selected-summary-text");
  var selectedFilesList = document.getElementById("selected-files-list");
  var btnClearFiles = document.getElementById("btn-clear-files");
  var chkLanMode = document.getElementById("chk-lan-mode");
  var inputLanIp = document.getElementById("input-lan-ip");
  var btnLanPing = document.getElementById("btn-lan-ping");
  var btnLanScan = document.getElementById("btn-lan-scan");
  var lanStatusText = document.getElementById("lan-status-text");
  var btnSelectOnline = document.getElementById("btn-select-online");
  var sendPeersList = document.getElementById("send-peers-list");
  var btnSend = document.getElementById("btn-send");
  var transfersList = document.getElementById("transfers-list");
  var diagConsole = document.getElementById("diag-console");
  var btnDiagToggle = document.getElementById("btn-diag-toggle");
  var btnDiagCopy = document.getElementById("btn-diag-copy");
  var btnDiagClear = document.getElementById("btn-diag-clear");
  var diagLogs = [];
  var diagExpanded = false;

  var myDeviceIdEl = document.getElementById("my-device-id");
  var btnCopyId = document.getElementById("btn-copy-id");
  var btnCopyName = document.getElementById("btn-copy-name");
  var inputDeviceName = document.getElementById("input-device-name");
  var btnSaveIdentity = document.getElementById("btn-save-identity");
  var identityFeedback = document.getElementById("identity-feedback");

  var inputPeerId = document.getElementById("input-peer-id");
  var inputPeerName = document.getElementById("input-peer-name");
  var btnAddPeer = document.getElementById("btn-add-peer");
  var addPeerFeedback = document.getElementById("add-peer-feedback");
  var devicesPeersList = document.getElementById("devices-peers-list");
  var btnScanNearby = document.getElementById("btn-scan-nearby");
  var nearbyStatusText = document.getElementById("nearby-status-text");
  var nearbyDevicesList = document.getElementById("nearby-devices-list");
  var nearbyDevices = new Map();
  var ignoredNearbyIds = new Set();
  try {
    var savedIgnored = JSON.parse(localStorage.getItem("netdrop_ignored_nearby") || "[]");
    if (Array.isArray(savedIgnored)) savedIgnored.forEach(function (x) { if (x) ignoredNearbyIds.add(String(x).toUpperCase()); });
  } catch (_e) {}

  var receivedList = document.getElementById("received-list");
  var btnClearReceived = document.getElementById("btn-clear-received");
  var navReceivedBadge = document.getElementById("nav-received-badge");
  var receivedCountBadge = document.getElementById("received-count-badge");
  var unreadReceivedCount = 0;

  var btnOpenSettings = document.getElementById("btn-open-settings");
  var btnCloseSettings = document.getElementById("btn-close-settings");
  var settingsModal = document.getElementById("settings-modal");
  var settingsVersionLabel = document.getElementById("settings-version-label");

  var btnOpenAddDevice = document.getElementById("btn-open-add-device");
  var sendNearbyList = document.getElementById("send-nearby-list");
  var btnSendNearbyScan = document.getElementById("btn-send-nearby-scan");
  var btnOpenIphoneDrop = document.getElementById("btn-open-iphone-drop");
  var iphoneDropModal = document.getElementById("iphone-drop-modal");
  var btnCloseIphoneDrop = document.getElementById("btn-close-iphone-drop");
  var btnDropTabOnline = document.getElementById("btn-drop-tab-online");
  var btnDropTabOffline = document.getElementById("btn-drop-tab-offline");
  var dropPaneOnline = document.getElementById("drop-pane-online");
  var dropPaneOffline = document.getElementById("drop-pane-offline");
  var dropOnlineDot = document.getElementById("drop-online-dot");
  var dropOnlineStatus = document.getElementById("drop-online-status");
  var dropOnlineQr = document.getElementById("drop-online-qr");
  var dropOnlineUrl = document.getElementById("drop-online-url");
  var btnDropOnlineCopy = document.getElementById("btn-drop-online-copy");
  var btnDropOnlineRefresh = document.getElementById("btn-drop-online-refresh");
  var btnDropOnlineSend = document.getElementById("btn-drop-online-send");
  var btnDropOpenHotspot = document.getElementById("btn-drop-open-hotspot");
  var dropOfflineError = document.getElementById("drop-offline-error");
  var dropOfflineQrWrap = document.getElementById("drop-offline-qr-wrap");
  var dropOfflineQr = document.getElementById("drop-offline-qr");
  var dropOfflineUrl = document.getElementById("drop-offline-url");
  var btnDropOfflineCopy = document.getElementById("btn-drop-offline-copy");
  var btnDropOfflineRefreshIp = document.getElementById("btn-drop-offline-refresh-ip");
  var btnDropOfflinePick = document.getElementById("btn-drop-offline-pick");
  var dropOfflineSharedList = document.getElementById("drop-offline-shared-list");
  var dropOfflineIncomingList = document.getElementById("drop-offline-incoming-list");
  var currentDropOnlineUrl = "";
  var currentDropOfflineUrl = "";
  var pairedDropPeer = null;
  var activeDropMode = "online";
  var btnCloseAddDevice = document.getElementById("btn-close-add-device");
  var addDeviceModal = document.getElementById("add-device-modal");

  var qualitySheetBackdrop = document.getElementById("quality-sheet-backdrop");
  var qsTitle = document.getElementById("qs-title");
  var qsSubtitle = document.getElementById("qs-subtitle");
  var qsLoading = document.getElementById("qs-loading");
  var qsOptionsList = document.getElementById("qs-options-list");
  var btnQsClose = document.getElementById("btn-qs-close");
  var btnQsCancel = document.getElementById("btn-qs-cancel");
  var btnQsConfirm = document.getElementById("btn-qs-confirm");
  var qsPendingCtx = null;
  var qsSelectedOption = null;

  var renameModal = document.getElementById("rename-modal");
  var renameInput = document.getElementById("rename-input");
  var btnRenameCancel = document.getElementById("btn-rename-cancel");
  var btnRenameSave = document.getElementById("btn-rename-save");
  var toastEl = document.getElementById("toast");
  var toastTimer = null;

  lblVersion.textContent = "v" + APP_VERSION;
  if (settingsVersionLabel) settingsVersionLabel.textContent = "v" + APP_VERSION;
  if (btnCheckUpdate) btnCheckUpdate.textContent = "Vérifier MAJ";
  myDeviceIdEl.textContent = config.deviceId;
  inputDeviceName.value = config.deviceName;
  if (chkLanMode) chkLanMode.checked = lanModeEnabled;
  if (inputLanIp && manualLanIps.length) inputLanIp.value = manualLanIps[0];

  function flashButtonCopied(btnEl, label) {
    if (!btnEl) return;
    var orig = btnEl.dataset.origText || btnEl.textContent;
    btnEl.dataset.origText = orig;
    btnEl.textContent = label || "Copié !";
    setTimeout(function () {
      btnEl.textContent = btnEl.dataset.origText;
    }, 1500);
  }

  function legacyExecCopy(text) {
    return new Promise(function (resolve, reject) {
      try {
        var ta = document.createElement("textarea");
        ta.value = String(text || "");
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.top = "-9999px";
        ta.style.left = "-9999px";
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        ta.setSelectionRange(0, ta.value.length);
        var ok = document.execCommand("copy");
        document.body.removeChild(ta);
        if (ok) resolve(true);
        else reject(new Error("execCommand failed"));
      } catch (err) {
        reject(err);
      }
    });
  }

  // Copie robuste compatible Android WebView (natif ClipboardManager -> Capacitor Clipboard -> Clipboard API -> textarea)
  function copyText(text, btnEl, toastMsg) {
    var value = String(text || "");
    var nativeStorage =
      window.Capacitor &&
      window.Capacitor.Plugins &&
      window.Capacitor.Plugins.NetDropStorage;
    var capClipboard =
      window.Capacitor &&
      window.Capacitor.Plugins &&
      window.Capacitor.Plugins.Clipboard;

    function doneOk() {
      flashButtonCopied(btnEl, "Copié !");
      showToast(toastMsg || "Copié !");
    }

    function tryFallback() {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        return navigator.clipboard.writeText(value).catch(function () {
          return legacyExecCopy(value);
        });
      }
      return legacyExecCopy(value);
    }

    var attempt = nativeStorage && nativeStorage.copyToClipboard
      ? nativeStorage.copyToClipboard({ text: value }).catch(function () {
          return capClipboard && capClipboard.write
            ? capClipboard.write({ string: value }).catch(tryFallback)
            : tryFallback();
        })
      : (capClipboard && capClipboard.write
          ? capClipboard.write({ string: value }).catch(tryFallback)
          : tryFallback());

    return attempt.then(doneOk).catch(function () {
      showToast("Copie impossible sur cet appareil.");
    });
  }

  function blobToBase64(blob) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var dataUrl = String(reader.result || "");
        var idx = dataUrl.indexOf(",");
        resolve(idx >= 0 ? dataUrl.slice(idx + 1) : dataUrl);
      };
      reader.onerror = function () { reject(reader.error || new Error("Lecture Blob échouée")); };
      reader.readAsDataURL(blob);
    });
  }

  function showToast(msg) {
    toastEl.textContent = msg;
    toastEl.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      toastEl.classList.add("hidden");
    }, 2600);
  }

  function escapeHtml(text) {
    return String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  var inputDlUrl = document.getElementById("input-dl-url");
  var btnDlPaste = document.getElementById("btn-dl-paste");
  var selectDlQuality = document.getElementById("select-dl-quality");
  var selectDlMode = document.getElementById("select-dl-mode");
  var dlPcOptions = document.getElementById("dl-pc-options");
  var selectDlPc = document.getElementById("select-dl-pc");
  var chkDlSendBack = document.getElementById("chk-dl-sendback");
  var btnDlStart = document.getElementById("btn-dl-start");
  var dlModeHint = document.getElementById("dl-mode-hint");
  var dlListEl = document.getElementById("dl-list");
  var mobileDownloads = new Map();

  function updateReceivedBadges() {
    var show = unreadReceivedCount > 0;
    var txt = unreadReceivedCount > 99 ? "99+" : String(unreadReceivedCount);
    if (navReceivedBadge) {
      navReceivedBadge.textContent = txt;
      navReceivedBadge.classList.toggle("hidden", !show);
    }
    if (receivedCountBadge) {
      receivedCountBadge.textContent = txt;
      receivedCountBadge.classList.toggle("hidden", !show);
    }
  }

  // Navigation par onglets (4 onglets Android)
  function switchToTab(targetId) {
    Array.prototype.forEach.call(document.querySelectorAll(".tab-btn"), function (b) {
      b.classList.toggle("active", b.getAttribute("data-tab") === targetId);
    });
    Array.prototype.forEach.call(document.querySelectorAll(".tab-panel"), function (p) {
      p.classList.toggle("active", p.id === targetId);
    });
    var tabContentEl = document.querySelector(".tab-content");
    if (tabContentEl) {
      tabContentEl.classList.toggle("is-map-active", targetId === "tab-map");
    }
    if (document.body && document.body.classList) {
      document.body.classList.toggle("map-tab-active", targetId === "tab-map");
    }
    if (targetId === "tab-send") {
      unreadReceivedCount = 0;
      updateReceivedBadges();
    }
    if (targetId === "tab-map" && mapController) {
      mapController.onTabActivated();
    }
  }

  Array.prototype.forEach.call(document.querySelectorAll(".tab-btn"), function (btn) {
    btn.addEventListener("click", function () {
      switchToTab(btn.getAttribute("data-tab"));
    });
  });

  if (btnOpenSettings && settingsModal) {
    btnOpenSettings.addEventListener("click", function () { settingsModal.classList.remove("hidden"); });
  }
  if (btnCloseSettings && settingsModal) {
    btnCloseSettings.addEventListener("click", function () { settingsModal.classList.add("hidden"); });
  }
  if (settingsModal) {
    settingsModal.addEventListener("click", function (ev) {
      if (ev.target === settingsModal) settingsModal.classList.add("hidden");
    });
  }
  if (btnOpenAddDevice && addDeviceModal) {
    btnOpenAddDevice.addEventListener("click", function () {
      addDeviceModal.classList.remove("hidden");
      runNearbyScan(false);
    });
  }
  if (btnCloseAddDevice && addDeviceModal) {
    btnCloseAddDevice.addEventListener("click", function () { addDeviceModal.classList.add("hidden"); });
  }
  if (addDeviceModal) {
    addDeviceModal.addEventListener("click", function (ev) {
      if (ev.target === addDeviceModal) addDeviceModal.classList.add("hidden");
    });
  }

  // Initialisation du moteur P2P WebRTC
  var client = new window.NetDropP2PClient({
    deviceId: config.deviceId,
    deviceName: config.deviceName,
    appVersion: APP_VERSION,
    peers: config.peers.map(function (p) { return p.id; }),
    onEvent: handleEngineEvent
  });

  function formatClock(ts) {
    var d = new Date(ts || Date.now());
    return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2) + ":" + ("0" + d.getSeconds()).slice(-2);
  }

  function renderDiagLogs() {
    if (!diagConsole) return;
    if (!diagLogs.length) {
      diagConsole.innerHTML = '<div class="empty-state">Aucun événement enregistré.</div>';
      return;
    }
    diagConsole.innerHTML = diagLogs
      .map(function (entry) {
        var cls = "diag-line diag-" + (entry.level === "error" ? "error" : entry.level === "warn" ? "warn" : "info");
        return '<div class="' + cls + '">[' + formatClock(entry.ts) + "] " + escapeHtml(entry.message) + "</div>";
      })
      .join("");
    diagConsole.scrollTop = diagConsole.scrollHeight;
  }

  function pushDiagLog(level, message, ts) {
    diagLogs.push({ level: level || "info", message: String(message || ""), ts: ts || Date.now() });
    if (diagLogs.length > 150) diagLogs.shift();
    renderDiagLogs();
    if (level === "error" && !diagExpanded && diagConsole) {
      diagExpanded = true;
      diagConsole.classList.remove("hidden");
      if (btnDiagToggle) btnDiagToggle.textContent = "Masquer";
    }
  }

  if (btnDiagToggle) {
    btnDiagToggle.addEventListener("click", function () {
      diagExpanded = !diagExpanded;
      diagConsole.classList.toggle("hidden", !diagExpanded);
      btnDiagToggle.textContent = diagExpanded ? "Masquer" : "Afficher";
    });
  }
  if (btnDiagClear) {
    btnDiagClear.addEventListener("click", function () {
      diagLogs = [];
      renderDiagLogs();
    });
  }
  if (btnDiagCopy) {
    btnDiagCopy.addEventListener("click", function () {
      var text = diagLogs
        .map(function (e) { return "[" + formatClock(e.ts) + "] [" + e.level.toUpperCase() + "] " + e.message; })
        .join("\n");
      if (!text) {
        showToast("Aucun log à copier.");
        return;
      }
      copyText(text, btnDiagCopy, "Diagnostic copié !");
    });
  }

  function handleEngineEvent(ev) {
    if (!ev) return;

    if (ev.type === "diag_log") {
      pushDiagLog(ev.level, ev.message, ev.timestamp);
      return;
    }

    if (ev.type === "drop_session_created") {
      currentDropOnlineUrl = String(ev.url || "");
      if (dropOnlineUrl) dropOnlineUrl.textContent = currentDropOnlineUrl || "—";
      if (dropOnlineQr && window.NetDropQR && currentDropOnlineUrl) {
        try {
          dropOnlineQr.innerHTML = window.NetDropQR.toSvg(currentDropOnlineUrl, 210);
        } catch (_e) {
          dropOnlineQr.textContent = "QR indisponible";
        }
      }
      if (dropOnlineDot) dropOnlineDot.className = "dot dot-connecting";
      if (dropOnlineStatus) dropOnlineStatus.textContent = "En attente du scan par l'iPhone…";
      return;
    }

    if (ev.type === "drop_peer_joined") {
      var jId = String(ev.peer_id || "");
      var jName = String(ev.name || jId);
      pairedDropPeer = { id: jId, name: jName, type: String(ev.device_type || "mobile") };
      peerOnline.set(jId, true);
      if (dropOnlineDot) dropOnlineDot.className = "dot dot-online";
      if (dropOnlineStatus) dropOnlineStatus.textContent = jName + " connecté — prêt à transférer";
      if (btnDropOnlineSend) btnDropOnlineSend.classList.remove("hidden");
      nearbyDevices.set(jId, {
        id: jId,
        name: jName,
        type: String(ev.device_type || "mobile"),
        version: "",
        http_port: 0,
        ip: "",
        source: "same_ip"
      });
      renderNearbyDevices();
      showToast(jName + " connecté via QR Code");
      return;
    }

    if (ev.type === "nearby_peers") {
      var list = Array.isArray(ev.peers) ? ev.peers : [];
      // Rafraîchir les entrées same_ip sans écraser les entrées UDP plus précises
      Array.from(nearbyDevices.keys()).forEach(function (k) {
        if (nearbyDevices.get(k).source === "same_ip") nearbyDevices.delete(k);
      });
      list.forEach(function (item) {
        if (!item || !item.id || item.id === config.deviceId) return;
        var existing = nearbyDevices.get(item.id);
        if (!existing || existing.source !== "udp") {
          nearbyDevices.set(item.id, {
            id: String(item.id),
            name: String(item.name || item.id),
            type: String(item.type || "pc").toLowerCase(),
            version: String(item.version || ""),
            http_port: Number(item.http_port || 0),
            ip: "",
            source: "same_ip"
          });
        }
      });
      renderNearbyDevices();
      return;
    }

    if (ev.type === "signaling_status") {
      sigDot.className = "dot";
      signalingConnected = ev.status === "connected";
      if (ev.status === "connected") {
        sigDot.classList.add("dot-online");
        sigLabel.textContent = "Connecté";
      } else if (ev.status === "reconnecting" || ev.status === "connecting") {
        sigDot.classList.add("dot-connecting");
        sigLabel.textContent = ev.status === "reconnecting" ? "Reconnexion…" : "Connexion…";
      } else {
        sigDot.classList.add("dot-error");
        sigLabel.textContent = lanPeers.size > 0 ? "Mode local" : "Déconnecté";
      }
      return;
    }

    if (ev.type === "presence_snapshot") {
      var statuses = ev.statuses || {};
      Object.keys(statuses).forEach(function (pid) {
        peerOnline.set(pid, !!statuses[pid].online);
      });
      renderPeers();
      return;
    }

    if (ev.type === "presence") {
      peerOnline.set(ev.peer_id, !!ev.online);
      renderPeers();
      return;
    }

    if (ev.type === "presence_reset") {
      peerOnline.forEach(function (_v, k) { peerOnline.set(k, false); });
      renderPeers();
      return;
    }

    if (ev.type === "transfer_progress") {
      var prev = transfers.get(ev.transfer_id);
      var statusChanged = !prev || prev.status !== ev.status;
      transfers.set(ev.transfer_id, ev);
      scheduleRenderTransfers(statusChanged || ev.status !== "transferring");
      return;
    }

    if (ev.type === "file_received") {
      var itemId = ev.transfer_id + "_" + ev.timestamp;
      if (ev.blob_url) blobUrlsById.set(itemId, ev.blob_url);
      if (ev.blob) blobsById.set(itemId, ev.blob);
      receivedItems.unshift({
        id: itemId,
        name: ev.file_name,
        size: ev.size,
        mimeType: ev.mime_type,
        senderName: ev.peer_name,
        sha256: ev.sha256,
        savedPath: ev.saved_path,
        contentUri: ev.content_uri || "",
        timestamp: ev.timestamp
      });
      var sendPanel = document.getElementById("tab-send");
      if (!sendPanel || !sendPanel.classList.contains("active")) {
        unreadReceivedCount += 1;
        updateReceivedBadges();
      }
      saveReceivedMeta(receivedItems);
      renderReceived();
      showToast("Fichier reçu : " + ev.file_name);
    }
  }

  // Rendu fichiers sélectionnés
  function renderSelectedFiles() {
    selectedFilesList.innerHTML = "";
    if (!selectedFiles.length) {
      selectedSummary.classList.add("hidden");
      return;
    }
    var total = selectedFiles.reduce(function (acc, f) { return acc + f.size; }, 0);
    selectedSummaryText.textContent =
      selectedFiles.length + " fichier(s) • " + formatBytes(total);
    selectedSummary.classList.remove("hidden");

    selectedFiles.forEach(function (file, idx) {
      var chip = document.createElement("div");
      chip.className = "file-chip";
      chip.innerHTML =
        '<div class="file-chip-info">' +
          '<div class="file-chip-name">' + escapeHtml(file.name) + "</div>" +
          '<div class="file-chip-size">' + formatBytes(file.size) + "</div>" +
        "</div>" +
        '<button type="button" class="icon-btn" title="Retirer">×</button>';
      chip.querySelector("button").addEventListener("click", function () {
        selectedFiles.splice(idx, 1);
        renderSelectedFiles();
      });
      selectedFilesList.appendChild(chip);
    });
  }

  fileInput.addEventListener("change", function () {
    var added = Array.prototype.slice.call(fileInput.files || []);
    added.forEach(function (f) {
      var exists = selectedFiles.some(function (x) {
        return x.name === f.name && x.size === f.size && x.lastModified === f.lastModified;
      });
      if (!exists) selectedFiles.push(f);
    });
    fileInput.value = "";
    renderSelectedFiles();
  });

  btnClearFiles.addEventListener("click", function () {
    selectedFiles = [];
    renderSelectedFiles();
  });

  // Rendu des PC appairés + PC détectés en local (Envoyer + Appareils)
  function getSendPeerList() {
    var result = [];
    var seen = new Set();
    config.peers.forEach(function (peer) {
      seen.add(peer.id);
      result.push({ id: peer.id, name: peer.name || peer.id, lan: lanPeers.get(peer.id) || null, paired: true });
    });
    lanPeers.forEach(function (lp, pid) {
      if (!seen.has(pid)) {
        result.push({ id: pid, name: lp.device_name || pid, lan: lp, paired: false });
      }
    });
    return result;
  }

  function renderPeers() {
    if (typeof renderDownloadPcMenu === "function") renderDownloadPcMenu();
    // Onglet Envoyer (PC appairés + découverts sur le Wi-Fi/LAN)
    sendPeersList.innerHTML = "";
    var sendList = getSendPeerList();
    if (!sendList.length) {
      sendPeersList.innerHTML =
        '<div class="empty-state">Aucun PC détecté. Scannez le LAN, saisissez une IP locale ou ajoutez un PC dans « Appareils ».</div>';
    } else {
      sendList.forEach(function (item) {
        var online = !!peerOnline.get(item.id);
        var isLan = !!item.lan;
        var dotClass = isLan || online ? "dot-online" : "dot-offline";
        var statusText = isLan
          ? (online ? "Local" : "Local (hors ligne)")
          : (online ? "En ligne" : "Hors ligne");
        var statusColor = isLan ? "var(--cyan)" : (online ? "var(--green)" : "var(--gray)");
        var badgeHtml = isLan ? '<span class="lan-badge">Local ' + escapeHtml(item.lan.ip) + "</span>" : "";

        var row = document.createElement("label");
        row.className = "peer-row";
        row.innerHTML =
          '<div class="peer-row-left">' +
            '<input type="checkbox" class="peer-checkbox" ' +
              (selectedPeerIds.has(item.id) ? "checked" : "") + " />" +
            '<span class="dot ' + dotClass + '"></span>' +
            '<div class="peer-meta">' +
              '<div class="peer-name">' + escapeHtml(item.name) + badgeHtml + "</div>" +
              '<div class="peer-id">' + escapeHtml(item.id) + "</div>" +
            "</div>" +
          "</div>" +
          '<span class="peer-status-text" style="color:' + statusColor + '">' +
            escapeHtml(statusText) +
          "</span>";
        var cb = row.querySelector("input");
        cb.addEventListener("change", function () {
          if (cb.checked) selectedPeerIds.add(item.id);
          else selectedPeerIds.delete(item.id);
        });
        sendPeersList.appendChild(row);
      });
    }

    // Onglet Appareils
    devicesPeersList.innerHTML = "";
    if (!config.peers.length) {
      devicesPeersList.innerHTML = '<div class="empty-state">Aucun PC appairé pour le moment.</div>';
    } else {
      config.peers.forEach(function (peer) {
        var online = !!peerOnline.get(peer.id);
        var row = document.createElement("div");
        row.className = "peer-row";
        row.innerHTML =
          '<div class="peer-row-left">' +
            '<span class="dot ' + (online ? "dot-online" : "dot-offline") + '"></span>' +
            '<div class="peer-meta">' +
              '<div class="peer-name">' + escapeHtml(peer.name || peer.id) + "</div>" +
              '<div class="peer-id">' + escapeHtml(peer.id) + "</div>" +
            "</div>" +
          "</div>" +
          '<div class="peer-actions">' +
            '<button type="button" class="btn btn-secondary btn-sm btn-rename">Renommer</button>' +
            '<button type="button" class="btn btn-danger btn-sm btn-del">×</button>' +
          "</div>";
        row.querySelector(".btn-rename").addEventListener("click", function () {
          openRenameModal(peer.id, peer.name || peer.id);
        });
        row.querySelector(".btn-del").addEventListener("click", function () {
          config.peers = config.peers.filter(function (p) { return p.id !== peer.id; });
          selectedPeerIds.delete(peer.id);
          saveConfig(config);
          syncPeersToEngine();
          renderPeers();
          showToast("Appareil supprimé");
        });
        devicesPeersList.appendChild(row);
      });
    }
  }

  function syncPeersToEngine() {
    var names = {};
    config.peers.forEach(function (p) { names[p.id] = p.name || p.id; });
    client.updatePeers(config.peers.map(function (p) { return p.id; }), names);
  }

  function saveManualLanIps() {
    try {
      localStorage.setItem("netdrop_lan_ips", JSON.stringify(manualLanIps.slice(0, 10)));
    } catch (_e) {}
  }

  function runLanScan(showFeedback) {
    if (!window.NetDropLan) return Promise.resolve([]);
    if (lanStatusText) lanStatusText.textContent = "Scan du Wi-Fi en cours…";
    if (btnLanScan) btnLanScan.disabled = true;
    return window.NetDropLan.discoverLanPeers({
      deviceId: config.deviceId,
      deviceName: config.deviceName,
      manualIps: manualLanIps,
      timeoutMs: 1600
    }).then(function (found) {
      lanPeers.clear();
      found.forEach(function (p) {
        lanPeers.set(p.device_id, p);
        if (!selectedPeerIds.size) selectedPeerIds.add(p.device_id);
      });
      if (lanStatusText) {
        lanStatusText.textContent = found.length
          ? found.length + " PC détecté(s) en local ✓"
          : "Aucun PC local détecté";
      }
      if (btnLanScan) btnLanScan.disabled = false;
      if (!signalingConnected && found.length) {
        sigLabel.textContent = "Mode local";
      }
      renderPeers();
      if (showFeedback) {
        showToast(found.length ? found.length + " PC local(aux) prêt(s) !" : "Aucun PC détecté sur ce Wi-Fi.");
      }
      return found;
    }).catch(function () {
      if (btnLanScan) btnLanScan.disabled = false;
      if (lanStatusText) lanStatusText.textContent = "Scan LAN indisponible";
      return [];
    });
  }

  if (chkLanMode) {
    chkLanMode.addEventListener("change", function () {
      lanModeEnabled = !!chkLanMode.checked;
      try { localStorage.setItem("netdrop_lan_mode", lanModeEnabled ? "1" : "0"); } catch (_e) {}
      showToast(lanModeEnabled ? "Mode local rapide activé" : "Mode local désactivé (WebRTC uniquement)");
    });
  }

  if (btnLanScan) {
    btnLanScan.addEventListener("click", function () { runLanScan(true); });
  }

  if (btnLanPing && inputLanIp) {
    btnLanPing.addEventListener("click", function () {
      var rawIp = inputLanIp.value.trim();
      var ep = window.NetDropLan && window.NetDropLan.parseLanEndpoint(rawIp);
      if (!ep) {
        showToast("Saisissez une IP privée locale (ex. 192.168.1.42).");
        return;
      }
      if (lanStatusText) lanStatusText.textContent = "Test " + ep.ip + "…";
      window.NetDropLan.pingLanPeer(ep.ip, ep.port, 2000).then(function (peer) {
        if (!peer) {
          if (lanStatusText) lanStatusText.textContent = "PC injoignable sur " + ep.ip + ":" + ep.port;
          showToast("Aucune réponse sur " + ep.ip + ":" + ep.port);
          return;
        }
        var entry = ep.port === window.NetDropLan.LAN_HTTP_PORT ? ep.ip : (ep.ip + ":" + ep.port);
        manualLanIps = [entry].concat(manualLanIps.filter(function (x) { return x !== entry; }));
        saveManualLanIps();
        lanPeers.set(peer.device_id, peer);
        selectedPeerIds.add(peer.device_id);
        if (lanStatusText) lanStatusText.textContent = peer.device_name + " (" + peer.ip + ")";
        pushDiagLog("info", "PC local vérifié : " + peer.device_name + " (" + peer.ip + ":" + peer.http_port + ")");
        renderPeers();
        showToast("Connecté en local à " + peer.device_name + " ✓");
      });
    });
  }

  btnSelectOnline.addEventListener("click", function () {
    getSendPeerList().forEach(function (item) {
      if (peerOnline.get(item.id) || item.lan) selectedPeerIds.add(item.id);
    });
    renderPeers();
  });

  btnSend.addEventListener("click", function () {
    if (!selectedFiles.length) {
      showToast("Choisissez d’abord au moins un fichier.");
      return;
    }
    var targets = Array.from(selectedPeerIds);
    if (!targets.length) {
      showToast("Cochez au moins un PC destinataire.");
      return;
    }
    var filesToSend = selectedFiles.slice();
    if (licenseManager) {
      var activeP2pCount = activeLanTransfers.size;
      transfers.forEach(function (tr) {
        if (tr && (tr.status === "queued" || tr.status === "connecting" || tr.status === "transferring" || tr.status === "paused" || tr.status === "reconnecting")) {
          activeP2pCount += 1;
        }
      });
      var p2pCheck = licenseManager.canSendP2p(
        filesToSend.map(function (f) { return f.size || 0; }),
        activeP2pCount
      );
      if (!p2pCheck.allowed) {
        openLicenseModal(p2pCheck.reason);
        return;
      }
    }
    var names = {};
    getSendPeerList().forEach(function (item) { names[item.id] = item.name; });

    var lanTargets = [];
    var webrtcTargets = [];
    targets.forEach(function (tid) {
      var lp = lanPeers.get(tid);
      if (lp && (lanModeEnabled || !signalingConnected) && window.NetDropLan) {
        lanTargets.push(lp);
      } else {
        webrtcTargets.push(tid);
      }
    });

    // 1) Envoi direct TCP/HTTP (sans Internet / sans limite SCTP) pour les PC locaux
    if (lanTargets.length) {
      lanTargets.forEach(function (lp) {
        var chain = Promise.resolve();
        filesToSend.forEach(function (file) {
          chain = chain.then(function () {
            var handle = window.NetDropLan.sendFileLanHttp(
              file,
              lp,
              { deviceId: config.deviceId, deviceName: config.deviceName },
              function (ev) {
                if (ev.type === "transfer_completed") {
                  pushDiagLog("info", "[LAN HTTP] Envoyé : " + file.name + " → " + lp.device_name + " (" + ev.avg_speed_mbps + " Mo/s en " + ev.duration_seconds + " s)");
                }
                handleEngineEvent(ev);
              }
            );
            activeLanTransfers.set(handle.transferId, handle);
            return handle.promise
              .catch(function (err) {
                var isCancelled = Boolean(err && (err.cancelled || String(err.message || "") === "Annulé"));
                if (isCancelled) {
                  return;
                }
                pushDiagLog("warn", "[LAN HTTP] Échec " + file.name + " : " + String((err && err.message) || err));
                if (signalingConnected) {
                  pushDiagLog("info", "Bascule automatique vers WebRTC pour " + lp.device_name);
                  try { client.sendFiles([file], [lp.device_id], names); } catch (_e) {}
                }
              })
              .finally(function () {
                activeLanTransfers.delete(handle.transferId);
              });
          });
        });
      });
    }

    // 2) Envoi WebRTC Internet existant pour les PC distants (inchangé)
    if (webrtcTargets.length) {
      try {
        client.sendFiles(filesToSend, webrtcTargets, names);
      } catch (err) {
        showToast(String((err && err.message) || err));
      }
    }

    if (licenseManager) {
      licenseManager.recordP2pSend();
      refreshLicenseUi();
    }

    var modeMsg = lanTargets.length && webrtcTargets.length
      ? "Envoi LAN + WebRTC démarré"
      : (lanTargets.length ? "Envoi local rapide démarré" : "Envoi P2P démarré");
    showToast(modeMsg + " (" + filesToSend.length + " fichier(s))");
    selectedFiles = [];
    renderSelectedFiles();
  });

  // Rendu des transferts (throttlé à 200 ms pour ne pas freiner la réception WebRTC)
  var TRANSFER_UI_THROTTLE_MS = 200;
  var _lastTransfersRenderAt = 0;
  var _transfersRenderTimer = null;

  function scheduleRenderTransfers(immediate) {
    if (immediate) {
      if (_transfersRenderTimer) {
        clearTimeout(_transfersRenderTimer);
        _transfersRenderTimer = null;
      }
      _lastTransfersRenderAt = Date.now();
      renderTransfers();
      return;
    }
    var elapsed = Date.now() - _lastTransfersRenderAt;
    if (elapsed >= TRANSFER_UI_THROTTLE_MS) {
      _lastTransfersRenderAt = Date.now();
      renderTransfers();
      return;
    }
    if (!_transfersRenderTimer) {
      _transfersRenderTimer = setTimeout(function () {
        _transfersRenderTimer = null;
        _lastTransfersRenderAt = Date.now();
        renderTransfers();
      }, TRANSFER_UI_THROTTLE_MS - elapsed);
    }
  }

  function renderTransfers() {
    var list = Array.from(transfers.values()).reverse();
    if (!list.length) {
      transfersList.innerHTML = '<div class="empty-state">Aucun transfert pour le moment.</div>';
      return;
    }

    var statusLabels = {
      queued: "En attente…",
      connecting: "Connexion…",
      transferring: "Transfert",
      paused: "En pause",
      cancelling: "Annulation…",
      completed: "Terminé ✓",
      failed: "Échec",
      cancelled: "Transfert annulé"
    };

    // Vérifier si on peut mettre à jour les cartes existantes en place (sans rebuild innerHTML)
    var existingCards = transfersList.querySelectorAll(".transfer-card[data-tid]");
    var canPatchInPlace = existingCards.length === list.length;
    if (canPatchInPlace) {
      for (var i = 0; i < list.length; i++) {
        if (existingCards[i].getAttribute("data-tid") !== list[i].transfer_id) {
          canPatchInPlace = false;
          break;
        }
      }
    }

    if (!canPatchInPlace) {
      transfersList.innerHTML = "";
    }

    var activeTransferCount = list.filter(function (x) {
      return x.status === "queued" || x.status === "connecting" || x.status === "transferring" || x.status === "paused";
    }).length;
    var existingCancelAll = transfersList.querySelector(".btn-cancel-all-transfers");
    if (activeTransferCount >= 2 && !existingCancelAll) {
      var barAll = document.createElement("div");
      barAll.className = "transfer-batch-bar";
      barAll.innerHTML = '<button type="button" class="btn btn-danger-soft btn-sm btn-cancel-all-transfers">Tout annuler (' + activeTransferCount + ')</button>';
      var btnAll = barAll.querySelector(".btn-cancel-all-transfers");
      if (btnAll) {
        btnAll.addEventListener("click", function () {
          btnAll.disabled = true;
          btnAll.textContent = "Annulation…";
          activeLanTransfers.forEach(function (h) {
            try { h.abort(); } catch (_e) {}
          });
          if (client && typeof client.cancelAllTransfers === "function") {
            client.cancelAllTransfers();
          }
          transfers.forEach(function (cur, tid) {
            if (cur.status === "queued" || cur.status === "connecting" || cur.status === "transferring" || cur.status === "paused") {
              transfers.set(tid, Object.assign({}, cur, { status: "cancelled", cancelled_by: "local", error: "" }));
            }
          });
          scheduleRenderTransfers(true);
        });
      }
      transfersList.insertBefore(barAll, transfersList.firstChild);
    } else if (activeTransferCount < 2 && existingCancelAll && existingCancelAll.parentNode) {
      existingCancelAll.parentNode.removeChild(existingCancelAll);
    }

    list.forEach(function (t, idx) {
      var pct = Math.max(0, Math.min(100, Math.round((t.progress || 0) * 100)));
      var arrow = (t.transport === "lan_http" ? "LAN " : "") + (t.direction === "receive" ? "↙" : "↗");
      var speed = t.status === "transferring"
        ? " • " + (t.speed_mbps || 0).toFixed(2) + " Mo/s"
        : (t.status === "paused"
            ? " • 0 Ko/s"
            : (t.status === "completed" && t.avg_speed_mbps > 0
                ? " • " + Number(t.avg_speed_mbps).toFixed(2) + " Mo/s" + (t.duration_seconds != null ? " (" + Number(t.duration_seconds).toFixed(1) + " s)" : "")
                : ""));
      var eta = t.status === "transferring" ? " • " + formatEta(t.eta_seconds) : "";
      var fillCls = "progress-fill" + (t.status === "completed" ? " done" : t.status === "paused" ? " paused" : t.status === "failed" ? " error" : "");
      var active = t.status === "queued" || t.status === "connecting" || t.status === "transferring" || t.status === "paused" || t.status === "cancelling";
      var isPaused = t.status === "paused";
      var isCancelling = t.status === "cancelling";
      var canTogglePause = t.status === "transferring" || t.status === "paused";
      var baseStatusText = t.status === "cancelled"
        ? (t.cancelled_by === "remote" ? "Annulé par l'autre appareil" : "Transfert annulé")
        : (t.status === "paused"
            ? (t.paused_by === "remote" ? "Mis en pause par l'autre appareil" : "En pause")
            : (statusLabels[t.status] || t.status));
      var label = t.error ? t.error : (isCancelling ? "Annulation…" : (baseStatusText + " (" + pct + "%)" + speed + eta));
      var metaCls = t.status === "failed" || t.error ? "transfer-error" : "";
      var stateKey = (active ? "1" : "0") + ":" + t.status;

      if (canPatchInPlace) {
        var cardEl = existingCards[idx];
        var prevStateKey = cardEl.getAttribute("data-state-key") || "";
        if (prevStateKey === stateKey) {
          var fillEl = cardEl.querySelector(".progress-fill");
          if (fillEl) {
            fillEl.className = fillCls;
            fillEl.style.width = pct + "%";
          }
          var metaSpans = cardEl.querySelectorAll(".transfer-meta span");
          if (metaSpans[0]) {
            metaSpans[0].className = metaCls;
            metaSpans[0].textContent = label;
          }
          if (metaSpans[1]) {
            metaSpans[1].textContent = formatBytes(t.transferred_bytes) + " / " + formatBytes(t.total_bytes);
          }
          return;
        }
      }

      var actionHtml = "";
      if (active) {
        var pauseBtnHtml = canTogglePause
          ? ('<button type="button" class="btn ' + (isPaused ? "btn-resume-soft" : "btn-pause-soft") + ' btn-sm btn-pause-transfer">' + (isPaused ? "▶ Reprendre" : "⏸ Pause") + "</button>")
          : "";
        actionHtml =
          '<div class="transfer-actions-row">' +
            pauseBtnHtml +
            '<button type="button" class="btn btn-danger-soft btn-sm btn-cancel"' + (isCancelling ? " disabled" : "") + ">" + (isCancelling ? "Annulation…" : "✕ Annuler") + "</button>" +
          "</div>";
      } else {
        actionHtml = '<button type="button" class="icon-btn btn-dismiss" title="Masquer">×</button>';
      }

      var card = document.createElement("div");
      card.className = "transfer-card";
      card.setAttribute("data-tid", t.transfer_id);
      card.setAttribute("data-active", active ? "1" : "0");
      card.setAttribute("data-state-key", stateKey);
      card.innerHTML =
        '<div class="transfer-top">' +
          '<div class="transfer-title">' + arrow + " " + escapeHtml(t.item_name) + " → " + escapeHtml(t.peer_name) + "</div>" +
          actionHtml +
        "</div>" +
        '<div class="progress-track"><div class="' + fillCls + '" style="width:' + pct + '%"></div></div>' +
        '<div class="transfer-meta">' +
          '<span' + (metaCls ? ' class="' + metaCls + '"' : "") + ">" + escapeHtml(label) + "</span>" +
          "<span>" + formatBytes(t.transferred_bytes) + " / " + formatBytes(t.total_bytes) + "</span>" +
        "</div>";

      var pauseBtn = card.querySelector(".btn-pause-transfer");
      if (pauseBtn) {
        pauseBtn.addEventListener("click", function () {
          var cur0 = transfers.get(t.transfer_id);
          if (!cur0 || cur0.status === "cancelling" || cur0.status === "cancelled" || cur0.status === "completed") return;
          pauseBtn.disabled = true;
          setTimeout(function () { pauseBtn.disabled = false; }, 450);
          var lanH = activeLanTransfers.get(t.transfer_id);
          if (cur0.status === "paused") {
            if (lanH && typeof lanH.resume === "function") lanH.resume();
            else if (client && typeof client.resumeTransfer === "function") client.resumeTransfer(t.transfer_id, true);
          } else {
            if (lanH && typeof lanH.pause === "function") lanH.pause();
            else if (client && typeof client.pauseTransfer === "function") client.pauseTransfer(t.transfer_id, true);
          }
        });
      }

      var cancelBtn = card.querySelector(".btn-cancel");
      if (cancelBtn) {
        cancelBtn.addEventListener("click", function () {
          var cur0 = transfers.get(t.transfer_id);
          if (!cur0 || cur0.status === "cancelling" || cur0.status === "cancelled" || cur0.status === "completed") return;
          cancelBtn.disabled = true;
          cancelBtn.textContent = "Annulation…";
          transfers.set(t.transfer_id, Object.assign({}, cur0, { status: "cancelling", error: "" }));
          scheduleRenderTransfers(true);
          var lanH = activeLanTransfers.get(t.transfer_id);
          if (lanH) lanH.abort();
          else if (client && typeof client.cancelTransfer === "function") client.cancelTransfer(t.transfer_id, true);
          setTimeout(function () {
            var cur = transfers.get(t.transfer_id);
            if (cur && cur.status === "cancelling") {
              transfers.set(t.transfer_id, Object.assign({}, cur, { status: "cancelled", cancelled_by: "local", error: "" }));
              scheduleRenderTransfers(true);
            }
          }, 150);
        });
      }
      var dismissBtn = card.querySelector(".btn-dismiss");
      if (dismissBtn) {
        dismissBtn.addEventListener("click", function () {
          transfers.delete(t.transfer_id);
          renderTransfers();
        });
      }
      if (canPatchInPlace) {
        transfersList.replaceChild(card, existingCards[idx]);
      } else {
        transfersList.appendChild(card);
      }
    });
  }

  // Rendu onglet Réception
  function renderReceived() {
    receivedList.innerHTML = "";
    if (!receivedItems.length) {
      receivedList.innerHTML = '<div class="empty-state">Aucun fichier reçu pour le moment.</div>';
      return;
    }
    receivedItems.forEach(function (item) {
      var card = document.createElement("div");
      card.className = "received-card";
      var dt = item.timestamp ? new Date(item.timestamp).toLocaleString("fr-FR") : "";
      var blobUrl = blobUrlsById.get(item.id) || "";
      card.innerHTML =
        '<div class="transfer-top">' +
          '<div class="transfer-title">' + svgIcon("file", 14) + '<span>' + escapeHtml(item.name) + '</span></div>' +
          '<span class="badge-ok">' + svgIcon("check", 11) + 'SHA-256</span>' +
        "</div>" +
        '<div class="transfer-meta">' +
          "<span>" + formatBytes(item.size) + " • de " + escapeHtml(item.senderName || "PC") + "</span>" +
          "<span>" + escapeHtml(dt) + "</span>" +
        "</div>" +
        '<div class="file-chip-size" style="margin-top:4px">' + escapeHtml(item.savedPath || "") + "</div>" +
        '<div class="received-actions">' +
          '<button type="button" class="btn btn-green btn-sm btn-save">Télécharger / Enregistrer</button>' +
          '<button type="button" class="btn btn-primary btn-sm btn-open">Ouvrir</button>' +
        "</div>";

      var btnSave = card.querySelector(".btn-save");
      var btnOpen = card.querySelector(".btn-open");
      btnSave.disabled = false;
      btnOpen.disabled = false;

      btnSave.addEventListener("click", function () {
        var nativeStorage =
          window.Capacitor &&
          window.Capacitor.Plugins &&
          window.Capacitor.Plugins.NetDropStorage;
        var memBlob = blobsById.get(item.id) || null;

        if (nativeStorage && nativeStorage.saveToDownloads) {
          var prep = memBlob
            ? blobToBase64(memBlob).then(function (b64) { return b64; })
            : Promise.resolve("");
          prep
            .then(function (base64) {
              return nativeStorage.saveToDownloads({
                fileName: item.name || "fichier",
                mimeType: item.mimeType || "application/octet-stream",
                contentUri: item.contentUri || "",
                savedPath: item.savedPath || "",
                base64: base64
              });
            })
            .then(function (res) {
              if (res && res.savedPath) item.savedPath = res.savedPath;
              if (res && res.contentUri) item.contentUri = res.contentUri;
              saveReceivedMeta(receivedItems);
              showToast("Enregistré dans Téléchargements ✓");
              flashButtonCopied(btnSave, "Enregistré ✓");
            })
            .catch(function (err) {
              showToast("Erreur enregistrement : " + String((err && err.message) || err));
            });
          return;
        }

        if (blobUrl) {
          var a = document.createElement("a");
          a.href = blobUrl;
          a.download = item.name || "fichier";
          document.body.appendChild(a);
          a.click();
          a.remove();
          showToast("Enregistré dans Téléchargements ✓");
          flashButtonCopied(btnSave, "Enregistré ✓");
        } else {
          showToast("Enregistré dans Téléchargements : " + (item.savedPath || item.name));
        }
      });

      btnOpen.addEventListener("click", function () {
        var nativeStorage =
          window.Capacitor &&
          window.Capacitor.Plugins &&
          window.Capacitor.Plugins.NetDropStorage;
        if (nativeStorage && (item.contentUri || item.savedPath)) {
          nativeStorage
            .openSavedFile({
              contentUri: item.contentUri || "",
              savedPath: item.savedPath || "",
              mimeType: item.mimeType || "*/*"
            })
            .catch(function (err) {
              showToast("Impossible d’ouvrir : " + String((err && err.message) || err));
            });
          return;
        }
        if (blobUrl) {
          var a = document.createElement("a");
          a.href = blobUrl;
          a.download = item.name || "fichier";
          document.body.appendChild(a);
          a.click();
          a.remove();
          showToast("Ouverture : " + item.name);
        } else {
          showToast("Fichier enregistré : " + (item.savedPath || item.name));
        }
      });
      receivedList.appendChild(card);
    });
  }

  btnClearReceived.addEventListener("click", function () {
    receivedItems = [];
    saveReceivedMeta(receivedItems);
    renderReceived();
  });

  // Appareils : copie ID/nom, enregistrement, ajout, renommage
  btnCopyId.addEventListener("click", function () {
    copyText(config.deviceId, btnCopyId, "ID copié : " + config.deviceId);
  });

  if (btnCopyName) {
    btnCopyName.addEventListener("click", function () {
      var nameVal = inputDeviceName.value.trim() || config.deviceName || "Android";
      copyText(nameVal, btnCopyName, "Nom copié : " + nameVal);
    });
  }

  btnSaveIdentity.addEventListener("click", function () {
    var newName = inputDeviceName.value.trim() || "Android";
    config.deviceName = newName;
    saveConfig(config);
    client.updateConfig({ deviceName: newName });
    identityFeedback.textContent = "Enregistré ✓";
    identityFeedback.style.color = "var(--green)";
    setTimeout(function () { identityFeedback.textContent = ""; }, 2200);
  });

  btnAddPeer.addEventListener("click", function () {
    var pid = inputPeerId.value.trim().toUpperCase();
    var pName = inputPeerName.value.trim() || pid;
    if (!pid) {
      addPeerFeedback.textContent = "Saisissez l’ID du PC distant.";
      addPeerFeedback.style.color = "var(--orange)";
      return;
    }
    if (pid === config.deviceId) {
      addPeerFeedback.textContent = "Vous ne pouvez pas ajouter votre propre téléphone.";
      addPeerFeedback.style.color = "var(--orange)";
      return;
    }
    var existing = config.peers.find(function (p) { return p.id === pid; });
    if (existing) {
      existing.name = pName;
    } else {
      if (licenseManager) {
        var devCheck = licenseManager.canAddDevice(config.peers.length);
        if (!devCheck.allowed) {
          openLicenseModal(devCheck.reason);
          return;
        }
      }
      config.peers.push({ id: pid, name: pName });
    }
    saveConfig(config);
    syncPeersToEngine();
    renderPeers();
    inputPeerId.value = "";
    inputPeerName.value = "";
    addPeerFeedback.textContent = "Appareil ajouté ✓";
    addPeerFeedback.style.color = "var(--green)";
    setTimeout(function () { addPeerFeedback.textContent = ""; }, 2200);
  });

  function openRenameModal(peerId, currentName) {
    renameTargetId = peerId;
    renameInput.value = currentName;
    renameModal.classList.remove("hidden");
    setTimeout(function () { renameInput.focus(); }, 50);
  }

  btnRenameCancel.addEventListener("click", function () {
    renameModal.classList.add("hidden");
    renameTargetId = null;
  });

  btnRenameSave.addEventListener("click", function () {
    var newName = renameInput.value.trim();
    if (!renameTargetId || !newName) return;
    var target = config.peers.find(function (p) { return p.id === renameTargetId; });
    if (target) {
      target.name = newName;
      saveConfig(config);
      syncPeersToEngine();
      renderPeers();
      showToast("Appareil renommé : " + newName);
    }
    renameModal.classList.add("hidden");
    renameTargetId = null;
  });

  // Vérificateur & installateur de mise à jour APK 100% intégré (in-app)
  var nativeStorageForUpdates =
    window.Capacitor &&
    window.Capacitor.Plugins &&
    window.Capacitor.Plugins.NetDropStorage;
  if (nativeStorageForUpdates && nativeStorageForUpdates.addListener) {
    nativeStorageForUpdates.addListener("apkDownloadProgress", function (ev) {
      var pct = Math.max(0, Math.min(100, Number((ev && ev.percent) || 0)));
      var dl = Number((ev && ev.downloaded) || 0);
      var tot = Number((ev && ev.total) || 0);
      updateProgressWrap.classList.remove("hidden");
      updateProgressFill.style.width = pct + "%";
      updateProgressLabel.textContent =
        tot > 0
          ? "Téléchargement APK : " + pct + "% (" + formatBytes(dl) + " / " + formatBytes(tot) + ")"
          : "Téléchargement APK : " + formatBytes(dl);
      btnUpdateApk.textContent = pct + "%";
    });
  }

  function startInAppApkUpdate() {
    if (!latestApkRelease || !latestApkRelease.url || updatingApk) return;
    var nativeStorage =
      window.Capacitor &&
      window.Capacitor.Plugins &&
      window.Capacitor.Plugins.NetDropStorage;

    if (!nativeStorage || !nativeStorage.downloadAndInstallApk) {
      window.open(latestApkRelease.url, "_blank", "noopener");
      return;
    }

    updatingApk = true;
    btnUpdateApk.disabled = true;
    btnUpdateApk.textContent = "0%";
    updateProgressWrap.classList.remove("hidden");
    updateProgressFill.style.width = "0%";
    updateProgressLabel.textContent = "Téléchargement de NetDrop v" + latestApkRelease.version + "…";

    nativeStorage
      .downloadAndInstallApk({
        url: latestApkRelease.url,
        version: latestApkRelease.version,
        expectedSize: latestApkRelease.size || 0
      })
      .then(function (res) {
        updatingApk = false;
        btnUpdateApk.disabled = false;
        if (res && res.status === "permission_required") {
          btnUpdateApk.textContent = "Mettre à jour";
          updateProgressLabel.textContent = res.message || "Autorisez l’installation puis réessayez.";
          showToast(res.message || "Autorisez l’installation depuis NetDrop.");
          return;
        }
        btnUpdateApk.textContent = "Installateur ouvert ✓";
        updateProgressFill.style.width = "100%";
        updateProgressLabel.textContent = "Installation système lancée…";
        showToast("Installation de NetDrop v" + latestApkRelease.version + " lancée !");
      })
      .catch(function (err) {
        updatingApk = false;
        btnUpdateApk.disabled = false;
        btnUpdateApk.textContent = "Réessayer";
        var msg = String((err && err.message) || err);
        updateProgressLabel.textContent = "Erreur : " + msg;
        pushDiagLog("error", "Échec mise à jour APK : " + msg);
        showToast("Erreur mise à jour : " + msg);
      });
  }

  btnUpdateApk.addEventListener("click", startInAppApkUpdate);

  function findApkInRelease(rel) {
    if (!rel || !Array.isArray(rel.assets)) return null;
    var apkAsset = rel.assets.find(function (a) {
      return String(a.name || "").toLowerCase() === APK_ASSET_NAME.toLowerCase() && a.browser_download_url;
    });
    if (!apkAsset) return null;
    return {
      version: String(rel.tag_name || "").trim().replace(/^[vV]+/, ""),
      url: apkAsset.browser_download_url,
      size: Number(apkAsset.size || 0)
    };
  }

  function resolveLatestApkRelease() {
    return fetch(GITHUB_RELEASES_API, {
      headers: { Accept: "application/vnd.github+json" }
    })
      .then(function (resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.json();
      })
      .then(function (latestData) {
        var found = findApkInRelease(latestData);
        if (found && found.version) return found;
        return fetch(GITHUB_RELEASES_LIST_API, {
          headers: { Accept: "application/vnd.github+json" }
        })
          .then(function (listResp) {
            if (!listResp.ok) return null;
            return listResp.json();
          })
          .then(function (list) {
            if (!Array.isArray(list)) return null;
            for (var i = 0; i < list.length; i++) {
              var rel = list[i];
              if (!rel || rel.draft || rel.prerelease) continue;
              var cand = findApkInRelease(rel);
              if (cand && cand.version) return cand;
            }
            return null;
          })
          .catch(function () { return null; });
      });
  }

  function checkForUpdates(manual) {
    if (updatingApk) return;
    if (manual) btnCheckUpdate.textContent = "Vérif…";
    resolveLatestApkRelease()
      .then(function (found) {
        if (found && found.version && isNewerVersion(found.version, APP_VERSION) && found.url) {
          latestApkRelease = found;
          btnCheckUpdate.textContent = "MAJ v" + found.version;
          btnCheckUpdate.classList.add("update-ready");
          updateBannerText.textContent =
            "Nouvelle version NetDrop v" + found.version + " disponible (installée : v" + APP_VERSION + ")";
          btnUpdateApk.textContent = "Mettre à jour";
          btnUpdateApk.disabled = false;
          updateBanner.classList.remove("hidden");
          if (manual) showToast("Mise à jour v" + found.version + " disponible !");
        } else {
          latestApkRelease = null;
          btnCheckUpdate.textContent = "MAJ";
          btnCheckUpdate.classList.remove("update-ready");
          updateBanner.classList.add("hidden");
          if (manual) showToast("NetDrop est à jour (v" + APP_VERSION + ") ✓");
        }
      })
      .catch(function () {
        btnCheckUpdate.textContent = "MAJ";
        if (manual) showToast("Impossible de joindre GitHub.");
      });
  }

  btnCheckUpdate.addEventListener("click", function () {
    if (latestApkRelease && latestApkRelease.url) {
      startInAppApkUpdate();
    } else {
      checkForUpdates(true);
    }
  });

  function saveIgnoredNearby() {
    try {
      localStorage.setItem("netdrop_ignored_nearby", JSON.stringify(Array.from(ignoredNearbyIds)));
    } catch (_e) {}
  }

  function sendFilesDirectToPeer(peerId, peerName) {
    if (!peerId) return;
    if (!selectedFiles.length) {
      showToast("Choisissez d'abord un fichier pour " + (peerName || peerId));
      if (fileInput) fileInput.click();
      return;
    }
    var filesToSend = selectedFiles.slice();
    if (licenseManager) {
      var activeP2pCount = activeLanTransfers.size;
      transfers.forEach(function (tr) {
        if (tr && (tr.status === "queued" || tr.status === "connecting" || tr.status === "transferring" || tr.status === "paused" || tr.status === "reconnecting")) {
          activeP2pCount += 1;
        }
      });
      var p2pCheck = licenseManager.canSendP2p(
        filesToSend.map(function (f) { return f.size || 0; }),
        activeP2pCount
      );
      if (!p2pCheck.allowed) {
        openLicenseModal(p2pCheck.reason);
        return;
      }
    }
    var names = {};
    names[peerId] = peerName || peerId;
    var lp = lanPeers.get(peerId);
    if (lp && (lanModeEnabled || !signalingConnected) && window.NetDropLan) {
      var chain = Promise.resolve();
      filesToSend.forEach(function (file) {
        chain = chain.then(function () {
          var handle = window.NetDropLan.sendFileLanHttp(
            file, lp, { deviceId: config.deviceId, deviceName: config.deviceName },
            function (ev) { handleEngineEvent(ev); }
          );
          activeLanTransfers.set(handle.transferId, handle);
          return handle.promise.finally(function () { activeLanTransfers.delete(handle.transferId); });
        });
      });
      if (licenseManager) licenseManager.recordP2pTransfer();
      refreshLicenseUi();
      showToast("Envoi local vers " + (peerName || peerId) + "…");
      return;
    }
    try {
      client.sendFiles(filesToSend, [peerId], names);
      if (licenseManager) licenseManager.recordP2pTransfer();
      refreshLicenseUi();
      showToast("Envoi vers " + (peerName || peerId) + "…");
    } catch (err) {
      showToast(String((err && err.message) || err));
    }
  }

  function renderSendNearbyDevices() {
    if (!sendNearbyList) return;
    sendNearbyList.innerHTML = "";
    var list = [];
    nearbyDevices.forEach(function (dev) {
      var uid = String(dev.id || "").toUpperCase();
      if (!uid || uid === String(config.deviceId || "").toUpperCase()) return;
      if (ignoredNearbyIds.has(uid)) return;
      list.push(dev);
    });
    if (!list.length) {
      sendNearbyList.innerHTML = '<div class="empty-state send-nearby-empty">Aucun appareil détecté sur ce Wi-Fi.</div>';
      return;
    }
    list.forEach(function (dev) {
      var badge = dev.source === "udp" ? "Wi-Fi direct" : "Même Wi-Fi";
      var row = document.createElement("div");
      row.className = "send-nearby-row";
      row.innerHTML =
        '<span class="dot dot-online" style="flex-shrink:0;"></span>' +
        '<div class="send-nearby-meta">' +
          '<div class="send-nearby-name">' + escapeHtml(dev.name || dev.id) + "</div>" +
          '<div class="send-nearby-sub">' + escapeHtml(dev.id) + " • " + escapeHtml(badge) + "</div>" +
        "</div>" +
        '<button type="button" class="btn btn-primary btn-sm">Envoyer</button>';
      row.querySelector("button").addEventListener("click", function () {
        sendFilesDirectToPeer(String(dev.id), String(dev.name || dev.id));
      });
      sendNearbyList.appendChild(row);
    });
  }

  function renderNearbyDevices() {
    renderSendNearbyDevices();
    if (!nearbyDevicesList) return;
    nearbyDevicesList.innerHTML = "";
    var savedIds = new Set(config.peers.map(function (p) { return String(p.id || "").toUpperCase(); }));
    var list = [];
    nearbyDevices.forEach(function (dev) {
      var uid = String(dev.id || "").toUpperCase();
      if (!uid || uid === String(config.deviceId || "").toUpperCase()) return;
      if (savedIds.has(uid) || ignoredNearbyIds.has(uid)) return;
      list.push(dev);
    });
    if (!list.length) {
      nearbyDevicesList.innerHTML = '<div class="empty-state">Aucun nouvel appareil détecté à proximité.</div>';
      return;
    }
    list.forEach(function (dev) {
      var icon = svgIcon(dev.type === "mobile" ? "smartphone" : "monitor", 15);
      var badge = dev.source === "udp" ? "Wi-Fi" : "Réseau";
      var row = document.createElement("div");
      row.className = "peer-row";
      row.innerHTML =
        '<div class="peer-row-left">' +
          '<span class="dot dot-online"></span>' +
          '<div class="peer-meta">' +
            '<div class="peer-name">' + icon + "<span>" + escapeHtml(dev.name || dev.id) + "</span>" +
              '<span class="lan-badge">' + escapeHtml(badge) + "</span>" +
            "</div>" +
            '<div class="peer-id">' + escapeHtml(dev.id) + "</div>" +
          "</div>" +
        "</div>" +
        '<div class="peer-actions">' +
          '<button type="button" class="btn btn-primary btn-sm btn-nearby-add">Ajouter</button>' +
          '<button type="button" class="btn btn-secondary btn-sm btn-nearby-hide">×</button>' +
        "</div>";
      row.querySelector(".btn-nearby-add").addEventListener("click", function () {
        var pid = String(dev.id).toUpperCase();
        var exists = config.peers.find(function (p) { return String(p.id).toUpperCase() === pid; });
        if (!exists) {
          if (licenseManager) {
            var ndCheck = licenseManager.canAddDevice(config.peers.length);
            if (!ndCheck.allowed) {
              openLicenseModal(ndCheck.reason);
              return;
            }
          }
          config.peers.push({ id: pid, name: dev.name || pid, device_type: dev.type || "pc" });
        }
        if (dev.ip && dev.http_port > 0) {
          lanPeers.set(pid, {
            device_id: pid,
            device_name: dev.name || pid,
            device_type: dev.type || "pc",
            ip: dev.ip,
            http_port: dev.http_port,
            transport: "lan_http"
          });
        }
        saveConfig(config);
        syncPeersToEngine();
        renderPeers();
        renderNearbyDevices();
        showToast("Ajouté : " + (dev.name || pid) + " ✓");
      });
      row.querySelector(".btn-nearby-hide").addEventListener("click", function () {
        ignoredNearbyIds.add(String(dev.id).toUpperCase());
        saveIgnoredNearby();
        renderNearbyDevices();
      });
      nearbyDevicesList.appendChild(row);
    });
  }

  function requestOnlineDropQr() {
    pairedDropPeer = null;
    if (btnDropOnlineSend) btnDropOnlineSend.classList.add("hidden");
    if (dropOnlineDot) dropOnlineDot.className = "dot dot-connecting";
    if (dropOnlineStatus) dropOnlineStatus.textContent = "Création de la session sécurisée…";
    if (dropOnlineUrl) dropOnlineUrl.textContent = "—";
    if (dropOnlineQr) dropOnlineQr.innerHTML = "";

    var sent = client && typeof client.createDropSession === "function" && client.createDropSession();
    if (!sent) {
      fetch("https://netdrop-signaling.onrender.com/api/drop/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          host_peer_id: config.deviceId,
          host_name: config.deviceName,
          device_type: "mobile"
        })
      })
        .then(function (r) { return r.json(); })
        .then(function (res) {
          if (res && res.ok && res.url) {
            handleEngineEvent({ type: "drop_session_created", session_id: res.session_id, url: res.url, expires_in: res.expires_in });
          } else {
            if (dropOnlineDot) dropOnlineDot.className = "dot dot-error";
            if (dropOnlineStatus) dropOnlineStatus.textContent = "Serveur inaccessible — essayez l'onglet Hors-ligne.";
          }
        })
        .catch(function () {
          if (dropOnlineDot) dropOnlineDot.className = "dot dot-error";
          if (dropOnlineStatus) dropOnlineStatus.textContent = "Pas d'Internet — utilisez l'onglet Hors-ligne.";
        });
    }
  }

  function setDropModalMode(mode) {
    activeDropMode = mode === "offline" ? "offline" : "online";
    if (btnDropTabOnline) btnDropTabOnline.classList.toggle("active", activeDropMode === "online");
    if (btnDropTabOffline) btnDropTabOffline.classList.toggle("active", activeDropMode === "offline");
    if (dropPaneOnline) dropPaneOnline.classList.toggle("hidden", activeDropMode !== "online");
    if (dropPaneOffline) dropPaneOffline.classList.toggle("hidden", activeDropMode !== "offline");
    if (activeDropMode === "online") {
      if (typeof window.__ndStopOfflineDrop === "function") window.__ndStopOfflineDrop();
      if (!currentDropOnlineUrl) requestOnlineDropQr();
    } else if (typeof window.__ndStartOfflineDrop === "function") {
      window.__ndStartOfflineDrop();
    }
  }

  function openIphoneDropModal() {
    if (!iphoneDropModal) return;
    iphoneDropModal.classList.remove("hidden");
    setDropModalMode(signalingConnected ? "online" : "offline");
    if (signalingConnected) requestOnlineDropQr();
  }

  function closeIphoneDropModal() {
    if (iphoneDropModal) iphoneDropModal.classList.add("hidden");
    if (typeof window.__ndStopOfflineDrop === "function") window.__ndStopOfflineDrop();
  }

  if (btnSendNearbyScan) {
    btnSendNearbyScan.addEventListener("click", function () { runNearbyScan(true); });
  }
  if (btnOpenIphoneDrop) {
    btnOpenIphoneDrop.addEventListener("click", openIphoneDropModal);
  }
  if (btnCloseIphoneDrop) {
    btnCloseIphoneDrop.addEventListener("click", closeIphoneDropModal);
  }
  if (iphoneDropModal) {
    iphoneDropModal.addEventListener("click", function (ev) {
      if (ev.target === iphoneDropModal) closeIphoneDropModal();
    });
  }
  if (btnDropTabOnline) {
    btnDropTabOnline.addEventListener("click", function () { setDropModalMode("online"); });
  }
  if (btnDropTabOffline) {
    btnDropTabOffline.addEventListener("click", function () { setDropModalMode("offline"); });
  }
  if (btnDropOnlineRefresh) {
    btnDropOnlineRefresh.addEventListener("click", requestOnlineDropQr);
  }
  if (btnDropOnlineCopy) {
    btnDropOnlineCopy.addEventListener("click", function () {
      if (currentDropOnlineUrl) copyText(currentDropOnlineUrl, btnDropOnlineCopy, "Lien copié");
    });
  }
  if (btnDropOnlineSend) {
    btnDropOnlineSend.addEventListener("click", function () {
      if (!pairedDropPeer) return;
      closeIphoneDropModal();
      sendFilesDirectToPeer(pairedDropPeer.id, pairedDropPeer.name);
    });
  }

  // --- Mode Hors-ligne (Zéro data) via plugin natif Capacitor OfflineDrop ---
  var offlineIncomingMap = new Map();
  var offlineListenersBound = false;

  function getOfflineDropPlugin() {
    return (window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.OfflineDrop) || null;
  }

  function renderOfflineUrl(res) {
    if (!res) return;
    currentDropOfflineUrl = String(res.url || "");
    var hasIp = Boolean(res.hasIp && currentDropOfflineUrl);
    if (dropOfflineError) dropOfflineError.classList.toggle("hidden", hasIp);
    if (dropOfflineQrWrap) dropOfflineQrWrap.classList.toggle("hidden", !hasIp);
    if (hasIp) {
      if (dropOfflineUrl) dropOfflineUrl.textContent = currentDropOfflineUrl;
      if (dropOfflineQr && window.NetDropQR) {
        try {
          dropOfflineQr.innerHTML = window.NetDropQR.toSvg(currentDropOfflineUrl, 210);
        } catch (_e) {
          dropOfflineQr.textContent = "QR indisponible";
        }
      }
    }
  }

  function renderOfflineSharedFiles(files) {
    if (!dropOfflineSharedList) return;
    var arr = Array.isArray(files) ? files : [];
    if (!arr.length) {
      dropOfflineSharedList.innerHTML = '<div class="empty-state" style="padding:6px 0;">Aucun fichier partagé pour l\'instant.</div>';
      return;
    }
    dropOfflineSharedList.innerHTML = "";
    var plugin = getOfflineDropPlugin();
    arr.forEach(function (f) {
      var row = document.createElement("div");
      row.className = "drop-offline-row";
      row.innerHTML =
        '<span class="name">' + escapeHtml(f.name || f.id) + "</span>" +
        '<span class="brand-sub" style="flex-shrink:0;">' + escapeHtml(formatBytes(f.size || 0)) + "</span>" +
        '<button type="button" class="btn btn-secondary btn-sm" style="padding:4px 8px;">×</button>';
      row.querySelector("button").addEventListener("click", function () {
        if (!plugin) return;
        plugin.removeSharedFile({ id: String(f.id) }).then(function (r) {
          renderOfflineSharedFiles(r && r.files);
        }).catch(function () {});
      });
      dropOfflineSharedList.appendChild(row);
    });
  }

  function renderOfflineIncoming() {
    if (!dropOfflineIncomingList) return;
    dropOfflineIncomingList.innerHTML = "";
    offlineIncomingMap.forEach(function (item) {
      var pct = item.total > 0 ? Math.min(100, (item.received * 100) / item.total) : 0;
      var row = document.createElement("div");
      row.className = "drop-offline-row";
      row.style.flexDirection = "column";
      row.style.alignItems = "stretch";
      row.innerHTML =
        '<div style="display:flex;justify-content:space-between;gap:8px;">' +
          '<span class="name">' + escapeHtml(item.name) + "</span>" +
          '<span class="brand-sub" style="flex-shrink:0;">' + escapeHtml(item.status) + "</span>" +
        "</div>" +
        '<div class="progress-track"><div class="progress-fill" style="width:' + pct.toFixed(0) + '%"></div></div>';
      dropOfflineIncomingList.appendChild(row);
    });
  }

  function bindOfflineListeners(plugin) {
    if (offlineListenersBound || !plugin || typeof plugin.addListener !== "function") return;
    offlineListenersBound = true;
    plugin.addListener("uploadProgress", function (ev) {
      if (!ev || !ev.transferId) return;
      offlineIncomingMap.set(ev.transferId, {
        name: String(ev.name || "fichier"),
        received: Number(ev.receivedBytes || 0),
        total: Number(ev.totalBytes || 0),
        status: Number(ev.speedMbps || 0).toFixed(1) + " Mo/s"
      });
      renderOfflineIncoming();
    });
    plugin.addListener("uploadComplete", function (ev) {
      if (!ev) return;
      offlineIncomingMap.set(ev.transferId || String(Date.now()), {
        name: String(ev.name || "fichier"),
        received: Number(ev.totalBytes || 0),
        total: Number(ev.totalBytes || 0),
        status: "Reçu"
      });
      renderOfflineIncoming();
      if (typeof receivedItems !== "undefined" && Array.isArray(receivedItems)) {
        receivedItems.unshift({
          name: String(ev.name || "fichier"),
          size: Number(ev.totalBytes || 0),
          saved_path: String(ev.savedPath || "Downloads/NetDrop/" + (ev.name || "fichier")),
          ts: Date.now()
        });
        if (typeof renderReceived === "function") renderReceived();
      }
      showToast("Reçu (hors-ligne) : " + (ev.name || "fichier"));
    });
    plugin.addListener("uploadCancelled", function (ev) {
      if (!ev || !ev.transferId) return;
      offlineIncomingMap.set(ev.transferId, {
        name: String(ev.name || "fichier"),
        received: 0,
        total: 1,
        status: "Annulé"
      });
      renderOfflineIncoming();
    });
  }

  window.__ndStartOfflineDrop = function () {
    var plugin = getOfflineDropPlugin();
    if (!plugin) {
      if (dropOfflineError) {
        dropOfflineError.textContent = "Le mode Hors-ligne (Zéro data) est disponible dans l'application Android NetDrop.";
        dropOfflineError.classList.remove("hidden");
      }
      if (dropOfflineQrWrap) dropOfflineQrWrap.classList.add("hidden");
      return;
    }
    bindOfflineListeners(plugin);
    plugin.startServer({ port: 8787 })
      .then(function (res) { renderOfflineUrl(res); })
      .catch(function (err) {
        if (dropOfflineError) {
          dropOfflineError.textContent = "Erreur serveur local : " + String((err && err.message) || err);
          dropOfflineError.classList.remove("hidden");
        }
      });
  };

  window.__ndStopOfflineDrop = function () {
    var plugin = getOfflineDropPlugin();
    if (plugin && typeof plugin.stopServer === "function") {
      plugin.stopServer().catch(function () {});
    }
    currentDropOfflineUrl = "";
  };

  if (btnDropOpenHotspot) {
    btnDropOpenHotspot.addEventListener("click", function () {
      var plugin = getOfflineDropPlugin();
      if (plugin && typeof plugin.openHotspotSettings === "function") {
        plugin.openHotspotSettings().catch(function () {});
      } else {
        showToast("Ouvrez les réglages Hotspot / Wi-Fi de votre téléphone.");
      }
    });
  }
  if (btnDropOfflineRefreshIp) {
    btnDropOfflineRefreshIp.addEventListener("click", function () {
      var plugin = getOfflineDropPlugin();
      if (!plugin) return;
      plugin.refreshIp().then(function (res) {
        renderOfflineUrl(res);
        if (res && res.hasIp) showToast("IP mise à jour : " + res.ip);
      }).catch(function () {});
    });
  }
  if (btnDropOfflineCopy) {
    btnDropOfflineCopy.addEventListener("click", function () {
      if (currentDropOfflineUrl) copyText(currentDropOfflineUrl, btnDropOfflineCopy, "Lien hors-ligne copié");
    });
  }
  if (btnDropOfflinePick) {
    btnDropOfflinePick.addEventListener("click", function () {
      var plugin = getOfflineDropPlugin();
      if (!plugin) return;
      plugin.pickFilesToShare().then(function (res) {
        renderOfflineSharedFiles(res && res.files);
      }).catch(function () {});
    });
  }

  function runNearbyScan(showFeedback) {
    if (nearbyStatusText) nearbyStatusText.textContent = "Analyse du réseau en cours…";
    if (btnScanNearby) btnScanNearby.disabled = true;

    // 1) Fallback même IP publique via le serveur (sans exposer d'URL)
    if (client && typeof client.scanNearbySignaling === "function") {
      client.scanNearbySignaling();
    }

    // 2) Scan UDP 47892 natif Android (MulticastLock)
    var nativePlugin =
      window.Capacitor &&
      window.Capacitor.isNativePlatform &&
      window.Capacitor.isNativePlatform() &&
      window.Capacitor.Plugins &&
      window.Capacitor.Plugins.NetDropStorage;

    var p = (nativePlugin && typeof nativePlugin.scanNearbyDevices === "function")
      ? nativePlugin.scanNearbyDevices({
          deviceId: config.deviceId,
          deviceName: config.deviceName,
          appVersion: APP_VERSION,
          udpPort: 47892,
          timeoutMs: 1600
        })
      : Promise.resolve({ devices: [] });

    return p
      .then(function (res) {
        var devs = (res && Array.isArray(res.devices)) ? res.devices : [];
        devs.forEach(function (d) {
          if (!d || !d.id || d.id === config.deviceId) return;
          nearbyDevices.set(String(d.id), {
            id: String(d.id),
            name: String(d.name || d.id),
            type: String(d.type || "pc").toLowerCase(),
            version: String(d.version || ""),
            http_port: Number(d.http_port || 0),
            ip: String(d.ip || ""),
            source: "udp"
          });
          if (d.ip && Number(d.http_port || 0) > 0) {
            lanPeers.set(String(d.id), {
              device_id: String(d.id),
              device_name: String(d.name || d.id),
              device_type: String(d.type || "pc").toLowerCase(),
              ip: String(d.ip),
              http_port: Number(d.http_port),
              transport: "lan_http"
            });
          }
        });
        renderNearbyDevices();
        renderPeers();
        var count = nearbyDevices.size;
        if (nearbyStatusText) {
          nearbyStatusText.textContent = count
            ? count + " appareil(s) détecté(s) à proximité ✓"
            : "Aucun appareil détecté. Relancez l’analyse si besoin.";
        }
        if (showFeedback) {
          showToast(count ? count + " appareil(s) trouvé(s) !" : "Aucun nouvel appareil à proximité.");
        }
      })
      .catch(function () {
        if (nearbyStatusText) nearbyStatusText.textContent = "Analyse UDP indisponible (secours même réseau actif).";
      })
      .finally(function () {
        if (btnScanNearby) btnScanNearby.disabled = false;
      });
  }

  function sendNativeNearbyAnnounce() {
    var nativePlugin =
      window.Capacitor &&
      window.Capacitor.isNativePlatform &&
      window.Capacitor.isNativePlatform() &&
      window.Capacitor.Plugins &&
      window.Capacitor.Plugins.NetDropStorage;
    if (nativePlugin && typeof nativePlugin.announceNearby === "function") {
      nativePlugin.announceNearby({
        deviceId: config.deviceId,
        deviceName: config.deviceName,
        appVersion: APP_VERSION,
        udpPort: 47892
      }).catch(function () {});
    }
  }

  if (btnScanNearby) {
    btnScanNearby.addEventListener("click", function () { runNearbyScan(true); });
  }

  // ------------------------------------------------------------------
  // Onglet Télécharger (hybride : direct Android ou distant sur PC)
  // ------------------------------------------------------------------
  var DIRECT_MEDIA_RE = /\.(?:mp4|mov|webm|m4v|mkv|mp3|m4a|wav|ogg|flac|pdf|zip|rar|7z|apk|jpg|jpeg|png|webp|gif)(?:[?#]|$)/i;

  function isDirectMediaUrl(urlStr) {
    var clean = String(urlStr || "").trim();
    if (!/^https?:\/\//i.test(clean)) return false;
    return DIRECT_MEDIA_RE.test(clean);
  }

  function renderDownloadPcMenu() {
    if (!selectDlPc) return;
    var prev = selectDlPc.value;
    selectDlPc.innerHTML = "";
    var onlinePeers = [];
    (config.peers || []).forEach(function (p) {
      if (p && p.id && peerOnline.get(p.id)) {
        onlinePeers.push(p);
      }
    });
    if (!onlinePeers.length) {
      var emptyOpt = document.createElement("option");
      emptyOpt.value = "";
      emptyOpt.textContent = "Aucun PC appairé en ligne";
      selectDlPc.appendChild(emptyOpt);
      return;
    }
    onlinePeers.forEach(function (p) {
      var opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = (p.name || p.id) + " (en ligne)";
      selectDlPc.appendChild(opt);
    });
    if (prev && onlinePeers.some(function (p) { return p.id === prev; })) {
      selectDlPc.value = prev;
    }
  }

  function updateDlModeHint() {
    var mode = selectDlMode ? selectDlMode.value : "phone";
    if (dlPcOptions) {
      dlPcOptions.classList.toggle("hidden", mode !== "pc");
    }
    if (!dlModeHint) return;
    var url = inputDlUrl ? inputDlUrl.value.trim() : "";
    if (mode === "pc") {
      dlModeHint.textContent = selectDlPc && selectDlPc.value
        ? "Mode PC : la tâche sera exécutée par le PC NetDrop sélectionné."
        : "Aucun PC appairé en ligne — passez en mode « Directement sur ce téléphone ».";
      return;
    }
    if (url && isDirectMediaUrl(url)) {
      dlModeHint.textContent = "Mode autonome : téléchargement direct dans Downloads/NetDrop.";
    } else {
      dlModeHint.textContent = "Mode autonome (sans PC) : YouTube, Facebook, TikTok, Instagram, X & liens directs → Downloads/NetDrop.";
    }
  }

  function renderMobileDownloads() {
    if (!dlListEl) return;
    var arr = Array.from(mobileDownloads.values()).reverse();
    if (!arr.length) {
      dlListEl.innerHTML = '<div class="empty-state">Aucun téléchargement pour le moment.</div>';
      return;
    }
    dlListEl.innerHTML = "";
    arr.forEach(function (item) {
      var card = document.createElement("div");
      card.className = "transfer-card";
      var pct = Math.max(0, Math.min(100, Number(item.pct || 0)));
      var barClass =
        item.status === "completed" ? "done" :
        item.status === "paused" ? "paused" :
        ((item.status === "failed" || item.status === "cancelled") ? "error" : "");
      var statusLabel =
        item.status === "completed" ? "Terminé ✓" :
        item.status === "failed" ? "Erreur" :
        item.status === "remote" ? "Lancé sur PC ✓" :
        item.status === "paused" ? "En pause" :
        item.status === "cancelling" ? "Annulation…" :
        item.status === "cancelled" ? "Annulé" :
        item.status === "queued" ? "En attente…" :
        item.status === "preparing" ? "Préparation…" :
        "En cours…";
      var meta = item.status === "cancelling" ? "Annulation…" : (item.meta || (pct + "%"));
      var canCancelDl = (item.status === "queued" || item.status === "preparing" || item.status === "downloading" || item.status === "paused" || item.status === "cancelling")
        && (item.isDirect || item.isBrowserDownload || Boolean(item.abortController));
      var canPauseDl = item.status === "downloading" && item.acceptsRanges !== false && (item.isDirect || item.isBrowserDownload);
      var canResumeDl = item.status === "paused" && (item.isDirect || item.isBrowserDownload);
      var actionBtns = "";
      if (canCancelDl) {
        var toggleHtml = "";
        if (canPauseDl) {
          toggleHtml = '<button class="btn btn-pause-soft btn-sm btn-dl-action" data-pause-dl="' + escapeHtml(item.id) + '" type="button">⏸ Pause</button>';
        } else if (canResumeDl) {
          toggleHtml = '<button class="btn btn-resume-soft btn-sm btn-dl-action" data-resume-dl="' + escapeHtml(item.id) + '" type="button">▶ Reprendre</button>';
        }
        actionBtns =
          '<div class="btn-dl-actions-row">' +
          toggleHtml +
          '<button class="btn btn-danger-soft btn-sm btn-dl-action" data-cancel-dl="' + escapeHtml(item.id) + '" type="button"' + (item.status === "cancelling" ? " disabled" : "") + '>' + (item.status === "cancelling" ? "Annulation…" : "✕ Annuler") + "</button>" +
          "</div>";
      } else if (item.status === "cancelled") {
        actionBtns =
          '<div class="btn-dl-actions-row">' +
          '<button class="btn btn-secondary btn-sm btn-dl-action" data-retry-dl="' + escapeHtml(item.id) + '" type="button">Relancer</button>' +
          '<button class="btn btn-danger-soft btn-sm btn-dl-action" data-remove-dl="' + escapeHtml(item.id) + '" type="button">Supprimer</button>' +
          "</div>";
      } else if (item.status === "completed" && (item.contentUri || item.savedPath)) {
        actionBtns = '<button class="btn btn-primary btn-sm btn-dl-action" data-open-dl="' + escapeHtml(item.id) + '" type="button">Ouvrir</button>';
      }
      var isApkItem = Boolean(
        item.isAndroidApp || /\.(apk|xapk)$/i.test(String(item.title || ""))
      );
      var apkBadge = isApkItem
        ? ' <span class="badge-android-app">Application Android</span>'
        : "";
      card.innerHTML =
        '<div class="transfer-top">' +
          '<div class="transfer-name dl-wrap-text">' + svgIcon("download", 13) + " " + escapeHtml(item.title || item.url) + apkBadge + "</div>" +
          '<div class="transfer-status">' + escapeHtml(statusLabel) + "</div>" +
        "</div>" +
        '<div class="progress-track"><div class="progress-fill ' + barClass + '" style="width:' + pct + '%"></div></div>' +
        '<div class="transfer-meta">' +
          '<span class="dl-wrap-text dl-meta-text">' + escapeHtml(meta) + "</span>" +
          actionBtns +
        "</div>";
      dlListEl.appendChild(card);
    });

    Array.prototype.forEach.call(dlListEl.querySelectorAll("[data-pause-dl]"), function (btn) {
      btn.addEventListener("click", function () {
        var did = btn.getAttribute("data-pause-dl");
        var item = mobileDownloads.get(did);
        if (!item || item.status !== "downloading") return;
        btn.disabled = true;
        setTimeout(function () { btn.disabled = false; }, 450);
        item.status = "paused";
        item.meta = "En pause • " + Number(item.pct || 0) + " % • 0 Ko/s";
        renderMobileDownloads();
        if (item.isBrowserDownload) {
          var bp = getBrowserPlugin();
          if (bp && typeof bp.pauseBrowserDownload === "function") {
            bp.pauseBrowserDownload({ downloadId: did }).catch(function () {});
          }
          return;
        }
        var nativePlugin =
          window.Capacitor &&
          window.Capacitor.Plugins &&
          window.Capacitor.Plugins.NetDropStorage;
        if (nativePlugin && typeof nativePlugin.pauseDirectDownload === "function") {
          nativePlugin.pauseDirectDownload({ downloadId: did }).catch(function () {});
        }
      });
    });

    Array.prototype.forEach.call(dlListEl.querySelectorAll("[data-resume-dl]"), function (btn) {
      btn.addEventListener("click", function () {
        var did = btn.getAttribute("data-resume-dl");
        var item = mobileDownloads.get(did);
        if (!item || item.status !== "paused") return;
        btn.disabled = true;
        setTimeout(function () { btn.disabled = false; }, 450);
        item.status = "downloading";
        item.meta = "Reprise… (" + Number(item.pct || 0) + " %)";
        renderMobileDownloads();
        if (item.isBrowserDownload) {
          var bp = getBrowserPlugin();
          if (bp && typeof bp.resumeBrowserDownload === "function") {
            bp.resumeBrowserDownload({ downloadId: did }).catch(function () {});
          }
          return;
        }
        var nativePlugin =
          window.Capacitor &&
          window.Capacitor.Plugins &&
          window.Capacitor.Plugins.NetDropStorage;
        var resumeFn = item.isPlatform
          ? (nativePlugin && typeof nativePlugin.resumePlatformDownload === "function" ? nativePlugin.resumePlatformDownload : null)
          : (nativePlugin && typeof nativePlugin.resumeDirectDownload === "function" ? nativePlugin.resumeDirectDownload : null);
        if (resumeFn) {
          attachDirectDownloadPromise(did, resumeFn.call(nativePlugin, { downloadId: did }), Boolean(item.isPlatform));
        }
      });
    });

    Array.prototype.forEach.call(dlListEl.querySelectorAll("[data-cancel-dl]"), function (btn) {
      btn.addEventListener("click", function () {
        var did = btn.getAttribute("data-cancel-dl");
        var item = mobileDownloads.get(did);
        if (!item || item.status === "cancelling" || item.status === "cancelled" || item.status === "completed") return;
        btn.disabled = true;
        btn.textContent = "Annulation…";
        item.status = "cancelling";
        item.meta = "Annulation…";
        renderMobileDownloads();
        if (item.abortController) {
          try { item.abortController.abort(); } catch (_e) {}
          item.abortController = null;
          item.status = "cancelled";
          item.meta = "Téléchargement annulé.";
          renderMobileDownloads();
          return;
        }
        if (item.isBrowserDownload) {
          var bp = getBrowserPlugin();
          if (bp && typeof bp.cancelBrowserDownload === "function") {
            bp.cancelBrowserDownload({ downloadId: did })
              .catch(function () {})
              .finally(function () {
                var cur = mobileDownloads.get(did);
                if (cur && cur.status === "cancelling") {
                  cur.status = "cancelled";
                  cur.meta = "Téléchargement annulé.";
                  renderMobileDownloads();
                }
              });
            return;
          }
        }
        var nativePlugin =
          window.Capacitor &&
          window.Capacitor.Plugins &&
          window.Capacitor.Plugins.NetDropStorage;
        if (nativePlugin && typeof nativePlugin.cancelDirectDownload === "function") {
          nativePlugin.cancelDirectDownload({ downloadId: did })
            .catch(function () {})
            .finally(function () {
              var cur = mobileDownloads.get(did);
              if (cur && cur.status === "cancelling") {
                cur.status = "cancelled";
                cur.meta = "Téléchargement annulé.";
                renderMobileDownloads();
              }
            });
          return;
        }
        item.status = "cancelled";
        item.meta = "Téléchargement annulé.";
        renderMobileDownloads();
      });
    });

    Array.prototype.forEach.call(dlListEl.querySelectorAll("[data-retry-dl]"), function (btn) {
      btn.addEventListener("click", function () {
        var did = btn.getAttribute("data-retry-dl");
        var item = mobileDownloads.get(did);
        if (!item) return;
        var retryUrl = item.url || "";
        var wasBrowser = Boolean(item.isBrowserDownload);
        mobileDownloads.delete(did);
        renderMobileDownloads();
        if (!retryUrl) return;
        if (wasBrowser) {
          openInAppBrowser(retryUrl, false);
        } else if (typeof startMobileDownload === "function") {
          if (inputDlUrl) inputDlUrl.value = retryUrl;
          startMobileDownload({
            url: retryUrl,
            quality: item.quality || "best",
            sendBack: Boolean(item.sendBack),
            headers: item.headers || {}
          });
        }
      });
    });

    Array.prototype.forEach.call(dlListEl.querySelectorAll("[data-remove-dl]"), function (btn) {
      btn.addEventListener("click", function () {
        var did = btn.getAttribute("data-remove-dl");
        mobileDownloads.delete(did);
        renderMobileDownloads();
      });
    });

    Array.prototype.forEach.call(dlListEl.querySelectorAll("[data-open-dl]"), function (btn) {
      btn.addEventListener("click", function () {
        var did = btn.getAttribute("data-open-dl");
        var item = mobileDownloads.get(did);
        if (!item) return;
        if (item.isBrowserDownload) {
          var bp = getBrowserPlugin();
          if (bp && typeof bp.openBrowserDownload === "function") {
            bp.openBrowserDownload({
              downloadId: item.id,
              contentUri: item.contentUri || "",
              savedPath: item.savedPath || "",
              mimeType: item.mimeType || "",
              fileName: item.title || "",
              sourceDomain: item.sourceDomain || ""
            }).catch(function () {
              showToast("Impossible d'ouvrir ce fichier.");
            });
          }
          return;
        }
        var nativePlugin =
          window.Capacitor &&
          window.Capacitor.Plugins &&
          window.Capacitor.Plugins.NetDropStorage;
        if (nativePlugin && typeof nativePlugin.openSavedFile === "function") {
          nativePlugin.openSavedFile({
            contentUri: item.contentUri || "",
            savedPath: item.savedPath || "",
            mimeType: item.mimeType || "*/*"
          }).catch(function () {
            showToast("Aucune application disponible pour ouvrir ce fichier.");
          });
        }
      });
    });
  }

  function applySharedUrl(rawUrl) {
    var clean = String(rawUrl || "").trim();
    if (!clean || !/^https?:\/\//i.test(clean)) return;
    switchToTab("tab-download");
    if (inputDlUrl) {
      inputDlUrl.value = clean;
      updateDlModeHint();
    }
    showToast("Lien importé dans Télécharger !");
  }

  function formatNumFr(val, dec) {
    var n = Number(val || 0);
    if (!isFinite(n)) n = 0;
    return n.toFixed(dec == null ? 1 : dec).replace(".", ",");
  }

  function formatEtaFr(seconds) {
    var s = Number(seconds);
    if (!isFinite(s) || s <= 0) return "";
    s = Math.round(s);
    if (s < 60) return s + " s restantes";
    var m = Math.floor(s / 60);
    if (m < 60) return m + " min restantes";
    var h = Math.floor(m / 60);
    var remM = m % 60;
    return h + " h " + (remM < 10 ? "0" : "") + remM + " min restantes";
  }

  function parseUnitBytes(numStr, unitStr) {
    var v = parseFloat(String(numStr || "0").replace(",", "."));
    if (!isFinite(v) || v <= 0) return 0;
    var u = String(unitStr || "B").toLowerCase();
    if (u === "kib") return Math.round(v * 1024);
    if (u === "mib") return Math.round(v * 1024 * 1024);
    if (u === "gib") return Math.round(v * 1024 * 1024 * 1024);
    if (u === "kb") return Math.round(v * 1000);
    if (u === "mb") return Math.round(v * 1000 * 1000);
    if (u === "gb") return Math.round(v * 1000 * 1000 * 1000);
    return Math.round(v);
  }

  function parseYtDlpProgressLine(line) {
    var txt = String(line || "");
    var out = { pct: 0, total: 0, downloaded: 0, speedMbps: 0, eta: -1, fragCurrent: 0, fragTotal: 0 };
    if (!txt) return out;
    var mPct = txt.match(/([0-9]+(?:\.[0-9]+)?)\s*%/);
    if (mPct) out.pct = Math.max(0, Math.min(99, Math.round(parseFloat(mPct[1]))));
    var mFrag = txt.match(/\(frag\s+([0-9]+)\s*\/\s*([0-9]+)\)/i);
    if (mFrag) {
      out.fragCurrent = parseInt(mFrag[1], 10) || 0;
      out.fragTotal = parseInt(mFrag[2], 10) || 0;
      if (out.fragTotal > 0) {
        out.pct = Math.max(out.pct, Math.min(99, Math.round((out.fragCurrent * 100) / out.fragTotal)));
      }
    }
    var mSize = txt.match(/of\s+(~?\s*)([0-9]+(?:\.[0-9]+)?)\s*(KiB|MiB|GiB|KB|MB|GB|B)/i);
    if (mSize) {
      var approx = (mSize[1] || "").indexOf("~") >= 0;
      var est = parseUnitBytes(mSize[2], mSize[3]);
      if (!(approx && out.fragCurrent > 0 && out.fragCurrent < 5 && est > 2500 * 1024 * 1024)) {
        out.total = est;
      }
    }
    var mSpd = txt.match(/at\s+([0-9]+(?:\.[0-9]+)?)\s*(KiB|MiB|GiB|KB|MB|GB|B)\/s/i);
    if (mSpd) out.speedMbps = parseUnitBytes(mSpd[1], mSpd[2]) / (1024 * 1024);
    var mEta = txt.match(/ETA\s+([0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?)/i);
    if (mEta) {
      var parts = mEta[1].split(":").map(function (p) { return parseInt(p, 10) || 0; });
      if (parts.length === 3) out.eta = parts[0] * 3600 + parts[1] * 60 + parts[2];
      else if (parts.length === 2) out.eta = parts[0] * 60 + parts[1];
    }
    if (out.total > 0 && out.pct > 0) out.downloaded = Math.round(out.total * (out.pct / 100));
    return out;
  }

  function formatCleanDownloadMeta(ev, prevPct) {
    var parsed = ev.line ? parseYtDlpProgressLine(ev.line) : { pct: 0, total: 0, downloaded: 0, speedMbps: 0, eta: -1, fragCurrent: 0, fragTotal: 0 };
    var rawPct = Math.max(Number(ev.pct || 0), parsed.pct);
    var pct = Math.max(0, Math.min(99, Math.round(rawPct)));
    if (prevPct && prevPct > 0 && prevPct < 99 && pct > 0) pct = Math.max(prevPct, pct);
    var total = Number(ev.total || 0) > 0 ? Number(ev.total) : parsed.total;
    var downloaded = Number(ev.downloaded || 0) > 0 ? Number(ev.downloaded) : parsed.downloaded;
    if (downloaded === 0 && total > 0 && pct > 0) downloaded = Math.round(total * (pct / 100));
    var speed = Number(ev.speedMbps || 0) > 0 ? Number(ev.speedMbps) : parsed.speedMbps;
    var eta = (ev.eta != null && Number(ev.eta) > 0) ? Number(ev.eta) : parsed.eta;
    var fragCur = Number(ev.fragCurrent || 0) || parsed.fragCurrent;
    var fragTot = Number(ev.fragTotal || 0) || parsed.fragTotal;

    var parts = [pct + " %"];
    if (total > 0) {
      parts.push(formatBytes(downloaded).replace(".", ",") + " / " + formatBytes(total).replace(".", ","));
    } else if (fragTot > 0) {
      parts.push("Fragment " + fragCur + "/" + fragTot);
    }
    if (speed > 0) {
      parts.push(formatNumFr(speed, speed < 10 ? 1 : 1) + " Mo/s");
    }
    var etaTxt = formatEtaFr(eta);
    if (etaTxt) parts.push(etaTxt);
    return { pct: pct, meta: parts.join(" • ") };
  }

  function base64ToUint8Array(b64) {
    var bin = atob(String(b64 || ""));
    var len = bin.length;
    var bytes = new Uint8Array(len);
    for (var i = 0; i < len; i++) {
      bytes[i] = bin.charCodeAt(i);
    }
    return bytes;
  }

  function createNativeSharedFileHandle(meta) {
    var nativePath = String((meta && meta.path) || "");
    var totalSize = Math.max(0, Number((meta && meta.size) || 0));
    var fileName = String((meta && meta.name) || "fichier_partage");
    var mimeType = String((meta && meta.mimeType) || "application/octet-stream");
    function readRangeBuffer(start, end) {
      var s = Math.max(0, Math.floor(Number(start || 0)));
      var e = Math.max(s, Math.min(totalSize, Math.floor(Number(end == null ? totalSize : end))));
      var length = Math.max(0, e - s);
      var nativePlugin =
        window.Capacitor &&
        window.Capacitor.Plugins &&
        window.Capacitor.Plugins.NetDropStorage;
      if (!nativePlugin || typeof nativePlugin.readSharedFileChunk !== "function") {
        return Promise.reject(new Error("Lecture de fichier partagé indisponible."));
      }
      if (length === 0) return Promise.resolve(new ArrayBuffer(0));
      var out = new Uint8Array(length);
      var pos = 0;
      var step = 262144;
      function nextChunk() {
        if (pos >= length) return Promise.resolve(out.buffer);
        var reqLen = Math.min(step, length - pos);
        return nativePlugin.readSharedFileChunk({
          path: nativePath,
          offset: s + pos,
          length: reqLen
        }).then(function (res) {
          var bytes = base64ToUint8Array((res && res.base64) || "");
          if (!bytes.length) return out.buffer;
          var copyLen = Math.min(bytes.length, length - pos);
          out.set(bytes.subarray(0, copyLen), pos);
          pos += copyLen;
          return nextChunk();
        });
      }
      return nextChunk();
    }
    return {
      name: fileName,
      size: totalSize,
      type: mimeType,
      lastModified: Date.now(),
      __nativeSharedPath: nativePath,
      slice: function (start, end) {
        var s = Math.max(0, Math.floor(Number(start || 0)));
        var e = Math.max(s, Math.min(totalSize, Math.floor(Number(end == null ? totalSize : end))));
        return {
          size: e - s,
          type: mimeType,
          arrayBuffer: function () { return readRangeBuffer(s, e); }
        };
      },
      arrayBuffer: function () { return readRangeBuffer(0, totalSize); }
    };
  }

  function ingestSharedNativeFiles(files) {
    if (!Array.isArray(files) || !files.length) return;
    var addedCount = 0;
    files.forEach(function (meta) {
      if (!meta || !meta.path) return;
      var exists = selectedFiles.some(function (x) {
        return x.__nativeSharedPath && x.__nativeSharedPath === meta.path;
      });
      if (!exists) {
        selectedFiles.push(createNativeSharedFileHandle(meta));
        addedCount += 1;
      }
    });
    if (addedCount > 0) {
      renderSelectedFiles();
      switchToTab("tab-send");
      showToast(addedCount + " fichier(s) prêt(s) à envoyer via NetDrop");
    }
  }

  function setupShareAndDirectDownloadListeners() {
    var nativePlugin =
      window.Capacitor &&
      window.Capacitor.isNativePlatform &&
      window.Capacitor.isNativePlatform() &&
      window.Capacitor.Plugins &&
      window.Capacitor.Plugins.NetDropStorage;
    if (!nativePlugin) return;

    if (typeof nativePlugin.addListener === "function") {
      nativePlugin.addListener("sharedUrlReceived", function (ev) {
        if (ev && ev.url) applySharedUrl(ev.url);
      });
      nativePlugin.addListener("sharedFilesReceived", function (ev) {
        if (ev && Array.isArray(ev.files)) ingestSharedNativeFiles(ev.files);
      });
      nativePlugin.addListener("networkChanged", function (ev) {
        if (ev && ev.online) {
          if (client && typeof client.forceReconnect === "function") {
            client.forceReconnect("android_network_" + String(ev.type || "change"));
          }
          if (mapController && typeof mapController.onNetworkRestored === "function") {
            mapController.onNetworkRestored();
          }
        }
      });
      nativePlugin.addListener("directDownloadProgress", function (ev) {
        if (!ev || !ev.downloadId) return;
        if (ev.codecLog) {
          pushDiagLog("info", "[Codec] " + ev.codecLog);
        }
        var item = mobileDownloads.get(ev.downloadId);
        if (!item) return;
        if (ev.status === "cancelled") {
          item.status = "cancelled";
          item.meta = "Téléchargement annulé.";
          renderMobileDownloads();
          return;
        }
        if (item.status === "cancelling" || item.status === "cancelled") {
          return;
        }
        if (typeof ev.acceptsRanges === "boolean") {
          item.acceptsRanges = ev.acceptsRanges;
        }
        if (ev.status === "paused") {
          item.status = "paused";
          if (ev.pct != null) item.pct = Number(ev.pct);
          item.meta = "En pause • " + Number(item.pct || 0) + " % • 0 Ko/s";
          renderMobileDownloads();
          return;
        }
        if (ev.status === "downloading" && item.status === "paused") {
          item.status = "downloading";
        }
        item.title = ev.fileName || item.title;
        if (ev.rangeFallback) {
          item.pct = 0;
          item.meta = ev.statusText || "Reprise non supportée par ce serveur — redémarrage à 0 %";
          showToast(item.meta);
          renderMobileDownloads();
          return;
        }
        if (ev.statusText) {
          if (ev.pct) item.pct = Math.max(Number(item.pct || 0), Number(ev.pct));
          item.meta = ev.statusText;
          renderMobileDownloads();
          return;
        }
        var clean = formatCleanDownloadMeta(ev, item.pct);
        item.pct = clean.pct;
        item.meta = clean.meta;
        renderMobileDownloads();
      });
    }

    if (typeof nativePlugin.getPendingSharedUrl === "function") {
      nativePlugin.getPendingSharedUrl()
        .then(function (res) {
          if (res && res.url) applySharedUrl(res.url);
        })
        .catch(function () {});
    }
    if (typeof nativePlugin.consumePendingSharedFiles === "function") {
      nativePlugin.consumePendingSharedFiles()
        .then(function (res) {
          if (res && Array.isArray(res.files)) ingestSharedNativeFiles(res.files);
        })
        .catch(function () {});
    }
  }

  function parseMasterM3u8Manifest(text, baseUrl, durationSec) {
    var content = String(text || "");
    if (!/#EXT-X-STREAM-INF/i.test(content)) return [];
    var lines = content.split(/\r?\n/);
    var byHeight = new Map();
    var dur = Number(durationSec || 0);
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i].trim();
      if (!/^#EXT-X-STREAM-INF/i.test(ln)) continue;
      var mr = ln.match(/RESOLUTION\s*=\s*(\d+)x(\d+)/i);
      var h = mr ? parseInt(mr[2], 10) : 720;
      var mab = ln.match(/AVERAGE-BANDWIDTH\s*=\s*(\d+)/i);
      var mb = ln.match(/(?:^|[,:\s])BANDWIDTH\s*=\s*(\d+)/i);
      var bw = mab ? parseInt(mab[1], 10) : (mb ? parseInt(mb[1], 10) : 0);
      var subUrl = "";
      for (var j = i + 1; j < lines.length; j++) {
        var nxt = lines[j].trim();
        if (!nxt) continue;
        if (nxt.charAt(0) === "#") break;
        try { subUrl = baseUrl ? new URL(nxt, baseUrl).href : nxt; } catch (_e) { subUrl = nxt; }
        break;
      }
      if (!subUrl) continue;
      var prev = byHeight.get(h);
      if (!prev || bw > prev.bw) {
        byHeight.set(h, { h: h, bw: bw, url: subUrl });
      }
    }
    var sorted = Array.from(byHeight.values()).sort(function (a, b) { return b.h - a.h; });
    var opts = sorted.map(function (it) {
      var sz = (it.bw > 0 && dur > 0) ? Math.round((it.bw / 8) * dur) : 0;
      return {
        id: it.h + "p",
        label: it.h + "p MP4 (H.264)",
        height: it.h,
        sizeBytes: sz,
        sizeText: sz > 0 ? "~ " + formatBytes(sz).replace(".", ",") : "",
        streamUrl: it.url,
        isAudio: false
      };
    });
    if (opts.length) {
      var audioSz = dur > 0 ? Math.round((320000 / 8) * dur) : 0;
      opts.push({
        id: "mp3",
        label: "Audio MP3 (320 kbps)",
        height: 0,
        sizeBytes: audioSz,
        sizeText: audioSz > 0 ? "~ " + formatBytes(audioSz).replace(".", ",") : "",
        streamUrl: baseUrl || sorted[0].url,
        isAudio: true
      });
    }
    return opts;
  }

  function closeQualitySheet() {
    if (qualitySheetBackdrop) qualitySheetBackdrop.classList.add("hidden");
    qsPendingCtx = null;
    qsSelectedOption = null;
  }

  function renderQualitySheetOptions(options) {
    if (!qsOptionsList) return;
    qsOptionsList.innerHTML = "";
    qsSelectedOption = options && options.length ? options[0] : null;
    (options || []).forEach(function (opt, idx) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "quality-option" + (idx === 0 ? " selected" : "");
      var left = document.createElement("div");
      left.className = "quality-option-left";
      var radio = document.createElement("span");
      radio.className = "quality-radio";
      var lbl = document.createElement("span");
      lbl.className = "quality-label";
      lbl.textContent = opt.label || opt.id;
      left.appendChild(radio);
      left.appendChild(lbl);
      btn.appendChild(left);
      if (opt.sizeText) {
        var sz = document.createElement("span");
        sz.className = "quality-size";
        sz.textContent = opt.sizeText;
        btn.appendChild(sz);
      }
      btn.addEventListener("click", function () {
        qsSelectedOption = opt;
        Array.prototype.forEach.call(qsOptionsList.querySelectorAll(".quality-option"), function (el) {
          el.classList.remove("selected");
        });
        btn.classList.add("selected");
      });
      qsOptionsList.appendChild(btn);
    });
    if (qsLoading) qsLoading.classList.add("hidden");
    qsOptionsList.classList.remove("hidden");
    if (btnQsConfirm) btnQsConfirm.disabled = !qsSelectedOption;
  }

  function formatDurationFr(sec) {
    var s = Math.round(Number(sec || 0));
    if (!isFinite(s) || s <= 0) return "";
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    var rem = s % 60;
    if (h > 0) return h + "h " + ("0" + m).slice(-2) + "min";
    return m + "min " + ("0" + rem).slice(-2) + "s";
  }

  function openQualitySheet(ctx) {
    var url = String((ctx && ctx.url) || "").trim();
    if (!/^https?:\/\//i.test(url)) {
      showToast("Saisissez une URL valide (http:// ou https://).");
      return;
    }
    qsPendingCtx = {
      url: url,
      masterUrl: String((ctx && ctx.masterUrl) || "").trim(),
      title: String((ctx && ctx.title) || "").trim(),
      referer: String((ctx && ctx.referer) || "").trim(),
      userAgent: String((ctx && ctx.userAgent) || "").trim(),
      cookie: String((ctx && ctx.cookie) || "").trim()
    };
    qsSelectedOption = null;
    if (qsTitle) qsTitle.textContent = qsPendingCtx.title || "Choisir la qualité";
    if (qsSubtitle) qsSubtitle.textContent = "Analyse des qualités…";
    if (qsLoading) qsLoading.classList.remove("hidden");
    if (qsOptionsList) {
      qsOptionsList.classList.add("hidden");
      qsOptionsList.innerHTML = "";
    }
    if (btnQsConfirm) btnQsConfirm.disabled = true;
    if (qualitySheetBackdrop) qualitySheetBackdrop.classList.remove("hidden");

    var reqCtx = qsPendingCtx;
    var nativePlugin =
      window.Capacitor &&
      window.Capacitor.isNativePlatform &&
      window.Capacitor.isNativePlatform() &&
      window.Capacitor.Plugins &&
      window.Capacitor.Plugins.NetDropStorage;

    var analyzePromise;
    if (nativePlugin && typeof nativePlugin.analyzeMediaUrl === "function") {
      analyzePromise = nativePlugin.analyzeMediaUrl({
        url: reqCtx.url,
        masterUrl: reqCtx.masterUrl,
        title: reqCtx.title,
        referer: reqCtx.referer,
        userAgent: reqCtx.userAgent,
        cookie: reqCtx.cookie
      });
    } else if (/\.m3u8(?:[?#]|$)/i.test(reqCtx.masterUrl || reqCtx.url)) {
      var mUrl = reqCtx.masterUrl || reqCtx.url;
      analyzePromise = fetch(mUrl)
        .then(function (r) { return r.ok ? r.text() : ""; })
        .then(function (txt) {
          var parsed = parseMasterM3u8Manifest(txt, mUrl, 0);
          return { ok: true, url: mUrl, title: reqCtx.title, duration: 0, options: parsed };
        })
        .catch(function () { return { ok: true, url: mUrl, title: reqCtx.title, duration: 0, options: [] }; });
    } else {
      analyzePromise = Promise.resolve({
        ok: true,
        url: reqCtx.url,
        title: reqCtx.title,
        duration: 0,
        options: [
          { id: "best", label: "Meilleure qualité MP4 (H.264)", height: 0, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: false },
          { id: "720p", label: "720p MP4 (H.264)", height: 720, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: false },
          { id: "480p", label: "480p MP4 (H.264)", height: 480, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: false },
          { id: "mp3", label: "Audio MP3 (320 kbps)", height: 0, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: true }
        ]
      });
    }

    analyzePromise
      .then(function (res) {
        if (qsPendingCtx !== reqCtx) return;
        if (res && res.title && qsTitle) qsTitle.textContent = String(res.title);
        var durTxt = res && res.duration ? formatDurationFr(res.duration) : "";
        if (qsSubtitle) qsSubtitle.textContent = durTxt ? ("Durée : " + durTxt + " • Choisissez une qualité") : "Sélectionnez la qualité souhaitée";
        var opts = (res && Array.isArray(res.options) && res.options.length) ? res.options : [
          { id: "best", label: "Meilleure qualité MP4 (H.264)", height: 0, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: false },
          { id: "720p", label: "720p MP4 (H.264)", height: 720, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: false },
          { id: "480p", label: "480p MP4 (H.264)", height: 480, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: false },
          { id: "mp3", label: "Audio MP3 (320 kbps)", height: 0, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: true }
        ];
        renderQualitySheetOptions(opts);
      })
      .catch(function () {
        if (qsPendingCtx !== reqCtx) return;
        if (qsSubtitle) qsSubtitle.textContent = "Sélection manuelle de la qualité";
        renderQualitySheetOptions([
          { id: "best", label: "Meilleure qualité MP4 (H.264)", height: 0, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: false },
          { id: "720p", label: "720p MP4 (H.264)", height: 720, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: false },
          { id: "480p", label: "480p MP4 (H.264)", height: 480, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: false },
          { id: "mp3", label: "Audio MP3 (320 kbps)", height: 0, sizeBytes: 0, sizeText: "", streamUrl: reqCtx.url, isAudio: true }
        ]);
      });
  }

  if (btnQsClose) btnQsClose.addEventListener("click", closeQualitySheet);
  if (btnQsCancel) btnQsCancel.addEventListener("click", closeQualitySheet);
  if (qualitySheetBackdrop) {
    qualitySheetBackdrop.addEventListener("click", function (ev) {
      if (ev.target === qualitySheetBackdrop) closeQualitySheet();
    });
  }
  if (btnQsConfirm) {
    btnQsConfirm.addEventListener("click", function () {
      if (!qsPendingCtx || !qsSelectedOption) return;
      var ctx = qsPendingCtx;
      var opt = qsSelectedOption;
      if (selectDlQuality && opt.id) selectDlQuality.value = opt.id;
      if (inputDlUrl && opt.streamUrl && !opt.isAudio) {
        inputDlUrl.value = opt.streamUrl;
      } else if (inputDlUrl) {
        inputDlUrl.value = ctx.url;
      }
      closeQualitySheet();
      startMobileDownload({
        referer: ctx.referer,
        userAgent: ctx.userAgent,
        cookie: ctx.cookie,
        qualityOverride: opt.id,
        urlOverride: opt.streamUrl || ctx.url
      });
    });
  }

  function attachDirectDownloadPromise(dlId, promise, isPlatform) {
    return promise
      .then(function (res) {
        var item = mobileDownloads.get(dlId);
        if (res && res.paused) {
          if (item) {
            item.status = "paused";
            if (res.pct != null) item.pct = Number(res.pct);
            item.meta = "En pause • " + Number(item.pct || 0) + " % • 0 Ko/s";
            renderMobileDownloads();
          }
          return;
        }
        if (res && res.codecSummary) {
          pushDiagLog("info", "[Vidéo] " + (res.fileName || "fichier") + " — " + res.codecSummary);
        }
        if (item) {
          item.title = (res && res.fileName) || item.title;
          item.status = "completed";
          item.pct = 100;
          item.contentUri = (res && res.contentUri) || "";
          item.savedPath = (res && res.savedPath) || "";
          item.mimeType = (res && res.mimeType) || (isPlatform ? "video/mp4" : "application/octet-stream");
          item.meta = "Enregistré dans " + ((res && res.savedPath) || "Downloads/NetDrop") + " (" + formatBytes((res && res.size) || 0) + ")";
          renderMobileDownloads();
        }
        if (res && res.fileName) {
          receivedItems.unshift({
            id: dlId,
            name: res.fileName,
            size: Number(res.size || 0),
            mimeType: res.mimeType || (isPlatform ? "video/mp4" : "application/octet-stream"),
            senderName: isPlatform ? "Téléchargement mobile" : "Téléchargement direct",
            sha256: "",
            savedPath: res.savedPath || "Downloads/NetDrop/" + res.fileName,
            contentUri: res.contentUri || "",
            timestamp: Date.now()
          });
          saveReceivedMeta(receivedItems);
          renderReceived();
        }
        showToast(isPlatform ? "Vidéo enregistrée dans Movies/NetDrop (Galerie) ✓" : "Vidéo/fichier enregistré dans la Galerie / NetDrop ✓");
      })
      .catch(function (err) {
        var item = mobileDownloads.get(dlId);
        if (item) {
          var msg = String((err && err.message) || err || "Erreur");
          item.status = /annul/i.test(msg) ? "cancelled" : "failed";
          item.meta = msg;
          renderMobileDownloads();
        }
      })
      .finally(function () {
        if (btnDlStart) btnDlStart.disabled = false;
      });
  }

  function startMobileDownload(extraHeaders) {
    if (!inputDlUrl) return;
    var hdrs = extraHeaders && typeof extraHeaders === "object" ? extraHeaders : {};
    var url = String(hdrs.urlOverride || inputDlUrl.value || "").trim();
    if (!/^https?:\/\//i.test(url)) {
      showToast("Saisissez une URL valide (http:// ou https://).");
      return;
    }

    var quality = hdrs.qualityOverride || (selectDlQuality ? selectDlQuality.value : "best");
    var dlMode = selectDlMode ? selectDlMode.value : "phone";
    var sendBack = chkDlSendBack ? chkDlSendBack.checked : true;
    if (licenseManager) {
      var activeDlCount = 0;
      mobileDownloads.forEach(function (it) { if (it && (it.status === "downloading" || it.status === "paused" || it.status === "preparing" || it.status === "queued")) activeDlCount += 1; });
      var dlKind = /\.(m3u8|mpd)(\?|$)/i.test(url) ? "hls" : (isDirectMediaUrl(url) ? "direct" : "video");
      if (typeof licenseManager.canStartDownload === "function") {
        var dlCheck = licenseManager.canStartDownload({ kind: dlKind, activeCount: activeDlCount, isQueue: false });
        if (!dlCheck.allowed) {
          openLicenseModal(dlCheck.reason);
          return;
        }
      }
      if (dlKind !== "direct") {
        var reqHeight = null;
        var hm = String(quality || "").match(/(\d{3,4})p/i);
        if (hm) reqHeight = Number(hm[1]);
        var vidCheck = licenseManager.canStartVideoDownload(reqHeight, activeDlCount, false);
        if (!vidCheck.allowed) {
          openLicenseModal(vidCheck.reason);
          return;
        }
        var lSt = licenseManager.getStatus();
        if (!lSt.is_pro && String(quality || "").toLowerCase() === "best") {
          quality = String(lSt.free_limits.video_max_height || 720) + "p";
        }
        licenseManager.recordVideoDownload();
        refreshLicenseUi();
      }
    }
    var dlId = "mdl-" + Date.now() + "-" + Math.floor(Math.random() * 1000);

    var nativePlugin =
      window.Capacitor &&
      window.Capacitor.isNativePlatform &&
      window.Capacitor.isNativePlatform() &&
      window.Capacitor.Plugins &&
      window.Capacitor.Plugins.NetDropStorage;

    var ensurePermPromise = (nativePlugin && typeof nativePlugin.ensureMediaPermissions === "function")
      ? nativePlugin.ensureMediaPermissions().catch(function () { return { granted: true }; })
      : Promise.resolve({ granted: true });

    // (a) Mode par défaut : téléchargement autonome DIRECTEMENT sur le téléphone (sans PC)
    if (dlMode !== "pc") {
      if (isDirectMediaUrl(url)) {
        mobileDownloads.set(dlId, {
          id: dlId,
          url: url,
          title: url.split("/").pop().split("?")[0] || "Fichier",
          status: "downloading",
          pct: 0,
          meta: "Démarrage…",
          isDirect: true,
          isPlatform: false,
          acceptsRanges: true
        });
        renderMobileDownloads();

        if (nativePlugin && typeof nativePlugin.downloadDirectUrl === "function") {
          if (btnDlStart) { btnDlStart.disabled = true; setTimeout(function () { btnDlStart.disabled = false; }, 500); }
          attachDirectDownloadPromise(
            dlId,
            ensurePermPromise.then(function () {
              return nativePlugin.downloadDirectUrl({
                url: url,
                downloadId: dlId,
                referer: hdrs.referer || "",
                userAgent: hdrs.userAgent || "",
                cookie: hdrs.cookie || ""
              });
            }),
            false
          );
          return;
        }

        // Repli navigateur web simple
        var fallbackItem = mobileDownloads.get(dlId);
        var fbCtrl = typeof AbortController !== "undefined" ? new AbortController() : null;
        if (fallbackItem) fallbackItem.abortController = fbCtrl;
        fetch(url, fbCtrl ? { signal: fbCtrl.signal } : {})
          .then(function (r) {
            if (!r.ok) throw new Error("HTTP " + r.status);
            return r.blob();
          })
          .then(function (blob) {
            if (fallbackItem && (fallbackItem.status === "cancelling" || fallbackItem.status === "cancelled")) return;
            var a = document.createElement("a");
            a.href = URL.createObjectURL(blob);
            a.download = fallbackItem.title;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            fallbackItem.abortController = null;
            fallbackItem.status = "completed";
            fallbackItem.pct = 100;
            fallbackItem.meta = "Téléchargé (" + formatBytes(blob.size) + ")";
            renderMobileDownloads();
          })
          .catch(function (err) {
            if (fallbackItem) fallbackItem.abortController = null;
            if ((err && err.name === "AbortError") || (fallbackItem && (fallbackItem.status === "cancelling" || fallbackItem.status === "cancelled"))) {
              fallbackItem.status = "cancelled";
              fallbackItem.meta = "Téléchargement annulé.";
            } else {
              fallbackItem.status = "failed";
              fallbackItem.meta = String((err && err.message) || err);
            }
            renderMobileDownloads();
          });
        return;
      }

      // Plateforme vidéo (YouTube, Facebook, TikTok, Instagram, X…) via moteur natif youtubedl-android
      mobileDownloads.set(dlId, {
        id: dlId,
        url: url,
        title: url,
        status: "downloading",
        pct: 1,
        meta: "Démarrage du moteur vidéo Android…",
        isDirect: true,
        isPlatform: true,
        acceptsRanges: true
      });
      renderMobileDownloads();

      if (nativePlugin && typeof nativePlugin.downloadPlatformUrl === "function") {
        if (btnDlStart) { btnDlStart.disabled = true; setTimeout(function () { btnDlStart.disabled = false; }, 500); }
        attachDirectDownloadPromise(
          dlId,
          ensurePermPromise.then(function () {
            return nativePlugin.downloadPlatformUrl({
              url: url,
              quality: quality,
              downloadId: dlId,
              referer: hdrs.referer || "",
              userAgent: hdrs.userAgent || "",
              cookie: hdrs.cookie || ""
            });
          }),
          true
        );
        return;
      }

      var noNativeItem = mobileDownloads.get(dlId);
      noNativeItem.status = "failed";
      noNativeItem.meta = "Moteur autonome disponible dans l'APK Android (NetDrop.apk).";
      renderMobileDownloads();
      return;
    }

    // (b) Mode facultatif : délégation P2P au PC NetDrop en ligne
    var targetPcId = selectDlPc ? selectDlPc.value : "";
    if (!targetPcId) {
      showToast("Aucun PC NetDrop en ligne. Passez en mode « Directement sur ce téléphone ».");
      return;
    }

    mobileDownloads.set(dlId, {
      id: dlId,
      url: url,
      title: url,
      status: "downloading",
      pct: 15,
      meta: "Envoi de la demande au PC NetDrop…",
      isDirect: false
    });
    renderMobileDownloads();
    if (btnDlStart) btnDlStart.disabled = true;

    client.sendRemoteDownloadRequest(targetPcId, {
      url: url,
      quality: quality,
      sendBack: sendBack
    })
      .then(function () {
        var item = mobileDownloads.get(dlId);
        if (item) {
          item.status = "remote";
          item.pct = 100;
          item.meta = sendBack
            ? "Téléchargement lancé sur PC — renvoi automatique vers ce téléphone à la fin."
            : "Téléchargement lancé sur votre PC (" + quality + ").";
          renderMobileDownloads();
        }
        showToast("Téléchargement lancé sur votre PC ✓");
      })
      .catch(function (err) {
        var item = mobileDownloads.get(dlId);
        if (item) {
          item.status = "failed";
          item.pct = 0;
          item.meta = String((err && err.message) || err || "Échec envoi au PC");
          renderMobileDownloads();
        }
        showToast("Impossible de joindre le PC.");
      })
      .finally(function () {
        if (btnDlStart) btnDlStart.disabled = false;
      });
  }

  if (inputDlUrl) {
    inputDlUrl.addEventListener("input", updateDlModeHint);
  }
  if (selectDlPc) {
    selectDlPc.addEventListener("change", updateDlModeHint);
  }
  if (selectDlMode) {
    selectDlMode.addEventListener("change", updateDlModeHint);
  }
  if (btnDlPaste) {
    btnDlPaste.addEventListener("click", function () {
      var nativePlugin =
        window.Capacitor &&
        window.Capacitor.isNativePlatform &&
        window.Capacitor.isNativePlatform() &&
        window.Capacitor.Plugins &&
        window.Capacitor.Plugins.NetDropStorage;
      var readP = (nativePlugin && typeof nativePlugin.readClipboard === "function")
        ? nativePlugin.readClipboard().then(function (r) { return (r && r.text) || ""; })
        : (navigator.clipboard && navigator.clipboard.readText
            ? navigator.clipboard.readText()
            : Promise.resolve(""));
      readP
        .then(function (txt) {
          if (txt && inputDlUrl) {
            inputDlUrl.value = String(txt).trim();
            updateDlModeHint();
          } else {
            showToast("Presse-papiers vide.");
          }
        })
        .catch(function () {
          showToast("Collez manuellement dans le champ URL.");
        });
    });
  }
  if (btnDlStart) {
    btnDlStart.addEventListener("click", function () {
      var dlMode = selectDlMode ? selectDlMode.value : "phone";
      if (dlMode === "pc") {
        startMobileDownload();
        return;
      }
      var raw = inputDlUrl ? inputDlUrl.value.trim() : "";
      openQualitySheet({ url: raw });
    });
  }

  // Onglet Navigateur intégré (plugin natif NetDropBrowser)
  var inputBrowserUrl = document.getElementById("input-browser-url");
  var btnBrowserOpen = document.getElementById("btn-browser-open");
  var btnBrowserClearHistory = document.getElementById("btn-browser-clear-history");
  var browserHistoryList = document.getElementById("browser-history-list");
  var chkMobileAdblock = document.getElementById("chk-mobile-adblock");
  var browserBookmarksList = document.getElementById("browser-bookmarks-list");

  function getBrowserPlugin() {
    return (
      window.Capacitor &&
      window.Capacitor.isNativePlatform &&
      window.Capacitor.isNativePlatform() &&
      window.Capacitor.Plugins &&
      window.Capacitor.Plugins.NetDropBrowser
    ) || null;
  }

  function normalizeBrowserUrl(raw) {
    var s = String(raw || "").trim();
    if (!s) return "https://www.google.com";
    if (/^https?:\/\//i.test(s)) return s;
    if (s.indexOf(" ") === -1 && s.indexOf(".") !== -1) return "https://" + s;
    return "https://www.google.com/search?q=" + encodeURIComponent(s);
  }

  function renderBrowserHistory() {
    if (!browserHistoryList) return;
    var bp = getBrowserPlugin();
    if (!bp || typeof bp.getHistory !== "function") {
      return;
    }
    bp.getHistory()
      .then(function (res) {
        var items = (res && Array.isArray(res.items)) ? res.items : [];
        if (!items.length) {
          browserHistoryList.innerHTML = '<div class="empty-state">Aucune page visitée pour le moment.</div>';
          return;
        }
        browserHistoryList.innerHTML = "";
        items.slice(0, 15).forEach(function (it) {
          var row = document.createElement("div");
          row.className = "browser-history-item";
          var txt = document.createElement("div");
          txt.className = "browser-history-text";
          var t = document.createElement("div");
          t.className = "browser-history-title";
          t.textContent = it.title || it.url;
          var u = document.createElement("div");
          u.className = "browser-history-url";
          u.textContent = it.url;
          txt.appendChild(t);
          txt.appendChild(u);
          row.appendChild(txt);
          row.addEventListener("click", function () { openInAppBrowser(it.url); });
          browserHistoryList.appendChild(row);
        });
      })
      .catch(function () {});
  }

  function openInAppBrowser(rawUrl, resumeOnly) {
    var shouldResume = Boolean(resumeOnly) || !String(rawUrl || "").trim();
    var target = shouldResume ? "" : normalizeBrowserUrl(rawUrl);
    if (!shouldResume && inputBrowserUrl) inputBrowserUrl.value = target;
    var bp = getBrowserPlugin();
    if (bp && typeof bp.open === "function") {
      var opts = shouldResume ? { resume: true } : { url: target, resume: false };
      bp.open(opts)
        .then(function () { setTimeout(renderBrowserHistory, 800); })
        .catch(function (err) { showToast("Navigateur indisponible : " + String((err && err.message) || err)); });
    } else {
      window.open(target || "https://www.google.com", "_blank");
    }
  }

  function renderBrowserBookmarks() {
    if (!browserBookmarksList) return;
    var bp = getBrowserPlugin();
    if (!bp || typeof bp.getBookmarks !== "function") return;
    bp.getBookmarks()
      .then(function (res) {
        var items = (res && Array.isArray(res.items)) ? res.items : [];
        if (!items.length) {
          browserBookmarksList.innerHTML = '<div class="empty-state" style="padding:6px 0;">Aucun favori enregistré.</div>';
          return;
        }
        browserBookmarksList.innerHTML = "";
        items.forEach(function (it) {
          var chip = document.createElement("button");
          chip.type = "button";
          chip.className = "shortcut-chip";
          chip.textContent = it.title || it.url;
          chip.addEventListener("click", function () { openInAppBrowser(it.url); });
          browserBookmarksList.appendChild(chip);
        });
      })
      .catch(function () {});
  }

  function syncMobileAdblockState() {
    var bp = getBrowserPlugin();
    if (!bp || !chkMobileAdblock || typeof bp.getAdBlockState !== "function") return;
    bp.getAdBlockState()
      .then(function (res) {
        if (res && typeof res.enabled === "boolean") chkMobileAdblock.checked = res.enabled;
      })
      .catch(function () {});
  }

  if (chkMobileAdblock) {
    chkMobileAdblock.addEventListener("change", function () {
      var bp = getBrowserPlugin();
      if (bp && typeof bp.setAdBlockEnabled === "function") {
        bp.setAdBlockEnabled({ enabled: chkMobileAdblock.checked }).catch(function () {});
      }
      showToast(chkMobileAdblock.checked ? "AdBlock activé" : "AdBlock désactivé");
    });
  }

  function setupBrowserListeners() {
    var bp = getBrowserPlugin();
    if (!bp || typeof bp.addListener !== "function") return;
    bp.addListener("browserOpenDownloads", function () {
      switchToTab("tab-download");
      renderMobileDownloads();
    });
    bp.addListener("browserFileDownloadEvent", function (ev) {
      if (!ev || !ev.id) return;
      var prev = mobileDownloads.get(ev.id) || {};
      var status = String(ev.status || "downloading");
      if ((prev.status === "cancelling" || prev.status === "cancelled") && status !== "cancelled") {
        return;
      }
      var total = Number(ev.total || 0);
      var downloaded = Number(ev.downloaded || 0);
      var pct = Math.max(0, Math.min(100, Number(ev.pct || 0)));
      var meta = "";
      if (status === "completed") {
        pct = 100;
        meta = "Enregistré dans " + (ev.savedPath || "Downloads/NetDrop") + (downloaded > 0 ? " (" + formatBytes(downloaded) + ")" : "");
      } else if (status === "cancelled") {
        meta = "Téléchargement annulé.";
      } else if (status === "paused") {
        meta = "En pause • " + pct + " % • 0 Ko/s";
      } else if (status === "failed") {
        meta = ev.error || "Erreur de téléchargement.";
      } else if (ev.rangeFallback) {
        pct = 0;
        meta = ev.notice || "Reprise non supportée par ce serveur — redémarrage à 0 %";
        showToast(meta);
      } else {
        var parts = [];
        if (total > 0) {
          parts.push(pct + " %");
          parts.push(formatBytes(downloaded).replace(".", ",") + " / " + formatBytes(total).replace(".", ","));
        } else if (downloaded > 0) {
          parts.push(formatBytes(downloaded).replace(".", ","));
        } else {
          parts.push("Démarrage…");
        }
        if (Number(ev.speedMbps || 0) > 0) {
          parts.push(formatNumFr(ev.speedMbps, 1) + " Mo/s");
        }
        meta = parts.join(" • ");
      }
      var nextItem = {
        id: ev.id,
        url: String(ev.url || prev.url || ""),
        title: String(ev.fileName || prev.title || "Fichier"),
        status: status,
        pct: pct,
        meta: meta,
        isBrowserDownload: true,
        isDirect: false,
        acceptsRanges: typeof ev.acceptsRanges === "boolean" ? ev.acceptsRanges : (prev.acceptsRanges !== false),
        contentUri: String(ev.contentUri || prev.contentUri || ""),
        savedPath: String(ev.savedPath || prev.savedPath || ""),
        mimeType: String(ev.mimeType || prev.mimeType || "application/octet-stream"),
        sourceDomain: String(ev.sourceDomain || prev.sourceDomain || ""),
        isAndroidApp: Boolean(ev.isAndroidApp || prev.isAndroidApp || /\.(apk|xapk)$/i.test(String(ev.fileName || prev.title || ""))),
        recordedInReceived: Boolean(prev.recordedInReceived)
      };
      if (status === "completed" && !nextItem.recordedInReceived) {
        nextItem.recordedInReceived = true;
        receivedItems.unshift({
          id: ev.id,
          name: nextItem.title,
          size: downloaded || total || 0,
          mimeType: nextItem.mimeType,
          senderName: "Navigateur NetDrop",
          sha256: "",
          savedPath: nextItem.savedPath || ("Downloads/NetDrop/" + nextItem.title),
          contentUri: nextItem.contentUri,
          timestamp: Date.now()
        });
        saveReceivedMeta(receivedItems);
        renderReceived();
        showToast("Téléchargé : " + nextItem.title);
      }
      mobileDownloads.set(ev.id, nextItem);
      renderMobileDownloads();
    });
    if (typeof bp.getBrowserDownloads === "function") {
      bp.getBrowserDownloads()
        .then(function (res) {
          var list = (res && Array.isArray(res.items)) ? res.items : [];
          list.forEach(function (ev) {
            if (!ev || !ev.id || mobileDownloads.has(ev.id)) return;
            var status = String(ev.status || "downloading");
            var downloaded = Number(ev.downloaded || 0);
            mobileDownloads.set(ev.id, {
              id: ev.id,
              url: String(ev.url || ""),
              title: String(ev.fileName || "Fichier"),
              status: status,
              pct: status === "completed" ? 100 : Number(ev.pct || 0),
              meta: status === "completed"
                ? ("Enregistré dans " + (ev.savedPath || "Downloads/NetDrop") + (downloaded > 0 ? " (" + formatBytes(downloaded) + ")" : ""))
                : (status === "paused"
                    ? ("En pause • " + Number(ev.pct || 0) + " % • 0 Ko/s")
                    : (ev.error || (Number(ev.pct || 0) + " %"))),
              isBrowserDownload: true,
              isDirect: false,
              acceptsRanges: ev.acceptsRanges !== false,
              contentUri: String(ev.contentUri || ""),
              savedPath: String(ev.savedPath || ""),
              mimeType: String(ev.mimeType || "application/octet-stream"),
              sourceDomain: String(ev.sourceDomain || ""),
              isAndroidApp: Boolean(ev.isAndroidApp || /\.(apk|xapk)$/i.test(String(ev.fileName || ""))),
              recordedInReceived: status === "completed"
            });
          });
          if (list.length > 0) renderMobileDownloads();
        })
        .catch(function () {});
    }
    bp.addListener("browserDownloadRequested", function (ev) {
      if (!ev || !ev.url) return;
      switchToTab("tab-download");
      if (selectDlMode) selectDlMode.value = "phone";
      var bestUrl = String(ev.masterUrl || ev.url || "").trim();
      if (inputDlUrl) {
        inputDlUrl.value = bestUrl;
        updateDlModeHint();
      }
      openQualitySheet({
        url: String(ev.url || bestUrl).trim(),
        masterUrl: String(ev.masterUrl || "").trim(),
        title: String(ev.title || "").trim(),
        referer: ev.referer || ev.pageUrl || "",
        userAgent: ev.userAgent || "",
        cookie: ev.cookie || ""
      });
    });
  }

  var btnBrowserResume = document.getElementById("btn-browser-resume");
  if (btnBrowserResume) {
    btnBrowserResume.addEventListener("click", function () {
      openInAppBrowser("", true);
    });
  }
  if (btnBrowserOpen) {
    btnBrowserOpen.addEventListener("click", function () {
      var raw = inputBrowserUrl ? inputBrowserUrl.value.trim() : "";
      openInAppBrowser(raw, !raw);
    });
  }
  if (inputBrowserUrl) {
    inputBrowserUrl.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        openInAppBrowser(inputBrowserUrl.value);
      }
    });
  }
  if (btnBrowserClearHistory) {
    btnBrowserClearHistory.addEventListener("click", function () {
      var bp = getBrowserPlugin();
      if (bp && typeof bp.clearHistory === "function") {
        bp.clearHistory().then(renderBrowserHistory).catch(function () {});
      }
    });
  }
  document.querySelectorAll(".shortcut-chip[data-url]").forEach(function (chip) {
    chip.addEventListener("click", function () {
      openInAppBrowser(chip.getAttribute("data-url") || "https://www.google.com");
    });
  });

  // Licences & Abonnements NetDrop Pro + Navigation GPS « Carte »
  var licenseManager = null;
  var mapController = null;
  var selectedLicensePlan = "plus_monthly";
  var selectedAudience = "personal";
  var selectedBillingCycle = "monthly";
  var btnHeaderLicense = document.getElementById("btn-header-license");
  var navMapLock = document.getElementById("nav-map-lock");
  var btnMapUpgrade = document.getElementById("btn-map-upgrade");
  var inputMapLicenseKey = document.getElementById("input-map-license-key");
  var btnMapActivateKey = document.getElementById("btn-map-activate-key");
  var mapLicenseFeedback = document.getElementById("map-license-feedback");
  var btnOpenLicense = document.getElementById("btn-open-license");
  var settingsLicenseStatus = document.getElementById("settings-license-status");
  var licenseModal = document.getElementById("license-modal");
  var btnCloseLicense = document.getElementById("btn-close-license");
  var licenseReasonBanner = document.getElementById("license-reason-banner");
  var licenseTierBadge = document.getElementById("license-tier-badge");
  var licenseOfflineBadge = document.getElementById("license-offline-badge");
  var licenseStatusDetail = document.getElementById("license-status-detail");
  var licenseGauges = document.getElementById("license-gauges");
  var licenseGaugeP2pLbl = document.getElementById("license-gauge-p2p-lbl");
  var licenseGaugeP2pBar = document.getElementById("license-gauge-p2p-bar");
  var licenseGaugeVidLbl = document.getElementById("license-gauge-vid-lbl");
  var licenseGaugeVidBar = document.getElementById("license-gauge-vid-bar");
  var btnLicenseRefresh = document.getElementById("btn-license-refresh");
  var btnLicenseDeactivate = document.getElementById("btn-license-deactivate");
  var inputLicenseKey = document.getElementById("input-license-key");
  var btnLicenseActivate = document.getElementById("btn-license-activate");
  var licenseFeedback = document.getElementById("license-feedback");
  var licenseOffersGrid = document.getElementById("license-offers-grid");
  var btnAudiencePersonal = document.getElementById("btn-audience-personal");
  var btnAudienceBusiness = document.getElementById("btn-audience-business");
  var btnBillingMonthly = document.getElementById("btn-billing-monthly");
  var btnBillingAnnual = document.getElementById("btn-billing-annual");
  var btnLicenseWhatsapp = document.getElementById("btn-license-whatsapp");
  var btnLicenseSingpay = document.getElementById("btn-license-singpay");
  var btnLicenseLemon = document.getElementById("btn-license-lemon");
  var chkShareTrafficSpeed = document.getElementById("chk-share-traffic-speed");
  var chkAutoOverview2d = document.getElementById("chk-auto-overview-2d");
  if (chkAutoOverview2d) {
    try {
      var savedAutoOv = localStorage.getItem("netdrop_auto_overview_2d");
      if (savedAutoOv === "0") chkAutoOverview2d.checked = false;
      else chkAutoOverview2d.checked = true;
    } catch (_e) {
      chkAutoOverview2d.checked = true;
    }
    chkAutoOverview2d.addEventListener("change", function () {
      try {
        localStorage.setItem("netdrop_auto_overview_2d", chkAutoOverview2d.checked ? "1" : "0");
      } catch (_e) {}
      showToast(chkAutoOverview2d.checked ? "Aperçu 2D automatique activé" : "Aperçu 2D automatique désactivé");
    });
  }
  if (chkShareTrafficSpeed) {
    try {
      var savedShareSpeed = localStorage.getItem("netdrop_share_traffic_speed");
      if (savedShareSpeed === "0") chkShareTrafficSpeed.checked = false;
      else chkShareTrafficSpeed.checked = true;
    } catch (_e) {
      chkShareTrafficSpeed.checked = true;
    }
    chkShareTrafficSpeed.addEventListener("change", function () {
      try {
        localStorage.setItem("netdrop_share_traffic_speed", chkShareTrafficSpeed.checked ? "1" : "0");
      } catch (_e) {}
      showToast(chkShareTrafficSpeed.checked ? "Partage de vitesse anonyme activé" : "Partage de vitesse anonyme désactivé");
    });
  }

  function refreshLicenseUi() {
    if (!licenseManager) return;
    var st = licenseManager.getStatus();
    if (btnHeaderLicense) {
      btnHeaderLicense.textContent = st.badge_text || "Pro";
      btnHeaderLicense.className = "license-pill " + (
        st.tier === "pro" ? (st.offline_grace ? "is-offline" : "is-pro") : (st.tier === "free" ? "is-free" : "")
      );
    }
    if (navMapLock) {
      navMapLock.classList.add("hidden");
    }
    var trialBannerEl = document.getElementById("trial-reminder-banner");
    var trialBannerTxt = document.getElementById("trial-reminder-text");
    if (trialBannerEl && trialBannerTxt) {
      var daysLeft = Number(st.trial_days_left || 0);
      var showReminder = false;
      var reminderMsg = "";
      if (!trialBannerDismissed) {
        if (st.trial_suspended && st.tier !== "pro") {
          showReminder = true;
          reminderMsg = "Horloge modifiée : reconnectez-vous pour resynchroniser votre essai.";
        } else if (st.tier === "trial" && daysLeft >= 1 && daysLeft <= 2) {
          showReminder = true;
          reminderMsg = daysLeft === 1
            ? "Dernier jour d'essai gratuit — activez votre licence pour garder toutes les fonctions."
            : "Plus que " + daysLeft + " jours d'essai gratuit — activez votre licence.";
        }
      }
      trialBannerTxt.textContent = reminderMsg;
      trialBannerEl.classList.toggle("hidden", !showReminder);
    }
    if (mapController) {
      mapController.applyLicenseState();
    }
    if (settingsLicenseStatus) {
      if (st.tier === "pro") {
        var expShort = st.is_lifetime ? "À vie" : String(st.expires_at || "").slice(0, 10);
        settingsLicenseStatus.textContent = "Pro " + st.plan_label + (st.offline_grace ? " (hors ligne)" : "") + " • " + expShort + " • " + st.devices_used + "/" + st.max_devices + " app.";
      } else if (st.tier === "trial") {
        settingsLicenseStatus.textContent = "Essai Pro : " + st.trial_days_left + " j restant" + (st.trial_days_left > 1 ? "s" : "");
      } else {
        settingsLicenseStatus.textContent = "Gratuit • P2P " + st.daily_p2p_used + "/" + st.free_limits.p2p_transfers_per_day + " • Vidéo " + st.daily_video_used + "/" + st.free_limits.video_downloads_per_day;
      }
    }
    if (!licenseModal || licenseModal.classList.contains("hidden")) return;

    if (licenseTierBadge) {
      licenseTierBadge.className = "license-badge " + (st.tier === "pro" ? "is-pro" : (st.tier === "free" ? "is-free" : ""));
      if (st.tier === "pro") licenseTierBadge.textContent = "NetDrop Pro — " + st.plan_label;
      else if (st.tier === "trial") licenseTierBadge.textContent = "Essai Pro : " + st.trial_days_left + " j restant" + (st.trial_days_left > 1 ? "s" : "");
      else licenseTierBadge.textContent = "Version gratuite";
    }
    if (licenseOfflineBadge) {
      licenseOfflineBadge.classList.toggle("hidden", !(st.tier === "pro" && st.offline_grace));
      if (st.offline_grace) licenseOfflineBadge.textContent = "Mode hors ligne (" + Math.floor(st.offline_grace_hours_left || 0) + " h)";
    }
    if (btnLicenseDeactivate) {
      btnLicenseDeactivate.classList.toggle("hidden", st.tier !== "pro");
    }
    if (licenseStatusDetail) {
      if (st.tier === "pro") {
        var expTxt = st.is_lifetime ? "À vie (illimité)" : String(st.expires_at || "").slice(0, 10);
        licenseStatusDetail.textContent = "Expiration : " + expTxt + " • Appareils : " + st.devices_used + "/" + st.max_devices + " • Clé : " + (st.masked_key || "—");
      } else if (st.tier === "trial") {
        var trialDevTxt = Number(st.max_devices || 1) === 1 ? "1 appareil" : "jusqu'à " + st.max_devices + " appareils";
        licenseStatusDetail.textContent = "Toutes les fonctions Pro sont débloquées pendant 7 jours (" + trialDevTxt + ").";
      } else {
        licenseStatusDetail.textContent = "1 appareil • Limites : max " + st.free_limits.p2p_max_file_mb + " Mo/fichier P2P, " + st.free_limits.video_max_height + "p et " + st.free_limits.video_max_concurrent + " téléchargement simultané.";
      }
    }
    if (licenseGauges) {
      licenseGauges.classList.toggle("hidden", st.tier !== "free");
      if (st.tier === "free") {
        var pMax = Math.max(1, st.free_limits.p2p_transfers_per_day);
        var vMax = Math.max(1, st.free_limits.video_downloads_per_day);
        if (licenseGaugeP2pLbl) licenseGaugeP2pLbl.textContent = "Transferts P2P : " + st.daily_p2p_used + "/" + pMax + " aujourd'hui";
        if (licenseGaugeP2pBar) licenseGaugeP2pBar.style.width = Math.min(100, Math.round((st.daily_p2p_used / pMax) * 100)) + "%";
        if (licenseGaugeVidLbl) licenseGaugeVidLbl.textContent = "Téléchargements vidéo : " + st.daily_video_used + "/" + vMax + " aujourd'hui";
        if (licenseGaugeVidBar) licenseGaugeVidBar.style.width = Math.min(100, Math.round((st.daily_video_used / vMax) * 100)) + "%";
      }
    }
    renderLicenseOffers(st);
  }

  function getRawOfferByPlan(rawOffers, planId) {
    var list = Array.isArray(rawOffers) && rawOffers.length ? rawOffers : window.NetDropLicense.DEFAULT_OFFERS;
    var found = list.find(function (o) { return o && o.plan === planId; });
    if (found) return Object.assign({}, found);
    var fb = window.NetDropLicense.DEFAULT_OFFERS.find(function (o) { return o.plan === planId; });
    return fb ? Object.assign({}, fb) : {};
  }

  function buildSaasColumnsSpec(st, audience, cycle) {
    var isAnnual = cycle === "annual";
    var rawOffers = st.offers;
    var fmtFcfa = window.NetDropLicense.formatPriceFcfa;
    var fmtEur = window.NetDropLicense.formatEurApprox;

    if (audience === "personal") {
      var stRaw = getRawOfferByPlan(rawOffers, "starter_monthly");
      var plRaw = getRawOfferByPlan(rawOffers, "plus_monthly");
      var stPrice = isAnnual ? Number(stRaw.annual_price || 10000) : Number(stRaw.price || 1000);
      var plPrice = isAnnual ? Number(plRaw.annual_price || 25000) : Number(plRaw.price || 2000);
      var plReg = Number(plRaw.regular_price || 2500);
      var period = isAnnual ? "/ an" : "/ mois";
      var dur = isAnnual ? 365 : 30;
      var freeCta = st.tier === "free" ? "Plan actuel" : "Inclus gratuitement";

      return [
        {
          plan: "free",
          orderable: false,
          theme: "theme-free",
          title: "Gratuit",
          badge: "",
          badgeClass: "",
          tagline: "Pour découvrir NetDrop au quotidien.",
          priceDisplay: "0 FCFA",
          periodDisplay: "/ mois",
          strikePrice: "",
          eurDisplay: "Sans carte ni engagement",
          ctaText: freeCta,
          quotaTitle: "1 appareil • 5 transferts P2P/j (500 Mo) • 3 vidéos/j (720p)",
          quotaNote: "Aucune carte requise",
          features: [
            [true, "Navigateur anti-pub illimité"],
            [true, "Carte 3D simple & alertes communautaires"],
            [false, "Transferts & vidéos HD/4K illimités"],
            [false, "GPS 3D trafic en direct & routes bis"]
          ]
        },
        {
          plan: isAnnual ? "starter_annual" : "starter_monthly",
          orderable: true,
          offer: Object.assign({}, stRaw, {
            plan: isAnnual ? "starter_annual" : "starter_monthly",
            label: isAnnual ? "Essentiel Annuel" : "Essentiel",
            price: stPrice,
            currency: "FCFA",
            duration_days: dur,
            max_devices: Number(stRaw.max_devices || 1)
          }),
          theme: "theme-starter",
          title: "Essentiel",
          badge: isAnnual ? "-17 %" : "",
          badgeClass: "is-discount",
          tagline: "Transferts et téléchargements sans limites.",
          priceDisplay: fmtFcfa(stPrice, "FCFA"),
          periodDisplay: period,
          strikePrice: "",
          eurDisplay: fmtEur(stPrice) + " " + period,
          ctaText: isAnnual ? "Choisir Essentiel Annuel" : "Choisir Essentiel",
          quotaTitle: "1 appareil (PC ou téléphone)",
          quotaNote: "+750 FCFA/mois par appareil supp.",
          features: [
            [true, "Transferts P2P illimités (sans limite de taille)"],
            [true, "Téléchargements vidéo Full HD & 4K illimités"],
            [true, "Navigateur anti-pub + Carte 3D & alertes"],
            [true, "2 calculs trafic en direct / jour offerts"],
            [false, "Trafic GPS en direct continu & routes bis"]
          ]
        },
        {
          plan: isAnnual ? "plus_annual" : "plus_monthly",
          orderable: true,
          offer: Object.assign({}, plRaw, {
            plan: isAnnual ? "plus_annual" : "plus_monthly",
            label: isAnnual ? "Plus Annuel" : "Plus",
            price: plPrice,
            currency: "FCFA",
            duration_days: dur,
            max_devices: Number(plRaw.max_devices || 2)
          }),
          theme: "theme-plus",
          title: "Plus",
          badge: isAnnual ? "★ Populaire • -17 %" : "★ Populaire",
          badgeClass: "is-popular",
          tagline: "L'expérience complète PC + téléphone + GPS live.",
          priceDisplay: fmtFcfa(plPrice, "FCFA"),
          periodDisplay: period,
          strikePrice: isAnnual ? "" : fmtFcfa(plReg, "").trim(),
          eurDisplay: isAnnual ? (fmtEur(plPrice) + " " + period) : ("• " + fmtEur(plPrice) + " • Lancement"),
          ctaText: isAnnual ? "Choisir Plus Annuel — WhatsApp" : "Choisir Plus — WhatsApp",
          quotaTitle: "2 appareils (ex. 1 PC + 1 téléphone)",
          quotaNote: "Trafic en direct actif sur 1 téléphone à la fois",
          features: [
            [true, "Tout Essentiel inclus"],
            [true, "GPS 3D trafic en direct (30 trajets/jour)"],
            [true, "Routes vert / orange / rouge & routes bis auto"],
            [true, "Alertes embouteillages & temps d'arrivée réel"]
          ]
        }
      ];
    }

    var busRaw = getRawOfferByPlan(rawOffers, "business_monthly");
    var entRaw = getRawOfferByPlan(rawOffers, "enterprise_annual");
    var flRaw = getRawOfferByPlan(rawOffers, "fleet_monthly");
    var busPrice = isAnnual ? Number(entRaw.price || 90000) : Number(busRaw.price || 10000);
    var busPeriod = isAnnual ? "/ an" : "/ mois";
    var busDur = isAnnual ? 365 : 30;
    var flPrice = Number(flRaw.price || 1500);

    return [
      {
        plan: isAnnual ? "enterprise_annual" : "business_monthly",
        orderable: true,
        offer: Object.assign({}, busRaw, {
          plan: isAnnual ? "enterprise_annual" : "business_monthly",
          label: isAnnual ? "Bureau / Cyber Annuel" : "Bureau / Cyber",
          price: busPrice,
          currency: "FCFA",
          duration_days: busDur,
          max_devices: Number((isAnnual ? entRaw : busRaw).max_devices || 15)
        }),
        theme: "theme-business",
        title: "Bureau / Cyber",
        badge: isAnnual ? "Meilleure valeur" : "Multi-postes",
        badgeClass: isAnnual ? "is-discount" : "",
        tagline: "Idéal équipes, studios et cybercafés.",
        priceDisplay: fmtFcfa(busPrice, "FCFA"),
        periodDisplay: busPeriod,
        strikePrice: "",
        eurDisplay: fmtEur(busPrice) + " " + busPeriod,
        ctaText: isAnnual ? "Commander Bureau / Cyber Annuel" : "Commander Bureau / Cyber",
        quotaTitle: "Jusqu'à 15 postes inclus",
        quotaNote: "+500 FCFA/mois ou +5 000 FCFA/an par poste supp.",
        features: [
          [true, "Transferts P2P & vidéos HD/4K illimités"],
          [true, "Navigateur anti-pub sur tous les postes"],
          [true, "Carte 3D simple & alertes communautaires"],
          [false, "Trafic GPS en direct (voir offre Flotte)"]
        ]
      },
      {
        plan: "fleet_monthly",
        orderable: true,
        offer: Object.assign({}, flRaw, {
          plan: "fleet_monthly",
          label: "Flotte / Taxis / Livraison",
          price: flPrice,
          currency: "FCFA",
          duration_days: 30,
          max_devices: 1
        }),
        theme: "theme-fleet",
        title: "Flotte / Taxis / Livraison",
        badge: "Mobilité Pro",
        badgeClass: "is-discount",
        tagline: "Guidage trafic temps réel pour vos véhicules.",
        priceDisplay: "dès " + fmtFcfa(flPrice, "FCFA"),
        periodDisplay: "/ véhicule / mois",
        strikePrice: "",
        eurDisplay: fmtEur(flPrice) + " / véhicule / mois",
        ctaText: "Demander un devis WhatsApp",
        quotaTitle: "1 appareil par véhicule (dès 5 véhicules)",
        quotaNote: "Tarif dégressif selon la taille de la flotte",
        features: [
          [true, "GPS 3D trafic en direct (50 trajets/jour)"],
          [true, "Routes bis automatiques & alertes en temps réel"],
          [true, "Suivi & activation dédiée sur WhatsApp"]
        ]
      }
    ];
  }

  function setAudience(audience) {
    var target = audience === "business" ? "business" : "personal";
    if (target === selectedAudience) return;
    selectedAudience = target;
    if (btnAudiencePersonal) btnAudiencePersonal.classList.toggle("active", target === "personal");
    if (btnAudienceBusiness) btnAudienceBusiness.classList.toggle("active", target === "business");
    if (licenseManager) renderLicenseOffers(licenseManager.getStatus());
  }

  function setBillingCycle(cycle) {
    var target = cycle === "annual" ? "annual" : "monthly";
    if (target === selectedBillingCycle) return;
    selectedBillingCycle = target;
    if (btnBillingMonthly) btnBillingMonthly.classList.toggle("active", target === "monthly");
    if (btnBillingAnnual) btnBillingAnnual.classList.toggle("active", target === "annual");
    if (licenseManager) renderLicenseOffers(licenseManager.getStatus());
  }

  function openExternalUrlSafe(url) {
    var target = String(url || "").trim();
    if (!target) return;
    try {
      var cap = window.Capacitor;
      var plugin = cap && cap.Plugins && cap.Plugins.NetDropStorage;
      if (plugin && typeof plugin.openExternalUrl === "function") {
        Promise.resolve(plugin.openExternalUrl({ url: target })).catch(function () {
          window.open(target, "_blank", "noopener,noreferrer");
        });
        return;
      }
    } catch (_e) {}
    window.open(target, "_blank", "noopener,noreferrer");
  }
  window.NetDropOpenExternalUrl = openExternalUrlSafe;

  function triggerOfferWhatsapp(offer) {
    if (!licenseManager || !window.NetDropLicense || !offer) return;
    var url = licenseManager.buildWhatsappPurchaseUrl(offer);
    if (!url) {
      showToast("Contact de commande non chargé. Cliquez sur Actualiser.");
      return;
    }
    openExternalUrlSafe(url);
  }

  function renderLicenseOffers(st) {
    if (!licenseOffersGrid || !window.NetDropLicense) return;
    var specs = buildSaasColumnsSpec(st, selectedAudience, selectedBillingCycle);
    if (btnAudiencePersonal) btnAudiencePersonal.classList.toggle("active", selectedAudience === "personal");
    if (btnAudienceBusiness) btnAudienceBusiness.classList.toggle("active", selectedAudience === "business");
    if (btnBillingMonthly) btnBillingMonthly.classList.toggle("active", selectedBillingCycle === "monthly");
    if (btnBillingAnnual) btnBillingAnnual.classList.toggle("active", selectedBillingCycle === "annual");

    licenseOffersGrid.className = "saas-plans-grid " + (specs.length === 2 ? "cols-2" : "cols-3");
    licenseOffersGrid.innerHTML = "";

    specs.forEach(function (spec) {
      var col = document.createElement("div");
      col.className = "saas-plan-col";
      col.setAttribute("data-plan", spec.plan);

      var featuresHtml = spec.features.map(function (pair) {
        var yes = !!pair[0];
        return '<li class="saas-cmp-item ' + (yes ? "is-yes" : "is-no") + '">' +
          '<span class="saas-cmp-icon">' + (yes ? "✓" : "✕") + "</span>" +
          "<span>" + escapeHtml(pair[1]) + "</span>" +
        "</li>";
      }).join("");

      var badgeHtml = spec.badge
        ? '<span class="saas-plan-badge ' + escapeHtml(spec.badgeClass || "") + '">' + escapeHtml(spec.badge) + "</span>"
        : "";
      var strikeHtml = spec.strikePrice
        ? '<span class="saas-plan-strike">' + escapeHtml(spec.strikePrice) + "</span>"
        : "";
      var waPreview = spec.orderable && licenseManager ? licenseManager.buildWhatsappPurchaseUrl(spec.offer) : "";

      col.innerHTML =
        '<div class="saas-plan-head ' + escapeHtml(spec.theme) + '">' +
          '<div class="saas-plan-top">' +
            '<span class="saas-plan-title">' + escapeHtml(spec.title) + "</span>" +
            badgeHtml +
          "</div>" +
          '<div class="saas-plan-tagline">' + escapeHtml(spec.tagline) + "</div>" +
          '<div class="saas-plan-price-row">' +
            '<span class="saas-plan-price">' + escapeHtml(spec.priceDisplay) + "</span>" +
            '<span class="saas-plan-period">' + escapeHtml(spec.periodDisplay) + "</span>" +
          "</div>" +
          '<div class="saas-plan-subprice">' + strikeHtml + "<span>" + escapeHtml(spec.eurDisplay) + "</span></div>" +
          '<button type="button" class="saas-plan-cta' + (spec.orderable ? "" : " is-neutral") + '"' +
            (spec.orderable ? "" : " disabled") +
            (waPreview ? ' data-wa-url="' + escapeHtml(waPreview) + '"' : "") +
          ">" + escapeHtml(spec.ctaText) + "</button>" +
        "</div>" +
        '<div class="saas-plan-body">' +
          '<div class="saas-plan-quota">' + escapeHtml(spec.quotaTitle) + "</div>" +
          (spec.quotaNote ? '<div class="saas-plan-quota-note">' + escapeHtml(spec.quotaNote) + "</div>" : "") +
          '<div class="saas-plan-divider"></div>' +
          '<ul class="saas-cmp-list">' + featuresHtml + "</ul>" +
        "</div>";

      if (spec.orderable && spec.offer) {
        var cta = col.querySelector(".saas-plan-cta");
        if (cta) {
          cta.addEventListener("click", function () {
            selectedLicensePlan = spec.plan;
            triggerOfferWhatsapp(spec.offer);
          });
        }
      }
      licenseOffersGrid.appendChild(col);
    });
  }

  function openLicenseModal(reason) {
    if (!licenseModal) return;
    if (licenseReasonBanner) {
      if (reason) {
        licenseReasonBanner.textContent = reason;
        licenseReasonBanner.classList.remove("hidden");
      } else {
        licenseReasonBanner.classList.add("hidden");
      }
    }
    if (settingsModal) settingsModal.classList.add("hidden");
    licenseModal.classList.remove("hidden");
    refreshLicenseUi();
  }

  function closeLicenseModal() {
    if (licenseModal) licenseModal.classList.add("hidden");
  }

  function openWhatsappOrder() {
    if (!licenseManager || !window.NetDropLicense) return;
    var st = licenseManager.getStatus();
    var specs = buildSaasColumnsSpec(st, selectedAudience, selectedBillingCycle);
    var match = specs.find(function (s) { return s.orderable && s.plan === selectedLicensePlan; }) ||
      specs.find(function (s) { return s.orderable; });
    if (!match || !match.offer) return;
    triggerOfferWhatsapp(match.offer);
  }

  if (btnHeaderLicense) btnHeaderLicense.addEventListener("click", function () { openLicenseModal(""); });
  if (btnAudiencePersonal) btnAudiencePersonal.addEventListener("click", function () { setAudience("personal"); });
  if (btnAudienceBusiness) btnAudienceBusiness.addEventListener("click", function () { setAudience("business"); });
  if (btnBillingMonthly) btnBillingMonthly.addEventListener("click", function () { setBillingCycle("monthly"); });

  // Service client / Support (WhatsApp pré-rempli, e-mail secours, infos techniques & FAQ)
  var SUPPORT_WHATSAPP_FALLBACK = "24177764630";
  var SUPPORT_EMAIL = "netdropofficiel@gmail.com";
  var SUPPORT_REASONS = [
    { title: "Activation & licence", sub: "Clé ND-PRO, renouvellement, paiement" },
    { title: "Changement d'appareil", sub: "Téléphone ou PC remplacé / perdu" },
    { title: "Signaler un problème", sub: "Bug, téléchargement, carte, navigateur" },
    { title: "Offres Bureau / Cyber & Flotte", sub: "Devis multi-postes ou véhicules" },
    { title: "Autre demande", sub: "Question générale" }
  ];
  var SUPPORT_FAQ = [
    {
      q: "Comment activer ma clé ND-PRO ?",
      a: "Ouvrir Abonnement & Licence, coller la clé ND-PRO-XXXX-XXXX-XXXX et cliquer sur Activer."
    },
    {
      q: "Quels sont les moyens de paiement ?",
      a: "Au Gabon : Airtel Money et Moov Money via WhatsApp. Hors Gabon : contactez le support WhatsApp ou envoyez un e-mail à " + SUPPORT_EMAIL + " pour activer votre accès."
    },
    {
      q: "Google Play Protect affiche « Analyse recommandée » à l'installation Android : que faire ?",
      a: "C'est normal pour une application installée hors Play Store : appuyez simplement sur « Analyser l'appli » puis « Installer »."
    },
    {
      q: "Puis-je changer de téléphone ou de PC avec ma licence ?",
      a: "Oui, jusqu'à 2 changements d'appareil sur 30 jours. En cas de perte ou panne, contactez le Service client avec votre ID appareil."
    },
    {
      q: "Pourquoi le trafic GPS en direct ne s'affiche pas ?",
      a: "Le trafic en direct est inclus dans l'essai 7 jours, l'offre Plus (1 téléphone actif à la fois) et Flotte. La carte 3D et les alertes communautaires restent accessibles gratuitement."
    }
  ];

  var btnOpenSupport = document.getElementById("btn-open-support");
  var btnSettingsOpenSupport = document.getElementById("btn-settings-open-support");
  var supportModal = document.getElementById("support-modal");
  var btnCloseSupport = document.getElementById("btn-close-support");
  var supportReasonsList = document.getElementById("support-reasons-list");
  var btnSupportEmailSend = document.getElementById("btn-support-email-send");
  var btnSupportEmailCopy = document.getElementById("btn-support-email-copy");
  var supportInfoId = document.getElementById("support-info-id");
  var supportInfoVersion = document.getElementById("support-info-version");
  var supportInfoPlatform = document.getElementById("support-info-platform");
  var supportInfoLicense = document.getElementById("support-info-license");
  var btnSupportCopyInfo = document.getElementById("btn-support-copy-info");
  var supportFaqList = document.getElementById("support-faq-list");

  function getSupportContext() {
    var st = licenseManager ? licenseManager.getStatus() : null;
    var tierLabel = "Version gratuite";
    var waRaw = SUPPORT_WHATSAPP_FALLBACK;
    if (st) {
      if (st.tier === "pro") tierLabel = "NetDrop Pro — " + (st.plan_label || st.plan || "Pro");
      else if (st.tier === "trial") tierLabel = "Essai Pro (" + st.trial_days_left + " j restant" + (st.trial_days_left > 1 ? "s" : "") + ")";
      if (st.support_whatsapp) waRaw = String(st.support_whatsapp);
    }
    var digits = (window.NetDropLicense && typeof window.NetDropLicense.normalizeWhatsappDigits === "function")
      ? (window.NetDropLicense.normalizeWhatsappDigits(waRaw) || SUPPORT_WHATSAPP_FALLBACK)
      : (waRaw.replace(/[^0-9]/g, "") || SUPPORT_WHATSAPP_FALLBACK);
    return {
      deviceId: String((config && config.deviceId) || "—"),
      version: "v" + APP_VERSION,
      platform: "Android",
      tierLabel: tierLabel,
      whatsappDigits: digits
    };
  }

  function buildSupportWhatsappUrl(reasonLabel) {
    var ctx = getSupportContext();
    var body =
      "Bonjour NetDrop,\n" +
      "Motif : " + reasonLabel + "\n" +
      "ID appareil : " + ctx.deviceId + "\n" +
      "Version : " + ctx.version + "\n" +
      "Plateforme : " + ctx.platform + "\n" +
      "Offre actuelle : " + ctx.tierLabel + "\n\n" +
      "Description : ";
    return "https://wa.me/" + ctx.whatsappDigits + "?text=" + encodeURIComponent(body);
  }

  function buildSupportMailtoUrl() {
    var ctx = getSupportContext();
    var subject = "[NetDrop Support] Demande d'assistance (" + ctx.deviceId + ")";
    var body =
      "Bonjour NetDrop,\n\n" +
      "ID appareil : " + ctx.deviceId + "\n" +
      "Version : " + ctx.version + "\n" +
      "Plateforme : " + ctx.platform + "\n" +
      "Offre actuelle : " + ctx.tierLabel + "\n\n" +
      "Description : ";
    return "mailto:" + SUPPORT_EMAIL + "?subject=" + encodeURIComponent(subject) + "&body=" + encodeURIComponent(body);
  }

  function copyWithTempLabel(btn, text, origLabel) {
    if (!btn) return;
    Promise.resolve(copyText(text)).then(function () {
      btn.textContent = "Copié !";
      setTimeout(function () { btn.textContent = origLabel; }, 2000);
    }).catch(function () {
      showToast("Copie impossible.");
    });
  }

  function renderSupportModal() {
    var ctx = getSupportContext();
    if (supportInfoId) supportInfoId.textContent = ctx.deviceId;
    if (supportInfoVersion) supportInfoVersion.textContent = ctx.version;
    if (supportInfoPlatform) supportInfoPlatform.textContent = ctx.platform;
    if (supportInfoLicense) supportInfoLicense.textContent = ctx.tierLabel;

    if (supportReasonsList) {
      supportReasonsList.innerHTML = "";
      SUPPORT_REASONS.forEach(function (item) {
        var waUrl = buildSupportWhatsappUrl(item.title);
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "support-reason-btn";
        btn.setAttribute("data-wa-url", waUrl);
        btn.innerHTML =
          '<span class="support-reason-title">' + escapeHtml(item.title) + "</span>" +
          '<span class="support-reason-sub">' + escapeHtml(item.sub) + "</span>" +
          '<span class="support-reason-cta">Contacter sur WhatsApp →</span>';
        btn.addEventListener("click", function () {
          openExternalUrlSafe(buildSupportWhatsappUrl(item.title));
        });
        supportReasonsList.appendChild(btn);
      });
    }

    if (btnSupportEmailSend) {
      btnSupportEmailSend.setAttribute("data-mailto-url", buildSupportMailtoUrl());
    }

    if (supportFaqList && !supportFaqList.children.length) {
      SUPPORT_FAQ.forEach(function (entry) {
        var item = document.createElement("div");
        item.className = "support-faq-item";
        var qBtn = document.createElement("button");
        qBtn.type = "button";
        qBtn.className = "support-faq-q";
        qBtn.setAttribute("aria-expanded", "false");
        qBtn.innerHTML =
          "<span>" + escapeHtml(entry.q) + "</span>" +
          '<span class="support-faq-plus">+</span>';
        var ans = document.createElement("div");
        ans.className = "support-faq-a";
        ans.textContent = entry.a;
        qBtn.addEventListener("click", function () {
          var isOpen = item.classList.toggle("is-open");
          qBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
          var icon = qBtn.querySelector(".support-faq-plus");
          if (icon) icon.textContent = isOpen ? "−" : "+";
        });
        item.appendChild(qBtn);
        item.appendChild(ans);
        supportFaqList.appendChild(item);
      });
    }
  }

  function openSupportModal() {
    if (!supportModal) return;
    if (settingsModal) settingsModal.classList.add("hidden");
    if (licenseModal) licenseModal.classList.add("hidden");
    renderSupportModal();
    supportModal.classList.remove("hidden");
  }

  function closeSupportModal() {
    if (supportModal) supportModal.classList.add("hidden");
  }

  if (btnOpenSupport) btnOpenSupport.addEventListener("click", openSupportModal);
  if (btnSettingsOpenSupport) btnSettingsOpenSupport.addEventListener("click", openSupportModal);
  if (btnCloseSupport) btnCloseSupport.addEventListener("click", closeSupportModal);
  if (supportModal) {
    supportModal.addEventListener("click", function (ev) {
      if (ev.target === supportModal) closeSupportModal();
    });
  }
  if (btnSupportEmailSend) {
    btnSupportEmailSend.addEventListener("click", function () {
      openExternalUrlSafe(buildSupportMailtoUrl());
    });
  }
  if (btnSupportEmailCopy) {
    btnSupportEmailCopy.addEventListener("click", function () {
      copyWithTempLabel(btnSupportEmailCopy, SUPPORT_EMAIL, "Copier l'e-mail");
    });
  }
  if (btnSupportCopyInfo) {
    btnSupportCopyInfo.addEventListener("click", function () {
      var ctx = getSupportContext();
      var txt =
        "ID appareil : " + ctx.deviceId + "\n" +
        "Version : " + ctx.version + "\n" +
        "Plateforme : " + ctx.platform + "\n" +
        "Statut licence : " + ctx.tierLabel;
      copyWithTempLabel(btnSupportCopyInfo, txt, "Copier mes infos");
    });
  }
  if (btnBillingAnnual) btnBillingAnnual.addEventListener("click", function () { setBillingCycle("annual"); });
  if (btnOpenLicense) btnOpenLicense.addEventListener("click", function () { openLicenseModal(""); });
  if (btnCloseLicense) btnCloseLicense.addEventListener("click", closeLicenseModal);
  if (licenseModal) {
    licenseModal.addEventListener("click", function (ev) {
      if (ev.target === licenseModal) closeLicenseModal();
    });
  }
  if (inputLicenseKey && window.NetDropLicense) {
    inputLicenseKey.addEventListener("input", function () {
      var cur = inputLicenseKey.value;
      var fmt = window.NetDropLicense.formatLicenseKeyInput(cur);
      if (fmt !== cur) inputLicenseKey.value = fmt;
    });
  }
  if (btnLicenseActivate) {
    btnLicenseActivate.addEventListener("click", function () {
      if (!licenseManager || !inputLicenseKey) return;
      var raw = inputLicenseKey.value.trim();
      if (!raw) {
        if (licenseFeedback) { licenseFeedback.textContent = "Saisissez votre clé d'activation."; licenseFeedback.style.color = "var(--orange)"; }
        return;
      }
      btnLicenseActivate.disabled = true;
      if (licenseFeedback) { licenseFeedback.textContent = "Vérification en cours…"; licenseFeedback.style.color = "var(--cyan)"; }
      var wakeT = setTimeout(function () {
        if (btnLicenseActivate.disabled && licenseFeedback) {
          licenseFeedback.textContent = "Serveur en cours de réveil… patientez quelques secondes.";
          licenseFeedback.style.color = "var(--orange)";
        }
      }, 4000);
      licenseManager.activate(raw, config.deviceName).then(function (res) {
        clearTimeout(wakeT);
        btnLicenseActivate.disabled = false;
        if (res.ok) {
          inputLicenseKey.value = "";
          if (licenseReasonBanner) licenseReasonBanner.classList.add("hidden");
          if (licenseFeedback) { licenseFeedback.textContent = res.message; licenseFeedback.style.color = "var(--green)"; }
          refreshLicenseUi();
        } else if (licenseFeedback) {
          licenseFeedback.textContent = res.message;
          licenseFeedback.style.color = "var(--red)";
        }
      });
    });
  }
  if (btnLicenseRefresh) {
    btnLicenseRefresh.addEventListener("click", function () {
      if (!licenseManager) return;
      btnLicenseRefresh.disabled = true;
      if (licenseFeedback) { licenseFeedback.textContent = "Actualisation du statut…"; licenseFeedback.style.color = "var(--cyan)"; }
      Promise.all([licenseManager.fetchConfig(), licenseManager.check()]).then(function (arr) {
        btnLicenseRefresh.disabled = false;
        refreshLicenseUi();
        var cfgR = arr[0], chkR = arr[1];
        if (licenseFeedback) {
          if (chkR.offline || !cfgR.ok) {
            licenseFeedback.textContent = chkR.message || cfgR.message || "Mode hors ligne.";
            licenseFeedback.style.color = "var(--orange)";
          } else if (!chkR.ok) {
            licenseFeedback.textContent = chkR.message;
            licenseFeedback.style.color = "var(--red)";
          } else {
            licenseFeedback.textContent = "Statut et offres à jour ✓";
            licenseFeedback.style.color = "var(--green)";
          }
        }
      });
    });
  }
  if (btnLicenseDeactivate) {
    btnLicenseDeactivate.addEventListener("click", function () {
      if (!licenseManager) return;
      btnLicenseDeactivate.disabled = true;
      licenseManager.deactivate().then(function (res) {
        btnLicenseDeactivate.disabled = false;
        if (licenseFeedback) {
          licenseFeedback.textContent = res.message;
          licenseFeedback.style.color = res.ok ? "var(--green)" : "var(--red)";
        }
        refreshLicenseUi();
      });
    });
  }
  if (btnLicenseWhatsapp) btnLicenseWhatsapp.addEventListener("click", openWhatsappOrder);
  if (btnLicenseSingpay) btnLicenseSingpay.addEventListener("click", openWhatsappOrder);
  if (btnLicenseLemon) btnLicenseLemon.addEventListener("click", openWhatsappOrder);
  if (btnMapUpgrade) {
    btnMapUpgrade.addEventListener("click", function () {
      var reason = licenseManager && licenseManager.canUseMapNavigation
        ? licenseManager.canUseMapNavigation().reason
        : "La navigation GPS « Carte » est réservée à NetDrop Pro.";
      openLicenseModal(reason);
    });
  }
  if (inputMapLicenseKey && window.NetDropLicense) {
    inputMapLicenseKey.addEventListener("input", function () {
      var cur = inputMapLicenseKey.value;
      var fmt = window.NetDropLicense.formatLicenseKeyInput(cur);
      if (fmt !== cur) inputMapLicenseKey.value = fmt;
    });
  }
  if (btnMapActivateKey) {
    btnMapActivateKey.addEventListener("click", function () {
      if (!licenseManager || !inputMapLicenseKey) return;
      var raw = inputMapLicenseKey.value.trim();
      if (!raw) {
        if (mapLicenseFeedback) {
          mapLicenseFeedback.textContent = "Saisissez votre clé d'activation.";
          mapLicenseFeedback.style.color = "var(--orange)";
        }
        return;
      }
      btnMapActivateKey.disabled = true;
      if (mapLicenseFeedback) {
        mapLicenseFeedback.textContent = "Vérification en cours…";
        mapLicenseFeedback.style.color = "var(--cyan)";
      }
      licenseManager.activate(raw, config.deviceName).then(function (res) {
        btnMapActivateKey.disabled = false;
        if (res.ok) {
          inputMapLicenseKey.value = "";
          if (mapLicenseFeedback) {
            mapLicenseFeedback.textContent = res.message;
            mapLicenseFeedback.style.color = "var(--green)";
          }
          refreshLicenseUi();
          if (mapController) mapController.onTabActivated();
        } else if (mapLicenseFeedback) {
          mapLicenseFeedback.textContent = res.message;
          mapLicenseFeedback.style.color = "var(--red)";
        }
      });
    });
  }

  // Démarrage après chargement asynchrone de l'identité persistante
  loadConfigAsync().then(function (loaded) {
    config = loaded;
    myDeviceIdEl.textContent = config.deviceId;
    inputDeviceName.value = config.deviceName;
    client.deviceId = config.deviceId;
    client.deviceName = config.deviceName;
    if (window.NetDropLicense) {
      licenseManager = window.NetDropLicense.createManager({
        deviceId: config.deviceId,
        deviceName: config.deviceName,
        platform: "android"
      });
      if (window.NetDropMap && typeof window.NetDropMap.createMapController === "function") {
        mapController = window.NetDropMap.createMapController({
          el: {
            lockedView: document.getElementById("map-locked-view"),
            activeView: document.getElementById("map-active-view"),
            canvas: document.getElementById("map-canvas"),
            searchInput: document.getElementById("input-map-search"),
            btnSearchClear: document.getElementById("btn-map-search-clear"),
            searchResults: document.getElementById("map-search-results"),
            navBanner: document.getElementById("map-nav-banner"),
            navBannerIcon: document.getElementById("map-nav-banner-icon"),
            navInstruction: document.getElementById("map-nav-instruction"),
            navStepDist: document.getElementById("map-nav-step-dist"),
            locationPill: document.getElementById("map-location-pill"),
            btnOpenGmaps: document.getElementById("btn-map-gmaps"),
            statusBanner: document.getElementById("map-status-banner"),
            gpsWeakBadge: document.getElementById("map-gps-weak-badge"),
            speedBadge: document.getElementById("map-speed-badge"),
            speedVal: document.getElementById("map-speed-val"),
            btnLocate: document.getElementById("btn-map-locate"),
            btnToggle3d: document.getElementById("btn-map-3d"),
            btnOverview: document.getElementById("btn-map-overview"),
            overviewPill: document.getElementById("map-overview-pill"),
            btnTraffic: document.getElementById("btn-map-traffic"),
            btnReport: document.getElementById("btn-map-report"),
            reportSheet: document.getElementById("map-report-sheet"),
            btnReportClose: document.getElementById("btn-map-report-close"),
            trafficBadge: document.getElementById("map-traffic-badge"),
            altRouteBanner: document.getElementById("map-alt-route-banner"),
            altRouteText: document.getElementById("map-alt-route-text"),
            btnAltSwitch: document.getElementById("btn-map-alt-switch"),
            btnAltDismiss: document.getElementById("btn-map-alt-dismiss"),
            voteCard: document.getElementById("map-vote-card"),
            voteText: document.getElementById("map-vote-text"),
            btnVoteYes: document.getElementById("btn-map-vote-yes"),
            btnVoteNo: document.getElementById("btn-map-vote-no"),
            btnVoice: document.getElementById("btn-map-voice"),
            btnSimulate: document.getElementById("btn-map-simulate"),
            simBadge: document.getElementById("map-sim-badge"),
            routeActions: document.getElementById("map-route-actions"),
            voiceIconOn: document.getElementById("icon-map-voice-on"),
            voiceIconOff: document.getElementById("icon-map-voice-off"),
            routePanel: document.getElementById("map-route-panel"),
            routeDestLabel: document.getElementById("map-route-dest"),
            routeAltHint: document.getElementById("map-route-alt-hint"),
            routeDuration: document.getElementById("map-route-duration"),
            routeEta: document.getElementById("map-route-eta"),
            routeDistance: document.getElementById("map-route-distance"),
            btnStartNav: document.getElementById("btn-map-start-nav"),
            locationModal: document.getElementById("map-location-modal"),
            btnLocRefuse: document.getElementById("btn-map-loc-refuse"),
            btnLocOk: document.getElementById("btn-map-loc-ok")
          },
          getLicenseStatus: function () { return licenseManager.getStatus(); },
          getAuthToken: function () { return licenseManager && licenseManager.getAuthToken ? licenseManager.getAuthToken() : ""; },
          getDeviceId: function () { return config.deviceId || ""; },
          isAnonymousSpeedEnabled: function () { return !chkShareTrafficSpeed || Boolean(chkShareTrafficSpeed.checked); },
          isAutoOverviewEnabled: function () { return !chkAutoOverview2d || Boolean(chkAutoOverview2d.checked); },
          onRequirePro: function (reason) { openLicenseModal(reason || ""); },
          onToast: showToast
        });
      }
      var btnTrialWa = document.getElementById("btn-trial-whatsapp");
      var btnTrialDismiss = document.getElementById("btn-trial-dismiss");
      if (btnTrialWa) {
        btnTrialWa.addEventListener("click", function () {
          if (licenseManager && typeof licenseManager.buildTrialReminderWhatsappUrl === "function") {
            openExternalUrlSafe(licenseManager.buildTrialReminderWhatsappUrl());
          }
        });
      }
      if (btnTrialDismiss) {
        btnTrialDismiss.addEventListener("click", function () {
          trialBannerDismissed = true;
          var b = document.getElementById("trial-reminder-banner");
          if (b) b.classList.add("hidden");
        });
      }
      var syncAllLicense = function () {
        var fpPromise = Promise.resolve();
        try {
          var cap = window.Capacitor;
          var plug = cap && cap.isNativePlatform && cap.isNativePlatform() && cap.Plugins && cap.Plugins.NetDropStorage;
          if (plug && typeof plug.getDeviceFingerprint === "function") {
            fpPromise = plug.getDeviceFingerprint().then(function (res) {
              if (res && res.fingerprint && typeof licenseManager.setHardwareFingerprint === "function") {
                licenseManager.setHardwareFingerprint(res.fingerprint);
              }
            }).catch(function () {});
          }
        } catch (_e) {}
        return fpPromise.then(function () {
          return Promise.all([
            licenseManager.fetchConfig(),
            typeof licenseManager.syncTrialStatus === "function" ? licenseManager.syncTrialStatus() : Promise.resolve(),
            licenseManager.check()
          ]);
        }).then(refreshLicenseUi).catch(function () {});
      };
      refreshLicenseUi();
      setTimeout(syncAllLicense, 1500);
      setInterval(syncAllLicense, window.NetDropLicense.AUTO_CHECK_INTERVAL_MS);
    }
    syncPeersToEngine();
    renderPeers();
    var btnSigStatus = document.getElementById("btn-sig-status");
    if (btnSigStatus) {
      btnSigStatus.addEventListener("click", function () {
        if (!signalingConnected && client && typeof client.forceReconnect === "function") {
          sigDot.className = "dot dot-connecting";
          sigLabel.textContent = "Reconnexion…";
          client.forceReconnect("manual_tap");
          showToast("Reconnexion au serveur…");
        }
      });
    }
    renderDownloadPcMenu();
    renderNearbyDevices();
    renderReceived();
    setupShareAndDirectDownloadListeners();
    setupBrowserListeners();
    renderBrowserHistory();
    renderBrowserBookmarks();
    syncMobileAdblockState();
    client.start();
    sendNativeNearbyAnnounce();
    setInterval(sendNativeNearbyAnnounce, 3000);
    setTimeout(function () { runLanScan(false); runNearbyScan(false); }, 700);
    setTimeout(function () { checkForUpdates(false); }, 1800);
  });
})();
