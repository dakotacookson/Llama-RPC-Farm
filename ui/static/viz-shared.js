// Shared visualizer helpers (loaded before app.js)

// Build index -> [neighbour indices] from an edge list.
function _vizAdjacency(edges, N) {
  const adj = new Map();
  for (const [a, b] of edges) {
    let la = adj.get(a); if (!la) { la = []; adj.set(a, la); } la.push(b);
    let lb = adj.get(b); if (!lb) { lb = []; adj.set(b, lb); } lb.push(a);
  }
  return adj;
}

// Map server edges (point ids) to renderer indices. Edges from different
// layers cannot cross-connect because each layer only supplies its owns ids.
function _vizMapEdges(points, raw) {
  const index = new Map();
  for (let i = 0; i < points.length; i++) index.set(String(points[i].id), i);
  const out = [], seen = new Set();
  for (const e of raw || []) {
    if (!Array.isArray(e) || e.length < 2) continue;
    const a = index.get(String(e[0])), b = index.get(String(e[1]));
    if (a == null || b == null || a === b) continue;
    const k = a < b ? a + "-" + b : b + "-" + a;
    if (seen.has(k)) continue;
    seen.add(k); out.push([a, b]);
  }
  return out;
}


function _drawNeuronFiring(ctx, sx, sy, act, th, glow, ts, maxDist, drawLinks,
                           realEdges, levels, colors) {
  if (!act.length) return;
  const tt = ts || 0;
  ctx.globalCompositeOperation = "lighter";
  ctx.strokeStyle = th.accent;
  ctx.fillStyle = th.accent;
  if (drawLinks) {
  // links: only REAL graph edges incident to an active point.
  const links = [], seen = new Set(), A = act.length;
  const actSet = new Set(act);
  if (realEdges && realEdges.length) {
    for (const e of realEdges) {
      const ia2 = e[0], ib2 = e[1];
      if (!actSet.has(ia2) && !actSet.has(ib2)) continue;
      const key = ia2 < ib2 ? ia2 + "-" + ib2 : ib2 + "-" + ia2;
      if (seen.has(key)) continue;
      seen.add(key);
      const dx = sx[ib2] - sx[ia2], dy = sy[ib2] - sy[ia2];
      if (Math.hypot(dx, dy) <= maxDist) links.push([ia2, ib2]);
      // no cap: draw every real active edge
    }
  } else {
    for (let a = 0; a < A; a++) {
      const ia = act[a];
      let b1 = -1, d1 = Infinity, b2 = -1, d2 = Infinity;
      for (let b = 0; b < A; b++) {
        if (b === a) continue;
        const ib = act[b];
        const dx = sx[ia] - sx[ib], dy = sy[ia] - sy[ib];
        const d = dx * dx + dy * dy;
        if (d < d1) { d2 = d1; b2 = b1; d1 = d; b1 = b; }
        else if (d < d2) { d2 = d; b2 = b; }
      }
      for (const b of [b1, b2]) {
        if (b < 0) continue;
        const ia2 = act[a], ib2 = act[b];
        const key = ia2 < ib2 ? ia2 + "-" + ib2 : ib2 + "-" + ia2;
        if (seen.has(key)) continue;
        seen.add(key);
        const dx = sx[ib2] - sx[ia2], dy = sy[ib2] - sy[ia2];
        if (Math.hypot(dx, dy) <= maxDist) links.push([ia2, ib2]);
      }
    }
  }
  for (const [ia, ib] of links) {
    const lv = levels ? Math.min(levels.get(ia) || 0, levels.get(ib) || 0) : 1;
    if (lv <= 0.01) continue;
    if (colors) {
      const g = ctx.createLinearGradient(sx[ia], sy[ia], sx[ib], sy[ib]);
      g.addColorStop(0, colors[ia]); g.addColorStop(1, colors[ib]);
      ctx.strokeStyle = g;
    }
    const dx = sx[ib] - sx[ia], dy = sy[ib] - sy[ia];
    ctx.globalAlpha = 0.10 * glow * lv;
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(sx[ia], sy[ia]); ctx.lineTo(sx[ib], sy[ib]); ctx.stroke();
    for (const off of [0, 0.5]) {
      const t = ((tt / 800 + ((ia + ib) % 11) * 0.09 + off) % 1);
      const px = sx[ia] + dx * t, py = sy[ia] + dy * t;
      ctx.globalAlpha = 0.9 * glow * (0.4 + 0.6 * Math.sin(Math.PI * t)) * lv;
      ctx.beginPath(); ctx.arc(px, py, 2.0, 0, 6.2832); ctx.fill();
    }
  }
  }
  for (const i of act) {
    const lv = levels ? (levels.get(i) || 0) : 1;
    if (lv <= 0.01) continue;
    const c = colors ? colors[i] : th.accent;
    const ph = (i % 13) * 0.5;
    const t = ((tt / 900 + ph) % 1);
    const rr = 3 + t * 12;
    ctx.strokeStyle = c; ctx.fillStyle = c;
    ctx.globalAlpha = (1 - t) * 0.30 * glow * lv;
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.arc(sx[i], sy[i], rr, 0, 6.2832); ctx.stroke();
    const flash = 0.65 + 0.35 * Math.sin(tt / 110 + ph * 3);
    ctx.globalAlpha = glow * flash * lv;
    ctx.beginPath(); ctx.arc(sx[i], sy[i], 2.2 + 1.2 * flash, 0, 6.2832); ctx.fill();
  }
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = "source-over";
}


