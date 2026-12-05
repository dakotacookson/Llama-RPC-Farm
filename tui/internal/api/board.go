package api

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
)

// BoardPrefix is the root of the farm's Kanban board API.
const BoardPrefix = "/api/assistant/board"

// BoardCard is one Kanban card as returned by GET /api/assistant/board.
type BoardCard struct {
	ID              string    `json:"id"`
	ChatID          string    `json:"chat_id"`
	ParentID        string    `json:"parent_id"`
	Title           string    `json:"title"`
	Body            string    `json:"body"`
	Status          string    `json:"status"`
	Priority        int       `json:"priority"`
	OrderIdx        float64   `json:"order_idx"`
	AssigneeAgentID string    `json:"assignee_agent_id"`
	AssigneeModel   string    `json:"assignee_model"`
	DependsOn       BoardDeps `json:"depends_on"`
	Attempts        int       `json:"attempts"`
	MaxAttempts     int       `json:"max_attempts"`
	Error           string    `json:"error"`
	HeartbeatAt     float64   `json:"heartbeat_at"`
	CreatedAt       float64   `json:"created_at"`
	UpdatedAt       float64   `json:"updated_at"`
}

// BoardDeps is the card's depends_on list. The farm stores it as JSON text
// and may hand it back either decoded or raw, so accept both.
type BoardDeps []string

func (d *BoardDeps) UnmarshalJSON(b []byte) error {
	*d = nil
	if len(b) == 0 || bytes.Equal(bytes.TrimSpace(b), []byte("null")) {
		return nil
	}
	var list []string
	if err := json.Unmarshal(b, &list); err == nil {
		*d = list
		return nil
	}
	var raw string
	if err := json.Unmarshal(b, &raw); err != nil {
		return errors.New("board depends_on is not a list of card ids")
	}
	_ = json.Unmarshal([]byte(raw), &list)
	*d = list
	return nil
}

// BoardActivity is one row of the append-only board activity log.
type BoardActivity struct {
	TS        float64 `json:"ts"`
	Action    string  `json:"action"`
	CardID    string  `json:"card_id"`
	Actor     string  `json:"actor_id"`
	ActorType string  `json:"actor_type"`
	AgentID   string  `json:"agent_id"`
	Details   any     `json:"details"`
}

// Board is the payload of GET /api/assistant/board.
type Board struct {
	Cards    []BoardCard     `json:"cards"`
	Activity []BoardActivity `json:"activity"`
	Meta     map[string]any  `json:"meta"`
	Settings map[string]any  `json:"settings"`
}

// BoardModel is one dispatchable model with its spare sub-agent capacity.
// The model id may arrive under "model", "id", or "name"; use Key().
type BoardModel struct {
	Model    string `json:"model"`
	ID       string `json:"id"`
	Name     string `json:"name"`
	Capacity int    `json:"capacity"`
	Active   int    `json:"active"`
	Spare    int    `json:"spare"`
}

// Key returns the model id whichever field the farm used.
func (b BoardModel) Key() string {
	switch {
	case b.Model != "":
		return b.Model
	case b.ID != "":
		return b.ID
	default:
		return b.Name
	}
}

// boardEnvelope accepts the two shapes the board router may return:
// {ok, cards, activity, ...} and {ok, board: {cards, activity, ...}}.
type boardEnvelope struct {
	boardPayload
	Nested *boardPayload `json:"board"`
}

type boardPayload struct {
	Cards    []BoardCard     `json:"cards"`
	Activity []BoardActivity `json:"activity"`
	Meta     map[string]any  `json:"meta"`
	Settings map[string]any  `json:"settings"`
}

func (e boardEnvelope) board() Board {
	p := e.boardPayload
	if len(p.Cards) == 0 && e.Nested != nil && (len(e.Nested.Cards) > 0 || len(e.Nested.Activity) > 0) {
		p = *e.Nested
	}
	return Board{Cards: p.Cards, Activity: p.Activity, Meta: p.Meta, Settings: p.Settings}
}

func boardQuery(path, chatID string) string {
	if chatID == "" {
		return path
	}
	return path + "?chat_id=" + url.QueryEscape(chatID)
}

func boardCardPath(id, suffix string) string {
	return BoardPrefix + "/cards/" + url.PathEscape(id) + suffix
}

// Board fetches the signed-in owner's board, scoped to one chat when chatID
// is set. GET keeps the client's existing transient-error retry behaviour.
func (c *Client) Board(ctx context.Context, chatID string) (Board, error) {
	var env boardEnvelope
	if err := c.Get(ctx, boardQuery(BoardPrefix, chatID), &env); err != nil {
		return Board{}, err
	}
	return env.board(), nil
}

