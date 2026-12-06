package main

import (
	"bytes"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	neturl "net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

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
	// Mode "local" = use the standalone sidecar on this machine; "" = farm.
	Mode string `json:"mode,omitempty"`
}

// localActive is true while the TUI talks to the standalone sidecar. Its
// URL/launch token are per-launch, so they must never overwrite the saved
// farm connection (harness.json URL/key, shared auth, companion config).
var localActive bool

func configPath() string {
	dir, err := os.UserConfigDir()
	if err != nil || dir == "" {
		dir = "."
	}
	return filepath.Join(dir, "llama-farm", "harness.json")
}

// outboxPath stores the one message whose turn was interrupted (stream
// dropped, farm restarted) so /retry still works after a relaunch.
func outboxPath() string {
	return filepath.Join(filepath.Dir(configPath()), "harness-outbox.json")
}

func loadOutbox() string {
	var v struct {
		Text string `json:"text"`
	}
	if readJSONFile(outboxPath(), &v) != nil {
		return ""
	}
	return strings.TrimSpace(v.Text)
}

func saveOutbox(text string) {
	p := outboxPath()
	text = strings.TrimSpace(text)
	if text == "" {
		_ = os.Remove(p)
		return
	}
	_ = os.MkdirAll(filepath.Dir(p), 0o700)
	b, _ := json.MarshalIndent(map[string]string{"text": text}, "", "  ")
	_ = os.WriteFile(p, b, 0o600)
}

func companionConfigPath() string {
	dir, err := os.UserConfigDir()
	if err != nil || dir == "" {
		return ""
	}
	return filepath.Join(dir, "llama-farm-chat-companion", "config.json")
}

func sharedAuthPath() string {
	dir, err := os.UserConfigDir()
	if err != nil || dir == "" {
		return ""
	}
	return filepath.Join(dir, "llama-farm", "auth.json")
}

type sharedAuth struct {
	URL       string `json:"url"`
	Key       string `json:"key"`
	PinSHA256 string `json:"pin_sha256,omitempty"`
}

func loadSharedAuth() sharedAuth {
	var a sharedAuth
	p := sharedAuthPath()
	if p == "" {
		return a
	}
	_ = readJSONFile(p, &a)
	return a
}

func saveSharedAuth(base, key, pin string) {
	p := sharedAuthPath()
	if p == "" || (key == "" && pin == "") {
		return
	}
	_ = os.MkdirAll(filepath.Dir(p), 0o700)
	a := sharedAuth{URL: strings.TrimRight(strings.TrimSpace(base), "/"),
		Key: strings.TrimSpace(key), PinSHA256: strings.TrimSpace(pin)}
	b, _ := json.MarshalIndent(a, "", "  ")
	_ = os.WriteFile(p, b, 0o600)
}

func readJSONFile(p string, v any) error {
	b, err := os.ReadFile(p)
	if err != nil {
		return err
	}
	b = bytes.TrimPrefix(b, []byte{0xEF, 0xBB, 0xBF})
	return json.Unmarshal(b, v)
}

func loadCompanionConnection() (string, string, string) {
	p := companionConfigPath()
	if p == "" {
		return "", "", ""
	}
	var cfg map[string]any
	if readJSONFile(p, &cfg) != nil {
		return "", "", ""
	}
	base, _ := cfg["url"].(string)
	key := ""
	if km, ok := cfg["key"].(map[string]any); ok {
		key, _ = km["plain"].(string)
	}
	pin, _ := cfg["pin_sha256"].(string)
	return strings.TrimRight(strings.TrimSpace(base), "/"), strings.TrimSpace(key), strings.TrimSpace(pin)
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
	_ = readJSONFile(p, &cfg)
	cfg["url"] = strings.TrimRight(strings.TrimSpace(base), "/")
	b, _ := json.MarshalIndent(cfg, "", "  ")
	_ = os.WriteFile(p, b, 0o600)
}

func loadFileConfig() fileConfig {
	var c fileConfig
	_ = readJSONFile(configPath(), &c)
	return c
}

