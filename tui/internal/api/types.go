package api

type Chat struct {
	ID         string    `json:"id"`
	Title      string    `json:"title"`
	Messages   []Message `json:"messages"`
	PinnedDocs []string  `json:"pinned_docs"`
	Workspace  string    `json:"workspace,omitempty"`
	HarnessID  string    `json:"harness_id,omitempty"`
	Backend    string    `json:"backend,omitempty"`
	Created    float64   `json:"created"`
	Updated    float64   `json:"updated"`
}

type Message struct {
	Role      string    `json:"role"`
	Content   string    `json:"content"`
	Reasoning string    `json:"reasoning,omitempty"`
	Ts        float64   `json:"ts,omitempty"`
	Tools     []Tool    `json:"tools,omitempty"`
	Segments  []Segment `json:"segments,omitempty"`
}

type Segment struct {
	Type   string `json:"type"`
	Text   string `json:"text,omitempty"`
	Name   string `json:"name,omitempty"`
	Args   string `json:"args,omitempty"`
	Output string `json:"output,omitempty"`
	ID     string `json:"id,omitempty"`
	Status string `json:"status,omitempty"`
}

type Tool struct {
	Name   string `json:"name"`
	Args   string `json:"args,omitempty"`
	Output string `json:"output,omitempty"`
	ID     string `json:"id,omitempty"`
	Status string `json:"status,omitempty"`
}

type Skill struct {
	Slug        string `json:"slug"`
	Name        string `json:"name"`
	Description string `json:"description"`
}

type MCP struct {
	Namespace    string `json:"namespace"`
	Status       string `json:"status"`
	Instructions string `json:"instructions"`
	Tools        []any  `json:"tools"`
}

type Prompt struct {
	Slug        string `json:"slug"`
	Name        string `json:"name"`
	Description string `json:"description"`
}

type Collection struct {
	Name string `json:"name"`
}

type Config struct {
	Chat             []string  `json:"chat"`
	Vision           []string  `json:"vision"`
	Audio            []string  `json:"audio"`
	Embedding        []string  `json:"embedding"`
	Decision         []string  `json:"decision"`
	Skills           []Skill   `json:"skills"`
	MCP              []MCP     `json:"mcp"`
	Collections      []string  `json:"collections"`
	Prompts          []Prompt  `json:"prompts"`
	InstalledPlugins []Plugin  `json:"installed_plugins"`
	CloudConfigured  bool      `json:"cloud_configured"`
	CloudAdmin       bool      `json:"cloud_admin"`
	FarmNativeAdmin  bool      `json:"farm_native_admin"`
	DesktopConnected bool      `json:"desktop_agent_connected"`
	TerminalTarget   string    `json:"terminal_target"`
	DesktopSelected  string    `json:"desktop_agent_selected"`
	DesktopHarnesses []Harness `json:"desktop_agent_harnesses"`
	UserCollection   string    `json:"user_collection"`
	MemoryAvailable  bool      `json:"memory_available"`
}

type Plugin struct {
	ID      string `json:"id"`
	Name    string `json:"name"`
	Version string `json:"version"`
	Package string `json:"package"`
	Format  string `json:"format"`
}

type Harness struct {
	ID        string `json:"id"`
	Name      string `json:"name"`
	Host      string `json:"host"`
	Online    bool   `json:"connected"`
	Workspace string `json:"workspace"`
}

type Settings struct {
	ChatModel          string            `json:"chat_model"`
	VisionModel        string            `json:"vision_model"`
	AudioModel         string            `json:"audio_model"`
	EmbeddingModel     string            `json:"embedding_model"`
	DecisionModel      string            `json:"decision_model"`
	Collection         string            `json:"collection"`
	MemoryGraph        bool              `json:"memory_graph"`
	MemoryRerank       bool              `json:"memory_rerank"`
	ExtractModel       string            `json:"extract_model"`
	AutoDreamEnabled   bool              `json:"auto_dream_enabled"`
	DreamModel         string            `json:"dream_model"`
	DreamIntervalHours float64           `json:"dream_interval_hours"`
	ContinueMode       bool              `json:"continue_mode"`
	ContinueOrder      []string          `json:"continue_order"`
	ParallelTools      string            `json:"parallel_tools"`
	PromptCache        string            `json:"prompt_cache"`
	StrictTools        bool              `json:"strict_tools"`
	AutoReindex        bool              `json:"auto_reindex"`
	SystemPrompt       string            `json:"system_prompt"`
	AssistantName      string            `json:"assistant_name"`
	Skills             []string          `json:"skills"`
	MCPServers         []string          `json:"mcp_servers"`
	Prompts            []string          `json:"prompts"`
	PluginTools        []string          `json:"plugin_tools"`
	Terminal           bool              `json:"terminal"`
	TerminalTarget     string            `json:"terminal_target"`
	DesktopHarness     string            `json:"desktop_harness"`
	ContextCompactPct  int               `json:"context_compact_percent"`
	AgentProfile       string            `json:"agent_profile"`
	BypassPermissions  bool              `json:"bypass_permissions"`
	HarnessBackend     string            `json:"harness_backend"`
	HarnessModel       string            `json:"harness_model"`
	BoardUnifiedModel  *bool             `json:"board_unified_model,omitempty"`
	AgentModels        map[string]string `json:"agent_models,omitempty"`
	// Thinking control: global level and per-model overrides
	// (default/off/low/medium/high/max). "default" clears a model's entry.
	ThinkingLevel   string            `json:"thinking_level,omitempty"`
	ThinkingByModel map[string]string `json:"thinking_by_model,omitempty"`
}

type Theme struct {
	ID          string            `json:"id"`
	Name        string            `json:"name"`
	Genre       string            `json:"genre"`
	Dark        string            `json:"dark"`
	Light       string            `json:"light"`
	Swatch      []string          `json:"swatch"`
	DarkTokens  map[string]string `json:"dark_tokens"`
	LightTokens map[string]string `json:"light_tokens"`
	Custom      bool              `json:"custom"`
}

type Todo struct {
	Content  string `json:"content"`
	Status   string `json:"status"`
	Priority string `json:"priority"`
}

type Capacity struct {
	Total          int `json:"total"`
	Subagents      int `json:"subagents"`
	ContextPerSlot int `json:"context_per_slot"`
	ContextTotal   int `json:"context_total"`
	Parallel       int `json:"parallel"`
	Replicas       int `json:"replicas"`
}
