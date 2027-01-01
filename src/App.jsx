import { useCallback, useEffect, useRef, useState } from "react";
import { FolderGit2, Loader2 } from "lucide-react";
import { Sidebar } from "./components/layout/Sidebar";
import { ProjectHeader } from "./components/layout/ProjectHeader";
import { TabBar, panelId, tabId } from "./components/layout/TabBar";
import { ChatPanel } from "./components/chat/ChatPanel";
import { GraphPanel } from "./components/graph/GraphPanel";
import { DocsPanel } from "./components/docs/DocsPanel";
import { BranchPanel } from "./components/branches/BranchPanel";
import { SetupPanel } from "./components/setup/SetupPanel";
import { SettingsPanel } from "./components/settings/SettingsPanel";
import { CloneModal } from "./components/projects/CloneModal";
import { JoinModal } from "./components/projects/JoinModal";
import { ShareModal } from "./components/projects/ShareModal";
import { DeleteProjectModal } from "./components/projects/DeleteProjectModal";
import { Button } from "./components/ui/Button";
import { EmptyState } from "./components/ui/EmptyState";
import { useAuth } from "./hooks/useAuth";
import { useProjects } from "./hooks/useProjects";
import { useGraph } from "./hooks/useGraph";
import { useChat } from "./hooks/useChat";
import { useLLM } from "./hooks/useLLM";
import { useTheme } from "./hooks/useTheme";
import { useHashTab } from "./hooks/useHashTab";

const TABS = [
  { id: "chat", label: "Chat" },
  { id: "graph", label: "Graph" },
  { id: "docs", label: "Docs" },
  { id: "branches", label: "Branches" },
  { id: "setup", label: "Setup" },
  { id: "settings", label: "Settings" },
];
const TAB_IDS = TABS.map((t) => t.id);
// Setup and Settings are useful before any project exists; the other tabs need one.
const PROJECT_TABS = ["chat", "graph", "docs", "branches"];