func saveFileConfig(c fileConfig) {
	if localActive {
		old := loadFileConfig()
		c.URL, c.Key, c.PinSHA256, c.Cookies = old.URL, old.Key, old.PinSHA256, old.Cookies
		c.Mode = "local"
	}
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
	companionURL, companionKey, companionPin := loadCompanionConnection()
	shared := loadSharedAuth()
	defaultURL := first(companionURL, first(shared.URL, first(c.URL, "https://127.0.0.1:8199")))
	defaultKey := first(companionKey, first(shared.Key, c.Key))
	defaultPin := first(companionPin, first(shared.PinSHA256, c.PinSHA256))
	if companionURL == "" && shared.URL == "" {
		defaultPin = c.PinSHA256
	}
	url := flag.String("url", env("FARMCTL_URL", env("FARM_URL", defaultURL)), "farm base URL")
	key := flag.String("key", env("FARMCTL_KEY", env("FARM_API_KEY", defaultKey)), "API key")
	pin := flag.String("pin-sha256", env("FARM_TLS_PIN", defaultPin), "pin the server TLS certificate SHA-256 fingerprint")
	allowHTTP := flag.Bool("allow-http", c.AllowHTTP, "allow plain HTTP for a non-loopback trusted LAN host")
	chat := flag.String("chat", c.Chat, "chat id to open")
	model := flag.String("model", c.Model, "chat model id")
	user := flag.String("user", "", "web login username")
	pass := flag.String("password", env("FARM_PASSWORD", ""), "web login password")
	save := flag.Bool("save", false, "save URL/key/model to user config")
	help := flag.Bool("help", false, "show help")
	check := flag.Bool("check", false, "check server connectivity and print TLS/auth details")
	localFlag := flag.Bool("local", false, "use the local Harness on this computer (no farm, no login)")
	flag.Parse()
	explicitFarm := false
	flag.Visit(func(f *flag.Flag) {
		if f.Name == "url" || f.Name == "key" || f.Name == "user" {
			explicitFarm = true
		}
	})
	for _, k := range []string{"FARMCTL_URL", "FARM_URL", "FARMCTL_KEY", "FARM_API_KEY"} {
		if os.Getenv(k) != "" {
			explicitFarm = true
		}
	}
	// Nothing configured anywhere (no flag/env/companion/shared/saved URL):
	// first run asks Use locally | Connect to a farm.
	configured := explicitFarm || companionURL != "" || shared.URL != "" || c.URL != ""
	wantLocal := *localFlag || (c.Mode == "local" && !explicitFarm)
	firstRun := !configured && !wantLocal && !*help && !*check
	if wantLocal && !*help && !*check {
		fmt.Println("starting the local Harness…")
		ctx, cancel := context.WithTimeout(context.Background(), sidecarStartWait+10*time.Second)
		lu, lk, err := attachStandalone(ctx)
		cancel()
		if err != nil {
			fmt.Fprintln(os.Stderr, "harness:", err)
			os.Exit(1)
		}
		*url, *key, *pin = lu, lk, ""
		localActive = true
		if c.Mode != "local" {
			c.Mode = "local"
			saveFileConfig(c)
		}
	}

	if !*allowHTTP && !localActive {
		if u, err := neturl.Parse(*url); err == nil && strings.EqualFold(u.Scheme, "http") {
			h := strings.ToLower(u.Hostname())
			if h == "127.0.0.1" || h == "localhost" || h == "::1" {
				u.Scheme = "https"
				*url = strings.TrimRight(u.String(), "/")
			}
		}
	}

	if *help {
		fmt.Println(ui.RenderHelp())
		return
	}
	if *check {
		cl := api.New(*url, *key)
		cl.AllowHTTP = *allowHTTP
		cl.SetTLSPin(*pin)
		var out map[string]any
		err := cl.Get(context.Background(), "/api/version", &out)
		fmt.Printf("url=%s pin=%q key=%t err=%v out=%v\n", *url, *pin, *key != "", err, out)
		return
	}
	currentURL := *url
	if *save {
		saveFileConfig(fileConfig{URL: currentURL, Key: *key, Chat: *chat, Model: *model,
			PinSHA256: *pin, AllowHTTP: *allowHTTP, Cookies: c.Cookies})
		saveCompanionURL(currentURL)
	}
	tuiModel := ui.New(ui.Options{
		Local: localActive, FirstRun: firstRun,
		StartLocal: func(ctx context.Context) (string, string, error) {
			lu, lk, err := attachStandalone(ctx)
			if err == nil {
				localActive = true
				c = loadFileConfig()
				c.Mode = "local"
				saveFileConfig(c)
			}
			return lu, lk, err
		},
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
		SavePin: func(p string) {
			*pin = p
			saveSharedAuth(currentURL, *key, p)
			saveFileConfig(fileConfig{URL: currentURL, Key: *key, Chat: *chat, Model: *model,
				PinSHA256: p, AllowHTTP: *allowHTTP,
				Theme: c.Theme, ThemeMode: c.ThemeMode, Cookies: c.Cookies})
		},
		LoadOutbox: loadOutbox,
		SaveOutbox: saveOutbox,
		SaveAuth: func(base, k, p string) {
			// a successful farm sign-in leaves local mode
			localActive = false
			c.Mode = ""
			currentURL = base
			*key = k
			if p != "" {
				*pin = p
			}
			saveSharedAuth(base, k, *pin)
			saveCompanionURL(base)
			saveFileConfig(fileConfig{URL: base, Key: k, Chat: *chat, Model: *model,
				PinSHA256: *pin, AllowHTTP: *allowHTTP,
				Theme: c.Theme, ThemeMode: c.ThemeMode, Cookies: c.Cookies})
		},
	})
	// Native terminal selection/copy/paste is the default: enabling mouse
	// reporting hijacks the terminal's own selection and makes drags laggy.
	// Opt in to in-app click targets (tool cards, agent rows) with LRF_MOUSE=1.
	progOpts := []tea.ProgramOption{tea.WithAltScreen()}
	if ui.MouseEnabled() {
		progOpts = append(progOpts, tea.WithMouseCellMotion())
	}
	p := tea.NewProgram(tuiModel, progOpts...)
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
