package ui

import (
	"context"
	"fmt"
	"sort"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"

	"github.com/dakotacookson/llama-rpc-farm/tui/internal/api"
)

var boardColumns = []string{"backlog", "ready", "in_progress", "review", "done", "blocked"}
var boardStatuses = []string{"backlog", "ready", "in_progress", "review", "done", "blocked", "cancelled"}

type boardMetaMsg struct {
	columns  []string
	statuses []string
	err      error
}

func (m *Model) loadBoardMetaCmd() tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		var out struct {
			Columns []struct {
				ID    string `json:"id"`
				Label string `json:"label"`
			} `json:"columns"`
			Statuses []struct {
				ID    string `json:"id"`
				Label string `json:"label"`
			} `json:"statuses"`
		}
		if err := client.Get(ctx, "/api/assistant/board/meta", &out); err != nil {
			return boardMetaMsg{err: err}
		}
		cols := make([]string, 0, len(out.Columns))
		for _, c := range out.Columns {
			if c.ID != "" {
				cols = append(cols, c.ID)
			}
		}
		sts := make([]string, 0, len(out.Statuses))
		for _, st := range out.Statuses {
			if st.ID != "" {
				sts = append(sts, st.ID)
			}
		}
		return boardMetaMsg{columns: cols, statuses: sts}
	}
}

const boardActionTimeout = 60 * time.Second

type boardMsg struct {
	load   bool
	seq    int
	data   api.Board
	models []api.BoardModel
	err    error
}

type boardActionDoneMsg struct {
	notice string
	err    error
}

type boardOpenMsg struct {
	id  string
	err error
}

type boardDeletedMsg struct {
	id  string
	err error
}

type boardCreatedMsg struct {
	id  string
	err error
}

type boardDetailMsg struct {
	kind        string
	comments    []api.BoardComment
	attachments []api.BoardAttachment
	err         error
}

type boardRow struct {
	card  api.BoardCard
	depth int
}

type boardSection struct {
	status string
	rows   []boardRow
}

type boardIndex struct {
	sections     []boardSection
	byID         map[string]api.BoardCard
	children     map[string]int
	childrenDone map[string]int
}

type boardLine struct {
	text   string
	cardID string
}

type boardView struct {
	scope           string
	boardID         string
	index           boardIndex
	cursor          string
	loading         bool
	seq             int
	err             string
	notice          string
	models          []api.BoardModel
	picking         bool
	pickIndex       int
	activity        []api.BoardActivity
	comments        []api.BoardComment
	attachments     []api.BoardAttachment
	auto            bool
	showActivity    bool
	showComments    bool
	showAttachments bool
}

func indexBoard(cards []api.BoardCard) boardIndex {
	idx := boardIndex{byID: map[string]api.BoardCard{},
		children: map[string]int{}, childrenDone: map[string]int{}}
	groups := map[string][]api.BoardCard{}
	for _, c := range cards {
		if c.ID == "" {
			continue
		}
		idx.byID[c.ID] = c
		st := c.Status
		if st == "" {
			st = "backlog"
		}
		groups[st] = append(groups[st], c)
		if c.ParentID != "" {
			idx.children[c.ParentID]++
			if c.Status == "done" {
				idx.childrenDone[c.ParentID]++
			}
		}
	}
	statuses := append([]string{}, boardColumns...)
	seen := map[string]bool{}
	for _, s := range boardColumns {
		seen[s] = true
	}
	var extra []string
	for st := range groups {
		if !seen[st] {
			extra = append(extra, st)
		}
	}
	sort.Strings(extra)
	statuses = append(statuses, extra...)
	for _, st := range statuses {
		group := groups[st]
		if len(group) == 0 {
			continue
		}
		sort.SliceStable(group, func(i, j int) bool {
			if group[i].Priority != group[j].Priority {
				return group[i].Priority > group[j].Priority
			}
			return group[i].UpdatedAt > group[j].UpdatedAt
		})
		sec := boardSection{status: st}
		placed := map[string]bool{}
		for _, c := range group {
			if c.ParentID != "" {
				continue
			}
			sec.rows = append(sec.rows, boardRow{card: c})
			placed[c.ID] = true
			for _, k := range group {
				if k.ParentID == c.ID {
					sec.rows = append(sec.rows, boardRow{card: k, depth: 1})
					placed[k.ID] = true
				}
			}
		}
		for _, c := range group {
			if !placed[c.ID] {
				sec.rows = append(sec.rows, boardRow{card: c, depth: 1})
			}
		}
		idx.sections = append(idx.sections, sec)
	}
	return idx
}

