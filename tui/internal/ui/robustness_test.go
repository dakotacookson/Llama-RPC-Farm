package ui

import (
	"errors"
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
