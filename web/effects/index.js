// Variant C: QGIS paint effects as MapLibre custom layers on stock MapLibre (no library patch).
//
// A custom layer cannot read another style layer's output, so each effect carries its own copy of
// the geometry: it reads the decoded features of a vector source through the public
// map.querySourceFeatures(), triangulates them (earcut), and in render() draws the silhouette into
// an offscreen target shared by all effect layers, blurs it with a two-pass Gaussian at a resolution
// that fits the blur, restores MapLibre's framebuffer and composites the result at the shadow's
// offset (Multiply for shadows). Every pass is scissored to the effect's screen rectangle, so small
// features cost little. Effects are listed in the style's metadata "strassenraumkarte:custom-effects"
// and inserted before/after their anchor layer.
//
// Assumes MapLibre draws to the canvas (no terrain: with terrain, layers render into tile textures).
import earcut from './vendor/earcut.js';

const EFFECTS_KEY = 'strassenraumkarte:custom-effects';

const QUAD_VS = `#version 300 es
in vec2 a_pos; out vec2 v_uv;
void main() { v_uv = a_pos; gl_Position = vec4(a_pos * 2.0 - 1.0, 0.0, 1.0); }`;
const MASK_VS = `#version 300 es
uniform mat4 u_matrix;
in vec2 a_pos;
void main() { gl_Position = u_matrix * vec4(a_pos, 0.0, 1.0); }`;
const MASK_FS = `#version 300 es
precision highp float; out vec4 color;
void main() { color = vec4(1.0); }`;
// one pass of a separable Gaussian; the loop bound is a uniform (GLSL ES 3.00), so a small blur
// costs a small loop, and sigma is at most 3 texels of the target (the target is scaled down for larger blurs)
const BLUR_FS = `#version 300 es
precision highp float;
uniform sampler2D u_image; uniform vec2 u_direction; uniform float u_sigma; uniform int u_radius;
in vec2 v_uv; out vec4 color;
void main() {
  float total = 0.0; float sum = 0.0;
  for (int i = -u_radius; i <= u_radius; i++) {
    float w = exp(-0.5 * float(i * i) / (u_sigma * u_sigma));
    sum += w * texture(u_image, v_uv + u_direction * float(i)).r; total += w;
  }
  color = vec4(sum / total);
}`;
// drop shadow / outer glow: the blurred silhouette at the offset; inner shadow / inner glow: the
// blurred inverse silhouette at the offset, masked by the silhouette itself
const COMPOSITE_FS = `#version 300 es
precision highp float;
uniform sampler2D u_blurred; uniform sampler2D u_mask; uniform vec2 u_offset; uniform vec3 u_color; uniform float u_opacity;
uniform float u_gain; uniform int u_inner;
in vec2 v_uv; out vec4 color;
void main() {
  float b = texture(u_blurred, v_uv - u_offset).r;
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

// a point through a column-major 4x4, to window pixels (origin bottom-left, as gl.scissor counts)
function project(matrix, x, y, width, height) {
  const w = matrix[3] * x + matrix[7] * y + matrix[15];
  return [((matrix[0] * x + matrix[4] * y + matrix[12]) / w + 1) / 2 * width,
    ((matrix[1] * x + matrix[5] * y + matrix[13]) / w + 1) / 2 * height];
}

// The subset of the style expression language the catalogue's filters use, evaluated on a
// feature's properties: querySourceFeatures() with a filter decodes the whole source layer once
// per effect, so the effects share one unfiltered query per source layer and filter here.
function compileFilter(filter) {
  if (filter === null || filter === undefined) return () => true;
  const f = expression(filter);
  return properties => !!f(properties);
}
function expression(e) {
  if (!Array.isArray(e)) return () => e;
  const [op, ...args] = e;
  const compare = {'==': (a, b) => a === b, '!=': (a, b) => a !== b, '<': (a, b) => a < b, '<=': (a, b) => a <= b, '>': (a, b) => a > b, '>=': (a, b) => a >= b};
  if (op in compare) {
    const [a, b] = args.map(expression);
    return p => compare[op](a(p), b(p));
  }
  switch (op) {
    case 'all': { const fs = args.map(expression); return p => fs.every(f => f(p)); }
    case 'any': { const fs = args.map(expression); return p => fs.some(f => f(p)); }
    case '!': { const f = expression(args[0]); return p => !f(p); }
    case 'get': return p => p[args[0]];
    case 'has': return p => args[0] in p;
    case 'literal': return () => args[0];
    case 'coalesce': {
      const fs = args.map(expression);
      return p => { for (const f of fs) { const v = f(p); if (v !== null && v !== undefined) return v; } return null; };
    }
    case 'match': {
      const input = expression(args[0]);
      const cases = [];
      for (let i = 1; i + 1 < args.length; i += 2) cases.push([new Set(Array.isArray(args[i]) ? args[i] : [args[i]]), expression(args[i + 1])]);
      const fallback = expression(args[args.length - 1]);
      return p => { const v = input(p); for (const [labels, out] of cases) if (labels.has(v)) return out(p); return fallback(p); };
    }
    default: throw new Error(`custom effect filter: unsupported operator ${op}`);
  }
}

// Decoded features per source layer, shared by the effects rebuilding in the same frame
// (install() clears it after every frame).
const queries = new Map();
function sourceFeatures(map, source, sourceLayer) {
  const key = `${source}/${sourceLayer}`;
  let features = queries.get(key);
  if (!features) queries.set(key, features = map.querySourceFeatures(source, {sourceLayer}));
  return features;
}

const EARTH = 40075016.686;
const toMercator = ([lng, lat]) => [(lng + 180) / 360,
  (180 - (180 / Math.PI) * Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360))) / 360];

// Offscreen targets per GL context, shared by all effect layers (each layer draws, blurs and
// composites inside its own render() call): per scale level a mask and a blur pair, kept
// allocated so that effects with different blur levels do not reallocate textures every frame.
const shared = new WeakMap();
function level(gl, scale, width, height) {
  const levels = shared.get(gl) || shared.set(gl, {}).get(gl);
  const w = Math.max(1, Math.ceil(width * scale)), h = Math.max(1, Math.ceil(height * scale));
  const t = levels[scale] || (levels[scale] = {});
  t.m = target(gl, w, h, t.m);
  t.a = target(gl, w, h, t.a);
  t.b = target(gl, w, h, t.b);
  t.w = w; t.h = h; t.scale = scale;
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
    this.filter = compileFilter(spec.filter);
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
    // Rebuilding all effects costs tens of ms, so it happens only when the features in view can
    // have changed: a tile of the source arrived, the tile zoom changed (tiles hold other features
    // per zoom), or the view left the tiles the last build read. querySourceFeatures() reads the
    // whole of every tile covering the viewport, so a build covers those tiles' full extent.
    map.on('sourcedata', e => { if (e.sourceId === this.spec.source && e.tile) this.dirty = true; });
    map.on('moveend', () => {
      if (this.dirty || !this.built) return;
      const c = this.coverage();
      const b = this.built;
      if (c.zoom !== b.zoom || c.x0 < b.x0 || c.x1 > b.x1 || c.y0 < b.y0 || c.y1 > b.y1) this.dirty = true;
    });
  }

  // the viewport in mercator units and the zoom of the source's tiles (the view may be overzoomed)
  coverage() {
    const bounds = this.map.getBounds();
    const source = this.map.getSource(this.spec.source);
    const zoom = Math.min(Math.floor(this.map.getZoom()), source?.maxzoom ?? 24);
    const nw = toMercator([bounds.getWest(), bounds.getNorth()]), se = toMercator([bounds.getEast(), bounds.getSouth()]);
    return {zoom, x0: nw[0], y0: nw[1], x1: se[0], y1: se[1]};
  }

  // Triangulate the source's decoded features around an origin (float32-safe relative coordinates).
  rebuild() {
    const {gl, spec} = this;
    const t0 = performance.now();
    const features = sourceFeatures(this.map, spec.source, spec.sourceLayer).filter(f => this.filter(f.properties));
    const t1 = performance.now();
    // what this build covers: the viewport's tiles, snapped outwards to the tile grid
    const c = this.coverage();
    const n = 2 ** c.zoom;
    this.built = {zoom: c.zoom, x0: Math.floor(c.x0 * n) / n, y0: Math.floor(c.y0 * n) / n, x1: Math.ceil(c.x1 * n) / n, y1: Math.ceil(c.y1 * n) / n};
    const center = toMercator(this.map.getCenter().toArray());
    this.origin = center;
    const vertices = [];
    const indices = [];
    const bbox = [Infinity, Infinity, -Infinity, -Infinity];
    for (const feature of features) {
      const g = feature.geometry;
      const polygons = g.type === 'Polygon' ? [g.coordinates] : g.type === 'MultiPolygon' ? g.coordinates : [];
      for (const rings of polygons) {
        const flat = [];
        const holes = [];
        for (const ring of rings) {
          if (flat.length) holes.push(flat.length / 2);
          for (const p of ring) {
            const m = toMercator(p);
            const x = m[0] - center[0], y = m[1] - center[1];
            flat.push(x, y);
            if (x < bbox[0]) bbox[0] = x; if (y < bbox[1]) bbox[1] = y;
            if (x > bbox[2]) bbox[2] = x; if (y > bbox[3]) bbox[3] = y;
          }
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
    this.bbox = bbox;
    this.dirty = false;
    const stats = window.__customEffects;
    if (stats) { stats.rebuilds++; stats.queryMs += t1 - t0; stats.triangulateMs += performance.now() - t1; stats.features += features.length; }
  }

  drawQuad(gl) {
    gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  // the silhouette into a target, cleared and drawn inside a scissor rectangle of that target
  drawMask(gl, t, rect, matrix) {
    gl.bindFramebuffer(gl.FRAMEBUFFER, t.m.fbo);
    gl.viewport(0, 0, t.w, t.h);
    gl.scissor(rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.useProgram(this.mask.program);
    gl.uniformMatrix4fv(this.mask.uniforms.u_matrix, false, new Float32Array(matrix));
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
    // while tiles are still arriving, every arrival would rebuild all effects: wait for the last
    if (this.dirty && (!this.built || this.map.areTilesLoaded())) this.rebuild();
    if (!this.count) return;
    const width = gl.drawingBufferWidth, height = gl.drawingBufferHeight;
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
    // origin folded into the float64 matrix: vertices stay small. mainMatrix maps mercator [0, 1]
    // coordinates; modelViewProjectionMatrix maps world pixels in MapLibre >= 5 and draws nothing here.
    const translate = new Float64Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, this.origin[0], this.origin[1], 0, 1]);
    const matrix = multiply(options.defaultProjectionData?.mainMatrix || options.modelViewProjectionMatrix, translate);
    // offset: compass bearing (clockwise from north) in ground metres -> mercator units -> window px
    const metre = 1 / (EARTH * Math.cos(lat * Math.PI / 180));
    const angle = (spec.angle || 0) * Math.PI / 180;
    // mercator y points south: a bearing's north component is negative y
    const offsetM = [Math.sin(angle) * (spec.distance_m || 0) * metre, -Math.cos(angle) * (spec.distance_m || 0) * metre];
    const p0 = project(matrix, 0, 0, width, height), p1 = project(matrix, offsetM[0], offsetM[1], width, height);
    const offsetPx = [p1[0] - p0[0], p1[1] - p0[1]];
    const reach = Math.hypot(offsetPx[0], offsetPx[1]);
    // the effect's screen rectangle: the geometry's bounding box, the offset and the blur's reach;
    // the mask must be clean further out, as far as the two blur passes read (3 sigma each)
    const corners = [[this.bbox[0], this.bbox[1]], [this.bbox[2], this.bbox[1]], [this.bbox[0], this.bbox[3]], [this.bbox[2], this.bbox[3]]]
      .map(([x, y]) => project(matrix, x, y, width, height));
    const box = [Math.min(...corners.map(c => c[0])), Math.min(...corners.map(c => c[1])), Math.max(...corners.map(c => c[0])), Math.max(...corners.map(c => c[1]))];
    const rect = (margin, scale) => {
      const r = [Math.floor((box[0] - margin) * scale), Math.floor((box[1] - margin) * scale), Math.ceil((box[2] + margin) * scale), Math.ceil((box[3] + margin) * scale)];
      return [Math.max(0, r[0]), Math.max(0, r[1]), Math.min(Math.ceil(width * scale), r[2]), Math.min(Math.ceil(height * scale), r[3])];
    };
    const composite = rect(reach + 3 * sigma + 2, 1);
    if (composite[2] <= composite[0] || composite[3] <= composite[1]) return;  // nothing of it on screen
    // blur at the largest power-of-two downscale that keeps sigma at or under 3 texels
    let scale = 1;
    while (sigma * scale > 3 && scale > 1 / 16) scale /= 2;
    const sigmaScaled = sigma * scale;
    const blurred = sigmaScaled > 0.3;
    const radius = blurred ? Math.ceil(sigmaScaled * 3) : 0;
    const full = level(gl, 1, width, height);
    const low = scale === 1 ? full : level(gl, scale, width, height);
    const spreadPx = (spec.spread_m || 0) * pxPerMetre;
    this.gain = spreadPx ? 1 + 2 * spreadPx / Math.max(sigma, 0.5) : 1;
    // the benchmark's profiler (bench_maplibre_client.js, BENCH_ONLY=profile) collects the passes
    if (Array.isArray(window.__profile)) window.__profile.push({id: this.id, w: low.w, h: low.h, sigma: sigmaScaled, taps: blurred ? 2 * radius + 1 : 0,
      area: (composite[2] - composite[0]) * (composite[3] - composite[1]) / (width * height)});

    // Offscreen passes: no blending; MapLibre's depth state is left as it is (these targets have no
    // depth buffer, so the test passes), and the composite then keeps the layer's depth slot, so
    // opaque layers above this one (the building fill over its own shadow) still cover it.
    gl.disable(gl.BLEND); gl.disable(gl.STENCIL_TEST); gl.disable(gl.CULL_FACE);
    gl.enable(gl.SCISSOR_TEST);
    gl.colorMask(true, true, true, true);
    const inner = !!spec.inner;
    // the silhouette at full resolution (the inner effects' mask) and at the blur's resolution
    if (inner || low === full) this.drawMask(gl, full, rect(reach + 9 * sigma + 2, 1), matrix);
    if (low !== full) this.drawMask(gl, low, rect(reach + 9 * sigma + 2, scale), matrix);
    let blurredTexture = low.m.texture;
    if (blurred) {
      gl.useProgram(this.blur.program);
      gl.uniform1i(this.blur.uniforms.u_image, 0);
      gl.uniform1f(this.blur.uniforms.u_sigma, sigmaScaled);
      gl.uniform1i(this.blur.uniforms.u_radius, radius);
      gl.activeTexture(gl.TEXTURE0);
      gl.viewport(0, 0, low.w, low.h);
      for (const [from, to, dir, margin] of [[low.m, low.a, [1 / low.w, 0], reach + 6 * sigma + 2], [low.a, low.b, [0, 1 / low.h], reach + 3 * sigma + 2]]) {
        const r = rect(margin, scale);
        gl.bindFramebuffer(gl.FRAMEBUFFER, to.fbo);
        gl.scissor(r[0], r[1], r[2] - r[0], r[3] - r[1]);
        gl.bindTexture(gl.TEXTURE_2D, from.texture);
        gl.uniform2f(this.blur.uniforms.u_direction, dir[0], dir[1]);
        this.drawQuad(gl);
      }
      blurredTexture = low.b.texture;
    }

    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, width, height);
    gl.scissor(composite[0], composite[1], composite[2] - composite[0], composite[3] - composite[1]);
    gl.useProgram(this.composite.program);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, blurredTexture);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, full.m.texture);
    gl.uniform1i(this.composite.uniforms.u_blurred, 0);
    gl.uniform1i(this.composite.uniforms.u_mask, 1);
    gl.uniform2f(this.composite.uniforms.u_offset, offsetPx[0] / width, offsetPx[1] / height);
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
    gl.uniform1i(this.composite.uniforms.u_inner, inner ? 1 : 0);
    gl.enable(gl.BLEND);
    // premultiplied output: Multiply = dst * src + dst * (1 - srcA); normal = src + dst * (1 - srcA)
    if (spec.blend === 'multiply') gl.blendFunc(gl.DST_COLOR, gl.ONE_MINUS_SRC_ALPHA);
    else gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.activeTexture(gl.TEXTURE0);
    this.drawQuad(gl);
    gl.disable(gl.SCISSOR_TEST);  // MapLibre never scissors; it resets the rest of the state itself
  }
}

export function install(maps, maplibregl, style) {
  const specs = style.metadata?.[EFFECTS_KEY] || [];
  const add = () => {
    window.__customEffects = {specs: specs.length, added: 0, errors: [], rebuilds: 0, queryMs: 0, triangulateMs: 0, features: 0};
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
    m.on('render', () => queries.clear());
    if (m.loaded()) pending--;
    else m.once('load', () => { if (--pending === 0) add(); });
  }
  if (pending === 0) add();
}
