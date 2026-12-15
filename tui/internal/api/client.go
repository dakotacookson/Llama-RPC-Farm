package api

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand"
	"net"
	"net/http"
	"net/http/cookiejar"
	"net/url"
	"strconv"
	"strings"
	"time"
)

type Client struct {
	Base      string
	Key       string
	HTTP      *http.Client
	PinSHA256 string
	AllowHTTP bool
	OnTLSPin  func(string)
}

type HTTPError struct {
	Status     int
	Msg        string
	RetryAfter time.Duration
}

func (e *HTTPError) Error() string { return fmt.Sprintf("HTTP %d: %s", e.Status, e.Msg) }

type SavedCookie struct {
	Name    string    `json:"name"`
	Value   string    `json:"value"`
	Path    string    `json:"path,omitempty"`
	Domain  string    `json:"domain,omitempty"`
	Expires time.Time `json:"expires,omitempty"`
	Secure  bool      `json:"secure,omitempty"`
}

func New(base, key string) *Client {
	jar, _ := cookiejar.New(nil)
	return &Client{
		Base: strings.TrimRight(base, "/"),
		Key:  strings.TrimSpace(key),
		HTTP: &http.Client{Jar: jar, Timeout: 0},
	}
}

func normalizePin(pin string) string {
	pin = strings.ToLower(strings.TrimSpace(pin))
	pin = strings.ReplaceAll(pin, ":", "")
	pin = strings.ReplaceAll(pin, " ", "")
	return pin
}

func (c *Client) SetTLSPin(pin string) {
	c.PinSHA256 = normalizePin(pin)
	tr := http.DefaultTransport.(*http.Transport).Clone()
	tlsCfg := &tls.Config{MinVersion: tls.VersionTLS12}
	u, _ := url.Parse(c.Base)
	https := u != nil && strings.EqualFold(u.Scheme, "https")
	if c.PinSHA256 != "" || https {
		tlsCfg.InsecureSkipVerify = true
		tlsCfg.VerifyPeerCertificate = func(rawCerts [][]byte, _ [][]*x509.Certificate) error {
			if len(rawCerts) == 0 {
				return errors.New("TLS server returned no certificate")
			}
			sum := sha256.Sum256(rawCerts[0])
			got := hex.EncodeToString(sum[:])
			if c.PinSHA256 == "" {
				c.PinSHA256 = got
				if c.OnTLSPin != nil {
					c.OnTLSPin(got)
				}
				return nil
			}
			if got != c.PinSHA256 {
				return fmt.Errorf("TLS certificate fingerprint mismatch: got %s", got)
			}
			return nil
		}
	}
	tr.TLSClientConfig = tlsCfg
	c.HTTP.Transport = tr
}

func (c *Client) TLSPin() string { return c.PinSHA256 }

func isLoopbackHost(host string) bool {
	h := strings.Trim(host, "[]")
	if strings.EqualFold(h, "localhost") {
		return true
	}
	ip := net.ParseIP(h)
	return ip != nil && ip.IsLoopback()
}

func (c *Client) checkTransport() error {
	u, err := url.Parse(c.Base)
	if err != nil {
		return err
	}
	if strings.EqualFold(u.Scheme, "http") && !isLoopbackHost(u.Hostname()) && !c.AllowHTTP {
		return errors.New("plain HTTP is disabled for non-loopback hosts; use HTTPS with --pin-sha256, or pass --allow-http for a trusted LAN")
	}
	return nil
}

func (c *Client) do(ctx context.Context, method, path string, body any, accept string) (*http.Response, error) {
	if err := c.checkTransport(); err != nil {
		return nil, err
	}
	var r io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		r = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.Base+path, r)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", accept)
	req.Header.Set("User-Agent", "llama-harness-tui/1")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if c.Key != "" {
		req.Header.Set("Authorization", "Bearer "+c.Key)
	}
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return nil, fmt.Errorf("cannot reach %s: %w", c.Base, err)
	}
	if resp.StatusCode >= 400 {
		defer resp.Body.Close()
		raw, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
		var j struct {
			Detail any `json:"detail"`
		}
		_ = json.Unmarshal(raw, &j)
		msg := strings.TrimSpace(string(raw))
		if j.Detail != nil {
			msg = fmt.Sprint(j.Detail)
		}
		return nil, &HTTPError{Status: resp.StatusCode, Msg: msg,
			RetryAfter: parseRetryAfter(resp.Header.Get("Retry-After"))}
	}
	return resp, nil
}

