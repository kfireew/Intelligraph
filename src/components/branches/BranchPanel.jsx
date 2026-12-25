import { useCallback, useEffect, useState } from "react";
import { Check, GitBranch, Loader2, RefreshCw, Search } from "lucide-react";
import { Button } from "../ui/Button";
import { EmptyState } from "../ui/EmptyState";
import { INPUT_CLASS } from "../ui/Field";
import { Notice } from "../ui/Notice";
import { PageHeader } from "../ui/Section";
import { isBusy } from "../projects/projectStatus";
import { formatRelativeTime } from "../../utils/format";

const MAX_VISIBLE = 200;

function BranchRow({ name, current, isDefault, selected, onSelect }) {
  return (
    <li>
      <label className={`flex items-center gap-2.5 h-9 px-3 cursor-pointer transition-colors ${selected ? "bg-accent-soft" : "hover:bg-hover"}`}>
        <input type="radio" name="branch" value={name} checked={selected} onChange={() => onSelect(name)}
          className="shrink-0 appearance-none w-3.5 h-3.5 rounded-full border border-border-strong bg-bg checked:border-4 checked:border-accent-text" />
        <span className="flex-1 min-w-0 truncate font-mono text-[13px] text-fg">{name}</span>
        {isDefault && <span className="shrink-0 text-xs text-subtle">default</span>}
        {current && (
          <span className="inline-flex items-center gap-1 shrink-0 text-xs text-ok">
            <Check size={12} aria-hidden="true" /> current
          </span>
        )}
      </label>
    </li>
  );
}

