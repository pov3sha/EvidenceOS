import React, { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Database,
  FileText,
  RefreshCw,
  RotateCcw,
  Search,
  Trash2,
  Upload,
  X,
  XCircle,
} from "lucide-react";
import { apiFetch } from "@/lib/api/client";
import { useAppStore } from "@/lib/store";

interface DocItem {
  id: string;
  title: string;
  department?: string | null;
  jurisdiction?: string | null;
  owner_name?: string | null;
  current_version_id?: string | null;
  status: string;
  error_message?: string | null;
  mime_type?: string | null;
  size_bytes: number;
  page_count?: number | null;
  ocr_used: boolean;
  effective_date?: string | null;
  version_count: number;
  versions: Array<{
    id: string;
    version_number: number;
    filename: string;
    status: string;
    error_message?: string | null;
    is_current: boolean;
    effective_date?: string | null;
    created_at: string;
  }>;
}

interface ConflictItem {
  id: string;
  classification: string;
  status: string;
  detection_method: string;
  summary: string;
  preference_reason?: string | null;
  side_a: { document_title: string; version_number: number; effective_date?: string | null; quote: string };
  side_b: { document_title: string; version_number: number; effective_date?: string | null; quote: string };
}

interface DatasetItem {
  id: string;
  name: string;
  description?: string | null;
  view_name: string;
  row_count: number;
  columns: Array<{ column_name: string; display_name: string; data_type: string; description?: string | null }>;
}

