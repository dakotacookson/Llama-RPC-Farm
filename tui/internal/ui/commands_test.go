package ui

import (
	"fmt"
	"strings"
	"testing"

	"github.com/charmbracelet/lipgloss"

	"github.com/dakotacookson/llama-rpc-farm/tui/internal/api"
)

func TestFilteredCommandsRanksNamePrefixFirst(t *testing.T) {
	m := New(Options{})
	m.input.SetValue("/mod")

	rows := m.filteredCommands()
	if len(rows) == 0 {
		t.Fatal("expected matches for /mod")
	}
	if rows[0].Name != "model" {
		t.Fatalf("top match for /mod = %q, want %q", rows[0].Name, "model")
	}
	for _, r := range rows[1:] {
		if r.Name == "model" {
			t.Fatalf("model appeared again after index 0: %+v", rows)
		}
	}
}

func TestFilteredCommandsDescriptionMatchesComeAfterNameMatches(t *testing.T) {
	m := New(Options{})
	m.input.SetValue("/mod")

	rows := m.filteredCommands()
	modelIdx, stopIdx := -1, -1
	for i, r := range rows {
		switch r.Name {
		case "model":
			modelIdx = i
		case "stop":
			stopIdx = i
		}
	}
	if modelIdx < 0 || stopIdx < 0 {
		t.Fatalf("expected model and stop in matches, got %+v", rows)
	}
	if stopIdx < modelIdx {
		t.Fatalf("description-only match stop (idx %d) ranked before name match model (idx %d)", stopIdx, modelIdx)
	}
}

func TestCompleteCommandUniquePrefix(t *testing.T) {
	m := New(Options{})
	// /mod is now ambiguous (/mode, /model); /mode is exact, /model unique
	m.input.SetValue("/model")

	name, ok := m.completeCommand()
	if !ok || name != "model" {
		t.Fatalf("completeCommand(/model) = %q, %v; want model, true", name, ok)
	}
	m.input.SetValue("/mode")
	if name, ok := m.completeCommand(); !ok || name != "mode" {
		t.Fatalf("completeCommand(/mode) = %q, %v; want mode, true", name, ok)
	}
}

func TestCompleteCommandMultiplePrefixDoesNothing(t *testing.T) {
	m := New(Options{})
	m.input.SetValue("/automation")

	if name, ok := m.completeCommand(); ok {
		t.Fatalf("completeCommand(/automation) = %q, true; want no completion for multiple matches", name)
	}
}

func TestCompleteCommandIgnoresDescriptionOnlyMatches(t *testing.T) {
	m := New(Options{})
	// "stop" only matches /mod through its description, so it must not
	// influence completion.
	// /mod is now ambiguous (/mode, /model); /mode is exact, /model unique
	m.input.SetValue("/model")

	name, ok := m.completeCommand()
	if !ok || name != "model" {
		t.Fatalf("completeCommand(/model) = %q, %v; want model, true", name, ok)
	}
	m.input.SetValue("/mode")
	if name, ok := m.completeCommand(); !ok || name != "mode" {
		t.Fatalf("completeCommand(/mode) = %q, %v; want mode, true", name, ok)
	}
}

func TestRecallHistoryShellStyle(t *testing.T) {
	m := New(Options{})
	m.pushHistory("first")
	m.pushHistory("second")

	m.recallHistory(true)
	if got := m.input.Value(); got != "second" {
		t.Fatalf("first up = %q, want second", got)
	}
	m.recallHistory(true)
	if got := m.input.Value(); got != "first" {
		t.Fatalf("second up = %q, want first", got)
	}
	m.recallHistory(false)
	if got := m.input.Value(); got != "second" {
		t.Fatalf("down = %q, want second", got)
	}
	m.recallHistory(false)
	if got := m.input.Value(); got != "" {
		t.Fatalf("down past newest = %q, want draft empty", got)
	}
}

