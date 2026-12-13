package ui

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"math/rand"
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
	text        = lipgloss.Color("252")
	good        = lipgloss.Color("78")
	warn        = lipgloss.Color("214")
	bad         = lipgloss.Color("203")
	panel       = lipgloss.Color("236")
	bg          = lipgloss.Color("234")
	borderCol   = lipgloss.Color("240")
	surface     = lipgloss.Color("235")
	surfaceUser = lipgloss.Color("237")

	// Hex copies used for smooth breathing/glow mixes (set from the theme).
	themeAccentHex = "#5fafff"
	themeBorderHex = "#585858"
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
	LoadOutbox  func() string
	SaveOutbox  func(string)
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

	busy          bool
	follow        bool
	revealActive  bool
	revealTicking bool
	revealMsg     int
	revealPos     int
	mdCacheOut    string
	mdCacheIdx    int
	mdCacheLen    int
	mdCacheAt     time.Time
	genStart      time.Time
	modelFlash    time.Time
	toasts        []toastItem
	exportLink    string
	exportPath    string
	status        string
	backend       string
	harnessModel  string
	usedModel     string
	notice        string
	err           string
	errHint       string
	retryText     string
	streamRetry   int
	toolTrace     []api.Tool
	curIndex      int
	lastSeq       int64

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
	chatPickerDelete  bool
	chatPickerExport  bool
	chatCursor        int
	searchPicker      bool
	searchInput       textinput.Model
	searchCursor      int
	cmdCursor         int
	cmdOpen           bool
	// inputHistory is per-process, per-identity only. It is never persisted
	// to disk and never sent to the farm; it is cleared whenever the
	// effective farm identity changes (see resetIdentityState).
	inputHistory     []string
	historyIdx       int
	historyDraft     string
	toolDetails      bool
	thinkingOpen     map[int]bool
	toolOpen         map[string]bool
	toolSeen         map[string]bool
	clickRegions     []clickRegion
	frameLines       []string
	mouseEnabled     bool
	mouseDown        bool
	selActive        bool
	selStartRow      int
	selStartCol      int
	selEndRow        int
	selEndCol        int
	agentModalID     string
	agentData        map[string]any
	agentVP          viewport.Model
	agentErr         string
	agentPanel       bool
	agentPanelCursor int
	agentSel         map[string]bool
	agentViewID      string
	sideAgentHits    []agentHit
	spinner          int
	spinning         bool
	anim             int
	animOn           bool
	started          bool
	cfgLoaded        bool
	exitHint         bool
	switchTo         string
	queue            []string
	listPicker       *listPicker
	board            *boardView
	artifactSources  map[string]string
	filePicker       *filePicker
	wsPicker         *wsPicker
	automationForm   *automationForm
	providerForm     *providerForm
	settingsEdit     *settingsEdit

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
	eventsRetry   int
	agentsCancel  context.CancelFunc
	agentsCh      chan tea.Msg
	agentsRetry   int
	agents        []map[string]any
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
	Meta   string
	Items  []pickerItem
	Cursor int
	Multi  bool
}

type settingsEdit struct {
	Field string
	Title string
	Input textinput.Model
	Err   string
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

type wsEntry struct {
	Name  string
	Path  string
	IsDir bool
	Use   bool
	Up    bool
}

type wsPicker struct {
	Title   string
	Path    string
	Parent  string
	Machine string
	Entries []wsEntry
	Cursor  int
	Err     string
}

type wsDirMsg struct {
	machine string
	path    string
	parent  string
	entries []wsEntry
	err     error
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
	Kind         string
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
	{"mode", "Switch app mode: /mode local | /mode farm", true},
	{"new", "Start a new chat", false},
	{"session", "Open a session picker, or open by name", false},
	{"delete", "Delete a session (pick, or by name)", false},
	{"stop", "Stop the current model response", false},
	{"clear", "Clear the active session history", false},
	{"fork", "Fork the active session", true},
	{"archive", "Archive the active session", true},
	{"import", "Pick and import a session JSON file", false},
	{"export", "Export a session (pick, or active to path)", false},
	{"search", "Search sessions by title", false},
	{"model", "Switch the base chat model", false},
	{"agent-model", "Assign a model to an agent role", false},
	{"provider-catalog", "List provider presets", false},
	{"provider-remove", "Choose a provider to remove", false},
	{"decision", "Switch the decision model", false},
	{"settings", "Edit Harness settings", false},
	{"skills", "List or select Skills", false},
	{"mcp", "List or select MCP servers", false},
	{"prompts", "List or select prompt commands", false},
	{"terminal", "Choose terminal on or off", false},
	{"machine", "Choose the terminal machine backend", false},
	{"workspace", "Show or set this chat's code workspace", false},
	{"index", "Index a git workspace into the code lane", false},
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
	{"back", "Return from an agent view to the main chat", false},
	{"automations", "List automations", false},
	{"automation-run", "Pick an automation to run", false},
	{"automation-toggle", "Pick an automation to pause/resume", false},
	{"automation-delete", "Pick an automation to delete", false},
	{"automation-create", "Open the new automation form", false},
	{"board", "Open the owner-wide Kanban board", false},
	{"queue", "Show, remove, or clear queued messages", false},
	{"think", "Thinking for the current model: default, off, low, medium, high, max ('/think all <level>' for every model)", false},
	{"retry", "Resend the last message if it was interrupted", false},
	{"reload", "Reload everything from the farm", false},
	{"help", "Show all commands", false},
	{"quit", "Exit the terminal", false},
}

type layoutMsg struct{}
type chatsMsg struct {
	chats  []api.Chat
	active string
}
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
type streamRetryMsg struct{}
type revealTickMsg struct{}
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
type syncConnectedMsg struct{ ch chan tea.Msg }
type syncClosedMsg struct{ ch chan tea.Msg }
type eventsReconnectMsg struct{}
type workspaceSetMsg struct{ workspace string }

type commandDoneMsg struct {
	text   string
	err    error
	reload bool
}
type toastItem struct {
	text string
	kind string // "", "ok", "warn", "bad"
	ts   time.Time
}
type exportDoneMsg struct{ path string }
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

type providerModelsMsg struct {
	models []string
	err    error
}
type agentsDeletedMsg struct{ n int }
type todosMsg struct {
	chatID string
	todos  []api.Todo
}
type capacityMsg struct {
	cap   api.Capacity
	model string
}
type agentsClosedMsg struct{ ch chan tea.Msg }
type agentsConnectedMsg struct{ ch chan tea.Msg }
type agentsReconnectMsg struct{}

// MouseEnabled reports whether in-app mouse click targets are opted in.
// Default off so the terminal owns selection/copy/paste (no motion lag).
func MouseEnabled() bool {
	// Mouse capture is ON by default so wheel-scroll and click-to-expand work.
	// Set LRF_MOUSE=0 for full native terminal selection (or use Shift+drag in
	// most terminals while capture is on).
	switch strings.ToLower(strings.TrimSpace(os.Getenv("LRF_MOUSE"))) {
	case "0", "false", "off", "no":
		return false
	}
	return true
}

func (m *Model) assistantTitle() string {
	name := strings.TrimSpace(m.settings.AssistantName)
	if name == "" {
		return "LRF Harness"
	}
	return name
}

func (m *Model) syncAssistantName() {
	m.input.Placeholder = "Message " + m.assistantTitle() + "…  /help for commands"
}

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
		follow:         true,
		sidebar:        false,
		themeBG:        "#2f333b",
		themeFG:        "#e6ecf7",
		surfaceHex:     "#24262b",
		surfaceUserHex: "#2b2f3a",
		loginURL:       lurl,
		loginUser:      lu,
		loginPass:      lp,
		thinkingOpen:   map[int]bool{},
		toolOpen:       map[string]bool{},
		toolSeen:       map[string]bool{},
		themes:         themes,
		themeFamily:    family,
		themeMode:      mode,
		mouseEnabled:   MouseEnabled(),
	}
	m.applyTheme(family, mode)
	if opts.LoadOutbox != nil {
		m.retryText = strings.TrimSpace(opts.LoadOutbox())
	}
	return m
}

// persistOutbox writes (or clears) the interrupted-message outbox so a
// dropped session can be retried even after the terminal is relaunched.
func (m *Model) persistOutbox(text string) {
	if m.opts.SaveOutbox != nil {
		m.opts.SaveOutbox(text)
	}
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
		return chatsMsg{out.Chats, out.Active}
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

var thinkingLevels = []string{"default", "off", "low", "medium", "high", "max"}

func normThinking(v string) string {
	v = strings.ToLower(strings.TrimSpace(v))
	switch v {
	case "none", "nothink", "no", "false", "disabled":
		return "off"
	case "on", "true":
		return "high"
	case "xhigh", "ultra":
		return "max"
	case "minimal", "min":
		return "low"
	case "med":
		return "medium"
	case "auto":
		return "default"
	}
	for _, l := range thinkingLevels {
		if v == l {
			return v
		}
	}
	return ""
}

// thinkingKey is the model id the farm uses for per-model thinking levels:
// harness:<backend>[:<model>] for harness turns, else the chat model.
func (m *Model) thinkingKey() string {
	if m.backend != "" && m.backend != "farm" {
		k := "harness:" + m.backend
		if m.harnessModel != "" {
			k += ":" + m.harnessModel
		}
		return k
	}
	return m.currentModel()
}

// thinkingFor returns the saved level for a model and where it came from.
func (m *Model) thinkingFor(key string) (string, string) {
	if l := normThinking(m.settings.ThinkingByModel[key]); l != "" && l != "default" {
		return l, "this model"
	}
	if i := strings.LastIndex(key, ":"); strings.HasPrefix(key, "harness:") && i > len("harness:") {
		if l := normThinking(m.settings.ThinkingByModel[key[:i]]); l != "" && l != "default" {
			return l, "this harness"
		}
	}
	if l := normThinking(m.settings.ThinkingLevel); l != "" && l != "default" {
		return l, "all models"
	}
	return "default", "model default"
}

func (m *Model) setModelThinking(key, level string) tea.Cmd {
	if m.settings.ThinkingByModel == nil {
		m.settings.ThinkingByModel = map[string]string{}
	}
	// "default" is sent so the farm clears the saved entry.
	m.settings.ThinkingByModel[key] = level
	return m.saveSettingsCmd("thinking for " + key + ": " + level)
}

func (m *Model) thinkingItems(cur string) []pickerItem {
	desc := map[string]string{
		"default": "send nothing; the model's own default",
		"off":     "no thinking",
		"low":     "brief thinking",
		"medium":  "moderate thinking",
		"high":    "deep thinking",
		"max":     "the most the model offers",
	}
	var items []pickerItem
	for _, l := range thinkingLevels {
		items = append(items, pickerItem{ID: l, Label: l, Desc: desc[l], Selected: l == cur})
	}
	return items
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
		return todosMsg{chatID: chatID, todos: out.Todos}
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
	if m.busy {
		return m.noticeCmd("finish or stop the current response before switching chats")
	}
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
		}, func() {
			select {
			case ch <- syncConnectedMsg{ch}:
			case <-ctx.Done():
			}
		})
		if err != nil && ctx.Err() == nil {
			ch <- errMsg{err}
		}
		ch <- syncClosedMsg{ch}
	}()
	return waitForStream(ch)
}

func streamRetryable(err error) bool {
	if err == nil {
		return false
	}
	if errors.Is(err, api.ErrStreamTruncated) {
		return true
	}
	s := strings.ToLower(err.Error())
	return strings.Contains(s, "connection") ||
		strings.Contains(s, "unexpected eof") ||
		strings.Contains(s, "timeout") ||
		strings.Contains(s, "temporarily")
}

// streamRetryDelay covers a farm restart: 1.5s, 3s, 6s, 12s, 24s plus jitter.
func streamRetryDelay(attempt int) time.Duration {
	if attempt < 1 {
		attempt = 1
	}
	if attempt > 5 {
		attempt = 5
	}
	base := time.Duration(1500*(1<<uint(attempt-1))) * time.Millisecond
	if base > 30*time.Second {
		base = 30 * time.Second
	}
	jitter := time.Duration(rand.Int63n(int64(base/4) + 1))
	return base + jitter
}

// reconnectDelay returns a bounded, jittered delay for a reconnect attempt.
func reconnectDelay(attempt int) time.Duration {
	if attempt < 1 {
		attempt = 1
	}
	if attempt > 6 {
		attempt = 6
	}
	base := time.Duration(1<<uint(attempt-1)) * 500 * time.Millisecond
	if base > 30*time.Second {
		base = 30 * time.Second
	}
	jitter := time.Duration(rand.Int63n(int64(base/2) + 1))
	return base + jitter
}

// nextEventsBackoff advances the live-sync reconnect counter.
func (m *Model) nextEventsBackoff() time.Duration {
	if m.eventsRetry < 6 {
		m.eventsRetry++
	}
	return reconnectDelay(m.eventsRetry)
}

