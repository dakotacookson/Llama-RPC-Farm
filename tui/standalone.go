package main

// Standalone mode (SPEC-COMPANION-STANDALONE-MODE-001): the TUI talks to a
// local Harness sidecar — the farm app started with FARM_MODE=standalone —
// instead of a farm. The sidecar publishes {url, token, pid} in a 0600
// runtime file inside the shared standalone data dir; the desktop companion
// and the TUI both attach through it, so one profile serves both.

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

const (
	runtimeFileName = "standalone-runtime.json"
	sidecarFileName = "sidecar.json"
	// exit code a second sidecar uses when the data dir is already served
	exitAlreadyRunning = 3
	sidecarStartWait   = 120 * time.Second
)

type standaloneRuntime struct {
	URL   string `json:"url"`
	Token string `json:"token"`
	PID   int    `json:"pid"`
	Port  int    `json:"port"`
}

// sidecarSpec is how to start the sidecar. The desktop companion writes it
// (it knows its bundled sidecar path) so the TUI can start the same one.
type sidecarSpec struct {
	Argv []string `json:"argv"`
	Cwd  string   `json:"cwd,omitempty"`
}

// standaloneDataDir mirrors src/standalone.py default_data_dir().
func standaloneDataDir() string {
	if v := strings.TrimSpace(os.Getenv("LLAMA_FARM_DATA_DIR")); v != "" {
		return v
	}
	home, _ := os.UserHomeDir()
	switch runtime.GOOS {
	case "windows":
		root := os.Getenv("APPDATA")
		if root == "" {
			root = home
		}
		return filepath.Join(root, "LlamaFarmStandalone")
	case "darwin":
		return filepath.Join(home, "Library", "Application Support", "LlamaFarmStandalone")
	default:
		root := os.Getenv("XDG_CONFIG_HOME")
		if root == "" {
			root = filepath.Join(home, ".config")
		}
		return filepath.Join(root, "llama-farm-standalone")
	}
}

func readStandaloneRuntime(dir string) (standaloneRuntime, error) {
	var r standaloneRuntime
	if err := readJSONFile(filepath.Join(dir, runtimeFileName), &r); err != nil {
		return r, err
	}
	if r.URL == "" || r.Token == "" {
		return r, errors.New("incomplete runtime file")
	}
	return r, nil
}

// isLoopbackHTTP reports whether u is plain HTTP on a loopback host — the
// only plain-HTTP URL the TUI accepts without --allow-http (the sidecar).
func isLoopbackHTTP(u string) bool {
	low := strings.ToLower(strings.TrimSpace(u))
	return strings.HasPrefix(low, "http://127.0.0.1:") ||
		strings.HasPrefix(low, "http://localhost:") ||
		strings.HasPrefix(low, "http://[::1]:")
}

// probeSidecar is true when the runtime file's sidecar answers its token.
func probeSidecar(ctx context.Context, r standaloneRuntime) bool {
	if !isLoopbackHTTP(r.URL) {
		return false
	}
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet,
		strings.TrimRight(r.URL, "/")+"/api/assistant/config", nil)
	if err != nil {
		return false
	}
	req.Header.Set("Authorization", "Bearer "+r.Token)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return false
	}
	resp.Body.Close()
	return resp.StatusCode == http.StatusOK
}

// resolveSidecar returns the command that starts the sidecar, in spec order:
// LLAMA_FARM_SIDECAR, the companion-written sidecar.json, then a
// llama-farm-sidecar binary next to this executable or on PATH.
func resolveSidecar(dir string) (sidecarSpec, error) {
	if v := strings.TrimSpace(os.Getenv("LLAMA_FARM_SIDECAR")); v != "" {
		return sidecarSpec{Argv: strings.Fields(v)}, nil
	}
	var spec sidecarSpec
	if readJSONFile(filepath.Join(dir, sidecarFileName), &spec) == nil && len(spec.Argv) > 0 {
		if _, err := os.Stat(spec.Argv[0]); err == nil {
			return spec, nil
		}
	}
	name := "llama-farm-sidecar"
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	if exe, err := os.Executable(); err == nil {
		p := filepath.Join(filepath.Dir(exe), name)
		if _, err := os.Stat(p); err == nil {
			return sidecarSpec{Argv: []string{p}}, nil
		}
	}
	if p, err := exec.LookPath(name); err == nil {
		return sidecarSpec{Argv: []string{p}}, nil
	}
	return sidecarSpec{}, errors.New("no local Harness sidecar found: open the desktop companion once " +
		"and choose Use locally, or set LLAMA_FARM_SIDECAR to the farm app command " +
		"(for a source checkout: \"<farm>/.venv/bin/python <farm>/src/app.py\")")
}

func randomToken() string {
	b := make([]byte, 32)
	_, _ = rand.Read(b)
	return base64.RawURLEncoding.EncodeToString(b)
}

// attachStandalone returns the URL + launch token of the local sidecar,
// starting one when none is running. A sidecar the TUI starts keeps running
// after the TUI exits (the next lrf or the companion attaches instantly).
func attachStandalone(ctx context.Context) (string, string, error) {
	dir := standaloneDataDir()
	if r, err := readStandaloneRuntime(dir); err == nil && probeSidecar(ctx, r) {
		return r.URL, r.Token, nil
	}
	spec, err := resolveSidecar(dir)
	if err != nil {
		return "", "", err
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", "", err
	}
	token := randomToken()
	cmd := exec.Command(spec.Argv[0], spec.Argv[1:]...)
	cmd.Dir = spec.Cwd
	cmd.Env = append(os.Environ(),
		"FARM_MODE=standalone",
		"LLAMA_FARM_DATA_DIR="+dir,
		"FARM_STANDALONE_TOKEN="+token,
	)
	logf, err := os.OpenFile(filepath.Join(dir, "sidecar.log"),
		os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err == nil {
		cmd.Stdout, cmd.Stderr = logf, logf
		defer logf.Close()
	}
	detach(cmd)
	if err := cmd.Start(); err != nil {
		return "", "", fmt.Errorf("start local Harness: %w", err)
	}
	exited := make(chan int, 1)
	go func() {
		_ = cmd.Wait()
		code := -1
		if cmd.ProcessState != nil {
			code = cmd.ProcessState.ExitCode()
		}
		exited <- code
	}()
	deadline := time.Now().Add(sidecarStartWait)
	// adopt: another client won the start race (our sidecar exited 3); wait
	// for the winner, which may still be starting, instead of failing.
	adopt := false
	for time.Now().Before(deadline) {
		select {
		case <-ctx.Done():
			return "", "", ctx.Err()
		case code := <-exited:
			if code != exitAlreadyRunning {
				return "", "", fmt.Errorf("local Harness exited (code %d); see %s",
					code, filepath.Join(dir, "sidecar.log"))
			}
			adopt = true
		case <-time.After(500 * time.Millisecond):
		}
		if r, err := readStandaloneRuntime(dir); err == nil && (adopt || r.Token == token) && probeSidecar(ctx, r) {
			return r.URL, r.Token, nil
		}
	}
	return "", "", fmt.Errorf("local Harness did not start within %s; see %s",
		sidecarStartWait, filepath.Join(dir, "sidecar.log"))
}
