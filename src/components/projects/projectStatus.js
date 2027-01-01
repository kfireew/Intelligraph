import { AlertCircle, CheckCircle2, Clock, Loader2 } from "lucide-react";

const BUSY = { tone: "info", dot: "bg-accent-text", icon: Loader2, spin: true };

const STATUS = {
  ready: { label: "Ready", tone: "success", dot: "bg-ok", icon: CheckCircle2 },
  cloning: { label: "Cloning", ...BUSY },
  building: { label: "Building", ...BUSY },
  pulling: { label: "Pulling", ...BUSY },
  queued: { label: "Queued", tone: "warning", dot: "bg-warn", icon: Clock },
  pending_upload: { label: "Waiting for upload", tone: "warning", dot: "bg-warn", icon: Clock },
  error: { label: "Error", tone: "error", dot: "bg-danger", icon: AlertCircle },
};

export function describeStatus(status) {
  return STATUS[status] || { label: status || "Unknown", tone: "neutral", dot: "bg-subtle", icon: Clock };
}

export function isBusy(status) {
  return ["cloning", "building", "pulling", "queued"].includes(status);
}
