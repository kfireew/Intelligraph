import { useRef, useState } from "react";
import { ExternalLink, Loader2, RotateCw } from "lucide-react";
import { Button } from "../ui/Button";
import { Notice } from "../ui/Notice";
import { formatCount } from "../../utils/format";

// The graph page has its own search box; typing a symbol there selects and centres its node.
function searchInGraph(iframe, term) {
  try {
    const input = iframe?.contentDocument?.getElementById("search");
    if (!input) return false;
    input.value = term;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
    return true;
  } catch {
    return false;
  }
}

/**
 * The project's code graph (a page rendered by the backend) in an iframe.
 * `matchedNodes` are the symbols the last chat answer was built around; each one
 * can be looked up in the graph with a click.
 */
export function GraphPanel({ activeProject, graph, matchedNodes }) {
  const iframeRef = useRef(null);
  const [reloadCount, setReloadCount] = useState(0);
  const [frameLoaded, setFrameLoaded] = useState(false);

  const graphUrl = `/projects/${activeProject.id}/graph-html`;
  const shown = graph.graphData?.graphify;
  const frameKey = `${activeProject.id}-${activeProject.status || "unknown"}-${reloadCount}`;

  return (
    <div className="flex flex-col flex-1 min-w-0 min-h-0">
      <div className="flex items-center gap-3 shrink-0 min-h-10 px-6 py-1.5 border-b border-border">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 flex-1 min-w-0 text-xs text-muted">
          {graph.status === "loading" && (
            <span className="inline-flex items-center gap-1.5"><Loader2 size={12} className="animate-spin" aria-hidden="true" /> Loading graph data…</span>
          )}
          {graph.status !== "loading" && shown?.nodes && (
            <span>Showing {formatCount(shown.nodes.length)} nodes · {formatCount(shown.links?.length)} links</span>
          )}
          {matchedNodes.length > 0 && (
            <span className="flex flex-wrap items-center gap-1.5">
              <span className="text-subtle">From the last answer:</span>
              {matchedNodes.map((node) => (
                <button key={node.id} type="button" disabled={!frameLoaded}
                  onClick={() => searchInGraph(iframeRef.current, node.label || node.id)}
                  title="Find in graph"
                  className="h-5 px-1.5 rounded border border-border bg-panel font-mono text-[11px] text-fg transition-colors hover:bg-hover disabled:opacity-50">
                  {node.label || node.id}
                </button>
              ))}
            </span>
          )}
        </div>
        <Button size="sm" variant="ghost" icon={RotateCw}
          onClick={() => { setFrameLoaded(false); setReloadCount((n) => n + 1); }}>
          Reload
        </Button>
        <a href={graphUrl} target="_blank" rel="noreferrer"
          className="inline-flex items-center gap-1.5 h-7 px-2.5 rounded-md text-xs font-medium text-muted transition-colors hover:text-fg hover:bg-hover">
          <ExternalLink size={14} aria-hidden="true" /> Open in new tab
        </a>
      </div>
      {graph.status === "error" && (
        <Notice tone="warning" className="mx-6 mt-3">Graph data could not be loaded. The view below may be empty until the project is rebuilt.</Notice>
      )}
      {/* The graph page is dark in both themes, so its frame keeps a fixed dark backdrop. */}
      <div className="relative flex-1 min-h-0 m-3 overflow-hidden rounded-md border border-border bg-[#0b0c0e]">
        <iframe ref={iframeRef} key={frameKey} src={graphUrl} title={`Code graph of ${activeProject.name}`}
          onLoad={() => setFrameLoaded(true)}
          sandbox="allow-scripts allow-same-origin" className="block w-full h-full border-0" />
      </div>
    </div>
  );
}
