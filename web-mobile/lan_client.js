/* NetDrop Mobile — Découverte LAN & transfert direct HTTP/TCP (100 % hors ligne) */
(function (root) {
  "use strict";

  var LAN_HTTP_PORT = 47891;
  var LAN_DISCOVERY_PORT = 47890;
  var LAN_PROGRESS_THROTTLE_MS = 200;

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

  function sendFileLanHttp(file, lanPeer, senderInfo, onEvent) {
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

    var xhr = null;
    var aborted = false;
    var startedAt = Date.now();
    var lastEmit = 0;
    var lastBytes = 0;
    var lastTime = Date.now();
    var emaBps = 0;

    emit({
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
      status: "connecting",
      transport: "lan_http"
    });

    var promise = computeBlobSha256(file).then(function (shaHex) {
      if (aborted) throw new Error("Annulé");
      startedAt = Date.now();
      lastTime = startedAt;
      return new Promise(function (resolve, reject) {
        xhr = new XMLHttpRequest();
        xhr.open("POST", "http://" + ep.ip + ":" + ep.port + "/upload", true);
        xhr.setRequestHeader("Content-Type", "application/octet-stream");
        xhr.setRequestHeader("X-NetDrop-Filename", encodeURIComponent(file.name));
        xhr.setRequestHeader("X-NetDrop-RelPath", encodeURIComponent(file.name));
        xhr.setRequestHeader("X-NetDrop-Size", String(file.size));
        xhr.setRequestHeader("X-NetDrop-Sender-Id", encodeURIComponent((senderInfo && senderInfo.deviceId) || ""));
        xhr.setRequestHeader("X-NetDrop-Sender-Name", encodeURIComponent((senderInfo && senderInfo.deviceName) || "Android"));
        xhr.setRequestHeader("X-NetDrop-Transfer-Id", encodeURIComponent(transferId));
        xhr.setRequestHeader("X-NetDrop-Root-Name", encodeURIComponent(file.name));
        xhr.setRequestHeader("X-NetDrop-Is-Folder", "0");
        if (shaHex) {
          xhr.setRequestHeader("X-NetDrop-Sha256", shaHex);
        }

        xhr.upload.onprogress = function (ev) {
          if (!ev.lengthComputable) return;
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
          emit({
            type: "transfer_progress",
            transfer_id: transferId,
            direction: "send",
            peer_id: lanPeer.device_id,
            peer_name: lanPeer.device_name || lanPeer.ip,
            item_name: file.name,
            total_bytes: ev.total,
            transferred_bytes: ev.loaded,
            progress: ev.total > 0 ? ev.loaded / ev.total : 1,
            speed_mbps: mbps,
            eta_seconds: eta,
            status: "transferring",
            transport: "lan_http"
          });
        };

        xhr.onload = function () {
          var data = {};
          try { data = JSON.parse(xhr.responseText || "{}"); } catch (_e) {}
          if (xhr.status >= 200 && xhr.status < 300 && data.ok) {
            if (shaHex && data.sha256 && String(data.sha256).toLowerCase() !== shaHex.toLowerCase()) {
              var mismatch = "Empreinte SHA-256 invalide après envoi LAN.";
              emit({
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
                status: "failed",
                error: mismatch,
                transport: "lan_http"
              });
              reject(new Error(mismatch));
              return;
            }
            var durSec = Math.max(0.001, (Date.now() - startedAt) / 1000);
            var avgMbps = (file.size / (1024 * 1024)) / durSec;
            emit({
              type: "transfer_progress",
              transfer_id: transferId,
              direction: "send",
              peer_id: lanPeer.device_id,
              peer_name: lanPeer.device_name || lanPeer.ip,
              item_name: file.name,
              total_bytes: file.size,
              transferred_bytes: file.size,
              progress: 1,
              speed_mbps: avgMbps,
              avg_speed_mbps: Number(avgMbps.toFixed(2)),
              duration_seconds: Number(durSec.toFixed(3)),
              eta_seconds: 0,
              status: "completed",
              transport: "lan_http"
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
            emit({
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
              status: "failed",
              error: errMsg,
              transport: "lan_http"
            });
            reject(new Error(errMsg));
          }
        };

        xhr.onerror = function () {
          var errMsg = "Connexion LAN impossible vers " + ep.ip + ":" + ep.port;
          emit({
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
            status: "failed",
            error: errMsg,
            transport: "lan_http"
          });
          reject(new Error(errMsg));
        };

        xhr.onabort = function () {
          emit({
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
            status: "cancelled",
            transport: "lan_http"
          });
          reject(new Error("Annulé"));
        };

        xhr.send(file);
      });
    });

    return {
      transferId: transferId,
      abort: function () {
        aborted = true;
        if (xhr) {
          try { xhr.abort(); } catch (_e) {}
        }
      },
      promise: promise
    };
  }

  var api = {
    LAN_HTTP_PORT: LAN_HTTP_PORT,
    LAN_DISCOVERY_PORT: LAN_DISCOVERY_PORT,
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
