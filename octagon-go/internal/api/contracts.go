package api

import (
	"bufio"
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/catwithAI/open-agent-octagon-go/internal/adapter"
	"github.com/catwithAI/open-agent-octagon-go/internal/contracts"
	"github.com/catwithAI/open-agent-octagon-go/internal/events"
	"github.com/catwithAI/open-agent-octagon-go/internal/repository"
)

const contractPassThreshold = 60

// ---------- POST /api/v1/runs ------------------------------------------------

type contractEventSink struct {
	writer *events.Writer
	events []map[string]any
}

func (s *contractEventSink) Emit(_ context.Context, e adapter.Event) error {
	record := map[string]any{
		"attempt_id": e.AttemptID,
		"type":       e.Type,
		"producer":   e.Producer,
		"payload":    e.Payload,
		"timestamp":  time.Now().UTC().Format(time.RFC3339Nano),
	}
	raw, err := json.Marshal(record)
	if err != nil {
		return err
	}
	if s.writer != nil {
		if err := s.writer.Append(raw); err != nil {
			return err
		}
	}
	s.events = append(s.events, record)
	return nil
}

type contractAttemptResult struct {
	attemptID string
	taskID    string
	insert    repository.AttemptInsert
}

func (s *Server) createRun(w http.ResponseWriter, r *http.Request) {
	if s.repo == nil {
		writeError(w, http.StatusServiceUnavailable, "storage_unavailable", "sqlite repository is not configured")
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 4<<20))
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	spec, err := contracts.ParseRunSpec(body)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_run_spec", err.Error())
		return
	}
	runID := spec.RunID
	if strings.TrimSpace(runID) == "" {
		runID = fmt.Sprintf("run_%d", time.Now().UTC().UnixNano())
	}
	if _, err := s.repo.GetRun(r.Context(), runID); err == nil {
		writeError(w, http.StatusConflict, "run_already_exists", "run_id already exists")
		return
	} else if !errors.Is(err, sql.ErrNoRows) {
		writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
		return
	}

	taskIDs := append([]string(nil), spec.EnvRef.TaskIDs...)
	if len(taskIDs) == 0 {
		taskIDs = []string{runID + "_task"}
	}
	repeats := spec.Budget.Repeats
	if repeats < 1 {
		repeats = 1
	}
	safeRunID := sanitizeID(runID)
	runStarted := time.Now().UTC()
	var results []contractAttemptResult
	var attemptIDs []string
	counter := 0
	allCompleted := true
	fake := adapter.Fake{}

	for _, taskID := range taskIDs {
		for repeat := 0; repeat < repeats; repeat++ {
			counter++
			attemptID := fmt.Sprintf("att_%s_%02d", safeRunID, counter)
			dir := s.contractAttemptDir(attemptID)
			if dir != "" {
				if err := os.MkdirAll(dir, 0o750); err != nil {
					writeError(w, http.StatusInternalServerError, "artifact_storage_error", err.Error())
					return
				}
			}
			sink := &contractEventSink{}
			if dir != "" {
				writer, err := events.NewWriter(filepath.Join(dir, "events"), events.Limits{MaxBytes: 8 << 20, MaxRecords: 10000})
				if err != nil {
					writeError(w, http.StatusInternalServerError, "event_storage_error", err.Error())
					return
				}
				sink.writer = writer
			}
			workspace := ""
			if dir != "" {
				workspace = filepath.Join(dir, "workspace_frozen")
				if err := os.MkdirAll(workspace, 0o750); err != nil {
					if sink.writer != nil {
						_ = sink.writer.Close()
					}
					writeError(w, http.StatusInternalServerError, "artifact_storage_error", err.Error())
					return
				}
			}
			runStart := time.Now().UTC()
			result, runErr := fake.Run(r.Context(), adapter.Input{
				AttemptID:      attemptID,
				RunID:          runID,
				TaskID:         taskID,
				Prompt:         fmt.Sprintf("contract run %s task %s", runID, taskID),
				Workspace:      workspace,
				TimeoutSeconds: spec.Budget.TimeoutSeconds,
			}, sink)
			runEnd := time.Now().UTC()
			if sink.writer != nil {
				_ = sink.writer.Close()
			}
			if result.Status == "" {
				result.Status = "failed"
			}
			if runErr != nil && result.ErrorMessage == "" {
				result.ErrorMessage = runErr.Error()
			}
			if result.Status != "completed" {
				allCompleted = false
			}
			failureKind := ""
			switch {
			case result.Status == "cancelled":
				failureKind = "timeout"
			case result.Status != "completed":
				failureKind = "infra"
			}
			if dir != "" {
				_ = writeTrajectoryFile(filepath.Join(dir, "trajectory.atif.json"), runID, attemptID, taskID, result, sink.events, runStart, runEnd)
				_ = writeJSONFile(filepath.Join(workspace, "fake-result.json"), map[string]any{
					"attempt_id": attemptID,
					"run_id":     runID,
					"task_id":    taskID,
					"status":     result.Status,
				})
			}
			bundle := buildCreatedEvidence(spec, runID, attemptID, taskID, result, failureKind, runStart, runEnd, dir, s.version)
			if dir != "" {
				_ = writeJSONFile(filepath.Join(dir, "evidence.json"), bundle)
			}
			tokenUsage := map[string]int64{}
			for k, v := range result.TokenUsage {
				tokenUsage[k] = v
			}
			usageRaw, _ := json.Marshal(tokenUsage)
			durationMS := runEnd.Sub(runStart).Milliseconds()
			if durationMS < 0 {
				durationMS = 0
			}
			integrity := "not_observed"
			if result.Status == "completed" {
				integrity = "verified"
			}
			eventCount := result.EventCount
			if eventCount == 0 {
				eventCount = int64(len(sink.events))
			}
			createdAt := runStart.Format(time.RFC3339Nano)
			results = append(results, contractAttemptResult{
				attemptID: attemptID,
				taskID:    taskID,
				insert: repository.AttemptInsert{
					ID:                   attemptID,
					RunID:                runID,
					TaskID:               taskID,
					EnvName:              spec.EnvRef.Name,
					AgentName:            spec.Target.Agent,
					Model:                spec.Target.Model,
					Status:               result.Status,
					ExecutionStatus:      result.Status,
					ScoringStatus:        "not_ready",
					FailureKind:          failureKind,
					ModelIntegrityStatus: integrity,
					TokenUsageJSON:       string(usageRaw),
					DurationMS:           durationMS,
					EventCount:           eventCount,
					CreatedAt:            createdAt,
					StartedAt:            createdAt,
					EndedAt:              runEnd.Format(time.RFC3339Nano),
				},
			})
			attemptIDs = append(attemptIDs, attemptID)
		}
	}
	if attemptIDs == nil {
		attemptIDs = []string{}
	}
	overallStatus := "completed"
	if !allCompleted {
		overallStatus = "failed"
	}
	for _, taskID := range taskIDs {
		if err := s.repo.EnsureTask(r.Context(), taskID, spec.EnvRef.Name, fmt.Sprintf("contract run %s task %s", runID, taskID)); err != nil {
			writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
			return
		}
	}
	runEnded := time.Now().UTC()
	runCreated := runStarted.Format(time.RFC3339Nano)
	if err := s.repo.InsertRun(r.Context(), repository.Run{
		ID:          runID,
		TaskID:      taskIDs[0],
		EnvName:     spec.EnvRef.Name,
		Status:      overallStatus,
		CompareMode: "multi-agent",
		CreatedAt:   sql.NullString{String: runCreated, Valid: true},
		StartedAt:   sql.NullString{String: runCreated, Valid: true},
		EndedAt:     sql.NullString{String: runEnded.Format(time.RFC3339Nano), Valid: true},
	}); err != nil {
		writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
		return
	}
	for _, result := range results {
		if err := s.repo.InsertAttempt(r.Context(), result.insert); err != nil {
			writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
			return
		}
	}
	writeJSON(w, http.StatusCreated, map[string]any{
		"run_id":      runID,
		"attempt_ids": attemptIDs,
		"status":      overallStatus,
	})
}

