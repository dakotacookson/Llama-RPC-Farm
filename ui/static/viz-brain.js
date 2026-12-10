// Brain visualizer (loaded before app.js)

function _kmeans2d(pts, k, iters) {
  const n = pts.length;
  k = Math.min(k, n);
  if (!n || k < 1) return { assign: new Int32Array(0), cent: [] };
  const cent = [], used = new Set();
  while (cent.length < k) {
    const i = Math.floor(Math.random() * n);
    if (used.has(i)) continue;
    used.add(i);
    cent.push({ x: pts[i].x, y: pts[i].y });
  }
  const assign = new Int32Array(n);
  for (let it = 0; it < iters; it++) {
    let moved = false;
    for (let i = 0; i < n; i++) {
      let bi = 0, bd = Infinity;
      for (let c = 0; c < k; c++) {
        const dx = pts[i].x - cent[c].x, dy = pts[i].y - cent[c].y;
        const d = dx * dx + dy * dy;
        if (d < bd) { bd = d; bi = c; }
      }
      if (assign[i] !== bi) { assign[i] = bi; moved = true; }
    }
    const sum = Array.from({ length: k }, () => ({ x: 0, y: 0, n: 0 }));
    for (let i = 0; i < n; i++) {
      const c = assign[i]; sum[c].x += pts[i].x; sum[c].y += pts[i].y; sum[c].n++;
    }
    for (let c = 0; c < k; c++) {
      if (sum[c].n) { cent[c].x = sum[c].x / sum[c].n; cent[c].y = sum[c].y / sum[c].n; }
    }
    if (!moved && it > 0) break;
  }
  return { assign, cent };
}

function _brainEdges(pts) {
  const N = pts.length, CELL = 0.16, K = 2, grid = new Map();
  const key = (a, b, c) => a + "," + b + "," + c;
  for (let i = 0; i < N; i++) {
    const k = key(Math.floor(pts[i].x / CELL), Math.floor(pts[i].y / CELL), Math.floor(pts[i].z / CELL));
    let a = grid.get(k); if (!a) { a = []; grid.set(k, a); } a.push(i);
  }
  const edges = [], seen = new Set();
  for (let i = 0; i < N; i++) {
    const ix = Math.floor(pts[i].x / CELL), iy = Math.floor(pts[i].y / CELL), iz = Math.floor(pts[i].z / CELL);
    const cand = [];
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
      const a = grid.get(key(ix + dx, iy + dy, iz + dz));
      if (a) for (const j of a) if (j !== i) cand.push(j);
    }
    if (cand.length > 12) {
      cand.sort((a, b) => {
        const da = (pts[a].x - pts[i].x) ** 2 + (pts[a].y - pts[i].y) ** 2 + (pts[a].z - pts[i].z) ** 2;
        const db = (pts[b].x - pts[i].x) ** 2 + (pts[b].y - pts[i].y) ** 2 + (pts[b].z - pts[i].z) ** 2;
        return da - db;
      });
    }
    for (let k = 0; k < Math.min(K, cand.length); k++) {
      const j = cand[k], e = i < j ? i + "-" + j : j + "-" + i;
      if (seen.has(e)) continue; seen.add(e); edges.push([i, j]);
    }
  }
  return edges;
}

function drawBrainShell(ctx, rx, ry, th) {
  ctx.beginPath();
  const steps = 160;
  for (let i = 0; i <= steps; i++) {
    const a = (i / steps) * Math.PI * 2;
    const bump = 1 + 0.045 * Math.sin(a * 9 + 0.4) + 0.03 * Math.sin(a * 15 + 1.7)
      + 0.02 * Math.sin(a * 23);
    const ex = Math.cos(a) * rx * bump * (1 + 0.08 * Math.cos(a * 2));
    const ey = Math.sin(a) * ry * bump;
    if (i === 0) ctx.moveTo(ex, ey); else ctx.lineTo(ex, ey);
  }
  ctx.closePath();
  const g = ctx.createRadialGradient(0, -ry * 0.2, ry * 0.2, 0, 0, rx * 1.25);
  g.addColorStop(0, _rgba(th.raised, 0.95));
  g.addColorStop(1, _rgba(th.surface, 0.98));
  ctx.fillStyle = g; ctx.fill();
  ctx.strokeStyle = _rgba(th.accent, 0.55); ctx.lineWidth = 2; ctx.stroke();
  // central fissure
  ctx.beginPath();
  ctx.moveTo(0, -ry * 0.9);
  for (let y = -ry * 0.9; y <= ry * 0.85; y += ry * 0.1) {
    ctx.lineTo(Math.sin(y * 0.02) * rx * 0.03, y);
  }
  ctx.strokeStyle = _rgba(th.border, 0.85); ctx.lineWidth = 1.5; ctx.stroke();
  // sulci / gyri
  ctx.strokeStyle = _rgba(th.border, 0.4); ctx.lineWidth = 1;
  for (const s of [-1, 1]) {
    for (let k = 0; k < 6; k++) {
      ctx.beginPath();
      const yy = -ry * 0.55 + k * ry * 0.26;
      ctx.moveTo(s * rx * 0.1, yy);
      ctx.quadraticCurveTo(s * rx * 0.42, yy - ry * 0.12, s * rx * 0.74, yy + ry * 0.05);
      ctx.stroke();
    }
  }
  // cerebellum
  ctx.beginPath();
  ctx.ellipse(0, ry * 0.8, rx * 0.34, ry * 0.17, 0, 0, Math.PI * 2);
  ctx.fillStyle = _rgba(th.surface, 0.96); ctx.fill();
  ctx.strokeStyle = _rgba(th.accent, 0.4); ctx.stroke();
  // brainstem
  ctx.beginPath();
  ctx.moveTo(-rx * 0.08, ry * 0.92); ctx.lineTo(rx * 0.08, ry * 0.92);
  ctx.lineTo(rx * 0.05, ry * 1.16); ctx.lineTo(-rx * 0.05, ry * 1.16);
  ctx.closePath();
  ctx.fillStyle = _rgba(th.surface, 0.96); ctx.fill();
  ctx.strokeStyle = _rgba(th.accent, 0.35); ctx.stroke();
}

