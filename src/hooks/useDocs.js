import { useCallback, useEffect, useRef, useState } from "react";
import { endpoints } from "../config/endpoints";
import { requestJson } from "../services/apiClient";

/**
 * Generated documentation for one project.
 * status: "idle" | "loading" | "ready" | "no-index" | "error"
 */
export function useDocs(pid) {
  const [files, setFiles] = useState(null);
  const [status, setStatus] = useState("idle");
  const [error, setError] = useState("");
  const [regenerating, setRegenerating] = useState(false);
  const requestRef = useRef(0);

  const run = useCallback(async (options) => {
    if (!pid) return;
    const request = ++requestRef.current;
    setError("");
    try {
      const res = await requestJson(endpoints.projectDocs(pid), options);
      if (request !== requestRef.current) return;
      setFiles(res.files || {});
      setStatus("ready");
    } catch (e) {
      if (request !== requestRef.current) return;
      if (e.status === 409) {
        setFiles(null);
        setStatus("no-index");
      } else {
        setError(e.message || "Could not generate documentation");
        setStatus((prev) => (prev === "ready" ? "ready" : "error"));
      }
    }
  }, [pid]);

  const load = useCallback(async () => {
    setStatus("loading");
    await run({ method: "GET" });
  }, [run]);

  const regenerate = useCallback(async () => {
    setRegenerating(true);
    await run({ method: "POST", body: JSON.stringify({}) });
    setRegenerating(false);
  }, [run]);

  useEffect(() => {
    requestRef.current++;
    setFiles(null);
    setError("");
    setStatus("idle");
    setRegenerating(false);
  }, [pid]);

  return { files, status, error, regenerating, load, regenerate };
}
