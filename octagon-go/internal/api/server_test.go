package api

import (
	"database/sql"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"

	"github.com/catwithAI/open-agent-octagon-go/internal/repository"
	_ "modernc.org/sqlite"
)

func TestListAttemptsPagination(t *testing.T) {
	path := filepath.Join(t.TempDir(), "octagon.db")
	raw, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	_, err = raw.Exec(`CREATE TABLE tasks(id TEXT); CREATE TABLE runs(id TEXT,task_id TEXT,env_name TEXT,status TEXT,compare_mode TEXT,created_at TEXT,started_at TEXT,ended_at TEXT); CREATE TABLE attempts(id TEXT,run_id TEXT,task_id TEXT,env_name TEXT,agent_name TEXT,status TEXT,execution_status TEXT,scoring_status TEXT,score_total INTEGER,event_count INTEGER,created_at TEXT,started_at TEXT,ended_at TEXT); CREATE TABLE scores(id INTEGER); CREATE TABLE scoring_jobs(id TEXT); INSERT INTO attempts(id,run_id,task_id,env_name,agent_name,status,execution_status,scoring_status,event_count,created_at) VALUES ('a1','r1','t','env','fake','completed','completed','done',1,'now'),('a2','r1','t','env','fake','completed','completed','done',2,'now')`)
	if err != nil {
		t.Fatal(err)
	}
	if err := raw.Close(); err != nil {
		t.Fatal(err)
	}
	repo, err := repository.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer repo.Close()
	req := httptest.NewRequest(http.MethodGet, "/api/runs/r1/attempts?limit=1", nil)
	res := httptest.NewRecorder()
	NewWithRepository("test", repo).Handler().ServeHTTP(res, req)
	if res.Code != http.StatusOK {
		t.Fatalf("status=%d body=%s", res.Code, res.Body.String())
	}
	if got := res.Body.String(); got == "" || !contains(got, `"next_cursor":"a1"`) {
		t.Fatalf("body=%s", got)
	}
}

func contains(value, fragment string) bool {
	for i := 0; i+len(fragment) <= len(value); i++ {
		if value[i:i+len(fragment)] == fragment {
			return true
		}
	}
	return false
}