function renderBrain(canvasId, points, opts) {
  opts = opts || {};
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const w = rect.width || 800, h = rect.height || 500;
  canvas.width = Math.max(1, Math.floor(w * dpr));
  canvas.height = Math.max(1, Math.floor(h * dpr));
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const N = points.length;
  if (!N) return;
  const th = _themeVars();
  const mo = new MutationObserver(() => Object.assign(th, _themeVars()));
  mo.observe(document.documentElement,
    { attributes: true, attributeFilter: ["data-theme", "class", "style"] });
  canvas._vizMo = mo;

  const rx = Math.min(w * 0.34, h * 0.62), ry = Math.min(h * 0.30, w * 0.42);
  const R = Math.min(8, Math.max(3, Math.round(Math.sqrt(N) / 22) + 3));
  const { assign, cent } = _kmeans2d(points, R, 12);
  const slots = [[-1, -0.6], [1, -0.6], [-1.05, 0.15], [1.05, 0.15],
                 [-0.35, 0.7], [0.35, 0.7], [0, -1.0], [0, 0.1], [0, 1.05]];
  const order = Array.from({ length: R }, (_, i) => i)
    .sort((a, b) => (cent[a] ? cent[a].x - cent[b].x : 0));
  const slotFor = new Array(R);
  order.forEach((c, i) => { slotFor[c] = slots[i % slots.length]; });

  const st = Array.from({ length: R }, () => ({ x: 0, y: 0, n: 0 }));
  for (let i = 0; i < N; i++) { const c = assign[i]; st[c].x += points[i].x; st[c].y += points[i].y; st[c].n++; }
  const std = Array.from({ length: R }, () => ({ x: 0, y: 0 }));
  for (let i = 0; i < N; i++) {
    const c = assign[i];
    std[c].x += (points[i].x - (st[c].n ? st[c].x / st[c].n : 0)) ** 2;
    std[c].y += (points[i].y - (st[c].n ? st[c].y / st[c].n : 0)) ** 2;
  }
  const regionR = Math.min(rx, ry) * 0.24;
  const bx = new Float32Array(N), by = new Float32Array(N);
  const col = new Array(CAP), lab = new Array(CAP);
  const collColors = new Map(), vizPal = _vizPalette();
  for (let i = 0; i < N; i++) {
    const c = assign[i], s = slotFor[c] || [0, 0];
    const mx = st[c].n ? st[c].x / st[c].n : 0, my = st[c].n ? st[c].y / st[c].n : 0;
    const sx = Math.sqrt(std[c].x / Math.max(1, st[c].n)) || 0.3;
    const sy = Math.sqrt(std[c].y / Math.max(1, st[c].n)) || 0.3;
    const ox = Math.max(-1, Math.min(1, (points[i].x - mx) / (sx * 2.2))) * regionR;
    const oy = Math.max(-1, Math.min(1, (points[i].y - my) / (sy * 2.2))) * regionR;
    bx[i] = s[0] * rx * 0.82 + ox;
    by[i] = s[1] * ry * 0.82 + oy;
    const _coll = points[i].coll || "";
    if (!collColors.has(_coll)) collColors.set(_coll, vizPal[collColors.size % vizPal.length]);
    col[i] = points[i].color || collColors.get(_coll) || th.accent;
    lab[i] = points[i].label || "";
    collA[i] = points[i].coll || "";
  }
  const groups = new Map();
  for (let i = 0; i < N; i++) {
    if (!groups.has(col[i])) groups.set(col[i], []);
    groups.get(col[i]).push(i);
  }
  const edges = (opts.edges && opts.edges.length)
    ? _vizMapEdges(points, opts.edges) : _brainEdges(points);

  const sxA = new Float32Array(CAP), syA = new Float32Array(N);
  const view = { zoom: 1, px: 0, py: 0, hover: null };
  let auto = true, drag = null, raf = 0, lastT = 0, glow = 0;
  const t0 = performance.now();
  const entrance = opts.entranceMs || 1500;

  function frame(ts) {
    if (!canvas.offsetParent) { raf = 0; mo.disconnect(); return; }
    const dt = Math.min(60, ts - (lastT || ts)); lastT = ts;
    const elapsed = ts - t0;
    const prog = Math.max(0, Math.min(1, elapsed / entrance));
    const ease = 1 - Math.pow(1 - prog, 3);

    for (let i = 0; i < N; i++) {
      const delay = Math.min(700, i * (700 / Math.max(1, N)));
      const tt = Math.max(0, Math.min(1, (elapsed - delay) / entrance));
      const e = 1 - Math.pow(1 - tt, 3);
      const px = bx[i] * e, py = by[i] * e;
      sxA[i] = w / 2 + view.px + px * view.zoom;
      syA[i] = h / 2 + view.py + py * view.zoom;
    }

    ctx.clearRect(0, 0, w, h);
    const bg = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, Math.max(w, h) / 1.1);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);

    ctx.save();
    ctx.translate(w / 2 + view.px, h / 2 + view.py);
    ctx.scale(view.zoom * (0.6 + 0.4 * ease), view.zoom * (0.6 + 0.4 * ease));
    ctx.globalAlpha = 0.6 + 0.4 * ease;
    drawBrainShell(ctx, rx, ry, th);
    // region halos
    for (let c = 0; c < R; c++) {
      const s = slotFor[c] || [0, 0];
      const cxr = s[0] * rx * 0.82, cyr = s[1] * ry * 0.82;
      const g = ctx.createRadialGradient(cxr, cyr, 0, cxr, cyr, regionR * 1.6);
      g.addColorStop(0, _rgba(th.accent, 0.10 * ease));
      g.addColorStop(1, _rgba(th.accent, 0));
      ctx.fillStyle = g;
      ctx.beginPath(); ctx.arc(cxr, cyr, regionR * 1.6, 0, 6.2832); ctx.fill();
    }
    ctx.globalAlpha = 1;
    ctx.restore();

    const ep = Math.max(0, Math.min(1, (elapsed - 300) / 1100));
    if (edges.length && ep > 0) {
      ctx.strokeStyle = _rgba(th.text2, 0.12 * ep);
      ctx.lineWidth = 0.7;
      ctx.beginPath();
      for (let e = 0; e < edges.length; e++) {
        const a = edges[e][0], b = edges[e][1];
        ctx.moveTo(sxA[a], syA[a]); ctx.lineTo(sxA[b], syA[b]);
      }
      ctx.stroke();
    }

    const pulse = 0.75 + 0.25 * Math.sin(ts / 700);
    ctx.globalCompositeOperation = "lighter";
    for (const [color, ids] of groups) {
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.12 * ease * pulse;
      for (const i of ids) {
        ctx.beginPath(); ctx.arc(sxA[i], syA[i], 3.0, 0, 6.2832); ctx.fill();
      }
      ctx.globalAlpha = 0.35 + 0.65 * ease;
      for (const i of ids) {
        ctx.beginPath(); ctx.arc(sxA[i], syA[i], 1.5, 0, 6.2832); ctx.fill();
      }
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";

    if (view.hover != null && view.hover < N) {
      const i = view.hover;
      ctx.strokeStyle = th.text; ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.arc(sxA[i], syA[i], 6, 0, 6.2832); ctx.stroke();
      const txt = String(lab[i] || "").slice(0, 70);
      ctx.font = "12px system-ui, sans-serif";
      const tw = Math.min(430, ctx.measureText(txt).width + 18);
      let bx2 = sxA[i] + 10, by2 = syA[i] + 10;
      if (bx2 + tw > w) bx2 = w - tw - 8;
      if (by2 > h - 30) by2 = h - 34;
      ctx.fillStyle = _rgba(th.surface, 0.96);
      ctx.strokeStyle = _rgba(th.accent, 0.5);
      ctx.fillRect(bx2, by2, tw, 24); ctx.strokeRect(bx2, by2, tw, 24);
      ctx.fillStyle = th.text; ctx.textAlign = "left";
      ctx.fillText(txt, bx2 + 9, by2 + 16);
    }
    raf = _vizNext(canvas, frame);
  }

  canvas.onmousedown = (e) => {
    drag = { x: e.clientX, y: e.clientY, px: view.px, py: view.py };
    auto = false; canvas.style.cursor = "grabbing";
  };
  window.onmouseup = () => { drag = null; canvas.style.cursor = "grab"; };
  canvas.onmousemove = (e) => {
    if (drag) {
      view.px = drag.px + (e.clientX - drag.x);
      view.py = drag.py + (e.clientY - drag.y);
      return;
    }
    const r = canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 11 * 11;
    for (let i = 0; i < N; i++) {
      const dx = sxA[i] - mx, dy = syA[i] - my, d2 = dx * dx + dy * dy;
      if (d2 < bd) { bd = d2; best = i; }
    }
    view.hover = best;
  };
  canvas.onwheel = (e) => {
    e.preventDefault();
    view.zoom = Math.max(0.15, Math.min(40, view.zoom * Math.exp(-e.deltaY * 0.0012)));
  };
  canvas.ondblclick = () => { view.zoom = 1; view.px = 0; view.py = 0; };
  canvas.style.cursor = "grab";
  if (raf) cancelAnimationFrame(raf);
  raf = _vizNext(canvas, frame);
}

