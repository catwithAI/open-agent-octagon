package repository

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"path/filepath"
	"time"

	_ "modernc.org/sqlite"
)

var ErrSchemaMismatch = errors.New("octagon sqlite schema mismatch")

type DB struct{ db *sql.DB }

type Task struct {
	ID, EnvName, Prompt, ContextJSON, ConstraintsJSON, Source, CreatedAt string
	TimeoutSeconds                                                       int
}
type Score struct {
	ID                           int64
	AttemptID, Dimension, Detail string
	Value                        int
	ScoredAt, ManifestRef        sql.NullString
}

type Attempt struct {
	ID, RunID, TaskID, EnvName, AgentName, Status, ExecutionStatus, ScoringStatus string
	ScoreTotal                                                                    *int
	EventCount                                                                    int64
	CreatedAt, StartedAt, EndedAt                                                 sql.NullString
}
type Run struct {
	ID, TaskID, EnvName, Status, CompareMode string
	CreatedAt, StartedAt, EndedAt            sql.NullString
}
type Page[T any] struct {
	Items      []T
	NextCursor string
}

func Open(path string) (*DB, error) {
	if path == "" {
		return nil, errors.New("database path is empty")
	}
	dsn := fmt.Sprintf("file:%s?_pragma=busy_timeout(5000)&_pragma=journal_mode(WAL)&_pragma=foreign_keys(1)", filepath.Clean(path))
	conn, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, err
	}
	conn.SetMaxOpenConns(4)
	conn.SetMaxIdleConns(2)
	conn.SetConnMaxLifetime(30 * time.Minute)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := conn.PingContext(ctx); err != nil {
		conn.Close()
		return nil, err
	}
	result := &DB{db: conn}
	if err := result.CheckSchema(ctx); err != nil {
		conn.Close()
		return nil, err
	}
	return result, nil
}

func (d *DB) Close() error {
	if d == nil || d.db == nil {
		return nil
	}
	return d.db.Close()
}
func (d *DB) CheckSchema(ctx context.Context) error {
	const q = `SELECT name FROM sqlite_master WHERE type='table' AND name IN ('tasks','runs','attempts','scores','scoring_jobs')`
	rows, err := d.db.QueryContext(ctx, q)
	if err != nil {
		return err
	}
	defer rows.Close()
	seen := map[string]bool{}
	for rows.Next() {
		var name string
		if err := rows.Scan(&name); err != nil {
			return err
		}
		seen[name] = true
	}
	if err := rows.Err(); err != nil {
		return err
	}
	for _, required := range []string{"tasks", "runs", "attempts", "scores", "scoring_jobs"} {
		if !seen[required] {
			return fmt.Errorf("%w: missing table %s", ErrSchemaMismatch, required)
		}
	}
	return nil
}

func (d *DB) ListTasks(ctx context.Context, limit, offset int) ([]Task, error) {
	if limit < 1 {
		limit = 50
	}
	if limit > 500 {
		limit = 500
	}
	if offset < 0 {
		offset = 0
	}
	rows, err := d.db.QueryContext(ctx, `SELECT id,env_name,prompt,context_json,constraints_json,timeout_seconds,source,created_at FROM tasks ORDER BY created_at DESC,id LIMIT ? OFFSET ?`, limit, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]Task, 0, limit)
	for rows.Next() {
		var item Task
		if err := rows.Scan(&item.ID, &item.EnvName, &item.Prompt, &item.ContextJSON, &item.ConstraintsJSON, &item.TimeoutSeconds, &item.Source, &item.CreatedAt); err != nil {
			return nil, err
		}
		out = append(out, item)
	}
	return out, rows.Err()
}

func (d *DB) ListRunsOffset(ctx context.Context, limit, offset int) ([]Run, error) {
	if limit < 1 {
		limit = 50
	}
	if limit > 500 {
		limit = 500
	}
	if offset < 0 {
		offset = 0
	}
	rows, err := d.db.QueryContext(ctx, `SELECT id,task_id,env_name,status,compare_mode,created_at,started_at,ended_at FROM runs ORDER BY created_at DESC,id LIMIT ? OFFSET ?`, limit, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]Run, 0, limit)
	for rows.Next() {
		var item Run
		if err := rows.Scan(&item.ID, &item.TaskID, &item.EnvName, &item.Status, &item.CompareMode, &item.CreatedAt, &item.StartedAt, &item.EndedAt); err != nil {
			return nil, err
		}
		out = append(out, item)
	}
	return out, rows.Err()
}

