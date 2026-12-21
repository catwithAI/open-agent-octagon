package observability

import (
	"strings"
	"testing"
)

func TestPrometheus(t *testing.T) {
	m := New()
	m.ActiveAttempts.Store(2)
	text := m.Prometheus()
	for _, name := range []string{"octagon_go_heap_alloc_bytes", "octagon_goroutines", "octagon_active_attempts"} {
		if !strings.Contains(text, name) {
			t.Fatal(name)
		}
	}
}
