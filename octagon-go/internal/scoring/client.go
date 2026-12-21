package scoring

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"time"

	"github.com/catwithAI/open-agent-octagon-go/internal/rpc"
)

type Client struct {
	rpc  *rpc.Client
	conn net.Conn
}
type Score struct {
	Dimension string  `json:"dimension"`
	Value     float64 `json:"value"`
	Detail    string  `json:"detail,omitempty"`
}
type scoreResult struct {
	Scores []Score `json:"scores"`
}

func Dial(socketPath string, notify rpc.NotificationHandler) (*Client, error) {
	if socketPath == "" {
		return nil, errors.New("scorer socket path is empty")
	}
	conn, err := net.DialTimeout("unix", socketPath, 5*time.Second)
	if err != nil {
		return nil, err
	}
	return &Client{rpc: rpc.NewClient(conn, notify), conn: conn}, nil
}
func (c *Client) Initialize(ctx context.Context) (json.RawMessage, error) {
	return c.rpc.Call(ctx, "initialize", map[string]any{"protocol_version": 1}, 10*time.Second)
}
func (c *Client) Score(ctx context.Context, manifestPath string) ([]Score, error) {
	raw, err := c.rpc.Call(ctx, "score", map[string]any{"manifest_path": manifestPath}, 10*time.Minute)
	if err != nil {
		return nil, err
	}
	var result scoreResult
	if err := json.Unmarshal(raw, &result); err != nil {
		return nil, err
	}
	return result.Scores, nil
}
func (c *Client) Close() error { return c.rpc.Close() }
