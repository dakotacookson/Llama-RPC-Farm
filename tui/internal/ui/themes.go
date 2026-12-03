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
		{ID: "osaka-sapphire", Name: "Osaka Sapphire", Genre: "opencode", Swatch: []string{"#1b2530", "#35b8ff", "#4f8fd6"},
			DarkTokens: tok("#1b2530", "#24313f", "#283c4d", "#4f6b83", "#3a4b5a", "#c1d1e0", "#7f93a6", "#35b8ff", "#4f8fd6", "#55d6a8", "#e5c736", "#ff5345")},
		{ID: "osaka-ember", Name: "Osaka Ember", Genre: "opencode", Swatch: []string{"#2a1e1e", "#ff6b5e", "#c94f45"},
			DarkTokens: tok("#2a1e1e", "#362626", "#3d2b2b", "#7d5353", "#4c3737", "#e0c4bd", "#a5847c", "#ff6b5e", "#c94f45", "#6fcf97", "#e5c736", "#ff3b30")},
		{ID: "osaka-amethyst", Name: "Osaka Amethyst", Genre: "opencode", Swatch: []string{"#241d2e", "#b57bff", "#8b5cf6"},
			DarkTokens: tok("#241d2e", "#2f263b", "#372d46", "#6a5388", "#463a55", "#d6c7e8", "#9a86b1", "#b57bff", "#8b5cf6", "#6fcf97", "#e5c736", "#ff5345")},
		{ID: "osaka-rose", Name: "Osaka Rose", Genre: "opencode", Swatch: []string{"#2a1d25", "#ff6fae", "#cc4f86"},
			DarkTokens: tok("#2a1d25", "#362630", "#3e2c39", "#82576f", "#4f3947", "#e2c5d5", "#a78399", "#ff6fae", "#cc4f86", "#6fcf97", "#e5c736", "#ff5345")},
		{ID: "osaka-ice", Name: "Osaka Ice", Genre: "opencode", Swatch: []string{"#18252b", "#58d6e8", "#3c9fb5"},
			DarkTokens: tok("#18252b", "#21323a", "#263b45", "#4b6f7c", "#344d58", "#c4d9df", "#7ea2ad", "#58d6e8", "#3c9fb5", "#58d6a8", "#e5c736", "#ff5345")},
		{ID: "osaka-amber", Name: "Osaka Amber", Genre: "opencode", Swatch: []string{"#2b2418", "#ffc145", "#d99a2b"},
			DarkTokens: tok("#2b2418", "#372f20", "#3f3624", "#8a7145", "#4f4430", "#e3d3b2", "#a89470", "#ffc145", "#d99a2b", "#6fcf97", "#ffe066", "#ff5345")},
		{ID: "osaka-lime", Name: "Osaka Lime", Genre: "opencode", Swatch: []string{"#202a1a", "#9ae66e", "#6fbf4f"},
			DarkTokens: tok("#202a1a", "#293720", "#314327", "#5f8247", "#3e5133", "#d4e3bd", "#91a878", "#9ae66e", "#6fbf4f", "#58d68d", "#e5c736", "#ff5345")},
		{ID: "osaka-coral", Name: "Osaka Coral", Genre: "opencode", Swatch: []string{"#2a2020", "#ff8a70", "#d96c55"},
			DarkTokens: tok("#2a2020", "#372929", "#3f3030", "#8a5f5d", "#4f3c3b", "#e3cbc4", "#a88e85", "#ff8a70", "#d96c55", "#6fcf97", "#e5c736", "#ff5345")},
		{ID: "osaka-indigo", Name: "Osaka Indigo", Genre: "opencode", Swatch: []string{"#1d2030", "#7d8cff", "#5865f2"},
			DarkTokens: tok("#1d2030", "#262a3d", "#2c3147", "#4f5a83", "#383f59", "#c9cde3", "#858ca8", "#7d8cff", "#5865f2", "#6fcf97", "#e5c736", "#ff5345")},
		{ID: "osaka-magenta", Name: "Osaka Magenta", Genre: "opencode", Swatch: []string{"#2a1d2a", "#ff6fe0", "#cc4fb8"},
			DarkTokens: tok("#2a1d2a", "#362636", "#3e2c3e", "#82577f", "#4f394e", "#e2c5e0", "#a783a4", "#ff6fe0", "#cc4fb8", "#6fcf97", "#e5c736", "#ff5345")},
	}
}
