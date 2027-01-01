const TONES = {
  neutral: "bg-raised text-muted",
  info: "bg-accent-soft text-accent-text",
  success: "bg-ok-soft text-ok",
  warning: "bg-warn-soft text-warn",
  error: "bg-danger-soft text-danger",
};

export function StatusPill({ tone = "neutral", icon: Icon, spin = false, children }) {
  return (
    <span className={`inline-flex items-center gap-1 h-5 px-2 rounded-full text-xs font-medium whitespace-nowrap ${TONES[tone] || TONES.neutral}`}>
      {Icon && <Icon size={11} className={spin ? "animate-spin" : ""} aria-hidden="true" />}
      {children}
    </span>
  );
}