// nextAgentsBackoff advances the agent-stream reconnect counter.
func (m *Model) nextAgentsBackoff() time.Duration {
	if m.agentsRetry < 6 {
		m.agentsRetry++
	}
	return reconnectDelay(m.agentsRetry)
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
		// A successful login may switch the farm identity. Never carry one
		// user's in-memory history, drafts, attachments, or tool traces into
		// another user's session.
		m.resetIdentityState()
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
			if m.retryText != "" {
				m.pushToast("restored an interrupted message — /retry to resend", "warn")
			}
			found := false
			want := m.opts.Chat
			if want == "" {
				want = msg.active
			}
			if want != "" {
				for _, c := range m.chats {
					if c.ID == want {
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
		m.cfgLoaded = true
		if m.settings.ChatModel == "" && len(msg.cfg.Chat) > 0 {
			m.settings.ChatModel = msg.cfg.Chat[0]
		}

	case settingsMsg:
		if msg.settings.ChatModel != "" && msg.settings.ChatModel != m.settings.ChatModel {
			m.modelFlash = time.Now()
		}
		m.settings = msg.settings
		if m.backend == "" {
			m.backend = msg.settings.HarnessBackend
		}
		if m.harnessModel == "" {
			m.harnessModel = msg.settings.HarnessModel
		}
		m.syncAssistantName()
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

	case boardMetaMsg:
		if msg.err == nil {
			if len(msg.columns) > 0 {
				boardColumns = msg.columns
			}
			if len(msg.statuses) > 0 {
				boardStatuses = msg.statuses
			}
			m.refresh()
		}
		return m, nil

	case boardMsg:
		return m.updateBoard(msg)

	case boardDetailMsg:
		if m.board != nil {
			if msg.err != nil {
				m.board.err = msg.err.Error()
			} else if msg.kind == "comments" {
				m.board.comments = msg.comments
				m.board.showComments = true
			} else if msg.kind == "attachments" {
				m.board.attachments = msg.attachments
				m.board.showAttachments = true
			}
		}
		return m, nil

	case boardOpenMsg:
		if msg.err != nil {
			m.notice = api.BoardErrorText(msg.err)
			return m, nil
		}
		return m, m.openBoardViewCmd(msg.id)

	case boardDeletedMsg:
		if msg.err != nil {
			m.notice = api.BoardErrorText(msg.err)
		} else {
			m.notice = "board deleted"
			if m.board != nil && m.board.boardID == msg.id {
				m.board = nil
			}
		}
		return m, m.openBoardPickerCmd()

	case boardCreatedMsg:
		if msg.err != nil {
			m.notice = api.BoardErrorText(msg.err)
			return m, m.openBoardPickerCmd()
		}
		return m, m.openBoardViewCmd(msg.id)

	case boardActionDoneMsg:
		if m.board != nil {
			if msg.err != nil {
				m.board.err = msg.err.Error()
			} else {
				m.board.notice = msg.notice
			}
		}
		return m, m.loadBoardCmd()

	case agentsMsg:
		m.agentsRetry = 0
		incoming := msg.agents
		ids := map[string]bool{}
		for _, a := range incoming {
			ids[fmt.Sprint(a["id"])] = true
		}
		for _, a := range m.agents {
			id := fmt.Sprint(a["id"])
			st := fmt.Sprint(a["status"])
			parent := fmt.Sprint(a["parent_chat"])
			if parent != "" && m.chat.ID != "" && parent != m.chat.ID {
				continue
			}
			if !ids[id] && (st == "done" || st == "error" || st == "cancelled") {
				incoming = append(incoming, a)
			}
		}
		m.agents = incoming
		if !m.busy && m.status == "sub-agents running…" && !m.anyRunningAgents() {
			m.status = "ready"
		}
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
		return m, m.animCmd()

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
		m.agentsRetry = 0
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
			if !m.busy && m.status == "sub-agents running…" && !m.anyRunningAgents() {
				m.status = "ready"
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

	case agentsConnectedMsg:
		// Ignore a stale stream that was already replaced by a newer one.
		if msg.ch != m.agentsCh {
			return m, nil
		}
		// The agents stream sends an initial snapshot right after connect; just
		// reset backoff and keep the reader armed for the next event.
		m.agentsRetry = 0
		if m.agentsCh != nil {
			return m, waitForStream(m.agentsCh)
		}
		return m, nil

	case agentsClosedMsg:
		// A cancel+restart (e.g. switching chats) closes the old stream after the
		// new one is installed; only the current channel may clear or reconnect.
		if msg.ch != m.agentsCh {
			return m, nil
		}
		m.agentsCh = nil
		m.agentsCancel = nil
		if m.loginNeeded {
			return m, nil
		}
		delay := m.nextAgentsBackoff()
		return m, tea.Tick(delay, func(time.Time) tea.Msg { return agentsReconnectMsg{} })

	case agentsReconnectMsg:
		if m.agentsCh != nil || m.loginNeeded {
			return m, nil
		}
		return m, m.listenAgents()

	case todosMsg:
		if msg.chatID == m.chat.ID {
			m.todos = msg.todos
			m.refresh()
		}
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
		m.follow = true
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

	case steerAcceptedMsg:
		if m.busy {
			m.notice = "queued message joins the reply at its next step"
		}

	case chatLoadedMsg:
		// A reload of the chat already open (the server's "saved" event after
		// a turn or a stop) must keep what the user queued for it.
		sameChat := m.chat.ID != "" && m.chat.ID == msg.chat.ID
		m.chat = msg.chat
		m.backend = msg.chat.Backend
		m.follow = true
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
		// Restore the session's machine backend. Offline companions are also
		// reported now, so keep the saved backend and let it reconnect instead
		// of silently switching to the Open Terminal sandbox. Wait until config
		// is loaded so we don't warn on startup.
		if hid := strings.TrimSpace(msg.chat.HarnessID); hid != "" && hid != "none" && m.cfgLoaded {
			name := ""
			online := false
			for _, h := range m.cfgData.DesktopHarnesses {
				if h.ID == hid {
					online = h.Online
					name = strings.TrimSpace(h.Name)
					break
				}
			}
			// Keep the saved backend even when it is not in the list yet (farm
			// restarted, companion reconnecting): selecting it creates a
			// placeholder, so it comes back as soon as that harness reappears.
			cmds = append(cmds, m.setMachineCmd("companion:"+hid))
			if !online {
				label := name
				if label == "" {
					label = "companion"
				}
				m.notice = fmt.Sprintf("machine backend %q is offline — it will reconnect", label)
			}
		}
		m.toolTrace = nil
		m.lastSeq = 0
		m.usedModel = ""
		m.curIndex = -1
		m.agents = nil
		m.todos = nil
		if !sameChat {
			m.queue = nil
			m.pendingImages = nil
			m.pendingImageNames = nil
			m.pendingDocs = nil
		}
		m.refresh()
		cmds = append(cmds, m.animCmd(), m.loadAgents(), m.listenAgents())
		cmds = append(cmds, m.loadTodos(), m.loadCapacity(m.currentModel()))

	case streamStartedMsg:
		m.streamCh = msg.ch
		return m, waitForStream(msg.ch)

	case streamEventMsg:
		m.handleStreamEvent(msg.ev)
		if m.revealActive && !m.revealTicking {
			m.revealTicking = true
			cmds = append(cmds, m.revealTickCmd())
		}
		if m.streamCh != nil {
			cmds = append(cmds, waitForStream(m.streamCh))
		}
		if len(cmds) > 0 {
			return m, tea.Batch(cmds...)
		}
		return m, nil

	case streamDoneMsg:
		m.busy = false
		m.revealActive = false
		m.revealTicking = false
		if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
			m.revealPos = len(m.chat.Messages[m.curIndex].Content)
		}
		m.genStart = time.Time{}
		m.streamCh = nil
		m.streamCancel = nil
		if msg.err != nil && m.status != "stopped" {
			m.err = msg.err.Error()
			m.errHint = errHintFor(msg.err)
			m.status = "error"
			if streamRetryable(msg.err) && m.streamRetry < 5 &&
				strings.TrimSpace(m.retryText) != "" && len(m.toolTrace) == 0 {
				m.streamRetry++
				m.err, m.errHint = "", ""
				m.status = fmt.Sprintf("reconnecting… %d/5", m.streamRetry)
				m.persistOutbox(m.retryText)
				m.refresh()
				return m, tea.Tick(streamRetryDelay(m.streamRetry),
					func(time.Time) tea.Msg { return streamRetryMsg{} })
			}
			// Keep a manual resend when the retry budget is exhausted or a
			// tool call means replaying could duplicate side effects.
			streamed := false
			if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
				cur := m.chat.Messages[m.curIndex]
				streamed = strings.TrimSpace(cur.Content) != "" ||
					strings.TrimSpace(cur.Reasoning) != ""
			}
			if streamed {
				m.retryText = ""
				m.persistOutbox("")
			} else if m.retryText != "" {
				m.pushToast("response interrupted — /retry to resend", "warn")
				m.persistOutbox(m.retryText)
			}
		} else if m.status != "stopped" {
			m.streamRetry = 0
			if m.anyRunningAgents() {
				m.status = "sub-agents running…"
			} else {
				m.status = "ready"
			}
			m.retryText = ""
			m.persistOutbox("")
		} else {
			m.retryText = ""
			m.persistOutbox("")
		}
		m.syncToolTrace()
		if len(m.todos) > 0 {
			allDone := true
			for _, t := range m.todos {
				if t.Status != "completed" && t.Status != "cancelled" {
					allDone = false
					break
				}
			}
			if allDone {
				m.todos = nil
			}
		}
		m.refresh()
		cmds = append(cmds, m.saveChatCmd(), m.loadChats())
		if m.status != "stopped" && len(m.queue) > 0 {
			text := m.queue[0]
			m.queue = m.queue[1:]
			cmds = append(cmds, m.sendChat(text))
		}

	case revealTickMsg:
		if m.revealActive && m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
			s := m.chat.Messages[m.curIndex].Content
			backlog := len(s) - m.revealPos
			// Keep up with fast generation: drain proportionally so the
			// reveal does not keep typing long after the model finished.
			step := 1 + backlog/12
			if step > 32 {
				step = 32
			}
			for i := 0; i < step; i++ {
				m.revealPos = nextRevealPos(s, m.revealPos)
			}
			if m.revealPos >= len(s) {
				m.revealActive = false
				m.revealTicking = false
			} else {
				cmds = append(cmds, m.revealTickCmd())
			}
			m.refresh()
		} else {
			m.revealTicking = false
		}

	case animTickMsg:
		m.anim++
		uiFrame = m.anim
		if len(m.toasts) > 0 {
			now := time.Now()
			before := len(m.toasts)
			kept := m.toasts[:0]
			for _, t := range m.toasts {
				if now.Sub(t.ts) < 4*time.Second {
					kept = append(kept, t)
				}
			}
			m.toasts = kept
			if len(m.toasts) != before {
				m.layout()
			}
		}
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
		m.eventsRetry = 0
		if m.status == "reconnecting…" || m.status == "connecting…" {
			m.status = "ready"
		}
		m.handleSync(msg.ev)
		if t, _ := msg.ev["type"].(string); t == "board" && m.board != nil {
			cmds = append(cmds, m.loadBoardCmd())
		}
		if t, _ := msg.ev["type"].(string); t == "todos" {
			cid := fmt.Sprint(msg.ev["chat_id"])
			if cid == "" || cid == "<nil>" || cid == m.chat.ID {
				m.setTodosFrom(msg.ev["todos"])
				m.refresh()
			}
		}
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
				m.todos = nil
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
				// The active chat vanished: cancel any live stream before
				// resetting so it cannot write into the new chat.
				if m.streamCancel != nil {
					m.streamCancel()
					m.streamCancel = nil
				}
				m.streamCh = nil
				m.busy = false
				cmds = append(cmds, m.newChatCmd(""))
			} else if action == "created" || action == "deleted" ||
				action == "saved" || action == "cleared" {
				cmds = append(cmds, m.loadChats())
				ac, _ := msg.ev["auto_continue"].(string)
				if ac != "" && fmt.Sprint(msg.ev["chat_id"]) == m.chat.ID && !m.busy {
					cmds = append(cmds, m.beginSend(ac))
				} else if action == "saved" && !m.busy &&
					fmt.Sprint(msg.ev["chat_id"]) == m.chat.ID &&
					m.chat.ID != "" {
					cmds = append(cmds, m.loadChat(m.chat.ID))
				}
			}
		}
		if m.eventsCh != nil {
			cmds = append(cmds, waitForStream(m.eventsCh))
		}
		if len(cmds) > 0 {
			return m, tea.Batch(cmds...)
		}
		return m, nil

	case syncConnectedMsg:
		if msg.ch != m.eventsCh {
			return m, nil
		}
		// The server confirmed the live-sync stream: reset backoff and leave
		// any reconnecting state. Keep the reader armed for the next event.
		m.eventsRetry = 0
		if m.status == "reconnecting…" || m.status == "connecting…" {
			m.status = "ready"
		}
		if m.err != "" && m.errHint != "" {
			m.err, m.errHint = "", ""
		}
		if m.eventsCh != nil {
			return m, waitForStream(m.eventsCh)
		}
		return m, nil

	case syncClosedMsg:
		if msg.ch != m.eventsCh {
			return m, nil
		}
		m.eventsCh = nil
		m.eventsStarted = false
		m.eventsCancel = nil
		if m.loginNeeded {
			return m, nil
		}
		m.status = "reconnecting…"
		delay := m.nextEventsBackoff()
		return m, tea.Tick(delay, func(time.Time) tea.Msg { return eventsReconnectMsg{} })

	case eventsReconnectMsg:
		if m.eventsStarted || m.loginNeeded {
			return m, nil
		}
		m.status = "connecting…"
		m.refresh()
		return m, m.listenEvents()

	case artifactsMsg:
		m.notice = fmt.Sprintf("artifacts (%d):\n%s", len(msg.items), strings.Join(msg.items, "\n"))

	case workspaceSetMsg:
		m.chat.Workspace = msg.workspace
		return m, m.noticeCmd("workspace set to " + msg.workspace)
	case streamRetryMsg:
		if m.busy || m.status == "stopped" ||
			strings.TrimSpace(m.retryText) == "" {
			return m, nil
		}
		m.status = "reconnecting…"
		m.refresh()
		return m, m.retryLastCmd()
	case commandDoneMsg:
		if msg.err != nil {
			m.err = msg.err.Error()
		} else if msg.text != "" {
			m.flash(msg.text, "ok")
		}
		if msg.reload {
			cmds = append(cmds, m.loadChats(), m.loadConfig(), m.loadSettings())
		}
		if msg.text == "automation started" {
			// Agent-target automations register as live agents; refresh now
			// instead of waiting for the next stream snapshot.
			cmds = append(cmds, m.loadAgents())
		}
		cmds = append(cmds, func() tea.Msg { return layoutMsg{} })

	case providerPresetMsg:
		m.openProviderForm(msg.preset)
	case providerModelsMsg:
		if msg.err != nil {
			m.flash("discover failed: "+msg.err.Error(), "bad")
			return m, nil
		}
		if m.providerForm != nil && len(m.providerForm.Fields) >= 5 {
			m.providerForm.Fields[4].Input.SetValue(strings.Join(msg.models, ", "))
			m.providerForm.Fields[4].Input.CursorEnd()
		}
		m.flash(fmt.Sprintf("found %d model(s) — enter to save", len(msg.models)), "ok")
		m.refresh()
		return m, nil

	case noticeMsg:
		m.flash(msg.text, "")
		cmds = append(cmds, func() tea.Msg { return layoutMsg{} })

	case exportDoneMsg:
		// Exported on THIS machine (where the TUI runs); show a clickable
		// file:// link localized to this host and a confirmation modal.
		u := url.URL{Scheme: "file", Path: msg.path}
		m.exportPath = msg.path
		m.exportLink = hyperlink(u.String(), truncate(msg.path, max(20, m.width-14)))
		m.notice = ""
		m.pushToast("exported "+filepath.Base(msg.path), "ok")
		cmds = append(cmds, func() tea.Msg { return layoutMsg{} })

	case wsDirMsg:
		if msg.err != nil {
			if msg.machine != "" {
				m.notice = "machine browse unavailable; trying local…"
				return m, m.loadWsDirCmd("", msg.path)
			}
			m.wsPicker = nil
			m.notice = "workspace browse failed: " + msg.err.Error() +
				" — use /workspace <path>"
			m.refresh()
			return m, nil
		}
		m.wsPicker = &wsPicker{Title: "Workspace", Path: msg.path,
			Parent: msg.parent, Machine: msg.machine, Entries: msg.entries}
		m.refresh()
		return m, nil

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
		m.errHint = errHintFor(msg.err)
		m.status = "error"

	case tea.MouseMsg:
		// Wheel scrolls; left click toggles a tool/thinking/agent card. Motion
		// is ignored so dragging can't cause repaint lag (use Shift+drag for
		// native selection, or LRF_MOUSE=0 to disable capture entirely).
		if msg.Action == tea.MouseActionPress && msg.Button == tea.MouseButtonLeft {
			if cmd := m.handleClickAt(msg.Y-1, msg.X); cmd != nil {
				return m, cmd
			}
			return m, nil
		}
		var cmd tea.Cmd
		m.viewport, cmd = m.viewport.Update(msg)
		m.follow = m.viewport.AtBottom()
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

// errHintFor turns a raw error into a short, actionable hint for the footer.
func errHintFor(err error) string {
	if err == nil {
		return ""
	}
	var he *api.HTTPError
	switch {
	case errors.As(err, &he) && he.Status == http.StatusUnauthorized:
		return "sign in required"
	case errors.As(err, &he) && he.Status == http.StatusTooManyRequests:
		return "rate limited — retry shortly"
	case errors.As(err, &he) && he.Status >= 500:
		return "farm error — ctrl+r retries"
	case errors.Is(err, api.ErrStreamTruncated):
		return "connection dropped — /retry resends"
	case errors.Is(err, context.DeadlineExceeded):
		return "timed out — retry"
	case strings.Contains(err.Error(), "cannot reach"):
		return "farm unreachable — live sync reconnects automatically"
	}
	return ""
}

