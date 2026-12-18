package contracts

import (
	"encoding/json"
	"strings"
	"testing"
)

const validRunSpecJSON = `{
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
  "metadata": {
    "caller": "blade-agent-ci",
    "trigger": "pr#142"
  }
}`

const validEvidenceBundleJSON = `{
  "schema_version": "octagon-evidence-bundle-v1",
  "attempt_id": "att_20261218_001",
  "run_id": "run_20261218_001",
  "execution_status": "completed",
  "failure_kind": null,
  "provenance": {
    "schema_version": "octagon-attempt-provenance-v1",
    "env_dir_hash": "sha256:aaa",
    "task_hash": "sha256:bbb",
    "input_snapshot_ref": "sha256:ccc",
    "agent": "blade-agent",
    "agent_cli_version": "2612.0.0b41",
    "model_declared": "qianwen/qwen3.8-max",
    "model_verified": "qwen3.8-max",
    "model_integrity": "verified",
    "task_id": "task_001",
    "model_canonical": "qwen3.8-max",
    "judge_model": null,
    "judge_prompt_version": null,
    "rubric_hash": null,
    "rubric_version": "evals-v2.1",
    "manifest_ref": "sha256:ddd",
    "provenance_complete": true,
    "eval_plan_hash": null,
    "scorer_version": null
  },
  "evidence": {
    "atif_uri": "file:///app/data/attempts/att_20261218_001/trajectory.atif.json",
    "artifacts_dir": "file:///app/data/attempts/att_20261218_001/workspace_frozen",
    "artifacts_manifest_hash": "sha256:eee",
    "wire_summary": {
      "coverage": "full",
      "claims_checked": 4,
      "unverified_claims": 0,
      "security_events": []
    }
  },
  "cost": {
    "source": "upstream_usage",
    "status": "settled",
    "total_usd": 0.142,
    "prompt_tokens": 28400,
    "completion_tokens": 6120,
    "duration_seconds": 84.5
  }
}`

const validVerdictJSON = `{
  "schema_version": "octagon-verdict-v1",
  "verdict_id": "vrd_20261218_001",
  "attempt_id": "att_20261218_001",
  "decision": "block",
  "decision_reason": "L2 hard gate failed: excel_reconciliation_balance",
  "provenance": {
    "schema_version": "octagon-attempt-provenance-v1",
    "env_dir_hash": "sha256:aaa",
    "task_hash": "sha256:bbb",
    "input_snapshot_ref": null,
    "agent": "blade-agent",
    "agent_cli_version": null,
    "model_declared": "qianwen/qwen3.8-max",
    "model_verified": "qwen3.8-max",
    "model_integrity": "verified",
    "task_id": null,
    "model_canonical": null,
    "judge_model": null,
    "judge_prompt_version": null,
    "rubric_hash": null,
    "rubric_version": null,
    "manifest_ref": null,
    "provenance_complete": null,
    "eval_plan_hash": "sha256:fff",
    "scorer_version": "evals-v2.1"
  },
  "hard_gates": [
    {
      "id": "runtime_artifact_readable",
      "layer": "L1",
      "status": "passed",
      "probe_certified": true,
      "detail": null
    },
    {
      "id": "excel_reconciliation_balance",
      "layer": "L2",
      "status": "failed",
      "probe_certified": true,
      "detail": "Sheet 'Summary' row 14 diff = +128.50 (expected 0.00)"
    }
  ],
  "soft_findings": [
    {
      "id": "report_clarity",
      "layer": "L3",
      "severity": "warn",
      "detail": "missing note",
      "score_hint": 78
    }
  ],
  "requested_changes": [
    {
      "priority": "high",
      "area": "Summary Sheet",
      "problem": "total off",
      "request": "filter cancelled rows",
      "acceptance_signal": "difference is zero"
    }
  ],
  "diff_vs_baseline": {
    "baseline_verdict_id": "vrd_20261210_baseline",
    "gate_regressions": ["excel_reconciliation_balance"],
    "first_divergence_step": 14,
    "cost_delta_usd": 0.031,
    "duration_delta_seconds": 12.0
  },
  "replay_cmd": "octagon replay --verdict vrd_20261218_001"
}`

func TestSchemaVersionConstants(t *testing.T) {
	if RunSpecSchemaVersion != "octagon-run-spec-v1" ||
		EvidenceBundleSchemaVersion != "octagon-evidence-bundle-v1" ||
		VerdictSchemaVersion != "octagon-verdict-v1" ||
		ProvenanceSchemaVersion != "octagon-attempt-provenance-v1" {
		t.Fatalf("schema versions drifted from backend/contracts.py")
	}
}

