/** Namma Space: turns the phone's depth buffer into an upright picture in metres, and writes 16 bit PNG files. */

/** 4x4 matrix, column by column, on (x, y, 0, 1) */
const map2 = (m, x, y) => [m[0] * x + m[4] * y + m[12], m[1] * x + m[5] * y + m[13]];

/** Inverse of the part of a 4x4 matrix that works on the plane */
function undo(m) {
  const d = m[0] * m[5] - m[4] * m[1];
  return [m[5] / d, -m[1] / d, 0, 0, -m[4] / d, m[0] / d, 0, 0, 0, 0, 1, 0, (m[4] * m[13] - m[5] * m[12]) / d, (m[1] * m[12] - m[0] * m[13]) / d, 0, 1];
}

/**
 * d: {raw, w, h, float, scale, fromView}; lens: focal lengths and centre in units of the view (xr.js lens()).
 * The picture covers the whole buffer, which can reach beyond the screen: more depth than one sees.
 * Returns {z: Float32Array metres, w, h, k: [fx, fy, cx, cy, w, h]}.
 */
export function upright(d, lens) {
  const raw = d.float ? new Float32Array(d.raw) : new Uint16Array(d.raw), back = undo(d.fromView);
  const c = [[0, 0], [1, 0], [0, 1], [1, 1]].map(([x, y]) => map2(back, x, y));
  const u0 = Math.min(...c.map(p => p[0])), u1 = Math.max(...c.map(p => p[0])), v0 = Math.min(...c.map(p => p[1])), v1 = Math.max(...c.map(p => p[1]));
  const turned = Math.abs(d.fromView[1]) > Math.abs(d.fromView[0]);         // the buffer lies on its side
  const w = turned ? d.h : d.w, h = turned ? d.w : d.h, z = new Float32Array(w * h);
  for (let r = 0; r < h; r++) {
    for (let q = 0; q < w; q++) {
      const [x, y] = map2(d.fromView, u0 + (q + 0.5) / w * (u1 - u0), v0 + (r + 0.5) / h * (v1 - v0));
      const i = Math.min(d.w - 1, Math.max(0, Math.floor(x * d.w))), j = Math.min(d.h - 1, Math.max(0, Math.floor(y * d.h)));
      z[r * w + q] = raw[j * d.w + i] * d.scale;
    }
  }
  const sx = w / (u1 - u0), sy = h / (v1 - v0);
  return { z, w, h, k: [lens[0] * sx, lens[1] * sy, (lens[2] - u0) * sx, (lens[3] - v0) * sy, w, h] };
}

const CRC = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();

export function crc32(bytes, crc = 0) {
  let c = ~crc >>> 0;
  for (let i = 0; i < bytes.length; i++) c = CRC[(c ^ bytes[i]) & 255] ^ (c >>> 8);
  return ~c >>> 0;
}

/** 16 bit grey PNG with the depth in millimetres */
export async function png16(z, w, h) {
  const rows = new Uint8Array(h * (1 + 2 * w));
  for (let r = 0, o = 0; r < h; r++) {
    o++;                                                  // filter: none
    for (let c = 0; c < w; c++) {
      const mm = Math.min(65535, Math.max(0, Math.round(z[r * w + c] * 1000))) || 0;
      rows[o++] = mm >> 8;
      rows[o++] = mm & 255;
    }
  }
  const packed = new Uint8Array(await new Response(new Blob([rows]).stream().pipeThrough(new CompressionStream('deflate'))).arrayBuffer());
  const out = new Uint8Array(8 + 25 + 12 + packed.length + 12), v = new DataView(out.buffer);
  out.set([137, 80, 78, 71, 13, 10, 26, 10]);
  let o = 8;
  const chunk = (name, body) => {
    v.setUint32(o, body.length);
    for (let i = 0; i < 4; i++) out[o + 4 + i] = name.charCodeAt(i);
    out.set(body, o + 8);
    v.setUint32(o + 8 + body.length, crc32(out.subarray(o + 4, o + 8 + body.length)));
    o += 12 + body.length;
  };
  const head = new Uint8Array(13), hv = new DataView(head.buffer);
  hv.setUint32(0, w);
  hv.setUint32(4, h);
  head.set([16, 0, 0, 0, 0], 8);
  chunk('IHDR', head);
  chunk('IDAT', packed);
  chunk('IEND', new Uint8Array(0));
  return new Blob([out], { type: 'image/png' });
}