function _boltLinksScreen(sx, sy, act, maxD, realEdges, requireBoth) {
  if (!act.length) return [];
  const out = [], seen = new Set(), actSet = new Set(act);
  const md = maxD * maxD;
  for (const e of realEdges || []) {
    const ia = e[0], ib = e[1];
    if (requireBoth) {
      if (!actSet.has(ia) || !actSet.has(ib)) continue;
    } else if (!actSet.has(ia) && !actSet.has(ib)) continue;
    const dx = sx[ia] - sx[ib], dy = sy[ia] - sy[ib];
    if (dx * dx + dy * dy > md) continue;
    const key = ia < ib ? ia + "-" + ib : ib + "-" + ia;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push([ia, ib]);
    if (out.length >= (maxLinks || 80)) return out;
  }
  if (out.length) return out;
  // Fallback: nearest active pairs, still locally capped. This keeps lines
  // visible even when semantic neighbours are not currently active.
  const cap = Math.min(act.length, 240);
  for (let a = 0; a < cap; a++) {
    const ia = act[a];
    let b1 = -1, d1 = Infinity;
    for (let b = 0; b < cap; b++) {
      if (b === a) continue;
      const ib = act[b];
      const dx = sx[ia] - sx[ib], dy = sy[ia] - sy[ib];
      const d = dx * dx + dy * dy;
      if (d < d1 && d <= md) { d1 = d; b1 = b; }
    }
    if (b1 < 0) continue;
    const ib = act[b1], key = ia < ib ? ia + "-" + ib : ib + "-" + ia;
    if (seen.has(key)) continue;
    seen.add(key); out.push([ia, ib]);
    if (out.length >= (maxLinks || 80)) return out;
  }
  return out;
}


