import { useState } from "react";
import { describeStatus } from "./projectStatus";
import { RenameInput } from "./RenameInput";

function StatusDot({ status }) {
  const { dot, label, spin } = describeStatus(status);
  return (
    <span className="flex shrink-0 w-2 h-2" title={label}>
      <span className={`w-2 h-2 rounded-full ${dot} ${spin ? "animate-pulse" : ""}`} />
      <span className="sr-only">{label}</span>
    </span>
  );
}

/** Project rows. Click selects; double-click (or the rename button in the header) renames. */
export function ProjectList({ projects, activePid, collapsed, onSelect, onRename }) {
  const [renamingId, setRenamingId] = useState(null);

  if (!projects.length) {
    return collapsed ? null : <p className="px-2 py-1.5 text-[13px] text-subtle">No projects yet</p>;
  }

  if (collapsed) {
    return (
      <ul className="flex flex-col items-center gap-0.5">
        {projects.map((p) => (
          <li key={p.id}>
            <button type="button" onClick={() => onSelect(p.id)} title={p.name}
              aria-label={p.name} aria-current={p.id === activePid ? "true" : undefined}
              className={`relative flex items-center justify-center w-8 h-8 rounded-md text-xs font-semibold uppercase transition-colors ${
                p.id === activePid ? "bg-hover text-fg" : "text-muted hover:text-fg hover:bg-hover"
              }`}>
              {p.name?.[0] || "?"}
              <span className={`absolute right-1 bottom-1 w-1.5 h-1.5 rounded-full ${describeStatus(p.status).dot}`} />
            </button>
          </li>
        ))}
      </ul>
    );
  }

  return (
    <ul className="space-y-px">
      {projects.map((p) => {
        const active = p.id === activePid;
        if (renamingId === p.id) {
          return (
            <li key={p.id} className="flex items-center gap-2.5 h-8 px-2 rounded-md bg-hover">
              <StatusDot status={p.status} />
              <RenameInput project={p} className="flex-1 h-6 px-1.5 text-[13px]"
                onSubmit={(name) => { onRename(p.id, name); setRenamingId(null); }}
                onCancel={() => setRenamingId(null)} />
            </li>
          );
        }
        return (
          <li key={p.id}>
            <button type="button" onClick={() => onSelect(p.id)} onDoubleClick={() => setRenamingId(p.id)}
              aria-current={active ? "true" : undefined} title="Double-click to rename"
              className={`flex items-center gap-2.5 w-full h-8 px-2 rounded-md text-left text-[13px] transition-colors ${
                active ? "bg-hover text-fg font-medium" : "text-muted hover:text-fg hover:bg-hover"
              }`}>
              <StatusDot status={p.status} />
              <span className="flex-1 truncate">{p.name}</span>
              <span className="shrink-0 font-mono text-[11px] font-normal text-subtle">#{p.id}</span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