func (b *boardView) rows() []boardRow {
	var out []boardRow
	for _, sec := range b.index.sections {
		out = append(out, sec.rows...)
	}
	return out
}

func (b *boardView) selected() (api.BoardCard, bool) {
	c, ok := b.index.byID[b.cursor]
	return c, ok
}

func (b *boardView) syncCursor() {
	if _, ok := b.index.byID[b.cursor]; ok {
		return
	}
	rows := b.rows()
	if len(rows) == 0 {
		b.cursor = ""
		return
	}
	b.cursor = rows[0].card.ID
}

func (b *boardView) move(delta int) {
	rows := b.rows()
	if len(rows) == 0 {
		b.cursor = ""
		return
	}
	pos := 0
	for i, r := range rows {
		if r.card.ID == b.cursor {
			pos = i
			break
		}
	}
	pos += delta
	if pos < 0 {
		pos = 0
	}
	if pos >= len(rows) {
		pos = len(rows) - 1
	}
	b.cursor = rows[pos].card.ID
}

func (b *boardView) moveColumn(delta int) {
	rows := b.rows()
	if len(rows) == 0 {
		return
	}
	cur, ok := b.index.byID[b.cursor]
	if !ok {
		return
	}
	col := 0
	for i, st := range boardColumns {
		if st == cur.Status {
			col = i
		}
	}
	col += delta
	if col < 0 {
		col = 0
	}
	if col >= len(boardColumns) {
		col = len(boardColumns) - 1
	}
	for _, sec := range b.index.sections {
		if sec.status == boardColumns[col] && len(sec.rows) > 0 {
			b.cursor = sec.rows[0].card.ID
			return
		}
	}
}

func boardStatusLabel(status string) string {
	switch status {
	case "backlog":
		return "Backlog"
	case "ready":
		return "Ready"
	case "in_progress":
		return "In progress"
	case "review":
		return "Review"
	case "done":
		return "Done"
	case "blocked":
		return "Blocked"
	case "cancelled":
		return "Cancelled"
	}
	return status
}

func boardStatusGlyph(status string) string {
	switch status {
	case "in_progress":
		return "▶"
	case "review":
		return "◆"
	case "done":
		return "✓"
	case "blocked":
		return "■"
	case "cancelled":
		return "×"
	case "ready":
		return "○"
	}
	return "·"
}

func boardStatusColor(status string) lipgloss.Color {
	switch status {
	case "in_progress":
		return accent
	case "review":
		return warn
	case "done":
		return good
	case "blocked":
		return bad
	}
	return muted
}

func boardPriorityLabel(p int) string {
	switch {
	case p >= 3:
		return "‼"
	case p == 2:
		return "▲"
	case p == 1:
		return "•"
	}
	return ""
}

func boardShortID(id string) string {
	if len(id) > 8 {
		return id[:8]
	}
	return id
}

func boardOneLine(s string) string {
	return strings.Join(strings.Fields(strings.ReplaceAll(s, "\n", " ")), " ")
}

func boardDepsPending(c api.BoardCard, byID map[string]api.BoardCard) int {
	n := 0
	for _, dep := range c.DependsOn {
		d, ok := byID[dep]
		if !ok || d.Status != "done" {
			n++
		}
	}
	return n
}

func boardMuted(s string) string { return lipgloss.NewStyle().Foreground(muted).Render(s) }

func boardHint(innerW int) string {
	return boardMuted("↑/↓ card · ←/→ column · enter card actions · esc close")
}

