package ui

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/charmbracelet/bubbles/cursor"
	"github.com/charmbracelet/bubbles/textarea"
	"github.com/charmbracelet/bubbles/textinput"
	"github.com/charmbracelet/bubbles/viewport"
	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/glamour"
	"github.com/charmbracelet/glamour/styles"
	"github.com/charmbracelet/lipgloss"
	"github.com/charmbracelet/x/ansi"

	"github.com/dakotacookson/llama-rpc-farm/tui/internal/api"
)

var (
	accent      = lipgloss.Color("75")
	muted       = lipgloss.Color("244")
	good        = lipgloss.Color("78")
	warn        = lipgloss.Color("214")
	bad         = lipgloss.Color("203")
	panel       = lipgloss.Color("236")
	bg          = lipgloss.Color("234")
	borderCol   = lipgloss.Color("240")
	surface     = lipgloss.Color("235")
	surfaceUser = lipgloss.Color("237")
)

type Options struct {
	URL         string
	Key         string
	Chat        string
	Model       string
	User        string
	Pass        string
	Cookies     []api.SavedCookie
	PinSHA256   string
	AllowHTTP   bool
	Theme       string
	ThemeMode   string
	SaveSession func([]api.SavedCookie)
	SaveTheme   func(string, string)
	SaveURL     func(string)
	SavePin     func(string)
	SaveAuth    func(string, string, string)
}

type Model struct {
	client *api.Client
	opts   Options

	width  int
	height int

	chats    []api.Chat
	chat     api.Chat
	cfgData  api.Config
	settings api.Settings

	input    textarea.Model
	viewport viewport.Model

	busy      bool
	status    string
	notice    string
	err       string
	toolTrace []api.Tool
	curIndex  int

	sidebar       bool
	sidebarCursor int
	pendingQ      *question

	pendingImages     []string
	pendingImageNames []string
	pendingDocs       []string
	themes            []api.Theme
	themeFamily       string
	themeMode         string
	themeBG           string
	themeFG           string
	surfaceHex        string
	surfaceUserHex    string
	themePicker       bool
	themeCursor       int
	themePrevFamily   string
	themePrevMode     string
	modelPicker       bool
	modelCursor       int
	chatPicker        bool
	chatCursor        int
	cmdCursor         int
	cmdOpen           bool
	toolDetails       bool
	thinkingOpen      map[int]bool
	toolOpen          map[string]bool
	clickRegions      []clickRegion
	agentModalID      string
	agentData         map[string]any
	agentVP           viewport.Model
	agentErr          string
	agentPanel        bool
	agentPanelCursor  int
	agentSel          map[string]bool
	agentViewID       string
	sideAgentHits     []agentHit
	spinner           int
	spinning          bool
	anim              int
	animOn            bool
	started           bool
	exitHint          bool
	queue             []string
	listPicker        *listPicker
	artifactSources   map[string]string
	filePicker        *filePicker
	automationForm    *automationForm
	providerForm      *providerForm

	loginNeeded bool
	loginURL    textinput.Model
	loginUser   textinput.Model
	loginPass   textinput.Model
	loginFocus  int
	loginBusy   bool
	loginErr    string

	thinkPhrase int

	streamCh      chan tea.Msg
	streamCancel  context.CancelFunc
	eventsCancel  context.CancelFunc
	eventsCh      chan tea.Msg
	eventsStarted bool
	agentsCancel  context.CancelFunc
	agentsCh      chan tea.Msg
	agents        []map[string]any
	showAgents    bool
	todos         []api.Todo
	capacity      api.Capacity
	capModel      string
}

type clickRegion struct {
	Start int
	End   int
	Kind  string
	Index int
	ID    string
}

type agentHit struct {
	Start int
	End   int
	Col   int
	ID    string
}

type question struct {
	ID       string
	Title    string
	Items    []questionItem
	Page     int
	Cursor   int
	Selected []map[string]bool
}

type questionItem struct {
	Header   string
	Question string
	Options  []string
	Multi    bool
}

type pickerItem struct {
	ID       string
	Label    string
	Desc     string
	Selected bool
}

type listPicker struct {
	Kind   string
	Title  string
	Items  []pickerItem
	Cursor int
	Multi  bool
}

type filePickerItem struct {
	Name  string
	Path  string
	IsDir bool
}

type filePicker struct {
	Title    string
	Purpose  string
	Dir      string
	Items    []filePickerItem
	Cursor   int
	Selected map[string]bool
	Marked   map[string]bool
}

type formField struct {
	Label  string
	Input  textinput.Model
	Hidden bool
}

type automationForm struct {
	Fields []formField
	Focus  int
	Err    string
}

type providerForm struct {
	Fields       []formField
	Focus        int
	Err          string
	Title        string
	EditID       string
	Preset       bool
	Internal     bool
	InternalBase string
}

type commandSpec struct {
	Name string
	Desc string
	Arg  bool
}

var agentSpinnerFrames = []string{"◐", "◓", "◑", "◒"}

var thinkPhrases = []string{"Thinking", "Pondering", "Brainstorming",
	"Reasoning", "Gathering context", "Connecting the dots",
	"Working through it", "Formulating a plan", "Checking the details"}

var localCommands = []commandSpec{
	{"new", "Start a new chat", false},
	{"sessions", "Open the session picker", false},
	{"chats", "Open the session picker", false},
	{"open", "Open a session picker, or by id/number", false},
	{"delete", "Delete the active session", true},
	{"clear", "Clear the active session history", false},
	{"fork", "Fork the active session", true},
	{"archive", "Archive the active session", true},
	{"import", "Pick and import a session JSON file", false},
	{"export", "Export the active session", true},
	{"search", "Search saved sessions", true},
	{"model", "Switch the base chat model", false},
	{"provider-catalog", "List provider presets", false},
	{"provider-remove", "Choose a provider to remove", false},
	{"decision", "Switch the decision model", false},
	{"settings", "Show Harness settings", false},
	{"config", "Show capability config", false},
	{"skills", "List or select Skills", false},
	{"mcp", "List or select MCP servers", false},
	{"prompts", "List or select prompt commands", false},
	{"terminal", "Choose terminal on or off", false},
	{"machine", "Choose the terminal machine backend", false},
	{"collection", "Choose a memory collection", false},
	{"memory", "Choose a memory action", false},
	{"image", "Pick an image to attach", false},
	{"attach", "Pick a document to attach", false},
	{"tools", "Expand or collapse tool-call details", false},
	{"theme", "Open the theme picker", false},
	{"notifications", "Show notifications", false},
	{"artifacts", "List artifacts", false},
	{"artifact-download", "Pick an artifact to download", false},
	{"artifact-delete", "Pick an artifact to delete", false},
	{"agent", "Open a sub-agent by id or number", true},
	{"back", "Return from an agent view to the main chat", false},
	{"info", "Toggle the right info panel", false},
	{"agents", "Toggle the live sub-agent panel", false},
	{"agent-cancel", "Pick a sub-agent to cancel", false},
	{"automations", "List automations", false},
	{"automation-run", "Pick an automation to run", false},
	{"automation-toggle", "Pick an automation to pause/resume", false},
	{"automation-delete", "Pick an automation to delete", false},
	{"automation-create", "Open the new automation form", false},
	{"queue", "Show, remove, or clear queued messages", false},
	{"reload", "Reload everything from the farm", false},
	{"help", "Show all commands", false},
	{"quit", "Exit the terminal", false},
}

type layoutMsg struct{}
type chatsMsg struct{ chats []api.Chat }
type configMsg struct{ cfg api.Config }
type settingsMsg struct{ settings api.Settings }
type chatLoadedMsg struct{ chat api.Chat }
type chatThenSendMsg struct {
	chat api.Chat
	text string
}
type errMsg struct{ err error }
type loginMsg struct{}
type noticeMsg struct{ text string }
type streamStartedMsg struct{ ch chan tea.Msg }
type streamEventMsg struct{ ev map[string]any }
type streamDoneMsg struct{ err error }
type thinkTickMsg struct{}
type animTickMsg struct{}
type agentDetailMsg struct {
	id   string
	data map[string]any
	err  error
}
type agentTickMsg struct{}
type agentSpinMsg struct{}
type syncMsg struct{ ev map[string]any }
type syncClosedMsg struct{}
type commandDoneMsg struct {
	text   string
	err    error
	reload bool
}
type artifactsMsg struct{ items []string }
type themesMsg struct{ themes []api.Theme }
type appThemeMsg struct{ family, mode string }
type agentsMsg struct{ agents []map[string]any }
type agentEventMsg struct{ agent map[string]any }
type agentPickerMsg struct{ agents []map[string]any }
type automationsPickerMsg struct {
	jobs []map[string]any
	kind string
}
type listPickerMsg struct{ lp *listPicker }
type providerPresetMsg struct{ preset map[string]any }
type agentsDeletedMsg struct{ n int }
type todosMsg struct{ todos []api.Todo }
type capacityMsg struct {
	cap   api.Capacity
	model string
}
type agentsClosedMsg struct{}

func New(opts Options) *Model {
	ta := textarea.New()
	ta.Placeholder = "Message LRF Harness…  /help for commands"
	ta.ShowLineNumbers = false
	ta.CharLimit = 0
	ta.SetHeight(2)
	ta.FocusedStyle.CursorLine = lipgloss.NewStyle()
	ta.BlurredStyle.CursorLine = lipgloss.NewStyle()
	ta.FocusedStyle.EndOfBuffer = lipgloss.NewStyle()
	ta.BlurredStyle.EndOfBuffer = lipgloss.NewStyle()
	ta.Cursor.SetMode(cursor.CursorStatic)
	ta.Cursor.Blink = false
	ta.Focus()
	lurl := textinput.New()
	lurl.Placeholder = "http://127.0.0.1:8199"
	lurl.SetValue(opts.URL)
	lurl.CharLimit = 300
	lu := textinput.New()
	lu.Placeholder = "username"
	lu.Focus()
	lp := textinput.New()
	lp.Placeholder = "password"
	lp.EchoMode = textinput.EchoPassword
	lp.EchoCharacter = '•'
	client := api.New(opts.URL, opts.Key)
	client.AllowHTTP = opts.AllowHTTP
	client.OnTLSPin = opts.SavePin
	client.SetTLSPin(opts.PinSHA256)
	client.LoadCookies(opts.Cookies)
	themes := localThemes()
	family := opts.Theme
	if family == "" {
		family = "opencode"
	}
	found := false
	for _, t := range themes {
		if t.ID == family {
			found = true
			break
		}
	}
	if !found {
		family = "opencode"
	}
	mode := opts.ThemeMode
	if mode != "light" {
		mode = "dark"
	}
	m := &Model{
		opts:           opts,
		client:         client,
		input:          ta,
		viewport:       viewport.New(80, 20),
		agentVP:        viewport.New(80, 20),
		agentSel:       map[string]bool{},
		status:         "connecting…",
		sidebar:        false,
		showAgents:     true,
		themeBG:        "#2f333b",
		themeFG:        "#e6ecf7",
		surfaceHex:     "#24262b",
		surfaceUserHex: "#2b2f3a",
		loginURL:       lurl,
		loginUser:      lu,
		loginPass:      lp,
		thinkingOpen:   map[int]bool{},
		toolOpen:       map[string]bool{},
		themes:         themes,
		themeFamily:    family,
		themeMode:      mode,
	}
	m.applyTheme(family, mode)
	return m
}

func (m *Model) Init() tea.Cmd {
	if m.opts.User != "" {
		user, pass := m.opts.User, m.opts.Pass
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			if err := m.client.Login(ctx, user, pass); err != nil {
				return errMsg{err}
			}
			return loginMsg{}
		}
	}
	return tea.Batch(m.loadChats(), m.loadConfig(), m.loadSettings(), m.animCmd())
}

func (m *Model) loadChats() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		var out struct {
			Active string     `json:"active"`
			Chats  []api.Chat `json:"chats"`
		}
		if err := m.client.Get(ctx, "/api/assistant/chats", &out); err != nil {
			return errMsg{err}
		}
		return chatsMsg{out.Chats}
	}
}

func (m *Model) loadConfig() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		var cfg api.Config
		if err := m.client.Get(ctx, "/api/assistant/config", &cfg); err != nil {
			return errMsg{err}
		}
		return configMsg{cfg}
	}
}

func (m *Model) loadSettings() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		var out struct {
			Settings api.Settings `json:"settings"`
		}
		if err := m.client.Get(ctx, "/api/assistant/settings", &out); err != nil {
			return errMsg{err}
		}
		return settingsMsg{out.Settings}
	}
}

func (m *Model) loadThemes() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Themes []api.Theme `json:"themes"`
		}
		if err := m.client.Get(ctx, "/api/themes", &out); err != nil {
			return errMsg{err}
		}
		return themesMsg{out.Themes}
	}
}

func (m *Model) loadAppTheme() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out map[string]any
		if err := m.client.Get(ctx, "/api/settings", &out); err != nil {
			return errMsg{err}
		}
		return appThemeMsg{fmt.Sprint(out["theme_family"]), fmt.Sprint(out["theme_mode"])}
	}
}

func (m *Model) currentModel() string {
	if m.settings.ChatModel != "" {
		return m.settings.ChatModel
	}
	if len(m.cfgData.Chat) > 0 {
		return m.cfgData.Chat[0]
	}
	return ""
}

func (m *Model) loadAgents() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Agents []map[string]any `json:"agents"`
		}
		if err := m.client.Get(ctx, "/api/assistant/agents?chat_id="+urlQuery(m.chat.ID), &out); err != nil {
			return errMsg{err}
		}
		return agentsMsg{out.Agents}
	}
}

func (m *Model) loadTodos() tea.Cmd {
	chatID := m.chat.ID
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Todos []api.Todo `json:"todos"`
		}
		if err := m.client.Get(ctx, "/api/assistant/todos?chat_id="+urlQuery(chatID), &out); err != nil {
			return errMsg{err}
		}
		return todosMsg{out.Todos}
	}
}

func (m *Model) loadCapacity(model string) tea.Cmd {
	if model == "" {
		return nil
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Capacity api.Capacity `json:"capacity"`
		}
		if err := m.client.Get(ctx, "/api/assistant/agents?model="+urlQuery(model), &out); err != nil {
			return errMsg{err}
		}
		return capacityMsg{out.Capacity, model}
	}
}

func (m *Model) loadChat(id string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		var c api.Chat
		if err := m.client.Get(ctx, "/api/assistant/chats/"+id, &c); err != nil {
			return errMsg{err}
		}
		return chatLoadedMsg{c}
	}
}

func (m *Model) listenEvents() tea.Cmd {
	if m.eventsStarted {
		return nil
	}
	m.eventsStarted = true
	ch := make(chan tea.Msg, 32)
	ctx, cancel := context.WithCancel(context.Background())
	m.eventsCancel = cancel
	m.eventsCh = ch
	go func() {
		defer close(ch)
		err := m.client.EventStream(ctx, func(ev map[string]any) {
			select {
			case ch <- syncMsg{ev}:
			case <-ctx.Done():
			}
		})
		if err != nil && ctx.Err() == nil {
			ch <- errMsg{err}
		}
		ch <- syncClosedMsg{}
	}()
	return waitForStream(ch)
}

func waitMsg(ch <-chan tea.Msg) tea.Msg { return <-ch }

func (m *Model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	var cmds []tea.Cmd
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
		m.agentVP.Width = min(96, max(48, m.width-12))
		m.agentVP.Height = max(8, min(26, m.height-14))
		m.layout()
		return m, nil

	case loginMsg:
		m.loginNeeded = false
		m.loginBusy = false
		m.loginErr = ""
		m.status = "signed in"
		cmds = append(cmds, m.loadChats(), m.loadConfig(), m.loadSettings(), m.animCmd())

	case layoutMsg:
		m.layout()
		return m, nil

	case chatsMsg:
		m.chats = msg.chats
		cmds = append(cmds, m.animCmd())
		if !m.started {
			m.started = true
			found := false
			if m.opts.Chat != "" {
				for _, c := range m.chats {
					if c.ID == m.opts.Chat {
						m.chat = c
						found = true
						break
					}
				}
				if found {
					cmds = append(cmds, m.loadChat(m.chat.ID))
				}
			}
			if !found {
				m.chat = api.Chat{}
			}
		}
		m.status = "ready"
		if !m.eventsStarted && !m.loginNeeded {
			cmds = append(cmds, m.listenEvents())
		}

	case configMsg:
		m.cfgData = msg.cfg
		if m.settings.ChatModel == "" && len(msg.cfg.Chat) > 0 {
			m.settings.ChatModel = msg.cfg.Chat[0]
		}

	case settingsMsg:
		m.settings = msg.settings
		if m.opts.Model != "" {
			m.settings.ChatModel = m.opts.Model
		}
		if m.settings.ChatModel == "" && len(m.cfgData.Chat) > 0 {
			m.settings.ChatModel = m.cfgData.Chat[0]
		}
		cmds = append(cmds, m.loadCapacity(m.currentModel()))

	case themesMsg:
		m.themes = msg.themes
		m.applyTheme(m.themeFamily, m.themeMode)

	case appThemeMsg:
		if msg.family != "" {
			m.themeFamily = msg.family
		}
		if msg.mode != "" {
			m.themeMode = msg.mode
		}
		m.applyTheme(m.themeFamily, m.themeMode)

	case agentsMsg:
		incoming := msg.agents
		ids := map[string]bool{}
		for _, a := range incoming {
			ids[fmt.Sprint(a["id"])] = true
		}
		for _, a := range m.agents {
			id := fmt.Sprint(a["id"])
			st := fmt.Sprint(a["status"])
			if !ids[id] && (st == "done" || st == "error" || st == "cancelled") {
				incoming = append(incoming, a)
			}
		}
		m.agents = incoming
		m.refresh()
		if m.agentsCh != nil && m.anyRunningAgents() && !m.spinning {
			m.spinning = true
			return m, tea.Batch(waitForStream(m.agentsCh), tea.Tick(140*time.Millisecond, func(time.Time) tea.Msg { return agentSpinMsg{} }))
		}
		if m.agentsCh != nil {
			return m, waitForStream(m.agentsCh)
		}

	case agentPickerMsg:
		m.agents = msg.agents
		m.refresh()
		return m, nil

	case listPickerMsg:
		m.listPicker = msg.lp
		m.refresh()
		return m, nil

	case automationsPickerMsg:
		kind := msg.kind
		if kind == "" {
			kind = "automations"
		}
		lp := &listPicker{Kind: kind, Title: "Automations"}
		for _, j := range msg.jobs {
			id := fmt.Sprint(j["id"])
			name := fmt.Sprint(j["name"])
			if name == "" || name == "<nil>" {
				name = id
			}
			state := "enabled"
			if j["enabled"] == false {
				state = "paused"
			}
			desc := fmt.Sprintf("%s · %s · %s", state, fmt.Sprint(j["kind"]), fmt.Sprint(j["cron"]))
			lp.Items = append(lp.Items, pickerItem{ID: id, Label: name, Desc: desc})
		}
		m.listPicker = lp
		m.refresh()
		return m, nil

	case agentEventMsg:
		if msg.agent != nil {
			id := fmt.Sprint(msg.agent["id"])
			found := false
			for i, a := range m.agents {
				if fmt.Sprint(a["id"]) == id {
					m.agents[i] = msg.agent
					found = true
					break
				}
			}
			if !found {
				m.agents = append([]map[string]any{msg.agent}, m.agents...)
			}
			m.refresh()
			if m.agentsCh != nil && m.anyRunningAgents() && !m.spinning {
				m.spinning = true
				return m, tea.Batch(waitForStream(m.agentsCh), tea.Tick(140*time.Millisecond, func(time.Time) tea.Msg { return agentSpinMsg{} }))
			}
		}
		if m.agentsCh != nil {
			return m, waitForStream(m.agentsCh)
		}

	case agentsDeletedMsg:
		m.agentSel = map[string]bool{}
		return m, m.loadAgents()

	case agentsClosedMsg:
		m.agentsCh = nil
		return m, nil

	case todosMsg:
		m.todos = msg.todos
		m.refresh()
		return m, nil

	case capacityMsg:
		m.capacity = msg.cap
		m.capModel = msg.model
		m.refresh()
		return m, nil

	case agentDetailMsg:
		if msg.id == m.agentViewID {
			if msg.err != nil {
				m.agentErr = msg.err.Error()
			} else {
				m.agentErr = ""
				m.agentData = msg.data
			}
			m.refresh()
		}
		return m, nil

	case agentSpinMsg:
		if !m.anyRunningAgents() {
			m.spinning = false
			return m, nil
		}
		m.spinner = (m.spinner + 1) % len(agentSpinnerFrames)
		m.refresh()
		return m, tea.Tick(140*time.Millisecond, func(time.Time) tea.Msg { return agentSpinMsg{} })

	case agentTickMsg:
		if m.agentViewID == "" {
			return m, nil
		}
		return m, tea.Batch(m.loadAgentDetail(m.agentViewID),
			tea.Tick(time.Second, func(time.Time) tea.Msg { return agentTickMsg{} }))

	case chatThenSendMsg:
		m.chat = msg.chat
		if msg.chat.ID != "" {
			found := false
			for i := range m.chats {
				if m.chats[i].ID == msg.chat.ID {
					m.chats[i] = msg.chat
					found = true
					break
				}
			}
			if !found {
				m.chats = append([]api.Chat{msg.chat}, m.chats...)
			}
		}
		return m, m.beginSend(msg.text)

	case chatLoadedMsg:
		m.chat = msg.chat
		if msg.chat.ID != "" {
			found := false
			for i := range m.chats {
				if m.chats[i].ID == msg.chat.ID {
					m.chats[i] = msg.chat
					found = true
					break
				}
			}
			if !found {
				m.chats = append([]api.Chat{msg.chat}, m.chats...)
			}
		}
		m.toolTrace = nil
		m.curIndex = -1
		m.agents = nil
		m.refresh()
		cmds = append(cmds, m.animCmd(), m.loadAgents())
		if m.showAgents {
			cmds = append(cmds, m.listenAgents())
		}
		cmds = append(cmds, m.loadTodos(), m.loadCapacity(m.currentModel()))

	case streamStartedMsg:
		m.streamCh = msg.ch
		return m, waitForStream(msg.ch)

	case streamEventMsg:
		m.handleStreamEvent(msg.ev)
		if m.streamCh != nil {
			return m, waitForStream(m.streamCh)
		}

	case streamDoneMsg:
		m.busy = false
		m.streamCh = nil
		m.streamCancel = nil
		if msg.err != nil && m.status != "stopped" {
			m.err = msg.err.Error()
			m.status = "error"
		} else if m.status != "stopped" {
			m.status = "ready"
		}
		m.syncToolTrace()
		m.refresh()
		cmds = append(cmds, m.saveChatCmd(), m.loadChats())
		if m.status != "stopped" && len(m.queue) > 0 {
			text := m.queue[0]
			m.queue = m.queue[1:]
			cmds = append(cmds, m.sendChat(text))
		}

	case animTickMsg:
		m.anim++
		if m.needsAnim() {
			m.refresh()
			return m, tea.Tick(110*time.Millisecond,
				func(time.Time) tea.Msg { return animTickMsg{} })
		}
		m.animOn = false
		m.refresh()
		return m, nil

	case thinkTickMsg:
		if !m.busy {
			return m, nil
		}
		if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
			cur := m.chat.Messages[m.curIndex]
			if cur.Content != "" || cur.Reasoning != "" {
				return m, nil
			}
		}
		m.thinkPhrase = (m.thinkPhrase + 1) % len(thinkPhrases)
		m.refresh()
		return m, tea.Tick(2400*time.Millisecond, func(time.Time) tea.Msg { return thinkTickMsg{} })

	case syncMsg:
		m.handleSync(msg.ev)
		if t, _ := msg.ev["type"].(string); t == "chats" {
			action, _ := msg.ev["action"].(string)
			var ids []string
			if raw, ok := msg.ev["chat_ids"].([]any); ok {
				for _, v := range raw {
					if id := fmt.Sprint(v); id != "" && id != "<nil>" {
						ids = append(ids, id)
					}
				}
			}
			if id := fmt.Sprint(msg.ev["chat_id"]); id != "" && id != "<nil>" {
				ids = append(ids, id)
			}
			deletedActive := false
			if action == "deleted" && m.chat.ID != "" {
				for _, id := range ids {
					if id == m.chat.ID {
						deletedActive = true
						break
					}
				}
			}
			if deletedActive {
				if m.streamCancel != nil {
					m.streamCancel()
					m.streamCancel = nil
					m.streamCh = nil
				}
				m.busy = false
				m.chat = api.Chat{}
				m.toolTrace = nil
				m.curIndex = -1
				m.agents = nil
				m.err = ""
				m.notice = "Chat deleted"
				m.status = "chat deleted"
				deleted := make(map[string]bool, len(ids))
				for _, id := range ids {
					deleted[id] = true
				}
				kept := make([]api.Chat, 0, len(m.chats))
				for _, c := range m.chats {
					if !deleted[c.ID] {
						kept = append(kept, c)
					}
				}
				m.chats = kept
				cmds = append(cmds, m.newChatCmd(""))
			} else if action == "created" || action == "deleted" {
				cmds = append(cmds, m.loadChats())
			}
		}
		if m.eventsCh != nil {
			cmds = append(cmds, waitForStream(m.eventsCh))
		}
		if len(cmds) > 0 {
			return m, tea.Batch(cmds...)
		}
		return m, nil

	case syncClosedMsg:
		m.eventsCh = nil
		m.eventsStarted = false
		m.eventsCancel = nil
		return m, nil

	case artifactsMsg:
		m.notice = fmt.Sprintf("artifacts (%d):\n%s", len(msg.items), strings.Join(msg.items, "\n"))

	case commandDoneMsg:
		if msg.err != nil {
			m.err = msg.err.Error()
		} else if msg.text != "" {
			m.notice = msg.text
		}
		if msg.reload {
			cmds = append(cmds, m.loadChats(), m.loadConfig(), m.loadSettings())
		}
		cmds = append(cmds, func() tea.Msg { return layoutMsg{} })

	case providerPresetMsg:
		m.openProviderForm(msg.preset)

	case noticeMsg:
		m.notice = msg.text
		cmds = append(cmds, func() tea.Msg { return layoutMsg{} })

	case errMsg:
		if m.loginBusy {
			m.loginBusy = false
			m.loginErr = msg.err.Error()
			m.loginPass.SetValue("")
			return m, nil
		}
		var he *api.HTTPError
		if errors.As(msg.err, &he) && he.Status == 401 {
			m.loginNeeded = true
			m.loginErr = he.Msg
			m.status = "login required"
			m.loginFocus = 1
			m.loginFocusInputs()
			return m, textinput.Blink
		}
		if m.chat.ID == "" && len(m.chats) == 0 {
			m.loginNeeded = true
			m.loginErr = msg.err.Error()
			m.status = "connect to farm"
			m.loginFocus = 0
			m.loginFocusInputs()
			return m, textinput.Blink
		}
		m.err = msg.err.Error()
		m.status = "error"

	case tea.MouseMsg:
		if msg.Action == tea.MouseActionPress && msg.Button == tea.MouseButtonLeft {
			panelX := 2 + m.viewport.Width + 2
			for _, h := range m.sideAgentHits {
				y := msg.Y - 1
				x := msg.X
				if y >= h.Start && y <= h.End && x >= panelX+h.Col*16 && x < panelX+(h.Col+1)*16 {
					return m, m.openAgentCmd(h.ID)
				}
			}
			line := msg.Y - 1 + m.viewport.YOffset
			for _, r := range m.clickRegions {
				if line < r.Start-1 || line > r.End+1 {
					continue
				}
				if r.Kind == "thinking" {
					m.thinkingOpen[r.Index] = !m.thinkingOpen[r.Index]
				}
				if r.Kind == "tool" {
					m.toolOpen[r.ID] = !m.toolOpen[r.ID]
				}
				if r.Kind == "agent" {
					return m, m.openAgentCmd(r.ID)
				}
				m.refresh()
				return m, nil
			}
		}
		var cmd tea.Cmd
		m.viewport, cmd = m.viewport.Update(msg)
		return m, cmd

	case tea.KeyMsg:
		return m.handleKey(msg)
	}
	var cmd tea.Cmd
	m.input, cmd = m.input.Update(msg)
	if m.input.Focused() {
		m.input.Focus()
	}
	cmds = append(cmds, cmd)
	return m, tea.Batch(cmds...)
}

