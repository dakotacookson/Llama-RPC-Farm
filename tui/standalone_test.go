package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestStandaloneDataDirOverride(t *testing.T) {
	t.Setenv("LLAMA_FARM_DATA_DIR", "/tmp/x-standalone")
	if got := standaloneDataDir(); got != "/tmp/x-standalone" {
		t.Fatalf("got %q", got)
	}
}

func TestStandaloneDataDirMatchesFarmDefault(t *testing.T) {
	t.Setenv("LLAMA_FARM_DATA_DIR", "")
	t.Setenv("XDG_CONFIG_HOME", "/cfg")
	got := standaloneDataDir()
	// src/standalone.py default_data_dir(): same folder names per OS
	if !strings.HasSuffix(got, "llama-farm-standalone") &&
		!strings.HasSuffix(got, "LlamaFarmStandalone") {
		t.Fatalf("unexpected default %q", got)
	}
}

func TestIsLoopbackHTTP(t *testing.T) {
	for u, want := range map[string]bool{
		"http://127.0.0.1:51234":    true,
		"http://localhost:9":        true,
		"http://[::1]:80":           true,
		"https://127.0.0.1:8199":    false,
		"http://10.0.0.5:8199":      false,
		"http://127.0.0.1.nip.io:1": false,
	} {
		if got := isLoopbackHTTP(u); got != want {
			t.Errorf("isLoopbackHTTP(%q) = %v, want %v", u, got, want)
		}
	}
}

func writeRuntime(t *testing.T, dir string, r standaloneRuntime) {
	t.Helper()
	b, _ := json.Marshal(r)
	if err := os.WriteFile(filepath.Join(dir, runtimeFileName), b, 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestAttachUsesLiveRuntimeFile(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer live-token" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		w.Write([]byte(`{}`))
	}))
	defer srv.Close()
	dir := t.TempDir()
	t.Setenv("LLAMA_FARM_DATA_DIR", dir)
	t.Setenv("LLAMA_FARM_SIDECAR", "/nonexistent/should-not-start")
	writeRuntime(t, dir, standaloneRuntime{URL: srv.URL, Token: "live-token", PID: 1})
	u, tok, err := attachStandalone(context.Background())
	if err != nil || u != srv.URL || tok != "live-token" {
		t.Fatalf("attach = %q %q %v", u, tok, err)
	}
}

func TestAttachIgnoresStaleRuntimeAndExplainsMissingSidecar(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("LLAMA_FARM_DATA_DIR", dir)
	t.Setenv("LLAMA_FARM_SIDECAR", "")
	t.Setenv("PATH", dir) // no llama-farm-sidecar anywhere
	writeRuntime(t, dir, standaloneRuntime{URL: "http://127.0.0.1:1", Token: "dead", PID: 1})
	_, _, err := attachStandalone(context.Background())
	if err == nil || !strings.Contains(err.Error(), "LLAMA_FARM_SIDECAR") {
		t.Fatalf("expected actionable error naming LLAMA_FARM_SIDECAR, got %v", err)
	}
}

func TestResolveSidecarOrder(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("LLAMA_FARM_SIDECAR", "/opt/py /opt/farm/src/app.py")
	spec, err := resolveSidecar(dir)
	if err != nil || strings.Join(spec.Argv, " ") != "/opt/py /opt/farm/src/app.py" {
		t.Fatalf("env override: %v %v", spec, err)
	}
	// companion-written sidecar.json is next, only if its binary exists
	t.Setenv("LLAMA_FARM_SIDECAR", "")
	bin := filepath.Join(dir, "farm-bin")
	os.WriteFile(bin, []byte("#!/bin/sh\n"), 0o755)
	b, _ := json.Marshal(sidecarSpec{Argv: []string{bin, "src/app.py"}, Cwd: dir})
	os.WriteFile(filepath.Join(dir, sidecarFileName), b, 0o600)
	spec, err = resolveSidecar(dir)
	if err != nil || spec.Argv[0] != bin || spec.Cwd != dir {
		t.Fatalf("sidecar.json: %v %v", spec, err)
	}
}

func TestSaveFileConfigKeepsFarmConnectionWhileLocal(t *testing.T) {
	cfg := t.TempDir()
	t.Setenv("XDG_CONFIG_HOME", cfg)
	t.Setenv("HOME", cfg)
	t.Setenv("APPDATA", cfg)
	localActive = false
	saveFileConfig(fileConfig{URL: "https://farm.lan:8199", Key: "sk-farm-real"})
	localActive = true
	defer func() { localActive = false }()
	// a theme save while local passes the sidecar URL/token
	saveFileConfig(fileConfig{URL: "http://127.0.0.1:5555", Key: "launch-token", Theme: "nord"})
	got := loadFileConfig()
	if got.URL != "https://farm.lan:8199" || got.Key != "sk-farm-real" {
		t.Fatalf("local mode overwrote the farm connection: %+v", got)
	}
	if got.Mode != "local" || got.Theme != "nord" {
		t.Fatalf("mode/theme not saved: %+v", got)
	}
}

func TestAttachWaitsForSlowRaceWinner(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses a shell script as the losing sidecar")
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer theirs" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		w.Write([]byte(`{}`))
	}))
	defer srv.Close()
	dir := t.TempDir()
	loser := filepath.Join(dir, "loser.sh")
	os.WriteFile(loser, []byte("#!/bin/sh\nexit 3\n"), 0o755)
	t.Setenv("LLAMA_FARM_DATA_DIR", dir)
	t.Setenv("LLAMA_FARM_SIDECAR", loser)
	// the winner publishes well after our sidecar exits 3
	go func() {
		time.Sleep(2 * time.Second)
		writeRuntime(t, dir, standaloneRuntime{URL: srv.URL, Token: "theirs", PID: 1})
	}()
	u, tok, err := attachStandalone(context.Background())
	if err != nil || u != srv.URL || tok != "theirs" {
		t.Fatalf("attach = %q %q %v", u, tok, err)
	}
}
