// Package contracts defines the three v1 platform boundary contracts shared
// between the Python kernel (open-agent-octagon/backend/contracts.py) and the
// Go execution kernel.
//
// The JSON field names, nullability, enum values and schema versions are kept
// 100% aligned with backend/contracts.py:
//
//   - RunSpec        octagon-run-spec-v1        caller -> execution kernel
//   - EvidenceBundle octagon-evidence-bundle-v1 execution kernel -> scorer
//   - Verdict        octagon-verdict-v1         scorer -> all callers
package contracts

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
)

const (
	RunSpecSchemaVersion        = "octagon-run-spec-v1"
	EvidenceBundleSchemaVersion = "octagon-evidence-bundle-v1"
	VerdictSchemaVersion        = "octagon-verdict-v1"
	ProvenanceSchemaVersion     = "octagon-attempt-provenance-v1"
)

// ---------- Contract 1: RunSpec ---------------------------------------------

type AssetRef struct {
	Kind         string `json:"kind"`
	Source       string `json:"source"`
	AssetID      string `json:"asset_id"`
	SnapshotHash string `json:"snapshot_hash"`
}

type TargetSpec struct {
	Agent      string `json:"agent"`
	Model      string `json:"model"`
	PolicyMode string `json:"policy_mode"`
}

type EnvRef struct {
	Name    string   `json:"name"`
	Version string   `json:"version"`
	TaskIDs []string `json:"task_ids"`
}

type BudgetSpec struct {
	TimeoutSeconds int     `json:"timeout_seconds"`
	MaxCostUSD     float64 `json:"max_cost_usd"`
	Repeats        int     `json:"repeats"`
}

type RunSpec struct {
	SchemaVersion     string         `json:"schema_version"`
	RunID             string         `json:"run_id"`
	Target            TargetSpec     `json:"target"`
	EnvRef            EnvRef         `json:"env_ref"`
	Assets            []AssetRef     `json:"assets"`
	Budget            BudgetSpec     `json:"budget"`
	BaselineVerdictID *string        `json:"baseline_verdict_id"`
	Metadata          map[string]any `json:"metadata"`
}

// ---------- Contract 2: EvidenceBundle --------------------------------------

// ProvenanceSnapshot mirrors backend/contracts.py::ProvenanceSnapshot. All
// nullable fields are pointers so they serialize as JSON null, matching
// Pydantic's model_dump(mode="json").
type ProvenanceSnapshot struct {
	SchemaVersion      string  `json:"schema_version"`
	EnvDirHash         *string `json:"env_dir_hash"`
	TaskHash           *string `json:"task_hash"`
	InputSnapshotRef   *string `json:"input_snapshot_ref"`
	Agent              *string `json:"agent"`
	AgentCLIVersion    *string `json:"agent_cli_version"`
	ModelDeclared      *string `json:"model_declared"`
	ModelVerified      *string `json:"model_verified"`
	ModelIntegrity     *string `json:"model_integrity"`
	TaskID             *string `json:"task_id"`
	ModelCanonical     *string `json:"model_canonical"`
	JudgeModel         *string `json:"judge_model"`
	JudgePromptVersion *string `json:"judge_prompt_version"`
	RubricHash         *string `json:"rubric_hash"`
	RubricVersion      *string `json:"rubric_version"`
	ManifestRef        *string `json:"manifest_ref"`
	ProvenanceComplete *bool   `json:"provenance_complete"`
	EvalPlanHash       *string `json:"eval_plan_hash"`
	ScorerVersion      *string `json:"scorer_version"`
}

type WireSummary struct {
	Coverage         string           `json:"coverage"`
	ClaimsChecked    int              `json:"claims_checked"`
	UnverifiedClaims int              `json:"unverified_claims"`
	SecurityEvents   []map[string]any `json:"security_events"`
}

type EvidencePayload struct {
	AtifURI               *string     `json:"atif_uri"`
	ArtifactsDir          *string     `json:"artifacts_dir"`
	ArtifactsManifestHash *string     `json:"artifacts_manifest_hash"`
	WireSummary           WireSummary `json:"wire_summary"`
}

type CostSummary struct {
	Source           string   `json:"source"`
	Status           string   `json:"status"`
	TotalUSD         *float64 `json:"total_usd"`
	PromptTokens     *int     `json:"prompt_tokens"`
	CompletionTokens *int     `json:"completion_tokens"`
	DurationSeconds  *float64 `json:"duration_seconds"`
}

type EvidenceBundle struct {
	SchemaVersion   string             `json:"schema_version"`
	AttemptID       string             `json:"attempt_id"`
	RunID           string             `json:"run_id"`
	ExecutionStatus string             `json:"execution_status"`
	FailureKind     *string            `json:"failure_kind"`
	Provenance      ProvenanceSnapshot `json:"provenance"`
	Evidence        EvidencePayload    `json:"evidence"`
	Cost            CostSummary        `json:"cost"`
}

