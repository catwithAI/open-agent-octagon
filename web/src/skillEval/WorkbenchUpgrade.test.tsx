import { describe, expect, it, vi } from "vitest";
import { createRef } from "react";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { ComparePage } from "./ComparePage";
import { validateSkillFrontmatter } from "./frontmatter";
import { ConfirmModal, PromptModal } from "./ModalDialog";
import { RunConfiguration } from "./RunConfiguration";
import { SideBySideDiff } from "./SideBySideDiff";
import { SkillPackageEditor, type EditorHandle } from "./SkillPackageEditor";
import { Workspace } from "./Workspace";
import { apiMock, draft, entry, jsonResponse, release, view } from "./test-utils";

describe("validateSkillFrontmatter", () => {
  it("accepts valid YAML frontmatter including quoted values and multiline block scalars", () => {
    const md = [
      "---",
      'name: "report-builder"',
      "description: >",
      "  Generates structured executive",
      "  reports from raw inputs.",
      "metadata:",
      "  version: 1.0.0",
      "---",
      "# Report Builder",
    ].join("\n");

    const result = validateSkillFrontmatter(md);
    expect(result.valid).toBe(true);
    expect(result.hasFrontmatter).toBe(true);
    expect(result.name).toBe("report-builder");
    expect(result.description).toContain("Generates structured executive");
    expect(result.issues).toHaveLength(0);
  });

  it("emits a warning when frontmatter is missing", () => {
    const result = validateSkillFrontmatter("# Plain Markdown\nNo frontmatter here.");
    expect(result.hasFrontmatter).toBe(false);
    expect(result.valid).toBe(true);
    expect(result.issues).toHaveLength(1);
    expect(result.issues[0]).toMatchObject({ severity: "warning", line: 1 });
  });

  it("emits an error when frontmatter is unclosed", () => {
    const result = validateSkillFrontmatter("---\nname: broken\ndescription: oops");
    expect(result.hasFrontmatter).toBe(true);
    expect(result.valid).toBe(false);
    expect(result.issues.some((i) => i.severity === "error")).toBe(true);
  });

  it("flags malformed top-level lines with exact line number and enforces required name", () => {
    const md = [
      "---",
      "name: ",
      "this line has no colon",
      "---",
      "Body",
    ].join("\n");
    const result = validateSkillFrontmatter(md);
    expect(result.valid).toBe(false);
    expect(result.issues.some((i) => i.severity === "error" && i.line === 3)).toBe(true);
    expect(result.issues.some((i) => i.severity === "error" && i.messageEn.includes("name"))).toBe(true);
    expect(result.issues.some((i) => i.severity === "warning" && i.messageEn.includes("description"))).toBe(true);
  });
});

describe("SideBySideDiff", () => {
  it("renders unified diffs in split mode by default and toggles to unified view", () => {
    const unified = [
      "--- run-a",
      "+++ run-b",
      "@@ -1,3 +1,3 @@",
      " name: demo",
      "-status: old",
      "+status: new",
      " # Heading",
    ].join("\n");

    const { container } = view(
      <SideBySideDiff unifiedDiff={unified} leftTitle="Baseline" rightTitle="Candidate" filename="SKILL.md" />
    );

    expect(container.querySelector('[data-diff-mode="split"]')).toBeTruthy();
    expect(container.querySelector(".se-tok-key")?.textContent).toBe("name");
    expect(container.querySelector(".se-tok-heading")?.textContent).toBe("# Heading");
    expect(screen.getByText("+1")).toBeTruthy();
    expect(screen.getByText("-1")).toBeTruthy();
    expect(container.querySelector(".se-diff-cell-removed.se-diff-code")?.textContent).toContain("status: old");
    expect(container.querySelector(".se-diff-cell-added.se-diff-code")?.textContent).toContain("status: new");

    fireEvent.click(screen.getByRole("button", { name: "统一视图" }));
    expect(container.querySelector('[data-diff-mode="unified"]')).toBeTruthy();
  });

  it("diffs two raw texts in split mode", () => {
    view(<SideBySideDiff leftText={"line one\nalpha"} rightText={"line one\nbeta"} />);
    expect(screen.getByText("alpha")).toBeTruthy();
    expect(screen.getByText("beta")).toBeTruthy();
  });
});