func waitForStream(ch <-chan tea.Msg) tea.Cmd {
	return func() tea.Msg { return <-ch }
}

func (m *Model) layout() {
	fixed := 9
	if len(m.queue) > 0 {
		fixed += len(m.queue) + 6
	}
	if n := len(m.pendingImageNames) + len(m.pendingDocs); n > 0 {
		fixed += n + 6
	}
	h := m.height - fixed
	if h < 5 {
		h = 5
	}
	w := m.width - 4
	if m.showAgents && w >= 110 {
		w -= 36
	}
	if w < 30 {
		w = 30
	}
	m.viewport.Width = w
	m.viewport.Height = h
	iw := w - 2
	if m.welcomeMode() {
		iw = min(78, max(48, m.width-12)) - 4
	}
	m.input.SetWidth(iw)
	m.input.SetHeight(2)
	m.refresh()
}

func (m *Model) handleKey(msg tea.KeyMsg) (tea.Model, tea.Cmd) {
	k := msg.String()
	if k == "ctrl+c" {
		m.exitHint = true
		if m.streamCancel != nil {
			m.streamCancel()
		}
		if m.eventsCancel != nil {
			m.eventsCancel()
		}
		return m, tea.Quit
	}
	if m.agentModalID != "" {
		switch k {
		case "esc":
			m.agentModalID = ""
			m.agentData = nil
			m.agentErr = ""
			m.refresh()
			return m, nil
		case "up":
			m.agentVP.LineUp(1)
			return m, nil
		case "down":
			m.agentVP.LineDown(1)
			return m, nil
		case "pgup":
			m.agentVP.ViewUp()
			return m, nil
		case "pgdown":
			m.agentVP.ViewDown()
			return m, nil
		}
		return m, nil
	}
	if m.agentViewID != "" {
		switch k {
		case "esc":
			m.agentViewID = ""
			m.agentData = nil
			m.agentErr = ""
			m.refresh()
			return m, nil
		case "up":
			m.viewport.LineUp(1)
			return m, nil
		case "down":
			m.viewport.LineDown(1)
			return m, nil
		case "pgup":
			m.viewport.ViewUp()
			return m, nil
		case "pgdown":
			m.viewport.ViewDown()
			return m, nil
		}
		return m, nil
	}
	if m.agentPanel {
		switch k {
		case "esc", "ctrl+a":
			m.agentPanel = false
			m.refresh()
			return m, nil
		case "up":
			m.agentPanelCursor--
			if m.agentPanelCursor < 0 {
				m.agentPanelCursor = 0
			}
			m.refresh()
			return m, nil
		case "down":
			m.agentPanelCursor++
			if m.agentPanelCursor >= len(m.agents) {
				m.agentPanelCursor = len(m.agents) - 1
			}
			if m.agentPanelCursor < 0 {
				m.agentPanelCursor = 0
			}
			m.refresh()
			return m, nil
		case " ":
			if m.agentPanelCursor >= 0 && m.agentPanelCursor < len(m.agents) {
				id := fmt.Sprint(m.agents[m.agentPanelCursor]["id"])
				m.agentSel[id] = !m.agentSel[id]
				m.refresh()
			}
			return m, nil
		case "a":
			for _, a := range m.agents {
				m.agentSel[fmt.Sprint(a["id"])] = true
			}
			m.refresh()
			return m, nil
		case "d":
			return m, m.deleteSelectedAgentsCmd()
		case "r":
			return m, m.loadAgents()
		case "enter":
			if m.agentPanelCursor >= 0 && m.agentPanelCursor < len(m.agents) {
				id := fmt.Sprint(m.agents[m.agentPanelCursor]["id"])
				m.agentPanel = false
				return m, m.openAgentCmd(id)
			}
		}
		return m, nil
	}
	if m.loginNeeded {
		if k == "ctrl+c" {
			return m, tea.Quit
		}
		if k == "tab" {
			m.loginFocus = (m.loginFocus + 1) % 3
			m.loginFocusInputs()
			return m, nil
		}
		if k == "shift+tab" {
			m.loginFocus = (m.loginFocus + 2) % 3
			m.loginFocusInputs()
			return m, nil
		}
		if k == "enter" {
			if m.loginBusy {
				return m, nil
			}
			m.loginBusy = true
			m.loginErr = ""
			return m, m.loginCmd()
		}
		if k == "esc" {
			return m, tea.Quit
		}
		var cmd tea.Cmd
		switch m.loginFocus {
		case 0:
			m.loginURL, cmd = m.loginURL.Update(msg)
		case 1:
			m.loginUser, cmd = m.loginUser.Update(msg)
		default:
			m.loginPass, cmd = m.loginPass.Update(msg)
		}
		return m, cmd
	}
	if m.providerForm != nil {
		f := m.providerForm
		switch k {
		case "esc":
			m.providerForm = nil
			m.refresh()
			return m, nil
		case "tab", "down":
			f.Fields[f.Focus].Input.Blur()
			for i := 0; i < len(f.Fields); i++ {
				f.Focus = (f.Focus + 1) % len(f.Fields)
				if !f.Fields[f.Focus].Hidden {
					break
				}
			}
			f.Fields[f.Focus].Input.Focus()
			return m, textinput.Blink
		case "shift+tab", "up":
			f.Fields[f.Focus].Input.Blur()
			for i := 0; i < len(f.Fields); i++ {
				f.Focus = (f.Focus - 1 + len(f.Fields)) % len(f.Fields)
				if !f.Fields[f.Focus].Hidden {
					break
				}
			}
			f.Fields[f.Focus].Input.Focus()
			return m, textinput.Blink
		case "enter":
			return m, m.submitProviderForm()
		}
		var cmd tea.Cmd
		f.Fields[f.Focus].Input, cmd = f.Fields[f.Focus].Input.Update(msg)
		return m, cmd
	}
	if m.automationForm != nil {
		f := m.automationForm
		switch k {
		case "esc":
			m.automationForm = nil
			m.refresh()
			return m, nil
		case "tab", "down":
			f.Fields[f.Focus].Input.Blur()
			f.Focus = (f.Focus + 1) % len(f.Fields)
			f.Fields[f.Focus].Input.Focus()
			return m, textinput.Blink
		case "shift+tab", "up":
			f.Fields[f.Focus].Input.Blur()
			f.Focus = (f.Focus - 1 + len(f.Fields)) % len(f.Fields)
			f.Fields[f.Focus].Input.Focus()
			return m, textinput.Blink
		case "enter":
			return m, m.submitAutomationForm()
		}
		var cmd tea.Cmd
		f.Fields[f.Focus].Input, cmd = f.Fields[f.Focus].Input.Update(msg)
		return m, cmd
	}
	if m.filePicker != nil {
		fp := m.filePicker
		switch k {
		case "esc":
			m.filePicker = nil
			m.refresh()
			return m, nil
		case "up":
			fp.Cursor--
			if fp.Cursor < 0 {
				fp.Cursor = 0
			}
			m.refresh()
			return m, nil
		case "down":
			fp.Cursor++
			if fp.Cursor >= len(fp.Items) {
				fp.Cursor = len(fp.Items) - 1
			}
			if fp.Cursor < 0 {
				fp.Cursor = 0
			}
			m.refresh()
			return m, nil
		case "left", "backspace":
			m.filePickerUp()
			return m, nil
		case " ":
			if fp.Purpose == "image" || fp.Purpose == "attach" {
				if fp.Cursor >= 0 && fp.Cursor < len(fp.Items) && !fp.Items[fp.Cursor].IsDir {
					path := fp.Items[fp.Cursor].Path
					fp.Marked[path] = !fp.Marked[path]
					m.refresh()
				}
			}
			return m, nil
		case "enter", "right":
			return m, m.filePickerEnter()
		}
		return m, nil
	}
	if m.listPicker != nil {
		lp := m.listPicker
		switch k {
		case "esc":
			m.listPicker = nil
			m.refresh()
			return m, nil
		case "up":
			lp.Cursor--
			if lp.Cursor < 0 {
				lp.Cursor = 0
			}
			m.refresh()
			return m, nil
		case "down":
			lp.Cursor++
			if lp.Cursor >= len(lp.Items) {
				lp.Cursor = len(lp.Items) - 1
			}
			if lp.Cursor < 0 {
				lp.Cursor = 0
			}
			m.refresh()
			return m, nil
		case " ":
			if lp.Multi && lp.Cursor >= 0 && lp.Cursor < len(lp.Items) {
				lp.Items[lp.Cursor].Selected = !lp.Items[lp.Cursor].Selected
				m.refresh()
			}
			return m, nil
		case "enter":
			if lp.Cursor >= 0 && lp.Cursor < len(lp.Items) {
				if !lp.Multi {
					for i := range lp.Items {
						lp.Items[i].Selected = i == lp.Cursor
					}
				}
				m.listPicker = nil
				return m, m.applyListPicker(lp)
			}
			m.listPicker = nil
			m.refresh()
			return m, nil
		}
		return m, nil
	}
	if m.chatPicker {
		switch k {
		case "esc":
			m.chatPicker = false
			m.refresh()
			return m, nil
		case "up":
			m.chatCursor--
			if m.chatCursor < 0 {
				m.chatCursor = 0
			}
			m.refresh()
			return m, nil
		case "down":
			m.chatCursor++
			if m.chatCursor >= len(m.chats) {
				m.chatCursor = len(m.chats) - 1
			}
			m.refresh()
			return m, nil
		case "enter":
			if m.chatCursor >= 0 && m.chatCursor < len(m.chats) {
				id := m.chats[m.chatCursor].ID
				m.chatPicker = false
				return m, m.loadChat(id)
			}
		}
		return m, nil
	}
	if m.commandMode() {
		rows := m.filteredCommands()
		if k == "esc" {
			m.input.Reset()
			m.layout()
			return m, nil
		}
		if k == "up" || k == "ctrl+p" {
			m.cmdCursor--
			if m.cmdCursor < 0 {
				m.cmdCursor = 0
			}
			m.refresh()
			return m, nil
		}
		if k == "down" || k == "ctrl+n" {
			m.cmdCursor++
			if m.cmdCursor >= len(rows) {
				m.cmdCursor = len(rows) - 1
			}
			if m.cmdCursor < 0 {
				m.cmdCursor = 0
			}
			m.refresh()
			return m, nil
		}
		if k == "tab" {
			if len(rows) > 0 {
				r := rows[m.cmdCursor]
				m.input.SetValue("/" + r.Name + " ")
				m.input.CursorEnd()
				m.layout()
			}
			return m, nil
		}
		if k == "enter" {
			if len(rows) == 0 {
				return m, nil
			}
			r := rows[m.cmdCursor]
			if r.Arg {
				m.input.SetValue("/" + r.Name + " ")
				m.input.CursorEnd()
				m.layout()
				return m, nil
			}
			m.input.Reset()
			m.layout()
			return m, m.runCommand(r.Name)
		}
	}
	if m.modelPicker {
		models := m.cfgData.Chat
		switch k {
		case "esc":
			m.modelPicker = false
			m.refresh()
			return m, nil
		case "up":
			m.modelCursor--
			if m.modelCursor < 0 {
				m.modelCursor = 0
			}
			m.refresh()
			return m, nil
		case "down":
			m.modelCursor++
			if m.modelCursor >= len(models) {
				m.modelCursor = len(models) - 1
			}
			m.refresh()
			return m, nil
		case "enter":
			if m.modelCursor >= 0 && m.modelCursor < len(models) {
				m.modelPicker = false
				return m, m.setModelCmd(models[m.modelCursor])
			}
		}
		return m, nil
	}
	if m.themePicker {
		switch k {
		case "esc":
			m.themePicker = false
			if m.themePrevFamily != "" {
				m.applyTheme(m.themePrevFamily, m.themePrevMode)
			}
			m.refresh()
			return m, nil
		case "up":
			m.themeCursor--
			if m.themeCursor < 0 {
				m.themeCursor = 0
			}
			m.previewSelectedTheme()
			return m, nil
		case "down":
			m.themeCursor++
			if m.themeCursor >= len(m.themes) {
				m.themeCursor = len(m.themes) - 1
			}
			m.previewSelectedTheme()
			return m, nil
		case "enter":
			if m.themeCursor >= 0 && m.themeCursor < len(m.themes) {
				t := m.themes[m.themeCursor]
				m.themePicker = false
				return m, m.applyThemeCmd(t)
			}
		}
		return m, nil
	}
	if k == "esc" {
		if m.streamCancel != nil {
			m.status = "stopped"
			m.streamCancel()
		}
		return m, nil
	}
	if k == "ctrl+n" {
		return m, m.newChatCmd("")
	}
	if k == "ctrl+b" {
		return m, m.openChatPicker()
	}
	if k == "ctrl+r" {
		return m, tea.Batch(m.loadChats(), m.loadConfig(), m.loadSettings())
	}
	if k == "ctrl+t" {
		m.toolDetails = !m.toolDetails
		m.refresh()
		return m, nil
	}
	if k == "ctrl+a" {
		if m.welcomeMode() || m.width < 110 {
			m.agentPanel = !m.agentPanel
			m.agentPanelCursor = 0
			m.refresh()
			return m, m.loadAgents()
		}
		m.showAgents = !m.showAgents
		if m.showAgents {
			m.layout()
			return m, m.listenAgents()
		}
		if m.agentsCancel != nil {
			m.agentsCancel()
			m.agentsCancel = nil
		}
		m.layout()
		return m, nil
	}
	if m.pendingQ != nil {
		q := m.pendingQ
		if k == "esc" {
			m.pendingQ = nil
			return m, m.answerQuestion(nil)
		}
		if k == "left" && q.Page > 0 {
			q.Page--
			q.Cursor = 0
			m.refresh()
			return m, nil
		}
		if k == "right" && q.Page < len(q.Items)-1 {
			q.Page++
			q.Cursor = 0
			m.refresh()
			return m, nil
		}
		if k == "up" {
			q.Cursor--
			if q.Cursor < 0 {
				q.Cursor = 0
			}
			m.refresh()
			return m, nil
		}
		if k == "down" {
			opts := q.Options()
			q.Cursor++
			if q.Cursor >= len(opts) {
				q.Cursor = len(opts) - 1
			}
			if q.Cursor < 0 {
				q.Cursor = 0
			}
			m.refresh()
			return m, nil
		}
		if k == " " || k == "space" {
			if q.Page < len(q.Items) && q.Items[q.Page].Multi && q.Cursor < len(q.Options()) {
				label := q.Options()[q.Cursor]
				sel := q.Selected[q.Page]
				if sel[label] {
					delete(sel, label)
				} else {
					sel[label] = true
				}
			}
			m.refresh()
			return m, nil
		}
		if k == "enter" {
			if q.Page < len(q.Items) {
				opts := q.Options()
				if q.Cursor >= 0 && q.Cursor < len(opts) {
					label := opts[q.Cursor]
					if !q.Items[q.Page].Multi {
						q.Selected[q.Page] = map[string]bool{label: true}
					}
				}
				if q.Page < len(q.Items)-1 {
					q.Page++
					q.Cursor = 0
					m.refresh()
					return m, nil
				}
				answers := make([]map[string]any, 0, len(q.Items))
				for i := range q.Items {
					var chosen []string
					for k, v := range q.Selected[i] {
						if v {
							chosen = append(chosen, k)
						}
					}
					answers = append(answers, map[string]any{"selected": chosen})
				}
				return m, m.answerQuestion(answers)
			}
		}
		return m, nil
	}
	if k == "alt+up" || k == "ctrl+up" {
		m.viewport.ScrollUp(3)
		return m, nil
	}
	if k == "alt+down" || k == "ctrl+down" {
		m.viewport.ScrollDown(3)
		return m, nil
	}
	if k == "pgup" {
		m.viewport.ViewUp()
		return m, nil
	}
	if k == "pgdown" {
		m.viewport.ViewDown()
		return m, nil
	}
	if k == "ctrl+u" {
		m.viewport.ViewUp()
		return m, nil
	}
	if k == "ctrl+d" {
		m.viewport.ViewDown()
		return m, nil
	}
	if k == "enter" {
		text := strings.TrimSpace(m.input.Value())
		if text == "" {
			return m, nil
		}
		if strings.HasPrefix(text, "/") {
			m.input.Reset()
			return m, m.runCommand(strings.TrimSpace(strings.TrimPrefix(text, "/")))
		}
		m.input.Reset()
		if m.busy {
			m.queue = append(m.queue, text)
			m.err = ""
			m.notice = fmt.Sprintf("message queued (%d)", len(m.queue))
			m.refresh()
			return m, nil
		}
		return m, m.sendChat(text)
	}
	if k == "shift+enter" || k == "ctrl+j" || k == "alt+enter" {
		m.input.InsertString("\n")
		return m, nil
	}
	var cmd tea.Cmd
	m.input, cmd = m.input.Update(msg)
	if m.input.Focused() {
		m.input.Focus()
	}
	return m, cmd
}