// ---------- Contract 3: Verdict ---------------------------------------------

type HardGateResult struct {
	ID             string  `json:"id"`
	Layer          string  `json:"layer"`
	Status         string  `json:"status"`
	ProbeCertified bool    `json:"probe_certified"`
	Detail         *string `json:"detail"`
}

type SoftFinding struct {
	ID        string   `json:"id"`
	Layer     string   `json:"layer"`
	Severity  string   `json:"severity"`
	Detail    string   `json:"detail"`
	ScoreHint *float64 `json:"score_hint"`
}

type RequestedChangeItem struct {
	Priority         string `json:"priority"`
	Area             string `json:"area"`
	Problem          string `json:"problem"`
	Request          string `json:"request"`
	AcceptanceSignal string `json:"acceptance_signal"`
}

type BaselineDiff struct {
	BaselineVerdictID   string   `json:"baseline_verdict_id"`
	GateRegressions     []string `json:"gate_regressions"`
	FirstDivergenceStep *int     `json:"first_divergence_step"`
	CostDeltaUSD        *float64 `json:"cost_delta_usd"`
	DurationDeltaSec    *float64 `json:"duration_delta_seconds"`
}

type Verdict struct {
	SchemaVersion    string                `json:"schema_version"`
	VerdictID        string                `json:"verdict_id"`
	AttemptID        string                `json:"attempt_id"`
	Decision         string                `json:"decision"`
	DecisionReason   string                `json:"decision_reason"`
	Provenance       ProvenanceSnapshot    `json:"provenance"`
	HardGates        []HardGateResult      `json:"hard_gates"`
	SoftFindings     []SoftFinding         `json:"soft_findings"`
	RequestedChanges []RequestedChangeItem `json:"requested_changes"`
	DiffVsBaseline   *BaselineDiff         `json:"diff_vs_baseline"`
	ReplayCmd        string                `json:"replay_cmd"`
}

// ---------- Enum validation helpers -----------------------------------------

func validAssetKind(v string) bool {
	switch v {
	case "skill", "solution", "plugin", "miniapp":
		return true
	}
	return false
}

func validPolicyMode(v string) bool {
	return v == "eval_unrestricted" || v == "prod_sandbox"
}

func validWireCoverage(v string) bool {
	return v == "full" || v == "partial" || v == "none"
}

func validFailureKind(v string) bool {
	switch v {
	case "infra", "agent", "timeout", "model_integrity":
		return true
	}
	return false
}

func validModelIntegrity(v string) bool {
	return v == "not_observed" || v == "verified" || v == "violated"
}

func validDecision(v string) bool {
	switch v {
	case "pass", "warn", "block", "infra_error":
		return true
	}
	return false
}

func validPriority(v string) bool {
	return v == "high" || v == "medium" || v == "low"
}

// ---------- Strict RunSpec parsing ------------------------------------------

type assetWire struct {
	Kind         *string `json:"kind"`
	Source       *string `json:"source"`
	AssetID      *string `json:"asset_id"`
	SnapshotHash *string `json:"snapshot_hash"`
}

type targetWire struct {
	Agent      *string `json:"agent"`
	Model      *string `json:"model"`
	PolicyMode *string `json:"policy_mode"`
}

type envRefWire struct {
	Name    *string   `json:"name"`
	Version *string   `json:"version"`
	TaskIDs *[]string `json:"task_ids"`
}

type budgetWire struct {
	TimeoutSeconds *int     `json:"timeout_seconds"`
	MaxCostUSD     *float64 `json:"max_cost_usd"`
	Repeats        *int     `json:"repeats"`
}

type runSpecWire struct {
	SchemaVersion     *string        `json:"schema_version"`
	RunID             *string        `json:"run_id"`
	Target            *targetWire    `json:"target"`
	EnvRef            *envRefWire    `json:"env_ref"`
	Assets            *[]assetWire   `json:"assets"`
	Budget            *budgetWire    `json:"budget"`
	BaselineVerdictID *string        `json:"baseline_verdict_id"`
	Metadata          map[string]any `json:"metadata"`
}

func decodeStrict(data []byte, dst any) error {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	if err := dec.Decode(dst); err != nil {
		return err
	}
	var extra any
	if err := dec.Decode(&extra); !errors.Is(err, io.EOF) {
		if err == nil {
			return errors.New("unexpected trailing JSON value")
		}
		return err
	}
	return nil
}

