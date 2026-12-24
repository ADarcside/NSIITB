/**
 * Namma Space: the phone's second hand. Keeps the live map, looks for gaps and things, and packs pictures, so that the camera
 * picture never stutters. Talks to app.js by messages.
 */

import { png16, upright } from './depth.js';
import { MISSING, findOutline, gaps, hint, patchPoint, survey } from './guide.js';
import { CELLS, LiveMap } from './livemap.js';
import { findThings } from './names.js';

let map = null, size = null, outline = null, last = { tiles: 0, survey: 0, things: 0 }, things = [], busy = Promise.resolve();
const points = [];                                        // surface points per block
const stamp = [];                                         // number of the picture they were made after

function refresh() {
  for (let b = 0; b < map.n; b++) {
    if (stamp[b] === map.changed[b]) continue;
    stamp[b] = map.changed[b];
    const p = [];
    map.surfaceOf(b, (x, y, z, nx, ny, nz, v, axis) => p.push(x, y, z, nx, ny, nz, axis, map.weight[v]));
    points[b] = p;
  }
}

/** Places of the painted tiles near the phone: x, y, z, axis + 4 if seen well */
function tiles(eye) {
  const near = points.filter(p => p && p.length && Math.hypot(p[0] - eye[0], p[2] - eye[2]) < 7);
  let n = 0;
  for (const p of near) n += p.length / 8;
  const out = new Float32Array(4 * n);
  let o = 0;
  for (const p of near) {
    for (let i = 0; i < p.length; i += 8) {
      out[o++] = p[i] + 0.004 * p[i + 3];
      out[o++] = p[i + 1] + 0.004 * p[i + 4];
      out[o++] = p[i + 2] + 0.004 * p[i + 5];
      out[o++] = p[i + 6] + (p[i + 7] > 2 ? 4 : 0);
    }
  }
  return out;
}

function look(pose, now) {
  const eye = [pose[12], pose[13], pose[14]], dir = [-pose[8], -pose[9], -pose[10]];
  refresh();
  const buf = tiles(eye);
  postMessage({ type: 'tiles', buf, voxel: map.voxel }, [buf.buffer]);
  if (now - last.survey < 900) return;
  last.survey = now;
  let n = 0;
  for (const p of points) if (p) n += p.length / 8;
  const all = new Float32Array(6 * n);
  let o = 0;
  for (const p of points) if (p) for (let i = 0; i < p.length; i += 8) for (let k = 0; k < 6; k++) all[o++] = p[i + k];
  outline = findOutline(all, size, outline);
  if (!outline) {
    postMessage({ type: 'survey', outline: null, gaps: [], hint: null, things });
    return;
  }
  const s = survey(map, outline), list = gaps(outline, s, eye, dir);
  if (now - last.things > 3500) {
    last.things = now;
    things = findThings(all, outline, map.voxel);
  }
  // orange patches: centre, side
  const patches = [];
  for (const side of s.sides) {
    side.patch.forEach((v, c) => {
      if (v === MISSING) patches.push(...patchPoint(outline, s, side, c % side.w, Math.floor(c / side.w)), 'floor ceiling'.includes(side.name) ? 1 : side.name[0] === 'x' ? 0 : 2);
    });
  }
  // floor plan for the corner map: 1 free, 2 something stands there
  const [nx, ny, nz] = s.n, floor = new Uint8Array(nx * nz);
  for (let i = 0; i < nx; i++) for (let k = 0; k < nz; k++) {
    let v = 0;
    for (let j = 1; j < Math.min(ny, 8); j++) { const c = s.state[(i * ny + j) * nz + k]; if (c === 2) { v = 2; break; } if (c === 1) v = 1; }
    floor[i * nz + k] = v;
  }
  postMessage({
    type: 'survey', outline, gaps: list.slice(0, 20), hint: hint(list[0], eye, null, null, dir), missing: s.missing, seen: s.seen, things,
    patches: new Float32Array(patches), plan: { floor, nx, nz, missing: s.sides.map(q => ({ name: q.name, w: q.w, h: q.h, patch: q.patch })) },
  });
}

const times = (a, b) => { const o = new Float32Array(16); for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) for (let k = 0; k < 4; k++) o[c * 4 + r] += a[k * 4 + r] * b[c * 4 + k]; return o; };

async function photoFile(photo) {
  const c = new OffscreenCanvas(photo.w, photo.h);
  c.getContext('2d').putImageData(new ImageData(new Uint8ClampedArray(photo.data.buffer), photo.w, photo.h), 0, 0);
  return c.convertToBlob({ type: 'image/jpeg', quality: 0.88 });
}

function brightness(photo) {
  let s = 0, n = 0;
  for (let i = 0; i < photo.data.length; i += 4 * 97) { s += photo.data[i] + photo.data[i + 1] + photo.data[i + 2]; n += 3; }
  return n ? s / n : 0;
}

async function picture(m) {
  const lens = m.lens, photo = m.photo;
  const d = m.depth ? upright(m.depth, lens) : null;
  const k = photo ? [lens[0] * photo.w, lens[1] * photo.h, lens[2] * photo.w, lens[3] * photo.h, photo.w, photo.h] : null;
  if (d && m.pose && m.fuse) {
    const pose = m.join ? times(m.join, m.pose) : m.pose;   // a later part, brought into the frame of the first
    map.add(d.z, d.w, d.h, pose, d.k, photo ? { data: photo.data, w: photo.w, h: photo.h, k } : null);
    if (m.now - last.tiles > 300) {
      last.tiles = m.now;
      look(pose, m.now);
    }
  }
  if (!m.save) return;
  const light = photo ? brightness(photo) : null;
  const [jpg, png] = await Promise.all([photo ? photoFile(photo) : null, d ? png16(d.z, d.w, d.h) : null]);
  postMessage({ type: 'picture', light, jpg, png, line: { i: m.i, t: m.t, part: m.part, pose: m.pose ? Array.from(m.pose) : null, k, kd: d ? d.k : null, move: m.move || null } });
}

onmessage = ({ data: m }) => {
  if (m.type === 'start') {
    map = new LiveMap({ voxel: m.voxel || 0.05 });
    size = m.size || null;
    outline = null;
    things = [];
    points.length = stamp.length = 0;
    last = { tiles: 0, survey: 0, things: 0 };
  } else if (m.type === 'size') {
    size = m.size;
  } else if (m.type === 'picture') {
    busy = busy.then(() => picture(m)).catch(e => postMessage({ type: 'error', text: String(e && e.message || e) })).then(() => postMessage({ type: 'free' }));
  }
};
postMessage({ type: 'hello', cells: CELLS });