func (m *Model) layout() {
	fixed := 10
	if len(m.queue) > 0 {
		fixed += len(m.queue) + 6
	}
	if n := len(m.pendingImageNames) + len(m.pendingDocs); n > 0 {
		fixed += n + 6
	}
	if len(m.toasts) > 0 {
		fixed += len(m.toasts)
	}
	if m.exportLink != "" {
		fixed++
	}
	h := m.height - fixed
	if h < 5 {
		h = 5
	}
	w := m.width - 4
	if !m.welcomeMode() && w >= 110 {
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
	if m.board != nil && m.listPicker == nil && m.settingsEdit == nil &&
		m.filePicker == nil && m.automationForm == nil &&
		m.providerForm == nil {
		return m.handleBoardKey(k)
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
		case "ctrl+d":
			return m, m.discoverProviderModelsCmd()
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
	if m.wsPicker != nil {
		p := m.wsPicker
		switch k {
		case "esc":
			m.wsPicker = nil
			m.refresh()
			return m, nil
		case "up":
			if p.Cursor > 0 {
				p.Cursor--
			}
			m.refresh()
			return m, nil
		case "down":
			if p.Cursor < len(p.Entries)-1 {
				p.Cursor++
			}
			m.refresh()
			return m, nil
		case "left", "backspace":
			if p.Parent != "" && p.Parent != p.Path {
				return m, m.loadWsDirCmd(p.Machine, p.Parent)
			}
			return m, nil
		case "enter":
			if p.Cursor >= 0 && p.Cursor < len(p.Entries) {
				e := p.Entries[p.Cursor]
				if e.Use {
					return m, m.setWorkspaceCmd(p.Path)
				}
				if e.IsDir {
					return m, m.loadWsDirCmd(p.Machine, e.Path)
				}
			}
			return m, m.setWorkspaceCmd(p.Path)
		case "s", " ":
			return m, m.setWorkspaceCmd(p.Path)
		}
		return m, nil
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
	if m.exportPath != "" {
		// Export confirmation modal: any close key dismisses it.
		if k == "esc" || k == "enter" || k == " " {
			m.exportPath = ""
			m.refresh()
		}
		return m, nil
	}
	if m.chatPicker {
		switch k {
		case "esc":
			m.chatPicker = false
			m.chatPickerDelete = false
			m.chatPickerExport = false
			m.refresh()
			return m, nil
		case "up":
			m.moveChatCursor(-1)
			m.refresh()
			return m, nil
		case "down":
			m.moveChatCursor(1)
			m.refresh()
			return m, nil
		case "enter":
			if m.chatCursor < 0 || m.chatCursor >= len(m.chats) {
				return m, nil
			}
			id := m.chats[m.chatCursor].ID
			if m.chatPickerDelete {
				m.chatPicker = false
				m.chatPickerDelete = false
				return m, m.deleteChatCmd(id)
			}
			if m.chatPickerExport {
				m.chatPicker = false
				m.chatPickerExport = false
				return m, m.exportChatCmd(id, "")
			}
			if m.busy {
				return m, m.noticeCmd("finish or stop the current response before switching chats")
			}
			if m.chatAvailable(m.chats[m.chatCursor]) {
				m.chatPicker = false
				return m, m.loadChat(id)
			}
			// Offline rows can be highlighted but Enter won't open them.
			return m, m.noticeCmd("session's machine backend is unavailable — cannot open")
		}
		return m, nil
	}
	if m.searchPicker {
		switch k {
		case "esc":
			m.searchPicker = false
			m.searchInput.Blur()
			m.refresh()
			return m, nil
		case "up", "ctrl+p":
			m.moveSearchCursor(-1)
			m.refresh()
			return m, nil
		case "down", "ctrl+n":
			m.moveSearchCursor(1)
			m.refresh()
			return m, nil
		case "enter":
			rows := m.searchRows()
			if m.searchCursor >= 0 && m.searchCursor < len(rows) {
				c := rows[m.searchCursor]
				if m.busy {
					return m, m.noticeCmd("finish or stop the current response before switching chats")
				}
				if !m.chatAvailable(c) {
					return m, m.noticeCmd("session's machine backend is unavailable — cannot open")
				}
				m.searchPicker = false
				m.searchInput.Blur()
				return m, m.loadChat(c.ID)
			}
			return m, nil
		}
		var cmd tea.Cmd
		m.searchInput, cmd = m.searchInput.Update(msg)
		m.searchCursor = 0
		m.refresh()
		return m, cmd
	}
	if m.settingsEdit != nil {
		e := m.settingsEdit
		switch k {
		case "esc":
			m.settingsEdit = nil
			m.refresh()
			return m, nil
		case "enter":
			val := strings.TrimSpace(e.Input.Value())
			switch e.Field {
			case "system_prompt":
				m.settings.SystemPrompt = e.Input.Value()
			case "assistant_name":
				m.settings.AssistantName = val
				m.syncAssistantName()
			case "compact":
				n, err := strconv.Atoi(val)
				if err != nil || n < 50 || n > 100 {
					e.Err = "enter a number between 50 and 100"
					m.refresh()
					return m, nil
				}
				m.settings.ContextCompactPct = n
			case "agent_profile":
				m.settings.AgentProfile = val
			case "continue_order":
				var ids []string
				for _, part := range strings.Split(val, ",") {
					if p := strings.TrimSpace(part); p != "" {
						ids = append(ids, p)
					}
				}
				m.settings.ContinueOrder = ids
			case "dream_interval":
				fv, err := strconv.ParseFloat(val, 64)
				if err != nil || fv < 1 || fv > 168 {
					e.Err = "enter hours between 1 and 168"
					m.refresh()
					return m, nil
				}
				m.settings.DreamIntervalHours = fv
			case "chat_workspace":
				if val == "" {
					e.Err = "workspace cannot be empty"
					m.refresh()
					return m, nil
				}
				m.settingsEdit = nil
				return m, m.setWorkspaceCmd(val)
			case "code_index":
				parts := strings.Fields(val)
				if len(parts) == 0 {
					e.Err = "enter workspace [collection]"
					m.refresh()
					return m, nil
				}
				ws := parts[0]
				coll := ""
				if len(parts) > 1 {
					coll = parts[1]
				}
				m.settingsEdit = nil
				return m, m.indexCodeCmd(ws, coll)
			default:
				if strings.HasPrefix(e.Field, "board_comment:") {
					id := strings.TrimPrefix(e.Field, "board_comment:")
					m.settingsEdit = nil
					return m, m.boardCommentCmd(id, e.Input.Value())
				}
				if e.Field == "board_new" {
					if val == "" {
						e.Err = "enter a board name"
						m.refresh()
						return m, nil
					}
					m.settingsEdit = nil
					return m, m.boardCreateCmd(val)
				}
				if strings.HasPrefix(e.Field, "board_workspace:") {
					id := strings.TrimPrefix(e.Field, "board_workspace:")
					parts := strings.Fields(val)
					if len(parts) == 0 {
						e.Err = "enter scratch, dir <path>, or worktree <path>"
						m.refresh()
						return m, nil
					}
					typ, path := parts[0], ""
					if len(parts) > 1 {
						path = strings.Join(parts[1:], " ")
					}
					m.settingsEdit = nil
					return m, m.boardWorkspaceCmd(id, typ, path)
				}
			}
			m.settingsEdit = nil
			m.listPicker = m.buildSettingsPicker()
			return m, m.saveSettingsCmd("settings updated")
		}
		var cmd tea.Cmd
		e.Input, cmd = e.Input.Update(msg)
		return m, cmd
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
			// Linux-style completion: complete from the typed prefix, not
			// from whatever palette row is highlighted. A unique match (or
			// an exact name) completes; multiple matches do nothing.
			if name, ok := m.completeCommand(); ok {
				m.input.SetValue("/" + name + " ")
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
	if k == "ctrl+x" || (k == "esc" && m.streamCancel != nil) {
		if m.streamCancel != nil {
			m.status = "stopped"
			m.streamCancel()
		}
		return m, nil
	}
	// Esc with nothing streaming cancels the newest queued message.
	if k == "esc" && m.streamCancel == nil && len(m.queue) > 0 {
		m.removeLastQueued()
		return m, nil
	}
	if k == "ctrl+q" {
		return m, m.openQueuePicker()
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
		// The right info panel is always visible now; ctrl+a refreshes agents.
		m.pushToast("agents refreshed", "ok")
		return m, m.listenAgents()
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
		m.follow = false
		return m, nil
	}
	if k == "alt+down" || k == "ctrl+down" {
		m.viewport.ScrollDown(3)
		m.follow = m.viewport.AtBottom()
		return m, nil
	}
	if k == "pgup" {
		m.viewport.ViewUp()
		m.follow = false
		return m, nil
	}
	if k == "pgdown" {
		m.viewport.ViewDown()
		m.follow = m.viewport.AtBottom()
		return m, nil
	}
	if k == "ctrl+u" {
		m.viewport.ViewUp()
		m.follow = false
		return m, nil
	}
	if k == "ctrl+d" {
		m.viewport.ViewDown()
		m.follow = m.viewport.AtBottom()
		return m, nil
	}
	if k == "up" || k == "down" {
		if m.recallHistory(k == "up") {
			return m, nil
		}
	}
	if k == "enter" {
		text := strings.TrimSpace(m.input.Value())
		if text == "" {
			// Idle (e.g. after a stop) with messages queued: Enter sends the next.
			if !m.busy && len(m.queue) > 0 {
				next := m.queue[0]
				m.queue = m.queue[1:]
				return m, m.sendChat(next)
			}
			return m, nil
		}
		m.pushHistory(text)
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
			return m, m.steerCmd(text)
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
	// Any edit invalidates the previous palette selection: snap back to the
	// best-ranked match so Tab never completes a stale row.
	if m.commandMode() {
		m.cmdCursor = 0
	}
	// Typing also leaves history-recall mode and makes the current text the
	// new draft, matching shell behaviour.
	m.historyIdx = len(m.inputHistory)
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
	m.streamRetry = 0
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

// retryLastCmd resends the most recent message when its turn failed before
// any assistant text arrived. It trims the empty assistant placeholder and the
// original user message first so the resend doesn't duplicate history.
func (m *Model) retryLastCmd() tea.Cmd {
	if m.busy {
		return m.noticeCmd("a response is already streaming")
	}
	if strings.TrimSpace(m.retryText) == "" {
		return m.noticeCmd("nothing to retry")
	}
	text := m.retryText
	if n := len(m.chat.Messages); n > 0 {
		last := m.chat.Messages[n-1]
		if last.Role == "assistant" {
			m.chat.Messages = m.chat.Messages[:n-1]
		}
	}
	if n := len(m.chat.Messages); n > 0 {
		last := m.chat.Messages[n-1]
		if last.Role == "user" && last.Content == text {
			m.chat.Messages = m.chat.Messages[:n-1]
		}
	}
	m.retryText = ""
	m.err = ""
	m.errHint = ""
	return m.beginSend(text)
}

func (m *Model) beginSend(text string) tea.Cmd {
	chatID := m.chat.ID
	model := m.settings.ChatModel
	if model == "" && len(m.cfgData.Chat) > 0 {
		model = m.cfgData.Chat[0]
	}
	m.err = ""
	m.errHint = ""
	m.notice = ""
	m.retryText = text
	m.toolTrace = nil
	m.lastSeq = 0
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
	m.follow = true
	m.revealActive = false
	m.revealTicking = false
	m.revealMsg = m.curIndex
	m.revealPos = 0
	m.genStart = time.Now()
	m.thinkPhrase = 0
	m.status = "generating…"
	body := map[string]any{
		"model":            model,
		"capability":       "chat",
		"decision_model":   m.settings.DecisionModel,
		"backend":          m.backend,
		"harness_model":    m.harnessModel,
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

func (m *Model) setTodosFrom(raw any) {
	list, ok := raw.([]any)
	if !ok {
		return
	}
	m.todos = nil
	for _, r := range list {
		if mm, ok := r.(map[string]any); ok {
			m.todos = append(m.todos, api.Todo{
				Content:  fmt.Sprint(mm["content"]),
				Status:   fmt.Sprint(mm["status"]),
				Priority: fmt.Sprint(mm["priority"]),
			})
		}
	}
}

func (m *Model) handleStreamEvent(ev map[string]any) {
	if v, ok := ev["seq"].(float64); ok {
		seq := int64(v)
		if seq <= m.lastSeq {
			return
		}
		m.lastSeq = seq
	}
	if v, ok := ev["error"]; ok && v != nil {
		m.err = fmt.Sprint(v)
	}
	if a, ok := ev["ask_user"].(map[string]any); ok {
		m.pendingQ = parseQuestion(a)
		m.status = "question"
	}
	if _, ok := ev["agents_wait"]; ok {
		m.status = "waiting for sub-agents…"
	}
	if inj, ok := ev["user_injected"].(map[string]any); ok {
		m.applyInjected(fmt.Sprint(inj["text"]))
	}
	if _, ok := ev["reasoning_start"]; ok {
		if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
			msg := &m.chat.Messages[m.curIndex]
			if strings.TrimSpace(msg.Reasoning) != "" {
				msg.Reasoning += "\n\n<!-- thinking-block -->\n\n"
			}
			if n := len(msg.Segments); n > 0 && msg.Segments[n-1].Type == "reasoning" {
				msg.Segments[n-1].Text += "\n\n<!-- thinking-block -->\n\n"
			}
		}
	}
	if t, ok := ev["todos"].(map[string]any); ok {
		m.setTodosFrom(t["todos"])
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
	if mi, ok := ev["model_info"].(map[string]any); ok {
		if id, _ := mi["id"].(string); id != "" {
			m.usedModel = id
		}
	}
	if ti, ok := ev["thinking_info"].(map[string]any); ok {
		m.status = "thinking " + fmt.Sprint(ti["level"]) + ": " + fmt.Sprint(ti["status"])
	}
	if tu, ok := ev["tool_update"].(map[string]any); ok {
		m.applyToolUpdate(tu)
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
		id, _ := tr["id"].(string)
		for i := len(m.toolTrace) - 1; i >= 0; i-- {
			if (id != "" && m.toolTrace[i].ID == id) ||
				(id == "" && m.toolTrace[i].Name == name && toolRunning(m.toolTrace[i])) {
				m.toolTrace[i].Output = out
				m.toolTrace[i].Status = "completed"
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

func nextRevealPos(s string, pos int) int {
	if pos >= len(s) {
		return len(s)
	}
	i := pos
	for i < len(s) && s[i] > ' ' {
		i++
	}
	for i < len(s) && s[i] <= ' ' {
		i++
	}
	if i == pos {
		i++
	}
	return i
}

func (m *Model) revealTickCmd() tea.Cmd {
	return tea.Tick(24*time.Millisecond, func(time.Time) tea.Msg { return revealTickMsg{} })
}

func (m *Model) appendAssistant(s string) {
	if m.curIndex < 0 || m.curIndex >= len(m.chat.Messages) {
		return
	}
	msg := &m.chat.Messages[m.curIndex]
	if m.revealMsg != m.curIndex || m.revealPos > len(msg.Content) {
		m.revealMsg = m.curIndex
		m.revealPos = 0
	}
	m.revealActive = true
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
	msg := &m.chat.Messages[m.curIndex]
	msg.Reasoning += s
	if n := len(msg.Segments); n > 0 && msg.Segments[n-1].Type == "reasoning" {
		msg.Segments[n-1].Text += s
	} else {
		msg.Segments = append(msg.Segments, api.Segment{Type: "reasoning", Text: s})
	}
}

func toolRunning(t api.Tool) bool {
	st := strings.ToLower(strings.TrimSpace(t.Status))
	if strings.TrimSpace(t.Output) != "" {
		return false
	}
	if st == "running" {
		return true
	}
	if st != "" {
		return false
	}
	return true
}

func (m *Model) upsertTool(tc map[string]any, delta bool) {
	name, _ := tc["name"].(string)
	id, _ := tc["id"].(string)
	status, _ := tc["status"].(string)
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
		match := false
		if id != "" {
			match = m.toolTrace[i].ID == id
		} else if name != "" {
			st := strings.ToLower(strings.TrimSpace(m.toolTrace[i].Status))
			match = m.toolTrace[i].Name == name &&
				strings.TrimSpace(m.toolTrace[i].Output) == "" &&
				st != "completed" && st != "failed" && st != "error"
		}
		if !match {
			continue
		}
		if name != "" {
			m.toolTrace[i].Name = name
		}
		if id != "" {
			m.toolTrace[i].ID = id
		}
		if status != "" {
			m.toolTrace[i].Status = status
		} else if !delta {
			m.toolTrace[i].Status = "running"
		}
		if !delta {
			// One live tool at a time per chat/agent. Keep everything else
			// that has not finished visibly queued.
			for j := range m.toolTrace {
				if j == i || strings.TrimSpace(m.toolTrace[j].Output) != "" {
					continue
				}
				st := strings.ToLower(strings.TrimSpace(m.toolTrace[j].Status))
				if st != "completed" && st != "failed" && st != "error" {
					m.toolTrace[j].Status = "queued"
				}
			}
		}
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
				if segs[j].Type != "tool" {
					continue
				}
				if (id != "" && segs[j].ID == id) ||
					(id == "" && segs[j].Name == name && strings.TrimSpace(segs[j].Output) == "") {
					segs[j].Name = m.toolTrace[i].Name
					segs[j].ID = m.toolTrace[i].ID
					segs[j].Status = m.toolTrace[i].Status
					segs[j].Args = m.toolTrace[i].Args
					break
				}
			}
		}
		return
	}
	if status == "" {
		if delta {
			status = "queued"
		} else {
			status = "running"
		}
	}
	m.toolTrace = append(m.toolTrace, api.Tool{Name: name, Args: args, ID: id, Status: status})
	if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
		m.chat.Messages[m.curIndex].Segments = append(
			m.chat.Messages[m.curIndex].Segments,
			api.Segment{Type: "tool", Name: name, Args: args, ID: id, Status: status})
	}
}

func (m *Model) applyToolUpdate(tu map[string]any) {
	id, _ := tu["id"].(string)
	name, _ := tu["name"].(string)
	status, _ := tu["status"].(string)
	var args string
	if v, ok := tu["arguments"]; ok && v != nil {
		switch x := v.(type) {
		case string:
			args = x
		default:
			b, _ := json.Marshal(x)
			args = string(b)
		}
	}
	var outs string
	hasOut := false
	if v, ok := tu["output"]; ok && v != nil {
		if s, ok := v.(string); ok {
			outs = s
		} else {
			b, _ := json.Marshal(v)
			outs = string(b)
		}
		hasOut = true
	}
	idx := -1
	for i := len(m.toolTrace) - 1; i >= 0; i-- {
		if id != "" && m.toolTrace[i].ID == id {
			idx = i
			break
		}
		if id == "" && name != "" && m.toolTrace[i].Name == name && toolRunning(m.toolTrace[i]) {
			idx = i
			break
		}
	}
	if idx < 0 {
		m.toolTrace = append(m.toolTrace, api.Tool{Name: name, ID: id, Status: status})
		idx = len(m.toolTrace) - 1
		if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
			m.chat.Messages[m.curIndex].Segments = append(
				m.chat.Messages[m.curIndex].Segments,
				api.Segment{Type: "tool", Name: name, ID: id, Status: status})
		}
	}
	t := &m.toolTrace[idx]
	if name != "" {
		t.Name = name
	}
	if id != "" {
		t.ID = id
	}
	if status != "" {
		t.Status = status
	}
	if args != "" {
		t.Args = args
	}
	if hasOut {
		t.Output = outs
	}
	if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
		segs := m.chat.Messages[m.curIndex].Segments
		for j := len(segs) - 1; j >= 0; j-- {
			if segs[j].Type != "tool" {
				continue
			}
			if (id != "" && segs[j].ID == id) ||
				(id == "" && segs[j].Name == name && strings.TrimSpace(segs[j].Output) == "") {
				segs[j].Name = t.Name
				segs[j].ID = t.ID
				segs[j].Status = t.Status
				segs[j].Args = t.Args
				segs[j].Output = t.Output
				break
			}
		}
	}
	m.syncToolTrace()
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
	if m.busy {
		return m.noticeCmd("finish or stop the current response first")
	}
	m.chat = api.Chat{}
	m.queue = nil
	m.pendingImages = nil
	m.pendingImageNames = nil
	m.pendingDocs = nil
	m.backend = ""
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
	case "ask_user":
		if a, ok := ev["ask_user"].(map[string]any); ok {
			m.pendingQ = parseQuestion(a)
			m.status = "question"
		}
	case "ask_user_resolved":
		// answered or cancelled in another client (web UI): drop the form
		if m.pendingQ != nil && m.pendingQ.ID == fmt.Sprint(ev["id"]) {
			m.pendingQ = nil
			m.status = "question answered"
		}
	case "theme":
		m.status = "theme changed"
	case "artifacts":
		// refreshed on demand
	}
}

func (m *Model) refresh() {
	follow := m.follow || m.viewport.AtBottom()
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
	if follow {
		m.viewport.GotoBottom()
		m.follow = true
	}
}

// withGuide prefixes a dim vertical guide so tool/thinking/assistant blocks
// read as a nested section under the conversation.
func withGuide(s string) string {
	guide := lipgloss.NewStyle().Foreground(borderCol).Render("▏")
	lines := strings.Split(s, "\n")
	for i := range lines {
		lines[i] = guide + lines[i]
	}
	return strings.Join(lines, "\n")
}

func (m *Model) renderThinkingBlock(idx int, msg api.Message, width int) string {
	const thinkSep = "\n\n<!-- thinking-block -->\n\n"
	if strings.Contains(msg.Reasoning, thinkSep) {
		parts := strings.Split(msg.Reasoning, thinkSep)
		out := make([]string, 0, len(parts))
		for i, part := range parts {
			part = strings.TrimSpace(part)
			if part == "" {
				continue
			}
			cp := msg
			cp.Reasoning = part
			mm := *m
			if i < len(parts)-1 {
				mm.busy = false
			}
			out = append(out, mm.renderThinkingBlock(idx, cp, width))
		}
		if len(out) > 0 {
			return strings.Join(out, "\n\n")
		}
	}
	open := m.thinkingOpen[idx]
	arrow := "▸"
	if open {
		arrow = "▾"
	}
	label := arrow + " Thinking"
	if m.mouseEnabled {
		label += " · click"
	}
	streaming := m.busy && m.curIndex == idx
	if streaming {
		spin := agentSpinnerFrames[m.anim%len(agentSpinnerFrames)]
		label = arrow + " " + spin + " Thinking · streaming…"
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
	box := lipgloss.NewStyle().Padding(1, 1).Width(max(30, width)).Render(strings.TrimRight(b.String(), "\n"))
	return withGuide(paintBlock(box, bg, max(30, width)))
}

// toolIcon gives each tool a small glyph so tool cards scan quickly.
func toolIcon(name string) string {
	n := strings.ToLower(name)
	switch {
	case strings.Contains(n, "terminal") || strings.Contains(n, "shell") ||
		strings.Contains(n, "bash") || strings.Contains(n, "exec") || strings.Contains(n, "run"):
		return "$"
	case strings.Contains(n, "search") || strings.Contains(n, "grep") ||
		strings.Contains(n, "glob") || strings.Contains(n, "find"):
		return "⌕"
	case strings.Contains(n, "write") || strings.Contains(n, "edit") || strings.Contains(n, "patch"):
		return "✎"
	case strings.Contains(n, "read") || strings.Contains(n, "cat") || strings.Contains(n, "file"):
		return "▤"
	case strings.Contains(n, "web") || strings.Contains(n, "fetch") || strings.Contains(n, "http"):
		return "☁"
	case strings.Contains(n, "memory") || strings.Contains(n, "rag") || strings.Contains(n, "embed"):
		return "◈"
	case strings.Contains(n, "agent") || strings.Contains(n, "task"):
		return "◉"
	default:
		return "•"
	}
}

func (m *Model) renderToolCard(key string, t api.Tool, width int) string {
	open := m.toolDetails || m.toolOpen[key]
	arrow := "▸"
	if open {
		arrow = "▾"
	}
	raw := strings.TrimSpace(t.Output)
	running := toolRunning(t)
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
	header := arrow + " " + dot + " " +
		lipgloss.NewStyle().Foreground(accent).Render(toolIcon(t.Name)) + " " +
		lipgloss.NewStyle().Foreground(text).Bold(true).Render(t.Name) + "  " + state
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
		BorderForeground(func() lipgloss.Color {
			if running && m.animOn {
				return m.pulseColor()
			}
			return stateCol
		}()).
		Padding(1, 1).
		Width(max(24, width-2)).
		Render(header + body.String())
	return withGuide(paintBlock(box, mixHex(m.surfaceHex, m.themeBG, 0.30), lipgloss.Width(box)))
}

func orderedSegments(segs []api.Segment) []api.Segment {
	out := make([]api.Segment, 0, len(segs))
	for _, seg := range segs {
		if seg.Type == "tool" || strings.TrimSpace(seg.Text) != "" {
			out = append(out, seg)
		}
	}
	return out
}

func (m *Model) renderToolBlock(key string, tools []api.Tool, width int) string {
	running, failed := false, false
	failedCount := 0
	lastFailed := false
	for _, t := range tools {
		if toolRunning(t) {
			running = true
		}
		raw := strings.TrimSpace(t.Output)
		lastFailed = strings.HasPrefix(raw, "[error]") ||
			(strings.HasPrefix(raw, "[exit ") && !strings.HasPrefix(raw, "[exit 0]"))
		if lastFailed {
			failedCount++
		}
	}
	if failedCount > 0 && (failedCount == len(tools) || lastFailed) {
		failed = true
	}
	// Tool groups are collapsed by default, matching the GUI. Clicking the
	// group header toggles it; a running group is never forced open.
	open := m.toolDetails || m.toolOpen[key]
	arrow := "▸"
	if open {
		arrow = "▾"
	}
	counts := make([]string, 0, 3)
	seen := map[string]int{}
	for _, t := range tools {
		seen[t.Name]++
	}
	for _, t := range tools {
		if n := seen[t.Name]; n > 0 {
			label := t.Name
			if n > 1 {
				label += fmt.Sprintf(" ×%d", n)
			}
			counts = append(counts, label)
			seen[t.Name] = 0
		}
	}

	stateCol := good
	state := "done"
	dot := lipgloss.NewStyle().Foreground(good).Render("✓")
	railCol := lipgloss.Color(mixHex(string(good), m.themeBG, 0.25))
	if running && m.animOn {
		stateCol = m.pulseColor()
		state = "running"
		dot = lipgloss.NewStyle().Foreground(accent).Render(
			agentSpinnerFrames[m.anim%len(agentSpinnerFrames)])
		railCol = m.pulseColor()
	} else if running {
		stateCol = accent
		state = "running"
		dot = lipgloss.NewStyle().Foreground(accent).Render(
			agentSpinnerFrames[m.anim%len(agentSpinnerFrames)])
		railCol = accent
	} else if failed {
		stateCol = bad
		state = "error"
		dot = lipgloss.NewStyle().Foreground(bad).Render("✕")
		railCol = bad
	} else if failedCount > 0 {
		state = fmt.Sprintf("done · %d error", failedCount)
		if failedCount > 1 {
			state += "s"
		}
	}

	titleCol := text
	if running {
		titleCol = stateCol
	}
	title := lipgloss.NewStyle().Bold(true).Foreground(titleCol).Render(
		fmt.Sprintf("%d tool call%s", len(tools), plural(len(tools))))
	names := ""
	if len(counts) > 0 {
		names = truncate(strings.Join(counts, ", "), max(10, width-30))
	}
	head := arrow + " " + dot + " " + title
	if names != "" {
		head += "  " + lipgloss.NewStyle().Foreground(muted).Render(names)
	}
	head += "  " + lipgloss.NewStyle().Foreground(stateCol).Render(state)
	if !open {
		head += lipgloss.NewStyle().Foreground(muted).Render(" · click")
	}
	rail := lipgloss.NewStyle().Foreground(railCol).Render("▍")
	bg := mixHex(m.surfaceHex, m.themeBG, 0.25)
	if running && m.animOn {
		bg = mixHex(m.surfaceHex, string(m.pulseColor()), 0.12)
	}
	out := paintBlock(rail+" "+lipgloss.NewStyle().Padding(0, 1).Render(head), bg, width)
	if open {
		rowBg := mixHex(m.surfaceHex, m.themeBG, 0.42)
		for _, t := range tools {
			out += "\n" + paintBlock(rail+" "+renderToolCompact(t, width-2, m.anim), rowBg, width)
		}
	}
	return out
}

func plural(n int) string {
	if n == 1 {
		return ""
	}
	return "s"
}

func renderToolCompact(t api.Tool, width, frame int) string {
	raw := strings.TrimSpace(t.Output)
	running := toolRunning(t)
	queued := strings.EqualFold(strings.TrimSpace(t.Status), "queued") ||
		strings.EqualFold(strings.TrimSpace(t.Status), "pending")
	failed := strings.HasPrefix(raw, "[error]") || (strings.HasPrefix(raw, "[exit ") && !strings.HasPrefix(raw, "[exit 0]"))
	dot := lipgloss.NewStyle().Foreground(good).Render("✓")
	state := lipgloss.NewStyle().Foreground(good).Render("done")
	if queued {
		dot = lipgloss.NewStyle().Foreground(muted).Render("·")
		state = lipgloss.NewStyle().Foreground(muted).Render("queued")
	} else if running {
		dot = lipgloss.NewStyle().Foreground(accent).Render(agentSpinnerFrames[frame%len(agentSpinnerFrames)])
		state = lipgloss.NewStyle().Foreground(accent).Render("running")
	} else if failed {
		dot = lipgloss.NewStyle().Foreground(bad).Render("✕")
		state = lipgloss.NewStyle().Foreground(bad).Render("error")
	}
	line := "  " + dot + " " +
		lipgloss.NewStyle().Foreground(accent).Render(toolIcon(t.Name)) + " " +
		lipgloss.NewStyle().Foreground(text).Bold(true).Render(t.Name) +
		"  " + state
	if args := summarizeToolArgs(t, max(10, width-36)); args != "" {
		line += "  " + lipgloss.NewStyle().Foreground(muted).Render(truncate(args, max(10, width/3)))
	}
	if out := summarizeToolOutput(t, max(10, width-24)); out != "" {
		line += "  " + lipgloss.NewStyle().Foreground(muted).Render("→ "+truncate(out, max(10, width/3)))
	}
	return line
}

func (m *Model) syncToolTrace() {
	if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
		m.chat.Messages[m.curIndex].Tools = append([]api.Tool(nil), m.toolTrace...)
	}
}

func chatAgo(ts float64) string {
	if ts <= 0 {
		return ""
	}
	d := time.Since(time.Unix(int64(ts), 0))
	switch {
	case d < time.Minute:
		return "just now"
	case d < time.Hour:
		return fmt.Sprintf("%dm ago", int(d.Minutes()))
	case d < 24*time.Hour:
		return fmt.Sprintf("%dh ago", int(d.Hours()))
	default:
		return fmt.Sprintf("%dd ago", int(d.Hours()/24))
	}
}

// handleClickAt performs the press action that used to fire on mousedown,
// now on click-release so drags become text selections instead.
func (m *Model) handleClickAt(screenY, x int) tea.Cmd {
	panelX := 2 + m.viewport.Width + 2
	for _, h := range m.sideAgentHits {
		if screenY >= h.Start && screenY <= h.End &&
			x >= panelX+h.Col*16 && x < panelX+(h.Col+1)*16 {
			return m.openAgentCmd(h.ID)
		}
	}
	line := screenY + m.viewport.YOffset
	for _, r := range m.clickRegions {
		if line < r.Start-1 || line > r.End+1 {
			continue
		}
		switch r.Kind {
		case "thinking":
			m.thinkingOpen[r.Index] = !m.thinkingOpen[r.Index]
		case "tool":
			m.toolOpen[r.ID] = !m.toolOpen[r.ID]
		case "agent":
			return m.openAgentCmd(r.ID)
		}
		m.refresh()
		return nil
	}
	return nil
}

// selectionText extracts the plain text under the current mouse selection.
func (m *Model) selectionText() string {
	if len(m.frameLines) == 0 {
		return ""
	}
	sr, sc, er, ec := m.selStartRow, m.selStartCol, m.selEndRow, m.selEndCol
	if sr > er || (sr == er && sc > ec) {
		sr, sc, er, ec = er, ec, sr, sc
	}
	if sr < 0 {
		sr = 0
	}
	if er >= len(m.frameLines) {
		er = len(m.frameLines) - 1
	}
	var parts []string
	for r := sr; r <= er; r++ {
		line := m.frameLines[r]
		w := ansi.StringWidth(line)
		from := 0
		if r == sr {
			from = sc
		}
		to := w
		if r == er {
			to = ec
		}
		if from < 0 {
			from = 0
		}
		if to > w {
			to = w
		}
		if to <= from {
			continue
		}
		parts = append(parts, ansi.Cut(line, from, to))
	}
	return strings.TrimRight(strings.Join(parts, "\n"), " \n")
}

// copySelection copies text to the terminal clipboard via OSC 52 (works over
// SSH and in most modern terminals).
func (m *Model) copySelection(text string) {
	enc := base64.StdEncoding.EncodeToString([]byte(text))
	fmt.Fprintf(os.Stdout, "\x1b]52;c;%s\x07", enc)
	m.pushToast(fmt.Sprintf("copied %d chars", len([]rune(text))), "ok")
}

// applySelectionOverlay reverse-videos the selected row/column range in an
// already-rendered frame (ANSI-aware).
func applySelectionOverlay(frame string, sr, sc, er, ec int) string {
	lines := strings.Split(frame, "\n")
	if sr > er || (sr == er && sc > ec) {
		sr, sc, er, ec = er, ec, sr, sc
	}
	for r := sr; r <= er && r < len(lines); r++ {
		if r < 0 {
			continue
		}
		line := lines[r]
		w := ansi.StringWidth(line)
		from := 0
		if r == sr {
			from = sc
		}
		to := w
		if r == er {
			to = ec
		}
		if from < 0 {
			from = 0
		}
		if to > w {
			to = w
		}
		if to <= from {
			continue
		}
		// Strip styling from the selected span so background/color resets in
		// model/tool blocks can't cancel the reverse-video highlight.
		sel := ansi.Strip(ansi.Cut(line, from, to))
		lines[r] = ansi.Cut(line, 0, from) + "\x1b[7m" + sel + "\x1b[0m" + ansi.Cut(line, to, w)
	}
	return strings.Join(lines, "\n")
}

func (m *Model) renderAssistantText(text string, idx int, streaming bool) string {
	var ab strings.Builder
	head := "◆ Harness"
	if tok := len([]rune(strings.TrimSpace(text))) / 4; tok > 0 {
		head += fmt.Sprintf("  · ~%d tok", tok)
	}
	ab.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(head) + "\n")
	renderBody := func() string {
		r := newMarkdownRenderer(max(20, m.viewport.Width-8))
		if out, err := r.Render(text); err == nil {
			return strings.TrimRight(out, "\n")
		}
		return text
	}
	if streaming {
		// While streaming: show the text plainly (fast, stable, no per-frame
		// re-highlight or reveal truncation). Render highlighted markdown once
		// the turn completes.
		ab.WriteString(text)
	} else {
		ab.WriteString(renderBody())
	}
	boxW := max(30, m.viewport.Width-4)
	box := lipgloss.NewStyle().Padding(1, 1).Width(boxW).
		Render(strings.TrimRight(ab.String(), "\n"))
	return withGuide(paintBlock(box, m.surfaceHex, boxW))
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
			head := "➤ You"
			if tok := len([]rune(msg.Content)) / 4; tok > 0 {
				head += fmt.Sprintf("  · ~%d tok", tok)
			}
			if msg.Ts > 0 {
				head += "  · " + chatAgo(msg.Ts)
			}
			inner := lipgloss.NewStyle().Foreground(accent).Bold(true).Render(head) + "\n" +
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
		if len(msg.Segments) == 0 &&
			(msg.Reasoning != "" || (m.busy && m.curIndex == idx && msg.Content == "")) {
			lineNo := strings.Count(b.String(), "\n")
			tb := m.renderThinkingBlock(idx, msg, m.viewport.Width-4)
			if msg.Reasoning != "" {
				lines := strings.Count(tb, "\n") + 1
				m.clickRegions = append(m.clickRegions, clickRegion{Start: lineNo, End: lineNo + lines - 1, Kind: "thinking", Index: idx})
			}
			b.WriteString(tb + "\n\n")
		}
		revealRemaining := -1
		if len(msg.Segments) > 0 {
			segs := orderedSegments(msg.Segments)
			for si := 0; si < len(segs); {
				seg := segs[si]
				if seg.Type == "reasoning" {
					cm := msg
					cm.Reasoning = seg.Text
					lineNo := strings.Count(b.String(), "\n")
					tb := m.renderThinkingBlock(idx, cm, m.viewport.Width-4)
					lines := strings.Count(tb, "\n") + 1
					m.clickRegions = append(m.clickRegions, clickRegion{Start: lineNo, End: lineNo + lines - 1, Kind: "thinking", Index: idx})
					b.WriteString(tb + "\n\n")
					si++
					continue
				}
				if seg.Type == "tool" {
					start := si
					tools := make([]api.Tool, 0, 4)
					for si < len(segs) && segs[si].Type == "tool" {
						s := segs[si]
						tools = append(tools, api.Tool{
							Name: s.Name, Args: s.Args, Output: s.Output,
							ID: s.ID, Status: s.Status})
						si++
					}
					lineNo := strings.Count(b.String(), "\n")
					key := fmt.Sprintf("%d:g%d", idx, start)
					tb := m.renderToolBlock(key, tools, m.viewport.Width-4)
					lines := strings.Count(tb, "\n") + 1
					m.clickRegions = append(m.clickRegions, clickRegion{Start: lineNo, End: lineNo + lines - 1, Kind: "tool", Index: idx, ID: key})
					b.WriteString(tb + "\n")
					continue
				}
				if strings.TrimSpace(seg.Text) != "" {
					text := seg.Text
					if revealRemaining >= 0 {
						if revealRemaining <= 0 {
							si++
							continue
						}
						if len(text) > revealRemaining {
							text = text[:revealRemaining]
						}
						revealRemaining -= len(text)
					}
					b.WriteString(m.renderAssistantText(text, idx, m.busy && idx == m.curIndex) + "\n\n")
				}
				si++
			}
		} else {
			// Legacy messages without ordered segments still render their text;
			// the flat Tools list is no longer shown (parity with the GUI).
			if msg.Content != "" {
				text := msg.Content
				if revealRemaining >= 0 && len(text) > revealRemaining {
					text = text[:max(0, revealRemaining)]
				}
				if strings.TrimSpace(text) != "" {
					b.WriteString(m.renderAssistantText(text, idx, m.busy && idx == m.curIndex) + "\n\n")
				}
			}
		}
	}
	liveAgents := make([]map[string]any, 0, len(m.agents))
	for _, a := range m.agents {
		if fmt.Sprint(a["parent_chat"]) != m.chat.ID {
			continue
		}
		st := fmt.Sprint(a["status"])
		if st == "running" || st == "queued" || st == "cancelling" {
			liveAgents = append(liveAgents, a)
		}
	}
	if len(liveAgents) > 0 {
		b.WriteString("\n" + lipgloss.NewStyle().Foreground(muted).Bold(true).Render("Sub-agents") + "\n")
		for i, a := range liveAgents {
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
			line := "  " + dot + " " + truncate(name, 26) + "  " + status
			if m.mouseEnabled {
				line += " · click"
			} else {
				line += " · /agents"
			}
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

// uiFrame mirrors the animation tick so free renderers can pulse markers.
var uiFrame int

// checkMark renders a selection state as a circle instead of [ ]/[x]:
// unselected = hollow muted, selected = filled green pulsing.
func checkMark(selected bool) string {
	if !selected {
		return lipgloss.NewStyle().Foreground(muted).Render("○")
	}
	g := "●"
	if uiFrame/4%2 == 0 {
		g = "◉"
	}
	return lipgloss.NewStyle().Foreground(good).Render(g)
}

// providerOfModel maps a model id to its provider picker id: "local",
// "ollama", or "prov:<id>".
func providerOfModel(model string) string {
	if strings.HasPrefix(model, "ollama:") {
		return "ollama"
	}
	if strings.HasPrefix(model, "prov:") {
		rest := strings.TrimPrefix(model, "prov:")
		if i := strings.Index(rest, ":"); i >= 0 {
			rest = rest[:i]
		}
		if rest != "" {
			return "prov:" + rest
		}
	}
	return "local"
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
	// Single-select pickers that carry a current selection (models,
	// collection, decision, terminal, …) get the same green circle radio.
	radio := false
	if !lp.Multi {
		// Model/provider lists always show circles so every provider reads as
		// a radio group even when the active model belongs to another one.
		if lp.Kind == "model-list" || lp.Kind == "model-provider" {
			radio = true
		} else {
			for _, it := range lp.Items {
				if it.Selected {
					radio = true
					break
				}
			}
		}
	}
	for i := start; i < end; i++ {
		it := lp.Items[i]
		mark := "  "
		if i == lp.Cursor {
			mark = "▸ "
		}
		check := " "
		if lp.Multi || radio {
			check = checkMark(it.Selected)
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

// commandCategory groups slash commands for the palette headers.
func commandCategory(name string) string {
	switch name {
	case "new", "session", "delete", "clear", "fork", "archive", "import",
		"export", "search", "stop", "back", "queue":
		return "Sessions"
	case "model", "decision", "provider-catalog", "provider-remove",
		"provider-setup", "provider-add", "provider-models", "agent-model":
		return "Models"
	case "skills", "mcp", "prompts", "tools", "code", "workspace", "index",
		"status", "repo", "diff":
		return "Tools"
	case "terminal", "machine", "image", "attach", "artifacts",
		"artifact-download", "artifact-delete", "memory", "collection":
		return "Addons"
	case "board", "automations", "automation-run", "automation-toggle",
		"automation-delete", "automation-create":
		return "Automation"
	default:
		return "App"
	}
}

// highlightMatch renders s with the query substring emphasized.
func highlightMatch(s, q string, base, hi lipgloss.Style) string {
	if q == "" {
		return base.Render(s)
	}
	idx := strings.Index(strings.ToLower(s), q)
	if idx < 0 {
		return base.Render(s)
	}
	end := idx + len(q)
	if end > len(s) {
		end = len(s)
	}
	return base.Render(s[:idx]) + hi.Render(s[idx:end]) + base.Render(s[end:])
}

func renderCommandPalette(rows []commandSpec, cursor, limit int, query string) string {
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("Commands") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("type to filter · ↑/↓ move · tab complete · enter run · esc clear") + "\n\n")
	if len(rows) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("No matching commands."))
		return b.String()
	}
	q := strings.ToLower(strings.TrimSpace(strings.TrimPrefix(query, "/")))
	baseName := lipgloss.NewStyle().Foreground(accent)
	hiName := lipgloss.NewStyle().Foreground(accent).Bold(true).Underline(true)
	baseDesc := lipgloss.NewStyle().Foreground(muted)
	hiDesc := lipgloss.NewStyle().Foreground(text).Bold(true)
	start, end := windowRange(len(rows), cursor, limit)
	lastCat := ""
	for i := start; i < end; i++ {
		r := rows[i]
		cat := commandCategory(r.Name)
		if cat != lastCat {
			if lastCat != "" {
				b.WriteString("\n")
			}
			b.WriteString(lipgloss.NewStyle().Foreground(muted).Bold(true).Render(strings.ToUpper(cat)) + "\n")
			lastCat = cat
		}
		mark := "  "
		if i == cursor {
			mark = "▸ "
		}
		line := mark + highlightMatch("/"+r.Name, q, baseName, hiName)
		line += "  " + highlightMatch(r.Desc, q, baseDesc, hiDesc)
		if i == cursor {
			line = highlightSelected(line)
		}
		b.WriteString(line + "\n")
	}
	return b.String()
}

// harnessLabel resolves a desktop-harness id to its friendly machine name.
func (m *Model) harnessLabel(id string) string {
	id = strings.TrimSpace(id)
	if id == "" || id == "none" {
		return "Farm"
	}
	for _, h := range m.cfgData.DesktopHarnesses {
		if h.ID == id {
			if strings.TrimSpace(h.Name) != "" {
				return h.Name
			}
			return id
		}
	}
	if id == "farm-native" {
		return "Farm native"
	}
	if id == "sandbox" {
		return "Open Terminal"
	}
	// The farm only reports *connected* companions, so an offline one cannot
	// be resolved to its name. Never show the raw id.
	return "Offline backend"
}

// chatAvailable reports whether a session's saved machine backend can run it.
// Chats with no companion backend use the farm/Open Terminal and are always
// available; a companion backend must be present AND connected.
func (m *Model) chatAvailable(c api.Chat) bool {
	hid := strings.TrimSpace(c.HarnessID)
	if hid == "" || hid == "none" {
		return true
	}
	// A saved machine backend stays openable even while offline: the farm
	// keeps the selection and falls back per-call until the companion returns.
	return true
}

func (m *Model) chatSelectableAt(i int) bool {
	if i < 0 || i >= len(m.chats) {
		return false
	}
	// Delete/export modes may select any session, including offline ones.
	if m.chatPickerDelete || m.chatPickerExport {
		return true
	}
	return m.chatAvailable(m.chats[i])
}

// moveChatCursor moves through every session, including offline ones (which
// can still be highlighted); Enter is what refuses to open them.
func (m *Model) moveChatCursor(dir int) {
	n := len(m.chats)
	if n == 0 {
		m.chatCursor = 0
		return
	}
	m.chatCursor += dir
	if m.chatCursor < 0 {
		m.chatCursor = 0
	}
	if m.chatCursor >= n {
		m.chatCursor = n - 1
	}
}

// searchRows returns sessions whose title matches the search box (all chats
// when the query is empty).
func (m *Model) searchRows() []api.Chat {
	q := strings.ToLower(strings.TrimSpace(m.searchInput.Value()))
	out := make([]api.Chat, 0, len(m.chats))
	for _, c := range m.chats {
		if q == "" || strings.Contains(strings.ToLower(c.Title), q) {
			out = append(out, c)
		}
	}
	return out
}

func (m *Model) moveSearchCursor(dir int) {
	rows := m.searchRows()
	n := len(rows)
	if n == 0 {
		m.searchCursor = 0
		return
	}
	m.searchCursor += dir
	if m.searchCursor < 0 {
		m.searchCursor = 0
	}
	if m.searchCursor >= n {
		m.searchCursor = n - 1
	}
}

func (m *Model) openChatSearch(initial string) tea.Cmd {
	m.searchPicker = true
	m.searchInput = newFormInput("Search session titles…")
	m.searchInput.Prompt = "⌕ "
	m.searchInput.PromptStyle = lipgloss.NewStyle().Foreground(accent).Bold(true)
	m.searchInput.SetValue(initial)
	m.searchInput.CursorEnd()
	m.searchInput.Focus()
	m.searchCursor = 0
	rows := m.searchRows()
	if len(rows) > 0 && !m.chatAvailable(rows[0]) {
		for i := range rows {
			if m.chatAvailable(rows[i]) {
				m.searchCursor = i
				break
			}
		}
	}
	m.refresh()
	return textinput.Blink
}

func (m *Model) renderChatSearch(limit int) string {
	var b strings.Builder
	rows := m.searchRows()
	count := fmt.Sprintf("%d result", len(rows))
	if len(rows) != 1 {
		count += "s"
	}
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render("Search sessions") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("type to filter · ↑/↓ choose · enter open · esc close") +
		"  " + lipgloss.NewStyle().Foreground(muted).Render("("+count+")") + "\n\n")

	// Styled search field: rounded accent border, glyph prompt, padded.
	barW := min(88, max(40, m.width-24))
	in := m.searchInput
	in.Width = max(16, barW-6)
	searchBar := lipgloss.NewStyle().
		Border(lipgloss.RoundedBorder()).
		BorderForeground(accent).
		Padding(0, 1).
		Width(barW).
		Render(in.View())
	b.WriteString(searchBar + "\n\n")

	if len(rows) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("No matching sessions."))
		return b.String()
	}
	start, end := windowRange(len(rows), m.searchCursor, limit)
	for i := start; i < end; i++ {
		c := rows[i]
		backend := truncate(m.harnessLabel(c.HarnessID), 28)
		mark := "  "
		if i == m.searchCursor {
			mark = "▸ "
		}
		tag := ""
		if c.ID == m.chat.ID {
			tag = lipgloss.NewStyle().Foreground(good).Render("  current")
		}
		var line string
		if !m.chatAvailable(c) {
			line = mark + lipgloss.NewStyle().Foreground(muted).Render(truncate(c.Title, 52)) +
				tag + "  " + lipgloss.NewStyle().Foreground(bad).Render("· "+backend)
		} else {
			line = mark + truncate(c.Title, 52) + tag + "  " +
				lipgloss.NewStyle().Foreground(muted).Render("· "+backend)
		}
		if i == m.searchCursor {
			line = highlightSelected(line)
		}
		b.WriteString(line + "\n")
	}
	return b.String()
}

func (m *Model) renderChatPicker(chats []api.Chat, current string, cursor, limit int) string {
	var b strings.Builder
	title, hint := "Sessions", "↑/↓ choose · enter open · esc close"
	if m.chatPickerDelete {
		title, hint = "Delete session", "↑/↓ choose · enter delete · esc close"
	} else if m.chatPickerExport {
		title, hint = "Export session", "↑/↓ choose · enter export · esc close"
	}
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(title) + "  " +
		lipgloss.NewStyle().Foreground(muted).Render(hint) + "\n\n")
	if len(chats) == 0 {
		b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("No chats yet. Use /new to start one."))
		return b.String()
	}
	start, end := windowRange(len(chats), cursor, limit)
	for i := start; i < end; i++ {
		c := chats[i]
		// Machine backend on the same row as the name so it is part of the
		// highlight; show the friendly backend, never the raw id/workspace.
		backend := truncate(m.harnessLabel(c.HarnessID), 28)
		mark := "  "
		if i == cursor {
			mark = "▸ "
		}
		tag := ""
		if c.ID == current {
			tag = lipgloss.NewStyle().Foreground(good).Render("  current")
		}
		var line string
		if !m.chatPickerDelete && !m.chatPickerExport && !m.chatAvailable(c) {
			// Offline backend: greyed-out title + red backend label. Still
			// navigable/highlightable, but Enter refuses to open it.
			line = mark + lipgloss.NewStyle().Foreground(muted).Render(truncate(c.Title, 52)) +
				tag + "  " + lipgloss.NewStyle().Foreground(bad).Render("· "+backend)
		} else {
			line = mark + truncate(c.Title, 52) + tag + "  " +
				lipgloss.NewStyle().Foreground(muted).Render("· "+backend)
		}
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
		line := mark + checkMark(id == current) + " " + id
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
			line = highlightSelected(line)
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
	head := "  " + status + " " + lipgloss.NewStyle().Foreground(accent).Render(toolIcon(t.Name)) + " " +
		lipgloss.NewStyle().Foreground(accent).Bold(true).Render(t.Name)
	args := summarizeToolArgs(t, width-8)
	out := summarizeToolOutput(t, width-8)
	if args != "" {
		head += "  " + lipgloss.NewStyle().Foreground(muted).Render(args)
	}
	if out != "" {
		head += "\n    " + lipgloss.NewStyle().Foreground(text).Render(out)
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
	b.WriteString(lipgloss.NewStyle().Foreground(text).Render(it.Question) + "\n\n")
	sel := q.Selected[q.Page]
	for i, o := range it.Options {
		mark := "  "
		if i == q.Cursor {
			mark = "▸ "
		}
		check := " "
		if it.Multi {
			check = checkMark(sel[o])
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
			if e := err.Error(); strings.Contains(e, "expired or unknown") || strings.Contains(e, "already answered") {
				return noticeMsg{"that question was already answered"}
			}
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
	// Keep category headers from repeating (e.g. ADDONS twice): the palette
	// renders a header whenever the category changes, so group commands by
	// category before rendering.
	order := map[string]int{"Sessions": 0, "Models": 1, "Tools": 2,
		"Addons": 3, "Automation": 4, "App": 5}
	sort.SliceStable(out, func(i, j int) bool {
		ci, cj := order[commandCategory(out[i].Name)], order[commandCategory(out[j].Name)]
		return ci < cj
	})
	return out
}

func (m *Model) filteredCommands() []commandSpec {
	q := strings.ToLower(strings.TrimPrefix(m.input.Value(), "/"))
	all := m.allCommands()
	if q == "" {
		return all
	}
	// Rank matches so the command the user is typing always wins:
	// name prefix first, then name substring, then description only.
	// Without this, "/mod" matched "stop" via its "model response"
	// description and Tab completed the wrong command.
	var prefix, substr, desc []commandSpec
	for _, c := range all {
		name := strings.ToLower(c.Name)
		switch {
		case strings.HasPrefix(name, q):
			prefix = append(prefix, c)
		case strings.Contains(name, q):
			substr = append(substr, c)
		case strings.Contains(strings.ToLower(c.Desc), q):
			desc = append(desc, c)
		}
	}
	out := make([]commandSpec, 0, len(prefix)+len(substr)+len(desc))
	out = append(out, prefix...)
	out = append(out, substr...)
	out = append(out, desc...)
	return out
}

func (m *Model) completeCommand() (string, bool) {
	q := strings.ToLower(strings.TrimPrefix(m.input.Value(), "/"))
	if q == "" {
		return "", false
	}
	var matches []string
	seen := map[string]bool{}
	for _, c := range m.allCommands() {
		name := strings.ToLower(c.Name)
		if seen[name] || !strings.HasPrefix(name, q) {
			continue
		}
		seen[name] = true
		matches = append(matches, c.Name)
	}
	if len(matches) == 1 {
		return matches[0], true
	}
	// Multiple prefix matches: mirror bash and do nothing. An exact name is
	// still unambiguous even when it is also a prefix of longer commands.
	for _, n := range matches {
		if strings.EqualFold(n, q) {
			return n, true
		}
	}
	return "", false
}

// resetIdentityState drops every piece of per-identity in-memory state. The
// Harness is user-gated: history, drafts, attachments, tool traces, and the
// cached config belong to the signed-in access key and must not remain
// visible after the effective identity changes.
func (m *Model) resetIdentityState() {
	m.input.Reset()
	m.inputHistory = nil
	m.historyIdx = 0
	m.historyDraft = ""
	m.chats = nil
	m.chat = api.Chat{}
	m.chatPicker = false
	m.chatPickerDelete = false
	m.chatPickerExport = false
	m.searchPicker = false
	m.searchInput = textinput.Model{}
	m.searchCursor = 0
	m.toolTrace = nil
	m.curIndex = 0
	m.queue = nil
	m.pendingImages = nil
	m.pendingImageNames = nil
	m.pendingDocs = nil
	m.thinkingOpen = nil
	m.toolOpen = nil
	m.toolSeen = nil
	m.cfgData = api.Config{}
	m.settings = api.Settings{}
	m.settingsEdit = nil
	m.toasts = nil
	m.exportLink = ""
	m.exportPath = ""
	m.modelFlash = time.Time{}
	m.notice = ""
	m.err = ""
	m.status = ""
	m.started = false
	m.cfgLoaded = false
}

// pushToast adds a short-lived one-line notice to the toast stack.
func (m *Model) pushToast(text, kind string) {
	text = strings.TrimSpace(text)
	if text == "" {
		return
	}
	m.toasts = append(m.toasts, toastItem{text: text, kind: kind, ts: time.Now()})
	if len(m.toasts) > 3 {
		m.toasts = m.toasts[len(m.toasts)-3:]
	}
}

// flash shows transient feedback: a short single-line message becomes a toast,
// while long/multi-line output stays in the status line where it can be read.
func (m *Model) flash(text, kind string) {
	t := strings.TrimSpace(text)
	if t == "" {
		return
	}
	m.exportLink = ""
	if strings.Contains(t, "\n") || len([]rune(t)) > 80 {
		m.notice = t
		return
	}
	m.notice = ""
	m.pushToast(t, kind)
}

func (m *Model) pushHistory(text string) {
	if text == "" {
		return
	}
	if n := len(m.inputHistory); n == 0 || m.inputHistory[n-1] != text {
		m.inputHistory = append(m.inputHistory, text)
		if len(m.inputHistory) > 200 {
			m.inputHistory = m.inputHistory[len(m.inputHistory)-200:]
		}
	}
	m.historyIdx = len(m.inputHistory)
	m.historyDraft = ""
}

func (m *Model) recallHistory(up bool) bool {
	// Defer to the textarea for multi-line drafts so line navigation still
	// works; history recall is shell-style for single-line input.
	if strings.Contains(m.input.Value(), "\n") {
		return false
	}
	if up {
		if len(m.inputHistory) == 0 {
			return false
		}
		if m.historyIdx >= len(m.inputHistory) {
			m.historyDraft = m.input.Value()
			m.historyIdx = len(m.inputHistory)
		}
		if m.historyIdx > 0 {
			m.historyIdx--
		}
		m.input.SetValue(m.inputHistory[m.historyIdx])
		m.input.CursorEnd()
		m.layout()
		return true
	}
	if m.historyIdx >= len(m.inputHistory) {
		return true
	}
	m.historyIdx++
	if m.historyIdx >= len(m.inputHistory) {
		m.input.SetValue(m.historyDraft)
	} else {
		m.input.SetValue(m.inputHistory[m.historyIdx])
	}
	m.input.CursorEnd()
	m.layout()
	return true
}

// openQueuePicker lists queued messages; Enter removes the highlighted one.
// Reachable with Ctrl+Q and /queue, and it works while a response streams
// because list pickers capture keys before the stream's Esc handler.
func (m *Model) openQueuePicker() tea.Cmd {
	if len(m.queue) == 0 {
		return m.noticeCmd("queue is empty")
	}
	lp := &listPicker{Kind: "queue", Title: "Queued messages — enter removes · esc cancel"}
	for i, q := range m.queue {
		lp.Items = append(lp.Items, pickerItem{
			ID:    strconv.Itoa(i),
			Label: fmt.Sprintf("%d. %s", i+1, truncate(q, 70)),
			Desc:  "enter removes",
		})
	}
	m.listPicker = lp
	m.refresh()
	return nil
}

type steerAcceptedMsg struct{ text string }

// steerCmd offers a message queued during a reply to the running turn. The
// server folds it in at the next tool step (user_injected) or declines, and
// then it sends after the reply as before.
func (m *Model) steerCmd(text string) tea.Cmd {
	chatID := m.chat.ID
	if chatID == "" || strings.TrimSpace(text) == "" {
		return nil
	}
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		var r struct {
			Accepted bool `json:"accepted"`
		}
		if err := client.Post(ctx, "/api/assistant/steer",
			map[string]any{"chat_id": chatID, "text": text}, &r); err != nil || !r.Accepted {
			return nil
		}
		return steerAcceptedMsg{text: text}
	}
}

// applyInjected handles user_injected: the running turn took a queued
// message. Drop it from the queue and show it before the reply in progress.
func (m *Model) applyInjected(text string) {
	text = strings.TrimSpace(text)
	if text == "" {
		return
	}
	for i, q := range m.queue {
		if strings.TrimSpace(q) == text {
			m.queue = append(m.queue[:i], m.queue[i+1:]...)
			break
		}
	}
	msg := api.Message{Role: "user", Content: text}
	if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
		m.chat.Messages = append(m.chat.Messages[:m.curIndex],
			append([]api.Message{msg}, m.chat.Messages[m.curIndex:]...)...)
		m.curIndex++
	} else {
		m.chat.Messages = append(m.chat.Messages, msg)
	}
	m.notice = "queued message joined the reply"
}

// queueHint is the help line under the queue: while idle (after a stop)
// Enter on an empty prompt sends the next queued message.
func queueHint(busy bool) string {
	if busy {
		return "  sends after this reply · ctrl+q pick · /queue clear"
	}
	return "  enter sends next · esc remove last · ctrl+q pick · /queue clear"
}

// removeLastQueued pops the newest queued message (Esc when idle).
func (m *Model) removeLastQueued() {
	if len(m.queue) == 0 {
		return
	}
	removed := m.queue[len(m.queue)-1]
	m.queue = m.queue[:len(m.queue)-1]
	// Return the queued prompt to the input instead of dropping it, so
	// Esc never loses what the user typed.
	if cur := m.input.Value(); strings.TrimSpace(cur) == "" {
		m.input.SetValue(removed)
	} else {
		m.input.SetValue(removed + "\n" + cur)
	}
	m.input.CursorEnd()
	m.notice = "queued message returned to input"
	m.refresh()
}

func (m *Model) openListPicker(kind string) tea.Cmd {
	m.listPicker = buildListPicker(kind, m.cfgData, m.settings)
	m.refresh()
	return m.animCmd()
}

func _orDash(v string) string {
	if strings.TrimSpace(v) == "" {
		return "(none)"
	}
	return v
}

func _onOff(v bool) string {
	if v {
		return "on"
	}
	return "off"
}

// buildSettingsPicker is the highlightable Harness settings menu. Each row
// opens a themed editor; editing returns here so you can change many settings.
func dreamIntervalLabel(h float64) string {
	if h <= 0 {
		return "24 h (default)"
	}
	return fmt.Sprintf("%.0f h", h)
}

func (m *Model) dreamResetCmd() tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
		defer cancel()
		var out struct {
			Ok               bool   `json:"ok"`
			Error            string `json:"error"`
			ResetMemories    int    `json:"reset_memories"`
			SnapshotsRemoved int    `json:"snapshots_removed"`
		}
		if err := client.Post(ctx, "/api/assistant/memory/dream/reset",
			map[string]any{"snapshots": true}, &out); err != nil {
			return errMsg{err}
		}
		if out.Ok {
			return noticeMsg{fmt.Sprintf("dream reset: %d memorie(s), %d snapshot(s)",
				out.ResetMemories, out.SnapshotsRemoved)}
		}
		return noticeMsg{"dream reset failed: " + out.Error}
	}
}

func (m *Model) dreamNowCmd() tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 24*time.Hour)
		defer cancel()
		var out struct {
			Ok        bool   `json:"ok"`
			Skipped   string `json:"skipped"`
			Error     string `json:"error"`
			Insights  int    `json:"insights"`
			Questions int    `json:"questions"`
			Written   int    `json:"written"`
			IndexPath string `json:"index_path"`
		}
		if err := client.Post(ctx, "/api/assistant/memory/dream",
			map[string]any{"force": true}, &out); err != nil {
			return errMsg{err}
		}
		if out.Ok {
			return noticeMsg{fmt.Sprintf(
				"dream: %d insight(s), %d question(s), %d written",
				out.Insights, out.Questions, out.Written)}
		}
		if out.Error != "" {
			return noticeMsg{"dream error: " + out.Error}
		}
		return noticeMsg{"dream skipped: " + out.Skipped}
	}
}

