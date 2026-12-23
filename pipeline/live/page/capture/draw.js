/** Namma Space: paints the room through the camera. Green squares: captured. Orange squares: still missing. */

const VERT = `#version 300 es
layout(location = 0) in vec4 a;                       // place, and which way it faces (0 x, 1 y, 2 z; +4: seen well)
uniform mat4 view, proj; uniform float size; uniform vec2 turn; out vec2 uv; out float good, far;
void main() {
  vec2 c = vec2(gl_VertexID & 1, gl_VertexID >> 1) - 0.5;
  float f = mod(a.w, 4.0); good = step(3.5, a.w); uv = c * 2.0;
  vec3 d = f < 0.5 ? vec3(0, c.x, c.y) : f < 1.5 ? vec3(c.x, 0, c.y) : vec3(c.x, c.y, 0);
  d = vec3(turn.x * d.x - turn.y * d.z, d.y, turn.y * d.x + turn.x * d.z) * size;
  vec4 p = view * vec4(a.xyz + d, 1); far = -p.z; gl_Position = proj * p;
}`;
const FRAG = `#version 300 es
precision mediump float; in vec2 uv; in float good, far; uniform vec4 colour; uniform float stripes; out vec4 c;
void main() {
  float edge = max(abs(uv.x), abs(uv.y));
  if (stripes > 0.5) { float s = step(0.5, fract((uv.x + uv.y) * 1.5)); c = vec4(colour.rgb, 1) * colour.a * mix(0.35, 1.0, s) * step(edge, 0.94); }
  else c = vec4(mix(vec3(1), colour.rgb, good), 1) * colour.a * mix(0.45, 1.0, good) * (1.0 - smoothstep(0.7, 1.0, edge)) * (1.0 - smoothstep(4.0, 6.5, far));
}`;

export class Paint {
  constructor(gl) {
    this.gl = gl;
    const part = (type, text) => { const s = gl.createShader(type); gl.shaderSource(s, text); gl.compileShader(s); return s; };
    this.program = gl.createProgram();
    gl.attachShader(this.program, part(gl.VERTEX_SHADER, VERT));
    gl.attachShader(this.program, part(gl.FRAGMENT_SHADER, FRAG));
    gl.linkProgram(this.program);
    if (!gl.getProgramParameter(this.program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(this.program) || 'shader');
    this.at = Object.fromEntries(['view', 'proj', 'size', 'turn', 'colour', 'stripes'].map(n => [n, gl.getUniformLocation(this.program, n)]));
    this.sets = {};
  }

  /** name: 'done' or 'gaps'; places: x, y, z, kind for each square */
  set(name, places, size, yaw = 0) {
    const gl = this.gl;
    let s = this.sets[name];
    if (!s) {
      s = this.sets[name] = { vao: gl.createVertexArray(), buffer: gl.createBuffer() };
      gl.bindVertexArray(s.vao);
      gl.bindBuffer(gl.ARRAY_BUFFER, s.buffer);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 0, 0);
      gl.vertexAttribDivisor(0, 1);
    }
    gl.bindVertexArray(null);
    gl.bindBuffer(gl.ARRAY_BUFFER, s.buffer);
    gl.bufferData(gl.ARRAY_BUFFER, places, gl.DYNAMIC_DRAW);
    Object.assign(s, { n: places.length / 4, size, yaw });
  }

  clear() { for (const s of Object.values(this.sets)) s.n = 0; }

  draw(view, proj, box) {
    const gl = this.gl;
    gl.viewport(box.x, box.y, box.width, box.height);
    gl.useProgram(this.program);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.disable(gl.DEPTH_TEST);
    gl.disable(gl.CULL_FACE);
    gl.uniformMatrix4fv(this.at.view, false, view);
    gl.uniformMatrix4fv(this.at.proj, false, proj);
    for (const [name, colour, stripes] of [['done', [0.12, 0.9, 0.42, 0.42], 0], ['gaps', [1, 0.55, 0.1, 0.6], 1]]) {
      const s = this.sets[name];
      if (!s?.n) continue;
      gl.uniform1f(this.at.size, s.size);
      gl.uniform2f(this.at.turn, Math.cos(s.yaw), Math.sin(s.yaw));
      gl.uniform4fv(this.at.colour, colour);
      gl.uniform1f(this.at.stripes, stripes);
      gl.bindVertexArray(s.vao);
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, s.n);
    }
    gl.bindVertexArray(null);
    gl.disable(gl.BLEND);
  }
}
