package dsh

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"sync"
	"time"

	"github.com/catwithAI/open-agent-octagon-go/internal/rpc"
)

const LockedSDKVersion = "deepseek-harness-sdk==0.1.0rc6"
const SDKProfile = "sdk"

type Config struct {
	Binary                                      string
	Profile                                     string
	Home, Dir, Provider, Model, ReasoningEffort string
	MaxTokens                                   int
	RequestTimeout                              time.Duration
	Env                                         []string
}
type Event struct {
	Method  string
	Payload json.RawMessage
}
type processTransport struct {
	io.Reader
	io.Writer
	closeFn func() error
}

func (t processTransport) Close() error { return t.closeFn() }

type Client struct {
	rpc       *rpc.Client
	cmd       *exec.Cmd
	stdin     io.WriteCloser
	stdout    io.ReadCloser
	events    chan Event
	closeOnce sync.Once
}

func NewFromTransport(rw io.ReadWriteCloser) *Client {
	c := &Client{events: make(chan Event, 256)}
	c.rpc = rpc.NewClient(rw, func(m rpc.Message) { c.events <- Event{Method: m.Method, Payload: m.Params} })
	return c
}
func (c *Client) Events() <-chan Event { return c.events }
func (c *Client) Initialize(ctx context.Context, cfg Config) (json.RawMessage, error) {
	if cfg.MaxTokens <= 0 {
		return nil, errors.New("max tokens must be positive")
	}
	params := map[string]any{"provider": cfg.Provider, "model": cfg.Model, "maxTokens": cfg.MaxTokens}
	if cfg.ReasoningEffort != "" {
		params["reasoningEffort"] = cfg.ReasoningEffort
	}
	return c.rpc.Call(ctx, "initialize", params, cfg.RequestTimeout)
}
func (c *Client) Prompt(ctx context.Context, sessionID, prompt string, timeout time.Duration) (json.RawMessage, error) {
	return c.rpc.Call(ctx, "session/prompt", map[string]any{"sessionId": sessionID, "prompt": prompt}, timeout)
}
func (c *Client) Shutdown(ctx context.Context) (json.RawMessage, error) {
	return c.rpc.Call(ctx, "shutdown", map[string]any{}, 10*time.Second)
}
func (c *Client) Close() error {
	var err error
	c.closeOnce.Do(func() {
		err = c.rpc.Close()
		if c.cmd != nil {
			_ = c.cmd.Wait()
		}
		close(c.events)
	})
	return err
}

func Launch(cfg Config) (*Client, error) {
	if cfg.Binary == "" {
		cfg.Binary = "dsh"
	}
	if cfg.Profile == "" {
		cfg.Profile = SDKProfile
	}
	if cfg.Home == "" || cfg.Dir == "" {
		return nil, errors.New("dsh home and working directory are required")
	}
	cmd := exec.Command(cfg.Binary, "--profile", cfg.Profile)
	cmd.Dir = cfg.Dir
	cmd.Env = append(os.Environ(), cfg.Env...)
	in, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		in.Close()
		return nil, err
	}
	cmd.Stderr = os.Stderr
	if err := cmd.Start(); err != nil {
		in.Close()
		out.Close()
		return nil, err
	}
	client := NewFromTransport(processTransport{Reader: out, Writer: in, closeFn: func() error {
		_ = in.Close()
		_ = out.Close()
		return cmd.Process.Kill()
	}})
	client.cmd = cmd
	client.stdin = in
	return client, nil
}
