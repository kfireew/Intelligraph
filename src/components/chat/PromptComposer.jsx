import { useCallback, useRef, useState } from "react";
import { ArrowUp, Boxes, CornerDownLeft, FlaskConical, Zap } from "lucide-react";
import { Button } from "../ui/Button";

const QUICK_PROMPTS = [
  { label: "Architecture", icon: Boxes, prompt: "Architecture overview" },
  { label: "Callers", icon: ArrowUp, prompt: "Who calls the auth module?" },
  { label: "Impact", icon: Zap, prompt: "Impact if I change the API layer?" },
  { label: "Tests", icon: FlaskConical, prompt: "Show test coverage" },
];

const MIN_HEIGHT = 44;
const MAX_HEIGHT = 200;

export function PromptComposer({ disabled, status, model, onSend }) {
  const [prompt, setPrompt] = useState("");
  const textareaRef = useRef(null);

  const working = status === "answering" || status === "classifying";
  const canSend = prompt.trim() && !disabled;

  const handleSend = useCallback(() => {
    if (!canSend) return;
    onSend(prompt.trim());
    setPrompt("");
    if (textareaRef.current) textareaRef.current.style.height = `${MIN_HEIGHT}px`;
  }, [canSend, prompt, onSend]);

  const handleKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const autoGrow = (e) => {
    e.target.style.height = `${MIN_HEIGHT}px`;
    e.target.style.height = `${Math.min(e.target.scrollHeight, MAX_HEIGHT)}px`;
  };

  return (
    <div>
      <div className="flex flex-wrap gap-1.5 mb-2" aria-label="Quick prompts">
        {QUICK_PROMPTS.map((quick) => (
          <button key={quick.label} type="button" disabled={disabled} onClick={() => onSend(quick.prompt)}
            title={quick.prompt}
            className="inline-flex items-center gap-1.5 h-6 px-2 rounded-full border border-border text-xs text-muted transition-colors hover:text-fg hover:bg-hover disabled:opacity-50 disabled:hover:bg-transparent disabled:hover:text-muted disabled:cursor-not-allowed">
            <quick.icon size={12} aria-hidden="true" />
            {quick.label}
          </button>
        ))}
      </div>
      <div className="rounded-lg border border-border-strong bg-panel transition-colors focus-within:border-accent-text focus-within:ring-2 focus-within:ring-accent-soft">
        <label htmlFor="chat-prompt" className="sr-only">Ask about this project</label>
        <textarea id="chat-prompt" ref={textareaRef} rows={1} value={prompt} disabled={disabled}
          onChange={(e) => setPrompt(e.target.value)} onInput={autoGrow} onKeyDown={handleKeyDown}
          placeholder="Ask about this project…"
          style={{ minHeight: MIN_HEIGHT, maxHeight: MAX_HEIGHT }}
          className="block w-full px-3.5 pt-3 pb-1 resize-none bg-transparent text-sm leading-relaxed text-fg placeholder:text-subtle focus-visible:outline-none disabled:cursor-not-allowed" />
        <div className="flex items-center justify-between gap-3 pl-3.5 pr-2 pb-2">
          <span className="min-w-0 truncate font-mono text-[11px] text-subtle" title="Model that answers (change it in Settings)">
            {model || "No model selected"}
          </span>
          <div className="flex items-center gap-3 shrink-0">
            <span className="hidden lg:inline-flex items-center gap-1 text-[11px] text-subtle">
              <CornerDownLeft size={11} aria-hidden="true" /> to send · Shift + <CornerDownLeft size={11} aria-hidden="true" /> for a new line
            </span>
            <Button variant="primary" size="sm" disabled={!canSend} loading={working} onClick={handleSend}>
              {working ? "Working" : "Send"}
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