// ---------- GET evidence / verdict -------------------------------------------

func (s *Server) getAttemptEvidence(w http.ResponseWriter, r *http.Request) {
	if s.repo == nil {
		writeError(w, http.StatusServiceUnavailable, "storage_unavailable", "sqlite repository is not configured")
		return
	}
	attemptID := r.PathValue("attemptID")
	if !validAttemptID(attemptID) {
		writeError(w, http.StatusBadRequest, "invalid_attempt_id", "invalid attempt id")
		return
	}
	row, err := s.repo.GetAttemptRow(r.Context(), attemptID)
	if errors.Is(err, sql.ErrNoRows) {
		writeError(w, http.StatusNotFound, "attempt_not_found", "attempt not found")
		return
	}
	if err != nil {
		writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
		return
	}
	// Frozen EvidenceBundle takes precedence when present on disk.
	if dir := s.contractAttemptDir(attemptID); dir != "" {
		if data, readErr := os.ReadFile(filepath.Join(dir, "evidence.json")); readErr == nil {
			var bundle contracts.EvidenceBundle
			if json.Unmarshal(data, &bundle) == nil && contracts.ValidateEvidenceBundle(bundle) == nil {
				writeJSON(w, http.StatusOK, bundle)
				return
			}
		}
	}
	bundle, err := s.projectEvidence(r.Context(), attemptID, row)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "evidence_projection_error", err.Error())
		return
	}
	writeJSON(w, http.StatusOK, bundle)
}

func (s *Server) getAttemptVerdict(w http.ResponseWriter, r *http.Request) {
	if s.repo == nil {
		writeError(w, http.StatusServiceUnavailable, "storage_unavailable", "sqlite repository is not configured")
		return
	}
	attemptID := r.PathValue("attemptID")
	if !validAttemptID(attemptID) {
		writeError(w, http.StatusBadRequest, "invalid_attempt_id", "invalid attempt id")
		return
	}
	row, err := s.repo.GetAttemptRow(r.Context(), attemptID)
	if errors.Is(err, sql.ErrNoRows) {
		writeError(w, http.StatusNotFound, "attempt_not_found", "attempt not found")
		return
	}
	if err != nil {
		writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
		return
	}
	baselineID := r.URL.Query().Get("baseline_attempt_id")
	verdict, err := s.buildVerdict(r.Context(), attemptID, row, baselineID)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "verdict_projection_error", err.Error())
		return
	}
	writeJSON(w, http.StatusOK, verdict)
}

// ---------- Evidence projection ---------------------------------------------

func (s *Server) projectEvidence(ctx context.Context, attemptID string, row map[string]any) (contracts.EvidenceBundle, error) {
	executionStatus := rowString(row, "status")
	if executionStatus == "" {
		executionStatus = rowString(row, "execution_status")
	}
	if executionStatus == "" {
		executionStatus = "unknown"
	}
	provenance := s.projectProvenance(ctx, attemptID, row, nil, nil)
	dir := s.contractAttemptDir(attemptID)
	evidence := contracts.EvidencePayload{WireSummary: contracts.WireSummary{
		Coverage:         "none",
		ClaimsChecked:    0,
		UnverifiedClaims: 0,
		SecurityEvents:   []map[string]any{},
	}}
	var securityEvents []map[string]any
	if dir != "" {
		if atif := findAtifFile(dir); atif != "" {
			uri := fileURI(atif)
			evidence.AtifURI = &uri
		}
		if artifacts := findArtifactsDir(dir); artifacts != "" {
			uri := fileURI(artifacts)
			evidence.ArtifactsDir = &uri
			if hash := hashArtifactsDir(artifacts); hash != "" {
				evidence.ArtifactsManifestHash = &hash
			}
		}
		securityEvents = loadSecurityEvents(dir)
		evidence.WireSummary = buildWireSummary(dir, securityEvents)
	}
	scores, err := s.repo.ListScores(ctx, attemptID)
	if err != nil {
		scores = nil
	}
	failureKind := mapFailureKind(row, scores, securityEvents)
	cost := s.projectCost(ctx, attemptID, row)
	bundle := contracts.EvidenceBundle{
		SchemaVersion:   contracts.EvidenceBundleSchemaVersion,
		AttemptID:       attemptID,
		RunID:           rowString(row, "run_id"),
		ExecutionStatus: executionStatus,
		FailureKind:     failureKind,
		Provenance:      provenance,
		Evidence:        evidence,
		Cost:            cost,
	}
	if err := contracts.ValidateEvidenceBundle(bundle); err != nil {
		return contracts.EvidenceBundle{}, err
	}
	return bundle, nil
}

