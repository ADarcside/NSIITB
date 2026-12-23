/**
 * Stands in for the camera of an Android phone in tests: plays a recording through the WebXR calls that xr.js uses. The depth
 * buffer lies on its side and the photo is a texture, as on a real phone. window.fake: {folder, speed, cut, lose}.
 */
(() => {
  const cfg = window.fake, wait = ms => new Promise(r => setTimeout(r, ms));
  const inv = m => { const o = new Float32Array(16); for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) o[c * 4 + r] = m[r * 4 + c];
    for (let r = 0; r < 3; r++) o[12 + r] = -(o[r] * m[12] + o[4 + r] * m[13] + o[8 + r] * m[14]); o[15] = 1; return o; };
  class Layer { constructor(s, gl) { this.gl = gl; gl.canvas.width = 432; gl.canvas.height = 576; this.framebuffer = null; } getViewport() { return { x: 0, y: 0, width: this.gl.canvas.width, height: this.gl.canvas.height }; } }
  let now = null;
  class Binding { constructor(s, gl) { this.gl = gl; this.t = gl.createTexture(); }
    getCameraImage() { const gl = this.gl; gl.bindTexture(gl.TEXTURE_2D, this.t); gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, now.photo); gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false); return this.t; } }
  window.XRWebGLLayer = Layer; window.XRWebGLBinding = Binding;
  WebGL2RenderingContext.prototype.makeXRCompatible = async () => {};
  class Session extends EventTarget {
    constructor() { super(); this.renderState = {}; this.visibilityState = 'visible'; this.depthDataFormat = 'unsigned-short'; this.queue = []; this.live = true; this.play(); }
    updateRenderState(s) { Object.assign(this.renderState, s); }
    async requestReferenceSpace() { this.space = new EventTarget(); return this.space; }
    requestAnimationFrame(f) { this.queue.push(f); }
    async end() { if (!this.live) return; this.live = false; await wait(20); this.dispatchEvent(new Event('end')); }
    async play() {
      const lines = (await (await fetch(cfg.folder + '/poses.jsonl')).text()).trim().split('\n').map(JSON.parse).filter(l => l.t >= (cfg.from || 0)), t0 = performance.now(), first = lines[0].t;
      let photo = null;
      for (const l of lines) {
        const raw = l.depth ? new Uint16Array(await (await fetch(cfg.folder + '/' + l.depth.replace('.png', '.raw'))).arrayBuffer()) : null;
        if (l.image) photo = await createImageBitmap(await (await fetch(cfg.folder + '/' + l.image)).blob());
        while (this.live && performance.now() - t0 < (l.t - first) * 1000 / (cfg.speed || 1)) await wait(4);
        if (!this.live) return;
        if (cfg.cut && l.t >= cfg.cut) { cfg.cut = 0; this.end(); return; }
        const [fx, fy, cx, cy, w, h] = l.k, m = Float32Array.from(l.pose), lost = cfg.lose && l.t > cfg.lose[0] && l.t < cfg.lose[1];
        now = { photo };
        window.fakeNow = { t: l.t, photo: l.image || window.fakeNow?.photo };
        const p = new Float32Array(16); p[0] = 2 * fx / w; p[5] = 2 * fy / h; p[8] = 1 - 2 * cx / w; p[9] = 2 * cy / h - 1; p[10] = -1.002; p[11] = -1; p[14] = -0.1;
        const view = { transform: { matrix: m, inverse: { matrix: inv(m) } }, projectionMatrix: p, camera: { width: w, height: h } };
        const frame = { getViewerPose: () => ({ views: [view], emulatedPosition: !!lost }),
          getDepthInformation: () => {
            if (!raw) return null;
            const [, , , , dw, dh] = l.kd, side = new Uint16Array(dw * dh);     // upright (dw x dh) to a buffer on its side (dh x dw): x' = y, y' = 1 - x
            for (let r = 0; r < dh; r++) for (let c = 0; c < dw; c++) side[(dw - 1 - c) * dh + r] = raw[r * dw + c];
            return { data: side.buffer, width: dh, height: dw, rawValueToMeters: 0.001, normDepthBufferFromNormView: { matrix: new Float32Array([0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 1, 0, 1]) } };
          } };
        const q = this.queue; this.queue = [];
        for (const f of q) f(performance.now(), frame);
      }
      window.fakeDone = true;
    }
  }
  Object.defineProperty(navigator, 'xr', { value: { isSessionSupported: async () => true, requestSession: async () => (window.fakeSession = new Session()) } });
})();
