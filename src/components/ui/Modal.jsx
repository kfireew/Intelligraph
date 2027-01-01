import { useEffect, useId, useRef } from "react";
import { X } from "lucide-react";
import { IconButton } from "./Button";

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Dialog with a title bar. Esc and a click on the backdrop close it; Tab stays inside. */
export function Modal({ title, onClose, children, footer, width = 460 }) {
  const titleId = useId();
  const dialogRef = useRef(null);

  useEffect(() => {
    const previous = document.activeElement;
    const dialog = dialogRef.current;
    if (!dialog.contains(document.activeElement)) {
      (dialog.querySelector("[data-autofocus]") || dialog.querySelector(FOCUSABLE))?.focus();
    }
    return () => { if (previous instanceof HTMLElement) previous.focus(); };
  }, []);

  const handleKeyDown = (e) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      onClose();
      return;
    }
    if (e.key !== "Tab") return;
    const items = [...dialogRef.current.querySelectorAll(FOCUSABLE)];
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-6 bg-overlay"
      onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby={titleId}
        onKeyDown={handleKeyDown}
        style={{ maxWidth: width }}
        className="flex flex-col w-full max-h-full rounded-lg border border-border-strong bg-panel shadow-pop">
        <div className="flex items-center justify-between gap-3 pl-5 pr-3 h-12 border-b border-border">
          <h2 id={titleId} className="text-sm font-semibold text-fg">{title}</h2>
          <IconButton icon={X} label="Close" onClick={onClose} />
        </div>
        <div className="p-5 overflow-y-auto">{children}</div>
        {footer && <div className="flex items-center justify-end gap-2 px-5 py-3 border-t border-border">{footer}</div>}
      </div>
    </div>
  );
}
