package adapter

import "context"

type Capabilities struct {
	Name           string
	Interactive    bool
	Streaming      bool
	SupportsCancel bool
	ExecutionLocus string
}
type Input struct {
	AttemptID, RunID, TaskID, Prompt, Workspace string
	TimeoutSeconds                              int
}
type Event struct {
	AttemptID, Type, Producer string
	Payload                   map[string]any
}
type Result struct {
	AttemptID, Status, ErrorCode, ErrorMessage string
	TokenUsage                                 map[string]int64
	EventCount                                 int64
}
type EventSink interface {
	Emit(context.Context, Event) error
}
type Adapter interface {
	Name() string
	Capabilities() Capabilities
	Run(context.Context, Input, EventSink) (Result, error)
}

type MemorySink struct{ Events []Event }

func (s *MemorySink) Emit(_ context.Context, e Event) error {
	s.Events = append(s.Events, e)
	return nil
}
