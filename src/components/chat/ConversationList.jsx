import { Plus, Trash2 } from "lucide-react";
import { Button, IconButton } from "../ui/Button";
import { formatRelativeTime } from "../../utils/format";

export function ConversationList({ conversations, activeId, onSelect, onNew, onDelete }) {
  return (
    <nav aria-label="Conversations" className="flex flex-col shrink-0 w-60 min-h-0 border-r border-border">
      <div className="p-3">
        <Button icon={Plus} onClick={onNew} className="w-full">New chat</Button>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto px-2 pb-3">
        {conversations.length === 0 ? (
          <p className="px-2 py-1.5 text-[13px] text-subtle">No conversations yet</p>
        ) : (
          <ul className="space-y-px">
            {conversations.map((conv) => {
              const active = conv.id === activeId;
              return (
                <li key={conv.id} className={`group relative rounded-md transition-colors ${active ? "bg-hover" : "hover:bg-hover"}`}>
                  <button type="button" onClick={() => onSelect(conv.id)} aria-current={active ? "true" : undefined}
                    className="block w-full py-1.5 pl-2.5 pr-8 rounded-md text-left">
                    <span className={`block truncate text-[13px] ${active ? "font-medium text-fg" : "text-muted group-hover:text-fg"}`}>
                      {conv.title || "New Chat"}
                    </span>
                    <span className="block text-[11px] text-subtle">{formatRelativeTime(conv.createdAt)}</span>
                  </button>
                  <IconButton icon={Trash2} label={`Delete conversation “${conv.title || "New Chat"}”`} tone="danger"
                    size={24} iconSize={13} onClick={() => onDelete(conv.id)}
                    className="absolute top-1/2 right-1.5 -translate-y-1/2 opacity-0 group-hover:opacity-100 focus-visible:opacity-100" />
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </nav>
  );
}
