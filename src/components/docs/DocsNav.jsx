import { useState } from "react";
import { Search } from "lucide-react";
import { INPUT_CLASS } from "../ui/Field";

function PageLink({ page, active, onSelect }) {
  return (
    <li>
      <button type="button" onClick={() => onSelect(page.path)} aria-current={active ? "page" : undefined} title={page.path}
        className={`block w-full px-2.5 py-1.5 rounded-md text-left text-[13px] truncate transition-colors ${
          active ? "bg-hover text-fg font-medium" : "text-muted hover:text-fg hover:bg-hover"
        }`}>
        {page.title}
      </button>
    </li>
  );
}

/** Page list of the documentation browser: the overview, then one entry per module. */
export function DocsNav({ pages, activePath, onSelect }) {
  const [filter, setFilter] = useState("");
  const query = filter.trim().toLowerCase();
  const matches = (page) => !query || page.title.toLowerCase().includes(query) || page.path.toLowerCase().includes(query);
  const overview = pages.filter((p) => p.path === "README.md" && matches(p));
  const modules = pages.filter((p) => p.path !== "README.md" && matches(p));

  return (
    <nav aria-label="Documentation pages" className="flex flex-col shrink-0 w-64 min-h-0 border-r border-border">
      {pages.length > 8 && (
        <div className="p-3 pb-1">
          <div className="relative">
            <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-subtle pointer-events-none" aria-hidden="true" />
            <input type="search" value={filter} onChange={(e) => setFilter(e.target.value)}
              aria-label="Filter pages" placeholder="Filter pages" className={`${INPUT_CLASS} pl-8`} />
          </div>
        </div>
      )}
      <div className="flex-1 min-h-0 overflow-y-auto p-2">
        <ul className="space-y-px">
          {overview.map((page) => <PageLink key={page.path} page={page} active={page.path === activePath} onSelect={onSelect} />)}
        </ul>
        {modules.length > 0 && (
          <>
            <h3 className="mt-3 mb-1 px-2.5 text-xs font-medium text-subtle">Modules · {modules.length}</h3>
            <ul className="space-y-px">
              {modules.map((page) => <PageLink key={page.path} page={page} active={page.path === activePath} onSelect={onSelect} />)}
            </ul>
          </>
        )}
        {query && overview.length + modules.length === 0 && (
          <p className="px-2.5 py-1.5 text-[13px] text-subtle">No page matches “{filter.trim()}”.</p>
        )}
      </div>
    </nav>
  );
}
