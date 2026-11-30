import { useCallback, useEffect, useMemo, useRef, useState } from "react";

export interface DecisionForkStep {
  step_index: number;
  step_id: string;
  action_kind: string;
  tool_name: string | null;
  action_signature: string;
  summary: string;
  status: "ok" | "error" | "unknown" | string;
  duration_ms: number | null;
  cost_usd: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
}

export interface AttributionEvidenceItem {
  step_index: number | null;
  step_id: string | null;
  quote: string;
  reason: string;
  target_anchor: string;
}

export interface AttributionFinding {
  dimension?: string | null;
  score_value?: number | null;
  root_cause: string;
  category: string;
  severity: string;
  summary: string;
  evidence: AttributionEvidenceItem[];
}

export interface DecisionForkAttempt {
  attempt_id: string;
  agent: string;
  model: string | null;
  status: string;
  score: number | null;
  duration_ms: number | null;
  cost_usd: number | null;
  step_count: number;
  attribution: AttributionFinding[];
  pairwise_wins: number;
}

export interface PairwiseVerdict {
  winner_attempt_id: string | null;
  summary: string;
  margin: number | null;
  dimension_verdicts?: Array<{
    dimension?: string;
    winner_attempt_id?: string | null;
    rationale?: string;
    margin?: number | null;
  }>;
}

export interface AlignedStepRow {
  step_index: number;
  is_divergent: boolean;
  is_first_divergence: boolean;
  left: DecisionForkStep | null;
  right: DecisionForkStep | null;
}

export interface DecisionForkPair {
  attempt_a_id: string;
  attempt_b_id: string;
  agent_a: string;
  agent_b: string;
  model_a: string | null;
  model_b: string | null;
  shared_prefix_steps: number;
  first_divergence_step: number | null;
  divergence_reason: string;
  cost_delta_usd: number | null;
  duration_delta_ms: number | null;
  score_delta: number | null;
  pairwise_verdict: PairwiseVerdict | null;
  aligned_steps: AlignedStepRow[];
  truncated: boolean;
}

export interface DecisionForkResponse {
  run_id: string;
  env_name?: string;
  task_id?: string;
  status?: string;
  attempts: DecisionForkAttempt[];
  pairs: DecisionForkPair[];
}

export interface DecisionForkDiffProps {
  runId: string;
  onJumpToAttemptStep?: (attemptId: string, stepIndex: number) => void;
}

function attemptLabel(agent: string, model: string | null, allSameAgent: boolean): string {
  if (allSameAgent && model) return `${agent} (${model})`;
  return model ? `${agent} · ${model}` : agent;
}

function formatScoreDelta(delta: number | null): string {
  if (delta == null) return "—";
  const sign = delta > 0 ? "+" : "";
  return `${sign}${Number.isInteger(delta) ? delta : delta.toFixed(1)}`;
}

function formatCostDelta(delta: number | null): string {
  if (delta == null) return "—";
  const sign = delta > 0 ? "+" : delta < 0 ? "-" : "";
  return `${sign}$${Math.abs(delta).toFixed(4)}`;
}

function formatDurationDelta(deltaMs: number | null): string {
  if (deltaMs == null) return "—";
  const sign = deltaMs > 0 ? "+" : deltaMs < 0 ? "-" : "";
  const abs = Math.abs(deltaMs);
  if (abs < 1000) return `${sign}${abs}ms`;
  return `${sign}${(abs / 1000).toFixed(1)}s`;
}

function formatStepMeta(step: DecisionForkStep): string {
  const parts: string[] = [];
  if (step.duration_ms != null) {
    parts.push(step.duration_ms < 1000 ? `${step.duration_ms}ms` : `${(step.duration_ms / 1000).toFixed(1)}s`);
  }
  if (step.cost_usd != null) {
    parts.push(`$${step.cost_usd.toFixed(4)}`);
  }
  if (step.input_tokens != null || step.output_tokens != null) {
    const total = (step.input_tokens ?? 0) + (step.output_tokens ?? 0);
    parts.push(`${total.toLocaleString()} tok`);
  }
  return parts.join(" · ");
}