// BoardModels lists the models a card can be dispatched on, with capacity.
func (c *Client) BoardModels(ctx context.Context, chatID string) ([]BoardModel, error) {
	var raw json.RawMessage
	if err := c.Get(ctx, boardQuery(BoardPrefix+"/models", chatID), &raw); err != nil {
		return nil, err
	}
	return parseBoardModels(raw)
}

func parseBoardModels(raw []byte) ([]BoardModel, error) {
	trimmed := bytes.TrimSpace(raw)
	var list []BoardModel
	if bytes.HasPrefix(trimmed, []byte("[")) {
		if err := json.Unmarshal(trimmed, &list); err != nil {
			return nil, err
		}
	} else {
		var env struct {
			Models []BoardModel `json:"models"`
			Items  []BoardModel `json:"items"`
		}
		if err := json.Unmarshal(trimmed, &env); err != nil {
			return nil, err
		}
		list = env.Models
		if len(list) == 0 {
			list = env.Items
		}
	}
	out := make([]BoardModel, 0, len(list))
	seen := map[string]bool{}
	for _, bm := range list {
		key := bm.Key()
		if key == "" || seen[key] {
			continue
		}
		seen[key] = true
		out = append(out, bm)
	}
	return out, nil
}

// Patch sends a JSON PATCH. Like Post/Put/Delete it is never auto-retried.
func (c *Client) Patch(ctx context.Context, path string, body, out any) error {
	resp, err := c.do(ctx, http.MethodPatch, path, body, "application/json")
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if out == nil {
		_, _ = io.Copy(io.Discard, resp.Body)
		return nil
	}
	return json.NewDecoder(resp.Body).Decode(out)
}

// UpdateBoardCard changes any of title/body/status/priority/model/depends_on/
// parent_id/order_idx. Only the supplied fields are sent.
func (c *Client) UpdateBoardCard(ctx context.Context, id string, fields map[string]any) error {
	return c.Patch(ctx, boardCardPath(id, ""), fields, nil)
}

// DeleteBoardCard removes a card permanently.
func (c *Client) DeleteBoardCard(ctx context.Context, id string) error {
	return c.Delete(ctx, boardCardPath(id, ""), nil)
}

// DispatchBoardCard starts an agent on a card. An empty model lets the farm
// pick one from the card's assignment or the chat default.
func (c *Client) DispatchBoardCard(ctx context.Context, id, model string) error {
	return c.Post(ctx, boardCardPath(id, "/dispatch"), map[string]any{"model": model}, nil)
}

// RetryBoardCard requeues a failed or blocked card.
func (c *Client) RetryBoardCard(ctx context.Context, id string) error {
	return c.Post(ctx, boardCardPath(id, "/retry"), map[string]any{}, nil)
}

// DecomposeBoardCard turns a card into an epic. mode is "parallel" or
// "sequential"; with no subtasks the farm plans them itself.
func (c *Client) SetBoardSettings(ctx context.Context, chatID string, fields map[string]any) error {
	if fields == nil {
		fields = map[string]any{}
	}
	if chatID != "" {
		fields["chat_id"] = chatID
	}
	return c.Patch(ctx, BoardPrefix+"/settings", fields, nil)
}

func (c *Client) LandBoardCard(ctx context.Context, id string) error {
	return c.Post(ctx, boardCardPath(id, "/land"), map[string]any{}, nil)
}

func (c *Client) DecomposeBoardCard(ctx context.Context, id, mode string) error {
	return c.Post(ctx, boardCardPath(id, "/decompose"), map[string]any{"mode": mode}, nil)
}

// BoardErrorText renders a board API failure as a short readable message. The
// board router answers {ok:false,error:{code,message}} and the generic client
// only keeps that raw body, so unwrap it here.
func BoardErrorText(err error) string {
	if err == nil {
		return ""
	}
	var he *HTTPError
	if !errors.As(err, &he) {
		return err.Error()
	}
	var env struct {
		Error json.RawMessage `json:"error"`
	}
	if json.Unmarshal([]byte(he.Msg), &env) != nil || len(env.Error) == 0 {
		return err.Error()
	}
	var e struct {
		Code    string `json:"code"`
		Message string `json:"message"`
	}
	if json.Unmarshal(env.Error, &e) == nil {
		switch {
		case e.Message != "" && e.Code != "":
			return e.Code + ": " + e.Message
		case e.Message != "":
			return e.Message
		case e.Code != "":
			return e.Code
		}
	}
	var text string
	if json.Unmarshal(env.Error, &text) == nil && text != "" {
		return text
	}
	return err.Error()
}
