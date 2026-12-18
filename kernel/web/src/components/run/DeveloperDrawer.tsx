import { useEffect, useState } from 'react';
import type { EvidenceBundle, Verdict } from '../../api/types';
import { CopyButton } from '../CopyButton';
import { JsonView } from '../JsonView';
import { EmptyState, ErrorNotice } from '../StateMessage';
import { prettyJson } from '../../lib/format';

interface DeveloperDrawerProps {
  open: boolean;
  onClose: () => void;
  evidence: EvidenceBundle | null;
  verdict: Verdict | null;
  evidenceError: string | null;
  verdictError: string | null;
  replayCmd: string;
}

type DrawerTab = 'evidence' | 'verdict';

export function DeveloperDrawer({
  open,
  onClose,
  evidence,
  verdict,
  evidenceError,
  verdictError,
  replayCmd,
}: DeveloperDrawerProps) {
  const [tab, setTab] = useState<DrawerTab>('evidence');

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  const activeValue = tab === 'evidence' ? evidence : verdict;
  const activeError = tab === 'evidence' ? evidenceError : verdictError;
  const activeLabel = tab === 'evidence' ? 'EvidenceBundle' : 'Verdict';

  return (
    <>
      <div
        className={`rd-drawer-backdrop${open ? ' is-open' : ''}`}
        onClick={onClose}
        aria-hidden="true"
      />
      <aside
        className={`rd-drawer${open ? ' is-open' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="rd-drawer-title"
        aria-hidden={!open}
      >
        <div className="rd-drawer-head">
          <div>
            <h2 id="rd-drawer-title" style={{ fontSize: 15, fontWeight: 650 }}>
              开发者契约与复现数据
            </h2>
            <p className="small muted">
              面向内核调试与 CI 流水线的底层 JSON 结构（日常使用无需关注）
            </p>
          </div>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>
            关闭 (Esc)
          </button>
        </div>
        <div className="rd-drawer-body">
          <div className="rd-replay-box">
            <div style={{ minWidth: 0 }}>
              <div className="xs muted">本地一键复现命令 (replay_cmd)</div>
              <div
                className="mono small truncate"
                style={{ fontWeight: 600, marginTop: 2 }}
                title={replayCmd}
              >
                {replayCmd}
              </div>
            </div>
            <CopyButton text={replayCmd} label="复制" copiedLabel="已复制" />
          </div>

          <div className="rd-drawer-tabs">
            <button
              type="button"
              className={`rd-filter-pill${tab === 'evidence' ? ' is-active' : ''}`}
              onClick={() => setTab('evidence')}
              aria-pressed={tab === 'evidence'}
            >
              EvidenceBundle
            </button>
            <button
              type="button"
              className={`rd-filter-pill${tab === 'verdict' ? ' is-active' : ''}`}
              onClick={() => setTab('verdict')}
              aria-pressed={tab === 'verdict'}
            >
              Verdict
            </button>
            {activeValue ? (
              <CopyButton
                className="rd-drawer-copy"
                text={prettyJson(activeValue)}
                label="复制 JSON"
                copiedLabel="已复制 JSON"
              />
            ) : null}
          </div>

          {activeError ? <ErrorNotice message={activeError} /> : null}
          {!activeError && !activeValue ? (
            <EmptyState
              title={`${activeLabel} 不可用`}
              detail="未返回该契约载荷。"
            />
          ) : null}
          {activeValue ? (
            <JsonView
              value={activeValue}
              testId={tab === 'evidence' ? 'evidence-json' : 'verdict-json'}
              className="rd-drawer-json"
            />
          ) : null}
        </div>
      </aside>
    </>
  );
}