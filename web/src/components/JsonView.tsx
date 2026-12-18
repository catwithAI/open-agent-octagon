import type { ReactNode } from 'react';

interface JsonViewProps {
  value: unknown;
  testId?: string;
  className?: string;
}

const TOKEN =
  /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;

function highlight(source: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let cursor = 0;
  let index = 0;
  let match: RegExpExecArray | null;

  TOKEN.lastIndex = 0;
  while ((match = TOKEN.exec(source)) !== null) {
    if (match.index > cursor) {
      nodes.push(source.slice(cursor, match.index));
    }
    if (match[1] !== undefined) {
      if (match[2] !== undefined) {
        nodes.push(
          <span key={index++} className="j-key">
            {match[1]}
          </span>,
          <span key={index++} className="j-punct">
            {match[2]}
          </span>,
        );
      } else {
        nodes.push(
          <span key={index++} className="j-string">
            {match[1]}
          </span>,
        );
      }
    } else if (match[3] !== undefined) {
      nodes.push(
        <span key={index++} className={match[3] === 'null' ? 'j-null' : 'j-bool'}>
          {match[3]}
        </span>,
      );
    } else if (match[4] !== undefined) {
      nodes.push(
        <span key={index++} className="j-number">
          {match[4]}
        </span>,
      );
    }
    cursor = TOKEN.lastIndex;
  }
  if (cursor < source.length) nodes.push(source.slice(cursor));
  return nodes;
}

export function JsonView({ value, testId, className = '' }: JsonViewProps) {
  let text: string;
  try {
    text = JSON.stringify(value, null, 2) ?? 'null';
  } catch {
    text = String(value);
  }
  return (
    <pre className={`json-view ${className}`.trim()} data-testid={testId}>
      <code>{highlight(text)}</code>
    </pre>
  );
}