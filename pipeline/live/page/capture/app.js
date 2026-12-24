/**
 * Namma Space: filming a room with a phone. One screen after the other, few words, nothing has to be typed.
 * Pictures go to the phone's own memory first (store.js), then to the laptop when it is near (send.js).
 */

import { crc32 } from './depth.js';
import { Paint } from './draw.js';
import { Sender, ask, hello, laptop, readLink } from './send.js';
import * as store from './store.js';
import { lens, open, supported } from './xr.js';

const $ = id => document.getElementById(id), page = $('page'), hud = $('hud');
const DEPTH_MS = 190, PHOTO_MS = 390, PHOTO_MAX = 1000;                         // how often
const TURN_CALM = 6, TURN_SLOW = 45, TURN_FAST = 75;                             // degrees per second: 6 smear a photo by about 1 pixel, 45 by 10
const APPLE = /iPhone|iPad/.test(navigator.userAgent) && location.protocol === 'https:' ? 'On an iPhone: press "iPhone, or no internet at all" under the code on the laptop, and scan that one.' : '';     // Safari lets no public page talk to a laptop
const buzz = p => navigator.vibrate?.(p);
const clock = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const el = (tag, set = {}, ...inside) => { const e = Object.assign(document.createElement(tag), set); e.append(...inside); return e; };
const button = (text, go, main = false) => el('button', { className: main ? 'main' : '', onclick: go }, text);
const show = (...parts) => { page.replaceChildren(el('div', { className: 'brand' }, 'NAMMA SPACE'), ...parts); page.hidden = false; scrollTo(0, 0); };
const mul = (a, b) => { const o = new Float32Array(16); for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) for (let k = 0; k < 4; k++) o[c * 4 + r] += a[k * 4 + r] * b[c * 4 + k]; return o; };

// ---------- screens before and after filming ----------

async function home() {
  const can = await supported();
  const all = await store.rooms(), waiting = all.filter(r => !r.job), name = `Room ${all.length + 1}`;
  const size = ['Length', 'Width', 'Height'].map(t => el('input', { type: 'number', inputMode: 'decimal', step: '0.01', min: '1', max: '200', placeholder: 'm', ariaLabel: `${t} in metres` }));
  const box = el('details', { className: 'card' }, el('summary', {}, 'Room size, if you know it'),
    el('div', { className: 'row' }, ...size.map((e, i) => el('label', {}, ['Length', 'Width', 'Height'][i], e))), el('p', {}, can ? 'The gaps are then right from the first second.' : 'A video alone does not know metres, so please measure the room.'));
  const given = () => { const v = size.map(e => parseFloat(e.value)); return v.every(x => x >= 1 && x <= 200) ? v : null; };
  const start = button('START', () => film({ id: store.newId(), name, size: given(), started: Date.now(), seconds: 0, part: 0, next: 1, marks: [], joins: {} }), true);
  const video = el('input', { type: 'file', accept: 'video/*', hidden: true, onchange: () => video.files[0] && sendVideo(video.files[0], name, given()) });
  show(el('h1', {}, can ? 'Stand in the doorway' : 'Film a normal video'),
    el('p', {}, can ? 'Hold the phone upright. Press START, then walk slowly through the room.'
      : 'This phone cannot measure while filming. Walk slowly through the room with the normal camera, then send the video from here.'), ...(APPLE ? [el('p', {}, APPLE)] : []),
    box, el('div', { className: 'grow' }),
    ...waiting.map(r => el('div', { className: 'card' }, el('b', {}, `${r.name}: ${clock(r.seconds)} saved`),
      el('div', { className: 'row' }, ...(can ? [button('CONTINUE', () => film(r, true))] : []), button('BUILD IT', () => finish(r))))),
    ...(can ? [start] : []), el('div', { className: 'row' }, button('SEND A VIDEO', () => video.click(), !can), ...(can ? [button('PHONE CHECK', check)] : [])), video,
    ...all.filter(r => r.job).slice(0, 3).map(r => el('div', { className: 'card' }, el('b', {}, `${r.name}: on the laptop`), button('OPEN', () => finish(r)))));
}

