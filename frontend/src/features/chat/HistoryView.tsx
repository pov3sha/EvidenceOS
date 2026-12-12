import React, { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, MessageSquare, Pencil, Search, Trash2, X } from "lucide-react";
import { apiFetch } from "@/lib/api/client";
import { useAppStore } from "@/lib/store";

export const HistoryView: React.FC = () => {
  const workspaceId = useAppStore((s) => s.activeWorkspaceId);
  const activeConversationId = useAppStore((s) => s.activeConversationId);
  const setActiveConversationId = useAppStore((s) => s.setActiveConversationId);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const query = useQuery({
    queryKey: ["conversations", workspaceId, search],
    queryFn: () =>
      apiFetch<{ items: Array<{ id: string; title: string; updated_at: string }> }>(
        `/workspaces/${workspaceId}/conversations${search.trim() ? `?q=${encodeURIComponent(search.trim())}` : ""}`
      ),
    enabled: Boolean(workspaceId),
  });

  async function handleDelete(id: string) {
    if (!workspaceId) return;
    setBusyId(id);
    setError(null);
    try {
      await apiFetch(`/workspaces/${workspaceId}/conversations/${id}`, { method: "DELETE" });
      if (activeConversationId === id) {
        setActiveConversationId(null);
      }
      qc.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete conversation.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleRename(id: string) {
    if (!workspaceId || !editTitle.trim()) return;
    setBusyId(id);
    setError(null);
    try {
      await apiFetch(`/workspaces/${workspaceId}/conversations/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ title: editTitle.trim() }),
      });
      setEditingId(null);
      setEditTitle("");
      qc.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to rename conversation.");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="h-full overflow-y-auto px-4 sm:px-8 py-8">
      <div className="max-w-3xl mx-auto space-y-6">
        <div className="border-b border-[var(--border)] pb-4">
          <h1 className="font-reading text-2xl font-medium m-0">History</h1>
          <p className="text-sm text-[var(--ink-muted)] mt-1 m-0">
            Persisted workspace conversations. Permissions are re-checked on every turn.
          </p>
        </div>

        {error && (
          <div
            role="alert"
            className="p-3 rounded border border-[var(--oxblood)]/40 bg-[var(--oxblood-bg)] text-[var(--oxblood)] text-sm flex items-center justify-between"
          >
            <span>{error}</span>
            <button type="button" onClick={() => setError(null)} aria-label="Dismiss error" className="cursor-pointer">
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        <div className="flex items-center gap-2 px-3 py-2 rounded-md border border-[var(--border-strong)] bg-[var(--paper-elevated)]">
          <Search className="w-4 h-4 text-[var(--ink-muted)]" />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search conversation titles…"
            className="w-full bg-transparent text-sm outline-none"
          />
        </div>

        <div className="divide-y divide-[var(--border)] border border-[var(--border)] rounded-lg bg-[var(--paper-elevated)]">
          {query.isLoading ? (
            <div className="p-8 text-center text-sm text-[var(--ink-muted)]">Loading history…</div>
          ) : (query.data?.items || []).length === 0 ? (
            <div className="p-8 text-center text-sm text-[var(--ink-muted)]">No conversations found.</div>
          ) : (
            (query.data?.items || []).map((c) => (
              <div key={c.id} className="px-4 py-3 flex items-center justify-between gap-3 hover:bg-[var(--paper-sunken)]/50">
                {editingId === c.id ? (
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      handleRename(c.id);
                    }}
                    className="flex-1 flex items-center gap-2 min-w-0"
                  >
                    <input
                      type="text"
                      autoFocus
                      value={editTitle}
                      onChange={(e) => setEditTitle(e.target.value)}
                      className="flex-1 px-2.5 py-1 text-sm rounded border border-[var(--border-strong)] bg-[var(--paper)]"
                    />
                    <button
                      type="submit"
                      disabled={busyId === c.id || !editTitle.trim()}
                      aria-label="Save title"
                      className="p-1.5 rounded text-[var(--sage)] hover:bg-[var(--sage-bg)] cursor-pointer"
                    >
                      <Check className="w-4 h-4" />
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditingId(null)}
                      aria-label="Cancel rename"
                      className="p-1.5 rounded text-[var(--ink-muted)] hover:bg-[var(--paper-sunken)] cursor-pointer"
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </form>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => {
                        setActiveConversationId(c.id);
                        setActiveView("ask");
                      }}
                      className="flex-1 flex items-center gap-3 text-left cursor-pointer min-w-0"
                    >
                      <MessageSquare className="w-4 h-4 text-[var(--ochre)] shrink-0" />
                      <div className="min-w-0">
                        <div className="text-sm font-medium truncate">{c.title}</div>
                        <div className="text-xs text-[var(--ink-muted)]">
                          {new Date(c.updated_at).toLocaleString()}
                        </div>
                      </div>
                    </button>
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        disabled={busyId === c.id}
                        onClick={() => {
                          setEditingId(c.id);
                          setEditTitle(c.title);
                        }}
                        aria-label={`Rename conversation ${c.title}`}
                        className="p-1.5 rounded text-[var(--ink-muted)] hover:text-[var(--ink)] hover:bg-[var(--paper-sunken)] cursor-pointer"
                      >
                        <Pencil className="w-3.5 h-3.5" />
                      </button>
                      <button
                        type="button"
                        disabled={busyId === c.id}
                        onClick={() => handleDelete(c.id)}
                        aria-label={`Delete conversation ${c.title}`}
                        className="p-1.5 rounded text-[var(--ink-muted)] hover:text-[var(--oxblood)] hover:bg-[var(--oxblood-bg)] disabled:opacity-40 cursor-pointer"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    </div>
                  </>
                )}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
};
