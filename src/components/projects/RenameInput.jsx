import { useRef, useState } from "react";

/** Inline name editor: Enter or blur saves, Esc cancels. */
export function RenameInput({ project, onSubmit, onCancel, className = "" }) {
  const [value, setValue] = useState(project.name);
  const cancelled = useRef(false);
  const submit = () => {
    if (cancelled.current) return;
    const name = value.trim();
    if (name && name !== project.name) onSubmit(name);
    else onCancel();
  };
  return (
    <input autoFocus aria-label={`Rename ${project.name}`} value={value}
      onChange={(e) => setValue(e.target.value)}
      onFocus={(e) => e.target.select()}
      onBlur={submit}
      onKeyDown={(e) => {
        if (e.key === "Enter") e.currentTarget.blur();
        if (e.key === "Escape") { cancelled.current = true; onCancel(); }
      }}
      className={`min-w-0 rounded border border-accent-text bg-bg text-fg focus-visible:outline-none ${className}`} />
  );
}