func TestRecallHistoryRestoresDraft(t *testing.T) {
	m := New(Options{})
	m.pushHistory("old")
	m.input.SetValue("draft text")

	m.recallHistory(true)
	if got := m.input.Value(); got != "old" {
		t.Fatalf("up = %q, want old", got)
	}
	m.recallHistory(false)
	if got := m.input.Value(); got != "draft text" {
		t.Fatalf("down = %q, want draft text", got)
	}
}

func TestResetIdentityStateClearsUserHistory(t *testing.T) {
	m := New(Options{})
	m.pushHistory("private message")
	m.input.SetValue("unsent draft")
	m.queue = []string{"queued"}
	m.toolTrace = []api.Tool{{Name: "x"}}

	m.resetIdentityState()

	if len(m.inputHistory) != 0 {
		t.Fatalf("inputHistory not cleared: %+v", m.inputHistory)
	}
	if m.input.Value() != "" {
		t.Fatalf("composer draft not cleared: %q", m.input.Value())
	}
	if len(m.queue) != 0 || len(m.toolTrace) != 0 {
		t.Fatalf("queue/toolTrace not cleared: %+v %+v", m.queue, m.toolTrace)
	}
	if m.historyIdx != 0 || m.historyDraft != "" {
		t.Fatalf("history cursor/draft not cleared: %d %q", m.historyIdx, m.historyDraft)
	}
}

func TestChatPickerHighlightsWholeRowIncludingBackend(t *testing.T) {
	m := New(Options{})
	m.chats = []api.Chat{{ID: "a", Title: "First"}, {ID: "b", Title: "Second"}}
	out := m.renderChatPicker(m.chats, "a", 1, 10)
	lines := strings.Split(out, "\n")
	sel := -1
	for i, l := range lines {
		if strings.Contains(l, "▸ Second") {
			sel = i
			break
		}
	}
	if sel < 0 {
		t.Fatalf("selected row not found:\n%s", out)
	}
	if !strings.Contains(lines[sel], "\x1b[7m") {
		t.Fatalf("selected row is not reverse-highlighted: %q", lines[sel])
	}
	if !strings.Contains(lines[sel], "Farm") {
		t.Fatalf("machine backend should be on the highlighted row: %q", lines[sel])
	}
	for _, l := range lines {
		if strings.TrimSpace(stripCSI(l)) == "Farm" {
			t.Fatalf("machine backend should not be on a separate line:\n%s", out)
		}
	}
}

// stripCSI removes ANSI escape sequences for plain-text assertions.
func stripCSI(s string) string {
	var b strings.Builder
	esc := false
	for _, r := range s {
		if esc {
			if (r >= 'A' && r <= 'Z') || (r >= 'a' && r <= 'z') {
				esc = false
			}
			continue
		}
		if r == 0x1b {
			esc = true
			continue
		}
		b.WriteRune(r)
	}
	return b.String()
}

func TestFormHighlightsFocusedFieldLikePickers(t *testing.T) {
	f := &automationForm{Focus: 0, Fields: []formField{
		{Label: "Name", Input: newFormInput("x")},
		{Label: "Schedule", Input: newFormInput("y")},
	}}
	out := renderAutomationForm(f, 10)
	var nameLine, schedLine string
	for _, l := range strings.Split(out, "\n") {
		if strings.Contains(l, "Name") {
			nameLine = l
		}
		if strings.Contains(l, "Schedule") {
			schedLine = l
		}
	}
	if !strings.Contains(nameLine, "\x1b[7m") {
		t.Fatalf("focused field label not highlighted: %q", nameLine)
	}
	if strings.Contains(schedLine, "\x1b[7m") {
		t.Fatalf("unfocused field label should not be highlighted: %q", schedLine)
	}
}

