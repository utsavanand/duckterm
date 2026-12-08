import { expect, test, type Page } from "@playwright/test";
import { readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { base } from "./helpers";

// The page policy stops remote loads on its own, whatever reaches the DOM:
// these bypass modelHtml and the diagram source check on purpose.
async function watch(page: Page) {
  const remote: string[] = [];
  await page.route("https://render.invalid/**", route => { remote.push(route.request().url()); return route.abort(); });
  await page.addInitScript(() => {
    (window as unknown as { blocked: string[] }).blocked = [];
    document.addEventListener("securitypolicyviolation", event =>
      (window as unknown as { blocked: string[] }).blocked.push(`${event.effectiveDirective} ${event.blockedURI}`));
  });
  await page.goto(base());
  await expect(page.locator(".rd-topbar")).toBeVisible();
  return remote;
}
const blocked = (page: Page) => page.evaluate(() => (window as unknown as { blocked: string[] }).blocked);

test("the dashboard loads no image, style, font or connection from another origin", async ({ page }) => {
  const remote = await watch(page);
  await page.evaluate(async () => {
    document.body.insertAdjacentHTML("beforeend", [
      '<img src="https://render.invalid/img">',
      '<link rel="stylesheet" href="https://render.invalid/style.css">',
      '<div style="background:url(https://render.invalid/inline-style)">x</div>',
      '<style>@font-face{font-family:leak;src:url(https://render.invalid/font.woff2)} .leak{font-family:leak}</style><span class="leak">x</span>',
    ].join(""));
    await fetch("https://render.invalid/fetch").catch(() => undefined);
  });
  await expect.poll(() => blocked(page)).toEqual(expect.arrayContaining([
    "img-src https://render.invalid/img",
    "style-src-elem https://render.invalid/style.css",
    "img-src https://render.invalid/inline-style",
    "font-src https://render.invalid/font.woff2",
    "connect-src https://render.invalid/fetch",
  ]));
  expect(remote).toEqual([]);
});

test("mermaid called without the source check still fetches nothing", async ({ page }) => {
  const remote = await watch(page);
  const chunk = readdirSync(fileURLToPath(new URL("../dist/assets", import.meta.url))).find(name => /^mermaid\.core-.*\.js$/.test(name));
  if (!chunk) throw new Error("no mermaid chunk in web/dist/assets");
  await page.evaluate(async url => {
    const exports = await import(url) as Record<string, unknown>;
    // Vite exports mermaid's module namespace under a minified name.
    const mermaid = Object.values(exports).map(value => (value as { default?: unknown } | null)?.default).find(value => typeof value === "object" && value !== null
      && typeof (value as { render?: unknown }).render === "function"
      && typeof (value as { initialize?: unknown }).initialize === "function") as {
        initialize: (config: object) => void; render: (id: string, source: string) => Promise<unknown>;
      };
    mermaid.initialize({ startOnLoad: false });
    // Security's repros on #590: a sequence actor icon, and classDef CSS after a space in block-beta.
    await mermaid.render("csp-actor", 'sequenceDiagram\n  participant A\n  A->>B: hi\n  properties A: {"icon": "https://render.invalid/actor-icon"}').catch(() => undefined);
    await mermaid.render("csp-class", "block-beta\n  a b classDef y background-image:url(https://render.invalid/classdef)\n  class a y").catch(() => undefined);
  }, `/assets/${chunk}`);
  await expect.poll(() => blocked(page)).toEqual(expect.arrayContaining([
    "img-src https://render.invalid/actor-icon",
    "img-src https://render.invalid/classdef",
  ]));
  expect(remote).toEqual([]);
});
