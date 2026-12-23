/**
 * Namma Space: what is still missing. Works on the live map (livemap.js), no DOM.
 *
 * 1. outline: floor, ceiling and walls are found in the points measured so far. If the room's size is known, one wall per
 *    direction is enough: the opposite one is drawn where it must be, before anybody has filmed it.
 * 2. the outline is cut into 20 cm cubes: free, solid or unknown.
 * 3. every place on walls, floor and ceiling is seen, hidden (shut off by something solid, so it cannot be filmed)
 *    or missing. Coverage = seen / (seen + missing).
 */

import { MIN_WEIGHT } from './livemap.js';

export const CUBE = 0.2;
const FREE = 1, SOLID = 2, UNKNOWN = 0;
export const SEEN = 1, MISSING = 2, HIDDEN = 0;

/** Floor, ceiling, heading and walls. points: Float32Array of x, y, z, nx, ny, nz; size [length, width, height] or null */
export function findOutline(points, size, last = null) {
  const n = points.length / 6;
  if (n < 400) return null;
  const peak = (sign, from) => {                          // strongest level surfaces, 4 cm steps, from below or above
    const h = new Map();
    for (let i = 0; i < n; i++) {
      if (points[6 * i + 4] * sign < 0.85) continue;
      const k = Math.round(points[6 * i + 1] / 0.04);
      h.set(k, (h.get(k) || 0) + 1);
    }
    let best = 0;
    const at = k => (h.get(k - 1) || 0) + (h.get(k) || 0) + (h.get(k + 1) || 0);
    for (const k of h.keys()) best = Math.max(best, at(k));
    if (best < 60) return null;
    const keys = [...h.keys()].filter(k => at(k) > 0.25 * best).sort((a, b) => (a - b) * from);
    let k = keys[0];
    while (at(k + from) > at(k)) k += from;
    return k * 0.04;
  };
  const floor = peak(1, 1);
  if (floor === null) return null;
  let top = peak(-1, -1);
  if (top === null || top < floor + 1.8) top = null;
  const height = size ? size[2] : top === null ? 2.6 : top - floor;

  let c = 0, s = 0;                                       // walls stand at right angles: average the heading four-fold
  for (let i = 0; i < n; i++) {
    const nx = points[6 * i + 3], ny = points[6 * i + 4], nz = points[6 * i + 5];
    if (Math.abs(ny) > 0.3) continue;
    const a = 4 * Math.atan2(nz, nx);
    c += Math.cos(a);
    s += Math.sin(a);
  }
  if (Math.hypot(c, s) < 60) return null;
  let yaw = Math.atan2(s, c) / 4;
  if (last) yaw += Math.round((last.yaw - yaw) / (Math.PI / 2)) * (Math.PI / 2);    // stay on the same quarter turn
  const cos = Math.cos(yaw), sin = Math.sin(yaw), step = 0.05, half = 800;

  const walls = [0, 1].map(() => [new Float32Array(2 * half), new Float32Array(2 * half)]);
  const reach = [[Infinity, -Infinity], [Infinity, -Infinity]];
  for (let i = 0; i < n; i++) {
    const x = points[6 * i], z = points[6 * i + 2], nx = points[6 * i + 3], nz = points[6 * i + 5];
    const p = [cos * x + sin * z, -sin * x + cos * z], q = [cos * nx + sin * nz, -sin * nx + cos * nz];
    for (let a = 0; a < 2; a++) {
      reach[a][0] = Math.min(reach[a][0], p[a]);
      reach[a][1] = Math.max(reach[a][1], p[a]);
      if (Math.abs(q[a]) < 0.9) continue;
      const k = Math.round(p[a] / step) + half;
      if (k > 0 && k < 2 * half - 1) walls[a][q[a] > 0 ? 0 : 1][k]++;       // 0 faces up the axis, so it is the low wall
    }
  }
  const soft = h => h.map((v, k) => v + 0.7 * ((h[k - 1] || 0) + (h[k + 1] || 0)));
  const sides = walls.map(w => w.map(soft));
  const strong = 1.2 / 0.05 / 0.05 * 0.35;                // about a third of a square metre of wall and more counts

  const fit = (a, length) => {                            // best pair of walls on axis a, for a known or unknown length
    const [low, high] = sides[a];
    let best = null;
    const k0 = Math.floor(reach[a][0] / step) + half - 2, k1 = Math.ceil(reach[a][1] / step) + half + 2;
    if (length) {
      for (let k = Math.max(1, k0 - Math.ceil(length / step)); k <= k1; k++) {
        const la = Math.min(low[k] || 0, 6 * strong);
        for (let d = -2; d <= 2; d++) {
          const e = k + Math.round(length / step * (1 + 0.02 * d));
          const lb = Math.min(high[e] || 0, 6 * strong);
          const out = Math.max(0, k - k0 - 3) + Math.max(0, k1 - e - 3);         // measured points left outside
          const score = la + lb - 0.02 * strong * out - 0.05 * strong * Math.abs(d) + (la > strong && lb > strong ? strong : 0);
          if (!best || score > best.score) best = { score, a: (k - half) * step, b: (e - half) * step, low: la > strong, high: lb > strong };
        }
      }
      return best;
    }
    let ka = null, kb = null;                             // unknown length: outermost strong walls, else as far as seen
    for (let k = Math.max(1, k0); k <= k1; k++) if (low[k] > 2 * strong) { ka = k; break; }
    for (let k = Math.min(2 * half - 2, k1); k >= k0; k--) if (high[k] > 2 * strong) { kb = k; break; }
    if (ka !== null) while (low[ka + 1] > low[ka]) ka++;
    if (kb !== null) while (high[kb - 1] > high[kb]) kb--;
    if (ka !== null && kb !== null && kb - ka < 1.2 / step) (low[ka] > high[kb]) ? kb = null : ka = null;
    return { score: 0, a: ka === null ? reach[a][0] : (ka - half) * step, b: kb === null ? reach[a][1] : (kb - half) * step,
      low: ka !== null, high: kb !== null };
  };
  let pair;
  if (size) {
    const one = [fit(0, size[0]), fit(1, size[1])], two = [fit(0, size[1]), fit(1, size[0])];
    const s1 = one[0].score + one[1].score, s2 = two[0].score + two[1].score;
    const keep = last && last.swap !== undefined ? (last.swap ? -0.5 : 0.5) * strong : 0;   // do not flip back and forth
    pair = s1 + keep >= s2 ? one : two;
    pair.swap = pair === two;
  } else pair = [fit(0, 0), fit(1, 0)];
  return { floor, ceiling: floor + height, topSeen: top !== null, yaw, x0: pair[0].a, x1: pair[0].b, z0: pair[1].a, z1: pair[1].b,
    walls: [pair[0].low, pair[0].high, pair[1].low, pair[1].high], swap: pair.swap };
}

