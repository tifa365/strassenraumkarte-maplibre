// Variant C: QGIS paint effects as MapLibre custom layers on stock MapLibre (no library patch).
//
// A custom layer cannot read another style layer's output, so each effect carries its own copy of
// the geometry: it reads the decoded features of a vector source through the public
// map.querySourceFeatures(), triangulates them (earcut), and in render() draws the silhouette offset
// into an offscreen target shared by all effect layers, blurs it with a two-pass Gaussian, restores
// MapLibre's framebuffer and composites the result (Multiply for shadows). Effects are listed in the style's metadata
// "strassenraumkarte:custom-effects" and inserted before/after their anchor layer.
import earcut from './vendor/earcut.js';

const EFFECTS_KEY = 'strassenraumkarte:custom-effects';

const QUAD_VS = `#version 300 es
in vec2 a_pos; out vec2 v_uv;
void main() { v_uv = a_pos; gl_Position = vec4(a_pos * 2.0 - 1.0, 0.0, 1.0); }`;
const MASK_VS = `#version 300 es
uniform mat4 u_matrix; uniform vec2 u_offset;
in vec2 a_pos;
void main() { gl_Position = u_matrix * vec4(a_pos + u_offset, 0.0, 1.0); }`;
const MASK_FS = `#version 300 es
precision highp float; out vec4 color;
void main() { color = vec4(1.0); }`;
const BLUR_FS = `#version 300 es
precision highp float;
uniform sampler2D u_image; uniform vec2 u_direction; uniform float u_sigma;
in vec2 v_uv; out vec4 color;
void main() {
  int radius = int(ceil(u_sigma * 3.0)); float total = 0.0; float sum = 0.0;
  for (int i = -48; i <= 48; i++) {
    if (abs(i) > radius) continue;
    float w = exp(-0.5 * float(i * i) / max(u_sigma * u_sigma, 1e-4));
    sum += w * texture(u_image, v_uv + u_direction * float(i)).r; total += w;
  }
  float a = sum / total; color = vec4(a);
}`;
const COMPOSITE_FS = `#version 300 es
precision highp float;
uniform sampler2D u_blurred; uniform sampler2D u_mask; uniform vec3 u_color; uniform float u_opacity;
uniform float u_gain; uniform int u_inner;
in vec2 v_uv; out vec4 color;
void main() {
  float b = texture(u_blurred, v_uv).r;
  float a = u_inner == 1 ? clamp((1.0 - b) * u_gain, 0.0, 1.0) * texture(u_mask, v_uv).r : clamp(b * u_gain, 0.0, 1.0);
  a *= u_opacity;
  color = vec4(u_color * a, a);
}`;

function compile(gl, vs, fs) {
  const program = gl.createProgram();
  for (const [type, source] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
    gl.attachShader(program, shader);
  }
  gl.bindAttribLocation(program, 0, 'a_pos');
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
  const uniforms = {};
  for (let i = 0; i < gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS); i++) {
    const name = gl.getActiveUniform(program, i).name;
    uniforms[name] = gl.getUniformLocation(program, name);
  }
  return {program, uniforms};
}

function target(gl, width, height, old) {
  if (old && old.width === width && old.height === height) return old;
  if (old) { gl.deleteTexture(old.texture); gl.deleteFramebuffer(old.fbo); }
  const texture = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
  for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
    [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
  const fbo = gl.createFramebuffer();
  gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
  return {fbo, texture, width, height};
}

// 4x4 column-major multiply in float64 (the vertex buffer is relative to an origin; fold it in here)
function multiply(a, b) {
  const out = new Float64Array(16);
  for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) {
    let s = 0;
    for (let k = 0; k < 4; k++) s += a[k * 4 + r] * b[c * 4 + k];
    out[c * 4 + r] = s;
  }
  return out;
}

const EARTH = 40075016.686;
const toMercator = ([lng, lat]) => [(lng + 180) / 360,
  (180 - (180 / Math.PI) * Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360))) / 360];

// One set of offscreen targets per GL context, shared by all effect layers: each layer draws, blurs
// and composites inside its own render() call, so nothing has to survive until a later layer.
const shared = new WeakMap();
function targets(gl, w, h) {
  const t = shared.get(gl) || {};
  t.a = target(gl, w, h, t.a);
  t.b = target(gl, w, h, t.b);
  t.m = target(gl, w, h, t.m);
  shared.set(gl, t);
  return t;
}

class EffectLayer {
  constructor(spec, maplibregl) {
    this.id = spec.id;
    this.type = 'custom';
    this.renderingMode = '2d';
    this.spec = spec;
    this.maplibregl = maplibregl;
    this.dirty = true;
  }