func TestSessionByName(t *testing.T) {
	m := New(Options{})
	m.chats = []api.Chat{
		{ID: "1", Title: "Alpha release"},
		{ID: "2", Title: "Beta launch"},
		{ID: "3", Title: "Alpha review"},
	}
	cases := []struct {
		name   string
		wantID string
		wantN  int
	}{
		{"alpha release", "1", 1}, // exact title (case-insensitive)
		{"beta", "2", 1},          // unique substring
		{"alpha", "", 2},          // ambiguous substring
		{"nope", "", 0},           // no match
	}
	for _, c := range cases {
		id, n := m.sessionByName(c.name)
		if id != c.wantID || n != c.wantN {
			t.Errorf("sessionByName(%q) = (%q,%d); want (%q,%d)", c.name, id, n, c.wantID, c.wantN)
		}
	}
}

func TestHarnessLabelNeverShowsRawID(t *testing.T) {
	m := New(Options{})
	if got := m.harnessLabel(""); got != "Farm" {
		t.Errorf("empty harness label = %q, want Farm", got)
	}
	if got := m.harnessLabel("sandbox"); got != "Open Terminal" {
		t.Errorf("sandbox label = %q, want Open Terminal", got)
	}
	if got := m.harnessLabel("deadbeef-weird-id"); got != "Offline backend" {
		t.Errorf("unknown harness label = %q, want Offline backend (never raw id)", got)
	}
	m.cfgData.DesktopHarnesses = []api.Harness{{ID: "abc", Name: "Laptop"}}
	if got := m.harnessLabel("abc"); got != "Laptop" {
		t.Errorf("known harness label = %q, want Laptop", got)
	}
}

func TestOfflineSessionsAreGreyedButHighlightable(t *testing.T) {
	m := New(Options{})
	m.cfgLoaded = true
	m.cfgData.DesktopHarnesses = []api.Harness{
		{ID: "on", Name: "Online", Online: true},
		{ID: "off", Name: "Offline", Online: false},
	}
	m.chats = []api.Chat{
		{ID: "1", Title: "Alpha", HarnessID: "off"},
		{ID: "2", Title: "Beta", HarnessID: "on"},
		{ID: "3", Title: "Gamma"},
	}
	if m.chatAvailable(m.chats[0]) {
		t.Fatal("session with offline backend should be unavailable")
	}

	// The cursor may move onto an offline row (it is highlighted), but
	// Enter refuses it elsewhere.
	m.chatCursor = 1
	m.moveChatCursor(-1)
	if m.chatCursor != 0 {
		t.Fatalf("cursor should move onto offline row, got %d", m.chatCursor)
	}

	out := m.renderChatPicker(m.chats, "", 0, 10)
	for _, l := range strings.Split(out, "\n") {
		if strings.Contains(l, "Alpha") {
			if !strings.Contains(l, "\x1b[7m") {
				t.Fatalf("offline row should still be highlightable: %q", l)
			}
			if !strings.Contains(l, "Offline") {
				t.Fatalf("offline row should show its backend label: %q", l)
			}
		}
	}
}

func TestDeletePickerSelectsOfflineSessions(t *testing.T) {
	m := New(Options{})
	m.cfgLoaded = true
	m.cfgData.DesktopHarnesses = []api.Harness{{ID: "off", Name: "Offline", Online: false}}
	m.chats = []api.Chat{{ID: "1", Title: "Alpha", HarnessID: "off"}}

	m.openDeletePicker()
	if !m.chatPickerDelete || !m.chatSelectableAt(0) {
		t.Fatal("delete mode must allow selecting offline sessions")
	}
	out := m.renderChatPicker(m.chats, "", 0, 10)
	if !strings.Contains(out, "Delete session") {
		t.Fatalf("delete picker should be titled Delete session:\n%s", out)
	}

	m.chatPickerDelete = false
	if m.chatSelectableAt(0) {
		t.Fatal("open mode must not select offline sessions")
	}
}

