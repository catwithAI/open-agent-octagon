"""Standalone FastAPI service for octagon-app-audit."""

from __future__ import annotations

import base64
import binascii
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from .db import AuditStore
from .models import (
    AccountSpec,
    AgentCapability,
    AuditReport,
    AuditTarget,
    Finding,
    Layer2Config,
    Layer2Job,
    ProbeSummary,
    ReproStep,
    RunnerNode,
)
from .report import (
    render_bug_list_html,
    render_bug_list_markdown,
    render_html,
    render_markdown,
    write_report_bundle,
)
from .resolvers import blade_agent as _blade_agent_module
from .resolvers.blade_agent import (
    ResolveResult,
    normalize_auth,
    parse_chat_url,
    resolve_blade_agent_chat,
)
from .runner import new_audit_id, run_audit
from .runner_script import build_runner_bundle_tar_gz, render_install_runner_script
from .scoring import DEFAULT_DEDUCTION, evaluate_findings, report_to_verdict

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


class EnrollCodeRequest(BaseModel):
    note: str = ""
    ttl_minutes: int = 15


class RunnerEnrollRequest(BaseModel):
    enroll_code: str
    name: str = ""
    hostname: str = ""
    os: str = ""
    arch: str = ""
    agents: list[AgentCapability] = Field(default_factory=list)
    has_playwright: bool = False
    max_concurrency: int = 3


class RunnerHeartbeatRequest(BaseModel):
    agents: list[AgentCapability] | None = None
    has_playwright: bool | None = None
    active_jobs: int | None = None


class RunnerPatchRequest(BaseModel):
    paused: bool | None = None
    max_concurrency: int | None = None
    name: str | None = None


class Layer2TriggerRequest(Layer2Config):
    user_prompt: str = ""
    accounts: list[AccountSpec] = Field(default_factory=list)
    gateway_cookie: str = ""


class Layer2ProgressRequest(BaseModel):
    phase: str | None = None
    missions: list[Any] | None = None
    log_entry: dict[str, Any] | None = None
    error: str | None = None


class ScreenUploadRequest(BaseModel):
    filename: str
    content_base64: str


class Layer2CompleteRequest(BaseModel):
    findings: list[dict[str, Any]] = Field(default_factory=list)
    missions: list[Any] = Field(default_factory=list)
    summary_detail: str = ""