func boardCardLine(row boardRow, selected bool, innerW int) string {
	c := row.card
	indent := ""
	if row.depth > 0 {
		indent = "  └ "
	}
	head := indent + boardStatusGlyph(c.Status) + " "
	if p := boardPriorityLabel(c.Priority); p != "" {
		head += p + " "
	}
	var meta []string
	if c.AssigneeModel != "" {
		meta = append(meta, c.AssigneeModel)
	}
	if c.AssigneeAgentID != "" {
		meta = append(meta, "@"+boardShortID(c.AssigneeAgentID))
	}
	if c.Attempts > 0 {
		meta = append(meta, fmt.Sprintf("%d/%d", c.Attempts, max(c.MaxAttempts, c.Attempts)))
	}
	if n := boardDepsPending(c, nil); n > 0 {
		meta = append(meta, fmt.Sprintf("needs %d", n))
	}
	metaText := ""
	if len(meta) > 0 {
		metaText = "  " + strings.Join(meta, " · ")
	}
	room := innerW - ansi.StringWidth(head) - 1
	titleWidth := room - ansi.StringWidth(metaText)
	if titleWidth < 16 {
		metaText = ""
		titleWidth = room
	}
	if titleWidth < 4 {
		titleWidth = 4
	}
	title := ansi.Truncate(boardOneLine(c.Title), titleWidth, "…")
	line := lipgloss.NewStyle().Foreground(boardStatusColor(c.Status)).Render(head) + title
	if metaText != "" {
		line += boardMuted(metaText)
	}
	if selected {
		line = highlightSelected(line)
	}
	return line
}

func (m *Model) boardSummaryLine(b *boardView, innerW int) string {
	counts := map[string]int{}
	for _, c := range b.index.byID {
		counts[c.Status]++
	}
	var parts []string
	for _, st := range boardColumns {
		if counts[st] > 0 {
			parts = append(parts, fmt.Sprintf("%s %d", boardStatusLabel(st), counts[st]))
		}
	}
	scope := "this chat"
	if b.scope == "all" {
		scope = "all chats"
	}
	auto := "auto off"
	if b.auto {
		auto = "auto ON"
	}
	text := fmt.Sprintf("BOARD · %d card(s) · %s · %s", len(b.index.byID), scope, auto)
	if len(parts) > 0 {
		text += "  " + strings.Join(parts, " · ")
	}
	return lipgloss.NewStyle().Foreground(accent).Bold(true).Render(ansi.Truncate(text, innerW, "…"))
}

func (m *Model) boardDetailLines(b *boardView, innerW int) []string {
	c, ok := b.selected()
	if !ok {
		return nil
	}
	parts := []string{"model " + firstNonEmpty(c.AssigneeModel, "chat default")}
	if c.AssigneeAgentID != "" {
		parts = append(parts, "agent "+boardShortID(c.AssigneeAgentID))
	}
	parts = append(parts, fmt.Sprintf("%d/%d tries", c.Attempts, max(c.MaxAttempts, c.Attempts)))
	if n := b.index.children[c.ID]; n > 0 {
		parts = append(parts, fmt.Sprintf("epic %d/%d done", b.index.childrenDone[c.ID], n))
	}
	if c.ParentID != "" {
		parts = append(parts, "subtask of "+boardShortID(c.ParentID))
	}
	if c.WorkspaceType != "" {
		ws := c.WorkspaceType
		if c.WorkspacePath != "" && c.WorkspaceType != "scratch" {
			ws += ":" + c.WorkspacePath
		}
		parts = append(parts, "workspace "+ws)
	}
	if c.AgentProfile != "" {
		parts = append(parts, "role "+c.AgentProfile)
	}
	parts = append(parts, "id "+boardShortID(c.ID))
	line := lipgloss.NewStyle().Foreground(boardStatusColor(c.Status)).Render(boardStatusLabel(c.Status)) +
		boardMuted(" · "+strings.Join(parts, " · "))
	out := []string{ansi.Truncate(line, innerW, "…")}
	if c.Error != "" {
		out = append(out, lipgloss.NewStyle().Foreground(bad).Render(
			ansi.Truncate("error: "+boardOneLine(c.Error), innerW, "…")))
	} else if c.Body != "" {
		out = append(out, boardMuted(ansi.Truncate(boardOneLine(c.Body), innerW, "…")))
	}
	return out
}

