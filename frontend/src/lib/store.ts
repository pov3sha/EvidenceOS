import { create } from "zustand";

export type NavView = "ask" | "history" | "library" | "settings";
export type ThemePreference = "system" | "light" | "dark";

export interface WorkspaceSummary {
  id: string;
  slug: string;
  name: string;
  role: string;
  active_embedding_model?: string;
  active_index_version?: number;
}

export interface UserSummary {
  id: string;
  email: string;
  display_name: string;
  is_system_owner: boolean;
}

export interface EvidenceSelection {
  citationId?: string;
  citationNumber?: number;
  messageId?: string;
  chunkId?: string;
  documentId?: string;
  versionId?: string;
  tab: "passage" | "pdf" | "trace";
}

interface AppState {
  user: UserSummary | null;
  workspaces: WorkspaceSummary[];
  activeWorkspaceId: string | null;
  activeView: NavView;
  sidebarCollapsed: boolean;
  activeConversationId: string | null;
  scopedDocumentIds: string[];
  evidenceDrawer: EvidenceSelection | null;
  constellationMessageId: string | null;
  commandPaletteOpen: boolean;
  theme: ThemePreference;

  setAuth: (user: UserSummary | null, workspaces: WorkspaceSummary[]) => void;
  setActiveWorkspaceId: (id: string | null) => void;
  setActiveView: (view: NavView) => void;
  toggleSidebar: () => void;
  setActiveConversationId: (id: string | null) => void;
  setScopedDocumentIds: (ids: string[]) => void;
  openEvidenceDrawer: (sel: EvidenceSelection) => void;
  closeEvidenceDrawer: () => void;
  setConstellationMessageId: (msgId: string | null) => void;
  setCommandPaletteOpen: (open: boolean) => void;
  setTheme: (pref: ThemePreference) => void;
}

function readStoredTheme(): ThemePreference {
  try {
    const val = localStorage.getItem("color-scheme");
    if (val === "light" || val === "dark") return val;
  } catch {
    // ignore
  }
  return "system";
}

export function applyThemePreference(pref: ThemePreference): void {
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (pref === "system") {
    try {
      localStorage.removeItem("color-scheme");
    } catch {
      // ignore
    }
    if (meta) meta.setAttribute("content", "light dark");
  } else {
    try {
      localStorage.setItem("color-scheme", pref);
    } catch {
      // ignore
    }
    if (meta) meta.setAttribute("content", pref);
  }
}

export const useAppStore = create<AppState>((set) => ({
  user: null,
  workspaces: [],
  activeWorkspaceId: null,
  activeView: "ask",
  sidebarCollapsed: false,
  activeConversationId: null,
  scopedDocumentIds: [],
  evidenceDrawer: null,
  constellationMessageId: null,
  commandPaletteOpen: false,
  theme: readStoredTheme(),

  setAuth: (user, workspaces) =>
    set((state) => ({
      user,
      workspaces,
      activeWorkspaceId:
        state.activeWorkspaceId && workspaces.some((w) => w.id === state.activeWorkspaceId)
          ? state.activeWorkspaceId
          : workspaces[0]?.id ?? null,
      ...(user === null
        ? { activeConversationId: null, scopedDocumentIds: [], evidenceDrawer: null, constellationMessageId: null }
        : {}),
    })),
  setActiveWorkspaceId: (id) =>
    set({
      activeWorkspaceId: id,
      activeConversationId: null,
      scopedDocumentIds: [],
      evidenceDrawer: null,
      constellationMessageId: null,
    }),
  setActiveView: (activeView) => set({ activeView }),
  toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
  setActiveConversationId: (activeConversationId) => set({ activeConversationId }),
  setScopedDocumentIds: (scopedDocumentIds) => set({ scopedDocumentIds }),
  openEvidenceDrawer: (evidenceDrawer) => set({ evidenceDrawer }),
  closeEvidenceDrawer: () => set({ evidenceDrawer: null }),
  setConstellationMessageId: (constellationMessageId) => set({ constellationMessageId }),
  setCommandPaletteOpen: (commandPaletteOpen) => set({ commandPaletteOpen }),
  setTheme: (theme) => {
    applyThemePreference(theme);
    set({ theme });
  },
}));

