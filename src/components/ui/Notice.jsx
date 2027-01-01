import { AlertCircle, AlertTriangle, CheckCircle2, Info } from "lucide-react";

const TONES = {
  info: { icon: Info, className: "border-border bg-panel text-muted" },
  success: { icon: CheckCircle2, className: "border-ok/30 bg-ok-soft text-ok" },
  warning: { icon: AlertTriangle, className: "border-warn/30 bg-warn-soft text-warn" },
  error: { icon: AlertCircle, className: "border-danger/30 bg-danger-soft text-danger" },
};

/** Inline message. Errors are announced to screen readers. */
export function Notice({ tone = "info", children, action, className = "" }) {
  const { icon: Icon, className: toneClass } = TONES[tone] || TONES.info;
  return (
    <div role={tone === "error" ? "alert" : "status"}
      className={`flex items-start gap-2 px-3 py-2 rounded-md border text-[13px] leading-relaxed ${toneClass} ${className}`}>
      <Icon size={14} className="shrink-0 mt-[3px]" aria-hidden="true" />
      <div className="flex-1 min-w-0">{children}</div>
      {action}
    </div>
  );
}
