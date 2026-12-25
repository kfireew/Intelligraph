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
  const [writing, setWriting] = useState(null);
  const [report, setReport] = useState(null);
  const requestRef = useRef(0);

  const run = useCallback(async (options) => {
    if (!pid) return;
    const request = ++requestRef.current;
    setError("");
    try {
      const res = await requestJson(endpoints.projectDocs(pid), options);
      if (request !== requestRef.current) return;
      setFiles(res.files || {});
      setReport(res.report || null);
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

  /**
   * Let the model write the descriptions of modules whose code changed. The pod streams one
   * JSON line per module; `writing` holds the latest progress line while it runs.
   */
  const write = useCallback(async ({ llmUrl, llmToken, model, force = false }) => {
    if (!pid) return;
    const request = ++requestRef.current;
    setError("");
    setReport(null);
    setWriting({ done: 0, total: 0, label: "" });
    const contextTokens = parseInt(localStorage.getItem("tuning-context-tokens") || "0", 10);
    try {
      const resp = await fetch(endpoints.projectDocs(pid), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          write: true, force, llm_url: llmUrl, llm_token: llmToken, model,
          ...(contextTokens ? { context_tokens: contextTokens } : {}),
        }),
      });
      if (!resp.ok || !resp.body) {
        let message = `Request failed (${resp.status})`;
        try { message = (await resp.json()).error || message; } catch { /* not JSON */ }
        throw new Error(message);
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finished = false;
      while (!finished) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop();
        for (const line of lines) {
          if (!line.trim()) continue;
          let msg;
          try { msg = JSON.parse(line); } catch { continue; }
          if (request !== requestRef.current) return;
          if (msg.type === "progress") {
            setWriting({ done: msg.done, total: msg.total, label: msg.label });
          } else if (msg.type === "done") {
            setFiles(msg.files || {});
            setReport(msg.report || null);
            setStatus("ready");
            finished = true;
          } else if (msg.type === "error") {
            throw new Error(msg.error || "The model could not write the documentation");
          }
        }
      }
      if (!finished && request === requestRef.current) throw new Error("The connection closed before the documentation was finished");
    } catch (e) {
      if (request === requestRef.current) setError(e.message || "The model could not write the documentation");
    } finally {
      if (request === requestRef.current) setWriting(null);
    }
  }, [pid]);

  useEffect(() => {
    requestRef.current++;
    setWriting(null);
    setReport(null);
    setFiles(null);
    setError("");
    setStatus("idle");
    setRegenerating(false);
  }, [pid]);

  return { files, status, error, regenerating, writing, report, load, regenerate, write };
}
