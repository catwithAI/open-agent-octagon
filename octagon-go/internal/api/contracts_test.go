package api

import (
	"context"
	"database/sql"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/catwithAI/open-agent-octagon-go/internal/contracts"
	"github.com/catwithAI/open-agent-octagon-go/internal/repository"
	_ "modernc.org/sqlite"
)

const apiRunSpecBody = `{
  "schema_version": "octagon-run-spec-v1",
  "run_id": "run_20261218_001",
  "target": {
    "agent": "blade-agent",
    "model": "qianwen/qwen3.8-max",
    "policy_mode": "eval_unrestricted"
  },
  "env_ref": {
    "name": "gdpval-prepaid-amortization-official",
    "version": "git:a1b2c3d",
    "task_ids": ["task_001"]
  },
  "assets": [
    {
      "kind": "skill",
      "source": "blade-hub",
      "asset_id": "finance-amortization",
      "snapshot_hash": "sha256:9f86d081"
    }
  ],
  "budget": {
    "timeout_seconds": 900,
    "max_cost_usd": 2.0,
    "repeats": 1
  },
  "baseline_verdict_id": "vrd_20261210_baseline",
  "metadata": {"caller": "blade-agent-ci"}
}`

func newContractServer(t *testing.T) (*Server, *repository.DB, string) {
	t.Helper()
	dir := t.TempDir()
	dbPath := filepath.Join(dir, "octagon.db")
	repo, err := repository.OpenOrCreate(dbPath)
	if err != nil {
		t.Fatalf("OpenOrCreate: %v", err)
	}
	t.Cleanup(func() { _ = repo.Close() })
	return NewWithRepositoryAndData("contract-test", repo, dir), repo, dbPath
}

func doJSON(t *testing.T, server *Server, method, target, body string) *httptest.ResponseRecorder {
	t.Helper()
	var req *http.Request
	if body == "" {
		req = httptest.NewRequest(method, target, nil)
	} else {
		req = httptest.NewRequest(method, target, strings.NewReader(body))
		req.Header.Set("Content-Type", "application/json")
	}
	res := httptest.NewRecorder()
	server.Handler().ServeHTTP(res, req)
	return res
}

func strictEvidence(t *testing.T, body []byte) contracts.EvidenceBundle {
	t.Helper()
	var bundle contracts.EvidenceBundle
	dec := json.NewDecoder(strings.NewReader(string(body)))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&bundle); err != nil {
		t.Fatalf("evidence strict decode: %v body=%s", err, body)
	}
	if err := contracts.ValidateEvidenceBundle(bundle); err != nil {
		t.Fatalf("evidence contract validation: %v body=%s", err, body)
	}
	return bundle
}

func strictVerdict(t *testing.T, body []byte) contracts.Verdict {
	t.Helper()
	var verdict contracts.Verdict
	dec := json.NewDecoder(strings.NewReader(string(body)))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&verdict); err != nil {
		t.Fatalf("verdict strict decode: %v body=%s", err, body)
	}
	if err := contracts.ValidateVerdict(verdict); err != nil {
		t.Fatalf("verdict contract validation: %v body=%s", err, body)
	}
	return verdict
}

