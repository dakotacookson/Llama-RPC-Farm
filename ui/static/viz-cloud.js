// Point-cloud visualizer (loaded before app.js)

function renderCloud3D(canvasId, points, opts) {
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

  const tx = new Float32Array(CAP), ty = new Float32Array(N), tz = new Float32Array(N);
  const x0 = new Float32Array(CAP), y0 = new Float32Array(N), z0 = new Float32Array(N);
  const cx = new Float32Array(CAP), cy = new Float32Array(N), cz = new Float32Array(N);
  const col = new Array(CAP), lab = new Array(CAP);
  const idA = new Array(CAP), collA = new Array(CAP);
  const idIndex = new Map();
  for (let i = 0; i < N; i++) {
    const p = points[i];
    const _id = String(p.id != null ? p.id : i);
    idA[i] = _id;
    tx[i] = p.x; ty[i] = p.y; tz[i] = p.z;
    const u = _vizHash01(_id, 21) * 2 - 1;
    const a = _vizHash01(_id, 22) * Math.PI * 2;
    const r = 1.7 + _vizHash01(_id, 23);
    const s = Math.sqrt(1 - u * u);
    x0[i] = r * s * Math.cos(a); y0[i] = r * s * Math.sin(a); z0[i] = r * u;
    cx[i] = x0[i]; cy[i] = y0[i]; cz[i] = z0[i];
    col[i] = th.accent;
    lab[i] = p.label || "";
    collA[i] = p.coll || "";
    idIndex.set(idA[i], i);
  }
  // Server supplies semantic kNN edges from the real vectors. If old data /
  // a failed batch has no edges, fall back to same-collection spatial kNN.
  let edges = _vizMapEdges(points, opts.edges);
  if (!edges.length) {
    const CELL = 0.16, K = 2, grid = new Map();
    const gkey = (a, b, c) => a + "," + b + "," + c;
    for (let i = 0; i < N; i++) {
      const k = gkey(Math.floor(points[i].x / CELL), Math.floor(points[i].y / CELL), Math.floor(points[i].z / CELL));
      let a = grid.get(k); if (!a) { a = []; grid.set(k, a); } a.push(i);
    }
    const seen = new Set();
    for (let i = 0; i < N; i++) {
      const ix = Math.floor(points[i].x / CELL), iy = Math.floor(points[i].y / CELL), iz = Math.floor(points[i].z / CELL);
      const cand = [];
      for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
        const a = grid.get(gkey(ix + dx, iy + dy, iz + dz));
        if (a) for (const j of a) if (j !== i && (points[j].coll || "") === (points[i].coll || "")) cand.push(j);
      }
      if (cand.length > 12) cand.sort((a, b) => {
        const da = (points[a].x - points[i].x) ** 2 + (points[a].y - points[i].y) ** 2 + (points[a].z - points[i].z) ** 2;
        const db = (points[b].x - points[i].x) ** 2 + (points[b].y - points[i].y) ** 2 + (points[b].z - points[i].z) ** 2;
        return da - db;
      });
      for (let k = 0; k < Math.min(K, cand.length); k++) {
        const j = cand[k], e = i < j ? i + "-" + j : j + "-" + i;
        if (seen.has(e)) continue; seen.add(e); edges.push([i, j]);
      }
    }
  }
  const adj = _vizAdjacency(edges, N);
  _vizHideFocus();

  const sxA = new Float32Array(CAP), syA = new Float32Array(N), dA = new Float32Array(N);
  const view = (opts.keepView && canvas._vizView) ||
    { yaw: 0.6, pitch: -0.22, zoom: 1, hover: null };
  canvas._vizView = view;
  view.hover = null;
  const scale = Math.min(w, h) * 0.55;
  let auto = true, drag = null, raf = 0, lastT = 0, glow = 0;
  let suppressClick = false;
  let focusIdx = null, focusLast = null, focusAmt = 0, focusNeighbors = new Set();
  const FOCUS_ZOOM = 2.2;
  let actLevels = new Map(), actTarget = new Set(), actRev = -1;
  const t0 = performance.now();
  const entrance = (opts.entranceMs != null ? opts.entranceMs : 1400);
  const targetMs = N > 8000 ? 34 : N > 3000 ? 24 : 16;

  function frame(ts) {
    if (canvas._vizGen !== GEN) { raf = 0; mo.disconnect(); return; }
    if (!canvas.offsetParent) { raf = 0; mo.disconnect(); return; }
    canvas._vizBeat = performance.now();
    if (lastT && ts - lastT < targetMs) {
      raf = _vizNext(canvas, frame); return;
    }
    const dt = Math.min(60, ts - (lastT || ts)); lastT = ts;
    if (auto) view.yaw += dt * 0.00013;
    const elapsed = ts - t0;
    const cyaw = Math.cos(view.yaw), syaw = Math.sin(view.yaw);
    const cp = Math.cos(view.pitch), sp = Math.sin(view.pitch);
    const dist = 3.2;
    focusAmt += ((focusIdx != null ? 1 : 0) - focusAmt) * Math.min(1, (dt || 16) / 220);
    const zEff = view.zoom * (1 + (FOCUS_ZOOM - 1) * focusAmt);
    for (let i = 0; i < N; i++) {
      const delay = Math.min(800, i * (800 / Math.max(1, N)));
      const tt = Math.max(0, Math.min(1, (elapsed - delay) / entrance));
      const e = 1 - Math.pow(1 - tt, 3);
      const ax = x0[i] + (tx[i] - x0[i]) * e;
      const ay = y0[i] + (ty[i] - y0[i]) * e;
      const az = z0[i] + (tz[i] - z0[i]) * e;
      cx[i] = ax; cy[i] = ay; cz[i] = az;
      const x1 = ax * cyaw - az * syaw;
      const z1 = ax * syaw + az * cyaw;
      const y1 = ay * cp - z1 * sp;
      const z2 = ay * sp + z1 * cp;
      const persp = dist / (dist + z2 * 0.6);
      sxA[i] = w / 2 + x1 * scale * zEff * persp;
      syA[i] = h / 2 - y1 * scale * zEff * persp;
      dA[i] = z2;
    }
    // Keep the focused node centred while zoomed (fades back on exit).
    if (focusLast != null && focusAmt > 0.001) {
      const offx = (w / 2 - sxA[focusLast]) * focusAmt;
      const offy = (h / 2 - syA[focusLast]) * focusAmt;
      for (let i = 0; i < N; i++) { sxA[i] += offx; syA[i] += offy; }
      if (focusIdx == null && focusAmt < 0.02) { focusAmt = 0; focusLast = null; }
    }
    ctx.clearRect(0, 0, w, h);
    const bg = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, Math.max(w, h) / 1.1);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);
    const ep = Math.max(0, Math.min(1, (elapsed - 250) / 1200));
    let edgeStep = N > 12000 ? 8 : N > 6000 ? 6 : N > 3000 ? 4 : 1;
    // While activity is hot, halve the ambient-edge load so the pulse
    // animation keeps its frame rate as the cloud grows.
    if (glow > 0.15) edgeStep *= 2;
    if (edges.length && ep > 0) {
      ctx.strokeStyle = _rgba(th.text2, 0.09 * ep);
      ctx.lineWidth = 0.6;
      ctx.beginPath();
      for (let e = 0; e < edges.length; e += edgeStep) {
        const a = edges[e][0], b = edges[e][1];
        const dx = tx[a] - tx[b], dy = ty[a] - ty[b], dz = tz[a] - tz[b];
        if (dx * dx + dy * dy + dz * dz > 0.55 * 0.55) continue;
        ctx.moveTo(sxA[a], syA[a]); ctx.lineTo(sxA[b], syA[b]);
      }
      ctx.stroke();
    }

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
    canvas._vizDebug = { hot, glow: +glow.toFixed(3), act: actLevels.size,
                         n: N, rev: _vizRev };
    // faint additive halo only
    const idleCol = _desat(th.accent, 0.72);
    ctx.globalCompositeOperation = "lighter";
    ctx.fillStyle = idleCol;
    const breath = 0.9 + 0.1 * Math.sin(ts / 650);
    if (N <= 7000) {
      ctx.globalAlpha = 0.045 * ep * breath * (1 - 0.3 * glow);
      const gr = (N > 4000 ? 2.4 : 3.2) * breath;
      ctx.beginPath();
      for (let i = 0; i < N; i++) { ctx.moveTo(sxA[i] + gr, syA[i]); ctx.arc(sxA[i], syA[i], gr, 0, 6.2832); }
      ctx.fill();
    }
    // solid cores: normal blending keeps the accent hue (no white blowout)
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = idleCol;
    ctx.globalAlpha = (0.20 + 0.26 * ep) * (1 - 0.55 * glow);
    const cr = N > 6000 ? 0.9 : 1.4;
    if (N > 3500) {
      for (let i = 0; i < N; i++) {
        ctx.fillRect(sxA[i] - cr, syA[i] - cr, cr * 2, cr * 2);
      }
    } else {
      ctx.beginPath();
      for (let i = 0; i < N; i++) { ctx.moveTo(sxA[i] + cr, syA[i]); ctx.arc(sxA[i], syA[i], cr, 0, 6.2832); }
      ctx.fill();
    }
    if (hot) {
      const allAct = Array.from(actLevels.keys());
      let act = allAct;
      if (act.length > 120) {
        const step = act.length / 120, sampled = [];
        for (let k = 0; k < 120; k++) sampled.push(act[Math.floor(k * step)]);
        act = sampled;
      }
      const lit = _boltLinksScreen(sxA, syA, allAct,
        Math.min(w, h) * 0.22, edges, false);
      const drawSet = new Set(act);
      for (const [a, b] of lit) { drawSet.add(a); drawSet.add(b); }
      _drawNeuronFiring(ctx, sxA, syA, Array.from(drawSet), th, glow, ts,
                        460, false, edges, actLevels);
      _drawActivityLines(ctx, sxA, syA, lit, th, glow, ts, actLevels);
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
    // Focused subgraph: the clicked node plus its direct neighbours.
    if (focusLast != null && focusAmt > 0.01) {
      const fa = focusAmt;
      ctx.globalCompositeOperation = "lighter";
      ctx.strokeStyle = th.accent;
      ctx.globalAlpha = 0.55 * fa;
      ctx.lineWidth = 1.4;
      const sel = focusIdx != null ? focusIdx : focusLast;
      if (sel != null) {
        ctx.beginPath();
        for (const j of focusNeighbors) {
          if (j === sel) continue;
          const dx = tx[sel] - tx[j], dy = ty[sel] - ty[j], dz = tz[sel] - tz[j];
          if (dx * dx + dy * dy + dz * dz > 0.65 * 0.65) continue;
          ctx.moveTo(sxA[sel], syA[sel]); ctx.lineTo(sxA[j], syA[j]);
        }
        ctx.stroke();
      }
      ctx.fillStyle = th.accent;
      for (const j of focusNeighbors) {
        ctx.globalAlpha = 0.85 * fa;
        ctx.beginPath(); ctx.arc(sxA[j], syA[j], 2.4, 0, 6.2832); ctx.fill();
      }
      if (focusIdx != null) {
        ctx.globalAlpha = 0.95 * fa;
        ctx.strokeStyle = th.text; ctx.lineWidth = 1.6;
        ctx.beginPath(); ctx.arc(sxA[focusIdx], syA[focusIdx], 7, 0, 6.2832); ctx.stroke();
        ctx.fillStyle = th.accent;
        ctx.beginPath(); ctx.arc(sxA[focusIdx], syA[focusIdx], 3, 0, 6.2832); ctx.fill();
      }
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = "source-over";
      if (focusIdx != null) {
        const txt = String(lab[focusIdx] || "").slice(0, 70);
        ctx.font = "12px system-ui, sans-serif";
        const tw = Math.min(430, ctx.measureText(txt).width + 18);
        let bx = sxA[focusIdx] + 10, by = syA[focusIdx] + 10;
        if (bx + tw > w) bx = w - tw - 8;
        if (by > h - 30) by = h - 34;
        ctx.fillStyle = _rgba(th.surface, 0.96);
        ctx.strokeStyle = _rgba(th.accent, 0.7);
        ctx.fillRect(bx, by, tw, 24); ctx.strokeRect(bx, by, tw, 24);
        ctx.fillStyle = th.text; ctx.textAlign = "left";
        ctx.fillText(txt, bx + 9, by + 16);
      }
    }
    if (view.hover != null && view.hover < N) {
      const i = view.hover;
      ctx.strokeStyle = th.text; ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.arc(sxA[i], syA[i], 5.5, 0, 6.2832); ctx.stroke();
      const txt = String(lab[i] || "").slice(0, 70);
      ctx.font = "12px system-ui, sans-serif";
      const tw = Math.min(430, ctx.measureText(txt).width + 18);
      let bx = sxA[i] + 10, by = syA[i] + 10;
      if (bx + tw > w) bx = w - tw - 8;
      if (by > h - 30) by = h - 34;
      ctx.fillStyle = _rgba(th.surface, 0.96);
      ctx.strokeStyle = _rgba(th.accent, 0.5);
      ctx.fillRect(bx, by, tw, 24); ctx.strokeRect(bx, by, tw, 24);
      ctx.fillStyle = th.text; ctx.textAlign = "left";
      ctx.fillText(txt, bx + 9, by + 16);
    }
    raf = _vizNext(canvas, frame);
  }

  function pickNode(mx, my) {
    let best = null, bd = 12 * 12;
    for (let i = 0; i < N; i++) {
      const dx = sxA[i] - mx, dy = syA[i] - my, d2 = dx * dx + dy * dy;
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
    view.zoom = Math.max(0.12, Math.min(90, view.zoom * Math.exp(-e.deltaY * 0.0012)));
  };
  // Native dblclick is unreliable here (the zoom moves the node); the click
  // pair above opens the modal. Suppress the browser default only.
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
      tx[i] = p.x; ty[i] = p.y; tz[i] = p.z;
      const u = _vizHash01(_id, 21) * 2 - 1;
      const a = _vizHash01(_id, 22) * Math.PI * 2;
      const r = 1.7 + _vizHash01(_id, 23);
      const ss = Math.sqrt(1 - u * u);
      x0[i] = r * ss * Math.cos(a); y0[i] = r * ss * Math.sin(a); z0[i] = r * u;
      cx[i] = x0[i]; cy[i] = y0[i]; cz[i] = z0[i];
      col[i] = th.accent; lab[i] = p.label || ""; collA[i] = p.coll || "";
      idIndex.set(_id, i);
    }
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
          const dx = tx[i]-tx[j], dy = ty[i]-ty[j], dz = tz[i]-tz[j];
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
      // Cloud: place each new point at its connected neighbours.
      for (let i = start; i < N; i++) {
        const nb = adj.get(i) || [];
        if (!nb.length) continue;
        let ax = 0, ay = 0, az = 0, n = 0;
        for (const j of nb) {
          if (j === i) continue;
          ax += tx[j]; ay += ty[j]; az += tz[j]; n++;
        }
        if (!n) continue;
        tx[i] = ax / n; ty[i] = ay / n; tz[i] = az / n;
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