func (m *Model) buildSettingsPicker() *listPicker {
	s := m.settings
	lp := &listPicker{Kind: "settings", Title: "Harness settings", Multi: false}
	add := func(id, label, val string) {
		lp.Items = append(lp.Items, pickerItem{ID: id, Label: label, Desc: truncate(val, 54)})
	}
	add("chat", "Chat model", _orDash(s.ChatModel))
	add("vision", "Vision model", _orDash(s.VisionModel))
	add("audio", "Audio model", _orDash(s.AudioModel))
	add("embedding", "Embedding model", _orDash(s.EmbeddingModel))
	add("decision", "Decision model", _orDash(s.DecisionModel))
	add("collection", "Memory collection", _orDash(s.Collection))
	add("auto_dream", "Auto-dream memory", _onOff(s.AutoDreamEnabled))
	add("dream_model", "Dream model", _orDash(s.DreamModel))
	add("dream_interval", "Dream interval", dreamIntervalLabel(s.DreamIntervalHours))
	add("continue_mode", "Continue mode", _onOff(s.ContinueMode))
	add("continue_order", "Continue order", _orDash(strings.Join(s.ContinueOrder, ", ")))
	add("parallel_tools", "Parallel tool calls", _orDash(s.ParallelTools))
	add("prompt_cache", "Prompt caching", _orDash(s.PromptCache))
	add("thinking", "Thinking (all models)", func() string {
		if l := normThinking(s.ThinkingLevel); l != "" {
			return l
		}
		return "default"
	}())
	add("strict_tools", "Strict tool JSON", _onOff(s.StrictTools))
	add("auto_reindex", "Auto-reindex workspace", _onOff(s.AutoReindex))
	add("assistant_name", "Assistant name", _orDash(s.AssistantName))
	add("system_prompt", "System prompt (custom)", func() string {
		if strings.TrimSpace(s.SystemPrompt) == "" {
			return "default (built-in)"
		}
		return truncate(s.SystemPrompt, 60)
	}())
	add("compact", "Context compact %", fmt.Sprintf("%d%%", s.ContextCompactPct))
	add("agent_profile", "Agent profile", _orDash(s.AgentProfile))
	add("terminal", "Terminal tool", _onOff(s.Terminal))
	add("machine", "Terminal machine", m.currentMachineLabel())
	add("skills", "Skills", fmt.Sprintf("%d selected", len(s.Skills)))
	add("mcp", "MCP servers", fmt.Sprintf("%d selected", len(s.MCPServers)))
	add("prompts", "Prompt commands", fmt.Sprintf("%d selected", len(s.Prompts)))
	add("bypass", "Bypass permissions", _onOff(s.BypassPermissions))
	add("done", "Done", "close settings")
	return lp
}