func (s *Server) projectProvenance(ctx context.Context, attemptID string, row map[string]any, evalPlanHash, scorerVersion *string) contracts.ProvenanceSnapshot {
	prov, _ := s.repo.GetAttemptProvenance(ctx, attemptID)
	refs := parseJSONMap(rowString(row, "external_refs_json"))
	integrityRaw := rowString(row, "model_integrity_status")
	if integrityRaw != "" && !validModelIntegrityValue(integrityRaw) {
		integrityRaw = ""
	}
	modelVerified := ""
	if integrityRaw == "verified" {
		modelVerified = firstNonEmpty(rowString(refs, "model_used"), provString(prov, "model_canonical"), rowString(row, "model"))
	} else if integrityRaw == "violated" {
		modelVerified = rowString(refs, "model_used")
	}
	cliVersion := firstNonEmpty(provString(prov, "agent_cli_version"), rowString(refs, "cli_version"), rowString(refs, "agent_cli_version"))
	agent := firstNonEmpty(provString(prov, "agent_name"), rowString(row, "agent_name"))
	taskHash := firstNonEmpty(provString(prov, "task_content_hash"), provString(prov, "task_hash"))
	var provenanceComplete *bool
	if prov != nil {
		if raw, ok := prov["provenance_complete"]; ok && raw != nil {
			if b, okBool := toBool(raw); okBool {
				provenanceComplete = &b
			}
		}
	}
	var integrityPtr *string
	if integrityRaw != "" {
		integrityPtr = &integrityRaw
	}
	return contracts.ProvenanceSnapshot{
		SchemaVersion:      contracts.ProvenanceSchemaVersion,
		EnvDirHash:         optionalString(provString(prov, "env_dir_hash")),
		TaskHash:           optionalString(taskHash),
		InputSnapshotRef:   optionalString(provString(prov, "input_snapshot_ref")),
		Agent:              optionalString(agent),
		AgentCLIVersion:    optionalString(cliVersion),
		ModelDeclared:      optionalString(rowString(row, "model")),
		ModelVerified:      optionalString(modelVerified),
		ModelIntegrity:     integrityPtr,
		TaskID:             optionalString(firstNonEmpty(provString(prov, "task_id"), rowString(row, "task_id"))),
		ModelCanonical:     optionalString(provString(prov, "model_canonical")),
		JudgeModel:         optionalString(provString(prov, "judge_model")),
		JudgePromptVersion: optionalString(provString(prov, "judge_prompt_version")),
		RubricHash:         optionalString(provString(prov, "rubric_hash")),
		RubricVersion:      optionalString(firstNonEmpty(provString(prov, "rubric_version"), rowString(row, "rubric_version"))),
		ManifestRef:        optionalString(provString(prov, "manifest_ref")),
		ProvenanceComplete: provenanceComplete,
		EvalPlanHash:       cloneStringPtr(evalPlanHash),
		ScorerVersion:      cloneStringPtr(scorerVersion),
	}
}

func (s *Server) projectCost(ctx context.Context, attemptID string, row map[string]any) contracts.CostSummary {
	usage := parseJSONMap(rowString(row, "token_usage_json"))
	var promptTokens, completionTokens *int
	if v, ok := toInt(usage["prompt_tokens"]); ok {
		p := int(v)
		promptTokens = &p
	} else if v, ok := toInt(usage["input_tokens"]); ok {
		p := int(v)
		promptTokens = &p
	}
	if v, ok := toInt(usage["completion_tokens"]); ok {
		c := int(v)
		completionTokens = &c
	} else if v, ok := toInt(usage["output_tokens"]); ok {
		c := int(v)
		completionTokens = &c
	}
	ledger, _ := s.repo.GetAttemptLedger(ctx, attemptID)
	if promptTokens == nil && completionTokens == nil && ledger != nil {
		promptTokens, completionTokens = loadActivityTokens(ledger)
	}
	var duration *float64
	if ms, ok := toInt(row["duration_ms"]); ok {
		sec := math.Max(0, float64(ms)/1000.0)
		duration = &sec
	}
	if ledger != nil {
		rawStatus := strings.ToLower(strings.TrimSpace(rowString(ledger, "status")))
		attribution := strings.TrimSpace(rowString(ledger, "attribution_mode"))
		costUSD, costOK := toFloat(ledger["cost_usd"])
		status := "settling"
		var total *float64
		switch {
		case rawStatus == "final" && attribution == "ephemeral_run_key":
			status = "settled"
			if costOK {
				total = &costUSD
			}
		case rawStatus == "pending" || rawStatus == "settling":
			status = "settling"
		case rawStatus == "upper_bound":
			status = "upper_bound"
			if costOK {
				total = &costUSD
			}
		case rawStatus != "":
			status = rawStatus
		}
		return contracts.CostSummary{
			Source:           "upstream_usage",
			Status:           status,
			TotalUSD:         total,
			PromptTokens:     promptTokens,
			CompletionTokens: completionTokens,
			DurationSeconds:  duration,
		}
	}
	if estimate, ok := toFloat(row["cost_usd"]); ok {
		return contracts.CostSummary{
			Source:           "local_estimate",
			Status:           "settling",
			TotalUSD:         &estimate,
			PromptTokens:     promptTokens,
			CompletionTokens: completionTokens,
			DurationSeconds:  duration,
		}
	}
	if estimate, ok := toFloat(row["cost_estimate"]); ok {
		return contracts.CostSummary{
			Source:           "local_estimate",
			Status:           "settling",
			TotalUSD:         &estimate,
			PromptTokens:     promptTokens,
			CompletionTokens: completionTokens,
			DurationSeconds:  duration,
		}
	}
	return contracts.CostSummary{
		Source:           "unknown",
		Status:           "settling",
		TotalUSD:         nil,
		PromptTokens:     promptTokens,
		CompletionTokens: completionTokens,
		DurationSeconds:  duration,
	}
}

