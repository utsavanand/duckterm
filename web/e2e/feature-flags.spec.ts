import { expect, test } from "./test";
import { DEVELOPMENT, RELEASE_SWITCHES } from "../src/test/editionFeatures";

test("Settings reflects server feature flags and preserves core controls", async ({ page }) => {
  // The gate's switched-off run sets every release switch false.
  const on = process.env.RD_TEST_FEATURE_FLAGS !== "";
  await page.goto("/");
  const edition = await (await page.request.get("/edition")).json();
  const supportsCloud = edition.id === "full";
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  for (const name of ["Collaboration", "MetaHarnesses", "Agent setup", "Back up to remote"]) {
    const control = page.getByRole("button", { name, exact: true });
    if (on) await expect(control).toBeVisible();
    else await expect(control).toHaveCount(0);
  }
  await expect(page.getByRole("button", { name: "Checkpointing", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Feature flags", exact: true }).click();
  const table = page.getByRole("table").filter({ has: page.getByRole("columnheader", { name: "This installation", exact: true }) });
  const flags = (await (await page.request.get("/feature-flags")).json()).flags as { id: string; name: string; default: boolean }[];
  // The release switches, on by default, and the flags still in development, off.
  expect(flags.map(flag => flag.id).sort()).toEqual([...RELEASE_SWITCHES, ...DEVELOPMENT].sort());
  expect(flags.filter(flag => flag.default).map(flag => flag.id).sort()).toEqual([...RELEASE_SWITCHES].sort());
  await expect(table.getByRole("row")).toHaveCount(flags.length + 1);
  await expect(table.getByRole("row").filter({ has: page.getByRole("cell", { name: "Send report", exact: true }) })).toContainText(on ? "OnOn" : "OnOff");
  for (const name of ["Autopilot", "Background rule suggestions", "Home", "Oracle messages", "Fleet monitor", "Support", "Review v2"]) await expect(table.getByRole("cell", { name, exact: true })).toHaveCount(0);
  await expect(table.getByRole("cell", { name: on ? "Release default" : "Local override", exact: true })).toHaveCount(supportsCloud ? 7 : 6);
  await expect(table.getByRole("cell", { name: "Not included in this edition", exact: true })).toHaveCount(supportsCloud ? 0 : 1);
});
