import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, renderHook } from "@testing-library/react";
import { useKeyboardShortcuts } from "./useKeyboardShortcuts";

// vitest.config.ts does not enable `globals`, so @testing-library/react never registers
// its automatic afterEach(cleanup). Without this the hook's window listener survives the
// test that mounted it: the "no rail handler" test then sees a PREVIOUS render's handler,
// whose chord legitimately calls preventDefault. Order-dependent green is worse than red.
afterEach(cleanup);

function keydown(page: Window, key: string, ctrl = true, shift = false) {
  const event = new KeyboardEvent("keydown", {
    key,
    ctrlKey: ctrl,
    metaKey: ctrl,
    shiftKey: shift,
    cancelable: true,
  });
  act(() => {
    page.dispatchEvent(event);
  });
  return event;
}

describe("useKeyboardShortcuts", () => {
  it("toggles the nav on ⌘B / Ctrl+B", () => {
    const onToggleNav = vi.fn();
    renderHook(() => useKeyboardShortcuts({ onToggleNav, onOpenSettings: vi.fn() }));
    keydown(window, "b");
    expect(onToggleNav).toHaveBeenCalledTimes(1);
  });

  it("opens settings on ⌘, / Ctrl+,", () => {
    const onOpenSettings = vi.fn();
    renderHook(() => useKeyboardShortcuts({ onToggleNav: vi.fn(), onOpenSettings }));
    keydown(window, ",");
    expect(onOpenSettings).toHaveBeenCalledTimes(1);
  });

  it("ignores plain keystrokes without the modifier", () => {
    const onToggleNav = vi.fn();
    renderHook(() => useKeyboardShortcuts({ onToggleNav, onOpenSettings: vi.fn() }));
    keydown(window, "b", false);
    expect(onToggleNav).not.toHaveBeenCalled();
  });

  it("toggles the rail on ⌘⇧B / Ctrl+Shift+B", () => {
    const onToggleRail = vi.fn();
    renderHook(() =>
      useKeyboardShortcuts({ onToggleNav: vi.fn(), onOpenSettings: vi.fn(), onToggleRail }),
    );
    keydown(window, "b", true, true);
    expect(onToggleRail).toHaveBeenCalledTimes(1);
  });

  it("⌘⇧B does NOT also collapse the left nav", () => {
    // The plain ⌘B branch never looked at shiftKey, so a naive implementation fires the
    // nav toggle too and one keystroke moves two panels. This is the regression guard.
    const onToggleNav = vi.fn();
    const onToggleRail = vi.fn();
    renderHook(() => useKeyboardShortcuts({ onToggleNav, onOpenSettings: vi.fn(), onToggleRail }));
    keydown(window, "b", true, true);
    expect(onToggleRail).toHaveBeenCalledTimes(1);
    expect(onToggleNav).not.toHaveBeenCalled();
  });

  it("⌘B does NOT toggle the rail", () => {
    const onToggleRail = vi.fn();
    renderHook(() =>
      useKeyboardShortcuts({ onToggleNav: vi.fn(), onOpenSettings: vi.fn(), onToggleRail }),
    );
    keydown(window, "b");
    expect(onToggleRail).not.toHaveBeenCalled();
  });

  it("leaves ⌘⇧B to the browser when no rail handler is wired up", () => {
    // Surfaces without a rail (settings, integrations, persona view) pass no handler;
    // the chord must stay inert and must not swallow the browser's own shortcut.
    const onToggleNav = vi.fn();
    renderHook(() => useKeyboardShortcuts({ onToggleNav, onOpenSettings: vi.fn() }));
    const event = keydown(window, "b", true, true);
    expect(onToggleNav).not.toHaveBeenCalled();
    expect(event.defaultPrevented).toBe(false);
  });
});
