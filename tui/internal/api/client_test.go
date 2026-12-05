package api

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
)

func TestGetRetriesTransientStatus(t *testing.T) {
	var calls int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := atomic.AddInt32(&calls, 1)
		if n < 3 {
			w.WriteHeader(http.StatusServiceUnavailable)
			_, _ = w.Write([]byte(`{"detail":"warming up"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	defer srv.Close()

	c := New(srv.URL, "")
	var out struct {
		OK bool `json:"ok"`
	}
	if err := c.Get(context.Background(), "/api/version", &out); err != nil {
		t.Fatalf("Get returned error after transient failures: %v", err)
	}
	if !out.OK {
		t.Fatal("decoded response body missing")
	}
	if got := atomic.LoadInt32(&calls); got < 3 {
		t.Fatalf("expected retries (>=3 calls), got %d", got)
	}
}

func TestGetDoesNotRetryClientError(t *testing.T) {
	var calls int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		w.WriteHeader(http.StatusBadRequest)
		_, _ = w.Write([]byte(`{"detail":"bad request"}`))
	}))
	defer srv.Close()

	c := New(srv.URL, "")
	var out map[string]any
	err := c.Get(context.Background(), "/api/version", &out)
	if err == nil {
		t.Fatal("expected an error for HTTP 400")
	}
	var he *HTTPError
	if !errors.As(err, &he) || he.Status != http.StatusBadRequest {
		t.Fatalf("error = %v, want HTTPError 400", err)
	}
	if got := atomic.LoadInt32(&calls); got != 1 {
		t.Fatalf("client errors must not retry; got %d calls", got)
	}
}

func TestStreamDetectsTruncation(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = w.Write([]byte("data: {\"choices\":[{\"delta\":{\"content\":\"hi\"}}]}\n\n"))
		// Deliberately no [DONE] terminal frame.
	}))
	defer srv.Close()

	c := New(srv.URL, "")
	err := c.Stream(context.Background(), "/api/assistant/chat", map[string]any{},
		func(ev map[string]any) error { return nil })
	if err != ErrStreamTruncated {
		t.Fatalf("Stream error = %v, want ErrStreamTruncated", err)
	}
}

func TestStreamCompletesOnDone(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = w.Write([]byte("data: {\"choices\":[{\"delta\":{\"content\":\"hi\"}}]}\n\n"))
		_, _ = w.Write([]byte("data: [DONE]\n\n"))
	}))
	defer srv.Close()

	c := New(srv.URL, "")
	var got int
	err := c.Stream(context.Background(), "/api/assistant/chat", map[string]any{},
		func(ev map[string]any) error { got++; return nil })
	if err != nil {
		t.Fatalf("Stream returned error on [DONE]: %v", err)
	}
	if got != 1 {
		t.Fatalf("events=%d, want 1", got)
	}
}

func TestTransientSkipsPermanentTLSFailures(t *testing.T) {
	for _, msg := range []string{
		"TLS certificate fingerprint mismatch: got abc",
		"x509: certificate signed by unknown authority",
		"plain HTTP is disabled for non-loopback hosts",
	} {
		if transient(errors.New(msg)) {
			t.Fatalf("transient(%q) = true, want false", msg)
		}
	}
	if !transient(errors.New("dial tcp: connection refused")) {
		t.Fatal("connection refused should be retryable")
	}
}

func TestRetryAfterParsed(t *testing.T) {
	if d := parseRetryAfter("2"); d.Seconds() != 2 {
		t.Fatalf("parseRetryAfter(2)=%v, want 2s", d)
	}
	if d := parseRetryAfter(""); d != 0 {
		t.Fatalf("parseRetryAfter(empty)=%v, want 0", d)
	}
	if d := parseRetryAfter("not-a-date"); d != 0 {
		t.Fatalf("parseRetryAfter(garbage)=%v, want 0", d)
	}
}