func (d *DB) GetRun(ctx context.Context, id string) (Run, error) {
	var item Run
	err := d.db.QueryRowContext(ctx, `SELECT id,task_id,env_name,status,compare_mode,created_at,started_at,ended_at FROM runs WHERE id=?`, id).Scan(&item.ID, &item.TaskID, &item.EnvName, &item.Status, &item.CompareMode, &item.CreatedAt, &item.StartedAt, &item.EndedAt)
	return item, err
}

func (d *DB) ListScores(ctx context.Context, attemptID string) ([]Score, error) {
	rows, err := d.db.QueryContext(ctx, `SELECT id,attempt_id,dimension,value,detail,scored_at,evaluation_manifest_ref FROM scores WHERE attempt_id=? ORDER BY id`, attemptID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]Score, 0)
	for rows.Next() {
		var item Score
		if err := rows.Scan(&item.ID, &item.AttemptID, &item.Dimension, &item.Value, &item.Detail, &item.ScoredAt, &item.ManifestRef); err != nil {
			return nil, err
		}
		out = append(out, item)
	}
	return out, rows.Err()
}

func (d *DB) ListAttempts(ctx context.Context, runID string, limit int, cursor string) (Page[Attempt], error) {
	if limit < 1 {
		limit = 50
	}
	if limit > 500 {
		limit = 500
	}
	args := []any{runID}
	q := `SELECT id,run_id,task_id,env_name,agent_name,status,execution_status,scoring_status,score_total,event_count,created_at,started_at,ended_at FROM attempts WHERE run_id=?`
	if cursor != "" {
		q += ` AND id>?`
		args = append(args, cursor)
	}
	q += ` ORDER BY id LIMIT ?`
	args = append(args, limit+1)
	rows, err := d.db.QueryContext(ctx, q, args...)
	if err != nil {
		return Page[Attempt]{}, err
	}
	defer rows.Close()
	out := make([]Attempt, 0, limit)
	for rows.Next() {
		var a Attempt
		if err := rows.Scan(&a.ID, &a.RunID, &a.TaskID, &a.EnvName, &a.AgentName, &a.Status, &a.ExecutionStatus, &a.ScoringStatus, &a.ScoreTotal, &a.EventCount, &a.CreatedAt, &a.StartedAt, &a.EndedAt); err != nil {
			return Page[Attempt]{}, err
		}
		out = append(out, a)
	}
	if err := rows.Err(); err != nil {
		return Page[Attempt]{}, err
	}
	page := Page[Attempt]{Items: out}
	if len(out) > limit {
		page.Items = out[:limit]
		page.NextCursor = page.Items[len(page.Items)-1].ID
	}
	return page, nil
}

func (d *DB) ListRuns(ctx context.Context, limit int, cursor string) (Page[Run], error) {
	if limit < 1 {
		limit = 50
	}
	if limit > 500 {
		limit = 500
	}
	args := []any{}
	q := `SELECT id,task_id,env_name,status,compare_mode,created_at,started_at,ended_at FROM runs`
	if cursor != "" {
		q += ` WHERE id>?`
		args = append(args, cursor)
	}
	q += ` ORDER BY id LIMIT ?`
	args = append(args, limit+1)
	rows, err := d.db.QueryContext(ctx, q, args...)
	if err != nil {
		return Page[Run]{}, err
	}
	defer rows.Close()
	out := make([]Run, 0, limit)
	for rows.Next() {
		var r Run
		if err := rows.Scan(&r.ID, &r.TaskID, &r.EnvName, &r.Status, &r.CompareMode, &r.CreatedAt, &r.StartedAt, &r.EndedAt); err != nil {
			return Page[Run]{}, err
		}
		out = append(out, r)
	}
	if err := rows.Err(); err != nil {
		return Page[Run]{}, err
	}
	page := Page[Run]{Items: out}
	if len(out) > limit {
		page.Items = out[:limit]
		page.NextCursor = page.Items[len(page.Items)-1].ID
	}
	return page, nil
}