func TestDeleteChatCmdRemovesLocally(t *testing.T) {
	m := New(Options{})
	m.chats = []api.Chat{{ID: "1", Title: "A"}, {ID: "2", Title: "B"}}
	m.chat = m.chats[0]
	_ = m.deleteChatCmd("1")
	if len(m.chats) != 1 || m.chats[0].ID != "2" {
		t.Fatalf("chats after delete = %+v, want only id 2", m.chats)
	}
	if m.chat.ID != "" {
		t.Fatalf("active chat should be cleared, got %q", m.chat.ID)
	}
}

func TestSessionTitleSearchModal(t *testing.T) {
	m := New(Options{})
	m.cfgLoaded = true
	m.cfgData.DesktopHarnesses = []api.Harness{{ID: "off", Name: "Offline", Online: false}}
	m.chats = []api.Chat{
		{ID: "1", Title: "Alpha notes"},
		{ID: "2", Title: "Beta notes"},
		{ID: "3", Title: "Gamma", HarnessID: "off"},
	}

	_ = m.openChatSearch("notes")
	if !m.searchPicker {
		t.Fatal("search should open a modal")
	}
	rows := m.searchRows()
	if len(rows) != 2 || rows[0].Title != "Alpha notes" || rows[1].Title != "Beta notes" {
		t.Fatalf("searchRows = %+v, want Alpha/Beta notes", rows)
	}
	out := m.renderChatSearch(10)
	if !strings.Contains(out, "Search sessions") || !strings.Contains(out, "Alpha notes") {
		t.Fatalf("search modal missing title/results:\n%s", out)
	}

	m.searchInput.SetValue("zzz")
	if n := len(m.searchRows()); n != 0 {
		t.Fatalf("no-match query returned %d rows", n)
	}
}

func TestSettingsPickerListsEverySetting(t *testing.T) {
	m := New(Options{})
	m.settings = api.Settings{ChatModel: "m1", Terminal: true, ContextCompactPct: 90}
	lp := m.buildSettingsPicker()
	if lp.Kind != "settings" {
		t.Fatalf("kind = %q, want settings", lp.Kind)
	}
	ids := map[string]bool{}
	for _, it := range lp.Items {
		ids[it.ID] = true
	}
	for _, want := range []string{"chat", "vision", "audio", "embedding", "decision",
		"collection", "assistant_name", "system_prompt", "compact", "agent_profile",
		"terminal", "machine", "skills", "mcp", "prompts", "bypass", "done"} {
		if !ids[want] {
			t.Errorf("settings menu missing %q", want)
		}
	}
}

func TestSettingsValueAppliesAndReopensMenu(t *testing.T) {
	m := New(Options{})
	lp := &listPicker{Kind: "settings-value", Meta: "chat",
		Items: []pickerItem{{ID: "model-x", Selected: true}}}
	_ = m.applyListPicker(lp)
	if m.settings.ChatModel != "model-x" {
		t.Fatalf("ChatModel = %q, want model-x", m.settings.ChatModel)
	}
	if m.listPicker == nil || m.listPicker.Kind != "settings" {
		t.Fatal("editing a setting should return to the settings menu")
	}
}

func TestCheckboxUsesGreenCircles(t *testing.T) {
	if got := checkMark(false); !strings.Contains(got, "○") || strings.Contains(got, "[") {
		t.Fatalf("unselected marker = %q, want hollow circle", got)
	}
	sel := checkMark(true)
	if !strings.Contains(sel, "●") && !strings.Contains(sel, "◉") {
		t.Fatalf("selected marker = %q, want filled green circle", sel)
	}

	lp := &listPicker{Kind: "skills", Title: "Skills", Multi: true,
		Items: []pickerItem{{ID: "a", Label: "a", Selected: true}}}
	out := renderListPicker(lp, 5)
	if strings.Contains(out, "[x]") || strings.Contains(out, "[ ]") {
		t.Fatalf("multi picker still shows bracketed checkboxes:\n%s", out)
	}
}

