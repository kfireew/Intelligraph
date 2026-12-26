import { useState } from "react";
import { Modal } from "../ui/Modal";
import { Button } from "../ui/Button";
import { Field, TextInput } from "../ui/Field";
import { Notice } from "../ui/Notice";

export function CloneModal({ onClone, onClose, loading, auth }) {
  const [gitUrl, setGitUrl] = useState("");
  const [name, setName] = useState("");
  const [branch, setBranch] = useState("");
  const [accessToken, setAccessToken] = useState("");
  const [error, setError] = useState("");

  const needLogin = auth && auth.ssoConfigured && !auth.authenticated;
  const canClone = gitUrl.trim() && !loading;

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!canClone) return;
    setError("");
    try {
      const payload = { gitUrl: gitUrl.trim(), name: name.trim() || undefined, branch: branch.trim() || undefined };
      if (accessToken.trim()) {
        payload.accessToken = accessToken.trim();
        payload.authMode = "bitbucket_datacenter_bearer";
      }
      await onClone(payload);
    } catch (err) {
      setError(err.message || "Clone failed");
    } finally {
      setAccessToken("");
    }
  };

  if (needLogin) {
    return (
      <Modal title="New project" onClose={onClose}
        footer={<>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={auth.login} data-autofocus>Log in with SSO</Button>
        </>}>
        <p className="text-[13px] leading-relaxed text-muted">SSO login is required to clone repositories.</p>
      </Modal>
    );
  }

  return (
    <Modal title="New project" onClose={onClose}
      footer={<>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" type="submit" form="clone-form" disabled={!gitUrl.trim()} loading={loading}>
          {loading ? "Cloning" : "Clone repository"}
        </Button>
      </>}>
      <form id="clone-form" onSubmit={handleSubmit} className="space-y-4">
        <Field label="Git URL"
          hint="GitHub or Bitbucket, e.g. https://bitbucket.example.com/scm/PROJECT/repo.git">
          {(id) => <TextInput id={id} data-autofocus value={gitUrl} onChange={(e) => setGitUrl(e.target.value)}
            placeholder="https://github.com/user/repo" autoComplete="off" spellCheck={false} />}
        </Field>
        <Field label="Name" optional>
          {(id) => <TextInput id={id} value={name} onChange={(e) => setName(e.target.value)}
            placeholder="Detected from the URL" autoComplete="off" />}
        </Field>
        <Field label="Branch" optional hint="Leave empty for the repository's default branch. You can switch later on the Branches tab.">
          {(id) => <TextInput id={id} mono value={branch} onChange={(e) => setBranch(e.target.value)}
            placeholder="main" autoComplete="off" spellCheck={false} />}
        </Field>
        <Field label="Bitbucket HTTP access token" optional
          hint={<>Only needed for <strong className="font-medium text-muted">private</strong> Bitbucket repositories. It needs <strong className="font-medium text-muted">Read</strong> permission on the repository; OpenID login alone does not grant Git clone access. Prefer a read-only token.</>}>
          {(id) => <TextInput id={id} type="password" mono value={accessToken}
            onChange={(e) => setAccessToken(e.target.value)} placeholder="BBDC-…" autoComplete="off" />}
        </Field>
        {error && <Notice tone="error">{error}</Notice>}
      </form>
    </Modal>
  );
}
