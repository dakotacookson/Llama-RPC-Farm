// Cluster Map visualizer — grouped blobs, expandable by click.
function renderClusterMap(canvasId, points, opts) {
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

  const k = Math.max(3, Math.min(30, Math.round(Math.sqrt(N) * 0.8)));
  const pts = points.map(p => ({ x: +p.x || 0, y: +p.y || 0, z: +p.z || 0 }));
  const cent = [];
  for (let i = 0; i < k; i++) {
    const p = pts[Math.floor(i * N / k)];
    cent.push({ x: p.x, y: p.y, z: p.z });
  }
  const assign = new Int32Array(N);
  for (let it = 0; it < 8; it++) {
    for (let i = 0; i < N; i++) {
      let bi = 0, bd = Infinity;
      for (let c = 0; c < k; c++) {
        const dx = pts[i].x - cent[c].x, dy = pts[i].y - cent[c].y, dz = pts[i].z - cent[c].z;
        const d = dx*dx + dy*dy + dz*dz;
        if (d < bd) { bd = d; bi = c; }
      }
      assign[i] = bi;
    }
    const sums = Array.from({length:k}, () => ({x:0,y:0,z:0,n:0}));
    for (let i = 0; i < N; i++) { const c = assign[i], s = sums[c]; s.x += pts[i].x; s.y += pts[i].y; s.z += pts[i].z; s.n++; }
    for (let c = 0; c < k; c++) if (sums[c].n) cent[c] = { x: sums[c].x/sums[c].n, y: sums[c].y/sums[c].n, z: sums[c].z/sums[c].n };
  }
  const clusters = Array.from({length:k}, (_, c) => ({ c, ids: [], color: null, label: "" }));
  const colorCount = new Map();
  for (let i = 0; i < N; i++) {
    const cl = clusters[assign[i]];
    cl.ids.push(i);
    const col = points[i].color || th.accent;
    colorCount.set(col, (colorCount.get(col) || 0) + 1);
  }
  for (const cl of clusters) {
    let best = null, bn = -1;
    for (const i of cl.ids) {
      const p = points[i];
      let n = 0;
      for (const j of cl.ids) if ((points[j].coll || "") === (p.coll || "")) n++;
      if (n > bn) { bn = n; best = p; }
    }
    cl.color = best ? (best.color || th.accent) : th.accent;
    cl.label = best ? (best.group || best.coll || "cluster") : "cluster";
  }

  const cols = Math.ceil(Math.sqrt(k)), rows = Math.ceil(k / cols);
  const pad = 70;
  for (let c = 0; c < k; c++) {
    const cl = clusters[c], r = Math.floor(c / cols), col = c % cols;
    cl.cx = pad + (col + 0.5) * (w - pad*2) / cols;
    cl.cy = pad + (r + 0.5) * (h - pad*2) / rows;
    cl.R = Math.min((w - pad*2)/cols, (h - pad*2)/rows) * 0.38;
    cl.expand = 0; cl.target = 0;
    cl.pts = [];
    let mx = 0;
    for (const i of cl.ids) {
      const dx = pts[i].x - cent[c].x, dy = pts[i].y - cent[c].y;
      mx = Math.max(mx, Math.hypot(dx, dy));
    }
    mx = mx || 1;
    for (const i of cl.ids) {
      const dx = pts[i].x - cent[c].x, dy = pts[i].y - cent[c].y;
      const t = _vizHash01(points[i].id, 41) * 6.2832;
      const rr = Math.sqrt(_vizHash01(points[i].id, 42)) * cl.R * 0.72;
      cl.pts.push({ i, dx: Math.cos(t) * rr + dx / mx * cl.R * 0.28,
                    dy: Math.sin(t) * rr + dy / mx * cl.R * 0.28 });
    }
  }

  let raf = 0, lastT = 0, actRev = -1, actTarget = new Set(), actLevels = new Map();
  let hover = null;
  const screen = new Float32Array(N * 2);
  function frame(ts) {
    if (canvas._vizRaf !== raf) return;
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

    for (const cl of clusters) {
      cl.expand += (cl.target - cl.expand) * Math.min(1, dt / 180);
      const R = cl.R * (1 + cl.expand * 0.55);
      ctx.beginPath(); ctx.arc(cl.cx, cl.cy, R, 0, 6.2832);
      ctx.fillStyle = _rgba(cl.color, 0.08 + 0.06 * cl.expand);
      ctx.fill();
      ctx.strokeStyle = _rgba(cl.color, 0.35 + 0.25 * cl.expand);
      ctx.lineWidth = 1.2; ctx.stroke();
      for (const p of cl.pts) {
        const px = cl.cx + p.dx * (1 + cl.expand * 0.8);
        const py = cl.cy + p.dy * (1 + cl.expand * 0.8);
        screen[p.i * 2] = px; screen[p.i * 2 + 1] = py;
        const lv = actLevels.get(p.i) || 0;
        if (lv > 0.02) {
          ctx.globalCompositeOperation = "lighter";
          ctx.fillStyle = points[p.i].color || th.accent;
          ctx.globalAlpha = 0.9 * lv;
          ctx.beginPath(); ctx.arc(px, py, 4 + 3 * lv, 0, 6.2832); ctx.fill();
          ctx.globalCompositeOperation = "source-over";
          ctx.globalAlpha = 1;
        } else {
          ctx.fillStyle = _desat(points[p.i].color || th.accent, 0.82);
          ctx.globalAlpha = 0.38;
          ctx.beginPath(); ctx.arc(px, py, 1.6, 0, 6.2832); ctx.fill();
          ctx.globalAlpha = 1;
        }
      }
      ctx.fillStyle = th.text2;
      ctx.font = "11px system-ui, sans-serif";
      ctx.textAlign = "center";
      const lab = cl.label + " · " + cl.ids.length;
      ctx.fillText(lab.length > 28 ? lab.slice(0, 27) + "…" : lab, cl.cx, cl.cy + cl.R + 16);
    }
    canvas._vizBeat = performance.now();
    raf = _vizNext(canvas, frame);
    canvas._vizRaf = raf;
  }

  canvas.onclick = (e) => {
    const r = canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    let hitPt = null;
    for (let i = 0; i < N; i++) {
      if (Math.hypot(screen[i*2]-mx, screen[i*2+1]-my) < 7) { hitPt = i; break; }
    }
    if (hitPt != null) {
      _vizOpenPoint({ id: points[hitPt].id, coll: points[hitPt].coll, label: points[hitPt].label });
      return;
    }
    for (const cl of clusters) {
      if (Math.hypot(cl.cx-mx, cl.cy-my) <= cl.R * (1 + cl.expand*0.55)) {
        cl.target = cl.target ? 0 : 1;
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
