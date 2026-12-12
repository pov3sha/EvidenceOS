import React, { useState } from "react";
import { apiFetch, setCsrfToken } from "@/lib/api/client";
import { useAppStore, type UserSummary, type WorkspaceSummary } from "@/lib/store";
import { ShieldCheck } from "lucide-react";

interface AuthScreenProps {
  needsSetup: boolean;
  onAuthenticated: () => void;
}

export const AuthScreen: React.FC<AuthScreenProps> = ({ needsSetup, onAuthenticated }) => {
  const setAuth = useAppStore((s) => s.setAuth);
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [workspaceName, setWorkspaceName] = useState("Research & Compliance");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      if (needsSetup) {
        const res = await apiFetch<{
          user: UserSummary;
          workspace: WorkspaceSummary;
          csrf_token: string;
        }>("/auth/setup", {
          method: "POST",
          body: JSON.stringify({
            email,
            display_name: displayName || email.split("@")[0],
            password,
            workspace_name: workspaceName,
          }),
        });
        setCsrfToken(res.csrf_token);
        setAuth(res.user, [res.workspace]);
      } else {
        const res = await apiFetch<{
          user: UserSummary;
          workspaces: WorkspaceSummary[];
          csrf_token: string;
        }>("/auth/login", {
          method: "POST",
          body: JSON.stringify({ email, password }),
        });
        setCsrfToken(res.csrf_token);
        setAuth(res.user, res.workspaces);
      }
      onAuthenticated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="min-h-screen flex items-center justify-center p-6 bg-[var(--paper)]">
      <div className="w-full max-w-md border border-[var(--border)] bg-[var(--paper-elevated)] rounded-lg p-8 shadow-sm">
        <div className="flex items-center gap-2.5 mb-2">
          <div className="w-7 h-7 rounded border border-[var(--ochre)]/50 bg-[var(--ochre-bg)] flex items-center justify-center text-[var(--ochre)]">
            <ShieldCheck className="w-4 h-4" />
          </div>
          <span className="text-sm font-medium tracking-wide uppercase text-[var(--ink-muted)]">Evidence OS</span>
        </div>

        <h1 className="font-reading text-2xl font-medium text-[var(--ink)] mt-3 mb-1">
          {needsSetup ? "Initialize your reading room" : "Sign in to Evidence OS"}
        </h1>
        <p className="text-sm text-[var(--ink-muted)] mb-6">
          {needsSetup
            ? "Create the initial owner account and workspace. No default credentials exist."
            : "Local-first enterprise retrieval with sentence-level verified citations."}
        </p>

        {error && (
          <div
            role="alert"
            className="mb-4 p-3 rounded border border-[var(--oxblood)]/40 bg-[var(--oxblood-bg)] text-[var(--oxblood)] text-sm"
          >
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor="auth-email" className="block text-xs font-medium text-[var(--ink-muted)] mb-1">
              Work Email
            </label>
            <input
              id="auth-email"
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@company.com"
              className="w-full px-3 py-2 text-sm rounded border border-[var(--border-strong)] bg-[var(--paper)] text-[var(--ink)]"
            />
          </div>

          {needsSetup && (
            <>
              <div>
                <label htmlFor="auth-name" className="block text-xs font-medium text-[var(--ink-muted)] mb-1">
                  Display Name
                </label>
                <input
                  id="auth-name"
                  type="text"
                  required
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="Alex Rivera"
                  className="w-full px-3 py-2 text-sm rounded border border-[var(--border-strong)] bg-[var(--paper)] text-[var(--ink)]"
                />
              </div>
              <div>
                <label htmlFor="auth-ws" className="block text-xs font-medium text-[var(--ink-muted)] mb-1">
                  Initial Workspace
                </label>
                <input
                  id="auth-ws"
                  type="text"
                  required
                  value={workspaceName}
                  onChange={(e) => setWorkspaceName(e.target.value)}
                  className="w-full px-3 py-2 text-sm rounded border border-[var(--border-strong)] bg-[var(--paper)] text-[var(--ink)]"
                />
              </div>
            </>
          )}

          <div>
            <label htmlFor="auth-pw" className="block text-xs font-medium text-[var(--ink-muted)] mb-1">
              Password {needsSetup && <span className="text-[var(--ink-muted)]">(min 10 characters)</span>}
            </label>
            <input
              id="auth-pw"
              type="password"
              required
              minLength={needsSetup ? 10 : 1}
              autoComplete={needsSetup ? "new-password" : "current-password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full px-3 py-2 text-sm rounded border border-[var(--border-strong)] bg-[var(--paper)] text-[var(--ink)]"
            />
          </div>

          <button
            type="submit"
            disabled={submitting}
            className="w-full py-2.5 px-4 text-sm font-medium rounded bg-[var(--charcoal)] text-[#f6f3ee] hover:opacity-90 disabled:opacity-50 cursor-pointer rr-transition"
          >
            {submitting ? "Working..." : needsSetup ? "Create Owner Account" : "Sign In"}
          </button>
        </form>
      </div>
    </main>
  );
};

