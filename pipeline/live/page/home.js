/** Namma Space: start page on the laptop. Reads /api/state once a second; everything else is a button. */

import { el, get, post, sizeFields, upload } from './laptop.js';

const way = document.getElementById('way'), parts = {};
let open = '', state = null, drawn = '';

const when = (t, a, b) => (t ? a : b);
const metres = s => (s ? s.map(v => v.toFixed(2)).join(' × ') + ' m' : '');

// ---------- the four ways ----------

parts.phone = async () => {
  await post('/api/phone');
  const live = el('p', { className: 'live' }, 'Waiting for the phone');
  parts.phone.update = s => {
    const p = s.phone, v = p.live, near = p.last !== null && p.last !== undefined && p.last < 12;
    live.replaceChildren(near && v && p.last < 6 ? `${v.name}: ${Math.floor(v.seconds / 60)}:${String(Math.floor(v.seconds % 60)).padStart(2, '0')} filmed, ` : near ? 'The phone is connected. Press START on it.' : 'Waiting for the phone');
    if (near && v && p.last < 6) live.append(el('span', { className: v.gaps ? 'gap' : 'good' }, v.gaps === null ? 'looking for the walls' : v.gaps ? `${v.gaps} gaps left` : 'no gaps'), v.things?.length ? `, ${v.things.join(', ')}` : '');
  };
  const code = el('img', { src: `/api/qr.png?t=${Date.now()}`, alt: 'Code for the phone', width: 232, height: 232 });
  const other = el('button', { className: 'quiet', onclick: () => { const d = code.src.includes('direct'); code.src = `/api/qr.png?${d ? '' : 'kind=direct&'}t=${Date.now()}`; other.textContent = d ? 'iPhone, or no internet at all' : 'Back to the normal code'; text.textContent = d ? normal : direct; } }, 'iPhone, or no internet at all');
  const normal = 'Phone and laptop must be in the same Wi-Fi; the phone\'s own hotspot is best. Point the phone\'s camera at the code and open the link in Chrome.';
  const direct = 'This code opens the page straight from this laptop. Without internet the live view does not start here, but a normal video can be sent: film with the normal camera, then press SEND A VIDEO.';
  const text = el('p', {}, normal);
  return el('div', { className: 'split' }, code, el('div', { className: 'form' }, el('h2', {}, 'Scan with the phone'), text, live, other));
};

const fromFile = (kind, accept, more = []) => async () => {
  const name = el('input', { placeholder: 'Room name', value: '' }), size = sizeFields(), file = el('input', { type: 'file', accept });
  const bar = el('i', { style: 'width:0%' }), box = el('div', { className: 'bar', hidden: true }, bar), said = el('p', {});
  const go = el('button', { className: 'main', onclick: async () => {
    if (!file.files[0]) { said.textContent = 'Choose a file first.'; return; }
    go.disabled = true;
    box.hidden = false;
    try {
      const r = await upload(file.files[0], v => { bar.style.width = `${v}%`; });
      const isRoom = file.files[0].name.toLowerCase().endsWith('.zip');
      await post('/api/job', { kind: isRoom ? 'recording' : kind, file: r.file, name: name.value || file.files[0].name.replace(/\.\w+$/, ''), size: size.value(), ...Object.fromEntries(more.map(m => [m.id, m.value])) });
      choose('');
    } catch (e) { said.textContent = e.message; go.disabled = false; }
  } }, 'Build');
  return el('div', { className: 'form' }, el('h2', {}, kind === 'video' ? 'A video, or a room saved on the phone (.zip)' : 'A scan from another app'), file,
    el('div', { className: 'fields' }, el('label', {}, 'Name', name), ...size.parts, ...more.map(m => el('label', {}, m.title, m))),
    el('p', {}, kind === 'video' ? 'The size is needed for a video: a camera alone cannot tell metres. In about a minute you can walk in a sketch with the photos on its walls; the measured room follows if the video allows it.'
      : 'Leave the size empty if the scan is already in metres.'), box, go, said);
};
parts.video = fromFile('video', 'video/*,.zip');
const up = el('select', { id: 'up', title: 'Which way is up' }, ...[['auto', 'Find out'], ['y', 'Y'], ['z', 'Z']].map(([value, t]) => el('option', { value }, t)));
parts.scan = fromFile('scan', '.ply,.spz', [up]);
parts.drone = async () => (await import('./drone.js')).panel(parts.drone);