// ParseRunSpec strictly parses and validates an octagon-run-spec-v1 payload:
// unknown fields, missing required fields, explicit nulls for required fields,
// invalid enum values and out-of-range budget constraints are all rejected.
func ParseRunSpec(data []byte) (RunSpec, error) {
	// Detect explicit null for optional-but-optional-nullable metadata/task_ids
	// before struct decoding blurs missing vs null.
	var raw map[string]json.RawMessage
	rawDec := json.NewDecoder(bytes.NewReader(data))
	if err := rawDec.Decode(&raw); err != nil {
		return RunSpec{}, fmt.Errorf("invalid run spec json: %w", err)
	}
	if raw == nil {
		return RunSpec{}, errors.New("run spec must be a JSON object")
	}
	if v, ok := raw["metadata"]; ok && bytes.Equal(bytes.TrimSpace(v), []byte("null")) {
		return RunSpec{}, errors.New("metadata must not be null")
	}

	var wire runSpecWire
	if err := decodeStrict(data, &wire); err != nil {
		return RunSpec{}, fmt.Errorf("invalid run spec: %w", err)
	}
	if wire.SchemaVersion == nil {
		defaultVersion := RunSpecSchemaVersion
		wire.SchemaVersion = &defaultVersion
	}
	if *wire.SchemaVersion != RunSpecSchemaVersion {
		return RunSpec{}, fmt.Errorf("schema_version must be %q", RunSpecSchemaVersion)
	}
	if wire.RunID == nil {
		return RunSpec{}, errors.New("run_id is required")
	}
	if wire.Target == nil {
		return RunSpec{}, errors.New("target is required")
	}
	if wire.Target.Agent == nil || wire.Target.Model == nil || wire.Target.PolicyMode == nil {
		return RunSpec{}, errors.New("target.agent, target.model and target.policy_mode are required")
	}
	if !validPolicyMode(*wire.Target.PolicyMode) {
		return RunSpec{}, fmt.Errorf("invalid target.policy_mode: %q", *wire.Target.PolicyMode)
	}
	if wire.EnvRef == nil {
		return RunSpec{}, errors.New("env_ref is required")
	}
	if wire.EnvRef.Name == nil || wire.EnvRef.Version == nil {
		return RunSpec{}, errors.New("env_ref.name and env_ref.version are required")
	}
	taskIDs := []string{}
	if wire.EnvRef.TaskIDs != nil {
		taskIDs = append(taskIDs, (*wire.EnvRef.TaskIDs)...)
	}
	if wire.Assets == nil {
		return RunSpec{}, errors.New("assets is required")
	}
	assets := make([]AssetRef, 0, len(*wire.Assets))
	for i, item := range *wire.Assets {
		if item.Kind == nil || item.Source == nil || item.AssetID == nil || item.SnapshotHash == nil {
			return RunSpec{}, fmt.Errorf("assets[%d] requires kind, source, asset_id and snapshot_hash", i)
		}
		if !validAssetKind(*item.Kind) {
			return RunSpec{}, fmt.Errorf("invalid assets[%d].kind: %q", i, *item.Kind)
		}
		assets = append(assets, AssetRef{
			Kind:         *item.Kind,
			Source:       *item.Source,
			AssetID:      *item.AssetID,
			SnapshotHash: *item.SnapshotHash,
		})
	}
	if wire.Budget == nil {
		return RunSpec{}, errors.New("budget is required")
	}
	if wire.Budget.TimeoutSeconds == nil || wire.Budget.MaxCostUSD == nil {
		return RunSpec{}, errors.New("budget.timeout_seconds and budget.max_cost_usd are required")
	}
	if *wire.Budget.TimeoutSeconds <= 0 {
		return RunSpec{}, errors.New("budget.timeout_seconds must be greater than 0")
	}
	if *wire.Budget.MaxCostUSD < 0 {
		return RunSpec{}, errors.New("budget.max_cost_usd must be greater than or equal to 0")
	}
	repeats := 1
	if wire.Budget.Repeats != nil {
		repeats = *wire.Budget.Repeats
	}
	if repeats < 1 {
		return RunSpec{}, errors.New("budget.repeats must be greater than or equal to 1")
	}
	metadata := wire.Metadata
	if metadata == nil {
		metadata = map[string]any{}
	}
	return RunSpec{
		SchemaVersion:     *wire.SchemaVersion,
		RunID:             *wire.RunID,
		Target:            TargetSpec{Agent: *wire.Target.Agent, Model: *wire.Target.Model, PolicyMode: *wire.Target.PolicyMode},
		EnvRef:            EnvRef{Name: *wire.EnvRef.Name, Version: *wire.EnvRef.Version, TaskIDs: taskIDs},
		Assets:            assets,
		Budget:            BudgetSpec{TimeoutSeconds: *wire.Budget.TimeoutSeconds, MaxCostUSD: *wire.Budget.MaxCostUSD, Repeats: repeats},
		BaselineVerdictID: wire.BaselineVerdictID,
		Metadata:          metadata,
	}, nil
}