func (m *Model) openVisionPickerCmd() tea.Cmd {
	return func() tea.Msg {
		items := _optionItems(m.cfgData.Vision, m.settings.VisionModel, true)
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var hb struct {
			Definitions []struct {
				ID        string `json:"id"`
				Label     string `json:"label"`
				Available bool   `json:"available"`
				Models    []struct {
					Value string `json:"value"`
					Name  string `json:"name"`
				} `json:"models"`
			} `json:"definitions"`
		}
		if err := m.client.Get(ctx, "/api/assistant/harness-backends", &hb); err == nil {
			for _, d := range hb.Definitions {
				if !d.Available || d.ID == "" {
					continue
				}
				base := d.Label
				if base == "" {
					base = d.ID
				}
				bare := "harness:" + d.ID
				items = append(items, pickerItem{ID: bare,
					Label: base + " · Auto", Desc: "vision",
					Selected: m.settings.VisionModel == bare})
				for _, mv := range d.Models {
					id := bare + ":" + mv.Value
					name := mv.Name
					if name == "" {
						name = mv.Value
					}
					items = append(items, pickerItem{ID: id,
						Label: base + " · " + name, Desc: "vision",
						Selected: m.settings.VisionModel == id})
				}
			}
		}
		lp := &listPicker{Kind: "settings-value", Meta: "vision",
			Title: "Vision model", Multi: false, Items: items}
		return listPickerMsg{lp: lp}
	}
}

func (m *Model) openSettingsPicker() tea.Cmd {
	m.listPicker = m.buildSettingsPicker()
	m.refresh()
	return nil
}

func _optionItems(options []string, current string, addNone bool) []pickerItem {
	var items []pickerItem
	if addNone {
		items = append(items, pickerItem{ID: "", Label: "(none)", Selected: current == ""})
	}
	for _, x := range options {
		items = append(items, pickerItem{ID: x, Label: x, Selected: x == current})
	}
	return items
}

func (m *Model) continueModelItems() []pickerItem {
	var items []pickerItem
	for _, id := range m.cfgData.Chat {
		items = append(items, pickerItem{ID: id, Label: id})
	}
	return items
}

func (m *Model) continueOrderModelPicker(kind, title, meta string) *listPicker {
	return &listPicker{Kind: kind, Title: title, Meta: meta, Multi: false,
		Items: m.continueModelItems()}
}

func (m *Model) continueOrderPicker() *listPicker {
	items := []pickerItem{}
	for i, v := range m.settings.ContinueOrder {
		items = append(items, pickerItem{ID: fmt.Sprintf("item:%d", i),
			Label: fmt.Sprintf("%d. %s", i+1, v)})
	}
	items = append(items, pickerItem{ID: "add", Label: "＋ Add model…"})
	return &listPicker{Kind: "continue-order", Title: "Continue order",
		Multi: false, Items: items}
}

func (m *Model) openSettingsValue(meta, title string, multi bool, items []pickerItem) tea.Cmd {
	lp := &listPicker{Kind: "settings-value", Meta: meta, Title: title, Multi: multi, Items: items}
	for i, it := range lp.Items {
		if it.Selected {
			lp.Cursor = i
			break
		}
	}
	m.listPicker = lp
	m.refresh()
	return m.animCmd()
}

