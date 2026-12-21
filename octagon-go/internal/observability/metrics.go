package observability

import (
	"fmt"
	"runtime"
	"sync/atomic"
	"time"
)

type Metrics struct {
	Started                         time.Time
	ActiveAttempts, WaitingAttempts atomic.Int64
	ActiveScoring, WaitingScoring   atomic.Int64
}

func New() *Metrics { return &Metrics{Started: time.Now()} }
func (m *Metrics) Prometheus() string {
	var mem runtime.MemStats
	runtime.ReadMemStats(&mem)
	return fmt.Sprintf("# HELP octagon_uptime_seconds Process uptime.\n# TYPE octagon_uptime_seconds gauge\noctagon_uptime_seconds %.3f\n# TYPE octagon_go_heap_alloc_bytes gauge\noctagon_go_heap_alloc_bytes %d\n# TYPE octagon_go_heap_objects gauge\noctagon_go_heap_objects %d\n# TYPE octagon_goroutines gauge\noctagon_goroutines %d\n# TYPE octagon_active_attempts gauge\noctagon_active_attempts %d\n# TYPE octagon_waiting_attempts gauge\noctagon_waiting_attempts %d\n# TYPE octagon_active_scoring_jobs gauge\noctagon_active_scoring_jobs %d\n# TYPE octagon_waiting_scoring_jobs gauge\noctagon_waiting_scoring_jobs %d\n", time.Since(m.Started).Seconds(), mem.HeapAlloc, mem.HeapObjects, runtime.NumGoroutine(), m.ActiveAttempts.Load(), m.WaitingAttempts.Load(), m.ActiveScoring.Load(), m.WaitingScoring.Load())
}
