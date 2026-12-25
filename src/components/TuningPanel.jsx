import { useState, useEffect } from "react";
import { SlidersHorizontal, Info } from "lucide-react";

const DEFAULT_MAX_TOKENS = 2048;
const DEFAULT_RESOLUTION = 100;

// How much code the model is shown. 100% is about 2,200 tokens of evidence.
const EVIDENCE_PRESETS = [
  { pct: 50, label: "Lean", desc: "About 1,100 tokens of evidence. Fastest; fine for “where is X” questions." },
  { pct: 100, label: "Standard", desc: "About 2,200 tokens. The default: one subject with its usages and source." },
  { pct: 200, label: "Wide", desc: "About 4,400 tokens. For questions that span several symbols or files." },
];

function load() {
  const maxTokens = parseInt(localStorage.getItem("tuning-max-tokens") || "", 10);
  const resolutionPct = parseInt(localStorage.getItem("tuning-resolution-pct") || "", 10);
  return {
    maxTokens: (maxTokens && maxTokens >= 256 && maxTokens <= 8192) ? maxTokens : DEFAULT_MAX_TOKENS,
    resolutionPct: EVIDENCE_PRESETS.some((p) => p.pct === resolutionPct) ? resolutionPct : DEFAULT_RESOLUTION,
  };
}

export function TuningPanel() {
  const [state, setState] = useState(load);
  const { maxTokens, resolutionPct } = state;

  useEffect(() => {
    localStorage.setItem("tuning-max-tokens", String(maxTokens));
    localStorage.setItem("tuning-resolution-pct", String(resolutionPct));
  }, [maxTokens, resolutionPct]);

  const preset = EVIDENCE_PRESETS.find((p) => p.pct === resolutionPct) || EVIDENCE_PRESETS[1];

  return (
    <div className="flex flex-col flex-1 min-h-0 p-6 overflow-y-auto space-y-6">
      <div className="flex items-center gap-2">
        <SlidersHorizontal size={18} className="text-accent-light" />
        <h2 className="text-lg font-bold gradient-text">Tuning</h2>
      </div>

      <div className="glass rounded-xl p-4 space-y-3">
        <h3 className="text-sm font-bold text-text m-0">Evidence shown to the model</h3>
        <div className="flex gap-2">
          {EVIDENCE_PRESETS.map((p) => (
            <button key={p.pct} onClick={() => setState((s) => ({ ...s, resolutionPct: p.pct }))}
              className={`flex-1 px-3 py-2 rounded-lg text-xs font-bold transition-colors ${
                p.pct === resolutionPct ? "bg-accent/20 text-accent-light border border-accent/40" : "bg-white/5 text-muted border border-transparent hover:bg-white/10"
              }`}>
              {p.label}
            </button>
          ))}
        </div>
        <p className="text-xs text-text-secondary m-0 leading-relaxed">{preset.desc}</p>
      </div>

      <div className="glass rounded-xl p-4 space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-bold text-text m-0">Answer limit</h3>
          <span className="text-xs font-mono text-accent-light">{maxTokens} tokens</span>
        </div>
        <input type="range" min={512} max={8192} step={256} value={maxTokens}
          onChange={(e) => setState((s) => ({ ...s, maxTokens: parseInt(e.target.value, 10) }))}
          className="w-full" />
        <p className="text-xs text-text-secondary m-0 leading-relaxed flex gap-1.5">
          <Info size={13} className="shrink-0 mt-0.5 text-muted" />
          <span>Includes any thinking the model does before it answers. Answers themselves are kept short by the
          prompt; raise this only if answers come back cut off or empty.</span>
        </p>
      </div>

      <button onClick={() => setState({ maxTokens: DEFAULT_MAX_TOKENS, resolutionPct: DEFAULT_RESOLUTION })}
        className="self-start px-3 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 text-muted text-[11px] font-medium transition-colors">
        Reset to defaults
      </button>
    </div>
  );
}

export function useTuning() {
  const [state] = useState(load);
  return state;
}
