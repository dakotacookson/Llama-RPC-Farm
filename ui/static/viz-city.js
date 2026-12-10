// City visualizer — top-down circuit-board grid with districts, traces and activity.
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

  // Pack districts into a board grid, then points into local grids.
  const groups = new Map();
  for (let i = 0; i < N; i++) {
    const p = points[i];
    const k = String(p.group || p.coll || "memory");
    let g = groups.get(k);
    if (!g) { g = { key: k, color: p.color || th.accent, ids: [] }; groups.set(k, g); }
    g.ids.push(i);
  }
  const districts = Array.from(groups.values()).sort((a, b) => b.ids.length - a.ids.length);
  const DN = districts.length;
  const dcols = Math.ceil(Math.sqrt(DN)), drows = Math.ceil(DN / dcols);
  const gap = 34;
  let cellW = 150, cellH = 150;
  for (const d of districts) {
    const n = d.ids.length;
    const lc = Math.max(1, Math.ceil(Math.sqrt(n)));
    d.lc = lc; d.lr = Math.ceil(n / lc);
    d.w = Math.max(70, d.lc * 14 + 24);
    d.h = Math.max(55, d.lr * 14 + 30);
    cellW = Math.max(cellW, d.w + 24);
    cellH = Math.max(cellH, d.h + 24);
  }
  const worldW = dcols * cellW + (dcols - 1) * gap;
  const worldH = drows * cellH + (drows - 1) * gap;
  const nodes = new Array(N);
  districts.forEach((d, di) => {
    const dc = di % dcols, dr = Math.floor(di / dcols);
    d.x = dc * (cellW + gap);
    d.y = dr * (cellH + gap);
    d.cx = d.x + cellW / 2; d.cy = d.y + cellH / 2;
    const lc = d.lc, lr = d.lr;
    const padx = 16, pady = 22;
    const stepX = lc > 1 ? (Math.min(d.w - padx * 2, 120) / (lc - 1)) : 0;
    const stepY = lr > 1 ? (Math.min(d.h - pady * 2, 120) / (lr - 1)) : 0;
    d.ids.forEach((i, n) => {
      const c = n % lc, r = Math.floor(n / lc);
      const px = d.x + padx + c * stepX + (lc === 1 ? (d.w - padx*2)/2 : 0);
      const py = d.y + pady + r * stepY + (lr === 1 ? (d.h - pady*2)/2 : 0);
      nodes[i] = { x: px, y: py };
    });
  });

  // Edges in this point set.
  const edgeIndex = new Map();
  for (let i = 0; i < N; i++) edgeIndex.set(String(points[i].id), i);
  const edges = [];
  for (const [a, b] of (opts.edges || [])) {
    const ia = edgeIndex.get(String(a)), ib = edgeIndex.get(String(b));
    if (ia !== undefined && ib !== undefined && ia !== ib) edges.push([ia, ib]);
  }

  let zoom = 1, panX = 0, panY = 0, drag = null;
  const baseScale = Math.min((w - 70) / worldW, (h - 70) / worldH);
  const screen = new Float32Array(N * 2);
  let raf = 0, lastT = 0, actRev = -1, actTarget = new Set(), actLevels = new Map();
  const S = (x, y) => [w/2 + panX + (x - worldW/2) * baseScale * zoom,
                       h/2 + panY + (y - worldH/2) * baseScale * zoom];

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
    for (let i = 0; i < 420; i++) {
      const x = ((i * 97 + 13) % 1000) / 1000 * w;
      const y = ((i * 57 + 71) % 1000) / 1000 * h;
      ctx.fillRect(x, y, 1, 1);
    }

    // city blocks / sidewalks
    for (const d of districts) {
      const [x, y] = S(d.x, d.y);
      const dw = d.w * baseScale * zoom, dh = d.h * baseScale * zoom;
      ctx.fillStyle = _rgba(th.surface, 0.55);
      ctx.strokeStyle = _rgba(th.text2, 0.30);
      ctx.lineWidth = Math.max(1, 2 * baseScale * zoom);
      roundRect(ctx, x, y, dw, dh, 3); ctx.fill(); ctx.stroke();
      ctx.fillStyle = _rgba(d.color, 0.035);
      roundRect(ctx, x, y, dw, dh, 3); ctx.fill();
    }

    // lane markings in the street gaps
    ctx.save();
    ctx.strokeStyle = _rgba("#f2c94c", 0.28);
    ctx.lineWidth = Math.max(1, 1.3 * baseScale * zoom);
    ctx.setLineDash([10, 12]);
    for (let c = 0; c < dcols - 1; c++) {
      const gx = c * (cellW + gap) + cellW + gap / 2;
      const [x1, y1] = S(gx, -gap), [x2, y2] = S(gx, worldH + gap);
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    }
    for (let r = 0; r < drows - 1; r++) {
      const gy = r * (cellH + gap) + cellH + gap / 2;
      const [x1, y1] = S(-gap, gy), [x2, y2] = S(worldW + gap, gy);
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    }
    ctx.restore();

    // buildings (top-down footprints)
    const bs = Math.max(3, 7 * baseScale * zoom);
    for (let i = 0; i < N; i++) {
      const [x, y] = S(nodes[i].x, nodes[i].y);
      screen[i*2] = x; screen[i*2+1] = y;
      const lv = actLevels.get(i) || 0;
      const color = points[i].color || th.accent;
      const rot = (_vizHash01(points[i].id, 71) - 0.5) * 0.35;
      ctx.save();
      ctx.translate(x, y); ctx.rotate(rot);
      // shadow
      ctx.fillStyle = "rgba(0,0,0,0.35)";
      ctx.fillRect(-bs/2 + bs*0.22, -bs/2 + bs*0.22, bs, bs);
      // roof
      ctx.fillStyle = lv > 0.02 ? color : _desat(color, 0.82);
      ctx.globalAlpha = lv > 0.02 ? 0.95 : 0.72;
      ctx.fillRect(-bs/2, -bs/2, bs, bs);
      ctx.globalAlpha = 1;
      // roof edge / AC unit
      ctx.strokeStyle = _rgba(th.bg, 0.55);
      ctx.lineWidth = Math.max(0.5, bs * 0.08);
      ctx.strokeRect(-bs/2, -bs/2, bs, bs);
      ctx.fillStyle = _rgba(th.surface, 0.5);
      ctx.fillRect(-bs*0.18, -bs*0.18, bs*0.36, bs*0.36);
      if (lv > 0.02) {
        ctx.globalCompositeOperation = "lighter";
        ctx.fillStyle = color;
        ctx.globalAlpha = 0.22 * lv;
        ctx.beginPath(); ctx.arc(0, 0, bs * (1.1 + lv), 0, 6.2832); ctx.fill();
        ctx.globalCompositeOperation = "source-over";
        ctx.globalAlpha = 1;
      }
      ctx.restore();
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
    canvas._vizBeat = performance.now();
    raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
  }

  function roundRect(c, x, y, ww, hh, r) {
    c.beginPath();
    c.moveTo(x + r, y);
    c.arcTo(x + ww, y, x + ww, y + hh, r);
    c.arcTo(x + ww, y + hh, x, y + hh, r);
    c.arcTo(x, y + hh, x, y, r);
    c.arcTo(x, y, x + ww, y, r);
    c.closePath();
  }

  canvas.onwheel = (e) => { e.preventDefault(); zoom = Math.max(0.2, Math.min(30, zoom * Math.exp(-e.deltaY * 0.0012))); };
  canvas.onmousedown = (e) => { drag = { x: e.clientX, y: e.clientY, px: panX, py: panY }; canvas.style.cursor = "grabbing"; };
  window.addEventListener("mouseup", () => { drag = null; canvas.style.cursor = "grab"; });
  canvas.onmousemove = (e) => { if (!drag) return; panX = drag.px + e.clientX - drag.x; panY = drag.py + e.clientY - drag.y; };
  canvas.onclick = (e) => {
    const r = canvas.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 10;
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
