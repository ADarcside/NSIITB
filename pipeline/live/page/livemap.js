/**
 * Namma Space: the live map on the phone. Same method, numbers and names as pipeline/live/livemap.py
 * (tests/live/livemap.test.mjs checks that both give the same map). No library, no DOM: runs in a worker.
 *
 * World: metres, +Y up. Camera: looks along -Z, +Y up. Pose: camera to world, 16 numbers, column by column.
 */

export const B = 16;                          // voxels per block side
export const CELLS = B * B * B;
export const SPAN = [192, 48, 192];           // blocks that can exist around the start
const MAX_WEIGHT = 40;
export const MIN_WEIGHT = 0.6;                // below this a voxel counts as unknown

/** 3x3 median of a picture with repeated borders, like cv2.medianBlur(z, 3) */
export function median3(z, w, h) {
  const out = new Float32Array(z.length);
  const v = new Float32Array(9);
  for (let r = 0; r < h; r++) {
    const r0 = (r > 0 ? r - 1 : 0) * w, r1 = r * w, r2 = (r < h - 1 ? r + 1 : r) * w;
    for (let c = 0; c < w; c++) {
      if (!(z[r1 + c] > 0)) continue;
      const c0 = c > 0 ? c - 1 : 0, c2 = c < w - 1 ? c + 1 : c;
      v[0] = z[r0 + c0]; v[1] = z[r0 + c]; v[2] = z[r0 + c2];
      v[3] = z[r1 + c0]; v[4] = z[r1 + c]; v[5] = z[r1 + c2];
      v[6] = z[r2 + c0]; v[7] = z[r2 + c]; v[8] = z[r2 + c2];
      for (let i = 0; i < 5; i++) {                       // the five smallest, in order
        let m = i;
        for (let j = i + 1; j < 9; j++) if (v[j] < v[m]) m = j;
        const t = v[i]; v[i] = v[m]; v[m] = t;
      }
      out[r1 + c] = v[4];
    }
  }
  return out;
}

export class LiveMap {
  constructor({ voxel = 0.05, trunc = 3 * voxel, near = 0.25, far = 5, bins = 12 } = {}) {
    Object.assign(this, { voxel, trunc, near, far, bins });
    this.table = new Int32Array(SPAN[0] * SPAN[1] * SPAN[2]).fill(-1);
    this.n = 0;
    this.frame = 0;
    this.grow(256);
  }

  grow(room) {
    const bigger = (name, Type, per) => {
      const next = new Type(room * per);
      if (this[name]) next.set(this[name]);
      this[name] = next;
    };
    this.room = room;
    bigger('blocks', Int32Array, 3);
    bigger('tsdf', Float32Array, CELLS);
    bigger('weight', Float32Array, CELLS);
    bigger('rgb', Uint8Array, CELLS * 3);
    bigger('seenW', Float32Array, CELLS);
    bigger('views', Uint16Array, CELLS);
    bigger('changed', Int32Array, 1);                     // number of the last picture that touched the block
  }

  /** Per pixel: trust (0 = do not use) and how squarely the camera looks at the surface */
  judge(z, w, h, fx, fy, cx, cy) {
    const trust = new Float32Array(z.length), square = new Float32Array(z.length).fill(1), s = 2;
    for (let r = 0; r < h; r++) {
      for (let c = 0; c < w; c++) {
        const i = r * w + c, d = z[i];
        if (!(d > this.near && d < this.far)) continue;
        const r0 = Math.max(r - s, 0), r1 = Math.min(r + s, h - 1), c0 = Math.max(c - s, 0), c1 = Math.min(c + s, w - 1);
        const a = z[r * w + c0], b = z[r * w + c1], e = z[r0 * w + c], f = z[r1 * w + c];
        const close = Math.min(1, (1.5 / d) ** 2);
        if (!(a > 0 && b > 0 && e > 0 && f > 0)) {
          trust[i] = 0.3 * close;
          square[i] = 0.5;
          continue;
        }
        const ux = ((c1 + 0.5 - cx) * b - (c0 + 0.5 - cx) * a) / fx, uy = (r + 0.5 - cy) * (b - a) / fy, uz = b - a;
        const vx = (c + 0.5 - cx) * (f - e) / fx, vy = ((r1 + 0.5 - cy) * f - (r0 + 0.5 - cy) * e) / fy, vz = f - e;
        const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
        const x = (c + 0.5 - cx) / fx, y = (r + 0.5 - cy) / fy;
        const cos = Math.abs(nx * x + ny * y + nz) / (Math.sqrt(nx * nx + ny * ny + nz * nz) * Math.sqrt(x * x + y * y + 1) + 1e-12);
        if (cos < 0.12) continue;                         // a depth step or a surface seen edge-on
        square[i] = cos;
        trust[i] = Math.min(1, 2.5 * cos) * close;
      }
    }
    return { trust, square };
  }

