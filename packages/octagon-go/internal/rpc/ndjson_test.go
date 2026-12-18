package rpc

import (
	"context"
	"io"
	"net"
	"testing"
	"time"
)

func TestClientCallAndNotification(t *testing.T) {
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	notes := make(chan string, 1)
	c := NewClient(a, func(m Message) { notes <- m.Method })
	defer c.Close()
	go func() {
		var line []byte
		buf := make([]byte, 4096)
		n, _ := b.Read(buf)
		line = buf[:n]
		if string(line) == "" {
			return
		}
		b.Write([]byte(`{"jsonrpc":"2.0","method":"event","params":{"ok":true}}` + "\n"))
		b.Write([]byte(`{"jsonrpc":"2.0","id":1,"result":{"ok":true}}` + "\n"))
	}()
	out, err := c.Call(context.Background(), "initialize", map[string]any{}, time.Second)
	if err != nil {
		t.Fatal(err)
	}
	if string(out) != "{\"ok\":true}" {
		t.Fatalf("%s", out)
	}
	select {
	case n := <-notes:
		if n != "event" {
			t.Fatal(n)
		}
	case <-time.After(time.Second):
		t.Fatal("notification timeout")
	}
}
func TestClientTimeout(t *testing.T) {
	a, b := net.Pipe()
	defer b.Close()
	c := NewClient(a, nil)
	defer c.Close()
	_, err := c.Call(context.Background(), "slow", nil, 10*time.Millisecond)
	if err != ErrRequestTimeout {
		t.Fatalf("%v", err)
	}
	_ = io.EOF
}
