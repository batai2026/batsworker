import { beforeEach, describe, expect, it } from "vitest";
import { useUiPrefsStore } from "./uiPrefsStore";

// Module-level singleton: reset every field so cases (and other files reusing the
// store) never see a previous test's view state.
beforeEach(() => {
  useUiPrefsStore.setState({
    surfaces: { cowork: true, chat: false, code: false },
    mode: "interactive",
    contextBar: false,
    following: true,
    searchOpen: false,
  });
});

describe("uiPrefsStore", () => {
  it("starts with the App.tsx defaults", () => {
    const s = useUiPrefsStore.getState();
    expect(s.surfaces).toEqual({ cowork: true, chat: false, code: false });
    expect(s.mode).toBe("interactive");
    expect(s.contextBar).toBe(false);
    expect(s.following).toBe(true);
    expect(s.searchOpen).toBe(false);
  });

  it("accepts plain values for the Dispatch-shaped setters", () => {
    const s = useUiPrefsStore.getState();
    s.setSurfaces({ cowork: true, chat: true, code: false });
    s.setMode("auto-approve");
    s.setContextBar(true);
    s.setFollowing(false);
    s.setSearchOpen(true);

    expect(useUiPrefsStore.getState()).toMatchObject({
      surfaces: { cowork: true, chat: true, code: false },
      mode: "auto-approve",
      contextBar: true,
      following: false,
      searchOpen: true,
    });
  });

  it("applies updater functions like React setState", () => {
    const s = useUiPrefsStore.getState();
    s.setSurfaces((cur) => ({ ...cur, code: !cur.code }));
    s.setSearchOpen((cur) => !cur);
    s.setMode((cur) => cur + "!");

    expect(useUiPrefsStore.getState().surfaces.code).toBe(true);
    expect(useUiPrefsStore.getState().searchOpen).toBe(true);
    expect(useUiPrefsStore.getState().mode).toBe("interactive!");
  });

  it("keeps unrelated fields untouched per setter (field isolation)", () => {
    useUiPrefsStore.getState().setSearchOpen(true);
    useUiPrefsStore.getState().setContextBar(true);

    const s = useUiPrefsStore.getState();
    expect(s.searchOpen).toBe(true);
    expect(s.contextBar).toBe(true);
    // The other three fields still hold the beforeEach defaults.
    expect(s.mode).toBe("interactive");
    expect(s.following).toBe(true);
    expect(s.surfaces).toEqual({ cowork: true, chat: false, code: false });
  });
});
