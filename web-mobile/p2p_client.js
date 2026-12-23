/* NetDrop — Moteur client WebRTC P2P (100% compatible signaling_server.py & p2p_engine.py) */
(function (root) {
  "use strict";

  var DEFAULT_SIGNALING_URL = "wss://netdrop-signaling.onrender.com";
  var DEFAULT_STUN_SERVERS = [
    "stun:stun.l.google.com:19302",
    "stun:stun1.l.google.com:19302",
    "stun:stun.cloudflare.com:3478"
  ];
  var CHUNK_SIZE = 64 * 1024;          // 64 Ko
  var HIGH_WATER_MARK = 1024 * 1024;   // 1 Mo
  var LOW_WATER_MARK = 256 * 1024;     // 256 Ko
  var SIGNALING_PING_INTERVAL_MS = 25000;
  var ICE_GATHER_WAIT_MS = 2500;

  var Sha256Ctor =
    (typeof root !== "undefined" && root.StreamingSha256) ||
    (typeof require !== "undefined" ? require("./sha256.js").StreamingSha256 : null);

  function randomHex32() {
    if (typeof crypto !== "undefined" && crypto.getRandomValues) {
      var arr = new Uint8Array(16);
      crypto.getRandomValues(arr);
      var s = "";
      for (var i = 0; i < arr.length; i++) {
        s += ("0" + arr[i].toString(16)).slice(-2);
      }
      return s;
    }
    var out = "";
    for (var j = 0; j < 32; j++) {
      out += Math.floor(Math.random() * 16).toString(16);
    }
    return out;
  }

  function stripCandidatePrefix(candidateStr) {
    return String(candidateStr || "").replace(/^candidate:/i, "").trim();
  }

  function ensureCandidatePrefix(candidateStr) {
    var trimmed = String(candidateStr || "").trim();
    if (!trimmed) return "";
    return /^candidate:/i.test(trimmed) ? trimmed : "candidate:" + trimmed;
  }

  function uint8ToBase64(bytes) {
    var binary = "";
    var chunkSize = 0x8000;
    for (var i = 0; i < bytes.length; i += chunkSize) {
      var sub = bytes.subarray(i, Math.min(i + chunkSize, bytes.length));
      binary += String.fromCharCode.apply(null, sub);
    }
    return btoa(binary);
  }

  function guessMimeType(filename) {
    var ext = String(filename || "").split(".").pop().toLowerCase();
    var map = {
      jpg: "image/jpeg",
      jpeg: "image/jpeg",
      png: "image/png",
      gif: "image/gif",
      webp: "image/webp",
      svg: "image/svg+xml",
      mp4: "video/mp4",
      mov: "video/quicktime",
      mkv: "video/x-matroska",
      webm: "video/webm",
      mp3: "audio/mpeg",
      wav: "audio/wav",
      ogg: "audio/ogg",
      m4a: "audio/mp4",
      pdf: "application/pdf",
      txt: "text/plain",
      json: "application/json",
      csv: "text/csv",
      zip: "application/zip",
      apk: "application/vnd.android.package-archive",
      doc: "application/msword",
      docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      xls: "application/vnd.ms-excel",
      xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      ppt: "application/vnd.ms-powerpoint",
      pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    };
    return map[ext] || "application/octet-stream";
  }

  function sanitizeFileName(name) {
    var cleaned = String(name || "fichier").replace(/[\\/]+/g, "_").replace(/\.\./g, "_").trim();
    return cleaned || "fichier";
  }

  function SpeedTracker(totalBytes, initialBytes) {
    this.totalBytes = Math.max(0, totalBytes || 0);
    this.lastTime = Date.now();
    this.lastBytes = initialBytes || 0;
    this.emaBps = 0;
    this.lastEmit = 0;
  }

  SpeedTracker.prototype.update = function (currentBytes, force) {
    var now = Date.now();
    var dt = (now - this.lastTime) / 1000;
    if (!force && now - this.lastEmit < 120) {
      return null;
    }
    if (dt >= 0.05) {
      var delta = Math.max(0, currentBytes - this.lastBytes);
      var instBps = delta / dt;
      this.emaBps = this.emaBps <= 0 ? instBps : 0.35 * instBps + 0.65 * this.emaBps;
      this.lastTime = now;
      this.lastBytes = currentBytes;
    }
    this.lastEmit = now;
    var speedMbps = this.emaBps / (1024 * 1024);
    var remaining = Math.max(0, this.totalBytes - currentBytes);
    var etaSeconds = this.emaBps > 1024 ? remaining / this.emaBps : null;
    return { speedMbps: speedMbps, etaSeconds: etaSeconds };
  };

  function getNativeStoragePlugin() {
    try {
      if (
        typeof root !== "undefined" &&
        root.Capacitor &&
        root.Capacitor.isNativePlatform &&
        root.Capacitor.isNativePlatform() &&
        root.Capacitor.Plugins &&
        root.Capacitor.Plugins.NetDropStorage
      ) {
        return root.Capacitor.Plugins.NetDropStorage;
      }
    } catch (_err) {
      // ignore
    }
    return null;
  }

  function getCapFilesystemPlugin() {
    try {
      if (
        typeof root !== "undefined" &&
        root.Capacitor &&
        root.Capacitor.Plugins &&
        root.Capacitor.Plugins.Filesystem
      ) {
        return root.Capacitor.Plugins.Filesystem;
      }
    } catch (_err) {
      // ignore
    }
    return null;
  }

  function createReceiveSink(transferId, fileName, mimeType) {
    var safeName = sanitizeFileName(fileName);
    var nativePlugin = getNativeStoragePlugin();
    if (nativePlugin) {
      var handleId = null;
      var savedPath = "";
      var contentUri = "";
      return {
        mode: "native",
        open: function () {
          return nativePlugin
            .openFile({ transferId: transferId, fileName: safeName, mimeType: mimeType })
            .then(function (res) {
              handleId = res.handleId;
              savedPath = res.savedPath || "";
              contentUri = res.contentUri || "";
            });
        },
        write: function (uint8) {
          var b64 = uint8ToBase64(uint8);
          return nativePlugin.appendChunk({ handleId: handleId, base64: b64 });
        },
        close: function (abort) {
          if (!handleId) return Promise.resolve({ savedPath: savedPath, contentUri: contentUri });
          var id = handleId;
          handleId = null;
          return nativePlugin
            .closeFile({ handleId: id, abort: !!abort })
            .then(function (res) {
              return {
                savedPath: (res && res.savedPath) || savedPath,
                contentUri: (res && res.contentUri) || contentUri,
                blobUrl: ""
              };
            });
        }
      };
    }

    // Fallback navigateur / WebView sans plugin natif : accumulation en Blob (téléchargement manuel/auto)
    var chunks = [];
    return {
      mode: "blob",
      open: function () {
        chunks = [];
        return Promise.resolve();
      },
      write: function (uint8) {
        var copy = new Uint8Array(uint8.byteLength);
        copy.set(uint8);
        chunks.push(copy);
        return Promise.resolve();
      },
      close: function (abort) {
        if (abort) {
          chunks = [];
          return Promise.resolve({ savedPath: "", contentUri: "", blobUrl: "" });
        }
        var blob = new Blob(chunks, { type: mimeType });
        chunks = [];
        var blobUrl = URL.createObjectURL(blob);
        var fsPlugin = getCapFilesystemPlugin();
        if (fsPlugin) {
          return blob.arrayBuffer().then(function (buf) {
            var b64 = uint8ToBase64(new Uint8Array(buf));
            var relPath = "NetDrop/" + safeName;
            return fsPlugin
              .writeFile({ path: relPath, data: b64, directory: "DOCUMENTS", recursive: true })
              .then(function (r) {
                return { savedPath: "Documents/" + relPath, contentUri: r.uri || "", blobUrl: blobUrl };
              })
              .catch(function () {
                return { savedPath: safeName, contentUri: "", blobUrl: blobUrl };
              });
          });
        }
        return Promise.resolve({ savedPath: safeName, contentUri: "", blobUrl: blobUrl });
      }
    };
  }

  function NetDropP2PClient(options) {
    this.deviceId = options.deviceId;
    this.deviceName = options.deviceName || this.deviceId;
    this.signalingUrl = options.signalingUrl || DEFAULT_SIGNALING_URL;
    this.watchedPeers = new Set((options.peers || []).filter(Boolean));
    this.stunServers = (options.stunServers && options.stunServers.length
      ? options.stunServers
      : DEFAULT_STUN_SERVERS
    ).slice();
    this.onEvent = typeof options.onEvent === "function" ? options.onEvent : function () {};

    this._ws = null;
    this._wsConnected = false;
    this._stopped = true;
    this._reconnectTimer = null;
    this._pingTimer = null;
    this._backoffMs = 1000;
    this._reconnecting = false;

    this._peerOnline = new Map();
    this._peerNames = new Map();
    this._outgoing = new Map();       // transferId -> tx
    this._incoming = new Map();       // transferId -> inc
    this._peerQueues = new Map();     // peerId -> tx[]
    this._peerWorking = new Set();    // peerIds currently sending
  }

  NetDropP2PClient.prototype._emit = function (ev) {
    try {
      this.onEvent(ev);
    } catch (_err) {
      // ignore listener errors
    }
  };

  NetDropP2PClient.prototype.start = function () {
    if (!this._stopped) return;
    this._stopped = false;
    this._connectSignaling();
  };

  NetDropP2PClient.prototype.stop = function () {
    this._stopped = true;
    this._clearTimers();
    if (this._ws) {
      try {
        this._ws.close();
      } catch (_err) {
        // ignore
      }
      this._ws = null;
    }
    this._wsConnected = false;
    var self = this;
    this._outgoing.forEach(function (tx) {
      self.cancelTransfer(tx.transferId, false);
    });
    this._incoming.forEach(function (inc) {
      inc.cancelled = true;
      self._closePc(inc.pc);
    });
    this._incoming.clear();
  };

  NetDropP2PClient.prototype._clearTimers = function () {
    if (this._reconnectTimer) {
      clearTimeout(this._reconnectTimer);
      this._reconnectTimer = null;
    }
    if (this._pingTimer) {
      clearInterval(this._pingTimer);
      this._pingTimer = null;
    }
  };

  NetDropP2PClient.prototype.updateConfig = function (cfg) {
    var urlChanged = cfg.signalingUrl && cfg.signalingUrl.trim() !== this.signalingUrl;
    var nameChanged = cfg.deviceName && cfg.deviceName.trim() !== this.deviceName;
    if (cfg.signalingUrl) this.signalingUrl = cfg.signalingUrl.trim();
    if (cfg.deviceName) this.deviceName = cfg.deviceName.trim();

    if (urlChanged) {
      this._backoffMs = 1000;
      this._reconnecting = false;
      if (this._ws) {
        try {
          this._ws.close();
        } catch (_err) {
          // ignore
        }
      } else if (!this._stopped) {
        this._connectSignaling();
      }
    } else if (nameChanged) {
      this._sendSignaling({ type: "update_name", name: this.deviceName });
    }
  };

  NetDropP2PClient.prototype.updatePeers = function (peerIds, peerNames) {
    var self = this;
    this.watchedPeers = new Set(
      (peerIds || [])
        .map(function (p) { return String(p || "").trim(); })
        .filter(function (p) { return p && p !== self.deviceId; })
    );
    if (peerNames) {
      Object.keys(peerNames).forEach(function (pid) {
        if (peerNames[pid]) self._peerNames.set(pid, peerNames[pid]);
      });
    }
    this._sendSignaling({
      type: "update_peers",
      peers: Array.from(this.watchedPeers).sort()
    });
  };

  NetDropP2PClient.prototype._sendSignaling = function (msg) {
    if (!this._ws || !this._wsConnected || this._ws.readyState !== 1) {
      return false;
    }
    try {
      this._ws.send(JSON.stringify(msg));
      return true;
    } catch (_err) {
      return false;
    }
  };

  NetDropP2PClient.prototype._connectSignaling = function () {
    if (this._stopped) return;
    this._clearTimers();
    this._emit({
      type: "signaling_status",
      status: this._reconnecting ? "reconnecting" : "connecting",
      url: this.signalingUrl
    });

    var self = this;
    var ws;
    try {
      ws = new WebSocket(this.signalingUrl);
    } catch (_err) {
      this._scheduleReconnect();
      return;
    }
    this._ws = ws;

    ws.onopen = function () {
      if (self._ws !== ws) return;
      self._wsConnected = true;
      self._backoffMs = 1000;
      self._reconnecting = false;
      self._sendSignaling({
        type: "register",
        peer_id: self.deviceId,
        name: self.deviceName,
        peers: Array.from(self.watchedPeers).sort()
      });
      self._emit({ type: "signaling_status", status: "connected", url: self.signalingUrl });
      self._pingTimer = setInterval(function () {
        if (self._ws === ws && self._wsConnected) {
          self._sendSignaling({ type: "ping" });
        }
      }, SIGNALING_PING_INTERVAL_MS);
    };

    ws.onmessage = function (ev) {
      if (self._ws !== ws || typeof ev.data !== "string") return;
      var msg;
      try {
        msg = JSON.parse(ev.data);
      } catch (_err) {
        return;
      }
      self._handleSignalingMessage(msg);
    };

    ws.onclose = function () {
      if (self._ws !== ws) return;
      self._clearTimers();
      self._ws = null;
      self._wsConnected = false;
      self._peerOnline.forEach(function (_v, k) {
        self._peerOnline.set(k, false);
      });
      self._emit({ type: "signaling_status", status: "disconnected", url: self.signalingUrl });
      self._emit({ type: "presence_reset" });
      if (!self._stopped) {
        self._scheduleReconnect();
      }
    };

    ws.onerror = function () {
      // onclose gérera la reconnexion proprement
    };
  };

  NetDropP2PClient.prototype._scheduleReconnect = function () {
    var self = this;
    this._reconnecting = true;
    var delay = this._backoffMs;
    this._backoffMs = Math.min(Math.round(this._backoffMs * 1.6), 15000);
    this._emit({ type: "signaling_status", status: "reconnecting", url: this.signalingUrl });
    this._reconnectTimer = setTimeout(function () {
      self._connectSignaling();
    }, delay);
  };

  NetDropP2PClient.prototype._handleSignalingMessage = function (msg) {
    var type = msg.type;
    if (type === "pong" || type === "registered") return;

    if (type === "presence_snapshot") {
      var statuses = msg.statuses || {};
      var normalized = {};
      var self = this;
      Object.keys(statuses).forEach(function (pid) {
        var info = statuses[pid] || {};
        var online = !!info.online;
        var name = String(info.name || "");
        self._peerOnline.set(pid, online);
        if (name) self._peerNames.set(pid, name);
        normalized[pid] = { online: online, name: name };
      });
      this._emit({ type: "presence_snapshot", statuses: normalized });
      return;
    }

    if (type === "presence") {
      var pid = String(msg.peer_id || "");
      var isOnline = !!msg.online;
      var pName = String(msg.name || "");
      if (pid) {
        this._peerOnline.set(pid, isOnline);
        if (pName) this._peerNames.set(pid, pName);
        this._emit({ type: "presence", peer_id: pid, name: pName, online: isOnline });
      }
      return;
    }

    if (type === "offer") {
      this._handleIncomingOffer(msg);
      return;
    }

    if (type === "answer") {
      var ansTid = String(msg.transfer_id || "");
      var tx = this._outgoing.get(ansTid);
      if (tx && tx.onAnswer) tx.onAnswer(msg);
      return;
    }

    if (type === "ice_candidate") {
      var iceTid = String(msg.transfer_id || "");
      var payload = msg.payload || {};
      var txIce = this._outgoing.get(iceTid);
      if (txIce) {
        this._addRemoteCandidate(txIce.pc, txIce.pendingCandidates, payload);
        return;
      }
      var incIce = this._incoming.get(iceTid);
      if (incIce) {
        this._addRemoteCandidate(incIce.pc, incIce.pendingCandidates, payload);
      }
      return;
    }

    if (type === "cancel") {
      this._handleRemoteCancel(String(msg.transfer_id || ""));
      return;
    }

    if (type === "error" && msg.code === "peer_offline") {
      var errTid = String(msg.transfer_id || "");
      var txErr = this._outgoing.get(errTid);
      if (txErr && txErr.onAnswer) {
        txErr.onAnswer({ error: msg.message || "Le PC distant est hors ligne." });
      }
    }
  };

  NetDropP2PClient.prototype._createPc = function () {
    return new RTCPeerConnection({
      iceServers: this.stunServers.map(function (url) {
        return { urls: url };
      })
    });
  };

  NetDropP2PClient.prototype._waitIceGathering = function (pc, timeoutMs) {
    if (pc.iceGatheringState === "complete") return Promise.resolve();
    return new Promise(function (resolve) {
      var done = false;
      function finish() {
        if (done) return;
        done = true;
        clearTimeout(timer);
        pc.removeEventListener("icegatheringstatechange", onState);
        resolve();
      }
      function onState() {
        if (pc.iceGatheringState === "complete") finish();
      }
      var timer = setTimeout(finish, timeoutMs || ICE_GATHER_WAIT_MS);
      pc.addEventListener("icegatheringstatechange", onState);
    });
  };

  NetDropP2PClient.prototype._addRemoteCandidate = function (pc, pendingList, payload) {
    var candStr = ensureCandidatePrefix(payload && payload.candidate);
    if (!candStr) return;
    var init = {
      candidate: candStr,
      sdpMid: payload.sdpMid != null ? payload.sdpMid : null,
      sdpMLineIndex: payload.sdpMLineIndex != null ? payload.sdpMLineIndex : null
    };
    if (!pc || !pc.remoteDescription) {
      pendingList.push(init);
      return;
    }
    pc.addIceCandidate(init).catch(function () {
      // ignore late/duplicate ICE candidate
    });
  };

  NetDropP2PClient.prototype._flushPendingCandidates = function (pc, pendingList) {
    while (pendingList.length > 0) {
      var init = pendingList.shift();
      pc.addIceCandidate(init).catch(function () {
        // ignore
      });
    }
  };

  NetDropP2PClient.prototype._closePc = function (pc) {
    if (!pc) return;
    try {
      pc.close();
    } catch (_err) {
      // ignore
    }
  };

  // ------------------------------------------------------------------
  // Envoi 1 vers N (multi-fichiers, file séquentielle par destinataire)
  // ------------------------------------------------------------------

  NetDropP2PClient.prototype.sendFiles = function (files, peerIds, peerNames) {
    var fileList = Array.prototype.slice.call(files || []).filter(Boolean);
    if (!fileList.length) throw new Error("Aucun fichier sélectionné.");
    var self = this;
    var targets = [];
    (peerIds || []).forEach(function (pid) {
      var clean = String(pid || "").trim();
      if (clean && clean !== self.deviceId && targets.indexOf(clean) === -1) {
        targets.push(clean);
      }
    });
    if (!targets.length) throw new Error("Sélectionnez au moins un PC destinataire.");

    var transferIds = [];
    targets.forEach(function (pid) {
      var displayName = (peerNames && peerNames[pid]) || self._peerNames.get(pid) || pid;
      fileList.forEach(function (file) {
        var tid = randomHex32();
        var tx = {
          transferId: tid,
          peerId: pid,
          peerName: displayName,
          file: file,
          cancelled: false,
          pc: null,
          channel: null,
          pendingCandidates: [],
          onAnswer: null,
          controlWaiters: [],
          controlQueue: []
        };
        transferIds.push(tid);
        self._outgoing.set(tid, tx);
        if (!self._peerQueues.has(pid)) self._peerQueues.set(pid, []);
        var q = self._peerQueues.get(pid);
        q.push(tx);
        var isQueued = self._peerWorking.has(pid) || q.length > 1;
        self._emit({
          type: "transfer_progress",
          transfer_id: tid,
          direction: "send",
          peer_id: pid,
          peer_name: displayName,
          item_name: file.name,
          total_bytes: file.size,
          transferred_bytes: 0,
          progress: 0,
          speed_mbps: 0,
          eta_seconds: null,
          status: isQueued ? "queued" : "connecting"
        });
      });
      self._drainPeerQueue(pid);
    });
    return transferIds;
  };

  NetDropP2PClient.prototype._drainPeerQueue = function (peerId) {
    if (this._peerWorking.has(peerId)) return;
    var q = this._peerQueues.get(peerId);
    if (!q || !q.length) return;
    this._peerWorking.add(peerId);
    var self = this;

    (function next() {
      var tx = q.shift();
      if (!tx) {
        self._peerWorking.delete(peerId);
        return;
      }
      if (tx.cancelled || !self._outgoing.has(tx.transferId)) {
        next();
        return;
      }
      self._runOutgoingTransfer(tx)
        .catch(function (err) {
          if (tx.cancelled) return;
          self._emit({
            type: "transfer_progress",
            transfer_id: tx.transferId,
            direction: "send",
            peer_id: tx.peerId,
            peer_name: tx.peerName,
            item_name: tx.file.name,
            total_bytes: tx.file.size,
            transferred_bytes: 0,
            progress: 0,
            speed_mbps: 0,
            eta_seconds: null,
            status: "failed",
            error: String((err && err.message) || err || "Erreur d'envoi")
          });
        })
        .finally(function () {
          self._closePc(tx.pc);
          tx.pc = null;
          tx.channel = null;
          self._outgoing.delete(tx.transferId);
          next();
        });
    })();
  };

  NetDropP2PClient.prototype._pushControl = function (tx, msg) {
    if (tx.controlWaiters.length > 0) {
      var waiter = tx.controlWaiters.shift();
      waiter.resolve(msg);
    } else {
      tx.controlQueue.push(msg);
    }
  };

  NetDropP2PClient.prototype._waitControl = function (tx, expectedType, timeoutMs) {
    var self = this;
    function takeFromQueue() {
      while (tx.controlQueue.length > 0) {
        var msg = tx.controlQueue.shift();
        if (msg.type === "cancel") {
          tx.cancelled = true;
          return { cancelled: true };
        }
        if (msg.type === "error") {
          throw new Error(msg.message || "Erreur distante.");
        }
        if (msg.type === expectedType) {
          return msg;
        }
      }
      return null;
    }

    var immediate = takeFromQueue();
    if (immediate) return Promise.resolve(immediate);
    if (tx.cancelled) return Promise.resolve({ cancelled: true });

    return new Promise(function (resolve, reject) {
      var done = false;
      var timer = setTimeout(function () {
        if (done) return;
        done = true;
        reject(new Error("Délai dépassé en attendant " + expectedType + "."));
      }, timeoutMs || 25000);

      function handleMsg(msg) {
        if (done) return;
        if (msg.type === "cancel") {
          done = true;
          clearTimeout(timer);
          tx.cancelled = true;
          resolve({ cancelled: true });
          return;
        }
        if (msg.type === "error") {
          done = true;
          clearTimeout(timer);
          reject(new Error(msg.message || "Erreur distante."));
          return;
        }
        if (msg.type === expectedType) {
          done = true;
          clearTimeout(timer);
          resolve(msg);
          return;
        }
        // Pas le bon type : réarmer l'attente
        tx.controlWaiters.push({ resolve: handleMsg, reject: handleErr });
      }
      function handleErr(err) {
        if (done) return;
        done = true;
        clearTimeout(timer);
        reject(err);
      }
      tx.controlWaiters.push({ resolve: handleMsg, reject: handleErr });
      void self;
    });
  };

  NetDropP2PClient.prototype._failControlWaiters = function (tx, err) {
    while (tx.controlWaiters.length > 0) {
      tx.controlWaiters.shift().reject(err);
    }
  };

  NetDropP2PClient.prototype._runOutgoingTransfer = function (tx) {
    var self = this;
    var file = tx.file;
    var totalBytes = file.size;

    if (!this._wsConnected) {
      throw new Error("Serveur de signalisation non connecté.");
    }

    this._emit({
      type: "transfer_progress",
      transfer_id: tx.transferId,
      direction: "send",
      peer_id: tx.peerId,
      peer_name: tx.peerName,
      item_name: file.name,
      total_bytes: totalBytes,
      transferred_bytes: 0,
      progress: 0,
      speed_mbps: 0,
      eta_seconds: null,
      status: "connecting"
    });

    var pc = this._createPc();
    tx.pc = pc;
    var channel = pc.createDataChannel("netdrop", { ordered: true });
    channel.binaryType = "arraybuffer";
    channel.bufferedAmountLowThreshold = LOW_WATER_MARK;
    tx.channel = channel;

    var openPromise = new Promise(function (resolve, reject) {
      var timer = setTimeout(function () {
        reject(new Error("Délai dépassé lors de la négociation P2P."));
      }, 25000);
      channel.onopen = function () {
        clearTimeout(timer);
        resolve();
      };
      channel.onerror = function () {
        clearTimeout(timer);
        reject(new Error("Erreur du canal DataChannel WebRTC."));
      };
      channel.onclose = function () {
        clearTimeout(timer);
        self._failControlWaiters(tx, new Error("Canal WebRTC fermé."));
        reject(new Error("Canal WebRTC fermé."));
      };
    });

    channel.onmessage = function (ev) {
      if (typeof ev.data !== "string") return;
      try {
        self._pushControl(tx, JSON.parse(ev.data));
      } catch (_err) {
        // ignore
      }
    };

    pc.onicecandidate = function (ev) {
      if (ev.candidate && ev.candidate.candidate) {
        self._sendSignaling({
          type: "ice_candidate",
          to: tx.peerId,
          transfer_id: tx.transferId,
          payload: {
            candidate: stripCandidatePrefix(ev.candidate.candidate),
            sdpMid: ev.candidate.sdpMid,
            sdpMLineIndex: ev.candidate.sdpMLineIndex
          }
        });
      }
    };

    var answerPromise = new Promise(function (resolve, reject) {
      var timer = setTimeout(function () {
        reject(new Error("Le PC distant ne répond pas."));
      }, 25000);
      tx.onAnswer = function (msg) {
        clearTimeout(timer);
        tx.onAnswer = null;
        if (msg.error) {
          reject(new Error(msg.error));
        } else {
          resolve(msg);
        }
      };
    });

    return pc
      .createOffer()
      .then(function (offer) {
        return pc.setLocalDescription(offer);
      })
      .then(function () {
        return self._waitIceGathering(pc, ICE_GATHER_WAIT_MS);
      })
      .then(function () {
        if (tx.cancelled) return null;
        var sent = self._sendSignaling({
          type: "offer",
          to: tx.peerId,
          transfer_id: tx.transferId,
          payload: {
            sdp: pc.localDescription.sdp,
            type: pc.localDescription.type
          }
        });
        if (!sent) throw new Error("Impossible d'envoyer l'offre WebRTC.");
        return answerPromise;
      })
      .then(function (answerMsg) {
        if (!answerMsg || tx.cancelled) return null;
        var ans = answerMsg.payload || {};
        return pc
          .setRemoteDescription({ sdp: ans.sdp, type: ans.type })
          .then(function () {
            self._flushPendingCandidates(pc, tx.pendingCandidates);
            return openPromise;
          });
      })
      .then(function () {
        if (tx.cancelled) return null;
        var manifest = {
          is_folder: false,
          root_name: file.name,
          total_bytes: totalBytes,
          file_count: 1,
          files: [{ index: 0, rel_path: file.name, size: totalBytes }]
        };
        channel.send(
          JSON.stringify({
            type: "transfer_init",
            transfer_id: tx.transferId,
            sender_id: self.deviceId,
            sender_name: self.deviceName,
            manifest: manifest
          })
        );
        return self._waitControl(tx, "transfer_ready", 25000);
      })
      .then(function (readyMsg) {
        if (!readyMsg || readyMsg.cancelled || tx.cancelled) return null;
        var resumeOffset = Number(readyMsg.resume_offset || 0);
        if (resumeOffset < 0 || resumeOffset > totalBytes) resumeOffset = 0;

        var sctpMax = pc.sctp && pc.sctp.maxMessageSize ? Number(pc.sctp.maxMessageSize) : CHUNK_SIZE;
        var maxMsgSize = Math.min(CHUNK_SIZE, sctpMax > 0 ? sctpMax : CHUNK_SIZE);
        var tracker = new SpeedTracker(totalBytes, resumeOffset);
        var hasher = new Sha256Ctor();

        self._emit({
          type: "transfer_progress",
          transfer_id: tx.transferId,
          direction: "send",
          peer_id: tx.peerId,
          peer_name: tx.peerName,
          item_name: file.name,
          total_bytes: totalBytes,
          transferred_bytes: resumeOffset,
          progress: totalBytes > 0 ? resumeOffset / totalBytes : 1,
          speed_mbps: 0,
          eta_seconds: null,
          status: "transferring"
        });

        channel.send(JSON.stringify({ type: "file_start", index: 0, offset: resumeOffset }));

        function waitBufferDrain() {
          if (channel.bufferedAmount <= HIGH_WATER_MARK) return Promise.resolve();
          return new Promise(function (resolve, reject) {
            function cleanup() {
              channel.removeEventListener("bufferedamountlow", onLow);
              clearInterval(poll);
            }
            function onLow() {
              if (channel.bufferedAmount <= LOW_WATER_MARK) {
                cleanup();
                resolve();
              }
            }
            var poll = setInterval(function () {
              if (tx.cancelled || channel.readyState !== "open") {
                cleanup();
                reject(new Error("Canal fermé pendant l'envoi."));
              } else if (channel.bufferedAmount <= LOW_WATER_MARK) {
                cleanup();
                resolve();
              }
            }, 40);
            channel.addEventListener("bufferedamountlow", onLow);
          });
        }

        function hashPrefix(offset) {
          var pos = 0;
          function step() {
            if (pos >= offset) return Promise.resolve();
            var end = Math.min(pos + CHUNK_SIZE, offset);
            return file
              .slice(pos, end)
              .arrayBuffer()
              .then(function (buf) {
                hasher.update(new Uint8Array(buf));
                pos = end;
                return step();
              });
          }
          return step();
        }

        var sentBytes = resumeOffset;
        function pump() {
          if (tx.cancelled) return Promise.resolve(false);
          if (channel.readyState !== "open") {
            return Promise.reject(new Error("Canal WebRTC coupé pendant l'envoi."));
          }
          if (sentBytes >= totalBytes) return Promise.resolve(true);
          var end = Math.min(sentBytes + maxMsgSize, totalBytes);
          return waitBufferDrain()
            .then(function () {
              return file.slice(sentBytes, end).arrayBuffer();
            })
            .then(function (buf) {
              if (tx.cancelled) return false;
              var u8 = new Uint8Array(buf);
              channel.send(buf);
              hasher.update(u8);
              sentBytes += u8.byteLength;
              var m = tracker.update(sentBytes, sentBytes === totalBytes);
              if (m) {
                self._emit({
                  type: "transfer_progress",
                  transfer_id: tx.transferId,
                  direction: "send",
                  peer_id: tx.peerId,
                  peer_name: tx.peerName,
                  item_name: file.name,
                  total_bytes: totalBytes,
                  transferred_bytes: sentBytes,
                  progress: totalBytes > 0 ? sentBytes / totalBytes : 1,
                  speed_mbps: m.speedMbps,
                  eta_seconds: m.etaSeconds,
                  status: "transferring"
                });
              }
              return pump();
            });
        }

        return hashPrefix(resumeOffset)
          .then(pump)
          .then(function (completed) {
            if (!completed || tx.cancelled) return null;
            channel.send(JSON.stringify({ type: "file_end", index: 0, sha256: hasher.hex() }));
            return self._waitControl(tx, "file_ack", 30000);
          })
          .then(function (ack) {
            if (!ack || ack.cancelled || tx.cancelled) return null;
            if (!ack.ok) {
              throw new Error(ack.error || "Échec de vérification SHA-256 côté destinataire.");
            }
            return self._waitControl(tx, "transfer_done", 30000);
          })
          .then(function (doneMsg) {
            if (!doneMsg || doneMsg.cancelled || tx.cancelled) return;
            if (!doneMsg.ok) {
              throw new Error(doneMsg.error || "Échec de finalisation côté destinataire.");
            }
            self._emit({
              type: "transfer_progress",
              transfer_id: tx.transferId,
              direction: "send",
              peer_id: tx.peerId,
              peer_name: tx.peerName,
              item_name: file.name,
              total_bytes: totalBytes,
              transferred_bytes: totalBytes,
              progress: 1,
              speed_mbps: 0,
              eta_seconds: 0,
              status: "completed"
            });
            self._emit({
              type: "transfer_completed",
              transfer_id: tx.transferId,
              direction: "send",
              peer_id: tx.peerId,
              peer_name: tx.peerName,
              item_name: file.name,
              total_bytes: totalBytes
            });
          });
      });
  };

  NetDropP2PClient.prototype.cancelTransfer = function (transferId, notifyPeer) {
    var shouldNotify = notifyPeer !== false;
    var tx = this._outgoing.get(transferId);
    if (tx) {
      tx.cancelled = true;
      if (tx.onAnswer) tx.onAnswer({ error: "Annulé" });
      this._failControlWaiters(tx, new Error("Annulé"));
      if (shouldNotify) {
        this._sendSignaling({ type: "cancel", to: tx.peerId, transfer_id: transferId });
        if (tx.channel && tx.channel.readyState === "open") {
          try {
            tx.channel.send(JSON.stringify({ type: "cancel" }));
          } catch (_err) {
            // ignore
          }
        }
      }
      this._closePc(tx.pc);
      this._outgoing.delete(transferId);
      this._emit({
        type: "transfer_progress",
        transfer_id: transferId,
        direction: "send",
        peer_id: tx.peerId,
        peer_name: tx.peerName,
        item_name: tx.file.name,
        total_bytes: tx.file.size,
        transferred_bytes: 0,
        progress: 0,
        speed_mbps: 0,
        eta_seconds: null,
        status: "cancelled"
      });
      return;
    }

    var inc = this._incoming.get(transferId);
    if (inc) {
      inc.cancelled = true;
      if (shouldNotify) {
        this._sendSignaling({ type: "cancel", to: inc.peerId, transfer_id: transferId });
      }
      if (inc.sink) inc.sink.close(true).catch(function () {});
      this._closePc(inc.pc);
      this._incoming.delete(transferId);
      this._emit({
        type: "transfer_progress",
        transfer_id: transferId,
        direction: "receive",
        peer_id: inc.peerId,
        peer_name: inc.peerName,
        item_name: (inc.manifest && inc.manifest.root_name) || "Fichier",
        total_bytes: (inc.manifest && inc.manifest.total_bytes) || 0,
        transferred_bytes: inc.completedBytes + inc.currentWritten,
        progress: 0,
        speed_mbps: 0,
        eta_seconds: null,
        status: "cancelled"
      });
    }
  };

  NetDropP2PClient.prototype._handleRemoteCancel = function (transferId) {
    this.cancelTransfer(transferId, false);
  };

  // ------------------------------------------------------------------
  // Réception P2P (compatible PC Windows/macOS -> Android)
  // ------------------------------------------------------------------

  NetDropP2PClient.prototype._handleIncomingOffer = function (msg) {
    var transferId = String(msg.transfer_id || "");
    if (!transferId || transferId.indexOf("fs:") === 0) return;
    var senderId = String(msg.from || "");
    var senderName = this._peerNames.get(senderId) || String(msg.from_name || senderId);
    var payload = msg.payload || {};
    if (!senderId || !payload.sdp) return;

    var oldInc = this._incoming.get(transferId);
    if (oldInc) {
      this._closePc(oldInc.pc);
      if (oldInc.sink) oldInc.sink.close(true).catch(function () {});
    }

    var pc = this._createPc();
    var inc = {
      transferId: transferId,
      peerId: senderId,
      peerName: senderName,
      pc: pc,
      channel: null,
      pendingCandidates: [],
      manifest: null,
      completedIndices: new Set(),
      completedBytes: 0,
      currentIndex: null,
      currentExpected: 0,
      currentWritten: 0,
      currentName: "",
      currentMime: "application/octet-stream",
      hasher: null,
      sink: null,
      writeChain: Promise.resolve(),
      tracker: null,
      cancelled: false,
      done: false
    };
    this._incoming.set(transferId, inc);

    var self = this;
    pc.onicecandidate = function (ev) {
      if (ev.candidate && ev.candidate.candidate) {
        self._sendSignaling({
          type: "ice_candidate",
          to: senderId,
          transfer_id: transferId,
          payload: {
            candidate: stripCandidatePrefix(ev.candidate.candidate),
            sdpMid: ev.candidate.sdpMid,
            sdpMLineIndex: ev.candidate.sdpMLineIndex
          }
        });
      }
    };

    pc.ondatachannel = function (ev) {
      var channel = ev.channel;
      channel.binaryType = "arraybuffer";
      inc.channel = channel;

      channel.onmessage = function (mev) {
        self._handleIncomingData(inc, channel, mev.data);
      };

      channel.onclose = function () {
        if (!inc.done && !inc.cancelled && self._incoming.get(transferId) === inc) {
          if (inc.sink) inc.sink.close(true).catch(function () {});
          self._incoming.delete(transferId);
        }
      };
    };

    pc.setRemoteDescription({ sdp: payload.sdp, type: payload.type })
      .then(function () {
        self._flushPendingCandidates(pc, inc.pendingCandidates);
        return pc.createAnswer();
      })
      .then(function (answer) {
        return pc.setLocalDescription(answer);
      })
      .then(function () {
        return self._waitIceGathering(pc, ICE_GATHER_WAIT_MS);
      })
      .then(function () {
        self._sendSignaling({
          type: "answer",
          to: senderId,
          transfer_id: transferId,
          payload: {
            sdp: pc.localDescription.sdp,
            type: pc.localDescription.type
          }
        });
      })
      .catch(function () {
        self._closePc(pc);
        self._incoming.delete(transferId);
      });
  };

  NetDropP2PClient.prototype._safeDcSend = function (channel, obj) {
    try {
      if (channel && channel.readyState === "open") {
        channel.send(JSON.stringify(obj));
      }
    } catch (_err) {
      // ignore
    }
  };

  NetDropP2PClient.prototype._handleIncomingData = function (inc, channel, data) {
    if (inc.cancelled) return;
    var self = this;

    if (typeof data !== "string") {
      var u8 = data instanceof ArrayBuffer ? new Uint8Array(data) : new Uint8Array(data.buffer || data);
      inc.writeChain = inc.writeChain.then(function () {
        if (inc.cancelled || !inc.sink || !inc.hasher) return;
        inc.hasher.update(u8);
        inc.currentWritten += u8.byteLength;
        return inc.sink.write(u8).then(function () {
          if (!inc.tracker || !inc.manifest) return;
          var totalRec = inc.completedBytes + inc.currentWritten;
          var m = inc.tracker.update(totalRec, false);
          if (m) {
            var totalBytes = Number(inc.manifest.total_bytes || 0);
            self._emit({
              type: "transfer_progress",
              transfer_id: inc.transferId,
              direction: "receive",
              peer_id: inc.peerId,
              peer_name: inc.peerName,
              item_name: inc.manifest.root_name,
              total_bytes: totalBytes,
              transferred_bytes: totalRec,
              progress: totalBytes > 0 ? totalRec / totalBytes : 1,
              speed_mbps: m.speedMbps,
              eta_seconds: m.etaSeconds,
              status: "transferring"
            });
          }
        });
      });
      return;
    }

    var msg;
    try {
      msg = JSON.parse(data);
    } catch (_err) {
      return;
    }

    if (msg.type === "cancel") {
      this.cancelTransfer(inc.transferId, false);
      return;
    }

    if (msg.type === "transfer_init") {
      inc.manifest = msg.manifest || { files: [], total_bytes: 0, root_name: "Fichier" };
      inc.tracker = new SpeedTracker(Number(inc.manifest.total_bytes || 0), 0);
      this._emit({
        type: "transfer_progress",
        transfer_id: inc.transferId,
        direction: "receive",
        peer_id: inc.peerId,
        peer_name: inc.peerName,
        item_name: inc.manifest.root_name || "Fichier",
        total_bytes: Number(inc.manifest.total_bytes || 0),
        transferred_bytes: 0,
        progress: 0,
        speed_mbps: 0,
        eta_seconds: null,
        status: "transferring"
      });
      this._safeDcSend(channel, {
        type: "transfer_ready",
        transfer_id: inc.transferId,
        resume_file_index: 0,
        resume_offset: 0
      });
      return;
    }

    if (msg.type === "file_start" && inc.manifest) {
      var idx = Number(msg.index || 0);
      var files = inc.manifest.files || [];
      var fileInfo = files.find(function (f) { return Number(f.index) === idx; });
      if (!fileInfo) return;
      var baseName = sanitizeFileName(String(fileInfo.rel_path || "fichier").split(/[\\/]/).pop());
      var mime = guessMimeType(baseName);
      inc.currentIndex = idx;
      inc.currentExpected = Number(fileInfo.size || 0);
      inc.currentWritten = 0;
      inc.currentName = baseName;
      inc.currentMime = mime;
      inc.hasher = new Sha256Ctor();
      inc.sink = createReceiveSink(inc.transferId + "_" + idx, baseName, mime);
      inc.writeChain = inc.writeChain.then(function () {
        return inc.sink.open();
      });
      return;
    }

    if (msg.type === "file_end" && inc.manifest) {
      var endIdx = Number(msg.index != null ? msg.index : -1);
      var expectedSha = String(msg.sha256 || "").toLowerCase();
      inc.writeChain = inc.writeChain
        .then(function () {
          if (inc.cancelled) return;
          if (inc.currentIndex !== endIdx || !inc.hasher || !inc.sink) {
            self._safeDcSend(channel, {
              type: "file_ack",
              index: endIdx,
              ok: false,
              error: "État de fichier incohérent."
            });
            return;
          }
          var computedSha = inc.hasher.hex().toLowerCase();
          if (computedSha !== expectedSha) {
            var badSink = inc.sink;
            inc.sink = null;
            return badSink.close(true).then(function () {
              self._safeDcSend(channel, {
                type: "file_ack",
                index: endIdx,
                ok: false,
                error: "Empreinte SHA-256 invalide."
              });
              self._emit({
                type: "transfer_progress",
                transfer_id: inc.transferId,
                direction: "receive",
                peer_id: inc.peerId,
                peer_name: inc.peerName,
                item_name: inc.currentName || inc.manifest.root_name,
                total_bytes: Number(inc.manifest.total_bytes || 0),
                transferred_bytes: inc.completedBytes,
                progress: 0,
                speed_mbps: 0,
                eta_seconds: null,
                status: "failed",
                error: "Vérification SHA-256 échouée."
              });
            });
          }

          var okSink = inc.sink;
          var savedName = inc.currentName;
          var savedSize = inc.currentExpected;
          var savedMime = inc.currentMime;
          inc.sink = null;

          return okSink.close(false).then(function (savedMeta) {
            inc.completedIndices.add(endIdx);
            inc.completedBytes += savedSize;
            inc.currentWritten = 0;
            inc.currentIndex = null;
            inc.hasher = null;

            self._safeDcSend(channel, { type: "file_ack", index: endIdx, ok: true });
            self._emit({
              type: "file_received",
              transfer_id: inc.transferId,
              peer_id: inc.peerId,
              peer_name: inc.peerName,
              file_name: savedName,
              size: savedSize,
              mime_type: savedMime,
              sha256: computedSha,
              saved_path: savedMeta.savedPath || savedName,
              content_uri: savedMeta.contentUri || "",
              blob_url: savedMeta.blobUrl || "",
              timestamp: Date.now()
            });

            var allDone = (inc.manifest.files || []).every(function (f) {
              return inc.completedIndices.has(Number(f.index));
            });
            if (allDone) {
              inc.done = true;
              var totalBytes = Number(inc.manifest.total_bytes || 0);
              self._safeDcSend(channel, {
                type: "transfer_done",
                transfer_id: inc.transferId,
                ok: true,
                saved_path: savedMeta.savedPath || savedName
              });
              self._emit({
                type: "transfer_progress",
                transfer_id: inc.transferId,
                direction: "receive",
                peer_id: inc.peerId,
                peer_name: inc.peerName,
                item_name: inc.manifest.root_name || savedName,
                total_bytes: totalBytes,
                transferred_bytes: totalBytes,
                progress: 1,
                speed_mbps: 0,
                eta_seconds: 0,
                status: "completed",
                saved_path: savedMeta.savedPath || savedName
              });
              self._emit({
                type: "transfer_completed",
                transfer_id: inc.transferId,
                direction: "receive",
                peer_id: inc.peerId,
                peer_name: inc.peerName,
                item_name: inc.manifest.root_name || savedName,
                total_bytes: totalBytes,
                saved_path: savedMeta.savedPath || savedName
              });
              setTimeout(function () {
                self._closePc(inc.pc);
                self._incoming.delete(inc.transferId);
              }, 250);
            }
          });
        })
        .catch(function (err) {
          self._safeDcSend(channel, {
            type: "transfer_done",
            transfer_id: inc.transferId,
            ok: false,
            error: String((err && err.message) || err || "Erreur d'écriture.")
          });
        });
    }
  };

  if (typeof root !== "undefined") {
    root.NetDropP2PClient = NetDropP2PClient;
    root.NetDropProtocol = {
      DEFAULT_SIGNALING_URL: DEFAULT_SIGNALING_URL,
      DEFAULT_STUN_SERVERS: DEFAULT_STUN_SERVERS,
      CHUNK_SIZE: CHUNK_SIZE,
      stripCandidatePrefix: stripCandidatePrefix,
      ensureCandidatePrefix: ensureCandidatePrefix,
      guessMimeType: guessMimeType
    };
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      NetDropP2PClient: NetDropP2PClient,
      DEFAULT_SIGNALING_URL: DEFAULT_SIGNALING_URL,
      DEFAULT_STUN_SERVERS: DEFAULT_STUN_SERVERS,
      CHUNK_SIZE: CHUNK_SIZE,
      stripCandidatePrefix: stripCandidatePrefix,
      ensureCandidatePrefix: ensureCandidatePrefix
    };
  }
})(typeof window !== "undefined" ? window : globalThis);
