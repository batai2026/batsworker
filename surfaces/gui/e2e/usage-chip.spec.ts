// Token-usage chip (OPE-42): after a turn reports usage, a quiet meter+count chip appears
// in the composer's bottom row; clicking it opens the per-model breakdown popover with the
// context-window fill. The fake agent attaches fixed usage to every echo turn
// (input 1k / output 200 / cache_read 8k / cache_write 800 — 10k per turn), and the
// settings fixture maps the default model to a 200k context window.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

test("usage chip appears after a turn and opens the breakdown popover", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();

  // Fresh session: no usage yet — the chip is hidden entirely.
  await expect(page.getByTestId("usage-chip")).toHaveCount(0);

  const box = page.getByPlaceholder(/Ask the coworker/);
  await box.fill("hello");
  await box.press("Enter");
  await expect(page.getByText("Echo: hello", { exact: false }).first()).toBeVisible({
    timeout: 10_000,
  });

  // Default: no bar — the chip states the in-context size (prompt side of the last
  // turn: 1k + 8k + 800 = 9.8k). Session totals are on release hold (owner call
  // 2026-08-24): context-window figures only, everywhere.
  const chip = page.getByTestId("usage-chip");
  await expect(chip).toContainText("9.8k");

  // Popover: context fill only (9.8k prompt-side of 200k = 5%) — no totals breakdown.
  await chip.click();
  const pop = page.getByTestId("usage-popover");
  await expect(pop).toBeVisible();
  await expect(pop).toContainText("Context window");
  await expect(pop).toContainText("9.8k of 200k · 5%");
  // Compaction awareness (P0): trigger = min(0.8 × 200k, 250k) = 160k — the popover
  // says how far away it is and draws the threshold tick on the bar.
  await expect(pop).toContainText("Auto-compact at 160k — 150k tokens to go");
  await expect(pop.getByTestId("usage-threshold-tick-popover")).toHaveCount(1);
  // Budget read-only bars (P0.2): ceilings from /v1/settings (20k session / 100k daily),
  // used values from GET /v1/sessions/{id}/budget (17k / 30k).
  await expect(pop.getByTestId("usage-budget")).toBeVisible();
  await expect(pop.getByTestId("usage-budget-session")).toContainText("17k of 20k · 85%");
  await expect(pop.getByTestId("usage-budget-daily")).toContainText("30k of 100k · 30%");
  // Session totals restored (P1): per-model breakdown + cache hit rate + the plain-
  // language cumulative note + the bridge into the cross-session usage panel.
  // turn(): input 1k / cache_read 8k / cache_write 800 → hit rate 8k/9.8k = 82%.
  await expect(pop).toContainText("Session totals");
  await expect(pop).toContainText("Uncached input");
  await expect(pop.getByTestId("usage-cache-hit")).toContainText("82%");
  await expect(pop).toContainText(
    "Cumulative — every turn re-sends the history, so this is not a bill.",
  );
  await expect(pop.getByTestId("usage-history-link")).toBeVisible();

  // Context is a level, not a sum — a second identical turn leaves the chip unchanged.
  // The scrim click closes the popover.
  await page.mouse.click(10, 10);
  await expect(pop).toHaveCount(0);
  await box.fill("again");
  await box.press("Enter");
  await expect(page.getByText("Echo: again", { exact: false }).first()).toBeVisible({
    timeout: 10_000,
  });
  await expect(chip).toContainText("9.8k");
});

test("usage resets on a new session", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByPlaceholder(/Ask the coworker/);
  await box.fill("hello");
  await box.press("Enter");
  await expect(page.getByTestId("usage-chip")).toBeVisible({ timeout: 10_000 });

  // "＋ New session" wipes the transcript — and the usage accumulation with it.
  await page.getByRole("button", { name: /New session/ }).first().click();
  await expect(page.getByTestId("usage-chip")).toHaveCount(0);
});

test("Settings toggle turns the context bar on; default is the in-context number", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByPlaceholder(/Ask the coworker/);
  await box.fill("hello");
  await box.press("Enter");
  const chip = page.getByTestId("usage-chip");
  await expect(chip).toContainText("9.8k", { timeout: 10_000 }); // default: in-context size, no bar

  // Turn the bar ON in Settings -> General.
  await page.getByTestId("account-row").click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await expect(page.getByTestId("context-bar-toggle")).not.toBeChecked();
  const [req] = await Promise.all([
    page.waitForRequest(
      (r) => r.url().endsWith("/v1/settings/context-bar") && r.method() === "POST",
    ),
    page.getByTestId("context-bar-toggle").check(),
  ]);
  expect(req.postDataJSON()).toEqual({ context_bar: true });

  // Reload so the app re-reads settings: the chip is now the fill bar, not a number.
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  await page.getByPlaceholder(/Ask the coworker/).fill("hello");
  await page.getByPlaceholder(/Ask the coworker/).press("Enter");
  const bar = page.getByTestId("usage-chip");
  await expect(bar).toBeVisible({ timeout: 10_000 });
  await expect(bar).not.toContainText("9.8k");
  await expect(bar).toHaveAttribute("title", /Context window 5% full/);
  // the meter marks the auto-compaction trigger (160k of the 200k window)
  await expect(bar).toHaveAttribute("title", /auto-compact at 160k tokens/);
  await expect(bar.getByTestId("usage-threshold-tick")).toHaveCount(1);
});

test("Settings ▸ Usage shows the cross-session ledger (P2)", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("account-row").click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("button", { name: "Usage", exact: true }).click();

  // /v1/usage/overview fixture: today 150k / daily budget 100k; two sessions mapped
  // via the sessions list (pinned-cowork-1 → cowork, ops-1 → its persona).
  await expect(page.getByTestId("usage-today")).toContainText("150k");
  await expect(page.getByTestId("usage-by-model")).toContainText("anthropic:claude-opus-4-8");
  await expect(page.getByTestId("usage-by-coworker")).toContainText("cowork");
  await expect(page.getByTestId("usage-daily")).toContainText("2026-12-28");
  await expect(page.getByTestId("usage-sessions")).toContainText("Draft the launch note");
});
