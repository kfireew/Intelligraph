const SECTIONS = [
  ["Matches", (r) => r.matches || r.matched || r.node],
  ["Callers", (r) => r.callers],
  ["Callees", (r) => r.callees],
  ["Dependents", (r) => r.dependents],
  ["Coverage", (r) => r.coverage],
  ["Flows", (r) => r.flows],
  ["Communities", (r) => r.communities],
];

/** Structured graph results attached to a message that has no prose answer. */
export function ResultGrid({ result }) {
  const sections = SECTIONS.map(([title, pick]) => [title, pick(result)]).filter(([, items]) => items?.length);
  if (!sections.length) return null;

  return (
    <div className="space-y-4">
      {sections.map(([title, items]) => (
        <section key={title}>
          <h3 className="mb-1.5 text-xs font-medium text-muted">{title}</h3>
          <ul className="grid gap-2" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))" }}>
            {items.slice(0, 24).map((item, i) => (
              <li key={i} className="p-2.5 rounded-md border border-border bg-panel text-xs">
                <div className="font-medium text-fg truncate">{item.name || item.source_qualified || item.target_qualified || "?"}</div>
                <div className="mt-0.5 text-muted break-words">
                  {item.kind && <span className="mr-1.5">{item.kind}</span>}
                  {item.file_path && <span className="mr-1.5 font-mono">{item.file_path}{item.line ? `:${item.line}` : ""}</span>}
                  {item.criticality && <span className="text-warn">risk: {item.criticality}</span>}
                </div>
                {item.signature && <div className="mt-0.5 font-mono text-[11px] text-subtle truncate">{item.signature}</div>}
                {item.purpose && <div className="mt-0.5 text-muted">{item.purpose}</div>}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
