import { useEffect, useMemo, useRef, useState } from "react";
import { BookOpen, Download, FileWarning, Loader2, PenLine, RefreshCw } from "lucide-react";
import { useDocs } from "../../hooks/useDocs";
import { Markdown } from "../Markdown";
import { Button } from "../ui/Button";
import { CopyButton } from "../ui/CopyButton";
import { EmptyState } from "../ui/EmptyState";
import { Notice } from "../ui/Notice";
import { DocsNav } from "./DocsNav";
import { bundlePages, pageTitle, resolveLink, sortPages } from "./docPages";

function downloadMarkdown(filename, text) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/markdown" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

/** Documentation generated from the project's index: a page list and the selected page. */
function reportLine(report) {
  if (!report) return null;
  const stale = report.stale?.length || 0;
  const wrote = report.written?.length || 0;
  if (wrote || report.model_calls) {
    const removed = report.dropped_statements || 0;
    return `${report.model} wrote ${wrote} of ${report.modules} module descriptions in ${report.model_calls} calls`
      + (report.reused?.length ? `; ${report.reused.length} were unchanged and kept` : "")
      + (removed ? `. ${removed} statement${removed === 1 ? "" : "s"} naming code that is not in the module ${removed === 1 ? "was" : "were"} removed` : "")
      + ".";
  }
  if (stale) return `${stale} module description${stale === 1 ? " is" : "s are"} older than the code. “Write with the model” updates only those.`;
  return null;
}

export function DocsPanel({ activeProject, llm }) {
  const pid = activeProject.id;
  const docs = useDocs(pid);
  const { status, load } = docs;
  const [activePath, setActivePath] = useState("README.md");
  const contentRef = useRef(null);

  useEffect(() => {
    if (pid && status === "idle") load();
  }, [pid, status, load]);

  useEffect(() => { setActivePath("README.md"); }, [pid]);

  const pages = useMemo(
    () => (docs.files ? sortPages(docs.files).map((path) => ({ path, title: pageTitle(path, docs.files[path]) })) : []),
    [docs.files],
  );

  const openPage = (path) => {
    setActivePath(path);
    contentRef.current?.scrollTo({ top: 0 });
  };

  if (status === "idle" || status === "loading") {
    return <EmptyState icon={Loader2} spin title="Generating documentation">Reading the code index of {activeProject.name}…</EmptyState>;
  }
  if (status === "no-index") {
    return (
      <EmptyState icon={FileWarning} title="No index yet"
        actions={<Button icon={RefreshCw} onClick={load}>Try again</Button>}>
        Documentation is written from the project's code index, and {activeProject.name} does not have one yet.
        Wait for the build to finish, or pull the project again from the Branches tab.
      </EmptyState>
    );
  }
  if (status === "error") {
    return (
      <EmptyState icon={FileWarning} title="Documentation could not be generated"
        actions={<Button icon={RefreshCw} onClick={load}>Try again</Button>}>
        {docs.error}
      </EmptyState>
    );
  }
  if (pages.length === 0) {
    return (
      <EmptyState icon={BookOpen} title="No pages"
        actions={<Button icon={RefreshCw} loading={docs.regenerating} onClick={docs.regenerate}>Regenerate</Button>}>
        The index of {activeProject.name} produced no documentation pages.
      </EmptyState>
    );
  }

  const llmReady = !!(llm?.llmUrl && llm?.model);
  const summary = reportLine(docs.report);
  const currentPath = activePath in docs.files ? activePath : pages[0].path;
  const markdown = docs.files[currentPath];

  return (
    <div className="flex flex-1 min-w-0 min-h-0">
      <DocsNav pages={pages} activePath={currentPath} onSelect={openPage} />
      <section className="flex flex-col flex-1 min-w-0 min-h-0" aria-label="Documentation page">
        <div className="flex items-center gap-2 shrink-0 h-10 pl-6 pr-4 border-b border-border">
          <span className="flex-1 min-w-0 truncate font-mono text-xs text-muted">{currentPath}</span>
          <CopyButton text={markdown} label="Copy page as Markdown" />
          <Button size="sm" variant="ghost" icon={Download}
            onClick={() => downloadMarkdown(`${activeProject.name || "project"}-docs.md`, bundlePages(docs.files))}>
            Download all ({pages.length} {pages.length === 1 ? "page" : "pages"})
          </Button>
          <Button size="sm" icon={RefreshCw} loading={docs.regenerating} disabled={!!docs.writing}
            onClick={docs.regenerate}>Regenerate</Button>
          <Button size="sm" variant="primary" icon={PenLine} loading={!!docs.writing}
            disabled={!llmReady || docs.regenerating}
            title={llmReady
              ? "The model describes each module from a short listing of its code. Only modules whose code changed are rewritten."
              : "Choose a model in Settings first"}
            onClick={() => docs.write({ llmUrl: llm.llmUrl, llmToken: llm.llmToken, model: llm.model })}>
            Write with the model
          </Button>
        </div>
        {docs.error && <Notice tone="error" className="mx-6 mt-3">{docs.error}</Notice>}
        {docs.writing && (
          <div className="mx-6 mt-3" role="status" aria-live="polite">
            <div className="flex items-baseline justify-between text-xs text-muted">
              <span>
                {docs.writing.total
                  ? <>Writing <span className="font-mono text-fg">{docs.writing.label}</span></>
                  : "Starting…"}
              </span>
              {docs.writing.total > 0 && <span className="font-mono">{docs.writing.done + 1} / {docs.writing.total}</span>}
            </div>
            <div className="mt-1.5 h-1 rounded-full bg-hover overflow-hidden">
              <div className="h-full bg-accent transition-[width] duration-300"
                style={{ width: `${docs.writing.total ? Math.round(((docs.writing.done + 0.5) / docs.writing.total) * 100) : 3}%` }} />
            </div>
          </div>
        )}
        {!docs.writing && summary && (
          <Notice tone={docs.report?.failed?.length ? "warning" : "info"} className="mx-6 mt-3">
            {summary}
            {docs.report?.failed?.length > 0 && <> {docs.report.failed.length} could not be written: {docs.report.failed[0]}</>}
          </Notice>
        )}
        <div ref={contentRef} tabIndex={-1} className="flex-1 min-h-0 overflow-y-auto">
          <div className="max-w-[880px] px-8 py-7">
            <Markdown onLinkClick={(href) => {
              const target = resolveLink(href, currentPath, docs.files);
              if (target) openPage(target);
            }}>{markdown}</Markdown>
          </div>
        </div>
      </section>
    </div>
  );
}
