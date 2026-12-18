package main

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"github.com/catwithAI/open-agent-octagon-go/internal/api"
	"github.com/catwithAI/open-agent-octagon-go/internal/config"
	"github.com/catwithAI/open-agent-octagon-go/internal/repository"
)

const version = "0.1.0-dev"

func main() {
	cfg, err := config.Load()
	if err != nil {
		panic(err)
	}
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	slog.SetDefault(logger)
	var repo *repository.DB
	dbPath := filepath.Join(cfg.DataPath, "octagon.db")
	repo, err = repository.OpenOrCreate(dbPath)
	if err != nil {
		logger.Warn("sqlite repository unavailable", "path", dbPath, "error", err)
	} else {
		defer repo.Close()
	}
	srv := &http.Server{Addr: cfg.ListenAddr, Handler: api.NewWithRepositoryAndData(version, repo, cfg.DataPath).Handler(), ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 30 * time.Second, WriteTimeout: 30 * time.Second, IdleTimeout: 60 * time.Second}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	go func() {
		logger.Info("api listening", "addr", cfg.ListenAddr)
		if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			logger.Error("api stopped", "error", err)
			stop()
		}
	}()
	<-ctx.Done()
	shutdownCtx, cancel := context.WithTimeout(context.Background(), cfg.ShutdownTimeout)
	defer cancel()
	_ = srv.Shutdown(shutdownCtx)
}
