// Point-cloud visualizer rebuilt on the Brain render loop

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

  const col = new Array(CAP), lab = new Array(CAP);
  const idA = new Array(CAP), collA = new Array(CAP);
  const idIndex = new Map();
  const P = new Float32Array(CAP * 3);
  for (let i = 0; i < N; i++) {
    const _id = String(points[i].id != null ? points[i].id : i);
    idA[i] = _id;
    P[i * 3] = points[i].x;
    P[i * 3 + 1] = points[i].y;
    P[i * 3 + 2] = points[i].z;
    col[i] = th.accent;
    lab[i] = points[i].label || "";
    collA[i] = points[i].coll || "";
    idIndex.set(_id, i);
  }
  const edges = _vizMapEdges(points, opts.edges);
  const adj = _vizAdjacency(edges, N);
  _vizHideFocus();

  const sxP = new Float32Array(CAP), syP = new Float32Array(CAP), dzP = new Float32Array(CAP);
  const view = (opts.keepView && canvas._vizView) ||
    { yaw: 0.7, pitch: -0.18, zoom: 1, hover: null };
  canvas._vizView = view;
  view.hover = null;
  const scale = Math.min(w, h) * 0.55;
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
    const idleCol = _desat(th.accent, 0.72);
    ctx.globalCompositeOperation = "lighter";
    ctx.fillStyle = idleCol;
    if (N <= 7000) {
      ctx.globalAlpha = 0.045 * ep * pulse * (1 - 0.3 * glow);
      ctx.beginPath();
      for (let i = 0; i < N; i++) {
        const dep = Math.max(0, Math.min(1, (dzP[i] + 1.2) / 2.4));
        const gr = 2.0 + 2.4 * (1 - dep);
        ctx.moveTo(sxP[i] + gr, syP[i]); ctx.arc(sxP[i], syP[i], gr, 0, 6.2832);
      }
      ctx.fill();
    }
    // solid cores: normal blending keeps the accent hue
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = idleCol;
    ctx.globalAlpha = (0.20 + 0.26 * ep) * (1 - 0.5 * glow);
    if (N > 3500) {
      for (let i = 0; i < N; i++) {
        const dep = Math.max(0, Math.min(1, (dzP[i] + 1.2) / 2.4));
        const cr = 0.8 + 1.1 * (1 - dep);
        ctx.fillRect(sxP[i] - cr, syP[i] - cr, cr * 2, cr * 2);
      }
    } else {
      ctx.beginPath();
      for (let i = 0; i < N; i++) {
        const dep = Math.max(0, Math.min(1, (dzP[i] + 1.2) / 2.4));
        const cr = 0.8 + 1.1 * (1 - dep);
        ctx.moveTo(sxP[i] + cr, syP[i]); ctx.arc(sxP[i], syP[i], cr, 0, 6.2832);
      }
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
      const bolts = _boltLinks3D(P, allAct, 0.55, edges, false, true);
      const drawSet = new Set(act);
      for (const [a, b] of bolts) { drawSet.add(a); drawSet.add(b); }
      _drawNeuronFiring(ctx, sxP, syP, Array.from(drawSet), th, glow, ts,
                        460, false, edges, actLevels);
      _drawActivityLines(ctx, sxP, syP, bolts, th, glow, ts, actLevels);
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
      P[i * 3] = p.x; P[i * 3 + 1] = p.y; P[i * 3 + 2] = p.z;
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
      for (let i = start; i < N; i++) {
        const nb = adj.get(i) || [];
        if (!nb.length) continue;
        let ax = 0, ay = 0, az = 0, n = 0;
        for (const j of nb) {
          if (j === i) continue;
          ax += P[j * 3]; ay += P[j * 3 + 1]; az += P[j * 3 + 2]; n++;
        }
        if (!n) continue;
        P[i * 3] = ax / n; P[i * 3 + 1] = ay / n; P[i * 3 + 2] = az / n;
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

