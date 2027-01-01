import { Modal } from "../ui/Modal";
import { Button } from "../ui/Button";
import { CopyButton } from "../ui/CopyButton";
import { INPUT_CLASS } from "../ui/Field";

export function ShareModal({ shareKey, onClose }) {
  return (
    <Modal title="Share project" onClose={onClose}
      footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
      <p className="mb-3 text-[13px] leading-relaxed text-muted">
        Send this key to a teammate. They enter it under “Join shared project” in the sidebar.
      </p>
      <div className="flex items-center gap-1.5">
        <input type="text" readOnly value={shareKey} aria-label="Share key" data-autofocus
          onFocus={(e) => e.target.select()} className={`${INPUT_CLASS} font-mono`} />
        <CopyButton text={shareKey} label="Copy share key" boxed />
      </div>
    </Modal>
  );
}