describe("ModalDialog", () => {
  it("supports validation, submit confirmation, and Escape cancellation in PromptModal", () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    view(
      <PromptModal
        open
        title="Rename item"
        label="Item name"
        validate={(value) => (!value.trim() ? "Required" : null)}
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    );

    const dialog = screen.getByRole("dialog");
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    fireEvent.click(within(dialog).getByRole("button", { name: "确认" }));
    expect(screen.getByRole("alert").textContent).toBe("Required");
    expect(onConfirm).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("Item name"), { target: { value: "scripts/ok.py" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "确认" }));
    expect(onConfirm).toHaveBeenCalledWith("scripts/ok.py");

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("confirms and cancels in ConfirmModal", () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    view(
      <ConfirmModal
        open
        title="Overwrite file?"
        message="This will replace existing contents."
        danger
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    );

    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "确认" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});

describe("SkillPackageEditor upgrades", () => {
  it("displays frontmatter warnings/errors live and creates a new file via in-app PromptModal", async () => {
    apiMock((path) =>
      path.includes("/files?") ? jsonResponse({ text: "plain markdown without frontmatter" }) : undefined
    );
    const handle = createRef<EditorHandle>();
    view(<SkillPackageEditor ref={handle} draft={draft} onDraft={() => {}} />);

    const editor = await screen.findByLabelText("编辑文件 SKILL.md");
    await waitFor(() =>
      expect((editor as HTMLTextAreaElement).value).toBe("plain markdown without frontmatter")
    );

    // Frontmatter missing warning appears live.
    expect(screen.getByText(/缺少 YAML Frontmatter/)).toBeTruthy();

    // Editing to valid frontmatter clears issues and shows Frontmatter OK.
    fireEvent.change(editor, {
      target: { value: "---\nname: my-skill\ndescription: Helps test things\n---\n# Body" },
    });
    expect(screen.getByText("Frontmatter 正常")).toBeTruthy();

    // Clicking New opens accessible in-app PromptModal instead of window.prompt.
    fireEvent.click(screen.getByRole("button", { name: "新建" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("新文件路径"), {
      target: { value: "scripts/new_tool.py" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "确认" }));

    await screen.findByRole("button", { name: "scripts/new_tool.py *" });
    expect(handle.current!.changes().some((c) => c.op === "write" && c.path === "scripts/new_tool.py")).toBe(
      true
    );
  });
});

describe("RunConfiguration & Workspace in-app dialogs", () => {
  it("renames an experiment via in-app PromptModal", async () => {
    const fetch = apiMock((path, init) => {
      if (path.startsWith("/experiments?")) {
        return jsonResponse({ items: [{ id: "e1", skill_id: "s1", name: "Old Exp" }] });
      }
      if (path === "/experiments/e1" && init?.method === "PATCH") {
        return jsonResponse({ id: "e1", skill_id: "s1", name: "Renamed Exp" });
      }
    });
    view(<RunConfiguration skillId="s1" freeze={async () => ({ snapshot_id: "v1" })} />);
    await screen.findByRole("option", { name: "Old Exp" });
    fireEvent.change(screen.getByLabelText("实验"), { target: { value: "e1" } });
    fireEvent.click(screen.getByRole("button", { name: "改名" }));

    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("实验新名称"), { target: { value: "Renamed Exp" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "确认" }));

    await screen.findByRole("option", { name: "Renamed Exp" });
    expect(fetch.mock.calls.some(([p, init]) => String(p).endsWith("/experiments/e1") && init?.method === "PATCH")).toBe(
      true
    );
  });

  it("asks via ConfirmModal before switching versions when edits are dirty", async () => {
    const other = { ...release, id: "rel2", version_label: "2.0", current_version_id: "v2", status: "published" as const };
    apiMock((path) => {
      if (path === "/skills") return jsonResponse({ items: [{ id: "s1", name: "sample" }] });
      if (path === "/skills/s1") return jsonResponse({ id: "s1", name: "sample", releases: [release, other] });
      if (path.startsWith("/experiments?")) return jsonResponse({ items: [] });
      if (path.startsWith("/runs?")) return jsonResponse({ items: [], next_cursor: null });
      if (path === "/versions/v1" || path === "/versions/v2") return jsonResponse({ entries: [entry] });
      if (path === "/versions/v1/files?path=SKILL.md") return jsonResponse({ text: "v1 text" });
      if (path === "/versions/v2/files?path=SKILL.md") return jsonResponse({ text: "v2 text" });
      if (path === "/drafts/d1") return jsonResponse(draft);
      if (path === "/drafts/d1/files?path=SKILL.md") return jsonResponse({ ...entry, text: "v1 text" });
    });

    view(
      <Routes>
        <Route path="/skill-eval/skills/:skillId" element={<Workspace />} />
      </Routes>,
      "/skill-eval/skills/s1?draft=d1"
    );

    const editor = await screen.findByLabelText("编辑文件 SKILL.md");
    await waitFor(() => expect((editor as HTMLTextAreaElement).value).toBe("v1 text"));
    fireEvent.change(editor, { target: { value: "dirty edit" } });

    fireEvent.change(screen.getByLabelText("版本"), { target: { value: "rel2" } });
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/切换版本会离开当前编辑内容/)).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("button", { name: "继续切换" }));
    await screen.findByText("v2 text");
  });
});

