import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DecisionForkDiff, type DecisionForkResponse } from "./DecisionForkDiff";

afterEach(() => vi.restoreAllMocks());

function sampleResponse(): DecisionForkResponse {
  return {
    run_id: "run_test_1",
    env_name: "demo-env",
    task_id: "task_1",
    status: "completed",
    attempts: [
      {
        attempt_id: "att_a",
        agent: "claude-code",
        model: "claude-sonnet-4",
        status: "completed",
        score: 72,
        duration_ms: 12000,
        cost_usd: 0.12,
        step_count: 3,
        pairwise_wins: 0,
        attribution: [
          {
            dimension: "validation",
            score_value: 20,
            root_cause: "Skipped pytest before final answer",
            category: "agent_behavior",
            severity: "high",
            summary: "Delivered without verification",
            evidence: [
              {
                step_index: 2,
                step_id: "step_2",
                quote: "edit_file(path=app.py)",
                reason: "Stopped right after edit without running tests",
                target_anchor: "fork-step-att_a-2",
              },
            ],
          },
        ],
      },
      {
        attempt_id: "att_b",
        agent: "codex",
        model: "gpt-5",
        status: "completed",
        score: 94,
        duration_ms: 9500,
        cost_usd: 0.05,
        step_count: 3,
        pairwise_wins: 1,
        attribution: [],
      },
    ],
    pairs: [
      {
        attempt_a_id: "att_a",
        attempt_b_id: "att_b",
        agent_a: "claude-code",
        agent_b: "codex",
        model_a: "claude-sonnet-4",
        model_b: "gpt-5",
        shared_prefix_steps: 1,
        first_divergence_step: 2,
        divergence_reason: "Tool choice diverged at step 2: edit_file vs bash",
        cost_delta_usd: -0.07,
        duration_delta_ms: -2500,
        score_delta: 22,
        pairwise_verdict: {
          winner_attempt_id: "att_b",
          summary: "solution_elegance: att_b won (100 vs 0)",
          margin: 100,
        },
        truncated: false,
        aligned_steps: [
          {
            step_index: 1,
            is_divergent: false,
            is_first_divergence: false,
            left: {
              step_index: 1,
              step_id: "step_1",
              action_kind: "tool_call",
              tool_name: "read_file",
              action_signature: "tool:read_file:path=app.py",
              summary: "read_file(path=app.py)",
              status: "ok",
              duration_ms: 400,
              cost_usd: 0.01,
              input_tokens: 100,
              output_tokens: 20,
            },
            right: {
              step_index: 1,
              step_id: "step_1",
              action_kind: "tool_call",
              tool_name: "read_file",
              action_signature: "tool:read_file:path=app.py",
              summary: "read_file(path=app.py)",
              status: "ok",
              duration_ms: 350,
              cost_usd: 0.01,
              input_tokens: 95,
              output_tokens: 18,
            },
          },
          {
            step_index: 2,
            is_divergent: true,
            is_first_divergence: true,
            left: {
              step_index: 2,
              step_id: "step_2",
              action_kind: "tool_call",
              tool_name: "edit_file",
              action_signature: "tool:edit_file:path=app.py",
              summary: "edit_file(path=app.py)",
              status: "ok",
              duration_ms: 600,
              cost_usd: 0.02,
              input_tokens: 150,
              output_tokens: 60,
            },
            right: {
              step_index: 2,
              step_id: "step_2",
              action_kind: "tool_call",
              tool_name: "bash",
              action_signature: "tool:bash:command=pytest",
              summary: "bash(command=pytest -q)",
              status: "ok",
              duration_ms: 1200,
              cost_usd: 0.01,
              input_tokens: 120,
              output_tokens: 40,
            },
          },
        ],
      },
    ],
  };
}

describe("DecisionForkDiff", () => {
  it("renders fork banner, deltas, pairwise winner badge, and side-by-side steps", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(sampleResponse()), { status: 200 }),
    );

    render(<DecisionForkDiff runId="run_test_1" />);

    expect(await screen.findByText("First Divergence @ Step #2")).toBeInTheDocument();
    expect(screen.getByText(/Tool choice diverged at step 2: edit_file vs bash/)).toBeInTheDocument();
    expect(screen.getByTestId("pairwise-winner-badge")).toHaveTextContent("Pairwise Winner: codex · gpt-5");
    expect(screen.getByTestId("delta-score")).toHaveTextContent("Score Δ +22");
    expect(screen.getByTestId("delta-cost")).toHaveTextContent("Cost Δ -$0.0700");
    expect(screen.getByTestId("delta-duration")).toHaveTextContent("Duration Δ -2.5s");
    expect(screen.getByText("edit_file(path=app.py)")).toBeInTheDocument();
    expect(screen.getByText("bash(command=pytest -q)")).toBeInTheDocument();
  });

  it("highlights target step and calls callback when attribution evidence deep-link is clicked", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(sampleResponse()), { status: 200 }),
    );
    const onJump = vi.fn();

    render(<DecisionForkDiff runId="run_test_1" onJumpToAttemptStep={onJump} />);

    const evidenceBtn = await screen.findByRole("button", { name: "Step #2 →" });
    fireEvent.click(evidenceBtn);

    const row = document.querySelector('tr[data-fork-step="2"]');
    expect(row).toHaveAttribute("aria-current", "step");
    expect(onJump).toHaveBeenCalledWith("att_a", 2);
  });

  it("filters out shared prefix steps when From Divergence Only is toggled", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(sampleResponse()), { status: 200 }),
    );

    render(<DecisionForkDiff runId="run_test_1" />);

    await screen.findByText("First Divergence @ Step #2");
    expect(document.querySelector('tr[data-fork-step="1"]')).toBeInTheDocument();
    expect(document.querySelector('tr[data-fork-step="2"]')).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "From Divergence Only" }));

    expect(document.querySelector('tr[data-fork-step="1"]')).not.toBeInTheDocument();
    expect(document.querySelector('tr[data-fork-step="2"]')).toBeInTheDocument();
  });

  it("renders nothing on 404 or single-attempt run", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response("Not Found", { status: 404 }));
    const { container, unmount } = render(<DecisionForkDiff runId="missing_run" />);
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1));
    expect(container.firstChild).toBeNull();
    unmount();

    const single: DecisionForkResponse = {
      ...sampleResponse(),
      attempts: [sampleResponse().attempts[0]],
      pairs: [],
    };
    fetchSpy.mockResolvedValueOnce(
      new Response(JSON.stringify(single), { status: 200 }),
    );
    const second = render(<DecisionForkDiff runId="single_run" />);
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2));
    expect(second.container.firstChild).toBeNull();
  });
});
