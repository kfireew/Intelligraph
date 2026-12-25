import { Download, Server, Copy, Check, FileCode, KeyRound, Loader2, AlertCircle, Plug, BookOpen, Rocket } from "lucide-react";
import { useState, useEffect, useCallback } from "react";
import { endpoints } from "../config/endpoints";
import { requestJson } from "../services/apiClient";

function copy(text) {
  navigator.clipboard.writeText(text);
}

const code = "px-1 py-0.5 rounded bg-accent/10 text-accent-light text-[11px] font-mono";

export function GuidePanel({ activeProject }) {
  const [copied, setCopied] = useState(null);
  const [mcpToken, setMcpToken] = useState("");
  const [tokenLoading, setTokenLoading] = useState(false);
  const [tokenError, setTokenError] = useState("");
  const [siteUrl, setSiteUrl] = useState("");
  const [docs, setDocs] = useState(null);
  const [docsLoading, setDocsLoading] = useState(false);
  const [docsError, setDocsError] = useState("");
  const isReady = activeProject && ["ready", "cloned", "indexed"].includes(activeProject.status);
  const pid = activeProject?.id;

  useEffect(() => {
    (async () => {
      try {
        const res = await fetch("/status");
        const data = await res.json();
        if (data.site_url) { setSiteUrl(data.site_url); return; }
      } catch {}
      setSiteUrl(typeof window !== "undefined" ? window.location.origin : "http://localhost:5050");
    })();
  }, []);

  const loadToken = useCallback(async (pid) => {
    setMcpToken("");
    if (!pid) return;
    const cacheKey = `mcp-token-${pid}`;
    const cached = (typeof localStorage !== "undefined" && localStorage.getItem(cacheKey)) || "";
    if (cached) { setMcpToken(cached); return; }
    try {
      const res = await requestJson(`/projects/${pid}/mcp-token`, { method: "GET" });
      if (res.mcp_token) {
        setMcpToken(res.mcp_token);
        if (typeof localStorage !== "undefined") localStorage.setItem(cacheKey, res.mcp_token);
      }
    } catch {}
  }, []);

  useEffect(() => { loadToken(pid); setDocs(null); setDocsError(""); }, [pid, loadToken]);

  const handleGenerateToken = async () => {
    if (!pid) return;
    setTokenLoading(true);
    setTokenError("");
    try {
      const res = await requestJson(`/projects/${pid}/mcp-token`, { method: "POST" });
      setMcpToken(res.mcp_token || "");
      if (typeof localStorage !== "undefined") localStorage.setItem(`mcp-token-${pid}`, res.mcp_token || "");
    } catch (e) {
      setTokenError(e.message || "Failed to generate token");
    } finally {
      setTokenLoading(false);
    }
  };

  const handleRevokeToken = async () => {
    if (!pid) return;
    setTokenLoading(true);
    setTokenError("");
    try {
      await requestJson(`/projects/${pid}/mcp-token`, { method: "DELETE" });
      setMcpToken("");
      if (typeof localStorage !== "undefined") localStorage.removeItem(`mcp-token-${pid}`);
    } catch (e) {
      setTokenError(e.message || "Failed to revoke token");
    } finally {
      setTokenLoading(false);
    }
  };

  const handleGenerateDocs = async () => {
    if (!pid) return;
    setDocsLoading(true);
    setDocsError("");
    try {
      const res = await requestJson(endpoints.projectDocs(pid), { method: "GET" });
      setDocs(res.files || {});
    } catch (e) {
      setDocsError(e.message || "Could not generate documentation");
    } finally {
      setDocsLoading(false);
    }
  };

  const downloadDocs = () => {
    if (!docs) return;
    const names = Object.keys(docs).sort((a, b) => (a === "README.md" ? -1 : b === "README.md" ? 1 : a.localeCompare(b)));
    const text = names.map((n) => `<!-- ${n} -->\n\n${docs[n]}`).join("\n\n---\n\n");
    const url = URL.createObjectURL(new Blob([text], { type: "text/markdown" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${activeProject?.name || "project"}-docs.md`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleCopy = (key, text) => {
    copy(text);
    setCopied(key);
    setTimeout(() => setCopied(null), 2000);
  };

  const CodeBlock = ({ id, label, code: text }) => (
    <div>
      {label && <p className="text-[11px] font-bold text-muted uppercase tracking-wider mb-1.5">{label}</p>}
      <div className="relative group">
        <pre className="m-0 p-2.5 rounded-lg bg-black/30 text-[11px] font-mono text-text-secondary overflow-x-auto whitespace-pre-wrap break-all cursor-pointer"
          onClick={() => handleCopy(id, text)}>{text}</pre>
        <button onClick={() => handleCopy(id, text)}
          className="absolute top-1.5 right-1.5 p-1 rounded bg-black/40 hover:bg-black/60 text-muted-subtle hover:text-text transition-colors">
          {copied === id ? <Check size={12} className="text-green-400" /> : <Copy size={12} />}
        </button>
      </div>
    </div>
  );

  const containerUrl = typeof window !== "undefined" ? window.location.origin : "http://localhost:5050";
  const podUrl = siteUrl || containerUrl;
  const llmUrl = ((typeof localStorage !== "undefined" && localStorage.getItem("llm-url")) || "https://your-llm-host/v1/chat/completions").trim().replace(/\/+$/, "");
  const fullCompletionsUrl = pid ? `${containerUrl}/api/v1/projects/${pid}/completions` : null;
  const runPy = "/path/to/intelligraph/run.py";

  const opencodeMcp = JSON.stringify({
    mcp: { intelligraph: { type: "local", command: ["python", runPy, "serve"], enabled: true } },
  }, null, 2);
  const claudeMcp = JSON.stringify({
    mcpServers: { intelligraph: { command: "python", args: [runPy, "serve"] } },
  }, null, 2);
  const syncCommand = pid
    ? `python ${runPy} sync --pod ${podUrl} --project ${pid} --token ${mcpToken || "YOUR-MCP-TOKEN"}`
    : null;
  const curlExample = fullCompletionsUrl
    ? `curl -X POST ${fullCompletionsUrl} \\
  -H "Content-Type: application/json" \\
  -d '{
    "prompt": "What would break if I add a value to OrderStatus?",
    "llm_url": "${llmUrl}",
    "llm_token": "YOUR-TOKEN-HERE"
  }'`
    : null;

  return (
    <div className="flex flex-col flex-1 min-h-0 p-6 overflow-y-auto space-y-6">
      <div className="flex items-center gap-2"><Server size={18} className="text-accent-light" /><h2 className="text-lg font-bold gradient-text">Guide</h2></div>

      {/* ── Local tools ── */}
      <Section title="Give your coding agent the tools" icon={Rocket}>
        <p className="text-xs text-text-secondary m-0 mb-3 leading-relaxed">
          Intelligraph runs next to your agent (opencode, Claude Code) as a small local MCP server. It indexes the
          repository you are working in by itself — pure Python, no other packages, no model download — and gives the
          agent five tools: <code className={code}>find</code>, <code className={code}>show</code>,{" "}
          <code className={code}>usages</code>, <code className={code}>map</code> and <code className={code}>trace</code>.
        </p>
        <ol className="text-xs text-text-secondary m-0 pl-4 space-y-3 leading-relaxed">
          <li>
            Download and unzip it somewhere permanent.
            <div className="mt-1.5">
              <a href={endpoints.downloadIntelligraph} download
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[11px] font-bold text-white"
                style={{ background: "linear-gradient(135deg, #8b5cf6, #d946ef)" }}>
                <Download size={12} /> intelligraph.zip
              </a>
            </div>
          </li>
          <li>
            In the repository you work on, run:
            <div className="mt-1.5"><CodeBlock id="init" code={`python ${runPy} init`} /></div>
            It checks that the index builds and prints the exact entry for your agent's config.
          </li>
          <li>
            Add the server to your agent (the <code className={code}>init</code> output has your real path filled in):
            <div className="mt-1.5 space-y-2">
              <CodeBlock id="opencode" label="opencode.json" code={opencodeMcp} />
              <CodeBlock id="claude" label="Claude Code (.mcp.json)" code={claudeMcp} />
            </div>
          </li>
        </ol>
        <p className="text-[11px] text-muted-subtle m-0 mt-3 leading-relaxed">
          No enforcement plugin or long agent guide is needed any more. The optional{" "}
          <a href={endpoints.downloadAgent} download className="text-accent-light underline">AGENTS.md</a> note is five lines.
        </p>
      </Section>

      {/* ── More repositories ── */}
      <Section title="Connect more repositories" icon={Plug}>
        <p className="text-xs text-text-secondary m-0 mb-3 leading-relaxed">
          One server can answer for several repositories. List checkouts under <code className={code}>repos</code> in{" "}
          <code className={code}>.intelligraph.json</code>, or pull a repository this pod has built as a snapshot —
          then it can be searched and read locally without cloning it.
        </p>
        <CodeBlock id="cfg" label=".intelligraph.json" code={JSON.stringify({ repos: ["../shared-lib", "../api-service"] }, null, 2)} />
        {!activeProject ? (
          <p className="text-[11px] text-muted-subtle m-0 mt-3">Select a project on the left to get its snapshot command.</p>
        ) : !isReady ? (
          <p className="text-[11px] text-muted-subtle m-0 mt-3">Project is still <span className="text-yellow-400">{activeProject.status}</span>.</p>
        ) : (
          <div className="mt-3 space-y-2">
            <p className="text-[11px] font-bold text-muted uppercase tracking-wider m-0">Snapshot of "{activeProject.name}"</p>
            <div className="flex items-center gap-2 flex-wrap">
              <KeyRound size={14} className="text-accent-light" />
              {mcpToken ? (
                <>
                  <input type="text" readOnly value={mcpToken}
                    className="flex-1 min-w-[200px] px-2 py-1 rounded-lg bg-black/30 border border-white/10 text-[11px] font-mono text-text-secondary" />
                  <button onClick={handleRevokeToken} disabled={tokenLoading}
                    className="px-2.5 py-1 rounded-lg bg-red-500/10 hover:bg-red-500/20 text-red-300 text-[11px] font-medium transition-colors">Revoke</button>
                </>
              ) : (
                <button onClick={handleGenerateToken} disabled={tokenLoading}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-accent/10 hover:bg-accent/20 text-accent-light text-[11px] font-bold transition-colors">
                  {tokenLoading ? <Loader2 size={12} className="animate-spin" /> : <KeyRound size={12} />} Generate access token
                </button>
              )}
            </div>
            {tokenError && <p className="text-[11px] text-red-300 m-0 flex items-center gap-1"><AlertCircle size={12} /> {tokenError}</p>}
            <CodeBlock id="sync" code={syncCommand} />
            <p className="text-[10px] text-muted-subtle m-0">Run it again after the project is pulled or rebuilt here.</p>
          </div>
        )}
      </Section>

      {/* ── Documentation ── */}
      <Section title="Documentation" icon={BookOpen}>
        <p className="text-xs text-text-secondary m-0 mb-3 leading-relaxed">
          Generates a Markdown overview of the project and a page per module — what it contains, what it depends on and
          what uses it — straight from the code index. Every location in it can be checked.
        </p>
        <div className="flex items-center gap-2 flex-wrap">
          <button onClick={handleGenerateDocs} disabled={!isReady || docsLoading}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-accent/10 hover:bg-accent/20 text-accent-light text-[11px] font-bold disabled:opacity-40 transition-colors">
            {docsLoading ? <Loader2 size={12} className="animate-spin" /> : <BookOpen size={12} />} Generate
          </button>
          {docs && (
            <button onClick={downloadDocs}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 text-text-secondary text-[11px] font-medium transition-colors">
              <Download size={12} /> Download ({Object.keys(docs).length} pages)
            </button>
          )}
        </div>
        {docsError && <p className="text-[11px] text-red-300 m-0 mt-2 flex items-center gap-1"><AlertCircle size={12} /> {docsError}</p>}
        {docs && docs["README.md"] && (
          <pre className="m-0 mt-3 p-3 rounded-lg bg-black/30 text-[11px] font-mono text-text-secondary overflow-auto whitespace-pre-wrap max-h-80">{docs["README.md"]}</pre>
        )}
      </Section>

      {/* ── API ── */}
      <Section title="API" icon={Server}>
        {!activeProject ? (
          <p className="text-xs text-muted-subtle m-0">Select a project on the left; the examples fill in with its id.</p>
        ) : !isReady ? (
          <p className="text-xs text-muted-subtle m-0">Project is still <span className="text-yellow-400">{activeProject.status}</span>. Wait for it to finish before using the API.</p>
        ) : (
          <div className="space-y-3">
            <p className="text-xs text-text-secondary m-0 leading-relaxed">
              <code className={code}>completions</code> answers a question with your model: it looks the subject up in the
              index, sends a small evidence pack (about 2,000 tokens) and returns the answer with the files it used.
              <code className={code}>evidence</code> returns only that pack, without calling a model.
            </p>
            <CodeBlock id="endpoint" label="Ask" code={`POST ${fullCompletionsUrl}`} />
            <CodeBlock id="curl" label="cURL" code={curlExample} />
            <CodeBlock id="evidence" label="Evidence only" code={`POST ${containerUrl}/api/v1/projects/${pid}/evidence   {"prompt": "..."}`} />
            <CodeBlock id="docsApi" label="Documentation" code={`GET ${containerUrl}/api/v1/projects/${pid}/docs`} />
          </div>
        )}
        <div className="mt-4 pt-4 border-t border-white/5">
          <CodeBlock id="clone" label="Clone a repository" code={`POST ${containerUrl}/projects/clone   {"git_url": "...", "access_token": "..."}`} />
        </div>
      </Section>

      {/* ── How it works ── */}
      <Section title="How it works" icon={FileCode}>
        <p className="text-xs text-text-secondary m-0 leading-relaxed">
          Source files are scanned into one index per repository: symbols, imports resolved through re-exports and
          path aliases, and every reference with its line. Graphs from code-review-graph and graphify are added as
          extra layers when they exist. Tools and chat read from that index, so answers name real files and lines,
          and a lookup costs a few hundred tokens instead of a file read.
        </p>
      </Section>
    </div>
  );
}

function Section({ title, icon: Icon, children }) {
  return <div className="glass rounded-xl p-4"><div className="flex items-center gap-2 mb-3">{Icon && <Icon size={16} className="text-accent-light shrink-0" />}<h3 className="text-sm font-bold text-text m-0">{title}</h3></div>{children}</div>;
}
