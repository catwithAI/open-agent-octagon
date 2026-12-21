package api

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/catwithAI/open-agent-octagon-go/internal/events"
	"github.com/catwithAI/open-agent-octagon-go/internal/observability"
	"github.com/catwithAI/open-agent-octagon-go/internal/repository"
)

type Server struct {
	started  time.Time
	version  string
	repo     *repository.DB
	dataPath string
	metrics  *observability.Metrics
}

func New(version string) *Server { return NewWithRepository(version, nil) }
func NewWithRepository(version string, repo *repository.DB) *Server {
	return NewWithRepositoryAndData(version, repo, "")
}

func NewWithRepositoryAndData(version string, repo *repository.DB, dataPath string) *Server {
	return &Server{started: time.Now().UTC(), version: version, repo: repo, dataPath: dataPath, metrics: observability.New()}
}

func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", s.health)
	mux.HandleFunc("/api/healthz", s.health)
	mux.HandleFunc("/api/version", s.versionInfo)
	mux.HandleFunc("/metrics", s.metricsHandler)
	mux.HandleFunc("GET /api/tasks", s.listTasks)
	mux.HandleFunc("GET /api/runs", s.listRuns)
	mux.HandleFunc("GET /api/runs/{runID}", s.getRun)
	mux.HandleFunc("GET /api/runs/{runID}/attempts", s.listAttempts)
	mux.HandleFunc("GET /api/runs/{runID}/attempts/{attemptID}", s.getAttempt)
	mux.HandleFunc("GET /api/runs/{runID}/attempts/{attemptID}/scores", s.listScores)
	mux.HandleFunc("GET /api/runs/{runID}/attempts/{attemptID}/events", s.listEvents)
	mux.HandleFunc("POST /api/v1/runs", s.createRun)
	mux.HandleFunc("GET /api/v1/attempts/{attemptID}/evidence", s.getAttemptEvidence)
	mux.HandleFunc("GET /api/v1/attempts/{attemptID}/verdict", s.getAttemptVerdict)
	return mux
}

func (s *Server) health(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]any{"status": "ok", "started_at": s.started})
}

func (s *Server) versionInfo(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]any{"version": s.version})
}

func (s *Server) listTasks(w http.ResponseWriter, r *http.Request) {
	if s.repo == nil {
		writeError(w, http.StatusServiceUnavailable, "storage_unavailable", "sqlite repository is not configured")
		return
	}
	limit, offset, err := pageParams(r)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_pagination", err.Error())
		return
	}
	items, err := s.repo.ListTasks(r.Context(), limit, offset)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"items": items, "limit": limit, "offset": offset})
}

func (s *Server) listRuns(w http.ResponseWriter, r *http.Request) {
	if s.repo == nil {
		writeError(w, http.StatusServiceUnavailable, "storage_unavailable", "sqlite repository is not configured")
		return
	}
	limit, offset, err := pageParams(r)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_pagination", err.Error())
		return
	}
	items, err := s.repo.ListRunsOffset(r.Context(), limit, offset)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"items": items, "limit": limit, "offset": offset})
}

func (s *Server) getRun(w http.ResponseWriter, r *http.Request) {
	if s.repo == nil {
		writeError(w, http.StatusServiceUnavailable, "storage_unavailable", "sqlite repository is not configured")
		return
	}
	item, err := s.repo.GetRun(r.Context(), r.PathValue("runID"))
	if errors.Is(err, sql.ErrNoRows) {
		writeError(w, http.StatusNotFound, "run_not_found", "run not found")
		return
	}
	if err != nil {
		writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
		return
	}
	writeJSON(w, http.StatusOK, item)
}

func (s *Server) getAttempt(w http.ResponseWriter, r *http.Request) {
	if s.repo == nil {
		writeError(w, 503, "storage_unavailable", "sqlite repository is not configured")
		return
	}
	item, err := s.repo.GetAttempt(r.Context(), r.PathValue("runID"), r.PathValue("attemptID"))
	if errors.Is(err, sql.ErrNoRows) {
		writeError(w, 404, "attempt_not_found", "attempt not found for run")
		return
	}
	if err != nil {
		writeError(w, 500, "storage_error", err.Error())
		return
	}
	writeJSON(w, 200, item)
}

