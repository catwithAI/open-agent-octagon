package repository

import (
	"context"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// AttemptInsert carries the fields needed to persist an attempt row into
// either the minimal Octagon schema or the full Python Octagon schema.
// Columns absent from the target database are skipped automatically.
type AttemptInsert struct {
	ID, RunID, TaskID, EnvName, AgentName, Model string
	Status, ExecutionStatus, ScoringStatus       string
	FailureKind                                  string
	ModelIntegrityStatus                         string
	TokenUsageJSON                               string
	DurationMS                                   int64
	EventCount                                   int64
	CreatedAt, StartedAt, EndedAt                string
}

const bootstrapSchema = `
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  env_name TEXT NOT NULL DEFAULT '',
  prompt TEXT NOT NULL DEFAULT '',
  context_json TEXT NOT NULL DEFAULT '{}',
  constraints_json TEXT NOT NULL DEFAULT '{}',
  timeout_seconds INTEGER NOT NULL DEFAULT 600,
  source TEXT NOT NULL DEFAULT 'contract',
  created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  env_name TEXT NOT NULL,
  status TEXT NOT NULL,
  compare_mode TEXT NOT NULL DEFAULT 'multi-agent',
  model TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  ended_at TEXT
);
CREATE TABLE IF NOT EXISTS attempts (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  task_id TEXT NOT NULL,
  env_name TEXT NOT NULL,
  agent_name TEXT NOT NULL DEFAULT 'fake',
  model TEXT,
  status TEXT NOT NULL,
  transport_status TEXT NOT NULL DEFAULT 'unknown',
  env_session_id TEXT NOT NULL DEFAULT '',
  env_token_hash TEXT NOT NULL DEFAULT '',
  external_refs_json TEXT NOT NULL DEFAULT '{}',
  event_count INTEGER NOT NULL DEFAULT 0,
  token_usage_json TEXT NOT NULL DEFAULT '{}',
  cost_estimate REAL,
  duration_ms INTEGER NOT NULL DEFAULT 0,
  score_total INTEGER,
  error_code TEXT,
  error_message TEXT,
  failure_kind TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  ended_at TEXT,
  execution_status TEXT NOT NULL DEFAULT 'queued',
  scoring_status TEXT NOT NULL DEFAULT 'not_ready',
  model_integrity_status TEXT NOT NULL DEFAULT 'not_observed',
  rubric_version TEXT
);
CREATE TABLE IF NOT EXISTS scores (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  attempt_id TEXT NOT NULL,
  dimension TEXT NOT NULL,
  value INTEGER NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  scored_at TEXT,
  evaluation_manifest_ref TEXT
);
CREATE TABLE IF NOT EXISTS scoring_jobs (
  id TEXT PRIMARY KEY,
  attempt_id TEXT,
  status TEXT,
  scorer_version TEXT
);
`

// OpenOrCreate initializes the minimal Octagon schema when the database file
// does not exist yet, then opens it. Existing databases are never migrated.
func OpenOrCreate(path string) (*DB, error) {
	if path == "" {
		return nil, fmt.Errorf("database path is empty")
	}
	if _, err := os.Stat(path); os.IsNotExist(err) {
		if err := os.MkdirAll(filepath.Dir(filepath.Clean(path)), 0o750); err != nil {
			return nil, err
		}
		raw, err := sql.Open("sqlite", filepath.Clean(path))
		if err != nil {
			return nil, err
		}
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if _, err := raw.ExecContext(ctx, bootstrapSchema); err != nil {
			raw.Close()
			return nil, err
		}
		if err := raw.Close(); err != nil {
			return nil, err
		}
	}
	return Open(path)
}

func nullValue(v sql.NullString) any {
	if !v.Valid {
		return nil
	}
	return v.String
}

func nullEmpty(v string) any {
	if v == "" {
		return nil
	}
	return v
}

func (d *DB) tableColumns(ctx context.Context, table string) ([]string, map[string]bool, error) {
	rows, err := d.db.QueryContext(ctx, fmt.Sprintf("PRAGMA table_info(%s)", table))
	if err != nil {
		return nil, nil, err
	}
	defer rows.Close()
	var columns []string
	set := map[string]bool{}
	for rows.Next() {
		var cid, notNull, pk int
		var name, typ string
		var dflt sql.NullString
		if err := rows.Scan(&cid, &name, &typ, &notNull, &dflt, &pk); err != nil {
			return nil, nil, err
		}
		columns = append(columns, name)
		set[name] = true
	}
	return columns, set, rows.Err()
}

func (d *DB) insertRow(ctx context.Context, table, verb string, values map[string]any) error {
	columns, _, err := d.tableColumns(ctx, table)
	if err != nil {
		return err
	}
	var names []string
	var args []any
	for _, col := range columns {
		if value, ok := values[col]; ok {
			names = append(names, col)
			args = append(args, value)
		}
	}
	if len(names) == 0 {
		return fmt.Errorf("table %s has no writable known columns", table)
	}
	placeholders := make([]string, len(names))
	for i := range names {
		placeholders[i] = "?"
	}
	query := fmt.Sprintf("%s INTO %s (%s) VALUES (%s)", verb, table, strings.Join(names, ","), strings.Join(placeholders, ","))
	_, err = d.db.ExecContext(ctx, query, args...)
	return err
}

// EnsureTask inserts a minimal task row when the target schema uses the
// Python foreign keys (runs.task_id / attempts.task_id reference tasks.id).
func (d *DB) EnsureTask(ctx context.Context, id, envName, prompt string) error {
	if id == "" {
		return nil
	}
	values := map[string]any{
		"id":               id,
		"env_name":         envName,
		"prompt":           prompt,
		"context_json":     "{}",
		"constraints_json": "{}",
		"timeout_seconds":  600,
		"source":           "contract",
		"created_at":       time.Now().UTC().Format(time.RFC3339Nano),
	}
	return d.insertRow(ctx, "tasks", "INSERT OR IGNORE", values)
}

// InsertRun persists a run row, skipping columns missing from legacy schemas.
func (d *DB) InsertRun(ctx context.Context, r Run) error {
	compareMode := r.CompareMode
	if compareMode == "" {
		compareMode = "multi-agent"
	}
	createdAt := r.CreatedAt.String
	if !r.CreatedAt.Valid || createdAt == "" {
		createdAt = time.Now().UTC().Format(time.RFC3339Nano)
	}
	values := map[string]any{
		"id":           r.ID,
		"task_id":      r.TaskID,
		"env_name":     r.EnvName,
		"status":       r.Status,
		"compare_mode": compareMode,
		"created_at":   createdAt,
		"started_at":   nullValue(r.StartedAt),
		"ended_at":     nullValue(r.EndedAt),
	}
	return d.insertRow(ctx, "runs", "INSERT", values)
}

// InsertAttempt persists an attempt row across both minimal and full schemas.
func (d *DB) InsertAttempt(ctx context.Context, a AttemptInsert) error {
	scoringStatus := a.ScoringStatus
	if scoringStatus == "" {
		scoringStatus = "not_ready"
	}
	integrity := a.ModelIntegrityStatus
	if integrity == "" {
		integrity = "not_observed"
	}
	tokenUsage := a.TokenUsageJSON
	if tokenUsage == "" {
		tokenUsage = "{}"
	}
	values := map[string]any{
		"id":                     a.ID,
		"run_id":                 a.RunID,
		"task_id":                a.TaskID,
		"env_name":               a.EnvName,
		"agent_name":             a.AgentName,
		"model":                  nullEmpty(a.Model),
		"status":                 a.Status,
		"transport_status":       "completed",
		"env_session_id":         "sess_" + a.ID,
		"env_token_hash":         "sha256:go-kernel",
		"external_refs_json":     "{}",
		"event_count":            a.EventCount,
		"token_usage_json":       tokenUsage,
		"duration_ms":            a.DurationMS,
		"failure_kind":           nullEmpty(a.FailureKind),
		"created_at":             a.CreatedAt,
		"started_at":             nullValue(sql.NullString{String: a.StartedAt, Valid: a.StartedAt != ""}),
		"ended_at":               nullValue(sql.NullString{String: a.EndedAt, Valid: a.EndedAt != ""}),
		"execution_status":       a.ExecutionStatus,
		"scoring_status":         scoringStatus,
		"model_integrity_status": integrity,
	}
	return d.insertRow(ctx, "attempts", "INSERT", values)
}

// GetAttemptByID looks up an attempt without requiring its run id. This is
// what the contract v1 routes (/api/v1/attempts/{id}/...) use.
func (d *DB) GetAttemptByID(ctx context.Context, attemptID string) (Attempt, error) {
	var a Attempt
	err := d.db.QueryRowContext(ctx, `SELECT id,run_id,task_id,env_name,agent_name,status,execution_status,scoring_status,score_total,event_count,created_at,started_at,ended_at FROM attempts WHERE id=?`, attemptID).Scan(&a.ID, &a.RunID, &a.TaskID, &a.EnvName, &a.AgentName, &a.Status, &a.ExecutionStatus, &a.ScoringStatus, &a.ScoreTotal, &a.EventCount, &a.CreatedAt, &a.StartedAt, &a.EndedAt)
	return a, err
}

func (d *DB) queryRowMap(ctx context.Context, query string, args ...any) (map[string]any, error) {
	rows, err := d.db.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	if !rows.Next() {
		if err := rows.Err(); err != nil {
			return nil, err
		}
		return nil, sql.ErrNoRows
	}
	columns, err := rows.Columns()
	if err != nil {
		return nil, err
	}
	values := make([]any, len(columns))
	ptrs := make([]any, len(columns))
	for i := range values {
		ptrs[i] = &values[i]
	}
	if err := rows.Scan(ptrs...); err != nil {
		return nil, err
	}
	out := make(map[string]any, len(columns))
	for i, col := range columns {
		switch v := values[i].(type) {
		case []byte:
			out[col] = string(v)
		default:
			out[col] = v
		}
	}
	return out, nil
}

// GetAttemptRow returns all columns of an attempt row as a map so the projection
// layer can support both legacy minimal schemas and the full Python schema.
func (d *DB) GetAttemptRow(ctx context.Context, attemptID string) (map[string]any, error) {
	return d.queryRowMap(ctx, `SELECT * FROM attempts WHERE id=?`, attemptID)
}

func (d *DB) tableExists(ctx context.Context, name string) (bool, error) {
	var found string
	err := d.db.QueryRowContext(ctx, `SELECT name FROM sqlite_master WHERE type='table' AND name=?`, name).Scan(&found)
	if err == sql.ErrNoRows {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	return true, nil
}

// GetAttemptProvenance returns the attempt_provenance row when the table
// exists (Python schema), otherwise nil, nil.
func (d *DB) GetAttemptProvenance(ctx context.Context, attemptID string) (map[string]any, error) {
	exists, err := d.tableExists(ctx, "attempt_provenance")
	if err != nil || !exists {
		return nil, err
	}
	row, err := d.queryRowMap(ctx, `SELECT * FROM attempt_provenance WHERE attempt_id=?`, attemptID)
	if err == sql.ErrNoRows {
		return nil, nil
	}
	return row, err
}

// GetAttemptLedger returns the attempt-scoped cost ledger row when present.
func (d *DB) GetAttemptLedger(ctx context.Context, attemptID string) (map[string]any, error) {
	exists, err := d.tableExists(ctx, "cost_key_ledgers")
	if err != nil || !exists {
		return nil, err
	}
	row, err := d.queryRowMap(ctx, `SELECT * FROM cost_key_ledgers WHERE scope='attempt' AND scope_id=? LIMIT 1`, attemptID)
	if err == sql.ErrNoRows {
		return nil, nil
	}
	return row, err
}