func (m *Model) loginCmd() tea.Cmd {
	base := normalizeFarmURL(m.loginURL.Value())
	user, pass := m.loginUser.Value(), m.loginPass.Value()
	return func() tea.Msg {
		if base == "" {
			return errMsg{errors.New("farm URL is required")}
		}
		oldBase := m.client.Base
		m.client.Base = base
		m.opts.URL = base
		oldU, _ := url.Parse(oldBase)
		newU, _ := url.Parse(base)
		if oldU == nil || newU == nil || !strings.EqualFold(oldU.Host, newU.Host) {
			m.client.SetTLSPin("")
		} else {
			m.client.SetTLSPin(m.client.TLSPin())
		}
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if err := m.client.Login(ctx, user, pass); err != nil {
			return errMsg{err}
		}
		m.loginURL.SetValue(base)
		if m.opts.SaveURL != nil {
			m.opts.SaveURL(base)
		}
		if key, err := m.client.MyKey(ctx); err == nil && key != "" {
			m.client.Key = key
			if m.opts.SaveAuth != nil {
				m.opts.SaveAuth(base, key, m.client.TLSPin())
			}
		}
		if m.opts.SaveSession != nil {
			m.opts.SaveSession(m.client.SaveCookies())
		}
		return loginMsg{}
	}
}

func (m *Model) loginFocusInputs() {
	m.loginURL.Blur()
	m.loginUser.Blur()
	m.loginPass.Blur()
	switch m.loginFocus {
	case 0:
		m.loginURL.Focus()
	case 1:
		m.loginUser.Focus()
	default:
		m.loginPass.Focus()
	}
}

func normalizeFarmURL(raw string) string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return ""
	}
	if !strings.Contains(raw, "://") {
		raw = "https://" + raw
	}
	return strings.TrimRight(raw, "/")
}

func (m *Model) sendChat(text string) tea.Cmd {
	if m.busy {
		return nil
	}
	if m.chat.ID == "" {
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var c api.Chat
			if err := m.client.Post(ctx, "/api/assistant/chats",
				map[string]any{"title": ""}, &c); err != nil {
				return errMsg{err}
			}
			return chatThenSendMsg{chat: c, text: text}
		}
	}
	return m.beginSend(text)
}

func (m *Model) beginSend(text string) tea.Cmd {
	chatID := m.chat.ID
	model := m.settings.ChatModel
	if model == "" && len(m.cfgData.Chat) > 0 {
		model = m.cfgData.Chat[0]
	}
	m.err = ""
	m.notice = ""
	m.toolTrace = nil
	images := append([]string{}, m.pendingImages...)
	if text == "" && (len(images) > 0 || len(m.pendingDocs) > 0) {
		text = "[attachment]"
	}
	m.pendingImages = nil
	m.pendingImageNames = nil
	m.pendingDocs = nil
	m.chat.Messages = append(m.chat.Messages, api.Message{Role: "user", Content: text})
	m.curIndex = len(m.chat.Messages)
	m.chat.Messages = append(m.chat.Messages, api.Message{Role: "assistant"})
	m.busy = true
	m.thinkPhrase = 0
	m.status = "generating…"
	body := map[string]any{
		"model":            model,
		"capability":       "chat",
		"decision_model":   m.settings.DecisionModel,
		"messages":         m.chat.Messages[:len(m.chat.Messages)-1],
		"system_prompt":    m.settings.SystemPrompt,
		"skills":           m.settings.Skills,
		"mcp_servers":      m.settings.MCPServers,
		"plugin_tools":     m.settings.PluginTools,
		"prompts":          m.settings.Prompts,
		"terminal_enabled": m.settings.Terminal,
		"collection":       m.settings.Collection,
		"embedding_model":  m.settings.EmbeddingModel,
		"chat_id":          chatID,
		"images":           images,
	}
	ctx, cancel := context.WithCancel(context.Background())
	m.streamCancel = cancel
	ch := make(chan tea.Msg, 128)
	m.streamCh = ch
	go func() {
		defer close(ch)
		err := m.client.Stream(ctx, "/api/assistant/chat", body, func(ev map[string]any) error {
			select {
			case ch <- streamEventMsg{ev}:
			case <-ctx.Done():
				return ctx.Err()
			}
			return nil
		})
		ch <- streamDoneMsg{err}
	}()
	m.layout()
	return tea.Batch(waitForStream(ch), m.animCmd(),
		tea.Tick(2400*time.Millisecond,
			func(time.Time) tea.Msg { return thinkTickMsg{} }))
}

func (m *Model) handleStreamEvent(ev map[string]any) {
	if v, ok := ev["error"]; ok && v != nil {
		m.err = fmt.Sprint(v)
	}
	if a, ok := ev["ask_user"].(map[string]any); ok {
		m.pendingQ = parseQuestion(a)
		m.status = "question"
	}
	if t, ok := ev["todos"].(map[string]any); ok {
		if raw, ok := t["todos"].([]any); ok {
			m.todos = nil
			for _, r := range raw {
				if mm, ok := r.(map[string]any); ok {
					m.todos = append(m.todos, api.Todo{
						Content:  fmt.Sprint(mm["content"]),
						Status:   fmt.Sprint(mm["status"]),
						Priority: fmt.Sprint(mm["priority"]),
					})
				}
			}
		}
	}
	if d, ok := ev["choices"].([]any); ok && len(d) > 0 {
		ch, _ := d[0].(map[string]any)
		delta, _ := ch["delta"].(map[string]any)
		if s, ok := delta["content"].(string); ok && s != "" {
			m.appendAssistant(s)
		}
		if s, ok := delta["reasoning_content"].(string); ok && s != "" {
			m.appendReasoning(s)
		}
		if s, ok := delta["reasoning"].(string); ok && s != "" {
			m.appendReasoning(s)
		}
	}
	if tc, ok := ev["tool_call"].(map[string]any); ok {
		m.upsertTool(tc, false)
		m.syncToolTrace()
	}
	if tc, ok := ev["tool_call_delta"].(map[string]any); ok {
		m.upsertTool(tc, true)
		m.syncToolTrace()
	}
	if tr, ok := ev["tool_result"].(map[string]any); ok {
		name, _ := tr["name"].(string)
		out, _ := tr["output"].(string)
		for i := len(m.toolTrace) - 1; i >= 0; i-- {
			if m.toolTrace[i].Name == name && m.toolTrace[i].Output == "" {
				m.toolTrace[i].Output = out
				break
			}
		}
		if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
			segs := m.chat.Messages[m.curIndex].Segments
			for j := len(segs) - 1; j >= 0; j-- {
				if segs[j].Type == "tool" && segs[j].Name == name && segs[j].Output == "" {
					segs[j].Output = out
					break
				}
			}
		}
		m.syncToolTrace()
	}
	m.refresh()
}

func (m *Model) appendAssistant(s string) {
	if m.curIndex < 0 || m.curIndex >= len(m.chat.Messages) {
		return
	}
	msg := &m.chat.Messages[m.curIndex]
	msg.Content += s
	msg.Tools = append([]api.Tool(nil), m.toolTrace...)
	if n := len(msg.Segments); n > 0 && msg.Segments[n-1].Type == "text" {
		msg.Segments[n-1].Text += s
	} else {
		msg.Segments = append(msg.Segments, api.Segment{Type: "text", Text: s})
	}
}
func (m *Model) appendReasoning(s string) {
	if m.curIndex < 0 || m.curIndex >= len(m.chat.Messages) {
		return
	}
	m.chat.Messages[m.curIndex].Reasoning += s
}

func (m *Model) upsertTool(tc map[string]any, delta bool) {
	name, _ := tc["name"].(string)
	var args string
	if v, ok := tc["arguments"]; ok {
		switch x := v.(type) {
		case string:
			args = x
		default:
			b, _ := json.Marshal(x)
			args = string(b)
		}
	}
	for i := len(m.toolTrace) - 1; i >= 0; i-- {
		if m.toolTrace[i].Name == name && m.toolTrace[i].Output == "" {
			if args != "" {
				if delta {
					m.toolTrace[i].Args += args
				} else {
					m.toolTrace[i].Args = args
				}
			}
			if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
				segs := m.chat.Messages[m.curIndex].Segments
				for j := len(segs) - 1; j >= 0; j-- {
					if segs[j].Type == "tool" && segs[j].Name == name && segs[j].Output == "" {
						segs[j].Args = m.toolTrace[i].Args
						break
					}
				}
			}
			return
		}
	}
	m.toolTrace = append(m.toolTrace, api.Tool{Name: name, Args: args})
	if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
		m.chat.Messages[m.curIndex].Segments = append(
			m.chat.Messages[m.curIndex].Segments,
			api.Segment{Type: "tool", Name: name, Args: args})
	}
}

func (m *Model) saveChatCmd() tea.Cmd {
	chatID := m.chat.ID
	messages := append([]api.Message(nil), m.chat.Messages...)
	harnessID := strings.TrimSpace(m.settings.DesktopHarness)
	workspace := ""
	for _, h := range m.cfgData.DesktopHarnesses {
		if h.ID == harnessID {
			workspace = h.Workspace
			break
		}
	}
	return func() tea.Msg {
		if chatID == "" {
			return nil
		}
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		err := m.client.Post(ctx, "/api/assistant/chats/"+chatID, map[string]any{
			"messages":    messages,
			"pinned_docs": m.chat.PinnedDocs,
			"workspace":   workspace,
			"harness_id":  harnessID,
		}, nil)
		if err != nil {
			var he *api.HTTPError
			if errors.As(err, &he) && he.Status == 404 {
				return nil
			}
			return errMsg{err}
		}
		return nil
	}
}

func (m *Model) newChatCmd(title string) tea.Cmd {
	m.chat = api.Chat{}
	m.toolTrace = nil
	m.curIndex = -1
	m.agents = nil
	m.err = ""
	m.notice = "new chat"
	m.refresh()
	return nil
}

func (m *Model) handleSync(ev map[string]any) {
	t, _ := ev["type"].(string)
	switch t {
	case "chats":
		if action, _ := ev["action"].(string); action != "" {
			m.status = "synced"
		}
	case "notification":
		n, _ := ev["notification"].(map[string]any)
		if n != nil {
			m.notice = fmt.Sprint(n["summary"])
		}
	case "theme":
		m.status = "theme changed"
	case "artifacts":
		// refreshed on demand
	}
}

func (m *Model) refresh() {
	atBottom := m.viewport.AtBottom()
	m.viewport.SetContent(m.renderLog())
	if m.themePicker {
		off := m.themeCursor - m.viewport.Height/2
		if off < 0 {
			off = 0
		}
		m.viewport.SetYOffset(off)
		return
	}
	if m.modelPicker || m.chatPicker {
		return
	}
	if atBottom {
		m.viewport.GotoBottom()
	}
}

func (m *Model) renderThinkingBlock(idx int, msg api.Message, width int) string {
	open := m.thinkingOpen[idx]
	arrow := "▸"
	if open {
		arrow = "▾"
	}
	label := arrow + " Thinking · click"
	streaming := m.busy && m.curIndex == idx
	if streaming {
		label += " · streaming…"
	}
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(label) + "\n")
	if msg.Reasoning != "" && open {
		b.WriteString(lipgloss.NewStyle().Foreground(lipgloss.Color(m.themeFG)).Render(msg.Reasoning) + "\n")
	}
	if msg.Reasoning == "" {
		phrase := thinkPhrases[m.thinkPhrase%len(thinkPhrases)]
		b.WriteString(lipgloss.NewStyle().Foreground(accent).Italic(true).Render(phrase+"…") + "\n")
	}
	bg := mixHex(m.surfaceHex, m.themeBG, 0.55)
	box := lipgloss.NewStyle().Padding(0, 1).Width(max(30, width)).Render(strings.TrimRight(b.String(), "\n"))
	return paintBlock(box, bg, max(30, width))
}

func (m *Model) renderToolCard(key string, t api.Tool, width int) string {
	open := m.toolDetails || m.toolOpen[key]
	arrow := "▸"
	if open {
		arrow = "▾"
	}
	raw := strings.TrimSpace(t.Output)
	running := raw == ""
	failed := strings.HasPrefix(raw, "[error]") || (strings.HasPrefix(raw, "[exit ") && !strings.HasPrefix(raw, "[exit 0]"))
	dot := lipgloss.NewStyle().Foreground(good).Render("✓")
	state := lipgloss.NewStyle().Foreground(good).Render("done")
	stateCol := good
	if running {
		dot = lipgloss.NewStyle().Foreground(accent).Render(agentSpinnerFrames[m.anim%len(agentSpinnerFrames)])
		state = lipgloss.NewStyle().Foreground(accent).Render("running")
		stateCol = accent
	} else if failed {
		dot = lipgloss.NewStyle().Foreground(bad).Render("✕")
		state = lipgloss.NewStyle().Foreground(bad).Render("error")
		stateCol = bad
	}
	header := arrow + " " + dot + " " + lipgloss.NewStyle().Foreground(lipgloss.Color("252")).Bold(true).Render(t.Name) + "  " + state
	var body strings.Builder
	if open {
		args := summarizeToolArgs(t, max(20, width-12))
		if args != "" {
			body.WriteString("\n" + lipgloss.NewStyle().Foreground(muted).Render(truncate(args, max(20, width-8))))
		}
		out := summarizeToolOutput(t, max(20, width-12))
		if out != "" {
			body.WriteString("\n" + lipgloss.NewStyle().Foreground(muted).Render("→ "+truncate(out, max(20, width-10))))
		}
	}
	box := lipgloss.NewStyle().
		Border(lipgloss.RoundedBorder()).
		BorderForeground(stateCol).
		Padding(0, 1).
		Width(max(24, width-2)).
		Render(header + body.String())
	return paintBlock(box, mixHex(m.surfaceHex, m.themeBG, 0.30), lipgloss.Width(box))
}

func (m *Model) renderToolBlock(idx int, tools []api.Tool, width int) string {
	names := make([]string, 0, 3)
	seen := map[string]bool{}
	for _, t := range tools {
		if !seen[t.Name] {
			seen[t.Name] = true
			names = append(names, t.Name)
		}
	}
	arrow := "▸"
	if m.toolDetails {
		arrow = "▾"
	}
	label := fmt.Sprintf("%s %d tool call%s", arrow, len(tools), plural(len(tools)))
	if len(names) > 0 {
		label += " · " + truncate(strings.Join(names, ", "), 34)
	}
	if !m.toolDetails {
		label += " · ctrl+t"
	}
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render(label) + "\n")
	if m.toolDetails {
		for i, t := range tools {
			if i > 0 {
				b.WriteString("\n")
			}
			b.WriteString(renderToolCompact(t, width-2, m.anim))
		}
	}
	bg := mixHex(m.surfaceHex, m.themeBG, 0.35)
	boxW := max(30, width)
	box := lipgloss.NewStyle().Padding(0, 1).Width(boxW).Render(strings.TrimRight(b.String(), "\n"))
	return paintBlock(box, bg, boxW)
}

func plural(n int) string {
	if n == 1 {
		return ""
	}
	return "s"
}

func renderToolCompact(t api.Tool, width, frame int) string {
	raw := strings.TrimSpace(t.Output)
	running := raw == ""
	failed := strings.HasPrefix(raw, "[error]") || (strings.HasPrefix(raw, "[exit ") && !strings.HasPrefix(raw, "[exit 0]"))
	dot := lipgloss.NewStyle().Foreground(good).Render("✓")
	state := lipgloss.NewStyle().Foreground(good).Render("done")
	if running {
		dot = lipgloss.NewStyle().Foreground(accent).Render(agentSpinnerFrames[frame%len(agentSpinnerFrames)])
		state = lipgloss.NewStyle().Foreground(accent).Render("running")
	} else if failed {
		dot = lipgloss.NewStyle().Foreground(bad).Render("✕")
		state = lipgloss.NewStyle().Foreground(bad).Render("error")
	}
	line := "  " + dot + " " + lipgloss.NewStyle().Foreground(lipgloss.Color("252")).Bold(true).Render(t.Name) +
		"  " + state
	args := summarizeToolArgs(t, max(20, width-24))
	if args != "" {
		line += "\n      " + lipgloss.NewStyle().Foreground(muted).Render(truncate(args, max(20, width-6)))
	}
	out := summarizeToolOutput(t, max(20, width-10))
	if out != "" {
		line += "\n      " + lipgloss.NewStyle().Foreground(muted).Render("→ "+truncate(out, max(20, width-10)))
	}
	return line + "\n"
}

func (m *Model) syncToolTrace() {
	if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
		m.chat.Messages[m.curIndex].Tools = append([]api.Tool(nil), m.toolTrace...)
	}
}

func (m *Model) renderAssistantText(text string) string {
	var ab strings.Builder
	ab.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("◆ Harness") + "\n")
	r := newMarkdownRenderer(max(20, m.viewport.Width-8))
	if out, err := r.Render(text); err == nil {
		ab.WriteString(strings.TrimRight(out, "\n"))
	} else {
		ab.WriteString(text)
	}
	boxW := max(30, m.viewport.Width-4)
	box := lipgloss.NewStyle().Padding(0, 1).Width(boxW).
		Render(strings.TrimRight(ab.String(), "\n"))
	return paintBlock(box, m.surfaceHex, boxW)
}

func (m *Model) renderLog() string {
	m.clickRegions = nil
	if m.agentViewID != "" {
		if m.agentData == nil {
			if m.agentErr != "" {
				return "agent error: " + m.agentErr + "\n\nesc back"
			}
			return "loading agent…\n\nesc back · /back"
		}
		return renderAgentDetail(m.agentData, m.viewport.Width) + "\n" +
			lipgloss.NewStyle().Foreground(muted).Render("esc back · /back · pgup/pgdn scroll") + "\n"
	}
	var b strings.Builder
	if len(m.chat.Messages) == 0 {
		b.WriteString("\n")
		b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("◆ Harness") + "\n\n")
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("Ask anything. Use /help for commands, /model to switch models, /theme to restyle.") + "\n")
		return b.String()
	}
	for idx, msg := range m.chat.Messages {
		if msg.Role == "system" {
			continue
		}
		if msg.Role == "user" {
			inner := lipgloss.NewStyle().Foreground(accent).Bold(true).Render("You") + "\n" +
				lipgloss.NewStyle().Foreground(lipgloss.Color(m.themeFG)).Render(msg.Content)
			block := lipgloss.NewStyle().
				Border(lipgloss.ThickBorder(), false, false, false, true).
				BorderForeground(accent).
				Padding(0, 1).
				Render(inner)
			width := min(m.viewport.Width-4, maxLineWidth(block)+1)
			b.WriteString(paintBlock(block, m.surfaceUserHex, width) + "\n\n")
			continue
		}
		if msg.Reasoning != "" || (m.busy && m.curIndex == idx && msg.Content == "") {
			lineNo := strings.Count(b.String(), "\n")
			tb := m.renderThinkingBlock(idx, msg, m.viewport.Width-4)
			if msg.Reasoning != "" {
				lines := strings.Count(tb, "\n") + 1
				m.clickRegions = append(m.clickRegions, clickRegion{Start: lineNo, End: lineNo + lines - 1, Kind: "thinking", Index: idx})
			}
			b.WriteString(tb + "\n\n")
		}
		if len(msg.Segments) > 0 {
			for si, seg := range msg.Segments {
				if seg.Type == "tool" {
					lineNo := strings.Count(b.String(), "\n")
					key := fmt.Sprintf("%d:%d", idx, si)
					tool := api.Tool{Name: seg.Name, Args: seg.Args, Output: seg.Output}
					tb := m.renderToolCard(key, tool, m.viewport.Width-4)
					lines := strings.Count(tb, "\n") + 1
					m.clickRegions = append(m.clickRegions, clickRegion{Start: lineNo, End: lineNo + lines - 1, Kind: "tool", Index: idx, ID: key})
					b.WriteString(tb + "\n\n")
				} else if strings.TrimSpace(seg.Text) != "" {
					b.WriteString(m.renderAssistantText(seg.Text) + "\n\n")
				}
			}
		} else {
			for ti, tool := range msg.Tools {
				lineNo := strings.Count(b.String(), "\n")
				key := fmt.Sprintf("%d:%d", idx, ti)
				tb := m.renderToolCard(key, tool, m.viewport.Width-4)
				lines := strings.Count(tb, "\n") + 1
				m.clickRegions = append(m.clickRegions, clickRegion{Start: lineNo, End: lineNo + lines - 1, Kind: "tool", Index: idx, ID: key})
				b.WriteString(tb + "\n\n")
			}
			if msg.Content != "" {
				b.WriteString(m.renderAssistantText(msg.Content) + "\n\n")
			}
		}
	}
	if len(m.agents) > 0 {
		b.WriteString("\n" + lipgloss.NewStyle().Foreground(muted).Bold(true).Render("Sub-agents") + "\n")
		for i, a := range m.agents {
			if i >= 6 {
				break
			}
			id := fmt.Sprint(a["id"])
			name := fmt.Sprint(a["name"])
			if name == "" || name == "<nil>" {
				name = id
			}
			status := fmt.Sprint(a["status"])
			dot := "○"
			if status == "running" || status == "queued" {
				dot = agentSpinnerFrames[m.spinner%len(agentSpinnerFrames)]
			}
			if status == "error" || status == "failed" {
				dot = "●"
			}
			lineNo := strings.Count(b.String(), "\n")
			line := "  " + dot + " " + truncate(name, 26) + "  " + status + " · click"
			m.clickRegions = append(m.clickRegions, clickRegion{Start: lineNo, End: lineNo, Kind: "agent", ID: id})
			if i == 0 {
				line = highlightSelected(line)
			}
			b.WriteString(line + "\n")
		}
	}
	return b.String()
}

func highlightSelected(s string) string {
	return "\x1b[7m" + s + "\x1b[0m"
}

