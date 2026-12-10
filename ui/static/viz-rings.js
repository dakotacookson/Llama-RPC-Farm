// Ordered Rings visualizer: groups on concentric rings, pan + zoom.
function renderRings(canvasId, points, opts) {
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

  const groups = new Map();
  for (let i = 0; i < N; i++) {
    const p = points[i];
    const k = String(p.group || p.coll || "memory");
    let g = groups.get(k);
    if (!g) { g = { key: k, color: p.color || th.accent, ids: [] }; groups.set(k, g); }
    g.ids.push(i);
  }
  const rings = Array.from(groups.values()).sort((a,b) => b.ids.length - a.ids.length);
  let maxR = 40;
  let cursor = 70;
  for (const ring of rings) {
    const rows = Math.max(1, Math.ceil(ring.ids.length / 180));
    ring.inner = cursor;
    ring.rows = rows;
    ring.outer = cursor + (rows - 1) * 14;
    ring.r = ring.outer + 24;
    maxR = Math.max(maxR, ring.outer + 24);
    ring.pts = [];
    for (let n = 0; n < ring.ids.length; n++) {
      const row = Math.floor(n / 180);
      const inRow = Math.min(180, ring.ids.length - row * 180);
      const idx = n % 180;
      const a = (idx / Math.max(1, inRow)) * Math.PI * 2 + row * 0.28;
      const r = cursor + row * 14 + (_vizHash01(points[ring.ids[n]].id, 51) - 0.5) * 5;
      ring.pts.push({ i: ring.ids[n], x: Math.cos(a) * r, y: Math.sin(a) * r });
    }
    cursor += (rows - 1) * 14 + 52;
  }

  let zoom = 1, panX = 0, panY = 0, drag = null;
  let raf = 0, lastT = 0, actRev = -1, actTarget = new Set(), actLevels = new Map();
  const screen = new Float32Array(N * 2);
  const fit = Math.min(w, h) * 0.42 / Math.max(1, maxR);
  function toScreen(x, y) {
    const s = fit * zoom;
    return [w/2 + panX + x*s, h/2 + panY + y*s];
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
    const bg = ctx.createRadialGradient(w/2, h/2, 0, w/2, h/2, Math.max(w,h)/1.1);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);
    ctx.save();
    ctx.translate(w/2 + panX, h/2 + panY);
    ctx.scale(fit * zoom, fit * zoom);

    for (const ring of rings) {
      for (let row = 0; row < ring.rows; row++) {
        const r = ring.inner + row * 14;
        ctx.strokeStyle = _rgba(ring.color, 0.18 + row * 0.02);
        ctx.lineWidth = 0.7 / (fit * zoom);
        ctx.beginPath(); ctx.arc(0, 0, r, 0, Math.PI * 2); ctx.stroke();
      }
      // label at top of ring band
      const ly = -(ring.outer + 14);
      ctx.save(); ctx.scale(1 / (fit * zoom), 1 / (fit * zoom));
      ctx.font = "600 11px system-ui, sans-serif";
      ctx.fillStyle = ring.color;
      ctx.textAlign = "center";
      ctx.fillText(ring.key + " · " + ring.ids.length, 0, ly * (fit * zoom));
      ctx.restore();
    }

    for (const ring of rings) {
      for (const p of ring.pts) {
        const lv = actLevels.get(p.i) || 0;
        if (lv > 0.02) {
          ctx.globalCompositeOperation = "lighter";
          ctx.fillStyle = points[p.i].color || ring.color;
          ctx.globalAlpha = 0.95 * lv;
          ctx.beginPath(); ctx.arc(p.x, p.y, (3.5 + 3 * lv) / (fit * zoom), 0, 6.2832); ctx.fill();
          ctx.globalCompositeOperation = "source-over"; ctx.globalAlpha = 1;
        } else {
          ctx.fillStyle = _desat(points[p.i].color || ring.color, 0.86);
          ctx.globalAlpha = 0.38;
          ctx.beginPath(); ctx.arc(p.x, p.y, 1.4 / (fit * zoom), 0, 6.2832); ctx.fill();
          ctx.globalAlpha = 1;
        }
      }
    }
    ctx.restore();

    // cache screen positions for clicks
    for (const ring of rings) for (const p of ring.pts) {
      const [x, y] = toScreen(p.x, p.y);
      screen[p.i*2] = x; screen[p.i*2+1] = y;
    }
    canvas._vizBeat = performance.now();
    raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
  }

  canvas.onwheel = (e) => {
    e.preventDefault();
    zoom = Math.max(0.2, Math.min(40, zoom * Math.exp(-e.deltaY * 0.0012)));
  };
  canvas.onmousedown = (e) => { drag = { x: e.clientX, y: e.clientY, px: panX, py: panY }; canvas.style.cursor = "grabbing"; };
  const endDrag = () => { drag = null; canvas.style.cursor = "grab"; };
  window.addEventListener("mouseup", endDrag);
  canvas.onmousemove = (e) => {
    if (!drag) return;
    panX = drag.px + (e.clientX - drag.x);
    panY = drag.py + (e.clientY - drag.y);
  };
  canvas.onclick = (e) => {
    const r = canvas.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    for (let i = 0; i < N; i++) {
      if (Math.hypot(screen[i*2]-mx, screen[i*2+1]-my) < 8) {
        _vizOpenPoint({ id: points[i].id, coll: points[i].coll, label: points[i].label });
        return;
      }
    }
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