def _layer1_summary(report: AuditReport) -> dict[str, Any]:
    return {
        "audit_id": report.audit_id,
        "target_name": report.target_name,
        "base_url": report.base_url,
        "grade": report.grade,
        "grade_reason": report.grade_reason,
        "total_score": report.total_score,
        "counts": report.counts,
        "dimensions": [d.model_dump(mode="json") for d in report.dimensions],
        "probes": [p.model_dump(mode="json") for p in report.probes],
        "findings": [f.model_dump(mode="json") for f in report.findings],
        "screenshots": list(report.screenshots),
    }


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

    def _require_runner(authorization: str) -> RunnerNode:
        raw = (authorization or "").strip()
        if not raw.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="missing bearer machine token")
        token = raw[7:].strip()
        runner = store.authenticate_runner(token)
        if not runner:
            raise HTTPException(status_code=401, detail="invalid machine token")
        return runner

    def _hub_url(request) -> str:
        return str(request.base_url).rstrip("/")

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
        store.save_audit_target(aid, target.model_dump(mode="json"))
        if target.layer2 and target.layer2.enabled:
            config = target.layer2.model_copy(update={"enabled": True})
            job = store.create_layer2_job(
                audit_id=aid,
                target_dict=target.model_dump(mode="json"),
                layer1_summary_dict=_layer1_summary(report),
                config=config,
            )
            report = report.model_copy(update={"layer2_job_id": job.job_id})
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

    # ------------------------------------------------------------------
    # Layer 2 BYOA runners: installer, enrollment, heartbeat, poll, jobs
    # ------------------------------------------------------------------
    @app.get("/install-runner.sh")
    def install_runner_script(request: Request):
        script = render_install_runner_script(_hub_url(request))
        return PlainTextResponse(script, media_type="text/x-shellscript")

    @app.get("/api/runners/bundle.tar.gz")
    def runner_bundle() -> Response:
        content = build_runner_bundle_tar_gz()
        return Response(
            content=content,
            media_type="application/gzip",
            headers={
                "Content-Disposition": 'attachment; filename="runner-bundle.tar.gz"'
            },
        )

    @app.post("/api/runners/enroll-codes")
    def create_enroll_code(
        request: Request, req: EnrollCodeRequest | None = None
    ) -> dict:
        payload = req or EnrollCodeRequest()
        raw_code, expires_at = store.create_enroll_code(
            note=payload.note, ttl_minutes=payload.ttl_minutes
        )
        hub = _hub_url(request)
        install_command = (
            f"curl -fsSL {hub}/install-runner.sh | "
            f"AUDIT_ENROLL_CODE={raw_code} sh"
        )
        return {
            "enroll_code": raw_code,
            "expires_at": expires_at,
            "install_command": install_command,
            "hub_url": hub,
        }

    @app.post("/api/runners/enroll")
    def enroll_runner(req: RunnerEnrollRequest) -> dict:
        try:
            runner, machine_token = store.enroll_runner(
                req.enroll_code,
                name=req.name,
                hostname=req.hostname,
                os_name=req.os,
                arch=req.arch,
                agents=list(req.agents),
                has_playwright=req.has_playwright,
                max_concurrency=req.max_concurrency,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "runner": runner.model_dump(mode="json"),
            "machine_token": machine_token,
        }

    @app.post("/api/runners/heartbeat")
    def runner_heartbeat(
        req: RunnerHeartbeatRequest | None = None,
        authorization: str = Header(default=""),
    ) -> dict:
        runner = _require_runner(authorization)
        payload = req or RunnerHeartbeatRequest()
        updated = store.heartbeat_runner(
            runner.runner_id,
            agents=payload.agents,
            has_playwright=payload.has_playwright,
            active_jobs=payload.active_jobs,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="runner not found")
        return updated.model_dump(mode="json")

    @app.post("/api/runners/poll")
    def runner_poll(authorization: str = Header(default="")) -> dict:
        runner = _require_runner(authorization)
        payload = store.claim_next_layer2_job(runner.runner_id)
        return {"job": payload}

    @app.get("/api/runners")
    def list_runners(online_ttl_seconds: int = 60) -> dict:
        return {
            "items": [
                r.model_dump(mode="json")
                for r in store.list_runners(online_ttl_seconds=online_ttl_seconds)
            ]
        }

    @app.patch("/api/runners/{runner_id}")
    def patch_runner(runner_id: str, req: RunnerPatchRequest) -> dict:
        updated = store.update_runner(
            runner_id,
            paused=req.paused,
            max_concurrency=req.max_concurrency,
            name=req.name,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="runner not found")
        return updated.model_dump(mode="json")

    @app.delete("/api/runners/{runner_id}")
    def remove_runner(runner_id: str) -> dict:
        return {"deleted": store.delete_runner(runner_id)}

    @app.post("/api/audits/{audit_id}/layer2")
    def trigger_layer2(
        audit_id: str, req: Layer2TriggerRequest | None = None
    ) -> dict:
        report = store.get(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")
        req = req or Layer2TriggerRequest()
        config = Layer2Config(
            enabled=True,
            runner_id=req.runner_id,
            leader_agent=req.leader_agent,
            leader_model=req.leader_model,
            worker_agent=req.worker_agent,
            worker_model=req.worker_model,
            worker_concurrency=req.worker_concurrency,
            max_steps_per_mission=req.max_steps_per_mission,
        )
        saved_target = store.get_audit_target(audit_id) or {}
        inherited_prompt = req.user_prompt or str(saved_target.get("user_prompt") or "")
        inherited_accounts = (
            [a.model_dump(mode="json") for a in req.accounts]
            if req.accounts
            else list(saved_target.get("accounts") or [])
        )
        inherited_cookie = req.gateway_cookie or str(saved_target.get("gateway_cookie") or "")
        inherited_cred_host = str(saved_target.get("credential_host") or "")
        if not inherited_cookie:
            for cand_host in (inherited_cred_host, urlparse(report.base_url).hostname or ""):
                if not cand_host:
                    continue
                cred = store.get_credential(cand_host)
                if cred:
                    try:
                        inherited_cookie = normalize_auth(cred["auth_value"]).gateway_cookie
                        break
                    except ValueError:
                        pass
        elif "=" not in inherited_cookie:
            try:
                inherited_cookie = normalize_auth(inherited_cookie).gateway_cookie
            except ValueError:
                pass
        target_dict = {
            "name": report.target_name,
            "base_url": report.base_url,
            "user_prompt": inherited_prompt,
            "accounts": inherited_accounts,
            "gateway_cookie": inherited_cookie,
            "credential_host": inherited_cred_host,
            "agent": report.agent,
            "model": report.model,
            "mode": report.mode,
            "session_id": report.session_id,
        }
        job = store.create_layer2_job(
            audit_id=audit_id,
            target_dict=target_dict,
            layer1_summary_dict=_layer1_summary(report),
            config=config,
        )
        report = report.model_copy(update={"layer2_job_id": job.job_id})
        store.save(report)
        return job.model_dump(mode="json")

    @app.get("/api/audits/{audit_id}/layer2")
    def get_audit_layer2(audit_id: str) -> dict:
        report = store.get(audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")
        job = store.get_latest_layer2_job_for_audit(audit_id)
        if not job and report.layer2_job_id:
            job = store.get_layer2_job(report.layer2_job_id)
        return {"job": job.model_dump(mode="json") if job else None}

    @app.get("/api/layer2/jobs/{job_id}")
    def get_layer2_job(job_id: str) -> dict:
        job = store.get_layer2_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="layer2 job not found")
        return job.model_dump(mode="json")

    @app.post("/api/layer2/jobs/{job_id}/progress")
    def update_layer2_progress(
        job_id: str,
        req: Layer2ProgressRequest,
        authorization: str = Header(default=""),
    ) -> dict:
        runner = _require_runner(authorization)
        job = store.update_layer2_job_progress(
            job_id,
            runner.runner_id,
            phase=req.phase,
            missions=req.missions,
            log_entry=req.log_entry,
            error=req.error,
        )
        if not job:
            raise HTTPException(status_code=404, detail="layer2 job not found")
        return job.model_dump(mode="json")

    @app.post("/api/layer2/jobs/{job_id}/screens")
    def upload_layer2_screen(
        job_id: str,
        req: ScreenUploadRequest,
        authorization: str = Header(default=""),
    ) -> dict:
        runner = _require_runner(authorization)
        job = store.get_layer2_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="layer2 job not found")
        if job.assigned_runner_id and job.assigned_runner_id != runner.runner_id:
            raise HTTPException(status_code=403, detail="job assigned to another runner")

        filename = (req.filename or "").strip()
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
        if not all(ch.isalnum() or ch in "._-" for ch in filename):
            raise HTTPException(status_code=400, detail="invalid screenshot filename")
        try:
            content = base64.b64decode(req.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=400, detail="invalid base64 content") from None
        if not content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise HTTPException(status_code=400, detail="content is not a valid PNG")

        audit_id = job.audit_id
        root_resolved = out_root.resolve()
        screens_dir = (root_resolved / audit_id / "screens").resolve()
        try:
            screens_dir.relative_to(root_resolved)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid audit id") from None
        screens_dir.mkdir(parents=True, exist_ok=True)
        target_path = (screens_dir / filename).resolve()
        if target_path.parent != screens_dir:
            raise HTTPException(status_code=400, detail="invalid screenshot path")
        target_path.write_bytes(content)
        return {"filename": filename, "path": str(target_path)}

    @app.post("/api/layer2/jobs/{job_id}/complete")
    def complete_layer2(
        job_id: str,
        req: Layer2CompleteRequest,
        authorization: str = Header(default=""),
    ) -> dict:
        runner = _require_runner(authorization)
        job = store.get_layer2_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="layer2 job not found")
        if job.assigned_runner_id and job.assigned_runner_id != runner.runner_id:
            raise HTTPException(status_code=403, detail="job assigned to another runner")
        report = store.get(job.audit_id)
        if not report:
            raise HTTPException(status_code=404, detail="audit not found")

        screens_dir = (out_root.resolve() / report.audit_id / "screens")

        def _normalize_shot(value: Any) -> str | None:
            if not value:
                return None
            raw = str(value).strip()
            if not raw:
                return None
            name = Path(raw.replace("\\", "/")).name
            if name and name.lower().endswith(".png"):
                return str((screens_dir / name).resolve())
            return raw

        existing_nums: list[int] = []
        for f in report.findings:
            if f.id.startswith("L2-"):
                suffix = f.id.split("-", 1)[1]
                if suffix.isdigit():
                    existing_nums.append(int(suffix))
        next_l2 = (max(existing_nums) + 1) if existing_nums else 1

        new_findings: list[Finding] = []
        new_screenshots: list[str] = list(report.screenshots)
        valid_sev = {"P0", "P1", "P2"}
        valid_dim = {
            "core_flow",
            "zero_basic_errors",
            "no_critical_bugs",
            "zero_invented_friction",
            "no_overbuilding",
        }
        valid_rc = {
            "model_impl",
            "blueprint_compiler",
            "scaffold_runtime",
            "self_test_gap",
            "unknown",
        }
        stored_findings: list[dict[str, Any]] = []
        for raw in req.findings:
            if not isinstance(raw, dict):
                continue
            severity = str(raw.get("severity") or "P2").upper()
            if severity not in valid_sev:
                severity = "P2"
            dimension = str(raw.get("dimension") or "core_flow").strip()
            if dimension not in valid_dim:
                dimension = "core_flow"
            root_cause = str(raw.get("root_cause") or "model_impl").strip()
            if root_cause not in valid_rc:
                root_cause = "model_impl"
            title = str(raw.get("title") or "").strip()
            detail = str(raw.get("detail") or "").strip()
            if not title and not detail:
                continue
            if not title:
                title = detail[:60]
            deduction_raw = raw.get("deduction")
            try:
                deduction = int(deduction_raw)
            except (TypeError, ValueError):
                deduction = DEFAULT_DEDUCTION[severity]
            deduction = max(0, deduction)

            steps: list[ReproStep] = []
            for i, st in enumerate(raw.get("repro_steps") or [], 1):
                if not isinstance(st, dict):
                    continue
                shot = _normalize_shot(st.get("screenshot"))
                steps.append(
                    ReproStep(
                        step=int(st.get("step") or i),
                        action=str(st.get("action") or ""),
                        expected=str(st.get("expected") or ""),
                        actual=str(st.get("actual") or ""),
                        screenshot=shot,
                    )
                )
                if shot and shot not in new_screenshots:
                    new_screenshots.append(shot)
            shot_main = _normalize_shot(raw.get("screenshot"))
            if not shot_main and steps:
                for st in reversed(steps):
                    if st.screenshot:
                        shot_main = st.screenshot
                        break
            if shot_main and shot_main not in new_screenshots:
                new_screenshots.append(shot_main)
            fid = f"L2-{next_l2:02d}"
            next_l2 += 1
            finding = Finding(
                id=fid,
                probe="layer2_exploratory",
                severity=severity,  # type: ignore[arg-type]
                dimension=dimension,  # type: ignore[arg-type]
                title=title,
                detail=detail or title,
                deduction=deduction,
                repro=str(raw.get("repro") or ""),
                repro_steps=steps,
                evidence=str(raw.get("evidence") or ""),
                screenshot=shot_main,
                missed_by_self_test=True,
                root_cause=root_cause,  # type: ignore[arg-type]
            )
            new_findings.append(finding)
            stored_findings.append(finding.model_dump(mode="json"))

        # Include every screenshot uploaded for this audit (even if not attached to a finding).
        if screens_dir.is_dir():
            for png in sorted(screens_dir.glob("*.png")):
                resolved_shot = str(png.resolve())
                if resolved_shot not in new_screenshots:
                    new_screenshots.append(resolved_shot)

        all_findings = [*report.findings, *new_findings]
        sev_order = {"P0": 0, "P1": 1, "P2": 2}
        all_findings.sort(key=lambda f: (sev_order.get(f.severity, 9), f.id))

        probes = [p for p in report.probes if p.name != "layer2_exploratory"]
        probes.append(
            ProbeSummary(
                name="layer2_exploratory",
                status="ok",
                detail=req.summary_detail or f"Layer 2 深度试跑新增 {len(new_findings)} 项缺陷",
                stats={
                    "findings_added": len(new_findings),
                    "missions": len(req.missions),
                },
            )
        )
        updated_report = evaluate_findings(
            audit_id=report.audit_id,
            target_name=report.target_name,
            base_url=report.base_url,
            findings=all_findings,
            probes=probes,
            screenshots=new_screenshots,
            agent=report.agent,
            model=report.model,
            mode=report.mode,
            session_id=report.session_id,
            token_usage=report.token_usage,
        )
        updated_report = updated_report.model_copy(
            update={
                "created_at": report.created_at,
                "layer2_job_id": job.job_id,
            }
        )
        write_report_bundle(updated_report, out_root / report.audit_id)
        store.save(updated_report)

        updated_job = store.complete_layer2_job(
            job_id,
            runner.runner_id,
            findings_added=len(new_findings),
            missions=req.missions or None,
            log_entry={
                "phase": "completed",
                "message": f"Layer 2 终审提交 {len(new_findings)} 项缺陷",
            },
            findings=stored_findings,
        )
        return {
            "job": updated_job.model_dump(mode="json") if updated_job else job.model_dump(mode="json"),
            "findings_added": len(new_findings),
            "report": updated_report.model_dump(mode="json"),
        }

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
