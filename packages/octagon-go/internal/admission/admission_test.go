package admission

import (
	"context"
	"testing"
	"time"
)

func TestGateRejectsAndReleaseIsIdempotent(t *testing.T) {
	g, _ := New(1)
	a, err := g.TryAcquire()
	if err != nil {
		t.Fatal(err)
	}
	if _, err = g.TryAcquire(); err != ErrCapacityExhausted {
		t.Fatalf("got %v", err)
	}
	a.Release()
	a.Release()
	if g.Active() != 0 {
		t.Fatalf("active=%d", g.Active())
	}
}
func TestGateAcquireContext(t *testing.T) {
	g, _ := New(1)
	a, _ := g.TryAcquire()
	defer a.Release()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Millisecond)
	defer cancel()
	if _, err := g.Acquire(ctx); err == nil {
		t.Fatal("expected timeout")
	}
}
