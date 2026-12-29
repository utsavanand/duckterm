import { expect, test } from "./test";
import { tmpdir } from "node:os";
import { apiPost, base } from "./helpers";

test("patched diagram dependencies render while message HTML stays sanitized", async ({ page }) => {
  const launched = await apiPost("/sessions/launch", {
    command: "cat",
    cwd: tmpdir(),
    name: "security-render",
    runtime: "generic",
    in_terminal: false,
    test: true,
  });
  expect(launched.status).toBe(200);
  const key = launched.body.session_key as string;
  const remote: string[] = [];
  await page.route(/^https?:\/\/render\.invalid\//, (route) => { remote.push(route.request().url()); return route.abort(); });
  await page.route(`**/sessions/${key}/messages`, (route) => route.fulfill({
    json: {
      messages: [{
        id: 1,
        role: "assistant",
        blocks: [{
          type: "text",
          text: [
            '<img src="invalid" onerror="document.body.dataset.compromised=1">',
            '<script>document.body.dataset.compromised=1</script>',
            "```mermaid\nflowchart LR\nA[Safe] --> B[Diagram]\n```",
            "```mermaid\nmindmap\n  root((Safe))\n    Diagram\n```",
            // Arrows and stereotypes are not HTML; these render (security LOW on #509/#557).
            "```mermaid\nclassDiagram\n  Animal <|-- Duck\n  class Shape{\n    <<interface>>\n    draw()\n  }\n```",
            "```mermaid\nstateDiagram-v2\n  state check <<choice>>\n  [*] --> check\n  check --> Done: x < 3\n```",
            // A stereotype named like a tag with CSS after it: the url( and @import keep it
            // as source (security on #590), so it never reaches mermaid.
            "```mermaid\nclassDiagram\n  class Pond{\n    <<style>>\n    @import url(https://render.invalid/stereotype);\n  }\n```",
            "```mermaid\ngraph LR\n  A --> B -->\n```",
            // Security on #590: mermaid loads an actor icon while measuring, so it stays as source.
            '```mermaid\nsequenceDiagram\n  participant A\n  A->>B: hi\n  properties A: {"icon": "https://render.invalid/actor-icon"}\n```',
            '```mermaid\nsequenceDiagram\n  participant A\n  loop x\n  A->>A: hi\n  end properties A: {"icon": "https://render.invalid/end-icon"}\n```',
            '```mermaid\nsequenceDiagram\n  participant A B\n  properties A B: {"icon": "https://render.invalid/space-icon"}\n  A B->>A B: y\n```',
            // QA on #590: C4 styles through UpdateElementStyle, and Chromium decodes \\75rl( to url(.
            '```mermaid\nC4Context\n  Person(A, "A", "User")\n  UpdateElementStyle(A, $bgColor="\\75rl(//render.invalid/c4fill)")\n```',
          ].join("\n\n"),
        }],
      }],
    },
  }));
  try {
    const response = await page.goto(base());
    expect(response?.headers()["x-frame-options"]).toBe("DENY");
    expect(response?.headers()["cache-control"]).toBe("no-store");
    await page.locator(".rd-row-name", { hasText: "security-render" }).click();
    await page.locator(".rd-view-toggle").getByRole("button", { name: "Messages", exact: true }).click();
    await expect(page.locator(".rd-mermaid-svg svg")).toHaveCount(4);
    await expect(page.locator(".rd-msg-text:visible")).toContainText("@import url(https://render.invalid/stereotype)");
    await expect(page.locator(".rd-msg-text:visible")).toContainText("https://render.invalid/actor-icon");
    await expect(page.locator(".rd-msg-text:visible")).toContainText("https://render.invalid/end-icon");
    await expect(page.locator(".rd-msg-text:visible")).toContainText("https://render.invalid/space-icon");
    await expect(page.locator(".rd-msg-text:visible")).toContainText("render.invalid/c4fill");
    await expect(page.locator(".rd-mermaid-svg").nth(2)).toContainText("Duck");
    await expect(page.locator(".rd-mermaid-svg").nth(3)).toContainText("Done");
    await expect(page.locator(".rd-mermaid-svg").first()).toContainText("Safe");
    expect(await page.locator("body").getAttribute("data-compromised")).toBeNull();
    await expect(page.locator(".rd-msg-text:visible script, .rd-msg-text [onerror]")).toHaveCount(0);
    // QA on #557: a diagram mermaid can't parse used to leave its "Syntax error" graphic on the page.
    await expect(page.locator(".error-icon, .error-text")).toHaveCount(0);
    expect(remote, "Diagrams must cause no remote requests").toEqual([]);
  } finally {
    await apiPost(`/sessions/${key}/stop`);
  }
});