func firstNonEmpty(a, b string) string {
	if strings.TrimSpace(a) != "" {
		return a
	}
	return b
}

func (m *Model) renderBoard(innerW, maxLines int) string {
	b := m.board
	if b == nil {
		return ""
	}
	innerW = max(24, innerW)
	var body []boardLine
	if len(b.index.byID) == 0 {
		text := "No cards yet."
		if b.loading {
			text = "Loading board…"
		}
		body = []boardLine{{text: boardMuted(text)}}
	} else {
		for _, sec := range b.index.sections {
			body = append(body, boardLine{text: lipgloss.NewStyle().
				Foreground(accent).Bold(true).Render(
				fmt.Sprintf("%s · %d", boardStatusLabel(sec.status), len(sec.rows)))})
			for _, row := range sec.rows {
				body = append(body, boardLine{
					text:   boardCardLine(row, row.card.ID == b.cursor, innerW),
					cardID: row.card.ID,
				})
			}
		}
	}
	detail := m.boardDetailLines(b, innerW)
	statusLine := ""
	if b.err != "" {
		statusLine = lipgloss.NewStyle().Foreground(bad).Render(ansi.Truncate(b.err, innerW, "…"))
	} else if b.notice != "" {
		statusLine = lipgloss.NewStyle().Foreground(good).Render("✓ " + ansi.Truncate(b.notice, innerW-2, "…"))
	}
	budget := maxLines - 2 - len(detail) - btoi(statusLine != "")
	if budget < 1 {
		budget = 1
	}
	start := 0
	if len(body) > budget {
		ci := 0
		for i, ln := range body {
			if ln.cardID != "" && ln.cardID == b.cursor {
				ci = i
				break
			}
		}
		start = ci - budget/2
		if start < 0 {
			start = 0
		}
		if start+budget > len(body) {
			start = len(body) - budget
		}
	}
	end := min(len(body), start+budget)
	out := []string{m.boardSummaryLine(b, innerW)}
	for _, ln := range body[start:end] {
		out = append(out, ln.text)
	}
	if b.picking {
		out = append(out, lipgloss.NewStyle().Foreground(accent).Bold(true).Render("Assign model (↑/↓ · enter · esc)"))
		for i, mm := range b.models {
			mark := "  "
			if i == b.pickIndex {
				mark = "▸ "
			}
			spare := fmt.Sprintf("spare %d/%d", mm.Spare, mm.Capacity)
			line := mark + mm.Key() + boardMuted("  "+spare)
			if i == b.pickIndex {
				line = highlightSelected(line)
			}
			out = append(out, line)
		}
	} else if b.showComments {
		out = append(out, lipgloss.NewStyle().Foreground(accent).Bold(true).Render("COMMENTS"))
		if len(b.comments) == 0 {
			out = append(out, boardMuted("No comments yet."))
		}
		for _, cm := range b.comments {
			line := boardMuted(boardAgo(cm.CreatedAt)+" ") +
				firstNonEmpty(cm.AuthorName, firstNonEmpty(cm.AuthorID, cm.AuthorType)) + ": " +
				boardOneLine(cm.Body)
			out = append(out, ansi.Truncate(line, innerW, "…"))
		}
		out = append(out, boardHint(innerW))
	} else if b.showAttachments {
		out = append(out, lipgloss.NewStyle().Foreground(accent).Bold(true).Render("ATTACHMENTS"))
		if len(b.attachments) == 0 {
			out = append(out, boardMuted("No attachments yet."))
		}
		for _, at := range b.attachments {
			line := at.Filename + boardMuted(fmt.Sprintf(" · %d B · %s",
				at.Size, boardShortID(at.ID)))
			out = append(out, ansi.Truncate(line, innerW, "…"))
		}
		out = append(out, boardHint(innerW))
	} else if b.showActivity {
		out = append(out, lipgloss.NewStyle().Foreground(accent).Bold(true).Render("ACTIVITY"))
		acts := b.activity
		if len(acts) > 14 {
			acts = acts[len(acts)-14:]
		}
		for i := len(acts) - 1; i >= 0; i-- {
			a := acts[i]
			line := boardMuted(boardAgo(a.TS)+" ") +
				firstNonEmpty(a.ActorType, "system") + " · " + a.Action
			if a.CardID != "" {
				line += boardMuted(" · " + boardShortID(a.CardID))
			}
			out = append(out, ansi.Truncate(line, innerW, "…"))
		}
		out = append(out, boardHint(innerW))
	} else {
		out = append(out, detail...)
		out = append(out, boardHint(innerW))
	}
	if statusLine != "" {
		out = append(out, statusLine)
	}
	return strings.Join(out, "\n")
}