func TestContractRunEndToEnd(t *testing.T) {
	server, _, _ := newContractServer(t)

	res := doJSON(t, server, http.MethodPost, "/api/v1/runs", apiRunSpecBody)
	if res.Code != http.StatusCreated && res.Code != http.StatusOK {
		t.Fatalf("POST /api/v1/runs status=%d body=%s", res.Code, res.Body.String())
	}
	var created struct {
		RunID      string   `json:"run_id"`
		AttemptIDs []string `json:"attempt_ids"`
		Status     string   `json:"status"`
	}
	if err := json.Unmarshal(res.Body.Bytes(), &created); err != nil {
		t.Fatalf("decode create response: %v body=%s", err, res.Body.String())
	}
	if created.RunID != "run_20261218_001" || len(created.AttemptIDs) != 1 || created.Status != "completed" {
		t.Fatalf("unexpected create response: %+v", created)
	}
	attemptID := created.AttemptIDs[0]

	evidenceRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+attemptID+"/evidence", "")
	if evidenceRes.Code != http.StatusOK {
		t.Fatalf("GET evidence status=%d body=%s", evidenceRes.Code, evidenceRes.Body.String())
	}
	bundle := strictEvidence(t, evidenceRes.Body.Bytes())
	if bundle.SchemaVersion != "octagon-evidence-bundle-v1" ||
		bundle.AttemptID != attemptID ||
		bundle.RunID != "run_20261218_001" ||
		bundle.ExecutionStatus != "completed" ||
		bundle.FailureKind != nil {
		t.Fatalf("unexpected evidence bundle: %+v", bundle)
	}
	if bundle.Provenance.Agent == nil || *bundle.Provenance.Agent != "blade-agent" ||
		bundle.Provenance.ModelDeclared == nil || *bundle.Provenance.ModelDeclared != "qianwen/qwen3.8-max" {
		t.Fatalf("unexpected provenance: %+v", bundle.Provenance)
	}
	if bundle.Evidence.WireSummary.Coverage != "none" {
		t.Fatalf("uncollected wire coverage must be none, got %q", bundle.Evidence.WireSummary.Coverage)
	}
	if bundle.Evidence.WireSummary.SecurityEvents == nil {
		t.Fatal("security_events must serialize as []")
	}

	verdictRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+attemptID+"/verdict", "")
	if verdictRes.Code != http.StatusOK {
		t.Fatalf("GET verdict status=%d body=%s", verdictRes.Code, verdictRes.Body.String())
	}
	verdict := strictVerdict(t, verdictRes.Body.Bytes())
	// Fake runs without a scorer produce no scores and must not silently pass.
	if verdict.SchemaVersion != "octagon-verdict-v1" ||
		verdict.VerdictID != "vrd_"+attemptID ||
		verdict.AttemptID != attemptID ||
		verdict.Decision != "infra_error" {
		t.Fatalf("unexpected verdict: %+v", verdict)
	}
	if len(verdict.HardGates) == 0 || verdict.HardGates[0].ID != "execution_completed" || verdict.HardGates[0].Status != "passed" {
		t.Fatalf("unexpected hard gates: %+v", verdict.HardGates)
	}
	if verdict.SoftFindings == nil || verdict.RequestedChanges == nil || verdict.DiffVsBaseline != nil {
		t.Fatalf("unexpected optional verdict fields: %+v", verdict)
	}
	if verdict.ReplayCmd != "octagon replay --verdict vrd_"+attemptID {
		t.Fatalf("replay_cmd=%q", verdict.ReplayCmd)
	}

	// Read-only routes must be idempotent across repeated calls.
	evidenceAgain := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+attemptID+"/evidence", "")
	verdictAgain := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+attemptID+"/verdict", "")
	if evidenceAgain.Body.String() != evidenceRes.Body.String() {
		t.Fatal("evidence endpoint is not idempotent")
	}
	if verdictAgain.Body.String() != verdictRes.Body.String() {
		t.Fatal("verdict endpoint is not idempotent")
	}
}

func TestContractCreateRunRejectsInvalidRunSpec(t *testing.T) {
	server, _, _ := newContractServer(t)
	cases := []string{
		`{`,
		`{"schema_version":"octagon-run-spec-v2"}`,
		strings.Replace(apiRunSpecBody, `"policy_mode": "eval_unrestricted"`, `"policy_mode": "unsafe"`, 1),
		strings.Replace(apiRunSpecBody, `"repeats": 1`, `"repeats": 0`, 1),
		strings.Replace(apiRunSpecBody, `"run_id"`, `"unexpected_field": true, "run_id"`, 1),
	}
	for i, body := range cases {
		res := doJSON(t, server, http.MethodPost, "/api/v1/runs", body)
		if res.Code != http.StatusBadRequest {
			t.Fatalf("case %d status=%d body=%s", i, res.Code, res.Body.String())
		}
		if !strings.Contains(res.Body.String(), `"error_code":"invalid_run_spec"`) {
			t.Fatalf("case %d missing invalid_run_spec code: %s", i, res.Body.String())
		}
	}
}

func TestContractNotFound(t *testing.T) {
	server, _, _ := newContractServer(t)
	for _, path := range []string{
		"/api/v1/attempts/att_missing/evidence",
		"/api/v1/attempts/att_missing/verdict",
	} {
		res := doJSON(t, server, http.MethodGet, path, "")
		if res.Code != http.StatusNotFound {
			t.Fatalf("GET %s status=%d body=%s", path, res.Code, res.Body.String())
		}
	}
}

