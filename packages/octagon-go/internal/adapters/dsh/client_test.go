package dsh

import (
	"context"
	"net"
	"testing"
	"time"
)

func TestLockedConfigAndProtocol(t *testing.T) {
	a, b := net.Pipe()
	defer b.Close()
	c := NewFromTransport(a)
	defer c.Close()
	go func() {
		buf := make([]byte, 4096)
		n, _ := b.Read(buf)
		_ = n
		b.Write([]byte(`{"jsonrpc":"2.0","id":1,"result":{"version":"0.0.1"}}` + "\n"))
		n, _ = b.Read(buf)
		_ = n
		b.Write([]byte(`{"jsonrpc":"2.0","method":"session.event","params":{"type":"tool/call"}}` + "\n"))
		b.Write([]byte(`{"jsonrpc":"2.0","id":2,"result":{"messageId":"m1"}}` + "\n"))
	}()
	_, err := c.Initialize(context.Background(), Config{Provider: "p", Model: "m", MaxTokens: 32768, RequestTimeout: time.Second})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := c.Prompt(context.Background(), "s1", "hi", time.Second); err != nil {
		t.Fatal(err)
	}
	select {
	case event := <-c.Events():
		if event.Method != "session.event" {
			t.Fatal(event.Method)
		}
	case <-time.After(time.Second):
		t.Fatal("event timeout")
	}
}
