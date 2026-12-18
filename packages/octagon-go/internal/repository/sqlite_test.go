package repository

import (
	"context"
	"database/sql"
	_ "modernc.org/sqlite"
	"path/filepath"
	"testing"
	"time"
)

func TestOpenRejectsMissingSchema(t *testing.T) {
	path := filepath.Join(t.TempDir(), "x.db")
	db, err := Open(path)
	if err == nil {
		db.Close()
		t.Fatal("expected schema error")
	}
}
func TestListAttemptsCursor(t *testing.T) {
	path := filepath.Join(t.TempDir(), "x.db")
	raw, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	schema := `CREATE TABLE tasks(id TEXT);CREATE TABLE runs(id TEXT,task_id TEXT,env_name TEXT,status TEXT,compare_mode TEXT,created_at TEXT,started_at TEXT,ended_at TEXT);CREATE TABLE attempts(id TEXT,run_id TEXT,task_id TEXT,env_name TEXT,agent_name TEXT,status TEXT,execution_status TEXT,scoring_status TEXT,score_total INTEGER,event_count INTEGER,created_at TEXT,started_at TEXT,ended_at TEXT);CREATE TABLE scores(id INTEGER);CREATE TABLE scoring_jobs(id TEXT);`
	if _, err = raw.Exec(schema); err != nil {
		t.Fatal(err)
	}
	raw.Close()
	db, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.db.Exec(`INSERT INTO attempts(id,run_id,task_id,env_name,agent_name,status,execution_status,scoring_status,event_count,created_at) VALUES ('a1','r','t','e','fake','completed','completed','done',1,'now'),('a2','r','t','e','fake','completed','completed','done',2,'now')`)
	if err != nil {
		t.Fatal(err)
	}
	page, err := db.ListAttempts(context.Background(), "r", 1, "")
	if err != nil || len(page.Items) != 1 || page.NextCursor != "a1" {
		t.Fatalf("page=%+v err=%v", page, err)
	}
}

func TestClaimAndCompleteScoringJob(t *testing.T) {
	path := filepath.Join(t.TempDir(), "x.db")
	raw, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	schema := `CREATE TABLE tasks(id TEXT);CREATE TABLE runs(id TEXT,task_id TEXT,env_name TEXT,status TEXT,compare_mode TEXT,created_at TEXT,started_at TEXT,ended_at TEXT);CREATE TABLE attempts(id TEXT,run_id TEXT,task_id TEXT,env_name TEXT,agent_name TEXT,status TEXT,execution_status TEXT,scoring_status TEXT,score_total INTEGER,event_count INTEGER,created_at TEXT,started_at TEXT,ended_at TEXT);CREATE TABLE scores(id INTEGER);CREATE TABLE scoring_jobs(id TEXT,attempt_id TEXT,status TEXT,scorer_version TEXT,scorer_config_json TEXT,input_hash TEXT,created_at TEXT,started_at TEXT,ended_at TEXT,deadline_at TEXT,lease_owner TEXT,lease_expires_at TEXT,heartbeat_at TEXT,attempt_count INTEGER DEFAULT 0,cancel_requested_at TEXT,error_code TEXT,error_message TEXT,UNIQUE(attempt_id,scorer_version));INSERT INTO scoring_jobs(id,attempt_id,status,scorer_version,created_at) VALUES('j1','a1','queued','v1','2020-01-01');`
	if _, err = raw.Exec(schema); err != nil {
		t.Fatal(err)
	}
	raw.Close()
	db, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	job, err := db.ClaimScoringJob(context.Background(), "w1", time.Minute)
	if err != nil || job.ID != "j1" || job.AttemptCount != 1 {
		t.Fatalf("job=%+v err=%v", job, err)
	}
	if err := db.CompleteScoringJob(context.Background(), "j1", "bad", "completed", "", ""); err != ErrLeaseLost {
		t.Fatalf("err=%v", err)
	}
	if err := db.CompleteScoringJob(context.Background(), "j1", "w1", "completed", "", ""); err != nil {
		t.Fatal(err)
	}
}
