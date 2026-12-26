import { useState } from "react";
import { GitBranch, Pencil, RefreshCw, Share2, Trash2 } from "lucide-react";
import { Button, IconButton } from "../ui/Button";
import { StatusPill } from "../ui/StatusPill";
import { RenameInput } from "../projects/RenameInput";
import { describeStatus } from "../projects/projectStatus";
import { formatCount } from "../../utils/format";

export function ProjectHeader({ project, onRename, onPull, onShare, onDelete }) {
  const [renaming, setRenaming] = useState(false);

  if (!project) {
    return (
      <header className="flex items-center h-14 shrink-0 px-6">
        <h1 className="text-base font-semibold text-muted">No project selected</h1>
      </header>
    );
  }

  const status = describeStatus(project.status);
  const canSync = !!project.git_url && project.status === "ready";

  return (
    <header className="flex items-center gap-4 h-14 shrink-0 px-6">
      <div className="flex items-center gap-3 flex-1 min-w-0">
        {renaming ? (
          <RenameInput project={project} className="w-64 h-8 px-2 text-base font-semibold"
            onSubmit={(name) => { onRename(project.id, name); setRenaming(false); }}
            onCancel={() => setRenaming(false)} />
        ) : (
          <h1 className="text-base font-semibold text-fg truncate">{project.name}</h1>
        )}
        {project.branch && (
          <span className="inline-flex items-center gap-1 shrink min-w-0 h-5 px-1.5 rounded border border-border font-mono text-xs text-muted"
            title={`Built from ${project.branch}${project.commit ? ` at commit ${project.commit.slice(0, 7)}` : ""}${project.commit_subject ? ` (${project.commit_subject})` : ""}`}>
            <GitBranch size={11} className="shrink-0" aria-hidden="true" />
            <span className="truncate">{project.branch}</span>
            {project.commit && <span className="shrink-0 text-subtle">@ {project.commit.slice(0, 7)}</span>}
          </span>
        )}
        <StatusPill tone={status.tone} icon={status.icon} spin={status.spin}>{status.label}</StatusPill>
        <span className="shrink-0 text-xs text-subtle whitespace-nowrap">
          {formatCount(project.nodes)} nodes · {formatCount(project.edges)} edges
        </span>
      </div>
      <div className="flex items-center gap-1.5 shrink-0">
        {canSync && (
          <>
            <Button size="sm" icon={RefreshCw} onClick={() => onPull(project.id)}>Pull latest</Button>
            <Button size="sm" icon={Share2} onClick={() => onShare(project.id)}>Share</Button>
          </>
        )}
        <IconButton icon={Pencil} label="Rename project" onClick={() => setRenaming(true)} />
        <IconButton icon={Trash2} label="Delete project" tone="danger" onClick={() => onDelete(project)} />
      </div>
    </header>
  );
}
