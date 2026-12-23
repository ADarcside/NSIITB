/** Runs the phone's live map in Node on frames written by tests/pipeline/test_live_map.py and prints what it found. */
import fs from 'node:fs';
import { CELLS, LiveMap } from '../../pipeline/live/page/capture/livemap.js';
import { findOutline, gaps, hint, survey } from '../../pipeline/live/page/capture/guide.js';

const job = JSON.parse(fs.readFileSync(process.argv[2] + '.json')), raw = fs.readFileSync(process.argv[2] + '.bin');
const { w, h, kd, poses, size } = job, map = new LiveMap({ voxel: job.voxel });
let at = 0, ms = 0;
for (const pose of poses) {
  const depth = new Float32Array(raw.buffer.slice(raw.byteOffset + at, raw.byteOffset + at + w * h * 4));
  const data = new Uint8Array(raw.buffer, raw.byteOffset + at + w * h * 4, w * h * 4);
  at += w * h * 8;
  const t = performance.now();
  map.add(depth, w, h, pose, kd, { data, w, h, k: kd });
  ms += performance.now() - t;
}
const points = [], rgb = [0, 0, 0];
let views = 0, weight = 0;
for (let b = 0; b < map.n; b++) {
  map.surfaceOf(b, (x, y, z, nx, ny, nz, v) => {
    points.push(x, y, z, nx, ny, nz);
    for (let i = 0; i < 3; i++) rgb[i] += map.rgb[3 * v + i];
    for (let u = map.views[v]; u; u >>= 1) views += u & 1;
  });
}
for (let i = 0; i < map.n * CELLS; i++) weight += map.weight[i];
const n = points.length / 6, sum = [0, 1, 2].map(k => { let s = 0; for (let i = k; i < points.length; i += 6) s += points[i]; return s; });
const out = { blocks: map.n, n, sum, rgb: rgb.map(v => v / n), views, weight, ms: ms / poses.length };
const o = findOutline(new Float32Array(points), size);
if (o) {
  const s = survey(map, o), p = poses[poses.length - 1], eye = [p[12], p[13], p[14]], ahead = [-p[8], -p[9], -p[10]];
  const list = gaps(o, s, eye, ahead);
  Object.assign(out, { outline: o, coverage: s.coverage, missing: s.missing, gaps: list, hint: hint(list[0], eye, null, null, ahead) });
}
console.log(JSON.stringify(out));