func renderListPicker(lp *listPicker, limit int) string {
	var b strings.Builder
	hint := "↑/↓ choose · enter apply · esc close"
	if lp.Multi {
		hint = "↑/↓ choose · space toggle · enter apply · esc close"
	}
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(lp.Title) + "  " +
		lipgloss.NewStyle().Foreground(muted).Render(hint) + "\n\n")
	if len(lp.Items) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("No items."))
		return b.String()
	}
	start, end := windowRange(len(lp.Items), lp.Cursor, limit)
	for i := start; i < end; i++ {
		it := lp.Items[i]
		mark := "  "
		if i == lp.Cursor {
			mark = "▸ "
		}
		check := " "
		if lp.Multi {
			check = "[ ]"
			if it.Selected {
				check = "[x]"
			}
		}
		label := truncate(it.Label, 34)
		line := mark + check + " " + label
		if it.Desc != "" {
			room := max(20, 58-len(label))
			line += "  " + lipgloss.NewStyle().Foreground(muted).Render(truncate(it.Desc, room))
		}
		if i == lp.Cursor {
			line = highlightSelected(line)
		}
		b.WriteString(line + "\n")
	}
	return b.String()
}

func renderCommandPalette(rows []commandSpec, cursor, limit int) string {
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("Commands") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("type to filter · ↑/↓ move · tab complete · enter run · esc clear") + "\n\n")
	if len(rows) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("No matching commands."))
		return b.String()
	}
	start, end := windowRange(len(rows), cursor, limit)
	for i := start; i < end; i++ {
		r := rows[i]
		mark := "  "
		if i == cursor {
			mark = "▸ "
		}
		line := mark + lipgloss.NewStyle().Foreground(accent).Render("/"+r.Name)
		line += "  " + lipgloss.NewStyle().Foreground(muted).Render(r.Desc)
		if i == cursor {
			line = highlightSelected(line)
		}
		b.WriteString(line + "\n")
	}
	return b.String()
}

func renderChatPicker(chats []api.Chat, current string, cursor, limit int) string {
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("Sessions") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("↑/↓ choose · enter open · esc close") + "\n\n")
	if len(chats) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("No chats yet. Use /new to start one."))
		return b.String()
	}
	start, end := windowRange(len(chats), cursor, limit)
	for i := start; i < end; i++ {
		c := chats[i]
		mark := "  "
		if i == cursor {
			mark = "▸ "
		}
		title := truncate(c.Title, 64)
		tag := ""
		if c.ID == current {
			tag = lipgloss.NewStyle().Foreground(good).Render("  current")
		}
		backend := "Farm"
		if c.HarnessID != "" && c.HarnessID != "none" {
			backend = c.HarnessID
		}
		if c.Workspace != "" && c.Workspace != "none" {
			backend += " · " + c.Workspace
		}
		line := mark + title + tag + "\n    " +
			lipgloss.NewStyle().Foreground(muted).Render(truncate(backend, 72))
		if i == cursor {
			line = highlightSelected(line)
		}
		b.WriteString(line + "\n")
	}
	return b.String()
}

func newMarkdownRenderer(width int) *glamour.TermRenderer {
	cfg := styles.DarkStyleConfig
	accentHex := "#2dd5b7"
	textHex := "#c1c497"
	mutedHex := "#849273"
	surfaceHex := "#19221f"
	cfg.H1.Prefix = ""
	cfg.H2.Prefix = ""
	cfg.H3.Prefix = ""
	cfg.H4.Prefix = ""
	cfg.H5.Prefix = ""
	cfg.H6.Prefix = ""
	for _, h := range []*struct {
		Color  *string
		Prefix string
	}{
		{cfg.H1.Color, cfg.H1.Prefix},
	} {
		_ = h
	}
	cfg.Heading.Color = &accentHex
	cfg.H1.Color = &accentHex
	cfg.H2.Color = &accentHex
	cfg.H3.Color = &accentHex
	cfg.H4.Color = &accentHex
	cfg.H5.Color = &accentHex
	cfg.H6.Color = &accentHex
	cfg.Text.Color = &textHex
	cfg.Strong.Color = &textHex
	cfg.Emph.Color = &mutedHex
	cfg.Link.Color = &accentHex
	cfg.LinkText.Color = &textHex
	cfg.Code.Color = &textHex
	cfg.Code.BackgroundColor = &surfaceHex
	r, _ := glamour.NewTermRenderer(
		glamour.WithStyles(cfg),
		glamour.WithWordWrap(width))
	return r
}

func maxLineWidth(s string) int {
	w := 0
	for _, line := range strings.Split(s, "\n") {
		if x := ansi.StringWidth(line); x > w {
			w = x
		}
	}
	return w
}

func renderModels(models []string, current string, cursor, limit int) string {
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("Base chat model") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("↑/↓ choose · enter apply · esc close") + "\n\n")
	start, end := windowRange(len(models), cursor, limit)
	for i := start; i < end; i++ {
		id := models[i]
		mark := "  "
		if i == cursor {
			mark = "▸ "
		}
		tag := ""
		if id == current {
			tag = lipgloss.NewStyle().Foreground(good).Render("  current")
		}
		line := mark + id + tag
		if i == cursor {
			line = highlightSelected(line)
		}
		b.WriteString(line + "\n")
	}
	return b.String()
}

func renderThemes(themes []api.Theme, cursor, width, limit int, mode string) string {
	_ = mode
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("Theme") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("enter apply · esc close") + "\n\n")
	start, end := windowRange(len(themes), cursor, limit)
	for i := start; i < end; i++ {
		t := themes[i]
		mark := "  "
		if i == cursor {
			mark = "▸ "
		}
		sw := ""
		swatch := t.Swatch
		tokens := t.DarkTokens
		if len(tokens) > 0 {
			swatch = []string{tokens["--bg"], tokens["--accent"], tokens["--ribbon"]}
		}
		if len(swatch) > 0 && swatch[0] != "" {
			sw = lipgloss.NewStyle().Foreground(lipgloss.Color(swatch[0])).Render("█") +
				lipgloss.NewStyle().Foreground(lipgloss.Color(swatch[1])).Render("█")
			if len(swatch) > 2 && swatch[2] != "" {
				sw += lipgloss.NewStyle().Foreground(lipgloss.Color(swatch[2])).Render("█")
			}
			sw += " "
		}
		line := mark + sw + t.Name + lipgloss.NewStyle().Foreground(muted).Render("  "+t.Genre)
		if i == cursor {
			line = lipgloss.NewStyle().Foreground(accent).Render(line)
		}
		b.WriteString(line + "\n")
	}
	return b.String()
}

func renderTool(t api.Tool, width int) string {
	raw := strings.TrimSpace(t.Output)
	failed := strings.HasPrefix(raw, "[error]") ||
		(strings.HasPrefix(raw, "[exit ") && !strings.HasPrefix(raw, "[exit 0]"))
	status := lipgloss.NewStyle().Foreground(good).Render("●")
	if failed {
		status = lipgloss.NewStyle().Foreground(bad).Render("●")
	}
	head := "  " + status + " " + lipgloss.NewStyle().Foreground(accent).Bold(true).Render(t.Name)
	args := summarizeToolArgs(t, width-8)
	out := summarizeToolOutput(t, width-8)
	if args != "" {
		head += "  " + lipgloss.NewStyle().Foreground(muted).Render(args)
	}
	if out != "" {
		head += "\n    " + lipgloss.NewStyle().Foreground(lipgloss.Color("252")).Render(out)
	}
	return head + "\n\n"
}

func summarizeToolArgs(t api.Tool, width int) string {
	var m map[string]any
	if json.Unmarshal([]byte(t.Args), &m) != nil {
		return truncate(strings.ReplaceAll(t.Args, "\n", " "), width)
	}
	switch t.Name {
	case "ask_decision":
		q := fmt.Sprint(m["question"])
		if q == "" {
			q = fmt.Sprint(m["state"])
		}
		if opts, ok := m["options"].([]any); ok && len(opts) > 0 {
			if q != "" {
				q += " · "
			}
			q += fmt.Sprintf("%d options", len(opts))
		}
		return truncate(q, width)
	case "spawn_agents":
		if tasks, ok := m["tasks"].([]any); ok {
			return fmt.Sprintf("%d task(s)", len(tasks))
		}
	case "run_terminal":
		return truncate(fmt.Sprint(m["command"]), width)
	case "automation_create":
		return truncate(fmt.Sprint(m["name"]), width)
	}
	return truncate(compactJSON(m), width)
}

func summarizeToolOutput(t api.Tool, width int) string {
	raw := strings.TrimSpace(t.Output)
	if raw == "" {
		return ""
	}
	if strings.HasPrefix(raw, "[error]") {
		return truncate(raw, width)
	}
	var m map[string]any
	if json.Unmarshal([]byte(raw), &m) == nil {
		if c, ok := m["choice"]; ok {
			conf := 0.0
			if v, ok := m["confidence"].(float64); ok {
				conf = v
			}
			return fmt.Sprintf("→ %v (%.0f%%)", c, conf*100)
		}
		if e, ok := m["error"]; ok {
			return truncate("error: "+fmt.Sprint(e), width)
		}
		if s, ok := m["summary"]; ok {
			return truncate(fmt.Sprint(s), width)
		}
		return truncate(compactJSON(m), width)
	}
	lines := strings.Split(raw, "\n")
	var picked []string
	for _, l := range lines {
		l = strings.TrimSpace(l)
		if l == "" {
			continue
		}
		picked = append(picked, l)
		if len(picked) >= 2 {
			break
		}
	}
	return truncate(strings.Join(picked, " "), width)
}

func compactJSON(m map[string]any) string {
	b, err := json.Marshal(m)
	if err != nil {
		return ""
	}
	return string(b)
}

func renderQuestion(q *question) string {
	var b strings.Builder
	if q.Page >= len(q.Items) {
		return ""
	}
	it := q.Items[q.Page]
	b.WriteString(lipgloss.NewStyle().Foreground(warn).Bold(true).Render(q.Title))
	b.WriteString("  " + lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("Question %d of %d", q.Page+1, len(q.Items))) + "\n\n")
	if it.Header != "" {
		b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(it.Header) + "\n")
	}
	b.WriteString(lipgloss.NewStyle().Foreground(lipgloss.Color("252")).Render(it.Question) + "\n\n")
	sel := q.Selected[q.Page]
	for i, o := range it.Options {
		mark := "  "
		if i == q.Cursor {
			mark = "▸ "
		}
		check := " "
		if it.Multi {
			check = "[ ]"
			if sel[o] {
				check = "[x]"
			}
		}
		line := mark + check + " " + o
		if i == q.Cursor {
			line = highlightSelected(line)
		}
		b.WriteString(line + "\n")
	}
	hint := "↑/↓ choose · enter next"
	if it.Multi {
		hint = "↑/↓ choose · space toggle · enter next"
	}
	if len(q.Items) > 1 {
		hint = "←/→ page · " + hint
	}
	if q.Page == len(q.Items)-1 {
		hint = strings.Replace(hint, "enter next", "enter send", 1)
	}
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(hint+" · esc skip") + "\n")
	return b.String()
}

func (q *question) Options() []string {
	if q.Page < len(q.Items) {
		return q.Items[q.Page].Options
	}
	return nil
}

func (m *Model) answerQuestion(answers []map[string]any) tea.Cmd {
	qid := ""
	if m.pendingQ != nil {
		qid = m.pendingQ.ID
	}
	m.pendingQ = nil
	if answers == nil {
		answers = []map[string]any{}
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		body := map[string]any{"question_id": qid, "answers": answers}
		if err := m.client.Post(ctx, "/api/assistant/answer", body, nil); err != nil {
			return errMsg{err}
		}
		return noticeMsg{"answer sent"}
	}
}

func parseQuestion(a map[string]any) *question {
	q := &question{ID: fmt.Sprint(a["id"]), Title: fmt.Sprint(a["title"]), Page: 0, Cursor: 0}
	items, _ := a["questions"].([]any)
	for _, raw := range items {
		it, _ := raw.(map[string]any)
		qi := questionItem{Header: fmt.Sprint(it["header"]), Question: fmt.Sprint(it["question"]),
			Multi: it["multi_select"] == true}
		opts, _ := it["options"].([]any)
		for _, o := range opts {
			switch v := o.(type) {
			case string:
				qi.Options = append(qi.Options, v)
			case map[string]any:
				label := fmt.Sprint(v["label"])
				if label == "" {
					label = fmt.Sprint(v["value"])
				}
				qi.Options = append(qi.Options, label)
			}
		}
		q.Items = append(q.Items, qi)
		q.Selected = append(q.Selected, map[string]bool{})
	}
	if len(q.Items) == 0 {
		qi := questionItem{Header: fmt.Sprint(a["header"]), Question: fmt.Sprint(a["question"]),
			Multi: a["multi_select"] == true}
		opts, _ := a["options"].([]any)
		for _, o := range opts {
			qi.Options = append(qi.Options, fmt.Sprint(o))
		}
		q.Items = []questionItem{qi}
		q.Selected = []map[string]bool{{}}
	}
	return q
}

func (m *Model) commandMode() bool {
	v := m.input.Value()
	if !strings.HasPrefix(v, "/") {
		return false
	}
	return !strings.Contains(v, " ")
}

func (m *Model) allCommands() []commandSpec {
	out := append([]commandSpec(nil), localCommands...)
	for _, p := range m.cfgData.Prompts {
		if p.Slug == "" {
			continue
		}
		out = append(out, commandSpec{Name: p.Slug, Desc: p.Description + " (prompt)", Arg: true})
	}
	return out
}

func (m *Model) filteredCommands() []commandSpec {
	q := strings.ToLower(strings.TrimPrefix(m.input.Value(), "/"))
	all := m.allCommands()
	if q == "" {
		return all
	}
	var out []commandSpec
	for _, c := range all {
		if strings.Contains(strings.ToLower(c.Name), q) || strings.Contains(strings.ToLower(c.Desc), q) {
			out = append(out, c)
		}
	}
	return out
}

func (m *Model) openListPicker(kind string) tea.Cmd {
	m.listPicker = buildListPicker(kind, m.cfgData, m.settings)
	m.refresh()
	return nil
}

func buildListPicker(kind string, cfg api.Config, s api.Settings) *listPicker {
	lp := &listPicker{Kind: kind, Multi: kind != "collection" && kind != "decision"}
	sel := map[string]bool{}
	switch kind {
	case "skills":
		lp.Title = "Skills"
		for _, x := range s.Skills {
			sel[x] = true
		}
		for _, x := range cfg.Skills {
			lp.Items = append(lp.Items, pickerItem{ID: x.Slug, Label: x.Slug, Desc: x.Description, Selected: sel[x.Slug]})
		}
	case "mcp":
		lp.Title = "MCP servers"
		for _, x := range s.MCPServers {
			sel[x] = true
		}
		for _, x := range cfg.MCP {
			lp.Items = append(lp.Items, pickerItem{ID: x.Namespace, Label: x.Namespace, Desc: x.Status, Selected: sel[x.Namespace]})
		}
	case "prompts":
		lp.Title = "Prompt commands"
		for _, x := range s.Prompts {
			sel[x] = true
		}
		for _, x := range cfg.Prompts {
			lp.Items = append(lp.Items, pickerItem{ID: x.Slug, Label: x.Slug, Desc: x.Description, Selected: sel[x.Slug]})
		}
	case "collection":
		lp.Title = "Memory collection"
		for _, x := range cfg.Collections {
			lp.Items = append(lp.Items, pickerItem{ID: x, Label: x, Selected: x == s.Collection})
		}
		if len(lp.Items) == 0 {
			lp.Items = append(lp.Items, pickerItem{ID: "", Label: "(none)", Selected: s.Collection == ""})
		}
	case "decision":
		lp.Title = "Decision model"
		for _, x := range cfg.Decision {
			lp.Items = append(lp.Items, pickerItem{ID: x, Label: x, Selected: x == s.DecisionModel})
		}
		if len(lp.Items) == 0 {
			lp.Items = append(lp.Items, pickerItem{ID: "", Label: "(none)", Selected: s.DecisionModel == ""})
		}
	}
	for i, it := range lp.Items {
		if it.Selected {
			lp.Cursor = i
			break
		}
	}
	return lp
}

func (m *Model) applyListPicker(lp *listPicker) tea.Cmd {
	var ids []string
	for _, it := range lp.Items {
		if it.Selected {
			ids = append(ids, it.ID)
		}
	}
	switch lp.Kind {
	case "skills":
		m.settings.Skills = ids
		return m.saveSettingsCmd("skills updated")
	case "mcp":
		m.settings.MCPServers = ids
		return m.saveSettingsCmd("MCP updated")
	case "prompts":
		m.settings.Prompts = ids
		return m.saveSettingsCmd("prompts updated")
	case "collection":
		if len(ids) > 0 {
			m.settings.Collection = ids[0]
		} else {
			m.settings.Collection = ""
		}
		return m.saveSettingsCmd("collection updated")
	case "provider-catalog":
		if len(ids) > 0 {
			id := ids[0]
			return func() tea.Msg {
				ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
				defer cancel()
				var out struct {
					Providers []map[string]any `json:"providers"`
				}
				if err := m.client.Get(ctx, "/api/assistant/providers/catalog", &out); err != nil {
					return errMsg{err}
				}
				for _, p := range out.Providers {
					if fmt.Sprint(p["id"]) == id {
						return providerPresetMsg{preset: p}
					}
				}
				return errMsg{fmt.Errorf("provider preset not found: %s", id)}
			}
		}
		return nil
	case "model-provider":
		if len(ids) == 0 {
			return nil
		}
		choice := ids[0]
		lp := &listPicker{Kind: "model-list", Multi: false}
		if choice == "local" {
			lp.Title = "Local models"
			for _, id := range m.cfgData.Chat {
				if !strings.HasPrefix(id, "ollama:") && !strings.HasPrefix(id, "prov:") {
					lp.Items = append(lp.Items, pickerItem{ID: id, Label: id})
				}
			}
		} else if choice == "ollama" {
			lp.Title = "Ollama Cloud models"
			for _, id := range m.cfgData.Chat {
				if strings.HasPrefix(id, "ollama:") {
					lp.Items = append(lp.Items, pickerItem{ID: id, Label: strings.TrimPrefix(id, "ollama:")})
				}
			}
		} else if strings.HasPrefix(choice, "prov:") {
			pid := strings.TrimPrefix(choice, "prov:")
			lp.Title = pid + " models"
			prefix := "prov:" + pid + ":"
			for _, id := range m.cfgData.Chat {
				if strings.HasPrefix(id, prefix) {
					lp.Items = append(lp.Items, pickerItem{ID: id, Label: strings.TrimPrefix(id, prefix)})
				}
			}
		}
		if len(lp.Items) == 0 {
			return func() tea.Msg { return noticeMsg{"no models for that provider"} }
		}
		return func() tea.Msg { return listPickerMsg{lp: lp} }
	case "model-list":
		if len(ids) > 0 {
			m.settings.ChatModel = ids[0]
			return m.setModelCmd(ids[0])
		}
		return nil
	case "provider-remove":
		if len(ids) == 0 {
			return nil
		}
		removeID := ids[0]
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var out struct {
				Providers []map[string]any `json:"providers"`
			}
			if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
				return errMsg{err}
			}
			next := make([]map[string]any, 0, len(out.Providers))
			for _, p := range out.Providers {
				if fmt.Sprint(p["id"]) != removeID {
					next = append(next, p)
				}
			}
			if err := m.client.Put(ctx, "/api/assistant/providers",
				map[string]any{"providers": next}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "provider removed: " + removeID, reload: true}
		}
	case "provider-model":
		if len(ids) > 0 {
			m.settings.ChatModel = ids[0]
			return m.setModelCmd(ids[0])
		}
		return nil
	case "decision":
		if len(ids) > 0 {
			m.settings.DecisionModel = ids[0]
		} else {
			m.settings.DecisionModel = ""
		}
		return m.saveSettingsCmd("decision model updated")
	case "agents":
		if len(ids) > 0 {
			return m.openAgentCmd(ids[0])
		}
		return nil
	case "automations":
		if len(ids) > 0 {
			return m.noticeCmd("automation selected: " + ids[0] + " · /automation-run|toggle|delete " + ids[0])
		}
		return nil
	case "search":
		if len(ids) > 0 {
			return m.loadChat(ids[0])
		}
		return nil
	case "artifacts":
		if len(ids) > 0 {
			return m.noticeCmd("artifact: " + ids[0])
		}
		return nil
	case "artifact-download":
		if len(ids) > 0 {
			return m.artifactDownloadCmd(ids[0], "")
		}
		return nil
	case "artifact-delete":
		if len(ids) > 0 {
			return m.artifactDeleteCmd(ids[0])
		}
		return nil
	case "agent-cancel":
		if len(ids) > 0 {
			return m.agentCancelCmd(ids[0])
		}
		return nil
	case "automation-run", "automation-toggle", "automation-delete":
		if len(ids) > 0 {
			return m.automationActionCmd(lp.Kind, ids[0])
		}
		return nil
	case "machine":
		if len(ids) > 0 {
			return m.setMachineCmd(ids[0])
		}
		return nil
	case "terminal":
		if len(ids) > 0 {
			m.settings.Terminal = ids[0] == "on"
			return m.saveSettingsCmd(fmt.Sprintf("terminal %v", m.settings.Terminal))
		}
		return nil
	case "memory-action":
		if len(ids) > 0 {
			name := m.settings.Collection
			if ids[0] != "ensure" && name == "" {
				return m.noticeCmd("select a memory collection with /collection first")
			}
			return m.memoryActionCmd(ids[0], name)
		}
		return nil
	case "notifications":
		if len(ids) > 0 {
			return m.noticeCmd("notification selected")
		}
		return nil
	case "queue":
		if len(ids) > 0 {
			return m.noticeCmd("use /queue remove <number>")
		}
		return nil
	case "queue-remove":
		if len(ids) > 0 {
			n, err := strconv.Atoi(ids[0])
			if err == nil && n >= 0 && n < len(m.queue) {
				m.queue = append(m.queue[:n], m.queue[n+1:]...)
			}
			return m.noticeCmd("queued message removed")
		}
		return nil
	}
	return nil
}

func (m *Model) openAgentPicker() tea.Cmd {
	m.agentPanel = true
	m.agentPanelCursor = 0
	m.refresh()
	return m.loadAgents()
}

