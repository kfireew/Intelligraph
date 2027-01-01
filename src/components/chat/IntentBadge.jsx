import { ArrowDown, ArrowUp, Boxes, FlaskConical, HelpCircle, Lightbulb, Search, Zap } from "lucide-react";

const ICONS = {
  architecture: Boxes,
  search: Search,
  callers: ArrowUp,
  callees: ArrowDown,
  impact: Zap,
  how_works: Lightbulb,
  what_is: HelpCircle,
  coverage: FlaskConical,
};

/** How the question was classified (the `intent` the backend returns with an answer). */
export function IntentBadge({ route }) {
  if (!route) return null;
  const category = route.category || "search";
  const Icon = ICONS[category] || Search;
  return (
    <span title="How the question was understood"
      className="inline-flex items-center gap-1 h-5 px-1.5 rounded border border-border bg-panel font-mono text-[11px] text-muted whitespace-nowrap">
      <Icon size={11} aria-hidden="true" />
      {route.label || category}
    </span>
  );
}