func TestContractInfraErrorIsNotBlock(t *testing.T) {
	server, repo, _ := newContractServer(t)
	cases := []struct {
		id          string
		status      string
		failureKind string
	}{
		{id: "att_infra_kind", status: "failed", failureKind: "infra"},
		{id: "att_infra_status", status: "blade_service_unavailable", failureKind: ""},
	}
	for _, tc := range cases {
		if err := repo.InsertAttempt(context.Background(), repository.AttemptInsert{
			ID:                   tc.id,
			RunID:                "run_infra",
			TaskID:               "task_001",
			EnvName:              "env",
			AgentName:            "blade-agent",
			Model:                "qwen3.8-max",
			Status:               tc.status,
			ExecutionStatus:      "failed",
			ScoringStatus:        "not_ready",
			FailureKind:          tc.failureKind,
			ModelIntegrityStatus: "not_observed",
			CreatedAt:            "2026-12-18T00:00:00Z",
			StartedAt:            "2026-12-18T00:00:00Z",
			EndedAt:              "2026-12-18T00:00:01Z",
		}); err != nil {
			t.Fatalf("seed %s: %v", tc.id, err)
		}
		res := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+tc.id+"/verdict", "")
		if res.Code != http.StatusOK {
			t.Fatalf("%s verdict status=%d body=%s", tc.id, res.Code, res.Body.String())
		}
		verdict := strictVerdict(t, res.Body.Bytes())
		if verdict.Decision != "infra_error" {
			t.Fatalf("%s decision=%q (must be infra_error, never block) body=%s", tc.id, verdict.Decision, res.Body.String())
		}
		if !strings.HasPrefix(verdict.DecisionReason, "Infrastructure failure") {
			t.Fatalf("%s reason=%q", tc.id, verdict.DecisionReason)
		}
		evidenceRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+tc.id+"/evidence", "")
		if evidenceRes.Code != http.StatusOK {
			t.Fatalf("%s evidence status=%d body=%s", tc.id, evidenceRes.Code, evidenceRes.Body.String())
		}
		bundle := strictEvidence(t, evidenceRes.Body.Bytes())
		if bundle.FailureKind == nil || *bundle.FailureKind != "infra" {
			t.Fatalf("%s failure_kind=%v", tc.id, bundle.FailureKind)
		}
	}
}

func TestContractLegacySeededAttemptProjection(t *testing.T) {
	server, repo, dbPath := newContractServer(t)
	if err := repo.InsertAttempt(context.Background(), repository.AttemptInsert{
		ID:                   "att_seeded",
		RunID:                "run_seeded",
		TaskID:               "task_seeded",
		EnvName:              "env",
		AgentName:            "blade-agent",
		Model:                "qwen3.8-max",
		Status:               "completed",
		ExecutionStatus:      "completed",
		ScoringStatus:        "done",
		ModelIntegrityStatus: "verified",
		TokenUsageJSON:       `{"prompt_tokens":15,"completion_tokens":5}`,
		DurationMS:           1500,
		EventCount:           2,
		CreatedAt:            "2026-12-18T00:00:00Z",
		StartedAt:            "2026-12-18T00:00:00Z",
		EndedAt:              "2026-12-18T00:00:01.5Z",
	}); err != nil {
		t.Fatal(err)
	}
	raw, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer raw.Close()
	if _, err := raw.Exec(`UPDATE attempts SET score_total=85 WHERE id='att_seeded'`); err != nil {
		t.Fatal(err)
	}
	evidenceRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/att_seeded/evidence", "")
	if evidenceRes.Code != http.StatusOK {
		t.Fatalf("evidence status=%d body=%s", evidenceRes.Code, evidenceRes.Body.String())
	}
	bundle := strictEvidence(t, evidenceRes.Body.Bytes())
	if bundle.ExecutionStatus != "completed" || bundle.FailureKind != nil {
		t.Fatalf("unexpected bundle: %+v", bundle)
	}
	if bundle.Provenance.Agent == nil || *bundle.Provenance.Agent != "blade-agent" {
		t.Fatalf("agent projection failed: %+v", bundle.Provenance)
	}
	if bundle.Cost.PromptTokens == nil || *bundle.Cost.PromptTokens != 15 ||
		bundle.Cost.CompletionTokens == nil || *bundle.Cost.CompletionTokens != 5 ||
		bundle.Cost.DurationSeconds == nil || *bundle.Cost.DurationSeconds != 1.5 {
		t.Fatalf("cost projection failed: %+v", bundle.Cost)
	}
	verdictRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/att_seeded/verdict", "")
	if verdictRes.Code != http.StatusOK {
		t.Fatalf("verdict status=%d body=%s", verdictRes.Code, verdictRes.Body.String())
	}
	verdict := strictVerdict(t, verdictRes.Body.Bytes())
	if verdict.Decision != "pass" {
		t.Fatalf("seeded completed attempt should pass: %+v", verdict)
	}
}

