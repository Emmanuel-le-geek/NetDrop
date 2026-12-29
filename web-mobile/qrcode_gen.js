/* NetDrop — Générateur QR Code 100 % local (zéro dépendance, zéro API externe).
 * Mode Byte (UTF-8), Correction d'erreur niveau M (ECC M), Versions 1 à 10 (jusqu'à 213 octets UTF-8).
 * Suffisant pour les URLs /drop/{session_id} et http://<ip>:<port>/?token=<token>.
 */
(function (root) {
  "use strict";

  // Tables Galois GF(256) polynôme 0x11d
  var EXP = new Uint8Array(512);
  var LOG = new Uint8Array(256);
  (function initGf() {
    var x = 1;
    for (var i = 0; i < 255; i++) {
      EXP[i] = x;
      LOG[x] = i;
      x = x << 1;
      if (x & 0x100) x ^= 0x11d;
    }
    for (var j = 255; j < 512; j++) {
      EXP[j] = EXP[j - 255];
    }
  })();

  function gfMul(a, b) {
    if (a === 0 || b === 0) return 0;
    return EXP[LOG[a] + LOG[b]];
  }

  function rsGeneratorPoly(degree) {
    var poly = [1];
    for (var i = 0; i < degree; i++) {
      var next = new Array(poly.length + 1).fill(0);
      var factor = EXP[i];
      for (var j = 0; j < poly.length; j++) {
        next[j] ^= poly[j];
        next[j + 1] ^= gfMul(poly[j], factor);
      }
      poly = next;
    }
    return poly;
  }

  function rsComputeEc(data, ecLen) {
    var gen = rsGeneratorPoly(ecLen);
    var res = new Uint8Array(data.length + ecLen);
    res.set(data, 0);
    for (var i = 0; i < data.length; i++) {
      var coef = res[i];
      if (coef !== 0) {
        for (var j = 1; j < gen.length; j++) {
          res[i + j] ^= gfMul(gen[j], coef);
        }
      }
    }
    return res.slice(data.length);
  }

  // Paramètres ECC niveau M pour Versions 1..10 :
  // [version, totalCodewords, ecPerBlock, numBlocksGroup1, dataPerBlockG1, numBlocksGroup2, dataPerBlockG2, alignCoords]
  var VER_TABLE_M = [
    null,
    [1,  26, 10, 1, 16, 0,  0, []],
    [2,  44, 16, 1, 28, 0,  0, [6, 18]],
    [3,  70, 26, 1, 44, 0,  0, [6, 22]],
    [4, 100, 18, 2, 32, 0,  0, [6, 26]],
    [5, 134, 24, 2, 43, 0,  0, [6, 30]],
    [6, 172, 16, 4, 27, 0,  0, [6, 34]],
    [7, 196, 18, 4, 31, 0,  0, [6, 22, 38]],
    [8, 242, 22, 2, 38, 2, 39, [6, 24, 42]],
    [9, 292, 22, 3, 36, 2, 37, [6, 26, 46]],
    [10,346, 26, 4, 43, 1, 44, [6, 28, 50]]
  ];

  // Format information bits précalculés pour ECC M (00) et masque 0..7 (après XOR 0x5412)
  var FORMAT_INFO_M = [
    0x5412, 0x5125, 0x5e7c, 0x5b4b, 0x45f9, 0x40ce, 0x4f97, 0x4aa0
  ];

  var VERSION_INFO = {
    7: 0x07c94, 8: 0x085bc, 9: 0x09a99, 10: 0x0a4d3
  };

  function utf8Bytes(str) {
    if (typeof TextEncoder !== "undefined") {
      return Array.from(new TextEncoder().encode(String(str || "")));
    }
    var out = [];
    var s = unescape(encodeURIComponent(String(str || "")));
    for (var i = 0; i < s.length; i++) out.push(s.charCodeAt(i));
    return out;
  }

  function pickVersion(byteLen) {
    for (var v = 1; v <= 10; v++) {
      var spec = VER_TABLE_M[v];
      var dataCap = spec[3] * spec[4] + spec[5] * spec[6];
      var countBits = v <= 9 ? 8 : 16;
      var headerBits = 4 + countBits;
      if (headerBits + byteLen * 8 <= dataCap * 8) return v;
    }
    throw new Error("Texte QR trop long (" + byteLen + " octets).");
  }

  function buildDataCodewords(bytes, version) {
    var spec = VER_TABLE_M[version];
    var dataCap = spec[3] * spec[4] + spec[5] * spec[6];
    var bits = [];
    function pushBits(val, len) {
      for (var i = len - 1; i >= 0; i--) bits.push((val >>> i) & 1);
    }
    pushBits(0b0100, 4); // Byte mode
    pushBits(bytes.length, version <= 9 ? 8 : 16);
    for (var b = 0; b < bytes.length; b++) pushBits(bytes[b], 8);

    var maxBits = dataCap * 8;
    var termLen = Math.min(4, maxBits - bits.length);
    pushBits(0, termLen);
    while (bits.length % 8 !== 0) bits.push(0);

    var codewords = [];
    for (var i = 0; i < bits.length; i += 8) {
      var cw = 0;
      for (var k = 0; k < 8; k++) cw = (cw << 1) | bits[i + k];
      codewords.push(cw);
    }
    var padSeq = [0xec, 0x11];
    var pi = 0;
    while (codewords.length < dataCap) {
      codewords.push(padSeq[pi % 2]);
      pi++;
    }
    return new Uint8Array(codewords);
  }

  function interleaveBlocks(dataCw, version) {
    var spec = VER_TABLE_M[version];
    var ecLen = spec[2];
    var g1Count = spec[3], g1Len = spec[4];
    var g2Count = spec[5], g2Len = spec[6];
    var dataBlocks = [];
    var ecBlocks = [];
    var offset = 0;
    var i;
    for (i = 0; i < g1Count; i++) {
      var blk1 = dataCw.slice(offset, offset + g1Len);
      offset += g1Len;
      dataBlocks.push(blk1);
      ecBlocks.push(rsComputeEc(blk1, ecLen));
    }
    for (i = 0; i < g2Count; i++) {
      var blk2 = dataCw.slice(offset, offset + g2Len);
      offset += g2Len;
      dataBlocks.push(blk2);
      ecBlocks.push(rsComputeEc(blk2, ecLen));
    }
    var maxDataLen = Math.max(g1Len, g2Len);
    var out = [];
    for (var col = 0; col < maxDataLen; col++) {
      for (i = 0; i < dataBlocks.length; i++) {
        if (col < dataBlocks[i].length) out.push(dataBlocks[i][col]);
      }
    }
    for (var ecol = 0; ecol < ecLen; ecol++) {
      for (i = 0; i < ecBlocks.length; i++) out.push(ecBlocks[i][ecol]);
    }
    return out;
  }

  function makeMatrix(version) {
    var size = version * 4 + 17;
    var m = [];
    var reserved = [];
    for (var r = 0; r < size; r++) {
      m.push(new Int8Array(size));
      reserved.push(new Uint8Array(size));
    }
    return { size: size, m: m, res: reserved };
  }

  function setMod(mat, r, c, dark, isReserved) {
    if (r < 0 || c < 0 || r >= mat.size || c >= mat.size) return;
    mat.m[r][c] = dark ? 1 : 0;
    if (isReserved) mat.res[r][c] = 1;
  }

  function drawFinder(mat, tr, tc) {
    for (var r = -1; r <= 7; r++) {
      for (var c = -1; c <= 7; c++) {
        var rr = tr + r, cc = tc + c;
        if (rr < 0 || cc < 0 || rr >= mat.size || cc >= mat.size) continue;
        var inOuter = r >= 0 && r <= 6 && c >= 0 && c <= 6;
        var dark = inOuter && (
          r === 0 || r === 6 || c === 0 || c === 6 ||
          (r >= 2 && r <= 4 && c >= 2 && c <= 4)
        );
        setMod(mat, rr, cc, dark, true);
      }
    }
  }

  function drawAlignment(mat, cr, cc) {
    for (var r = -2; r <= 2; r++) {
      for (var c = -2; c <= 2; c++) {
        var dist = Math.max(Math.abs(r), Math.abs(c));
        setMod(mat, cr + r, cc + c, dist === 2 || dist === 0, true);
      }
    }
  }

  function setupFixedPatterns(mat, version) {
    var sz = mat.size;
    drawFinder(mat, 0, 0);
    drawFinder(mat, 0, sz - 7);
    drawFinder(mat, sz - 7, 0);

    // Timing patterns
    for (var i = 8; i < sz - 8; i++) {
      setMod(mat, 6, i, i % 2 === 0, true);
      setMod(mat, i, 6, i % 2 === 0, true);
    }

    // Alignment patterns
    var coords = VER_TABLE_M[version][7];
    for (var a = 0; a < coords.length; a++) {
      for (var b = 0; b < coords.length; b++) {
        var r = coords[a], c = coords[b];
        if ((a === 0 && b === 0) || (a === 0 && b === coords.length - 1) || (a === coords.length - 1 && b === 0)) continue;
        drawAlignment(mat, r, c);
      }
    }

    // Dark module
    setMod(mat, 4 * version + 9, 8, true, true);

    // Reserve format info spots
    for (var f = 0; f < 9; f++) {
      if (f !== 6) {
        mat.res[8][f] = 1;
        mat.res[f][8] = 1;
      }
    }
    for (var f2 = 0; f2 < 8; f2++) {
      mat.res[8][sz - 1 - f2] = 1;
      if (f2 < 7) mat.res[sz - 1 - f2][8] = 1;
    }

    // Version info (>= 7)
    if (version >= 7) {
      var vBits = VERSION_INFO[version];
      for (var vi = 0; vi < 18; vi++) {
        var bit = ((vBits >>> vi) & 1) === 1;
        var row = Math.floor(vi / 3);
        var col = sz - 11 + (vi % 3);
        setMod(mat, row, col, bit, true);
        setMod(mat, col, row, bit, true);
      }
    }
  }

  function placeDataBits(mat, codewords) {
    var sz = mat.size;
    var bitIdx = 0;
    var totalBits = codewords.length * 8;
    var up = true;
    for (var col = sz - 1; col >= 1; col -= 2) {
      if (col === 6) col--;
      for (var step = 0; step < sz; step++) {
        var r = up ? (sz - 1 - step) : step;
        for (var dx = 0; dx < 2; dx++) {
          var c = col - dx;
          if (mat.res[r][c]) continue;
          var dark = false;
          if (bitIdx < totalBits) {
            dark = ((codewords[bitIdx >>> 3] >>> (7 - (bitIdx & 7))) & 1) === 1;
            bitIdx++;
          }
          mat.m[r][c] = dark ? 1 : 0;
        }
      }
      up = !up;
    }
  }

  function maskFn(maskId, r, c) {
    switch (maskId) {
      case 0: return (r + c) % 2 === 0;
      case 1: return r % 2 === 0;
      case 2: return c % 3 === 0;
      case 3: return (r + c) % 3 === 0;
      case 4: return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0;
      case 5: return ((r * c) % 2) + ((r * c) % 3) === 0;
      case 6: return (((r * c) % 2) + ((r * c) % 3)) % 2 === 0;
      default: return (((r + c) % 2) + ((r * c) % 3)) % 2 === 0;
    }
  }

  function writeFormatInfo(mat, maskId) {
    var bits = FORMAT_INFO_M[maskId];
    var sz = mat.size;
    for (var i = 0; i < 15; i++) {
      var dark = ((bits >>> i) & 1) === 1;
      if (i < 6) mat.m[i][8] = dark ? 1 : 0;
      else if (i < 8) mat.m[i + 1][8] = dark ? 1 : 0;
      else mat.m[sz - 15 + i][8] = dark ? 1 : 0;

      if (i < 8) mat.m[8][sz - 1 - i] = dark ? 1 : 0;
      else if (i < 9) mat.m[8][15 - i] = dark ? 1 : 0;
      else mat.m[8][14 - i] = dark ? 1 : 0;
    }
  }

  function penaltyScore(mat) {
    var sz = mat.size;
    var score = 0;
    var r, c, run, prev;
    for (r = 0; r < sz; r++) {
      run = 1; prev = mat.m[r][0];
      for (c = 1; c < sz; c++) {
        if (mat.m[r][c] === prev) {
          run++;
          if (run === 5) score += 3;
          else if (run > 5) score += 1;
        } else { prev = mat.m[r][c]; run = 1; }
      }
    }
    for (c = 0; c < sz; c++) {
      run = 1; prev = mat.m[0][c];
      for (r = 1; r < sz; r++) {
        if (mat.m[r][c] === prev) {
          run++;
          if (run === 5) score += 3;
          else if (run > 5) score += 1;
        } else { prev = mat.m[r][c]; run = 1; }
      }
    }
    for (r = 0; r < sz - 1; r++) {
      for (c = 0; c < sz - 1; c++) {
        var v = mat.m[r][c];
        if (v === mat.m[r][c + 1] && v === mat.m[r + 1][c] && v === mat.m[r + 1][c + 1]) score += 3;
      }
    }
    return score;
  }

  function encodeMatrix(text) {
    var bytes = utf8Bytes(text);
    var version = pickVersion(bytes.length);
    var dataCw = buildDataCodewords(bytes, version);
    var fullCw = interleaveBlocks(dataCw, version);

    var bestMat = null;
    var bestScore = Infinity;
    for (var maskId = 0; maskId < 8; maskId++) {
      var mat = makeMatrix(version);
      setupFixedPatterns(mat, version);
      placeDataBits(mat, fullCw);
      for (var r = 0; r < mat.size; r++) {
        for (var c = 0; c < mat.size; c++) {
          if (!mat.res[r][c] && maskFn(maskId, r, c)) {
            mat.m[r][c] ^= 1;
          }
        }
      }
      writeFormatInfo(mat, maskId);
      var sc = penaltyScore(mat);
      if (sc < bestScore) {
        bestScore = sc;
        bestMat = mat;
      }
    }
    return bestMat;
  }

  function toSvg(text, sizePx) {
    var mat = encodeMatrix(text);
    var quiet = 4;
    var total = mat.size + quiet * 2;
    var px = Number(sizePx) > 0 ? Number(sizePx) : 220;
    var dParts = [];
    for (var r = 0; r < mat.size; r++) {
      for (var c = 0; c < mat.size; c++) {
        if (mat.m[r][c]) {
          dParts.push("M" + (c + quiet) + "," + (r + quiet) + "h1v1h-1z");
        }
      }
    }
    return (
      '<svg xmlns="http://www.w3.org/2000/svg" width="' + px + '" height="' + px +
      '" viewBox="0 0 ' + total + " " + total + '" shape-rendering="crispEdges" role="img" aria-label="QR Code">' +
      '<rect width="' + total + '" height="' + total + '" fill="#FFFFFF"/>' +
      '<path d="' + dParts.join("") + '" fill="#0B0F17"/>' +
      "</svg>"
    );
  }

  var api = {
    encodeMatrix: encodeMatrix,
    toSvg: toSvg
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (typeof root !== "undefined") {
    root.NetDropQR = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