func (m *Model) deleteSelectedAgentsCmd() tea.Cmd {
	var ids []string
	for id, on := range m.agentSel {
		if on {
			ids = append(ids, id)
		}
	}
	if len(ids) == 0 {
		return m.noticeCmd("select agents with space first")
	}
	m.agentSel = map[string]bool{}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		n := 0
		for _, id := range ids {
			if err := m.client.Delete(ctx, "/api/assistant/agents/"+id, nil); err == nil {
				n++
			}
		}
		return agentsDeletedMsg{n}
	}
}

func (m *Model) openAgentCmd(id string) tea.Cmd {
	m.agentModalID = ""
	m.agentViewID = id
	m.agentData = nil
	m.agentErr = ""
	m.refresh()
	return m.loadAgentDetail(id)
}

func (m *Model) loadAgentDetail(id string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Agent map[string]any `json:"agent"`
		}
		if err := m.client.Get(ctx, "/api/assistant/agents/"+id, &out); err != nil {
			return agentDetailMsg{id: id, err: err}
		}
		return agentDetailMsg{id: id, data: out.Agent}
	}
}

func (m *Model) renderAgentPanel() string {
	var b strings.Builder
	limit := max(5, min(12, m.height-16))
	active := 0
	for _, a := range m.agents {
		st := fmt.Sprint(a["status"])
		if st == "running" || st == "queued" {
			active++
		}
	}
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("Sub-agents") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("%d total · %d active", len(m.agents), active)) + "\n")
	if m.capacity.Subagents > 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("main reserved · %d sub slots · %s ctx/agent", m.capacity.Subagents, fmtTokens(m.capacity.ContextPerSlot))) + "\n")
	}
	b.WriteString("\n")
	if len(m.agents) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("No sub-agents for this chat.") + "\n\n")
	}
	start, end := windowRange(len(m.agents), m.agentPanelCursor, limit)
	for i := start; i < end; i++ {
		a := m.agents[i]
		id := fmt.Sprint(a["id"])
		name := fmt.Sprint(a["name"])
		if name == "" || name == "<nil>" {
			name = id
		}
		status := fmt.Sprint(a["status"])
		model := fmt.Sprint(a["model"])
		task := fmt.Sprint(a["task"])
		used := int(num(a["context_used"]))
		budget := int(num(a["context_budget"]))
		check := "[ ]"
		if m.agentSel[id] {
			check = "[x]"
		}
		mark := "  "
		if i == m.agentPanelCursor {
			mark = "▸ "
		}
		dot := "○"
		if status == "running" || status == "queued" {
			dot = agentSpinnerFrames[m.spinner%len(agentSpinnerFrames)]
		}
		if status == "error" || status == "failed" {
			dot = "●"
		}
		line1 := mark + check + " " + dot + " " + truncate(name, 30) + "  " + status
		if i == m.agentPanelCursor {
			line1 = highlightSelected(line1)
		}
		b.WriteString(line1 + "\n")
		meta := "      " + truncate(model, 28)
		if budget > 0 {
			meta += " · " + fmtTokens(used) + "/" + fmtTokens(budget) + " ctx"
		}
		if task != "" && task != "<nil>" {
			meta += " · " + truncate(task, 48)
		}
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(meta) + "\n\n")
	}
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("↑/↓ move · space select · enter open · a all · d delete · r refresh · esc close") + "\n")
	return b.String()
}

func renderAgentDetail(a map[string]any, width int) string {
	if a == nil {
		return "loading agent…"
	}
	var b strings.Builder
	name := fmt.Sprint(a["name"])
	if name == "" || name == "<nil>" {
		name = fmt.Sprint(a["id"])
	}
	status := fmt.Sprint(a["status"])
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("◆ "+name) +
		"  " + lipgloss.NewStyle().Foreground(muted).Render(status) + "\n")
	model := fmt.Sprint(a["model"])
	used := int(num(a["context_used"]))
	budget := int(num(a["context_budget"]))
	meta := model
	if budget > 0 {
		meta += fmt.Sprintf(" · ctx %s / %s", fmtTokens(used), fmtTokens(budget))
	}
	task := fmt.Sprint(a["task"])
	if task != "" && task != "<nil>" {
		meta += " · " + truncate(task, 50)
	}
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(meta) + "\n\n")
	if errText := fmt.Sprint(a["error"]); errText != "" && errText != "<nil>" {
		b.WriteString(lipgloss.NewStyle().Foreground(bad).Render("error: "+truncate(errText, width-10)) + "\n\n")
	}
	if todos, ok := a["todos"].([]any); ok && len(todos) > 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render("TODOS") + "\n")
		for i, raw := range todos {
			if i >= 10 {
				break
			}
			t, _ := raw.(map[string]any)
			st := fmt.Sprint(t["status"])
			mark := "○"
			col := muted
			if st == "completed" {
				mark = "✓"
				col = good
			}
			if st == "in_progress" {
				mark = "▸"
				col = accent
			}
			b.WriteString(lipgloss.NewStyle().Foreground(col).Render(mark+" ") +
				truncate(fmt.Sprint(t["content"]), width-8) + "\n")
		}
		b.WriteString("\n")
	}
	if live := fmt.Sprint(a["live"]); live != "" && live != "<nil>" {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render("LIVE") + "\n")
		b.WriteString(lipgloss.NewStyle().Foreground(lipgloss.Color("252")).Render(live) + "\n\n")
	}
	if steps, ok := a["steps"].([]any); ok && len(steps) > 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render("STEPS") + "\n")
		for i, raw := range steps {
			if i >= 20 {
				break
			}
			st, _ := raw.(map[string]any)
			name := fmt.Sprint(st["name"])
			if name == "" || name == "<nil>" {
				name = fmt.Sprint(st["kind"])
			}
			txt := fmt.Sprint(st["text"])
			b.WriteString(lipgloss.NewStyle().Foreground(accent).Render("· "+name) + "\n")
			if txt != "" && txt != "<nil>" {
				b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(truncate(txt, width-8)) + "\n")
			}
		}
		b.WriteString("\n")
	}
	if result := fmt.Sprint(a["result"]); result != "" && result != "<nil>" {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render("RESULT") + "\n")
		r := newMarkdownRenderer(max(20, width-6))
		if out, err := r.Render(result); err == nil {
			b.WriteString(strings.TrimRight(out, "\n") + "\n")
		} else {
			b.WriteString(result + "\n")
		}
	}
	return b.String()
}

func num(v any) float64 {
	switch x := v.(type) {
	case float64:
		return x
	case int:
		return float64(x)
	case int64:
		return float64(x)
	}
	return 0
}

func (m *Model) openChatPicker() tea.Cmd {
	m.chatPicker = true
	m.chatCursor = 0
	for i, c := range m.chats {
		if c.ID == m.chat.ID {
			m.chatCursor = i
			break
		}
	}
	m.refresh()
	return nil
}

func (m *Model) runCommand(line string) tea.Cmd {
	fields := strings.Fields(line)
	if len(fields) == 0 {
		return nil
	}
	cmd := strings.ToLower(fields[0])
	arg := strings.TrimSpace(strings.TrimPrefix(line, fields[0]))
	switch cmd {
	case "help", "?":
		return func() tea.Msg { return noticeMsg{helpText} }
	case "queue":
		parts := strings.Fields(arg)
		if len(parts) == 0 || parts[0] == "list" {
			lp := &listPicker{Kind: "queue", Title: "Queued messages"}
			for i, q := range m.queue {
				lp.Items = append(lp.Items, pickerItem{ID: strconv.Itoa(i), Label: fmt.Sprintf("%d. %s", i+1, truncate(q, 60)), Desc: "remove with /queue remove N"})
			}
			return func() tea.Msg { return listPickerMsg{lp} }
		}
		switch parts[0] {
		case "clear":
			m.queue = nil
			return m.noticeCmd("queue cleared")
		case "remove", "rm":
			if len(parts) < 2 {
				lp := &listPicker{Kind: "queue-remove", Title: "Remove queued message"}
				for i, q := range m.queue {
					lp.Items = append(lp.Items, pickerItem{ID: strconv.Itoa(i), Label: fmt.Sprintf("%d. %s", i+1, truncate(q, 60))})
				}
				return func() tea.Msg { return listPickerMsg{lp} }
			}
			n, err := strconv.Atoi(parts[1])
			if err != nil || n < 1 || n > len(m.queue) {
				return m.noticeCmd("invalid queue number")
			}
			m.queue = append(m.queue[:n-1], m.queue[n:]...)
			return m.noticeCmd("queued message removed")
		default:
			return m.noticeCmd("usage: /queue [list|clear|remove <number>]")
		}
	case "back", "chat":
		if m.agentViewID != "" {
			m.agentViewID = ""
			m.agentData = nil
			m.agentErr = ""
			m.refresh()
			return nil
		}
		return m.noticeCmd("already in the main chat")
	case "quit", "q":
		return tea.Quit
	case "new":
		return m.newChatCmd(arg)
	case "chats", "sessions":
		if arg == "list" {
			var b strings.Builder
			for i, c := range m.chats {
				backend := "farm"
				if c.HarnessID != "" && c.HarnessID != "none" {
					backend = c.HarnessID
				}
				if c.Workspace != "" && c.Workspace != "none" {
					backend += " · " + c.Workspace
				}
				b.WriteString(fmt.Sprintf("%2d  %s  %s  [%s]\n", i+1, c.ID, c.Title, backend))
			}
			return func() tea.Msg { return noticeMsg{b.String()} }
		}
		return m.openChatPicker()
	case "open", "switch":
		if len(fields) > 1 {
			for _, c := range m.chats {
				if c.ID == fields[1] {
					return m.loadChat(c.ID)
				}
			}
			if n, err := strconv.Atoi(fields[1]); err == nil && n > 0 && n <= len(m.chats) {
				return m.loadChat(m.chats[n-1].ID)
			}
		}
		return m.openChatPicker()
	case "delete":
		id := m.chat.ID
		if len(fields) > 1 {
			id = fields[1]
		}
		if id == "" {
			return m.noticeCmd("no active chat")
		}
		kept := make([]api.Chat, 0, len(m.chats))
		for _, c := range m.chats {
			if c.ID != id {
				kept = append(kept, c)
			}
		}
		m.chats = kept
		if m.chat.ID == id {
			m.chat = api.Chat{}
			m.toolTrace = nil
			m.curIndex = -1
			m.agents = nil
			m.busy = false
		}
		m.notice = "Chat deleted"
		m.status = "chat deleted"
		m.refresh()
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			if err := m.client.Delete(ctx, "/api/assistant/chats/"+id, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "deleted " + id, reload: true}
		}
	case "clear":
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			if err := m.client.Post(ctx, "/api/assistant/history", map[string]any{"messages": []any{}}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "history cleared", reload: true}
		}
	case "provider":
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var out struct {
				Providers []map[string]any `json:"providers"`
			}
			if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
				return errMsg{err}
			}
			lp := &listPicker{Kind: "provider-model", Title: "Provider models", Multi: false}
			for _, p := range out.Providers {
				pid := fmt.Sprint(p["id"])
				raw, _ := p["models"].([]any)
				for _, x := range raw {
					mid := fmt.Sprint(x)
					lp.Items = append(lp.Items, pickerItem{
						ID:    "prov:" + pid + ":" + mid,
						Label: fmt.Sprint(p["name"]) + " / " + mid,
						Desc:  fmt.Sprint(p["base_url"]),
					})
				}
			}
			if len(lp.Items) == 0 {
				return noticeMsg{"no provider models configured — use /provider-catalog"}
			}
			return listPickerMsg{lp: lp}
		}
	case "providers":
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var out struct {
				Providers []map[string]any `json:"providers"`
			}
			if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
				return errMsg{err}
			}
			if len(out.Providers) == 0 {
				return noticeMsg{"no custom providers"}
			}
			var b strings.Builder
			for _, p := range out.Providers {
				models := ""
				if raw, ok := p["models"].([]any); ok {
					parts := make([]string, 0, len(raw))
					for _, x := range raw {
						parts = append(parts, fmt.Sprint(x))
					}
					models = strings.Join(parts, ", ")
				}
				b.WriteString(fmt.Sprintf("%s  %s\n  %s\n  %s\n\n",
					fmt.Sprint(p["id"]), fmt.Sprint(p["name"]),
					fmt.Sprint(p["base_url"]), models))
			}
			return noticeMsg{strings.TrimRight(b.String(), "\n")}
		}
	case "provider-catalog":
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var out struct {
				Providers []map[string]any `json:"providers"`
			}
			if err := m.client.Get(ctx, "/api/assistant/providers/catalog", &out); err != nil {
				return errMsg{err}
			}
			lp := &listPicker{Kind: "provider-catalog", Title: "Add provider", Multi: false}
			for _, p := range out.Providers {
				desc := fmt.Sprint(p["base_url"])
				if internal, _ := p["internal"].(bool); internal {
					desc = "Farm-managed bridge"
				}
				lp.Items = append(lp.Items, pickerItem{
					ID: fmt.Sprint(p["id"]), Label: fmt.Sprint(p["name"]),
					Desc: desc,
				})
			}
			return listPickerMsg{lp: lp}
		}
	case "provider-setup":
		parts := strings.SplitN(strings.TrimSpace(arg), " ", 2)
		if len(parts) < 2 {
			return m.noticeCmd("usage: /provider-setup <catalog-id> <api_key>")
		}
		id, key := parts[0], strings.TrimSpace(parts[1])
		if id == "ollama" {
			return func() tea.Msg {
				ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
				defer cancel()
				if err := m.client.Post(ctx, "/api/assistant/cloud/models",
					map[string]any{"api_key": key}, nil); err != nil {
					return errMsg{err}
				}
				return commandDoneMsg{text: "Ollama Cloud connected", reload: true}
			}
		}
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var cat struct {
				Providers []map[string]any `json:"providers"`
			}
			if err := m.client.Get(ctx, "/api/assistant/providers/catalog", &cat); err != nil {
				return errMsg{err}
			}
			var preset map[string]any
			for _, p := range cat.Providers {
				if fmt.Sprint(p["id"]) == id {
					preset = p
					break
				}
			}
			if preset == nil {
				return noticeMsg{"unknown provider catalog id: " + id}
			}
			var out struct {
				Providers []map[string]any `json:"providers"`
			}
			if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
				return errMsg{err}
			}
			next := make([]map[string]any, 0, len(out.Providers)+1)
			for _, p := range out.Providers {
				if fmt.Sprint(p["id"]) != id {
					next = append(next, p)
				}
			}
			models := preset["models"]
			if models == nil {
				models = []any{}
			}
			next = append(next, map[string]any{
				"id": id, "name": fmt.Sprint(preset["name"]),
				"base_url": fmt.Sprint(preset["base_url"]), "api_key": key,
				"models": models, "context": 128000,
			})
			if err := m.client.Put(ctx, "/api/assistant/providers",
				map[string]any{"providers": next}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "provider configured: " + id, reload: true}
		}
	case "provider-add":
		if strings.TrimSpace(arg) == "" {
			m.openProviderForm(nil)
			return nil
		}
		parts := strings.SplitN(arg, "|", 5)
		if len(parts) < 5 {
			return m.noticeCmd("usage: /provider-add id | name | base_url | api_key | model1,model2")
		}
		id := strings.TrimSpace(parts[0])
		name := strings.TrimSpace(parts[1])
		base := strings.TrimSpace(parts[2])
		key := strings.TrimSpace(parts[3])
		models := strings.Split(strings.TrimSpace(parts[4]), ",")
		if id == "" || base == "" || len(models) == 0 {
			return m.noticeCmd("provider id, base URL, and models are required")
		}
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var out struct {
				Providers []map[string]any `json:"providers"`
			}
			if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
				return errMsg{err}
			}
			next := make([]map[string]any, 0, len(out.Providers)+1)
			for _, p := range out.Providers {
				if fmt.Sprint(p["id"]) != id {
					next = append(next, p)
				}
			}
			next = append(next, map[string]any{
				"id": id, "name": name, "base_url": base, "api_key": key,
				"models": models,
			})
			if err := m.client.Put(ctx, "/api/assistant/providers",
				map[string]any{"providers": next}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "provider saved: " + id, reload: true}
		}
	case "provider-remove":
		id := strings.TrimSpace(arg)
		if id == "" {
			return func() tea.Msg {
				ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
				defer cancel()
				var out struct {
					Providers []map[string]any `json:"providers"`
				}
				if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
					return errMsg{err}
				}
				lp := &listPicker{Kind: "provider-remove", Title: "Remove provider", Multi: false}
				for _, p := range out.Providers {
					lp.Items = append(lp.Items, pickerItem{
						ID: fmt.Sprint(p["id"]), Label: fmt.Sprint(p["name"]),
						Desc: fmt.Sprint(p["base_url"]),
					})
				}
				if len(lp.Items) == 0 {
					return noticeMsg{"no configured providers"}
				}
				return listPickerMsg{lp: lp}
			}
		}
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var out struct {
				Providers []map[string]any `json:"providers"`
			}
			if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
				return errMsg{err}
			}
			next := make([]map[string]any, 0, len(out.Providers))
			for _, p := range out.Providers {
				if fmt.Sprint(p["id"]) != id {
					next = append(next, p)
				}
			}
			if err := m.client.Put(ctx, "/api/assistant/providers",
				map[string]any{"providers": next}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "provider removed: " + id, reload: true}
		}
	case "provider-models":
		parts := strings.SplitN(arg, " ", 2)
		if len(parts) < 2 {
			return m.noticeCmd("usage: /provider-models id model1,model2")
		}
		id, models := strings.TrimSpace(parts[0]), strings.Split(strings.TrimSpace(parts[1]), ",")
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var out struct {
				Providers []map[string]any `json:"providers"`
			}
			if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
				return errMsg{err}
			}
			found := false
			for _, p := range out.Providers {
				if fmt.Sprint(p["id"]) == id {
					p["models"] = models
					found = true
				}
			}
			if !found {
				return noticeMsg{"provider not found: " + id}
			}
			if err := m.client.Put(ctx, "/api/assistant/providers",
				map[string]any{"providers": out.Providers}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "provider models updated: " + id, reload: true}
		}
	case "model":
		if len(fields) < 2 {
			return func() tea.Msg {
				ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
				defer cancel()
				names := map[string]string{}
				var provs struct {
					Providers []map[string]any `json:"providers"`
				}
				if err := m.client.Get(ctx, "/api/assistant/providers", &provs); err == nil {
					for _, p := range provs.Providers {
						names[fmt.Sprint(p["id"])] = fmt.Sprint(p["name"])
					}
				}
				lp := &listPicker{Kind: "model-provider", Title: "Provider", Multi: false}
				lp.Items = append(lp.Items, pickerItem{ID: "local", Label: "Local", Desc: "llama.cpp / llama-swap models"})
				lp.Items = append(lp.Items, pickerItem{ID: "ollama", Label: "Ollama Cloud", Desc: "Farm-managed cloud models"})
				seen := map[string]bool{}
				for _, id := range m.cfgData.Chat {
					if !strings.HasPrefix(id, "prov:") {
						continue
					}
					rest := strings.TrimPrefix(id, "prov:")
					pid := rest
					if i := strings.Index(rest, ":"); i >= 0 {
						pid = rest[:i]
					}
					if pid == "" || seen[pid] {
						continue
					}
					seen[pid] = true
					name := names[pid]
					if name == "" {
						name = pid
					}
					lp.Items = append(lp.Items, pickerItem{ID: "prov:" + pid, Label: name, Desc: pid})
				}
				for _, p := range provs.Providers {
					pid := fmt.Sprint(p["id"])
					if pid == "" || seen[pid] {
						continue
					}
					seen[pid] = true
					name := fmt.Sprint(p["name"])
					if name == "" {
						name = pid
					}
					lp.Items = append(lp.Items, pickerItem{ID: "prov:" + pid, Label: name, Desc: pid})
				}
				return listPickerMsg{lp: lp}
			}
		}
		m.settings.ChatModel = fields[1]
		return m.setModelCmd(fields[1])
	case "decision":
		if len(fields) < 2 {
			return m.openListPicker("decision")
		}
		m.settings.DecisionModel = fields[1]
		return m.saveSettingsCmd("decision model set to " + fields[1])
	case "settings":
		b, _ := json.MarshalIndent(m.settings, "", "  ")
		return func() tea.Msg { return noticeMsg{string(b)} }
	case "config":
		b, _ := json.MarshalIndent(m.cfgData, "", "  ")
		return func() tea.Msg { return noticeMsg{string(b)} }
	case "skills":
		if len(fields) > 1 {
			m.settings.Skills = strings.Split(arg, ",")
			return m.saveSettingsCmd("skills updated")
		}
		return m.openListPicker("skills")
	case "mcp":
		if len(fields) > 1 {
			m.settings.MCPServers = strings.Split(arg, ",")
			return m.saveSettingsCmd("MCP updated")
		}
		return m.openListPicker("mcp")
	case "prompts":
		if len(fields) > 1 {
			m.settings.Prompts = strings.Split(arg, ",")
			return m.saveSettingsCmd("prompts updated")
		}
		return m.openListPicker("prompts")
	case "terminal":
		if arg == "" {
			lp := &listPicker{Kind: "terminal", Title: "Terminal tool"}
			for _, v := range []string{"on", "off"} {
				lp.Items = append(lp.Items, pickerItem{ID: v, Label: v, Selected: (v == "on") == m.settings.Terminal})
			}
			if !m.settings.Terminal {
				lp.Cursor = 1
			}
			return func() tea.Msg { return listPickerMsg{lp} }
		}
		m.settings.Terminal = strings.EqualFold(arg, "on") || strings.EqualFold(arg, "true") || arg == "1"
		return m.saveSettingsCmd(fmt.Sprintf("terminal %v", m.settings.Terminal))
	case "machine":
		if arg == "" {
			return m.openMachinePicker()
		}
		if arg == "sandbox" || arg == "farm" {
			return m.setMachineCmd(arg)
		}
		for _, h := range m.cfgData.DesktopHarnesses {
			if h.ID == arg || strings.EqualFold(h.Name, arg) {
				return m.setMachineCmd("companion:" + h.ID)
			}
		}
		return m.noticeCmd("unknown machine: " + arg)
	case "collection":
		if len(fields) < 2 {
			return m.openListPicker("collection")
		}
		m.settings.Collection = fields[1]
		return m.saveSettingsCmd("collection set to " + fields[1])
	case "artifacts":
		return m.loadArtifactsCmd("artifacts")
	case "fork":
		idx := -1
		if len(fields) > 1 {
			if n, err := strconv.Atoi(fields[1]); err == nil {
				idx = n
			}
		}
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			body := map[string]any{}
			if idx >= 0 {
				body["index"] = idx
			}
			var c api.Chat
			if err := m.client.Post(ctx, "/api/assistant/chats/"+m.chat.ID+"/fork", body, &c); err != nil {
				return errMsg{err}
			}
			return chatLoadedMsg{c}
		}
	case "archive":
		arch := true
		if len(fields) > 1 && (fields[1] == "false" || fields[1] == "0" || fields[1] == "off") {
			arch = false
		}
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			if err := m.client.Post(ctx, "/api/assistant/chats/"+m.chat.ID+"/archive", map[string]any{"archived": arch}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: fmt.Sprintf("archived=%v", arch), reload: true}
		}
	case "import":
		if arg == "" {
			return m.openFilePicker("import")
		}
		return m.importChatCmd(arg)
	case "search":
		if arg == "" {
			return m.noticeCmd("usage: /search <text>")
		}
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			var out struct {
				Results []map[string]any `json:"results"`
			}
			if err := m.client.Get(ctx, "/api/assistant/sessions/search?q="+urlQuery(arg), &out); err != nil {
				return errMsg{err}
			}
			lp := &listPicker{Kind: "search", Title: "Session search"}
			for _, r := range out.Results {
				id := fmt.Sprint(r["id"])
				title := fmt.Sprint(r["title"])
				if title == "" || title == "<nil>" {
					title = id
				}
				lp.Items = append(lp.Items, pickerItem{ID: id, Label: title, Desc: truncate(fmt.Sprint(r["snippet"]), 70)})
			}
			return listPickerMsg{lp}
		}
	case "automations":
		return m.automationsCmd("automations")
	case "artifact-download", "artifact-delete":
		if len(fields) < 2 {
			return m.loadArtifactsCmd(cmd)
		}
		path := arg
		out := ""
		if cmd == "artifact-download" && len(fields) > 2 {
			out = fields[2]
			path = strings.TrimSpace(strings.TrimSuffix(arg, out))
		}
		if cmd == "artifact-delete" {
			return m.artifactDeleteCmd(path)
		}
		return m.artifactDownloadCmd(path, out)
	case "info":
		m.showAgents = !m.showAgents
		if m.showAgents {
			m.layout()
			return m.listenAgents()
		}
		if m.agentsCancel != nil {
			m.agentsCancel()
			m.agentsCancel = nil
		}
		m.layout()
		return nil
	case "agents":
		m.agentPanel = true
		m.agentPanelCursor = 0
		m.refresh()
		return m.loadAgents()
	case "agent":
		if arg == "" {
			return m.openAgentPicker()
		}
		if n, err := strconv.Atoi(arg); err == nil && n > 0 && n <= len(m.agents) {
			return m.openAgentCmd(fmt.Sprint(m.agents[n-1]["id"]))
		}
		return m.openAgentCmd(arg)
	case "agent-cancel":
		if len(fields) < 2 {
			return m.agentCancelPickerCmd()
		}
		return m.agentCancelCmd(fields[1])
	case "automation-run", "automation-toggle", "automation-delete":
		if len(fields) < 2 {
			return m.automationsCmd(cmd)
		}
		return m.automationActionCmd(cmd, fields[1])
	case "automation-create":
		if arg == "" {
			return m.openAutomationForm()
		}
		return func() tea.Msg {
			var body map[string]any
			if err := json.Unmarshal([]byte(arg), &body); err != nil {
				return errMsg{err}
			}
			ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
			defer cancel()
			if err := m.client.Post(ctx, "/api/assistant/automations", body, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "automation created"}
		}
	case "notifications":
		if len(fields) > 1 && fields[1] == "clear" {
			return func() tea.Msg {
				ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
				defer cancel()
				if err := m.client.Delete(ctx, "/api/assistant/notifications", nil); err != nil {
					return errMsg{err}
				}
				return commandDoneMsg{text: "notifications cleared"}
			}
		}
		return m.notificationsCmd()
	case "memory":
		if len(fields) < 2 {
			lp := &listPicker{Kind: "memory-action", Title: "Memory action"}
			for _, a := range []string{"ensure", "create", "clear", "delete"} {
				lp.Items = append(lp.Items, pickerItem{ID: a, Label: a, Desc: "run memory " + a})
			}
			return func() tea.Msg { return listPickerMsg{lp} }
		}
		action := fields[1]
		name := ""
		if len(fields) > 2 {
			name = fields[2]
		}
		return m.memoryActionCmd(action, name)
	case "image":
		if arg == "" {
			return m.openFilePicker("image")
		}
		return m.imageAttachCmd(strings.TrimSpace(arg))
	case "attach":
		if arg == "" {
			return m.openFilePicker("attach")
		}
		return m.attachDocCmd(strings.TrimSpace(arg))
	case "tools":
		m.toolDetails = !m.toolDetails
		if m.toolDetails {
			return m.noticeCmd("tool details expanded")
		}
		return m.noticeCmd("tool details collapsed")
	case "theme":
		parts := strings.Fields(arg)
		if len(parts) > 0 {
			for _, t := range m.themes {
				if strings.EqualFold(t.ID, parts[0]) || strings.EqualFold(t.Name, parts[0]) {
					return m.applyThemeCmd(t)
				}
			}
			return m.noticeCmd("unknown theme: " + parts[0])
		}
		m.themePrevFamily, m.themePrevMode = m.themeFamily, m.themeMode
		m.themePicker = true
		m.themeCursor = 0
		for i, t := range m.themes {
			if t.ID == m.themeFamily {
				m.themeCursor = i
				break
			}
		}
		m.refresh()
		return nil
	case "export":
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
			defer cancel()
			var c api.Chat
			if err := m.client.Get(ctx, "/api/assistant/chats/"+m.chat.ID, &c); err != nil {
				return errMsg{err}
			}
			b, _ := json.MarshalIndent(c, "", "  ")
			path := arg
			if path == "" {
				path = filepath.Join(".", "harness-"+m.chat.ID+".json")
			}
			if err := os.WriteFile(path, b, 0o600); err != nil {
				return errMsg{err}
			}
			return noticeMsg{"exported " + path}
		}
	case "reload":
		return tea.Batch(m.loadChats(), m.loadConfig(), m.loadSettings())
	default:
		return func() tea.Msg { return noticeMsg{"unknown command: /" + cmd + "\n/help for commands"} }
	}
}

