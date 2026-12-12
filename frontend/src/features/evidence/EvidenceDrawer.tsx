import React, { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { X, FileText, Layers, Activity } from "lucide-react";
import { apiFetch } from "@/lib/api/client";
import { useAppStore } from "@/lib/store";

interface CitationDetail {
  id: string;
  citation_number: number;
  verdict: string;
  document_id: string;
  document_title: string;
  document_version_id: string;
  version_number: number;
  is_current_version: boolean;
  filename: string;
  mime_type: string;
  effective_date?: string | null;
  heading_path: string;
  page_number?: number | null;
  char_start: number;
  char_end: number;
  bbox?: { x0: number; y0: number; x1: number; y1: number } | null;
  passage: string;
  context_before: string;
  highlight: string;
  context_after: string;
  file_url: string;
}

interface TracePayload {
  trace: {
    query_text: string;
    rewritten_query?: string;
    rrf_k: number;
    embed_ms: number;
    bm25_ms: number;
    vector_ms: number;
    rrf_ms: number;
    first_stage_ms: number;
    rerank_ms: number;
    rerank_method: string;
    reranked: boolean;
    sufficiency_score: number;
    abstained: boolean;
    cache_hit: boolean;
  } | null;
  candidates: Array<{
    chunk_id: string;
    document_title: string;
    version_number: number;
    heading_path: string;
    page_number?: number | null;
    excerpt: string;
    bm25_rank?: number | null;
    bm25_score?: number | null;
    vector_rank?: number | null;
    vector_score?: number | null;
    rrf_score: number;
    rerank_score?: number | null;
    final_rank: number;
    included_in_context: boolean;
  }>;
}

function PdfPageCanvas({
  fileUrl,
  pageNumber,
  bbox,
}: {
  fileUrl: string;
  pageNumber: number;
  bbox?: { x0: number; y0: number; x1: number; y1: number } | null;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const pdfjs = await import("pdfjs-dist");
        pdfjs.GlobalWorkerOptions.workerSrc = new URL(
          "pdfjs-dist/build/pdf.worker.min.mjs",
          import.meta.url
        ).toString();
        const loadingTask = pdfjs.getDocument({ url: fileUrl, withCredentials: true });
        const pdf = await loadingTask.promise;
        if (cancelled) return;
        const page = await pdf.getPage(Math.min(Math.max(1, pageNumber), pdf.numPages));
        const viewport = page.getViewport({ scale: 1.25 });
        const canvas = canvasRef.current;
        if (!canvas || cancelled) return;
        canvas.width = viewport.width;
        canvas.height = viewport.height;
        const ctx = canvas.getContext("2d");
        if (!ctx) return;
        await page.render({ canvasContext: ctx, viewport }).promise;
        if (bbox && !cancelled) {
          ctx.fillStyle = "rgba(156, 102, 21, 0.25)";
          ctx.strokeStyle = "rgba(156, 102, 21, 0.85)";
          ctx.lineWidth = 2;
          const x = bbox.x0 * viewport.width;
          const y = bbox.y0 * viewport.height;
          const w = (bbox.x1 - bbox.x0) * viewport.width;
          const h = (bbox.y1 - bbox.y0) * viewport.height;
          ctx.fillRect(x, y, w, h);
          ctx.strokeRect(x, y, w, h);
        }
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : "Unable to render PDF page.");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [fileUrl, pageNumber, bbox]);

  if (error) {
    return <p className="text-xs text-[var(--oxblood)] p-3">{error}</p>;
  }
  return (
    <div className="overflow-auto border border-[var(--border)] rounded bg-white p-2">
      <canvas ref={canvasRef} className="max-w-full h-auto block mx-auto" />
    </div>
  );
}

