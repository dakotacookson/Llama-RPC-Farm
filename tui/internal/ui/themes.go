package ui

import "github.com/dakotacookson/llama-rpc-farm/tui/internal/api"

func tok(bg, surface, raised, hover, border, text, muted, accent, ribbon, ok, warn, bad string) map[string]string {
	return map[string]string{
		"--bg": bg, "--surface": surface, "--raised": raised, "--hover": hover,
		"--border": border, "--text": text, "--muted": muted,
		"--accent": accent, "--ribbon": ribbon,
		"--ok": ok, "--warn": warn, "--bad": bad,
	}
}

// Terminal-only palettes adapted from VS Code / OpenCode themes. These are
// intentionally separate from the web themes: terminal UIs need flatter
// surfaces, dedicated input/panel colors, and accessible text contrast.
func localThemes() []api.Theme {
	return []api.Theme{
		{ID: "osaka-jade", Name: "Osaka Jade", Genre: "opencode", Swatch: []string{"#1e2925", "#2dd5b7", "#549e6a"},
			DarkTokens: tok("#1e2925", "#283430", "#2b3d34", "#53685b", "#3d4a44", "#c1c497", "#849273", "#2dd5b7", "#549e6a", "#549e6a", "#e5c736", "#ff5345")},
	}
}
