/* Browsers leave out crypto.subtle on pages from another computer over plain http, but the viewer checks its files with it. This is
   the missing part, SHA-256 only. server.py adds it to index.html while serving it to the phone. */
if (!crypto.subtle) Object.defineProperty(crypto, 'subtle', { value: { digest: async (_, data) => {
  const m = new Uint8Array(data), n = m.length, t = new Uint8Array(((n + 72) >> 6) << 6), v = new DataView(t.buffer);
  t.set(m); t[n] = 128; v.setUint32(t.length - 8, Math.floor(n / 536870912)); v.setUint32(t.length - 4, (n << 3) >>> 0);
  const K = new Int32Array(64), H = new Int32Array(8), w = new Int32Array(64);
  for (let p = 2, i = 0; i < 64; p++) { let prime = 1; for (let d = 2; d * d <= p; d++) if (p % d === 0) { prime = 0; break; } if (prime) { if (i < 8) H[i] = (Math.sqrt(p) % 1) * 4294967296 | 0; K[i++] = (Math.cbrt(p) % 1) * 4294967296 | 0; } }
  const r = (x, k) => x >>> k | x << 32 - k;
  for (let o = 0; o < t.length; o += 64) {
    for (let i = 0; i < 16; i++) w[i] = v.getInt32(o + 4 * i);
    for (let i = 16; i < 64; i++) { const x = w[i - 15], y = w[i - 2]; w[i] = w[i - 16] + w[i - 7] + (r(x, 7) ^ r(x, 18) ^ x >>> 3) + (r(y, 17) ^ r(y, 19) ^ y >>> 10) | 0; }
    let [a, b, c, d, e, f, g, h] = H;
    for (let i = 0; i < 64; i++) {
      const x = h + (r(e, 6) ^ r(e, 11) ^ r(e, 25)) + (e & f ^ ~e & g) + K[i] + w[i] | 0, y = (r(a, 2) ^ r(a, 13) ^ r(a, 22)) + (a & b ^ a & c ^ b & c) | 0;
      h = g; g = f; f = e; e = d + x | 0; d = c; c = b; b = a; a = x + y | 0;
    }
    [a, b, c, d, e, f, g, h].forEach((q, i) => { H[i] += q; });
  }
  const out = new DataView(new ArrayBuffer(32)); H.forEach((q, i) => out.setInt32(4 * i, q)); return out.buffer;
} } });