func TestParseRunSpecRoundTrip(t *testing.T) {
	spec, err := ParseRunSpec([]byte(validRunSpecJSON))
	if err != nil {
		t.Fatalf("ParseRunSpec: %v", err)
	}
	if spec.SchemaVersion != RunSpecSchemaVersion || spec.RunID != "run_20261218_001" {
		t.Fatalf("unexpected spec: %+v", spec)
	}
	if spec.Target.PolicyMode != "eval_unrestricted" || spec.Assets[0].Kind != "skill" {
		t.Fatalf("unexpected target/assets: %+v", spec)
	}
	if spec.Budget.TimeoutSeconds != 900 || spec.Budget.MaxCostUSD != 2.0 || spec.Budget.Repeats != 1 {
		t.Fatalf("unexpected budget: %+v", spec.Budget)
	}
	encoded, err := json.Marshal(spec)
	if err != nil {
		t.Fatal(err)
	}
	var decoded map[string]any
	if err := json.Unmarshal(encoded, &decoded); err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"schema_version", "run_id", "target", "env_ref", "assets", "budget", "baseline_verdict_id", "metadata"} {
		if _, ok := decoded[key]; !ok {
			t.Fatalf("serialized RunSpec missing %q: %s", key, encoded)
		}
	}
	roundTripped, err := ParseRunSpec(encoded)
	if err != nil {
		t.Fatalf("round-trip parse: %v", err)
	}
	if roundTripped.RunID != spec.RunID || roundTripped.Target != spec.Target {
		t.Fatalf("round-trip mismatch: %+v", roundTripped)
	}
}

func TestParseRunSpecDefaults(t *testing.T) {
	body := `{
	  "run_id": "r1",
	  "target": {"agent": "fake", "model": "m", "policy_mode": "prod_sandbox"},
	  "env_ref": {"name": "env", "version": "v1"},
	  "assets": [],
	  "budget": {"timeout_seconds": 10, "max_cost_usd": 0}
	}`
	spec, err := ParseRunSpec([]byte(body))
	if err != nil {
		t.Fatalf("ParseRunSpec defaults: %v", err)
	}
	if spec.SchemaVersion != RunSpecSchemaVersion {
		t.Fatalf("default schema_version=%q", spec.SchemaVersion)
	}
	if spec.Budget.Repeats != 1 {
		t.Fatalf("default repeats=%d", spec.Budget.Repeats)
	}
	if spec.EnvRef.TaskIDs == nil || len(spec.EnvRef.TaskIDs) != 0 {
		t.Fatalf("task_ids should default to empty list: %#v", spec.EnvRef.TaskIDs)
	}
	if spec.Metadata == nil {
		t.Fatal("metadata should default to empty object")
	}
}

func TestParseRunSpecRejectsInvalidPayloads(t *testing.T) {
	cases := map[string]string{
		"wrong schema":       strings.Replace(validRunSpecJSON, "octagon-run-spec-v1", "octagon-run-spec-v2", 1),
		"unknown field":      strings.Replace(validRunSpecJSON, `"run_id":`, `"extra_field": 1, "run_id":`, 1),
		"missing run_id":     `{"target":{"agent":"a","model":"m","policy_mode":"prod_sandbox"},"env_ref":{"name":"e","version":"v"},"assets":[],"budget":{"timeout_seconds":1,"max_cost_usd":0}}`,
		"invalid policy":     strings.Replace(validRunSpecJSON, "eval_unrestricted", "root", 1),
		"invalid asset kind": strings.Replace(validRunSpecJSON, `"kind": "skill"`, `"kind": "unknown"`, 1),
		"timeout zero":       strings.Replace(validRunSpecJSON, "900", "0", 1),
		"negative cost":      strings.Replace(validRunSpecJSON, "2.0", "-0.1", 1),
		"repeats zero":       strings.Replace(validRunSpecJSON, `"repeats": 1`, `"repeats": 0`, 1),
		"missing assets":     `{"run_id":"r","target":{"agent":"a","model":"m","policy_mode":"prod_sandbox"},"env_ref":{"name":"e","version":"v"},"budget":{"timeout_seconds":1,"max_cost_usd":0}}`,
		"null metadata":      strings.Replace(validRunSpecJSON, `"metadata": {`, `"metadata": null, "unused": {`, 1),
		"null target field":  strings.Replace(validRunSpecJSON, `"agent": "blade-agent"`, `"agent": null`, 1),
		"missing budget":     `{"run_id":"r","target":{"agent":"a","model":"m","policy_mode":"prod_sandbox"},"env_ref":{"name":"e","version":"v"},"assets":[]}`,
	}
	for name, payload := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := ParseRunSpec([]byte(payload)); err == nil {
				t.Fatalf("expected error for %s", name)
			}
		})
	}
}

