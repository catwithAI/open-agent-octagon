package config

import (
	"fmt"
	"os"
	"strconv"
	"time"
)

// Config contains only process-local settings. Database migration and production
// deployment are deliberately outside this package and this refactor scope.
type Config struct {
	ListenAddr           string
	DataPath             string
	MaxActiveAttempts    int
	MaxActiveScoringJobs int
	QueueMaxDepth        int
	PerAttemptMemoryMB   int64
	PerAttemptOutputMB   int64
	EventSegmentBytes    int64
	EventSegmentRecords  int64
	ShutdownTimeout      time.Duration
}

func Load() (Config, error) {
	c := Config{
		ListenAddr:           envString("OCTAGON_GO_LISTEN", ":8100"),
		DataPath:             envString("OCTAGON_DATA_PATH", "./data"),
		MaxActiveAttempts:    envInt("OCTAGON_MAX_ACTIVE_ATTEMPTS", 2),
		MaxActiveScoringJobs: envInt("OCTAGON_MAX_ACTIVE_SCORING_JOBS", 1),
		QueueMaxDepth:        envInt("OCTAGON_QUEUE_MAX_DEPTH", 1000),
		PerAttemptMemoryMB:   envInt64("OCTAGON_PER_ATTEMPT_MEMORY_MB", 768),
		PerAttemptOutputMB:   envInt64("OCTAGON_PER_ATTEMPT_OUTPUT_MB", 512),
		EventSegmentBytes:    envInt64("OCTAGON_EVENT_SEGMENT_BYTES", 8<<20),
		EventSegmentRecords:  envInt64("OCTAGON_EVENT_SEGMENT_RECORDS", 10000),
		ShutdownTimeout:      time.Duration(envInt("OCTAGON_SHUTDOWN_TIMEOUT_SECONDS", 15)) * time.Second,
	}
	if c.MaxActiveAttempts < 1 || c.MaxActiveScoringJobs < 1 || c.QueueMaxDepth < 1 {
		return Config{}, fmt.Errorf("concurrency and queue limits must be positive")
	}
	if c.EventSegmentBytes < 1024 || c.EventSegmentRecords < 1 {
		return Config{}, fmt.Errorf("event segment limits are too small")
	}
	return c, nil
}

func envString(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}

func envInt(key string, fallback int) int {
	value := os.Getenv(key)
	if value == "" {
		return fallback
	}
	parsed, err := strconv.Atoi(value)
	if err != nil {
		return fallback
	}
	return parsed
}

func envInt64(key string, fallback int64) int64 {
	value := os.Getenv(key)
	if value == "" {
		return fallback
	}
	parsed, err := strconv.ParseInt(value, 10, 64)
	if err != nil {
		return fallback
	}
	return parsed
}
