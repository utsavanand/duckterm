import { expect, test } from "@playwright/test";

test("Settings reflects server feature flags and preserves core controls", async ({ page }) => {
  const optedIn = process.env.RD_TEST_FEATURE_FLAGS !== "";
  await page.goto("/");
  const edition = await (await page.request.get("/edition")).json();
  const supportsCloud = edition.id === "full";
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  for (const name of ["Collaboration", "MetaHarnesses", "Agent setup", "Back up to remote"]) {
    const control = page.getByRole("button", { name, exact: true });
    if (optedIn) await expect(control).toBeVisible();
    else await expect(control).toHaveCount(0);
  }
  await expect(page.getByRole("button", { name: "Checkpointing", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Feature flags", exact: true }).click();
  const table = page.getByRole("table").filter({ has: page.getByRole("columnheader", { name: "This installation", exact: true }) });
  const flags = (await (await page.request.get("/feature-flags")).json()).flags as { id: string; name: string; default: boolean }[];
  expect(flags.find(flag => flag.id === "support")).toMatchObject({ name: "Support", default: false });
  await expect(table.getByRole("row")).toHaveCount(flags.length + 1);
  expect(flags.find(flag => flag.id === "send_report")).toMatchObject({ name: "Send report", default: false });
  await expect(table.getByRole("row").filter({ has: page.getByRole("cell", { name: "Send report", exact: true }) })).toContainText("Off");
  await expect(table.getByRole("cell", { name: "Oracle messages", exact: true })).toHaveCount(1);
  await expect(table.getByRole("cell", { name: "Fleet monitor", exact: true })).toHaveCount(1);
  await expect(table.getByRole("cell", { name: "Review v2", exact: true })).toHaveCount(1);
  await expect(table.getByRole("cell", { name: "Autopilot", exact: true })).toHaveCount(1);
  await expect(table.getByRole("cell", { name: "Home", exact: true })).toHaveCount(1);
  await expect(table.getByRole("cell", { name: "Background rule suggestions", exact: true })).toHaveCount(1);
  await expect(table.getByRole("cell", { name: optedIn ? "Local override" : "Release default", exact: true })).toHaveCount((supportsCloud ? 6 : 5) + (optedIn ? 0 : 1));
  await expect(table.getByRole("cell", { name: "Not included in this edition", exact: true })).toHaveCount(supportsCloud ? 0 : 1);
});
