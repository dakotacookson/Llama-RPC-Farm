package ui

import (
	"context"
	"time"

	tea "github.com/charmbracelet/bubbletea"
)

// /backend opens a picker (house rule: slash commands open modals; typing
// IDs is only a fast path): this chat's agent harness, then its model when
// the harness offers more than one.

type backendModel struct {
	Value string `json:"value"`
	Name  string `json:"name"`
}

type backendDef struct {
	ID           string         `json:"id"`
	Label        string         `json:"label"`
	Available    bool           `json:"available"`
	Code         string         `json:"code"`
	Models       []backendModel `json:"models"`
	CurrentModel string         `json:"current_model"`
}

type backendDefsMsg struct {
	defs []backendDef
	def  string
}

func (m *Model) openBackendPickerCmd() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var r struct {
			Default     string       `json:"default"`
			Definitions []backendDef `json:"definitions"`
		}
		if err := m.client.Get(ctx, "/api/assistant/harness-backends", &r); err != nil {
			return errMsg{err}
		}
		return backendDefsMsg{defs: r.Definitions, def: r.Default}
	}
}

// backendPicker builds the harness picker from the server's definitions.
func (m *Model) backendPicker(defs []backendDef, def string) *listPicker {
	m.backendDefs = defs
	cur := m.backend
	if cur == "" {
		cur = def
	}
	lp := &listPicker{Kind: "backend", Title: "Agent harness for this chat",
		Meta: "farm is the native loop · Enter to choose"}
	for i, d := range defs {
		desc := "available"
		if !d.Available {
			desc = d.Code
			if desc == "" {
				desc = "unavailable"
			}
		}
		if n := len(d.Models); n > 1 {
			desc += " · " + itoa(n) + " models"
		}
		lp.Items = append(lp.Items, pickerItem{ID: d.ID, Label: d.Label, Desc: desc, Selected: d.ID == cur})
		if d.ID == cur {
			lp.Cursor = i
		}
	}
	return lp
}

func (m *Model) findBackend(id string) (backendDef, bool) {
	for _, d := range m.backendDefs {
		if d.ID == id {
			return d, true
		}
	}
	return backendDef{}, false
}

func (m *Model) applyBackendPicker(kind string, ids []string) tea.Cmd {
	if len(ids) == 0 {
		return nil
	}
	if kind == "backend" {
		d, ok := m.findBackend(ids[0])
		if !ok {
			return nil
		}
		if !d.Available {
			reason := d.Code
			if reason == "" {
				reason = "unavailable"
			}
			return m.noticeCmd(d.Label + " is not available here (" + reason + ")")
		}
		if len(d.Models) > 1 {
			m.backendPick = d.ID
			cur := d.CurrentModel
			if m.backend == d.ID && m.harnessModel != "" {
				cur = m.harnessModel
			}
			lp := &listPicker{Kind: "backend-model", Title: d.Label + " model", Meta: "Enter to choose"}
			for i, md := range d.Models {
				label := md.Name
				if label == "" {
					label = md.Value
				}
				if md.Value == "default" {
					label = "Auto (" + label + ")"
				}
				lp.Items = append(lp.Items, pickerItem{ID: md.Value, Label: label, Selected: md.Value == cur})
				if md.Value == cur {
					lp.Cursor = i
				}
			}
			return func() tea.Msg { return listPickerMsg{lp: lp} }
		}
		// one model or none: the backend's own default
		m.harnessModel = ""
		return m.backendCmd([]string{"backend", d.ID})
	}
	// backend-model
	id := m.backendPick
	m.backendPick = ""
	if id == "" {
		return nil
	}
	return m.backendCmd([]string{"backend", id, ids[0]})
}

func itoa(n int) string {
	if n == 0 {
		return "0"
	}
	var b [20]byte
	i := len(b)
	for n > 0 {
		i--
		b[i] = byte('0' + n%10)
		n /= 10
	}
	return string(b[i:])
}

// /mode: farm (this TUI) or local (the Harness on this computer). Empty opens
// a picker; local saves the mode and quits so main hands over to harness-local.
func (m *Model) modeCmd(want string) tea.Cmd {
	switch want {
	case "":
		if m.opts.Mode == nil {
			return m.noticeCmd("mode: farm · local mode needs the Llama Farm Harness app")
		}
		lp := &listPicker{Kind: "mode", Title: "App mode", Meta: "Enter to switch"}
		lp.Items = []pickerItem{
			{ID: "farm", Label: "Farm", Desc: "connected to your Llama RPC Farm (this TUI)", Selected: true},
			{ID: "local", Label: "Local", Desc: "the Harness on this computer, offline"},
		}
		return func() tea.Msg { return listPickerMsg{lp: lp} }
	case "farm":
		if m.opts.SetMode != nil {
			_ = m.opts.SetMode("farm")
		}
		return m.noticeCmd("already in farm mode")
	case "local":
		if m.opts.SetMode == nil {
			return m.noticeCmd("switching modes is not available here")
		}
		if err := m.opts.SetMode("local"); err != nil {
			return m.noticeCmd("could not switch: " + err.Error())
		}
		m.switchTo = "local"
		return tea.Quit
	}
	return m.noticeCmd("use /mode farm or /mode local")
}

// SwitchedTo is the mode /mode switched to before quitting ("" if none).
func (m *Model) SwitchedTo() string { return m.switchTo }
