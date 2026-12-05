package api

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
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
	AgentProfile    string    `json:"agent_profile"`
	WorkspaceType   string    `json:"workspace_type"`
	WorkspacePath   string    `json:"workspace_path"`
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

// BoardComment is one per-card comment row.
type BoardComment struct {
	ID         string  `json:"id"`
	CardID     string  `json:"card_id"`
	AuthorType string  `json:"author_type"`
	AuthorID   string  `json:"author_id"`
	AuthorName string  `json:"author_name"`
	Body       string  `json:"body"`
	CreatedAt  float64 `json:"created_at"`
}

// BoardAttachment is one per-card attachment.
type BoardAttachment struct {
	ID          string  `json:"id"`
	CardID      string  `json:"card_id"`
	Filename    string  `json:"filename"`
	Size        int64   `json:"size"`
	ContentType string  `json:"content_type"`
	CreatedBy   string  `json:"created_by"`
	CreatedAt   float64 `json:"created_at"`
}

// BoardCardDetail is the card detail payload (card + comments + attachments).
type BoardCardDetail struct {
	Card        BoardCard         `json:"card"`
	Comments    []BoardComment    `json:"comments"`
	Attachments []BoardAttachment `json:"attachments"`
}

func (c *Client) BoardDetail(ctx context.Context, id string) (BoardCardDetail, error) {
	var d BoardCardDetail
	err := c.Get(ctx, boardCardPath(id, ""), &d)
	return d, err
}

func (c *Client) BoardComments(ctx context.Context, id string) ([]BoardComment, error) {
	var d struct {
		Comments []BoardComment `json:"comments"`
	}
	err := c.Get(ctx, boardCardPath(id, "/comments"), &d)
	return d.Comments, err
}

func (c *Client) AddBoardComment(ctx context.Context, id, body string) (BoardComment, error) {
	var d struct {
		Comment BoardComment `json:"comment"`
	}
	err := c.Post(ctx, boardCardPath(id, "/comments"), map[string]any{"body": body}, &d)
	return d.Comment, err
}

func (c *Client) DeleteBoardComment(ctx context.Context, id string) error {
	return c.Delete(ctx, BoardPrefix+"/comments/"+url.PathEscape(id), nil)
}

func (c *Client) BoardAttachments(ctx context.Context, id string) ([]BoardAttachment, error) {
	var d struct {
		Attachments []BoardAttachment `json:"attachments"`
	}
	err := c.Get(ctx, boardCardPath(id, "/attachments"), &d)
	return d.Attachments, err
}

func (c *Client) UploadBoardAttachment(ctx context.Context, cardID, path string) (BoardAttachment, error) {
	f, err := os.Open(path)
	if err != nil {
		return BoardAttachment{}, err
	}
	defer f.Close()
	var buf bytes.Buffer
	mw := multipart.NewWriter(&buf)
	part, err := mw.CreateFormFile("file", filepath.Base(path))
	if err != nil {
		return BoardAttachment{}, err
	}
	if _, err := io.Copy(part, f); err != nil {
		return BoardAttachment{}, err
	}
	if err := mw.Close(); err != nil {
		return BoardAttachment{}, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost,
		c.Base+boardCardPath(cardID, "/attachments"), &buf)
	if err != nil {
		return BoardAttachment{}, err
	}
	req.Header.Set("Content-Type", mw.FormDataContentType())
	req.Header.Set("Accept", "application/json")
	if c.Key != "" {
		req.Header.Set("Authorization", "Bearer "+c.Key)
	}
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return BoardAttachment{}, err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		raw, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
		return BoardAttachment{}, fmt.Errorf("HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(raw)))
	}
	var d struct {
		Attachment BoardAttachment `json:"attachment"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&d); err != nil {
		return BoardAttachment{}, err
	}
	return d.Attachment, nil
}

func (c *Client) DownloadBoardAttachment(ctx context.Context, id, out string) (int, error) {
	raw, err := c.RawArtifact(ctx, http.MethodGet,
		BoardPrefix+"/attachments/"+url.PathEscape(id), nil)
	if err != nil {
		return 0, err
	}
	if out == "" {
		out = id
	}
	if err := os.WriteFile(out, raw, 0o600); err != nil {
		return 0, err
	}
	return len(raw), nil
}

func (c *Client) DeleteBoardAttachment(ctx context.Context, id string) error {
	return c.Delete(ctx, BoardPrefix+"/attachments/"+url.PathEscape(id), nil)
}

func (c *Client) BoardActivity(ctx context.Context, boardID string) ([]BoardActivity, error) {
	var d struct {
		Activity []BoardActivity `json:"activity"`
	}
	q := ""
	if boardID != "" {
		q = "?board_id=" + url.QueryEscape(boardID)
	}
	err := c.Get(ctx, BoardPrefix+"/activity"+q, &d)
	return d.Activity, err
}

// BoardSummary is one entry in GET /api/assistant/board/boards.
type BoardSummary struct {
	ID      string `json:"id"`
	Name    string `json:"name"`
	Cards   int    `json:"cards"`
	Current bool   `json:"current"`
}

func (c *Client) BoardBoards(ctx context.Context) ([]BoardSummary, string, error) {
	var d struct {
		Boards  []BoardSummary `json:"boards"`
		Current string         `json:"current"`
	}
	err := c.Get(ctx, BoardPrefix+"/boards", &d)
	return d.Boards, d.Current, err
}

func (c *Client) BoardCreate(ctx context.Context, name string) (BoardSummary, error) {
	var d struct {
		Board BoardSummary `json:"board"`
	}
	err := c.Post(ctx, BoardPrefix+"/boards", map[string]any{"name": name}, &d)
	return d.Board, err
}

func (c *Client) BoardDelete(ctx context.Context, id string) error {
	return c.Delete(ctx, BoardPrefix+"/boards/"+url.PathEscape(id), nil)
}

func (c *Client) BoardSelect(ctx context.Context, id string) error {
	return c.Post(ctx, BoardPrefix+"/boards/"+url.PathEscape(id)+"/select",
		map[string]any{}, nil)
}
