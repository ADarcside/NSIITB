/** Opens the phone page without a browser and prints what its first screen says. Arguments: folder of the page, 1 if the phone can measure. */
import { pathToFileURL } from 'node:url';
import { join } from 'node:path';

class Part {
  constructor(tag) { Object.assign(this, { tag, inside: [], style: {}, textContent: '' }); }
  append(...p) { this.inside.push(...p); }
  replaceChildren(...p) { this.inside = p; }
  addEventListener() {}
  say() { return [this.textContent, ...this.inside.map(p => (p instanceof Part ? p.say() : p))].filter(Boolean).join(' | '); }
}
const parts = {}, put = (name, value) => Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
put('document', { getElementById: id => (parts[id] ||= new Part(id)), createElement: tag => new Part(tag), addEventListener() {} });
put('navigator', process.argv[3] === '1' ? { xr: { isSessionSupported: async () => true } } : { userAgent: 'iPhone' });
put('location', { hash: '', host: 'phone', pathname: '/', protocol: 'https:' });
put('history', { replaceState() {} });
put('localStorage', { getItem: k => (k === 'namma-checked' ? '1' : null), setItem() {} });
put('scrollTo', () => {});
put('isSecureContext', false);
await import(pathToFileURL(join(process.argv[2], 'capture', 'app.js')).href);
await new Promise(r => setTimeout(r, 200));
console.log(parts.page.say());
