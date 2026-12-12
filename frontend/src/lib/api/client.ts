/**
 * Typed HTTP & SSE client for Evidence OS `/api/v1`.
 * Automatically attaches `X-CSRF-Token` from the server-issued cookie on mutating requests
 * and parses RFC 9457 Problem Details errors.
 */
import type { paths } from "./schema";

export type ApiPaths = paths;

export class ApiError extends Error {
  status: number;
  code: string;
  detail: string;

  constructor(status: number, code: string, detail: string) {
    super(detail);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

function getCookie(name: string): string | null {
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}

let memoryCsrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  memoryCsrfToken = token;
}

export function getCsrfToken(): string {
  return memoryCsrfToken || getCookie("evidence_csrf") || "";
}

export async function apiFetch<T = unknown>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const method = (options.method || "GET").toUpperCase();
  const headers = new Headers(options.headers || {});
  if (!(options.body instanceof FormData) && !headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    const csrf = getCsrfToken();
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }

  const res = await fetch(`/api/v1${path}`, {
    ...options,
    method,
    headers,
    credentials: "include",
  });

  if (!res.ok) {
    let code = "http_error";
    let detail = `Request failed with status ${res.status}`;
    try {
      const problem = await res.json();
      code = problem.code || code;
      detail = problem.detail || problem.title || detail;
    } catch {
      // ignore
    }
    throw new ApiError(res.status, code, detail);
  }

  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    return (await res.json()) as T;
  }
  return (await res.text()) as unknown as T;
}

export interface SSEEvent {
  id: string;
  event: string;
  data: Record<string, unknown>;
}

export async function streamSSE(
  path: string,
  body: Record<string, unknown>,
  onEvent: (ev: SSEEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  const csrf = getCsrfToken();
  if (csrf) headers["X-CSRF-Token"] = csrf;

  const res = await fetch(`/api/v1${path}`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
    credentials: "include",
    signal,
  });

  if (!res.ok) {
    let detail = `Stream failed (${res.status})`;
    let code = "stream_error";
    try {
      const p = await res.json();
      detail = p.detail || detail;
      code = p.code || code;
    } catch {
      // ignore
    }
    throw new ApiError(res.status, code, detail);
  }

  const reader = res.body?.getReader();
  if (!reader) return;
  const decoder = new TextDecoder();
  let buffer = "";

  function emitFrame(frame: string) {
    let id = "";
    let event = "message";
    let dataStr = "";
    for (const rawLine of frame.split("\n")) {
      const line = rawLine.replace(/\r$/, "");
      if (line.startsWith("id:")) id = line.slice(3).trim();
      else if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) {
        const piece = line.startsWith("data: ") ? line.slice(6) : line.slice(5);
        dataStr += (dataStr ? "\n" : "") + piece;
      }
    }
    if (!dataStr) return;
    try {
      onEvent({ id, event, data: JSON.parse(dataStr) });
    } catch {
      // ignore malformed chunk
    }
  }

  while (true) {
    const { done, value } = await reader.read();
    if (value) {
      buffer += decoder.decode(value, { stream: !done }).replace(/\r\n/g, "\n");
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";
      for (const frame of frames) {
        if (frame.trim()) emitFrame(frame);
      }
    }
    if (done) {
      const tail = (buffer + decoder.decode()).replace(/\r\n/g, "\n").trim();
      if (tail) {
        for (const frame of tail.split("\n\n")) {
          if (frame.trim()) emitFrame(frame);
        }
      }
      break;
    }
  }
}