export default function App() {
  const auth = useAuth();
  const { theme, toggleTheme } = useTheme();
  const projects = useProjects();
  const { activeProject, activePid } = projects;
  const graph = useGraph(activePid, activeProject?.status);
  const llm = useLLM();

  const [tab, setTab] = useHashTab(TAB_IDS, "chat");
  const [visited, setVisited] = useState(() => new Set([tab]));
  const [matchedNodes, setMatchedNodes] = useState([]);
  const [graphHasNews, setGraphHasNews] = useState(false);
  const [projectsLoaded, setProjectsLoaded] = useState(false);
  const [modal, setModal] = useState(null); // { type: "clone" | "join" | "share" | "delete", ... }
  const [cloneLoading, setCloneLoading] = useState(false);
  const tabRef = useRef(tab);
  tabRef.current = tab;

  const handleMatchedNodes = useCallback((nodes) => {
    setMatchedNodes(nodes);
    if (tabRef.current !== "graph") setGraphHasNews(true);
  }, []);

  const chat = useChat({
    activePid, llmUrl: llm.llmUrl, llmToken: llm.llmToken, model: llm.model,
    onMatchedNodes: handleMatchedNodes,
    onTokenExpired: projects.markTokenExpired,
  });

  const { fetchProjects, selectProject } = projects;
  useEffect(() => {
    fetchProjects().finally(() => setProjectsLoaded(true));
  }, [fetchProjects]);

  useEffect(() => {
    if (projects.projects.length && !activePid) selectProject(projects.projects[0].id);
  }, [projects.projects, activePid, selectProject]);

  useEffect(() => {
    setVisited((prev) => (prev.has(tab) ? prev : new Set(prev).add(tab)));
    if (tab === "graph") setGraphHasNews(false);
  }, [tab]);

  useEffect(() => {
    setMatchedNodes([]);
    setGraphHasNews(false);
  }, [activePid]);

  const closeModal = useCallback(() => setModal(null), []);

  const handleClone = useCallback(async ({ gitUrl, name, ...extra }) => {
    if (!gitUrl) return;
    setCloneLoading(true);
    try {
      const created = await projects.cloneProject({ gitUrl, name, ...extra });
      if (created?.id) {
        selectProject(created.id);
        setModal(null);
      }
    } finally {
      setCloneLoading(false);
    }
  }, [projects, selectProject]);

  const handleShare = useCallback(async (pid) => {
    const shareKey = await projects.shareProject(pid);
    if (shareKey) setModal({ type: "share", shareKey });
  }, [projects]);

  const handleDelete = useCallback(async (pid) => {
    await projects.deleteProject(pid);
    chat.clearChats(pid);
  }, [projects, chat]);

  const tabs = TABS.map((t) => (t.id === "graph" && graphHasNews ? { ...t, badge: "New: symbols from the last answer" } : t));
  const needsProject = !activeProject && PROJECT_TABS.includes(tab);

  const panels = {
    chat: (
      <ChatPanel activeProject={activeProject} messages={chat.messages} conversations={chat.conversations}
        activeConvId={chat.activeConvId} status={chat.status} streamingContent={chat.streamingContent}
        progressSteps={chat.progressSteps} trace={chat.trace} onSend={chat.sendMessage}
        newConversation={chat.newConversation} deleteConversation={chat.deleteConversation}
        switchConversation={chat.switchConversation} sendFeedback={chat.sendFeedback}
        llmConfigured={!!(llm.llmUrl && llm.llmToken)} model={llm.model}
        onOpenSettings={() => setTab("settings")} />
    ),
    graph: <GraphPanel activeProject={activeProject} graph={graph} matchedNodes={matchedNodes} />,
    docs: <DocsPanel activeProject={activeProject} llm={llm} />,
    branches: <BranchPanel activeProject={activeProject} onPull={projects.pullProject} fetchBranches={projects.fetchBranches} />,
    setup: <SetupPanel activeProject={activeProject} />,
    settings: <SettingsPanel llm={llm} />,
  };

  return (
    <div className="flex h-full overflow-hidden">
      <Sidebar projects={projects.projects} activePid={activePid} loading={projects.loading}
        auth={auth} theme={theme} onToggleTheme={toggleTheme}
        onSelectProject={selectProject} onRenameProject={projects.renameProject}
        onNewProject={() => setModal({ type: "clone" })} onJoinProject={() => setModal({ type: "join" })}
        tokenExpired={projects.tokenExpired} onUpdateToken={projects.updateToken} />

      <main className="flex flex-col flex-1 min-w-0 h-full">
        <ProjectHeader project={activeProject} onRename={projects.renameProject} onPull={projects.pullProject}
          onShare={handleShare} onDelete={(project) => setModal({ type: "delete", project })} />
        <TabBar tabs={tabs} active={tab} onChange={setTab} label="Project sections" />

        {needsProject && (
          <div role="tabpanel" id={panelId(tab)} aria-labelledby={tabId(tab)} className="flex flex-1 min-w-0 min-h-0">
            {projectsLoaded ? (
              <EmptyState icon={FolderGit2} title="No project yet"
                actions={<>
                  <Button variant="primary" onClick={() => setModal({ type: "clone" })}>New project</Button>
                  <Button onClick={() => setModal({ type: "join" })}>Join shared project</Button>
                </>}>
                Clone a repository to build its code graph and index, or join a project a teammate has shared.
              </EmptyState>
            ) : (
              <EmptyState icon={Loader2} spin title="Loading projects" />
            )}
          </div>
        )}

        {/* A panel is mounted on its first visit and then kept, so drafts, scroll position and the graph survive tab switches. */}
        {TABS.filter((t) => visited.has(t.id) && (activeProject || !PROJECT_TABS.includes(t.id))).map((t) => (
          <div key={t.id} role="tabpanel" id={panelId(t.id)} aria-labelledby={tabId(t.id)}
            hidden={t.id !== tab} className="flex flex-1 min-w-0 min-h-0">
            {panels[t.id]}
          </div>
        ))}
      </main>

      {modal?.type === "clone" && <CloneModal loading={cloneLoading} onClose={closeModal} onClone={handleClone} auth={auth} />}
      {modal?.type === "join" && <JoinModal onClose={closeModal} onJoin={projects.joinProject} />}
      {modal?.type === "share" && <ShareModal shareKey={modal.shareKey} onClose={closeModal} />}
      {modal?.type === "delete" && <DeleteProjectModal project={modal.project} onClose={closeModal} onConfirm={handleDelete} />}
    </div>
  );
}