let _BRAIN_MESH = null;
function _brainMesh() {
  if (_BRAIN_MESH) return _BRAIN_MESH;
  const segs = [], verts = [];
  function addSurface(fn, latN, lonN, lonStep, filter) {
    const P = [];
    for (let i = 0; i <= latN; i++) {
      P[i] = [];
      for (let j = 0; j <= lonN; j++) P[i][j] = fn(i / latN, j / lonN);
    }
    for (let i = 0; i <= latN; i++) {
      for (let j = 0; j < lonN; j++) segs.push([P[i][j], P[i][j + 1]]);
    }
    for (let j = 0; j <= lonN; j += lonStep) {
      for (let i = 0; i < latN; i++) segs.push([P[i][j], P[i + 1][j]]);
    }
    for (let i = 0; i <= latN; i++) {
      for (let j = 0; j <= lonN; j++) {
        if ((i === 0 || i === latN) && j > 0) continue;
        const pt = P[i][j];
        if (!filter || filter(pt)) verts.push(pt);
      }
    }
  }
  // Cerebrum: one continuous mass (no two-cheek split), frontal taper,
  // temporal-lobe bulge, midline longitudinal fissure groove.
  addSurface((u, v) => {
    const theta = u * Math.PI, phi = v * 2 * Math.PI;
    const nx = Math.sin(theta) * Math.cos(phi);
    const ny = Math.cos(theta);
    const nz = Math.sin(theta) * Math.sin(phi);
    const front = Math.max(0, nz), back = Math.max(0, -nz);
    let ax = 0.72, ay = 0.46, az = 0.82;
    ax *= 1 - 0.18 * front * front;
    ay *= 1 - 0.10 * front;
    ax *= 1 - 0.10 * back * back;
    const temp = Math.max(0, -ny) * Math.max(0, 1 - Math.abs(nz - 0.10) / 0.55);
    ax += 0.09 * temp;
    const gyri = 1 + 0.03 * Math.sin(7 * phi) * Math.sin(4 * theta)
      + 0.02 * Math.sin(13 * phi) * Math.sin(6 * theta + 1);
    let x = nx * ax * gyri;
    let y = ny * ay * gyri;
    let z = nz * az * gyri;
    const mid = Math.max(0, 1 - Math.abs(nx) / 0.16) * Math.max(0, ny);
    y -= 0.07 * mid;
    if (ny < -0.5) y *= 0.95;
    return { x, y, z };
  }, 22, 40, 3, null);
  // Cerebellum: tucked under the back-bottom.
  addSurface((u, v) => {
    const theta = u * Math.PI, phi = v * 2 * Math.PI;
    const r = 1 + 0.02 * Math.sin(12 * phi);
    return {
      x: Math.sin(theta) * Math.cos(phi) * 0.34 * r,
      y: -0.36 + Math.cos(theta) * 0.20 * r,
      z: -0.52 + Math.sin(theta) * Math.sin(phi) * 0.24 * r,
    };
  }, 10, 24, 3, null);
  // Brainstem: below, slightly forward of the cerebellum.
  addSurface((u, v) => {
    const y = -0.28 - u * 0.5;
    const r = 0.13 - u * 0.04;
    const phi = v * 2 * Math.PI;
    return { x: Math.cos(phi) * r, y, z: -0.28 + Math.sin(phi) * r * 0.8 };
  }, 6, 16, 4, null);
  _BRAIN_MESH = { segs, verts };
  return _BRAIN_MESH;
}

