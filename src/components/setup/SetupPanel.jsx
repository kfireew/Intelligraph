import { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { endpoints } from "../../config/endpoints";
import { CodeBlock } from "../ui/CodeBlock";
import { InlineCode, PageHeader, Section } from "../ui/Section";
import { describeStatus } from "../projects/projectStatus";
import { SnapshotSync } from "./SnapshotSync";

const RUN_PY = "/path/to/intelligraph/run.py";

const OPENCODE_CONFIG = JSON.stringify({
  mcp: { intelligraph: { type: "local", command: ["python", RUN_PY, "serve"], enabled: true } },
}, null, 2);

const CLAUDE_CONFIG = JSON.stringify({
  mcpServers: { intelligraph: { command: "python", args: [RUN_PY, "serve"] } },
}, null, 2);

const REPOS_CONFIG = JSON.stringify({ repos: ["../shared-lib", "../api-service"] }, null, 2);

// The address developers reach this pod at: the configured site URL, else wherever this page was loaded from.
function usePodUrl() {
  const [siteUrl, setSiteUrl] = useState("");
  useEffect(() => {
    let cancelled = false;
    fetch("/status").then((res) => res.json()).then((data) => {
      if (!cancelled && data.site_url) setSiteUrl(data.site_url);
    }).catch(() => {});
    return () => { cancelled = true; };
  }, []);
  return siteUrl || window.location.origin;
}

function Step({ number, title, children }) {
  return (
    <li className="flex gap-3.5">
      <span aria-hidden="true"
        className="flex items-center justify-center shrink-0 w-6 h-6 rounded-full border border-border-strong font-mono text-xs text-muted">
        {number}
      </span>
      <div className="flex-1 min-w-0 pb-1">
        <h3 className="mt-0.5 mb-2 text-[13px] font-semibold text-fg">{title}</h3>
        <div className="space-y-2.5 text-[13px] leading-relaxed text-muted">{children}</div>
      </div>
    </li>
  );
}

function ProjectNotReady({ project, what }) {
  if (!project) return <p className="text-[13px] text-subtle">Select a project in the sidebar to get {what}.</p>;
  return (
    <p className="text-[13px] text-subtle">
      The project is still <span className="text-warn">{describeStatus(project.status).label.toLowerCase()}</span>. Wait for it to finish.
    </p>
  );
}

export function SetupPanel({ activeProject }) {
  const podUrl = usePodUrl();
  const origin = window.location.origin;
  const pid = activeProject?.id;
  const isReady = activeProject && ["ready", "cloned", "indexed"].includes(activeProject.status);
  const llmUrl = (localStorage.getItem("llm-url") || "https://your-llm-host/v1/chat/completions").trim().replace(/\/+$/, "");
  const completionsUrl = `${origin}/api/v1/projects/${pid}/completions`;
  const curlExample = `curl -X POST ${completionsUrl} \\
  -H "Content-Type: application/json" \\
  -d '{
    "prompt": "What would break if I add a value to OrderStatus?",
    "llm_url": "${llmUrl}",
    "llm_token": "YOUR-TOKEN-HERE"
  }'`;

  return (
    <div className="flex-1 min-h-0 overflow-y-auto">
      <div className="max-w-[820px] px-8 py-7">
        <PageHeader title="Setup">
          Connect a coding agent to Intelligraph, add more repositories, or call this pod from your own tools.
        </PageHeader>

        <Section title="Give your coding agent the tools"
          description={<>Intelligraph runs next to your agent (opencode, Claude Code) as a small local MCP server. It
            indexes the repository you are working in by itself — pure Python, no other packages, no model download —
            and gives the agent five tools: <InlineCode>find</InlineCode>, <InlineCode>show</InlineCode>,{" "}
            <InlineCode>usages</InlineCode>, <InlineCode>map</InlineCode> and <InlineCode>trace</InlineCode>.</>}>
          <ol className="space-y-5">
            <Step number={1} title="Download and unzip it somewhere permanent">
              <a href={endpoints.downloadIntelligraph} download
                className="inline-flex items-center gap-1.5 h-8 px-3 rounded-md bg-accent text-[13px] font-medium text-on-accent transition-colors hover:bg-accent-hover">
                <Download size={14} aria-hidden="true" /> Download intelligraph.zip
              </a>
            </Step>
            <Step number={2} title="Run init in the repository you work on">
              <CodeBlock code={`python ${RUN_PY} init`} />
              <p>It checks that the index builds and prints the exact entry for your agent's config.</p>
            </Step>
            <Step number={3} title="Add the server to your agent">
              <p>The <InlineCode>init</InlineCode> output has your real path filled in.</p>
              <CodeBlock label="opencode.json" code={OPENCODE_CONFIG} />
              <CodeBlock label="Claude Code (.mcp.json)" code={CLAUDE_CONFIG} />
            </Step>
          </ol>
          <p className="mt-5 text-xs leading-relaxed text-subtle">
            No enforcement plugin or long agent guide is needed any more. The optional{" "}
            <a href={endpoints.downloadAgent} download className="text-accent-text underline underline-offset-2">AGENTS.md</a>{" "}
            note is five lines.
          </p>
        </Section>

        <Section title="Connect more repositories"
          description={<>One server can answer for several repositories. List checkouts under{" "}
            <InlineCode>repos</InlineCode> in <InlineCode>.intelligraph.json</InlineCode>, or pull a repository this
            pod has built as a snapshot — then it can be searched and read locally without cloning it.</>}>
          <CodeBlock label=".intelligraph.json" code={REPOS_CONFIG} />
          {isReady
            ? <SnapshotSync project={activeProject} podUrl={podUrl} runPy={RUN_PY} />
            : <div className="mt-4"><ProjectNotReady project={activeProject} what="its snapshot command" /></div>}
        </Section>

        <Section title="API"
          description={isReady && <><InlineCode>completions</InlineCode> answers a question with your model: it looks
            the subject up in the index, sends a small evidence pack (about 2,000 tokens) and returns the answer with
            the files it used. <InlineCode>evidence</InlineCode> returns only that pack, without calling a model.</>}>
          <div className="space-y-3">
            {isReady ? (
              <>
                <CodeBlock label="Ask" wrap code={`POST ${completionsUrl}`} />
                <CodeBlock label="cURL" wrap code={curlExample} />
                <CodeBlock label="Evidence only" wrap code={`POST ${origin}/api/v1/projects/${pid}/evidence   {"prompt": "..."}`} />
                <CodeBlock label="Documentation" wrap code={`GET ${origin}${endpoints.projectDocs(pid)}`} />
              </>
            ) : (
              <ProjectNotReady project={activeProject} what="examples filled in with its id" />
            )}
            <CodeBlock label="Clone a repository" wrap code={`POST ${origin}/projects/clone   {"git_url": "...", "access_token": "..."}`} />
          </div>
        </Section>

        <Section title="How it works"
          description="Source files are scanned into one index per repository: symbols, imports resolved through re-exports and path aliases, and every reference with its line. Graphs from code-review-graph and graphify are added as extra layers when they exist. Tools and chat read from that index, so answers name real files and lines, and a lookup costs a few hundred tokens instead of a file read." />
      </div>
    </div>
  );
}
