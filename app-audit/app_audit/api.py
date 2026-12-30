"""Standalone FastAPI service for octagon-app-audit."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse

from .db import AuditStore
from .models import AuditReport, AuditTarget
from .report import (
    render_bug_list_html,
    render_bug_list_markdown,
    render_html,
    render_markdown,
)
from .runner import run_audit
from .scoring import report_to_verdict


def create_app(
    *,
    db_path: str | Path = "data/app-audit.db",
    artifacts_root: str | Path = "data/reports",
) -> FastAPI:
    app = FastAPI(title="Octagon App Audit", version="0.1.0")
    store = AuditStore(db_path)
    out_root = Path(artifacts_root)
    out_root.mkdir(parents=True, exist_ok=True)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "octagon-app-audit"}

    @app.post("/api/audits", response_model=AuditReport)
    def create_audit(target: AuditTarget) -> AuditReport:
        report = run_audit(target, out_dir=out_root / target.name.replace("/", "_"))
        store.save(report)
        return report

    @app.get("/api/audits")
    def list_audits(limit: int = 50) -> dict:
        return {"items": store.list_recent(limit=limit)}

    @app.get("/api/audits/{audit_id}", response_model=AuditReport)
    def get_audit(audit_id: str) -> AuditReport:
        report = store.get(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")
        return report

    @app.get("/api/audits/{audit_id}/verdict")
    def get_verdict(audit_id: str) -> dict:
        report = store.get(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")
        return report_to_verdict(report).model_dump(mode="json")

    @app.get("/api/audits/{audit_id}/report.md", response_class=PlainTextResponse)
    def get_report_md(audit_id: str) -> str:
        report = store.get(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")
        return render_markdown(report)

    @app.get("/api/audits/{audit_id}/report.html", response_class=HTMLResponse)
    def get_report_html(audit_id: str) -> str:
        report = store.get(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")
        return render_html(report)

    @app.get("/api/audits/{audit_id}/bug-list.md", response_class=PlainTextResponse)
    def get_bug_list_md(audit_id: str) -> str:
        report = store.get(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")
        return render_bug_list_markdown(report)

    @app.get("/api/audits/{audit_id}/bug-list.html", response_class=HTMLResponse)
    def get_bug_list_html(audit_id: str) -> str:
        report = store.get(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")
        return render_bug_list_html(report)

    return app