/** Remote branches of a cloned project: pull the current one, or switch (pull + rebuild) to another. */
export function BranchPanel({ activeProject, onPull, fetchBranches }) {
  const pid = activeProject.id;
  const isCloned = !!activeProject.git_url;
  const [branches, setBranches] = useState([]);
  const [currentBranch, setCurrentBranch] = useState("");
  const [info, setInfo] = useState(null);
  const [selectedBranch, setSelectedBranch] = useState("");
  const [loading, setLoading] = useState(true);
  const [switching, setSwitching] = useState(false);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");

  const loadBranches = useCallback(async () => {
    if (!isCloned) {
      setBranches([]);
      setCurrentBranch("");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError("");
    const data = await fetchBranches(pid);
    if (data) {
      setBranches(data.branches || []);
      setInfo(data);
      setCurrentBranch(data.current || "");
      setSelectedBranch(data.current || "");
    } else {
      setError("The branch list could not be loaded. The pod may not be able to reach the repository.");
    }
    setLoading(false);
  }, [pid, isCloned, fetchBranches]);

  // also reload when a pull or rebuild finishes, so the commit and "new commits" notice are current
  useEffect(() => { loadBranches(); }, [loadBranches, activeProject.commit, activeProject.status === "ready"]);

  const handleSwitch = async () => {
    if (!selectedBranch || selectedBranch === currentBranch) return;
    setSwitching(true);
    setError("");
    try {
      await onPull(pid, selectedBranch);
      setCurrentBranch(selectedBranch);
    } catch (e) {
      setError(e.message || "Failed to switch branch");
    } finally {
      setSwitching(false);
    }
  };

  if (!isCloned) {
    return <EmptyState icon={GitBranch} title="Not a cloned project">Branch switching is only available for projects cloned from a Git URL.</EmptyState>;
  }

  const query = search.trim().toLowerCase();
  const filtered = query ? branches.filter((b) => b.toLowerCase().includes(query)) : branches;
  const visible = filtered.slice(0, MAX_VISIBLE);
  const busy = switching || isBusy(activeProject.status);
  const canSwitch = selectedBranch && selectedBranch !== currentBranch && !busy;
  const commit = activeProject.commit || info?.current_commit || "";
  const subject = activeProject.commit_subject || info?.commit_subject || "";
  const builtAt = activeProject.built_at || info?.built_at || "";

  return (
    <div className="flex-1 min-h-0 overflow-y-auto">
      <div className="max-w-[720px] px-8 py-7">
        <PageHeader title="Branches">
          A project follows one branch. Pull the latest commits of that branch, or switch to another one; either
          way the code graph, index and documentation are rebuilt from the new commit.
        </PageHeader>

        <div className="flex items-center gap-3 p-3 rounded-md border border-border bg-panel">
          <GitBranch size={15} className="shrink-0 text-muted" aria-hidden="true" />
          <div className="flex-1 min-w-0">
            <div className="text-xs text-subtle">Current branch</div>
            <div className="font-mono text-[13px] text-fg truncate">
              {currentBranch || activeProject.branch || "default branch"}
              {commit && <span className="text-subtle"> @ {commit.slice(0, 7)}</span>}
            </div>
            {(subject || builtAt) && (
              <div className="mt-0.5 text-xs text-subtle truncate">
                {subject}{subject && builtAt ? " · " : ""}{builtAt ? `built ${formatRelativeTime(builtAt)}` : ""}
              </div>
            )}
          </div>
          <Button icon={RefreshCw} variant={info?.update_available ? "primary" : "secondary"} disabled={busy}
            onClick={() => onPull(pid)}>Pull latest</Button>
        </div>
        {info?.update_available && !busy && (
          <Notice tone="warning" className="mt-3">
            <span className="font-mono">{currentBranch}</span> has new commits on the remote. The graph, chat and
            documentation still describe commit <span className="font-mono">{commit.slice(0, 7)}</span> until you pull.
          </Notice>
        )}
        {info?.branch_deleted && (
          <Notice tone="warning" className="mt-3">
            <span className="font-mono">{currentBranch}</span> no longer exists on the remote (merged or deleted).
            Switch to another branch below.
          </Notice>
        )}

        <div className="flex items-end justify-between gap-3 mt-7 mb-2">
          <h2 className="text-[15px] font-semibold text-fg">
            Remote branches{!loading && !error && <span className="ml-2 text-xs font-normal text-subtle">{branches.length}</span>}
          </h2>
          <Button size="sm" variant="ghost" icon={RefreshCw} disabled={loading} onClick={loadBranches}>Refresh</Button>
        </div>

        {loading ? (
          <div className="flex items-center gap-2 py-6 text-[13px] text-muted" role="status">
            <Loader2 size={14} className="animate-spin" aria-hidden="true" /> Loading branches…
          </div>
        ) : (
          <>
            {error && <Notice tone="error" className="mb-3">{error}</Notice>}
            {branches.length > 0 && (
              <>
                <div className="relative">
                  <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-subtle pointer-events-none" aria-hidden="true" />
                  <input type="search" value={search} onChange={(e) => setSearch(e.target.value)}
                    aria-label="Search branches" placeholder="Search branches" className={`${INPUT_CLASS} pl-8 font-mono`} />
                </div>
                {visible.length === 0 ? (
                  <p className="mt-3 text-[13px] text-subtle">No branch matches “{search.trim()}”.</p>
                ) : (
                  <ul role="radiogroup" aria-label="Remote branches"
                    className="mt-2 max-h-[360px] overflow-y-auto rounded-md border border-border divide-y divide-border">
                    {visible.map((name) => (
                      <BranchRow key={name} name={name} current={name === currentBranch} isDefault={name === info?.default}
                        selected={name === selectedBranch} onSelect={setSelectedBranch} />
                    ))}
                  </ul>
                )}
                {filtered.length > MAX_VISIBLE && (
                  <p className="mt-2 text-xs text-subtle">
                    Showing the first {MAX_VISIBLE} of {filtered.length} branches. Search to narrow the list.
                  </p>
                )}
                <div className="flex items-center gap-3 mt-4">
                  <Button variant="primary" icon={GitBranch} disabled={!canSwitch} loading={switching} onClick={handleSwitch}>
                    {switching ? "Switching and rebuilding" : "Switch branch"}
                  </Button>
                  {selectedBranch && selectedBranch !== currentBranch && (
                    <p className="text-xs text-muted">
                      Pulls <span className="font-mono text-fg">{selectedBranch}</span> and rebuilds the graph.
                    </p>
                  )}
                </div>
              </>
            )}
            {!error && branches.length === 0 && (
              <p className="text-[13px] text-subtle">The repository reported no remote branches.</p>
            )}
          </>
        )}
      </div>
    </div>
  );
}
