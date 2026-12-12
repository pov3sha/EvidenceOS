import React, { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRight,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  Compass,
  Copy,
  Database,
  Download,
  FileSearch,
  Paperclip,
  RefreshCw,
  Square,
  ThumbsDown,
  ThumbsUp,
  Upload,
  X,
} from "lucide-react";
import { apiFetch, streamSSE, type SSEEvent } from "@/lib/api/client";
import { useAppStore } from "@/lib/store";
import { SafeMarkdown } from "@/components/SafeMarkdown";

export interface ConflictNotice {
  id: string;
  classification: string;
  status: string;
  summary: string;
  preference_reason?: string | null;
  side_a: {
    document_id: string;
    version_id: string;
    document_title: string;
    version_number: number;
    effective_date?: string | null;
    quote: string;
  };
  side_b: {
    document_id: string;
    version_id: string;
    document_title: string;
    version_number: number;
    effective_date?: string | null;
    quote: string;
  };
}

export interface SqlExecutionPayload {
  id: string;
  decision: string;
  validated_sql?: string | null;
  rule_triggered?: string | null;
  explain_cost?: number | null;
  duration_ms: number;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  explanation?: string | null;
}

export interface ChatMessageItem {
  id: string;
  role: "user" | "assistant";
  content: string;
  status: "streaming" | "verifying" | "final" | "abstained" | "stopped" | "error";
  route?: string | null;
  rewritten_query?: string | null;
  reranked?: boolean;
  was_repaired?: boolean;
  verification_summary?: {
    label?: string;
    supported?: number;
    partially_supported?: number;
    unsupported?: number;
    total?: number;
    unverified?: boolean;
    verifier_model?: string;
  };
  citations: Array<{
    id: string;
    citation_number: number;
    document_id: string;
    document_version_id: string;
    document_title?: string;
    chunk_id: string;
    page_number?: number | null;
    verdict?: string;
  }>;
  conflicts?: ConflictNotice[];
  sql_execution?: SqlExecutionPayload | null;
  error_message?: string | null;
}

