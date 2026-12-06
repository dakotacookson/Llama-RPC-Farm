package ui

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"errors"
	"strings"
	"testing"

	tea "github.com/charmbracelet/bubbletea"
)

func key(s string) tea.KeyMsg {
	switch s {
	case "enter":
		return tea.KeyMsg{Type: tea.KeyEnter}
	case "esc":
		return tea.KeyMsg{Type: tea.KeyEsc}
	case "down":
		return tea.KeyMsg{Type: tea.KeyDown}
	case "tab":
		return tea.KeyMsg{Type: tea.KeyTab}
	}
	return tea.KeyMsg{Type: tea.KeyRunes, Runes: []rune(s)}
}

func TestFirstRunOpensStartModePicker(t *testing.T) {
	m := New(Options{FirstRun: true})
	if m.listPicker == nil || m.listPicker.Kind != "start-mode" {
		t.Fatalf("first run should open the start-mode picker, got %+v", m.listPicker)
	}
	ids := []string{}
	for _, it := range m.listPicker.Items {
		ids = append(ids, it.ID)
	}
	if strings.Join(ids, ",") != "local,connect" {
		t.Fatalf("start-mode items = %v, want local,connect", ids)
	}
	// first run must not hit the (unconfigured) farm before a choice
	if m.Init() == nil {
		t.Fatal("Init should still return the animation cmd")
	}
}

func TestNoFirstRunPickerWhenConfigured(t *testing.T) {
	m := New(Options{URL: "https://farm.example:8199"})
	if m.listPicker != nil {
		t.Fatalf("configured start should not show a picker: %+v", m.listPicker)
	}
}

func TestStartModeConnectOpensOptionalLogin(t *testing.T) {
	m := New(Options{FirstRun: true})
	m.listPicker.Cursor = 1 // Connect to a farm
	m.handleKey(key("enter"))
	if !m.loginNeeded || !m.loginOptional {
		t.Fatalf("connect should open the login screen (needed=%v optional=%v)",
			m.loginNeeded, m.loginOptional)
	}
	// Esc returns to the first-run choice instead of quitting
	_, cmd := m.handleKey(key("esc"))
	if cmd != nil {
		if _, quit := cmd().(tea.QuitMsg); quit {
			t.Fatal("Esc on an optional login must not quit")
		}
	}
	if m.loginNeeded {
		t.Fatal("Esc should close the optional login screen")
	}
	if m.listPicker == nil || m.listPicker.Kind != "start-mode" {
		t.Fatal("Esc during first run should return to the start-mode picker")
	}
}

func TestRequiredLoginEscStillQuits(t *testing.T) {
	m := New(Options{URL: "https://farm.example:8199"})
	m.loginNeeded = true // server said 401
	_, cmd := m.handleKey(key("esc"))
	if cmd == nil {
		t.Fatal("expected quit")
	}
	if _, quit := cmd().(tea.QuitMsg); !quit {
		t.Fatal("Esc on a required login should quit, as before")
	}
}

func TestLoginScreenTakesInput(t *testing.T) {
	// Regression: 466e047 dropped the login key handler, so typing on the
	// login screen went nowhere.
	m := New(Options{})
	m.openLogin()
	for _, r := range "https://farm.lan:8199" {
		m.handleKey(key(string(r)))
	}
	if got := m.loginURL.Value(); got != "https://farm.lan:8199" {
		t.Fatalf("URL field = %q", got)
	}
	m.handleKey(key("tab"))
	for _, r := range "alice" {
		m.handleKey(key(string(r)))
	}
	if got := m.loginUser.Value(); got != "alice" {
		t.Fatalf("user field = %q", got)
	}
}

func TestLoginCommandOpensLoginAndClearsLocalURL(t *testing.T) {
	m := New(Options{URL: "http://127.0.0.1:51234", Local: true})
	m.runCommand("login")
	if !m.loginNeeded || !m.loginOptional {
		t.Fatal("/login should open the optional login screen")
	}
	if m.loginURL.Value() != "" {
		t.Fatalf("the per-launch sidecar URL must not prefill the farm URL, got %q",
			m.loginURL.Value())
	}
}

func TestLocalCommandStartsSidecar(t *testing.T) {
	called := false
	m := New(Options{URL: "https://farm.example:8199",
		StartLocal: func(context.Context) (string, string, error) {
			called = true
			return "http://127.0.0.1:50001", "tok", nil
		}})
	cmd := m.runCommand("local")
	if cmd == nil {
		t.Fatal("/local should return a start cmd")
	}
	msg := cmd()
	ready, ok := msg.(localReadyMsg)
	if !called || !ok || ready.url != "http://127.0.0.1:50001" || ready.token != "tok" {
		t.Fatalf("unexpected /local result %#v (called=%v)", msg, called)
	}
	m.Update(ready)
	if !m.local || m.client.Base != "http://127.0.0.1:50001" || m.client.Key != "tok" {
		t.Fatalf("model did not switch to local: local=%v base=%q", m.local, m.client.Base)
	}
}

