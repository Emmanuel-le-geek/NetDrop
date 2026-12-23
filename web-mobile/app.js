/* NetDrop Mobile — Interface & orchestration (Android / Capacitor) */
(function () {
  "use strict";

  var APP_VERSION = "1.6.1";
  var GITHUB_REPO = "Emmanuel-le-geek/NetDrop";
  var GITHUB_RELEASES_API = "https://api.github.com/repos/" + GITHUB_REPO + "/releases/latest";
  var APK_ASSET_NAME = "NetDrop.apk";
  var STORAGE_KEY = "netdrop_mobile_config_v1";
  var RECEIVED_KEY = "netdrop_mobile_received_v1";
  var DEFAULT_SIGNALING_URL = window.NetDropProtocol.DEFAULT_SIGNALING_URL;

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
      signalingUrl: parsed.signalingUrl || DEFAULT_SIGNALING_URL,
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
          signalingUrl: DEFAULT_SIGNALING_URL,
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
    signalingUrl: DEFAULT_SIGNALING_URL,
    peers: []
  };
  var peerOnline = new Map();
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
  var inputSignalingUrl = document.getElementById("input-signaling-url");
  var btnSaveIdentity = document.getElementById("btn-save-identity");
  var identityFeedback = document.getElementById("identity-feedback");

  var inputPeerId = document.getElementById("input-peer-id");
  var inputPeerName = document.getElementById("input-peer-name");
  var btnAddPeer = document.getElementById("btn-add-peer");
  var addPeerFeedback = document.getElementById("add-peer-feedback");
  var devicesPeersList = document.getElementById("devices-peers-list");

  var receivedList = document.getElementById("received-list");
  var btnClearReceived = document.getElementById("btn-clear-received");

  var renameModal = document.getElementById("rename-modal");
  var renameInput = document.getElementById("rename-input");
  var btnRenameCancel = document.getElementById("btn-rename-cancel");
  var btnRenameSave = document.getElementById("btn-rename-save");
  var toastEl = document.getElementById("toast");
  var toastTimer = null;

  lblVersion.textContent = "v" + APP_VERSION + " • P2P WebRTC";
  btnCheckUpdate.textContent = "v" + APP_VERSION + " • MAJ";
  myDeviceIdEl.textContent = config.deviceId;
  inputDeviceName.value = config.deviceName;
  inputSignalingUrl.value = config.signalingUrl;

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

  // Navigation par onglets
  Array.prototype.forEach.call(document.querySelectorAll(".tab-btn"), function (btn) {
    btn.addEventListener("click", function () {
      var target = btn.getAttribute("data-tab");
      Array.prototype.forEach.call(document.querySelectorAll(".tab-btn"), function (b) {
        b.classList.toggle("active", b === btn);
      });
      Array.prototype.forEach.call(document.querySelectorAll(".tab-panel"), function (p) {
        p.classList.toggle("active", p.id === target);
      });
    });
  });

  // Initialisation du moteur P2P WebRTC
  var client = new window.NetDropP2PClient({
    deviceId: config.deviceId,
    deviceName: config.deviceName,
    signalingUrl: config.signalingUrl,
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

    if (ev.type === "signaling_status") {
      sigDot.className = "dot";
      if (ev.status === "connected") {
        sigDot.classList.add("dot-online");
        sigLabel.textContent = "Serveur connecté";
      } else if (ev.status === "reconnecting" || ev.status === "connecting") {
        sigDot.classList.add("dot-connecting");
        sigLabel.textContent = ev.status === "reconnecting" ? "Reconnexion…" : "Connexion…";
      } else {
        sigDot.classList.add("dot-error");
        sigLabel.textContent = "Déconnecté";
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
      transfers.set(ev.transfer_id, ev);
      renderTransfers();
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

  // Rendu des PC appairés (Envoyer + Appareils)
  function renderPeers() {
    // Onglet Envoyer
    sendPeersList.innerHTML = "";
    if (!config.peers.length) {
      sendPeersList.innerHTML =
        '<div class="empty-state">Aucun PC enregistré. Ajoutez-en un dans l’onglet « Appareils ».</div>';
    } else {
      config.peers.forEach(function (peer) {
        var online = !!peerOnline.get(peer.id);
        var row = document.createElement("label");
        row.className = "peer-row";
        row.innerHTML =
          '<div class="peer-row-left">' +
            '<input type="checkbox" class="peer-checkbox" ' +
              (selectedPeerIds.has(peer.id) ? "checked" : "") + " />" +
            '<span class="dot ' + (online ? "dot-online" : "dot-offline") + '"></span>' +
            '<div class="peer-meta">' +
              '<div class="peer-name">' + escapeHtml(peer.name || peer.id) + "</div>" +
              '<div class="peer-id">' + escapeHtml(peer.id) + "</div>" +
            "</div>" +
          "</div>" +
          '<span class="peer-status-text" style="color:' + (online ? "var(--green)" : "var(--gray)") + '">' +
            (online ? "En ligne" : "Hors ligne") +
          "</span>";
        var cb = row.querySelector("input");
        cb.addEventListener("change", function () {
          if (cb.checked) selectedPeerIds.add(peer.id);
          else selectedPeerIds.delete(peer.id);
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

  btnSelectOnline.addEventListener("click", function () {
    config.peers.forEach(function (p) {
      if (peerOnline.get(p.id)) selectedPeerIds.add(p.id);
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
    var names = {};
    config.peers.forEach(function (p) { names[p.id] = p.name || p.id; });
    try {
      client.sendFiles(selectedFiles, targets, names);
      showToast("Envoi P2P démarré (" + selectedFiles.length + " fichier(s))");
      selectedFiles = [];
      renderSelectedFiles();
    } catch (err) {
      showToast(String((err && err.message) || err));
    }
  });

  // Rendu des transferts
  function renderTransfers() {
    var list = Array.from(transfers.values()).reverse();
    transfersList.innerHTML = "";
    if (!list.length) {
      transfersList.innerHTML = '<div class="empty-state">Aucun transfert pour le moment.</div>';
      return;
    }

    var statusLabels = {
      queued: "En attente…",
      connecting: "Connexion P2P…",
      transferring: "Transfert",
      completed: "Terminé ✓",
      failed: "Échec",
      cancelled: "Annulé"
    };

    list.forEach(function (t) {
      var pct = Math.max(0, Math.min(100, Math.round((t.progress || 0) * 100)));
      var arrow = t.direction === "receive" ? "↙" : "↗";
      var speed = t.status === "transferring" ? " • " + (t.speed_mbps || 0).toFixed(2) + " Mo/s" : "";
      var eta = t.status === "transferring" ? " • " + formatEta(t.eta_seconds) : "";
      var fillCls = "progress-fill" + (t.status === "completed" ? " done" : t.status === "failed" ? " error" : "");
      var active = t.status === "queued" || t.status === "connecting" || t.status === "transferring";
      var label = t.error ? t.error : (statusLabels[t.status] || t.status) + " (" + pct + "%)" + speed + eta;

      var card = document.createElement("div");
      card.className = "transfer-card";
      var metaCls = t.status === "failed" || t.error ? ' class="transfer-error"' : "";
      card.innerHTML =
        '<div class="transfer-top">' +
          '<div class="transfer-title">' + arrow + " " + escapeHtml(t.item_name) + " → " + escapeHtml(t.peer_name) + "</div>" +
          (active
            ? '<button type="button" class="btn btn-secondary btn-sm btn-cancel">Annuler</button>'
            : '<button type="button" class="icon-btn btn-dismiss" title="Masquer">×</button>') +
        "</div>" +
        '<div class="progress-track"><div class="' + fillCls + '" style="width:' + pct + '%"></div></div>' +
        '<div class="transfer-meta">' +
          "<span" + metaCls + ">" + escapeHtml(label) + "</span>" +
          "<span>" + formatBytes(t.transferred_bytes) + " / " + formatBytes(t.total_bytes) + "</span>" +
        "</div>";

      var cancelBtn = card.querySelector(".btn-cancel");
      if (cancelBtn) {
        cancelBtn.addEventListener("click", function () { client.cancelTransfer(t.transfer_id, true); });
      }
      var dismissBtn = card.querySelector(".btn-dismiss");
      if (dismissBtn) {
        dismissBtn.addEventListener("click", function () {
          transfers.delete(t.transfer_id);
          renderTransfers();
        });
      }
      transfersList.appendChild(card);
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
          '<div class="transfer-title">📄 ' + escapeHtml(item.name) + "</div>" +
          '<span class="badge-ok">SHA-256 ✓</span>' +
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
    var newUrl = inputSignalingUrl.value.trim() || DEFAULT_SIGNALING_URL;
    if (!/^wss?:\/\//i.test(newUrl)) {
      identityFeedback.textContent = "L’URL doit commencer par ws:// ou wss://";
      identityFeedback.style.color = "var(--orange)";
      return;
    }
    config.deviceName = newName;
    config.signalingUrl = newUrl;
    saveConfig(config);
    client.updateConfig({ deviceName: newName, signalingUrl: newUrl });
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

  function checkForUpdates(manual) {
    if (updatingApk) return;
    if (manual) btnCheckUpdate.textContent = "Vérif…";
    fetch(GITHUB_RELEASES_API, {
      headers: { Accept: "application/vnd.github+json" }
    })
      .then(function (resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.json();
      })
      .then(function (data) {
        var tag = String(data.tag_name || "").trim();
        var ver = tag.replace(/^[vV]+/, "");
        var apkAsset = (data.assets || []).find(function (a) {
          return String(a.name || "").toLowerCase() === APK_ASSET_NAME.toLowerCase();
        });
        if (ver && isNewerVersion(ver, APP_VERSION) && apkAsset && apkAsset.browser_download_url) {
          latestApkRelease = {
            version: ver,
            url: apkAsset.browser_download_url,
            size: Number(apkAsset.size || 0)
          };
          btnCheckUpdate.textContent = "MAJ v" + ver;
          btnCheckUpdate.classList.add("update-ready");
          updateBannerText.textContent =
            "Nouvelle version NetDrop v" + ver + " disponible (installée : v" + APP_VERSION + ")";
          btnUpdateApk.textContent = "Mettre à jour";
          btnUpdateApk.disabled = false;
          updateBanner.classList.remove("hidden");
          if (manual) showToast("Mise à jour v" + ver + " disponible !");
        } else {
          latestApkRelease = null;
          btnCheckUpdate.textContent = "v" + APP_VERSION + " • MAJ";
          btnCheckUpdate.classList.remove("update-ready");
          updateBanner.classList.add("hidden");
          if (manual) showToast("NetDrop est à jour (v" + APP_VERSION + ") ✓");
        }
      })
      .catch(function () {
        btnCheckUpdate.textContent = "v" + APP_VERSION + " • MAJ";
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

  // Démarrage après chargement asynchrone de l'identité persistante
  loadConfigAsync().then(function (loaded) {
    config = loaded;
    myDeviceIdEl.textContent = config.deviceId;
    inputDeviceName.value = config.deviceName;
    inputSignalingUrl.value = config.signalingUrl;
    client.deviceId = config.deviceId;
    client.deviceName = config.deviceName;
    client.signalingUrl = config.signalingUrl;
    syncPeersToEngine();
    renderPeers();
    renderReceived();
    client.start();
    setTimeout(function () { checkForUpdates(false); }, 1800);
  });
})();
