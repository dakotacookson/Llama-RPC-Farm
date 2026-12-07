package ui

import (
	"strings"
	"testing"
)

func TestBackendPickerOpensModalAndChoosesModel(t *testing.T) {
	m := New(Options{})
	defs := []backendDef{
		{ID: "farm", Label: "Farm", Available: true},
		{ID: "claude-code", Label: "Claude Code", Available: true,
			Models: []backendModel{{Value: "default", Name: "Default"}, {Value: "opus", Name: "Opus"}}},
		{ID: "codex", Label: "Codex", Code: "backend_unavailable"},
	}
	lp := m.backendPicker(defs, "farm")
	if lp.Kind != "backend" || len(lp.Items) != 3 || lp.Cursor != 0 || !lp.Items[0].Selected {
		t.Fatalf("backend picker: %+v", lp)
	}
	if lp.Items[2].Desc != "backend_unavailable" {
		t.Fatalf("unavailable reason not shown: %q", lp.Items[2].Desc)
	}
	// an unavailable backend is refused, nothing changes
	_ = m.applyBackendPicker("backend", []string{"codex"})
	if m.backend != "" {
		t.Fatalf("unavailable backend was set: %q", m.backend)
	}
	// a backend with several models opens the model picker
	cmd := m.applyBackendPicker("backend", []string{"claude-code"})
	msg, ok := cmd().(listPickerMsg)
	if !ok || msg.lp.Kind != "backend-model" || len(msg.lp.Items) != 2 || msg.lp.Items[0].Label != "Auto (Default)" {
		t.Fatalf("model picker: %#v", msg)
	}
	_ = m.applyBackendPicker("backend-model", []string{"opus"})
	if m.backend != "claude-code" || m.harnessModel != "opus" {
		t.Fatalf("chosen: %q %q", m.backend, m.harnessModel)
	}
}

func TestModeCommand(t *testing.T) {
	saved := ""
	m := New(Options{Mode: func() string { return "farm" }, SetMode: func(s string) error { saved = s; return nil }})
	if msg, ok := m.modeCmd("")().(listPickerMsg); !ok || msg.lp.Kind != "mode" || len(msg.lp.Items) != 2 {
		t.Fatalf("/mode should open a picker: %#v", msg)
	}
	_ = m.modeCmd("local")
	if saved != "local" || m.SwitchedTo() != "local" {
		t.Fatalf("/mode local: saved %q switched %q", saved, m.SwitchedTo())
	}
	// the farm's own terminal (no companion app): no /mode at all
	plain := New(Options{})
	_ = plain.modeCmd("local")
	if plain.SwitchedTo() != "" {
		t.Fatal("without the app, /mode local must not quit")
	}
	for _, c := range plain.allCommands() {
		if c.Name == "mode" {
			t.Fatal("/mode must be hidden outside the companion app's install")
		}
	}
	if strings.Contains(plain.helpText(), "/mode [") {
		t.Fatal("/help must not list /mode outside the companion app's install")
	}
	if !strings.Contains(m.helpText(), "/mode [") {
		t.Fatal("/help lists /mode in the companion app's install")
	}
}

func TestModeCompletionInCompanionInstall(t *testing.T) {
	m := New(Options{Mode: func() string { return "farm" }, SetMode: func(string) error { return nil }})
	m.input.SetValue("/mode")
	if name, ok := m.completeCommand(); !ok || name != "mode" {
		t.Fatalf("completeCommand(/mode) = %q, %v; want mode, true", name, ok)
	}
	m.input.SetValue("/model")
	if name, ok := m.completeCommand(); !ok || name != "model" {
		t.Fatalf("completeCommand(/model) = %q, %v; want model, true", name, ok)
	}
}
