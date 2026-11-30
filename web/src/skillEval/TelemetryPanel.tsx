import { useEffect, useState } from "react";
import { Panel, useCopy } from "./common";

export interface TelemetryModelInfo {
  model_id: string;
  model_provider: string | null;
}

export interface TelemetryTokens {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  total_tokens: number;
}

export interface TokenCurvePoint {
  step_index: number;
  label: string;
  timestamp: string | null;
  input_tokens: number;
  output_tokens: number;
  cumulative_tokens: number;
  duration_ms: number | null;
}

export interface AtifStep {
  step_id: number;
  source: string;
  tool_name: string | null;
  status: string;
  summary: string;
  input_tokens: number;
  output_tokens: number;
}

export interface AtifSummary {
  schema_version: string;
  step_count: number;
  tool_calls: number;
  tool_errors: number;
  final_status: string;
  steps: AtifStep[];
}

export interface SkillRunTelemetry {
  run_id: string;
  status: string;
  agent: string;
  model: TelemetryModelInfo;
  snapshot_id: string;
  tokens: TelemetryTokens;
  estimated_cost_usd: number | null;
  pricing_status: string;
  token_curve: TokenCurvePoint[];
  atif_summary: AtifSummary;
  duration_ms: number | null;
}

function formatCost(usd: number | null, pricingStatus: string): string {
  if (usd == null) return "—";
  const formatted = usd < 0.01 ? `$${usd.toFixed(5)}` : `$${usd.toFixed(4)}`;
  return pricingStatus === "partial" ? `≥${formatted}` : formatted;
}

function formatDuration(ms: number | null): string {
  if (ms == null) return "—";
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const mins = Math.floor(ms / 60_000);
  const secs = ((ms % 60_000) / 1000).toFixed(0);
  return `${mins}m ${secs}s`;
}

function isValidTelemetry(value: unknown): value is SkillRunTelemetry {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.run_id === "string"
    && record.tokens != null
    && typeof record.tokens === "object"
    && record.atif_summary != null
    && typeof record.atif_summary === "object"
  );
}

function CompactTokenCurve({ points }: { points: TokenCurvePoint[] }) {
  const c = useCopy();
  const W = 480;
  const H = 132;
  const PAD = 34;
  const maxY = Math.max(1, ...points.map((pt) => pt.cumulative_tokens));
  const n = points.length;
  const x = (index: number) =>
    PAD + (n <= 1 ? (W - 2 * PAD) / 2 : (index * (W - 2 * PAD)) / (n - 1));
  const y = (value: number) => H - PAD - (value / maxY) * (H - 2 * PAD);
  const polyPoints = points.map((pt, idx) => `${x(idx)},${y(pt.cumulative_tokens)}`).join(" ");

  return (
    <div style={{ marginTop: 14 }}>
      <div style={{ fontSize: 12, color: "var(--ink-muted)", marginBottom: 6 }}>
        {c("累计 Token 曲线", "Cumulative Token Curve")}
      </div>
      <svg
        data-testid="telemetry-token-curve"
        role="img"
        aria-label={c("累计 Token 曲线", "Cumulative Token Curve")}
        viewBox={`0 0 ${W} ${H}`}
        width="100%"
        style={{ maxWidth: W, display: "block", background: "var(--panel-sunken)", border: "1px solid var(--line)" }}
      >
        <line x1={PAD} y1={H - PAD} x2={W - PAD} y2={H - PAD} stroke="var(--line-bright, #444)" />
        <line x1={PAD} y1={PAD} x2={PAD} y2={H - PAD} stroke="var(--line-bright, #444)" />
        <text x={PAD - 6} y={PAD + 4} textAnchor="end" fontSize="10" fill="var(--ink-muted, #888)">
          {maxY.toLocaleString()}
        </text>
        <text x={PAD - 6} y={H - PAD} textAnchor="end" fontSize="10" fill="var(--ink-muted, #888)">
          0
        </text>
        {n > 1 && (
          <polyline
            points={polyPoints}
            fill="none"
            stroke="var(--phosphor, #4ade80)"
            strokeWidth="2"
          />
        )}
        {points.map((pt, idx) => (
          <g key={`${pt.step_index}-${pt.label}`}>
            <circle
              cx={x(idx)}
              cy={y(pt.cumulative_tokens)}
              r="3.5"
              fill="var(--phosphor, #4ade80)"
            >
              <title>
                {`#${pt.step_index} ${pt.label}: in ${pt.input_tokens.toLocaleString()}, out ${pt.output_tokens.toLocaleString()}, total ${pt.cumulative_tokens.toLocaleString()}`}
              </title>
            </circle>
            <text
              x={x(idx)}
              y={H - PAD + 14}
              textAnchor="middle"
              fontSize="10"
              fill="var(--ink-muted, #888)"
            >
              {pt.step_index}
            </text>
          </g>
        ))}
      </svg>
    </div>
  );
}

