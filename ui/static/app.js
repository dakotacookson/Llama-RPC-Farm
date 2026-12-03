/* Llama RPC Farm UI */
const $ = (sel) => document.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/* Safe binder: one missing/stale element must never kill the rest of
   the UI (a stale cached index.html used to throw here and left every
   button below it dead with zero feedback). */
function on(sel, evt, fn) {
  const el = document.querySelector(sel);
  if (!el) { console.warn("[ui] missing element, skipped:", sel); return; }
  el.addEventListener(evt, fn);
}
console.log("[ui] app.js loaded");

/* Access-key identity: persisted locally, attached to every API call.
   Set once via the key modal (or pre-seeded by pasting the generated
   token). Keys scope model visibility server-side; loopback console
   needs none. */
let _accessKey = null;
const _assistantClientId = (crypto.randomUUID ? crypto.randomUUID()
  : (Math.random().toString(36).slice(2) + Date.now().toString(36)));
let _farmSession = null;
try {
  _accessKey = localStorage.getItem("farm-access-key") || null;
  _farmSession = localStorage.getItem("farm-session") || null;
} catch (_) {}

function setFarmSession(s) {
  _farmSession = (s || "").trim() || null;
  try {
    if (_farmSession) localStorage.setItem("farm-session", _farmSession);
    else localStorage.removeItem("farm-session");
  } catch (_) {}
}

async function copyText(text) {
  text = String(text == null ? "" : text);
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); return; } catch (_) {}
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.top = "-1000px";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  ta.setSelectionRange(0, text.length);
  let ok = false;
  try { ok = document.execCommand("copy"); } finally { ta.remove(); }
  if (!ok) throw new Error("copy failed");
}
function setAccessKey(k) {
  _accessKey = (k || "").trim() || null;
  try {
    if (_accessKey) localStorage.setItem("farm-access-key", _accessKey);
    else localStorage.removeItem("farm-access-key");
  } catch (_) {}
}

async function api(method, url, body, signal) {
  // no-store: Firefox heuristically caches API GETs. Agent/engine version
  // probes then stick on stale values (e.g. "Agent on latest" forever,
  // disabled button that appears to do nothing after a release).
  const opts = { method, cache: "no-store",
                 headers: { "Content-Type": "application/json" } };
  if (_accessKey) opts.headers["Authorization"] = `Bearer ${_accessKey}`;
  if (_farmSession) opts.headers["X-Farm-Session"] = _farmSession;
  opts.headers["X-Assistant-Client"] = _assistantClientId;
  if (body !== undefined) opts.body = JSON.stringify(body);
  if (signal) opts.signal = signal;
  const res = await fetch(url, opts);
  if (!res.ok) {
    // Session expired / not signed in: surface the login modal instead of a
    // wall of failing calls. (Don't loop on the login call's own 401.)
    if (res.status === 401 && url !== "/api/auth/login") {
      try { if (typeof showLogin === "function") showLogin(true, false); } catch (_) {}
    }
    const detail = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(detail.detail || res.statusText);
  }
  return res.json();
}

const fmtBytes = (b) => b > 1e9 ? (b / 1e9).toFixed(1) + " GB" : (b / 1e6).toFixed(0) + " MB";

/* Accordion section state: keeps which sections are open across re-renders
   (e.g. the scan list re-renders on a timer) AND across page loads (persisted
   to the backend config/accordion_state.json). State lives on the container
   element so it survives innerHTML replacement. */
let archPersisted = {};   // key -> open, loaded from backend
let archPersistLoaded = false;
async function loadArchPersisted() {
  try { archPersisted = await api("GET", "/api/accordion"); }
  catch (_) { archPersisted = {}; }
  archPersistLoaded = true;
}
function archIsOpen(container, key) {
  if (container && container._archOpen && key in container._archOpen) {
    return !!container._archOpen[key];
  }
  // fall back to persisted state
  return !!archPersisted[key];
}
function archToggle(container, key) {
  if (!container) { container = {}; }
  if (!container._archOpen) container._archOpen = {};
  container._archOpen[key] = !container._archOpen[key];
  // persist to backend (fire-and-forget)
  archPersisted[key] = container._archOpen[key];
  api("POST", "/api/accordion", { key, open: container._archOpen[key] }).catch(() => {});
  return container._archOpen[key];
}
function makeArchSection(container, key, title, count) {
  const sec = document.createElement("div");
  sec.classList.add("arch-section");
  const header = document.createElement("button");
  header.type = "button";
  header.classList.add("arch-header");
  const open = archIsOpen(container, key);
  header.setAttribute("aria-expanded", open ? "true" : "false");
  header.innerHTML = `<span class="arch-chevron"><i class="fa-solid fa-chevron-right"></i></span><span class="arch-title">${escHtml(title)}</span><span class="arch-count">${count}</span>`;
  const archBody = document.createElement("div");
  archBody.classList.add("arch-body");
  archBody.hidden = !open;
  header.addEventListener("click", () => {
    const now = archToggle(container, key);
    if (now) {
      // opening: unhide + opt into the slide-fade (poll rebuilds never animate)
      archBody.classList.remove("arch-closing");
      archBody.hidden = false;
      archBody.classList.add("arch-anim");
    } else {
      // closing: play the fade, then hide (mirrors the details interceptor)
      archBody.classList.add("arch-closing");
      setTimeout(() => {
        archBody.classList.remove("arch-closing");
        archBody.hidden = true;
      }, 170);
    }
    header.setAttribute("aria-expanded", now ? "true" : "false");
  });
  sec.appendChild(header);
  sec.appendChild(archBody);
  return { sec, archBody };
}

function _toastHost() {
  let host = $("#toast-host");
  if (!host) {
    host = document.createElement("div");
    host.id = "toast-host";
    document.body.appendChild(host);
  }
  return host;
}

/* In-app confirmation. NEVER use window.confirm(): Firefox's "prevent
   this page from creating additional dialogs" checkbox makes it return
   false permanently, silently disabling every confirm-gated button
   (agent/engine update, delete, …) until the page is reloaded. */
function uiConfirm(message, okLabel = "Continue") {
  return new Promise((resolve) => {
    const back = document.createElement("div");
    back.style.cssText = "position:fixed;inset:0;z-index:10000;background:rgba(0,0,0,.5);display:flex;align-items:center;justify-content:center;padding:20px";
    const box = document.createElement("div");
    box.style.cssText = "max-width:480px;width:100%;background:var(--surface,#1b1f2a);color:var(--text,#e6e9ef);border:1px solid var(--border-soft,#333);border-radius:12px;padding:18px;box-shadow:0 12px 48px #000a";
    const msg = document.createElement("div");
    msg.style.cssText = "white-space:pre-line;line-height:1.45;margin-bottom:16px";
    msg.textContent = message;
    const row = document.createElement("div");
    row.style.cssText = "display:flex;gap:8px;justify-content:flex-end";
    const cancel = document.createElement("button");
    cancel.type = "button"; cancel.className = "small"; cancel.textContent = "Cancel";
    const ok = document.createElement("button");
    ok.type = "button"; ok.className = "small danger"; ok.textContent = okLabel;
    const onkey = (e) => { if (e.key === "Escape") done(false); };
    const done = (v) => {
      document.removeEventListener("keydown", onkey);
      back.remove(); resolve(v);
    };
    cancel.onclick = () => done(false);
    ok.onclick = () => done(true);
    back.onclick = (e) => { if (e.target === back) done(false); };
    document.addEventListener("keydown", onkey);
    row.append(cancel, ok); box.append(msg, row); back.append(box);
    document.body.appendChild(back);
    ok.focus();
  });
}

/* Non-blocking advisory dialog (configuration warnings). No native alert. */
function uiNotice(title, lines) {
  return new Promise((resolve) => {
    const back = document.createElement("div");
    back.style.cssText = "position:fixed;inset:0;z-index:10000;background:rgba(0,0,0,.5);display:flex;align-items:center;justify-content:center;padding:20px";
    const box = document.createElement("div");
    box.style.cssText = "max-width:560px;width:100%;max-height:80vh;overflow:auto;background:var(--surface,#1b1f2a);color:var(--text,#e6e9ef);border:1px solid var(--border-soft,#333);border-radius:12px;padding:18px;box-shadow:0 12px 48px #000a";
    const h = document.createElement("div");
    h.style.cssText = "font-weight:600;font-size:1.05em;margin-bottom:10px";
    h.textContent = title;
    const list = document.createElement("div");
    list.style.cssText = "display:flex;flex-direction:column;gap:8px;margin-bottom:16px";
    for (const ln of (lines || [])) {
      const row = document.createElement("div");
      row.style.cssText = "white-space:pre-line;line-height:1.4;padding-left:10px;border-left:3px solid var(--warn,#c60)";
      row.textContent = String(ln);
      list.appendChild(row);
    }
    const row = document.createElement("div");
    row.style.cssText = "display:flex;justify-content:flex-end";
    const ok = document.createElement("button");
    ok.type = "button"; ok.className = "small"; ok.textContent = "Got it";
    const onkey = (e) => { if (e.key === "Escape") done(); };
    const done = () => { document.removeEventListener("keydown", onkey); back.remove(); resolve(); };
    ok.onclick = done;
    back.onclick = (e) => { if (e.target === back) done(); };
    document.addEventListener("keydown", onkey);
    row.appendChild(ok); box.append(h, list, row); back.append(box);
    document.body.appendChild(back);
    ok.focus();
  });
}

/* Toast: replaces native alert()/confirm(), which browsers block or
   suppress (that silently killed the delete/status buttons). */
function loadedNotice(key, label) {
  const el = stickyNotice(
    `✓ ${label} loaded — serving via the farm API (:8090)`,
    "ok", `loaded:${key}`,
    "Model is loaded on the swap host and available to API clients.");
  el.classList.add("toast-loaded");
  // long enough to notice from any tab, still self-clears
  setTimeout(() => { if (el && el.isConnected) el.remove(); }, 20000);
  return el;
}

function clearLoadedNotice(key) {
  const host = _toastHost();
  [...host.children].forEach(c => {
    if (c.dataset && c.dataset.noticeKey === `loaded:${key}`) c.remove();
  });
}

function toast(msg, kind = "info", ms = 6000) {
  const host = _toastHost();
  const el = document.createElement("div");
  el.className = `toast toast-${kind}`;
  el.textContent = msg;
  host.appendChild(el);
  // only transient toasts are capped — sticky notices stay until dismissed
  const transient = [...host.children].filter(
    c => !c.classList.contains("toast-persistent"));
  while (transient.length > 5) transient.shift().remove();
  setTimeout(() => el.remove(), ms);
  console.log("[ui]", kind, msg);
}

/* Persistent top-right notice (load failures). Same key updates in place
   (with a ×N counter) instead of stacking duplicate cards; only the X
   button clears it. */
function stickyNotice(msg, kind = "bad", key = "", detail = "") {
  const host = _toastHost();
  let el = key ? [...host.children].find(
    c => c.dataset.noticeKey === key && c.classList.contains("toast-persistent")
  ) : null;
  if (el) {
    el._count = (el._count || 1) + 1;
    const body = el.querySelector(".toast-body");
    if (body) body.textContent = msg;
    const cnt = el.querySelector(".toast-count");
    if (cnt) cnt.textContent = el._count > 1 ? ` ×${el._count}` : "";
    if (detail) el.title = detail;
    return el;
  }
  el = document.createElement("div");
  el.className = `toast toast-${kind} toast-persistent`;
  el.dataset.noticeKey = key || "";
  el._count = 1;
  if (detail) el.title = detail;
  const body = document.createElement("span");
  body.className = "toast-body";
  body.textContent = msg;
  const cnt = document.createElement("span");
  cnt.className = "toast-count";
  const close = document.createElement("button");
  close.type = "button";
  close.className = "toast-close";
  close.setAttribute("aria-label", "Dismiss notification");
  close.textContent = "×";
  close.onclick = () => el.remove();
  el.append(body, cnt, close);
  host.appendChild(el);
  return el;
}

/* Keep a global socket open for load-failure notices, independent of the
   active tab. The backend tails llama-swap's proxy+upstream logs, primes
   history, and emits one event per model/failure cooldown. */
let faultWs = null;
let faultWsRetry = 0;
function faultDisconnect() {
  const ws = faultWs;
  faultWs = null;
  if (ws) {
    ws.onclose = null;
    try { ws.close(); } catch (_) {}
  }
}

function initFaultWatch() {
  if (document.hidden) return;
  if (faultWs && (faultWs.readyState === 0 || faultWs.readyState === 1)) return;
  try {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    faultWs = new WebSocket(`${proto}://${location.host}/ws/swap/faults`);
    faultWs.onmessage = (e) => {
      let ev;
      try { ev = JSON.parse(e.data); } catch (_) { return; }
      if (!ev || ev.type !== "load_failure") return;
      const prefix = ev.model ? `${ev.model}: ` : "";
      stickyNotice(`${prefix}${ev.reason}`, "bad",
        `load:${ev.model || "?"}`,
        ev.detail || "");
    };
    faultWs.onopen = () => { faultWsRetry = 0; };
    faultWs.onclose = (e) => {
      faultWs = null;
      if (e && e.code === 1008) return;   // unauthenticated/scoped: no retry loop
      const delay = Math.min(30000, 2000 + faultWsRetry++ * 3000);
      setTimeout(initFaultWatch, delay);
    };
    faultWs.onerror = () => {};
  } catch (_) {
    setTimeout(initFaultWatch, 5000);
  }
}

/* ---------------- tabs ---------------- */
function triggerTabEnter(tabEl) {
  tabEl.classList.add("entering");
  // force reflow so animation restarts if re-entering same tab quickly
  void tabEl.offsetWidth;
  clearTimeout(tabEl._enteringTimer);
  tabEl._enteringTimer = setTimeout(() => tabEl.classList.remove("entering"), 520);
}

// programmatic tab switch (same code path as a nav click)
function switchToTab(name) {
  const btn = document.querySelector(`nav button[data-tab="${name}"]`);
  if (btn) btn.click();
}

const _SWAP_TABS = new Set(["assistant", "chat", "vision", "audio",
                           "embeddings", "decision"]);
let _swapStarting = null;

function _reloadSwapTab(name) {
  if (name === "assistant") return loadAssistant();
  if (name === "chat") return loadChat();
  if (name === "vision") return loadVisionModels();
  if (name === "audio") return loadAudioModels();
  if (name === "embeddings") return loadEmbeddingModels();
  if (name === "decision") return loadDecisionModels();
}

async function ensureSwapUp() {
  if (_swapStarting) return _swapStarting;
  _swapStarting = (async () => {
    let st = {};
    try { st = await api("GET", "/api/swap/status"); } catch (_) {}
    if (st && st.running) return true;
    toast("llama-swap is down — starting it…", "ok");
    try {
      await api("POST", "/api/swap/launch", {});
    } catch (e) {
      toast("llama-swap failed to start: " + (e.message || e), "bad");
      return false;
    }
    for (let i = 0; i < 90; i++) {
      await new Promise(r => setTimeout(r, 2000));
      try { st = await api("GET", "/api/swap/status"); } catch (_) {}
      if (st && st.running) {
        toast("llama-swap is up", "ok");
        return true;
      }
    }
    toast("llama-swap did not come up", "bad");
    return false;
  })().finally(() => { _swapStarting = null; });
  return _swapStarting;
}

document.querySelectorAll("nav button").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tabName = btn.dataset.tab;
    if (!tabName) return;
    const tabEl = $(`#tab-${tabName}`);
    if (!tabEl) return;               // non-tab nav button / stale panel
    document.querySelectorAll("nav button").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
    btn.classList.add("active");
    tabEl.classList.add("active");
    triggerTabEnter(tabEl);
    if (_SWAP_TABS.has(tabName)) {
      ensureSwapUp().then(ok => {
        if (!ok) return;
        if ($(`#tab-${tabName}`)?.classList.contains("active")) {
          try { _reloadSwapTab(tabName); } catch (_) {}
        }
      });
    }
    if (btn.dataset.tab === "dashboard") startAutoRefresh();
    else stopAutoRefresh();
    if (btn.dataset.tab === "machines") { loadMachines(); discoverInit(); }
    if (btn.dataset.tab === "groups") { loadGroups(); renderGroupMachines([]); }
    if (btn.dataset.tab === "visualizer") { initFlowVisualizer(); }
    else { stopFlowVisualizer(); }
    if (btn.dataset.tab === "logs") { initLogsTab(); }
    else { logsDisconnect(); }
    if (btn.dataset.tab === "swapmetrics") smStart(); else smStop();
    if (btn.dataset.tab === "perf") perfStart(); else perfStop();
    if (btn.dataset.tab === "models") {
      loadModels();
      getAppSettings().then(s => {
        $("#scan-path").value = s.model_dir || "store://llm-models";
        const lbl = $("#scan-path-label");
        if (lbl) lbl.textContent = `scanning ${s.model_dir || "store://llm-models"}`;
        if (scanDirty || !$("#scan-results").querySelector(".scan-model")) runScan(scanDirty);
        scanDirty = false;
      });
      startScanRefresh();
    }
    else stopScanRefresh();
    if (btn.dataset.tab === "downloads") {
      initHfBrowse();
      loadDownloads();
    }
    if (btn.dataset.tab === "dljobs") loadDownloads();
    if (btn.dataset.tab !== "downloads" && btn.dataset.tab !== "dljobs") {
      clearInterval(downloadsTimer);
      downloadsTimer = null;
    }
    if (btn.dataset.tab === "chat") loadChat();
    if (btn.dataset.tab === "assistant") loadAssistant();
    if (btn.dataset.tab === "addons-mcp") loadAddonsMcp();
    if (btn.dataset.tab === "addons-skills") loadAddonsSkills();
    if (btn.dataset.tab === "addons-prompts") loadAddonsPrompts();
    if (btn.dataset.tab === "addons-plugins") loadAddonsPlugins();
    if (btn.dataset.tab === "addons-rag") {
      loadMemoryHub();
      if (document.getElementById("memory-viz-canvas")?._vizRaf) startVizActivityPolling();
    } else {
      stopVizActivityPolling();
    }
    if (btn.dataset.tab === "addons-terminal") loadTerminalAddon();
    if (btn.dataset.tab && btn.dataset.tab.startsWith("addons-")) {
      loadAddonCompatibility(tabEl);
    }
    if (btn.dataset.tab === "terminal") initTerminalTab();
    if (btn.dataset.tab === "settings") { loadSettings(); renderThemeGrid(); loadRpcSecurityStatus(); }
    if (btn.dataset.tab === "launch") loadLaunch();
    if (btn.dataset.tab === "servegroups") { loadServeGroups(); renderServeGroupMembers([]); }
    if (btn.dataset.tab === "access") loadAccess();
    if (btn.dataset.tab === "client-config") loadEndpoints();
    if (btn.dataset.tab === "user") {
      loadUser();
      clearInterval(_userTimer);
      _userTimer = setInterval(_userRefreshVisible, 10000);
    } else {
      clearInterval(_userTimer);
      _userTimer = null;
    }
  });
});

let _userTimer = null;

/* ---------------- user page (session + logins) ---------------- */
async function loadUser() {
  const me = window.__me || await api("GET", "/api/auth/me").catch(() => null);
  const line = $("#user-session-line");
  const heroName = $("#user-hero-name");
  const heroSub = $("#user-hero-sub");
  const roleBadge = $("#user-hero-role");
  if (heroName) heroName.textContent = me?.user || me?.name || "console";
  if (heroSub) heroSub.textContent = !me
    ? "not signed in"
    : (me.trust_via === "session-cookie"
        ? `cookie session as "${me.user}"`
        : me.trust_via === "key"
          ? "access key identity (Bearer header)"
          : (me.trust_via === "loopback" ? "console — loopback, no login" : "unauthenticated"));
  if (roleBadge) {
    if (me?.admin) {
      roleBadge.textContent = "admin";
      roleBadge.style.display = "";
      roleBadge.style.background = "var(--accent-dim)";
      roleBadge.style.color = "var(--accent)";
      roleBadge.title = "admin identity — control surfaces open";
    } else if (me?.name && me?.name !== "console") {
      roleBadge.textContent = me.scoped ? "strict user" : "user";
      roleBadge.style.display = "";
      roleBadge.style.background = "var(--surface-dim,#0001)";
      roleBadge.style.color = "var(--muted)";
      roleBadge.title = "identity without admin rights";
    } else roleBadge.style.display = "none";
  }
  // my-model-access card: the LIST AS THIS IDENTITY SEES IT — the strict
  // posture live (admins in strict mode see exactly their grants here)
  try {
    const vis = me ? await api("GET", "/api/models") : [];
    const all = (me && me.admin)
      ? await api("GET", "/api/models?full=1").catch(() => vis) : vis;
    const card = $("#user-models");
    const lineA = $("#user-access-line");
    const hiddenCount = (all.length || 0) - (vis.length || 0);
    if (lineA) lineA.innerHTML = me
      ? `you see <b>${vis.length}</b> of <b>${all.length}</b> catalog models` +
        (hiddenCount > 0 ? ` — <span style="color:var(--muted)">${hiddenCount} hidden by your key's grants / strict chip</span>` : "")
      : "no identity — no models";
    if (card) {
      card.innerHTML = (vis && vis.length)
        ? vis.map(m => `
        <div class="server-chip" title="${escHtml(m.model_id)}">
          <span class="chip-name">${escHtml((m.name || m.model_id || "").slice(0, 24))}</span>
          ${m.decision_type ? '<span class="badge badge-master">dec</span>' : ""}
        </div>`).join("")
        : '<span class="hint">no models granted</span>';
    }
  } catch (err) {
    const lineA = $("#user-access-line");
    if (lineA) lineA.textContent = "model list failed: " + err.message;
  }
  // usage cards (all-time totals + series graph)
  loadUserQuota();
  loadUsageTotals();
  loadUsageSeries("day");

  // my API key card (only when the session resolves to a real key)
  loadMyKey();
  // admin extras (logins CRUD) — hidden unless identity says so
}

async function loadUsageByModel(light = false) {
  /* per-model deep view: one card per model — dial = compute hours
     (de-duplicated vs the decode-speed tab's tok/s dial); totals,
     true avg tok/s, 30-day bars, last-used. light: patch in place. */
  const host = $("#ubm-cards");
  if (!host) return;
  const grid = host.querySelector(".launch-grid");
  if (light && grid && grid.children.length) {
    try {
      const r = await api("GET", "/api/usage/by-model?days=30");
      const mods = {};
      for (const [k, v] of Object.entries(r)) {
        if (k !== "identity" && v && (v.days || v.total)) mods[k] = v;
      }
      const cards = Object.entries(mods).sort((a, b) =>
        (b[1].total?.requests || 0) - (a[1].total?.requests || 0));
      // same count → patch by MODEL ID (not DOM index: sort order can
      // change between polls, which used to write model A's values into
      // model B's card). Count/identity change → full rebuild.
      if (cards.length === grid.children.length) {
        const maxH = Math.max(0.01, ...cards.map(([, x]) =>
          x.total?.hours || 0)) * 1.15;
        let ok = true;
        for (const [m, d] of cards) {
          const card = grid.querySelector(
            `[data-model="${CSS.escape(m)}"]`);
          if (!card) { ok = false; break; }
          const hours = d.total?.hours || 0;
          const sub = card.querySelectorAll(".hint")[0];
          if (sub) sub.innerHTML = _ubmSub(d);
          if (!_gaugePatch(card, hours, maxH, _fmtHours, "total")) {
            ok = false; break;
          }
          const nameEl = card.firstElementChild;
          if (nameEl) nameEl.title = m;
        }
        if (ok) return;
      }
    } catch (err) { /* fall through to full render */ }
  }
  host.innerHTML = "loading…";
  try {
    const r = await api("GET", "/api/usage/by-model?days=30");
    const mods = {};
    for (const [k, v] of Object.entries(r)) {
      if (k === "identity") continue;
      if (v && (v.days || v.total)) mods[k] = v;
    }
    const cards = Object.entries(mods).sort((a, b) =>
      (b[1].total?.requests || 0) - (a[1].total?.requests || 0));
    if (!cards.length) {
      host.innerHTML = '<div class="card gauge-card accent"><span class="hint">no usage recorded yet — every model you use through the gateway gets a card here</span></div>';
      return;
    }
    const maxH = Math.max(0.01, ...cards.map(([, x]) =>
      x.total?.hours || 0)) * 1.15;
    host.innerHTML = `<div class="launch-grid" style="grid-template-columns:repeat(auto-fill,minmax(340px,1fr)); gap:var(--s-3); align-items:stretch">` +
      cards.map(([m, d]) => {
        const t = d.total || {};
        const hours = t.hours || 0;
        return `<div class="card gauge-card accent" data-model="${escHtml(m)}" style="display:flex; flex-direction:column; align-items:center; justify-content:center; padding:8px 10px">
          <div style="font-size:0.95em; font-weight:600; width:100%; text-align:center; overflow:hidden; text-overflow:ellipsis" title="${escHtml(m)}">${escHtml(m.length > 30 ? m.slice(0,29) + "…" : m)}</div>
          ${_gaugeSkel(hours, maxH, "accent", _fmtHours, "compute time", "", "total")}
          <div class="hint" style="width:100%; text-align:center; margin-top:2px">${_ubmSub(d)}</div>
        </div>`;
      }).join("") + `</div>`;
  } catch (err) {
    host.textContent = "by-model failed: " + err.message;
  }
}

function _ubmSub(d) {
  const t = d.total || {};
  const spd = d.avg_spd
    ? ` · <b>${d.avg_spd} tok/s avg</b>${d.peak_spd ? ` · peak ${d.peak_spd} tok/s` : ""}`
    : (d.peak_spd ? ` · peak ${d.peak_spd} tok/s` : "");
  return `${t.requests||0} req · ${_fmtTok(t.tok_out||0)} out · ` +
    `${_fmtTok(t.tok_in||0)} in${spd}` +
    `${t.errors ? ` · <span style="color:var(--warn)">${t.errors} err</span>` : ""}`;
}

function _fmtReset(sec) {
  sec = Math.max(0, Number(sec) || 0);
  if (sec >= 86400) return `${Math.ceil(sec / 86400)}d`;
  if (sec >= 3600) return `${Math.ceil(sec / 3600)}h`;
  if (sec >= 60) return `${Math.ceil(sec / 60)}m`;
  return `${Math.max(1, Math.round(sec))}s`;
}

async function loadUserQuota() {
  const grid = $("#user-quota-grid");
  const line = $("#user-quota-line");
  if (!grid) return;
  try {
    const r = await api("GET", "/api/usage/quota");
    const lim = r.limits || {};
    const hasLimits = ["day", "week", "month"].some(p => (lim[p] || 0) > 0);
    if (line) line.textContent = hasLimits ? "enforced per access key" : "unlimited";
    grid.innerHTML = ["day", "week", "month"].map(p => {
      const w = (r.windows || {})[p] || {};
      const used = w.used || 0;
      const max = w.limit || 0;
      const pct = max > 0 ? Math.min(100, 100 * used / max) : 0;
      const color = max > 0 && used >= max ? "var(--bad,#d33)"
        : max > 0 && used >= max * 0.8 ? "var(--warn,#c60)"
        : "var(--accent,#08f)";
      const bar = max > 0
        ? `<div style="height:6px;border-radius:99px;background:var(--surface-dim,#0003);overflow:hidden;margin:8px 0 5px"><div style="height:100%;width:${pct.toFixed(1)}%;background:${color}"></div></div>`
        : `<div style="height:6px;border-radius:99px;background:var(--surface-dim,#0003);margin:8px 0 5px"></div>`;
      return `<div class="card" style="padding:10px 12px">
        <div style="display:flex;justify-content:space-between;gap:8px;align-items:baseline">
          <strong style="text-transform:capitalize">${p}</strong>
          <span class="hint">${max > 0 ? `${used} / ${max}` : `${used} / ∞`}</span>
        </div>
        ${bar}
        <div class="hint">${max > 0 ? (used >= max ? "limit reached" : `${max - used} remaining`) : "unlimited"}${w.reset_in != null ? ` · resets in ${_fmtReset(w.reset_in)}` : ""}</div>
      </div>`;
    }).join("");
  } catch (err) {
    grid.innerHTML = `<span class="hint">limits unavailable: ${escHtml(err.message)}</span>`;
  }
}

function _userRefreshVisible() {
  if (document.hidden || !document.querySelector("#tab-user")?.classList.contains("active"))
    return;
  const which = {
    speed: () => loadUsageTotals(true),
    alltime: () => loadUsageTotals(true),
    overtime: () => loadUsageSeries(usagePeriod, true),
    bymodel: () => loadUsageByModel(true),
  };
  for (const [n, fn] of Object.entries(which)) {
    const p = $("#user-pane-" + n);
    if (p && !p.hidden) { fn(); break; }
  }
  loadUserAccessChipsLite();
  loadUserQuota();
}

/* LIGHT update = write into EXISTING nodes only (textContent/attrs);
   the caller's full renderer keeps building first time. To keep this
   maintainable each renderer owns its light path: same data, then
   patch values via data-field hooks. Gauge cards carry data-field
   markers on the value text/arc/peak/sub nodes. */
function _gaugePatch(card, value, max, fmt, note) {
  const svg = card.querySelector("svg");
  if (!svg) return false;
  // value text (3rd text node class gauge-val)
  const val = svg.querySelector("text.gauge-val");
  if (val) val.textContent = fmt(value ?? 0);
  // arc path = 2nd path (track first). A gauge first rendered at value 0
  // has ONLY the track path — create the value path on the first nonzero
  // patch, or fresh usage would never draw an arc until a full rebuild.
  const paths = svg.querySelectorAll("path");
  let arcPath = paths[1];
  if (!arcPath && paths[0]) {
    arcPath = paths[0].cloneNode(false);
    paths[0].parentNode.insertBefore(arcPath, paths[0].nextSibling);
  }
  if (arcPath) {
    const frac = Math.max(0, Math.min(1, value / Math.max(max, 1e-9)));
    // recompute d for the 270° sweep
    const W = 300, H = 175, cx = W/2, cy = H*0.78, R = 105;
    const a0 = Math.PI * 0.75, a1 = Math.PI * 2.25;
    const r1 = a0 + (a1 - a0) * frac;
    const x1 = cx + R * Math.cos(r1), y1 = cy + R * Math.sin(r1);
    const large = (r1 - a0) > Math.PI ? 1 : 0;
    const x0 = cx + R * Math.cos(a0), y0 = cy + R * Math.sin(a0);
    if (frac <= 0) {
      arcPath.setAttribute("opacity", "0");
    } else {
      arcPath.setAttribute("opacity", "0.95");
      arcPath.setAttribute("d", `M ${x0.toFixed(1)} ${y0.toFixed(1)} A ${R} ${R} 0 ${large} 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`);
    }
  }
  let noteEl = svg.querySelector("text.gauge-note");
  if (!noteEl) noteEl = [...svg.querySelectorAll("text")].find(
    t => t.textContent.startsWith("peak"));
  if (noteEl) {
    let noteText;
    if (note === undefined) noteText = `peak ${fmt(max)}`;
    else if (note === null) noteText = "";
    else noteText = typeof note === "function" ? note(max) : String(note);
    noteEl.textContent = noteText;
  }
  return true;
}

async function loadUserAccessChipsLite() {
  try {
    const vis = await api("GET", "/api/models");
    const line = $("#user-access-line");
    if (line) line.textContent =
      `${vis.length} models granted`;
    const grid = $("#user-models");
    if (grid) {
      const want = new Set(vis.map(m => m.model_id));
      const have = new Set([...grid.querySelectorAll("[data-acc-model]")
        .map(c => c.dataset.accModel)]);
      const same = want.size === have.size &&
        [...want].every(x => have.has(x));
      if (!same) {   // grants changed: rebuild chips only (no flicker)
        grid.innerHTML = vis.map(m => `
        <div class="server-chip" data-acc-model="${escHtml(m.model_id)}" title="${escHtml(m.model_id)}">
          <span class="chip-name">${escHtml((m.name || m.model_id || "").slice(0, 24))}</span>
          ${m.decision_type ? '<span class="badge badge-master">dec</span>' : ""}
        </div>`).join("") || '<span class="hint">no models granted</span>';
      }
    }
  } catch (_) {}
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) _userRefreshVisible();
});

function userSubTab(name) {
  for (const n of ["info", "speed", "alltime", "overtime", "bymodel"]) {
    const btn = document.querySelector(`#user-subtabs [data-utab="${n}"]`);
    if (btn) btn.classList.toggle("active", n === name);
    const pane = $("#user-pane-" + n);
    if (pane) pane.hidden = n !== name;
  }
  // lazy per-pane loads on first open
  if (name === "speed" || name === "alltime") loadUsageTotals();
  if (name === "speed") loadDecodeSpeed();
  if (name === "overtime") loadUsageSeries(usagePeriod);
  if (name === "bymodel") loadUsageByModel();
}
document.querySelectorAll("#user-subtabs [data-utab]").forEach(b => {
  b.addEventListener("click", () => userSubTab(b.dataset.utab));
});

on("#user-pair-qr", "click", async () => {
  const box = $("#user-pair-box");
  try {
    const r = await api("POST", "/api/companion/pair", {});
    $("#user-pair-img").src = `/api/companion/pair/${encodeURIComponent(r.code)}/qr.svg`;
    $("#user-pair-link").textContent = r.pair_url || "";
    $("#user-pair-open").href = r.pair_url || "#";
    box.hidden = false;
  } catch (e) {
    toast("Could not create pairing QR: " + (e.message || e), "bad");
  }
});
on("#user-logout", "click", doLogout);

/* ---------------- access (per-IP model visibility) ----------------
   My-key card: the admin session's raw access key + copy button — the
   list endpoints mask tokens by design, so this is the one sanctioned
   copy path (server refuses console-only/non-admin asks with 404). */
async function loadMyKey() {
  const card = $("#acc-my-key-card");
  if (!card) return;
  try {
    const k = await api("GET", "/api/auth/my-key");
    $("#acc-my-key").textContent = k.key;
    card.hidden = false;
  } catch (_) {
    // console-only session or non-admin: the raw key isn't yours to copy
    card.hidden = true;
  }
}

on("#acc-edit-key-copy", "click", async () => {
  try {
    await copyText($("#acc-edit-key").textContent);
    toast("key copied", "ok");
  } catch (_) { toast("select the key and Ctrl+C", "bad"); }
});
on("#acc-my-key-copy", "click", async () => {
  try {
    await copyText($("#acc-my-key").textContent);
    toast("key copied", "ok");
  } catch (_) { toast("clipboard unavailable — click the key text and Ctrl+C", "bad"); }
});
   // selected model tokens (model_id for whole-model, model_id--variant
// for a single variant) — mirrors the launch-grid card selection idiom
let accessModelSel = new Set();

function renderAccessModelGrid(models, selectedTokens) {
  const grid = $("#acc-model-grid");
  if (!grid) return;
  accessModelSel = new Set(selectedTokens || []);
  const cells = [];
  for (const m of models) {
    // EXACT-grant semantics: the model card grants the base entry ONLY;
    // each variant card grants that exact variant (variants visible to
    // the view iff their own token is in the allowlist)
    const mid = m.model_id;
    const on = accessModelSel.has(mid);
    cells.push(`
    <div class="server-chip acc-model-card${on ? " sel" : ""}" data-acc-model="${escHtml(mid)}"${!m.variants?.length ? '' : ' data-has-variants="1"'}>
      <input type="checkbox" ${on ? "checked" : ""} tabindex="-1">
      <span class="chip-name">${escHtml(m.name || mid)}</span>
        <span class="chip-sub">${escHtml((m.base_path||"").split("/").pop().slice(0, 22))}${(m.variants||[]).length ? ` · ${(m.variants).length} variants` : ""}</span>
    </div>`);
    for (const v of (m.variants||[])) {
      const lab = (v.label||"").trim(); if (!lab) continue;
      const tok = `${mid}--${lab}`;
      const von = accessModelSel.has(tok);
      cells.push(`
      <div class="server-chip acc-model-card${von ? " sel" : ""}" data-acc-variant="${escHtml(tok)}" style="margin-left:14px; opacity:0.9">
        <input type="checkbox" ${von ? "checked" : ""} tabindex="-1">
        <span class="chip-name" title="${escHtml(tok)}">${escHtml(v.name || tok)}</span>
        <span class="chip-sub">variant · ${escHtml(lab)}</span>
      </div>`);
    }
  }
  grid.innerHTML = cells.join("") || '<span class="hint">no models configured</span>';
  grid.querySelectorAll("[data-acc-model]").forEach(card => {
    card.onclick = () => {
      const tok = card.dataset.accModel;
      const cb = card.querySelector("input");
      // EXACT grants now: toggling the model card does NOT touch its
      // variant picks — each card is its own independent grant
      if (cb.checked) { accessModelSel.delete(tok); cb.checked = false; card.classList.remove("sel"); }
      else { accessModelSel.add(tok); cb.checked = true; card.classList.add("sel"); }
    };
  });
  grid.querySelectorAll("[data-acc-variant]").forEach(card => {
    card.onclick = () => {
      const tok = card.dataset.accVariant;
      const cb = card.querySelector("input");
      // EXACT grants: variant toggle only adds/removes its own token —
      // the base model card is unaffected either way
      if (cb.checked) {
        accessModelSel.delete(tok); cb.checked = false; card.classList.remove("sel");
      } else {
        accessModelSel.add(tok); cb.checked = true; card.classList.add("sel");
      }
    };
  });
}

function accessViewPayload() {
  const ips = $("#acc-vw-ips").value.split("\n").map(s => s.trim()).filter(Boolean);
  return { ips, models: [...accessModelSel] };
}

let accessLoaded = false;
async function loadAccess() {
  const who = $("#access-whoami");
  let w = null;
  try { w = await api("POST", "/api/views/whoami", {}); } catch (_) {}
  if (w) {
    who.innerHTML = w.admin
      ? `key <b>${escHtml(w.name || "?")}</b> — admin (control access${w.scoped ? `, scoped to ${(w.models||[]).length} models` : ", unscoped"})`
      : w.scoped
        ? `key <b>${escHtml(w.name || "?")}</b> — scoped to ${(w.models||[]).length} models`
        : w.name
          ? `key <b>${escHtml(w.name)}</b> — unscoped (sees everything)`
          : `no key — ${w.trusted ? "console (loopback)" : "open access"}`;
  } else who.textContent = "whoami failed";
  // reveal the tab for trusted consoles AND admin keys
  const btn = $("#tab-btn-access");
  if (btn) btn.hidden = !(w && (w.trusted || w.admin));
  const kr = await api("GET", "/api/views").catch(() => ({ keys: [] }));
  accessAllModels = await api("GET", "/api/models?full=1").catch(() => []);
  accessMcpServers = (await api("GET", "/api/addons/mcp/servers")
    .catch(() => ({ servers: [] }))).servers || [];
  accessSkills = (await api("GET", "/api/addons/skills")
    .catch(() => ({ skills: [] }))).skills || [];
  accessPlugins = (await api("GET", "/api/addons/plugins")
    .catch(() => ({ plugins: [] }))).plugins || [];
  accessPrompts = (await api("GET", "/api/addons/prompts")
    .catch(() => ({ prompts: [] }))).prompts || [];
  accessQdrant = (await api("GET", "/api/addons/qdrant/collections")
    .catch(() => ({ collections: [] }))).collections || [];
  accessMemoryPools = (accessQdrant || []).map(n => ({
    id: "qdrant:" + n, label: "Qdrant · " + n, kind: "qdrant" }));
  try {
    const obs = await api("GET", "/api/addons/graph/obsidian/status");
    const v = String((obs && obs.vault_dir) || "");
    if (v) {
      const base = v.split(/[\\/]/).filter(Boolean).pop() || "vault";
      accessMemoryPools.push({ id: "obsidian:" + base,
        label: "Obsidian · " + base, kind: "obsidian" });
    }
  } catch (_) {}
  await renderAccessKeys(kr.keys || []);
  loadAccessGroups();
  loadMyKey();
  accessLoaded = true;
}

let accessAllModels = [];
let accessMcpServers = [];
let accessMcpSel = new Set();
let accessSkills = [];
let accessSkillsSel = new Set();
let accessPlugins = [];
let accessPluginsSel = new Set();
let accessPrompts = [];
let accessPromptsSel = new Set();
let accessQdrant = [];
let accessQdrantSel = new Set();
let accessMemoryPools = [];
let accessMemorySel = new Set();
let accessKeysByMask = {};

async function renderAccessKeys(keys) {
  accessKeysByMask = {};
  for (const k of (keys || [])) accessKeysByMask[k.token_masked] = k;
  const host = $("#acc-views");
  if (!host) return;
  const limText = (lim) => {
    const parts = [];
    for (const p of ["day", "week", "month"]) {
      if (lim && lim[p] > 0) parts.push(`${p[0].toUpperCase()}${p.slice(1)} ${lim[p]}`);
    }
    return parts.length ? parts.join(" · ") : "unlimited";
  };
  host.innerHTML = (keys || []).length
    ? keys.map(k => `
    <div class="server-chip" style="display:flex; gap:8px; align-items:center; margin-bottom:6px">
      <span class="chip-name"><b>${escHtml(k.name)}</b>${k.admin ? ' <span class="badge" style="background:var(--accent-dim);color:var(--accent)">admin</span>' : ""}</span>
      <span class="chip-sub" title="${escHtml((k.models||[]).join(", "))}">${escHtml(k.token_masked)} · ${(k.models||[]).length ? (k.models).length + " model grants" : "unscoped"} · <b>${k.unrestricted === false ? "strict" : "unrestricted"}</b> · <span title="request limits">${escHtml(limText(k.limits))}</span></span>
      <button class="small" data-k-id="${escHtml(k.token_masked)}" data-k-name="${escHtml(k.name)}" data-k-admin="${k.admin ? 1 : 0}" data-k-models="${escHtml((k.models||[]).join(","))}" data-k-mcp="${escHtml((k.mcp_servers||[]).join(","))}" data-k-mcp-restrict="${k.mcp_servers == null ? 0 : 1}" data-k-skills="${escHtml((k.skills||[]).join(","))}" data-k-skills-restrict="${k.skills == null ? 0 : 1}" data-k-qdrant="${escHtml((k.qdrant||[]).join(","))}" data-k-qdrant-restrict="${k.qdrant == null ? 0 : 1}" data-k-obsidian="" data-k-pools="${escHtml((k.memory_pools||[]).join(","))}" data-k-unrestricted="${k.unrestricted === false ? 0 : 1}" data-k-day="${(k.limits||{}).day || 0}" data-k-week="${(k.limits||{}).week || 0}" data-k-month="${(k.limits||{}).month || 0}">Edit</button>
      <button class="small danger" data-k-revoke="${escHtml(k.token_masked)}" data-k-name="${escHtml(k.name)}">Revoke</button>
    </div>`).join("")
    : '<span class="hint">no keys yet — generate one per person/service</span>';
  host.querySelectorAll("[data-k-id]").forEach(btn => {
    btn.onclick = async () => {
      accessLoadIntoEditor({
        token_masked: btn.dataset.kId, name: btn.dataset.kName,
        admin: btn.dataset.kAdmin === "1",
        models: (btn.dataset.kModels || "").split(",").filter(Boolean),
        mcp_servers: btn.dataset.kMcpRestrict === "1"
          ? (btn.dataset.kMcp || "").split(",").filter(Boolean) : null,
        skills: btn.dataset.kSkillsRestrict === "1"
          ? (btn.dataset.kSkills || "").split(",").filter(Boolean) : null,
        plugins: (accessKeysByMask[btn.dataset.kId] || {}).plugins,
        qdrant: btn.dataset.kQdrantRestrict === "1"
          ? (btn.dataset.kQdrant || "").split(",").filter(Boolean) : null,
        mcp_tools: (accessKeysByMask[btn.dataset.kId] || {}).mcp_tools || null,
        mcp_destructive: (accessKeysByMask[btn.dataset.kId] || {}).mcp_destructive !== false,
        obsidian: btn.dataset.kObsidian === "1",
        pools: (btn.dataset.kPools || "").split(",").filter(Boolean),
        unrestricted: btn.dataset.kUnrestricted !== "0",
        limits: {
          day: Number(btn.dataset.kDay || 0) || 0,
          week: Number(btn.dataset.kWeek || 0) || 0,
          month: Number(btn.dataset.kMonth || 0) || 0,
        },
      });
      // reveal + copy affordance (admins hand keys to users/rotate)
      try {
        const r = await api("POST", "/api/views/keys/reveal",
                            {name: btn.dataset.kName});
        const el = $("#acc-edit-key");
        const row = $("#acc-edit-key-row");
        if (el) el.textContent = r.key;
        if (row) row.classList.remove("hidden");
      } catch (_) {}
    };
  });
  host.querySelectorAll("[data-k-revoke]").forEach(btn => {
    btn.onclick = async () => {
      if (!armed(btn, "Revoke")) return;
      try {
        await api("POST", "/api/views/keys/revoke", { name: btn.dataset.kRevoke });
        toast(`key ${btn.dataset.kName} revoked — its clients lose access on next request`, "ok");
        try { sessionStorage.setItem("acc-mode-saved", "1"); } catch (_) {}
        setTimeout(() => window.location.reload(), 600);
      } catch (err) { toast(err.message, "bad"); }
    };
  });
}

/* editing state: masked token "" = new key */
let accessEditingMasked = "";
let accessGroupMode = false;
let accessEditingGroup = "";

function _splitToolPatterns(text) {
  return String(text || "").split(/[\s,]+/).map(s => s.trim()).filter(Boolean);
}

function _loadAccessTools(mcpTools, destructiveAllowed) {
  let allow = [], deny = [];
  if (Array.isArray(mcpTools)) allow = mcpTools;
  else if (mcpTools && typeof mcpTools === "object") {
    allow = Array.isArray(mcpTools.allow) ? mcpTools.allow : [];
    deny = Array.isArray(mcpTools.deny) ? mcpTools.deny : [];
  }
  const a = $("#acc-mcp-tools-allow");
  const d = $("#acc-mcp-tools-deny");
  if (a) a.value = allow.join(", ");
  if (d) d.value = deny.join(", ");
  const cb = $("#acc-mcp-destructive");
  if (cb) {
    cb.checked = destructiveAllowed !== false;
    cb.closest(".hw-chip")?.classList.toggle("active", cb.checked);
  }
}

function _readAccessTools() {
  const allow = _splitToolPatterns($("#acc-mcp-tools-allow")?.value);
  const deny = _splitToolPatterns($("#acc-mcp-tools-deny")?.value);
  const destructive = $("#acc-mcp-destructive")?.checked !== false;
  const mcp_tools = (allow.length || deny.length)
    ? { allow: allow.length ? allow : null, deny }
    : null;
  return { mcp_tools, mcp_destructive: destructive };
}

const _ADDON_GRANTS = [
  ["mcp", "MCP"], ["skills", "Skills"], ["prompts", "Prompts"],
  ["plugins", "Plugins"], ["memory", "Memory"], ["terminal", "Terminals"],
];
const _CATALOG_GRANTS = [
  ["mcp", "MCP registry"], ["skills", "Skills catalog"],
  ["prompts", "Prompt catalog"], ["plugins", "Plugin catalog"],
];

function _renderGrantChecks(hostId, items, selected, prefix) {
  const host = $("#" + hostId);
  if (!host) return;
  const all = selected == null;
  const sel = new Set(all ? items.map(x => x[0]) : selected);
  host.innerHTML = items.map(([id, name]) => `
    <label data-${prefix}-item="${escHtml(id)}"><input type="checkbox" data-${prefix}="${escHtml(id)}" ${sel.has(id) ? "checked" : ""}><span>${escHtml(name)}</span></label>`).join("");
  host.querySelectorAll(`[data-${prefix}]`).forEach(cb => {
    cb.addEventListener("change", () => _syncCatalogChecks());
  });
}

function _renderAppGrants(k) {
  const asst = $("#acc-feature-assistant");
  if (asst) asst.checked = k.assistant === undefined ? true : !!k.assistant;
  _renderGrantChecks("acc-addons-grid", _ADDON_GRANTS, k.addons, "addon");
  _renderGrantChecks("acc-catalogs-grid", _CATALOG_GRANTS, k.catalogs, "catalog");
  _syncCatalogChecks();
}

function _syncCatalogChecks() {
  const addons = new Set([...document.querySelectorAll("[data-addon]:checked")]
    .map(x => x.dataset.addon));
  document.querySelectorAll("#acc-catalogs-grid label").forEach(label => {
    const id = label.dataset.catalogItem;
    const allowed = addons.has(id);
    label.classList.toggle("disabled", !allowed);
    const cb = label.querySelector("input");
    if (cb) { cb.disabled = !allowed; if (!allowed) cb.checked = false; }
  });
}

function _collectAppGrants() {
  return {
    assistant: !!$("#acc-feature-assistant")?.checked,
    addons: [...document.querySelectorAll("[data-addon]:checked")].map(x => x.dataset.addon),
    catalogs: [...document.querySelectorAll("[data-catalog]:checked")].map(x => x.dataset.catalog),
  };
}

function accessLoadIntoEditor(k) {
  const isGroup = !!k.__group;
  accessGroupMode = isGroup;
  accessEditingGroup = isGroup ? String(k.id || "") : "";
  accessEditingMasked = isGroup ? "" : (k.token_masked || "");
  $("#acc-edit-key-row")?.classList.add("hidden");
  $("#acc-group-id-row").hidden = !isGroup;
  $("#acc-key-groups-row").hidden = isGroup;
  if (isGroup && $("#acc-group-id")) $("#acc-group-id").value = k.id || "";
  $("#acc-vw-name").value = k.name || "";
  const groupsEl = $("#acc-key-groups");
  if (groupsEl) {
    const kk = accessKeysByMask[k.token_masked] || {};
    groupsEl.value = (kk.groups || k.groups || []).join(", ");
  }
  $("#acc-key-admin").value = k.admin ? "true" : "false";
  $("#acc-key-unrestricted").value =
    (k.unrestricted === undefined ? true : !!k.unrestricted) ? "true" : "false";
  const lim = k.limits || {};
  for (const p of ["day", "week", "month"]) {
    const el = $("#acc-limit-" + p);
    if (el) el.value = lim[p] > 0 ? lim[p] : "";
  }
  syncKeyEditorChips();
  renderAccessModelGrid(accessAllModels, k.models || []);
  const mrestrict = $("#acc-mcp-restrict");
  if (mrestrict) mrestrict.value = k.mcp_servers != null ? "true" : "false";
  accessMcpSel = new Set(k.mcp_servers || []);
  renderAccessMcpGrid(accessMcpServers, k.mcp_servers || []);
  syncMcpAccessChips();
  _loadAccessTools(k.mcp_tools, k.mcp_destructive !== false);
  const srestrict = $("#acc-skills-restrict");
  if (srestrict) srestrict.value = k.skills != null ? "true" : "false";
  accessSkillsSel = new Set(k.skills || []);
  renderAccessSkillsGrid(accessSkills, k.skills || []);
  syncSkillsAccessChips();
  const prestrict = $("#acc-plugins-restrict");
  if (prestrict) prestrict.value = k.plugins != null ? "true" : "false";
  accessPluginsSel = new Set(k.plugins || []);
  renderAccessPluginsGrid(accessPlugins, k.plugins || []);
  syncPluginsAccessChips();
  const prrestrict = $("#acc-prompts-restrict");
  if (prrestrict) prrestrict.value = k.prompts != null ? "true" : "false";
  accessPromptsSel = new Set(k.prompts || []);
  renderAccessPromptsGrid(accessPrompts, k.prompts || []);
  syncPromptsAccessChips();
  const qAll = !k.qdrant || k.qdrant.includes("*");
  const poolsAll = !k.pools || k.pools.includes("*");
  const memRestrict = $("#acc-memory-restrict");
  if (memRestrict) memRestrict.value = poolsAll ? "false" : "true";
  const psel = poolsAll ? [] : (k.pools || []);
  accessMemorySel = new Set(psel);
  renderAccessMemoryGrid(accessMemoryPools, psel);
  syncMemoryAccessChips();
  _renderAppGrants(k);
  $("#acc-key-generate").textContent = isGroup ? "Save group"
    : (accessEditingMasked ? "Save changes" : "Generate key");
  $("#acc-key-generate").hidden = false;
  toast(isGroup ? `editing group ${k.id || "(new)"}`
    : (accessEditingMasked ? `editing key ${k.name}` : "new key: pick models, then Generate"), "ok");
}

const _ACC_STEPS = ["basic", "apps", "models", "tools", "memory"];
let _accStep = "basic";

function _accOpenEditor(title) {
  const card = $("#acc-editor-card");
  const body = $("#acc-key-modal-body");
  if (!card || !body) return;
  if (card.parentElement !== body) body.appendChild(card);
  card.hidden = false;
  const actions = card.querySelector(".actions");
  if (actions) actions.style.display = "none";
  $("#acc-key-modal-title").innerHTML =
    `<i class="fa-solid fa-key"></i> ${escHtml(title || "Edit key")}`;
  $("#acc-key-modal")?.classList.remove("hidden");
  $("#acc-key-modal")?.setAttribute("aria-hidden", "false");
  _accShowStep("basic");
  setTimeout(() => $("#acc-vw-name")?.focus(), 0);
}

function _accCloseEditor() {
  const m = $("#acc-key-modal");
  if (!m) return;
  m.classList.add("hidden");
  m.setAttribute("aria-hidden", "true");
}

function _accShowStep(step) {
  _accStep = _ACC_STEPS.includes(step) ? step : "basic";
  const show = {
    basic: ["#acc-basic-fields"],
    apps: ["#acc-apps-card"],
    models: ["#acc-models-card"],
    tools: ["#acc-mcp-card", "#acc-skills-card", "#acc-prompts-card", "#acc-plugins-card"],
    memory: ["#acc-memory-card"],
  }[_accStep];
  const all = ["#acc-basic-fields", "#acc-apps-card", "#acc-models-card",
    "#acc-mcp-card", "#acc-skills-card", "#acc-prompts-card", "#acc-plugins-card", "#acc-memory-card"];
  all.forEach((sel) => { const el = $(sel); if (el) el.hidden = true; });
  show.forEach((sel) => { const el = $(sel); if (el) el.hidden = false; });
  document.querySelectorAll("#acc-key-steps [data-acc-step]").forEach((b) =>
    b.classList.toggle("active", b.dataset.accStep === _accStep));
  const i = _ACC_STEPS.indexOf(_accStep);
  const prev = $("#acc-key-prev"), next = $("#acc-key-next");
  if (prev) prev.disabled = i <= 0;
  if (next) {
    next.disabled = i >= _ACC_STEPS.length - 1;
    next.textContent = i >= _ACC_STEPS.length - 1 ? "Done" : "Next";
  }
}

/* key editor chip pairs — Admin/User + Unrestricted/Strict, the 2x2
   identity grid; hidden inputs carry the state for save */
function syncKeyEditorChips() {
  const admin = $("#acc-key-admin")?.value === "true";
  const unres = $("#acc-key-unrestricted")?.value !== "false";
  document.querySelectorAll("#chips-key-admin .hw-chip").forEach(b =>
    b.classList.toggle("active",
      b.dataset.value === (admin ? "admin" : "user")));
  document.querySelectorAll("#chips-key-visibility .hw-chip").forEach(b =>
    b.classList.toggle("active",
      b.dataset.value === (unres ? "unrestricted" : "strict")));
  // relevance hint: model grants only matter in strict mode
  const grantsCard = $("#acc-model-grid")?.closest(".card");
  if (grantsCard) grantsCard.style.opacity = (unres && !admin) || (!unres) ? "" : "0.45";
}

function syncMcpAccessChips() {
  const restricted = $("#acc-mcp-restrict")?.value === "true";
  document.querySelectorAll("#chips-mcp-access .hw-chip").forEach(b =>
    b.classList.toggle("active",
      b.dataset.value === (restricted ? "selected" : "all")));
  const grid = $("#acc-mcp-grid");
  if (grid) {
    grid.style.opacity = restricted ? "1" : "0.5";
    grid.style.pointerEvents = restricted ? "" : "none";
  }
}

function syncSkillsAccessChips() {
  const restricted = $("#acc-skills-restrict")?.value === "true";
  document.querySelectorAll("#chips-skills-access .hw-chip").forEach(b =>
    b.classList.toggle("active",
      b.dataset.value === (restricted ? "selected" : "all")));
  const grid = $("#acc-skills-grid");
  if (grid) {
    grid.style.opacity = restricted ? "1" : "0.5";
    grid.style.pointerEvents = restricted ? "" : "none";
  }
}

function syncPluginsAccessChips() {
  const restricted = $("#acc-plugins-restrict")?.value === "true";
  document.querySelectorAll("#chips-plugins-access .hw-chip").forEach(b =>
    b.classList.toggle("active",
      b.dataset.value === (restricted ? "selected" : "all")));
  const grid = $("#acc-plugins-grid");
  if (grid) {
    grid.style.opacity = restricted ? "1" : "0.5";
    grid.style.pointerEvents = restricted ? "" : "none";
  }
}

function syncPromptsAccessChips() {
  const restricted = $("#acc-prompts-restrict")?.value === "true";
  document.querySelectorAll("#chips-prompts-access .hw-chip").forEach(b =>
    b.classList.toggle("active",
      b.dataset.value === (restricted ? "selected" : "all")));
  const grid = $("#acc-prompts-grid");
  if (grid) {
    grid.style.opacity = restricted ? "1" : "0.5";
    grid.style.pointerEvents = restricted ? "" : "none";
  }
}

function syncQdrantAccessChips() {
  const restricted = $("#acc-qdrant-restrict")?.value === "true";
  document.querySelectorAll("#chips-qdrant-access .hw-chip").forEach(b =>
    b.classList.toggle("active",
      b.dataset.value === (restricted ? "selected" : "all")));
  const grid = $("#acc-qdrant-grid");
  if (grid) {
    grid.style.opacity = restricted ? "1" : "0.5";
    grid.style.pointerEvents = restricted ? "" : "none";
  }
}

function wireKeyEditorChips() {
  document.querySelectorAll("#chips-key-admin .hw-chip").forEach(b => {
    b.addEventListener("click", () => {
      const el = $("#acc-key-admin");
      if (el) el.value = b.dataset.value === "admin" ? "true" : "false";
      syncKeyEditorChips();
    });
  });
  document.querySelectorAll("#chips-key-visibility .hw-chip").forEach(b => {
    b.addEventListener("click", () => {
      const el = $("#acc-key-unrestricted");
      if (el) el.value = b.dataset.value === "unrestricted" ? "true" : "false";
      syncKeyEditorChips();
    });
  });
  document.querySelectorAll("#chips-mcp-access .hw-chip").forEach(b => {
    b.addEventListener("click", () => {
      const el = $("#acc-mcp-restrict");
      if (el) el.value = b.dataset.value === "selected" ? "true" : "false";
      syncMcpAccessChips();
    });
  });
  document.querySelectorAll("#chips-skills-access .hw-chip").forEach(b => {
    b.addEventListener("click", () => {
      const el = $("#acc-skills-restrict");
      if (el) el.value = b.dataset.value === "selected" ? "true" : "false";
      syncSkillsAccessChips();
    });
  });
  document.querySelectorAll("#chips-plugins-access .hw-chip").forEach(b => {
    b.addEventListener("click", () => {
      const el = $("#acc-plugins-restrict");
      if (el) el.value = b.dataset.value === "selected" ? "true" : "false";
      syncPluginsAccessChips();
    });
  });
  document.querySelectorAll("#chips-prompts-access .hw-chip").forEach(b => {
    b.addEventListener("click", () => {
      const el = $("#acc-prompts-restrict");
      if (el) el.value = b.dataset.value === "selected" ? "true" : "false";
      syncPromptsAccessChips();
    });
  });
  document.querySelectorAll("#chips-memory-access .hw-chip").forEach(b => {
    b.addEventListener("click", () => {
      const el = $("#acc-memory-restrict");
      if (el) el.value = b.dataset.value === "selected" ? "true" : "false";
      syncMemoryAccessChips();
    });
  });
  document.querySelectorAll("#chips-qdrant-access .hw-chip").forEach(b => {
    b.addEventListener("click", () => {
      const el = $("#acc-qdrant-restrict");
      if (el) el.value = b.dataset.value === "selected" ? "true" : "false";
      syncQdrantAccessChips();
    });
  });
}
/* EXACT-grant grid: model card = base entry token; variant card = its
   own token; independent selections, no cascading */
function renderAccessModelGrid(models, selectedTokens) {
  const grid = $("#acc-model-grid");
  if (!grid) return;
  accessModelSel = new Set(selectedTokens || []);
  const cells = [];
  for (const m of models) {
    const mid = m.model_id;
    const on = accessModelSel.has(mid);
    cells.push(`
    <div class="server-chip acc-model-card${on ? " sel" : ""}" data-acc-model="${escHtml(mid)}">
      <input type="checkbox" ${on ? "checked" : ""} tabindex="-1">
      <span class="chip-name">${escHtml(m.name || mid)}</span>
        <span class="chip-sub">${escHtml((m.base_path||"").split("/").pop().slice(0, 22))}${(m.variants||[]).length ? ` · ${(m.variants).length} variants` : ""}</span>
    </div>`);
    for (const v of (m.variants||[])) {
      const lab = (v.label||"").trim(); if (!lab) continue;
      const tok = `${mid}--${lab}`;
      const von = accessModelSel.has(tok);
      cells.push(`
      <div class="server-chip acc-model-card${von ? " sel" : ""}" data-acc-variant="${escHtml(tok)}" style="margin-left:14px; opacity:0.9">
        <input type="checkbox" ${von ? "checked" : ""} tabindex="-1">
        <span class="chip-name" title="${escHtml(tok)}">${escHtml(v.name || tok)}</span>
        <span class="chip-sub">variant · ${escHtml(lab)}</span>
      </div>`);
    }
  }
  grid.innerHTML = cells.join("") || '<span class="hint">no models configured</span>';
  grid.querySelectorAll("[data-acc-model]").forEach(card => {
    card.onclick = () => {
      const tok = card.dataset.accModel;
      const cb = card.querySelector("input");
      if (cb.checked) { accessModelSel.delete(tok); cb.checked = false; card.classList.remove("sel"); }
      else { accessModelSel.add(tok); cb.checked = true; card.classList.add("sel"); }
    };
  });
  grid.querySelectorAll("[data-acc-variant]").forEach(card => {
    card.onclick = () => {
      const tok = card.dataset.accVariant;
      const cb = card.querySelector("input");
      if (cb.checked) { accessModelSel.delete(tok); cb.checked = false; card.classList.remove("sel"); }
      else { accessModelSel.add(tok); cb.checked = true; card.classList.add("sel"); }
    };
  });
}

on("#acc-key-new", "click", () => {
  accessLoadIntoEditor({});
  _accOpenEditor("New key");
});
on("#acc-key-modal-close", "click", _accCloseEditor);
on("#acc-key-modal-backdrop", "click", _accCloseEditor);
on("#acc-key-prev", "click", () => {
  const i = _ACC_STEPS.indexOf(_accStep);
  if (i > 0) _accShowStep(_ACC_STEPS[i - 1]);
});
on("#acc-key-next", "click", () => {
  const i = _ACC_STEPS.indexOf(_accStep);
  if (i < _ACC_STEPS.length - 1) _accShowStep(_ACC_STEPS[i + 1]);
});
on("#acc-key-save", "click", () => $("#acc-key-generate")?.click());
document.querySelectorAll("#acc-key-steps [data-acc-step]").forEach((b) =>
  b.addEventListener("click", () => _accShowStep(b.dataset.accStep)));
async function _accessEditKeyFromMask(mask, name) {
  const k = accessKeysByMask[mask];
  if (!k) return;
  accessLoadIntoEditor({
    token_masked: mask, name: name || k.name,
    admin: !!k.admin, models: k.models || [],
    mcp_servers: k.mcp_servers ?? null,
    skills: k.skills ?? null,
    prompts: k.prompts ?? null,
    plugins: k.plugins ?? null,
    qdrant: k.qdrant ?? null,
    mcp_tools: k.mcp_tools || null,
    mcp_destructive: k.mcp_destructive !== false,
    pools: k.memory_pools || [],
    groups: k.groups || [],
    assistant: k.assistant !== false,
    addons: k.addons ?? null,
    catalogs: k.catalogs ?? null,
    unrestricted: k.unrestricted !== false,
    limits: k.limits || {},
  });
  _accOpenEditor("Edit key " + (name || k.name || ""));
  try {
    const r = await api("POST", "/api/views/keys/reveal", {name: name || k.name});
    if ($("#acc-edit-key")) $("#acc-edit-key").textContent = r.key;
    $("#acc-edit-key-row")?.classList.remove("hidden");
  } catch (_) {}
}

async function _accessRevokeKey(mask, name) {
  if (!confirm("Revoke " + (name || mask) + "? Its clients lose access on the next request.")) return;
  try {
    await api("POST", "/api/views/keys/revoke", {name: mask});
    toast("key revoked", "ok");
    setTimeout(() => window.location.reload(), 500);
  } catch (e) { toast(e.message || "revoke failed", "bad"); }
}

function _accessKeyRow(k) {
  return `<div class="server-chip" style="display:flex; gap:8px; align-items:center; margin:6px 0">
    <span class="chip-name"><b>${escHtml(k.name)}</b>${k.admin ? ' <span class="badge" style="background:var(--accent-dim);color:var(--accent)">admin</span>' : ""}</span>
    <span class="chip-sub">${escHtml(k.token_masked)} · ${(k.models || []).length ? (k.models.length + " model grants") : "unscoped"} · <b>${k.unrestricted === false ? "strict" : "unrestricted"}</b></span>
    <span style="flex:1"></span>
    <button class="small" data-key-edit="${escHtml(k.token_masked)}" data-key-name="${escHtml(k.name)}">Edit</button>
    <button class="small danger" data-key-revoke="${escHtml(k.token_masked)}" data-key-name="${escHtml(k.name)}">Revoke</button>
  </div>`;
}

async function loadAccessGroups() {
  try {
    const r = await api("GET", "/api/views/groups");
    const groups = r.groups || [];
    window._accessGroups = Object.fromEntries(groups.map(g => [g.id, g]));
    const keys = Object.values(accessKeysByMask || {});
    const host = $("#acc-groups");
    if (host) {
      const groupHtml = groups.map(g => {
        const members = keys.filter(k => (k.groups || []).includes(g.id));
        return `<div class="card" style="margin:8px 0; padding:12px">
          <div class="row" style="align-items:center; gap:8px; flex-wrap:wrap">
            <div style="flex:1"><b>${escHtml(g.name || g.id)}</b> <span class="hint">${escHtml(g.id)} · ${members.length} member${members.length === 1 ? "" : "s"}</span></div>
            <button class="small" data-group-add-key="${escHtml(g.id)}">New key here</button>
            <button class="small" data-group-edit="${escHtml(g.id)}">Edit group</button>
            <button class="small danger" data-group-delete="${escHtml(g.id)}">Delete</button>
          </div>
          <div>${members.length ? members.map(_accessKeyRow).join("") : '<span class="hint">No keys in this group.</span>'}</div>
        </div>`;
      }).join("");
      const grouped = new Set();
      for (const g of groups) for (const k of keys) if ((k.groups || []).includes(g.id)) grouped.add(k.token_masked);
      const loose = keys.filter(k => !grouped.has(k.token_masked));
      host.innerHTML = groupHtml + `<div class="card" style="margin:8px 0; padding:12px">
        <div class="row" style="align-items:center; gap:8px"><b style="flex:1">Ungrouped keys</b></div>
        <div>${loose.length ? loose.map(_accessKeyRow).join("") : '<span class="hint">None.</span>'}</div>
      </div>`;
      host.querySelectorAll("[data-key-edit]").forEach(b => b.onclick = () => _accessEditKeyFromMask(b.dataset.keyEdit, b.dataset.keyName));
      host.querySelectorAll("[data-key-revoke]").forEach(b => b.onclick = () => _accessRevokeKey(b.dataset.keyRevoke, b.dataset.keyName));
      host.querySelectorAll("[data-group-edit]").forEach(b => {
        b.onclick = () => {
          const g = (window._accessGroups || {})[b.dataset.groupEdit];
          if (!g) return;
          const grants = g.grants || {};
          accessLoadIntoEditor(Object.assign({}, grants, {
            __group: true, id: g.id, name: g.name || g.id,
            pools: grants.memory_pools || ["*"],
          }));
          _accOpenEditor("Edit group " + g.id);
        };
      });
      host.querySelectorAll("[data-group-delete]").forEach(b => {
        b.onclick = async () => {
          if (!confirm("Delete group " + b.dataset.groupDelete + "?")) return;
          try {
            await api("DELETE", "/api/views/groups/" + encodeURIComponent(b.dataset.groupDelete));
            toast("group deleted", "ok");
            loadAccessGroups();
          } catch (e) { toast(e.message || "group delete failed", "bad"); }
        };
      });
      host.querySelectorAll("[data-group-add-key]").forEach(b => {
        b.onclick = () => {
          accessLoadIntoEditor({groups: [b.dataset.groupAddKey]});
          _accOpenEditor("New key in " + b.dataset.groupAddKey);
        };
      });
    }
    return groups;
  } catch (_) { return []; }
}

on("#acc-group-new", "click", () => {
  accessLoadIntoEditor({
    __group: true, id: "", name: "", models: [], mcp_servers: null,
    skills: null, prompts: null, plugins: null, memory_pools: ["*"],
    assistant: true, addons: null, catalogs: null,
    admin: false, limits: {},
  });
  _accOpenEditor("New group");
});

on("#acc-key-generate", "click", async () => {
  const name = $("#acc-vw-name").value.trim();
  if (accessGroupMode) {
    const gid = String($("#acc-group-id")?.value || "").trim();
    if (!gid) { toast("group id required", "bad"); return; }
    const limits = {};
    for (const p of ["day", "week", "month"]) {
      const n = Number($("#acc-limit-" + p)?.value || 0) || 0;
      if (n > 0) limits[p] = n;
    }
    const { mcp_tools, mcp_destructive } = _readAccessTools();
    const appGrants = _collectAppGrants();
    const grants = {
      name,
      ...appGrants,
      models: [...accessModelSel],
      mcp_servers: $("#acc-mcp-restrict")?.value === "true" ? [...accessMcpSel] : null,
      mcp_tools,
      mcp_destructive,
      skills: $("#acc-skills-restrict")?.value === "true" ? [...accessSkillsSel] : null,
      prompts: $("#acc-prompts-restrict")?.value === "true" ? [...accessPromptsSel] : null,
      plugins: $("#acc-plugins-restrict")?.value === "true" ? [...accessPluginsSel] : null,
      memory_pools: $("#acc-memory-restrict")?.value === "true" ? [...accessMemorySel] : ["*"],
      admin: $("#acc-key-admin")?.value === "true",
      limits,
    };
    try {
      await api("POST", "/api/views/groups/" + encodeURIComponent(gid), grants);
      toast("group saved", "ok");
      _accCloseEditor();
      loadAccessGroups();
    } catch (e) { toast(e.message || "group save failed", "bad"); }
    return;
  }
  const models = [...accessModelSel];
  const admin = $("#acc-key-admin")?.value === "true";
  const unrestricted = $("#acc-key-unrestricted")?.value !== "false";
  const limits = {};
  for (const p of ["day", "week", "month"]) {
    const n = Number($("#acc-limit-" + p)?.value || 0) || 0;
    if (n > 0) limits[p] = n;
  }
  const mcp_servers = $("#acc-mcp-restrict")?.value === "true" ? [...accessMcpSel] : null;
  const { mcp_tools, mcp_destructive } = _readAccessTools();
  const skills = $("#acc-skills-restrict")?.value === "true" ? [...accessSkillsSel] : null;
  const plugins = $("#acc-plugins-restrict")?.value === "true" ? [...accessPluginsSel] : null;
  const promptsSel = $("#acc-prompts-restrict")?.value === "true" ? [...accessPromptsSel] : null;
  const memory_pools = $("#acc-memory-restrict")?.value === "true" ? [...accessMemorySel] : ["*"];
  const groups = String($("#acc-key-groups")?.value || "").split(/[\s,]+/).filter(Boolean);
  const appGrants = _collectAppGrants();
  try {
    if (accessEditingMasked) {
      await api("POST", `/api/views/keys/${encodeURIComponent(accessEditingMasked)}/update`, { name, ...appGrants, models, mcp_servers, mcp_tools, mcp_destructive, skills, prompts: promptsSel, plugins, memory_pools, groups, admin, unrestricted, limits });
      toast(`key ${name} updated — refreshing…`, "ok");
    } else {
      const r = await api("POST", "/api/views/keys/generate", { name, ...appGrants, models, mcp_servers, mcp_tools, mcp_destructive, skills, prompts: promptsSel, plugins, memory_pools, groups, admin, unrestricted, limits });
      // the ONE time the raw token is shown — modal with copy button
      $("#acc-new-token").textContent = r.token;
      $("#acc-token-modal").classList.remove("hidden");
      $("#acc-vw-name").value = r.name;
      toast(`key ${r.name} generated`, "ok");
    }
    try { sessionStorage.setItem("acc-mode-saved", "1"); } catch (_) {}
    setTimeout(() => window.location.reload(), accessEditingMasked ? 600 : 60);
  } catch (err) { toast(err.message, "bad"); }
});

on("#acc-token-copy", "click", async () => {
  try { await copyText($("#acc-new-token").textContent); toast("token copied", "ok"); }
  catch (_) { toast("clipboard unavailable — select and copy manually", "bad"); }
});

on("#acc-token-close", "click", () => $("#acc-token-modal").classList.add("hidden"));

/* key modal: paste an existing key to adopt it into this browser */
on("#acc-key-set", "click", () => {
  const el = document.getElementById("acc-key-input");
  setAccessKey(el ? el.value : "");
  toast("key stored in this browser", "ok");
  setTimeout(() => window.location.reload(), 400);
});

on("#acc-test-go", "click", async () => {
  const tok = $("#acc-test-ip").value.trim();
  const out = $("#acc-test-out");
  if (!tok) { toast("key required", "bad"); return; }
  out.hidden = false;
  out.textContent = "checking…";
  try {
    // exact visibility decision server-side for that KEY: whoami's
    // X-Diag-IP header now carries a key to simulate (never forwarded)
    const r = await fetch("/api/views/whoami", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Diag-IP": tok },
      body: "{}",
    });
    const j = await r.json();
    if (j.unknown_key) {
      out.textContent = `key ${tok.slice(0, 8)}… → unknown (client gets: private gate closed, all non-private models visible)`;
    } else if (j.admin) {
      const grants = j.scoped
        ? ` (visibility scoped to:\n${(j.models||[]).map(m => "    - " + m).join("\n")})`
        : ", unscoped";
      out.textContent = `key ${j.name} → admin${grants}`;
    } else if (j.scoped) {
      const list = (j.models || []).map(m => "    - " + m).join("\n");
      out.textContent = `key ${j.name} → scoped:\n  sees ONLY:\n${list || "    (nothing)"}`;
    } else {
      out.textContent = `key ${j.name || tok.slice(0, 8) + "…"} → unscoped (sees everything)`;
    }
  } catch (err) { out.textContent = "ERR " + err.message; }
});

/* ── sidebar section accordions ─────────────────────────────────
   Collapse any nav section; state persists per section (localStorage).
   The section holding the ACTIVE tab is always auto-expanded. */
function navCollapseInit() {
  document.querySelectorAll(".nav-sec.collapsible").forEach(sec => {
    const btn = sec.querySelector(".nav-collapse-btn");
    if (!btn) return;
    const label = sec.querySelector(".nav-label")?.textContent.trim() || "";
    const KEY = "nav-sec-" + label;
    let open = (localStorage.getItem(KEY) ?? "1") === "1";
    if ([...document.querySelectorAll("nav .nav-sec.collapsible")]
        .some(s => s.contains(
          document.querySelector("nav button[data-tab].active"))))
      if (sec.querySelector("button[data-tab].active")) open = true;
    const body = sec.querySelector(".nav-sec-body");
    const paint = () => {
      body.style.display = open ? "" : "none";
      const chev = btn.querySelector(".nav-chev");
      if (chev) chev.style.transform = open ? "" : "rotate(180deg)";
      btn.setAttribute("aria-expanded", String(open));
    };
    paint();
    btn.addEventListener("click", (e) => {
      open = !open;
      localStorage.setItem(KEY, open ? "1" : "0");
      paint();
    });
  });
  // when a nav tab activates, force its section open (never trap a view)
  document.querySelectorAll("nav button[data-tab]").forEach(b => {
    b.addEventListener("click", () => {
      const sec = b.closest(".nav-sec.collapsible");
      if (!sec) return;
      const body = sec.querySelector(".nav-sec-body");
      if (getComputedStyle(body).display === "none") {
        sec.querySelector(".nav-collapse-btn")?.click();
      }
    }, true);   // capture: run before the tab-switch handler
  });
}
navCollapseInit();

/* ---------------- dashboard ---------------- */
function barColor(pct) { return pct >= 90 ? "red" : pct >= 70 ? "yellow" : "green"; }
function valColor(pct) { return pct >= 90 ? "var(--bad)" : pct >= 70 ? "var(--warn)" : "var(--ok)"; }

/* "NVIDIA GeForce RTX 5060 Laptop GPU" -> "RTX 5060 Laptop": the vendor
   prefix and trailing "GPU" add width, not information, on a narrow card
   (the full name stays in the cell's title). */
function shortGpuName(name) {
  return String(name || "")
    .replace(/^(NVIDIA\s+(GeForce\s+)?|AMD\s+(Radeon\s+)?|Intel(\(R\))?\s+)/i, "")
    .replace(/\s+GPU$/i, "")
    .trim() || String(name || "");
}

function statCardHTML(m) {
  const online = m.status === "online";
  const gpus = m.gpus || [];
  const usedVram = gpus.reduce((a, g) => a + g.mem_used_gb, 0);
  const totalVram = gpus.reduce((a, g) => a + g.mem_total_gb, 0);
  const ramPct = m.ram_total_gb ? Math.round(m.ram_used_gb / m.ram_total_gb * 100) : 0;
  const vramPct = totalVram ? Math.round(usedVram / totalVram * 100) : 0;
  const osLabel = (m.os || "linux").charAt(0).toUpperCase() + (m.os || "linux").slice(1);
  const gpuRows = gpus.map((g) => {
    const gpuPct = g.mem_total_gb
      ? Math.max(0, Math.min(100, Math.round(g.mem_used_gb / g.mem_total_gb * 100)))
      : 0;
    const tempClass = g.temp >= 80 ? "hot" : g.temp >= 70 ? "warm" : "";
    const utilClass = g.util >= 90 ? "hot" : g.util >= 70 ? "warm" : "";
    return `
      <tr>
        <td class="gpu-idx">${g.index}</td>
        <td class="gpu-name" title="${escHtml(g.name)}">${escHtml(shortGpuName(g.name))}</td>
        <td class="gpu-util ${utilClass}">${g.util}%</td>
        <td class="gpu-vram"><span class="gpu-vram-cell" style="--vram-pct:${gpuPct}%;--vram-color:${valColor(gpuPct)}">${g.mem_used_gb}/${g.mem_total_gb}GB</span></td>
        <td class="gpu-temp ${tempClass}">${g.temp}°C</td>
      </tr>`;
  }).join("");
  return `
    <div class="machine-status-card ${online ? "online" : "offline"}" data-machine="${escHtml(m.name)}" title="Click for details">
      <div class="card-header">
        <span class="card-label machine-identity">
          <span class="machine-glyph">${machineGlyph(m)}</span>
          <span class="machine-ident">
            <span class="machine-name-row">
              <span class="card-name">${escHtml(m.name)}</span>
              ${m.is_master ? '<span class="badge badge-master">master</span>' : ""}
              ${m.link_type === "wifi" ? `<span class="badge" title="Wi-Fi link${(m.network && m.network.signal_dbm) ? ` · ${m.network.signal_dbm} dBm` : ""}${(m.network && m.network.speed_mbps) ? ` · ${m.network.speed_mbps} Mbps` : ""} — slower/lossier">wifi</span>` : ""}
            </span>
            <span class="machine-state-row">
              <span class="status-dot ${online ? "on" : "off"}"></span>
              <span class="machine-state-text">${online ? "online" : "offline"}</span>
              <span class="machine-sep">·</span>
              <span class="machine-os">${osIcon(m)} ${escHtml(osLabel)}</span>
            </span>
          </span>
        </span>
        <div class="card-actions">
          ${connectionBadge(m)}
        </div>
      </div>
      <div class="machine-meta">
        <span class="machine-chip machine-chip-ip" title="IP address"><i class="fa-solid fa-network-wired"></i>${escHtml(m.ip)}</span>
        <span class="machine-chip ${m.rpc_running ? "is-ok" : "is-warn"}"><i class="fa-solid fa-tower-broadcast"></i>RPC ${m.rpc_running ? "up" : "down"}</span>
        <span class="machine-chip"><i class="fa-solid ${m.rdma ? "fa-bolt" : "fa-plug"}"></i>${m.rdma ? "RDMA" : "TCP"}</span>
        ${m.load ? `<span class="machine-chip"><i class="fa-solid fa-wave-square"></i>load ${escHtml(String(m.load))}</span>` : ""}
      </div>
      <div class="gpu-area">
        ${gpus.length ? `
        <table class="gpu-table">
          <thead><tr><th class="gpu-idx">Idx</th><th>GPU</th><th>Util</th><th>VRAM</th><th>Temp</th></tr></thead>
          <tbody>${gpuRows}</tbody>
        </table>` : `<div class="no-gpus"><i class="fa-solid fa-circle-info"></i> no GPUs</div>`}
      </div>
      <div class="card-metrics">
        <div class="card-metric">
          <div class="card-metric-label"><i class="fa-solid fa-gauge-high"></i> CPU</div>
          <div class="card-metric-value" style="color:${valColor(m.cpu_pct)}">${Math.round(m.cpu_pct || 0)}%</div>
          <div class="metric-bar"><div class="metric-fill" style="width:${m.cpu_pct || 0}%; background:${valColor(m.cpu_pct)}"></div></div>
          ${m.cores ? `<div class="card-metric-sub">${((m.cpu_pct || 0) / 100 * m.cores).toFixed(1)} / ${m.cores} cores</div>` : ""}
        </div>
        <div class="card-metric">
          <div class="card-metric-label"><i class="fa-solid fa-memory"></i> RAM</div>
          <div class="card-metric-value" style="color:${valColor(ramPct)}">${m.ram_used_gb}/${m.ram_total_gb}GB</div>
          <div class="metric-bar"><div class="metric-fill" style="width:${ramPct}%; background:${valColor(ramPct)}"></div></div>
          <div class="card-metric-sub">${ramPct}% used</div>
        </div>
        <div class="card-metric">
          <div class="card-metric-label"><i class="fa-solid fa-microchip"></i> VRAM</div>
          <div class="card-metric-value" style="color:${valColor(vramPct)}">${usedVram.toFixed(1)}/${totalVram.toFixed(1)}GB</div>
          <div class="metric-bar"><div class="metric-fill" style="width:${vramPct}%; background:${valColor(vramPct)}"></div></div>
          <div class="card-metric-sub">${vramPct}% used</div>
        </div>
      </div>
    </div>`;
}

/* ---- setup readiness: what each machine still needs ---- */
let _readinessCache = { ts: 0, data: null };
async function fetchReadiness(force = false) {
  if (!force && _readinessCache.data &&
      Date.now() - _readinessCache.ts < 8000) return _readinessCache.data;
  const data = await api("GET", "/api/readiness");
  _readinessCache = { ts: Date.now(), data };
  return data;
}
function _readyPill(label, ok) {
  return `<span class="${ok ? "status-ok" : "status-warn"}">${escHtml(label)} ${ok ? "✓" : "✗"}</span>`;
}
function readinessBadgeHTML(r) {
  if (!r) return "";
  const bits = [_readyPill("llama.cpp", !!(r.llama_cpp || {}).installed),
                _readyPill("RPC", !!(r.llama_rpc || {}).installed)];
  if (r.is_swap_host) bits.push(_readyPill("llama-swap", !!(r.llama_swap || {}).installed));
  if (!(r.agent || {}).ok) bits.unshift('<span class="status-warn">agent ✗</span>');
  return ` <small class="hint">${bits.join(" · ")}</small>`;
}
function _readinessIssues(data) {
  const out = [];
  for (const [name, r] of Object.entries((data && data.machines) || {})) {
    const missing = [];
    if (!(r.agent || {}).ok) missing.push("agent unreachable");
    if (!(r.llama_cpp || {}).installed) missing.push("llama.cpp");
    if (!(r.llama_rpc || {}).installed) missing.push("llama RPC");
    if (r.is_swap_host && !(r.llama_swap || {}).installed) missing.push("llama-swap");
    if (missing.length) out.push({ name, r, missing });
  }
  return out;
}
async function loadReadiness(force = false) {
  const hosts = [$("#setup-readiness"), $("#setup-engines")].filter(Boolean);
  if (!hosts.length) return;
  try {
    const data = await fetchReadiness(force);
    const issues = _readinessIssues(data);
    if (!issues.length) {
      for (const host of hosts) {
        host.style.display = "";
        host.innerHTML = '<p class="status-ok" style="margin:0"><i class="fa-solid fa-circle-check"></i> Setup complete — every machine has its agent, llama.cpp, llama RPC, and llama-swap where needed.</p>';
      }
      return;
    }
    const rows = issues.map(({ name, r, missing }) => {
      const acts = [];
      if (!(r.agent || {}).ok) {
        acts.push(`<button class="small" data-ready-act="agent" data-machine="${escHtml(name)}">Machines tab</button>`);
      } else {
        if (!(r.llama_cpp || {}).installed || !(r.llama_rpc || {}).installed) {
          acts.push(`<button class="small" data-ready-act="engines" data-machine="${escHtml(name)}">Install engines</button>`);
        }
        if (r.is_swap_host && !(r.llama_swap || {}).installed) {
          acts.push(`<button class="small" data-ready-act="swap" data-machine="${escHtml(name)}">Install llama-swap</button>`);
        }
      }
      return `<div style="display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border-soft)">
        <span class="status-warn"><i class="fa-solid fa-triangle-exclamation"></i></span>
        <span style="flex:1"><strong>${escHtml(name)}</strong>
          <small class="hint">needs ${escHtml(missing.join(", "))}</small></span>
        ${acts.join(" ")}
      </div>`;
    }).join("");
    for (const host of hosts) {
      host.style.display = "";
      host.innerHTML = `<div style="display:flex;align-items:center;gap:8px;margin-bottom:4px">
        <strong><i class="fa-solid fa-list-check"></i> Setup needed</strong>
        <small class="hint">install engines on each peer; llama-swap on the swap host</small>
      </div>${rows}`;
    }
  } catch (_) {
    for (const host of hosts) host.style.display = "none";
  }
}
async function _readinessAction(e) {
  const btn = e.target.closest("[data-ready-act]");
  if (!btn) return;
  const name = btn.dataset.machine;
  const act = btn.dataset.readyAct;
  if (act === "agent") {
    document.querySelector('nav button[data-tab="machines"]')?.click();
    return;
  }
  if (act === "engines") {
    if (!await uiConfirm(`Install llama.cpp + llama RPC on ${name} through the peer agent?`)) return;
    let prevBuild = null, expectedBuild = null;
    try {
      const v = await api("GET",
        `/api/machines/${encodeURIComponent(name)}/llama-cpp-version`);
      if (Number.isFinite(v.build)) prevBuild = v.build;
      if (Number.isFinite(v.latest_build)) expectedBuild = v.latest_build;
    } catch (_) {}
    btn.disabled = true; btn.textContent = "Installing…";
    try {
      const job = await runLlamaCppUpdate(name, (state) => {
        btn.textContent = state === "stopping" ? "Stopping…"
          : state === "installing" ? "Installing…"
          : state === "updating" ? "Rebuilding…" : btn.textContent;
      });
      if (job.state !== "done") {
        toast(`install failed on ${name}: ${(job.result && job.result.detail) || "failed"}`, "bad");
        btn.disabled = false;
      } else {
        btn.disabled = true;
        btn.textContent = "Verifying… (up to 30 min)";
        await waitForEngineVersion(name, expectedBuild, prevBuild, "install");
        toast(`llama.cpp + RPC installed on ${name}`, "ok");
      }
    } catch (err) {
      toast(err.message, "bad");
      btn.disabled = false;
    }
    await loadReadiness(true); loadMachines(true); loadStatus();
    return;
  }
  if (act === "swap") {
    if (!await uiConfirm(`Install llama-swap on ${name}?`)) return;
    btn.disabled = true; btn.textContent = "Installing…";
    try {
      const r = await api("POST", `/api/install-llama-swap?name=${encodeURIComponent(name)}`);
      toast(r.detail || `llama-swap installed on ${name}`, "ok");
    } catch (err) {
      toast(`llama-swap install failed: ${err.message}`, "bad");
    }
    await loadReadiness(true); loadMachines(true); loadStatus();
  }
}
on("#setup-readiness", "click", _readinessAction);
on("#setup-engines", "click", _readinessAction);

/* Lightweight live refresh for the Machines page: agent/app version
   pills update in place every few seconds without re-rendering rows. */
let _liveRefreshBusy = false;
async function refreshLiveMachineState() {
  if (_liveRefreshBusy) return;
  if (document.hidden || !document.querySelector("#tab-machines.active")) return;
  _liveRefreshBusy = true;
  try {
    const appPill = document.querySelector("[data-app-version]");
    if (appPill) hydrateAppVersion(appPill);
    document.querySelectorAll(".scan-model[data-machine-name]").forEach(tr => {
      fillAgentUpdateState(tr, tr.dataset.machineName);
      fillInlineUpdateState(tr, tr.dataset.machineName);
    });
  } finally {
    _liveRefreshBusy = false;
  }
}
setInterval(refreshLiveMachineState, 5000);

/* ---- machine detail modal (dashboard card click) ---- */
// per-machine detail cache: render the last result INSTANTLY on reopen,
// then swap in fresh data when the fetch lands (same pattern the
// overview cards use — no dead spinner on a repeat visit)
const _detailCache = {};
let _mdActiveTab = "resources";
function _detailCacheGet(name) {
  if (_detailCache[name]) return _detailCache[name];
  try {
    const raw = localStorage.getItem("machine-detail-" + name);
    if (raw) { const d = JSON.parse(raw); _detailCache[name] = d; return d; }
  } catch (_) { /* corrupt entry: treat as absent */ }
  return null;
}
function _detailCachePut(name, d) {
  _detailCache[name] = d;
  try { localStorage.setItem("machine-detail-" + name, JSON.stringify(d)); }
  catch (_) { /* storage full/private mode: memory cache still works */ }
}

function _mdBlank(v) {
  if (v === undefined || v === null) return true;
  if (typeof v === "string") return v.trim() === "";
  if (Array.isArray(v)) return v.length === 0;
  if (typeof v === "object") return Object.keys(v).length === 0;
  return false;
}

function _diskBytes(v, osType) {
  const s = String(v == null ? "" : v).trim();
  if (!s) return null;
  const m = s.match(/^([\d.]+)\s*(B|KB|MB|GB|TB|K|M|G|T)?$/i);
  if (!m) return null;
  const n = parseFloat(m[1]);
  if (!Number.isFinite(n)) return null;
  const unit = (m[2] || "").toUpperCase();
  if (unit) {
    const mult = { B: 1, KB: 1024, MB: 1024 ** 2, GB: 1024 ** 3,
      TB: 1024 ** 4, K: 1024, M: 1024 ** 2, G: 1024 ** 3,
      T: 1024 ** 4 }[unit] || 1;
    return n * mult;
  }
  // Unitless values from the agent: Linux/macOS use df -k (KiB),
  // Windows Get-PSDrive reports bytes.
  return (osType === "windows" ? n : n * 1024);
}
function _fmtDiskBytes(bytes) {
  if (bytes == null || !Number.isFinite(bytes)) return "";
  const gb = bytes / 1024 ** 3;
  if (gb >= 1024) return `${(gb / 1024).toFixed(1)} TB`;
  if (gb >= 10) return `${gb.toFixed(0)} GB`;
  return `${gb.toFixed(1)} GB`;
}
function _fmtDiskValue(v, osType) {
  const s = String(v == null ? "" : v).trim();
  if (!s) return "";
  if (/[A-Za-z]/.test(s)) return s;
  const bytes = _diskBytes(s, osType);
  return bytes == null ? s : _fmtDiskBytes(bytes);
}

/* Detail polls are partial by design: different collectors can omit MAC,
   uplink speed, or an IP on one pass. Keep the last known identity and
   network values, but never resurrect hardware that can legitimately
   disappear (GPUs, RAM, CPU). */
function _mergeMachineDetail(prev, fresh) {
  if (!prev || typeof prev !== "object") return fresh;
  const out = { ...fresh };
  for (const key of ["name", "ip", "os", "role", "kernel", "uptime",
    "cpu_model", "board", "arch", "llama_version", "llama_bin", "mac",
    "agent_port", "is_master", "is_local"]) {
    if (_mdBlank(out[key]) && !_mdBlank(prev[key])) out[key] = prev[key];
  }
  out.net = { ...(prev.net || {}), ...(fresh.net || {}) };
  for (const key of Object.keys(out.net)) {
    if (_mdBlank(out.net[key]) && !_mdBlank((prev.net || {})[key]))
      out.net[key] = prev.net[key];
  }
  if (_mdBlank(out.net.ip) && !_mdBlank(out.ip)) out.net.ip = out.ip;
  if (_mdBlank(out.net.mac) && !_mdBlank(out.mac)) out.net.mac = out.mac;
  if (_mdBlank(out.disk) && !_mdBlank(prev.disk)) {
    out.disk = prev.disk;
  } else if (out.disk && prev.disk) {
    out.disk = { ...prev.disk, ...out.disk };
    for (const key of ["free", "total", "mount"]) {
      if (_mdBlank(out.disk[key]) && !_mdBlank(prev.disk[key]))
        out.disk[key] = prev.disk[key];
    }
  }
  if (out.rdma && prev.rdma) {
    out.rdma = { ...prev.rdma, ...out.rdma };
    for (const key of ["enabled", "transport", "ip", "dev", "gid"]) {
      if (_mdBlank(out.rdma[key]) && !_mdBlank(prev.rdma[key]))
        out.rdma[key] = prev.rdma[key];
    }
  }
  // Stats are live hardware, not identity: take the fresh snapshot as-is.
  out.stats = { ...(fresh.stats || {}) };
  return out;
}
function openMachineDetail(name) {
  _mdActiveTab = "resources";
  const modal = $("#machine-detail-modal");
  if (!modal) return;
  const body = $("#machine-detail-body");
  const cached = _detailCacheGet(name);
  if (cached) {
    renderMachineDetail(body, cached);          // instant paint from cache
    body.classList.add("detail-refreshing");     // subtle "updating" hint
  } else {
    body.innerHTML = `<div class="loading-spinner"><i class="fa-solid fa-spinner fa-spin"></i><span>Loading machine details…</span></div>`;
  }
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");
  api("GET", `/api/machines/${encodeURIComponent(name)}/detail`).then(d => {
    const merged = _mergeMachineDetail(cached, d);
    _detailCachePut(name, merged);
    if ($("#machine-detail-modal")?.classList.contains("hidden")) return; // closed meanwhile
    renderMachineDetail(body, merged);
  }).catch(e => {
    if (!body.classList.contains("detail-refreshing"))
      body.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`;
    // fetch failed but cache shown: keep it, drop the hint
  }).finally(() => {
    body.classList.remove("detail-refreshing");
  });
}
function closeMachineDetail() {
  const modal = $("#machine-detail-modal");
  if (modal) { modal.classList.add("hidden"); modal.setAttribute("aria-hidden", "true"); }
}
function renderMachineDetail(body, d) {
  const s = d.stats || {};
  const online = s.status === "online";
  const gpus = s.gpus || [];
  const usedVram = gpus.reduce((a, g) => a + g.mem_used_gb, 0);
  const totalVram = gpus.reduce((a, g) => a + g.mem_total_gb, 0);
  const ramPct = s.ram_total_gb ? Math.round(s.ram_used_gb / s.ram_total_gb * 100) : 0;
  const vramPct = totalVram ? Math.round(usedVram / totalVram * 100) : 0;
  const osLabel = (d.os || "linux").charAt(0).toUpperCase() + (d.os || "linux").slice(1);
  const pctClass = (p) => p >= 90 ? "is-bad" : p >= 70 ? "is-warn" : "is-ok";
  const kv = (k, v, cls = "") => `<div class="md-row"><span class="md-key">${k}</span><span class="md-val ${cls}">${v === null || v === undefined || v === "" ? "—" : escHtml(String(v))}</span></div>`;
  const kpi = (label, value, cls = "", style = "") => `<div class="md-kpi"><span class="md-kpi-label">${label}</span><span class="md-kpi-value ${cls}"${style ? ` style="${style}"` : ""}>${escHtml(String(value))}</span></div>`;
  const freeRam = Math.max(0, (Number(s.ram_total_gb) || 0) - (Number(s.ram_used_gb) || 0));
  const gpuLines = gpus.length ? gpus.map(g => {
    const tempClass = g.temp >= 80 ? "hot" : g.temp >= 70 ? "warm" : "";
    const utilClass = g.util >= 90 ? "hot" : g.util >= 70 ? "warm" : "";
    return `
      <div class="md-gpu-line">
        <span class="md-gpu-idx">${g.index}</span>
        <span class="md-gpu-name" title="${escHtml(g.name)}">${escHtml(shortGpuName(g.name))}</span>
        <span class="md-gpu-stat ${utilClass}">${g.util}%</span>
        <span class="md-gpu-stat">${g.mem_used_gb}/${g.mem_total_gb}GB</span>
        <span class="md-gpu-stat ${tempClass}">${g.temp}°C</span>
      </div>`;
  }).join("") : `<div class="md-gpu-empty">no GPUs</div>`;
  const net = d.net || {};
  const disk = d.disk || {};
  const diskFreeBytes = _diskBytes(disk.free, d.os);
  const diskTotalBytes = _diskBytes(disk.total, d.os);
  const diskFreeLabel = _fmtDiskValue(disk.free, d.os);
  const diskTotalLabel = _fmtDiskValue(disk.total, d.os);
  const diskPct = (diskFreeBytes != null && diskTotalBytes > 0)
    ? Math.round((1 - diskFreeBytes / diskTotalBytes) * 100)
    : null;
  const conn = (() => {
    const caps = connCaps(d);
    const extra = (caps.mode === "agent" || caps.mode === "both")
      ? ` · agent :${d.agent_port || 8198}` : "";
    return connectionLabel(d) + extra;
  })();
  const rdma = d.rdma || {};
  const rdmaEnabled = !!rdma.enabled;
  const activeTab = _mdActiveTab || "resources";
  body.innerHTML = `
    <div class="md-hero">
      <div class="md-hero-main">
        <span class="md-hero-glyph">${machineGlyph(d)}</span>
        <div class="md-hero-id">
          <div class="md-hero-title">
            <strong>${escHtml(d.name)}</strong>
            ${d.is_master ? '<span class="badge badge-master">master</span>' : ""}
            ${d.is_local ? '<span class="badge badge-local">this machine</span>' : ""}
            <span class="md-status-pill ${online ? "is-on" : "is-off"}"><span class="status-dot ${online ? "on" : "off"}"></span>${online ? "online" : "offline"}</span>
          </div>
          <div class="md-hero-sub">${osIcon(d)}${escHtml(osLabel)} · ${escHtml(d.role || "peer")} · ${escHtml(d.ip || "—")}</div>
        </div>
      <div class="md-tabs" role="tablist" aria-label="Machine detail sections">
        <button type="button" class="md-tab ${activeTab === "resources" ? "active" : ""}" data-md-tab="resources" role="tab" aria-selected="${activeTab === "resources"}" id="md-tab-resources" aria-controls="md-panel-resources">
          <i class="fa-solid fa-layer-group"></i> Resources
        </button>
        <button type="button" class="md-tab ${activeTab === "system" ? "active" : ""}" data-md-tab="system" role="tab" aria-selected="${activeTab === "system"}" id="md-tab-system" aria-controls="md-panel-system">
          <i class="fa-solid fa-server"></i> System info
        </button>
      </div>
      </div>
      <div class="md-hero-chips">
        <span class="md-chip"><i class="fa-solid fa-network-wired"></i>${escHtml(d.ip || "—")}</span>
        <span class="md-chip ${s.rpc_running ? "is-ok" : "is-warn"}"><i class="fa-solid fa-tower-broadcast"></i>RPC ${s.rpc_running ? "up" : "down"}</span>
        <span class="md-chip"><i class="fa-solid fa-user-tag"></i>role: ${escHtml(d.role || "—")}</span>
        <span class="md-chip"><i class="fa-solid fa-plug"></i>${escHtml(conn)}</span>
      </div>
    </div>
    <div class="md-tab-panel" id="md-panel-resources" data-md-panel="resources" role="tabpanel" aria-labelledby="md-tab-resources" ${activeTab === "resources" ? "" : "hidden"}>
      <div class="md-card md-card-wide md-resources">
        <h4><i class="fa-solid fa-layer-group"></i> Resources <span class="md-card-hint">live utilisation</span></h4>
        <div class="md-resource-grid">
          <section class="md-resource md-resource-cpu">
            <div class="md-resource-head">
              <span class="md-resource-title"><i class="fa-solid fa-gauge-high"></i> CPU</span>
              <span class="md-pct-pill ${pctClass(s.cpu_pct)}">${Math.round(s.cpu_pct || 0)}%</span>
            </div>
            <div class="md-resource-value">${Math.round(s.cpu_pct || 0)}%<small> · ${d.cores || s.cores || "—"} cores</small></div>
            <div class="metric-bar"><div class="metric-fill" style="width:${Math.min(s.cpu_pct || 0, 100)}%; background:${valColor(s.cpu_pct)}"></div></div>
            <div class="md-resource-meta">Load avg ${escHtml(String(s.load || "—"))}</div>
            <div class="cpu-core-bars">
              ${(d.cpu_cores || s.cpu_cores || []).map((c, i) => `
                <div class="cpu-core" title="Core ${i}: ${c}%">
                  <span class="cpu-core-label">${i}</span>
                  <div class="cpu-core-bar"><div class="cpu-core-fill" style="width:${Math.min(c,100)}%; background:${valColor(c)}"></div></div>
                </div>`).join("") || '<span class="hint">no per-core data</span>'}
            </div>
          </section>
          <section class="md-resource md-resource-memory">
            <div class="md-resource-head">
              <span class="md-resource-title"><i class="fa-solid fa-memory"></i> Memory</span>
              <span class="md-pct-pill ${pctClass(ramPct)}">${ramPct}%</span>
            </div>
            <div class="md-resource-value">${s.ram_used_gb}<small> / ${s.ram_total_gb} GB</small></div>
            <div class="metric-bar"><div class="metric-fill" style="width:${ramPct}%; background:${valColor(ramPct)}"></div></div>
            <div class="md-resource-meta">${freeRam.toFixed(1)} GB free</div>
          </section>
          <section class="md-resource md-resource-vram">
            <div class="md-resource-head">
              <span class="md-resource-title"><i class="fa-solid fa-microchip"></i> GPU VRAM</span>
              <span class="md-pct-pill ${pctClass(vramPct)}">${vramPct}%</span>
            </div>
            <div class="md-resource-value">${usedVram.toFixed(1)}<small> / ${totalVram.toFixed(1)} GB</small></div>
            <div class="metric-bar"><div class="metric-fill" style="width:${vramPct}%; background:${valColor(vramPct)}"></div></div>
            <div class="md-resource-meta">${Math.max(0, totalVram - usedVram).toFixed(1)} GB free · ${gpus.length} GPU${gpus.length === 1 ? "" : "s"}</div>
          </section>
          <section class="md-resource md-resource-disk">
            <div class="md-resource-head">
              <span class="md-resource-title"><i class="fa-solid fa-hard-drive"></i> Disk</span>
              ${diskPct != null ? `<span class="md-pct-pill ${pctClass(diskPct)}">${diskPct}%</span>` : ""}
            </div>
            <div class="md-resource-value">${diskFreeLabel ? escHtml(diskFreeLabel) : "—"}<small> free</small></div>
            ${diskPct != null ? `<div class="metric-bar"><div class="metric-fill" style="width:${diskPct}%; background:${valColor(diskPct)}"></div></div>` : ""}
            <div class="md-resource-meta">${diskTotalLabel ? `${escHtml(diskTotalLabel)} total` : "total unknown"}${disk.mount ? ` · ${escHtml(disk.mount)}` : ""}</div>
          </section>
        </div>
        <div class="md-resource-lower">
          <section class="md-subpanel md-gpu-panel">
            <div class="md-subpanel-head">
              <span class="md-subpanel-title"><i class="fa-solid fa-microchip"></i> GPUs</span>
              <span class="md-subpanel-meta">${gpus.length} device${gpus.length === 1 ? "" : "s"} · ${usedVram.toFixed(1)} / ${totalVram.toFixed(1)} GB (${vramPct}%)</span>
            </div>
            <div class="md-gpu-list">${gpuLines}</div>
          </section>
          <section class="md-subpanel md-network-panel">
            <div class="md-subpanel-head">
              <span class="md-subpanel-title"><i class="fa-solid fa-network-wired"></i> Network</span>
              <span class="md-transport-badge ${rdmaEnabled ? "is-rdma" : ""}">${rdmaEnabled ? "RDMA" : "TCP"}</span>
            </div>
            <div class="md-net-grid">
              <div class="md-net-item"><span class="md-net-label">IP address</span><span class="md-net-value">${escHtml(net.ip || d.ip || "—")}</span></div>
              <div class="md-net-item"><span class="md-net-label">MAC address</span><span class="md-net-value md-val-mono">${escHtml(d.mac || net.mac || "—")}</span></div>
              <div class="md-net-item"><span class="md-net-label">Uplink speed</span><span class="md-net-value">${escHtml(net.speed || "—")}</span></div>
              <div class="md-net-item md-net-item-wide"><span class="md-net-label">Mode</span><span class="md-net-value">${escHtml(rdmaEnabled ? (rdma.transport || "RDMA") : "TCP only (GGML_RPC_NO_RDMA)")}</span></div>
              ${rdmaEnabled && rdma.ip ? `<div class="md-net-item"><span class="md-net-label">RoCE IP</span><span class="md-net-value">${escHtml(rdma.ip)}</span></div>` : ""}
              ${rdmaEnabled && rdma.dev ? `<div class="md-net-item"><span class="md-net-label">Device</span><span class="md-net-value md-val-mono">${escHtml(rdma.dev)}</span></div>` : ""}
              ${rdmaEnabled && rdma.gid ? `<div class="md-net-item"><span class="md-net-label">GID index</span><span class="md-net-value">${escHtml(rdma.gid)}</span></div>` : ""}
            </div>
          </section>
        </div>
      </div>
    </div>
    <div class="md-tab-panel" id="md-panel-system" data-md-panel="system" role="tabpanel" aria-labelledby="md-tab-system" ${activeTab === "system" ? "" : "hidden"}>
      <div class="md-card md-card-system">
        <h4><i class="fa-solid fa-server"></i> System <span class="md-card-hint">host &amp; runtime</span></h4>
        ${kv("OS", osLabel)}
        ${d.board ? kv("Board", d.board) : ""}
        ${kv("Arch", d.arch, "md-val-mono")}
        ${kv("Kernel", d.kernel, "md-val-mono")}
        ${kv("CPU", d.cpu_model)}
        ${kv("Cores", s.cores)}
        ${kv("Uptime", d.uptime)}
        ${kv("Connection", conn)}
        ${kv("llama.cpp", d.llama_version, "md-val-mono")}
        ${kv("llama bin", d.llama_bin, "md-val-mono")}
        <div class="md-row md-row-action"><span class="md-key">update</span>
          <span class="md-val">
            <button class="small" id="md-update-llamacpp" data-mid="${escHtml(d.name)}">Update llama.cpp</button>
            <span class="hint" id="md-update-latest"></span>
          </span>
        </div>
      </div>
    </div>`;
  mdUpdateBadge(d);   // version badge needs the latest tag — async fill
}

/* ---- per-machine llama.cpp update (machine detail) ----
   Badge: current llama_version build vs newest upstream release; the
   button runs a polled background job that stops the machine's llama
   processes first (Windows locks running exes), installs the newest
   prebuilt, and resurrects llama-swap when the machine hosts it. */
let _llamaLatestCache = { t: 0, v: null };
function _llamaLatest() {
  const now = Date.now();
  if (_llamaLatestCache.v && now - _llamaLatestCache.t < 300000)
    return Promise.resolve(_llamaLatestCache.v);
  return api("GET", "/api/llama-cpp-latest").then(r => {
    _llamaLatestCache = { t: now, v: r };
    return r;
  });
}
function mdUpdateBadge(d) {
  const el = $("#md-update-latest");
  const btn = $("#md-update-llamacpp");
  if (!el || !btn || btn.dataset.mid !== d.name) return;
  el.textContent = "";
  btn.disabled = false;
  btn.textContent = "Update llama.cpp";
  _llamaLatest().then(latest => {
    if (btn.dataset.mid !== d.name) return;    // modal re-rendered meanwhile
    if (latest.latest_build == null) {
      el.textContent = latest.detail ? "latest unknown" : "";
      return;
    }
    const cur = String(d.llama_version || "").match(/build\s+(\d+)/);
    const curN = cur ? parseInt(cur[1], 10) : null;
    if (curN == null) { el.textContent = `latest: ${latest.latest}`; return; }
    if (curN >= latest.latest_build) {
      el.textContent = `up to date (${latest.latest})`;
      btn.disabled = true;
    } else {
      el.innerHTML = `${curN} → ${latest.latest_build} <span class="status-warn">update available</span>`;
    }
  }).catch(() => { /* GitHub hiccup: badge stays empty, button still works */ });
}
/* Shared poll loop for the per-machine llama.cpp update job. setState
   receives "stopping"/"installing" as the job progresses; resolves with
   the finished job (state "done" or "failed"). Used by both the machine
   grid's inline Update button and the detail modal's. */
async function runLlamaCppUpdate(mid, setState = () => {}, force = false) {
  const q = force ? "?force=true" : "";
  const start = await api("POST", `/api/machines/${encodeURIComponent(mid)}/update-llama-cpp${q}`);
  let job = { state: "stopping", log: [] };
  for (;;) {
    job = await api("GET", start.status_url);
    if (["stopping", "installing", "updating"].includes(job.state)) {
      setState(job.state, job);
      await new Promise(r => setTimeout(r, 2000));
    } else {
      return job;
    }
  }
}
on("#machine-detail-body", "click", async (e) => {
  const btn = e.target.closest("#md-update-llamacpp");
  if (!btn) return;
  const mid = btn.dataset.mid;
  const hint = $("#md-update-latest");
  if (!mid) return;
  if (!await uiConfirm(`Update llama.cpp on ${mid}?\n\nSource builds are rebuilt in place (custom flags kept, running models keep serving); prebuilt installs stop that machine's llama processes first. Continue?`)) return;
  btn.disabled = true;
  try {
    const job = await runLlamaCppUpdate(mid, (state, j) => {
      btn.textContent = state === "stopping" ? "Stopping processes…"
        : state === "installing" ? "Downloading & installing…"
        : state === "updating" ? "Rebuilding from source…" : btn.textContent;
      if (hint) hint.textContent = (j.log || []).length
        ? String(j.log[j.log.length - 1]).slice(0, 90) : "";
    });
    if (job.state === "done") {
      btn.textContent = "Updated";
      toast(`llama.cpp updated on ${mid}`, "ok");
      setTimeout(() => openMachineDetail(mid), 1200);  // repaint version row
    } else {
      btn.textContent = "Update failed";
      if (hint) hint.innerHTML = `<span class="status-bad">${escHtml((job.result && job.result.detail) || "failed")}</span>`;
      toast(`llama.cpp update failed on ${mid}`, "bad");
      btn.disabled = false;
    }
  } catch (err) {
    btn.textContent = "Update llama.cpp";
    btn.disabled = false;
    if (hint) hint.innerHTML = `<span class="status-bad">${escHtml(err.message)}</span>`;
    toast(err.message, "bad");
  }
});
on("#machine-detail-body", "click", (e) => {
  const tab = e.target.closest("[data-md-tab]");
  if (!tab) return;
  _mdActiveTab = tab.dataset.mdTab || "resources";
  document.querySelectorAll("#machine-detail-body [data-md-tab]").forEach((b) => {
    const on = b === tab;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", String(on));
  });
  document.querySelectorAll("#machine-detail-body [data-md-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.mdPanel !== _mdActiveTab;
  });
});
on("#machine-detail-backdrop", "click", closeMachineDetail);
on("#machine-detail-close", "click", closeMachineDetail);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("#machine-detail-modal")?.classList.contains("hidden")) closeMachineDetail();
});

/* Reserve the same GPU-area height across a group: at least 3 rows, or
   the tallest machine's GPU count. Metrics then line up across all cards. */
function applyGpuAreaHeight(grid) {
  if (!grid) return;
  const cards = [...grid.querySelectorAll(".machine-status-card")];
  if (!cards.length) return;
  const counts = cards.map(c =>
    c.querySelectorAll(".gpu-table tbody tr").length);
  const maxRows = Math.max(3, ...counts);
  const table = grid.querySelector(".gpu-table");
  const rowH = table?.tBodies?.[0]?.rows?.[0]?.offsetHeight || 24;
  const headH = table?.tHead?.offsetHeight || (table ? 24 : 0);
  grid.style.setProperty("--gpu-area-h", `${headH + rowH * maxRows}px`);
}

function renderGroupedStats(machines, groups) {
  const byName = Object.fromEntries(machines.map(m => [m.name, m]));
  const claimed = new Set();
  const container = $("#status-grid");
  const frag = document.createDocumentFragment();
  for (const g of groups || []) {
    const members = (g.machines || []).map(n => byName[n]).filter(Boolean);
    (g.machines || []).forEach(n => claimed.add(n));
    const onlineCount = members.filter(m => m.status === "online").length;
    const totVram = members.reduce((a, m) => a + (m.gpus || []).reduce((x, gpu) => x + gpu.mem_total_gb, 0), 0);
    const sub = `${onlineCount}/${members.length} online · ${totVram ? totVram.toFixed(0) + " GB VRAM · " : ""}${g.description || ""}`;
    const { sec, archBody } = makeArchSection(container, "dash:" + g.name, g.name, members.length);
    const grid = document.createElement("div");
    grid.className = "grid group-members";
    grid.innerHTML = members.map(statCardHTML).join("");
    applyGpuAreaHeight(grid);
    archBody.appendChild(grid);
    // append the online/sub line under the header
    const subEl = document.createElement("div");
    subEl.className = "group-card-sub";
    subEl.textContent = sub;
    sec.querySelector(".arch-header").appendChild(subEl);
    frag.appendChild(sec);
  }
  const rest = machines.filter(m => !claimed.has(m.name));
  if (rest.length) {
    const sub = `${rest.filter(m => m.status === "online").length}/${rest.length} online`;
    const { sec, archBody } = makeArchSection(container, "dash:Ungrouped", "Ungrouped", rest.length);
    const grid = document.createElement("div");
    grid.className = "grid group-members";
    grid.innerHTML = rest.map(statCardHTML).join("");
    applyGpuAreaHeight(grid);
    archBody.appendChild(grid);
    const subEl = document.createElement("div");
    subEl.className = "group-card-sub";
    subEl.textContent = sub;
    sec.querySelector(".arch-header").appendChild(subEl);
    frag.appendChild(sec);
  }
  return frag;
}

function loadingSpinner(label) {
  return `<div class="loading-spinner"><i class="fa-solid fa-spinner fa-spin"></i><span>${escHtml(label || "Loading…")}</span></div>`;
}

// dashboard card click -> detail modal (delegated so it survives re-renders)
on("#status-grid", "click", (e) => {
  const card = e.target.closest(".machine-status-card");
  if (card && card.dataset.machine) openMachineDetail(card.dataset.machine);
});

let _loadStatusInFlight = false;
// last-good /api/stats payload: on the FIRST paint of a session (or after a
// failed poll) we render from this cache instantly, then swap in fresh
// data when the fetch lands — exactly what the overview totals already do.
let _lastStats = null;
try {
  const raw = sessionStorage.getItem("last-stats");
  if (raw) _lastStats = JSON.parse(raw);
} catch (_) { /* corrupt: cold start */ }
let _lastGroups = null;
try {
  const raw = sessionStorage.getItem("last-groups");
  if (raw) _lastGroups = JSON.parse(raw);
} catch (_) { /* corrupt: treat as cold start */ }

async function loadStatus() {
  if (_loadStatusInFlight) return; // never pile up overlapping polls
  _loadStatusInFlight = true;
  try {
    await _loadStatusInner();
  } finally {
    _loadStatusInFlight = false;
  }
}

function _paintStats(r, groups) {
  const totals = r.totals;
  $("#machine-count").textContent = r.data.length;
  _paintTotals(totals);
  const grid = $("#status-grid");
  grid.innerHTML = "";
  grid.appendChild(renderGroupedStats(r.data, groups || []));
}

function _paintMetricCard(cardId, pct, state) {
  const card = $(`#${cardId}`);
  if (!card) return;
  card.dataset.state = state;
  card.style.setProperty("--pct", String(Math.max(0, Math.min(100, Number(pct) || 0))));
}

function _paintTotals(totals) {
  if (!totals) return;
  for (const k of ["vram", "ram"]) {
    const t = totals[k];
    if (!t) continue;
    $(`#ov-${k}-used`).textContent = `${t.used} GB`;
    $(`#ov-${k}-total`).textContent = `${t.total} GB`;
    $(`#ov-${k}-pct`).textContent = `${t.pct}%`;
    const bar = $(`#ov-${k}-bar`);
    const newWidth = `${Math.min(t.pct, 100)}%`;
    const newColor = barColor(t.pct);
    _paintMetricCard(`ov-card-${k}`, t.pct, newColor);
    const meta = $(`#ov-${k}-meta`);
    if (meta) {
      const free = Math.max(0, Number(t.total) - Number(t.used));
      meta.textContent = Number.isFinite(free) ? `${free.toFixed(1)} GB free` : "pooled";
    }
    // update color class without touching 'bar' base class
    bar.classList.remove('green', 'yellow', 'red');
    bar.classList.add(newColor);
    // set width after class change to avoid transition fighting
    bar.style.width = newWidth;
  }
  $("#ov-cpu-pct").textContent = `${totals.cpu.pct}%`;
  $("#ov-cpu-sub").textContent = `${totals.cpu.busy} / ${totals.cpu.total} cores`;
  _paintMetricCard("ov-card-cpu", totals.cpu.pct, barColor(totals.cpu.pct));
  const cpuMeta = $("#ov-cpu-meta");
  if (cpuMeta) {
    const idle = Math.max(0, Number(totals.cpu.total) - Number(totals.cpu.busy));
    cpuMeta.textContent = Number.isFinite(idle) ? `${idle.toFixed(1)} idle` : "cluster load";
  }
  const cpuBar = $("#ov-cpu-bar");
  const cpuWidth = `${Math.min(totals.cpu.pct, 100)}%`;
  const cpuColor = barColor(totals.cpu.pct);
  cpuBar.classList.remove('green', 'yellow', 'red');
  cpuBar.classList.add(cpuColor);
  cpuBar.style.width = cpuWidth;
}

// per-card in-place refresh from the NDJSON stream: replace the one
// card's markup, keeping it inside its group section. Nothing else
// repaints — a slow host can't delay other cards' updates.
let _paintedGrouping = null;
function _upsertMachineCard(m) {
  // keep the streamed machine in the local cache for fallback/repaint
  if (!_streamedData[m.name] || JSON.stringify(_streamedData[m.name]) !== JSON.stringify(m))
    _streamedData[m.name] = m;
  const grid = $("#status-grid");
  if (!grid) return;
  const old = grid.querySelector(`.machine-status-card[data-machine="${CSS.escape(m.name)}"]`);
  if (!old) return;  // grouping not painted yet — full repaint covers it
  const tmp = document.createElement("div");
  tmp.innerHTML = statCardHTML(m);
  const fresh = tmp.firstElementChild;
  // bar animation: fresh nodes start at width 0 (or the OLD card's width)
  // and glide to the new value — otherwise every poll is a jump-cut.
  // Copy each old fill's width+color onto the fresh node, force a reflow
  // so the browser registers the starting state, THEN apply the new
  // widths. Works for metric bars, mini GPU bars, and the detail card's
  // cpu-core bars alike (any .metric-fill/.mini-fill/.cpu-core-fill).
  const oldFills = old.querySelectorAll(".metric-fill, .mini-fill, .cpu-core-fill");
  const freshFills = fresh.querySelectorAll(".metric-fill, .mini-fill, .cpu-core-fill");
  if (oldFills.length && oldFills.length === freshFills.length) {
    for (let i = 0; i < oldFills.length; i++) {
      freshFills[i].style.width = oldFills[i].style.width;
      freshFills[i].style.background = oldFills[i].style.background;
    }
  }
  old.replaceWith(fresh);
  const groupGrid = fresh.closest(".grid.group-members");
  if (groupGrid) requestAnimationFrame(() => applyGpuAreaHeight(groupGrid));
  // next frame: glide to the new values (transition triggers on change)
  requestAnimationFrame(() => requestAnimationFrame(() => {
    const vals = cardBarValues(m);
    const fills = fresh.querySelectorAll(".metric-fill, .mini-fill, .cpu-core-fill");
    fills.forEach((f, i) => {
      const v = vals[i];
      if (!v) return;
      f.style.width = `${Math.min(v.pct, 100)}%`;
      f.style.background = v.color;
    });
  }));
}
// bar values in the same order the fills appear in statCardHTML.
// statCardHTML's GPU table has NO mini-bars (values-only cells), so this
// must list ONLY the three .metric-fill bars: CPU, RAM, VRAM. Pushing
// per-GPU values here shifted them onto CPU/RAM/VRAM fills — the card
// briefly rendered 0%-width bars after every stream upsert.
function cardBarValues(m) {
  const gpus = m.gpus || [];
  const vals = [];
  const usedVram = gpus.reduce((a, g) => a + g.mem_used_gb, 0);
  const totalVram = gpus.reduce((a, g) => a + g.mem_total_gb, 0);
  const vramPct = totalVram ? Math.round(usedVram / totalVram * 100) : 0;
  const ramPct = m.ram_total_gb ? Math.round(m.ram_used_gb / m.ram_total_gb * 100) : 0;
  vals.push({ pct: m.cpu_pct || 0, color: valColor(m.cpu_pct) });
  vals.push({ pct: ramPct, color: valColor(ramPct) });
  vals.push({ pct: vramPct, color: valColor(vramPct) });
  return vals;
}
const _streamedData = {};
function _streamedCards() {
  return Object.values(_streamedData);
}

async function _loadStatusInner() {
  // poll only while the dashboard is the visible page
  if (document.hidden || !document.querySelector("#tab-dashboard.active")) return;
  await refreshConnectionCaps();
  const grid = $("#status-grid");
  // cold start with a cache: paint the last-good cards IMMEDIATELY, then
  // refresh in place when the fetch returns (no dead spinner, no flicker)
  // Do not paint cached cards until the grouping is known: painting with
  // unknown groups briefly labels every machine "Ungrouped". An explicit
  // empty group list is fine (it genuinely means there are no groups).
  if (_lastStats && _lastGroups !== null &&
      !grid.querySelector(".arch-section") && !grid.querySelector(".machine-status-card"))
    _paintStats(_lastStats, _lastGroups);
  // only show the spinner when we have NOTHING (or no grouping) to show
  else if (!grid.querySelector(".arch-section") && !grid.querySelector(".machine-status-card"))
    grid.innerHTML = loadingSpinner("Loading cluster status…");
  try {
    // Per-machine stream (NDJSON): each machine's line paints its card
    // THE MOMENT that machine's collection finishes — one slow or offline
    // host can no longer delay every other card. A final {totals} line
    // updates the overview bars. Falls back to the bulk endpoint if the
    // stream can't be read.
    const resp = await fetch("/api/stats/stream");
    if (!resp.ok || !resp.body) throw new Error("stream unavailable");
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let totals = null;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl);
        buf = buf.slice(nl + 1);
        if (!line.trim()) continue;
        let ev;
        try { ev = JSON.parse(line); } catch (_) { continue; }
        if (ev.totals) { totals = ev.totals; continue; }
        if (ev.name) _upsertMachineCard(ev);
      }
    }
    $("#machine-count").textContent = _streamedCards().length;
    // update the persisted cache from the streamed data
    if (totals) {
      _lastStats = { data: _streamedCards(), totals };
      try { sessionStorage.setItem("last-stats", JSON.stringify(_lastStats)); } catch (_) {}
    }
    const groups = await api("GET", "/api/groups").catch(() => []);
    _lastGroups = groups;
    try { sessionStorage.setItem("last-groups", JSON.stringify(groups)); } catch (_) {}
    // full repaint only when grouping changed (per-card updates above
    // already refreshed each card in place)
    const wanted = (groups || []).map(g => g.name).join(",");
    if (wanted !== _paintedGrouping) {
      _paintedGrouping = wanted;
      if (_lastStats) _paintStats(_lastStats, groups);
    }
    if (totals) _paintTotals(totals);
  } catch (e) {
    // stream failed (proxy, older backend): fall back to the bulk endpoint
    try {
      const r = await api("GET", "/api/stats");
      _lastStats = r;
      try { sessionStorage.setItem("last-stats", JSON.stringify(r)); } catch (_) {}
      const groups = await api("GET", "/api/groups").catch(() => []);
      _lastGroups = groups;
      try { sessionStorage.setItem("last-groups", JSON.stringify(groups)); } catch (_) {}
      _paintedGrouping = (groups || []).map(g => g.name).join(",");
      _paintStats(r, groups);
    } catch (e2) {
      const grid2 = $("#status-grid");
      if (!grid2.querySelector(".machine-status-card"))
        grid2.innerHTML = `<p class="status-bad">${e2.message}</p>`;
      else
        dashStatus(`stats refresh failed: ${e2.message}`);
    }
  }
  try {
    const s = await api("GET", "/api/swap/status");
    const pill = $("#swap-pill");
    if (pill) pill.innerHTML = `<span class="status-dot ${s.running ? "on" : "off"}"></span> swap: ${s.running ? `up (${s.host}:${s.port})` : "down"}`;
  } catch (e) { /* stats already rendered; swap pill keeps last state */ }
  try {
    const l = await api("GET", "/api/swap/loaded");
    renderLoadedBanner($("#ov-loaded-model"), l);
  } catch (e) { /* banner keeps last state */ }
}

/* Loaded-model banner: one chip per model, wrapped left->right then down.
   5 rows max; anything below is folded into a measured "+N more" that
   expands the banner in place (no internal scroll). */
let _loadedBannerExpanded = false;
let _loadedMeasure = null;
let _loadedResizeHooked = false;

function renderLoadedBanner(banner, l) {
  if (!banner) return;
  _loadedMeasure = null;
  if (!(l && l.loaded && l.loaded.length)) {
    _loadedBannerExpanded = false;
    if (l && l.running) {
      banner.className = "loaded-model-banner idle";
      banner.innerHTML = '<i class="fa-solid fa-cube banner-icon"></i> no model loaded';
    } else {
      banner.className = "loaded-model-banner down";
      banner.innerHTML = '<i class="fa-solid fa-cube banner-icon"></i> llama-swap down';
    }
    return;
  }

  banner.className = "loaded-model-banner";
  banner.innerHTML = "";
  const head = document.createElement("div");
  head.className = "loaded-head";
  const status = document.createElement("span");
  const n = l.loaded.length;
  status.textContent = `▶ ${n} model${n === 1 ? "" : "s"} loaded`;
  const more = document.createElement("button");
  more.type = "button";
  more.className = "loaded-more";
  more.hidden = true;
  head.append(status, more);

  const chips = document.createElement("div");
  chips.className = "loaded-chips";
  for (const id of l.loaded) {
    const chip = document.createElement("span");
    chip.className = "loaded-chip";
    chip.textContent = id;
    chip.title = id;
    chips.appendChild(chip);
  }
  banner.append(head, chips);

  if (!_loadedResizeHooked) {
    _loadedResizeHooked = true;
    window.addEventListener("resize", () => { if (_loadedMeasure) _loadedMeasure(); });
  }

  const MAX_ROWS = 5;
  const measure = () => {
    if (!banner.isConnected || !chips.isConnected) return;
    const chip = chips.firstElementChild;
    if (!chip) return;
    const cs = getComputedStyle(chips);
    const gap = parseFloat(cs.rowGap || cs.gap || "6") || 6;
    const rowH = chip.offsetHeight || 24;
    const tops = [...new Set([...chips.children].map(c => c.offsetTop))]
      .sort((a, b) => a - b);
    const overflow = tops.length > MAX_ROWS;
    more.hidden = !overflow;
    if (!overflow) {
      _loadedBannerExpanded = false;
      chips.style.maxHeight = "none";
      more.textContent = "";
      more.setAttribute("aria-expanded", "false");
      return;
    }
    if (_loadedBannerExpanded) {
      chips.style.maxHeight = "none";
      more.textContent = "Show less";
      more.setAttribute("aria-expanded", "true");
      return;
    }
    const cutoff = tops[MAX_ROWS];
    const hidden = [...chips.children].filter(c => c.offsetTop >= cutoff).length;
    more.textContent = `+${hidden} more`;
    more.setAttribute("aria-expanded", "false");
    chips.style.maxHeight = `${(rowH * MAX_ROWS) + (gap * (MAX_ROWS - 1))}px`;
  };
  _loadedMeasure = measure;
  more.onclick = () => {
    _loadedBannerExpanded = !_loadedBannerExpanded;
    measure();
  };
  requestAnimationFrame(measure);
}

let statsTimer = null;
function _dashboardActive() {
  return !document.hidden && !!document.querySelector("#tab-dashboard.active");
}
function startAutoRefresh() {
  clearInterval(statsTimer);
  statsTimer = null;
  if (!_dashboardActive()) return;
  statsTimer = setInterval(loadStatus, 2000);
  loadStatus();
  loadReadiness();
}
// Pause polling/streams while the page is hidden or off their tab. Background
// tabs otherwise kept rebuilding DOM and holding log/sched WebSockets forever.
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    clearInterval(statsTimer);
    statsTimer = null;
    logsDisconnect();
    faultDisconnect();
    stopVizActivityPolling();
    stopFlowVisualizer();
    smStop();
    perfStop();
    clearInterval(_userTimer);
    _userTimer = null;
  } else {
    initFaultWatch();
    if (_dashboardActive()) startAutoRefresh();
    if ($("#tab-logs")?.classList.contains("active")) logsConnect();
    if ($("#tab-visualizer")?.classList.contains("active")) initFlowVisualizer();
    if ($("#tab-addons-rag")?.classList.contains("active") &&
        document.getElementById("memory-viz-canvas")?._vizRaf)
      startVizActivityPolling();
    if ($("#tab-swapmetrics")?.classList.contains("active")) smStart();
    if ($("#tab-perf")?.classList.contains("active")) perfStart();
    if ($("#tab-user")?.classList.contains("active")) {
      loadUser();
      clearInterval(_userTimer);
      _userTimer = setInterval(_userRefreshVisible, 10000);
    }
  }
});
function stopAutoRefresh() {
  clearInterval(statsTimer);
  statsTimer = null;
}

/* Two-click arm (no native confirm()/alert() — those get blocked or
   suppressed and leave dead buttons with zero feedback). First click
   arms, second click within 6s executes. Result goes inline. */
function dashStatus(msg) {
  console.log("[ui]", msg);
  const el = $("#dash-action-status");
  if (el) el.textContent = msg;
}
function armed(btn, label) {
  if (!btn.dataset.armed) {
    btn.dataset.armed = "1";
    btn.textContent = "Sure?";
    dashStatus(`${label}: click again to confirm`);
    setTimeout(() => {
      delete btn.dataset.armed;
      if (!btn.disabled) btn.textContent = label;
    }, 6000);
    return false;
  }
  delete btn.dataset.armed;
  return true;
}

on("#stop-swap", "click", async (e) => {
  const btn = e.currentTarget;
  dashStatus("stop-all clicked");
  if (!armed(btn, "Stop All")) return;
  btn.disabled = true; btn.textContent = "evicting…";
  dashStatus("stopping llama-swap + all RPC…");
  try {
    const r = await api("POST", "/api/swap/stop", {});
    dashStatus(`swap stop response: ${JSON.stringify(r)}`);
    let msg = `${r.host}: ${r.stopped ? "stopped" : "STILL RUNNING"}`;
    try {
      const q = await api("POST", "/api/rpc/stop-all");
      dashStatus(`rpc stop-all response: ${JSON.stringify(q)}`);
      const failed = q.filter(x => !x.killed).map(x => x.machine);
      msg += failed.length
        ? ` || rpc FAILED on: ${failed.join(", ")}`
        : ` || rpc: ${q.map(x => `${x.machine}: cleared`).join(" | ")}`;
    } catch (e2) { msg += ` || rpc stop failed: ${e2.message}`; }
    dashStatus(msg);
  } catch (err) {
    console.error("[ui] stop-all failed:", err);
    dashStatus(`Stop All failed: ${err.message}`);
  }
  btn.disabled = false; btn.textContent = "Stop All";
  loadStatus();
});

on("#restart-app", "click", async (e) => {
  const btn = e.currentTarget;
  dashStatus("restart-app clicked");
  if (!armed(btn, "Restart App")) return;
  btn.disabled = true; btn.textContent = "restarting…";
  dashStatus("stopping llama-swap + RPC, restarting web app (3s)…");
  try {
    const r = await api("POST", "/api/restart", {});
    dashStatus(`${r.message} — page will reload in 3s`);
    setTimeout(() => location.reload(), 3500);
  } catch (err) {
    console.error("[ui] restart-app failed:", err);
    dashStatus(`Restart failed: ${err.message}`);
    btn.disabled = false; btn.textContent = "Restart App";
  }
});

on("#start-all", "click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true; btn.dataset.busy = "1"; btn.textContent = "starting…";
  dashStatus("starting RPC on all machines + llama-swap (takes a minute+)…");
  try {
    const r = await api("POST", "/api/start-all");
    dashStatus(`start-all raw: ${JSON.stringify(r)}`);
    const rpcPart = (r.rpc || [])
      .map(x => `${x.machine}: ${x.running ? `up (:${x.port})` : "DOWN"}`)
      .join(" | ");
    const sw = r.swap || {};
    dashStatus(`rpc: ${rpcPart} || swap: `
      + (sw.failed ? `FAILED (${sw.error || "see Launch tab"})`
                   : `live on :${sw.port} (${sw.host})`));
  } catch (err) {
    console.error("[ui] start-all failed:", err);
    dashStatus(`Start All failed: ${err.message}`);
  }
  // While the daemon is up the button stays disabled (re-launch would pile
  // up another instance) — sync from live status, not from intent.
  delete btn.dataset.busy;
  btn.textContent = "Start All";
  try {
    const st = await api("GET", "/api/swap/status");
    syncStartAll(st);
    if (!st.running) { btn.disabled = false; }
    else btn.textContent = "Start All";
  } catch (_) { btn.disabled = false; }
  loadStatus();
});

/* ---------------- machines ---------------- */
const EMPTY_MACHINE = { name: "", ip: "", username: "", password: "", port: 1, transport: "agent", agent_port: 8198, agent_token: "", role: "peer", os: "linux", rpc_port: 50052, gpu: "", llama_bin: "", model_dir: "", rdma: false, rdma_ip: "", rdma_dev: "", rdma_gid: "", rdma_cm: false };

async function defaultLlamaBin() {
  const s = await getAppSettings();
  return s.llama_bin || "~/llama.cpp/build/bin";
}

function syncTransportFields() {
  // Agent-only: legacy login fields are retired. Keep the hidden inputs
  // for payload compatibility but never show or require them.
  for (const id of ["m-username-label", "m-password-label", "m-port-label"]) {
    const el = $("#" + id);
    if (el) el.style.display = "none";
  }
  for (const id of ["m-agent-port-label", "m-agent-token-label"]) {
    const el = $("#" + id);
    if (el) el.style.display = "";
  }
  const user = $("#m-username");
  if (user) user.required = false;
  const tr = $("#m-transport");
  if (tr) tr.value = "agent";
}

function syncRoleFields() {
  const master = ($("#m-role")?.value || "peer") === "master";
  for (const id of ["m-agent-port-label", "m-agent-token-label"]) {
    const el = $("#" + id);
    if (el) el.style.display = master ? "none" : "";
  }
}

function syncRdmaFields() {
  const on = Boolean($("#m-rdma")?.checked);
  const box = $("#m-rdma-options");
  if (box) box.hidden = !on;
  const toggle = $("#m-rdma-toggle");
  if (toggle) toggle.setAttribute("aria-pressed", on ? "true" : "false");
  const label = $("#m-rdma-label");
  if (label) label.textContent = on ? "RDMA on" : "RDMA off";
  for (const id of ["m-rdma-ip", "m-rdma-dev", "m-rdma-gid", "m-rdma-cm"]) {
    const el = $("#" + id);
    if (el) el.disabled = !on;
  }
}

function machineFormLoad(m, isEdit) {
  // isEdit=true only when opening a SAVED machine via Edit. Discovery fills
  // (discoveredFill) also carry a suggested name but are still a new machine —
  // conflating the two hid the wizard on step 3 (the reported bug).
  // Resets the edit-wizard override; callers that need it set it afterwards.
  wizForceWizard = false;
  const editing = isEdit ?? Boolean(m.name);
  $("#machine-original-name").value = editing ? (m.name || "") : "";
  $("#m-name").value = m.name || "";
  $("#m-ip").value = m.ip || "";
  $("#m-username").value = "";
  $("#m-password").value = "";
  $("#m-agent-token").value = ""; // write-only: stored in the vault
  const atHint = $("#m-agent-token-hint");
  if (atHint) atHint.textContent = (editing && m.agent_token_set)
    ? "Token saved in vault — leave blank to keep, type to replace."
    : (editing ? "No agent token saved — type one to set it." : "Stored encrypted in the vault, never YAML.");
  const pwHint = $("#m-password-hint");
  if (pwHint) pwHint.textContent = (editing && m.password_set)
    ? "Password saved in vault — leave blank to keep, type to replace."
    : (editing ? "No password saved — type one to set it." : "Stored encrypted in the vault (.env).");
  $("#m-port").value = 1;
  $("#m-transport").value = "agent";
  $("#m-agent-port").value = m.agent_port ?? 8198;
  syncTransportFields();
  $("#m-role").value = m.role || "peer";
  syncRoleFields();
  $("#m-os").value = m.os || "linux";
  $("#m-gpu-vendor").value = m.gpu_vendor || "nvidia";
  $("#m-rpc-port").value = m.rpc_port ?? 50052;
  $("#m-gpu").value = m.gpu || "";
  $("#m-ram").value = m.ram_total_gb || "";
  $("#m-llama-bin").value = m.llama_bin || "";
  $("#m-model-dir").value = m.model_dir || "";
  // hint shows global default when no override — machine-specific wins when set
  defaultLlamaBin().then(d => {
    const hint = $("#m-llama-bin-hint");
    if (hint) hint.textContent = m.llama_bin ? `override — will use this, not global (${d})` : `empty → inherits global default: ${d}`;
    if (!m.llama_bin) $("#m-llama-bin").placeholder = d + " (global default)";
    else $("#m-llama-bin").placeholder = d + " (global)";
  });
  const ex = m.expose || {};
  $("#m-expose-mode").value = ex.mode || "both";
  $("#m-expose-gpus").value = (ex.gpus || []).join(",");
  const avail = (m.gpu || "").split(",").filter(Boolean);
  $("#m-expose-gpus").placeholder = avail.length ? `available: ${avail.join(",")}` : "all (not detected)";
  $("#m-rdma").checked = Boolean(m.rdma);
  $("#m-rdma-ip").value = m.rdma_ip || "";
  $("#m-rdma-dev").value = m.rdma_dev || "";
  $("#m-rdma-gid").value = m.rdma_gid || "";
  $("#m-rdma-cm").checked = Boolean(m.rdma_cm);
  syncRdmaFields();
  $("#machine-cancel").hidden = !editing;
  // add mode = 3-step wizard (Scan → Select → Configure), one step at a
  // time; edit mode skips the wizard and shows Configure directly
  wizShow(editing ? 3 : 1);
  if (!editing) {
    discoverInit();
  }
}

/* ---- add-machine wizard: Scan → Select → Configure ---- */
let wizStep = 1;
let wizSelection = null;  // ip picked in step 2 (row click or Select →)
let wizForceWizard = false;  // edit flow: keep wizard chrome visible even with original-name set
function wizEditing() { return Boolean($("#machine-original-name").value) && !wizForceWizard; }
function wizShow(n) {
  wizStep = Math.min(3, Math.max(1, n));
  const editing = wizEditing();
  for (const s of [1, 2, 3]) {
    const el = $("#wiz-step-" + s);
    if (el) el.hidden = editing ? (s !== 3) : (s !== wizStep);
  }
  document.querySelectorAll("#wiz-indicator li").forEach(li => {
    const s = parseInt(li.dataset.s, 10);
    li.classList.toggle("active", !editing && s === wizStep);
    li.classList.toggle("done", !editing && s < wizStep);
  });
  $("#wiz-indicator").style.display = editing ? "none" : "";
  $("#wiz-nav").style.display = editing ? "none" : "";
  const editBar = $("#machine-edit-actions");
  if (editBar) editBar.hidden = !editing;
  $("#wiz-back").disabled = wizStep === 1;
  // Continue on the last step acts as Save (the separate Save button is retired)
  $("#wiz-next").hidden = false;
  $("#wiz-next").textContent = wizStep === 3 ? "Save ✓" : "Continue →";
  $("#wiz-save").hidden = true;
  const origName = $("#machine-original-name").value;
  if (!origName) $("#machine-form-title").textContent = `Add machine — step ${wizStep} of 3`;
  else if (editing) $("#machine-form-title").textContent = `Edit ${origName}`;
  else $("#machine-form-title").textContent = `Edit ${origName} — step ${wizStep} of 3`;
  // fingerprint check every time Configure is reached (new machine: TOFU
  // notice; known host: shows pinned key + mismatch warning)
  if (wizStep === 3) showHostFingerprint();
}
function wizClearPick() {
  wizSelection = null;
  document.querySelectorAll("#d-results tr.wiz-selected").forEach(tr => tr.classList.remove("wiz-selected"));
  const man = $("#wiz-manual-ip");
  if (man) man.value = "";
}
function wizPickedIp() {
  if (wizSelection) return wizSelection;
  const man = ($("#wiz-manual-ip") || {}).value;
  return (man || "").trim();
}
function wizNext() {
  if (wizEditing()) return;
  if (wizStep >= 3) { $("#machine-form").requestSubmit(); return; }
  if (wizStep === 1) { wizShow(2); return; }
  // step 2 → 3 needs one machine: a selected row or a manual IP
  // (edit flow with no new pick just keeps the loaded values)
  const ip = wizPickedIp();
  if (!ip) {
    if ($("#machine-original-name").value) { wizShow(3); return; }
    toast("Select a discovered machine or enter an IP manually", "bad"); return;
  }
  const h = DISCOVERED[ip];
  if (h) { discoveredFill(h); return; }  // fills form + advances to 3
  $("#m-ip").value = ip;
  wizShow(3);
  toast("Verify the details, then Save (Save verifies the peer agent before storing)", "ok");
}
on("#m-pair-load", "click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.textContent = "Loading…";
  try {
    const r = await api("GET", "/api/onboarding/pairing-command");
    $("#m-pair-unix").textContent = r.unix || "";
    $("#m-pair-windows").textContent = r.windows || "";
    $("#m-pair-box").hidden = false;
    $("#m-pair-note").textContent = r.note || "";
    const tokField = $("#m-agent-token");
    if (tokField && r.token) {
      tokField.value = r.token;
      tokField.dispatchEvent(new Event("input", { bubbles: true }));
    }
  } catch (err) {
    toast(err.message, "bad");
  }
  btn.disabled = false;
  btn.textContent = "Show pairing command";
});
on("#wiz-next", "click", wizNext);
on("#wiz-back", "click", () => { if (!wizEditing() && wizStep > 1) wizShow(wizStep - 1); });
on("#wiz-cancel", "click", () => { wizClearPick(); machineFormLoad(EMPTY_MACHINE, false); });

/* ---- peer-agent pre-save check ----
   On entering Configure for a NEW machine, probe the peer agent and show
   whether it is reachable before the machine is stored. */
async function showHostFingerprint() {
  const box = $("#m-fingerprint");
  if (!box) return;
  const ip = $("#m-ip").value.trim();
  if (!ip) { box.textContent = ""; return; }
  if (($("#m-role")?.value || "peer") === "master") {
    box.innerHTML = '<span class="hint"><i class="fa-solid fa-server"></i> Local master — managed directly by the app; no peer agent needed.</span>';
    return;
  }
  const tok = ($("#m-agent-token")?.value || "").trim();
  const editing = Boolean($("#machine-original-name").value);
  const tokHint = ($("#m-agent-token-hint")?.textContent || "");
  const savedToken = editing && /leave blank to keep/i.test(tokHint);
  if (!tok && !savedToken) {
    box.innerHTML = '<span class="hint"><i class="fa-solid fa-plug"></i> Agent discovered — enter its token to verify. Tokens are never broadcast by discovery.</span>';
    return;
  }
  box.innerHTML = '<span class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Checking peer agent…</span>';
  try {
    const a = await api("POST", "/api/machines/agent-check", {
      ip,
      agent_port: parseInt($("#m-agent-port").value, 10) || 8198,
      agent_token: $("#m-agent-token").value,
      name: $("#machine-original-name").value || $("#m-name").value.trim(),
    });
    box.innerHTML = `<span class="status-ok"><i class="fa-solid fa-plug"></i> Peer agent connected — v${escHtml(a.agent_version || "?")} (protocol ${escHtml(String(a.protocol_version ?? "?"))})</span>`;
  } catch (e) {
    box.innerHTML = `<span class="status-bad"><i class="fa-solid fa-plug"></i> Peer agent check failed: ${escHtml(e.message)}</span>`;
  }
}

function machineFormRead() {
  return {
    name: $("#m-name").value.trim(),
    ip: $("#m-ip").value.trim(),
    username: "",
    password: "",
    port: 1,
    transport: "agent",
    agent_port: parseInt($("#m-agent-port").value, 10) || 8198,
    agent_token: $("#m-agent-token").value,
    role: $("#m-role").value,
    os: $("#m-os").value,
    gpu_vendor: $("#m-gpu-vendor").value,
    rpc_port: parseInt($("#m-rpc-port").value, 10),
    gpu: $("#m-gpu").value.trim(),
    ram_total_gb: parseFloat($("#m-ram").value) || null,
    llama_bin: $("#m-llama-bin").value.trim(),
    model_dir: $("#m-model-dir").value.trim(),
    expose: {
      mode: $("#m-expose-mode").value,
      gpus: $("#m-expose-gpus").value.split(",").map(s => s.trim()).filter(Boolean),
    },
    rdma: $("#m-rdma").checked,
    rdma_ip: $("#m-rdma-ip").value.trim(),
    rdma_dev: $("#m-rdma-dev").value.trim(),
    rdma_gid: $("#m-rdma-gid").value.trim(),
    rdma_cm: $("#m-rdma-cm").checked,
  };
}

async function loadMachines(skipCaps = false) {
  const body = $("#machines-list");
  if (!skipCaps) await refreshConnectionCaps();
  if (body && !body.querySelector(".arch-section") && !body.querySelector(".scan-model"))
    body.innerHTML = loadingSpinner("Loading machines…");
  const machines = await api("GET", "/api/machines");
  let groups = [];
  try { groups = await api("GET", "/api/groups"); } catch (_) {}
  let readiness = {};
  try { readiness = (await fetchReadiness()).machines || {}; } catch (_) {}
  body.innerHTML = "";
  // build machine -> groups map
  const machineGroups = new Map();
  for (const g of groups) {
    for (const mn of (g.machines || [])) {
      if (!machineGroups.has(mn)) machineGroups.set(mn, []);
      machineGroups.get(mn).push(g.name);
    }
  }
  // group machines by their group membership; ungrouped go in their own section
  const sections = new Map();  // sectionTitle -> [machines]
  for (const m of machines) {
    const gs = machineGroups.get(m.name) || [];
    if (gs.length) {
      for (const g of gs) {
        if (!sections.has(g)) sections.set(g, []);
        sections.get(g).push(m);
      }
    } else {
      if (!sections.has("Ungrouped")) sections.set("Ungrouped", []);
      sections.get("Ungrouped").push(m);
    }
  }
  const sortedTitles = Array.from(sections.keys()).sort((a, b) =>
    a.toLowerCase().localeCompare(b.toLowerCase()));
  for (const title of sortedTitles) {
    const secMachines = sections.get(title).sort((a, b) =>
      (a.name || "").toLowerCase().localeCompare((b.name || "").toLowerCase()));
    const { sec, archBody: secBody } = makeArchSection(body, "machines:" + title, title, secMachines.length);
    for (const m of secMachines) {
      const tr = document.createElement("div");
      const rr = readiness[m.name];
      const needsEngines = !!(rr && (!(rr.llama_cpp || {}).installed
                                    || !(rr.llama_rpc || {}).installed));
      const needsSwap = !!(rr && rr.is_swap_host
                           && !(rr.llama_swap || {}).installed);
      tr.innerHTML = `
      <div class="scan-main"><div class="scan-title">${osIcon(m)}${m.name}${m.role === "master" ? ' <span class="badge badge-master">master</span>' : ""}</div>
        <small>${m.ip} · ${m.role} (${m.os}) · GPUs: ${m.gpu || "-"} · ${exposeHTML(m)} · ${connectionBadge(m)}</small>${readinessBadgeHTML(rr)}
        ${detectedHTML(m)}</div>
      <div class="scan-model-actions">
        <button class="small" data-act="edit">Edit</button>
        <button class="small" data-act="detect">Detect</button>
        <button class="small" data-act="engine-action" data-missing="${needsEngines ? "1" : "0"}" title="${needsEngines ? "Install llama.cpp + RPC" : "Reinstall llama.cpp + RPC"}">${needsEngines ? "Install engines" : "Reinstall engines"}</button>
        <span class="badge" data-engine-kind title="Derived from the installed llama.cpp — informational">…</span>
        ${needsSwap ? '<button class="small" data-act="install-swap">Install llama-swap</button>' : ""}
        ${(m.role === "master" || m.is_local) ? '<button type="button" class="badge" data-app-version data-act="app-update" style="border:0;background:var(--accent-dim);color:var(--accent);cursor:pointer;font-family:inherit" title="Update farm app">app …</button>' : ""}
        ${(m.role === "master" || m.is_local) ? "" : '<button class="small" data-act="agent-update" title="Install or update the peer agent on this machine">Agent ⟳</button>'}
        <button class="small danger" data-act="delete">Delete</button>
      </div>`;
      tr.classList.add("scan-model");
      tr.dataset.machineName = m.name;
      if (m.role === "master" || m.is_local) {
        const appPill = tr.querySelector('[data-app-version]');
        hydrateAppVersion(appPill);
        wireAppUpdate(appPill);
      }
      const engineBtn = tr.querySelector('[data-act="engine-action"]');
      if (engineBtn) engineBtn.onclick = async (e) => {
        const btn = e.currentTarget;
        const mode = btn.dataset.mode || (btn.dataset.missing === "1" ? "install" : "reinstall");
        const confirmMsg = mode === "install"
          ? `Install llama.cpp + RPC on ${m.name} through the peer agent?`
          : mode === "update"
            ? `Update llama.cpp on ${m.name}?\n\nSource builds are rebuilt in place (custom flags kept); prebuilt installs stop that machine's llama processes first. Continue?`
            : `Cleanly reinstall llama.cpp + RPC on ${m.name}?\n\nExisting binaries will be overwritten.`;
        if (!await uiConfirm(confirmMsg)) return;
        const prevRaw = parseInt(btn.dataset.build || "", 10);
        const prevBuild = Number.isFinite(prevRaw) ? prevRaw : null;
        const expRaw = mode === "update"
          ? parseInt(btn.dataset.latestBuild || "", 10) : NaN;
        const expected = Number.isFinite(expRaw) ? expRaw : null;
        btn.dataset.busy = "1";
        btn.disabled = true; btn.textContent = mode === "install" ? "Installing…" : mode === "update" ? "Updating…" : "Reinstalling…";
        try {
          const job = await runLlamaCppUpdate(m.name, (state) => {
            btn.textContent = state === "stopping" ? "Stopping…"
              : state === "installing" ? "Installing…"
              : state === "updating" ? "Rebuilding…" : btn.textContent;
          }, mode === "reinstall");
          if (job.state !== "done") {
            toast(`${mode} failed on ${m.name}: ${(job.result && job.result.detail) || "failed"}`, "bad");
            delete btn.dataset.busy;
            btn.disabled = false;
            await loadReadiness(true); loadMachines();
            return;
          }
          // Do not allow a second click until the new binary is proven
          // serving the expected build. Large builds can take minutes.
          btn.disabled = true;
          btn.textContent = "Verifying… (up to 30 min)";
          await waitForEngineVersion(m.name, expected, prevBuild, mode);
          toast(mode === "install" ? `llama.cpp + RPC installed on ${m.name}`
                : mode === "update" ? `llama.cpp updated on ${m.name}`
                : `llama.cpp + RPC reinstalled on ${m.name}`, "ok");
        } catch (err) {
          toast(err.message, "bad");
          delete btn.dataset.busy;
          btn.disabled = false;
        }
        delete btn.dataset.busy;
        await loadReadiness(true); loadMachines();
      };
      const installSwapBtn = tr.querySelector('[data-act="install-swap"]');
      if (installSwapBtn) installSwapBtn.onclick = async (e) => {
        const btn = e.currentTarget;
        if (!await uiConfirm(`Install llama-swap on ${m.name}?`)) return;
        btn.disabled = true; btn.textContent = "Installing…";
        try {
          const r = await api("POST", `/api/install-llama-swap?name=${encodeURIComponent(m.name)}`);
          toast(r.detail || `llama-swap installed on ${m.name}`, "ok");
        } catch (err) {
          toast(`llama-swap install failed: ${err.message}`, "bad");
        }
        await loadReadiness(true); loadMachines();
      };
      const agentUpdateBtn = tr.querySelector('[data-act="agent-update"]');
      if (agentUpdateBtn) agentUpdateBtn.onclick = async (e) => {
        const btn = e.currentTarget;
        if (!await uiConfirm(`Install/update the peer agent on ${m.name}?\n\nThe agent will be restarted.`)) return;
        btn.disabled = true;
        btn.dataset.busy = "1";
        const old = btn.textContent;
        btn.textContent = "Updating agent…";
        try {
          const r = await api("POST", `/api/machines/${encodeURIComponent(m.name)}/update-agent`);
          toast(r.skipped ? `${m.name}: ${r.detail || "no peer agent needed"}`
                          : `${m.name}: peer agent ${r.agent_version || "updated"}`,
                "ok");
          loadMachines(true);
        } catch (err) {
          toast(`Agent update failed on ${m.name}: ${err.message}`, "bad");
          delete btn.dataset.busy;
          btn.disabled = false;
          btn.textContent = old;
        }
      };
      tr.querySelector('[data-act="detect"]').onclick = async (e) => {
        const btn = e.target;
        btn.disabled = true; btn.textContent = "detecting...";
        try {
          await api("POST", `/api/machines/${m.name}/detect`);
          loadMachines();
        } catch (err) { toast(`detect failed on ${m.name}: ${err.message}`, "bad"); btn.disabled = false; btn.textContent = "Detect"; }
      };
      tr.querySelector('[data-act="delete"]').onclick = async (e) => {
        const btn = e.currentTarget;
        if (!armed(btn, "Delete")) return;
        btn.disabled = true;
        try {
          await api("DELETE", `/api/machines/${encodeURIComponent(m.name)}`);
          toast(`Deleted machine ${m.name}`, "ok");
          loadMachines();
        } catch (err) { toast(`Delete failed: ${err.message}`, "bad"); btn.disabled = false; btn.textContent = "Delete"; }
      };
      tr.querySelector('[data-act="edit"]').onclick = () => {
        // edit walks the same Scan → Select → Configure wizard, opening at
        // Select with the saved config loaded; Save PUTs to the original name
        machineFormLoad(m, true);
        wizForceWizard = true;
        wizClearPick();
        discoverInit();
        wizShow(2);
        document.querySelector("#machine-form").scrollIntoView({ behavior: "smooth", block: "start" });
      };
      secBody.appendChild(tr);
      if (engineBtn) engineBtn.dataset.mode = needsEngines ? "install" : "reinstall";
      fillInlineUpdateState(tr, m.name, true);
      fillAgentUpdateState(tr, m.name);
    }
    body.appendChild(sec);
  }
}

/* Inline Update button state: when the machine is already on the newest
   upstream release, the button becomes a disabled 'on latest' chip (the
   update job would short-circuit anyway); behind latest it shows the
   current→latest build jump it will perform. Falls back to a plain
   Update button when the version can't be probed (offline machine). */
function fillAgentUpdateState(tr, name) {
  const btn = tr.querySelector('[data-act="agent-update"]');
  if (!btn || btn.dataset.busy === "1") return;
  api("GET", `/api/machines/${encodeURIComponent(name)}/agent-version`)
    .then(v => {
      if (!btn.isConnected) return;
      if (v.local) {
        btn.hidden = true;
        btn.style.display = "none";
        btn.title = "The UI host is managed locally; it runs no peer agent.";
        return;
      }
      if (v.on_latest) {
        btn.disabled = true;
        btn.textContent = "Agent on latest";
        btn.title = v.current
          ? `peer agent ${v.current} already contains the latest agent changes`
          : "peer agent is already on the current version";
      } else if (v.current && v.latest) {
        btn.disabled = false;
        btn.textContent = `Agent ${v.current}→${v.latest}`;
        btn.title = `peer agent ${v.current} → ${v.latest}`;
      } else if (v.latest) {
        btn.disabled = false;
        btn.textContent = `Install agent ${v.latest}`;
        btn.title = "peer agent is not installed or unreachable";
      }
    }).catch(() => { /* keep the plain Agent button */ });
}

async function waitForEngineVersion(name, expectedBuild, previousBuild, mode,
                                     timeoutMs = 30 * 60 * 1000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      const v = await api("GET",
        `/api/machines/${encodeURIComponent(name)}/llama-cpp-version`);
      const build = v.build;
      if (build != null) {
        if (expectedBuild != null && build >= expectedBuild) return v;
        if (expectedBuild == null && mode === "install"
            && previousBuild != null && build !== previousBuild) return v;
        if (expectedBuild == null && mode === "install"
            && previousBuild == null && build > 0) return v;
        if (expectedBuild == null && mode === "update"
            && previousBuild != null && build !== previousBuild) return v;
        if (expectedBuild == null && mode === "reinstall"
            && previousBuild != null && build !== previousBuild) return v;
        if (expectedBuild == null && previousBuild == null && build > 0) return v;
      }
    } catch (_) {}
    await new Promise(r => setTimeout(r, 5000));
  }
  throw new Error(`timed out after 30 min waiting for the new llama.cpp build on ${name}`);
}

function fillInlineUpdateState(tr, name, force = false) {
  const btn = tr.querySelector('[data-act="engine-action"]');
  if (!btn) return;
  if (btn.dataset.missing === "1") return;   // missing engines: keep Install
  if (btn.dataset.busy === "1") return;      // update in flight: don't overwrite
  const now = Date.now();
  if (!force && btn.dataset.verChecked &&
      now - Number(btn.dataset.verChecked) < 30000) return;
  btn.dataset.verChecked = String(now);
  api("GET", `/api/machines/${encodeURIComponent(name)}/llama-cpp-version`)
    .then(v => {
      if (!btn.isConnected) return;          // grid re-rendered meanwhile
      const kindEl = tr.querySelector('[data-engine-kind]');
      if (kindEl) {
        kindEl.textContent = v.kind === "source" ? "source build"
                           : v.kind === "prebuilt" ? "prebuilt" : "unknown";
        kindEl.title = `installed as ${v.kind || "unknown"} (derived; informational)`;
      }
      btn.dataset.build = v.build != null ? String(v.build) : "";
      btn.dataset.latestBuild = v.latest_build != null ? String(v.latest_build) : "";
      if (v.on_latest) {
        btn.textContent = "Reinstall engines";
        btn.dataset.mode = "reinstall";
        btn.title = `already on the newest llama.cpp release (${v.latest})`;
      } else if (v.build != null && v.latest_build != null && v.build < v.latest_build) {
        btn.textContent = `Update ${v.build}→${v.latest_build}`;
        btn.dataset.mode = "update";
        btn.title = `current build ${v.build}, latest ${v.latest} (${v.latest_build})`;
      } else {
        btn.textContent = "Reinstall engines";
        btn.dataset.mode = "reinstall";
      }
      btn.disabled = false;
    }).catch(() => { /* unprobed/offline: keep Reinstall */ });
}

function detectedHTML(m) {
  const d = m.detected;
  if (!d) return '<span class="status-warn">not detected</span>';
  const gpus = d.gpu_names || [];
  if (!gpus.length) {
    return `<div class="detected">
      <div>CPU only</div>
      <small>${d.cores || "?"} cores, ${d.ram_total_gb || "?"} GB RAM</small>
    </div>`;
  }
  return `<div class="detected">
    <div>${gpus.length} GPU(s), ${d.vram_total_gb} GB VRAM</div>
    <small>${gpus.join(", ")}</small>
    <small>${d.cores} cores, ${d.ram_total_gb} GB RAM</small>
  </div>`;
}

function exposeHTML(m) {
  const ex = m.expose || {};
  const mode = ex.mode || "both";
  const gpus = ex.gpus || [];
  const gpuNote = gpus.length ? ` (${gpus.join(",")})` : " (all)";
  return `${mode}${gpuNote}`;
}

on("#detect-connections-btn", "click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true; btn.textContent = "Detecting connections…";
  try {
    await refreshConnectionCaps(true);
    await loadMachines(true);
    toast("Connection types refreshed", "ok");
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false; btn.textContent = "Detect Connections";
});
on("#detect-all-btn", "click", async (e) => {
  const btn = e.target;
  btn.disabled = true; btn.textContent = "Detecting...";
  try {
    const r = await api("POST", "/api/machines/detect-all");
    const n = (r.synced_models || []).length;
    toast(`Detected hardware on: ${(r.updated || []).join(", ") || "none (all offline?)"}`
      + (n ? ` — synced ${n} model config${n === 1 ? "" : "s"} to new hardware` : ""), "ok");
    loadMachines(); loadModels();
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false; btn.textContent = "Detect Hardware (all machines)";
});

/* ---------------- network discovery (inside Add-machine form) ---------------- */
const DISCOVERED = {};   // ip -> discovery result entry

async function discoverInit() {
  try {
    const r = await api("GET", "/api/discover/subnets");
    const sel = $("#d-subnet");
    if (!sel.options.length)
      sel.innerHTML = (r.subnets || []).map(s =>
        `<option value="${escHtml(s)}"${s === r.default ? " selected" : ""}>${escHtml(s)}${s === r.default ? " (this network)" : ""}</option>`
      ).join("");
  } catch (_) { /* dropdown stays empty; scan will error visibly */ }
  syncDiscoveryMode();
}

function syncDiscoveryMode() {
  // Agent-only discovery: UDP peer-agent responder, no network sweep.
  const subnet = $("#d-subnet-label");
  const port = $("#d-port-label");
  if (subnet) subnet.style.display = "none";
  if (port) port.style.display = "none";
  const mode = $("#d-mode");
  if (mode) mode.value = "peer";
  const hint = $("#wiz-scan-hint");
  if (hint) hint.textContent = "Hit Scan to discover peers advertising the Llama RPC Farm agent (UDP 8199). Peer agents are installed from their own platform package.";
}
on("#d-mode", "change", syncDiscoveryMode);

function gpuPrefix(vendor) {
  const v = (vendor || "").toLowerCase();
  return v === "amd" ? "ROCm" : v === "apple" ? "Metal" : v === "intel" ? "SYCL" : "CUDA";
}
// ~80% usable RAM for a chip label; sub-GB boards (Pi Zero = 0.4 GB)
// must not round down to "0 GB".
function ramChipGB(gb) {
  const g = Number(gb) || 0;
  const v = g * 0.8;
  return g >= 1 ? String(Math.round(v)) : String(Math.round(v * 10) / 10);
}
const CONN_CAPS = {};
let _connCapsAt = 0;
async function refreshConnectionCaps(force = false) {
  if (!force && Date.now() - _connCapsAt < 30000) return CONN_CAPS;
  try {
    const r = await api("GET", "/api/machines/connections");
    for (const k of Object.keys(CONN_CAPS)) delete CONN_CAPS[k];
    Object.assign(CONN_CAPS, r || {});
    _connCapsAt = Date.now();
  } catch (_) { /* keep last known caps */ }
  return CONN_CAPS;
}
function connCaps(m) {
  return (m && m.name && CONN_CAPS[m.name]) || (m && m.mode ? m : {});
}
function connectionLabel(m) {
  if (m && m.is_local) return "local";
  const caps = connCaps(m);
  const c = caps.mode || (m && (m.connection || m.transport)) || "agent";
  return c === "agent" ? "agent only"
    : c === "local" ? "local"
    : c === "none" ? "unreachable"
    : "agent only";
}
function connectionBadge(m) {
  const caps = connCaps(m);
  const c = (m && m.is_local) ? "local"
    : caps.mode || (m && (m.connection || m.transport)) || "agent";
  const icon = c === "local" ? "fa-house"
    : c === "both" ? "fa-link"
    : c === "agent" ? "fa-plug"
    : c === "none" ? "fa-triangle-exclamation"
    : "fa-terminal";
  const cls = c === "none" ? " status-bad" : "";
  return `<span class="badge badge-conn${cls}" title="Detected connection: ${connectionLabel(m)}"><i class="fa-solid ${icon}"></i> ${connectionLabel(m)}</span>`;
}
// The raspberry mark is the farm's "ARM Linux / SBC" icon: every 64-bit
// Linux ARM machine (Raspberry Pi, Jetson Nano, other boards) uses it,
// while x86 Linux keeps the penguin. Board/arch come from hardware detect
// (or the agent's discovery identity).
function isArmLinux(m) {
  if (!m || typeof m !== "object") return false;
  const os = String(m.os || "").toLowerCase();
  if (os && os !== "linux") return false;
  const arch = String((m.detected && m.detected.arch) || m.arch || "")
    .toLowerCase();
  if (arch === "arm64" || arch === "aarch64") return true;
  const board = String((m.detected && m.detected.board) || m.board || "")
    .toLowerCase();
  return board.includes("raspberry pi") || board.includes("jetson")
    || board.includes("tegra");
}

function armIconTitle(m) {
  const board = String(
    (m && ((m.detected && m.detected.board) || m.board)) || "");
  if (/raspberry pi/i.test(board)) return "Raspberry Pi (ARM Linux)";
  if (/jetson|tegra/i.test(board)) return "NVIDIA Jetson (ARM Linux)";
  return "ARM Linux";
}

function machineGlyph(m, cls = "") {
  const extra = cls ? " " + cls : "";
  if (isArmLinux(m)) {
    return '<i class="fa-brands fa-raspberry-pi' + extra + '" title="'
      + armIconTitle(m) + '"></i>';
  }
  return '<i class="fa-solid fa-server' + extra + '"></i>';
}

function osIcon(osOrMachine) {
  if (osOrMachine && typeof osOrMachine === "object") {
    if (isArmLinux(osOrMachine)) {
      return '<i class="fa-brands fa-raspberry-pi os-icon" title="'
        + armIconTitle(osOrMachine) + '"></i>';
    }
    return osIcon(osOrMachine.os);
  }
  const o = (osOrMachine || "").toLowerCase();
  if (o === "windows") return '<i class="fa-brands fa-windows os-icon" title="Windows"></i>';
  if (o === "macos" || o === "darwin") return '<i class="fa-brands fa-apple os-icon" title="macOS"></i>';
  if (o === "linux") return '<i class="fa-brands fa-linux os-icon" title="Linux"></i>';
  return '<i class="fa-solid fa-server os-icon" title="Unknown OS"></i>';
}
// model icon cache (permanent, backed by config/model_icons.json)
const modelIconCache = {};
// gguf basename -> model_id (built in loadModels) so scan rows reuse
// configured models' icons instead of resolving separately
let scanFileIconKey = {};
// load all cached icons once at boot so they're reused everywhere
// (backend sanitizes; proxiedImgSrc also strips legacy '&quot;...' pollution per use)
api("GET", "/api/models/icons").then(icons => {
  for (const [k, v] of Object.entries(icons || {}))
    modelIconCache[k] = typeof v === "string" ? v : "";
}).catch(() => {});
// Route external image URLs through the backend's same-origin image proxy —
// HF CDN avatars sometimes trip OpaqueResponseBlocking in the browser.
function proxiedImgSrc(url) {
  if (typeof url !== "string") return "";
  url = url.replace(/&amp;/g, "&").trim();
  // strip legacy polluted cache values: URL + '&quot;,...' JSON leakage
  const cut = url.search(/&quot;|["'<\s]/);
  if (cut !== -1) url = url.slice(0, cut);
  if (!url) return "";
  if (!/^https?:\/\//i.test(url)) {
    if (url.startsWith("/") || url.startsWith(`${location.origin}/`)) return url;
    return ""; // never hand non-http(s) values (objects, data:, file:) to <img>
  }
  return `/img-proxy?url=${encodeURIComponent(url)}`;
}
function modelIconHTML(modelId) {
  const url = proxiedImgSrc(modelIconCache[modelId]);
  if (url) return `<img class="model-avatar" src="${escHtml(url)}" alt="" loading="lazy" onerror="this.outerHTML='<span class=&quot;model-avatar model-avatar-ph&quot; data-model=&quot;${escHtml(modelId)}&quot;><i class=&quot;fa-solid fa-cube&quot;></i></span>'">`;
  // placeholder until resolved
  return `<span class="model-avatar model-avatar-ph" data-model="${escHtml(modelId)}"><i class="fa-solid fa-cube"></i></span>`;
}
function applyModelIcon(key, url) {
  if (!url) return;
  const src = proxiedImgSrc(url);
  if (!src) return;
  document.querySelectorAll(`.model-avatar-ph[data-model="${CSS.escape(key)}"]`).forEach(el => {
    el.outerHTML = `<img class="model-avatar" src="${escHtml(src)}" alt="" loading="lazy" onerror="this.outerHTML='<span class=&quot;model-avatar model-avatar-ph&quot; data-model=&quot;${escHtml(key)}&quot;><i class=&quot;fa-solid fa-cube&quot;></i></span>'">`;
  });
}
async function resolveModelIconsBatch(items) {
  const list = (items || []).filter(it => it && it.key);
  if (!list.length) return {};
  try {
    const r = await api("POST", "/api/models/icons/resolve", {items: list});
    const icons = r.icons || {};
    for (const [k, v] of Object.entries(icons)) {
      modelIconCache[k] = v || "";
      applyModelIcon(k, v);
    }
    return icons;
  } catch (_) { return {}; }
}
async function resolveModelIcon(modelId) {
  if (modelIconCache[modelId]) return;
  await resolveModelIconsBatch([{key: modelId}]);
}

// icon for a SCAN row (unconfigured GGUF file). Reuses the icon of any
// configured model that points at the same file (instant); otherwise it
// queues the key and the scan render flushes ONE batched resolve request.
let scanIconPending = new Map();
function scanModelIconHTML(basePath) {
  const fname = (basePath || "").split("/").pop();
  const byFile = scanFileIconKey[fname];
  if (byFile && modelIconCache[byFile]) return modelIconHTML(byFile);
  const key = `file:${fname}`;
  if (modelIconCache[key] !== undefined) return modelIconHTML(key);
  modelIconCache[key] = ""; // mark pending so repeated renders don't queue it
  scanIconPending.set(key, basePath || "");
  return modelIconHTML(key);
}

function discoveredFill(h) {
  // preserve an in-progress edit (target + wizard mode) across the refill
  const orig = $("#machine-original-name").value;
  const fw = wizForceWizard;
  const pref = gpuPrefix(h.gpu_vendor);
  machineFormLoad({
    name: h.hostname || h.ip.replace(/\./g, "-"),
    ip: h.ip,
    username: "",
    password: "",
    port: 1,
    transport: "agent",
    agent_port: h.agent_port || 8198,
    os: h.os || "linux",
    gpu_vendor: h.gpu_vendor || "nvidia",
    gpu: (h.gpus || []).length ? h.gpus.map((g, i) => `${pref}${i}`).join(",") : "",
    ram_total_gb: h.ram_total_gb || null,
  }, false);  // suggested name, but still a NEW machine — keep wizard visible
  if (orig) $("#machine-original-name").value = orig;
  wizForceWizard = fw;
  wizClearPick();
  wizShow(3);
  toast("Review the details, then Save (Save verifies the peer agent before storing)", "ok");
}
// IP / agent-port edits change which host we probe — re-check live
on("#m-role", "change", syncRoleFields);
on("#m-rdma", "change", syncRdmaFields);
on("#m-rdma-toggle", "click", () => {
  const cb = $("#m-rdma");
  if (!cb) return;
  cb.checked = !cb.checked;
  syncRdmaFields();
});
on("#m-ip", "input", () => {
  const box = $("#m-fingerprint");
  if (box) box.textContent = "";
});
on("#m-port", "change", () => { if (wizStep === 3) showHostFingerprint(); });
on("#m-transport", "change", () => {
  syncTransportFields();
  if (wizStep === 3) showHostFingerprint();
});

on("#d-scan", "click", async (e) => {
  const btn = e.currentTarget;
  const res = $("#d-results");
  btn.disabled = true; btn.textContent = "discovering agents…";
  res.innerHTML = '<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Listening for peer agents on UDP 8199…</p>';
  let scanned = false;
  try {
    const r = await api("POST", "/api/discover", {
      agent_only: true,
      include_known: true,
    });
    r.results.forEach(h => DISCOVERED[h.ip] = h);
    $("#discovered-ips").innerHTML = r.results.map(h => `<option value="${escHtml(h.ip)}">`).join("");
    scanned = true;
    if (!r.results.length) {
      res.innerHTML = '<p class="hint">No peer agents answered on UDP 8199. Make sure the agent service is running and discovery is enabled.</p>';
    } else {
      res.innerHTML = `<p class="hint">${r.results.length} peer agent(s) found. Click a row to select it, then Continue — or Select → to jump straight to Configure.</p>` +
        '<table><thead><tr><th>IP</th><th>Hostname</th><th>OS</th><th>Agent</th><th></th></tr></thead><tbody></tbody></table>';
      const tbody = res.querySelector("tbody");
      for (const h of r.results) {
        const tr = document.createElement("tr");
        const osTxt = h.os
          ? `${osIcon(h)}${escHtml(h.os)}${h.banner ? ` <small class="hint" title="${escHtml(h.banner)}">${escHtml(h.banner.split("$").pop() || "")}</small>` : ""}`
          : '<span class="status-warn">unknown</span>';
        const addCell = h.already_added
          ? '<small class="hint">already added</small>'
          : (h.os ? `<button type="button" class="small" data-act="add">Select →</button>` : "");
        const agentTxt = h.agent
          ? `<span class="status-ok"><i class="fa-solid fa-plug"></i> ${escHtml(h.agent_version || "agent")}:${h.agent_port || 8198}</span>`
          : "—";
        tr.innerHTML = `<td>${escHtml(h.ip)}</td><td>${escHtml(h.hostname || "-")}</td><td>${osTxt}</td><td>${agentTxt}</td><td>${addCell}</td>`;
        const addBtn = tr.querySelector('[data-act="add"]');
        if (addBtn) addBtn.onclick = () => { wizSelection = h.ip; discoveredFill(h); };
        // clicking the row selects it (Continue uses the selection)
        tr.onclick = (ev) => {
          if (ev.target.closest("button")) return;
          wizSelection = h.ip;
          document.querySelectorAll("#d-results tr.wiz-selected").forEach(x => x.classList.remove("wiz-selected"));
          tr.classList.add("wiz-selected");
        };
        tbody.appendChild(tr);
      }
    }
  } catch (err) {
    res.innerHTML = `<p class="status-bad">${escHtml(err.message)}</p>`;
  }
  btn.disabled = false; btn.textContent = "Scan";
  // scan finished → move the user to step 2 (Select); errors stay on step 1
  if (scanned && !wizEditing() && wizStep === 1) wizShow(2);
});

on("#machine-form", "submit", async (e) => {
  e.preventDefault();
  // wizard guard: Enter/Save before step 3 advances instead of saving
  if (!wizEditing() && wizStep < 3) { wizNext(); return; }
  try {
    const original = $("#machine-original-name").value;
    const data = machineFormRead();
    if (original) await api("PUT", `/api/machines/${original}`, data);
    else await api("POST", "/api/machines", data);
    wizClearPick();
    machineFormLoad(EMPTY_MACHINE, false);
    loadMachines();
  } catch (err) { toast(err.message, "bad"); }
});
on("#machine-cancel", "click", () => machineFormLoad(EMPTY_MACHINE, false));

// picking a discovered IP from the datalist auto-fills name/OS/port
on("#m-ip", "change", () => {
  const h = DISCOVERED[$("#m-ip").value.trim()];
  if (!h) return;
  if (!$("#m-name").value.trim()) $("#m-name").value = h.hostname || h.ip.replace(/\./g, "-");
  if (h.os) $("#m-os").value = h.os;
  if (h.gpu_vendor) $("#m-gpu-vendor").value = h.gpu_vendor;
  $("#m-port").value = 1;
  $("#m-transport").value = "agent";
  if (h.agent_port) $("#m-agent-port").value = h.agent_port;
  if ((h.gpus || []).length && !$("#m-gpu").value.trim())
    $("#m-gpu").value = h.gpus.map((g, i) => `${gpuPrefix(h.gpu_vendor)}${i}`).join(",");
});

on("#m-detect-form", "click", async (e) => {
  const btn = e.currentTarget;
  const ip = $("#m-ip").value.trim();
  if (!ip) { toast("enter an IP first", "bad"); return; }
  btn.disabled = true; btn.textContent = "detecting…";
  try {
    const m = await api("POST", "/api/machines/probe", {
      ip,
      os: $("#m-os").value,
      gpu_vendor: $("#m-gpu-vendor").value,
      rpc_port: parseInt($("#m-rpc-port").value, 10) || 50052,
      agent_port: parseInt($("#m-agent-port").value, 10) || 8198,
      agent_token: $("#m-agent-token").value,
      name: $("#m-name").value.trim(),
    });
    if (m.gpu_vendor) $("#m-gpu-vendor").value = m.gpu_vendor;
    $("#m-gpu").value = m.gpu || "";
    $("#m-ram").value = m.ram_total_gb || "";
    $("#m-expose-gpus").placeholder = m.gpu ? `available: ${m.gpu}` : "all (not detected)";
    toast(`Detected ${ip}: ${((m.detected || {}).gpu_names || []).length} GPU(s), ${m.ram_total_gb || "?"} GB RAM`, "ok");
  } catch (err) { toast(`detect failed: ${err.message}`, "bad"); }
  btn.disabled = false; btn.textContent = "Detect hardware (fills GPU + RAM)";
});

/* ---------------- groups ---------------- */
function grpModalShow(n){
  const modal = $("#grp-modal");
  if (!modal) return;
  modal._grpstep = Math.min(2, Math.max(1, n));
  for (const st of [1, 2]) {
    const el = modal.querySelector(".grpwiz-step-" + st);
    if (el) el.hidden = st !== modal._grpstep;
  }
  modal.querySelectorAll(".grpwiz-indicator li").forEach(li => {
    const st = parseInt(li.dataset.s, 10);
    li.classList.toggle("active", st === modal._grpstep);
    li.classList.toggle("done", st < modal._grpstep);
  });
  const back = modal.querySelector(".grpwiz-back");
  const next = modal.querySelector(".grpwiz-next");
  const save = $("#grp-modal-save");
  if (back) back.disabled = modal._grpstep === 1;
  if (next) next.hidden = modal._grpstep === 2;
  if (save) save.hidden = modal._grpstep !== 2;
  if (modal._grpstep === 2) grpRenderReview();
}
function grpRenderReview(){
  const box = $("#grp-review");
  if (!box) return;
  const name = $("#g-name").value.trim();
  const desc = $("#g-description").value.trim();
  const machines = readGroupMachines();
  const chips = machines.map(m => `<span class="sg-member-chip"><i class="fa-solid fa-server" style="color:var(--accent)"></i>${escHtml(m)}</span>`).join("");
  const behaviorLine = `<span>${machines.length} machine(s) — models assigned to this group deploy across them</span>`;
  box.innerHTML = `
    <div class="sg-group-title" style="margin-bottom:6px"><i class="fa-solid fa-layer-group" style="color:var(--accent)"></i> ${escHtml(name || "(unnamed)")}</div>
    ${desc ? `<div class="sg-group-desc">${escHtml(desc)}</div>` : ""}
    <div class="sg-group-members">${chips || '<span class="hint">no machines</span>'}</div>
    <div class="sg-group-behavior" style="margin-top:6px">${behaviorLine}</div>`;
}
function grpModalReset(){
  $("#grp-modal formless-reset") /* noop */;
  $("#g-name").value = "";
  $("#g-description").value = "";
  $("#group-original-name").value = "";
  $("#grp-modal-title").innerHTML = '<i class="fa-solid fa-layer-group"></i> New group';
  renderGroupMachines([]);
  grpModalShow(1);
}
on("#flow-debug-active", "change", (e) => {
  localStorage.setItem("flow-debug-all-active", e.target.checked ? "1" : "0");
  flowLastSvg = null;   // force redraw with the new state
  requestFlowRender();
});
// restore persisted debug state on boot so checkbox matches localStorage
(() => {
  try {
    const dbg = document.getElementById("flow-debug-active");
    if (dbg) dbg.checked = localStorage.getItem("flow-debug-all-active") === "1";
  } catch (_) {}
})();
on("#grp-add", "click", async () => {
  $("#group-original-name").value = "";
  $("#g-name").value = ""; $("#g-description").value = "";
  $("#grp-modal-title").innerHTML = '<i class="fa-solid fa-layer-group"></i> New group';
  await renderGroupMachines([]);
  const modal = $("#grp-modal");
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");
  grpModalShow(1);
});
on("#grp-modal-close", "click", () => { $("#grp-modal").classList.add("hidden"); $("#grp-modal").setAttribute("aria-hidden", "true"); });
on("#grp-modal-backdrop", "click", () => { $("#grp-modal").classList.add("hidden"); $("#grp-modal").setAttribute("aria-hidden", "true"); });
on("#grp-modal .grpwiz-back", "click", () => grpModalShow(($("#grp-modal")._grpstep || 1) - 1));
on("#grp-modal .grpwiz-next", "click", async () => {
  const modal = $("#grp-modal");
  if (!$("#g-name").value.trim()) { toast("Name the group first", "bad"); $("#g-name").focus(); return; }
  if (!readGroupMachines().length) { toast("Pick at least one machine", "bad"); return; }
  const next = modal.querySelector(".grpwiz-next");
  const orig = next.textContent;
  next.disabled = true; next.textContent = "…";
  try { await renderGroupMachines(readGroupMachines()); } finally { next.disabled = false; next.textContent = orig; }
  grpModalShow(2);
});
on("#grp-modal-save", "click", async () => {
  const data = {
    name: $("#g-name").value.trim(),
    description: $("#g-description").value.trim(),
    machines: readGroupMachines(),
  };
  if (!data.name) { toast("name the group", "bad"); return; }
  if (!data.machines.length) { toast("pick at least one machine", "bad"); return; }
  const original = $("#group-original-name").value;
  try {
    const res = original
      ? await api("PUT", `/api/groups/${encodeURIComponent(original)}`, data)
      : await api("POST", "/api/groups", data);
    $("#grp-modal").classList.add("hidden");
    $("#grp-modal").setAttribute("aria-hidden", "true");
    loadGroups();
    if (res && res.warnings && res.warnings.length) {
      uiNotice(`Machine group "${data.name}" saved with warnings`, res.warnings);
    }
  } catch (err) { toast(err.message, "bad"); }
});

async function loadGroups() {
  const body = $("#groups-list");
  if (body && !body.querySelector(".sg-group-card"))
    body.innerHTML = loadingSpinner("Loading groups…");
  let groups = [];
  try { groups = await api("GET", "/api/groups"); }
  catch (e) { body.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`; return; }
  body.innerHTML = "";
  if (!groups.length) body.innerHTML = '<p class="hint">No groups yet — use <b>New group</b> to bundle machines that deploy together.</p>';
  for (const g of groups) {
    const card = document.createElement("div");
    card.classList.add("sg-group-card");
    const chips = (g.machines || []).map(m =>
      `<span class="sg-member-chip"><i class="fa-solid fa-server" style="color:var(--accent)"></i>${escHtml(m)}</span>`).join("") || '<span class="hint">no machines</span>';
    card.innerHTML = `
      <div class="sg-group-head">
        <div class="sg-group-title">
          <i class="fa-solid fa-layer-group" style="color:var(--accent)"></i>
          ${escHtml(g.name)}
          <span class="badge" style="background:var(--accent-dim);color:var(--accent)">${(g.machines || []).length} machine(s)</span>
        </div>
        <div class="scan-model-actions">
          <button class="small" data-act="edit">Edit</button>
          <button class="small" data-act="status">Status</button>
          <button class="small danger" data-act="delete">Delete</button>
        </div>
      </div>
      ${g.description ? `<div class="sg-group-desc">${escHtml(g.description)}</div>` : ""}
      <div class="sg-group-members">${chips}</div>
      <div class="sg-group-behavior group-status"><span class="hint">status not checked yet</span></div>`;
    card.querySelector('[data-act="edit"]').onclick = async () => {
      $("#group-original-name").value = g.name;
      $("#g-name").value = g.name;
      $("#g-description").value = g.description || "";
      $("#grp-modal-title").innerHTML = `<i class="fa-solid fa-layer-group"></i> Edit ${escHtml(g.name)}`;
      await renderGroupMachines(g.machines);
      const modal = $("#grp-modal");
      modal.classList.remove("hidden");
      modal.setAttribute("aria-hidden", "false");
      grpModalShow(1);
    };
    card.querySelector('[data-act="status"]').onclick = async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true; btn.textContent = "…";
      const cell = card.querySelector(".group-status");
      cell.innerHTML = '<span class="hint">checking…</span>';
      try {
        const st = await api("GET", `/api/groups/${encodeURIComponent(g.name)}/status`);
        cell.innerHTML = st.map(s =>
          `<span class="${s.reachable && s.rpc_running ? "status-ok" : "status-warn"}">${escHtml(s.name)}: ${s.reachable ? "online" : "offline"}, rpc ${s.rpc_running ? "up" : "down"}</span>`).join(" · ");
      } catch (err) { cell.innerHTML = `<span class="status-bad">${escHtml(err.message)}</span>`; }
      btn.disabled = false; btn.textContent = "Status";
    };
    card.querySelector('[data-act="delete"]').onclick = async (e) => {
      const btn = e.currentTarget;
      if (!armed(btn, "Delete")) return;
      btn.disabled = true;
      try {
        await api("DELETE", `/api/groups/${encodeURIComponent(g.name)}`);
        toast(`Deleted group ${g.name}`, "ok");
        loadGroups();
      } catch (err) { toast(`Delete failed: ${err.message}`, "bad"); btn.disabled = false; btn.textContent = "Delete"; }
    };
    body.appendChild(card);
  }
}

async function renderGroupMachines(selected) {
  const chipList = $("#g-machines-chip-list");
  if (!chipList) return;
  let machines = [];
  try { machines = await api("GET", "/api/machines"); }
  catch (_) { chipList.innerHTML = '<span class="status-bad">machines unavailable</span>'; return; }
  const chosen = new Set(selected || []);
  chipList.innerHTML = machines.map(mac => {
    const chipClass = `hw-chip${mac.role === "master" ? " ram-chip" : ""}`;
    return `<label class="${chipClass}">
      <input type="checkbox" value="${escHtml(mac.name)}" ${chosen.has(mac.name) ? "checked" : ""}>
      <i class="fa-solid fa-server chip-icon"></i>
      <span class="chip-name">${escHtml(mac.name)}${mac.role === "master" ? ' <span class="badge badge-master">master</span>' : ""}</span>
      <span class="chip-sub">${escHtml(mac.ip)} · ${((mac.detected || {}).gpu_names || []).length || "?"} GPU</span>
    </label>`;
  }).join("");
}

function readGroupMachines() {
  return [...document.querySelectorAll("#g-machines-chip-list input:checked")].map(cb => cb.value);
}


/* ---------------- serve groups (llama-swap model co-serving) ---------------- */
// Deployments = base models + --variant configs, the actual routable units.
async function listDeployments() {
  let models = [];
  try { models = await api("GET", "/api/models"); } catch (_) { return []; }
  const deps = [];
  for (const m of models) {
    deps.push({ label: m.model_id, title: m.name || m.model_id, servers: m.servers || [], variant: null, model_id: m.model_id, device_order: m.device_order || "" });
    for (const v of (m.variants || [])) {
      const lab = (v.label || "").trim();
      if (!lab) continue;
      deps.push({ label: `${m.model_id}--${lab}`, title: `${m.name || m.model_id} (${lab})`, servers: v.servers || m.servers || [], variant: lab, model_id: m.model_id, device_order: v.device_order || m.device_order || "" });
    }
  }
  return deps;
}

async function renderServeGroupMembers(selected, editingName) {
  const chipList = $("#sg-members-chip-list");
  if (!chipList) return;
  const [deps, machines, sgroups] = await Promise.all([
    listDeployments(),
    api("GET", "/api/machines").catch(() => []),
    api("GET", "/api/swap-groups").catch(() => []),
  ]);
  if (!deps.length) { chipList.innerHTML = '<span class="hint">no models configured yet — add some on the Models tab first</span>'; return; }
  const vramByMachine = {};
  for (const m of machines) vramByMachine[m.name] = (m.detected && m.detected.vram_total_gb) || "?";
  // deployments already claimed by another serve group (llama-swap: one group each)
  const claimedBy = {};
  for (const g of sgroups) {
    if (g.name === editingName) continue;
    for (const mem of (g.members || [])) claimedBy[mem] = g.name;
  }
  const chosen = new Set(selected || []);
  chipList.innerHTML = deps.map(d => {
    const sel = chosen.has(d.label);
    const claimed = claimedBy[d.label];
    const servers = (d.servers || []).map(s =>
      `<span class="os-badge">${escHtml(s)} · ${escHtml(String(vramByMachine[s] ?? "?"))} GB</span>`).join(" ") || '<span class="hint">no servers</span>';
    return `
    <div class="dep-card${sel ? " selected" : ""}" data-label="${escHtml(d.label)}" role="checkbox" aria-checked="${sel ? "true" : "false"}" tabindex="0" title="click to ${sel ? "remove from" : "add to"} this group">
      <input type="checkbox" value="${escHtml(d.label)}" ${sel ? "checked" : ""} hidden>
      <div class="dep-title">${escHtml(d.title)}${d.variant ? ' <span class="badge" style="background:var(--accent-dim);color:var(--accent)">variant</span>' : ""}</div>
      <div class="dep-servers">${servers}</div>
      <div class="dep-foot">${claimed ? `<span class="hint">in group: ${escHtml(claimed)}</span>` : `<span class="hint">serves via :8080 as <code>${escHtml(d.label)}</code></span>`}</div>
    </div>`;}).join("");
  chipList.querySelectorAll(".dep-card").forEach(card => {
    const toggle = () => {
      const cb = card.querySelector("input[type=checkbox]");
      cb.checked = !cb.checked;
      card.classList.toggle("selected", cb.checked);
      card.setAttribute("aria-checked", cb.checked ? "true" : "false");
      card.title = `click to ${cb.checked ? "remove from" : "add to"} this group`;
      updateServeGroupExplainer();
    };
    card.addEventListener("click", toggle);
    card.addEventListener("keydown", (e) => {
      if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggle(); }
    });
  });
  updateServeGroupExplainer();
}

function readServeGroupMembers() {
  return [...document.querySelectorAll("#sg-members-chip-list input:checked")].map(cb => cb.value);
}

/* Plain-language serve-group explainer: what the flags MEAN for the
   current form selection, plus fit + sharing analysis. No jargon. */
let sgExplainerState = { depsAt: 0, deps: [], statsAt: 0, stats: null, est: new Map() };
async function sgCachedDeps() {
  const now = Date.now();
  if (now - sgExplainerState.depsAt < 15000 && sgExplainerState.deps.length) return sgExplainerState.deps;
  sgExplainerState.deps = await listDeployments();
  sgExplainerState.depsAt = now;
  return sgExplainerState.deps;
}
async function sgCachedStats() {
  const now = Date.now();
  if (now - sgExplainerState.statsAt < 30000 && sgExplainerState.stats) return sgExplainerState.stats;
  try { sgExplainerState.stats = await api("GET", "/api/stats"); } catch (_) { /* stay silent, hints are best-effort */ }
  sgExplainerState.statsAt = now;
  return sgExplainerState.stats;
}
async function sgEstimateGb(modelId) {
  const hit = sgExplainerState.est.get(modelId);
  if (hit && Date.now() - hit.at < 300000) return hit;
  try {
    const e = await api("GET", `/api/models/${encodeURIComponent(modelId)}/tune/estimate`);
    const v = { at: Date.now(), gb: (e.weights_gb || 0) + (e.kv_at_ctx_gb || 0) };
    sgExplainerState.est.set(modelId, v);
    return v;
  } catch (_) { return null; }
}
// "aibox2-CUDA0" -> ["aibox2", "CUDA0"] (split on LAST hyphen, mirrors backend)
function sgSplitChip(chip) {
  const i = chip.lastIndexOf("-");
  return i < 0 ? [chip, ""] : [chip.slice(0, i), chip.slice(i + 1)];
}
function sgPeerResources(dep, machinesByName) {
  // per-peer-machine GPU sets from the deployment's device order;
  // "" order = unknown selection -> excluded from sharing analysis
  if (!dep.device_order) return null;
  const master = sgMasterOf(dep, machinesByName);
  const per = {};
  for (const chip of dep.device_order.split(",").map(s => s.trim()).filter(Boolean)) {
    const [mach, res] = sgSplitChip(chip);
    if (!mach || mach === master || res === "" || res === "RAM") continue;
    (per[mach] = per[mach] || []).push(res);
  }
  return per;
}
function sgMasterOf(dep, machinesByName) {
  const servers = dep.servers || [];
  const m = servers.find(s => (machinesByName[s] || {}).role === "master");
  return m || servers[0] || "";
}
function describeServeGroup(memberLabels, flags, ctx) {
  // ctx: {depByLabel, otherGroupNames, ungroupedLabels}
  const n = memberLabels.length;
  const names = memberLabels.map(l => (ctx.depByLabel[l] || {}).title || l);
  const head = n === 0 ? "Pick members above and this box explains the group in plain language."
    : n === 1 ? `<b>${escHtml(names[0])}</b> is on its own here.`
    : `<b>${names.map(escHtml).join("</b>, <b>")}</b> are in this group.`;
  const parts = [head];
  if (n >= 2) parts.push(flags.swap
    ? "They <b>take turns</b> — only one runs at a time; loading one parks the others."
    : "They <b>run side by side</b>, sharing VRAM.");
  if (flags.exclusive) parts.push("Loading a member <b>clears the stage</b> — models outside this group get unloaded.");
  if (flags.persistent) parts.push("This group <b>always stays loaded</b> — nothing else can auto-unload it (you can still evict it yourself).");
  if (!flags.swap && !flags.exclusive && !flags.persistent && n > 0) parts.push("No special behavior — plain co-serving.");
  const notes = [];
  if (n === 1 && flags.swap) notes.push({ level: "warn", text: "Take turns needs 2+ members — with one member it does nothing yet." });
  if (flags.exclusive && ctx.otherGroupNames.length === 0 && ctx.ungroupedLabels) {
    notes.push(ctx.ungroupedLabels.length
      ? { level: "info", text: "This is the only group, so clear-the-stage only affects models with no group." }
      : { level: "warn", text: "Every deployment is inside this group, so clear-the-stage currently has nothing to clear." });
  }
  if (n === 1 && flags.persistent) notes.push({ level: "ok", text: "Good use of always-stay-loaded: cheap insurance for one small model. Don't persist big models — they squat on VRAM other loads may need." });
  return { summary: parts.join(" "), notes };
}
async function updateServeGroupExplainer() {
  const box = $("#sg-plain-summary"), hints = $("#sg-hints"), fit = $("#sg-fit-line");
  if (!box) return;
  const members = readServeGroupMembers();
  const flags = { swap: $("#sg-swap").checked, exclusive: $("#sg-exclusive").checked, persistent: $("#sg-persistent").checked };
  let deps = [], machines = [], sgroups = [];
  try {
    [deps, machines, sgroups] = await Promise.all([
      sgCachedDeps(),
      api("GET", "/api/machines").catch(() => []),
      api("GET", "/api/swap-groups").catch(() => []),
    ]);
  } catch (_) { /* form still usable without the explainer */ }
  const depByLabel = Object.fromEntries(deps.map(d => [d.label, d]));
  const editing = ($("#sgroup-original-name") || {}).value || "";
  const otherGroups = sgroups.filter(g => g.name !== editing);
  const grouped = new Set(otherGroups.flatMap(g => g.members || []));
  const ungrouped = deps.map(d => d.label).filter(l => !grouped.has(l) && !members.includes(l));
  const { summary, notes } = describeServeGroup(members, flags, {
    depByLabel, otherGroupNames: otherGroups.map(g => g.name), ungroupedLabels: ungrouped,
  });
  box.innerHTML = summary;
  // --- shared-peer analysis: same box + same GPUs = reuse, else restart ---
  const machinesByName = Object.fromEntries(machines.map(m => [m.name, m]));
  const peerOwners = {};   // machine -> [{label, res}]
  const consider = [];
  for (const l of members) { const d = depByLabel[l]; if (d) consider.push({ label: l, group: null, dep: d }); }
  for (const g of otherGroups) for (const l of (g.members || [])) { const d = depByLabel[l]; if (d) consider.push({ label: l, group: g.name, dep: d }); }
  for (const c of consider) {
    const per = sgPeerResources(c.dep, machinesByName);
    if (!per) continue;
    for (const [mach, res] of Object.entries(per)) (peerOwners[mach] = peerOwners[mach] || []).push({ ...c, res: [...res].sort().join(",") });
  }
  for (const [mach, owners] of Object.entries(peerOwners)) {
    if (owners.length < 2) continue;
    const uniq = [...new Set(owners.map(o => o.res))];
    const who = owners.map(o => o.group ? `${o.label} (${o.group})` : o.label).map(escHtml).join(" vs ");
    if (uniq.length === 1) notes.push({ level: "ok", text: `${who} share ${escHtml(mach)} with the same GPUs (${escHtml(uniq[0])}) — the second load reuses the running server, no interruption.` });
    else notes.push({ level: "warn", text: `${who} want different GPUs on ${escHtml(mach)} (${uniq.map(escHtml).join(" vs ")}) — loading one restarts the other's backend (brief interruption). Give them the same GPUs to share cleanly.` });
  }
  hints.innerHTML = notes.map(n => `<div class="sg-note ${n.level}">${escHtml(n.text)}</div>`).join("");
  // --- VRAM fit: summed estimates vs cluster free ---
  if (fit) {
    fit.textContent = "";
    fit.className = "hint";
    const baseIds = [...new Set(members.map(l => (depByLabel[l] || {}).model_id).filter(Boolean))];
    if (flags.swap) {
      if (baseIds.length) fit.textContent = "Take turns: only one member resident at a time, so VRAM only needs to fit the biggest.";
    } else if (baseIds.length) {
      const ests = await Promise.all(baseIds.map(sgEstimateGb));
      const good = ests.filter(Boolean);
      if (good.length) {
        const need = good.reduce((a, e) => a + e.gb, 0);
        const stats = await sgCachedStats();
        const vram = stats && stats.totals && stats.totals.vram;
        if (vram && vram.total) {
          const free = Math.max(0, vram.total - vram.used);
          fit.textContent = `Together ≈ ${need.toFixed(1)} GB VRAM (weights + context) — cluster has ${free.toFixed(1)} of ${vram.total.toFixed(0)} GB free.`;
          if (need > free) { fit.textContent += " Too big to co-serve — use take turns."; fit.className = "hint status-bad"; }
        } else fit.textContent = `Together ≈ ${need.toFixed(1)} GB VRAM (weights + context).`;
      }
    }
  }
}
function sgApplyPreset(patch) {
  $("#sg-swap").checked = !!patch.swap;
  $("#sg-exclusive").checked = !!patch.exclusive;
  $("#sg-persistent").checked = !!patch.persistent;
  updateServeGroupExplainer();
}
function sgApplyPresetCard(card) {
  document.querySelectorAll("#sg-modal .sg-preset-card").forEach(c =>
    c.classList.toggle("selected", c === card));
  const flags = new Set((card.dataset.flags || "").split(",").filter(Boolean));
  $("#sg-swap").checked = flags.has("swap");
  $("#sg-exclusive").checked = flags.has("exclusive");
  $("#sg-persistent").checked = flags.has("persistent");
  updateServeGroupExplainer();
}
document.querySelectorAll("#sg-modal .sg-preset-card").forEach(card => {
  card.addEventListener("click", () => sgApplyPresetCard(card));
  card.addEventListener("keydown", (e) => {
    if (e.key === " " || e.key === "Enter") { e.preventDefault(); sgApplyPresetCard(card); }
  });
});
on("#sg-swap", "change", updateServeGroupExplainer);
on("#sg-exclusive", "change", updateServeGroupExplainer);
on("#sg-persistent", "change", updateServeGroupExplainer);

function serveGroupFormReset() {
  $("#sg-modal formless-reset") /* noop */;
  document.querySelectorAll("#sg-modal input[type=checkbox]").forEach(cb => cb.checked = false);
  $("#sg-name").value = "";
  $("#sg-description").value = "";
  $("#sgroup-original-name").value = "";
  $("#sg-modal-title").innerHTML = '<i class="fa-solid fa-layer-group"></i> New serve group';
  document.querySelectorAll("#sg-modal .sg-preset-card").forEach(c => c.classList.remove("selected"));
  renderServeGroupMembers([]);
  sgModalShow(1);
}
function sgModalShow(n){
  const modal = $("#sg-modal");
  if (!modal) return;
  modal._sgstep = Math.min(3, Math.max(1, n));
  for (const st of [1, 2, 3]) {
    const el = modal.querySelector(".sgwiz-step-" + st);
    if (el) el.hidden = st !== modal._sgstep;
  }
  modal.querySelectorAll(".sgwiz-indicator li").forEach(li => {
    const st = parseInt(li.dataset.s, 10);
    li.classList.toggle("active", st === modal._sgstep);
    li.classList.toggle("done", st < modal._sgstep);
  });
  const back = modal.querySelector(".sgwiz-back");
  const next = modal.querySelector(".sgwiz-next");
  const save = $("#sg-modal-save");
  if (back) back.disabled = modal._sgstep === 1;
  if (next) next.hidden = modal._sgstep === 3;
  if (save) save.hidden = modal._sgstep !== 3;
  if (modal._sgstep === 3) updateServeGroupExplainer();
}
on("#sg-add", "click", () => {
  $("#sgroup-original-name").value = "";
  $("#sg-modal-title").innerHTML = '<i class="fa-solid fa-layer-group"></i> New serve group';
  document.querySelectorAll("#sg-modal input[type=checkbox]").forEach(cb => cb.checked = false);
  $("#sg-name").value = ""; $("#sg-description").value = "";
  document.querySelectorAll("#sg-modal .sg-preset-card").forEach(c => c.classList.remove("selected"));
  renderServeGroupMembers([]).then(() => sgModalShow(1));
  const modal = $("#sg-modal");
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");
});
on("#sg-modal-close", "click", () => { $("#sg-modal").classList.add("hidden"); $("#sg-modal").setAttribute("aria-hidden", "true"); });
on("#sg-modal-backdrop", "click", () => { $("#sg-modal").classList.add("hidden"); $("#sg-modal").setAttribute("aria-hidden", "true"); });
on("#sg-modal .sgwiz-back", "click", () => sgModalShow(($("#sg-modal")._sgstep || 1) - 1));
on("#sg-modal .sgwiz-next", "click", async () => {
  const modal = $("#sg-modal");
  const step = modal._sgstep || 1;
  if (step === 1 && !document.querySelector("#sg-modal .sg-preset-card.selected")) {
    toast("Pick a behavior card to continue", "bad");
    return;
  }
  if (step === 2) {
    if (!$("#sg-name").value.trim()) { toast("Name the group first", "bad"); $("#sg-name").focus(); return; }
    if (!readServeGroupMembers().length) { toast("Pick at least one member deployment", "bad"); return; }
    const next = modal.querySelector(".sgwiz-next");
    const orig = next.textContent;
    next.disabled = true; next.textContent = "loading…";
    try {
      await renderServeGroupMembers(readServeGroupMembers(), $("#sgroup-original-name").value);
    } finally {
      next.disabled = false; next.textContent = orig;
    }
  }
  sgModalShow(step + 1);
});
function readServeGroupFlags(){
  return [$("#sg-swap").checked, $("#sg-exclusive").checked, $("#sg-persistent").checked];
}

async function loadServeGroups() {
  const body = $("#sgroups-list");
  if (body && !body.querySelector(".sg-group-card"))
    body.innerHTML = loadingSpinner("Loading serve groups…");
  let sgroups = [];
  try { sgroups = await api("GET", "/api/swap-groups"); }
  catch (e) { body.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`; return; }
  body.innerHTML = "";
  if (!sgroups.length) body.innerHTML = '<p class="hint">No serve groups yet — everything runs one-at-a-time (llama-swap default). Use <b>New group</b> to let models run together.</p>';
  const depByLabel = Object.fromEntries((await sgCachedDeps()).map(x => [x.label, x]));
  for (const g of sgroups) {
    const card = document.createElement("div");
    card.classList.add("sg-group-card");
    const icon = g.swap ? (g.exclusive ? "fa-person-rays" : "fa-rotate") : (g.persistent ? "fa-anchor" : "fa-objects-column");
    const mode = g.swap ? (g.exclusive ? "Solo run" : "Take turns") : (g.persistent ? "Always-on" : "Run together");
    const chips = (g.members || []).map(m => {
      const dep = depByLabel[m];
      const srv = (dep && dep.servers || []).join(", ");
      return `<span class="sg-member-chip" title="${escHtml(srv ? "serves on: " + srv : "")}"><i class="fa-solid fa-cube" style="color:var(--accent)"></i>${escHtml((dep && dep.title) || m)}</span>`;
    }).join("") || '<span class="hint">no members</span>';
    const flags = [
      g.swap ? '<span class="on"><i class="fa-solid fa-rotate"></i> take turns</span>' : '',
      g.exclusive ? '<span class="on"><i class="fa-solid fa-broom"></i> clears stage</span>' : '',
      g.persistent ? '<span class="on"><i class="fa-solid fa-anchor"></i> stays loaded</span>' : '',
    ].filter(Boolean).join(" ") || '<span>plain co-serving</span>';
    card.innerHTML = `
      <div class="sg-group-head">
        <div class="sg-group-title">
          <i class="fa-solid ${icon}" style="color:var(--accent)"></i>
          ${escHtml(g.name)}
          <span class="badge" style="background:var(--accent-dim);color:var(--accent)">${escHtml(mode)}</span>
        </div>
        <div class="scan-model-actions">
          <button class="small" data-act="edit">Edit</button>
          <button class="small danger" data-act="delete">Delete</button>
        </div>
      </div>
      ${g.description ? `<div class="sg-group-desc">${escHtml(g.description)}</div>` : ""}
      <div class="sg-group-members">${chips}</div>
      <div class="sg-group-behavior">${flags}</div>`;
    card.querySelector('[data-act="edit"]').onclick = () => {
      $("#sgroup-original-name").value = g.name;
      $("#sg-name").value = g.name;
      $("#sg-description").value = g.description || "";
      $("#sg-swap").checked = !!g.swap;
      $("#sg-exclusive").checked = !!g.exclusive;
      $("#sg-persistent").checked = !!g.persistent;
      $("#sg-modal-title").innerHTML = `<i class="fa-solid fa-layer-group"></i> Edit ${escHtml(g.name)}`;
      // highlight the card whose flags match exactly (falls back to none for custom combos)
      const gflags = [g.swap && "swap", g.exclusive && "exclusive", g.persistent && "persistent"].filter(Boolean).sort().join(",");
      document.querySelectorAll("#sg-modal .sg-preset-card").forEach(c => {
        const cflags = (c.dataset.flags || "").split(",").filter(Boolean).sort().join(",");
        c.classList.toggle("selected", cflags === gflags);
      });
      renderServeGroupMembers(g.members, g.name).then(() => {
        const modal = $("#sg-modal");
        modal.classList.remove("hidden");
        modal.setAttribute("aria-hidden", "false");
        sgModalShow(1);
      });
    };
    card.querySelector('[data-act="delete"]').onclick = async (e) => {
      const btn = e.currentTarget;
      if (!armed(btn, "Delete")) return;
      btn.disabled = true;
      try {
        await api("DELETE", `/api/swap-groups/${encodeURIComponent(g.name)}`);
        toast(`Deleted serve group ${g.name}`, "ok");
        pushSwapRoutes(`serve group ${g.name} deleted`);
        loadServeGroups();
      } catch (err) { toast(`Delete failed: ${err.message}`, "bad"); btn.disabled = false; btn.textContent = "Delete"; }
    };
    body.appendChild(card);
  }
}

// push regenerated routes (no restart — daemon watches the config)
async function pushSwapRoutes(why) {
  try {
    const r = await api("POST", "/api/swap/push");
    const n = (r.models || []).length;
    toast(`${why || "Saved"} — swap routes pushed (${n} models)`, "ok");
  } catch (err) { toast(`Saved, but route push failed: ${err.message} — Launch All to apply`, "bad", 9000); }
}

on("#sg-modal-save", "click", async () => {
  const data = {
    name: $("#sg-name").value.trim(),
    description: $("#sg-description").value.trim(),
    members: readServeGroupMembers(),
    swap: $("#sg-swap").checked,
    exclusive: $("#sg-exclusive").checked,
    persistent: $("#sg-persistent").checked,
  };
  if (!data.name) { toast("name the group", "bad"); return; }
  if (!data.members.length) { toast("pick at least one member deployment", "bad"); return; }
  const original = $("#sgroup-original-name").value;
  try {
    const res = original
      ? await api("PUT", `/api/swap-groups/${encodeURIComponent(original)}`, data)
      : await api("POST", "/api/swap-groups", data);
    $("#sg-modal").classList.add("hidden");
    $("#sg-modal").setAttribute("aria-hidden", "true");
    loadServeGroups();
    pushSwapRoutes(`Serve group ${data.name} saved`);
    if (res && res.warnings && res.warnings.length) {
      uiNotice(`Serve group "${data.name}" saved with warnings`, res.warnings);
    }
  } catch (err) { toast(err.message, "bad"); }
});

/* ---------------- models ---------------- */
let flagsMode = "rows";   // "rows" | "text"

/* flags<->text conversion: one --flag [value] per line */
function flagsToText(flags) {
  return Object.entries(flags || {}).map(([k, v]) => {
    if (v === true) return `--${k}`;
    return `--${k} ${v}`;
  }).join("\n");
}

function textToFlags(text) {
  const flags = {};
  for (const line of (text || "").split("\n")) {
    const t = line.trim();
    if (!t || t.startsWith("#")) continue;
    const parts = t.replace(/^--/, "").split(/\s+/);
    const key = parts[0];
    if (!key) continue;
    const raw = parts.slice(1).join(" ");
    if (raw === "") flags[key] = true;
    else if (raw === "true" || raw === "false") flags[key] = raw === "true";
    else if (!isNaN(raw) && raw !== "") flags[key] = Number(raw);
    else flags[key] = raw;
  }
  return flags;
}

function setFlagsMode(mode) {
  flagsMode = mode;
  const isRows = mode === "rows";
  if (!isRows) {
    // rows -> text: serialize current chip state
    $("#flags-text").value = flagsToText(readFlags());
  } else {
    // text -> rows: parse text into chips
    const flags = textToFlags($("#flags-text").value);
    $("#flags-container").innerHTML = "";
    for (const [k, v] of Object.entries(flags)) addFlagRow(k, v);
  }
  $("#flags-container").hidden = !isRows;
  $("#flags-row-actions").hidden = !isRows;
  $("#flags-text").hidden = isRows;
  $("#flags-mode-rows").style.borderColor = isRows ? "var(--accent)" : "";
  $("#flags-mode-text").style.borderColor = !isRows ? "var(--accent)" : "";
  $("#flags-mode-hint").textContent = isRows
    ? "one --flag value per pair" : "one --flag [value] per line · # comments";
}

on("#flags-mode-rows", "click", () => setFlagsMode("rows"));
on("#flags-mode-text", "click", () => setFlagsMode("text"));

function addFlagRow(key = "", value = "") {
  const row = document.createElement("div");
  row.className = "flag-row";
  row.innerHTML = `<input class="flag-key" placeholder="ctx-size" value="${key}"><input class="flag-value" placeholder="200000" value="${value}"><button type="button" class="small danger">x</button>`;
  row.querySelector("button").onclick = () => row.remove();
  $("#flags-container").appendChild(row);
}
on("#add-flag", "click", () => addFlagRow());

function applyTensorModeUI() {
  const mode = $("#mo-tensor-mode")?.value || "auto";
  const elManual = $("#mo-tensor-analysis-wrap");   // analysis/preview row (fit only)
  const elMargin = $("#mo-fit-margin-wrap");
  const elRam = $("#mo-fit-ram-wrap");
  const elSplit = $("#mo-tensor-split-wrap");
  if (elManual) elManual.hidden = mode !== "fit";
  if (elMargin) elMargin.hidden = mode !== "fit";
  if (elRam) elRam.hidden = mode !== "fit";
  // when we collapsed the two fit rows into one, elRam may be null — treat margin wrap as proxy for both
  if (!elRam && elMargin) elMargin.hidden = mode !== "fit";
  if (elSplit) elSplit.hidden = mode !== "split";
}
on("#mo-tensor-mode", "change", applyTensorModeUI);

function readFlags() {
  if (flagsMode === "text") return textToFlags($("#flags-text").value);
  const flags = {};
  document.querySelectorAll("#flags-container .flag-row").forEach((row) => {
    const key = row.querySelector(".flag-key").value.trim().replace(/^--/, "");
    const raw = row.querySelector(".flag-value").value.trim();
    if (!key) return;
    if (raw === "true" || raw === "false") flags[key] = raw === "true";
    else if (raw !== "" && !isNaN(raw)) flags[key] = Number(raw);
    else flags[key] = raw;
  });
  return flags;
}

async function refreshMoGroups(selected) {
  const sel = $("#mo-group");
  if (!sel) return;
  let groups = [];
  try { groups = await api("GET", "/api/groups"); } catch (_) {}
  const cur = selected || sel.value || "";
  sel.innerHTML = '<option value="">(custom / no group)</option>' + groups.map(g => `<option value="${escHtml(g.name)}">${escHtml(g.name)} — ${escHtml((g.machines||[]).join(", "))}</option>`).join("");
  sel.value = cur;
  if (selected && !groups.find(g=>g.name===selected)) sel.value = "";
}

function modelFormLoad(m, isEdit) {
  // isEdit=true only for a SAVED model via table Edit/row click. Scan fills
  // and fresh forms are new machines even with a suggested id — conflating
  // the two would hide the wizard (same bug class as the machines wizard).
  const editing = isEdit ?? Boolean(m.model_id);
  $("#model-original-id").value = editing ? (m.model_id || "") : "";
  $("#mo-id").value = m.model_id || "";
  $("#mo-name").value = m.name || "";
  $("#mo-path").value = m.base_path || "";
  $("#mo-runtime").value = m.runtime || "llama";
  // runtime: custom (external server) — kind/bat/port round-trip so a
  // custom model is a fully editable saved config, not a hand-only file
  const mc = m.custom || {};
  $("#mo-custom-kind").value = mc.kind || "script";
  $("#mo-custom-bat").value = mc.start_script || mc.bat || "";
  $("#mo-custom-stop-bat").value = mc.stop_script || mc.stop_bat || "";
  $("#mo-custom-port").value = mc.port ?? "";
  $("#mo-custom-proxy").value = mc.proxy || "";
  $("#mo-custom-ep").value = mc.checkEndpoint || "";
  $("#mo-custom-cmd").value = mc.cmd || "";
  $("#mo-custom-cmdstop").value = mc.cmdStop || "";
  $("#mo-custom-env").value = Object.entries(mc.env || {}).map(([k, v]) => `${k}=${v}`).join("\n");
  $("#mo-custom-script").value = mc.script || "";
  $("#mo-custom-vision").checked = mc.vision === true;
  syncCustomRow();
  const mode = (m.tensor_split_mode === "manual") ? "fit" : (m.tensor_split_mode || "fit");
  $("#mo-tensor-mode").value = mode;
  $("#mo-tensor-split").value = m.tensor_split || "";
  $("#mo-fit-margin").value = m.fit_margin || 1024;
  $("#mo-fit-ram-allow").value = m.fit_ram_allow ?? 1024;
  $("#mo-order-policy").value = m.device_order_policy || "vram-first";
  applyTensorModeUI();
  $("#mo-llama-bin").value = m.llama_bin || "";
  if (!m.llama_bin) getAppSettings().then(s => {
    if (!$("#mo-llama-bin").value) {
      $("#mo-llama-bin").value = s.llama_bin
        ? s.llama_bin.replace(/\/?$/, "") + "/llama-server"
        : "~/llama.cpp/build/bin/llama-server";
    }
  });
  refreshMoGroups(m.group || "");
  $("#mo-pinned").checked = !!m.pinned;
  $("#mo-ttl").value = m.ttl || "";
  // common flags toggles
  const f = m.flags || {};
  $("#flag-ctx-size").value = f["ctx-size"] || f["c"] || "";
  $("#flag-flash-attn").checked = f["flash-attn"] === "on" || f["flash-attn"] === true;
  $("#flag-jinja").checked = !!f["jinja"];
  $("#flag-cache-k").value = f["cache-type-k"] || "";
  $("#flag-cache-v").value = f["cache-type-v"] || "";
  if (!m.model_id && !Object.keys(f).length) {
    // blank new-model form: pre-apply the known-good defaults
    // (q8 KV, flash, jinja) — Tune refines from here, ctx stays user's
    $("#flag-flash-attn").checked = true;
    $("#flag-jinja").checked = true;
    $("#flag-cache-k").value = "q8_0";
    $("#flag-cache-v").value = "q8_0";
  }
  renderModelServers(m);
  $("#flags-container").innerHTML = "";
  for (const [k, v] of Object.entries(m.flags || {})) addFlagRow(k, v);
  $("#flags-text").value = flagsToText(m.flags || {});
  $("#model-cancel").hidden = !editing;
  // Advanced is always open by default (wizard decision) — no collapsing logic
  const adv = $("#mo-advanced");
  if (adv) adv.open = true;
  try{ syncTensorChips(); syncOrderChips(); syncToggleChip("chip-pinned","mo-pinned"); syncToggleChip("chip-flash-attn","flag-flash-attn"); syncToggleChip("chip-jinja","flag-jinja"); syncToggleChip("chip-load-balance","mo-load-balance"); syncToggleChip("chip-lb-keep-warm","mo-lb-keep-warm"); }catch(_){}
  updateAdvancedBadge();
  // variants / load-balanced replicas
  const lb = $("#mo-load-balance");
  if (lb) lb.checked = !!m.load_balance;
  const lbs = $("#mo-lb-strategy");
  if (lbs) lbs.value = m.lb_strategy || "least_inflight";
  const lbk = $("#mo-lb-keep-warm");
  if (lbk) lbk.checked = m.lb_keep_warm !== false;
  const lbm = $("#mo-lb-max-inflight");
  if (lbm) lbm.value = m.lb_max_inflight || (m.flags || {}).parallel || 1;
  renderVariants(m.variants || []);
  // show the additional-configs card whenever a model is being configured
  const vcard = $("#variants-card");
  if (vcard) vcard.style.display = "block";
  // add mode = 3-step wizard (Source → Hardware → Details); edit mode
  // follows the same wizard but starts at step 2, prefilled
  mowizShow(editing ? 2 : 1);
}

/* ---- configure-model wizard: Source → Hardware → Details ---- */
let mowizStep = 1;
function mowizEditing() { return Boolean(($("#model-original-id") || {}).value); }
function mowizShow(n) {
  mowizStep = Math.min(3, Math.max(1, n));
  for (const s of [1, 2, 3]) {
    const el = $("#mowiz-step-" + s);
    if (el) el.hidden = s !== mowizStep;
  }
  document.querySelectorAll("#mowiz-indicator li").forEach(li => {
    const s = parseInt(li.dataset.s, 10);
    li.classList.toggle("active", s === mowizStep);
    li.classList.toggle("done", s < mowizStep);
  });
  $("#mowiz-indicator").style.display = "";
  $("#mowiz-nav").style.display = "";
  const bar = $("#model-actions");
  if (bar) bar.style.display = mowizStep !== 3 ? "none" : "";
  $("#mowiz-back").disabled = mowizStep === 1;
  // Continue on the last step acts as Save
  const mowizNextBtn = $("#mowiz-next");
  if (mowizNextBtn) mowizNextBtn.textContent = mowizStep === 3 ? "Save ✓" : "Continue →";
  if (mowizEditing()) $("#model-form-title").textContent = `Edit ${$("#model-original-id").value}`;
  else $("#model-form-title").textContent = `Configure model — step ${mowizStep} of 3`;
  // landing back on Source re-syncs the list (download may have landed)
  if (mowizStep === 1 && $("#tab-models")?.classList.contains("active")) runScan();
}
function mowizHardwareCount() {
  const cl = $("#mo-servers-chip-list");
  return cl ? cl.querySelectorAll("input[type=checkbox]:checked").length : 0;
}
function mowizNext() {
  if (mowizStep === 1) {
    if (!$("#mo-path").value.trim()) { toast("Pick a scanned model or paste a model path", "bad"); return; }
    // refresh hardware chips for the picked path's group, then advance
    mowizShow(2);
    return;
  }
  if (mowizStep === 2) {
    if (!mowizHardwareCount()) { toast("Select at least one GPU/RAM chip", "bad"); return; }
    mowizShow(3);
    return;
  }
  if (mowizStep === 3) { saveModelForm($("#mowiz-next")); }
}
on("#mowiz-next", "click", mowizNext);
on("#mowiz-back", "click", () => { if (mowizStep > 1) mowizShow(mowizStep - 1); });
on("#mowiz-cancel", "click", () => { modelFormLoad({}, false); const vc = $("#variants-card"); if (vc) vc.style.display = "none"; });

/* ---- variants (additional configs per model) ---- */
function updateVariantsHint(){
  const hint = $("#mo-variants-hint");
  if (!hint) return;
  const n = document.querySelectorAll("#mo-variants-list .variant-card").length;
  hint.textContent = n ? `(${n})` : "";
}
async function renderVariants(variants){
  const list = $("#mo-variants-list");
  if (!list) return;
  list.innerHTML = "";
  const arr = variants || [];
  for (let i=0;i<arr.length;i++){
    await addVariantCard(arr[i]);
  }
  updateVariantsHint();
}
async function addVariantCard(data){
  const list = $("#mo-variants-list");
  if (!list) return;
  const card = document.createElement("div");
  card.className = "variant-card";
  card._data = data || {};
  card.innerHTML = `
    <div class="variant-summary">
      <div class="variant-summary-main">
        <div class="variant-summary-title">${escHtml(card._data.label || "config")}</div>
        <small class="variant-summary-sub"></small>
      </div>
      <div class="scan-model-actions">
        <button type="button" class="small variant-edit">Edit</button>
        <button type="button" class="small danger variant-remove">Remove</button>
      </div>
    </div>`;
  list.appendChild(card);
  card.querySelector(".variant-edit").onclick = () => openVariantModal(card);
  card.querySelector(".variant-remove").onclick = () => { card.remove(); updateVariantsHint(); };
  refreshVariantSummary(card);
  updateVariantsHint();
  return card;
}
function refreshVariantSummary(card){
  const d = card._data || {};
  const sub = card.querySelector(".variant-summary-sub");
  if (!sub) return;
  const parts = [];
  if (d.servers && d.servers.length) parts.push(`servers: ${d.servers.join(", ")}`);
  if (d.group) parts.push(`group: ${d.group}`);
  if (d.tensor_split_mode) parts.push(`split: ${d.tensor_split_mode}${d.tensor_split ? ` (${d.tensor_split})` : ""}`);
  const f = d.flags || {};
  if (f["ctx-size"] || f["c"]) parts.push(`ctx: ${f["ctx-size"] || f["c"]}`);
  if (f["flash-attn"]) parts.push("flash");
  if (f["jinja"]) parts.push("jinja");
  if (d.pinned) parts.push("pinned");
  if (d.load_balance) parts.push(`load-balanced (${d.lb_max_inflight || 1}/replica)`);
  sub.textContent = parts.length ? parts.join(" · ") : "no overrides — inherits primary";
}
/* ---- variant modal wizard (separate from the primary model wizard) ---- */
let variantModalCard = null;
function openVariantModal(card){
  variantModalCard = card;
  const modal = $("#variant-modal");
  if (!modal) return;
  const d = card._data || {};
  const f = d.flags || {};
  // label
  $("#variant-modal .v-label").value = d.label || "";
  // group
  const gsel = $("#variant-modal .v-group");
  gsel.innerHTML = '<option value="">(inherit)</option>';
  api("GET", "/api/groups").then(groups => {
    for (const g of groups) {
      const opt = document.createElement("option");
      opt.value = g.name; opt.textContent = g.name;
      if (d.group === g.name) opt.selected = true;
      gsel.appendChild(opt);
    }
  }).catch(() => {});
  // order / tensor — blank = inherit primary; primary value shown as
  // placeholder/title so the inherited advanced config is visible + editable
  // (mirrors the primary Advanced editor: auto/fit/split + weights field).
  let _pMode = "", _pSplit = "", _pFitM = "", _pFitR = "", _pOrder = "", _pBin = "";
  try {
    _pMode = $("#mo-tensor-mode")?.value || "";
    _pSplit = $("#mo-tensor-split")?.value || "";
    _pFitM = $("#mo-fit-margin")?.value || "";
    _pFitR = $("#mo-fit-ram-allow")?.value || "";
    _pOrder = $("#mo-order-policy")?.value || "";
    _pBin = $("#mo-llama-bin")?.value || "";
  } catch (_) {}
  // legacy "manual" value normalizes to "split" (same as primary loader)
  let _vMode = d.tensor_split_mode || "";
  if (_vMode === "manual") _vMode = "split";
  $("#variant-modal .v-order-policy").value = d.device_order_policy || "";
  $("#variant-modal .v-tensor-mode").value = _vMode;
  $("#variant-modal .v-fit-margin").value = d.fit_margin != null ? d.fit_margin : "";
  $("#variant-modal .v-fit-ram").value = d.fit_ram_allow != null ? d.fit_ram_allow : "";
  const _vSplitEl = $("#variant-modal .v-tensor-split");
  if (_vSplitEl) _vSplitEl.value = d.tensor_split || "";
  $("#variant-modal .v-llama-bin").value = d.llama_bin || "";
  // inherit hints from primary
  const _setPh = (sel, val) => { const el = modal.querySelector(sel); if (el) el.placeholder = val ? `inherit (${val})` : "inherit"; };
  _setPh(".v-fit-margin", _pFitM);
  _setPh(".v-fit-ram", _pFitR);
  if (_vSplitEl) _vSplitEl.placeholder = _pSplit ? `inherit (${_pSplit})` : "e.g. 8,10,10,6,10";
  const _binEl = modal.querySelector(".v-llama-bin");
  if (_binEl) _binEl.placeholder = _pBin ? `inherit (${_pBin})` : "inherit";
  const _ordSel = modal.querySelector(".v-order-policy");
  if (_ordSel) _ordSel.title = _pOrder ? `inherit: ${_pOrder}` : "inherit";
  const _tenSel = modal.querySelector(".v-tensor-mode");
  if (_tenSel) _tenSel.title = _pMode ? `inherit: ${_pMode}` : "inherit";
  applyVariantTensorVisibility();
  $("#variant-modal .v-pinned").checked = !!d.pinned;
  $("#variant-modal .v-ttl").value = (d.ttl && d.ttl != 0) ? d.ttl : "";
  // per-variant load balancing (never inherited from the primary)
  const _vLb = modal.querySelector(".v-lb");
  if (_vLb) _vLb.checked = !!d.load_balance;
  const _vLbKeep = modal.querySelector(".v-lb-keep");
  if (_vLbKeep) _vLbKeep.checked = d.lb_keep_warm !== false;
  const _vLbStrat = modal.querySelector(".v-lb-strategy");
  if (_vLbStrat) _vLbStrat.value = d.lb_strategy || "least_inflight";
  const _vLbMax = modal.querySelector(".v-lb-max");
  if (_vLbMax) _vLbMax.value = d.lb_max_inflight || f.parallel || 1;
  // flags — prefill with effective (primary + override) so a slight tweak
  // doesn't require retyping everything. Save diffs back to primary to
  // preserve inherit where values are unchanged.
  let primaryFlags = {};
  try { primaryFlags = (typeof readFlags === "function") ? (readFlags() || {}) : {}; } catch (_) { primaryFlags = {}; }
  const eff = Object.assign({}, primaryFlags, f);
  $("#variant-modal .v-ctx").value = f["ctx-size"] || f["c"] || "";
  $("#variant-modal .v-ctx").placeholder = eff["ctx-size"] || eff["c"] ? `inherit (${eff["ctx-size"] || eff["c"]})` : "inherit";
  $("#variant-modal .v-flash").checked = f["flash-attn"] === "on" || f["flash-attn"] === true;
  $("#variant-modal .v-jinja").checked = !!f["jinja"];
  $("#variant-modal .v-cache-k").value = f["cache-type-k"] || "";
  $("#variant-modal .v-cache-v").value = f["cache-type-v"] || "";
  if (!$("#variant-modal .v-cache-k").querySelector(`option[value="${primaryFlags["cache-type-k"] || ""}"]`)) {}
  $("#variant-modal .v-cache-k").title = primaryFlags["cache-type-k"] ? `inherit: ${primaryFlags["cache-type-k"]}` : "inherit";
  $("#variant-modal .v-cache-v").title = primaryFlags["cache-type-v"] ? `inherit: ${primaryFlags["cache-type-v"]}` : "inherit";
  const commonKeys = new Set(["ctx-size","c","flash-attn","jinja","cache-type-k","cache-type-v"]);
  const variantExtra = Object.entries(f).filter(([k])=>!commonKeys.has(k)).map(([k,v])=> `--${k} ${v===true?"" : v}`.trim()).join("\n");
  const primaryExtra = Object.entries(primaryFlags).filter(([k])=>!commonKeys.has(k)).map(([k,v])=> `--${k} ${v===true?"" : v}`.trim()).join("\n");
  // If this config has no own extra flags, start from the primary's current
  // flags so the user can tweak rather than retype. If it already has
  // overrides, show those (existing behavior) — primary is still visible via title.
  const flagsTa = $("#variant-modal .v-flags-text");
  flagsTa.value = variantExtra || primaryExtra || "";
  flagsTa.title = variantExtra ? (primaryExtra ? `primary flags:\n${primaryExtra}` : "") : "showing primary flags — edit to create an override";
  // stash primary snapshot for diff-on-save
  try { modal._primaryFlags = JSON.parse(JSON.stringify(primaryFlags)); } catch (_) { modal._primaryFlags = primaryFlags; }
  // render hardware
  const hwContainer = $("#variant-modal-hw");
  renderVariantServers(d, hwContainer).then(() => {
    syncVariantModalChips();
    wireVariantModalCtxSync();
  });
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");
  variantModalShow(1);
}
function closeVariantModal(){
  const modal = $("#variant-modal");
  if (modal) { modal.classList.add("hidden"); modal.setAttribute("aria-hidden", "true"); }
  variantModalCard = null;
}
function variantModalShow(n){
  const modal = $("#variant-modal");
  if (!modal) return;
  modal._vstep = Math.min(3, Math.max(1, n));
  for (const s of [1, 2, 3]) {
    const el = modal.querySelector(".vwiz-step-" + s);
    if (el) el.hidden = s !== modal._vstep;
  }
  modal.querySelectorAll(".vwiz-indicator li").forEach(li => {
    const s = parseInt(li.dataset.s, 10);
    li.classList.toggle("active", s === modal._vstep);
    li.classList.toggle("done", s < modal._vstep);
  });
  const back = modal.querySelector(".vwiz-back");
  const next = modal.querySelector(".vwiz-next");
  const save = $("#variant-modal-save");
  if (back) back.disabled = modal._vstep === 1;
  if (next) next.hidden = modal._vstep === 3;
  if (save) save.hidden = modal._vstep !== 3;
  if (modal._vstep === 1) {
    const src = modal.querySelector(".v-source-display");
    if (src) {
      const p = ($("#mo-path") || {}).value || "";
      src.innerHTML = p
        ? `<i class="fa-solid fa-cube"></i> <code>${escHtml(p)}</code>`
        : `<span class="status-warn">No model file picked yet — set it in the primary Source step above.</span>`;
    }
  }
}
function variantModalNext(){
  const modal = $("#variant-modal");
  if (!modal) return;
  const step = modal._vstep || 1;
  if (step >= 3) return;
  if (step === 2) {
    const n = modal.querySelectorAll("#variant-modal-hw input[type=checkbox]:checked").length;
    if (!n) { toast("Select at least one GPU/RAM chip for this config", "bad"); return; }
  }
  variantModalShow(step + 1);
}
async function variantModalSave(){
  const modal = $("#variant-modal");
  if (!modal || !variantModalCard) return;
  const label = modal.querySelector(".v-label").value.trim();
  if (!label) { toast("Label is required", "bad"); return; }
  const hwContainer = $("#variant-modal-hw");
  const selectedHardware = hwContainer?._selectedHardware || new Set();
  const deviceOrder = Array.from(selectedHardware).join(",");
  const exposeConfig = {};
  const machineNames = new Set();
  selectedHardware.forEach(hw => {
    const { machine: machineName, resource } = parseChip(hw);
    machineNames.add(machineName);
    if (!exposeConfig[machineName]) exposeConfig[machineName] = { gpus: [], ram: false };
    if (resource.startsWith("CUDA") || resource.startsWith("ROCm")) exposeConfig[machineName].gpus.push(resource);
    if (resource === "RAM") exposeConfig[machineName].ram = true;
  });
  const exposeUpdates = {};
  for (const [mn, hw] of Object.entries(exposeConfig)) {
    if (hw.gpus.length && hw.ram) exposeUpdates[mn] = { mode: "both", gpus: hw.gpus };
    else if (hw.gpus.length) exposeUpdates[mn] = { mode: "vram", gpus: hw.gpus };
    else if (hw.ram) exposeUpdates[mn] = { mode: "ram", gpus: [] };
  }
  const vGroup = modal.querySelector(".v-group").value || "";
  const vOrder = modal.querySelector(".v-order-policy").value || "";
  let vTensorMode = modal.querySelector(".v-tensor-mode").value || "";
  if (vTensorMode === "manual") vTensorMode = "split"; // legacy alias
  const vFitMargin = modal.querySelector(".v-fit-margin").value.trim() || "";
  const vFitRam = modal.querySelector(".v-fit-ram").value.trim() || "";
  const vTensorSplit = (modal.querySelector(".v-tensor-split")?.value || "").trim() || "";
  const vLlamaBin = modal.querySelector(".v-llama-bin").value.trim() || "";
  const vPinned = modal.querySelector(".v-pinned").checked || false;
  const vTtl = modal.querySelector(".v-ttl").value.trim() || "";
  const vLb = modal.querySelector(".v-lb")?.checked || false;
  const vLbKeep = modal.querySelector(".v-lb-keep")?.checked !== false;
  const vLbStrategy = modal.querySelector(".v-lb-strategy")?.value || "least_inflight";
  const vLbMax = Math.max(1, parseInt(modal.querySelector(".v-lb-max")?.value, 10) || 1);
  if (vLb && !deviceOrder) {
    toast("Load balancing needs hardware on at least one machine", "bad");
    return;
  }
  const vCtx = modal.querySelector(".v-ctx").value.trim() || "";
  const vFlash = modal.querySelector(".v-flash").checked || false;
  const vJinja = modal.querySelector(".v-jinja").checked || false;
  const vCacheK = modal.querySelector(".v-cache-k").value || "";
  const vCacheV = modal.querySelector(".v-cache-v").value || "";
  const vExtraText = modal.querySelector(".v-flags-text").value || "";
  let vFlags = null;
  const hasFlagOverride = vCtx || vFlash || vJinja || vCacheK || vCacheV || vExtraText.trim();
  if (hasFlagOverride) {
    vFlags = {};
    if (vCtx) vFlags["ctx-size"] = isNaN(vCtx) ? vCtx : Number(vCtx);
    if (vFlash) vFlags["flash-attn"] = "on";
    if (vJinja) vFlags["jinja"] = true;
    if (vCacheK) vFlags["cache-type-k"] = vCacheK;
    if (vCacheV) vFlags["cache-type-v"] = vCacheV;
    if (vExtraText.trim()) Object.assign(vFlags, textToFlags(vExtraText));
    // diff against primary so untouched prefilled values stay inherited
    // (keeps "slight tweak" saves minimal instead of duplicating all flags)
    try {
      const base = (modal && modal._primaryFlags) || {};
      const sameVal = (a, b) => {
        if (a === b) return true;
        // flash-attn "on" vs true equivalence
        if ((a === "on" || a === true) && (b === "on" || b === true)) return true;
        return String(a) === String(b);
      };
      for (const k of Object.keys(vFlags)) {
        let bv = base[k];
        // ctx-size / c alias
        if ((k === "ctx-size" || k === "c") && bv === undefined) bv = base[k === "ctx-size" ? "c" : "ctx-size"];
        if (bv !== undefined && sameVal(vFlags[k], bv)) delete vFlags[k];
      }
      if (!Object.keys(vFlags).length) vFlags = null;
    } catch (_) {}
  }
  const _prevVar = variantModalCard._data || {};
  variantModalCard._data = {
    ..._prevVar,
    label,
    servers: Array.from(machineNames),
    device_order: (deviceOrder || null),
    device_order_policy: vOrder || null,
    expose: Object.keys(exposeUpdates).length ? exposeUpdates : null,
    group: vGroup || null,
    tensor_split_mode: vTensorMode || null,
    tensor_split: vTensorSplit || null,
    fit_margin: vFitMargin ? parseInt(vFitMargin,10) : null,
    fit_ram_allow: vFitRam ? parseInt(vFitRam,10) : null,
    llama_bin: vLlamaBin || null,
    flags: vFlags,
    pinned: vPinned ? true : null,
    ttl: vTtl ? parseInt(vTtl,10) : null,
    load_balance: vLb ? true : null,
    lb_keep_warm: vLb ? vLbKeep : null,
    lb_strategy: vLb ? vLbStrategy : null,
    lb_max_inflight: vLb ? vLbMax : null
  };
  refreshVariantSummary(variantModalCard);
  closeVariantModal();
  // Saving an additional config persists the WHOLE model (primary + every
  // variant) immediately — no second "Save model" click required.
  await saveModelForm($("#model-save"), true);
}
/* mirrors the primary applyTensorModeUI: fit shows margins, split shows
   weights. Blank (inherit) falls back to the primary's live mode so the
   visible fields always match what will actually apply. */
function applyVariantTensorVisibility(){
  const modal = $("#variant-modal");
  if (!modal) return;
  let mode = modal.querySelector(".v-tensor-mode")?.value || "";
  if (!mode) {
    try { mode = $("#mo-tensor-mode")?.value || "fit"; } catch (_) { mode = "fit"; }
  }
  if (mode === "manual") mode = "split";
  const fitWrap = modal.querySelector(".v-fit-wrap");
  const splitWrap = modal.querySelector(".v-split-wrap");
  if (fitWrap) fitWrap.hidden = mode !== "fit";
  if (splitWrap) splitWrap.hidden = mode !== "split";
}
function syncVariantModalChips(){
  const modal = $("#variant-modal");
  if (!modal) return;
  let tVal = modal.querySelector(".v-tensor-mode").value || "";
  if (tVal === "manual") { tVal = "split"; modal.querySelector(".v-tensor-mode").value = "split"; }
  modal.querySelectorAll(".v-chips-tensor-mode .hw-chip").forEach(b=> b.classList.toggle("active", b.dataset.value===tVal));
  const oVal = modal.querySelector(".v-order-policy").value || "";
  modal.querySelectorAll(".v-chips-order .hw-chip").forEach(b=> b.classList.toggle("active", b.dataset.value===oVal));
  [[".v-chip-flash",".v-flash"],[".v-chip-jinja",".v-jinja"],[".v-chip-pinned",".v-pinned"],
   [".v-chip-lb",".v-lb"],[".v-chip-lb-keep",".v-lb-keep"]].forEach(([chipSel,inpSel])=>{
    const chip = modal.querySelector(chipSel), inp = modal.querySelector(inpSel);
    if (chip && inp) { chip.classList.toggle("active", inp.checked); chip.dataset.checked = inp.checked ? "true":"false"; }
  });
  applyVariantTensorVisibility();
}
function wireVariantModalCtxSync(){
  const modal = $("#variant-modal");
  if (!modal || modal._ctxWired) return;
  modal._ctxWired = true;
  const box = modal.querySelector(".v-ctx");
  const ta = modal.querySelector(".v-flags-text");
  if (!box || !ta) return;
  let syncing = false;
  // generic upsert of `--key value` inside the variant's raw-text view
  const upsertLine = (key, value) => {
    const v = (value ?? "").toString().trim();
    const re = new RegExp(`^\\s*--${key}(\\s|$|=)`);
    const out = [];
    let done = false;
    for (const line of ta.value.split("\n")) {
      if (re.test(line)) {
        if (!done && v) { out.push(`--${key} ${v}`); done = true; }
      } else out.push(line);
    }
    if (!done && v) out.push(`--${key} ${v}`);
    ta.value = out.join("\n");
  };
  box.addEventListener("input", () => {
    if (syncing) return; syncing = true;
    try {
      const v = box.value.trim();
      upsertLine("ctx-size", v);
      // keep ctx-size/c alias from disagreeing: a --c line mirrors ctx
      const hasC = /^\s*--c(\s|$|=)/m.test(ta.value);
      if (hasC) upsertLine("c", v);
    } finally { syncing = false; }
  });
  // KV cache dropdowns <-> raw text (same live binding as ctx above)
  for (const key of ["cache-type-k", "cache-type-v"]) {
    const sel = modal.querySelector(key === "cache-type-k" ? ".v-cache-k" : ".v-cache-v");
    if (!sel) continue;
    for (const evt of ["input", "change"]) sel.addEventListener(evt, () => {
      if (syncing) return; syncing = true;
      try { upsertLine(key, sel.value); } finally { syncing = false; }
    });
  }
  ta.addEventListener("input", () => {
    if (syncing) return;
    const f = textToFlags(ta.value);
    const ctx = f["ctx-size"] ?? f["c"] ?? null;
    const k = f["cache-type-k"], v = f["cache-type-v"];
    if (ctx === null || ctx === true) { /* leave ctx alone */ }
    else {
      syncing = true;
      try { if (box.value !== String(ctx)) box.value = String(ctx); } finally { syncing = false; }
    }
    for (const [key, val] of [["cache-type-k", k], ["cache-type-v", v]]) {
      if (val === undefined || val === true) continue; // absent or mid-typing bare flag
      const sel = modal.querySelector(key === "cache-type-k" ? ".v-cache-k" : ".v-cache-v");
      syncing = true;
      try { if (sel && sel.value !== String(val)) sel.value = String(val); } finally { syncing = false; }
    }
  });
}
on("#variant-modal-backdrop", "click", closeVariantModal);
on("#variant-modal-close", "click", closeVariantModal);
on("#variant-modal-cancel", "click", closeVariantModal);
on("#variant-modal .vwiz-back", "click", () => {
  const modal = $("#variant-modal");
  if (modal && (modal._vstep || 1) > 1) variantModalShow((modal._vstep || 1) - 1);
});
on("#variant-modal .vwiz-next", "click", variantModalNext);
on("#variant-modal-save", "click", variantModalSave);
document.querySelector("#variant-modal .v-tensor-mode")?.addEventListener("change", syncVariantModalChips);
document.querySelectorAll("#variant-modal .v-chips-tensor-mode .hw-chip").forEach(b => {
  b.addEventListener("click", () => {
    const modal = $("#variant-modal");
    if (!modal) return;
    modal.querySelector(".v-tensor-mode").value = b.dataset.value;
    syncVariantModalChips();
  });
});
document.querySelectorAll("#variant-modal .v-chips-order .hw-chip").forEach(b => {
  b.addEventListener("click", () => {
    const modal = $("#variant-modal");
    if (!modal) return;
    modal.querySelector(".v-order-policy").value = b.dataset.value;
    syncVariantModalChips();
  });
});
[[".v-chip-flash",".v-flash"],[".v-chip-jinja",".v-jinja"],[".v-chip-pinned",".v-pinned"],
 [".v-chip-lb",".v-lb"],[".v-chip-lb-keep",".v-lb-keep"]].forEach(([chipSel,inpSel])=>{
  document.querySelectorAll(`#variant-modal ${chipSel}`).forEach(chip => {
    chip.addEventListener("click", () => {
      const modal = $("#variant-modal");
      if (!modal) return;
      const inp = modal.querySelector(inpSel);
      inp.checked = !inp.checked;
      syncVariantModalChips();
    });
  });
});
async function renderVariantServers(vData, container){
  let machines = [];
  try { machines = await api("GET", "/api/machines"); } catch (_) { container.innerHTML = '<span class="status-bad">machines unavailable</span>'; return; }
  const modelServers = new Set(vData.servers || []);
  let selectedHardware = new Set();
  if (vData.device_order) {
    vData.device_order.split(",").forEach(d => { const t=d.trim(); if(t) selectedHardware.add(t); });
  } else if (modelServers.size) {
    for (const mac of machines) {
      if (modelServers.has(mac.name)) {
        const d = mac.detected || {};
        (d.gpu_names || []).forEach((_, i) => selectedHardware.add(`${mac.name}-${gpuPrefix(mac.gpu_vendor)}${i}`));
        if (d.cores) selectedHardware.add(`${mac.name}-RAM`);
      }
    }
  }
  container.innerHTML = machines.map(mac => {
    const d = mac.detected || {};
    const gpus = d.gpu_names || [];
    const pref = gpuPrefix(mac.gpu_vendor);
    const hasRAM = d.ram_total_gb && d.ram_total_gb > 0;
    const ramGB = hasRAM ? ramChipGB(d.ram_total_gb) : 0;
    let gpuCheckboxes = gpus.map((gpu, i) => {
      const id = `${mac.name}-${pref}${i}`;
      const checked = selectedHardware.has(id) ? "checked" : "";
      return '<label class="hw-chip"><input type="checkbox" value="' + escHtml(id) + '" ' + checked + ' data-machine="' + escHtml(mac.name) + '"><i class="fa-solid fa-microchip chip-icon"></i><span class="chip-name">' + escHtml(gpu) + '</span><span class="chip-sub">' + pref + i + '</span></label>';
    }).join("");
    let ramCheckbox = "";
    if (hasRAM) {
      const id = `${mac.name}-RAM`;
      const checked = selectedHardware.has(id) ? "checked" : "";
      ramCheckbox = '<label class="hw-chip ram-chip"><input type="checkbox" value="' + escHtml(id) + '" ' + checked + ' data-machine="' + escHtml(mac.name) + '"><i class="fa-solid fa-memory chip-icon"></i><span class="chip-name">RAM (' + ramGB + ' GB)</span><span class="chip-sub">~80% of ' + escHtml(String(d.ram_total_gb)) + ' GB</span></label>';
    }
    return '<div class="machine-hw-group"><div class="machine-hw-header">' + machineGlyph(mac, "hw-server-icon") + '<strong>' + escHtml(mac.name) + '</strong> <small>' + escHtml(mac.ip) + '</small></div><div class="machine-hw-chips">' + gpuCheckboxes + ramCheckbox + '</div></div>';
  }).join("");
  container._selectedHardware = selectedHardware;
  container._machinesData = machines;
  try { renderDeviceOrderPreview(container, machines); }
  catch (e) { console.warn("[ui] device-order preview failed", e); }
  container.querySelectorAll("input[type=checkbox]").forEach(cb => {
    cb.onchange = () => {
      if (cb.checked) container._selectedHardware.add(cb.value);
      else container._selectedHardware.delete(cb.value);
      const chip = cb.closest('.hw-chip, .ram-chip');
      if (chip) chip.classList.toggle('active', cb.checked);
      try { renderDeviceOrderPreview(container, container._machinesData || machines); }
      catch (e) { console.warn("[ui] device-order preview failed", e); }
    };
  });
  syncAllHwChips();
}
function collectVariants(){
  const list = $("#mo-variants-list");
  if (!list) return [];
  const out = [];
  list.querySelectorAll(".variant-card").forEach(card => {
    const d = card._data || {};
    const label = (d.label || "").trim();
    if (!label) return;
    out.push({
      label,
      servers: d.servers || [],
      device_order: d.device_order || null,
      device_order_policy: d.device_order_policy || null,
      expose: d.expose || null,
      group: d.group || null,
      tensor_split_mode: d.tensor_split_mode || null,
      tensor_split: d.tensor_split || null,
      fit_margin: d.fit_margin || null,
      fit_ram_allow: d.fit_ram_allow || null,
      llama_bin: d.llama_bin || null,
      flags: d.flags || null,
      pinned: d.pinned ? true : null,
      ttl: d.ttl || null,
      launch_mode: d.launch_mode || null,
      launch_mode_local_port: d.launch_mode_local_port ?? null
    });
  });
  return out;
}

function updateAdvancedBadge(){
  const badge = $("#mo-advanced-badge");
  if (!badge) return;
  let n = 0;

    const mode = $("#mo-tensor-mode")?.value;
    if (mode && mode!=="auto") n++;
    if ($("#mo-fit-margin")?.value && $("#mo-fit-margin").value!="1024") n++;
    if ($("#mo-fit-ram-allow")?.value && $("#mo-fit-ram-allow").value!="4096") n++;
    // DEC-10 (T4-G2): device-order policy is llama.cpp tensor-placement
    // vocabulary — under a manifest that hides the tensor_split panel it
    // is NOT collected and must not badge-count either
    if (!manifestHiddenPanels().includes("tensor_split")
        && $("#mo-order-policy")?.value && $("#mo-order-policy").value!=="as-selected") n++;
    if ($("#mo-llama-bin")?.value.trim()) n++;
    if ($("#mo-pinned")?.checked) n++;
    if ($("#mo-ttl")?.value.trim()) n++;
    const flagCount = document.querySelectorAll("#flags-container .flag-row").length;
    if (flagCount) n+= flagCount;
  badge.textContent = n ? `(${n})` : "";
}
function syncCommonFlagsToRows(){
  // push common toggles into flag rows so they save
  const map = {
    "ctx-size": $("#flag-ctx-size")?.value.trim(),
    "flash-attn": $("#flag-flash-attn")?.checked ? "on" : "",
    "jinja": $("#flag-jinja")?.checked ? true : "",
    "cache-type-k": $("#flag-cache-k")?.value,
    "cache-type-v": $("#flag-cache-v")?.value,
  };
  for (const [k,v] of Object.entries(map)){
    // remove existing row for this key
    document.querySelectorAll("#flags-container .flag-row").forEach(row=>{
      const key = row.querySelector(".flag-key")?.value.trim().replace(/^--/,"");
      if (key===k) row.remove();
    });
    if (v!=="" && v!==undefined && v!==null && v!==false) addFlagRow(k, v);
  }
  upsertFlagLine($("#flag-ctx-size")?.value.trim() || "");
  updateAdvancedBadge();
}
// wire common flags -> badge
["flag-ctx-size","flag-cache-k","flag-cache-v"].forEach(id=>{ const el=document.getElementById(id); if(el) el.addEventListener("input", ()=>{ updateAdvancedBadge(); }); });
["flag-flash-attn","flag-jinja"].forEach(id=>{ const el=document.getElementById(id); if(el) el.addEventListener("change", ()=>{ updateAdvancedBadge(); }); });

/* ---- two-way Context binding: common input <-> flag rows <-> raw text ----
   Editing any one view updates the other two live (previously they only
   converged on mode-switch, so views silently disagreed mid-edit). */
let syncingCtx = false;
function upsertFlagRow(key, value) {
  let row = null;
  document.querySelectorAll("#flags-container .flag-row").forEach(r => {
    const k = r.querySelector(".flag-key")?.value.trim().replace(/^--/, "");
    if (k === key || (key === "ctx-size" && k === "c")) { if (!row) row = r; else r.remove(); }
  });
  const v = (value ?? "").toString().trim();
  if (!v) { if (row) row.remove(); return; }
  if (row) { row.querySelector(".flag-key").value = key; row.querySelector(".flag-value").value = v; }
  else addFlagRow(key, v);
}
function upsertFlagLine(value) {
  upsertFlagTextLine("ctx-size", value);
}
function setCtxViews(value, except) {
  if (syncingCtx) return;
  syncingCtx = true;
  try {
    const v = (value ?? "").toString();
    if (except !== "common") { const el = $("#flag-ctx-size"); if (el && el.value !== v) el.value = v; }
    if (except !== "rows") upsertFlagRow("ctx-size", v);
    if (except !== "text") upsertFlagLine(v);
    updateAdvancedBadge();
  } finally { syncingCtx = false; }
}
/* ---- two-way KV-cache binding: common dropdowns <-> flag rows <-> raw text ----
   Mirrors the Context binding: editing the cache-type-k/v dropdowns, a
   --cache-type-k/--cache-type-v chip row, or the raw text view updates all
   three live (previously the dropdowns only converged on save/mode-switch,
   so the views silently disagreed mid-edit). */
function setKvCacheViews(key, value, except) {
  if (syncingCtx) return;
  syncingCtx = true;
  try {
    const v = (value ?? "").toString().trim();
    const sel = key === "cache-type-k" ? $("#flag-cache-k") : $("#flag-cache-v");
    if (except !== "common" && sel && sel.value !== v) sel.value = v;
    if (except !== "rows") upsertFlagRow(key, v);
    if (except !== "text") upsertFlagTextLine(key, v);
    updateAdvancedBadge();
  } finally { syncingCtx = false; }
}
function upsertFlagTextLine(key, value) {
  const ta = $("#flags-text");
  if (!ta) return;
  const v = (value ?? "").toString().trim();
  const re = new RegExp(`^\\s*--${key}(\\s|$|=)`);
  const out = [];
  let done = false;
  for (const line of ta.value.split("\n")) {
    if (re.test(line)) {
      if (!done && v) { out.push(`--${key} ${v}`); done = true; }
      // else drop: duplicate line, or cleared value
    } else out.push(line);
  }
  if (!done && v) out.push(`--${key} ${v}`);
  const next = out.join("\n");
  if (ta.value !== next) ta.value = next;
}
(function wireKvCacheSync() {
  for (const key of ["cache-type-k", "cache-type-v"]) {
    const sel = document.getElementById(key === "cache-type-k" ? "flag-cache-k" : "flag-cache-v");
    if (sel) for (const evt of ["input", "change"]) sel.addEventListener(evt, () => setKvCacheViews(key, sel.value, "common"));
    const rows = document.getElementById("flags-container");
    if (rows) rows.addEventListener("input", (e) => {
      const row = e.target.closest(".flag-row");
      if (!row) return;
      const k = row.querySelector(".flag-key")?.value.trim().replace(/^--/, "");
      if (k === key) setKvCacheViews(key, row.querySelector(".flag-value").value.trim(), "rows");
    });
    const text = document.getElementById("flags-text");
    if (text) text.addEventListener("input", () => {
      const f = textToFlags(text.value);
      const v = f[key];
      if (v === undefined || v === true) return; // absent or mid-typing a bare flag
      setKvCacheViews(key, String(v), "text");
    });
  }
})();
(function wireCtxSync() {
  const common = document.getElementById("flag-ctx-size");
  if (common) common.addEventListener("input", () => setCtxViews(common.value.trim(), "common"));
  const rows = document.getElementById("flags-container");
  if (rows) rows.addEventListener("input", (e) => {
    const row = e.target.closest(".flag-row");
    if (!row) return;
    const k = row.querySelector(".flag-key")?.value.trim().replace(/^--/, "");
    if (k === "ctx-size" || k === "c") setCtxViews(row.querySelector(".flag-value").value.trim(), "rows");
  });
  const text = document.getElementById("flags-text");
  if (text) text.addEventListener("input", () => {
    const f = textToFlags(text.value);
    const v = f["ctx-size"] ?? f["c"] ?? null;
    if (v === null || v === true) return; // absent or mid-typing a bare flag — leave others alone
    setCtxViews(String(v), "text");
  });
})();
["mo-tensor-mode","mo-tensor-split","mo-fit-margin","mo-fit-ram-allow","mo-order-policy","mo-llama-bin","mo-pinned","mo-ttl"].forEach(id=>{ const el=document.getElementById(id); if(el) el.addEventListener("input", updateAdvancedBadge); if(el) el.addEventListener("change", updateAdvancedBadge); });

// card system for advanced — sync chips <-> hidden inputs (no stock radio/select)
function syncTensorChips(){ const v=$("#mo-tensor-mode")?.value; document.querySelectorAll("#chips-tensor-mode .hw-chip").forEach(b=>b.classList.toggle("active", b.dataset.value===v)); }
function syncOrderChips(){ const v=$("#mo-order-policy")?.value; document.querySelectorAll("#chips-order-policy .hw-chip").forEach(b=>b.classList.toggle("active", b.dataset.value===v)); }
function syncToggleChip(chipId, inputId){
  const chip=document.getElementById(chipId), inp=document.getElementById(inputId);
  if(!chip||!inp) return;
  const chk = inp.type==="checkbox" ? inp.checked : !!inp.value;
  chip.classList.toggle("active", !!chk);
  chip.dataset.checked = chk ? "true":"false";
}
document.querySelectorAll("#chips-tensor-mode .hw-chip").forEach(b=>{
  b.addEventListener("click", ()=>{ $("#mo-tensor-mode").value=b.dataset.value; syncTensorChips(); applyTensorModeUI(); updateAdvancedBadge(); });
});
document.querySelectorAll("#chips-order-policy .hw-chip").forEach(b=>{
  b.addEventListener("click", ()=>{ $("#mo-order-policy").value=b.dataset.value; syncOrderChips(); updateAdvancedBadge();
    const cl = $("#mo-servers-chip-list"); if (cl) renderDeviceOrderPreview(cl, cl._machinesData || []); });
});
const _lbConcEl = document.getElementById("mo-lb-max-inflight");
if (_lbConcEl) _lbConcEl.addEventListener("input", () => {
  const v = String(parseInt(_lbConcEl.value, 10) || 1);
  upsertFlagRow("parallel", v);
  upsertFlagTextLine("parallel", v);
});
for(const [chipId,inputId] of [["chip-pinned","mo-pinned"],["chip-flash-attn","flag-flash-attn"],["chip-jinja","flag-jinja"],["chip-load-balance","mo-load-balance"],["chip-lb-keep-warm","mo-lb-keep-warm"]]){
  const chip=document.getElementById(chipId), inp=document.getElementById(inputId);
  if(!chip||!inp) continue;
  chip.addEventListener("click", ()=>{
    if(inp.type==="checkbox") inp.checked=!inp.checked;
    syncToggleChip(chipId,inputId); updateAdvancedBadge();
    // keep hidden checkbox in sync for save
    inp.dispatchEvent(new Event("change",{bubbles:true}));
  });
  // keep chip in sync when input changes programmatically
  inp.addEventListener("change", ()=>syncToggleChip(chipId,inputId));
}
// global card system: any .hw-chip/.server-chip with a checkbox must show .active (fix for :has not firing / stale)
function syncAllHwChips(){
  document.querySelectorAll('.hw-chip, .server-chip, .ram-chip').forEach(chip=>{
    const inp = chip.querySelector('input[type="checkbox"]');
    if(inp) chip.classList.toggle('active', inp.checked);
  });
  // also sync the new card chips for tensor/device/pinned
  try{ syncTensorChips(); syncOrderChips(); }catch(_){}
  try{ syncToggleChip("chip-pinned","mo-pinned"); syncToggleChip("chip-flash-attn","flag-flash-attn"); syncToggleChip("chip-jinja","flag-jinja"); syncToggleChip("chip-load-balance","mo-load-balance"); syncToggleChip("chip-lb-keep-warm","mo-lb-keep-warm"); }catch(_){}
}
document.addEventListener('change', (e)=>{
  if(e.target.matches('.hw-chip input, .server-chip input, .ram-chip input')){
    const chip = e.target.closest('.hw-chip, .server-chip, .ram-chip');
    if(chip) chip.classList.toggle('active', e.target.checked);
  }
});
// also handle label click that toggles via bubbling (some browsers don't fire change immediately)
document.addEventListener('click', (e)=>{
  const chip = e.target.closest('.hw-chip, .server-chip, .ram-chip');
  if(chip && chip.querySelector('input[type="checkbox"]')){
    // delay to let checkbox state settle
    setTimeout(()=>chip.classList.toggle('active', chip.querySelector('input').checked), 0);
  }
});
window.addEventListener('DOMContentLoaded', ()=>setTimeout(syncAllHwChips, 600));
setTimeout(syncAllHwChips, 1000);

// presets
async function applyPreset(kind){
  if (kind==="single"){
    $("#mo-group").value="";
    $("#mo-tensor-mode").value="fit"; applyTensorModeUI();
    $("#mo-order-policy").value="as-selected";
    // pick first machine's hardware
    try{
      const machines = await api("GET","/api/machines");
      const first = machines.find(m=>m.role==="master")||machines[0];
      if(first) renderModelServers({servers:[first.name], device_order:""});
    }catch(_){}
  } else if (kind==="full"){
    let groups=[]; try{ groups=await api("GET","/api/groups"); }catch(_){}
    const full = groups.find(g=>g.machines.length>2) || groups[0];
    if(full){ $("#mo-group").value=full.name; $("#mo-group").dispatchEvent(new Event("change")); }
    $("#mo-tensor-mode").value="fit"; applyTensorModeUI(); $("#mo-order-policy").value="vram-first";
  } else if (kind==="moe"){
    $("#mo-order-policy").value="vram-first"; $("#mo-tensor-mode").value="fit"; applyTensorModeUI();
    $("#flag-ctx-size").value="160000"; $("#flag-flash-attn").checked=true; $("#flag-jinja").checked=true;
    $("#flag-cache-k").value="q8_0"; $("#flag-cache-v").value="q8_0";
    syncCommonFlagsToRows();
  }
  try{ syncTensorChips(); syncOrderChips(); syncToggleChip("chip-pinned","mo-pinned"); syncToggleChip("chip-flash-attn","flag-flash-attn"); syncToggleChip("chip-jinja","flag-jinja"); syncToggleChip("chip-load-balance","mo-load-balance"); syncToggleChip("chip-lb-keep-warm","mo-lb-keep-warm"); }catch(_){}
  updateAdvancedBadge();
  toast(`Preset ${kind} applied`, "ok");
}
// presets removed per user request — Quick presets row deleted from template

async function saveModelForm(btn, skipArm = false) {
  // scratch ids (tuner leftovers) always resolve to their proper model:
  // tuning in the edit space saves a real config, never a tmp one
  const rawId = $("#mo-id").value.trim();
  const mid = rawId.replace(/(__tune_tmp.*|__ab_single.*)$/, "");
  if (mid !== rawId) {
    $("#mo-id").value = mid;
    toast(`Saved as proper model ${mid} (scratch suffix removed)`, "ok");
  }
  // are you sure — blank overwrite destroyed Huihui-35B before, so guard saves
  const isEdit = !!$("#model-original-id").value.trim();
  if (isEdit && !skipArm && !armed(btn, "Save")) return null;
  btn.disabled = true; const origLabel = btn.textContent; btn.textContent = "saving…";
  syncCommonFlagsToRows();
  const mode = $("#mo-tensor-mode").value;
  const chipList = $("#mo-servers-chip-list");
  
  const selectedHardware = new Set();
  chipList.querySelectorAll("input[type=checkbox]:checked").forEach(cb => {
    selectedHardware.add(cb.value);
  });

  const deviceOrder = Array.from(selectedHardware).join(",");

  const exposeConfig = {};
  const machineNames = new Set();
  selectedHardware.forEach(hw => {
    const { machine: machineName, resource } = parseChip(hw);
    machineNames.add(machineName);
    if (!exposeConfig[machineName]) exposeConfig[machineName] = { gpus: [], ram: false };
    if (resource.startsWith("CUDA") || resource.startsWith("ROCm")) exposeConfig[machineName].gpus.push(resource);
    if (resource === "RAM") exposeConfig[machineName].ram = true;
  });

  const exposeUpdates = {};
  for (const [machineName, hw] of Object.entries(exposeConfig)) {
    if (hw.gpus.length && hw.ram) exposeUpdates[machineName] = { mode: "both", gpus: hw.gpus };
    else if (hw.gpus.length) exposeUpdates[machineName] = { mode: "vram", gpus: hw.gpus };
    else if (hw.ram) exposeUpdates[machineName] = { mode: "ram", gpus: [] };
  }

  // mid = sanitized proper id from the top of this function
  if (!mid) { toast("Model ID is required — cannot save blank model", "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
  if (mid.includes("/") || mid.includes("\\") || mid === "." || mid === "..") { toast("Model ID cannot contain / or \\", "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
  const rt = $("#mo-runtime").value || "llama";
  // runtime: custom serves no GGUF — the bat path is the required
  // artifact, not the model path
  if (rt === "custom") {
    if (!$("#mo-custom-bat").value.trim()) { toast("Start script on box is required for custom models", "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
  } else if (!$("#mo-path").value.trim()) { toast("Model path is required", "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
  const grp = $("#mo-group")?.value?.trim() || "";
  const variants = collectVariants();
  // validate variant labels client-side
  const seen = new Set();
  for (const v of variants) {
    if (seen.has(v.label)) { toast(`duplicate variant label '${v.label}'`, "bad"); btn.disabled=false; btn.textContent=origLabel; return null; }
    seen.add(v.label);
  }
  if ($("#mo-load-balance")?.checked && !deviceOrder) {
    toast("Load balancing needs selected GPU/RAM chips", "bad");
    btn.disabled = false; btn.textContent = origLabel; return null;
  }
  const lbConcurrency = parseInt($("#mo-lb-max-inflight")?.value, 10) || 1;
  if ($("#mo-load-balance")?.checked) {
    // One UI control owns both: llama.cpp's real slots and the gateway's
    // per-replica routing cap must not silently disagree.
    upsertFlagRow("parallel", String(lbConcurrency));
    upsertFlagTextLine("parallel", String(lbConcurrency));
  }
  const data = {
    model_id: mid,
    original_model_id: $("#model-original-id").value.trim(),
    name: $("#mo-name").value.trim(),
    base_path: $("#mo-path").value.trim(),
    runtime: $("#mo-runtime").value || "llama",
    tensor_split_mode: $("#mo-tensor-mode").value,
    tensor_split: ($("#mo-tensor-mode").value === "split")
      ? $("#mo-tensor-split").value.trim() : "",
    fit_margin: parseInt($("#mo-fit-margin").value, 10) || 1024,
    fit_ram_allow: parseInt($("#mo-fit-ram-allow").value, 10) || 0,
    llama_bin: $("#mo-llama-bin").value.trim(),
    servers: Array.from(machineNames),
    group: grp,
    pinned: $("#mo-pinned")?.checked || false,
    ttl: parseInt($("#mo-ttl")?.value, 10) || 0,
    device_order: deviceOrder,
    device_order_policy: $("#mo-order-policy").value,
    expose: exposeUpdates,
    flags: readFlags(),
    variants,
    load_balance: !!($("#mo-load-balance")?.checked),
    lb_strategy: $("#mo-lb-strategy")?.value || "least_inflight",
    lb_keep_warm: $("#mo-lb-keep-warm")?.checked !== false,
    lb_max_inflight: lbConcurrency,
    reset: !!($("#model-reset")?.checked),
  };
  // runtime: custom — carry the kind/bat/port section so the saved config
  // keeps it (the backend validates it with the same strict schema as
  // plan time); any other runtime drops a stale section instead of
  // filing a model that is both GGUF and custom
  if (rt === "custom") {
    const kind = $("#mo-custom-kind").value || "script";
    if (kind === "raw") {
      // user-supplied swap entry: strict client-side shape check (the
      // backend re-validates with the same schema — 400 on violations)
      const cmd = $("#mo-custom-cmd").value.trim();
      if (!cmd) { toast("Cmd is required for raw custom models", "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
      const sec = { kind, cmd };
      const proxy = $("#mo-custom-proxy").value.trim();
      if (proxy) {
        if (!/^https?:\/\/[^/\s]+(:\d+)?(\/.*)?$/.test(proxy)) { toast("Proxy must be an http(s) URL", "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
        sec.proxy = proxy;
      }
      const ep = $("#mo-custom-ep").value.trim();
      if (ep) {
        if (!ep.startsWith("/")) { toast("Check endpoint must start with /", "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
        if (!proxy) { toast("Check endpoint needs Proxy set", "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
        sec.checkEndpoint = ep;
      }
      const cmdStop = $("#mo-custom-cmdstop").value.trim();
      if (cmdStop) sec.cmdStop = cmdStop;
      const env = {};
      for (const line of $("#mo-custom-env").value.split("\n").map(x => x.trim()).filter(Boolean)) {
        const i = line.indexOf("=");
        if (i < 1) { toast(`Bad env line (need KEY=VALUE): ${line}`, "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
        env[line.slice(0, i).trim()] = line.slice(i + 1).trim();
      }
      if (Object.keys(env).length) sec.env = env;
      const script = $("#mo-custom-script").value;
      if (script.trim()) sec.script = script;
      if (cmd.includes("{SCRIPT}") && !script.trim()) { toast("Cmd references {SCRIPT} but no Script provided", "bad"); btn.disabled = false; btn.textContent = origLabel; return null; }
      data.custom = sec;
    } else {
      const pRaw = ($("#mo-custom-port").value || "").trim();
      const pNum = parseInt(pRaw, 10);
      data.custom = {
        kind,
        start_script: $("#mo-custom-bat").value.trim(),
        port: Number.isFinite(pNum) ? pNum : 8080,
      };
      const stopScript = $("#mo-custom-stop-bat").value.trim();
      if (stopScript) data.custom.stop_script = stopScript;
    }
    // vision flag applies to both custom kinds (listed for vision tests)
    if ($("#mo-custom-vision")?.checked) data.custom.vision = true;
  } else {
    data.custom = null;
  }
  let ok = false;
  try {
    const saved = await api("POST", "/api/models", data);
    modelFormLoad({}, false);
    loadModels();
    // the save hook pushes the regenerated swap config (variants included);
    // report what became routable instead of a bare "saved"
    const push = (saved && saved._swap_push) || {};
    const rst = (saved && saved._reset) || null;
    const routes = push.models || [];
    const mine = routes.filter(r => r === mid || r.startsWith(mid + "--"));
    if (rst) {
      const nStopped = (rst.stopped || []).length;
      const errs = (rst.errors || []).length ? ` · reset errors: ${rst.errors.join("; ")}` : "";
      toast(`Cluster reset: stopped ${nStopped} target(s)${errs}`, errs ? "warn" : "ok", 8000);
    }
    if (push.pushed) {
      const warn = (push.warnings || []).length ? ` · warnings: ${push.warnings.join("; ")}` : "";
      toast(`Saved ${mid} — swap routes live: ${mine.length ? mine.join(", ") : routes.length + " total"}${warn}`, push.warnings && push.warnings.length ? "warn" : "ok", 9000);
      if (saved && saved._swap_reload) pollSwapReload(mid);
    } else {
      toast(`Saved ${mid} (${push.reason || push.error || "swap push skipped"} — Launch All to apply)`, "warn", 9000);
    }
    const vw = (saved && saved._validation_warnings) || [];
    if (vw.length) uiNotice(`Model "${mid}" saved with configuration warnings`, vw);
    ok = true;
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false; btn.textContent = origLabel;
  // clear armed state after save
  delete btn.dataset.armed;
  return ok ? mid : null;
}
on("#model-save", "click", async (e) => { await saveModelForm(e.currentTarget); });
// runtime: custom shows the kind/bat/port row (GGUF path + tensor panels
// don't apply — the server runs externally); anything else hides it
function syncCustomRow() {
  const isCustom = (($("#mo-runtime") || {}).value || "llama") === "custom";
  const row = $("#mo-custom-row");
  if (row) row.hidden = !isCustom;
  // per-kind inputs: winbox-bat takes bat/port, raw takes the entry
  const kind = ($("#mo-custom-kind") || {}).value || "script";
  const bat = $("#mo-custom-bat-fields");
  if (bat) bat.style.display = (isCustom && (kind === "script" || kind === "winbox-bat")) ? "contents" : "none";
  const raw = $("#mo-custom-raw");
  if (raw) raw.hidden = !(isCustom && kind === "raw");
}
on("#mo-runtime", "change", syncCustomRow);
on("#mo-custom-kind", "change", syncCustomRow);
// save-triggered daemon reload: poll until the backend reports completion
async function pollSwapReload(mid) {
  toast(`Reloading swap so ${mid} is usable…`, "info", 4000);
  const deadline = Date.now() + 90000;
  while (Date.now() < deadline) {
    await new Promise((res) => setTimeout(res, 2000));
    let st = null;
    try { st = await api("GET", "/api/swap/reload-status"); } catch (_) { continue; }
    if (st && !st.active && (st.done || st.error)) {
      if (st.error) { toast(`Swap reload failed: ${st.error}`, "bad", 9000); return; }
      const ok = st.done && st.done.running;
      toast(ok ? `Swap reloaded — ${mid} ready to load` : `Swap reload finished but daemon not healthy`, ok ? "ok" : "bad", 9000);
      return;
    }
  }
  toast("Swap reload still running (timed out waiting) — check Launch tab", "warn", 9000);
}
on("#model-cancel", "click", () => { modelFormLoad({}, false); const vc = $("#variants-card"); if (vc) vc.style.display = "none"; });
on("#mo-add-variant", "click", async () => {
  const list = $("#mo-variants-list");
  const n = list ? list.children.length : 0;
  const label = `config-${n+1}`;
  const card = await addVariantCard({label, servers:[], device_order:"", expose:{}});
  if (card) openVariantModal(card);
});
on("#mo-group", "change", async () => {
  const grp = $("#mo-group").value.trim();
  if (!grp) return;
  try {
    const g = await api("GET", `/api/groups`);
    const found = g.find(x => x.name === grp);
    if (!found || !(found.machines||[]).length) return;
    // build a temp model that pins to group's machines so renderModelServers selects them
    const cur = {
      model_id: $("#mo-id").value.trim(),
      name: $("#mo-name").value.trim(),
      base_path: $("#mo-path").value.trim(),
      servers: found.machines,
      device_order: "", // let renderModelServers auto-pick all GPUs for those machines
      group: grp,
    };
    // keep existing manual selections? For affinity we reset to group's full hardware
    renderModelServers(cur);
    toast(`Pinned to group ${grp}: ${found.machines.join(", ")}`, "ok");
  } catch (e) { toast(e.message, "bad"); }
});
let selectedModelId = null;
let selectedScanPath = null;

async function loadModels() {
  const body = $("#models-list");
  // only show the spinner on first load; refreshes update in place (no flicker)
  if (body && !body.querySelector(".arch-section") && !body.querySelector(".scan-model"))
    body.innerHTML = loadingSpinner("Loading models…");
  const models = await api("GET", "/api/models");
  // filename -> model_id map so scan rows reuse configured models' icons
  scanFileIconKey = {};
  for (const m of models) {
    const f = (m.base_path || "").split("/").pop();
    if (f && m.model_id) scanFileIconKey[f] = m.model_id;
  }
  // blank-id guard: legacy .yaml file would cause 405 on delete; auto-cleanup via backend
  const blanks = models.filter(m => !(m.model_id || "").trim());
  if (blanks.length) {
    const box = $("#model-test-results");
    if (box) box.innerHTML = `<p class="status-bad">Found ${blanks.length} blank model config(s) — removing…</p>`;
    try { await api("POST", "/api/models/cleanup", {}); } catch (e) { /* ignore */ }
    // reload without blanks
    const filtered = models.filter(m => (m.model_id || "").trim());
    if (filtered.length !== models.length) {
      // re-fetch clean list and recurse once
      return loadModels();
    }
  }
  body.innerHTML = "";
  const valid = models.filter(m => (m.model_id || "").trim());
  // group by architecture, then sort each group alphabetically by model_id
  const groups = new Map();
  for (const m of valid) {
    const arch = (m.architecture || "unknown").toLowerCase();
    if (!groups.has(arch)) groups.set(arch, []);
    groups.get(arch).push(m);
  }
  const sortedArchs = Array.from(groups.keys()).sort();
  const pendingIcons = [];
  for (const arch of sortedArchs) {
    const archModels = groups.get(arch).sort((a, b) =>
      (a.model_id || "").toLowerCase().localeCompare((b.model_id || "").toLowerCase()));
    const { sec, archBody } = makeArchSection(body, "models:" + arch, arch, archModels.length);
    for (const m of archModels) {
      const tr = document.createElement("div");
      tr.classList.add("scan-model");
      tr.dataset.modelId = m.model_id;
      if (selectedModelId === m.model_id) tr.classList.add("row-selected");
      const sub1 = `${escHtml((m.base_path || "").split("/").pop())}${m.group ? ` · group: ${escHtml(m.group)}` : ""} · servers: ${escHtml((m.servers || []).join(", ")) || "-"}${m.pinned ? ' · <span class="badge" style="background:var(--ok-dim);color:var(--ok)">pinned</span>' : ""}`;
      const sub2 = `${escHtml(((m.tensor_split_mode === "manual" ? "fit" : m.tensor_split_mode || "auto")) + " " + Object.entries(m.flags || {}).map(([k, v]) => `${k}=${v}`).join(" ").trim() || "-")}`;
      const sub3 = (m.variants||[]).length
        ? `<small>Additional config${(m.variants||[]).length>1?"s":""}: ${escHtml((m.variants||[]).map(v=>`${v.label}${(v.servers||[]).length?` (${(v.servers||[]).join(", ")})`:""}`).join(" | "))}</small>`
        : "";
      tr.innerHTML = `
      <div class="scan-main"><div class="scan-title">${modelIconHTML(m.model_id)}${escHtml(m.model_id)} ${(m.variants||[]).length ? `<span class="badge" style="background:var(--accent-dim);color:var(--accent)" title="${escHtml((m.variants||[]).map(v=>v.label).join(", "))}">+${(m.variants||[]).length} config${(m.variants||[]).length>1?"s":""}</span>` : ""} ${modelTagsHTML(m)}</div>
        <small>${sub1}</small>
        <small>${sub2}</small>
        ${sub3}</div>
      <div class="scan-model-actions">
        <button class="small" data-act="edit">Edit</button>
        <button class="small" data-act="check">Check</button>
        <button class="small" data-act="tune" title="Auto-tune: ctx, KV, MTP, ubatch — saves fastest >=20 tok/s">Tune</button>
        <button class="small" data-act="pin">${m.pinned ? "Unpin" : "Pin"}</button>
        <button class="small danger" data-act="delfiles">Delete files</button>
        <button class="small danger" data-act="delete">Delete</button>
      </div>`;
      tr.querySelector('[data-act="edit"]').onclick = () => {
        selectedModelId = m.model_id;
        body.querySelectorAll(".scan-model").forEach(r =>
          r.classList.toggle("row-selected", r.dataset.modelId === m.model_id));
        modelFormLoad(m, true);
      };
      tr.querySelector('[data-act="check"]').onclick = (e) => testModel(m.model_id, e.currentTarget);
      const tuneBtn = tr.querySelector('[data-act="tune"]');
      if (tuneBtn) tuneBtn.onclick = (e) => tuneStart(m.model_id, e.currentTarget);
      tr.querySelector('[data-act="delfiles"]').onclick = async (e) => {
        const btn = e.currentTarget;
        if (!armed(btn, "Delete files")) return;
        btn.disabled = true; btn.textContent = "deleting…";
        try {
          const r = await api("DELETE", `/api/models/${encodeURIComponent(m.model_id)}/file?delete_file=true`, {});
          const del = (r.deleted || []).map(p => p.split("/").pop()).join(", ");
          toast(r.errors && r.errors.length
            ? `Delete files failed: ${r.errors.join(" | ")}`
            : `Deleted files for ${m.model_id}: ${del || "none found"}${r.config_removed ? " + config removed" : ""}`,
            r.errors && r.errors.length ? "bad" : "ok");
        } catch (err) { toast(`Delete files failed: ${err.message}`, "bad"); }
        btn.disabled = false; btn.textContent = "Delete files";
        await loadModels();
        runScan(true);  // files changed → re-sync the Source list
      };
      tr.querySelector('[data-act="pin"]').onclick = async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          const next = !m.pinned;
          await api("POST", `/api/models/${encodeURIComponent(m.model_id)}/pin`, { pinned: next });
          toast(`${m.model_id} ${next ? "pinned" : "unpinned"}`, "ok");
          await loadModels();
        } catch (err) { toast(`Pin failed: ${err.message}`, "bad"); btn.disabled = false; }
      };
      tr.querySelector('[data-act="delete"]').onclick = async (e) => {
        const btn = e.currentTarget;
        if (!armed(btn, "Delete")) return;
        btn.disabled = true; btn.textContent = "deleting…";
        try {
          await api("DELETE", `/api/models/${encodeURIComponent(m.model_id)}`);
          toast(`Deleted model ${m.model_id}`, "ok");
          if (selectedModelId === m.model_id) selectedModelId = null;
          await loadModels();
        } catch (err) {
          toast(`Delete failed: ${err.message}`, "bad");
          btn.disabled = false; btn.textContent = "Delete";
        }
      };
      /* click empty space of a row -> select/highlight it so the user
         sees which model they're configuring or deleting */
      tr.addEventListener("click", (ev) => {
        if (ev.target.closest("button")) return;
        selectedModelId = (selectedModelId === m.model_id) ? null : m.model_id;
        body.querySelectorAll(".scan-model").forEach(r =>
          r.classList.toggle("row-selected", r.dataset.modelId === selectedModelId));
        if (selectedModelId) modelFormLoad(m, true);
      });
      archBody.appendChild(tr);
      if (modelIconCache[m.model_id] === undefined) pendingIcons.push({key: m.model_id});
    }
    body.appendChild(sec);
  }
  if (pendingIcons.length) resolveModelIconsBatch(pendingIcons);
}

/* keep-warm active */
async function loadActiveModels() {
  const box = $("#active-models");
  if (!box) return;
  try {
    const resp = await api("GET", "/api/swap/loaded");
    const loaded = resp.loaded || [];
    if (!resp.running) { box.innerHTML = `<p class="hint">Swap not running</p>`; return; }
    if (!loaded.length) { box.innerHTML = `<p class="hint">No models loaded (they stay loaded until you evict — never via timeout)</p>`; return; }
    box.innerHTML = loaded.map(id=>`<div class="row" style="justify-content:space-between;align-items:center;padding:6px 8px;border-bottom:1px solid var(--border-soft)"><span><span class="badge" style="background:var(--ok-dim);color:var(--ok)">loaded</span> ${escHtml(id)}</span><button class="small danger" data-evict="${escHtml(id)}">Evict</button></div>`).join("");
    box.querySelectorAll("[data-evict]").forEach(btn=>{
      btn.onclick = async () => {
        const id = btn.dataset.evict;
        if (!armed(btn, "Evict")) return;
        btn.disabled = true; btn.textContent = "evicting…";
        try { await api("POST", `/api/swap/evict/${encodeURIComponent(id)}`, {}); toast(`Evicted ${id}`, "ok"); loadActiveModels(); } catch(e){ toast(e.message,"bad"); btn.disabled=false; btn.textContent="Evict"; }
      };
    });
  } catch (e) { box.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`; }
}
on("#evict-all", "click", async (e)=>{
  const btn = e.currentTarget;
  if (!armed(btn, "Evict all")) return;
  btn.disabled = true; btn.textContent = "evicting…";
  try { await api("POST", "/api/swap/evict-all", {}); toast("Evicted all", "ok"); loadActiveModels(); } catch(err){ toast(err.message,"bad"); }
  btn.disabled = false; btn.textContent = "Evict all";
});
// refresh active models when entering Launch tab
const _origLaunch = typeof loadLaunch === "function" ? loadLaunch : null;
const _origTabHandler = document.querySelectorAll("nav button");
// hook via tab click already calls loadLaunch; also poll active on that tab
on('nav button[data-tab="launch"]', "click", () => setTimeout(loadActiveModels, 300));

const escHtml = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const _MODEL_TAG_STYLE = {
  chat:      "background:var(--accent-dim);color:var(--accent)",
  vision:    "background:#3b2a5a;color:#d7c4ff",
  speech:    "background:#4a2f16;color:#ffd39b",
  embedding: "background:#123f3a;color:#9ff0df",
  decision:  "background:var(--ok-dim);color:var(--ok)",
};
function modelTagsHTML(m) {
  const tags = (m && m.model_tags) ||
    ((m && m.decision_type) ? ["decision"] : ["chat"]);
  return (tags || []).map(t =>
    `<span class="badge" style="${_MODEL_TAG_STYLE[t] || ""}" title="${escHtml(t)} model">${escHtml(t)}</span>`
  ).join(" ");
}

async function testModel(modelId, btn) {
  console.log("[ui] check click", modelId);
  const box = $("#model-test-results");
  if (!box) { toast("UI is stale — hard-refresh with Ctrl+Shift+R and retry.", "bad"); return; }
  box.innerHTML = `<p>Checking ${escHtml(modelId)}…</p>`;
  // fetch directly (not api()): the report body matters on failure too
  try {
    const res = await fetch(`/api/models/${encodeURIComponent(modelId)}/test`, {
      method: "POST", headers: { "Content-Type": "application/json" },
    });
    const r = await res.json();
    const items = (r.issues || []).map(i =>
      `<li class="${i.level === "error" ? "status-bad" : "status-warn"}">[${i.level}] ${escHtml(i.msg)}</li>`).join("");
    box.innerHTML = `<p class="${r.ok ? "status-ok" : "status-bad"}">Check ${escHtml(modelId)}: ${r.ok ? "OK" : "FAILED"}</p>`
      + `<p><small>--device: ${escHtml(r.devices || "-")}</small></p>`
      + (r.fit_targets ? `<p><small>--fit-target: ${escHtml(r.fit_targets)}</small></p>` : "")
      + (items ? `<ul>${items}</ul>` : "<p>no issues found</p>");
  } catch (err) {
    box.innerHTML = `<p class="status-bad">check ${escHtml(modelId)} failed: request error</p><pre></pre>`;
    box.querySelector("pre").textContent = err.message;
  }
}

/* ---- auto-tune: ONE button. Saves current form inputs as the config,
   applies safe defaults, math-estimates max ctx, live-verifies down to
   >=20 tok/s (MTP on iff faster), saves winner.
   Hardware MUST be selected in the form (servers + GPU chips). */
function formHardware() {
  const chipList = $("#mo-servers-chip-list");
  const hw = new Set();
  if (chipList) chipList.querySelectorAll("input[type=checkbox]:checked").forEach(cb => hw.add(cb.value));
  const machines = new Set();
  hw.forEach(c => { const { machine } = parseChip(c); if (machine) machines.add(machine); });
  const flags = readFlags();
  return {
    base_path: $("#mo-path").value.trim(),
    servers: Array.from(machines),
    device_order: Array.from(hw).join(","),
    mmproj: flags["mmproj"] || "",
  };
}

let _tuneTimer = null;
async function tuneStart(modelId, btn) {
  const box = $("#model-test-results");
  if (!box) { toast("UI stale — hard-refresh", "bad"); return; }
  // single click starts (no two-click arm: Tune IS the confirm)
  box.innerHTML = `<p>Tune ${escHtml(modelId)} starting… (restarts RPC peers!)</p>`;
  try {
    // no target_tps: server picks topology default (25 local, 20 RPC)
    await api("POST", `/api/models/${encodeURIComponent(modelId)}/tune/start`, { try_mtp_off: true });
  } catch (err) { box.innerHTML = `<p class="status-bad">Tune failed to start: ${escHtml(err.message)}</p>`; return; }
  if (_tuneTimer) clearInterval(_tuneTimer);
  _tuneTimer = setInterval(async () => {
    try {
      const s = await api("GET", `/api/models/${encodeURIComponent(modelId)}/tune/status`);
      const log = (s.log || []).slice(-15).map(l => escHtml(l)).join("\n");
      const w = s.winner ? `ctx=${s.winner["ctx-size"]} kv=${s.winner.kv} mtp=${s.winner.mtp}${s.winner.mtp_n ? "/n" + s.winner.mtp_n : ""} split=${s.winner.split || "fit"} ub=${s.winner.ubatch} fa=${s.winner.flash} ${s.winner.tps} tok/s headroom=${s.winner.min_free_gb ?? "?"}GB ${s.winner.safe ? "SAFE" : "UNSAFE"}` : "";
      box.innerHTML = `<p>Tune ${escHtml(modelId)}: <b>${escHtml(s.state)}</b>`
        + (s.winner ? ` — WINNER ${escHtml(w)} (saved)` : "")
        + (s.detail ? ` — ${escHtml(s.detail)}` : "")
        + `</p><pre>${log}</pre>`
        + (s.state === "running" ? "" : `<div class="row"><button class="small" id="tune-reload">Reload models</button></div>`);
      if (s.state !== "running") {
        clearInterval(_tuneTimer); _tuneTimer = null;
        const rb = $("#tune-reload");
        if (rb) rb.onclick = () => loadModels();
        if (s.ok && s.winner) toast(`Tuned ${modelId}: ctx ${s.winner["ctx-size"]} split ${s.winner.split || "fit"} ub ${s.winner.ubatch} ${s.winner.tps} tok/s`, "ok");
      }
    } catch (err) { /* keep polling */ }
  }, 5000);
}

on("#model-tune", "click", async (e) => {
  // NEW-model flow: save current inputs as the config first, then tune it.
  // (skip the Save two-click arm — Tune is explicit enough)
  const mid = await saveModelForm(e.currentTarget, true);
  if (!mid) return;  // validation failed, toast already shown
  tuneStart(mid, null);
});

/* ---- device-order preview: show the resolved --device token chain as
   chips are clicked, mirroring the backend _map_devices/_vram_first_key
   logic (master GPUs keep native tokens, each peer GPU/RAM becomes its
   own RPC<N> numbered in --rpc order; vram-first re-sorts output). ---- */
function chipIdx(r){ const d=(r||"").replace(/\D/g,""); return d ? parseInt(d,10) : 0; }

function buildDeviceOrderTokens(chips, machines, policy){
  const byName = {};
  machines.forEach(m => byName[m.name] = m);
  const masterName = (machines.find(m => m.role === "master") || machines[0] || {}).name || "";
  // peers in --rpc order = first appearance of a peer chip
  const peers = [];
  chips.forEach(c => {
    const {machine: mn} = parseChip(c);
    if (mn && mn !== masterName && !peers.includes(mn)) peers.push(mn);
  });
  // RPC numbering per peer: selected GPUs by index, then RAM last
  const rpcOf = {}; let n = 0;
  peers.forEach(pn => {
    const mac = byName[pn] || {};
    const pref = gpuPrefix(mac.gpu_vendor);
    const gpus = chips
      .map(c => parseChip(c))
      .filter(p => p.machine === pn && p.resource !== "RAM")
      .map(p => p.resource)
      .sort((a, b) => chipIdx(a) - chipIdx(b));
    gpus.forEach(r => { rpcOf[pn + "|" + r] = "RPC" + (n++); });
    if (chips.some(c => c === pn + "-RAM")) rpcOf[pn + "|RAM"] = "RPC" + (n++);
  });
  // tokens in chip order
  const out = [];
  const seen = new Set();
  chips.forEach(c => {
    const {machine: mn, resource: res} = parseChip(c);
    if (!mn) { if (!seen.has(c)) { seen.add(c); out.push({token: c, machine: "", resource: res}); } return; }
    if (mn === masterName) {
      if (res === "RAM") return;               // host RAM is implicit
      const key = "M|" + res;
      if (!seen.has(key)) { seen.add(key); out.push({token: res, machine: mn, resource: res, host: true}); }
      return;
    }
    const key = "P|" + mn + "|" + res;
    if (!seen.has(key)) {
      seen.add(key);
      out.push({token: rpcOf[mn + "|" + res] || "?", machine: mn, resource: res});
    }
  });
  if (policy === "vram-first") {
    // mirrors _vram_first_key: VRAM tier before RAM; host leads; then
    // machine memory desc (VRAM for GPUs, RAM for RAM); then index
    const vram = mn => ((byName[mn] || {}).detected || {}).vram_total_gb || 0;
    const ram  = mn => ((byName[mn] || {}).detected || {}).ram_total_gb || 0;
    const tier = t => (t.resource === "RAM") ? 1 : 0;
    out.sort((a, b) => {
      const ta = tier(a), tb = tier(b);
      if (ta !== tb) return ta - tb;
      const ha = a.host ? 0 : 1, hb = b.host ? 0 : 1;
      if (ha !== hb) return ha - hb;
      const va = ta ? ram(a.machine) : vram(a.machine);
      const vb = tb ? ram(b.machine) : vram(b.machine);
      if (vb !== va) return vb - va;
      const ia = chipIdx(a.token), ib = chipIdx(b.token);
      if (ia !== ib) return ia - ib;
      return a.token < b.token ? -1 : (a.token > b.token ? 1 : 0);
    });
  }
  return out;
}

function renderDeviceOrderPreview(container, machines){
  if (!container) return;
  let host = container.querySelector(".device-order-preview");
  if (!host) {
    host = document.createElement("div");
    host.className = "device-order-preview";
    container.appendChild(host);
  }
  const policySel = $("#mo-order-policy");
  const policy = policySel ? policySel.value : "as-selected";
  const chips = Array.from(container._selectedHardware || []);
  const tokens = buildDeviceOrderTokens(chips, machines, policy);
  const label = policy === "vram-first"
    ? "--device order (vram-first: master GPUs, then peers by VRAM, RAM last)"
    : "--device order (as-clicked)";
  const pills = tokens.map(t =>
    `<span class="dev-pill${t.host ? " dev-host" : ""}${t.resource === "RAM" ? " dev-ram" : ""}">`
    + `<strong>${escHtml(t.token)}</strong><small>${escHtml(t.machine || "local")}</small></span>`);
  const body = tokens.length
    ? pills.join('<i class="fa-solid fa-arrow-right dev-arrow"></i>')
    : '<span class="hint">select hardware chips above — the order shows here live</span>';
  host.innerHTML = `<div class="dev-order-label">${escHtml(label)}</div><div class="dev-pills">${body}</div>`;
}

async function renderModelServers(m) {
  const chipList = $("#mo-servers-chip-list");
  const modelServers = new Set(m.servers || []);
  let machines = [];
  try { machines = await api("GET", "/api/machines"); }
  catch (_) { chipList.innerHTML = '<span class="status-bad">machines unavailable</span>'; return; }

  let selectedHardware = new Set();
  if (m.device_order) {
    m.device_order.split(",").forEach(d => selectedHardware.add(d.trim()));
  } else if (modelServers.size) {
    for (const mac of machines) {
      if (modelServers.has(mac.name)) {
        const d = mac.detected || {};
        (d.gpu_names || []).forEach((_, i) => selectedHardware.add(`${mac.name}-${gpuPrefix(mac.gpu_vendor)}${i}`));
        if (d.cores) selectedHardware.add(`${mac.name}-RAM`);
      }
    }
  }

  chipList.innerHTML = machines.map(mac => {
    const d = mac.detected || {};
    const gpus = d.gpu_names || [];
    const pref = gpuPrefix(mac.gpu_vendor);
    const hasRAM = d.ram_total_gb && d.ram_total_gb > 0;
    const ramGB = hasRAM ? ramChipGB(d.ram_total_gb) : 0;

    let gpuCheckboxes = gpus.map((gpu, i) => {
      const id = `${mac.name}-${pref}${i}`;
      const checked = selectedHardware.has(id) ? "checked" : "";
      return '<label class="hw-chip"><input type="checkbox" value="' + id + '" ' + checked + ' data-machine="' + mac.name + '"><span class="chip-name">' + escHtml(gpu) + '</span><span class="chip-sub">' + pref + i + '</span></label>';
    }).join("");

    let ramCheckbox = "";
    if (hasRAM) {
      const id = `${mac.name}-RAM`;
      const checked = selectedHardware.has(id) ? "checked" : "";
      ramCheckbox = '<label class="hw-chip ram-chip"><input type="checkbox" value="' + id + '" ' + checked + ' data-machine="' + mac.name + '"><span class="chip-name">RAM (' + ramGB + ' GB)</span><span class="chip-sub">~80% of ' + d.ram_total_gb + ' GB</span></label>';
    }

    return '<div class="machine-hw-group"><div class="machine-hw-header">' + machineGlyph(mac, "hw-server-icon") + '<strong>' + mac.name + '</strong> <small>' + mac.ip + '</small></div><div class="machine-hw-chips">' + gpuCheckboxes + ramCheckbox + '</div></div>';
  }).join("");

  chipList._selectedHardware = selectedHardware;
  chipList._machinesData = machines;
  chipList.querySelectorAll("input[type=checkbox]").forEach(cb => {
    cb.onchange = () => {
      if (cb.checked) selectedHardware.add(cb.value);
      else selectedHardware.delete(cb.value);
      // sync card visual
      const chip = cb.closest('.hw-chip, .ram-chip');
      if (chip) chip.classList.toggle('active', cb.checked);
      updateServersFromHardware(selectedHardware, machines, chipList);
      try { renderDeviceOrderPreview(chipList, machines); }
      catch (e) { console.warn("[ui] device-order preview failed", e); }
    };
  });
  // initial sync for pre-checked (selectedHardware)
  syncAllHwChips();

  updateServersFromHardware(selectedHardware, machines, chipList);
  try { renderDeviceOrderPreview(chipList, machines); }
  catch (e) { console.warn("[ui] device-order preview failed", e); }
}

/* Hardware chips are "<machine>-<resource>" (e.g. "aibox1-CUDA0",
   "box2-RAM"). Machine names may themselves contain hyphens, so always
   split on the LAST hyphen -- mirroring _parse_chip() on the backend.
   One grammar, parsed the same way on both sides. */
function parseChip(hw) {
  const i = (hw || "").lastIndexOf("-");
  if (i < 0) return { machine: "", resource: hw || "" };
  return { machine: hw.slice(0, i), resource: hw.slice(i + 1) };
}

function updateServersFromHardware(selectedHardware, machines, chipList) {
  const machineNames = new Set();
  selectedHardware.forEach(hw => {
    machineNames.add(parseChip(hw).machine);
  });
  
  let hiddenInput = $("#mo-servers-hidden");
  if (!hiddenInput) {
    hiddenInput = document.createElement("input");
    hiddenInput.type = "hidden";
    hiddenInput.id = "mo-servers-hidden";
    hiddenInput.name = "servers";
    chipList.parentNode.insertBefore(hiddenInput, chipList);
  }
  hiddenInput.value = Array.from(machineNames).join(",");
}


/* ---------------- engine manifest (settings engine + ui_manifest) -------
   GET /api/settings returns {engine, ui_manifest{labels, hidden_panels,
   hidden_tabs, model_editor{sections}, flag_presets, launch, downloads},
   ui_hints{...same view, deprecated shim}}. The engine adapter OWNS the
   vocabulary — no engine flag lists are hardcoded here (AUDIT-T6 §1.5).
   applyEngineHints is now a manifest renderer: sections/panels/tabs are
   gated from the manifest, not per-element hardcoded (Cards 10/11 emit
   from model_editor.sections; until they land, the template's gated
   nodes consult manifest.hidden_panels / hidden_tabs). */

/* DEC-10 (T4-G10): manifest accessors — every gated surface asks the
   ACTIVE engine's ui_manifest, never a hardcoded engine-name list. The
   manifest is the complete field inventory; a surface listed there is
   native vocabulary (show), absent = foreign (hidden-not-translated). */
function engineManifest() {
  const s = appSettings || {};
  return (s.ui_manifest && Object.keys(s.ui_manifest).length)
    ? s.ui_manifest : (s.ui_hints || {});
}
/* does the active engine's model_editor surface include `secId`? */
function manifestHasSection(secId) {
  const secs = ((engineManifest().model_editor || {}).sections) || [];
  return secs.some(sec => sec && sec.id === secId);
}
/* llama.cpp-only panels the active engine hides */
function manifestHiddenPanels() {
  return engineManifest().hidden_panels || [];
}
function applyEngineHints(s) {
  if (!s) return;
  const engine = s.engine || "llama_cpp";
  const manifest = s.ui_manifest || {};
  // legacy shim view: only read when the manifest itself is missing
  // (older backend / stale cache) so the payload's ui_hints stays unused
  const hints = Object.keys(manifest).length ? manifest : (s.ui_hints || {});
  // engine-owned vocab signals from the manifest (launch.mode + the
  // editor sections list) — engine-name fallback only when the manifest
  // itself is missing (stale cache / older backend)
  const sections = ((hints.model_editor || {}).sections) || [];
  const launchMode = ((hints.launch || {}).mode) || "rpc_cluster";
  const hidden = hints.hidden_panels || [];
  // DEC-12: the Launch tab renders engine-native views from the
  // manifest's launch.mode (the adapter's launch semantics, DEC-06) —
  // no engine-name comparisons. rpc_cluster keeps the llama.cpp copy
  // (RPC peers + per-model grid).
  document.querySelectorAll("[data-launch-view]").forEach(el => {
    el.hidden = el.dataset.launchView !== launchMode;
  });
  // llama.cpp-only panels hide when the active engine lists them
  document.querySelectorAll("[data-panel]").forEach(el => {
    el.hidden = hidden.includes(el.dataset.panel);
  });
  // engine-exclusive test tabs hide the same way (nav button + section)
  // — e.g. the Audio tab is llama.cpp-only (G-8). The Access button is
  // EXCLUDED from manifest control: its visibility is trust-gated
  // (accessGateCheck / loadAccess), not engine-gated — without this
  // exclusion a settings load re-unhid it for restricted users.
  const hiddenTabs = hints.hidden_tabs || [];
  document.querySelectorAll("nav button[data-tab]").forEach(el => {
    if (el.dataset.tab === "access") return;  // trust-gated, not engine-gated
    el.hidden = hiddenTabs.includes(el.dataset.tab);
  });
  document.querySelectorAll("section.tab[id^='tab-']").forEach(el => {
    const name = el.id.slice(4);
    if (name === "access") {
      // trust-gated (accessGateCheck), never engine-affected — an
      // engine manifest must not resurrect a hidden Access tab
      return;
    }
    if (hiddenTabs.includes(name)) {
      el.hidden = true;
      el.classList.remove("active");
      document.querySelectorAll(`nav button[data-tab="${name}"]`).forEach(b => b.classList.remove("active"));
    } else {
      el.hidden = false;
    }
  });
  // engine-exclusive panels show only for their engine
  document.querySelectorAll("[data-engine]").forEach(el => {
    el.hidden = el.dataset.engine !== engine;
  });
  // DEC-10 (T4-G3): the model editor's surfaces render FROM the
  // manifest's model_editor.sections — a surface the active engine
  // doesn't list hides. Panels above already gate via hidden_panels.
  const activeSecs = sections.map(sec => sec && sec.id).filter(Boolean);
  if (activeSecs.length) {
    document.querySelectorAll("[data-editor-section]").forEach(el => {
      el.hidden = !activeSecs.includes(el.dataset.editorSection);
    });
  }
  // DEC-11 (T4-G5): the Downloads tab renders ONLY the active engine's
  // pane — the manifest's downloads.formats drives it, no engine-name
  // comparisons. Single-format engines hide the format toggle entirely
  // (nothing to choose — a hidden format never reaches POST and can't
  // 409); engines listing both keep the chips. hfFormat is pinned to
  // the engine's format so the first search asks for the right one.
  const dlFormats = ((hints.downloads || {}).formats) || [];
  if (dlFormats.length) {
    if (dlFormats.length === 1) {
      const only = dlFormats[0] === "hf" ? "safetensors" : dlFormats[0];
      const chips = $("#hf-fmt-chips");
      if (chips) chips.parentElement.style.display = "none";
      if (hfFormat !== only) hfSetFormat(only);
      document.querySelectorAll("#hf-fmt-chips .hw-chip").forEach(b => {
        b.hidden = b.dataset.fmt !== only;
        b.classList.toggle("active", b.dataset.fmt === only);
      });
    } else {
      const chips = $("#hf-fmt-chips");
      if (chips) chips.parentElement.style.display = "";
      document.querySelectorAll("#hf-fmt-chips .hw-chip").forEach(b => {
        b.hidden = !dlFormats.includes(
          b.dataset.fmt === "safetensors" ? "hf" : (b.dataset.fmt || "gguf"));
      });
    }
    // custom-link pane speaks the engine's vocabulary: llama.cpp points
    // at single .gguf files.
    const dlHint = $("#dl-pane-custom p.hint");
    if (dlHint) dlHint.textContent = "Paste an hf:// link (e.g. hf://orcarouter/Repo/file.gguf — split models download all shards together). The file streams straight to the store location on disk; the HF cache is bypassed entirely.";
    const dlInput = $("#dl-link");
    if (dlInput) dlInput.placeholder = "hf://orcarouter/Qwen3.8-27B-Uncensored-GGUF/Qwen3.8-27B-Uncensored-F16-00001-of-00002.gguf";
  }
  // relabels (server / peers / probe) come from the adapter's labels
  document.querySelectorAll("[data-engine-label]").forEach(el => {
    const lbl = (hints.labels || {})[el.dataset.engineLabel];
    if (lbl) el.textContent = lbl;
  });
  const startAll = $("#start-all");
  if (startAll) {
    startAll.textContent = "Start All";
    startAll.title = "Start RPC servers on every machine, then llama-swap";
  }
  renderFlagPresets();
}

/* Preset chips in the flags editor, built from ui_manifest.flag_presets.
   llama.cpp: click adds a generic flag row. */
function renderFlagPresets() {
  const box = $("#flag-presets");
  if (!box) return;
  // DEC-02: presets come from the engine's ui_manifest (the legacy
  // ui_hints payload key is a deprecated shim — Card 15 retires it)
  const src = (appSettings && (appSettings.ui_manifest || appSettings.ui_hints)) || {};
  const presets = src.flag_presets || {};
  const names = Object.keys(presets);
  if (!names.length) { box.hidden = true; box.innerHTML = ""; return; }
  box.hidden = false;
  box.innerHTML = '<small class="hint" style="flex-basis:100%">presets from the active engine — click to add</small>'
    + names.map(n => {
      const p = presets[n] || {};
      const note = p.note ? ` title="${escHtml(p.note)}"` : "";
      return `<button type="button" class="small flag-preset" data-preset="${escHtml(n)}"${note}>${escHtml(p.flag || n)}</button>`;
    }).join("");
  box.querySelectorAll(".flag-preset").forEach(btn => {
    btn.onclick = () => {
      const p = presets[btn.dataset.preset] || {};
      const flag = String(p.flag || "").replace(/^--/, "");
      if (!flag) return;
      addFlagRow(flag, "");
    };
  });
}


/* ---------------- on page load ---------------- */
window.addEventListener("DOMContentLoaded", async () => {
  // load persisted accordion state in the background (don't block first paint)
  loadArchPersisted();
  const dashBtn = document.querySelector('nav button[data-tab="dashboard"]');
  if (dashBtn) dashBtn.click();
  getAppSettings().then(s => { applyEngineHints(s); }).catch(() => {});
  // mode-save round-trip: an Access-tab save reloaded us — re-open the
  // tab onto fresh data so the operator lands where they were working
  try {
    if (sessionStorage.getItem("acc-mode-saved") === "1") {
      sessionStorage.removeItem("acc-mode-saved");
      switchToTab("access");
    }
  } catch (_) {}
  // key-by-URL adoption: /?key=sk-… stores the key once and cleans the
  // address bar — lets the operator hand themselves a link when the tab
  // is locked out (no tab UI needed to adopt)
  try {
    const qs = new URLSearchParams(window.location.search);
    const k = (qs.get("key") || "").trim();
    if (k) {
      setAccessKey(k);
      qs.delete("key");
      const clean = qs.toString();
      history.replaceState(null, "", window.location.pathname +
        (clean ? "?" + clean : ""));
      setTimeout(() => window.location.reload(), 150);
    }
  } catch (_) {}
  // web-login identity: cookie resolves to an access key — no manual
  // key management needed for humans. No identity + logins exist →
  // login modal (session cookie keeps it across reloads/restarts).
  try {
    const me = await api("GET", "/api/auth/me").catch(() => null);
    // login-first UX: a login modal appears unless the identity comes
    // from a cookie SESSION (user) or the loopback console. A bare
    // localStorage key still works (api() attaches it) but doesn't skip
    // the login prompt — humans sign in; keys are for API clients.
    if (me && me.needs_setup) {
      // Fresh install: no login and no access key yet. Show the create-admin
      // form instead of an unusable sign-in box.
      showLogin(true, true);
    } else if (me && me.setup_wizard_required) {
      // Existing admin + required walkthrough (including the forced test
      // flag). This must win over the bare-key login prompt so testing and
      // first-run storage setup are not hidden behind a sign-in box.
      showSetupWizard(2);
    } else if (me && me.has_logins && !me.user) {
      showLogin(true, false);
    }
    window.__me = me || null;
    _applyFeatureTabs(me);
    renderLoginChip(me);
  } catch (_) {}
  // Access-tab gating at boot: whoami fires NOW (not only on tab click)
  // so a view-scoped/foreign client never rests on a restored Access tab
  // — including one resurrected by the browser's back-forward cache on
  // refresh. Runs again on every bfcache restore to keep it honest.
  accessGateCheck();
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) accessGateCheck();
  });
});/* scan */


on("#login-go", "click", doLogin);
on("#login-setup", "click", doBootstrap);
wireKeyEditorChips();
/* ---------------- web login (vault-backed, cookie session) --------- */
function showLogin(force, setupMode) {
  const m = $("#login-modal");
  if (!m) return;
  const setup = Boolean(setupMode);
  const title = $("#login-title");
  if (title) title.innerHTML = setup
    ? '<i class="fa-solid fa-user-plus"></i> Create admin account'
    : '<i class="fa-solid fa-right-to-bracket"></i> Sign in';
  const hint = $("#login-hint");
  if (hint) hint.textContent = setup
    ? "This farm has no account yet. Create the first admin account to sign in and manage access keys."
    : "Your login maps to an access key — model visibility and admin powers follow it.";
  const go = $("#login-go"), sb = $("#login-setup");
  if (go) go.style.display = setup ? "none" : "";
  if (sb) sb.style.display = setup ? "" : "none";
  m.classList.remove("hidden");
  // MODALITY: while sign-in is up the user must not interact with
  // anything else — page inert for pointer AND keyboard
  document.body.classList.add("login-locked");
  const u = $("#login-user");
  if (u) setTimeout(() => u.focus(), 50);
  // focus trap: Tab cycles inside the dialog only
  m._trap = (e) => {
    if (e.key !== "Tab") return;
    const f = [...m.querySelectorAll(
      "button, input, select, a[href]")].filter(x => !x.hidden);
    if (!f.length) return;
    const first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      last.focus(); e.preventDefault();
    } else if (!e.shiftKey && document.activeElement === last) {
      first.focus(); e.preventDefault();
    }
  };
  m.addEventListener("keydown", m._trap);
}
function _hideLoginModal() {
  const m = $("#login-modal");
  if (m) {
    m.classList.add("hidden");
    if (m._trap) m.removeEventListener("keydown", m._trap);
  }
  document.body.classList.remove("login-locked");
}

function renderLoginChip(me) {
  const chip = $("#login-chip");
  if (!chip) return;
  if (me && me.name) {
    chip.innerHTML = `<div class="login-chip-row">
      <i class="fa-solid fa-user-shield"></i>
      <span class="login-chip-name">${escHtml(me.name)}${me.admin ? " · admin" : ""}</span>
      <button type="button" class="login-chip-logout" id="sidebar-logout" title="Logout" aria-label="Logout"><i class="fa-solid fa-right-from-bracket"></i><span>Logout</span></button>
    </div>`;
    chip.style.display = "flex";
    $("#sidebar-logout")?.addEventListener("click", doLogout);
  } else {
    chip.style.display = "none";
  }
}

async function doLogout() {
  try { await api("POST", "/api/auth/logout", {}); } catch (_) {}
  for (const k of ["ui-theme-family", "ui-theme-mode", "ui-ribbons-mode",
                   "ui-ribbons", "ui-theme-random", "theme-genre"]) {
    localStorage.removeItem(k);
  }
  setFarmSession("");
  window.location.href = "/";
}

async function doLogin() {
  const u = $("#login-user")?.value.trim();
  const p = $("#login-pass")?.value || "";
  const err = $("#login-err");
  const btn = $("#login-go");
  try {
    if (btn) btn.disabled = true;
    const lr = await api("POST", "/api/auth/login", { username: u, password: p });
    if (lr && lr.session) setFarmSession(lr.session);
    // old localStorage API key would shadow the cookie session
    setAccessKey("");
    // verify the cookie actually landed BEFORE reloading — Firefox
    // HTTPS-only upgrades / cookie denials would otherwise loop
    const me = await api("GET", "/api/auth/me");
    if (me.logged_in) {
      $("#login-modal")?.classList.add("hidden");
      window.location.reload();
    } else {
      throw new Error(
        `sign-in did not stick (cookie not accepted — ` +
        `check HTTPS-Only mode / cookie settings for this host)`);
    }
  } catch (e) {
    if (err) { err.textContent = e.message; err.hidden = false; }
    if (btn) btn.disabled = false;
  }
}

function loginSubmit() {
  const setup = $("#login-setup") &&
    $("#login-setup").style.display !== "none";
  return setup ? doBootstrap() : doLogin();
}

async function doBootstrap() {
  const u = $("#login-user")?.value.trim();
  const p = $("#login-pass")?.value || "";
  const err = $("#login-err");
  const btn = $("#login-setup");
  if (!u) {
    if (err) { err.textContent = "Choose a username"; err.hidden = false; }
    return;
  }
  if (p.length < 8) {
    if (err) {
      err.textContent = "Password must be at least 8 characters";
      err.hidden = false;
    }
    return;
  }
  try {
    if (btn) btn.disabled = true;
    const br = await api("POST", "/api/auth/bootstrap", {
      username: u, password: p, key_name: u,
    });
    if (br && br.session) setFarmSession(br.session);
    setAccessKey("");
    $("#login-modal")?.classList.add("hidden");
    window.location.reload();
  } catch (e) {
    if (err) { err.textContent = e.message; err.hidden = false; }
    if (btn) btn.disabled = false;
    // A race (or another admin) may have completed setup meanwhile —
    // switch the modal back to normal sign-in.
    const me = await api("GET", "/api/auth/me").catch(() => null);
    if (me && !me.needs_setup) showLogin(true, false);
  }
}

/* ---------------- first-run setup walkthrough -------------------- */
let _setupState = null;
let _setupKey = "";
let _setupModel = "";
async function _localMachineName() {
  try {
    const ms = await api("GET", "/api/machines");
    const arr = Array.isArray(ms) ? ms : (ms.machines || []);
    const m = arr.find(x => x.is_local || x.role === "master") || arr[0];
    return m ? m.name : "";
  } catch (_) { return ""; }
}
function syncSetupStorageFields() {
  const mode = $("#setup-storage-mode")?.value || "shared";
  const shared = $("#setup-shared-fields");
  const sync = $("#setup-sync-fields");
  if (shared) shared.hidden = mode !== "shared";
  if (sync) sync.hidden = mode !== "sync";
}
const _SETUP_STEPS = [2, 3, 4, 5, 6, 7, 8];
function setupStep(n) {
  for (const i of _SETUP_STEPS) {
    const el = $(`#setup-step-${i}`);
    if (el) el.hidden = i !== n;
  }
  const back = $("#setup-back"), next = $("#setup-next");
  const finish = $("#setup-finish");
  if (back) back.style.display = n > 2 ? "" : "none";
  if (next) {
    next.style.display = n < 8 ? "" : "none";
    next.textContent = n === 2 ? "Save & continue" : "Continue";
  }
  if (finish) finish.style.display = n === 8 ? "" : "none";
  const machines = $("#setup-machines");
  if (machines) machines.style.display = "none";
  $$("#setup-steps .setup-step").forEach((el) => {
    const s = Number(el.dataset.step || 0);
    el.classList.toggle("active", s === n);
    el.classList.toggle("done", s < n);
  });
  const err = $("#setup-err");
  if (err) { err.hidden = true; err.textContent = ""; }
  if (n === 3) { loadReadiness(true).catch(() => {}); }
  if (n === 4) { loadSetupRecipes().catch(() => {}); }
  if (n === 5) { loadSetupAccess().catch(() => {}); }
  if (n === 6) { loadSetupAddons().catch(() => {}); }
  if (n === 7) { loadSetupAssistantStatus().catch(() => {}); }
  if (n === 8) { finishSetupReady().catch(() => {}); }
  api("POST", "/api/onboarding/mark", { event: `setup_step_${n}` }).catch(() => {});
}
async function showSetupWizard(step = 2) {
  try { _setupState = await api("GET", "/api/setup/status"); }
  catch (_) { _setupState = null; }
  const platform = _setupState?.platform || "linux";
  const store = (_setupState?.stores || {})["llm-models"] || {};
  $("#setup-store-path").value = store[platform] || "";
  $("#setup-storage-mode").value = _setupState?.storage_mode || "shared";
  $("#setup-model-dir").value = _setupState?.model_dir || "store://llm-models";
  $("#setup-sync-dir").value = _setupState?.default_dir || "~/llama-models";
  syncSetupStorageFields();
  setupStep(step);
  $("#setup-modal")?.classList.remove("hidden");
  api("POST", "/api/onboarding/mark", { event: "setup_shown" }).catch(() => {});
}
async function saveSetupStorage() {
  const err = $("#setup-err");
  const mode = $("#setup-storage-mode").value;
  let storePath = $("#setup-store-path").value.trim();
  if (mode === "sync") storePath = "";
  if (mode === "shared" && !storePath) {
    try {
      const local = await api("POST", "/api/onboarding/local-store", {});
      storePath = local.root || "";
      if ($("#setup-store-path")) $("#setup-store-path").value = storePath;
    } catch (_) {}
  }
  if (mode === "shared" && !storePath) {
    err.textContent = "Enter the shared model store path for this machine.";
    err.hidden = false;
    return;
  }
  try {
    await api("POST", "/api/setup/storage", {
      mode,
      model_dir: $("#setup-model-dir").value.trim() || "store://llm-models",
      default_dir: $("#setup-sync-dir").value.trim(),
      store_name: "llm-models",
      store_path: storePath,
      platform: _setupState?.platform || "",
    });
    _setupState = await api("GET", "/api/setup/status").catch(() => _setupState);
    await loadSettings();
    api("POST", "/api/onboarding/mark", { event: "storage_saved" }).catch(() => {});
    setupStep(3);
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
  }
}
async function installSetupEngines() {
  const btn = $("#setup-install-engines");
  const box = $("#setup-engine-status");
  const name = await _localMachineName();
  if (!name) { toast("No local machine configured", "bad"); return; }
  btn.disabled = true;
  btn.textContent = "Installing… (first run can take a few minutes)";
  if (box) box.innerHTML = '<p class="hint" style="margin:0"><i class="fa-solid fa-spinner fa-spin"></i> Installing llama.cpp + llama-swap…</p>';
  try {
    const res = await api("POST", "/api/tools/install/sync", {
      machine: name, role: "main",
      tools: ["llama.cpp", "llama-swap"], dry_run: false,
    }, 1800000);
    if (res.failures && res.failures.length) {
      throw new Error((res.failures[0] && res.failures[0].error) || "install failed");
    }
    if (box) box.innerHTML = '<p class="status-ok" style="margin:0"><i class="fa-solid fa-circle-check"></i> Engines installed.</p>';
    api("POST", "/api/onboarding/mark", { event: "engines_installed" }).catch(() => {});
    await loadReadiness(true).catch(() => {});
  } catch (e) {
    if (box) box.innerHTML = `<p class="status-bad" style="margin:0">${escHtml(e.message)}</p>`;
  }
  btn.disabled = false;
  btn.textContent = "Install engines on this machine";
}
async function loadSetupRecipes() {
  const box = $("#setup-recipes");
  if (!box) return;
  box.innerHTML = '<p class="hint">Loading demo model…</p>';
  let data;
  try { data = await api("GET", "/api/onboarding/recipes"); }
  catch (e) { box.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`; return; }
  const demo = (data.recipes || []).find(r => r.id === "demo-0.6b")
    || (data.recipes || [])[0];
  if (!demo) {
    box.innerHTML = '<p class="status-bad">Demo recipe is unavailable in this build.</p>';
    return;
  }
  const hf = `https://huggingface.co/${demo.repo}/blob/main/${demo.file}`;
  box.innerHTML = `
    <div class="card" style="padding:12px">
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">
        <div>
          <strong>${escHtml(demo.name)}</strong>
          <p class="hint" style="margin:4px 0">${escHtml(demo.description)}</p>
          <small class="hint">${escHtml(String(demo.size_gb))} GB download · ${escHtml((demo.tags || []).join(", "))}</small>
          <p class="hint" style="margin:6px 0 0"><a href="${escHtml(hf)}" target="_blank" rel="noreferrer">Download link / model card ↗</a></p>
        </div>
        <span class="serving-ind ${demo.fit ? "status-ok" : "status-warn"}">${demo.fit ? "fits" : "tight"}</span>
      </div>
      <div class="row" style="margin-top:10px">
        <button type="button" class="small" data-recipe="${escHtml(demo.id)}">Download &amp; use demo model</button>
      </div>
    </div>`;
  box.querySelectorAll("[data-recipe]").forEach(btn => {
    btn.addEventListener("click", () => applySetupRecipe(btn.dataset.recipe, btn));
  });
}
async function applySetupRecipe(id, btn) {
  const box = $("#setup-recipe-status");
  const name = await _localMachineName();
  btn.disabled = true;
  btn.textContent = "Starting…";
  if (box) {
    box.style.display = "";
    box.innerHTML = '<p class="hint" style="margin:0"><i class="fa-solid fa-spinner fa-spin"></i> Starting download…</p>';
  }
  try {
    const r = await api("POST", `/api/onboarding/recipes/${encodeURIComponent(id)}/apply`,
                        { machine: name, launch: true });
    if (!r.job_id) throw new Error("recipe did not start");
    const job = await _waitRecipeJob(r.job_id, (j) => {
      if (box) {
        const pct = j.progress != null ? ` ${Math.round(j.progress * 100)}%` : "";
        box.innerHTML = `<p class="hint" style="margin:0"><i class="fa-solid fa-spinner fa-spin"></i> ${escHtml(j.phase || "working")}${pct}</p>`;
      }
    });
    _setupModel = (job.result && job.result.model_id) || job.model_id || id;
    api("POST", "/api/onboarding/mark", { event: "recipe_applied", extra: { recipe: id } }).catch(() => {});
    if (box) box.innerHTML = '<p class="status-ok" style="margin:0"><i class="fa-solid fa-circle-check"></i> Model is loaded.</p>';
    setupStep(5);
  } catch (e) {
    if (box) box.innerHTML = `<p class="status-bad" style="margin:0">${escHtml(e.message)}</p>`;
    btn.disabled = false;
    btn.textContent = "Download & use demo model";
  }
}
async function _waitRecipeJob(id, onUpdate) {
  for (;;) {
    const j = await api("GET", `/api/onboarding/recipes/jobs/${encodeURIComponent(id)}`);
    if (onUpdate) onUpdate(j);
    if (j.error) throw new Error(j.error);
    if (j.done) return j;
    await new Promise(r => setTimeout(r, 1200));
  }
}
async function loadSetupAccess() {
  const host = $("#setup-access-summary");
  if (!host) return;
  let keys = 0, groups = 0;
  try {
    const [k, g] = await Promise.all([
      api("GET", "/api/views").catch(() => ({ keys: [] })),
      api("GET", "/api/views/groups").catch(() => ({ groups: [] })),
    ]);
    keys = (k.keys || []).length;
    groups = (g.groups || []).length;
  } catch (_) {}
  host.innerHTML = `
    <div class="setup-feature"><b><i class="fa-solid fa-users"></i> Groups</b><p>${groups} group${groups === 1 ? "" : "s"} configured. Reusable grants for models, skills, prompts, MCP, memory, plugins, and limits.</p></div>
    <div class="setup-feature"><b><i class="fa-solid fa-layer-group"></i> Keys</b><p>${keys} active key${keys === 1 ? "" : "s"}. Each key belongs to groups and can add its own grants.</p></div>
    <div class="setup-feature"><b><i class="fa-solid fa-shield-halved"></i> Apps</b><p>Gate the Assistant, MCP, Skills, Prompts, Plugins, Memory, and Terminals per user/group.</p></div>
    <div class="setup-feature"><b><i class="fa-solid fa-box-open"></i> Catalogs</b><p>Allow installed addon content without allowing registry browsing or installs.</p></div>`;
}

async function loadSetupAddons() {
  const host = $("#setup-addons-grid");
  if (!host) return;
  host.innerHTML = '<p class="hint">Checking addons…</p>';
  const get = (url, fallback) => api("GET", url).catch(() => fallback);
  const [mcp, skills, prompts, plugins, mem, term] = await Promise.all([
    get("/api/addons/mcp/servers", { servers: [] }),
    get("/api/addons/skills", { skills: [] }),
    get("/api/addons/prompts", { prompts: [] }),
    get("/api/addons/plugins", { plugins: [] }),
    get("/api/addons/memory/access", { show: false, qdrant: false, obsidian: false }),
    get("/api/addons/terminal/status", { container: {} }),
  ]);
  const t = term.container || {};
  const rows = [
    ["addons-mcp", "MCP", `${(mcp.servers || []).length} server(s)`, "Host MCP tools behind the keyed /mcp endpoint."],
    ["addons-skills", "Skills", `${(skills.skills || []).length} skill(s)`, "Progressive Agent Skills served to clients."],
    ["addons-prompts", "Prompts", `${(prompts.prompts || []).length} prompt(s)`, "PromptMD catalog + slash-command prompt library."],
    ["addons-plugins", "Plugins", `${(plugins.plugins || []).length} plugin(s)`, "Farm-managed desktop plugins and commands."],
    ["addons-rag", "Memory", mem.show ? "configured" : "not configured", "Qdrant RAG + Obsidian graph, granted by memory pool."],
    ["addons-terminal", "Terminals", t.exists ? (t.running ? "running" : "installed") : "not installed", "Per-user Docker sandbox for real command execution."],
  ];
  host.innerHTML = rows.map(([tab, name, status, desc]) =>
    `<div class="setup-feature"><b>${escHtml(name)}</b><p>${escHtml(desc)}</p><span class="serving-ind">${escHtml(status)}</span><div class="row" style="margin-top:8px"><button type="button" class="small" data-setup-open="${tab}">Open</button></div></div>`
  ).join("");
}

async function setupCreateRecommendedAccess() {
  const gid = String($("#setup-access-group")?.value || "").trim();
  const keyName = String($("#setup-access-key-name")?.value || "").trim() || "family-key";
  const status = $("#setup-access-status");
  const out = $("#setup-access-token");
  if (!gid) { if (status) status.textContent = "Group id is required."; return; }
  const btn = $("#setup-access-create");
  if (btn) { btn.disabled = true; btn.textContent = "Creating…"; }
  if (status) status.textContent = "Creating recommended group and key…";
  try {
    await api("POST", "/api/views/groups/" + encodeURIComponent(gid), {
      name: gid,
      models: [],
      assistant: true,
      addons: ["mcp", "skills", "prompts", "plugins", "memory", "terminal"],
      catalogs: ["mcp", "skills", "prompts", "plugins"],
      skills: ["*"],
      prompts: ["*"],
      plugins: ["*"],
      memory_pools: ["*"],
      terminal: true,
      limits: {},
    });
    const r = await api("POST", "/api/views/keys/generate", {
      name: keyName,
      groups: [gid],
      models: [],
      admin: false,
      unrestricted: true,
      limits: {},
    });
    const username = String($("#setup-access-username")?.value || "").trim();
    const password = String($("#setup-access-password")?.value || "");
    let loginMsg = "Key only; add a web login later from the User page.";
    if (username && password) {
      await api("POST", "/api/users", {
        username, password, access_key_name: r.name, admin: false,
      });
      loginMsg = `Web login ${username} created and mapped to key ${r.name}.`;
    }
    if (status) status.textContent = `Created group ${gid}, key ${r.name}. ${loginMsg}`;
    if (out) {
      out.style.display = "";
      out.textContent = "Access key (shown once):\n" + (r.token || "") +
        "\n\n" + loginMsg;
    }
    await loadSetupAccess();
  } catch (e) {
    if (status) status.textContent = "Could not create access: " + (e.message || e);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "Create group, key, and login"; }
  }
}

async function setupInstallStarterPrompts() {
  const st = $("#setup-addons-action-status");
  if (st) st.textContent = "Installing starter prompts…";
  try {
    const ids = ["code-review", "explain-code", "release-notes", "debug-plan"];
    let installed = [];
    for (const id of ids) {
      const r = await api("POST", "/api/addons/prompts/install", { id });
      installed = installed.concat(r.installed || []);
    }
    if (st) st.textContent = installed.length
      ? "Installed prompts: " + installed.join(", ")
      : "Starter prompts already present or unavailable.";
    await loadSetupAddons();
  } catch (e) {
    if (st) st.textContent = "Prompt install failed: " + (e.message || e);
  }
}

async function setupInstallAddon(action) {
  const st = $("#setup-addons-action-status");
  const labels = { qdrant: "Qdrant memory", terminal: "terminal sandbox" };
  if (st) st.textContent = `Installing ${labels[action] || action}… this can take a while.`;
  try {
    if (action === "qdrant") await api("POST", "/api/addons/qdrant/install", {});
    else if (action === "terminal") await api("POST", "/api/addons/terminal/install", {});
    if (st) st.textContent = `${labels[action] || action} install requested. Refreshing status…`;
    await loadSetupAddons();
  } catch (e) {
    if (st) st.textContent = `Could not install ${labels[action] || action}: ` + (e.message || e);
  }
}

async function setupEnableAssistantDefaults() {
  const st = $("#setup-assistant-status");
  if (st) st.textContent = "Loading available assistant capabilities…";
  try {
    const cfg = await api("GET", "/api/assistant/config");
    const settings = {
      skills: (cfg.skills || []).map(s => s.slug).filter(Boolean),
      prompts: (cfg.prompts || []).map(p => p.slug).filter(Boolean),
      mcp_servers: (cfg.mcp || []).map(s => s.namespace).filter(Boolean),
      terminal: true,
    };
    await api("POST", "/api/assistant/settings", { settings });
    if (st) st.textContent = `Assistant defaults saved: ${settings.skills.length} Skill(s), ${settings.prompts.length} prompt(s), ${settings.mcp_servers.length} MCP server(s), terminal enabled.`;
  } catch (e) {
    if (st) st.textContent = "Could not save Assistant defaults: " + (e.message || e);
  }
}

async function loadSetupAssistantStatus() {
  const st = $("#setup-assistant-status");
  if (!st) return;
  try {
    const cfg = await api("GET", "/api/assistant/config");
    const sk = (cfg.skills || []).length;
    const pr = (cfg.prompts || []).length;
    const mc = (cfg.mcp || []).length;
    const term = cfg.terminal_installed ? "terminal installed" : "terminal not installed";
    st.textContent = `${sk} Skill(s) · ${pr} prompt(s) · ${mc} MCP server(s) · ${term}.`;
  } catch (e) {
    st.textContent = "Could not load Assistant capabilities: " + (e.message || e);
  }
}

async function openSetupTab(tab) {
  await completeSetup();
  document.querySelector(`nav button[data-tab="${tab}"]`)?.click();
}

async function finishSetupReady() {
  const host = window.location.hostname || "127.0.0.1";
  const openai = `http://${host}:8090/v1`;
  const anthropic = `http://${host}:8090`;
  if ($("#setup-ready-openai")) $("#setup-ready-openai").textContent = openai;
  if ($("#setup-ready-anthropic")) $("#setup-ready-anthropic").textContent = anthropic;
  if ($("#setup-ready-model")) $("#setup-ready-model").textContent = _setupModel || "pick a model on the Launch page";
  if (!_setupKey) {
    try { const k = await api("POST", "/api/onboarding/access-key", {}); _setupKey = k.token || ""; }
    catch (_) {}
  }
  if ($("#setup-ready-key")) $("#setup-ready-key").textContent = _setupKey || "use an existing key (Access page)";
  const box = $("#setup-safety");
  if (box) {
    try {
      const s = await api("GET", "/api/onboarding/safety");
      box.innerHTML = `<strong><i class="fa-solid fa-shield-halved"></i> Safety check</strong>` +
        (s.checks || []).map(c => `<p style="margin:5px 0" class="${c.level === "bad" ? "status-bad" : c.level === "warn" ? "status-warn" : c.level === "ok" ? "status-ok" : "hint"}">${escHtml(c.title)} — ${escHtml(c.detail)}${c.fix ? ` <em>${escHtml(c.fix)}</em>` : ""}</p>`).join("");
    } catch (e) { box.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`; }
  }
}
async function completeSetup() {
  try { await api("POST", "/api/setup/complete", {}); } catch (_) {}
  api("POST", "/api/onboarding/mark", { event: "setup_complete" }).catch(() => {});
  $("#setup-modal")?.classList.add("hidden");
  loadSettings();
}
async function openSetupMachines() {
  await completeSetup();
  const btn = document.querySelector('nav button[data-tab="machines"]');
  if (btn) btn.click();
}
async function setupNext() {
  const n = _SETUP_STEPS.find(i => !$(`#setup-step-${i}`)?.hidden) || 2;
  if (n === 2) return saveSetupStorage();
  if (n < 8) return setupStep(n + 1);
}
on("#setup-next", "click", setupNext);
on("#setup-back", "click", () => {
  const n = _SETUP_STEPS.find(i => !$(`#setup-step-${i}`)?.hidden) || 2;
  setupStep(Math.max(2, n - 1));
});
on("#setup-machines", "click", openSetupMachines);
on("#setup-engines-machines", "click", openSetupMachines);
on("#setup-install-engines", "click", installSetupEngines);
on("#setup-finish", "click", completeSetup);
on("#setup-skip", "click", completeSetup);
on("#setup-close", "click", completeSetup);
on("#setup-storage-mode", "change", syncSetupStorageFields);
on("#setup-open-chat", "click", async () => {
  await completeSetup();
  document.querySelector('nav button[data-tab="chat"]')?.click();
});
on("#setup-open-connect", "click", async () => {
  await completeSetup();
  document.querySelector('nav button[data-tab="client-config"]')?.click();
  _endpointsSubtab("connect");
});
on("#setup-access-create", "click", setupCreateRecommendedAccess);
on("#setup-addons-prompts", "click", setupInstallStarterPrompts);
on("#setup-addons-memory", "click", () => setupInstallAddon("qdrant"));
on("#setup-addons-terminal", "click", () => setupInstallAddon("terminal"));
on("#setup-addons-refresh", "click", () => loadSetupAddons());
on("#setup-assistant-enable", "click", setupEnableAssistantDefaults);
on("#setup-assistant-refresh", "click", () => loadSetupAssistantStatus());

on("#set-setup-guide", "click", () => showSetupWizard(2));
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-setup-open]");
  if (b && b.closest("#setup-modal")) openSetupTab(b.dataset.setupOpen);
});
async function loadRpcSecurityStatus() {
  const st = $("#set-rpc-security-status");
  const btn = $("#set-rpc-security");
  try {
    const r = await api("GET", "/api/rpc/security/status");
    const on = !!r.settings?.enabled;
    if (st) st.innerHTML = on
      ? '<span class="status-ok">RPC mTLS + agent HTTPS</span>'
      : '<span class="status-warn">off — RPC plain TCP, agent HTTP</span>';
    if (btn) btn.dataset.enabled = on ? "1" : "0";
  } catch (e) {
    if (st) st.textContent = e.message;
  }
}
on("#set-rpc-security", "click", async (e) => {
  const btn = e.currentTarget;
  const box = $("#set-rpc-security-result");
  const on = btn.dataset.enabled === "1";
  const action = on ? "disable" : "enable";
  if (!await uiConfirm(`${action} secure transport? ${on ? "This switches RPC back to plain TCP; agent HTTPS remains until reverted on the peers." : "Every peer must be online and updated; certs + agent HTTPS will be installed."}`)) return;
  btn.disabled = true;
  if (box) { box.style.display = ""; box.innerHTML = '<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Working…</p>'; }
  try {
    const r = await api("POST", `/api/rpc/security/${action}`, {}, 300000);
    if (box) box.innerHTML = r.ok
      ? `<p class="status-ok">RPC security ${r.enabled ? "enabled" : "disabled"}.</p>`
      : `<p class="status-bad">${escHtml(r.detail || "failed")}</p>` +
        (r.failures || []).map(f => `<p class="status-bad">${escHtml(f.machine)}: ${escHtml(f.error)}</p>`).join("");
    await loadRpcSecurityStatus();
  } catch (err) {
    if (box) box.innerHTML = `<p class="status-bad">${escHtml(err.message)}</p>`;
  }
  btn.disabled = false;
});
on("#set-safety-check", "click", async (e) => {
  const btn = e.currentTarget;
  const box = $("#set-safety-result");
  btn.disabled = true;
  try {
    const s = await api("GET", "/api/onboarding/safety");
    if (box) {
      box.style.display = "";
      box.innerHTML = `<strong>Safety check</strong>` +
        (s.checks || []).map(c => `<p style="margin:5px 0" class="${c.level === "bad" ? "status-bad" : c.level === "warn" ? "status-warn" : c.level === "ok" ? "status-ok" : "hint"}">${escHtml(c.title)} — ${escHtml(c.detail)}${c.fix ? ` <em>${escHtml(c.fix)}</em>` : ""}</p>`).join("");
    }
  } catch (err) {
    if (box) { box.style.display = ""; box.innerHTML = `<p class="status-bad">${escHtml(err.message)}</p>`; }
  }
  btn.disabled = false;
});

/* Boot-time Access-tab gate: same decision loadAccess makes
   (whoami.trusted), applied without loading the tab — hides the nav
   button, deactivates the section (clicking Dashboard is the current
   tab so nothing else needed), and re-arms the tab for trusted users. */
async function accessGateCheck() {
  try {
    const w = await api("POST", "/api/views/whoami", {});
    const btn = $("#tab-btn-access");
    // admins keep the Access tab even when strict mode scopes their
    // model visibility (visibility ≠ control of access itself)
    const tabOk = !!(w.trusted || w.admin);
    if (btn) btn.hidden = !tabOk;
    if (!tabOk) {
      const sec = $("#tab-access");
      if (sec) {
        sec.classList.remove("active");
        sec.hidden = true;
      }
      document.querySelectorAll('nav button[data-tab="access"]')
        .forEach(b => b.classList.remove("active"));
    }
  } catch (_) { /* whoami 404s for foreign peers — tab stays hidden */ }
}
let appSettings = null;
async function getAppSettings() {
  if (!appSettings) {
    try { appSettings = await api("GET", "/api/settings"); }
    catch (_) { appSettings = { model_dir: "store://llm-models", llama_bin: "" }; }
  }
  return appSettings;
}
// hardware-aware safe defaults — only on Configure, not Scan
async function applySafeDefaultsForScan(path){
  try{
    const grp = $("#mo-group")?.value?.trim() || "";
          const qs = new URLSearchParams({path});
          if(grp) qs.set("group", grp);
          const resp = await api("GET", `/api/safe-defaults?${qs}`);
    const f = resp.flags || {};
    if(f["ctx-size"]) $("#flag-ctx-size").value = f["ctx-size"];
    if(f["cache-type-k"]) $("#flag-cache-k").value = f["cache-type-k"];
    if(f["cache-type-v"]) $("#flag-cache-v").value = f["cache-type-v"];
    if(f["flash-attn"]) $("#flag-flash-attn").checked = f["flash-attn"]==="on";
    if(f["jinja"]!==undefined) $("#flag-jinja").checked = !!f["jinja"];
    syncCommonFlagsToRows();
    for(const k of ["threads","batch-size","ubatch-size","parallel","split-mode","n-gpu-layers","embedding","rope-scaling","rope-freq-scale","pooling"]){
      if(f[k]!==undefined){
        document.querySelectorAll("#flags-container .flag-row").forEach(row=>{
          const key=row.querySelector(".flag-key")?.value.trim().replace(/^--/,"");
          if(key===k) row.remove();
        });
        if(String(f[k]).trim()!=="") addFlagRow(k, f[k]);
      }
    }
    try{ syncTensorChips(); syncOrderChips(); syncToggleChip("chip-flash-attn","flag-flash-attn"); syncToggleChip("chip-jinja","flag-jinja"); updateAdvancedBadge(); }catch(_){}
  }catch(e){ console.warn("safe defaults failed", e); }
}

/* ---- recommend placement: read the GGUF, pick the best hardware ----
   Math-only on the server (no loads). Fills the hardware chips, tensor
   mode/policy and the known-good baseline flags in one click; Tune then
   refines batches/KV/split. */
function applyRecommendedFlags(f){
  if(!f) return;
  const common = new Set(["ctx-size","c","cache-type-k","cache-type-v","flash-attn","jinja"]);
  if(f["ctx-size"]!==undefined) $("#flag-ctx-size").value = f["ctx-size"];
  if(f["cache-type-k"]!==undefined) $("#flag-cache-k").value = f["cache-type-k"];
  if(f["cache-type-v"]!==undefined) $("#flag-cache-v").value = f["cache-type-v"];
  if(f["flash-attn"]!==undefined) $("#flag-flash-attn").checked = (f["flash-attn"]==="on"||f["flash-attn"]===true);
  if(f["jinja"]!==undefined) $("#flag-jinja").checked = !!f["jinja"];
  syncCommonFlagsToRows();
  // replace rows for every non-common flag we were given, then add them
  document.querySelectorAll("#flags-container .flag-row").forEach(row=>{
    const key=row.querySelector(".flag-key")?.value.trim().replace(/^--/,"");
    if(key && !common.has(key) && Object.prototype.hasOwnProperty.call(f,key)) row.remove();
  });
  for(const [k,v] of Object.entries(f)){
    if(common.has(k)) continue;
    if(v===undefined || v===null || String(v).trim()==="") continue;
    addFlagRow(k, v);
  }
  try{ syncTensorChips(); syncOrderChips(); syncToggleChip("chip-flash-attn","flag-flash-attn"); syncToggleChip("chip-jinja","flag-jinja"); updateAdvancedBadge(); }catch(_){}
}

async function applyRecommendation(res){
  const chipList = $("#mo-servers-chip-list");
  // renderModelServers rebuilds chips from servers + device_order and
  // resets the hidden servers input, so the form saves exactly what the
  // recommender chose.
  await renderModelServers({servers: res.servers || [], device_order: res.device_order || ""});
  $("#mo-tensor-mode").value = res.tensor_split_mode || "fit";
  $("#mo-tensor-split").value = res.tensor_split || "";
  $("#mo-fit-margin").value = res.fit_margin ?? 1024;
  $("#mo-fit-ram-allow").value = res.fit_ram_allow ?? 1024;
  $("#mo-order-policy").value = res.device_order_policy || "vram-first";
  applyTensorModeUI();
  if(flagsMode === "text") setFlagsMode("rows");
  applyRecommendedFlags(res.flags || {});
  chipList._selectedHardware = new Set((res.device_order || "").split(",").map(s=>s.trim()).filter(Boolean));
  updateServersFromHardware(chipList._selectedHardware, chipList._machinesData || [], chipList);
  try { renderDeviceOrderPreview(chipList, chipList._machinesData || []); } catch(_){}
}

async function recommendPlacement(){
  const btn = $("#mo-recommend");
  const path = $("#mo-path").value.trim();
  if(!path){ toast("Pick a model file first (step 1)", "bad"); mowizShow(1); return; }
  const grp = $("#mo-group")?.value?.trim() || "";
  let servers = [];
  if(grp){
    try{
      const groups = await api("GET", "/api/groups");
      const g = groups.find(x => x.name === grp);
      if(g && (g.machines || []).length) servers = g.machines;
    }catch(_){}
  }
  const mmproj = readFlags()["mmproj"] || "";
  const label = btn.innerHTML;
  btn.disabled = true; btn.innerHTML = "recommending…";
  try{
    const res = await api("POST", "/api/models/recommend", {
      base_path: path, servers, allow_ram: true, mmproj,
    });
    await applyRecommendation(res);
    const lines = (res.reasons || []).slice();
    for(const w of (res.warnings || [])) lines.push("⚠ " + w);
    const title = `Recommended placement — ${(res.servers || []).join(", ") || "no hardware"}`;
    uiNotice(title, lines);
    toast(`Applied ${res.single_box ? "single-box" : "multi-box RPC"} placement${res.fits ? "" : " (does not fit!)"}`, res.fits ? "ok" : "warn", 8000);
  }catch(err){
    toast(err.message || "recommendation failed", "bad");
  }finally{
    btn.disabled = false; btn.innerHTML = label;
  }
}
on("#mo-recommend", "click", recommendPlacement);


async function runScan(force = false) {
  if (runScan._running) return;  // interval overlap guard
  runScan._running = true;
  scanIconPending.clear();
  try {
  if (!$("#scan-path").value.trim()) {
    const s = await getAppSettings();
    $("#scan-path").value = s.model_dir || "store://llm-models";
  }
  const path = $("#scan-path").value.trim();
  const recursive = true;
  const box = $("#scan-results");
  // first load shows a placeholder; refreshes update silently (no flicker)
  if (!box.querySelector(".scan-model") && !box.querySelector(".arch-section"))
    box.innerHTML = loadingSpinner("Scanning for models…");
  try {
    const data = await api("GET", `/api/scan?path=${encodeURIComponent(path)}&recursive=${recursive}&refresh=${force ? 1 : 0}`);
    // configured-ness rides the scan payload now: the server derives it
    // from the FULL config set (not this viewer's view-filtered list),
    // so restricted users can't mistake another view's configured model
    // for an unconfigured download — those rows simply don't arrive.
    // Trust but verify for older daemons: fall back to /api/models.
    const configured = m => m.configured !== undefined
      ? !!m.configured
      : (() => { try { return !!configuredFallbackSet?.has(m.base_path); } catch (_) { return false; } })();
    let configuredFallbackSet = null;
    try {
      configuredFallbackSet = new Set((await api("GET", "/api/models"))
        .map(m => (m.base_path || "")));
    } catch (_) {}
    // ensure the fname -> model_id icon-reuse map exists even if the
    // Models list hasn't rendered yet
    if (!Object.keys(scanFileIconKey).length) {
      try {
        for (const mm of await api("GET", "/api/models")) {
          const f = (mm.base_path || "").split("/").pop();
          if (f && mm.model_id) scanFileIconKey[f] = mm.model_id;
        }
      } catch (_) {}
    }
    box.innerHTML = "";
    // group scan results by architecture, then sort each group alphabetically
    const groups = new Map();
    for (const m of data.models) {
      const arch = (m.architecture || "unknown").toLowerCase();
      if (!groups.has(arch)) groups.set(arch, []);
      groups.get(arch).push(m);
    }
    const sortedArchs = Array.from(groups.keys()).sort();
    for (const arch of sortedArchs) {
      const archModels = groups.get(arch).sort((a, b) =>
        (a.name || "").toLowerCase().localeCompare((b.name || "").toLowerCase()));
      const { sec, archBody } = makeArchSection(box, "scan:" + arch, arch, archModels.length);
      for (const m of archModels) {
      const isConfigured = configured(m);
      const el = document.createElement("div");
      el.className = "scan-model";
      el.dataset.scanPath = m.base_path;
      if (selectedScanPath === m.base_path) el.classList.add("row-selected");
      el.innerHTML = `<span>${scanModelIconHTML(m.base_path)}${escHtml(m.name)} ${modelTagsHTML(m)} <small>${m.shard_count} shard(s), ${fmtBytes(m.total_size_bytes)}${isConfigured ? " · configured" : ""}</small></span>`;
      /* click open space -> highlight + load into configure form */
      el.addEventListener("click", (ev) => {
        if (ev.target.closest("button")) return;
        selectedScanPath = (selectedScanPath === m.base_path) ? null : m.base_path;
        box.querySelectorAll(".scan-model").forEach(r =>
          r.classList.toggle("row-selected", r.dataset.scanPath === selectedScanPath));
        if (selectedScanPath) {
          modelFormLoad({}, false);
          $("#mo-id").value = m.name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
          $("#mo-name").value = m.name;
          $("#mo-path").value = m.base_path;
        }
      });
      const actions = document.createElement("div");
      actions.className = "scan-model-actions";
      if (!isConfigured) {
        const btn = document.createElement("button");
        btn.className = "small";
        btn.textContent = "Configure";
        btn.onclick = () => {
          selectedScanPath = m.base_path;
          box.querySelectorAll(".scan-model").forEach(r =>
            r.classList.toggle("row-selected", r.dataset.scanPath === m.base_path));
          modelFormLoad({}, false);
          $("#mo-id").value = m.name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
          $("#mo-name").value = m.name;
          $("#mo-path").value = m.base_path;
          applySafeDefaultsForScan(m.base_path);
          mowizShow(2);
        };
        actions.appendChild(btn);
      }
      const delBtn = document.createElement("button");
      delBtn.className = "small danger";
      delBtn.textContent = "Delete files";
      delBtn.onclick = async () => {
        if (!armed(delBtn, "Delete files")) return;
        delBtn.disabled = true; delBtn.textContent = "deleting…";
        try {
          const r = await api("DELETE", `/api/models/scan-file?delete_file=true&path=${encodeURIComponent(m.base_path)}`, {});
          const del = (r.deleted || []).map(p2 => p2.split("/").pop()).join(", ");
          toast(r.errors && r.errors.length
            ? `Delete failed: ${r.errors.join(" | ")}`
            : `Deleted: ${del || "none found"}`,
            r.errors && r.errors.length ? "bad" : "ok");
        } catch (err) { toast(`Delete failed: ${err.message}`, "bad"); }
        delBtn.disabled = false; delBtn.textContent = "Delete files";
        runScan(true);
      };
      actions.appendChild(delBtn);
      el.appendChild(actions);
      archBody.appendChild(el);
      }
      box.appendChild(sec);
    }
    if (data.projectors.length) {
      const p = document.createElement("p");
      p.innerHTML = `<small>Projectors (not models): ${data.projectors.map(x => x.name).join(", ")}</small>`;
      box.appendChild(p);
    }
    if (scanIconPending.size) {
      const items = [...scanIconPending].map(([key, path]) => ({key, path}));
      scanIconPending.clear();
      resolveModelIconsBatch(items);
    }
    // drop a highlight if its file vanished since (deleted/downloaded over)
    if (selectedScanPath && !data.models.some(m => m.base_path === selectedScanPath))
      selectedScanPath = null;
  } catch (err) { box.innerHTML = `<p class="status-bad">${err.message}</p>`; }
  } finally { runScan._running = false; }
}
runScan._running = false;

/* self-refreshing scan list: 10s poll while Source step is visible, plus
   immediate refresh when downloads land or files are deleted */
let scanTimer = null;
let scanDirty = false;
function scanStepVisible() {
  if (document.hidden) return false;
  return $("#tab-models")?.classList.contains("active") && mowizStep === 1;
}
function startScanRefresh() {
  stopScanRefresh();
  scanTimer = setInterval(() => { if (scanStepVisible()) runScan(); }, 30000);
}
function stopScanRefresh() {
  clearInterval(scanTimer);
  scanTimer = null;
}
function noteScanDirty() {
  scanDirty = true;
  if (scanStepVisible()) { scanDirty = false; runScan(true); }
}

function swapPayload() {
  return {
    binary: $("#swap-binary").value.trim() || null,
    listen_port: parseInt($("#swap-port").value, 10) || null,
    config_path: $("#swap-config-path").value.trim() || null,
    host_name: $("#swap-host-select").value || null,
  };
}

function fmtSwapSteps(r) {
  return (r.steps || []).map(s => {
    const v = s.error ? "ERR " + s.error
      : s.running !== undefined ? (s.running ? "up" : "DOWN")
      : s.valid !== undefined ? (s.valid ? "valid" : "INVALID")
      : s.written !== undefined ? "written"
      : s.backed_up !== undefined ? (s.backed_up ? "backed up" : "no existing")
      : s.models ? s.models.join(", ") : "?";
    return `${s.step}: ${v}`;
  }).join("\n");
}

// Start buttons mirror the daemon: while llama-swap is up, starting
// again spawns another instance, so both entries stay disabled until
// Stop. Engine wording ("Start All" / "Start llama-swap") is owned by
// applyEngineHints — this only toggles the disabled state.
function syncStartAll(st) {
  const btn = $("#start-all");
  if (!btn || btn.dataset.busy) return;
  btn.disabled = !!(st && st.running);
  if (st && st.running) btn.title = `llama-swap live on :${st.port} — Stop first to relaunch`;
}
async function loadSwap() {
  try {    const [settings, st, machines] = await Promise.all([
      api("GET", "/api/swap/settings"), api("GET", "/api/swap/status"),
      api("GET", "/api/machines"),
    ]);
    $("#swap-host").textContent = `${settings.host} (${settings.host_os}, ${settings.host_ip})`;
    const sel = $("#swap-host-select");
    const cur = sel.value || settings.host_name || settings.host;
    sel.innerHTML = machines.map(m => `<option value="${m.name}"${m.name === (settings.host_name || settings.host) ? " selected" : ""}>${m.name} (${m.os}${m.role === "master" ? ", master" : ""})</option>`).join("");
    if (![...sel.options].some(o => o.value === cur)) sel.value = settings.host;
    else sel.value = cur;
    if (!$("#swap-binary").value) $("#swap-binary").value = settings.binary;
    if (!$("#swap-port").value || $("#swap-port").value === "8080") $("#swap-port").value = settings.listen_port;
    if (!$("#swap-config-path").value) $("#swap-config-path").value = settings.config_path;
    const badge = $("#swap-status");
    badge.textContent = st.running ? `live on :${st.port}` : "idle";
    badge.className = `serving-ind ${st.running ? "status-ok" : "status-warn"}`;
    // While the daemon is up, Start must stay disabled: every launch
    // spawns a new daemon (port-rolled) and instances pile up. Stop
    // re-enables it. Engine label ("Launch All" / "Start llama-swap")
    // is owned by applyEngineHints — only the disabled state here.
    const launchBtn = $("#swap-launch");
    if (launchBtn && !launchBtn.dataset.busy) {
      launchBtn.disabled = !!st.running;
      launchBtn.textContent = st.running ? `Running on :${st.port}` : "Launch All";
    }
    syncStartAll(st);
  } catch (err) {
    $("#swap-status").textContent = err.message;
    $("#swap-status").className = "serving-ind status-bad";
  }
  $("#swap-preview").onclick = async () => {
    const out = $("#swap-output");
    out.hidden = false; out.textContent = "generating…";
    try {
      const cp = $("#swap-config-path").value.trim();
      const hn = $("#swap-host-select").value;
      const qs = new URLSearchParams();
      if (cp) qs.set("config_path", cp);
      if (hn) qs.set("host_name", hn);
      const r = await api("GET", "/api/swap/preview" + (qs.toString() ? `?${qs}` : ""));
      out.textContent = (r.scripts.length ? `# scripts: ${r.scripts.join(", ")}\n\n` : "") + r.yaml;
    } catch (err) { out.textContent = "ERR " + err.message; }
  };
  $("#swap-launch").onclick = async (e) => {
    const btn = e.target;
    const out = $("#swap-output");
    btn.disabled = true; btn.dataset.busy = "1"; btn.textContent = "launching…";
    try {
      const r = await api("POST", "/api/swap/launch", swapPayload());
      out.hidden = false;
      const rolledNote = r.port_rolled ? ` (port ${swapPayload().listen_port} busy — moved to ${r.port})` : "";
      out.textContent = `${r.failed ? "LAUNCH FAILED" : `llama-swap live on :${r.port} (${r.host})${rolledNote}`}\nmodels: ${(r.models || []).join(", ")}\n` + fmtSwapSteps(r);
      try { await api("POST", "/api/swap/settings", swapPayload()); } catch (_) {}
      delete btn.dataset.busy;
      loadSwap(); loadLaunch();
      if (r.failed) { btn.disabled = false; btn.textContent = "Launch All"; }
      // on success loadSwap() leaves the button disabled ("Running on :port")
    } catch (err) { toast(err.message, "bad"); delete btn.dataset.busy; btn.disabled = false; btn.textContent = "Launch All"; }
  };
  $("#swap-stop").onclick = async (e) => {
    const btn = e.target;
    btn.disabled = true; btn.textContent = "evicting…";
    try { await api("POST", "/api/swap/stop", {}); loadSwap(); }
    catch (err) { toast(err.message, "bad"); }
    btn.disabled = false; btn.textContent = "Evict";
  };
  /* UX-3: the swap-install button is retired (bootstrap.py owns installs);
     the hidden button has no handler — nothing to do here anymore. */
}

async function loadLaunch() {
  loadSwap();
  const [models, machines, swapLoaded, embModels] = await Promise.all([
    api("GET", "/api/models"), api("GET", "/api/machines"),
    api("GET", "/api/swap/loaded").catch(() => ({ loaded: [] })),
    api("GET", "/api/embeddings/models").catch(() => []),
  ]);
  const loadedSet = new Set((swapLoaded && swapLoaded.loaded) || []);
  const embSet = new Set((embModels || []).map(m => m.model_id));
  const decSet = new Set(models.filter(m => m.decision_type).map(m => m.model_id));
  // live reachability gate (non-blocking: cards render immediately as ready,
  // then downgrade when stats arrive ~seconds later). A server counts as down
  // ONLY on positive signal (stats succeeded AND status !== "online", or name
  // unknown). If the stats call itself fails we fail open — a stats blip must
  // never brick launches.
  const statsByName = {};
  let statsLoaded = false;
  const knownNames = new Set(machines.map(m => m.name));
  const isDown = (name) => statsLoaded && (!knownNames.has(name) || statsByName[name] !== "online");
  // per-card readiness: checked servers all up? dims card + disables Launch.
  // NOTE: server chips are display-only (locked to the model config —
  // change servers in the Models tab). Checked state always == config.
  function refreshLaunchCard(card) {
    const checked = [...card.querySelectorAll("input[type=checkbox]:checked")].map(cb => cb.value);
    const down = checked.filter(isDown);
    const btn = card.querySelector('[data-act="launch"]');
    const hint = card.querySelector(".launch-ready-hint");
    const notReady = down.length > 0;
    const key = card.dataset.variant
      ? `${card.dataset.model}--${card.dataset.variant}`
      : card.dataset.model;
    const on = loadedSet.has(key);
    if (btn) {
      // already loaded: nothing to load (Evict first to reload)
      btn.disabled = notReady || on || card.dataset.loading === "1";
      btn.title = notReady ? `unavailable — down: ${down.join(", ")}`
        : on ? "already loaded" : "Launch";
    }
    card.classList.toggle("not-ready", notReady);
    if (hint) {
      hint.innerHTML = notReady
        ? `<i class="fa-solid fa-triangle-exclamation"></i> needs ${down.map(d => escHtml(d)).join(", ")} — offline (change servers in the Models tab)`
        : "";
    }
    const cst = card.querySelector(".card-loaded");
    if (cst) {
      cst.className = `serving-ind card-loaded ${on ? "status-ok" : "status-warn"}`;
      cst.textContent = on ? "loaded" : "idle";
      // nothing to evict unless the model is loaded (or loading: evict
      // then aborts the load)
      const ev = card.querySelector('[data-act="stop"]');
      if (ev) {
        const busy = card.dataset.loading === "1";
        ev.disabled = !on && !busy;
        ev.title = ev.disabled ? "not loaded" : "Unload from llama-swap";
      }
    }
  }
  const grid = $("#launch-grid");
  // flatten primary + variants into deployments
  const deployments = [];
  for (const m of models) {
    // Launch-page disable: a swap-disabled model's card collapses to a
    // compact "hidden" chip (still visible so the user can find the
    // Enable button); its cards never launch or push to the swap.
    if (m.swap_disabled) continue;
    deployments.push({ model: m, variant: null, label: m.model_id, servers: m.servers||[], title: m.name||m.model_id,
      sub: ((m.flags||{}).ctx_size ? `-c ${(m.flags||{}).ctx_size} · ${(m.tensor_split_mode === "manual" ? "fit" : m.tensor_split_mode||"auto")} split` : `${(m.tensor_split_mode === "manual" ? "fit" : m.tensor_split_mode||"auto")} split`) });
    for (const v of (m.variants||[])) {
      const lab = (v.label||"").trim(); if (!lab) continue;
      deployments.push({ model: m, variant: lab, label: `${m.model_id}--${lab}`, servers: v.servers||[], title: `${m.name||m.model_id} <span class="badge" style="background:var(--accent-dim);color:var(--accent)">${escHtml(lab)}</span>`, sub: `variant ${escHtml(lab)} · ${(v.servers||[]).join(",")||"no servers"}` });
    }
  }
  grid.innerHTML = deployments.map(dep => {
    const m = dep.model;
    const isVar = !!dep.variant;
    const id = `launch-${dep.label}`;
    const cardServers = dep.servers;
    return `
    <div class="card launch-card" data-model="${escHtml(m.model_id)}" data-variant="${escHtml(dep.variant||"")}">
      <h3>${dep.title}${isVar ? ' <small style="color:var(--muted)">(variant)</small>' : ''}</h3>
      <div class="chip-sub">${escHtml(dep.sub)}</div>
      <div class="checkbox-list" id="${escHtml(id)}">
        ${machines.map(mac => {
          const down = isDown(mac.name);
          const inConfig = cardServers.includes(mac.name);
          if (!inConfig) return "";
          return `
          <label class="server-chip locked${down ? " machine-down" : ""}" title="${down ? "machine is down" : "as configured — change servers in the Models tab"}">
            <input type="checkbox" value="${escHtml(mac.name)}" checked disabled>
            <span class="chip-name">${escHtml(mac.name)}${mac.role === "master" ? ' <span class="badge badge-master">master</span>' : ""}</span>
            <span class="chip-sub">${(mac.detected && mac.detected.gpu_names || []).length || "?"} GPU, ${(mac.detected && mac.detected.cores) || "?"} cores</span>
            ${down ? '<span class="badge badge-down">down</span>' : ""}
          </label>`;}).join("") || '<span class="hint">no servers configured — set them in the Models tab</span>'}
      </div>
      <div class="launch-ready-hint"></div>
      <p class="hint">Served via llama-swap — the same path as the client API. Configure servers/flags in the Models tab.</p>
      <div class="actions">
        <button class="small" data-act="launch">Load</button>
        <button class="small danger" data-act="stop">Evict</button>
        <button class="small" data-act="swap-disable" title="Hide this model from the swap config until re-enabled (takes effect on next push / Launch All)">Disable</button>
        <span class="serving-ind card-loaded status-warn">idle</span>
      </div>
    </div>`;
  }).join("");

  // swap-disabled models: compact strip (cards collapse to a single row
  // with just the Enable action; groups/models stay discoverable, keep
  // swap config clean)
  const disabledModels = models.filter(m => m.swap_disabled);
  let disabledHtml = "";
  if (disabledModels.length) {
    disabledHtml = `
    <div class="card disabled-strip">
      <h3><i class="fa-solid fa-eye-slash"></i> Disabled for swap (${disabledModels.length})</h3>
      <div class="chip-list">
        ${disabledModels.map(m => `
        <span class="server-chip" data-model="${escHtml(m.model_id)}">
          <span class="chip-name">${escHtml(m.name || m.model_id)}</span>
          <button class="small" data-act="swap-enable" data-model="${escHtml(m.model_id)}">Enable</button>
        </span>`).join("")}
      </div>
    </div>`;
  }
  const disabledHost = $("#disabled-models-strip");
  if (disabledHost) disabledHost.innerHTML = disabledHtml;
  disabledHost?.querySelectorAll('[data-act="swap-enable"]').forEach(btn => {
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        await api("POST", `/api/models/${encodeURIComponent(btn.dataset.model)}/swap-disable`, { disabled: false });
        toast(`Re-enabled ${btn.dataset.model} — push / Launch All to serve it`, "ok");
      } catch (err) { toast(err.message, "bad"); }
      btn.disabled = false;
      loadLaunch();
    };
  });

  grid.querySelectorAll(".launch-card").forEach(refreshLaunchCard);
  // stats arrive late — re-evaluate every card (downgrades only, never blocks render)
  api("GET", "/api/stats").then(stats => {
    if (stats && stats.data) for (const m of stats.data) statsByName[m.name] = m.status;
    statsLoaded = true;
    grid.querySelectorAll(".launch-card").forEach(refreshLaunchCard);
  }).catch(() => { /* fail open: leave cards as rendered */ });

  grid.querySelectorAll('[data-act="launch"]').forEach(btn => {
    btn.onclick = async () => {
      const card = btn.closest(".launch-card");
      const mid = card.dataset.model;
      const variant = card.dataset.variant || "";
      const key = variant ? `${mid}--${variant}` : mid;
      const base = `http://${window.location.hostname}:8090`;
      const headers = {"Content-Type": "application/json"};
      if (_accessKey) headers["Authorization"] = `Bearer ${_accessKey}`;
      btn.disabled = true; btn.textContent = "loading…";
      card.dataset.loading = "1";
      refreshLaunchCard(card);
      try {
        // Ensure llama-swap has the current model config, then call the
        // REAL API exactly like a client would (same endpoints the Chat /
        // Tests tabs use) — no server-side warmup imitation.
        await api("POST", "/api/swap/push");
        await new Promise(res => setTimeout(res, 2300)); // watch-config poll
        let path, payload;
        if (decSet.has(mid)) {
          path = "/v1/systemone";
          payload = { model: key, state: "warmup",
                      questions: { route: { type: "choice",
                        instructions: "Pick one",
                        criteria: { yes: 1, no: 2 } } } };
        } else if (embSet.has(mid)) {
          path = "/v1/embeddings";
          payload = { model: key, input: "hi" };
        } else {
          path = "/v1/chat/completions";
          payload = { model: key, max_tokens: 1,
                      messages: [{ role: "user", content: "hi" }] };
        }
        const r = await fetch(base + path, {
          method: "POST", credentials: "include", headers,
          body: JSON.stringify(payload),
        });
        let detail = "";
        if (!r.ok) {
          try { detail = (await r.json())?.error?.message || `HTTP ${r.status}`; }
          catch (_) { detail = `HTTP ${r.status}`; }
        }
        // A decision/embedding warmup may return a non-2xx while still
        // loading the model; confirm against swap's loaded list.
        let loaded = false;
        for (let i = 0; i < 40; i++) {
          await new Promise(res => setTimeout(res, 500));
          try {
            const l = await api("GET", "/api/swap/loaded");
            if ((l.loaded || []).includes(key)) { loaded = true; break; }
          } catch (_) { /* keep polling */ }
        }
        if (!loaded && !r.ok) throw new Error(detail);
        loadedNotice(key, key);
        loadLaunch();
      } catch (err) {
        const hint = card.querySelector(".launch-ready-hint");
        if (hint) hint.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> ' + escHtml(err.message);
        toast(err.message, "bad");
      }
      delete card.dataset.loading;
      refreshLaunchCard(card);
      btn.disabled = false; btn.textContent = "Load";
    };
  });
  grid.querySelectorAll('[data-act="stop"]').forEach(btn => {
    btn.onclick = async () => {
      const card = btn.closest(".launch-card");
      const mid = card.dataset.model;
      const variant = card.dataset.variant || "";
      const key = variant ? `${mid}--${variant}` : mid;
      btn.disabled = true; btn.textContent = "evicting…";
      try {
        await api("POST", `/api/swap/evict/${encodeURIComponent(key)}`);
        clearLoadedNotice(key);
        toast(`Evicted ${key} from llama-swap`, "ok");
        loadLaunch();
      } catch (err) { toast(err.message, "bad"); }
      btn.disabled = false; btn.textContent = "Evict";
    };
  });
  grid.querySelectorAll('[data-act="swap-disable"]').forEach(btn => {
    btn.onclick = async () => {
      const card = btn.closest(".launch-card");
      const mid = card.dataset.model;
      btn.disabled = true;
      try {
        await api("POST", `/api/models/${encodeURIComponent(mid)}/swap-disable`, { disabled: true });
        toast(`${mid} hidden from swap — push / Launch All to apply to the daemon`, "ok");
      } catch (err) { toast(err.message, "bad"); }
      btn.disabled = false;
      loadLaunch();
    };
  });
}

/* ---------------- embeddings test ---------------- */
async function loadEmbeddingModels(){
  const sel = $("#emb-model");
  const status = $("#emb-status");
  if(!sel) return;
  try{
    const models = await api("GET", "/api/embeddings/models");
    const ids = models.map(m=>m.model_id);
    if(!ids.length){
      sel.innerHTML = '<option value="">(no embedding models — Scan for nomic-embed*.gguf and Configure)</option>';
      if(status){ status.textContent="no embed models"; status.className="serving-ind status-warn"; }
      return;
    }
    sel.innerHTML = ids.map(id=>`<option value="${escHtml(id)}">${escHtml(id)}</option>`).join("");
    if(status){ status.textContent=`${ids.length} embed model(s)`; status.className="serving-ind status-ok"; }
  }catch(e){
    if(status){ status.textContent="error"; status.className="serving-ind status-bad"; }
  }
}
on("#emb-refresh","click", loadEmbeddingModels);
on("#emb-run","click", async ()=>{
  // manual model-id override (G-6): capability detection is a heuristic —
  // a model it misses can be typed here and is used verbatim
  const override = $("#emb-model-override")?.value?.trim();
  const model = override || $("#emb-model")?.value?.trim();
  const a = $("#emb-a")?.value?.trim();
  const b = $("#emb-b")?.value?.trim();
  const out = $("#emb-output");
  if(!model){ toast("Pick an embedding model", "bad"); return; }
  if(!a){ toast("Enter Text A", "bad"); return; }
  const btn = $("#emb-run");
  btn.disabled = true; btn.textContent = "embedding…";
  if(out) out.innerHTML = `<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Loading ${escHtml(model)} if needed (may take 30s)…</p>`;
  try{
    const rA = await api("POST", "/api/embeddings", {model, input: a});
    const vecA = rA.data?.[0]?.embedding || rA.embedding || [];
    const dimA = vecA.length;
    let html = `<p class="status-ok">Text A: ${dimA} dims — [${vecA.slice(0,8).map(v=>v.toFixed(4)).join(", ")}${dimA>8?" …":""}]</p>`;
    if(b){
      const rB = await api("POST", "/api/embeddings", {model, input: b});
      const vecB = rB.data?.[0]?.embedding || rB.embedding || [];
      // cosine
      let dot=0, na=0, nb=0;
      const n = Math.min(vecA.length, vecB.length);
      for(let i=0;i<n;i++){ dot+=vecA[i]*vecB[i]; na+=vecA[i]*vecA[i]; nb+=vecB[i]*vecB[i]; }
      const cos = dot / (Math.sqrt(na)*Math.sqrt(nb) || 1);
      html += `<p>Text B: ${vecB.length} dims</p><p class="${Math.abs(cos)>0.7?"status-ok":Math.abs(cos)>0.4?"status-warn":"status-bad"}">Cosine similarity: <strong>${cos.toFixed(4)}</strong> (${cos>0.8?"very similar":cos>0.6?"similar":cos>0.3?"weak":"dissimilar"})</p>`;
    }
    if(out) out.innerHTML = html;
    toast("Embeddings done", "ok");
  }catch(e){
    if(out) out.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`;
    toast(e.message, "bad");
  }
  btn.disabled = false; btn.textContent = "Get embeddings";
});
// auto-load when tab opened
document.querySelectorAll('nav button[data-tab="embeddings"]').forEach(btn=>{
  btn.addEventListener('click', ()=> setTimeout(loadEmbeddingModels, 200));
});

/* ---------------- decision (TypeSafe /v1/systemone) test ---------------- */
async function loadDecisionModels(){
  const sel = $("#dec-model");
  const status = $("#dec-status");
  if(!sel) return;
  try{
    const models = await api("GET", "/api/decision/models");
    const ids = models.map(m=>m.model_id);
    if(!ids.length){
      sel.innerHTML = '<option value="">(no decision models — Scan for a laya/kev GGUF and Configure)</option>';
      if(status){ status.textContent="no decision models"; status.className="serving-ind status-warn"; }
      return;
    }
    sel.innerHTML = ids.map(id=>`<option value="${escHtml(id)}">${escHtml(id)}</option>`).join("");
    if(status){ status.textContent=`${ids.length} decision model(s)`; status.className="serving-ind status-ok"; }
  }catch(e){
    if(status){ status.textContent="error"; status.className="serving-ind status-bad"; }
  }
}
on("#dec-refresh","click", loadDecisionModels);
// choice options: "key | description" lines -> {key: description|null}
function parseDecChoiceOpts(text){
  const out = {};
  for(const line of (text||"").split("\n")){
    const s = line.trim();
    if(!s) continue;
    const i = s.indexOf("|");
    out[i>0 ? s.slice(0,i).trim() : s] = i>0 ? s.slice(i+1).trim() || null : null;
  }
  return out;
}
on("#dec-run","click", async ()=>{
  const model = $("#dec-model")?.value?.trim();
  const state = $("#dec-state")?.value?.trim();
  const out = $("#dec-output");
  if(!model){ toast("Pick a decision model", "bad"); return; }
  if(!state){ toast("Enter a state to evaluate", "bad"); return; }
  const questions = {};
  const cq = $("#dec-choice-q")?.value?.trim();
  const cOpts = parseDecChoiceOpts($("#dec-choice-opts")?.value);
  if(cq && Object.keys(cOpts).length >= 2) questions.route = {type:"choice", instructions:cq, criteria:cOpts};
  if(!Object.keys(questions).length){ toast("Fill in the choice question and at least 2 options", "bad"); return; }
  const btn = $("#dec-run");
  btn.disabled = true; btn.textContent = "asking…";
  if(out) out.innerHTML = `<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Loading ${escHtml(model)} if needed (may take 30s)…</p>`;
  try{
    // ONE test path: straight through the llama-swap frontend, which
    // (v262+) routes POST /v1/systemone to the model named in the body —
    // same single-endpoint pattern as the other test tabs' swap routes.
    // through the FARM GATEWAY (:8090): it carries the access key +
    // per-model scoping AND usage tracking — direct llama-swap calls
    // (v262 routes /v1/systemone by body model) bypass key accounting
    // entirely, so decision/embedding/audio/vision usage vanished.
    const st = await api("GET", "/api/swap/status");
    if(!st.running) throw new Error("swap not running — Launch All first");
    // GATEWAY origin (:8090 on the host serving this page): carries the
    // access key (window.__keyHeader) → per-key scoping + usage row;
    // llama-swap :8080 would bypass accounting entirely
    const r = await fetch(`http://${window.location.hostname}:8090/v1/systemone`, {
      method: "POST",
      credentials: "include",   // session cookie → gateway resolves grants
      headers: {"Content-Type": "application/json",
                ...(_accessKey ? {Authorization: `Bearer ${_accessKey}`} : {})},
      body: JSON.stringify({model, state, questions}),
    });
    if(!r.ok){
      let msg = `HTTP ${r.status}`;
      try { msg = (await r.json())?.error?.message || msg; } catch(_){}
      throw new Error(msg);
    }
    const resp = await r.json();
    let html = "";
    for(const [qid, ans] of Object.entries(resp.answers || {})){
      if(ans.type === "choice"){
        const rows = Object.entries(ans.probabilities || {})
          .sort((a,b)=>b[1]-a[1])
          .map(([k,p])=>`<tr><td>${escHtml(k)}${k===ans.choice?' <span class="badge" style="background:var(--ok-dim);color:var(--ok)">top</span>':""}</td><td>${(p*100).toFixed(1)}%</td></tr>`).join("");
        const conf = ans.confidence;
        html += `<h4>${escHtml(qid)} → <strong>${escHtml(ans.choice)}</strong> <span class="${conf>0.7?"status-ok":conf>0.4?"status-warn":"status-bad"}">(confidence ${(conf*100).toFixed(1)}%)</span></h4>
          <table class="gpu-table"><thead><tr><th>option</th><th>probability</th></tr></thead><tbody>${rows}</tbody></table>`;
      }
    }
    if(resp.usage) html += `<p class="hint">input tokens: ${resp.usage.input_tokens} · output tokens: ${resp.usage.output_tokens}</p>`;
    if(out) out.innerHTML = html || `<p class="status-warn">no answers in response</p>`;
  }catch(e){
    if(out) out.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`;
    toast(e.message, "bad");
  }
  btn.disabled = false; btn.textContent = "Ask decision model";
});
// auto-load when tab opened
document.querySelectorAll('nav button[data-tab="decision"]').forEach(btn=>{
  btn.addEventListener('click', ()=> setTimeout(loadDecisionModels, 200));
});

/* ---------------- vision test ---------------- */
async function loadVisionModels(){
  const sel = $("#vis-model");
  const status = $("#vis-status");
  if(!sel) return;
  try{
    const models = await api("GET", "/api/vision/models");
    const ids = models.map(m=>m.model_id);
    if(!ids.length){
      sel.innerHTML = '<option value="">(no vision models — set an mmproj flag in Configure)</option>';
      if(status){ status.textContent="no vision models"; status.className="serving-ind status-warn"; }
      return;
    }
    sel.innerHTML = ids.map(id=>`<option value="${escHtml(id)}">${escHtml(id)}</option>`).join("");
    if(status){ status.textContent=`${ids.length} vision model(s)`; status.className="serving-ind status-ok"; }
  }catch(e){
    if(status){ status.textContent="error"; status.className="serving-ind status-bad"; }
  }
}
on("#vis-refresh","click", loadVisionModels);
on("#vis-file","change", ()=>{
  const f = $("#vis-file").files?.[0];
  const prev = $("#vis-preview");
  if(!f){ if(prev){ prev.style.display="none"; prev.src=""; } return; }
  if(!/image\/(png|jpeg)/.test(f.type)){ toast("PNG or JPG only", "bad"); $("#vis-file").value=""; return; }
  if(f.size > 20*1024*1024){ toast("Image too large (max 20 MB)", "bad"); $("#vis-file").value=""; return; }
  const rd = new FileReader();
  rd.onload = ()=>{ if(prev){ prev.src = rd.result; prev.style.display="block"; } };
  rd.readAsDataURL(f);
});
on("#vis-run","click", async ()=>{
  const model = $("#vis-model")?.value?.trim();
  const prompt = $("#vis-prompt")?.value?.trim() || "Describe this image.";
  const file = $("#vis-file").files?.[0];
  const out = $("#vis-output");
  if(!model){ toast("Pick a vision model", "bad"); return; }
  if(!file){ toast("Choose a PNG/JPG image", "bad"); return; }
  const btn = $("#vis-run");
  btn.disabled = true; btn.textContent = "running…";
  if(out) out.innerHTML = `<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Loading ${escHtml(model)} if needed (may take 30s+)…</p>`;
  try{
    const image = await new Promise((res, rej)=>{
      const rd = new FileReader();
      rd.onload = ()=>res(rd.result); rd.onerror = ()=>rej(new Error("read failed"));
      rd.readAsDataURL(file);
    });
    const r = await api("POST", "/api/vision", {model, prompt, image});
    const msg = r.choices?.[0]?.message?.content || "(empty response)";
    const ms = r.usage ? `${r.usage.prompt_tokens} prompt / ${r.usage.completion_tokens} completion tokens` : "";
    if(out) out.innerHTML = `<p class="status-ok">${escHtml(ms)}</p><pre style="white-space:pre-wrap;font-family:var(--font)">${escHtml(msg)}</pre>`;
    toast("Vision test done", "ok");
  }catch(e){
    if(out) out.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`;
    toast(e.message, "bad");
  }
  btn.disabled = false; btn.textContent = "Run vision test";
});
// auto-load when tab opened
document.querySelectorAll('nav button[data-tab="vision"]').forEach(btn=>{
  btn.addEventListener('click', ()=> setTimeout(loadVisionModels, 200));
});

function audioBufferToWav(buffer, targetRate){
  // mixdown to mono + linear resample to targetRate + 16-bit PCM WAV.
  // Pure JS (no OfflineAudioContext) — Firefox renders empty buffers for
  // OfflineAudioContext on some configs, which produced silent WAVs.
  const src = buffer.getChannelData(0);
  const srcRate = buffer.sampleRate;
  // mixdown other channels if present
  let mono;
  if(buffer.numberOfChannels > 1){
    mono = new Float32Array(src.length);
    for(let c = 0; c < buffer.numberOfChannels; c++){
      const d = buffer.getChannelData(c);
      for(let i = 0; i < d.length; i++) mono[i] += d[i] / buffer.numberOfChannels;
    }
  } else {
    mono = src;
  }
  const n = Math.max(1, Math.round(mono.length * targetRate / srcRate));
  const res = new Float32Array(n);
  for(let i = 0; i < n; i++){
    const j = Math.floor(i * (mono.length - 1) / (n - 1 || 1));
    res[i] = mono[Math.min(j, mono.length - 1)];
  }
  const buf = new ArrayBuffer(44 + n * 2);
  const v = new DataView(buf);
  const ws = (o, s)=>{ for(let i=0;i<s.length;i++) v.setUint8(o+i, s.charCodeAt(i)); };
  ws(0, "RIFF"); v.setUint32(4, 36 + n*2, true); ws(8, "WAVE");
  ws(12, "fmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, targetRate, true); v.setUint32(28, targetRate*2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  ws(36, "data"); v.setUint32(40, n*2, true);
  let o = 44;
  for(let i=0;i<n;i++, o+=2){ const x = Math.max(-1, Math.min(1, res[i])); v.setInt16(o, x < 0 ? x*0x8000 : x*0x7FFF, true); }
  return Promise.resolve(new Blob([buf], { type: "audio/wav" }));
}

/* ---------------- audio (ASR) test: browser mic -> text ---------------- */
const aud = { rec: null, chunks: [], stream: null, ac: null, an: null, raf: 0, t0: 0, blob: null };
async function loadAudioModels(){
  const sel = $("#aud-model");
  const status = $("#aud-status");
  if(!sel) return;
  try{
    const models = await api("GET", "/api/audio/models");
    const ids = models.map(m=>m.model_id);
    if(!ids.length){
      sel.innerHTML = '<option value="">(no ASR models — scan/add a qwen3-asr gguf)</option>';
      if(status){ status.textContent="no ASR models"; status.className="serving-ind status-warn"; }
      return;
    }
    sel.innerHTML = ids.map(id=>`<option value="${escHtml(id)}">${escHtml(id)}</option>`).join("");
    if(status){ status.textContent=`${ids.length} ASR model(s)`; status.className="serving-ind status-ok"; }
  }catch(e){
    if(status){ status.textContent="error"; status.className="serving-ind status-bad"; }
  }
}
on("#aud-refresh","click", loadAudioModels);
function audTimerStop(){
  cancelAnimationFrame(aud.t0 && aud.raf);
  const t = $("#aud-timer"); if(t) t.textContent = "0.0s";
  const lv = $("#aud-level"); if(lv) lv.textContent = "mic idle";
}
on("#aud-record","click", async ()=>{
  const btn = $("#aud-record");
  if(aud.rec && aud.rec.state === "recording"){ aud.rec.stop(); return; }
  if(!navigator.mediaDevices?.getUserMedia){
    const out = $("#aud-output");
    const isFF = /firefox/i.test(navigator.userAgent);
    const origin = location.origin;
    if(out) out.innerHTML = isFF ? `
      <p class="status-warn"><code>navigator.mediaDevices</code> is hidden — Firefox only exposes it on http for whitelisted origins.
      <b>about:config</b> → set <b>both</b> prefs to <code>true</code>:<br>
      <code>media.devices.insecure.enabled</code><br><code>media.getusermedia.insecure.enabled</code><br>
      then <b>fully quit Firefox (all windows)</b> and reopen <code>${escHtml(origin)}</code> — a reload is not enough.<br>
      Also check <code>privacy.resistFingerprinting</code> is <code>false</code> (it hides mediaDevices too).
      If the prefs reset or still fail, use your existing VPN/tunnel to expose 8199 locally and open <code>http://localhost:8199</code> (localhost is always secure, zero browser hacks).</p>`
      : `<p class="status-warn"><code>navigator.mediaDevices</code> is unavailable. Chrome/Edge/Brave: <code>chrome://flags/#unsafely-treat-insecure-origin-as-secure</code> → add <code>${escHtml(origin)}</code> → enable → relaunch. Or use your VPN/tunnel to expose 8199 locally and open <code>http://localhost:8199</code>.</p>`;
    toast("Mic API hidden by browser — see fix details below", "bad");
    const lv0 = $("#aud-level"); if(lv0) lv0.textContent = "mic API blocked";
    return;
  }
  // ask the user for permission first (browser prompt fires here).
  // Chromium on plain-LAN http blocks getUserMedia by default; the catch
  // below explains the per-browser override flag to enable it anyway.
  const lv = $("#aud-level");
  if(lv) lv.textContent = "awaiting mic permission…";
  try{
    aud.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  }catch(e){
    const name = e && e.name || "";
    if(name === "NotAllowedError" && !window.isSecureContext && location.hostname !== "localhost"){
      toast("Browser blocked mic on LAN http — see hint below the button to whitelist this page (no HTTPS needed)", "bad");
      const out = $("#aud-output");
      if(out) out.innerHTML = `<p class="status-warn">Your browser refuses the mic on plain-http LAN addresses by default. One-time fix (keeps HTTP, no HTTPS):<br>
      <b>Chrome/Edge/Brave:</b> open <code>chrome://flags/#unsafely-treat-insecure-origin-as-secure</code> → add <code>${escHtml(location.origin)}</code> → enable → relaunch.<br>
      <b>Firefox:</b> <code>about:config</code> → <code>media.devices.insecure.enabled</code> = <code>true</code> → reload.<br>
      Or open this dashboard via <code>http://${escHtml(location.hostname)}:8199</code> from the host itself (localhost is always allowed).</p>`;
      if(lv) lv.textContent = "mic blocked (insecure origin)";
      return;
    }
    const why = name === "NotAllowedError" ? "denied"
      : name === "NotFoundError" ? "no microphone found"
      : name === "NotReadableError" ? "mic busy (another app holds it)"
      : "unavailable";
    toast(`Microphone ${why} — allow mic access in the browser prompt (padlock icon to re-ask)`, "bad");
    if(lv) lv.textContent = "mic blocked";
    return;
  }
  // explicit user consent was granted by the prompt; remember choice for this page
  try{ localStorage.setItem("aud-mic-ok", "1"); }catch(_){}
  if(lv) lv.textContent = "mic allowed";
  aud.chunks = [];
  // Pick a recorder MIME this browser can ALSO decode with Web Audio.
  // Firefox records WebM/Opus but its decodeAudioData rejects WebM
  // ("unknown content type"), so its own recordings could never be
  // re-encoded to WAV and were sent raw (llama.cpp then failed to load
  // them). Ogg/Opus is recordable AND decodable on Firefox; Chromium
  // prefers WebM; Safari falls back to MP4/AAC.
  const _isFirefox = /firefox/i.test(navigator.userAgent);
  const _mimePrefs = _isFirefox
    ? ["audio/ogg;codecs=opus","audio/ogg","audio/webm;codecs=opus","audio/webm","audio/mp4"]
    : ["audio/webm;codecs=opus","audio/webm","audio/ogg;codecs=opus","audio/mp4"];
  const mime = _mimePrefs.find(t=>{ try{ return MediaRecorder.isTypeSupported(t); }catch(_){ return false; } }) || "";
  aud.rec = new MediaRecorder(aud.stream, mime ? { mimeType: mime } : undefined);
  aud.rec.ondataavailable = e => { if(e.data.size) aud.chunks.push(e.data); };
  aud.rec.onstop = ()=>{
    aud.blob = new Blob(aud.chunks, { type: aud.rec.mimeType || mime || "audio/webm" });
    aud.chunks = [];
    if(aud.stream){ aud.stream.getTracks().forEach(t=>t.stop()); aud.stream = null; }
    if(aud.ac){ aud.ac.close().catch(()=>{}); aud.ac = null; }
    cancelAnimationFrame(aud.raf);
    const pb = $("#aud-playback");
    if(pb){ pb.src = URL.createObjectURL(aud.blob); pb.style.display = "block"; }
    const btn2 = $("#aud-record");
    if(btn2){ btn2.disabled = false; btn2.textContent = "● Start recording"; }
    const run = $("#aud-run");
    if(run && aud.blob.size) run.disabled = false;
    const t = $("#aud-timer"); if(t) t.textContent = `${(aud.blob.size/1024).toFixed(1)} KB clip`;
    const lv = $("#aud-level"); if(lv) lv.textContent = "mic idle";
  };
  // live level meter
  try{
    aud.ac = new (window.AudioContext || window.webkitAudioContext)();
    const src = aud.ac.createMediaStreamSource(aud.stream);
    aud.an = aud.ac.createAnalyser();
    aud.an.fftSize = 256;
    src.connect(aud.an);
    const buf = new Uint8Array(aud.an.frequencyBinCount);
    const tick = ()=>{
      aud.an.getByteFrequencyData(buf);
      const avg = buf.reduce((a,b)=>a+b,0) / buf.length;
      const lv = $("#aud-level");
      if(lv) lv.textContent = avg > 5 ? `level: ${"▮".repeat(Math.min(10, Math.round(avg/10)))}` : "level: (quiet)";
      aud.raf = requestAnimationFrame(tick);
    };
    tick();
  }catch(e){ /* meter optional */ }
  aud.rec.start(250);
  aud.t0 = Date.now();
  btn.textContent = "■ Stop recording";
  lv.textContent = "recording…";
  const tickT = ()=>{
    if(!aud.rec || aud.rec.state !== "recording") return;
    const t = $("#aud-timer");
    if(t) t.textContent = `${((Date.now()-aud.t0)/1000).toFixed(1)}s`;
    aud.raf = requestAnimationFrame(tickT);
  };
  tickT();
});
on("#aud-run","click", async ()=>{
  const model = $("#aud-model")?.value?.trim();
  const prompt = $("#aud-prompt")?.value?.trim() || "Transcribe this audio.";
  const out = $("#aud-output");
  if(!model){ toast("Pick an ASR model", "bad"); return; }
  if(!aud.blob || !aud.blob.size){ toast("Record some audio first", "bad"); return; }
  const btn = $("#aud-run");
  btn.disabled = true; btn.textContent = "transcribing…";
  if(out) out.innerHTML = `<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Loading ${escHtml(model)} if needed (may take 30s+)…</p>`;
  try{
    // llama.cpp's audio decoder (miniaudio) only accepts WAV/MP3/FLAC —
    // MediaRecorder emits WebM/Opus, which falls through to the video
    // decoder and fails. Decode the clip in the browser and re-encode
    // as 16 kHz mono WAV before sending.
    let payloadBlob = aud.blob;
    // convert anything that isn't already WAV/MP3/FLAC (what llama.cpp's
    // audio decoder accepts). Covers Firefox's audio/ogg, Chrome's webm, etc.
    if(!/^audio\/(wav|x-wav|wave|mpeg|mp3|flac)/i.test(aud.blob.type)){
      let acx = null;
      try{
        const ab = await aud.blob.arrayBuffer();
        acx = new (window.AudioContext || window.webkitAudioContext)();
        const audioBuf = await acx.decodeAudioData(ab);
        payloadBlob = await audioBufferToWav(audioBuf, 16000);
      }catch(e){
        // llama.cpp's ASR decoder only reads WAV/MP3/FLAC. Forwarding a raw
        // WebM/Ogg clip just yields a confusing server-side
        // "Failed to load image or audio file"; stop with the real cause.
        const why = "Could not convert this recording to WAV ("
          + ((e && e.message) || e)
          + "). llama.cpp's ASR decoder needs WAV, MP3, or FLAC.";
        if(out) out.innerHTML = `<p class="status-bad">${escHtml(why)}</p>`;
        toast("Audio conversion failed — see the panel for details", "bad");
        btn.disabled = false; btn.textContent = "Transcribe";
        return;
      }finally{
        if(acx){ try{ await acx.close(); }catch(_){} }
      }
    }
    const dataUri = await new Promise((res, rej)=>{
      const rd = new FileReader();
      rd.onload = ()=>res(rd.result); rd.onerror = ()=>rej(new Error("read failed"));
      rd.readAsDataURL(payloadBlob);
    });
    const language = $("#aud-language")?.value || "English";
    const r = await api("POST", "/api/audio", { model, audio: dataUri, language });
    const lang = r.choices?.[0]?.message?.language || "";
    const msg = r.choices?.[0]?.message?.content || "(empty transcription)";
    const ms = (lang ? `lang: ${escHtml(lang)} · ` : "") + (r.usage ? `${r.usage.prompt_tokens} prompt / ${r.usage.completion_tokens} completion tokens` : "");
    if(out) out.innerHTML = `<p class="status-ok">${escHtml(ms)}</p><pre style="white-space:pre-wrap;font-family:var(--font)">${escHtml(msg)}</pre>`;
    toast("Transcription done", "ok");
  }catch(e){
    if(out) out.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`;
    toast(e.message, "bad");
  }
  btn.disabled = false; btn.textContent = "Transcribe";
});
// auto-load when tab opened
document.querySelectorAll('nav button[data-tab="audio"]').forEach(btn=>{
  btn.addEventListener('click', ()=> setTimeout(loadAudioModels, 200));
});

/* ---------------- Connect a client ---------------- */
let _connectKey = "";
let _connectModels = [];
async function _connectKeyOnce() {
  if (_connectKey !== undefined && _connectKey !== "") return _connectKey;
  try {
    const k = await api("GET", "/api/auth/my-key");
    _connectKey = k.key || "";
  } catch (_) {
    _connectKey = "";
  }
  return _connectKey;
}
async function loadConnect(model) {
  const box = $("#connect-clients");
  const sel = $("#connect-model");
  const note = $("#connect-key-note");
  const kindNote = $("#connect-kind-note");
  if (!box) return;
  box.innerHTML = '<p class="hint">Loading client configs…</p>';
  try {
    const key = await _connectKeyOnce();
    if (note) {
      note.textContent = key
        ? "Using your logged-in key. Treat copied snippets as secrets."
        : "No personal access key found (console session). Create one on the Access page; snippets use <your-key> for now.";
    }
    const qs = model ? `?model=${encodeURIComponent(model)}` : "";
    const r = await api("GET", "/api/onboarding/clients" + qs);
    _connectModels = r.models || [];
    if (sel) {
      const prev = sel.value;
      sel.innerHTML = _connectModels.length
        ? _connectModels.map(m => {
            const kinds = (m.kinds && m.kinds.length) ? m.kinds : [m.kind || "chat"];
            const label = kinds.length > 1 || kinds[0] !== "chat"
              ? ` · ${kinds.join(" · ")}` : "";
            return `<option value="${escHtml(m.id)}">${escHtml(m.name || m.id)}${escHtml(label)}</option>`;
          }).join("")
        : '<option value="">(no configured models)</option>';
      const want = model || r.model || prev;
      if (want && _connectModels.some(m => m.id === want)) sel.value = want;
    }
    const kinds = (r.kinds && r.kinds.length) ? r.kinds : [r.kind || "chat"];
    if (kindNote) {
      kindNote.textContent = kinds.includes("chat")
        ? (kinds.length > 1 ? `This model is ${kinds.join(" + ")}.` : "")
        : `This model is ${kinds.join(" + ")}. Chat clients are shown but marked not applicable — pick a chat model to use them.`;
    }
    const token = key || "<your-key>";
    const cards = (r.clients || []).map((c, i) => {
      const snippet = String(c.snippet || "").split("<your-key>").join(token);
      const bad = c.compatible === false;
      return `
      <div class="card" style="padding:12px${bad ? ";opacity:.62" : ""}">
        <div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">
          <div><strong>${escHtml(c.name)}</strong>
            <p class="hint" style="margin:4px 0">${escHtml(c.description || "")}</p></div>
          <span class="serving-ind ${bad ? "status-warn" : ""}">${bad ? "not applicable" : escHtml(c.kind || "config")}</span>
        </div>
        <pre class="connect-snippet" id="connect-snippet-${i}">${escHtml(snippet)}</pre>
        <button type="button" class="small" data-copy-target="connect-snippet-${i}" ${bad ? "disabled title=\"Not applicable to this model type\"" : ""}>Copy</button>
      </div>`;
    }).join("");
    box.innerHTML = cards || '<p class="hint">No client configs available.</p>';
    api("POST", "/api/onboarding/mark", { event: "connect_viewed" }).catch(() => {});
  } catch (e) {
    box.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`;
  }
}
on("#connect-model", "change", (e) => loadConnect(e.currentTarget.value));
async function testConnect() {
  const btn = $("#connect-test");
  const st = $("#connect-test-status");
  btn.disabled = true;
  if (st) st.textContent = "Testing…";
  try {
    const model = $("#connect-model")?.value || "";
    const r = await api("POST", "/api/onboarding/test", { model }, 320000);
    if (st) st.innerHTML = `<span class="status-ok">OK — ${escHtml(String(r.models))} models visible, ${escHtml(r.model)} replied ${escHtml(JSON.stringify(r.reply || ""))}</span>`;
    api("POST", "/api/onboarding/mark", { event: "first_chat" }).catch(() => {});
  } catch (e) {
    if (st) st.innerHTML = `<span class="status-bad">${escHtml(e.message)}</span>`;
  }
  btn.disabled = false;
}
on("#connect-test", "click", testConnect);
document.addEventListener("click", async (e) => {
  const b = e.target.closest && e.target.closest("[data-copy-target]");
  if (!b) return;
  const el = document.getElementById(b.dataset.copyTarget);
  if (!el) return;
  try {
    await copyText(el.textContent || "");
    toast("copied", "ok");
  } catch (_) {
    toast("clipboard unavailable — select and copy manually", "bad");
  }
});

/* ---------------- chat test (native, no chainlit) ---------------- */
let chatHistory = [];
let chatAbort = null;
async function loadChat() {
  // called on tab open: refresh the model list (cheap), keep history
  await loadChatModels();
}
async function loadChatModels() {
  const pill = $("#chat-status");
  const sel = $("#chat-model");
  const count = $("#chat-count");
  if (!sel) return;
  try {
    const s = await api("GET", "/api/chat/models");
    if (pill) {
      pill.className = `serving-ind ${s.running ? "status-ok" : "status-warn"}`;
      pill.textContent = s.running ? "ready" : "swap down";
    }
    const prev = sel.value;
    const models = s.models || [];
    sel.innerHTML = models.length
      ? models.map(m => `<option value="${escHtml(m.id)}">${escHtml(m.id)} ${m.loaded ? "● loaded" : "○ will load"}</option>`).join("")
      : '<option value="">(no models — Launch All first)</option>';
    if (prev && models.some(m => m.id === prev)) sel.value = prev;
    if (count) {
      const nLoaded = models.filter(m => m.loaded).length;
      count.textContent = s.running ? `${nLoaded}/${models.length} loaded — picking an unloaded model loads it on first message.` : "";
    }
    if (!s.running) toast("llama-swap is down — no models can load. Go to the Launch tab → Launch All.", "bad");
  } catch (err) {
    if (pill) { pill.className = "serving-ind status-bad"; pill.textContent = "error"; }
  }
}
// shared fenced-code renderer: syntax highlight via highlight.js when loaded,
// fall back to escaped plain text. Both chat surfaces use this so a code block
// always gets the .chat-code treatment (marked's default <pre> does not).
// The vendored bundle registers all 192 highlight.js languages; auto-detection
// is restricted to a common subset so an unlabeled fence stays fast.
const CHAT_HLJS_AUTO = [
  "xml", "javascript", "typescript", "python", "bash", "shell", "json", "yaml",
  "css", "sql", "go", "rust", "java", "cpp", "c", "csharp", "php", "ruby",
  "markdown", "ini", "diff", "dockerfile", "powershell", "kotlin", "swift",
];
function chatCodeHtml(code, lang) {
  const hl = window.hljs;
  const l = String(lang || "").trim().split(/\s+/)[0].toLowerCase();
  // Mermaid fences become diagram containers; mermaid.run() turns the text
  // into an SVG after the block is in the DOM (see renderMermaidIn).
  if (l === "mermaid" || l === "mmd") {
    return `<pre class="mermaid">${escHtml(String(code))}</pre>`;
  }
  let inner;
  try {
    if (hl && l && hl.getLanguage(l)) {
      inner = hl.highlight(String(code), { language: l, ignoreIllegals: true }).value;
    } else if (hl) {
      inner = hl.highlightAuto(String(code), CHAT_HLJS_AUTO).value;
    } else {
      inner = escHtml(code);
    }
  } catch (_) {
    inner = escHtml(code);
  }
  const langCls = l ? ` language-${escHtml(l)}` : "";
  return `<pre class="chat-code"><code class="hljs${langCls}">${inner}</code></pre>`;
}
let _mermaidReady = false;
let _mermaidLoadPromise = null;
// Mermaid is ~2.6 MB, so it is loaded on demand the first time a chat message
// actually contains a ```mermaid fence, never on the normal dashboard load.
function _mermaidEnsure() {
  if (window.mermaid) return Promise.resolve(true);
  if (_mermaidLoadPromise) return _mermaidLoadPromise;
  _mermaidLoadPromise = new Promise((resolve) => {
    const s = document.createElement("script");
    s.src = "/static/vendor/mermaid/mermaid.min.js";
    s.async = true;
    s.onload = () => resolve(!!window.mermaid);
    s.onerror = () => { _mermaidLoadPromise = null; resolve(false); };
    document.head.appendChild(s);
  });
  return _mermaidLoadPromise;
}
function _mermaidInit() {
  const m = window.mermaid;
  if (!m) return false;
  if (_mermaidReady) return true;
  try {
    m.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: "dark",
      fontFamily: getComputedStyle(document.body).fontFamily || "sans-serif",
    });
    _mermaidReady = true;
  } catch (_) {}
  return _mermaidReady;
}
// Render any not-yet-processed mermaid fences inside an already-attached
// message. Only called after a message is final (history load / stream end):
// rendering a partial diagram mid-stream would fail and flicker.
async function renderMermaidIn(root) {
  if (!root || !root.querySelector("pre.mermaid:not([data-processed])")) return;
  if (!(await _mermaidEnsure()) || !_mermaidInit()) return;
  const nodes = root.querySelectorAll("pre.mermaid:not([data-processed])");
  if (!nodes.length) return;
  try {
    await window.mermaid.run({ nodes: Array.from(nodes) });
  } catch (_) {
    nodes.forEach(n => {
      if (!n.getAttribute("data-processed")) n.setAttribute("data-processed", "error");
    });
  }
}
// minimal markdown: code fences, inline code, bold, paragraphs (no deps)
function chatMd(src) {
  const parts = String(src || "").split("```");
  let out = "";
  for (let i = 0; i < parts.length; i++) {
    if (i % 2 === 1) {
      const nl = parts[i].indexOf("\n");
      const info = (nl >= 0 ? parts[i].slice(0, nl) : "").trim();
      const code = (nl >= 0 ? parts[i].slice(nl + 1) : parts[i]).replace(/\n$/, "");
      out += chatCodeHtml(code, info);
    } else {
      out += escHtml(parts[i])
        .replace(/`([^`\n]+)`/g, "<code>$1</code>")
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .split(/\n{2,}/).map(p => p.trim() ? `<p>${p.replace(/\n/g, "<br>")}</p>` : "").join("");
    }
  }
  return out || "<p></p>";
}
function chatScroll() {
  const log = $("#chat-log");
  if (log) log.scrollTop = log.scrollHeight;
}
function chatAdd(role, text) {
  const log = $("#chat-log");
  if (!log) return null;
  const div = document.createElement("div");
  div.className = `chat-msg chat-${role} asst-msg-in`;
  setTimeout(() => div.classList.remove("asst-msg-in"), 260);
  div.innerHTML = role === "user" ? `<div>${escHtml(text)}</div>` : mdBlockHtml(text);
  log.appendChild(div);
  if (role !== "user") renderMermaidIn(div);
  chatScroll();
  return div;
}
async function sendChat() {
  const model = $("#chat-model")?.value?.trim();
  const input = $("#chat-input");
  const text = (input?.value || "").trim();
  if (!model) { toast("Pick a model first", "bad"); return; }
  if (!text || chatAbort) return;
  chatHistory.push({ role: "user", content: text });
  chatAdd("user", text);
  input.value = "";
  const sendBtn = $("#chat-send");
  const stopBtn = $("#chat-stop");
  sendBtn.disabled = true;
  stopBtn.disabled = false;
  const t0 = performance.now();
  let ttft = null, nTok = 0, full = "", reasoning = "", timings = null;
  const holder = chatAdd("assistant", "");
  // Persistent skeleton: rebuilding innerHTML on every token reset animations,
  // selection and scroll. Only these two markdown blocks are patched (RAF).
  holder.innerHTML = "";
  const rBox = document.createElement("details");
  rBox.className = "chat-reasoning";
  rBox.hidden = true;
  rBox.innerHTML = '<summary>Thinking…</summary><div class="chat-reasoning-body"></div>';
  const rMd = document.createElement("div");
  rMd.className = "md-block";
  rBox.querySelector(".chat-reasoning-body").appendChild(rMd);
  const aBox = document.createElement("div");
  aBox.className = "chat-answer";
  const hint = document.createElement("p");
  hint.className = "hint";
  hint.innerHTML = `⏳ Loading <code>${escHtml(model)}</code>… (first load can take a while)`;
  const aMd = document.createElement("div");
  aMd.className = "md-block";
  aBox.append(hint, aMd);
  holder.append(rBox, aBox);
  let renderRaf = 0;
  const doRender = () => {
    renderRaf = 0;
    if (reasoning) {
      rBox.hidden = false;
      rMd.innerHTML = renderMarkdown(reasoning);
    }
    if (full) {
      aMd.classList.add("asst-streaming");
      aMd.innerHTML = renderMarkdown(full);
      if (hint.parentNode) hint.remove();
    }
    chatScroll();
  };
  const render = () => {
    if (!renderRaf) renderRaf = requestAnimationFrame(doRender);
  };
  const finalize = () => {
    if (renderRaf) { cancelAnimationFrame(renderRaf); renderRaf = 0; }
    aMd.classList.remove("asst-streaming");
    if (full) {
      aMd.innerHTML = renderMarkdown(full);
      if (hint.parentNode) hint.remove();
    }
    if (reasoning) {
      rBox.hidden = false;
      rMd.innerHTML = renderMarkdown(reasoning);
    }
  };
  chatAbort = new AbortController();
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model,
        messages: chatHistory,
        system_prompt: $("#chat-system")?.value || "",
        temperature: parseFloat($("#chat-temp")?.value) || 0.7,
        max_tokens: parseInt($("#chat-max")?.value, 10) || 1024,
      }),
      signal: chatAbort.signal,
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(d.detail || res.statusText);
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const ln of lines) {
        const t = ln.trim();
        if (!t.startsWith("data:")) continue;
        const payload = t.slice(5).trim();
        if (payload === "[DONE]") continue;
        let ev;
        try { ev = JSON.parse(payload); } catch (_) { continue; }
        if (ev.error) throw new Error(ev.error);
        if (ev.timings) timings = ev.timings;
        const d = (ev.choices && ev.choices[0] && ev.choices[0].delta) || {};
        const delta = d.content || "";
        const rDelta = d.reasoning_content || "";
        if (!delta && !rDelta) continue;
        if (ttft === null) ttft = (performance.now() - t0) / 1000;
        nTok++;
        if (rDelta) reasoning += rDelta;
        if (delta) full += delta;
        if (delta || rDelta) render();
      }
    }
    finalize();
    if (ttft === null) {
      aBox.innerHTML = `<p class="status-bad">No output from \`${escHtml(model)}\` — check the Launch tab / swap log for load errors.</p>`;
      chatAbort = null;
      sendBtn.disabled = false;
      stopBtn.disabled = true;
      return;
    }
    if (full) {
      chatHistory.push({ role: "assistant", content: full });
      api("POST", "/api/onboarding/mark", { event: "first_chat",
        extra: { model } }).catch(() => {});
    } else if (reasoning) {
      aBox.innerHTML = `<p class="chat-meta">Model streamed reasoning but no final answer.</p>`;
    }
    const genS = (performance.now() - t0) / 1000;
    // Match the usage/Performance numbers: llama.cpp's final streamed
    // `timings` block is the server's own decode measurement (predicted
    // tokens / decode seconds, prefill excluded). The old math counted
    // SSE delta CHUNKS and wall-clock time, so it drifted with chunking,
    // network gaps, reasoning output, and load time.
    const srv = timings || {};
    const srvN = Number(srv.predicted_n);
    const srvTps = Number(srv.predicted_per_second);
    const tokCount = Number.isFinite(srvN) && srvN > 0 ? srvN : nTok;
    const srvMs = Number(srv.predicted_ms);
    const decodeS = Number.isFinite(srvMs) && srvMs > 0
      ? srvMs / 1000 : Math.max(0, genS - ttft);
    const tps = Number.isFinite(srvTps) && srvTps > 0
      ? srvTps.toFixed(1)
      : (decodeS > 0 && tokCount > 1 ? ((tokCount - 1) / decodeS).toFixed(1) : "0");
    const label = (Number.isFinite(srvTps) && srvTps > 0) ? "" : "~";
    const meta = document.createElement("div");
    meta.className = "chat-meta";
    meta.textContent = `${model} — TTFT ${ttft.toFixed(2)}s · ${label}${tps} tok/s · ${tokCount} tokens · ${decodeS.toFixed(1)}s decode`;
    holder.appendChild(meta);
    renderMermaidIn(holder);
    chatScroll();
  } catch (e) {
    finalize();
    if (e.name === "AbortError") {
      if (full) {
        chatHistory.push({ role: "assistant", content: full + " …(stopped)" });
        renderMermaidIn(holder);
      } else if (reasoning) {
        aBox.innerHTML = `<p class="status-bad">Stopped before the final answer.</p>`;
      } else {
        aBox.innerHTML = `<p class="status-bad">Stopped.</p>`;
      }
    } else {
      aBox.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`;
    }
  }
  chatAbort = null;
  sendBtn.disabled = false;
  stopBtn.disabled = true;
}
on("#chat-send", "click", sendChat);
on("#chat-stop", "click", () => { if (chatAbort) chatAbort.abort(); });
on("#chat-clear", "click", () => { chatHistory = []; const log = $("#chat-log"); if (log) log.innerHTML = ""; });
on("#chat-refresh", "click", loadChatModels);
on("#chat-input", "keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") sendChat(); });

/* ---------------- settings ---------------- */
/* theme registry: each pair = [darkSuffix, lightSuffix, displayName, swatchColors] */
const THEMES = [
  { id: "obsidian", name: "Obsidian", dark: "obsidian-dark", light: "obsidian-light",
    swatch: ["#0a0b0e", "#b7a4ff", "#a855f7"] },
  { id: "labradorite", name: "Labradorite", dark: "labradorite-dark", light: "labradorite-light",
    swatch: ["#0b1114", "#4fd1c5", "#ffc857"] },
  { id: "steel", name: "Hematite", dark: "steel-dark", light: "steel-light",
    swatch: ["#1b1d20", "#c7cfda", "#ff9a3c"] },
  { id: "smokyquartz", name: "Smoky Quartz", dark: "smokyquartz-dark", light: "smokyquartz-light",
    swatch: ["#1b1815", "#c9a27e", "#a9c6d8"] },
  { id: "moonstone", name: "Moonstone", dark: "moonstone-dark", light: "moonstone-light",
    swatch: ["#141923", "#d6e2ff", "#c9b6ff"] },

  { id: "pearl", name: "Pearl", dark: "pearl-dark", light: "pearl-light",
    swatch: ["#2a2630", "#f2d6e6", "#bcd8e6"] },
  { id: "nord", name: "Blue Agate", dark: "nord-dark", light: "nord-light",
    swatch: ["#2e3440", "#88c0d0", "#a3be8c"] },
  { id: "sodalite", name: "Sodalite", dark: "sodalite-dark", light: "sodalite-light",
    swatch: ["#0a1430", "#5b8cff", "#d6d9e8"] },
  { id: "sapphire", name: "Sapphire", dark: "sapphire-dark", light: "sapphire-light",
    swatch: ["#081a3d", "#3d8bff", "#ffc857"] },
  { id: "arctic", name: "Aquamarine", dark: "arctic-dark", light: "arctic-light",
    swatch: ["#20344d", "#6fd3ff", "#d8ecff"] },
  { id: "larimar", name: "Larimar", dark: "larimar-dark", light: "larimar-light",
    swatch: ["#041a2b", "#5fe0d0", "#ffc857"] },
  { id: "tropical", name: "Turquoise", dark: "tropical-dark", light: "tropical-light",
    swatch: ["#04262c", "#2ee6c8", "#ff8a5c"] },
  { id: "everforest", name: "Moss Agate", dark: "everforest-dark", light: "everforest-light",
    swatch: ["#2a2f38", "#a7c080", "#dbbc7f"] },
  { id: "emerald", name: "Emerald", dark: "emerald-dark", light: "emerald-light",
    swatch: ["#0d3527", "#2fe89a", "#ffd166"] },
  { id: "peridot", name: "Peridot", dark: "peridot-dark", light: "peridot-light",
    swatch: ["#1a2208", "#b6e33e", "#ff9b54"] },
  { id: "bloodstone", name: "Bloodstone", dark: "bloodstone-dark", light: "bloodstone-light",
    swatch: ["#0c1a12", "#e0455a", "#58d6a6"] },
  { id: "tourmaline", name: "Tourmaline", dark: "tourmaline-dark", light: "tourmaline-light",
    swatch: ["#0e2018", "#ff4f9a", "#4fe0a0"] },
  { id: "tanzanite", name: "Tanzanite", dark: "tanzanite-dark", light: "tanzanite-light",
    swatch: ["#140f2e", "#8f7bff", "#c9d2e6"] },
  { id: "lavender", name: "Amethyst", dark: "lavender-dark", light: "lavender-light",
    swatch: ["#2f2a50", "#c4b5fd", "#f4b5fd"] },
  { id: "cyberpunk", name: "Fluorite", dark: "cyberpunk-dark", light: "cyberpunk-light",
    swatch: ["#0d0714", "#f9f002", "#00f0ff"] },
  { id: "rhodonite", name: "Rhodonite", dark: "rhodonite-dark", light: "rhodonite-light",
    swatch: ["#2a0c18", "#e84a86", "#d6b26a"] },
  { id: "sakura", name: "Rose Quartz", dark: "sakura-dark", light: "sakura-light",
    swatch: ["#2b1622", "#ff8ac2", "#ff9ecf"] },
  { id: "garnet", name: "Garnet", dark: "garnet-dark", light: "garnet-light",
    swatch: ["#2a0a0a", "#c1272d", "#e0a458"] },
  { id: "ruby", name: "Ruby", dark: "ruby-dark", light: "ruby-light",
    swatch: ["#41100d", "#ef2a33", "#ffc857"] },
  { id: "fireopal", name: "Fire Opal", dark: "fireopal-dark", light: "fireopal-light",
    swatch: ["#2a0d06", "#ff6b2c", "#43e0d0"] },
  { id: "tigerseye", name: "Tiger's Eye", dark: "tigerseye-dark", light: "tigerseye-light",
    swatch: ["#20130a", "#e08a2e", "#ffd98a"] },
  { id: "topaz", name: "Topaz", dark: "topaz-dark", light: "topaz-light",
    swatch: ["#2b1a06", "#ffb627", "#4fd8c8"] },
  { id: "amberterm", name: "Amber Terminal", genre: "retro", dark: "amberterm-dark", light: "amberterm-light",
    swatch: ["#140f06", "#ffb000", "#ff7a00"] },
  { id: "c64", name: "Commodore 64", genre: "retro", dark: "c64-dark", light: "c64-light",
    swatch: ["#14123a", "#8f88ff", "#6f68ff"] },
  { id: "gameboy", name: "Game Boy", genre: "retro", dark: "gameboy-dark", light: "gameboy-light",
    swatch: ["#0d1708", "#9fe05a", "#6fcf3f"] },
  { id: "vaporwave", name: "Vaporwave", genre: "retro", dark: "vaporwave-dark", light: "vaporwave-light",
    swatch: ["#160b2e", "#ff71ce", "#01cdfe"] },
  { id: "blueprint", name: "Blueprint", genre: "retro", dark: "blueprint-dark", light: "blueprint-light",
    swatch: ["#061d36", "#58c7ff", "#9adcff"] },
  { id: "oscilloscope", name: "Oscilloscope", genre: "retro", dark: "oscilloscope-dark", light: "oscilloscope-light",
    swatch: ["#04140b", "#4dff88", "#8affb0"] },
  { id: "nes", name: "8-Bit NES", genre: "retro", dark: "nes-dark", light: "nes-light",
    swatch: ["#17181a", "#e60012", "#9a9a9a"] },
  { id: "floppy", name: "Floppy Disk", genre: "retro", dark: "floppy-dark", light: "floppy-light",
    swatch: ["#1a1d24", "#7aa2ff", "#ff8a5c"] },
  { id: "wii", name: "Wii", genre: "retro", dark: "wii-dark", light: "wii-light",
    swatch: ["#1c1f24", "#38bdf8", "#7dd3fc"] },
  { id: "nds", name: "Nintendo DS", genre: "retro", dark: "nds-dark", light: "nds-light",
    swatch: ["#171a21", "#2f8df0", "#6aa9ff"] },
  { id: "n3ds", name: "Nintendo 3DS", genre: "retro", dark: "n3ds-dark", light: "n3ds-light",
    swatch: ["#1a1418", "#ff3b4e", "#ff6b7a"] },
  { id: "gamecube", name: "GameCube", genre: "retro", dark: "gamecube-dark", light: "gamecube-light",
    swatch: ["#171329", "#a78bfa", "#ff9e3d"] },
  { id: "ps2", name: "PlayStation 2", genre: "retro", dark: "ps2-dark", light: "ps2-light",
    swatch: ["#10151f", "#2d7dff", "#7aa2ff"] },
  { id: "ps1", name: "PlayStation", genre: "retro", dark: "ps1-dark", light: "ps1-light",
    swatch: ["#1a1a1c", "#e60012", "#3b82f6"] },
  { id: "snes", name: "Super Nintendo", genre: "retro", dark: "snes-dark", light: "snes-light",
    swatch: ["#1b1926", "#8b6cf0", "#6aa9ff"] },
  { id: "n64", name: "Nintendo 64", genre: "retro", dark: "n64-dark", light: "n64-light",
    swatch: ["#1b1b1b", "#e60012", "#2d7dff"] },
  { id: "dreamcast", name: "Dreamcast", genre: "retro", dark: "dreamcast-dark", light: "dreamcast-light",
    swatch: ["#161b1f", "#ff6b00", "#ff9a5a"] },
  { id: "xbox", name: "Xbox", genre: "retro", dark: "xbox-dark", light: "xbox-light",
    swatch: ["#141a14", "#7bd84a", "#a3e635"] },
  { id: "psp", name: "PSP", genre: "retro", dark: "psp-dark", light: "psp-light",
    swatch: ["#16181d", "#7aa2ff", "#c0c8d8"] },
  { id: "genesis", name: "Genesis", genre: "retro", dark: "genesis-dark", light: "genesis-light",
    swatch: ["#17141a", "#ff3b5c", "#3b82f6"] },
  { id: "dbz", name: "Dragon Ball Z", genre: "shows", dark: "dbz-dark", light: "dbz-light",
    swatch: ["#10182b", "#ff8a00", "#3b82f6"] },
  { id: "naruto", name: "Naruto", genre: "shows", dark: "naruto-dark", light: "naruto-light",
    swatch: ["#1b1208", "#ff8c1a", "#ffd166"] },
  { id: "onepiece", name: "One Piece", genre: "shows", dark: "onepiece-dark", light: "onepiece-light",
    swatch: ["#101b2a", "#e63946", "#ffd166"] },
  { id: "sailormoon", name: "Sailor Moon", genre: "shows", dark: "sailormoon-dark", light: "sailormoon-light",
    swatch: ["#24122b", "#ff8ac2", "#ffd166"] },
  { id: "pokemon", name: "Pokémon", genre: "shows", dark: "pokemon-dark", light: "pokemon-light",
    swatch: ["#1a1710", "#ffcb05", "#3d7dca"] },
  { id: "adventuretime", name: "Adventure Time", genre: "shows", dark: "adventuretime-dark", light: "adventuretime-light",
    swatch: ["#101c24", "#7fffd4", "#ff6ec7"] },
  { id: "rickmorty", name: "Rick & Morty", genre: "shows", dark: "rickmorty-dark", light: "rickmorty-light",
    swatch: ["#0e1b18", "#97ce4c", "#00b0c8"] },
  { id: "simpsons", name: "The Simpsons", genre: "shows", dark: "simpsons-dark", light: "simpsons-light",
    swatch: ["#171a2e", "#ffd90f", "#4f9dff"] },
  { id: "spongebob", name: "SpongeBob", genre: "shows", dark: "spongebob-dark", light: "spongebob-light",
    swatch: ["#0c1e2a", "#ffd93d", "#3bb3d9"] },
  { id: "strangerthings", name: "Stranger Things", genre: "shows", dark: "strangerthings-dark", light: "strangerthings-light",
    swatch: ["#0e0a0a", "#e50914", "#ff2d55"] },
  { id: "breakingbad", name: "Breaking Bad", genre: "shows", dark: "breakingbad-dark", light: "breakingbad-light",
    swatch: ["#131810", "#ffd54f", "#7cb342"] },
  { id: "got", name: "Game of Thrones", genre: "shows", dark: "got-dark", light: "got-light",
    swatch: ["#12161c", "#c9a227", "#b22222"] },
  { id: "office", name: "The Office", genre: "shows", dark: "office-dark", light: "office-light",
    swatch: ["#1b1f24", "#4a90e2", "#a0a8b8"] },
  { id: "batmantas", name: "Batman: TAS", genre: "shows", dark: "batmantas-dark", light: "batmantas-light",
    swatch: ["#12141a", "#ffd166", "#4f6bff"] },
  { id: "avatar", name: "Avatar: TLA", genre: "shows", dark: "avatar-dark", light: "avatar-light",
    swatch: ["#0b1f2a", "#4dd0e1", "#ff8a3d"] },
  { id: "dune", name: "Dune", genre: "books", dark: "dune-dark", light: "dune-light",
    swatch: ["#1a1206", "#e08a2e", "#4f9dff"] },
  { id: "neuromancer", name: "Neuromancer", genre: "books", dark: "neuromancer-dark", light: "neuromancer-light",
    swatch: ["#081418", "#00e5ff", "#ff2d95"] },
  { id: "foundation", name: "Foundation", genre: "books", dark: "foundation-dark", light: "foundation-light",
    swatch: ["#101728", "#d4af37", "#5b8dff"] },
  { id: "martian", name: "The Martian", genre: "books", dark: "martian-dark", light: "martian-light",
    swatch: ["#1a0e0a", "#ff6b3d", "#9aa8b8"] },
  { id: "lotr", name: "The Lord of the Rings", genre: "books", dark: "lotr-dark", light: "lotr-light",
    swatch: ["#121a10", "#d4af37", "#7ec850"] },
  { id: "harrypotter", name: "Harry Potter", genre: "books", dark: "harrypotter-dark", light: "harrypotter-light",
    swatch: ["#1a0e12", "#d4af37", "#a32638"] },
  { id: "nameofthewind", name: "The Name of the Wind", genre: "books", dark: "nameofthewind-dark", light: "nameofthewind-light",
    swatch: ["#1a1208", "#d99a4e", "#6aa9ff"] },
  { id: "mistborn", name: "Mistborn", genre: "books", dark: "mistborn-dark", light: "mistborn-light",
    swatch: ["#15171c", "#6fa8ff", "#c97c3d"] },
  { id: "witcher", name: "The Witcher", genre: "books", dark: "witcher-dark", light: "witcher-light",
    swatch: ["#14140f", "#d4af37", "#b22222"] },
  { id: "warhammer40k", name: "Warhammer 40,000", genre: "books", dark: "warhammer40k-dark", light: "warhammer40k-light",
    swatch: ["#120c0c", "#d4af37", "#b22222"] },
  { id: "firstlaw", name: "The First Law", genre: "books", dark: "firstlaw-dark", light: "firstlaw-light",
    swatch: ["#141416", "#b08d57", "#8b1a1a"] },
  { id: "asoiaf", name: "A Song of Ice and Fire", genre: "books", dark: "asoiaf-dark", light: "asoiaf-light",
    swatch: ["#0e1520", "#6fa8ff", "#d94a3d"] },
  { id: "hungergames", name: "The Hunger Games", genre: "books", dark: "hungergames-dark", light: "hungergames-light",
    swatch: ["#16130e", "#ff8c1a", "#c0c0c0"] },
  { id: "darkmaterials", name: "His Dark Materials", genre: "books", dark: "darkmaterials-dark", light: "darkmaterials-light",
    swatch: ["#101420", "#d4af37", "#5b8dff"] },
  { id: "discworld", name: "Discworld", genre: "books", dark: "discworld-dark", light: "discworld-light",
    swatch: ["#1b1026", "#d4af37", "#8b5cf6"] },
  { id: "netflix", name: "Netflix", genre: "famous", dark: "netflix-dark", light: "netflix-light",
    swatch: ["#141414", "#e50914", "#b20710"] },
  { id: "youtube", name: "YouTube", genre: "famous", dark: "youtube-dark", light: "youtube-light",
    swatch: ["#0f0f0f", "#ff0000", "#ff0000"] },
  { id: "facebook", name: "Facebook", genre: "famous", dark: "facebook-dark", light: "facebook-light",
    swatch: ["#18191a", "#1877f2", "#1877f2"] },
  { id: "twitter", name: "Twitter", genre: "famous", dark: "twitter-dark", light: "twitter-light",
    swatch: ["#000000", "#1d9bf0", "#1d9bf0"] },
  { id: "pornhub", name: "The Hub", genre: "famous", dark: "pornhub-dark", light: "pornhub-light",
    swatch: ["#1b1b1b", "#ffa31a", "#ffa31a"] },
  { id: "spotify", name: "Spotify", genre: "famous", dark: "spotify-dark", light: "spotify-light",
    swatch: ["#121212", "#1db954", "#1ed760"] },
  { id: "discord", name: "Discord", genre: "famous", dark: "discord-dark", light: "discord-light",
    swatch: ["#1e1f22", "#5865f2", "#5865f2"] },
  { id: "reddit", name: "Reddit", genre: "famous", dark: "reddit-dark", light: "reddit-light",
    swatch: ["#0b1416", "#ff4500", "#ff8717"] },
  { id: "twitch", name: "Twitch", genre: "famous", dark: "twitch-dark", light: "twitch-light",
    swatch: ["#0e0e10", "#9146ff", "#bf94ff"] },
  { id: "instagram", name: "Instagram", genre: "famous", dark: "instagram-dark", light: "instagram-light",
    swatch: ["#000000", "#e1306c", "#ff9f43"] },
];

function currentTheme() {
  return localStorage.getItem("ui-theme-family") || "nord";
}
const THEME_GENRE_DEFAULT = "geology";
function currentThemeGenre() {
  return localStorage.getItem("theme-genre") || THEME_GENRE_DEFAULT;
}
function themeRandomOn() {
  return localStorage.getItem("ui-theme-random") === "1";
}
function paintRandomChip() {
  const b = $("#set-theme-random");
  if (b) b.setAttribute("aria-pressed", String(themeRandomOn()));
}
function currentMode() {
  const m = localStorage.getItem("ui-theme-mode");
  return m === "light" ? "light" : "dark";
}

function saveThemeToBackend(family, mode) {
  api("POST", "/api/settings", {
    model_dir: $("#set-model-dir")?.value.trim() || "store://llm-models",
    llama_bin: $("#set-llama-bin")?.value.trim() || "~/llama.cpp/build/bin",
    theme_family: family, theme_mode: mode,
    ribbon_mode: currentRibbonMode(),
    ribbon_random: themeRandomOn(),
  }).catch(err => console.warn("[settings] theme save failed:", err.message));
}

function applyServerUiSettings(s) {
  if (!s) return;
  const family = s.theme_family || "nord";
  const mode = s.theme_mode === "light" ? "light" : "dark";
  if (family !== currentTheme() || mode !== currentMode()) {
    localStorage.setItem("ui-theme-family", family);
    localStorage.setItem("ui-theme-mode", mode);
    applyTheme(family, mode, false);
  }
  if (typeof s.ribbon_random === "boolean") {
    localStorage.setItem("ui-theme-random", s.ribbon_random ? "1" : "0");
    paintRandomChip();
  }
  if (s.ribbon_mode && !themeRandomOn()) {
    const rb = RIBBON_MODES.some(m => m.id === s.ribbon_mode)
      ? s.ribbon_mode : "ribbons";
    localStorage.setItem("ui-ribbons-mode", rb);
    localStorage.setItem("ui-ribbons", rb === "none" ? "0" : "1");
    applyRibbons();
  } else if (themeRandomOn()) {
    applyRibbons();
  }
}

function applyTheme(family, mode, persist = true) {
  family = family || currentTheme();
  if (["mynecraft", "mocha", "cobalt"].includes(family)) family = "obsidian";
  if (family === "fiery") family = "ruby";  // retired theme → replacement
  if (family === "wicked") family = "topaz";  // retired theme → replacement
  mode = mode || currentMode();
  if (mode !== "light") mode = "dark";
  if (family.startsWith("custom:")) {
    // user-made themes are absolute palettes: the mode toggle never touches them
    const c = customThemes[family.slice(7)];
    if (!c) {
      // Custom list may not have loaded yet on boot. Never overwrite the
      // saved choice here — loadCustomThemes() applies it (or falls back
      // only if the theme really was deleted).
      return;
    }
    // custom themes ride on the base tokens + inline overrides
    document.documentElement.dataset.theme = "custom";
    const all = { ...c.tokens, ...derivedTokens(c.tokens) };
    for (const [k, v] of Object.entries(all)) document.documentElement.style.setProperty(k, v);
    localStorage.setItem("ui-theme-family", family);
    paintModeChips(family);
    renderThemeGrid();
    if (persist) saveThemeToBackend(family, mode);
    return;
  }
  const fam = THEMES.find(t => t.id === family) || THEMES[0];
  clearInlineTheme();
  document.documentElement.dataset.theme = mode === "light" ? fam.light : fam.dark;
  localStorage.setItem("ui-theme-family", fam.id);
  localStorage.setItem("ui-theme-mode", mode);
  paintModeChips(fam.id);
  renderThemeGrid();
  if (persist) saveThemeToBackend(fam.id, mode);
}
/* sync the segmented control + reflect custom themes (mode chips disabled) */
function paintModeChips(family) {
  const seg = $("#theme-mode-seg");
  if (!seg) return;
  const isCustom = (family || currentTheme()).startsWith("custom:");
  const mode = currentMode();
  seg.querySelectorAll("button").forEach(b => {
    b.classList.toggle("active", b.dataset.mode === mode);
    b.disabled = isCustom;   // customs are absolute — nothing to switch
  });
  seg.style.opacity = isCustom ? "0.45" : "1";
  seg.title = isCustom ? "Custom themes are absolute — the toggle doesn't apply" : "";
}

function hexToRgba(hex, alpha) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex || "");
  if (!m) return `rgba(0,0,0,${alpha})`;
  const n = parseInt(m[1], 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
}

/* Derived palette tokens are not user-edited in the builder but must follow
   the custom colors. Otherwise switching to a custom theme leaves these on
   the base theme (the "looks like nord" bug). */
const THEME_DERIVED = ["--accent-dim", "--ribbon-dim", "--ok-dim",
  "--warn-dim", "--bad-dim", "--header-blur", "--row-hover", "--bar-track"];

function derivedTokens(tokens) {
  return {
    "--accent-dim": hexToRgba(tokens["--accent"], 0.14),
    "--ribbon-dim": hexToRgba(tokens["--ribbon"], 0.14),
    "--ok-dim": hexToRgba(tokens["--ok"], 0.14),
    "--warn-dim": hexToRgba(tokens["--warn"], 0.14),
    "--bad-dim": hexToRgba(tokens["--bad"], 0.14),
    "--header-blur": hexToRgba(tokens["--bg"], 0.85),
    "--row-hover": hexToRgba(tokens["--text"], 0.03),
    "--bar-track": hexToRgba(tokens["--bg"], 0.4),
  };
}

function clearInlineTheme() {
  for (const t of THEME_TOKENS) document.documentElement.style.removeProperty(t.var);
  for (const f of THEME_FX) document.documentElement.style.removeProperty(f.var);
  for (const d of THEME_DERIVED) document.documentElement.style.removeProperty(d);
}

/* ---- custom theme builder ---- */
// Every color token a theme owns. The builder modal edits exactly these;
// live preview writes them straight onto documentElement.
const THEME_TOKENS = [
  { var: "--bg", label: "Background" },
  { var: "--surface", label: "Surface (cards/sidebar)" },
  { var: "--raised", label: "Raised" },
  { var: "--hover", label: "Hover" },
  { var: "--inset", label: "Inset" },
  { var: "--border", label: "Border" },
  { var: "--border-soft", label: "Border soft" },
  { var: "--border-strong", label: "Border strong" },
  { var: "--text", label: "Text" },
  { var: "--text-2", label: "Text secondary" },
  { var: "--muted", label: "Muted" },
  { var: "--accent", label: "Accent" },
  { var: "--ribbon", label: "Ribbons" },
  { var: "--ok", label: "Success" },
  { var: "--warn", label: "Warning" },
  { var: "--bad", label: "Danger" },
];
let customThemes = {};   // id -> {name, tokens}
let themeDraft = null;   // {id|null, name, tokens} while the modal is open

async function loadCustomThemes() {
  try {
    const r = await api("GET", "/api/themes/custom");
    customThemes = (r && r.themes) || {};
  } catch (_) { customThemes = {}; }
  renderThemeGrid();
  // A stored custom theme can't paint until this list arrives. Apply it
  // now, or fall back only if it was actually deleted.
  const fam = currentTheme();
  if (fam.startsWith("custom:")) {
    if (customThemes[fam.slice(7)]) applyTheme(fam, currentMode(), false);
    else {
      localStorage.setItem("ui-theme-family", "nord");
      applyTheme("nord", currentMode(), false);
    }
  }
}

// numeric (non-color) theme settings — ribbon FX, tuned with sliders
const THEME_FX = [
  { var: "--ribbon-glow", label: "glow", min: 0, max: 2 },
  { var: "--ribbon-sat", label: "vivid", min: 0, max: 2.5 },
  { var: "--ribbon-alpha", label: "opacity", min: 0.2, max: 2.5 },
];
function cssToHex(v, fallback) {
  // getComputedStyle returns rgb()/rgba(), color inputs need #rrggbb
  const m = /rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/.exec(v || "");
  if (m) {
    const h = (n) => Math.max(0, Math.min(255, parseInt(n, 10))).toString(16).padStart(2, "0");
    return ("#" + h(m[1]) + h(m[2]) + h(m[3])).toLowerCase();
  }
  const h = /#([0-9a-fA-F]{6})/.exec(v || "");
  return h ? ("#" + h[1]).toLowerCase() : (fallback || "#000000");
}
function computedTokens() {
  const cs = getComputedStyle(document.documentElement);
  const out = {};
  for (const t of THEME_TOKENS) out[t.var] = cssToHex(cs.getPropertyValue(t.var), "#000000");
  for (const f of THEME_FX) out[f.var] = (cs.getPropertyValue(f.var) || "1").trim() || "1";
  return out;
}

let themeCssCache = null;   // raw style.css text, fetched once for seeding
async function seedTokensFrom(key) {
  // key: "current" | built-in theme id | "custom:<id>"
  if (key === "current") return computedTokens();
  if (key.startsWith("custom:")) {
    const c = customThemes[key.slice(7)];
    if (!c) return computedTokens();
    const out = { ...c.tokens };
    for (const f of THEME_FX) out[f.var] = out[f.var] ?? "1";   // pre-FX saves
    return out;
  }
  const fam = THEMES.find(t => t.id === key);
  if (!fam) return computedTokens();
  try {
    if (!themeCssCache) {
      const r = await fetch("/static/style.css");
      themeCssCache = await r.text();
    }
    const m = themeCssCache.match(
      new RegExp(`:root\\[data-theme="${fam.dark}"\\]\\s*\\{([^}]*)\\}`));
    if (!m) return computedTokens();
    const out = {};
    for (const t of THEME_TOKENS) {
      const vm = m[1].match(new RegExp(`${t.var}:\\s*(#[0-9a-fA-F]{6})`));
      out[t.var] = vm ? vm[1].toLowerCase() : themeDraft.tokens[t.var];
    }
    // FX sliders are global tuning, not per-built-in: keep the draft's
    for (const f of THEME_FX) out[f.var] = themeDraft.tokens[f.var] ?? "1";
    return out;
  } catch (_) {
    return computedTokens();
  }
}

function paintDraftInputs() {
  const box = $("#theme-builder-rows");
  for (const t of THEME_TOKENS) {
    const inp = box.querySelector(`input[data-tok="${t.var}"]`);
    if (inp) inp.value = themeDraft.tokens[t.var];
    const hex = box.querySelector(`[data-hex="${t.var}"]`);
    if (hex) hex.textContent = themeDraft.tokens[t.var];
  }
}

function previewDraft() {
  // Paint the WHOLE draft (not just the one edited token): switching to
  // data-theme=custom otherwise drops every token the draft did not set,
  // which made the page snap back to nord on the first edit.
  document.documentElement.dataset.theme = "custom";
  const all = { ...themeDraft.tokens, ...derivedTokens(themeDraft.tokens) };
  for (const [k, v] of Object.entries(all)) document.documentElement.style.setProperty(k, v);
}

function paintDraftFx() {
  const els = {
    "--ribbon-glow": ["#theme-fx-glow", "#theme-fx-glow-v"],
    "--ribbon-sat": ["#theme-fx-sat", "#theme-fx-sat-v"],
    "--ribbon-alpha": ["#theme-fx-alpha", "#theme-fx-alpha-v"],
  };
  for (const f of THEME_FX) {
    const s = $(els[f.var][0]), lab = $(els[f.var][1]);
    const v = parseFloat(themeDraft.tokens[f.var]);
    const num = Number.isFinite(v) ? v : 1;
    if (s) s.value = num;
    if (lab) lab.textContent = Math.round(num * 100) + "%";
  }
}

function openThemeBuilder(editId) {
  const existing = editId ? customThemes[editId] : null;
  const base = computedTokens();   // whatever is on screen right now
  themeDraft = {
    id: editId || null,
    name: existing ? existing.name : "My theme",
    tokens: existing ? { ...base, ...existing.tokens } : base,
  };
  $("#theme-builder-name").value = themeDraft.name;
  const box = $("#theme-builder-rows");
  box.innerHTML = "";
  for (const t of THEME_TOKENS) {
    const row = document.createElement("label");
    row.className = "theme-token-row";
    row.innerHTML = `<input type="color" value="${themeDraft.tokens[t.var]}" data-tok="${t.var}" aria-label="${t.label}">
      <span class="theme-token-name">${t.label}</span>
      <code class="theme-token-hex" data-hex="${t.var}">${themeDraft.tokens[t.var]}</code>`;
    box.appendChild(row);
  }
  box.oninput = (e) => {
    const inp = e.target.closest("input[type=color]");
    if (!inp || !themeDraft) return;
    const v = inp.dataset.tok;
    themeDraft.tokens[v] = inp.value;
    const hex = box.querySelector(`[data-hex="${v}"]`);
    if (hex) hex.textContent = inp.value;
    // LIVE preview: paint the whole draft so nothing falls back to base
    previewDraft();
  };
  $("#theme-builder-name").oninput = (e) => { if (themeDraft) themeDraft.name = e.target.value; };
  // template picker: current look + every built-in + saved customs
  const seed = $("#theme-builder-seed");
  seed.innerHTML = `<option value="current">Current page colors</option>`
    + THEMES.map(t => `<option value="${t.id}">${escHtml(t.name)}</option>`).join("")
    + Object.entries(customThemes)
      .filter(([id]) => id !== (themeDraft.id || ""))
      .map(([id, c]) => `<option value="custom:${id}">${escHtml(c.name)} (custom)</option>`).join("");
  seed.value = "current";
  seed.onchange = async () => {
    if (!themeDraft) return;
    themeDraft.tokens = await seedTokensFrom(seed.value);
    paintDraftInputs();
    previewDraft();   // whole page follows the template instantly
  };
  // ribbon FX sliders: same live treatment as the color wheels
  const fxEls = {
    "--ribbon-glow": ["#theme-fx-glow", "#theme-fx-glow-v"],
    "--ribbon-sat": ["#theme-fx-sat", "#theme-fx-sat-v"],
    "--ribbon-alpha": ["#theme-fx-alpha", "#theme-fx-alpha-v"],
  };
  paintDraftFx();
  for (const f of THEME_FX) {
    const s = $(fxEls[f.var][0]);
    if (s) s.oninput = () => {
      if (!themeDraft) return;
      themeDraft.tokens[f.var] = String(s.value);
      const lab = $(fxEls[f.var][1]);
      if (lab) lab.textContent = Math.round(parseFloat(s.value) * 100) + "%";
      previewDraft();
    };
  }
  const _origSeedChange = seed.onchange;
  seed.onchange = async () => { await _origSeedChange(); paintDraftFx(); };
  $("#theme-builder-delete").hidden = !existing;
  const wrap = $("#theme-builder-wrap");
  const title = $("#theme-builder-title");
  if (title) title.textContent = existing ? `Edit theme: ${existing.name}` : "Build a custom theme";
  themeBuilderShow(true);
}
function themeBuilderShow(show) {
  // inline collapsible panel (NOT a modal) so the live preview stays visible
  const wrap = $("#theme-builder-wrap");
  if (!wrap) return;
  wrap.open = !!show;
  // While a draft is open, the external picker is locked: changing the
  // active theme would fight the live preview. Save/cancel unlocks it.
  for (const sel of ["#theme-grid", "#theme-mode-seg", "#theme-genre",
                    "#set-theme-random"]) {
    const el = $(sel);
    if (el) el.classList.toggle("theme-locked", !!show);
  }
  if (show) wrap.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function saveThemeBuilder() {
  if (!themeDraft) return;
  const name = ($("#theme-builder-name").value || "").trim() || "Custom";
  try {
    const saved = await api("POST", "/api/themes/custom",
      { id: themeDraft.id || "", name, tokens: themeDraft.tokens });
    customThemes[saved.id] = { name: saved.name, tokens: saved.tokens };
    themeDraft = null;
    themeBuilderShow(false);
    localStorage.setItem("ui-theme-family", "custom:" + saved.id);
    applyTheme("custom:" + saved.id);
  } catch (e) {
    toast("Could not save theme: " + (e.message || e), "bad");
  }
}

async function deleteThemeBuilder(e) {
  if (!themeDraft || !themeDraft.id) return;
  // two-click arm instead of native confirm() (browsers block/suppress it —
  // the delete button would die silently with zero feedback)
  const btn = e && e.currentTarget;
  const label = btn ? btn.textContent : "Delete";
  if (btn && !armed(btn, label)) return;
  try {
    await api("DELETE", "/api/themes/custom/" + encodeURIComponent(themeDraft.id));
  } catch (e2) {
    toast("Could not delete theme: " + (e2.message || e2), "bad");
    if (btn) { btn.disabled = false; btn.textContent = label; }
    return;
  }
  if (btn) { btn.disabled = false; btn.textContent = label; }
  const wasActive = currentTheme() === "custom:" + themeDraft.id;
  delete customThemes[themeDraft.id];
  themeDraft = null;
  themeBuilderShow(false);
  if (wasActive) { localStorage.setItem("ui-theme-family", "nord"); applyTheme("nord"); }
  else renderThemeGrid();
}

function cancelThemeBuilder() {
  // revert the live preview to whatever is actually saved/selected
  themeDraft = null;
  themeBuilderShow(false);
  clearInlineTheme();
  applyTheme(currentTheme());
}

function themeSwatchDots(tokens) {
  const dots = [tokens["--bg"], tokens["--accent"], tokens["--ribbon"]];
  return `<span class="theme-dots">${dots.map(c =>
    `<span style="background:${c}"></span>`).join("")}</span>`;
}

function renderThemeGrid() {
  const grid = $("#theme-grid");
  if (!grid) return;
  const fam = currentTheme();
  const genre = currentThemeGenre();
  grid.innerHTML = "";
  for (const t of THEMES) {
    if ((t.genre || THEME_GENRE_DEFAULT) !== genre) continue;
    const el = document.createElement("button");
    el.type = "button";
    el.className = "theme-swatch" + (t.id === fam ? " active" : "");
    el.innerHTML = `<span class="theme-dots">${t.swatch.map(c =>
      `<span style="background:${c}"></span>`).join("")}</span>
      <span class="theme-name">${escHtml(t.name)}</span>`;
    el.onclick = () => {
      if (themeDraft) return;
      localStorage.setItem("ui-theme-family", t.id);
      applyTheme(t.id);
      saveThemeToBackend(t.id, currentMode());
    };
    grid.appendChild(el);
  }
  // custom themes (persisted in config/custom_themes.json)
  for (const [id, c] of Object.entries(customThemes)) {
    const key = "custom:" + id;
    const el = document.createElement("div");
    el.className = "theme-swatch theme-custom" + (key === fam ? " active" : "");
    el.innerHTML = `${themeSwatchDots(c.tokens)}
      <span class="theme-name">${escHtml(c.name)}</span>
      <span class="theme-mini-btns">
        <button type="button" class="theme-mini-btn" data-act="edit" title="Edit"><i class="fa-solid fa-pen"></i></button>
        <button type="button" class="theme-mini-btn" data-act="apply" title="Apply"><i class="fa-solid fa-check"></i></button>
      </span>`;
    el.querySelector('[data-act="apply"]').onclick = (e) => {
      e.stopPropagation();
      if (themeDraft) return;
      localStorage.setItem("ui-theme-family", key);
      applyTheme(key);
    };
    // clicking anywhere on the card (not just ✓) applies the theme
    el.style.cursor = "pointer";
    el.onclick = () => {
      if (themeDraft) return;
      localStorage.setItem("ui-theme-family", key);
      applyTheme(key);
    };
    el.querySelector('[data-act="edit"]').onclick = (e) => {
      e.stopPropagation();
      if (themeDraft) return;
      openThemeBuilder(id);
    };
    grid.appendChild(el);
  }
  // "+" tile: build your own
  const add = document.createElement("button");
  add.type = "button";
  add.className = "theme-swatch theme-add";
  add.title = "Build a custom theme";
  add.innerHTML = `<span class="theme-add-plus"><i class="fa-solid fa-plus"></i></span>
    <span class="theme-name">Custom…</span>`;
  add.onclick = () => { if (!themeDraft) openThemeBuilder(null); };
  grid.appendChild(add);
}

// boot theme: localStorage for instant paint, then backend overrides
// if it differs (theme was saved from another browser). Never POST during
// boot: RIBBON_MODES is declared below and the backend may not be ready.
applyTheme(currentTheme(), currentMode(), false);
paintRandomChip();
loadCustomThemes();
api("GET", "/api/settings").then(applyServerUiSettings).catch(() => {});
on("#theme-builder-cancel", "click", cancelThemeBuilder);
on("#theme-builder-save", "click", saveThemeBuilder);
on("#theme-builder-delete", "click", deleteThemeBuilder);
// The <summary> is another entry point to the builder. Treat it exactly
// like the "+" tile: opening it creates a draft and locks theme selection.
$("#theme-builder-wrap > summary")?.addEventListener("click", (e) => {
  const wrap = $("#theme-builder-wrap");
  if (wrap?.open) return;          // native close; toggle handler cancels draft
  e.preventDefault();
  if (!themeDraft) openThemeBuilder(null);
});
$("#theme-builder-wrap")?.addEventListener("toggle", (e) => {
  if (!e.currentTarget.open && themeDraft) cancelThemeBuilder();
});
// (light-mode checkbox was replaced by the segmented #theme-mode-seg control)

let _modelSyncTimer = null;
function syncStorageModeUi() {
  const sel = $("#set-storage-mode");
  const box = $("#model-sync-options");
  if (!sel || !box) return;
  box.style.display = sel.value === "sync" ? "" : "none";
}
on("#set-storage-mode", "change", syncStorageModeUi);
function _renderModelSync(st, job) {
  const box = $("#set-model-sync-status");
  if (!box) return;
  const cfg = st || {};
  const parts = [];
  parts.push(cfg.mode || (cfg.enabled ? "sync" : "shared"));
  if (cfg.default_dir) parts.push(`default: <code>${escHtml(cfg.default_dir)}</code>`);
  if (job) {
    const cls = job.state === "failed" ? "status-bad"
      : job.state === "done" ? "status-ok" : "";
    parts.push(`<span class="${cls}">${escHtml(job.state)}</span>`);
    const res = job.result || {};
    if (job.state === "done") {
      parts.push(`${(res.copied || []).length} copied · ${(res.skipped || []).length} present · ${(res.errors || []).length} errors`);
      for (const e of (res.errors || [])) parts.push(`<span class="status-bad">${escHtml(e)}</span>`);
    }
    const log = (job.log || []).slice(-4);
    if (log.length) parts.push(`<span class="hint">${log.map(escHtml).join("<br>")}</span>`);
  }
  box.innerHTML = parts.join(" · ");
}
async function loadModelSyncStatus() {
  try {
    const st = await api("GET", "/api/model-sync/status");
    _renderModelSync(st.config, st.job);
    if (st.job && (st.job.state === "queued" || st.job.state === "running")) {
      if (_modelSyncTimer) clearTimeout(_modelSyncTimer);
      _modelSyncTimer = setTimeout(loadModelSyncStatus, 2000);
    }
  } catch (_) {}
}
on("#set-model-sync-now", "click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true; btn.textContent = "syncing…";
  try {
    const res = await api("POST", "/api/model-sync/ensure", {});
    if (res && res.job_id) {
      const poll = async () => {
        const st = await api("GET", `/api/model-sync/jobs/${encodeURIComponent(res.job_id)}`);
        _renderModelSync(st ? {enabled: true} : {}, st);
        if (st && (st.state === "queued" || st.state === "running")) {
          setTimeout(poll, 2000);
        } else {
          btn.disabled = false; btn.textContent = "Sync models now";
          toast(st && st.state === "done" ? "Model sync finished" : "Model sync failed",
                st && st.state === "done" ? "ok" : "bad");
        }
      };
      poll();
      return;
    }
    toast(res?.error || "could not start sync", "bad");
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false; btn.textContent = "Sync models now";
});

let _endpointsData = null;
let _endpointsModalText = "";
let _endpointsModalFile = "farm-client-config.md";

function _endpointsFilename(name) {
  return String(name || "client").toLowerCase()
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") + "-config.md";
}

function _endpointsShowModal(title, text, filename) {
  const m = $("#endpoints-modal");
  if (m && m.parentElement !== document.body) document.body.appendChild(m);
  const t = $("#endpoints-modal-title");
  if (t) t.innerHTML = '<i class="fa-solid fa-code"></i> ' + escHtml(title);
  const o = $("#endpoints-modal-out");
  _endpointsModalText = String(text || "");
  _endpointsModalFile = filename || "farm-client-config.md";
  if (o) o.textContent = _endpointsModalText;
  if (m) m.classList.remove("hidden");
}

function _endpointsOpenSystem(id) {
  const s = (_endpointsData?.systems || []).find(x => x.id === id);
  if (!s) return;
  _endpointsShowModal(s.name || s.id, s.config_text || "",
    _endpointsFilename(s.id || s.name));
}

function _endpointsOpenAll() {
  if (!_endpointsData) return;
  _endpointsShowModal("All-in-one AI setup config",
    _endpointsData.all_in_one || "", "farm-all-in-one-client-config.md");
}

function _endpointsDownload() {
  const blob = new Blob([_endpointsModalText], { type: "text/markdown" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = _endpointsModalFile;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}

function _endpointCard(s) {
  const eps = (s.endpoints || []);
  const labels = eps.slice(0, 4).map(e => `<span class="badge">${escHtml(e.label || e.url)}</span>`).join(" ")
    + (eps.length > 4 ? ` <span class="badge">+${eps.length - 4}</span>` : "");
  const status = s.status
    ? `<span class="serving-ind ${s.status === "running" ? "status-ok" : "status-warn"}">${escHtml(s.status)}</span>`
    : "";
  return `<div class="card" data-endpoint-open="${escHtml(s.id)}" role="button" tabindex="0" style="padding:14px; display:flex; flex-direction:column; gap:10px; min-height:170px; cursor:pointer">
    <div style="display:flex; align-items:flex-start; gap:10px">
      <div style="width:38px;height:38px;border-radius:10px;display:flex;align-items:center;justify-content:center;background:var(--accent-dim);color:var(--accent);flex:0 0 auto"><i class="fa-solid ${escHtml(s.icon || "fa-plug")}"></i></div>
      <div style="flex:1;min-width:0"><strong>${escHtml(s.name || s.id)}</strong>${status ? "<br>" + status : ""}
        <div class="hint" style="margin-top:3px">${escHtml(s.description || "")}</div></div>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:5px">${labels}</div>
    <div class="hint" style="margin-top:auto;text-align:right;color:var(--accent);font-weight:600">Click to open →</div>
  </div>`;
}

function _endpointsRender() {
  const host = $("#endpoints-list");
  if (!host) return;
  const systems = _endpointsData?.systems || [];
  if (!systems.length) {
    host.innerHTML = '<span class="hint">No configured systems available to this user yet.</span>';
    return;
  }
  host.innerHTML = systems.map(_endpointCard).join("");
  host.querySelectorAll("[data-endpoint-open]").forEach(b => {
    b.addEventListener("click", () => _endpointsOpenSystem(b.dataset.endpointOpen));
  });
}

async function loadEndpoints() {
  const host = $("#endpoints-list");
  if (host) host.innerHTML = '<span class="hint">loading…</span>';
  try {
    _endpointsData = await api("GET", "/api/endpoints");
    _endpointsRender();
  } catch (e) {
    if (host) host.innerHTML = `<span class="status-bad">${escHtml(e.message || e)}</span>`;
  }
}

function _endpointsSubtab(name) {
  document.querySelectorAll("#endpoints-subtabs [data-etab]").forEach(b => {
    b.classList.toggle("active", b.dataset.etab === name);
  });
  const single = $("#endpoints-pane-single");
  const all = $("#endpoints-pane-all");
  const connect = $("#endpoints-pane-connect");
  if (single) single.hidden = name !== "single";
  if (all) all.hidden = name !== "all";
  if (connect) connect.hidden = name !== "connect";
  if (name === "connect") loadConnect();
}
document.querySelectorAll("#endpoints-subtabs [data-etab]").forEach(b => {
  b.addEventListener("click", () => _endpointsSubtab(b.dataset.etab));
});
on("#endpoints-refresh", "click", loadEndpoints);
on("#endpoints-all-card", "click", _endpointsOpenAll);
on("#endpoints-modal-copy", "click", async () => {
  try { await copyText(_endpointsModalText); toast("copied", "ok"); }
  catch (_) { toast("clipboard unavailable — select and copy manually", "bad"); }
});
on("#endpoints-modal-download", "click", _endpointsDownload);
on("#endpoints-modal-close", "click", () => $("#endpoints-modal")?.classList.add("hidden"));
on("#endpoints-modal-backdrop", "click", () => $("#endpoints-modal")?.classList.add("hidden"));

async function loadSettings() {
  try {
    const s = await api("GET", "/api/settings");
    $("#set-model-dir").value = s.model_dir || "store://llm-models";
    $("#set-llama-bin").value = s.llama_bin || "~/llama.cpp/build/bin";
    const ms = s.model_sync || {};
    const modeSel = $("#set-storage-mode");
    if (modeSel) {
      modeSel.value = s.storage_mode || (ms.enabled ? "sync" : "shared");
    }
    const msDir = $("#set-model-sync-dir");
    if (msDir) msDir.value = ms.default_dir || "";
    const skDir = $("#set-skills-dir");
    if (skDir) skDir.value = s.skills_dir || "";
    const skEff = $("#set-skills-dir-effective");
    if (skEff) skEff.textContent = "Effective: " + (s.skills_dir_effective || "");
    syncStorageModeUi();
    loadModelSyncStatus();
    const tok = $("#set-hf-token");
    if (tok) tok.value = ""; // never fill the real token — placeholder shows state
    const hint = $("#set-hf-token-hint");
    if (hint) {
      hint.textContent = s.hf_token_set
        ? "Token saved — gated models will use it. Paste a new one to replace."
        : "Not set — gated downloads will 401.";
    }
    const okey = $("#set-ollama-key");
    if (okey) okey.value = "";
    const ohint = $("#set-ollama-hint");
    if (ohint) {
      const n = Array.isArray(s.ollama_models) ? s.ollama_models.length : 0;
      ohint.textContent = s.ollama_api_key_set
        ? `Key saved${n ? ` — ${n} cloud model(s) loaded` : " — load models to refresh"}.`
        : "Not configured — the Assistant stays on local models.";
    }
    if (s.ollama_api_key_set) loadOllamaStatus();
    else {
      const ou = $("#set-ollama-usage");
      if (ou) ou.textContent = "";
    }
    appSettings = s;
    applyEngineHints(s);
    applyServerUiSettings(s);
  } catch (err) { /* defaults fine */ }
}

on("#set-save", "click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true; btn.textContent = "saving…";
  const box = $("#set-status");
  try {
    const payload = {
      model_dir: $("#set-model-dir").value.trim(),
      llama_bin: $("#set-llama-bin").value.trim(),
      storage_mode: ($("#set-storage-mode")?.value || "shared"),
      model_sync_enabled: ($("#set-storage-mode")?.value === "sync"),
      model_sync_default_dir: ($("#set-model-sync-dir")?.value || "").trim(),
      skills_dir: ($("#set-skills-dir")?.value || "").trim(),
      theme_family: currentTheme(),
      theme_mode: currentMode(),
      ribbon_mode: currentRibbonMode(),
      ribbon_random: themeRandomOn(),
    };
    // only send the token when the user typed one — empty keeps the saved one
    const tok = $("#set-hf-token")?.value.trim();
    if (tok) payload.hf_token = tok;
    const saved = await api("POST", "/api/settings", payload);
    // engine flip (T4-G7): wholesale refresh, not a merge. The POST
    // response lacks ui_manifest (only GET injects it), and every
    // engine-gated surface — editor sections, launch mode, downloads
    // pane, models/scan lists, hidden tabs — renders from the ACTIVE
    // engine's manifest. Merging kept the OLD engine's manifest until
    // the next Settings visit, so a flip left stale UI everywhere.
    // Re-GET is the only correct source; then re-render all four
    // data-driven views immediately (models/scan/downloads/launch) so
    // no tab keeps the retired engine's rows on screen.
    const prevEngine = (appSettings || {}).engine;
    appSettings = await api("GET", "/api/settings");
    const skEff2 = $("#set-skills-dir-effective");
    if (skEff2) skEff2.textContent = "Effective: " + (appSettings.skills_dir_effective || "");
    loadModelSyncStatus();
    applyEngineHints(appSettings);
    if ((appSettings.engine || "llama_cpp") !== (prevEngine || "llama_cpp")) {
      // wholesale re-render: models table + scan list are engine-filtered
      // server-side (DEC-07/DEC-11), downloads pane is manifest-driven
      // (DEC-11), launch renders engine-native views (DEC-12)
      loadModels();
      scanDirty = true;
      if (document.querySelector("#tab-models.active")) {
        runScan(true);
        scanDirty = false;
      }
      loadDownloads();
      loadLaunch();
    }
    // saved engine change re-gates the machine chips — refresh the group
    // wizard list if it's on screen
    if (document.querySelector("#g-machines-chip-list")) renderGroupMachines(readGroupMachines());
    const hint = $("#set-hf-token-hint");
    if (hint) {
      hint.textContent = saved.hf_token_set
        ? "Token saved — gated models will use it. Paste a new one to replace."
        : "Not set — gated downloads will 401.";
    }
    const tokInput = $("#set-hf-token");
    if (tokInput) tokInput.value = "";
    box.innerHTML = `<p class="status-ok">Defaults saved${tok ? " (HF token updated)." : "."}</p>`;
    toast("Defaults saved", "ok");
  } catch (err) {
    box.innerHTML = `<p class="status-bad">${escHtml(err.message)}</p>`;
    toast(err.message, "bad");
  }
  btn.disabled = false; btn.textContent = "Save defaults";
});

on("#set-hf-token-toggle", "click", () => {
  const inp = $("#set-hf-token");
  if (!inp) return;
  inp.type = inp.type === "password" ? "text" : "password";
});

on("#set-hf-token-clear", "click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    const saved = await api("POST", "/api/settings", {
      model_dir: $("#set-model-dir").value.trim(),
      llama_bin: $("#set-llama-bin").value.trim(),
      storage_mode: ($("#set-storage-mode")?.value || "shared"),
      model_sync_enabled: ($("#set-storage-mode")?.value === "sync"),
      model_sync_default_dir: ($("#set-model-sync-dir")?.value || "").trim(),
      theme_family: currentTheme(),
      theme_mode: currentMode(),
      clear_hf_token: true,
    });
    const inp = $("#set-hf-token");
    if (inp) inp.value = "";
    const hint = $("#set-hf-token-hint");
    if (hint) hint.textContent = "Not set — gated downloads will 401.";
    toast(saved.hf_token_set ? "HF token cleared" : "No token was saved", saved.hf_token_set ? "warn" : "ok");
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false;
});

async function loadOllamaStatus() {
  const el = $("#set-ollama-usage");
  if (!el) return;
  try {
    const s = await api("GET", "/api/assistant/cloud/status");
    if (!s.configured) { el.textContent = ""; return; }
    if (s.error) { el.textContent = "Ollama Cloud: " + s.error; return; }
    const b = s.balance || {}, u = s.usage_24h || {};
    const usd = (n) => "$" + Number(n || 0).toFixed(2);
    const bits = [];
    if (b.included_usd != null) {
      bits.push("Included " + usd(b.included_usd) +
        (b.allowance_usd != null ? " / " + usd(b.allowance_usd) : ""));
    }
    if (b.session_percent != null) bits.push(`Session ${b.session_percent}%`);
    if (b.weekly_percent != null) bits.push(`Weekly ${b.weekly_percent}%`);
    if (b.purchased_usd != null) bits.push("Purchased " + usd(b.purchased_usd));
    if (u.requests != null) {
      bits.push(`24h: ${u.requests} req · $` +
        Number(u.usd || 0).toFixed(4));
    }
    if (u.input_tokens != null || u.output_tokens != null) {
      bits.push(_asstFmtTokens((u.input_tokens || 0) +
        (u.output_tokens || 0)) + " tokens");
    }
    const ctxs = (_asst.cfg || {}).cloud_contexts || {};
    const ctxBits = Object.entries(ctxs).slice(0, 4).map(([name, n]) =>
      name + " " + _asstFmtTokens(Number(n) || 0));
    if (ctxBits.length) bits.push("ctx: " + ctxBits.join(", "));
    el.textContent = bits.join(" · ");
  } catch (e) {
    el.textContent = "";
  }
}

on("#set-ollama-save", "click", async (e) => {
  const btn = e.currentTarget;
  const inp = $("#set-ollama-key");
  const key = (inp?.value || "").trim();
  if (!key && !(_asst.cfg || {}).cloud_configured) {
    toast("Paste an Ollama Cloud API key first", "warn"); return;
  }
  btn.disabled = true;
  const hint = $("#set-ollama-hint");
  if (hint) hint.textContent = "Testing Ollama Cloud…";
  try {
    const conc = Number($("#asst-cloud-concurrency")?.value || 3) || 3;
    const r = await api("POST", "/api/assistant/cloud/models",
      { api_key: key, concurrency: conc });
    if (inp) inp.value = "";
    const s = await api("GET", "/api/settings");
    appSettings = s;
    if (hint) {
      hint.textContent = `Key saved — ${r.models.length} cloud model(s) loaded.`;
    }
    loadOllamaStatus();
    toast(`Ollama Cloud ready (${r.models.length} models)`, "ok");
  } catch (err) {
    if (hint) hint.textContent = "Ollama Cloud: " + err.message;
    toast(err.message, "bad");
  }
  btn.disabled = false;
});

on("#set-ollama-clear", "click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    await api("DELETE", "/api/assistant/cloud/models");
    const hint = $("#set-ollama-hint");
    if (hint) hint.textContent =
      "Not configured — the Assistant stays on local models.";
    const usage = $("#set-ollama-usage");
    if (usage) usage.textContent = "";
    toast("Ollama Cloud key cleared", "warn");
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false;
});

/* UX-3 (design §8): the install/uninstall buttons and their handlers are
   RETIRED — the app never executes installs anymore. src/bootstrap.py owns
   installs/uninstalls (copy-paste one-liner from the README/install docs).
   The single "Tool status" panel below is the read-only replacement:
   per-tool found/version/path from GET /api/tools/verify. The settings
   install fields (llama_bin, swap binary) render read-only
   from the same probed records (readonly inputs in index.html). */

async function loadToolStatus() {
  const panel = document.querySelector("#tool-status-panel");
  if (!panel) return;
  panel.innerHTML = '<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> probing…</p>';
  try {
    const v = await api("GET", "/api/tools/verify");
    const order = [["llama.cpp", "llama.cpp"], ["llama-swap", "llama-swap"]];
    panel.innerHTML = order.map(([key, label]) => {
      const e = v[key] || {};
      const ok = e.found;
      const icon = ok ? "fa-circle-check status-ok" : "fa-circle-question status-warn";
      const loc = e.path || e.configured || "not found";
      const ver = e.version ? " · " + escHtml(e.version) : (ok ? " · version unknown" : "");
      return '<div style="display:flex;justify-content:space-between;gap:8px;padding:4px 0">'
        + '<span><i class="fa-solid ' + icon + '"></i> <strong>' + escHtml(label) + '</strong>'
        + '<small style="color:var(--muted)">' + ver + '</small></span>'
        + '<small style="color:var(--muted);text-align:right">' + escHtml(loc) + '</small>'
        + '</div>';
    }).join('');
  } catch (err) {
    panel.innerHTML = '<p class="status-bad">' + escHtml(err.message) + '</p>';
  }
}

/* Farm-app version/update lives on the master machine row. */
async function hydrateAppVersion(pill) {
  if (!pill) return;
  try {
    const d = await api("GET", "/api/app-version");
    // A clean source checkout can still carry a stale stamped VERSION from
    // its last local build. The commit is current, but the displayed version
    // is not — let the user resync it from the release wheel.
    const needsVersionSync = !!(d.latest && d.current !== d.latest);
    const label = `app ${d.current || "?"}${needsVersionSync ? ` → ${d.latest}` : ""}`;
    const updatable = d.source
      ? (!!(d.latest && (!d.on_latest || needsVersionSync)) && !d.dirty)
      : !!(d.latest && (!d.on_latest || needsVersionSync));
    pill.textContent = label;
    pill.dataset.label = label;
    pill.dataset.source = d.source ? "1" : "";
    pill.disabled = !updatable;
    pill.style.cursor = updatable ? "pointer" : "default";
    pill.style.opacity = updatable ? "1" : "0.75";
    pill.title = d.source
      ? (d.dirty ? "source tree has local changes — commit or stash before updating"
                 : updatable ? `Sync this checkout to release ${d.latest} and restart`
                             : "source checkout is current")
      : (updatable ? `Update to ${d.latest} and restart`
                   : "farm app is current");
  } catch (_) {
    pill.textContent = "app ?";
  }
}

function wireAppUpdate(btn) {
  if (!btn) return;
  btn.onclick = async (e) => {
    const b = e.currentTarget;
    const source = b.dataset.source === "1";
    const msg = source
      ? "Download the latest release source, update this checkout, and restart the app?"
      : "Download and install the latest farm-app release? The app will restart.";
    if (!await uiConfirm(msg)) return;
    b.disabled = true; b.textContent = "Updating…";
    try {
      const r = await api("POST", "/api/app/update", {});
      if (r.ok) {
        toast(source ? "Source updated — restarting" : `Updated to ${r.version || "latest"} — restarting`, "ok");
        setTimeout(() => location.reload(), 4000);
      } else {
        toast(r.detail || "update failed", "bad");
        b.disabled = false; b.textContent = b.dataset.label || "app";
      }
    } catch (err) {
      toast(err.message, "bad");
      b.disabled = false; b.textContent = b.dataset.label || "app";
    }
  };
}

/* tool status rides along with the settings load (same panel, same tab) */
const _loadSettings = loadSettings;
loadSettings = async function () {
  await _loadSettings();
  loadToolStatus();
};

/* ---------------- file explorer modal (Settings + per-machine) ---------------- */
let fsTargetInput = null;
let fsTargetMachine = null;
let fsCurrentPath = "";
let fsCurrentAlias = "";

async function fsLoad(path) {
  const listEl = $("#fs-list");
  const statusEl = $("#fs-status");
  const pathEl = $("#fs-path");
  fsCurrentPath = path;
  if (pathEl) pathEl.value = path;
  if (listEl) listEl.innerHTML = `<p class="hint" style="padding:14px"><i class="fa-solid fa-spinner fa-spin"></i> Loading…</p>`;
  if (statusEl) statusEl.textContent = "";
  try {
    const qs = new URLSearchParams();
    qs.set("path", path);
    if (fsTargetMachine) qs.set("machine", fsTargetMachine);
    if ($("#fs-show-hidden")?.checked) qs.set("show_hidden", "true");
    const data = await api("GET", `/api/fs/browse?${qs}`);
    fsCurrentPath = data.path;
    fsCurrentAlias = data.alias || data.path;
    if (pathEl) pathEl.value = data.path;
    const parent = data.parent;
    const entries = data.entries || [];
    if (!entries.length) {
      listEl.innerHTML = `<p class="hint" style="padding:14px">Empty folder</p>`;
    } else {
      listEl.innerHTML = entries.map(e => `
        <div class="fs-row ${e.is_dir ? "is-dir" : ""}" data-path="${escHtml(e.path)}" data-dir="${e.is_dir}">
          <span class="fs-icon"><i class="fa-solid ${e.is_dir ? "fa-folder" : "fa-file"}"></i></span>
          <span class="fs-name">${escHtml(e.name)}</span>
          ${e.is_dir ? `<span class="fs-arrow"><i class="fa-solid fa-chevron-right"></i></span>` : ""}
        </div>`).join("");
      listEl.querySelectorAll(".fs-row").forEach(row => {
        row.onclick = () => {
          const p = row.dataset.path;
          const isDir = row.dataset.dir === "true";
          if (isDir) fsLoad(p);
        };
      });
    }
    if (statusEl) statusEl.textContent = `${entries.length} items · ${data.os || ""} · ${data.path}`;
    // store parent for up button
    listEl.dataset.parent = parent || "";
  } catch (err) {
    if (listEl) listEl.innerHTML = `<p class="status-bad" style="padding:14px">${escHtml(err.message)}</p>`;
    if (statusEl) statusEl.textContent = err.message;
  }
}

function openFsBrowse(targetInputId, machineName) {
  fsTargetInput = targetInputId;
  fsTargetMachine = machineName || null;
  const modal = $("#fs-modal");
  if (!modal) return;
  const init = $(`#${targetInputId}`)?.value?.trim() || "";
  const hint = $("#fs-machine-hint");
  if (hint) hint.textContent = fsTargetMachine ? `Browsing on ${fsTargetMachine} via the peer agent — pick a folder on that machine` : `Browsing on this host (app server) — works on Linux & Windows clients`;
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");
  fsLoad(init || "~");
}

function closeFsBrowse() {
  const modal = $("#fs-modal");
  if (modal) { modal.classList.add("hidden"); modal.setAttribute("aria-hidden", "true"); }
  fsTargetInput = null;
  fsTargetMachine = null;
}

on("#fs-modal-backdrop", "click", closeFsBrowse);
on("#fs-modal-close", "click", closeFsBrowse);
on("#fs-cancel", "click", closeFsBrowse);
on("#fs-up", "click", () => {
  const parent = $("#fs-list")?.dataset?.parent || "";
  if (parent && parent !== fsCurrentPath) fsLoad(parent);
});
on("#fs-go", "click", () => {
  const p = $("#fs-path")?.value?.trim();
  if (p) fsLoad(p);
});
on("#fs-path", "keydown", (e) => { if (e.key === "Enter") { const p = e.target.value.trim(); if (p) fsLoad(p); }});
on("#fs-show-hidden", "change", () => fsLoad(fsCurrentPath));
on("#fs-select", "click", () => {
  if (!fsTargetInput) return closeFsBrowse();
  const inp = $(`#${fsTargetInput}`);
  if (inp) {
    let chosen = fsCurrentPath;
    // for model directory, prefer portable store:// alias when available
    if (fsTargetInput === "set-model-dir" && fsCurrentAlias && fsCurrentAlias.startsWith("store://")) {
      chosen = fsCurrentAlias;
    }
    inp.value = chosen;
    inp.dispatchEvent(new Event("change", { bubbles: true }));
  }
  closeFsBrowse();
  toast(`Picked ${fsCurrentPath}`, "ok");
});

on("#set-model-dir-browse", "click", () => openFsBrowse("set-model-dir", null));
on("#setup-store-path-browse", "click", () => openFsBrowse("setup-store-path", null));
on("#set-llama-bin-browse", "click", () => openFsBrowse("set-llama-bin", null));
on("#m-llama-bin-browse", "click", () => {
  const orig = $("#machine-original-name")?.value?.trim() || $("#m-name")?.value?.trim() || "";
  const ip = $("#m-ip")?.value?.trim();
  const user = $("#m-username")?.value?.trim();
  // if editing an existing machine, browse that machine
  let machine = null;
  if (orig) machine = orig;
  else if (ip && user) {
    // unsaved machine — cannot browse remotely until saved; fall back to local with hint
    toast("Save the machine first to browse its own filesystem through the agent — showing this host for now", "info");
  }
  openFsBrowse("m-llama-bin", machine);
});

// RDMA toggle enables/disables all RDMA sub-fields
on("#m-rdma", "change", () => {
  const on = $("#m-rdma").checked;
  ["#m-rdma-ip", "#m-rdma-dev", "#m-rdma-gid"].forEach(sel => {
    $(sel).disabled = !on;
  });
  $("#m-rdma-cm").disabled = !on;
  if (on && !$("#m-rdma-ip").value && $("#m-ip").value.trim()) {
    $("#m-rdma-ip").focus();
  }
});

// Esc to close modal
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("#fs-modal")?.classList.contains("hidden")) closeFsBrowse();
});

/* ---------------- downloads ---------------- */
let downloadsTimer = null;
function downloadsPageActive() {
  return !document.hidden && (
    !!document.querySelector("#tab-downloads.active") ||
    !!document.querySelector("#tab-dljobs.active"));
}

async function loadDownloads() {
  let stores = [];
  try { stores = await api("GET", "/api/downloads/stores"); } catch (e) { /* non-fatal */ }
  const sel = $("#dl-store");
  if (sel && !sel.options.length) {
    for (const s of stores) {
      const opt = document.createElement("option");
      opt.value = s; opt.textContent = s;
      sel.appendChild(opt);
    }
  }
  let jobs = [];
  const box = $("#dl-jobs");
  if (!box) return;
  // spinner while the first fetch is in flight (before any data arrived)
  const firstLoad = !box.dataset.loaded && !box._fetched;
  if (firstLoad && !box.querySelector(".dl-loading"))
    box.innerHTML = `<p class="hint dl-loading"><i class="fa-solid fa-spinner fa-spin"></i></p>`;
  try { jobs = await api("GET", "/api/downloads"); } catch (e) { /* ignore */ }
  box._fetched = true;
  box.dataset.loaded = "1";
  // tab header spinner while anything is still in flight
  const h2 = $("#tab-dljobs h2");
  if (h2) {
    const n = jobs.filter(j => j.status === "downloading").length;
    h2.innerHTML = `Downloads${n ? ` <i class="fa-solid fa-spinner fa-spin" title="${n} download(s) in flight"></i>` : ""}`;
  }
  if (!jobs.length) { box.innerHTML = `<p class="hint">No downloads yet.</p>`; }
  else {
    /* each job renders its own card + bar; concurrent jobs update
       independently on every poll. Progress bars must GLIDE, not
       jump-cut: existing cards get their fill patched in place (the
       CSS width transition then runs), only NEW/CHANGED-STATE jobs
       get a full re-render. */
    for (const j of jobs) {
      const total = j.total_bytes || 0;
      const pct = total ? Math.min(100, Math.round((j.done_bytes || 0) / total * 100)) : 0;
      const active = j.status === "downloading";
      const existing = box.querySelector(`.dl-job[data-job="${CSS.escape(j.id)}"]`);
      if (existing && existing.dataset.status === j.status) {
        // in-place patch: bar + bytes line only
        const fill = existing.querySelector(".metric-fill");
        if (fill) {
          fill.style.width = `${pct}%`;
          fill.style.background = pct >= 100 ? "var(--ok)" : "var(--warn)";
        }
        const meta = existing.querySelector("small");
        if (meta) meta.innerHTML = `${fmtBytes(j.done_bytes || 0)} / ${fmtBytes(total)} (${pct}%)${j.error ? ` — <span class="status-bad">${escHtml(j.error)}</span>` : ""}`;
        continue;
      }
      const badge = active
        ? `<i class="fa-solid fa-spinner fa-spin"></i> downloading`
        : escHtml(j.status);
      const html = `
      <div class="card dl-job" data-job="${j.id}" data-status="${j.status}">
        <div class="row">
          <div class="dl-job-info">
            <div><strong>${escHtml(j.filename)}</strong>${active ? ` <i class="fa-solid fa-circle-notch fa-spin dl-spin" title="still coming over the network"></i>` : ""}</div>
            <small>${escHtml(j.repo_id)} → ${escHtml(j.store)} · ${escHtml(j.dest)}</small>
          </div>
          <span class="serving-ind ${j.status === "done" ? "status-ok" : (active ? "status-warn" : "status-bad")}">${badge}</span>
        </div>
        <div class="metric-bar"><div class="metric-fill" style="width:${pct}%; background:${pct >= 100 ? "var(--ok)" : "var(--warn)"}"></div></div>
        <small>${fmtBytes(j.done_bytes || 0)} / ${fmtBytes(total)} (${pct}%)${j.error ? ` — <span class="status-bad">${escHtml(j.error)}</span>` : ""}</small>
        ${(j.log || []).length ? `<pre class="dl-log">${escHtml(j.log.slice(-8).join("\n"))}</pre>` : ""}
        ${active ? `<div class="actions"><button class="small danger" data-act="cancel">Cancel</button></div>` : ""}
      </div>`;
      if (existing) {
        // status changed: replace in place so ordering stays stable
        const tmp = document.createElement("div");
        tmp.innerHTML = html;
        existing.replaceWith(tmp.firstElementChild);
      } else {
        box.insertAdjacentHTML("beforeend", html);
      }
    }
    // remove cards for vanished jobs
    const liveIds = new Set(jobs.map(j => j.id));
    box.querySelectorAll(".dl-job").forEach(c => {
      if (!liveIds.has(c.dataset.job)) c.remove();
    });
    if (!box.querySelector(".dl-job")) box.innerHTML = `<p class="hint">No downloads yet.</p>`;
    box.querySelectorAll('[data-act="cancel"]').forEach(btn => {
      btn.onclick = async () => {
        const id = btn.closest(".dl-job").dataset.job;
        try { await api("POST", `/api/downloads/${id}/cancel`); loadDownloads(); }
        catch (err) { toast(err.message, "bad"); }
      };
    });
  }
  /* keep polling while ANY job is active -- each concurrent job gets
     its own card and its own bar refreshed by the same 1s poll.
     A job leaving "downloading" means store contents changed → flag the
     models scan list for refresh (it picks it up on its poll/tab-enter). */
  const prev = loadDownloads._prev || {};
  for (const j of jobs) {
    if (prev[j.id] === "downloading" && j.status !== "downloading") noteScanDirty();
  }
  loadDownloads._prev = Object.fromEntries(jobs.map(j => [j.id, j.status]));
  const anyActive = jobs.some(j => j.status === "downloading");
  clearInterval(downloadsTimer);
  downloadsTimer = null;
  if (anyActive) downloadsTimer = setInterval(() => {
    if (downloadsPageActive()) loadDownloads();
  }, 1000);
}

on("#dl-start", "click", async (e) => {
  const btn = e.currentTarget;
  const link = $("#dl-link").value.trim();
  const store = $("#dl-store").value;
  if (!link) { toast("paste an hf:// link first", "bad"); return; }
  btn.disabled = true; btn.textContent = "starting…";
  const box = $("#dl-status");
  try {
    const r = await api("POST", "/api/downloads", { link, store });
    const jobs = r.jobs || [r];
    const started = jobs.filter(j => j.status !== "done");
    const existed = jobs.filter(j => j.status === "done");
    const bundleName = r.bundle?.name || r.bundle?.bundle?.name || "";
    const target = bundleName ? `${bundleName}/` : started[0]?.dest || jobs[0]?.dest || "";
    box.innerHTML = started.length
      ? `<p class="status-ok">${started.length} file${started.length > 1 ? "s" : ""} started${r.sharded ? " (all shards)" : ""} → ${escHtml(target)}${started.length > 1 ? " …" : ""}${r.bundle ? " — companions + metadata included" : ""}</p>`
        + (existed.length ? `<p class="status-warn">${existed.length} file${existed.length > 1 ? "s" : ""} already existed — skipped</p>` : "")
      : `<p class="status-warn">File${jobs.length > 1 ? "s" : ""} already exist${jobs.length > 1 ? "" : "s"} at ${escHtml(jobs[0].dest)}</p>`;
    $("#dl-link").value = "";
    loadDownloads();
    // a download starting is the event of interest — jump to its subtab
    if (started.length) dlSubTab("jobs");
  } catch (err) { box.innerHTML = `<p class="status-bad">${escHtml(err.message)}</p>`; }
  btn.disabled = false; btn.textContent = "Start download";
});

/* ---------------- HF GGUF browser (amazing search) ---------------- */
let hfPage = 0, hfQuery = "", hfQuant = "", hfTask = "", hfCompany = "", hfCollection = "", hfSort = "downloads", hfActiveId = null, hfDebounce = null;
let hfCursor = null, hfNextCursor = null, hfCursorMode = false, hfCursorStack = [];
let hfFormat = "gguf"; // "gguf" | "safetensors" — which HF repo flavor the browse pane lists
let hfVramTotal = 0; // for recommended highlight (VRAM, or RAM on CPU-only farms)
let hfFitKind = "VRAM";
let hfAvatarCache = {}; // author -> url
let hfCompaniesFull = [];
let hfCompanyFilterDebounce = null;
let hfCompaniesPoll = null;
let hfRecommended = false;
const HF_RECOMMENDED = ["openai","google","Qwen","deepseek-ai","microsoft","meta-llama","mistralai","huihui-ai","orcarouter","unsloth","ornith-ai"];
async function getHfAvatar(author){
  if(!author) return null;
  const key = author.toLowerCase();
  if(hfAvatarCache[key] !== undefined) return hfAvatarCache[key];
  try{
    const r = await api("GET", `/api/hf/avatar/${encodeURIComponent(author)}`);
    hfAvatarCache[key] = r.avatarUrl || null;
    return r.avatarUrl || null;
  }catch(_){
    hfAvatarCache[key] = null;
    return null;
  }
}
async function loadHfCompanies(search=""){
  const sel=$("#hf-company"); if(!sel) return;
  if(hfCompaniesPoll){ clearTimeout(hfCompaniesPoll); hfCompaniesPoll=null; }
  try{
    // Backend "All companies" is backed by a complete GGUF publisher index;
    // search is an exhaustive substring match over it, so typing reaches any
    // author even though the visible picker is capped to keep the DOM sane.
    const params = new URLSearchParams({limit: search ? "2000" : "1000"});
    if(search) params.set("search", search);
    if(hfTask) params.set("pipeline_tag", hfTask);
    if(hfQuant) params.set("quant", hfQuant);
    if(hfRecommended) params.set("recommended", "true");
    const data = await api("GET", `/api/hf/companies?${params}`);
    if(!search) hfCompaniesFull = data.companies||[];
    const toShow = search ? (data.companies||[]) : hfCompaniesFull;
    const cur = sel.value;
    sel.innerHTML = '<option value="">All companies</option>';
    for(const c of toShow){
      const o=document.createElement("option");
      o.value=c.author; o.textContent=`${c.author} (${c.count})`;
      if(c.avatarUrl) o.dataset.avatar = c.avatarUrl;
      sel.appendChild(o);
    }
    if(cur && [...sel.options].some(o=>o.value===cur)) sel.value=cur;
    const hint=$("#hf-results-hint");
    if(hint && data.totalUnique != null){
      const total = Number(data.totalUnique).toLocaleString();
      const scan = data.scanning
        ? ` · indexing GGUF publishers… ${Number(data.scanned_models||0).toLocaleString()} models`
        : "";
      hint.textContent = `${toShow.length} shown · ${total} companies${scan}`;
    }
    // The index builds in the background (~1–2 min, persisted). Keep the
    // picker growing until it is complete, but never clobber an active search.
    if(data.scanning && !search && !hfRecommended){
      hfCompaniesPoll = setTimeout(()=>{
        if(!($("#hf-company-search")?.value||"").trim()) loadHfCompanies("");
      }, 5000);
    }
  }catch(e){ console.warn("companies load failed", e.message); }
}
function filterHfCompaniesLocal(q){
  const sel=$("#hf-company"); if(!sel || !hfCompaniesFull.length) return;
  const cur = sel.value;
  const needle = (q||"").toLowerCase();
  sel.innerHTML = '<option value="">All companies</option>';
  for(const c of hfCompaniesFull){
    if(needle && !c.author.toLowerCase().includes(needle)) continue;
    const o=document.createElement("option");
    o.value=c.author; o.textContent=`${c.author} (${c.count})`;
    if(c.avatarUrl) o.dataset.avatar = c.avatarUrl;
    sel.appendChild(o);
  }
  if(cur && [...sel.options].some(o=>o.value===cur)) sel.value=cur;
}
async function loadHfPipelineTags(){
  const sel=$("#hf-pipeline-select"); if(!sel) return;
  try{
    const data = await api("GET", "/api/hf/pipeline-tags?limit=200");
    const cur = sel.value;
    // keep All option, add tags
    const existing = new Set([...sel.options].map(o=>o.value));
    for(const t of (data.pipeline_tags||[])){
      if(existing.has(t)) continue;
      const o=document.createElement("option");
      o.value=t; o.textContent=t;
      sel.appendChild(o);
    }
    if(cur) sel.value=cur;
  }catch(e){ console.warn("pipeline tags load failed", e.message); }
}
async function loadHfCollections(owner){
  const sel=$("#hf-collection"); if(!sel) return;
  sel.innerHTML = '<option value="">All collections</option>';
  sel.disabled = !owner;
  if(!owner) return;
  try{
    sel.disabled = true;
    const params = new URLSearchParams({owner, limit:"100"});
    if(hfTask) params.set("pipeline_tag", hfTask);
    if(hfQuant) params.set("quant", hfQuant);
    const data = await api("GET", `/api/hf/collections?${params}`);
    for(const c of (data.collections||[])){
      const o=document.createElement("option");
      o.value=c.slug; o.textContent=`${c.title} (${c.itemCount})`;
      sel.appendChild(o);
    }
    sel.disabled = false;
  }catch(e){
    sel.disabled = false;
    console.warn("collections load failed", e.message);
  }
}
/* downloads sub-tabs: Browse GGUFs | Custom link | Downloads (browse
   inits once — filters persist across visits instead of resetting per open) */
let hfInit = false;
function dlSubTab(name) {
  for (const n of ["browse", "custom", "jobs"]) {
    $("#dl-sub-" + n)?.classList.toggle("active", n === name);
    const pane = $("#dl-pane-" + n);
    if (pane) pane.hidden = n !== name;
  }
  // opening the Downloads subtab refreshes its list
  if (name === "jobs") loadDownloads();
}
on("#dl-sub-browse", "click", () => dlSubTab("browse"));
on("#dl-sub-custom", "click", () => dlSubTab("custom"));
on("#dl-sub-jobs", "click", () => dlSubTab("jobs"));
async function initHfBrowse(){
  if (hfInit) return;
  hfInit = true;
  // populate stores
  try{
    const stores = await api("GET","/api/downloads/stores");
    const sel = $("#hf-store"), cur = sel.value;
    if(sel && !sel.options.length){
      for(const s of stores){ const o=document.createElement("option"); o.value=s; o.textContent=s; sel.appendChild(o); }
    } else if(sel && cur) sel.value = cur;
    if(sel && !sel.value && stores.length) sel.value = stores[0];
    // also keep dl-store in sync
    const dlSel = $("#dl-store");
    if(dlSel && sel.value) dlSel.value = sel.value;
  }catch(_){}
  // populate companies + pipeline tags
  loadHfCompanies();
  loadHfPipelineTags();
  // fetch vram for recommendation
  try{
    const st = await api("GET","/api/stats");
    const vram = (st.totals?.vram?.total) || 0;
    const ram = (st.totals?.ram?.total) || 0;
    // GPU-less farms (CPU/RAM-only, Raspberry Pi) recommend by RAM.
    hfVramTotal = vram > 0 ? vram : ram;
    hfFitKind = vram > 0 ? "VRAM" : "RAM";
  }catch(_){ hfVramTotal = 0; hfFitKind = "VRAM"; }
  // Broad-discovery defaults: All quants, All tasks, Most downloads,
  // All companies, Recommended OFF. Recommended is an opt-in curated
  // shortlist; defaulting it on hid every GGUF publisher not in it.
  $("#hf-query").value = "";
  hfQuant = "";
  document.querySelectorAll("#hf-quant-chips .hw-chip").forEach(b=> b.classList.toggle("active", b.dataset.quant===hfQuant));
  hfTask = "";
  document.querySelectorAll("#hf-task-chips .hw-chip").forEach(b=> b.classList.toggle("active", b.dataset.task===hfTask));
  const pipeSel=$("#hf-pipeline-select"); if(pipeSel) pipeSel.value = hfTask;
  const sortSel=$("#hf-sort"); if(sortSel) sortSel.value = "downloads";
  hfSort = "downloads";
  hfRecommended = false;
  const recChip=$("#hf-recommended"); if(recChip){ recChip.classList.remove("active"); recChip.dataset.recommended="false"; }
  hfCompany = ""; const compSel=$("#hf-company"); if(compSel) compSel.value="";
  hfCollection = ""; const collSel=$("#hf-collection"); if(collSel) collSel.value="";
  if(compSel) await loadHfCollections("");
  doHfSearch(true);
}
async function doHfSearch(resetPage){
  if(resetPage){ hfPage = 0; hfCursor = null; hfNextCursor = null;
                 hfCursorMode = false; hfCursorStack = []; }
  hfQuery = $("#hf-query")?.value.trim() || "";
  hfSort = $("#hf-sort")?.value || "downloads";
  hfCompany = $("#hf-company")?.value || "";
  hfCollection = $("#hf-collection")?.value || "";
  const list = $("#hf-results"), status=$("#hf-status"), hint=$("#hf-results-hint");
  if(!list) return;
  // safetensors mode: no collections (they are GGUF-curated), no quant chips
  if(hfFormat === "safetensors" && hfCollection){ hfCollection = ""; const cs=$("#hf-collection"); if(cs) cs.value=""; }
  // if collection selected, show collection items instead of search
  if(hfCollection){
    list.innerHTML = `<div style="padding:12px"><div class="hf-skeleton" style="width:80%"></div><div class="hf-skeleton" style="width:60%"></div></div>`.repeat(2);
    if(status) status.textContent = "Loading collection…";
    try{
      const data = await api("GET", `/api/hf/collection?slug=${encodeURIComponent(hfCollection)}`);
      // backend already verified GGUF siblings (gguf_only) — every item
      // here is directly downloadable, no HF-page dead ends
      const models = (data.items||[]).map(it=> ({
        id: it.id, author: it.author, downloads: it.downloads||0, likes: it.likes||0, pipeline_tag: it.pipeline_tag||"", tags: it.tags||[], ggufCount: it.ggufCount||0, gated: false
      }));
      if(models.length){
        renderHfResults({models, total: models.length});
      } else {
        // renderHfResults' generic empty state uses the search query, which
        // reads as "No GGUF models found for “”" in collection mode.
        list.innerHTML = `<p class="hint" style="padding:14px">No GGUF models in “${escHtml(data.title||hfCollection)}” — this collection is source/safetensors weights only. Search the model name for community GGUF quants.</p>`;
        $("#hf-detail").style.display="none";
      }
      if(status) status.textContent = models.length
        ? `${models.length} GGUF models in "${data.title||hfCollection}"`
        : `No GGUF models in "${data.title||hfCollection}" — only source/safetensors repos`;
      if(hint) hint.textContent = `${models.length} GGUF models in collection`;
      $("#hf-prev").disabled = true;
      $("#hf-next").disabled = true;
      return;
    }catch(e){
      list.innerHTML = `<p class="status-bad" style="padding:14px">${escHtml(e.message)} — try visiting <a href="https://huggingface.co/collections/${escHtml(hfCollection)}" target="_blank">HF collection page</a> to request access if gated.</p>`;
      if(status) status.textContent = e.message;
      return;
    }
  }
  list.innerHTML = `<div style="padding:12px"><div class="hf-skeleton" style="width:80%"></div><div class="hf-skeleton" style="width:60%"></div><div class="hf-skeleton" style="width:90%"></div></div>`.repeat(3);
  if(status) status.textContent = "Searching Hugging Face…";
  try{
    const qs = new URLSearchParams({query: hfQuery, sort: hfSort, limit:"50", page:String(hfPage), quant: hfQuant, pipeline_tag: hfTask, author: hfCompany, recommended: hfRecommended ? "true" : "false", fmt: hfFormat});
    if(hfCursor) qs.set("cursor", hfCursor);
    const data = await api("GET", `/api/hf/search?${qs}`);
    renderHfResults(data);
    // gated hint
    // Pagination is cursor-based against HF's Link: rel="next" chain (the
    // deprecated skip offset silently lost rows on deep pages). Cursor
    // pages are batch-aligned and may be empty when a quant filter is
    // sparse; the backend advances and refills, so nothing is skipped.
    hfNextCursor = data.next_cursor || null;
    hfCursorMode = data.paged_by === "cursor";
    const gatedCount = (data.models||[]).filter(m=>m.gated).length;
    const recHint = hfRecommended ? " · ★ Recommended" : "";
    const exact = data.exact_total && data.total != null;
    const totalAll = data.total ?? 0;
    const hasMore = data.has_more ?? !!hfNextCursor;
    const lastPage = exact ? Math.max(1, Math.ceil(totalAll/50)) : null;
    const pageLabel = exact ? `page ${hfPage+1}/${lastPage}` : `page ${hfPage+1}${hasMore ? "" : " (end)"}`;
    const countLabel = exact ? `${data.models?.length||0} of ${totalAll} models` : `${data.models?.length||0} models${hasMore ? " · more…" : ""}`;
    if(status) status.textContent = `${countLabel} · ${pageLabel}` + (gatedCount?` · ${gatedCount} gated`:"") + recHint;
    if(hint) hint.textContent = exact ? `${totalAll} ${hfFormat === "safetensors" ? "safetensors" : "GGUF"} models` + (hfCompany?` — ${hfCompany}`: hfRecommended?` — Recommended`:"") : `${hfFormat === "safetensors" ? "safetensors" : "GGUF"} models${hasMore ? " · more available" : ""}` + (hfCompany?` — ${hfCompany}`: hfRecommended?` — Recommended`:"");
    $("#hf-prev").disabled = hfCursorMode ? !hfCursorStack.length : hfPage===0;
    $("#hf-next").disabled = !hasMore;
  }catch(e){
    const msg = e.message||"";
    const isGated = /gated|401|403|access.*restricted|invite/i.test(msg);
    list.innerHTML = isGated
      ? `<p class="status-bad" style="padding:14px">This model is invite-only or requires agreement. Visit <a href="https://huggingface.co/${escHtml(hfQuery||hfCompany||'')}" target="_blank">huggingface.co/${escHtml(hfQuery||hfCompany||'')}</a> and request access from the maintainer, then paste your token in <code>Settings → Defaults → Hugging Face token</code> (or set <code>HF_TOKEN</code> env).</p><p class="hint" style="padding:0 14px">${escHtml(msg)}</p>`
      : `<p class="status-bad" style="padding:14px">${escHtml(msg)}</p>`;
    if(status) status.textContent = e.message;
  }
}
function renderHfResults(data){
  const list=$("#hf-results"); if(!list) return;
  const models = data.models||[];
  const st = hfFormat === "safetensors";
  if(!models.length){
    const forQ = hfQuery ? ` for “${escHtml(hfQuery)}”` : "";
    list.innerHTML = `<p class="hint" style="padding:14px">No ${st?"safetensors":"GGUF"} models found${forQ}. Try Qwen, Mistral, Phi.</p>`;
    $("#hf-detail").style.display="none"; return;
  }
  list.innerHTML = models.map(m=>`
    <div class="hf-card ${hfActiveId===m.id?'active':''}" data-id="${escHtml(m.id)}">
      <img class="hf-avatar" data-author="${escHtml(m.author)}" src="${escHtml(proxiedImgSrc(`https://ui-avatars.com/api/?name=${encodeURIComponent(m.author)}&background=171c29&color=9aa5bd&size=56&bold=true`))}" alt="${escHtml(m.author)}" loading="lazy">
      <div class="hf-card-body">
        <div class="hf-card-title">${escHtml(m.id)} <span class="hf-quant-badge">${st?(m.safetensorsCount?"ST":""):(m.ggufCount||"")+" GGUF"}</span> ${m.gated?'<span class="badge" style="background:var(--warn-dim);color:var(--warn)"><i class="fa-solid fa-lock"></i> gated</span>':""}</div>
        <div class="hf-card-meta">
          <span><i class="fa-solid fa-download"></i> ${m.downloads.toLocaleString()}</span>
          <span><i class="fa-solid fa-heart"></i> ${m.likes.toLocaleString()}</span>
          ${m.pipeline_tag?`<span class="badge" style="background:var(--accent-dim);color:var(--accent)">${escHtml(m.pipeline_tag)}</span>`:""}
          ${m.tags?.includes("gguf")?`<span class="badge">gguf</span>`:""}
        </div>
        <div class="hint" style="margin-top:4px; font-size:11px">${escHtml((m.tags||[]).slice(0,4).join(" · "))}</div>
      </div>
    </div>`).join("");
  list.querySelectorAll(".hf-card").forEach(card=>{
    card.onclick = ()=> selectHfModel(card.dataset.id);
  });
  // lazy load real company avatars
  const uniq = [...new Set(models.map(m=>m.author).filter(Boolean))];
  uniq.forEach(async author=>{
    const url = await getHfAvatar(author);
    if(url){
      list.querySelectorAll(`img.hf-avatar[data-author="${CSS.escape(author)}"]`).forEach(img=>{
        img.src = proxiedImgSrc(url);
        img.onerror = ()=> { img.src = proxiedImgSrc(`https://ui-avatars.com/api/?name=${encodeURIComponent(author)}&background=171c29&color=9aa5bd&size=56&bold=true`); };
      });
    }
  });
}
async function selectHfModel(modelId){
  hfActiveId = modelId;
  document.querySelectorAll("#hf-results .hf-card").forEach(c=> c.classList.toggle("active", c.dataset.id===modelId));
  if(hfFormat === "safetensors") return selectHfSafetensorsModel(modelId);
  const detail=$("#hf-detail"); if(!detail) return;
  detail.style.display="block";
  detail.innerHTML = `<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Loading GGUF files…</p>`;
  try{
    const [author, name] = modelId.split("/");
    const data = await api("GET", `/api/hf/models/${encodeURIComponent(author)}/${encodeURIComponent(name)}/gguf`);
    const files = data.siblings||[];
    if(!files.length){
      detail.innerHTML = `<p class="status-bad" style="padding:14px">No GGUF files in <strong>${escHtml(data.id)}</strong> — this is a source (safetensors) repo, not a downloadable quant. Pick a <code>-GGUF</code> repo from the list instead, or grab the files from <a href="https://huggingface.co/${escHtml(data.id)}" target="_blank">the HF page</a>.</p>`;
      return;
    }
    // group split shards into one combined entry:
    // base-00001-of-00002.gguf + base-00002-of-00002.gguf → single
    // "base.gguf (2 shards)" row whose button downloads all shards together.
    const entries = [];
    {
      const bySplit = new Map();
      for (const f of files) {
        const m = (f.rfilename || "").match(/^(.*)-(\d+)-of-(\d+)\.gguf$/i);
        if (!m) {
          entries.push({ single: true, file: f.rfilename, quant: f.quant || "", size: f.size || 0, shards: [f] });
          continue;
        }
        const stem = m[1];
        const total = (m[3] || "").replace(/^0+/, "") || m[3];
        const key = `${stem.toLowerCase()}__of__${total}`;
        let g = bySplit.get(key);
        if (!g) {
          g = { single: false, stem, total: parseInt(total, 10) || 0, shards: [] };
          bySplit.set(key, g);
          entries.push(g);
        }
        g.shards.push(f);
      }
      for (const e of entries) {
        if (e.single) continue;
        e.shards.sort((a, b) => String(a.rfilename).localeCompare(String(b.rfilename)));
        e.file = e.shards[0].rfilename; // backend all_shards:true resolves the rest
        e.quant = e.shards[0].quant || "";
        e.size = e.shards.reduce((a, s) => a + (s.size || 0), 0);
        const base = e.stem.includes("/") ? e.stem.split("/").pop() : e.stem;
        e.display = `${base}.gguf (${e.shards.length} shards)`;
      }
      entries.sort((a, b) => (a.size || 0) - (b.size || 0));
    }
    // sort by size asc, find recommended (largest that fits 90% vram, else smallest)
    let recIdx = -1;
    if (hfVramTotal && entries.length) {
      const limit = hfVramTotal * 0.9 * 1e9;
      let best = -1;
      for (let i = 0; i < entries.length; i++) { const sz = entries[i].size || 0; if (sz <= limit && sz > best) { best = sz; recIdx = i; } }
      if (recIdx === -1) { // all too large, pick smallest
        recIdx = entries.reduce((a, b, i, arr) => (arr[a].size || Infinity) < (b.size || Infinity) ? a : i, 0);
      }
    }
    const storeVal = $("#hf-store")?.value || $("#dl-store")?.value || "llm-models";
    const avatarUrl = await getHfAvatar(data.author) || `https://ui-avatars.com/api/?name=${encodeURIComponent(data.author)}&background=171c29&color=9aa5bd&size=56&bold=true`;
    detail.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:start; gap:8px; margin-bottom:10px">
        <div style="display:flex; gap:10px; align-items:center"><img class="hf-avatar" src="${escHtml(proxiedImgSrc(avatarUrl))}" alt="${escHtml(data.author)}" style="width:32px;height:32px"><div><strong>${escHtml(data.id)}</strong> ${data.gated?'<span class="badge" style="background:var(--warn-dim);color:var(--warn)"><i class="fa-solid fa-lock"></i> gated</span>':''}<br><small class="hint">${escHtml(data.pipeline_tag||"")} · <i class="fa-solid fa-download"></i> ${data.downloads.toLocaleString()} · <i class="fa-solid fa-heart"></i> ${data.likes.toLocaleString()}</small></div></div>
        <a href="https://huggingface.co/${escHtml(data.id)}" target="_blank" class="small"><i class="fa-solid fa-external-link"></i> HF</a>
      </div>
      ${data.gated ? `<div id="hf-access-box" style="margin-bottom:10px"><p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Checking saved token against this repo…</p></div>` : ""}
      <div class="hint" style="margin-bottom:8px">${entries.length} download option(s)${files.length !== entries.length ? ` (combined from ${files.length} files)` : ` — ${files.length} GGUF file(s)`} — pick quant/size. Highlighted = fits your ${hfFitKind} (~${hfVramTotal || "?"} GB). Split models show as one row and download <strong>all shards</strong> together.</div>
      ${entries.map((e, i) => {
        const label = e.single ? "Download" : `Download all ${e.shards.length} shards`;
        const sub = e.single
          ? `${escHtml(e.quant)} · ${fmtBytes(e.size)}`
          : `${escHtml(e.quant)} · ${fmtBytes(e.size)} total`;
        const shardTip = e.single ? "" : ` <span class="badge">${e.shards.length} shards</span>`;
        const shardList = e.single ? "" : `<small class="hint" style="display:block; word-break:break-all" title="${escHtml(e.shards.map(s => s.rfilename).join("\n"))}">${escHtml(e.shards[0].rfilename)} … +${e.shards.length - 1} more</small>`;
        return `
        <div class="hf-file-row ${i === recIdx ? 'recommended' : ''}">
          <div style="min-width:0; flex:1">
            <div class="hf-detail-file">${escHtml(e.single ? e.file : e.display)}</div>
            <small class="hint">${sub} ${i === recIdx ? '<span class="badge" style="background:var(--ok-dim);color:var(--ok)">recommended</span>' : ''}${shardTip}</small>
            ${shardList}
          </div>
          <button class="small" data-file="${escHtml(e.file)}" style="background:var(--accent-dim);border-color:var(--accent);color:var(--accent); margin-left:8px">${label}</button>
        </div>`;}).join("")}
      <small class="hint" style="display:block; margin-top:8px">Downloads via <code>hf://</code> into its own folder under <code>store://${escHtml(storeVal)}</code> — selected weights + all shards, <strong>one</strong> <code>mmproj</code> (F16 when available) and the matching-quant MTP/draft head if the repo has one, plus config/tokenizer, LICENSE and README. Other quant/MTP variants are skipped. Streamed to disk, bypasses the HF cache.</small>`;
    detail.querySelectorAll("button[data-file]").forEach(btn=>{
      const origLabel = btn.textContent;
      btn.onclick = async ()=>{
        const file = btn.dataset.file;
        const store = $("#hf-store")?.value || $("#dl-store")?.value || "llm-models";
        const link = `hf://${data.id}/${file}`;
        btn.disabled=true; btn.textContent="starting…";
        try{
          const r = await api("POST","/api/downloads",{link, store, all_shards:true});
          const jobs = r.jobs || [r];
          const started = jobs.filter(j => j.status !== "done");
          const existed = jobs.filter(j => j.status === "done");
          const bundleName = r.bundle?.name || r.bundle?.bundle?.name || "";
          const modelJobs = r.model_jobs || jobs.filter(j => j.kind === "model").length || 1;
          toast(started.length
            ? `Download started → ${bundleName ? bundleName + "/" : started[0].dest} (${started.length} file${started.length > 1 ? "s" : ""}, ${modelJobs} model file${modelJobs > 1 ? "s" : ""}${r.bundle ? " + companions/metadata" : ""})${existed.length ? ` · ${existed.length} already existed` : ""}`
            : `Already exists: ${jobs[0].dest}`, started.length ? "ok" : "warn");
          loadDownloads();
          // a download starting is the event of interest — jump to its subtab
          if (started.length) dlSubTab("jobs");
        }catch(e){
          const msg = e.message||"";
          const isGated = /gated|401|403|access.*restricted|invite|agree/i.test(msg);
          if(isGated){
            toast(`Gated model — visit https://huggingface.co/${data.id} to request access, paste your token in Settings → Defaults → Hugging Face token, then retry. ${msg}`, "bad", 9000);
            detail.insertAdjacentHTML("afterbegin", `<p class="status-bad">Download failed: gated. <a href="https://huggingface.co/${escHtml(data.id)}" target="_blank">Open HF page to request access</a></p>`);
          } else toast(msg,"bad");
        }
        btn.disabled=false; btn.textContent=origLabel;
      };
    });
    if (data.gated) checkHfAccess(data, entries.length ? entries[0].file : "");
  }catch(e){
    const msg = e.message||"";
    const isGated = /gated|401|403|access.*restricted|invite|agree/i.test(msg);
    detail.innerHTML = isGated
      ? `<p class="status-bad">This model is invite-only/gated. Visit <a href="https://huggingface.co/${escHtml(modelId)}" target="_blank">huggingface.co/${escHtml(modelId)}</a> and request access from the maintainer, then paste your token in <code>Settings → Defaults → Hugging Face token</code> and retry.</p><p class="hint">${escHtml(msg)}</p>`
      : `<p class="status-bad">${escHtml(msg)}</p>`;
  }
}
/* Live token check for gated repos: 1-byte range GET proves the saved
   token can download. Granted → green banner, warning dismissed.
   Denied → warning with the concrete reason + a Re-check button (use
   right after clicking Agree on the HF page). */
async function checkHfAccess(data, testFile) {
  const box = $("#hf-access-box");
  if (!box) return;
  const hfLink = `https://huggingface.co/${data.id}`;
  const deniedHTML = (reason) => `
    <div class="hint-box" style="border-left:3px solid var(--warn); padding-left:8px">
      <i class="fa-solid fa-lock"></i> <strong>Gated model</strong> — requires agreement.
      Visit <a href="${escHtml(hfLink)}" target="_blank">${escHtml(data.id)}</a>, click “Agree and access repository”,
      then paste your token in <code>Settings → Defaults → Hugging Face token</code> and retry.
      <br><small class="hint">Check: ${escHtml(reason)}</small>
      <div style="margin-top:6px"><button class="small" id="hf-recheck">Re-check access</button></div>
    </div>`;
  try {
    const parts = (data.id || "").split("/");
    const author = parts.shift() || "";
    const name = parts.join("/");
    const q = testFile ? `?file=${encodeURIComponent(testFile)}` : "";
    const r = await api("GET", `/api/hf/access/${encodeURIComponent(author)}/${encodeURIComponent(name)}${q}`);
    if (r.access === "granted") {
      box.innerHTML = `
        <div class="hint-box" style="border-left:3px solid var(--ok); padding-left:8px">
          <i class="fa-solid fa-circle-check" style="color:var(--ok)"></i>
          <strong>Access granted</strong> — your saved token works for this repo. Downloads will succeed.
        </div>`;
    } else {
      box.innerHTML = deniedHTML(r.reason || `HF answered ${r.status || "denied"}`);
      on("#hf-recheck", "click", () => {
        box.innerHTML = `<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Checking saved token against this repo…</p>`;
        checkHfAccess(data, testFile);
      });
    }
  } catch (e) {
    box.innerHTML = deniedHTML(`couldn't verify: ${e.message}`);
    on("#hf-recheck", "click", () => {
      box.innerHTML = `<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> Checking saved token against this repo…</p>`;
      checkHfAccess(data, testFile);
    });
  }
}
function hfSetQuant(q){
  hfQuant = q||"";
  document.querySelectorAll("#hf-quant-chips .hw-chip").forEach(b=> b.classList.toggle("active", b.dataset.quant===hfQuant));
  // reflective: company/collection lists depend on quant
  loadHfCompanies();
  if(hfCompany) loadHfCollections(hfCompany);
  doHfSearch(true);
}
function hfSetTask(t){
  hfTask = t||"";
  document.querySelectorAll("#hf-task-chips .hw-chip").forEach(b=> b.classList.toggle("active", b.dataset.task===hfTask));
  const sel=$("#hf-pipeline-select"); if(sel) sel.value = hfTask;
  // reflective: company/collection lists depend on task
  loadHfCompanies();
  if(hfCompany) loadHfCollections(hfCompany);
  doHfSearch(true);
}
on("#hf-search-btn","click", ()=> doHfSearch(true));
on("#hf-query","keydown", (e)=>{ if(e.key==="Enter") doHfSearch(true); });
on("#hf-query","input", ()=>{
  clearTimeout(hfDebounce);
  hfDebounce = setTimeout(()=> doHfSearch(true), 400);
});
on("#hf-sort","change", ()=> doHfSearch(true));
on("#hf-store","change", ()=>{
  const v=$("#hf-store").value; if(v && $("#dl-store")) $("#dl-store").value=v;
  // re-render detail to update store hint
  if(hfActiveId) selectHfModel(hfActiveId);
});
document.querySelectorAll("#hf-quant-chips .hw-chip").forEach(b=>{
  b.addEventListener("click", ()=> hfSetQuant(b.dataset.quant||""));
});
document.querySelectorAll("#hf-task-chips .hw-chip").forEach(b=>{
  b.addEventListener("click", ()=> hfSetTask(b.dataset.task||""));
});
on("#hf-pipeline-select","change", ()=>{
  const v=$("#hf-pipeline-select").value || "";
  hfTask = v;
  document.querySelectorAll("#hf-task-chips .hw-chip").forEach(b=> b.classList.toggle("active", b.dataset.task===hfTask));
  loadHfCompanies();
  if(hfCompany) loadHfCollections(hfCompany);
  doHfSearch(true);
});
on("#hf-recommended","click", ()=>{
  hfRecommended = !hfRecommended;
  const chip=$("#hf-recommended"); if(chip){ chip.classList.toggle("active", hfRecommended); chip.dataset.recommended = hfRecommended?"true":"false"; }
  loadHfCompanies();
  if(hfCompany) loadHfCollections(hfCompany);
  doHfSearch(true);
});
on("#hf-company","change", async ()=>{
  hfCompany = $("#hf-company").value || "";
  hfCollection = "";
  const sel=$("#hf-collection"); if(sel) sel.value="";
  await loadHfCollections(hfCompany);
  doHfSearch(true);
});
on("#hf-collection","change", ()=>{
  hfCollection = $("#hf-collection").value || "";
  doHfSearch(true);
});
on("#hf-company-search","input", (e)=>{
  clearTimeout(hfCompanyFilterDebounce);
  hfCompanyFilterDebounce = setTimeout(()=> loadHfCompanies((e.target.value||"").trim()), 250);
});
on("#hf-prev","click", ()=>{
  if(hfCursorMode){
    if(!hfCursorStack.length) return;
    hfCursor = hfCursorStack.pop();
    hfPage = Math.max(0, hfPage - 1);
    doHfSearch(false);
  } else if(hfPage>0){
    hfPage--; doHfSearch(false);
  }
});
on("#hf-next","click", ()=>{
  if(hfCursorMode){
    if(!hfNextCursor) return;
    hfCursorStack.push(hfCursor);
    hfCursor = hfNextCursor;
    hfPage++;
    doHfSearch(false);
  } else {
    hfPage++; doHfSearch(false);
  }
});
/* format is always GGUF quants (llama.cpp). */
function hfSetFormat(fmt){
  hfFormat = "gguf";
  document.querySelectorAll("#hf-fmt-chips .hw-chip").forEach(b=> b.classList.toggle("active", b.dataset.fmt==="gguf"));
  const quantRow = $("#hf-quant-row");
  if(quantRow) quantRow.style.display = "";
  const hint = $("#hf-fmt-hint");
  if(hint) hint.textContent = "GGUF = ready-to-run quantized weights for llama.cpp";
  hfActiveId = null;
  const detail = $("#hf-detail"); if(detail){ detail.style.display="none"; }
  doHfSearch(true);
}
document.querySelectorAll("#hf-fmt-chips .hw-chip").forEach(b=>{
  b.addEventListener("click", ()=> hfSetFormat("gguf"));
});

/* ---------------- flow visualizer ---------------- */
let flowActive = false;
let flowMachines = [];   // machine topology for the diagram
let flowGpuActivity = {}; // machine -> gpu key -> {t: last activity ts, s: model_id source or null}
let flowModelLoadedAt = {}; // model_id -> ts when first seen loaded (load-order sched attribution)
let flowRenderTimer = null;
let flowSchedWs = null;
let flowUpstreamWs = null;
let flowSchedEvents = [];   // recent per-tensor backend events
let flowRpcMaps = null;     // model_id -> {file, maps: {variantLabel: {RPC0: {machine, resource}}}} from /api/rpc-map
let flowLastServers = null; // servers of the model that streamed most recently (sched attribution hint)
let flowLastModel = null;   // model_id that streamed most recently
let flowModelLastSeen = {}; // model_id -> ts of last upstream chunk (per-model serving state)
let flowFileToId = {};      // gguf filename -> model_id (incl. variant keys)
let flowModelMachines = {}; // model filename -> servers
let flowModelExposes = {}; // model_id -> expose map
let flowModelIdServers = {}; // model_id -> servers
let flowLoadedModels = [];  // model_ids currently loaded (left side)
window.__flowDebugGet = () => ({loaded: flowLoadedModels, machines: flowModelMachines, idServers: flowModelIdServers, activity: flowGpuActivity});
let flowViewport = { x: 0, y: 0, scale: 1 };
let flowPanSetup = false;
let flowLayout = {};        // node id -> {x,y} persisted to backend
let flowDrag = null;        // {id, startX, startY, origX, origY}

// window after which a model is considered no longer streaming (ms).
// upstream chunks arrive per-token, so 2.5s of silence = stream ended.
const FLOW_SERVING_WINDOW = 2500;

// Rebuild all model->servers/expose/file maps from /api/models.
// Called on init and every 3s poll so newly-saved models map correctly.
function buildFlowModelMaps(models) {
  flowModelMachines = {};
  flowModelIdServers = {};
  flowModelExposes = {};
  flowFileToId = {};
  for (const m of models) {
    const fname = (m.base_path || "").split("/").pop();
    const mid = (m.model_id || "").trim();
    if (fname && (m.servers || []).length) flowModelMachines[fname] = m.servers;
    if (fname && m.expose) flowModelExposes[fname] = m.expose;
    if (mid && (m.servers || []).length) flowModelIdServers[mid] = m.servers;
    if (mid && fname) flowFileToId[fname] = mid;
    if (m.expose) flowModelExposes[mid] = m.expose;
    for (const v of (m.variants || [])) {
      const vf = (v.base_path || m.base_path || "").split("/").pop();
      const vsrv = v.servers || m.servers || [];
      const vexp = v.expose || m.expose;
      const lab = (v.label || "").trim();
      const vkey = lab ? `${mid}--${lab}` : mid;
      // variants share the base model's GGUF filename — never let variant
      // metadata overwrite the BASE fname keys, or streaming the plain
      // single-node model lights the variant's extra machines (e.g. the
      // rpc-X3 variant lighting aibox3 while only aibox1 serves)
      const vfIsBase = !vf || vf === fname;
      if (!vfIsBase && vsrv.length) flowModelMachines[vf] = vsrv;
      if (!vfIsBase && vexp) flowModelExposes[vf] = vexp;
      if (vkey && vsrv.length) flowModelIdServers[vkey] = vsrv;
      if (!vfIsBase && vf && vkey) flowFileToId[vf] = vkey;
      if (vexp) flowModelExposes[vkey] = vexp;
    }
  }
}

// model_id of the loaded model with the freshest upstream chunk, or null.
// Sched log lines are anonymous, so only a still-streaming model is a safe attribution.
function flowFreshestModelId() {
  let best = null, bestTs = 0;
  const now = Date.now();
  for (const id of flowLoadedModels) {
    const ts = flowModelLastSeen[id] || 0;
    if (ts > bestTs && (now - ts) < FLOW_SERVING_WINDOW) { bestTs = ts; best = id; }
  }
  return best;
}

function flowActTs(v) {
  return (v && typeof v === "object") ? (v.t || 0) : (v || 0);
}

function flowActSrc(v) {
  return (v && typeof v === "object") ? (v.s || null) : null;
}

function flowSameModel(a, b) {
  if (!a || !b || a === b) return !!a && a === b;
  const ab = a.indexOf("--"), bb = b.indexOf("--");
  const aBase = ab > 0 ? a.slice(0, ab) : a;
  const bBase = bb > 0 ? b.slice(0, bb) : b;
  return aBase === bBase;
}

function flowMarkActivity(machine, key, modelId) {
  if (!machine) return;
  flowGpuActivity[machine] = flowGpuActivity[machine] || {};
  flowGpuActivity[machine][key] = { t: Date.now(), s: modelId || null };
}

// prune stale activity entries + unseen models so the activity maps can't
// grow without bound over long sessions (memory-leak guard)
setInterval(() => {
  const now = Date.now();
  for (const [mn, slots] of Object.entries(flowGpuActivity)) {
    for (const [k, v] of Object.entries(slots)) {
      if (now - flowActTs(v) > 60000) delete slots[k];
    }
    if (!Object.keys(slots).length) delete flowGpuActivity[mn];
  }
  for (const [id, ts] of Object.entries(flowModelLastSeen)) {
    if (now - ts > 300000) delete flowModelLastSeen[id];
  }
}, 60000);

function flowTrackLoadedModels(list) {
  const now = Date.now();
  const set = new Set(list || []);
  for (const id of set) {
    if (!(id in flowModelLoadedAt)) flowModelLoadedAt[id] = now;
  }
  for (const id of Object.keys(flowModelLoadedAt)) {
    if (!set.has(id)) delete flowModelLoadedAt[id];
  }
}

function flowNewestLoadedId() {
  let best = null, bestTs = 0;
  for (const id of flowLoadedModels) {
    const ts = flowModelLoadedAt[id] || 0;
    if (ts >= bestTs) { bestTs = ts; best = id; }
  }
  return best;
}

function stopFlowVisualizer() {
  if (flowRenderTimer) { clearInterval(flowRenderTimer); flowRenderTimer = null; }
  if (window._hostSimTimer) {
    clearInterval(window._hostSimTimer);
    window._hostSimTimer = null;
  }
  if (flowCometsRAF) { cancelAnimationFrame(flowCometsRAF); flowCometsRAF = 0; }
  if (flowPacketRAF) { cancelAnimationFrame(flowPacketRAF); flowPacketRAF = 0; }
  if (typeof flowWavesRAF !== "undefined" && flowWavesRAF) {
    cancelAnimationFrame(flowWavesRAF);
    flowWavesRAF = 0;
  }
  const cv = document.getElementById("flow-waves");
  try { cv?._wavesStop?.(); } catch (_) {}
  window._flowWavesStarted = false;
  const sw = flowSchedWs;
  flowSchedWs = null;
  if (sw) { sw.onclose = null; try { sw.close(); } catch (_) {} }
  const uw = flowUpstreamWs;
  flowUpstreamWs = null;
  if (uw) { uw.onclose = null; try { uw.close(); } catch (_) {} }
  flowActive = false;
}

async function initFlowVisualizer() {
  if (flowActive) {
    // re-entering the tab: waves may have sized 0x0 while hidden
    startFlowWaves();
    requestFlowRender();
    return;
  }
  flowActive = true;
  startFlowWaves();   // waves are traffic-independent — run from first open
  const status = $("#flow-status");
  if (status) status.textContent = "connecting…";
  // load machine topology for the diagram
  try { flowMachines = await api("GET", "/api/machines"); } catch (_) { flowMachines = []; }
  // build model filename -> servers map so we know which machines to light for each model
  try {
    const models = await api("GET", "/api/models");
    buildFlowModelMaps(models);
  } catch (_) { buildFlowModelMaps([]); }
  // exact RPC<N> -> (machine, resource) maps for sched attribution
  try { flowRpcMaps = await api("GET", "/api/rpc-map"); } catch (_) { flowRpcMaps = null; }
  // loaded models for the left side
  try {
    const l = await api("GET", "/api/swap/loaded");
    flowLoadedModels = l.loaded || [];
  } catch (_) { flowLoadedModels = []; }
  flowTrackLoadedModels(flowLoadedModels);
  // persisted node positions
  try { flowLayout = await api("GET", "/api/flow/layout"); } catch (_) { flowLayout = {}; }
  if (!document.getElementById("tab-visualizer")?.classList.contains("active")) {
    flowActive = false;
    return;
  }
  renderFlowDiagram();
  // upstream token stream -> which model is currently serving (direct or RPC)
  try { connectUpstreamWs(); } catch (_) {}
  // real per-tensor backend assignment (GGML_SCHED_DEBUG=2) -> cross-device movement
  try {
    flowSchedWs = new WebSocket(`ws://${location.host}/ws/flow/sched`);
    flowSchedWs.onmessage = (e) => {
      let ev;
      try { ev = JSON.parse(e.data); } catch (_) { return; }
      handleSchedEvent(ev);
    };
    flowSchedWs.onopen = () => { if (status) status.textContent = "live"; };
    flowSchedWs.onclose = (e) => {
      console.warn("[flow] sched ws closed", e.code, e.reason);
      flowActive = false;
      if (status) status.textContent = "disconnected";
      if (!document.hidden && $("#tab-visualizer")?.classList.contains("active")) {
        setTimeout(initFlowVisualizer, 2000);
      }
    };
    flowSchedWs.onerror = (e) => { console.error("[flow] sched ws error", e); if (status) status.textContent = "error"; };
  } catch (e) { console.error("[flow] sched ws failed", e); }
  // warn if a loaded model is actively serving but no sched events arrive
  // (single-GPU models legitimately have no cross-device sched, so only warn when streaming)
  let flowWarnedNoSched = false;
  let flowMachinesPollTick = 0;
  let flowLoadedPollTick = 0;
  setTimeout(() => {
    const streaming = Object.keys(flowModelLastSeen).filter(id =>
      Date.now() - (flowModelLastSeen[id] || 0) < FLOW_SERVING_WINDOW);
    if (streaming.length && flowLoadedModels.length && !flowSchedEvents.length && !flowWarnedNoSched) {
      flowWarnedNoSched = true;
      console.warn("[flow] serving", streaming, "but no sched events — single-GPU models have no cross-device sched; upstream token stream drives the animation");
    }
  }, 8000);
  // keep the diagram fresh and keep loaded-model list live. 500ms so the
  // 1500ms activity decay visibly turns off promptly — a slow poll made
  // lights/edges linger long after activity stopped (laggy feel).
  if (flowRenderTimer) clearInterval(flowRenderTimer);
  flowRenderTimer = setInterval(async () => {
    if (!document.getElementById("tab-visualizer")?.classList.contains("active")) return;
    // machine topology refresh (every 10s): a new card / RAM change
    // shows up without re-fetching on every animation tick
    if (++flowMachinesPollTick % 20 === 0) {
      try {
        const fresh = await api("GET", "/api/machines");
        if (JSON.stringify(fresh) !== JSON.stringify(flowMachines)) {
          flowMachines = fresh;
          flowLastSvg = null;  // force redraw even if layout looks same
        }
      } catch (_) {}
    }
    if (++flowLoadedPollTick % 4 === 0) {
      try {
        const l = await api("GET", "/api/swap/loaded");
        const loaded = l.loaded || [];
        if (JSON.stringify(loaded) !== JSON.stringify(flowLoadedModels)) flowLoadedModels = loaded;
        flowTrackLoadedModels(flowLoadedModels);
      } catch (_) {}
    }
    try {
      const models = await api("GET", "/api/models");
      buildFlowModelMaps(models);
    } catch (_) {}
    if (!flowDrag) renderFlowDiagram();
  }, 500);
  // n8n-style pan/zoom: wheel to zoom toward cursor, drag to pan
  if (!flowPanSetup) {
    flowPanSetup = true;
    const canvas = $("#flow-canvas");
    canvas.addEventListener("wheel", (e) => {
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const factor = e.deltaY < 0 ? 1.1 : 0.9;
      const newScale = Math.min(3, Math.max(0.3, flowViewport.scale * factor));
      flowViewport.x = mx - (mx - flowViewport.x) * (newScale / flowViewport.scale);
      flowViewport.y = my - (my - flowViewport.y) * (newScale / flowViewport.scale);
      flowViewport.scale = newScale;
      const vp = document.getElementById("flow-viewport");
      if (vp) vp.setAttribute("transform", `translate(${flowViewport.x},${flowViewport.y}) scale(${flowViewport.scale})`);
    }, {passive: false});
    let panning = false, startX, startY, startPanX, startPanY;
    canvas.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      panning = true;
      canvas.classList.add("grabbing");
      startX = e.clientX; startY = e.clientY;
      startPanX = flowViewport.x; startPanY = flowViewport.y;
    });
    window.addEventListener("mousemove", (e) => {
      if (!panning) return;
      flowViewport.x = startPanX + (e.clientX - startX);
      flowViewport.y = startPanY + (e.clientY - startY);
      const vp = document.getElementById("flow-viewport");
      if (vp) vp.setAttribute("transform", `translate(${flowViewport.x},${flowViewport.y}) scale(${flowViewport.scale})`);
    });
    window.addEventListener("mouseup", () => {
      if (panning) { panning = false; canvas.classList.remove("grabbing"); }
    });
    document.getElementById("flow-zoom-in")?.addEventListener("click", () => {
      flowViewport.scale = Math.min(3, flowViewport.scale * 1.2);
      document.getElementById("flow-viewport")?.setAttribute("transform", `translate(${flowViewport.x},${flowViewport.y}) scale(${flowViewport.scale})`);
    });
    document.getElementById("flow-zoom-out")?.addEventListener("click", () => {
      flowViewport.scale = Math.max(0.3, flowViewport.scale / 1.2);
      document.getElementById("flow-viewport")?.setAttribute("transform", `translate(${flowViewport.x},${flowViewport.y}) scale(${flowViewport.scale})`);
    });
    document.getElementById("flow-zoom-fit")?.addEventListener("click", () => {
      flowViewport = {x:0, y:0, scale:1};
      document.getElementById("flow-viewport")?.setAttribute("transform", `translate(0,0) scale(1)`);
    });
    document.getElementById("flow-zoom-reset")?.addEventListener("click", () => {
      flowViewport = {x:0, y:0, scale:1};
      document.getElementById("flow-viewport")?.setAttribute("transform", `translate(0,0) scale(1)`);
    });
    document.getElementById("flow-auto")?.addEventListener("click", async () => {
      flowLayout = {};
      try { await api("POST", "/api/flow/layout", {layout:{}}); } catch(_){}
      renderFlowDiagram();
    });
  }
}

function connectUpstreamWs() {
  const ws = new WebSocket(`ws://${location.host}/ws/flow/upstream`);
  flowUpstreamWs = ws;
  // ignore the first second after open — belt+braces against any backend
  // history replay so a page reload never flares up old activity
  const openedAt = Date.now();
  ws.onmessage = (e) => {
    if (Date.now() - openedAt < 1000) return;
    let ev;
    try { ev = JSON.parse(e.data); } catch (_) { console.warn("[flow] upstream bad json", e.data); return; }
    handleUpstreamEvent(ev);
  };
  // reconnect on drop: llama-swap restarts / model swaps end the upstream
  // SSE tail, which closes this ws — without reconnect the upstream
  // fallback (the ONLY driver for single-node single-GPU models) stays
  // dead until a manual page reload
  ws.onclose = () => {
    if (flowUpstreamWs !== ws) return; // replaced by a newer connection
    flowUpstreamWs = null;
    console.warn("[flow] upstream ws closed — reconnecting in 2s");
    if (!document.hidden && $("#tab-visualizer")?.classList.contains("active")) {
      setTimeout(() => {
        if (!flowUpstreamWs && !document.hidden &&
            $("#tab-visualizer")?.classList.contains("active")) {
          try { connectUpstreamWs(); } catch (_) {}
        }
      }, 2000);
    }
  };
  ws.onerror = (e) => console.error("[flow] upstream ws error", e);
}

function handleUpstreamEvent(ev) {
  // hidden/inactive tab: still record lastSeen (cheap) but skip the
  // machine-lighting work — nothing is visible to animate
  if (document.hidden || !$("#tab-visualizer")?.classList.contains("active")) {
    const raw0 = ev.model || "";
    const fname0 = raw0.split("/").pop();
    const mid0 = flowFileToId[fname0] || fname0;
    flowModelLastSeen[mid0] = Date.now();
    return;
  }
  const raw = ev.model || "";
  const fname = raw.split("/").pop();
  // upstream gives GGUF path, but also handle bare model_id
  const servers = flowModelMachines[fname] || flowModelIdServers[fname] || flowModelIdServers[raw] || flowModelMachines[raw];
  if (!servers) console.warn("[flow] upstream no servers for", fname, "known:", Object.keys(flowModelMachines).slice(0, 3));
  if (servers && servers.length) {
    // resolve to a model_id (so per-model serving state is keyed consistently
    // even when several models co-serve). fall back to the raw id/fname.
    const mid = flowFileToId[fname] || (flowModelIdServers[raw] ? raw : null) || (flowModelIdServers[fname] ? fname : null) || fname;
    const now = Date.now();
    flowModelLastSeen[mid] = now;
    // variant keys ("id--label") may show up in the loaded list as just "id"
    // (llama-swap registers under the base id), so record both so the node
    // lights regardless of which form /api/swap/loaded returned.
    const dash = mid.indexOf("--");
    if (dash > 0) flowModelLastSeen[mid.slice(0, dash)] = now;
    flowLastModel = mid;          // most-recently-streaming model (sched attribution hint)
    flowLastServers = servers;    // kept for sched fallback + legacy references
    // light up the serving machine(s) in real time (fallback when sched debug is quiet)
    // SOURCE-TAGGED with this model so other models' edges can't claim it
    for (const srv of servers) {
      flowGpuActivity[srv] = flowGpuActivity[srv] || {};
      const m = flowMachines.find(x => x.name === srv);
      const nGpus = ((m && m.detected) || {}).gpu_names || [];
      const alloc = (flowModelExposes[mid] || flowModelExposes[fname] || {})[srv];
      const gi = alloc && alloc.gpus && alloc.gpus.length
        ? parseInt((alloc.gpus[0].match(/\d+/) || [0])[0], 10)
        : (nGpus.length ? 0 : "RAM");
      flowMarkActivity(srv, gi, mid);
    }
    // HOST-ONLY models: upstream logs barely stream, so simulate the
    // machine-style continuous GPU light — keep the host's GPU/RAM cells
    // marked for 2.5s after each token, refreshed on a fast interval
    // while the model is the most recent streamer
    const isHostOnly = servers.length === 1 && flowMachines.find(x => x.name === servers[0] && x.role === "master");
    if (isHostOnly && !window._hostSimTimer) {
      // capture loop-scoped values — the interval closure outlives them
      const hSrv = servers[0];
      const hMid = mid;
      const hAlloc = (flowModelExposes[mid] || flowModelExposes[fname] || {})[hSrv];
      const hM = flowMachines.find(x => x.name === hSrv);
      const hNGpus = ((hM && hM.detected) || {}).gpu_names || [];
      const hGi = hAlloc && hAlloc.gpus && hAlloc.gpus.length
        ? parseInt((hAlloc.gpus[0].match(/\d+/) || [0])[0], 10)
        : (hNGpus.length ? 0 : "RAM");
      window._hostSimTimer = setInterval(() => {
        const seen = Date.now() - (flowModelLastSeen[hMid] || 0);
        if (seen > 3000 || !$("#tab-visualizer")?.classList.contains("active")) {
          clearInterval(window._hostSimTimer);
          window._hostSimTimer = null;
          return;
        }
        flowMarkActivity(hSrv, hGi, hMid);
        requestFlowRender();
      }, 400);
    }
    requestFlowRender();
  }
}

function handleSchedEvent(ev) {
  // hidden/inactive tab: drop the event entirely — sched floods are the
  // heaviest stream (thousands of lines per load) and nothing is visible
  if (document.hidden || !$("#tab-visualizer")?.classList.contains("active")) return;
  // keep a rolling buffer of recent per-tensor backend assignments
  flowSchedEvents.push(ev);
  if (flowSchedEvents.length > 200) flowSchedEvents.shift();
  // sched lines arrive at thousands/sec during loads — cap processing so
  // the render loop can't be starved (memory leak fuel: every event bumps
  // activity timestamps, forcing the SVG diff to always differ)
  const t = Date.now();
  if (t - (handleSchedEvent._last || 0) < 250) return;
  handleSchedEvent._last = t;
  const backend = (ev.backend || "").toLowerCase();
  const now = Date.now();
  // Sched lines carry NO model id, so attribution decides which model's
  // edges light up. Policy:
  //   1. A model still streaming (upstream chunk < SERVING_WINDOW old)
  //      owns the sched — tokens flowing = graph is computing.
  //   2. Nothing streaming: single loaded model -> it owns the sched
  //      (LOAD-time events must light edges too).
  //   3. Multiple loaded, none streaming: most-recently-loaded model.
  const freshest = flowFreshestModelId();
  let owner = freshest;
  let targets;
  if (owner) {
    targets = flowModelIdServers[owner] || flowLastServers;
  } else if (flowLoadedModels.length === 1) {
    owner = flowLoadedModels[0];
    targets = flowModelIdServers[owner] || flowLastServers;
  } else if (flowLoadedModels.length > 1) {
    owner = flowNewestLoadedId();
    targets = flowModelIdServers[owner] || flowLastServers;
  } else {
    targets = flowLastServers && flowLastServers.length ? flowLastServers : null;
  }
  if (!targets) return;
  // Exact RPC<N> -> {machine, resource} map from the backend (the same
  // numbering the generated scripts count devices with). Fetched on
  // visualizer init; falls back to the old modulo guess only if absent.
  if (!flowRpcMaps) return;
  const mapFor = flowRpcMaps[owner] || (owner && owner.indexOf("--") > 0
    ? (flowRpcMaps[owner.split("--")[0]] || {}).maps
    : null) || null;
  const variantLabel = owner && owner.indexOf("--") > 0 ? owner.split("--")[1] : "";
  const rpcMap = mapFor && mapFor.maps
    ? (mapFor.maps[variantLabel] || mapFor.maps[""] || {})
    : (mapFor || {});
  if (backend.startsWith("rpc")) {
    // Exact resolution: RPC<N> -> machine + resource (GPU index or RAM).
    // No modulo guessing — an unknown id simply doesn't light anything.
    const entry = rpcMap[backend.toUpperCase()];
    if (entry && entry.machine) {
      const gi = entry.resource === "RAM"
        ? "RAM"
        : parseInt((entry.resource.match(/\d+/) || [0])[0], 10);
      flowMarkActivity(entry.machine, gi, owner);
      requestFlowRender();
      return;
    }
    // no map entry for this token: don't guess, don't light
    return;
  }
  if (backend.startsWith("cuda") || backend.startsWith("rocm") || backend.startsWith("metal")) {
    const gi = parseInt((backend.match(/\d+/) || [0])[0], 10);
    // CUDA/ROCm/Metal lives on the host (first server) of the model
    const host = targets[0];
    const m = flowMachines.find(x => x.name === host);
    const nGpus = ((m && m.detected) || {}).gpu_names || [];
    if (nGpus.length) {
      flowMarkActivity(host, Math.min(gi, nGpus.length - 1), owner);
    }
  } else if (backend === "cpu") {
    // A CPU-backend node runs only where its graph split lives. With a
    // known owner's rpc_map, RAM devices it names own the CPU work;
    // without one, attribute to the host only (never broadcast to all).
    const ramMachines = new Set(
      Object.values(rpcMap || {})
        .filter(e => e && e.resource === "RAM")
        .map(e => e.machine));
    if (ramMachines.size) {
      for (const name of ramMachines) flowMarkActivity(name, "RAM", owner);
    } else if (targets.length) {
      flowMarkActivity(targets[0], "RAM", owner);
    }
  }
  requestFlowRender();
}

// Coalesce render requests: WS event floods (sched/upstream) each used to
// call renderFlowDiagram() directly — thousands of full innerHTML rebuilds
// per load. RAF batches them to at most one draw per frame.
let flowRenderPending = false;
let flowLastSvg = null; // last rendered SVG string (skip identical rebuilds)
function requestFlowRender() {
  if (!window._flowWavesStarted) {
    window._flowWavesStarted = true;
    startFlowWaves();
  }
  if (flowRenderPending) return;
  flowRenderPending = true;
  requestAnimationFrame(() => {
    flowRenderPending = false;
    renderFlowDiagram();
  });
}
// waves start lazily on first render (see requestFlowRender)

/* Packet particles: glowing dots riding active edges. RAF loop walks
   each active <line> with SVG geometry + spawns SVG circles that fade. */
let flowPacketRAF = 0;
/* Unified comet simulation: bright dots flowing along the chain rails.
   Per leg: 4 comets at varying speeds, staggered, positioned via getPointAtLength on the
   leg's measurer polyline — always exactly on the path. */
let flowCometsRAF = 0;
function startFlowComets() {
  cancelAnimationFrame(flowCometsRAF);
  const tick = (t) => {
    flowCometsRAF = requestAnimationFrame(tick);
    if (document.hidden || !$("#tab-visualizer")?.classList.contains("active")) return;
    const liveVp = document.getElementById("flow-viewport");
    if (!liveVp) return;
    // every leg: independent comets, staggered, simple and stable.
    // no cross-leg chaining — each rail owns its own dots.
    // 4 comets per leg at varying speeds (read from data-speed so each dot
    // keeps its own pace across re-renders).
    const tNow = t / 1000;
    for (const cm of [...liveVp.querySelectorAll("line.flow-chain-comet")]) {
      const pathEl = [...liveVp.querySelectorAll(".flow-chain-path")].find(
        p => p.getAttribute("data-flow-id") === cm.dataset.legId);
      if (!pathEl || !pathEl.getTotalLength) continue;
      const len = pathEl.getTotalLength();
      if (!len || !isFinite(len) || len <= 0) continue;
      const slot = parseFloat(cm.dataset.slot || "0");
      const speed = parseFloat(cm.dataset.speed || "0.35");
      const prog = ((tNow * speed + slot * 0.25) % 1);
      const head = prog * len;
      const tail = Math.max(0, head - 10);
      const a = pathEl.getPointAtLength(tail);
      const b = pathEl.getPointAtLength(head);
      cm.setAttribute("x1", a.x); cm.setAttribute("y1", a.y);
      cm.setAttribute("x2", b.x); cm.setAttribute("y2", b.y);
      const edgeFade = Math.min(1, Math.min(prog, 1 - prog) * 5);
      cm.setAttribute("opacity", (0.95 * edgeFade).toFixed(2));
    }
  };
  flowCometsRAF = requestAnimationFrame(tick);
}

/* PS3-XMB-style flowing ribbon waves: layered translucent sine bands
   drifting slowly behind the graph. Interval-driven; pauses when tab hidden.
   Shared renderer: the visualizer's #flow-waves canvas AND the global
   #bg-waves canvas (fixed behind every page) both use it. */
let flowWavesRAF = 0;
let bgWavesRAF = 0;
function startWaveRenderer(canvasId, alphaScale, requireVisualizerTab) {
  const cv = document.getElementById(canvasId);
  if (!cv || cv._wavesStarted) return cv ? null : null;
  const ctx = cv.getContext("2d", { alpha: true, desynchronized: true });
  if (!ctx) return null;
  cv._wavesStarted = true;
  let W = 0, H = 0;
  let ratio = 1;
  const resize = () => {
    const r = cv.getBoundingClientRect();
    // Cap the backing-store scale: 2x/3x displays otherwise pay 4-9x the
    // fill cost for a backdrop that is intentionally soft.
    ratio = Math.min(window.devicePixelRatio || 1, 1.5);
    W = cv.width = Math.max(1, Math.round(r.width * ratio));
    H = cv.height = Math.max(1, Math.round(r.height * ratio));
  };
  resize();
  window.addEventListener("resize", resize);
  if (requireVisualizerTab) window.addEventListener("resize", () => requestFlowRender());
  const rootEl = document.documentElement;
  const readRibbon = () => {
    const rs = getComputedStyle(rootEl);
    return (rs.getPropertyValue("--ribbon").trim()
      || rs.getPropertyValue("--accent").trim() || "#7aa2ff");
  };
  let accent = readRibbon();
  let lastTheme = rootEl.getAttribute("data-theme");
  let waveFrame = 0;
  // ribbon FX: glow (alpha multiplier) + vivid (saturation multiplier),
  // tunable per theme via --ribbon-glow / --ribbon-sat
  const readFx = () => {
    const rs = getComputedStyle(rootEl);
    const num = (v, d) => {
      const f = parseFloat(v);
      return Number.isFinite(f) ? Math.min(2.5, Math.max(0, f)) : d;
    };
    return {
      glow: num(rs.getPropertyValue("--ribbon-glow"), 1),
      sat: num(rs.getPropertyValue("--ribbon-sat"), 1),
      alpha: num(rs.getPropertyValue("--ribbon-alpha"), 1),
    };
  };
  let ribbonFx = readFx();
  const start = performance.now();
  // 4 ribbon layers, each an independent phase/speed/opacity — organic
  // overlap like the XMB background
  const bands = [
    { amp: 40, speed: 0.00014, phase: 0.9, width: 1.8, alpha: 0.12, yOff: 0.08 },
    { amp: 52, speed: 0.00011, phase: 2.4, width: 1.4, alpha: 0.10, yOff: 0.18 },
    { amp: 46, speed: 0.00016, phase: 0.0, width: 2.2, alpha: 0.16, yOff: 0.30 },
    { amp: 62, speed: 0.00012, phase: 1.7, width: 1.6, alpha: 0.11, yOff: 0.44 },
    { amp: 62, speed: 0.00020, phase: 3.1, width: 1.2, alpha: 0.08, yOff: 0.58 },
    { amp: 38, speed: 0.00024, phase: 4.6, width: 3.0, alpha: 0.13, yOff: 0.72 },
    { amp: 55, speed: 0.00010, phase: 5.9, width: 1.0, alpha: 0.07, yOff: 0.50 },
    { amp: 50, speed: 0.00013, phase: 4.1, width: 1.6, alpha: 0.11, yOff: 0.84 },
    { amp: 42, speed: 0.00018, phase: 2.8, width: 2.0, alpha: 0.12, yOff: 0.93 },
  ];
  const tick = (t) => {
    if (document.hidden) return;
    if (requireVisualizerTab && !$("#tab-visualizer")?.classList.contains("active")) return;
    // theme switch = new ribbon color: re-read when data-theme changes.
    // Custom-theme color dragging never changes data-theme, so also
    // re-check the computed value every 15th frame (cheap, catches drags).
    const th = rootEl.getAttribute("data-theme");
    if (th !== lastTheme) { lastTheme = th; accent = readRibbon(); ribbonFx = readFx(); }
    else if (++waveFrame % 15 === 0) {
      const rb = readRibbon(); if (rb !== accent) accent = rb;
      const fx = readFx();
      if (fx.glow !== ribbonFx.glow || fx.sat !== ribbonFx.sat ||
          fx.alpha !== ribbonFx.alpha) ribbonFx = fx;
    }
    // self-heal size: the tab starts hidden, so the first measure was 0x0
    const r = cv.getBoundingClientRect();
    if (Math.round(r.width * devicePixelRatio) !== W || Math.round(r.height * devicePixelRatio) !== H) resize();
    ctx.clearRect(0, 0, W, H);
    const time = t - start;
    ctx.save();
    ctx.scale(ratio, ratio);
    const w = W / ratio, h = H / ratio;
    // Bound path segments so a wide window does not multiply the CPU cost.
    const step = Math.max(12, Math.ceil(w / 220));
    for (const b of bands) {
      const path = () => {
        ctx.beginPath();
        const yBase = h * b.yOff;
        for (let x = -20; x <= w + 20; x += step) {
          const y = yBase
            + Math.sin(x * 0.006 + time * b.speed * 2 + b.phase) * b.amp
            + Math.sin(x * 0.0021 - time * b.speed * 1.4 + b.phase * 2) * b.amp * 0.45;
          if (x <= 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
      };
      const ribbonColor = vividColor(accent, ribbonFx.sat);
      // FX (halo + breathing) ONLY when the theme actually tunes glow/sat —
      // defaults render exactly like the original plain ribbons
      const fxOn = (ribbonFx.glow !== 1 || ribbonFx.sat !== 1);
      // same glow fade in/out as the llama-swap core (flow-core-pulse):
      // each band breathes on the same 2.4s rhythm, staggered by phase
      const breathe = (!fxOn || ribbonFx.glow === 0)
        ? 1 : (0.7 + 0.3 * Math.sin(time * (2 * Math.PI / 2400) + b.phase));
      // glow 0 = halo off but core stays full plain brightness
      const glowBoost = ribbonFx.glow === 0 ? 1 : (0.75 + 0.25 * ribbonFx.glow);
      // Opacity control: 1 = original ribbon, >1 ramps aggressively so
      // the high end actually becomes opaque instead of barely shifting.
      const alphaMult = ribbonFx.alpha <= 1
        ? ribbonFx.alpha : 1 + (ribbonFx.alpha - 1) * 10;
      const baseAlpha = Math.min(
        1, b.alpha * alphaScale * alphaMult *
        (fxOn ? glowBoost * breathe : 1));
      // pass 1 — glow fade: nested soft shells (wide→narrow, faint→less
      // faint) so the halo FADES out instead of ending in a hard edge.
      // No shadowBlur (it tanks the frame rate); layered round strokes
      // approximate the same blurred falloff, like the visualizer halos.
      if (fxOn && ribbonFx.glow > 0.02) {
        const shells = [[7, 0.10], [4.5, 0.20], [2.5, 0.32]];
        for (const [wm, am] of shells) {
          path();
          ctx.strokeStyle = ribbonColor;
          ctx.shadowBlur = 0;
          ctx.globalAlpha = Math.min(0.5, baseAlpha * am * ribbonFx.glow * breathe);
          ctx.lineWidth = b.width * wm;
          ctx.lineCap = "round";
          ctx.stroke();
        }
      }
      // pass 2 — crisp core line
      path();
      ctx.shadowBlur = 0;
      ctx.lineCap = "round";
      ctx.strokeStyle = ribbonColor;
      ctx.globalAlpha = baseAlpha;
      ctx.lineWidth = b.width;
      ctx.stroke();
    }
    ctx.restore();
  };
  // requestAnimationFrame instead of setInterval: no queued callbacks and
  // the browser can naturally slow us down on a loaded machine. Ambient
  // background ribbons run at 30fps; the visualizer stays at 60fps.
  const minInterval = requireVisualizerTab ? 1000 / 60 : 1000 / 30;
  let last = 0;
  let raf = 0;
  const frame = (t) => {
    if (!cv._wavesStarted) { raf = 0; return; }
    raf = requestAnimationFrame(frame);
    if (t - last < minInterval) return;
    last = t;
    tick(t);
  };
  cv._wavesStop = () => {
    cv._wavesStarted = false;
    cancelAnimationFrame(raf);
    raf = 0;
  };
  raf = requestAnimationFrame(frame);
  return raf;
}
function startFlowWaves() {
  if (!flowWavesRAF) flowWavesRAF = startWaveRenderer("flow-waves", 1, true);
}
/* master ribbons toggle — independent of theme: kills the paint loops
   entirely when off (not just hidden) */
// Extend this list when adding new backdrop styles.
const RIBBON_MODES = [
  { id: "ribbons", name: "Ribbons" },
  { id: "starfield", name: "Starfield" },
  { id: "network", name: "Point Map" },
  { id: "topography", name: "Topography" },
  { id: "dotmatrix", name: "Dot Matrix" },
  { id: "hexmesh", name: "Hex Mesh" },
  { id: "floatinghex", name: "Floating Shapes" },
  { id: "voronoi", name: "Voronoi" },
  { id: "circuit", name: "Circuit Board" },
  { id: "none", name: "None" },
];
function currentRibbonMode() {
  let mode = localStorage.getItem("ui-ribbons-mode");
  if (!mode) mode = localStorage.getItem("ui-ribbons") === "0" ? "none" : "ribbons";
  return RIBBON_MODES.some(m => m.id === mode) ? mode : "ribbons";
}
function paintRibbonMode() {
  const sel = $("#set-ribbons-mode");
  if (!sel) return;
  if (!sel.options.length) {
    sel.innerHTML = RIBBON_MODES.map(m =>
      `<option value="${m.id}">${escHtml(m.name)}</option>`).join("");
  }
  sel.value = currentRibbonMode();
  const cb = $("#set-ribbons");
  if (cb) cb.checked = currentRibbonMode() !== "none";
}
function stopBackground() {
  cancelAnimationFrame(bgWavesRAF);
  bgWavesRAF = 0;
  const cv = document.getElementById("bg-waves");
  if (!cv) return;
  cv._wavesStarted = false;
  if (cv._wavesStop) cv._wavesStop();
}

function vividColor(hex, sat) {
  const m = /^#([0-9a-fA-F]{6})$/.exec((hex || "").trim());
  if (!m || sat === 1) return hex;
  let r = parseInt(m[1].substr(0, 2), 16) / 255,
      g = parseInt(m[1].substr(2, 2), 16) / 255,
      b = parseInt(m[1].substr(4, 2), 16) / 255;
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b);
  let h = 0, s = 0; const l = (mx + mn) / 2;
  if (mx !== mn) {
    const d = mx - mn;
    s = l > 0.5 ? d / (2 - mx - mn) : d / (mx + mn);
    if (mx === r) h = (g - b) / d + (g < b ? 6 : 0);
    else if (mx === g) h = (b - r) / d + 2;
    else h = (r - g) / d + 4;
    h /= 6;
  }
  s = Math.min(1, s * sat);
  const hue2rgb = (p, q, t) => {
    if (t < 0) t += 1; if (t > 1) t -= 1;
    if (t < 1/6) return p + (q - p) * 6 * t;
    if (t < 1/2) return q;
    if (t < 2/3) return p + (q - p) * (2/3 - t) * 6;
    return p;
}
  let rr, gg, bb;
  if (s === 0) { rr = gg = bb = l; }
  else {
    const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
    const p = 2 * l - q;
    rr = hue2rgb(p, q, h + 1/3); gg = hue2rgb(p, q, h); bb = hue2rgb(p, q, h - 1/3);
  }
  return `rgb(${Math.round(rr*255)},${Math.round(gg*255)},${Math.round(bb*255)})`;
}

function _clipPoly(poly, nx, ny, c) {
  const out = [];
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i], b = poly[(i + 1) % poly.length];
    const fa = nx * a[0] + ny * a[1] - c;
    const fb = nx * b[0] + ny * b[1] - c;
    if (fa <= 0) out.push(a);
    if ((fa <= 0) !== (fb <= 0)) {
      const t = fa / (fa - fb);
      out.push([a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]);
    }
  }
  return out;
}

function _graphEdge(edges, map, adj, a, b) {
  if (!a || !b) return;
  const ka = `${Math.round(a[0] * 2)},${Math.round(a[1] * 2)}`;
  const kb = `${Math.round(b[0] * 2)},${Math.round(b[1] * 2)}`;
  if (ka === kb) return;
  const key = ka < kb ? ka + "|" + kb : kb + "|" + ka;
  if (map.has(key)) return;
  const edge = { a, b, ka, kb, len: Math.hypot(b[0] - a[0], b[1] - a[1]) };
  map.set(key, edge);
  edges.push(edge);
}

function buildVoronoiGraph(w, h) {
  const pad = 50;
  const n = Math.max(50, Math.min(220, Math.round(w * h / 8000)));
  const sites = Array.from({ length: n }, () => ({
    x: 30 + Math.random() * (w - 60),
    y: 30 + Math.random() * (h - 60),
  }));
  const edges = [], map = new Map();
  for (let i = 0; i < sites.length; i++) {
    const s = sites[i];
    let poly = [[-pad, -pad], [w + pad, -pad], [w + pad, h + pad], [-pad, h + pad]];
    for (let j = 0; j < sites.length && poly.length >= 3; j++) {
      if (i === j) continue;
      const t = sites[j];
      const dx = t.x - s.x, dy = t.y - s.y;
      if (!dx && !dy) continue;
      poly = _clipPoly(poly, dx, dy,
        dx * (s.x + t.x) / 2 + dy * (s.y + t.y) / 2);
    }
    for (let k = 0; k < poly.length; k++) {
      _graphEdge(edges, map, null, poly[k], poly[(k + 1) % poly.length]);
    }
  }
  const adj = new Map();
  edges.forEach((e, i) => {
    for (const key of [e.ka, e.kb]) {
      const list = adj.get(key) || [];
      list.push(i);
      adj.set(key, list);
    }
  });
  return { edges, adj };
}

function buildCircuitGraph(w, h) {
  const sx = 70, sy = 54;
  const cols = Math.max(2, Math.ceil(w / sx)), rows = Math.max(2, Math.ceil(h / sy));
  const nodes = [], nodeAt = new Map();
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const key = `${r},${c}`;
      const p = [c * sx + 35, r * sy + 27];
      nodeAt.set(key, p);
      nodes.push(p);
    }
  }
  const edges = [], map = new Map();
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const a = nodeAt.get(`${r},${c}`);
      if (c + 1 < cols && Math.random() < 0.58) {
        _graphEdge(edges, map, null, a, nodeAt.get(`${r},${c + 1}`));
      }
      if (r + 1 < rows && Math.random() < 0.58) {
        _graphEdge(edges, map, null, a, nodeAt.get(`${r + 1},${c}`));
      }
    }
  }
  const adj = new Map();
  edges.forEach((e, i) => {
    for (const key of [e.ka, e.kb]) {
      const list = adj.get(key) || [];
      list.push(i);
      adj.set(key, list);
    }
  });
  return { edges, adj, nodes };
}

function _pickLight(graph, avoid) {
  if (!graph || !graph.edges.length) return null;
  let fallback = null, bestD = -1;
  for (let tries = 0; tries < 32; tries++) {
    const e = graph.edges[Math.floor(Math.random() * graph.edges.length)];
    const flip = Math.random() < 0.5;
    const fromKey = flip ? e.kb : e.ka;
    const from = e.ka === fromKey ? e.a : e.b;
    const cand = {
      edge: e, fromKey, toKey: flip ? e.ka : e.kb,
      pos: 0, speed: 15 + Math.random() * 30, wait: Math.random() * 2,
      trail: [], state: "moving", fade: 1,
    };
    if (!avoid) return cand;
    const d = Math.hypot(from[0] - avoid.x, from[1] - avoid.y);
    if (d >= (avoid.min || 0)) return cand;
    if (d > bestD) { bestD = d; fallback = cand; }
  }
  return fallback;
}

function _advanceLight(light, graph, h, dt) {
  if (!light) return;
  if (light.state === "waiting") {
    light.wait -= dt;
    if (light.wait <= 0) {
      const fresh = _pickLight(graph, light.avoid);
      if (fresh) {
        Object.assign(light, fresh);
        light.wait = 0;
        light.fade = 0;
        light.trail = [];
      }
    }
    return;
  }
  if (light.wait > 0) { light.wait -= dt; return; }
  light.pos += light.speed * dt;
  light.fade = Math.min(1, (light.fade ?? 1) + dt / 0.35);
  for (let guard = 0; guard < 24; guard++) {
    const e = light.edge, vertex = light.toKey;
    const vy = e.ka === vertex ? e.a[1] : e.b[1];
    const pool = (graph.adj.get(vertex) || [])
      .filter(i => graph.edges[i] !== e);
    const dead = !pool.length;
    const remaining = e.len - light.pos;
    if (dead) {
      if (remaining > 0) {
        // Fade exactly over the last stretch so the light is already gone
        // when it reaches the dead end — no visible pop at the endpoint.
        const fadeDist = Math.max(1, light.speed * 0.55);
        light.fade = Math.min(light.fade, remaining / fadeDist);
      } else {
        light.pos = e.len;
        light.fade = 0;
        light.state = "waiting";
        light.wait = 0.25 + Math.random() * 0.75;
        light.trail = [];
        const end = e.ka === light.toKey ? e.a : e.b;
        light.avoid = {
          x: end[0], y: end[1],
          min: Math.max(140, Math.min(280, h * 0.35)),
        };
      }
      return;
    }
    if (remaining > 1e-6) return;
    const ne = graph.edges[pool[Math.floor(Math.random() * pool.length)]];
    const vxp = e.ka === vertex ? e.a[0] : e.b[0];
    if (Array.isArray(light.trail)) {
      light.trail.push([vxp, vy]);
      if (light.trail.length > 140) light.trail.shift();
    }
    light.pos -= e.len;
    light.edge = ne;
    light.fromKey = vertex;
    light.toKey = ne.ka === vertex ? ne.kb : ne.ka;
  }
}

function floatShape(kind) {
  const V = [], E = [], F = [];
  const add = (x, y, z) => { V.push([x, y, z]); return V.length - 1; };
  const edge = (a, b) => E.push([a, b]);
  const loop = (arr) => arr.forEach((a, i) => edge(a, arr[(i + 1) % arr.length]));
  if (kind === "box") {
    const v = [
      [-0.85, -0.85, -0.85], [0.85, -0.85, -0.85],
      [0.85, 0.85, -0.85], [-0.85, 0.85, -0.85],
      [-0.85, -0.85, 0.85], [0.85, -0.85, 0.85],
      [0.85, 0.85, 0.85], [-0.85, 0.85, 0.85],
    ].map(([x, y, z]) => add(x, y, z));
    loop([v[0], v[1], v[2], v[3]]);
    loop([v[4], v[5], v[6], v[7]]);
    for (let i = 0; i < 4; i++) edge(v[i], v[i + 4]);
    F.push([v[0], v[1], v[2], v[3]], [v[4], v[5], v[6], v[7]],
      [v[0], v[1], v[5], v[4]], [v[1], v[2], v[6], v[5]],
      [v[2], v[3], v[7], v[6]], [v[3], v[0], v[4], v[7]]);
  } else if (kind === "pyramid") {
    const base = [[-0.9, 0.7, -0.9], [0.9, 0.7, -0.9],
      [0.9, 0.7, 0.9], [-0.9, 0.7, 0.9]].map(([x, y, z]) => add(x, y, z));
    const apex = add(0, -1.2, 0);
    loop(base);
    for (const b of base) edge(b, apex);
    F.push(base.slice().reverse(), ...base.map((b, i) => [b, base[(i + 1) % 4], apex]));
  } else if (kind === "tetra") {
    const v = [[0.9, 0.9, 0.9], [-0.9, -0.9, 0.9],
      [-0.9, 0.9, -0.9], [0.9, -0.9, -0.9]].map(([x, y, z]) => add(x, y, z));
    for (let i = 0; i < 4; i++) for (let j = i + 1; j < 4; j++) edge(v[i], v[j]);
    F.push([v[0], v[1], v[2]], [v[0], v[1], v[3]],
      [v[0], v[2], v[3]], [v[1], v[2], v[3]]);
  } else if (kind === "octa") {
    const v = [[0.95, 0, 0], [-0.95, 0, 0], [0, 0.95, 0],
      [0, -0.95, 0], [0, 0, 0.95], [0, 0, -0.95]].map(([x, y, z]) => add(x, y, z));
    for (let i = 0; i < 6; i++) for (let j = i + 1; j < 6; j++) {
      if ((i >> 1) === (j >> 1)) continue;
      edge(v[i], v[j]);
    }
    F.push([v[0], v[2], v[4]], [v[0], v[2], v[5]], [v[0], v[3], v[4]],
      [v[0], v[3], v[5]], [v[1], v[2], v[4]], [v[1], v[2], v[5]],
      [v[1], v[3], v[4]], [v[1], v[3], v[5]]);
  } else if (kind === "sphere") {
    const rows = 6, cols = 9, grid = [];
    for (let i = 0; i <= rows; i++) {
      const lat = -Math.PI / 2 + Math.PI * i / rows;
      grid[i] = [];
      for (let j = 0; j < cols; j++) {
        const lon = 2 * Math.PI * j / cols;
        grid[i][j] = add(Math.cos(lat) * Math.cos(lon),
          Math.sin(lat), Math.cos(lat) * Math.sin(lon));
      }
    }
    for (let i = 0; i <= rows; i++) loop(grid[i]);
    for (let i = 0; i < rows; i++) for (let j = 0; j < cols; j++) {
      edge(grid[i][j], grid[i + 1][j]);
    }
  } else if (kind === "torus") {
    const rows = 8, cols = 10, grid = [];
    for (let i = 0; i < rows; i++) {
      const u = 2 * Math.PI * i / rows;
      grid[i] = [];
      for (let j = 0; j < cols; j++) {
        const v = 2 * Math.PI * j / cols;
        const rr = 1 + 0.38 * Math.cos(v);
        grid[i][j] = add(rr * Math.cos(u), 0.38 * Math.sin(v), rr * Math.sin(u));
      }
    }
    for (let i = 0; i < rows; i++) loop(grid[i]);
    for (let i = 0; i < rows; i++) for (let j = 0; j < cols; j++) {
      edge(grid[i][j], grid[(i + 1) % rows][j]);
    }
  } else if (kind === "cylinder") {
    const n = 12, top = [], bot = [];
    for (let j = 0; j < n; j++) {
      const a = 2 * Math.PI * j / n;
      top.push(add(0.8 * Math.cos(a), -0.9, 0.8 * Math.sin(a)));
      bot.push(add(0.8 * Math.cos(a), 0.9, 0.8 * Math.sin(a)));
    }
    loop(top); loop(bot);
    for (let j = 0; j < n; j++) {
      edge(top[j], bot[j]);
      F.push([top[j], top[(j + 1) % n], bot[(j + 1) % n], bot[j]]);
    }
    F.push(top.slice(), bot.slice().reverse());
  } else {
    const n = 12, base = [];
    for (let j = 0; j < n; j++) {
      const a = 2 * Math.PI * j / n;
      base.push(add(0.85 * Math.cos(a), 0.85, 0.85 * Math.sin(a)));
    }
    const apex = add(0, -1.2, 0);
    loop(base);
    for (let j = 0; j < n; j++) {
      edge(base[j], apex);
      F.push([base[j], base[(j + 1) % n], apex]);
    }
    F.push(base.slice().reverse());
  }
  return { v: V, e: E, f: F };
}

function updateMeshCells(cells, tt, t, dt, max = 25) {
  const active = [];
  for (const c of cells) {
    const s = Math.sin(tt * c.sp + c.ph);
    const inten = (s - c.thr) / (1 - c.thr);
    if (inten > 0) active.push([inten, c]);
  }
  active.sort((a, b) => b[0] - a[0]);
  let chosen = 0;
  for (const c of cells) {
    if (c.target === 1) {
      if (t >= c.until) c.target = 0;
      else chosen++;
    }
  }
  for (const [, c] of active) {
    if (chosen >= max) break;
    if (c.target === 1 || c.level > 0.01) continue;
    c.target = 1;
    c.until = t + 8000 + Math.random() * 9000;
    chosen++;
  }
  const ease = 1 - Math.exp(-dt / 9000);
  for (const c of cells) c.level += (c.target - c.level) * ease;
}

function startParticleBackdrop(mode) {
  const cv = document.getElementById("bg-waves");
  if (!cv) return 0;
  const ctx = cv.getContext("2d", { alpha: true, desynchronized: true });
  if (!ctx) return 0;
  cv._wavesStarted = true;
  const root = document.documentElement;
  let W = 0, H = 0, ratio = 1, raf = 0, last = 0;
  let colorA = "#7aa2ff", colorB = "#7aa2ff", lastTheme = null, frameNo = 0;
  let fx = { glow: 1, sat: 1, alpha: 1 };
  let parts = [];
  let hexes = [];
  let floaters = [];
  let falls = [];
  let graph = null, lights = [];
  const num = (v, d) => {
    const f = parseFloat(v);
    return Number.isFinite(f) ? Math.min(2.5, Math.max(0, f)) : d;
  };
  const readLook = () => {
    const cs = getComputedStyle(root);
    fx = {
      glow: num(cs.getPropertyValue("--ribbon-glow"), 1),
      sat: num(cs.getPropertyValue("--ribbon-sat"), 1),
      alpha: num(cs.getPropertyValue("--ribbon-alpha"), 1),
    };
    colorA = vividColor(cs.getPropertyValue("--ribbon").trim() || "#7aa2ff", fx.sat);
    colorB = vividColor(cs.getPropertyValue("--accent").trim() || colorA, fx.sat);
  };
  readLook();
  const rgba = (color, a) => {
    const m = /^\s*#([0-9a-fA-F]{6})\s*$/.exec(color || "");
    if (m) {
      const n = parseInt(m[1], 16);
      return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
    }
    const r = /^rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/.exec(color || "");
    if (r) return `rgba(${r[1]},${r[2]},${r[3]},${a})`;
    return `rgba(122,162,255,${a})`;
  };
  const resize = () => {
    const r = cv.getBoundingClientRect();
    ratio = Math.min(window.devicePixelRatio || 1, 1.25);
    W = cv.width = Math.max(1, Math.round(r.width * ratio));
    H = cv.height = Math.max(1, Math.round(r.height * ratio));
    const w = W / ratio, h = H / ratio;
    if (mode === "starfield") {
      const n = Math.max(60, Math.min(220, Math.round(w * h / 14000)));
      parts = Array.from({ length: n }, () => {
        const ang = Math.random() * Math.PI * 2;
        const sp = 0.06 + Math.random() * 0.16;
        return {
          x: Math.random() * w, y: Math.random() * h,
          r: 0.5 + Math.random() * 1.2,
          vx: Math.cos(ang) * sp, vy: Math.sin(ang) * sp,
          tw: 0.5 + Math.random() * 2, ph: Math.random() * Math.PI * 2,
        };
      });
    } else if (mode === "network") {
      // floating vector points; each connects to its 5 nearest neighbours
      const n = Math.max(30, Math.min(64, Math.round(w * h / 28000)));
      parts = Array.from({ length: n }, () => ({
        x: Math.random() * w, y: Math.random() * h,
        r: 1.2 + Math.random() * 1.4,
        vx: (Math.random() - 0.5) * 0.10,
        vy: (Math.random() - 0.5) * 0.10,
        ph: Math.random() * Math.PI * 2,
      }));
    } else if (mode === "dotmatrix") {
      const step = Math.max(18, Math.min(30, Math.round(Math.min(w, h) / 38)));
      parts = [];
      for (let y = step / 2; y < h; y += step) {
        for (let x = step / 2; x < w; x += step) {
          parts.push({
            x, y, base: 1.1 + Math.random() * 0.8,
            ph: Math.random() * Math.PI * 2,
            sp: 0.22 + Math.random() * 0.55,
            thr: 0.48 + Math.random() * 0.32,
          });
        }
      }
      falls = [];
      for (let x = step / 2; x < w; x += step) {
        falls.push({
          x, y: Math.random() * h,
          speed: 0.7 + Math.random() * 1.1,
          wait: Math.floor(Math.random() * 120),
          len: 4 + Math.floor(Math.random() * 5),
        });
      }
    } else if (mode === "voronoi" || mode === "circuit") {
      graph = mode === "voronoi" ? buildVoronoiGraph(w, h) : buildCircuitGraph(w, h);
      lights = Array.from({ length: mode === "circuit" ? 28 : 24 },
        () => _pickLight(graph)).filter(Boolean);
    } else if (mode === "hexmesh") {
      const R = Math.max(20, Math.min(34, Math.round(Math.min(w, h) / 28)));
      const dx = Math.sqrt(3) * R, dy = 1.5 * R;
      hexes = [];
      for (let row = 0, y = -R; y < h + R; row++, y += dy) {
        const off = (row % 2) ? dx / 2 : 0;
        for (let x = -dx; x < w + dx; x += dx) {
          const cx = x + off;
          const pts = [];
          for (let k = 0; k < 6; k++) {
            const ang = Math.PI / 180 * (60 * k - 30);
            pts.push([cx + R * Math.cos(ang), y + R * Math.sin(ang)]);
          }
          hexes.push({
            cx, cy: y, pts,
            ph: Math.random() * Math.PI * 2,
            sp: 0.03 + Math.random() * 0.05,
            thr: 0.45 + Math.random() * 0.30,
            level: 0, target: 0, until: 0,
          });
        }
      }
    } else if (mode === "floatinghex") {
      const n = Math.max(14, Math.min(26, Math.round(w * h / 65000)));
      const kinds = ["box", "pyramid", "tetra", "octa",
        "sphere", "torus", "cylinder", "cone"];
      floaters = Array.from({ length: n }, () => {
        const kind = kinds[Math.floor(Math.random() * kinds.length)];
        return {
          x: Math.random() * w, y: Math.random() * h,
          R: 18 + Math.random() * 44,
          vx: (Math.random() - 0.5) * 10,
          vy: (Math.random() - 0.5) * 10,
          rx: Math.random() * Math.PI * 2,
          ry: Math.random() * Math.PI * 2,
          rz: Math.random() * Math.PI * 2,
          vrx: (Math.random() - 0.5) * 0.16,
          vry: (Math.random() - 0.5) * 0.16,
          vrz: (Math.random() - 0.5) * 0.12,
          ph: Math.random() * Math.PI * 2,
          sp: 0.12 + Math.random() * 0.18,
          off: 0.06 + Math.random() * 0.06,
          offAng: Math.random() * Math.PI * 2,
          alt: Math.random() < 0.35,
          geo: floatShape(kind),
        };
      });
    }
  };
  resize();
  window.addEventListener("resize", resize);
  const draw = (t) => {
    if (root.getAttribute("data-theme") !== lastTheme || ++frameNo % 15 === 0) {
      lastTheme = root.getAttribute("data-theme");
      readLook();
    }
    const alphaMult = fx.alpha <= 1 ? fx.alpha : 1 + (fx.alpha - 1) * 10;
    const glowBoost = fx.glow === 0 ? 1 : 0.75 + 0.25 * fx.glow;
    const glowScale = fx.glow > 1 ? 1 + (fx.glow - 1) * 0.35 : 1;
    const w = W / ratio, h = H / ratio;
    ctx.clearRect(0, 0, W, H);
    ctx.save();
    ctx.scale(ratio, ratio);
    if (mode === "voronoi" || mode === "circuit") {
      if (graph) {
        const dt = Math.min(0.12, (t - (draw._lightPrev || t)) / 1000);
        draw._lightPrev = t;
        ctx.lineWidth = 1;
        ctx.strokeStyle = rgba(colorA,
          Math.min(1, 0.085 * alphaMult * glowBoost));
        ctx.beginPath();
        for (const e of graph.edges) {
          ctx.moveTo(e.a[0], e.a[1]);
          ctx.lineTo(e.b[0], e.b[1]);
        }
        ctx.stroke();
        for (const light of lights) {
          _advanceLight(light, graph, h, dt);
          if (!light || light.state === "waiting") continue;
          const fade = light.fade ?? 1;
          const e = light.edge;
          const f = Math.min(1, light.pos / (e.len || 1));
          // pos is measured from fromKey, not always from edge.a. Ignoring
          // that made flipped edges run backwards and blink at junctions.
          const from = e.ka === light.fromKey ? e.a : e.b;
          const to = e.ka === light.fromKey ? e.b : e.a;
          const hx = from[0] + (to[0] - from[0]) * f;
          const hy = from[1] + (to[1] - from[1]) * f;
          light.trail.push([hx, hy]);
          if (light.trail.length > 140) light.trail.shift();
          for (let i = 1; i < light.trail.length; i++) {
            const a = light.trail[i - 1], b = light.trail[i];
            // Never bridge a respawn or a multi-edge catch-up jump.
            if (Math.hypot(b[0] - a[0], b[1] - a[1]) > 36) continue;
            const g = i / light.trail.length;
            ctx.strokeStyle = rgba(colorB,
              Math.min(1, g * g * 0.55 * fade * alphaMult * glowBoost));
            ctx.lineWidth = (0.6 + g * 1.4) * glowScale;
            ctx.beginPath();
            ctx.moveTo(a[0], a[1]);
            ctx.lineTo(b[0], b[1]);
            ctx.stroke();
          }
          ctx.fillStyle = rgba(colorB,
            Math.min(1, 0.9 * fade * alphaMult * glowBoost));
          ctx.beginPath();
          ctx.arc(hx, hy, 1.4 * glowScale, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    } else if (mode === "dotmatrix") {
      const tt = t / 1000;
      for (const p of parts) {
        const s = Math.sin(tt * p.sp + p.ph);
        const inten = Math.max(0, (s - p.thr) / (1 - p.thr));
        const r = p.base * (1 + inten * 0.9);
        ctx.fillStyle = rgba(inten > 0.2 ? colorB : colorA,
          Math.min(1, (0.10 + inten * 0.34) * alphaMult * glowBoost));
        ctx.beginPath();
        ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
        ctx.fill();
      }
      for (const f of falls) {
        if (f.wait > 0) { f.wait--; continue; }
        f.y += f.speed;
        if (f.y > h + 40) {
          f.y = -20;
          f.wait = Math.floor(Math.random() * 120);
          f.speed = 0.7 + Math.random() * 1.1;
        }
        for (let k = 0; k < f.len; k++) {
          const yy = f.y - k * 6;
          if (yy < 0 || yy > h) continue;
          const a = (1 - k / f.len) * 0.24;
          ctx.fillStyle = rgba(k === 0 ? colorB : colorA,
            Math.min(1, a * alphaMult * glowBoost));
          ctx.fillRect(f.x, yy, 1.6, 4);
        }
      }
    } else if (mode === "floatinghex") {
      const tt = t / 1000;
      const dt = Math.min(0.12, (t - (draw._floatPrev || t)) / 1000);
      draw._floatPrev = t;
      for (const f of floaters) {
        f.x += f.vx * dt;
        f.y += f.vy * dt;
        f.rx += f.vrx * dt;
        f.ry += f.vry * dt;
        f.rz += f.vrz * dt;
        if (f.x < -f.R) f.x = w + f.R;
        if (f.x > w + f.R) f.x = -f.R;
        if (f.y < -f.R) f.y = h + f.R;
        if (f.y > h + f.R) f.y = -f.R;
        const breath = 0.5 + 0.5 * Math.sin(tt * f.sp + f.ph);
        const e = breath * breath * (3 - 2 * breath);
        const scale = f.R * (1 + e * 0.06);
        const ox = Math.cos(f.offAng) * f.R * f.off;
        const oy = Math.sin(f.offAng) * f.R * f.off;
        const cx = Math.cos(f.rx), sx = Math.sin(f.rx);
        const cy = Math.cos(f.ry), sy = Math.sin(f.ry);
        const cz = Math.cos(f.rz), sz = Math.sin(f.rz);
        const pts = [], zs = [];
        for (const [vx0, vy0, vz0] of f.geo.v) {
          const x1 = vx0 * cy + vz0 * sy;
          const z1 = -vx0 * sy + vz0 * cy;
          const y2 = vy0 * cx - z1 * sx;
          const z2 = vy0 * sx + z1 * cx;
          const x3 = x1 * cz - y2 * sz;
          const y3 = x1 * sz + y2 * cz;
          const persp = 1 / (1 - z2 * 0.18);
          pts.push([f.x + x3 * scale * persp, f.y + y3 * scale * persp]);
          zs.push(z2);
        }
        const trace = (idx, offX = 0, offY = 0) => {
          ctx.beginPath();
          idx.forEach((i, k) => {
            const [px, py] = pts[i];
            if (k) ctx.lineTo(px + offX, py + offY);
            else ctx.moveTo(px + offX, py + offY);
          });
          ctx.closePath();
        };
        ctx.strokeStyle = rgba(f.alt ? colorB : colorA,
          Math.min(1, e * 0.06 * alphaMult * glowBoost));
        ctx.lineWidth = 0.7 * glowScale;
        ctx.beginPath();
        for (const [a, b] of f.geo.e) {
          ctx.moveTo(pts[a][0] + ox, pts[a][1] + oy);
          ctx.lineTo(pts[b][0] + ox, pts[b][1] + oy);
        }
        ctx.stroke();
        ctx.strokeStyle = rgba(f.alt ? colorB : colorA,
          Math.min(1, (0.10 + e * 0.11) * alphaMult * glowBoost));
        ctx.lineWidth = 0.9 * glowScale;
        ctx.beginPath();
        for (const [a, b] of f.geo.e) {
          ctx.moveTo(pts[a][0], pts[a][1]);
          ctx.lineTo(pts[b][0], pts[b][1]);
        }
        ctx.stroke();
      }
    } else if (mode === "hexmesh") {
      const tt = t / 1000;
      ctx.beginPath();
      for (const hx of hexes) {
        for (let k = 0; k < 6; k++) {
          const [vx, vy] = hx.pts[k];
          if (k === 0) ctx.moveTo(vx, vy); else ctx.lineTo(vx, vy);
        }
        ctx.closePath();
      }
      ctx.strokeStyle = rgba(colorA,
        Math.min(1, 0.10 * alphaMult * glowBoost));
      ctx.lineWidth = 0.8 * glowScale;
      ctx.stroke();
      const dt = Math.min(120, t - (draw._meshPrev || t));
      draw._meshPrev = t;
      updateMeshCells(hexes, tt, t, dt);
      ctx.fillStyle = rgba(colorB, 1);
      for (const hx of hexes) {
        if (hx.level <= 0.005) continue;
        const e = hx.level * hx.level * (3 - 2 * hx.level);
        ctx.globalAlpha = Math.min(1, e * 0.55 * alphaMult * glowBoost);
        ctx.beginPath();
        for (let k = 0; k < 6; k++) {
          const [vx, vy] = hx.pts[k];
          if (k === 0) ctx.moveTo(vx, vy); else ctx.lineTo(vx, vy);
        }
        ctx.closePath();
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    } else if (mode === "topography") {
      // Nested slowly-warping contour rings: cheap to draw, reads like a
      // topographic map, and stays subtle behind content.
      const tt = t / 1000;
      const rings = Math.max(10, Math.min(18, Math.round(h / 55)));
      const cx = w * 0.34, cy = h * 0.52;
      ctx.lineWidth = 0.8 * (fx.glow > 1 ? 1 + (fx.glow - 1) * 0.35 : 1);
      for (let k = 0; k < rings; k++) {
        const baseR = 34 + k * (Math.min(w, h) * 0.045);
        const wob = 10 + (k % 3) * 4;
        ctx.beginPath();
        for (let a = 0; a <= Math.PI * 2 + 0.06; a += 0.06) {
          const r = baseR
            + Math.sin(a * 3 + tt * 0.18 + k * 0.55) * wob
            + Math.sin(a * 5 - tt * 0.13 + k * 0.9) * (wob * 0.55);
          const x = cx + Math.cos(a) * r * 1.7;
          const y = cy + Math.sin(a) * r;
          if (a === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = rgba(k % 4 === 0 ? colorB : colorA,
          Math.min(1, (0.10 + (k % 3) * 0.025) * alphaMult * glowBoost));
        ctx.stroke();
      }
    } else if (mode === "network") {
      const tt = t / 1000;
      for (const p of parts) {
        p.x += p.vx + Math.sin(tt * 0.5 + p.ph) * 0.008;
        p.y += p.vy + Math.cos(tt * 0.45 + p.ph) * 0.008;
        if (p.x < 0) { p.x = 0; p.vx = Math.abs(p.vx); }
        if (p.x > w) { p.x = w; p.vx = -Math.abs(p.vx); }
        if (p.y < 0) { p.y = 0; p.vy = Math.abs(p.vy); }
        if (p.y > h) { p.y = h; p.vy = -Math.abs(p.vy); }
      }
      const maxD = Math.max(120, Math.min(w, h) * 0.26);
      ctx.lineWidth = 1;
      for (let i = 0; i < parts.length; i++) {
        const a = parts[i], near = [];
        for (let j = i + 1; j < parts.length; j++) {
          const b = parts[j];
          const d = Math.hypot(a.x - b.x, a.y - b.y);
          if (d < maxD) near.push([d, b]);
        }
        near.sort((x, y) => x[0] - y[0]);
        for (const [d, b] of near.slice(0, 5)) {
          ctx.strokeStyle = rgba(colorB,
            Math.min(1, (1 - d / maxD) * 0.24 * alphaMult * glowBoost));
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.lineTo(b.x, b.y);
          ctx.stroke();
        }
      }
      for (const p of parts) {
        ctx.fillStyle = rgba(colorA, Math.min(1, 0.78 * alphaMult * glowBoost));
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = rgba(colorB, Math.min(1, 0.50 * alphaMult * glowBoost));
        ctx.lineWidth = 0.8 * (fx.glow > 1 ? 1 + (fx.glow - 1) * 0.35 : 1);
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r + 2.4, 0, Math.PI * 2);
        ctx.stroke();
      }
    } else {
      const tt = t / 1000;
      for (const p of parts) {
        p.x += p.vx + Math.sin(tt * 0.7 + p.ph) * 0.015;
        p.y += p.vy + Math.cos(tt * 0.6 + p.ph) * 0.015;
        if (p.x < -4) p.x = w + 4; if (p.x > w + 4) p.x = -4;
        if (p.y < -4) p.y = h + 4; if (p.y > h + 4) p.y = -4;
        const a = 0.25 + 0.45 * (0.5 + 0.5 * Math.sin(tt * p.tw + p.ph));
        ctx.fillStyle = rgba(colorA, Math.min(1, a * alphaMult * glowBoost));
        ctx.beginPath();
        ctx.arc(p.x, p.y,
          p.r * (fx.glow > 1 ? 1 + (fx.glow - 1) * 0.2 : 1),
          0, Math.PI * 2);
        ctx.fill();
      }
    }
    ctx.restore();
  };
  const minInterval = 1000 / 30;
  const frame = (t) => {
    if (!cv._wavesStarted) { raf = 0; return; }
    raf = requestAnimationFrame(frame);
    if (t - last < minInterval) return;
    last = t;
    draw(t);
  };
  cv._wavesStop = () => {
    cv._wavesStarted = false;
    cancelAnimationFrame(raf);
    raf = 0;
    window.removeEventListener("resize", resize);
  };
  raf = requestAnimationFrame(frame);
  return raf;
}

function applyRibbons() {
  paintRibbonMode();
  const mode = currentRibbonMode();
  const cv = document.getElementById("bg-waves");
  stopBackground();
  if (!cv) return;
  if (mode === "none") { cv.style.display = "none"; return; }
  cv.style.display = "";
  if (mode === "starfield" || mode === "network" || mode === "topography" ||
      mode === "dotmatrix" || mode === "hexmesh" ||
      mode === "floatinghex" || mode === "voronoi" || mode === "circuit") {
    bgWavesRAF = startParticleBackdrop(mode);
    return;
  }
  bgWavesRAF = startWaveRenderer("bg-waves", 0.55, false);
}

/* Morph the live SVG toward the freshly rendered string instead of
   innerHTML-swapping: reuses existing nodes (so CSS animations keep
   running and nodes never blink), updates attributes in place, adds
   new / removes gone elements. Keyed by data-flow-id for nodes, by
   index for edges/packets (edges have data-packet, GPU rings by path). */
function flowMorphSvg(canvas, svgStr) {
  const tmp = document.createElement("div");
  tmp.innerHTML = svgStr;
  const freshSvg = tmp.firstElementChild;
  if (!freshSvg) return;
  // "Waiting for traffic…" placeholder: hide once the graph exists
  const empty = canvas.querySelector(".flow-empty");
  if (empty) empty.style.display = "none";
  let live = canvas.querySelector("svg.flow-svg");
  if (!live) { canvas.appendChild(freshSvg); return; }
  // defs: replace wholesale (cheap, no animation state)
  const liveDefs = live.querySelector("defs");
  const freshDefs = freshSvg.querySelector("defs");
  if (liveDefs && freshDefs && liveDefs.innerHTML !== freshDefs.innerHTML) liveDefs.innerHTML = freshDefs.innerHTML;
  const liveVp = live.querySelector("#flow-viewport");
  const freshVp = freshSvg.querySelector("#flow-viewport");
  if (!liveVp || !freshVp) return;
  // keyed diff of the viewport's children (nodes, edges, packets)
  const freshKids = [...freshVp.children];
  const liveById = new Map();
  for (const k of [...liveVp.children]) {
    const key = k.getAttribute("data-flow-id") || k.getAttribute("data-packet")
      || (k.tagName === "line" ? `edge:${k.getAttribute("x1")},${k.getAttribute("y1")},${k.getAttribute("x2")},${k.getAttribute("y2")}` : null)
      || `idx:${[...liveVp.children].indexOf(k)}`;
    if (!liveById.has(key)) liveById.set(key, k);
  }
  const used = new Set();
  for (const fk of freshKids) {
    const key = fk.getAttribute("data-flow-id") || fk.getAttribute("data-packet")
      || (fk.tagName === "line" ? `edge:${fk.getAttribute("x1")},${fk.getAttribute("y1")},${fk.getAttribute("x2")},${fk.getAttribute("y2")}` : `idx:${freshKids.indexOf(fk)}`);
    let target = liveById.get(key);
    if (!target || target.tagName !== fk.tagName) {
      // for stateless elements reuse an orphan of the SAME kind only —
      // never let a comet steal a flow-edge (or vice versa), that halves
      // lines/glows when keys churn.
      if (fk.classList.contains("flow-chain-comet")) {
        target = [...liveVp.querySelectorAll("line.flow-chain-comet")].find(l => !l.dataset.used);
      } else if (fk.classList.contains("flow-chain-path")) {
        target = [...liveVp.querySelectorAll(".flow-chain-path")].find(l => !l.dataset.used);
      } else if (fk.tagName === "line") {
        target = [...liveVp.querySelectorAll("line.flow-edge")].find(l => !l.dataset.used);
      } else if (fk.classList.contains("flow-packet")) {
        target = [...liveVp.querySelectorAll("circle.flow-packet")].find(l => !l.dataset.used);
      }
    }
    if (target && target.tagName === fk.tagName) {
      target.dataset.used = "1";
      // copy attributes except style (drag persists via attr anyway) and
      // data-prog (comet live progress must survive re-renders).
      // For live comets also skip geometry (x1/y1/x2/y2/opacity): the RAF
      // positions them every frame, and re-copying the fresh 0,0/opacity-0
      // values on every render makes them flicker/disappear.
      const isLiveComet = target.classList.contains("flow-chain-comet");
      for (const a of fk.attributes) {
        if (a.name === "style" || a.name === "data-prog") continue;
        if (isLiveComet && (a.name === "x1" || a.name === "y1" || a.name === "x2" || a.name === "y2" || a.name === "opacity")) continue;
        if (target.getAttribute(a.name) !== a.value) target.setAttribute(a.name, a.value);
      }
      // carry progress over from the fresh render's perspective
      if (fk.dataset.prog !== undefined && target.dataset.prog === undefined) target.dataset.prog = fk.dataset.prog;
      // inner content (texts, icons)
      if (target.innerHTML !== fk.innerHTML) target.innerHTML = fk.innerHTML;
      if (target.parentNode !== liveVp) liveVp.appendChild(target);
    } else {
      liveVp.appendChild(fk);   // brand new node — entrance animation plays
    }
    if (target) target.dataset.used = "1";
  }
  // remove elements that disappeared — including comets whose leg
  // measurer is gone (otherwise they linger at stale/0,0 coords)
  for (const [key, el] of liveById) {
    if (el.classList.contains("flow-packet")) continue;
    if (el.classList.contains("flow-chain-comet")) {
      const legStillThere = liveVp.querySelector('[data-flow-id="' + (el.dataset.legId || "").replace(/"/g, '\\"') + '"]');
      if (!legStillThere) { el.remove(); continue; }
    }
    if (!el.dataset.used && el.parentNode === liveVp) el.remove();
    delete el.dataset.used;
  }
}

function renderFlowDiagram() {
  const canvas = $("#flow-canvas");
  if (!canvas) return;
  // DEBUG: force all legs/edges active for testing comets without traffic
  const forceAllActive = localStorage.getItem("flow-debug-all-active") === "1";
  // (visualizer ribbon loop retired: the transparent wrap shows the single
  // global #bg-waves loop instead — see style.css)
  // background tabs / hidden visualizer: don't draw at all — a flood of
  // WS events (sched lines fire thousands of times during a load) used
  // to trigger full innerHTML rebuilds per event in every open tab,
  // which is what piled up CPU/RAM on the peers' browsers
  if (document.hidden) return;
  if (!$("#tab-visualizer")?.classList.contains("active")) return;
  if (!flowMachines.length) {
    canvas.innerHTML = `<div class="flow-empty"><i class="fa-solid fa-diagram-project"></i><span>No machines configured</span></div>`;
    return;
  }
  const now = Date.now();
  const W = canvas.clientWidth || 900;
  const H0 = 520;
  // left-to-right: llama-swap (left) -> loaded models (center) -> machines (right)
  const nCenter = flowLoadedModels.length || 1;
  const nRight = flowMachines.length;
  const longestLoaded = Math.max(12, ...flowLoadedModels.map(m => m.length));
  const boxWCenter = Math.min(420, Math.max(110, longestLoaded * 6.8 + 28));
  const boxW = nRight > 6 ? 100 : 120;
  const leftX = 90;
  const rightX = W - 90;
  // dynamic height so all nodes fit without clipping — like n8n's fitView with padding
  const maxBoxH = Math.max(...flowMachines.map(m =>
    46 + ((m.detected || {}).gpu_names || []).length * 26 + (((m.detected || {}).ram_total_gb > 0) ? 26 : 0)));
  const needH = Math.max(nCenter * 44 + 80, nRight * (maxBoxH + 8) + 80, H0);
  const H = needH;
  const cx = W / 2, cy = H / 2;
  const gapCenter = nCenter > 1 ? 44 : 0;
  const gapRight = nRight > 1 ? maxBoxH + 8 : 0;
  let svg = `<svg viewBox="0 0 ${W} ${H}" class="flow-svg">
    <defs>
      <clipPath id="flow-icon-clip"><rect x="0" y="0" width="18" height="18" rx="4"/></clipPath>
      <linearGradient id="flow-edge-grad" x1="0%" y1="0%" x2="100%" y2="0%" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stop-color="var(--accent)" stop-opacity="0.35"/>
        <stop offset="50%" stop-color="var(--accent)" stop-opacity="1"/>
        <stop offset="100%" stop-color="var(--accent)" stop-opacity="0.35"/>
      </linearGradient>
      <radialGradient id="flow-core-grad">
        <stop offset="0%" stop-color="color-mix(in srgb, var(--accent) 35%, var(--raised))"/>
        <stop offset="100%" stop-color="var(--raised)"/>
      </linearGradient>
      <filter id="flow-glow" x="-60%" y="-60%" width="220%" height="220%">
        <feGaussianBlur stdDeviation="3" result="blur"/>
        <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
      </filter>
    </defs>
    <g id="flow-viewport" transform="translate(${flowViewport.x},${flowViewport.y}) scale(${flowViewport.scale})">`;
  // positions: left (llama-swap single), center (loaded models), right (machines)
  const centerPos = [];
  for (let i = 0; i < nCenter; i++) {
    const id = flowLoadedModels[i] || 'idle';
    const key = `model:${id}`;
    if (flowLayout[key]) { centerPos.push({ x: flowLayout[key].x, y: flowLayout[key].y }); }
    else { const y = cy - (nCenter - 1) * gapCenter / 2 + i * gapCenter; centerPos.push({ x: cx, y }); }
  }
  const rightPos = [];
  for (let i = 0; i < nRight; i++) {
    const key = `machine:${flowMachines[i].name}`;
    if (flowLayout[key]) rightPos.push({ x: flowLayout[key].x, y: flowLayout[key].y });
    else { const y = cy - (nRight - 1) * gapRight / 2 + i * gapRight; rightPos.push({ x: rightX, y }); }
  }
  // left single may also be dragged
  let leftPos = { x: leftX, y: cy };
  if (flowLayout['swap']) leftPos = { x: flowLayout['swap'].x, y: flowLayout['swap'].y };
  // edges: drawn for any LOADED model whose servers have recent GPU
  // activity — during load, sched events light GPUs before any upstream
  // chunk streams, so gating on "streaming" alone would leave the GPU
  // lit but no edge (the original bug). Per-model so several co-served
  // models light independently.
  const serving = (label) => {
    if (!label) return false;
    if (forceAllActive) return true;   // debug: all lines active
    const ts = flowModelLastSeen[label] || 0;
    return (now - ts) < FLOW_SERVING_WINDOW;
  };
  // a model "has activity" if it's loaded AND one of ITS OWN servers'
  // GPU/RAM slots is recently lit AND that activity belongs to this
  // model (source-tagged). Unattributed entries (s=null, e.g. legacy
  // or unknown-model) still count for any loaded model on that server,
  // but entries owned by ANOTHER model never do — this is what stops
  // model B's edges lighting up while only model A is streaming.
  const hasActivity = (label) => {
    if (!label) return false;
    if (forceAllActive) return true;   // debug: glow all machines/nodes
    const servers = flowModelIdServers[label] || flowModelMachines[label] || [];
    return servers.some(srv => {
      const a = flowGpuActivity[srv] || {};
      return Object.entries(a).some(([k, v]) => {
        if (now - flowActTs(v) >= 1500) return false;
        const src = flowActSrc(v);
        return !src || flowSameModel(src, label);
      });
    });
  };
  // swap -> model rail: always while loaded
  const chainPolylines = [];  // per loaded model: {label, trunk, branches, modelRight}
  for (let i = 0; i < nCenter; i++) {
    const label = flowLoadedModels[i];
    if (!label) continue;
    const y = centerPos[i].y;
    svg += `<line class="flow-edge active" data-flow-id="edge-swap:${escHtml(label)}" x1="${leftPos.x + 34}" y1="${leftPos.y}" x2="${centerPos[i].x - boxWCenter/2}" y2="${y}"/>`;
  }
  // model -> machine rails: only while that machine has per-model activity.
  // The chain comet always exists while the model is loaded (minimum chain:
  // llama-swap -> model); active machine hops extend the chain live.
  for (let ci = 0; ci < nCenter; ci++) {
    const label = flowLoadedModels[ci];
    if (!label) continue;
    const cp = centerPos[ci];
    // DEBUG all-active = preview as if every GPU were streaming: draw a rail
    // from this model to EVERY machine, not just its assigned servers.
    // Normal mode keeps per-model servers so model B never lights model A's
    // machines.
    const servers = forceAllActive
      ? flowMachines.map(m => m.name)
      : (flowModelIdServers[label] || flowModelMachines[label] || []);
    // STAR topology: trunk (swap->model-left) + one branch per machine
    // (model-right->machine). Never daisy-chain machine endpoints together —
    // that built bogus vertical rails down the machine column with comets
    // flying machine-to-machine instead of along the visible edge lines.
    const trunk = [[leftPos.x + 34, leftPos.y], [cp.x - boxWCenter/2, cp.y]];
    const branches = [];  // [srv, [x, y]] — only fresh machines get comets
    for (const srv of servers) {
      const ri = flowMachines.findIndex(m => m.name === srv);
      if (ri === -1) continue;
      const rp = rightPos[ri];
      const active = flowGpuActivity[flowMachines[ri].name] || {};
      const fresh = forceAllActive || Object.entries(active).some(([k, v]) => {
        if (now - flowActTs(v) >= 1500) return false;
        const src = flowActSrc(v);
        return !src || flowSameModel(src, label);
      });
      console.debug("[flow-debug] machine hop:", label, srv, "fresh:", fresh);
      svg += `<line class="flow-edge${fresh ? " active" : ""}" data-flow-id="edge-machine:${escHtml(label)}:${escHtml(srv)}" data-packet="${escHtml(label)}" x1="${cp.x + boxWCenter/2}" y1="${cp.y}" x2="${rp.x - boxW/2}" y2="${rp.y}"/>`;
      if (forceAllActive || fresh) branches.push([srv, [rp.x - boxW/2, rp.y]]);
    }
    chainPolylines.push({label, trunk, branches, modelRight: [cp.x + boxWCenter/2, cp.y]});
  }
  // comets per leg: leg "trunk" = swap->model (always, while loaded);
  // one leg per fresh machine, each riding EXACTLY its visible edge line.
  // Leg ids are stable per machine (not positional) so comets never jump
  // rails when machines appear/disappear.
  for (const ch of chainPolylines) {
    const legs = [["trunk", ch.trunk[0], ch.trunk[1]]];
    for (const [srv, pt] of ch.branches) {
      legs.push([`m:${srv}`, ch.modelRight, pt]);
    }
    legs.forEach(([legKey, a, b]) => {
      const legId = `leg:${escHtml(ch.label)}:${escHtml(legKey)}`;
      svg += `<polyline class="flow-chain-path" points="${Math.round(a[0])},${Math.round(a[1])} ${Math.round(b[0])},${Math.round(b[1])}" data-flow-id="${legId}" fill="none"/>`;
      // 4 comets per leg at varying speeds so the flow feels organic
      const speeds = [0.42, 0.30, 0.36, 0.24];
      for (let k = 0; k < 4; k++) {
        svg += `<line class="flow-chain-comet" data-flow-id="comet:${legId}:${k}" data-slot="${k}" data-speed="${speeds[k]}" data-leg-id="${legId}" opacity="0" x1="0" y1="0" x2="0" y2="0"/>`;
      }
    });
  }
  // left: llama-swap (single)
  const coreActive = flowLoadedModels.some(l => hasActivity(l));
  svg += `<g class="flow-node flow-center ${coreActive ? "active" : ""}" data-flow-id="swap" transform="translate(${leftPos.x},${leftPos.y})">
    <circle r="34" class="flow-core-halo ${coreActive ? "active" : ""}"/>
    <circle r="46" class="flow-core-halo ${coreActive ? "active" : ""}" style="animation-delay:0.8s"/>
    <circle r="34" class="flow-node-ring" fill="url(#flow-core-grad)"/>
    <circle r="24" class="flow-core-inner"/>
    <text y="-2" text-anchor="middle" class="flow-node-label">llama</text>
    <text y="10" text-anchor="middle" class="flow-node-label">-swap</text>
  </g>`;
  // center: loaded models — hidden when idle (position remembered in flowLayout)
  for (let i = 0; i < nCenter; i++) {
    const label = flowLoadedModels[i];
    if (!label) continue;
    const isIdle = false;
    if (!isIdle) resolveModelIcon(label);
    const iconUrl = !isIdle ? (modelIconCache[label] || "") : "";
    const p = centerPos[i];
    const active = !isIdle && (serving(label) || hasActivity(label));
    svg += `<g class="flow-node ${active ? "active" : "loaded"}" data-flow-id="model:${escHtml(label)}" transform="translate(${p.x},${p.y})">
      <rect x="${-boxWCenter/2}" y="-20" width="${boxWCenter}" height="40" rx="10" class="flow-box-halo ${active ? "active" : ""}"/>
      <rect x="${-boxWCenter/2}" y="-20" width="${boxWCenter}" height="40" rx="10" class="flow-node-box"/>
      ${iconUrl ? `<image href="${escHtml(iconUrl)}" x="${-boxWCenter/2 + 6}" y="-11" width="18" height="18" clip-path="url(#flow-icon-clip)"/>` : ""}
      <text y="5" text-anchor="middle" class="flow-node-name" dx="${iconUrl ? "10" : "0"}">${escHtml(label)}</text>
    </g>`;
  }
  // machine nodes (right side) with GPU sub-nodes INSIDE each node box
  for (let i = 0; i < nRight; i++) {
    const m = flowMachines[i];
    const p = rightPos[i];
    const gpus = (m.detected || {}).gpu_names || [];
    const active = flowGpuActivity[m.name] || {};
    const nodeActive = forceAllActive || Object.values(active).some(v => now - flowActTs(v) < 1500);
    // box height grows with GPU count + RAM row
    const hasRam = (m.detected || {}).ram_total_gb > 0;
    const boxH = 46 + gpus.length * 26 + (hasRam ? 26 : 0);
    const topY = p.y - boxH / 2;
    svg += `<g class="flow-node ${nodeActive ? "active" : ""}" data-flow-id="machine:${escHtml(m.name)}" transform="translate(${p.x},${p.y})">
      <rect x="${-boxW / 2}" y="${-boxH / 2}" width="${boxW}" height="${boxH}" rx="12" class="flow-box-halo ${nodeActive ? "active" : ""}"/>
      <rect x="${-boxW / 2}" y="${-boxH / 2}" width="${boxW}" height="${boxH}" rx="12" class="flow-node-box"/>
      <text y="${-boxH / 2 + 16}" text-anchor="middle" class="flow-node-name">${escHtml(m.name)}</text>
      <text y="${-boxH / 2 + 30}" text-anchor="middle" class="flow-node-sub">${escHtml(m.ip)}</text>`;
    // GPU sub-nodes inside the box (no connecting lines — circles light up)
    gpus.forEach((g, gi) => {
      const gy = -boxH / 2 + 44 + gi * 26;
      const gActive = forceAllActive || now - flowActTs(active[gi]) < 1500;
      svg += `<g class="flow-gpu ${gActive ? "active" : ""}" transform="translate(${-boxW / 2 + 20},${gy})">
        <circle r="9" class="flow-gpu-ring"/>
        <text y="3" text-anchor="middle" class="flow-gpu-label">${gi}</text>
      </g>`;
      svg += `<text x="${-boxW / 2 + 34}" y="${gy + 3}" class="flow-gpu-name">${escHtml(g.split(" ").slice(-2).join(" "))}</text>`;
    });
    // RAM sub-node inside the box
    if (hasRam) {
      const ry = -boxH / 2 + 44 + gpus.length * 26;
      const ramActive = forceAllActive || now - flowActTs(active["RAM"]) < 1500;
      svg += `<g class="flow-gpu flow-ram ${ramActive ? "active" : ""}" transform="translate(${-boxW / 2 + 20},${ry})">
        <circle r="9" class="flow-gpu-ring"/>
        <text y="3" text-anchor="middle" class="flow-gpu-label">R</text>
      </g>`;
      svg += `<text x="${-boxW / 2 + 34}" y="${ry + 3}" class="flow-gpu-name">RAM ${(m.detected || {}).ram_total_gb}GB</text>`;
    }
    svg += `</g>`;
  }
  svg += `</g></svg>`;
  // skip identical rebuilds: the 500ms poll + RAF coalescing often produce
  // byte-identical SVGs; reassigning innerHTML destroys and recreates every
  // node (plus rebinds drag listeners + restarts CSS transitions), which is
  // the expensive part
  flowLastSvg = svg;
  window.__lastSvg = svg;   // debug hook
  window.__flowBuild = "star-3-4comets";  // bump on every visualizer fix; verifies browser runs latest
  if (!window.__flowBuildLogged) { window.__flowBuildLogged = true; console.info("[flow] build", window.__flowBuild); }
  flowMorphSvg(canvas, svg);
  // reconcile: every chain rail must own exactly 4 live comets. If the morph
  // dropped one (stale keys from an older build, orphan-steal, render race),
  // re-create it so no line is ever missing its comet set.
  try {
    const liveVp = canvas.querySelector("#flow-viewport");
    if (liveVp) {
      const speeds = ["0.42", "0.30", "0.36", "0.24"];
      for (const p of liveVp.querySelectorAll(".flow-chain-path")) {
        const legId = p.getAttribute("data-flow-id");
        if (!legId) continue;
        const have = liveVp.querySelectorAll(`line.flow-chain-comet[data-leg-id="${CSS.escape(legId)}"]`).length;
        for (let k = have; k < 4; k++) {
          const ln = document.createElementNS("http://www.w3.org/2000/svg", "line");
          ln.setAttribute("class", "flow-chain-comet");
          ln.setAttribute("data-flow-id", `comet:${legId}:${k}`);
          ln.setAttribute("data-slot", String(k));
          ln.setAttribute("data-speed", speeds[k % speeds.length]);
          ln.setAttribute("data-leg-id", legId);
          ln.setAttribute("opacity", "0");
          ln.setAttribute("x1", "0"); ln.setAttribute("y1", "0");
          ln.setAttribute("x2", "0"); ln.setAttribute("y2", "0");
          liveVp.appendChild(ln);
        }
        if (have > 4) console.debug("[flow] leg has extra comets:", legId, have);
      }
    }
  } catch (e) { console.debug("[flow] comet reconcile failed:", e); }
  startFlowComets();
    // draggable — simple persist
  try {
    const vp2=document.getElementById('flow-viewport');
    if(vp2){
      const toSvg=(e)=>{const r=canvas.getBoundingClientRect();return{x:(e.clientX-r.left-flowViewport.x)/flowViewport.scale,y:(e.clientY-r.top-flowViewport.y)/flowViewport.scale}};
      canvas.querySelectorAll('.flow-node').forEach(n=>{
        // use the explicit data-flow-id so long/truncated model names still
        // persist under the right key (textContent matching broke for labels >16 chars)
        const id=n.getAttribute('data-flow-id');
        if(!id)return;
        const key=id;  // already "swap" | "model:<id>" | "machine:<name>"
        n.style.cursor='grab';
        n.addEventListener('mousedown',(e)=>{e.stopPropagation();const s=toSvg(e);const tr=n.getAttribute('transform')||'';const mm=tr.match(/translate\(([^,]+),([^)]+)\)/);const ox=mm?parseFloat(mm[1]):0,oy=mm?parseFloat(mm[2]):0;flowDrag={id:key,startX:s.x,startY:s.y,origX:ox,origY:oy,node:n};n.style.cursor='grabbing';canvas.classList.add('grabbing');});
      });
      if(!canvas._flowDragBound){canvas._flowDragBound=true;
        window.addEventListener('mousemove',(e)=>{if(!flowDrag)return;const c=toSvg(e);const dx=c.x-flowDrag.startX,dy=c.y-flowDrag.startY;flowLayout[flowDrag.id]={x:flowDrag.origX+dx,y:flowDrag.origY+dy};flowDrag.node.setAttribute('transform',`translate(${flowLayout[flowDrag.id].x},${flowLayout[flowDrag.id].y})`);requestFlowRender();});
        window.addEventListener('mouseup',()=>{if(!flowDrag)return;const id=flowDrag.id;flowDrag.node.style.cursor='grab';canvas.classList.remove('grabbing');flowDrag=null;requestFlowRender();api('POST','/api/flow/layout',{layout:flowLayout}).catch(()=>{});});
      }
    }
  } catch(e){}

}

/* ---------------- collapsible close animation ----------------
   Native <details> un-opens instantly; intercept the toggle, play the
   close animation, then actually close. Applies to every details element
   on the page (theme builder, defaults, model advanced, accordions). */
document.addEventListener("click", (e) => {
  const sum = e.target.closest("details > summary");
  if (!sum) return;
  const d = sum.parentElement;
  if (!d || !d.open) return;          // opening animates via CSS keyframes
  e.preventDefault();
  d.classList.add("details-closing");
  setTimeout(() => {
    d.classList.remove("details-closing");
    d.open = false;
  }, 170);
}, true);

/* ---------------- init ---------------- */
startAutoRefresh();
initFaultWatch();  // global persistent load-failure notices (top right)
// Random applies to the background style, not the color theme. Pick a new
// one on every page load when enabled (None is intentionally excluded).
if (themeRandomOn()) {
  const pool = RIBBON_MODES.filter(m => m.id !== "none");
  const pick = pool[Math.floor(Math.random() * pool.length)];
  localStorage.setItem("ui-ribbons-mode", pick.id);
  localStorage.setItem("ui-ribbons", "1");
}
applyRibbons();   // global ribbon backdrop behind every page (toggleable)
on("#set-ribbons-mode", "change", () => {
  const sel = $("#set-ribbons-mode");
  const mode = RIBBON_MODES.some(m => m.id === sel.value) ? sel.value : "ribbons";
  localStorage.setItem("ui-ribbons-mode", mode);
  // keep the legacy key in sync for older builds/tabs
  localStorage.setItem("ui-ribbons", mode === "none" ? "0" : "1");
  applyRibbons();
  saveThemeToBackend(currentTheme(), currentMode());
});
document.querySelectorAll("#theme-mode-seg button").forEach(b => {
  b.addEventListener("click", () => {
    if (themeDraft) return;
    applyTheme(currentTheme(), b.dataset.mode);
  });
});
const themeRandomBtn = $("#set-theme-random");
if (themeRandomBtn) {
  themeRandomBtn.addEventListener("click", () => {
    if (themeDraft) return;
    const on = !themeRandomOn();
    localStorage.setItem("ui-theme-random", on ? "1" : "0");
    paintRandomChip();
    if (on) {
      const pool = RIBBON_MODES.filter(m => m.id !== "none");
      const pick = pool[Math.floor(Math.random() * pool.length)];
      localStorage.setItem("ui-ribbons-mode", pick.id);
      localStorage.setItem("ui-ribbons", "1");
      applyRibbons();
    }
    saveThemeToBackend(currentTheme(), currentMode());
  });
}
const themeGenreSel = $("#theme-genre");
if (themeGenreSel) {
  themeGenreSel.value = currentThemeGenre();
  themeGenreSel.addEventListener("change", () => {
    if (themeDraft) return;
    localStorage.setItem("theme-genre", themeGenreSel.value);
    renderThemeGrid();
  });
}
/* ---------------- live logs (Fleet > Logs) ----------------
   Real-time raw tail of llama-swap's proxy + upstream feeds over
   /ws/logs/stream. Lines arrive as {src, line} JSON; kept in a bounded
   buffer and rendered as diff-friendly rows (append-only, trim from top)
   so a fast stream can't rebuild the whole DOM per line. */
const LOGS_BUFFER_MAX = 2000;   // lines kept in the buffer
const LOGS_DOM_MAX = 600;       // rows kept in the DOM (older ones pruned)
let logsWs = null;
let logsBuffer = [];            // [{src, line, ts, hit}]
let logsPaused = false;
let logsAutoScroll = true;
let logsFilterText = "";
let logsFilterRe = null;
let logsInitDone = false;

function logsStatus(text, cls) {
  const el = $("#logs-status");
  if (el) { el.textContent = text; el.className = `serving-ind ${cls || ""}`; }
}

function logsLineMatches(entry) {
  const srcOk = (entry.src === "proxy")
    ? $("#logs-src-proxy")?.checked !== false
    : $("#logs-src-upstream")?.checked !== false;
  if (!srcOk) return false;
  if (!logsFilterText) return true;
  if (logsFilterRe) return logsFilterRe.test(entry.line);
  return entry.line.toLowerCase().includes(logsFilterText);
}

function logsRenderAppend(entry) {
  const view = $("#logs-view");
  if (!view) return;
  const empty = view.querySelector(".log-empty");
  if (empty) empty.remove();
  const row = document.createElement("span");
  row.className = "logs-line" + (entry.hit ? " log-hit" : "");
  const t = new Date(entry.ts);
  const hh = `${String(t.getHours()).padStart(2, "0")}:${String(t.getMinutes()).padStart(2, "0")}:${String(t.getSeconds()).padStart(2, "0")}`;
  row.innerHTML = `<span class="log-src ${escHtml(entry.src)}">${escHtml(entry.src)}</span>` +
    `<span class="log-time">${hh}</span>` +
    escHtml(entry.line);
  view.appendChild(row);
  while (view.children.length > LOGS_DOM_MAX) view.firstChild.remove();
}

function logsRefilter() {
  // full pass (filter edits / src toggles): rebuild the visible tail
  const view = $("#logs-view");
  if (!view) return;
  view.innerHTML = "";
  const tail = logsBuffer.slice(-LOGS_DOM_MAX);
  let shown = 0;
  for (const e of tail) {
    e.hit = logsLineMatches(e);
    if (e.hit) { logsRenderAppend(e); shown++; }
  }
  if (!shown) view.innerHTML = '<span class="log-empty">no matching lines</span>';
  const count = $("#logs-count");
  if (count) count.textContent = `${shown} shown / ${logsBuffer.length} buffered`;
  if (logsAutoScroll) view.scrollTop = view.scrollHeight;
}

function logsUpdateCount() {
  const count = $("#logs-count");
  if (count) {
    const shown = [...$("#logs-view").children].filter(c => c.classList.contains("logs-line")).length;
    count.textContent = `${shown} shown / ${logsBuffer.length} buffered`;
  }
}

function handleLogLine(src, line) {
  if (!line) return;
  if (document.hidden || !$("#tab-logs")?.classList.contains("active")) return;
  const entry = { src, line, ts: Date.now(), hit: false };
  logsBuffer.push(entry);
  if (logsBuffer.length > LOGS_BUFFER_MAX) logsBuffer.splice(0, logsBuffer.length - LOGS_BUFFER_MAX);
  if (logsPaused) return;
  entry.hit = logsLineMatches(entry);
  if (!entry.hit) { logsUpdateCount(); return; }
  const view = $("#logs-view");
  const empty = view?.querySelector(".log-empty");
  if (empty) empty.remove();
  logsRenderAppend(entry);
  const stick = logsAutoScroll && (view.scrollHeight - view.scrollTop - view.clientHeight < 60);
  if (stick || logsAutoScroll) view.scrollTop = view.scrollHeight;
  logsUpdateCount();
}

function logsDisconnect() {
  const ws = logsWs;
  logsWs = null;
  if (ws) {
    ws.onclose = null;
    try { ws.close(); } catch (_) {}
  }
}

function logsConnect() {
  if (logsWs && logsWs.readyState <= 1) return;
  logsDisconnect();
  const ws = new WebSocket(`ws://${location.host}/ws/logs/stream`);
  logsWs = ws;
  const openedAt = Date.now();
  ws.onopen = () => logsStatus("live", "status-ok");
  ws.onmessage = (e) => {
    if (Date.now() - openedAt < 1500) return;  // backend priming window
    let ev;
    try { ev = JSON.parse(e.data); } catch (_) { return; }
    if (ev.ping) { logsStatus("live", "status-ok"); return; }
    if (typeof ev.line === "string") handleLogLine(ev.src || "proxy", ev.line);
  };
  ws.onclose = () => {
    if (logsWs !== ws) return;
    logsWs = null;
    logsStatus("disconnected — retrying", "status-warn");
    if (!document.hidden && $("#tab-logs")?.classList.contains("active"))
      setTimeout(logsConnect, 2000);
  };
  ws.onerror = () => logsStatus("error", "status-bad");
}

function initLogsTab() {
  logsStatus("connecting…");
  if (!logsInitDone) {
    logsInitDone = true;
    $("#logs-clear")?.addEventListener("click", () => {
      logsBuffer = [];
      const view = $("#logs-view");
      if (view) view.innerHTML = '<span class="log-empty">buffer cleared — waiting for lines…</span>';
      logsUpdateCount();
    });
    $("#logs-copy")?.addEventListener("click", async () => {
      const text = logsBuffer.filter(x => logsLineMatches(x)).map(x => `[${x.src}] ${x.line}`).join("\n");
      try { await copyText(text); toast(`copied ${logsBuffer.length} lines`, "ok"); }
      catch (_) { toast("clipboard unavailable", "bad"); }
    });
    $("#logs-pause")?.addEventListener("click", (e) => {
      logsPaused = !logsPaused;
      e.currentTarget.classList.toggle("active", logsPaused);
      e.currentTarget.innerHTML = logsPaused
        ? '<i class="fa-solid fa-play"></i>' : '<i class="fa-solid fa-pause"></i>';
      if (!logsPaused) logsRefilter();
    });
    $("#logs-scroll")?.addEventListener("click", (e) => {
      logsAutoScroll = !logsAutoScroll;
      e.currentTarget.classList.toggle("active", logsAutoScroll);
      if (logsAutoScroll) {
        const view = $("#logs-view");
        if (view) view.scrollTop = view.scrollHeight;
      }
    });
    $("#logs-filter")?.addEventListener("input", (e) => {
      const v = e.target.value;
      logsFilterText = v;
      // literal search by default; /regex/ syntax opts into regex mode
      if (v.length > 1 && v.startsWith("/") && v.endsWith("/") && v.length > 2) {
        try { logsFilterRe = new RegExp(v.slice(1, -1), "i"); }
        catch (_) { logsFilterRe = null; }
      } else logsFilterRe = null;
      logsRefilter();
    });
    for (const id of ["logs-src-proxy", "logs-src-upstream"]) {
      document.getElementById(id)?.addEventListener("change", logsRefilter);
    }
    // user scrolled up = manual reading; re-enable only by clicking the button
    $("#logs-view")?.addEventListener("scroll", (e) => {
      const el = e.target;
      if (el.scrollHeight - el.scrollTop - el.clientHeight > 60) logsAutoScroll = false;
    });
    document.getElementById("logs-scroll")?.classList.add("active");
  }
  const view = $("#logs-view");
  if (view && !view.children.length) {
    view.innerHTML = '<span class="log-empty">connecting — lines appear as llama-swap serves traffic…</span>';
  }
  logsConnect();
}

/* ---------------- user page usage graphs (pure SVG, no deps) -------- */

let usagePeriod = "day";

function _uc_sub(el, text) {
  const e = $(el);
  if (e) e.textContent = text;
}

/* ── gauge skeleton (theme classed) ──────────────────────────────
   Uniform dial for every speedometer: 270° arc track (neutral),
   value arc relative to max, big center value, unit sub, peak note.
   `color` = css-Class suffix (accent|ok|ribbon|warn): arcs/texts use
   currentColor; theme re-skin is automatic on change. */
function _gaugeSkel(value, max, color, fmt, unit, label, note) {
  const W = 300, H = 175, cx = W/2, cy = H*0.78, R = 105;
  const a0 = Math.PI * 0.75, a1 = Math.PI * 2.25;
  const frac = Math.max(0, Math.min(1, max > 0 ? value / max : 0));
  const arc = (f0, f1, wdt, op) => {
    const r0 = a0 + (a1 - a0) * f0, r1 = a0 + (a1 - a0) * f1;
    const large = (r1 - r0) > Math.PI ? 1 : 0;
    const x0 = cx + R * Math.cos(r0), y0 = cy + R * Math.sin(r0);
    const x1 = cx + R * Math.cos(r1), y1 = cy + R * Math.sin(r1);
    return `<path d="M ${x0.toFixed(1)} ${y0.toFixed(1)} A ${R} ${R} 0 ${large} 1 ${x1.toFixed(1)} ${y1.toFixed(1)}" fill="none" stroke-width="${wdt}" stroke-linecap="round" opacity="${op}"/>`;
  };
  const v = Math.max(0, value || 0);
  let noteText;
  if (note === undefined) noteText = `peak ${fmt(max)}`;
  else if (note === null) noteText = "";
  else noteText = typeof note === "function" ? note(max) : String(note);
  return `<span class="gauge-wrap gauge-${color}" style="display:contents">
    <svg viewBox="0 0 ${W} ${H}" style="width:100%; height:auto">
      ${arc(0, 1, 14, 1)}
      ${frac > 0 ? arc(0, frac, 14, 0.95) : ""}
      <text class="gauge-val" x="${cx}" y="${cy - 34}" font-size="30" font-weight="700" text-anchor="middle">${escHtml(fmt(v))}</text>
      <text x="${cx}" y="${cy - 15}" font-size="10.5" text-anchor="middle" fill="var(--muted)">${escHtml(unit || label || "")}</text>
      <text class="gauge-note" x="${cx}" y="${cy + 14}" font-size="9.5" text-anchor="middle" fill="var(--muted)">${escHtml(noteText)}</text>
    </svg></span>`;
}

function renderDecodeSpeedByModel(r, speed, peaks) {
  /* per-model dials: value = that model's average decode tok/s, peak =
     that model's own highest exact single-request rate. Never share one
     model's scale across the grid (that made every card show the same
     "peak"). fastest = highest average; colors inherit the theme. */
  const box = $("#user-dspeed");
  const sub = $("#udsp-sub");
  if (!box) return;
  const peakMap = peaks || {};
  const entries = Object.entries(speed || {}).
    filter(([m, v]) => v && v > 0 && Number.isFinite(v)).
    sort((a, b) => b[1] - a[1]);
  if (sub) sub.textContent = entries.length
    ? `${entries[0][0]} fastest avg · ${entries[0][1]} tok/s · ${entries.length} model(s)`
    : "";
  if (!entries.length) {
    box.innerHTML = '<div class="card gauge-card accent" style="display:flex; align-items:center; justify-content:center"><span class="hint">no decode volume yet — chat a decoder model through the gateway; decision models (laya) emit no completion tokens</span></div>';
    return;
  }
  box.innerHTML =
    entries.map(([m, v], idx) => {
      const p = Number(peakMap[m]);
      const peak = (Number.isFinite(p) && p > 0) ? p : v;
      const gaugeMax = Math.max(peak, v, 0.1);
      return `
    <div class="card gauge-card accent" style="display:flex; flex-direction:column;
      align-items:center; justify-content:center;">
      <div style="font-size:0.95em; font-weight:600; width:100%; text-align:center;
        overflow:hidden; text-overflow:ellipsis" title="${escHtml(m)}">
        ${escHtml(m.length > 30 ? m.slice(0,29) + "…" : m)}${idx === 0 ? ' <span class="badge" style="background:var(--accent-dim);color:var(--accent)">fastest</span>' : ""}
      </div>
      ${_gaugeSkel(v, gaugeMax, "accent", x => x.toFixed(1), "tok/s", "")}
    </div>`;
    }).join("");
}

function _fmtTok(n) {
  n = n || 0;
  return n >= 1e9 ? (n/1e9).toFixed(2)+"B"
       : n >= 1e6 ? (n/1e6).toFixed(2)+"M"
       : n >= 1e3 ? (n/1e3).toFixed(1)+"K" : String(n);
}
function _fmtHours(h) {
  h = h || 0;
  if (h >= 1) return h.toFixed(1) + " h";
  const m = h * 60;
  if (m >= 1) return m.toFixed(1) + " min";
  return Math.round(h * 3600) + " s";
}

/* ── chart panel ─────────────────────────────────────────────
   One polished panel: y ticks with VALUES, subtle grid, a metric
   rendered as bars or a smooth area/line, hover pill readout via
   title on an invisible column rect (full-height hit area), date
   labels sparse + always-last. */
function _chartPanel({buckets, metric, mode, color, fmt, unit, H: H0}) {
  /* READABLE-AT-A-GLANCE micro-chart (sparkline school):
     - NO y-axis lines/labels — the max value sits top-left once
     - x labels: first + last only
     - bars: full-width rounded columns, one series
     - area: smooth line + gradient fill
     - current (last) bucket's value = the big readout, right-top
     - hover: full-height hit column + tooltip */
  const H = H0 || 150, W = 560, padL = 10, padR = 10, padT = 26, padB = 20;
  const data = buckets.slice();
  if (!data.length) return '<div class="hint">no data</div>';
  const vals = data.map(d => d[metric] || 0);
  const max = Math.max(1, ...vals);
  const iw = W - padL - padR, ih = H - padT - padB;
  const step = iw / data.length;
  const v2y = v => padT + ih - (v / max) * ih;
  const x2c = i => padL + i * step + step / 2;

  // max marker (single label, top-left)
  let marks = `<text x="${padL}" y="12" font-size="10" font-weight="600"
    fill="var(--muted, #999)">max ${escHtml(fmt(max))}</text>`;
  // current readout (last nonzero bucket), top-right — the ticker number
  const lastIdx = (() => { for (let i = data.length-1; i >= 0; i--) if (vals[i] > 0) return i; return -1; })();
  if (lastIdx >= 0) {
    marks += `<text x="${W-padR}" y="12" font-size="13" font-weight="700"
      text-anchor="end" fill="${color}">${escHtml(fmt(vals[lastIdx]))}${escHtml(unit||"")}</text>`;
  }

  if (mode === "bar") {
    const bw = Math.max(2, step * 0.62);
    data.forEach((d, i) => {
      const v = vals[i];
      const y = v2y(v), h = padT + ih - y;
      marks += `<rect x="${(x2c(i)-bw/2).toFixed(1)}" y="${y.toFixed(1)}"
        width="${bw.toFixed(1)}" height="${Math.max(v>0?2.5:0, h).toFixed(1)}"
        rx="${Math.min(4, bw/3)}"
        fill="${color}" opacity="${i === lastIdx ? 1 : 0.72}"/>`;
    });
  } else {
    const pts = data.map((d, i) => [x2c(i), v2y(vals[i])]);
    if (pts.length === 1) {
      marks += `<circle cx="${pts[0][0]}" cy="${pts[0][1]}" r="3.5" fill="${color}"/>`;
    } else {
      let path = `M ${pts[0][0]} ${pts[0][1]}`;
      for (let i = 1; i < pts.length; i++) {
        const [x0, y0] = pts[i-1], [x1, y1] = pts[i];
        const cx = (x0 + x1) / 2;
        path += ` C ${cx} ${y0}, ${cx} ${y1}, ${x1} ${y1}`;
      }
      const gid = `g${metric}${Math.round(Math.random()*1e4)}`;
      marks += `<defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stop-color="${color}" stop-opacity="0.35"/>
        <stop offset="1" stop-color="${color}" stop-opacity="0.02"/>
      </linearGradient></defs>`;
      marks += `<path d="${path} L ${pts[pts.length-1][0]} ${padT+ih}
        L ${pts[0][0]} ${padT+ih} Z" fill="url(#${gid})"/>
        <path d="${path}" fill="none" stroke="${color}" stroke-width="2.5"
        stroke-linejoin="round" opacity="0.95"/>`;
      pts.forEach(([x, y], i) => {
        if (vals[i] > 0)
          marks += `<circle cx="${x}" cy="${y}" r="3" fill="${color}"
          stroke="var(--bg, #fff)" stroke-width="1.4"/>`;
      });
    }
  }
  // hover hit columns (full height)
  data.forEach((d, i) => {
    const x = padL + i * step;
    marks += `<rect x="${x}" y="${padT}" width="${step}" height="${ih}"
      fill="transparent"><title>${escHtml(d.label)} — ${escHtml(fmt(vals[i]))}${escHtml(unit||"")}</title></rect>`;
  });
  // x labels: first + last
  const labs = [0, data.length - 1].filter((v, i, a) => a.indexOf(v) === i);
  let labels = "";
  labs.forEach(i => {
    labels += `<text x="${Math.min(Math.max(x2c(i), 18), W-18)}" y="${H-5}"
    font-size="10" text-anchor="${i === 0 ? "start" : "end"}"
    fill="var(--muted, #999)">${escHtml(_xlab(data[i].label, usagePeriod))}</text>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%; height:auto; font-family:inherit; overflow:visible">${marks}${labels}</svg>`;
}

function _xlab(label, period) {
  // day 2026-09-22 → "22 Sep" · month 2026-09 → "Sep" · year → "2026"
  const m = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  if (period === "day") {
    const [y, mo, d] = label.split("-");
    return `${parseInt(d)} ${m[(parseInt(mo)||1)-1]||""}`;
  }
  if (period === "month") {
    const [y, mo] = label.split("-");
    return m[(parseInt(mo)||1)-1] || label;
  }
  return label;
}

function _panelTitle(txt, tip) {
  return `<div class="hint" style="margin:10px 0 3px; display:flex; justify-content:space-between">
    <span>${escHtml(txt)}</span>${tip ? `<span>${escHtml(tip)}</span>` : ""}</div>`;
}



function _withAvg(buckets) {
  return buckets.map(b => ({...b,
    _avglat: b.requests ? +((b.wall_s || 0) / b.requests).toFixed(2) : 0,
    _spd: (b.wall_s > 0 && (b.tok_out || 0) > 0)
      ? +(b.tok_out / b.wall_s).toFixed(1) : 0}));
}

async function loadUsageTotals(light = false) {
  /* all-time pane = GAUGE CARDS ONLY (same card anatomy as the over-time
     cards: 2-across, each metric in its own card with gauge + note).
     Per-model detail lives on the Decode speed pane. light=true: only
     update values in existing cards (no DOM rebuild — zero flicker). */
  const box = $("#usage-totals"), per = $("#usage-permodel");
  if (!box) return;
  const pane = $("#user-pane-alltime");
  if (light && pane?.querySelectorAll(".gauge-card").length === 5) {
    // LIGHT: fetch fresh data, patch in place
    try {
      const r = await api("GET", "/api/usage?period=all");
      const t = r.total || {};
      let peakDay = {requests: 1, tok_out: 1, tok_in: 1, wall_s: 1, days: 1};
      try {
        const dr = await api("GET", "/api/usage?period=day&count=60");
        const buckets = (dr.buckets || []);
        const pk = (k) => Math.max(1, ...buckets.map(b => b[k] || 0));
        peakDay = {requests: pk("requests"), tok_out: pk("tok_out"),
                   tok_in: pk("tok_in"),
                   wall_s: Math.max(1, ...buckets.map(b => b.wall_s || 0)),
                   days: buckets.filter(b => (b.requests||0) > 0).length || 1};
      } catch (_) {}
      const spd = r.avg_tok_per_s || 0;
      const cards = pane.querySelectorAll(".gauge-card");
      const specs = [
        [t.requests || 0, peakDay.requests, _fmtTok,
         `peak day ${_fmtTok(peakDay.requests)}`],
        [t.tok_out || 0, peakDay.tok_out, _fmtTok,
         `peak day ${_fmtTok(peakDay.tok_out)}`],
        [t.tok_in || 0, peakDay.tok_in, _fmtTok,
         `peak day ${_fmtTok(peakDay.tok_in)}`],
        [t.hours || 0, (peakDay.wall_s / 3600) * (peakDay.days || 1) || (t.hours || 0.01), _fmtHours, "total"],
        [spd, Math.max(r.peak_tok_per_s || spd, spd, 1), v => v.toFixed(1), undefined],
      ];
      cards.forEach((c, i) => {
        const [v, m, f, note] = specs[i] || [];
        if (v !== undefined) _gaugePatch(c, v, m, f, note);
      });
      return;
    } catch (err) { /* fall through to full render */ }
  }
  try {
    const r = await api("GET", "/api/usage?period=all");
    const t = r.total || {};
    let peakDay = {requests: 1, tok_out: 1, tok_in: 1};
    try {
      const dr = await api("GET", "/api/usage?period=day&count=60");
      const buckets = (dr.buckets || []);
      const pk = (k) => Math.max(1, ...buckets.map(b => b[k] || 0));
      peakDay = {requests: pk("requests"), tok_out: pk("tok_out"),
                 tok_in: pk("tok_in"),
                 wall_s: Math.max(1, ...buckets.map(b => b.wall_s || 0)),
                 days: buckets.filter(b => (b.requests||0) > 0).length || 1};
    } catch (_) {}
    const G = (value, max, cls, fmt, unit, note) => `
      <div class="card gauge-card ${cls}">
        ${_gaugeSkel(value, Math.max(max, 1e-6), cls, fmt, unit, "", note)}
      </div>`;
    const spd = r.avg_tok_per_s || 0;
    box.innerHTML =
      G(t.requests || 0, peakDay.requests, "accent",
        v => _fmtTok(v), "requests all-time",
        `peak day ${_fmtTok(peakDay.requests)}`) +
      G(t.tok_out || 0, peakDay.tok_out, "accent",
        _fmtTok, "tokens out", `peak day ${_fmtTok(peakDay.tok_out)}`) +
      G(t.tok_in || 0, peakDay.tok_in, "accent", _fmtTok, "tokens in",
        `peak day ${_fmtTok(peakDay.tok_in)}`) +
      G(t.hours || 0,
        (peakDay.wall_s / 3600) * (peakDay.days || 1) || (t.hours || 0.01),
        "accent", _fmtHours, "compute time", "total") +
      G(spd, Math.max(r.peak_tok_per_s || spd, spd, 1), "accent",
        v => v.toFixed(1), "tok/s avg");
    // per-model bar rows removed from this pane (decode speed pane owns per-model detail)
    if (per) per.innerHTML = "";
  } catch (err) {
    box.textContent = "usage failed: " + err.message;
  }
}




async function loadUsageSeries(period, light = false) {
  usagePeriod = period || usagePeriod;
  const panes = {
    requests: "#uc-requests", latency: "#uc-latency",
    tokens: "#uc-tokens",  errors: "#uc-errors",
  };
  const paneEl = $("#user-pane-overtime");
  const LIGHT = light && paneEl && paneEl.querySelectorAll(".gauge-wrap").length >= 3;
  try {
    const q = `period=${usagePeriod}&count=${usagePeriod === "day" ? 14 : usagePeriod === "month" ? 12 : 6}`;
    const r = await api("GET", "/api/usage?" + q);
    const buckets = _withAvg(r.buckets || []);
    const sum = k => buckets.reduce((a, b) => a + (b[k] || 0), 0);
    const peakOf = k => Math.max(1, ...buckets.map(b => b[k] || 0));
    const reqs = sum("requests");
    if (!reqs) {
      Object.values(panes).forEach(sel => {
        const e = $(sel);
        if (e) e.innerHTML = '<span class="hint">no usage in this window yet</span>';
      });
      ["#uc-requests-sub", "#uc-latency-sub", "#uc-tokens-sub",
       "#uc-errors-sub"].forEach(s2 => _uc_sub(s2, ""));
      return;
    }
    const avgLat = buckets.reduce((a, b) =>
      a + ((b.requests) ? (b._avglat || 0) * b.requests : 0), 0) /
      Math.max(1, reqs);
    const peakLat = Math.max(...buckets.map(b => b._avglat || 0));
    const latRef = Math.max(0.5, peakLat);
    const wallSum = buckets.reduce((a, b) => a + (b.wall_s || 0), 0);
    const tokSum = sum("tok_out");
    const errPct = reqs ? 100 * sum("errors") / reqs : 0;
    // (selector, cardClass, value, ref, fmt, unitLabel)
    const peakReqs = peakOf("requests");
    const peakTok = tokSum > 0 ? peakOf("tok_out") : peakOf("tok_in");
    const specs = [
      ["#uc-requests", "accent", reqs, peakReqs,
       v => _fmtTok(v), "requests", `peak ${_fmtTok(peakReqs)}`],
      ["#uc-latency", "accent", avgLat, latRef, v => v.toFixed(1), "s / request",
       `peak ${peakLat.toFixed(1)}s`],
      ["#uc-tokens", "accent",
       tokSum > 0 ? tokSum : sum("tok_in"), peakTok,
       _fmtTok, tokSum > 0 ? "tokens out" : "tokens in (no decode yet)",
       `peak ${_fmtTok(peakTok)}`],
      ["#uc-errors", "accent", errPct, Math.max(20, errPct * 1.5),
       v => v.toFixed(1) + "%", "of requests failed", "rate"],
    ];
    for (const [sel, cls, v, m, f, lbl, note] of specs) {
      const e = $(sel);
      if (!e) continue;
      const card = e.closest(".card");
      if (card) card.classList.add("gauge-card", cls);
      if (LIGHT && e.querySelector(".gauge-wrap")) {
        // tokens card may FLIP metric (out↔in) — rebuild only then
        const wrap = e.querySelector(".gauge-wrap");
        const nowLbl = (wrap.querySelector("text:nth-of-type(2)") || {}).textContent || "";
        const wantsLbl = lbl;
        const flip = sel === "#uc-tokens" &&
          ((wantsLbl.startsWith("tokens out") && !nowLbl.startsWith("tokens out")) ||
           (wantsLbl.startsWith("tokens in") && !nowLbl.startsWith("tokens")));
        if (flip) e.innerHTML = _gaugeSkel(v, m, cls, f, lbl, "", note);
        else _gaugePatch(card, v, m, f, note);
      } else {
        e.innerHTML = _gaugeSkel(v, m, cls, f, lbl, "", note);
      }
    }
    _uc_sub("#uc-requests-sub", `${reqs} total`);
    _uc_sub("#uc-latency-sub", `${avgLat.toFixed(1)}s avg`);
    _uc_sub("#uc-tokens-sub", `${_fmtTok(sum("tok_in"))} in`);
    _uc_sub("#uc-errors-sub", sum("errors") ? `${sum("errors")} errors` : "");
  } catch (err) {
    Object.values(panes).forEach(sel => {
      const e = $(sel);
      if (e) e.textContent = "failed: " + err.message;
    });
  }
}

async function loadDecodeSpeed() {
  try {
    const r = await api("GET", "/api/usage?period=all");
    renderDecodeSpeedByModel(r, r.tok_out_per_s || {},
                             r.tok_out_peak_per_s || {});
  } catch (err) {
    const box = $("#user-dspeed");
    if (box) box.textContent = "speed data failed: " + err.message;
  }
}

/* ---------------- Activity & Performance (llama-swap metrics) ----------------
   llama-swap records every request it proxies and samples the swap host's
   GPUs/CPU/RAM. /api/swap/activity and /api/swap/performance read those
   (scoped keys see only their granted models); peers' GPUs come from the
   farm's own /api/stats. One chart per measure, no dual axes. */
var smTimer = null, smBusy = false;
const smNum = (v) => (v == null ? "–" : Number(v).toLocaleString());
function smTime(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
}
function smTimeS(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
}
function smDur(ms) {
  if (ms == null) return "–";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
}
/* single-series line: max top-left, latest value top-right, first/last
   time under the plot, full-height hover columns with the exact value */
function smLine(samples, key, {max, color, fmt, unit, title}) {
  const W = 360, H = 120, padL = 8, padR = 8, padT = 24, padB = 18;
  const pts = samples.filter(s => s[key] != null);
  if (pts.length < 2) return `<div class="sm-chart"><div class="sm-chart-title">${escHtml(title)}</div><div class="hint">no samples yet</div></div>`;
  const vals = pts.map(s => Number(s[key]));
  const top = max || Math.max(1, ...vals);
  const iw = W - padL - padR, ih = H - padT - padB;
  const x = i => padL + (i / (pts.length - 1)) * iw;
  const y = v => padT + ih - (Math.min(v, top) / top) * ih;
  const line = pts.map((s, i) => `${i ? "L" : "M"} ${x(i).toFixed(1)} ${y(vals[i]).toFixed(1)}`).join(" ");
  const last = vals[vals.length - 1];
  let svg = `<text x="${padL}" y="12" font-size="10" font-weight="600" fill="var(--muted, #999)">max ${escHtml(fmt(top))}${escHtml(unit)}</text>
    <text x="${W - padR}" y="13" font-size="13" font-weight="700" text-anchor="end" fill="var(--text)">${escHtml(fmt(last))}${escHtml(unit)}</text>
    <line x1="${padL}" x2="${W - padR}" y1="${padT + ih}" y2="${padT + ih}" stroke="var(--border-soft)" stroke-width="1"/>
    <path d="${line} L ${x(pts.length - 1).toFixed(1)} ${padT + ih} L ${padL} ${padT + ih} Z" fill="${color}" opacity="0.12"/>
    <path d="${line}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>`;
  const colW = iw / pts.length;
  pts.forEach((s, i) => {
    svg += `<rect x="${(x(i) - colW / 2).toFixed(1)}" y="${padT}" width="${colW.toFixed(1)}" height="${ih}" fill="transparent"><title>${escHtml(smTime(s.ts))} — ${escHtml(fmt(vals[i]))}${escHtml(unit)}</title></rect>`;
  });
  svg += `<text x="${padL}" y="${H - 4}" font-size="10" fill="var(--muted, #999)">${escHtml(smTime(pts[0].ts))}</text>
    <text x="${W - padR}" y="${H - 4}" font-size="10" text-anchor="end" fill="var(--muted, #999)">${escHtml(smTime(pts[pts.length - 1].ts))}</text>`;
  return `<div class="sm-chart"><div class="sm-chart-title">${escHtml(title)}</div><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${escHtml(title)}" style="width:100%; height:auto; overflow:visible">${svg}</svg></div>`;
}
function smRenderActivity(a) {
  const tiles = $("#sm-tiles"), models = $("#sm-models"), rows = $("#sm-rows");
  if (!a.running) {
    tiles.innerHTML = ""; models.innerHTML = `<p class="hint">llama-swap is not running — use Launch All.</p>`;
    rows.innerHTML = ""; return;
  }
  if (a.error) { models.innerHTML = `<p class="status-bad">${escHtml(a.error)}</p>`; return; }
  const sum = (k) => a.models.reduce((t, m) => t + (m[k] || 0), 0);
  const req = sum("requests"), inTok = sum("input_tokens"), outTok = sum("output_tokens");
  const sp = a.speed || {};
  const gens = a.models.filter(m => m.gen_tps);
  const tile = (label, value, sub) => `<div class="sm-tile"><div class="sm-tile-label">${escHtml(label)}</div><div class="sm-tile-value">${value}</div>${sub ? `<div class="sm-tile-sub">${escHtml(sub)}</div>` : ""}</div>`;
  tiles.innerHTML =
    tile("Requests", smNum(req), a.total != null && !a.scoped ? `last ${smNum(a.rows.length)} of ${smNum(a.total)}` : `last ${smNum(a.rows.length)}`) +
    tile("Input tokens", smNum(inTok), "prompt / text sent in") +
    tile("Output tokens", smNum(outTok), outTok ? "generated" : "none (embeddings generate none)") +
    tile("Model speed", sp.median_tps ? `${smNum(Math.round(sp.median_tps))} <small>tok/s</small>` : "–", "input tok/s, median per request") +
    tile("Throughput", sp.throughput_tps ? `${smNum(Math.round(sp.throughput_tps))} <small>tok/s</small>` : "–", sp.window_s ? `input tokens over ${smDur(sp.window_s * 1000)} of wall time` : "input tokens ÷ wall time") +
    tile("Generation speed", gens.length ? `${smNum(Math.round(gens.reduce((t, m) => t + m.gen_tps, 0) / gens.length))} <small>tok/s</small>` : "–", gens.length ? "llama-server timings" : "no chat requests yet");
  $("#sm-models-note").textContent = a.scoped ? "· only models your key can use" : `· over the last ${a.rows.length} requests`;
  models.innerHTML = a.models.length ? `<table class="sm-table"><thead><tr><th>Model</th><th>Task</th><th>Requests</th><th>Errors</th><th>Input tok</th><th>Output tok</th><th>Input tok/s (median)</th><th>Throughput tok/s</th><th>Gen tok/s</th></tr></thead><tbody>${
    a.models.map(m => `<tr><td>${escHtml(m.model)}</td><td>${escHtml(m.task || "–")}</td><td>${smNum(m.requests)}</td><td>${m.errors ? `<span class="status-bad">${smNum(m.errors)}</span>` : "0"}</td><td>${smNum(m.input_tokens)}</td><td>${smNum(m.output_tokens)}</td><td>${smNum(m.median_tps)}</td><td>${smNum(m.throughput_tps)}</td><td>${smNum(m.gen_tps)}</td></tr>`).join("")
  }</tbody></table>` : `<p class="hint">No requests recorded yet.</p>`;
  smLastActivity = a;
  smRenderRows();
}
/* recent requests: click a row to open its headers/body underneath
   (admins only). Failed requests are kept by the farm; others only
   while llama-swap still has them (~30 s). The open row survives the
   5 s refresh. */
let smLastActivity = null, smOpenCap = null;
const smDetails = {};
function smDetailHtml(d) {
  if (!d) return `<p class="hint"><i class="fa-solid fa-spinner fa-spin"></i> loading…</p>`;
  if (d.error) return `<p class="status-bad">${escHtml(d.error)}</p>`;
  const hdrs = h => Object.entries(h || {}).map(([k, v]) => `${escHtml(k)}: ${escHtml(String(v))}`).join("\n") || "–";
  const enc = d.req_body_utf8 === false
    ? `<p class="status-bad"><i class="fa-solid fa-triangle-exclamation"></i> The request body is not valid UTF-8 — the client sent text in another encoding (for example a Windows code page). llama-server rejects such JSON.</p>` : "";
  const resp = d.resp_body != null
    ? `<pre class="sm-pre">${escHtml(d.resp_body)}</pre>`
    : `<p class="hint">llama-swap did not record the response body.</p>`;
  return `${enc}
    <div class="sm-detail-grid">
      <div><div class="sm-chart-title">Request body (${smNum(d.req_body_bytes)} bytes)</div><pre class="sm-pre">${escHtml(d.req_body ?? "–")}</pre>
        <div class="sm-chart-title">Request headers</div><pre class="sm-pre">${hdrs(d.req_headers)}</pre></div>
      <div><div class="sm-chart-title">Response body</div>${resp}
        <div class="sm-chart-title">Response headers</div><pre class="sm-pre">${hdrs(d.resp_headers)}</pre></div>
    </div>
    <p class="hint">${d.source === "kept" ? "Kept by the farm (failed request)." : "Fetched live from llama-swap."} Credentials are hidden.</p>`;
}
function smRenderRows() {
  const a = smLastActivity, rows = $("#sm-rows");
  if (!a || !rows) return;
  const cols = a.scoped ? 8 : 9;
  rows.innerHTML = a.rows.length ? `<table class="sm-table"><thead><tr><th>Time</th><th>Model</th><th>Path</th><th>Status</th><th>Input tok</th><th>Output tok</th><th>Duration</th><th>Speed</th>${a.scoped ? "" : "<th>Client</th>"}</tr></thead><tbody>${
    a.rows.slice(0, 100).map(r => {
      const ok = (r.status || 0) < 400;
      const speed = r.gen_tps ? `${smNum(Math.round(r.gen_tps))} gen tok/s` : r.input_tps ? `${smNum(Math.round(r.input_tps))} in tok/s` : "–";
      const cap = r.capture_id || "";
      const open = cap && cap === smOpenCap;
      const tr = `<tr class="${cap ? "sm-click" : ""}${open ? " sm-open" : ""}" data-cap="${escHtml(cap)}" title="${cap ? "Show request details" : ""}"><td>${cap ? `<i class="fa-solid ${open ? "fa-chevron-down" : "fa-chevron-right"} sm-caret"></i> ` : ""}${escHtml(smTimeS(r.ts))}</td><td>${escHtml(r.model || "–")}</td><td><code>${escHtml(r.path || "")}</code></td><td><span class="${ok ? "status-ok" : "status-bad"}"><i class="fa-solid ${ok ? "fa-circle-check" : "fa-triangle-exclamation"}"></i> ${escHtml(String(r.status ?? "–"))}</span></td><td>${smNum(r.input_tokens)}</td><td>${smNum(r.output_tokens)}</td><td>${smDur(r.duration_ms)}</td><td>${speed}</td>${a.scoped ? "" : `<td>${escHtml((r.src || "").replace(/^ip:/, ""))}</td>`}</tr>`;
      return open ? tr + `<tr class="sm-detail"><td colspan="${cols}">${smDetailHtml(smDetails[cap])}</td></tr>` : tr;
    }).join("")
  }</tbody></table>` : "";
}
on("#sm-rows", "click", async (e) => {
  const tr = e.target.closest("tr.sm-click");
  if (!tr) return;
  const cap = tr.dataset.cap;
  smOpenCap = smOpenCap === cap ? null : cap;
  smRenderRows();
  if (!smOpenCap || (smDetails[cap] && !smDetails[cap].error)) return;
  smDetails[cap] = null;
  smRenderRows();
  try { smDetails[cap] = await api("GET", `/api/swap/capture/${encodeURIComponent(cap)}`); }
  catch (err) { smDetails[cap] = {error: err.message}; }
  smRenderRows();
});
async function smRefresh() {
  if (smBusy) return;
  smBusy = true;
  const st = $("#sm-status");
  try {
    const a = await api("GET", "/api/swap/activity?limit=200");
    smRenderActivity(a);
    if (st) { st.textContent = a.running ? "live" : "swap down"; st.className = `serving-ind ${a.running ? "status-ok" : "status-warn"}`; }
  } catch (e) {
    if (st) { st.textContent = "error"; st.className = "serving-ind status-bad"; }
    toast(e.message, "bad");
  }
  smBusy = false;
}
function smStart() { smRefresh(); clearInterval(smTimer); smTimer = setInterval(smRefresh, 5000); }
function smStop() { clearInterval(smTimer); smTimer = null; }
on("#sm-refresh", "click", smRefresh);

/* ---------------- Performance (farm's own per-machine history) ----------------
   /api/stats/history: every machine sampled in the background by
   stats_history (master locally, peers through their agents). One chart
   per measure, one line per device, a single y-axis; gridlines and
   ticks on both axes; hovering shows every device's value at that time. */
let perfTimer = null, perfBusy = false, perfRefreshSec = 10;
const PERF_COLORS = ["#3987e5", "#d95926", "#199e70", "#c98500"];   // validated categorical slots 1-4
const perfCharts = {};                                                // chart id -> {series, opts, geometry}
function perfClock(ms, withSec) {
  const d = new Date(ms);
  return d.toLocaleTimeString([], withSec ? {hour: "2-digit", minute: "2-digit", second: "2-digit"} : {hour: "2-digit", minute: "2-digit"});
}
/* series: [{label, color, pts: [{t, v, note}]}]; opts: {id, title, unit, max, fmt} */
function perfChart(series, opts) {
  const W = 640, H = 240, padL = 40, padR = 12, padT = 12, padB = 26;
  const iw = W - padL - padR, ih = H - padT - padB;
  const all = series.flatMap(s => s.pts);
  const legend = `<div class="pf-legend">${series.map(s => `<span><i style="background:${s.color}"></i>${escHtml(s.label)}</span>`).join("")}</div>`;
  if (all.length < 2) return `<div class="pf-chart"><div class="pf-title">${escHtml(opts.title)}</div>${legend}<p class="hint">collecting samples…</p></div>`;
  const t0 = Math.min(...all.map(p => p.t)), t1 = Math.max(...all.map(p => p.t));
  const span = Math.max(1, t1 - t0);
  const ymax = opts.max || Math.max(1, ...all.map(p => p.v)) * 1.1;
  const x = t => padL + ((t - t0) / span) * iw;
  const y = v => padT + ih - (Math.min(v, ymax) / ymax) * ih;
  let g = "";
  // y grid: 10 steps, label every other line
  for (let i = 0; i <= 10; i++) {
    const v = ymax * i / 10, yy = y(v).toFixed(1);
    g += `<line x1="${padL}" x2="${W - padR}" y1="${yy}" y2="${yy}" stroke="var(--text-2)" stroke-opacity="${i % 2 ? 0.12 : 0.25}" stroke-width="1"${i % 2 ? ' stroke-dasharray="2 4"' : ""}/>`;
    if (i % 2 === 0) g += `<text x="${padL - 6}" y="${(+yy + 3).toFixed(1)}" font-size="10" text-anchor="end" fill="var(--text-2)">${escHtml(opts.fmt(v))}</text>`;
  }
  // x ticks: about 6, on round seconds/minutes
  const steps = [10, 15, 30, 60, 120, 300, 600, 900, 1800].map(s => s * 1000);
  const step = steps.find(s => span / s <= 6) || 3600000;
  const withSec = step < 60000;
  for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) {
    const xx = x(t).toFixed(1);
    g += `<line x1="${xx}" x2="${xx}" y1="${padT}" y2="${padT + ih}" stroke="var(--text-2)" stroke-opacity="0.18" stroke-width="1" stroke-dasharray="2 4"/>
      <text x="${xx}" y="${H - 8}" font-size="10" text-anchor="middle" fill="var(--text-2)">${escHtml(perfClock(t, withSec))}</text>`;
  }
  g += `<line x1="${padL}" x2="${W - padR}" y1="${padT + ih}" y2="${padT + ih}" stroke="var(--text-2)" stroke-width="1"/>`;
  for (const s of series) {
    if (s.pts.length < 2) continue;
    const d = s.pts.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(" ");
    g += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  }
  g += `<line class="pf-cross" x1="0" x2="0" y1="${padT}" y2="${padT + ih}" stroke="var(--text)" stroke-width="1" opacity="0"/>
    <rect class="pf-hit" x="${padL}" y="${padT}" width="${iw}" height="${ih}" fill="transparent"/>`;
  perfCharts[opts.id] = {series, opts, t0, span, padL, iw, W};
  return `<div class="pf-chart" data-chart="${opts.id}"><div class="pf-title">${escHtml(opts.title)}</div>${legend}
    <div class="pf-plot"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${escHtml(opts.title)}">${g}</svg><div class="pf-tip" hidden></div></div></div>`;
}
/* hover: only inside a chart's plot area (the .pf-hit rect); leaving it
   hides the tip at once. The position is remembered so the tip comes
   back right after the periodic re-render instead of vanishing. */
let perfHoverAt = null;            // {chart, clientX} while the pointer is on a plot
function perfShowAt(box, clientX) {
  const c = box && perfCharts[box.dataset.chart];
  if (!c) return;
  const svg = box.querySelector("svg"), tip = box.querySelector(".pf-tip"), cross = box.querySelector(".pf-cross");
  const r = svg.getBoundingClientRect();
  const sx = (clientX - r.left) * (c.W / r.width);
  const t = c.t0 + Math.max(0, Math.min(1, (sx - c.padL) / c.iw)) * c.span;
  const rows = c.series.map(s => {
    let best = null;
    for (const p of s.pts) if (!best || Math.abs(p.t - t) < Math.abs(best.t - t)) best = p;
    return best ? {s, p: best} : null;
  }).filter(Boolean);
  if (!rows.length) return;
  const tt = rows[0].p.t, cx = c.padL + ((tt - c.t0) / c.span) * c.iw;
  cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("opacity", "0.5");
  tip.innerHTML = `<div class="pf-tip-time">${escHtml(perfClock(tt, true))}</div>` + rows.map(({s, p}) =>
    `<div><i style="background:${s.color}"></i>${escHtml(s.label)} <b>${escHtml(c.opts.fmt(p.v))}${escHtml(c.opts.unit)}</b>${p.note ? ` <span class="hint">${escHtml(p.note)}</span>` : ""}</div>`).join("");
  tip.hidden = false;
  const left = clientX - r.left;
  tip.style.left = left > r.width / 2 ? "" : `${left + 14}px`;
  tip.style.right = left > r.width / 2 ? `${r.width - left + 14}px` : "";
}
function perfHideAll() {
  document.querySelectorAll("#perf-machines .pf-tip").forEach(t => { t.hidden = true; });
  document.querySelectorAll("#perf-machines .pf-cross").forEach(l => l.setAttribute("opacity", "0"));
}
function perfHover(e) {
  if (!e.target.classList?.contains("pf-hit")) {      // title, legend, axes, gaps
    if (perfHoverAt) { perfHoverAt = null; perfHideAll(); }
    return;
  }
  const box = e.target.closest(".pf-chart");
  if (perfHoverAt && perfHoverAt.chart !== box.dataset.chart) perfHideAll();
  perfHoverAt = {chart: box.dataset.chart, clientX: e.clientX};
  perfShowAt(box, e.clientX);
}
function perfLeave() { perfHoverAt = null; perfHideAll(); }
function perfRestoreHover() {
  if (!perfHoverAt) return;
  const box = document.querySelector(`#perf-machines .pf-chart[data-chart="${perfHoverAt.chart}"]`);
  if (box) perfShowAt(box, perfHoverAt.clientX);
}
function perfRender(h) {
  const box = $("#perf-machines");
  const machines = h.machines || [];
  // devices: one per GPU, labelled by machine (and GPU when a machine has several)
  const gpuSeries = [], hostSeries = [];
  let ci = 0;
  for (const m of machines) {
    const rows = m.samples || [];
    const idxs = [...new Set(rows.flatMap(r => (r.gpus || []).map(g => String(g.index))))];
    for (const idx of idxs) {
      const name = (rows.flatMap(r => r.gpus || []).find(g => String(g.index) === idx) || {}).name || `GPU ${idx}`;
      gpuSeries.push({m, idx, name, color: PERF_COLORS[ci++ % PERF_COLORS.length],
        label: idxs.length > 1 ? `${m.name} · GPU ${idx}` : m.name});
    }
  }
  machines.forEach((m, i) => hostSeries.push({m, color: PERF_COLORS[i % PERF_COLORS.length], label: m.name}));
  const gpuPts = (d, f) => (d.m.samples || []).map(r => {
    const g = (r.gpus || []).find(x => String(x.index) === d.idx);
    const v = g ? f(g) : null;
    return v == null ? null : {t: r.ts * 1000, v: v.v, note: v.note};
  }).filter(Boolean);
  const hostPts = (d, f) => (d.m.samples || []).map(r => { const v = f(r); return v == null ? null : {t: r.ts * 1000, v: v.v, note: v.note}; }).filter(Boolean);
  const pct = v => `${Math.round(v)}`;
  const gb = v => Number(v).toFixed(1);
  // current values per machine
  const tiles = machines.map(m => {
    const r = (m.samples || [])[m.samples.length - 1];
    if (!r) return `<div class="sm-tile"><div class="sm-tile-label">${escHtml(m.name)}</div><div class="sm-tile-sub">no samples yet</div></div>`;
    const gl = (r.gpus || []).map(g => {
      const vp = g.mem_total_gb ? Math.round(100 * g.mem_used_gb / g.mem_total_gb) : null;
      return `<div class="sm-tile-sub">${escHtml(g.name || "GPU")}: <b>${pct(g.util || 0)} %</b> · VRAM ${gb(g.mem_used_gb || 0)}/${gb(g.mem_total_gb || 0)} GB${vp != null ? ` (${vp} %)` : ""}${g.temp > 0 ? ` · ${g.temp} °C` : ""}</div>`;
    }).join("");
    const rp = r.ram_total_gb ? Math.round(100 * r.ram_used_gb / r.ram_total_gb) : null;
    return `<div class="sm-tile"><div class="sm-tile-label">${escHtml(m.name)}${m.role === "master" ? ' <span class="badge badge-master">master</span>' : ""}</div>${gl}
      <div class="sm-tile-sub">CPU <b>${pct(r.cpu || 0)} %</b> · RAM ${gb(r.ram_used_gb || 0)}/${gb(r.ram_total_gb || 0)} GB${rp != null ? ` (<b>${rp} %</b>)` : ""}</div></div>`;
  }).join("");
  const charts = [
    perfChart(gpuSeries.map(d => ({...d, pts: gpuPts(d, g => g.util == null ? null : {v: g.util})})),
      {id: "gpu-util", title: "GPU utilization (%)", unit: " %", max: 100, fmt: pct}),
    perfChart(gpuSeries.map(d => ({...d, pts: gpuPts(d, g => g.mem_total_gb ? {v: 100 * g.mem_used_gb / g.mem_total_gb, note: `${gb(g.mem_used_gb)}/${gb(g.mem_total_gb)} GB`} : null)})),
      {id: "gpu-vram", title: "VRAM used (%)", unit: " %", max: 100, fmt: pct}),
    perfChart(gpuSeries.map(d => ({...d, pts: gpuPts(d, g => g.temp > 0 ? {v: g.temp} : null)})),
      {id: "gpu-temp", title: "GPU temperature (°C)", unit: " °C", max: 100, fmt: pct}),
    perfChart(hostSeries.map(d => ({...d, pts: hostPts(d, r => r.cpu == null ? null : {v: r.cpu})})),
      {id: "cpu", title: "CPU (%)", unit: " %", max: 100, fmt: pct}),
    perfChart(hostSeries.map(d => ({...d, pts: hostPts(d, r => r.ram_total_gb ? {v: 100 * r.ram_used_gb / r.ram_total_gb, note: `${gb(r.ram_used_gb)}/${gb(r.ram_total_gb)} GB`} : null)})),
      {id: "ram", title: "RAM used (%)", unit: " %", max: 100, fmt: pct}),
  ].join("");
  box.innerHTML = `<div class="sm-tiles">${tiles}</div><div class="pf-grid">${charts}</div>`;
  perfRestoreHover();
}
async function perfRefresh() {
  if (perfBusy) return;
  perfBusy = true;
  const st = $("#perf-status"), box = $("#perf-machines");
  const minutes = $("#perf-minutes")?.value || 15;
  try {
    const h = await api("GET", `/api/stats/history?minutes=${minutes}`);
    if (!h.enabled) box.innerHTML = `<p class="hint">The background sampler is off — pick a sampling interval to start it.</p>`;
    else perfRender(h);
    const smp = $("#perf-sample");
    if (smp) {
      if (h.enabled && document.activeElement !== smp) smp.value = String(h.interval);
      smp.disabled = !h.can_set_interval;
      smp.title = h.can_set_interval ? "How often the farm measures every machine" : "admin only";
    }
    if (st) { st.textContent = h.enabled ? `sampled every ${h.interval} s` : "sampler off"; st.className = `serving-ind ${h.enabled ? "status-ok" : "status-warn"}`; }
  } catch (e) {
    if (st) { st.textContent = "error"; st.className = "serving-ind status-bad"; }
    toast(e.message, "bad");
  }
  perfBusy = false;
}
function perfSchedule() {
  clearInterval(perfTimer); perfTimer = null;
  if (perfRefreshSec > 0) perfTimer = setInterval(perfRefresh, perfRefreshSec * 1000);
}
function perfStart() { perfRefresh(); perfSchedule(); }
function perfStop() { clearInterval(perfTimer); perfTimer = null; }
on("#perf-refresh", "click", perfRefresh);
on("#perf-minutes", "change", perfRefresh);
on("#perf-every", "change", (e) => { perfRefreshSec = Number(e.target.value) || 0; perfSchedule(); });
on("#perf-sample", "change", async (e) => {
  try {
    const r = await api("POST", "/api/stats/history/interval", {seconds: Number(e.target.value)});
    toast(`Sampling every ${r.interval} s`, "ok");
  } catch (err) { toast(err.message, "bad"); }
  perfRefresh();
});
on("#perf-machines", "mousemove", perfHover);
on("#perf-machines", "mouseleave", perfLeave);
document.getElementById("perf-machines")?.addEventListener("mouseout", (e) => {
  // left a plot area for something that is not a plot area: hide now
  if (e.target.classList?.contains("pf-hit") && !e.relatedTarget?.classList?.contains("pf-hit")) perfLeave();
});

/* ===================== Farm Addons · MCP ===================== */
let _addonsAce = null;
let _addonsEditingId = null;
let _addonsServers = [];
let _skillsScopedUrl = null;
let _addonsRegResults = [];      // full fetched catalog (accumulated)
let _addonsRegFiltered = [];     // after search + filters
let _addonsRegPage = 1;
let _addonsRegPageSize = 20;
let _addonsRegBusy = false;
let _addonsRegLoaded = false;
let _addonsRegServerSearches = new Set();
let _addonsRegPopularityLoaded = false;
let _addonsRegPopularityBusy = false;

function addonsAceInit() {
  if (_addonsAce) return _addonsAce;
  if (typeof ace === "undefined") return null;
  try { ace.config.set("basePath", "/static/vendor/ace"); } catch (_) {}
  const ed = ace.edit("addons-code");
  ed.setTheme("ace/theme/monokai");
  ed.session.setMode("ace/mode/json");
  ed.setOptions({ fontSize: "13px", showPrintMargin: false, wrap: true,
                  tabSize: 2, useSoftTabs: true });
  _addonsAce = ed;
  return ed;
}

function renderAddonsRuntimes(rt) {
  const host = $("#addons-runtimes");
  if (!host) return;
  const parts = [];
  for (const k of ["npx", "uvx", "pipx", "docker"]) {
    const v = rt[k] || {};
    const hint = (v.hint && v.hint.command) ? ` title="${escHtml(v.hint.command)}"` : "";
    parts.push(`<span class="serving-ind ${v.present ? "" : "status-warn"}" style="margin-right:8px"${hint}>${k}: ${v.present ? "ready" : "missing"}${v.version ? " · " + escHtml(String(v.version).slice(0, 24)) : ""}</span>`);
  }
  host.innerHTML = "Runtimes — " + parts.join("");
}

function renderAddonsUpdates(pending) {
  const host = $("#addons-updates");
  if (!host) return;
  if (!pending || !pending.length) { host.textContent = "Updates: up to date."; return; }
  host.innerHTML = "Updates available: " + pending.map(u =>
    `<span class="serving-ind">${escHtml(u.namespace || u.id)} ${escHtml(u.from_version || "?")} → ${escHtml(u.to_version || "?")}</span>`).join(" ");
}

function renderAddonsServers(servers, status) {
  const host = $("#addons-servers");
  if (!host) return;
  const byId = {};
  for (const st of (status || [])) byId[st.id] = st;
  if (!servers.length) {
    host.innerHTML = '<span class="hint">No servers yet — install one from the registry or add a custom server.</span>';
    return;
  }
  host.innerHTML = servers.map(s => {
    const st = byId[s.id] || {};
    const running = st.status === "connected";
    const state = st.status || "stopped";
    const err = st.error || "";
    const deps = Array.isArray(s.dependencies) ? s.dependencies : [];
    const depState = s.dep_state || {};
    const needsSetup = !!s.needs_setup || deps.length > 0;
    const depBits = deps.map(d => {
      const info = depState[d.id] || {};
      return `<span class="serving-ind ${info.url ? "" : "status-warn"}" title="${escHtml(d.image || "")}">${escHtml(d.id)}: ${info.url ? escHtml(info.url) : "not provisioned"}</span>`;
    }).join(" ");
    return `
    <div class="mcp-card">
      <div class="mcp-row">
        <div class="addon-hero-icon" style="width:34px;height:34px;font-size:15px"><i class="fa-solid fa-plug"></i></div>
        <div style="flex:1;min-width:0">
          <div class="mcp-row" style="gap:8px">
            <b>${escHtml(s.display_name || s.namespace || s.id)}</b>
            <span class="serving-ind ${running ? "" : "status-warn"}">${escHtml(state)}</span>
            <span class="addon-chip">${st.tools || 0} tools</span>
          </div>
          <div class="hint" style="margin-top:2px">${escHtml(s.namespace || "")} · ${escHtml(s.transport || "stdio")}${s.runtime ? " · " + escHtml(s.runtime) : ""}${s.version ? " · v" + escHtml(s.version) : ""}</div>
        </div>
      </div>
      ${depBits ? `<div class="hint" style="margin-top:8px">Services: ${depBits}</div>` : ""}
      ${s.dep_error ? `<div class="status-bad" style="margin-top:6px;font-size:0.85em">${escHtml(s.dep_error)}</div>` : ""}
      ${err ? `<div class="status-bad" style="margin-top:6px;font-size:0.85em">${escHtml(err)}</div>` : ""}
      <div class="mcp-actions">
        ${needsSetup ? `<button class="small" data-addons-act="setup" data-id="${escHtml(s.id)}"><i class="fa-solid fa-toolbox"></i> Set up</button>` : ""}
        <button class="small" data-addons-act="start" data-id="${escHtml(s.id)}" ${running ? "disabled" : ""}><i class="fa-solid fa-play"></i> Start</button>
        <button class="small" data-addons-act="stop" data-id="${escHtml(s.id)}" ${running ? "" : "disabled"}><i class="fa-solid fa-stop"></i> Stop</button>
        <button class="small" data-addons-act="restart" data-id="${escHtml(s.id)}"><i class="fa-solid fa-rotate"></i> Restart</button>
        <button class="small" data-addons-act="edit" data-id="${escHtml(s.id)}"><i class="fa-solid fa-pen"></i> Edit</button>
        <button class="small" data-addons-act="tools" data-id="${escHtml(s.id)}"><i class="fa-solid fa-wrench"></i> Tools</button>
        <button class="small" data-addons-act="logs" data-id="${escHtml(s.id)}"><i class="fa-solid fa-file-lines"></i> Logs</button>
        <button class="small danger" data-addons-act="delete" data-id="${escHtml(s.id)}"><i class="fa-solid fa-trash"></i> Delete</button>
      </div>
    </div>`;
  }).join("");
  host.querySelectorAll("[data-addons-act]").forEach(btn => {
    btn.onclick = () => addonsServerAction(btn.dataset.addonsAct, btn.dataset.id);
  });
}

async function addonsServerAction(action, id) {
  const s = _addonsServers.find(x => String(x.id) === String(id));
  if (action === "edit") return openAddonsEditor(s);
  if (action === "setup") {
    toast("setting up services (Docker)… this can take a minute", "info", 15000);
    try {
      const r = await api("POST", `/api/addons/mcp/servers/${encodeURIComponent(id)}/setup`);
      toast(r.ok ? "services ready" : (r.error || "setup failed"), r.ok ? "ok" : "bad");
      loadAddonsMcp();
    } catch (e) { toast(e.message, "bad"); }
    return;
  }
  if (action === "delete") {
    if (!await uiConfirm(`Delete MCP server '${s ? (s.display_name || s.namespace) : id}'? This stops it and removes its config.`)) return;
    try { await api("DELETE", `/api/addons/mcp/servers/${encodeURIComponent(id)}`); toast("deleted", "ok"); loadAddonsMcp(); }
    catch (e) { toast(e.message, "bad"); }
    return;
  }
  if (action === "logs") {
    try {
      const r = await api("GET", `/api/addons/mcp/servers/${encodeURIComponent(id)}/logs?lines=400`);
      $("#addons-logs-title").innerHTML = `<i class="fa-solid fa-terminal"></i> Logs · ${escHtml(s ? (s.display_name || s.namespace) : id)}`;
      $("#addons-logs-out").textContent = (r.lines || []).join("\n") || "(no output yet)";
      $("#addons-logs-modal").classList.remove("hidden");
    } catch (e) { toast(e.message, "bad"); }
    return;
  }
  if (action === "tools") {
    try {
      const r = await api("GET", `/api/addons/mcp/servers/${encodeURIComponent(id)}/tools`);
      $("#addons-logs-title").innerHTML = `<i class="fa-solid fa-screwdriver-wrench"></i> Tools · ${escHtml(s ? (s.display_name || s.namespace) : id)}`;
      $("#addons-logs-out").textContent = JSON.stringify(r.tools || [], null, 2);
      $("#addons-logs-modal").classList.remove("hidden");
    } catch (e) { toast(e.message, "bad"); }
    return;
  }
  // start / stop / restart
  try {
    await api("POST", `/api/addons/mcp/servers/${encodeURIComponent(id)}/${action}`);
    toast(`${action} ok`, "ok");
    loadAddonsMcp();
  } catch (e) { toast(e.message, "bad"); }
}

/* ---- registry catalog: search + filters + numbered pagination ---- */
function _addonsRegKey(it) { return `${it.name}@${it.version || ""}`; }

const _addonsRegState = { runtime: "", transport: "", status: "", sort: "relevance", launchable: false };

function _addonsRegFilters() {
  return {
    q: ($("#addons-reg-q")?.value || "").trim().toLowerCase(),
    runtime: _addonsRegState.runtime,
    transport: _addonsRegState.transport,
    status: _addonsRegState.status,
    launchable: _addonsRegState.launchable,
  };
}

function setupAddonsFilters() {
  document.querySelectorAll(".addons-filter-chips[data-reg-group]").forEach(group => {
    const key = group.dataset.regGroup;
    const buttons = [...group.querySelectorAll("button[data-reg-value]")];
    buttons.forEach(btn => {
      btn.addEventListener("click", () => {
        _addonsRegState[key] = btn.dataset.regValue || "";
        buttons.forEach(b => b.classList.toggle("active", b === btn));
        applyAddonsRegistryFilters(true);
      });
    });
  });
  const toggle = document.getElementById("addons-reg-chip-launchable");
  if (toggle) {
    toggle.addEventListener("click", () => {
      _addonsRegState.launchable = !_addonsRegState.launchable;
      toggle.classList.toggle("active", _addonsRegState.launchable);
      applyAddonsRegistryFilters(true);
    });
  }
}

function applyAddonsRegistryFilters(resetPage = true) {
  const f = _addonsRegFilters();
  _addonsRegFiltered = _addonsRegResults.filter(it => {
    if (f.q) {
      const hay = `${it.name || ""} ${it.description || ""}`.toLowerCase();
      if (!hay.includes(f.q)) return false;
    }
    if (f.runtime && !(it.runtimes || []).includes(f.runtime)) return false;
    if (f.transport && !(it.transports || []).includes(f.transport)) return false;
    if (f.status && (it.status || "active") !== f.status) return false;
    if (f.launchable && !it.has_launchable) return false;
    return true;
  });

  const sort = _addonsRegState.sort || "relevance";
  const byName = (a, b) => (a.name || "").localeCompare(b.name || "");
  if (sort === "az") {
    _addonsRegFiltered.sort(byName);
  } else if (sort === "new") {
    _addonsRegFiltered.sort((a, b) =>
      (b.published_at || "").localeCompare(a.published_at || "") || byName(a, b));
  } else if (sort === "recent") {
    _addonsRegFiltered.sort((a, b) =>
      (b.updated_at || "").localeCompare(a.updated_at || "") || byName(a, b));
  } else if (sort === "popular") {
    _addonsRegFiltered.sort((a, b) =>
      (b.downloads ?? -1) - (a.downloads ?? -1) || byName(a, b));
    if (!_addonsRegPopularityLoaded && !_addonsRegPopularityBusy) {
      loadAddonsPopularity();
    }
  } else if (f.q) {
    // relevance: exact/leaf name match, then name substring, then description
    const score = (it) => {
      const n = (it.name || "").toLowerCase();
      const d = (it.description || "").toLowerCase();
      const leaf = n.split("/").pop();
      if (n === f.q || leaf === f.q) return 0;
      if (n.includes(f.q)) return 1;
      if (d.includes(f.q)) return 2;
      return 3;
    };
    _addonsRegFiltered.sort((a, b) => score(a) - score(b) || byName(a, b));
  }
  // "relevance" with no query keeps the registry's catalog order.

  if (resetPage) _addonsRegPage = 1;
  renderAddonsRegistryPage();
  // Always consult the live registry for real queries: the prefetched
  // catalog is capped/alphabetical, so matches beyond it (e.g. many
  // io.github.* servers) are only found server-side.
  if (f.q.length >= 3) {
    addonsRegistryServerSearchFallback(f.q);
  }
}

function renderAddonsRegistryPage() {
  const host = $("#addons-reg-results");
  const footer = $("#addons-reg-footer");
  const countEl = $("#addons-reg-count");
  if (!host) return;
  const q = ($("#addons-reg-q")?.value || "").trim();
  const total = _addonsRegFiltered.length;
  const size = _addonsRegPageSize;
  const pages = Math.max(1, Math.ceil(total / size));
  if (_addonsRegPage > pages) _addonsRegPage = pages;
  if (_addonsRegPage < 1) _addonsRegPage = 1;
  const start = (Math.min(_addonsRegPage, pages) - 1) * size;
  const slice = _addonsRegFiltered.slice(start, start + size);

  host.innerHTML = slice.map(it => {
    const key = _addonsRegKey(it);
    const opts = (it.options || []).map(o => {
      if (o.supported === false) {
        return `<span class="hint" title="${escHtml(o.reason || "unsupported")}">unsupported (${escHtml(o.runtime)})</span>`;
      }
      const miss = o.runtime_present === false
        ? ` <span class="hint" title="${escHtml(o.reason || "")}">needs ${escHtml(o.runtime)}</span>` : "";
      return `<button class="small" data-reg-add="${escHtml(key)}" data-reg-rt="${escHtml(o.runtime)}">Add (${escHtml(o.runtime)})</button>${miss}`;
    }).join(" ");
    const tags = [];
    for (const rt of (it.runtimes || [])) tags.push(rt);
    for (const tr of (it.transports || [])) if (!tags.includes(tr)) tags.push(tr);
    const tagStr = tags.map(t => `<span class="serving-ind" style="margin-right:4px">${escHtml(t)}</span>`).join("");
    return `<div class="server-chip" style="display:block; margin-bottom:6px; padding:8px 10px">
      <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap">
        <b>${escHtml(it.name)}</b>
        <span class="hint">v${escHtml(it.version || "?")}</span>
        ${it.status && it.status !== "active" ? `<span class="status-warn">${escHtml(it.status)}</span>` : ""}
        ${tagStr}
        ${it.downloads != null ? `<span class="hint" title="npm weekly / PyPI monthly downloads">${_fmtNum(it.downloads)} dl</span>` : ""}
        <span style="flex:1"></span>${opts || '<span class="hint">no launchable package</span>'}
      </div>
      <div class="hint" style="margin-top:4px">${escHtml(it.description || "")}</div>
    </div>`;
  }).join("") || `<span class="hint">${q ? `No matches for “${escHtml(q)}” — check spelling.` : "No servers loaded yet."}</span>`;

  host.querySelectorAll("[data-reg-add]").forEach(btn => {
    btn.onclick = () => addonsDraftFromRegistryKey(btn.dataset.regAdd, btn.dataset.regRt);
  });

  if (footer) footer.style.display = "flex";
  if (countEl) {
    if (total) {
      countEl.textContent = `${start + 1}–${start + slice.length} of ${total} match${total === 1 ? "" : "es"} · ${_addonsRegResults.length} fetched`;
    } else if (q) {
      const live = _addonsRegServerSearches.has(q.toLowerCase());
      countEl.textContent = `No matches for “${q}” · ${live ? "live registry checked" : "searching live registry…"}`;
    } else {
      countEl.textContent = `0 of ${_addonsRegResults.length} fetched`;
    }
  }
  renderAddonsPager(pages);
  const ps = $("#addons-reg-pagesize");
  if (ps) ps.value = String(_addonsRegPageSize);
}

function renderAddonsPager(pages) {
  const host = $("#addons-reg-pager");
  if (!host) return;
  const cur = _addonsRegPage;
  const nums = [];
  const push = (n) => { if (!nums.includes(n)) nums.push(n); };
  push(1);
  for (let n = cur - 2; n <= cur + 2; n++) if (n >= 1 && n <= pages) push(n);
  push(pages);
  nums.sort((a, b) => a - b);
  const bits = [];
  bits.push(`<button class="small" data-page="${cur - 1}" ${cur <= 1 ? "disabled" : ""}>Prev</button>`);
  let prev = 0;
  for (const n of nums) {
    if (prev && n - prev > 1) bits.push('<span class="hint">…</span>');
    bits.push(`<button class="small" data-page="${n}" ${n === cur ? 'style="background:var(--accent-dim);color:var(--accent);border-color:var(--accent)"' : ""}>${n}</button>`);
    prev = n;
  }
  bits.push(`<button class="small" data-page="${cur + 1}" ${cur >= pages ? "disabled" : ""}>Next</button>`);
  host.innerHTML = bits.join("");
  host.querySelectorAll("[data-page]").forEach(b => {
    b.onclick = () => {
      const n = Number(b.dataset.page);
      if (!n || n < 1 || n > pages) return;
      _addonsRegPage = n;
      renderAddonsRegistryPage();
    };
  });
}

function renderRegistryLoading(fetched, pages, startedAt) {
  const host = $("#addons-reg-results");
  const countEl = $("#addons-reg-count");
  const secs = startedAt ? Math.round((Date.now() - startedAt) / 1000) : 0;
  if (host) {
    const n = Number(fetched || 0).toLocaleString();
    host.innerHTML = `
      <div class="addons-loading">
        <span class="addons-spinner"></span>
        <div>
          <b>Loading the full MCP registry…</b>
          <div class="hint">${fetched ? `${n} servers · page ${pages}` : "contacting the registry"} · ${secs}s elapsed</div>
          <div class="hint">The registry has ~80,000 servers; the first load can take up to a minute, then it is cached.</div>
        </div>
      </div>`;
  }
  if (countEl) countEl.textContent = fetched ? `loading… ${Number(fetched).toLocaleString()} servers` : "loading…";
}

async function loadAddonsRegistryCatalog(force = false) {
  if (_addonsRegBusy) return;
  _addonsRegBusy = true;
  const startedAt = Date.now();
  _addonsRegResults = [];
  _addonsRegLoaded = false;
  renderRegistryLoading(0, 0, startedAt);
  const headers = {};
  if (_accessKey) headers["Authorization"] = `Bearer ${_accessKey}`;
  try {
    const qs = new URLSearchParams({ q: "", refresh: force ? "true" : "false" });
    const resp = await fetch("/api/addons/mcp/registry/stream?" + qs.toString(), { headers });
    if (!resp.ok) throw new Error((await resp.text()).slice(0, 300) || resp.statusText);
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    const seen = new Set();
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line); } catch (_) { continue; }
        if (ev.event === "page") {
          for (const it of (ev.items || [])) {
            const k = _addonsRegKey(it);
            if (!seen.has(k)) { seen.add(k); _addonsRegResults.push(it); }
          }
          renderRegistryLoading(_addonsRegResults.length, ev.pages || 0, startedAt);
        } else if (ev.event === "error") {
          throw new Error(ev.error || "registry stream error");
        }
      }
    }
    _addonsRegLoaded = true;
    _addonsRegPopularityLoaded = false;
    applyAddonsRegistryFilters(false);
    toast(`catalog loaded (${_addonsRegResults.length.toLocaleString()} servers)`, "ok");
  } catch (e) {
    const host = $("#addons-reg-results");
    if (host) host.innerHTML = `<span class="status-bad">${escHtml(e.message)}</span>`;
  } finally {
    _addonsRegBusy = false;
  }
}

async function addonsRegistryServerSearchFallback(q) {
  if (!q || q.length < 3) return;
  if (_addonsRegServerSearches.has(q)) return;
  _addonsRegServerSearches.add(q);
  try {
    const params = new URLSearchParams({ q, all: "true", max_items: "200" });
    const r = await api("GET", "/api/addons/mcp/registry/search?" + params.toString());
    const seen = new Set(_addonsRegResults.map(_addonsRegKey));
    let added = 0;
    for (const it of (r.results || [])) {
      const k = _addonsRegKey(it);
      if (!seen.has(k)) { seen.add(k); _addonsRegResults.push(it); added++; }
    }
    if (added) { _addonsRegPopularityLoaded = false; applyAddonsRegistryFilters(true); }
  } catch (_) { /* catalog search is best-effort */ }
}

function _fmtNum(n) {
  n = Number(n) || 0;
  if (n >= 1e9) return (n / 1e9).toFixed(1).replace(/\.0$/, "") + "B";
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k";
  return String(n);
}

async function loadAddonsPopularity() {
  if (_addonsRegPopularityBusy) return;
  _addonsRegPopularityBusy = true;
  const countEl = $("#addons-reg-count");
  if (countEl) countEl.textContent = "computing downloads (npm / PyPI)…";
  try {
    const r = await api("GET", "/api/addons/mcp/registry/popularity");
    const scores = r.scores || {};
    let hit = 0;
    for (const it of _addonsRegResults) {
      const k = _addonsRegKey(it);
      if (Object.prototype.hasOwnProperty.call(scores, k)) {
        it.downloads = scores[k];
        hit++;
      }
    }
    _addonsRegPopularityLoaded = true;
    applyAddonsRegistryFilters(false);
    toast(hit ? `downloads loaded for ${hit} servers` : "no package download data for this catalog",
          hit ? "ok" : "info");
  } catch (e) {
    toast(e.message, "bad");
  } finally {
    _addonsRegPopularityBusy = false;
  }
}

function addonsDraftFromRegistryKey(key, runtime) {
  const it = _addonsRegResults.find(x => _addonsRegKey(x) === key);
  if (!it) return;
  const opt = (it.options || []).find(o => o.runtime === runtime) || (it.options || [])[0] || {};
  if (opt.supported === false) { toast(opt.reason || "unsupported package", "bad"); return; }
  if (opt.runtime_present === false) toast(`${opt.runtime} is not installed — start will fail until it is`, "bad", 9000);
  const isRemote = opt.runtime === "remote";
  const env = {};
  for (const ev of (opt.env || [])) env[ev.name] = "";
  openAddonsEditor({
    display_name: it.name.split("/").pop(),
    namespace: it.name.split("/").pop(),
    transport: opt.transport || (isRemote ? "http" : "stdio"),
    runtime: opt.runtime || runtime || "npx",
    command: isRemote ? "" : (opt.command || "npx"),
    args: isRemote ? [] : (opt.args || []),
    url: opt.url || "",
    env,
    registry_name: it.name,
    version: it.version || "",
    source: "registry",
    enabled: true,
    auto_update: true,
    env_schema: (opt.env || []),
    dependencies: /searxng/i.test(it.name) ? [{
      id: "searxng", kind: "docker", image: "searxng/searxng:latest",
      container_port: 8080, host_port: null, env: {}, volumes: [],
      healthcheck: { path: "/search?q=test&format=json", expect: "results" },
      wires: [{ env: "SEARXNG_URL", value: "http://127.0.0.1:{host_port}" }],
      auto_start: true,
    }] : [],
  });
}


/* ---- dependency / env structured editor ---- */
function addonsEmptyEnvRow() {
  return `<div class="row" data-env-row style="gap:6px; margin-bottom:6px; align-items:center">
    <input data-env-key placeholder="KEY" style="width:190px">
    <input data-env-val placeholder="value" style="flex:1; min-width:160px">
    <span class="hint" data-env-meta></span>
    <button type="button" class="small" data-env-del>×</button>
  </div>`;
}
function addonsEmptyDepRow() {
  return `<div class="server-chip" data-dep-row style="display:block; padding:8px; margin-bottom:6px">
    <div class="row" style="gap:6px; flex-wrap:wrap; align-items:center">
      <input data-dep-id placeholder="id" value="service" style="width:110px">
      <input data-dep-image placeholder="image (e.g. searxng/searxng:latest)" style="flex:1; min-width:220px">
      <input data-dep-cport type="number" placeholder="container port" value="8080" style="width:120px">
      <input data-dep-hport type="number" placeholder="host port (auto)" style="width:140px">
      <input data-dep-health placeholder="health path" style="flex:1; min-width:180px">
      <input data-dep-wire placeholder="wire env var" style="width:130px">
      <button type="button" class="small" data-dep-del>×</button>
    </div>
  </div>`;
}
function renderAddonsEnvRows(schema, keys, values) {
  const host = $("#addons-env-rows");
  if (!host) return;
  const rows = [];
  const seen = new Set();
  const add = (name, required, secret, value) => {
    if (name && seen.has(name)) return;
    if (name) seen.add(name);
    rows.push(`<div class="row" data-env-row style="gap:6px; margin-bottom:6px; align-items:center">
      <input data-env-key placeholder="KEY" value="${escHtml(name || "")}" style="width:190px">
      <input data-env-val placeholder="${secret ? "value (blank keeps stored)" : "value"}" value="${escHtml(value || "")}" style="flex:1; min-width:160px">
      <span class="hint" data-env-meta>${required ? "required" : ""}${secret ? " · secret" : ""}</span>
      <button type="button" class="small" data-env-del>×</button>
    </div>`);
  };
  for (const sc of (schema || [])) add(sc.name, !!sc.required, !!sc.secret, "");
  for (const k of (keys || [])) add(k, false, false, "");
  for (const [k, v] of Object.entries(values || {})) add(k, false, false, v);
  host.innerHTML = rows.join("") || '<span class="hint">no variables</span>';
  host.querySelectorAll("[data-env-del]").forEach(b =>
    b.onclick = () => b.closest("[data-env-row]").remove());
}
function readAddonsEnvRows() {
  const env = {}; const schema = [];
  document.querySelectorAll("#addons-env-rows [data-env-row]").forEach(row => {
    const key = row.querySelector("[data-env-key]").value.trim();
    const val = row.querySelector("[data-env-val]").value;
    const meta = row.querySelector("[data-env-meta]").textContent;
    if (!key) return;
    if (val !== "") env[key] = val;
    schema.push({ name: key, required: meta.includes("required"),
                  secret: meta.includes("secret") });
  });
  return { env, schema };
}
function renderAddonsDepRows(deps) {
  const host = $("#addons-dep-rows");
  if (!host) return;
  host.innerHTML = (deps || []).map(d => {
    const hc = d.healthcheck || {};
    const wire = (d.wires && d.wires[0] && d.wires[0].env) || "";
    return `<div class="server-chip" data-dep-row style="display:block; padding:8px; margin-bottom:6px">
      <div class="row" style="gap:6px; flex-wrap:wrap; align-items:center">
        <input data-dep-id placeholder="id" value="${escHtml(d.id || "service")}" style="width:110px">
        <input data-dep-image placeholder="image" value="${escHtml(d.image || "")}" style="flex:1; min-width:220px">
        <input data-dep-cport type="number" placeholder="container port" value="${d.container_port || 8080}" style="width:120px">
        <input data-dep-hport type="number" placeholder="host port (auto)" value="${d.host_port || ""}" style="width:140px">
        <input data-dep-health placeholder="health path" value="${escHtml(hc.path || "")}" style="flex:1; min-width:180px">
        <input data-dep-wire placeholder="wire env var" value="${escHtml(wire)}" style="width:130px">
        <button type="button" class="small" data-dep-del>×</button>
      </div>
    </div>`;
  }).join("") || '<span class="hint">no services</span>';
  host.querySelectorAll("[data-dep-del]").forEach(b =>
    b.onclick = () => b.closest("[data-dep-row]").remove());
}
function readAddonsDepRows() {
  const out = [];
  document.querySelectorAll("#addons-dep-rows [data-dep-row]").forEach(row => {
    const image = row.querySelector("[data-dep-image]").value.trim();
    if (!image) return;
    const id = row.querySelector("[data-dep-id]").value.trim() || "service";
    const cport = Number(row.querySelector("[data-dep-cport]").value) || 8080;
    const hpRaw = row.querySelector("[data-dep-hport]").value.trim();
    const health = row.querySelector("[data-dep-health]").value.trim();
    const wire = row.querySelector("[data-dep-wire]").value.trim();
    out.push({
      id, kind: "docker", image, container_port: cport,
      host_port: hpRaw ? Number(hpRaw) : null,
      env: {}, volumes: [],
      healthcheck: health ? { path: health, expect: "results" } : {},
      wires: wire ? [{ env: wire, value: "http://127.0.0.1:{host_port}" }] : [],
      auto_start: true,
    });
  });
  return out;
}

function openAddonsEditor(server) {
  _addonsEditingId = server && server.id ? server.id : null;
  const s = server || {};
  $("#addons-modal-title").textContent = _addonsEditingId ? "Edit MCP server" : "New MCP server";
  $("#addons-f-name").value = s.display_name || s.namespace || "";
  $("#addons-f-ns").value = s.namespace || "";
  $("#addons-f-transport").value = s.transport || "stdio";
  $("#addons-f-runtime").value = s.runtime || "npx";
  $("#addons-f-enabled").checked = s.enabled !== false;
  $("#addons-f-autoupdate").checked = !!s.auto_update;
  const sandboxEl = $("#addons-f-sandbox");
  if (sandboxEl) sandboxEl.value = s.sandbox || "";
  for (const id of ["addons-f-enabled", "addons-f-autoupdate"]) {
    const el = document.getElementById(id);
    if (el) el.closest(".hw-chip")?.classList.toggle("active", el.checked);
  }
  const env = {};
  for (const k of (s.env_keys || [])) env[k] = "";
  if (s.env && typeof s.env === "object") Object.assign(env, s.env);
  const spec = {
    display_name: s.display_name || s.namespace || "",
    namespace: s.namespace || "",
    transport: s.transport || "stdio",
    runtime: s.runtime || "npx",
    command: s.command || (s.runtime === "uvx" ? "uvx" : s.runtime === "docker" ? "docker" : "npx"),
    args: s.args || [],
    cwd: s.cwd || "",
    url: s.url || "",
    env,
    enabled: s.enabled !== false,
    auto_update: !!s.auto_update,
    sandbox: s.sandbox || "",
    registry_name: s.registry_name || "",
    version: s.version || "",
    source: s.source || "manual",
    env_schema: Array.isArray(s.env_schema) ? s.env_schema : [],
    dependencies: Array.isArray(s.dependencies) ? s.dependencies : [],
  };
  renderAddonsEnvRows(Array.isArray(s.env_schema) ? s.env_schema : [],
                       s.env_keys || [], s.env || {});
  renderAddonsDepRows(Array.isArray(s.dependencies) ? s.dependencies : []);
  $("#addons-modal").classList.remove("hidden");
  const ed = addonsAceInit();
  if (ed) {
    ed.setValue(JSON.stringify(spec, null, 2), -1);
    ed.clearSelection();
    setTimeout(() => ed.resize(true), 30);
  }
  $("#addons-modal-note").textContent = _addonsEditingId
    ? "Blank env values keep the stored secret."
    : "Blank env values are ignored.";
}

function _addonsReadSpec() {
  const ed = addonsAceInit();
  const raw = ed ? ed.getValue() : "{}";
  let spec;
  try { spec = JSON.parse(raw); } catch (e) {
    toast("invalid JSON: " + e.message, "bad");
    return null;
  }
  spec.display_name = $("#addons-f-name").value.trim() || spec.display_name;
  spec.namespace = $("#addons-f-ns").value.trim() || spec.namespace;
  spec.transport = $("#addons-f-transport").value || spec.transport;
  spec.runtime = $("#addons-f-runtime").value || spec.runtime;
  spec.enabled = $("#addons-f-enabled").checked;
  spec.auto_update = $("#addons-f-autoupdate").checked;
  const sandbox = ($("#addons-f-sandbox")?.value || "").trim();
  if (sandbox) spec.sandbox = sandbox; else delete spec.sandbox;
  const envData = readAddonsEnvRows();
  spec.env = envData.env;
  spec.env_schema = envData.schema;
  spec.dependencies = readAddonsDepRows();
  return spec;
}

async function addonsSaveEditor() {
  const spec = _addonsReadSpec();
  if (!spec) return;
  if (!_addonsEditingId && spec.source === "registry") {
    const ok = await uiConfirm(
      `Install "${spec.registry_name || spec.namespace}" from the registry?\n\n` +
      "MCP servers run code on this farm box as the farm user. Only install " +
      "publishers you trust.");
    if (!ok) return;
    spec.confirmed = true;
  }
  try {
    if (_addonsEditingId) {
      await api("PATCH", `/api/addons/mcp/servers/${encodeURIComponent(_addonsEditingId)}`, spec);
    } else {
      await api("POST", "/api/addons/mcp/servers", spec);
    }
    toast("server saved", "ok");
    $("#addons-modal").classList.add("hidden");
    loadAddonsMcp();
  } catch (e) { toast(e.message, "bad"); }
}

async function addonsValidate() {
  const spec = _addonsReadSpec();
  if (!spec) return;
  try {
    const r = await api("POST", "/api/addons/mcp/validate", spec);
    $("#addons-modal-note").textContent = r.ok
      ? `OK — ${r.runtime || r.transport}${r.preview ? ": " + r.preview : ""}`
      : `Not runnable: ${r.error || "unknown error"}`;
  } catch (e) { toast(e.message, "bad"); }
}

async function _addonsTextFetch(url) {
  const headers = {};
  if (_accessKey) headers["Authorization"] = `Bearer ${_accessKey}`;
  if (_farmSession) headers["X-Farm-Session"] = _farmSession;
  const r = await fetch(url, { headers, credentials: "include", cache: "no-store" });
  if (!r.ok) throw new Error((await r.text()).slice(0, 300) || r.statusText);
  return r.text();
}

function _addonsAuthHeaders(extra) {
  const h = Object.assign({}, extra || {});
  if (_accessKey) h["Authorization"] = `Bearer ${_accessKey}`;
  if (_farmSession) h["X-Farm-Session"] = _farmSession;
  h["X-Assistant-Client"] = _assistantClientId;
  return h;
}

async function addonsBackupDownload() {
  const msg = $("#addons-backup-msg");
  try {
    const r = await fetch("/api/addons/backup.zip", {
      headers: _addonsAuthHeaders(), credentials: "include", cache: "no-store",
    });
    if (!r.ok) throw new Error((await r.text()).slice(0, 300) || r.statusText);
    const blob = await r.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "farm-addons-backup.zip";
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    if (msg) msg.textContent = "backup downloaded";
  } catch (e) {
    if (msg) msg.textContent = "backup failed: " + e.message;
    toast(e.message, "bad");
  }
}

async function addonsBackupRestore(file) {
  if (!file) return;
  const msg = $("#addons-backup-msg");
  const memory = $("#addons-backup-memory")?.checked ? "true" : "false";
  const configFlag = $("#addons-backup-config")?.checked ? "true" : "false";
  if (msg) msg.textContent = "restoring…";
  try {
    const buf = await file.arrayBuffer();
    const r = await fetch(
      `/api/addons/backup/restore?restore_memory=${memory}&restore_config=${configFlag}`, {
        method: "POST",
        headers: _addonsAuthHeaders({ "Content-Type": "application/zip" }),
        credentials: "include",
        body: buf,
      });
    const txt = await r.text();
    if (!r.ok) throw new Error(txt.slice(0, 300) || r.statusText);
    let res = {}; try { res = JSON.parse(txt); } catch (_) {}
    const n = (res.skills || []).length;
    const errs = (res.errors || []).length;
    if (msg) msg.textContent =
      `restored ${n} skill(s)` + (errs ? `, ${errs} warning(s)` : "") +
      (res.config ? ", config" : "");
    toast("restore complete", "ok");
    loadAddonsMcp();
  } catch (e) {
    if (msg) msg.textContent = "restore failed: " + e.message;
    toast(e.message, "bad");
  }
}

on("#addons-backup-download", "click", addonsBackupDownload);
on("#addons-backup-restore-btn", "click", () => $("#addons-backup-file")?.click());
on("#addons-backup-file", "change", (e) => {
  const f = e.target.files && e.target.files[0];
  if (f) addonsBackupRestore(f);
  e.target.value = "";
});

let _addonsSkillMdText = "";

async function addonsShowSkillMd() {
  try {
    const txt = await _addonsTextFetch("/api/addons/skill-md");
    _addonsSkillMdText = txt;
    const out = $("#addons-skillmd-out");
    if (out) out.textContent = txt;
    $("#addons-skillmd-modal")?.classList.remove("hidden");
  } catch (e) { toast(e.message, "bad"); }
}

function addonsDownloadSkillMd() {
  if (!_addonsSkillMdText) return;
  const blob = new Blob([_addonsSkillMdText], { type: "text/markdown" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "SKILL.md";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}

let _addonsClientsText = "";

async function addonsShowClients() {
  try {
    const txt = await _addonsTextFetch("/api/addons/clients");
    const data = JSON.parse(txt);
    const parts = ["# Farm Addons — client configuration", ""];
    if (data.url) parts.push(`Endpoint: \`${data.url}\``, "");
    for (const c of (data.clients || [])) {
      parts.push(`## ${c.name}`, "", "```" + (c.language || ""), c.snippet || "", "```", "");
    }
    if (data.note) parts.push(`> ${data.note}`);
    _addonsClientsText = parts.join("\n");
    const out = $("#addons-clients-out");
    if (out) out.textContent = _addonsClientsText;
    $("#addons-clients-modal")?.classList.remove("hidden");
  } catch (e) { toast(e.message, "bad"); }
}

function addonsDownloadClients() {
  if (!_addonsClientsText) return;
  const blob = new Blob([_addonsClientsText], { type: "text/markdown" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "farm-addons-clients.md";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}

function renderAddonsRuntimeBanner(rt) {
  const host = $("#addons-runtime-banner");
  if (!host) return;
  const required = new Set();
  for (const s of (_addonsServers || [])) {
    for (const k of [s.runtime, s.command]) {
      if (!k) continue;
      const name = String(k).split("/").pop().toLowerCase();
      if (rt[name]) required.add(name);
    }
  }
  const missing = [...required].filter(n => rt[n] && !rt[n].present);
  if (!missing.length) { host.style.display = "none"; host.innerHTML = ""; return; }
  host.style.display = "block";
  host.innerHTML =
    `<b><i class="fa-solid fa-triangle-exclamation"></i> Missing backend${missing.length > 1 ? "s" : ""}: ${missing.map(escHtml).join(", ")}</b>` +
    missing.map(n => {
      const h = (rt[n] && rt[n].hint) || {};
      const cmd = h.command || "";
      return `<div style="margin-top:4px">${escHtml(h.label || n)} — <code>${escHtml(cmd)}</code>` +
        ` <button class="small" data-copy-cmd="${escHtml(cmd)}">Copy</button>` +
        (h.url ? ` · <a href="${escHtml(h.url)}" target="_blank" rel="noopener">docs</a>` : "") + `</div>`;
    }).join("") +
    `<div style="margin-top:6px"><button class="small" id="addons-recheck-runtimes">Re-check</button></div>`;
  host.querySelectorAll("[data-copy-cmd]").forEach(b => {
    b.onclick = async () => {
      try { await copyText(b.dataset.copyCmd); toast("install command copied", "ok"); }
      catch (_) { toast("clipboard unavailable", "bad"); }
    };
  });
  const rc = $("#addons-recheck-runtimes");
  if (rc) rc.onclick = () => loadAddonsMcp();
}

let _addonCompat = null;
async function loadAddonCompatibility(tabEl) {
  if (!tabEl) return;
  let box = tabEl.querySelector(".addon-compat");
  if (!box) {
    box = document.createElement("div");
    box.className = "addon-compat hint";
    tabEl.prepend(box);
  }
  try {
    if (!_addonCompat) _addonCompat = await api("GET", "/api/addons/compatibility");
    const c = _addonCompat || {};
    const bad = (c.addons || []).filter(a => a.supported === false);
    const manual = (c.addons || []).filter(a => a.mode === "manual");
    const bits = [`<b>Compatibility</b> · ${escHtml(c.platform || "?")}/${escHtml(c.arch || "?")}`];
    if (bad.length) {
      bits.push(`<span class="status-bad">Unavailable here: ${bad.map(a => `${escHtml(a.name)} — ${escHtml(a.reason || "unsupported")}`).join("; ")}</span>`);
    }
    if (manual.length) {
      bits.push(`<span class="status-warn">Manual setup: ${manual.map(a => escHtml(a.name)).join(", ")}</span>`);
    }
    if (!bad.length && !manual.length) bits.push('<span class="status-ok">all addons available</span>');
    box.innerHTML = bits.join(" · ");
  } catch (e) {
    box.remove();
  }
}

async function loadAddonsMcp() {
  const statusEl = $("#addons-status");
  try {
    const st = await api("GET", "/api/addons/status");
    if (statusEl) statusEl.textContent = `${st.connected}/${(st.servers || []).length} running`;
    const mstats = $("#addons-mcp-stats");
    if (mstats) {
      const total = (st.servers || []).length;
      const host = String(st.endpoint || "").replace(/^https?:\/\//, "").replace(/\/mcp\/?$/, "");
      mstats.innerHTML = [
        _memStat("Servers connected", `${st.connected || 0}/${total}`, "fa-plug"),
        _memStat("Tools", st.tools || 0, "fa-wrench"),
        _memStat("Endpoint", host || "—", "fa-link"),
      ].join("");
    }
    const ep = $("#addons-endpoint-input");
    if (ep) ep.value = st.endpoint || "";
    renderAddonsRuntimes(st.runtimes || {});
    renderAddonsUpdates(st.pending_updates || []);
    const r = await api("GET", "/api/addons/mcp/servers").catch(() => ({ servers: [], status: [] }));
    _addonsServers = r.servers || [];
    renderAddonsServers(_addonsServers, r.status || st.servers || []);
    renderAddonsRuntimeBanner(st.runtimes || {});
    if (!_addonsRegLoaded && !_addonsRegBusy) loadAddonsRegistryCatalog();
  } catch (e) {
    if (statusEl) statusEl.textContent = "error";
    const host = $("#addons-servers");
    if (host) host.innerHTML = `<span class="status-bad">${escHtml(e.message)}</span>`;
  }
}

function renderAccessMcpGrid(servers, selected) {
  const grid = $("#acc-mcp-grid");
  if (!grid) return;
  accessMcpSel = new Set(selected || []);
  grid.innerHTML = (servers || []).map(s => {
    const tok = String(s.id);
    const on = accessMcpSel.has(tok);
    const name = s.display_name || s.namespace || tok;
    const sub = [];
    if (s.namespace && s.namespace !== name) sub.push(s.namespace);
    sub.push(s.transport || "stdio");
    if (s.runtime) sub.push(s.runtime);
    return `<div class="server-chip acc-model-card${on ? " sel" : ""}" data-acc-mcp="${escHtml(tok)}" title="${escHtml(name)}">
      <input type="checkbox" ${on ? "checked" : ""} tabindex="-1">
      <i class="fa-solid fa-plug chip-icon"></i>
      <span class="chip-name">${escHtml(name)}</span>
      <span class="chip-sub">${escHtml(sub.join(" · "))}</span>
    </div>`;
  }).join("") || '<span class="hint">no MCP servers yet — add one on Farm Addons → MCP</span>';
  grid.querySelectorAll("[data-acc-mcp]").forEach(card => {
    card.onclick = () => {
      const tok = card.dataset.accMcp;
      const cb = card.querySelector("input");
      if (cb.checked) { accessMcpSel.delete(tok); cb.checked = false; card.classList.remove("sel"); }
      else { accessMcpSel.add(tok); cb.checked = true; card.classList.add("sel"); }
    };
  });
}

function renderAccessSkillsGrid(items, selected) {
  const grid = $("#acc-skills-grid");
  if (!grid) return;
  accessSkillsSel = new Set(selected || []);
  grid.innerHTML = (items || []).map(s => {
    const slug = String(s.slug || s.name || "");
    const on = accessSkillsSel.has(slug);
    return `<div class="server-chip acc-model-card${on ? " sel" : ""}" data-acc-skill="${escHtml(slug)}" title="${escHtml(s.description || slug)}">
      <input type="checkbox" ${on ? "checked" : ""} tabindex="-1">
      <i class="fa-solid fa-book chip-icon"></i>
      <span class="chip-name">${escHtml(slug)}</span>
      <span class="chip-sub">${escHtml(s.description || "")}</span>
    </div>`;
  }).join("") || '<span class="hint">no skills installed yet — add one on Farm Addons → Skills</span>';
  grid.querySelectorAll("[data-acc-skill]").forEach(card => {
    card.onclick = () => {
      const slug = card.dataset.accSkill;
      const cb = card.querySelector("input");
      if (cb.checked) { accessSkillsSel.delete(slug); cb.checked = false; card.classList.remove("sel"); }
      else { accessSkillsSel.add(slug); cb.checked = true; card.classList.add("sel"); }
    };
  });
}

function renderAccessPluginsGrid(items, selected) {
  const grid = $("#acc-plugins-grid");
  if (!grid) return;
  accessPluginsSel = new Set(selected || []);
  grid.innerHTML = (items || []).map(p => {
    const id = String(p.id || "");
    const on = accessPluginsSel.has(id);
    return `<div class="server-chip acc-model-card${on ? " sel" : ""}" data-acc-plugin="${escHtml(id)}" title="${escHtml(p.name || id)}">
      <input type="checkbox" ${on ? "checked" : ""} tabindex="-1">
      <i class="fa-solid fa-plug chip-icon"></i>
      <span class="chip-name">${escHtml(p.name || id)}</span>
      <span class="chip-sub">${escHtml(id)}${p.version ? " · " + escHtml(p.version) : ""}</span>
    </div>`;
  }).join("") || '<span class="hint">no plugins installed yet — add one on Farm Addons → Plugins</span>';
  grid.querySelectorAll("[data-acc-plugin]").forEach(card => {
    card.onclick = () => {
      const id = card.dataset.accPlugin;
      const cb = card.querySelector("input");
      if (cb.checked) { accessPluginsSel.delete(id); cb.checked = false; card.classList.remove("sel"); }
      else { accessPluginsSel.add(id); cb.checked = true; card.classList.add("sel"); }
    };
  });
}

function renderAccessPromptsGrid(items, selected) {
  const grid = $("#acc-prompts-grid");
  if (!grid) return;
  accessPromptsSel = new Set(selected || []);
  grid.innerHTML = (items || []).map(p => {
    const slug = String(p.slug || "");
    const on = accessPromptsSel.has(slug);
    return `<div class="server-chip acc-model-card${on ? " sel" : ""}" data-acc-prompt="${escHtml(slug)}" title="${escHtml(p.description || p.name || slug)}">
      <span class="chip-name">${escHtml(p.name || slug)}</span>
      <span class="chip-sub">${escHtml(slug)}</span></div>`;
  }).join("") || '<span class="hint">No prompts installed.</span>';
  grid.querySelectorAll("[data-acc-prompt]").forEach(el => {
    el.onclick = () => {
      const slug = el.dataset.accPrompt;
      if (accessPromptsSel.has(slug)) accessPromptsSel.delete(slug);
      else accessPromptsSel.add(slug);
      el.classList.toggle("sel", accessPromptsSel.has(slug));
    };
  });
}

function renderAccessQdrantGrid(items, selected) {
  const grid = $("#acc-qdrant-grid");
  if (!grid) return;
  accessQdrantSel = new Set(selected || []);
  grid.innerHTML = (items || []).map(n => {
    const name = String(n);
    const on = accessQdrantSel.has(name);
    return `<div class="server-chip acc-model-card${on ? " sel" : ""}" data-acc-qdrant="${escHtml(name)}">
      <input type="checkbox" ${on ? "checked" : ""} tabindex="-1">
      <i class="fa-solid fa-database chip-icon"></i>
      <span class="chip-name">${escHtml(name)}</span>
    </div>`;
  }).join("") || '<span class="hint">No collections yet — create one on Farm Addons → RAG</span>';
  grid.querySelectorAll("[data-acc-qdrant]").forEach(card => {
    card.onclick = () => {
      const name = card.dataset.accQdrant;
      const cb = card.querySelector("input");
      if (cb.checked) { accessQdrantSel.delete(name); cb.checked = false; card.classList.remove("sel"); }
      else { accessQdrantSel.add(name); cb.checked = true; card.classList.add("sel"); }
    };
  });
}

function syncMemoryAccessChips() {
  const restricted = $("#acc-memory-restrict")?.value === "true";
  document.querySelectorAll("#chips-memory-access .hw-chip").forEach(b =>
    b.classList.toggle("active", b.dataset.value === (restricted ? "selected" : "all")));
  const grid = $("#acc-memory-grid");
  if (grid) {
    grid.style.opacity = restricted ? "1" : "0.5";
    grid.style.pointerEvents = restricted ? "" : "none";
  }
}

function renderAccessMemoryGrid(pools, selected) {
  const grid = $("#acc-memory-grid");
  if (!grid) return;
  accessMemorySel = new Set(selected || []);
  grid.innerHTML = (pools || []).map(p => {
    const on = accessMemorySel.has(p.id);
    const icon = p.kind === "obsidian" ? "fa-brain" : "fa-database";
    return `<div class="server-chip acc-model-card${on ? " sel" : ""}" data-acc-pool="${escHtml(p.id)}" title="${escHtml(p.id)}">
      <input type="checkbox" ${on ? "checked" : ""} tabindex="-1">
      <i class="fa-solid ${icon} chip-icon"></i>
      <span class="chip-name">${escHtml(p.label || p.id)}</span>
    </div>`;
  }).join("") || '<span class="hint">No memory pools yet — install Qdrant or Obsidian.</span>';
  grid.querySelectorAll("[data-acc-pool]").forEach(card => {
    card.onclick = () => {
      const id = card.dataset.accPool;
      const cb = card.querySelector("input");
      if (cb.checked) { accessMemorySel.delete(id); cb.checked = false; card.classList.remove("sel"); }
      else { accessMemorySel.add(id); cb.checked = true; card.classList.add("sel"); }
    };
  });
}

const _addonsRegApplyDebounced = (() => {
  let t = null;
  return () => { clearTimeout(t); t = setTimeout(() => applyAddonsRegistryFilters(true), 180); };
})();
on("#addons-reg-q", "input", _addonsRegApplyDebounced);
on("#addons-reg-q", "keydown", (e) => {
  if (e.key === "Enter") {
    applyAddonsRegistryFilters(true);
    addonsRegistryServerSearchFallback(
      ($("#addons-reg-q")?.value || "").trim().toLowerCase());
  }
});
setupAddonsFilters();
on("#addons-reg-pagesize", "change", () => {
  _addonsRegPageSize = Number($("#addons-reg-pagesize")?.value) || 20;
  applyAddonsRegistryFilters(false);
});
on("#addons-reg-refresh", "click", () => {
  _addonsRegResults = [];
  _addonsRegServerSearches.clear();
  _addonsRegLoaded = false;
  loadAddonsRegistryCatalog(true);
});
on("#addons-custom-new", "click", () => openAddonsEditor(null));
on("#addons-env-add", "click", () => {
  const host = $("#addons-env-rows");
  if (!host) return;
  if (!host.querySelector("[data-env-row]")) host.innerHTML = "";
  host.insertAdjacentHTML("beforeend", addonsEmptyEnvRow());
  const row = host.lastElementChild;
  row?.querySelector("[data-env-del]")?.addEventListener("click", () => row.remove());
});
on("#addons-dep-add", "click", () => {
  const host = $("#addons-dep-rows");
  if (!host) return;
  if (!host.querySelector("[data-dep-row]")) host.innerHTML = "";
  host.insertAdjacentHTML("beforeend", addonsEmptyDepRow());
  const row = host.lastElementChild;
  row?.querySelector("[data-dep-del]")?.addEventListener("click", () => row.remove());
});
on("#addons-modal-close", "click", () => $("#addons-modal").classList.add("hidden"));
on("#addons-modal-backdrop", "click", () => $("#addons-modal").classList.add("hidden"));
on("#addons-save", "click", addonsSaveEditor);
on("#addons-validate", "click", addonsValidate);
on("#addons-copy-endpoint", "click", async () => {
  try { await copyText($("#addons-endpoint-input").value); toast("endpoint copied", "ok"); }
  catch (_) { toast("clipboard unavailable", "bad"); }
});
on("#addons-skillmd-btn", "click", addonsShowSkillMd);
on("#addons-skillmd-close", "click", () => $("#addons-skillmd-modal")?.classList.add("hidden"));
on("#addons-skillmd-backdrop", "click", () => $("#addons-skillmd-modal")?.classList.add("hidden"));
on("#addons-skillmd-copy", "click", async () => {
  try { await copyText(_addonsSkillMdText); toast("SKILL.md copied", "ok"); }
  catch (_) { toast("clipboard unavailable", "bad"); }
});
on("#addons-skillmd-download", "click", addonsDownloadSkillMd);
on("#addons-clients-btn", "click", addonsShowClients);
on("#addons-clients-close", "click", () => $("#addons-clients-modal")?.classList.add("hidden"));
on("#addons-clients-backdrop", "click", () => $("#addons-clients-modal")?.classList.add("hidden"));
on("#addons-clients-copy", "click", async () => {
  try { await copyText(_addonsClientsText); toast("client config copied", "ok"); }
  catch (_) { toast("clipboard unavailable", "bad"); }
});
on("#addons-clients-download", "click", addonsDownloadClients);
on("#addons-logs-close", "click", () => $("#addons-logs-modal").classList.add("hidden"));
on("#addons-logs-backdrop", "click", () => $("#addons-logs-modal").classList.add("hidden"));

/* ===================== Farm Addons · Skills ===================== */
let _addonsSkillViewSlug = "";
let _addonsSkillsClientsText = "";
let _addonsSkillViewText = "";
let _addonsSkillsList = [];

function addonsSkillsMsg(text, kind) {
  const el = $("#addons-skills-msg");
  if (!el) return;
  el.textContent = text || "";
  el.className = kind === "bad" ? "status-bad" : "hint";
}

function _fmtBytes(n) {
  n = Number(n) || 0;
  if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
  if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
  return n + " B";
}

function renderAddonsSkills(list) {
  const host = $("#addons-skills-list");
  if (!host) return;
  if (!list.length) {
    host.innerHTML = '<span class="hint">No skills installed yet — install from a URL, upload a zip, or add one.</span>';
    return;
  }
  host.innerHTML = list.map(s => `
    <div class="skill-card">
      <div class="mcp-row">
        <div class="addon-hero-icon" style="width:34px;height:34px;font-size:15px"><i class="fa-solid fa-book"></i></div>
        <div style="flex:1;min-width:0">
          <div class="mcp-row" style="gap:8px">
            <b>${escHtml(s.name)}</b>
            <span class="hint">${escHtml(s.slug)}</span>
            <span class="addon-chip">${s.files} files</span>
            <span class="addon-chip">${_fmtBytes(s.size)}</span>
            ${s.builtin ? '<span class="addon-chip">built-in · read-only</span>' : ''}
          </div>
          <div class="hint" style="margin-top:2px">${escHtml(s.description || "")}</div>
        </div>
        <div style="display:flex;gap:6px">
          <button class="small" data-skill-view="${escHtml(s.slug)}"><i class="fa-solid fa-eye"></i> View</button>
          ${s.builtin ? '' : `<button class="small danger" data-skill-del="${escHtml(s.slug)}"><i class="fa-solid fa-trash"></i> Delete</button>`}
        </div>
      </div>
    </div>
  `).join("");
  host.querySelectorAll("[data-skill-view]").forEach(b => {
    b.onclick = () => addonsSkillView(b.dataset.skillView);
  });
  host.querySelectorAll("[data-skill-del]").forEach(b => {
    b.onclick = async () => {
      if (!await uiConfirm(`Delete skill '${b.dataset.skillDel}'?`)) return;
      try {
        await api("DELETE", `/api/addons/skills/${encodeURIComponent(b.dataset.skillDel)}`);
        toast("deleted", "ok"); loadAddonsSkills();
      } catch (e) { toast(e.message, "bad"); }
    };
  });
}

let _addonsPluginCatalog = [];
let _addonsPluginsInstalled = [];
let _addonsPluginInstalling = new Set();

function renderAddonsPlugins(list) {
  const host = $("#addons-plugins-list");
  if (!host) return;
  if (!list.length) {
    host.innerHTML = '<span class="hint">No plugins installed yet — install from a URL, upload a zip, import a path, or use the registry.</span>';
    return;
  }
  host.innerHTML = list.map((x) => `
    <div class="skill-card">
      <div class="mcp-row">
        <div class="addon-hero-icon" style="width:34px;height:34px;font-size:15px"><i class="fa-solid fa-plug"></i></div>
        <div style="flex:1;min-width:0">
          <div class="mcp-row" style="gap:8px; flex-wrap:wrap">
            <b>${escHtml(x.name || x.id)}</b>
            <span class="hint">${escHtml(x.id)}</span>
            ${x.version ? `<span class="addon-chip">${escHtml(x.version)}</span>` : ""}
            <span class="addon-chip">${escHtml(x.format || "farm")}</span>
            <span class="addon-chip">${x.enabled === false ? "disabled" : "enabled"}</span>
            <span class="addon-chip">timeout ${Number(x.timeout_ms) || 60000}ms</span>
            ${x.package ? `<span class="hint">${escHtml(x.package)}</span>` : ""}
          </div>
        </div>
        <div style="display:flex;gap:6px">
          <a class="small" href="/api/addons/plugins/${encodeURIComponent(x.id)}/download" download><i class="fa-solid fa-download"></i> Download</a>
          <button class="small danger" data-plugin-uninstall="${escHtml(x.id)}"><i class="fa-solid fa-trash"></i> Uninstall</button>
        </div>
      </div>
    </div>`).join("");
}

function renderAddonsPluginStats(list) {
  const host = $("#addons-plugins-stats");
  if (!host) return;
  const enabled = list.filter((x) => x.enabled !== false).length;
  const npm = list.filter((x) => x.package).length;
  host.innerHTML = [
    _memStat("Installed plugins", list.length, "fa-plug"),
    _memStat("Enabled", enabled, "fa-circle-check"),
    _memStat("npm packages", npm, "fa-download"),
    _memStat("Registry entries", _addonsPluginCatalog.length || "…", "fa-store"),
  ].join("");
}

async function loadAddonsPlugins() {
  const host = $("#addons-plugins-list");
  if (host) host.innerHTML = '<span class="hint">loading…</span>';
  try {
    const p = await api("GET", "/api/addons/plugins");
    const list = p.plugins || [];
    _addonsPluginsInstalled = list;
    const status = $("#addons-plugins-status");
    if (status) status.textContent = `${list.length} installed`;
    const dir = $("#addons-plugins-dir");
    if (dir) dir.textContent = p.dir ? "Store: " + p.dir : "";
    renderAddonsPlugins(list);
    renderAddonsPluginStats(list);
    const c = await api("GET", "/api/addons/commands");
    const ta = $("#addons-commands-json");
    if (ta) ta.value = JSON.stringify(c.commands || [], null, 2);
    loadAddonsPluginCatalog(false);
  } catch (e) {
    if (host) host.innerHTML = `<span class="status-bad">${escHtml(e.message || e)}</span>`;
  }
}

let _addonsPluginFilter = "";
let _addonsPluginCompat = "";
let _addonsPluginPage = 1;
let _addonsPluginPageSize = 20;

function renderAddonsPluginFilters() {
  const host = $("#addons-plugins-reg-filters");
  if (!host) return;
  const counts = new Map();
  for (const x of (_addonsPluginCatalog || [])) {
    for (const t of (x.tags || [])) counts.set(t, (counts.get(t) || 0) + 1);
  }
  const tags = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, 12).map((x) => x[0]);
  if (_addonsPluginFilter && !tags.includes(_addonsPluginFilter) &&
      !["", "__npm", "__source"].includes(_addonsPluginFilter)) {
    _addonsPluginFilter = "";
  }
  const chip = (value, label, count) => {
    const active = _addonsPluginFilter === value ? " active" : "";
    return `<button type="button" class="hw-chip${active}" data-plugin-filter="${escHtml(value)}">${escHtml(label)}${count === undefined ? "" : ` <span class="hint">${count}</span>`}</button>`;
  };
  const npmCount = (_addonsPluginCatalog || []).filter((x) => x.npm).length;
  const srcCount = (_addonsPluginCatalog || []).length - npmCount;
  host.innerHTML =
    `<div class="addons-filter-chips"><span class="addons-filter-label"><i class="fa-solid fa-download"></i> Install</span>` +
      `<span class="filter-seg">${chip("", "any")}${chip("__npm", "npm", npmCount)}${chip("__source", "source only", srcCount)}</span></div>` +
    `<div class="addons-filter-chips"><span class="addons-filter-label"><i class="fa-solid fa-tags"></i> Tag</span>` +
      `<span class="filter-seg">${chip("", "all")}${tags.map((t) => chip(t, t, counts.get(t))).join("")}</span></div>` +
    `<div class="addons-filter-chips"><span class="addons-filter-label"><i class="fa-solid fa-circle-check"></i> Compatibility</span>` +
      `<span class="filter-seg">` +
      ["", "likely", "partial"].map((v) => {
        const label = v || "any";
        const n = v ? (_addonsPluginCatalog || []).filter((x) => x.compat === v).length : undefined;
        const active = _addonsPluginCompat === v ? " active" : "";
        return `<button type="button" class="hw-chip${active}" data-plugin-compat="${v}">${label}${n === undefined ? "" : ` <span class="hint">${n}</span>`}</button>`;
      }).join("") + `</span></div>`;
}

async function loadAddonsPluginCatalog(force) {
  const host = $("#addons-plugins-reg-results");
  if (host && force) host.innerHTML = '<span class="hint">refreshing catalog…</span>';
  try {
    const r = await api("GET", "/api/addons/plugins/catalog" + (force ? "?refresh=1" : ""));
    _addonsPluginCatalog = r.plugins || [];
    _addonsPluginPage = 1;
    renderAddonsPluginFilters();
    renderAddonsPluginCatalog();
  } catch (e) {
    if (host) host.innerHTML = `<span class="status-bad">${escHtml(e.message || e)}</span>`;
  }
}

function renderAddonsPluginCatalog() {
  const host = $("#addons-plugins-reg-results");
  if (!host) return;
  const q = ($("#addons-plugins-reg-q")?.value || "").toLowerCase().trim();
  const filter = _addonsPluginFilter;
  const compat = _addonsPluginCompat;
  const rows = (_addonsPluginCatalog || []).filter((x) => {
    if (x.compat === "unsupported") return false;
    if (q && !(x.name + " " + x.description + " " + (x.tags || []).join(" "))
        .toLowerCase().includes(q)) return false;
    if (compat && x.compat !== compat) return false;
    if (filter === "__npm" && !x.npm) return false;
    if (filter === "__source" && x.npm) return false;
    if (filter && !["__npm", "__source"].includes(filter) &&
        !(x.tags || []).includes(filter)) return false;
    return true;
  });
  const size = _addonsPluginPageSize;
  const pages = Math.max(1, Math.ceil(rows.length / size));
  if (_addonsPluginPage > pages) _addonsPluginPage = pages;
  const startIdx = (Math.max(1, _addonsPluginPage) - 1) * size;
  const pageRows = rows.slice(startIdx, startIdx + size);
  const count = $("#addons-plugins-reg-count");
  if (count) {
    const start = rows.length ? startIdx + 1 : 0;
    const end = rows.length ? Math.min(startIdx + size, rows.length) : 0;
    count.textContent = rows.length
      ? `${start.toLocaleString()}–${end.toLocaleString()} of ${rows.length.toLocaleString()} supported plugins`
      : "0 supported plugins";
  }
  const stats = $("#addons-plugins-stats");
  if (stats) {
    const stat = stats.querySelector(".mem-stat:last-child .v");
    if (stat) stat.textContent = _addonsPluginCatalog.length;
  }
  renderAddonsPluginPager(pages);
  if (!rows.length) { host.innerHTML = '<span class="hint">no matching plugins</span>'; return; }
  host.innerHTML = pageRows.map((x) => {
    const badges = [x.npm ? "npm" : "", ...(x.tags || [])].filter(Boolean)
      .slice(0, 5).map((t) => `<span class="serving-ind">${escHtml(t)}</span>`).join(" ");
    const pkgs = new Set(_addonsPluginsInstalled.map((p) =>
      String(p.package || "").toLowerCase()));
    const ids = new Set(_addonsPluginsInstalled.map((p) =>
      String(p.id || "").toLowerCase()));
    const installed = x.npm && (pkgs.has(String(x.npm).toLowerCase()) ||
      ids.has(String(x.id || "").toLowerCase()));
    const busy = x.npm && _addonsPluginInstalling.has(x.npm);
    const install = installed
      ? '<span class="serving-ind"><i class="fa-solid fa-circle-check"></i> installed</span>'
      : (x.npm
        ? `<button class="small" data-plugin-catalog-install="${escHtml(x.npm)}" ${busy ? "disabled" : ""}>` +
          (busy ? '<i class="fa-solid fa-spinner fa-spin"></i> Installing…'
                : '<i class="fa-solid fa-download"></i> Install') + '</button>'
        : '<span class="hint">no npm package</span>');
    return `<div class="server-chip" style="display:block; margin-bottom:6px; padding:8px 10px">
      <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap">
        <b>${escHtml(x.name)}</b>
        <span class="hint">${escHtml(x.id)}</span>
        ${badges}
        <span class="serving-ind" title="${escHtml(x.compat_reason || "")}" style="color:${x.compat === "likely" ? "var(--ok)" : x.compat === "partial" ? "var(--warn)" : "var(--bad)"}">${escHtml(x.compat || "likely")}</span>
        <span style="flex:1"></span>
        ${install}
        ${x.repo ? `<a class="small" href="${escHtml(x.repo)}" target="_blank" rel="noopener">open</a>` : ""}
      </div>
      <div class="hint" style="margin-top:4px">${escHtml((x.tagline || x.description || "").slice(0, 300))}</div>
    </div>`;
  }).join("");
}

function renderAddonsPluginPager(pages) {
  const host = $("#addons-plugins-reg-pager");
  if (!host) return;
  const cur = _addonsPluginPage;
  const nums = [];
  const push = (n) => { if (!nums.includes(n)) nums.push(n); };
  push(1);
  for (let n = cur - 2; n <= cur + 2; n++) if (n >= 1 && n <= pages) push(n);
  push(pages);
  nums.sort((a, b) => a - b);
  const bits = [];
  bits.push(`<button class="small" data-plugin-page="${cur - 1}" ${cur <= 1 ? "disabled" : ""}>Prev</button>`);
  let prev = 0;
  for (const n of nums) {
    if (prev && n - prev > 1) bits.push('<span class="hint">…</span>');
    bits.push(`<button class="small" data-plugin-page="${n}" ${n === cur ? 'style="background:var(--accent-dim);color:var(--accent);border-color:var(--accent)"' : ""}>${n.toLocaleString()}</button>`);
    prev = n;
  }
  bits.push(`<button class="small" data-plugin-page="${cur + 1}" ${cur >= pages ? "disabled" : ""}>Next</button>`);
  host.innerHTML = pages > 1 ? bits.join("") : "";
}

async function addonsPluginInstall(payload, label) {
  const msg = $("#addons-plugins-msg");
  const pkg = payload.package || "";
  if (pkg) _addonsPluginInstalling.add(pkg);
  if (msg) msg.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Installing ' +
    escHtml(label || "plugin") + '…';
  renderAddonsPluginCatalog();
  try {
    await api("POST", "/api/addons/plugins/install", payload);
    if (msg) msg.innerHTML = '<i class="fa-solid fa-circle-check"></i> Installed ' +
      escHtml(label || "plugin") + '.';
    await loadAddonsPlugins();
  } catch (e) {
    if (msg) msg.textContent = "Install failed: " + (e.message || e);
  } finally {
    if (pkg) _addonsPluginInstalling.delete(pkg);
    renderAddonsPluginCatalog();
  }
}

async function addonsPluginClients() {
  try {
    const r = await api("GET", "/api/addons/plugins/client-config");
    const out = $("#addons-plugins-clients-out");
    if (out) out.textContent = r.text || "";
    $("#addons-plugins-clients-modal")?.classList.remove("hidden");
  } catch (e) { toast(e.message || "client config failed", "bad"); }
}

async function loadAddonsSkills() {
  const statusEl = $("#addons-skills-status");
  try {
    const r = await api("GET", "/api/addons/skills");
    const list = r.skills || [];
    _addonsSkillsList = list;
    if (statusEl) statusEl.textContent = `${list.length} skill${list.length === 1 ? "" : "s"}`;
    const sstats = $("#addons-skills-stats");
    if (sstats) {
      const totalFiles = list.reduce((a, s2) => a + (Number(s2.files) || 0), 0);
      sstats.innerHTML = [
        _memStat("Installed skills", list.length, "fa-book"),
        _memStat("Files", totalFiles, "fa-file-lines"),
        _memStat("Served at", (r.skills_url || "/skills"), "fa-link"),
      ].join("");
    }
    const store = $("#addons-skills-store");
    if (store) {
      store.textContent = r.dir
        ? `Store: ${r.dir}${r.repo ? " · git repo: " + r.repo : ""}`
        : "";
    }
    const serveUrl = location.origin + (r.skills_url || "/skills");
    _skillsScopedUrl = r.skills_scoped_url ? (location.origin + r.skills_scoped_url) : null;
    const serveInput = $("#addons-skills-serve-url");
    if (serveInput) serveInput.value = serveUrl;
    const snippetEl = $("#addons-skills-snippet");
    if (snippetEl) snippetEl.textContent = JSON.stringify({ skills: [_skillsScopedUrl || serveUrl] }, null, 2);
    renderAddonsSkills(list);
    loadSkillsIndex();
  } catch (e) {
    if (statusEl) statusEl.textContent = "error";
    const host = $("#addons-skills-list");
    if (host) host.innerHTML = `<span class="status-bad">${escHtml(e.message)}</span>`;
  }
}

async function addonsSkillView(slug) {
  try {
    const r = await api("GET", `/api/addons/skills/${encodeURIComponent(slug)}`);
    _addonsSkillViewSlug = slug;
    _addonsSkillViewText = r.content || "";
    const del = $("#addons-skill-view-delete");
    if (del) {
      const ro = !!r.builtin;
      del.classList.toggle("hidden", ro);
      del.disabled = ro;
    }
    const name = (r.meta && r.meta.name) || slug;
    $("#addons-skill-view-title").innerHTML = `<i class="fa-solid fa-book"></i> ${escHtml(name)}`;
    renderMarkdownBlock($("#addons-skill-view-out"), _addonsSkillViewText);
    $("#addons-skill-view-modal").classList.remove("hidden");
  } catch (e) { toast(e.message, "bad"); }
}

async function addonsInstallSkill(kind) {
  const url = kind === "path" ? "" : ($("#addons-skills-url")?.value || "").trim();
  const path = kind === "path" ? ($("#addons-skills-path")?.value || "").trim() : "";
  if (!url && !path) { addonsSkillsMsg("Enter a URL or a local path.", "bad"); return; }
  addonsSkillsMsg("installing…");
  try {
    const r = await api("POST", "/api/addons/skills/install", url ? { url } : { path });
    const errs = r.errors || [];
    addonsSkillsMsg(
      `installed: ${(r.installed || []).join(", ") || "none"}` +
      (errs.length ? " · errors: " + errs.join("; ") : ""),
      errs.length ? "bad" : "");
    loadAddonsSkills();
  } catch (e) { addonsSkillsMsg(e.message, "bad"); }
}

async function addonsUploadSkill(file) {
  if (!file) return;
  addonsSkillsMsg("uploading…");
  try {
    const buf = await file.arrayBuffer();
    const headers = { "Content-Type": "application/zip" };
    if (_accessKey) headers["Authorization"] = `Bearer ${_accessKey}`;
    const r = await fetch(
      `/api/addons/skills/upload?filename=${encodeURIComponent(file.name)}`,
      { method: "POST", headers, body: buf });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || "upload failed");
    const errs = j.errors || [];
    addonsSkillsMsg(
      `installed: ${(j.installed || []).join(", ") || "none"}` +
      (errs.length ? " · errors: " + errs.join("; ") : ""),
      errs.length ? "bad" : "");
    loadAddonsSkills();
  } catch (e) { addonsSkillsMsg(e.message, "bad"); }
}

async function addonsExportSkills() {
  try {
    const headers = {};
    if (_accessKey) headers["Authorization"] = `Bearer ${_accessKey}`;
    const r = await fetch("/api/addons/skills/export.zip", { headers });
    if (!r.ok) throw new Error((await r.text()).slice(0, 200) || r.statusText);
    const blob = await r.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "farm-addons-skills.zip";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
    toast("skills pack downloaded", "ok");
  } catch (e) { toast(e.message, "bad"); }
}

async function addonsCreateSkill() {
  const name = ($("#addons-skill-name")?.value || "").trim();
  const description = ($("#addons-skill-desc")?.value || "").trim();
  const body = ($("#addons-skill-body")?.value || "");
  const license = ($("#addons-skill-license")?.value || "").trim();
  const msg = $("#addons-skill-create-msg");
  if (!name || !description) { if (msg) msg.textContent = "name and description are required"; return; }
  try {
    await api("POST", "/api/addons/skills", { name, description, body, license });
    $("#addons-skill-create-modal").classList.add("hidden");
    for (const sel of ["#addons-skill-name", "#addons-skill-desc",
                       "#addons-skill-body", "#addons-skill-license"]) {
      const el = $(sel); if (el) el.value = "";
    }
    toast("skill created", "ok");
    loadAddonsSkills();
  } catch (e) { if (msg) msg.textContent = e.message; }
}

on("#addons-plugins-upload", "click", () => $("#addons-plugins-file")?.click());
on("#addons-plugins-file", "change", async () => {
  const f = $("#addons-plugins-file")?.files?.[0];
  const msg = $("#addons-plugins-msg");
  if (!f) return;
  const fd = new FormData();
  fd.append("file", f);
  try {
    const r = await fetch("/api/addons/plugins/import", {
      method: "POST", credentials: "include", body: fd,
      headers: _addonsAuthHeaders(),
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    if (msg) msg.textContent = "Plugin installed.";
    const inp = $("#addons-plugins-file"); if (inp) inp.value = "";
    await loadAddonsPlugins();
  } catch (e) { if (msg) msg.textContent = "Upload failed: " + (e.message || e); }
});
on("#addons-plugins-install-url", "click", () => {
  const url = ($("#addons-plugins-url")?.value || "").trim();
  if (url) addonsPluginInstall({ url }, url);
});
on("#addons-plugins-import-path", "click", () => {
  const path = ($("#addons-plugins-path")?.value || "").trim();
  if (path) addonsPluginInstall({ path }, path);
});
on("#addons-plugins-install-npm", "click", () => {
  const pkg = ($("#addons-plugins-npm")?.value || "").trim();
  if (pkg) addonsPluginInstall({ package: pkg }, pkg);
});
on("#addons-plugins-reg-refresh", "click", () => { _addonsPluginPage = 1; loadAddonsPluginCatalog(true); });
on("#addons-plugins-reg-filters", "click", (ev) => {
  const c = ev.target.closest("[data-plugin-compat]");
  if (c) {
    _addonsPluginCompat = c.dataset.pluginCompat || "";
    _addonsPluginPage = 1;
    renderAddonsPluginFilters();
    renderAddonsPluginCatalog();
    return;
  }
  const b = ev.target.closest("[data-plugin-filter]");
  if (!b) return;
  _addonsPluginFilter = b.dataset.pluginFilter || "";
  _addonsPluginPage = 1;
  renderAddonsPluginFilters();
  renderAddonsPluginCatalog();
});
on("#addons-plugins-reg-q", "input", () => { _addonsPluginPage = 1; renderAddonsPluginCatalog(); });
on("#addons-plugins-reg-pagesize", "change", () => {
  _addonsPluginPageSize = Number($("#addons-plugins-reg-pagesize")?.value) || 20;
  _addonsPluginPage = 1;
  renderAddonsPluginCatalog();
});
on("#addons-plugins-reg-pager", "click", (ev) => {
  const b = ev.target.closest("[data-plugin-page]");
  if (!b || b.disabled) return;
  const n = Number(b.dataset.pluginPage);
  if (!n || n < 1) return;
  _addonsPluginPage = n;
  renderAddonsPluginCatalog();
});
on("#addons-plugins-reg-results", "click", (ev) => {
  const b = ev.target.closest("[data-plugin-catalog-install]");
  if (b) addonsPluginInstall({ package: b.dataset.pluginCatalogInstall },
                              b.dataset.pluginCatalogInstall);
});
on("#addons-plugins-list", "click", async (ev) => {
  const b = ev.target.closest("[data-plugin-uninstall]");
  if (b) {
    const id = b.dataset.pluginUninstall;
    if (!await uiConfirm(`Uninstall plugin '${id}'?`)) return;
    api("DELETE", "/api/addons/plugins/" + encodeURIComponent(id))
      .then(() => { toast("plugin uninstalled", "ok"); loadAddonsPlugins(); })
      .catch((e) => toast(e.message || "uninstall failed", "bad"));
  }
});
on("#addons-plugins-clients-btn", "click", addonsPluginClients);
on("#addons-plugins-clients-close", "click", () => $("#addons-plugins-clients-modal")?.classList.add("hidden"));
on("#addons-plugins-clients-backdrop", "click", () => $("#addons-plugins-clients-modal")?.classList.add("hidden"));
on("#addons-plugins-clients-copy", "click", () => copyText($("#addons-plugins-clients-out")?.textContent || ""));
on("#addons-commands-save", "click", async () => {
  const msg = $("#addons-commands-msg");
  try {
    const data = JSON.parse($("#addons-commands-json")?.value || "[]");
    if (!Array.isArray(data)) throw new Error("JSON must be an array");
    await api("PUT", "/api/addons/commands", { commands: data });
    if (msg) msg.textContent = "Saved.";
    await loadAddonsPlugins();
  } catch (e) { if (msg) msg.textContent = "Save failed: " + (e.message || e); }
});
async function loadAddonsPrompts() {
  const msg = $("#addons-prompts-msg");
  if (msg) msg.textContent = "";
  try {
    const r = await api("GET", "/api/addons/prompts");
    const items = r.prompts || [];
    const host = $("#addons-prompts-list");
    if (host) {
      host.innerHTML = items.length ? items.map(p => `
        <div class="card" style="margin:8px 0; padding:10px 12px">
          <div class="row" style="align-items:flex-start; gap:10px; flex-wrap:wrap">
            <div style="flex:1; min-width:220px">
              <b>${escHtml(p.name || p.slug)}</b>
              <div class="hint">${escHtml(p.description || "")}</div>
              <div class="hint"><code>/${escHtml(p.slug)}</code>${p.source ? " · " + escHtml(p.source) : ""}</div>
            </div>
            <button class="small" data-prompt-del="${escHtml(p.slug)}"><i class="fa-solid fa-trash"></i></button>
          </div>
        </div>`).join("") : '<span class="hint">No prompts installed yet.</span>';
      host.querySelectorAll("[data-prompt-del]").forEach(b => b.onclick = async () => {
        if (!confirm("Delete prompt " + b.dataset.promptDel + "?")) return;
        try { await api("DELETE", "/api/addons/prompts/" + encodeURIComponent(b.dataset.promptDel)); toast("prompt deleted", "ok"); loadAddonsPrompts(); }
        catch (e) { toast(e.message || "delete failed", "bad"); }
      });
    }
  } catch (e) {
    if (msg) msg.textContent = e.message || "could not load prompts";
  }
  loadPromptCatalog();
}

const _promptCat = {page: 1, q: "", category: "", sort: "new", perPage: 20};
let _promptCatLoaded = false;

async function loadPromptCatalog(refresh = false) {
  try {
    const qs = new URLSearchParams({
      page: String(_promptCat.page), per_page: String(_promptCat.perPage),
      q: _promptCat.q, category: _promptCat.category, sort: _promptCat.sort,
    });
    if (refresh) qs.set("refresh", "true");
    const c = await api("GET", "/api/addons/prompts/catalog?" + qs.toString());
    const host = $("#addons-prompts-catalog");
    const catSel = $("#addons-prompts-cat-category");
    if (catSel && !_promptCatLoaded) {
      catSel.innerHTML = '<option value="">all categories</option>' +
        (c.categories || []).map(x => `<option value="${escHtml(x)}">${escHtml(x)}</option>`).join("");
      _promptCatLoaded = true;
    }
    if (host) {
      host.innerHTML = (c.prompts || []).map(p => {
        const badges = [p.category, p.industry, p.usecase, p.source]
          .filter(Boolean)
          .map(x => `<span class="serving-ind">${escHtml(x)}</span>`).join(" ");
        return `<div class="server-chip" style="display:block; margin-bottom:6px; padding:8px 10px">
          <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap">
            <b>${escHtml(p.name || p.id)}</b>
            ${badges}
            <span style="flex:1"></span>
            <button class="small" data-prompt-install="${escHtml(p.id)}">Install</button>
          </div>
          <div class="hint" style="margin-top:4px">${escHtml((p.description || "").slice(0, 320))}</div>
        </div>`;
      }).join("") || '<span class="hint">No matching prompts.</span>';
      host.querySelectorAll("[data-prompt-install]").forEach(b => b.onclick = async () => {
        try { await api("POST", "/api/addons/prompts/install", {id: b.dataset.promptInstall}); toast("prompt installed", "ok"); loadAddonsPrompts(); }
        catch (e) { toast(e.message || "install failed", "bad"); }
      });
    }
    const total = Number(c.count || 0);
    const size = Number(c.per_page || _promptCat.perPage || 20);
    const cur = Math.max(1, Number(c.page || 1));
    const pages = Math.max(1, Number(c.pages || 1));
    const start = total ? (cur - 1) * size + 1 : 0;
    const end = total ? Math.min(start + size - 1, total) : 0;
    if ($("#addons-prompts-cat-count")) $("#addons-prompts-cat-count").textContent = total
      ? `${start.toLocaleString()}–${end.toLocaleString()} of ${total.toLocaleString()} prompts`
      : "0 prompts";
    const pager = $("#addons-prompts-cat-pager");
    if (pager) {
      const nums = [];
      const push = (n) => { if (!nums.includes(n)) nums.push(n); };
      push(1);
      for (let n = cur - 2; n <= cur + 2; n++) if (n >= 1 && n <= pages) push(n);
      push(pages);
      nums.sort((a, b) => a - b);
      const bits = [`<button class="small" data-pcat-page="${cur - 1}" ${cur <= 1 ? "disabled" : ""}>Prev</button>`];
      let prev = 0;
      for (const n of nums) {
        if (prev && n - prev > 1) bits.push('<span class="hint">…</span>');
        bits.push(`<button class="small" data-pcat-page="${n}" ${n === cur ? 'style="background:var(--accent-dim);color:var(--accent);border-color:var(--accent)"' : ""}>${n.toLocaleString()}</button>`);
        prev = n;
      }
      bits.push(`<button class="small" data-pcat-page="${cur + 1}" ${cur >= pages ? "disabled" : ""}>Next</button>`);
      pager.innerHTML = bits.join("");
      pager.querySelectorAll("[data-pcat-page]").forEach(b => b.onclick = () => {
        const n = Number(b.dataset.pcatPage);
        if (!n || n < 1 || n > pages) return;
        _promptCat.page = n;
        loadPromptCatalog();
      });
    }
  } catch (_) {}
}

on("#addons-prompts-cat-q", "input", () => {
  _promptCat.q = $("#addons-prompts-cat-q")?.value || "";
  _promptCat.page = 1;
  clearTimeout(window._promptCatTimer);
  window._promptCatTimer = setTimeout(() => loadPromptCatalog(), 250);
});
on("#addons-prompts-cat-category", "change", () => {
  _promptCat.category = $("#addons-prompts-cat-category")?.value || "";
  _promptCat.page = 1; loadPromptCatalog();
});
on("#addons-prompts-cat-sort", "change", () => {
  _promptCat.sort = $("#addons-prompts-cat-sort")?.value || "new";
  _promptCat.page = 1; loadPromptCatalog();
});
on("#addons-prompts-cat-pagesize", "change", () => {
  _promptCat.perPage = Number($("#addons-prompts-cat-pagesize")?.value || 20) || 20;
  _promptCat.page = 1; loadPromptCatalog();
});

on("#addons-prompts-create", "click", async () => {
  try {
    await api("POST", "/api/addons/prompts", {
      name: $("#addons-prompts-name")?.value || "",
      description: $("#addons-prompts-desc")?.value || "",
      body: $("#addons-prompts-body")?.value || "",
    });
    toast("prompt created", "ok");
    if ($("#addons-prompts-name")) $("#addons-prompts-name").value = "";
    if ($("#addons-prompts-desc")) $("#addons-prompts-desc").value = "";
    if ($("#addons-prompts-body")) $("#addons-prompts-body").value = "";
    loadAddonsPrompts();
  } catch (e) { toast(e.message || "create failed", "bad"); }
});
on("#addons-prompts-install-url", "click", async () => {
  try {
    await api("POST", "/api/addons/prompts/install", {url: $("#addons-prompts-url")?.value || ""});
    toast("prompt installed", "ok"); loadAddonsPrompts();
  } catch (e) { toast(e.message || "install failed", "bad"); }
});
on("#addons-prompts-upload", "click", () => $("#addons-prompts-file")?.click());
on("#addons-prompts-file", "change", async (e) => {
  const f = e.target.files?.[0]; if (!f) return;
  try {
    const res = await fetch("/api/addons/prompts/upload", {method: "POST", body: f});
    if (!res.ok) throw new Error(await res.text());
    toast("prompt uploaded", "ok"); loadAddonsPrompts();
  } catch (err) { toast(err.message || "upload failed", "bad"); }
  e.target.value = "";
});
on("#addons-prompts-catalog-refresh", "click", () => { _promptCatLoaded = false; loadPromptCatalog(true); });
on("#addons-prompts-clients", "click", async () => {
  try {
    const r = await api("GET", "/api/addons/prompts/client-config");
    showAddonsTextModal("Prompt library client config", r.text || "");
  } catch (e) { toast(e.message || "client config failed", "bad"); }
});
on("#addons-prompts-export", "click", async () => {
  const a = document.createElement("a");
  a.href = "/api/addons/prompts/export.zip";
  a.download = "farm-prompts.zip";
  a.click();
});
on("#addons-skills-install", "click", () => addonsInstallSkill("url"));
on("#addons-skills-import-path", "click", () => addonsInstallSkill("path"));
on("#addons-skills-upload-btn", "click", () => $("#addons-skills-file")?.click());
on("#addons-skills-file", "change", (e) => {
  const f = e.target.files && e.target.files[0];
  addonsUploadSkill(f);
  e.target.value = "";
});
on("#addons-skills-copy-url", "click", () => {
  copyText($("#addons-skills-serve-url")?.value || "");
});
on("#addons-skills-copy-snippet", "click", () => {
  copyText($("#addons-skills-snippet")?.textContent || "");
});
function _skillsClientsDetail(served) {
  // served: [{name, files:[...]}] from the catalog index.json (exact file
  // lists). Fall back to the locally loaded list (slug/name/description/
  // files-count) when the catalog isn't reachable (e.g. placeholder key).
  const bySlug = {};
  for (const s of (_addonsSkillsList || [])) bySlug[s.slug || s.name] = s;
  const src = (served && served.length) ? served : (_addonsSkillsList || []);
  return src.map(s => {
    const name = s.name || s.slug || "";
    const meta = bySlug[name] || bySlug[s.slug] || {};
    const desc = s.description || meta.description || "";
    let files = "";
    if (Array.isArray(s.files)) files = s.files.join(", ");
    else if (s.files || meta.files) files = `${s.files || meta.files} file(s)`;
    return { name, desc, files };
  });
}

function addonsSkillsClientsText(base, served) {
  base = (base || ($("#addons-skills-serve-url")?.value
    || (location.origin + "/skills"))).replace(/\/+$/, "");
  // The catalog authenticates via a DERIVED skills token (HMAC of the key),
  // never the raw API key. If no scoped URL is available, show the shape with
  // a placeholder.
  if (_skillsScopedUrl) base = _skillsScopedUrl;
  if (!/\/skills\/k\/[^/]+$/.test(base)) {
    base = base.replace(/\/skills\/?$/, "") + "/skills/k/<skills-token>";
  }
  const details = _skillsClientsDetail(served);
  const detailLines = details.length
    ? details.flatMap(d => {
        const head = `- **${d.name}**${d.desc ? ` — ${d.desc}` : ""}`;
        return d.files ? [head, `  - files: \`${d.files}\``] : [head];
      })
    : ["_(this key's catalog currently serves no skills)_"];
  const plain = base.replace(/\/skills\/k\/[^/]+$/, "/skills");
  return [
    "# Farm Addons — Skills client setup", "",
    "## 1) Install (recommended: local folder)", "",
    "Fetch once with your **own farm key in an Authorization header**. The key is",
    "not written into any URL or config file; only the skill files are stored.", "",
    "Plain endpoint: `" + plain + "`", "",
    "```bash",
    "KEY=\"<farm-key>\"   # your own farm access key",
    "fetch_skills() {",
    "  dest=\"$1\"; mkdir -p \"$dest\"",
    "  curl -fsSL \"" + plain + "/export.zip\" -H \"Authorization: Bearer $KEY\" -o /tmp/farm-skills.zip",
    "  unzip -o /tmp/farm-skills.zip -d \"$dest\"",
    "}",
    "```", "",
    "## 2) OpenCode (v2)", "",
    "Global default folder is scanned automatically — no config needed:", "",
    "```bash", "fetch_skills ~/.config/opencode/skills", "```", "",
    "If you use a custom folder, add `\"skills\": [\"<that-folder>\"]` to",
    "`~/.config/opencode/opencode.jsonc` (a path, no key). Restart OpenCode and",
    "verify with `opencode debug skill`.", "",
    "## 3) Claude Code", "", "```bash", "fetch_skills ~/.claude/skills", "```", "",
    "## 4) Codex (OpenAI Codex CLI)", "", "```bash", "fetch_skills ~/.codex/skills", "```", "",
    "## 5) Cursor (project-local)", "", "```bash", "fetch_skills .cursor/skills", "```", "",
    "## 6) Gemini CLI", "", "```bash", "fetch_skills ~/.gemini/skills", "```", "",
    "## 7) Hermes Agent", "", "```bash", "fetch_skills ~/.hermes/skills", "```", "",
    "## 8) OpenClaw", "", "```bash", "fetch_skills ~/.openclaw/skills", "```", "",
    "## 9) Any other client that scans a skills folder", "", "```bash",
    "fetch_skills \"/path/to/your/skills\"", "```", "",
    "The archive contains `<slug>/SKILL.md` plus references/scripts/assets.", "",
    "## Optional: auto-updating remote URL", "",
    "Some clients can read a remote catalog directly. That URL is scoped and",
    "carries a **derived HMAC token** (not your API key):", "",
    "Endpoint: `" + base + "`", "",
    "It updates automatically, but the token lives in the client config — use the",
    "local-folder method above if you prefer no token in any file.", "",
    "### Skills this URL serves (" + details.length + ")", "",
    ...detailLines, "",
    "## Notes", "",
    "- Local sync uses your key only in a request header; nothing secret is saved.",
    "- Header auth also works directly on the plain `/skills` endpoint.",
  ].join("\n");
}
async function addonsShowSkillsClients() {
  let base = ($("#addons-skills-serve-url")?.value
    || (location.origin + "/skills")).replace(/\/+$/, "");
  if (_skillsScopedUrl) base = _skillsScopedUrl;
  if (!/\/skills\/k\/[^/]+$/.test(base)) {
    base = base.replace(/\/skills\/?$/, "") + "/skills/k/<skills-token>";
  }
  let served = [];
  if (base.indexOf("<skills-token>") === -1) {
    try {
      const r = await fetch(base + "/index.json",
        { cache: "no-store", credentials: "include" });
      if (r.ok) served = (await r.json()).skills || [];
    } catch (_) {}
  }
  _addonsSkillsClientsText = addonsSkillsClientsText(base, served);
  const out = $("#addons-skills-clients-out");
  if (out) out.textContent = _addonsSkillsClientsText;
  $("#addons-skills-clients-modal")?.classList.remove("hidden");
}
function addonsDownloadSkillsClients() {
  if (!_addonsSkillsClientsText) return;
  const blob = new Blob([_addonsSkillsClientsText], { type: "text/markdown" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "farm-skills-clients.md";
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}
on("#addons-skills-clients-btn", "click", addonsShowSkillsClients);
on("#addons-skills-copy-scoped", "click", async () => {
  try {
    if (!_skillsScopedUrl) {
      const r = await api("GET", "/api/addons/skills");
      _skillsScopedUrl = r.skills_scoped_url ? (location.origin + r.skills_scoped_url) : null;
    }
    if (!_skillsScopedUrl) { toast("scoped URL unavailable", "bad"); return; }
    await copyText(_skillsScopedUrl);
    toast("scoped skills URL copied", "ok");
  } catch (e) { toast(e.message, "bad"); }
});
on("#addons-skills-clients-close", "click", () => $("#addons-skills-clients-modal")?.classList.add("hidden"));
on("#addons-skills-clients-backdrop", "click", () => $("#addons-skills-clients-modal")?.classList.add("hidden"));
on("#addons-skills-clients-copy", "click", () => copyText(_addonsSkillsClientsText));
on("#addons-skills-clients-download", "click", addonsDownloadSkillsClients);
on("#addons-skills-export", "click", addonsExportSkills);
on("#addons-skills-curator-scan", "click", async () => {
  const host = $("#addons-skills-curator");
  if (host) host.innerHTML = '<span class="hint">scanning…</span>';
  try {
    const r = await api("POST", "/api/addons/skills/curator/scan");
    const items = r.proposals || [];
    if (host) host.innerHTML = items.length ? items.map(p => `
      <div class="server-chip" style="display:block; margin-bottom:6px; padding:8px 10px">
        <div class="row" style="gap:8px; align-items:center; flex-wrap:wrap">
          <b>${escHtml(p.title)}</b>
          <span class="serving-ind">${escHtml(p.kind)}</span>
          <span class="hint">${escHtml((p.slugs || []).join(", "))}</span>
        </div>
        <div class="hint" style="margin-top:4px">${escHtml(p.detail || "")}</div>
      </div>`).join("") : '<span class="hint">No proposals — skills look clean.</span>';
  } catch (e) {
    if (host) host.innerHTML = `<span class="status-bad">${escHtml(e.message)}</span>`;
  }
});
on("#addons-skills-custom", "click", () => {
  const m = $("#addons-skill-create-msg"); if (m) m.textContent = "";
  $("#addons-skill-create-modal")?.classList.remove("hidden");
});
on("#addons-skill-create-close", "click", () => $("#addons-skill-create-modal")?.classList.add("hidden"));
on("#addons-skill-create-backdrop", "click", () => $("#addons-skill-create-modal")?.classList.add("hidden"));
on("#addons-skill-create-save", "click", addonsCreateSkill);
on("#addons-skill-view-close", "click", () => $("#addons-skill-view-modal")?.classList.add("hidden"));
on("#addons-skill-view-backdrop", "click", () => $("#addons-skill-view-modal")?.classList.add("hidden"));
on("#addons-skill-view-copy", "click", async () => {
  try { await copyText(_addonsSkillViewText); toast("copied", "ok"); }
  catch (_) { toast("clipboard unavailable", "bad"); }
});
on("#addons-skill-view-download", "click", () => {
  if (!_addonsSkillViewText) return;
  const blob = new Blob([_addonsSkillViewText], { type: "text/markdown" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "SKILL.md";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
});
on("#addons-skill-view-delete", "click", async () => {
  if (!_addonsSkillViewSlug) return;
  if (!await uiConfirm(`Delete skill '${_addonsSkillViewSlug}'?`)) return;
  try {
    await api("DELETE", `/api/addons/skills/${encodeURIComponent(_addonsSkillViewSlug)}`);
    $("#addons-skill-view-modal")?.classList.add("hidden");
    toast("deleted", "ok");
    loadAddonsSkills();
  } catch (e) { toast(e.message, "bad"); }
});



/* ---- Skills index: all skills via server-side pagination/search ---- */
let _skillsPage = 1;
let _skillsPageSize = 20;
let _skillsTotal = 0;
let _skillsBusy = false;
let _skillsBuildTimer = null;
let _skillsCategoriesLoaded = false;

function _skillsFilters() {
  return {
    q: ($("#addons-skills-reg-q")?.value || "").trim(),
    verified: !!$("#addons-skills-verified")?.checked,
    category: $("#addons-skills-cat")?.value || "",
  };
}

function _skillsPageParams(page) {
  const f = _skillsFilters();
  const p = new URLSearchParams({
    q: f.q, page: String(page), per_page: String(_skillsPageSize),
    verified: f.verified ? "true" : "false",
  });
  if (f.category) p.set("category", f.category);
  return p;
}

function renderSkillsIndexStatus(st) {
  const count = $("#addons-skills-reg-count");
  if (!count) return;
  if (st.building) {
    count.textContent = `building full index… ${st.done_files}/${st.total_files} sitemaps · ${Number(st.count).toLocaleString()} skills so far`;
  } else if (st.error) {
    count.textContent = `index error: ${st.error}`;
  } else if (st.count) {
    count.textContent = `${Number(st.count).toLocaleString()} skills indexed`;
  } else {
    count.textContent = "skills index not built";
  }
}

function scheduleSkillsIndexPoll() {
  clearTimeout(_skillsBuildTimer);
  _skillsBuildTimer = setTimeout(async () => {
    try {
      const st = await api("GET", "/api/addons/skills/index/status");
      renderSkillsIndexStatus(st);
      if (st.building) { scheduleSkillsIndexPoll(); return; }
      if (st.error) { addonsSkillsMsg("Index build failed: " + st.error, "bad"); return; }
      loadSkillCategories();
      loadSkillsIndexPage(1);
    } catch (_) {
      scheduleSkillsIndexPoll();
    }
  }, 2000);
}

async function loadSkillsIndex() {
  try {
    const st = await api("GET", "/api/addons/skills/index/status");
    renderSkillsIndexStatus(st);
    if (st.count === 0 && !st.building) {
      try {
        await api("POST", "/api/addons/skills/index/build");
        toast("building full skills index in the background…", "info", 8000);
      } catch (e) {
        addonsSkillsMsg("Index not built: " + e.message, "bad");
        return;
      }
    }
    if (st.building || st.count === 0) {
      scheduleSkillsIndexPoll();
    } else {
      loadSkillCategories();
      loadSkillsIndexPage(1);
    }
  } catch (e) {
    addonsSkillsMsg(e.message, "bad");
  }
}

async function loadSkillsIndexPage(page) {
  if (_skillsBusy) return;
  _skillsBusy = true;
  const host = $("#addons-skills-reg-results");
  if (host && page === 1) host.innerHTML = '<span class="hint">loading skills…</span>';
  try {
    const r = await api("GET", "/api/addons/skills/index?" +
                        _skillsPageParams(page).toString());
    _skillsTotal = r.total || 0;
    _skillsPage = r.page || page;
    renderSkillsIndexPage(r.items || []);
  } catch (e) {
    if (host) host.innerHTML = `<span class="status-bad">${escHtml(e.message)}</span>`;
  } finally {
    _skillsBusy = false;
  }
}

function renderSkillsIndexPage(items) {
  const host = $("#addons-skills-reg-results");
  if (!host) return;
  host.innerHTML = items.map(it => {
    const badges = [it.source, it.verified ? "verified" : "", it.category || ""]
      .filter(Boolean)
      .map(x => `<span class="serving-ind">${escHtml(x)}</span>`).join(" ");
    return `<div class="server-chip" style="display:block; margin-bottom:6px; padding:8px 10px">
      <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap">
        <b>${escHtml(it.name || it.slug)}</b>
        <span class="hint">${escHtml(it.slug || "")}</span>
        ${badges}
        <span style="flex:1"></span>
        ${it.raw_url ? `<button class="small" data-skill-install-url="${escHtml(it.raw_url)}" data-skill-install-name="${escHtml(it.name || it.slug)}">Install</button>` : '<span class="hint">no install URL</span>'}
        ${it.page_url ? `<a class="small" href="${escHtml(it.page_url)}" target="_blank" rel="noopener">open</a>` : ""}
      </div>
      <div class="hint" style="margin-top:4px">${escHtml((it.description || "").slice(0, 300))}</div>
    </div>`;
  }).join("") || '<span class="hint">no matching skills</span>';
  host.querySelectorAll("[data-skill-install-url]").forEach(b => {
    b.onclick = () => addonsInstallRegistry(b.dataset.skillInstallUrl,
                                           b.dataset.skillInstallName);
  });
  const count = $("#addons-skills-reg-count");
  const total = _skillsTotal;
  const size = _skillsPageSize;
  const start = total ? (_skillsPage - 1) * size + 1 : 0;
  const end = total ? Math.min(start + size - 1, total) : 0;
  if (count) {
    count.textContent = total
      ? `${start.toLocaleString()}–${end.toLocaleString()} of ${total.toLocaleString()} skills`
      : "0 skills";
  }
  renderSkillsIndexPager(Math.max(1, Math.ceil(total / size)));
}

function renderSkillsIndexPager(pages) {
  const host = $("#addons-skills-reg-pager");
  if (!host) return;
  const cur = _skillsPage;
  const nums = [];
  const push = (n) => { if (!nums.includes(n)) nums.push(n); };
  push(1);
  for (let n = cur - 2; n <= cur + 2; n++) if (n >= 1 && n <= pages) push(n);
  push(pages);
  nums.sort((a, b) => a - b);
  const bits = [];
  bits.push(`<button class="small" data-sk-page="${cur - 1}" ${cur <= 1 ? "disabled" : ""}>Prev</button>`);
  let prev = 0;
  for (const n of nums) {
    if (prev && n - prev > 1) bits.push('<span class="hint">…</span>');
    bits.push(`<button class="small" data-sk-page="${n}" ${n === cur ? 'style="background:var(--accent-dim);color:var(--accent);border-color:var(--accent)"' : ""}>${n.toLocaleString()}</button>`);
    prev = n;
  }
  bits.push(`<button class="small" data-sk-page="${cur + 1}" ${cur >= pages ? "disabled" : ""}>Next</button>`);
  host.innerHTML = bits.join("");
  host.querySelectorAll("[data-sk-page]").forEach(b => {
    b.onclick = () => {
      const n = Number(b.dataset.skPage);
      if (!n || n < 1 || n > pages) return;
      loadSkillsIndexPage(n);
    };
  });
}

async function loadSkillCategories() {
  if (_skillsCategoriesLoaded) return;
  try {
    const r = await api("GET", "/api/addons/skills/index/categories");
    const sel = $("#addons-skills-cat");
    if (sel) {
      const cur = sel.value;
      sel.innerHTML = '<option value="">all categories</option>' +
        (r.categories || []).map(c => `<option>${escHtml(c)}</option>`).join("");
      if ((r.categories || []).includes(cur)) sel.value = cur;
    }
    _skillsCategoriesLoaded = true;
  } catch (_) {}
}

async function addonsInstallRegistry(url, name) {
  if (!url) return;
  addonsSkillsMsg(`installing ${name || url}…`);
  try {
    const r = await api("POST", "/api/addons/skills/install", { url });
    const errs = r.errors || [];
    addonsSkillsMsg(
      `installed: ${(r.installed || []).join(", ") || "none"}` +
      (errs.length ? " · errors: " + errs.join("; ") : ""),
      errs.length ? "bad" : "");
    loadAddonsSkills();
  } catch (e) {
    addonsSkillsMsg(e.message, "bad");
  }
}

const _skillsApplyDebounced = (() => {
  let t = null;
  return () => { clearTimeout(t); t = setTimeout(() => loadSkillsIndexPage(1), 200); };
})();
on("#addons-skills-reg-q", "input", _skillsApplyDebounced);
on("#addons-skills-verified", "change", () => loadSkillsIndexPage(1));
on("#addons-skills-cat", "change", () => loadSkillsIndexPage(1));
on("#addons-skills-pagesize", "change", () => {
  _skillsPageSize = Number($("#addons-skills-pagesize")?.value) || 20;
  loadSkillsIndexPage(1);
});
function showAddonsTextModal(title, text) {
  const m = $("#addons-text-modal");
  if (m && m.parentElement !== document.body) document.body.appendChild(m);
  const t = $("#addons-text-title");
  if (t) t.innerHTML = '<i class="fa-solid fa-code"></i> ' + escHtml(title);
  const o = $("#addons-text-out");
  if (o) o.textContent = text || "";
  if (m) m.classList.remove("hidden");
}
on("#addons-text-close", "click", () => $("#addons-text-modal")?.classList.add("hidden"));
on("#addons-text-backdrop", "click", () => $("#addons-text-modal")?.classList.add("hidden"));
on("#addons-text-copy", "click", async () => {
  const o = $("#addons-text-out");
  if (!o) return;
  try { await copyText(o.textContent); toast("copied", "ok"); }
  catch (_) { toast("clipboard unavailable", "bad"); }
});
on("#qdrant-clients-btn", "click", async () => {
  try {
    const r = await api("GET", "/api/addons/qdrant/client-config");
    showAddonsTextModal("Qdrant client config (proxy only)", r.text);
  } catch (e) { toast(e.message, "bad"); }
});
on("#qdrant-uninstall", "click", async () => {
  if (!await uiConfirm("Uninstall Qdrant (remove container)? Data on the storage path is preserved.")) return;
  try {
    const r = await api("POST", "/api/addons/qdrant/uninstall");
    toast(r.ok ? "Qdrant uninstalled (data kept)" : "Uninstall failed", r.ok ? "ok" : "bad");
    loadAddonsRag();
  } catch (e) { toast(e.message, "bad"); }
});

on("#addons-skills-reg-refresh", "click", () => loadSkillsIndexPage(_skillsPage));

// ---------- Farm Addons: Memory (hub) ----------
async function refreshMemoryNavVisibility() {
  try {
    const a = await api("GET", "/api/addons/memory/access");
    const btn = document.querySelector('nav button[data-tab="addons-rag"]');
    const show = !!a.show;
    if (btn) btn.style.display = show ? "" : "none";
    if (!show && btn && btn.classList.contains("active")) {
      document.querySelector('nav button[data-tab="dashboard"]')?.click();
    }
  } catch (_) {}
}
setTimeout(refreshMemoryNavVisibility, 900);

function _memPill(text, tone) {
  const rgb = tone === "ok" ? "52,211,153" : tone === "warn" ? "251,191,36" : "148,163,184";
  return `<span style="display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:999px;font-size:.78em;background:rgba(${rgb},.13);color:rgb(${rgb});border:1px solid rgba(${rgb},.35)"><span style="width:7px;height:7px;border-radius:50%;background:rgb(${rgb})"></span>${escHtml(text)}</span>`;
}
function _memChip(text) {
  return `<span style="display:inline-flex;align-items:center;padding:3px 10px;border-radius:999px;font-size:.78em;background:var(--surface);border:1px solid var(--border-soft);color:var(--muted)">${escHtml(text)}</span>`;
}
function _memStat(label, value, icon) {
  return `<div class="mem-stat"><i class="fa-solid ${icon}" style="color:var(--accent);font-size:16px"></i><div><div class="hint" style="line-height:1.1">${escHtml(label)}</div><div class="v">${escHtml(String(value))}</div></div></div>`;
}
function _memHubCard(o) {
  const open = o.open ? ` data-memory-open="${o.open}"` : "";
  return `<div class="card mem-card"${open} style="margin:0; padding:16px; cursor:${o.open ? "pointer" : "default"}; display:flex; flex-direction:column; gap:12px; min-height:176px">` +
    `<div style="display:flex; align-items:flex-start; gap:12px">` +
    `<div style="width:42px; height:42px; border-radius:12px; display:flex; align-items:center; justify-content:center; font-size:18px; background:var(--accent-dim); color:var(--accent); flex:0 0 auto"><i class="fa-solid fa-${o.icon}"></i></div>` +
    `<div style="flex:1; min-width:0"><div style="font-weight:650; font-size:1.02em">${escHtml(o.title)}</div><div class="hint" style="margin-top:2px">${escHtml(o.desc || "")}</div></div>` +
    (o.open ? `<i class="fa-solid fa-chevron-right" style="opacity:.4; margin-top:12px"></i>` : "") +
    `</div>` +
    `<div style="display:flex; flex-wrap:wrap; gap:6px">${_memPill(o.status, o.tone || "ok")}${(o.chips || []).map(_memChip).join("")}</div>` +
    `<div class="hint" style="margin-top:auto; padding-top:10px; border-top:1px solid var(--border-soft); display:flex; align-items:center; justify-content:space-between; gap:8px"><span>${escHtml(o.note || "")}</span>${o.open ? `<span style="color:var(--accent); white-space:nowrap; font-weight:600">Open →</span>` : ""}</div>` +
    `</div>`;
}

async function loadMemoryHub() {
  const hub = $("#memory-hub");
  if (hub) hub.style.display = "";
  document.querySelectorAll("[id^='memory-panel-']").forEach(el => { el.style.display = "none"; });
  document.querySelectorAll("[data-memory-back]").forEach(b => {
    if (b._memBound) return;
    b._memBound = true;
    b.addEventListener("click", loadMemoryHub);
  });
  const host = $("#memory-options");
  const statsHost = $("#memory-hub-stats");
  if (host) host.innerHTML = '<span class="hint">loading…</span>';
  if (statsHost) statsHost.innerHTML = "";
  try {
    const [rag, cols, graphs, acc] = await Promise.all([
      api("GET", "/api/addons/rag/providers").catch(() => ({ providers: [] })),
      api("GET", "/api/addons/qdrant/collections").catch(() => ({ collections: [] })),
      api("GET", "/api/addons/graph/providers").catch(() => ({ providers: [] })),
      api("GET", "/api/addons/memory/access").catch(() => ({ qdrant: false, obsidian: false, admin: false })),
    ]);
    const q = (rag.providers || []).find(p => p.id === "qdrant") || {};
    const o = (graphs.providers || []).find(p => p.id === "obsidian") || {};
    const nCols = (cols.collections || []).length;
    const accQ = !!acc.qdrant, accO = !!acc.obsidian;
    const obsAllowed = accO && o.allowed !== false && !!o.id;
    const obsReady = obsAllowed && !!o.running;
    let nNotes = null;
    if (obsReady) {
      try {
        const nn = await api("GET", "/api/addons/graph/obsidian/notes3d");
        nNotes = (nn.points || []).length;
      } catch (_) {}
    }
    if (statsHost) {
      const running = (q.running ? 1 : 0) + (obsReady ? 1 : 0);
      statsHost.innerHTML = [
        _memStat("Providers running", running, "fa-server"),
        _memStat("Qdrant collections", accQ ? nCols : "—", "fa-database"),
        _memStat("Obsidian notes", nNotes == null ? "—" : nNotes, "fa-file-lines"),
      ].join("");
    }
    const cards = [];
    if (accQ) cards.push(_memHubCard({
      open: "rag", icon: "database", title: "RAG", desc: "Qdrant vector store",
      status: q.running ? "running" : (q.installed ? "stopped" : "not installed"),
      tone: q.running ? "ok" : (q.installed ? "warn" : "bad"),
      chips: [nCols + " collection(s)"].concat(q.running ? ["Docker"] : []),
      note: "Install / manage Qdrant and collections."
    }));
    if (obsAllowed) cards.push(_memHubCard({
      open: "graph", icon: "sitemap", title: "Graph", desc: "Obsidian vault",
      status: o.running ? "running" : (o.installed ? "stopped" : "not installed"),
      tone: o.running ? "ok" : (o.installed ? "warn" : "bad"),
      chips: (o.running ? ["vault linked"] : ["not running"]).concat(nNotes != null ? [nNotes + " notes"] : []),
      note: "Obsidian provider and client config."
    }));
    const hasSrc = (nCols > 0) || obsReady;
    if (accQ || accO) cards.push(_memHubCard({
      open: "viz", icon: "share-nodes", title: "Memory Visualize", desc: "3D Points + Brain",
      status: hasSrc ? "ready" : "no sources",
      tone: hasSrc ? "ok" : "warn",
      chips: [nCols + " Qdrant"].concat(obsReady ? ["Obsidian"] : []).concat(["Points", "Brain"]),
      note: "Explore collections/notes; live activity fires regions."
    }));
    if (!cards.length) {
      if (host) host.innerHTML = '<span class="hint">No memory access for this key.</span>';
      return;
    }
    if (host) {
      host.innerHTML = cards.join("");
      host.querySelectorAll("[data-memory-open]").forEach(c => {
        c.addEventListener("click", () => openMemoryPanel(c.dataset.memoryOpen));
      });
    }
  } catch (e) { if (host) host.textContent = e.message; }
}

on("#memory-hub-refresh", "click", () => loadMemoryHub());

function openMemoryPanel(id) {
  const hub = $("#memory-hub");
  if (hub) hub.style.display = "none";
  document.querySelectorAll("[id^='memory-panel-']").forEach(el => { el.style.display = "none"; });
  const panel = $(`#memory-panel-${id}`);
  if (panel) panel.style.display = "";
  if (id === "rag") loadRagProviders();
  if (id === "graph") loadMemoryGraph();
  if (id === "viz") loadVizCollections();
}

function _memCanvas(canvas) {
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  canvas.width = Math.max(1, Math.floor(rect.width * dpr));
  canvas.height = Math.max(1, Math.floor(rect.height * dpr));
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, w: rect.width || 800, h: rect.height || 500 };
}

function _forceLayout(nodes, edges, iters) {
  const n = nodes.length;
  const R = 260;
  for (let i = 0; i < n; i++) {
    const a = (i / Math.max(1, n)) * Math.PI * 2;
    nodes[i].x = Math.cos(a) * R + (Math.random() - 0.5) * 60;
    nodes[i].y = Math.sin(a) * R + (Math.random() - 0.5) * 60;
    nodes[i].vx = 0; nodes[i].vy = 0;
  }
  const rep = 5200, spring = 0.012, springLen = 60, center = 0.0016, damp = 0.85;
  for (let it = 0; it < iters; it++) {
    for (let i = 0; i < n; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < n; j++) {
        const b = nodes[j];
        const dx = b.x - a.x, dy = b.y - a.y;
        const d2 = dx * dx + dy * dy + 0.01;
        const f = rep / d2;
        a.vx -= dx * f; a.vy -= dy * f; b.vx += dx * f; b.vy += dy * f;
      }
    }
    for (const e of edges) {
      const a = nodes[e[0]], b = nodes[e[1]];
      if (!a || !b) continue;
      const dx = b.x - a.x, dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) + 0.01;
      const f = (d - springLen) * spring;
      const fx = dx / d * f, fy = dy / d * f;
      a.vx += fx; a.vy += fy; b.vx -= fx; b.vy -= fy;
    }
    for (const p of nodes) {
      p.vx -= p.x * center; p.vy -= p.y * center;
      p.x += p.vx * 0.9; p.y += p.vy * 0.9;
      p.vx *= damp; p.vy *= damp;
    }
  }
}

function drawMemoryGraph(canvasId, rawNodes, rawEdges, opts) {
  opts = opts || {};
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const { ctx, w, h } = _memCanvas(canvas);
  const nodes = rawNodes.map(n => Object.assign({}, n, { x: 0, y: 0, vx: 0, vy: 0 }));
  const idx = new Map(nodes.map((n, i) => [n.id, i]));
  const edges = (rawEdges || []).map(e =>
    typeof e[0] === "number" ? [e[0], e[1]] : [idx.get(e[0]), idx.get(e[1])])
    .filter(e => e[0] != null && e[1] != null && e[0] !== e[1]);
  _forceLayout(nodes, edges, opts.iters || 240);
  let minx = Infinity, miny = Infinity, maxx = -Infinity, maxy = -Infinity;
  for (const p of nodes) {
    minx = Math.min(minx, p.x); maxx = Math.max(maxx, p.x);
    miny = Math.min(miny, p.y); maxy = Math.max(maxy, p.y);
  }
  const spanX = (maxx - minx) || 1, spanY = (maxy - miny) || 1;
  const pad = 50;
  const fit = Math.min((w - pad * 2) / spanX, (h - pad * 2) / spanY);
  const cx = (minx + maxx) / 2, cy = (miny + maxy) / 2;
  const palette = ["#38bdf8", "#a78bfa", "#f472b6", "#34d399", "#fbbf24", "#fb7185", "#60a5fa"];
  nodes.forEach((p, i) => {
    p.sx = w / 2 + (p.x - cx) * fit;
    p.sy = h / 2 + (p.y - cy) * fit;
    p.r = opts.nodeRadius ? opts.nodeRadius(p) : 4;
    p.color = p.color || (p.kind === "provider" ? "#fbbf24" : palette[i % palette.length]);
  });

  const view = { k: 1, tx: 0, ty: 0, hover: null };
  function render(t) {
    if (!canvas.offsetParent) { canvas._memRaf = null; return; }
    ctx.clearRect(0, 0, w, h);
    const bg = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, Math.max(w, h) / 1.2);
    bg.addColorStop(0, "#0e1524"); bg.addColorStop(1, "#070a10");
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);
    ctx.save();
    ctx.translate(w / 2 + view.tx, h / 2 + view.ty);
    ctx.scale(view.k, view.k);
    ctx.translate(-w / 2, -h / 2);
    ctx.lineWidth = 1;
    for (const e of edges) {
      const a = nodes[e[0]], b = nodes[e[1]];
      ctx.strokeStyle = "rgba(120,150,200,0.13)";
      ctx.beginPath(); ctx.moveTo(a.sx, a.sy); ctx.lineTo(b.sx, b.sy); ctx.stroke();
    }
    for (const p of nodes) {
      const hov = view.hover === p;
      const r = p.r * (hov ? 1.7 : 1);
      const glow = ctx.createRadialGradient(p.sx, p.sy, 0, p.sx, p.sy, Math.max(6, r * 3));
      glow.addColorStop(0, p.color + "cc");
      glow.addColorStop(0.4, p.color + "44");
      glow.addColorStop(1, p.color + "00");
      ctx.fillStyle = glow;
      ctx.beginPath(); ctx.arc(p.sx, p.sy, Math.max(6, r * 3), 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = p.color;
      ctx.beginPath(); ctx.arc(p.sx, p.sy, r, 0, Math.PI * 2); ctx.fill();
      if (hov || p.kind === "provider" || (opts.labelLarge && p.r > 9)) {
        ctx.fillStyle = "#e6edf7";
        ctx.font = "12px system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(String(p.label || "").slice(0, 40), p.sx, p.sy - r - 8);
      }
    }
    ctx.restore();
    if (view.hover) {
      const p = view.hover;
      const txt = String(p.label || "").slice(0, 60);
      ctx.font = "12px system-ui, sans-serif";
      const tw = Math.min(380, ctx.measureText(txt).width + 18);
      let bx = p.sx + 14, by = p.sy + 14;
      if (bx + tw > w) bx = w - tw - 8;
      if (by > h - 30) by = h - 34;
      ctx.fillStyle = "rgba(10,15,24,0.94)";
      ctx.strokeStyle = "rgba(120,150,200,0.35)";
      ctx.fillRect(bx, by, tw, 24); ctx.strokeRect(bx, by, tw, 24);
      ctx.fillStyle = th.text; ctx.textAlign = "left";
      ctx.fillText(txt, bx + 9, by + 16);
    }
    canvas._memRaf = requestAnimationFrame(render);
  }

  canvas.onwheel = (e) => {
    e.preventDefault();
    view.k = Math.min(6, Math.max(0.3, view.k * Math.exp(-e.deltaY * 0.0015)));
  };
  let drag = null;
  canvas.onmousedown = (e) => {
    drag = { x: e.clientX, y: e.clientY, tx: view.tx, ty: view.ty };
    canvas.style.cursor = "grabbing";
  };
  window.onmouseup = () => { drag = null; canvas.style.cursor = "grab"; };
  canvas.onmousemove = (e) => {
    if (drag) {
      view.tx = drag.tx + (e.clientX - drag.x);
      view.ty = drag.ty + (e.clientY - drag.y);
      return;
    }
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const wx = (mx - (w / 2 + view.tx)) / view.k + w / 2;
    const wy = (my - (h / 2 + view.ty)) / view.k + h / 2;
    let best = null, bd = 15 * 15;
    for (const p of nodes) {
      const dx = p.sx - wx, dy = p.sy - wy, d2 = dx * dx + dy * dy;
      if (d2 < bd) { bd = d2; best = p; }
    }
    view.hover = best;
  };
  canvas.style.cursor = "grab";
  if (canvas._memRaf) cancelAnimationFrame(canvas._memRaf);
  canvas._memRaf = requestAnimationFrame(render);
}

async function loadMemoryGraph() {
  const host = $("#memory-graph-providers");
  const st = $("#memory-graph-status");
  if (host) host.textContent = "loading…";
  try {
    const r = await api("GET", "/api/addons/graph/providers");
    const ps = (r.providers || []).filter(p => p.allowed !== false);
    if (st) st.textContent = ps.length + (ps.length === 1 ? " provider" : " providers");
    if (!host) return;
    if (!ps.length) {
      host.innerHTML = '<span class="hint">No graph providers installed yet.</span>';
      return;
    }
    host.innerHTML = ps.map(p =>
      `<div class="card" data-graph-open="${p.id}" style="margin:0 0 8px; padding:12px; border:1px solid var(--border-soft); cursor:pointer">` +
      `<div style="display:flex; align-items:center; gap:10px"><i class="fa-solid fa-diagram-project" style="color:var(--accent)"></i>` +
      `<b>${p.name}</b><i class="fa-solid fa-chevron-right" style="margin-left:auto; opacity:.55"></i></div>` +
      `<div class="hint" style="margin-top:4px">${p.description || ""}</div></div>`
    ).join("");
    host.querySelectorAll("[data-graph-open]").forEach(b =>
      b.addEventListener("click", () => openGraphProvider(b.dataset.graphOpen)));
  } catch (e) { if (host) host.textContent = e.message; }
}

async function openGraphProvider(id) {
  const host = $("#memory-graph-providers");
  if (!host) return;
  host.innerHTML = "loading…";
  const enc = encodeURIComponent(id);
  try {
    const st = await api("GET", `/api/addons/graph/${enc}/status`);
    let cfg = {};
    try { cfg = await api("GET", `/api/addons/graph/${enc}/config`); } catch (_) {}
    host.innerHTML =
      `<button class="small" id="graph-back" style="margin-bottom:8px"><i class="fa-solid fa-arrow-left"></i> Providers</button>` +
      `<div class="card" style="margin:0; padding:12px; border:1px solid var(--border-soft)">` +
      `<div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap">` +
      `<b>${escHtml(id)}</b>` +
      `<span class="serving-ind">${st.running ? "running" : (st.installed ? "stopped" : "not installed")}</span>` +
      `<span class="hint">${escHtml(st.os || "")}</span></div>` +
      `<div class="row" style="gap:6px; margin-top:8px; flex-wrap:wrap">` +
      (!st.installed ? `<button class="small" data-graph-act="install"><i class="fa-solid fa-download"></i> Install</button>` : "") +
      (st.installed && !st.running ? `<button class="small" data-graph-act="start"><i class="fa-solid fa-play"></i> Start</button>` : "") +
      (st.running ? `<button class="small" data-graph-act="stop"><i class="fa-solid fa-stop"></i> Stop</button>` : "") +
      `<button class="small" data-graph-client><i class="fa-solid fa-code"></i> Client config</button>` +
      (st.installed ? `<button class="small danger" data-graph-act="uninstall"><i class="fa-solid fa-trash"></i> Uninstall</button>` : "") +
      `</div>` +
      `<div class="row" style="gap:8px; margin-top:10px; flex-wrap:wrap">` +
      `<label style="flex:1; min-width:220px">Vault dir <input id="graph-cfg-vault" value="${escHtml(st.vault_dir || "")}" style="width:100%"></label>` +
      `<label>REST port <input id="graph-cfg-port" type="number" value="${st.rest_port || 27124}" style="width:110px"></label>` +
      `<label>Insecure port <input id="graph-cfg-insecure" type="number" value="${st.insecure_port || 27123}" style="width:110px"></label>` +
      `<label>API key <input id="graph-cfg-key" type="text" placeholder="(set — blank keep)" style="width:200px"></label></div>` +
      `<div class="row" style="gap:8px; margin-top:8px">` +
      `<button class="small" id="graph-cfg-save"><i class="fa-solid fa-floppy-disk"></i> Save</button>` +
      `<span id="graph-msg" class="hint"></span></div>` +
      `</div>`;
    $("#graph-back").onclick = () => loadMemoryGraph();
    host.querySelectorAll("[data-graph-act]").forEach(b => {
      b.onclick = async () => {
        const act = b.dataset.graphAct;
        if (act === "uninstall" && !await uiConfirm("Uninstall Obsidian (remove app files)? The vault is preserved.")) return;
        try {
          const r = await api("POST", `/api/addons/graph/${enc}/${act}`);
          toast(`${act}: ${r.ok ? "ok" : (r.error || "failed")}`, r.ok ? "ok" : "bad");
          openGraphProvider(id);
        } catch (e) { toast(e.message, "bad"); }
      };
    });
    const gclient = host.querySelector("[data-graph-client]");
    if (gclient) gclient.onclick = async () => {
      try {
        const r = await api("GET", `/api/addons/graph/${enc}/client-config`);
        showAddonsTextModal(id + " client config", r.text);
      } catch (e) { toast(e.message, "bad"); }
    };
    const save = $("#graph-cfg-save");
    if (save) save.onclick = async () => {
      const body = {
        vault_dir: $("#graph-cfg-vault")?.value,
        rest_port: Number($("#graph-cfg-port")?.value) || undefined,
        insecure_port: Number($("#graph-cfg-insecure")?.value) || undefined,
      };
      const k = $("#graph-cfg-key")?.value;
      if (k) body.api_key = k;
      Object.keys(body).forEach(x => { if (body[x] === "" || body[x] === undefined) delete body[x]; });
      try {
        await api("PATCH", `/api/addons/graph/${enc}/config`, body);
        const m = $("#graph-msg"); if (m) m.textContent = "Saved";
        toast("Obsidian config saved", "ok");
      } catch (e) { toast(e.message, "bad"); }
    };
  } catch (e) { host.textContent = e.message; }
}

const MEM_VIZ_PALETTE = ["#38bdf8", "#a78bfa", "#f472b6", "#34d399", "#fbbf24",
  "#fb7185", "#60a5fa", "#22d3ee", "#c084fc", "#4ade80", "#f97316", "#e879f9"];

async function loadVizCollections() {
  const list = $("#memory-viz-list");
  const st = $("#memory-viz-status");
  if (list) list.textContent = "loading…";
  try {
    const r = await api("GET", "/api/addons/qdrant/collections");
    const names = r.collections || [];
    let obs = false;
    try {
      const g = await api("GET", "/api/addons/graph/providers");
      const o = (g.providers || []).find(p => p.id === "obsidian");
      obs = !!(o && o.running && o.allowed !== false);
    } catch (_) {}
    const palette = _vizPalette();
    let html = "";
    names.forEach((n, i) => {
      const color = palette[i % palette.length];
      html += `<label class="hw-chip" style="display:flex; align-items:center; gap:8px; padding:6px 8px; margin:0 0 6px; cursor:pointer; width:100%">
        <input type="checkbox" data-viz-coll="${escHtml(n)}" checked>
        <span style="width:10px; height:10px; border-radius:50%; background:${color}; box-shadow:0 0 8px ${color}"></span>
        <span style="flex:1; overflow-wrap:anywhere">${escHtml(n)}</span></label>`;
    });
    if (obs) {
      const color = palette[names.length % palette.length];
      html += `<label class="hw-chip" style="display:flex; align-items:center; gap:8px; padding:6px 8px; margin:0 0 6px; cursor:pointer; width:100%">
        <input type="checkbox" data-viz-obs="1" checked>
        <span style="width:10px; height:10px; border-radius:50%; background:${color}; box-shadow:0 0 8px ${color}"></span>
        <span style="flex:1">Obsidian vault</span></label>`;
    }
    if (st) st.textContent = names.length + " collections" + (obs ? " + Obsidian" : "");
    if (!list) return;
    if (!html) {
      list.innerHTML = '<span class="hint">No memory providers installed/granted.</span>';
      return;
    }
    list.innerHTML = html;
  } catch (e) { if (list) list.textContent = e.message; }
}
function _rgba(color, a) {
  color = String(color || "").trim();
  if (color[0] === "#") {
    let h = color.slice(1);
    if (h.length === 3) h = h.split("").map(c => c + c).join("");
    const n = parseInt(h, 16);
    if (h.length === 6 && !isNaN(n)) {
      return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
    }
  }
  const m = color.match(/rgba?\(([^)]+)\)/i);
  if (m) {
    const p = m[1].split(",").map(x => x.trim());
    if (p.length >= 3) return `rgba(${p[0]},${p[1]},${p[2]},${a})`;
  }
  return `rgba(128,128,128,${a})`;
}

function _desat(color, amount) {
  color = String(color || "").trim();
  let r, g, b;
  if (color[0] === "#") {
    let h = color.slice(1);
    if (h.length === 3) h = h.split("").map(c => c + c).join("");
    const n = parseInt(h, 16);
    if (h.length !== 6 || isNaN(n)) return color;
    r = (n >> 16) & 255; g = (n >> 8) & 255; b = n & 255;
  } else {
    const m = color.match(/rgba?\(([^)]+)\)/i);
    if (!m) return color;
    const p = m[1].split(",").map(x => parseFloat(x));
    r = p[0]; g = p[1]; b = p[2];
  }
  const L = 0.299 * r + 0.587 * g + 0.114 * b;
  const mix = (c) => Math.round(c + (L - c) * amount);
  return `rgb(${mix(r)},${mix(g)},${mix(b)})`;
}

function _themeVars() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n, fb) => (cs.getPropertyValue(n) || "").trim() || fb;
  return {
    bg: v("--bg", "#0b0f17"), surface: v("--surface", "#101217"),
    raised: v("--raised", "#161a21"), text: v("--text", "#e6edf7"),
    text2: v("--text-2", "#aab3c2"), muted: v("--muted", "#717b8b"),
    accent: v("--accent", "#82aaff"), ribbon: v("--ribbon", "#ad82ff"),
    border: v("--border-soft", "#303b59"),
  };
}

function _vizPalette() {
  const t = _themeVars();
  return [t.accent, t.ribbon, "#f472b6", "#34d399", "#fbbf24", "#fb7185",
          "#60a5fa", "#22d3ee", "#c084fc", "#4ade80", "#f97316", "#e879f9"];
}

let _vizActivity = { ids: new Set(), colls: new Set(), at: 0, freshUntil: 0 };
let _vizRev = 0;
let _vizActivityTimer = null;
let _vizDataRev = null;
let _vizRerenderTimer = null;
let _vizRerendering = false;
function _scheduleVizRefresh() {
  const canvas = document.getElementById("memory-viz-canvas");
  if (!canvas || !canvas.offsetParent) return;
  _vizActivity.freshUntil = Math.max(_vizActivity.freshUntil, Date.now() + 4000);
  if (_vizRerenderTimer) return;
  _vizRerenderTimer = setTimeout(async () => {
    _vizRerenderTimer = null;
    if (_vizRerendering) return;
    _vizRerendering = true;
    try { await runMemoryViz(); } catch (_) {}
    _vizRerendering = false;
  }, 1800);
}

function _vizActivityActive() {
  return Date.now() < _vizActivity.freshUntil &&
    (_vizActivity.ids.size > 0 || _vizActivity.colls.size > 0);
}
function _isActive(id, coll) {
  return _vizActivity.ids.has(String(id));
}
function stopVizActivityPolling() {
  if (_vizActivityTimer) {
    clearInterval(_vizActivityTimer);
    _vizActivityTimer = null;
  }
}

async function startVizActivityPolling() {
  if (_vizActivityTimer) clearInterval(_vizActivityTimer);
  const tick = async () => {
    if (document.hidden || !$("#tab-addons-rag")?.classList.contains("active")) return;
    try {
      const r = await api("GET", "/api/addons/qdrant/activity");
      if ((r.ids || []).length) {
        _vizActivity.ids = new Set(r.ids.map(String));
        _vizRev++;
      } else if (_vizActivity.ids.size) {
        _vizActivity.ids = new Set();
        _vizRev++;
      }
      if ((r.collections || []).length) _vizActivity.colls = new Set(r.collections);
      if ((r.ids || []).length || (r.collections || []).length) {
        const age = Math.max(0, (r.now || Date.now()) - r.last);
        // Only keep the brain "hot" while proxy reads are actually
        // happening: one poll interval plus jitter, not a long tail.
        _vizActivity.freshUntil = Date.now() + Math.max(0, 2000 - age);
      } else {
        _vizActivity.freshUntil = 0;
      }
      if (_vizDataRev === null) _vizDataRev = r.data_rev;
      else if (r.data_rev !== undefined && r.data_rev !== _vizDataRev) {
        _vizDataRev = r.data_rev;
        _scheduleVizRefresh();
      }
    } catch (e) { /* ignore */ }
  };
  tick();
  _vizActivityTimer = setInterval(tick, 1500);
}

function _drawNeuronFiring(ctx, sx, sy, act, th, glow, ts, maxDist, drawLinks) {
  if (!act.length) return;
  const tt = ts || 0;
  ctx.globalCompositeOperation = "lighter";
  ctx.strokeStyle = th.accent;
  ctx.fillStyle = th.accent;
  if (drawLinks) {
  // links: each active -> its 2 nearest active neighbours
  const links = [], seen = new Set(), A = act.length;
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
  for (const [ia, ib] of links) {
    const dx = sx[ib] - sx[ia], dy = sy[ib] - sy[ia];
    ctx.globalAlpha = 0.10 * glow;
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(sx[ia], sy[ia]); ctx.lineTo(sx[ib], sy[ib]); ctx.stroke();
    for (const off of [0, 0.5]) {
      const t = ((tt / 800 + ((ia + ib) % 11) * 0.09 + off) % 1);
      const px = sx[ia] + dx * t, py = sy[ia] + dy * t;
      ctx.globalAlpha = 0.9 * glow * (0.4 + 0.6 * Math.sin(Math.PI * t));
      ctx.beginPath(); ctx.arc(px, py, 2.0, 0, 6.2832); ctx.fill();
    }
  }
  }
  for (const i of act) {
    const ph = (i % 13) * 0.5;
    const t = ((tt / 900 + ph) % 1);
    const rr = 3 + t * 12;
    ctx.globalAlpha = (1 - t) * 0.30 * glow;
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.arc(sx[i], sy[i], rr, 0, 6.2832); ctx.stroke();
    const flash = 0.65 + 0.35 * Math.sin(tt / 110 + ph * 3);
    ctx.globalAlpha = glow * flash;
    ctx.beginPath(); ctx.arc(sx[i], sy[i], 2.2 + 1.2 * flash, 0, 6.2832); ctx.fill();
  }
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = "source-over";
}


function _boltLinks3D(P, act, maxD) {
  const A = act.length, out = [], seen = new Set();
  const md2 = maxD * maxD;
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
      if (out.length >= 80) return out;
    }
  }
  return out;
}

function _drawLightning(ctx, sx, sy, act, links, th, glow, ts) {
  // Jagged bolts between precomputed active pairs; used by Brain mode.
  if (!act.length) return;
  const tt = ts || 0;
  ctx.globalCompositeOperation = "lighter";
  ctx.strokeStyle = th.accent;
  ctx.fillStyle = th.accent;
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  for (const [ia, ib] of links) {
    const dx = sx[ib] - sx[ia], dy = sy[ib] - sy[ia];
    const len = Math.hypot(dx, dy);
    if (len < 2) continue;
    const nx = -dy / len, ny = dx / len;
    const seed = ((ia * 131 + ib * 17) % 997) / 997;
    const phase = tt / 150 + seed * 6.2832;
    const nseg = Math.max(4, Math.min(14, Math.round(len / 24)));
    const pts = [];
    for (let k = 0; k <= nseg; k++) {
      const t = k / nseg;
      const env = Math.sin(Math.PI * t);  // tapered ends
      const j = (Math.sin(phase + k * 2.7 + seed * 13) +
                 0.6 * Math.sin(phase * 1.7 + k * 5.1)) *
                (2.2 + len * 0.03) * env;
      pts.push([sx[ia] + dx * t + nx * j, sy[ia] + dy * t + ny * j]);
    }
    const stroke = () => {
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (let k = 1; k < pts.length; k++) ctx.lineTo(pts[k][0], pts[k][1]);
      ctx.stroke();
    };
    ctx.globalAlpha = 0.16 * glow;
    ctx.lineWidth = 6;
    stroke();
    ctx.globalAlpha = (0.7 + 0.3 * Math.sin(phase * 2)) * glow;
    ctx.lineWidth = 1.5;
    stroke();
    const t = ((tt / 650 + seed) % 1);
    const k = Math.min(nseg - 1, Math.floor(t * nseg));
    const ft = t * nseg - k;
    const px = pts[k][0] + (pts[k + 1][0] - pts[k][0]) * ft;
    const py = pts[k][1] + (pts[k + 1][1] - pts[k][1]) * ft;
    ctx.globalAlpha = 0.9 * glow * (0.35 + 0.65 * Math.sin(Math.PI * t));
    ctx.beginPath(); ctx.arc(px, py, 1.9, 0, 6.2832); ctx.fill();
  }
  for (const i of act) {
    const ph = (i % 13) * 0.5;
    const flash = 0.5 + 0.5 * Math.sin(tt / 95 + ph * 4);
    ctx.globalAlpha = glow * flash * 0.5;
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

function renderCloud3D(canvasId, points, opts) {
  opts = opts || {};
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const N = points.length;
  if (!N) return;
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

  const tx = new Float32Array(N), ty = new Float32Array(N), tz = new Float32Array(N);
  const x0 = new Float32Array(N), y0 = new Float32Array(N), z0 = new Float32Array(N);
  const cx = new Float32Array(N), cy = new Float32Array(N), cz = new Float32Array(N);
  const col = new Array(N), lab = new Array(N);
  const idA = new Array(N), collA = new Array(N);
  const idIndex = new Map();
  for (let i = 0; i < N; i++) {
    const p = points[i];
    tx[i] = p.x; ty[i] = p.y; tz[i] = p.z;
    const u = Math.random() * 2 - 1, a = Math.random() * Math.PI * 2, r = 1.7 + Math.random();
    const s = Math.sqrt(1 - u * u);
    x0[i] = r * s * Math.cos(a); y0[i] = r * s * Math.sin(a); z0[i] = r * u;
    cx[i] = x0[i]; cy[i] = y0[i]; cz[i] = z0[i];
    col[i] = th.accent;
    lab[i] = p.label || "";
    idA[i] = String(p.id != null ? p.id : i);
    collA[i] = p.coll || "";
    idIndex.set(idA[i], i);
  }
  // semantic kNN edges via 3D grid
  const CELL = 0.16, K = 2, grid = new Map();
  const gkey = (a, b, c) => a + "," + b + "," + c;
  for (let i = 0; i < N; i++) {
    const k = gkey(Math.floor(points[i].x / CELL), Math.floor(points[i].y / CELL), Math.floor(points[i].z / CELL));
    let a = grid.get(k); if (!a) { a = []; grid.set(k, a); } a.push(i);
  }
  const edges = [], seen = new Set();
  for (let i = 0; i < N; i++) {
    const ix = Math.floor(points[i].x / CELL), iy = Math.floor(points[i].y / CELL), iz = Math.floor(points[i].z / CELL);
    const cand = [];
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
      const a = grid.get(gkey(ix + dx, iy + dy, iz + dz));
      if (a) for (const j of a) if (j !== i) cand.push(j);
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

  const sxA = new Float32Array(N), syA = new Float32Array(N), dA = new Float32Array(N);
  const view = { yaw: 0.6, pitch: -0.22, zoom: 1, hover: null };
  const scale = Math.min(w, h) * 0.55;
  let auto = true, drag = null, raf = 0, lastT = 0, glow = 0;
  let actCache = [], actRev = -1;
  const t0 = performance.now();
  const entrance = opts.entranceMs || 1400;
  const targetMs = N > 8000 ? 34 : N > 3000 ? 24 : 16;

  function frame(ts) {
    if (canvas._vizGen !== GEN) { raf = 0; mo.disconnect(); return; }
    if (!canvas.offsetParent) { raf = 0; mo.disconnect(); return; }
    if (lastT && ts - lastT < targetMs) {
      raf = _vizNext(canvas, frame); return;
    }
    const dt = Math.min(60, ts - (lastT || ts)); lastT = ts;
    if (auto) view.yaw += dt * 0.00013;
    const elapsed = ts - t0;
    const cyaw = Math.cos(view.yaw), syaw = Math.sin(view.yaw);
    const cp = Math.cos(view.pitch), sp = Math.sin(view.pitch);
    const dist = 3.2;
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
      sxA[i] = w / 2 + x1 * scale * view.zoom * persp;
      syA[i] = h / 2 - y1 * scale * view.zoom * persp;
      dA[i] = z2;
    }
    ctx.clearRect(0, 0, w, h);
    const bg = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, Math.max(w, h) / 1.1);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);
    const ep = Math.max(0, Math.min(1, (elapsed - 250) / 1200));
    const edgeStep = N > 12000 ? 6 : N > 6000 ? 3 : N > 3000 ? 2 : 1;
    if (edges.length && ep > 0) {
      ctx.strokeStyle = _rgba(th.text2, 0.09 * ep);
      ctx.lineWidth = 0.6;
      ctx.beginPath();
      for (let e = 0; e < edges.length; e += edgeStep) {
        const a = edges[e][0], b = edges[e][1];
        ctx.moveTo(sxA[a], syA[a]); ctx.lineTo(sxA[b], syA[b]);
      }
      ctx.stroke();
    }

    const hotTarget = _vizActivityActive() ? 1 : 0;
    const fadeMs = hotTarget > glow ? 380 : 900;
    glow += (hotTarget - glow) * Math.min(1, (dt || 16) / fadeMs);
    const hot = glow > 0.02;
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
      if (actRev !== _vizRev) {
        actRev = _vizRev;
        actCache = [];
        for (const id of _vizActivity.ids) {
          const i = idIndex.get(id);
          if (i !== undefined) actCache.push(i);
        }
      }
      _drawNeuronFiring(ctx, sxA, syA, actCache, th, glow, ts, 460, false);
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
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

  canvas.onmousedown = (e) => {
    drag = { x: e.clientX, y: e.clientY, yaw: view.yaw, pitch: view.pitch };
    auto = false; canvas.style.cursor = "grabbing";
  };
  window.onmouseup = () => { drag = null; canvas.style.cursor = "grab"; };
  canvas.onmousemove = (e) => {
    if (drag) {
      view.yaw = drag.yaw + (e.clientX - drag.x) * 0.008;
      view.pitch = Math.max(-1.5, Math.min(1.5, drag.pitch + (e.clientY - drag.y) * 0.006));
      return;
    }
    const r = canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 11 * 11;
    for (let i = 0; i < N; i++) {
      const dx = sxA[i] - mx, dy = syA[i] - my, d2 = dx * dx + dy * dy;
      if (d2 < bd) { bd = d2; best = i; }
    }
    view.hover = best;
  };
  canvas.onwheel = (e) => {
    e.preventDefault();
    view.zoom = Math.max(0.12, Math.min(90, view.zoom * Math.exp(-e.deltaY * 0.0012)));
  };
  canvas.ondblclick = () => { auto = true; view.zoom = 1; view.yaw = 0.6; view.pitch = -0.22; };
  canvas.style.cursor = "grab";
  if (raf) cancelAnimationFrame(raf);
  raf = _vizNext(canvas, frame);
}

function _kmeans2d(pts, k, iters) {
  const n = pts.length;
  k = Math.min(k, n);
  if (!n || k < 1) return { assign: new Int32Array(0), cent: [] };
  const cent = [], used = new Set();
  while (cent.length < k) {
    const i = Math.floor(Math.random() * n);
    if (used.has(i)) continue;
    used.add(i);
    cent.push({ x: pts[i].x, y: pts[i].y });
  }
  const assign = new Int32Array(n);
  for (let it = 0; it < iters; it++) {
    let moved = false;
    for (let i = 0; i < n; i++) {
      let bi = 0, bd = Infinity;
      for (let c = 0; c < k; c++) {
        const dx = pts[i].x - cent[c].x, dy = pts[i].y - cent[c].y;
        const d = dx * dx + dy * dy;
        if (d < bd) { bd = d; bi = c; }
      }
      if (assign[i] !== bi) { assign[i] = bi; moved = true; }
    }
    const sum = Array.from({ length: k }, () => ({ x: 0, y: 0, n: 0 }));
    for (let i = 0; i < n; i++) {
      const c = assign[i]; sum[c].x += pts[i].x; sum[c].y += pts[i].y; sum[c].n++;
    }
    for (let c = 0; c < k; c++) {
      if (sum[c].n) { cent[c].x = sum[c].x / sum[c].n; cent[c].y = sum[c].y / sum[c].n; }
    }
    if (!moved && it > 0) break;
  }
  return { assign, cent };
}

function _brainEdges(pts) {
  const N = pts.length, CELL = 0.16, K = 2, grid = new Map();
  const key = (a, b, c) => a + "," + b + "," + c;
  for (let i = 0; i < N; i++) {
    const k = key(Math.floor(pts[i].x / CELL), Math.floor(pts[i].y / CELL), Math.floor(pts[i].z / CELL));
    let a = grid.get(k); if (!a) { a = []; grid.set(k, a); } a.push(i);
  }
  const edges = [], seen = new Set();
  for (let i = 0; i < N; i++) {
    const ix = Math.floor(pts[i].x / CELL), iy = Math.floor(pts[i].y / CELL), iz = Math.floor(pts[i].z / CELL);
    const cand = [];
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
      const a = grid.get(key(ix + dx, iy + dy, iz + dz));
      if (a) for (const j of a) if (j !== i) cand.push(j);
    }
    if (cand.length > 12) {
      cand.sort((a, b) => {
        const da = (pts[a].x - pts[i].x) ** 2 + (pts[a].y - pts[i].y) ** 2 + (pts[a].z - pts[i].z) ** 2;
        const db = (pts[b].x - pts[i].x) ** 2 + (pts[b].y - pts[i].y) ** 2 + (pts[b].z - pts[i].z) ** 2;
        return da - db;
      });
    }
    for (let k = 0; k < Math.min(K, cand.length); k++) {
      const j = cand[k], e = i < j ? i + "-" + j : j + "-" + i;
      if (seen.has(e)) continue; seen.add(e); edges.push([i, j]);
    }
  }
  return edges;
}

function drawBrainShell(ctx, rx, ry, th) {
  ctx.beginPath();
  const steps = 160;
  for (let i = 0; i <= steps; i++) {
    const a = (i / steps) * Math.PI * 2;
    const bump = 1 + 0.045 * Math.sin(a * 9 + 0.4) + 0.03 * Math.sin(a * 15 + 1.7)
      + 0.02 * Math.sin(a * 23);
    const ex = Math.cos(a) * rx * bump * (1 + 0.08 * Math.cos(a * 2));
    const ey = Math.sin(a) * ry * bump;
    if (i === 0) ctx.moveTo(ex, ey); else ctx.lineTo(ex, ey);
  }
  ctx.closePath();
  const g = ctx.createRadialGradient(0, -ry * 0.2, ry * 0.2, 0, 0, rx * 1.25);
  g.addColorStop(0, _rgba(th.raised, 0.95));
  g.addColorStop(1, _rgba(th.surface, 0.98));
  ctx.fillStyle = g; ctx.fill();
  ctx.strokeStyle = _rgba(th.accent, 0.55); ctx.lineWidth = 2; ctx.stroke();
  // central fissure
  ctx.beginPath();
  ctx.moveTo(0, -ry * 0.9);
  for (let y = -ry * 0.9; y <= ry * 0.85; y += ry * 0.1) {
    ctx.lineTo(Math.sin(y * 0.02) * rx * 0.03, y);
  }
  ctx.strokeStyle = _rgba(th.border, 0.85); ctx.lineWidth = 1.5; ctx.stroke();
  // sulci / gyri
  ctx.strokeStyle = _rgba(th.border, 0.4); ctx.lineWidth = 1;
  for (const s of [-1, 1]) {
    for (let k = 0; k < 6; k++) {
      ctx.beginPath();
      const yy = -ry * 0.55 + k * ry * 0.26;
      ctx.moveTo(s * rx * 0.1, yy);
      ctx.quadraticCurveTo(s * rx * 0.42, yy - ry * 0.12, s * rx * 0.74, yy + ry * 0.05);
      ctx.stroke();
    }
  }
  // cerebellum
  ctx.beginPath();
  ctx.ellipse(0, ry * 0.8, rx * 0.34, ry * 0.17, 0, 0, Math.PI * 2);
  ctx.fillStyle = _rgba(th.surface, 0.96); ctx.fill();
  ctx.strokeStyle = _rgba(th.accent, 0.4); ctx.stroke();
  // brainstem
  ctx.beginPath();
  ctx.moveTo(-rx * 0.08, ry * 0.92); ctx.lineTo(rx * 0.08, ry * 0.92);
  ctx.lineTo(rx * 0.05, ry * 1.16); ctx.lineTo(-rx * 0.05, ry * 1.16);
  ctx.closePath();
  ctx.fillStyle = _rgba(th.surface, 0.96); ctx.fill();
  ctx.strokeStyle = _rgba(th.accent, 0.35); ctx.stroke();
}

function renderBrain(canvasId, points, opts) {
  opts = opts || {};
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const w = rect.width || 800, h = rect.height || 500;
  canvas.width = Math.max(1, Math.floor(w * dpr));
  canvas.height = Math.max(1, Math.floor(h * dpr));
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const N = points.length;
  if (!N) return;
  const th = _themeVars();
  const mo = new MutationObserver(() => Object.assign(th, _themeVars()));
  mo.observe(document.documentElement,
    { attributes: true, attributeFilter: ["data-theme", "class", "style"] });
  canvas._vizMo = mo;

  const rx = Math.min(w * 0.34, h * 0.62), ry = Math.min(h * 0.30, w * 0.42);
  const R = Math.min(8, Math.max(3, Math.round(Math.sqrt(N) / 22) + 3));
  const { assign, cent } = _kmeans2d(points, R, 12);
  const slots = [[-1, -0.6], [1, -0.6], [-1.05, 0.15], [1.05, 0.15],
                 [-0.35, 0.7], [0.35, 0.7], [0, -1.0], [0, 0.1], [0, 1.05]];
  const order = Array.from({ length: R }, (_, i) => i)
    .sort((a, b) => (cent[a] ? cent[a].x - cent[b].x : 0));
  const slotFor = new Array(R);
  order.forEach((c, i) => { slotFor[c] = slots[i % slots.length]; });

  const st = Array.from({ length: R }, () => ({ x: 0, y: 0, n: 0 }));
  for (let i = 0; i < N; i++) { const c = assign[i]; st[c].x += points[i].x; st[c].y += points[i].y; st[c].n++; }
  const std = Array.from({ length: R }, () => ({ x: 0, y: 0 }));
  for (let i = 0; i < N; i++) {
    const c = assign[i];
    std[c].x += (points[i].x - (st[c].n ? st[c].x / st[c].n : 0)) ** 2;
    std[c].y += (points[i].y - (st[c].n ? st[c].y / st[c].n : 0)) ** 2;
  }
  const regionR = Math.min(rx, ry) * 0.24;
  const bx = new Float32Array(N), by = new Float32Array(N);
  const col = new Array(N), lab = new Array(N);
  for (let i = 0; i < N; i++) {
    const c = assign[i], s = slotFor[c] || [0, 0];
    const mx = st[c].n ? st[c].x / st[c].n : 0, my = st[c].n ? st[c].y / st[c].n : 0;
    const sx = Math.sqrt(std[c].x / Math.max(1, st[c].n)) || 0.3;
    const sy = Math.sqrt(std[c].y / Math.max(1, st[c].n)) || 0.3;
    const ox = Math.max(-1, Math.min(1, (points[i].x - mx) / (sx * 2.2))) * regionR;
    const oy = Math.max(-1, Math.min(1, (points[i].y - my) / (sy * 2.2))) * regionR;
    bx[i] = s[0] * rx * 0.82 + ox;
    by[i] = s[1] * ry * 0.82 + oy;
    col[i] = th.accent;
    lab[i] = points[i].label || "";
    idA[i] = String(points[i].id != null ? points[i].id : i);
    collA[i] = points[i].coll || "";
  }
  const groups = new Map();
  for (let i = 0; i < N; i++) {
    if (!groups.has(col[i])) groups.set(col[i], []);
    groups.get(col[i]).push(i);
  }
  const edges = _brainEdges(points);

  const sxA = new Float32Array(N), syA = new Float32Array(N);
  const view = { zoom: 1, px: 0, py: 0, hover: null };
  let auto = true, drag = null, raf = 0, lastT = 0, glow = 0;
  const t0 = performance.now();
  const entrance = opts.entranceMs || 1500;

  function frame(ts) {
    if (!canvas.offsetParent) { raf = 0; mo.disconnect(); return; }
    const dt = Math.min(60, ts - (lastT || ts)); lastT = ts;
    const elapsed = ts - t0;
    const prog = Math.max(0, Math.min(1, elapsed / entrance));
    const ease = 1 - Math.pow(1 - prog, 3);

    for (let i = 0; i < N; i++) {
      const delay = Math.min(700, i * (700 / Math.max(1, N)));
      const tt = Math.max(0, Math.min(1, (elapsed - delay) / entrance));
      const e = 1 - Math.pow(1 - tt, 3);
      const px = bx[i] * e, py = by[i] * e;
      sxA[i] = w / 2 + view.px + px * view.zoom;
      syA[i] = h / 2 + view.py + py * view.zoom;
    }

    ctx.clearRect(0, 0, w, h);
    const bg = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, Math.max(w, h) / 1.1);
    bg.addColorStop(0, th.surface); bg.addColorStop(1, th.bg);
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);

    ctx.save();
    ctx.translate(w / 2 + view.px, h / 2 + view.py);
    ctx.scale(view.zoom * (0.6 + 0.4 * ease), view.zoom * (0.6 + 0.4 * ease));
    ctx.globalAlpha = 0.6 + 0.4 * ease;
    drawBrainShell(ctx, rx, ry, th);
    // region halos
    for (let c = 0; c < R; c++) {
      const s = slotFor[c] || [0, 0];
      const cxr = s[0] * rx * 0.82, cyr = s[1] * ry * 0.82;
      const g = ctx.createRadialGradient(cxr, cyr, 0, cxr, cyr, regionR * 1.6);
      g.addColorStop(0, _rgba(th.accent, 0.10 * ease));
      g.addColorStop(1, _rgba(th.accent, 0));
      ctx.fillStyle = g;
      ctx.beginPath(); ctx.arc(cxr, cyr, regionR * 1.6, 0, 6.2832); ctx.fill();
    }
    ctx.globalAlpha = 1;
    ctx.restore();

    const ep = Math.max(0, Math.min(1, (elapsed - 300) / 1100));
    if (edges.length && ep > 0) {
      ctx.strokeStyle = _rgba(th.text2, 0.12 * ep);
      ctx.lineWidth = 0.7;
      ctx.beginPath();
      for (let e = 0; e < edges.length; e++) {
        const a = edges[e][0], b = edges[e][1];
        ctx.moveTo(sxA[a], syA[a]); ctx.lineTo(sxA[b], syA[b]);
      }
      ctx.stroke();
    }

    const pulse = 0.75 + 0.25 * Math.sin(ts / 700);
    ctx.globalCompositeOperation = "lighter";
    for (const [color, ids] of groups) {
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.12 * ease * pulse;
      for (const i of ids) {
        ctx.beginPath(); ctx.arc(sxA[i], syA[i], 3.0, 0, 6.2832); ctx.fill();
      }
      ctx.globalAlpha = 0.35 + 0.65 * ease;
      for (const i of ids) {
        ctx.beginPath(); ctx.arc(sxA[i], syA[i], 1.5, 0, 6.2832); ctx.fill();
      }
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";

    if (view.hover != null && view.hover < N) {
      const i = view.hover;
      ctx.strokeStyle = th.text; ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.arc(sxA[i], syA[i], 6, 0, 6.2832); ctx.stroke();
      const txt = String(lab[i] || "").slice(0, 70);
      ctx.font = "12px system-ui, sans-serif";
      const tw = Math.min(430, ctx.measureText(txt).width + 18);
      let bx2 = sxA[i] + 10, by2 = syA[i] + 10;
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

  canvas.onmousedown = (e) => {
    drag = { x: e.clientX, y: e.clientY, px: view.px, py: view.py };
    auto = false; canvas.style.cursor = "grabbing";
  };
  window.onmouseup = () => { drag = null; canvas.style.cursor = "grab"; };
  canvas.onmousemove = (e) => {
    if (drag) {
      view.px = drag.px + (e.clientX - drag.x);
      view.py = drag.py + (e.clientY - drag.y);
      return;
    }
    const r = canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 11 * 11;
    for (let i = 0; i < N; i++) {
      const dx = sxA[i] - mx, dy = syA[i] - my, d2 = dx * dx + dy * dy;
      if (d2 < bd) { bd = d2; best = i; }
    }
    view.hover = best;
  };
  canvas.onwheel = (e) => {
    e.preventDefault();
    view.zoom = Math.max(0.15, Math.min(40, view.zoom * Math.exp(-e.deltaY * 0.0012)));
  };
  canvas.ondblclick = () => { view.zoom = 1; view.px = 0; view.py = 0; };
  canvas.style.cursor = "grab";
  if (raf) cancelAnimationFrame(raf);
  raf = _vizNext(canvas, frame);
}

let _BRAIN_MESH = null;
function _brainMesh() {
  if (_BRAIN_MESH) return _BRAIN_MESH;
  const segs = [], verts = [];
  function addSurface(fn, latN, lonN, lonStep, filter) {
    const P = [];
    for (let i = 0; i <= latN; i++) {
      P[i] = [];
      for (let j = 0; j <= lonN; j++) P[i][j] = fn(i / latN, j / lonN);
    }
    for (let i = 0; i <= latN; i++) {
      for (let j = 0; j < lonN; j++) segs.push([P[i][j], P[i][j + 1]]);
    }
    for (let j = 0; j <= lonN; j += lonStep) {
      for (let i = 0; i < latN; i++) segs.push([P[i][j], P[i + 1][j]]);
    }
    for (let i = 0; i <= latN; i++) {
      for (let j = 0; j <= lonN; j++) {
        if ((i === 0 || i === latN) && j > 0) continue;
        const pt = P[i][j];
        if (!filter || filter(pt)) verts.push(pt);
      }
    }
  }
  // Cerebrum: one continuous mass (no two-cheek split), frontal taper,
  // temporal-lobe bulge, midline longitudinal fissure groove.
  addSurface((u, v) => {
    const theta = u * Math.PI, phi = v * 2 * Math.PI;
    const nx = Math.sin(theta) * Math.cos(phi);
    const ny = Math.cos(theta);
    const nz = Math.sin(theta) * Math.sin(phi);
    const front = Math.max(0, nz), back = Math.max(0, -nz);
    let ax = 0.72, ay = 0.46, az = 0.82;
    ax *= 1 - 0.18 * front * front;
    ay *= 1 - 0.10 * front;
    ax *= 1 - 0.10 * back * back;
    const temp = Math.max(0, -ny) * Math.max(0, 1 - Math.abs(nz - 0.10) / 0.55);
    ax += 0.09 * temp;
    const gyri = 1 + 0.03 * Math.sin(7 * phi) * Math.sin(4 * theta)
      + 0.02 * Math.sin(13 * phi) * Math.sin(6 * theta + 1);
    let x = nx * ax * gyri;
    let y = ny * ay * gyri;
    let z = nz * az * gyri;
    const mid = Math.max(0, 1 - Math.abs(nx) / 0.16) * Math.max(0, ny);
    y -= 0.07 * mid;
    if (ny < -0.5) y *= 0.95;
    return { x, y, z };
  }, 22, 40, 3, null);
  // Cerebellum: tucked under the back-bottom.
  addSurface((u, v) => {
    const theta = u * Math.PI, phi = v * 2 * Math.PI;
    const r = 1 + 0.02 * Math.sin(12 * phi);
    return {
      x: Math.sin(theta) * Math.cos(phi) * 0.34 * r,
      y: -0.36 + Math.cos(theta) * 0.20 * r,
      z: -0.52 + Math.sin(theta) * Math.sin(phi) * 0.24 * r,
    };
  }, 10, 24, 3, null);
  // Brainstem: below, slightly forward of the cerebellum.
  addSurface((u, v) => {
    const y = -0.28 - u * 0.5;
    const r = 0.13 - u * 0.04;
    const phi = v * 2 * Math.PI;
    return { x: Math.cos(phi) * r, y, z: -0.28 + Math.sin(phi) * r * 0.8 };
  }, 6, 16, 4, null);
  _BRAIN_MESH = { segs, verts };
  return _BRAIN_MESH;
}

const BRAIN_REGIONS = (() => {
  const n = 10, out = [], ga = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < n; i++) {
    const y = 1 - (i / (n - 1)) * 2;
    const r = Math.sqrt(Math.max(0, 1 - y * y));
    const th = ga * i;
    out.push({ n: "region " + (i + 1), x: Math.cos(th) * r, y: y, z: Math.sin(th) * r,
               rx: 0.3, ry: 0.3, rz: 0.3 });
  }
  return out;
})();

function _kmeans3d(pts, k, iters) {
  const n = pts.length;
  k = Math.min(k, n);
  if (!n || k < 1) return { assign: new Int32Array(0), cent: [] };
  const cent = [], used = new Set();
  while (cent.length < k) {
    const i = Math.floor(Math.random() * n);
    if (used.has(i)) continue;
    used.add(i);
    cent.push({ x: pts[i].x, y: pts[i].y, z: pts[i].z });
  }
  const assign = new Int32Array(n);
  for (let it = 0; it < iters; it++) {
    let moved = false;
    for (let i = 0; i < n; i++) {
      let bi = 0, bd = Infinity;
      for (let c = 0; c < k; c++) {
        const dx = pts[i].x - cent[c].x, dy = pts[i].y - cent[c].y, dz = pts[i].z - cent[c].z;
        const d = dx * dx + dy * dy + dz * dz;
        if (d < bd) { bd = d; bi = c; }
      }
      if (assign[i] !== bi) { assign[i] = bi; moved = true; }
    }
    const sum = Array.from({ length: k }, () => ({ x: 0, y: 0, z: 0, n: 0 }));
    for (let i = 0; i < n; i++) {
      const c = assign[i];
      sum[c].x += pts[i].x; sum[c].y += pts[i].y; sum[c].z += pts[i].z; sum[c].n++;
    }
    for (let c = 0; c < k; c++) {
      if (sum[c].n) {
        cent[c].x = sum[c].x / sum[c].n;
        cent[c].y = sum[c].y / sum[c].n;
        cent[c].z = sum[c].z / sum[c].n;
      }
    }
    if (!moved && it > 0) break;
  }
  return { assign, cent };
}

function renderBrain3D(canvasId, points, opts) {
  opts = opts || {};
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const N = points.length;
  if (!N) return;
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

  const mesh = _brainMesh();
  const segs = mesh.segs, V = mesh.verts;
  const col = new Array(N), lab = new Array(N);
  const idA = new Array(N), collA = new Array(N);
  const idIndex = new Map();
  const VL = Math.max(1, V.length);
  const vdir = new Array(VL);
  for (let k = 0; k < VL; k++) {
    const v = V[k];
    const m = Math.hypot(v.x, v.y, v.z) || 1;
    vdir[k] = [v.x / m, v.y / m, v.z / m];
  }
  const NB = 6, neighbors = new Array(VL);
  for (let k = 0; k < VL; k++) {
    const v = V[k], arr = [];
    for (let j = 0; j < VL; j++) {
      if (j === k) continue;
      const dx = v.x - V[j].x, dy = v.y - V[j].y, dz = v.z - V[j].z;
      arr.push([j, dx * dx + dy * dy + dz * dz]);
    }
    arr.sort((a, b) => a[1] - b[1]);
    neighbors[k] = arr.slice(0, NB).map(a => a[0]);
  }
  const P = new Float32Array(N * 3);
  for (let i = 0; i < N; i++) {
    let dx = points[i].x, dy = points[i].y, dz = points[i].z;
    const dm = Math.hypot(dx, dy, dz);
    let best = i % VL, bd = -2;
    if (dm > 1e-6) {
      dx /= dm; dy /= dm; dz /= dm;
      for (let k = 0; k < VL; k++) {
        const d = dx * vdir[k][0] + dy * vdir[k][1] + dz * vdir[k][2];
        if (d > bd) { bd = d; best = k; }
      }
    }
    const v = V[best] || { x: 0, y: 0, z: 0 };
    const nb = neighbors[best] || [];
    let px = v.x, py = v.y, pz = v.z;
    if (nb.length >= 2) {
      const n1 = V[nb[Math.floor(Math.random() * nb.length)]];
      const n2 = V[nb[Math.floor(Math.random() * nb.length)]];
      let a = Math.random(), b = Math.random();
      if (a + b > 1) { a = 1 - a; b = 1 - b; }
      px = v.x + a * (n1.x - v.x) + b * (n2.x - v.x);
      py = v.y + a * (n1.y - v.y) + b * (n2.y - v.y);
      pz = v.z + a * (n1.z - v.z) + b * (n2.z - v.z);
    } else if (nb.length === 1) {
      const n1 = V[nb[0]], t = Math.random();
      px = v.x + t * (n1.x - v.x);
      py = v.y + t * (n1.y - v.y);
      pz = v.z + t * (n1.z - v.z);
    }
    P[i * 3] = px;
    P[i * 3 + 1] = py;
    P[i * 3 + 2] = pz;
    col[i] = th.accent;
    lab[i] = points[i].label || "";
    idA[i] = String(points[i].id != null ? points[i].id : i);
    collA[i] = points[i].coll || "";
    idIndex.set(idA[i], i);
  }

  const sxP = new Float32Array(N), syP = new Float32Array(N), dzP = new Float32Array(N);
  const view = { yaw: 0.7, pitch: -0.18, zoom: 1, hover: null };
  const scale = Math.min(w, h) * 0.33;
  let auto = true, drag = null, raf = 0, lastT = 0, glow = 0;
  let actCache = [], actRev = -1;
  const buckets = [[], [], []];
  const t0 = performance.now();
  const entrance = opts.entranceMs || 1600;
  const targetMs = N > 8000 ? 34 : N > 3000 ? 24 : 16;

  function frame(ts) {
    if (canvas._vizGen !== GEN) { raf = 0; mo.disconnect(); return; }
    if (!canvas.offsetParent) { raf = 0; mo.disconnect(); return; }
    if (lastT && ts - lastT < targetMs) {
      raf = _vizNext(canvas, frame); return;
    }
    const dt = Math.min(60, ts - (lastT || ts)); lastT = ts;
    if (auto) view.yaw += dt * 0.00012;
    const elapsed = ts - t0;
    const shellIn = Math.min(1, elapsed / 700);
    const cyaw = Math.cos(view.yaw), syaw = Math.sin(view.yaw);
    const cp = Math.cos(view.pitch), sp = Math.sin(view.pitch);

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
      const ax = w / 2 + rax * scale * view.zoom * pa;
      const ay = h / 2 - ray * scale * view.zoom * pa;
      const bx = w / 2 + rbx * scale * view.zoom * pb;
      const by = h / 2 - rby * scale * view.zoom * pb;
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
      sxP[i] = w / 2 + x1 * scale * view.zoom * persp;
      syP[i] = h / 2 - y1 * scale * view.zoom * persp;
      dzP[i] = z2;
    }

    const ep = Math.max(0, Math.min(1, (elapsed - 350) / 1100));

    const pulse = 0.8 + 0.2 * Math.sin(ts / 650);
    const hotTarget = _vizActivityActive() ? 1 : 0;
    const fadeMs = hotTarget > glow ? 380 : 900;
    glow += (hotTarget - glow) * Math.min(1, (dt || 16) / fadeMs);
    const hot = glow > 0.02;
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
      if (actRev !== _vizRev) {
        actRev = _vizRev;
        actCache = [];
        for (const id of _vizActivity.ids) {
          const i = idIndex.get(id);
          if (i !== undefined) actCache.push(i);
        }
      }
      let act = actCache;
      if (act.length > 120) {
        const step = act.length / 120, sampled = [];
        for (let k = 0; k < 120; k++) sampled.push(act[Math.floor(k * step)]);
        act = sampled;
      }
      const bolts = _boltLinks3D(P, act, 2.5);
      _drawLightning(ctx, sxP, syP, act, bolts, th, glow, ts);
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";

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

  canvas.onmousedown = (e) => {
    drag = { x: e.clientX, y: e.clientY, yaw: view.yaw, pitch: view.pitch };
    auto = false; canvas.style.cursor = "grabbing";
  };
  window.onmouseup = () => { drag = null; canvas.style.cursor = "grab"; };
  canvas.onmousemove = (e) => {
    if (drag) {
      view.yaw = drag.yaw + (e.clientX - drag.x) * 0.008;
      view.pitch = Math.max(-1.5, Math.min(1.5, drag.pitch + (e.clientY - drag.y) * 0.006));
      return;
    }
    const r = canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 12 * 12;
    for (let i = 0; i < N; i++) {
      const dx = sxP[i] - mx, dy = syP[i] - my, d2 = dx * dx + dy * dy;
      if (d2 < bd) { bd = d2; best = i; }
    }
    view.hover = best;
  };
  canvas.onwheel = (e) => {
    e.preventDefault();
    view.zoom = Math.max(0.2, Math.min(30, view.zoom * Math.exp(-e.deltaY * 0.0012)));
  };
  canvas.ondblclick = () => { auto = true; view.zoom = 1; view.yaw = 0.7; view.pitch = -0.18; };
  canvas.style.cursor = "grab";
  if (raf) cancelAnimationFrame(raf);
  raf = _vizNext(canvas, frame);
}

document.querySelectorAll("#chips-viz-mode .hw-chip").forEach(b => {
  b.addEventListener("click", () => {
    document.querySelectorAll("#chips-viz-mode .hw-chip").forEach(x => x.classList.remove("active"));
    b.classList.add("active");
  });
});

async function runMemoryViz() {
  const meta = $("#memory-viz-meta");
  const st = $("#memory-viz-status");
  const legend = $("#memory-viz-legend");
  const chosen = [...document.querySelectorAll("[data-viz-coll]:checked")].map(c => c.dataset.vizColl);
  const obsOn = !!document.querySelector("[data-viz-obs]:checked");
  if (!chosen.length && !obsOn) { if (meta) meta.textContent = "Select at least one memory layer."; return; }
  const layers = chosen.length + (obsOn ? 1 : 0);
  const maxTotal = Number($("#memory-viz-max")?.value || 0) || 0;
  const perColl = maxTotal > 0 ? Math.max(10, Math.floor(maxTotal / Math.max(1, layers))) : 0;
  if (meta) meta.textContent = "projecting…";
  const palette = _vizPalette();
  const all = [];
  let dim = 0, method = "";
  const counts = [];
  try {
    for (let ci = 0; ci < chosen.length; ci++) {
      const name = chosen[ci];
      const color = palette[ci % palette.length];
      const q = perColl > 0 ? `?max=${perColl}` : "";
      const r = await api("GET", `/api/addons/qdrant/collections/${encodeURIComponent(name)}/points3d${q}`);
      dim = dim || r.dim || 0;
      method = r.method || method;
      const arr = r.points || [];
      for (const p of arr) all.push({ x: p.x, y: p.y, z: p.z, label: p.label, color, id: p.id, coll: name });
      counts.push([name, arr.length]);
    }
    if (obsOn) {
      try {
        const r = await api("GET", "/api/addons/graph/obsidian/notes3d");
        const arr = (r.points || []).slice(0, perColl > 0 ? perColl : 99999);
        for (const p of arr) {
          all.push({ x: p.x, y: p.y, z: p.z, label: p.label,
                     color: palette[chosen.length % palette.length],
                     id: p.id, coll: "obsidian" });
        }
        counts.push(["Obsidian vault", arr.length]);
      } catch (e) {
        counts.push(["Obsidian: " + (e.message || "unavailable"), 0]);
      }
    }
    if (all.length < 2) { if (meta) meta.textContent = "Not enough points to graph."; return; }
    if (meta) meta.textContent = `${all.length} points · ${layers} layer(s) · ${dim ? dim + "-d" : "obsidian links"}`;
    if (st) st.textContent = chosen.length + " layers";
    if (legend) legend.innerHTML = counts.map(([n, c], i) => {
      const color = palette[i % palette.length];
      return `<div style="display:flex; align-items:center; gap:8px; margin:3px 0"><span style="width:10px; height:10px; border-radius:50%; background:${color}"></span><span style="overflow-wrap:anywhere">${escHtml(n)}</span><span class="hint" style="margin-left:auto">${c}</span></div>`;
    }).join("");
    const mode = document.querySelector("#chips-viz-mode .hw-chip.active")?.dataset.vizMode || "points";
    if (mode === "brain") renderBrain3D("memory-viz-canvas", all, { entranceMs: 1600 });
    else renderCloud3D("memory-viz-canvas", all, { entranceMs: 1500 });
    startVizActivityPolling();
  } catch (e) { if (meta) meta.textContent = e.message; }
}

on("#memory-viz-refresh", "click", () => loadVizCollections());

on("#memory-graph-refresh", "click", () => loadMemoryGraph());
on("#memory-viz-run", "click", () => runMemoryViz());

// ---------- Farm Addons: RAG (Qdrant) ----------
async function loadRagProviders() {
  const card = $("#rag-providers-card");
  if (card) card.style.display = "";
  document.querySelectorAll("[id^='rag-panel-']").forEach(el => { el.style.display = "none"; });
  const host = $("#rag-providers");
  if (!host) return;
  try {
    const r = await api("GET", "/api/addons/rag/providers");
    const ps = r.providers || [];
    if (!ps.length) { host.textContent = "No RAG providers available."; return; }
    host.innerHTML = ps.map(p => {
      const st = p.running ? "running"
        : p.installed ? "stopped"
        : p.available ? "not installed" : "docker missing";
      return `<div class="card" data-rag-open="${p.id}" style="margin:0; padding:12px; border:1px solid var(--border-soft); cursor:pointer">` +
        `<div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap">` +
        `<i class="fa-solid fa-database" style="color:var(--accent)"></i>` +
        `<b style="font-size:1.02em">${p.name}</b>` +
        `<span class="serving-ind">${st}</span>` +
        `<i class="fa-solid fa-chevron-right" style="margin-left:auto; opacity:.55"></i></div>` +
        `<div class="hint" style="margin-top:4px">${p.description || ""}</div></div>`;
    }).join("");
    host.querySelectorAll("[data-rag-open]").forEach(b =>
      b.addEventListener("click", () => openRagProvider(b.dataset.ragOpen)));
  } catch (e) { host.textContent = e.message; }
}

function openRagProvider(id) {
  const card = $("#rag-providers-card");
  if (card) card.style.display = "none";
  document.querySelectorAll("[id^='rag-panel-']").forEach(el => { el.style.display = "none"; });
  const panel = $(`#rag-panel-${id}`);
  if (panel) panel.style.display = "";
  if (id === "qdrant") loadAddonsRag();
}

function ragBackToProviders() { loadRagProviders(); }

on("#rag-back", "click", ragBackToProviders);

async function loadAddonsRag() {
  try {
    const s = await api("GET", "/api/addons/qdrant/status");
    const st = $("#qdrant-status");
    if (st) st.textContent = s.docker?.available
      ? `Docker ok · container ${s.container?.status || "?"}`
      : "Docker not installed";
    const banner = $("#qdrant-banner");
    if (banner) {
      if (!s.docker?.available) {
        const ins = s.docker?.install || {};
        banner.style.display = "";
        banner.innerHTML = `Docker is required for Qdrant. Install for <b>${ins.os || ""}</b>: ` +
          `<a href="${ins.generic || ins.linux || "https://docs.docker.com/get-docker/"}" target="_blank" rel="noopener">Get Docker</a>` +
          (ins.note ? ` — ${ins.note}` : "");
      } else if (!s.container?.running) {
        banner.style.display = "";
        banner.innerHTML = "Qdrant container is not running. Click <b>Install / start Qdrant</b>.";
      } else {
        banner.style.display = "none";
      }
    }
    const instEl = $("#qdrant-install");
    if (instEl) instEl.style.display = s.container.running ? "none" : "";
    const stopEl = $("#qdrant-stop");
    if (stopEl) stopEl.style.display = s.container.running ? "" : "none";
    const restEl = $("#qdrant-restart");
    if (restEl) restEl.style.display = s.container.exists ? "" : "none";
    const unEl = $("#qdrant-uninstall");
    if (unEl) unEl.style.display = s.container.exists ? "" : "none";
    const dash = $("#qdrant-dashboard");
    if (dash) {
      if (s.dashboard) { dash.style.display = ""; dash.href = s.dashboard; }
      else { dash.style.display = "none"; dash.href = "#"; }
    }
    await loadQdrantCollections();
    await loadQdrantConfig();
    await loadRagIngest();
  } catch (e) { toast(e.message, "bad"); }
}

async function loadQdrantCollections() {
  const host = $("#qdrant-collections");
  if (!host) return;
  try {
    const r = await api("GET", "/api/addons/qdrant/collections");
    const names = r.collections || [];
    const cnt = $("#qdrant-collections-count");
    if (cnt) cnt.textContent = names.length + (names.length === 1 ? " collection" : " collections");
    if (!names.length) {
      host.innerHTML = '<span class="hint">No collections (or none granted to this key).</span>';
      return;
    }
    host.innerHTML = names.map(n =>
      `<div class="server-chip" style="display:flex; align-items:center; gap:10px; padding:8px 10px">` +
      `<i class="fa-solid fa-layer-group" style="color:var(--accent)"></i>` +
      `<b style="flex:1; overflow-wrap:anywhere">${n}</b>` +
      `<button class="small danger" data-qdrant-del="${n}"><i class="fa-solid fa-trash"></i> Delete</button></div>`
    ).join("");
    host.querySelectorAll("[data-qdrant-del]").forEach(b => {
      b.addEventListener("click", async () => {
        const name = b.dataset.qdrantDel;
        if (!await uiConfirm(`Delete collection "${name}"? This cannot be undone.`)) return;
        try {
          await api("DELETE", `/api/addons/qdrant/collections/${encodeURIComponent(name)}`);
          toast("Deleted", "ok"); loadQdrantCollections();
        } catch (e) { toast(e.message, "bad"); }
      });
    });
  } catch (e) { host.textContent = e.message; }
}

async function _qdrantAction(url, okMsg) {
  try { await api("POST", url); if (okMsg) toast(okMsg, "ok"); await loadAddonsRag(); }
  catch (e) { toast(e.message, "bad"); }
}

async function loadQdrantConfig() {
  const set = (id, v) => { const el = $(id); if (el && v !== undefined && v !== null) el.value = v; };
  try {
    const c = await api("GET", "/api/addons/qdrant/config");
    set("#qdrant-cfg-container", c.container);
    set("#qdrant-cfg-image", c.image);
    set("#qdrant-cfg-http", c.http_port);
    set("#qdrant-cfg-grpc", c.grpc_port);
    set("#qdrant-cfg-restart", c.restart);
    set("#qdrant-cfg-storage", c.storage_dir);
    set("#qdrant-cfg-bindmode", c.bind_mode);
    set("#qdrant-cfg-extra", (c.extra_args || []).join(" "));
    set("#qdrant-cfg-bindhost", c.bind_host || "127.0.0.1");
    const ak = $("#qdrant-cfg-apikey");
    if (ak) { ak.value = ""; ak.placeholder = c.api_key_set ? "(set — leave blank to keep)" : "(auto-generated on install)"; }
  } catch (e) { /* config endpoint is admin-only */ }
}

on("#qdrant-cfg-save", "click", async () => {
  const body = {
    container: $("#qdrant-cfg-container")?.value,
    image: $("#qdrant-cfg-image")?.value,
    http_port: Number($("#qdrant-cfg-http")?.value) || undefined,
    grpc_port: Number($("#qdrant-cfg-grpc")?.value) || undefined,
    restart: $("#qdrant-cfg-restart")?.value,
    storage_dir: $("#qdrant-cfg-storage")?.value,
    bind_mode: $("#qdrant-cfg-bindmode")?.value,
    extra_args: ($("#qdrant-cfg-extra")?.value || "").trim(),
    bind_host: $("#qdrant-cfg-bindhost")?.value,
    api_key: $("#qdrant-cfg-apikey")?.value,
  };
  Object.keys(body).forEach(k => { if (body[k] === "" || body[k] === undefined) delete body[k]; });
  try {
    await api("PATCH", "/api/addons/qdrant/config", body);
    const m = $("#qdrant-cfg-msg"); if (m) m.textContent = "Saved — click Recreate to apply.";
    toast("Docker config saved", "ok");
  } catch (e) { toast(e.message, "bad"); }
});

on("#qdrant-recreate", "click", async () => {
  if (!await uiConfirm("Recreate the Qdrant container with the saved config? Data on the storage bind is preserved.")) return;
  try {
    const r = await api("POST", "/api/addons/qdrant/recreate");
    toast(r.ok ? "Recreated" : "Recreate failed", r.ok ? "ok" : "bad");
    await loadAddonsRag();
  } catch (e) { toast(e.message, "bad"); }
});

on("#qdrant-install", "click", () => _qdrantAction("/api/addons/qdrant/install", "Qdrant started"));
on("#qdrant-stop", "click", () => _qdrantAction("/api/addons/qdrant/stop", "Qdrant stopped"));
on("#qdrant-restart", "click", () => _qdrantAction("/api/addons/qdrant/restart", "Qdrant restarted"));
on("#qdrant-refresh", "click", () => loadAddonsRag());
on("#qdrant-create", "click", async () => {
  const name = ($("#qdrant-new-name")?.value || "").trim();
  const size = Number($("#qdrant-new-size")?.value) || 768;
  const distance = $("#qdrant-new-distance")?.value || "Cosine";
  if (!name) { toast("Collection name required", "bad"); return; }
  try {
    await api("POST", "/api/addons/qdrant/collections", { name, size, distance });
    $("#qdrant-new-name").value = "";
    toast("Created " + name, "ok"); loadQdrantCollections();
  } catch (e) { toast(e.message, "bad"); }
});
async function loadRagIngest() {
  const sel = $("#rag-ingest-model");
  if (!sel) return;
  try {
    const r = await api("GET", "/api/addons/rag/embedding-models");
    const models = r.models || [];
    const cur = sel.value;
    sel.innerHTML = models.length
      ? models.map(m => `<option value="${escHtml(m.id)}">${escHtml(m.id)}${m.likely_embedding ? " · embedding" : ""}</option>`).join("")
      : '<option value="">no models served</option>';
    if (cur && models.some(m => m.id === cur)) sel.value = cur;
    else {
      const emb = models.find(m => m.likely_embedding);
      if (emb) sel.value = emb.id;
    }
  } catch (e) {
    sel.innerHTML = `<option value="">models unavailable: ${escHtml(e.message)}</option>`;
  }
  try {
    const c = await api("GET", "/api/addons/qdrant/collections");
    const dl = $("#rag-ingest-coll-list");
    if (dl) dl.innerHTML = (c.collections || []).map(n => `<option value="${escHtml(n)}"></option>`).join("");
  } catch (_) {}
}

async function ragIngestRun() {
  const model = $("#rag-ingest-model")?.value || "";
  const collection = ($("#rag-ingest-collection")?.value || "").trim();
  const type = $("#rag-ingest-source-type")?.value || "file";
  const value = ($("#rag-ingest-source-value")?.value || "").trim();
  const msg = $("#rag-ingest-msg");
  if (!model) { toast("pick an embedding model", "bad"); return; }
  if (!collection) { toast("collection name required", "bad"); return; }
  if (!value) { toast("source is empty", "bad"); return; }
  const source = type === "url" ? { type: "url", url: value }
    : type === "text" ? { type: "text", text: value, label: "pasted" }
    : { type: "file", path: value };
  const payload = {
    collection, model, sources: [source],
    chunk_size: Number($("#rag-ingest-chunk")?.value) || 900,
    overlap: Number($("#rag-ingest-overlap")?.value) || 0,
    distance: $("#rag-ingest-distance")?.value || "Cosine",
  };
  if (msg) msg.textContent = "ingesting…";
  try {
    const r = await api("POST", "/api/addons/rag/ingest", payload);
    if (msg) msg.textContent = `Ingested ${r.upserted} chunks (dim ${r.dim}) into ${r.collection}.`;
    toast("Ingested " + r.upserted + " chunks", "ok");
    loadQdrantCollections(); loadRagIngest();
  } catch (e) {
    if (msg) msg.textContent = "failed: " + e.message;
    toast(e.message, "bad");
  }
}

on("#rag-ingest-run", "click", ragIngestRun);

on("#qdrant-logs-btn", "click", async () => {
  const pre = $("#qdrant-logs");
  if (!pre) return;
  try {
    const r = await api("GET", "/api/addons/qdrant/logs?tail=200");
    pre.style.display = "";
    pre.textContent = (r.out || "") + (r.err ? "\n" + r.err : "");
  } catch (e) { toast(e.message, "bad"); }
});



/* ---------------- Agent terminals (xterm.js + PTYs over /ws/terminal) ---- */
let _termData = null;
let _termPanes = [];
let _adminTabs = null;
let _termInitialized = false;
const _TERM_STATE_KEY = "farm-term-panes";

function _termStatus(msg) {
  const el = $("#term-status");
  if (el) el.textContent = msg;
}
function _termUid() {
  return "t" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
}
function _termAgentInfo(id) {
  return ((_termData && _termData.agents) || []).find(a => a.id === id) || null;
}
function _termBaseAgent(x) { return (x || "").replace(/^install:/, ""); }

function _termSaveState() {
  const st = _termPanes.map(p => ({
    id: p.id, agent: p.agent, cwd: p.cwdEl.value || "", session: p.session || "",
  }));
  try { sessionStorage.setItem(_TERM_STATE_KEY, JSON.stringify(st)); } catch (_) {}
}
function _termLoadState() {
  try {
    const raw = sessionStorage.getItem(_TERM_STATE_KEY);
    if (!raw) return null;
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? arr : null;
  } catch (_) { return null; }
}

async function loadTerminalStatus() {
  const line = $("#term-status-line");
  try {
    _termData = await api("GET", "/api/terminal/status");
  } catch (e) {
    if (line) line.textContent = "status unavailable: " + e.message;
    return;
  }
  renderTerminalStatus();
}

function renderTerminalStatus() {
  const s = _termData;
  if (!s) return;
  const line = $("#term-status-line");
  const newBtn = $("#term-new");
  if (newBtn) newBtn.disabled = !s.enabled;
  if (line) {
    if (!s.pty) {
      line.innerHTML = `<span class="status-bad">${escHtml(s.reason || "Agent terminals are not supported on this platform.")}</span>`;
    } else if (!s.enabled) {
      line.innerHTML = '<span style="color:#d29922">Agent terminals are disabled on this host.</span>';
    } else {
      line.innerHTML = `roots: <code>${escHtml((s.roots || []).join("  ·  "))}</code>`;
    }
  }
  _termPanes.forEach(p => termPaneRender(p));
  _renderTermSessions(s.sessions || []);
}

function _agentOptions(selected) {
  return ((_termData && _termData.agents) || []).map(a =>
    `<option value="${escHtml(a.id)}"${a.id === selected ? " selected" : ""}>${escHtml(a.label)}${a.installed ? "" : " (not installed)"}</option>`).join("");
}

function termPaneRender(pane) {
  if (!pane || !pane.el) return;
  const a = _termAgentInfo(pane.agent);
  pane.selectEl.innerHTML = _agentOptions(pane.agent);
  if (a) {
    if (a.installed) {
      pane.statusEl.textContent = `● ${a.label} ready`;
      pane.statusEl.style.color = "#3fb950";
      pane.installBtn.style.display = "none";
      pane.connectBtn.disabled = false;
    } else {
      pane.statusEl.textContent = `● ${a.label} not installed`;
      pane.statusEl.style.color = "#d29922";
      const av = !!(a.install && a.install.available);
      pane.installBtn.style.display = av ? "" : "none";
      pane.installBtn.disabled = !av;
      pane.connectBtn.disabled = true;
    }
  } else {
    pane.statusEl.textContent = "";
    pane.installBtn.style.display = "none";
    pane.connectBtn.disabled = false;
  }
}

function termCreatePane(opts) {
  opts = opts || {};
  const grid = $("#term-grid");
  if (!grid) return null;
  const id = opts.id || _termUid();
  const agent = opts.agent ||
    ((_termData && (_termData.agents || []).find(a => a.installed) || {}).id) ||
    "opencode";
  const el = document.createElement("div");
  el.className = "term-pane";
  el.dataset.tid = id;
  el.innerHTML = `
    <div class="term-pane-head">
      <select class="term-pane-agent">${_agentOptions(agent)}</select>
      <input class="term-pane-cwd" id="term-cwd-${id}" placeholder="cwd (blank = default root)">
      <button class="small term-pane-folder" title="Pick folder"><i class="fa-solid fa-folder-open"></i></button>
      <button class="small term-pane-connect" style="background:var(--accent-dim); color:var(--accent); border-color:var(--accent)"><i class="fa-solid fa-play"></i> Connect</button>
      <button class="small term-pane-install" style="display:none"><i class="fa-solid fa-download"></i> Install</button>
      <button class="small term-pane-disconnect" title="Disconnect"><i class="fa-solid fa-plug"></i></button>
      <button class="small danger term-pane-kill" title="Kill session"><i class="fa-solid fa-power-off"></i></button>
      <button class="small term-pane-clear" title="Clear"><i class="fa-solid fa-eraser"></i></button>
      <span class="term-pane-status hint" style="margin-left:auto"></span>
      <button class="small term-pane-close" title="Close pane"><i class="fa-solid fa-xmark"></i></button>
    </div>
    <div class="term-pane-host"></div>`;
  grid.appendChild(el);

  const pane = {
    id, agent, session: opts.session || "", installer: false,
    el,
    hostEl: el.querySelector(".term-pane-host"),
    selectEl: el.querySelector(".term-pane-agent"),
    cwdEl: el.querySelector(".term-pane-cwd"),
    statusEl: el.querySelector(".term-pane-status"),
    connectBtn: el.querySelector(".term-pane-connect"),
    installBtn: el.querySelector(".term-pane-install"),
    disconnectBtn: el.querySelector(".term-pane-disconnect"),
    killBtn: el.querySelector(".term-pane-kill"),
    clearBtn: el.querySelector(".term-pane-clear"),
    closeBtn: el.querySelector(".term-pane-close"),
    folderBtn: el.querySelector(".term-pane-folder"),
    term: null, fit: null, ws: null, observer: null,
  };
  pane.cwdEl.value = opts.cwd || "";
  if (pane.selectEl.querySelector(`option[value="${agent}"]`)) pane.selectEl.value = agent;

  if (window.Terminal) {
    pane.term = new window.Terminal({
      cursorBlink: true, fontSize: 13,
      fontFamily: "JetBrains Mono, Menlo, monospace",
      scrollback: 5000,
      theme: { background: "#0d1117", foreground: "#e6edf3" },
    });
    const Fit = window.FitAddon && window.FitAddon.FitAddon;
    if (Fit) { pane.fit = new Fit(); pane.term.loadAddon(pane.fit); }
    pane.term.open(pane.hostEl);
    try { pane.fit && pane.fit.fit(); } catch (_) {}
    pane.term.onData(d => {
      if (pane.ws && pane.ws.readyState === WebSocket.OPEN) {
        pane.ws.send(new TextEncoder().encode(d));
      }
    });
    pane.observer = new ResizeObserver(() => {
      try { pane.fit && pane.fit.fit(); } catch (_) {}
      termPaneResize(pane);
    });
    pane.observer.observe(pane.hostEl);
    pane.term.writeln("\x1b[90mPick an agent and click Connect (or Install if missing).\x1b[0m");
  }

  pane.selectEl.onchange = () => {
    const next = pane.selectEl.value;
    if (next !== pane.agent) {
      pane.agent = next; pane.session = ""; pane.installer = false; _termSaveState();
    }
    termPaneRender(pane);
  };
  pane.cwdEl.onchange = () => {
    if (pane.session) { pane.session = ""; pane.installer = false; }
    _termSaveState();
  };
  pane.folderBtn.onclick = () => {
    if (window.openFsBrowse) openFsBrowse(`term-cwd-${id}`, null);
  };
  pane.connectBtn.onclick = () => termPaneConnect(pane, false);
  pane.installBtn.onclick = () => termPaneConnect(pane, true);
  pane.disconnectBtn.onclick = () => termPaneDisconnect(pane);
  pane.killBtn.onclick = () => termPaneKill(pane);
  pane.clearBtn.onclick = () => { if (pane.term) pane.term.clear(); };
  pane.closeBtn.onclick = () => termRemovePane(pane);

  _termPanes.push(pane);
  termPaneRender(pane);
  _termSaveState();
  return pane;
}

function termPaneResize(pane) {
  if (pane.ws && pane.ws.readyState === WebSocket.OPEN && pane.term) {
    pane.ws.send(JSON.stringify({ type: "resize", cols: pane.term.cols, rows: pane.term.rows }));
  }
}

function termPaneDisconnect(pane) {
  if (pane.ws) { try { pane.ws.close(); } catch (_) {} pane.ws = null; }
}

function termRemovePane(pane) {
  termPaneDisconnect(pane);
  if (pane.observer) { try { pane.observer.disconnect(); } catch (_) {} }
  if (pane.term) { try { pane.term.dispose(); } catch (_) {} }
  if (pane.el) pane.el.remove();
  _termPanes = _termPanes.filter(p => p !== pane);
  _termSaveState();
}

async function termPaneConnect(pane, install) {
  if (!pane) return;
  if (pane.ws && pane.ws.readyState === WebSocket.OPEN) return;
  if (!window.Terminal) { _termStatus("xterm.js failed to load"); return; }
  if (!_termData) await loadTerminalStatus();
  const agent = pane.selectEl.value || "opencode";
  pane.agent = agent;
  const a = _termAgentInfo(agent);
  if (!install && a && !a.installed) {
    toast(a.label + " is not installed — see the install link", "bad");
    return;
  }
  const cwd = (pane.cwdEl.value || "").trim();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const cols = pane.term ? pane.term.cols : 120;
  const rows = pane.term ? pane.term.rows : 32;
  let url = `${proto}://${location.host}/ws/terminal?agent=${encodeURIComponent(agent)}&cols=${cols}&rows=${rows}`;
  if (cwd) url += `&cwd=${encodeURIComponent(cwd)}`;
  if (pane.session) url += `&session=${encodeURIComponent(pane.session)}`;
  if (install) url += "&install=1";
  termPaneDisconnect(pane);
  pane.statusEl.textContent = install ? "installing…" : "connecting…";
  pane.statusEl.style.color = "var(--muted)";
  const ws = new WebSocket(url);
  ws.binaryType = "arraybuffer";
  pane.ws = ws;
  const mine = () => pane.ws === ws;
  ws.onopen = () => { termPaneResize(pane); };
  ws.onmessage = (ev) => {
    if (!mine()) return;
    if (typeof ev.data === "string") {
      let m = {};
      try { m = JSON.parse(ev.data); } catch (_) { return; }
      if (m.type === "hello") {
        pane.session = m.session || ""; pane.installer = !!m.installer; _termSaveState();
        pane.statusEl.textContent = `${m.installer ? "installing" : "connected"} · ${m.agent}`;
        pane.statusEl.style.color = "#3fb950";
        if (m.exited && pane.term) {
          pane.term.writeln("\r\n\x1b[33m[session process has exited — Kill or Refresh to reset]\x1b[0m");
        }
      } else if (m.type === "error") {
        if (pane.term) pane.term.writeln(`\r\n\x1b[31m[error] ${m.message}\x1b[0m`);
        pane.statusEl.textContent = "error"; pane.statusEl.style.color = "#d29922";
      } else if (m.type === "exited") {
        pane.statusEl.textContent = "session exited"; pane.statusEl.style.color = "var(--muted)";
        if (pane.installer) { pane.session = ""; pane.installer = false; _termSaveState(); }
        setTimeout(loadTerminalStatus, 300);
      }
      return;
    }
    if (pane.term) pane.term.write(new Uint8Array(ev.data));
  };
  ws.onclose = (ev) => {
    if (!mine()) return;
    pane.ws = null;
    pane.statusEl.textContent = ev.code === 1008 ? "closed (auth/disabled)" : "disconnected";
    pane.statusEl.style.color = "var(--muted)";
    setTimeout(loadTerminalStatus, 300);
  };
  ws.onerror = () => { pane.statusEl.textContent = "websocket error"; };
}

function termPaneKill(pane) {
  if (pane.ws && pane.ws.readyState === WebSocket.OPEN) {
    pane.ws.send(JSON.stringify({ type: "kill" }));
  }
  pane.session = ""; pane.installer = false; _termSaveState();
}

function _renderTermSessions(sessions) {
  const host = $("#term-sessions");
  if (!host) return;
  const live = (sessions || []).filter(x => x.alive);
  host.innerHTML = live.length ? live.map(x => `
    <div class="server-chip" style="display:flex; align-items:center; gap:8px; padding:8px 10px; margin-bottom:6px">
      <i class="fa-solid fa-terminal" style="color:var(--accent)"></i>
      <b>${escHtml(x.agent)}</b>
      <span class="chip-sub" style="flex:1; overflow-wrap:anywhere">${escHtml(x.cwd)}${x.attached ? " · attached" : ""}</span>
      <button class="small" data-term-attach="${escHtml(x.id)}" data-term-agent="${escHtml(_termBaseAgent(x.agent))}">Attach</button>
      <button class="small danger" data-term-ks="${escHtml(x.id)}">Kill</button>
    </div>`).join("") : '<span class="hint">No running sessions.</span>';
  host.querySelectorAll("[data-term-attach]").forEach(b => {
    b.onclick = () => {
      const sid = b.dataset.termAttach, base = b.dataset.termAgent || "opencode";
      const existing = _termPanes.find(p => p.session === sid);
      if (existing) {
        existing.el.scrollIntoView({ behavior: "smooth", block: "center" });
        termPaneConnect(existing, false);
        return;
      }
      const p = termCreatePane({ agent: base, session: sid });
      if (p) termPaneConnect(p, false);
    };
  });
  host.querySelectorAll("[data-term-ks]").forEach(b => {
    b.onclick = async () => {
      try { await api("DELETE", "/api/terminal/sessions/" + encodeURIComponent(b.dataset.termKs)); }
      catch (e) { toast(e.message, "bad"); }
      loadTerminalStatus();
    };
  });
}

async function initTerminalTab() {
  if (_adminTabs === false) { _termStatus("admin only"); return; }
  if (!window.Terminal) { _termStatus("xterm.js failed to load"); return; }
  await loadTerminalStatus();
  if (_termData && !_termData.enabled) {
    _termStatus(_termData.pty ? "disabled" : "unsupported on this platform");
    return;
  }
  if (!_termInitialized) {
    _termInitialized = true;
    const saved = _termLoadState();
    if (saved && saved.length) {
      saved.forEach(st => termCreatePane(st));
    } else {
      termCreatePane({});
    }
    const reconnect = saved ? saved.filter(s => s.session) : [];
    if (reconnect.length) {
      setTimeout(() => {
        for (const st of reconnect) {
          const p = _termPanes.find(x => x.id === st.id);
          if (p) termPaneConnect(p, false);
        }
      }, 300);
    }
  }
}

on("#term-new", "click", () => {
  const p = termCreatePane({});
  if (p && p.fit) { try { p.fit.fit(); } catch (_) {} }
});
on("#term-refresh", "click", loadTerminalStatus);

/* Agents terminal is admin-only (single-box tool): reveal its tab only for an
   admin identity. The backend enforces the same rule on /ws/terminal and the
   status/install endpoints. */
function _applyFeatureTabs(me) {
  const f = me && me.features;
  if (!f) return;
  const tab = (name, ok) => {
    document.querySelectorAll(`nav button[data-tab="${name}"]`)
      .forEach(b => { b.hidden = !ok; });
  };
  tab("assistant", !!f.assistant);
  const addons = f.addons || {};
  tab("addons-mcp", addons.mcp !== false);
  tab("addons-skills", addons.skills !== false);
  tab("addons-prompts", addons.prompts !== false);
  tab("addons-plugins", addons.plugins !== false);
  tab("addons-rag", addons.memory !== false);
  tab("addons-terminal", addons.terminal !== false);
  const catalog = f.catalogs || {};
  const hideCard = (sel, ok) => {
    const el = document.querySelector(sel);
    const card = el && el.closest(".card");
    if (card) card.hidden = !ok;
  };
  hideCard("#addons-reg-q", catalog.mcp !== false);
  hideCard("#addons-skills-reg-q", catalog.skills !== false);
  hideCard("#addons-prompts-cat-q", catalog.prompts !== false);
  hideCard("#addons-plugins-reg-q", catalog.plugins !== false);
}

function _applyAdminTabs(me) {
  _adminTabs = !!(me && me.admin);
  const b = $("#tab-btn-terminal");
  if (b) b.hidden = !_adminTabs;
}
if (window.__me) { _applyAdminTabs(window.__me); _applyFeatureTabs(window.__me); }
api("GET", "/api/auth/me").then((me) => {
  _applyAdminTabs(me); _applyFeatureTabs(me);
}).catch(() => {});


/* ---------------- Farm Addons: Terminals ---------------- */
async function loadTerminalAddon() {
  const st = $("#term-addon-status");
  const docker = $("#term-addon-docker");
  try {
    const s = await api("GET", "/api/addons/terminal/status");
    if (_adminTabs) {
      try {
        const cfg = await api("GET", "/api/addons/terminal/config");
        const inp = $("#term-addon-storage");
        if (inp && !inp.value) inp.value = cfg.storage_dir || "";
      } catch (_) {}
    }
    const c = s.container || {};
    if (st) {
      st.textContent = c.running ? (s.healthy ? "running" : "starting") : (c.exists ? "stopped" : "not installed");
      st.className = "serving-ind " + (c.running && s.healthy ? "status-ok" : (c.exists ? "status-warn" : ""));
    }
    if (docker) {
      docker.innerHTML = s.docker?.available
        ? `Container <code>${escHtml(c.name || "")}</code> · port ${escHtml(String(c.port || ""))} · ${escHtml(String(s.storage || ""))}`
        : `Docker unavailable — ${escHtml(s.docker?.install?.note || "install Docker first")}`;
      if (s.docker?.available) {
        const egress = (s.allowed_domains || []).length
          ? `egress only: ${(s.allowed_domains || []).join(", ")}`
          : "egress: unrestricted";
        docker.innerHTML += ` · ${escHtml(egress)}`;
      }
    }
  } catch (e) {
    if (st) { st.textContent = "error"; st.className = "serving-ind status-bad"; }
    if (docker) docker.textContent = e.message || String(e);
  }
}

async function _termAddonAction(path, body) {
  const out = $("#term-addon-out");
  try {
    if (out) { out.style.display = "block"; out.textContent = "working…"; }
    const r = await api("POST", path, body || {});
    if (out) out.textContent = JSON.stringify(r, null, 2);
    toast("done", "ok");
  } catch (e) {
    if (out) out.textContent = e.message || String(e);
    toast(e.message || "failed", "bad");
  }
  loadTerminalAddon();
}

on("#term-addon-save-storage", "click", async () => {
  const input = $("#term-addon-storage");
  const storage_dir = (input?.value || "").trim();
  if (!storage_dir) { toast("Enter a host storage path", "bad"); return; }
  try {
    await api("PATCH", "/api/addons/terminal/config", { storage_dir });
    toast("Storage saved — recreate the container to apply", "ok");
    loadTerminalAddon();
  } catch (e) { toast("Save failed: " + (e.message || e), "bad"); }
});
on("#term-addon-recreate", "click", async () => {
  if (!await uiConfirm("Recreate the Open Terminal container with the saved config? Running commands will stop; existing storage data is kept.")) return;
  _termAddonAction("/api/addons/terminal/recreate");
});
on("#term-addon-install", "click", () => _termAddonAction("/api/addons/terminal/install"));
on("#term-addon-stop", "click", () => _termAddonAction("/api/addons/terminal/stop"));
on("#term-addon-restart", "click", () => _termAddonAction("/api/addons/terminal/restart"));
on("#term-addon-uninstall", "click", async () => {
  const purge = !!$("#term-addon-purge")?.checked;
  if (!await uiConfirm(purge ? "Uninstall and DELETE all sandbox home data?" : "Uninstall the terminal container? Home data is kept.")) return;
  _termAddonAction("/api/addons/terminal/uninstall?purge=" + (purge ? "true" : "false"));
});

function _termOutputText(res) {
  const r = (res && res.result !== undefined) ? res.result : res;
  if (typeof r === "string") return r;
  if (r && Array.isArray(r.output)) {
    return r.output.map(x => typeof x === "string" ? x : (x.data ?? x.text ?? JSON.stringify(x))).join("");
  }
  if (r && r.output && typeof r.output === "string") return r.output;
  try { return JSON.stringify(r, null, 2); } catch (_) { return String(r); }
}

on("#term-run", "click", async () => {
  const out = $("#term-output");
  const cmd = ($("#term-cmd")?.value || "").trim();
  if (!cmd) { toast("Enter a command", "bad"); return; }
  if (out) out.textContent = "running…";
  try {
    const r = await api("POST", "/api/addons/terminal/exec", {
      command: cmd,
      session_id: ($("#term-session")?.value || "addon-page"),
      timeout: Number($("#term-timeout")?.value || 30),
    });
    if (out) out.textContent = _termOutputText(r) || "(no output)";
  } catch (e) {
    if (out) out.textContent = e.message || String(e);
  }
});

/* ---------------- Assistant (per-user multi-modal chat) ---------------- */
const _asst = { cfg: null, history: [], images: [], audio: null, docs: [],
  busy: false, loaded: false, streaming: false,
  rec: null, recChunks: [], recStream: null, recording: false, ensured: false,
  settingsReady: false, pinnedDocs: [], skillsSel: null, promptsSel: null, mcpSel: null,
  followStream: true,
  pluginSel: null, pluginTools: [], pluginPlugins: [], farmPlugins: [],
  clientId: _assistantClientId,
  settingsStream: null, commands: [], outbox: [],
  drawerPushed: false,
  chatId: null, chatList: [], chatFilter: "", abort: null,
  stopRequested: false, requestActive: false };

let _assistantMarkedRenderer = null;
function _assistantMarkedRendererGet() {
  if (_assistantMarkedRenderer) return _assistantMarkedRenderer;
  if (!window.marked || !window.marked.Renderer) return null;
  const r = new window.marked.Renderer();
  r.code = function (code, info) { return chatCodeHtml(code, info); };
  _assistantMarkedRenderer = r;
  return r;
}
// Reusable markdown renderer (chat, standalone blocks, previews). Returns
// sanitized HTML; falls back to the minimal chatMd parser if marked is absent.
function renderMarkdown(src) {
  try {
    if (window.marked) {
      const renderer = _assistantMarkedRendererGet();
      const opts = { breaks: true, gfm: true };
      if (renderer) opts.renderer = renderer;
      const html = window.marked.parse(String(src || ""), opts);
      return window.DOMPurify ? window.DOMPurify.sanitize(html) : html;
    }
  } catch (_) {}
  return (typeof chatMd === "function") ? chatMd(src) : escHtml(src || "");
}
function assistantMd(src) {
  return renderMarkdown(src);
}
// Markdown rendered as its own block element inside a chat bubble (parallel to
// how mermaid/code fences get their own <pre> block).
function mdBlockHtml(src) {
  return `<div class="md-block">${renderMarkdown(src)}</div>`;
}
// Render a Markdown block in its own element: `src` may be supplied, otherwise
// the element's current textContent is used. Adds .md-block for the shared
// markdown/code/mermaid styles and renders any diagram fences.
function renderMarkdownBlock(el, src) {
  if (!el) return null;
  const text = src == null ? String(el.textContent || "") : String(src);
  el.classList.add("md-block");
  el.innerHTML = renderMarkdown(text);
  renderMermaidIn(el);
  return el;
}
window.renderMarkdown = renderMarkdown;
window.renderMarkdownBlock = renderMarkdownBlock;

function _asstSetStatus(msg, cls) {
  const el = $("#asst-status");
  if (!el) return;
  el.textContent = msg;
  el.className = "serving-ind" + (cls ? " " + cls : "");
}

function _asstFillSelect(id, list, withNone) {
  const sel = $(id);
  if (!sel) return;
  const cur = sel.value;
  const opts = [];
  if (withNone) opts.push('<option value="">(none)</option>');
  (list || []).forEach(v => opts.push(`<option value="${escHtml(v)}">${escHtml(v)}</option>`));
  sel.innerHTML = opts.join("") || '<option value="">(none)</option>';
  if (cur && (list || []).includes(cur)) sel.value = cur;
  else if (!withNone && (list || []).length) sel.value = list[0];
}

function _asstFillModelSelect(id, list, withNone) {
  const sel = $(id);
  if (!sel) return;
  const cur = sel.value;
  const all = list || [];
  const local = all.filter(v => !v.startsWith("ollama:"));
  const cloud = all.filter(v => v.startsWith("ollama:"));
  const opt = (v, label) =>
    `<option value="${escHtml(v)}">${escHtml(label || v)}</option>`;
  const parts = [];
  if (withNone) parts.push('<option value="">(none)</option>');
  if (local.length) {
    parts.push('<optgroup label="Local">' +
      local.map(v => opt(v)).join("") + "</optgroup>");
  }
  if (cloud.length) {
    parts.push('<optgroup label="Cloud">' +
      cloud.map(v => opt(v, v.slice("ollama:".length))).join("") +
      "</optgroup>");
  }
  sel.innerHTML = parts.join("") || '<option value="">(none)</option>';
  if (cur && all.includes(cur)) sel.value = cur;
  else if (withNone) sel.value = "";
  else sel.value = local[0] || cloud[0] || "";
}

function _asstRenderConfig() {
  const c = _asst.cfg || {};
  _asst.farmPlugins = Array.isArray(c.installed_plugins) ? c.installed_plugins : [];
  _asstFillModelSelect("#asst-chat", c.chat);
  const agentLabel = $("#asst-agent-label");
  if (agentLabel) agentLabel.hidden = !c.desktop_agent;
  _asstLoadCommands();
  if (c.desktop_agent) {
    _asstLoadAgentProfiles();
    _asstLoadCustomEditors();
    _asstLoadProviders();
    _asstLoadPluginCatalog();
  }
  const chatSel = $("#asst-chat");
  if (chatSel) {
    const visSet = new Set(c.vision || []);
    chatSel.querySelectorAll("option").forEach(o => {
      if (visSet.has(o.value)) {
        const label = o.value.startsWith("ollama:")
          ? o.value.slice("ollama:".length) : o.value;
        o.textContent = label + " · vision";
      }
    });
  }
  _asstFillModelSelect("#asst-vision", c.vision, true);
  _asstFillModelSelect("#asst-audio", c.audio, true);
  _asstFillModelSelect("#asst-embed", c.embedding, true);
  _asstFillModelSelect("#asst-decision", c.decision, true);
  const colls = Array.from(new Set([...(c.collections || []), ...(c.collections_granted || [])]));
  const csel = $("#asst-collection");
  if (csel) {
    const cur = csel.value;
    csel.innerHTML = '<option value="">(none)</option>' +
      colls.map(n => `<option value="${escHtml(n)}">${escHtml(n)}</option>`).join("");
    if (cur && colls.includes(cur)) csel.value = cur;
  }
  _asstRenderTools();
  _asstUpdateMemoryUi();
  _asstUpdateActions();
  _asstUpdateFeatureGates();
  _asstUpdateContextBudget();
  const desktopTab = $("#asst-side-desktop-tab");
  if (desktopTab) desktopTab.hidden = false;
  _asstRenderDesktopState(c);
  const cloudSec = document.querySelector('[data-asst-sec="cloud"]');
  const cloudPanel = document.querySelector('[data-asst-panel="cloud"]');
  const admin = !!c.cloud_admin;
  if (cloudSec) cloudSec.hidden = !admin;
  if (cloudPanel && !admin) cloudPanel.hidden = true;
  const conc = $("#asst-cloud-concurrency");
  if (conc && c.cloud_concurrency) conc.value = c.cloud_concurrency;
  if (admin) _asstRenderCloudAdmin(!!c.cloud_configured);
}

async function _asstLoadPluginCatalog() {
  if (!(_asst.cfg || {}).desktop_agent_connected) {
    _asst.pluginTools = [];
    _asst.pluginPlugins = [];
    _asstRenderTools();
    _asstUpdateFeatureGates();
    return;
  }
  try {
    const p = await api("GET", "/api/assistant/desktop/plugin-catalog");
    _asst.pluginTools = Array.isArray(p.tools) ? p.tools : [];
    _asst.pluginPlugins = Array.isArray(p.plugins) ? p.plugins : [];
    const sig = JSON.stringify({
      tools: _asst.pluginTools.map(t => [t.id, t.tool]),
      plugins: _asst.pluginPlugins.map(p => [p.id, p.name]),
    });
    if (sig !== _asstPluginCatalogSig) {
      _asstPluginCatalogSig = sig;
      _asstRenderTools();
      _asstUpdateFeatureGates();
    }
  } catch (_) {
    _asst.pluginTools = [];
    _asst.pluginPlugins = [];
    _asstRenderTools();
    _asstUpdateFeatureGates();
  }
}

let _asstHarnessCardsSig = "";
let _asstPluginCatalogSig = "";

function _asstRenderDesktopState(c) {
  const desktop = $("#asst-desktop-agent");
  if (desktop) desktop.hidden = false;
  const host = $("#asst-harness-cards");
  const list = c.desktop_agent_harnesses || [];
  const sel = c.desktop_agent_selected || "";
  const target = c.terminal_target || "sandbox";
  const noneSel = target === "sandbox";
  const farmSel = target === "farm" && !!c.farm_native_admin;
  const sig = JSON.stringify({
    sel, noneSel,
    list: list.map(h => [h.id, h.name, h.workspace, h.connected]),
  });
  if (host && sig !== _asstHarnessCardsSig) {
    _asstHarnessCardsSig = sig;
    const none = `<div class="asst-harness-card${noneSel ? " sel" : ""}" data-harness-id="none" role="button" tabindex="0">
      <div class="hn"><span class="asst-harness-dot live"></span>Open Terminal</div>
      <div class="hd">farm Docker sandbox</div></div>` +
      (c.farm_native_admin
        ? `<div class="asst-harness-card${farmSel ? " sel" : ""}" data-harness-id="farm-native" role="button" tabindex="0">
            <div class="hn"><span class="asst-harness-dot live"></span>Farm native (admin)</div>
            <div class="hd">farm host shell · service user</div></div>`
        : "");
    const cards = list.map(h => {
      const cls = "asst-harness-card" + (h.id === sel && target === "companion" ? " sel" : "");
      return `<div class="${cls}" data-harness-id="${escHtml(h.id)}" role="button" tabindex="0">
        <div class="hn"><span class="asst-harness-dot live"></span>${escHtml(h.name || h.id)}</div>
        <div class="hd">online${h.workspace ? " · " + escHtml(h.workspace) : " · terminal home (no workspace)"}</div>
      </div>`;
    }).join("");
    host.innerHTML = none + cards;
  }
  const hint = $("#asst-desktop-agent-hint");
  if (hint) {
    if (farmSel) {
      hint.textContent = "Using the farm host native shell (admin). Commands run as the farm service user, not in Docker.";
    } else if (noneSel) {
      hint.textContent = "Using the farm Open Terminal sandbox.";
    } else if (c.desktop_agent_connected) {
      hint.textContent = c.desktop_agent_workspace
        ? "Workspace: " + c.desktop_agent_workspace
        : "Connected. Terminal runs in the companion home folder; choose a workspace in the companion for file/git tools.";
      _asstLoadPermissions();
      _asstLoadPluginCatalog();
    } else {
      hint.textContent = "No live companion — using Open Terminal. Open the desktop companion to connect.";
    }
  }
  const noWs = !c.desktop_agent_workspace;
  ["#asst-git-status", "#asst-git-diff", "#asst-fs-root"].forEach(x => {
    const b = $(x);
    if (b) b.disabled = noWs;
  });
}

async function _asstSelectHarness(id) {
  try {
    if (id === "farm-native") {
      await api("POST", "/api/assistant/terminal-target", { target: "farm" });
      _asst.cfg.terminal_target = "farm";
      _asstRenderDesktopState(_asst.cfg);
      toast("Using farm native terminal", "ok");
      _asstScheduleSave(true);
      return;
    }
    if (id === "none") {
      await api("POST", "/api/assistant/terminal-target", { target: "sandbox" });
      _asst.cfg.terminal_target = "sandbox";
      await api("POST", "/api/assistant/companion/harnesses/select", { id: "none" });
      _asst.cfg.desktop_agent_selected = "none";
      _asst.cfg.desktop_agent_connected = false;
      _asstRenderDesktopState(_asst.cfg);
      toast("Using Open Terminal", "ok");
      _asstScheduleSave(true);
      return;
    }
    await api("POST", "/api/assistant/terminal-target", { target: "companion" });
    await api("POST", "/api/assistant/companion/harnesses/select", { id });
    const cfg = _asst.cfg || {};
    const list = cfg.desktop_agent_harnesses || [];
    const h = list.find(x => x.id === id);
    cfg.desktop_agent_selected = id;
    cfg.terminal_target = "companion";
    cfg.desktop_agent_connected = id !== "none" && !!(h && h.connected);
    cfg.desktop_agent_workspace = h ? (h.workspace || "") : "";
    _asstRenderDesktopState(cfg);
    if (id !== "none") {
      const t = $("#asst-terminal-toggle");
      if (t && !t.checked) { t.checked = true; _asstScheduleSave(true); }
    }
    toast("Desktop selected", "ok");
    _asstScheduleSave(true);
    if (_asst.chatId) _asstSaveHistory();
    _asstRefreshHarnessState();
  } catch (e) { toast("Could not select desktop: " + (e.message || e), "bad"); }
}

async function _asstRefreshHarnessState() {
  if (!_asst.loaded) return;
  try {
    const r = await api("GET", "/api/assistant/companion/harnesses");
    const cfg = _asst.cfg || {};
    cfg.desktop_agent_harnesses = r.harnesses || [];
    cfg.desktop_agent_selected = r.selected || "";
    const h = cfg.desktop_agent_harnesses.find(
      x => x.id === cfg.desktop_agent_selected);
    cfg.desktop_agent_connected = cfg.desktop_agent_selected !== "none" &&
      !!(h && h.connected);
    cfg.desktop_agent_workspace = h ? (h.workspace || "") : "";
    _asstRenderDesktopState(cfg);
  } catch (_) {}
}

function _asstRenderCloudAdmin(configured) {
  const hint = $("#asst-cloud-hint");
  if (!hint) return;
  hint.textContent = configured
    ? "Key saved in the vault — cloud models are available to grant in Access."
    : "Not configured — the Assistant stays on local models.";
  const usage = $("#asst-cloud-usage");
  if (configured) _asstLoadCloudAdminStatus();
  else if (usage) usage.textContent = "";
}

async function _asstLoadCloudAdminStatus() {
  const el = $("#asst-cloud-usage");
  if (!el) return;
  try {
    const s = await api("GET", "/api/assistant/cloud/status");
    if (!s.configured) { el.textContent = ""; return; }
    if (s.error) { el.textContent = "Ollama Cloud: " + s.error; return; }
    const b = s.balance || {}, u = s.usage_24h || {};
    const usd = (n) => "$" + Number(n || 0).toFixed(2);
    const bits = [];
    if (b.included_usd != null) {
      bits.push("Included " + usd(b.included_usd) +
        (b.allowance_usd != null ? " / " + usd(b.allowance_usd) : ""));
    }
    if (b.session_percent != null) bits.push(`Session ${b.session_percent}%`);
    if (b.weekly_percent != null) bits.push(`Weekly ${b.weekly_percent}%`);
    if (b.purchased_usd != null) bits.push("Purchased " + usd(b.purchased_usd));
    if (u.requests != null) {
      bits.push(`24h: ${u.requests} req · $` +
        Number(u.usd || 0).toFixed(4));
    }
    if (u.input_tokens != null || u.output_tokens != null) {
      bits.push(_asstFmtTokens((u.input_tokens || 0) +
        (u.output_tokens || 0)) + " tokens");
    }
    el.textContent = bits.join(" · ");
  } catch (_) {
    el.textContent = "";
  }
}

function _asstDesktopPanel(html) {
  const el = $("#asst-desktop-panel");
  if (el) el.innerHTML = html;
}

async function _asstDesktopGitStatus() {
  _asstDesktopPanel("Loading git status…");
  try {
    const d = await api("GET", "/api/assistant/desktop/git/status");
    const files = d.files || [];
    _asstDesktopPanel(
      `<b>Branch:</b> ${escHtml(d.branch || "(detached)")}` +
      (files.length ? "<br>" + files.map(f =>
        `<code>${escHtml(f.status)}</code> ${escHtml(f.path)}`).join("<br>")
        : "<br>No changes."));
  } catch (e) {
    const m = String(e.message || e);
    _asstDesktopPanel(/not a git repo|not a git repository|exit status 128/i.test(m)
      ? "This workspace is not a Git repository. Choose a repo folder in the companion setup to use Status/Diff. Browse still works for any folder."
      : "Git status failed: " + escHtml(m));
  }
}

async function _asstDesktopGitDiff() {
  _asstDesktopPanel("Loading diff…");
  try {
    const d = await api("GET", "/api/assistant/desktop/git/diff");
    _asstDesktopPanel(`<pre style="max-height:240px;overflow:auto;white-space:pre-wrap">${escHtml(d.diff || "(no diff)")}</pre>`);
  } catch (e) {
    const m = String(e.message || e);
    _asstDesktopPanel(/not a git repo|not a git repository|exit status 128/i.test(m)
      ? "This workspace is not a Git repository. Choose a repo folder in the companion setup to use Status/Diff. Browse still works for any folder."
      : "Git diff failed: " + escHtml(m));
  }
}

async function _asstDesktopBrowse(path = "") {
  const old = $("#asst-fs-modal");
  if (old) old.remove();
  const back = document.createElement("div");
  back.id = "asst-fs-modal";
  back.className = "modal";
  back.innerHTML = `
    <div class="modal-backdrop" data-fs-close></div>
    <div class="modal-dialog asst-fs-dialog" role="dialog" aria-modal="true" aria-label="Workspace files">
      <div class="modal-header">
        <h3><i class="fa-solid fa-folder-tree"></i> Workspace files</h3>
        <button type="button" class="small" data-fs-close aria-label="Close"><i class="fa-solid fa-xmark"></i></button>
      </div>
      <div class="asst-fs-body">
        <div class="asst-fs-head"><span class="hint">Click folders to expand · click files to preview</span></div>
        <div id="asst-fs-tree" class="asst-fs-tree"><span class="hint">Loading…</span></div>
        <div id="asst-fs-preview" class="asst-fs-preview hint"></div>
      </div>
    </div>`;
  document.body.appendChild(back);
  const close = () => back.remove();
  back.querySelectorAll("[data-fs-close]").forEach((el) =>
    el.addEventListener("click", close));
  const onkey = (e) => { if (e.key === "Escape") { document.removeEventListener("keydown", onkey); close(); } };
  document.addEventListener("keydown", onkey);
  const tree = $("#asst-fs-tree");
  if (!tree) return;
  tree.innerHTML = "";
  try {
    tree.appendChild(await _asstFsDirRow("", "Workspace", 0, true));
  } catch (e) {
    tree.innerHTML = `<span class="status-bad">Browse failed: ${escHtml(e.message || e)}</span>`;
  }
}

function _asstFsAbsolute(rel) {
  const root = String((_asst.cfg || {}).desktop_agent_workspace || "");
  const absoluteRoot = /^([A-Za-z]:[\\/]|\/)/.test(root);
  if (!root || !absoluteRoot) return String(rel || "");
  if (!rel) return root;
  const sep = root.includes("\\") ? "\\" : "/";
  return root.replace(/[\\/]+$/, "") + sep +
    String(rel).replace(/[\\/]+/g, sep);
}

async function _asstFsDirRow(path, label, depth, open = false) {
  const wrap = document.createElement("div");
  wrap.className = "asst-fs-node";
  const row = document.createElement("button");
  row.type = "button";
  row.className = "asst-fs-row dir";
  row.style.paddingLeft = (6 + depth * 16) + "px";
  row.innerHTML = `<i class="fa-solid fa-chevron-right asst-fs-caret"></i>` +
    `<i class="fa-solid fa-folder asst-fs-icon"></i>` +
    `<span>${escHtml(label || path || "Workspace")}</span>` +
    `<span class="asst-fs-use" title="Use this folder as the workspace" role="button"><i class="fa-solid fa-check"></i> Use</span>`;
  row.querySelector(".asst-fs-use")?.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    _asstDesktopSetWorkspace(_asstFsAbsolute(path));
  });
  const kids = document.createElement("div");
  kids.className = "asst-fs-kids";
  kids.hidden = true;
  let loaded = false;
  const load = async () => {
    if (loaded) return;
    loaded = true;
    kids.innerHTML = `<div class="hint" style="padding-left:${6 + (depth + 1) * 16}px">Loading…</div>`;
    try {
      const d = await api("GET", "/api/assistant/desktop/fs?path=" +
        encodeURIComponent(path));
      const entries = d.entries || [];
      kids.innerHTML = "";
      for (const x of entries) {
        if (x.type === "dir") {
          kids.appendChild(await _asstFsDirRow(x.path, x.name,
            depth + 1, false));
        } else {
          kids.appendChild(_asstFsFileRow(x, depth + 1));
        }
      }
      if (!entries.length) {
        kids.innerHTML = `<div class="hint" style="padding-left:${6 + (depth + 1) * 16}px">Empty folder</div>`;
      }
    } catch (e) {
      kids.innerHTML = `<div class="status-bad" style="padding-left:${6 + (depth + 1) * 16}px">${escHtml(e.message || e)}</div>`;
    }
  };
  row.addEventListener("click", async () => {
    const willOpen = kids.hidden;
    kids.hidden = !willOpen;
    row.classList.toggle("open", willOpen);
    if (willOpen) await load();
  });
  wrap.append(row, kids);
  if (open) {
    kids.hidden = false;
    row.classList.add("open");
    await load();
  }
  return wrap;
}

async function _asstDesktopSetWorkspace(path) {
  try {
    const r = await api("POST", "/api/assistant/desktop/workspace",
      { path: String(path || "") });
    const next = String(r.workspace || path || "");
    if (_asst.cfg) {
      _asst.cfg.desktop_agent_workspace = next;
      const hint = $("#asst-desktop-agent-hint");
      if (hint) hint.textContent = next
        ? "Workspace: " + next
        : "Using the companion home folder.";
    }
    $("#asst-fs-modal")?.remove();
    if (_asst.chatId) _asstSaveHistory();
    toast("Workspace changed", "ok");
    _asstRefreshHarnessState();
  } catch (e) {
    toast("Could not change workspace: " + (e.message || e), "bad");
  }
}

function _asstFsFileRow(x, depth) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = "asst-fs-row file";
  row.style.paddingLeft = (6 + depth * 16) + "px";
  row.innerHTML = `<i class="fa-solid fa-file asst-fs-icon"></i>` +
    `<span>${escHtml(x.name || x.path)}</span>` +
    `<span class="asst-fs-size">${_asstFmtBytes(x.size)}</span>`;
  row.addEventListener("click", () => _asstDesktopRead(x.path));
  return row;
}

async function _asstDesktopRead(path) {
  const preview = $("#asst-fs-preview");
  const target = preview || $("#asst-desktop-panel");
  if (!target) return;
  target.innerHTML = "Loading file…";
  try {
    const d = await api("GET", "/api/assistant/desktop/file?path=" +
      encodeURIComponent(path));
    const text = d.encoding === "base64" ? "(binary file)" : (d.content || "");
    target.innerHTML =
      `<div class="asst-fs-preview-head"><code>${escHtml(path)}</code>` +
      ` <span class="hint">${_asstFmtBytes(d.size)}${d.truncated ? " · truncated" : ""}</span></div>` +
      `<pre style="max-height:300px;overflow:auto;white-space:pre-wrap">${escHtml(text)}</pre>`;
  } catch (e) {
    target.innerHTML = `<span class="status-bad">Read failed: ${escHtml(e.message || e)}</span>`;
  }
}

async function _asstLoadProviders() {
  const el = $("#asst-providers");
  if (!el) return;
  try {
    const r = await api("GET", "/api/assistant/providers");
    el.value = JSON.stringify(r.providers || [], null, 2);
  } catch (_) {}
}

async function _asstSaveProviders() {
  try {
    const data = JSON.parse($("#asst-providers")?.value || "[]");
    if (!Array.isArray(data)) throw new Error("JSON must be an array");
    await api("PUT", "/api/assistant/providers", { providers: data });
    _asst.cfg = await api("GET", "/api/assistant/config");
    _asstRenderConfig();
    await _asstLoadProviders();
    toast("Providers saved", "ok");
  } catch (e) { toast("Provider save failed: " + (e.message || e), "bad"); }
}

async function _asstLoadCustomEditors() {
  try {
    const a = await api("GET", "/api/assistant/agent-profiles?custom=1");
    const ag = $("#asst-custom-agents");
    if (ag) ag.value = JSON.stringify(a.profiles || [], null, 2);
  } catch (_) {}
}

async function _asstSaveCustom(kind) {
  try {
    const data = JSON.parse($("#asst-custom-agents")?.value || "[]");
    if (!Array.isArray(data)) throw new Error("JSON must be an array");
    await api("PUT", "/api/assistant/agent-profiles", { profiles: data });
    await _asstLoadAgentProfiles();
    await _asstLoadCustomEditors();
    toast("Saved profiles", "ok");
  } catch (e) { toast("Save failed: " + (e.message || e), "bad"); }
}

async function _asstLoadPermissions() {
  const host = $("#asst-perm-rules");
  if (!host) return;
  try {
    const r = await api("GET", "/api/assistant/permissions");
    const rules = r.rules || [];
    host.textContent = rules.length
      ? rules.map(x => `${x.effect}: ${x.action} ${x.resource}`).join("\n")
      : "No saved approvals.";
  } catch (_) {}
}

on("#asst-providers-save", "click", _asstSaveProviders);
on("#asst-custom-agents-save", "click", () => _asstSaveCustom("agents"));
on("#asst-harness-cards", "click", (e) => {
  const card = e.target.closest("[data-harness-id]");
  if (card) _asstSelectHarness(card.dataset.harnessId);
});
on("#asst-harness-cards", "keydown", (e) => {
  if (e.key !== "Enter" && e.key !== " ") return;
  const card = e.target.closest("[data-harness-id]");
  if (card) { e.preventDefault(); _asstSelectHarness(card.dataset.harnessId); }
});
on("#asst-git-status", "click", _asstDesktopGitStatus);
on("#asst-git-diff", "click", _asstDesktopGitDiff);
on("#asst-fs-root", "click", () => _asstDesktopBrowse(""));
on("#asst-desktop-panel", "click", (e) => {
  const dir = e.target.closest("[data-asst-browse]");
  if (dir) { _asstDesktopBrowse(dir.dataset.asstBrowse); return; }
  const file = e.target.closest("[data-asst-file]");
  if (file) _asstDesktopRead(file.dataset.asstFile);
});
on("#asst-perm-clear", "click", async () => {
  try {
    await api("DELETE", "/api/assistant/permissions");
    await _asstLoadPermissions();
    toast("Saved approvals cleared", "ok");
  } catch (e) { toast("Could not clear approvals: " + e.message, "bad"); }
});

async function _asstLoadAgentProfiles() {
  const sel = $("#asst-agent");
  if (!sel) return;
  try {
    const r = await api("GET", "/api/assistant/agent-profiles");
    const cur = sel.value || _asst.agentProfile || "";
    const profiles = r.profiles || [];
    if ((_asst.cfg || {}).desktop_agent) {
      try {
        const p = await api("GET", "/api/assistant/desktop/plugin-catalog");
        profiles.push(...(p.agents || []));
      } catch (_) {}
    }
    sel.innerHTML = profiles.map(p =>
      `<option value="${escHtml(p.id)}">${escHtml(p.name || p.id)}</option>`).join("");
    if (cur && profiles.some(p => p.id === cur)) sel.value = cur;
  } catch (_) {}
}

async function _asstLoadCommands() {
  try {
    const r = await api("GET", "/api/assistant/commands");
    let rows = r.commands || [];
    if ((_asst.cfg || {}).desktop_agent) {
      try {
        const p = await api("GET", "/api/assistant/desktop/plugin-catalog");
        rows = rows.concat(p.commands || []);
      } catch (_) {}
    }
    try {
      const m = await api("GET", "/api/assistant/mcp-prompts");
      rows = rows.concat(m.commands || []);
    } catch (_) {}
    _asst.commands = rows;
  } catch (_) { _asst.commands = []; }
}

function _asstCommandMenu() {
  const menu = $("#asst-command-menu");
  const input = $("#asst-input");
  if (!menu || !input) return;
  const val = String(input.value || "");
  if (!val.startsWith("/") || val.includes(" ")) { menu.hidden = true; return; }
  const q = val.slice(1).toLowerCase();
  const rows = (_asst.commands || []).filter(c =>
    !q || String(c.name || "").toLowerCase().includes(q));
  if (!rows.length) { menu.hidden = true; return; }
  menu.innerHTML = rows.slice(0, 12).map(c =>
    `<button type="button" data-cmd="${escHtml(c.name)}">/${escHtml(c.name)}` +
    `<small>${escHtml(c.description || "")}</small></button>`).join("");
  menu.querySelectorAll("[data-cmd]").forEach(b => {
    b.addEventListener("mousedown", (e) => {
      e.preventDefault();
      input.value = "/" + b.dataset.cmd + " ";
      input.focus();
      menu.hidden = true;
    });
  });
  menu.hidden = false;
}

function _asstSelectedSkills() {
  const all = ((_asst.cfg || {}).skills || []).map(s => s.slug).filter(Boolean);
  if (_asst.skillsSel === null) return all;
  return all.filter(s => _asst.skillsSel.has(s));
}

function _asstSelectedPrompts() {
  const all = ((_asst.cfg || {}).prompts || []).map(p => p.slug).filter(Boolean);
  if (_asst.promptsSel === null) return all;
  return all.filter(s => _asst.promptsSel.has(s));
}

function _asstSelectedMcp() {
  const all = ((_asst.cfg || {}).mcp || []).map(s => s.namespace).filter(Boolean);
  if (_asst.mcpSel === null) return all;
  return all.filter(n => _asst.mcpSel.has(n));
}

function _asstSelectedPluginTools() {
  const all = (_asst.pluginTools || []).map((t) =>
    String(t.id || "") + ":" + String(t.tool || "")).filter(Boolean);
  if (_asst.pluginSel === null) return all;
  return all.filter((k) => _asst.pluginSel.has(k));
}

function _asstUpdateFeatureGates() {
  const c = _asst.cfg || {};
  const toolsBtn = document.querySelector('[data-asst-side="tools"]');
  const artsBtn = document.querySelector('[data-asst-side="artifacts"]');
  const hasTools = !!((c.skills || []).length || (c.prompts || []).length ||
    (c.mcp || []).length || (_asst.pluginTools || []).length);
  const hasTerminal = !!c.terminal_installed;
  if (toolsBtn) toolsBtn.hidden = !hasTools;
  if (artsBtn) artsBtn.hidden = !hasTerminal;
  const toolsPane = $("#asst-side-tools");
  const artsPane = $("#asst-side-artifacts");
  if (!hasTools && toolsPane) toolsPane.hidden = true;
  if (!hasTerminal && artsPane) artsPane.hidden = true;
  const term = $("#asst-terminal-toggle");
  if (term) {
    if (!hasTerminal) term.checked = false;
    term.disabled = !hasTerminal;
  }
  const active = document.querySelector("[data-asst-side].active")?.dataset.asstSide;
  if ((active === "tools" && !hasTools) ||
      (active === "artifacts" && !hasTerminal)) {
    _asstSideTab("chats");
  }
  const memBtn = document.querySelector('[data-asst-sec="memory"]');
  const memPanel = document.querySelector('[data-asst-panel="memory"]');
  const memOk = !!c.memory_available;
  if (memBtn) memBtn.hidden = !memOk;
  if (!memOk && memPanel) memPanel.hidden = true;
  if (!memOk && memBtn?.classList.contains("active")) _asstSelectSection("models");
}

function _asstUpdateContextSummary() {
  const el = $("#asst-context-summary");
  if (!el) return;
  const sk = _asstSelectedSkills().length;
  const pr = _asstSelectedPrompts().length;
  const mc = _asstSelectedMcp().length;
  el.innerHTML = `${sk} skill${sk === 1 ? "" : "s"} · ${pr} prompt${pr === 1 ? "" : "s"} · ${mc} MCP server${mc === 1 ? "" : "s"}`;
}

async function _asstUpdateContextBudget() {
  const el = $("#asst-context-budget");
  if (!el) return;
  const model = $("#asst-chat")?.value || "";
  if (!model) {
    el.textContent = "Pick a chat model to see its context budget.";
    return;
  }
  if (model.startsWith("ollama:")) {
    el.innerHTML = "Ollama Cloud model — provider context, auto-compacting at ~32k tokens.";
    return;
  }
  try {
    const r = await api("GET", "/api/assistant/agents?model=" +
      encodeURIComponent(model));
    const c = r.capacity || {};
    const pct = Number($("#asst-compact-pct")?.value || 90) || 90;
    const per = c.context_per_slot || 0;
    const bits = [];
    if (c.context_total) bits.push(`<b>${_asstFmtTokens(c.context_total)}</b> total / replica`);
    if (per) bits.push(`<b>${_asstFmtTokens(per)}</b> per agent`);
    if (c.replicas > 1) bits.push(`${c.replicas} replicas`);
    if (c.total) bits.push(`${c.total} slots (1 main + ${c.subagents} sub)`);
    if (c.parallel) bits.push(`parallel ${c.parallel}`);
    let html = bits.length ? bits.join(" · ") : "Context info unavailable for this model.";
    if (per) {
      const compact = Math.floor(per * Math.min(100, Math.max(50, pct)) / 100);
      html += `<br>Auto-compact at ${pct}% ≈ <b>${_asstFmtTokens(compact)}</b> tokens / agent.`;
    }
    el.innerHTML = html;
  } catch (e) {
    el.textContent = "Could not load context info: " + (e.message || e);
  }
}

function _asstRenderTools() {
  const c = _asst.cfg || {};
  const skHost = $("#asst-skills-pick");
  if (skHost) {
    const skills = c.skills || [];
    const skCount = $("#asst-skills-count");
    if (skCount) skCount.textContent = String(skills.length);
    if (!skills.length) skHost.innerHTML = '<span class="hint">No skills available for this key.</span>';
    else skHost.innerHTML = skills.map(s => {
      const slug = s.slug || "";
      const on = _asst.skillsSel === null || _asst.skillsSel.has(slug);
      return `<label class="asst-tool" title="${escHtml(s.description || "")}">
        <input type="checkbox" data-asst-skill="${escHtml(slug)}" ${on ? "checked" : ""}>
        <span class="asst-tool-body"><span class="asst-tool-name">${escHtml(s.name || slug)}</span><span class="asst-tool-desc">${escHtml(s.description || "")}</span></span>
      </label>`;
    }).join("");
    skHost.querySelectorAll("[data-asst-skill]").forEach(cb => {
      cb.addEventListener("change", () => {
        _asst.skillsSel = new Set([...skHost.querySelectorAll("[data-asst-skill]:checked")].map(x => x.dataset.asstSkill));
        _asstUpdateContextSummary();
        _asstScheduleSave(true);
      });
    });
  }
  const prHost = $("#asst-prompts-pick");
  if (prHost) {
    const items = c.prompts || [];
    const prCount = $("#asst-prompts-count");
    if (prCount) prCount.textContent = String(items.length);
    if (!items.length) prHost.innerHTML = '<span class="hint">No prompts available for this key.</span>';
    else prHost.innerHTML = items.map(p => {
      const slug = p.slug || "";
      const on = _asst.promptsSel === null || _asst.promptsSel.has(slug);
      return `<label class="asst-tool" title="${escHtml(p.description || "")}">
        <input type="checkbox" data-asst-prompt="${escHtml(slug)}" ${on ? "checked" : ""}>
        <span class="asst-tool-body"><span class="asst-tool-name">${escHtml(p.name || slug)}</span><span class="asst-tool-desc">${escHtml(p.description || "")}</span></span>
      </label>`;
    }).join("");
    prHost.querySelectorAll("[data-asst-prompt]").forEach(cb => {
      cb.addEventListener("change", () => {
        _asst.promptsSel = new Set([...prHost.querySelectorAll("[data-asst-prompt]:checked")].map(x => x.dataset.asstPrompt));
        _asstUpdateContextSummary();
        _asstLoadCommands();
        _asstScheduleSave(true);
      });
    });
  }
  const mcHost = $("#asst-mcp-pick");
  if (mcHost) {
    const rows = c.mcp || [];
    const mcCount = $("#asst-mcp-count");
    if (mcCount) mcCount.textContent = String(rows.length);
    if (!rows.length) mcHost.innerHTML = '<span class="hint">No MCP servers available for this key.</span>';
    else mcHost.innerHTML = rows.map(s => {
      const ns = s.namespace || "";
      const on = _asst.mcpSel === null || _asst.mcpSel.has(ns);
      const n = (s.tools || []).length;
      return `<label class="asst-tool" title="${escHtml(ns)}">
        <input type="checkbox" data-asst-mcp="${escHtml(ns)}" ${on ? "checked" : ""}>
        <span class="asst-tool-body"><span class="asst-tool-name">${escHtml(ns)}</span><span class="asst-tool-desc">${n} tool${n === 1 ? "" : "s"} · ${escHtml(s.status || "")}</span></span>
      </label>`;
    }).join("");
    mcHost.querySelectorAll("[data-asst-mcp]").forEach(cb => {
      cb.addEventListener("change", () => {
        _asst.mcpSel = new Set([...mcHost.querySelectorAll("[data-asst-mcp]:checked")].map(x => x.dataset.asstMcp));
        _asstUpdateContextSummary();
        _asstScheduleSave(true);
      });
    });
  }
  const plHost = $("#asst-plugins-pick");
  if (plHost) {
    const tools = _asst.pluginTools || [];
    const plugins = (_asst.pluginPlugins || []).length
      ? _asst.pluginPlugins : (_asst.farmPlugins || []);
    const loaded = !!((_asst.pluginTools || []).length ||
      (_asst.pluginPlugins || []).length ||
      (_asst.cfg || {}).desktop_agent_connected);
    const plCount = $("#asst-plugins-count");
    if (plCount) plCount.textContent = String(plugins.length || tools.length);
    const names = new Map(plugins.map((p) =>
      [String(p.id || ""), String(p.name || p.id || "")]));
    if (!tools.length) {
      plHost.innerHTML = plugins.length
        ? plugins.map((p) => `<div class="asst-tool"><span class="asst-tool-body"><span class="asst-tool-name">${escHtml(p.name || p.id || p.package)}</span><span class="asst-tool-desc">${loaded ? "Loaded · no callable tools (hooks/transform only)" : "Installed · connect a companion to use it"}</span></span></div>`).join("")
        : '<span class="hint">No plugin tools loaded. Connect a companion with plugins enabled.</span>';
    } else {
      plHost.innerHTML = tools.map((t) => {
        const pid = String(t.id || "");
        const tool = String(t.tool || "");
        const key = pid + ":" + tool;
        const on = _asst.pluginSel === null || _asst.pluginSel.has(key);
        const pname = names.get(pid) || pid;
        return `<label class="asst-tool" title="${escHtml(t.description || tool)}">
          <input type="checkbox" data-asst-plugin-tool="${escHtml(key)}" ${on ? "checked" : ""}>
          <span class="asst-tool-body"><span class="asst-tool-name">${escHtml(pname)} · ${escHtml(tool)}</span><span class="asst-tool-desc">${escHtml(t.description || "")}</span></span>
        </label>`;
      }).join("");
      plHost.querySelectorAll("[data-asst-plugin-tool]").forEach((cb) => {
        cb.addEventListener("change", () => {
          _asst.pluginSel = new Set([...plHost.querySelectorAll("[data-asst-plugin-tool]:checked")].map((x) => x.dataset.asstPluginTool));
          _asstUpdateContextSummary();
          _asstScheduleSave(true);
        });
      });
    }
  }
  _asstUpdateContextSummary();
}

document.querySelectorAll("[data-asst-tools-all]").forEach(b => {
  b.addEventListener("click", (e) => {
    e.preventDefault(); e.stopPropagation();
    const c = _asst.cfg || {};
    if (b.dataset.asstToolsAll === "skills") _asst.skillsSel = new Set((c.skills || []).map(s => s.slug));
    else if (b.dataset.asstToolsAll === "prompts") _asst.promptsSel = new Set((c.prompts || []).map(p => p.slug));
    else if (b.dataset.asstToolsAll === "plugins") _asst.pluginSel = new Set((_asst.pluginTools || []).map(t => String(t.id || "") + ":" + String(t.tool || "")));
    else _asst.mcpSel = new Set((c.mcp || []).map(s => s.namespace));
    _asstRenderTools();
    _asstScheduleSave(true);
  });
});
document.querySelectorAll("[data-asst-tools-none]").forEach(b => {
  b.addEventListener("click", (e) => {
    e.preventDefault(); e.stopPropagation();
    if (b.dataset.asstToolsNone === "skills") _asst.skillsSel = new Set();
    else if (b.dataset.asstToolsNone === "prompts") _asst.promptsSel = new Set();
    else if (b.dataset.asstToolsNone === "plugins") _asst.pluginSel = new Set();
    else _asst.mcpSel = new Set();
    _asstRenderTools();
    _asstScheduleSave(true);
  });
});

let _asstThinkingTimer = null;
let _asstThinkLabel = "Thinking";
const _AST_THINK_PHRASES = ["Thinking", "Pondering", "Brainstorming",
  "Reasoning", "Gathering context", "Connecting the dots",
  "Working through it", "Formulating a plan", "Checking the details"];

function _asstThinkingHtml() {
  return `<div class="asst-thinking" role="status" aria-live="polite">
    <span class="asst-thinking-dots"><i></i><i></i><i></i></span>
    <span class="asst-thinking-label asst-phrase-in">${escHtml(_asstThinkLabel)}</span>
  </div>`;
}

function _asstStartThinking() {
  _asstStopThinking();
  let idx = 0;
  _asstThinkLabel = _AST_THINK_PHRASES[0];
  _asstThinkingTimer = setInterval(() => {
    idx = (idx + 1) % _AST_THINK_PHRASES.length;
    _asstThinkLabel = _AST_THINK_PHRASES[idx];
    const el = document.querySelector("#asst-log .asst-thinking-label");
    if (el) {
      el.textContent = _asstThinkLabel;
      el.classList.remove("asst-phrase-in");
      void el.offsetWidth;
      el.classList.add("asst-phrase-in");
    }
  }, 2400);
}

function _asstStopThinking() {
  if (_asstThinkingTimer) clearInterval(_asstThinkingTimer);
  _asstThinkingTimer = null;
}

function _asstUpdateMemoryUi() {
  const c = _asst.cfg || {};
  const el = $("#asst-memory-status");
  if (!el) return;
  if (!c.memory_available) {
    el.innerHTML = `<span class="status-bad">Memory disabled</span> — ${escHtml(c.memory_reason || "Qdrant is not available")}. Install/start Qdrant in the Memory tab.`;
  } else if (!(c.embedding || []).length) {
    el.innerHTML = `<span class="status-warn">Memory needs an embedding model</span> — pick one in Settings → Models.`;
  } else {
    const coll = $("#asst-collection")?.value || "";
    el.innerHTML = coll ? `Memory on — recalling from <b>${escHtml(coll)}</b>.` : "Memory on — pick a collection to recall documents.";
  }
}

function _asstUpdateActions() {
  const c = _asst.cfg || {};
  const set = (id, ok, why) => {
    const b = $(id); if (!b) return;
    b.disabled = !ok;
    b.title = ok ? "" : why;
  };
  const canImage = !!(c.vision && c.vision.length);
  const canDoc = !!(c.memory_available && (c.embedding || []).length);
  set("#asst-plus-btn", canImage || canDoc,
      "No vision model or memory embedding — configure one in Settings → Models");
  set("#asst-audio-btn", !!(c.audio && c.audio.length), "No audio model available — configure one in Settings → Models");
  const plus = $("#asst-plus-btn");
  if (plus && !plus.disabled) plus.title = "Queue an image or document";
  const mic = $("#asst-audio-btn");
  if (mic && !mic.disabled) mic.title = "Voice input — records, transcribes, and puts the text in the box";
}

function _asstOpenImage(src) {
  if (!src) return;
  document.querySelector(".asst-img-overlay")?.remove();
  const ov = document.createElement("div");
  ov.className = "asst-img-overlay";
  ov.setAttribute("role", "dialog");
  ov.setAttribute("aria-modal", "true");
  const img = document.createElement("img");
  img.src = src;
  img.alt = "Full size image";
  const close = document.createElement("button");
  close.type = "button";
  close.className = "asst-img-close";
  close.setAttribute("aria-label", "Close image");
  close.innerHTML = '<i class="fa-solid fa-xmark"></i>';
  const dismiss = () => {
    ov.remove();
    document.removeEventListener("keydown", onKey);
  };
  const onKey = (e) => { if (e.key === "Escape") dismiss(); };
  close.addEventListener("click", dismiss);
  ov.addEventListener("click", (e) => { if (e.target === ov) dismiss(); });
  document.addEventListener("keydown", onKey);
  ov.append(img, close);
  document.body.appendChild(ov);
}

document.addEventListener("click", (e) => {
  const img = e.target.closest("#asst-log img");
  if (!img) return;
  e.preventDefault();
  _asstOpenImage(img.currentSrc || img.src);
});

let _asstAskEl = null;

function _asstAskClose() {
  if (_asstAskEl) {
    _asstAskEl.remove();
    _asstAskEl = null;
  }
}

// Model-initiated question: a modal with selectable options (single or multi)
// plus a "type your own" field. The streamed reply is paused server-side until
// the user answers; Skip resolves it without waiting for the timeout.
function _asstShowQuestion(q) {
  if (!q || !q.id) return;
  _asstAskClose();
  const items = (Array.isArray(q.questions) && q.questions.length)
    ? q.questions
    : [{ header: q.header, question: q.question, options: q.options,
         allow_custom: q.allow_custom, multi_select: q.multi_select }];
  const n = items.length;
  const paginated = n > 1;
  let cur = 0;
  const states = items.map(item => ({
    item: item || {}, selected: new Set(), optHost: null, customEl: null,
  }));
  const back = document.createElement("div");
  back.className = "ask-backdrop";
  back.innerHTML = `
    <div class="ask-modal" role="dialog" aria-modal="true" aria-labelledby="ask-title">
      <div class="ask-head" id="ask-title"></div>
      <div class="ask-progress" hidden>
        <span class="ask-progress-label"></span>
        <div class="ask-progress-track"><div class="ask-progress-fill"></div></div>
      </div>
      <div class="ask-questions"></div>
      <div class="ask-actions">
        <button type="button" class="small ask-skip">Skip</button>
        <span class="ask-nav-spacer"></span>
        <button type="button" class="small ask-back" hidden>Back</button>
        <button type="button" class="small ask-send">Next</button>
      </div>
    </div>`;
  const head = back.querySelector(".ask-head");
  const progress = back.querySelector(".ask-progress");
  const progressLabel = back.querySelector(".ask-progress-label");
  const progressFill = back.querySelector(".ask-progress-fill");
  const host = back.querySelector(".ask-questions");
  const send = back.querySelector(".ask-send");
  const backBtn = back.querySelector(".ask-back");
  head.textContent = q.title || (paginated ? "A few questions" : "Question");
  const sync = () => {
    states.forEach(st => {
      st.optHost?.querySelectorAll(".ask-option").forEach(b => {
        const on = st.selected.has(b.dataset.value);
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
    });
  };
  states.forEach((st, idx) => {
    const item = st.item || {};
    const multi = !!item.multi_select;
    const allowCustom = true;
    const box = document.createElement("div");
    box.className = "ask-item";
    box.hidden = idx !== 0;
    const itemHead = document.createElement("div");
    itemHead.className = "ask-item-head";
    itemHead.textContent = item.header || "";
    if (itemHead.textContent.trim()) box.appendChild(itemHead);
    const qEl = document.createElement("div");
    qEl.className = "ask-item-q";
    qEl.textContent = item.question || "";
    box.appendChild(qEl);
    const optHost = document.createElement("div");
    optHost.className = "ask-options";
    box.appendChild(optHost);
    st.optHost = optHost;
    (Array.isArray(item.options) ? item.options : []).forEach(o => {
      const label = typeof o === "string" ? o : ((o && (o.label || o.value)) || "");
      const desc = (o && o.description) || "";
      if (!label) return;
      const b = document.createElement("button");
      b.type = "button";
      b.className = "ask-option";
      b.dataset.value = label;
      b.setAttribute("aria-pressed", "false");
      b.innerHTML = `<span class="ask-option-label">${escHtml(label)}</span>` +
        (desc ? `<span class="ask-option-desc">${escHtml(desc)}</span>` : "");
      b.addEventListener("click", () => {
        if (multi) {
          if (st.selected.has(label)) st.selected.delete(label);
          else st.selected.add(label);
        } else {
          st.selected.clear();
          st.selected.add(label);
          if (st.customEl) st.customEl.value = "";
        }
        sync();
        // Single-choice = a complete answer: advance after a beat (not on the
        // last step, where the user must confirm with Send answers).
        if (!multi && paginated && idx < n - 1) {
          const from = idx;
          setTimeout(() => { if (cur === from) showStep(from + 1); }, 220);
        }
      });
      optHost.appendChild(b);
    });
    if (allowCustom) {
      const ta = document.createElement("textarea");
      ta.className = "ask-custom";
      ta.rows = 2;
      ta.placeholder = "Type your own answer…";
      ta.addEventListener("input", () => {
        if (!multi && ta.value.trim()) st.selected.clear();
        sync();
      });
      box.appendChild(ta);
      st.customEl = ta;
    }
    host.appendChild(box);
  });
  function showStep(i) {
    cur = Math.max(0, Math.min(i, n - 1));
    states.forEach((st, idx) => {
      const box = st.optHost?.closest(".ask-item");
      if (box) box.hidden = idx !== cur;
    });
    progress.hidden = !paginated;
    progressLabel.textContent = `Question ${cur + 1} of ${n}`;
    progressFill.style.width = `${((cur + 1) / n) * 100}%`;
    backBtn.hidden = cur === 0;
    send.textContent = cur === n - 1
      ? (paginated ? "Send answers" : "Send answer") : "Next";
    const box = host.children[cur];
    (box?.querySelector(".ask-option, .ask-custom") || send).focus();
  }
  async function submit(skip) {
    send.disabled = true;
    const answers = states.map(st => ({
      selected: skip ? [] : [...st.selected],
      custom: skip ? "" : (st.customEl ? st.customEl.value.trim() : ""),
    }));
    try {
      await api("POST", "/api/assistant/answer", {
        question_id: q.id,
        answers,
      });
      _asstAskClose();
      toast(skip ? "Questions skipped" : (paginated ? "Answers sent" : "Answer sent"), "ok");
    } catch (e) {
      toast("Could not send answer: " + (e.message || e), "bad");
      send.disabled = false;
    }
  }
  back.querySelector(".ask-skip").addEventListener("click", () => submit(true));
  send.addEventListener("click", () => {
    if (paginated && cur < n - 1) showStep(cur + 1);
    else submit(false);
  });
  backBtn.addEventListener("click", () => showStep(cur - 1));
  back.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); submit(true); }
    else if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      if (paginated && cur < n - 1) showStep(cur + 1);
      else submit(false);
    }
  });
  document.body.appendChild(back);
  _asstAskEl = back;
  sync();
  showStep(0);
}

function _asstIsMarkdown(src) {
  const t = String(src || "");
  return /```|^\s{0,3}#{1,6}\s|^\s*[-*+]\s|^\s*\d+\.\s|^\s*\|.*\||\*\*|__|\[[^\]]+\]\(|^\s*>|`[^`]+`/m.test(t);
}

function _asstAnswerInner(src) {
  const t = String(src || "");
  if (_asstIsMarkdown(t)) return renderMarkdown(t);
  return escHtml(t).replace(/\n/g, "<br>");
}

function _asstAnswerHtml(src) {
  const t = String(src || "");
  return _asstIsMarkdown(t)
    ? `<div class="md-block">${renderMarkdown(t)}</div>`
    : `<div class="asst-plain">${escHtml(t).replace(/\n/g, "<br>")}</div>`;
}

function _asstAddMessage(role, text, images, opts = {}) {
  const log = $("#asst-log");
  if (!log) return null;
  const div = document.createElement("div");
  div.className = `chat-msg chat-${role}`;
  if (role === "user") {
    const imgs = Array.isArray(images) ? images : (images ? [images] : []);
    const showText = text && !(imgs.length && text === "[image]");
    const imgsHtml = imgs.length
      ? `<div class="asst-msg-images">${imgs.map(src => `<img class="asst-msg-image" src="${escHtml(src)}" alt="attached image" title="Click to enlarge">`).join("")}</div>`
      : "";
    div.innerHTML = (showText ? `<div>${escHtml(text).replace(/\n/g, "<br>")}</div>` : "") + imgsHtml;
  } else {
    const reasoning = String(opts.reasoning || "");
    const reasonHtml = reasoning
      ? `<details class="chat-reasoning" open><summary>Thinking…</summary><div class="chat-reasoning-body">${assistantMd(reasoning)}</div></details>`
      : "";
    div.innerHTML = reasonHtml + _asstAnswerHtml(text);
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "asst-msg-copy";
    copy.title = "Copy message";
    copy.innerHTML = '<i class="fa-solid fa-copy"></i>';
    copy.addEventListener("click", async () => {
      try { await copyText(text); toast("copied", "ok"); }
      catch (_) { toast("copy unavailable", "bad"); }
    });
    div.appendChild(copy);
  }
  log.appendChild(div);
  if (role !== "user") renderMermaidIn(div);
  log.scrollTop = log.scrollHeight;
  return div;
}

function _asstRenderHistory() {
  const log = $("#asst-log");
  if (!log) return;
  log.innerHTML = "";
  if (!_asst.history.length) {
    log.innerHTML = `<div class="asst-empty">
      <h3>How can I help?</h3>
      <p class="hint">Ask anything, attach files, dictate speech, or enable tools from the side panel.</p>
      <div class="asst-suggestions">
        ${["What can you help me with?", "Help me plan a small project", "Explain a technical concept simply"].map(t => `<button type="button" class="asst-suggestion">${escHtml(t)}</button>`).join("")}
      </div>
    </div>`;
    log.querySelectorAll(".asst-suggestion").forEach(b => {
      b.addEventListener("click", () => {
        const input = $("#asst-input");
        if (!input) return;
        input.value = b.textContent;
        _asstAutoGrow();
        input.focus();
      });
    });
    return;
  }
  _asst.history.forEach(m => {
    if (m.role === "system" ||
        String(m.content || "").startsWith("[farm-doc-context]")) return;
    _asstAddMessage(
      m.role === "assistant" ? "assistant" : "user",
      m.content, m.images, { reasoning: m.reasoning });
  });
}

function _asstSideTab(name) {
  const wrap = $("#asst-wrap");
  if (wrap && wrap.classList.contains("side-collapsed")) {
    _asstSetSideCollapsed(false);
  }
  document.querySelectorAll("[data-asst-side]").forEach(b => {
    b.classList.toggle("active", b.dataset.asstSide === name);
  });
  const chats = $("#asst-side-chats");
  const tools = $("#asst-side-tools");
  if (chats) chats.hidden = name !== "chats";
  if (tools) tools.hidden = name !== "tools";
  const arts = $("#asst-side-artifacts");
  if (arts) arts.hidden = name !== "artifacts";
  const agents = $("#asst-side-agents");
  if (agents) agents.hidden = name !== "agents";
  const desktop = $("#asst-side-desktop");
  if (desktop) desktop.hidden = name !== "desktop";
  const autos = $("#asst-side-automations");
  if (autos) autos.hidden = name !== "automations";
  if (name === "artifacts") _asstLoadArtifacts();
  if (name === "automations") _asstLoadAutomations();
  if (name === "agents") {
    _asstLoadAgents();
    _asstAgentsEnsureStream();
    _asstAgentsPollStart();
  } else {
    _asstAgentsPollStop();
  }
  try { localStorage.setItem("asst-side-tab", name); } catch (_) {}
}

function _asstSideStorageKey() {
  return window.matchMedia("(max-width:720px)").matches
    ? "asst-side-collapsed-mobile" : "asst-side-collapsed";
}

function _asstSetSideCollapsed(collapsed, fromHistory) {
  const wrap = $("#asst-wrap");
  if (!wrap) return;
  const mobile = window.matchMedia("(max-width:720px)").matches;
  collapsed = !!collapsed;
  if (mobile) {
    if (!collapsed && !_asst.drawerPushed) {
      try { history.pushState({ asstDrawer: 1 }, ""); } catch (_) {}
      _asst.drawerPushed = true;
    } else if (collapsed && _asst.drawerPushed && !fromHistory) {
      _asst.drawerPushed = false;
      try { history.back(); } catch (_) {}
    } else if (collapsed) {
      _asst.drawerPushed = false;
    }
  }
  wrap.classList.toggle("side-collapsed", collapsed);
  const scrim = $("#asst-drawer-scrim");
  if (scrim) scrim.setAttribute("aria-hidden", collapsed ? "true" : "false");
  const toggle = $("#asst-side-toggle");
  if (toggle) toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
  const btn = $("#asst-side-collapse");
  if (btn) {
    btn.innerHTML = collapsed
      ? '<i class="fa-solid fa-angles-right"></i>'
      : '<i class="fa-solid fa-angles-left"></i>';
    btn.title = collapsed ? "Expand panel" : "Collapse panel";
  }
  try { localStorage.setItem(_asstSideStorageKey(), collapsed ? "1" : "0"); } catch (_) {}
}

function _asstSyncComposerPlaceholder() {
  const input = $("#asst-input");
  if (!input) return;
  input.placeholder = window.matchMedia("(max-width:720px)").matches
    ? "Message…"
    : "Message... (Enter to send, Shift+Enter for a new line)";
}

function _asstSyncMobileChrome() {
  const mobile = window.matchMedia("(max-width:720px)").matches;
  const btn = $("#asst-side-toggle");
  if (btn) {
    btn.innerHTML = mobile
      ? '<i class="fa-solid fa-bars"></i>'
      : '<i class="fa-solid fa-table-columns"></i>';
    btn.title = mobile ? "Chats, tools, artifacts, agents" : "Show/hide Chats and Tools";
  }
  _asstSyncComposerPlaceholder();
}

function _asstInitSide() {
  const mobile = window.matchMedia("(max-width:720px)").matches;
  let tab = "chats", collapsed = mobile;
  try {
    tab = localStorage.getItem("asst-side-tab") || "chats";
    const saved = localStorage.getItem(_asstSideStorageKey());
    if (saved !== null) collapsed = saved === "1";
  } catch (_) {}
  _asstSideTab(["chats", "tools", "artifacts", "agents", "automations", "desktop"].includes(tab) ? tab : "chats");
  _asstSetSideCollapsed(collapsed);
  _asstSyncMobileChrome();
}

function _asstNearBottom(el, threshold = 80) {
  if (!el) return true;
  return el.scrollHeight - el.scrollTop - el.clientHeight < threshold;
}

function _asstAutoGrow() {
  const el = $("#asst-input");
  if (!el) return;
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 220) + "px";
}

function _asstSetStop(mode) {
  const stop = $("#asst-stop-btn");
  const send = $("#asst-send");
  const hidden = mode === "hidden";
  if (stop) {
    stop.hidden = hidden;
    stop.disabled = mode !== "enabled";
  }
  if (send) send.style.display = hidden ? "" : "none";
}

function _asstFmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1073741824) return `${(n / 1048576).toFixed(1)} MB`;
  return `${(n / 1073741824).toFixed(1)} GB`;
}

let _asstArtifactRows = [];
let _asstArtifactSel = new Set();
let _asstArtifactSource = new Map();
let _asstArtifactSelectMode = false;

function _asstArtifactUpdateBulk() {
  const total = _asstArtifactRows.length;
  const n = _asstArtifactSel.size;
  const box = $("#asst-artifacts-bulk");
  if (box) box.hidden = !_asstArtifactSelectMode || !total;
  const toggle = $("#asst-artifacts-select-toggle");
  if (toggle) toggle.innerHTML = _asstArtifactSelectMode
    ? '<i class="fa-solid fa-xmark"></i> Cancel'
    : '<i class="fa-solid fa-square-check"></i> Select';
  const all = $("#asst-artifacts-select-all");
  if (all) all.disabled = !total;
  const count = $("#asst-artifacts-selcount");
  if (count) count.textContent = `${n} selected`;
  const dl = $("#asst-artifacts-download");
  const del = $("#asst-artifacts-delete");
  if (dl) dl.disabled = !n;
  if (del) del.disabled = !n;
}

function _asstArtifactSelectedPaths() {
  return _asstArtifactRows.filter(a => _asstArtifactSel.has(a.path)).map(a => a.path);
}

function _asstArtifactPaintRow(row, on) {
  if (!row) return;
  row.classList.toggle("selected", !!on);
  row.setAttribute("aria-checked", on ? "true" : "false");
}

function _asstArtifactToggle(path) {
  if (_asstArtifactSel.has(path)) _asstArtifactSel.delete(path);
  else _asstArtifactSel.add(path);
  const on = _asstArtifactSel.has(path);
  document.querySelectorAll("[data-artifact-row]").forEach(r => {
    if (r.dataset.artifactRow === path) _asstArtifactPaintRow(r, on);
  });
  _asstArtifactUpdateBulk();
}

function _asstArtifactSaveBlob(blob, name) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name || "artifact";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}

async function _asstLoadArtifacts() {
  const host = $("#asst-artifacts-list");
  if (!host) return;
  host.innerHTML = '<span class="hint">Loading…</span>';
  try {
    const termP = api("GET", "/api/addons/terminal/artifacts")
      .then(r => r.artifacts || []).catch(() => []);
    const deskP = (_asst.cfg || {}).desktop_agent_connected
      ? api("GET", "/api/assistant/desktop/artifacts")
          .then(r => r.artifacts || []).catch(() => [])
      : Promise.resolve([]);
    const [term, desk] = await Promise.all([termP, deskP]);
    const rows = [
      ...term.map(a => Object.assign({}, a, { source: "terminal" })),
      ...desk.map(a => Object.assign({}, a, { source: "desktop" })),
    ];
    _asstArtifactRows = rows;
    _asstArtifactSource = new Map(rows.map(a => [a.path, a.source || "terminal"]));
    const live = new Set(rows.map(a => a.path));
    [..._asstArtifactSel].forEach(p => { if (!live.has(p)) _asstArtifactSel.delete(p); });
    if (!rows.length) {
      host.innerHTML = '<span class="hint">No artifacts yet. Ask the assistant to save a file under <code>artifacts/</code>.</span>';
      _asstArtifactUpdateBulk();
      return;
    }
    host.innerHTML = rows.map(a => {
      const sel = _asstArtifactSel.has(a.path);
      return `
      <div class="asst-artifact selectable${sel ? " selected" : ""}" data-artifact-row="${escHtml(a.path)}" role="checkbox" aria-checked="${sel ? "true" : "false"}" tabindex="0">
        <div class="asst-artifact-main">
          <div class="asst-artifact-name">${escHtml(a.path)}</div>
          <div class="asst-artifact-meta">${_asstFmtBytes(a.size)} · ${_asstChatAgo(a.modified)} · ${a.source === "desktop" ? "companion" : "sandbox"}</div>
        </div>
        <div class="asst-artifact-actions">
          <button type="button" data-artifact-dl="${escHtml(a.path)}" title="Download"><i class="fa-solid fa-download"></i></button>
          <button type="button" class="del" data-artifact-del="${escHtml(a.path)}" title="Delete"><i class="fa-solid fa-trash"></i></button>
        </div>
      </div>`;
    }).join("");
    host.querySelectorAll("[data-artifact-row]").forEach(row => {
      row.addEventListener("click", (ev) => {
        if (ev.target.closest(".asst-artifact-actions")) return;
        const path = row.dataset.artifactRow;
        if (!_asstArtifactSelectMode) {
          _asstDownloadArtifact(path);
          return;
        }
        _asstArtifactToggle(path);
      });
      row.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          _asstArtifactToggle(row.dataset.artifactRow);
        }
      });
    });
    host.querySelectorAll("[data-artifact-dl]").forEach(b => {
      b.addEventListener("click", () => _asstDownloadArtifact(b.dataset.artifactDl));
    });
    host.querySelectorAll("[data-artifact-del]").forEach(b => {
      b.addEventListener("click", () => _asstDeleteArtifact(b.dataset.artifactDel));
    });
    _asstArtifactUpdateBulk();
  } catch (e) {
    host.innerHTML = `<span class="status-bad">${escHtml(e.message || e)}</span>`;
  }
}

async function _asstDownloadArtifact(path) {
  try {
    const source = _asstArtifactSource.get(path) || "terminal";
    if (source === "desktop") {
      const f = await api("GET", "/api/assistant/desktop/file?path=" +
        encodeURIComponent(path));
      let bytes;
      if (f.encoding === "base64") {
        const bin = atob(String(f.content || ""));
        bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      } else {
        bytes = new TextEncoder().encode(String(f.content || ""));
      }
      _asstArtifactSaveBlob(new Blob([bytes]), String(path).split("/").pop() || "artifact");
      return;
    }
    const url = "/api/addons/terminal/artifacts/download?path=" + encodeURIComponent(path);
    const r = await fetch(url, { headers: _addonsAuthHeaders(), credentials: "include", cache: "no-store" });
    if (!r.ok) throw new Error((await r.text()).slice(0, 300) || r.statusText);
    _asstArtifactSaveBlob(await r.blob(), String(path).split("/").pop() || "artifact");
  } catch (e) {
    toast("download failed: " + (e.message || e), "bad");
  }
}

async function _asstDownloadSelectedArtifacts() {
  const paths = _asstArtifactSelectedPaths();
  if (!paths.length) return;
  if (paths.length === 1) return _asstDownloadArtifact(paths[0]);
  const desktop = paths.filter(p =>
    (_asstArtifactSource.get(p) || "terminal") === "desktop");
  const terminal = paths.filter(p =>
    (_asstArtifactSource.get(p) || "terminal") !== "desktop");
  try {
    if (desktop.length) {
      const r = await fetch("/api/assistant/desktop/artifacts/zip", {
        method: "POST",
        headers: _addonsAuthHeaders({ "Content-Type": "application/json" }),
        credentials: "include", cache: "no-store",
        body: JSON.stringify({ paths: desktop }),
      });
      if (!r.ok) throw new Error((await r.text()).slice(0, 300) || r.statusText);
      _asstArtifactSaveBlob(await r.blob(), "companion-artifacts.zip");
    }
    if (terminal.length) {
      const r = await fetch("/api/addons/terminal/artifacts/zip", {
        method: "POST",
        headers: _addonsAuthHeaders({ "Content-Type": "application/json" }),
        credentials: "include", cache: "no-store",
        body: JSON.stringify({ paths: terminal }),
      });
      if (!r.ok) throw new Error((await r.text()).slice(0, 300) || r.statusText);
      _asstArtifactSaveBlob(await r.blob(), "artifacts.zip");
    }
  } catch (e) {
    toast("download failed: " + (e.message || e), "bad");
  }
}

async function _asstDeleteArtifacts(paths) {
  if (!paths.length) return;
  let ok = 0, fail = 0;
  const desktop = paths.filter(p =>
    (_asstArtifactSource.get(p) || "terminal") === "desktop");
  const terminal = paths.filter(p =>
    (_asstArtifactSource.get(p) || "terminal") !== "desktop");
  if (desktop.length) {
    try {
      const r = await api("POST", "/api/assistant/desktop/artifacts/delete",
        { paths: desktop });
      ok += (r.deleted || []).length;
      fail += (r.errors || []).length;
      desktop.forEach(p => _asstArtifactSel.delete(p));
    } catch (_) {
      fail += desktop.length;
    }
  }
  for (const p of terminal) {
    try {
      const url = "/api/addons/terminal/artifacts?path=" + encodeURIComponent(p);
      const r = await fetch(url, { method: "DELETE", headers: _addonsAuthHeaders(), credentials: "include", cache: "no-store" });
      if (!r.ok) throw new Error((await r.text()).slice(0, 300) || r.statusText);
      ok++;
      _asstArtifactSel.delete(p);
    } catch (_) {
      fail++;
    }
  }
  toast(`deleted ${ok} artifact${ok === 1 ? "" : "s"}${fail ? ` (${fail} failed)` : ""}`, fail ? "bad" : "ok");
  _asstLoadArtifacts();
}

function _asstDeleteArtifact(path) {
  return _asstDeleteArtifacts([path]);
}

let _asstNotifications = [];

function _asstNotifBadge() {
  const b = $("#asst-notif-badge");
  if (!b) return;
  b.hidden = !_asstNotifications.length;
  b.textContent = String(_asstNotifications.length);
}

async function _asstLoadNotifications() {
  try {
    const r = await api("GET", "/api/assistant/notifications");
    _asstNotifications = r.notifications || [];
    _asstNotifBadge();
    if ($("#asst-notif-modal")) _asstRenderNotifications();
  } catch (_) {}
}

function _asstCloseNotifications() {
  $("#asst-notif-modal")?.remove();
}

function _asstRenderNotifications() {
  const m = $("#asst-notif-modal");
  if (!m) return;
  const host = m.querySelector(".asst-notif-list");
  if (!host) return;
  if (!_asstNotifications.length) {
    host.innerHTML = '<div class="hint">No notifications.</div>';
    return;
  }
  host.innerHTML = _asstNotifications.map(n => `
    <div class="notif-card" data-notif="${escHtml(n.id)}">
      <div class="notif-main">
        <div class="notif-name">${escHtml(n.name || "Automation")}</div>
        <div class="notif-sum">${escHtml(n.summary || n.status || "")}</div>
        <div class="notif-meta">${escHtml(n.status || "")}${n.outcome ? " · " + escHtml(n.outcome) : ""} · ${_asstChatAgo((n.ts || 0) / 1000)}</div>
      </div>
      <div class="notif-actions">
        <button type="button" class="small" data-notif-open="${escHtml(n.id)}">Open chat</button>
        <button type="button" class="small" data-notif-dismiss="${escHtml(n.id)}">Dismiss</button>
      </div>
    </div>`).join("");
  host.querySelectorAll("[data-notif-open]").forEach(b => b.onclick = () => {
    const n = _asstNotifications.find(x => x.id === b.dataset.notifOpen);
    _asstCloseNotifications();
    const input = $("#asst-input");
    if (input) {
      input.value = "Scheduled automation: " + (n?.name || "Automation") +
        "\n" + (n?.summary || n?.status || "") +
        "\n\nInvestigate this and suggest the next step.";
      input.focus();
      _asstAutoGrow();
    }
  });
  host.querySelectorAll("[data-notif-dismiss]").forEach(b => b.onclick = async () => {
    try {
      await api("DELETE", "/api/assistant/notifications/" +
        encodeURIComponent(b.dataset.notifDismiss));
      _asstNotifications = _asstNotifications.filter(x => x.id !== b.dataset.notifDismiss);
      _asstNotifBadge();
      _asstRenderNotifications();
    } catch (e) { toast(e.message || e, "bad"); }
  });
}

async function _asstOpenNotifications() {
  _asstCloseNotifications();
  const back = document.createElement("div");
  back.id = "asst-notif-modal";
  back.className = "modal";
  back.innerHTML = `
    <div class="modal-backdrop" data-notif-close></div>
    <div class="modal-dialog" role="dialog" aria-modal="true" aria-label="Notifications" style="max-width:760px">
      <div class="modal-header"><h3><i class="fa-solid fa-bell"></i> Notifications</h3>
        <div style="display:flex;gap:6px"><button type="button" class="small" id="asst-notif-clear">Clear all</button>
        <button type="button" class="small" data-notif-close><i class="fa-solid fa-xmark"></i></button></div></div>
      <div class="modal-body"><div class="asst-notif-list notif-list"></div></div>
    </div>`;
  document.body.appendChild(back);
  back.querySelectorAll("[data-notif-close]").forEach(el =>
    el.onclick = _asstCloseNotifications);
  back.querySelector("#asst-notif-clear").onclick = async () => {
    try {
      await api("DELETE", "/api/assistant/notifications");
      _asstNotifications = [];
      _asstNotifBadge();
      _asstRenderNotifications();
    } catch (e) { toast(e.message || e, "bad"); }
  };
  _asstRenderNotifications();
}

let _asstAutoJobs = [];
let _asstAutoEditId = "";

function _asstAutoFmt(ts) {
  const n = Number(ts || 0);
  if (!n) return "never";
  try { return new Date(n * 1000).toLocaleString(); } catch (_) { return "never"; }
}

function _asstAutoSyncFields() {
  const trigger = $("#asst-auto-trigger")?.value || "cron";
  const cronWrap = $("#asst-auto-cron-wrap");
  const onceWrap = $("#asst-auto-once-wrap");
  const eventWrap = $("#asst-auto-event-wrap");
  if (cronWrap) cronWrap.style.display = trigger === "cron" ? "" : "none";
  if (onceWrap) onceWrap.style.display = trigger === "once" ? "" : "none";
  if (eventWrap) eventWrap.style.display = trigger === "event" ? "" : "none";
  const target = $("#asst-auto-target")?.value || "sandbox";
  const agent = target === "agent";
  const companion = target === "companion";
  const commandWrap = $("#asst-auto-command-wrap");
  const promptWrap = $("#asst-auto-prompt-wrap");
  const modelWrap = $("#asst-auto-model-wrap");
  const harnessWrap = $("#asst-auto-harness-wrap");
  if (commandWrap) commandWrap.style.display = agent ? "none" : "";
  if (promptWrap) promptWrap.style.display = agent ? "" : "none";
  if (modelWrap) modelWrap.style.display = agent ? "" : "none";
  if (harnessWrap) harnessWrap.style.display = companion ? "" : "none";
  if (companion) {
    const sel = $("#asst-auto-harness");
    if (sel) {
      const cur = sel.value;
      const list = (_asst.cfg || {}).desktop_agent_harnesses || [];
      sel.innerHTML = '<option value="">Use currently selected companion</option>' +
        list.map(h => `<option value="${escHtml(h.id)}">${escHtml(h.name || h.id)}${h.connected ? "" : " · offline"}</option>`).join("");
      if ([...sel.options].some(o => o.value === cur)) sel.value = cur;
    }
  }
}

function _asstAutoOpen(job) {
  _asstAutoEditId = job?.id || "";
  $("#asst-auto-title").innerHTML = `<i class="fa-solid fa-clock-rotate-left"></i> ` +
    (job ? "Edit automation" : "New automation");
  $("#asst-auto-name").value = job?.name || "";
  $("#asst-auto-cron").value = job?.cron || "0 3 * * *";
  $("#asst-auto-trigger").value = job?.trigger_type || "cron";
  $("#asst-auto-event").value = job?.trigger_event || "chat_created";
  $("#asst-auto-once").value = job?.trigger_type === "once" ? (job.cron || "").slice(0, 16) : "";
  $("#asst-auto-kind").value = job?.kind || "task";
  $("#asst-auto-target").value = job?.target || "sandbox";
  $("#asst-auto-command").value = job?.command || "";
  $("#asst-auto-prompt").value = job?.prompt || "";
  $("#asst-auto-model").value = job?.model || "";
  $("#asst-auto-workspace").value = job?.workspace || "";
  $("#asst-auto-harness").value = job?.harness_id || "";
  $("#asst-auto-timeout").value = job?.timeout || 60;
  $("#asst-auto-offline").value = job?.offline_policy || "skip";
  $("#asst-auto-rounds").value = job?.max_rounds || 0;
  $("#asst-auto-tokens").value = job?.max_tokens || 0;
  $("#asst-auto-enabled").checked = job ? job.enabled !== false : true;
  $("#asst-auto-msg").textContent = "";
  _asstAutoSyncFields();
  $("#asst-auto-modal")?.classList.remove("hidden");
  $("#asst-auto-modal")?.setAttribute("aria-hidden", "false");
  setTimeout(() => $("#asst-auto-name")?.focus(), 0);
}

function _asstAutoClose() {
  $("#asst-auto-modal")?.classList.add("hidden");
  $("#asst-auto-modal")?.setAttribute("aria-hidden", "true");
}

function _asstRenderAutomations() {
  const host = $("#asst-auto-list");
  if (!host) return;
  if (!_asstAutoJobs.length) {
    host.innerHTML = '<span class="hint">No automations yet. Create one to run a task or heartbeat on a schedule.</span>';
    return;
  }
  host.innerHTML = _asstAutoJobs.map(j => `
    <div class="server-chip" style="display:block;margin-bottom:6px;padding:8px 10px">
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
        <b>${escHtml(j.name || "Automation")}</b>
        <span class="serving-ind">${escHtml(j.target || "sandbox")}${j.harness_id ? " · " + escHtml(j.harness_id) : ""}</span>
        <span class="hint">${escHtml(j.kind || "task")} · ${j.enabled ? "enabled" : "paused"}</span>
        <span style="flex:1"></span>
        <button class="small" data-auto-run="${escHtml(j.id)}"><i class="fa-solid fa-play"></i> Run</button>
        <button class="small" data-auto-history="${escHtml(j.id)}"><i class="fa-solid fa-list"></i> History</button>
        <button class="small" data-auto-toggle="${escHtml(j.id)}">${j.enabled ? "Pause" : "Resume"}</button>
        <button class="small" data-auto-edit="${escHtml(j.id)}"><i class="fa-solid fa-pen"></i></button>
        <button class="small danger" data-auto-del="${escHtml(j.id)}"><i class="fa-solid fa-trash"></i></button>
      </div>
      <div class="hint">${j.trigger_type === "event" ? "event: " + escHtml(j.trigger_event || "") : (j.trigger_type === "once" ? "once: " + escHtml(j.cron || "") : escHtml(j.cron || ""))} · next ${escHtml(_asstAutoFmt(j.next_run))} · last ${escHtml(_asstAutoFmt(j.last_run))}${j.last_status ? " · " + escHtml(j.last_status) : ""}</div>
      ${j.command ? `<div class="hint"><code>${escHtml(j.command.slice(0, 240))}</code></div>` : ""}
      ${j.prompt ? `<div class="hint">${escHtml(j.prompt.slice(0, 240))}</div>` : ""}
      ${j.last_output ? `<details class="hint" style="margin-top:4px"><summary>Last output</summary><pre style="max-height:180px;overflow:auto;white-space:pre-wrap">${escHtml(String(j.last_output).slice(0, 4000))}</pre></details>` : ""}
    </div>`).join("");
  host.querySelectorAll("[data-auto-edit]").forEach(b => b.onclick = () =>
    _asstAutoOpen(_asstAutoJobs.find(j => j.id === b.dataset.autoEdit)));
  host.querySelectorAll("[data-auto-del]").forEach(b => b.onclick = async () => {
    if (!await uiConfirm("Delete this automation?")) return;
    try { await api("DELETE", "/api/assistant/automations/" + encodeURIComponent(b.dataset.autoDel)); _asstLoadAutomations(); }
    catch (e) { toast(e.message || e, "bad"); }
  });
  host.querySelectorAll("[data-auto-toggle]").forEach(b => b.onclick = async () => {
    try { await api("POST", "/api/assistant/automations/" + encodeURIComponent(b.dataset.autoToggle) + "/toggle", {}); _asstLoadAutomations(); }
    catch (e) { toast(e.message || e, "bad"); }
  });
  host.querySelectorAll("[data-auto-history]").forEach(b => b.onclick = async () => {
    try {
      const r = await api("GET", "/api/assistant/automations/" +
        encodeURIComponent(b.dataset.autoHistory) + "/runs");
      const rows = r.runs || [];
      const text = rows.length ? rows.map(x => {
        const when = new Date((x.started || 0) * 1000).toLocaleString();
        return `${when} · ${x.status || ""}${x.outcome ? " · " + x.outcome : ""}\n` +
          `${x.output || x.error || ""}`.slice(0, 4000);
      }).join("\n\n---\n\n") : "No runs yet.";
      showAddonsTextModal("Automation history", text);
    } catch (e) { toast(e.message || e, "bad"); }
  });
  host.querySelectorAll("[data-auto-run]").forEach(b => b.onclick = async () => {
    toast("Running automation…", "info");
    try { await api("POST", "/api/assistant/automations/" + encodeURIComponent(b.dataset.autoRun) + "/run", {}); toast("Automation finished", "ok"); _asstLoadAutomations(); }
    catch (e) { toast(e.message || e, "bad"); }
  });
}

async function _asstLoadAutomations() {
  const host = $("#asst-auto-list");
  if (host) host.textContent = "Loading…";
  try {
    const r = await api("GET", "/api/assistant/automations");
    _asstAutoJobs = r.jobs || [];
    _asstRenderAutomations();
  } catch (e) {
    if (host) host.innerHTML = `<span class="status-bad">${escHtml(e.message || e)}</span>`;
  }
}

async function _asstSaveAutomation() {
  const msg = $("#asst-auto-msg");
  const target = $("#asst-auto-target")?.value || "sandbox";
  const body = {
    name: $("#asst-auto-name")?.value || "",
    cron: (($("#asst-auto-trigger")?.value === "once")
      ? ($("#asst-auto-once")?.value || "")
      : ($("#asst-auto-cron")?.value || "")),
    trigger_type: $("#asst-auto-trigger")?.value || "cron",
    trigger_event: $("#asst-auto-event")?.value || "",
    kind: $("#asst-auto-kind")?.value || "task",
    target,
    command: $("#asst-auto-command")?.value || "",
    prompt: $("#asst-auto-prompt")?.value || "",
    model: $("#asst-auto-model")?.value || "",
    harness_id: $("#asst-auto-harness")?.value || "",
    workspace: $("#asst-auto-workspace")?.value || "",
    offline_policy: $("#asst-auto-offline")?.value || "skip",
    max_rounds: Number($("#asst-auto-rounds")?.value || 0) || 0,
    max_tokens: Number($("#asst-auto-tokens")?.value || 0) || 0,
    timeout: Number($("#asst-auto-timeout")?.value || 60) || 60,
    enabled: !!$("#asst-auto-enabled")?.checked,
  };
  try {
    if (_asstAutoEditId) {
      await api("PATCH", "/api/assistant/automations/" + encodeURIComponent(_asstAutoEditId), body);
    } else {
      await api("POST", "/api/assistant/automations", body);
    }
    _asstAutoClose();
    toast("Automation saved", "ok");
    _asstLoadAutomations();
  } catch (e) {
    if (msg) msg.textContent = e.message || String(e);
  }
}

/* ---------------- Master todo list (update_todos tool) ---------------- */
let _asstTodos = [];
let _asstTodosHideTimer = null;

function _asstRenderTodos() {
  const box = $("#asst-todos");
  const list = $("#asst-todos-list");
  const count = $("#asst-todos-count");
  if (!box || !list) return;
  const todos = _asstTodos || [];
  if (!todos.length) {
    box.hidden = true;
    list.innerHTML = "";
    if (count) count.textContent = "";
    return;
  }
  if (_asstTodosHideTimer) {
    clearTimeout(_asstTodosHideTimer);
    _asstTodosHideTimer = null;
  }
  box.hidden = false;
  box.classList.remove("all-done");
  const done = todos.filter(t => t.status === "completed").length;
  const allDone = todos.every(t => t.status === "completed" || t.status === "cancelled");
  if (count) count.textContent = `${done}/${todos.length} done`;
  list.innerHTML = todos.map(t => {
    const st = t.status || "pending";
    const icon = st === "completed" ? "fa-circle-check"
      : st === "in_progress" ? "fa-circle-half-stroke"
      : st === "cancelled" ? "fa-circle-xmark" : "fa-circle";
    return `<div class="asst-todo ${escHtml(st)}"><i class="fa-solid ${icon}"></i><span>${escHtml(t.content || "")}</span></div>`;
  }).join("");
  if (allDone) {
    box.classList.add("all-done");
    _asstTodosHideTimer = setTimeout(() => {
      box.hidden = true;
      list.innerHTML = "";
      if (count) count.textContent = "";
      _asstTodosHideTimer = null;
    }, 1800);
  }
}

async function _asstLoadTodos() {
  const cid = _asst.chatId || "";
  try {
    const r = await api("GET", "/api/assistant/todos?chat_id=" +
      encodeURIComponent(cid));
    _asstTodos = r.todos || [];
  } catch (_) {
    _asstTodos = [];
  }
  _asstRenderTodos();
}

/* ---------------- Sub-agents panel ---------------- */
let _asstAgentRows = [];
let _asstAgentCap = null;
let _asstAgentSel = null;
let _asstAgentStream = null;
let _asstAgentModal = null;
let _asstAgentRefreshTimer = null;

function _asstAgentTerminal(st) {
  return st === "done" || st === "error" || st === "cancelled";
}

function _asstAgentVisible(a) {
  if (!a) return false;
  if (!_asst.chatId) return true;
  // legacy agents without a chat id stay visible; new ones are chat-scoped
  return !a.parent_chat || a.parent_chat === _asst.chatId;
}

function _asstFmtTokens(n) {
  n = Number(n) || 0;
  if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (n >= 1000) return (n / 1000).toFixed(n >= 10000 ? 0 : 1) + "k";
  return String(Math.round(n));
}

function _asstRenderAgentSlots() {
  const ctxEl = $("#asst-agents-context");
  const slotEl = $("#asst-agents-slots");
  const cap = _asstAgentCap;
  if (!cap || !cap.total) {
    if (ctxEl) ctxEl.textContent = "";
    if (slotEl) slotEl.innerHTML = "";
    return;
  }
  if (ctxEl) {
    const bits = [];
    if (cap.context_total) bits.push(`${_asstFmtTokens(cap.context_total)} ctx / replica`);
    if (cap.context_per_slot) bits.push(`${_asstFmtTokens(cap.context_per_slot)} ctx / agent`);
    if (cap.replicas > 1) bits.push(`${cap.replicas} replicas`);
    bits.push(`${cap.total} slot${cap.total === 1 ? "" : "s"} (${cap.subagents} sub + main)`);
    ctxEl.textContent = bits.join(" · ");
  }
  if (!slotEl) return;
  const active = _asstAgentRows.filter(a => !_asstAgentTerminal(a.status));
  const chips = ['<span class="asst-slot main" title="One inference slot is always reserved for the chat">main · reserved</span>'];
  for (let i = 0; i < cap.subagents; i++) {
    const a = active[i];
    if (a) {
      chips.push(`<span class="asst-slot active" data-agent-slot="${escHtml(a.id)}" title="${escHtml(a.name || "")} — ${escHtml(a.status || "")}">${escHtml(a.name || a.id)} · ${escHtml(a.status || "running")}</span>`);
    } else {
      chips.push(`<span class="asst-slot idle">slot ${i + 2} · idle</span>`);
    }
  }
  slotEl.innerHTML = chips.join("");
  slotEl.querySelectorAll("[data-agent-slot]").forEach(el => {
    el.addEventListener("click", () => _asstOpenAgent(el.dataset.agentSlot));
  });
}

let _asstAgentsPollTimer = null;
let _asstAgentSlotSig = "";

function _asstAgentsPollStart() {
  if (_asstAgentsPollTimer) return;
  _asstAgentsPollTimer = setInterval(() => {
    if (document.visibilityState === "hidden") return;
    const pane = $("#asst-side-agents");
    const wrap = $("#asst-wrap");
    if (!pane || pane.hidden) return;
    if (wrap && wrap.classList.contains("side-collapsed")) return;
    _asstLoadAgents(true);   // silent patch, no DOM rebuild
  }, 4000);
}

function _asstAgentsPollStop() {
  if (_asstAgentsPollTimer) clearInterval(_asstAgentsPollTimer);
  _asstAgentsPollTimer = null;
}

function _asstAgentCardFields(a) {
  const used = Number(a.context_used) || 0;
  const budget = Number(a.context_budget) || 0;
  const pct = budget ? Math.min(100, Math.max(0, Math.round(used / budget * 100))) : 0;
  const ctx = (budget || used)
    ? `${_asstFmtTokens(used)} / ${_asstFmtTokens(budget)} ctx` : "ctx —";
  const td = Number(a.todo_done) || 0;
  const tt = Number(a.todo_total) || 0;
  const tpct = tt ? Math.round(td / tt * 100) : 0;
  return { pct, ctx, td, tt, tpct };
}

function _asstAgentCardInner(a) {
  const f = _asstAgentCardFields(a);
  return `<div class="asst-agent-top">
      <div class="asst-agent-name">${escHtml(a.name || "agent")}</div>
      <span class="asst-agent-status ${escHtml(a.status || "queued")}">${escHtml(a.status || "queued")}</span>
    </div>
    <div class="asst-agent-meta">${escHtml(a.model || "")}</div>
    <div class="asst-agent-task">${escHtml(String(a.task || "").slice(0, 160))}</div>
    <div class="asst-agent-ctxbar"><span style="width:${f.pct}%"></span></div>
    <div class="asst-agent-ctxmeta">${escHtml(f.ctx)}</div>
    ${f.tt ? `<div class="asst-agent-todos"><span class="asst-agent-todotext">${f.td}/${f.tt} todos</span><span class="asst-agent-todobar"><span style="width:${f.tpct}%"></span></span></div>` : ""}
    ${a.result && _asstAgentTerminal(a.status) ? `<div class="asst-agent-result">${escHtml(String(a.result).slice(0, 220))}</div>` : ""}`;
}

function _asstRenderAgentSlotsIfChanged() {
  const cap = _asstAgentCap;
  const active = _asstAgentRows.filter(a => !_asstAgentTerminal(a.status));
  const sig = JSON.stringify([
    cap && cap.total, cap && cap.subagents, cap && cap.context_total,
    cap && cap.context_per_slot, cap && cap.replicas,
    active.map(a => [a.id, a.status, a.name]),
  ]);
  if (sig === _asstAgentSlotSig) return;
  _asstAgentSlotSig = sig;
  _asstRenderAgentSlots();
}

async function _asstLoadAgents(silent) {
  const host = $("#asst-agents-list");
  if (!host) return;
  const model = $("#asst-chat")?.value || "";
  try {
    const qs = [];
    if (model) qs.push("model=" + encodeURIComponent(model));
    if (_asst.chatId) qs.push("chat_id=" + encodeURIComponent(_asst.chatId));
    const r = await api("GET", "/api/assistant/agents" +
      (qs.length ? "?" + qs.join("&") : ""));
    _asstAgentRows = r.agents || [];
    _asstAgentCap = r.capacity || null;
    const capEl = $("#asst-agents-cap");
    if (capEl) {
      const cap = _asstAgentCap;
      const active = _asstAgentRows.filter(a => !_asstAgentTerminal(a.status)).length;
      capEl.textContent = cap
        ? `${active}/${cap.subagents} active · ${Math.max(0, cap.subagents - active)} idle`
        : "Sub-agents";
    }
    if (silent) _asstPatchAgents();
    else _asstRenderAgents();
  } catch (e) {
    if (!silent) host.innerHTML = `<span class="status-bad">${escHtml(e.message || e)}</span>`;
  }
}

// Silent live refresh: update text/widths/status in place; only rebuild the
// card list when the id set/order actually changes (new/removed agents).
function _asstPatchAgents() {
  _asstRenderAgentSlotsIfChanged();
  const host = $("#asst-agents-list");
  if (!host) return;
  const rows = _asstAgentRows;
  const els = [...host.querySelectorAll(".asst-agent[data-agent-id]")];
  const sameSet = els.length === rows.length &&
    els.every((el, i) => el.dataset.agentId === rows[i].id);
  if (!sameSet) { _asstRenderAgents(); return; }
  rows.forEach((a, i) => {
    const el = els[i];
    const f = _asstAgentCardFields(a);
    const name = el.querySelector(".asst-agent-name");
    if (name) name.textContent = a.name || "agent";
    const st = el.querySelector(".asst-agent-status");
    if (st) {
      st.textContent = a.status || "queued";
      st.className = "asst-agent-status " + (a.status || "queued");
    }
    const meta = el.querySelector(".asst-agent-meta");
    if (meta) meta.textContent = a.model || "";
    const task = el.querySelector(".asst-agent-task");
    if (task) task.textContent = String(a.task || "").slice(0, 160);
    const bar = el.querySelector(".asst-agent-ctxbar span");
    if (bar) bar.style.width = f.pct + "%";
    const ctx = el.querySelector(".asst-agent-ctxmeta");
    if (ctx) ctx.textContent = f.ctx;
    const todoText = el.querySelector(".asst-agent-todotext");
    if (f.tt && !todoText) {
      el.innerHTML = _asstAgentCardInner(a);
      return;
    }
    if (todoText) todoText.textContent = `${f.td}/${f.tt} todos`;
    const todoBar = el.querySelector(".asst-agent-todobar span");
    if (todoBar) todoBar.style.width = f.tpct + "%";
    const resEl = el.querySelector(".asst-agent-result");
    const wantRes = a.result && _asstAgentTerminal(a.status);
    if (wantRes && !resEl) { el.innerHTML = _asstAgentCardInner(a); return; }
    if (resEl) resEl.textContent = String(a.result || "").slice(0, 220);
  });
}

function _asstRenderAgents() {
  _asstAgentSlotSig = "";
  _asstRenderAgentSlots();
  const host = $("#asst-agents-list");
  if (!host) return;
  if (!_asstAgentRows.length) {
    host.innerHTML = '<span class="hint">No sub-agents yet. Ask for parallel work and the model can spawn them.</span>';
    return;
  }
  host.innerHTML = _asstAgentRows.map(a =>
    `<div class="asst-agent" data-agent-id="${escHtml(a.id)}">${_asstAgentCardInner(a)}</div>`
  ).join("");
  host.querySelectorAll("[data-agent-id]").forEach(el => {
    el.addEventListener("click", () => _asstOpenAgent(el.dataset.agentId));
  });
}

// Patch one card in place (SSE-live). Returns false when the card is new and
// the list must be rendered once.
function _asstPatchAgentCard(a) {
  const host = $("#asst-agents-list");
  if (!host) return false;
  let el = null;
  host.querySelectorAll(".asst-agent[data-agent-id]").forEach(x => {
    if (x.dataset.agentId === a.id) el = x;
  });
  if (!el) return false;
  const f = _asstAgentCardFields(a);
  const name = el.querySelector(".asst-agent-name");
  if (name) name.textContent = a.name || "agent";
  const st = el.querySelector(".asst-agent-status");
  if (st) {
    st.textContent = a.status || "queued";
    st.className = "asst-agent-status " + (a.status || "queued");
  }
  const meta = el.querySelector(".asst-agent-meta");
  if (meta) meta.textContent = a.model || "";
  const task = el.querySelector(".asst-agent-task");
  if (task) task.textContent = String(a.task || "").slice(0, 160);
  const bar = el.querySelector(".asst-agent-ctxbar span");
  if (bar) bar.style.width = f.pct + "%";
  const ctx = el.querySelector(".asst-agent-ctxmeta");
  if (ctx) ctx.textContent = f.ctx;
  const todoText = el.querySelector(".asst-agent-todotext");
  if (f.tt && !todoText) {
    el.innerHTML = _asstAgentCardInner(a);
    return true;
  }
  if (todoText) todoText.textContent = `${f.td}/${f.tt} todos`;
  const todoBar = el.querySelector(".asst-agent-todobar span");
  if (todoBar) todoBar.style.width = f.tpct + "%";
  const resEl = el.querySelector(".asst-agent-result");
  const wantRes = a.result && _asstAgentTerminal(a.status);
  if (wantRes && !resEl) { el.innerHTML = _asstAgentCardInner(a); return true; }
  if (resEl) resEl.textContent = String(a.result || "").slice(0, 220);
  return true;
}

function _asstAgentsUpsert(a) {
  if (!a || !a.id) return;
  const i = _asstAgentRows.findIndex(x => x.id === a.id);
  if (i >= 0) _asstAgentRows[i] = Object.assign({}, _asstAgentRows[i], a);
  else _asstAgentRows.unshift(a);
  const cap = _asstAgentCap;
  const capEl = $("#asst-agents-cap");
  if (capEl && cap) {
    const active = _asstAgentRows.filter(x => !_asstAgentTerminal(x.status)).length;
    capEl.textContent =
      `${active}/${cap.subagents} active · ${Math.max(0, cap.subagents - active)} idle`;
  }
  _asstRenderAgentSlotsIfChanged();
  if (!_asstPatchAgentCard(a)) _asstRenderAgents();
}

function _asstAgentsEvent(ev) {
  if (!ev || !ev.type) return;
  if (ev.type === "agents") {
    _asstAgentRows = (ev.agents || []).filter(_asstAgentVisible);
    _asstRenderAgents();
    return;
  }
  if (ev.type === "agent") {
    if (!_asstAgentVisible(ev.agent)) return;
    _asstAgentsUpsert(ev.agent);
    if (_asstAgentSel === ev.agent.id) _asstAgentRefreshSoon();
    return;
  }
  if ((ev.type === "agent_delta" || ev.type === "agent_step") &&
      _asstAgentSel === ev.id) {
    _asstAgentRefreshSoon();
  }
}

async function _asstAgentsEnsureStream() {
  if (_asstAgentStream) return;
  const ctrl = new AbortController();
  _asstAgentStream = ctrl;
  try {
    const res = await fetch("/api/assistant/agents/stream", {
      headers: _addonsAuthHeaders(), credentials: "include",
      cache: "no-store", signal: ctrl.signal,
    });
    if (!res.ok) { _asstAgentStream = null; return; }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const ln of lines) {
        const t = ln.trim();
        if (!t.startsWith("data:")) continue;
        try { _asstAgentsEvent(JSON.parse(t.slice(5).trim())); } catch (_) {}
      }
    }
  } catch (_) {
  } finally {
    if (_asstAgentStream === ctrl) _asstAgentStream = null;
    // SSE dropped (server restart / network): reconnect while the tab is open.
    const pane = $("#asst-side-agents");
    if (pane && !pane.hidden && document.visibilityState !== "hidden") {
      setTimeout(() => { if (!_asstAgentStream) _asstAgentsEnsureStream(); }, 2000);
    }
  }
}

function _asstAgentRefreshSoon() {
  if (_asstAgentRefreshTimer) return;
  _asstAgentRefreshTimer = setTimeout(() => {
    _asstAgentRefreshTimer = null;
    _asstAgentRefreshDetail();
  }, 400);
}

function _asstAgentRenderLog(a) {
  const parts = [];
  if (Array.isArray(a.todos) && a.todos.length) {
    const done = a.todos.filter(t => t.status === "completed").length;
    parts.push(`<div class="agent-todos"><div class="agent-todos-head">Todos ${done}/${a.todos.length}</div>` +
      a.todos.map(t => {
        const st = t.status || "pending";
        const icon = st === "completed" ? "fa-circle-check"
          : st === "in_progress" ? "fa-circle-half-stroke"
          : st === "cancelled" ? "fa-circle-xmark" : "fa-circle";
        return `<div class="agent-todo ${escHtml(st)}"><i class="fa-solid ${icon}"></i><span>${escHtml(t.content || "")}</span></div>`;
      }).join("") + `</div>`);
  }
  if (a.result) {
    parts.push(`<div class="agent-result"><div class="agent-result-head">Result</div><div class="md-block">${renderMarkdown(a.result)}</div></div>`);
  }
  for (const m of (a.messages || [])) {
    if (m.role === "assistant" && m.content) {
      parts.push(`<div class="agent-msg assistant"><div class="md-block">${renderMarkdown(m.content)}</div></div>`);
    } else if (m.role === "user") {
      parts.push(`<div class="agent-msg user"><div>${escHtml(m.content)}</div></div>`);
    }
  }
  for (const s of (a.steps || [])) {
    parts.push(`<div class="agent-step ${escHtml(s.kind || "")}"><b>${escHtml(s.name || s.kind || "")}</b>` +
      (s.text ? `<pre>${escHtml(String(s.text).slice(0, 4000))}</pre>` : "") + `</div>`);
  }
  if (a.live) {
    parts.push(`<div class="agent-live"><div class="md-block">${renderMarkdown(a.live)}</div></div>`);
  }
  if (a.error) parts.push(`<div class="status-bad">${escHtml(a.error)}</div>`);
  if (!parts.length) parts.push('<div class="hint">Waiting for the agent…</div>');
  return parts.join("");
}

function _asstAgentClose() {
  if (_asstAgentModal) { _asstAgentModal.remove(); _asstAgentModal = null; }
  _asstAgentSel = null;
}

async function _asstOpenAgent(id) {
  let a;
  try {
    a = (await api("GET", "/api/assistant/agents/" + encodeURIComponent(id))).agent;
  } catch (e) {
    toast("Could not open agent: " + (e.message || e), "bad");
    return;
  }
  _asstAgentClose();
  _asstAgentSel = id;
  const back = document.createElement("div");
  back.className = "agent-backdrop";
  back.innerHTML = `
    <div class="agent-modal" role="dialog" aria-modal="true" aria-labelledby="agent-title">
      <div class="agent-head"><span class="agent-title" id="agent-title"></span><span class="agent-chip"></span></div>
      <div class="agent-sub"></div>
      <div class="agent-log"></div>
      <div class="agent-actions">
        <button type="button" class="small agent-close">Close</button>
        <button type="button" class="small danger agent-cancel">Cancel agent</button>
      </div>
    </div>`;
  back.querySelector(".agent-title").textContent = a.name || "agent";
  const ctxA = (a.context_budget || a.context_used)
    ? ` · ${_asstFmtTokens(a.context_used || 0)} / ${_asstFmtTokens(a.context_budget || 0)} ctx`
    : "";
  back.querySelector(".agent-sub").textContent = `${a.model || ""}${ctxA}${a.task ? " · " + a.task : ""}`;
  const log = back.querySelector(".agent-log");
  log.innerHTML = _asstAgentRenderLog(a);
  const chip = back.querySelector(".agent-chip");
  chip.textContent = a.status || "";
  chip.className = "agent-chip " + (a.status || "");
  const cancelBtn = back.querySelector(".agent-cancel");
  cancelBtn.disabled = _asstAgentTerminal(a.status);
  cancelBtn.onclick = async () => {
    try {
      await api("POST", "/api/assistant/agents/" + encodeURIComponent(id) + "/cancel", {});
    } catch (e) { toast(e.message || e, "bad"); }
  };
  back.querySelector(".agent-close").onclick = _asstAgentClose;
  back.addEventListener("keydown", (e) => { if (e.key === "Escape") _asstAgentClose(); });
  document.body.appendChild(back);
  _asstAgentModal = back;
  log.scrollTop = log.scrollHeight;
}

async function _asstAgentRefreshDetail() {
  if (!_asstAgentSel || !_asstAgentModal) return;
  try {
    const a = (await api("GET", "/api/assistant/agents/" +
      encodeURIComponent(_asstAgentSel))).agent;
    const log = _asstAgentModal.querySelector(".agent-log");
    const near = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    log.innerHTML = _asstAgentRenderLog(a);
    const chip = _asstAgentModal.querySelector(".agent-chip");
    chip.textContent = a.status || "";
    chip.className = "agent-chip " + (a.status || "");
    _asstAgentModal.querySelector(".agent-cancel").disabled = _asstAgentTerminal(a.status);
    const ctxA = (a.context_budget || a.context_used)
      ? ` · ${_asstFmtTokens(a.context_used || 0)} / ${_asstFmtTokens(a.context_budget || 0)} ctx`
      : "";
    _asstAgentModal.querySelector(".agent-sub").textContent =
      `${a.model || ""}${ctxA}${a.task ? " · " + a.task : ""}`;
    if (near) log.scrollTop = log.scrollHeight;
  } catch (_) {}
}

async function _asstOpenBoard() {
  try {
    const r = await api("GET", "/api/assistant/agents/board?chat_id=" +
      encodeURIComponent(_asst.chatId || ""));
    const back = document.createElement("div");
    back.className = "agent-backdrop";
    back.innerHTML = `
      <div class="agent-modal" role="dialog" aria-modal="true" aria-label="Shared run board">
        <div class="agent-head"><span class="agent-title"><i class="fa-solid fa-clipboard-list"></i> Shared board</span></div>
        <div class="agent-sub">Run ${escHtml(r.run_id || "")} · shared contract + events</div>
        <div class="agent-log board-log"></div>
        <div class="agent-actions"><button type="button" class="small board-close">Close</button></div>
      </div>`;
    const log = back.querySelector(".board-log");
    const parts = [];
    if (r.contract) {
      parts.push(`<details class="board-contract" open><summary>Contract</summary><div class="md-block">${renderMarkdown(r.contract)}</div></details>`);
    }
    const evs = r.events || [];
    if (!evs.length) parts.push('<div class="hint">No board events yet.</div>');
    for (const ev of evs) {
      const files = (ev.files && ev.files.length) ? `<div class="hint">${escHtml(ev.files.join(", "))}</div>` : "";
      parts.push(`<div class="board-event"><div class="board-event-head"><b>${escHtml(ev.agent || "agent")}</b> <span class="board-event-type">${escHtml(ev.type || "")}</span></div><div class="board-event-text">${escHtml(ev.text || "")}</div>${files}</div>`);
    }
    log.innerHTML = parts.join("");
    const close = () => back.remove();
    back.querySelector(".board-close").onclick = close;
    back.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
    document.body.appendChild(back);
  } catch (e) {
    toast("Could not open board: " + (e.message || e), "bad");
  }
}

on("#asst-agents-refresh", "click", _asstLoadAgents);
on("#asst-agents-board", "click", _asstOpenBoard);

function _asstChatAgo(ts) {
  const s = Math.max(0, Date.now() / 1000 - (Number(ts) || 0));
  if (s < 60) return "now";
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

let _asstKnownChatIds = null;
let _asstChatSel = new Set();
let _asstChatSelectMode = false;
let _asstVisibleChatIds = new Set();

function _asstSelectAllVisibleChats() {
  if (!_asstVisibleChatIds.size) return;
  _asstChatSelectMode = true;
  _asstChatSel = new Set(_asstVisibleChatIds);
  document.querySelectorAll("#asst-chat-list [data-chat-id]").forEach((el) => {
    el.classList.toggle("selected", _asstChatSel.has(el.dataset.chatId));
  });
  _asstChatBulkRender();
}

function _asstChatBulkRender() {
  const bar = $("#asst-chat-bulk");
  if (!bar) return;
  const n = _asstChatSel.size;
  bar.hidden = !_asstChatSelectMode ||
    (!n && !_asstVisibleChatIds.size);
  const toggle = $("#asst-chat-select-toggle");
  if (toggle) toggle.innerHTML = _asstChatSelectMode
    ? '<i class="fa-solid fa-xmark"></i> Cancel'
    : '<i class="fa-solid fa-square-check"></i> Select';
  const count = $("#asst-chat-bulk-count");
  if (count) count.textContent = `${n} selected`;
  const exp = $("#asst-chat-export");
  const del = $("#asst-chat-delete");
  if (exp) {
    exp.innerHTML = _asstChatSelectMode
      ? `<i class="fa-solid fa-download"></i> Export${n ? ` (${n})` : ""}`
      : '<i class="fa-solid fa-download"></i> Export';
    exp.disabled = _asstChatSelectMode && !n;
  }
  if (del) {
    del.innerHTML = _asstChatSelectMode
      ? `<i class="fa-solid fa-trash"></i> Delete${n ? ` (${n})` : ""}`
      : '<i class="fa-solid fa-trash"></i> Delete';
    del.disabled = _asstChatSelectMode && !n;
  }
}

async function _asstExportSelectedChats() {
  const ids = [..._asstChatSel];
  if (!ids.length) return;
  const chats = [];
  for (const id of ids) {
    try {
      chats.push(await api("GET", `/api/assistant/chats/${encodeURIComponent(id)}/export`));
    } catch (_) {}
  }
  if (!chats.length) { toast("Nothing to export", "bad"); return; }
  const blob = new Blob([JSON.stringify({ version: 1, chats }, null, 2)],
    { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "farm-chats-export.json";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  toast(`${chats.length} chat${chats.length === 1 ? "" : "s"} exported`, "ok");
}

async function _asstDeleteSelectedChats() {
  const ids = [..._asstChatSel];
  if (!ids.length) return;
  if (!await uiConfirm(`Delete ${ids.length} chat${ids.length === 1 ? "" : "s"}?`)) return;
  let last = null;
  try { last = await api("POST", "/api/assistant/chats/bulk-delete", { ids }); }
  catch (_) {}
  _asstChatSel.clear();
  _asstChatSelectMode = false;
  if (last) {
    _asst.chatList = (last.chats && last.chats.chats) || [];
    const active = last.chats && last.chats.active;
    if (active) await _asstSelectChat(active);
    else {
      _asst.chatId = null;
      _asst.history = [];
      _asst.pinnedDocs = [];
      _asstTodos = [];
      _asstRenderTodos();
      _asstRenderHistory();
      _asstRenderAttachments();
    }
  }
  _asstRenderChatList();
  toast(`${ids.length} chat${ids.length === 1 ? "" : "s"} deleted`, "ok");
}

function _asstAnimateChatOut(id) {
  return new Promise((resolve) => {
    let target = null;
    document.querySelectorAll("#asst-chat-list [data-chat-id]").forEach(el => {
      if (el.dataset.chatId === id) target = el;
    });
    if (!target) return resolve();
    let done = false;
    const finish = () => { if (done) return; done = true; resolve(); };
    target.style.height = target.offsetHeight + "px";
    void target.offsetHeight;
    target.classList.add("asst-chat-item-leave");
    target.style.height = "0px";
    target.addEventListener("transitionend", finish, { once: true });
    setTimeout(finish, 260);
  });
}

function _asstRenderChatList() {
  const host = $("#asst-chat-list");
  if (!host) return;
  const q = (_asst.chatFilter || "").toLowerCase();
  const rows = (_asst.chatList || []).filter(c =>
    !q || String(c.title || "").toLowerCase().includes(q));
  if (!rows.length) {
    host.innerHTML = `<span class="hint">${q ? "No matching chats." : "No chats yet."}</span>`;
    _asstKnownChatIds = new Set();
    return;
  }
  const prev = _asstKnownChatIds;
  const next = new Set(rows.map(c => c.id));
  _asstVisibleChatIds = next;
  _asstChatSel = new Set([..._asstChatSel].filter(id => next.has(id)));
  host.innerHTML = rows.map(c => {
    const enter = (prev && !prev.has(c.id)) ? " asst-chat-item-enter" : "";
    const active = c.id === _asst.chatId ? " active" : "";
    const sel = _asstChatSelectMode && _asstChatSel.has(c.id) ? " selected" : "";
    return `
    <div class="asst-chat-item${active}${enter}${sel}" data-chat-id="${escHtml(c.id)}">
      <div class="asst-chat-item-main">
        <div class="asst-chat-item-title">${escHtml(c.title || "New chat")}</div>
        <div class="asst-chat-item-meta">${c.message_count || 0} msg · ${_asstChatAgo(c.updated)}</div>
      </div>
      <button type="button" class="asst-chat-item-del" data-chat-del="${escHtml(c.id)}" title="Delete chat"><i class="fa-solid fa-xmark"></i></button>
    </div>`;
  }).join("");
  _asstKnownChatIds = next;
  host.querySelectorAll("[data-chat-id]").forEach(el => {
    el.addEventListener("click", (e) => {
      if (e.target.closest("[data-chat-del]")) return;
      if (_asstChatSelectMode) {
        const id = el.dataset.chatId;
        if (_asstChatSel.has(id)) _asstChatSel.delete(id);
        else _asstChatSel.add(id);
        el.classList.toggle("selected", _asstChatSel.has(id));
        _asstChatBulkRender();
        return;
      }
      _asstSelectChat(el.dataset.chatId);
    });
  });
  _asstChatBulkRender();
  host.querySelectorAll("[data-chat-del]").forEach(b => {
    b.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      _asstDeleteChat(b.dataset.chatDel);
    });
  });
}

async function _asstRefreshChatList() {
  try {
    const r = await api("GET", "/api/assistant/chats");
    _asst.chatList = r.chats || [];
    _asstRenderChatList();
  } catch (_) {}
}

async function _asstRestoreChatDesktop(c) {
  if (!(_asst.cfg || {}).desktop_agent_connected) return;
  const hid = String(c.harness_id || "");
  const ws = String(c.workspace || "");
  try {
    if (hid) {
      await api("POST", "/api/assistant/companion/harnesses/select", { id: hid });
      _asst.cfg.desktop_agent_selected = hid;
    }
    const r = await api("POST", "/api/assistant/companion/workspace",
      { workspace: ws, harness_id: hid });
    const next = String((r && r.workspace) || ws || "");
    _asst.cfg.desktop_agent_workspace = next;
    const hint = $("#asst-desktop-agent-hint");
    if (hint) hint.textContent = next
      ? "Workspace: " + next
      : "Using the companion home folder.";
  } catch (_) {}
}

async function _asstSelectChat(id) {
  if (!id) return;
  try {
    const c = await api("GET", `/api/assistant/chats/${encodeURIComponent(id)}`);
    _asst.chatId = c.id;
    _asst.history = c.messages || [];
    _asst.pinnedDocs = c.pinned_docs || [];
    _asstRenderHistory();
    _asstRenderAttachments();
    _asstRenderChatList();
    _asstRestoreChatDesktop(c);
    await _asstEnsureDocContext();
    _asstLoadTodos();
    _asstAgentClose();
    _asstAgentRows = [];
    _asstRenderAgents();
    _asstLoadAgents();
  } catch (e) {
    toast("Could not open chat: " + (e.message || e), "bad");
  }
}

async function _asstLoadChats() {
  try {
    const r = await api("GET", "/api/assistant/chats");
    _asst.chatList = r.chats || [];
    let id = r.active || (_asst.chatList[0] && _asst.chatList[0].id);
    if (!id) {
      _asst.chatId = null;
      _asst.history = [];
      _asst.pinnedDocs = [];
      _asstRenderHistory();
      _asstRenderChatList();
      return;
    }
    await _asstSelectChat(id);
    _asstRenderChatList();
  } catch (_) {
    _asst.history = [];
    _asstRenderHistory();
    _asstRenderChatList();
  }
}

async function _asstNewChat() {
  try {
    const c = await api("POST", "/api/assistant/chats", { title: "" });
    _asst.chatId = c.id;
    _asst.chatList = [c, ...(_asst.chatList || []).filter(x => x.id !== c.id)];
    _asst.history = [];
    _asst.pinnedDocs = [];
    _asstTodos = [];
    _asstRenderTodos();
    _asstAgentClose();
    _asstAgentRows = [];
    _asstRenderAgents();
    _asstRenderHistory();
    _asstRenderAttachments();
    _asstRenderChatList();
    toast("New chat", "ok");
  } catch (e) {
    toast("Could not create chat: " + (e.message || e), "bad");
  }
}

async function _asstUndoChat() {
  if (!_asst.chatId) return;
  const msgs = _asst.history || [];
  let lastUser = -1;
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i] && msgs[i].role === "user") { lastUser = i; break; }
  }
  if (lastUser <= 0) { toast("Nothing to undo", "warn"); return; }
  try {
    await api("POST", `/api/assistant/chats/${encodeURIComponent(_asst.chatId)}/revert`, { index: lastUser });
    await _asstSelectChat(_asst.chatId);
    await _asstRefreshChatList();
    toast("Reverted last turn", "ok");
  } catch (e) { toast("Could not revert: " + (e.message || e), "bad"); }
}

async function _asstForkChat() {
  if (!_asst.chatId) return;
  try {
    const c = await api("POST", `/api/assistant/chats/${encodeURIComponent(_asst.chatId)}/fork`, {});
    await _asstRefreshChatList();
    await _asstSelectChat(c.id);
    toast("Forked chat", "ok");
  } catch (e) { toast("Could not fork: " + (e.message || e), "bad"); }
}

async function _asstExportChat() {
  if (!_asst.chatId) return;
  try {
    const data = await api("GET", `/api/assistant/chats/${encodeURIComponent(_asst.chatId)}/export`);
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = (data.title || "chat").replace(/[^a-z0-9._ -]+/gi, "_") + ".json";
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  } catch (e) { toast("Could not export: " + (e.message || e), "bad"); }
}

async function _asstImportChat(file) {
  if (!file) return;
  try {
    const data = JSON.parse(await file.text());
    const c = await api("POST", "/api/assistant/chats/import", {
      version: data.version || 1,
      title: data.title || file.name.replace(/\.json$/i, ""),
      messages: data.messages || [],
      pinned_docs: data.pinned_docs || [],
    });
    await _asstRefreshChatList();
    await _asstSelectChat(c.id);
    toast("Chat imported", "ok");
  } catch (e) { toast("Could not import: " + (e.message || e), "bad"); }
}

async function _asstClearChat() {
  if (!_asst.chatId) return;
  try {
    const c = await api("POST", `/api/assistant/chats/${encodeURIComponent(_asst.chatId)}/clear`, {});
    _asst.history = [];
    _asst.pinnedDocs = [];
    _asstTodos = [];
    _asstRenderTodos();
    _asstAgentClose();
    _asstAgentRows = [];
    _asstRenderAgents();
    _asstRenderHistory();
    _asstRenderAttachments();
    await _asstRefreshChatList();
    toast("Chat cleared", "ok");
  } catch (e) {
    toast("Could not clear chat: " + (e.message || e), "bad");
  }
}

async function _asstDeleteChat(id = "") {
  const cid = id || _asst.chatId;
  if (!cid) return;
  _asstAgentClose();
  _asstAgentRows = [];
  _asstRenderAgents();
  await _asstAnimateChatOut(cid);
  try {
    const r = await api("DELETE", `/api/assistant/chats/${encodeURIComponent(cid)}`);
    _asst.chatList = (r.chats && r.chats.chats) || [];
    const next = (r.chats && r.chats.active) ||
      (_asst.chatList[0] && _asst.chatList[0].id) || "";
    if (next) {
      await _asstSelectChat(next);
    } else {
      _asst.chatId = null;
      _asst.history = [];
      _asst.pinnedDocs = [];
      _asstTodos = [];
      _asstRenderTodos();
      _asstRenderHistory();
      _asstRenderAttachments();
      _asstRenderChatList();
    }
    toast("Chat deleted", "ok");
  } catch (e) {
    toast("Could not delete chat: " + (e.message || e), "bad");
    _asstRefreshChatList();
  }
}

async function _asstSaveHistory() {
  try {
    if (!_asst.chatId) {
      // Create the backing chat without clearing the message we are saving.
      const c = await api("POST", "/api/assistant/chats", { title: "" });
      _asst.chatId = c.id;
      _asst.chatList = [c, ...(_asst.chatList || []).filter(x => x.id !== c.id)];
    }
    await api("POST", `/api/assistant/chats/${encodeURIComponent(_asst.chatId)}`, {
      messages: _asst.history.map(m => ({
        role: m.role, content: m.content,
        ...(m.reasoning ? { reasoning: m.reasoning } : {}),
      })),
      pinned_docs: (_asst.pinnedDocs || []).map(d => d.doc_id),
      workspace: String((_asst.cfg || {}).desktop_agent_workspace || ""),
      harness_id: String((_asst.cfg || {}).desktop_agent_selected || ""),
    });
    _asstRefreshChatList();
  } catch (_) {}
}

function _asstSetLoading(show, title, detail, retry = false) {
  const el = $("#asst-loading");
  if (!el) return;
  el.classList.toggle("hidden", !show);
  const t = $("#asst-loading-title");
  const d = $("#asst-loading-detail");
  const r = $("#asst-loading-retry");
  if (t && title) t.textContent = title;
  if (d && detail != null) d.textContent = detail;
  if (r) r.hidden = !retry;
}

async function loadAssistant() {
  const first = !_asst.loaded;
  if (first) {
    _asstSetLoading(true, "Loading chat…",
      "Loading history, tools, and settings…");
  }
  try {
    if (!_asst.loaded) {
      _asst.loaded = true;
      await _asstLoadChats();
    }
    _asst.cfg = await api("GET", "/api/assistant/config");
    _asstRenderConfig();
    await _asstLoadSettings();
    _asstLoadNotifications();
    _asstStartSettingsStream();
    if (!_asst.harnessTimer) {
      _asst.harnessTimer = setInterval(_asstRefreshHarnessState, 3000);
    }
    await _asstEnsureDocContext();
    _asstSetStatus("ready", "status-ok");
    _asstSetLoading(false);
    _asstEnsureCollection();
  } catch (e) {
    _asst.loaded = false;
    _asstSetStatus("error", "status-bad");
    _asstSetLoading(true, "Could not load chat",
      (e && e.message) || "Check the farm connection and retry.", true);
  }
}

window.farmCompanionResume = async function () {
  try { if (typeof _asstRefreshChatList === "function") _asstRefreshChatList(); } catch (_) {}
  try { if (typeof _asstRefreshHarnessState === "function") _asstRefreshHarnessState(); } catch (_) {}
  try {
    if (!_asst.busy && _asst.chatId && !($("#asst-input")?.value || "").trim()) {
      const c = await api("GET", "/api/assistant/chats/" +
        encodeURIComponent(_asst.chatId));
      const next = JSON.stringify(c.messages || []);
      if (next !== JSON.stringify(_asst.history || [])) {
        _asst.history = c.messages || [];
        _asst.pinnedDocs = c.pinned_docs || [];
        _asstRenderHistory();
        _asstRenderAttachments();
      }
    }
  } catch (_) {}
  try { if (typeof _asstLoadTodos === "function") _asstLoadTodos(); } catch (_) {}
  try {
    if (!$("#asst-side-artifacts")?.hidden &&
        typeof _asstLoadArtifacts === "function") _asstLoadArtifacts();
  } catch (_) {}
  try {
    if (!$("#asst-side-agents")?.hidden &&
        typeof _asstLoadAgents === "function") _asstLoadAgents();
  } catch (_) {}
};

async function _asstEnsureCollection() {
  if (_asst.ensured) return;
  const c = _asst.cfg || {};
  if (!c.memory_available) return;
  try {
    const e = await api("POST", "/api/assistant/memory/ensure", {});
    if (!e || !e.collection) return;
    _asst.ensured = true;
    const known = (c.collections || []).includes(e.collection);
    if (e.created || !known) {
      _asst.cfg = await api("GET", "/api/assistant/config");
      _asstRenderConfig();
    }
    const sel = $("#asst-collection");
    if (sel && !sel.value) { sel.value = e.collection; _asstUpdateMemoryUi(); }
    if (e.created) toast(`Created your memory collection ${e.collection}`, "ok");
  } catch (_) { /* retry next open */ }
}

function _asstRenderAttachments() {
  const host = $("#asst-attachments");
  const mode = $("#asst-mode");
  if (!host) return;
  host.innerHTML = "";
  (_asst.images || []).forEach((src, idx) => {
    const chip = document.createElement("span");
    chip.className = "asst-chip";
    chip.innerHTML = `<img src="${escHtml(src)}" alt=""> image ${idx + 1} <button class="small" data-rm-image="${idx}" title="Remove"><i class="fa-solid fa-xmark"></i></button>`;
    host.appendChild(chip);
  });
  if (_asst.audio) {
    const chip = document.createElement("span");
    chip.className = "asst-chip";
    chip.textContent = "audio";
    const b = document.createElement("button");
    b.className = "small"; b.innerHTML = '<i class="fa-solid fa-xmark"></i>';
    b.onclick = () => { _asst.audio = null; _asstRenderAttachments(); };
    chip.appendChild(b);
    host.appendChild(chip);
  }
  if (_asst.docs && _asst.docs.length) {
    const chip = document.createElement("span");
    chip.className = "asst-chip";
    chip.textContent = `${_asst.docs.length} document(s): ` + _asst.docs.map(f => f.name).join(", ").slice(0, 90);
    const b = document.createElement("button");
    b.className = "small"; b.innerHTML = '<i class="fa-solid fa-xmark"></i>';
    b.onclick = () => { _asst.docs = []; _asstRenderAttachments(); };
    chip.appendChild(b);
    host.appendChild(chip);
  }
  (function () {
    for (const d of (_asst.pinnedDocs || [])) {
      const chip = document.createElement("span");
      chip.className = "asst-chip";
      chip.innerHTML = `<i class="fa-solid fa-file-lines"></i> ${escHtml(d.title || d.doc_id)}`;
      const b = document.createElement("button");
      b.className = "small"; b.title = "Remove from this chat's context";
      b.innerHTML = '<i class="fa-solid fa-xmark"></i>';
      b.onclick = () => {
        _asst.pinnedDocs = _asst.pinnedDocs.filter(x => x !== d);
        _asstRenderAttachments();
      };
      chip.appendChild(b);
      host.appendChild(chip);
    }
  })();
  host.querySelectorAll('[data-rm-image]').forEach(b => {
    b.onclick = () => {
      _asst.images = (_asst.images || []).filter((_, i) => String(i) !== b.dataset.rmImage);
      _asstRenderAttachments();
    };
  });
  if (mode) mode.textContent = (_asst.images || []).length ? "vision" : (_asst.audio ? "audio → text" : "");
}

function _fileDataUrl(file) {
  return new Promise((res, rej) => {
    const r = new FileReader();
    r.onload = () => res(String(r.result || ""));
    r.onerror = rej;
    r.readAsDataURL(file);
  });
}
function _fileB64(file) {
  return _fileDataUrl(file).then(u => u.split(",", 2)[1] || "");
}
function _fileImageDataUrl(file, maxDim = 1600, quality = 0.88) {
  return new Promise((res, rej) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      try {
        let w = img.naturalWidth || 1, h = img.naturalHeight || 1;
        const scale = Math.min(1, maxDim / Math.max(w, h));
        w = Math.max(1, Math.round(w * scale));
        h = Math.max(1, Math.round(h * scale));
        const c = document.createElement("canvas");
        c.width = w; c.height = h;
        const ctx = c.getContext("2d");
        ctx.fillStyle = "#fff";
        ctx.fillRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        res(c.toDataURL("image/jpeg", quality));
      } catch (e) { rej(e); }
      finally { URL.revokeObjectURL(url); }
    };
    img.onerror = () => { URL.revokeObjectURL(url); rej(new Error("image decode failed")); };
    img.src = url;
  });
}

async function _asstTranscribe(dataUri, model) {
  const r = await api("POST", "/api/audio", { model, audio: dataUri, language: "English" });
  return String((r?.choices?.[0]?.message?.content) || "").trim();
}

function _asstInsertTranscript(text) {
  const t = String(text || "").trim();
  if (!t) return;
  const input = $("#asst-input");
  if (!input) return;
  const cur = String(input.value || "").replace(/\s+$/, "");
  input.value = cur ? cur + " " + t : t;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.focus();
  try { input.setSelectionRange(input.value.length, input.value.length); } catch (_) {}
}

async function _asstTranscribeToInput(dataUri) {
  const model = $("#asst-audio")?.value || "";
  if (!model) { toast("Pick an audio model to transcribe", "bad"); return; }
  _asstSetStatus("transcribing…", "status-warn");
  try {
    const transcript = await _asstTranscribe(dataUri, model);
    if (!transcript) throw new Error("no speech detected");
    _asstInsertTranscript(transcript);
    _asstSetStatus("ready", "status-ok");
    toast("Transcribed — edit and send", "ok");
  } catch (e) {
    _asstSetStatus("error", "status-bad");
    toast("transcription failed: " + (e?.message || e), "bad");
  }
}

function _asstOutboxSave() {
  try { localStorage.setItem("asst-outbox-v1", JSON.stringify(_asst.outbox)); }
  catch (_) {}
}

function _asstOutboxRender() {
  const el = $("#asst-outbox");
  if (!el) return;
  const n = (_asst.outbox || []).length;
  el.hidden = !n;
  if (!n) { el.innerHTML = ""; return; }
  el.innerHTML = `<span><i class="fa-solid fa-cloud-arrow-up"></i> ` +
    `${n} queued message${n === 1 ? "" : "s"} — waiting for network</span>` +
    `<span><button type="button" id="asst-outbox-send">Send</button> ` +
    `<button type="button" id="asst-outbox-clear">Clear</button></span>`;
  $("#asst-outbox-send")?.addEventListener("click", _asstOutboxFlush);
  $("#asst-outbox-clear")?.addEventListener("click", () => {
    _asst.outbox = []; _asstOutboxSave(); _asstOutboxRender();
  });
}

function _asstOutboxAdd(text) {
  const t = String(text || "").trim();
  if (!t) return;
  _asst.outbox.push({ text: t, ts: Date.now(), chat: _asst.chatId || "" });
  _asstOutboxSave();
  _asstOutboxRender();
}

async function _asstOutboxFlush() {
  if (!navigator.onLine) { toast("Still offline", "warn"); return; }
  if (_asst.busy) { toast("Wait for the current reply first", "warn"); return; }
  const item = (_asst.outbox || [])[0];
  if (!item) return;
  const input = $("#asst-input");
  if (input) input.value = item.text;
  _asst.outbox.shift();
  _asstOutboxSave();
  _asstOutboxRender();
  await asstSend();
}

try {
  _asst.outbox = JSON.parse(localStorage.getItem("asst-outbox-v1") || "[]");
  if (!Array.isArray(_asst.outbox)) _asst.outbox = [];
} catch (_) { _asst.outbox = []; }

async function asstSend() {
  if (_asst.busy) return;
  const input = $("#asst-input");
  let text = (input?.value || "").trim();
  if (!navigator.onLine) {
    if (text) {
      _asstOutboxAdd(text);
      if (input) { input.value = ""; _asstAutoGrow(); }
      toast("Offline — message queued", "warn");
    }
    return;
  }
  await _asstFlushSettings();
  const chatModel = $("#asst-chat")?.value || "";
  const visionModel = $("#asst-vision")?.value || "";
  const audioModel = $("#asst-audio")?.value || "";
  const hasImages = !!(_asst.images || []).length;
  const hasDocs = !!(_asst.docs || []).length;
  const capability = hasImages ? "vision" : "chat";
  const model = hasImages ? (visionModel || chatModel) : chatModel;
  if (!model) { toast("Pick a chat model", "bad"); return; }
  if (!text && !hasImages && !hasDocs && !_asst.audio) {
    toast("Type a message, attach an image, or record audio", "bad");
    return;
  }

  const sendBtn = $("#asst-send");
  const resetSend = () => {
    _asst.busy = false;
    _asst.stopRequested = false;
    _asst.abort = null;
    _asst.requestActive = false;
    _asstSetStop("hidden");
    if (sendBtn) sendBtn.disabled = false;
  };
  _asst.busy = true;
  _asst.stopRequested = false;
  _asst.requestActive = true;
  _asst.abort = new AbortController();
  _asstSetStop("enabled");
  if (sendBtn) sendBtn.disabled = true;

  const memColl = $("#asst-collection")?.value || "";
  const memEmbed = $("#asst-embed")?.value || "";
  const warmModels = [...new Set([
    model,
    ...(hasImages ? [visionModel] : []),
    ...(_asst.audio ? [audioModel] : []),
    ...(((_asst.docs || []).length) ? [memEmbed] : []),
  ])].filter(Boolean);
  if (warmModels.length) {
    _asstSetStatus("warming " + warmModels.join(", ") + "…", "status-warn");
    try {
      await api("POST", "/api/assistant/warm", { models: warmModels },
                _asst.abort.signal);
    } catch (e) {
      if (e?.name === "AbortError" || _asst.stopRequested) {
        _asstSetStatus("stopped", "status-warn");
        resetSend();
        return;
      }
      toast("model warm failed: " + ((e && e.message) || e), "bad");
      _asstSetStatus("error", "status-bad");
      resetSend();
      return;
    }
  }

  if (_asst.audio) {
    if (!audioModel) { toast("Pick an audio model to transcribe", "bad"); resetSend(); return; }
    _asstSetStatus("transcribing…", "status-warn");
    try {
      const transcript = await _asstTranscribe(_asst.audio, audioModel);
      text = (transcript || "").trim();
    } catch (e) {
      toast("transcription failed: " + e.message, "bad");
      _asstSetStatus("error", "status-bad");
      resetSend();
      return;
    }
  }

  let ingestedDocs = false;
  let ingestErr = null;
  if ((_asst.docs || []).length) {
    _asstSetStatus("ingesting documents…", "status-warn");
    try {
      await _asstIngestDocs(true);
      ingestedDocs = true;
    } catch (err) {
      ingestErr = err;
    }
  }
  if (!text && !hasImages) {
    if (ingestedDocs) text = "Please review the attached document(s).";
    else {
      toast("document ingest failed: " + ((ingestErr && ingestErr.message) || ingestErr || "unknown error"), "bad");
      _asstSetStatus("error", "status-bad");
      resetSend();
      return;
    }
  } else if (ingestErr) {
    toast("documents failed to ingest — sending the rest: " + (ingestErr.message || ingestErr), "bad");
  }
  const images = [...(_asst.images || [])];
  const userText = text || (capability === "vision" ? "[image]" : "");
  const userMsg = { role: "user", content: userText };
  if (images.length) userMsg.images = images;
  _asst.history.push(userMsg);
  _asstRenderHistory();
  await _asstSaveHistory();
  if (input) { input.value = ""; _asstAutoGrow(); }
  _asst.audio = null; _asst.images = []; _asstRenderAttachments();

  _asst.followStream = true;
  const holder = document.createElement("div");
  holder.className = "chat-msg chat-assistant";
  _asstStartThinking();
  holder.innerHTML = _asstThinkingHtml();
  $("#asst-log").appendChild(holder);
  $("#asst-log").scrollTop = $("#asst-log").scrollHeight;

  const body = {
    model, capability,
    agent: $("#asst-agent")?.value || "",
    messages: _asst.history
      .filter(m => m.role !== "assistant" || String(m.content || "").trim())
      .map(m => ({ role: m.role, content: m.content })),
    system_prompt: $("#asst-system")?.value || "",
    images,
    skills: _asstSelectedSkills(),
    mcp_servers: _asstSelectedMcp(),
    plugin_tools: _asstSelectedPluginTools(),
    terminal_enabled: !!$("#asst-terminal-toggle")?.checked,
    collection: memColl,
    embedding_model: memEmbed,
    memory_k: 4,
    pinned_docs: (_asst.pinnedDocs || []).map(d => d.doc_id),
    chat_id: _asst.chatId || "",
  };

  _asstSetStatus("generating…", "status-warn");
  let full = "", reasoning = "";
  let streamSkel = null, renderRaf = 0;
  const t0 = performance.now();
  try {
    if (_asst.stopRequested) {
      const err = new Error("stopped");
      err.name = "AbortError";
      throw err;
    }
    _asst.requestActive = true;
    _asstSetStop("enabled");
    const res = await fetch("/api/assistant/chat", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: _asst.abort ? _asst.abort.signal : undefined,
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(d.detail || res.statusText);
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let recalled = [];
    let toolTrace = [];
    let lastMemSig = "", lastReasonSig = "";
    const memSig = () => recalled.map(h =>
      `${h.source || ""}|${h.chunk_index ?? ""}|${String(h.text || h.context || "").slice(0, 80)}`).join("~");
    // Fallback only when no render skeleton exists yet.
    const toolHtml = () => !toolTrace.length ? "" :
      `<details class="asst-tool-trace" open><summary><i class="fa-solid fa-terminal"></i> ${toolTrace.length} tool call${toolTrace.length === 1 ? "" : "s"}</summary>` +
      toolTrace.map(t => `<div class="asst-tool-trace-row"><div><b>${escHtml(t.name)}</b>` +
        (t.args && Object.keys(t.args).length ? ` <code>${escHtml(JSON.stringify(t.args))}</code>` : "") +
        `</div>${t.output != null ? `<pre>${escHtml(String(t.output).slice(0, 4000))}</pre>` : '<div class="hint">running…</div>'}</div>`).join("") +
      `</details>`;
    const memHtml = () => recalled.length
      ? `<details class="hint" style="margin-bottom:6px"><summary>Recalled ${recalled.length} chunk(s)</summary>${recalled.map(h => {
          let where = h.source || "";
          if (h.chunk_index != null) where += ` · chunk ${h.chunk_index + 1}/${h.chunk_count || "?"}`;
          if (h.headings && h.headings.length) where += " · " + h.headings.join(" › ");
          const body = String(h.context || h.text || "").slice(0, 700);
          const doc = h.doc_id ? ` <span class="hint">(doc ${escHtml(h.doc_id)})</span>` : "";
          return `<div style="margin:2px 0"><b>${escHtml(where)}</b> — ${escHtml(body)}${doc}</div>`;
        }).join("")}</details>`
      : "";
    // Incremental tool trace: one persistent <details>, rows appended/updated
    // in place. Replacing the whole trace on each tool event caused flashes.
    const patchTrace = (s) => {
      if (!s) return;
      const host = s.trace;
      if (!toolTrace.length) {
        if (host._details) { host._details.remove(); host._details = null; host._rows = []; }
        return;
      }
      if (!host._details) {
        const details = document.createElement("details");
        details.className = "asst-tool-trace asst-trace-in";
        details.open = true;
        setTimeout(() => details.classList.remove("asst-trace-in"), 320);
        const summary = document.createElement("summary");
        summary.innerHTML = '<i class="fa-solid fa-terminal"></i> <span class="asst-tool-count"></span>';
        const rows = document.createElement("div");
        details.append(summary, rows);
        host.append(details);
        host._details = details;
        host._rows = [];
        host._count = summary.querySelector(".asst-tool-count");
        host._rowHost = rows;
      }
      host._count.textContent =
        `${toolTrace.length} tool call${toolTrace.length === 1 ? "" : "s"}`;
      host._details.classList.toggle(
        "active", toolTrace.some((t) => t.output == null));
      for (let i = 0; i < toolTrace.length; i++) {
        const t = toolTrace[i];
        let rec = host._rows[i];
        if (!rec) {
          const row = document.createElement("div");
          row.className = "asst-tool-trace-row asst-row-in" +
            (t.name === "run_terminal" ? " tool-terminal" : "");
          const head = document.createElement("div");
          head.className = "asst-tool-head";
          const b = document.createElement("b");
          b.textContent = t.name || "tool";
          head.appendChild(b);
          const argText = t.rawArgs || (t.args && Object.keys(t.args).length
            ? JSON.stringify(t.args) : "");
          if (argText) {
            head.appendChild(document.createTextNode(" "));
            const code = document.createElement("code");
            code.textContent = argText;
            head.appendChild(code);
          }
          const state = document.createElement("span");
          state.className = "asst-tool-state";
          head.appendChild(state);
          const out = document.createElement("div");
          out.className = "asst-tool-out";
          row.append(head, out);
          host._rowHost.appendChild(row);
          rec = { el: row, out, state, code: head.querySelector("code"),
                  argSig: argText, sig: null };
          host._rows.push(rec);
          setTimeout(() => row.classList.remove("asst-row-in"), 320);
        }
        const sig = t.output == null ? "running" : String(t.output);
        if (rec.sig !== sig) {
          rec.sig = sig;
          const running = t.output == null;
          const text = running ? "" : String(t.output);
          const failed = !running && /^\[error\]|^\[exit [1-9]/i.test(text.trim());
          rec.el.classList.toggle("running", running);
          rec.el.classList.toggle("done", !running);
          rec.el.classList.toggle("failed", failed);
          rec.state.innerHTML = running
            ? '<i class="fa-solid fa-circle-notch fa-spin"></i>'
            : (failed ? '<i class="fa-solid fa-circle-xmark"></i>'
                      : '<i class="fa-solid fa-circle-check"></i>');
          rec.out.innerHTML = "";
          if (running) {
            const hint = document.createElement("div");
            hint.className = "hint asst-tool-running";
            hint.textContent = "running…";
            rec.out.appendChild(hint);
          } else {
            const pre = document.createElement("pre");
            pre.textContent = text.slice(0, 4000);
            rec.out.appendChild(pre);
          }
        }
        const nextArg = t.rawArgs || (t.args && Object.keys(t.args).length
          ? JSON.stringify(t.args) : "");
        if (rec.argSig !== nextArg) {
          rec.argSig = nextArg;
          if (!rec.code && nextArg) {
            const code = document.createElement("code");
            rec.el.querySelector(".asst-tool-head")?.appendChild(
              document.createTextNode(" "));
            rec.el.querySelector(".asst-tool-head")?.appendChild(code);
            rec.code = code;
          }
          if (rec.code) rec.code.textContent = nextArg;
        }
      }
      for (let i = toolTrace.length; i < host._rows.length; i++) {
        host._rows[i]?.el?.remove();
      }
      host._rows.length = toolTrace.length;
    };

    // One persistent skeleton per reply: rebuilding innerHTML on every token
    // reset CSS animations and flickered. The markdown block stays mounted and
    // only its inner HTML changes; updates are coalesced to one per frame.
    const ensureSkel = () => {
      if (streamSkel) return streamSkel;
      holder.innerHTML = "";
      const trace = document.createElement("div");
      const mem = document.createElement("div");
      const reason = document.createElement("details");
      reason.className = "chat-reasoning";
      reason.open = true;
      reason.hidden = true;
      reason.innerHTML = '<summary>Thinking…</summary><div class="chat-reasoning-body"></div>';
      const reasonBody = reason.querySelector(".chat-reasoning-body");
      const reasonMd = document.createElement("div");
      reasonMd.className = "md-block";
      reasonBody.appendChild(reasonMd);
      const answerWrap = document.createElement("div");
      answerWrap.className = "chat-answer";
      const md = document.createElement("div");
      md.className = "md-block asst-stream-md";
      answerWrap.appendChild(md);
      holder.append(trace, mem, reason, answerWrap);
      streamSkel = { trace, mem, reason, reasonBody, reasonMd, md };
      return streamSkel;
    };
    const doRender = () => {
      renderRaf = 0;
      const logEl = $("#asst-log");
      const stick = _asst.followStream !== false;
      const s = ensureSkel();
      patchTrace(s);
      const ms = memSig();
      if (ms !== lastMemSig) { lastMemSig = ms; s.mem.innerHTML = memHtml(); }
      if (reasoning) {
        if (s.reason.hidden) {
          s.reason.hidden = false;
          s.reason.classList.add("asst-fade-in");
        }
        if (reasoning !== lastReasonSig) {
          lastReasonSig = reasoning;
          s.reasonMd.innerHTML = assistantMd(reasoning);
        }
      }
      if (full) {
        s.md.classList.remove("asst-thinking-host");
        if (!s.md.dataset.answerStarted) {
          s.md.dataset.answerStarted = "1";
          s.md.classList.add("asst-answer-in");
        }
        s.md.classList.add("asst-streaming");
        s.md.innerHTML = renderMarkdown(full);
        holder.classList.remove("thinking");
        holder.classList.add("answering");
      } else {
        s.md.classList.add("asst-thinking-host");
        s.md.innerHTML = _asstThinkingHtml();
        holder.classList.add("thinking");
      }
      if (stick) logEl.scrollTop = logEl.scrollHeight;
    };
    const render = () => {
      if (renderRaf) return;
      renderRaf = requestAnimationFrame(doRender);
    };
    const consumeLine = (ln) => {
      const t = String(ln || "").trim();
      if (!t.startsWith("data:")) return;
      const payload = t.slice(5).trim();
      if (!payload || payload === "[DONE]") return;
      let ev; try { ev = JSON.parse(payload); } catch (_) { return; }
      if (ev.error) throw new Error(ev.error);
      if (ev.ask_user) { _asstShowQuestion(ev.ask_user); return; }
      if (ev.todos) {
        const cid = ev.todos.chat_id || "";
        if (!cid || cid === (_asst.chatId || "")) {
          _asstTodos = ev.todos.todos || [];
          _asstRenderTodos();
        }
        return;
      }
      if (Array.isArray(ev.memory)) { recalled = ev.memory; render(); return; }
      if (ev.tool_call_delta) {
        const d = ev.tool_call_delta;
        let row = toolTrace.find(t => t.output == null &&
          ((d.id && t.streamId === d.id) ||
           (d.index != null && t.streamIndex === d.index)));
        if (!row) {
          row = { name: d.name || "tool", args: {}, rawArgs: "",
                  output: null, streamId: d.id || "", streamIndex: d.index };
          toolTrace.push(row);
        }
        if (d.name) row.name = d.name;
        if (d.id) row.streamId = d.id;
        row.rawArgs = d.arguments || "";
        render(); return;
      }
      if (ev.tool_call) {
        const tc = ev.tool_call;
        let row = toolTrace.find(t => t.output == null &&
          ((tc.id && t.streamId === tc.id) ||
           (tc.index != null && t.streamIndex === tc.index)));
        if (!row) {
          row = { name: tc.name || "tool", args: {}, rawArgs: "",
                  output: null, streamId: tc.id || "", streamIndex: tc.index };
          toolTrace.push(row);
        }
        row.name = tc.name || row.name;
        row.args = tc.arguments || {};
        row.rawArgs = "";
        render(); return;
      }
      if (ev.tool_result) {
        const row = [...toolTrace].reverse().find(t => t.name === ev.tool_result.name && t.output == null);
        if (row) row.output = ev.tool_result.output || "";
        else toolTrace.push({ name: ev.tool_result.name || "tool", args: {}, output: ev.tool_result.output || "" });
        if (["spawn_agents", "wait_agents", "cancel_agent"].includes(ev.tool_result.name)) {
          _asstLoadAgents();
        }
        render(); return;
      }
      // OpenAI/llama.cpp SSE contract: text arrives in delta.content;
      // the terminal finish chunk has an empty delta, then [DONE].
      const d = (ev.choices && ev.choices[0] && ev.choices[0].delta) || {};
      const rd = (typeof d.reasoning_content === "string" && d.reasoning_content)
        || (typeof d.reasoning === "string" ? d.reasoning : "");
      let cc = d.content;
      if (Array.isArray(cc)) {
        cc = cc.map(x => (x && typeof x === "object") ? (x.text || "") : String(x)).join("");
      }
      if (rd) reasoning += rd;
      if (cc) full += cc;
      if (cc || rd) render();
    };
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n"); buf = lines.pop();
      for (const ln of lines) consumeLine(ln);
    }
    buf += dec.decode();
    if (buf.trim()) consumeLine(buf);
    // The SSE turn is over, so no tool can still be running. Close any row
    // whose result event was lost or never emitted.
    toolTrace.forEach((t) => {
      if (t.output == null) t.output = "[finished — no output returned]";
    });
    if (!full && !reasoning) full = "The model returned no text. Retry the message or switch models.";
    if (renderRaf) { cancelAnimationFrame(renderRaf); renderRaf = 0; }
    if (streamSkel) {
      patchTrace(streamSkel);
      streamSkel.mem.innerHTML = memHtml();
      if (reasoning) {
        streamSkel.reason.hidden = false;
        streamSkel.reasonMd.innerHTML = renderMarkdown(reasoning);
      }
      streamSkel.md.classList.remove("asst-streaming", "asst-thinking-host");
      holder.classList.remove("thinking");
      holder.classList.add("answering");
      streamSkel.md.innerHTML = full
        ? _asstAnswerInner(full)
        : (reasoning ? '<p class="hint">No final text was returned.</p>'
                     : _asstAnswerInner(full));
    } else {
      const finalAnswer = full
        ? _asstAnswerHtml(full)
        : (reasoning ? '<p class="hint">No final text was returned.</p>' : _asstAnswerHtml(full));
      holder.innerHTML = toolHtml() + memHtml() + (reasoning
        ? `<details class="chat-reasoning" open><summary>Thinking…</summary><div class="chat-reasoning-body">${assistantMd(reasoning)}</div></details><div class="chat-answer">${finalAnswer}</div>`
        : finalAnswer);
    }
    renderMermaidIn(holder);
    const secs = ((performance.now() - t0) / 1000).toFixed(1);
    const meta = document.createElement("div");
    meta.className = "chat-meta";
    meta.textContent = `${model} · ${secs}s`;
    holder.appendChild(meta);
    _asst.history.push({ role: "assistant", content: full,
                         ...(reasoning ? { reasoning } : {}) });
    _asstSaveHistory();
    _asstSetStatus("ready", "status-ok");
  } catch (e) {
    if (renderRaf) { cancelAnimationFrame(renderRaf); renderRaf = 0; }
    toolTrace.forEach((t) => {
      if (t.output == null) t.output = "[stopped before result]";
    });
    const stopped = _asst.stopRequested || e?.name === "AbortError" ||
      /abort/i.test(String(e?.message || e));
    if (stopped) {
      holder.innerHTML = (reasoning
        ? `<details class="chat-reasoning" open><summary>Thinking…</summary><div class="chat-reasoning-body">${assistantMd(reasoning)}</div></details>`
        : "") + _asstAnswerHtml(full || "_(stopped)_");
      renderMermaidIn(holder);
      if (full || reasoning) {
        _asst.history.push({ role: "assistant", content: full,
                             ...(reasoning ? { reasoning } : {}) });
        await _asstSaveHistory();
      }
      _asstSetStatus("stopped", "status-warn");
    } else {
      holder.innerHTML = `<p class="status-bad">${escHtml(e.message)}</p>`;
      _asstSetStatus("error", "status-bad");
      toast(e.message, "bad");
    }
  } finally {
    if (renderRaf) { cancelAnimationFrame(renderRaf); renderRaf = 0; }
    _asstAskClose();
    _asstStopThinking();
    _asst.abort = null;
    _asst.stopRequested = false;
    _asst.requestActive = false;
    _asstSetStop("hidden");
    _asst.busy = false;
    if (sendBtn) sendBtn.disabled = false;
    if (!$("#asst-side-artifacts")?.hidden) _asstLoadArtifacts();
  }
}

async function _asstEnsureDocContext(docIds) {
  const ids = (docIds || (_asst.pinnedDocs || []).map(d => d.doc_id))
    .map(x => String(x || "")).filter(Boolean);
  if (!ids.length) return false;
  const sel = $("#asst-collection")?.value || "";
  if (!sel) return false;
  const covered = _asst.history.some(m =>
    m.role === "system" &&
    String(m.content || "").startsWith("[farm-doc-context]") &&
    ids.every(id => String(m.content || "").includes(id)));
  if (covered) return true;
  try {
    const ctx = await api("POST", "/api/assistant/docs/context", {
      collection: sel, doc_ids: ids,
    });
    if (!ctx || !ctx.text) return false;
    _asst.history.push({
      role: "system",
      content: "[farm-doc-context] " + ids.join(",") + "\n" + ctx.text,
    });
    await _asstSaveHistory();
    return true;
  } catch (_) {
    return false;
  }
}

async function _asstIngestDocs(quiet = false) {
  if (!_asst.docs.length) return null;
  const c = _asst.cfg || {};
  if (!c.memory_available) throw new Error("Memory is disabled — " + (c.memory_reason || "Qdrant not available"));
  const sel = $("#asst-collection")?.value || "";
  const model = $("#asst-embed")?.value || "";
  if (!sel) throw new Error("Pick a memory collection in Settings → Memory");
  if (!model) throw new Error("Pick an embedding model in Settings → Models");
  _asstSetStatus("ingesting documents…", "status-warn");
  const files = [];
  for (const f of _asst.docs) files.push({ filename: f.name, data_b64: await _fileB64(f) });
  const r = await api("POST", "/api/assistant/ingest", { collection: sel, model, files });
  _asst.docs = [];
  for (const d of (r.documents || [])) {
    if (!d || !d.doc_id) continue;
    if (!_asst.pinnedDocs.some(x => x.doc_id === d.doc_id)) {
      _asst.pinnedDocs.push({
        doc_id: d.doc_id,
        title: d.title || d.source || d.doc_id,
        chunks: d.chunks || 0,
      });
    }
  }
  _asstRenderAttachments();
  const newIds = (r.documents || []).map(d => d.doc_id).filter(Boolean);
  if (newIds.length) await _asstEnsureDocContext(newIds);
  _asstSetStatus("ready", "status-ok");
  toast(`Ingested ${r.upserted} chunks into ${r.collection} — attached once to this chat's context`, "ok");
  if (!quiet && (r.documents || []).length) {
    _asstAddMessage("assistant",
      "📄 **Added to this chat's context:** " +
      (r.documents || []).map(d => d.title || d.source || d.doc_id).join(", ") +
      ". Ask me anything about it (e.g. \"summarize this\").");
  }
  return r;
}

on("#asst-loading-retry", "click", () => { _asst.loaded = false; loadAssistant(); });
on("#asst-send", "click", asstSend);
on("#asst-input", "keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); asstSend(); }
});
on("#asst-stop-btn", "click", () => {
  if (!_asst.busy || !_asst.requestActive) return;
  _asst.stopRequested = true;
  _asstAskClose();
  try { _asst.abort?.abort(); } catch (_) {}
  // Also cancel sub-agents and close their upstream Ollama streams. Ollama
  // has no cancel API, so aborting each request is the terminate signal.
  try {
    fetch("/api/assistant/stop", {
      method: "POST", credentials: "include", keepalive: true,
      headers: _addonsAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ chat_id: _asst.chatId || "" }),
    }).catch(() => {});
  } catch (_) {}
  toast("Stopping…", "ok");
});
on("#asst-chat-search", "input", () => {
  _asst.chatFilter = ($("#asst-chat-search")?.value || "").trim();
  _asstRenderChatList();
});
on("#asst-input", "input", () => { _asstAutoGrow(); _asstCommandMenu(); });
window.addEventListener("online", _asstOutboxRender);
window.addEventListener("offline", _asstOutboxRender);
_asstOutboxRender();
on("#asst-input", "blur", () => setTimeout(() => { $("#asst-command-menu")?.setAttribute("hidden", ""); }, 120));
on("#asst-new", "click", _asstNewChat);
document.querySelectorAll("[data-asst-side]").forEach(b => {
  b.addEventListener("click", () => _asstSideTab(b.dataset.asstSide));
});
on("#asst-side-collapse", "click", () => _asstSetSideCollapsed(!$("#asst-wrap")?.classList.contains("side-collapsed")));
on("#asst-side-toggle", "click", () => _asstSetSideCollapsed(!$("#asst-wrap")?.classList.contains("side-collapsed")));
_asstInitSide();
on("#asst-chat-new", "click", _asstNewChat);
on("#asst-chat-select-toggle", "click", () => {
  _asstChatSelectMode = !_asstChatSelectMode;
  if (!_asstChatSelectMode) _asstChatSel.clear();
  _asstRenderChatList();
});
on("#asst-chat-select-all", "click", _asstSelectAllVisibleChats);

on("#asst-chat-refresh", "click", _asstRefreshChatList);
on("#asst-notif-btn", "click", _asstOpenNotifications);
on("#asst-auto-refresh", "click", _asstLoadAutomations);
on("#asst-auto-new", "click", () => _asstAutoOpen(null));
on("#asst-auto-close", "click", _asstAutoClose);
on("#asst-auto-backdrop", "click", _asstAutoClose);
on("#asst-auto-trigger", "change", _asstAutoSyncFields);
on("#asst-auto-target", "change", _asstAutoSyncFields);
on("#asst-auto-harness", "change", () => {
  const id = $("#asst-auto-harness")?.value || "";
  const h = ((_asst.cfg || {}).desktop_agent_harnesses || [])
    .find(x => x.id === id);
  if (h && h.workspace) $("#asst-auto-workspace").value = h.workspace;
});
on("#asst-auto-save", "click", _asstSaveAutomation);
on("#asst-artifacts-refresh", "click", _asstLoadArtifacts);
on("#asst-artifacts-select-toggle", "click", () => {
  _asstArtifactSelectMode = !_asstArtifactSelectMode;
  if (!_asstArtifactSelectMode) _asstArtifactSel.clear();
  document.querySelectorAll("[data-artifact-row]").forEach(r => {
    _asstArtifactPaintRow(r, _asstArtifactSel.has(r.dataset.artifactRow));
  });
  _asstArtifactUpdateBulk();
});
on("#asst-artifacts-select-all", "click", () => {
  _asstArtifactSelectMode = true;
  _asstArtifactSel = new Set(_asstArtifactRows.map(a => a.path));
  document.querySelectorAll("[data-artifact-row]").forEach(r => {
    _asstArtifactPaintRow(r, _asstArtifactSel.has(r.dataset.artifactRow));
  });
  _asstArtifactUpdateBulk();
});
on("#asst-artifacts-download", "click", _asstDownloadSelectedArtifacts);
on("#asst-artifacts-delete", "click", () => _asstDeleteArtifacts(_asstArtifactSelectedPaths()));
on("#asst-chat-undo", "click", _asstUndoChat);
on("#asst-chat-fork", "click", _asstForkChat);
on("#asst-chat-export", "click", () => {
  if (_asstChatSelectMode && _asstChatSel.size) _asstExportSelectedChats();
  else _asstExportChat();
});
on("#asst-chat-import", "click", () => $("#asst-chat-import-file")?.click());
on("#asst-chat-import-file", "change", (e) => {
  const f = e.target.files && e.target.files[0];
  e.target.value = "";
  _asstImportChat(f);
});
on("#asst-chat-clear", "click", _asstClearChat);
on("#asst-chat-delete", "click", () => {
  if (_asstChatSelectMode && _asstChatSel.size) _asstDeleteSelectedChats();
  else _asstDeleteChat();
});
on("#asst-plus-btn", "click", () => $("#asst-plus-file")?.click());
on("#asst-plus-file", "change", async (e) => {
  const files = Array.from(e.target.files || []);
  e.target.value = "";
  if (!files.length) return;
  const c = _asst.cfg || {};
  const images = files.filter(f => (f.type || "").startsWith("image/"));
  const docs = files.filter(f => !(f.type || "").startsWith("image/"));
  let queued = false;
  if (images.length) {
    if (!(c.vision && c.vision.length)) {
      toast("No vision model available — configure one in Settings → Models", "bad");
    } else {
      const urls = await Promise.all(images.map(f => _fileImageDataUrl(f)));
      _asst.images = [...(_asst.images || []), ...urls];
      queued = true;
      toast(`${images.length} image(s) queued`, "ok");
    }
  }
  if (docs.length) {
    if (!(c.memory_available && (c.embedding || []).length)) {
      toast("Memory is disabled or no embedding model — configure in Settings", "bad");
    } else {
      _asst.docs = [...(_asst.docs || []), ...docs];
      queued = true;
      toast(`${docs.length} document(s) queued — will ingest on send`, "ok");
    }
  }
  if (queued) _asstRenderAttachments();
});
on("#asst-audio-btn", "click", async () => {
  const btn = $("#asst-audio-btn");
  if (_asst.recording && _asst.rec) { _asst.rec.stop(); return; }
  if (!navigator.mediaDevices?.getUserMedia) {
    toast("Microphone API unavailable — open the dashboard via localhost/HTTPS, or use the Audio test tab", "bad");
    return;
  }
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });
  } catch (e) {
    const why = e?.name === "NotAllowedError" ? "denied (see the browser prompt / padlock)"
      : e?.name === "NotFoundError" ? "no microphone found"
      : e?.name === "NotReadableError" ? "mic busy (another app holds it)"
      : (e?.message || "unavailable");
    toast("Microphone " + why, "bad");
    return;
  }
  _asst.recStream = stream;
  _asst.recChunks = [];
  const isFF = /firefox/i.test(navigator.userAgent);
  const prefs = isFF
    ? ["audio/ogg;codecs=opus", "audio/ogg", "audio/webm;codecs=opus", "audio/webm", "audio/mp4"]
    : ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
  const mime = prefs.find(t => { try { return MediaRecorder.isTypeSupported(t); } catch (_) { return false; } }) || "";
  const rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
  _asst.rec = rec;
  rec.ondataavailable = (e) => { if (e.data.size) _asst.recChunks.push(e.data); };
  rec.onstop = async () => {
    const blob = new Blob(_asst.recChunks, { type: rec.mimeType || mime || "audio/webm" });
    _asst.recChunks = [];
    if (_asst.recStream) { _asst.recStream.getTracks().forEach(t => t.stop()); _asst.recStream = null; }
    _asst.rec = null; _asst.recording = false;
    if (btn) { btn.classList.remove("active"); btn.innerHTML = '<i class="fa-solid fa-microphone"></i>'; }
    try {
      let payload = blob;
      // llama.cpp's ASR decoder only reads WAV/MP3/FLAC → re-encode in-browser
      if (!/^audio\/(wav|x-wav|wave|mpeg|mp3|flac)/i.test(blob.type)) {
        const ab = await blob.arrayBuffer();
        const acx = new (window.AudioContext || window.webkitAudioContext)();
        const buf = await acx.decodeAudioData(ab);
        payload = await audioBufferToWav(buf, 16000);
        try { await acx.close(); } catch (_) {}
      }
      const dataUri = await _fileDataUrl(payload);
      await _asstTranscribeToInput(dataUri);
    } catch (e) {
      toast("Could not convert recording to WAV: " + (e.message || e), "bad");
    }
  };
  rec.start(250);
  _asst.recording = true;
  if (btn) { btn.classList.add("active"); btn.innerHTML = '<i class="fa-solid fa-stop"></i>'; }
  toast("Recording… click Stop when done", "ok");
});
on("#asst-collection", "change", _asstUpdateMemoryUi);
on("#asst-create-collection", "click", async () => {
  const name = ($("#asst-new-collection")?.value || "").trim();
  const model = $("#asst-embed")?.value || "";
  if (!name) { toast("Collection name required", "bad"); return; }
  if (!model) { toast("Pick an embedding model", "bad"); return; }
  try {
    const r = await api("POST", "/api/assistant/memory/create", { name, model });
    toast(r.created ? `Created ${name} (dim ${r.dim})` : `${name} already exists`, "ok");
    $("#asst-new-collection").value = "";
    await loadAssistant();
  } catch (e) { toast(e.message, "bad"); }
});
on("#asst-clear-memory", "click", async () => {
  const name = $("#asst-collection")?.value || "";
  if (!name) { toast("Pick a collection", "bad"); return; }
  if (!await uiConfirm(`Clear all points in "${name}"? This cannot be undone.`)) return;
  try { const r = await api("POST", "/api/assistant/memory/clear", { name }); toast(`Cleared ${r.deleted} points`, "ok"); }
  catch (e) { toast(e.message, "bad"); }
});
on("#asst-delete-memory", "click", async () => {
  const name = $("#asst-collection")?.value || "";
  if (!name) { toast("Pick a collection", "bad"); return; }
  if (!await uiConfirm(`Delete collection "${name}"? It will be recreated empty.`)) return;
  try { const r = await api("POST", "/api/assistant/memory/delete", { name }); toast(r.recreated ? "Collection reset" : "Collection deleted", "ok"); }
  catch (e) { toast(e.message, "bad"); }
});

/* Assistant settings modal */
let _asstSettingsTrigger = null;
function _asstOpenSettings() {
  _asstSettingsTrigger = document.activeElement;
  const m = $("#asst-settings-modal");
  if (!m) return;
  m.classList.remove("hidden", "modal-closing");
  m.setAttribute("aria-hidden", "false");
  setTimeout(() => $("#asst-settings-close")?.focus(), 0);
}
function _asstCloseSettings() {
  const m = $("#asst-settings-modal");
  if (!m) return;
  m.classList.add("modal-closing");
  m.setAttribute("aria-hidden", "true");
  setTimeout(() => {
    m.classList.add("hidden");
    m.classList.remove("modal-closing");
    try { _asstSettingsTrigger?.focus?.(); } catch (_) {}
  }, 160);
}
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("#asst-settings-modal")?.classList.contains("hidden")) {
    _asstCloseSettings();
  }
});
function _asstSelectSection(sec) {
  document.querySelectorAll("[data-asst-sec]").forEach(b =>
    b.classList.toggle("active", b.dataset.asstSec === sec));
  document.querySelectorAll("[data-asst-panel]").forEach(p => {
    p.hidden = p.dataset.asstPanel !== sec;
  });
}
on("#asst-settings-btn", "click", _asstOpenSettings);
on("#asst-settings-close", "click", _asstCloseSettings);
on("#asst-settings-done", "click", _asstCloseSettings);
on("#asst-settings-backdrop", "click", _asstCloseSettings);
document.querySelectorAll("[data-asst-sec]").forEach(b => {
  b.onclick = () => _asstSelectSection(b.dataset.asstSec);
});

/* Assistant settings persistence (per user) */
let _asstSaveTimer = null;

function _asstCollectSettings() {
  const v = (id) => $(id)?.value;
  return {
    chat_model: v("#asst-chat") || "",
    agent_profile: v("#asst-agent") || "",
    vision_model: v("#asst-vision") || "",
    audio_model: v("#asst-audio") || "",
    embedding_model: v("#asst-embed") || "",
    decision_model: v("#asst-decision") || "",
    collection: v("#asst-collection") || "",
    system_prompt: v("#asst-system") || "",
    skills: _asstSelectedSkills(),
    prompts: _asstSelectedPrompts(),
    mcp_servers: _asstSelectedMcp(),
    plugin_tools: _asstSelectedPluginTools(),
    terminal: !!$("#asst-terminal-toggle")?.checked,
    terminal_target: (_asst.cfg || {}).terminal_target || "sandbox",
    desktop_harness: (_asst.cfg || {}).desktop_agent_selected || "",
    bypass_permissions: !!$("#asst-bypass-perms")?.checked,
    context_compact_percent: Number($("#asst-compact-pct")?.value || 90) || 90,
  };
}

function _asstApplySettings(s) {
  if (!s) return;
  const setSel = (id, val) => {
    const el = $(id);
    if (!el || val == null || val === "") return;
    if ([...el.options].some(o => o.value === val)) el.value = val;
  };
  setSel("#asst-chat", s.chat_model);
  _asst.agentProfile = s.agent_profile || "";
  setSel("#asst-agent", s.agent_profile);
  setSel("#asst-vision", s.vision_model);
  setSel("#asst-audio", s.audio_model);
  setSel("#asst-embed", s.embedding_model);
  setSel("#asst-decision", s.decision_model);
  setSel("#asst-collection", s.collection);
  if (s.system_prompt != null && $("#asst-system")) $("#asst-system").value = s.system_prompt;
  if (Array.isArray(s.skills)) _asst.skillsSel = new Set(s.skills);
  if (Array.isArray(s.prompts)) _asst.promptsSel = new Set(s.prompts);
  if (Array.isArray(s.mcp_servers)) _asst.mcpSel = new Set(s.mcp_servers);
  if (Array.isArray(s.plugin_tools)) _asst.pluginSel = new Set(s.plugin_tools);
  if (s.terminal != null && $("#asst-terminal-toggle")) $("#asst-terminal-toggle").checked = !!s.terminal;
  if (s.terminal_target && _asst.cfg) {
    _asst.cfg.terminal_target = s.terminal_target;
    _asstRenderDesktopState(_asst.cfg);
  }
  if (s.bypass_permissions != null && $("#asst-bypass-perms")) $("#asst-bypass-perms").checked = !!s.bypass_permissions;
  if (s.context_compact_percent != null && $("#asst-compact-pct")) {
    $("#asst-compact-pct").value = String(s.context_compact_percent);
  }
  _asstRenderTools();
  _asstLoadCommands();
  _asstUpdateFeatureGates();
  _asstUpdateMemoryUi();
  _asstUpdateContextBudget();
}

let _asstSpEl = null;
function _asstSpClose() {
  if (_asstSpEl) { _asstSpEl.remove(); _asstSpEl = null; }
}
async function _asstFetchSystemPrompt(extra) {
  const r = await api("POST", "/api/assistant/system-prompt", {
    skills: _asstSelectedSkills(),
    mcp_servers: _asstSelectedMcp(),
    plugin_tools: _asstSelectedPluginTools(),
    terminal_enabled: !!$("#asst-terminal-toggle")?.checked,
    collection: $("#asst-collection")?.value || "",
    embedding_model: $("#asst-embed")?.value || "",
    pinned_docs: _asst.pinnedDocs || [],
    system_prompt: extra != null ? extra : ($("#asst-system")?.value || ""),
  });
  return r.prompt || "";
}
// Expandable system-prompt inspector: shows the exact assembled prompt and
// lets the user append their own instructions in a roomier editor.
async function _asstOpenSystemPrompt() {
  _asstSpClose();
  const back = document.createElement("div");
  back.className = "sp-backdrop";
  back.innerHTML = `
    <div class="sp-modal" role="dialog" aria-modal="true" aria-labelledby="sp-title">
      <div class="sp-head" id="sp-title"><i class="fa-solid fa-scroll"></i> Full system prompt</div>
      <p class="hint" style="margin:0 0 8px">Exactly what the model receives. Your extra instructions are appended at the end.</p>
      <pre class="sp-preview" tabindex="0">Loading…</pre>
      <label class="sp-label">Add your own instructions (appended to the prompt)
        <textarea class="sp-extra" rows="5" placeholder="Optional extra instructions…"></textarea>
      </label>
      <div class="sp-actions">
        <button type="button" class="small sp-refresh"><i class="fa-solid fa-rotate"></i> Refresh preview</button>
        <button type="button" class="small sp-close">Close</button>
        <button type="button" class="small sp-save">Save &amp; close</button>
      </div>
    </div>`;
  const preview = back.querySelector(".sp-preview");
  const extra = back.querySelector(".sp-extra");
  extra.value = $("#asst-system")?.value || "";
  const load = async () => {
    preview.textContent = "Loading…";
    try { preview.textContent = await _asstFetchSystemPrompt(extra.value); }
    catch (e) { preview.textContent = "Could not load prompt: " + (e.message || e); }
  };
  back.querySelector(".sp-refresh").addEventListener("click", load);
  back.querySelector(".sp-close").addEventListener("click", _asstSpClose);
  back.querySelector(".sp-save").addEventListener("click", () => {
    const field = $("#asst-system");
    if (field) field.value = extra.value;
    _asstSpClose();
    _asstScheduleSave(true);
    toast("System prompt saved", "ok");
  });
  back.addEventListener("keydown", (e) => { if (e.key === "Escape") _asstSpClose(); });
  document.body.appendChild(back);
  _asstSpEl = back;
  load();
}

function _asstDoSaveSettings(keepalive) {
  // Never write before the saved settings have been fetched/applied: a
  // pagehide flush on an unopened Assistant tab would overwrite the user's
  // model choices with empty selects.
  if (!_asst.settingsReady) return Promise.resolve();
  try {
    return fetch("/api/assistant/settings", {
      method: "POST", keepalive: !!keepalive, credentials: "include",
      headers: _addonsAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        settings: _asstCollectSettings(),
        client_id: _asst.clientId,
      }),
    }).catch(() => {});
  } catch (_) { return Promise.resolve(); }
}

function _asstScheduleSave(immediate) {
  clearTimeout(_asstSaveTimer);
  if (immediate) { _asstDoSaveSettings(false); return; }
  _asstSaveTimer = setTimeout(() => _asstDoSaveSettings(false), 300);
}

function _asstFlushSettings() {
  clearTimeout(_asstSaveTimer);
  return _asstDoSaveSettings(true);
}

function _asstStartSettingsStream() {
  if (_asst.settingsStream || !window.EventSource) return;
  try {
    const es = new EventSource("/api/assistant/settings/stream");
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (!msg) return;
        const mine = msg.client_id && msg.client_id === _asst.clientId;
        if (msg.type === "settings" && msg.settings) {
          if (mine || !_asst.loaded) return;
          _asstApplySettings(msg.settings);
          _asst.settingsReady = true;
          return;
        }
        if (msg.type === "notification" && msg.notification) {
          const n = msg.notification;
          _asstNotifications.unshift(Object.assign({ id: n.id || String(Date.now()) },
            n, { ts: n.ts || Date.now() / 1000 }));
          _asstNotifBadge();
          if ($("#asst-notif-modal")) _asstRenderNotifications();
          toast(String(n.summary || n.name || "Automation update"),
                n.status === "failed" ? "bad" : "ok");
          return;
        }
        if (msg.type === "theme") {
          if (mine) return;
          api("GET", "/api/settings").then((s) => {
            appSettings = s;
            applyServerUiSettings(s);
          }).catch(() => {});
          return;
        }
        if (msg.type === "chats") {
          if (mine || !_asst.loaded) return;
          _asstRefreshChatList();
          if (msg.chat_id && msg.chat_id === _asst.chatId) {
            if (msg.action === "deleted") _asstLoadChats();
            else if (msg.action === "cleared") _asstSelectChat(msg.chat_id);
            else if (msg.action === "saved" &&
                     !_asst.busy && !_asst.streaming) {
              _asstSelectChat(msg.chat_id);
            }
          }
          return;
        }
        if (msg.type === "artifacts") {
          if (_asst.loaded && !$("#asst-side-artifacts")?.hidden) {
            _asstLoadArtifacts();
          }
        }
        if (msg.type === "desktop_harnesses") {
          _asstRefreshHarnessState();
        }
      } catch (_) {}
    };
    _asst.settingsStream = es;
  } catch (_) {}
}

async function _asstLoadSettings() {
  try {
    const r = await api("GET", "/api/assistant/settings");
    _asstApplySettings(r.settings || {});
    _asst.settingsReady = true;
  } catch (_) {}
}

["#asst-chat", "#asst-vision", "#asst-audio", "#asst-embed", "#asst-decision",
 "#asst-collection"].forEach(sel => {
  on(sel, "change", () => {
    _asstScheduleSave(true);
    if (sel === "#asst-chat") _asstUpdateContextBudget();
  });
});
on("#asst-terminal-toggle", "change", () => { _asstUpdateContextSummary(); _asstScheduleSave(true); });
on("#asst-bypass-perms", "change", () => { _asstFlushSettings(); });
on("#asst-compact-pct", "change", () => { _asstScheduleSave(true); _asstUpdateContextBudget(); });
on("#asst-log", "scroll", () => {
  const el = $("#asst-log");
  _asst.followStream = _asstNearBottom(el, 32);
});
on("#asst-system", "input", () => _asstScheduleSave(false));
on("#asst-system-expand", "click", _asstOpenSystemPrompt);
on("#asst-cloud-save", "click", async (e) => {
  const btn = e.currentTarget;
  const inp = $("#asst-cloud-key");
  const key = (inp?.value || "").trim();
  if (!key) { toast("Paste an Ollama Cloud API key first", "warn"); return; }
  btn.disabled = true;
  const hint = $("#asst-cloud-hint");
  if (hint) hint.textContent = "Testing Ollama Cloud…";
  try {
    const r = await api("POST", "/api/assistant/cloud/models",
      { api_key: key });
    if (inp) inp.value = "";
    _asst.cfg = await api("GET", "/api/assistant/config");
    _asstRenderConfig();
    if (hint) {
      hint.textContent = `Key saved — ${r.models.length} cloud model(s). Grant them in Access.`;
    }
    toast(`Ollama Cloud ready (${r.models.length} models)`, "ok");
  } catch (err) {
    if (hint) hint.textContent = "Ollama Cloud: " + err.message;
    toast(err.message, "bad");
  }
  btn.disabled = false;
});
on("#asst-cloud-clear", "click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    await api("DELETE", "/api/assistant/cloud/models");
    _asst.cfg = await api("GET", "/api/assistant/config");
    _asstRenderConfig();
    toast("Ollama Cloud key cleared", "warn");
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false;
});
window.matchMedia("(max-width:720px)").addEventListener?.("change", (e) => {
  if (e.matches) _asstSetSideCollapsed(true);
  _asstSyncMobileChrome();
});
window.addEventListener("popstate", () => {
  if (window.matchMedia("(max-width:720px)").matches &&
      !$("#asst-wrap")?.classList.contains("side-collapsed")) {
    _asstSetSideCollapsed(true, true);
  }
});
on("#asst-drawer-scrim", "click", () => _asstSetSideCollapsed(true));

// Android-style edge swipe: open from the left edge, swipe the drawer left to
// close. Taps/scrim and the system Back button (popstate) also close it.
(function () {
  let sx = 0, sy = 0, active = false;
  document.addEventListener("touchstart", (e) => {
    if (!window.matchMedia("(max-width:720px)").matches) return;
    const t = e.touches && e.touches[0];
    if (!t || !e.target.closest || !e.target.closest("#asst-shell")) return;
    sx = t.clientX; sy = t.clientY; active = true;
  }, { passive: true });
  document.addEventListener("touchend", (e) => {
    if (!active) return;
    active = false;
    const t = e.changedTouches && e.changedTouches[0];
    if (!t) return;
    const dx = t.clientX - sx, dy = Math.abs(t.clientY - sy);
    if (dy > 48) return;
    const wrap = $("#asst-wrap");
    if (!wrap) return;
    const closed = wrap.classList.contains("side-collapsed");
    if (closed && sx <= 26 && dx >= 48) _asstSetSideCollapsed(false);
    else if (!closed && dx <= -48) _asstSetSideCollapsed(true);
  }, { passive: true });
})();
window.addEventListener("pagehide", _asstFlushSettings);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") _asstFlushSettings();
});
// Theme sync must work even when the Assistant tab has not been opened yet.
setTimeout(_asstStartSettingsStream, 1200);
