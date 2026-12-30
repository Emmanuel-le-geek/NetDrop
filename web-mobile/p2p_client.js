/* NetDrop — Moteur client WebRTC P2P (100% compatible signaling_server.py & p2p_engine.py) */
(function (root) {
  "use strict";

  var _INTERNAL_SIGNALING_URL = "wss://netdrop-signaling.onrender.com";
  var DEFAULT_STUN_SERVERS = [
    "stun:stun.l.google.com:19302",
    "stun:stun1.l.google.com:19302",
    "stun:stun.cloudflare.com:3478"
  ];
  var CHUNK_SIZE = 64 * 1024;               // 64 Ko max (selon sctp.maxMessageSize)
  var DEFAULT_MOBILE_CHUNK_SIZE = 32 * 1024;// 32 Ko par défaut si limite SCTP inconnue
  var SAFE_FALLBACK_CHUNK_SIZE = 16 * 1024; // 16 Ko en repli automatique si erreur SCTP
  var HIGH_WATER_MARK = 2 * 1024 * 1024;    // 2 Mo (pipelining continu)
  var LOW_WATER_MARK = 512 * 1024;          // 512 Ko (seuil bufferedamountlow)
  var READ_BUFFER_SIZE = 1024 * 1024;       // 1 Mo par lecture fichier
  var NATIVE_WRITE_BATCH = 512 * 1024;      // 512 Ko par lot disque/JNI/Worker
  var PROGRESS_THROTTLE_MS = 200;           // 200 ms entre rafraîchissements UI
  var SIGNALING_PING_INTERVAL_MS = 15000;
  var SIGNALING_PONG_TIMEOUT_MS = 6000;
  var SIGNALING_CONNECT_TIMEOUT_MS = 20000;
  var SIGNALING_BACKOFF_BASE_MS = 1000;
  var SIGNALING_BACKOFF_MAX_MS = 8000;

  function computeReconnectDelayMs(attemptIndex) {
    var idx = Math.max(0, Math.floor(Number(attemptIndex || 0)));
    return Math.min(SIGNALING_BACKOFF_MAX_MS, SIGNALING_BACKOFF_BASE_MS * Math.pow(2, idx));
  }

  function deriveHealthUrlFromSignaling(wsUrl) {
    try {
      var raw = String(wsUrl || "").trim();
      if (!raw) return "";
      var httpUrl = raw.replace(/^wss:\/\//i, "https://").replace(/^ws:\/\//i, "http://");
      var u = new URL(httpUrl);
      return u.origin + "/health";
    } catch (_e) {
      return "";
    }
  }
  var ICE_GATHER_WAIT_MS = 4000;
  var ICE_SRFLX_GRACE_MS = 500;

  var Sha256Ctor =
    (typeof root !== "undefined" && root.StreamingSha256) ||
    (typeof require !== "undefined" ? require("./sha256.js").StreamingSha256 : null);

  function selectChunkSize(pc, fallbackSafe) {
    if (fallbackSafe) return SAFE_FALLBACK_CHUNK_SIZE;
    var sctpMax = pc && pc.sctp && pc.sctp.maxMessageSize ? Number(pc.sctp.maxMessageSize) : 0;
    if (sctpMax >= CHUNK_SIZE) return CHUNK_SIZE;
    if (sctpMax >= DEFAULT_MOBILE_CHUNK_SIZE) return DEFAULT_MOBILE_CHUNK_SIZE;
    if (sctpMax > 0) return Math.min(DEFAULT_MOBILE_CHUNK_SIZE, sctpMax);
    return DEFAULT_MOBILE_CHUNK_SIZE;
  }

  // Web Worker SHA-256 partagé (offload CPU hors thread principal) + repli crypto.subtle / JS pur
  var _shaWorker = null;
  var _shaWorkerDisabled = false;
  var _shaWorkerSeq = 0;
  var _shaWorkerPending = new Map();

  function getShaWorker() {
    if (_shaWorkerDisabled || typeof Worker === "undefined") return null;
    if (_shaWorker) return _shaWorker;
    try {
      var w = new Worker("sha256_worker.js");
      w.onmessage = function (ev) {
        var msg = ev.data || {};
        var waiter = _shaWorkerPending.get(msg.id);
        if (!waiter) return;
        _shaWorkerPending.delete(msg.id);
        if (msg.ok) waiter.resolve(msg.hex);
        else waiter.reject(new Error(msg.error || "Erreur SHA-256 Worker"));
      };
      w.onerror = function () {
        _shaWorkerDisabled = true;
        _shaWorkerPending.forEach(function (waiter) {
          waiter.reject(new Error("Web Worker SHA-256 indisponible"));
        });
        _shaWorkerPending.clear();
        try { w.terminate(); } catch (_e) {}
        _shaWorker = null;
      };
      _shaWorker = w;
      return w;
    } catch (_err) {
      _shaWorkerDisabled = true;
      return null;
    }
  }

  function cloneToOwnedArrayBuffer(uint8) {
    var out = new Uint8Array(uint8.byteLength);
    out.set(uint8);
    return out.buffer;
  }

  function bytesToHex(buffer) {
    var u8 = new Uint8Array(buffer);
    var hex = "";
    for (var i = 0; i < u8.length; i++) {
      hex += ("0" + u8[i].toString(16)).slice(-2);
    }
    return hex;
  }

  function createAsyncHasher(expectedSize) {
    var worker = getShaWorker();
    if (worker) {
      var wid = "h_" + (++_shaWorkerSeq);
      var localFallback = null;
      var sentToWorker = false;
      try {
        worker.postMessage({ cmd: "init", id: wid });
        sentToWorker = true;
      } catch (_err) {
        _shaWorkerDisabled = true;
      }
      if (sentToWorker) {
        return {
          mode: "worker",
          update: function (uint8) {
            if (!uint8 || !uint8.byteLength) return;
            if (localFallback) {
              localFallback.update(uint8);
              return;
            }
            if (_shaWorkerDisabled || !_shaWorker) {
              // Worker tombé en cours de route : impossible de récupérer les blocs déjà envoyés
              return;
            }
            try {
              var ab = cloneToOwnedArrayBuffer(uint8);
              _shaWorker.postMessage({ cmd: "update", id: wid, buf: ab }, [ab]);
            } catch (_err) {
              _shaWorkerDisabled = true;
            }
          },
          digest: function () {
            if (localFallback) return Promise.resolve(localFallback.hex());
            if (_shaWorkerDisabled || !_shaWorker) {
              return Promise.reject(new Error("Web Worker SHA-256 arrêté pendant le transfert."));
            }
            return new Promise(function (resolve, reject) {
              _shaWorkerPending.set(wid, { resolve: resolve, reject: reject });
              try {
                _shaWorker.postMessage({ cmd: "digest", id: wid });
              } catch (err) {
                _shaWorkerPending.delete(wid);
                reject(err);
              }
            });
          },
          dispose: function () {
            _shaWorkerPending.delete(wid);
            if (_shaWorker && !_shaWorkerDisabled) {
              try { _shaWorker.postMessage({ cmd: "dispose", id: wid }); } catch (_e) {}
            }
          }
        };
      }
    }

    // Repli crypto.subtle (HTTPS) pour fichiers <= 32 Mo si Worker indisponible
    var hasSubtle =
      typeof crypto !== "undefined" &&
      crypto.subtle &&
      typeof crypto.subtle.digest === "function" &&
      Number(expectedSize || 0) <= 32 * 1024 * 1024;
    if (hasSubtle && typeof root !== "undefined" && typeof Worker === "undefined" && typeof process === "undefined") {
      var subtleParts = [];
      var subtleLen = 0;
      return {
        mode: "subtle",
        update: function (uint8) {
          if (!uint8 || !uint8.byteLength) return;
          var copy = new Uint8Array(uint8.byteLength);
          copy.set(uint8);
          subtleParts.push(copy);
          subtleLen += copy.byteLength;
        },
        digest: function () {
          var merged = new Uint8Array(subtleLen);
          var off = 0;
          for (var i = 0; i < subtleParts.length; i++) {
            merged.set(subtleParts[i], off);
            off += subtleParts[i].byteLength;
          }
          subtleParts = [];
          return crypto.subtle.digest("SHA-256", merged).then(bytesToHex);
        },
        dispose: function () {
          subtleParts = [];
          subtleLen = 0;
        }
      };
    }

    var syncHasher = new Sha256Ctor();
    return {
      mode: "js",
      update: function (uint8) {
        if (uint8 && uint8.byteLength) syncHasher.update(uint8);
      },
      digest: function () {
        return Promise.resolve(syncHasher.hex());
      },
      dispose: function () {}
    };
  }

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
    return String(candidateStr || "").replace(/^candidate:\s*/i, "").trim();
  }

  function ensureCandidatePrefix(candidateStr) {
    var trimmed = String(candidateStr || "").trim();
    if (!trimmed) return "";
    return /^candidate:/i.test(trimmed) ? trimmed : "candidate:" + trimmed;
  }

  function classifyCandidate(candidateStr) {
    var s = String(candidateStr || "");
    if (!s) return "empty";
    if (/\.local\b/i.test(s)) return "mDNS";
    var m = s.match(/\btyp\s+([a-z]+)/i);
    return m ? m[1].toLowerCase() : "unknown";
  }

  function extractCandidatesFromSdp(sdp) {
    var out = [];
    if (!sdp) return out;
    var lines = String(sdp).split(/\r?\n/);
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].trim();
      var m = line.match(/^a=candidate:(.+)$/i);
      if (m && m[1]) {
        out.push("candidate:" + m[1].trim());
      }
    }
    return out;
  }

  function recordRemoteCandidate(target, candidateStr) {
    if (!target || !candidateStr) return;
    var norm = ensureCandidatePrefix(candidateStr);
    if (!norm) return;
    if (!target.seenRemoteCands) target.seenRemoteCands = new Set();
    if (target.seenRemoteCands.has(norm)) return;
    target.seenRemoteCands.add(norm);
    target.remoteCandTypes.push(classifyCandidate(norm));
  }

  function recordRemoteCandidatesFromSdp(target, sdp) {
    var list = extractCandidatesFromSdp(sdp);
    for (var i = 0; i < list.length; i++) {
      recordRemoteCandidate(target, list[i]);
    }
    return list.length;
  }

  function readBlobAsArrayBuffer(blob) {
    if (blob && typeof blob.arrayBuffer === "function") {
      return blob.arrayBuffer();
    }
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () { resolve(reader.result); };
      reader.onerror = function () { reject(reader.error || new Error("Lecture Blob échouée")); };
      reader.readAsArrayBuffer(blob);
    });
  }

  function summarizeCandidateCounts(types) {
    if (!types || !types.length) return "aucun";
    var uniq = [];
    types.forEach(function (t) {
      if (uniq.indexOf(t) === -1) uniq.push(t);
    });
    return uniq.join(",") + " (" + types.length + ")";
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
    if (!force && now - this.lastEmit < PROGRESS_THROTTLE_MS) {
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

  function createBlobSink(safeName, mimeType) {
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
          return readBlobAsArrayBuffer(blob).then(function (buf) {
            var b64 = uint8ToBase64(new Uint8Array(buf));
            var relPath = "NetDrop/" + safeName;
            return fsPlugin
              .writeFile({ path: relPath, data: b64, directory: "DOCUMENTS", recursive: true })
              .then(function (r) {
                return { savedPath: "Documents/" + relPath, contentUri: r.uri || "", blobUrl: blobUrl, blob: blob };
              })
              .catch(function () {
                return { savedPath: safeName, contentUri: "", blobUrl: blobUrl, blob: blob };
              });
          });
        }
        return Promise.resolve({ savedPath: safeName, contentUri: "", blobUrl: blobUrl, blob: blob });
      }
    };
  }

  function inspectSelectedIcePair(pc) {
    var empty = {
      pairType: "unknown",
      localType: "unknown",
      remoteType: "unknown",
      localAddr: "",
      remoteAddr: "",
      rttMs: null
    };
    if (!pc || typeof pc.getStats !== "function") {
      return Promise.resolve(empty);
    }
    return pc
      .getStats()
      .then(function (stats) {
        var pair = null;
        var byId = {};
        stats.forEach(function (report) {
          byId[report.id] = report;
          if (report.type === "transport" && report.selectedCandidatePairId) {
            pair = stats.get ? stats.get(report.selectedCandidatePairId) : byId[report.selectedCandidatePairId];
          }
        });
        if (!pair) {
          stats.forEach(function (report) {
            if (report.type === "candidate-pair" && (report.selected || (report.nominated && report.state === "succeeded"))) {
              if (!pair || report.selected) pair = report;
            }
          });
        }
        if (!pair) {
          stats.forEach(function (report) {
            if (!pair && report.type === "candidate-pair" && report.state === "succeeded") {
              pair = report;
            }
          });
        }
        if (!pair) return empty;
        var lc = byId[pair.localCandidateId] || null;
        var rc = byId[pair.remoteCandidateId] || null;
        var lt = (lc && lc.candidateType) || "unknown";
        var rt = (rc && rc.candidateType) || "unknown";
        var la = lc ? ((lc.address || lc.ip || "") + ":" + (lc.port || "")) : "";
        var ra = rc ? ((rc.address || rc.ip || "") + ":" + (rc.port || "")) : "";
        var rttMs = pair.currentRoundTripTime != null ? Math.round(pair.currentRoundTripTime * 10000) / 10 : null;
        return {
          pairType: lt + " <-> " + rt,
          localType: lt,
          remoteType: rt,
          localAddr: la,
          remoteAddr: ra,
          rttMs: rttMs
        };
      })
      .catch(function () {
        return empty;
      });
  }

  function formatDataChannelError(ev, channel, transferred, total, iceState) {
    var err = ev && ev.error ? ev.error : null;
    var parts = [];
    if (err && err.message) parts.push("msg=" + err.message);
    if (err && err.errorDetail) parts.push("detail=" + err.errorDetail);
    if (err && err.sctpCauseCode != null) parts.push("sctpCause=" + err.sctpCauseCode);
    if (!parts.length && ev && ev.message) parts.push("msg=" + ev.message);
    parts.push("buf=" + (channel ? channel.bufferedAmount : "?"));
    parts.push("bytes=" + (transferred || 0) + "/" + (total || 0));
    parts.push("ice=" + (iceState || "?"));
    return parts.join(", ");
  }

  function yieldToEventLoop() {
    return new Promise(function (resolve) {
      setTimeout(resolve, 0);
    });
  }

  function createReceiveSink(transferId, fileName, mimeType, logFn) {
    var safeName = sanitizeFileName(fileName);
    var nativePlugin = getNativeStoragePlugin();
    if (!nativePlugin) {
      return createBlobSink(safeName, mimeType);
    }

    var handleId = null;
    var savedPath = "";
    var contentUri = "";
    var storageTier = "native";
    var fallback = null;
    var batchParts = [];
    var batchBytes = 0;

    function flushBatch() {
      if (!batchBytes || !handleId) return Promise.resolve();
      var merged = new Uint8Array(batchBytes);
      var off = 0;
      for (var i = 0; i < batchParts.length; i++) {
        merged.set(batchParts[i], off);
        off += batchParts[i].byteLength;
      }
      batchParts = [];
      batchBytes = 0;
      var b64 = uint8ToBase64(merged);
      return nativePlugin.appendChunk({ handleId: handleId, base64: b64 });
    }

    return {
      mode: "native",
      open: function () {
        return nativePlugin
          .openFile({ transferId: transferId, fileName: safeName, mimeType: mimeType })
          .then(function (res) {
            handleId = res.handleId;
            savedPath = res.savedPath || "";
            contentUri = res.contentUri || "";
            storageTier = res.storageTier || "mediastore";
            if (typeof logFn === "function") {
              logFn("info", "Stockage streaming ouvert (" + storageTier + ") : " + savedPath);
            }
          })
          .catch(function (err) {
            if (typeof logFn === "function") {
              logFn("warn", "Stockage natif indisponible (" + String((err && err.message) || err) + "), repli vers Documents/Blob.");
            }
            fallback = createBlobSink(safeName, mimeType);
            return fallback.open();
          });
      },
      write: function (uint8) {
        if (fallback) return fallback.write(uint8);
        if (batchBytes === 0 && uint8.byteLength >= NATIVE_WRITE_BATCH && handleId) {
          var directB64 = uint8ToBase64(uint8);
          return nativePlugin.appendChunk({ handleId: handleId, base64: directB64 });
        }
        var copy = new Uint8Array(uint8.byteLength);
        copy.set(uint8);
        batchParts.push(copy);
        batchBytes += copy.byteLength;
        if (batchBytes >= NATIVE_WRITE_BATCH) {
          return flushBatch();
        }
        return Promise.resolve();
      },
      close: function (abort) {
        if (fallback) return fallback.close(abort);
        if (!handleId) {
          batchParts = [];
          batchBytes = 0;
          return Promise.resolve({ savedPath: savedPath, contentUri: contentUri, blobUrl: "", storageTier: storageTier });
        }
        var preFlush = abort ? Promise.resolve() : flushBatch();
        var id = handleId;
        handleId = null;
        batchParts = [];
        batchBytes = 0;
        return preFlush
          .then(function () {
            return nativePlugin.closeFile({ handleId: id, abort: !!abort });
          })
          .then(function (res) {
            return {
              savedPath: (res && res.savedPath) || savedPath,
              contentUri: (res && res.contentUri) || contentUri,
              storageTier: (res && res.storageTier) || storageTier,
              blobUrl: ""
            };
          });
      }
    };
  }

  function NetDropP2PClient(options) {
    this.deviceId = options.deviceId;
    this.deviceName = options.deviceName || this.deviceId;
    this.deviceType = options.deviceType || "mobile";
    this.appVersion = options.appVersion || "";
    this.signalingUrl = options.signalingUrl || _INTERNAL_SIGNALING_URL;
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
    this._pongTimer = null;
    this._connectTimer = null;
    this._backoffMs = SIGNALING_BACKOFF_BASE_MS;
    this._reconnectAttempt = 0;
    this._consecutiveFailures = 0;
    this._healthWakeInFlight = false;
    this._reconnecting = false;
    this._networkBound = false;
    this._onWindowOnline = null;
    this._onVisibilityChange = null;
    this._onConnectionChange = null;

    this._peerOnline = new Map();
    this._peerNames = new Map();
    this._outgoing = new Map();       // transferId -> tx
    this._incoming = new Map();       // transferId -> inc
    this._earlyIce = new Map();       // transferId -> candidate payloads received before offer
    this._peerQueues = new Map();     // peerId -> tx[]
    this._peerWorking = new Set();    // peerIds currently sending
    this._wakeLock = null;
    this._wakeActive = false;
  }

  NetDropP2PClient.prototype._syncWakeLock = function () {
    var shouldHold = this._outgoing.size > 0 || this._incoming.size > 0;
    if (shouldHold === this._wakeActive) return;
    this._wakeActive = shouldHold;
    var self = this;

    // 1. Flag natif Android FLAG_KEEP_SCREEN_ON
    var nativePlugin = getNativeStoragePlugin();
    if (nativePlugin && nativePlugin.setKeepScreenOn) {
      nativePlugin.setKeepScreenOn({ enabled: shouldHold }).catch(function () {});
    }

    // 2. API Web WakeLock si disponible
    if (typeof navigator !== "undefined" && navigator.wakeLock && navigator.wakeLock.request) {
      if (shouldHold) {
        navigator.wakeLock
          .request("screen")
          .then(function (sentinel) {
            if (!self._wakeActive) {
              sentinel.release().catch(function () {});
            } else {
              self._wakeLock = sentinel;
            }
          })
          .catch(function () {});
      } else if (self._wakeLock) {
        var s = self._wakeLock;
        self._wakeLock = null;
        s.release().catch(function () {});
      }
    }
  };

  NetDropP2PClient.prototype._emit = function (ev) {
    try {
      this.onEvent(ev);
    } catch (_err) {
      // ignore listener errors
    }
  };

  NetDropP2PClient.prototype._log = function (level, message) {
    this._emit({
      type: "diag_log",
      level: level || "info",
      message: String(message || ""),
      timestamp: Date.now()
    });
  };

  NetDropP2PClient.prototype._bindNetworkEvents = function () {
    if (this._networkBound) return;
    this._networkBound = true;
    var self = this;
    if (typeof root !== "undefined" && typeof root.addEventListener === "function") {
      this._onWindowOnline = function () {
        if (!self._stopped) self.forceReconnect("online");
      };
      root.addEventListener("online", this._onWindowOnline);
    }
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      this._onVisibilityChange = function () {
        if (!self._stopped && document.visibilityState === "visible" && !self._wsConnected) {
          self.forceReconnect("visibilitychange");
        }
      };
      document.addEventListener("visibilitychange", this._onVisibilityChange);
    }
    try {
      var navConn = typeof navigator !== "undefined" && navigator.connection;
      if (navConn && typeof navConn.addEventListener === "function") {
        this._onConnectionChange = function () {
          if (!self._stopped) self.forceReconnect("network_change");
        };
        navConn.addEventListener("change", this._onConnectionChange);
      }
    } catch (_e) {}
  };

  NetDropP2PClient.prototype._unbindNetworkEvents = function () {
    if (!this._networkBound) return;
    this._networkBound = false;
    if (typeof root !== "undefined" && typeof root.removeEventListener === "function" && this._onWindowOnline) {
      root.removeEventListener("online", this._onWindowOnline);
    }
    if (typeof document !== "undefined" && typeof document.removeEventListener === "function" && this._onVisibilityChange) {
      document.removeEventListener("visibilitychange", this._onVisibilityChange);
    }
    try {
      var navConn = typeof navigator !== "undefined" && navigator.connection;
      if (navConn && typeof navConn.removeEventListener === "function" && this._onConnectionChange) {
        navConn.removeEventListener("change", this._onConnectionChange);
      }
    } catch (_e) {}
    this._onWindowOnline = null;
    this._onVisibilityChange = null;
    this._onConnectionChange = null;
  };

  NetDropP2PClient.prototype._wakeServerHealth = function () {
    if (this._healthWakeInFlight || typeof fetch !== "function") return;
    var healthUrl = deriveHealthUrlFromSignaling(this.signalingUrl);
    if (!healthUrl) return;
    this._healthWakeInFlight = true;
    var self = this;
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { try { ctrl.abort(); } catch (_e) {} }, 6000) : null;
    fetch(healthUrl, {
      method: "GET",
      cache: "no-store",
      signal: ctrl ? ctrl.signal : undefined
    })
      .catch(function () {})
      .then(function () {
        if (timer) clearTimeout(timer);
        self._healthWakeInFlight = false;
      });
  };

  NetDropP2PClient.prototype.forceReconnect = function (reason) {
    if (this._stopped) return;
    this._clearTimers();
    this._backoffMs = SIGNALING_BACKOFF_BASE_MS;
    this._reconnectAttempt = 0;
    this._reconnecting = true;
    this._log("info", "Reconnexion immédiate (" + (reason || "force") + ")");
    var oldWs = this._ws;
    this._ws = null;
    this._wsConnected = false;
    if (oldWs) {
      try {
        oldWs.onopen = null;
        oldWs.onmessage = null;
        oldWs.onclose = null;
        oldWs.onerror = null;
        oldWs.close();
      } catch (_err) {}
    }
    this._connectSignaling();
  };

  NetDropP2PClient.prototype.start = function () {
    if (!this._stopped) return;
    this._stopped = false;
    this._bindNetworkEvents();
    this._log("info", "Démarrage client P2P (chunks=" + (CHUNK_SIZE / 1024) + " Ko, sha256=JS pur)");
    this._connectSignaling();
  };

  NetDropP2PClient.prototype.stop = function () {
    this._stopped = true;
    this._unbindNetworkEvents();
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
    this._earlyIce.clear();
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
    if (this._pongTimer) {
      clearTimeout(this._pongTimer);
      this._pongTimer = null;
    }
    if (this._connectTimer) {
      clearTimeout(this._connectTimer);
      this._connectTimer = null;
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

  NetDropP2PClient.prototype.scanNearbySignaling = function () {
    return this._sendSignaling({ type: "scan_nearby" });
  };

  NetDropP2PClient.prototype.createDropSession = function () {
    return this._sendSignaling({ type: "create_drop_session" });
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
      status: this._reconnecting ? "reconnecting" : "connecting"
    });

    var self = this;
    var ws;
    try {
      ws = new WebSocket(this.signalingUrl);
    } catch (err) {
      this._log("error", "Erreur création WebSocket : " + String((err && err.message) || err));
      this._scheduleReconnect();
      return;
    }
    this._ws = ws;
    this._connectTimer = setTimeout(function () {
      self._connectTimer = null;
      if (self._ws === ws && !self._wsConnected) {
        self._log("warn", "Délai de connexion relais dépassé (20 s), nouvelle tentative…");
        try {
          ws.onopen = null;
          ws.onmessage = null;
          ws.onclose = null;
          ws.onerror = null;
          ws.close();
        } catch (_e) {}
        self._ws = null;
        self._consecutiveFailures += 1;
        if (self._consecutiveFailures >= 2) self._wakeServerHealth();
        if (!self._stopped) self._scheduleReconnect();
      }
    }, SIGNALING_CONNECT_TIMEOUT_MS);

    ws.onopen = function () {
      if (self._ws !== ws) return;
      if (self._connectTimer) {
        clearTimeout(self._connectTimer);
        self._connectTimer = null;
      }
      self._wsConnected = true;
      self._backoffMs = SIGNALING_BACKOFF_BASE_MS;
      self._reconnectAttempt = 0;
      self._consecutiveFailures = 0;
      self._reconnecting = false;
      self._log("info", "Connexion au relais établie");
      self._sendSignaling({
        type: "register",
        peer_id: self.deviceId,
        name: self.deviceName,
        device_type: self.deviceType,
        version: self.appVersion || "",
        http_port: 0,
        peers: Array.from(self.watchedPeers).sort()
      });
      self._emit({ type: "signaling_status", status: "connected" });
      self._pingTimer = setInterval(function () {
        if (self._ws === ws && self._wsConnected) {
          if (self._pongTimer) {
            clearTimeout(self._pongTimer);
            self._pongTimer = null;
          }
          self._sendSignaling({ type: "ping" });
          self._pongTimer = setTimeout(function () {
            self._pongTimer = null;
            if (self._ws === ws && self._wsConnected) {
              self._log("warn", "Pong absent (6 s) — fermeture socket zombie et reconnexion");
              try { ws.close(); } catch (_e) {}
            }
          }, SIGNALING_PONG_TIMEOUT_MS);
        }
      }, SIGNALING_PING_INTERVAL_MS);
    };

    ws.onmessage = function (ev) {
      if (self._ws !== ws || typeof ev.data !== "string") return;
      if (self._pongTimer) {
        clearTimeout(self._pongTimer);
        self._pongTimer = null;
      }
      var msg;
      try {
        msg = JSON.parse(ev.data);
      } catch (_err) {
        return;
      }
      self._handleSignalingMessage(msg);
    };

    ws.onclose = function (ev) {
      if (self._ws !== ws) return;
      self._clearTimers();
      self._ws = null;
      self._wsConnected = false;
      self._consecutiveFailures += 1;
      self._peerOnline.forEach(function (_v, k) {
        self._peerOnline.set(k, false);
      });
      self._log("warn", "WebSocket fermé (code=" + ((ev && ev.code) || "?") + ")");
      self._emit({ type: "signaling_status", status: "disconnected" });
      self._emit({ type: "presence_reset" });
      if (self._consecutiveFailures >= 2) {
        self._wakeServerHealth();
      }
      if (!self._stopped) {
        self._scheduleReconnect();
      }
    };

    ws.onerror = function () {
      self._log("warn", "Erreur de connexion au relais");
    };
  };

  NetDropP2PClient.prototype._scheduleReconnect = function () {
    if (this._reconnectTimer) {
      clearTimeout(this._reconnectTimer);
      this._reconnectTimer = null;
    }
    var self = this;
    this._reconnecting = true;
    var delay = computeReconnectDelayMs(this._reconnectAttempt);
    this._backoffMs = delay;
    this._reconnectAttempt += 1;
    this._emit({ type: "signaling_status", status: "reconnecting" });
    this._reconnectTimer = setTimeout(function () {
      self._reconnectTimer = null;
      self._connectSignaling();
    }, delay);
  };

  NetDropP2PClient.prototype._handleSignalingMessage = function (msg) {
    var type = msg.type;
    if (type === "pong" || type === "registered") return;

    if (type === "nearby_peers") {
      this._emit({
        type: "nearby_peers",
        peers: Array.isArray(msg.peers) ? msg.peers : []
      });
      return;
    }

    if (type === "drop_session_created") {
      this._emit({
        type: "drop_session_created",
        session_id: String(msg.session_id || ""),
        url: String(msg.url || ""),
        expires_in: Number(msg.expires_in || 600),
        expires_at: Number(msg.expires_at || 0)
      });
      return;
    }

    if (type === "drop_peer_joined") {
      var joinedId = String(msg.peer_id || "");
      var joinedName = String(msg.name || joinedId);
      if (joinedId) {
        this._peerOnline.set(joinedId, true);
        this._peerNames.set(joinedId, joinedName);
      }
      this._emit({
        type: "drop_peer_joined",
        session_id: String(msg.session_id || ""),
        peer_id: joinedId,
        name: joinedName,
        device_type: String(msg.device_type || "mobile")
      });
      return;
    }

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

    if (type === "ice_candidate" || type === "ice-candidate" || type === "candidate") {
      var iceTid = String(msg.transfer_id || "");
      var payload = msg.payload != null ? msg.payload : (msg.candidate != null ? { candidate: msg.candidate } : {});
      var txIce = this._outgoing.get(iceTid);
      if (txIce) {
        if (payload && payload.candidate) {
          recordRemoteCandidate(txIce, payload.candidate);
        } else if (typeof payload === "string" && payload) {
          recordRemoteCandidate(txIce, payload);
        }
        this._addRemoteCandidate(txIce.pc, txIce.pendingCandidates, payload);
        return;
      }
      var incIce = this._incoming.get(iceTid);
      if (incIce) {
        if (payload && payload.candidate) {
          recordRemoteCandidate(incIce, payload.candidate);
        } else if (typeof payload === "string" && payload) {
          recordRemoteCandidate(incIce, payload);
        }
        this._addRemoteCandidate(incIce.pc, incIce.pendingCandidates, payload);
        return;
      }
      if (iceTid) {
        var earlyList = this._earlyIce.get(iceTid);
        if (!earlyList) {
          earlyList = [];
          this._earlyIce.set(iceTid, earlyList);
        }
        if (earlyList.length < 64) {
          earlyList.push(payload);
        }
      }
      return;
    }

    if (type === "cancel" || type === "transfer_cancel") {
      this._handleRemoteCancel(String(msg.transfer_id || ""));
      return;
    }

    if (type === "transfer_pause") {
      this._handleRemotePause(String(msg.transfer_id || ""));
      return;
    }

    if (type === "transfer_resume") {
      this._handleRemoteResume(String(msg.transfer_id || ""), msg);
      return;
    }

    if (type === "error") {
      var errTid = String(msg.transfer_id || "");
      this._log("error", "Erreur serveur [" + (msg.code || "?") + "] : " + (msg.message || ""));
      if (msg.code === "peer_offline") {
        var txErr = this._outgoing.get(errTid);
        if (txErr && txErr.onAnswer) {
          txErr.onAnswer({ error: msg.message || "Le PC distant est hors ligne." });
        }
      }
    }
  };

  NetDropP2PClient.prototype._createPc = function () {
    return new RTCPeerConnection({
      iceServers: this.stunServers.map(function (url) {
        return { urls: url };
      }),
      iceCandidatePoolSize: 2
    });
  };

  NetDropP2PClient.prototype._waitIceGathering = function (pc, timeoutMs, localCandTypes) {
    if (pc.iceGatheringState === "complete") return Promise.resolve();
    return new Promise(function (resolve) {
      var done = false;
      var srflxTimer = null;
      var checkTimer = null;
      function finish() {
        if (done) return;
        done = true;
        clearTimeout(timer);
        if (srflxTimer) clearTimeout(srflxTimer);
        if (checkTimer) clearInterval(checkTimer);
        pc.removeEventListener("icegatheringstatechange", onState);
        resolve();
      }
      function onState() {
        if (pc.iceGatheringState === "complete") finish();
      }
      var timer = setTimeout(finish, timeoutMs || ICE_GATHER_WAIT_MS);
      pc.addEventListener("icegatheringstatechange", onState);
      if (localCandTypes) {
        checkTimer = setInterval(function () {
          if (!srflxTimer && localCandTypes.indexOf("srflx") !== -1) {
            srflxTimer = setTimeout(finish, ICE_SRFLX_GRACE_MS);
          }
        }, 100);
      }
    });
  };

  NetDropP2PClient.prototype._addRemoteCandidate = function (pc, pendingList, payload) {
    // Ignorer proprement les candidats vides (end-of-candidates) pour éviter un échec ICE prématuré sur LAN/Wi-Fi.
    if (typeof payload === "string") {
      payload = { candidate: payload };
    }
    if (!payload || (payload.endOfCandidates && !payload.candidate)) {
      return;
    }
    var candStr = ensureCandidatePrefix(payload.candidate);
    if (!candStr) return;
    var init = {
      candidate: candStr,
      sdpMid: payload.sdpMid != null ? payload.sdpMid : "0",
      sdpMLineIndex: payload.sdpMLineIndex != null ? payload.sdpMLineIndex : 0
    };
    if (!pc || !pc.remoteDescription) {
      pendingList.push(init);
      return;
    }
    var self = this;
    var iceObj = typeof RTCIceCandidate !== "undefined" ? new RTCIceCandidate(init) : init;
    pc.addIceCandidate(iceObj).catch(function (err) {
      self._log("warn", "Candidat ICE distant ignoré : " + String((err && err.message) || err));
    });
  };

  NetDropP2PClient.prototype._flushPendingCandidates = function (pc, pendingList) {
    var self = this;
    while (pendingList.length > 0) {
      var init = pendingList.shift();
      var iceObj = typeof RTCIceCandidate !== "undefined" ? new RTCIceCandidate(init) : init;
      pc.addIceCandidate(iceObj).catch(function (err) {
        self._log("warn", "Candidat ICE différé ignoré : " + String((err && err.message) || err));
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
          localCandTypes: [],
          remoteCandTypes: [],
          seenRemoteCands: new Set(),
          sdpSent: false,
          sentBytes: 0,
          hashedBytes: 0,
          paused: false,
          pausedBy: "",
          resumeResolver: null,
          pendingResumeOffset: null,
          done: false,
          onAnswer: null,
          onIceFail: null,
          controlWaiters: [],
          controlQueue: []
        };
        transferIds.push(tid);
        self._outgoing.set(tid, tx);
        self._syncWakeLock();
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
          var errMsg = String((err && err.message) || err || "Erreur d'envoi");
          self._log("error", "[TX " + tx.transferId.slice(0, 6) + "] " + errMsg);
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
            error: errMsg
          });
        })
        .finally(function () {
          self._closePc(tx.pc);
          tx.pc = null;
          tx.channel = null;
          self._outgoing.delete(tx.transferId);
          self._syncWakeLock();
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
    function takeFromQueue() {
      while (tx.controlQueue.length > 0) {
        var msg = tx.controlQueue.shift();
        if (msg.type === "cancel" || msg.type === "transfer_cancel") {
          tx.cancelled = true;
          tx.cancelledBy = tx.cancelledBy || "remote";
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
      function refreshTimer() {
        if (done || !tx.paused) return;
        clearTimeout(timer);
        timer = setTimeout(refreshTimer, 500);
      }
      if (tx.paused) {
        clearTimeout(timer);
        timer = setTimeout(refreshTimer, 500);
      }

      function handleMsg(msg) {
        if (done) return;
        if (msg.type === "cancel" || msg.type === "transfer_cancel") {
          done = true;
          clearTimeout(timer);
          tx.cancelled = true;
          tx.cancelledBy = tx.cancelledBy || "remote";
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
        tx.controlWaiters.push({ resolve: handleMsg, reject: handleErr });
      }
      function handleErr(err) {
        if (done) return;
        done = true;
        clearTimeout(timer);
        reject(err);
      }
      tx.controlWaiters.push({ resolve: handleMsg, reject: handleErr });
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
    var tag = "[TX " + tx.transferId.slice(0, 6) + "] ";

    if (!this._wsConnected) {
      return Promise.reject(new Error("Serveur de signalisation non connecté."));
    }

    this._log("info", tag + "Envoi " + file.name + " (" + totalBytes + " o) -> " + tx.peerName);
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

    var openTimer = null;
    var answerTimer = null;
    var openSettled = false;
    var openResolve = null;
    var openReject = null;
    var openPromise = new Promise(function (resolve, reject) {
      openResolve = function () {
        if (openSettled) return;
        openSettled = true;
        clearTimeout(openTimer);
        resolve();
      };
      openReject = function (err) {
        if (openSettled) return;
        openSettled = true;
        clearTimeout(openTimer);
        reject(err);
      };
      openTimer = setTimeout(function () {
        openReject(
          new Error(
            "Timeout DataChannel (ice=" +
              pc.iceConnectionState +
              ", local=[" +
              summarizeCandidateCounts(tx.localCandTypes) +
              "], remote=[" +
              summarizeCandidateCounts(tx.remoteCandTypes) +
              "])"
          )
        );
      }, 35000);
    });
    // Prevent unhandledRejection if answerPromise fails before openPromise is awaited
    openPromise.catch(function () {});

    function buildIceFailMessage(reason) {
      return (
        reason +
        " (ice=" +
        pc.iceConnectionState +
        ", conn=" +
        (pc.connectionState || "?") +
        ", local=[" +
        summarizeCandidateCounts(tx.localCandTypes) +
        "], remote=[" +
        summarizeCandidateCounts(tx.remoteCandTypes) +
        "]) — vérifiez le pare-feu Windows ou le réseau Wi-Fi/4G."
      );
    }

    pc.oniceconnectionstatechange = function () {
      self._log("info", tag + "ice_state=" + pc.iceConnectionState);
      if (pc.iceConnectionState === "failed") {
        var msg = buildIceFailMessage("Échec connexion ICE");
        openReject(new Error(msg));
        self._failControlWaiters(tx, new Error(msg));
      }
    };

    pc.onconnectionstatechange = function () {
      if (!pc.connectionState) return;
      self._log("info", tag + "conn_state=" + pc.connectionState);
      if (pc.connectionState === "failed") {
        var msg = buildIceFailMessage("Échec connexion WebRTC");
        openReject(new Error(msg));
        self._failControlWaiters(tx, new Error(msg));
      }
    };

    channel.onopen = function () {
      var sctpMax = pc.sctp && pc.sctp.maxMessageSize ? Number(pc.sctp.maxMessageSize) : 0;
      tx.maxMessageSize = sctpMax;
      inspectSelectedIcePair(pc).then(function (info) {
        tx.icePair = info.pairType;
        self._log(
          "info",
          tag +
            "datachannel_open label=netdrop (ICE=" +
            info.pairType +
            (info.rttMs != null ? ", rtt=" + info.rttMs + "ms" : "") +
            ", remote=[" +
            summarizeCandidateCounts(tx.remoteCandTypes) +
            "], maxMessageSize=" +
            (sctpMax || "?") +
            " o)"
        );
      });
      openResolve();
    };
    channel.onerror = function (ev) {
      if (tx.done || tx.cancelled) return;
      var detail = formatDataChannelError(ev, channel, tx.sentBytes, totalBytes, pc.iceConnectionState);
      self._log("error", tag + "DataChannel error: " + detail);
      openReject(new Error("Erreur DataChannel (" + detail + ")"));
    };
    channel.onclose = function () {
      if (tx.done || tx.cancelled) return;
      self._log("warn", tag + "DataChannel fermé (ice=" + pc.iceConnectionState + ", bytes=" + tx.sentBytes + "/" + totalBytes + ")");
      self._failControlWaiters(tx, new Error("Canal WebRTC fermé (ice=" + pc.iceConnectionState + ", bytes=" + tx.sentBytes + "/" + totalBytes + ")."));
      openReject(new Error("Canal WebRTC fermé (ice=" + pc.iceConnectionState + ")."));
    };
    channel.onmessage = function (ev) {
      if (typeof ev.data !== "string") return;
      try {
        var parsed = JSON.parse(ev.data);
        var mt = parsed && parsed.type;
        if (mt === "cancel" || mt === "transfer_cancel") {
          tx.cancelled = true;
          tx.cancelledBy = tx.cancelledBy || "remote";
          if (tx.resumeResolver) {
            var rr = tx.resumeResolver;
            tx.resumeResolver = null;
            rr();
          }
          self._failControlWaiters(tx, new Error("Annulé"));
          return;
        }
        if (mt === "transfer_pause") {
          self._handleRemotePause(tx.transferId);
          return;
        }
        if (mt === "transfer_resume") {
          self._handleRemoteResume(tx.transferId, parsed);
          return;
        }
        self._pushControl(tx, parsed);
      } catch (_err) {
        // ignore
      }
    };

    pc.onicecandidate = function (ev) {
      if (ev.candidate && ev.candidate.candidate) {
        var cType = classifyCandidate(ev.candidate.candidate);
        tx.localCandTypes.push(cType);
        // N'envoyer en trickle qu'APRÈS l'envoi de l'offre SDP (les premiers candidats sont déjà dans le SDP)
        if (tx.sdpSent) {
          self._sendSignaling({
            type: "ice_candidate",
            to: tx.peerId,
            transfer_id: tx.transferId,
            payload: {
              candidate: stripCandidatePrefix(ev.candidate.candidate),
              sdpMid: ev.candidate.sdpMid != null ? ev.candidate.sdpMid : "0",
              sdpMLineIndex: ev.candidate.sdpMLineIndex != null ? ev.candidate.sdpMLineIndex : 0
            }
          });
        }
      }
      // Ne pas envoyer endOfCandidates prématuré afin de laisser aioice accepter les paquets prflx locaux
    };

    var answerPromise = new Promise(function (resolve, reject) {
      answerTimer = setTimeout(function () {
        reject(new Error("Le PC distant ne répond pas à l'offre WebRTC (timeout 35s)."));
      }, 35000);
      tx.onAnswer = function (msg) {
        clearTimeout(answerTimer);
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
        return self._waitIceGathering(pc, ICE_GATHER_WAIT_MS, tx.localCandTypes);
      })
      .then(function () {
        if (tx.cancelled) {
          clearTimeout(answerTimer);
          openResolve();
          return null;
        }
        var sent = self._sendSignaling({
          type: "offer",
          to: tx.peerId,
          transfer_id: tx.transferId,
          payload: {
            sdp: pc.localDescription.sdp,
            type: pc.localDescription.type
          }
        });
        if (!sent) throw new Error("Impossible d'envoyer l'offre WebRTC au serveur.");
        tx.sdpSent = true;
        self._log("info", tag + "offer_sent to=" + tx.peerId + " local=[" + summarizeCandidateCounts(tx.localCandTypes) + "]");
        return answerPromise;
      })
      .then(function (answerMsg) {
        if (!answerMsg || tx.cancelled) return null;
        var ans = answerMsg.payload || {};
        recordRemoteCandidatesFromSdp(tx, ans.sdp);
        self._log("info", tag + "answer_received from=" + tx.peerId + " remote=[" + summarizeCandidateCounts(tx.remoteCandTypes) + "]");
        var ansDesc = typeof RTCSessionDescription !== "undefined" ? new RTCSessionDescription({ sdp: ans.sdp, type: ans.type }) : { sdp: ans.sdp, type: ans.type };
        return pc
          .setRemoteDescription(ansDesc)
          .then(function () {
            var early = self._earlyIce.get(tx.transferId);
            if (early && early.length) {
              self._earlyIce.delete(tx.transferId);
              early.forEach(function (ep) {
                if (ep && ep.candidate) recordRemoteCandidate(tx, ep.candidate);
                else if (typeof ep === "string" && ep) recordRemoteCandidate(tx, ep);
                self._addRemoteCandidate(pc, tx.pendingCandidates, ep);
              });
            }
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

        var chunkSize = selectChunkSize(pc, false);
        var sctpMax = pc.sctp && pc.sctp.maxMessageSize ? Number(pc.sctp.maxMessageSize) : 0;
        tx.maxMessageSize = sctpMax;
        var tracker = new SpeedTracker(totalBytes, resumeOffset);
        var hasher = createAsyncHasher(totalBytes);
        var startedAt = Date.now();
        self._log(
          "info",
          tag +
            "Envoi démarré (ICE=" +
            (tx.icePair || "unknown") +
            ", chunk_size=" +
            chunkSize +
            " o, maxMessageSize=" +
            (sctpMax || "?") +
            " o, hasher=" +
            hasher.mode +
            ", high_water=" +
            (HIGH_WATER_MARK / 1024) +
            " Ko)"
        );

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

        channel.send(JSON.stringify({ type: "file_start", index: 0, offset: resumeOffset, chunk_size: chunkSize }));

        function waitBufferDrain() {
          if (channel.bufferedAmount < HIGH_WATER_MARK || tx.paused || tx.cancelled) return Promise.resolve();
          return new Promise(function (resolve, reject) {
            var doneWait = false;
            function cleanup() {
              if (doneWait) return;
              doneWait = true;
              channel.removeEventListener("bufferedamountlow", onLow);
              clearInterval(guard);
            }
            function onLow() {
              cleanup();
              resolve();
            }
            var guard = setInterval(function () {
              if (tx.cancelled || tx.paused) {
                cleanup();
                resolve();
              } else if (channel.readyState !== "open") {
                cleanup();
                reject(new Error("Canal fermé pendant l'envoi."));
              } else if (channel.bufferedAmount < HIGH_WATER_MARK) {
                cleanup();
                resolve();
              }
            }, 250);
            channel.addEventListener("bufferedamountlow", onLow);
          });
        }

        function sendSliceSafe(sliceU8) {
          try {
            channel.send(sliceU8);
          } catch (err) {
            var msg = String((err && err.message) || err || "");
            if (
              chunkSize > SAFE_FALLBACK_CHUNK_SIZE &&
              channel.readyState === "open" &&
              /message|size|sctp|too big|limit/i.test(msg)
            ) {
              self._log("warn", tag + "Limite SCTP atteinte avec chunk_size=" + chunkSize + " o — repli sur " + SAFE_FALLBACK_CHUNK_SIZE + " o");
              chunkSize = SAFE_FALLBACK_CHUNK_SIZE;
              for (var subPos = 0; subPos < sliceU8.byteLength; subPos += chunkSize) {
                channel.send(sliceU8.subarray(subPos, Math.min(subPos + chunkSize, sliceU8.byteLength)));
              }
              return;
            }
            throw err;
          }
        }

        function hashPrefix(offset) {
          var pos = 0;
          function step() {
            if (pos >= offset) return Promise.resolve();
            var end = Math.min(pos + READ_BUFFER_SIZE, offset);
            return readBlobAsArrayBuffer(file.slice(pos, end)).then(function (buf) {
              hasher.update(new Uint8Array(buf));
              pos = end;
              return step();
            });
          }
          return step();
        }

        var sentBytes = resumeOffset;
        tx.sentBytes = sentBytes;
        tx.hashedBytes = resumeOffset;

        function waitUntilResumed() {
          if (!tx.paused || tx.cancelled) return Promise.resolve();
          return new Promise(function (resolve) {
            tx.resumeResolver = resolve;
          });
        }

        function applyResumeOffsetAndContinue() {
          if (tx.cancelled) return Promise.resolve(false);
          var reqOff = tx.pendingResumeOffset;
          tx.pendingResumeOffset = null;
          var targetOff = (reqOff != null && isFinite(reqOff)) ? Math.floor(Number(reqOff)) : sentBytes;
          targetOff = Math.max(0, Math.min(totalBytes, targetOff));
          var rehashProm = Promise.resolve();
          if (targetOff !== tx.hashedBytes) {
            try { hasher.dispose(); } catch (_e) {}
            hasher = createAsyncHasher(totalBytes);
            tx.hashedBytes = 0;
            rehashProm = hashPrefix(targetOff).then(function () {
              tx.hashedBytes = targetOff;
            });
          }
          return rehashProm.then(function () {
            if (tx.cancelled) return false;
            sentBytes = targetOff;
            tx.sentBytes = sentBytes;
            tracker = new SpeedTracker(totalBytes, sentBytes);
            self._safeDcSend(channel, {
              type: "file_resume_ack",
              transfer_id: tx.transferId,
              index: 0,
              offset: sentBytes
            });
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
              speed_mbps: 0,
              eta_seconds: null,
              status: "transferring"
            });
            return pumpBlock();
          });
        }

        function emitTxProgress(force) {
          if (tx.paused) return;
          var m = tracker.update(sentBytes, force);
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
        }

        function pumpBlock() {
          if (tx.cancelled) return Promise.resolve(false);
          if (tx.paused) {
            return waitUntilResumed().then(applyResumeOffsetAndContinue);
          }
          if (channel.readyState !== "open") {
            return Promise.reject(new Error("Canal WebRTC coupé pendant l'envoi (ice=" + pc.iceConnectionState + ", bytes=" + sentBytes + "/" + totalBytes + ")."));
          }
          if (sentBytes >= totalBytes) return Promise.resolve(true);
          var blockEnd = Math.min(sentBytes + READ_BUFFER_SIZE, totalBytes);
          return readBlobAsArrayBuffer(file.slice(sentBytes, blockEnd)).then(function (buf) {
            if (tx.cancelled) return false;
            if (tx.paused) {
              return waitUntilResumed().then(applyResumeOffsetAndContinue);
            }
            var block = new Uint8Array(buf);
            var pos = 0;
            function sendSub() {
              while (pos < block.byteLength) {
                if (tx.cancelled) return Promise.resolve(false);
                if (tx.paused) {
                  return waitUntilResumed().then(applyResumeOffsetAndContinue);
                }
                if (channel.readyState !== "open") {
                  return Promise.reject(new Error("Canal WebRTC coupé pendant l'envoi (ice=" + pc.iceConnectionState + ", bytes=" + sentBytes + "/" + totalBytes + ")."));
                }
                if (channel.bufferedAmount >= HIGH_WATER_MARK) {
                  return waitBufferDrain().then(sendSub);
                }
                var nextEnd = Math.min(pos + chunkSize, block.byteLength);
                var sub = block.subarray(pos, nextEnd);
                sendSliceSafe(sub);
                hasher.update(sub);
                pos = nextEnd;
                sentBytes += sub.byteLength;
                tx.hashedBytes = sentBytes;
                tx.sentBytes = sentBytes;
                emitTxProgress(sentBytes === totalBytes);
              }
              return pumpBlock();
            }
            return sendSub();
          });
        }

        return hashPrefix(resumeOffset)
          .then(pumpBlock)
          .then(function (completed) {
            if (!completed || tx.cancelled) {
              hasher.dispose();
              return null;
            }
            return hasher.digest().then(function (hex) {
              channel.send(JSON.stringify({ type: "file_end", index: 0, sha256: hex }));
              return self._waitControl(tx, "file_ack", 90000);
            });
          })
          .then(function (ack) {
            if (!ack || ack.cancelled || tx.cancelled) return null;
            if (!ack.ok) {
              throw new Error(ack.error || "Échec de vérification SHA-256 côté destinataire.");
            }
            return self._waitControl(tx, "transfer_done", 90000);
          })
          .then(function (doneMsg) {
            if (!doneMsg || doneMsg.cancelled || tx.cancelled) return;
            if (!doneMsg.ok) {
              throw new Error(doneMsg.error || "Échec de finalisation côté destinataire.");
            }
            tx.done = true;
            var durationSec = Math.max(0.001, (Date.now() - startedAt) / 1000);
            var avgMbps = (totalBytes / (1024 * 1024)) / durationSec;
            self._log(
              "info",
              tag +
                "Transfert terminé ✓ (" +
                file.name +
                ", " +
                (totalBytes / (1024 * 1024)).toFixed(2) +
                " Mo en " +
                durationSec.toFixed(2) +
                " s — " +
                avgMbps.toFixed(2) +
                " Mo/s, ICE=" +
                (tx.icePair || "unknown") +
                ", chunk_size=" +
                chunkSize +
                " o, maxMessageSize=" +
                (tx.maxMessageSize || 0) +
                " o)"
            );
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
              speed_mbps: avgMbps,
              avg_speed_mbps: Number(avgMbps.toFixed(2)),
              duration_seconds: Number(durationSec.toFixed(3)),
              chunk_size: chunkSize,
              max_message_size: tx.maxMessageSize || 0,
              ice_pair: tx.icePair || "unknown",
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
              total_bytes: totalBytes,
              avg_speed_mbps: Number(avgMbps.toFixed(2)),
              duration_seconds: Number(durationSec.toFixed(3)),
              chunk_size: chunkSize,
              max_message_size: tx.maxMessageSize || 0,
              ice_pair: tx.icePair || "unknown"
            });
          })
          .finally(function () {
            hasher.dispose();
          });
      })
      .finally(function () {
        clearTimeout(answerTimer);
        clearTimeout(openTimer);
      });
  };

  NetDropP2PClient.prototype.pauseTransfer = function (transferId, notifyPeer) {
    var shouldNotify = notifyPeer !== false;
    var pausedBy = shouldNotify ? "local" : "remote";
    var tx = this._outgoing.get(transferId);
    if (tx) {
      if (tx.cancelled || tx.done || tx.paused) return false;
      tx.paused = true;
      tx.pausedBy = pausedBy;
      if (shouldNotify) {
        this._safeDcSend(tx.channel, { type: "transfer_pause", transfer_id: transferId });
        this._sendSignaling({ type: "transfer_pause", to: tx.peerId, transfer_id: transferId });
      } else {
        this._safeDcSend(tx.channel, { type: "transfer_pause_ack", transfer_id: transferId });
      }
      var txTotal = (tx.file && tx.file.size) || 0;
      var txSent = tx.sentBytes || 0;
      this._emit({
        type: "transfer_progress",
        transfer_id: transferId,
        direction: "send",
        peer_id: tx.peerId,
        peer_name: tx.peerName,
        item_name: (tx.file && tx.file.name) || "Fichier",
        total_bytes: txTotal,
        transferred_bytes: txSent,
        progress: txTotal > 0 ? txSent / txTotal : 0,
        speed_mbps: 0,
        eta_seconds: null,
        status: "paused",
        paused_by: tx.pausedBy
      });
      return true;
    }

    var inc = this._incoming.get(transferId);
    if (inc) {
      if (inc.cancelled || inc.done || inc.paused) return false;
      inc.paused = true;
      inc.pausedBy = pausedBy;
      inc.pauseAckReceived = !shouldNotify;
      this._flushRxBatch(inc);
      if (shouldNotify) {
        this._safeDcSend(inc.channel, { type: "transfer_pause", transfer_id: transferId });
        this._sendSignaling({ type: "transfer_pause", to: inc.peerId, transfer_id: transferId });
      }
      var incTotal = (inc.manifest && inc.manifest.total_bytes) || 0;
      var incRec = inc.completedBytes + inc.currentWritten;
      this._emit({
        type: "transfer_progress",
        transfer_id: transferId,
        direction: "receive",
        peer_id: inc.peerId,
        peer_name: inc.peerName,
        item_name: (inc.manifest && inc.manifest.root_name) || "Fichier",
        total_bytes: incTotal,
        transferred_bytes: incRec,
        progress: incTotal > 0 ? incRec / incTotal : 0,
        speed_mbps: 0,
        eta_seconds: null,
        status: "paused",
        paused_by: inc.pausedBy
      });
      return true;
    }
    return false;
  };

  NetDropP2PClient.prototype.resumeTransfer = function (transferId, notifyPeer) {
    var shouldNotify = notifyPeer !== false;
    var tx = this._outgoing.get(transferId);
    if (tx) {
      if (tx.cancelled || tx.done || !tx.paused) return false;
      if (shouldNotify) {
        this._safeDcSend(tx.channel, { type: "transfer_resume", transfer_id: transferId, request_offset: true });
        this._sendSignaling({ type: "transfer_resume", to: tx.peerId, transfer_id: transferId, request_offset: true });
        return true;
      }
      tx.paused = false;
      tx.pausedBy = "";
      if (tx.resumeResolver) {
        var rr = tx.resumeResolver;
        tx.resumeResolver = null;
        rr();
      }
      return true;
    }

    var inc = this._incoming.get(transferId);
    if (inc) {
      if (inc.cancelled || inc.done) return false;
      var self = this;
      this._flushRxBatch(inc);
      inc.writeChain = inc.writeChain.then(function () {
        if (inc.cancelled || inc.done) return;
        var exactWritten = Math.max(0, Number(inc.currentWritten || 0));
        var fidx = inc.currentIndex != null ? Number(inc.currentIndex) : 0;
        var incTotal = (inc.manifest && inc.manifest.total_bytes) || 0;
        var totalRec = inc.completedBytes + exactWritten;
        if (inc.paused) {
          inc.paused = false;
          inc.pausedBy = "";
          inc.awaitingResumeAck = !inc.pauseAckReceived;
          inc.pauseAckReceived = false;
          inc.tracker = new SpeedTracker(incTotal, totalRec);
          self._emit({
            type: "transfer_progress",
            transfer_id: transferId,
            direction: "receive",
            peer_id: inc.peerId,
            peer_name: inc.peerName,
            item_name: (inc.manifest && inc.manifest.root_name) || "Fichier",
            total_bytes: incTotal,
            transferred_bytes: totalRec,
            progress: incTotal > 0 ? totalRec / incTotal : 0,
            speed_mbps: 0,
            eta_seconds: null,
            status: "transferring"
          });
        }
        if (shouldNotify) {
          var rMsg = {
            type: "transfer_resume",
            transfer_id: transferId,
            file_index: fidx,
            bytes_received: exactWritten,
            payload: { file_index: fidx, bytes_received: exactWritten }
          };
          self._safeDcSend(inc.channel, rMsg);
          self._sendSignaling({
            type: "transfer_resume",
            to: inc.peerId,
            transfer_id: transferId,
            file_index: fidx,
            bytes_received: exactWritten,
            payload: { file_index: fidx, bytes_received: exactWritten }
          });
        }
      });
      return true;
    }
    return false;
  };

  NetDropP2PClient.prototype._handleRemotePause = function (transferId) {
    this.pauseTransfer(transferId, false);
  };

  NetDropP2PClient.prototype._handleRemoteResume = function (transferId, msg) {
    var payload = (msg && msg.payload && typeof msg.payload === "object") ? msg.payload : {};
    var rawBytes = (msg && msg.bytes_received != null) ? msg.bytes_received : payload.bytes_received;
    var tx = this._outgoing.get(transferId);
    if (tx) {
      if (tx.cancelled || tx.done) return;
      if (rawBytes != null && isFinite(Number(rawBytes))) {
        tx.pendingResumeOffset = Math.max(0, Math.floor(Number(rawBytes)));
      }
      tx.paused = false;
      tx.pausedBy = "";
      if (tx.resumeResolver) {
        var rr = tx.resumeResolver;
        tx.resumeResolver = null;
        rr();
      }
      return;
    }
    var inc = this._incoming.get(transferId);
    if (inc) {
      this.resumeTransfer(transferId, true);
    }
  };

  NetDropP2PClient.prototype.cancelTransfer = function (transferId, notifyPeer) {
    var shouldNotify = notifyPeer !== false;
    var cancelledBy = shouldNotify ? "local" : "remote";
    this._earlyIce.delete(transferId);
    var tx = this._outgoing.get(transferId);
    if (tx) {
      if (tx.cancelled) return;
      tx.cancelled = true;
      tx.paused = false;
      if (tx.resumeResolver) {
        var rr = tx.resumeResolver;
        tx.resumeResolver = null;
        rr();
      }
      tx.cancelledBy = tx.cancelledBy || cancelledBy;
      if (tx.onAnswer) tx.onAnswer({ error: "Annulé" });
      this._failControlWaiters(tx, new Error("Annulé"));
      if (shouldNotify) {
        this._sendSignaling({ type: "transfer_cancel", to: tx.peerId, transfer_id: transferId });
        if (tx.channel && tx.channel.readyState === "open") {
          try {
            tx.channel.send(JSON.stringify({ type: "transfer_cancel", transfer_id: transferId }));
          } catch (_err) {
            // ignore
          }
        }
      }
      this._closePc(tx.pc);
      this._outgoing.delete(transferId);
      this._syncWakeLock();
      this._emit({
        type: "transfer_progress",
        transfer_id: transferId,
        direction: "send",
        peer_id: tx.peerId,
        peer_name: tx.peerName,
        item_name: tx.file.name,
        total_bytes: tx.file.size,
        transferred_bytes: tx.sentBytes || 0,
        progress: 0,
        speed_mbps: 0,
        eta_seconds: null,
        status: "cancelled",
        cancelled_by: tx.cancelledBy
      });
      return;
    }

    var inc = this._incoming.get(transferId);
    if (inc) {
      if (inc.cancelled) return;
      inc.cancelled = true;
      inc.cancelledBy = inc.cancelledBy || cancelledBy;
      if (shouldNotify) {
        if (inc.channel && inc.channel.readyState === "open") {
          try {
            inc.channel.send(JSON.stringify({ type: "transfer_cancel", transfer_id: transferId }));
          } catch (_err) {
            // ignore
          }
        }
        this._sendSignaling({ type: "transfer_cancel", to: inc.peerId, transfer_id: transferId });
      }
      if (inc.sink) {
        var abortSink = inc.sink;
        inc.sink = null;
        abortSink.close(true).catch(function () {});
      }
      if (inc.hasher && inc.hasher.dispose) inc.hasher.dispose();
      inc.hasher = null;
      inc.rxBatchParts = [];
      inc.rxBatchBytes = 0;
      this._closePc(inc.pc);
      this._incoming.delete(transferId);
      this._syncWakeLock();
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
        status: "cancelled",
        cancelled_by: inc.cancelledBy
      });
    }
  };

  NetDropP2PClient.prototype.cancelAllTransfers = function () {
    var ids = [];
    this._outgoing.forEach(function (_v, k) {
      if (k && String(k).indexOf("fs:") !== 0) ids.push(k);
    });
    this._incoming.forEach(function (_v, k) {
      if (k && String(k).indexOf("fs:") !== 0) ids.push(k);
    });
    var self = this;
    ids.forEach(function (id) {
      self.cancelTransfer(id, true);
    });
    return ids.length;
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

    var tag = "[RX " + transferId.slice(0, 6) + "] ";
    this._log("info", tag + "Offre WebRTC reçue de " + senderName);

    var pc = this._createPc();
    var inc = {
      transferId: transferId,
      peerId: senderId,
      peerName: senderName,
      pc: pc,
      channel: null,
      pendingCandidates: [],
      localCandTypes: [],
      remoteCandTypes: [],
      seenRemoteCands: new Set(),
      sdpSent: false,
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
      rxBatchParts: [],
      rxBatchBytes: 0,
      startedAt: 0,
      chunkSize: 0,
      maxMessageSize: 0,
      icePair: "unknown",
      tracker: null,
      paused: false,
      pausedBy: "",
      pauseAckReceived: false,
      awaitingResumeAck: false,
      cancelled: false,
      done: false,
      finalizing: false
    };
    this._incoming.set(transferId, inc);
    this._syncWakeLock();

    var self = this;

    function failIncoming(reason) {
      if (inc.done || inc.finalizing || inc.cancelled || self._incoming.get(transferId) !== inc) return;
      inc.cancelled = true;
      self._log("error", tag + reason);
      if (inc.sink) inc.sink.close(true).catch(function () {});
      if (inc.hasher && inc.hasher.dispose) inc.hasher.dispose();
      inc.rxBatchParts = [];
      inc.rxBatchBytes = 0;
      self._emit({
        type: "transfer_progress",
        transfer_id: inc.transferId,
        direction: "receive",
        peer_id: inc.peerId,
        peer_name: inc.peerName,
        item_name: (inc.manifest && inc.manifest.root_name) || "Réception entrante",
        total_bytes: (inc.manifest && inc.manifest.total_bytes) || 0,
        transferred_bytes: inc.completedBytes + inc.currentWritten,
        progress: 0,
        speed_mbps: 0,
        eta_seconds: null,
        status: "failed",
        error: reason
      });
      self._closePc(pc);
      self._incoming.delete(transferId);
      self._syncWakeLock();
    }

    pc.oniceconnectionstatechange = function () {
      self._log("info", tag + "ice_state=" + pc.iceConnectionState);
      if (pc.iceConnectionState === "failed") {
        failIncoming(
          "Échec ICE en réception (ice=failed, local=[" +
            summarizeCandidateCounts(inc.localCandTypes) +
            "], remote=[" +
            summarizeCandidateCounts(inc.remoteCandTypes) +
            "])"
        );
      }
    };

    pc.onconnectionstatechange = function () {
      if (!pc.connectionState) return;
      self._log("info", tag + "conn_state=" + pc.connectionState);
      if (pc.connectionState === "failed") {
        failIncoming("Échec connexion WebRTC en réception (conn=failed, ice=" + pc.iceConnectionState + ")");
      }
    };

    pc.onicecandidate = function (ev) {
      if (ev.candidate && ev.candidate.candidate) {
        inc.localCandTypes.push(classifyCandidate(ev.candidate.candidate));
        if (inc.sdpSent) {
          self._sendSignaling({
            type: "ice_candidate",
            to: senderId,
            transfer_id: transferId,
            payload: {
              candidate: stripCandidatePrefix(ev.candidate.candidate),
              sdpMid: ev.candidate.sdpMid != null ? ev.candidate.sdpMid : "0",
              sdpMLineIndex: ev.candidate.sdpMLineIndex != null ? ev.candidate.sdpMLineIndex : 0
            }
          });
        }
      }
    };

    pc.ondatachannel = function (ev) {
      var channel = ev.channel;
      channel.binaryType = "arraybuffer";
      inc.channel = channel;
      var sctpMax = pc.sctp && pc.sctp.maxMessageSize ? Number(pc.sctp.maxMessageSize) : 0;
      inc.maxMessageSize = sctpMax;
      inspectSelectedIcePair(pc).then(function (info) {
        inc.icePair = info.pairType;
        self._log(
          "info",
          tag +
            "DataChannel reçu: '" +
            channel.label +
            "' (ICE=" +
            info.pairType +
            (info.rttMs != null ? ", rtt=" + info.rttMs + "ms" : "") +
            ", maxMessageSize=" +
            (sctpMax || "?") +
            " o)"
        );
      });

      channel.onmessage = function (mev) {
        self._handleIncomingData(inc, channel, mev.data);
      };

      channel.onerror = function (errEv) {
        if (inc.done || inc.finalizing || inc.cancelled) return;
        var detail = formatDataChannelError(
          errEv,
          channel,
          inc.completedBytes + inc.currentWritten,
          (inc.manifest && inc.manifest.total_bytes) || 0,
          pc.iceConnectionState
        );
        failIncoming("Erreur DataChannel (" + detail + ")");
      };

      channel.onclose = function () {
        if (!inc.done && !inc.finalizing && !inc.cancelled && self._incoming.get(transferId) === inc) {
          failIncoming(
            "Canal fermé prématurément (ice=" +
              pc.iceConnectionState +
              ", bytes=" +
              (inc.completedBytes + inc.currentWritten) +
              "/" +
              ((inc.manifest && inc.manifest.total_bytes) || 0) +
              ")."
          );
        }
      };
    };

    var offerDesc = typeof RTCSessionDescription !== "undefined" ? new RTCSessionDescription({ sdp: payload.sdp, type: payload.type }) : { sdp: payload.sdp, type: payload.type };
    recordRemoteCandidatesFromSdp(inc, payload.sdp);
    self._log("info", tag + "offer_received from=" + senderId + " remote=[" + summarizeCandidateCounts(inc.remoteCandTypes) + "]");
    var earlyInc = self._earlyIce.get(transferId);
    if (earlyInc && earlyInc.length) {
      self._earlyIce.delete(transferId);
      earlyInc.forEach(function (ep) {
        if (ep && ep.candidate) recordRemoteCandidate(inc, ep.candidate);
        else if (typeof ep === "string" && ep) recordRemoteCandidate(inc, ep);
        self._addRemoteCandidate(pc, inc.pendingCandidates, ep);
      });
    }
    pc.setRemoteDescription(offerDesc)
      .then(function () {
        self._flushPendingCandidates(pc, inc.pendingCandidates);
        return pc.createAnswer();
      })
      .then(function (answer) {
        return pc.setLocalDescription(answer);
      })
      .then(function () {
        return self._waitIceGathering(pc, ICE_GATHER_WAIT_MS, inc.localCandTypes);
      })
      .then(function () {
        if (inc.cancelled) return;
        self._sendSignaling({
          type: "answer",
          to: senderId,
          transfer_id: transferId,
          payload: {
            sdp: pc.localDescription.sdp,
            type: pc.localDescription.type
          }
        });
        inc.sdpSent = true;
        self._log("info", tag + "answer_sent to=" + senderId + " local=[" + summarizeCandidateCounts(inc.localCandTypes) + "]");
      })
      .catch(function (err) {
        failIncoming("Erreur négociation SDP : " + String((err && err.message) || err));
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

  NetDropP2PClient.prototype._flushRxBatch = function (inc) {
    if (!inc.rxBatchBytes || inc.cancelled || !inc.sink || !inc.hasher) return;
    var parts = inc.rxBatchParts;
    var total = inc.rxBatchBytes;
    inc.rxBatchParts = [];
    inc.rxBatchBytes = 0;
    var merged;
    if (parts.length === 1) {
      merged = parts[0];
    } else {
      merged = new Uint8Array(total);
      var off = 0;
      for (var i = 0; i < parts.length; i++) {
        merged.set(parts[i], off);
        off += parts[i].byteLength;
      }
    }
    var self = this;
    // Hash déporté dans le Web Worker en parallèle de l'écriture disque
    inc.hasher.update(merged);
    inc.writeChain = inc.writeChain
      .then(function () {
        if (inc.cancelled || !inc.sink) return;
        return inc.sink.write(merged);
      })
      .catch(function (err) {
        self._log("error", "[RX " + inc.transferId.slice(0, 6) + "] Erreur écriture bloc : " + String((err && err.message) || err));
      });
  };

  NetDropP2PClient.prototype._handleIncomingData = function (inc, channel, data) {
    if (inc.cancelled) return;
    var self = this;

    if (typeof data !== "string") {
      if (inc.paused || inc.awaitingResumeAck) return;
      if (typeof Blob !== "undefined" && data instanceof Blob) {
        inc.writeChain = inc.writeChain
          .then(function () { return readBlobAsArrayBuffer(data); })
          .then(function (buf) {
            if (inc.cancelled || !inc.sink || !inc.hasher) return;
            var u8b = new Uint8Array(buf);
            if (inc.chunkSize === 0 && u8b.byteLength) inc.chunkSize = u8b.byteLength;
            inc.hasher.update(u8b);
            inc.currentWritten += u8b.byteLength;
            return inc.sink.write(u8b);
          })
          .catch(function (err) {
            self._log("error", "[RX " + inc.transferId.slice(0, 6) + "] Erreur écriture Blob : " + String((err && err.message) || err));
          });
        return;
      }

      var u8 =
        data instanceof ArrayBuffer
          ? new Uint8Array(data)
          : new Uint8Array(data.buffer || data, data.byteOffset || 0, data.byteLength);
      if (inc.chunkSize === 0 && u8.byteLength) inc.chunkSize = u8.byteLength;
      inc.rxBatchParts.push(u8);
      inc.rxBatchBytes += u8.byteLength;
      inc.currentWritten += u8.byteLength;

      if (inc.rxBatchBytes >= NATIVE_WRITE_BATCH) {
        this._flushRxBatch(inc);
      }

      if (inc.tracker && inc.manifest) {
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
      }
      return;
    }

    var msg;
    try {
      msg = JSON.parse(data);
    } catch (_err) {
      return;
    }

    if (msg.type === "cancel" || msg.type === "transfer_cancel") {
      this.cancelTransfer(inc.transferId, false);
      return;
    }

    if (msg.type === "transfer_pause") {
      this._handleRemotePause(inc.transferId);
      return;
    }

    if (msg.type === "transfer_pause_ack") {
      inc.pauseAckReceived = true;
      return;
    }

    if (msg.type === "transfer_resume") {
      this._handleRemoteResume(inc.transferId, msg);
      return;
    }

    if (msg.type === "file_resume_ack") {
      inc.awaitingResumeAck = false;
      return;
    }

    if (msg.type === "transfer_init") {
      inc.manifest = msg.manifest || { files: [], total_bytes: 0, root_name: "Fichier" };
      inc.tracker = new SpeedTracker(Number(inc.manifest.total_bytes || 0), 0);
      inc.startedAt = Date.now();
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
      if (msg.chunk_size) inc.chunkSize = Number(msg.chunk_size) || inc.chunkSize;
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
      inc.rxBatchParts = [];
      inc.rxBatchBytes = 0;
      inc.hasher = createAsyncHasher(inc.currentExpected);
      inc.sink = createReceiveSink(inc.transferId + "_" + idx, baseName, mime, function (lvl, m) {
        self._log(lvl, "[RX " + inc.transferId.slice(0, 6) + "] " + m);
      });
      inc.writeChain = inc.writeChain.then(function () {
        return inc.sink.open();
      });
      return;
    }

    if (msg.type === "file_end" && inc.manifest) {
      var endIdx = Number(msg.index != null ? msg.index : -1);
      var expectedSha = String(msg.sha256 || "").toLowerCase();
      this._flushRxBatch(inc);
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
          var activeHasher = inc.hasher;
          return activeHasher.digest().then(function (hex) {
            var computedSha = String(hex || "").toLowerCase();
            activeHasher.dispose();
            inc.hasher = null;
            if (computedSha !== expectedSha) {
              var badSink = inc.sink;
              inc.sink = null;
              return badSink.close(true).then(function () {
                var errText = "Empreinte SHA-256 invalide (reçu " + inc.currentWritten + "/" + inc.currentExpected + " o).";
                self._log("error", "[RX " + inc.transferId.slice(0, 6) + "] " + errText);
                self._safeDcSend(channel, {
                  type: "file_ack",
                  index: endIdx,
                  ok: false,
                  error: errText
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
                  error: errText
                });
              });
            }

            var okSink = inc.sink;
            var savedName = inc.currentName;
            var savedSize = inc.currentExpected;
            var savedMime = inc.currentMime;
            inc.sink = null;
            if (inc.cancelled) {
              return okSink.close(true).catch(function () {});
            }

            return okSink.close(false).then(function (savedMeta) {
              if (inc.cancelled) return;
              inc.completedIndices.add(endIdx);
              inc.completedBytes += savedSize;
              inc.currentWritten = 0;
              inc.currentIndex = null;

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
                blob: savedMeta.blob || null,
                timestamp: Date.now()
              });

              var allDone = (inc.manifest.files || []).every(function (f) {
                return inc.completedIndices.has(Number(f.index));
              });
              if (allDone) {
                inc.done = true;
                inc.finalizing = true;
                var totalBytes = Number(inc.manifest.total_bytes || 0);
                var durationSec = Math.max(0.001, (Date.now() - (inc.startedAt || Date.now())) / 1000);
                var avgMbps = (totalBytes / (1024 * 1024)) / durationSec;
                self._log(
                  "info",
                  "[RX " +
                    inc.transferId.slice(0, 6) +
                    "] Réception terminée ✓ (" +
                    savedName +
                    ", " +
                    (totalBytes / (1024 * 1024)).toFixed(2) +
                    " Mo en " +
                    durationSec.toFixed(2) +
                    " s — " +
                    avgMbps.toFixed(2) +
                    " Mo/s, ICE=" +
                    (inc.icePair || "unknown") +
                    ", chunk_size=" +
                    inc.chunkSize +
                    " o, maxMessageSize=" +
                    (inc.maxMessageSize || 0) +
                    " o, hasher=" +
                    activeHasher.mode +
                    ")"
                );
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
                  speed_mbps: avgMbps,
                  avg_speed_mbps: Number(avgMbps.toFixed(2)),
                  duration_seconds: Number(durationSec.toFixed(3)),
                  chunk_size: inc.chunkSize,
                  max_message_size: inc.maxMessageSize || 0,
                  ice_pair: inc.icePair || "unknown",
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
                  avg_speed_mbps: Number(avgMbps.toFixed(2)),
                  duration_seconds: Number(durationSec.toFixed(3)),
                  chunk_size: inc.chunkSize,
                  max_message_size: inc.maxMessageSize || 0,
                  ice_pair: inc.icePair || "unknown",
                  saved_path: savedMeta.savedPath || savedName
                });
                setTimeout(function () {
                  self._closePc(inc.pc);
                  self._incoming.delete(inc.transferId);
                  self._syncWakeLock();
                }, 450);
              }
            });
          });
        })
        .catch(function (err) {
          if (inc.hasher && inc.hasher.dispose) inc.hasher.dispose();
          self._log("error", "[RX " + inc.transferId.slice(0, 6) + "] Erreur finalisation : " + String((err && err.message) || err));
          self._safeDcSend(channel, {
            type: "transfer_done",
            transfer_id: inc.transferId,
            ok: false,
            error: String((err && err.message) || err || "Erreur d'écriture.")
          });
        });
    }
  };

  NetDropP2PClient.prototype.sendRemoteDownloadRequest = function (peerId, payload) {
    var self = this;
    var targetId = String(peerId || "").trim();
    var url = String((payload && payload.url) || "").trim();
    var quality = String((payload && payload.quality) || "best").trim().toLowerCase();
    var sendBack = !!(payload && payload.sendBack);

    if (!targetId) {
      return Promise.reject(new Error("Aucun PC cible sélectionné."));
    }
    if (!/^https?:\/\//i.test(url)) {
      return Promise.reject(new Error("URL http:// ou https:// invalide."));
    }
    if (!this._ws || this._ws.readyState !== 1) {
      return Promise.reject(new Error("Serveur non connecté — impossible de joindre le PC."));
    }

    var transferId = "fs:dl-" + randomHex32();
    var reqId = "dl-" + randomHex32().slice(0, 12);
    var pc = this._createPc();
    var tx = {
      transferId: transferId,
      pc: pc,
      pendingCandidates: [],
      localCandTypes: [],
      remoteCandTypes: [],
      seenRemoteCands: new Set(),
      onAnswer: null
    };
    this._outgoing.set(transferId, tx);

    return new Promise(function (resolve, reject) {
      var settled = false;
      var timer = setTimeout(function () {
        finish(false, new Error("Délai dépassé : le PC n'a pas répondu."));
      }, 25000);

      function finish(ok, value) {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        self._outgoing.delete(transferId);
        try {
          self._closePc(pc);
        } catch (_e) {}
        if (ok) resolve(value);
        else reject(value);
      }

      var channel = pc.createDataChannel("netdrop-fs", { ordered: true });
      channel.onopen = function () {
        try {
          channel.send(JSON.stringify({
            type: "dl_video",
            req_id: reqId,
            url: url,
            quality: quality,
            send_back: sendBack
          }));
        } catch (err) {
          finish(false, err);
        }
      };
      channel.onmessage = function (ev) {
        if (typeof ev.data !== "string") return;
        try {
          var resp = JSON.parse(ev.data);
          if (resp && resp.type === "fs_response" && (!resp.req_id || resp.req_id === reqId)) {
            if (resp.ok) finish(true, resp);
            else finish(false, new Error(resp.error || "Requête refusée par le PC."));
          }
        } catch (err) {
          finish(false, err);
        }
      };
      channel.onerror = function () {
        finish(false, new Error("Erreur DataChannel vers le PC."));
      };

      pc.onicecandidate = function (ev) {
        if (!ev.candidate) return;
        if (ev.candidate.candidate) {
          tx.localCandTypes.push(classifyCandidate(ev.candidate.candidate));
        }
        self._sendSignaling({
          type: "ice_candidate",
          to: targetId,
          transfer_id: transferId,
          payload: {
            candidate: ensureCandidatePrefix(ev.candidate.candidate),
            sdpMid: ev.candidate.sdpMid,
            sdpMLineIndex: ev.candidate.sdpMLineIndex
          }
        });
      };

      tx.onAnswer = function (ansMsg) {
        if (ansMsg && ansMsg.error) {
          finish(false, new Error(ansMsg.error));
          return;
        }
        var p = ansMsg && ansMsg.payload;
        if (!p || !p.sdp) {
          finish(false, new Error("Réponse WebRTC invalide."));
          return;
        }
        recordRemoteCandidatesFromSdp(tx, p.sdp);
        pc.setRemoteDescription({ type: p.type || "answer", sdp: p.sdp })
          .then(function () {
            self._flushPendingCandidates(pc, tx.pendingCandidates);
          })
          .catch(function (err) {
            finish(false, err);
          });
      };

      pc.createOffer()
        .then(function (offer) {
          return pc.setLocalDescription(offer);
        })
        .then(function () {
          return self._waitIceGathering(pc, ICE_GATHER_WAIT_MS, tx.localCandTypes);
        })
        .then(function () {
          self._sendSignaling({
            type: "offer",
            to: targetId,
            transfer_id: transferId,
            payload: {
              sdp: pc.localDescription.sdp,
              type: pc.localDescription.type
            }
          });
        })
        .catch(function (err) {
          finish(false, err);
        });
    });
  };

  if (typeof root !== "undefined") {
    root.NetDropP2PClient = NetDropP2PClient;
    root.NetDropProtocol = {
      DEFAULT_STUN_SERVERS: DEFAULT_STUN_SERVERS,
      CHUNK_SIZE: CHUNK_SIZE,
      selectChunkSize: selectChunkSize,
      stripCandidatePrefix: stripCandidatePrefix,
      ensureCandidatePrefix: ensureCandidatePrefix,
      classifyCandidate: classifyCandidate,
      extractCandidatesFromSdp: extractCandidatesFromSdp,
      summarizeCandidateCounts: summarizeCandidateCounts,
      SIGNALING_PING_INTERVAL_MS: SIGNALING_PING_INTERVAL_MS,
      SIGNALING_PONG_TIMEOUT_MS: SIGNALING_PONG_TIMEOUT_MS,
      SIGNALING_CONNECT_TIMEOUT_MS: SIGNALING_CONNECT_TIMEOUT_MS,
      SIGNALING_BACKOFF_MAX_MS: SIGNALING_BACKOFF_MAX_MS,
      computeReconnectDelayMs: computeReconnectDelayMs,
      deriveHealthUrlFromSignaling: deriveHealthUrlFromSignaling,
      guessMimeType: guessMimeType
    };
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      NetDropP2PClient: NetDropP2PClient,
      DEFAULT_STUN_SERVERS: DEFAULT_STUN_SERVERS,
      CHUNK_SIZE: CHUNK_SIZE,
      SIGNALING_PING_INTERVAL_MS: SIGNALING_PING_INTERVAL_MS,
      SIGNALING_PONG_TIMEOUT_MS: SIGNALING_PONG_TIMEOUT_MS,
      SIGNALING_CONNECT_TIMEOUT_MS: SIGNALING_CONNECT_TIMEOUT_MS,
      SIGNALING_BACKOFF_MAX_MS: SIGNALING_BACKOFF_MAX_MS,
      computeReconnectDelayMs: computeReconnectDelayMs,
      deriveHealthUrlFromSignaling: deriveHealthUrlFromSignaling,
      selectChunkSize: selectChunkSize,
      stripCandidatePrefix: stripCandidatePrefix,
      ensureCandidatePrefix: ensureCandidatePrefix,
      classifyCandidate: classifyCandidate,
      extractCandidatesFromSdp: extractCandidatesFromSdp,
      summarizeCandidateCounts: summarizeCandidateCounts
    };
  }
})(typeof window !== "undefined" ? window : globalThis);
