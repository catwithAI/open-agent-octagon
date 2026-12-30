"""Standalone FastAPI service for octagon-app-audit."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from .db import AuditStore
from .models import AuditReport, AuditTarget
from .report import (
    render_bug_list_html,
    render_bug_list_markdown,
    render_html,
    render_markdown,
)
from .resolvers import blade_agent as _blade_agent_module
from .resolvers.blade_agent import (
    ResolveResult,
    normalize_auth,
    parse_chat_url,
    resolve_blade_agent_chat,
)
from .runner import new_audit_id, run_audit
from .scoring import report_to_verdict

_ORIGINAL_RESOLVE_BLADE_AGENT = resolve_blade_agent_chat


class BladeAgentResolveRequest(BaseModel):
    chat_url: str
    auth: str = ""
    credential_host: str = ""
    save_credential: bool = False
    credential_label: str = ""


class CredentialCreateRequest(BaseModel):
    host: str
    auth_value: str = ""
    auth: str = ""
    label: str = ""


def create_app(
    *,
    db_path: str | Path = "data/app-audit.db",
    artifacts_root: str | Path = "data/reports",
    web_dist_dir: str | Path | None = None,
    snapshots_root: str | Path = "data/snapshots",
) -> FastAPI:
    app = FastAPI(title="Octagon App Audit", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    store = AuditStore(db_path)
    out_root = Path(artifacts_root)
    out_root.mkdir(parents=True, exist_ok=True)

    if web_dist_dir is None:
        candidate_dist = Path(__file__).resolve().parent.parent / "web" / "dist"
    else:
        candidate_dist = Path(web_dist_dir)
    dist_dir = candidate_dist if candidate_dist.is_dir() else None

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "octagon-app-audit"}

    @app.post("/api/audits", response_model=AuditReport)
    def create_audit(target: AuditTarget) -> AuditReport:
        if not target.gateway_cookie:
            host = target.credential_host.strip() or (urlparse(target.base_url).hostname or "")
            if host:
                cred = store.get_credential(host)
                if cred:
                    try:
                        target.gateway_cookie = normalize_auth(cred["auth_value"]).gateway_cookie
                    except ValueError:
                        pass
        elif "=" not in target.gateway_cookie:
            try:
                target.gateway_cookie = normalize_auth(target.gateway_cookie).gateway_cookie
            except ValueError:
                pass
        aid = new_audit_id()
        report = run_audit(target, out_root=out_root, audit_id=aid)
        store.save(report)
        return report

    @app.get("/api/audits")
    def list_audits(
        limit: int = 50,
        scenario: str = "",
        model: str = "",
        grade: str = "",
        q: str = "",
    ) -> dict:
        return {
            "items": store.list_recent(
                limit=limit,
                scenario=scenario,
                model=model,
                grade=grade,
                q=q,
            )
        }

    @app.get("/api/dashboard")
    def dashboard(
        scenario: str = "",
        model: str = "",
        grade: str = "",
        q: str = "",
        limit: int = 200,
    ) -> dict:
        return store.get_dashboard_summary(
            scenario=scenario,
            model=model,
            grade=grade,
            q=q,
            limit=limit,
        )

    @app.post("/api/resolvers/blade-agent", response_model=ResolveResult)
    def resolve_blade_agent(req: BladeAgentResolveRequest) -> ResolveResult:
        try:
            origin, _session_id = parse_chat_url(req.chat_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        chat_host = (urlparse(origin).netloc or "").lower()

        auth = req.auth.strip()
        credential_host = (req.credential_host or "").strip()
        if not auth and credential_host:
            cred = store.get_credential(credential_host)
            if not cred:
                raise HTTPException(status_code=404, detail="credential not found")
            auth = cred["auth_value"]

        if req.save_credential and auth:
            save_host = credential_host or chat_host
            try:
                store.save_credential(save_host, auth, req.credential_label)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            resolver = resolve_blade_agent_chat
            if resolver is _ORIGINAL_RESOLVE_BLADE_AGENT:
                # Also honor monkeypatching on app_audit.resolvers.blade_agent.
                resolver = _blade_agent_module.resolve_blade_agent_chat
            return resolver(
                req.chat_url,
                auth,
                snapshots_root=snapshots_root,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/credentials")
    def list_credentials() -> dict:
        return {"items": store.list_credentials()}

    @app.post("/api/credentials")
    def save_credential(req: CredentialCreateRequest) -> dict:
        auth_value = (req.auth_value or req.auth).strip()
        if not req.host.strip():
            raise HTTPException(status_code=400, detail="host is required")
        if not auth_value:
            raise HTTPException(status_code=400, detail="auth_value is required")
        try:
            saved = store.save_credential(req.host, auth_value, req.label)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return saved

    @app.delete("/api/credentials/{host}")
    def delete_credential(host: str) -> dict:
        deleted = store.delete_credential(host)
        return {"deleted": deleted}

    @app.get("/api/audits/{audit_id}", response_model=AuditReport)
    def get_audit(audit_id: str) -> AuditReport:
        report = store.get(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")
        return report

    @app.get("/api/audits/{audit_id}/screens/{filename}")
    def get_screen(audit_id: str, filename: str) -> FileResponse:
        if (
            not filename
            or filename in {".", ".."}
            or "/" in filename
            or "\\" in filename
            or ".." in filename
            or Path(filename).name != filename
        ):
            raise HTTPException(status_code=400, detail="invalid screenshot filename")
        if not filename.lower().endswith(".png"):
            raise HTTPException(status_code=400, detail="screenshot must be a PNG file")
        if (
            not audit_id
            or audit_id in {".", ".."}
            or "/" in audit_id
            or "\\" in audit_id
            or ".." in audit_id
        ):
            raise HTTPException(status_code=400, detail="invalid audit id")
        root_resolved = out_root.resolve()
        screens_dir = (root_resolved / audit_id / "screens").resolve()
        try:
            screens_dir.relative_to(root_resolved)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid audit id") from None
        if not screens_dir.is_dir():
            raise HTTPException(status_code=404, detail="screenshots not found")
        file_path = (screens_dir / filename).resolve()
        if file_path.parent != screens_dir:
            raise HTTPException(status_code=400, detail="invalid screenshot path")
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="screenshot not found")
        return FileResponse(file_path, media_type="image/png", filename=filename)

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

    if dist_dir is not None and (dist_dir / "index.html").is_file():
        resolved_dist = dist_dir.resolve()
        index_file = resolved_dist / "index.html"

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa_fallback(full_path: str):
            if full_path == "health" or full_path.startswith("health/"):
                raise HTTPException(status_code=404, detail="not found")
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="not found")
            if full_path:
                candidate = (resolved_dist / full_path).resolve()
                try:
                    candidate.relative_to(resolved_dist)
                except ValueError:
                    raise HTTPException(status_code=404, detail="not found") from None
                if candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(index_file, media_type="text/html")

    return app
