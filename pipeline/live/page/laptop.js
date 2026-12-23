/** Namma Space: shared by the pages on the laptop. */

export const el = (tag, set = {}, ...inside) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(set)) if (k in e && k !== 'list') e[k] = v; else e.setAttribute(k, v);
  if (set.style) e.setAttribute('style', set.style);
  e.append(...inside.filter(v => v !== null && v !== undefined && v !== ''));
  return e;
};

const read = async r => {
  const v = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(v.error || `The program answered ${r.status}`);
  return v;
};
export const get = async path => read(await fetch(path, { cache: 'no-store' }));
export const post = async (path, body = {}) => read(await fetch(path, { method: 'POST', headers: { 'X-Namma': '1', 'Content-Type': 'application/json' }, body: JSON.stringify(body) }));

export const upload = (file, onProgress) => new Promise((ok, no) => {
  const x = new XMLHttpRequest();
  x.open('POST', `/api/upload?name=${encodeURIComponent(file.name)}`);
  x.setRequestHeader('X-Namma', '1');
  x.upload.onprogress = e => onProgress(100 * e.loaded / e.total);
  x.onload = () => { const v = JSON.parse(x.responseText || '{}'); if (x.status === 200) ok(v); else no(new Error(v.error || 'The file could not be read')); };
  x.onerror = () => no(new Error('The file could not be read'));
  x.send(file);
});

export function sizeFields(values = null) {
  const inputs = ['Length', 'Width', 'Height'].map((t, i) => el('input', { type: 'number', step: '0.01', min: '1', max: '200', placeholder: 'm', value: values ? values[i] : '' }));
  return { parts: inputs.map((e, i) => el('label', {}, `${['Length', 'Width', 'Height'][i]} (m)`, e)),
    value: () => { const v = inputs.map(e => parseFloat(e.value)); return v.every(x => x >= 1 && x <= 200) ? v : null; } };
}
