// UX-038 follow-up (owner ruling 2026-08-21): the right rail starts hidden and the
// topbar toggle's choice survives a restart. Deep links (artifact chips) force-show
// transiently without overwriting the stored preference.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

async function clearRailPref(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.evaluate(() => {
    localStorage.setItem("ocw-e2e-rail-default", "1"); // opt out of the fixture seed
    localStorage.removeItem("coworker:rail-hidden:v1");
  });
  await page.reload();
}

test("rail is hidden by default; the toggle persists across restarts", async ({ page }) => {
  await clearRailPref(page);
  await expect(page.getByTestId("rail-toggle-artifacts")).toHaveCount(0);

  // Show it — the choice must survive a reload ("restart").
  await page.getByRole("button", { name: "Show side panel" }).click();
  await expect(page.getByTestId("rail-toggle-artifacts")).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("rail-toggle-artifacts")).toBeVisible();

  // Hide it — that persists too.
  await page.getByRole("button", { name: "Hide side panel" }).click();
  await page.reload();
  await expect(page.getByTestId("rail-toggle-artifacts")).toHaveCount(0);
});

test("⌘⇧B / Ctrl+Shift+B toggles the rail, and the title advertises it", async ({ page }) => {
  await clearRailPref(page);
  await expect(page.getByTestId("rail-toggle-artifacts")).toHaveCount(0);

  // The chord is a real keyboard event through the app's window listener, not a click.
  await page.keyboard.press("Control+Shift+B");
  await expect(page.getByTestId("rail-toggle-artifacts")).toBeVisible();
  // The hover title names the chord, so the affordance is discoverable. The accessible
  // name comes from aria-label (a plain "Hide side panel"), so assert the attribute.
  const toggle = page.locator('button[title="Hide side panel (⇧⌘B)"]');
  await expect(toggle).toBeVisible();
  await expect(toggle).toHaveAttribute("aria-label", "Hide side panel");

  // ⌘B must still collapse the LEFT nav only — one keystroke must not move two panels.
  const railStillOpen = page.getByTestId("rail-toggle-artifacts");
  await page.keyboard.press("Control+B");
  await expect(railStillOpen).toBeVisible();

  await page.keyboard.press("Control+Shift+B");
  await expect(page.getByTestId("rail-toggle-artifacts")).toHaveCount(0);
});

test("the rail chord is inert on surfaces that render no rail", async ({ page }) => {
  await clearRailPref(page);
  // Settings renders no rail, so the chord must not flip the persisted preference —
  // otherwise the user returns to a session and finds the panel silently gone.
  await page.keyboard.press("Control+,");
  await expect(page.getByRole("heading", { name: "General" })).toBeVisible();

  await page.keyboard.press("Control+Shift+B");
  // The stored preference is the thing that leaks across surfaces; assert it directly
  // rather than inferring it from a panel that is absent by definition here.
  const stored = await page.evaluate(() => localStorage.getItem("coworker:rail-hidden:v1"));
  expect(stored).not.toBe("0"); // "0" is what setRailHiddenPersist(false) writes

  // And in a session the rail is still hidden...
  await page.reload();
  await expect(page.getByTestId("rail-toggle-artifacts")).toHaveCount(0);
  // ...while the chord does work here, so the assertion above is not vacuous.
  await page.keyboard.press("Control+Shift+B");
  await expect(page.getByTestId("rail-toggle-artifacts")).toBeVisible();
});

test("an artifact chip force-shows the rail without overwriting the hidden preference", async ({ page }) => {
  await clearRailPref(page);
  // "show the report" makes the fixture echo carry an [artifact:] chip.
  await page.getByPlaceholder(/Ask the coworker/).fill("show the report");
  await page.getByRole("button", { name: "Send" }).click();

  // The transcript's artifact chip opens the viewer even though the rail is hidden.
  await page.getByTestId("artifact-chip").click();
  await expect(page.getByTestId("artifact-frame")).toBeVisible();

  // The stored preference is untouched: a reload starts hidden again.
  await page.reload();
  await expect(page.getByTestId("rail-toggle-artifacts")).toHaveCount(0);
});
