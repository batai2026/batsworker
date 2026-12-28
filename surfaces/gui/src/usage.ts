// Per-session token-usage accumulation (OPE-42). Pure functions so the reducer is
// unit-testable without the app. The server attaches a `usage` sidecar
// ({model, input, output, cache_read, cache_write}) to assistant messages and to the
// assistant_message event; older servers and non-reporting backends send none, and
// everything here no-ops gracefully in that case.

import type { ConversationMessage } from "./api";
import type { SessionUsage, TurnUsage } from "./types";

export function emptyUsage(): SessionUsage {
  return { byModel: {}, context: 0, subagent: 0 };
}

const num = (v: any): number => {
  const n = Number(v);
  return Number.isFinite(n) && n > 0 ? n : 0;
};

/** Fold one turn's usage sidecar into the session accumulation. */
export function addTurnUsage(prev: SessionUsage, raw: any): SessionUsage {
  if (!raw || typeof raw !== "object") return prev;
  const turn: TurnUsage = {
    model: typeof raw.model === "string" && raw.model ? raw.model : null,
    input: num(raw.input),
    output: num(raw.output),
    cache_read: num(raw.cache_read),
    cache_write: num(raw.cache_write),
  };
  const key = turn.model || "unknown";
  const cur = prev.byModel[key];
  // `subagent_tokens` is a cumulative LEVEL (child runs absorbed by the engine) —
  // the latest report wins, and an older report stays when a later sidecar omits it.
  const subagent =
    typeof raw.subagent_tokens === "number" && Number.isFinite(raw.subagent_tokens)
      ? Math.max(0, Math.floor(raw.subagent_tokens))
      : prev.subagent || 0;
  return {
    byModel: {
      ...prev.byModel,
      [key]: {
        model: turn.model,
        input: (cur?.input || 0) + turn.input,
        output: (cur?.output || 0) + turn.output,
        cache_read: (cur?.cache_read || 0) + turn.cache_read,
        cache_write: (cur?.cache_write || 0) + turn.cache_write,
      },
    },
    // Prompt-side total of the LATEST round-trip = what currently sits in the
    // context window (not a sum — each request resends the whole history).
    context: turn.input + turn.cache_read + turn.cache_write,
    subagent,
  };
}

/** Rebuild the accumulation from a replayed transcript (session load/switch). */
export function usageFromMessages(messages: ConversationMessage[]): SessionUsage {
  let acc = emptyUsage();
  for (const m of messages || []) {
    if (m.role === "assistant" && m.usage) acc = addTurnUsage(acc, m.usage);
  }
  return acc;
}

/** All tokens consumed this session, across models and directions (chip headline). */
export function totalTokens(u: SessionUsage): number {
  return Object.values(u.byModel).reduce(
    (sum, t) => sum + t.input + t.output + t.cache_read + t.cache_write,
    0,
  );
}

/** Share of prompt tokens served from cache, 0–100 (null when nothing reported). */
export function cacheHitRate(u: SessionUsage): number | null {
  let input = 0;
  let read = 0;
  let write = 0;
  for (const t of Object.values(u.byModel)) {
    input += t.input;
    read += t.cache_read;
    write += t.cache_write;
  }
  const denom = input + read + write;
  if (denom <= 0) return null;
  return Math.round((read / denom) * 100);
}

/** 980 → "980", 12_400 → "12.4k", 982_000 → "982k", 1_240_000 → "1.24M". */
export function formatTokens(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0";
  if (n < 1000) return String(Math.round(n));
  if (n < 1_000_000) {
    const k = n / 1000;
    return (k < 100 ? k.toFixed(1).replace(/\.0$/, "") : String(Math.round(k))) + "k";
  }
  const m = n / 1_000_000;
  return (m < 100 ? m.toFixed(2).replace(/\.?0+$/, "") : String(Math.round(m))) + "M";
}

// -- Context-window compaction awareness --------------------------------------
// The engine auto-compacts when the prompt-side total reaches
// min(threshold_pct × context window, cap_tokens) (coworker/compaction.py).
// The chip draws that trigger as a tick on the meter and warns once it is hit.

export interface CompactionPolicy {
  threshold_pct: number;
  cap_tokens: number;
}

export const DEFAULT_COMPACTION_POLICY: CompactionPolicy = {
  threshold_pct: 0.8,
  cap_tokens: 250_000,
};

/** The token count at which the engine would compact this session's context, or null
 *  when the active model has no known window. Mirrors compaction.trigger_tokens. */
export function triggerTokens(
  contextWindow: number | undefined,
  policy?: CompactionPolicy | null,
): number | null {
  if (!contextWindow || contextWindow <= 0) return null;
  const pct =
    policy && policy.threshold_pct > 0
      ? policy.threshold_pct
      : DEFAULT_COMPACTION_POLICY.threshold_pct;
  const cap =
    policy && policy.cap_tokens > 0
      ? policy.cap_tokens
      : DEFAULT_COMPACTION_POLICY.cap_tokens;
  return Math.min(Math.round(pct * contextWindow), cap);
}

/** The trigger as a percentage of the window (the tick's position on the meter, 0–100). */
export function triggerPercent(
  contextWindow: number | undefined,
  policy?: CompactionPolicy | null,
): number | null {
  const trigger = triggerTokens(contextWindow, policy);
  if (trigger === null || !contextWindow) return null;
  return Math.min(100, Math.max(0, (trigger / contextWindow) * 100));
}

export type ContextLevel = "ok" | "warn" | "danger";

/** Meter status: warn once the compaction trigger is reached (the next round-trip
 *  compacts), danger at 95% of the window. */
export function contextLevel(
  context: number,
  contextWindow: number | undefined,
  policy?: CompactionPolicy | null,
): ContextLevel {
  if (!contextWindow || contextWindow <= 0) return "ok";
  if ((context / contextWindow) * 100 >= 95) return "danger";
  const trigger = triggerTokens(contextWindow, policy);
  return trigger !== null && context >= trigger ? "warn" : "ok";
}

/** Tokens still free before the engine would compact (0 once at/over the trigger). */
export function tokensToCompaction(
  context: number,
  trigger: number | null,
): number | null {
  if (trigger === null || trigger <= 0) return null;
  return Math.max(trigger - context, 0);
}

// -- Token-budget bars (P0.2) -------------------------------------------------
// Ceilings come from config.toml (session_token_budget / daily_token_budget) via
// /v1/settings; the used values come from GET /v1/sessions/{id}/budget (BudgetStore —
// the same numbers the budget guard stops on).

export interface BudgetState {
  sessionUsed: number;
  dailyUsed: number;
  sessionLimit: number | null;
  dailyLimit: number | null;
}

/** How full a budget is, 0–100 (null when there is no limit). Capped at 100. */
export function budgetPercent(
  used: number,
  limit: number | null | undefined,
): number | null {
  if (!limit || limit <= 0) return null;
  return Math.min(100, Math.max(0, Math.round((used / limit) * 100)));
}

/** Budget status: warn from 80% of the ceiling, danger once reached/exceeded (the
 *  guard stops the next round-trip). */
export function budgetLevel(
  used: number,
  limit: number | null | undefined,
): ContextLevel {
  const pct = budgetPercent(used, limit);
  if (pct === null) return "ok";
  if (pct >= 100) return "danger";
  if (pct >= 80) return "warn";
  return "ok";
}
