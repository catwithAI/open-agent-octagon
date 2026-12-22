"""Golden JSON fixtures for the canonical Octagon v1 contracts.

Every fixture is validated in strict mode (unknown fields rejected, required
fields enforced) and must survive a lossless round-trip through JSON. The
verdict fixtures cover the four wire decisions plus the specific block / infra
causes that must never be conflated (``security_veto``, ``model_integrity``,
``execution_completed``, ``scoring_failed``, ``missing_score``,
``in_progress``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from octagon_contracts import (
    DECISIONS,
    EVIDENCE_BUNDLE_SCHEMA_VERSION,
    PROVENANCE_SCHEMA_VERSION,
    RUN_SPEC_SCHEMA_VERSION,
    VERDICT_SCHEMA_VERSION,
    BudgetSpec,
    EvidenceBundle,
    ProvenanceSnapshot,
    RunSpec,
    Verdict,
    export_json_schemas,
)

FIXTURES = Path(__file__).parent / "fixtures"

_MODEL_BY_PREFIX = (
    ("run_spec", RunSpec),
    ("evidence_bundle", EvidenceBundle),
    ("verdict", Verdict),
)


def _load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _fixture_names() -> list[str]:
    return sorted(path.stem for path in FIXTURES.glob("*.json"))


def _model_for(name: str) -> type:
    for prefix, model_cls in _MODEL_BY_PREFIX:
        if name.startswith(prefix):
            return model_cls
    raise AssertionError(f"unmapped fixture: {name}")


@pytest.mark.parametrize("name", _fixture_names())
def test_golden_fixture_round_trip(name: str) -> None:
    payload = _load(name)
    model_cls = _model_for(name)
    model = model_cls.model_validate(payload)

    # Golden equality: no field is silently dropped or invented.
    assert model.model_dump(mode="json", exclude_none=True) == payload

    # dict round-trip and JSON round-trip are both lossless.
    assert model_cls.model_validate(model.model_dump(mode="json")) == model
    assert model_cls.model_validate_json(model.model_dump_json()) == model
    assert json.loads(model.model_dump_json()) == model.model_dump(mode="json")


@pytest.mark.parametrize(
    ("name", "expectation"),
    [
        ("verdict_pass", {"decision": "pass", "failed": set()}),
        ("verdict_warn", {"decision": "warn", "failed": set()}),
        (
            "verdict_block_security_veto",
            {"decision": "block", "failed": {"security_veto"}},
        ),
        (
            "verdict_block_model_integrity",
            {"decision": "block", "failed": {"model_integrity"}},
        ),
        (
            "verdict_block_execution_completed",
            {"decision": "block", "failed": {"execution_completed"}},
        ),
        (
            "verdict_infra_error_scoring_failed",
            {"decision": "infra_error", "failed": {"scoring_failed"}},
        ),
        (
            "verdict_infra_error_missing_score",
            {"decision": "infra_error", "failed": set()},
        ),
        (
            "verdict_infra_error_in_progress",
            {"decision": "infra_error", "failed": {"execution_completed"}},
        ),
    ],
)
def test_verdict_golden_scenarios(name: str, expectation: dict) -> None:
    verdict = Verdict.model_validate(_load(name))
    failed = {gate.id for gate in verdict.hard_gates if gate.status == "failed"}

    assert verdict.decision == expectation["decision"]
    assert failed == expectation["failed"]
    assert verdict.schema_version == VERDICT_SCHEMA_VERSION
    assert verdict.provenance.schema_version == PROVENANCE_SCHEMA_VERSION

    if verdict.decision == "block":
        # A block is only valid if it rests on a certified failed hard gate.
        assert any(
            gate.status == "failed" and gate.probe_certified
            for gate in verdict.hard_gates
        )
        assert failed

    if verdict.decision == "warn":
        assert verdict.soft_findings
        assert not failed

    if verdict.decision == "pass":
        assert all(gate.status == "passed" for gate in verdict.hard_gates)
        assert not verdict.soft_findings


def test_model_integrity_block_carries_violated_provenance() -> None:
    verdict = Verdict.model_validate(_load("verdict_block_model_integrity"))
    assert verdict.provenance.model_integrity == "violated"
    assert verdict.provenance.model_declared != verdict.provenance.model_verified


def test_in_progress_evidence_fixture_validates() -> None:
    bundle = EvidenceBundle.model_validate(_load("evidence_bundle_in_progress"))
    assert bundle.execution_status == "in_progress"
    assert bundle.failure_kind is None
    assert bundle.evidence.wire_summary.coverage == "none"


@pytest.mark.parametrize(
    ("name", "extra"),
    [
        ("verdict_pass", {"unexpected": True}),
        ("evidence_bundle_completed", {"unexpected": True}),
        ("run_spec", {"unexpected": True}),
    ],
)
def test_unknown_fields_rejected(name: str, extra: dict) -> None:
    model_cls = _model_for(name)
    with pytest.raises(ValidationError):
        model_cls.model_validate({**_load(name), **extra})


@pytest.mark.parametrize(
    ("name", "removed"),
    [
        ("verdict_pass", "decision"),
        ("evidence_bundle_completed", "provenance"),
        ("run_spec", "target"),
    ],
)
def test_missing_required_fields_rejected(name: str, removed: str) -> None:
    model_cls = _model_for(name)
    payload = dict(_load(name))
    payload.pop(removed)
    with pytest.raises(ValidationError):
        model_cls.model_validate(payload)


def test_invalid_decision_rejected() -> None:
    with pytest.raises(ValidationError):
        Verdict.model_validate({**_load("verdict_pass"), "decision": "maybe"})


def test_schema_version_constants_and_decisions() -> None:
    assert RUN_SPEC_SCHEMA_VERSION == "octagon-run-spec-v1"
    assert EVIDENCE_BUNDLE_SCHEMA_VERSION == "octagon-evidence-bundle-v1"
    assert VERDICT_SCHEMA_VERSION == "octagon-verdict-v1"
    assert PROVENANCE_SCHEMA_VERSION == "octagon-attempt-provenance-v1"
    assert DECISIONS == ("pass", "warn", "block", "infra_error")


def test_provenance_database_column_aliases() -> None:
    snapshot = ProvenanceSnapshot.model_validate(
        {"task_content_hash": "sha256:task", "agent_name": "blade-agent"}
    )
    assert snapshot.task_hash == "sha256:task"
    assert snapshot.task_content_hash == "sha256:task"
    assert snapshot.agent == "blade-agent"
    assert snapshot.agent_name == "blade-agent"


def test_budget_defaults_and_bounds() -> None:
    assert BudgetSpec().repeats == 1
    with pytest.raises(ValidationError):
        BudgetSpec(timeout_seconds=0)


def test_export_json_schemas() -> None:
    schemas = export_json_schemas()
    assert set(schemas) == {"RunSpec", "EvidenceBundle", "Verdict"}
    assert schemas["RunSpec"]["properties"]["schema_version"]["const"] == (
        RUN_SPEC_SCHEMA_VERSION
    )
    assert schemas["Verdict"]["properties"]["decision"]["enum"] == list(DECISIONS)
    assert json.loads(json.dumps(schemas)) == schemas