import { useRef } from "react";

export function tabId(id) { return `tab-${id}`; }
export function panelId(id) { return `panel-${id}`; }

/** Underlined tabs. Left/Right/Home/End move between them, as the ARIA tabs pattern expects. */
export function TabBar({ tabs, active, onChange, label }) {
  const refs = useRef({});

  const handleKeyDown = (e) => {
    const index = tabs.findIndex((t) => t.id === active);
    let next = null;
    if (e.key === "ArrowRight") next = tabs[(index + 1) % tabs.length];
    else if (e.key === "ArrowLeft") next = tabs[(index - 1 + tabs.length) % tabs.length];
    else if (e.key === "Home") next = tabs[0];
    else if (e.key === "End") next = tabs[tabs.length - 1];
    if (!next) return;
    e.preventDefault();
    onChange(next.id);
    refs.current[next.id]?.focus();
  };

  return (
    <div role="tablist" aria-label={label} onKeyDown={handleKeyDown}
      className="flex items-end gap-5 shrink-0 h-9 px-6 border-b border-border">
      {tabs.map((t) => {
        const selected = t.id === active;
        return (
          <button key={t.id} ref={(el) => { refs.current[t.id] = el; }}
            type="button" role="tab" id={tabId(t.id)}
            aria-selected={selected} aria-controls={panelId(t.id)}
            tabIndex={selected ? 0 : -1}
            onClick={() => onChange(t.id)}
            className={`relative flex items-center gap-1.5 h-9 -mb-px border-b-2 text-[13px] rounded-t-sm transition-colors ${
              selected
                ? "border-accent-text text-fg font-medium"
                : "border-transparent text-muted hover:text-fg"
            }`}>
            {t.label}
            {t.badge && (
              <span className="w-1.5 h-1.5 rounded-full bg-accent-text" title={t.badge}>
                <span className="sr-only">{t.badge}</span>
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}
