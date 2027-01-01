import { useState } from "react";
import { Modal } from "../ui/Modal";
import { Button } from "../ui/Button";
import { Notice } from "../ui/Notice";

export function DeleteProjectModal({ project, onConfirm, onClose }) {
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");

  const handleDelete = async () => {
    setDeleting(true);
    setError("");
    try {
      await onConfirm(project.id);
      onClose();
    } catch (err) {
      setError(err.message || "Could not delete the project");
      setDeleting(false);
    }
  };

  return (
    <Modal title="Delete project" onClose={onClose} width={420}
      footer={<>
        <Button variant="ghost" onClick={onClose} data-autofocus>Cancel</Button>
        <Button variant="danger" onClick={handleDelete} loading={deleting}>Delete project</Button>
      </>}>
      <p className="text-[13px] leading-relaxed text-muted">
        Delete <strong className="font-semibold text-fg">{project.name}</strong> from this pod? Its index, graph and
        conversations are removed. The remote repository is not affected.
      </p>
      {error && <Notice tone="error" className="mt-3">{error}</Notice>}
    </Modal>
  );
}