async function check() {
  const list = el('ul', { className: 'checks' }), lines = {};
  for (const [k, t, s] of [['camera', 'CAMERA', 'Position and picture'], ['depth', 'DEPTH', 'Measuring while filming'], ['space', 'SPACE', 'Free memory on this phone'], ['laptop', 'LAPTOP', 'Reachable over Wi-Fi']]) list.append(lines[k] = el('li', { className: 'wait' }, t, el('small', {}, s)));
  const set = (k, state, text) => { lines[k].className = state; lines[k].lastChild.textContent = text; };
  const go = button('CHECK', async () => {
    go.disabled = true;
    const near = hello();                                 // from this tap: Chrome may ask to allow the local network
    const free = await navigator.storage?.estimate?.().catch(() => null), gb = free ? (free.quota - free.usage) / 1e9 : 0;
    set('space', gb > 1 ? 'ok' : 'maybe', gb > 1 ? `${Math.min(99, gb).toFixed(0)} GB free` : 'Less than 1 GB free: film short rooms, or make space');
    if (!(await supported())) { set('camera', 'no', 'This phone or browser cannot do it. Use Chrome on Android, or send a video.'); set('depth', 'no', 'Not available'); }
    else {
      const got = await probe();
      set('camera', got.frames ? (got.photos ? 'ok' : 'maybe') : 'no', got.frames ? (got.photos ? 'Position and picture work' : 'Position works, but not the picture: film a video as well') : got.error || 'No position. Allow the camera and try again.');
      set('depth', got.depths ? 'ok' : 'no', got.depths ? `${got.depths} measurements in 4 seconds` : 'This phone gives no depth. Film a normal video instead.');
    }
    set('laptop', await near ? 'ok' : 'maybe', laptop.near ? `Connected to ${laptop.name}` : laptop.blocked ? 'Wrong key: scan the QR code on the laptop again' : laptop.key ? 'Not found. Same Wi-Fi? You can still film: it is copied later.' : 'Scan the QR code on the laptop. You can still film without it.');
    go.disabled = false;
    go.textContent = 'CHECK AGAIN';
    try { localStorage.setItem('namma-checked', '1'); } catch { /* private mode */ }
  }, true);
  show(el('h1', {}, 'Phone check'), el('p', {}, 'Do this once, before you go. It asks for the camera and the local network.'), list, el('div', { className: 'grow' }), go, button('DONE', home));
}

/** Four seconds of camera: does position, picture and depth arrive? */
async function probe() {
  const got = { frames: 0, photos: 0, depths: 0 };
  let state = null;
  try {
    await new Promise((ok, no) => {
      let from = 0;
      const buttons = $('buttons');
      buttons.replaceChildren();
      $('say').textContent = 'MOVE THE PHONE SLOWLY';
      hud.hidden = false;
      open({ canvas: $('gl'), overlay: hud, onEnd: ok, onFrame: f => {
        from ||= f.time;
        if (f.pose) got.frames++;
        if (f.pose && got.frames % 8 === 0) { if (f.depth()) got.depths++; if (f.photo()) got.photos++; }
        if (f.time - from > 4000) { from = Infinity; state.session.end(); }
      } }).then(s => { state = s; }, no);
    });
  } catch (e) { got.error = e.message; }
  hud.hidden = true;
  return got;
}