func boardAgo(ts float64) string {
	if ts <= 0 {
		return ""
	}
	d := time.Since(time.Unix(int64(ts), 0))
	if d < time.Minute {
		return fmt.Sprintf("%ds", int(d.Seconds()))
	}
	if d < time.Hour {
		return fmt.Sprintf("%dm", int(d.Minutes()))
	}
	if d < 24*time.Hour {
		return fmt.Sprintf("%dh", int(d.Hours()))
	}
	return fmt.Sprintf("%dd", int(d.Hours()/24))
}

func btoi(v bool) int {
	if v {
		return 1
	}
	return 0
}

func (m *Model) boardScopeChat() string {
	// The selected board id is sent through the API's chat_id alias so the TUI
	// sees only that board. Empty means the server's current board.
	if m.board != nil && m.board.boardID != "" {
		return m.board.boardID
	}
	return ""
}

func (m *Model) openBoardCmd(scope string) tea.Cmd {
	m.board = &boardView{scope: "all", loading: true}
	return m.loadBoardCmd()
}

func (m *Model) openBoardViewCmd(id string) tea.Cmd {
	m.board = &boardView{scope: "all", boardID: id, loading: true}
	return tea.Batch(m.loadBoardCmd(), m.loadBoardMetaCmd())
}

func (m *Model) openBoardPickerCmd() tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		boards, current, err := client.BoardBoards(ctx)
		if err != nil {
			return boardActionDoneMsg{err: err}
		}
		lp := &listPicker{Kind: "boards", Title: "Boards", Multi: false}
		if len(boards) == 0 {
			lp.Kind = "boards-empty"
			lp.Items = append(lp.Items, pickerItem{
				ID: "new", Label: "No boards yet — create one"})
			return listPickerMsg{lp: lp}
		}
		for _, b := range boards {
			desc := fmt.Sprintf("%d card(s)", b.Cards)
			if b.ID == current {
				desc += " · current"
			}
			lp.Items = append(lp.Items, pickerItem{
				ID: "view:" + b.ID, Label: b.Name, Desc: desc,
				Selected: b.ID == current})
		}
		lp.Items = append(lp.Items,
			pickerItem{ID: "new", Label: "New board…"},
			pickerItem{ID: "delete", Label: "Delete a board…"})
		return listPickerMsg{lp: lp}
	}
}

func (m *Model) openBoardDeletePickerCmd() tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		boards, current, err := client.BoardBoards(ctx)
		if err != nil {
			return boardActionDoneMsg{err: err}
		}
		lp := &listPicker{Kind: "boards-delete", Title: "Delete board", Multi: false}
		if len(boards) == 0 {
			lp.Items = append(lp.Items, pickerItem{ID: "", Label: "No boards"})
			return listPickerMsg{lp: lp}
		}
		for _, b := range boards {
			desc := fmt.Sprintf("%d card(s) · delete cards/data", b.Cards)
			if b.ID == current {
				desc += " · current"
			}
			lp.Items = append(lp.Items, pickerItem{ID: b.ID, Label: b.Name, Desc: desc})
		}
		return listPickerMsg{lp: lp}
	}
}

