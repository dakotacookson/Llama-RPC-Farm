package main

// /mode: the Llama Farm Harness desktop app has two modes, farm (this TUI)
// and local (the Harness on this computer, its own TUI `harness-local`). The
// app keeps the choice in <config>/Llama Farm Harness/mode.json, and `lrf`
// reads it every start to open the matching TUI. /mode local saves it and
// hands the terminal to harness-local, installed beside this binary.

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

// modeSwitchExit tells lrf's loop (the companion's local TUI, local/tui
// main.go) that /mode switched to local: it then opens the local TUI.
const modeSwitchExit = 75

func modeFile() string {
	if p := strings.TrimSpace(os.Getenv("LRF_MODE_FILE")); p != "" {
		return p
	}
	dir, err := os.UserConfigDir()
	if err != nil || dir == "" {
		home, _ := os.UserHomeDir()
		dir = filepath.Join(home, ".config")
	}
	return filepath.Join(dir, "Llama Farm Harness", "mode.json")
}

func readMode() string {
	var m struct {
		Mode string `json:"mode"`
	}
	b, err := os.ReadFile(modeFile())
	if err != nil || json.Unmarshal(bytesTrimBOM(b), &m) != nil {
		return ""
	}
	if m.Mode == "farm" || m.Mode == "local" {
		return m.Mode
	}
	return ""
}

func bytesTrimBOM(b []byte) []byte {
	if len(b) >= 3 && b[0] == 0xEF && b[1] == 0xBB && b[2] == 0xBF {
		return b[3:]
	}
	return b
}

func localTUIPath() (string, error) {
	self, err := os.Executable()
	if err != nil {
		return "", err
	}
	name := "harness-local"
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	p := filepath.Join(filepath.Dir(self), name)
	if st, err := os.Stat(p); err != nil || st.IsDir() {
		return "", errors.New("local mode is not installed on this computer: install Llama Farm Harness and choose local mode in the app once")
	}
	return p, nil
}

func writeMode(mode string) error {
	if mode != "farm" && mode != "local" {
		return fmt.Errorf("unknown mode %q (use farm or local)", mode)
	}
	if mode == "local" {
		// refuse before saving, so lrf keeps opening a TUI that exists
		if _, err := localTUIPath(); err != nil {
			return err
		}
	}
	p := modeFile()
	if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
		return err
	}
	b, _ := json.MarshalIndent(map[string]string{"mode": mode}, "", "  ")
	tmp := p + ".tmp"
	if err := os.WriteFile(tmp, b, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, p)
}

// runLocalTUI hands the terminal to the local TUI and returns its exit code.
func runLocalTUI() int {
	p, err := localTUIPath()
	if err != nil {
		fmt.Fprintln(os.Stderr, "harness:", err)
		return 1
	}
	cmd := exec.Command(p)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, os.Stdout, os.Stderr
	if err := cmd.Run(); err != nil {
		var ee *exec.ExitError
		if errors.As(err, &ee) {
			return ee.ExitCode()
		}
		fmt.Fprintln(os.Stderr, "harness:", err)
		return 1
	}
	return 0
}

// companionInstall: the Llama Farm Harness app installed this TUI together
// with its local-mode TUI. Only then does /mode exist.
func companionInstall() bool {
	_, err := localTUIPath()
	return err == nil
}

func modeIf(f func() string) func() string {
	if !companionInstall() {
		return nil
	}
	return f
}

func setModeIf(f func(string) error) func(string) error {
	if !companionInstall() {
		return nil
	}
	return f
}