async function finish(room) {
  await store.saveRoom(room);
  const text = el('p', {}), bar = el('i', { style: 'width:0%' }), title = el('h1', {}, 'Saved on this phone'), last = el('div', { className: 'row' });
  const file = button('SAVE FILE', async () => {
    file.disabled = true;
    const blob = await store.asFile(room, crc32), a = el('a', { href: URL.createObjectURL(blob), download: `${room.name.replace(/[^\w -]/g, '')}.zip` });
    a.click();
    file.disabled = false;
  });
  show(title, text, el('div', { className: 'bar' }, bar), el('div', { className: 'grow' }), last, button('NEXT ROOM', () => { stop = true; sender.stopped = true; home(); }, true), file);
  let stop = false;
  const sender = new Sender(room, (sent, all) => { bar.style.width = `${Math.min(60, 60 * sent / Math.max(1, all))}%`; text.textContent = `Copying to the laptop: ${sent} of ${all}`; });
  if (!room.job) {
    await hello();
    await sender.all();
    while (!stop && !room.job) {
      if (!laptop.near) text.textContent = laptop.key ? 'The laptop is not near. It is copied as soon as it is.' : 'Scan the QR code on the laptop to copy it, or save it as a file.';
      else if (!sender.left) await sender.finish().catch(() => { laptop.near = false; });
      if (!laptop.near) await hello();
      await new Promise(r => setTimeout(r, 1000));
    }
  }
  await watch(room.job, { text, bar, title, last }, () => stop, button('DELETE FROM PHONE', async e => { e.target.disabled = true; await store.remove(room.id); e.target.textContent = 'DELETED'; }));
}

/** Follows the work on the laptop until it is done. */
async function watch(id, { text, bar, title, last }, stopped, ...more) {
  while (!stopped()) {
    const job = await ask(`/job?id=${id}`).catch(() => null);
    if (job?.state) {
      bar.style.width = `${60 + 0.4 * job.percent}%`;
      text.textContent = job.text;
      title.textContent = job.scene ? 'Ready' : job.state === 'failed' ? 'It did not work' : 'The laptop is building';
      if (job.scene && !last.children.length) {
        last.append(el('a', { className: 'button main', href: `http://${laptop.address}/round2/?scene=${job.scene}&key=${laptop.key}` }, 'WALK THROUGH IT'), ...more);
      }
      if (job.state === 'done' || job.state === 'failed') return;
    }
    await new Promise(r => setTimeout(r, 1500));
  }
}

async function sendVideo(file, room, size) {
  const text = el('p', {}, 'Keep this page open.'), bar = el('i', { style: 'width:0%' }), title = el('h1', {}, 'Sending the video'), last = el('div', { className: 'row' });
  let stop = false;
  show(title, text, el('div', { className: 'bar' }, bar), el('div', { className: 'grow' }), last, button('BACK', () => { stop = true; home(); }));
  if (!(await hello())) { text.textContent = APPLE || 'The laptop is not near. Scan the QR code on the laptop, then try again.'; return; }
  const x = new XMLHttpRequest();                         // fetch cannot show the progress of an upload
  x.open('POST', `http://${laptop.address}/video?name=${encodeURIComponent(file.name)}&room=${encodeURIComponent(room)}&size=${(size || []).join('x')}`);
  x.setRequestHeader('x-key', laptop.key);
  x.upload.onprogress = e => { bar.style.width = `${60 * e.loaded / e.total}%`; };
  x.onload = () => { if (x.status === 200) watch(JSON.parse(x.responseText).job, { text, bar, title, last }, () => stop); else text.textContent = 'The laptop did not take it. Try again.'; };
  x.onerror = () => { text.textContent = 'The connection was cut. Try again.'; };
  x.send(file);
}

// ---------- filming ----------

let alive = null;

