/**
 * Namma Space: from the phone to the laptop over the local network. Works in the background, as long as it takes, and starts
 * again where it stopped. The laptop's address and key come from the QR code (after the # of the link, so they are never sent
 * to the web site).
 */

import * as store from './store.js';

export const laptop = { address: '', key: '', name: '', near: false, blocked: false };

export function readLink() {
  const q = new URLSearchParams(location.hash.slice(1));
  if (q.get('key')) {
    laptop.address = q.get('laptop') || location.host;
    laptop.key = q.get('key');
    try { localStorage.setItem('namma-laptop', JSON.stringify([laptop.address, laptop.key])); } catch { /* private mode */ }
    history.replaceState(null, '', location.pathname);
  } else {
    try { [laptop.address, laptop.key] = JSON.parse(localStorage.getItem('namma-laptop')) || ['', '']; } catch { /* nothing stored */ }
  }
  return !!laptop.key;
}

export async function ask(path, { method = 'GET', body, type, wait = 8000 } = {}) {
  const same = location.host === laptop.address, headers = { 'x-key': laptop.key };
  if (type) headers['content-type'] = type;
  const r = await fetch(`http://${laptop.address}${path}`, {
    method, body, headers, cache: 'no-store', signal: AbortSignal.timeout(wait),
    ...(same || laptop.address.startsWith('localhost') ? {} : { targetAddressSpace: 'local' }),
  });
  if (!r.ok) throw Object.assign(new Error((await r.json().catch(() => ({}))).error || `laptop said ${r.status}`), { code: r.status });
  return r.json();
}

/** The first call has to come from a tap: Chrome then asks once whether this page may talk to devices on the local network */
export async function hello() {
  if (!laptop.key) return false;
  try {
    const r = await ask('/hello', { wait: 20000 });
    laptop.name = r.laptop;
    laptop.near = !!r.namma;
    laptop.blocked = false;
  } catch (e) {
    laptop.near = false;
    laptop.blocked = e.code === 403;
  }
  return laptop.near;
}

function pack(room, p) {
  const text = new TextEncoder().encode(JSON.stringify({ capture: room.id, name: room.name, size: room.size || null, ...p.line, jpg: p.jpg?.size || 0, png: p.png?.size || 0 }));
  const head = new Uint8Array(8);
  head.set([78, 83, 80, 49]);
  new DataView(head.buffer).setUint32(4, text.length, true);
  return new Blob([head, text, ...(p.jpg ? [p.jpg] : []), ...(p.png ? [p.png] : [])]);
}

/** Sends the pictures of a room, a few at a time. onProgress(sent, all) */
export class Sender {
  constructor(room, onProgress = () => {}) {
    Object.assign(this, { room, onProgress, queue: [], sent: new Set(room.sent || []), running: 0, stopped: false, tries: 0 });
  }

  add(i) {
    if (!this.sent.has(i)) this.queue.push(i);
    this.pump();
  }

  async all() {
    for (const i of await store.numbers(this.room.id)) if (!this.sent.has(i) && !this.queue.includes(i)) this.queue.push(i);
    this.pump();
  }

  pump() {
    while (!this.stopped && laptop.near && this.running < 3 && this.queue.length) this.one(this.queue.shift());
  }

  async one(i) {
    this.running++;
    try {
      const p = await store.picture(this.room.id, i);
      if (p) await ask('/picture', { method: 'POST', body: pack(this.room, p), type: 'application/octet-stream', wait: 20000 });
      this.sent.add(i);
      this.tries = 0;
      this.onProgress(this.sent.size, this.sent.size + this.queue.length + this.running - 1);
    } catch (e) {
      this.queue.unshift(i);
      if (e.code === 400) this.queue.shift();               // the laptop cannot use this one; do not send it for ever
      this.tries++;
      laptop.near = false;
      setTimeout(async () => { if (!this.stopped && (await hello())) this.pump(); }, Math.min(15000, 1500 * this.tries));
    } finally {
      this.running--;
    }
    this.pump();
  }

  get left() { return this.queue.length + this.running; }

  /** Tells the laptop to build the room. Returns the job, or null if some pictures had to be sent again */
  async finish() {
    const pictures = await store.numbers(this.room.id);
    const r = await ask('/done', { method: 'POST', type: 'application/json', wait: 30000, body: JSON.stringify({
      capture: this.room.id, name: this.room.name, size: this.room.size || null, seconds: this.room.seconds, marks: this.room.marks || [], joins: this.room.joins || {}, pictures }) });
    if (r.missing) {
      for (const i of r.missing) { this.sent.delete(i); this.add(i); }
      return null;
    }
    this.room.job = r.job;
    this.room.sent = pictures;
    await store.saveRoom(this.room);
    return r.job;
  }
}
