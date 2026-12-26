import { useEffect, useRef } from "react";

export interface KeyboardShortcuts {
  onToggleNav: () => void;
  onOpenSettings: () => void;
  /** Toggle the right rail / side panel. Optional: session-less surfaces (settings,
   *  integrations, persona view) render no rail, so App passes nothing there and the
   *  chord stays inert instead of flipping a panel the user cannot see. */
  onToggleRail?: () => void;
}

// Global keyboard shortcuts (extracted from App.tsx):
//   ⌘B / Ctrl+B — toggle the left nav collapse.
//   ⌘⇧B / Ctrl+Shift+B — toggle the right rail (side panel).
//   ⌘, / Ctrl+, — open the full-page Settings surface.
// Callbacks are read through a ref so the window listener is attached exactly once
// while always invoking the latest handlers (same behavior as the original
// [toggleNav]-dep effect).

export function useKeyboardShortcuts(handlers: KeyboardShortcuts) {
  const ref = useRef(handlers);
  ref.current = handlers;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      const key = e.key.toLowerCase();
      // Shift+mod+B must be tested BEFORE the plain mod+B branch: that branch does not
      // look at shiftKey, so falling through would fire both toggles on one keystroke
      // (the rail opens and the nav collapses together).
      if (mod && e.shiftKey && key === "b") {
        if (!ref.current.onToggleRail) return; // let the browser keep Ctrl+Shift+B
        e.preventDefault();
        ref.current.onToggleRail();
        return;
      }
      if (mod && !e.shiftKey && key === "b") {
        e.preventDefault();
        ref.current.onToggleNav();
      }
      // ⌘, — the platform Settings shortcut (advertised in the account menu, §26).
      if (mod && e.key === ",") {
        e.preventDefault();
        ref.current.onOpenSettings();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