function _boltLinks3D(P, act, maxD, realEdges, requireBoth, allowFallback, maxLinks) {
  const A = act.length, out = [], seen = new Set();
  const md2 = maxD * maxD;
  const actSet = new Set(act);
  if (realEdges && realEdges.length) {
    for (const e of realEdges) {
      const ia = e[0], ib = e[1];
      if (requireBoth) {
        if (!actSet.has(ia) || !actSet.has(ib)) continue;
      } else if (!actSet.has(ia) && !actSet.has(ib)) continue;
      const i3 = ia * 3, j3 = ib * 3;
      const dx = P[i3] - P[j3], dy = P[i3+1] - P[j3+1], dz = P[i3+2] - P[j3+2];
      if (dx*dx + dy*dy + dz*dz > md2) continue;
      const key = ia < ib ? ia + "-" + ib : ib + "-" + ia;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push([ia, ib]);
      if (out.length >= (maxLinks || 80)) return out;
    }
    if (!allowFallback) return out;
  }
  for (let a = 0; a < A; a++) {
    const ia = act[a], i3 = ia * 3;
    let b1 = -1, d1 = Infinity, b2 = -1, d2 = Infinity;
    for (let b = 0; b < A; b++) {
      if (b === a) continue;
      const ib = act[b], j3 = ib * 3;
      const dx = P[i3] - P[j3], dy = P[i3 + 1] - P[j3 + 1],
            dz = P[i3 + 2] - P[j3 + 2];
      const d = dx * dx + dy * dy + dz * dz;
      if (d < d1) { d2 = d1; b2 = b1; d1 = d; b1 = b; }
      else if (d < d2) { d2 = d; b2 = b; }
    }
    for (const b of [b1, b2]) {
      if (b < 0) continue;
      const ib = act[b], j3 = ib * 3;
      const dx = P[i3] - P[j3], dy = P[i3 + 1] - P[j3 + 1],
            dz = P[i3 + 2] - P[j3 + 2];
      if (dx * dx + dy * dy + dz * dz > md2) continue;
      const key = ia < ib ? ia + "-" + ib : ib + "-" + ia;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push([ia, ib]);
      if (out.length >= (maxLinks || 80)) return out;
    }
  }
  return out;
}