  onAdd(map, gl) {
    this.map = map;
    this.gl = gl;
    this.mask = compile(gl, MASK_VS, MASK_FS);
    this.blur = compile(gl, QUAD_VS, BLUR_FS);
    this.composite = compile(gl, QUAD_VS, COMPOSITE_FS);
    this.quad = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 1, 0, 0, 1, 1, 1]), gl.STATIC_DRAW);
    this.vertices = gl.createBuffer();
    this.indices = gl.createBuffer();
    this.count = 0;
    const invalidate = () => { this.dirty = true; };
    map.on('sourcedata', e => { if (e.sourceId === this.spec.source) invalidate(); });
    map.on('moveend', invalidate);
  }

  // Triangulate the source's decoded features around an origin (float32-safe relative coordinates).
  rebuild() {
    const {gl, spec} = this;
    const features = this.map.querySourceFeatures(spec.source, {sourceLayer: spec.sourceLayer, filter: spec.filter});
    const center = toMercator(this.map.getCenter().toArray());
    this.origin = center;
    const vertices = [];
    const indices = [];
    for (const feature of features) {
      const g = feature.geometry;
      const polygons = g.type === 'Polygon' ? [g.coordinates] : g.type === 'MultiPolygon' ? g.coordinates : [];
      for (const rings of polygons) {
        const flat = [];
        const holes = [];
        for (const ring of rings) {
          if (flat.length) holes.push(flat.length / 2);
          for (const p of ring) { const m = toMercator(p); flat.push(m[0] - center[0], m[1] - center[1]); }
        }
        const base = vertices.length / 2;
        for (const t of earcut(flat, holes)) indices.push(base + t);
        vertices.push(...flat);
      }
    }
    gl.bindBuffer(gl.ARRAY_BUFFER, this.vertices);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(vertices), gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, this.indices);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array(indices), gl.DYNAMIC_DRAW);
    this.count = indices.length;
    this.dirty = false;
  }

  drawQuad(gl) {
    gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  drawMask(gl, matrix, offset) {
    gl.useProgram(this.mask.program);
    gl.uniformMatrix4fv(this.mask.uniforms.u_matrix, false, new Float32Array(matrix));
    gl.uniform2f(this.mask.uniforms.u_offset, offset[0], offset[1]);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.vertices);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, this.indices);
    gl.drawElements(gl.TRIANGLES, this.count, gl.UNSIGNED_INT, 0);
  }

  render(gl, options) {
    const spec = this.spec;
    const zoom = this.map.getZoom();
    if ((spec.minzoom !== undefined && zoom < spec.minzoom) || (spec.maxzoom !== undefined && zoom >= spec.maxzoom)) return;
    if (this.dirty) this.rebuild();
    if (!this.count) return;
    // MapLibre's target (the canvas, or a terrain texture), viewport and depth state, restored before
    // compositing: the composite keeps MapLibre's depth test so that opaque layers above this one
    // (the building fill over its own shadow) still cover it, as they were drawn in the opaque pass.
    const mapFbo = gl.getParameter(gl.FRAMEBUFFER_BINDING);
    const mapViewport = gl.getParameter(gl.VIEWPORT);
    const depth = {enabled: gl.isEnabled(gl.DEPTH_TEST), func: gl.getParameter(gl.DEPTH_FUNC),
      range: gl.getParameter(gl.DEPTH_RANGE), mask: gl.getParameter(gl.DEPTH_WRITEMASK)};
    const {width, height} = gl.canvas;
    const ratio = width / this.map.getCanvas().clientWidth;
    // ground metres -> px at this zoom and latitude (512 px tiles)
    const lat = this.map.getCenter().lat;
    const pxPerMetre = 512 * 2 ** zoom / (EARTH * Math.cos(lat * Math.PI / 180)) * ratio;
    // blur: ground metres (QGIS map units), constant px (QGIS mm), or px stepping with the zoom
    let blurPx = (spec.blur_m || 0) * pxPerMetre + (spec.blur_px || 0) * ratio;
    if (spec.blur_px_steps) {
      blurPx = spec.blur_px_steps[0][1];
      for (const [z, v] of spec.blur_px_steps) if (zoom >= z) blurPx = v;
      blurPx *= ratio;
    }
    const sigma = Math.max(0, blurPx / 2);
    const scale = sigma > 12 ? 0.25 : sigma > 4 ? 0.5 : 1;
    const w = Math.max(1, Math.ceil(width * scale)), h = Math.max(1, Math.ceil(height * scale));
    const t = targets(gl, w, h);
    // origin folded into the float64 matrix: vertices stay small. mainMatrix maps mercator [0, 1]
    // coordinates; modelViewProjectionMatrix maps world pixels in MapLibre >= 5 and draws nothing here.
    const translate = new Float64Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, this.origin[0], this.origin[1], 0, 1]);
    const matrix = multiply(options.defaultProjectionData?.mainMatrix || options.modelViewProjectionMatrix, translate);
    // offset: compass bearing (clockwise from north) in ground metres -> mercator units
    const metre = 1 / (EARTH * Math.cos(lat * Math.PI / 180));
    const angle = (spec.angle || 0) * Math.PI / 180;
    // mercator y points south: a bearing's north component is negative y
    const offset = [Math.sin(angle) * (spec.distance_m || 0) * metre, -Math.cos(angle) * (spec.distance_m || 0) * metre];
    gl.disable(gl.DEPTH_TEST); gl.disable(gl.STENCIL_TEST); gl.disable(gl.BLEND); gl.disable(gl.CULL_FACE);
    gl.colorMask(true, true, true, true);
    for (const [fbo, off] of [[t.a, offset], [t.m, [0, 0]]]) {
      gl.bindFramebuffer(gl.FRAMEBUFFER, fbo.fbo);
      gl.viewport(0, 0, w, h);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      if (this.count) this.drawMask(gl, matrix, off);
    }
    if (sigma * scale > 0.3) {
      gl.useProgram(this.blur.program);
      gl.uniform1i(this.blur.uniforms.u_image, 0);
      gl.uniform1f(this.blur.uniforms.u_sigma, Math.min(sigma * scale, 16));
      gl.activeTexture(gl.TEXTURE0);
      for (const [from, to, dir] of [[t.a, t.b, [1 / w, 0]], [t.b, t.a, [0, 1 / h]]]) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, to.fbo);
        gl.bindTexture(gl.TEXTURE_2D, from.texture);
        gl.uniform2f(this.blur.uniforms.u_direction, dir[0], dir[1]);
        this.drawQuad(gl);
      }
    }
    const spreadPx = (spec.spread_m || 0) * pxPerMetre;
    this.gain = spreadPx ? 1 + 2 * spreadPx / Math.max(sigma, 0.5) : 1;

    gl.bindFramebuffer(gl.FRAMEBUFFER, mapFbo);
    gl.viewport(mapViewport[0], mapViewport[1], mapViewport[2], mapViewport[3]);
    gl.useProgram(this.composite.program);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, t.a.texture);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, t.m.texture);
    gl.uniform1i(this.composite.uniforms.u_blurred, 0);
    gl.uniform1i(this.composite.uniforms.u_mask, 1);
    const c = spec.color;
    gl.uniform3f(this.composite.uniforms.u_color, c[0], c[1], c[2]);
    // opacity: constant, or interpolated by zoom (calibrated effects fade as QGIS's do when zooming out)
    let opacity = spec.opacity;
    if (spec.opacity_zoom) {
      const stops = spec.opacity_zoom;
      opacity = stops[0][1];
      for (let i = 0; i < stops.length; i++) {
        if (zoom >= stops[i][0]) opacity = stops[i][1];
        if (i + 1 < stops.length && zoom >= stops[i][0] && zoom < stops[i + 1][0]) {
          const t = (zoom - stops[i][0]) / (stops[i + 1][0] - stops[i][0]);
          opacity = stops[i][1] + t * (stops[i + 1][1] - stops[i][1]);
        }
      }
    }
    gl.uniform1f(this.composite.uniforms.u_opacity, opacity);
    gl.uniform1f(this.composite.uniforms.u_gain, this.gain);
    gl.uniform1i(this.composite.uniforms.u_inner, spec.inner ? 1 : 0);
    gl.enable(gl.BLEND);
    // premultiplied output: Multiply = dst * src + dst * (1 - srcA); normal = src + dst * (1 - srcA)
    if (spec.blend === 'multiply') gl.blendFunc(gl.DST_COLOR, gl.ONE_MINUS_SRC_ALPHA);
    else gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    if (depth.enabled) gl.enable(gl.DEPTH_TEST); else gl.disable(gl.DEPTH_TEST);
    gl.depthFunc(depth.func); gl.depthRange(depth.range[0], depth.range[1]); gl.depthMask(depth.mask);
    gl.disable(gl.STENCIL_TEST);
    gl.activeTexture(gl.TEXTURE0);
    this.drawQuad(gl);
  }
}

export function install(maps, maplibregl, style) {
  const specs = style.metadata?.[EFFECTS_KEY] || [];
  const add = () => {
    window.__customEffects = {specs: specs.length, added: 0, errors: []};
    for (const spec of specs) {
      // Effects of layers in another canvas (opacity groups) are skipped: their anchor is not in this map.
      const target = maps.find(m => m.getLayer(spec.anchor));
      if (!target) continue;
      const layers = target.getStyle().layers.map(l => l.id);
      const before = spec.where === 'before' ? spec.anchor : layers[layers.indexOf(spec.anchor) + 1];
      try {
        target.addLayer(new EffectLayer(spec, maplibregl), before);
        window.__customEffects.added++;
      } catch (error) {
        window.__customEffects.errors.push(`${spec.id}: ${error.message}`);
        console.error('custom effect', spec.id, error);
      }
    }
  };
  // index.html may split the style over several canvases; the anchors can be in any of them
  let pending = maps.length;
  for (const m of maps) {
    if (m.loaded()) pending--;
    else m.once('load', () => { if (--pending === 0) add(); });
  }
  if (pending === 0) add();
}
