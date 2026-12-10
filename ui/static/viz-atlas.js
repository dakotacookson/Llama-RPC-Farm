// Atlas visualizer — density clusters with automatic labels (Embedding Atlas style).
function renderAtlas(canvasId, points, opts) {
  opts = opts || {};
  const canvas = document.getElementById(canvasId);
  if (!canvas || !points.length) return;
  if (canvas._vizRaf) { cancelAnimationFrame(canvas._vizRaf); canvas._vizRaf = 0; }
  if (canvas._vizWatch) { clearInterval(canvas._vizWatch); canvas._vizWatch = null; }
  const N = points.length;
  const GEN = (canvas._vizGen || 0) + 1;
  canvas._vizGen = GEN;
  const idIndex = new Map();
  for (let i = 0; i < N; i++) idIndex.set(String(points[i].id), i);
  const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
  const rect = canvas.getBoundingClientRect();
  const w = rect.width || 800, h = rect.height || 500;
  canvas.width = Math.max(1, Math.floor(w * dpr));
  canvas.height = Math.max(1, Math.floor(h * dpr));
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const th = _themeVars();
  const pad = 46;

  // project x/y bounds to the canvas
  let minx = Infinity, maxx = -Infinity, miny = Infinity, maxy = -Infinity;
  for (const p of points) {
    minx = Math.min(minx, +p.x || 0); maxx = Math.max(maxx, +p.x || 0);
    miny = Math.min(miny, +p.y || 0); maxy = Math.max(maxy, +p.y || 0);
  }
  if (!isFinite(minx)) { minx = maxx = miny = maxy = 0; }
  const sx = (w - pad * 2) / Math.max(1e-9, maxx - minx);
  const sy = (h - pad * 2) / Math.max(1e-9, maxy - miny);
  const sc = Math.min(sx, sy);
  const ox = (w - (maxx - minx) * sc) / 2, oy = (h - (maxy - miny) * sc) / 2;
  const X = p => ox + ((+p.x || 0) - minx) * sc;
  const Y = p => oy + ((+p.y || 0) - miny) * sc;

  // grid density components
  const span = Math.max(1e-9, maxx - minx, maxy - miny);
  const cell = span / 42;
  const cells = new Map();
  const key = (a, b) => a + "," + b;
  const cellOf = p => [Math.floor((+p.x || 0) / cell), Math.floor((+p.y || 0) / cell)];
  for (let i = 0; i < N; i++) {
    const [a, b] = cellOf(points[i]), k = key(a, b);
    let g = cells.get(k); if (!g) { g = []; cells.set(k, g); } g.push(i);
  }
  const seen = new Set(), rawClusters = [];
  for (const [k, ids] of cells) {
    if (seen.has(k)) continue;
    const q = [k], comp = [];
    seen.add(k);
    while (q.length) {
      const cur = q.pop();
      const [a, b] = cur.split(",").map(Number);
      const arr = cells.get(cur);
      if (arr) comp.push(...arr);
      for (let da = -1; da <= 1; da++) for (let db = -1; db <= 1; db++) {
        const nk = key(a + da, b + db);
        if (!seen.has(nk) && cells.has(nk)) { seen.add(nk); q.push(nk); }
      }
    }
    rawClusters.push(comp);
  }
  const minSize = Math.max(3, Math.round(N * 0.0015));
  const clusters = rawClusters.filter(c => c.length >= minSize);
  const clusterOf = new Map();
  clusters.forEach((c, ci) => c.forEach(i => clusterOf.set(i, ci)));

  const colorOf = p => p.color || th.accent;
  const labels = clusters.map(c => {
    const counts = new Map();
    for (const i of c) {
      const v = String(points[i].group || points[i].coll || "").trim();
      if (v) counts.set(v, (counts.get(v) || 0) + 1);
    }
    let best = "", bn = 0;
    for (const [v, n] of counts) if (n > bn) { bn = n; best = v; }
    return (best || "cluster") + " · " + c.length;
  });
  const cColor = clusters.map(c => colorOf(points[c[0]]));
  const cxy = clusters.map(c => {
    let ax = 0, ay = 0;
    for (const i of c) { ax += X(points[i]); ay += Y(points[i]); }
    return [ax / c.length, ay / c.length];
  });
  const cRad = clusters.map((c, ci) => {
    let r = 6;
    for (const i of c) r = Math.max(r, Math.hypot(X(points[i]) - cxy[ci][0], Y(points[i]) - cxy[ci][1]));
    return r;
  });

  let raf = 0, lastT = 0, actRev = -1, actTarget = new Set(), actLevels = new Map();
  const screen = new Float32Array(N * 2);
  function frame(ts) {
    if (canvas._vizGen !== GEN) return;
    const dt = Math.min(60, ts - (lastT || ts)); lastT = ts;
    if (actRev !== _vizRev) {
      actRev = _vizRev; actTarget = new Set();
      for (const id of _vizActivity.ids) {
        const i = idIndex.get(String(id));
        if (i !== undefined) actTarget.add(i);
      }
    }
    for (const [i, lv] of actLevels) {
      const nl = lv + (actTarget.has(i) ? dt / 300 : -dt / 900);
      if (nl <= 0) actLevels.delete(i); else actLevels.set(i, Math.min(1, nl));
    }
    for (const i of actTarget) if (!actLevels.has(i)) actLevels.set(i, 0);

    ctx.clearRect(0, 0, w, h);
    const bg = ctx.createRadialGradient(w/2, h/2, 0, w/2, h/2, Math.max(w,h)/1.1);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);

    // density halos + labels
    for (let ci = 0; ci < clusters.length; ci++) {
      const [cx, cy] = cxy[ci], r = cRad[ci];
      const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, r * 1.5);
      g.addColorStop(0, _rgba(cColor[ci], 0.16));
      g.addColorStop(0.6, _rgba(cColor[ci], 0.07));
      g.addColorStop(1, _rgba(cColor[ci], 0));
      ctx.fillStyle = g;
      ctx.beginPath(); ctx.arc(cx, cy, r * 1.5, 0, 6.2832); ctx.fill();
      ctx.strokeStyle = _rgba(cColor[ci], 0.28);
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.arc(cx, cy, r + 3, 0, 6.2832); ctx.stroke();
      const lab = labels[ci];
      ctx.font = "600 11px system-ui, sans-serif";
      ctx.textAlign = "center";
      const tw = ctx.measureText(lab).width + 14;
      ctx.fillStyle = _rgba(th.surface, 0.84);
      ctx.fillRect(cx - tw/2, cy - r - 26, tw, 18);
      ctx.strokeStyle = _rgba(cColor[ci], 0.45);
      ctx.strokeRect(cx - tw/2, cy - r - 26, tw, 18);
      ctx.fillStyle = th.text;
      ctx.fillText(lab, cx, cy - r - 13);
    }

    // points (neutral unless active)
    for (let i = 0; i < N; i++) {
      const px = X(points[i]), py = Y(points[i]);
      screen[i*2] = px; screen[i*2+1] = py;
      const lv = actLevels.get(i) || 0;
      if (lv > 0.02) {
        ctx.globalCompositeOperation = "lighter";
        ctx.fillStyle = colorOf(points[i]);
        ctx.globalAlpha = 0.9 * lv;
        ctx.beginPath(); ctx.arc(px, py, 3.5 + 3 * lv, 0, 6.2832); ctx.fill();
        ctx.globalCompositeOperation = "source-over";
        ctx.globalAlpha = 1;
      } else {
        ctx.fillStyle = _desat(colorOf(points[i]), 0.86);
        ctx.globalAlpha = 0.34;
        ctx.beginPath(); ctx.arc(px, py, 1.5, 0, 6.2832); ctx.fill();
        ctx.globalAlpha = 1;
      }
    }

    canvas._vizBeat = performance.now();
    raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
  }

  canvas.onclick = (e) => {
    const r = canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    for (let i = 0; i < N; i++) {
      if (Math.hypot(screen[i*2]-mx, screen[i*2+1]-my) < 7) {
        _vizOpenPoint({ id: points[i].id, coll: points[i].coll, label: points[i].label });
        return;
      }
    }
  };
  canvas.style.cursor = "pointer";
  canvas._vizAppend = null;
  canvas._vizWatch = setInterval(() => {
    if (canvas._vizGen !== GEN) return;
    if (document.hidden || !canvas.offsetParent) return;
    if (performance.now() - (canvas._vizBeat || 0) < 2200) return;
    canvas._vizBeat = performance.now();
    if (raf) cancelAnimationFrame(raf);
    raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
  }, 1200);
  raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
}