// RequireAttempt validates ownership before exposing files or score records.
func (d *DB) GetAttempt(ctx context.Context, runID, attemptID string) (Attempt, error) {
	var a Attempt
	err := d.db.QueryRowContext(ctx, `SELECT id,run_id,task_id,env_name,agent_name,status,execution_status,scoring_status,score_total,event_count,created_at,started_at,ended_at FROM attempts WHERE run_id=? AND id=?`, runID, attemptID).Scan(&a.ID, &a.RunID, &a.TaskID, &a.EnvName, &a.AgentName, &a.Status, &a.ExecutionStatus, &a.ScoringStatus, &a.ScoreTotal, &a.EventCount, &a.CreatedAt, &a.StartedAt, &a.EndedAt)
	return a, err
}

func (d *DB) RequireAttempt(ctx context.Context, runID, attemptID string) error {
	var id string
	return d.db.QueryRowContext(ctx, "SELECT id FROM attempts WHERE run_id=? AND id=?", runID, attemptID).Scan(&id)
}

type ScoringJob struct {
	ID, AttemptID, Status, ScorerVersion, LeaseOwner string
	AttemptCount                                     int
	LeaseExpiresAt, ErrorCode, ErrorMessage          sql.NullString
}

var ErrLeaseLost = errors.New("scoring job lease lost")

func (d *DB) ClaimScoringJob(ctx context.Context, owner string, lease time.Duration) (ScoringJob, error) {
	if owner == "" {
		return ScoringJob{}, errors.New("lease owner is empty")
	}
	if lease <= 0 {
		lease = 2 * time.Minute
	}
	tx, err := d.db.BeginTx(ctx, nil)
	if err != nil {
		return ScoringJob{}, err
	}
	defer tx.Rollback()
	var job ScoringJob
	now := time.Now().UTC().Format(time.RFC3339Nano)
	err = tx.QueryRowContext(ctx, `SELECT id,attempt_id,status,scorer_version,COALESCE(lease_owner,''),attempt_count,lease_expires_at,error_code,error_message FROM scoring_jobs WHERE status='queued' OR (status='running' AND lease_expires_at IS NOT NULL AND lease_expires_at<?) ORDER BY created_at LIMIT 1`, now).Scan(&job.ID, &job.AttemptID, &job.Status, &job.ScorerVersion, &job.LeaseOwner, &job.AttemptCount, &job.LeaseExpiresAt, &job.ErrorCode, &job.ErrorMessage)
	if err != nil {
		return ScoringJob{}, err
	}
	expires := time.Now().UTC().Add(lease).Format(time.RFC3339Nano)
	res, err := tx.ExecContext(ctx, `UPDATE scoring_jobs SET status='running',lease_owner=?,lease_expires_at=?,attempt_count=attempt_count+1,started_at=COALESCE(started_at,?),heartbeat_at=? WHERE id=? AND (status='queued' OR (status='running' AND lease_expires_at IS NOT NULL AND lease_expires_at<?))`, owner, expires, now, now, job.ID, now)
	if err != nil {
		return ScoringJob{}, err
	}
	n, _ := res.RowsAffected()
	if n != 1 {
		return ScoringJob{}, ErrLeaseLost
	}
	if err := tx.Commit(); err != nil {
		return ScoringJob{}, err
	}
	job.Status = "running"
	job.LeaseOwner = owner
	job.LeaseExpiresAt = sql.NullString{String: expires, Valid: true}
	job.AttemptCount++
	return job, nil
}

func (d *DB) CompleteScoringJob(ctx context.Context, jobID, owner, status, errorCode, errorMessage string) error {
	if status != "completed" && status != "failed" && status != "cancelled" {
		return errors.New("invalid terminal scoring status")
	}
	res, err := d.db.ExecContext(ctx, `UPDATE scoring_jobs SET status=?,ended_at=?,lease_owner=NULL,lease_expires_at=NULL,error_code=?,error_message=? WHERE id=? AND status='running' AND lease_owner=?`, status, time.Now().UTC().Format(time.RFC3339Nano), errorCode, errorMessage, jobID, owner)
	if err != nil {
		return err
	}
	n, _ := res.RowsAffected()
	if n != 1 {
		return ErrLeaseLost
	}
	return nil
}