const helpText = `Harness terminal commands:
  /new [title]            new chat
  /sessions               session picker (/chats list for text)
  /open [id|number]       open chat (empty = picker)
  /delete [id]            delete chat
  /clear                  clear active history
  /model [id]             pick/show chat model
  /decision [id]          pick/show decision model
  /provider-catalog       choose a provider and configure it
  /provider-remove        choose a configured provider to remove
  /skills [a,b]           select skills (empty = list)
  /mcp [a,b]              select MCP servers
  /prompts [a,b]          select prompt commands
  /terminal [on|off]      terminal tool (empty = picker)
  /machine [id]           choose terminal machine backend
  /collection <name>      memory collection
  /settings /config       show settings/config
  /image [path]           attach image(s) (empty = picker)
  /attach [path]          attach file(s) (empty = picker)
  /theme                  show Osaka Jade theme
  /notifications [clear]  notifications
  /artifacts              artifacts
  /artifact-download [path] [out]
  /artifact-delete [path]
  /agents                 agents panel · enter opens in main chat
  /back                   return to the main chat
  /tools                  expand/collapse all tool calls
  /agent-cancel [id]      empty = agent picker
  /automations            automations
  /automation-run [id] /automation-toggle [id] /automation-delete [id]
  /automation-create [json]  empty = form
  /memory [ensure|create|clear|delete] [name]
  /fork [index]           fork active chat
  /archive [true|false]
  /import [path]          import chat JSON (empty = file picker)
  /search <text>          search saved chats
  /export [path]          export active chat
  /queue [clear|remove N] queued messages
  /reload                 reload from farm
  /quit                   exit

Keys: enter send · shift+enter newline · esc stop · ctrl+n new chat
      ctrl+b sessions · ctrl+a info · ctrl+t tools · alt+up/down scroll
Flags: --url URL --key KEY --pin-sha256 FP --allow-http --user NAME`

func (m *Model) saveSettingsCmd(text string) tea.Cmd {
	s := m.settings
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if err := m.client.Post(ctx, "/api/assistant/settings", map[string]any{"settings": s}, nil); err != nil {
			return errMsg{err}
		}
		return commandDoneMsg{text: text}
	}
}

func skillList(cfg api.Config, s api.Settings) string {
	sel := map[string]bool{}
	for _, x := range s.Skills {
		sel[x] = true
	}
	var b strings.Builder
	for _, x := range cfg.Skills {
		mark := "[ ]"
		if sel[x.Slug] {
			mark = "[x]"
		}
		b.WriteString(fmt.Sprintf("%s %s — %s\n", mark, x.Slug, x.Description))
	}
	return b.String()
}
func mcpList(cfg api.Config, s api.Settings) string {
	sel := map[string]bool{}
	for _, x := range s.MCPServers {
		sel[x] = true
	}
	var b strings.Builder
	for _, x := range cfg.MCP {
		mark := "[ ]"
		if sel[x.Namespace] {
			mark = "[x]"
		}
		b.WriteString(fmt.Sprintf("%s %s (%s)\n", mark, x.Namespace, x.Status))
	}
	return b.String()
}
func promptList(cfg api.Config, s api.Settings) string {
	sel := map[string]bool{}
	for _, x := range s.Prompts {
		sel[x] = true
	}
	var b strings.Builder
	for _, x := range cfg.Prompts {
		mark := "[ ]"
		if sel[x.Slug] {
			mark = "[x]"
		}
		b.WriteString(fmt.Sprintf("%s %s — %s\n", mark, x.Slug, x.Description))
	}
	return b.String()
}

func (m *Model) noticeCmd(s string) tea.Cmd { return func() tea.Msg { return noticeMsg{s} } }

func (m *Model) openMachinePicker() tea.Cmd {
	lp := &listPicker{Kind: "machine", Title: "Terminal machine"}
	target := m.cfgData.TerminalTarget
	mk := func(id, label, desc string, selected bool) {
		lp.Items = append(lp.Items, pickerItem{ID: id, Label: label, Desc: desc, Selected: selected})
	}
	mk("sandbox", "Open Terminal", "farm Docker sandbox", target == "sandbox")
	if m.cfgData.FarmNativeAdmin {
		mk("farm", "Farm native", "farm host shell · service user", target == "farm")
	}
	for _, h := range m.cfgData.DesktopHarnesses {
		label := h.Name
		if label == "" {
			label = h.ID
		}
		desc := "companion"
		if h.Online {
			desc += " · online"
		} else {
			desc += " · offline"
		}
		if h.Workspace != "" {
			desc += " · " + h.Workspace
		}
		mk("companion:"+h.ID, label, desc,
			target == "companion" && m.cfgData.DesktopSelected == h.ID)
	}
	for i, it := range lp.Items {
		if it.Selected {
			lp.Cursor = i
			break
		}
	}
	return func() tea.Msg { return listPickerMsg{lp} }
}

func (m *Model) setMachineCmd(id string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if id == "sandbox" {
			if err := m.client.Post(ctx, "/api/assistant/terminal-target", map[string]any{"target": "sandbox"}, nil); err != nil {
				return errMsg{err}
			}
			_ = m.client.Post(ctx, "/api/assistant/companion/harnesses/select", map[string]any{"id": "none"}, nil)
			return commandDoneMsg{text: "terminal machine: Open Terminal sandbox", reload: true}
		}
		if id == "farm" {
			if err := m.client.Post(ctx, "/api/assistant/terminal-target", map[string]any{"target": "farm"}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "terminal machine: farm native", reload: true}
		}
		if strings.HasPrefix(id, "companion:") {
			hid := strings.TrimPrefix(id, "companion:")
			if err := m.client.Post(ctx, "/api/assistant/terminal-target", map[string]any{"target": "companion"}, nil); err != nil {
				return errMsg{err}
			}
			if err := m.client.Post(ctx, "/api/assistant/companion/harnesses/select", map[string]any{"id": hid}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "terminal machine: " + hid, reload: true}
		}
		return errMsg{errors.New("unknown machine: " + id)}
	}
}

func (m *Model) artifactSource() string {
	switch m.settings.TerminalTarget {
	case "farm":
		return "native"
	case "companion":
		return "desktop"
	default:
		return "terminal"
	}
}

func (m *Model) loadArtifactsCmd(kind string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		sources := []struct{ name, path string }{
			{"terminal", "/api/addons/terminal/artifacts"},
		}
		if m.cfgData.FarmNativeAdmin {
			sources = append(sources, struct{ name, path string }{"native", "/api/assistant/native/artifacts"})
		}
		if m.cfgData.DesktopConnected {
			sources = append(sources, struct{ name, path string }{"desktop", "/api/assistant/desktop/artifacts"})
		}
		var items []string
		seen := map[string]bool{}
		m.artifactSources = map[string]string{}
		for _, src := range sources {
			var out struct {
				Artifacts []map[string]any `json:"artifacts"`
			}
			if err := m.client.Get(ctx, src.path, &out); err != nil {
				continue
			}
			for _, a := range out.Artifacts {
				p, ok := a["path"].(string)
				if !ok || p == "" || seen[p] {
					continue
				}
				seen[p] = true
				m.artifactSources[p] = src.name
				items = append(items, p)
			}
		}
		sort.Strings(items)
		if kind == "" {
			kind = "artifacts"
		}
		title := "Artifacts"
		switch kind {
		case "artifact-download":
			title = "Download artifact"
		case "artifact-delete":
			title = "Delete artifact"
		}
		lp := &listPicker{Kind: kind, Title: title}
		for _, p := range items {
			lp.Items = append(lp.Items, pickerItem{ID: p, Label: p,
				Desc: m.artifactSources[p] + " artifact"})
		}
		return listPickerMsg{lp}
	}
}

func (m *Model) artifactDownloadCmd(path, out string) tea.Cmd {
	source := m.artifactSources[path]
	if source == "" {
		source = m.artifactSource()
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
		defer cancel()
		var raw []byte
		var err error
		if source == "native" {
			raw, err = m.client.RawArtifact(ctx, http.MethodGet, "/api/assistant/native/artifacts/download?path="+urlQuery(path), nil)
		} else if source == "desktop" {
			var f struct{ Encoding, Content string }
			err = m.client.Get(ctx, "/api/assistant/desktop/file?path="+urlQuery(path), &f)
			if err == nil {
				if f.Encoding == "base64" {
					raw, err = base64.StdEncoding.DecodeString(strings.TrimSpace(f.Content))
				} else {
					raw = []byte(f.Content)
				}
			}
		} else {
			raw, err = m.client.RawArtifact(ctx, http.MethodGet, "/api/addons/terminal/artifacts?path="+urlQuery(path), nil)
		}
		if err != nil {
			return errMsg{err}
		}
		if out == "" {
			out = filepath.Base(path)
		}
		if err := os.WriteFile(out, raw, 0o600); err != nil {
			return errMsg{err}
		}
		return commandDoneMsg{text: "downloaded " + out}
	}
}

func (m *Model) artifactDeleteCmd(path string) tea.Cmd {
	source := m.artifactSources[path]
	if source == "" {
		source = m.artifactSource()
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
		defer cancel()
		if source == "native" {
			if err := m.client.Delete(ctx, "/api/assistant/native/artifacts?path="+urlQuery(path), nil); err != nil {
				return errMsg{err}
			}
		} else if source == "desktop" {
			if err := m.client.Post(ctx, "/api/assistant/desktop/artifacts/delete", map[string]any{"paths": []string{path}}, nil); err != nil {
				return errMsg{err}
			}
		} else if err := m.client.Delete(ctx, "/api/addons/terminal/artifacts?path="+urlQuery(path), nil); err != nil {
			return errMsg{err}
		}
		return commandDoneMsg{text: "deleted " + path}
	}
}

func (m *Model) agentCancelPickerCmd() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Agents []map[string]any `json:"agents"`
		}
		if err := m.client.Get(ctx, "/api/assistant/agents?chat_id="+urlQuery(m.chat.ID), &out); err != nil {
			return errMsg{err}
		}
		lp := &listPicker{Kind: "agent-cancel", Title: "Cancel agent"}
		for _, a := range out.Agents {
			id := fmt.Sprint(a["id"])
			name := fmt.Sprint(a["name"])
			if name == "" || name == "<nil>" {
				name = id
			}
			lp.Items = append(lp.Items, pickerItem{ID: id, Label: name, Desc: truncate(fmt.Sprint(a["status"]), 40)})
		}
		return listPickerMsg{lp}
	}
}

func (m *Model) agentCancelCmd(id string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if err := m.client.Post(ctx, "/api/assistant/agents/"+id+"/cancel", map[string]any{}, nil); err != nil {
			return errMsg{err}
		}
		return commandDoneMsg{text: "cancelled " + id}
	}
}

func (m *Model) memoryActionCmd(action, name string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
		defer cancel()
		path := "/api/assistant/memory/" + action
		body := map[string]any{}
		if name != "" {
			body["name"] = name
		}
		if action == "create" {
			body["model"] = m.settings.EmbeddingModel
		}
		if err := m.client.Post(ctx, path, body, nil); err != nil {
			return errMsg{err}
		}
		return commandDoneMsg{text: "memory " + action}
	}
}

func (m *Model) automationsCmd(kind string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Jobs []map[string]any `json:"jobs"`
		}
		if err := m.client.Get(ctx, "/api/assistant/automations", &out); err != nil {
			return errMsg{err}
		}
		return automationsPickerMsg{jobs: out.Jobs, kind: kind}
	}
}

func (m *Model) imageAttachCmd(path string) tea.Cmd {
	return func() tea.Msg {
		b, err := os.ReadFile(path)
		if err != nil {
			return errMsg{err}
		}
		ext := strings.ToLower(filepath.Ext(path))
		mime := "image/png"
		switch ext {
		case ".jpg", ".jpeg":
			mime = "image/jpeg"
		case ".gif":
			mime = "image/gif"
		case ".webp":
			mime = "image/webp"
		}
		m.pendingImages = append(m.pendingImages, "data:"+mime+";base64,"+base64.StdEncoding.EncodeToString(b))
		m.pendingImageNames = append(m.pendingImageNames, filepath.Base(path))
		return noticeMsg{fmt.Sprintf("image attached (%d). Add more or send when ready.", len(m.pendingImages))}
	}
}

func (m *Model) importChatCmd(path string) tea.Cmd {
	return func() tea.Msg {
		b, err := os.ReadFile(path)
		if err != nil {
			return errMsg{err}
		}
		var body map[string]any
		if err := json.Unmarshal(b, &body); err != nil {
			return errMsg{err}
		}
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		var c api.Chat
		if err := m.client.Post(ctx, "/api/assistant/chats/import", body, &c); err != nil {
			return errMsg{err}
		}
		return chatLoadedMsg{c}
	}
}

func (m *Model) openFilePicker(purpose string) tea.Cmd {
	title := "Choose a file"
	switch purpose {
	case "image":
		title = "Attach image"
	case "attach":
		title = "Attach document"
	case "import":
		title = "Import chat JSON"
	}
	dir, err := os.Getwd()
	if err != nil {
		return func() tea.Msg { return errMsg{err} }
	}
	fp := &filePicker{Title: title, Purpose: purpose, Dir: dir,
		Selected: map[string]bool{}, Marked: map[string]bool{}}
	if err := fp.load(dir); err != nil {
		return func() tea.Msg { return errMsg{err} }
	}
	m.filePicker = fp
	m.refresh()
	return nil
}

func (m *Model) filePickerUp() {
	fp := m.filePicker
	if fp == nil {
		return
	}
	parent := filepath.Dir(fp.Dir)
	if parent == fp.Dir {
		return
	}
	if err := fp.load(parent); err != nil {
		return
	}
	m.refresh()
}

func (m *Model) filePickerEnter() tea.Cmd {
	fp := m.filePicker
	if fp == nil || fp.Cursor < 0 || fp.Cursor >= len(fp.Items) {
		return nil
	}
	it := fp.Items[fp.Cursor]
	if it.IsDir {
		if err := fp.load(it.Path); err != nil {
			return func() tea.Msg { return errMsg{err} }
		}
		m.refresh()
		return nil
	}
	purpose := fp.Purpose
	if purpose == "image" || purpose == "attach" {
		paths := []string{it.Path}
		if len(fp.Marked) > 0 {
			paths = paths[:0]
			for path, on := range fp.Marked {
				if on {
					paths = append(paths, path)
				}
			}
			sort.Strings(paths)
		}
		var cmds []tea.Cmd
		for _, path := range paths {
			fp.Selected[path] = true
			if purpose == "image" {
				cmds = append(cmds, m.imageAttachCmd(path))
			} else {
				cmds = append(cmds, m.attachDocCmd(path))
			}
		}
		fp.Marked = map[string]bool{}
		m.refresh()
		return tea.Batch(cmds...)
	}
	if purpose == "import" {
		m.filePicker = nil
		m.refresh()
		return m.importChatCmd(it.Path)
	}
	m.filePicker = nil
	m.refresh()
	return nil
}

func (fp *filePicker) load(dir string) error {
	dir, err := filepath.Abs(dir)
	if err != nil {
		return err
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return err
	}
	fp.Dir = dir
	fp.Cursor = 0
	fp.Items = nil
	parent := filepath.Dir(dir)
	if parent != dir {
		fp.Items = append(fp.Items, filePickerItem{Name: "..", Path: parent, IsDir: true})
	}
	var dirs, files []filePickerItem
	for _, e := range entries {
		name := e.Name()
		if strings.HasPrefix(name, ".") && name != "." {
			continue
		}
		path := filepath.Join(dir, name)
		if e.IsDir() {
			dirs = append(dirs, filePickerItem{Name: name + "/", Path: path, IsDir: true})
			continue
		}
		if !fp.allowed(name) {
			continue
		}
		files = append(files, filePickerItem{Name: name, Path: path})
	}
	sort.Slice(dirs, func(i, j int) bool { return dirs[i].Name < dirs[j].Name })
	sort.Slice(files, func(i, j int) bool { return files[i].Name < files[j].Name })
	fp.Items = append(fp.Items, dirs...)
	fp.Items = append(fp.Items, files...)
	return nil
}

