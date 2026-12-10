// CodeCity-style visualizer — districts are collections/scopes, buildings are
// semantic groups/clusters, footprint+height encode member count.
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

  const districtsMap = new Map();
  for (let i = 0; i < N; i++) {
    const p = points[i];
    const k = String(p.coll || "memory");
    let d = districtsMap.get(k);
    if (!d) { d = { key: k, color: p.color || th.accent, ids: [], buildings: [] }; districtsMap.set(k, d); }
    d.ids.push(i);
  }

  function kmeans2(ids, k) {
    const pts = ids.map(i => [ +points[i].x || 0, +points[i].y || 0 ]);
    const cent = [];
    for (let c = 0; c < k; c++) cent.push(pts[Math.floor(c * ids.length / k)].slice());
    const assign = new Array(ids.length).fill(0);
    for (let it = 0; it < 10; it++) {
      for (let i = 0; i < pts.length; i++) {
        let bi = 0, bd = Infinity;
        for (let c = 0; c < k; c++) {
          const dx = pts[i][0]-cent[c][0], dy = pts[i][1]-cent[c][1];
          const dd = dx*dx+dy*dy;
          if (dd < bd) { bd = dd; bi = c; }
        }
        assign[i] = bi;
      }
      const sums = Array.from({length:k}, () => [0,0,0]);
      for (let i = 0; i < pts.length; i++) {
        const c = assign[i]; sums[c][0]+=pts[i][0]; sums[c][1]+=pts[i][1]; sums[c][2]++;
      }
      for (let c = 0; c < k; c++) if (sums[c][2]) cent[c] = [sums[c][0]/sums[c][2], sums[c][1]/sums[c][2]];
    }
    const groups = Array.from({length:k}, () => []);
    for (let i = 0; i < ids.length; i++) groups[assign[i]].push(ids[i]);
    return groups.filter(g => g.length);
  }

  for (const d of districtsMap.values()) {
    const grouped = new Map();
    const withGroup = d.ids.filter(i => String(points[i].group || "").trim());
    if (withGroup.length === d.ids.length) {
      for (const i of d.ids) {
        const g = String(points[i].group);
        if (!grouped.has(g)) grouped.set(g, []);
        grouped.get(g).push(i);
      }
    } else if (d.ids.length <= 50) {
      d.ids.forEach(i => grouped.set(String(i), [i]));
    } else {
      const k = Math.max(8, Math.min(48, Math.round(Math.sqrt(d.ids.length) * 0.8)));
      kmeans2(d.ids, k).forEach(g => grouped.set("b" + grouped.size, g));
    }
    d.buildings = Array.from(grouped.values()).map(ids => {
      let sx = 0, sy = 0;
      for (const i of ids) { sx += +points[i].x || 0; sy += +points[i].y || 0; }
      return { ids, x: sx / ids.length, y: sy / ids.length, n: ids.length };
    });
  }

  const districts = Array.from(districtsMap.values()).sort((a,b) => b.ids.length - a.ids.length);
  const DN = districts.length;
  const dcols = Math.ceil(Math.sqrt(DN)), drows = Math.ceil(DN / dcols);
  let maxBCols = 1, maxBRows = 1;
  for (const d of districts) {
    d.bc = Math.max(1, Math.ceil(Math.sqrt(d.buildings.length)));
    d.br = Math.ceil(d.buildings.length / d.bc);
    maxBCols = Math.max(maxBCols, d.bc);
    maxBRows = Math.max(maxBRows, d.br);
  }
  const gap = 26;
  const cellW = Math.max(110, maxBCols * 24 + 36);
  const cellH = Math.max(110, maxBRows * 24 + 36);
  const worldW = dcols * cellW + (dcols - 1) * gap;
  const worldH = drows * cellH + (drows - 1) * gap;

  districts.forEach((d, di) => {
    const dc = di % dcols, dr = Math.floor(di / dcols);
    d.x = dc * (cellW + gap);
    d.y = dr * (cellH + gap);
    d.w = cellW; d.h = cellH;
    const stepX = d.bc > 1 ? (cellW - 42) / (d.bc - 1) : 0;
    const stepY = d.br > 1 ? (cellH - 42) / (d.br - 1) : 0;
    d.buildings.forEach((b, bi) => {
      const c = bi % d.bc, r = Math.floor(bi / d.bc);
      b.x = d.x + cellW/2 + (c - (d.bc-1)/2) * stepX;
      b.y = d.y + cellH/2 + (r - (d.br-1)/2) * stepY;
      b.foot = Math.max(4, Math.min(12, 4 + Math.sqrt(b.n) * 1.5));
      b.h = 5 + Math.log2(b.n + 1) * 5;
    });
  });

  let zoom = 1, panX = 0, panY = 0, drag = null;
  const baseScale = Math.min((w - 70) / worldW, (h - 70) / worldH);
  const screen = new Map();
  const iso = (x, y, z) => [ (x - y) * 0.866, (x + y) * 0.5 - z ];
  const S = (x, y, z) => {
    const [px, py] = iso(x, y, z);
    return [w/2 + panX + (px - (worldW - worldH) * 0.433) * baseScale * zoom,
            h/2 + panY + (py - (worldW + worldH) * 0.25) * baseScale * zoom];
  };

  let raf = 0, lastT = 0, actRev = -1, actTarget = new Set(), actLevels = new Map();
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
    for (let i = 0; i < 480; i++) {
      ctx.fillRect(((i*97+13)%1000)/1000*w, ((i*57+71)%1000)/1000*h, 1, 1);
    }

    // district plates
    for (const d of districts) {
      const [x, y] = S(d.x, d.y, 0);
      const dw = d.w * baseScale * zoom, dh = d.h * baseScale * zoom;
      ctx.fillStyle = _rgba(d.color, 0.05);
      ctx.strokeStyle = _rgba(d.color, 0.22);
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.rect(x, y, dw, dh); ctx.fill(); ctx.stroke();
    }

    // buildings sorted back-to-front
    const all = [];
    for (const d of districts) for (const b of d.buildings) all.push([d, b]);
    all.sort((a, b) => (a[1].x + a[1].y) - (b[1].x + b[1].y));
    screen.clear();
    for (const [d, b] of all) {
      let lv = 0, cnt = 0;
      for (const i of b.ids) { const l = actLevels.get(i) || 0; lv += l; if (l > 0.02) cnt++; }
      lv = b.n ? lv / b.n : 0;
      const hh = b.h + (cnt ? 2 + 2 * lv : 0);
      const fw = b.foot, fd = b.foot;
      const c000 = S(b.x - fw/2, b.y - fd/2, 0), c100 = S(b.x + fw/2, b.y - fd/2, 0);
      const c110 = S(b.x + fw/2, b.y + fd/2, 0), c010 = S(b.x - fw/2, b.y + fd/2, 0);
      const t000 = S(b.x - fw/2, b.y - fd/2, hh), t100 = S(b.x + fw/2, b.y - fd/2, hh);
      const t110 = S(b.x + fw/2, b.y + fd/2, hh), t010 = S(b.x - fw/2, b.y + fd/2, hh);
      const color = d.color;
      const act = cnt > 0;
      ctx.globalAlpha = act ? 0.92 : 0.72;
      ctx.fillStyle = _desat(color, act ? 0.25 : 0.72);
      // shadow
      ctx.globalAlpha = 0.20;
      ctx.fillStyle = "#000";
      ctx.beginPath(); ctx.moveTo(...c000); ctx.lineTo(...c100); ctx.lineTo(...c110); ctx.lineTo(...c010); ctx.closePath(); ctx.fill();
      ctx.globalAlpha = act ? 0.92 : 0.72;
      // left + right faces
      ctx.fillStyle = _desat(color, act ? 0.35 : 0.82);
      ctx.beginPath(); ctx.moveTo(...c000); ctx.lineTo(...c010); ctx.lineTo(...t010); ctx.lineTo(...t000); ctx.closePath(); ctx.fill();
      ctx.fillStyle = _desat(color, act ? 0.55 : 0.9);
      ctx.beginPath(); ctx.moveTo(...c010); ctx.lineTo(...c110); ctx.lineTo(...t110); ctx.lineTo(...t010); ctx.closePath(); ctx.fill();
      // roof
      ctx.fillStyle = act ? color : _desat(color, 0.78);
      ctx.beginPath(); ctx.moveTo(...t000); ctx.lineTo(...t100); ctx.lineTo(...t110); ctx.lineTo(...t010); ctx.closePath(); ctx.fill();
      if (act) {
        ctx.globalCompositeOperation = "lighter";
        ctx.globalAlpha = 0.24 * lv;
        ctx.fillStyle = color;
        ctx.beginPath(); ctx.moveTo(...t000); ctx.lineTo(...t100); ctx.lineTo(...t110); ctx.lineTo(...t010); ctx.closePath(); ctx.fill();
        ctx.globalCompositeOperation = "source-over";
      }
      const [sx, sy] = S(b.x, b.y, hh);
      screen.set(b.ids[0], [sx, sy, b]);
      ctx.globalAlpha = 1;
    }
    canvas._vizBeat = performance.now();
    raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
  }

  canvas.onwheel = (e) => { e.preventDefault(); zoom = Math.max(0.18, Math.min(25, zoom * Math.exp(-e.deltaY * 0.0012))); };
  canvas.onmousedown = (e) => { drag = { x: e.clientX, y: e.clientY, px: panX, py: panY }; canvas.style.cursor = "grabbing"; };
  window.addEventListener("mouseup", () => { drag = null; canvas.style.cursor = "grab"; });
  canvas.onmousemove = (e) => { if (!drag) return; panX = drag.px + e.clientX - drag.x; panY = drag.py + e.clientY - drag.y; };
  canvas.onclick = (e) => {
    const r = canvas.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 16;
    for (const [i, [x, y]] of screen) {
      const dd = Math.hypot(x - mx, y - my);
      if (dd < bd) { bd = dd; best = i; }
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
