// City visualizer — districts, buildings, roads and activity, with pan/zoom.
function renderCity(canvasId, points, opts) {
  opts = opts || {};
  const canvas = document.getElementById(canvasId);
  if (!canvas || !points.length) return;
  if (canvas._vizRaf) { cancelAnimationFrame(canvas._vizRaf); canvas._vizRaf = 0; }
  if (canvas._vizWatch) { clearInterval(canvas._vizWatch); canvas._vizWatch = null; }
  const N = points.length;
  const GEN = (canvas._vizGen || 0) + 1; canvas._vizGen = GEN;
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

  // Normalize world positions and build districts.
  let minx = Infinity, maxx = -Infinity, miny = Infinity, maxy = -Infinity;
  for (const p of points) {
    minx = Math.min(minx, +p.x || 0); maxx = Math.max(maxx, +p.x || 0);
    miny = Math.min(miny, +p.y || 0); maxy = Math.max(maxy, +p.y || 0);
  }
  const span = Math.max(1e-9, maxx - minx, maxy - miny);
  const wx = p => (((+p.x || 0) - (minx + maxx) / 2) / span) * 100;
  const wy = p => (((+p.y || 0) - (miny + maxy) / 2) / span) * 100;

  const districts = new Map();
  const edgeList = [];
  const edgeIndex = new Map();
  for (let i = 0; i < N; i++) edgeIndex.set(String(points[i].id), i);
  for (const [a, b] of (opts.edges || [])) {
    const ia = edgeIndex.get(String(a)), ib = edgeIndex.get(String(b));
    if (ia !== undefined && ib !== undefined && ia !== ib) edgeList.push([ia, ib]);
  }
  for (let i = 0; i < N; i++) {
    const p = points[i];
    const k = String(p.group || p.coll || "memory");
    let d = districts.get(k);
    if (!d) { d = { key: k, color: p.color || th.accent, ids: [] }; districts.set(k, d); }
    d.ids.push(i);
  }
  for (const d of districts.values()) {
    d.cx = 0; d.cy = 0;
    for (const i of d.ids) { d.cx += wx(points[i]); d.cy += wy(points[i]); }
    d.cx /= d.ids.length; d.cy /= d.ids.length;
  }

  const buildings = points.map((p, i) => {
    const h = 3 + _vizHash01(p.id, 61) * 10;
    return { i, x: wx(p), y: wy(p), h, w: 1.7, d: 1.7 };
  });
  const iso = (x, y, z) => [ (x - y) * 0.866, (x + y) * 0.5 - z ];

  let zoom = 1, panX = 0, panY = 0, drag = null;
  let raf = 0, lastT = 0, actRev = -1, actTarget = new Set(), actLevels = new Map();
  const screen = new Float32Array(N * 2);
  const baseScale = Math.min(w, h) * 0.52 / 100;
  function project(x, y, z) {
    const [px, py] = iso(x, y, z);
    return [w/2 + panX + px * baseScale * zoom,
            h/2 + panY + py * baseScale * zoom];
  }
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
    const bg = ctx.createLinearGradient(0, 0, 0, h);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);

    // district plates + labels
    for (const d of districts.values()) {
      let r = 8;
      for (const i of d.ids) r = Math.max(r, Math.hypot(wx(points[i]) - d.cx, wy(points[i]) - d.cy));
      const [cx, cy] = project(d.cx, d.cy, 0);
      ctx.save();
      ctx.translate(cx, cy);
      ctx.scale(1.9 * baseScale * zoom, 0.95 * baseScale * zoom);
      ctx.beginPath(); ctx.arc(0, 0, r + 4, 0, 6.2832);
      ctx.fillStyle = _rgba(d.color, 0.07);
      ctx.fill();
      ctx.strokeStyle = _rgba(d.color, 0.25); ctx.lineWidth = 1 / (baseScale * zoom); ctx.stroke();
      ctx.restore();
      ctx.font = "600 11px system-ui, sans-serif";
      ctx.fillStyle = _rgba(d.color, 0.9);
      ctx.textAlign = "center";
      ctx.fillText(d.key + " · " + d.ids.length, cx, cy + 18);
    }

    // roads
    ctx.strokeStyle = _rgba(th.text2, 0.10);
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (const [a, b] of edgeList) {
      const [x1, y1] = project(buildings[a].x, buildings[a].y, 0);
      const [x2, y2] = project(buildings[b].x, buildings[b].y, 0);
      ctx.moveTo(x1, y1); ctx.lineTo(x2, y2);
    }
    ctx.stroke();

    // buildings: draw far-to-near
    const order = buildings.slice().sort((a, b) => (a.x + a.y) - (b.x + b.y));
    for (const b of order) {
      const p = points[b.i];
      const lv = actLevels.get(b.i) || 0;
      const hh = b.h * (1 + lv * 0.8);
      const [bx, by] = project(b.x, b.y, 0);
      const [tx, ty] = project(b.x, b.y, hh);
      const s = baseScale * zoom;
      const bw = Math.max(1.5, b.w * s * 0.9);
      const color = p.color || th.accent;
      const body = _desat(color, lv > 0.02 ? 0.25 : 0.8);
      ctx.globalAlpha = lv > 0.02 ? 0.85 : 0.55;
      ctx.fillStyle = body;
      ctx.fillRect(bx - bw / 2, ty, bw, Math.max(2, by - ty));
      // roof
      ctx.globalAlpha = lv > 0.02 ? 0.95 : 0.6;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.moveTo(bx, ty - bw * 0.35);
      ctx.lineTo(bx + bw * 0.7, ty);
      ctx.lineTo(bx, ty + bw * 0.35);
      ctx.lineTo(bx - bw * 0.7, ty);
      ctx.closePath(); ctx.fill();
      if (lv > 0.02) {
        ctx.globalCompositeOperation = "lighter";
        ctx.globalAlpha = 0.35 * lv;
        ctx.beginPath(); ctx.arc(bx, ty, bw * (1.2 + lv), 0, 6.2832); ctx.fill();
        ctx.globalCompositeOperation = "source-over";
      }
      screen[b.i*2] = bx; screen[b.i*2+1] = ty;
      ctx.globalAlpha = 1;
    }
    canvas._vizBeat = performance.now();
    raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
  }

  canvas.onwheel = (e) => { e.preventDefault(); zoom = Math.max(0.15, Math.min(25, zoom * Math.exp(-e.deltaY * 0.0012))); };
  canvas.onmousedown = (e) => { drag = { x: e.clientX, y: e.clientY, px: panX, py: panY }; canvas.style.cursor = "grabbing"; };
  const endDrag = () => { drag = null; canvas.style.cursor = "grab"; };
  window.addEventListener("mouseup", endDrag);
  canvas.onmousemove = (e) => { if (!drag) return; panX = drag.px + e.clientX - drag.x; panY = drag.py + e.clientY - drag.y; };
  canvas.onclick = (e) => {
    const r = canvas.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 12;
    for (let i = 0; i < N; i++) {
      const d = Math.hypot(screen[i*2]-mx, screen[i*2+1]-my);
      if (d < bd) { bd = d; best = i; }
    }
    if (best != null) _vizOpenPoint({ id: points[best].id, coll: points[best].coll, label: points[best].label });
  };
  canvas.style.cursor = "grab";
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
