package process

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"
)

var ErrOutputLimit = errors.New("process output limit exceeded")
var ErrGracefulTimeout = errors.New("process termination grace period exceeded")

type Spec struct {
	Name           string
	Args           []string
	Dir            string
	Env            []string
	Stdout         io.Writer
	Stderr         io.Writer
	MaxOutputBytes int64
	TerminateGrace time.Duration
}
type Result struct {
	ExitCode                int
	Err                     error
	StdoutTail, StderrTail  []byte
	TimedOut, OutputLimited bool
}

type boundedWriter struct {
	mu      sync.Mutex
	dst     io.Writer
	limit   int64
	written int64
	tail    bytes.Buffer
}

func (w *boundedWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.limit > 0 && w.written+int64(len(p)) > w.limit {
		return 0, ErrOutputLimit
	}
	w.written += int64(len(p))
	if w.dst != nil {
		if _, err := w.dst.Write(p); err != nil {
			return 0, err
		}
	}
	const tailLimit = 64 << 10
	if len(p) >= tailLimit {
		w.tail.Reset()
		w.tail.Write(p[len(p)-tailLimit:])
	} else {
		w.tail.Write(p)
		if w.tail.Len() > tailLimit {
			v := w.tail.Bytes()
			w.tail.Reset()
			w.tail.Write(v[len(v)-tailLimit:])
		}
	}
	return len(p), nil
}
func (w *boundedWriter) Tail() []byte {
	w.mu.Lock()
	defer w.mu.Unlock()
	return append([]byte(nil), w.tail.Bytes()...)
}

func Run(ctx context.Context, spec Spec) Result {
	if spec.Name == "" {
		return Result{ExitCode: -1, Err: errors.New("process name is empty")}
	}
	if spec.TerminateGrace <= 0 {
		spec.TerminateGrace = 5 * time.Second
	}
	cmd := exec.Command(spec.Name, spec.Args...)
	cmd.Dir = spec.Dir
	cmd.Env = spec.Env
	if runtime.GOOS != "windows" {
		cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	}
	stdout := &boundedWriter{dst: spec.Stdout, limit: spec.MaxOutputBytes}
	stderr := &boundedWriter{dst: spec.Stderr, limit: spec.MaxOutputBytes}
	cmd.Stdout = stdout
	cmd.Stderr = stderr
	if err := cmd.Start(); err != nil {
		return Result{ExitCode: -1, Err: err}
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	select {
	case err := <-done:
		return resultFrom(err, stdout, stderr, false, false)
	case <-ctx.Done():
		terminate(cmd)
		timer := time.NewTimer(spec.TerminateGrace)
		defer timer.Stop()
		select {
		case err := <-done:
			return resultFrom(err, stdout, stderr, true, false)
		case <-timer.C:
			kill(cmd)
			err := <-done
			return resultFrom(err, stdout, stderr, true, false)
		}
	}
}
func resultFrom(err error, out, errout *boundedWriter, timed, outLimited bool) Result {
	r := Result{Err: err, StdoutTail: out.Tail(), StderrTail: errout.Tail(), TimedOut: timed, OutputLimited: outLimited}
	if errors.Is(err, ErrOutputLimit) {
		r.OutputLimited = true
	}
	var ee *exec.ExitError
	if errors.As(err, &ee) {
		r.ExitCode = ee.ExitCode()
	} else if err == nil {
		r.ExitCode = 0
	} else {
		r.ExitCode = -1
	}
	return r
}
func terminate(cmd *exec.Cmd) {
	if cmd.Process == nil {
		return
	}
	if runtime.GOOS != "windows" {
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGTERM)
	} else {
		_ = cmd.Process.Kill()
	}
}
func kill(cmd *exec.Cmd) {
	if cmd.Process == nil {
		return
	}
	if runtime.GOOS != "windows" {
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
	} else {
		_ = cmd.Process.Kill()
	}
}

// StreamLines turns an output file/pipe into bounded lines without retaining the stream.
func StreamLines(r io.Reader, maxLine int, fn func([]byte) error) error {
	if maxLine <= 0 {
		maxLine = 16 << 20
	}
	s := bufio.NewScanner(r)
	s.Buffer(make([]byte, 64<<10), maxLine)
	for s.Scan() {
		if err := fn(append([]byte(nil), s.Bytes()...)); err != nil {
			return err
		}
	}
	return s.Err()
}
func TailText(v []byte) string { return strings.TrimSpace(string(v)) }

var _ = fmt.Sprintf
var _ = os.ErrClosed
