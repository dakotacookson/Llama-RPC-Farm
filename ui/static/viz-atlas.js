// Vector Atlas — density field, cluster bubbles and activity heat.
function renderVectorAtlas(canvasId, points, opts) {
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
  const spanX = Math.max(1e-9, maxx - minx), spanY = Math.max(1e-9, maxy - miny);
  const cols = 96, rows = 64;
  const CW = w / cols, CH = h / rows;
  const cellCount = new Uint32Array(cols * rows);
  const cellColor = new Array(cols * rows).fill(null);
  const cellActive = new Uint32Array(cols * rows);
  const cellIds = Array.from({length: cols * rows}, () => []);
  const gx = p => Math.max(0, Math.min(cols - 1, Math.floor((((+p.x || 0) - minx) / spanX) * cols)));
  const gy = p => Math.max(0, Math.min(rows - 1, Math.floor((((+p.y || 0) - miny) / spanY) * rows)));
  for (let i = 0; i < N; i++) {
    const ci = gy(points[i]) * cols + gx(points[i]);
    cellCount[ci]++;
    if (!cellColor[ci]) cellColor[ci] = points[i].color || th.accent;
    if (cellIds[ci].length < 40) cellIds[ci].push(i);
  }
  // clusters = connected occupied cells
  const seen = new Uint8Array(cols * rows), clusters = [];
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) {
    const k = r * cols + c;
    if (!cellCount[k] || seen[k]) continue;
    const q = [k], cells = []; seen[k] = 1;
    while (q.length) {
      const cur = q.pop(); cells.push(cur);
      const cr = Math.floor(cur / cols), cc = cur % cols;
      for (let dr = -1; dr <= 1; dr++) for (let dc = -1; dc <= 1; dc++) {
        const nr = cr + dr, nc = cc + dc;
        if (nr < 0 || nr >= rows || nc < 0 || nc >= cols) continue;
        const nk = nr * cols + nc;
        if (cellCount[nk] && !seen[nk]) { seen[nk] = 1; q.push(nk); }
      }
    }
    clusters.push(cells);
  }
  clusters.sort((a, b) => b.length - a.length);
  const maxCount = Math.max(1, ...cellCount);
  const bubble = [];
  for (const cells of clusters.slice(0, 30)) {
    let total = 0, ax = 0, ay = 0, color = th.accent, gkey = "";
    const counts = new Map();
    for (const k of cells) {
      total += cellCount[k];
      ax += ((k % cols) + 0.5) * CW; ay += (Math.floor(k / cols) + 0.5) * CH;
      if (!color && cellColor[k]) color = cellColor[k];
      const p = points[cellIds[k][0]];
      if (p) { const key = p.group || p.coll || ""; counts.set(key, (counts.get(key)||0)+1); }
    }
    let bn = 0; for (const [k,n] of counts) if (n>bn) { bn=n; gkey=k; }
    const rad = Math.sqrt(total / Math.PI) * CW * 2.2;
    bubble.push({ x: ax / cells.length, y: ay / cells.length, r: Math.max(14, rad), total, color, label: (gkey || "cluster") + " · " + total });
  }

  let zoom = 1, panX = 0, panY = 0, drag = null;
  let raf = 0, lastT = 0, actRev = -1, actTarget = new Set(), actLevels = new Map();
  const off = document.createElement("canvas"); off.width = cols; off.height = rows;
  const octx = off.getContext("2d");
  const img = octx.createImageData(cols, rows);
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
    cellActive.fill(0);
    for (const [i, lv] of actLevels) {
      const ci = gy(points[i]) * cols + gx(points[i]);
      cellActive[ci] += lv;
    }

    ctx.clearRect(0, 0, w, h);
    const bg = ctx.createRadialGradient(w/2, h/2, 0, w/2, h/2, Math.max(w,h)/1.05);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);

    // base density image
    const data = img.data;
    for (let k = 0; k < cols * rows; k++) {
      const n = cellCount[k];
      const o = k * 4;
      if (!n) { data[o+3] = 0; continue; }
      const c = cellColor[k] || th.accent;
      const rgb = _rgb(c);
      data[o] = rgb[0]; data[o+1] = rgb[1]; data[o+2] = rgb[2];
      data[o+3] = Math.min(210, 30 + 200 * Math.sqrt(n / maxCount));
    }
    octx.putImageData(img, 0, 0);

    ctx.save();
    ctx.translate(w/2 + panX, h/2 + panY);
    ctx.scale(zoom, zoom);
    ctx.translate(-w/2, -h/2);
    ctx.imageSmoothingEnabled = true;
    ctx.globalAlpha = 0.75;
    ctx.drawImage(off, 0, 0, cols, rows, 0, 0, w, h);
    ctx.globalAlpha = 1;
    // cluster bubbles/labels
    for (const b of bubble) {
      const bx = (b.x - w/2) * zoom + w/2 + panX;
      const by = (b.y - h/2) * zoom + h/2 + panY;
      ctx.strokeStyle = _rgba(b.color, 0.35);
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.arc(bx, by, b.r * zoom, 0, 6.2832); ctx.stroke();
      if (b.r * zoom > 22) {
        ctx.font = "600 10px system-ui, sans-serif";
        ctx.fillStyle = _rgba(b.color, 0.95);
        ctx.textAlign = "center";
        ctx.fillText(b.label, bx, by - b.r * zoom - 5);
      }
    }
    // activity heat
    for (let k = 0; k < cols * rows; k++) {
      if (cellActive[k] <= 0.02) continue;
      const x = (k % cols) * CW, y = Math.floor(k / cols) * CH;
      ctx.globalCompositeOperation = "lighter";
      ctx.fillStyle = cellColor[k] || th.accent;
      ctx.globalAlpha = Math.min(0.8, cellActive[k] * 0.35);
      ctx.fillRect((x - w/2) * zoom + w/2 + panX,
                   (y - h/2) * zoom + h/2 + panY,
                   CW * zoom * 0.8, CH * zoom * 0.8);
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = "source-over";
    }
    ctx.restore();
    canvas._vizBeat = performance.now();
    raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
  }

  function _rgb(c) {
    c = String(c || "").trim();
    if (c[0] === "#") {
      let h = c.slice(1);
      if (h.length === 3) h = h.split("").map(x => x + x).join("");
      const n = parseInt(h, 16);
      if (!isNaN(n)) return [(n>>16)&255,(n>>8)&255,n&255];
    }
    const m = c.match(/\d+/g);
    if (m && m.length >= 3) return [+m[0],+m[1],+m[2]];
    return [128,128,128];
  }
  canvas.onwheel = (e) => { e.preventDefault(); zoom = Math.max(0.4, Math.min(12, zoom * Math.exp(-e.deltaY * 0.0012))); };
  canvas.onmousedown = (e) => { drag = { x: e.clientX, y: e.clientY, px: panX, py: panY }; canvas.style.cursor = "grabbing"; };
  window.addEventListener("mouseup", () => { drag = null; canvas.style.cursor = "grab"; });
  canvas.onmousemove = (e) => { if (!drag) return; panX = drag.px + e.clientX - drag.x; panY = drag.py + e.clientY - drag.y; };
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
