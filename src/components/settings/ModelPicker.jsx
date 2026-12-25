import { useEffect, useRef, useState } from "react";
import { Check, Search } from "lucide-react";
import { INPUT_CLASS } from "../ui/Field";

/** Searchable list of the models the endpoint reports. */
export function ModelPicker({ id, models, model, onSelect }) {
  const [search, setSearch] = useState("");
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);
  const listId = `${id}-list`;

  useEffect(() => {
    const closeOnOutsideClick = (e) => {
      if (rootRef.current && !rootRef.current.contains(e.target)) setOpen(false);
    };
    document.addEventListener("mousedown", closeOnOutsideClick);
    return () => document.removeEventListener("mousedown", closeOnOutsideClick);
  }, []);

  const query = search.toLowerCase();
  const filtered = models
    .filter((m) => !query || m.id.toLowerCase().includes(query) || (m.name || "").toLowerCase().includes(query))
    .slice(0, 50);
  const selected = models.find((m) => m.id === model);

  const choose = (modelId) => {
    onSelect(modelId);
    setSearch("");
    setOpen(false);
  };

  return (
    <div ref={rootRef} className="relative"
      onKeyDown={(e) => { if (e.key === "Escape" && open) { e.stopPropagation(); setOpen(false); } }}>
      <Search size={14} className="absolute left-2.5 top-[9px] text-subtle pointer-events-none" aria-hidden="true" />
      <input id={id} type="text" role="combobox" aria-expanded={open} aria-controls={listId} aria-autocomplete="list"
        value={open ? search : selected?.name || model}
        onChange={(e) => { setSearch(e.target.value); setOpen(true); }}
        onFocus={() => { setSearch(""); setOpen(true); }}
        placeholder="Search models…" autoComplete="off" spellCheck={false}
        className={`${INPUT_CLASS} pl-8 font-mono`} />
      {open && filtered.length > 0 && (
        <ul id={listId} role="listbox" aria-label="Models"
          className="absolute z-20 left-0 right-0 mt-1 p-1 max-h-56 overflow-y-auto rounded-md border border-border-strong bg-panel shadow-pop">
          {filtered.map((m) => (
            <li key={m.id} role="option" aria-selected={m.id === model}>
              <button type="button" onClick={() => choose(m.id)}
                className={`flex items-center justify-between gap-2 w-full px-2 py-1.5 rounded text-left transition-colors hover:bg-hover ${m.id === model ? "bg-hover" : ""}`}>
                <span className="min-w-0">
                  <span className="block truncate text-[13px] text-fg">{m.name || m.id}</span>
                  {m.name && m.name !== m.id && <span className="block truncate font-mono text-[11px] text-subtle">{m.id}</span>}
                </span>
                {m.id === model && <Check size={14} className="shrink-0 text-ok" aria-hidden="true" />}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
