import { useState } from "react";
import { Modal } from "../ui/Modal";
import { Button } from "../ui/Button";
import { Field, TextInput } from "../ui/Field";
import { Notice } from "../ui/Notice";

export function JoinModal({ onJoin, onClose }) {
  const [shareKey, setShareKey] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!shareKey.trim() || loading) return;
    setLoading(true);
    setError("");
    try {
      await onJoin(shareKey.trim(), token.trim() || undefined);
      onClose();
    } catch (err) {
      setError(err.message || "Join failed");
      setLoading(false);
    }
  };

  return (
    <Modal title="Join shared project" onClose={onClose}
      footer={<>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" type="submit" form="join-form" disabled={!shareKey.trim()} loading={loading}>Join</Button>
      </>}>
      <form id="join-form" onSubmit={handleSubmit} className="space-y-4">
        <Field label="Share key" hint="A teammate gets this key from the Share button of their project.">
          {(id) => <TextInput id={id} data-autofocus mono value={shareKey} onChange={(e) => setShareKey(e.target.value)}
            placeholder="2-aB3xK9mZ" autoComplete="off" spellCheck={false} />}
        </Field>
        <Field label="Bitbucket token" optional hint="Only needed when the repository is private.">
          {(id) => <TextInput id={id} type="password" mono value={token} onChange={(e) => setToken(e.target.value)}
            placeholder="BBDC-…" autoComplete="off" />}
        </Field>
        {error && <Notice tone="error">{error}</Notice>}
      </form>
    </Modal>
  );
}
