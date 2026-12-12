import React, { useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Check, Copy } from "lucide-react";

export interface CitationChipInfo {
  id: string;
  citation_number: number;
  document_title?: string;
  verdict?: string;
}

interface SafeMarkdownProps {
  content: string;
  citations?: CitationChipInfo[];
  onCitationClick?: (citationNumber: number, citationId?: string) => void;
}

const SAFE_URL_PROTOCOLS = new Set(["http:", "https:", "mailto:"]);

function sanitizeUrl(url?: string): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url, window.location.origin);
    if (!SAFE_URL_PROTOCOLS.has(parsed.protocol)) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

function CodeBlock({ className, children }: { className?: string; children: React.ReactNode }) {
  const [copied, setCopied] = useState(false);
  const text = String(children).replace(/\n$/, "");
  const isBlock = Boolean(className) || text.includes("\n");

  if (!isBlock) {
    return (
      <code className="font-mono-code text-[0.86em] px-1.5 py-0.5 rounded bg-[var(--paper-sunken)] border border-[var(--border)]">
        {children}
      </code>
    );
  }

  return (
    <div className="my-3 rounded-md border border-[var(--border)] bg-[var(--paper-sunken)] overflow-hidden">
      <div className="flex items-center justify-between px-3 py-1.5 border-b border-[var(--border)] text-xs text-[var(--ink-muted)]">
        <span className="font-mono-code">{(className || "").replace("language-", "") || "code"}</span>
        <button
          type="button"
          onClick={() => {
            navigator.clipboard?.writeText(text).catch(() => {});
            setCopied(true);
            setTimeout(() => setCopied(false), 1600);
          }}
          className="inline-flex items-center gap-1 hover:text-[var(--ink)] cursor-pointer"
          aria-label="Copy code block"
        >
          {copied ? <Check className="w-3.5 h-3.5 text-[var(--sage)]" /> : <Copy className="w-3.5 h-3.5" />}
          <span>{copied ? "Copied" : "Copy"}</span>
        </button>
      </div>
      <pre className="p-3 overflow-x-auto text-[13px] leading-relaxed font-mono-code m-0">
        <code>{text}</code>
      </pre>
    </div>
  );
}

/**
 * Renders Markdown with raw HTML disabled, remote images blocked (prevents tracking-pixel exfiltration),
 * unsafe link schemes stripped, and inline `[1]` citation chips wired to the Evidence Drawer.
 */
export const SafeMarkdown: React.FC<SafeMarkdownProps> = ({ content, citations = [], onCitationClick }) => {
  const citByNum = new Map<number, CitationChipInfo>();
  for (const c of citations) {
    if (!citByNum.has(c.citation_number)) citByNum.set(c.citation_number, c);
  }

  function renderTextWithChips(text: string): React.ReactNode {
    const parts = text.split(/(\[\d+\])/g);
    if (parts.length === 1) return text;
    return parts.map((part, idx) => {
      const m = part.match(/^\[(\d+)\]$/);
      if (!m) return <React.Fragment key={idx}>{part}</React.Fragment>;
      const num = Number(m[1]);
      const meta = citByNum.get(num);
      return (
        <button
          key={idx}
          type="button"
          onClick={() => onCitationClick?.(num, meta?.id)}
          title={meta?.document_title ? `Source [${num}]: ${meta.document_title}` : `Inspect citation [${num}]`}
          aria-label={`Inspect citation ${num}${meta?.document_title ? ` from ${meta.document_title}` : ""}`}
          className="inline-flex items-center justify-center align-baseline mx-0.5 px-1.5 py-0.25 text-[11px] font-sans font-medium rounded border border-[var(--ochre)]/40 bg-[var(--ochre-bg)] text-[var(--ochre)] hover:border-[var(--ochre)] cursor-pointer rr-transition"
        >
          {num}
        </button>
      );
    });
  }

  function transformChildren(children: React.ReactNode): React.ReactNode {
    return React.Children.map(children, (child) => {
      if (typeof child === "string") return renderTextWithChips(child);
      return child;
    });
  }

  return (
    <div className="font-reading text-[16.5px] space-y-3 text-[var(--ink)]">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        skipHtml={true}
        components={{
          p: ({ children }) => <p className="m-0 leading-[1.72]">{transformChildren(children)}</p>,
          li: ({ children }) => <li className="leading-[1.68]">{transformChildren(children)}</li>,
          ul: ({ children }) => <ul className="list-disc pl-5 space-y-1 my-2">{children}</ul>,
          ol: ({ children }) => <ol className="list-decimal pl-5 space-y-1 my-2">{children}</ol>,
          strong: ({ children }) => <strong className="font-semibold">{transformChildren(children)}</strong>,
          blockquote: ({ children }) => (
            <blockquote className="border-l-2 border-[var(--ochre)] pl-4 my-3 text-[var(--ink-muted)] italic">
              {children}
            </blockquote>
          ),
          code: ({ className, children }) => <CodeBlock className={className}>{children}</CodeBlock>,
          a: ({ href, children }) => {
            const safe = sanitizeUrl(href);
            if (!safe) return <span className="underline decoration-dotted">{children}</span>;
            return (
              <a
                href={safe}
                target="_blank"
                rel="noopener noreferrer nofollow"
                className="underline decoration-[var(--ochre)]/60 underline-offset-2 hover:text-[var(--ochre)]"
              >
                {children}
              </a>
            );
          },
          // Block remote images to prevent data exfiltration via Markdown tracking URLs
          img: ({ alt }) => (
            <span className="inline-block text-xs font-sans px-2 py-0.5 rounded bg-[var(--paper-sunken)] border border-[var(--border)] text-[var(--ink-muted)]">
              [Remote image blocked{alt ? `: ${alt}` : ""}]
            </span>
          ),
          table: ({ children }) => (
            <div className="overflow-x-auto my-3 border border-[var(--border)] rounded-md">
              <table className="w-full text-sm font-sans border-collapse">{children}</table>
            </div>
          ),
          th: ({ children }) => (
            <th className="text-left px-3 py-2 bg-[var(--paper-sunken)] border-b border-[var(--border)] font-medium">
              {children}
            </th>
          ),
          td: ({ children }) => <td className="px-3 py-2 border-b border-[var(--border)]">{children}</td>,
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
};

