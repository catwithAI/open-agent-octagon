package admission

import (
	"context"
	"errors"
	"sync/atomic"
)

var ErrCapacityExhausted = errors.New("capacity exhausted")

// Gate is a bounded admission controller. It never creates a goroutine for a
// rejected request and makes release idempotent at the lease level.
type Gate struct {
	capacity int64
	active   atomic.Int64
	waiting  atomic.Int64
	tokens   chan struct{}
}

type Lease struct {
	gate     *Gate
	released atomic.Bool
}

func New(capacity int) (*Gate, error) {
	if capacity < 1 {
		return nil, errors.New("capacity must be positive")
	}
	return &Gate{capacity: int64(capacity), tokens: make(chan struct{}, capacity)}, nil
}

func (g *Gate) TryAcquire() (*Lease, error) {
	select {
	case g.tokens <- struct{}{}:
		g.active.Add(1)
		return &Lease{gate: g}, nil
	default:
		return nil, ErrCapacityExhausted
	}
}

func (g *Gate) Acquire(ctx context.Context) (*Lease, error) {
	g.waiting.Add(1)
	defer g.waiting.Add(-1)
	select {
	case g.tokens <- struct{}{}:
		g.active.Add(1)
		return &Lease{gate: g}, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func (l *Lease) Release() {
	if l == nil || l.gate == nil || l.released.Swap(true) {
		return
	}
	<-l.gate.tokens
	l.gate.active.Add(-1)
}

func (g *Gate) Active() int64   { return g.active.Load() }
func (g *Gate) Waiting() int64  { return g.waiting.Load() }
func (g *Gate) Capacity() int64 { return g.capacity }
