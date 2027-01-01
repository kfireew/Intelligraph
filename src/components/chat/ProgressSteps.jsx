import { Check, Loader2 } from "lucide-react";

/** Live progress while the backend retrieves evidence and waits for the model. Below the steps
 * it keeps a space open - the stage - where the chat's background draws the graph being walked. */
export function ProgressSteps({ steps, streamingContent, stageRef }) {
  return (
    <div role="status" aria-live="polite">
      <div className="mb-2 text-xs font-semibold text-fg">Intelligraph</div>
      {steps.length === 0 && !streamingContent && (
        <div className="flex items-center gap-2 text-[13px] text-muted">
          <Loader2 size={13} className="animate-spin" aria-hidden="true" />
          Working…
        </div>
      )}
      <ol className="space-y-1">
        {steps.map((step, i) => {
          const current = i === steps.length - 1 && !streamingContent;
          return (
            <li key={i} className={`flex items-center gap-2 font-mono text-xs ${current ? "text-fg" : "text-subtle"}`}>
              {current
                ? <Loader2 size={12} className="shrink-0 animate-spin text-accent-text" aria-hidden="true" />
                : <Check size={12} className="shrink-0 text-ok" aria-hidden="true" />}
              {step.message}
            </li>
          );
        })}
      </ol>
      {streamingContent && (
        <p className="mt-2 text-sm leading-relaxed text-muted">{streamingContent.slice(-300)}</p>
      )}
      {stageRef && <div ref={stageRef} aria-hidden="true" className="h-[46vh] min-h-[300px]" />}
    </div>
  );
}