func parseRetryAfter(v string) time.Duration {
	v = strings.TrimSpace(v)
	if v == "" {
		return 0
	}
	if secs, err := strconv.Atoi(v); err == nil && secs > 0 {
		return time.Duration(secs) * time.Second
	}
	if t, err := http.ParseTime(v); err == nil {
		if d := time.Until(t); d > 0 {
			return d
		}
	}
	return 0
}

func retryableStatus(status int) bool {
	switch status {
	case http.StatusTooManyRequests, http.StatusInternalServerError,
		http.StatusBadGateway, http.StatusServiceUnavailable,
		http.StatusGatewayTimeout:
		return true
	}
	return false
}

// retryDelay returns a bounded, jittered exponential backoff. A server
// Retry-After is honored but capped so a bad header can't stall the TUI.
func retryDelay(attempt int, retryAfter time.Duration) time.Duration {
	if retryAfter > 0 {
		if retryAfter > 30*time.Second {
			retryAfter = 30 * time.Second
		}
		return retryAfter
	}
	if attempt < 0 {
		attempt = 0
	}
	base := 400 * time.Millisecond
	if attempt > 0 {
		base = time.Duration(400*(1<<uint(attempt))) * time.Millisecond
	}
	if base > 8*time.Second {
		base = 8 * time.Second
	}
	jitter := time.Duration(rand.Int63n(int64(base/2) + 1))
	return base + jitter
}

func sleepCtx(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}

// transient reports whether an error is worth retrying on a safe request.
func transient(err error) bool {
	if err == nil {
		return false
	}
	var he *HTTPError
	if errors.As(err, &he) {
		return retryableStatus(he.Status)
	}
	// Permanent configuration/security failures won't heal with time.
	msg := err.Error()
	for _, permanent := range []string{
		"plain HTTP is disabled", "certificate", "x509", "TLS",
	} {
		if strings.Contains(msg, permanent) {
			return false
		}
	}
	return true
}

// Get retries transient failures (network blips, 429, 5xx) on safe reads.
// Mutations are never auto-retried here to avoid duplicate side effects.
func (c *Client) Get(ctx context.Context, path string, out any) error {
	const maxAttempts = 4
	var last error
	for attempt := 0; attempt < maxAttempts; attempt++ {
		resp, err := c.do(ctx, http.MethodGet, path, nil, "application/json")
		if err == nil {
			defer resp.Body.Close()
			return json.NewDecoder(resp.Body).Decode(out)
		}
		last = err
		if attempt == maxAttempts-1 || ctx.Err() != nil || !transient(err) {
			return err
		}
		var he *HTTPError
		var after time.Duration
		if errors.As(err, &he) {
			after = he.RetryAfter
		}
		if err := sleepCtx(ctx, retryDelay(attempt, after)); err != nil {
			return last
		}
	}
	return last
}

func (c *Client) Post(ctx context.Context, path string, body, out any) error {
	resp, err := c.do(ctx, http.MethodPost, path, body, "application/json")
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if out == nil {
		_, _ = io.Copy(io.Discard, resp.Body)
		return nil
	}
	return json.NewDecoder(resp.Body).Decode(out)
}

func (c *Client) Put(ctx context.Context, path string, body, out any) error {
	resp, err := c.do(ctx, http.MethodPut, path, body, "application/json")
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if out == nil {
		_, _ = io.Copy(io.Discard, resp.Body)
		return nil
	}
	return json.NewDecoder(resp.Body).Decode(out)
}

func (c *Client) Delete(ctx context.Context, path string, out any) error {
	resp, err := c.do(ctx, http.MethodDelete, path, nil, "application/json")
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if out == nil {
		_, _ = io.Copy(io.Discard, resp.Body)
		return nil
	}
	return json.NewDecoder(resp.Body).Decode(out)
}

func (c *Client) SaveCookies() []SavedCookie {
	u, err := url.Parse(c.Base)
	if err != nil || c.HTTP.Jar == nil {
		return nil
	}
	var out []SavedCookie
	for _, ck := range c.HTTP.Jar.Cookies(u) {
		out = append(out, SavedCookie{Name: ck.Name, Value: ck.Value,
			Path: ck.Path, Domain: ck.Domain, Expires: ck.Expires,
			Secure: ck.Secure})
	}
	return out
}