async function choose(which) {
  open = open === which ? '' : which;
  for (const b of document.querySelectorAll('[data-way]')) b.setAttribute('aria-expanded', b.dataset.way === open);
  way.replaceChildren();
  if (!open) return;
  const now = open;
  try {
    const body = await parts[now]();
    if (open === now) way.replaceChildren(body);
    if (state) parts[now].update?.(state);
  } catch (e) { way.replaceChildren(el('p', { className: 'bad' }, e.message)); }
}
for (const b of document.querySelectorAll('[data-way]')) b.onclick = () => choose(b.dataset.way);

// ---------- jobs and rooms ----------

function jobs(list) {
  const now = list.filter(j => j.state === 'waiting' || j.state === 'running' || j.state === 'ready' || (j.state === 'failed' && !hidden.has(j.id)) || (j.ended && Date.now() / 1000 - j.ended < 60 && !hidden.has(j.id)));
  document.getElementById('work').hidden = !now.length;
  document.getElementById('jobs').replaceChildren(...now.map(j => el('div', { className: 'card job' }, el('div', {}, el('b', {}, j.name), el('p', { className: j.state === 'failed' ? 'bad' : '' }, j.text)),
    el('div', { className: 'fields' }, ...when(j.scene, [el('a', { className: 'button main', href: `/round2/?scene=${j.scene}`, target: '_blank' }, 'Walk')], []),
      ...when(j.state === 'failed', [el('button', { onclick: () => { hidden.add(j.id); post('/api/job', { again: j.id }); } }, 'Again')], []),
      ...when(j.state === 'failed' || j.state === 'done', [el('button', { className: 'quiet', onclick: () => { hidden.add(j.id); tick(); } }, 'Close')], [])),
    el('div', { className: 'bar' }, el('i', { style: `width:${j.percent}%` })))));
}
const hidden = new Set();

function rooms(list) {
  const key = JSON.stringify(list);
  if (key === drawn) return;
  drawn = key;
  document.getElementById('rooms').replaceChildren(...(list.length ? list.map(r => el('div', { className: 'card room' },
    el('img', { src: `/api/scene/${r.scene}/plan.jpg?v=${r.changed}`, alt: `${r.name} from above`, loading: 'lazy' }),
    el('div', {}, el('b', {}, r.name, r.sketch ? el('em', { className: 'tag', style: 'margin-left:8px' }, 'SKETCH') : ''), el('small', {}, [metres(r.size_m), { phone: 'filmed with a phone', drone: 'simulated drone flight', video: 'from a video' }[r.option]].filter(Boolean).join(', ') || r.kind || ''),
      r.not_seen_m2 > 0.5 ? el('small', {}, `${r.not_seen_m2} m² marked NOT SEEN`) : '', r.note ? el('span', { className: 'note' }, r.note) : '',
      el('nav', {}, el('a', { className: 'button main', href: `/round2/?scene=${r.scene}`, target: '_blank' }, 'Walk'), el('a', { className: 'button', href: `/fix.html?scene=${r.scene}` }, 'Fix'))))) : [el('p', {}, 'No rooms yet. Choose a way above.')]));
}

async function tick() {
  try {
    state = await get('/api/state');
    jobs(state.jobs);
    rooms(state.rooms);
    if (open) parts[open].update?.(state);
  } catch { document.getElementById('jobs').replaceChildren(el('p', { className: 'bad' }, 'The program has stopped. Start it again with the icon.')); document.getElementById('work').hidden = false; }
}
document.getElementById('quit').onclick = async () => { if (confirm('Quit Namma Space? Rooms being built go on.')) { await post('/api/quit'); document.body.replaceChildren(el('main', {}, el('h1', {}, 'Namma Space is closed'))); } };
tick();
setInterval(tick, 1000);
