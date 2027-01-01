import { useEffect, useRef, useState } from "react";
import { MessageSquare, PanelLeftClose, PanelLeftOpen, Plug, Settings } from "lucide-react";
import { ChatMessage } from "./ChatMessage";
import { ConversationList } from "./ConversationList";
import { GraphWalk } from "./GraphWalk";
import { ProgressSteps } from "./ProgressSteps";
import { PromptComposer } from "./PromptComposer";
import { Button, IconButton } from "../ui/Button";
import { EmptyState } from "../ui/EmptyState";
import { Notice } from "../ui/Notice";
import { StatusPill } from "../ui/StatusPill";
import { isBusy } from "../projects/projectStatus";

const STATUS_PILL = {
  classifying: { text: "Classifying", tone: "info" },
  thinking: { text: "Thinking", tone: "info" },
  answering: { text: "Answering", tone: "info" },
  error: { text: "Error", tone: "error" },
};

function emptyStateText(project) {
  if (project.status === "ready") {
    return "The code is indexed. Ask about architecture, callers, the impact of a change, or test coverage.";
  }
  if (isBusy(project.status)) {
    return `The project is still ${project.status}. Answers get better once the index is ready.`;
  }
  return "Ask about architecture, callers, the impact of a change, or test coverage.";
}

export function ChatPanel({
  activeProject, messages, conversations, activeConvId, status, streamingContent, progressSteps, trace,
  onSend, newConversation, deleteConversation, switchConversation, sendFeedback,
  llmConfigured, model, onOpenSettings,
}) {
  const bottomRef = useRef(null);
  const stageRef = useRef(null);      // the space the progress display keeps open for the graph walk
  const [listOpen, setListOpen] = useState(() => window.innerWidth >= 1100);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages, streamingContent, progressSteps]);

  const pill = STATUS_PILL[status];
  const activeConv = conversations.find((c) => c.id === activeConvId);
  const working = status === "answering" && (progressSteps?.length > 0 || streamingContent);

  return (
    <div className="flex flex-1 min-w-0 min-h-0">
      {listOpen && (
        <ConversationList conversations={conversations} activeId={activeConvId}
          onSelect={switchConversation} onNew={newConversation} onDelete={deleteConversation} />
      )}

      <section className="flex flex-col flex-1 min-w-0 min-h-0" aria-label="Conversation">
        <div className="flex items-center gap-2 shrink-0 h-10 pl-3 pr-6 border-b border-border">
          <IconButton icon={listOpen ? PanelLeftClose : PanelLeftOpen}
            label={listOpen ? "Hide conversations" : "Show conversations"}
            aria-expanded={listOpen} onClick={() => setListOpen((open) => !open)} />
          <h2 className="flex-1 min-w-0 truncate text-[13px] font-medium text-muted">
            {activeConv?.title || "New chat"}
          </h2>
          {pill && <StatusPill tone={pill.tone}>{pill.text}</StatusPill>}
        </div>

        <div className="relative flex flex-col flex-1 min-h-0">
        <GraphWalk active={status === "answering"} trace={trace} stageRef={stageRef} />
        <div className="relative flex flex-col flex-1 min-h-0 overflow-y-auto" tabIndex={-1}>
          {messages.length === 0 ? (
            llmConfigured ? (
              <EmptyState icon={MessageSquare} title={`Ask about ${activeProject.name}`}>
                {emptyStateText(activeProject)}
              </EmptyState>
            ) : (
              <EmptyState icon={Plug} title="Connect a model"
                actions={<Button variant="primary" icon={Settings} onClick={onOpenSettings}>Open settings</Button>}>
                Enter the URL and token of your LLM endpoint to start asking questions about this code.
              </EmptyState>
            )
          ) : (
            <div className="w-full max-w-[840px] mx-auto px-6 py-6 space-y-7">
              {messages.map((message) => (
                <ChatMessage key={message.id} message={message} sendFeedback={sendFeedback} />
              ))}
              {working && <ProgressSteps steps={progressSteps || []} streamingContent={streamingContent} stageRef={stageRef} />}
              <div ref={bottomRef} />
            </div>
          )}
        </div>
        </div>

        <div className="shrink-0 w-full max-w-[840px] mx-auto px-6 pb-5 pt-2">
          {!llmConfigured && messages.length > 0 && (
            <Notice className="mb-3"
              action={<Button size="sm" onClick={onOpenSettings}>Open settings</Button>}>
              Connect a model to ask more questions.
            </Notice>
          )}
          <PromptComposer disabled={status === "answering" || status === "classifying" || !llmConfigured}
            status={status} model={model} onSend={onSend} />
        </div>
      </section>
    </div>
  );
}