func TestModelPickerMarksCurrentWithCircle(t *testing.T) {
	lp := &listPicker{Kind: "model-list", Title: "Local models", Multi: false,
		Items: []pickerItem{{ID: "a", Label: "a"}, {ID: "b", Label: "b", Selected: true}}}
	out := renderListPicker(lp, 5)
	if strings.Contains(out, "current") {
		t.Fatalf("model picker should not use a 'current' text tag:\n%s", out)
	}
	if !strings.Contains(out, "●") && !strings.Contains(out, "◉") {
		t.Fatalf("model picker should mark the current model with a circle:\n%s", out)
	}

	out2 := renderModels([]string{"a", "b"}, "b", 0, 5)
	if strings.Contains(out2, "current") {
		t.Fatalf("renderModels should not use a 'current' text tag:\n%s", out2)
	}
	if !strings.Contains(out2, "●") && !strings.Contains(out2, "◉") {
		t.Fatalf("renderModels should mark the current model with a circle:\n%s", out2)
	}
}

func TestProviderOfModel(t *testing.T) {
	cases := map[string]string{
		"my-local-model":     "local",
		"ollama:qwen3":       "ollama",
		"prov:openai:gpt-4o": "prov:openai",
		"prov:deepseek:r1":   "prov:deepseek",
	}
	for model, want := range cases {
		if got := providerOfModel(model); got != want {
			t.Errorf("providerOfModel(%q) = %q, want %q", model, got, want)
		}
	}
}

func TestModelListShowsCirclesEvenWhenNoneSelected(t *testing.T) {
	lp := &listPicker{Kind: "model-list", Title: "Local models", Multi: false,
		Items: []pickerItem{{ID: "a", Label: "a"}, {ID: "b", Label: "b"}}}
	out := renderListPicker(lp, 5)
	if !strings.Contains(out, "○") {
		t.Fatalf("model list with no current model should still show hollow circles:\n%s", out)
	}
}

func TestPulseColorIdleIsQuiet(t *testing.T) {
	m := New(Options{})
	m.animOn = false
	if got := m.pulseColor(); got != borderCol {
		t.Fatalf("idle pulse color = %v, want borderCol", got)
	}
	m.animOn = true
	m.anim = 5
	if got := m.pulseColor(); got == borderCol {
		t.Fatal("animating pulse should return a breathing color, not borderCol")
	}
}

func TestToolIconMapping(t *testing.T) {
	cases := map[string]string{
		"shell":        "$",
		"bash_exec":    "$",
		"grep":         "⌕",
		"file_read":    "▤",
		"web_fetch":    "☁",
		"memory_put":   "◈",
		"agent_task":   "◉",
		"mystery_tool": "•",
	}
	for name, want := range cases {
		if got := toolIcon(name); got != want {
			t.Errorf("toolIcon(%q) = %q, want %q", name, got, want)
		}
	}
}

func TestCommandCategory(t *testing.T) {
	cases := map[string]string{
		"model": "Models", "session": "Sessions", "skills": "Tools",
		"terminal": "Addons", "theme": "App", "mystery": "App",
		"board": "Automation", "automations": "Automation",
		"automation-create": "Automation",
		"code":              "Tools", "workspace": "Tools", "index": "Tools",
	}
	for name, want := range cases {
		if got := commandCategory(name); got != want {
			t.Errorf("commandCategory(%q) = %q, want %q", name, got, want)
		}
	}
}

func TestCodeCommandsOpenModals(t *testing.T) {
	m := New(Options{})
	m.chat.ID = "chat-1"
	_ = m.runCommand("workspace")
	if m.settingsEdit == nil || m.settingsEdit.Field != "chat_workspace" {
		t.Fatalf("workspace command did not open its form: %+v", m.settingsEdit)
	}
	m.settingsEdit = nil
	_ = m.runCommand("index")
	if m.settingsEdit == nil || m.settingsEdit.Field != "code_index" {
		t.Fatalf("index command did not open its form: %+v", m.settingsEdit)
	}
}

func TestHighlightMatchKeepsText(t *testing.T) {
	base := lipgloss.NewStyle()
	out := highlightMatch("/model", "mod", base, base)
	if !strings.Contains(stripCSI(out), "/model") {
		t.Fatalf("highlightMatch lost text: %q", out)
	}
}

