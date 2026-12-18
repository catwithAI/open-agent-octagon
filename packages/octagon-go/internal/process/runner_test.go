package process

import (
	"context"
	"errors"
	"os/exec"
	"strings"
	"testing"
	"time"
)

func TestRunCapturesTailAndExit(t *testing.T) {
	r := Run(context.Background(), Spec{Name: "sh", Args: []string{"-c", "printf hello; exit 3"}, TerminateGrace: time.Second})
	if r.ExitCode != 3 || string(r.StdoutTail) != "hello" {
		t.Fatalf("result=%+v", r)
	}
}
func TestRunTimeoutKillsProcess(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Millisecond)
	defer cancel()
	r := Run(ctx, Spec{Name: "sh", Args: []string{"-c", "sleep 5"}, TerminateGrace: time.Second})
	if !r.TimedOut {
		t.Fatalf("result=%+v", r)
	}
}
func TestRunOutputLimit(t *testing.T) {
	r := Run(context.Background(), Spec{Name: "sh", Args: []string{"-c", "printf 123456789"}, MaxOutputBytes: 4, TerminateGrace: time.Second})
	if !r.OutputLimited && !errors.Is(r.Err, ErrOutputLimit) {
		t.Fatalf("result=%+v", r)
	}
}
func TestStreamLines(t *testing.T) {
	var got []string
	err := StreamLines(strings.NewReader("a\nb\n"), 10, func(b []byte) error { got = append(got, string(b)); return nil })
	if err != nil || len(got) != 2 {
		t.Fatal(got, err)
	}
	if _, err := exec.LookPath("sh"); err != nil {
		t.Skip("sh unavailable")
	}
}
