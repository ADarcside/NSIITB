/** Namma Space: quick fixes with the mouse, on the room seen from above. Steps are only stored when SAVE is pressed. */

import { el, get, post } from './laptop.js';

const scene = new URLSearchParams(location.search).get('scene'), sheet = document.getElementById('sheet'), side = document.getElementById('side');
const NS = 'http://www.w3.org/2000/svg', base = `/api/scene/${scene}/`;
const svg = (tag, set = {}, ...inside) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(set)) e.setAttribute(k, v); e.append(...inside); return e; };
let room, view, things, steps, saved, on = null, mode = '', tape = [], busy = false, note = '', failed = [], version = Date.now(), field = null;

const copy = v => JSON.parse(JSON.stringify(v));
const corners = t => { const a = (t.turn || 0) * Math.PI / 180, c = Math.cos(a), s = Math.sin(a), l = t.length / 2, w = t.width / 2; return [[l, w], [l, -w], [-l, -w], [-l, w]].map(([u, v]) => [t.x + u * c - v * s, t.z + u * s + v * c]); };
const path = t => corners(t).map(p => p.map(v => v.toFixed(3)).join(',')).join(' ');
const box = t => ({ name: t.name, x: t.x, z: t.z, length: t.length + (t.own ? 0 : 0.06), width: t.width + (t.own ? 0 : 0.06), turn: t.turn || 0, y0: t.y0 || 0, y1: t.own ? t.y1 : t.y1 + 0.45 });

async function load() {
  room = await get(`${base}things`);
  view = await get(`${base}plan.json`);
  version = Date.now();
  things = room.things.map((t, i) => ({ ...t, id: i }));
  steps = copy(room.actions);
  saved = JSON.stringify(steps);
  document.title = `${room.name} - Fix - Namma Space`;
  draw();
}

/** What a step looks like in words */
const words = s => ({ move: 'Moved', copy: 'Copied', remove: 'Removed', replace: 'Replaced', box: 'Added', true_length: 'Set a length' }[s.do] || s.do) + ' ' + (s.thing?.name || s.name || (s.metres ? `${s.metres} m` : ''));

