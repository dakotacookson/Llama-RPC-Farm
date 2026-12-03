package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/dakotacookson/llama-rpc-farm/tui/internal/api"
	"github.com/dakotacookson/llama-rpc-farm/tui/internal/ui"
)

type fileConfig struct {
	URL       string            `json:"url"`
	Key       string            `json:"key"`
	Chat      string            `json:"chat"`
	Model     string            `json:"model"`
	Theme     string            `json:"theme,omitempty"`
	ThemeMode string            `json:"theme_mode,omitempty"`
	Cookies   []api.SavedCookie `json:"cookies,omitempty"`
}

func configPath() string {
	dir, err := os.UserConfigDir()
	if err != nil || dir == "" {
		dir = "."
	}
	return filepath.Join(dir, "llama-farm", "harness.json")
}

func loadFileConfig() fileConfig {
	var c fileConfig
	b, err := os.ReadFile(configPath())
	if err == nil {
		_ = json.Unmarshal(b, &c)
	}
	return c
}

func saveFileConfig(c fileConfig) {
	p := configPath()
	_ = os.MkdirAll(filepath.Dir(p), 0o700)
	b, _ := json.MarshalIndent(c, "", "  ")
	_ = os.WriteFile(p, b, 0o600)
}

func env(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

func main() {
	c := loadFileConfig()
	url := flag.String("url", env("FARMCTL_URL", env("FARM_URL", first(c.URL, "http://127.0.0.1:8199"))), "farm base URL")
	key := flag.String("key", env("FARMCTL_KEY", env("FARM_API_KEY", c.Key)), "API key")
	chat := flag.String("chat", c.Chat, "chat id to open")
	model := flag.String("model", c.Model, "chat model id")
	user := flag.String("user", "", "web login username")
	pass := flag.String("password", env("FARM_PASSWORD", ""), "web login password")
	save := flag.Bool("save", false, "save URL/key/model to user config")
	help := flag.Bool("help", false, "show help")
	flag.Parse()

	if *help {
		fmt.Println(ui.RenderHelp())
		return
	}
	if *save {
		saveFileConfig(fileConfig{URL: *url, Key: *key, Chat: *chat, Model: *model, Cookies: c.Cookies})
	}
	p := tea.NewProgram(ui.New(ui.Options{
		URL: *url, Key: *key, Chat: *chat, Model: *model, User: *user, Pass: *pass,
		Cookies: c.Cookies,
		Theme:   c.Theme, ThemeMode: c.ThemeMode,
		SaveSession: func(cookies []api.SavedCookie) {
			saveFileConfig(fileConfig{URL: *url, Key: *key, Chat: *chat, Model: *model,
				Theme: c.Theme, ThemeMode: c.ThemeMode, Cookies: cookies})
		},
		SaveTheme: func(theme, mode string) {
			c.Theme, c.ThemeMode = theme, mode
			saveFileConfig(fileConfig{URL: *url, Key: *key, Chat: *chat, Model: *model,
				Theme: theme, ThemeMode: mode, Cookies: c.Cookies})
		},
	}), tea.WithAltScreen(), tea.WithMouseCellMotion())
	if _, err := p.Run(); err != nil {
		fmt.Fprintln(os.Stderr, "harness:", err)
		os.Exit(1)
	}
	// Restore the terminal's default foreground/background after the TUI.
	fmt.Print("\x1b]110\x07\x1b]111\x07")
}

func first(v, fallback string) string {
	if v != "" {
		return v
	}
	return fallback
}