// ---------- Verdict projection ----------------------------------------------

func (s *Server) buildVerdict(ctx context.Context, attemptID string, row map[string]any, baselineAttemptID string) (contracts.Verdict, error) {
	dir := s.contractAttemptDir(attemptID)
	atifExists := false
	workspaceExists := false
	if dir != "" {
		atifExists = findAtifFile(dir) != ""
		workspaceExists = findArtifactsDir(dir) != ""
	}
	securityEvents := loadSecurityEvents(dir)
	scores, err := s.repo.ListScores(ctx, attemptID)
	if err != nil {
		// Legacy/minimal schemas may not have the full scores shape.
		scores = nil
	}
	failureKind := mapFailureKind(row, scores, securityEvents)
	hardGates := buildHardGates(row, scores, securityEvents, failureKind, atifExists, workspaceExists)
	var softFindings []contracts.SoftFinding
	softFindings = make([]contracts.SoftFinding, 0)
	for _, score := range scores {
		detail := strings.TrimSpace(score.Detail)
		lowered := strings.ToLower(detail)
		if detail != "" && hasWarnMarker(lowered) {
			dimension := score.Dimension
			if dimension == "" {
				dimension = "score"
			}
			value := float64(score.Value)
			softFindings = append(softFindings, contracts.SoftFinding{
				ID:        "semantic_warning_" + dimension,
				Layer:     "L3",
				Severity:  "warn",
				Detail:    detail,
				ScoreHint: &value,
			})
		}
	}
	var decision, reason string
	if failureKind != nil && *failureKind == "infra" {
		statusLower := strings.ToLower(strings.TrimSpace(rowString(row, "status")))
		code := firstNonEmpty(
			strings.TrimSpace(rowString(row, "scoring_error_code")),
			strings.TrimSpace(rowString(row, "error_code")),
		)
		message := firstNonEmpty(
			strings.TrimSpace(rowString(row, "scoring_error_message")),
			strings.TrimSpace(rowString(row, "error_message")),
		)
		scoringStatus := strings.ToLower(strings.TrimSpace(rowString(row, "scoring_status")))
		parts := []string{"Infrastructure failure"}
		switch {
		case isInProgressStatus(statusLower):
			parts = append(parts, "attempt_not_finished (status="+statusLower+")")
		case isScoringInProgressStatus(scoringStatus):
			parts = append(parts, "attempt_not_finished (scoring_status="+scoringStatus+")")
		case code != "":
			parts = append(parts, code)
		case message != "":
			parts = append(parts, message)
		case isScoringInfraStatus(scoringStatus):
			parts = append(parts, "scoring_status="+scoringStatus)
		case !hasAnyScore(row, scores):
			parts = append(parts, "scoring_missing")
		default:
			status := rowString(row, "status")
			if status == "" {
				status = "unknown"
			}
			parts = append(parts, "status="+status)
		}
		decision = "infra_error"
		reason = strings.Join(parts, ": ")
	} else {
		var failedCertified, failedUncertified []contracts.HardGateResult
		for _, gate := range hardGates {
			if gate.Status == "failed" && gate.ProbeCertified {
				failedCertified = append(failedCertified, gate)
			} else if gate.Status == "failed" {
				failedUncertified = append(failedUncertified, gate)
			}
		}
		switch {
		case len(failedCertified) > 0:
			ids := make([]string, 0, len(failedCertified))
			for _, gate := range failedCertified {
				ids = append(ids, gate.ID)
			}
			decision = "block"
			reason = fmt.Sprintf("%s hard gate failed: %s", failedCertified[0].Layer, strings.Join(ids, ", "))
		case len(failedUncertified) > 0:
			ids := make([]string, 0, len(failedUncertified))
			for _, gate := range failedUncertified {
				ids = append(ids, gate.ID)
			}
			decision = "warn"
			reason = fmt.Sprintf("Hard gate failed without probe certification: %s", strings.Join(ids, ", "))
		case len(softFindings) > 0:
			ids := make([]string, 0, len(softFindings))
			for _, finding := range softFindings {
				ids = append(ids, finding.ID)
			}
			decision = "warn"
			reason = fmt.Sprintf("L3 soft finding warning: %s", strings.Join(ids, ", "))
		default:
			decision = "pass"
			reason = "All hard gates passed"
		}
	}

	provenance := s.projectProvenance(ctx, attemptID, row, nil, nil)
	if dir != "" {
		if data, readErr := os.ReadFile(filepath.Join(dir, "evidence.json")); readErr == nil {
			var bundle contracts.EvidenceBundle
			if json.Unmarshal(data, &bundle) == nil && contracts.ValidateEvidenceBundle(bundle) == nil {
				provenance = bundle.Provenance
			}
		}
	}
	var evalPlanHash string
	if provenance.ManifestRef != nil {
		evalPlanHash = *provenance.ManifestRef
	}
	if evalPlanHash == "" {
		for _, score := range scores {
			if score.ManifestRef.Valid && score.ManifestRef.String != "" {
				evalPlanHash = score.ManifestRef.String
				break
			}
		}
	}
	if evalPlanHash != "" {
		provenance.EvalPlanHash = &evalPlanHash
	}
	scorerVersion := ""
	if provenance.RubricVersion != nil {
		scorerVersion = *provenance.RubricVersion
	}
	if scorerVersion == "" {
		scorerVersion = rowString(row, "rubric_version")
	}
	if scorerVersion != "" {
		provenance.ScorerVersion = &scorerVersion
	}
	provenance.SchemaVersion = contracts.ProvenanceSchemaVersion

	var diff *contracts.BaselineDiff
	if strings.TrimSpace(baselineAttemptID) != "" {
		diff = s.buildBaselineDiff(ctx, attemptID, row, hardGates, baselineAttemptID)
	}
	requestedChanges := make([]contracts.RequestedChangeItem, 0)
	verdict := contracts.Verdict{
		SchemaVersion:    contracts.VerdictSchemaVersion,
		VerdictID:        "vrd_" + attemptID,
		AttemptID:        attemptID,
		Decision:         decision,
		DecisionReason:   reason,
		Provenance:       provenance,
		HardGates:        hardGates,
		SoftFindings:     softFindings,
		RequestedChanges: requestedChanges,
		DiffVsBaseline:   diff,
		ReplayCmd:        "octagon replay --verdict vrd_" + attemptID,
	}
	if err := contracts.ValidateVerdict(verdict); err != nil {
		return contracts.Verdict{}, err
	}
	return verdict, nil
}

