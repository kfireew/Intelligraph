import { useId } from "react";

export const INPUT_CLASS = [
  "w-full h-8 px-2.5 rounded-md border border-border-strong bg-bg text-[13px] text-fg",
  "placeholder:text-subtle transition-colors hover:border-subtle",
  "focus:border-accent-text focus:outline-none focus-visible:outline-none focus:ring-2 focus:ring-accent-soft",
  "disabled:opacity-50",
].join(" ");

/** Label + control + optional hint. Pass a render function to receive the generated id. */
export function Field({ label, optional = false, hint, children }) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="block mb-1.5 text-xs font-medium text-muted">
        {label}
        {optional && <span className="ml-1.5 font-normal text-subtle">optional</span>}
      </label>
      {children(id)}
      {hint && <p className="mt-1.5 text-xs leading-relaxed text-subtle">{hint}</p>}
    </div>
  );
}

export function TextInput({ mono = false, className = "", ...rest }) {
  return <input type="text" className={`${INPUT_CLASS} ${mono ? "font-mono" : ""} ${className}`} {...rest} />;
}