  /** Adds the blocks that the seen rays pass through */
  touch(z, trust, w, h, p, fx, fy, cx, cy, stride) {
    const [nx, ny, nz] = SPAN, side = B * this.voxel;
    for (let r = stride >> 1; r < h; r += stride) {
      for (let c = stride >> 1; c < w; c += stride) {
        const i = r * w + c;
        if (!(trust[i] > 0)) continue;
        const x = (c + 0.5 - cx) / fx, y = -(r + 0.5 - cy) / fy;
        const dx = p[0] * x + p[4] * y - p[8], dy = p[1] * x + p[5] * y - p[9], dz = p[2] * x + p[6] * y - p[10];
        const end = z[i] + this.trunc, step = 0.35 * side / Math.sqrt(dx * dx + dy * dy + dz * dz);
        for (let t = 0; ; t = Math.min(t + step, end)) {
          const a = Math.floor((p[12] + t * dx) / side) + (nx >> 1), b = Math.floor((p[13] + t * dy) / side) + (ny >> 1),
            e = Math.floor((p[14] + t * dz) / side) + (nz >> 1);
          if (a >= 0 && b >= 0 && e >= 0 && a < nx && b < ny && e < nz) {
            const at = (a * ny + b) * nz + e;
            if (this.table[at] === -1) {
              if (this.n === this.room) this.grow(2 * this.room);
              this.blocks.set([a, b, e], 3 * this.n);
              this.table[at] = this.n++;
            }
          }
          if (t >= end) break;
        }
      }
    }
  }

  /**
   * Adds one depth picture.
   * depth Float32Array metres (0 unknown), w x h, kd [fx, fy, cx, cy]; photo {data (4 bytes a pixel), w, h, k} or null.
   */
  add(depth, w, h, pose, kd, photo = null) {
    const z = median3(depth, w, h);
    const [fx, fy, cx, cy] = kd;
    const { trust, square } = this.judge(z, w, h, fx, fy, cx, cy);
    this.touch(z, trust, w, h, pose, fx, fy, cx, cy, Math.max(1, Math.floor(Math.min(w, h) / 40)));
    this.frame++;
    this.fuse(z, trust, square, w, h, pose, fx, fy, cx, cy, photo);
  }

  fuse(z, trust, square, w, h, p, fx, fy, cx, cy, photo) {
    const { voxel, trunc, far, bins, blocks, tsdf, weight, rgb, seenW, views, changed } = this;
    const [r00, r10, r20, , r01, r11, r21, , r02, r12, r22, , ox, oy, oz] = p;
    const side = B * voxel, ball = 0.87 * side, [nx, ny, nz] = SPAN;
    const slopeX = fx * ball * Math.sqrt(1 + (Math.max(cx, w - cx) / fx) ** 2);
    const slopeY = fy * ball * Math.sqrt(1 + (Math.max(cy, h - cy) / fy) ** 2);
    const [gx, gy, hx, hy] = photo ? photo.k : [1, 1, 0, 0];
    for (let b = 0; b < this.n; b++) {
      const bx = (blocks[3 * b] - (nx >> 1)) * side - ox, by = (blocks[3 * b + 1] - (ny >> 1)) * side - oy,
        bz = (blocks[3 * b + 2] - (nz >> 1)) * side - oz;
      const mx = bx + side / 2, my = by + side / 2, mz = bz + side / 2;
      const px = r00 * mx + r10 * my + r20 * mz, py = r01 * mx + r11 * my + r21 * mz, pz = -(r02 * mx + r12 * my + r22 * mz);
      if (pz < -ball || pz > far + trunc + ball) continue;
      if (px * fx > (w - cx) * pz + slopeX || -px * fx > cx * pz + slopeX
        || -py * fy > (h - cy) * pz + slopeY || py * fy > cy * pz + slopeY) continue;
      let hit = false, n = b * CELLS;
      for (let iy = 0; iy < B; iy++) {
        const wy = by + (iy + 0.5) * voxel;
        for (let iz = 0; iz < B; iz++) {
          const wz = bz + (iz + 0.5) * voxel;
          for (let ix = 0; ix < B; ix++, n++) {
            const wx = bx + (ix + 0.5) * voxel;
            const d = -(r02 * wx + r12 * wy + r22 * wz);
            if (d < 0.05) continue;
            const x = (r00 * wx + r10 * wy + r20 * wz) / d, y = -(r01 * wx + r11 * wy + r21 * wz) / d;
            const c = Math.floor(x * fx + cx), r = Math.floor(y * fy + cy);
            if (c < 0 || r < 0 || c >= w || r >= h) continue;
            const i = r * w + c;
            let t = trust[i];
            if (!(t > 0)) continue;
            const sdf = (z[i] - d) * square[i];
            if (sdf < -trunc) continue;
            const v = Math.min(1, sdf / trunc), old = weight[n];
            tsdf[n] = (tsdf[n] * old + v * t) / (old + t);
            weight[n] = Math.min(MAX_WEIGHT, old + t);
            hit = true;
            if (Math.abs(sdf) > trunc * 0.6) continue;
            if (d < 3.5) views[n] |= 1 << Math.min(bins - 1, Math.floor((Math.atan2(-wz, -wx) / (2 * Math.PI) + 0.5) * bins));
            if (photo) {
              const pc = Math.floor(x * gx + hx), pr = Math.floor(y * gy + hy);
              if (pc >= 0 && pr >= 0 && pc < photo.w && pr < photo.h) {
                t *= t;
                const was = seenW[n], q = 4 * (pr * photo.w + pc);
                for (let e = 0; e < 3; e++) rgb[3 * n + e] = (rgb[3 * n + e] * was + photo.data[q + e] * t) / (was + t) + 0.5;
                seenW[n] = Math.min(8, was + t);
              }
            }
          }
        }
      }
      if (hit) changed[b] = this.frame;
    }
  }

