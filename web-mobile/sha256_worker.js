/* NetDrop — Web Worker dédié au calcul SHA-256 streaming hors thread principal */
"use strict";

importScripts("sha256.js");

var hashers = new Map();

self.onmessage = function (ev) {
  var msg = ev.data || {};
  var cmd = msg.cmd;
  var id = msg.id;

  try {
    if (cmd === "init") {
      hashers.set(id, new self.StreamingSha256());
      return;
    }
    if (cmd === "update") {
      var h = hashers.get(id);
      if (h && msg.buf) {
        h.update(new Uint8Array(msg.buf));
      }
      return;
    }
    if (cmd === "digest") {
      var hd = hashers.get(id);
      var hex = hd ? hd.hex() : "";
      hashers.delete(id);
      self.postMessage({ id: id, ok: true, hex: hex });
      return;
    }
    if (cmd === "dispose") {
      hashers.delete(id);
    }
  } catch (err) {
    hashers.delete(id);
    self.postMessage({
      id: id,
      ok: false,
      error: String((err && err.message) || err || "SHA-256 Worker error")
    });
  }
};
