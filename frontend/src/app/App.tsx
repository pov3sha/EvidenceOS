import React, { useEffect, useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  BookOpen,
  Clock,
  Command,
  LogOut,
  MessageSquare,
  MessageSquarePlus,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
} from "lucide-react";
import { apiFetch, setCsrfToken } from "@/lib/api/client";
import { useAppStore, type NavView, type UserSummary, type WorkspaceSummary } from "@/lib/store";
import { AuthScreen } from "@/features/auth/AuthScreen";
import { ChatWorkspace } from "@/features/chat/ChatWorkspace";
import { HistoryView } from "@/features/chat/HistoryView";
import { LibraryView } from "@/features/library/LibraryView";
import { SettingsView } from "@/features/settings/SettingsView";
import { EvidenceDrawer } from "@/features/evidence/EvidenceDrawer";
import { CommandPalette } from "@/components/CommandPalette";
import { EvidenceConstellationModal } from "@/three/EvidenceConstellationModal";

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, staleTime: 10_000 } },
});

function Shell() {
  const user = useAppStore((s) => s.user);
  const workspaces = useAppStore((s) => s.workspaces);
  const activeWorkspaceId = useAppStore((s) => s.activeWorkspaceId);
  const setActiveWorkspaceId = useAppStore((s) => s.setActiveWorkspaceId);
  const activeView = useAppStore((s) => s.activeView);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const sidebarCollapsed = useAppStore((s) => s.sidebarCollapsed);
  const toggleSidebar = useAppStore((s) => s.toggleSidebar);
  const setActiveConversationId = useAppStore((s) => s.setActiveConversationId);
  const setCommandPaletteOpen = useAppStore((s) => s.setCommandPaletteOpen);
  const setAuth = useAppStore((s) => s.setAuth);

  const [booting, setBooting] = useState(true);
  const [bootError, setBootError] = useState<string | null>(null);
  const [needsSetup, setNeedsSetup] = useState(false);

  async function bootstrap() {
    setBooting(true);
    setBootError(null);
    try {
      const status = await apiFetch<{ needs_setup: boolean }>("/auth/status");
      setNeedsSetup(status.needs_setup);
      if (!status.needs_setup) {
        try {
          const me = await apiFetch<{
            user: UserSummary;
            workspaces: WorkspaceSummary[];
            csrf_token: string;
          }>("/auth/me");
          setCsrfToken(me.csrf_token);
          setAuth(me.user, me.workspaces);
        } catch {
          setAuth(null, []);
        }
      }
    } catch (err) {
      setBootError(
        err instanceof Error
          ? err.message
          : "Cannot reach the Evidence OS backend API. Verify the API service is running."
      );
    } finally {
      setBooting(false);
    }
  }

  useEffect(() => {
    bootstrap();
  }, []);

  async function handleLogout() {
    await apiFetch("/auth/logout", { method: "POST" }).catch(() => {});
    setCsrfToken(null);
    setAuth(null, []);
  }

  if (booting) {
    return (
      <div className="h-screen flex items-center justify-center text-sm text-[var(--ink-muted)] bg-[var(--paper)]">
        Opening Evidence OS…
      </div>
    );
  }

  if (bootError) {
    return (
      <main className="min-h-screen flex items-center justify-center p-6 bg-[var(--paper)] text-[var(--ink)]">
        <div className="max-w-md w-full p-6 rounded-lg border border-[var(--oxblood)]/40 bg-[var(--paper-elevated)] space-y-4">
          <h1 className="font-reading text-xl font-medium m-0">Backend Unreachable</h1>
          <p className="text-sm text-[var(--oxblood)] m-0">{bootError}</p>
          <p className="text-xs text-[var(--ink-muted)] m-0">
            Start Evidence OS with <code className="font-mono-code">make up</code> (Docker) or start the FastAPI server on port 8000, then retry.
          </p>
          <button
            type="button"
            onClick={bootstrap}
            className="px-4 py-2 text-sm font-medium rounded bg-[var(--charcoal)] text-[#f6f3ee] cursor-pointer hover:opacity-90"
          >
            Retry Connection
          </button>
        </div>
      </main>
    );
  }

  if (!user) {
    return <AuthScreen needsSetup={needsSetup} onAuthenticated={() => setNeedsSetup(false)} />;
  }

  const navItems: Array<{ id: NavView; label: string; icon: React.ElementType }> = [
    { id: "ask", label: "Ask", icon: MessageSquare },
    { id: "history", label: "History", icon: Clock },
    { id: "library", label: "Library", icon: BookOpen },
    { id: "settings", label: "Settings", icon: Settings },
  ];

  return (
    <div className="h-screen flex overflow-hidden bg-[var(--paper)] text-[var(--ink)]">
      {/* Compact collapsible sidebar: Ask, History, Library, Settings */}
      <nav
        aria-label="Primary navigation"
        className={`shrink-0 border-r border-[var(--border)] bg-[var(--paper-elevated)] flex flex-col justify-between rr-transition ${
          sidebarCollapsed ? "w-14" : "w-56"
        }`}
      >
        <div className="p-2.5 space-y-3">
          <div className="flex items-center justify-between px-1.5 py-1">
            {!sidebarCollapsed && (
              <span className="font-reading text-base font-medium tracking-tight">Evidence OS</span>
            )}
            <button
              type="button"
              onClick={toggleSidebar}
              aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
              className="p-1.5 rounded hover:bg-[var(--paper-sunken)] text-[var(--ink-muted)] cursor-pointer"
            >
              {sidebarCollapsed ? <PanelLeftOpen className="w-4 h-4" /> : <PanelLeftClose className="w-4 h-4" />}
            </button>
          </div>

          {!sidebarCollapsed && workspaces.length > 0 && (
            <select
              aria-label="Active workspace"
              value={activeWorkspaceId || ""}
              onChange={(e) => setActiveWorkspaceId(e.target.value)}
              className="w-full px-2.5 py-1.5 text-xs rounded border border-[var(--border)] bg-[var(--paper)] text-[var(--ink)] cursor-pointer"
            >
              {workspaces.map((ws) => (
                <option key={ws.id} value={ws.id}>
                  {ws.name} ({ws.role})
                </option>
              ))}
            </select>
          )}

          <button
            type="button"
            onClick={() => {
              setActiveConversationId(null);
              setActiveView("ask");
            }}
            title="New Question"
            className="w-full flex items-center justify-center gap-2 px-2.5 py-2 text-xs font-medium rounded bg-[var(--charcoal)] text-[#f6f3ee] hover:opacity-90 cursor-pointer rr-transition"
          >
            <MessageSquarePlus className="w-4 h-4 shrink-0" />
            {!sidebarCollapsed && <span>New Question</span>}
          </button>

          <div className="space-y-1">
            {navItems.map((item) => {
              const Icon = item.icon;
              const active = activeView === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setActiveView(item.id)}
                  title={item.label}
                  aria-current={active ? "page" : undefined}
                  className={`w-full flex items-center gap-2.5 px-2.5 py-2 text-sm rounded cursor-pointer rr-transition ${
                    active
                      ? "bg-[var(--paper-sunken)] text-[var(--ink)] font-medium"
                      : "text-[var(--ink-muted)] hover:bg-[var(--paper-sunken)]/60 hover:text-[var(--ink)]"
                  }`}
                >
                  <Icon className="w-4 h-4 shrink-0" />
                  {!sidebarCollapsed && <span>{item.label}</span>}
                </button>
              );
            })}
          </div>
        </div>

        <div className="p-2.5 border-t border-[var(--border)] space-y-1">
          <button
            type="button"
            onClick={() => setCommandPaletteOpen(true)}
            title="Command Palette (Cmd/Ctrl+K)"
            className="w-full flex items-center justify-between px-2.5 py-1.5 text-xs rounded text-[var(--ink-muted)] hover:bg-[var(--paper-sunken)] cursor-pointer"
          >
            <span className="flex items-center gap-2">
              <Command className="w-3.5 h-3.5 shrink-0" />
              {!sidebarCollapsed && <span>Commands</span>}
            </span>
            {!sidebarCollapsed && <kbd className="font-mono-code text-[10px]">⌘K</kbd>}
          </button>

          <div className="flex items-center justify-between px-2 py-1 text-xs text-[var(--ink-muted)]">
            {!sidebarCollapsed && <span className="truncate">{user.display_name}</span>}
            <button
              type="button"
              onClick={handleLogout}
              title="Sign out"
              aria-label="Sign out"
              className="p-1 rounded hover:bg-[var(--paper-sunken)] hover:text-[var(--ink)] cursor-pointer"
            >
              <LogOut className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </nav>

      {/* Main central workspace */}
      <main className="flex-1 min-w-0 h-full overflow-hidden">
        {activeView === "ask" && <ChatWorkspace />}
        {activeView === "history" && <HistoryView />}
        {activeView === "library" && <LibraryView />}
        {activeView === "settings" && <SettingsView />}
      </main>

      {/* Closed-by-default Evidence & Retrieval Trace drawer */}
      <EvidenceDrawer />

      {/* Overlays */}
      <CommandPalette />
      <EvidenceConstellationModal />
    </div>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <Shell />
    </QueryClientProvider>
  );
}

