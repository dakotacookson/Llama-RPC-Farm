package ui

import (
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/dakotacookson/llama-rpc-farm/tui/internal/api"
)

func TestEventsBackoffGrowsAndCaps(t *testing.T) {
	m := New(Options{})
	var prev = m.nextEventsBackoff()
	if prev <= 0 {
		t.Fatalf("first backoff = %v, want > 0", prev)
	}
	var max time.Duration
	for i := 0; i < 20; i++ {
		d := m.nextEventsBackoff()
		if d <= 0 {
			t.Fatalf("backoff at step %d = %v, want > 0", i, d)
		}
		if d > 45*time.Second {
			t.Fatalf("backoff %v exceeds cap+jitter window", d)
		}
		if d > max {
			max = d
		}
	}
	// Jitter makes individual steps non-monotonic, but growth must reach the
	// capped range after several attempts.
	if max < 20*time.Second {
		t.Fatalf("backoff never grew toward the cap; max=%v", max)
	}
	_ = prev
}

func TestErrHintClassifiesTransient(t *testing.T) {
	cases := []struct {
		err  error
		want string
	}{
		{&api.HTTPError{Status: 401}, "sign in required"},
		{&api.HTTPError{Status: 429}, "rate limited — retry shortly"},
		{&api.HTTPError{Status: 502}, "farm error — ctrl+r retries"},
		{api.ErrStreamTruncated, "connection dropped — /retry resends"},
		{errors.New("cannot reach https://farm"), "farm unreachable — live sync reconnects automatically"},
	}
	for _, tc := range cases {
		if got := errHintFor(tc.err); got != tc.want {
			t.Fatalf("errHintFor(%v) = %q, want %q", tc.err, got, tc.want)
		}
	}
}

func TestOutboxLoadsAndPersists(t *testing.T) {
	var saved string
	m := New(Options{
		LoadOutbox: func() string { return "interrupted prompt" },
		SaveOutbox: func(s string) { saved = s },
	})
	if m.retryText != "interrupted prompt" {
		t.Fatalf("retryText = %q, want loaded outbox", m.retryText)
	}
	m.persistOutbox("next prompt")
	if saved != "next prompt" {
		t.Fatalf("SaveOutbox got %q", saved)
	}
}

func TestRetryCommandListed(t *testing.T) {
	for _, c := range localCommands {
		if c.Name == "retry" {
			return
		}
	}
	t.Fatal("/retry is missing from the command palette")
}

func TestStreamRetryable(t *testing.T) {
	if !streamRetryable(api.ErrStreamTruncated) {
		t.Fatal("truncated stream should be retryable")
	}
	if !streamRetryable(errors.New("timeout waiting for farm")) {
		t.Fatal("timeout should be retryable")
	}
	if streamRetryable(errors.New("HTTP 401: unauthorized")) {
		t.Fatal("auth errors must not be retried")
	}
}

func TestOrderedSegmentsPreservesChronology(t *testing.T) {
	segs := []api.Segment{
		{Type: "text", Text: "I'll start by pulling the docs."},
		{Type: "tool", Name: "run_terminal"},
		{Type: "text", Text: "Done."},
	}
	got := orderedSegments(segs)
	if len(got) != 3 || got[0].Type != "text" || got[1].Type != "tool" || got[2].Text != "Done." {
		t.Fatalf("segment order changed: %+v", got)
	}
}

func TestToolBlockGroupsCallsWithCounts(t *testing.T) {
	m := New(Options{})
	m.toolOpen = map[string]bool{}
	out := m.renderToolBlock("group", []api.Tool{
		{Name: "run_terminal", Output: "ok"},
		{Name: "run_terminal", Output: "ok"},
		{Name: "read", Output: "ok"},
	}, 80)
	if !strings.Contains(out, "3 tool calls") {
		t.Fatalf("grouped label missing count: %q", out)
	}
	if !strings.Contains(out, "run_terminal ×2") {
		t.Fatalf("grouped label missing repeat count: %q", out)
	}
	if strings.Count(out, "\n") != 0 {
		t.Fatalf("collapsed group should be one line, got %q", out)
	}
	m.toolOpen["group"] = true
	expanded := m.renderToolBlock("group", []api.Tool{
		{Name: "run_terminal", Args: "go test ./...", Output: "ok"},
		{Name: "read", Args: "main.go", Output: "ok"},
	}, 80)
	if lines := strings.Count(expanded, "\n"); lines != 2 {
		t.Fatalf("expanded group should be one line per call, got %d: %q", lines, expanded)
	}
}