// ---------- Provenance alias-aware unmarshaling ------------------------------

// UnmarshalJSON accepts the provenance.py column aliases task_content_hash and
// agent_name in addition to the canonical task_hash / agent fields, matching
// Pydantic's AliasChoices validation while always marshaling canonical names.
func (p *ProvenanceSnapshot) UnmarshalJSON(data []byte) error {
	type alias ProvenanceSnapshot
	wire := struct {
		*alias
		TaskContentHash *string `json:"task_content_hash"`
		AgentName       *string `json:"agent_name"`
	}{alias: (*alias)(p)}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if p.TaskHash == nil {
		p.TaskHash = wire.TaskContentHash
	}
	if p.Agent == nil {
		p.Agent = wire.AgentName
	}
	if p.SchemaVersion == "" {
		p.SchemaVersion = ProvenanceSchemaVersion
	}
	return nil
}

// ---------- Validation helpers ----------------------------------------------

func ValidateProvenance(p ProvenanceSnapshot) error {
	if p.SchemaVersion != ProvenanceSchemaVersion {
		return fmt.Errorf("provenance.schema_version must be %q", ProvenanceSchemaVersion)
	}
	if p.ModelIntegrity != nil && !validModelIntegrity(*p.ModelIntegrity) {
		return fmt.Errorf("invalid provenance.model_integrity: %q", *p.ModelIntegrity)
	}
	return nil
}

func ValidateEvidenceBundle(b EvidenceBundle) error {
	if b.SchemaVersion != EvidenceBundleSchemaVersion {
		return fmt.Errorf("schema_version must be %q", EvidenceBundleSchemaVersion)
	}
	if b.AttemptID == "" {
		return errors.New("attempt_id is required")
	}
	if b.RunID == "" {
		return errors.New("run_id is required")
	}
	if b.ExecutionStatus == "" {
		return errors.New("execution_status is required")
	}
	if b.FailureKind != nil && !validFailureKind(*b.FailureKind) {
		return fmt.Errorf("invalid failure_kind: %q", *b.FailureKind)
	}
	if err := ValidateProvenance(b.Provenance); err != nil {
		return err
	}
	if !validWireCoverage(b.Evidence.WireSummary.Coverage) {
		return fmt.Errorf("invalid evidence.wire_summary.coverage: %q", b.Evidence.WireSummary.Coverage)
	}
	if b.Evidence.WireSummary.ClaimsChecked < 0 || b.Evidence.WireSummary.UnverifiedClaims < 0 {
		return errors.New("wire summary claim counts must be non-negative")
	}
	if b.Evidence.WireSummary.SecurityEvents == nil {
		return errors.New("evidence.wire_summary.security_events must be a list")
	}
	if b.Cost.PromptTokens != nil && *b.Cost.PromptTokens < 0 {
		return errors.New("cost.prompt_tokens must be non-negative")
	}
	if b.Cost.CompletionTokens != nil && *b.Cost.CompletionTokens < 0 {
		return errors.New("cost.completion_tokens must be non-negative")
	}
	if b.Cost.DurationSeconds != nil && *b.Cost.DurationSeconds < 0 {
		return errors.New("cost.duration_seconds must be non-negative")
	}
	return nil
}

func ValidateVerdict(v Verdict) error {
	if v.SchemaVersion != VerdictSchemaVersion {
		return fmt.Errorf("schema_version must be %q", VerdictSchemaVersion)
	}
	if v.Decision == "" || !validDecision(v.Decision) {
		return fmt.Errorf("invalid decision: %q", v.Decision)
	}
	if err := ValidateProvenance(v.Provenance); err != nil {
		return err
	}
	if v.HardGates == nil {
		return errors.New("hard_gates must be a list")
	}
	for i, gate := range v.HardGates {
		if gate.Layer != "L1" && gate.Layer != "L2" {
			return fmt.Errorf("invalid hard_gates[%d].layer: %q", i, gate.Layer)
		}
	}
	if v.SoftFindings == nil {
		return errors.New("soft_findings must be a list")
	}
	for i, finding := range v.SoftFindings {
		if finding.Layer != "L3" {
			return fmt.Errorf("invalid soft_findings[%d].layer: %q", i, finding.Layer)
		}
	}
	if v.RequestedChanges == nil {
		return errors.New("requested_changes must be a list")
	}
	for i, change := range v.RequestedChanges {
		if !validPriority(change.Priority) {
			return fmt.Errorf("invalid requested_changes[%d].priority: %q", i, change.Priority)
		}
	}
	if v.DiffVsBaseline != nil && v.DiffVsBaseline.GateRegressions == nil {
		return errors.New("diff_vs_baseline.gate_regressions must be a list")
	}
	return nil
}
