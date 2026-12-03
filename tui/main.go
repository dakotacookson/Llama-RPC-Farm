package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"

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
	PinSHA256 string            `json:"pin_sha256,omitempty"`
	AllowHTTP bool              `json:"allow_http,omitempty"`
	Cookies   []api.SavedCookie `json:"cookies,omitempty"`
}

func configPath() string {
	dir, err := os.UserConfigDir()
	if err != nil || dir == "" {
		dir = "."
	}
	return filepath.Join(dir, "llama-farm", "harness.json")
}

func companionConfigPath() string {
	dir, err := os.UserConfigDir()
	if err != nil || dir == "" {
		return ""
	}
	return filepath.Join(dir, "llama-farm-chat-companion", "config.json")
}

func loadCompanionConnection() (string, string) {
	p := companionConfigPath()
	if p == "" {
		return "", ""
	}
	b, err := os.ReadFile(p)
	if err != nil {
		return "", ""
	}
	var cfg map[string]any
	if json.Unmarshal(b, &cfg) != nil {
		return "", ""
	}
	base, _ := cfg["url"].(string)
	key := ""
	if km, ok := cfg["key"].(map[string]any); ok {
		key, _ = km["plain"].(string)
	}
	return strings.TrimRight(strings.TrimSpace(base), "/"), strings.TrimSpace(key)
}

func saveCompanionURL(base string) {
	p := companionConfigPath()
	if p == "" {
		return
	}
	if _, err := os.Stat(filepath.Dir(p)); err != nil {
		return
	}
	cfg := map[string]any{}
	if b, err := os.ReadFile(p); err == nil {
		_ = json.Unmarshal(b, &cfg)
	}
	cfg["url"] = strings.TrimRight(strings.TrimSpace(base), "/")
	b, _ := json.MarshalIndent(cfg, "", "  ")
	_ = os.WriteFile(p, b, 0o600)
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
	companionURL, companionKey := loadCompanionConnection()
	defaultURL := first(companionURL, first(c.URL, "http://127.0.0.1:8199"))
	defaultKey := first(companionKey, c.Key)
	url := flag.String("url", env("FARMCTL_URL", env("FARM_URL", defaultURL)), "farm base URL")
	key := flag.String("key", env("FARMCTL_KEY", env("FARM_API_KEY", defaultKey)), "API key")
	pin := flag.String("pin-sha256", env("FARM_TLS_PIN", c.PinSHA256), "pin the server TLS certificate SHA-256 fingerprint")
	allowHTTP := flag.Bool("allow-http", c.AllowHTTP, "allow plain HTTP for a non-loopback trusted LAN host")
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
	currentURL := *url
	if *save {
		saveFileConfig(fileConfig{URL: currentURL, Key: *key, Chat: *chat, Model: *model,
			PinSHA256: *pin, AllowHTTP: *allowHTTP, Cookies: c.Cookies})
		saveCompanionURL(currentURL)
	}
	p := tea.NewProgram(ui.New(ui.Options{
		URL: *url, Key: *key, Chat: *chat, Model: *model, User: *user, Pass: *pass,
		Cookies: c.Cookies, PinSHA256: *pin, AllowHTTP: *allowHTTP,
		Theme: c.Theme, ThemeMode: c.ThemeMode,
		SaveSession: func(cookies []api.SavedCookie) {
			saveFileConfig(fileConfig{URL: currentURL, Key: *key, Chat: *chat, Model: *model,
				PinSHA256: *pin, AllowHTTP: *allowHTTP,
				Theme: c.Theme, ThemeMode: c.ThemeMode, Cookies: cookies})
		},
		SaveTheme: func(theme, mode string) {
			c.Theme, c.ThemeMode = theme, mode
			saveFileConfig(fileConfig{URL: currentURL, Key: *key, Chat: *chat, Model: *model,
				PinSHA256: *pin, AllowHTTP: *allowHTTP,
				Theme: theme, ThemeMode: mode, Cookies: c.Cookies})
		},
		SaveURL: func(base string) {
			currentURL = base
			saveCompanionURL(base)
		},
	}), tea.WithAltScreen(), tea.WithMouseCellMotion())
	final, err := p.Run()
	if err != nil {
		fmt.Fprintln(os.Stderr, "harness:", err)
		os.Exit(1)
	}
	// Restore the terminal's default foreground/background after the TUI.
	fmt.Print("\x1b]110\x07\x1b]111\x07")
	if m, ok := final.(*ui.Model); ok {
		if cmd := m.ExitResumeCommand(); cmd != "" {
			fmt.Println("\nResume this chat: " + cmd)
		}
	}
}

func first(v, fallback string) string {
	if v != "" {
		return v
	}
	return fallback
}
