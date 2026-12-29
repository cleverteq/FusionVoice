'use strict';
/* QR code generator for the two-factor set-up (no library, no network): byte mode, error correction level M, versions 1-10.
   window.CQQR.matrix(text) -> rows of 0/1; window.CQQR.svg(text, px) -> an SVG element. */
(function (root) {
  var EC = {           // version -> [total codewords, EC codewords per block, [[blocks, data codewords per block], ...]]   (level M)
    1: [26, 10, [[1, 16]]], 2: [44, 16, [[1, 28]]], 3: [70, 26, [[1, 44]]], 4: [100, 18, [[2, 32]]], 5: [134, 24, [[2, 43]]], 6: [172, 16, [[4, 27]]],
    7: [196, 18, [[4, 31]]], 8: [242, 22, [[2, 38], [2, 39]]], 9: [292, 22, [[3, 36], [2, 37]]], 10: [346, 26, [[4, 43], [1, 44]]]
  };
  var ALIGN = { 1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50] };
  var VERSION_BITS = { 7: 0x07C94, 8: 0x085BC, 9: 0x09A99, 10: 0x0A4D3 };

  // ---- Galois field 256 (x^8 + x^4 + x^3 + x^2 + 1) and Reed-Solomon
  var EXP = new Array(512), LOG = new Array(256);
  (function () { var x = 1; for (var i = 0; i < 255; i++) { EXP[i] = x; LOG[x] = i; x <<= 1; if (x & 0x100) x ^= 0x11d; } for (var j = 255; j < 512; j++) EXP[j] = EXP[j - 255]; })();
  function gmul(a, b) { return a === 0 || b === 0 ? 0 : EXP[LOG[a] + LOG[b]]; }
  function rsGenerator(n) {
    var g = [1];
    for (var i = 0; i < n; i++) {
      var next = new Array(g.length + 1);
      for (var k = 0; k < next.length; k++) next[k] = 0;
      for (var j = 0; j < g.length; j++) { next[j] ^= g[j]; next[j + 1] ^= gmul(g[j], EXP[i]); }
      g = next;
    }
    return g;      // highest power first
  }
  function rsRemainder(data, n) {
    var gen = rsGenerator(n), res = [], i;
    for (i = 0; i < n; i++) res.push(0);
    for (i = 0; i < data.length; i++) {
      var factor = data[i] ^ res.shift();
      res.push(0);
      for (var j = 0; j < n; j++) res[j] ^= gmul(gen[j + 1], factor);
    }
    return res;
  }

  function utf8(text) {
    var out = [];
    for (var i = 0; i < text.length; i++) {
      var c = text.charCodeAt(i);
      if (c >= 0xD800 && c < 0xDC00 && i + 1 < text.length) { c = 0x10000 + ((c - 0xD800) << 10) + (text.charCodeAt(++i) - 0xDC00); }
      if (c < 0x80) out.push(c);
      else if (c < 0x800) out.push(0xC0 | (c >> 6), 0x80 | (c & 63));
      else if (c < 0x10000) out.push(0xE0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
      else out.push(0xF0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    }
    return out;
  }

  function dataCodewords(version) { var e = EC[version], n = 0; e[2].forEach(function (g) { n += g[0] * g[1]; }); return n; }

  function pickVersion(len) {
    for (var v = 1; v <= 10; v++) {
      var bits = 4 + (v < 10 ? 8 : 16) + 8 * len;
      if (bits <= dataCodewords(v) * 8) return v;
    }
    throw new Error('text too long for the QR code (max 213 bytes)');
  }

  function encodeData(bytes, version) {
    var bits = [];
    function put(val, n) { for (var i = n - 1; i >= 0; i--) bits.push((val >>> i) & 1); }
    put(4, 4);                                           // byte mode
    put(bytes.length, version < 10 ? 8 : 16);
    bytes.forEach(function (b) { put(b, 8); });
    var cap = dataCodewords(version) * 8;
    for (var t = 0; t < 4 && bits.length < cap; t++) bits.push(0);
    while (bits.length % 8) bits.push(0);
    var words = [];
    for (var i = 0; i < bits.length; i += 8) { var w = 0; for (var k = 0; k < 8; k++) w = (w << 1) | bits[i + k]; words.push(w); }
    for (var pad = 0xEC; words.length < dataCodewords(version); pad ^= 0xEC ^ 0x11) words.push(pad);
    return words;
  }

  function interleave(words, version) {
    var e = EC[version], ecLen = e[1], blocks = [], pos = 0;
    e[2].forEach(function (g) { for (var b = 0; b < g[0]; b++) { blocks.push(words.slice(pos, pos + g[1])); pos += g[1]; } });
    var ecs = blocks.map(function (b) { return rsRemainder(b, ecLen); });
    var out = [], maxLen = 0;
    blocks.forEach(function (b) { if (b.length > maxLen) maxLen = b.length; });
    for (var i = 0; i < maxLen; i++) blocks.forEach(function (b) { if (i < b.length) out.push(b[i]); });
    for (var j = 0; j < ecLen; j++) ecs.forEach(function (b) { out.push(b[j]); });
    return out;
  }

  function bch(value, poly, bitsLen, shift) {
    var v = value << shift;
    for (var i = bitsLen - 1; i >= shift; i--) if ((v >>> i) & 1) v ^= poly << (i - shift);
    return (value << shift) | v;
  }
  function formatBits(mask) { return (bch((0 << 3) | mask, 0x537, 15, 10)) ^ 0x5412; }     // level M = 00

  function build(version, codewords) {
    var size = 17 + 4 * version, m = [], fn = [], i, j;
    for (i = 0; i < size; i++) { m.push(new Array(size).fill(0)); fn.push(new Array(size).fill(false)); }
    function set(r, c, v) { m[r][c] = v ? 1 : 0; fn[r][c] = true; }
    function finder(r, c) {
      for (var dr = -1; dr <= 7; dr++) for (var dc = -1; dc <= 7; dc++) {
        var rr = r + dr, cc = c + dc;
        if (rr < 0 || cc < 0 || rr >= size || cc >= size) continue;
        var inside = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
        var dark = inside && (dr === 0 || dr === 6 || dc === 0 || dc === 6 || (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4));
        set(rr, cc, dark);
      }
    }
    finder(0, 0); finder(0, size - 7); finder(size - 7, 0);
    for (i = 8; i < size - 8; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }                    // timing
    var al = ALIGN[version];
    for (i = 0; i < al.length; i++) for (j = 0; j < al.length; j++) {
      if ((i === 0 && j === 0) || (i === 0 && j === al.length - 1) || (i === al.length - 1 && j === 0)) continue;
      for (var dr = -2; dr <= 2; dr++) for (var dc = -2; dc <= 2; dc++) set(al[i] + dr, al[j] + dc, Math.max(Math.abs(dr), Math.abs(dc)) !== 1);
    }
    set(size - 8, 8, true);                                                                                // the dark module
    for (i = 0; i < 9; i++) { if (!fn[8][i]) set(8, i, false); if (!fn[i][8]) set(i, 8, false); }          // reserve the format areas
    for (i = 0; i < 8; i++) { if (!fn[8][size - 1 - i]) set(8, size - 1 - i, false); if (!fn[size - 1 - i][8]) set(size - 1 - i, 8, false); }
    if (version >= 7) for (i = 0; i < 6; i++) for (j = 0; j < 3; j++) { set(i, size - 11 + j, false); set(size - 11 + j, i, false); }
    // data bits, zig-zag from the bottom right, skipping the timing column
    var bits = [], k;
    codewords.forEach(function (w) { for (k = 7; k >= 0; k--) bits.push((w >>> k) & 1); });
    var rem = { 1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7 }[version] || 0;
    for (k = 0; k < rem; k++) bits.push(0);
    var idx = 0, up = true;
    for (var col = size - 1; col > 0; col -= 2) {
      if (col === 6) col = 5;
      for (var n = 0; n < size; n++) {
        var r = up ? size - 1 - n : n;
        for (var cc = 0; cc < 2; cc++) {
          var c = col - cc;
          if (!fn[r][c]) { m[r][c] = idx < bits.length ? bits[idx] : 0; idx++; }
        }
      }
      up = !up;
    }
    return { m: m, fn: fn, size: size };
  }

  var MASKS = [
    function (r, c) { return (r + c) % 2 === 0; }, function (r) { return r % 2 === 0; }, function (r, c) { return c % 3 === 0; }, function (r, c) { return (r + c) % 3 === 0; },
    function (r, c) { return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0; }, function (r, c) { return (r * c) % 2 + (r * c) % 3 === 0; },
    function (r, c) { return ((r * c) % 2 + (r * c) % 3) % 2 === 0; }, function (r, c) { return ((r + c) % 2 + (r * c) % 3) % 2 === 0; }
  ];

  function applyMask(b, mask, version) {
    var size = b.size, out = [], r, c;
    for (r = 0; r < size; r++) { out.push(b.m[r].slice()); }
    for (r = 0; r < size; r++) for (c = 0; c < size; c++) if (!b.fn[r][c] && MASKS[mask](r, c)) out[r][c] ^= 1;
    var f = formatBits(mask), i;
    function bit(v, n) { return (v >>> n) & 1; }
    for (i = 0; i <= 5; i++) out[i][8] = bit(f, i);
    out[7][8] = bit(f, 6); out[8][8] = bit(f, 7); out[8][7] = bit(f, 8);
    for (i = 9; i < 15; i++) out[8][14 - i] = bit(f, i);
    for (i = 0; i < 8; i++) out[8][size - 1 - i] = bit(f, i);
    for (i = 8; i < 15; i++) out[size - 15 + i][8] = bit(f, i);
    out[size - 8][8] = 1;
    if (version >= 7) {
      var vb = VERSION_BITS[version];
      for (i = 0; i < 18; i++) { var v = (vb >>> i) & 1; out[Math.floor(i / 3)][size - 11 + (i % 3)] = v; out[size - 11 + (i % 3)][Math.floor(i / 3)] = v; }
    }
    return out;
  }

  function penalty(m) {
    var size = m.length, score = 0, r, c, run, i;
    function lineScore(get) {
      var s = 0, runLen = 1;
      for (var k = 1; k < size; k++) { if (get(k) === get(k - 1)) { runLen++; if (runLen === 5) s += 3; else if (runLen > 5) s++; } else runLen = 1; }
      return s;
    }
    for (r = 0; r < size; r++) score += lineScore(function (k) { return m[r][k]; });
    for (c = 0; c < size; c++) score += lineScore(function (k) { return m[k][c]; });
    for (r = 0; r < size - 1; r++) for (c = 0; c < size - 1; c++) { var v = m[r][c]; if (v === m[r][c + 1] && v === m[r + 1][c] && v === m[r + 1][c + 1]) score += 3; }
    var pat1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0], pat2 = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1];
    function match(get, start, pat) { for (var k = 0; k < 11; k++) if (get(start + k) !== pat[k]) return false; return true; }
    for (r = 0; r < size; r++) for (c = 0; c <= size - 11; c++) {
      if (match(function (k) { return m[r][k]; }, c, pat1)) score += 40;
      if (match(function (k) { return m[r][k]; }, c, pat2)) score += 40;
    }
    for (c = 0; c < size; c++) for (r = 0; r <= size - 11; r++) {
      if (match(function (k) { return m[k][c]; }, r, pat1)) score += 40;
      if (match(function (k) { return m[k][c]; }, r, pat2)) score += 40;
    }
    var dark = 0;
    for (r = 0; r < size; r++) for (c = 0; c < size; c++) dark += m[r][c];
    var pct = dark * 100 / (size * size);
    score += Math.floor(Math.abs(pct - 50) / 5) * 10;
    return score;
  }

  function matrix(text) {
    var bytes = utf8(String(text)), version = pickVersion(bytes.length);
    var base = build(version, interleave(encodeData(bytes, version), version)), best = null, bestScore = 1e9;
    for (var mask = 0; mask < 8; mask++) {
      var cand = applyMask(base, mask, version), s = penalty(cand);
      if (s < bestScore) { bestScore = s; best = cand; }
    }
    return best;
  }

  function svg(text, px) {
    var m = matrix(text), n = m.length, quiet = 4, size = n + 2 * quiet, NS = 'http://www.w3.org/2000/svg';
    var s = document.createElementNS(NS, 'svg');
    s.setAttribute('viewBox', '0 0 ' + size + ' ' + size);
    s.setAttribute('width', String(px || 220)); s.setAttribute('height', String(px || 220));
    s.setAttribute('role', 'img'); s.setAttribute('aria-label', 'QR code');
    var bg = document.createElementNS(NS, 'rect');
    bg.setAttribute('width', String(size)); bg.setAttribute('height', String(size)); bg.setAttribute('fill', '#ffffff');
    s.appendChild(bg);
    var d = '';
    for (var r = 0; r < n; r++) for (var c = 0; c < n; c++) if (m[r][c]) d += 'M' + (c + quiet) + ' ' + (r + quiet) + 'h1v1h-1z';
    var p = document.createElementNS(NS, 'path');
    p.setAttribute('d', d); p.setAttribute('fill', '#000000'); p.setAttribute('shape-rendering', 'crispEdges');
    s.appendChild(p);
    return s;
  }

  function matrixWith(text, mask) {            // for the tests: a fixed mask instead of the best one
    var bytes = utf8(String(text)), version = pickVersion(bytes.length);
    return applyMask(build(version, interleave(encodeData(bytes, version), version)), mask, version);
  }

  var api = { matrix: matrix, matrixWith: matrixWith, svg: svg };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.CQQR = api;
})(typeof window !== 'undefined' ? window : this);