async function film(room, again = false) {
  await store.saveRoom(room);
  if (alive?.id !== room.id) {                            // the map of a paused room is kept while the page stays open
    alive?.worker.terminate();
    alive = { id: room.id, worker: new Worker(new URL('./work.js', import.meta.url), { type: 'module' }) };
    alive.worker.postMessage({ type: 'start', size: room.size });
  }
  const { worker } = alive;
  const sender = new Sender(room), say = $('say'), labels = $('labels');
  let paint = null, state = null, inFlight = 0, lastDepth = -1e9, lastPhoto = -1e9, before = null, pace = [0, 0], slowUntil = 0, dark = 0;
  let sv = null, ended = null, message = '', tagTime = 0, lostAt = 0, wasLost = false, ghost = null, waitMatch = again, base = null, resets = 0, gapCount = null, asked = false;
  let started = 0;
  if (again) room.part++;

  const tell = (text, bad = false) => { if (text !== message) { message = text; say.textContent = text; say.className = bad ? 'bad' : ''; } };
  const buttons = (...b) => $('buttons').replaceChildren(...b);
  const hold = (text, go) => {                            // has to be held, so that nobody ends a recording by accident
    const b = el('button', {}, text, el('i'));
    let t = 0;
    const off = () => { clearTimeout(t); b.classList.remove('holding'); };
    b.onpointerdown = () => { b.classList.add('holding'); t = setTimeout(() => { off(); buzz(60); go(); }, 800); };
    b.onpointerup = b.onpointerleave = b.onpointercancel = off;
    b.onkeydown = e => { if (e.key === 'Enter') go(); };
    return b;
  };
  const normal = () => buttons(
    button('MARK DOOR', () => { if (base) { room.marks.push({ name: room.marks.length ? `Door ${room.marks.length + 1}` : 'Door', position: ahead(), source: 'person' }); buzz(40); } }),
    hold('HOLD TO FINISH', () => {
      if (sv?.gaps.length && !asked) {
        asked = true;
        tell(`${sv.gaps.length} ${sv.gaps.length > 1 ? 'GAPS' : 'GAP'} LEFT`);
        buttons(button('GO BACK', () => { asked = false; normal(); }), button('FINISH', stop, true));
      } else stop();
    }));
  const fresh = () => { worker.postMessage({ type: 'start', size: room.size }); paint?.clear(); sv = null; };
  const stop = () => { ended = 'done'; state?.session.end().catch(() => {}); };
  const ahead = () => [base[12] - 1.2 * base[8], base[13] - 0.2, base[14] - 1.2 * base[10]];

  worker.onmessage = async ({ data: m }) => {
    if (m.type === 'free') inFlight--;
    else if (m.type === 'tiles') paint?.set('done', m.buf, 0.9 * m.voxel);
    else if (m.type === 'survey') {
      sv = m;
      if (m.outline && paint) paint.set('gaps', m.patches, 0.19, m.outline.yaw);
      const n = m.outline ? m.gaps.length : null;
      if (n !== null && gapCount !== null && n < gapCount) buzz(50);
      gapCount = n;
      $('gaps').textContent = n === null ? '' : n ? `GAPS ${n}` : 'NO GAPS';
      $('gaps').className = n ? '' : 'none';
      plan(m);
      if (laptop.near) ask('/live', { method: 'POST', type: 'application/json', body: JSON.stringify({ id: room.id, name: room.name, seconds: room.seconds, pictures: room.next - 1, gaps: n, things: m.things.map(t => t.name), part: room.part }) }).catch(() => {});
    } else if (m.type === 'picture') {
      dark = m.light !== null && m.light < 28 ? dark + 1 : 0;
      await store.savePicture(room.id, m.line, m.jpg, m.png);
      sender.add(m.line.i);
      if (m.jpg && m.line.pose) ghost = m.jpg;
    }
  };

  const plan = m => {
    const c = $('plan'), g = c.getContext('2d'), o = m.outline;
    g.clearRect(0, 0, 260, 260);
    if (!o || !m.plan) return;
    const { floor, nx, nz, missing } = m.plan, s = 220 / Math.max(nx, nz), x0 = 130 - nx * s / 2, y0 = 130 - nz * s / 2;
    for (let i = 0; i < nx; i++) for (let k = 0; k < nz; k++) { const v = floor[i * nz + k]; if (v) { g.fillStyle = v === 2 ? '#c9c9d2' : '#3c3c48'; g.fillRect(x0 + i * s, y0 + k * s, s + 0.5, s + 0.5); } }
    g.strokeStyle = '#8b8b98'; g.lineWidth = 3; g.strokeRect(x0, y0, nx * s, nz * s);
    g.fillStyle = '#ff9428';
    for (const q of missing) q.patch.forEach((v, n) => {
      if (v !== 2) return;
      const u = n % q.w;
      if (q.name === 'floor') g.fillRect(x0 + u * s, y0 + Math.floor(n / q.w) * s, s, s);
      else if (q.name === 'x0' || q.name === 'x1') g.fillRect(q.name === 'x0' ? x0 - 4 : x0 + nx * s - 4, y0 + u * s, 8, s);
      else if (q.name !== 'ceiling') g.fillRect(x0 + u * s, q.name === 'z0' ? y0 - 4 : y0 + nz * s - 4, s, 8);
    });
    if (!base) return;
    const cs = Math.cos(o.yaw), sn = Math.sin(o.yaw), at = (x, z) => [x0 + (cs * x + sn * z - o.x0) / (o.x1 - o.x0) * nx * s, y0 + (-sn * x + cs * z - o.z0) / (o.z1 - o.z0) * nz * s];
    const [px, py] = at(base[12], base[14]), [qx, qy] = at(base[12] - base[8], base[14] - base[10]), a = Math.atan2(qy - py, qx - px);
    g.fillStyle = 'rgb(80 160 255 / 0.45)'; g.beginPath(); g.moveTo(px, py); g.arc(px, py, 46, a - 0.4, a + 0.4); g.fill();
    g.fillStyle = '#50a0ff'; g.beginPath(); g.arc(px, py, 9, 0, 7); g.fill();
  };

  /** Names on things, and the way to the next gap */
  const overlay = (f, pose) => {
    const w = innerWidth, h = innerHeight, view = mul(f.unpose, joinBack()), all = [...(sv?.things || []), ...room.marks];
    while (labels.children.length < all.length) labels.append(el('span'));
    [...labels.children].forEach((e, i) => {
      const p = all[i] && project(view, f.projection, all[i].position);
      e.hidden = !p || p.z > 6;
      if (!e.hidden) { e.textContent = all[i].name; e.style.transform = `translate(-50%, -50%) translate(${p.x * w}px, ${p.y * h}px)`; }
    });
    const gap = sv?.gaps[0], ring = $('ring'), arrow = $('arrow');
    if (!gap || waitMatch || wasLost) { ring.hidden = arrow.hidden = true; return; }
    const p = project(view, f.projection, gap.target);
    ring.hidden = !(p && p.x > 0.05 && p.x < 0.95 && p.y > 0.1 && p.y < 0.8);
    arrow.hidden = !ring.hidden;
    if (!ring.hidden) ring.style.transform = `translate(${p.x * w}px, ${p.y * h}px)`;
    else {
      const [x, y] = turn(view, gap.target);
      arrow.style.transform = `translate(${x * w * 0.34}px, ${-y * h * 0.22}px) rotate(${Math.atan2(x, y)}rad)`;
    }
  };
  const joinBack = () => { const j = room.joins[room.part]; return j ? inverse(j) : ONE; };

  const onFrame = f => {
    paint ||= new Paint(f.gl);
    const now = f.time;
    if (f.hidden) return;
    if (!started && f.tracking) { started = now; buzz(60); }
    if (!started) { tell('MOVE THE PHONE SLOWLY'); return; }
    if (state && state.resets !== resets) { resets = state.resets; room.part++; waitMatch = !!ghost; if (!ghost) fresh(); }

    if (!f.tracking) {
      lostAt ||= now;
      if (now - lostAt > 1000 && !wasLost) { wasLost = true; buzz(500); showGhost(); }
      if (wasLost) tell('LOST. POINT BACK AT THIS', true);
    } else {
      lostAt = 0;
      if (wasLost) { wasLost = false; hideGhost(); }
    }

    if (waitMatch && f.tracking) {                        // after a break: stand where the last picture was taken
      showGhost();
      tell('STAND WHERE YOU STOPPED. MATCH THE PICTURE');
      if (!$('buttons').dataset.match) {
        $('buttons').dataset.match = '1';
        const go = keep => () => {
          if (keep && room.last && cur) room.joins[room.part] = Array.from(level(mul(room.last, inverse(cur))));
          else fresh();
          waitMatch = false; delete $('buttons').dataset.match; hideGhost(); normal();
        };
        buttons(button('START NEW', go(false)), button('IT MATCHES', go(true), true));
      }
      cur = f.pose;
      return;
    }
    cur = f.pose;
    if (f.pose) base = room.joins[room.part] ? mul(room.joins[room.part], f.pose) : f.pose;

    // how fast is the phone turning?
    let speed = 0, move = null;
    if (f.pose && before && now > before.time) {
      speed = angle(before.pose, f.pose) / ((now - before.time) / 1000);
      move = motion(before.pose, f.pose, (now - before.time) / 1000);
    }
    const calmer = 0.5 * (pace[1] + speed), dip = pace[0] >= pace[1] && calmer > pace[1];      // just past the slowest moment of a swing
    pace = [pace[1], calmer];
    if (f.pose && (!before || now - before.time > 60)) before = { pose: Float32Array.from(f.pose), time: now };
    if (speed > TURN_FAST) { if (now > slowUntil) buzz([60, 80, 60]); slowUntil = now + 900; }

    // a photo when the hand is quiet, or at the slowest moment of its swing: turning smears it
    const photoDue = now - lastPhoto >= PHOTO_MS && (speed < TURN_CALM || (dip && speed < TURN_SLOW) || now - lastPhoto > PHOTO_MAX);
    if (inFlight < 3 && (now - lastDepth >= DEPTH_MS || photoDue) && f.view) {
      const depth = f.tracking ? f.depth() : null, photo = photoDue ? f.photo() : null;
      if (depth || photo) {
        lastDepth = now;
        if (photo) lastPhoto = now;
        const pose = f.tracking ? Float32Array.from(f.pose) : null;
        if (pose) room.last = Array.from(base);
        inFlight++;
        worker.postMessage({ type: 'picture', now, i: room.next++, t: (now - started) / 1000 + baseTime, part: room.part, lens: lens(f.projection), save: true,
          pose, move, fuse: speed < TURN_SLOW, join: room.joins[room.part] || null, depth, photo }, [...(depth ? [depth.raw] : []), ...(photo ? [photo.data.buffer] : [])]);
      }
    }
    room.seconds = baseTime + (now - started) / 1000;
    if (now - tagTime > 250) {
      tagTime = now;
      $('saved').textContent = `${clock(room.seconds)} SAVED`;
      if (Math.floor(room.seconds) % 5 === 0) store.saveRoom(room);
      if (!wasLost && !asked) {
        if (now < slowUntil) tell('SLOWER', true);
        else if (dark > 3) tell('TOO DARK. SWITCH ON THE LIGHT', true);
        else if (room.seconds - baseTime < 6) tell('PAINT THE ROOM GREEN');
        else tell(sv?.gaps.length ? (sv.hint?.text || '').toUpperCase() : sv?.outline ? 'EVERYTHING IS GREEN. YOU CAN FINISH' : 'PAINT THE ROOM GREEN');
      }
    }
    if (f.unpose && f.box) {
      paint.draw(mul(f.unpose, joinBack()), f.projection, f.box);
      overlay(f, f.pose);
    }
  };
  let cur = null;
  const baseTime = room.seconds;
  const showGhost = () => { if (ghost && $('ghost').hidden) { $('ghost').src = URL.createObjectURL(ghost); $('ghost').hidden = false; } };
  const hideGhost = () => { if (!$('ghost').hidden) { URL.revokeObjectURL($('ghost').src); $('ghost').hidden = true; } };
  if (again) for (const i of (await store.numbers(room.id)).reverse()) { const p = await store.picture(room.id, i); if (p.jpg && p.line.pose) { ghost = p.jpg; break; } }

  const onEnd = async s => {
    hud.hidden = true;
    hideGhost();
    labels.replaceChildren();
    delete $('buttons').dataset.match;
    for (let n = 0; inFlight > 0 && n < 50; n++) await new Promise(r => setTimeout(r, 100));
    await store.saveRoom(room);
    if (ended === 'done') { sender.stopped = true; worker.terminate(); alive = null; finish(room); return; }
    if (s.lostContext) { show(el('h1', {}, 'The camera stopped'), el('p', {}, `${clock(room.seconds)} saved. On this phone the picture cannot be used while measuring.`), el('div', { className: 'grow' }), button('CONTINUE', () => film(room, true), true), button('FINISH', () => finish(room))); return; }
    show(el('h1', {}, 'Paused'), el('p', {}, `${clock(room.seconds)} saved. Stand where you stopped.`), el('div', { className: 'grow' }), button('CONTINUE', () => { sender.stopped = true; film(room, true); }, true), button('FINISH', () => { sender.stopped = true; finish(room); }));
  };

  if (laptop.key) hello().then(() => sender.all());
  $('saved').textContent = '0:00';
  $('gaps').textContent = '';
  normal();
  hud.hidden = false;
  page.hidden = true;
  try {
    state = await open({ canvas: $('gl'), overlay: hud, onFrame, onEnd });
    navigator.getBattery?.().then(b => b.addEventListener('levelchange', () => { if (b.level < 0.05 && !b.charging) stop(); }));
  } catch (e) {
    hud.hidden = true;
    show(el('h1', {}, 'The camera did not start'), el('p', {}, `Allow the camera for this page and try again. (${e.message})`), el('div', { className: 'grow' }), button('TRY AGAIN', () => film(room, again), true), button('BACK', home));
  }
}