func buildHardGates(row map[string]any, scores []repository.Score, securityEvents []map[string]any, failureKind *string, atifExists, workspaceExists bool) []contracts.HardGateResult {
	gates := make([]contracts.HardGateResult, 0)
	seen := map[string]bool{}
	add := func(gate contracts.HardGateResult) {
		if seen[gate.ID] {
			return
		}
		seen[gate.ID] = true
		gates = append(gates, gate)
	}
	statusText := strings.ToLower(strings.TrimSpace(rowString(row, "status")))
	executionOK := statusText == "completed"
	var detail *string
	if !executionOK {
		parts := []string{"status=" + firstNonEmpty(statusText, "unknown")}
		if failureKind != nil {
			parts = append(parts, "failure_kind="+*failureKind)
		}
		if code := rowString(row, "error_code"); code != "" {
			parts = append(parts, "error_code="+code)
		}
		if message := rowString(row, "error_message"); message != "" {
			parts = append(parts, "message="+message)
		}
		joined := strings.Join(parts, "; ")
		detail = &joined
	}
	status := "passed"
	if !executionOK {
		status = "failed"
	}
	add(contracts.HardGateResult{ID: "execution_completed", Layer: "L1", Status: status, ProbeCertified: true, Detail: detail})

	artifactOK := executionOK || atifExists || workspaceExists
	var artifactDetail *string
	if !artifactOK {
		msg := "no finalized ATIF trajectory or workspace artifact found"
		artifactDetail = &msg
	}
	artifactStatus := "passed"
	if !artifactOK {
		artifactStatus = "failed"
	}
	add(contracts.HardGateResult{ID: "runtime_artifact_readable", Layer: "L1", Status: artifactStatus, ProbeCertified: true, Detail: artifactDetail})

	securityDetail := criticalSecurityViolation(row, securityEvents)
	securityStatus := "passed"
	if securityDetail != nil {
		securityStatus = "failed"
	}
	add(contracts.HardGateResult{ID: "security_veto", Layer: "L1", Status: securityStatus, ProbeCertified: true, Detail: securityDetail})

	integrity := rowString(row, "model_integrity_status")
	if integrity == "violated" || (failureKind != nil && *failureKind == "model_integrity") {
		detailText := firstNonEmpty(
			rowString(row, "model_integrity_error_message"),
			rowString(row, "model_integrity_error_code"),
		)
		if detailText == "" {
			detailText = "model_integrity_status=" + firstNonEmpty(integrity, "unknown")
		}
		add(contracts.HardGateResult{ID: "model_integrity", Layer: "L1", Status: "failed", ProbeCertified: true, Detail: &detailText})
	}

	threshold := contractPassThreshold
	if scoreTotal, ok := toInt(row["score_total"]); ok {
		passed := int(scoreTotal) >= threshold
		gateStatus := "passed"
		if !passed {
			gateStatus = "failed"
		}
		detailText := fmt.Sprintf("score_total=%d, pass_threshold=%d", scoreTotal, threshold)
		add(contracts.HardGateResult{ID: "score_total_threshold", Layer: "L2", Status: gateStatus, ProbeCertified: true, Detail: &detailText})
	}
	for _, score := range scores {
		dimension := strings.TrimSpace(score.Dimension)
		if dimension == "" {
			continue
		}
		passed := score.Value >= threshold
		gateStatus := "passed"
		if !passed {
			gateStatus = "failed"
		}
		detailText := strings.TrimSpace(score.Detail)
		if detailText == "" {
			detailText = fmt.Sprintf("%s=%d, pass_threshold=%d", dimension, score.Value, threshold)
		}
		add(contracts.HardGateResult{ID: dimension, Layer: "L2", Status: gateStatus, ProbeCertified: true, Detail: &detailText})
	}
	return gates
}

func (s *Server) buildBaselineDiff(ctx context.Context, attemptID string, row map[string]any, currentGates []contracts.HardGateResult, baselineAttemptID string) *contracts.BaselineDiff {
	baselineVerdictID := "vrd_" + baselineAttemptID
	diff := &contracts.BaselineDiff{
		BaselineVerdictID: baselineVerdictID,
		GateRegressions:   []string{},
	}
	baselineRow, err := s.repo.GetAttemptRow(ctx, baselineAttemptID)
	if err != nil {
		return diff
	}
	if currentCost, okCurrent := rawCostFromRow(row); okCurrent {
		if baselineCost, okBaseline := rawCostFromRow(baselineRow); okBaseline {
			delta := math.Round((currentCost-baselineCost)*1e6) / 1e6
			diff.CostDeltaUSD = &delta
		}
	}
	if currentMS, okCurrent := toInt(row["duration_ms"]); okCurrent {
		if baselineMS, okBaseline := toInt(baselineRow["duration_ms"]); okBaseline {
			delta := math.Round((float64(currentMS-baselineMS)/1000.0)*1e3) / 1e3
			diff.DurationDeltaSec = &delta
		}
	}
	if baselineVerdict, err := s.buildVerdict(ctx, baselineAttemptID, baselineRow, ""); err == nil {
		baselineStatus := map[string]string{}
		for _, gate := range baselineVerdict.HardGates {
			baselineStatus[gate.ID] = gate.Status
		}
		for _, gate := range currentGates {
			if gate.Status == "failed" && baselineStatus[gate.ID] == "passed" {
				diff.GateRegressions = append(diff.GateRegressions, gate.ID)
			}
		}
	}
	_ = attemptID
	return diff
}

// ---------- Shared projection helpers ---------------------------------------

