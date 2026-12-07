package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestWriteModeRefusesLocalWithoutLocalTUI(t *testing.T) {
	t.Setenv("LRF_MODE_FILE", filepath.Join(t.TempDir(), "mode.json"))
	// the test binary has no harness-local beside it
	if err := writeMode("local"); err == nil {
		t.Fatal("local must be refused when harness-local is not installed")
	}
	if readMode() != "" {
		t.Fatal("a refused switch must not save the mode")
	}
	if err := writeMode("farm"); err != nil || readMode() != "farm" {
		t.Fatalf("farm: %v %q", err, readMode())
	}
	_ = os.Remove(modeFile())
}
