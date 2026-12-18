package rpc

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"sync"
	"sync/atomic"
	"time"
)

var ErrClosed = errors.New("json-rpc transport closed")
var ErrRequestTimeout = errors.New("json-rpc request timeout")

type Message struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      *int64          `json:"id,omitempty"`
	Method  string          `json:"method,omitempty"`
	Params  json.RawMessage `json:"params,omitempty"`
	Result  json.RawMessage `json:"result,omitempty"`
	Error   *Error          `json:"error,omitempty"`
}
type Error struct {
	Code    int             `json:"code"`
	Message string          `json:"message"`
	Data    json.RawMessage `json:"data,omitempty"`
}

func (e *Error) Error() string { return fmt.Sprintf("json-rpc %d: %s", e.Code, e.Message) }

type NotificationHandler func(Message)

type Client struct {
	rw             io.ReadWriteCloser
	enc            *json.Encoder
	pending        sync.Map
	next           atomic.Int64
	writeMu        sync.Mutex
	closeOnce      sync.Once
	done           chan struct{}
	onNotification NotificationHandler
}
type response struct {
	msg Message
	err error
}

func NewClient(rw io.ReadWriteCloser, onNotification NotificationHandler) *Client {
	c := &Client{rw: rw, enc: json.NewEncoder(rw), done: make(chan struct{}), onNotification: onNotification}
	go c.readLoop()
	return c
}
func (c *Client) readLoop() {
	s := bufio.NewScanner(c.rw)
	s.Buffer(make([]byte, 64<<10), 16<<20)
	for s.Scan() {
		var msg Message
		if json.Unmarshal(s.Bytes(), &msg) != nil {
			continue
		}
		if msg.ID == nil {
			if c.onNotification != nil {
				c.onNotification(msg)
			}
			continue
		}
		if waiter, ok := c.pending.LoadAndDelete(*msg.ID); ok {
			waiter.(chan response) <- response{msg: msg}
		}
	}
	c.failPending(ErrClosed)
	close(c.done)
}
func (c *Client) failPending(err error) {
	c.pending.Range(func(k, v any) bool { c.pending.Delete(k); v.(chan response) <- response{err: err}; return true })
}
func (c *Client) Call(ctx context.Context, method string, params any, timeout time.Duration) (json.RawMessage, error) {
	id := c.next.Add(1)
	ch := make(chan response, 1)
	c.pending.Store(id, ch)
	defer c.pending.Delete(id)
	raw, err := json.Marshal(params)
	if err != nil {
		return nil, err
	}
	msg := Message{JSONRPC: "2.0", ID: &id, Method: method, Params: raw}
	if timeout <= 0 {
		timeout = 30 * time.Second
	}
	// Deadline covers blocked writes as well as waiting for the response.
	writeDone := make(chan error, 1)
	go func() {
		c.writeMu.Lock()
		defer c.writeMu.Unlock()
		select {
		case <-c.done:
			writeDone <- ErrClosed
			return
		default:
		}
		writeDone <- c.enc.Encode(msg)
	}()
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case err := <-writeDone:
		if err != nil {
			return nil, err
		}
	case <-ctx.Done():
		_ = c.rw.Close()
		<-writeDone
		return nil, ctx.Err()
	case <-timer.C:
		_ = c.rw.Close()
		<-writeDone
		return nil, ErrRequestTimeout
	case <-c.done:
		return nil, ErrClosed
	}
	select {
	case out := <-ch:
		if out.err != nil {
			return nil, out.err
		}
		if out.msg.Error != nil {
			return nil, out.msg.Error
		}
		return out.msg.Result, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-timer.C:
		return nil, ErrRequestTimeout
	case <-c.done:
		return nil, ErrClosed
	}
}
func (c *Client) Close() error {
	var err error
	c.closeOnce.Do(func() { err = c.rw.Close(); <-c.done })
	return err
}