function severityColor(severity: string): string {
  const s = severity.toLowerCase();
  if (s === "critical" || s === "high") return "var(--err, #ff6b6b)";
  if (s === "medium") return "var(--amber, #ffb454)";
  return "var(--ink-muted, #91a2aa)";
}

export function DecisionForkDiff({ runId, onJumpToAttemptStep }: DecisionForkDiffProps) {
  const [data, setData] = useState<DecisionForkResponse | null>(null);
  const [selectedPairIdx, setSelectedPairIdx] = useState<number>(0);
  const [filterMode, setFilterMode] = useState<"all" | "from_divergence">("all");
  const [highlightedStep, setHighlightedStep] = useState<{ attemptId: string; stepIndex: number } | null>(null);
  const rowRefs = useRef<Record<number, HTMLTableRowElement | null>>({});

  useEffect(() => {
    if (!runId) return;
    let alive = true;
    setData(null);
    setHighlightedStep(null);
    setFilterMode("all");
    fetch(`/api/runs/${encodeURIComponent(runId)}/decision-forks`)
      .then((res) => {
        if (!res.ok) return null;
        return res.json() as Promise<DecisionForkResponse>;
      })
      .then((payload) => {
        if (!alive || !payload) return;
        setData(payload);
        const firstDivIdx = payload.pairs.findIndex((p) => p.first_divergence_step != null);
        setSelectedPairIdx(firstDivIdx >= 0 ? firstDivIdx : 0);
      })
      .catch(() => {
        if (alive) setData(null);
      });
    return () => {
      alive = false;
    };
  }, [runId]);

  const attemptsById = useMemo(() => {
    const map: Record<string, DecisionForkAttempt> = {};
    for (const att of data?.attempts ?? []) {
      map[att.attempt_id] = att;
    }
    return map;
  }, [data]);

  const pair = useMemo(() => {
    if (!data || data.pairs.length === 0) return null;
    return data.pairs[selectedPairIdx] ?? data.pairs[0] ?? null;
  }, [data, selectedPairIdx]);

  const visibleSteps = useMemo(() => {
    if (!pair) return [];
    if (filterMode === "from_divergence" && pair.first_divergence_step != null) {
      return pair.aligned_steps.filter((row) => row.step_index >= pair.first_divergence_step!);
    }
    return pair.aligned_steps;
  }, [pair, filterMode]);

  const handleEvidenceJump = useCallback(
    (attemptId: string, stepIndex: number) => {
      // If the target step is hidden by the "From Divergence Only" filter, switch back to All Steps
      if (
        filterMode === "from_divergence" &&
        pair?.first_divergence_step != null &&
        stepIndex < pair.first_divergence_step
      ) {
        setFilterMode("all");
      }
      setHighlightedStep({ attemptId, stepIndex });
      onJumpToAttemptStep?.(attemptId, stepIndex);
      const scrollTarget = () => {
        const el = rowRefs.current[stepIndex];
        if (el && typeof el.scrollIntoView === "function") {
          el.scrollIntoView({ behavior: "smooth", block: "center" });
        }
      };
      // Scroll immediately if already rendered, and on next frame if filter just expanded.
      scrollTarget();
      if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
        window.requestAnimationFrame(scrollTarget);
      }
    },
    [filterMode, pair, onJumpToAttemptStep],
  );

  // Gracefully render nothing if unavailable, <2 attempts, or no pairs/steps to compare.
  if (!data || data.attempts.length < 2 || !pair) {
    return null;
  }
  const hasAnySteps = data.pairs.some((p) => p.aligned_steps.length > 0);
  if (!hasAnySteps) {
    return null;
  }

  const allSameAgent = pair.agent_a === pair.agent_b;
  const labelA = attemptLabel(pair.agent_a, pair.model_a, allSameAgent);
  const labelB = attemptLabel(pair.agent_b, pair.model_b, allSameAgent);
  const attA = attemptsById[pair.attempt_a_id];
  const attB = attemptsById[pair.attempt_b_id];
  const verdict = pair.pairwise_verdict;
  const winnerLabel =
    verdict?.winner_attempt_id === pair.attempt_a_id
      ? labelA
      : verdict?.winner_attempt_id === pair.attempt_b_id
        ? labelB
        : null;

  const hasAttribution =
    (attA?.attribution?.length ?? 0) > 0 || (attB?.attribution?.length ?? 0) > 0;

  return (
    <section
      className="decision-fork-diff"
      aria-label="Decision Fork Diff"
      style={{
        background: "var(--panel, #11171c)",
        border: "1px solid var(--line, #212a31)",
        padding: 16,
        marginBottom: 16,
      }}
    >
      {/* Header + Pair Selector + Filter Toggle */}
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 12,
          marginBottom: 12,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <h4
            style={{
              margin: 0,
              fontSize: 13,
              fontWeight: 600,
              letterSpacing: "0.04em",
              textTransform: "uppercase",
              color: "var(--ink, #e4edf0)",
              fontFamily: "var(--mono, monospace)",
            }}
          >
            Decision Fork Diff
          </h4>
          {data.pairs.length > 1 && (
            <div role="group" aria-label="Attempt pair selector" style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              {data.pairs.map((p, idx) => {
                const active = idx === selectedPairIdx;
                const same = p.agent_a === p.agent_b;
                const text = `${attemptLabel(p.agent_a, p.model_a, same)} vs ${attemptLabel(p.agent_b, p.model_b, same)}`;
                return (
                  <button
                    key={`${p.attempt_a_id}-${p.attempt_b_id}`}
                    type="button"
                    aria-pressed={active}
                    onClick={() => {
                      setSelectedPairIdx(idx);
                      setHighlightedStep(null);
                    }}
                    style={{
                      padding: "3px 8px",
                      fontSize: 12,
                      fontFamily: "var(--mono, monospace)",
                      cursor: "pointer",
                      border: `1px solid ${active ? "var(--phosphor, #7fffb0)" : "var(--line-bright, #2e3a43)"}`,
                      background: active ? "var(--phosphor-dim, rgba(127,255,176,0.14))" : "var(--panel-raised, #172027)",
                      color: active ? "var(--phosphor, #7fffb0)" : "var(--ink-muted, #91a2aa)",
                    }}
                  >
                    {text}
                  </button>
                );
              })}
            </div>
          )}
        </div>

        <div role="group" aria-label="Step filter" style={{ display: "flex", gap: 6 }}>
          <button
            type="button"
            aria-pressed={filterMode === "all"}
            onClick={() => setFilterMode("all")}
            style={{
              padding: "3px 10px",
              fontSize: 12,
              fontFamily: "var(--mono, monospace)",
              cursor: "pointer",
              border: `1px solid ${filterMode === "all" ? "var(--phosphor, #7fffb0)" : "var(--line-bright, #2e3a43)"}`,
              background: filterMode === "all" ? "var(--phosphor-dim, rgba(127,255,176,0.14))" : "transparent",
              color: filterMode === "all" ? "var(--phosphor, #7fffb0)" : "var(--ink-muted, #91a2aa)",
            }}
          >
            All Steps ({pair.aligned_steps.length})
          </button>
          <button
            type="button"
            aria-pressed={filterMode === "from_divergence"}
            disabled={pair.first_divergence_step == null}
            onClick={() => setFilterMode("from_divergence")}
            style={{
              padding: "3px 10px",
              fontSize: 12,
              fontFamily: "var(--mono, monospace)",
              cursor: pair.first_divergence_step == null ? "not-allowed" : "pointer",
              opacity: pair.first_divergence_step == null ? 0.5 : 1,
              border: `1px solid ${filterMode === "from_divergence" ? "var(--amber, #ffb454)" : "var(--line-bright, #2e3a43)"}`,
              background: filterMode === "from_divergence" ? "var(--amber-dim, rgba(255,180,84,0.14))" : "transparent",
              color: filterMode === "from_divergence" ? "var(--amber, #ffb454)" : "var(--ink-muted, #91a2aa)",
            }}
          >
            From Divergence Only
          </button>
        </div>
      </div>

      {/* Fork Summary Banner */}
      <div
        data-testid="fork-summary-banner"
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 12,
          padding: "10px 12px",
          marginBottom: 12,
          background:
            pair.first_divergence_step != null
              ? "var(--amber-dim, rgba(255, 180, 84, 0.14))"
              : "var(--phosphor-dim, rgba(127, 255, 176, 0.14))",
          border: `1px solid ${
            pair.first_divergence_step != null
              ? "var(--warn-border, rgba(255, 180, 84, 0.4))"
              : "var(--phosphor, #7fffb0)"
          }`,
        }}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong
              style={{
                fontFamily: "var(--mono, monospace)",
                fontSize: 13,
                color:
                  pair.first_divergence_step != null
                    ? "var(--amber, #ffb454)"
                    : "var(--phosphor, #7fffb0)",
              }}
            >
              {pair.first_divergence_step != null
                ? `First Divergence @ Step #${pair.first_divergence_step}`
                : "Identical Action Prefix"}
            </strong>
            <span style={{ fontSize: 12, color: "var(--ink-muted, #91a2aa)", fontFamily: "var(--mono, monospace)" }}>
              Shared prefix: {pair.shared_prefix_steps}
            </span>
            {verdict && (
              <span
                data-testid="pairwise-winner-badge"
                title={verdict.summary}
                style={{
                  fontSize: 11,
                  fontFamily: "var(--mono, monospace)",
                  padding: "2px 7px",
                  border: "1px solid var(--phosphor, #7fffb0)",
                  background: "var(--panel, #11171c)",
                  color: "var(--phosphor, #7fffb0)",
                }}
              >
                {winnerLabel ? `Pairwise Winner: ${winnerLabel}` : "Pairwise: Tie"}
                {verdict.margin != null ? ` (Δ${verdict.margin})` : ""}
              </span>
            )}
          </div>
          <span style={{ fontSize: 12, color: "var(--ink, #e4edf0)" }}>{pair.divergence_reason}</span>
        </div>

        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", fontFamily: "var(--mono, monospace)", fontSize: 12 }}>
          <span
            data-testid="delta-score"
            style={{
              padding: "3px 8px",
              background: "var(--panel, #11171c)",
              border: "1px solid var(--line-bright, #2e3a43)",
              color: "var(--ink, #e4edf0)",
            }}
          >
            Score Δ {formatScoreDelta(pair.score_delta)}
          </span>
          <span
            data-testid="delta-cost"
            style={{
              padding: "3px 8px",
              background: "var(--panel, #11171c)",
              border: "1px solid var(--line-bright, #2e3a43)",
              color: "var(--ink, #e4edf0)",
            }}
          >
            Cost Δ {formatCostDelta(pair.cost_delta_usd)}
          </span>
          <span
            data-testid="delta-duration"
            style={{
              padding: "3px 8px",
              background: "var(--panel, #11171c)",
              border: "1px solid var(--line-bright, #2e3a43)",
              color: "var(--ink, #e4edf0)",
            }}
          >
            Duration Δ {formatDurationDelta(pair.duration_delta_ms)}
          </span>
        </div>
      </div>

      {/* Attribution Root-Cause & Evidence Strip */}
      {hasAttribution && (
        <div
          data-testid="attribution-evidence-strip"
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))",
            gap: 10,
            marginBottom: 12,
          }}
        >
          {[
            { side: "A", label: labelA, att: attA },
            { side: "B", label: labelB, att: attB },
          ].map(({ side, label, att }) => {
            const findings = att?.attribution ?? [];
            if (findings.length === 0) return null;
            return (
              <div
                key={att?.attempt_id ?? side}
                style={{
                  background: "var(--panel-raised, #172027)",
                  border: "1px solid var(--line-bright, #2e3a43)",
                  padding: "8px 10px",
                }}
              >
                <div
                  style={{
                    fontSize: 11,
                    fontFamily: "var(--mono, monospace)",
                    color: "var(--ink-muted, #91a2aa)",
                    marginBottom: 6,
                    textTransform: "uppercase",
                  }}
                >
                  Attribution · {label}
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {findings.map((finding, fIdx) => (
                    <div key={fIdx} style={{ fontSize: 12 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span
                          style={{
                            fontSize: 10,
                            fontFamily: "var(--mono, monospace)",
                            padding: "1px 5px",
                            border: `1px solid ${severityColor(finding.severity)}`,
                            color: severityColor(finding.severity),
                            textTransform: "uppercase",
                          }}
                        >
                          {finding.category}
                        </span>
                        <span style={{ color: "var(--ink, #e4edf0)", fontWeight: 500 }}>
                          {finding.root_cause}
                        </span>
                      </div>
                      {finding.evidence.length > 0 && (
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 4 }}>
                          {finding.evidence.map((ev, eIdx) => (
                            <span key={eIdx} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                              {ev.step_index != null ? (
                                <button
                                  type="button"
                                  data-anchor={ev.target_anchor}
                                  title={ev.quote || ev.reason}
                                  onClick={() => handleEvidenceJump(att!.attempt_id, ev.step_index!)}
                                  style={{
                                    padding: "1px 7px",
                                    fontSize: 11,
                                    fontFamily: "var(--mono, monospace)",
                                    cursor: "pointer",
                                    border: "1px solid var(--blue, #5cc8e8)",
                                    background: "rgba(92, 200, 232, 0.12)",
                                    color: "var(--blue, #5cc8e8)",
                                  }}
                                >
                                  Step #{ev.step_index} →
                                </button>
                              ) : (
                                <span style={{ fontSize: 11, color: "var(--ink-muted, #91a2aa)" }}>
                                  {ev.quote || ev.reason}
                                </span>
                              )}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Side-by-Side Step-Aligned Diff Table */}
      <div style={{ overflowX: "auto" }}>
        <table
          style={{
            width: "100%",
            borderCollapse: "collapse",
            fontSize: 12,
            tableLayout: "fixed",
          }}
        >
          <thead>
            <tr
              style={{
                borderBottom: "1px solid var(--line-bright, #2e3a43)",
                textAlign: "left",
                fontFamily: "var(--mono, monospace)",
                fontSize: 11,
                color: "var(--ink-muted, #91a2aa)",
              }}
            >
              <th style={{ width: 76, padding: "6px 8px" }}>Step #</th>
              <th style={{ padding: "6px 8px" }}>
                {labelA}
                {attA?.score != null ? ` (${attA.score})` : ""}
              </th>
              <th style={{ padding: "6px 8px" }}>
                {labelB}
                {attB?.score != null ? ` (${attB.score})` : ""}
              </th>
            </tr>
          </thead>
          <tbody>
            {visibleSteps.map((row) => {
              const isHighlighted = highlightedStep?.stepIndex === row.step_index;
              const anchorA = `fork-step-${pair.attempt_a_id}-${row.step_index}`;
              const anchorB = `fork-step-${pair.attempt_b_id}-${row.step_index}`;
              const rowBg = isHighlighted
                ? "rgba(92, 200, 232, 0.16)"
                : row.is_first_divergence
                  ? "var(--amber-dim, rgba(255, 180, 84, 0.14))"
                  : row.is_divergent
                    ? "rgba(255, 180, 84, 0.04)"
                    : "transparent";
              const rowBorderLeft = isHighlighted
                ? "3px solid var(--blue, #5cc8e8)"
                : row.is_first_divergence
                  ? "3px solid var(--amber, #ffb454)"
                  : "3px solid transparent";

              return (
                <tr
                  key={row.step_index}
                  ref={(el) => {
                    rowRefs.current[row.step_index] = el;
                  }}
                  id={highlightedStep?.attemptId === pair.attempt_b_id ? anchorB : anchorA}
                  data-fork-step={row.step_index}
                  data-first-divergence={row.is_first_divergence ? "true" : undefined}
                  aria-current={isHighlighted ? "step" : undefined}
                  className={[
                    "fork-step-row",
                    row.is_first_divergence ? "fork-first-divergence" : "",
                    row.is_divergent ? "fork-divergent" : "fork-shared",
                    isHighlighted ? "fork-evidence-highlighted" : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  style={{
                    background: rowBg,
                    borderBottom: "1px solid var(--line, #212a31)",
                    borderLeft: rowBorderLeft,
                  }}
                >
                  <td
                    style={{
                      padding: "7px 8px",
                      verticalAlign: "top",
                      fontFamily: "var(--mono, monospace)",
                      color: row.is_first_divergence
                        ? "var(--amber, #ffb454)"
                        : "var(--ink-muted, #91a2aa)",
                      whiteSpace: "nowrap",
                    }}
                  >
                    <div>#{row.step_index}</div>
                    {row.is_first_divergence && (
                      <span
                        style={{
                          display: "inline-block",
                          marginTop: 2,
                          padding: "1px 4px",
                          fontSize: 9,
                          fontWeight: 700,
                          border: "1px solid var(--amber, #ffb454)",
                          color: "var(--amber, #ffb454)",
                        }}
                      >
                        FORK
                      </span>
                    )}
                    {isHighlighted && (
                      <span
                        style={{
                          display: "inline-block",
                          marginTop: 2,
                          padding: "1px 4px",
                          fontSize: 9,
                          fontWeight: 700,
                          border: "1px solid var(--blue, #5cc8e8)",
                          color: "var(--blue, #5cc8e8)",
                        }}
                      >
                        EVIDENCE
                      </span>
                    )}
                  </td>

                  {[
                    { step: row.left, attemptId: pair.attempt_a_id, anchor: anchorA },
                    { step: row.right, attemptId: pair.attempt_b_id, anchor: anchorB },
                  ].map(({ step, attemptId, anchor }) => (
                    <td
                      key={attemptId}
                      id={anchor !== (highlightedStep?.attemptId === pair.attempt_b_id ? anchorB : anchorA) ? anchor : undefined}
                      style={{
                        padding: "7px 8px",
                        verticalAlign: "top",
                        wordBreak: "break-word",
                      }}
                    >
                      {step ? (
                        <div>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", marginBottom: 2 }}>
                            <span
                              style={{
                                fontFamily: "var(--mono, monospace)",
                                fontWeight: 600,
                                color:
                                  step.status === "error"
                                    ? "var(--err, #ff6b6b)"
                                    : row.is_first_divergence
                                      ? "var(--amber, #ffb454)"
                                      : "var(--ink, #e4edf0)",
                              }}
                            >
                              {step.tool_name ?? step.action_kind}
                            </span>
                            {step.status === "error" && (
                              <span
                                style={{
                                  fontSize: 10,
                                  fontFamily: "var(--mono, monospace)",
                                  padding: "0 4px",
                                  border: "1px solid var(--err, #ff6b6b)",
                                  color: "var(--err, #ff6b6b)",
                                }}
                              >
                                error
                              </span>
                            )}
                            {formatStepMeta(step) && (
                              <span
                                style={{
                                  fontSize: 11,
                                  fontFamily: "var(--mono, monospace)",
                                  color: "var(--ink-dim, #60717a)",
                                }}
                              >
                                {formatStepMeta(step)}
                              </span>
                            )}
                          </div>
                          <div style={{ color: "var(--ink-muted, #91a2aa)", fontSize: 12 }}>
                            {step.summary}
                          </div>
                        </div>
                      ) : (
                        <span style={{ color: "var(--ink-dim, #60717a)", fontFamily: "var(--mono, monospace)" }}>
                          —
                        </span>
                      )}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {pair.truncated && (
        <div
          style={{
            marginTop: 8,
            fontSize: 11,
            fontFamily: "var(--mono, monospace)",
            color: "var(--ink-dim, #60717a)",
          }}
        >
          Showing first {pair.aligned_steps.length} aligned steps (truncated).
        </div>
      )}
    </section>
  );
}