func TestLocalCommandWhenAlreadyLocal(t *testing.T) {
	m := New(Options{Local: true})
	msg := m.runCommand("local")()
	if n, ok := msg.(noticeMsg); !ok || !strings.Contains(n.text, "already") {
		t.Fatalf("expected an 'already local' notice, got %#v", msg)
	}
}

func TestLocalStartErrorSurfaces(t *testing.T) {
	m := New(Options{StartLocal: func(context.Context) (string, string, error) {
		return "", "", errors.New("no local Harness sidecar found")
	}})
	msg := m.startLocalCmd()()
	if e, ok := msg.(errMsg); !ok || !strings.Contains(e.err.Error(), "sidecar") {
		t.Fatalf("expected errMsg, got %#v", msg)
	}
}

func TestStandaloneCommandsRegistered(t *testing.T) {
	want := map[string]bool{"login": false, "local": false}
	for _, c := range localCommands {
		if _, ok := want[c.Name]; ok {
			want[c.Name] = true
			if c.Arg {
				t.Fatalf("/%s must be modal-first (no required arg)", c.Name)
			}
			if commandCategory(c.Name) != "App" {
				t.Fatalf("/%s category = %q", c.Name, commandCategory(c.Name))
			}
		}
	}
	for n, ok := range want {
		if !ok {
			t.Fatalf("/%s missing from localCommands", n)
		}
	}
	if !strings.Contains(helpText, "/login") || !strings.Contains(helpText, "/local") {
		t.Fatal("helpText should document /login and /local")
	}
}

func TestLoginInLocalModePairsTheSidecarAndStaysLocal(t *testing.T) {
	farm := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/auth/login":
			http.SetCookie(w, &http.Cookie{Name: "farm_session", Value: "s1", Path: "/"})
			w.Write([]byte(`{"ok":true}`))
		case "/api/auth/my-key":
			w.Write([]byte(`{"key":"farm-user-key"}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer farm.Close()
	var paired map[string]string
	var auth string
	local := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/standalone/sync/pair" {
			http.NotFound(w, r)
			return
		}
		auth = r.Header.Get("Authorization")
		_ = json.NewDecoder(r.Body).Decode(&paired)
		w.Write([]byte(`{"paired":true}`))
	}))
	defer local.Close()

	m := New(Options{URL: local.URL, Key: "launch-tok", Local: true})
	m.runCommand("login")
	if !m.loginKeepLocal {
		t.Fatal("keep-local must default on in local mode")
	}
	if !strings.Contains(m.loginView(), "[x] Keep working on this computer and sync") {
		t.Fatal("login view should show the keep-local choice")
	}
	m.loginURL.SetValue(farm.URL)
	m.loginUser.SetValue("alice")
	m.loginPass.SetValue("pw")
	_, cmd := m.handleKey(key("enter"))
	msg := cmd()
	p, ok := msg.(syncPairedMsg)
	if !ok {
		t.Fatalf("expected syncPairedMsg, got %#v", msg)
	}
	if auth != "Bearer launch-tok" || paired["url"] != farm.URL || paired["key"] != "farm-user-key" {
		t.Fatalf("pair request auth=%q body=%v", auth, paired)
	}
	m.Update(p)
	if !m.local || m.loginNeeded || m.client.Base != local.URL {
		t.Fatal("pairing must keep this session on the local Harness")
	}
	if !strings.Contains(m.status, "syncing with") {
		t.Fatalf("status = %q", m.status)
	}
}

func TestCtrlTSwitchesLoginToTheFarm(t *testing.T) {
	m := New(Options{URL: "http://127.0.0.1:5", Local: true})
	m.runCommand("login")
	m.handleKey(key("ctrl+t"))
	if m.loginKeepLocal {
		t.Fatal("ctrl+t should turn keep-local off")
	}
	if strings.Contains(m.loginView(), "stay in sync") {
		t.Fatal("explanation is shown only while keep-local is on")
	}
}

func TestSyncCommandReportsResults(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"ok":true,"stats":{"pushed":3,"pulled":2,"conflicts":1}}`))
	}))
	defer srv.Close()
	m := New(Options{URL: srv.URL, Key: "t", Local: true})
	msg := m.runCommand("sync")()
	d, ok := msg.(syncDoneMsg)
	if !ok || d.text != "synced: 3 up, 2 down, 1 conflict(s) kept as copies" {
		t.Fatalf("got %#v", msg)
	}
	m2 := New(Options{URL: "https://farm.example"})
	if n, ok := m2.runCommand("sync")().(noticeMsg); !ok || !strings.Contains(n.text, "local Harness") {
		t.Fatalf("got %#v", n)
	}
}