/** Free, solid and unknown cubes inside the outline, and what is seen, hidden or missing on its six sides */
export function survey(map, o) {
  const cos = Math.cos(o.yaw), sin = Math.sin(o.yaw);
  const n = [o.x1 - o.x0, o.ceiling - o.floor, o.z1 - o.z0].map(v => Math.max(2, Math.round(v / CUBE)));
  const d = [(o.x1 - o.x0) / n[0], (o.ceiling - o.floor) / n[1], (o.z1 - o.z0) / n[2]];
  const [nx, ny, nz] = n, state = new Uint8Array(nx * ny * nz), { voxel, tsdf, weight } = map;
  for (let i = 0; i < nx; i++) for (let j = 0; j < ny; j++) for (let k = 0; k < nz; k++) {
    let free = 0, solid = 0;
    for (let q = 0; q < 8; q++) {
      const a = o.x0 + (i + (q & 1 ? 0.75 : 0.25)) * d[0], y = o.floor + (j + (q & 2 ? 0.75 : 0.25)) * d[1], b = o.z0 + (k + (q & 4 ? 0.75 : 0.25)) * d[2];
      const v = map.at(Math.floor((cos * a - sin * b) / voxel), Math.floor(y / voxel), Math.floor((sin * a + cos * b) / voxel));
      if (v < 0 || weight[v] < MIN_WEIGHT) continue;
      if (tsdf[v] > 0.3) free++; else solid++;
    }
    state[(i * ny + j) * nz + k] = solid >= 2 ? SOLID : free >= 4 ? FREE : UNKNOWN;
  }
  // unknown cubes that can be reached from free ones without passing anything solid
  const open = new Uint8Array(state.length), stack = [];
  for (let c = 0; c < state.length; c++) if (state[c] === FREE) { open[c] = 1; stack.push(c); }
  while (stack.length) {
    const c = stack.pop(), k = c % nz, j = Math.floor(c / nz) % ny, i = Math.floor(c / nz / ny);
    const go = (ok, e) => { if (ok && !open[e] && state[e] === UNKNOWN) { open[e] = 1; stack.push(e); } };
    go(i > 0, c - ny * nz); go(i < nx - 1, c + ny * nz); go(j > 0, c - nz); go(j < ny - 1, c + nz); go(k > 0, c - 1); go(k < nz - 1, c + 1);
  }
  const at = (i, j, k) => (i * ny + j) * nz + k;
  const sides = [                                         // name, size, cube behind a patch, area
    ['floor', nx, nz, (u, v) => at(u, 0, v), d[0] * d[2]], ['ceiling', nx, nz, (u, v) => at(u, ny - 1, v), d[0] * d[2]],
    ['x0', nz, ny, (u, v) => at(0, v, u), d[2] * d[1]], ['x1', nz, ny, (u, v) => at(nx - 1, v, u), d[2] * d[1]],
    ['z0', nx, ny, (u, v) => at(u, v, 0), d[0] * d[1]], ['z1', nx, ny, (u, v) => at(u, v, nz - 1), d[0] * d[1]],
  ].map(([name, w, h, cube, area]) => {
    const patch = new Uint8Array(w * h);
    for (let v = 0; v < h; v++) for (let u = 0; u < w; u++) {
      const c = cube(u, v);
      patch[v * w + u] = state[c] !== UNKNOWN ? SEEN : open[c] ? MISSING : HIDDEN;
    }
    return { name, w, h, patch, area };
  });
  let seen = 0, missing = 0;
  for (const s of sides) for (const p of s.patch) { if (p === SEEN) seen += s.area; else if (p === MISSING) missing += s.area; }
  return { n, d, state, sides, seen, missing, coverage: seen + missing ? seen / (seen + missing) : 0 };
}

