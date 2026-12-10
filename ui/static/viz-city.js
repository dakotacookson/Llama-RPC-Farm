// City visualizer — top-down street graph: intersections, roads, activity.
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

  let minx = Infinity, maxx = -Infinity, miny = Infinity, maxy = -Infinity;
  for (const p of points) {
    minx = Math.min(minx, +p.x || 0); maxx = Math.max(maxx, +p.x || 0);
    miny = Math.min(miny, +p.y || 0); maxy = Math.max(maxy, +p.y || 0);
  }
  const span = Math.max(1e-9, maxx - minx, maxy - miny);
  const nodes = points.map(p => ({
    x: (((+p.x || 0) - (minx + maxx)/2) / span) * 100,
    y: (((+p.y || 0) - (miny + maxy)/2) / span) * 100,
  }));
  const edgeIndex = new Map();
  for (let i = 0; i < N; i++) edgeIndex.set(String(points[i].id), i);
  const edges = [];
  for (const [a, b] of (opts.edges || [])) {
    const ia = edgeIndex.get(String(a)), ib = edgeIndex.get(String(b));
    if (ia !== undefined && ib !== undefined && ia !== ib) edges.push([ia, ib]);
  }

  let zoom = 1, panX = 0, panY = 0, drag = null;
  const baseScale = Math.min(w, h) * 0.55 / 100;
  const screen = new Float32Array(N * 2);
  let raf = 0, lastT = 0, actRev = -1, actTarget = new Set(), actLevels = new Map();
  const S = (x, y) => [w/2 + panX + x * baseScale * zoom,
                       h/2 + panY + y * baseScale * zoom];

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
    const bg = ctx.createRadialGradient(w/2, h/2, 0, w/2, h/2, Math.max(w,h)/1.05);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);
    // asphalt grain
    ctx.fillStyle = _rgba(th.text2, 0.035);
    for (let i = 0; i < 500; i++) {
      ctx.fillRect(((i*97+13)%1000)/1000*w, ((i*57+71)%1000)/1000*h, 1, 1);
    }

    for (let i = 0; i < N; i++) {
      const [x, y] = S(nodes[i].x, nodes[i].y);
      screen[i*2] = x; screen[i*2+1] = y;
    }

    // roads: case + surface, active road glows
    const s = baseScale * zoom;
    for (const [a, b] of edges) {
      const x1 = screen[a*2], y1 = screen[a*2+1], x2 = screen[b*2], y2 = screen[b*2+1];
      const lv = Math.min(actLevels.get(a) || 0, actLevels.get(b) || 0);
      ctx.strokeStyle = "rgba(0,0,0,0.45)";
      ctx.lineWidth = Math.max(2.5, 5 * s);
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
      ctx.strokeStyle = lv > 0.02
        ? _rgba(points[a].color || th.accent, 0.55 + 0.35 * lv)
        : _rgba(th.text2, 0.16);
      ctx.lineWidth = Math.max(1, 2.1 * s);
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
      if (lv > 0.02) {
        ctx.globalCompositeOperation = "lighter";
        ctx.strokeStyle = _rgba(points[a].color || th.accent, 0.22 * lv);
        ctx.lineWidth = Math.max(3, 8 * s);
        ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
        ctx.globalCompositeOperation = "source-over";
      }
    }

    // intersections
    for (let i = 0; i < N; i++) {
      const x = screen[i*2], y = screen[i*2+1];
      const lv = actLevels.get(i) || 0;
      const color = points[i].color || th.accent;
      const r = Math.max(2.2, 3.2 * s);
      ctx.fillStyle = lv > 0.02 ? color : _desat(color, 0.82);
      ctx.globalAlpha = lv > 0.02 ? 0.95 : 0.55;
      ctx.beginPath(); ctx.arc(x, y, r, 0, 6.2832); ctx.fill();
      ctx.strokeStyle = _rgba(th.bg, 0.7);
      ctx.lineWidth = Math.max(0.6, 1 * s);
      ctx.beginPath(); ctx.arc(x, y, r + 0.8, 0, 6.2832); ctx.stroke();
      ctx.globalAlpha = 1;
      if (lv > 0.02) {
        ctx.globalCompositeOperation = "lighter";
        ctx.fillStyle = color;
        ctx.globalAlpha = 0.30 * lv;
        ctx.beginPath(); ctx.arc(x, y, r * (2.2 + lv), 0, 6.2832); ctx.fill();
        ctx.globalCompositeOperation = "source-over";
        ctx.globalAlpha = 1;
      }
    }
    canvas._vizBeat = performance.now();
    raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
  }

  canvas.onwheel = (e) => { e.preventDefault(); zoom = Math.max(0.15, Math.min(30, zoom * Math.exp(-e.deltaY * 0.0012))); };
  canvas.onmousedown = (e) => { drag = { x: e.clientX, y: e.clientY, px: panX, py: panY }; canvas.style.cursor = "grabbing"; };
  window.addEventListener("mouseup", () => { drag = null; canvas.style.cursor = "grab"; });
  canvas.onmousemove = (e) => { if (!drag) return; panX = drag.px + e.clientX - drag.x; panY = drag.py + e.clientY - drag.y; };
  canvas.onclick = (e) => {
    const r = canvas.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 11;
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