function _drawActivityLines(ctx, sx, sy, links, th, glow, ts, levels, colors) {
  if (!links || !links.length) return;
  const tt = ts || 0;
  ctx.globalCompositeOperation = "lighter";
  ctx.strokeStyle = th.accent;
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  for (const [a, b] of links) {
    const lv = levels ? Math.min(levels.get(a) || 0, levels.get(b) || 0) : 1;
    if (lv <= 0.01) continue;
    const pulse = 0.5 + 0.5 * Math.sin(tt / 260 + (a + b) % 7);
    if (colors) {
      const g = ctx.createLinearGradient(sx[a], sy[a], sx[b], sy[b]);
      g.addColorStop(0, colors[a]); g.addColorStop(1, colors[b]);
      ctx.strokeStyle = g;
    }
    ctx.beginPath();
    ctx.moveTo(sx[a], sy[a]); ctx.lineTo(sx[b], sy[b]);
    ctx.globalAlpha = 0.10 * glow * (0.6 + 0.4 * pulse) * lv;
    ctx.lineWidth = 5;
    ctx.stroke();
    ctx.globalAlpha = (0.42 + 0.22 * pulse) * glow * lv;
    ctx.lineWidth = 1.1;
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = "source-over";
}


function _drawLightning(ctx, sx, sy, act, links, th, glow, ts, opts, levels, colors) {
  // Jagged bolts between precomputed active pairs; used by Brain mode.
  // opts.orbit routes links around the outline instead of through the middle.
  if (!act.length) return;
  opts = opts || {};
  const tt = ts || 0;
  ctx.globalCompositeOperation = "lighter";
  ctx.strokeStyle = th.accent;
  ctx.fillStyle = th.accent;
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  for (const [ia, ib] of links) {
    const lv = levels ? Math.min(levels.get(ia) || 0, levels.get(ib) || 0) : 1;
    if (lv <= 0.01) continue;
    const dx = sx[ib] - sx[ia], dy = sy[ib] - sy[ia];
    const len = Math.hypot(dx, dy);
    if (len < 2) continue;
    if (colors) {
      const g = ctx.createLinearGradient(sx[ia], sy[ia], sx[ib], sy[ib]);
      g.addColorStop(0, colors[ia]); g.addColorStop(1, colors[ib]);
      ctx.strokeStyle = g;
    }
    const nx = -dy / len, ny = dx / len;
    const seed = ((ia * 131 + ib * 17) % 997) / 997;
    const phase = tt / 150 + seed * 6.2832;
    const nseg = Math.max(4, Math.min(14, Math.round(len / 24)));
    const pts = [];
    if (opts.orbit) {
      const ox = opts.cx || 0, oy = opts.cy || 0;
      const r1 = Math.hypot(sx[ia] - ox, sy[ia] - oy);
      const r2 = Math.hypot(sx[ib] - ox, sy[ib] - oy);
      const a1 = Math.atan2(sy[ia] - oy, sx[ia] - ox);
      const a2 = Math.atan2(sy[ib] - oy, sx[ib] - ox);
      let da = a2 - a1;
      while (da > Math.PI) da -= Math.PI * 2;
      while (da < -Math.PI) da += Math.PI * 2;
      const steps = Math.max(8, Math.min(30,
        Math.round(Math.abs(da) * Math.max(r1, r2) / 16) + 4));
      for (let k = 0; k <= steps; k++) {
        const t = k / steps;
        const env = Math.sin(Math.PI * t);
        const ang = a1 + da * t;
        // Endpoints are exact: radius goes r1 -> r2, with an outward-only
        // bulge in the middle so the bolt never floats or cuts the centre.
        const R = r1 + (r2 - r1) * t + 5 * env;
        const j = (Math.sin(phase + k * 2.7 + seed * 13) +
                   0.6 * Math.sin(phase * 1.7 + k * 5.1)) *
                  (2.0 + len * 0.02) * env;
        pts.push([ox + Math.cos(ang) * (R + j),
                   oy + Math.sin(ang) * (R + j)]);
      }
    } else {
      for (let k = 0; k <= nseg; k++) {
        const t = k / nseg;
        const env = Math.sin(Math.PI * t);  // tapered ends
        const j = (Math.sin(phase + k * 2.7 + seed * 13) +
                   0.6 * Math.sin(phase * 1.7 + k * 5.1)) *
                  (2.2 + len * 0.03) * env;
        pts.push([sx[ia] + dx * t + nx * j, sy[ia] + dy * t + ny * j]);
      }
    }
    if (!pts.length) continue;
    const stroke = () => {
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (let k = 1; k < pts.length; k++) ctx.lineTo(pts[k][0], pts[k][1]);
      ctx.stroke();
    };
    ctx.globalAlpha = 0.16 * glow * lv;
    ctx.lineWidth = 6;
    stroke();
    ctx.globalAlpha = (0.7 + 0.3 * Math.sin(phase * 2)) * glow * lv;
    ctx.lineWidth = 1.5;
    stroke();
    if (pts.length < 2) continue;
    const seg = pts.length - 1;
    const t = ((tt / 650 + seed) % 1);
    const k = Math.min(seg - 1, Math.floor(t * seg));
    const ft = Math.max(0, Math.min(1, t * seg - k));
    const px = pts[k][0] + (pts[k + 1][0] - pts[k][0]) * ft;
    const py = pts[k][1] + (pts[k + 1][1] - pts[k][1]) * ft;
    ctx.globalAlpha = 0.9 * glow * (0.35 + 0.65 * Math.sin(Math.PI * t)) * lv;
    ctx.beginPath(); ctx.arc(px, py, 1.9, 0, 6.2832); ctx.fill();
  }
  for (const i of act) {
    const lv = levels ? (levels.get(i) || 0) : 1;
    if (lv <= 0.01) continue;
    if (colors) ctx.fillStyle = colors[i];
    const ph = (i % 13) * 0.5;
    const flash = 0.5 + 0.5 * Math.sin(tt / 95 + ph * 4);
    ctx.globalAlpha = glow * flash * 0.5 * lv;
    ctx.beginPath(); ctx.arc(sx[i], sy[i], 1.4 + 1.3 * flash, 0, 6.2832); ctx.fill();
  }
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = "source-over";
}

function _vizNext(canvas, frame) {
  const id = requestAnimationFrame(frame);
  if (canvas) canvas._vizRaf = id;
  return id;
}

function _vizHash01(v, salt) {
  const str = String(v == null ? "" : v) + ":" + String(salt || 0);
  let h = 2166136261 >>> 0;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return (h >>> 0) / 4294967296;
}
function _vizHashInt(v, n) {
  return Math.floor(_vizHash01(v, 7) * Math.max(1, n | 0)) % Math.max(1, n | 0);
}