func (m *Model) loadBoardCmd() tea.Cmd {
	b := m.board
	if b == nil {
		return nil
	}
	seq := b.seq + 1
	b.seq = seq
	b.loading = true
	client := m.client
	chat := m.boardScopeChat()
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		data, err := client.Board(ctx, chat)
		models, _ := client.BoardModels(ctx, chat)
		return boardMsg{load: true, seq: seq, data: data, models: models, err: err}
	}
}

func (m *Model) boardActCmd(kind, id, model, status string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		var err error
		switch kind {
		case "dispatch":
			err = client.DispatchBoardCard(ctx, id, model)
		case "retry":
			err = client.RetryBoardCard(ctx, id)
		case "decompose":
			err = client.DecomposeBoardCard(ctx, id, "parallel")
		case "status":
			err = client.UpdateBoardCard(ctx, id, map[string]any{"status": status})
		case "model":
			err = client.UpdateBoardCard(ctx, id, map[string]any{"model": model})
		case "delete":
			err = client.DeleteBoardCard(ctx, id)
		case "land":
			err = client.LandBoardCard(ctx, id)
		}
		if err != nil {
			return boardActionDoneMsg{err: err}
		}
		return boardActionDoneMsg{notice: kind + " ok"}
	}
}

func (m *Model) openBoardCardMenu(c api.BoardCard) tea.Cmd {
	items := []string{"Details", "Comments", "Attachments",
		"Add comment", "Upload attachment", "Workspace",
		"Assign model", "Move status", "Dispatch", "Retry", "Split",
		"Land", "Activity", "Switch board", "Toggle auto-dispatch", "Delete"}
	lp := &listPicker{Kind: "board-card", Title: "Card actions", Meta: c.ID,
		Multi: false}
	for _, it := range items {
		lp.Items = append(lp.Items, pickerItem{ID: it, Label: it})
	}
	return func() tea.Msg { return listPickerMsg{lp: lp} }
}

func (m *Model) boardCommentsPickerCmd(id string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		rows, err := client.BoardComments(ctx, id)
		if err != nil {
			return boardActionDoneMsg{err: err}
		}
		lp := &listPicker{Kind: "board-comments", Title: "Comments", Multi: false}
		for _, c := range rows {
			lp.Items = append(lp.Items, pickerItem{
				ID: c.ID,
				Label: firstNonEmpty(c.AuthorName,
					firstNonEmpty(c.AuthorID, c.AuthorType)) + " · " + boardAgo(c.CreatedAt),
				Desc: c.Body,
			})
		}
		if len(lp.Items) == 0 {
			lp.Items = append(lp.Items, pickerItem{ID: "", Label: "No comments yet"})
		}
		return listPickerMsg{lp: lp}
	}
}

func (m *Model) boardAttachmentsPickerCmd(id string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		rows, err := client.BoardAttachments(ctx, id)
		if err != nil {
			return boardActionDoneMsg{err: err}
		}
		lp := &listPicker{Kind: "board-attachments", Title: "Attachments", Multi: false}
		for _, a := range rows {
			lp.Items = append(lp.Items, pickerItem{
				ID: a.ID, Label: a.Filename,
				Desc: fmt.Sprintf("%d bytes · %s", a.Size, boardShortID(a.ID)),
			})
		}
		if len(lp.Items) == 0 {
			lp.Items = append(lp.Items, pickerItem{ID: "", Label: "No attachments yet"})
		}
		return listPickerMsg{lp: lp}
	}
}

func (m *Model) loadBoardDetailCmd(kind, id string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		if kind == "comments" {
			rows, err := client.BoardComments(ctx, id)
			return boardDetailMsg{kind: kind, comments: rows, err: err}
		}
		rows, err := client.BoardAttachments(ctx, id)
		return boardDetailMsg{kind: kind, attachments: rows, err: err}
	}
}

func (m *Model) boardCommentCmd(id, text string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		_, err := client.AddBoardComment(ctx, id, text)
		return boardActionDoneMsg{notice: "comment added", err: err}
	}
}