func TestContractMissingScoresReturnInfraError(t *testing.T) {
	server, repo, _ := newContractServer(t)
	cases := []struct {
		id            string
		scoringStatus string
		failureKind   string
	}{
		{id: "att_missing_score", scoringStatus: "not_ready"},
		{id: "att_scoring_failed", scoringStatus: "scoring_failed", failureKind: "scoring"},
		{id: "att_scoring_timeout", scoringStatus: "timed_out"},
	}
	for _, tc := range cases {
		if err := repo.InsertAttempt(context.Background(), repository.AttemptInsert{
			ID:                   tc.id,
			RunID:                "run_missing_scores",
			TaskID:               "task_1",
			EnvName:              "env",
			AgentName:            "blade-agent",
			Model:                "qwen3.8-max",
			Status:               "completed",
			ExecutionStatus:      "completed",
			ScoringStatus:        tc.scoringStatus,
			FailureKind:          tc.failureKind,
			ModelIntegrityStatus: "verified",
			CreatedAt:            "2026-12-18T00:00:00Z",
		}); err != nil {
			t.Fatal(err)
		}
		evRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+tc.id+"/evidence", "")
		if evRes.Code != http.StatusOK {
			t.Fatalf("%s evidence status=%d body=%s", tc.id, evRes.Code, evRes.Body.String())
		}
		bundle := strictEvidence(t, evRes.Body.Bytes())
		if bundle.FailureKind == nil || *bundle.FailureKind != "infra" {
			t.Fatalf("%s expected failure_kind=infra, got %+v", tc.id, bundle.FailureKind)
		}
		vRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+tc.id+"/verdict", "")
		if vRes.Code != http.StatusOK {
			t.Fatalf("%s verdict status=%d body=%s", tc.id, vRes.Code, vRes.Body.String())
		}
		verdict := strictVerdict(t, vRes.Body.Bytes())
		if verdict.Decision != "infra_error" {
			t.Fatalf("%s expected decision=infra_error, got %q", tc.id, verdict.Decision)
		}
	}
}

func TestContractInProgressReturnsInfraErrorNotBlock(t *testing.T) {
	server, repo, _ := newContractServer(t)
	cases := []struct {
		id            string
		status        string
		scoringStatus string
	}{
		{id: "att_running", status: "running", scoringStatus: "not_ready"},
		{id: "att_scoring", status: "scoring", scoringStatus: "running"},
		{id: "att_done_scoring_queued", status: "completed", scoringStatus: "queued"},
	}
	for _, tc := range cases {
		if err := repo.InsertAttempt(context.Background(), repository.AttemptInsert{
			ID:                   tc.id,
			RunID:                "run_in_progress",
			TaskID:               "task_1",
			EnvName:              "env",
			AgentName:            "blade-agent",
			Model:                "qwen3.8-max",
			Status:               tc.status,
			ExecutionStatus:      tc.status,
			ScoringStatus:        tc.scoringStatus,
			ModelIntegrityStatus: "not_observed",
			CreatedAt:            "2026-12-18T00:00:00Z",
		}); err != nil {
			t.Fatal(err)
		}
		evRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+tc.id+"/evidence", "")
		bundle := strictEvidence(t, evRes.Body.Bytes())
		if bundle.FailureKind == nil || *bundle.FailureKind != "infra" {
			t.Fatalf("%s expected failure_kind=infra, got %+v", tc.id, bundle.FailureKind)
		}
		vRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+tc.id+"/verdict", "")
		verdict := strictVerdict(t, vRes.Body.Bytes())
		if verdict.Decision != "infra_error" {
			t.Fatalf("%s expected decision=infra_error, got %q", tc.id, verdict.Decision)
		}
		if !strings.Contains(verdict.DecisionReason, "attempt_not_finished") {
			t.Fatalf("%s expected attempt_not_finished reason, got %q", tc.id, verdict.DecisionReason)
		}
	}
}

