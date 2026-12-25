import { useCallback, useEffect, useState } from "react";
import { requestJson } from "../../services/apiClient";

const cacheKey = (pid) => `mcp-token-${pid}`;

/** The project's snapshot access token: cached in localStorage, generated and revoked on the pod. */
export function useMcpToken(pid) {
  const [token, setToken] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setToken("");
    setError("");
    if (!pid) return undefined;
    const cached = localStorage.getItem(cacheKey(pid)) || "";
    if (cached) {
      setToken(cached);
      return undefined;
    }
    (async () => {
      try {
        const res = await requestJson(`/projects/${pid}/mcp-token`, { method: "GET" });
        if (cancelled || !res.mcp_token) return;
        setToken(res.mcp_token);
        localStorage.setItem(cacheKey(pid), res.mcp_token);
      } catch { /* no token yet */ }
    })();
    return () => { cancelled = true; };
  }, [pid]);

  const change = useCallback(async (method, failure) => {
    if (!pid) return;
    setLoading(true);
    setError("");
    try {
      const res = await requestJson(`/projects/${pid}/mcp-token`, { method });
      const next = method === "POST" ? res.mcp_token || "" : "";
      setToken(next);
      if (method === "POST") localStorage.setItem(cacheKey(pid), next);
      else localStorage.removeItem(cacheKey(pid));
    } catch (e) {
      setError(e.message || failure);
    } finally {
      setLoading(false);
    }
  }, [pid]);

  const generate = useCallback(() => change("POST", "Failed to generate token"), [change]);
  const revoke = useCallback(() => change("DELETE", "Failed to revoke token"), [change]);

  return { token, loading, error, generate, revoke };
}
