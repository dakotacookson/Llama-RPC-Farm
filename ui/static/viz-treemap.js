// Treemap visualizer — collections → semantic groups → items.
function renderTreemap(canvasId, points, opts) {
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

  // hierarchy
  const collMap = new Map();
  for (let i = 0; i < N; i++) {
    const p = points[i];
    const ck = String(p.coll || "memory");
    let c = collMap.get(ck);
    if (!c) { c = { key: ck, color: p.color || th.accent, ids: [], groups: new Map() }; collMap.set(ck, c); }
    c.ids.push(i);
    const gk = String(p.group || ck);
    if (!c.groups.has(gk)) c.groups.set(gk, { key: gk, ids: [] });
    c.groups.get(gk).ids.push(i);
  }
  const colls = Array.from(collMap.values()).sort((a,b) => b.ids.length - a.ids.length);
  let focus = canvas._tmFocus || null;  // null | {kind:'coll',key} | {kind:'group',coll,key}

  function binary(items, x, y, ww, hh, out, value) {
    if (!items.length) return;
    if (items.length === 1) { out.push({ item: items[0], x, y, w: ww, h: hh }); return; }
    const total = items.reduce((s, it) => s + value(it), 0) || 1;
    let acc = 0, split = 1;
    for (let i = 0; i < items.length - 1; i++) {
      acc += value(items[i]);
      split = i + 1;
      if (acc >= total / 2) break;
    }
    const left = items.slice(0, split), right = items.slice(split);
    const lt = left.reduce((s, it) => s + value(it), 0);
    if (ww >= hh) {
      const lw = ww * lt / total;
      binary(left, x, y, lw, hh, out, value);
      binary(right, x + lw, y, ww - lw, hh, out, value);
    } else {
      const lh = hh * lt / total;
      binary(left, x, y, ww, lh, out, value);
      binary(right, x, y + lh, ww, hh - lh, out, value);
    }
  }

  let raf = 0, lastT = 0, actRev = -1, actTarget = new Set(), actLevels = new Map();
  const hits = []; // {x,y,w,h, kind, ...}
  let backRect = null;
  function levelOf(ids) {
    let s = 0, n = 0;
    for (const i of ids) { const l = actLevels.get(i) || 0; s += l; if (l > 0.02) n++; }
    return { avg: ids.length ? s / ids.length : 0, count: n };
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
    const bg = ctx.createRadialGradient(w/2, h/2, 0, w/2, h/2, Math.max(w,h)/1.05);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);
    hits.length = 0; backRect = null;

    const pad = 34;
    const root = { x: pad, y: pad, w: w - pad * 2, h: h - pad * 2 };
    if (focus) {
      backRect = { x: 10, y: 8, w: 86, h: 20 };
      ctx.fillStyle = _rgba(th.surface, 0.9);
      ctx.strokeStyle = _rgba(th.accent, 0.5);
      ctx.lineWidth = 1;
      ctx.fillRect(backRect.x, backRect.y, backRect.w, backRect.h);
      ctx.strokeRect(backRect.x, backRect.y, backRect.w, backRect.h);
      ctx.fillStyle = th.accent; ctx.font = "11px system-ui, sans-serif";
      ctx.textAlign = "left";
      ctx.fillText("← Back", 20, 22);
    }

    if (!focus) {
      const rects = [];
      binary(colls, root.x, root.y, root.w, root.h, rects, c => c.ids.length);
      for (const r of rects) {
        const c = r.item;
        const st = levelOf(c.ids);
        const pad2 = 2;
        const x = r.x + pad2, y = r.y + pad2, ww = r.w - pad2*2, hh = r.h - pad2*2;
        const active = st.count > 0;
        ctx.fillStyle = _rgba(c.color, active ? 0.24 : 0.13);
        ctx.fillRect(x, y, ww, hh);
        ctx.strokeStyle = _rgba(c.color, active ? 0.9 : 0.55);
        ctx.lineWidth = active ? 1.6 : 1;
        ctx.strokeRect(x, y, ww, hh);
        // child group blocks
        const inner = { x: x + 5, y: y + 22, w: ww - 10, h: hh - 27 };
        if (inner.w > 20 && inner.h > 20) {
          const groups = Array.from(c.groups.values());
          const gr = [];
          binary(groups, inner.x, inner.y, inner.w, inner.h, gr, g => g.ids.length);
          for (const g of gr) {
            const gst = levelOf(g.item.ids);
            ctx.fillStyle = _rgba(c.color, gst.count ? 0.30 : 0.16);
            ctx.fillRect(g.x + 1, g.y + 1, Math.max(0, g.w - 2), Math.max(0, g.h - 2));
            ctx.strokeStyle = _rgba(c.color, 0.25);
            ctx.lineWidth = 0.6;
            ctx.strokeRect(g.x + 1, g.y + 1, Math.max(0, g.w - 2), Math.max(0, g.h - 2));
          }
        }
        ctx.fillStyle = th.text;
        ctx.font = "600 11px system-ui, sans-serif";
        ctx.textAlign = "left";
        const label = c.key + " · " + c.ids.length;
        ctx.fillText(label.length > 34 ? label.slice(0,33)+"…" : label, x + 6, y + 15);
        hits.push({ x, y, w: ww, h: hh, kind: "coll", key: c.key });
        if (st.count) {
          ctx.globalCompositeOperation = "lighter";
          ctx.fillStyle = _rgba(c.color, 0.10 * Math.min(1, st.avg + 0.2));
          ctx.fillRect(x, y, ww, hh);
          ctx.globalCompositeOperation = "source-over";
        }
      }
    } else if (focus.kind === "coll") {
      const c = collMap.get(focus.key);
      if (!c) { focus = null; return; }
      const groups = Array.from(c.groups.values());
      const rects = [];
      binary(groups, root.x, root.y, root.w, root.h, rects, g => g.ids.length);
      for (const r of rects) {
        const g = r.item, st = levelOf(g.ids);
        const active = st.count > 0;
        ctx.fillStyle = _rgba(c.color, active ? 0.30 : 0.14);
        ctx.fillRect(r.x + 2, r.y + 2, Math.max(0,r.w-4), Math.max(0,r.h-4));
        ctx.strokeStyle = _rgba(c.color, active ? 0.9 : 0.5);
        ctx.lineWidth = active ? 1.4 : 1;
        ctx.strokeRect(r.x + 2, r.y + 2, Math.max(0,r.w-4), Math.max(0,r.h-4));
        if (r.w > 60 && r.h > 22) {
          ctx.fillStyle = th.text; ctx.font = "10px system-ui, sans-serif"; ctx.textAlign = "left";
          const label = g.key + " · " + g.ids.length;
          ctx.fillText(label.length > 30 ? label.slice(0,29)+"…" : label, r.x + 7, r.y + 16);
        }
        hits.push({ x: r.x + 2, y: r.y + 2, w: r.w - 4, h: r.h - 4, kind: "group", coll: c.key, key: g.key });
      }
    } else {
      const c = collMap.get(focus.coll);
      const g = c && c.groups.get(focus.key);
      if (!c || !g) { focus = null; return; }
      const rects = [];
      binary(g.ids.map(i => ({ id: i })), root.x, root.y, root.w, root.h, rects, x => 1);
      for (const r of rects) {
        const i = r.item.id, lv = actLevels.get(i) || 0;
        const active = lv > 0.02;
        ctx.fillStyle = _rgba(c.color, active ? 0.38 : 0.12);
        ctx.fillRect(r.x + 1, r.y + 1, Math.max(0,r.w-2), Math.max(0,r.h-2));
        ctx.strokeStyle = _rgba(c.color, active ? 0.85 : 0.28);
        ctx.lineWidth = active ? 1.1 : 0.5;
        ctx.strokeRect(r.x + 1, r.y + 1, Math.max(0,r.w-2), Math.max(0,r.h-2));
        hits.push({ x: r.x + 1, y: r.y + 1, w: r.w - 2, h: r.h - 2, kind: "item", i });
      }
    }
    canvas._vizBeat = performance.now();
    raf = _vizNext(canvas, frame); canvas._vizRaf = raf;
  }

  canvas.onclick = (e) => {
    const r = canvas.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    if (backRect && mx >= backRect.x && mx <= backRect.x + backRect.w && my >= backRect.y && my <= backRect.y + backRect.h) {
      focus = (focus && focus.kind === "group") ? { kind: "coll", key: focus.coll } : null;
      canvas._tmFocus = focus; return;
    }
    for (let k = hits.length - 1; k >= 0; k--) {
      const h = hits[k];
      if (mx < h.x || my < h.y || mx > h.x + h.w || my > h.y + h.h) continue;
      if (h.kind === "coll") focus = { kind: "coll", key: h.key };
      else if (h.kind === "group") focus = { kind: "group", coll: h.coll, key: h.key };
      else if (h.kind === "item") {
        _vizOpenPoint({ id: points[h.i].id, coll: points[h.i].coll, label: points[h.i].label });
        return;
      }
      canvas._tmFocus = focus; return;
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