const BRAIN_REGIONS = (() => {
  const n = 10, out = [], ga = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < n; i++) {
    const y = 1 - (i / (n - 1)) * 2;
    const r = Math.sqrt(Math.max(0, 1 - y * y));
    const th = ga * i;
    out.push({ n: "region " + (i + 1), x: Math.cos(th) * r, y: y, z: Math.sin(th) * r,
               rx: 0.3, ry: 0.3, rz: 0.3 });
  }
  return out;
})();

function _kmeans3d(pts, k, iters) {
  const n = pts.length;
  k = Math.min(k, n);
  if (!n || k < 1) return { assign: new Int32Array(0), cent: [] };
  const cent = [], used = new Set();
  while (cent.length < k) {
    const i = Math.floor(Math.random() * n);
    if (used.has(i)) continue;
    used.add(i);
    cent.push({ x: pts[i].x, y: pts[i].y, z: pts[i].z });
  }
  const assign = new Int32Array(n);
  for (let it = 0; it < iters; it++) {
    let moved = false;
    for (let i = 0; i < n; i++) {
      let bi = 0, bd = Infinity;
      for (let c = 0; c < k; c++) {
        const dx = pts[i].x - cent[c].x, dy = pts[i].y - cent[c].y, dz = pts[i].z - cent[c].z;
        const d = dx * dx + dy * dy + dz * dz;
        if (d < bd) { bd = d; bi = c; }
      }
      if (assign[i] !== bi) { assign[i] = bi; moved = true; }
    }
    const sum = Array.from({ length: k }, () => ({ x: 0, y: 0, z: 0, n: 0 }));
    for (let i = 0; i < n; i++) {
      const c = assign[i];
      sum[c].x += pts[i].x; sum[c].y += pts[i].y; sum[c].z += pts[i].z; sum[c].n++;
    }
    for (let c = 0; c < k; c++) {
      if (sum[c].n) {
        cent[c].x = sum[c].x / sum[c].n;
        cent[c].y = sum[c].y / sum[c].n;
        cent[c].z = sum[c].z / sum[c].n;
      }
    }
    if (!moved && it > 0) break;
  }
  return { assign, cent };
}

