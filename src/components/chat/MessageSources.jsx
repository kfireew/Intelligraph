import { useState } from "react";
import { ChevronRight, FileCode } from "lucide-react";
import { formatCount } from "../../utils/format";

function Disclosure({ open, onToggle, controls, children }) {
  return (
    <button type="button" onClick={onToggle} aria-expanded={open} aria-controls={controls}
      className="inline-flex items-center gap-1 h-7 px-1.5 -ml-1.5 rounded-md text-xs text-muted transition-colors hover:text-fg hover:bg-hover">
      <ChevronRight size={13} className={`transition-transform ${open ? "rotate-90" : ""}`} aria-hidden="true" />
      {children}
    </button>
  );
}

/** "Sources · 3 files" button under an answer; opens the SourcesPanel with the given id. */
export function SourcesToggle({ sources, open, onToggle, controls }) {
  const count = sources.files?.length || 0;
  const chunks = sources.context_stats?.raw_chunks;
  return (
    <Disclosure open={open} onToggle={onToggle} controls={controls}>
      <FileCode size={13} aria-hidden="true" />
      Sources · {count} {count === 1 ? "file" : "files"}{chunks ? ` · ${chunks} chunks` : ""}
    </Disclosure>
  );
}

function Stat({ label, value }) {
  return <div className="flex gap-1"><dt>{label}</dt><dd className="text-muted">{value}</dd></div>;
}

// The backend has reported retrieval stats in two shapes over time; show whichever fields are present.
function SourceStats({ stats }) {
  const has = (key) => stats[key] !== undefined && stats[key] !== null && stats[key] !== "";
  return (
    <dl className="flex flex-wrap gap-x-4 gap-y-1 mt-3 text-xs text-subtle">
      {has("mode") && <Stat label="Mode" value={stats.mode} />}
      {has("strategy") && <Stat label="Strategy" value={stats.strategy} />}
      {has("tokens") && <Stat label="Evidence" value={`${formatCount(stats.tokens)} tokens`} />}
      {has("raw_chunks") && <Stat label="Chunks" value={stats.raw_chunks} />}
      {has("final_chars") && <Stat label="Characters" value={formatCount(stats.final_chars)} />}
      {has("budget_chars") && <Stat label="Budget" value={formatCount(stats.budget_chars)} />}
      {stats.focus?.length > 0 && <Stat label="Focus" value={<span className="font-mono">{stats.focus.join(", ")}</span>} />}
      {has("reason") && <Stat label="Note" value={stats.reason} />}
      {stats.confident === false && <div className="font-medium text-warn">Low confidence</div>}
      {stats.degraded && <div className="font-medium text-warn">Degraded</div>}
    </dl>
  );
}

/** The evidence an answer was built from: files, retrieval stats and (on demand) the full context. */
export function SourcesPanel({ id, sources }) {
  const [contextOpen, setContextOpen] = useState(false);
  const files = sources.files || [];
  const contextId = `${id}-context`;

  return (
    <div id={id} className="mt-1.5 p-3 rounded-md border border-border bg-panel">
      {files.length > 0 && (
        <>
          <div className="mb-1.5 text-xs font-medium text-muted">Files used</div>
          <ul className="flex flex-wrap gap-1.5">
            {files.slice(0, 20).map((file, i) => (
              <li key={i} className="px-1.5 py-0.5 rounded bg-raised font-mono text-xs text-fg break-all">{file}</li>
            ))}
          </ul>
        </>
      )}
      {sources.context_stats && <SourceStats stats={sources.context_stats} />}
      {sources.context && (
        <div className="mt-2">
          <Disclosure open={contextOpen} onToggle={() => setContextOpen(!contextOpen)} controls={contextId}>
            {contextOpen ? "Hide" : "Show"} full context
          </Disclosure>
          {contextOpen && (
            <pre id={contextId} tabIndex={0}
              className="mt-1.5 p-3 max-h-[400px] overflow-auto rounded-md border border-border bg-code font-mono text-xs leading-relaxed text-fg whitespace-pre-wrap break-words">
              {sources.context}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
