import { expect, test } from "./test";
import { api, apiPost, base, seedSession } from "./helpers";

// Oracle Relay, through the real server: a blocking permission request shows
// up as a note in the control tower's chat, and Approve there reaches the
// polling hook exactly like the dashboard's approval path.
test("a permission request becomes an Oracle note and is approved from the chat", async ({ page }) => {
  const key = `e2e-relay-${Date.now()}`;
  await seedSession(key, { name: "relay-bot", group: "RelayTeam" });
  const reg = await apiPost("/approvals", {
    session_key: key,
    tool_name: "Bash",
    tool_input: { command: "pytest -q tests/relay" },
  });
  const id = reg.body.id as string;

  await page.goto(base());
  await expect(page.locator(".rd-topbar").getByRole("button", { name: /^Fleet monitor/ })).toContainText("1");
  await page.locator(".rd-topbar").getByRole("button", { name: /^Fleet monitor/ }).click();
  const note = page.getByRole("complementary", { name: "Oracle chat" }).getByRole("group", { name: "Approval from relay-bot" });
  await expect(note).toContainText("pytest -q tests/relay");
  await page.getByRole("button", { name: "Open Needs you" }).click();
  const needs = page.getByRole("dialog", { name: "Needs you" });
  await expect(needs).toContainText("relay-bot");
  await needs.getByRole("button", { name: "Close" }).click();

  await note.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(note).toContainText("You approved. Relayed through the approval request.");

  const res = await api(`/approvals/${id}/decision`);
  expect(((await res.json()) as { status: string }).status).toBe("approve");
});