export const LibraryView: React.FC = () => {
  const workspaceId = useAppStore((s) => s.activeWorkspaceId);
  const workspaces = useAppStore((s) => s.workspaces);
  const currentWs = workspaces.find((w) => w.id === workspaceId);
  const canEdit = currentWs ? ["owner", "admin", "editor"].includes(currentWs.role) : false;
  const canDelete = currentWs ? ["owner", "admin"].includes(currentWs.role) : false;

  const qc = useQueryClient();
  const [tab, setTab] = useState<"documents" | "conflicts" | "datasets">("documents");
  const [title, setTitle] = useState("");
  const [department, setDepartment] = useState("");
  const [jurisdiction, setJurisdiction] = useState("");
  const [effectiveDate, setEffectiveDate] = useState("");
  const [uploading, setUploading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [scanningConflicts, setScanningConflicts] = useState(false);
  const [notice, setNotice] = useState<{ kind: "info" | "error"; text: string } | null>(null);
  const [reviewNotes, setReviewNotes] = useState<Record<string, string>>({});
  const [dsName, setDsName] = useState("");
  const [dsDesc, setDsDesc] = useState("");
  const [previewDoc, setPreviewDoc] = useState<{ title: string; version: number; text: string } | null>(null);
  const docFileRef = useRef<HTMLInputElement | null>(null);
  const dsFileRef = useRef<HTMLInputElement | null>(null);

  const docsQuery = useQuery({
    queryKey: ["documents", workspaceId],
    queryFn: () => apiFetch<{ items: DocItem[]; total: number }>(`/workspaces/${workspaceId}/documents`),
    enabled: Boolean(workspaceId),
    refetchInterval: 4000,
  });

  const conflictsQuery = useQuery({
    queryKey: ["conflicts", workspaceId],
    queryFn: () => apiFetch<{ items: ConflictItem[] }>(`/workspaces/${workspaceId}/conflicts`),
    enabled: Boolean(workspaceId),
    refetchInterval: tab === "conflicts" ? 6000 : false,
  });

  const datasetsQuery = useQuery({
    queryKey: ["datasets", workspaceId],
    queryFn: () => apiFetch<{ items: DatasetItem[] }>(`/workspaces/${workspaceId}/datasets`),
    enabled: Boolean(workspaceId),
  });

  async function handleDocUpload(e: React.FormEvent) {
    e.preventDefault();
    const file = docFileRef.current?.files?.[0];
    if (!file || !workspaceId) return;
    setUploading(true);
    setNotice(null);
    const form = new FormData();
    form.append("file", file);
    if (title.trim()) form.append("title", title.trim());
    if (department.trim()) form.append("department", department.trim());
    if (jurisdiction.trim()) form.append("jurisdiction", jurisdiction.trim());
    if (effectiveDate) form.append("effective_date", effectiveDate);
    try {
      const res = await apiFetch<{ title: string; deduplicated: boolean }>(`/workspaces/${workspaceId}/documents`, {
        method: "POST",
        body: form,
      });
      setNotice({
        kind: "info",
        text: res.deduplicated
          ? `"${res.title}" already exists (SHA-256 deduplicated).`
          : `Uploaded "${res.title}". Background indexing queued.`,
      });
      setTitle("");
      setDepartment("");
      setJurisdiction("");
      setEffectiveDate("");
      if (docFileRef.current) docFileRef.current.value = "";
      qc.invalidateQueries({ queryKey: ["documents", workspaceId] });
      qc.invalidateQueries({ queryKey: ["suggestions", workspaceId] });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Upload failed." });
    } finally {
      setUploading(false);
    }
  }

  async function handleDatasetUpload(e: React.FormEvent) {
    e.preventDefault();
    const file = dsFileRef.current?.files?.[0];
    if (!file || !workspaceId || !dsName.trim()) return;
    setUploading(true);
    setNotice(null);
    const form = new FormData();
    form.append("file", file);
    form.append("name", dsName.trim());
    if (dsDesc.trim()) form.append("description", dsDesc.trim());
    try {
      const res = await apiFetch<{ name: string; row_count: number }>(`/workspaces/${workspaceId}/datasets`, {
        method: "POST",
        body: form,
      });
      setNotice({
        kind: "info",
        text: `Dataset "${res.name}" ingested (${res.row_count} rows) with FORCE ROW LEVEL SECURITY.`,
      });
      setDsName("");
      setDsDesc("");
      if (dsFileRef.current) dsFileRef.current.value = "";
      qc.invalidateQueries({ queryKey: ["datasets", workspaceId] });
      qc.invalidateQueries({ queryKey: ["suggestions", workspaceId] });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Dataset upload failed." });
    } finally {
      setUploading(false);
    }
  }

  async function handleDeleteDoc(docId: string, docTitle: string) {
    if (
      !workspaceId ||
      !window.confirm(`Permanently hard-delete "${docTitle}", its versions, chunks, and vectors?`)
    ) {
      return;
    }
    setBusyId(docId);
    setNotice(null);
    try {
      await apiFetch(`/workspaces/${workspaceId}/documents/${docId}`, { method: "DELETE" });
      setNotice({ kind: "info", text: `Hard-deleted "${docTitle}".` });
      qc.invalidateQueries({ queryKey: ["documents", workspaceId] });
      qc.invalidateQueries({ queryKey: ["suggestions", workspaceId] });
      qc.invalidateQueries({ queryKey: ["conflicts", workspaceId] });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Delete failed." });
    } finally {
      setBusyId(null);
    }
  }

  async function handleRetryVersion(docId: string, verId: string) {
    if (!workspaceId) return;
    setBusyId(docId);
    setNotice(null);
    try {
      await apiFetch(`/workspaces/${workspaceId}/documents/${docId}/versions/${verId}/retry`, { method: "POST" });
      setNotice({ kind: "info", text: "Re-queued document version for background indexing." });
      qc.invalidateQueries({ queryKey: ["documents", workspaceId] });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Retry failed." });
    } finally {
      setBusyId(null);
    }
  }

  async function handlePreviewDoc(doc: DocItem) {
    if (!workspaceId || !doc.current_version_id) return;
    setBusyId(doc.id);
    setNotice(null);
    try {
      const res = await apiFetch<{ title: string; version_number: number; canonical_text: string }>(
        `/workspaces/${workspaceId}/documents/${doc.id}/versions/${doc.current_version_id}/content`
      );
      setPreviewDoc({
        title: res.title,
        version: res.version_number,
        text: res.canonical_text || "(No extracted text yet.)",
      });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Failed to load document content." });
    } finally {
      setBusyId(null);
    }
  }

  async function handleConflictAction(
    conflictId: string,
    action: "confirm" | "dismiss" | "resolve" | "reopen"
  ) {
    if (!workspaceId) return;
    setBusyId(conflictId);
    setNotice(null);
    try {
      await apiFetch(`/workspaces/${workspaceId}/conflicts/${conflictId}/review`, {
        method: "POST",
        body: JSON.stringify({ action, note: reviewNotes[conflictId]?.trim() || undefined }),
      });
      setReviewNotes((prev) => ({ ...prev, [conflictId]: "" }));
      setNotice({ kind: "info", text: `Conflict marked "${action}" (audited).` });
      qc.invalidateQueries({ queryKey: ["conflicts", workspaceId] });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Conflict review failed." });
    } finally {
      setBusyId(null);
    }
  }

  async function handleScanConflicts() {
    if (!workspaceId) return;
    setScanningConflicts(true);
    setNotice(null);
    try {
      const res = await apiFetch<{ queued: number }>(`/workspaces/${workspaceId}/conflicts/scan`, {
        method: "POST",
      });
      setNotice({
        kind: "info",
        text:
          res.queued > 0
            ? `Queued background conflict scan across ${res.queued} indexed document${res.queued === 1 ? "" : "s"}.`
            : "No ready documents available to scan.",
      });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Failed to queue conflict scan." });
    } finally {
      setScanningConflicts(false);
    }
  }

  const openConflictsCount = (conflictsQuery.data?.items || []).filter((c) => c.status === "open").length;

  return (
    <div className="h-full overflow-y-auto px-4 sm:px-8 py-8">
      <div className="max-w-4xl mx-auto space-y-6">
        <div className="flex flex-wrap items-end justify-between gap-4 border-b border-[var(--border)] pb-4">
          <div>
            <h1 className="font-reading text-2xl font-medium m-0">Library</h1>
            <p className="text-sm text-[var(--ink-muted)] mt-1 m-0">
              Manage versioned documents, review detected policy conflicts, and register structured SQL datasets.
            </p>
          </div>
          <div className="flex items-center gap-1 text-xs font-medium">
            {(
              [
                ["documents", "Documents"],
                ["conflicts", `Conflicts${openConflictsCount ? ` (${openConflictsCount})` : ""}`],
                ["datasets", "Datasets"],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                onClick={() => {
                  setTab(id);
                  setNotice(null);
                }}
                className={`px-3 py-1.5 rounded border cursor-pointer rr-transition ${
                  tab === id
                    ? "bg-[var(--charcoal)] text-[#f6f3ee] border-[var(--charcoal)]"
                    : "bg-[var(--paper-elevated)] text-[var(--ink-muted)] border-[var(--border)] hover:text-[var(--ink)]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {notice && (
          <div
            role={notice.kind === "error" ? "alert" : "status"}
            className={`p-3 rounded border text-sm flex items-center justify-between gap-2 ${
              notice.kind === "error"
                ? "border-[var(--oxblood)]/40 bg-[var(--oxblood-bg)] text-[var(--oxblood)]"
                : "border-[var(--ochre)]/40 bg-[var(--ochre-bg)] text-[var(--ink)]"
            }`}
          >
            <span>{notice.text}</span>
            <button
              type="button"
              onClick={() => setNotice(null)}
              aria-label="Dismiss notice"
              className="p-0.5 rounded hover:bg-black/5 cursor-pointer shrink-0"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {previewDoc && (
          <div className="p-4 rounded-lg border border-[var(--border-strong)] bg-[var(--paper-elevated)] space-y-2.5">
            <div className="flex items-center justify-between gap-2 border-b border-[var(--border)] pb-2">
              <div className="text-sm font-medium">
                {previewDoc.title} · v{previewDoc.version}
              </div>
              <button
                type="button"
                onClick={() => setPreviewDoc(null)}
                aria-label="Close document preview"
                className="p-1 rounded hover:bg-[var(--paper-sunken)] cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <pre className="font-reading text-sm whitespace-pre-wrap max-h-72 overflow-y-auto p-3 rounded bg-[var(--paper)] border border-[var(--border)] m-0">
              {previewDoc.text}
            </pre>
          </div>
        )}

        {tab === "documents" && (
          <div className="space-y-6">
            {canEdit ? (
              <form
                onSubmit={handleDocUpload}
                className="p-4 rounded-lg border border-[var(--border)] bg-[var(--paper-elevated)] space-y-3"
              >
                <div className="text-sm font-medium">Upload Policy, Contract, or Handbook</div>
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5 text-xs">
                  <input
                    type="text"
                    placeholder="Title (optional)"
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                    className="px-2.5 py-2 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
                  />
                  <input
                    type="text"
                    placeholder="Department (optional)"
                    value={department}
                    onChange={(e) => setDepartment(e.target.value)}
                    className="px-2.5 py-2 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
                  />
                  <input
                    type="text"
                    placeholder="Jurisdiction (optional)"
                    value={jurisdiction}
                    onChange={(e) => setJurisdiction(e.target.value)}
                    className="px-2.5 py-2 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
                  />
                  <input
                    type="date"
                    aria-label="Effective date"
                    value={effectiveDate}
                    onChange={(e) => setEffectiveDate(e.target.value)}
                    className="px-2.5 py-2 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
                  />
                </div>
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <input
                    ref={docFileRef}
                    type="file"
                    required
                    accept=".pdf,.docx,.md,.markdown,.html,.htm,.txt,.csv,.xlsx"
                    className="text-xs text-[var(--ink-muted)]"
                  />
                  <button
                    type="submit"
                    disabled={uploading}
                    className="inline-flex items-center gap-1.5 px-4 py-2 text-xs font-medium rounded bg-[var(--charcoal)] text-[#f6f3ee] disabled:opacity-50 cursor-pointer"
                  >
                    <Upload className="w-3.5 h-3.5" />
                    {uploading ? "Uploading…" : "Upload Document"}
                  </button>
                </div>
              </form>
            ) : (
              <div className="p-3 rounded border border-[var(--border)] bg-[var(--paper-elevated)] text-xs text-[var(--ink-muted)]">
                Your role in this workspace is <strong>{currentWs?.role || "viewer"}</strong> (read-only). Contact a workspace admin to upload or delete documents.
              </div>
            )}

            <div className="divide-y divide-[var(--border)] border border-[var(--border)] rounded-lg bg-[var(--paper-elevated)]">
              {(docsQuery.data?.items || []).length === 0 ? (
                <div className="p-8 text-center text-sm text-[var(--ink-muted)]">
                  No documents uploaded yet.
                </div>
              ) : (
                (docsQuery.data?.items || []).map((doc) => (
                  <div key={doc.id} className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                    <div className="min-w-0 space-y-1">
                      <div className="flex items-center gap-2">
                        <FileText className="w-4 h-4 text-[var(--ochre)] shrink-0" />
                        <span className="font-medium text-sm truncate">{doc.title}</span>
                        <span
                          className={`text-[11px] px-2 py-0.5 rounded border ${
                            doc.status === "ready"
                              ? "bg-[var(--sage-bg)] text-[var(--sage)] border-[var(--sage)]/30"
                              : doc.status === "failed"
                                ? "bg-[var(--oxblood-bg)] text-[var(--oxblood)] border-[var(--oxblood)]/30"
                                : "bg-[var(--ochre-bg)] text-[var(--ochre)] border-[var(--ochre)]/30"
                          }`}
                        >
                          {doc.status}
                        </span>
                        {doc.ocr_used && (
                          <span className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--paper-sunken)] border border-[var(--border)]">
                            OCR
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-[var(--ink-muted)] flex flex-wrap gap-x-3 gap-y-0.5">
                        <span>{doc.version_count} version{doc.version_count === 1 ? "" : "s"}</span>
                        <span>{(doc.size_bytes / 1024).toFixed(1)} KB</span>
                        {doc.effective_date && <span>Effective {doc.effective_date}</span>}
                        {doc.department && <span>{doc.department}</span>}
                        {doc.jurisdiction && <span>{doc.jurisdiction}</span>}
                      </div>
                      {doc.error_message && (
                        <p className="text-xs text-[var(--oxblood)] m-0">{doc.error_message}</p>
                      )}
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      {doc.status === "ready" && doc.current_version_id && (
                        <button
                          type="button"
                          disabled={busyId === doc.id}
                          onClick={() => handlePreviewDoc(doc)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 text-xs rounded border border-[var(--border)] hover:bg-[var(--paper-sunken)] disabled:opacity-50 cursor-pointer"
                        >
                          <Search className="w-3.5 h-3.5" />
                          View
                        </button>
                      )}
                      {canEdit && doc.status === "failed" && doc.current_version_id && (
                        <button
                          type="button"
                          disabled={busyId === doc.id}
                          onClick={() => handleRetryVersion(doc.id, doc.current_version_id!)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 text-xs rounded border border-[var(--border)] hover:bg-[var(--paper-sunken)] disabled:opacity-50 cursor-pointer"
                        >
                          <RefreshCw className="w-3.5 h-3.5" />
                          Retry
                        </button>
                      )}
                      {canDelete && (
                        <button
                          type="button"
                          disabled={busyId === doc.id}
                          onClick={() => handleDeleteDoc(doc.id, doc.title)}
                          aria-label={`Delete ${doc.title}`}
                          className="p-1.5 rounded text-[var(--ink-muted)] hover:text-[var(--oxblood)] hover:bg-[var(--oxblood-bg)] disabled:opacity-40 cursor-pointer"
                        >
                          <Trash2 className="w-4 h-4" />
                        </button>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        )}

        {tab === "conflicts" && (
          <div className="space-y-4">
            {canEdit && (
              <div className="flex items-center justify-between gap-2 text-xs text-[var(--ink-muted)]">
                <span>Conflicts are scanned incrementally on upload and surfaced automatically in answers.</span>
                <button
                  type="button"
                  disabled={scanningConflicts}
                  onClick={handleScanConflicts}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded border border-[var(--border-strong)] bg-[var(--paper-elevated)] text-[var(--ink)] hover:bg-[var(--paper-sunken)] disabled:opacity-50 cursor-pointer shrink-0"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${scanningConflicts ? "animate-spin" : ""}`} />
                  {scanningConflicts ? "Queuing…" : "Scan Now"}
                </button>
              </div>
            )}

            {(conflictsQuery.data?.items || []).length === 0 ? (
              <div className="p-8 text-center text-sm text-[var(--ink-muted)] border border-[var(--border)] rounded-lg bg-[var(--paper-elevated)]">
                No policy conflicts detected yet. Conflicts are scanned incrementally whenever new documents are indexed.
              </div>
            ) : (
              (conflictsQuery.data?.items || []).map((c) => (
                <div
                  key={c.id}
                  className="p-4 rounded-lg border border-[var(--border)] bg-[var(--paper-elevated)] space-y-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <AlertTriangle className="w-4 h-4 text-[var(--oxblood)] shrink-0" />
                      <span className="text-sm font-medium">{c.summary}</span>
                    </div>
                    <div className="flex items-center gap-1.5 text-[11px]">
                      <span className="px-2 py-0.5 rounded bg-[var(--paper-sunken)] border border-[var(--border)]">
                        {c.classification}
                      </span>
                      <span className="px-2 py-0.5 rounded bg-[var(--ochre-bg)] text-[var(--ochre)]">
                        {c.status}
                      </span>
                    </div>
                  </div>

                  {c.preference_reason && (
                    <p className="text-xs text-[var(--ink-muted)] m-0">{c.preference_reason}</p>
                  )}

                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <div className="p-3 rounded bg-[var(--paper)] border border-[var(--border)]">
                      <div className="text-xs font-medium text-[var(--ink-muted)] mb-1">
                        {c.side_a.document_title} · v{c.side_a.version_number}
                        {c.side_a.effective_date ? ` (${c.side_a.effective_date})` : ""}
                      </div>
                      <p className="font-reading text-sm m-0">&ldquo;{c.side_a.quote}&rdquo;</p>
                    </div>
                    <div className="p-3 rounded bg-[var(--paper)] border border-[var(--border)]">
                      <div className="text-xs font-medium text-[var(--ink-muted)] mb-1">
                        {c.side_b.document_title} · v{c.side_b.version_number}
                        {c.side_b.effective_date ? ` (${c.side_b.effective_date})` : ""}
                      </div>
                      <p className="font-reading text-sm m-0">&ldquo;{c.side_b.quote}&rdquo;</p>
                    </div>
                  </div>

                  {canEdit && (
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <input
                        type="text"
                        placeholder="Review note (audited)…"
                        value={reviewNotes[c.id] || ""}
                        onChange={(e) => setReviewNotes((prev) => ({ ...prev, [c.id]: e.target.value }))}
                        className="flex-1 min-w-[200px] px-2.5 py-1.5 text-xs rounded border border-[var(--border-strong)] bg-[var(--paper)]"
                      />
                      <button
                        type="button"
                        disabled={busyId === c.id}
                        onClick={() => handleConflictAction(c.id, "confirm")}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs rounded border border-[var(--oxblood)]/40 text-[var(--oxblood)] hover:bg-[var(--oxblood-bg)] disabled:opacity-50 cursor-pointer"
                      >
                        <AlertTriangle className="w-3.5 h-3.5" /> Confirm
                      </button>
                      <button
                        type="button"
                        disabled={busyId === c.id}
                        onClick={() => handleConflictAction(c.id, "resolve")}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs rounded border border-[var(--sage)]/40 text-[var(--sage)] hover:bg-[var(--sage-bg)] disabled:opacity-50 cursor-pointer"
                      >
                        <CheckCircle2 className="w-3.5 h-3.5" /> Resolve
                      </button>
                      <button
                        type="button"
                        disabled={busyId === c.id}
                        onClick={() => handleConflictAction(c.id, "dismiss")}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs rounded border border-[var(--border)] text-[var(--ink-muted)] hover:bg-[var(--paper-sunken)] disabled:opacity-50 cursor-pointer"
                      >
                        <XCircle className="w-3.5 h-3.5" /> Dismiss
                      </button>
                      {c.status !== "open" && (
                        <button
                          type="button"
                          disabled={busyId === c.id}
                          onClick={() => handleConflictAction(c.id, "reopen")}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs rounded border border-[var(--border)] text-[var(--ink-muted)] hover:bg-[var(--paper-sunken)] disabled:opacity-50 cursor-pointer"
                        >
                          <RotateCcw className="w-3.5 h-3.5" /> Reopen
                        </button>
                      )}
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        )}

        {tab === "datasets" && (
          <div className="space-y-6">
            {canEdit && (
              <form
                onSubmit={handleDatasetUpload}
                className="p-4 rounded-lg border border-[var(--border)] bg-[var(--paper-elevated)] space-y-3"
              >
                <div className="text-sm font-medium">Register Structured CSV/XLSX Dataset for Secure NL-to-SQL</div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
                  <input
                    type="text"
                    required
                    placeholder="Dataset name (e.g., quarterly_spend)"
                    value={dsName}
                    onChange={(e) => setDsName(e.target.value)}
                    className="px-2.5 py-2 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
                  />
                  <input
                    type="text"
                    placeholder="Description (optional)"
                    value={dsDesc}
                    onChange={(e) => setDsDesc(e.target.value)}
                    className="px-2.5 py-2 rounded border border-[var(--border-strong)] bg-[var(--paper)]"
                  />
                </div>
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <input ref={dsFileRef} type="file" required accept=".csv,.xlsx" className="text-xs text-[var(--ink-muted)]" />
                  <button
                    type="submit"
                    disabled={uploading}
                    className="inline-flex items-center gap-1.5 px-4 py-2 text-xs font-medium rounded bg-[var(--charcoal)] text-[#f6f3ee] disabled:opacity-50 cursor-pointer"
                  >
                    <Database className="w-3.5 h-3.5" />
                    {uploading ? "Ingesting…" : "Ingest Dataset"}
                  </button>
                </div>
              </form>
            )}

            <div className="space-y-3">
              {(datasetsQuery.data?.items || []).length === 0 ? (
                <div className="p-8 text-center text-sm text-[var(--ink-muted)] border border-[var(--border)] rounded-lg bg-[var(--paper-elevated)]">
                  No structured datasets registered yet.
                </div>
              ) : (
                (datasetsQuery.data?.items || []).map((ds) => (
                  <div key={ds.id} className="p-4 rounded-lg border border-[var(--border)] bg-[var(--paper-elevated)] space-y-2">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <Database className="w-4 h-4 text-[var(--ochre)]" />
                        <span className="font-medium text-sm">{ds.name}</span>
                        <span className="text-xs font-mono-code text-[var(--ink-muted)]">analytics.{ds.view_name}</span>
                      </div>
                      <span className="text-xs text-[var(--ink-muted)]">{ds.row_count} rows</span>
                    </div>
                    {ds.description && <p className="text-xs text-[var(--ink-muted)] m-0">{ds.description}</p>}
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {ds.columns.map((col) => (
                        <span
                          key={col.column_name}
                          className="text-[11px] font-mono-code px-2 py-0.5 rounded bg-[var(--paper-sunken)] border border-[var(--border)]"
                        >
                          {col.column_name}: {col.data_type}
                        </span>
                      ))}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