func TestToolBlockRunningUsesAnimatedState(t *testing.T) {
	m := New(Options{})
	m.toolOpen = map[string]bool{}
	m.animOn = true
	m.anim = 1
	out := m.renderToolBlock("group", []api.Tool{{Name: "run_terminal"}}, 80)
	if !strings.Contains(out, "running") {
		t.Fatalf("running group missing state: %q", out)
	}
	if !strings.Contains(out, agentSpinnerFrames[1]) {
		t.Fatalf("running group missing animated spinner: %q", out)
	}
	if !strings.Contains(out, "▍") {
		t.Fatalf("running group missing accent rail: %q", out)
	}
}

func TestStaleTodosFetchIsIgnored(t *testing.T) {
	m := New(Options{})
	m.chat.ID = "chat-b"
	m.todos = []api.Todo{{Content: "current", Status: "pending"}}
	model, _ := m.Update(todosMsg{
		chatID: "chat-a",
		todos:  []api.Todo{{Content: "stale", Status: "completed"}},
	})
	got := model.(*Model)
	if len(got.todos) != 1 || got.todos[0].Content != "current" {
		t.Fatalf("stale todo fetch overwrote current chat: %+v", got.todos)
	}
}

func TestTodoPanelDoesNotCapAtEight(t *testing.T) {
	m := New(Options{})
	m.todos = nil
	for i := 1; i <= 12; i++ {
		m.todos = append(m.todos, api.Todo{
			Content: fmt.Sprintf("task-%02d", i), Status: "pending"})
	}
	out := m.renderInfoPanel(40)
	if !strings.Contains(out, "task-12") {
		t.Fatalf("todo panel dropped tasks after eight: %q", out)
	}
	if !strings.Contains(out, "task-09") {
		t.Fatalf("todo panel dropped ninth task: %q", out)
	}
}

func TestWrapPlainKeepsFullTodoText(t *testing.T) {
	got := wrapPlain("a long task that must wrap instead of being clipped", 18)
	if len(got) < 2 {
		t.Fatalf("expected wrapped lines, got %q", got)
	}
	if joined := strings.Join(got, " "); joined != "a long task that must wrap instead of being clipped" {
		t.Fatalf("wrap lost text: %q", joined)
	}
}

func TestClosedToolGroupStaysClosedOnNewCall(t *testing.T) {
	m := New(Options{})
	m.toolOpen = map[string]bool{}
	m.toolSeen = map[string]bool{}
	first := m.renderToolBlock("g", []api.Tool{{Name: "run_terminal"}}, 80)
	if !strings.Contains(first, "▾") {
		t.Fatalf("running group did not auto-open once: %q", first)
	}
	// Simulate the user collapsing the group, then another call arrives.
	m.toolOpen["g"] = false
	next := m.renderToolBlock("g", []api.Tool{
		{Name: "run_terminal"}, {Name: "read"},
	}, 80)
	if strings.Contains(next, "▾") {
		t.Fatalf("new call forced a closed group open: %q", next)
	}
	if strings.Count(next, "\n") != 0 {
		t.Fatalf("closed group rendered expanded rows: %q", next)
	}
}

func TestQueuedToolIsNotRunning(t *testing.T) {
	if toolRunning(api.Tool{Name: "run_terminal", Status: "queued"}) {
		t.Fatal("queued tool must not render as running")
	}
	if !toolRunning(api.Tool{Name: "run_terminal", Status: "running"}) {
		t.Fatal("running tool must render as running")
	}
}

func TestToolWithOutputIsNotRunning(t *testing.T) {
	if toolRunning(api.Tool{Name: "read", Status: "running", Output: "done"}) {
		t.Fatal("tool with output must not render as running")
	}
}

func TestStreamEventsDropOutOfOrderSeq(t *testing.T) {
	m := New(Options{})
	m.handleStreamEvent(map[string]any{"seq": float64(5)})
	m.handleStreamEvent(map[string]any{"seq": float64(4), "error": "stale"})
	if m.err != "" {
		t.Fatalf("stale event applied: %q", m.err)
	}
	m.handleStreamEvent(map[string]any{"seq": float64(6)})
	if m.lastSeq != 6 {
		t.Fatalf("lastSeq = %d, want 6", m.lastSeq)
	}
}

func TestReasoningStreamsIntoOrderedSegments(t *testing.T) {
	m := New(Options{})
	m.chat.Messages = []api.Message{{Role: "assistant"}}
	m.curIndex = 0
	m.appendReasoning("first")
	m.handleStreamEvent(map[string]any{"reasoning_start": map[string]any{}})
	m.appendReasoning("second")
	segs := m.chat.Messages[0].Segments
	if len(segs) != 1 || segs[0].Type != "reasoning" {
		t.Fatalf("reasoning segments = %#v", segs)
	}
	if !strings.Contains(segs[0].Text, "<!-- thinking-block -->") {
		t.Fatalf("reasoning rounds not separated: %q", segs[0].Text)
	}
}
