/** Centred placeholder for a panel with nothing to show (or still loading, or failed). */
export function EmptyState({ icon: Icon, title, children, actions, spin = false }) {
  return (
    <div className="flex flex-1 items-center justify-center min-h-0 p-8">
      <div className="max-w-sm text-center">
        {Icon && (
          <div className="inline-flex items-center justify-center w-10 h-10 mb-4 rounded-lg border border-border bg-panel text-muted">
            <Icon size={18} className={spin ? "animate-spin" : ""} aria-hidden="true" />
          </div>
        )}
        <h2 className="text-[15px] font-semibold text-fg">{title}</h2>
        {children && <p className="mt-1.5 text-[13px] leading-relaxed text-muted">{children}</p>}
        {actions && <div className="flex flex-wrap items-center justify-center gap-2 mt-4">{actions}</div>}
      </div>
    </div>
  );
}
