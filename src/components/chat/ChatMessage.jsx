import { memo, useId, useState } from "react";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { Markdown } from "../Markdown";
import { CopyButton } from "../ui/CopyButton";
import { IntentBadge } from "./IntentBadge";
import { SourcesPanel, SourcesToggle } from "./MessageSources";
import { ResultGrid } from "./ResultGrid";
import { formatClock, formatCount } from "../../utils/format";

// Some models return UTF-8 punctuation decoded as Latin-1; put the plain characters back.
function repairPunctuation(text) {
  return text
    .replace(/\u00e2\u0080\u0094/g, "--")
    .replace(/\u00e2\u0080\u0099/g, "'")
    .replace(/\u00e2\u0080\u009c/g, "\"")
    .replace(/\u00e2\u0080\u009d/g, "\"");
}

function FeedbackButtons({ onFeedback }) {
  const [given, setGiven] = useState(null);
  const rate = (value, rating) => {
    if (given === value) return;
    setGiven(value);
    onFeedback(rating);
  };
  const base = "inline-flex h-7 w-7 items-center justify-center rounded-md transition-colors";
  return (
    <>
      <button type="button" aria-label="Good answer" title="Good answer" aria-pressed={given === "up"}
        onClick={() => rate("up", 1)}
        className={`${base} ${given === "up" ? "text-ok bg-ok-soft" : "text-muted hover:text-fg hover:bg-hover"}`}>
        <ThumbsUp size={14} aria-hidden="true" />
      </button>
      <button type="button" aria-label="Bad answer" title="Bad answer" aria-pressed={given === "down"}
        onClick={() => rate("down", -1)}
        className={`${base} ${given === "down" ? "text-danger bg-danger-soft" : "text-muted hover:text-fg hover:bg-hover"}`}>
        <ThumbsDown size={14} aria-hidden="true" />
      </button>
    </>
  );
}

// How much context the answer cost: the reduction factor when the backend reports one, else the evidence size.
function ContextCost({ savings }) {
  if (savings?.reduction_factor > 0) {
    return (
      <span className="font-mono text-[11px] text-ok" title="Context saved compared with sending whole files">
        {savings.reduction_factor}x savings
      </span>
    );
  }
  if (savings?.context_tokens > 0) {
    return (
      <span className="font-mono text-[11px] text-subtle" title="Size of the evidence sent to the model">
        {formatCount(savings.context_tokens)} evidence tokens
      </span>
    );
  }
  return null;
}

function UserMessage({ message }) {
  return (
    <article className="flex flex-col items-end">
      <div className="max-w-[85%] px-3.5 py-2 rounded-lg border border-border bg-raised text-sm leading-relaxed text-fg whitespace-pre-wrap break-words">
        <span className="sr-only">You: </span>
        {message.content}
      </div>
      <time className="mt-1 text-[11px] text-subtle" dateTime={message.createdAt}>{formatClock(message.createdAt)}</time>
    </article>
  );
}

function AssistantMessage({ message, sendFeedback }) {
  const { content, metadata } = message;
  const answer = content ? repairPunctuation(content) : "";
  const canRate = answer && !answer.startsWith("(LLM") && sendFeedback;
  const sources = metadata?.sources;
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const sourcesId = useId();

  return (
    <article>
      <header className="flex items-center gap-2 mb-2">
        <span className="text-xs font-semibold text-fg">Intelligraph</span>
        <IntentBadge route={metadata?.route} />
        <ContextCost savings={metadata?.savings} />
        <time className="ml-auto text-[11px] text-subtle" dateTime={message.createdAt}>{formatClock(message.createdAt)}</time>
      </header>

      {answer && <Markdown>{answer}</Markdown>}
      {metadata?.result && !answer && <ResultGrid result={metadata.result} />}

      {metadata?.pathWarnings?.length > 0 && (
        <div className="mt-3 px-3 py-2 rounded-md border border-warn/30 bg-warn-soft text-xs leading-relaxed text-warn">
          Unverified references:{" "}
          {metadata.pathWarnings.map((warning, i) => (
            <code key={i} className="mx-0.5 px-1 py-0.5 rounded bg-raised font-mono text-fg">{warning}</code>
          ))}
        </div>
      )}

      <footer className="mt-2">
        <div className="flex items-center gap-1">
          <div className="flex-1 min-w-0">
            {sources && (
              <SourcesToggle sources={sources} open={sourcesOpen} controls={sourcesId}
                onToggle={() => setSourcesOpen(!sourcesOpen)} />
            )}
          </div>
          {answer && <CopyButton text={answer} label="Copy answer" />}
          {canRate && <FeedbackButtons onFeedback={sendFeedback} />}
        </div>
        {sources && sourcesOpen && <SourcesPanel id={sourcesId} sources={sources} />}
      </footer>
    </article>
  );
}

export const ChatMessage = memo(function ChatMessage({ message, sendFeedback }) {
  return message.role === "assistant"
    ? <AssistantMessage message={message} sendFeedback={sendFeedback} />
    : <UserMessage message={message} />;
});
