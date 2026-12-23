/* NetDrop — Pure-JS incremental SHA-256 (FIPS 180-4) for WebView & Node.js */
(function (root) {
  "use strict";

  var K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
  ]);

  function rotr(x, n) {
    return (x >>> n) | (x << (32 - n));
  }

  function StreamingSha256() {
    this._h = new Uint32Array([
      0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19
    ]);
    this._w = new Uint32Array(64);
    this._buf = new Uint8Array(64);
    this._bufLen = 0;
    this._totalLen = 0;
    this._finished = false;
    this._digestHex = "";
  }

  StreamingSha256.prototype._compress = function (block, offset) {
    var w = this._w;
    var h = this._h;
    var i;
    for (i = 0; i < 16; i++) {
      var j = offset + i * 4;
      w[i] =
        ((block[j] << 24) | (block[j + 1] << 16) | (block[j + 2] << 8) | block[j + 3]) >>> 0;
    }
    for (i = 16; i < 64; i++) {
      var w15 = w[i - 15];
      var w2 = w[i - 2];
      var s0 = (rotr(w15, 7) ^ rotr(w15, 18) ^ (w15 >>> 3)) >>> 0;
      var s1 = (rotr(w2, 17) ^ rotr(w2, 19) ^ (w2 >>> 10)) >>> 0;
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }

    var a = h[0], b = h[1], c = h[2], d = h[3];
    var e = h[4], f = h[5], g = h[6], hh = h[7];

    for (i = 0; i < 64; i++) {
      var S1 = (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) >>> 0;
      var ch = ((e & f) ^ (~e & g)) >>> 0;
      var temp1 = (hh + S1 + ch + K[i] + w[i]) >>> 0;
      var S0 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) >>> 0;
      var maj = ((a & b) ^ (a & c) ^ (b & c)) >>> 0;
      var temp2 = (S0 + maj) >>> 0;

      hh = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }

    h[0] = (h[0] + a) >>> 0;
    h[1] = (h[1] + b) >>> 0;
    h[2] = (h[2] + c) >>> 0;
    h[3] = (h[3] + d) >>> 0;
    h[4] = (h[4] + e) >>> 0;
    h[5] = (h[5] + f) >>> 0;
    h[6] = (h[6] + g) >>> 0;
    h[7] = (h[7] + hh) >>> 0;
  };

  StreamingSha256.prototype.update = function (data) {
    if (this._finished) {
      throw new Error("StreamingSha256 already finalized");
    }
    var bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
    var offset = 0;
    var len = bytes.length;
    if (len === 0) {
      return this;
    }
    this._totalLen += len;

    if (this._bufLen > 0) {
      var need = 64 - this._bufLen;
      var take = len < need ? len : need;
      this._buf.set(bytes.subarray(0, take), this._bufLen);
      this._bufLen += take;
      offset += take;
      if (this._bufLen === 64) {
        this._compress(this._buf, 0);
        this._bufLen = 0;
      }
    }

    while (offset + 64 <= len) {
      this._compress(bytes, offset);
      offset += 64;
    }

    if (offset < len) {
      this._buf.set(bytes.subarray(offset), 0);
      this._bufLen = len - offset;
    }
    return this;
  };

  StreamingSha256.prototype.hex = function () {
    if (this._finished) {
      return this._digestHex;
    }
    this._finished = true;

    var totalBits = this._totalLen * 8;
    var hi = Math.floor(totalBits / 4294967296) >>> 0;
    var lo = totalBits >>> 0;

    var pad = new Uint8Array(this._bufLen < 56 ? 64 - this._bufLen : 128 - this._bufLen);
    pad[0] = 0x80;
    var dv = new DataView(pad.buffer);
    dv.setUint32(pad.length - 8, hi, false);
    dv.setUint32(pad.length - 4, lo, false);

    // Manually feed padding without mutating _totalLen
    var buf = this._buf;
    var bufLen = this._bufLen;
    var off = 0;
    if (bufLen > 0) {
      var take = 64 - bufLen;
      buf.set(pad.subarray(0, take), bufLen);
      this._compress(buf, 0);
      off = take;
    }
    while (off + 64 <= pad.length) {
      this._compress(pad, off);
      off += 64;
    }

    var out = "";
    for (var i = 0; i < 8; i++) {
      out += ("00000000" + this._h[i].toString(16)).slice(-8);
    }
    this._digestHex = out;
    return out;
  };

  if (typeof root !== "undefined") {
    root.StreamingSha256 = StreamingSha256;
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { StreamingSha256: StreamingSha256 };
  }
})(typeof window !== "undefined" ? window : globalThis);
