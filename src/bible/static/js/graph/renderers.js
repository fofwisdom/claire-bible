/**
 * Claire Graph Engine — Frame buffers and 3-pipeline WebGPU SDF + Canvas2D parity renderers.
 *
 * Engine fills renderer-independent Float32Array buffers each frame (contours, edges, nodes) with
 * multi-pass Painter ordering. Both WebGPURenderer (3 WGSL SDF/analytic pipelines in one render
 * pass) and Canvas2DRenderer draw the exact same Frame buffers with visual parity.
 */
(function (global) {
  'use strict';
  const CG = global.ClaireGraph = global.ClaireGraph || {};

  const clamp = CG.clamp || ((v, lo, hi) => (v < lo ? lo : v > hi ? hi : v));
  const cssColor = CG.cssColor || ((c, alpha) => {
    const a = clamp(alpha == null ? (c[3] != null ? c[3] : 1) : alpha, 0, 1);
    return 'rgba(' + Math.round((c[0] || 0) * 255) + ',' + Math.round((c[1] || 0) * 255) + ',' + Math.round((c[2] || 0) * 255) + ',' + a.toFixed(3) + ')';
  });

  // Contour (16 floats / 64B, 4x float32x4): bounds(cx, cy, halfW, halfH), params(cornerR, strokeWidth, dashPeriod, angleRad), fillRGBA, strokeRGBA.
  const CONTOUR_STRIDE = 16;
  // Edge (20 floats / 80B, 5x float32x4): ends(x0, y0, x1, y1), ctrl(cx, cy, flags, 0), style(width, dashOn, dashGap, 0), c0RGBA, c1RGBA.
  const EDGE_STRIDE = 20;
  // Node (12 floats / 48B, 3x float32x4): geometry(x, y, radius, shape), colourRGBA, extra(ringWidth, gapPx, dashPeriod, 0).
  const NODE_STRIDE = 12;

  const SHAPE_CIRCLE = 0;
  const SHAPE_RING = 1;
  const SHAPE_SQUARE = 2;
  const SHAPE_TENSION_RING = 3;

  const ZERO_RGBA = [0, 0, 0, 0];

  function computeSeamlessDash(perimeter, dashPeriod) {
    if (!(dashPeriod > 0) || !(perimeter > 0)) return 0;
    const cycles = Math.max(2, Math.round(perimeter / (2 * dashPeriod)));
    return perimeter / (2 * cycles);
  }

  class Frame {
    constructor() {
      this.contours = new Float32Array(CONTOUR_STRIDE * 64);
      this.edges = new Float32Array(EDGE_STRIDE * 512);
      this.nodes = new Float32Array(NODE_STRIDE * 512);
      this.hulls = [];
      this.contourCount = 0;
      this.edgeCount = 0;
      this.nodeCount = 0;
      this.passes = [];
      this.time = 0;
    }

    reset() {
      this.contourCount = 0;
      this.edgeCount = 0;
      this.nodeCount = 0;
      this.hulls.length = 0;
      this.passes.length = 0;
    }

    beginPass() {
      const pass = {
        contourStart: this.contourCount,
        contourCount: 0,
        hullStart: this.hulls.length,
        hullCount: 0,
        edgeStart: this.edgeCount,
        edgeCount: 0,
        nodeStart: this.nodeCount,
        nodeCount: 0,
      };
      this.passes.push(pass);
      return pass;
    }

    endPass(pass) {
      if (!pass) return;
      pass.contourCount = this.contourCount - pass.contourStart;
      pass.hullCount = this.hulls.length - pass.hullStart;
      pass.edgeCount = this.edgeCount - pass.edgeStart;
      pass.nodeCount = this.nodeCount - pass.nodeStart;
    }

    pushHull(pts, count, triIndices, fillRgba, strokeRgba, strokeWidth, effDash) {
      if (!pts || count < 3) return;
      this.hulls.push({
        pts,
        count,
        triIndices: triIndices || null,
        fillRgba: fillRgba || ZERO_RGBA,
        strokeRgba: strokeRgba || ZERO_RGBA,
        strokeWidth: strokeWidth || 0,
        effDash: effDash || 0,
      });
    }

    pushContour(cx, cy, halfW, halfH, cornerR, strokeWidth, dashPeriod, angleRad, fillRgba, strokeRgba) {
      if ((this.contourCount + 1) * CONTOUR_STRIDE > this.contours.length) {
        const next = new Float32Array(this.contours.length * 2);
        next.set(this.contours);
        this.contours = next;
      }
      const fc = fillRgba || ZERO_RGBA;
      const sc = strokeRgba || ZERO_RGBA;
      const o = this.contourCount++ * CONTOUR_STRIDE;
      const b = this.contours;
      b[o] = cx;
      b[o + 1] = cy;
      b[o + 2] = halfW;
      b[o + 3] = halfH;
      b[o + 4] = cornerR || 0;
      b[o + 5] = strokeWidth || 0;
      b[o + 6] = dashPeriod || 0;
      b[o + 7] = angleRad || 0;
      b[o + 8] = fc[0] || 0;
      b[o + 9] = fc[1] || 0;
      b[o + 10] = fc[2] || 0;
      b[o + 11] = fc.length > 3 ? fc[3] : 1;
      b[o + 12] = sc[0] || 0;
      b[o + 13] = sc[1] || 0;
      b[o + 14] = sc[2] || 0;
      b[o + 15] = sc.length > 3 ? sc[3] : 1;
    }

    pushEdge(x0, y0, x1, y1, width, dashOn, c0, a0, c1, a1, cx, cy, dashGap, flags) {
      if ((this.edgeCount + 1) * EDGE_STRIDE > this.edges.length) {
        const next = new Float32Array(this.edges.length * 2);
        next.set(this.edges);
        this.edges = next;
      }
      const col0 = c0 || ZERO_RGBA;
      const col1 = c1 || col0;
      const alpha0 = a0 != null ? a0 : (col0.length > 3 ? col0[3] : 1);
      const alpha1 = a1 != null ? a1 : (col1.length > 3 ? col1[3] : alpha0);
      const ctrlX = cx != null ? cx : (x0 + x1) * 0.5;
      const ctrlY = cy != null ? cy : (y0 + y1) * 0.5;
      const dOn = dashOn || 0;
      const dGap = dashGap != null ? dashGap : (dOn > 0 ? dOn : 0);
      const o = this.edgeCount++ * EDGE_STRIDE;
      const b = this.edges;
      b[o] = x0;
      b[o + 1] = y0;
      b[o + 2] = x1;
      b[o + 3] = y1;
      b[o + 4] = ctrlX;
      b[o + 5] = ctrlY;
      b[o + 6] = flags || 0;
      b[o + 7] = 0;
      b[o + 8] = width || 0;
      b[o + 9] = dOn;
      b[o + 10] = dGap;
      b[o + 11] = 0;
      b[o + 12] = col0[0] || 0;
      b[o + 13] = col0[1] || 0;
      b[o + 14] = col0[2] || 0;
      b[o + 15] = alpha0;
      b[o + 16] = col1[0] || 0;
      b[o + 17] = col1[1] || 0;
      b[o + 18] = col1[2] || 0;
      b[o + 19] = alpha1;
    }

    pushNode(x, y, r, shape, c, alpha, ringWidth, gapPx, dashPeriod) {
      if ((this.nodeCount + 1) * NODE_STRIDE > this.nodes.length) {
        const next = new Float32Array(this.nodes.length * 2);
        next.set(this.nodes);
        this.nodes = next;
      }
      const col = c || ZERO_RGBA;
      const a = alpha != null ? alpha : (col.length > 3 ? col[3] : 1);
      const o = this.nodeCount++ * NODE_STRIDE;
      const b = this.nodes;
      b[o] = x;
      b[o + 1] = y;
      b[o + 2] = r;
      b[o + 3] = shape || 0;
      b[o + 4] = col[0] || 0;
      b[o + 5] = col[1] || 0;
      b[o + 6] = col[2] || 0;
      b[o + 7] = a;
      b[o + 8] = ringWidth || 0;
      b[o + 9] = gapPx || 0;
      b[o + 10] = dashPeriod || 0;
      b[o + 11] = 0;
    }
  }

  // Unified 3-pipeline WGSL module: SDF contours, analytic quadratic Bezier edges, and 4 node shapes (including tension double-rings).
  // Uses exact Euclidean pixel width (1.0 / dpr) in CSS pixel space to avoid dpdx/dpdy control-flow hazards and atan2 seam artifacts.
  const WGSL = `
struct Globals {
  viewport: vec4f, // (cssW, cssH, dpr, time)
};
@group(0) @binding(0) var<uniform> globals: Globals;

const PI: f32 = 3.14159265359;
const HALF_PI: f32 = 1.57079632679;
const TWO_PI: f32 = 6.28318530718;

fn quadCorner(i: u32) -> vec2f {
  var corners = array<vec2f, 6>(
    vec2f(-1.0, -1.0), vec2f(1.0, -1.0), vec2f(-1.0, 1.0),
    vec2f(-1.0, 1.0), vec2f(1.0, -1.0), vec2f(1.0, 1.0)
  );
  return corners[i];
}

fn toClip(p: vec2f) -> vec4f {
  return vec4f(
    p.x / max(globals.viewport.x, 1.0) * 2.0 - 1.0,
    1.0 - p.y / max(globals.viewport.y, 1.0) * 2.0,
    0.0,
    1.0
  );
}

fn dot2(v: vec2f) -> f32 {
  return dot(v, v);
}

fn dashCoverage(s: f32, dashOn: f32, dashGap: f32, px: f32) -> f32 {
  let per = max(dashOn + dashGap, 0.001);
  let pos = s - floor(s / per) * per;
  let dIn = max(-pos, pos - dashOn);
  let dWrap = per - pos;
  let dPrev = pos + dashGap;
  let dist = min(dIn, min(dWrap, dPrev));
  return clamp(0.5 - dist / px, 0.0, 1.0);
}

// ============================================================================
// Pipeline 1: SDF Rounded Contours, Concentric Ring Guides & Column Backdrops
// ============================================================================
struct ContourIn {
  @location(0) bounds: vec4f,
  @location(1) params: vec4f,
  @location(2) fillColor: vec4f,
  @location(3) strokeColor: vec4f,
};

struct ContourOut {
  @builtin(position) position: vec4f,
  @location(0) local: vec2f,
  @location(1) @interpolate(flat) dims: vec4f,
  @location(2) @interpolate(flat) style: vec4f,
  @location(3) @interpolate(flat) fillColor: vec4f,
  @location(4) @interpolate(flat) strokeColor: vec4f,
};

@vertex
fn contourVertex(input: ContourIn, @builtin(vertex_index) vi: u32) -> ContourOut {
  let px = 1.0 / max(globals.viewport.z, 0.0001);
  let halfSize = max(input.bounds.zw, vec2f(0.0));
  let strokeW = max(input.params.y, 0.0);
  let cornerR = min(max(input.params.x, 0.0), min(halfSize.x, halfSize.y));
  let pad = strokeW * 0.5 + px * 2.0;
  let local = quadCorner(vi) * (halfSize + vec2f(pad));
  let ang = input.params.w;
  let ca = cos(ang);
  let sa = sin(ang);
  let world = input.bounds.xy + vec2f(local.x * ca - local.y * sa, local.x * sa + local.y * ca);
  var out: ContourOut;
  out.position = toClip(world);
  out.local = local;
  out.dims = vec4f(halfSize.x, halfSize.y, cornerR, 0.0);
  out.style = vec4f(strokeW, max(input.params.z, 0.0), 0.0, 0.0);
  out.fillColor = input.fillColor;
  out.strokeColor = input.strokeColor;
  return out;
}

fn roundedRectPerimeterPos(p: vec2f, inner: vec2f, r: f32) -> f32 {
  let sx = inner.x;
  let sy = inner.y;
  if (sx <= 0.001 && sy <= 0.001) {
    let ang = atan2(p.y, p.x);
    let posAng = select(ang, ang + TWO_PI, ang < 0.0);
    return posAng * max(r, 0.001);
  }
  let q = abs(p) - inner;
  let arcLen = HALF_PI * r;
  if (p.x > sx && p.y < -sy) {
    let ang = atan2(p.y + sy, p.x - sx);
    return 2.0 * sx + (ang + HALF_PI) * r;
  }
  if (p.x > sx && p.y > sy) {
    let ang = atan2(p.y - sy, p.x - sx);
    return 2.0 * sx + arcLen + 2.0 * sy + ang * r;
  }
  if (p.x < -sx && p.y > sy) {
    let ang = atan2(p.y - sy, p.x + sx);
    return 4.0 * sx + 2.0 * arcLen + 2.0 * sy + (ang - HALF_PI) * r;
  }
  if (p.x < -sx && p.y < -sy) {
    let ang = atan2(p.y + sy, p.x + sx);
    return 4.0 * sx + 3.0 * arcLen + 4.0 * sy + (ang + PI) * r;
  }
  if (q.x >= q.y) {
    if (p.x >= 0.0) {
      return 2.0 * sx + arcLen + (p.y + sy);
    }
    return 4.0 * sx + 3.0 * arcLen + 2.0 * sy + (sy - p.y);
  }
  if (p.y >= 0.0) {
    return 2.0 * sx + 2.0 * arcLen + 2.0 * sy + (sx - p.x);
  }
  return p.x + sx;
}

@fragment
fn contourFragment(input: ContourOut) -> @location(0) vec4f {
  let px = 1.0 / max(globals.viewport.z, 0.0001);
  let halfSize = input.dims.xy;
  let r = input.dims.z;
  let strokeW = input.style.x;
  let dashPeriod = input.style.y;
  let inner = max(halfSize - vec2f(r), vec2f(0.0));
  let q = abs(input.local) - inner;
  let sdf = length(max(q, vec2f(0.0))) + min(max(q.x, q.y), 0.0) - r;

  let fillCov = clamp(0.5 - sdf / px, 0.0, 1.0);
  let halfEff = max(strokeW * 0.5, px * 0.5);
  let thinGain = select(0.0, min(1.0, strokeW / px), strokeW > 0.0);
  var strokeCov = clamp((halfEff - abs(sdf)) / px + 0.5, 0.0, 1.0) * thinGain;

  if (dashPeriod > 0.0 && strokeCov > 0.0) {
    let s = roundedRectPerimeterPos(input.local, inner, r);
    strokeCov = strokeCov * dashCoverage(s, dashPeriod, dashPeriod, px);
  }

  let fa = input.fillColor.a * fillCov;
  let sa = input.strokeColor.a * strokeCov;
  let outA = sa + fa * (1.0 - sa);
  if (outA <= 0.002) { discard; }
  let outRGB = input.strokeColor.rgb * sa + input.fillColor.rgb * fa * (1.0 - sa);
  return vec4f(outRGB, outA);
}

// ============================================================================
// Pipeline 2: Analytic Quadratic Bezier Curves & Straight Edges
// ============================================================================
struct EdgeIn {
  @location(0) ends: vec4f,
  @location(1) ctrl: vec4f,
  @location(2) style: vec4f,
  @location(3) c0: vec4f,
  @location(4) c1: vec4f,
};

struct EdgeOut {
  @builtin(position) position: vec4f,
  @location(0) local: vec2f,
  @location(1) @interpolate(flat) ctrlLocal: vec4f,
  @location(2) @interpolate(flat) dash: vec4f,
  @location(3) @interpolate(flat) c0: vec4f,
  @location(4) @interpolate(flat) c1: vec4f,
};

@vertex
fn edgeVertex(input: EdgeIn, @builtin(vertex_index) vi: u32) -> EdgeOut {
  let p0 = input.ends.xy;
  let p2 = input.ends.zw;
  let p1 = input.ctrl.xy;
  let delta = p2 - p0;
  let len = length(delta);
  var dir = vec2f(1.0, 0.0);
  if (len > 0.0001) { dir = delta / len; }
  let nrm = vec2f(-dir.y, dir.x);
  let mid = (p0 + p2) * 0.5;
  let rel1 = p1 - mid;
  let bLocal = vec2f(dot(rel1, dir), dot(rel1, nrm));
  let px = 1.0 / max(globals.viewport.z, 0.0001);
  let halfW = max(input.style.x, 0.0) * 0.5;
  let pad = halfW + px * 2.0;
  let halfL = len * 0.5;
  let uMin = min(-halfL, bLocal.x) - pad;
  let uMax = max(halfL, bLocal.x) + pad;
  let vMin = min(0.0, bLocal.y) - pad;
  let vMax = max(0.0, bLocal.y) + pad;
  let corner = quadCorner(vi);
  let u = mix(uMin, uMax, corner.x * 0.5 + 0.5);
  let v = mix(vMin, vMax, corner.y * 0.5 + 0.5);
  var out: EdgeOut;
  out.position = toClip(mid + dir * u + nrm * v);
  out.local = vec2f(u, v);
  out.ctrlLocal = vec4f(bLocal.x, bLocal.y, len, halfW);
  out.dash = vec4f(max(input.style.y, 0.0), max(input.style.z, 0.0), input.ctrl.z, 0.0);
  out.c0 = input.c0;
  out.c1 = input.c1;
  return out;
}

fn sdBezier(pos: vec2f, A: vec2f, B: vec2f, C: vec2f) -> vec2f {
  let a = B - A;
  let b = A - 2.0 * B + C;
  let c = a * 2.0;
  let d = A - pos;
  let kk = 1.0 / max(dot(b, b), 1e-8);
  let kx = kk * dot(a, b);
  let ky = kk * (2.0 * dot(a, a) + dot(d, b)) / 3.0;
  let kz = kk * dot(d, a);
  let p = ky - kx * kx;
  let p3 = p * p * p;
  let q = kx * (2.0 * kx * kx - 3.0 * ky) + kz;
  var h = q * q + 4.0 * p3;
  var resD = 0.0;
  var resT = 0.0;
  if (h >= 0.0) {
    h = sqrt(h);
    let x = (vec2f(h, -h) - vec2f(q)) * 0.5;
    let uv = sign(x) * pow(abs(x), vec2f(1.0 / 3.0));
    let t = clamp(uv.x + uv.y - kx, 0.0, 1.0);
    resD = length(d + (c + b * t) * t);
    resT = t;
  } else {
    let z = sqrt(-p);
    let v = acos(clamp(q / (p * z * 2.0), -1.0, 1.0)) / 3.0;
    let m = cos(v);
    let n = sin(v) * 1.732050808;
    let t3 = clamp(vec3f(m + m, -n - m, n - m) * z - vec3f(kx), vec3f(0.0), vec3f(1.0));
    let d0 = dot2(d + (c + b * t3.x) * t3.x);
    let d1 = dot2(d + (c + b * t3.y) * t3.y);
    let d2 = dot2(d + (c + b * t3.z) * t3.z);
    resD = d0;
    resT = t3.x;
    if (d1 < resD) { resD = d1; resT = t3.y; }
    if (d2 < resD) { resD = d2; resT = t3.z; }
    resD = sqrt(resD);
  }
  return vec2f(resD, resT);
}

fn bezierArcLength(A: vec2f, B: vec2f, C: vec2f, t: f32) -> f32 {
  let a = B - A;
  let b = A - 2.0 * B + C;
  let s0 = length(a + b * (t * 0.1127016654));
  let s1 = length(a + b * (t * 0.5));
  let s2 = length(a + b * (t * 0.8872983346));
  return t * 2.0 * (0.2777777778 * s0 + 0.4444444444 * s1 + 0.2777777778 * s2);
}

@fragment
fn edgeFragment(input: EdgeOut) -> @location(0) vec4f {
  let px = 1.0 / max(globals.viewport.z, 0.0001);
  let B = input.ctrlLocal.xy;
  let len = input.ctrlLocal.z;
  let halfW = input.ctrlLocal.w;
  let halfL = len * 0.5;
  var dist = 0.0;
  var t = 0.0;
  var arcS = 0.0;

  if (abs(B.y) < 0.25 && abs(B.x) < 0.25) {
    t = clamp(input.local.x / max(len, 0.0001) + 0.5, 0.0, 1.0);
    let closest = vec2f(mix(-halfL, halfL, t), 0.0);
    dist = length(input.local - closest);
    arcS = t * len;
  } else {
    let A = vec2f(-halfL, 0.0);
    let C = vec2f(halfL, 0.0);
    let res = sdBezier(input.local, A, B, C);
    dist = res.x;
    t = res.y;
    arcS = bezierArcLength(A, B, C, t);
  }

  let halfEff = max(halfW, px * 0.5);
  let thinGain = select(0.0, min(1.0, (2.0 * halfW) / px), halfW > 0.0);
  var cov = clamp((halfEff - dist) / px + 0.5, 0.0, 1.0) * thinGain;

  let dashOn = input.dash.x;
  let dashGap = select(dashOn, input.dash.y, input.dash.y > 0.0);
  if (dashOn > 0.0) {
    cov = cov * dashCoverage(arcS, dashOn, dashGap, px);
  }

  let colour = mix(input.c0, input.c1, t);
  let alpha = colour.a * cov;
  if (alpha <= 0.002) { discard; }
  return vec4f(colour.rgb * alpha, alpha);
}

// ============================================================================
// Pipeline 3: Nodes, Rings, Rounded Squares & Tension Double-Rings
// ============================================================================
struct NodeIn {
  @location(0) geometry: vec4f,
  @location(1) colour: vec4f,
  @location(2) extra: vec4f,
};

struct NodeOut {
  @builtin(position) position: vec4f,
  @location(0) local: vec2f,
  @location(1) @interpolate(flat) shape: vec4f,
  @location(2) @interpolate(flat) extra: vec4f,
  @location(3) @interpolate(flat) colour: vec4f,
};

@vertex
fn nodeVertex(input: NodeIn, @builtin(vertex_index) vi: u32) -> NodeOut {
  let px = 1.0 / max(globals.viewport.z, 0.0001);
  let radius = max(input.geometry.z, 0.0);
  let ringW = max(input.extra.x, 0.0);
  let gapPx = max(input.extra.y, 0.0);
  let extent = radius + ringW * 2.0 + gapPx + px * 2.0;
  let local = quadCorner(vi) * extent;
  var out: NodeOut;
  out.position = toClip(input.geometry.xy + local);
  out.local = local;
  out.shape = vec4f(radius, input.geometry.w, ringW, gapPx);
  out.extra = vec4f(max(input.extra.z, 0.0), 0.0, 0.0, 0.0);
  out.colour = input.colour;
  return out;
}

@fragment
fn nodeFragment(input: NodeOut) -> @location(0) vec4f {
  let px = 1.0 / max(globals.viewport.z, 0.0001);
  let radius = input.shape.x;
  let kind = input.shape.y;
  let ringW = input.shape.z;
  let gapPx = input.shape.w;
  let dashPeriod = input.extra.x;
  let d = length(input.local);
  let circleSdf = d - radius;
  let corner = radius * 0.32;
  let q = abs(input.local) - vec2f(max(radius - corner, 0.0));
  let squareSdf = length(max(q, vec2f(0.0))) + min(max(q.x, q.y), 0.0) - corner;

  var cov = clamp(0.5 - circleSdf / px, 0.0, 1.0);
  if (kind > 2.5) {
    // SHAPE_TENSION_RING (3): inner solid ring + outer dashed ring (contradiction marker, zero extra hue).
    let rw = max(ringW, 1.4);
    let halfEff = max(rw * 0.5, px * 0.5);
    let thinGain = min(1.0, rw / px);
    let innerCov = clamp((halfEff - abs(d - radius)) / px + 0.5, 0.0, 1.0) * thinGain;
    let outerR = radius + rw + max(gapPx, 2.2);
    var outerCov = clamp((halfEff - abs(d - outerR)) / px + 0.5, 0.0, 1.0) * thinGain;
    let dp = select(4.0, dashPeriod, dashPeriod > 0.0);
    let ang = atan2(input.local.y, input.local.x);
    let posAng = select(ang, ang + TWO_PI, ang < 0.0);
    let s = posAng * max(outerR, 0.001);
    outerCov = outerCov * dashCoverage(s, dp, dp, px);
    cov = max(innerCov, outerCov);
  } else if (kind > 1.5) {
    // SHAPE_SQUARE (2): rounded hub marker.
    cov = clamp(0.5 - squareSdf / px, 0.0, 1.0);
  } else if (kind > 0.5) {
    // SHAPE_RING (1): stroked ring with optional perimeter dash for 2-hop candidate halo.
    let rw = max(ringW, 1.0);
    let halfEff = max(rw * 0.5, px * 0.5);
    let thinGain = min(1.0, rw / px);
    cov = clamp((halfEff - abs(circleSdf)) / px + 0.5, 0.0, 1.0) * thinGain;
    if (dashPeriod > 0.0 && cov > 0.0) {
      let ang = atan2(input.local.y, input.local.x);
      let posAng = select(ang, ang + TWO_PI, ang < 0.0);
      let s = posAng * max(radius, 0.001);
      cov = cov * dashCoverage(s, dashPeriod, dashPeriod, px);
    }
  }

  let alpha = input.colour.a * cov;
  if (alpha <= 0.002) { discard; }
  return vec4f(input.colour.rgb * alpha, alpha);
}

// ============================================================================
// Pipeline 4: Organic Hull Triangulated Polygon Fill (zero interior overdraw)
// ============================================================================
struct HullFillIn {
  @location(0) pos: vec2f,
  @location(1) color: vec4f,
};

struct HullFillOut {
  @builtin(position) position: vec4f,
  @location(0) @interpolate(flat) color: vec4f,
};

@vertex
fn hullFillVertex(input: HullFillIn) -> HullFillOut {
  var out: HullFillOut;
  out.position = toClip(input.pos);
  out.color = input.color;
  return out;
}

@fragment
fn hullFillFragment(input: HullFillOut) -> @location(0) vec4f {
  let alpha = input.color.a;
  if (alpha <= 0.002) { discard; }
  return vec4f(input.color.rgb * alpha, alpha);
}

// ============================================================================
// Pipeline 5: Organic Hull Closed AA Stroke Ribbon (seamless loop dash)
// ============================================================================
struct HullStrokeIn {
  @location(0) pos: vec2f,
  @location(1) params: vec4f, // (signedDistPx, arcS, halfW, effDash)
  @location(2) color: vec4f,
};

struct HullStrokeOut {
  @builtin(position) position: vec4f,
  @location(0) params: vec4f,
  @location(1) @interpolate(flat) color: vec4f,
};

@vertex
fn hullStrokeVertex(input: HullStrokeIn) -> HullStrokeOut {
  var out: HullStrokeOut;
  out.position = toClip(input.pos);
  out.params = input.params;
  out.color = input.color;
  return out;
}

@fragment
fn hullStrokeFragment(input: HullStrokeOut) -> @location(0) vec4f {
  let px = 1.0 / max(globals.viewport.z, 0.0001);
  let signedDist = input.params.x;
  let arcS = input.params.y;
  let halfW = input.params.z;
  let effDash = input.params.w;
  let halfEff = max(halfW, px * 0.5);
  let thinGain = select(0.0, min(1.0, (2.0 * halfW) / px), halfW > 0.0);
  var cov = clamp((halfEff - abs(signedDist)) / px + 0.5, 0.0, 1.0) * thinGain;
  if (effDash > 0.0 && cov > 0.0) {
    cov = cov * dashCoverage(arcS, effDash, effDash, px);
  }
  let alpha = input.color.a * cov;
  if (alpha <= 0.002) { discard; }
  return vec4f(input.color.rgb * alpha, alpha);
}
`;

  const PREMULTIPLIED_BLEND = {
    color: { srcFactor: 'one', dstFactor: 'one-minus-src-alpha', operation: 'add' },
    alpha: { srcFactor: 'one', dstFactor: 'one-minus-src-alpha', operation: 'add' },
  };

  const nextCapacity = (current, needed) => {
    let c = Math.max(64, current);
    while (c < needed) c *= 2;
    return c;
  };

  class WebGPURenderer {
    static async create(canvas) {
      if (!global.navigator || !navigator.gpu) throw new Error('WebGPU unavailable');
      const adapter = await navigator.gpu.requestAdapter({ powerPreference: 'low-power' });
      if (!adapter) throw new Error('WebGPU adapter unavailable');
      const device = await adapter.requestDevice();
      const context = canvas.getContext('webgpu');
      if (!context) {
        device.destroy();
        throw new Error('WebGPU canvas context unavailable');
      }
      const format = navigator.gpu.getPreferredCanvasFormat();
      context.configure({ device, format, alphaMode: 'premultiplied' });
      device.pushErrorScope('validation');
      const module = device.createShaderModule({ code: WGSL, label: 'claire-graph' });
      const info = module.getCompilationInfo ? await module.getCompilationInfo() : { messages: [] };
      const errors = info.messages.filter(m => m.type === 'error');
      if (errors.length) {
        device.destroy();
        throw new Error('graph shader compilation failed: ' + errors.map(m => m.lineNum + ':' + m.linePos + ' ' + m.message).join('; '));
      }
      const bindLayout = device.createBindGroupLayout({
        entries: [{ binding: 0, visibility: GPUShaderStage.VERTEX | GPUShaderStage.FRAGMENT, buffer: { type: 'uniform' } }],
      });
      const layout = device.createPipelineLayout({ bindGroupLayouts: [bindLayout] });
      const attrs = count => Array.from({ length: count }, (_, k) => ({ shaderLocation: k, offset: k * 16, format: 'float32x4' }));
      const makePipeline = (entry, stride, attrCount) => device.createRenderPipelineAsync({
        label: 'claire-graph-' + entry,
        layout,
        vertex: { module, entryPoint: entry + 'Vertex', buffers: [{ arrayStride: stride, stepMode: 'instance', attributes: attrs(attrCount) }] },
        fragment: { module, entryPoint: entry + 'Fragment', targets: [{ format, blend: PREMULTIPLIED_BLEND }] },
        primitive: { topology: 'triangle-list' },
      });
      const makeHullFillPipeline = () => device.createRenderPipelineAsync({
        label: 'claire-graph-hullFill',
        layout,
        vertex: {
          module,
          entryPoint: 'hullFillVertex',
          buffers: [{
            arrayStride: 24,
            stepMode: 'vertex',
            attributes: [
              { shaderLocation: 0, offset: 0, format: 'float32x2' },
              { shaderLocation: 1, offset: 8, format: 'float32x4' },
            ],
          }],
        },
        fragment: { module, entryPoint: 'hullFillFragment', targets: [{ format, blend: PREMULTIPLIED_BLEND }] },
        primitive: { topology: 'triangle-list' },
      });
      const makeHullStrokePipeline = () => device.createRenderPipelineAsync({
        label: 'claire-graph-hullStroke',
        layout,
        vertex: {
          module,
          entryPoint: 'hullStrokeVertex',
          buffers: [{
            arrayStride: 40,
            stepMode: 'vertex',
            attributes: [
              { shaderLocation: 0, offset: 0, format: 'float32x2' },
              { shaderLocation: 1, offset: 8, format: 'float32x4' },
              { shaderLocation: 2, offset: 24, format: 'float32x4' },
            ],
          }],
        },
        fragment: { module, entryPoint: 'hullStrokeFragment', targets: [{ format, blend: PREMULTIPLIED_BLEND }] },
        primitive: { topology: 'triangle-list' },
      });
      const [contourPipeline, edgePipeline, nodePipeline, hullFillPipeline, hullStrokePipeline] = await Promise.all([
        makePipeline('contour', CONTOUR_STRIDE * 4, 4),
        makePipeline('edge', EDGE_STRIDE * 4, 5),
        makePipeline('node', NODE_STRIDE * 4, 3),
        makeHullFillPipeline(),
        makeHullStrokePipeline(),
      ]);
      const uniform = device.createBuffer({ label: 'claire-graph-viewport', size: 16, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      const bindGroup = device.createBindGroup({ layout: bindLayout, entries: [{ binding: 0, resource: { buffer: uniform } }] });
      const scopeError = await device.popErrorScope();
      if (scopeError) {
        device.destroy();
        throw new Error(scopeError.message);
      }
      return new WebGPURenderer({
        canvas, device, context, format,
        contourPipeline, edgePipeline, nodePipeline, hullFillPipeline, hullStrokePipeline,
        uniform, bindGroup,
      });
    }

    constructor(parts) {
      Object.assign(this, parts);
      this.kind = 'webgpu';
      this.viewport = new Float32Array(4);
      this.contourCapacity = 0;
      this.edgeCapacity = 0;
      this.nodeCapacity = 0;
      this.hullFillCapacity = 0;
      this.hullStrokeCapacity = 0;
      this.contourBuffer = null;
      this.edgeBuffer = null;
      this.nodeBuffer = null;
      this.hullFillBuffer = null;
      this.hullStrokeBuffer = null;
      this._hullFillScratch = new Float32Array(0);
      this._hullStrokeScratch = new Float32Array(0);
      this._lostHandler = null;
      this._disposed = false;
      if (this.device && this.device.lost) {
        this.device.lost.then(info => {
          if (!this._disposed && this._lostHandler) {
            this._lostHandler(new Error('WebGPU device lost: ' + (info && info.message)));
          }
        });
      }
      if (this.device) {
        this.device.onuncapturederror = ev => {
          if (!this._disposed && this._lostHandler) {
            this._lostHandler(ev.error || new Error('WebGPU error'));
          }
        };
      }
    }

    onLost(fn) {
      this._lostHandler = fn;
    }

    resize(cssW, cssH, dpr) {
      const max = this.device.limits.maxTextureDimension2D;
      const scale = Math.min(dpr, max / Math.max(1, cssW), max / Math.max(1, cssH));
      this.canvas.width = Math.max(1, Math.round(cssW * scale));
      this.canvas.height = Math.max(1, Math.round(cssH * scale));
      this.viewport[0] = cssW;
      this.viewport[1] = cssH;
      this.viewport[2] = scale;
      this.viewport[3] = 0;
      this.device.queue.writeBuffer(this.uniform, 0, this.viewport);
    }

    _ensure(kind, count, stride) {
      const capKey = kind + 'Capacity';
      const bufKey = kind + 'Buffer';
      if (count <= this[capKey] && this[bufKey]) return;
      this[capKey] = nextCapacity(this[capKey], count);
      if (this[bufKey]) this[bufKey].destroy();
      this[bufKey] = this.device.createBuffer({
        label: 'claire-graph-' + kind + 's',
        size: this[capKey] * stride * 4,
        usage: GPUBufferUsage.VERTEX | GPUBufferUsage.COPY_DST,
      });
    }

    _ensureVerts(kind, byteCount) {
      const capKey = kind + 'Capacity';
      const bufKey = kind + 'Buffer';
      if (byteCount <= this[capKey] && this[bufKey]) return;
      this[capKey] = nextCapacity(this[capKey], Math.max(256, byteCount));
      if (this[bufKey]) this[bufKey].destroy();
      this[bufKey] = this.device.createBuffer({
        label: 'claire-graph-' + kind,
        size: this[capKey],
        usage: GPUBufferUsage.VERTEX | GPUBufferUsage.COPY_DST,
      });
    }

    _buildHullBuffers(frame) {
      const hulls = frame.hulls;
      const fillRanges = [];
      const strokeRanges = [];
      let totalFillFloats = 0;
      let totalStrokeFloats = 0;
      const pxPad = 2.0;

      // Pass 1: count needed floats per hull so we can allocate once.
      for (let hi = 0; hi < hulls.length; hi++) {
        const h = hulls[hi];
        const fc = h.fillRgba;
        if (h.triIndices && h.triIndices.length >= 3 && (fc[3] || 0) > 0.002) {
          totalFillFloats += h.triIndices.length * 6;
        }
        const sc = h.strokeRgba;
        if (h.count >= 3 && h.strokeWidth > 0 && (sc[3] || 0) > 0.002) {
          // Up to 6 verts per edge + 3 verts per bevel corner.
          totalStrokeFloats += h.count * 9 * 10;
        }
      }

      if (totalFillFloats > this._hullFillScratch.length) {
        this._hullFillScratch = new Float32Array(nextCapacity(this._hullFillScratch.length, totalFillFloats));
      }
      if (totalStrokeFloats > this._hullStrokeScratch.length) {
        this._hullStrokeScratch = new Float32Array(nextCapacity(this._hullStrokeScratch.length, totalStrokeFloats));
      }

      const fBuf = this._hullFillScratch;
      const sBuf = this._hullStrokeScratch;
      let fVert = 0;
      let sVert = 0;

      const emitFillVert = (x, y, c) => {
        const o = fVert++ * 6;
        fBuf[o] = x;
        fBuf[o + 1] = y;
        fBuf[o + 2] = c[0] || 0;
        fBuf[o + 3] = c[1] || 0;
        fBuf[o + 4] = c[2] || 0;
        fBuf[o + 5] = c[3] != null ? c[3] : 1;
      };
      const emitStrokeVert = (x, y, sd, arcS, halfW, effDash, c) => {
        const o = sVert++ * 10;
        sBuf[o] = x;
        sBuf[o + 1] = y;
        sBuf[o + 2] = sd;
        sBuf[o + 3] = arcS;
        sBuf[o + 4] = halfW;
        sBuf[o + 5] = effDash;
        sBuf[o + 6] = c[0] || 0;
        sBuf[o + 7] = c[1] || 0;
        sBuf[o + 8] = c[2] || 0;
        sBuf[o + 9] = c[3] != null ? c[3] : 1;
      };

      for (let hi = 0; hi < hulls.length; hi++) {
        const h = hulls[hi];
        const pts = h.pts;
        const n = h.count;
        const fc = h.fillRgba;
        const fStart = fVert;
        if (h.triIndices && h.triIndices.length >= 3 && (fc[3] || 0) > 0.002) {
          const tri = h.triIndices;
          for (let ti = 0; ti < tri.length; ti++) {
            const vi = tri[ti];
            if (vi >= n) continue;
            emitFillVert(pts[vi * 2], pts[vi * 2 + 1], fc);
          }
        }
        fillRanges.push([fStart, fVert - fStart]);

        const sc = h.strokeRgba;
        const sStart = sVert;
        if (n >= 3 && h.strokeWidth > 0 && (sc[3] || 0) > 0.002) {
          const halfW = h.strokeWidth * 0.5;
          const ext = halfW + pxPad;
          const effDash = h.effDash || 0;
          const arcS = new Float64Array(n + 1);
          const nxArr = new Float64Array(n);
          const nyArr = new Float64Array(n);
          for (let i = 0; i < n; i++) {
            const j = (i + 1) % n;
            const dx = pts[j * 2] - pts[i * 2];
            const dy = pts[j * 2 + 1] - pts[i * 2 + 1];
            const len = Math.hypot(dx, dy) || 1;
            nxArr[i] = -dy / len;
            nyArr[i] = dx / len;
            arcS[i + 1] = arcS[i] + Math.hypot(dx, dy);
          }
          // Precompute smooth miter offsets; sharp corners (dot < 0.7) use bevel triangles.
          const isSharp = new Uint8Array(n);
          const mxArr = new Float64Array(n);
          const myArr = new Float64Array(n);
          for (let i = 0; i < n; i++) {
            const prev = (i + n - 1) % n;
            const n0x = nxArr[prev];
            const n0y = nyArr[prev];
            const n1x = nxArr[i];
            const n1y = nyArr[i];
            const dotN = n0x * n1x + n0y * n1y;
            if (dotN < 0.7) {
              isSharp[i] = 1;
              mxArr[i] = n1x;
              myArr[i] = n1y;
            } else {
              let bx = n0x + n1x;
              let by = n0y + n1y;
              const bl = Math.hypot(bx, by) || 1;
              bx /= bl;
              by /= bl;
              const denom = Math.max(0.45, n0x * bx + n0y * by);
              const mScale = Math.min(2.2, 1.0 / denom);
              mxArr[i] = bx * mScale;
              myArr[i] = by * mScale;
            }
          }
          for (let i = 0; i < n; i++) {
            const j = (i + 1) % n;
            const x0 = pts[i * 2];
            const y0 = pts[i * 2 + 1];
            const x1 = pts[j * 2];
            const y1 = pts[j * 2 + 1];
            const s0 = arcS[i];
            const s1 = arcS[i + 1]; // Uses total perimeter P on closing edge to avoid dash wrap seam.
            const m0x = isSharp[i] ? nxArr[i] : mxArr[i];
            const m0y = isSharp[i] ? nyArr[i] : myArr[i];
            const m1x = isSharp[j] ? nxArr[i] : mxArr[j];
            const m1y = isSharp[j] ? nyArr[i] : myArr[j];

            const axL = x0 - m0x * ext;
            const ayL = y0 - m0y * ext;
            const axR = x0 + m0x * ext;
            const ayR = y0 + m0y * ext;
            const bxL = x1 - m1x * ext;
            const byL = y1 - m1y * ext;
            const bxR = x1 + m1x * ext;
            const byR = y1 + m1y * ext;
            emitStrokeVert(axL, ayL, -ext, s0, halfW, effDash, sc);
            emitStrokeVert(axR, ayR, ext, s0, halfW, effDash, sc);
            emitStrokeVert(bxL, byL, -ext, s1, halfW, effDash, sc);
            emitStrokeVert(bxL, byL, -ext, s1, halfW, effDash, sc);
            emitStrokeVert(axR, ayR, ext, s0, halfW, effDash, sc);
            emitStrokeVert(bxR, byR, ext, s1, halfW, effDash, sc);

            if (isSharp[j]) {
              const sJoin = j === 0 ? arcS[n] : arcS[j];
              const turn = nxArr[i] * nyArr[j] - nyArr[i] * nxArr[j];
              const sign = turn >= 0 ? -1 : 1;
              emitStrokeVert(x1, y1, 0, sJoin, halfW, effDash, sc);
              emitStrokeVert(x1 + nxArr[i] * ext * sign, y1 + nyArr[i] * ext * sign, ext * sign, sJoin, halfW, effDash, sc);
              emitStrokeVert(x1 + nxArr[j] * ext * sign, y1 + nyArr[j] * ext * sign, ext * sign, sJoin, halfW, effDash, sc);
            }
          }
        }
        strokeRanges.push([sStart, sVert - sStart]);
      }

      return { fillRanges, strokeRanges, fillVerts: fVert, strokeVerts: sVert };
    }

    draw(frame) {
      if (this._disposed || (this.canvas.width <= 1 && this.canvas.height <= 1)) return;
      const { device } = this;
      if (frame.time !== this.viewport[3]) {
        this.viewport[3] = frame.time || 0;
        device.queue.writeBuffer(this.uniform, 0, this.viewport);
      }
      if (frame.contourCount) {
        this._ensure('contour', frame.contourCount, CONTOUR_STRIDE);
        device.queue.writeBuffer(this.contourBuffer, 0, frame.contours.buffer, frame.contours.byteOffset, frame.contourCount * CONTOUR_STRIDE * 4);
      }
      let hullData = null;
      if (frame.hulls && frame.hulls.length) {
        hullData = this._buildHullBuffers(frame);
        if (hullData.fillVerts) {
          this._ensureVerts('hullFill', hullData.fillVerts * 24);
          device.queue.writeBuffer(this.hullFillBuffer, 0, this._hullFillScratch.buffer, this._hullFillScratch.byteOffset, hullData.fillVerts * 24);
        }
        if (hullData.strokeVerts) {
          this._ensureVerts('hullStroke', hullData.strokeVerts * 40);
          device.queue.writeBuffer(this.hullStrokeBuffer, 0, this._hullStrokeScratch.buffer, this._hullStrokeScratch.byteOffset, hullData.strokeVerts * 40);
        }
      }
      if (frame.edgeCount) {
        this._ensure('edge', frame.edgeCount, EDGE_STRIDE);
        device.queue.writeBuffer(this.edgeBuffer, 0, frame.edges.buffer, frame.edges.byteOffset, frame.edgeCount * EDGE_STRIDE * 4);
      }
      if (frame.nodeCount) {
        this._ensure('node', frame.nodeCount, NODE_STRIDE);
        device.queue.writeBuffer(this.nodeBuffer, 0, frame.nodes.buffer, frame.nodes.byteOffset, frame.nodeCount * NODE_STRIDE * 4);
      }
      const encoder = device.createCommandEncoder({ label: 'claire-graph-frame' });
      const pass = encoder.beginRenderPass({
        colorAttachments: [{
          view: this.context.getCurrentTexture().createView(),
          clearValue: { r: 0, g: 0, b: 0, a: 0 },
          loadOp: 'clear',
          storeOp: 'store',
        }],
      });
      pass.setBindGroup(0, this.bindGroup);
      const drawHullRange = (startIdx, count) => {
        if (!hullData || !count) return;
        const endIdx = startIdx + count;
        if (hullData.fillVerts && this.hullFillBuffer) {
          let fMin = Infinity;
          let fMax = 0;
          for (let i = startIdx; i < endIdx; i++) {
            const r = hullData.fillRanges[i];
            if (r && r[1] > 0) {
              if (r[0] < fMin) fMin = r[0];
              if (r[0] + r[1] > fMax) fMax = r[0] + r[1];
            }
          }
          if (fMax > fMin) {
            pass.setPipeline(this.hullFillPipeline);
            pass.setVertexBuffer(0, this.hullFillBuffer);
            pass.draw(fMax - fMin, 1, fMin, 0);
          }
        }
        if (hullData.strokeVerts && this.hullStrokeBuffer) {
          let sMin = Infinity;
          let sMax = 0;
          for (let i = startIdx; i < endIdx; i++) {
            const r = hullData.strokeRanges[i];
            if (r && r[1] > 0) {
              if (r[0] < sMin) sMin = r[0];
              if (r[0] + r[1] > sMax) sMax = r[0] + r[1];
            }
          }
          if (sMax > sMin) {
            pass.setPipeline(this.hullStrokePipeline);
            pass.setVertexBuffer(0, this.hullStrokeBuffer);
            pass.draw(sMax - sMin, 1, sMin, 0);
          }
        }
      };
      if (frame.passes && frame.passes.length) {
        for (const p of frame.passes) {
          if (p.contourCount) {
            pass.setPipeline(this.contourPipeline);
            pass.setVertexBuffer(0, this.contourBuffer);
            pass.draw(6, p.contourCount, 0, p.contourStart);
          }
          if (p.hullCount) drawHullRange(p.hullStart, p.hullCount);
          if (p.edgeCount) {
            pass.setPipeline(this.edgePipeline);
            pass.setVertexBuffer(0, this.edgeBuffer);
            pass.draw(6, p.edgeCount, 0, p.edgeStart);
          }
          if (p.nodeCount) {
            pass.setPipeline(this.nodePipeline);
            pass.setVertexBuffer(0, this.nodeBuffer);
            pass.draw(6, p.nodeCount, 0, p.nodeStart);
          }
        }
      } else {
        if (frame.contourCount) {
          pass.setPipeline(this.contourPipeline);
          pass.setVertexBuffer(0, this.contourBuffer);
          pass.draw(6, frame.contourCount);
        }
        if (hullData) drawHullRange(0, frame.hulls.length);
        if (frame.edgeCount) {
          pass.setPipeline(this.edgePipeline);
          pass.setVertexBuffer(0, this.edgeBuffer);
          pass.draw(6, frame.edgeCount);
        }
        if (frame.nodeCount) {
          pass.setPipeline(this.nodePipeline);
          pass.setVertexBuffer(0, this.nodeBuffer);
          pass.draw(6, frame.nodeCount);
        }
      }
      pass.end();
      device.queue.submit([encoder.finish()]);
    }

    dispose() {
      if (this._disposed) return;
      this._disposed = true;
      try { this.context.unconfigure(); } catch (_) {}
      if (this.contourBuffer) this.contourBuffer.destroy();
      if (this.hullFillBuffer) this.hullFillBuffer.destroy();
      if (this.hullStrokeBuffer) this.hullStrokeBuffer.destroy();
      if (this.edgeBuffer) this.edgeBuffer.destroy();
      if (this.nodeBuffer) this.nodeBuffer.destroy();
      this.uniform.destroy();
      this.device.destroy();
    }
  }

  class Canvas2DRenderer {
    constructor(canvas) {
      this.canvas = canvas;
      this.kind = 'canvas2d';
      this.ctx = canvas.getContext('2d', { alpha: true });
      if (!this.ctx) throw new Error('Canvas2D context unavailable');
      this.dpr = 1;
      this.w = 0;
      this.h = 0;
      this._batches = new Map();
    }

    onLost() {}

    resize(cssW, cssH, dpr) {
      this.canvas.width = Math.max(1, Math.round(cssW * dpr));
      this.canvas.height = Math.max(1, Math.round(cssH * dpr));
      this.dpr = dpr;
      this.w = cssW;
      this.h = cssH;
    }

    draw(frame) {
      const ctx = this.ctx;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
      ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      if (frame.passes && frame.passes.length) {
        for (const p of frame.passes) {
          if (p.contourCount) this._drawContours(ctx, frame, p.contourStart, p.contourStart + p.contourCount);
          if (p.hullCount) this._drawHulls(ctx, frame, p.hullStart, p.hullStart + p.hullCount);
          if (p.edgeCount) this._drawEdges(ctx, frame, p.edgeStart, p.edgeStart + p.edgeCount);
          if (p.nodeCount) this._drawNodes(ctx, frame, p.nodeStart, p.nodeStart + p.nodeCount);
        }
      } else {
        if (frame.contourCount) this._drawContours(ctx, frame, 0, frame.contourCount);
        if (frame.hulls && frame.hulls.length) this._drawHulls(ctx, frame, 0, frame.hulls.length);
        if (frame.edgeCount) this._drawEdges(ctx, frame, 0, frame.edgeCount);
        if (frame.nodeCount) this._drawNodes(ctx, frame, 0, frame.nodeCount);
      }
    }

    _drawHulls(ctx, frame, startIdx, endIdx) {
      const hulls = frame.hulls;
      if (!hulls || !hulls.length) return;
      const start = startIdx || 0;
      const end = endIdx != null ? endIdx : hulls.length;
      const traceHull = (h) => {
        const pts = h.pts;
        const n = h.count;
        ctx.beginPath();
        ctx.moveTo(pts[0], pts[1]);
        for (let i = 1; i < n; i++) ctx.lineTo(pts[i * 2], pts[i * 2 + 1]);
        ctx.closePath();
      };
      // Match WebGPU drawHullRange order: all fills first, then all strokes.
      ctx.save();
      for (let k = start; k < end; k++) {
        const h = hulls[k];
        if (!h || !h.pts || h.count < 3) continue;
        const fc = h.fillRgba || ZERO_RGBA;
        const fa = fc.length > 3 ? fc[3] : 1;
        if (fa <= 0.002) continue;
        traceHull(h);
        ctx.fillStyle = cssColor(fc, fa);
        ctx.fill();
      }
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      for (let k = start; k < end; k++) {
        const h = hulls[k];
        if (!h || !h.pts || h.count < 3) continue;
        const sc = h.strokeRgba || ZERO_RGBA;
        const sa = sc.length > 3 ? sc[3] : 1;
        const sw = h.strokeWidth || 0;
        if (sa <= 0.002 || sw <= 0) continue;
        traceHull(h);
        ctx.strokeStyle = cssColor(sc, sa);
        ctx.lineWidth = sw;
        const dash = h.effDash || 0;
        ctx.setLineDash(dash > 0 ? [dash, dash] : []);
        ctx.stroke();
      }
      ctx.restore();
    }

    _drawContours(ctx, frame, startIdx, endIdx) {
      const C = frame.contours;
      const start = startIdx || 0;
      const end = endIdx != null ? endIdx : frame.contourCount;
      for (let k = start; k < end; k++) {
        const o = k * CONTOUR_STRIDE;
        const cx = C[o];
        const cy = C[o + 1];
        const hw = C[o + 2];
        const hh = C[o + 3];
        const cr = Math.min(Math.max(C[o + 4], 0), Math.min(hw, hh));
        const sw = C[o + 5];
        const dash = C[o + 6];
        const ang = C[o + 7];
        const fa = C[o + 11];
        const sa = C[o + 15];
        if (hw <= 0 || hh <= 0 || (fa <= 0.002 && (sa <= 0.002 || sw <= 0))) continue;
        const isCircle = Math.abs(hw - hh) < 0.25 && Math.abs(cr - hw) < 0.25;
        ctx.save();
        if (ang) {
          ctx.translate(cx, cy);
          ctx.rotate(ang);
        }
        const ox = ang ? 0 : cx;
        const oy = ang ? 0 : cy;
        ctx.beginPath();
        if (isCircle) {
          ctx.arc(ox, oy, hw, 0, Math.PI * 2);
        } else if (ctx.roundRect) {
          ctx.roundRect(ox - hw, oy - hh, hw * 2, hh * 2, cr);
        } else {
          ctx.rect(ox - hw, oy - hh, hw * 2, hh * 2);
        }
        if (fa > 0.002) {
          ctx.fillStyle = cssColor([C[o + 8], C[o + 9], C[o + 10]], fa);
          ctx.fill();
        }
        if (sa > 0.002 && sw > 0) {
          ctx.strokeStyle = cssColor([C[o + 12], C[o + 13], C[o + 14]], sa);
          ctx.lineWidth = sw;
          ctx.setLineDash(dash > 0 ? [dash, dash] : []);
          ctx.stroke();
        }
        ctx.restore();
      }
      ctx.setLineDash([]);
    }

    _drawEdges(ctx, frame, edgeStart, edgeEnd) {
      const E = frame.edges;
      const batches = this._batches;
      batches.clear();
      const start = edgeStart || 0;
      const end = edgeEnd != null ? edgeEnd : frame.edgeCount;
      const gradientBudget = frame.edgeCount > 1500 ? 0 : Infinity;
      let gradients = 0;
      ctx.lineCap = 'round';
      for (let k = start; k < end; k++) {
        const o = k * EDGE_STRIDE;
        const x0 = E[o];
        const y0 = E[o + 1];
        const x1 = E[o + 2];
        const y1 = E[o + 3];
        const cx = E[o + 4];
        const cy = E[o + 5];
        const width = E[o + 8];
        const dashOn = E[o + 9];
        const dashGap = E[o + 10] || dashOn;
        const a0 = E[o + 15];
        const a1 = E[o + 19];
        if (width <= 0 || (a0 <= 0.002 && a1 <= 0.002)) continue;
        const isCurved = Math.abs(cx - (x0 + x1) * 0.5) >= 0.25 || Math.abs(cy - (y0 + y1) * 0.5) >= 0.25;
        const same = Math.abs(E[o + 12] - E[o + 16]) + Math.abs(E[o + 13] - E[o + 17]) + Math.abs(E[o + 14] - E[o + 18]) + Math.abs(a0 - a1) < 0.01;
        const isDashedGradient = dashOn > 0 && !same;
        if (!same && (gradients < gradientBudget || isDashedGradient)) {
          gradients++;
          const g = ctx.createLinearGradient(x0, y0, x1, y1);
          g.addColorStop(0, cssColor([E[o + 12], E[o + 13], E[o + 14]], a0));
          g.addColorStop(1, cssColor([E[o + 16], E[o + 17], E[o + 18]], a1));
          ctx.strokeStyle = g;
          ctx.lineWidth = width;
          ctx.setLineDash(dashOn > 0 ? [dashOn, dashGap] : []);
          ctx.beginPath();
          ctx.moveTo(x0, y0);
          if (isCurved) ctx.quadraticCurveTo(cx, cy, x1, y1);
          else ctx.lineTo(x1, y1);
          ctx.stroke();
          continue;
        }
        const colour = same
          ? cssColor([E[o + 12], E[o + 13], E[o + 14]], Math.round(a0 * 64) / 64)
          : cssColor([(E[o + 12] + E[o + 16]) * 0.5, (E[o + 13] + E[o + 17]) * 0.5, (E[o + 14] + E[o + 18]) * 0.5], Math.round((a0 + a1) * 32) / 64);
        const key = colour + '|' + width.toFixed(2) + '|' + dashOn.toFixed(1) + '|' + dashGap.toFixed(1);
        let list = batches.get(key);
        if (!list) {
          list = [];
          batches.set(key, list);
        }
        list.push(o);
      }
      for (const [key, list] of batches) {
        const parts = key.split('|');
        const colour = parts[0];
        const width = +parts[1];
        const dashOn = +parts[2];
        const dashGap = +parts[3];
        ctx.strokeStyle = colour;
        ctx.lineWidth = width;
        ctx.setLineDash(dashOn > 0 ? [dashOn, dashGap] : []);
        ctx.beginPath();
        for (const o of list) {
          const x0 = E[o];
          const y0 = E[o + 1];
          const x1 = E[o + 2];
          const y1 = E[o + 3];
          const cx = E[o + 4];
          const cy = E[o + 5];
          ctx.moveTo(x0, y0);
          if (Math.abs(cx - (x0 + x1) * 0.5) >= 0.25 || Math.abs(cy - (y0 + y1) * 0.5) >= 0.25) {
            ctx.quadraticCurveTo(cx, cy, x1, y1);
          } else {
            ctx.lineTo(x1, y1);
          }
        }
        ctx.stroke();
      }
      ctx.setLineDash([]);
    }

    _drawNodes(ctx, frame, nodeStart, nodeEnd) {
      const N = frame.nodes;
      const start = nodeStart || 0;
      const end = nodeEnd != null ? nodeEnd : frame.nodeCount;
      let key = '';
      let open = false;
      let stroke = false;
      const flush = () => {
        if (!open) return;
        if (stroke) ctx.stroke();
        else ctx.fill();
        open = false;
      };
      for (let k = start; k < end; k++) {
        const o = k * NODE_STRIDE;
        const x = N[o];
        const y = N[o + 1];
        const r = N[o + 2];
        const shape = N[o + 3];
        const alpha = N[o + 7];
        if (r <= 0 || alpha <= 0.002) continue;
        const colour = cssColor([N[o + 4], N[o + 5], N[o + 6]], Math.round(alpha * 64) / 64);

        if (shape === SHAPE_TENSION_RING) {
          flush();
          key = '';
          const rw = Math.max(N[o + 8] || 0, 1.4);
          const gapPx = Math.max(N[o + 9] || 0, 2.2);
          const dp = N[o + 10] > 0 ? N[o + 10] : 4;
          const outerR = r + rw + gapPx;
          ctx.strokeStyle = colour;
          ctx.lineWidth = rw;
          ctx.setLineDash([]);
          ctx.beginPath();
          ctx.arc(x, y, r, 0, Math.PI * 2);
          ctx.stroke();
          ctx.setLineDash([dp, dp]);
          ctx.beginPath();
          ctx.arc(x, y, outerR, 0, Math.PI * 2);
          ctx.stroke();
          ctx.setLineDash([]);
          continue;
        }

        const isRing = shape === SHAPE_RING;
        const rw = isRing ? Math.max(N[o + 8] || 0, 1) : 0;
        const dp = isRing && N[o + 10] > 0 ? N[o + 10] : 0;
        const nextKey = colour + '|' + shape + '|' + (isRing ? rw.toFixed(2) + '|' + dp.toFixed(1) : '');
        if (nextKey !== key) {
          flush();
          key = nextKey;
          stroke = isRing;
          if (isRing) {
            ctx.strokeStyle = colour;
            ctx.lineWidth = rw;
            ctx.setLineDash(dp > 0 ? [dp, dp] : []);
          } else {
            ctx.fillStyle = colour;
            ctx.setLineDash([]);
          }
          ctx.beginPath();
          open = true;
        }
        if (shape === SHAPE_SQUARE) {
          ctx.moveTo(x + r, y);
          if (ctx.roundRect) ctx.roundRect(x - r, y - r, r * 2, r * 2, r * 0.32);
          else ctx.rect(x - r, y - r, r * 2, r * 2);
        } else {
          ctx.moveTo(x + r, y);
          ctx.arc(x, y, r, 0, Math.PI * 2);
        }
      }
      flush();
      ctx.setLineDash([]);
    }

    dispose() {}
  }

  Object.assign(CG, {
    Frame,
    WebGPURenderer,
    Canvas2DRenderer,
    computeSeamlessDash,
    GRAPH_WGSL: WGSL,
    CONTOUR_STRIDE,
    EDGE_STRIDE,
    NODE_STRIDE,
    SHAPE_CIRCLE,
    SHAPE_RING,
    SHAPE_SQUARE,
    SHAPE_TENSION_RING,
  });
})(typeof window !== 'undefined' ? window : globalThis);