function draw() {
  const w = view.w / view.ppm, h = view.h / view.ppm, s = svg('svg', { viewBox: `${view.x0} ${view.z0} ${w} ${h}`, role: 'img', 'aria-label': `${room.name} from above` });
  s.append(svg('defs', {}, svg('pattern', { id: 'hatch', width: 0.12, height: 0.12, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, svg('rect', { width: 0.12, height: 0.12, fill: '#b0b4b8' }), svg('rect', { width: 0.04, height: 0.12, fill: '#e88c28' }))));
  const picture = () => svg('image', { href: `${base}plan.jpg?v=${version}`, x: view.x0, y: view.z0, width: w, height: h });
  s.append(picture());
  for (const t of things) {
    if (t.from) {                                         // moved but not saved: the piece of the picture goes along
      const id = `cut${t.id}`;
      s.querySelector('defs').append(svg('clipPath', { id }, svg('polygon', { points: path(t.from) })));
      s.append(svg('polygon', { class: 'was', points: path(t.from) }));
      if (!t.gone) s.append(svg('g', { transform: `translate(${t.x} ${t.z}) rotate(${(t.turn || 0) - (t.from.turn || 0)}) translate(${-t.from.x} ${-t.from.z})` }, svg('g', { 'clip-path': `url(#${id})` }, picture())));
    }
    if (t.gone) continue;
    if (t.colour) s.append(svg('polygon', { points: path(t), fill: t.colour }));
    const p = svg('polygon', { class: `thing${t === on ? ' on' : ''}`, points: path(t) });
    p.onpointerdown = e => grab(e, t);
    s.append(p);
    s.append(Object.assign(svg('text', { x: t.x, y: t.z, 'font-size': Math.min(0.2, 0.3 * t.width + 0.04) }), { textContent: t.name || '' }));
  }
  if (on && !on.gone) {
    const a = (on.turn || 0) * Math.PI / 180, r = on.length / 2 + 0.22, k = svg('circle', { class: 'handle', cx: on.x + r * Math.cos(a), cy: on.z + r * Math.sin(a), r: 0.085 });
    k.onpointerdown = e => spin(e, on);
    s.append(k);
  }
  if (tape.length) s.append(svg('line', { class: 'tape', x1: tape[0][0], y1: tape[0][1], x2: (tape[1] || tape[0])[0], y2: (tape[1] || tape[0])[1] }), ...tape.map(p => svg('circle', { class: 'handle', cx: p[0], cy: p[1], r: 0.06 })));
  s.onpointerdown = e => { if (e.target.tagName === 'image' || e.target === s) ground(e); };
  sheet.replaceChildren(s);
  panel();
}

const at = e => { const s = sheet.firstChild, p = new DOMPoint(e.clientX, e.clientY).matrixTransform(s.getScreenCTM().inverse()); return [p.x, p.y]; };
function follow(e, move, up) {
  const go = v => move(at(v)), end = v => { removeEventListener('pointermove', go); removeEventListener('pointerup', end); up?.(at(v)); };
  addEventListener('pointermove', go);
  addEventListener('pointerup', end);
  e.preventDefault();
}
const start = t => { t.from ||= { x: t.x, z: t.z, length: t.length, width: t.width, turn: t.turn || 0 }; };

function grab(e, t) {
  if (busy) return;
  if (mode === 'tape') { ground(e); return; }
  on = t;
  const [x, z] = at(e), dx = t.x - x, dz = t.z - z, before = box(t);
  let moved = false;
  draw();
  follow(e, ([a, b]) => { if (!moved && Math.hypot(a - x, b - z) < 0.04) return; moved = true; start(t); t.x = a + dx; t.z = b + dz; draw(); }, () => { if (moved) moveStep(t, before); draw(); });
}
function spin(e, t) {
  const before = box(t);
  start(t);
  follow(e, ([a, b]) => { let d = Math.atan2(b - t.z, a - t.x) * 180 / Math.PI; for (const q of [-180, -90, 0, 90, 180]) if (Math.abs(d - q) < 4) d = q; t.turn = d; draw(); }, () => { moveStep(t, before); draw(); });
}
function moveStep(t, before) {
  const to = { x: +t.x.toFixed(3), z: +t.z.toFixed(3), turn: +(t.turn || 0).toFixed(1) }, last = steps.at(-1);
  if (last?.do === 'move' && last.id === t.id && steps.length > JSON.parse(saved).length) last.to = to;      // one step for one thing
  else steps.push({ do: 'move', id: t.id, thing: before, to });
}

/** On the floor: draw around something, or measure */
function ground(e) {
  if (busy) return;
  const [x, z] = at(e);
  if (mode === 'tape') {
    tape = tape.length >= 2 ? [[x, z]] : [...tape, [x, z]];
    draw();
    return;
  }
  const t = { id: Date.now(), name: '', own: true, x, z, length: 0.01, width: 0.01, turn: 0, y0: 0, y1: 2.2 };
  follow(e, ([a, b]) => { Object.assign(t, { x: (a + x) / 2, z: (b + z) / 2, length: Math.abs(a - x), width: Math.abs(b - z) }); if (!things.includes(t)) things.push(t); on = t; draw(); },
    () => { if (t.length < 0.1 || t.width < 0.1) { things = things.filter(q => q !== t); on = null; } draw(); });
}

const act = {
  remove() { start(on); on.gone = true; steps.push({ do: 'remove', id: on.id, thing: box(on) }); on = null; draw(); },
  add() {
    const x = view.x0 + view.w / view.ppm / 2, z = view.z0 + view.h / view.ppm / 2, t = { id: Date.now(), name: 'Box', x, z, length: 1, width: 0.6, turn: 0, y0: 0, y1: 0.75, colour: '#966e46', fresh: true };
    things.push(t);
    on = t;
    steps.push({ do: 'box', id: t.id, name: t.name, model: 'box', to: t });
    draw();
  },
  undo() { const s = steps.pop(); if (!s) return; if (steps.length < JSON.parse(saved).length) { save(); return; } const keep = steps; load().then(() => { replayView(keep); }); },
};

/** Shows steps that are not saved yet, after a fresh start from what is on disk */
function replayView(list) {
  steps = list;
  for (const s of list.slice(JSON.parse(saved).length)) {
    if (s.do === 'box') { things.push(s.to); continue; }
    let t = things.find(q => q.id === s.id);
    if (!t && s.thing) { t = { ...s.thing, id: s.id, own: true }; things.push(t); }
    if (!t) continue;
    start(t);
    if (s.do === 'move') Object.assign(t, s.to);
    if (s.do === 'remove') t.gone = true;
  }
  on = null;
  draw();
}

async function save() {
  busy = true;
  note = 'Writing the room. This takes a few seconds.';
  draw();
  try {
    const clean = steps.map(({ id, ...s }) => (s.do === 'box' ? { ...s, to: { x: s.to.x, z: s.to.z, length: s.to.length, width: s.to.width, turn: s.to.turn || 0, y0: s.to.y0, y1: s.to.y1, name: s.name } } : s));
    const { failed: bad, floor } = await post(`${base}fixes`, { actions: clean });
    failed = bad || [];
    note = failed.length ? '' : 'Saved.';
    if (floor && floor[1] < 0.75 * floor[0]) note += ` This closes a way: ${floor[0].toFixed(1)} m² of floor could be reached before, now ${floor[1].toFixed(1)} m².`;
  } catch (e) { note = e.message; }
  busy = false;
  on = null;
  tape = [];
  mode = '';
  await load();
}

function number(label, value, set, step = 0.01) {
  const i = el('input', { type: 'number', step: String(step), value: String(+value.toFixed(2)) });
  i.onchange = () => { const v = parseFloat(i.value); if (Number.isFinite(v)) { set(v); draw(); } };
  return el('label', {}, label, i);
}

function panel() {
  const changed = JSON.stringify(steps) !== saved, open = things.filter(t => /\?$/.test(t.name) && !t.gone);
  const parts = [el('div', {}, el('h1', {}, room.name), el('p', {}, `${room.size.map(v => v.toFixed(2)).join(' × ')} m`)), room.note ? el('p', { className: 'gap' }, room.note) : ''];
  if (on) {
    const t = on, name = el('input', { value: (t.name || '').replace(/\?$/, ''), placeholder: 'What is it?' });
    parts.push(el('div', { className: 'card stack' }, el('b', {}, t.name || 'Your selection'),
      t.fresh ? el('div', { className: 'fields' }, el('label', {}, 'Kind', kind(t)), number('Length', t.length, v => { t.length = v; }), number('Width', t.width, v => { t.width = v; }), number('Height', t.y1 - t.y0, v => { t.y1 = t.y0 + v; }))
        : el('p', {}, 'Drag it to move it. The round handle turns it.'),
      el('div', { className: 'fields' }, name, el('button', { onclick: async () => {
        if (!name.value.trim()) return;
        if (t.fresh) { t.name = name.value; const s = steps.find(q => q.id === t.id); if (s) s.name = name.value; draw(); return; }
        if (t.own) { t.name = name.value; draw(); return; }
        await post(`${base}name`, { old: t.name, new: name.value });
        t.name = name.value;
        draw();
      } }, /\?$/.test(t.name || '') ? 'That is right' : 'Name it')),
      el('div', { className: 'tools' }, el('button', { className: 'danger', onclick: act.remove, disabled: !!t.fresh }, 'Remove'), el('button', { onclick: () => { on = null; if (t.own && !t.from) things = things.filter(q => q !== t); draw(); } }, 'Done'))));
  } else if (mode === 'tape') {
    const d = tape.length === 2 ? Math.hypot(tape[0][0] - tape[1][0], tape[0][1] - tape[1][1]) : 0;
    field = el('input', { type: 'number', step: '0.01', placeholder: 'm', value: d ? d.toFixed(2) : '' });
    parts.push(el('div', { className: 'card stack' }, el('b', {}, 'One true length'), el('p', {}, d ? `Here it is ${d.toFixed(2)} m. What did the tape say?` : 'Click both ends of something you have measured, such as the longest wall. The whole room is then set to it.'),
      d ? el('div', { className: 'fields' }, field, el('button', { className: 'main', onclick: () => { const v = parseFloat(field.value); if (v > 0.3) { steps.push({ do: 'true_length', a: tape[0], b: tape[1], metres: v }); mode = ''; tape = []; save(); } } }, 'Set')) : '',
      el('button', { onclick: () => { mode = ''; tape = []; draw(); } }, 'Cancel')));
  } else {
    parts.push(el('p', {}, 'Click a thing, or draw a box around it.'),
      el('div', { className: 'tools' }, el('button', { onclick: act.add, disabled: busy }, 'Add a piece'), el('button', { onclick: () => { mode = 'tape'; draw(); }, disabled: busy }, 'Set a length')));
    if (open.length) parts.push(el('div', { className: 'card stack' }, el('b', {}, 'Are these right?'), ...open.slice(0, 6).map(t => el('div', { className: 'fields' }, el('button', { onclick: () => { on = t; draw(); } }, t.name),
      el('button', { onclick: async () => { const n = t.name.replace(/\?$/, ''); await post(`${base}name`, { old: t.name, new: n }); t.name = n; draw(); } }, 'Yes')))));
  }
  if (steps.length) parts.push(el('div', {}, el('h2', {}, 'Steps'), el('ol', { className: 'steps' }, ...steps.map((s, i) => { const bad = failed.find(f => f.startsWith(`Step ${i + 1} `)); return el('li', { className: bad ? 'bad' : '' }, bad ? `${words(s)}: ${bad.split(': ').slice(1).join(': ')}` : words(s)); }))));
  parts.push(el('div', { className: 'tools' }, el('button', { onclick: act.undo, disabled: busy || !steps.length }, 'Undo'), el('button', { className: 'main', onclick: save, disabled: busy || !changed }, 'Save')),
    note ? el('p', {}, note) : '', el('a', { className: 'button', href: `/round2/?scene=${scene}`, target: '_blank' }, 'Walk through it'));
  side.replaceChildren(...parts.filter(Boolean));
}
function kind(t) {
  const s = steps.find(q => q.id === t.id), sel = el('select', {}, ...['box', 'table', 'bed', 'chair', 'cupboard', 'shelf'].map(k => el('option', { value: k, selected: s?.model === k }, k)));
  sel.onchange = () => { s.model = sel.value; Object.assign(t, { table: { length: 1.2, width: 0.6, y1: 0.75 }, bed: { length: 1.95, width: 0.9, y1: 0.5 }, chair: { length: 0.45, width: 0.45, y1: 0.9 }, cupboard: { length: 1, width: 0.5, y1: 2 }, shelf: { length: 0.9, width: 0.3, y1: 1.8 } }[sel.value] || {}); draw(); };
  return sel;
}
addEventListener('beforeunload', e => { if (steps && JSON.stringify(steps) !== saved) e.preventDefault(); });
load().catch(e => { side.replaceChildren(el('p', { className: 'bad' }, e.message)); });
