/* Kanban board modal — see docs/kanban-board.md.
 * Self-contained: uses the farm's existing api()/toast() when present, and
 * falls back to fetch. Injects a Board button into the Harness header.
 */
(function () {
  if (window.__lrfBoard) return;
  window.__lrfBoard = true;

  var S = {
    open: false, chatId: "", cards: [], activity: [], models: [], settings: {},
    selected: "", busy: false, timer: null, seq: 0, root: null, err: "", detail: false
  };

  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function curChat() {
    try { return (typeof _asst !== "undefined" && _asst && _asst.chatId) || ""; }
    catch (e) { return ""; }
  }
  function call(method, path, body) {
    if (typeof api === "function") return api(method, path, body);
    var opt = { method: method, headers: { "Content-Type": "application/json" },
      credentials: "same-origin" };
    if (body !== undefined) opt.body = JSON.stringify(body);
    return fetch(path, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error((j && j.detail && (j.detail.message || j.detail)) || r.statusText);
        return j;
      });
    });
  }
  function msg(t, kind) {
    if (typeof toast === "function") { try { toast(t, kind || "ok"); return; } catch (e) {} }
    console.log("[board]", t);
  }

  var COLS = [
    ["backlog", "Backlog"], ["ready", "Ready"], ["in_progress", "In progress"],
    ["review", "Review"], ["done", "Done"], ["blocked", "Blocked"]
  ];
  function colLabel(s) {
    for (var i = 0; i < COLS.length; i++) if (COLS[i][0] === s) return COLS[i][1];
    return s || "—";
  }
  function prio(p) { return ["·", "•", "▲", "‼"][Math.max(0, Math.min(3, p | 0))] || "·"; }
  function ago(ts) {
    if (!ts) return "";
    var d = Math.max(0, (Date.now() / 1000) - ts);
    if (d < 60) return Math.round(d) + "s";
    if (d < 3600) return Math.round(d / 60) + "m";
    if (d < 86400) return Math.round(d / 3600) + "h";
    return Math.round(d / 86400) + "d";
  }
  function cardModel(c) { return c.assignee_model || S.settings.chat_model || ""; }

  function build() {
    if (S.root) return S.root;
    var host = document.getElementById("asst-main") ||
      document.querySelector(".asst-main") || document.body;
    var m = document.createElement("section");
    m.id = "kb-panel";
    m.className = "kb-panel hidden";
    m.setAttribute("role", "region");
    m.setAttribute("aria-label", "Kanban board");
    m.innerHTML =
      '<div class="kb-panel-head"><h3><i class="fa-solid fa-table-columns"></i> Board</h3>' +
      '<div class="kb-head-actions">' +
      '<div class="kb-toggle" role="radiogroup" aria-label="Automatic dispatch">' +
      '<button type="button" data-kb-auto="0" role="radio" aria-checked="true">Manual</button>' +
      '<button type="button" data-kb-auto="1" role="radio" aria-checked="false">Auto</button>' +
      '</div>' +
      '<button type="button" class="small" data-kb-act="activity"><i class="fa-solid fa-list"></i> Activity</button>' +
      '<button type="button" class="small" data-kb-act="contract"><i class="fa-solid fa-file-contract"></i> Contract</button>' +
      '<button type="button" class="small" data-kb-act="refresh"><i class="fa-solid fa-rotate"></i></button>' +
      '<button type="button" class="small" data-kb-close aria-label="Back to chat">Close</button>' +
      '</div></div>' +
      '<div id="kb-body" class="kb-body"></div>' +
      '<div id="kb-detail" class="kb-detail" hidden></div>' +
      '<div class="kb-footer"><span id="kb-status" class="hint"></span>' +
      '<span class="kb-note">Cards and contracts are created by the Harness — ask it to plan work.</span>' +
      '<span class="kb-spacer"></span>' +
      '<label class="hint kb-legend"><span class="kb-dot active"></span>active ' +
      '<span class="kb-dot blocked"></span>blocked <span class="kb-dot review"></span>review</label></div>';
    host.appendChild(m);
    S.root = m;
    m.addEventListener("click", onClick);
    return m;
  }

  function injectAgentsSwitch() {
    var pane = document.getElementById("asst-side-agents");
    if (!pane || document.getElementById("kb-agents-switch")) return;
    var sw = document.createElement("div");
    sw.id = "kb-agents-switch";
    sw.className = "kb-agents-switch";
    sw.setAttribute("role", "tablist");
    sw.setAttribute("aria-label", "Agents and Board");
    sw.innerHTML = '<button type="button" data-kb-view="agents" class="active" role="tab" aria-selected="true">Agents</button>' +
      '<button type="button" data-kb-view="board" role="tab" aria-selected="false">Board</button>';
    pane.insertBefore(sw, pane.firstChild);
    sw.addEventListener("click", function (e) {
      var b = e.target.closest("[data-kb-view]");
      if (!b) return;
      if (b.getAttribute("data-kb-view") === "board") open();
      else close();
    });
  }

  function setAutoControl(on) {
    var box = document.getElementById("kb-panel");
    if (!box) return;
    box.querySelectorAll("[data-kb-auto]").forEach(function (b) {
      var isOn = b.getAttribute("data-kb-auto") === "1";
      var active = isOn === !!on;
      b.classList.toggle("active", active);
      b.setAttribute("aria-checked", active ? "true" : "false");
    });
  }

  function setAuto(want) {
    want = !!want;
    if (S.busy || want === !!S.settings.auto_dispatch) return;
    S.settings.auto_dispatch = want;
    setAutoControl(want);
    setStatus(want ? "auto-dispatch on" : "auto-dispatch off");
    call("POST", "/api/assistant/board/settings",
      { auto_dispatch: want })
      .then(function (d) {
        if (d && d.settings) S.settings = d.settings;
        setAutoControl(!!S.settings.auto_dispatch);
        return load(false);
      })
      .catch(function (e) {
        S.settings.auto_dispatch = !want;
        setAutoControl(!want);
        setStatus("could not save auto setting");
        msg(e.message || e, "bad");
      });
  }

  function setAgentsView(view) {
    var sw = document.getElementById("kb-agents-switch");
    if (!sw) return;
    sw.querySelectorAll("[data-kb-view]").forEach(function (b) {
      var on = b.getAttribute("data-kb-view") === view;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  function open() {
    build();
    S.chatId = "";
    S.open = true;
    S.root.classList.remove("hidden");
    setAgentsView("board");
    load(true);
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      if (S.open) load(false);
    }, 2500);
  }
  function close() {
    S.open = false;
    if (S.root) S.root.classList.add("hidden");
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
    setAgentsView("agents");
  }

  function load(showSpinner) {
    var seq = ++S.seq;
    if (showSpinner) setStatus("loading…");
    return call("GET", "/api/assistant/board").then(function (d) {
      if (seq !== S.seq) return;
      S.cards = (d && d.cards) || [];
      S.activity = (d && d.activity) || [];
      S.settings = (d && d.settings) || {};
      setAutoControl(!!S.settings.auto_dispatch);
      S.err = "";
      render();
    }).catch(function (e) {
      if (seq !== S.seq) return;
      S.err = e.message || String(e);
      render();
    });
  }

  function setStatus(t) {
    var el = document.getElementById("kb-status");
    if (el) el.textContent = t || "";
  }

  function render() {
    var body = document.getElementById("kb-body");
    if (!body) return;
    if (S.err) {
      body.innerHTML = '<div class="kb-error">' + esc(S.err) + "</div>";
      return;
    }
    var by = { backlog: [], ready: [], in_progress: [], review: [], done: [], blocked: [] };
    var extra = {};
    S.cards.forEach(function (c) {
      var s = c.status || "backlog";
      if (by[s]) by[s].push(c); else (extra[s] = extra[s] || []).push(c);
    });
    var html = '<div class="kb-columns">';
    COLS.forEach(function (col) {
      html += column(col[0], col[1], by[col[0]]);
    });
    Object.keys(extra).forEach(function (s) { html += column(s, s, extra[s]); });
    html += "</div>";
    body.innerHTML = html;
    if (S.detail) renderDetail();
    setStatus(S.cards.length + " card(s) · owner board");
  }

  function column(status, label, cards) {
    var h = '<section class="kb-col" data-kb-col="' + esc(status) + '">' +
      '<div class="kb-col-head"><span>' + esc(label) + '</span><b>' + cards.length + '</b></div>' +
      '<div class="kb-col-cards">';
    if (!cards.length) h += '<div class="kb-empty">—</div>';
    cards.forEach(function (c) { h += card(c); });
    return h + "</div></section>";
  }

  function card(c) {
    var cls = "kb-card kb-" + (c.status || "backlog");
    var active = c.status === "in_progress" && c.heartbeat_at &&
      (Date.now() / 1000 - c.heartbeat_at) < 180;
    if (active) cls += " kb-glow";
    if (c.parent_id) cls += " kb-sub";
    var deps = (c.depends_on || []).length;
    var kids = S.cards.filter(function (x) { return x.parent_id === c.id; });
    var m = cardModel(c);
    return '<article class="' + cls + '" data-card-id="' + esc(c.id) + '">' +
      '<div class="kb-card-top"><span class="kb-prio p' + (c.priority | 0) + '" title="priority">' + prio(c.priority) + "</span>" +
      '<span class="kb-title">' + esc(c.title || "(untitled)") + "</span>" +
      (kids.length ? '<span class="kb-badge">epic ' + kids.length + "</span>" : "") +
      (c.parent_id ? '<span class="kb-badge sub">sub</span>' : "") + "</div>" +
      '<div class="kb-meta"><span class="kb-model">' + esc(m || "no model") + "</span>" +
      (c.assignee_agent_id ? '<span class="kb-agent">● agent</span>' : "") +
      (deps ? '<span class="kb-deps">⛓ ' + deps + "</span>" : "") +
      (c.attempts ? '<span class="kb-attempts">try ' + c.attempts + "/" + (c.max_attempts || 3) + "</span>" : "") +
      '<span class="kb-age">' + esc(ago(c.updated_at)) + "</span></div>" +
      (c.error ? '<div class="kb-err">' + esc(String(c.error).slice(0, 160)) + "</div>" : "") +
      '<div class="kb-actions">' +
      (c.status !== "done" && c.status !== "cancelled" ?
        '<button type="button" class="small" data-kb-act="dispatch" data-id="' + esc(c.id) + '">Dispatch</button>' : "") +
      '<button type="button" class="small" data-kb-act="move" data-id="' + esc(c.id) + '">Move</button>' +
      '<button type="button" class="small" data-kb-act="model" data-id="' + esc(c.id) + '">Model</button>' +
      (c.status === "blocked" || c.status === "review" ?
        '<button type="button" class="small" data-kb-act="retry" data-id="' + esc(c.id) + '">Retry</button>' : "") +
      (c.status === "review" ?
        '<button type="button" class="small" data-kb-act="land" data-id="' + esc(c.id) + '">Land</button>' : "") +
      '<button type="button" class="small" data-kb-act="decompose" data-id="' + esc(c.id) + '">Split</button>' +
      '<button type="button" class="small" data-kb-act="detail" data-id="' + esc(c.id) + '">Details</button>' +
      '<button type="button" class="small danger" data-kb-act="delete" data-id="' + esc(c.id) + '">Delete</button>' +
      "</div></article>";
  }

  function renderDetail() {
    var el = document.getElementById("kb-detail");
    if (!el) return;
    var id = S.selected;
    var c = null;
    for (var i = 0; i < S.cards.length; i++) if (S.cards[i].id === id) c = S.cards[i];
    if (!c) { el.hidden = true; return; }
    var ev = (c.evidence && typeof c.evidence === "object") ? c.evidence : {};
    var kids = S.cards.filter(function (x) { return x.parent_id === c.id; });
    var acts = S.activity.filter(function (a) { return !a.card_id || a.card_id === c.id; }).slice(-12).reverse();
    el.hidden = false;
    el.innerHTML = '<div class="kb-detail-head"><b>' + esc(c.title) + '</b>' +
      '<button type="button" class="small" data-kb-act="detail-close">Close</button></div>' +
      '<div class="kb-detail-grid"><div><h4>Card</h4><p class="hint">' + esc(c.body || "(no description)") + "</p>" +
      '<p class="hint">status ' + esc(c.status) + " · model " + esc(cardModel(c) || "—") +
      (c.error ? ' · error ' + esc(String(c.error).slice(0, 300)) : "") + "</p></div>" +
      '<div><h4>Evidence</h4><p class="hint">' + esc(ev.summary || "(none)") + "</p>" +
      (kids.length ? "<h4>Subtasks</h4><ul>" + kids.map(function (k) {
        return "<li>" + esc(k.title) + " — " + esc(k.status) + "</li>";
      }).join("") + "</ul>" : "") + "</div></div>" +
      '<h4>Activity</h4><ul class="kb-act-list">' + acts.map(function (a) {
        return "<li><span class='hint'>" + esc(ago(a.ts)) + "</span> " +
          esc(a.actor_type || "system") + " · " + esc(a.action) + "</li>";
      }).join("") + "</ul>";
  }

  function onClick(e) {
    var t = e.target;
    if (t.closest("[data-kb-close]")) { close(); return; }
    var auto = t.closest("[data-kb-auto]");
    if (auto) {
      setAuto(auto.getAttribute("data-kb-auto") === "1");
      return;
    }
    var act = t.closest("[data-kb-act]");
    if (!act) return;
    var a = act.getAttribute("data-kb-act");
    var id = act.getAttribute("data-id") || "";
    if (a === "refresh") load(true);
    else if (a === "contract") showContract();
    else if (a === "activity") showActivity();
    else if (a === "land") act("POST", "/api/assistant/board/cards/" + id + "/land");
    else if (a === "detail") { S.selected = id; S.detail = true; renderDetail(); }
    else if (a === "detail-close") { S.detail = false; document.getElementById("kb-detail").hidden = true; }
    else if (a === "delete") {
      if (!confirm("Delete this card and its subtasks?")) return;
      act("DELETE", "/api/assistant/board/cards/" + id);
    } else if (a === "retry") act("POST", "/api/assistant/board/cards/" + id + "/retry");
    else if (a === "dispatch") {
      var c = find(id);
      var model = prompt("Model (blank = inherit):", c ? cardModel(c) : "");
      if (model === null) return;
      act("POST", "/api/assistant/board/cards/" + id + "/dispatch", { model: model || "" });
    } else if (a === "decompose") {
      if (!confirm("Split this card into smaller subtasks?")) return;
      act("POST", "/api/assistant/board/cards/" + id + "/decompose", { mode: "parallel" });
    } else if (a === "model") pickModel(id);
    else if (a === "move") moveCard(id);
  }

  function find(id) {
    for (var i = 0; i < S.cards.length; i++) if (S.cards[i].id === id) return S.cards[i];
    return null;
  }

  function act(method, path, body) {
    if (S.busy) return;
    S.busy = true;
    setStatus("working…");
    call(method, path, body).then(function () {
      S.busy = false;
      return load(false);
    }).catch(function (e) {
      S.busy = false;
      msg(e.message || String(e), "bad");
      setStatus("error");
    });
  }

  function pickModel(id) {
    var c = find(id);
    call("GET", "/api/assistant/board/models").then(function (d) {
      var models = (d && d.models) || [];
      if (!models.length) { msg("No models with spare sub-agent slots", "warn"); return; }
      var lines = models.map(function (m, i) {
        return (i + 1) + ") " + m.id + "  (spare " + m.spare + "/" + m.capacity + ")";
      });
      var pick = prompt("Assign model:\n" + lines.join("\n"), c ? cardModel(c) : "");
      if (pick === null) return;
      var chosen = pick.trim();
      var byNum = parseInt(chosen, 10);
      if (byNum >= 1 && byNum <= models.length) chosen = models[byNum - 1].id;
      act("PATCH", "/api/assistant/board/cards/" + id, { model: chosen });
    });
  }

  function moveCard(id) {
    var c = find(id);
    var order = COLS.map(function (x) { return x[0]; });
    var list = order.map(function (s, i) { return (i + 1) + ") " + colLabel(s); }).join("\n");
    var pick = prompt("Move card to:\n" + list, String(order.indexOf(c && c.status) + 1));
    if (pick === null) return;
    var n = parseInt(pick, 10);
    if (n < 1 || n > order.length) return;
    act("PATCH", "/api/assistant/board/cards/" + id, { status: order[n - 1] });
  }

  function showActivity() {
    var el = document.getElementById("kb-detail");
    if (!el) return;
    call("GET", "/api/assistant/board/activity?limit=100")
      .then(function (d) {
        var acts = (d && d.activity) || [];
        el.hidden = false;
        el.innerHTML = '<div class="kb-detail-head"><b>Activity</b>' +
          '<button type="button" class="small" data-kb-act="detail-close">Close</button></div>' +
          '<ul class="kb-act-list">' + acts.slice().reverse().map(function (a) {
            return "<li><span class='hint'>" + esc(ago(a.ts)) + "</span> " +
              esc(a.actor_type || "system") + " · " + esc(a.action) +
              (a.card_id ? " · " + esc(String(a.card_id).slice(0, 8)) : "") + "</li>";
          }).join("") + "</ul>";
      }).catch(function (e) { msg(e.message || e, "bad"); });
  }

  function showContract() {
    var el = document.getElementById("kb-detail");
    if (!el) return;
    call("GET", "/api/assistant/board/contract")
      .then(function (d) {
        el.hidden = false;
        el.innerHTML = '<div class="kb-detail-head"><b>Shared contract</b>' +
          '<span class="hint">version ' + ((d && d.version) || 0) + ' · authored by the Harness</span>' +
          '<button type="button" class="small" data-kb-act="detail-close">Close</button></div>' +
          '<pre class="kb-contract">' + esc((d && d.text) ||
            "(none yet — ask the Harness to plan the work)") + "</pre>";
      }).catch(function (e) { msg(e.message || e, "bad"); });
  }

  document.addEventListener("click", function (e) {
    if (!S.open || !e.target || !e.target.closest) return;
    // Starting a brand-new chat reveals the chat; the board itself is global
    // and keeps its cards across chats.
    if (e.target.closest("#asst-chat-new, [data-empty-action=\"new-chat\"], [data-asst-new]")) {
      close();
    }
  }, true);

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && S.open) close();
  });
  window.__lrfBoardOpen = open;
  window.__lrfBoardClose = close;

  function boot() {
    injectAgentsSwitch();
    // The Agents pane can render after app.js loads; retry briefly.
    var tries = 0;
    var t = setInterval(function () {
      injectAgentsSwitch();
      if (document.getElementById("kb-agents-switch") || ++tries > 60) clearInterval(t);
    }, 500);
    if (location.hash === "#board") open();
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else boot();
})();