export function TelemetryPanel({ runId }: { runId: string }) {
  const c = useCopy();
  const [telemetry, setTelemetry] = useState<SkillRunTelemetry | null>(null);

  useEffect(() => {
    if (!runId) return;
    const abort = new AbortController();
    let alive = true;
    setTelemetry(null);
    fetch(`/api/skill-eval/runs/${encodeURIComponent(runId)}/telemetry`, {
      signal: abort.signal,
      credentials: "same-origin",
    })
      .then((res) => {
        if (!res || !res.ok) return null;
        return res.json();
      })
      .then((data) => {
        if (!alive) return;
        if (isValidTelemetry(data)) {
          setTelemetry(data);
        }
      })
      .catch(() => {
        // Silent fallback when telemetry endpoint is unavailable.
      });
    return () => {
      alive = false;
      abort.abort();
    };
  }, [runId]);

  if (!telemetry) return null;

  const { tokens, atif_summary: atif, token_curve: curve } = telemetry;
  const cacheTokens = tokens.cache_read_tokens + tokens.cache_write_tokens;

  return (
    <Panel
      title={c("遥测、成本与步骤归因", "Telemetry, Cost & Step Attribution")}
      actions={<small className="font-mono">{atif.schema_version}</small>}
    >
      <div
        data-testid="telemetry-kpi-strip"
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(110px, 1fr))",
          gap: 10,
        }}
      >
        <div style={{ padding: "8px 10px", background: "var(--panel-sunken)", border: "1px solid var(--line)" }}>
          <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>{c("估算成本", "Est. Cost")}</div>
          <div className="font-mono" style={{ fontSize: 15, fontWeight: 600 }}>
            {formatCost(telemetry.estimated_cost_usd, telemetry.pricing_status)}
          </div>
        </div>
        <div style={{ padding: "8px 10px", background: "var(--panel-sunken)", border: "1px solid var(--line)" }}>
          <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>{c("总 Token", "Total Tokens")}</div>
          <div className="font-mono" style={{ fontSize: 15, fontWeight: 600 }}>
            {tokens.total_tokens.toLocaleString()}
          </div>
        </div>
        <div style={{ padding: "8px 10px", background: "var(--panel-sunken)", border: "1px solid var(--line)" }}>
          <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>{c("输入 / 输出", "In / Out")}</div>
          <div className="font-mono" style={{ fontSize: 13 }}>
            {tokens.input_tokens.toLocaleString()} / {tokens.output_tokens.toLocaleString()}
          </div>
        </div>
        <div style={{ padding: "8px 10px", background: "var(--panel-sunken)", border: "1px solid var(--line)" }}>
          <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>{c("缓存 Token", "Cache Tokens")}</div>
          <div className="font-mono" style={{ fontSize: 13 }}>
            {cacheTokens.toLocaleString()}
          </div>
        </div>
        <div style={{ padding: "8px 10px", background: "var(--panel-sunken)", border: "1px solid var(--line)" }}>
          <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>{c("耗时", "Duration")}</div>
          <div className="font-mono" style={{ fontSize: 13 }}>
            {formatDuration(telemetry.duration_ms)}
          </div>
        </div>
      </div>

      {curve.length > 0 && <CompactTokenCurve points={curve} />}

      <div style={{ marginTop: 14, borderTop: "1px solid var(--line)", paddingTop: 12 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
          <strong>{c("ATIF 步骤归因", "ATIF Step Attribution")}</strong>
          <span className="se-status">{c(`步骤 ${atif.step_count}`, `${atif.step_count} steps`)}</span>
          <span className="se-status">{c(`工具调用 ${atif.tool_calls}`, `${atif.tool_calls} tool calls`)}</span>
          <span className={`se-status${atif.tool_errors > 0 ? " se-status-failed" : ""}`}>
            {c(`工具错误 ${atif.tool_errors}`, `${atif.tool_errors} tool errors`)}
          </span>
        </div>

        {atif.steps.length > 0 && (
          <details style={{ marginTop: 8 }}>
            <summary>{c(`展开 ${atif.steps.length} 条步骤明细`, `Inspect ${atif.steps.length} attributed steps`)}</summary>
            <div className="se-table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>#</th>
                    <th>{c("来源", "Source")}</th>
                    <th>{c("工具", "Tool")}</th>
                    <th>{c("状态", "Status")}</th>
                    <th>{c("摘要", "Summary")}</th>
                    <th>{c("Token (入/出)", "Tokens (in/out)")}</th>
                  </tr>
                </thead>
                <tbody>
                  {atif.steps.map((step) => (
                    <tr key={step.step_id}>
                      <td className="font-mono">{step.step_id}</td>
                      <td>{step.source}</td>
                      <td className="font-mono">{step.tool_name || "—"}</td>
                      <td>{step.status}</td>
                      <td>{step.summary || "—"}</td>
                      <td className="font-mono">
                        {step.input_tokens.toLocaleString()} / {step.output_tokens.toLocaleString()}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
      </div>
    </Panel>
  );
}