async function copyTextSafely(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through to textarea copy fallback
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

function ConflictCard({ conflict }: { conflict: ConflictNotice }) {
  const [expanded, setExpanded] = useState(false);
  return (
    <div className="my-3 rounded-md border border-[var(--oxblood)]/35 bg-[var(--oxblood-bg)]/60 overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded((e) => !e)}
        aria-expanded={expanded}
        className="w-full px-3.5 py-2.5 flex items-center justify-between text-left text-sm cursor-pointer"
      >
        <span className="flex items-center gap-2 text-[var(--oxblood)] font-medium">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>Conflicting sources detected: {conflict.summary}</span>
        </span>
        {expanded ? (
          <ChevronDown className="w-4 h-4 text-[var(--oxblood)] shrink-0" />
        ) : (
          <ChevronRight className="w-4 h-4 text-[var(--oxblood)] shrink-0" />
        )}
      </button>
      {expanded && (
        <div className="px-3.5 pb-3.5 pt-1 border-t border-[var(--oxblood)]/20 space-y-2.5">
          {conflict.preference_reason && (
            <p className="text-xs text-[var(--ink-muted)] m-0">Note: {conflict.preference_reason}</p>
          )}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="p-3 rounded bg-[var(--paper-elevated)] border border-[var(--border)]">
              <div className="text-xs font-medium text-[var(--ink-muted)] mb-1">
                {conflict.side_a.document_title} · v{conflict.side_a.version_number}
                {conflict.side_a.effective_date ? ` (${conflict.side_a.effective_date})` : ""}
              </div>
              <p className="font-reading text-sm m-0 text-[var(--ink)]">&ldquo;{conflict.side_a.quote}&rdquo;</p>
            </div>
            <div className="p-3 rounded bg-[var(--paper-elevated)] border border-[var(--border)]">
              <div className="text-xs font-medium text-[var(--ink-muted)] mb-1">
                {conflict.side_b.document_title} · v{conflict.side_b.version_number}
                {conflict.side_b.effective_date ? ` (${conflict.side_b.effective_date})` : ""}
              </div>
              <p className="font-reading text-sm m-0 text-[var(--ink)]">&ldquo;{conflict.side_b.quote}&rdquo;</p>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function SqlResultPanel({ workspaceId, sqlExec }: { workspaceId: string; sqlExec: SqlExecutionPayload }) {
  const [showSql, setShowSql] = useState(false);
  return (
    <div className="mt-3 rounded-md border border-[var(--border)] bg-[var(--paper-elevated)] overflow-hidden">
      <div className="px-3.5 py-2 border-b border-[var(--border)] flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--ink-muted)]">
        <span className="inline-flex items-center gap-1.5 font-medium text-[var(--ink)]">
          <Database className="w-3.5 h-3.5 text-[var(--ochre)]" />
          <span>
            Validated SQL · {sqlExec.row_count} row{sqlExec.row_count === 1 ? "" : "s"} ({sqlExec.duration_ms} ms)
          </span>
        </span>
        <div className="flex items-center gap-2">
          {sqlExec.validated_sql && (
            <button
              type="button"
              onClick={() => setShowSql((s) => !s)}
              className="px-2 py-0.5 rounded border border-[var(--border)] hover:bg-[var(--paper-sunken)] cursor-pointer"
            >
              {showSql ? "Hide SQL" : "Inspect SQL"}
            </button>
          )}
          {sqlExec.decision === "allowed" && (
            <a
              href={`/api/v1/workspaces/${workspaceId}/sql-executions/${sqlExec.id}/export.csv`}
              download
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-[var(--border)] hover:bg-[var(--paper-sunken)] text-[var(--ink)] no-underline"
            >
              <Download className="w-3 h-3" />
              CSV
            </a>
          )}
        </div>
      </div>

      {showSql && sqlExec.validated_sql && (
        <pre className="p-3 m-0 text-xs font-mono-code bg-[var(--paper-sunken)] border-b border-[var(--border)] overflow-x-auto">
          {sqlExec.validated_sql}
        </pre>
      )}

      {sqlExec.rows.length > 0 && (
        <div className="overflow-x-auto max-h-72">
          <table className="w-full text-xs font-sans border-collapse">
            <thead>
              <tr className="bg-[var(--paper-sunken)]">
                {sqlExec.columns.map((c) => (
                  <th key={c} className="text-left px-3 py-2 border-b border-[var(--border)] font-medium">
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sqlExec.rows.slice(0, 50).map((row, idx) => (
                <tr key={idx} className="hover:bg-[var(--paper-sunken)]/40">
                  {sqlExec.columns.map((c) => (
                    <td key={c} className="px-3 py-1.5 border-b border-[var(--border)] font-mono-code">
                      {row[c] === null || row[c] === undefined ? "—" : String(row[c])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export const ChatWorkspace: React.FC = () => {
  const workspaceId = useAppStore((s) => s.activeWorkspaceId);
  const workspaces = useAppStore((s) => s.workspaces);
  const conversationId = useAppStore((s) => s.activeConversationId);
  const setConversationId = useAppStore((s) => s.setActiveConversationId);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const scopedDocIds = useAppStore((s) => s.scopedDocumentIds);
  const setScopedDocIds = useAppStore((s) => s.setScopedDocumentIds);
  const openEvidenceDrawer = useAppStore((s) => s.openEvidenceDrawer);
  const setConstellationMessageId = useAppStore((s) => s.setConstellationMessageId);

  const currentWs = workspaces.find((w) => w.id === workspaceId);
  const canUpload = currentWs ? ["owner", "admin", "editor"].includes(currentWs.role) : false;

  const qc = useQueryClient();
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<ChatMessageItem[]>([]);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [streamStage, setStreamStage] = useState<string>("");
  const [chatError, setChatError] = useState<string | null>(null);
  const [routeOverride, setRouteOverride] = useState<"" | "document" | "data" | "both">("");
  const [selectedModel, setSelectedModel] = useState<string>("");
  const [scopeOpen, setScopeOpen] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [feedbackSent, setFeedbackSent] = useState<Record<string, "up" | "down">>({});
  const [uploadStatus, setUploadStatus] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const activeConvIdRef = useRef<string | null>(null);
  const activeAsstIdRef = useRef<string | null>(null);
  const skipNextLoadConvIdRef = useRef<string | null>(null);
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const isAtBottomRef = useRef(true);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const docsQuery = useQuery({
    queryKey: ["documents", workspaceId],
    queryFn: () =>
      apiFetch<{ items: Array<{ id: string; title: string; status: string }> }>(
        `/workspaces/${workspaceId}/documents`
      ),
    enabled: Boolean(workspaceId),
  });

  const suggQuery = useQuery({
    queryKey: ["suggestions", workspaceId],
    queryFn: () =>
      apiFetch<{ suggestions: string[]; has_documents: boolean }>(
        `/workspaces/${workspaceId}/documents/suggestions`
      ),
    enabled: Boolean(workspaceId),
  });

  const modelsQuery = useQuery({
    queryKey: ["models"],
    queryFn: () =>
      apiFetch<{
        ollama: { healthy: boolean; version?: string; error?: string };
        models: Array<{ name: string; is_chat: boolean; is_embedding: boolean; is_decision: boolean }>;
      }>("/models"),
  });

  const chatModels = (modelsQuery.data?.models || []).filter((m) => m.is_chat);

  // Abort any in-flight stream on unmount
  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  // Load persisted messages ONLY when switching to a different/existing conversation (never clobber an active new stream!)
  useEffect(() => {
    if (!workspaceId || !conversationId) {
      if (abortRef.current) {
        abortRef.current.abort();
        abortRef.current = null;
      }
      setStreaming(false);
      setStreamStage("");
      setChatError(null);
      setMessages([]);
      setLoadingHistory(false);
      return;
    }

    if (skipNextLoadConvIdRef.current === conversationId) {
      skipNextLoadConvIdRef.current = null;
      return;
    }

    let cancelled = false;
    setLoadingHistory(true);
    setChatError(null);
    apiFetch<{ items: ChatMessageItem[] }>(`/workspaces/${workspaceId}/conversations/${conversationId}/messages`)
      .then((res) => {
        if (!cancelled) setMessages(res.items || []);
      })
      .catch((err) => {
        if (!cancelled) {
          setMessages([]);
          setChatError(err instanceof Error ? err.message : "Failed to load conversation messages.");
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingHistory(false);
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId, conversationId]);

  // Auto-scroll ONLY while user is at the bottom
  useEffect(() => {
    const el = scrollContainerRef.current;
    if (el && isAtBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages, streamStage]);

  function handleScroll() {
    const el = scrollContainerRef.current;
    if (!el) return;
    isAtBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 64;
  }

  async function handleQuickUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file || !workspaceId) return;
    setUploadStatus(`Uploading ${file.name}…`);
    const form = new FormData();
    form.append("file", file);
    try {
      await apiFetch(`/workspaces/${workspaceId}/documents`, { method: "POST", body: form });
      setUploadStatus(`Uploaded ${file.name} — indexing in background.`);
      qc.invalidateQueries({ queryKey: ["documents", workspaceId] });
      qc.invalidateQueries({ queryKey: ["suggestions", workspaceId] });
      setTimeout(() => setUploadStatus(null), 5000);
    } catch (err) {
      setUploadStatus(err instanceof Error ? err.message : "Upload failed.");
    } finally {
      e.target.value = "";
    }
  }

  function applySSEEvent(
    ev: SSEEvent,
    currentAsstIdRef: { id: string }
  ) {
    const d = ev.data;
    const targetId = currentAsstIdRef.id;
    if (ev.event === "run.started") {
      const realId = String(d.assistant_message_id || targetId);
      activeAsstIdRef.current = realId;
      currentAsstIdRef.id = realId;
      setMessages((prev) => prev.map((m) => (m.id === targetId ? { ...m, id: realId } : m)));
    } else if (ev.event === "route") {
      setStreamStage(`Route: ${String(d.route || "document")}`);
      setMessages((prev) =>
        prev.map((m) =>
          m.id === currentAsstIdRef.id
            ? { ...m, route: String(d.route || ""), rewritten_query: String(d.rewritten_query || "") }
            : m
        )
      );
    } else if (ev.event === "retrieval.progress") {
      setStreamStage(String(d.detail || "Retrieving evidence…"));
    } else if (ev.event === "evidence") {
      setStreamStage("Drafting answer (verifying claims after generation)…");
      setMessages((prev) =>
        prev.map((m) => (m.id === currentAsstIdRef.id ? { ...m, reranked: Boolean(d.reranked) } : m))
      );
    } else if (ev.event === "conflict") {
      setMessages((prev) =>
        prev.map((m) =>
          m.id === currentAsstIdRef.id
            ? { ...m, conflicts: [...(m.conflicts || []), d as unknown as ConflictNotice] }
            : m
        )
      );
    } else if (ev.event === "token") {
      const tok = String(d.token || "");
      setMessages((prev) =>
        prev.map((m) =>
          m.id === currentAsstIdRef.id ? { ...m, content: m.content + tok, status: "verifying" } : m
        )
      );
    } else if (ev.event === "verification") {
      setStreamStage("Claims verified.");
      setMessages((prev) =>
        prev.map((m) =>
          m.id === currentAsstIdRef.id
            ? {
                ...m,
                content: d.repaired_content ? String(d.repaired_content) : m.content,
                was_repaired: Boolean(d.was_repaired),
                verification_summary: d.summary as ChatMessageItem["verification_summary"],
                citations: (d.citations as ChatMessageItem["citations"]) || m.citations,
              }
            : m
        )
      );
    } else if (ev.event === "final") {
      setStreamStage("");
      setMessages((prev) =>
        prev.map((m) =>
          m.id === currentAsstIdRef.id
            ? {
                ...m,
                content: String(d.content ?? m.content),
                status: (d.status as ChatMessageItem["status"]) || "final",
                route: (d.route as string) ?? m.route,
                reranked: d.reranked !== undefined ? Boolean(d.reranked) : m.reranked,
                was_repaired: Boolean(d.was_repaired),
                verification_summary:
                  (d.verification_summary as ChatMessageItem["verification_summary"]) ?? m.verification_summary,
                citations: (d.citations as ChatMessageItem["citations"]) || m.citations,
                conflicts: (d.conflicts as ConflictNotice[]) || m.conflicts,
                sql_execution: (d.sql_execution as SqlExecutionPayload | null) ?? m.sql_execution,
              }
            : m
        )
      );
    } else if (ev.event === "error") {
      setStreamStage("");
      setMessages((prev) =>
        prev.map((m) =>
          m.id === currentAsstIdRef.id
            ? { ...m, status: "error", error_message: String(d.message || "Generation failed.") }
            : m
        )
      );
    }
  }

  async function sendQuestion(promptText?: string) {
    const text = (promptText ?? input).trim();
    if (!text || !workspaceId || streaming) return;

    setChatError(null);
    setScopeOpen(false);
    if (promptText === undefined) setInput("");
    setStreaming(true);
    setStreamStage("Planning query…");
    isAtBottomRef.current = true;

    const tempUserId = `u-${Date.now()}`;
    const tempAsstId = `a-${Date.now()}`;
    const currentAsstIdRef = { id: tempAsstId };
    let addedOptimistic = false;

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      let convId = conversationId;
      if (!convId) {
        const created = await apiFetch<{ id: string }>(`/workspaces/${workspaceId}/conversations`, {
          method: "POST",
          body: JSON.stringify({ title: text.slice(0, 80), scoped_document_ids: scopedDocIds }),
        });
        convId = created.id;
        // Prevent the conversationId useEffect from firing a GET that clobbers our live streaming messages!
        skipNextLoadConvIdRef.current = convId;
        setConversationId(convId);
        qc.invalidateQueries({ queryKey: ["conversations", workspaceId] });
      }
      activeConvIdRef.current = convId;

      setMessages((prev) => [
        ...prev,
        { id: tempUserId, role: "user", content: text, status: "final", citations: [] },
        {
          id: tempAsstId,
          role: "assistant",
          content: "",
          status: "streaming",
          citations: [],
          conflicts: [],
        },
      ]);
      addedOptimistic = true;

      await streamSSE(
        `/workspaces/${workspaceId}/conversations/${convId}/messages`,
        {
          content: text,
          scoped_document_ids: scopedDocIds.length > 0 ? scopedDocIds : undefined,
          route_override: routeOverride || undefined,
          model: selectedModel || undefined,
        },
        (ev) => applySSEEvent(ev, currentAsstIdRef),
        controller.signal
      );
    } catch (err) {
      if ((err as Error).name === "AbortError") {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === currentAsstIdRef.id && (m.status === "streaming" || m.status === "verifying")
              ? {
                  ...m,
                  status: "stopped",
                  verification_summary: { label: "Stopped (unverified draft)", unverified: true },
                }
              : m
          )
        );
      } else if (addedOptimistic) {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === currentAsstIdRef.id
              ? { ...m, status: "error", error_message: err instanceof Error ? err.message : "Connection error." }
              : m
          )
        );
      } else {
        setChatError(err instanceof Error ? err.message : "Failed to start conversation.");
      }
    } finally {
      setStreaming(false);
      activeAsstIdRef.current = null;
      setStreamStage("");
      abortRef.current = null;
      qc.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    }
  }

  async function handleStop() {
    const convId = activeConvIdRef.current || conversationId;
    const asstId = activeAsstIdRef.current;
    if (workspaceId && convId && asstId) {
      apiFetch(`/workspaces/${workspaceId}/conversations/${convId}/messages/${asstId}/stop`, {
        method: "POST",
      }).catch(() => {});
    }
    abortRef.current?.abort();
  }

  async function handleRegenerate(msgId: string) {
    const convId = activeConvIdRef.current || conversationId;
    if (!workspaceId || !convId || streaming) return;

    setChatError(null);
    setStreaming(true);
    setStreamStage("Regenerating answer…");
    isAtBottomRef.current = true;

    const tempAsstId = `a-regen-${Date.now()}`;
    const currentAsstIdRef = { id: tempAsstId };
    const controller = new AbortController();
    abortRef.current = controller;
    activeConvIdRef.current = convId;

    setMessages((prev) => [
      ...prev,
      {
        id: tempAsstId,
        role: "assistant",
        content: "",
        status: "streaming",
        citations: [],
        conflicts: [],
      },
    ]);

    try {
      await streamSSE(
        `/workspaces/${workspaceId}/conversations/${convId}/messages/${msgId}/regenerate`,
        {},
        (ev) => applySSEEvent(ev, currentAsstIdRef),
        controller.signal
      );
    } catch (err) {
      if ((err as Error).name === "AbortError") {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === currentAsstIdRef.id && (m.status === "streaming" || m.status === "verifying")
              ? {
                  ...m,
                  status: "stopped",
                  verification_summary: { label: "Stopped (unverified draft)", unverified: true },
                }
              : m
          )
        );
      } else {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === currentAsstIdRef.id
              ? { ...m, status: "error", error_message: err instanceof Error ? err.message : "Regeneration failed." }
              : m
          )
        );
      }
    } finally {
      setStreaming(false);
      activeAsstIdRef.current = null;
      setStreamStage("");
      abortRef.current = null;
      qc.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    }
  }

  async function handleFeedback(msgId: string, rating: "up" | "down") {
    if (!workspaceId) return;
    setChatError(null);
    try {
      await apiFetch(`/workspaces/${workspaceId}/messages/${msgId}/feedback`, {
        method: "POST",
        body: JSON.stringify({ rating }),
      });
      setFeedbackSent((prev) => ({ ...prev, [msgId]: rating }));
    } catch (err) {
      setChatError(err instanceof Error ? err.message : "Failed to save feedback.");
    }
  }

  async function handleCopyAnswer(msgId: string, content: string) {
    const ok = await copyTextSafely(content);
    if (ok) {
      setCopiedId(msgId);
      setTimeout(() => setCopiedId(null), 1500);
    } else {
      setChatError("Clipboard copy is blocked by the browser.");
    }
  }

  const ollamaHealthy = modelsQuery.data ? modelsQuery.data.ollama.healthy : true;
  const hasDocuments = suggQuery.data?.has_documents ?? (docsQuery.data?.items?.length ?? 0) > 0;
  const suggestions = suggQuery.data?.suggestions || [];
  const isEmpty = messages.length === 0 && !loadingHistory;

  return (
    <div className="flex flex-col h-full min-h-0">
      {/* Actionable Ollama-down banner */}
      {!ollamaHealthy && (
        <div
          role="alert"
          className="px-4 py-2 text-xs bg-[var(--oxblood-bg)] border-b border-[var(--oxblood)]/30 text-[var(--oxblood)] flex items-center justify-between gap-2"
        >
          <span>
            Local Ollama is unreachable. Start Ollama (`ollama serve`) or check your connection in Settings.
          </span>
          <button
            type="button"
            onClick={() => setActiveView("settings")}
            className="underline font-medium cursor-pointer shrink-0"
          >
            Open Settings
          </button>
        </div>
      )}

      {chatError && (
        <div
          role="alert"
          className="px-4 py-2 text-xs bg-[var(--oxblood-bg)] border-b border-[var(--oxblood)]/30 text-[var(--oxblood)] flex items-center justify-between gap-2"
        >
          <span>{chatError}</span>
          <button
            type="button"
            onClick={() => setChatError(null)}
            aria-label="Dismiss error"
            className="p-0.5 rounded hover:bg-[var(--oxblood)]/10 cursor-pointer"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Live region for screen-reader streaming announcements */}
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {streamStage}
      </div>

      {/* Central reading column */}
      <div
        ref={scrollContainerRef}
        onScroll={handleScroll}
        className="flex-1 overflow-y-auto px-4 sm:px-8"
      >
        <div className="max-w-3xl mx-auto py-8">
          {loadingHistory ? (
            <div className="py-16 text-center text-sm text-[var(--ink-muted)]">
              Loading conversation…
            </div>
          ) : isEmpty ? (
            <div className="pt-12 pb-6 space-y-6">
              <div className="space-y-2">
                <div className="text-xs uppercase tracking-[0.14em] text-[var(--ochre)] font-medium">
                  Evidence OS · The Reading Room
                </div>
                <h1 className="font-reading text-3xl sm:text-4xl font-normal text-[var(--ink)] tracking-tight m-0">
                  Ask your documents anything.
                </h1>
                <p className="text-sm text-[var(--ink-muted)] m-0">
                  Every claim is checked locally against your policies, contracts, and datasets — with clickable citations and conflict checks.
                </p>
              </div>

              {!hasDocuments ? (
                <div className="p-6 rounded-lg border border-dashed border-[var(--border-strong)] bg-[var(--paper-elevated)] flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4">
                  <div>
                    <div className="text-sm font-medium text-[var(--ink)]">Your library is empty</div>
                    <p className="text-xs text-[var(--ink-muted)] mt-1 m-0">
                      Upload a PDF, DOCX, Markdown, HTML, TXT, CSV, or XLSX file to begin asking grounded questions.
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => setActiveView("library")}
                    className="inline-flex items-center gap-2 px-4 py-2 text-sm font-medium rounded bg-[var(--charcoal)] text-[#f6f3ee] cursor-pointer rr-transition hover:opacity-90"
                  >
                    <Upload className="w-4 h-4" />
                    Upload Documents
                  </button>
                </div>
              ) : (
                suggestions.length > 0 && (
                  <div className="grid grid-cols-1 gap-2">
                    <div className="text-xs text-[var(--ink-muted)]">Suggested from your library</div>
                    {suggestions.map((s, i) => (
                      <button
                        key={i}
                        type="button"
                        disabled={streaming || !ollamaHealthy}
                        onClick={() => sendQuestion(s)}
                        className="group flex items-center justify-between gap-3 text-left px-4 py-3 rounded-md border border-[var(--border)] bg-[var(--paper-elevated)] hover:border-[var(--ochre)]/60 disabled:opacity-50 text-sm text-[var(--ink)] cursor-pointer rr-transition"
                      >
                        <span>{s}</span>
                        <ArrowRight className="w-3.5 h-3.5 text-[var(--ink-muted)] group-hover:text-[var(--ochre)] shrink-0 rr-transition" />
                      </button>
                    ))}
                  </div>
                )
              )}
            </div>
          ) : (
            <div className="space-y-8 pb-6">
              {messages.map((msg) => (
                <article key={msg.id} className={msg.role === "user" ? "flex justify-end" : ""}>
                  {msg.role === "user" ? (
                    <div className="max-w-[85%] px-4 py-3 rounded-lg bg-[var(--paper-sunken)] border border-[var(--border)] text-[15px] leading-relaxed">
                      {msg.content}
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {/* Route & status header */}
                      <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--ink-muted)]">
                        {msg.route && (
                          <span className="px-2 py-0.5 rounded bg-[var(--paper-sunken)] border border-[var(--border)] uppercase tracking-wider text-[10px]">
                            {msg.route}
                          </span>
                        )}
                        {msg.status === "streaming" && (
                          <span className="px-2 py-0.5 rounded bg-[var(--ochre-bg)] text-[var(--ochre)] border border-[var(--ochre)]/30">
                            {streamStage || "Retrieving evidence…"}
                          </span>
                        )}
                        {msg.status === "verifying" && (
                          <span className="px-2 py-0.5 rounded bg-[var(--ochre-bg)] text-[var(--ochre)] border border-[var(--ochre)]/30">
                            Verifying claims…
                          </span>
                        )}
                        {msg.status === "final" && msg.verification_summary?.label && (
                          <span
                            className={`px-2 py-0.5 rounded border text-[11px] font-medium ${
                              msg.verification_summary.label === "Supported"
                                ? "bg-[var(--sage-bg)] text-[var(--sage)] border-[var(--sage)]/30"
                                : msg.verification_summary.label === "Conflicting sources"
                                  ? "bg-[var(--oxblood-bg)] text-[var(--oxblood)] border-[var(--oxblood)]/30"
                                  : "bg-[var(--ochre-bg)] text-[var(--ochre)] border-[var(--ochre)]/30"
                            }`}
                          >
                            {msg.verification_summary.label}
                          </span>
                        )}
                        {msg.status === "abstained" && (
                          <span className="px-2 py-0.5 rounded bg-[var(--paper-sunken)] border border-[var(--border-strong)] text-[var(--ink-muted)]">
                            Abstained — insufficient evidence
                          </span>
                        )}
                        {msg.status === "stopped" && (
                          <span className="px-2 py-0.5 rounded bg-[var(--oxblood-bg)] text-[var(--oxblood)]">
                            Stopped (unverified draft)
                          </span>
                        )}
                        {msg.reranked === false && msg.route !== "data" && msg.status !== "streaming" && (
                          <span className="px-2 py-0.5 rounded border border-[var(--border)] text-[var(--ink-muted)]">
                            Not reranked
                          </span>
                        )}
                        {msg.was_repaired && (
                          <span className="text-[11px] text-[var(--ochre)]">
                            · Revised after verification
                          </span>
                        )}
                      </div>

                      {msg.rewritten_query && msg.rewritten_query !== msg.content && (
                        <div className="text-xs text-[var(--ink-muted)] italic">
                          Searched: &ldquo;{msg.rewritten_query}&rdquo;
                        </div>
                      )}

                      {/* Conflicts side-by-side */}
                      {msg.conflicts?.map((conf) => (
                        <ConflictCard key={conf.id} conflict={conf} />
                      ))}

                      {/* Error state */}
                      {msg.status === "error" ? (
                        <div
                          role="alert"
                          className="p-3.5 rounded border border-[var(--oxblood)]/40 bg-[var(--oxblood-bg)] text-[var(--oxblood)] text-sm"
                        >
                          {msg.error_message || "Failed to generate answer."}
                        </div>
                      ) : (
                        <SafeMarkdown
                          content={
                            msg.content ||
                            (msg.status === "streaming"
                              ? "Searching documents…"
                              : msg.status === "stopped"
                                ? "_Generation stopped before completion._"
                                : msg.status === "verifying" && !streaming
                                  ? "_This earlier response was interrupted before completion. Click Regenerate to retry._"
                                  : "Drafting response…")
                          }
                          citations={msg.citations}
                          onCitationClick={(num, citId) => {
                            openEvidenceDrawer({
                              citationId: citId,
                              citationNumber: num,
                              messageId: msg.id,
                              tab: "passage",
                            });
                          }}
                        />
                      )}

                      {/* Data answer SQL & result table */}
                      {msg.sql_execution && workspaceId && (
                        <SqlResultPanel workspaceId={workspaceId} sqlExec={msg.sql_execution} />
                      )}

                      {/* Answer action bar */}
                      {(msg.status === "final" ||
                        msg.status === "abstained" ||
                        msg.status === "stopped" ||
                        (msg.status === "verifying" && !streaming)) && (
                        <div className="pt-2 flex flex-wrap items-center gap-1.5 text-xs text-[var(--ink-muted)]">
                          <button
                            type="button"
                            onClick={() => openEvidenceDrawer({ messageId: msg.id, tab: "trace" })}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded border border-[var(--border)] hover:bg-[var(--paper-sunken)] hover:text-[var(--ink)] cursor-pointer rr-transition"
                          >
                            <FileSearch className="w-3.5 h-3.5 text-[var(--ochre)]" />
                            <span>Evidence &amp; Trace</span>
                          </button>

                          {msg.route !== "data" && msg.status !== "stopped" && (
                            <button
                              type="button"
                              onClick={() => setConstellationMessageId(msg.id)}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded border border-[var(--border)] hover:bg-[var(--paper-sunken)] hover:text-[var(--ink)] cursor-pointer rr-transition"
                            >
                              <Compass className="w-3.5 h-3.5 text-[var(--ochre)]" />
                              <span>Constellation</span>
                            </button>
                          )}

                          {msg.content && (
                            <button
                              type="button"
                              onClick={() => handleCopyAnswer(msg.id, msg.content)}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded hover:bg-[var(--paper-sunken)] hover:text-[var(--ink)] cursor-pointer"
                              aria-label="Copy answer"
                            >
                              {copiedId === msg.id ? (
                                <Check className="w-3.5 h-3.5 text-[var(--sage)]" />
                              ) : (
                                <Copy className="w-3.5 h-3.5" />
                              )}
                              <span>{copiedId === msg.id ? "Copied" : "Copy"}</span>
                            </button>
                          )}

                          <button
                            type="button"
                            disabled={streaming}
                            onClick={() => handleRegenerate(msg.id)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded hover:bg-[var(--paper-sunken)] hover:text-[var(--ink)] disabled:opacity-40 cursor-pointer"
                            aria-label="Regenerate answer"
                          >
                            <RefreshCw className="w-3.5 h-3.5" />
                            <span>Regenerate</span>
                          </button>

                          {msg.status !== "stopped" && (
                            <>
                              <button
                                type="button"
                                onClick={() => handleFeedback(msg.id, "up")}
                                aria-label="Helpful answer"
                                aria-pressed={feedbackSent[msg.id] === "up"}
                                className={`p-1 rounded hover:bg-[var(--paper-sunken)] cursor-pointer ${
                                  feedbackSent[msg.id] === "up" ? "text-[var(--sage)]" : ""
                                }`}
                              >
                                <ThumbsUp className="w-3.5 h-3.5" />
                              </button>
                              <button
                                type="button"
                                onClick={() => handleFeedback(msg.id, "down")}
                                aria-label="Unhelpful answer"
                                aria-pressed={feedbackSent[msg.id] === "down"}
                                className={`p-1 rounded hover:bg-[var(--paper-sunken)] cursor-pointer ${
                                  feedbackSent[msg.id] === "down" ? "text-[var(--oxblood)]" : ""
                                }`}
                              >
                                <ThumbsDown className="w-3.5 h-3.5" />
                              </button>
                            </>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </article>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Bottom composer */}
      <div className="border-t border-[var(--border)] bg-[var(--paper)] px-4 sm:px-8 py-4">
        <div className="max-w-3xl mx-auto">
          {uploadStatus && (
            <div className="mb-2 text-xs text-[var(--ochre)] px-2 flex items-center justify-between">
              <span>{uploadStatus}</span>
              <button
                type="button"
                onClick={() => setUploadStatus(null)}
                aria-label="Dismiss upload status"
                className="p-0.5 cursor-pointer"
              >
                <X className="w-3 h-3" />
              </button>
            </div>
          )}

          {scopeOpen && (
            <div className="mb-2 p-3 rounded-md border border-[var(--border)] bg-[var(--paper-elevated)] text-xs space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-medium">
                  Document scope ({scopedDocIds.length === 0 ? "Entire workspace" : `${scopedDocIds.length} selected`})
                </span>
                <div className="flex items-center gap-2">
                  {scopedDocIds.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setScopedDocIds([])}
                      className="underline text-[var(--ochre)] cursor-pointer"
                    >
                      Clear scope
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setScopeOpen(false)}
                    aria-label="Close document scope"
                    className="p-0.5 rounded hover:bg-[var(--paper-sunken)] cursor-pointer"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
              {(docsQuery.data?.items || []).length === 0 ? (
                <div className="text-[var(--ink-muted)]">No documents uploaded in this workspace yet.</div>
              ) : (
                <div className="flex flex-wrap gap-1.5 max-h-28 overflow-y-auto">
                  {(docsQuery.data?.items || []).map((doc) => {
                    const active = scopedDocIds.includes(doc.id);
                    return (
                      <button
                        key={doc.id}
                        type="button"
                        onClick={() =>
                          setScopedDocIds(
                            active ? scopedDocIds.filter((id) => id !== doc.id) : [...scopedDocIds, doc.id]
                          )
                        }
                        className={`px-2 py-1 rounded border cursor-pointer ${
                          active
                            ? "bg-[var(--ochre-bg)] border-[var(--ochre)] text-[var(--ochre)]"
                            : "bg-[var(--paper)] border-[var(--border)] text-[var(--ink-muted)] hover:text-[var(--ink)]"
                        }`}
                      >
                        {doc.title}
                        {doc.status !== "ready" ? ` (${doc.status})` : ""}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          <div className="rounded-lg border border-[var(--border-strong)] bg-[var(--paper-elevated)] focus-within:border-[var(--ochre)] rr-transition">
            <textarea
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  sendQuestion();
                }
              }}
              placeholder="Ask a question about your policies, contracts, or datasets… (Enter to send, Shift+Enter for newline)"
              aria-label="Ask a question"
              className="w-full resize-none bg-transparent px-4 pt-3 pb-2 text-[15px] outline-none placeholder:text-[var(--ink-muted)]"
            />
            <div className="px-3 pb-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--ink-muted)]">
              <div className="flex flex-wrap items-center gap-1.5">
                {canUpload && (
                  <>
                    <input
                      ref={fileInputRef}
                      type="file"
                      className="hidden"
                      accept=".pdf,.docx,.md,.markdown,.html,.htm,.txt,.csv,.xlsx"
                      onChange={handleQuickUpload}
                    />
                    <button
                      type="button"
                      onClick={() => fileInputRef.current?.click()}
                      title="Attach & upload document"
                      aria-label="Attach and upload document"
                      className="p-1.5 rounded hover:bg-[var(--paper-sunken)] hover:text-[var(--ink)] cursor-pointer"
                    >
                      <Paperclip className="w-4 h-4" />
                    </button>
                  </>
                )}

                <button
                  type="button"
                  onClick={() => setScopeOpen((s) => !s)}
                  aria-expanded={scopeOpen}
                  className="px-2 py-1 rounded border border-[var(--border)] hover:bg-[var(--paper-sunken)] cursor-pointer"
                >
                  Scope: {scopedDocIds.length === 0 ? "Workspace" : `${scopedDocIds.length} doc(s)`}
                </button>

                <select
                  aria-label="Route override"
                  value={routeOverride}
                  onChange={(e) => setRouteOverride(e.target.value as "" | "document" | "data" | "both")}
                  className="px-2 py-1 rounded border border-[var(--border)] bg-[var(--paper)] text-[var(--ink)] cursor-pointer"
                >
                  <option value="">Route: Auto</option>
                  <option value="document">Documents</option>
                  <option value="data">SQL Data</option>
                  <option value="both">Both</option>
                </select>

                {chatModels.length > 0 && (
                  <select
                    aria-label="Local chat model"
                    value={selectedModel}
                    onChange={(e) => setSelectedModel(e.target.value)}
                    className="px-2 py-1 rounded border border-[var(--border)] bg-[var(--paper)] text-[var(--ink)] cursor-pointer max-w-[160px]"
                  >
                    <option value="">Model: Default</option>
                    {chatModels.map((m) => (
                      <option key={m.name} value={m.name}>
                        {m.name}
                      </option>
                    ))}
                  </select>
                )}
              </div>

              <div className="flex items-center gap-2">
                {streamStage && <span className="hidden sm:inline text-[11px]">{streamStage}</span>}
                {streaming ? (
                  <button
                    type="button"
                    onClick={handleStop}
                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-[var(--oxblood)] text-white text-xs font-medium cursor-pointer"
                  >
                    <Square className="w-3 h-3 fill-current" />
                    Stop
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={!input.trim() || !ollamaHealthy}
                    onClick={() => sendQuestion()}
                    aria-label="Send question"
                    className="inline-flex items-center justify-center w-8 h-8 rounded bg-[var(--charcoal)] text-[#f6f3ee] disabled:opacity-35 cursor-pointer rr-transition hover:opacity-90"
                  >
                    <ArrowUp className="w-4 h-4" />
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
