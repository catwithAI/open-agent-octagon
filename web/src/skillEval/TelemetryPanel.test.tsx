import { describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { TelemetryPanel, type SkillRunTelemetry } from "./TelemetryPanel";
import { jsonResponse, view } from "./test-utils";

const sampleTelemetry: SkillRunTelemetry = {
  run_id: "r1",
  status: "completed",
  agent: "blade-agent",
  model: {
    model_id: "anthropic/claude-sonnet-4",
    model_provider: "openrouter",
  },
  snapshot_id: "snap-abc",
  tokens: {
    input_tokens: 1200,
    output_tokens: 450,
    cache_read_tokens: 300,
    cache_write_tokens: 50,
    total_tokens: 1650,
  },
  estimated_cost_usd: 0.00845,
  pricing_status: "priced",
  token_curve: [
    {
      step_index: 1,
      label: "t1",
      timestamp: "2026-11-30T08:00:00Z",
      input_tokens: 500,
      output_tokens: 200,
      cumulative_tokens: 700,
      duration_ms: 820,
    },
    {
      step_index: 2,
      label: "t2",
      timestamp: "2026-11-30T08:00:02Z",
      input_tokens: 700,
      output_tokens: 250,
      cumulative_tokens: 1650,
      duration_ms: 1180,
    },
  ],
  atif_summary: {
    schema_version: "ATIF-v1.7",
    step_count: 2,
    tool_calls: 2,
    tool_errors: 1,
    final_status: "completed",
    steps: [
      {
        step_id: 1,
        source: "agent",
        tool_name: "Bash",
        status: "completed",
        summary: "ls -la",
        input_tokens: 500,
        output_tokens: 200,
      },
      {
        step_id: 2,
        source: "agent",
        tool_name: "Read",
        status: "error",
        summary: "Error: file not found",
        input_tokens: 700,
        output_tokens: 250,
      },
    ],
  },
  duration_ms: 2000,
};

describe("TelemetryPanel", () => {
  it("renders cost/tokens KPI strip, SVG token curve, and ATIF-v1.7 step attribution", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(sampleTelemetry));
    vi.stubGlobal("fetch", fetchMock);

    view(<TelemetryPanel runId="r1" />);

    const kpi = await screen.findByTestId("telemetry-kpi-strip");
    expect(kpi).toBeInTheDocument();
    expect(within(kpi).getByText("$0.00845")).toBeInTheDocument();
    expect(within(kpi).getByText("1,650")).toBeInTheDocument();
    expect(within(kpi).getByText("1,200 / 450")).toBeInTheDocument();
    expect(within(kpi).getByText("350")).toBeInTheDocument();
    expect(within(kpi).getByText("2.0 s")).toBeInTheDocument();

    const curve = screen.getByTestId("telemetry-token-curve");
    expect(curve.tagName.toLowerCase()).toBe("svg");
    expect(curve.querySelector("polyline")).not.toBeNull();
    expect(curve.querySelectorAll("circle")).toHaveLength(2);

    expect(screen.getByText("ATIF-v1.7")).toBeInTheDocument();
    expect(screen.getByText(/步骤 2/)).toBeInTheDocument();
    expect(screen.getByText(/工具调用 2/)).toBeInTheDocument();
    expect(screen.getByText(/工具错误 1/)).toBeInTheDocument();
    expect(screen.getByText("Bash")).toBeInTheDocument();
    expect(screen.getByText("Read")).toBeInTheDocument();
    expect(screen.getByText("Error: file not found")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/skill-eval/runs/r1/telemetry",
      expect.objectContaining({ credentials: "same-origin" }),
    );
  });

  it("gracefully renders nothing on 404 response", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ error: { code: "not_found" } }, 404));
    vi.stubGlobal("fetch", fetchMock);

    const { container } = view(<TelemetryPanel runId="missing" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container.innerHTML).toBe("");
  });

  it("gracefully renders nothing on network failure", async () => {
    const fetchMock = vi.fn(async () => {
      throw new Error("network down");
    });
    vi.stubGlobal("fetch", fetchMock);

    const { container } = view(<TelemetryPanel runId="r1" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container.innerHTML).toBe("");
  });
});
