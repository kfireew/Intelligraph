import { useEffect, useId, useState } from "react";
import { Button } from "../ui/Button";

const DEFAULT_MAX_TOKENS = 2048;
const DEFAULT_RESOLUTION = 100;

// How much code the model is shown. 100% is about 2,200 tokens of evidence (less when the context window is small).
const EVIDENCE_PRESETS = [
  { pct: 50, label: "Lean", desc: "About 1,100 tokens of evidence. Fastest; fine for “where is X” questions." },
  { pct: 100, label: "Standard", desc: "About 2,200 tokens. The default: one subject with its usages and source." },
  { pct: 200, label: "Wide", desc: "About 4,400 tokens. For questions that span several symbols or files." },
];

// The model's context window. Evidence, history and the answer limit are all sized to fit inside it.
const CONTEXT_OPTIONS = [
  { value: 0, label: "Pod default" },
  { value: 4096, label: "4k tokens" },
  { value: 8192, label: "8k tokens" },
  { value: 16384, label: "16k tokens" },
  { value: 32768, label: "32k tokens" },
  { value: 65536, label: "64k tokens or more" },
];

function load() {
  const maxTokens = parseInt(localStorage.getItem("tuning-max-tokens") || "", 10);
  const resolutionPct = parseInt(localStorage.getItem("tuning-resolution-pct") || "", 10);
  const contextTokens = parseInt(localStorage.getItem("tuning-context-tokens") || "", 10);
  return {
    contextTokens: CONTEXT_OPTIONS.some((o) => o.value === contextTokens) ? contextTokens : 0,
    maxTokens: (maxTokens && maxTokens >= 256 && maxTokens <= 8192) ? maxTokens : DEFAULT_MAX_TOKENS,
    resolutionPct: EVIDENCE_PRESETS.some((p) => p.pct === resolutionPct) ? resolutionPct : DEFAULT_RESOLUTION,
  };
}

/** Evidence budget and answer limit. The chat reads both from localStorage when a question is sent. */
export function TuningSettings() {
  const [{ maxTokens, resolutionPct, contextTokens }, setState] = useState(load);
  const sliderId = useId();
  const contextId = useId();
  const isDefault = maxTokens === DEFAULT_MAX_TOKENS && resolutionPct === DEFAULT_RESOLUTION && contextTokens === 0;

  useEffect(() => {
    localStorage.setItem("tuning-max-tokens", String(maxTokens));
    localStorage.setItem("tuning-resolution-pct", String(resolutionPct));
    if (contextTokens) localStorage.setItem("tuning-context-tokens", String(contextTokens));
    else localStorage.removeItem("tuning-context-tokens");
  }, [maxTokens, resolutionPct, contextTokens]);

  return (
    <div className="max-w-[560px] space-y-6">
      <div>
        <label htmlFor={contextId} className="block mb-1.5 text-xs font-medium text-muted">Model context window</label>
        <select id={contextId} value={contextTokens}
          onChange={(e) => setState((s) => ({ ...s, contextTokens: parseInt(e.target.value, 10) }))}
          className="block w-full h-9 px-2.5 rounded-md border border-border-strong bg-bg text-[13px] text-fg">
          {CONTEXT_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
        <p className="mt-1.5 text-xs leading-relaxed text-subtle">
          How many tokens your model accepts in one request. Chat and documentation size everything they send
          from this, so a question never overflows a small window. Pod default is 8k unless your admin set
          INTELLIGRAPH_CONTEXT.
        </p>
      </div>

      <fieldset className="border-0">
        <legend className="mb-1.5 text-xs font-medium text-muted">Evidence shown to the model</legend>
        <div className="grid grid-cols-3 gap-2">
          {EVIDENCE_PRESETS.map((preset) => {
            const checked = preset.pct === resolutionPct;
            return (
              <label key={preset.pct}
                className={`block p-3 rounded-md border cursor-pointer transition-colors has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent-text ${
                  checked ? "border-accent-text bg-accent-soft" : "border-border-strong hover:bg-hover"
                }`}>
                <input type="radio" name="evidence" value={preset.pct} checked={checked} className="sr-only"
                  onChange={() => setState((s) => ({ ...s, resolutionPct: preset.pct }))} />
                <span className="block text-[13px] font-medium text-fg">{preset.label}</span>
                <span className="block mt-1 text-xs leading-relaxed text-muted">{preset.desc}</span>
              </label>
            );
          })}
        </div>
      </fieldset>

      <div>
        <div className="flex items-baseline justify-between mb-1.5">
          <label htmlFor={sliderId} className="text-xs font-medium text-muted">Answer limit</label>
          <output htmlFor={sliderId} className="font-mono text-xs text-fg">{maxTokens} tokens</output>
        </div>
        <input id={sliderId} type="range" min={512} max={8192} step={256} value={maxTokens}
          onChange={(e) => setState((s) => ({ ...s, maxTokens: parseInt(e.target.value, 10) }))}
          className="block w-full" />
        <p className="mt-1.5 text-xs leading-relaxed text-subtle">
          Includes any thinking the model does before it answers. Answers themselves are kept short by the prompt;
          raise this only if answers come back cut off or empty.
        </p>
      </div>

      <Button disabled={isDefault}
        onClick={() => setState({ maxTokens: DEFAULT_MAX_TOKENS, resolutionPct: DEFAULT_RESOLUTION, contextTokens: 0 })}>
        Reset to defaults
      </Button>
    </div>
  );
}
