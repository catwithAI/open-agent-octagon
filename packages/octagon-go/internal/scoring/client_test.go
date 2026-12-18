package scoring

import (
	"context"
	"github.com/catwithAI/open-agent-octagon-go/internal/rpc"
	"net"
	"testing"
	"time"
)

func TestClientInitializeAndScore(t *testing.T) {
	a, b := net.Pipe()
	defer b.Close()
	c := &Client{rpc: rpc.NewClient(a, nil)}
	defer c.Close()
	go func() {
		buf := make([]byte, 4096)
		n, _ := b.Read(buf)
		_ = n
		b.Write([]byte(`{"jsonrpc":"2.0","id":1,"result":{"protocol_version":1}}` + "\n"))
		n, _ = b.Read(buf)
		_ = n
		b.Write([]byte(`{"jsonrpc":"2.0","id":2,"result":{"scores":[{"dimension":"x","value":100,"detail":"ok"}]}}` + "\n"))
	}()
	if _, err := c.Initialize(context.Background()); err != nil {
		t.Fatal(err)
	}
	scores, err := c.Score(context.Background(), "m")
	if err != nil || len(scores) != 1 || scores[0].Value != 100 {
		t.Fatalf("scores=%+v err=%v", scores, err)
	}
}
func TestClientCloseDoesNotHang(t *testing.T) {
	a, b := net.Pipe()
	defer b.Close()
	c := &Client{rpc: rpc.NewClient(a, nil)}
	done := make(chan struct{})
	go func() { c.Close(); close(done) }()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("close hung")
	}
}