// ---------- small geometry ----------

const ONE = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);

/** Inverse of a turn and a shift */
function inverse(m) {
  const o = new Float32Array(16);
  for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) o[c * 4 + r] = m[r * 4 + c];
  for (let r = 0; r < 3; r++) o[12 + r] = -(o[r] * m[12] + o[4 + r] * m[13] + o[8 + r] * m[14]);
  o[15] = 1;
  return o;
}

/** Keeps only the turn about the vertical and the shift: both parts know which way is down */
function level(m) {
  const a = Math.atan2(m[8], m[0]), c = Math.cos(a), s = Math.sin(a);
  return new Float32Array([c, 0, -s, 0, 0, 1, 0, 0, s, 0, c, 0, m[12], m[13], m[14], 1]);
}

/** Turn (radians per second) and way (metres per second) from pose a to pose b in s seconds, along the camera's own axes: x right, y down, z ahead */
function motion(a, b, s) {
  const m = (r, c) => a[r * 4] * b[c * 4] + a[r * 4 + 1] * b[c * 4 + 1] + a[r * 4 + 2] * b[c * 4 + 2];
  const way = r => a[r * 4] * (b[12] - a[12]) + a[r * 4 + 1] * (b[13] - a[13]) + a[r * 4 + 2] * (b[14] - a[14]);
  return [(m(2, 1) - m(1, 2)) / 2, -(m(0, 2) - m(2, 0)) / 2, -(m(1, 0) - m(0, 1)) / 2, way(0), -way(1), -way(2)].map(v => +(v / s).toFixed(4));
}