func (fp *filePicker) allowed(name string) bool {
	ext := strings.ToLower(filepath.Ext(name))
	switch fp.Purpose {
	case "image":
		switch ext {
		case ".png", ".jpg", ".jpeg", ".gif", ".webp":
			return true
		}
		return false
	case "import":
		return ext == ".json"
	}
	return true
}

func renderFilePicker(fp *filePicker, limit int) string {
	var b strings.Builder
	hint := "↑/↓ choose · enter open · ← parent · esc close"
	if fp.Purpose == "image" || fp.Purpose == "attach" {
		hint = "↑/↓ choose · space select · enter attach · ← parent · esc done"
	}
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(fp.Title) + "  " +
		lipgloss.NewStyle().Foreground(muted).Render(hint) + "\n")
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(truncate(fp.Dir, 76)) + "\n\n")
	if len(fp.Items) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("No matching files."))
		return b.String()
	}
	start, end := windowRange(len(fp.Items), fp.Cursor, limit)
	for i := start; i < end; i++ {
		it := fp.Items[i]
		mark := "  "
		if i == fp.Cursor {
			mark = "▸ "
		}
		icon := "·"
		if it.IsDir {
			icon = "▸"
		}
		check := " "
		if fp.Purpose == "image" || fp.Purpose == "attach" {
			check = "[ ]"
			if fp.Marked[it.Path] {
				check = "[x]"
			}
		}
		if fp.Selected[it.Path] {
			icon = "✓"
		}
		line := mark + check + " " + icon + " " + truncate(it.Name, 64)
		if i == fp.Cursor {
			line = highlightSelected(line)
		}
		b.WriteString(line + "\n")
	}
	return b.String()
}

func newFormInput(placeholder string) textinput.Model {
	in := textinput.New()
	in.Placeholder = placeholder
	in.CharLimit = 500
	in.Width = 52
	return in
}

func (m *Model) openAutomationForm() tea.Cmd {
	name := newFormInput("Nightly report")
	cron := newFormInput("0 9 * * *")
	target := newFormInput("agent")
	target.SetValue("agent")
	body := newFormInput("prompt or command")
	f := &automationForm{Fields: []formField{
		{Label: "Name", Input: name},
		{Label: "Schedule (cron)", Input: cron},
		{Label: "Target (agent/sandbox/terminal)", Input: target},
		{Label: "Prompt / command", Input: body},
	}}
	f.Fields[0].Input.Focus()
	m.automationForm = f
	m.refresh()
	return textinput.Blink
}

func (m *Model) submitAutomationForm() tea.Cmd {
	f := m.automationForm
	if f == nil {
		return nil
	}
	name := strings.TrimSpace(f.Fields[0].Input.Value())
	cron := strings.TrimSpace(f.Fields[1].Input.Value())
	target := strings.TrimSpace(f.Fields[2].Input.Value())
	text := strings.TrimSpace(f.Fields[3].Input.Value())
	if name == "" || cron == "" || text == "" {
		f.Err = "name, schedule, and prompt/command are required"
		m.refresh()
		return nil
	}
	if target == "" {
		target = "agent"
	}
	payload := map[string]any{
		"name": name, "cron": cron, "kind": "task",
		"target": target, "enabled": true,
	}
	if target == "terminal" {
		payload["command"] = text
	} else {
		payload["prompt"] = text
	}
	m.automationForm = nil
	m.refresh()
	return m.createAutomationCmd(payload)
}

func (m *Model) createAutomationCmd(payload map[string]any) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		if err := m.client.Post(ctx, "/api/assistant/automations", payload, nil); err != nil {
			return errMsg{err}
		}
		return commandDoneMsg{text: "automation created"}
	}
}

func (m *Model) openProviderForm(existing map[string]any) {
	name, base, key, models := "", "", "", ""
	editID := ""
	internal := false
	if existing != nil {
		editID = fmt.Sprint(existing["id"])
		name = fmt.Sprint(existing["name"])
		base = fmt.Sprint(existing["base_url"])
		internal, _ = existing["internal"].(bool)
		label := strings.ToLower(editID + " " + name)
		if strings.Contains(label, "anthropic") || strings.Contains(label, "claude") {
			internal = true
		}
		models = ""
		if raw, ok := existing["models"].([]any); ok {
			parts := make([]string, 0, len(raw))
			for _, x := range raw {
				parts = append(parts, fmt.Sprint(x))
			}
			models = strings.Join(parts, ", ")
		}
	}
	fields := []formField{
		{Label: "Provider ID", Input: newFormInput("openrouter")},
		{Label: "Name", Input: newFormInput("OpenRouter")},
		{Label: "Base URL", Input: newFormInput("https://...")},
		{Label: "API key", Input: newFormInput("sk-...")},
		{Label: "Models (comma separated)", Input: newFormInput("model-a, model-b")},
	}
	fields[0].Input.SetValue(editID)
	fields[1].Input.SetValue(name)
	if existing != nil {
		fields[0].Hidden = true
		fields[1].Hidden = true
		fields[2].Hidden = true
		fields[2].Input.SetValue("Farm-managed bridge")
	} else {
		fields[2].Input.SetValue(base)
	}
	fields[3].Input.SetValue(key)
	fields[4].Input.SetValue(models)
	title := "Custom provider"
	if existing != nil {
		title = name
	}
	f := &providerForm{Fields: fields, Title: title, EditID: editID,
		Internal: internal, InternalBase: base}
	if base != "" {
		f.Focus = 3
	}
	f.Fields[f.Focus].Input.Focus()
	m.providerForm = f
	m.refresh()
}

func renderProviderForm(f *providerForm, limit int) string {
	var b strings.Builder
	title := f.Title
	if title == "" {
		title = "Cloud provider"
	}
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(title) + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("tab next · enter save · esc cancel") + "\n\n")
	limit = max(3, min(limit, len(f.Fields)))
	for i := 0; i < len(f.Fields); i++ {
		if f.Fields[i].Hidden {
			continue
		}
		mark := "  "
		if i == f.Focus {
			mark = "▸ "
		}
		b.WriteString(mark + lipgloss.NewStyle().Foreground(muted).Render(f.Fields[i].Label) + "\n  " +
			f.Fields[i].Input.View() + "\n\n")
	}
	if f.Err != "" {
		b.WriteString(lipgloss.NewStyle().Foreground(bad).Render(f.Err))
	}
	return strings.TrimRight(b.String(), "\n")
}

func (m *Model) submitProviderForm() tea.Cmd {
	f := m.providerForm
	if f == nil {
		return nil
	}
	id := strings.TrimSpace(f.Fields[0].Input.Value())
	name := strings.TrimSpace(f.Fields[1].Input.Value())
	base := strings.TrimSpace(f.Fields[2].Input.Value())
	if f.InternalBase != "" {
		base = f.InternalBase
	}
	key := strings.TrimSpace(f.Fields[3].Input.Value())
	modelText := strings.TrimSpace(f.Fields[4].Input.Value())
	var models []string
	for _, x := range strings.Split(modelText, ",") {
		if x = strings.TrimSpace(x); x != "" {
			models = append(models, x)
		}
	}
	if id == "" || base == "" || len(models) == 0 {
		f.Err = "provider ID, base URL, and models are required"
		m.refresh()
		return nil
	}
	m.providerForm = nil
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Providers []map[string]any `json:"providers"`
		}
		if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
			return errMsg{err}
		}
		next := make([]map[string]any, 0, len(out.Providers)+1)
		for _, p := range out.Providers {
			if fmt.Sprint(p["id"]) != id {
				next = append(next, p)
			}
		}
		next = append(next, map[string]any{
			"id": id, "name": name, "base_url": base, "api_key": key,
			"models": models,
		})
		if err := m.client.Put(ctx, "/api/assistant/providers",
			map[string]any{"providers": next}, nil); err != nil {
			return errMsg{err}
		}
		return commandDoneMsg{text: "provider saved: " + id, reload: true}
	}
}

func renderAutomationForm(f *automationForm, limit int) string {
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("New automation") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("tab next · enter create · esc cancel") + "\n\n")
	limit = max(3, min(limit, len(f.Fields)))
	for i := 0; i < len(f.Fields); i++ {
		mark := "  "
		if i == f.Focus {
			mark = "▸ "
		}
		label := lipgloss.NewStyle().Foreground(muted).Render(f.Fields[i].Label)
		b.WriteString(mark + label + "\n  " + f.Fields[i].Input.View() + "\n\n")
	}
	if f.Err != "" {
		b.WriteString(lipgloss.NewStyle().Foreground(bad).Render(f.Err))
	}
	return strings.TrimRight(b.String(), "\n")
}

func urlQuery(s string) string {
	return strings.ReplaceAll(strings.ReplaceAll(s, "%", "%25"), " ", "%20")
}

func (m *Model) anyRunningAgents() bool {
	for _, a := range m.agents {
		st := fmt.Sprint(a["status"])
		if st == "running" || st == "queued" {
			return true
		}
	}
	return false
}

func (m *Model) listenAgents() tea.Cmd {
	if m.agentsCancel != nil {
		m.agentsCancel()
	}
	ch := make(chan tea.Msg, 32)
	ctx, cancel := context.WithCancel(context.Background())
	m.agentsCancel = cancel
	m.agentsCh = ch
	go func() {
		defer close(ch)
		err := m.client.EventStreamPath(ctx, "/api/assistant/agents/stream?chat_id="+urlQuery(m.chat.ID), func(ev map[string]any) {
			if ev["type"] == "agents" {
				raw, _ := ev["agents"].([]any)
				rows := make([]map[string]any, 0, len(raw))
				for _, r := range raw {
					if mm, ok := r.(map[string]any); ok {
						rows = append(rows, mm)
					}
				}
				select {
				case ch <- agentsMsg{rows}:
				case <-ctx.Done():
				}
			} else if ev["type"] == "agent" {
				if a, ok := ev["agent"].(map[string]any); ok {
					select {
					case ch <- agentEventMsg{agent: a}:
					case <-ctx.Done():
					}
				}
			}
		})
		if err != nil && ctx.Err() == nil {
			ch <- errMsg{err}
		}
		ch <- agentsClosedMsg{}
	}()
	return waitForStream(ch)
}

func (m *Model) notificationsCmd() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Notifications []map[string]any `json:"notifications"`
		}
		if err := m.client.Get(ctx, "/api/assistant/notifications", &out); err != nil {
			return errMsg{err}
		}
		lp := &listPicker{Kind: "notifications", Title: "Notifications"}
		for _, n := range out.Notifications {
			id := fmt.Sprint(n["id"])
			name := fmt.Sprint(n["name"])
			if name == "" || name == "<nil>" {
				name = "Notification"
			}
			lp.Items = append(lp.Items, pickerItem{ID: id, Label: name, Desc: truncate(fmt.Sprint(n["summary"]), 80)})
		}
		return listPickerMsg{lp}
	}
}

func (m *Model) agentsCmd() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var out struct {
			Agents []map[string]any `json:"agents"`
		}
		if err := m.client.Get(ctx, "/api/assistant/agents?chat_id="+urlQuery(m.chat.ID), &out); err != nil {
			return errMsg{err}
		}
		var b strings.Builder
		for _, a := range out.Agents {
			b.WriteString(fmt.Sprintf("%v  %v  %v\n", a["id"], a["status"], a["task"]))
		}
		if b.Len() == 0 {
			b.WriteString("no sub-agents")
		}
		return noticeMsg{b.String()}
	}
}

func (m *Model) automationActionCmd(action, id string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 120*time.Second)
		defer cancel()
		switch action {
		case "automation-run":
			if err := m.client.Post(ctx, "/api/assistant/automations/"+id+"/run", map[string]any{}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "automation started"}
		case "automation-toggle":
			if err := m.client.Post(ctx, "/api/assistant/automations/"+id+"/toggle", map[string]any{}, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "automation toggled"}
		default:
			if err := m.client.Delete(ctx, "/api/assistant/automations/"+id, nil); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: "automation deleted"}
		}
	}
}

func (m *Model) attachDocCmd(path string) tea.Cmd {
	return func() tea.Msg {
		if m.settings.Collection == "" {
			return noticeMsg{"pick a memory collection first: /collection <name>"}
		}
		if m.settings.EmbeddingModel == "" {
			return noticeMsg{"pick an embedding model in Settings → Models first"}
		}
		b, err := os.ReadFile(path)
		if err != nil {
			return errMsg{err}
		}
		ctx, cancel := context.WithTimeout(context.Background(), 300*time.Second)
		defer cancel()
		var out struct {
			Collection string `json:"collection"`
			Upserted   int    `json:"upserted"`
			Documents  []struct {
				DocID  string `json:"doc_id"`
				Title  string `json:"title"`
				Source string `json:"source"`
			} `json:"documents"`
		}
		body := map[string]any{
			"collection": m.settings.Collection,
			"model":      m.settings.EmbeddingModel,
			"files": []map[string]any{{
				"filename": filepath.Base(path),
				"data_b64": base64.StdEncoding.EncodeToString(b),
			}},
		}
		if err := m.client.Post(ctx, "/api/assistant/ingest", body, &out); err != nil {
			return errMsg{err}
		}
		var titles []string
		for _, d := range out.Documents {
			if d.DocID == "" {
				continue
			}
			m.chat.PinnedDocs = append(m.chat.PinnedDocs, d.DocID)
			title := d.Title
			if title == "" {
				title = d.Source
			}
			if title == "" {
				title = d.DocID
			}
			titles = append(titles, title)
		}
		m.pendingDocs = append(m.pendingDocs, filepath.Base(path))
		return noticeMsg{fmt.Sprintf("attached %s (%d chunks)", strings.Join(titles, ", "), out.Upserted)}
	}
}

func (m *Model) setModelCmd(id string) tea.Cmd {
	m.settings.ChatModel = id
	m.refresh()
	save := func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if err := m.client.Post(ctx, "/api/assistant/settings", map[string]any{"settings": m.settings}, nil); err != nil {
			return errMsg{err}
		}
		return noticeMsg{"model: " + id}
	}
	return tea.Batch(save, m.loadCapacity(id))
}

func (m *Model) applyTheme(family, mode string) {
	if family == "" {
		family = "nord"
	}
	if mode == "" {
		mode = "dark"
	}
	mode = "dark"
	m.themeFamily, m.themeMode = family, mode
	for _, t := range m.themes {
		if t.ID != family {
			continue
		}
		tokens := t.DarkTokens
		if mode == "light" && len(t.LightTokens) > 0 {
			tokens = t.LightTokens
		}
		if len(tokens) > 0 {
			if v := tokens["--bg"]; v != "" {
				m.themeBG = v
			}
			if v := tokens["--text"]; v != "" {
				m.themeFG = v
			} else {
				m.themeFG = readableFG(m.themeBG)
			}
			if v := tokens["--surface"]; v != "" {
				m.surfaceHex = v
			} else {
				m.surfaceHex = mixHex(m.themeBG, "#ffffff", 0.06)
			}
			if v := tokens["--raised"]; v != "" {
				m.surfaceUserHex = v
			} else {
				m.surfaceUserHex = mixHex(m.surfaceHex, "#ffffff", 0.05)
			}
			if v := tokens["--accent"]; v != "" {
				accent = lipgloss.Color(v)
			}
			if v := tokens["--muted"]; v != "" {
				muted = lipgloss.Color(v)
			}
			if v := tokens["--border"]; v != "" {
				borderCol = lipgloss.Color(v)
			}
			if v := tokens["--hover"]; v != "" {
				panel = lipgloss.Color(v)
			}
			if v := tokens["--ok"]; v != "" {
				good = lipgloss.Color(v)
			}
			if v := tokens["--warn"]; v != "" {
				warn = lipgloss.Color(v)
			}
			if v := tokens["--bad"]; v != "" {
				bad = lipgloss.Color(v)
			}
			accentHex := tokens["--accent"]
			if accentHex == "" && len(t.Swatch) >= 2 {
				accentHex = t.Swatch[1]
			}
			if mode == "light" {
				m.surfaceHex = mixHex(m.themeBG, "#000000", 0.045)
				m.surfaceUserHex = mixHex(m.surfaceHex, accentHex, 0.05)
			} else {
				m.surfaceHex = mixHex(m.themeBG, "#000000", 0.16)
				m.surfaceUserHex = mixHex(m.surfaceHex, accentHex, 0.07)
			}
			if accentHex != "" {
				borderCol = lipgloss.Color(mixHex(m.themeBG, accentHex, 0.30))
			}
		} else if len(t.Swatch) >= 2 {
			m.themeBG = t.Swatch[0]
			if !isLightHex(m.themeBG) {
				m.themeBG = mixHex(m.themeBG, "#1b2030", 0.35)
				m.themeBG = mixHex(m.themeBG, "#ffffff", 0.10)
			}
			m.themeFG = readableFG(m.themeBG)
			accent = lipgloss.Color(t.Swatch[1])
			if len(t.Swatch) >= 3 {
				panel = lipgloss.Color(t.Swatch[2])
			}
			if isLightHex(m.themeBG) {
				m.surfaceHex = mixHex(m.themeBG, "#000000", 0.06)
				m.surfaceUserHex = mixHex(m.themeBG, t.Swatch[1], 0.10)
			} else {
				m.surfaceHex = mixHex(m.themeBG, "#ffffff", 0.07)
				m.surfaceUserHex = mixHex(m.themeBG, t.Swatch[1], 0.18)
			}
			borderCol = lipgloss.Color(mixHex(m.themeBG, m.themeFG, 0.22))
		}
		surface = lipgloss.Color(m.surfaceHex)
		surfaceUser = lipgloss.Color(m.surfaceUserHex)
		bg = lipgloss.Color(m.themeBG)
		m.input.FocusedStyle.Base = lipgloss.NewStyle()
		m.input.BlurredStyle.Base = lipgloss.NewStyle()
		m.input.FocusedStyle.CursorLine = lipgloss.NewStyle()
		m.input.BlurredStyle.CursorLine = lipgloss.NewStyle()
		m.input.FocusedStyle.EndOfBuffer = lipgloss.NewStyle()
		m.input.BlurredStyle.EndOfBuffer = lipgloss.NewStyle()
		m.input.FocusedStyle.Text = lipgloss.NewStyle().Foreground(lipgloss.Color(m.themeFG))
		m.input.BlurredStyle.Text = lipgloss.NewStyle().Foreground(lipgloss.Color(m.themeFG))
		m.input.FocusedStyle.Placeholder = lipgloss.NewStyle().Foreground(muted)
		m.input.BlurredStyle.Placeholder = lipgloss.NewStyle().Foreground(muted)
		m.input.Focus()
		m.input.Cursor.SetMode(cursor.CursorStatic)
		m.input.Cursor.Blink = false
		m.input.Cursor.Style = lipgloss.NewStyle().Foreground(muted).Background(lipgloss.Color(m.themeFG))
		m.input.Cursor.TextStyle = lipgloss.NewStyle().Foreground(lipgloss.Color(m.themeFG))
		break
	}
	m.refresh()
}

func (m *Model) previewSelectedTheme() {
	if m.themeCursor < 0 || m.themeCursor >= len(m.themes) {
		return
	}
	t := m.themes[m.themeCursor]
	m.applyTheme(t.ID, m.themeMode)
	// applyTheme saves the preview identity; keep the original for Esc.
	m.themePicker = true
	m.refresh()
}

func (m *Model) applyThemeCmd(t api.Theme) tea.Cmd {
	m.applyTheme(t.ID, m.themeMode)
	if m.opts.SaveTheme != nil {
		m.opts.SaveTheme(t.ID, "dark")
	}
	return func() tea.Msg { return noticeMsg{"theme: " + t.Name} }
}

func (m *Model) loginView() string {
	title := lipgloss.NewStyle().Foreground(accent).Bold(true).Render("LRF Harness") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render(m.client.Base)
	errLine := ""
	if m.loginErr != "" {
		errLine = "\n" + lipgloss.NewStyle().Foreground(bad).Render(m.loginErr) + "\n"
	}
	body := "\nConnect to the farm\n\n" +
		"Farm URL\n" + m.loginURL.View() + "\n\n" +
		"Username\n" + m.loginUser.View() + "\n\n" +
		"Password\n" + m.loginPass.View() + "\n" + errLine + "\n" +
		lipgloss.NewStyle().Foreground(muted).Render("tab switch · enter connect · esc quit")
	if m.loginBusy {
		body += "\n\n" + lipgloss.NewStyle().Foreground(warn).Render("signing in…")
	}
	box := lipgloss.NewStyle().Border(lipgloss.RoundedBorder()).BorderForeground(accent).Padding(1, 2).Width(min(54, m.width-8)).Render(body)
	box = paintBlock(box, m.surfaceHex, min(54, m.width-8))
	return lipgloss.NewStyle().Width(m.width).Height(m.height).Align(lipgloss.Center, lipgloss.Center).Render(title + "\n\n" + box)
}

func windowRange(total, cursor, limit int) (int, int) {
	if limit < 1 {
		limit = 1
	}
	if total <= limit {
		return 0, total
	}
	start := cursor - limit/2
	if start < 0 {
		start = 0
	}
	if start+limit > total {
		start = total - limit
	}
	return start, start + limit
}

func (m *Model) modal() (string, bool) {
	limit := max(5, min(12, m.height-16))
	var content string
	switch {
	case m.agentPanel:
		content = m.renderAgentPanel()
	case m.chatPicker:
		content = renderChatPicker(m.chats, m.chat.ID, m.chatCursor, limit)
	case m.modelPicker:
		content = renderModels(m.cfgData.Chat, m.settings.ChatModel, m.modelCursor, limit)
	case m.themePicker:
		content = renderThemes(m.themes, m.themeCursor, m.viewport.Width, limit, m.themeMode)
	case m.pendingQ != nil:
		content = renderQuestion(m.pendingQ)
	case m.automationForm != nil:
		content = renderAutomationForm(m.automationForm, limit)
	case m.providerForm != nil:
		content = renderProviderForm(m.providerForm, limit)
	case m.filePicker != nil:
		content = renderFilePicker(m.filePicker, limit)
	case m.listPicker != nil:
		content = renderListPicker(m.listPicker, limit)
	case m.commandMode():
		content = renderCommandPalette(m.filteredCommands(), m.cmdCursor, limit)
	default:
		return "", false
	}
	return modalBox(content, min(96, max(48, m.width-12)), m.surfaceHex), true
}

func modalBox(content string, width int, hex string) string {
	box := lipgloss.NewStyle().
		Border(lipgloss.RoundedBorder()).
		BorderForeground(borderCol).
		Padding(1, 2).
		Width(width).
		Render(content)
	box = paintBorderFG(box, borderCol)
	return paintBlock(box, hex, width)
}