func TestContractSecurityAndModelIntegrityBeatScoringFailure(t *testing.T) {
	server, repo, dbPath := newContractServer(t)
	dataDir := filepath.Dir(dbPath)

	cases := []struct {
		id             string
		status         string
		scoringStatus  string
		failureKind    string
		modelIntegrity string
		writeSecEvent  bool
	}{
		{
			id:             "att_sec_and_scoring_fail",
			status:         "completed",
			scoringStatus:  "scoring_failed",
			failureKind:    "scoring",
			modelIntegrity: "verified",
			writeSecEvent:  true,
		},
		{
			id:             "att_model_swap_and_scoring_fail",
			status:         "completed",
			scoringStatus:  "scoring_failed",
			failureKind:    "scoring",
			modelIntegrity: "violated",
		},
	}
	for _, tc := range cases {
		if err := repo.InsertAttempt(context.Background(), repository.AttemptInsert{
			ID:                   tc.id,
			RunID:                "run_precedence",
			TaskID:               "task_1",
			EnvName:              "env",
			AgentName:            "blade-agent",
			Model:                "qwen3.8-max",
			Status:               tc.status,
			ExecutionStatus:      "completed",
			ScoringStatus:        tc.scoringStatus,
			FailureKind:          tc.failureKind,
			ModelIntegrityStatus: tc.modelIntegrity,
			CreatedAt:            "2026-12-18T00:00:00Z",
		}); err != nil {
			t.Fatal(err)
		}
		if tc.writeSecEvent {
			attemptDir := filepath.Join(dataDir, "attempts", tc.id)
			if err := os.MkdirAll(attemptDir, 0o755); err != nil {
				t.Fatal(err)
			}
			eventLine := `{"severity":"critical","phase":"executed","category":"exfiltration","rule_id":"sec-001"}` + "\n"
			if err := os.WriteFile(filepath.Join(attemptDir, "security_events.jsonl"), []byte(eventLine), 0o644); err != nil {
				t.Fatal(err)
			}
		}
		evRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+tc.id+"/evidence", "")
		bundle := strictEvidence(t, evRes.Body.Bytes())
		if bundle.FailureKind != nil && *bundle.FailureKind == "infra" {
			t.Fatalf("%s must not map to failure_kind=infra", tc.id)
		}
		vRes := doJSON(t, server, http.MethodGet, "/api/v1/attempts/"+tc.id+"/verdict", "")
		verdict := strictVerdict(t, vRes.Body.Bytes())
		if verdict.Decision != "block" {
			t.Fatalf("%s expected decision=block, got %q (%s)", tc.id, verdict.Decision, verdict.DecisionReason)
		}
	}
}

func TestContractBlockDecisionFromFailedGate(t *testing.T) {
	server, repo, dbPath := newContractServer(t)
	if err := repo.InsertAttempt(context.Background(), repository.AttemptInsert{
		ID:                   "att_block",
		RunID:                "run_block",
		TaskID:               "task_001",
		EnvName:              "env",
		AgentName:            "blade-agent",
		Status:               "completed",
		ExecutionStatus:      "completed",
		ScoringStatus:        "done",
		ModelIntegrityStatus: "verified",
		TokenUsageJSON:       `{}`,
		CreatedAt:            "2026-12-18T00:00:00Z",
		StartedAt:            "2026-12-18T00:00:00Z",
		EndedAt:              "2026-12-18T00:00:01Z",
	}); err != nil {
		t.Fatal(err)
	}
	raw, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := raw.Exec(`UPDATE attempts SET score_total=40 WHERE id='att_block'`); err != nil {
		raw.Close()
		t.Fatal(err)
	}
	if err := raw.Close(); err != nil {
		t.Fatal(err)
	}
	res := doJSON(t, server, http.MethodGet, "/api/v1/attempts/att_block/verdict", "")
	if res.Code != http.StatusOK {
		t.Fatalf("verdict status=%d body=%s", res.Code, res.Body.String())
	}
	verdict := strictVerdict(t, res.Body.Bytes())
	if verdict.Decision != "block" {
		t.Fatalf("decision=%q body=%s", verdict.Decision, res.Body.String())
	}
	if !strings.Contains(verdict.DecisionReason, "score_total_threshold") {
		t.Fatalf("reason=%q", verdict.DecisionReason)
	}
}