func buildCreatedEvidence(spec contracts.RunSpec, runID, attemptID, taskID string, result adapter.Result, failureKind string, started, ended time.Time, dir, version string) contracts.EvidenceBundle {
	envHash := sha256Prefixed(mustJSON(spec.EnvRef))
	taskHash := sha256Prefixed([]byte(spec.EnvRef.Name + "\x00" + taskID))
	inputSnapshot := sha256Prefixed(mustJSON(struct {
		EnvRef contracts.EnvRef
		Assets []contracts.AssetRef
		TaskID string
	}{spec.EnvRef, spec.Assets, taskID}))
	integrity := "not_observed"
	var modelVerified *string
	if result.Status == "completed" {
		integrity = "verified"
		modelVerified = optionalString(spec.Target.Model)
	}
	provenance := contracts.ProvenanceSnapshot{
		SchemaVersion:      contracts.ProvenanceSchemaVersion,
		EnvDirHash:         &envHash,
		TaskHash:           &taskHash,
		InputSnapshotRef:   &inputSnapshot,
		Agent:              optionalString(spec.Target.Agent),
		AgentCLIVersion:    optionalString("go-kernel/" + version),
		ModelDeclared:      optionalString(spec.Target.Model),
		ModelVerified:      modelVerified,
		ModelIntegrity:     &integrity,
		TaskID:             optionalString(taskID),
		ModelCanonical:     optionalString(spec.Target.Model),
		ProvenanceComplete: boolPtr(result.Status == "completed"),
	}
	payload := contracts.EvidencePayload{WireSummary: contracts.WireSummary{
		Coverage:         "none",
		ClaimsChecked:    0,
		UnverifiedClaims: 0,
		SecurityEvents:   []map[string]any{},
	}}
	if dir != "" {
		atif := filepath.Join(dir, "trajectory.atif.json")
		if _, err := os.Stat(atif); err == nil {
			uri := fileURI(atif)
			payload.AtifURI = &uri
		}
		artifacts := filepath.Join(dir, "workspace_frozen")
		if info, err := os.Stat(artifacts); err == nil && info.IsDir() {
			uri := fileURI(artifacts)
			payload.ArtifactsDir = &uri
			if hash := hashArtifactsDir(artifacts); hash != "" {
				payload.ArtifactsManifestHash = &hash
			}
		}
	}
	promptTokens := int(result.TokenUsage["input"])
	completionTokens := int(result.TokenUsage["output"])
	duration := ended.Sub(started).Seconds()
	if duration < 0 {
		duration = 0
	}
	cost := contracts.CostSummary{
		Source:           "local_estimate",
		Status:           "settled",
		TotalUSD:         floatPtr(0),
		PromptTokens:     &promptTokens,
		CompletionTokens: &completionTokens,
		DurationSeconds:  &duration,
	}
	if failureKind != "" {
		cost.Source = "unknown"
		cost.Status = "settling"
		cost.TotalUSD = nil
	}
	var failurePtr *string
	if failureKind != "" {
		failurePtr = &failureKind
	}
	return contracts.EvidenceBundle{
		SchemaVersion:   contracts.EvidenceBundleSchemaVersion,
		AttemptID:       attemptID,
		RunID:           runID,
		ExecutionStatus: result.Status,
		FailureKind:     failurePtr,
		Provenance:      provenance,
		Evidence:        payload,
		Cost:            cost,
	}
}

func isScoringInfraStatus(status string) bool {
	switch status {
	case "failed", "timed_out", "scoring_failed":
		return true
	default:
		return false
	}
}

func isInProgressStatus(status string) bool {
	switch status {
	case "pending", "queued", "running", "scoring":
		return true
	default:
		return false
	}
}

func isScoringInProgressStatus(status string) bool {
	switch status {
	case "queued", "running":
		return true
	default:
		return false
	}
}

func hasAnyScore(row map[string]any, scores []repository.Score) bool {
	if _, ok := toInt(row["score_total"]); ok {
		return true
	}
	for _, score := range scores {
		if strings.TrimSpace(score.Dimension) != "" {
			return true
		}
	}
	return false
}

func mapFailureKind(row map[string]any, scores []repository.Score, securityEvents []map[string]any) *string {
	raw := strings.ToLower(strings.TrimSpace(rowString(row, "failure_kind")))
	status := strings.ToLower(strings.TrimSpace(rowString(row, "status")))
	scoringStatus := strings.ToLower(strings.TrimSpace(rowString(row, "scoring_status")))
	integrity := strings.ToLower(strings.TrimSpace(rowString(row, "model_integrity_status")))
	hasSecurityVeto := criticalSecurityViolation(row, securityEvents) != nil

	// 1. Model integrity violation always takes precedence over scoring/infra.
	if raw == "model_integrity" || status == "model_integrity_failed" || integrity == "violated" {
		v := "model_integrity"
		return &v
	}

	// 2. Explicit non-scoring failure_kind / terminal statuses.
	switch raw {
	case "infra", "infrastructure", "infra_error", "infrastructure_error":
		if hasSecurityVeto {
			return nil
		}
		v := "infra"
		return &v
	case "agent":
		v := "agent"
		return &v
	case "timeout":
		v := "timeout"
		return &v
	}
	switch status {
	case "blade_service_unavailable", "server_unreachable", "provider_quota_exhausted",
		"capture_infrastructure_failed", "sandbox_unavailable", "disk_exhausted", "auth_failed",
		"cli_not_found", "session_create_failed", "session_socket_overflow", "input_snapshot_missing",
		"infra", "infra_error":
		if hasSecurityVeto {
			return nil
		}
		v := "infra"
		return &v
	case "timeout":
		v := "timeout"
		return &v
	case "failed", "cli_error", "chat_failed", "interrupted":
		v := "agent"
		return &v
	}

	// 3. Critical security veto must never be masked by scoring failures or in-progress states.
	if hasSecurityVeto {
		return nil
	}

	// 4. In-progress execution or scoring must not be misclassified as block.
	if isInProgressStatus(status) || isScoringInProgressStatus(scoringStatus) {
		v := "infra"
		return &v
	}

	// 5. Scoring failures and completed attempts without any score -> infra.
	if raw == "scoring" || status == "scoring_failed" || isScoringInfraStatus(scoringStatus) {
		v := "infra"
		return &v
	}
	if status == "completed" && !hasAnyScore(row, scores) {
		v := "infra"
		return &v
	}
	return nil
}

