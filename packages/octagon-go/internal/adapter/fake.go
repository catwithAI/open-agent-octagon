package adapter

import (
	"context"
	"errors"
)

type Fake struct{}

func (Fake) Name() string { return "fake" }
func (Fake) Capabilities() Capabilities {
	return Capabilities{Name: "fake", Streaming: true, SupportsCancel: true, ExecutionLocus: "in-process"}
}
func (Fake) Run(ctx context.Context, in Input, sink EventSink) (Result, error) {
	if in.AttemptID == "" {
		return Result{Status: "failed", ErrorCode: "invalid_attempt"}, errors.New("attempt id is required")
	}
	events := []Event{{AttemptID: in.AttemptID, Type: "attempt.started", Producer: "fake", Payload: map[string]any{"run_id": in.RunID}}, {AttemptID: in.AttemptID, Type: "assistant.message", Producer: "fake", Payload: map[string]any{"text": "fake result"}}, {AttemptID: in.AttemptID, Type: "attempt.completed", Producer: "fake", Payload: map[string]any{"status": "completed"}}}
	for _, event := range events {
		if err := ctx.Err(); err != nil {
			return Result{AttemptID: in.AttemptID, Status: "cancelled", ErrorCode: "cancelled", EventCount: int64(len(events))}, err
		}
		if err := sink.Emit(ctx, event); err != nil {
			return Result{AttemptID: in.AttemptID, Status: "failed", ErrorCode: "event_sink_error", EventCount: int64(len(events))}, err
		}
	}
	return Result{AttemptID: in.AttemptID, Status: "completed", EventCount: int64(len(events)), TokenUsage: map[string]int64{"input": 0, "output": 0}}, nil
}
