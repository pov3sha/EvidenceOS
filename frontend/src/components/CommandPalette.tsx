import React, { useEffect, useRef, useState } from "react";
import { BookOpen, Clock, MessageSquarePlus, Moon, Search, Settings, Sun, Monitor } from "lucide-react";
import { useAppStore } from "@/lib/store";

export const CommandPalette: React.FC = () => {
  const open = useAppStore((s) => s.commandPaletteOpen);
  const setOpen = useAppStore((s) => s.setCommandPaletteOpen);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const setActiveConversationId = useAppStore((s) => s.setActiveConversationId);
  const setTheme = useAppStore((s) => s.setTheme);
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [query, setQuery] = useState("");

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen(!open);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, setOpen]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      setQuery("");
      dialog.showModal();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open]);

  const commands = [
    {
      id: "new-ask",
      label: "New Question",
      hint: "Ask",
      icon: MessageSquarePlus,
      action: () => {
        setActiveConversationId(null);
        setActiveView("ask");
      },
    },
    { id: "history", label: "Open Conversation History", hint: "History", icon: Clock, action: () => setActiveView("history") },
    { id: "library", label: "Open Document Library & Conflicts", hint: "Library", icon: BookOpen, action: () => setActiveView("library") },
    { id: "settings", label: "Open Settings & Local Models", hint: "Settings", icon: Settings, action: () => setActiveView("settings") },
    { id: "theme-light", label: "Switch Theme: Light (Reading Paper)", hint: "Theme", icon: Sun, action: () => setTheme("light") },
    { id: "theme-dark", label: "Switch Theme: Dark (Charcoal)", hint: "Theme", icon: Moon, action: () => setTheme("dark") },
    { id: "theme-system", label: "Switch Theme: Follow System", hint: "Theme", icon: Monitor, action: () => setTheme("system") },
  ];

  const filtered = commands.filter((c) => c.label.toLowerCase().includes(query.trim().toLowerCase()));

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby="cmd-palette-title"
      onClose={() => setOpen(false)}
      onClick={(e) => {
        if (e.target === dialogRef.current) setOpen(false);
      }}
      className="m-auto w-full max-w-lg rounded-lg border border-[var(--border-strong)] bg-[var(--paper-elevated)] text-[var(--ink)] p-0 shadow-xl"
    >
      <div className="p-3 border-b border-[var(--border)] flex items-center gap-2">
        <Search className="w-4 h-4 text-[var(--ink-muted)] shrink-0" />
        <h1 id="cmd-palette-title" className="sr-only">
          Command Palette
        </h1>
        <input
          type="search"
          autoFocus
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Jump to view, new question, or theme..."
          className="w-full bg-transparent text-sm outline-none placeholder:text-[var(--ink-muted)]"
        />
        <button
          type="button"
          onClick={() => setOpen(false)}
          className="text-xs px-1.5 py-0.5 rounded border border-[var(--border)] text-[var(--ink-muted)] cursor-pointer"
        >
          Esc
        </button>
      </div>
      <div className="max-h-72 overflow-y-auto p-1.5">
        {filtered.length === 0 ? (
          <p className="text-xs text-[var(--ink-muted)] px-3 py-6 text-center">No matching commands.</p>
        ) : (
          filtered.map((cmd) => {
            const Icon = cmd.icon;
            return (
              <button
                key={cmd.id}
                type="button"
                onClick={() => {
                  cmd.action();
                  setOpen(false);
                }}
                className="w-full flex items-center justify-between px-3 py-2 text-sm rounded hover:bg-[var(--paper-sunken)] cursor-pointer text-left rr-transition"
              >
                <span className="flex items-center gap-2.5">
                  <Icon className="w-4 h-4 text-[var(--ink-muted)]" />
                  <span>{cmd.label}</span>
                </span>
                <span className="text-xs text-[var(--ink-muted)]">{cmd.hint}</span>
              </button>
            );
          })
        )}
      </div>
    </dialog>
  );
};