function angle(a, b) {
  let t = 0;
  for (let c = 0; c < 3; c++) for (let r = 0; r < 3; r++) t += a[c * 4 + r] * b[c * 4 + r];
  return Math.acos(Math.max(-1, Math.min(1, (t - 1) / 2))) * 180 / Math.PI;
}

/** Place on the screen from 0 to 1, or null behind the camera */
function project(view, proj, p) {
  const v = [0, 1, 2].map(r => view[r] * p[0] + view[4 + r] * p[1] + view[8 + r] * p[2] + view[12 + r]);
  if (v[2] > -0.2) return null;
  return { x: 0.5 + (proj[0] * v[0] + proj[8] * v[2]) / -v[2] / 2, y: 0.5 - (proj[5] * v[1] + proj[9] * v[2]) / -v[2] / 2, z: -v[2] };
}

/** Which way to turn: right and up, length 1 */
function turn(view, p) {
  const v = [0, 1].map(r => view[r] * p[0] + view[4 + r] * p[1] + view[8 + r] * p[2] + view[12 + r]), n = Math.hypot(...v) || 1;
  return [v[0] / n, v[1] / n];
}

readLink();
if ('serviceWorker' in navigator && isSecureContext) navigator.serviceWorker.register('capture-sw.js', { scope: './capture' }).catch(() => {});
let checked = false;
try { checked = !!localStorage.getItem('namma-checked'); } catch { /* private mode */ }
if (checked || !(await supported())) home(); else check();