func TestEvidenceBundleRoundTripAndValidation(t *testing.T) {
	var bundle EvidenceBundle
	if err := json.Unmarshal([]byte(validEvidenceBundleJSON), &bundle); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if err := ValidateEvidenceBundle(bundle); err != nil {
		t.Fatalf("validate: %v", err)
	}
	if bundle.SchemaVersion != EvidenceBundleSchemaVersion || bundle.FailureKind != nil {
		t.Fatalf("unexpected bundle: %+v", bundle)
	}
	if bundle.Provenance.ModelIntegrity == nil || *bundle.Provenance.ModelIntegrity != "verified" {
		t.Fatalf("unexpected provenance: %+v", bundle.Provenance)
	}
	if bundle.Evidence.WireSummary.SecurityEvents == nil {
		t.Fatal("security_events must stay an empty array, not null")
	}
	encoded, err := json.Marshal(bundle)
	if err != nil {
		t.Fatal(err)
	}
	var decoded EvidenceBundle
	if err := json.Unmarshal(encoded, &decoded); err != nil {
		t.Fatal(err)
	}
	if err := ValidateEvidenceBundle(decoded); err != nil {
		t.Fatalf("round-trip validate: %v", err)
	}
	var raw map[string]any
	if err := json.Unmarshal(encoded, &raw); err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"schema_version", "attempt_id", "run_id", "execution_status", "failure_kind", "provenance", "evidence", "cost"} {
		if _, ok := raw[key]; !ok {
			t.Fatalf("serialized EvidenceBundle missing %q", key)
		}
	}
}

func TestEvidenceBundleRejectsInvalidEnums(t *testing.T) {
	var bundle EvidenceBundle
	if err := json.Unmarshal([]byte(validEvidenceBundleJSON), &bundle); err != nil {
		t.Fatal(err)
	}
	bundle.FailureKind = strPtr("unknown")
	if err := ValidateEvidenceBundle(bundle); err == nil {
		t.Fatal("expected invalid failure_kind error")
	}
	bundle.FailureKind = nil
	bundle.Provenance.ModelIntegrity = strPtr("guessed")
	if err := ValidateEvidenceBundle(bundle); err == nil {
		t.Fatal("expected invalid model_integrity error")
	}
	bundle.Provenance.ModelIntegrity = strPtr("verified")
	bundle.Evidence.WireSummary.Coverage = "sometimes"
	if err := ValidateEvidenceBundle(bundle); err == nil {
		t.Fatal("expected invalid wire coverage error")
	}
}

func TestProvenanceAcceptsLegacyColumnAliases(t *testing.T) {
	var provenance ProvenanceSnapshot
	err := json.Unmarshal([]byte(`{"task_content_hash":"sha256:task","agent_name":"blade-agent"}`), &provenance)
	if err != nil {
		t.Fatal(err)
	}
	if provenance.SchemaVersion != ProvenanceSchemaVersion {
		t.Fatalf("schema_version=%q", provenance.SchemaVersion)
	}
	if provenance.TaskHash == nil || *provenance.TaskHash != "sha256:task" {
		t.Fatalf("task_hash alias not mapped: %+v", provenance)
	}
	if provenance.Agent == nil || *provenance.Agent != "blade-agent" {
		t.Fatalf("agent_name alias not mapped: %+v", provenance)
	}
	encoded, err := json.Marshal(provenance)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(encoded), "task_content_hash") || strings.Contains(string(encoded), "agent_name") {
		t.Fatalf("output must use canonical field names: %s", encoded)
	}
}

func TestVerdictRoundTripAndValidation(t *testing.T) {
	var verdict Verdict
	if err := json.Unmarshal([]byte(validVerdictJSON), &verdict); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if err := ValidateVerdict(verdict); err != nil {
		t.Fatalf("validate: %v", err)
	}
	if verdict.Decision != "block" || len(verdict.HardGates) != 2 || len(verdict.SoftFindings) != 1 {
		t.Fatalf("unexpected verdict: %+v", verdict)
	}
	encoded, err := json.Marshal(verdict)
	if err != nil {
		t.Fatal(err)
	}
	var decoded Verdict
	if err := json.Unmarshal(encoded, &decoded); err != nil {
		t.Fatal(err)
	}
	if err := ValidateVerdict(decoded); err != nil {
		t.Fatalf("round-trip validate: %v", err)
	}
	var raw map[string]any
	if err := json.Unmarshal(encoded, &raw); err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"schema_version", "verdict_id", "attempt_id", "decision", "decision_reason", "provenance", "hard_gates", "soft_findings", "requested_changes", "diff_vs_baseline", "replay_cmd"} {
		if _, ok := raw[key]; !ok {
			t.Fatalf("serialized Verdict missing %q", key)
		}
	}
}

func TestVerdictRejectsInvalidEnums(t *testing.T) {
	var verdict Verdict
	if err := json.Unmarshal([]byte(validVerdictJSON), &verdict); err != nil {
		t.Fatal(err)
	}
	verdict.Decision = "maybe"
	if err := ValidateVerdict(verdict); err == nil {
		t.Fatal("expected invalid decision error")
	}
	verdict.Decision = "infra_error"
	if err := ValidateVerdict(verdict); err != nil {
		t.Fatalf("infra_error must be a valid decision: %v", err)
	}
	verdict.HardGates[0].Layer = "L3"
	if err := ValidateVerdict(verdict); err == nil {
		t.Fatal("expected invalid hard gate layer error")
	}
	verdict.HardGates[0].Layer = "L1"
	verdict.RequestedChanges[0].Priority = "urgent"
	if err := ValidateVerdict(verdict); err == nil {
		t.Fatal("expected invalid priority error")
	}
}

func strPtr(v string) *string { return &v }
