import { expect, test } from "@playwright/test";

const rows = ["Autopilot", "Oracle main chat", "Support"];

test.use({ viewport: { width: 1440, height: 900 } });

test("Autopilot, Oracle and Support share one strip of icons, and Support fills the work area", async ({ page }) => {
  await page.goto("/");
  const boxes = [];
  for (const name of rows) {
    const row = page.locator(".rd-sidebar-tops").getByRole("button", { name, exact: true });
    await expect(row).toBeVisible();
    boxes.push((await row.boundingBox())!);
  }
  for (const box of boxes) {
    expect(box.y).toBe(boxes[0].y);
    expect(box.height).toBeLessThan(44);
  }
  // The label stays for screen readers but takes one pixel.
  expect((await page.locator(".rd-sidebar-tops").getByText("How DuckWorks works").boundingBox())!.width).toBeLessThanOrEqual(1);
  await expect(page.getByRole("button", { name: "Support", exact: true })).toHaveAttribute("title", "Support · how DuckWorks works");

  await page.getByRole("button", { name: "Support", exact: true }).click();
  const chat = (await page.getByRole("complementary", { name: "Support chat" }).boundingBox())!;
  const sidebar = (await page.locator(".rd-sidebar-tops").boundingBox())!;
  // The chat starts at the sidebar's edge and runs to the window's: no centred column.
  expect(Math.abs(chat.x - (sidebar.x + sidebar.width))).toBeLessThan(4);
  expect(chat.x + chat.width).toBeGreaterThan(1440 - 4);
});
