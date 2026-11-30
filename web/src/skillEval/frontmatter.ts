export interface FrontmatterIssue {
  severity: "error" | "warning";
  line: number;
  messageZh: string;
  messageEn: string;
}

export interface FrontmatterValidationResult {
  valid: boolean;
  hasFrontmatter: boolean;
  name: string | null;
  description: string | null;
  issues: FrontmatterIssue[];
}

function unquoteYamlScalar(raw: string): string {
  const trimmed = raw.trim();
  if (trimmed.length >= 2) {
    if (trimmed.startsWith('"') && trimmed.endsWith('"')) {
      return trimmed
        .slice(1, -1)
        .replace(/\\"/g, '"')
        .replace(/\\n/g, "\n")
        .replace(/\\\\/g, "\\");
    }
    if (trimmed.startsWith("'") && trimmed.endsWith("'")) {
      return trimmed.slice(1, -1).replace(/''/g, "'");
    }
  }
  const commentIndex = trimmed.search(/\s+#/);
  return (commentIndex >= 0 ? trimmed.slice(0, commentIndex) : trimmed).trim();
}

export function validateSkillFrontmatter(text: string): FrontmatterValidationResult {
  const issues: FrontmatterIssue[] = [];
  const normalized = text.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
  const lines = normalized.split("\n");

  if (lines[0]?.trim() !== "---") {
    issues.push({
      severity: "warning",
      line: 1,
      messageZh: "缺少 YAML Frontmatter（第 1 行应以 --- 开头）",
      messageEn: "Missing YAML frontmatter (expected --- delimiter on line 1)",
    });
    return {
      valid: true,
      hasFrontmatter: false,
      name: null,
      description: null,
      issues,
    };
  }

  let closingIndex = -1;
  for (let i = 1; i < lines.length; i++) {
    if (lines[i].trim() === "---") {
      closingIndex = i;
      break;
    }
  }

  if (closingIndex === -1) {
    issues.push({
      severity: "error",
      line: 1,
      messageZh: "YAML Frontmatter 未闭合（缺少结束分隔符 ---）",
      messageEn: "Unclosed YAML frontmatter (missing closing --- delimiter)",
    });
    return {
      valid: false,
      hasFrontmatter: true,
      name: null,
      description: null,
      issues,
    };
  }

  const fields = new Map<string, string>();
  const fieldLines = new Map<string, number>();
  let currentKey: string | null = null;
  let inBlockScalar = false;
  let blockStyle: "|" | ">" = "|";
  let blockLines: string[] = [];

  const flushBlockScalar = () => {
    if (!inBlockScalar || !currentKey) return;
    const joined =
      blockStyle === ">"
        ? blockLines
            .map((line) => line.trim())
            .join(" ")
            .trim()
        : blockLines
            .map((line) => line.trim())
            .join("\n")
            .trim();
    fields.set(currentKey, joined);
    inBlockScalar = false;
    blockLines = [];
  };

  for (let i = 1; i < closingIndex; i++) {
    const raw = lines[i];
    const lineNo = i + 1;
    const trimmed = raw.trim();
    const indent = raw.length - raw.trimStart().length;

    if (inBlockScalar) {
      if (trimmed === "" || indent > 0) {
        blockLines.push(raw);
        continue;
      }
      flushBlockScalar();
    }

    if (trimmed === "" || trimmed.startsWith("#")) {
      continue;
    }

    if (indent > 0) {
      if (!currentKey) {
        issues.push({
          severity: "error",
          line: lineNo,
          messageZh: `第 ${lineNo} 行存在意外缩进（缺少上级键）`,
          messageEn: `Unexpected indentation on line ${lineNo} without a parent key`,
        });
      }
      continue;
    }

    const match = /^([^:#\s][^:#]*?)\s*:(?:\s*(.*))?$/.exec(raw);
    if (!match) {
      issues.push({
        severity: "error",
        line: lineNo,
        messageZh: `第 ${lineNo} 行 Frontmatter 语法无效（缺少 ":" 分隔符）`,
        messageEn: `Malformed frontmatter line ${lineNo} (missing ":" key-value separator)`,
      });
      continue;
    }

    const key = match[1].trim();
    const rawValue = (match[2] ?? "").trim();
    currentKey = key;
    fieldLines.set(key, lineNo);

    if (/^[|>][-+]?\d*$/.test(rawValue)) {
      inBlockScalar = true;
      blockStyle = rawValue.startsWith(">") ? ">" : "|";
      blockLines = [];
      fields.set(key, "");
    } else {
      fields.set(key, unquoteYamlScalar(rawValue));
    }
  }

  flushBlockScalar();

  const name = (fields.get("name") || "").trim() || null;
  const description = (fields.get("description") || "").trim() || null;

  if (!name) {
    issues.push({
      severity: "error",
      line: fieldLines.get("name") ?? 1,
      messageZh: "Frontmatter 缺少必填的 name 字段",
      messageEn: "Frontmatter requires a non-empty name field",
    });
  }

  if (!description) {
    issues.push({
      severity: "warning",
      line: fieldLines.get("description") ?? Math.min(closingIndex + 1, lines.length),
      messageZh: "建议在 Frontmatter 中补充 description 字段",
      messageEn: "Recommended frontmatter field description is missing or empty",
    });
  }

  return {
    valid: !issues.some((issue) => issue.severity === "error"),
    hasFrontmatter: true,
    name,
    description,
    issues,
  };
}
