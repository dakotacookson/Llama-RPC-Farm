package api

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/cookiejar"
	"net/url"
	"strings"
	"time"
)

type Client struct {
	Base string
	Key  string
	HTTP *http.Client
}

type HTTPError struct {
	Status int
	Msg    string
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

func (c *Client) do(ctx context.Context, method, path string, body any, accept string) (*http.Response, error) {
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
		return nil, &HTTPError{Status: resp.StatusCode, Msg: msg}
	}
	return resp, nil
}

func (c *Client) Get(ctx context.Context, path string, out any) error {
	resp, err := c.do(ctx, http.MethodGet, path, nil, "application/json")
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	return json.NewDecoder(resp.Body).Decode(out)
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

func (c *Client) Stream(ctx context.Context, path string, body any, onEvent func(map[string]any) error) error {
	resp, err := c.do(ctx, http.MethodPost, path, body, "text/event-stream")
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	sc := bufio.NewScanner(resp.Body)
	sc.Buffer(make([]byte, 64*1024), 8*1024*1024)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" || strings.HasPrefix(line, ":") {
			continue
		}
		if !strings.HasPrefix(line, "data:") {
			continue
		}
		payload := strings.TrimSpace(strings.TrimPrefix(line, "data:"))
		if payload == "" || payload == "[DONE]" {
			if payload == "[DONE]" {
				return nil
			}
			continue
		}
		var ev map[string]any
		if err := json.Unmarshal([]byte(payload), &ev); err != nil {
			continue
		}
		if err := onEvent(ev); err != nil {
			return err
		}
	}
	return sc.Err()
}

// EventStream follows the farm's settings/chat/notification SSE channel.
func (c *Client) EventStream(ctx context.Context, onEvent func(map[string]any)) error {
	return c.EventStreamPath(ctx, "/api/assistant/settings/stream", onEvent)
}

// EventStreamPath follows any farm SSE GET endpoint.
func (c *Client) EventStreamPath(ctx context.Context, path string, onEvent func(map[string]any)) error {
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
