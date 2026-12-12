import { expect, test, type Page } from "@playwright/test";
import { apiPost, apiDelete, base } from "./helpers";

// Two real dashboard pages, real tmux and WebSockets; only the OS window bridge
// is simulated. Native origin/operation validation has separate Swift coverage.
test("floating transfers one terminal and its shells, preserves drafts, and docks without stopping", async ({ page, context }) => {
  test.setTimeout(90000);
  const launched = await apiPost("/sessions/launch", { command: "cat", cwd: "/tmp", name: "Floating review", test: true, in_terminal: false });
  expect(launched.status).toBe(200);
  const key = String(launched.body.session_key);
  let child: Page | undefined;
  const floated = new Set<string>();
  const changed = async () => page.evaluate(keys => window.dispatchEvent(new CustomEvent("floating-agents-changed", { detail: { keys } })), [...floated]);
  async function bridge(target: Page, floating?: string) {
    await target.exposeFunction("agentWindowTest", async (request: { operation: string; key: string; pinned?: boolean }) => {
      if (request.operation === "restore") return { keys: [...floated], restore: [] };
      if (request.operation === "open") {
        floated.add(request.key); await changed();
        await page.evaluate(() => window.__ducktermReleaseTerminals?.());
        child = await context.newPage();
        await bridge(child, request.key);
        await child.setViewportSize({ width: 720, height: 700 });
        await child.goto(base());
      }
      if (request.operation === "dock" || request.operation === "forget") {
        if (child && !child.isClosed()) {
          await child.evaluate(() => window.dispatchEvent(new CustomEvent("floating-agent-closing", { detail: {} })));
          await child.evaluate(() => window.__ducktermReleaseTerminals?.());
          // Reply before closing the binding's own page.
          const closing = child; setTimeout(() => void closing.close(), 100);
        }
        floated.delete(request.key); await changed();
      }
      return { keys: [...floated] };
    });
    await target.addInitScript(({ floating, keys }) => {
      window.__rubbertermDesktop = { currentTarget: "local", targets: [{ id: "local", name: "This Mac" }], canFloatAgents: true, floatingSession: floating, floatingKeys: keys };
      window.webkit = { messageHandlers: { agentWindow: { postMessage: message => (window as unknown as { agentWindowTest: (arg: unknown) => Promise<unknown> }).agentWindowTest(message) } } };
    }, { floating, keys: [...floated] });
  }
  try {
    await bridge(page);
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto(base());
    await page.locator(".rd-row-name", { hasText: "Floating review" }).click();
    const mainTerminal = page.locator(`.rd-terminal-slot[data-key="${key}"]`);
    await mainTerminal.locator(".xterm-helper-textarea").focus();
    await page.keyboard.type("AGENT_DRAFT");
    await page.locator("#rd-shell-toggle button").click();
    await expect(page.getByRole("region", { name: "Session shell" }).locator(".xterm-rows")).toContainText("/tmp");
    await page.getByRole("region", { name: "Session shell" }).locator(".xterm-helper-textarea").focus();
    await page.keyboard.type("SHELL_DRAFT");
    await expect(page.getByRole("region", { name: "Session shell" }).locator(".xterm-rows")).toContainText("SHELL_DRAFT");
    await page.getByRole("button", { name: "Float agent", exact: true }).click();
    await expect(mainTerminal.getByText("Open in a floating window", { exact: true })).toBeVisible();
    await expect(mainTerminal.locator(".xterm")).toHaveCount(0);
    await expect(page.getByRole("region", { name: "Session shell" })).toHaveCount(0);
    await expect.poll(() => !!child).toBeTruthy();
    const floating = child!;
    await expect(floating.locator(".rd-floating-identity strong")).toHaveText("Floating review");
    await expect(floating.locator(".rd-floating-terminal .xterm-rows")).toContainText("AGENT_DRAFT");
    const shell = floating.getByRole("region", { name: "Session shell" });
    await expect(shell.locator(".xterm-rows")).toContainText("SHELL_DRAFT");
    await floating.getByRole("textbox", { name: "Message agent" }).fill("A kept composer draft");
    await floating.getByRole("button", { name: "Keep on top" }).click();
    await expect(floating.getByRole("button", { name: "Keep on top" })).toHaveAttribute("aria-pressed", "true");
    await shell.getByRole("button", { name: "New shell", exact: true }).click();
    await expect(shell.getByRole("tab")).toHaveCount(2);
    for (const theme of ["dark", "light"] as const) {
      await floating.emulateMedia({ colorScheme: theme });
      for (const width of [720, 520]) {
        await floating.setViewportSize({ width, height: 700 });
        await expect(floating.getByRole("textbox", { name: "Message agent" })).toHaveValue("A kept composer draft");
        if (process.env.FLOAT_SCREENSHOTS) await floating.screenshot({ path: `/tmp/floating-agent-${theme}-${width}.png` });
        await expect.poll(() => floating.evaluate(() => ({ width: innerWidth, scroll: document.documentElement.scrollWidth, outside: [...document.querySelectorAll("body *")].filter(el => el.getBoundingClientRect().right > innerWidth + 1).slice(0, 8).map(el => ({ tag: el.tagName, class: el.className, width: el.getBoundingClientRect().width })) }))).toMatchObject({ width, scroll: width });
      }
    }
    await floating.getByRole("button", { name: "Dock", exact: true }).click();
    await expect(mainTerminal.locator(".xterm-rows")).toContainText("AGENT_DRAFT");
    await expect(page.getByRole("region", { name: "Session shell" }).getByRole("tab")).toHaveCount(2);
    await page.getByRole("region", { name: "Session shell" }).getByRole("tab", { name: "Shell 1", exact: true }).click();
    await expect(page.getByRole("region", { name: "Session shell" }).locator(".xterm-rows")).toContainText("SHELL_DRAFT");
  } finally {
    if (child && !child.isClosed()) await child.close();
    await apiPost(`/sessions/${key}/stop`); await apiDelete(`/sessions/${key}`);
  }
});