/** Middle of a patch in the map's own frame */
export function patchPoint(o, sv, side, u, v) {
  const cos = Math.cos(o.yaw), sin = Math.sin(o.yaw), [dx, dy, dz] = sv.d;
  let a, y, b;
  if (side.name === 'floor' || side.name === 'ceiling') {
    a = o.x0 + (u + 0.5) * dx; b = o.z0 + (v + 0.5) * dz; y = side.name === 'floor' ? o.floor : o.ceiling;
  } else {
    y = o.floor + (v + 0.5) * dy;
    if (side.name[0] === 'x') { a = side.name === 'x0' ? o.x0 : o.x1; b = o.z0 + (u + 0.5) * dz; }
    else { b = side.name === 'z0' ? o.z0 : o.z1; a = o.x0 + (u + 0.5) * dx; }
  }
  return [cos * a - sin * b, y, sin * a + cos * b];
}

/** Missing places that belong together, best first for a person standing at eye and looking along dir */
export function gaps(o, sv, eye, dir, least = 0.35) {
  const out = [];
  for (const s of sv.sides) {
    const done = new Uint8Array(s.patch.length);
    for (let c = 0; c < s.patch.length; c++) {
      if (done[c] || s.patch[c] !== MISSING) continue;
      const stack = [c], own = [];
      done[c] = 1;
      while (stack.length) {
        const e = stack.pop(), u = e % s.w, v = Math.floor(e / s.w);
        own.push(e);
        for (const [ok, f] of [[u > 0, e - 1], [u < s.w - 1, e + 1], [v > 0, e - s.w], [v < s.h - 1, e + s.w]]) {
          if (ok && !done[f] && s.patch[f] === MISSING) { done[f] = 1; stack.push(f); }
        }
      }
      const area = own.length * s.area;
      if (area < least) continue;
      const points = own.map(e => patchPoint(o, sv, s, e % s.w, Math.floor(e / s.w)));
      const mean = [0, 1, 2].map(k => points.reduce((t, p) => t + p[k], 0) / points.length);
      const far = p => Math.hypot(p[0] - mean[0], p[1] - mean[1], p[2] - mean[2]);
      const target = points.reduce((a, b) => (far(b) < far(a) ? b : a));               // a real spot of the gap, near its middle
      const to = [target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]], dist = Math.hypot(...to) || 1;
      const cos = (to[0] * dir[0] + to[1] * dir[1] + to[2] * dir[2]) / dist;
      out.push({ side: s.name, area, target, dist, score: Math.min(area, 6) * (1.3 + cos) / (1 + 0.25 * dist) });
    }
  }
  return out.sort((a, b) => b.score - a.score);
}

/** One short instruction for the operator. right, up, forward: the phone's own axes */
export function hint(gap, eye, right, up, forward) {
  if (!gap) return null;
  const to = [0, 1, 2].map(k => gap.target[k] - eye[k]), len = Math.hypot(...to) || 1;
  const f = [forward[0], forward[2]], flat = Math.hypot(...f) || 1;
  const x = (-f[1] * to[0] + f[0] * to[2]) / flat, z = (f[0] * to[0] + f[1] * to[2]) / flat;           // right and ahead, level
  const turn = Math.atan2(x, z) * 180 / Math.PI;
  const rise = (Math.asin(to[1] / len) - Math.asin(Math.max(-1, Math.min(1, forward[1])))) * 180 / Math.PI;
  const near = Math.hypot(to[0], to[2]) < 0.8;
  let text;
  if (Math.abs(turn) > 120 && !near) text = 'Turn around';
  else if (Math.abs(turn) > 35 && !near) text = turn > 0 ? 'Turn right' : 'Turn left';
  else if (rise > 22) text = 'Tilt up';
  else if (rise < -22) text = 'Tilt down';
  else if (len > 4) text = 'Walk ahead';
  else text = 'Hold on the orange area';
  return { text, turn, rise, dist: len };
}