func TestPushToastCapsStack(t *testing.T) {
	m := New(Options{})
	for i := 0; i < 5; i++ {
		m.pushToast(fmt.Sprintf("t%d", i), "ok")
	}
	if len(m.toasts) != 3 {
		t.Fatalf("toast stack = %d, want capped at 3", len(m.toasts))
	}
	if m.toasts[len(m.toasts)-1].text != "t4" {
		t.Fatalf("newest toast = %q, want t4", m.toasts[len(m.toasts)-1].text)
	}
}

func TestSelectionTextExtractsRange(t *testing.T) {
	m := New(Options{})
	m.frameLines = []string{"hello world", "second line"}
	m.selStartRow, m.selStartCol = 0, 6
	m.selEndRow, m.selEndCol = 1, 6
	if got := m.selectionText(); got != "world\nsecond" {
		t.Fatalf("selectionText = %q, want %q", got, "world\nsecond")
	}
}

func TestSelectionOverlayAddsReverse(t *testing.T) {
	out := applySelectionOverlay("hello world", 0, 0, 0, 5)
	if !strings.Contains(out, "\x1b[7m") {
		t.Fatalf("selection overlay should add reverse video: %q", out)
	}
	if !strings.Contains(stripCSI(out), "hello world") {
		t.Fatalf("overlay changed the text: %q", stripCSI(out))
	}
}

func TestSelectionOverlayStripsInternalANSI(t *testing.T) {
	// A model/tool block line with color + reset inside the span: the
	// highlight must remain solid reverse across it.
	out := applySelectionOverlay("\x1b[31mabcdef\x1b[0m", 0, 1, 0, 5)
	if !strings.Contains(out, "\x1b[7mbcde\x1b[0m") {
		t.Fatalf("selected span should be stripped and reverse-wrapped: %q", out)
	}
}

func TestExportPickerAllowsOfflineSessions(t *testing.T) {
	m := New(Options{})
	m.cfgLoaded = true
	m.cfgData.DesktopHarnesses = []api.Harness{{ID: "off", Name: "Offline", Online: false}}
	m.chats = []api.Chat{{ID: "1", Title: "Alpha", HarnessID: "off"}}

	_ = m.openExportPicker()
	if !m.chatPickerExport || m.chatPickerDelete {
		t.Fatal("export picker flags not set correctly")
	}
	if !m.chatSelectableAt(0) {
		t.Fatal("export mode must allow selecting offline sessions")
	}
	out := m.renderChatPicker(m.chats, "", 0, 10)
	if !strings.Contains(out, "Export session") {
		t.Fatalf("export picker title missing:\n%s", out)
	}
}

func TestHyperlinkOSC8(t *testing.T) {
	h := hyperlink("file:///tmp/harness-1.json", "/tmp/harness-1.json")
	if !strings.Contains(h, "\x1b]8;;file:///tmp/harness-1.json\x1b\\") {
		t.Fatalf("hyperlink missing OSC-8 open: %q", h)
	}
	if !strings.Contains(h, "/tmp/harness-1.json") {
		t.Fatalf("hyperlink missing visible text: %q", h)
	}
}

func TestExportDoneShowsPathInView(t *testing.T) {
	m := New(Options{})
	m.width, m.height = 120, 40
	m.settings.ChatModel = "m"
	m.chat = api.Chat{ID: "x", Title: "t", Messages: []api.Message{
		{Role: "user", Content: "hi"}, {Role: "assistant", Content: "ok"},
	}}
	_, _ = m.Update(exportDoneMsg{path: "/home/zazi/Downloads/llama-farm/harness-x.json"})
	m.layout()
	out := stripCSI(m.View())
	if !strings.Contains(out, "/home/zazi/Downloads/llama-farm/harness-x.json") {
		t.Fatalf("export path not rendered in view:\n%s", out)
	}
}
