import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";
import { copyText } from "../../utils/clipboard";

/** `boxed` gives it the height and border of a text input, for use right next to one. */
export function CopyButton({ text, label = "Copy", boxed = false, className = "" }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef(null);

  useEffect(() => () => clearTimeout(timer.current), []);

  const handleCopy = async () => {
    if (!(await copyText(text))) return;
    setCopied(true);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), 2000);
  };

  return (
    <button type="button" onClick={handleCopy}
      aria-label={copied ? "Copied" : label} title={copied ? "Copied" : label}
      className={`inline-flex shrink-0 items-center justify-center rounded-md text-muted transition-colors hover:text-fg hover:bg-hover ${
        boxed ? "h-8 w-8 border border-border-strong" : "h-7 w-7"
      } ${className}`}>
      {copied ? <Check size={14} className="text-ok" aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
      <span className="sr-only" aria-live="polite">{copied ? "Copied to clipboard" : ""}</span>
    </button>
  );
}