describe("ComparePage upgrades", () => {
  it("renders SideBySideDiff, dual artifact previews, and publishes a winning snapshot", async () => {
    const fetch = apiMock((path, init) => {
      if (path === "/comparisons/c1") {
        return jsonResponse({
          id: "c1",
          baseline_run_id: "r1",
          columns: [
            {
              run_id: "r1",
              skill_id: "s1",
              skill_name: "sample",
              experiment_name: "baseline-exp",
              snapshot_id: "snap-base-1111",
              status: "completed",
              requested_model: "fixture",
              partial: false,
              note: { text: "", revision: 0 },
              result: {
                complete: true,
                final_reply: { text: "baseline reply", event_id: "e1" },
                artifacts: [{ id: "a1", relative_path: "report.md", hash: "h1", size: 12, state: "complete", error: null }],
                observations: [],
              },
            },
            {
              run_id: "r2",
              skill_id: "s1",
              skill_name: "sample",
              experiment_name: "winner-exp",
              snapshot_id: "snap-win-2222",
              status: "completed",
              requested_model: "fixture",
              partial: false,
              note: { text: "", revision: 0 },
              result: {
                complete: true,
                final_reply: { text: "winner reply", event_id: "e2" },
                artifacts: [{ id: "a2", relative_path: "report.md", hash: "h2", size: 14, state: "complete", error: null }],
                observations: [],
              },
            },
          ],
        });
      }
      if (path.includes("/diff?")) {
        return jsonResponse({
          binary: false,
          diff: "--- r1\n+++ r2\n@@ -1,1 +1,1 @@\n-baseline reply\n+winner reply",
        });
      }
      if (path.includes("/artifact-preview?")) {
        const isR2 = path.includes("run_id=r2");
        return jsonResponse({
          status: "ready",
          artifact: { name: "report.md", type: "text", media_type: "text/plain" },
          text: isR2 ? "WINNER_REPORT_CONTENT" : "BASELINE_REPORT_CONTENT",
          capability_gaps: [],
        });
      }
      if (path === "/versions/snap-win-2222/publish" && init?.method === "POST") {
        return jsonResponse(
          {
            id: "rel-published",
            skill_id: "s1",
            version_label: "1.2.0",
            status: "published",
            current_version_id: "snap-win-2222",
            revision: 1,
          },
          201
        );
      }
    });

    const { container } = view(<ComparePage />, "/skill-eval/compare?comparison=c1");
    await screen.findByText("winner reply");

    // Side-by-side diff rendering & unified toggle.
    fireEvent.click(screen.getByRole("button", { name: "回复差异" }));
    await waitFor(() => expect(container.querySelector('[data-diff-mode="split"]')).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "统一视图" }));
    expect(container.querySelector('[data-diff-mode="unified"]')).toBeTruthy();

    // Side-by-side artifact preview.
    fireEvent.click(screen.getAllByRole("button", { name: "并排预览" })[1]);
    await screen.findByText("BASELINE_REPORT_CONTENT");
    await screen.findByText("WINNER_REPORT_CONTENT");

    // One-click publish winning snapshot.
    const publishButtons = screen.getAllByRole("button", { name: "发布此快照为正式版" });
    expect(publishButtons).toHaveLength(2);
    fireEvent.click(publishButtons[1]);

    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("新版本号"), { target: { value: "1.2.0" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "确认发布" }));

    await screen.findByText(/1\.2\.0/);
    const publishCall = fetch.mock.calls.find(
      ([p, init]) => String(p).endsWith("/versions/snap-win-2222/publish") && init?.method === "POST"
    );
    expect(publishCall).toBeTruthy();
    expect(JSON.parse(String(publishCall![1]?.body))).toEqual({ version: "1.2.0" });
  });
});
