import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { PersonasTab } from "./PersonasTab";

// Hermetic fetch stub: routes by URL substring + method and records the JSON bodies.
type Call = { url: string; method: string; body: any };

function stubFetch(routes: { match: string; method?: string; json: any }[]) {
  const calls: Call[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const method = (init?.method || "GET").toUpperCase();
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    for (const r of routes) {
      if (url.includes(r.match) && (!r.method || r.method === method)) {
        return { ok: true, json: async () => r.json } as Response;
      }
    }
    return { ok: true, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

const ROUTES = [
  { match: "/v1/personas", method: "GET", json: { personas: [], internal: false } },
  { match: "/v1/sessions", method: "GET", json: { sessions: [] } },
  {
    match: "/v1/personas/install",
    method: "POST",
    json: { ok: true, consent: [], personas: [] },
  },
];

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("PersonasTab git install", () => {
  it("sends the pinned public key with the git install request", async () => {
    const calls = stubFetch(ROUTES);
    render(<PersonasTab />);
    fireEvent.click(await screen.findByTestId("install-disclosure"));
    const url = await screen.findByPlaceholderText("https://github.com/acme/ops-coworker");
    fireEvent.change(url, {
      target: { value: "http://gitea.local/team/persona-docs.git" },
    });
    fireEvent.change(screen.getByTestId("persona-pubkey-input"), {
      target: { value: "untrusted comment: minisign public key abc\nRWTabc\n" },
    });
    fireEvent.click(screen.getByText("Install"));
    await waitFor(() => {
      const install = calls.find(
        (c) => c.url.includes("/v1/personas/install") && c.method === "POST",
      );
      expect(install).toBeTruthy();
      expect(install!.body.git_url).toBe("http://gitea.local/team/persona-docs.git");
      expect(install!.body.expected_pubkey).toContain("minisign public key");
    });
  });

  it("omits expected_pubkey when the field is left empty", async () => {
    const calls = stubFetch(ROUTES);
    render(<PersonasTab />);
    fireEvent.click(await screen.findByTestId("install-disclosure"));
    const url = await screen.findByPlaceholderText("https://github.com/acme/ops-coworker");
    fireEvent.change(url, {
      target: { value: "http://gitea.local/team/persona-docs.git" },
    });
    fireEvent.click(screen.getByText("Install"));
    await waitFor(() => {
      const install = calls.find(
        (c) => c.url.includes("/v1/personas/install") && c.method === "POST",
      );
      expect(install).toBeTruthy();
      expect(install!.body.git_url).toBe("http://gitea.local/team/persona-docs.git");
      expect(install!.body.expected_pubkey).toBeUndefined();
    });
  });
});
