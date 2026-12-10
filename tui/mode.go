package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

const (
	modeFarm       = "farm"
	modeLocal      = "local"
	modeSwitchExit = 75
)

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

func writeMode(mode string) error {
	if mode != modeFarm && mode != modeLocal {
		return fmt.Errorf("unknown mode %q (use farm or local)", mode)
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
	if err := os.Rename(tmp, p); err != nil {
		return errors.New("could not save mode: " + err.Error())
	}
	return nil
}