  /** Voxel number for a voxel index, or -1 */
  at(i, j, k) {
    const [nx, ny, nz] = SPAN, a = (i >> 4) + (nx >> 1), b = (j >> 4) + (ny >> 1), c = (k >> 4) + (nz >> 1);
    if (a < 0 || b < 0 || c < 0 || a >= nx || b >= ny || c >= nz) return -1;
    const block = this.table[(a * ny + b) * nz + c];
    return block < 0 ? -1 : block * CELLS + ((j & 15) * B + (k & 15)) * B + (i & 15);
  }

  /** Direction in which the distance grows at a voxel, into g. False if a side is unknown */
  slope(i, j, k, v, least, g) {
    const { tsdf, weight } = this;
    for (let a = 0; a < 3; a++) {
      const di = a === 0 ? 1 : 0, dj = a === 1 ? 1 : 0, dk = a === 2 ? 1 : 0;
      const p = this.at(i + di, j + dj, k + dk), m = this.at(i - di, j - dj, k - dk);
      const hp = p >= 0 && weight[p] >= least, hm = m >= 0 && weight[m] >= least;
      if (hp && hm) g[a] = (tsdf[p] - tsdf[m]) / 2;
      else if (hp) g[a] = tsdf[p] - v;
      else if (hm) g[a] = v - tsdf[m];
      else return false;
    }
    return true;
  }

  /**
   * Surface points of one block, one per column of voxels: calls out(x, y, z, nx, ny, nz, voxel number, axis).
   * See _surface in livemap.py.
   */
  surfaceOf(b, out, least = MIN_WEIGHT) {
    const { voxel, blocks, tsdf, weight } = this, g = [0, 0, 0], q = [0, 0, 0];
    const i0 = (blocks[3 * b] - (SPAN[0] >> 1)) * B, j0 = (blocks[3 * b + 1] - (SPAN[1] >> 1)) * B, k0 = (blocks[3 * b + 2] - (SPAN[2] >> 1)) * B;
    for (let c = 0, n = b * CELLS; c < CELLS; c++, n++) {
      const v = tsdf[n];
      if (weight[n] < least || Math.abs(v) > 0.98) continue;
      const i = i0 + (c & 15), k = k0 + ((c >> 4) & 15), j = j0 + (c >> 8);
      for (let a = 0; a < 3; a++) {
        const di = a === 0 ? 1 : 0, dj = a === 1 ? 1 : 0, dk = a === 2 ? 1 : 0;
        const p = this.at(i + di, j + dj, k + dk);
        if (p < 0 || weight[p] < least) continue;
        const u = tsdf[p];
        if ((v >= 0) === (u >= 0) || Math.abs(u) > 0.98) continue;
        if (!this.slope(i, j, k, v, least * 0.5, g) || !this.slope(i + di, j + dj, k + dk, u, least * 0.5, q)) continue;
        const t = v / (v - u);
        const s0 = g[0] * (1 - t) + q[0] * t, s1 = g[1] * (1 - t) + q[1] * t, s2 = g[2] * (1 - t) + q[2] * t;
        const size = Math.sqrt(s0 * s0 + s1 * s1 + s2 * s2), most = Math.max(Math.abs(s0), Math.abs(s1), Math.abs(s2));
        if (size < 0.05 || Math.abs(a === 0 ? s0 : a === 1 ? s1 : s2) < 0.92 * most) continue;
        out((i + 0.5 + t * di) * voxel, (j + 0.5 + t * dj) * voxel, (k + 0.5 + t * dk) * voxel,
          s0 / size, s1 / size, s2 / size, t < 0.5 ? n : p, a);
      }
    }
  }
}
