/** Namma Space: the drone panel on the start page. Everything here is a simulation and says so. */

import { el, get, post } from './laptop.js';

const words = { hold: 'HOLD', on: 'GO ON', back: 'COME BACK', land: 'LAND NOW' };
const clock = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

export async function panel(part) {
  const box = el('div', { className: 'drone' }), state = await get('/api/state');
  part.update = s => { if (s.drone && !box.dataset.flying) fly(box, part); };
  if (state.drone) fly(box, part); else prepare(box, part, state.rooms.filter(r => !r.sketch));
  return box;
}

/** Room, door and time */
async function prepare(box, part, rooms) {
  delete box.dataset.flying;
  if (!rooms.length) { box.replaceChildren(el('p', {}, 'The simulated drone flies through a room that is already here. Build one first.')); return; }
  const pick = el('select', {}, ...rooms.map(r => el('option', { value: r.scene }, r.name))), said = el('p', {}, 'Click on the plan where the door is. The drone starts there.');
  const limit = el('select', {}, ...[[60, '1 minute'], [90, '1.5 minutes'], [120, '2 minutes'], [180, '3 minutes'], [0, 'No limit']].map(([v, t]) => el('option', { value: v, selected: v === 90 }, t)));
  const plan = el('canvas', { className: 'plan', width: 10, height: 10 });
  let door = null, info = null, picture = null;
  const draw = () => {
    const c = plan.getContext('2d');
    c.drawImage(picture, 0, 0);
    if (door) mark(c, (door[0] - info.x0) * info.ppm, (door[1] - info.z0) * info.ppm, 0.16 * info.ppm, 'START');
  };
  const load = async () => {
    const base = `/api/scene/${pick.value}/`;
    door = null;
    [info, picture] = await Promise.all([get(`${base}plan.json`), new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = `${base}plan.jpg`; })]);
    plan.width = info.w;
    plan.height = info.h;
    draw();
  };
  pick.onchange = load;
  plan.onclick = e => { const r = plan.getBoundingClientRect(); door = [info.x0 + (e.clientX - r.left) / r.width * info.w / info.ppm, info.z0 + (e.clientY - r.top) / r.height * info.h / info.ppm]; draw(); };
  const go = el('button', { className: 'main', onclick: async () => {
    if (!door) { said.textContent = 'First click on the plan where the door is.'; said.className = 'bad'; return; }
    go.disabled = true;
    try {
      await post('/api/drone/start', { scene: pick.value, door, limit: +limit.value || null, name: `${pick.selectedOptions[0].textContent}, drone` });
      fly(box, part);
    } catch (err) { said.textContent = err.message; go.disabled = false; }
  } }, 'START');
  box.replaceChildren(plan, el('div', { className: 'form' }, el('h2', {}, 'Drone ', el('em', { className: 'tag' }, 'SIMULATION')),
    el('div', { className: 'fields' }, el('label', {}, 'Room to fly in', pick), el('label', {}, 'Back in', limit)), said, go,
    el('p', {}, 'No real drone is connected. The drone knows only the size of the room and the door; what its cameras see comes from the finished room.')));
  load().catch(err => { said.textContent = err.message; });
}

function mark(c, x, y, r, text) {
  c.beginPath();
  c.arc(x, y, r, 0, 7);
  c.fillStyle = '#ffd700';
  c.fill();
  c.lineWidth = r / 5;
  c.strokeStyle = '#15130a';
  c.stroke();
  c.font = `700 ${1.1 * r}px sans-serif`;
  c.textAlign = 'center';
  c.lineWidth = r / 3;
  c.strokeText(text, x, y - 1.4 * r);
  c.fillText(text, x, y - 1.4 * r);
}

