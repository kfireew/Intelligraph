import { useState } from "react";
import { AlertTriangle } from "lucide-react";
import { Button } from "../ui/Button";
import { INPUT_CLASS } from "../ui/Field";

/** Shown in the sidebar when a pull was rejected because the project's repository token expired. */
export function TokenExpiredNotice({ project, onUpdateToken }) {
  const [editing, setEditing] = useState(false);
  const [token, setToken] = useState("");
  const [failed, setFailed] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    if (!token.trim()) return;
    const ok = await onUpdateToken(project.id, token.trim());
    if (ok) {
      setEditing(false);
      setToken("");
    }
    setFailed(!ok);
  };

  return (
    <div className="mt-2 p-2.5 rounded-md border border-warn/30 bg-warn-soft">
      <div className="flex items-start gap-1.5 text-xs font-medium text-warn">
        <AlertTriangle size={13} className="shrink-0 mt-px" aria-hidden="true" />
        <span className="min-w-0 break-words">Token expired: {project.name}</span>
      </div>
      {editing ? (
        <form onSubmit={submit} className="mt-2 space-y-1.5">
          <input type="password" autoFocus value={token} onChange={(e) => setToken(e.target.value)}
            aria-label={`New access token for ${project.name}`} placeholder="New BBDC-… token"
            className={`${INPUT_CLASS} h-7 font-mono text-xs`} />
          {failed && <p className="text-xs text-danger" role="alert">The token was not accepted.</p>}
          <div className="flex gap-1.5">
            <Button type="submit" variant="primary" size="sm" disabled={!token.trim()}>Save</Button>
            <Button variant="ghost" size="sm" onClick={() => setEditing(false)}>Cancel</Button>
          </div>
        </form>
      ) : (
        <Button variant="secondary" size="sm" className="mt-2"
          onClick={() => { setEditing(true); setToken(""); setFailed(false); }}>
          Update token
        </Button>
      )}
    </div>
  );
}