func (s *Server) listEvents(w http.ResponseWriter, r *http.Request) {
	if !s.requireAttempt(w, r) {
		return
	}
	if s.dataPath == "" {
		writeError(w, http.StatusServiceUnavailable, "storage_unavailable", "event data path is not configured")
		return
	}
	if strings.ContainsAny(r.PathValue("attemptID"), `/\`) {
		writeError(w, http.StatusBadRequest, "invalid_attempt_id", "invalid attempt id")
		return
	}
	cursor, limit, err := eventPageParams(r)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_pagination", err.Error())
		return
	}
	attemptDir := filepath.Join(s.dataPath, "attempts", r.PathValue("attemptID"))
	dir := filepath.Join(attemptDir, "events")
	page, err := events.ReadPage(dir, cursor, limit)
	if os.IsNotExist(err) {
		page, err = events.ReadFilePage(filepath.Join(attemptDir, "events.jsonl"), cursor, limit)
	}
	if os.IsNotExist(err) {
		writeJSON(w, http.StatusOK, map[string]any{"items": []any{}, "next_cursor": ""})
		return
	}
	if err != nil {
		writeError(w, http.StatusInternalServerError, "event_storage_error", err.Error())
		return
	}
	items := make([]json.RawMessage, 0, len(page.Items))
	for _, raw := range page.Items {
		items = append(items, json.RawMessage(raw))
	}
	writeJSON(w, http.StatusOK, map[string]any{"items": items, "next_cursor": page.NextCursor})
}

func eventPageParams(r *http.Request) (int, int, error) {
	cursor, limit := 0, 50
	var err error
	if raw := r.URL.Query().Get("cursor"); raw != "" {
		cursor, err = strconv.Atoi(raw)
		if err != nil || cursor < 0 {
			return 0, 0, fmt.Errorf("cursor must be a non-negative integer")
		}
	}
	if raw := r.URL.Query().Get("limit"); raw != "" {
		limit, err = strconv.Atoi(raw)
		if err != nil || limit < 1 {
			return 0, 0, fmt.Errorf("limit must be a positive integer")
		}
		if limit > 500 {
			limit = 500
		}
	}
	return cursor, limit, nil
}

func (s *Server) listScores(w http.ResponseWriter, r *http.Request) {
	if !s.requireAttempt(w, r) {
		return
	}
	if s.repo == nil {
		writeError(w, http.StatusServiceUnavailable, "storage_unavailable", "sqlite repository is not configured")
		return
	}
	items, err := s.repo.ListScores(r.Context(), r.PathValue("attemptID"))
	if err != nil {
		writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"items": items})
}

func pageParams(r *http.Request) (int, int, error) {
	limit, offset := 50, 0
	var err error
	if raw := r.URL.Query().Get("limit"); raw != "" {
		limit, err = strconv.Atoi(raw)
		if err != nil || limit < 1 {
			return 0, 0, fmt.Errorf("limit must be a positive integer")
		}
		if limit > 500 {
			limit = 500
		}
	}
	if raw := r.URL.Query().Get("offset"); raw != "" {
		offset, err = strconv.Atoi(raw)
		if err != nil || offset < 0 {
			return 0, 0, fmt.Errorf("offset must be a non-negative integer")
		}
	}
	return limit, offset, nil
}

func (s *Server) listAttempts(w http.ResponseWriter, r *http.Request) {
	if s.repo == nil {
		writeError(w, http.StatusServiceUnavailable, "storage_unavailable", "sqlite repository is not configured")
		return
	}
	limit := 50
	if raw := r.URL.Query().Get("limit"); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed < 1 {
			writeError(w, http.StatusBadRequest, "invalid_limit", "limit must be a positive integer")
			return
		}
		limit = parsed
	}
	page, err := s.repo.ListAttempts(r.Context(), r.PathValue("runID"), limit, r.URL.Query().Get("cursor"))
	if err != nil {
		writeError(w, http.StatusInternalServerError, "storage_error", err.Error())
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"items": page.Items, "next_cursor": page.NextCursor})
}

func writeError(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, map[string]any{"error_code": code, "message": message})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func (s *Server) requireAttempt(w http.ResponseWriter, r *http.Request) bool {
	if s.repo == nil {
		writeError(w, 503, "storage_unavailable", "sqlite repository is not configured")
		return false
	}
	id := r.PathValue("attemptID")
	if id == "" || id == "." || id == ".." || strings.ContainsAny(id, `/\`) {
		writeError(w, 400, "invalid_attempt_id", "invalid attempt id")
		return false
	}
	err := s.repo.RequireAttempt(r.Context(), r.PathValue("runID"), id)
	if errors.Is(err, sql.ErrNoRows) {
		writeError(w, 404, "attempt_not_found", "attempt not found for run")
		return false
	}
	if err != nil {
		writeError(w, 500, "storage_error", "attempt lookup failed")
		return false
	}
	return true
}

func (s *Server) metricsHandler(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	w.WriteHeader(http.StatusOK)
	if s.metrics != nil {
		_, _ = w.Write([]byte(s.metrics.Prometheus()))
	}
}