func (m *Model) boardUploadCmd(id, path string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		_, err := client.UploadBoardAttachment(ctx, id, path)
		return boardActionDoneMsg{notice: "attachment uploaded", err: err}
	}
}

func (m *Model) boardWorkspaceCmd(id, typ, path string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		err := client.UpdateBoardCard(ctx, id,
			map[string]any{"workspace_type": typ, "workspace_path": path})
		return boardActionDoneMsg{notice: "workspace saved", err: err}
	}
}

func (m *Model) boardAttachmentDeleteCmd(id string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		return boardActionDoneMsg{notice: "attachment deleted",
			err: client.DeleteBoardAttachment(ctx, id)}
	}
}

func (m *Model) boardAttachmentDownloadCmd(id, out string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		n, err := client.DownloadBoardAttachment(ctx, id, out)
		return boardActionDoneMsg{
			notice: fmt.Sprintf("downloaded %d bytes", n), err: err}
	}
}

func (m *Model) boardSelectCmd(id string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		return boardOpenMsg{id: id, err: client.BoardSelect(ctx, id)}
	}
}

func (m *Model) boardDeleteCmd(id string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		return boardDeletedMsg{id: id, err: client.BoardDelete(ctx, id)}
	}
}

func (m *Model) boardCreateCmd(name string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		b, err := client.BoardCreate(ctx, name)
		if err != nil {
			return boardCreatedMsg{err: err}
		}
		if err := client.BoardSelect(ctx, b.ID); err != nil {
			return boardCreatedMsg{err: err}
		}
		return boardCreatedMsg{id: b.ID}
	}
}

func (m *Model) boardSettingsCmd(fields map[string]any) tea.Cmd {
	client := m.client
	chat := m.boardScopeChat()
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), boardActionTimeout)
		defer cancel()
		if err := client.SetBoardSettings(ctx, chat, fields); err != nil {
			return boardActionDoneMsg{err: err}
		}
		return boardActionDoneMsg{notice: "settings saved"}
	}
}

func (m *Model) updateBoard(msg boardMsg) (tea.Model, tea.Cmd) {
	b := m.board
	if b == nil {
		return m, nil
	}
	if msg.load && msg.seq == b.seq {
		b.loading = false
		b.err = ""
		if msg.err != nil {
			b.err = api.BoardErrorText(msg.err)
		} else {
			b.index = indexBoard(msg.data.Cards)
			b.activity = msg.data.Activity
			if v, ok := msg.data.Settings["auto_dispatch"].(bool); ok {
				b.auto = v
			}
			if len(msg.models) > 0 {
				b.models = msg.models
			}
			b.syncCursor()
		}
	}
	return m, nil
}

func (m *Model) handleBoardKey(k string) (tea.Model, tea.Cmd) {
	b := m.board
	if b == nil {
		return m, nil
	}
	if b.picking {
		switch k {
		case "esc", "q":
			b.picking = false
			return m, nil
		case "up", "k":
			b.pickIndex--
			if b.pickIndex < 0 {
				b.pickIndex = 0
			}
			return m, nil
		case "down", "j":
			b.pickIndex++
			if b.pickIndex >= len(b.models) {
				b.pickIndex = len(b.models) - 1
			}
			if b.pickIndex < 0 {
				b.pickIndex = 0
			}
			return m, nil
		case "enter":
			c, ok := b.selected()
			if ok && b.pickIndex >= 0 && b.pickIndex < len(b.models) {
				model := b.models[b.pickIndex].Key()
				b.picking = false
				return m, m.boardActCmd("model", c.ID, model, "")
			}
			b.picking = false
			return m, nil
		}
		return m, nil
	}
	b.notice = ""
	switch k {
	case "esc", "ctrl+b":
		m.board = nil
		return m, nil
	case "up":
		b.move(-1)
	case "down":
		b.move(1)
	case "left":
		b.moveColumn(-1)
	case "right":
		b.moveColumn(1)
	case "enter":
		if c, ok := b.selected(); ok {
			return m, m.openBoardCardMenu(c)
		}
	}
	return m, nil
}