func (c *Client) LoadCookies(in []SavedCookie) {
	u, err := url.Parse(c.Base)
	if err != nil || c.HTTP.Jar == nil {
		return
	}
	for _, s := range in {
		c.HTTP.Jar.SetCookies(u, []*http.Cookie{{
			Name: s.Name, Value: s.Value, Path: s.Path, Domain: s.Domain,
			Expires: s.Expires, Secure: s.Secure,
		}})
	}
}

func (c *Client) Login(ctx context.Context, user, pass string) error {
	var out map[string]any
	return c.Post(ctx, "/api/auth/login", map[string]any{"username": user, "password": pass}, &out)
}

func (c *Client) MyKey(ctx context.Context) (string, error) {
	var out map[string]any
	if err := c.Get(ctx, "/api/auth/my-key", &out); err != nil {
		return "", err
	}
	key, _ := out["key"].(string)
	return strings.TrimSpace(key), nil
}

// ErrStreamTruncated means the server closed the SSE stream before sending
// its terminal "[DONE]" marker — a dropped connection, proxy cut, or restart.
var ErrStreamTruncated = errors.New("stream ended before completion (connection dropped)")

func (c *Client) Stream(ctx context.Context, path string, body any, onEvent func(map[string]any) error) error {
	resp, err := c.do(ctx, http.MethodPost, path, body, "text/event-stream")
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	sc := bufio.NewScanner(resp.Body)
	sc.Buffer(make([]byte, 64*1024), 8*1024*1024)
	sawDone := false
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" || strings.HasPrefix(line, ":") {
			continue
		}
		if !strings.HasPrefix(line, "data:") {
			continue
		}
		payload := strings.TrimSpace(strings.TrimPrefix(line, "data:"))
		if payload == "[DONE]" {
			sawDone = true
			break
		}
		if payload == "" {
			continue
		}
		var ev map[string]any
		if err := json.Unmarshal([]byte(payload), &ev); err != nil {
			continue
		}
		isFinal := false
		if _, ok := ev["final"]; ok {
			isFinal = true
		}
		if t, _ := ev["type"].(string); t == "done" {
			isFinal = true
		}
		if err := onEvent(ev); err != nil {
			return err
		}
		if isFinal {
			// `final` is the server's structured terminal frame; `[DONE]`
			// normally follows, but a read boundary/close must not make the
			// completed turn look truncated.
			sawDone = true
			break
		}
	}
	if err := sc.Err(); err != nil {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		return err
	}
	if !sawDone {
		return ErrStreamTruncated
	}
	return nil
}

// EventStream follows the farm's settings/chat/notification SSE channel.
func (c *Client) EventStream(ctx context.Context, onEvent func(map[string]any), onConnect func()) error {
	return c.EventStreamPath(ctx, "/api/assistant/settings/stream", onEvent, onConnect)
}

// EventStreamPath follows any farm SSE GET endpoint. onConnect (optional) runs
// once the server confirms the stream with its ": connected" preface.
func (c *Client) EventStreamPath(ctx context.Context, path string, onEvent func(map[string]any), onConnect func()) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.Base+path, nil)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "text/event-stream")
	req.Header.Set("User-Agent", "llama-harness-tui/1")
	if c.Key != "" {
		req.Header.Set("Authorization", "Bearer "+c.Key)
	}
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		raw, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
		return &HTTPError{Status: resp.StatusCode, Msg: strings.TrimSpace(string(raw))}
	}
	sc := bufio.NewScanner(resp.Body)
	sc.Buffer(make([]byte, 64*1024), 4*1024*1024)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if strings.HasPrefix(line, ":") {
			if strings.Contains(line, "connected") && onConnect != nil {
				onConnect()
			}
			continue
		}
		if !strings.HasPrefix(line, "data:") {
			continue
		}
		payload := strings.TrimSpace(strings.TrimPrefix(line, "data:"))
		if payload == "" {
			continue
		}
		var ev map[string]any
		if json.Unmarshal([]byte(payload), &ev) == nil {
			onEvent(ev)
		}
	}
	return sc.Err()
}

func (c *Client) RawArtifact(ctx context.Context, method, path string, body any) ([]byte, error) {
	resp, err := c.do(ctx, method, path, body, "*/*")
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	return io.ReadAll(resp.Body)
}

func (c *Client) SearchChats(ctx context.Context, q string) ([]Chat, error) {
	var out []Chat
	p := "/api/assistant/sessions/search?q=" + url.QueryEscape(q)
	err := c.Get(ctx, p, &out)
	return out, err
}

var ErrStopped = errors.New("stream stopped")