func (m *Model) openSettingsEdit(field, title, value string) tea.Cmd {
	in := newFormInput(title)
	in.SetValue(value)
	in.CursorEnd()
	in.Focus()
	m.settingsEdit = &settingsEdit{Field: field, Title: title, Input: in}
	m.refresh()
	return textinput.Blink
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
	case "continue-order":
		if len(ids) == 0 {
			return nil
		}
		ch := ids[0]
		if ch == "add" {
			lp2 := m.continueOrderModelPicker("continue-order-add",
				"Add continue model", "")
			return func() tea.Msg { return listPickerMsg{lp: lp2} }
		}
		if strings.HasPrefix(ch, "item:") {
			idx := strings.TrimPrefix(ch, "item:")
			lp2 := &listPicker{Kind: "continue-order-edit", Meta: idx,
				Title: "Edit entry", Multi: false,
				Items: []pickerItem{
					{ID: "up", Label: "Move up"},
					{ID: "down", Label: "Move down"},
					{ID: "replace", Label: "Replace model…"},
					{ID: "remove", Label: "Remove"},
				}}
			return func() tea.Msg { return listPickerMsg{lp: lp2} }
		}
		return nil
	case "continue-order-edit":
		if len(ids) == 0 {
			return nil
		}
		idx, _ := strconv.Atoi(lp.Meta)
		order := m.settings.ContinueOrder
		if idx < 0 || idx >= len(order) {
			return nil
		}
		switch ids[0] {
		case "up":
			if idx > 0 {
				order[idx-1], order[idx] = order[idx], order[idx-1]
			}
		case "down":
			if idx+1 < len(order) {
				order[idx+1], order[idx] = order[idx], order[idx+1]
			}
		case "remove":
			order = append(order[:idx], order[idx+1:]...)
		case "replace":
			lp2 := m.continueOrderModelPicker("continue-order-set",
				"Replace model", lp.Meta)
			return func() tea.Msg { return listPickerMsg{lp: lp2} }
		}
		m.settings.ContinueOrder = order
		m.listPicker = m.continueOrderPicker()
		return m.saveSettingsCmd("continue order updated")
	case "continue-order-add":
		if len(ids) > 0 && ids[0] != "" {
			m.settings.ContinueOrder = append(m.settings.ContinueOrder, ids[0])
		}
		m.listPicker = m.continueOrderPicker()
		return m.saveSettingsCmd("continue order updated")
	case "continue-order-set":
		idx, _ := strconv.Atoi(lp.Meta)
		if len(ids) > 0 && idx >= 0 && idx < len(m.settings.ContinueOrder) {
			m.settings.ContinueOrder[idx] = ids[0]
		}
		m.listPicker = m.continueOrderPicker()
		return m.saveSettingsCmd("continue order updated")
	case "boards", "boards-empty":
		if len(ids) == 0 {
			return nil
		}
		choice := ids[0]
		if choice == "new" {
			return m.openSettingsEdit("board_new", "New board name", "")
		}
		if choice == "delete" {
			return m.openBoardDeletePickerCmd()
		}
		if strings.HasPrefix(choice, "view:") {
			return m.boardSelectCmd(strings.TrimPrefix(choice, "view:"))
		}
		return nil
	case "boards-delete":
		if len(ids) > 0 && ids[0] != "" {
			return m.boardDeleteCmd(ids[0])
		}
		return nil
	case "board-card":
		if m.board == nil || len(ids) == 0 {
			return nil
		}
		id := lp.Meta
		switch ids[0] {
		case "Comments":
			return m.boardCommentsPickerCmd(id)
		case "Attachments":
			return m.boardAttachmentsPickerCmd(id)
		case "Add comment":
			return m.openSettingsEdit("board_comment:"+id, "Add comment", "")
		case "Upload attachment":
			return m.openFilePicker("board-attachment:" + id)
		case "Workspace":
			cur := ""
			if c, ok := m.board.index.byID[id]; ok {
				cur = c.WorkspaceType
				if c.WorkspacePath != "" {
					cur += " " + c.WorkspacePath
				}
			}
			return m.openSettingsEdit("board_workspace:"+id,
				"Workspace (scratch|dir|worktree [path])", cur)
		case "Assign model":
			lp2 := &listPicker{Kind: "board-model", Title: "Assign card model",
				Meta: id, Multi: false}
			for _, mm := range m.board.models {
				lp2.Items = append(lp2.Items, pickerItem{
					ID: mm.Key(), Label: mm.Key(),
					Desc: fmt.Sprintf("spare %d/%d", mm.Spare, mm.Capacity)})
			}
			return func() tea.Msg { return listPickerMsg{lp: lp2} }
		case "Move status":
			lp2 := &listPicker{Kind: "board-status", Title: "Move card to",
				Meta: id, Multi: false}
			for _, st := range boardStatuses {
				lp2.Items = append(lp2.Items, pickerItem{ID: st, Label: st})
			}
			return func() tea.Msg { return listPickerMsg{lp: lp2} }
		case "Dispatch":
			return m.boardActCmd("dispatch", id, "", "")
		case "Retry":
			return m.boardActCmd("retry", id, "", "")
		case "Split":
			return m.boardActCmd("decompose", id, "", "")
		case "Land":
			return m.boardActCmd("land", id, "", "")
		case "Delete":
			return m.boardActCmd("delete", id, "", "")
		case "Switch board":
			return m.openBoardPickerCmd()
		case "Activity":
			m.board.showActivity = true
			m.board.showComments = false
			m.board.showAttachments = false
			return nil
		case "Toggle auto-dispatch":
			m.board.auto = !m.board.auto
			return m.boardSettingsCmd(map[string]any{"auto_dispatch": m.board.auto})
		}
		return nil
	case "board-model":
		if m.board != nil && len(ids) > 0 {
			return m.boardActCmd("model", lp.Meta, ids[0], "")
		}
		return nil
	case "board-status":
		if m.board != nil && len(ids) > 0 {
			return m.boardActCmd("status", lp.Meta, "", ids[0])
		}
		return nil
	case "board-comments", "board-attachments":
		return nil
	case "settings":
		if len(ids) == 0 {
			return nil
		}
		switch ids[0] {
		case "chat":
			return m.openSettingsValue("chat", "Chat model", false, _optionItems(m.cfgData.Chat, m.settings.ChatModel, false))
		case "vision":
			return m.openVisionPickerCmd()
		case "audio":
			return m.openSettingsValue("audio", "Audio model", false, _optionItems(m.cfgData.Audio, m.settings.AudioModel, true))
		case "embedding":
			return m.openSettingsValue("embedding", "Embedding model", false, _optionItems(m.cfgData.Embedding, m.settings.EmbeddingModel, true))
		case "decision":
			return m.openSettingsValue("decision", "Decision model", false, _optionItems(m.cfgData.Decision, m.settings.DecisionModel, true))
		case "collection":
			return m.openSettingsValue("collection", "Memory collection", false, _optionItems(m.cfgData.Collections, m.settings.Collection, true))
		case "memory_graph":
			m.settings.MemoryGraph = !m.settings.MemoryGraph
			m.listPicker = m.buildSettingsPicker()
			return m.saveSettingsCmd("temporal graph recall " + _onOff(m.settings.MemoryGraph))
		case "memory_rerank":
			m.settings.MemoryRerank = !m.settings.MemoryRerank
			m.listPicker = m.buildSettingsPicker()
			return m.saveSettingsCmd("rerank recall " + _onOff(m.settings.MemoryRerank))
		case "extract_model":
			items := []pickerItem{{ID: "", Label: "(Same as chat)",
				Desc: "inherit the chat model", Selected: m.settings.ExtractModel == ""}}
			for _, id := range m.cfgData.Chat {
				if strings.HasPrefix(id, "harness:") {
					continue
				}
				items = append(items, pickerItem{ID: id, Label: id,
					Selected: m.settings.ExtractModel == id})
			}
			return m.openSettingsValue("extract_model", "Extraction model", false, items)
		case "auto_dream":
			m.settings.AutoDreamEnabled = !m.settings.AutoDreamEnabled
			m.listPicker = m.buildSettingsPicker()
			return m.saveSettingsCmd("settings updated")
		case "dream_model":
			items := []pickerItem{{ID: "",
				Label:    "(default: extraction/chat model)",
				Selected: m.settings.DreamModel == ""}}
			for _, id := range m.cfgData.Chat {
				if strings.HasPrefix(id, "harness:") {
					continue
				}
				items = append(items, pickerItem{ID: id, Label: id,
					Selected: m.settings.DreamModel == id})
			}
			return m.openSettingsValue("dream_model", "Dream model", false, items)
		case "thinking":
			cur := normThinking(m.settings.ThinkingLevel)
			if cur == "" {
				cur = "default"
			}
			return m.openSettingsValue("thinking", "Thinking for all models (per-model: /think)", false, m.thinkingItems(cur))
		case "prompt_cache":
			items := []pickerItem{
				{ID: "auto", Label: "Auto (local + OpenAI)", Selected: m.settings.PromptCache == "" || m.settings.PromptCache == "auto"},
				{ID: "on", Label: "Always where supported", Selected: m.settings.PromptCache == "on"},
				{ID: "off", Label: "Off", Selected: m.settings.PromptCache == "off"},
			}
			return m.openSettingsValue("prompt_cache", "Prompt caching", false, items)
		case "auto_reindex":
			m.settings.AutoReindex = !m.settings.AutoReindex
			m.listPicker = m.buildSettingsPicker()
			return m.saveSettingsCmd("auto-reindex " + _onOff(m.settings.AutoReindex))
		case "strict_tools":
			m.settings.StrictTools = !m.settings.StrictTools
			m.listPicker = m.buildSettingsPicker()
			return m.saveSettingsCmd("strict tool JSON " + _onOff(m.settings.StrictTools))
		case "parallel_tools":
			items := []pickerItem{
				{ID: "auto", Label: "Auto (cloud & providers)",
					Desc:     "Parallel only for provider/cloud models",
					Selected: m.settings.ParallelTools == "" || m.settings.ParallelTools == "auto"},
				{ID: "on", Label: "Always",
					Selected: m.settings.ParallelTools == "on"},
				{ID: "off", Label: "Never (sequential)",
					Selected: m.settings.ParallelTools == "off"},
			}
			return m.openSettingsValue("parallel_tools", "Parallel tool calls", false, items)
		case "continue_mode":
			m.settings.ContinueMode = !m.settings.ContinueMode
			m.listPicker = m.buildSettingsPicker()
			return m.saveSettingsCmd("continue mode " + _onOff(m.settings.ContinueMode))
		case "continue_order":
			m.listPicker = m.continueOrderPicker()
			m.refresh()
			return m.animCmd()
		case "dream_interval":
			return m.openSettingsEdit("dream_interval",
				"Dream interval (hours, 1-168)",
				fmt.Sprintf("%.0f", m.settings.DreamIntervalHours))
		case "skills":
			var items []pickerItem
			sel := map[string]bool{}
			for _, x := range m.settings.Skills {
				sel[x] = true
			}
			for _, x := range m.cfgData.Skills {
				items = append(items, pickerItem{ID: x.Slug, Label: x.Slug, Desc: x.Description, Selected: sel[x.Slug]})
			}
			return m.openSettingsValue("skills", "Skills", true, items)
		case "mcp":
			var items []pickerItem
			sel := map[string]bool{}
			for _, x := range m.settings.MCPServers {
				sel[x] = true
			}
			for _, x := range m.cfgData.MCP {
				items = append(items, pickerItem{ID: x.Namespace, Label: x.Namespace, Desc: x.Status, Selected: sel[x.Namespace]})
			}
			return m.openSettingsValue("mcp", "MCP servers", true, items)
		case "prompts":
			var items []pickerItem
			sel := map[string]bool{}
			for _, x := range m.settings.Prompts {
				sel[x] = true
			}
			for _, x := range m.cfgData.Prompts {
				items = append(items, pickerItem{ID: x.Slug, Label: x.Slug, Desc: x.Description, Selected: sel[x.Slug]})
			}
			return m.openSettingsValue("prompts", "Prompt commands", true, items)
		case "terminal":
			m.settings.Terminal = !m.settings.Terminal
			m.listPicker = m.buildSettingsPicker()
			return m.saveSettingsCmd("settings updated")
		case "bypass":
			m.settings.BypassPermissions = !m.settings.BypassPermissions
			m.listPicker = m.buildSettingsPicker()
			return m.saveSettingsCmd("settings updated")
		case "machine":
			return m.openMachinePicker()
		case "assistant_name":
			return m.openSettingsEdit("assistant_name", "Assistant name", m.settings.AssistantName)
		case "system_prompt":
			return m.openSettingsEdit("system_prompt", "System prompt", m.settings.SystemPrompt)
		case "compact":
			return m.openSettingsEdit("compact", "Context compact % (50-100)", fmt.Sprint(m.settings.ContextCompactPct))
		case "agent_profile":
			return m.openSettingsEdit("agent_profile", "Agent profile", m.settings.AgentProfile)
		case "done":
			return nil
		}
		return nil
	case "settings-value":
		first := ""
		if len(ids) > 0 {
			first = ids[0]
		}
		switch lp.Meta {
		case "chat":
			if first != m.settings.ChatModel {
				m.modelFlash = time.Now()
			}
			m.settings.ChatModel = first
			if strings.HasPrefix(first, "harness:") {
				rest := strings.TrimPrefix(first, "harness:")
				parts := strings.SplitN(rest, ":", 2)
				m.backend = parts[0]
				if len(parts) > 1 {
					m.harnessModel = parts[1]
				}
				m.settings.HarnessBackend = m.backend
				m.settings.HarnessModel = m.harnessModel
			} else {
				m.backend = ""
				m.harnessModel = ""
				m.settings.HarnessBackend = ""
				m.settings.HarnessModel = ""
			}
		case "vision":
			m.settings.VisionModel = first
		case "audio":
			m.settings.AudioModel = first
		case "embedding":
			m.settings.EmbeddingModel = first
		case "decision":
			m.settings.DecisionModel = first
		case "collection":
			m.settings.Collection = first
		case "extract_model":
			m.settings.ExtractModel = first
		case "prompt_cache":
			m.settings.PromptCache = first
		case "thinking":
			m.settings.ThinkingLevel = first
		case "thinking-model":
			if first == "" {
				return nil
			}
			return m.setModelThinking(m.thinkingKey(), first)
		case "parallel_tools":
			m.settings.ParallelTools = first
		case "dream_model":
			m.settings.DreamModel = first
		case "skills":
			m.settings.Skills = ids
		case "mcp":
			m.settings.MCPServers = ids
		case "prompts":
			m.settings.Prompts = ids
		}
		m.listPicker = m.buildSettingsPicker()
		return m.saveSettingsCmd("settings updated")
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
			if strings.HasPrefix(id, "harness:") {
				return m.harnessPickerCmd(strings.TrimPrefix(id, "harness:"))
			}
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
	case "agent-model-role":
		if len(ids) == 0 {
			return nil
		}
		role := ids[0]
		return func() tea.Msg {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			lp := &listPicker{Kind: "agent-model-model", Meta: role,
				Title: "Model for " + role, Multi: false}
			cur := m.settings.AgentModels[role]
			lp.Items = append(lp.Items, pickerItem{ID: "", Label: "(Same as Chat)",
				Desc: "use the role profile or chat model", Selected: cur == ""})
			for _, id := range m.cfgData.Chat {
				lp.Items = append(lp.Items, pickerItem{ID: id, Label: id,
					Selected: cur == id})
			}
			var hb struct {
				Definitions []struct {
					ID        string `json:"id"`
					Label     string `json:"label"`
					Available bool   `json:"available"`
					Models    []struct {
						Value string `json:"value"`
						Name  string `json:"name"`
					} `json:"models"`
				} `json:"definitions"`
			}
			if err := m.client.Get(ctx, "/api/assistant/harness-backends", &hb); err == nil {
				for _, d := range hb.Definitions {
					if !d.Available || d.ID == "" {
						continue
					}
					base := d.Label
					if base == "" {
						base = d.ID
					}
					bare := "harness:" + d.ID
					lp.Items = append(lp.Items, pickerItem{ID: bare,
						Label: base + " · Auto", Selected: cur == bare})
					for _, mv := range d.Models {
						id := bare + ":" + mv.Value
						name := mv.Name
						if name == "" {
							name = mv.Value
						}
						lp.Items = append(lp.Items, pickerItem{ID: id,
							Label: base + " · " + name, Selected: cur == id})
					}
				}
			}
			return listPickerMsg{lp: lp}
		}
	case "agent-model-model":
		role := lp.Meta
		model := ""
		if len(ids) > 0 {
			model = ids[0]
		}
		if m.settings.AgentModels == nil {
			m.settings.AgentModels = map[string]string{}
		}
		if model == "" {
			delete(m.settings.AgentModels, role)
		} else {
			m.settings.AgentModels[role] = model
			unified := false
			m.settings.BoardUnifiedModel = &unified
		}
		return m.saveSettingsCmd("agent " + role + ": " + model)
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
					lp.Items = append(lp.Items, pickerItem{ID: id, Label: id, Selected: id == m.settings.ChatModel})
				}
			}
		} else if choice == "ollama" {
			lp.Title = "Ollama Cloud models"
			for _, id := range m.cfgData.Chat {
				if strings.HasPrefix(id, "ollama:") {
					lp.Items = append(lp.Items, pickerItem{ID: id, Label: strings.TrimPrefix(id, "ollama:"), Selected: id == m.settings.ChatModel})
				}
			}
		} else if choice == "harness" || strings.HasPrefix(choice, "harness:") {
			return m.harnessPickerCmd(strings.TrimPrefix(choice, "harness:"))
		} else if strings.HasPrefix(choice, "catalog:") {
			id := strings.TrimPrefix(choice, "catalog:")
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
		} else if strings.HasPrefix(choice, "harness-unavailable:") {
			id := strings.TrimPrefix(choice, "harness-unavailable:")
			return func() tea.Msg {
				return noticeMsg{"Cloud harness " + id + " is not available. Install and sign in on a connected host, then refresh (Settings → Cloud Harnesses)."}
			}
		} else if strings.HasPrefix(choice, "prov:") {
			pid := strings.TrimPrefix(choice, "prov:")
			return func() tea.Msg {
				ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
				defer cancel()
				plp := &listPicker{Kind: "model-list", Title: pid + " models", Multi: false}
				seen := map[string]bool{}
				prefix := "prov:" + pid + ":"
				// The provider's own model list (cfg.Chat may not carry prov:
				// entries unless a companion is connected).
				var out struct {
					Providers []map[string]any `json:"providers"`
				}
				if err := m.client.Get(ctx, "/api/assistant/providers", &out); err == nil {
					for _, p := range out.Providers {
						if fmt.Sprint(p["id"]) != pid {
							continue
						}
						if nm := fmt.Sprint(p["name"]); nm != "" && nm != "<nil>" {
							plp.Title = nm + " models"
						}
						if raw, ok := p["models"].([]any); ok {
							for _, x := range raw {
								mid := fmt.Sprint(x)
								id := prefix + mid
								seen[id] = true
								plp.Items = append(plp.Items, pickerItem{ID: id, Label: mid, Selected: id == m.settings.ChatModel})
							}
						}
					}
				}
				// Fallback: any prov: entries already in cfg.Chat.
				for _, id := range m.cfgData.Chat {
					if strings.HasPrefix(id, prefix) && !seen[id] {
						plp.Items = append(plp.Items, pickerItem{ID: id, Label: strings.TrimPrefix(id, prefix), Selected: id == m.settings.ChatModel})
					}
				}
				if len(plp.Items) == 0 {
					return noticeMsg{"no models for provider " + pid + " — add them in Settings → Cloud"}
				}
				return listPickerMsg{lp: plp}
			}
		}
		if len(lp.Items) == 0 {
			return func() tea.Msg { return noticeMsg{"no models for that provider"} }
		}
		return func() tea.Msg { return listPickerMsg{lp: lp} }
	case "model-list":
		if len(ids) > 0 {
			// One route: setModelCmd handles harness vs local uniformly
			// (sets ChatModel, backend/harness_model, saves, loads capacity).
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
	case "queue", "queue-remove":
		if len(ids) > 0 {
			n, err := strconv.Atoi(ids[0])
			if err == nil && n >= 0 && n < len(m.queue) {
				removed := m.queue[n]
				m.queue = append(m.queue[:n], m.queue[n+1:]...)
				return m.noticeCmd(fmt.Sprintf("removed queued message · %s (%d left)",
					truncate(removed, 50), len(m.queue)))
			}
			return m.noticeCmd("queued message already gone")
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
		check := checkMark(m.agentSel[id])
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
		b.WriteString(lipgloss.NewStyle().Foreground(text).Render(live) + "\n\n")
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

// sessionByName resolves a session title case-insensitively. An exact title
// wins; otherwise a unique substring. Returns the chat id and match count.
func (m *Model) sessionByName(name string) (string, int) {
	q := strings.ToLower(strings.TrimSpace(name))
	if q == "" {
		return "", 0
	}
	partialID := ""
	partial := 0
	for _, c := range m.chats {
		t := strings.ToLower(strings.TrimSpace(c.Title))
		if t == q {
			return c.ID, 1
		}
		if strings.Contains(t, q) {
			partial++
			partialID = c.ID
		}
	}
	if partial == 1 {
		return partialID, 1
	}
	return "", partial
}

func (m *Model) openChatPicker() tea.Cmd {
	m.chatPicker = true
	m.chatPickerDelete = false
	m.chatPickerExport = false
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

// openDeletePicker opens the same session picker in delete mode. Unlike open
// mode, every session is selectable here, including offline ones.
func (m *Model) openDeletePicker() tea.Cmd {
	m.chatPicker = true
	m.chatPickerDelete = true
	m.chatPickerExport = false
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

// openExportPicker opens the session picker in export mode. Export works for
// any session, online or with an offline machine backend.
func (m *Model) openExportPicker() tea.Cmd {
	m.chatPicker = true
	m.chatPickerDelete = false
	m.chatPickerExport = true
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

// exportChatCmd fetches one session from the farm and writes it as JSON.
// exportDir is where the TUI (the machine the user is running it on, not the
// session's backend) writes exported sessions.
func exportDir() string {
	if home, err := os.UserHomeDir(); err == nil {
		if st, e := os.Stat(filepath.Join(home, "Downloads")); e == nil && st.IsDir() {
			d := filepath.Join(home, "Downloads", "llama-farm")
			if os.MkdirAll(d, 0o700) == nil {
				return d
			}
		}
		d := filepath.Join(home, ".local", "share", "llama-farm", "exports")
		if os.MkdirAll(d, 0o700) == nil {
			return d
		}
	}
	if c, err := os.UserCacheDir(); err == nil {
		d := filepath.Join(c, "llama-farm", "exports")
		if os.MkdirAll(d, 0o700) == nil {
			return d
		}
	}
	return "."
}

func hyperlink(uri, text string) string {
	return "\x1b]8;;" + uri + "\x1b\\" + text + "\x1b]8;;\x1b\\"
}

// exportChatCmd fetches one session from the farm and writes it as JSON on the
// LOCAL machine, then reports a clickable file:// link.
func (m *Model) exportChatCmd(id, path string) tea.Cmd {
	if id == "" {
		return m.noticeCmd("no session to export")
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		var c api.Chat
		if err := m.client.Get(ctx, "/api/assistant/chats/"+id, &c); err != nil {
			return errMsg{err}
		}
		b, _ := json.MarshalIndent(c, "", "  ")
		if path == "" {
			path = filepath.Join(exportDir(), "harness-"+id+".json")
		}
		if abs, err := filepath.Abs(path); err == nil {
			path = abs
		}
		if err := os.WriteFile(path, b, 0o600); err != nil {
			return errMsg{err}
		}
		return exportDoneMsg{path: path}
	}
}

// deleteChatCmd removes a session locally and on the farm, in one place.
func (m *Model) deleteChatCmd(id string) tea.Cmd {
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
}

func (m *Model) setWorkspaceCmd(ws string) tea.Cmd {
	ws = strings.TrimSpace(ws)
	if m.chat.ID == "" {
		return m.noticeCmd("start a chat before setting a workspace")
	}
	if ws == "" {
		return m.noticeCmd("workspace cannot be empty")
	}
	harnessID := strings.TrimSpace(m.settings.DesktopHarness)
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		err := m.client.Post(ctx, "/api/assistant/chats/"+m.chat.ID,
			map[string]any{
				"messages":    m.chat.Messages,
				"pinned_docs": m.chat.PinnedDocs,
				"workspace":   ws,
				"harness_id":  harnessID,
			}, nil)
		if err != nil {
			return errMsg{err}
		}
		return workspaceSetMsg{workspace: ws}
	}
}

func (m *Model) indexCodeCmd(ws, coll string) tea.Cmd {
	ws = strings.TrimSpace(ws)
	coll = strings.TrimSpace(coll)
	if ws == "" {
		return m.noticeCmd("workspace cannot be empty")
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 300*time.Second)
		defer cancel()
		var out map[string]any
		err := m.client.Post(ctx, "/api/assistant/brain/code/index",
			map[string]any{"workspace": ws, "collection": coll}, &out)
		if err != nil {
			return errMsg{err}
		}
		entry, _ := out["code_index"].(map[string]any)
		return commandDoneMsg{text: fmt.Sprintf("indexed %s (%v files)", ws, entry["files"])}
	}
}

func (m *Model) repoStatusCmd() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		var out map[string]any
		if err := m.client.Get(ctx, "/api/assistant/repo/status?chat_id="+urlQuery(m.chat.ID), &out); err != nil {
			return errMsg{err}
		}
		text := fmt.Sprint(out["output"])
		return noticeMsg{"repo status:\n" + truncate(text, 4000)}
	}
}

func (m *Model) repoDiffCmd(path string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		p := "/api/assistant/repo/diff?chat_id=" + urlQuery(m.chat.ID)
		if strings.TrimSpace(path) != "" {
			p += "&path=" + url.QueryEscape(strings.TrimSpace(path))
		}
		var out map[string]any
		if err := m.client.Get(ctx, p, &out); err != nil {
			return errMsg{err}
		}
		text := fmt.Sprint(out["output"])
		if strings.TrimSpace(text) == "" {
			text = "(no changes)"
		}
		return noticeMsg{"repo diff:\n" + truncate(text, 4000)}
	}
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
			return m.openQueuePicker()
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
	case "think", "thinking":
		parts := strings.Fields(strings.ToLower(arg))
		key := m.thinkingKey()
		if len(parts) == 0 {
			cur, _ := m.thinkingFor(key)
			if l := normThinking(m.settings.ThinkingByModel[key]); l == "" || l == "default" {
				cur = "default"
			}
			return m.openSettingsValue("thinking-model", "Thinking for "+key, false, m.thinkingItems(cur))
		}
		if parts[0] == "status" {
			l, src := m.thinkingFor(key)
			return m.noticeCmd("thinking for " + key + ": " + l + " (" + src + ")")
		}
		if parts[0] == "all" || parts[0] == "global" {
			if len(parts) < 2 || normThinking(parts[1]) == "" {
				return m.noticeCmd("usage: /think all default|off|low|medium|high|max")
			}
			m.settings.ThinkingLevel = normThinking(parts[1])
			return m.saveSettingsCmd("thinking for all models: " + m.settings.ThinkingLevel)
		}
		l := normThinking(parts[0])
		if l == "" {
			return m.noticeCmd("usage: /think [default|off|low|medium|high|max|status] or /think all <level>")
		}
		return m.setModelThinking(key, l)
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
	case "mode":
		mode := strings.ToLower(strings.TrimSpace(arg))
		if mode == "" {
			return m.noticeCmd("usage: /mode local | /mode farm")
		}
		if mode == modeFarm {
			return m.noticeCmd("already in farm mode")
		}
		if mode != modeLocal {
			return m.noticeCmd("unknown mode: use /mode local or /mode farm")
		}
		if err := writeMode(modeLocal); err != nil {
			return m.noticeCmd(err.Error())
		}
		m.switchTo = modeLocal
		return tea.Quit
	case "new":
		return m.newChatCmd(arg)
	case "session":
		if strings.TrimSpace(arg) == "" {
			return m.openChatPicker()
		}
		id, matches := m.sessionByName(arg)
		switch {
		case matches == 1 && id != "":
			for _, c := range m.chats {
				if c.ID == id && !m.chatAvailable(c) {
					return m.noticeCmd("session's machine backend is unavailable — cannot open")
				}
			}
			return m.loadChat(id)
		case matches == 0:
			return m.noticeCmd("no session named: " + arg)
		default:
			return m.noticeCmd(fmt.Sprintf("%d sessions match %q — use /session to pick", matches, arg))
		}
	case "delete":
		if strings.TrimSpace(arg) == "" {
			return m.openDeletePicker()
		}
		id, matches := m.sessionByName(arg)
		switch {
		case matches == 1 && id != "":
			return m.deleteChatCmd(id)
		case matches == 0:
			return m.noticeCmd("no session named: " + arg)
		default:
			return m.noticeCmd(fmt.Sprintf("%d sessions match %q — use /delete to pick", matches, arg))
		}
	case "stop":
		if m.streamCancel != nil {
			m.status = "stopped"
			m.streamCancel()
		}
		return m.noticeCmd("stopped")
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
			var hb struct {
				Definitions []struct {
					ID        string `json:"id"`
					Label     string `json:"label"`
					Driver    string `json:"driver"`
					Available bool   `json:"available"`
				} `json:"definitions"`
			}
			if err := m.client.Get(ctx, "/api/assistant/harness-backends", &hb); err == nil {
				for _, d := range hb.Definitions {
					if !d.Available || d.ID == "" || d.ID == "farm" {
						continue
					}
					label := d.Label
					if label == "" {
						label = d.ID
					}
					drv := d.Driver
					if drv == "" {
						drv = "ACP"
					}
					lp.Items = append(lp.Items, pickerItem{
						ID: "harness:" + d.ID, Label: label,
						Desc: "Cloud harness · " + drv,
					})
				}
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
				// Which provider owns the current chat model? Mark it so all
				// provider rows get the radio circle, not just the active one's
				// models.
				active := providerOfModel(m.settings.ChatModel)
				lp.Items = append(lp.Items, pickerItem{ID: "local", Label: "Local", Desc: "llama.cpp / llama-swap models", Selected: active == "local"})
				lp.Items = append(lp.Items, pickerItem{ID: "ollama", Label: "Ollama Cloud", Desc: "Farm-managed cloud models", Selected: active == "ollama"})
				var hbs struct {
					Definitions []struct {
						ID          string `json:"id"`
						Label       string `json:"label"`
						Available   bool   `json:"available"`
						InstallHint string `json:"install_hint"`
					} `json:"definitions"`
				}
				if err := m.client.Get(ctx, "/api/assistant/harness-backends", &hbs); err == nil {
					for _, d := range hbs.Definitions {
						if d.ID == "" || d.ID == "farm" {
							continue
						}
						label := d.Label
						if label == "" {
							label = d.ID
						}
						if !d.Available {
							desc := d.InstallHint
							if desc == "" {
								desc = "not available — install/login"
							}
							lp.Items = append(lp.Items, pickerItem{
								ID: "harness-unavailable:" + d.ID, Label: label,
								Desc: desc,
							})
							continue
						}
						lp.Items = append(lp.Items, pickerItem{
							ID: "harness:" + d.ID, Label: label,
							Desc:     "ACP harness models",
							Selected: m.backend == d.ID,
						})
					}
				}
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
					lp.Items = append(lp.Items, pickerItem{ID: "prov:" + pid, Label: name, Desc: pid, Selected: active == "prov:"+pid})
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
					lp.Items = append(lp.Items, pickerItem{ID: "prov:" + pid, Label: name, Desc: pid, Selected: active == "prov:"+pid})
				}
				var cat struct {
					Providers []map[string]any `json:"providers"`
				}
				if err := m.client.Get(ctx, "/api/assistant/providers/catalog", &cat); err == nil {
					for _, p := range cat.Providers {
						pid := fmt.Sprint(p["id"])
						if pid == "" || pid == "ollama" || seen[pid] {
							continue
						}
						seen[pid] = true
						name := fmt.Sprint(p["name"])
						if name == "" {
							name = pid
						}
						lp.Items = append(lp.Items, pickerItem{
							ID: "catalog:" + pid, Label: name,
							Desc: "not configured — press enter to set up",
						})
					}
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
		return m.openSettingsPicker()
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
	case "workspace":
		if arg == "" {
			return m.openWorkspacePickerCmd()
		}
		return m.setWorkspaceCmd(strings.TrimSpace(arg))
	case "status", "repo":
		return m.repoStatusCmd()
	case "diff":
		return m.repoDiffCmd(arg)
	case "index":
		if arg == "" {
			return m.openSettingsEdit("code_index", "Index workspace [collection]", m.chat.Workspace)
		}
		parts := strings.Fields(arg)
		ws := parts[0]
		coll := ""
		if len(parts) > 1 {
			coll = parts[1]
		}
		return m.indexCodeCmd(ws, coll)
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
		return m.openChatSearch(arg)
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
			for _, a := range []string{"status", "extract", "download",
				"dream", "dream-reset", "ensure", "create", "clear", "delete"} {
				lp.Items = append(lp.Items, pickerItem{ID: a, Label: a, Desc: "run memory " + a})
			}
			return func() tea.Msg { return listPickerMsg{lp} }
		}
		action := fields[1]
		if action == "dream" {
			return m.dreamNowCmd()
		}
		if action == "dream-reset" {
			return m.dreamResetCmd()
		}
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
		if strings.TrimSpace(arg) == "" {
			return m.openExportPicker()
		}
		return m.exportChatCmd(m.chat.ID, arg)
	case "retry":
		return m.retryLastCmd()
	case "board":
		return m.openBoardPickerCmd()
	case "agent-model", "agent-models":
		return m.agentModelCmd(fields)
	case "reload":
		return tea.Batch(m.loadChats(), m.loadConfig(), m.loadSettings())
	default:
		return func() tea.Msg { return noticeMsg{"unknown command: /" + cmd + "\n/help for commands"} }
	}
}

