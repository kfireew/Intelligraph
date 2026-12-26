import { useState } from "react";
import { KeyRound, Loader2, LogIn, LogOut, PanelLeftClose, PanelLeftOpen, Plus, Waypoints } from "lucide-react";
import { IconButton } from "../ui/Button";
import { ThemeToggle } from "./ThemeToggle";
import { ProjectList } from "../projects/ProjectList";
import { TokenExpiredNotice } from "../projects/TokenExpiredNotice";

function SidebarAction({ icon: Icon, label, collapsed, onClick }) {
  if (collapsed) return <IconButton icon={Icon} label={label} onClick={onClick} size={32} />;
  return (
    <button type="button" onClick={onClick}
      className="flex items-center gap-2 w-full h-8 px-2 rounded-md text-[13px] text-muted transition-colors hover:text-fg hover:bg-hover">
      <Icon size={15} className="shrink-0" aria-hidden="true" />
      <span className="truncate">{label}</span>
    </button>
  );
}

export function Sidebar({
  projects, activePid, loading, auth, theme, onToggleTheme,
  onSelectProject, onRenameProject, onNewProject, onJoinProject,
  tokenExpired, onUpdateToken,
}) {
  const [collapsed, setCollapsed] = useState(() => window.innerWidth < 1100);
  const expiredProjects = projects.filter((p) => tokenExpired?.has(p.id));

  return (
    <aside aria-label="Projects"
      className={`flex flex-col shrink-0 h-full border-r border-border bg-panel ${collapsed ? "w-[52px]" : "w-[248px]"}`}>
      <div className={`flex items-center h-14 shrink-0 ${collapsed ? "justify-center" : "justify-between pl-4 pr-2.5"}`}>
        {!collapsed && (
          <div className="flex items-center gap-2 min-w-0">
            <Waypoints size={18} className="shrink-0 text-accent-text" aria-hidden="true" />
            <div className="min-w-0 leading-tight">
              <div className="text-sm font-semibold text-fg">Intelligraph</div>
              <div className="text-[11px] text-subtle">by Kfir Ezer</div>
            </div>
          </div>
        )}
        <IconButton icon={collapsed ? PanelLeftOpen : PanelLeftClose}
          label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!collapsed} onClick={() => setCollapsed((c) => !c)} />
      </div>

      <div className={`flex-1 min-h-0 overflow-y-auto ${collapsed ? "px-2.5" : "px-2"}`}>
        {!collapsed && (
          <div className="flex items-center justify-between h-7 px-2 mt-1">
            <h2 className="text-xs font-medium text-subtle">Projects</h2>
            {loading && <Loader2 size={12} className="animate-spin text-subtle" aria-label="Loading projects" />}
          </div>
        )}
        <ProjectList projects={projects} activePid={activePid} collapsed={collapsed}
          onSelect={onSelectProject} onRename={onRenameProject} />
        {!collapsed && expiredProjects.map((p) => (
          <TokenExpiredNotice key={p.id} project={p} onUpdateToken={onUpdateToken} />
        ))}
        <div className={`mt-2 pt-2 border-t border-border ${collapsed ? "flex flex-col items-center gap-0.5" : ""}`}>
          <SidebarAction icon={Plus} label="New project" collapsed={collapsed} onClick={onNewProject} />
          <SidebarAction icon={KeyRound} label="Join shared project" collapsed={collapsed} onClick={onJoinProject} />
        </div>
      </div>

      <div className={`flex shrink-0 border-t border-border ${collapsed ? "flex-col items-center gap-0.5 py-2" : "items-center gap-1 h-12 px-2"}`}>
        {auth.authenticated ? (
          collapsed
            ? <IconButton icon={LogOut} label={`Log out ${auth.user?.name || "User"}`} onClick={auth.logout} size={32} />
            : (
              <button type="button" onClick={auth.logout} title="Log out"
                className="flex flex-1 items-center gap-2 min-w-0 h-8 px-2 rounded-md text-[13px] text-muted transition-colors hover:text-fg hover:bg-hover">
                <LogOut size={15} className="shrink-0" aria-hidden="true" />
                <span className="truncate">{auth.user?.name || "User"}</span>
                <span className="sr-only">— log out</span>
              </button>
            )
        ) : (
          collapsed
            ? <IconButton icon={LogIn} label="Log in" onClick={auth.login} size={32} />
            : (
              <button type="button" onClick={auth.login}
                className="flex flex-1 items-center gap-2 min-w-0 h-8 px-2 rounded-md text-[13px] text-muted transition-colors hover:text-fg hover:bg-hover">
                <LogIn size={15} className="shrink-0" aria-hidden="true" />
                Log in
              </button>
            )
        )}
        <ThemeToggle theme={theme} onToggle={onToggleTheme} />
      </div>
    </aside>
  );
}
