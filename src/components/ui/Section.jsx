/** A titled block on a settings/setup page. Sections are separated by a rule, not boxed. */
export function Section({ title, description, children }) {
  return (
    <section className="py-7 border-t border-border">
      <h2 className="text-[15px] font-semibold text-fg">{title}</h2>
      {description && <p className="mt-1.5 max-w-[68ch] text-[13px] leading-relaxed text-muted">{description}</p>}
      {children && <div className="mt-4">{children}</div>}
    </section>
  );
}

export function PageHeader({ title, children }) {
  return (
    <header className="mb-7">
      <h1 className="text-xl font-semibold tracking-tight text-fg">{title}</h1>
      {children && <p className="mt-1.5 max-w-[68ch] text-[13px] leading-relaxed text-muted">{children}</p>}
    </header>
  );
}

export function InlineCode({ children }) {
  return <code className="px-1 py-0.5 rounded bg-raised font-mono text-[0.92em] text-fg">{children}</code>;
}
