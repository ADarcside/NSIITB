/**
 * Namma Space: camera, position and depth of an Android phone, through WebXR in Chrome (ARCore underneath).
 *
 * Facts this file relies on (WebXR Depth Sensing and Raw Camera Access, Chrome for Android):
 *   - depth: frame.getDepthInformation(view), raw numbers times rawValueToMeters = metres along the camera axis, 0 = unknown.
 *     It may be null in any frame, the buffer lies on its side, and normDepthBufferFromNormView leads from the view into it.
 *   - photo: XRWebGLBinding.getCameraImage(view.camera), a texture that lives only inside the frame callback.
 *   - both together can cost the picture on a few phones; then the session is started again without the photo.
 */

export async function supported() {
  try {
    return !!navigator.xr && (await navigator.xr.isSessionSupported('immersive-ar'));
  } catch {
    return false;
  }
}

/** Focal lengths and centre in units of the picture's width and height */
export function lens(p) {
  return [p[0] / 2, p[5] / 2, (1 - p[8]) / 2, (1 + p[9]) / 2];
}

/** Copies the camera picture into a small one of our own, because the original must not be read directly */
class Photographer {
  constructor(gl, longest) {
    this.gl = gl;
    this.longest = longest;
    const shader = (type, text) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, text);
      gl.compileShader(s);
      return s;
    };
    this.program = gl.createProgram();
    gl.attachShader(this.program, shader(gl.VERTEX_SHADER, `#version 300 es
      out vec2 uv; void main() { vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2); uv = p; gl_Position = vec4(p * 2.0 - 1.0, 0, 1); }`));
    gl.attachShader(this.program, shader(gl.FRAGMENT_SHADER, `#version 300 es
      precision mediump float; uniform sampler2D t; in vec2 uv; out vec4 c; void main() { c = vec4(texture(t, vec2(uv.x, 1.0 - uv.y)).rgb, 1); }`));
    gl.linkProgram(this.program);
    this.vao = gl.createVertexArray();
    this.target = null;
  }

  /** RGBA bytes, first row at the top */
  take(texture, w, h) {
    const gl = this.gl, s = Math.min(1, this.longest / Math.max(w, h));
    const tw = Math.round(w * s), th = Math.round(h * s);
    if (!this.target || this.target.w !== tw || this.target.h !== th) {
      const tex = gl.createTexture(), fb = gl.createFramebuffer();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, tw, th);
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
      this.target = { fb, w: tw, h: th };
    }
    const before = gl.getParameter(gl.FRAMEBUFFER_BINDING);
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.target.fb);
    gl.viewport(0, 0, tw, th);
    gl.disable(gl.BLEND);
    gl.disable(gl.DEPTH_TEST);
    gl.useProgram(this.program);
    gl.bindVertexArray(this.vao);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    const data = new Uint8Array(tw * th * 4);
    gl.readPixels(0, 0, tw, th, gl.RGBA, gl.UNSIGNED_BYTE, data);
    gl.bindFramebuffer(gl.FRAMEBUFFER, before);
    return { data, w: tw, h: th };
  }
}

/**
 * Starts the camera session. Must be called from a tap.
 * onFrame({time, pose, projection, view, tracking, lost, depth, photo}) is called for every camera picture:
 *   depth() and photo() fetch the current ones or null; call them only while handling the frame.
 */
export async function open({ canvas, overlay, onFrame, onEnd, withPhoto = true, longest = 960 }) {
  const session = await navigator.xr.requestSession('immersive-ar', {
    requiredFeatures: ['local'],
    optionalFeatures: ['local-floor', 'dom-overlay', 'depth-sensing', ...(withPhoto ? ['camera-access'] : [])],
    depthSensing: { usagePreference: ['cpu-optimized'], dataFormatPreference: ['unsigned-short', 'luminance-alpha', 'float32'] },
    domOverlay: { root: overlay },
  });
  const gl = canvas.getContext('webgl2', { xrCompatible: true, alpha: true, antialias: false });
  await gl.makeXRCompatible();
  session.updateRenderState({ baseLayer: new XRWebGLLayer(session, gl, { alpha: true, antialias: false }), depthNear: 0.05, depthFar: 60 });
  let space, floor = true;
  try {
    space = await session.requestReferenceSpace('local-floor');
  } catch {
    space = await session.requestReferenceSpace('local');
    floor = false;
  }
  const binding = withPhoto && window.XRWebGLBinding ? new XRWebGLBinding(session, gl) : null;
  const photographer = binding ? new Photographer(gl, longest) : null;
  const state = { session, gl, floor, resets: 0, lostContext: false };
  space.addEventListener?.('reset', () => { state.resets++; });
  canvas.addEventListener('webglcontextlost', () => { state.lostContext = true; session.end().catch(() => {}); }, { once: true });
  session.addEventListener('end', () => onEnd(state));

  const step = (time, frame) => {
    session.requestAnimationFrame(step);
    const seen = frame.getViewerPose(space), layer = session.renderState.baseLayer;
    gl.bindFramebuffer(gl.FRAMEBUFFER, layer.framebuffer);
    const view = seen?.views[0], box = view && layer.getViewport(view);
    onFrame({
      time, gl, box, view, space,
      hidden: session.visibilityState !== 'visible',
      tracking: !!seen && !seen.emulatedPosition,
      pose: view ? view.transform.matrix : null,
      unpose: view ? view.transform.inverse.matrix : null,
      projection: view ? view.projectionMatrix : null,
      depth: () => {
        let d = null;
        try { d = view && frame.getDepthInformation?.(view); } catch { d = null; }
        if (!d) return null;
        const float = session.depthDataFormat === 'float32';
        return { raw: d.data.slice(0), w: d.width, h: d.height, float, scale: d.rawValueToMeters, fromView: Array.from(d.normDepthBufferFromNormView.matrix) };
      },
      photo: () => {
        if (!binding || !view?.camera) return null;
        const p = photographer.take(binding.getCameraImage(view.camera), view.camera.width, view.camera.height);
        gl.bindFramebuffer(gl.FRAMEBUFFER, layer.framebuffer);
        return p;
      },
    });
  };
  session.requestAnimationFrame(step);
  return state;
}