/** While it flies: the map it makes, and four orders */
function fly(box, part) {
  box.dataset.flying = '1';
  const map = el('canvas', { className: 'plan', width: 720, height: 520 }), text = el('b', { className: 'big' }), facts = el('p', {}), said = el('p', { className: 'bad' });
  const order = k => el('button', { className: k === 'land' ? 'danger' : '', onclick: () => post(`/api/drone/${k}`).then(() => { said.textContent = ''; }, err => { said.textContent = err.message; }) }, words[k]);
  const buttons = { hold: order('hold'), on: order('on'), back: order('back'), land: order('land') };
  const cut = el('input', { type: 'checkbox', onchange: () => post('/api/drone/link', { cut: cut.checked }) });
  const more = el('div', { className: 'fields' });
  box.replaceChildren(map, el('div', { className: 'form' }, el('h2', {}, 'Drone ', el('em', { className: 'tag' }, 'SIMULATION')), text, facts,
    el('div', { className: 'orders' }, buttons.hold, buttons.on, buttons.back, buttons.land), said,
    el('label', { className: 'check' }, cut, 'Cut the radio link (to see what it does alone)'), more));
  let waited = 0;
  const timer = setInterval(async () => {
    if (!box.isConnected) { clearInterval(timer); delete box.dataset.flying; return; }
    const s = await get('/api/drone').catch(() => null);
    if (!s || !s.phase) return;
    text.textContent = s.problem || (s.silent ? `No contact for ${s.silent} s. It goes on alone and comes back.` : s.text);
    facts.textContent = [`${clock(s.t)}${s.limit ? ` of ${clock(s.limit)}` : ''}`, `${Math.round(100 * s.captured)} % of what it found is filmed`, `battery ${Math.round(100 * s.battery)} %`].join('   ');
    const over = s.phase === 'done' || s.problem;
    buttons.hold.hidden = s.phase === 'hold';
    buttons.on.hidden = s.phase !== 'hold';
    for (const b of Object.values(buttons)) b.disabled = over || s.phase === 'land' || s.phase === 'loading';
    cut.disabled = over;
    if (s.map?.w) view(map, s);
    if ((s.job || s.problem || (over && ++waited > 10)) && !more.children.length) {
      clearInterval(timer);
      more.append(el('p', {}, s.job ? 'The room is being built below, in the same way as from a phone.' : ''),
        el('button', { onclick: async () => { await post('/api/drone/close'); prepare(box, part, (await get('/api/state')).rooms.filter(r => !r.sketch)); } }, 'Another flight'));
    }
  }, 500);
}

function view(canvas, s) {
  const m = s.map, k = Math.floor(Math.min(1100 / m.w, 760 / m.h)), c = canvas.getContext('2d');
  if (canvas.width !== m.w * k) { canvas.width = m.w * k; canvas.height = m.h * k; }
  const x = v => (v + m.size[0] / 2) / m.size[0] * m.w * k, y = v => (v + m.size[1] / 2) / m.size[1] * m.h * k;
  for (let j = 0; j < m.h; j++) for (let i = 0; i < m.w; i++) {
    c.fillStyle = ['#26262c', '#2f7d4f', '#d8d8dc'][m.cells[j * m.w + i]];
    c.fillRect(i * k, j * k, k, k);
  }
  c.strokeStyle = '#ffd700';
  c.lineWidth = k / 4;
  c.beginPath();
  m.trail.forEach(([a, b], i) => (i ? c.lineTo(x(a), y(b)) : c.moveTo(x(a), y(b))));
  c.stroke();
  c.fillStyle = '#fff';
  for (const [a, b] of m.stops) { c.beginPath(); c.arc(x(a), y(b), k / 3, 0, 7); c.fill(); }
  mark(c, x(m.home[0]), y(m.home[1]), k * 0.8, 'START');
  if (s.at && s.phase !== 'done') { c.fillStyle = '#4da3ff'; c.strokeStyle = '#fff'; c.lineWidth = k / 4; c.beginPath(); c.arc(x(s.at[0]), y(s.at[2]), k * 1.1, 0, 7); c.fill(); c.stroke(); }
  c.font = `700 ${1.6 * k}px sans-serif`;
  c.textAlign = 'left';
  c.lineWidth = k / 2;
  c.strokeStyle = '#15130a';
  c.strokeText('SIMULATION', k, 2.2 * k);
  c.fillStyle = '#ffd700';
  c.fillText('SIMULATION', k, 2.2 * k);
}
