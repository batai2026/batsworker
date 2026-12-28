import { useEffect, useState } from "react";
import { getSessions, getUsageOverview, type UsageOverview } from "../api";
import type { SessionInfo } from "../types";
import { formatTokens } from "../usage";
import { useI18n } from "../i18n";
import { PanelHead } from "./IntegrationsView";

// Cross-session token usage (P2): the BudgetStore ledger behind the usage popover —
// today's total, per-model, per-coworker (persona), the daily history and the busiest
// sessions. Read-only; every number is the same store the budget guard stops on.

const CARD = "rounded-xl2 border border-line bg-panel";
const LABEL = "text-[13px] font-medium text-ink";
const MUTED = "text-[12px] text-muted";

function Row({ label, value, testid }: { label: string; value: string; testid?: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 text-[13px]" data-testid={testid}>
      <span className="text-muted truncate min-w-0">{label}</span>
      <span className="text-ink tabular-nums shrink-0">{value}</span>
    </div>
  );
}

export function UsageSection() {
  const { t } = useI18n();
  const [overview, setOverview] = useState<UsageOverview | null>(null);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);

  useEffect(() => {
    getUsageOverview()
      .then(setOverview)
      .catch(() => {});
    getSessions()
      .then(setSessions)
      .catch(() => {});
  }, []);

  if (!overview) {
    return (
      <>
        <PanelHead
          title={t("Usage")}
          sub={t("Token usage across all conversations on this machine.")}
        />
        <div className={CARD + " p-4 text-[13px] text-muted"}>{t("Loading…")}</div>
      </>
    );
  }

  const models = Object.entries(overview.by_model).sort((a, b) => b[1] - a[1]);
  const daily = Object.entries(overview.daily).sort((a, b) => (a[0] < b[0] ? 1 : -1));
  const byCoworker: Record<string, number> = {};
  for (const [sid, tokens] of Object.entries(overview.sessions)) {
    const info = sessions.find((s) => s.session_id === sid);
    const key = info?.agent || t("Unknown");
    byCoworker[key] = (byCoworker[key] || 0) + tokens;
  }
  const coworkers = Object.entries(byCoworker).sort((a, b) => b[1] - a[1]);
  const topSessions = Object.entries(overview.sessions)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10);
  const hasAny =
    overview.today > 0 ||
    models.length > 0 ||
    daily.length > 0 ||
    coworkers.length > 0;

  const titleOf = (sid: string) =>
    sessions.find((s) => s.session_id === sid)?.title || sid;

  return (
    <>
      <PanelHead
        title={t("Usage")}
        sub={t("Token usage across all conversations on this machine.")}
      />
      {!hasAny ? (
        <div className={CARD + " p-4 text-[13px] text-muted"} data-testid="usage-empty">
          {t("No usage recorded yet.")}
        </div>
      ) : (
        <div className="flex flex-col gap-4">
          <div className={CARD + " p-4"} data-testid="usage-today">
            <div className={LABEL}>{t("Today")}</div>
            <div className="text-[22px] font-semibold text-ink tabular-nums mt-1">
              {formatTokens(overview.today)}{" "}
              <span className="text-[13px] font-normal text-muted">{t("tokens")}</span>
            </div>
            {overview.daily_token_budget != null && (
              <div className={MUTED + " mt-1 tabular-nums"}>
                {formatTokens(overview.today)} {t("of")}{" "}
                {formatTokens(overview.daily_token_budget)}
              </div>
            )}
          </div>

          {models.length > 0 && (
            <div className={CARD + " p-4"} data-testid="usage-by-model">
              <div className={LABEL + " mb-2"}>{t("By model")}</div>
              <div className="flex flex-col gap-1.5">
                {models.map(([id, tokens]) => (
                  <Row key={id} label={id} value={formatTokens(tokens)} />
                ))}
              </div>
            </div>
          )}

          {coworkers.length > 0 && (
            <div className={CARD + " p-4"} data-testid="usage-by-coworker">
              <div className={LABEL + " mb-2"}>{t("By coworker")}</div>
              <div className="flex flex-col gap-1.5">
                {coworkers.map(([id, tokens]) => (
                  <Row key={id} label={id} value={formatTokens(tokens)} />
                ))}
              </div>
            </div>
          )}

          {daily.length > 0 && (
            <div className={CARD + " p-4"} data-testid="usage-daily">
              <div className={LABEL + " mb-2"}>{t("Daily history")}</div>
              <div className="flex flex-col gap-1.5">
                {daily.slice(0, 14).map(([day, tokens]) => (
                  <Row key={day} label={day} value={formatTokens(tokens)} />
                ))}
              </div>
            </div>
          )}

          {topSessions.length > 0 && (
            <div className={CARD + " p-4"} data-testid="usage-sessions">
              <div className={LABEL + " mb-2"}>{t("Sessions")}</div>
              <div className="flex flex-col gap-1.5">
                {topSessions.map(([sid, tokens]) => (
                  <Row key={sid} label={titleOf(sid)} value={formatTokens(tokens)} />
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </>
  );
}
