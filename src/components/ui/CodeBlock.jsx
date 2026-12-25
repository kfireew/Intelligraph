import { CopyButton } from "./CopyButton";

/**
 * Monospace snippet with a copy button.
 * `label` shows a header row (file name, language); `wrap` breaks long lines instead of scrolling.
 */
export function CodeBlock({ code, label, wrap = false, className = "" }) {
  return (
    <div className={`overflow-hidden rounded-md border border-border bg-code ${className}`}>
      {label && (
        <div className="flex items-center justify-between h-8 pl-3 pr-0.5 border-b border-border">
          <span className="font-mono text-xs text-muted">{label}</span>
          <CopyButton text={code} label={`Copy ${label}`} />
        </div>
      )}
      <div className="relative">
        <pre tabIndex={0}
          className={`p-3 font-mono text-[12.5px] leading-[1.6] text-fg ${label ? "" : "pr-10"} ${
            wrap ? "whitespace-pre-wrap break-all" : "overflow-x-auto whitespace-pre"
          }`}>
          <code>{code}</code>
        </pre>
        {!label && <CopyButton text={code} className="absolute top-1 right-1" />}
      </div>
    </div>
  );
}