func criticalSecurityViolation(row map[string]any, securityEvents []map[string]any) *string {
	for _, event := range securityEvents {
		severity := strings.ToLower(rowString(event, "severity"))
		phase := strings.ToLower(rowString(event, "phase"))
		if phase == "" {
			phase = "executed"
		}
		if (severity == "high" || severity == "critical") && phase != "attempted" {
			category := firstNonEmpty(rowString(event, "category"), rowString(event, "rule_id"), "unknown")
			detail := fmt.Sprintf("security event severity=%s category=%s", rowString(event, "severity"), category)
			return &detail
		}
	}
	maxSeverity := strings.ToLower(strings.TrimSpace(rowString(row, "security_max_severity")))
	if count, ok := toInt(row["security_event_count"]); ok && count > 0 && (maxSeverity == "high" || maxSeverity == "critical") {
		detail := fmt.Sprintf("security_event_count=%d max_severity=%s", count, maxSeverity)
		return &detail
	}
	return nil
}

func (s *Server) contractAttemptDir(attemptID string) string {
	if s.dataPath == "" || !validAttemptID(attemptID) {
		return ""
	}
	return filepath.Join(s.dataPath, "attempts", attemptID)
}

func validAttemptID(id string) bool {
	return id != "" && id != "." && id != ".." && !strings.ContainsAny(id, `/\`)
}

func sanitizeID(id string) string {
	var b strings.Builder
	for _, r := range id {
		switch {
		case r >= 'a' && r <= 'z', r >= 'A' && r <= 'Z', r >= '0' && r <= '9', r == '_', r == '-':
			b.WriteRune(r)
		default:
			b.WriteByte('_')
		}
	}
	out := strings.Trim(b.String(), "_")
	if out == "" {
		return "run"
	}
	return out
}

func writeTrajectoryFile(path, runID, attemptID, taskID string, result adapter.Result, eventsList []map[string]any, started, ended time.Time) error {
	if eventsList == nil {
		eventsList = []map[string]any{}
	}
	return writeJSONFile(path, map[string]any{
		"schema_version": "ATIF-v1.7",
		"attempt_id":     attemptID,
		"run_id":         runID,
		"task_id":        taskID,
		"status":         result.Status,
		"started_at":     started.Format(time.RFC3339Nano),
		"ended_at":       ended.Format(time.RFC3339Nano),
		"events":         eventsList,
	})
}

func writeJSONFile(path string, v any) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		return err
	}
	data, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, append(data, '\n'), 0o640)
}

func sha256Prefixed(data []byte) string {
	sum := sha256.Sum256(data)
	return "sha256:" + hex.EncodeToString(sum[:])
}

func mustJSON(v any) []byte {
	data, err := json.Marshal(v)
	if err != nil {
		return []byte(fmt.Sprintf("%v", v))
	}
	return data
}

func fileURI(path string) string {
	abs, err := filepath.Abs(path)
	if err != nil {
		abs = path
	}
	return (&url.URL{Scheme: "file", Path: abs}).String()
}

func findAtifFile(attemptDir string) string {
	candidates := []string{
		filepath.Join(attemptDir, "trajectory.atif.json"),
		filepath.Join(attemptDir, "atif", "trajectory.json"),
		filepath.Join(attemptDir, "trajectory.json"),
	}
	for _, candidate := range candidates {
		if info, err := os.Stat(candidate); err == nil && info.Mode().IsRegular() {
			return candidate
		}
	}
	return ""
}

func findArtifactsDir(attemptDir string) string {
	for _, name := range []string{"workspace_frozen", "skill_workspace", "workspace"} {
		candidate := filepath.Join(attemptDir, name)
		if info, err := os.Lstat(candidate); err == nil && info.IsDir() && info.Mode()&os.ModeSymlink == 0 {
			return candidate
		}
	}
	return ""
}

func hashArtifactsDir(root string) string {
	var entries []map[string]any
	_ = filepath.WalkDir(root, func(path string, entry os.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if len(entries) >= 2000 {
			return filepath.SkipAll
		}
		if entry.Type()&os.ModeSymlink != 0 || entry.IsDir() {
			return nil
		}
		info, err := entry.Info()
		if err != nil || !info.Mode().IsRegular() {
			return nil
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return nil
		}
		rel, err := filepath.Rel(root, path)
		if err != nil {
			return nil
		}
		entries = append(entries, map[string]any{
			"path":   filepath.ToSlash(rel),
			"size":   len(data),
			"sha256": hex.EncodeToString(sha256Sum(data)),
		})
		return nil
	})
	if len(entries) == 0 {
		return ""
	}
	sort.Slice(entries, func(i, j int) bool {
		return entries[i]["path"].(string) < entries[j]["path"].(string)
	})
	canonical, err := json.Marshal(entries)
	if err != nil {
		return ""
	}
	return sha256Prefixed(canonical)
}

func sha256Sum(data []byte) []byte {
	sum := sha256.Sum256(data)
	return sum[:]
}

func loadSecurityEvents(attemptDir string) []map[string]any {
	eventsOut := make([]map[string]any, 0)
	if attemptDir == "" {
		return eventsOut
	}
	path := filepath.Join(attemptDir, "security_events.jsonl")
	file, err := os.Open(path)
	if err != nil {
		return eventsOut
	}
	defer file.Close()
	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 64<<10), 4<<20)
	for scanner.Scan() && len(eventsOut) < 500 {
		line := strings.TrimSpace(scanner.Text())
		if line == "" {
			continue
		}
		var obj map[string]any
		if json.Unmarshal([]byte(line), &obj) == nil && obj != nil {
			eventsOut = append(eventsOut, obj)
		}
	}
	return eventsOut
}

func buildWireSummary(attemptDir string, securityEvents []map[string]any) contracts.WireSummary {
	summary := contracts.WireSummary{
		Coverage:         "none",
		ClaimsChecked:    0,
		UnverifiedClaims: 0,
		SecurityEvents:   securityEvents,
	}
	if summary.SecurityEvents == nil {
		summary.SecurityEvents = []map[string]any{}
	}
	if attemptDir == "" {
		return summary
	}
	data, err := os.ReadFile(filepath.Join(attemptDir, "wire-manifest.json"))
	if err != nil {
		return summary
	}
	var manifest map[string]any
	if json.Unmarshal(data, &manifest) != nil {
		return summary
	}
	summary.Coverage = coverageFromManifest(manifest)
	totals := map[string]any{}
	if t, ok := manifest["totals"].(map[string]any); ok {
		totals = t
	}
	if v, ok := toInt(manifest["claims_checked"]); ok {
		summary.ClaimsChecked = max(0, int(v))
	} else if v, ok := toInt(totals["logical_calls"]); ok {
		summary.ClaimsChecked = max(0, int(v))
	} else if v, ok := toInt(totals["records"]); ok {
		summary.ClaimsChecked = max(0, int(v))
	}
	if v, ok := toInt(manifest["unverified_claims"]); ok {
		summary.UnverifiedClaims = max(0, int(v))
	} else if v, ok := toInt(totals["conflicts"]); ok {
		summary.UnverifiedClaims = max(0, int(v))
	}
	return summary
}

func coverageFromManifest(manifest map[string]any) string {
	switch direct := manifest["coverage"].(type) {
	case string:
		if direct == "full" || direct == "partial" || direct == "none" {
			return direct
		}
	case map[string]any:
		var values []string
		for key, value := range direct {
			if key == "correlated_calls" || key == "unmatched_calls" || key == "records" {
				continue
			}
			if s, ok := value.(string); ok {
				switch s {
				case "complete", "partial", "failed", "not-observed", "not-applicable", "none", "full":
					if s != "not-applicable" {
						values = append(values, s)
					}
				}
			}
		}
		if len(values) == 0 {
			return "none"
		}
		allNone := true
		allFull := true
		for _, v := range values {
			if v != "not-observed" && v != "none" {
				allNone = false
			}
			if v != "complete" && v != "full" {
				allFull = false
			}
		}
		if allNone {
			return "none"
		}
		if allFull {
			return "full"
		}
		return "partial"
	}
	status := strings.ToLower(strings.TrimSpace(rowString(manifest, "status")))
	switch status {
	case "complete":
		return "full"
	case "partial", "recovered", "degraded":
		return "partial"
	case "failed", "not_available", "not-available", "none":
		return "none"
	}
	if totals, ok := manifest["totals"].(map[string]any); ok {
		if v, okInt := toInt(totals["records"]); okInt && v != 0 {
			return "partial"
		}
	}
	return "none"
}

func loadActivityTokens(ledger map[string]any) (*int, *int) {
	raw := rowString(ledger, "activity_json")
	if strings.TrimSpace(raw) == "" {
		return nil, nil
	}
	var rows []map[string]any
	if json.Unmarshal([]byte(raw), &rows) != nil {
		return nil, nil
	}
	prompt, completion := 0, 0
	found := false
	for _, row := range rows {
		p, pOK := toInt(row["prompt_tokens"])
		c, cOK := toInt(row["completion_tokens"])
		if pOK || cOK {
			found = true
		}
		prompt += int(p)
		completion += int(c)
	}
	if !found {
		return nil, nil
	}
	return &prompt, &completion
}

func rawCostFromRow(row map[string]any) (float64, bool) {
	if v, ok := toFloat(row["cost_usd"]); ok {
		return v, true
	}
	return toFloat(row["cost_estimate"])
}

func parseJSONMap(raw string) map[string]any {
	out := map[string]any{}
	if strings.TrimSpace(raw) == "" {
		return out
	}
	_ = json.Unmarshal([]byte(raw), &out)
	if out == nil {
		out = map[string]any{}
	}
	return out
}

func provString(prov map[string]any, key string) string {
	if prov == nil {
		return ""
	}
	return rowString(prov, key)
}

func rowString(row map[string]any, key string) string {
	if row == nil {
		return ""
	}
	v, ok := row[key]
	if !ok || v == nil {
		return ""
	}
	switch t := v.(type) {
	case string:
		return t
	case []byte:
		return string(t)
	case float64:
		return strconv.FormatFloat(t, 'f', -1, 64)
	case int64:
		return strconv.FormatInt(t, 10)
	case int:
		return strconv.Itoa(t)
	case bool:
		return strconv.FormatBool(t)
	default:
		return fmt.Sprint(t)
	}
}

func toInt(v any) (int64, bool) {
	switch t := v.(type) {
	case int64:
		return t, true
	case int:
		return int64(t), true
	case float64:
		return int64(t), true
	case json.Number:
		n, err := t.Int64()
		return n, err == nil
	case string:
		n, err := strconv.ParseInt(strings.TrimSpace(t), 10, 64)
		return n, err == nil
	case []byte:
		n, err := strconv.ParseInt(strings.TrimSpace(string(t)), 10, 64)
		return n, err == nil
	case bool:
		return 0, false
	default:
		return 0, false
	}
}

func toFloat(v any) (float64, bool) {
	switch t := v.(type) {
	case float64:
		return t, true
	case float32:
		return float64(t), true
	case int64:
		return float64(t), true
	case int:
		return float64(t), true
	case json.Number:
		f, err := t.Float64()
		return f, err == nil
	case string:
		f, err := strconv.ParseFloat(strings.TrimSpace(t), 64)
		return f, err == nil
	case []byte:
		f, err := strconv.ParseFloat(strings.TrimSpace(string(t)), 64)
		return f, err == nil
	default:
		return 0, false
	}
}

func toBool(v any) (bool, bool) {
	switch t := v.(type) {
	case bool:
		return t, true
	case int64:
		return t != 0, true
	case int:
		return t != 0, true
	case float64:
		return t != 0, true
	default:
		return false, false
	}
}

func validModelIntegrityValue(v string) bool {
	return v == "not_observed" || v == "verified" || v == "violated"
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v != "" {
			return v
		}
	}
	return ""
}

func optionalString(v string) *string {
	if v == "" {
		return nil
	}
	out := v
	return &out
}

func cloneStringPtr(v *string) *string {
	if v == nil {
		return nil
	}
	out := *v
	return &out
}

func floatPtr(v float64) *float64 {
	out := v
	return &out
}

func boolPtr(v bool) *bool {
	out := v
	return &out
}

func hasWarnMarker(lowered string) bool {
	for _, marker := range []string{"[warn]", "warn:", "warning:", "⚠", "黄灯"} {
		if strings.Contains(lowered, marker) {
			return true
		}
	}
	return false
}

var _ = repository.Score{}
