import React, { Suspense, lazy, useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { apiFetch } from "@/lib/api/client";
import { useAppStore } from "@/lib/store";
import type { ConstellationEdge, ConstellationNode } from "./EvidenceConstellation3D";

// Strict lazy import so Three.js NEVER enters the main chat bundle!
const LazyConstellation3D = lazy(() => import("./EvidenceConstellation3D"));

class ThreeErrorBoundary extends React.Component<
  { onFallback: () => void; children: React.ReactNode },
  { hasError: boolean }
> {
  constructor(props: { onFallback: () => void; children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError(): { hasError: boolean } {
    return { hasError: true };
  }

  componentDidCatch() {
    this.props.onFallback();
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="p-6 text-center text-xs text-[var(--ink-muted)]">
          3D WebGL view unavailable in this browser — switched to 2D accessible list.
        </div>
      );
    }
    return this.props.children;
  }
}

function canUse3D(): boolean {
  if (typeof window === "undefined") return false;
  if (window.innerWidth < 768) return false;
  if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return false;
  try {
    const c = document.createElement("canvas");
    return Boolean(c.getContext("webgl2") || c.getContext("webgl"));
  } catch {
    return false;
  }
}

export const EvidenceConstellationModal: React.FC = () => {
  const workspaceId = useAppStore((s) => s.activeWorkspaceId);
  const messageId = useAppStore((s) => s.constellationMessageId);
  const setMessageId = useAppStore((s) => s.setConstellationMessageId);
  const openEvidenceDrawer = useAppStore((s) => s.openEvidenceDrawer);
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [mode, setMode] = useState<"3d" | "2d">(() => (canUse3D() ? "3d" : "2d"));
  const [selectedNode, setSelectedNode] = useState<ConstellationNode | null>(null);

  const traceQuery = useQuery({
    queryKey: ["trace", workspaceId, messageId],
    queryFn: () =>
      apiFetch<{
        constellation: { nodes: ConstellationNode[]; edges: ConstellationEdge[] };
      }>(`/workspaces/${workspaceId}/messages/${messageId}/trace`),
    enabled: Boolean(workspaceId && messageId),
  });

  useEffect(() => {
    const d = dialogRef.current;
    if (!d) return;
    if (messageId && !d.open) {
      setSelectedNode(null);
      setMode(canUse3D() ? "3d" : "2d");
      d.showModal();
    } else if (!messageId && d.open) {
      d.close();
    }
  }, [messageId]);

  const nodes = traceQuery.data?.constellation?.nodes || [];
  const edges = traceQuery.data?.constellation?.edges || [];

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby="constellation-title"
      onClose={() => setMessageId(null)}
      onClick={(e) => {
        if (e.target === dialogRef.current) setMessageId(null);
      }}
      className="m-auto w-[95vw] max-w-4xl rounded-lg border border-[var(--border-strong)] bg-[var(--paper-elevated)] text-[var(--ink)] p-0 shadow-xl"
    >
      <div className="px-5 py-3.5 border-b border-[var(--border)] flex items-center justify-between gap-4">
        <div>
          <h1 id="constellation-title" className="font-reading text-lg font-medium m-0">
            Evidence Constellation
          </h1>
          <p className="text-xs text-[var(--ink-muted)] m-0">
            Real claims, retrieved passages (depth = rerank rank), and source documents for this answer.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="flex rounded border border-[var(--border)] overflow-hidden text-xs">
            <button
              type="button"
              onClick={() => setMode("3d")}
              disabled={!canUse3D()}
              className={`px-2.5 py-1 cursor-pointer disabled:opacity-40 ${
                mode === "3d" ? "bg-[var(--charcoal)] text-[#f6f3ee]" : "bg-[var(--paper)]"
              }`}
            >
              3D View
            </button>
            <button
              type="button"
              onClick={() => setMode("2d")}
              className={`px-2.5 py-1 cursor-pointer ${
                mode === "2d" ? "bg-[var(--charcoal)] text-[#f6f3ee]" : "bg-[var(--paper)]"
              }`}
            >
              2D Accessible List
            </button>
          </div>
          <button
            type="button"
            onClick={() => setMessageId(null)}
            aria-label="Close Evidence Constellation"
            className="p-1.5 rounded hover:bg-[var(--paper-sunken)] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      <div className="p-5 space-y-4">
        {traceQuery.isLoading ? (
          <div className="h-[320px] flex items-center justify-center text-sm text-[var(--ink-muted)]">
            Loading answer evidence graph…
          </div>
        ) : nodes.length === 0 ? (
          <div className="p-8 text-center text-sm text-[var(--ink-muted)]">
            No retrieved evidence nodes recorded for this answer.
          </div>
        ) : mode === "3d" ? (
          <ThreeErrorBoundary onFallback={() => setMode("2d")}>
            <Suspense
              fallback={
                <div className="h-[420px] flex items-center justify-center text-xs text-[var(--ink-muted)]">
                  Loading 3D constellation chunk…
                </div>
              }
            >
              <LazyConstellation3D nodes={nodes} edges={edges} onSelectNode={setSelectedNode} />
            </Suspense>
          </ThreeErrorBoundary>
        ) : (
          <div className="max-h-[420px] overflow-y-auto space-y-2" role="list" aria-label="Evidence graph nodes">
            {nodes.map((n) => (
              <button
                key={n.id}
                type="button"
                role="listitem"
                onClick={() => setSelectedNode(n)}
                className={`w-full text-left p-3 rounded border cursor-pointer rr-transition ${
                  selectedNode?.id === n.id
                    ? "border-[var(--ochre)] bg-[var(--ochre-bg)]/40"
                    : "border-[var(--border)] bg-[var(--paper)] hover:bg-[var(--paper-sunken)]"
                }`}
              >
                <div className="flex items-center justify-between text-xs">
                  <span className="uppercase tracking-wider text-[10px] font-medium text-[var(--ochre)]">
                    {n.kind}
                  </span>
                  {n.final_rank && (
                    <span className="font-mono-code text-[var(--ink-muted)]">
                      Rank #{n.final_rank}
                      {n.rerank_score !== null && n.rerank_score !== undefined ? ` · ${n.rerank_score.toFixed(3)}` : ""}
                    </span>
                  )}
                  {n.verdict && <span className="text-[var(--sage)]">{n.verdict}</span>}
                </div>
                <div className="text-sm font-medium mt-0.5">{n.label}</div>
                {n.excerpt && <p className="font-reading text-xs text-[var(--ink-muted)] mt-1 m-0">{n.excerpt}</p>}
              </button>
            ))}
          </div>
        )}

        {selectedNode && (
          <div className="p-3.5 rounded border border-[var(--border)] bg-[var(--paper)] flex flex-wrap items-center justify-between gap-3 text-xs">
            <div className="min-w-0 flex-1">
              <div className="uppercase text-[10px] text-[var(--ochre)] font-medium">{selectedNode.kind}</div>
              <div className="font-medium text-sm text-[var(--ink)]">{selectedNode.label}</div>
              {selectedNode.excerpt && (
                <p className="font-reading text-xs text-[var(--ink-muted)] mt-1 m-0">{selectedNode.excerpt}</p>
              )}
            </div>
            {messageId && (
              <button
                type="button"
                onClick={() => {
                  openEvidenceDrawer({
                    messageId,
                    chunkId: selectedNode.chunk_id,
                    tab: selectedNode.chunk_id ? "passage" : "trace",
                  });
                  setMessageId(null);
                }}
                className="px-3 py-1.5 rounded bg-[var(--charcoal)] text-[#f6f3ee] cursor-pointer shrink-0"
              >
                Inspect in Drawer
              </button>
            )}
          </div>
        )}
      </div>
    </dialog>
  );
};

