import { KeyRound } from "lucide-react";
import { Button } from "../ui/Button";
import { CodeBlock } from "../ui/CodeBlock";
import { CopyButton } from "../ui/CopyButton";
import { INPUT_CLASS } from "../ui/Field";
import { Notice } from "../ui/Notice";
import { useMcpToken } from "./useMcpToken";

/** Access token + the command that pulls this project's built index to a developer machine. */
export function SnapshotSync({ project, podUrl, runPy }) {
  const mcp = useMcpToken(project.id);
  const command = `python ${runPy} sync --pod ${podUrl} --project ${project.id} --token ${mcp.token || "YOUR-MCP-TOKEN"}`;

  return (
    <div className="mt-5">
      <h3 className="mb-2 text-[13px] font-semibold text-fg">Snapshot of “{project.name}”</h3>
      {mcp.token ? (
        <div className="flex items-center gap-1.5">
          <input type="text" readOnly value={mcp.token} aria-label="Access token"
            onFocus={(e) => e.target.select()} className={`${INPUT_CLASS} font-mono text-xs`} />
          <CopyButton text={mcp.token} label="Copy access token" boxed />
          <Button variant="danger" disabled={mcp.loading} onClick={mcp.revoke}>Revoke</Button>
        </div>
      ) : (
        <Button icon={KeyRound} loading={mcp.loading} onClick={mcp.generate}>Generate access token</Button>
      )}
      {mcp.error && <Notice tone="error" className="mt-2">{mcp.error}</Notice>}
      <CodeBlock code={command} wrap className="mt-3" />
      <p className="mt-2 text-xs text-subtle">Run it again after the project is pulled or rebuilt here.</p>
    </div>
  );
}