export const EvidenceDrawer: React.FC = () => {
  const workspaceId = useAppStore((s) => s.activeWorkspaceId);
  const drawer = useAppStore((s) => s.evidenceDrawer);
  const closeDrawer = useAppStore((s) => s.closeEvidenceDrawer);
  const [activeTab, setActiveTab] = useState<"passage" | "pdf" | "trace">(drawer?.tab || "passage");
  const [expandedChunkId, setExpandedChunkId] = useState<string | null>(null);

  useEffect(() => {
    if (drawer?.tab) setActiveTab(drawer.tab);
    if (drawer?.chunkId) setExpandedChunkId(drawer.chunkId);
  }, [drawer]);

  const citationQuery = useQuery({
    queryKey: ["citation", workspaceId, drawer?.citationId],
    queryFn: () =>
      apiFetch<CitationDetail>(`/workspaces/${workspaceId}/citations/${drawer?.citationId}`),
    enabled: Boolean(workspaceId && drawer?.citationId),
  });

  const traceQuery = useQuery({
    queryKey: ["trace", workspaceId, drawer?.messageId],
    queryFn: () =>
      apiFetch<TracePayload>(`/workspaces/${workspaceId}/messages/${drawer?.messageId}/trace`),
    enabled: Boolean(workspaceId && drawer?.messageId),
  });

  if (!drawer) return null;

  const cit = citationQuery.data;
  const trace = traceQuery.data?.trace;
  const candidates = traceQuery.data?.candidates || [];

  return (
    <aside
      aria-label="Evidence and retrieval trace"
      className="w-full md:w-[440px] lg:w-[480px] shrink-0 border-l border-[var(--border)] bg-[var(--paper-elevated)] flex flex-col h-full min-h-0"
    >
      <div className="px-4 py-3 border-b border-[var(--border)] flex items-center justify-between">
        <div className="flex items-center gap-1 text-xs font-medium">
          <button
            type="button"
            onClick={() => setActiveTab("passage")}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded cursor-pointer ${
              activeTab === "passage"
                ? "bg-[var(--paper-sunken)] text-[var(--ink)]"
                : "text-[var(--ink-muted)] hover:text-[var(--ink)]"
            }`}
          >
            <FileText className="w-3.5 h-3.5" />
            Passage
          </button>
          {cit?.mime_type === "application/pdf" && (
            <button
              type="button"
              onClick={() => setActiveTab("pdf")}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded cursor-pointer ${
                activeTab === "pdf"
                  ? "bg-[var(--paper-sunken)] text-[var(--ink)]"
                  : "text-[var(--ink-muted)] hover:text-[var(--ink)]"
              }`}
            >
              <Layers className="w-3.5 h-3.5" />
              PDF Page
            </button>
          )}
          <button
            type="button"
            onClick={() => setActiveTab("trace")}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded cursor-pointer ${
              activeTab === "trace"
                ? "bg-[var(--paper-sunken)] text-[var(--ink)]"
                : "text-[var(--ink-muted)] hover:text-[var(--ink)]"
            }`}
          >
            <Activity className="w-3.5 h-3.5" />
            Trace
          </button>
        </div>
        <button
          type="button"
          onClick={closeDrawer}
          aria-label="Close evidence drawer"
          className="p-1 rounded hover:bg-[var(--paper-sunken)] cursor-pointer"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-4 space-y-4">
        {activeTab === "passage" && (
          <>
            {!drawer.citationId ? (
              (() => {
                const usedCandidates = candidates.filter((c) => c.included_in_context);
                const fallbackCand =
                  (drawer.chunkId ? candidates.find((c) => c.chunk_id === drawer.chunkId) : undefined) ||
                  (drawer.citationNumber && drawer.citationNumber >= 1
                    ? usedCandidates[drawer.citationNumber - 1] || candidates[drawer.citationNumber - 1]
                    : undefined);
                if (fallbackCand) {
                  return (
                    <div className="space-y-3">
                      <div className="pb-3 border-b border-[var(--border)]">
                        <div className="text-xs uppercase tracking-wider text-[var(--ochre)] font-medium">
                          {drawer.citationNumber ? `Source [${drawer.citationNumber}]` : `Passage #${fallbackCand.final_rank}`}
                        </div>
                        <h2 className="font-reading text-lg font-medium mt-1 mb-0.5 text-[var(--ink)]">
                          {fallbackCand.document_title}
                        </h2>
                        <div className="text-xs text-[var(--ink-muted)] flex flex-wrap gap-x-2 gap-y-0.5">
                          <span>Version {fallbackCand.version_number}</span>
                          {fallbackCand.page_number && <span>· Page {fallbackCand.page_number}</span>}
                          {fallbackCand.heading_path && <span>· {fallbackCand.heading_path}</span>}
                        </div>
                      </div>
                      <div className="font-reading text-[15px] leading-relaxed whitespace-pre-wrap p-3.5 rounded bg-[var(--paper)] border border-[var(--border)]">
                        <mark className="bg-[var(--ochre-bg)] text-[var(--ink)] px-0.5 rounded">
                          {fallbackCand.excerpt}
                        </mark>
                      </div>
                    </div>
                  );
                }
                return (
                  <p className="text-sm text-[var(--ink-muted)]">
                    {traceQuery.isLoading
                      ? "Loading source passage…"
                      : "Select any numbered citation chip in a finalized answer to inspect the exact highlighted source passage."}
                  </p>
                );
              })()
            ) : citationQuery.isLoading ? (
              <p className="text-sm text-[var(--ink-muted)]">Loading source passage…</p>
            ) : cit ? (
              <div className="space-y-3">
                <div className="pb-3 border-b border-[var(--border)]">
                  <div className="text-xs uppercase tracking-wider text-[var(--ochre)] font-medium">
                    Citation [{cit.citation_number}] · {cit.verdict}
                  </div>
                  <h2 className="font-reading text-lg font-medium mt-1 mb-0.5 text-[var(--ink)]">
                    {cit.document_title}
                  </h2>
                  <div className="text-xs text-[var(--ink-muted)] flex flex-wrap gap-x-2 gap-y-0.5">
                    <span>Version {cit.version_number}{cit.is_current_version ? " (current)" : " (historical)"}</span>
                    {cit.effective_date && <span>· Effective {cit.effective_date}</span>}
                    {cit.page_number && <span>· Page {cit.page_number}</span>}
                    {cit.heading_path && <span>· {cit.heading_path}</span>}
                  </div>
                </div>

                <div className="font-reading text-[15px] leading-relaxed whitespace-pre-wrap p-3.5 rounded bg-[var(--paper)] border border-[var(--border)]">
                  {cit.context_before && <span className="text-[var(--ink-muted)]">{cit.context_before}</span>}
                  <mark className="bg-[var(--ochre-bg)] text-[var(--ink)] px-0.5 rounded">
                    {cit.highlight || cit.passage}
                  </mark>
                  {cit.context_after && <span className="text-[var(--ink-muted)]">{cit.context_after}</span>}
                </div>

                <div className="text-[11px] font-mono-code text-[var(--ink-muted)]">
                  Offsets: {cit.char_start}–{cit.char_end} · File: {cit.filename}
                </div>
              </div>
            ) : (
              <p className="text-sm text-[var(--oxblood)]">Unable to load citation (permission or version check failed).</p>
            )}
          </>
        )}

        {activeTab === "pdf" && cit && (
          <PdfPageCanvas
            fileUrl={cit.file_url}
            pageNumber={cit.page_number || 1}
            bbox={cit.bbox}
          />
        )}

        {activeTab === "trace" && (
          <>
            {traceQuery.isLoading ? (
              <p className="text-sm text-[var(--ink-muted)]">Loading retrieval trace…</p>
            ) : !trace ? (
              <p className="text-sm text-[var(--ink-muted)]">No retrieval trace recorded for this message.</p>
            ) : (
              <div className="space-y-4">
                <div className="p-3 rounded bg-[var(--paper)] border border-[var(--border)] text-xs space-y-1.5">
                  <div className="font-medium text-[var(--ink)]">Stage Latencies &amp; Method</div>
                  <div className="grid grid-cols-2 gap-1.5 font-mono-code text-[11px] text-[var(--ink-muted)]">
                    <span>First-stage: {trace.first_stage_ms} ms</span>
                    <span>Rerank: {trace.rerank_ms} ms</span>
                    <span>Embed: {trace.embed_ms} ms</span>
                    <span>BM25: {trace.bm25_ms} ms</span>
                    <span>Vector: {trace.vector_ms} ms</span>
                    <span>RRF (k={trace.rrf_k}): {trace.rrf_ms} ms</span>
                  </div>
                  <div className="text-[11px] text-[var(--ink-muted)] pt-1 border-t border-[var(--border)]">
                    Reranker: <span className="font-mono-code">{trace.rerank_method}</span> · Sufficiency:{" "}
                    <span className="font-mono-code">{trace.sufficiency_score}</span>
                    {trace.cache_hit ? " · Cache hit" : ""}
                  </div>
                </div>

                <div className="space-y-2">
                  <div className="text-xs font-medium text-[var(--ink)]">
                    Retrieved Passages ({candidates.length})
                  </div>
                  {candidates.map((c) => {
                    const isExpanded = expandedChunkId === c.chunk_id;
                    return (
                      <button
                        key={c.chunk_id}
                        type="button"
                        onClick={() => setExpandedChunkId(isExpanded ? null : c.chunk_id)}
                        className={`w-full text-left p-3 rounded border text-xs space-y-1.5 cursor-pointer rr-transition ${
                          isExpanded
                            ? "bg-[var(--paper)] border-[var(--ochre)]"
                            : c.included_in_context
                              ? "bg-[var(--paper)] border-[var(--ochre)]/45 hover:border-[var(--ochre)]"
                              : "bg-[var(--paper-sunken)]/50 border-[var(--border)] opacity-85 hover:opacity-100"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium text-[var(--ink)] truncate">
                            #{c.final_rank} · {c.document_title} (v{c.version_number})
                          </span>
                          {c.included_in_context && (
                            <span className="shrink-0 text-[10px] px-1.5 py-0.5 rounded bg-[var(--sage-bg)] text-[var(--sage)]">
                              Used
                            </span>
                          )}
                        </div>
                        <div className="flex flex-wrap gap-2 font-mono-code text-[11px] text-[var(--ink-muted)]">
                          <span>BM25: {c.bm25_rank ? `#${c.bm25_rank}` : "—"}</span>
                          <span>Vec: {c.vector_rank ? `#${c.vector_rank}` : "—"}</span>
                          <span>RRF: {c.rrf_score.toFixed(4)}</span>
                          <span>
                            Rerank:{" "}
                            {c.rerank_score !== null && c.rerank_score !== undefined ? c.rerank_score.toFixed(4) : "—"}
                          </span>
                        </div>
                        <p
                          className={`font-reading text-[13px] text-[var(--ink)] m-0 ${
                            isExpanded ? "whitespace-pre-wrap" : "line-clamp-3"
                          }`}
                        >
                          {c.excerpt}
                        </p>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
};