func overlayCentered(base, modal string, width, height int) string {
	return overlayCenteredArea(base, modal, width, height, 0, width)
}

func overlayCenteredArea(base, modal string, width, height, centerX, centerW int) string {
	baseLines := strings.Split(base, "\n")
	modalLines := strings.Split(modal, "\n")
	mw := 0
	for _, l := range modalLines {
		if w := ansi.StringWidth(l); w > mw {
			mw = w
		}
	}
	mh := len(modalLines)
	x := centerX + (centerW-mw)/2
	if x < centerX {
		x = centerX
	}
	y := (height - mh) / 2
	if x < 0 {
		x = 0
	}
	if y < 0 {
		y = 0
	}
	for i := 0; i < height; i++ {
		if i >= len(baseLines) {
			baseLines = append(baseLines, "")
		}
	}
	for i, ml := range modalLines {
		idx := y + i
		if idx < 0 || idx >= len(baseLines) {
			continue
		}
		bl := baseLines[idx]
		bw := ansi.StringWidth(bl)
		if bw < width {
			bl += strings.Repeat(" ", width-bw)
			bw = width
		}
		left := ansi.Cut(bl, 0, x)
		right := ansi.Cut(bl, x+mw, max(x+mw, bw))
		baseLines[idx] = left + ml + right
	}
	return strings.Join(baseLines, "\n")
}

func paintBlock(s, hex string, width int) string {
	r, g, b, ok := parseHex(hex)
	if !ok {
		return s
	}
	seq := fmt.Sprintf("\x1b[48;2;%d;%d;%dm", r, g, b)
	lines := strings.Split(s, "\n")
	for i, line := range lines {
		line = strings.ReplaceAll(line, "\x1b[49m", "\x1b[49m"+seq)
		line = strings.ReplaceAll(line, "\x1b[0m", "\x1b[0m"+seq)
		w := ansi.StringWidth(line)
		if w < width {
			line += strings.Repeat(" ", width-w)
		}
		lines[i] = seq + line + "\x1b[0m"
	}
	return strings.Join(lines, "\n")
}

func parseHex(s string) (int, int, int, bool) {
	var r, g, b int
	if _, err := fmt.Sscanf(s, "#%02x%02x%02x", &r, &g, &b); err != nil {
		return 0, 0, 0, false
	}
	return r, g, b, true
}

func luminanceHex(s string) float64 {
	r, g, b, ok := parseHex(s)
	if !ok {
		return 0
	}
	return (0.299*float64(r) + 0.587*float64(g) + 0.114*float64(b)) / 255.0
}

func isLightHex(s string) bool { return luminanceHex(s) > 0.55 }

func mixHex(a, b string, t float64) string {
	ar, ag, ab, ok1 := parseHex(a)
	br, bgc, bb, ok2 := parseHex(b)
	if !ok1 || !ok2 {
		return a
	}
	if t < 0 {
		t = 0
	} else if t > 1 {
		t = 1
	}
	return fmt.Sprintf("#%02x%02x%02x",
		int(float64(ar)+(float64(br)-float64(ar))*t),
		int(float64(ag)+(float64(bgc)-float64(ag))*t),
		int(float64(ab)+(float64(bb)-float64(ab))*t))
}

func paintBorderFG(s string, col lipgloss.Color) string {
	r, g, b, ok := parseHex(string(col))
	if !ok {
		return s
	}
	seq := fmt.Sprintf("\x1b[38;2;%d;%d;%dm", r, g, b)
	var out strings.Builder
	for _, ch := range s {
		if strings.ContainsRune("╭╮╰╯─│┃▌", ch) {
			out.WriteString(seq)
			out.WriteRune(ch)
			out.WriteString("\x1b[39m")
		} else {
			out.WriteRune(ch)
		}
	}
	return out.String()
}

func paintCanvas(s, hex string, width, height int) string {
	r, g, b, ok := parseHex(hex)
	if !ok {
		return s
	}
	base := fmt.Sprintf("\x1b[48;2;%d;%d;%dm", r, g, b)
	lines := strings.Split(s, "\n")
	out := make([]string, 0, height)
	for i := 0; i < height; i++ {
		line := ""
		if i < len(lines) {
			line = lines[i]
		}
		line = base + applyBaseBG(line, base) + "\x1b[0m" + base
		w := ansi.StringWidth(line)
		if w < width {
			line += strings.Repeat(" ", width-w)
		}
		line += "\x1b[0m"
		out = append(out, line)
	}
	return strings.Join(out, "\n")
}

func applyBaseBG(s, base string) string {
	var b strings.Builder
	active := true
	for i := 0; i < len(s); {
		if s[i] == 0x1b && i+1 < len(s) && s[i+1] == '[' {
			j := i + 2
			for j < len(s) && s[j] != 'm' {
				j++
			}
			if j < len(s) && s[j] == 'm' {
				seq := s[i : j+1]
				b.WriteString(seq)
				active = sgrHasBG(seq, active)
				if !active {
					b.WriteString(base)
					active = true
				}
				i = j + 1
				continue
			}
		}
		b.WriteByte(s[i])
		i++
	}
	return b.String()
}

func sgrHasBG(seq string, active bool) bool {
	if len(seq) < 3 {
		return active
	}
	body := seq[2 : len(seq)-1]
	parts := strings.Split(body, ";")
	for i := 0; i < len(parts); i++ {
		n := 0
		fmt.Sscanf(parts[i], "%d", &n)
		switch {
		case n == 0 || n == 49:
			active = false
		case n == 48:
			active = true
			if i+1 < len(parts) && parts[i+1] == "5" {
				i += 2
			} else if i+1 < len(parts) && parts[i+1] == "2" {
				i += 4
			}
		case (n >= 40 && n <= 47) || (n >= 100 && n <= 107):
			active = true
		}
	}
	return active
}

func readableFG(bgHex string) string {
	var r, g, b int
	if _, err := fmt.Sscanf(bgHex, "#%02x%02x%02x", &r, &g, &b); err != nil {
		return "#e6ecf7"
	}
	lum := (0.299*float64(r) + 0.587*float64(g) + 0.114*float64(b)) / 255.0
	if lum > 0.55 {
		return "#15171c"
	}
	return "#e6ecf7"
}

func (m *Model) bgEscape() string {
	hex := m.themeBG
	if hex == "" {
		hex = "#1a1b1e"
	}
	fg := m.themeFG
	if fg == "" {
		fg = "#e6ecf7"
	}
	return "\x1b]11;" + hex + "\x07\x1b]10;" + fg + "\x07"
}

func estimateTokens(msgs []api.Message) int {
	n := 0
	for _, m := range msgs {
		n += len(m.Content) + len(m.Reasoning)
		for _, t := range m.Tools {
			n += len(t.Args) + len(t.Output)
		}
	}
	return n / 4
}

func (m *Model) renderInfoPanel(h int) string {
	m.sideAgentHits = nil
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render("CONTEXT") + "\n")
	limit := m.capacity.ContextPerSlot
	if limit <= 0 {
		if strings.HasPrefix(m.currentModel(), "ollama:") {
			limit = 32768
		} else if m.capacity.ContextTotal > 0 {
			limit = m.capacity.ContextTotal
		} else {
			limit = 8192
		}
	}
	used := estimateTokens(m.chat.Messages)
	pct := 0
	if limit > 0 {
		pct = used * 100 / limit
	}
	barW := 26
	fill := pct * barW / 100
	if fill > barW {
		fill = barW
	}
	color := good
	if pct >= 90 {
		color = bad
	} else if pct >= 70 {
		color = warn
	}
	bar := lipgloss.NewStyle().Foreground(color).Render(strings.Repeat("█", fill)) +
		lipgloss.NewStyle().Foreground(lipgloss.Color("240")).Render(strings.Repeat("░", barW-fill))
	b.WriteString(bar + "\n")
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("%s / %s  (%d%%)", fmtTokens(used), fmtTokens(limit), pct)) + "\n")
	compactPct := m.settings.ContextCompactPct
	if compactPct <= 0 {
		compactPct = 90
	}
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("compact at %d%% ≈ %s", compactPct, fmtTokens(limit*compactPct/100))) + "\n")
	if m.capacity.Total > 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("%d slots · %d sub · %s/replica", m.capacity.Total, m.capacity.Subagents, fmtTokens(m.capacity.ContextTotal))) + "\n")
	}
	b.WriteString("\n")
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render("TODOS") + "\n")
	if len(m.todos) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("no active todos") + "\n")
	} else {
		for i, t := range m.todos {
			if i >= 8 {
				break
			}
			mark := "○"
			col := muted
			switch t.Status {
			case "completed":
				mark = "✓"
				col = good
			case "in_progress":
				mark = "▸"
				col = accent
			case "cancelled":
				mark = "✕"
				col = muted
			}
			b.WriteString(lipgloss.NewStyle().Foreground(col).Render(mark+" ") +
				lipgloss.NewStyle().Foreground(lipgloss.Color("252")).Render(truncate(t.Content, 26)) + "\n")
		}
	}
	if len(m.agents) > 0 {
		b.WriteString("\n" + lipgloss.NewStyle().Foreground(muted).Bold(true).Render("AGENTS") +
			lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("  %d · /agents", len(m.agents))) + "\n")
		const cols = 2
		const show = 6
		rows := (min(len(m.agents), show) + cols - 1) / cols
		cellW := 15
		for r := 0; r < rows; r++ {
			rowLine := strings.Count(b.String(), "\n")
			l1, l2 := "", ""
			for c := 0; c < cols; c++ {
				idx := r*cols + c
				if idx >= len(m.agents) || idx >= show {
					continue
				}
				a := m.agents[idx]
				status := fmt.Sprint(a["status"])
				name := fmt.Sprint(a["name"])
				if name == "" || name == "<nil>" {
					name = fmt.Sprint(a["id"])
				}
				dot := lipgloss.NewStyle().Foreground(muted).Render("○")
				if status == "running" || status == "queued" {
					dot = lipgloss.NewStyle().Foreground(good).Render(agentSpinnerFrames[m.spinner%len(agentSpinnerFrames)])
				}
				if status == "error" || status == "failed" {
					dot = lipgloss.NewStyle().Foreground(bad).Render("●")
				}
				m.sideAgentHits = append(m.sideAgentHits, agentHit{
					Start: rowLine, End: rowLine + 1, Col: c, ID: fmt.Sprint(a["id"])})
				l1 += padANSI(dot+" "+truncate(name, cellW-2), cellW+1, " ")
				l2 += padANSI(lipgloss.NewStyle().Foreground(muted).Render(truncate(status, cellW-1)), cellW+1, " ")
			}
			b.WriteString(strings.TrimRight(l1, " ") + "\n")
			b.WriteString(strings.TrimRight(l2, " ") + "\n")
		}
		if len(m.agents) > show {
			b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("+%d more", len(m.agents)-show)) + "\n")
		}
	}
	return b.String()
}

func padANSI(s string, width int, pad string) string {
	w := ansi.StringWidth(s)
	if w >= width {
		return s
	}
	return s + strings.Repeat(pad, width-w)
}

func fmtTokens(n int) string {
	if n >= 1000 {
		return fmt.Sprintf("%.1fk", float64(n)/1000)
	}
	return strconv.Itoa(n)
}

func (m *Model) needsAnim() bool {
	return m.welcomeMode() || m.busy
}

func (m *Model) animCmd() tea.Cmd {
	if m.animOn {
		return nil
	}
	m.animOn = true
	return tea.Tick(110*time.Millisecond, func(time.Time) tea.Msg { return animTickMsg{} })
}

func (m *Model) pulseColor() lipgloss.Color {
	if m.animOn && m.anim/6%2 == 0 {
		return accent
	}
	return borderCol
}

func shimmerLine(width, frame int) string {
	if width < 8 {
		return ""
	}
	pos := frame % width
	var b strings.Builder
	for i := 0; i < width; i++ {
		col := muted
		if i >= pos-5 && i <= pos+5 {
			col = accent
		}
		b.WriteString(lipgloss.NewStyle().Foreground(col).Render("─"))
	}
	return b.String()
}

func (m *Model) welcomeMode() bool {
	return len(m.chat.Messages) == 0 && !m.busy && m.pendingQ == nil
}

func (m *Model) welcomeView() string {
	model := m.settings.ChatModel
	if model == "" && len(m.cfgData.Chat) > 0 {
		model = m.cfgData.Chat[0]
	}
	width := min(78, max(48, m.width-12))
	status := lipgloss.NewStyle().Foreground(muted).Render("Build · " + truncate(model, 40) + " · " + m.themeFamily)
	box := lipgloss.NewStyle().
		Border(lipgloss.RoundedBorder()).
		BorderForeground(m.pulseColor()).
		Padding(1, 2).
		Width(width).
		Render(m.input.View() + "\n" + status)
	box = paintBorderFG(box, borderCol)
	box = paintBlock(box, m.surfaceHex, lipgloss.Width(box))
	hints := lipgloss.NewStyle().Foreground(muted).Render("enter send · / commands · ctrl+a agents · ctrl+b sessions")
	tip := lipgloss.NewStyle().Foreground(warn).Render("• ") +
		lipgloss.NewStyle().Foreground(muted).Render("Tip: type /help for commands, or /image and /attach to add files")
	notice := ""
	if m.err != "" {
		notice = "\n\n" + lipgloss.NewStyle().Foreground(bad).MaxWidth(width+8).Render(m.err)
	} else if m.notice != "" {
		notice = "\n\n" + lipgloss.NewStyle().Foreground(muted).MaxWidth(width+8).Render(m.notice)
	}
	title := lipgloss.NewStyle().Foreground(m.pulseColor()).Bold(true).Render("◆  LRF Harness")
	subtitle := lipgloss.NewStyle().Foreground(muted).Render("terminal interface")
	body := title + "\n" + subtitle + "\n" + shimmerLine(min(46, width), m.anim) + "\n\n" + box + "\n" + hints + "\n\n" + tip + notice
	main := lipgloss.NewStyle().Width(m.width).Height(max(8, m.height-2)).
		Align(lipgloss.Center, lipgloss.Center).Render(body)
	left := lipgloss.NewStyle().Foreground(accent).Bold(true).Render("◆ LRF") +
		lipgloss.NewStyle().Foreground(muted).Render("  Harness · "+m.currentMachineLabel()+" · connected · "+m.client.Base)
	right := lipgloss.NewStyle().Foreground(muted).Render("terminal · " + m.themeFamily)
	gap := m.width - 4 - lipgloss.Width(left) - lipgloss.Width(right)
	if gap < 1 {
		gap = 1
	}
	footer := left + strings.Repeat(" ", gap) + right
	return main + "\n" + footer
}

func (m *Model) currentMachineLabel() string {
	hid := strings.TrimSpace(m.settings.DesktopHarness)
	if hid == "" || hid == "none" {
		return "Farm"
	}
	for _, h := range m.cfgData.DesktopHarnesses {
		if h.ID == hid {
			if strings.TrimSpace(h.Name) != "" {
				return h.Name
			}
			return hid
		}
	}
	return hid
}

func (m *Model) ExitResumeCommand() string {
	if !m.exitHint || m.chat.ID == "" {
		return ""
	}
	return "lrf --chat " + m.chat.ID
}

func (m *Model) View() string {
	if m.width == 0 {
		return "loading…"
	}
	if m.loginNeeded {
		return paintCanvas(m.loginView(), m.themeBG, m.width, m.height)
	}
	if m.welcomeMode() {
		base := m.welcomeView()
		if modal, ok := m.modal(); ok {
			base = overlayCenteredArea(base, modal, m.width-4, m.height, 0, m.viewport.Width)
		}
		return paintCanvas(base, m.themeBG, m.width, m.height)
	}
	model := m.settings.ChatModel
	if model == "" && len(m.cfgData.Chat) > 0 {
		model = m.cfgData.Chat[0]
	}
	statusDot := lipgloss.NewStyle().Foreground(good).Render("●")
	if m.busy {
		statusDot = lipgloss.NewStyle().Foreground(warn).Render(agentSpinnerFrames[m.anim%len(agentSpinnerFrames)])
	} else if m.err != "" {
		statusDot = lipgloss.NewStyle().Foreground(bad).Render("●")
	}
	left := lipgloss.NewStyle().Foreground(accent).Bold(true).Render("◆ LRF") +
		" " + lipgloss.NewStyle().Foreground(muted).Render("Harness · "+m.currentMachineLabel())
	title := ""
	if m.chat.Title != "" {
		title = lipgloss.NewStyle().Foreground(lipgloss.Color("252")).Render(truncate(m.chat.Title, 52))
	}
	right := statusDot + " " + lipgloss.NewStyle().Foreground(muted).Render(m.status)
	if model != "" {
		right += "  " + lipgloss.NewStyle().Foreground(muted).Render(model)
	}
	headerGap := m.width - 4 - lipgloss.Width(left) - lipgloss.Width(title) - lipgloss.Width(right) - 4
	if headerGap < 1 {
		headerGap = 1
	}
	header := left + "  " + title + strings.Repeat(" ", headerGap) + right

	body := m.viewport.View()
	if m.showAgents && m.width >= 110 {
		info := m.renderInfoPanel(m.viewport.Height)
		panel := lipgloss.NewStyle().
			Width(33).
			Height(m.viewport.Height).
			Border(lipgloss.NormalBorder(), false, false, false, true).
			BorderForeground(borderCol).
			PaddingLeft(1).
			Render(info)
		panel = paintBlock(panel, m.surfaceHex, 35)
		body = lipgloss.JoinHorizontal(lipgloss.Top, body, panel)
	}

	queueView := ""
	if len(m.queue) > 0 {
		var qb strings.Builder
		qb.WriteString(lipgloss.NewStyle().Foreground(warn).Bold(true).Render(fmt.Sprintf("Queued %d", len(m.queue))) +
			lipgloss.NewStyle().Foreground(muted).Render("  /queue remove N · /queue clear") + "\n")
		for i, q := range m.queue {
			qb.WriteString(lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("%d. ", i+1)) + truncate(q, max(20, m.width-14)) + "\n")
		}
		queueView = modalBox(strings.TrimRight(qb.String(), "\n"), min(90, max(40, m.width-10)), m.surfaceHex) + "\n"
	}
	attachView := ""
	if len(m.pendingImageNames) > 0 || len(m.pendingDocs) > 0 {
		var ab strings.Builder
		ab.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(fmt.Sprintf("Attachments %d", len(m.pendingImageNames)+len(m.pendingDocs))) +
			lipgloss.NewStyle().Foreground(muted).Render("  sent with the next message"))
		for _, name := range m.pendingImageNames {
			ab.WriteString("\n" + lipgloss.NewStyle().Foreground(muted).Render("[image] ") + truncate(name, max(20, m.width-20)))
		}
		for _, name := range m.pendingDocs {
			ab.WriteString("\n" + lipgloss.NewStyle().Foreground(muted).Render("[file]  ") + truncate(name, max(20, m.width-20)))
		}
		attachView = modalBox(ab.String(), min(90, max(40, m.width-10)), m.surfaceHex) + "\n"
	}
	composerInner := lipgloss.NewStyle().
		Border(lipgloss.RoundedBorder()).
		BorderForeground(m.pulseColor()).
		Padding(0, 1).
		Width(m.width - 8).
		Render(lipgloss.NewStyle().Foreground(accent).Render("› ") + m.input.View())
	composerInner = paintBorderFG(composerInner, borderCol)
	composer := composerInner
	statusLine := ""
	if m.err != "" {
		statusLine = lipgloss.NewStyle().Foreground(bad).MaxWidth(m.width).Render(m.err) + "\n"
	} else if m.notice != "" {
		statusLine = lipgloss.NewStyle().Foreground(muted).MaxWidth(m.width).Render(m.notice) + "\n"
	}
	hints := lipgloss.NewStyle().Foreground(muted).Render("enter send · shift+enter newline · click thinking/tools · pgup/pgdn scroll")
	rightInfo := lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("%s · %s", truncate(model, 28), m.themeFamily))
	gap := m.width - 4 - lipgloss.Width(hints) - lipgloss.Width(rightInfo) - 2
	if gap < 1 {
		gap = 1
	}
	statusLine += hints + strings.Repeat(" ", gap) + rightInfo
	inner := header + "\n" + body + "\n" + queueView + attachView + composer + "\n" + statusLine
	if modal, ok := m.modal(); ok {
		inner = overlayCenteredArea(inner, modal, m.width-4, m.height, 0, m.viewport.Width)
	}
	inner = lipgloss.NewStyle().Foreground(lipgloss.Color(m.themeFG)).Padding(0, 2).Render(inner)
	return paintCanvas(inner, m.themeBG, m.width, m.height)
}

func renderChats(chats []api.Chat, current string, h int) string {
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render("SESSIONS") + "\n\n")
	if len(chats) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("no chats yet") + "\n")
		return b.String()
	}
	for i, c := range chats {
		if i >= h-3 {
			break
		}
		title := truncate(c.Title, 22)
		if c.ID == current {
			b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("▌ "+title) + "\n")
		} else {
			b.WriteString(lipgloss.NewStyle().Foreground(lipgloss.Color("250")).Render("  "+title) + "\n")
		}
	}
	return b.String()
}

func renderAgents(agents []map[string]any, h int) string {
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render("AGENTS") + "\n\n")
	if len(agents) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("no sub-agents") + "\n")
		return b.String()
	}
	for i, a := range agents {
		if i >= h-3 {
			break
		}
		status := fmt.Sprint(a["status"])
		name := fmt.Sprint(a["name"])
		if name == "" || name == "<nil>" {
			name = fmt.Sprint(a["id"])
		}
		task := fmt.Sprint(a["task"])
		dot := lipgloss.NewStyle().Foreground(muted).Render("●")
		if status == "running" {
			dot = lipgloss.NewStyle().Foreground(good).Render("●")
		}
		if status == "error" || status == "failed" {
			dot = lipgloss.NewStyle().Foreground(bad).Render("●")
		}
		b.WriteString(dot + " " + lipgloss.NewStyle().Bold(true).Render(truncate(name, 20)) + "\n")
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("  "+truncate(task, 27)) + "\n\n")
	}
	return b.String()
}

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	if n < 2 {
		return s[:n]
	}
	return s[:n-1] + "…"
}

func RenderHelp() string { return helpText }

var _ = panel
