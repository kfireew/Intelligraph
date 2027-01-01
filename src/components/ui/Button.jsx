import { Loader2 } from "lucide-react";

const BASE =
  "inline-flex items-center justify-center gap-1.5 rounded-md font-medium whitespace-nowrap select-none " +
  "transition-colors disabled:opacity-50 disabled:cursor-not-allowed";

const VARIANTS = {
  primary: "bg-accent text-on-accent hover:bg-accent-hover disabled:hover:bg-accent",
  secondary: "border border-border-strong bg-panel text-fg hover:bg-hover disabled:hover:bg-panel",
  ghost: "text-muted hover:text-fg hover:bg-hover disabled:hover:bg-transparent",
  danger: "border border-border-strong bg-panel text-danger hover:bg-danger-soft disabled:hover:bg-panel",
};

const SIZES = {
  sm: "h-7 px-2.5 text-xs",
  md: "h-8 px-3 text-[13px]",
};

export function Button({
  variant = "secondary", size = "md", icon: Icon, loading = false,
  className = "", children, type = "button", onClick, ...rest
}) {
  // While loading the button stays focusable (so keyboard focus is not lost) but ignores activation.
  return (
    <button type={type} aria-disabled={loading || undefined} aria-busy={loading || undefined}
      onClick={loading ? (e) => e.preventDefault() : onClick}
      className={`${BASE} ${VARIANTS[variant]} ${SIZES[size]} ${loading ? "opacity-70 cursor-progress" : ""} ${className}`} {...rest}>
      {loading ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : Icon && <Icon size={14} aria-hidden="true" />}
      {children}
    </button>
  );
}

/** Square icon-only button. `label` is required: it is the accessible name and the tooltip. */
export function IconButton({ icon: Icon, label, size = 28, iconSize = 15, tone = "default", className = "", ...rest }) {
  const hover = tone === "danger" ? "hover:text-danger hover:bg-danger-soft" : "hover:text-fg hover:bg-hover";
  return (
    <button type="button" aria-label={label} title={label}
      style={{ width: size, height: size }}
      className={`inline-flex shrink-0 items-center justify-center rounded-md text-muted transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${hover} ${className}`}
      {...rest}>
      <Icon size={iconSize} aria-hidden="true" />
    </button>
  );
}
