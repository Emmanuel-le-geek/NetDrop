/* NetDrop Mobile — Découverte LAN & transfert direct HTTP/TCP (100 % hors ligne) */
(function (root) {
  "use strict";

  var LAN_HTTP_PORT = 47891;
  var LAN_DISCOVERY_PORT = 47890;
  var LAN_PROGRESS_THROTTLE_MS = 200;
  var LAN_CONNECT_TIMEOUT_MS = 5000;
  var LAN_CHUNK_TIMEOUT_MS = 15000;
  var LAN_CHUNK_SIZE = 1024 * 1024; // 1 Mo par chunk (zéro pic RAM même pour 758 Mo - 2 Go)

  var Sha256Ctor =
    (typeof root !== "undefined" && root.StreamingSha256) ||
    (typeof require !== "undefined" ? require("./sha256.js").StreamingSha256 : null);

  function isPrivateLanHost(host) {
    var s = String(host || "").trim().toLowerCase();
    if (!s) return false;
    if (s === "localhost" || s === "127.0.0.1") return true;
    var m = s.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
    if (!m) return false;
    var a = parseInt(m[1], 10);
    var b = parseInt(m[2], 10);
    var c = parseInt(m[3], 10);
    var d = parseInt(m[4], 10);
    if (a > 255 || b > 255 || c > 255 || d > 255) return false;
    if (a === 10) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    if (a === 192 && b === 168) return true;
    if (a === 127) return true;
    return false;
  }

  function parseLanEndpoint(rawInput) {
    var s = String(rawInput || "").trim().replace(/^https?:\/\//i, "").split("/")[0];
    if (!s) return null;
    var parts = s.split(":");
    var ip = parts[0].trim();
    var port = parts.length > 1 ? parseInt(parts[1], 10) : LAN_HTTP_PORT;
    if (!port || port < 1 || port > 65535) port = LAN_HTTP_PORT;
    if (!isPrivateLanHost(ip)) return null;
    return { ip: ip, port: port };
  }

  function getNativePlugin() {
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

  function pingLanPeer(ip, port, timeoutMs) {
    var ep = parseLanEndpoint(ip + (port ? ":" + port : ""));
    if (!ep) return Promise.resolve(null);
    var url = "http://" + ep.ip + ":" + ep.port + "/ping";
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = null;
    if (ctrl) {
      timer = setTimeout(function () {
        try { ctrl.abort(); } catch (_e) {}
      }, timeoutMs || 1800);
    }
    return fetch(url, ctrl ? { signal: ctrl.signal } : {})
      .then(function (resp) {
        if (timer) clearTimeout(timer);
        if (!resp.ok) return null;
        return resp.json();
      })
      .then(function (data) {
        if (!data || !data.ok || !data.device_id) return null;
        return {
          device_id: String(data.device_id),
          device_name: String(data.device_name || data.device_id),
          device_type: String(data.device_type || "pc").toLowerCase(),
          ip: ep.ip,
          http_port: Number(data.http_port || ep.port),
          transport: "lan_http",
          lastSeen: Date.now()
        };
      })
      .catch(function () {
        if (timer) clearTimeout(timer);
        return null;
      });
  }

  function discoverLanPeers(options) {
    var opts = options || {};
    var savedIps = Array.isArray(opts.manualIps) ? opts.manualIps : [];
    var plugin = getNativePlugin();
    var found = new Map();
    var tasks = [];

    if (plugin && typeof plugin.discoverLanPeers === "function") {
      tasks.push(
        plugin
          .discoverLanPeers({
            deviceId: opts.deviceId || "",
            deviceName: opts.deviceName || "Android",
            discoveryPort: LAN_DISCOVERY_PORT,
            timeoutMs: opts.timeoutMs || 1600
          })
          .then(function (res) {
            var arr = (res && Array.isArray(res.peers)) ? res.peers : [];
            arr.forEach(function (p) {
              if (p && p.device_id && p.ip && isPrivateLanHost(p.ip)) {
                found.set(String(p.device_id), {
                  device_id: String(p.device_id),
                  device_name: String(p.device_name || p.device_id),
                  device_type: String(p.device_type || "pc").toLowerCase(),
                  ip: String(p.ip),
                  http_port: Number(p.http_port || LAN_HTTP_PORT),
                  transport: "lan_http",
                  lastSeen: Date.now()
                });
              }
            });
          })
          .catch(function () {})
      );
    }

    savedIps.forEach(function (entry) {
      var ep = parseLanEndpoint(entry);
      if (!ep) return;
      tasks.push(
        pingLanPeer(ep.ip, ep.port, 1600).then(function (peer) {
          if (peer) found.set(peer.device_id, peer);
        })
      );
    });

    return Promise.all(tasks).then(function () {
      return Array.from(found.values());
    });
  }

  function computeBlobSha256(file) {
    if (
      typeof crypto !== "undefined" &&
      crypto.subtle &&
      typeof crypto.subtle.digest === "function" &&
      typeof file.arrayBuffer === "function" &&
      file.size <= 32 * 1024 * 1024
    ) {
      return file.arrayBuffer().then(function (buf) {
        return crypto.subtle.digest("SHA-256", buf).then(function (digest) {
          var u8 = new Uint8Array(digest);
          var hex = "";
          for (var i = 0; i < u8.length; i++) {
            hex += ("0" + u8[i].toString(16)).slice(-2);
          }
          return hex;
        });
      });
    }
    if (!Sha256Ctor || typeof file.slice !== "function") {
      return Promise.resolve("");
    }
    var hasher = new Sha256Ctor();
    var pos = 0;
    var stepSize = 1024 * 1024;
    function readNext() {
      if (pos >= file.size) return Promise.resolve(hasher.hex());
      var end = Math.min(pos + stepSize, file.size);
      var slice = file.slice(pos, end);
      var p = typeof slice.arrayBuffer === "function"
        ? slice.arrayBuffer()
        : new Promise(function (resolve, reject) {
            var r = new FileReader();
            r.onload = function () { resolve(r.result); };
            r.onerror = function () { reject(r.error); };
            r.readAsArrayBuffer(slice);
          });
      return p.then(function (buf) {
        hasher.update(new Uint8Array(buf));
        pos = end;
        return readNext();
      });
    }
    return readNext();
  }

  function makeCancelledError() {
    var err = new Error("Annulé");
    err.cancelled = true;
    return err;
  }

  function readSliceAsUint8(blob) {
    if (blob && typeof blob.arrayBuffer === "function") {
      return blob.arrayBuffer().then(function (buf) {
        return new Uint8Array(buf);
      });
    }
    return new Promise(function (resolve, reject) {
      var r = new FileReader();
      r.onload = function () { resolve(new Uint8Array(r.result)); };
      r.onerror = function () { reject(r.error || new Error("Lecture fichier échouée")); };
      r.readAsArrayBuffer(blob);
    });
  }

  function fetchWithTimeoutCtrl(url, options, timeoutMs, onCtrl) {
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    if (typeof onCtrl === "function") onCtrl(ctrl);
    var opts = Object.assign({}, options || {});
    if (ctrl) opts.signal = ctrl.signal;
    var timer = null;
    var timedOut = false;
    var timeoutPromise = null;
    if (timeoutMs && timeoutMs > 0) {
      timeoutPromise = new Promise(function (_resolve, reject) {
        timer = setTimeout(function () {
          timedOut = true;
          if (ctrl) {
            try { ctrl.abort(); } catch (_e) {}
          }
          var tErr = new Error("Délai dépassé (" + Math.round(timeoutMs / 1000) + " s)");
          tErr.timedOut = true;
          reject(tErr);
        }, timeoutMs);
      });
    }
    var fetchPromise = fetch(url, opts).finally(function () {
      if (timer) clearTimeout(timer);
      if (typeof onCtrl === "function") onCtrl(null);
    });
    if (!timeoutPromise) return fetchPromise;
    return Promise.race([fetchPromise, timeoutPromise]).catch(function (err) {
      if (timedOut) {
        var tErr = new Error("Délai dépassé (" + Math.round(timeoutMs / 1000) + " s)");
        tErr.timedOut = true;
        throw tErr;
      }
      throw err;
    });
  }

  function sendFileLanHttp(file, lanPeer, senderInfo, onEvent, options) {
    var opts = options || {};
    var connectTimeoutMs = Math.max(200, Number(opts.connectTimeoutMs) || LAN_CONNECT_TIMEOUT_MS);
    var chunkTimeoutMs = Math.max(500, Number(opts.chunkTimeoutMs) || LAN_CHUNK_TIMEOUT_MS);
    var chunkSize = Math.max(64 * 1024, Number(opts.chunkSize) || LAN_CHUNK_SIZE);
    var transferId = "lan_" + Date.now() + "_" + Math.floor(Math.random() * 100000);
    var emit = typeof onEvent === "function" ? onEvent : function () {};
    var ep = parseLanEndpoint(lanPeer.ip + ":" + (lanPeer.http_port || LAN_HTTP_PORT));
    if (!ep) {
      return {
        transferId: transferId,
        abort: function () {},
        promise: Promise.reject(new Error("Adresse IP LAN invalide ou non privée."))
      };
    }

    var baseUrl = "http://" + ep.ip + ":" + ep.port;
    var activeXhr = null;
    var activeCtrl = null;
    var aborted = false;
    var paused = false;
    var pausedBy = "";
    var pauseWaiters = [];
    var currentOffset = 0;
    var hashedBytes = 0;
    var activeHasher = null;
    var cancelledEmitted = false;
    var initStarted = false;
    var startedAt = Date.now();
    var lastEmit = 0;
    var lastBytes = 0;
    var lastTime = Date.now();
    var emaBps = 0;

    function waitForResume() {
      if (!paused || aborted) return Promise.resolve();
      return new Promise(function (resolve) {
        pauseWaiters.push(resolve);
      });
    }

    function wakePauseWaiters() {
      while (pauseWaiters.length > 0) {
        var w = pauseWaiters.shift();
        try { w(); } catch (_e) {}
      }
    }

    function rehashPrefix(limit) {
      if (!Sha256Ctor) {
        activeHasher = null;
        hashedBytes = limit;
        return Promise.resolve();
      }
      var h = new Sha256Ctor();
      var p = 0;
      function step() {
        if (aborted) return Promise.resolve();
        if (p >= limit) {
          activeHasher = h;
          hashedBytes = limit;
          return Promise.resolve();
        }
        var e = Math.min(p + chunkSize, limit);
        return readSliceAsUint8(file.slice(p, e)).then(function (u8) {
          if (u8.byteLength > 0) h.update(u8);
          p = e;
          return step();
        });
      }
      return step();
    }

    function baseHeaders(extra) {
      var h = {
        "X-NetDrop-Filename": encodeURIComponent(file.name),
        "X-NetDrop-RelPath": encodeURIComponent(file.name),
        "X-NetDrop-Size": String(file.size),
        "X-NetDrop-Total-Bytes": String(file.size),
        "X-NetDrop-Sender-Id": encodeURIComponent((senderInfo && senderInfo.deviceId) || ""),
        "X-NetDrop-Sender-Name": encodeURIComponent((senderInfo && senderInfo.deviceName) || "Android"),
        "X-NetDrop-Transfer-Id": encodeURIComponent(transferId),
        "X-NetDrop-Root-Name": encodeURIComponent(file.name),
        "X-NetDrop-Is-Folder": "0"
      };
      if (extra) {
        Object.keys(extra).forEach(function (k) { h[k] = extra[k]; });
      }
      return h;
    }

    function emitState(status, extra) {
      var payload = Object.assign({
        type: "transfer_progress",
        transfer_id: transferId,
        direction: "send",
        peer_id: lanPeer.device_id,
        peer_name: lanPeer.device_name || lanPeer.ip,
        item_name: file.name,
        total_bytes: file.size,
        transferred_bytes: 0,
        progress: 0,
        speed_mbps: 0,
        eta_seconds: null,
        status: status,
        transport: "lan_http"
      }, extra || {});
      emit(payload);
    }

    function emitCancelledOnce() {
      if (cancelledEmitted) return;
      cancelledEmitted = true;
      emitState("cancelled", { cancelled_by: "local" });
    }

    function emitFailedOnce(errMsg) {
      if (aborted || cancelledEmitted) return;
      emitState("failed", { error: errMsg });
    }

    function notifyServerCancel() {
      if (!initStarted) return;
      try {
        fetch(baseUrl + "/upload/cancel", {
          method: "POST",
          headers: baseHeaders()
        }).catch(function () {});
      } catch (_e) {}
    }

    function sendLegacyDirectUpload() {
      return new Promise(function (resolve, reject) {
        if (aborted) {
          emitCancelledOnce();
          reject(makeCancelledError());
          return;
        }
        var xhr = new XMLHttpRequest();
        activeXhr = xhr;
        xhr.open("POST", baseUrl + "/upload", true);
        xhr.timeout = chunkTimeoutMs;
        xhr.setRequestHeader("Content-Type", "application/octet-stream");
        var h = baseHeaders();
        Object.keys(h).forEach(function (k) { xhr.setRequestHeader(k, h[k]); });

        xhr.upload.onprogress = function (ev) {
          if (aborted || !ev.lengthComputable) return;
          var now = Date.now();
          if (ev.loaded < ev.total && now - lastEmit < LAN_PROGRESS_THROTTLE_MS) return;
          var dt = (now - lastTime) / 1000;
          if (dt >= 0.05) {
            var inst = Math.max(0, ev.loaded - lastBytes) / dt;
            emaBps = emaBps <= 0 ? inst : 0.35 * inst + 0.65 * emaBps;
            lastTime = now;
            lastBytes = ev.loaded;
          }
          lastEmit = now;
          var mbps = emaBps / (1024 * 1024);
          var eta = emaBps > 1024 ? Math.max(0, ev.total - ev.loaded) / emaBps : null;
          emitState("transferring", {
            transferred_bytes: ev.loaded,
            progress: ev.total > 0 ? ev.loaded / ev.total : 1,
            speed_mbps: mbps,
            eta_seconds: eta
          });
        };

        xhr.onload = function () {
          activeXhr = null;
          if (aborted) {
            emitCancelledOnce();
            reject(makeCancelledError());
            return;
          }
          var data = {};
          try { data = JSON.parse(xhr.responseText || "{}"); } catch (_e) {}
          if (xhr.status >= 200 && xhr.status < 300 && data.ok) {
            var durSec = Math.max(0.001, (Date.now() - startedAt) / 1000);
            var avgMbps = (file.size / (1024 * 1024)) / durSec;
            emitState("completed", {
              transferred_bytes: file.size,
              progress: 1,
              speed_mbps: avgMbps,
              avg_speed_mbps: Number(avgMbps.toFixed(2)),
              duration_seconds: Number(durSec.toFixed(3)),
              eta_seconds: 0
            });
            emit({
              type: "transfer_completed",
              transfer_id: transferId,
              direction: "send",
              peer_id: lanPeer.device_id,
              peer_name: lanPeer.device_name || lanPeer.ip,
              item_name: file.name,
              total_bytes: file.size,
              avg_speed_mbps: Number(avgMbps.toFixed(2)),
              duration_seconds: Number(durSec.toFixed(3)),
              transport: "lan_http"
            });
            resolve(data);
          } else {
            var errMsg = String(data.error || ("Erreur HTTP LAN " + xhr.status));
            emitFailedOnce(errMsg);
            reject(new Error(errMsg));
          }
        };

        xhr.onerror = function () {
          activeXhr = null;
          if (aborted) {
            emitCancelledOnce();
            reject(makeCancelledError());
            return;
          }
          var errMsg = "Connexion LAN impossible vers " + ep.ip + ":" + ep.port;
          emitFailedOnce(errMsg);
          reject(new Error(errMsg));
        };

        xhr.ontimeout = function () {
          activeXhr = null;
          if (aborted) {
            emitCancelledOnce();
            reject(makeCancelledError());
            return;
          }
          var errMsg = "Connexion LAN expirée vers " + ep.ip + ":" + ep.port;
          emitFailedOnce(errMsg);
          reject(new Error(errMsg));
        };

        xhr.onabort = function () {
          activeXhr = null;
          emitCancelledOnce();
          reject(makeCancelledError());
        };

        xhr.send(file);
      });
    }

    // Émission immédiate de l'état Connexion... avant toute opération réseau
    emitState("connecting");

    var promise = fetchWithTimeoutCtrl(
      baseUrl + "/ping",
      { method: "GET", cache: "no-store" },
      connectTimeoutMs,
      function (c) { activeCtrl = c; }
    )
      .then(function (pingResp) {
        if (aborted) throw makeCancelledError();
        if (!pingResp || !pingResp.ok) {
          throw new Error("PC LAN injoignable sur " + ep.ip + ":" + ep.port);
        }
        return fetchWithTimeoutCtrl(
          baseUrl + "/upload/init",
          { method: "POST", headers: baseHeaders() },
          connectTimeoutMs,
          function (c) { activeCtrl = c; }
        );
      })
      .then(function (initResp) {
        if (aborted) throw makeCancelledError();
        if (initResp.status === 404) {
          // Ancienne version PC sans /upload/init -> repli propre sans pré-hachage bloquant
          return sendLegacyDirectUpload().then(function (d) { return { __legacyDone: true, data: d }; });
        }
        if (!initResp.ok) {
          throw new Error("Initialisation LAN refusée (HTTP " + initResp.status + ")");
        }
        initStarted = true;
        startedAt = Date.now();
        lastTime = startedAt;
        emitState("transferring", { transferred_bytes: 0, progress: 0 });

        activeHasher = Sha256Ctor ? new Sha256Ctor() : null;
        hashedBytes = 0;
        currentOffset = 0;

        function pumpNextChunk() {
          if (aborted) throw makeCancelledError();
          if (paused) {
            return waitForResume().then(function () {
              return pumpNextChunk();
            });
          }
          if (currentOffset >= file.size) {
            return Promise.resolve(activeHasher ? activeHasher.hex() : "");
          }
          var sendOffset = currentOffset;
          var end = Math.min(sendOffset + chunkSize, file.size);
          var slice = file.slice(sendOffset, end);
          return readSliceAsUint8(slice).then(function (u8) {
            if (aborted) throw makeCancelledError();
            if (paused) {
              return waitForResume().then(function () {
                return pumpNextChunk();
              });
            }
            return fetchWithTimeoutCtrl(
              baseUrl + "/upload/chunk",
              {
                method: "POST",
                headers: baseHeaders({
                  "Content-Type": "application/octet-stream",
                  "X-NetDrop-Offset": String(sendOffset)
                }),
                body: u8
              },
              chunkTimeoutMs,
              function (c) { activeCtrl = c; }
            ).then(function (resp) {
              if (aborted) throw makeCancelledError();
              if (paused) {
                return waitForResume().then(function () {
                  return pumpNextChunk();
                });
              }
              if (!resp || !resp.ok) {
                throw new Error("Erreur envoi chunk LAN (HTTP " + (resp ? resp.status : "?") + ")");
              }
              if (activeHasher && u8.byteLength > 0 && hashedBytes === sendOffset) {
                activeHasher.update(u8);
                hashedBytes += u8.byteLength;
              }
              currentOffset = end;
              var now = Date.now();
              if (currentOffset >= file.size || now - lastEmit >= LAN_PROGRESS_THROTTLE_MS) {
                var dt = (now - lastTime) / 1000;
                if (dt >= 0.05) {
                  var inst = Math.max(0, currentOffset - lastBytes) / dt;
                  emaBps = emaBps <= 0 ? inst : 0.35 * inst + 0.65 * emaBps;
                  lastTime = now;
                  lastBytes = currentOffset;
                }
                lastEmit = now;
                var mbps = emaBps / (1024 * 1024);
                var eta = emaBps > 1024 ? Math.max(0, file.size - currentOffset) / emaBps : null;
                emitState("transferring", {
                  transferred_bytes: currentOffset,
                  progress: file.size > 0 ? currentOffset / file.size : 1,
                  speed_mbps: mbps,
                  eta_seconds: eta
                });
              }
              return pumpNextChunk();
            }).catch(function (chunkErr) {
              if (aborted) throw makeCancelledError();
              if (paused) {
                return waitForResume().then(function () {
                  return pumpNextChunk();
                });
              }
              throw chunkErr;
            });
          });
        }

        return pumpNextChunk().then(function (finalSha) {
          if (aborted) throw makeCancelledError();
          var finishHeaders = baseHeaders(finalSha ? { "X-NetDrop-Sha256": finalSha } : {});
          return fetchWithTimeoutCtrl(
            baseUrl + "/upload/finish",
            { method: "POST", headers: finishHeaders },
            chunkTimeoutMs,
            function (c) { activeCtrl = c; }
          ).then(function (finResp) {
            return finResp.json().catch(function () { return {}; }).then(function (data) {
              if (aborted) throw makeCancelledError();
              if (!finResp.ok || !data.ok) {
                throw new Error(String(data.error || ("Erreur finalisation LAN (HTTP " + finResp.status + ")")));
              }
              if (finalSha && data.sha256 && String(data.sha256).toLowerCase() !== finalSha.toLowerCase()) {
                throw new Error("Empreinte SHA-256 invalide après envoi LAN.");
              }
              var durSec = Math.max(0.001, (Date.now() - startedAt) / 1000);
              var avgMbps = (file.size / (1024 * 1024)) / durSec;
              emitState("completed", {
                transferred_bytes: file.size,
                progress: 1,
                speed_mbps: avgMbps,
                avg_speed_mbps: Number(avgMbps.toFixed(2)),
                duration_seconds: Number(durSec.toFixed(3)),
                eta_seconds: 0
              });
              emit({
                type: "transfer_completed",
                transfer_id: transferId,
                direction: "send",
                peer_id: lanPeer.device_id,
                peer_name: lanPeer.device_name || lanPeer.ip,
                item_name: file.name,
                total_bytes: file.size,
                avg_speed_mbps: Number(avgMbps.toFixed(2)),
                duration_seconds: Number(durSec.toFixed(3)),
                transport: "lan_http"
              });
              return data;
            });
          });
        });
      })
      .then(function (res) {
        if (res && res.__legacyDone) return res.data;
        return res;
      })
      .catch(function (err) {
        if (aborted || (err && err.cancelled)) {
          notifyServerCancel();
          emitCancelledOnce();
          throw makeCancelledError();
        }
        notifyServerCancel();
        var msg = (err && err.timedOut)
          ? ("Connexion LAN expirée (" + Math.round(connectTimeoutMs / 1000) + " s) vers " + ep.ip + ":" + ep.port)
          : String((err && err.message) || ("Connexion LAN impossible vers " + ep.ip + ":" + ep.port));
        emitFailedOnce(msg);
        throw new Error(msg);
      });

    return {
      transferId: transferId,
      pause: function () {
        if (aborted || paused || !initStarted) return false;
        paused = true;
        pausedBy = "local";
        if (activeCtrl) {
          try { activeCtrl.abort(); } catch (_e) {}
          activeCtrl = null;
        }
        emitState("paused", {
          paused_by: pausedBy,
          transferred_bytes: currentOffset,
          progress: file.size > 0 ? currentOffset / file.size : 0,
          speed_mbps: 0,
          eta_seconds: null
        });
        fetch(baseUrl + "/upload/pause", {
          method: "POST",
          headers: baseHeaders()
        }).catch(function () {});
        return true;
      },
      resume: function () {
        if (aborted || !paused) return Promise.resolve(false);
        return fetch(baseUrl + "/upload/resume", {
          method: "POST",
          headers: baseHeaders()
        })
          .then(function (resp) {
            return resp.json().catch(function () { return {}; });
          })
          .then(function (data) {
            if (aborted) return false;
            var srvOff = (data && typeof data.bytes_received === "number") ? data.bytes_received : currentOffset;
            srvOff = Math.max(0, Math.min(file.size, Math.floor(srvOff)));
            currentOffset = srvOff;
            var prep = (srvOff !== hashedBytes) ? rehashPrefix(srvOff) : Promise.resolve();
            return prep.then(function () {
              if (aborted) return false;
              paused = false;
              pausedBy = "";
              lastTime = Date.now();
              lastBytes = currentOffset;
              emaBps = 0;
              emitState("transferring", {
                transferred_bytes: currentOffset,
                progress: file.size > 0 ? currentOffset / file.size : 0,
                speed_mbps: 0,
                eta_seconds: null
              });
              wakePauseWaiters();
              return true;
            });
          })
          .catch(function () {
            if (aborted) return false;
            paused = false;
            pausedBy = "";
            lastTime = Date.now();
            lastBytes = currentOffset;
            emaBps = 0;
            emitState("transferring", {
              transferred_bytes: currentOffset,
              progress: file.size > 0 ? currentOffset / file.size : 0,
              speed_mbps: 0,
              eta_seconds: null
            });
            wakePauseWaiters();
            return true;
          });
      },
      abort: function () {
        if (aborted) return;
        aborted = true;
        paused = false;
        wakePauseWaiters();
        if (activeCtrl) {
          try { activeCtrl.abort(); } catch (_e) {}
          activeCtrl = null;
        }
        if (activeXhr) {
          try { activeXhr.abort(); } catch (_e) {}
          activeXhr = null;
        }
        notifyServerCancel();
        emitCancelledOnce();
      },
      promise: promise
    };
  }

  var api = {
    LAN_HTTP_PORT: LAN_HTTP_PORT,
    LAN_DISCOVERY_PORT: LAN_DISCOVERY_PORT,
    LAN_CONNECT_TIMEOUT_MS: LAN_CONNECT_TIMEOUT_MS,
    LAN_CHUNK_SIZE: LAN_CHUNK_SIZE,
    isPrivateLanHost: isPrivateLanHost,
    parseLanEndpoint: parseLanEndpoint,
    pingLanPeer: pingLanPeer,
    discoverLanPeers: discoverLanPeers,
    sendFileLanHttp: sendFileLanHttp
  };

  if (typeof root !== "undefined") {
    root.NetDropLan = api;
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
