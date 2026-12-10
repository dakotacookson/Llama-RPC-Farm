/* Kanban board modal — see docs/kanban-board.md.
 * Self-contained: uses the farm's existing api()/toast() when present, and
 * falls back to fetch. Injects a Board button into the Harness header.
 */
(function () {
  if (window.__lrfBoard) return;
  window.__lrfBoard = true;

  var S = {
    open: false, chatId: "", cards: [], activity: [], models: [], settings: {},
    boards: [], boardId: "", boardsLoaded: false,
    selected: "", busy: false, timer: null, selectMode: false, sel: {},
    boardSelectMode: false, boardSel: {},
    seq: 0, root: null, err: "", detail: false, renaming: "",
    loading: false, confirmCb: null, suppressCardClick: false,
    detailInfo: { comments: [], attachments: [] }, detailLoading: false
  };
  function savedBoard() {
    try { return localStorage.getItem("lrf-board-id") || ""; }
    catch (e) { return ""; }
  }
  function saveBoard(id) {
    try {
      if (id) localStorage.setItem("lrf-board-id", id);
      else localStorage.removeItem("lrf-board-id");
    } catch (e) {}
  }
  function boardName(id) {
    for (var i = 0; i < S.boards.length; i++) {
      if (S.boards[i].id === id) return S.boards[i].name;
    }
    return "No board";
  }
  function qs(extra) {
    var q = "?board_id=" + encodeURIComponent(S.boardId || "");
    return q + (extra ? "&" + extra : "");
  }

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
    var p;
    if (typeof api === "function") {
      p = api(method, path, body);
    } else {
      var opt = { method: method, headers: { "Content-Type": "application/json" },
        credentials: "same-origin" };
      if (body !== undefined) opt.body = JSON.stringify(body);
      p = fetch(path, opt).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) throw new Error((j && j.detail && (j.detail.message || j.detail)) || r.statusText);
          return j;
        });
      });
    }
    return new Promise(function (resolve, reject) {
      var done = false;
      var t = setTimeout(function () {
        if (done) return;
        done = true;
        reject(new Error("board request timed out"));
      }, 8000);
      Promise.resolve(p).then(function (v) {
        if (done) return;
        done = true;
        clearTimeout(t);
        resolve(v);
      }, function (e) {
        if (done) return;
        done = true;
        clearTimeout(t);
        reject(e);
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
  function loadMeta() {
    return call("GET", "/api/assistant/board/meta").then(function (r) {
      var cs = (r && r.columns) || [];
      if (cs.length) {
        COLS = cs.map(function (c) { return [c.id, c.label || c.id]; });
        if (S.open) render();
      }
    }).catch(function () {});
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
      document.querySelector(".asst-main") ||
      document.getElementById("asst-shell") ||
      document.querySelector(".asst-shell") || document.body;
    var m = document.createElement("section");
    m.id = "kb-panel";
    m.className = "kb-panel hidden";
    m.setAttribute("role", "region");
    m.setAttribute("aria-label", "Kanban board");
    m.innerHTML =
      '<div class="kb-panel-head"><button type="button" class="small kb-board-btn" data-kb-act="boards" title="Switch or manage boards"><i class="fa-solid fa-table-columns"></i> <span id="kb-board-name">Board</span> <i class="fa-solid fa-chevron-down"></i></button>' +
      '<div class="kb-head-actions">' +
      '<button type="button" class="small kb-auto-btn" data-kb-auto-toggle aria-pressed="false" title="Automatic dispatch">Auto: Off</button>' +
      '<button type="button" class="small" data-kb-act="select-toggle" title="Select multiple cards"><i class="fa-solid fa-square-check"></i> Select</button>' +
      '<button type="button" class="small" data-kb-act="select-all" title="Select all cards on this board"><i class="fa-solid fa-list-check"></i> All</button>' +
      '<button type="button" class="small" data-kb-act="activity"><i class="fa-solid fa-list"></i> Activity</button>' +
      '<button type="button" class="small" data-kb-act="contract"><i class="fa-solid fa-file-contract"></i> Contract</button>' +
      '<button type="button" class="small" data-kb-act="refresh"><i class="fa-solid fa-rotate"></i></button>' +
      '<button type="button" class="small" data-kb-close aria-label="Hide board and return to chat"><i class="fa-solid fa-arrow-left"></i> Back</button>' +
      '</div></div>' +
      '<div id="kb-board-menu" class="kb-board-menu hidden" role="menu" aria-label="Boards"></div>' +
      '<div id="kb-body" class="kb-body"></div>' +
      '<div id="kb-modal" class="kb-modal hidden" role="dialog" aria-modal="true">' +
      '<div class="kb-modal-backdrop" data-kb-modal-close></div>' +
      '<div class="kb-modal-dialog"><div id="kb-modal-content"></div></div>' +
      '</div>' +
      '<div class="kb-footer"><span id="kb-bulk" class="kb-bulk" hidden><span id="kb-sel-count" class="hint"></span><button type="button" class="small danger" data-kb-act="delete-selected" disabled><i class="fa-solid fa-trash"></i> Delete selected</button></span>' +
      '<span id="kb-status" class="hint"></span>' +
      '<span class="kb-note">Cards and contracts are created by the Harness — ask it to plan work.</span>' +
      '<span class="kb-spacer"></span>' +
      '<label class="hint kb-legend"><span class="kb-dot active"></span>active ' +
      '<span class="kb-dot blocked"></span>blocked <span class="kb-dot review"></span>review</label></div>';
    host.appendChild(m);
    S.root = m;
    m.addEventListener("click", onClick);
    m.addEventListener("dragstart", onDragStart);
    m.addEventListener("dragover", onDragOver);
    m.addEventListener("dragleave", onDragLeave);
    m.addEventListener("drop", onDrop);
    m.addEventListener("dragend", onDragEnd);
    m.addEventListener("change", onChange);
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
    var b = document.querySelector("[data-kb-auto-toggle]");
    if (!b) return;
    b.classList.toggle("active", !!on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
    b.textContent = on ? "Auto: On" : "Auto: Off";
  }

  function setAuto(want) {
    want = !!want;
    if (!S.boardId) { showBoards(); return; }
    if (S.busy || want === !!S.settings.auto_dispatch) return;
    S.settings.auto_dispatch = want;
    setAutoControl(want);
    setStatus(want ? "auto-dispatch on" : "auto-dispatch off");
    call("POST", "/api/assistant/board/settings",
      { board_id: S.boardId, auto_dispatch: want })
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
    S.boardId = savedBoard();
    S.open = true;
    S.root.classList.remove("hidden");
    document.getElementById("asst-shell")?.classList.add("kb-open");
    setAgentsView("board");
    loadMeta();
    load(true);
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      if (S.open && !S.loading) load(false);
    }, 2500);
  }
  function close() {
    S.open = false;
    if (S.root) S.root.classList.add("hidden");
    document.getElementById("asst-shell")?.classList.remove("kb-open");
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
    setAgentsView("agents");
  }

  function load(showSpinner) {
    var seq = ++S.seq;
    S.loading = true;
    if (showSpinner) setStatus("loading…");
    return call("GET", "/api/assistant/board/boards").then(function (b) {
      if (seq !== S.seq) return;
      S.boards = (b && b.boards) || [];
      S.boardsLoaded = true;
      if (!S.boards.length) {
        S.boardId = "";
        S.cards = [];
        S.activity = [];
        S.settings = {};
        saveBoard("");
        setAutoControl(false);
        S.err = "";
        var noLabel = document.getElementById("kb-board-name");
        if (noLabel) noLabel.textContent = "No board";
        var noMenu = document.getElementById("kb-board-menu");
        if (noMenu && !noMenu.classList.contains("hidden")) showBoards();
        render();
        return;
      }
      var known = S.boards.some(function (x) { return x.id === S.boardId; });
      if (!S.boardId || !known) {
        S.boardId = (b && b.current) || S.boards[0].id || "";
      }
      saveBoard(S.boardId);
      var bm = document.getElementById("kb-board-menu");
      if (bm && !bm.classList.contains("hidden") &&
          !bm.querySelector(".kb-bm-row") && S.boards.length) {
        showBoards();
      }
      if (S.boardId && b && b.current && b.current !== S.boardId) {
        call("POST", "/api/assistant/board/boards/" +
          encodeURIComponent(S.boardId) + "/select").catch(function () {});
      }
      var label = document.getElementById("kb-board-name");
      if (label) label.textContent = boardName(S.boardId);
      return call("GET", "/api/assistant/board" + qs("activity=50"));
    }).then(function (d) {
      if (!d || seq !== S.seq) return;
      S.cards = (d && d.cards) || [];
      S.activity = (d && d.activity) || [];
      S.settings = (d && d.settings) || {};
      setAutoControl(!!S.settings.auto_dispatch);
      S.err = "";
      render();
    }).catch(function (e) {
      if (seq !== S.seq) return;
      S.err = e.message || String(e);
      if (S.cards.length) {
        setStatus("connection lost — retrying…");
      } else {
        render();
      }
    }).then(function () {
      if (seq === S.seq) S.loading = false;
    });
  }

  function setStatus(t) {
    var el = document.getElementById("kb-status");
    if (el) el.textContent = t || "";
  }

  function render() {
    var body = document.getElementById("kb-body");
    if (!body) return;
    updateBulk();
    if (!S.boards.length || !S.boardId) {
      body.innerHTML = '<div class="kb-empty-state">' +
        '<i class="fa-solid fa-table-columns"></i>' +
        '<h4>No board yet</h4>' +
        '<p>Create a board to start planning work. Cards and contracts are ' +
        'still created only by the Harness.</p>' +
        '<button type="button" class="small" data-kb-act="boards">' +
        '<i class="fa-solid fa-plus"></i> Create board</button></div>';
      setStatus("no board");
      return;
    }
    if (S.err) {
      body.innerHTML = '<div class="kb-error">' + esc(S.err) + "</div>";
      return;
    }
    var live = {};
    S.cards.forEach(function (c) { live[c.id] = 1; });
    Object.keys(S.sel).forEach(function (id) { if (!live[id]) delete S.sel[id]; });
    var by = {};
    COLS.forEach(function (col) { by[col[0]] = []; });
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
    updateBulk();
    var modal = document.getElementById("kb-modal");
    if (S.detail && modal && !modal.classList.contains("hidden")) renderDetail();
    setStatus(S.cards.length + " card(s) · " + boardName(S.boardId));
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
    if (S.selectMode) cls += " kb-selectable";
    if (S.sel[c.id]) cls += " selected";
    var deps = (c.depends_on || []).length;
    var kids = S.cards.filter(function (x) { return x.parent_id === c.id; });
    var m = cardModel(c);
    return '<article class="' + cls + '" draggable="' + (S.selectMode ? "false" : "true") + '" data-card-id="' + esc(c.id) + '" title="Click to open · hold and drag to move">' +
      (S.selectMode ? '<span class="kb-selbox" aria-hidden="true">' + (S.sel[c.id] ? "✓" : "") + '</span>' : '') +
      '<div class="kb-card-top"><span class="kb-prio p' + (c.priority | 0) + '" title="priority">' + prio(c.priority) + "</span>" +
      '<span class="kb-title">' + esc(c.title || "(untitled)") + "</span>" +
      (kids.length ? '<span class="kb-badge">epic ' + kids.length + "</span>" : "") +
      (c.parent_id ? '<span class="kb-badge sub">sub</span>' : "") + "</div>" +
      '<div class="kb-meta"><span class="kb-model">' + esc(m || "no model") + "</span>" +
      (c.agent_profile ? '<span class="kb-role">' + esc(c.agent_profile) + "</span>" : "") +
      (c.review_state ? '<span class="kb-badge review ' + esc(c.review_state) + '">review ' + esc(c.review_state) + "</span>" : "") +
      (c.assignee_agent_id ? '<span class="kb-agent">● agent</span>' : "") +
      (deps ? '<span class="kb-deps">⛓ ' + deps + "</span>" : "") +
      (c.attempts ? '<span class="kb-attempts">try ' + c.attempts + "/" + (c.max_attempts || 3) + "</span>" : "") +
      '<span class="kb-age">' + esc(ago(c.updated_at)) + "</span></div>" +
      (c.error ? '<div class="kb-err">' + esc(String(c.error).slice(0, 160)) + "</div>" : "") +
      '<div class="kb-actions">' +
      '<button type="button" class="small danger kb-card-delete" data-kb-act="delete" data-id="' + esc(c.id) + '">Delete</button>' +
      "</div></article>";
  }

  function openModal(html) {
    var box = document.getElementById("kb-modal");
    var content = document.getElementById("kb-modal-content");
    if (!box || !content) return;
    content.innerHTML = html;
    box.classList.remove("hidden");
  }

  function closeModal() {
    var box = document.getElementById("kb-modal");
    if (box) box.classList.add("hidden");
    S.detail = false;
    S.confirmCb = null;
  }

  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
    return (n / 1073741824).toFixed(1) + " GB";
  }

  function boardAuthHeaders() {
    try {
      if (typeof _addonsAuthHeaders === "function") return _addonsAuthHeaders();
    } catch (_) {}
    var h = {};
    try {
      var k = localStorage.getItem("farm-access-key");
      if (k) h.Authorization = "Bearer " + k;
    } catch (_) {}
    return h;
  }

  function openDetail(id) {
    S.selected = id;
    S.detail = true;
    S.detailInfo = { comments: [], attachments: [] };
    S.detailLoading = true;
    renderDetail();
    call("GET", "/api/assistant/board/cards/" + encodeURIComponent(id))
      .then(function (d) {
        if (!d || S.selected !== id) return;
        if (d.card) {
          for (var i = 0; i < S.cards.length; i++) {
            if (S.cards[i].id === id) S.cards[i] = d.card;
          }
        }
        S.detailInfo = {
          comments: (d && d.comments) || [],
          attachments: (d && d.attachments) || [],
        };
        S.detailLoading = false;
        renderDetail();
      })
      .catch(function (e) {
        S.detailLoading = false;
        S.detailInfo = { comments: [], attachments: [], error: e.message || String(e) };
        renderDetail();
      });
  }

  function renderDetail() {
    var c = find(S.selected);
    if (!c) { closeModal(); return; }
    var ev = (c.evidence && typeof c.evidence === "object") ? c.evidence : {};
    var kids = S.cards.filter(function (x) { return x.parent_id === c.id; });
    var acts = S.activity.filter(function (a) {
      return !a.card_id || a.card_id === c.id;
    }).slice(-12).reverse();
    var info = S.detailInfo || {};
    var comments = info.comments || [];
    var attachments = info.attachments || [];
    var loading = S.detailLoading ? '<p class="hint">Loading comments and attachments…</p>' : "";
    var wsType = c.workspace_type || "scratch";
    var wsPath = c.workspace_path || "";
    var commentRows = comments.map(function (m) {
      return '<div class="kb-comment"><div class="kb-comment-meta">' +
        esc(m.author_name || m.author_id || m.author_type || "user") + " · " +
        esc(ago(m.created_at)) + '</div><div class="kb-comment-body">' +
        esc(m.body || "") + "</div></div>";
    }).join("") || '<p class="hint">No comments yet.</p>';
    var attachRows = attachments.map(function (a) {
      return '<div class="kb-attach-row"><span class="kb-attach-name">' +
        esc(a.filename || "attachment") + '</span><span class="hint">' +
        esc(fmtBytes(a.size)) + "</span>" +
        '<button type="button" class="small" data-kb-act="attach-download" data-id="' +
        esc(a.id) + '">Download</button>' +
        '<button type="button" class="small danger" data-kb-act="attach-delete" data-id="' +
        esc(a.id) + '">Delete</button></div>';
    }).join("") || '<p class="hint">No attachments yet.</p>';
    var reviewHtml = "";
    if (c.review_state || c.review_verdict || c.review_text || c.diff_text) {
      reviewHtml = "<h4>Review</h4>" +
        '<p class="hint">state ' + esc(c.review_state || "—") +
        (c.review_verdict ? " · verdict " + esc(c.review_verdict) : "") +
        (c.reviewer_agent ? " · agent " + esc(String(c.reviewer_agent).slice(0, 8)) : "") +
        "</p>" +
        (c.review_text ? '<pre class="kb-review-text">' + esc(c.review_text) + "</pre>" : "") +
        (c.diff_text ? '<details class="kb-diff"><summary>Diff</summary><pre>' +
          esc(c.diff_text) + "</pre></details>" : "");
    }
    openModal(
      '<div class="kb-modal-head"><h3>' + esc(c.title || "(untitled)") + "</h3>" +
      '<button type="button" class="small" data-kb-modal-close>Close</button></div>' +
      '<div class="kb-detail-grid"><div><h4>Card</h4>' +
      '<p class="hint">' + esc(c.body || "(no description)") + "</p>" +
      '<p class="hint">status ' + esc(c.status) + " · model " +
      esc(cardModel(c) || "—") +
      (c.agent_profile ? " · role " + esc(c.agent_profile) : "") +
      " · priority " + esc(String(c.priority)) +
      " · tries " + esc(c.attempts + "/" + Math.max(c.max_attempts || 3, c.attempts)) +
      (c.assignee_agent_id ? " · agent " + esc(String(c.assignee_agent_id).slice(0, 8)) : "") +
      (c.error ? " · error " + esc(String(c.error).slice(0, 300)) : "") + "</p></div>" +
      '<div><h4>Evidence</h4><p class="hint">' + esc(ev.summary || "(none)") + "</p>" +
      (kids.length ? "<h4>Subtasks</h4><ul>" + kids.map(function (k) {
        return "<li>" + esc(k.title) + " — " + esc(k.status) + "</li>";
      }).join("") + "</ul>" : "") + "</div></div>" +
      reviewHtml +
      '<h4>Workspace</h4>' +
      '<div class="kb-workspace-row">' +
      '<select data-kb-workspace-type>' +
      ["scratch", "dir", "worktree"].map(function (w) {
        return '<option value="' + w + '"' + (w === wsType ? " selected" : "") + ">" + w + "</option>";
      }).join("") + "</select>" +
      '<input type="text" data-kb-workspace-path value="' + esc(wsPath) +
      '" placeholder="absolute path for dir/worktree">' +
      '<button type="button" class="small" data-kb-act="workspace-save" data-id="' +
      esc(c.id) + '">Save workspace</button></div>' +
      '<h4>Comments</h4>' + loading + '<div class="kb-comment-list">' + commentRows + "</div>" +
      '<div class="kb-comment-add"><textarea data-kb-comment-input rows="2" placeholder="Add a comment for this card…"></textarea>' +
      '<button type="button" class="small" data-kb-act="comment-add" data-id="' +
      esc(c.id) + '">Add comment</button></div>' +
      '<h4>Attachments</h4><div class="kb-attach-list">' + attachRows + "</div>" +
      '<div class="kb-attach-add"><input type="file" data-kb-attach-input hidden>' +
      '<button type="button" class="small" data-kb-act="attach-pick">Upload attachment</button></div>' +
      (info.error ? '<p class="kb-error">' + esc(info.error) + "</p>" : "") +
      '<h4>Activity</h4><ul class="kb-act-list">' + acts.map(function (a) {
        return "<li><span class='hint'>" + esc(ago(a.ts)) + "</span> " +
          esc(a.actor_type || "system") + " · " + esc(a.action) + "</li>";
      }).join("") + "</ul>");
  }

  function saveWorkspace(id) {
    var type = document.querySelector("[data-kb-workspace-type]")?.value || "scratch";
    var path = document.querySelector("[data-kb-workspace-path]")?.value || "";
    if (type !== "scratch" && !String(path).trim()) {
      msg("Set a workspace path for dir/worktree", "bad");
      return;
    }
    call("PATCH", "/api/assistant/board/cards/" + encodeURIComponent(id),
      { workspace_type: type, workspace_path: type === "scratch" ? "" : path })
      .then(function () { return load(false); })
      .then(function () { openDetail(id); })
      .catch(function (e) { msg(e.message || e, "bad"); });
  }

  function addCardComment(id) {
    var box = document.querySelector("[data-kb-comment-input]");
    var text = box ? String(box.value || "").trim() : "";
    if (!text) { msg("Comment is empty", "bad"); return; }
    call("POST", "/api/assistant/board/cards/" + encodeURIComponent(id) + "/comments",
      { body: text })
      .then(function () { if (box) box.value = ""; openDetail(id); })
      .catch(function (e) { msg(e.message || e, "bad"); });
  }

  function uploadAttachment(id, file) {
    if (!file) return;
    var fd = new FormData();
    fd.append("file", file);
    setStatus("uploading attachment…");
    fetch("/api/assistant/board/cards/" + encodeURIComponent(id) + "/attachments", {
      method: "POST", headers: boardAuthHeaders(), body: fd,
      credentials: "include", cache: "no-store",
    }).then(function (r) {
      if (!r.ok) return r.text().then(function (t) {
        throw new Error(t.slice(0, 300) || r.statusText);
      });
      return r.json();
    }).then(function () { openDetail(id); })
      .catch(function (e) { msg(e.message || e, "bad"); });
  }

  function downloadAttachment(id) {
    fetch("/api/assistant/board/attachments/" + encodeURIComponent(id), {
      headers: boardAuthHeaders(), credentials: "include", cache: "no-store",
    }).then(function (r) {
      if (!r.ok) throw new Error(r.statusText || "download failed");
      return r.blob();
    }).then(function (blob) {
      var a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "attachment";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 1500);
    }).catch(function (e) { msg(e.message || e, "bad"); });
  }

  function deleteAttachment(id) {
    askConfirm("Delete attachment?", "Remove this attachment from the card?",
      "Delete", function () {
        fetch("/api/assistant/board/attachments/" + encodeURIComponent(id), {
          method: "DELETE", headers: boardAuthHeaders(),
          credentials: "include", cache: "no-store",
        }).then(function (r) {
          if (!r.ok) throw new Error(r.statusText || "delete failed");
          openDetail(S.selected);
        }).catch(function (e) { msg(e.message || e, "bad"); });
      }, true);
  }

  function onChange(e) {
    var input = e.target.closest("[data-kb-attach-input]");
    if (!input || !input.files || !input.files.length) return;
    uploadAttachment(S.selected, input.files[0]);
    input.value = "";
  }

  function updateBulk() {
    var n = Object.keys(S.sel).length;
    var bar = document.getElementById("kb-bulk");
    if (bar) bar.hidden = !S.selectMode;
    var count = document.getElementById("kb-sel-count");
    if (count) count.textContent = n + " selected";
    var del = document.querySelector('[data-kb-act="delete-selected"]');
    if (del) {
      del.disabled = !n || S.busy;
      del.innerHTML = '<i class="fa-solid fa-trash"></i> Delete'
        + (n ? " (" + n + ")" : "");
    }
    var tgl = document.querySelector('[data-kb-act="select-toggle"]');
    if (tgl) tgl.innerHTML = S.selectMode
      ? '<i class="fa-solid fa-xmark"></i> Cancel'
      : '<i class="fa-solid fa-square-check"></i> Select';
    var all = document.querySelector('[data-kb-act="select-all"]');
    if (all) all.disabled = !S.cards.length;
  }

  function toggleCardSel(id) {
    if (!id) return;
    if (S.sel[id]) delete S.sel[id]; else S.sel[id] = true;
    var el = document.querySelector('.kb-card[data-card-id="' + id + '"]');
    if (el) {
      el.classList.toggle("selected", !!S.sel[id]);
      var box = el.querySelector(".kb-selbox");
      if (box) box.textContent = S.sel[id] ? "✓" : "";
    }
    updateBulk();
  }

  function selectAllCards() {
    S.selectMode = true;
    S.sel = {};
    S.cards.forEach(function (c) { S.sel[c.id] = true; });
    render();
  }

  function deleteSelectedCards() {
    var ids = Object.keys(S.sel);
    if (!ids.length || S.busy) return;
    askConfirm("Delete " + ids.length + " card(s)?",
      "Delete these cards and their subtasks? This cannot be undone.",
      "Delete cards", function () {
        S.busy = true;
        updateBulk();
        call("POST", "/api/assistant/board/cards/bulk-delete", { ids: ids })
          .then(function (r) {
            var failed = (r && r.errors && r.errors.length) || 0;
            S.sel = {};
            S.selectMode = false;
            S.busy = false;
            if (failed) msg(failed + " card(s) could not be deleted", "bad");
            else msg(((r && r.deleted && r.deleted.length) || ids.length)
                     + " card(s) deleted", "ok");
            return load(true);
          }).catch(function (e) {
            S.busy = false;
            updateBulk();
            msg(e.message || String(e), "bad");
          });
      }, true);
  }

  function onClick(e) {
    var t = e.target;
    if (t.closest("[data-kb-modal-close]")) { closeModal(); return; }
    if (t.closest("[data-kb-close]")) { close(); return; }
    var auto = t.closest("[data-kb-auto-toggle]");
    if (auto) { setAuto(!S.settings.auto_dispatch); return; }
    var el = t.closest("[data-kb-act]");
    if (!el) {
      var cardEl = t.closest(".kb-card");
      if (cardEl && S.selectMode) {
        toggleCardSel(cardEl.getAttribute("data-card-id") || "");
        return;
      }
      if (cardEl && !S.suppressCardClick) {
        openDetail(cardEl.getAttribute("data-card-id") || "");
      }
      return;
    }
    var a = el.getAttribute("data-kb-act");
    var id = el.getAttribute("data-id") || "";
    if (a === "select-toggle") {
      S.selectMode = !S.selectMode;
      if (!S.selectMode) S.sel = {};
      render();
      return;
    }
    if (a === "select-all") { selectAllCards(); return; }
    if (a === "delete-selected") { deleteSelectedCards(); return; }
    if (a === "board-select-toggle") {
      S.boardSelectMode = !S.boardSelectMode;
      if (!S.boardSelectMode) S.boardSel = {};
      showBoards();
      return;
    }
    if (a === "board-select-all") { selectAllBoards(); return; }
    if (a === "board-delete-selected") { deleteSelectedBoards(); return; }
    if (a === "refresh") load(true);
    else if (a === "contract") showContract();
    else if (a === "activity") showActivity();
    else if (a === "detail") openDetail(id);
    else if (a === "detail-close") closeModal();
    else if (a === "delete") {
      askConfirm("Delete card?",
        "Delete this card and its subtasks? This cannot be undone.",
        "Delete card", function () {
          closeModal();
          cardAct("DELETE", "/api/assistant/board/cards/" + id);
        }, true);
    } else if (a === "confirm") {
      var cb = S.confirmCb;
      S.confirmCb = null;
      closeModal();
      if (cb) cb();
    } else if (a === "boards") {
      var bm = document.getElementById("kb-board-menu");
      if (bm && !bm.classList.contains("hidden")) { closeBoardMenu(); return; }
      showBoards();
    }
    else if (a === "boards-close") closeBoardMenu();
    else if (a === "board-close") closeCurrentBoard();
    else if (a === "board-select") {
      if (S.boardSelectMode) { toggleBoardSel(id); return; }
      selectBoard(id);
    }
    else if (a === "board-new") showBoardName("", "");
    else if (a === "board-rename") {
      showBoardName(id, el.getAttribute("data-name") || "");
    } else if (a === "board-delete") deleteBoard(id);
    else if (a === "board-create") createBoard();
    else if (a === "board-rename-apply") renameBoard();
  }

  function find(id) {
    for (var i = 0; i < S.cards.length; i++) if (S.cards[i].id === id) return S.cards[i];
    return null;
  }

  function cardAct(method, path, body) {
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

  function askConfirm(title, message, label, cb, danger) {
    S.confirmCb = cb;
    openModal(
      '<div class="kb-modal-head"><h3>' + esc(title) + "</h3>" +
      '<button type="button" class="small" data-kb-modal-close>Cancel</button></div>' +
      '<div class="kb-confirm-body">' + esc(message) + "</div>" +
      '<div class="kb-modal-actions">' +
      '<button type="button" class="small" data-kb-modal-close>Cancel</button>' +
      '<button type="button" class="small' + (danger ? " danger" : "") +
      '" data-kb-act="confirm">' + esc(label) + "</button></div>");
  }

  function closeBoardMenu() {
    var menu = document.getElementById("kb-board-menu");
    if (menu) menu.classList.add("hidden");
    S.boardSelectMode = false;
    S.boardSel = {};
  }

  function toggleBoardSel(id) {
    if (!id) return;
    if (S.boardSel[id]) delete S.boardSel[id]; else S.boardSel[id] = true;
    var row = document.querySelector('.kb-bm-row[data-board-id="' + id + '"]');
    if (row) {
      row.classList.toggle("selected", !!S.boardSel[id]);
      var box = row.querySelector(".kb-bm-selbox");
      if (box) box.textContent = S.boardSel[id] ? "\u2713" : "";
    }
    updateBoardBulk();
  }

  function selectAllBoards() {
    S.boardSelectMode = true;
    S.boardSel = {};
    S.boards.forEach(function (b) { S.boardSel[b.id] = true; });
    showBoards();
  }

  function updateBoardBulk() {
    var n = Object.keys(S.boardSel).length;
    var bar = document.getElementById("kb-board-bulk");
    if (bar) bar.hidden = !S.boardSelectMode;
    var count = document.getElementById("kb-board-sel-count");
    if (count) count.textContent = n + " selected";
    var del = document.querySelector('[data-kb-act="board-delete-selected"]');
    if (del) {
      del.disabled = !n;
      del.innerHTML = '<i class="fa-solid fa-trash"></i> Delete selected'
        + (n ? " (" + n + ")" : "");
    }
    var tgl = document.querySelector('[data-kb-act="board-select-toggle"]');
    if (tgl) tgl.innerHTML = S.boardSelectMode
      ? '<i class="fa-solid fa-xmark"></i>'
      : '<i class="fa-solid fa-square-check"></i>';
    var all = document.querySelector('[data-kb-act="board-select-all"]');
    if (all) all.disabled = !S.boards.length;
  }

  function deleteSelectedBoards() {
    var ids = Object.keys(S.boardSel);
    if (!ids.length) return;
    askConfirm("Delete " + ids.length + " board(s)?",
      "Delete these boards, all their cards and activity? This cannot be undone.",
      "Delete boards", function () {
        call("POST", "/api/assistant/board/boards/bulk-delete", { ids: ids })
          .then(function (r) {
            var failed = (r && r.errors && r.errors.length) || 0;
            S.boardSel = {};
            S.boardSelectMode = false;
            if (ids.indexOf(S.boardId) >= 0) {
              S.boardId = "";
              saveBoard("");
            }
            if (failed) msg(failed + " board(s) could not be deleted", "bad");
            else msg(((r && r.deleted && r.deleted.length) || ids.length)
                     + " board(s) deleted", "ok");
            return load(false);
          }).then(function () {
            if (S.boardsLoaded) showBoards();
          }).catch(function (e) { msg(e.message || String(e), "bad"); });
      }, true);
  }

  function showBoards() {
    var menu = document.getElementById("kb-board-menu");
    if (!menu) return;
    if (!S.boardsLoaded) {
      menu.innerHTML = '<div class="kb-bm-head"><span>Boards</span></div>' +
        '<p class="hint kb-bm-loading">Loading boards…</p>';
      menu.classList.remove("hidden");
      if (!S.loading) load(false);
      return;
    }
    var rows = S.boards.map(function (b) {
      var cur = b.id === S.boardId;
      var sel = S.boardSelectMode && S.boardSel[b.id];
      return '<div class="kb-bm-row' + (cur ? " current" : "") +
        (sel ? " selected" : "") + '" data-board-id="' + esc(b.id) + '">' +
        (S.boardSelectMode ? '<span class="kb-bm-selbox">' +
          (sel ? "\u2713" : "") + "</span>" : "") +
        '<button type="button" class="kb-bm-pick" role="menuitem" data-kb-act="board-select" data-id="' +
        esc(b.id) + '" title="Switch to ' + esc(b.name) + '">' +
        '<span class="kb-bm-check">' +
          (S.boardSelectMode ? "" : (cur ? "\u2713" : "")) + "</span>" +
        '<span class="kb-bm-text"><span class="kb-bm-name">' + esc(b.name) +
        '</span><span class="kb-bm-meta">' + b.cards +
        (b.cards === 1 ? " card" : " cards") + "</span></span></button>" +
        '<span class="kb-bm-actions">' +
        '<button type="button" class="kb-bm-icon" data-kb-act="board-rename" data-id="' +
        esc(b.id) + '" data-name="' + esc(b.name) +
        '" title="Rename" aria-label="Rename ' + esc(b.name) +
        '"><i class="fa-solid fa-pen"></i></button>' +
        '<button type="button" class="kb-bm-icon danger" data-kb-act="board-delete" data-id="' +
        esc(b.id) + '" title="Delete" aria-label="Delete ' + esc(b.name) +
        '"><i class="fa-solid fa-trash"></i></button>' +
        "</span></div>";
    }).join("");
    menu.innerHTML =
      '<div class="kb-bm-head"><span>Boards</span>' +
      '<button type="button" class="kb-bm-icon" data-kb-act="board-select-toggle" ' +
      'title="Select boards" aria-label="Select boards"><i class="fa-solid fa-square-check"></i></button>' +
      '<button type="button" class="kb-bm-icon" data-kb-act="board-select-all" ' +
      'title="Select all boards" aria-label="Select all boards"><i class="fa-solid fa-list-check"></i></button>' +
      '<button type="button" class="kb-bm-icon" data-kb-act="boards-close" ' +
      'title="Close menu" aria-label="Close menu"><i class="fa-solid fa-xmark"></i></button></div>' +
      '<div class="kb-bm-list">' + (rows ||
        '<p class="hint kb-bm-empty">No boards yet — create one below.</p>') + "</div>" +
      '<div class="kb-bm-bulk" id="kb-board-bulk" hidden>' +
      '<span id="kb-board-sel-count" class="hint"></span>' +
      '<button type="button" class="small danger" data-kb-act="board-delete-selected" disabled>' +
      '<i class="fa-solid fa-trash"></i> Delete selected</button></div>' +
      '<div class="kb-bm-add"><input id="kb-new-board" type="text" maxlength="80" ' +
      'placeholder="New board name" aria-label="New board name">' +
      '<button type="button" class="small" data-kb-act="board-create" title="Create board">' +
      '<i class="fa-solid fa-plus"></i> Create</button></div>' +
      (S.boardId ? '<div class="kb-bm-foot"><button type="button" class="kb-bm-close" ' +
        'data-kb-act="board-close"><i class="fa-solid fa-trash"></i> Close board</button></div>' : '');
    menu.classList.remove("hidden");
    updateBoardBulk();
    var inp = document.getElementById("kb-new-board");
    if (inp) inp.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); createBoard(); }
    });
  }

  function showBoardName(id, name) {
    S.renaming = id;
    openModal(
      '<div class="kb-modal-head"><h3>' + (id ? "Rename board" : "New board") +
      '</h3><button type="button" class="small" data-kb-modal-close>Close</button></div>' +
      '<input id="kb-board-name-input" type="text" maxlength="80" value="' +
      esc(name) + '" placeholder="Board name">' +
      '<div class="kb-modal-actions">' +
      '<button type="button" class="small" data-kb-modal-close>Cancel</button>' +
      '<button type="button" class="small" data-kb-act="' +
      (id ? "board-rename-apply" : "board-create") + '">' +
      (id ? "Rename" : "Create") + "</button></div>");
    var inp = document.getElementById("kb-board-name-input");
    if (inp) {
      inp.focus();
      inp.select();
      inp.addEventListener("keydown", function (e) {
        if (e.key !== "Enter") return;
        e.preventDefault();
        if (id) renameBoard(); else createBoard();
      });
    }
  }

  function currentNameInput() {
    var inp = document.getElementById("kb-new-board") ||
      document.getElementById("kb-board-name-input");
    return inp ? String(inp.value || "").trim() : "";
  }

  function createBoard() {
    var name = currentNameInput();
    if (!name) { msg("Board name is required", "bad"); return; }
    call("POST", "/api/assistant/board/boards", { name: name })
      .then(function (d) {
        var id = d && d.board && d.board.id;
        closeBoardMenu();
        closeModal();
        if (id) return selectBoard(id);
        return load(false);
      }).catch(function (e) { msg(e.message || e, "bad"); });
  }

  function renameBoard() {
    var name = currentNameInput();
    if (!name) { msg("Board name is required", "bad"); return; }
    call("PATCH", "/api/assistant/board/boards/" +
      encodeURIComponent(S.renaming), { name: name })
      .then(function () {
        closeBoardMenu();
        closeModal();
        return load(false);
      })
      .catch(function (e) { msg(e.message || e, "bad"); });
  }

  function closeBoardById(id) {
    var name = boardName(id);
    askConfirm("Delete board?",
      'Delete "' + name + '" and all its cards, activity, contract and data? '
        + "This cannot be undone.",
      "Delete board",
      function () {
        closeBoardMenu();
        call("POST", "/api/assistant/board/boards/" +
          encodeURIComponent(id) + "/close")
          .then(function () {
            S.boardId = "";
            saveBoard("");
            return load(true);
          }).catch(function (e) { msg(e.message || e, "bad"); });
      }, true);
  }

  function closeCurrentBoard() {
    if (S.boardId) closeBoardById(S.boardId);
  }

  function deleteBoard(id) {
    closeBoardById(id);
  }

  function selectBoard(id) {
    if (!id) return;
    S.selectMode = false;
    S.sel = {};
    closeBoardMenu();
    closeModal();
    return call("POST", "/api/assistant/board/boards/" +
      encodeURIComponent(id) + "/select")
      .then(function () {
        S.boardId = id;
        saveBoard(id);
        var label = document.getElementById("kb-board-name");
        if (label) label.textContent = boardName(id);
        return load(true);
      }).catch(function (e) { msg(e.message || e, "bad"); });
  }

  function showActivity() {
    call("GET", "/api/assistant/board/activity" + qs("limit=100"))
      .then(function (d) {
        var acts = (d && d.activity) || [];
        openModal('<div class="kb-modal-head"><h3>Activity</h3>' +
          '<button type="button" class="small" data-kb-modal-close>Close</button></div>' +
          '<div class="kb-scroll-block"><ul class="kb-act-list kb-act-list-full">' +
          acts.slice().reverse().map(function (a) {
            return "<li><span class='hint'>" + esc(ago(a.ts)) + "</span> " +
              esc(a.actor_type || "system") + " · " + esc(a.action) +
              (a.card_id ? " · " + esc(String(a.card_id).slice(0, 8)) : "") + "</li>";
          }).join("") + "</ul></div>");
      }).catch(function (e) { msg(e.message || e, "bad"); });
  }

  function showContract() {
    call("GET", "/api/assistant/board/contract" + qs())
      .then(function (d) {
        openModal('<div class="kb-modal-head"><h3>Shared contract</h3>' +
          '<span class="hint">version ' + ((d && d.version) || 0) +
          ' · authored by the Harness</span>' +
          '<button type="button" class="small" data-kb-modal-close>Close</button></div>' +
          '<pre class="kb-contract">' + esc((d && d.text) ||
            "(none yet — ask the Harness to plan the work)") + "</pre>");
      }).catch(function (e) { msg(e.message || e, "bad"); });
  }

  function onDragStart(e) {
    if (S.selectMode) { e.preventDefault(); return; }
    var card = e.target.closest(".kb-card");
    if (!card) return;
    S.dragId = card.getAttribute("data-card-id") || "";
    S.suppressCardClick = true;
    try {
      e.dataTransfer.setData("text/plain", S.dragId);
      e.dataTransfer.effectAllowed = "move";
    } catch (_) {}
    card.classList.add("kb-dragging");
  }

  function onDragOver(e) {
    var col = e.target.closest("[data-kb-col]");
    if (!col || !S.dragId) return;
    e.preventDefault();
    try { e.dataTransfer.dropEffect = "move"; } catch (_) {}
    var cols = document.querySelectorAll(".kb-col.kb-drop");
    for (var i = 0; i < cols.length; i++) cols[i].classList.remove("kb-drop");
    col.classList.add("kb-drop");
  }

  function onDragLeave(e) {
    var col = e.target.closest("[data-kb-col]");
    if (!col) return;
    if (e.relatedTarget && col.contains(e.relatedTarget)) return;
    col.classList.remove("kb-drop");
  }

  function onDrop(e) {
    var col = e.target.closest("[data-kb-col]");
    if (!col) return;
    e.preventDefault();
    var id = S.dragId;
    try { id = e.dataTransfer.getData("text/plain") || id; } catch (_) {}
    var status = col.getAttribute("data-kb-col") || "";
    S.dragId = "";
    var cols = document.querySelectorAll(".kb-col.kb-drop");
    for (var i = 0; i < cols.length; i++) cols[i].classList.remove("kb-drop");
    var c = find(id);
    if (!c || !status || c.status === status) return;
    c.status = status;
    render();
    cardAct("PATCH", "/api/assistant/board/cards/" + id, { status: status });
  }

  function onDragEnd() {
    S.dragId = "";
    setTimeout(function () { S.suppressCardClick = false; }, 250);
    var cards = document.querySelectorAll(".kb-card.kb-dragging");
    for (var i = 0; i < cards.length; i++) cards[i].classList.remove("kb-dragging");
    var cols = document.querySelectorAll(".kb-col.kb-drop");
    for (var j = 0; j < cols.length; j++) cols[j].classList.remove("kb-drop");
  }

  document.addEventListener("click", function (e) {
    if (!S.open || !e.target || !e.target.closest) return;
    var bm = document.getElementById("kb-board-menu");
    if (bm && !bm.classList.contains("hidden") &&
        !e.target.closest("#kb-board-menu") &&
        !e.target.closest("[data-kb-act=\"boards\"]")) {
      closeBoardMenu();
    }
    // Opening the Chats side panel also means "leave the board".
    if (e.target.closest("[data-asst-side=\"chats\"]")) {
      close();
      return;
    }
    // Any chat click (including the already-highlighted one), or starting a
    // new chat, returns from the board to the chat view.
    if (e.target.closest("#asst-chat-list [data-chat-id]") &&
        !e.target.closest("[data-chat-del]")) {
      close();
      return;
    }
    if (e.target.closest("#asst-chat-new, [data-empty-action=\"new-chat\"], [data-asst-new]")) {
      close();
    }
  }, true);

  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || !S.open) return;
    var menu = document.getElementById("kb-board-menu");
    if (menu && !menu.classList.contains("hidden")) { closeBoardMenu(); return; }
    var box = document.getElementById("kb-modal");
    if (box && !box.classList.contains("hidden")) { closeModal(); return; }
    close();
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
