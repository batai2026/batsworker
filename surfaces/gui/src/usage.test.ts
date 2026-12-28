import { describe, expect, it } from "vitest";
import {
  addTurnUsage,
  budgetLevel,
  budgetPercent,
  cacheHitRate,
  contextLevel,
  emptyUsage,
  formatTokens,
  tokensToCompaction,
  totalTokens,
  triggerPercent,
  triggerTokens,
  usageFromMessages,
} from "./usage";

const turn = (over: Record<string, unknown> = {}) => ({
  model: "anthropic:claude-fable-5",
  input: 100,
  output: 20,
  cache_read: 50,
  cache_write: 10,
  ...over,
});

describe("addTurnUsage", () => {
  it("accumulates per model and tracks the latest prompt-side total as context", () => {
    let u = addTurnUsage(emptyUsage(), turn());
    u = addTurnUsage(u, turn({ input: 40, output: 5, cache_read: 200, cache_write: 0 }));
    const m = u.byModel["anthropic:claude-fable-5"];
    expect(m).toEqual({
      model: "anthropic:claude-fable-5",
      input: 140,
      output: 25,
      cache_read: 250,
      cache_write: 10,
    });
    // context = LAST turn's input + cache_read + cache_write, not a sum.
    expect(u.context).toBe(240);
  });

  it("keys separate models separately (mid-session switch)", () => {
    let u = addTurnUsage(emptyUsage(), turn());
    u = addTurnUsage(u, turn({ model: "gpt-5.5", input: 7 }));
    expect(Object.keys(u.byModel).sort()).toEqual(["anthropic:claude-fable-5", "gpt-5.5"]);
  });

  it("ignores malformed payloads and clamps negatives", () => {
    expect(addTurnUsage(emptyUsage(), null)).toEqual(emptyUsage());
    expect(addTurnUsage(emptyUsage(), "x")).toEqual(emptyUsage());
    const u = addTurnUsage(emptyUsage(), turn({ input: -5, output: "9" }));
    expect(u.byModel["anthropic:claude-fable-5"].input).toBe(0);
    expect(u.byModel["anthropic:claude-fable-5"].output).toBe(9);
  });

  it("buckets a missing model id under 'unknown'", () => {
    const u = addTurnUsage(emptyUsage(), turn({ model: undefined }));
    expect(u.byModel["unknown"].input).toBe(100);
  });

  it("keeps the cumulative subagent token level (latest report wins, older stays)", () => {
    let u = addTurnUsage(emptyUsage(), turn({ subagent_tokens: 250 }));
    expect(u.subagent).toBe(250);
    u = addTurnUsage(u, turn({ subagent_tokens: 400 }));
    expect(u.subagent).toBe(400);
    // A later sidecar that omits the field must not reset the level.
    u = addTurnUsage(u, turn());
    expect(u.subagent).toBe(400);
    expect(addTurnUsage(emptyUsage(), turn()).subagent).toBe(0);
  });

  it("computes the cache hit rate from the prompt-side split", () => {
    // turn(): input 100 + cache_read 50 + cache_write 10 = 160 → 50/160 = 31%
    const u = addTurnUsage(emptyUsage(), turn());
    expect(cacheHitRate(u)).toBe(31);
    expect(cacheHitRate(emptyUsage())).toBeNull();
    // No cache split reported → 0 read of the prompt side → 0%
    const plain = addTurnUsage(emptyUsage(), turn({ cache_read: 0, cache_write: 0 }));
    expect(cacheHitRate(plain)).toBe(0);
  });
});

describe("usageFromMessages", () => {
  it("folds assistant usage sidecars and ignores everything else", () => {
    const u = usageFromMessages([
      { role: "user", content: "hi" },
      { role: "assistant", content: "a", usage: turn() as any },
      { role: "tool", content: "r", usage: turn() as any }, // wrong role — ignored
      { role: "assistant", content: "b" }, // no sidecar (older server) — ignored
      { role: "assistant", content: "c", usage: turn({ input: 300 }) as any },
    ]);
    expect(u.byModel["anthropic:claude-fable-5"].input).toBe(400);
    expect(u.context).toBe(360);
  });
});

describe("totalTokens / formatTokens", () => {
  it("totals across models and directions", () => {
    let u = addTurnUsage(emptyUsage(), turn());
    u = addTurnUsage(u, turn({ model: "gpt-5.5" }));
    expect(totalTokens(u)).toBe(360);
  });

  it("formats humane numbers", () => {
    expect(formatTokens(0)).toBe("0");
    expect(formatTokens(980)).toBe("980");
    expect(formatTokens(12_400)).toBe("12.4k");
    expect(formatTokens(982_000)).toBe("982k");
    expect(formatTokens(1_240_000)).toBe("1.24M");
    expect(formatTokens(NaN)).toBe("0");
  });
});

describe("compaction awareness", () => {
  it("computes the trigger as min(threshold_pct × window, cap_tokens)", () => {
    // 200k window × 0.8 = 160k (below the 250k cap)
    expect(triggerTokens(200_000, { threshold_pct: 0.8, cap_tokens: 250_000 })).toBe(160_000);
    // 1M window: the cap binds (250k), matching coworker/compaction.py
    expect(triggerTokens(1_000_000, { threshold_pct: 0.8, cap_tokens: 250_000 })).toBe(250_000);
    // server defaults when no policy is passed
    expect(triggerTokens(200_000)).toBe(160_000);
    // no known window → no trigger
    expect(triggerTokens(undefined)).toBeNull();
    expect(triggerTokens(0)).toBeNull();
  });

  it("places the trigger as a percentage of the window (tick position)", () => {
    expect(triggerPercent(200_000)).toBeCloseTo(80);
    // the cap pulls the tick down on a large window
    expect(triggerPercent(1_000_000)).toBeCloseTo(25);
    expect(triggerPercent(undefined)).toBeNull();
  });

  it("levels the meter: ok below the trigger, warn at it, danger at 95%", () => {
    const window = 200_000;
    expect(contextLevel(100_000, window)).toBe("ok");
    expect(contextLevel(159_999, window)).toBe("ok");
    expect(contextLevel(160_000, window)).toBe("warn");
    expect(contextLevel(190_000, window)).toBe("danger"); // 95%
    // without a window the meter is inert
    expect(contextLevel(999_999, undefined)).toBe("ok");
  });

  it("reports tokens left before compaction, floored at zero", () => {
    expect(tokensToCompaction(100_000, 160_000)).toBe(60_000);
    expect(tokensToCompaction(160_000, 160_000)).toBe(0);
    expect(tokensToCompaction(200_000, 160_000)).toBe(0);
    expect(tokensToCompaction(100_000, null)).toBeNull();
  });
});

describe("budget bars", () => {
  it("percent is 0–100 and null without a limit", () => {
    expect(budgetPercent(17_000, 20_000)).toBe(85);
    expect(budgetPercent(0, 20_000)).toBe(0);
    expect(budgetPercent(25_000, 20_000)).toBe(100); // capped
    expect(budgetPercent(10, null)).toBeNull();
    expect(budgetPercent(10, 0)).toBeNull();
  });

  it("levels: ok below 80%, warn from 80%, danger at 100%", () => {
    expect(budgetLevel(15_000, 20_000)).toBe("ok"); // 75%
    expect(budgetLevel(16_001, 20_000)).toBe("warn"); // just over 80%
    expect(budgetLevel(20_000, 20_000)).toBe("danger"); // reached
    expect(budgetLevel(25_000, 20_000)).toBe("danger"); // exceeded
    expect(budgetLevel(999, null)).toBe("ok");
  });
});
