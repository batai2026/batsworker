import { afterEach, describe, expect, it, vi } from "vitest";
import { getInbox } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

const reply = (body: unknown, status = 200) =>
  ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  }) as Response;

describe("getInbox response shape", () => {
  // The desktop shell reached this code path with no valid API token: the sidecar
  // answered 401 with {"error": "..."} and the old `return (await res.json()).items`
  // handed `undefined` to useState, which crashed App.tsx on `sessionInbox[0]`.
  it("returns [] for the sidecar's 401 error body", async () => {
    vi.stubGlobal("fetch", async () =>
      reply({ error: "missing or invalid OpenWorker sidecar token" }, 401),
    );
    expect(await getInbox("s1", "pending")).toEqual([]);
  });

  it("returns [] when the body has no items field", async () => {
    vi.stubGlobal("fetch", async () => reply({}));
    expect(await getInbox("s1", "pending")).toEqual([]);
  });

  it("returns [] when items is null", async () => {
    vi.stubGlobal("fetch", async () => reply({ items: null }));
    expect(await getInbox("s1", "pending")).toEqual([]);
  });

  it("returns [] when the body is not an object at all", async () => {
    vi.stubGlobal("fetch", async () => reply(null));
    expect(await getInbox("s1", "pending")).toEqual([]);
  });

  // Control: the guard must not swallow real data.
  it("still returns the real items payload", async () => {
    const items = [{ id: "i1", kind: "approval" }];
    vi.stubGlobal("fetch", async () => reply({ items }));
    expect(await getInbox("s1", "pending")).toEqual(items);
  });
});