const helpText = `Harness terminal commands:
  /new [title]            new chat
  /session [name]         session picker, or open by name
  /agent-model [role] [model]  show or set a role's model (model "-" = chat)
  /delete [name]          delete chat (empty = picker)
  /stop                   stop the current model response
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
  /workspace [path]       set this chat's code workspace (empty = picker)
  /index [path] [coll]    index a farm-host git workspace (empty = form)
  /collection <name>      memory collection
  /settings               edit Harness settings (modal)
  /image [path]           attach image(s) (empty = picker)
  /attach [path]          attach file(s) (empty = picker)
  /theme                  show Osaka Jade theme
  /notifications [clear]  notifications
  /artifacts              artifacts
  /artifact-download [path] [out]
  /artifact-delete [path]
  /back                   return to the main chat
  /tools                  expand/collapse all tool calls
  /automations            automations
  /automation-run [id] /automation-toggle [id] /automation-delete [id]
  /automation-create [json]  empty = form
  /memory [status|extract|download|ensure|create|clear|delete] [name]
  /fork [index]           fork active chat
  /archive [true|false]
  /import [path]          import chat JSON (empty = file picker)
  /search [text]          search session titles (empty = picker)
  /export [path]          export a session (empty = picker)
  /board [close|all]      open the owner-wide Kanban board
  /board                  choose/open a Kanban board; enter opens card actions
  /queue [clear|remove N] queued messages (ctrl+q picker · esc removes last)
  /retry                  resend the last message if it was interrupted
  /reload                 reload from farm
  /quit                   exit

Keys: enter send · shift+enter newline · esc/ctrl+x stop · ctrl+n new chat
      ctrl+b sessions · ctrl+q queue · ctrl+a agents · ctrl+t tools · alt+up/down scroll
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
		mark := "○"
		if sel[x.Slug] {
			mark = "●"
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
		mark := "○"
		if sel[x.Namespace] {
			mark = "●"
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
		mark := "○"
		if sel[x.Slug] {
			mark = "●"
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
		ctx, cancel := context.WithTimeout(context.Background(), 120*time.Second)
		defer cancel()
		switch action {
		case "status":
			var out struct {
				Memory     map[string]any `json:"memory"`
				Retrieval  map[string]any `json:"retrieval"`
				Extraction map[string]any `json:"extraction"`
			}
			if err := m.client.Get(ctx, "/api/assistant/brain", &out); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: fmt.Sprintf(
				"brain: %v active · %v episodes · %v entities\n"+
					"recall: graph=%v rerank=%v (%v) · extraction pending=%v",
				out.Memory["active"], out.Memory["episodes"],
				out.Memory["entities"], out.Retrieval["graph"],
				out.Retrieval["rerank"], out.Retrieval["rerank_mode"],
				out.Extraction["pending"])}
		case "extract":
			var out map[string]any
			if err := m.client.Post(ctx, "/api/assistant/brain/extract",
				map[string]any{}, &out); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: fmt.Sprintf(
				"extracted %v fact(s) from %v episode(s)",
				out["facts"], out["episodes"])}
		case "download":
			var out map[string]any
			if err := m.client.Post(ctx, "/api/assistant/brain/rerank/download",
				map[string]any{"force": false}, &out); err != nil {
				return errMsg{err}
			}
			return commandDoneMsg{text: fmt.Sprintf("reranker: %v (%v)",
				out["available"], out["dir"])}
		}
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
	default:
		if strings.HasPrefix(purpose, "board-attachment:") {
			title = "Upload card attachment"
		}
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
	if purpose == "image" || purpose == "attach" {
		return m.animCmd()
	}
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
	if strings.HasPrefix(purpose, "board-attachment:") {
		id := strings.TrimPrefix(purpose, "board-attachment:")
		m.filePicker = nil
		m.refresh()
		return m.boardUploadCmd(id, it.Path)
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

func (m *Model) workspaceMachine() string {
	hid := strings.TrimSpace(m.settings.DesktopHarness)
	if hid == "" {
		return ""
	}
	for _, h := range m.cfgData.DesktopHarnesses {
		if h.ID == hid && h.Online {
			if strings.TrimSpace(h.Name) != "" {
				return strings.TrimSpace(h.Name)
			}
			return h.ID
		}
	}
	return ""
}

func (m *Model) openWorkspacePickerCmd() tea.Cmd {
	path := strings.TrimSpace(m.chat.Workspace)
	if path == "" {
		path = "~"
	}
	return m.loadWsDirCmd(m.workspaceMachine(), path)
}

func (m *Model) loadWsDirCmd(machine, path string) tea.Cmd {
	client := m.client
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		q := "/api/fs/browse?path=" + urlQuery(path)
		if machine != "" {
			q += "&machine=" + urlQuery(machine)
		}
		var out struct {
			Path    string `json:"path"`
			Parent  string `json:"parent"`
			Entries []struct {
				Name  string `json:"name"`
				Path  string `json:"path"`
				IsDir bool   `json:"is_dir"`
			} `json:"entries"`
		}
		if err := client.Get(ctx, q, &out); err != nil {
			return wsDirMsg{machine: machine, path: path, err: err}
		}
		ents := []wsEntry{{Name: "✓ Use this folder", Path: out.Path, Use: true}}
		if out.Parent != "" && out.Parent != out.Path {
			ents = append(ents, wsEntry{Name: "..", Path: out.Parent, IsDir: true, Up: true})
		}
		for _, e := range out.Entries {
			ents = append(ents, wsEntry{Name: e.Name, Path: e.Path, IsDir: e.IsDir})
		}
		return wsDirMsg{machine: machine, path: out.Path, parent: out.Parent, entries: ents}
	}
}

func renderWsPicker(p *wsPicker, limit int) string {
	var b strings.Builder
	title := "Workspace"
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(title) +
		"  " + lipgloss.NewStyle().Foreground(muted).Render(p.Path) + "\n")
	hint := "enter open/use · s use this folder · ← up · esc cancel"
	if p.Machine != "" {
		hint = "machine " + p.Machine + " · " + hint
	}
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Render(hint) + "\n\n")
	for i, e := range p.Entries {
		mark := "  "
		if i == p.Cursor {
			mark = "▸ "
		}
		label := e.Name
		if e.IsDir && !e.Use && !e.Up {
			label += "/"
		}
		line := mark + label
		if i == p.Cursor {
			line = highlightSelected(line)
		}
		b.WriteString(line + "\n")
	}
	return strings.TrimRight(b.String(), "\n")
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
			check = checkMark(fp.Marked[it.Path])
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
	// Match the rest of the Harness (the /models picker and composer) so
	// command forms follow the active theme instead of textinput defaults.
	in.PromptStyle = lipgloss.NewStyle().Foreground(accent)
	in.TextStyle = lipgloss.NewStyle().Foreground(text)
	in.PlaceholderStyle = lipgloss.NewStyle().Foreground(muted)
	in.CompletionStyle = lipgloss.NewStyle().Foreground(muted)
	in.Cursor.Style = lipgloss.NewStyle().Foreground(muted)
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
		{Label: "Deliver (inbox/chat/ask)", Input: newFormInput("inbox")},
		{Label: "Chat id (for chat delivery)", Input: newFormInput("")},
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
	deliver := strings.TrimSpace(f.Fields[4].Input.Value())
	chatID := strings.TrimSpace(f.Fields[5].Input.Value())
	payload := map[string]any{
		"name": name, "cron": cron, "kind": "task",
		"target": target, "enabled": true,
	}
	if deliver != "" {
		payload["deliver"] = deliver
	}
	if chatID != "" {
		payload["chat_id"] = chatID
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

func (m *Model) discoverProviderModelsCmd() tea.Cmd {
	f := m.providerForm
	if f == nil {
		return nil
	}
	if f.Internal || len(f.Fields) < 5 {
		return m.noticeCmd("this provider uses the farm bridge; models are preset")
	}
	base := strings.TrimSpace(f.Fields[2].Input.Value())
	if f.InternalBase != "" {
		base = f.InternalBase
	}
	key := strings.TrimSpace(f.Fields[3].Input.Value())
	if base == "" {
		return m.noticeCmd("enter a Base URL first")
	}
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
		defer cancel()
		var out struct {
			Models []string `json:"models"`
		}
		if err := m.client.Post(ctx, "/api/assistant/providers/discover",
			map[string]any{"base_url": base, "api_key": key}, &out); err != nil {
			return providerModelsMsg{err: err}
		}
		return providerModelsMsg{models: out.Models}
	}
}

func (m *Model) openProviderForm(existing map[string]any) {
	name, base, key, models := "", "", "", ""
	editID := ""
	internal := false
	kind := ""
	if existing != nil {
		editID = fmt.Sprint(existing["id"])
		name = fmt.Sprint(existing["name"])
		base = fmt.Sprint(existing["base_url"])
		kind = fmt.Sprint(existing["kind"])
		if kind == "anthropic" {
			internal = true
		}
		internal, _ = existing["internal"].(bool)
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
		Internal: internal, InternalBase: base, Kind: kind}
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
		lipgloss.NewStyle().Foreground(muted).Render("tab next · ctrl+d discover models · enter save · esc cancel") + "\n\n")
	limit = max(3, min(limit, len(f.Fields)))
	for i := 0; i < len(f.Fields); i++ {
		if f.Fields[i].Hidden {
			continue
		}
		mark := "  "
		if i == f.Focus {
			mark = "▸ "
		}
		label := mark + lipgloss.NewStyle().Foreground(muted).Render(f.Fields[i].Label)
		if i == f.Focus {
			label = highlightSelected(label)
		}
		b.WriteString(label + "\n  " +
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
	if id == "" || base == "" {
		f.Err = "provider ID and base URL are required"
		m.refresh()
		return nil
	}
	m.providerForm = nil
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if len(models) == 0 {
			var d struct {
				Models []string `json:"models"`
			}
			if err := m.client.Post(ctx, "/api/assistant/providers/discover",
				map[string]any{"base_url": base, "api_key": key}, &d); err != nil {
				return errMsg{fmt.Errorf("could not list models at %s: %w", base, err)}
			}
			if len(d.Models) == 0 {
				return noticeMsg{"no models found at " + base + " — is it running?"}
			}
			models = d.Models
		}
		var out struct {
			Providers []map[string]any `json:"providers"`
		}
		if err := m.client.Get(ctx, "/api/assistant/providers", &out); err != nil {
			return errMsg{err}
		}
		next := make([]map[string]any, 0, len(out.Providers)+1)
		var rec map[string]any
		for _, p := range out.Providers {
			if fmt.Sprint(p["id"]) == id {
				rec = p
				continue
			}
			next = append(next, p)
		}
		if rec == nil {
			rec = map[string]any{"id": id}
		}
		rec["name"] = name
		rec["base_url"] = base
		rec["api_key"] = key
		rec["models"] = models
		if f.Kind != "" {
			rec["kind"] = f.Kind
		}
		if f.Internal {
			rec["internal"] = true
		}
		next = append(next, rec)
		if err := m.client.Put(ctx, "/api/assistant/providers",
			map[string]any{"providers": next}, nil); err != nil {
			return errMsg{err}
		}
		return commandDoneMsg{text: "provider saved: " + id, reload: true}
	}
}

func renderExportModal(path string) string {
	u := url.URL{Scheme: "file", Path: path}
	link := hyperlink(u.String(), lipgloss.NewStyle().Foreground(accent).Underline(true).Render(truncate(path, 72)))
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(good).Bold(true).Render("✓ Exported") + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("saved on this machine") + "\n\n")
	b.WriteString(link + "\n\n")
	b.WriteString(lipgloss.NewStyle().Foreground(muted).Render("enter/esc close"))
	return b.String()
}

func renderSettingsEdit(e *settingsEdit) string {
	var b strings.Builder
	b.WriteString(lipgloss.NewStyle().Foreground(accent).Bold(true).Render(e.Title) + "  " +
		lipgloss.NewStyle().Foreground(muted).Render("enter save · esc cancel") + "\n\n")
	label := highlightSelected("▸ " + lipgloss.NewStyle().Foreground(muted).Render(e.Title))
	b.WriteString(label + "\n  " + e.Input.View() + "\n")
	if e.Err != "" {
		b.WriteString("\n" + lipgloss.NewStyle().Foreground(bad).Render(e.Err))
	}
	return strings.TrimRight(b.String(), "\n")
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
		label := mark + lipgloss.NewStyle().Foreground(muted).Render(f.Fields[i].Label)
		if i == f.Focus {
			label = highlightSelected(label)
		}
		b.WriteString(label + "\n  " + f.Fields[i].Input.View() + "\n\n")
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
		}, func() {
			select {
			case ch <- agentsConnectedMsg{ch}:
			case <-ctx.Done():
			}
		})
		// Connection failures are handled by reconnect below; the settings
		// stream owns auth/login surfacing so a dropped agent stream can't
		// flash a global error or leave the side panel empty.
		_ = err
		ch <- agentsClosedMsg{ch}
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

func (m *Model) openAgentModelPickerCmd() tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var r struct {
			Roles []struct {
				ID    string `json:"id"`
				Name  string `json:"name"`
				Model string `json:"model"`
			} `json:"roles"`
		}
		if err := m.client.Get(ctx, "/api/assistant/agent-roles", &r); err != nil {
			return errMsg{err}
		}
		lp := &listPicker{Kind: "agent-model-role", Title: "Agent role", Multi: false}
		for _, role := range r.Roles {
			cur := m.settings.AgentModels[role.ID]
			desc := "Same as Chat"
			if cur != "" {
				desc = cur
			}
			lp.Items = append(lp.Items, pickerItem{
				ID: role.ID, Label: role.Name + " (" + role.ID + ")",
				Desc: desc, Selected: false,
			})
		}
		if len(lp.Items) == 0 {
			return noticeMsg{"no agent roles available"}
		}
		return listPickerMsg{lp: lp}
	}
}

func (m *Model) agentModelCmd(fields []string) tea.Cmd {
	if len(fields) < 3 {
		return m.openAgentModelPickerCmd()
	}
	role := strings.TrimSpace(fields[1])
	model := strings.TrimSpace(fields[2])
	if m.settings.AgentModels == nil {
		m.settings.AgentModels = map[string]string{}
	}
	if model == "-" || model == "chat" || model == "" {
		delete(m.settings.AgentModels, role)
	} else {
		m.settings.AgentModels[role] = model
	}
	if len(fields) < 4 || fields[3] != "--unified" {
		unified := false
		m.settings.BoardUnifiedModel = &unified
	}
	save := func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if err := m.client.Post(ctx, "/api/assistant/settings", map[string]any{"settings": m.settings}, nil); err != nil {
			return errMsg{err}
		}
		return noticeMsg{"agent " + role + ": " + model}
	}
	return save
}

func (m *Model) harnessPickerCmd(wanted string) tea.Cmd {
	return func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		var r struct {
			Definitions []struct {
				ID        string `json:"id"`
				Label     string `json:"label"`
				Available bool   `json:"available"`
				Models    []struct {
					Value string `json:"value"`
					Name  string `json:"name"`
				} `json:"models"`
			} `json:"definitions"`
		}
		if err := m.client.Get(ctx, "/api/assistant/harness-backends", &r); err != nil {
			return errMsg{err}
		}
		hlp := &listPicker{Kind: "model-list", Title: "Cloud harnesses", Multi: false}
		for _, d := range r.Definitions {
			if !d.Available || d.ID == "farm" {
				continue
			}
			if wanted != "" && d.ID != wanted {
				continue
			}
			if wanted != "" && d.Label != "" {
				hlp.Title = d.Label
			}
			if len(d.Models) == 0 {
				hlp.Items = append(hlp.Items, pickerItem{
					ID: "harness:" + d.ID, Label: d.Label,
					Desc:     "default model",
					Selected: m.backend == d.ID && m.harnessModel == "",
				})
				continue
			}
			for _, md := range d.Models {
				nm := md.Name
				if nm == "" {
					nm = md.Value
				}
				label := d.Label + " · " + nm
				if md.Value == "default" {
					label = d.Label + " · Auto (" + nm + ")"
				}
				hlp.Items = append(hlp.Items, pickerItem{
					ID:       "harness:" + d.ID + ":" + md.Value,
					Label:    label,
					Selected: m.backend == d.ID && m.harnessModel == md.Value,
				})
			}
		}
		if len(hlp.Items) == 0 {
			return noticeMsg{"no cloud harness models available"}
		}
		return listPickerMsg{lp: hlp}
	}
}

func (m *Model) setModelCmd(id string) tea.Cmd {
	m.settings.ChatModel = id
	if strings.HasPrefix(id, "harness:") {
		rest := strings.TrimPrefix(id, "harness:")
		parts := strings.SplitN(rest, ":", 2)
		m.backend = parts[0]
		if len(parts) > 1 {
			m.harnessModel = parts[1]
		}
		m.settings.HarnessBackend = m.backend
		m.settings.HarnessModel = m.harnessModel
	} else {
		// One route at a time: a farm/local/cloud model clears any harness so
		// it is never overridden by a stale backend/harness model.
		m.backend = ""
		m.harnessModel = ""
		m.settings.HarnessBackend = ""
		m.settings.HarnessModel = ""
	}
	m.modelFlash = time.Now()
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
				themeAccentHex = accentHex
				themeBorderHex = mixHex(m.themeBG, accentHex, 0.30)
				borderCol = lipgloss.Color(themeBorderHex)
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
			themeAccentHex = t.Swatch[1]
			themeBorderHex = mixHex(m.themeBG, m.themeFG, 0.22)
		}
		surface = lipgloss.Color(m.surfaceHex)
		surfaceUser = lipgloss.Color(m.surfaceUserHex)
		bg = lipgloss.Color(m.themeBG)
		text = lipgloss.Color(m.themeFG)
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
	title := lipgloss.NewStyle().Foreground(accent).Bold(true).Render(m.assistantTitle()) + "  " +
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
	case m.exportPath != "":
		content = renderExportModal(m.exportPath)
	case m.chatPicker:
		content = m.renderChatPicker(m.chats, m.chat.ID, m.chatCursor, limit)
	case m.searchPicker:
		content = m.renderChatSearch(limit)
	case m.modelPicker:
		content = renderModels(m.cfgData.Chat, m.settings.ChatModel, m.modelCursor, limit)
	case m.themePicker:
		content = renderThemes(m.themes, m.themeCursor, m.viewport.Width, limit, m.themeMode)
	case m.pendingQ != nil:
		content = renderQuestion(m.pendingQ)
	case m.automationForm != nil:
		content = renderAutomationForm(m.automationForm, limit)
	case m.settingsEdit != nil:
		content = renderSettingsEdit(m.settingsEdit)
	case m.providerForm != nil:
		content = renderProviderForm(m.providerForm, limit)
	case m.wsPicker != nil:
		content = renderWsPicker(m.wsPicker, limit)
	case m.filePicker != nil:
		content = renderFilePicker(m.filePicker, limit)
	case m.listPicker != nil:
		content = renderListPicker(m.listPicker, limit)
	case m.commandMode():
		content = renderCommandPalette(m.filteredCommands(), m.cmdCursor, limit, m.input.Value())
	default:
		return "", false
	}
	return modalBox(content, min(96, max(48, m.width-12)), m.surfaceHex), true
}

func modalBox(content string, width int, hex string) string {
	border := borderCol
	if uiFrame > 0 {
		border = mixBreathe(uiFrame, 0.04, 0.30)
	}
	box := lipgloss.NewStyle().
		Border(lipgloss.RoundedBorder()).
		BorderForeground(border).
		Padding(1, 2).
		Width(width).
		Render(content)
	box = paintBorderFG(box, border)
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
	// Pulse amber near the limit and red near overflow so a full context
	// reads as urgent instead of a static bar.
	if m.animOn && pct >= 70 {
		on := m.anim/4%2 == 0
		if pct >= 90 {
			if on {
				color = bad
			} else {
				color = lipgloss.Color("124")
			}
		} else {
			if on {
				color = warn
			} else {
				color = lipgloss.Color("130")
			}
		}
	}
	bar := lipgloss.NewStyle().Foreground(color).Render(strings.Repeat("█", fill)) +
		lipgloss.NewStyle().Foreground(borderCol).Render(strings.Repeat("░", barW-fill))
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
		for _, t := range m.todos {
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
			lines := wrapPlain(t.Content, 29)
			for i, line := range lines {
				if i == 0 {
					b.WriteString(lipgloss.NewStyle().Foreground(col).Render(mark+" ") +
						lipgloss.NewStyle().Foreground(text).Render(line) + "\n")
				} else {
					b.WriteString("  " + lipgloss.NewStyle().Foreground(text).Render(line) + "\n")
				}
			}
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

func wrapPlain(s string, width int) []string {
	if width < 4 {
		width = 4
	}
	words := strings.Fields(strings.TrimSpace(s))
	if len(words) == 0 {
		return []string{""}
	}
	out := []string{}
	cur := ""
	for _, word := range words {
		for lipgloss.Width(word) > width {
			r := []rune(word)
			cut := 0
			for cut < len(r) && lipgloss.Width(string(r[:cut+1])) <= width {
				cut++
			}
			if cut == 0 {
				cut = 1
			}
			if cur != "" {
				out = append(out, cur)
				cur = ""
			}
			out = append(out, string(r[:cut]))
			word = string(r[cut:])
		}
		if cur == "" {
			cur = word
		} else if lipgloss.Width(cur)+1+lipgloss.Width(word) <= width {
			cur += " " + word
		} else {
			out = append(out, cur)
			cur = word
		}
	}
	if cur != "" {
		out = append(out, cur)
	}
	return out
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
	if m.welcomeMode() || m.busy {
		return true
	}
	if m.anyRunningAgents() {
		return true
	}
	if !m.modelFlash.IsZero() && time.Since(m.modelFlash) < 2*time.Second {
		return true
	}
	if len(m.toasts) > 0 {
		return true
	}
	// Keep the pulsing selection circles animating while a chooser is open.
	if m.listPicker != nil || m.modelPicker {
		return true
	}
	if m.filePicker != nil || m.pendingQ != nil {
		return true
	}
	return false
}

func (m *Model) animCmd() tea.Cmd {
	if m.animOn {
		return nil
	}
	m.animOn = true
	return tea.Tick(110*time.Millisecond, func(time.Time) tea.Msg { return animTickMsg{} })
}

// mixBreathe interpolates between the theme border and accent over an
// animation frame, giving a smooth "breathing" glow instead of a hard blink.
func mixBreathe(frame int, lo, hi float64) lipgloss.Color {
	phase := float64(frame%40) / 40.0
	t := 0.5 - 0.5*math.Cos(2*math.Pi*phase) // 0..1..0
	return lipgloss.Color(mixHex(themeBorderHex, themeAccentHex, lo+(hi-lo)*t))
}

func (m *Model) pulseColor() lipgloss.Color {
	if !m.animOn {
		return borderCol
	}
	return mixBreathe(m.anim, 0.10, 0.62)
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
	chip := func(s string) string { return lipgloss.NewStyle().Foreground(accent).Render(s) }
	quick := lipgloss.NewStyle().Foreground(muted).Render("try ") +
		chip("/help") + lipgloss.NewStyle().Foreground(muted).Render("  ") +
		chip("/model") + lipgloss.NewStyle().Foreground(muted).Render("  ") +
		chip("/session") + lipgloss.NewStyle().Foreground(muted).Render("  ") +
		chip("/settings") + lipgloss.NewStyle().Foreground(muted).Render("  ") +
		chip("/theme")
	tip := lipgloss.NewStyle().Foreground(warn).Render("• ") +
		lipgloss.NewStyle().Foreground(muted).Render("Tip: type /help for commands, or /image and /attach to add files")
	notice := ""
	if m.err != "" {
		errText := m.err
		if m.errHint != "" {
			errText += "\n" + m.errHint
		}
		notice = "\n\n" + lipgloss.NewStyle().Foreground(bad).MaxWidth(width+8).Render(errText)
	} else if m.notice != "" {
		notice = "\n\n" + lipgloss.NewStyle().Foreground(muted).MaxWidth(width+8).Render(m.notice)
	}
	title := lipgloss.NewStyle().Foreground(m.pulseColor()).Bold(true).Render("◆  " + m.assistantTitle())
	subtitle := lipgloss.NewStyle().Foreground(muted).Render("chat · agents · board · automations")
	// On the brand-new-chat title page, render any command palette / picker
	// ABOVE the title (not over the input box). Other chat pages keep the
	// modal above the composer, never on the text form.
	modalView := ""
	if modal, ok := m.modal(); ok {
		modalView = modal + "\n\n"
	}
	body := modalView + title + "\n" + subtitle + "\n" + shimmerLine(min(46, width), m.anim) + "\n\n" + box + "\n" + hints + "\n" + quick + "\n\n" + tip + notice
	main := lipgloss.NewStyle().Width(m.width).Height(max(8, m.height-2)).
		Align(lipgloss.Center, lipgloss.Center).Render(body)
	left := lipgloss.NewStyle().Foreground(accent).Bold(true).Render("◆ "+m.assistantTitle()) +
		lipgloss.NewStyle().Foreground(muted).Render(" · "+m.currentMachineLabel()+" · connected · "+m.client.Base)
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

func (m *Model) boardOverlay(base string) string {
	if m.board == nil {
		return base
	}
	bw := min(110, max(50, m.width-8))
	bh := max(10, m.height-10)
	boardBody := m.renderBoard(bw-4, bh)
	boardModal := modalBox(boardBody, bw, m.surfaceHex)
	base = overlayCenteredArea(base, boardModal, m.width-4,
		lipgloss.Height(base), 0, m.width-4)
	if modal, ok := m.modal(); ok {
		base = overlayCenteredArea(base, modal, m.width-4,
			lipgloss.Height(base), 0, m.width-4)
	}
	return base
}

func (m *Model) View() string {
	if m.width == 0 {
		return "loading…"
	}
	if m.loginNeeded {
		return paintCanvas(m.loginView(), m.themeBG, m.width, m.height)
	}
	if m.welcomeMode() {
		return paintCanvas(m.boardOverlay(m.welcomeView()),
			m.themeBG, m.width, m.height)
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
	diamond := lipgloss.NewStyle().Foreground(accent).Bold(true).Render("◆")
	if m.animOn {
		diamond = lipgloss.NewStyle().Foreground(m.pulseColor()).Bold(true).Render("◆")
	}
	left := diamond + lipgloss.NewStyle().Foreground(accent).Bold(true).Render(" "+m.assistantTitle()) +
		" " + lipgloss.NewStyle().Foreground(muted).Render("· "+m.currentMachineLabel())
	title := ""
	if m.chat.Title != "" {
		title = lipgloss.NewStyle().Foreground(text).Render(truncate(m.chat.Title, 52))
	}
	statusText := m.status
	if m.busy && !m.genStart.IsZero() {
		elapsed := int(time.Since(m.genStart).Seconds())
		statusText = fmt.Sprintf("generating · %ds", elapsed)
		if m.curIndex >= 0 && m.curIndex < len(m.chat.Messages) {
			tok := len([]rune(m.chat.Messages[m.curIndex].Content)) / 4
			if tok > 0 {
				statusText += fmt.Sprintf(" · ~%d tok", tok)
			}
		}
	}
	right := statusDot + " " + lipgloss.NewStyle().Foreground(muted).Render(statusText)
	if model != "" {
		chip := lipgloss.NewStyle().Foreground(muted).Render(model)
		if !m.modelFlash.IsZero() && time.Since(m.modelFlash) < 2*time.Second {
			if m.animOn {
				chip = lipgloss.NewStyle().Foreground(m.pulseColor()).Bold(true).Render(model)
			} else {
				chip = lipgloss.NewStyle().Foreground(accent).Bold(true).Render(model)
			}
		}
		right += "  " + chip
	}
	if m.backend != "" && m.backend != "farm" {
		label := "⇄ " + m.backend
		mn := m.usedModel
		if mn == "" {
			mn = m.harnessModel
		}
		if mn != "" {
			label += " · " + mn
		}
		right += "  " + lipgloss.NewStyle().Foreground(accent).Render(label)
	}
	headerGap := m.width - 4 - lipgloss.Width(left) - lipgloss.Width(title) - lipgloss.Width(right) - 4
	if headerGap < 1 {
		headerGap = 1
	}
	header := left + "  " + title + strings.Repeat(" ", headerGap) + right
	// Animated separator under the header (subtle moving sheen).
	sep := shimmerLine(max(8, m.width-4), m.anim)

	body := m.viewport.View()
	if m.width >= 110 {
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
			lipgloss.NewStyle().Foreground(muted).Render(queueHint(m.busy)) + "\n")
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
	toastView := ""
	if len(m.toasts) > 0 {
		var tb strings.Builder
		for i := len(m.toasts) - 1; i >= 0; i-- {
			t := m.toasts[i]
			col := accent
			switch t.kind {
			case "ok":
				col = good
			case "warn":
				col = warn
			case "bad":
				col = bad
			}
			tb.WriteString(lipgloss.NewStyle().Foreground(col).Render("● ") +
				lipgloss.NewStyle().Foreground(text).Render(truncate(t.text, max(20, m.width-10))) + "\n")
		}
		toastView = tb.String()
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
	if m.exportLink != "" {
		// Raw OSC-8 hyperlink line so the exported file is clickable.
		statusLine = m.exportLink + "\n"
	}
	if m.err != "" {
		errLine := m.err
		if m.errHint != "" {
			errLine += "  ·  " + m.errHint
		}
		statusLine += lipgloss.NewStyle().Foreground(bad).MaxWidth(m.width).Render(errLine) + "\n"
	} else if m.notice != "" {
		statusLine += lipgloss.NewStyle().Foreground(muted).MaxWidth(m.width).Render(m.notice) + "\n"
	}
	hintText := "enter send · shift+enter newline · ctrl+t tools · /agents · pgup/pgdn scroll"
	if m.mouseEnabled {
		hintText = "enter send · shift+enter newline · click thinking/tools · pgup/pgdn scroll"
	}
	if m.busy {
		hintText = "esc/ctrl+x stop · enter queue · ctrl+q queue · pgup/pgdn scroll"
	}
	hints := lipgloss.NewStyle().Foreground(muted).Render(hintText)
	if !m.viewport.AtTop() || !m.viewport.AtBottom() {
		var parts []string
		if !m.viewport.AtTop() {
			parts = append(parts, "↑ more")
		}
		if !m.viewport.AtBottom() {
			parts = append(parts, "↓ more")
		}
		hints = lipgloss.NewStyle().Foreground(accent).Render(strings.Join(parts, "  ")) +
			"  " + hints
	}
	rightInfo := lipgloss.NewStyle().Foreground(muted).Render(fmt.Sprintf("%s · %s", truncate(model, 28), m.themeFamily))
	gap := m.width - 4 - lipgloss.Width(hints) - lipgloss.Width(rightInfo) - 2
	if gap < 1 {
		gap = 1
	}
	statusLine += hints + strings.Repeat(" ", gap) + rightInfo
	// Keep the composer (and status) out of the modal overlay region so a
	// command palette / picker can never cover the text input.
	top := header + "\n" + sep + "\n" + body + "\n" + queueView + attachView + toastView
	bottom := composer + "\n" + statusLine
	if modal, ok := m.modal(); ok {
		top = overlayCenteredArea(top, modal, m.width-4, lipgloss.Height(top), 0, m.viewport.Width)
	}
	inner := m.boardOverlay(top + bottom)
	inner = lipgloss.NewStyle().Foreground(lipgloss.Color(m.themeFG)).Padding(0, 2).Render(inner)
	// Cache plain lines so mouse drags can extract the selected text, then
	// paint the selection highlight (reverse video) on the styled frame.
	lines := strings.Split(inner, "\n")
	plain := make([]string, len(lines))
	for i, l := range lines {
		plain[i] = ansi.Strip(l)
	}
	m.frameLines = plain
	if m.mouseDown || m.selActive {
		inner = applySelectionOverlay(inner, m.selStartRow, m.selStartCol, m.selEndRow, m.selEndCol)
	}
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
			b.WriteString(lipgloss.NewStyle().Foreground(text).Render("  "+title) + "\n")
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

func (m *Model) SwitchedTo() string { return m.switchTo }
