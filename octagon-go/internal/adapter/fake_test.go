package adapter

import (
	"context"
	"testing"
)

func TestFakeAdapter(t *testing.T) {
	var s MemorySink
	r, err := (Fake{}).Run(context.Background(), Input{AttemptID: "a1", RunID: "r1"}, &s)
	if err != nil || r.Status != "completed" || len(s.Events) != 3 {
		t.Fatalf("r=%+v events=%d err=%v", r, len(s.Events), err)
	}
}
func TestFakeAdapterCancelled(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	var s MemorySink
	r, err := (Fake{}).Run(ctx, Input{AttemptID: "a1"}, &s)
	if err == nil || r.Status != "cancelled" {
		t.Fatalf("r=%+v err=%v", r, err)
	}
}
