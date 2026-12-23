/**
 * Namma Space: names for large things while filming, by shape and size alone. Simpler than pipeline/live/names.py, which names
 * them again, better, when the room is built. Every name carries a question mark: a person confirms it on the laptop.
 */

const CELL = 0.1;
const LEVEL = [                                           // name, top from-to (m), long side, short side, share that must be there
  ['Bed', 0.3, 0.7, 1.5, 2.4, 0.6, 1.5, 0.5],
  ['Table', 0.64, 0.95, 0.5, 2.2, 0.4, 1.1, 0.55],
];

/** points: x, y, z, nx, ny, nz ...; o: outline from guide.js. Returns [{name, position, size: [long, short, top]}] */
export function findThings(points, o, voxel) {
  const cos = Math.cos(o.yaw), sin = Math.sin(o.yaw), n = points.length / 6;
  const nx = Math.ceil((o.x1 - o.x0) / CELL) + 1, nz = Math.ceil((o.z1 - o.z0) / CELL) + 1, full = (CELL / voxel) ** 2;
  const taken = new Uint8Array(nx * nz), out = [];
  const place = (a, b) => [cos * a - sin * b, sin * a + cos * b];
  for (const [name, y0, y1, l0, l1, w0, w1, share] of LEVEL) {
    const found = [];
    for (let y = y0; y <= y1 + 1e-6; y += 0.05) {
      const count = new Float32Array(nx * nz);
      for (let i = 0; i < n; i++) {
        if (points[6 * i + 4] < 0.8 || Math.abs(points[6 * i + 1] - o.floor - y) > 0.08) continue;
        const x = points[6 * i], z = points[6 * i + 2], a = Math.floor((cos * x + sin * z - o.x0) / CELL), b = Math.floor((-sin * x + cos * z - o.z0) / CELL);
        if (a >= 0 && b >= 0 && a < nx && b < nz) count[a * nz + b]++;
      }
      const seen = new Uint8Array(nx * nz);
      for (let c = 0; c < count.length; c++) {
        if (seen[c] || count[c] < 0.35 * full) continue;
        const stack = [c], own = [];
        seen[c] = 1;
        while (stack.length) {
          const e = stack.pop(), a = Math.floor(e / nz), b = e % nz;
          own.push(e);
          for (const [ok, f] of [[a > 0, e - nz], [a < nx - 1, e + nz], [b > 0, e - 1], [b < nz - 1, e + 1]]) if (ok && !seen[f] && count[f] >= 0.35 * full) { seen[f] = 1; stack.push(f); }
        }
        const A = own.map(e => Math.floor(e / nz)), B = own.map(e => e % nz);
        const a0 = Math.min(...A), a1 = Math.max(...A) + 1, b0 = Math.min(...B), b1 = Math.max(...B) + 1;
        const long = Math.max(a1 - a0, b1 - b0) * CELL, short = Math.min(a1 - a0, b1 - b0) * CELL, fill = own.length / ((a1 - a0) * (b1 - b0));
        if (long < l0 || long > l1 || short < w0 || short > w1 || fill < share) continue;
        found.push({ score: own.length * fill, own, a: (a0 + a1) / 2 * CELL + o.x0, b: (b0 + b1) / 2 * CELL + o.z0, long, short, y });
      }
    }
    for (const f of found.sort((p, q) => q.score - p.score)) {
      if (f.own.filter(e => taken[e]).length > 0.3 * f.own.length) continue;
      for (const e of f.own) for (const d of [0, 1, -1, nz, -nz]) if (e + d >= 0 && e + d < taken.length) taken[e + d] = 1;
      const [x, z] = place(f.a, f.b);
      out.push({ name, position: [x, o.floor + f.y + 0.15, z], size: [f.long, f.short, f.y] });
    }
  }
  out.push(...fronts(points, o, voxel, place));
  const many = {};
  for (const t of out) many[t.name] = (many[t.name] || 0) + 1;
  const at = {};
  return out.sort((p, q) => (p.name < q.name ? -1 : p.name > q.name ? 1 : p.position[0] - q.position[0]))
    .map(t => ({ ...t, name: many[t.name] > 1 ? `${t.name} ${(at[t.name] = (at[t.name] || 0) + 1)}?` : `${t.name}?` }));
}

/** Cupboards: tall flat fronts, 25 cm to a metre in front of the wall behind them */
function fronts(points, o, voxel, place) {
  const cos = Math.cos(o.yaw), sin = Math.sin(o.yaw), n = points.length / 6, out = [];
  for (const [axis, side] of [[0, 1], [0, -1], [1, 1], [1, -1]]) {
    if (!o.walls[2 * axis + (side > 0 ? 0 : 1)]) continue;  // the wall behind must have been seen
    const wall = axis ? (side > 0 ? o.z0 : o.z1) : side > 0 ? o.x0 : o.x1, low = axis ? o.x0 : o.z0, span = axis ? o.x1 - o.x0 : o.z1 - o.z0;
    const hist = new Float32Array(20), pick = [];
    for (let i = 0; i < n; i++) {
      const x = points[6 * i], y = points[6 * i + 1] - o.floor, z = points[6 * i + 2], a = cos * x + sin * z, b = -sin * x + cos * z;
      const f = axis ? -sin * points[6 * i + 3] + cos * points[6 * i + 5] : cos * points[6 * i + 3] + sin * points[6 * i + 5];
      const off = side * ((axis ? b : a) - wall);
      if (f * side < 0.8 || off < 0.25 || off > 1 || y < 0.3 || y > 1.9) continue;
      hist[Math.floor((off - 0.25) / 0.04)]++;
      pick.push([off, (axis ? a : b) - low, y]);
    }
    const best = hist.indexOf(Math.max(...hist));
    if (!(hist[best] > 100)) continue;
    const depth = 0.27 + 0.04 * best, w = Math.ceil(span / 0.1) + 1, grid = new Float32Array(w * 16);
    for (const [off, u, y] of pick) if (Math.abs(off - depth) < 0.07) grid[Math.min(w - 1, Math.max(0, Math.floor(u / 0.1))) * 16 + Math.min(15, Math.floor((y - 0.3) / 0.1))]++;
    let run = 0;
    for (let u = 0; u <= w; u++) {
      let tall = 0;
      if (u < w) for (let v = 0; v < 16; v++) tall += grid[u * 16 + v] > 0.3 * (0.1 / voxel) ** 2 ? 1 : 0;
      if (tall >= 10) { run++; continue; }
      if (run >= 5 && run <= 32) {
        const u0 = low + (u - run / 2) * 0.1, c = wall + side * depth / 2, [x, z] = axis ? place(u0, c) : place(c, u0);
        out.push({ name: 'Cupboard', position: [x, o.floor + 1.5, z], size: [run * 0.1, depth, 2] });
      }
      run = 0;
    }
  }
  return out;
}
