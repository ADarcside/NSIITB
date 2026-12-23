/**
 * Namma Space: recordings on the phone (IndexedDB). A picture is on the phone before anything else happens to it, and stays
 * there until the laptop has confirmed the whole room and the person deletes it.
 */

const done = r => new Promise((ok, no) => { r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error); });
let base = null;

export async function open() {
  if (base) return base;
  const r = indexedDB.open('namma-capture', 1);
  r.onupgradeneeded = () => {
    r.result.createObjectStore('rooms', { keyPath: 'id' });
    r.result.createObjectStore('pictures', { keyPath: ['room', 'i'] });
  };
  base = await done(r);
  navigator.storage?.persist?.();                         // ask Chrome not to clear it when space runs low
  return base;
}

export function newId() {
  const a = 'abcdefghijklmnopqrstuvwxyz234567';
  return 'cap_' + Array.from(crypto.getRandomValues(new Uint8Array(12)), v => a[v & 31]).join('');
}

const store = async (name, mode = 'readonly') => (await open()).transaction(name, mode).objectStore(name);

export const saveRoom = async room => done((await store('rooms', 'readwrite')).put(room));
export const rooms = async () => (await done((await store('rooms')).getAll())).sort((a, b) => b.started - a.started);
export const savePicture = async (room, line, jpg, png) => done((await store('pictures', 'readwrite')).put({ room, i: line.i, line, jpg, png }));
export const picture = async (room, i) => done((await store('pictures')).get([room, i]));
export const numbers = async room => (await done((await store('pictures')).getAllKeys(IDBKeyRange.bound([room, 0], [room, Infinity])))).map(k => k[1]);

export async function remove(room) {
  await done((await store('pictures', 'readwrite')).delete(IDBKeyRange.bound([room, 0], [room, Infinity])));
  await done((await store('rooms', 'readwrite')).delete(room));
}

/** Everything of a room as one .zip, laid out like the capture folder on the laptop. Nothing is compressed again. */
export async function asFile(room, crc32) {
  const text = new TextEncoder(), parts = [], list = [];
  let at = 0;
  const add = async (name, blob) => {
    const body = new Uint8Array(await blob.arrayBuffer()), crc = crc32(body), n = text.encode(name);
    const head = new DataView(new ArrayBuffer(30));
    head.setUint32(0, 0x04034b50, true); head.setUint16(4, 20, true); head.setUint16(6, 0x800, true);
    head.setUint32(14, crc, true); head.setUint32(18, body.length, true); head.setUint32(22, body.length, true); head.setUint16(26, n.length, true);
    parts.push(head.buffer, n, blob);
    list.push({ n, crc, size: body.length, at });
    at += 30 + n.length + body.length;
  };
  const lines = [], ids = await numbers(room.id);
  for (const i of ids) {
    const p = await picture(room.id, i), name = String(i).padStart(6, '0'), line = { ...p.line, image: null, depth: null };
    if (p.jpg) await add(line.image = `frames/${name}.jpg`, p.jpg);
    if (p.png) await add(line.depth = `depth/${name}.png`, p.png);
    lines.push(JSON.stringify(line));
  }
  await add('poses.jsonl', new Blob([lines.join('\n') + '\n']));
  await add('marks.json', new Blob([JSON.stringify(room.marks || [])]));
  await add('session.json', new Blob([JSON.stringify({ schema_version: 1, capture_id: room.id, option: 'phone', name: room.name, size_m: room.size || null,
    started_at: new Date(room.started).toISOString(), device: navigator.userAgent.slice(0, 120), joins: room.joins || {}, done: true })]));
  const start = at;
  for (const e of list) {
    const h = new DataView(new ArrayBuffer(46));
    h.setUint32(0, 0x02014b50, true); h.setUint16(4, 20, true); h.setUint16(6, 20, true); h.setUint16(8, 0x800, true);
    h.setUint32(16, e.crc, true); h.setUint32(20, e.size, true); h.setUint32(24, e.size, true); h.setUint16(28, e.n.length, true); h.setUint32(42, e.at, true);
    parts.push(h.buffer, e.n);
    at += 46 + e.n.length;
  }
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true); end.setUint16(8, list.length, true); end.setUint16(10, list.length, true);
  end.setUint32(12, at - start, true); end.setUint32(16, start, true);
  parts.push(end.buffer);
  return new Blob(parts, { type: 'application/zip' });
}