function renderBrain3D(canvasId, points, opts) {
  opts = opts || {};
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  let N = points.length;
  if (!N) return;
  const CAP = Math.max(N, 20000);
  if (canvas._vizRaf) { cancelAnimationFrame(canvas._vizRaf); canvas._vizRaf = 0; }
  if (canvas._vizMo) { try { canvas._vizMo.disconnect(); } catch (_) {} canvas._vizMo = null; }
  const GEN = (canvas._vizGen || 0) + 1;
  canvas._vizGen = GEN;
  const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
  const rect = canvas.getBoundingClientRect();
  const w = rect.width || 800, h = rect.height || 500;
  canvas.width = Math.max(1, Math.floor(w * dpr));
  canvas.height = Math.max(1, Math.floor(h * dpr));
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const th = _themeVars();
  const mo = new MutationObserver(() => Object.assign(th, _themeVars()));
  mo.observe(document.documentElement,
    { attributes: true, attributeFilter: ["data-theme", "class", "style"] });
  canvas._vizMo = mo;

  const mesh = _brainMesh();
  const segs = mesh.segs, V = mesh.verts;
  const col = new Array(CAP), lab = new Array(CAP);
  const idA = new Array(CAP), collA = new Array(CAP);
  const idIndex = new Map();
  const collColors = new Map(), vizPal = _vizPalette();
  const colorGroups = new Map();
  function rebuildColorGroups() {
    colorGroups.clear();
    for (let i = 0; i < N; i++) {
      const c = col[i] || th.accent;
      let g = colorGroups.get(c);
      if (!g) { g = []; colorGroups.set(c, g); }
      g.push(i);
    }
  }
  const VL = Math.max(1, V.length);
  const vdir = new Array(VL);
  for (let k = 0; k < VL; k++) {
    const v = V[k];
    const m = Math.hypot(v.x, v.y, v.z) || 1;
    vdir[k] = [v.x / m, v.y / m, v.z / m];
  }
  const NB = 6, neighbors = new Array(VL);
  for (let k = 0; k < VL; k++) {
    const v = V[k], arr = [];
    for (let j = 0; j < VL; j++) {
      if (j === k) continue;
      const dx = v.x - V[j].x, dy = v.y - V[j].y, dz = v.z - V[j].z;
      arr.push([j, dx * dx + dy * dy + dz * dz]);
    }
    arr.sort((a, b) => a[1] - b[1]);
    neighbors[k] = arr.slice(0, NB).map(a => a[0]);
  }
  const P = new Float32Array(CAP * 3);
  for (let i = 0; i < N; i++) {
    const _id = String(points[i].id != null ? points[i].id : i);
    idA[i] = _id;
    let dx = points[i].x, dy = points[i].y, dz = points[i].z;
    const dm = Math.hypot(dx, dy, dz);
    let best = _vizHashInt(_id, VL), bd = -2;
    if (dm > 1e-6) {
      dx /= dm; dy /= dm; dz /= dm;
      for (let k = 0; k < VL; k++) {
        const d = dx * vdir[k][0] + dy * vdir[k][1] + dz * vdir[k][2];
        if (d > bd) { bd = d; best = k; }
      }
    }
    const v = V[best] || { x: 0, y: 0, z: 0 };
    const nb = neighbors[best] || [];
    let px = v.x, py = v.y, pz = v.z;
    if (nb.length >= 2) {
      const n1 = V[nb[_vizHashInt(_id, nb.length)]];
      const n2 = V[nb[_vizHashInt(_id + "b", nb.length)]];
      let a = _vizHash01(_id, 11), b = _vizHash01(_id, 12);
      if (a + b > 1) { a = 1 - a; b = 1 - b; }
      px = v.x + a * (n1.x - v.x) + b * (n2.x - v.x);
      py = v.y + a * (n1.y - v.y) + b * (n2.y - v.y);
      pz = v.z + a * (n1.z - v.z) + b * (n2.z - v.z);
    } else if (nb.length === 1) {
      const n1 = V[nb[0]], t = _vizHash01(_id, 13);
      px = v.x + t * (n1.x - v.x);
      py = v.y + t * (n1.y - v.y);
      pz = v.z + t * (n1.z - v.z);
    }
    P[i * 3] = px;
    P[i * 3 + 1] = py;
    P[i * 3 + 2] = pz;
    const _coll = points[i].coll || "";
    if (!collColors.has(_coll)) collColors.set(_coll, vizPal[collColors.size % vizPal.length]);
    col[i] = points[i].color || collColors.get(_coll) || th.accent;
    lab[i] = points[i].label || "";
    idA[i] = String(points[i].id != null ? points[i].id : i);
    collA[i] = points[i].coll || "";
    idIndex.set(idA[i], i);
  }
  rebuildColorGroups();
  const edges = (opts.edges && opts.edges.length)
    ? _vizMapEdges(points, opts.edges) : _brainEdges(points);
  const adj = _vizAdjacency(edges, N);
  _vizHideFocus();

  const sxP = new Float32Array(CAP), syP = new Float32Array(CAP), dzP = new Float32Array(CAP);
  const view = (opts.keepView && canvas._vizView) ||
    { yaw: 0.7, pitch: -0.18, zoom: 1, hover: null };
  canvas._vizView = view;
  view.hover = null;
  const scale = Math.min(w, h) * 0.33;
  let auto = true, drag = null, raf = 0, lastT = 0, glow = 0;
  let suppressClick = false;
  let focusIdx = null, focusLast = null, focusAmt = 0, focusNeighbors = new Set();
  let panX = 0, panY = 0;
  const FOCUS_ZOOM = 2.2;
  let actLevels = new Map(), actTarget = new Set(), actRev = -1;
  const buckets = [[], [], []];
  const t0 = performance.now();
  const entrance = (opts.entranceMs != null ? opts.entranceMs : 1600);
  const targetMs = N > 8000 ? 34 : N > 3000 ? 24 : 16;

  function frame(ts) {
    if (canvas._vizGen !== GEN) { raf = 0; mo.disconnect(); return; }
    if (!canvas.offsetParent) { raf = 0; mo.disconnect(); return; }
    canvas._vizBeat = performance.now();
    if (lastT && ts - lastT < targetMs) {
      raf = _vizNext(canvas, frame); return;
    }
    const dt = Math.min(60, ts - (lastT || ts)); lastT = ts;
    if (auto) view.yaw += dt * 0.00012;
    const elapsed = ts - t0;
    const shellIn = Math.min(1, elapsed / 700);
    const cyaw = Math.cos(view.yaw), syaw = Math.sin(view.yaw);
    const cp = Math.cos(view.pitch), sp = Math.sin(view.pitch);
    focusAmt += ((focusIdx != null ? 1 : 0) - focusAmt) * Math.min(1, (dt || 16) / 220);
    const zEff = view.zoom * (1 + (FOCUS_ZOOM - 1) * focusAmt);
    if (focusIdx == null && focusAmt < 0.02) { focusAmt = 0; }

    ctx.clearRect(0, 0, w, h);
    const bg = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, Math.max(w, h) / 1.1);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);

    // shell: bucket lines by depth for depth-aware alpha
    buckets[0].length = 0; buckets[1].length = 0; buckets[2].length = 0;
    for (let s = 0; s < segs.length; s++) {
      const a = segs[s][0], b = segs[s][1];
      const rax = a.x * cyaw - a.z * syaw;
      const raz = a.x * syaw + a.z * cyaw;
      const ray = a.y * cp - raz * sp;
      const raz2 = a.y * sp + raz * cp;
      const rbx = b.x * cyaw - b.z * syaw;
      const rbz = b.x * syaw + b.z * cyaw;
      const rby = b.y * cp - rbz * sp;
      const rbz2 = b.y * sp + rbz * cp;
      const pa = 3.0 / (3.0 + raz2 * 0.9), pb = 3.0 / (3.0 + rbz2 * 0.9);
      const ax = w / 2 + panX + rax * scale * zEff * pa;
      const ay = h / 2 + panY - ray * scale * zEff * pa;
      const bx = w / 2 + panX + rbx * scale * zEff * pb;
      const by = h / 2 + panY - rby * scale * zEff * pb;
      const d = (raz2 + rbz2) / 2;
      const bi = d < -0.25 ? 0 : d < 0.35 ? 1 : 2;
      buckets[bi].push(ax, ay, bx, by);
    }
    const alphas = [0.05, 0.12, 0.24];
    for (let bi = 0; bi < 3; bi++) {
      const arr = buckets[bi];
      if (!arr.length) continue;
      ctx.strokeStyle = _rgba(th.accent, alphas[bi] * shellIn * (1 - 0.35 * glow));
      ctx.lineWidth = bi === 2 ? 1.1 : 0.8;
      ctx.beginPath();
      for (let k = 0; k < arr.length; k += 4) {
        ctx.moveTo(arr[k], arr[k + 1]);
        ctx.lineTo(arr[k + 2], arr[k + 3]);
      }
      ctx.stroke();
    }

    // points
    for (let i = 0; i < N; i++) {
      const delay = Math.min(800, i * (800 / Math.max(1, N)));
      const tt = Math.max(0, Math.min(1, (elapsed - delay) / entrance));
      const e = 1 - Math.pow(1 - tt, 3);
      const px0 = P[i * 3] * e, py0 = P[i * 3 + 1] * e,
            pz0 = P[i * 3 + 2] * e;
      const x1 = px0 * cyaw - pz0 * syaw;
      const z1 = px0 * syaw + pz0 * cyaw;
      const y1 = py0 * cp - z1 * sp;
      const z2 = py0 * sp + z1 * cp;
      const persp = 3.0 / (3.0 + z2 * 0.9);
      sxP[i] = w / 2 + x1 * scale * zEff * persp;
      syP[i] = h / 2 - y1 * scale * zEff * persp;
      dzP[i] = z2;
    }
    if (focusLast != null && focusAmt > 0.001) {
      panX = (w / 2 - sxP[focusLast]) * focusAmt;
      panY = (h / 2 - syP[focusLast]) * focusAmt;
      for (let i = 0; i < N; i++) { sxP[i] += panX; syP[i] += panY; }
      if (focusIdx == null && focusAmt < 0.02) { panX = 0; panY = 0; focusLast = null; }
    } else { panX = 0; panY = 0; }

    const ep = Math.max(0, Math.min(1, (elapsed - 350) / 1100));
    // Brain mode intentionally draws no static point-to-point lines: only the
    // outline, the points, and activity lightning.

    const pulse = 0.8 + 0.2 * Math.sin(ts / 650);
    const hotTarget = _vizActivityActive() ? 1 : 0;
    const fadeMs = hotTarget > glow ? 380 : 900;
    glow += (hotTarget - glow) * Math.min(1, (dt || 16) / fadeMs);
    if (actRev !== _vizRev) {
      actRev = _vizRev;
      actTarget = new Set();
      for (const id of _vizActivity.ids) {
        const i = idIndex.get(id);
        if (i !== undefined) actTarget.add(i);
      }
    }
    const fdt = dt || 16;
    for (const [i, lv] of actLevels) {
      const nl = lv + (actTarget.has(i) ? fdt / 320 : -fdt / 900);
      if (nl <= 0) actLevels.delete(i); else actLevels.set(i, Math.min(1, nl));
    }
    for (const i of actTarget) if (!actLevels.has(i)) actLevels.set(i, 0);
    const hot = glow > 0.02 || actLevels.size > 0;
    // faint additive halo only
    ctx.globalCompositeOperation = "lighter";
    if (N <= 7000) {
      ctx.globalAlpha = 0.045 * ep * pulse * (1 - 0.3 * glow);
      for (const [color, ids] of colorGroups) {
        ctx.fillStyle = _desat(color, 0.72);
        ctx.beginPath();
        for (const i of ids) {
          const dep = Math.max(0, Math.min(1, (dzP[i] + 1.2) / 2.4));
          const gr = 2.0 + 2.4 * (1 - dep);
          ctx.moveTo(sxP[i] + gr, syP[i]); ctx.arc(sxP[i], syP[i], gr, 0, 6.2832);
        }
        ctx.fill();
      }
    }
    // solid cores: normal blending keeps each collection hue
    ctx.globalCompositeOperation = "source-over";
    ctx.globalAlpha = (0.20 + 0.26 * ep) * (1 - 0.5 * glow);
    for (const [color, ids] of colorGroups) {
      ctx.fillStyle = _desat(color, 0.72);
      if (N > 3500) {
        for (const i of ids) {
          const dep = Math.max(0, Math.min(1, (dzP[i] + 1.2) / 2.4));
          const cr = 0.8 + 1.1 * (1 - dep);
          ctx.fillRect(sxP[i] - cr, syP[i] - cr, cr * 2, cr * 2);
        }
      } else {
        ctx.beginPath();
        for (const i of ids) {
          const dep = Math.max(0, Math.min(1, (dzP[i] + 1.2) / 2.4));
          const cr = 0.8 + 1.1 * (1 - dep);
          ctx.moveTo(sxP[i] + cr, syP[i]); ctx.arc(sxP[i], syP[i], cr, 0, 6.2832);
        }
        ctx.fill();
      }
    }
    if (hot) {
      const allAct = Array.from(actLevels.keys());
      let act = allAct;
      if (act.length > 120) {
        const step = act.length / 120, sampled = [];
        for (let k = 0; k < 120; k++) sampled.push(act[Math.floor(k * step)]);
        act = sampled;
      }
      const edgeCap = (opts.edges && opts.edges.length) ? 0.85 : 0.55;
      const bolts = _boltLinks3D(P, act, edgeCap, edges, true, false, 80);
      const drawSet = new Set(act);
      for (const [a, b] of bolts) { drawSet.add(a); drawSet.add(b); }
      _drawLightning(ctx, sxP, syP, Array.from(drawSet), bolts, th, glow, ts,
                     { orbit: true, cx: w / 2, cy: h / 2 }, actLevels, col);
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
    // Focused subgraph: clicked node + its direct neighbours.
    if (focusLast != null && focusAmt > 0.01) {
      const fa = focusAmt;
      // Selection-only lines: from the clicked node to its connected
      // neighbours. Nothing is drawn unless a point is selected.
      const sel = focusIdx != null ? focusIdx : focusLast;
      if (sel != null) {
        ctx.globalCompositeOperation = "lighter";
        ctx.strokeStyle = th.accent;
        ctx.globalAlpha = 0.55 * fa;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        for (const j of focusNeighbors) {
          if (j === sel) continue;
          const dx = P[sel * 3] - P[j * 3];
          const dy = P[sel * 3 + 1] - P[j * 3 + 1];
          const dz = P[sel * 3 + 2] - P[j * 3 + 2];
          if (dx * dx + dy * dy + dz * dz > 0.65 * 0.65) continue;
          ctx.moveTo(sxP[sel], syP[sel]); ctx.lineTo(sxP[j], syP[j]);
        }
        ctx.stroke();
      }
      ctx.globalCompositeOperation = "lighter";
      ctx.fillStyle = th.accent;
      for (const j of focusNeighbors) {
        ctx.globalAlpha = 0.9 * fa;
        ctx.beginPath(); ctx.arc(sxP[j], syP[j], 2.6, 0, 6.2832); ctx.fill();
      }
      if (focusIdx != null) {
        ctx.globalAlpha = 0.95 * fa;
        ctx.strokeStyle = th.text; ctx.lineWidth = 1.6;
        ctx.beginPath(); ctx.arc(sxP[focusIdx], syP[focusIdx], 7, 0, 6.2832); ctx.stroke();
        ctx.fillStyle = th.accent;
        ctx.beginPath(); ctx.arc(sxP[focusIdx], syP[focusIdx], 3, 0, 6.2832); ctx.fill();
      }
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = "source-over";
      if (focusIdx != null) {
        const txt = String(lab[focusIdx] || "").slice(0, 70);
        ctx.font = "12px system-ui, sans-serif";
        const tw = Math.min(430, ctx.measureText(txt).width + 18);
        let bx2 = sxP[focusIdx] + 10, by2 = syP[focusIdx] + 10;
        if (bx2 + tw > w) bx2 = w - tw - 8;
        if (by2 > h - 30) by2 = h - 34;
        ctx.fillStyle = _rgba(th.surface, 0.96);
        ctx.strokeStyle = _rgba(th.accent, 0.7);
        ctx.fillRect(bx2, by2, tw, 24); ctx.strokeRect(bx2, by2, tw, 24);
        ctx.fillStyle = th.text; ctx.textAlign = "left";
        ctx.fillText(txt, bx2 + 9, by2 + 16);
      }
    }

    if (view.hover != null && view.hover < N) {
      const i = view.hover;
      ctx.strokeStyle = th.text; ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.arc(sxP[i], syP[i], 6, 0, 6.2832); ctx.stroke();
      const txt = String(lab[i] || "").slice(0, 70);
      ctx.font = "12px system-ui, sans-serif";
      const tw = Math.min(430, ctx.measureText(txt).width + 18);
      let bx2 = sxP[i] + 10, by2 = syP[i] + 10;
      if (bx2 + tw > w) bx2 = w - tw - 8;
      if (by2 > h - 30) by2 = h - 34;
      ctx.fillStyle = _rgba(th.surface, 0.96);
      ctx.strokeStyle = _rgba(th.accent, 0.5);
      ctx.fillRect(bx2, by2, tw, 24); ctx.strokeRect(bx2, by2, tw, 24);
      ctx.fillStyle = th.text; ctx.textAlign = "left";
      ctx.fillText(txt, bx2 + 9, by2 + 16);
    }
    raf = _vizNext(canvas, frame);
  }

  function pickNode(mx, my) {
    let best = null, bd = 13 * 13;
    for (let i = 0; i < N; i++) {
      const dx = sxP[i] - mx, dy = syP[i] - my, d2 = dx * dx + dy * dy;
      if (d2 < bd) { bd = d2; best = i; }
    }
    return best;
  }
  function focusOn(i) {
    focusIdx = i; focusLast = i; auto = false;
    const nb = (adj.get(i) || []);
    focusNeighbors = new Set(nb);
    _vizShowFocus({
      label: lab[i] || idA[i], coll: collA[i],
      neighbors: nb.map(j => ({
        label: lab[j] || idA[j], coll: collA[j], onPick: () => focusOn(j),
      })),
      onExit: clearFocus,
    });
  }
  function clearFocus() {
    focusIdx = null;
    _vizHideFocus();
  }
  const tap = _vizTapTracker();
  canvas.onmousedown = (e) => {
    drag = { x: e.clientX, y: e.clientY, yaw: view.yaw, pitch: view.pitch };
    suppressClick = false; auto = false; canvas.style.cursor = "grabbing";
  };
  window.onmouseup = () => { drag = null; canvas.style.cursor = "grab"; };
  canvas.onmousemove = (e) => {
    if (drag) {
      if (Math.hypot(e.clientX - drag.x, e.clientY - drag.y) > 4) {
        suppressClick = true; tap.reset();
      }
      view.yaw = drag.yaw + (e.clientX - drag.x) * 0.008;
      view.pitch = Math.max(-1.5, Math.min(1.5, drag.pitch + (e.clientY - drag.y) * 0.006));
      return;
    }
    const r = canvas.getBoundingClientRect();
    view.hover = pickNode(e.clientX - r.left, e.clientY - r.top);
  };
  canvas.onclick = (e) => {
    if (suppressClick) { suppressClick = false; return; }
    const r = canvas.getBoundingClientRect();
    const hit = tap(e.clientX - r.left, e.clientY - r.top, pickNode);
    if (hit.double) {
      const idx = hit.idx;
      _vizOpenPoint({ id: idA[idx], coll: collA[idx], label: lab[idx] });
      return;
    }
    if (hit.idx == null) clearFocus(); else focusOn(hit.idx);
  };
  canvas.onwheel = (e) => {
    e.preventDefault();
    view.zoom = Math.max(0.2, Math.min(30, view.zoom * Math.exp(-e.deltaY * 0.0012)));
  };
  canvas.ondblclick = (e) => { e.preventDefault(); };
  function append(newPoints, newEdges) {
    const add = (newPoints || []).filter(p => p && !idIndex.has(String(p.id)));
    if (!add.length) return true;
    if (N + add.length > CAP) return false;
    const start = N;
    for (const p of add) {
      const _id = String(p.id != null ? p.id : N);
      if (idIndex.has(_id)) continue;
      const i = N++;
      idA[i] = _id;
      let dx = p.x, dy = p.y, dz = p.z;
      const dm = Math.hypot(dx, dy, dz);
      let best = _vizHashInt(_id, VL), bd = -2;
      if (dm > 1e-6) {
        dx /= dm; dy /= dm; dz /= dm;
        for (let k = 0; k < VL; k++) {
          const d = dx * vdir[k][0] + dy * vdir[k][1] + dz * vdir[k][2];
          if (d > bd) { bd = d; best = k; }
        }
      }
      const v = V[best] || { x: 0, y: 0, z: 0 };
      const nb = neighbors[best] || [];
      let px = v.x, py = v.y, pz = v.z;
      if (nb.length >= 2) {
        const n1 = V[nb[_vizHashInt(_id, nb.length)]];
        const n2 = V[nb[_vizHashInt(_id + "b", nb.length)]];
        let a = _vizHash01(_id, 11), b = _vizHash01(_id, 12);
        if (a + b > 1) { a = 1 - a; b = 1 - b; }
        px = v.x + a * (n1.x - v.x) + b * (n2.x - v.x);
        py = v.y + a * (n1.y - v.y) + b * (n2.y - v.y);
        pz = v.z + a * (n1.z - v.z) + b * (n2.z - v.z);
      } else if (nb.length === 1) {
        const n1 = V[nb[0]], t = _vizHash01(_id, 13);
        px = v.x + t * (n1.x - v.x);
        py = v.y + t * (n1.y - v.y);
        pz = v.z + t * (n1.z - v.z);
      }
      P[i * 3] = px; P[i * 3 + 1] = py; P[i * 3 + 2] = pz;
      const _coll = p.coll || "";
      if (!collColors.has(_coll)) collColors.set(_coll, vizPal[collColors.size % vizPal.length]);
      col[i] = p.color || collColors.get(_coll) || th.accent;
      lab[i] = p.label || ""; collA[i] = p.coll || "";
      idIndex.set(_id, i);
    }
    rebuildColorGroups();
    const seenE = new Set(edges.map(([a, b]) => a < b ? a + "-" + b : b + "-" + a));
    let addedE = 0;
    for (const e of newEdges || []) {
      const a = idIndex.get(String(e[0])), b = idIndex.get(String(e[1]));
      if (a == null || b == null || a === b) continue;
      const k = a < b ? a + "-" + b : b + "-" + a;
      if (seenE.has(k)) continue;
      seenE.add(k); edges.push([a, b]); addedE++;
      let ai = adj.get(a); if (!ai) { ai = []; adj.set(a, ai); } ai.push(b);
      let aj = adj.get(b); if (!aj) { aj = []; adj.set(b, aj); } aj.push(a);
    }
    if (!addedE) {
      for (let i = start; i < N; i++) {
        const best = [];
        for (let j = 0; j < start; j++) {
          if ((collA[j] || "") !== (collA[i] || "")) continue;
          const dx = P[i*3]-P[j*3], dy = P[i*3+1]-P[j*3+1], dz = P[i*3+2]-P[j*3+2];
          best.push([j, dx*dx+dy*dy+dz*dz]);
        }
        best.sort((a,b) => a[1]-b[1]);
        for (const [j] of best.slice(0, 2)) {
          edges.push([i, j]);
          let ai = adj.get(i); if (!ai) { ai = []; adj.set(i, ai); } ai.push(j);
          let aj = adj.get(j); if (!aj) { aj = []; adj.set(j, aj); } aj.push(i);
        }
      }
    }
    if (newEdges && newEdges.length) {
      // Brain: snap to the surface vertex nearest the connected neighbours.
      for (let i = start; i < N; i++) {
        const nb = adj.get(i) || [];
        if (!nb.length) continue;
        let ax = 0, ay = 0, az = 0, n = 0;
        for (const j of nb) {
          if (j === i) continue;
          ax += P[j * 3]; ay += P[j * 3 + 1]; az += P[j * 3 + 2]; n++;
        }
        if (!n) continue;
        ax /= n; ay /= n; az /= n;
        const near = [];
        for (let k = 0; k < VL; k++) {
          const dx = V[k].x - ax, dy = V[k].y - ay, dz = V[k].z - az;
          const d = dx * dx + dy * dy + dz * dz;
          if (near.length < 3) { near.push([d, k]); near.sort((a,b)=>a[0]-b[0]); }
          else if (d < near[2][0]) { near[2] = [d, k]; near.sort((a,b)=>a[0]-b[0]); }
        }
        const pick = near.length
          ? near[_vizHashInt(idA[i], near.length)][1] : 0;
        P[i * 3] = V[pick].x;
        P[i * 3 + 1] = V[pick].y;
        P[i * 3 + 2] = V[pick].z;
      }
    }
    return true;
  }
  canvas._vizAppend = append;
  if (canvas._vizWatch) clearInterval(canvas._vizWatch);
  canvas._vizWatch = setInterval(() => {
    if (canvas._vizGen !== GEN) {
      clearInterval(canvas._vizWatch); canvas._vizWatch = null; return;
    }
    if (document.hidden || !canvas.offsetParent) return;
    if (performance.now() - (canvas._vizBeat || 0) < 2200) return;
    canvas._vizBeat = performance.now();
    if (raf) cancelAnimationFrame(raf);
    raf = _vizNext(canvas, frame);
  }, 1200);

  canvas.style.cursor = "grab";
  if (raf) cancelAnimationFrame(raf);
  raf = _vizNext(canvas, frame);
}

