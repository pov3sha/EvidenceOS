import React, { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, KeyRound, Monitor, Moon, Plus, Server, Sun, Trash2, Users, X } from "lucide-react";
import { apiFetch, streamSSE } from "@/lib/api/client";
import { useAppStore, type ThemePreference, type UserSummary, type WorkspaceSummary } from "@/lib/store";

interface ModelInfo {
  name: string;
  digest: string;
  size_bytes: number;
  capabilities: string[];
  is_chat: boolean;
  is_embedding: boolean;
  is_reranker: boolean;
  is_decision: boolean;
  is_vision: boolean;
}

function ensureOption(list: ModelInfo[], currentVal?: string): string[] {
  const names = list.map((m) => m.name);
  if (currentVal && !names.includes(currentVal)) {
    return [currentVal, ...names];
  }
  return names;
}

export const SettingsView: React.FC = () => {
  const workspaceId = useAppStore((s) => s.activeWorkspaceId);
  const workspaces = useAppStore((s) => s.workspaces);
  const user = useAppStore((s) => s.user);
  const theme = useAppStore((s) => s.theme);
  const setTheme = useAppStore((s) => s.setTheme);
  const setAuth = useAppStore((s) => s.setAuth);
  const setActiveWorkspaceId = useAppStore((s) => s.setActiveWorkspaceId);
  const qc = useQueryClient();

  const currentWs = workspaces.find((w) => w.id === workspaceId);
  const isAdmin = currentWs?.role === "owner" || currentWs?.role === "admin";
  const isOwner = currentWs?.role === "owner";

  const [pullName, setPullName] = useState("");
  const [pulling, setPulling] = useState(false);
  const [pullStatus, setPullStatus] = useState<string | null>(null);
  const [saveNotice, setSaveNotice] = useState<{ kind: "info" | "error"; text: string } | null>(null);
  const [wsNotice, setWsNotice] = useState<{ kind: "info" | "error"; text: string } | null>(null);
  const [pwNotice, setPwNotice] = useState<{ kind: "info" | "error"; text: string } | null>(null);

  const [newWsName, setNewWsName] = useState("");
  const [creatingWs, setCreatingWs] = useState(false);
  const [memberEmail, setMemberEmail] = useState("");
  const [memberPw, setMemberPw] = useState("");
  const [memberRole, setMemberRole] = useState("viewer");
  const [addingMember, setAddingMember] = useState(false);
  const [busyMemberId, setBusyMemberId] = useState<string | null>(null);

  const [currentPw, setCurrentPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [changingPw, setChangingPw] = useState(false);

  const modelsQuery = useQuery({
    queryKey: ["models"],
    queryFn: () =>
      apiFetch<{
        ollama: { healthy: boolean; version?: string; base_url: string; no_cloud_enforced: boolean; loaded_models: string[]; error?: string };
        hardware: { os: string; arch: string; cpu_cores: number; ram_gb: number; free_disk_gb: number; tier: string; recommended: Record<string, string> };
        models: ModelInfo[];
      }>("/models"),
  });

  const settingsQuery = useQuery({
    queryKey: ["settings", workspaceId],
    queryFn: () =>
      apiFetch<{
        active_index_version: number;
        active_embedding_model: string;
        model_roles: Record<string, string>;
      }>(`/settings?workspace_id=${workspaceId}`),
    enabled: Boolean(workspaceId),
  });

  const membersQuery = useQuery({
    queryKey: ["members", workspaceId],
    queryFn: () =>
      apiFetch<{ items: Array<{ user_id: string; email: string; display_name: string; role: string }> }>(
        `/workspaces/${workspaceId}/members`
      ),
    enabled: Boolean(workspaceId),
  });

  const diagQuery = useQuery({
    queryKey: ["diagnostics", workspaceId],
    queryFn: () =>
      apiFetch<{
        queue_depth: Record<string, number>;
        avg_first_stage_ms: number;
        avg_rerank_ms: number;
        recent_errors: Array<{ job_id: string; job_type: string; status: string; error_message?: string }>;
      }>(`/settings/diagnostics?workspace_id=${workspaceId}`),
    enabled: Boolean(workspaceId && isAdmin),
  });

  const models = modelsQuery.data?.models || [];
  const roles = settingsQuery.data?.model_roles || {};
  const chatOptions = ensureOption(models.filter((m) => m.is_chat), roles.chat_model);
  const verifierOptions = ensureOption(models.filter((m) => m.is_chat), roles.verifier_model);
  const embedOptions = ensureOption(models.filter((m) => m.is_embedding), roles.embedding_model);
  const rerankOptions = ensureOption(models.filter((m) => m.is_reranker || m.is_decision), roles.reranker_model);

  async function updateRole(field: string, value: string) {
    if (!workspaceId || !value) return;
    setSaveNotice(null);
    try {
      const res = await apiFetch<{ reindex_job_id?: string | null }>("/settings", {
        method: "PUT",
        body: JSON.stringify({ workspace_id: workspaceId, [field]: value }),
      });
      setSaveNotice({
        kind: "info",
        text: res.reindex_job_id
          ? "Embedding model changed — atomic versioned re-index queued in background."
          : `Updated ${field.replace("_", " ")} to ${value}.`,
      });
      qc.invalidateQueries({ queryKey: ["settings", workspaceId] });
    } catch (err) {
      setSaveNotice({ kind: "error", text: err instanceof Error ? err.message : "Failed to update setting." });
    }
  }

  async function handlePullModel(e: React.FormEvent) {
    e.preventDefault();
    const target = pullName.trim();
    if (!target || pulling) return;
    setPulling(true);
    setPullStatus(`Pulling ${target}…`);
    try {
      await streamSSE("/models/pull", { name: target }, (ev) => {
        if (ev.event === "progress") {
          const st = String(ev.data.status || "");
          const comp = Number(ev.data.completed || 0);
          const tot = Number(ev.data.total || 0);
          const pct = tot > 0 ? ` (${Math.round((comp / tot) * 100)}%)` : "";
          setPullStatus(`${st}${pct}`);
        } else if (ev.event === "done") {
          setPullStatus(`Installed ${target} locally.`);
          setPullName("");
          qc.invalidateQueries({ queryKey: ["models"] });
        } else if (ev.event === "error") {
          setPullStatus(`Error: ${String(ev.data.error || "pull failed")}`);
        }
      });
    } catch (err) {
      setPullStatus(err instanceof Error ? err.message : "Pull failed.");
    } finally {
      setPulling(false);
    }
  }

  async function handleCreateWorkspace(e: React.FormEvent) {
    e.preventDefault();
    if (!newWsName.trim() || creatingWs) return;
    setCreatingWs(true);
    setWsNotice(null);
    try {
      const created = await apiFetch<{ id: string; name: string }>("/workspaces", {
        method: "POST",
        body: JSON.stringify({ name: newWsName.trim() }),
      });
      setNewWsName("");
      const me = await apiFetch<{ user: UserSummary; workspaces: WorkspaceSummary[] }>("/auth/me");
      setAuth(me.user, me.workspaces);
      setActiveWorkspaceId(created.id);
      setWsNotice({ kind: "info", text: `Created and switched to workspace "${created.name}".` });
    } catch (err) {
      setWsNotice({ kind: "error", text: err instanceof Error ? err.message : "Failed to create workspace." });
    } finally {
      setCreatingWs(false);
    }
  }

  async function handleAddMember(e: React.FormEvent) {
    e.preventDefault();
    if (!workspaceId || !memberEmail.trim() || addingMember) return;
    setAddingMember(true);
    setWsNotice(null);
    try {
      await apiFetch(`/workspaces/${workspaceId}/members`, {
        method: "POST",
        body: JSON.stringify({
          email: memberEmail.trim(),
          password: memberPw.trim() || undefined,
          role: memberRole,
        }),
      });
      setWsNotice({ kind: "info", text: `Added ${memberEmail.trim()} as ${memberRole}.` });
      setMemberEmail("");
      setMemberPw("");
      qc.invalidateQueries({ queryKey: ["members", workspaceId] });
    } catch (err) {
      setWsNotice({ kind: "error", text: err instanceof Error ? err.message : "Failed to add member." });
    } finally {
      setAddingMember(false);
    }
  }

  async function handleUpdateMemberRole(targetUserId: string, role: string) {
    if (!workspaceId) return;
    setBusyMemberId(targetUserId);
    setWsNotice(null);
    try {
      await apiFetch(`/workspaces/${workspaceId}/members/${targetUserId}`, {
        method: "PATCH",
        body: JSON.stringify({ role }),
      });
      setWsNotice({ kind: "info", text: `Updated member role to ${role}.` });
      qc.invalidateQueries({ queryKey: ["members", workspaceId] });
    } catch (err) {
      setWsNotice({ kind: "error", text: err instanceof Error ? err.message : "Failed to update role." });
    } finally {
      setBusyMemberId(null);
    }
  }

  async function handleRemoveMember(targetUserId: string, email: string) {
    if (!workspaceId || !window.confirm(`Remove ${email} from this workspace?`)) return;
    setBusyMemberId(targetUserId);
    setWsNotice(null);
    try {
      await apiFetch(`/workspaces/${workspaceId}/members/${targetUserId}`, { method: "DELETE" });
      setWsNotice({ kind: "info", text: `Removed ${email} from workspace.` });
      qc.invalidateQueries({ queryKey: ["members", workspaceId] });
    } catch (err) {
      setWsNotice({ kind: "error", text: err instanceof Error ? err.message : "Failed to remove member." });
    } finally {
      setBusyMemberId(null);
    }
  }

  async function handleChangePassword(e: React.FormEvent) {
    e.preventDefault();
    if (!currentPw || newPw.length < 10 || changingPw) return;
    setChangingPw(true);
    setPwNotice(null);
    try {
      await apiFetch("/auth/change-password", {
        method: "POST",
        body: JSON.stringify({ current_password: currentPw, new_password: newPw }),
      });
      setCurrentPw("");
      setNewPw("");
      setPwNotice({ kind: "info", text: "Password updated." });
    } catch (err) {
      setPwNotice({ kind: "error", text: err instanceof Error ? err.message : "Failed to update password." });
    } finally {
      setChangingPw(false);
    }
  }

  const ollama = modelsQuery.data?.ollama;
  const hw = modelsQuery.data?.hardware;

  return (
    <div className="h-full overflow-y-auto px-4 sm:px-8 py-8">
      <div className="max-w-3xl mx-auto space-y-8">
        <div className="border-b border-[var(--border)] pb-4">
          <h1 className="font-reading text-2xl font-medium m-0">Settings</h1>
          <p className="text-sm text-[var(--ink-muted)] mt-1 m-0">
            Local Ollama runtime, model role assignments, workspaces, appearance, and diagnostics.
          </p>
        </div>

        {/* Appearance (3-state theme control per modern-web-guidance) */}
        <section className="space-y-2.5">
          <h2 className="text-sm font-medium m-0">Appearance</h2>
          <div className="flex flex-wrap gap-2">
            {(
              [
                ["system", "System", Monitor],
                ["light", "Light (Paper)", Sun],
                ["dark", "Dark (Charcoal)", Moon],
              ] as Array<[ThemePreference, string, React.ElementType]>
            ).map(([val, label, Icon]) => (
              <button
                key={val}
                type="button"
                onClick={() => setTheme(val)}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs rounded border cursor-pointer rr-transition ${
                  theme === val
                    ? "bg-[var(--charcoal)] text-[#f6f3ee] border-[var(--charcoal)]"
                    : "bg-[var(--paper-elevated)] border-[var(--border)] text-[var(--ink-muted)] hover:text-[var(--ink)]"
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                {label}
              </button>
            ))}
          </div>
        </section>

        {/* Local Ollama Health & Hardware Tier */}
        <section className="p-4 rounded-lg border border-[var(--border)] bg-[var(--paper-elevated)] space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Server className="w-4 h-4 text-[var(--ochre)]" />
              <h2 className="text-sm font-medium m-0">Local Ollama Runtime</h2>
            </div>
            <span
              className={`text-xs px-2 py-0.5 rounded border ${
                ollama?.healthy
                  ? "bg-[var(--sage-bg)] text-[var(--sage)] border-[var(--sage)]/30"
                  : "bg-[var(--oxblood-bg)] text-[var(--oxblood)] border-[var(--oxblood)]/30"
              }`}
            >
              {modelsQuery.isLoading ? "Checking…" : ollama?.healthy ? `Healthy · v${ollama.version}` : "Unavailable"}
            </span>
          </div>
          {hw && (
            <div className="text-xs text-[var(--ink-muted)] font-mono-code">
              Hardware Tier {hw.tier} · {hw.os} {hw.arch} · {hw.cpu_cores} cores · {hw.ram_gb} GiB RAM · {hw.free_disk_gb} GiB free · OLLAMA_NO_CLOUD=1
            </div>
          )}
          {saveNotice && (
            <div
              role={saveNotice.kind === "error" ? "alert" : "status"}
              className={`p-2.5 rounded text-xs flex items-center justify-between ${
                saveNotice.kind === "error"
                  ? "bg-[var(--oxblood-bg)] text-[var(--oxblood)]"
                  : "bg-[var(--ochre-bg)] text-[var(--ink)]"
              }`}
            >
              <span>{saveNotice.text}</span>
              <button type="button" onClick={() => setSaveNotice(null)} aria-label="Dismiss" className="cursor-pointer">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}

          {/* Role assignment */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2 text-xs">
            <label className="space-y-1 block">
              <span className="text-[var(--ink-muted)]">Generator (Chat &amp; SQL)</span>
              <select
                disabled={!isAdmin}
                value={roles.chat_model || ""}
                onChange={(e) => updateRole("chat_model", e.target.value)}
                className="w-full px-2.5 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
              >
                {chatOptions.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1 block">
              <span className="text-[var(--ink-muted)]">Independent Verifier / OCR</span>
              <select
                disabled={!isAdmin}
                value={roles.verifier_model || ""}
                onChange={(e) => updateRole("verifier_model", e.target.value)}
                className="w-full px-2.5 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
              >
                {verifierOptions.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1 block">
              <span className="text-[var(--ink-muted)]">
                Embedding (v{settingsQuery.data?.active_index_version ?? 1})
              </span>
              <select
                disabled={!isAdmin}
                value={roles.embedding_model || ""}
                onChange={(e) => updateRole("embedding_model", e.target.value)}
                className="w-full px-2.5 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
              >
                {embedOptions.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1 block">
              <span className="text-[var(--ink-muted)]">Cross-Encoder Reranker</span>
              <select
                disabled={!isAdmin}
                value={roles.reranker_model || ""}
                onChange={(e) => updateRole("reranker_model", e.target.value)}
                className="w-full px-2.5 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
              >
                {rerankOptions.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {/* Pull local model */}
          {user?.is_system_owner && (
            <form onSubmit={handlePullModel} className="pt-3 border-t border-[var(--border)] flex gap-2">
              <input
                type="text"
                placeholder="Pull local Ollama model tag (e.g., gemma4:e4b)…"
                value={pullName}
                onChange={(e) => setPullName(e.target.value)}
                disabled={pulling}
                className="flex-1 px-2.5 py-1.5 text-xs rounded border border-[var(--border-strong)] bg-[var(--paper)]"
              />
              <button
                type="submit"
                disabled={pulling || !pullName.trim()}
                className="inline-flex items-center gap-1 px-3 py-1.5 text-xs rounded bg-[var(--charcoal)] text-[#f6f3ee] disabled:opacity-50 cursor-pointer"
              >
                <Download className="w-3.5 h-3.5" /> {pulling ? "Pulling…" : "Pull"}
              </button>
            </form>
          )}
          {pullStatus && <div className="text-xs font-mono-code text-[var(--ochre)]">{pullStatus}</div>}
        </section>

        {/* Workspaces & Members */}
        <section className="p-4 rounded-lg border border-[var(--border)] bg-[var(--paper-elevated)] space-y-4">
          <div className="flex items-center gap-2">
            <Users className="w-4 h-4 text-[var(--ochre)]" />
            <h2 className="text-sm font-medium m-0">Workspaces &amp; Members</h2>
          </div>

          {wsNotice && (
            <div
              role={wsNotice.kind === "error" ? "alert" : "status"}
              className={`p-2.5 rounded text-xs flex items-center justify-between ${
                wsNotice.kind === "error"
                  ? "bg-[var(--oxblood-bg)] text-[var(--oxblood)]"
                  : "bg-[var(--ochre-bg)] text-[var(--ink)]"
              }`}
            >
              <span>{wsNotice.text}</span>
              <button type="button" onClick={() => setWsNotice(null)} aria-label="Dismiss" className="cursor-pointer">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}

          <form onSubmit={handleCreateWorkspace} className="flex gap-2">
            <input
              type="text"
              placeholder="New isolated workspace name…"
              value={newWsName}
              onChange={(e) => setNewWsName(e.target.value)}
              className="flex-1 px-2.5 py-1.5 text-xs rounded border border-[var(--border-strong)] bg-[var(--paper)]"
            />
            <button
              type="submit"
              disabled={creatingWs || !newWsName.trim()}
              className="inline-flex items-center gap-1 px-3 py-1.5 text-xs rounded border border-[var(--border-strong)] hover:bg-[var(--paper-sunken)] disabled:opacity-50 cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" /> {creatingWs ? "Creating…" : "Create Workspace"}
            </button>
          </form>

          <div className="divide-y divide-[var(--border)] border border-[var(--border)] rounded">
            {(membersQuery.data?.items || []).map((m) => {
              const isSelf = m.user_id === user?.id;
              const canModify = isAdmin && !isSelf && (m.role !== "owner" || isOwner);
              return (
                <div key={m.user_id} className="px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span>
                    <span className="font-medium">{m.display_name}</span>{" "}
                    <span className="text-[var(--ink-muted)]">({m.email})</span>
                  </span>
                  <div className="flex items-center gap-2">
                    {canModify ? (
                      <>
                        <select
                          aria-label={`Role for ${m.email}`}
                          disabled={busyMemberId === m.user_id}
                          value={m.role}
                          onChange={(e) => handleUpdateMemberRole(m.user_id, e.target.value)}
                          className="px-2 py-0.5 rounded bg-[var(--paper)] border border-[var(--border-strong)] text-xs cursor-pointer"
                        >
                          <option value="viewer">viewer</option>
                          <option value="editor">editor</option>
                          <option value="admin">admin</option>
                          {isOwner && <option value="owner">owner</option>}
                        </select>
                        <button
                          type="button"
                          disabled={busyMemberId === m.user_id}
                          onClick={() => handleRemoveMember(m.user_id, m.email)}
                          aria-label={`Remove ${m.email}`}
                          className="p-1 rounded text-[var(--ink-muted)] hover:text-[var(--oxblood)] hover:bg-[var(--oxblood-bg)] cursor-pointer"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </>
                    ) : (
                      <span className="px-2 py-0.5 rounded bg-[var(--paper-sunken)] border border-[var(--border)] uppercase text-[10px]">
                        {m.role}
                      </span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          {isAdmin && (
            <form onSubmit={handleAddMember} className="grid grid-cols-1 sm:grid-cols-4 gap-2 text-xs">
              <input
                type="email"
                required
                placeholder="member@company.com"
                value={memberEmail}
                onChange={(e) => setMemberEmail(e.target.value)}
                className="px-2.5 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
              />
              <input
                type="password"
                minLength={10}
                placeholder="Initial password (min 10 chars)"
                value={memberPw}
                onChange={(e) => setMemberPw(e.target.value)}
                className="px-2.5 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
              />
              <select
                value={memberRole}
                onChange={(e) => setMemberRole(e.target.value)}
                className="px-2.5 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
              >
                <option value="viewer">viewer</option>
                <option value="editor">editor</option>
                <option value="admin">admin</option>
              </select>
              <button
                type="submit"
                disabled={addingMember}
                className="px-3 py-1.5 rounded bg-[var(--charcoal)] text-[#f6f3ee] disabled:opacity-50 cursor-pointer"
              >
                {addingMember ? "Adding…" : "Add Member"}
              </button>
            </form>
          )}
        </section>

        {/* Account Password */}
        <section className="p-4 rounded-lg border border-[var(--border)] bg-[var(--paper-elevated)] space-y-3">
          <div className="flex items-center gap-2">
            <KeyRound className="w-4 h-4 text-[var(--ochre)]" />
            <h2 className="text-sm font-medium m-0">Change Password</h2>
          </div>
          {pwNotice && (
            <div
              role={pwNotice.kind === "error" ? "alert" : "status"}
              className={`p-2.5 rounded text-xs ${
                pwNotice.kind === "error"
                  ? "bg-[var(--oxblood-bg)] text-[var(--oxblood)]"
                  : "bg-[var(--sage-bg)] text-[var(--sage)]"
              }`}
            >
              {pwNotice.text}
            </div>
          )}
          <form onSubmit={handleChangePassword} className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs">
            <input
              type="password"
              required
              autoComplete="current-password"
              placeholder="Current password"
              value={currentPw}
              onChange={(e) => setCurrentPw(e.target.value)}
              className="px-2.5 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
            />
            <input
              type="password"
              required
              minLength={10}
              autoComplete="new-password"
              placeholder="New password (min 10 chars)"
              value={newPw}
              onChange={(e) => setNewPw(e.target.value)}
              className="px-2.5 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
            />
            <button
              type="submit"
              disabled={changingPw || !currentPw || newPw.length < 10}
              className="px-3 py-1.5 rounded bg-[var(--charcoal)] text-[#f6f3ee] disabled:opacity-50 cursor-pointer"
            >
              {changingPw ? "Updating…" : "Update Password"}
            </button>
          </form>
        </section>

        {/* Admin-only diagnostics */}
        {isAdmin && diagQuery.data && (
          <section className="p-4 rounded-lg border border-[var(--border)] bg-[var(--paper-elevated)] space-y-2 text-xs">
            <h2 className="text-sm font-medium m-0">Operational Diagnostics (Admin)</h2>
            <div className="font-mono-code text-[var(--ink-muted)] flex flex-wrap gap-4">
              <span>Avg First-Stage Retrieval: {diagQuery.data.avg_first_stage_ms} ms</span>
              <span>Avg Rerank: {diagQuery.data.avg_rerank_ms} ms</span>
              <span>Jobs: {JSON.stringify(diagQuery.data.queue_depth)}</span>
            </div>
            {diagQuery.data.recent_errors.length > 0 && (
              <div className="pt-2 space-y-1 text-[var(--oxblood)]">
                {diagQuery.data.recent_errors.map((e) => (
                  <div key={e.job_id} className="font-mono-code">
                    [{e.job_type}] {e.status}: {e.error_message}
                  </div>
                ))}
              </div>
            )}
          </section>
        )}
      </div>
    </div>
  );
};
