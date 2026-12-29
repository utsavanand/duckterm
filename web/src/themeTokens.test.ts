// @vitest-environment node
import { readFileSync, readdirSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

const root = join(process.cwd(), "src");
function styles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap(entry => {
    const path = join(dir, entry.name);
    return entry.isDirectory() ? styles(path) : path.endsWith(".css") ? [path] : [];
  });
}
function violations(source: string): string[] {
  const css = source.replace(/\/\*[\s\S]*?\*\//g, "");
  const problems: string[] = [];
  if (/#[\da-f]{3,8}\b|\b(?:rgba?|hsla?|oklch|oklab|lab|lch|color)\((?!\s*var\()/i.test(css)) problems.push("local color");
  for (const match of css.matchAll(/(?:^|[;{])\s*(border(?:-(?:top|bottom)-(?:left|right))?-radius|box-shadow)\s*:\s*([^;}]+)/g)) {
    const value = match[2].trim().replace(/\s*!important$/, "");
    if (match[1] === "box-shadow" ? value !== "none" : !/^(?:0|var\(--radius(?:-round)?\))$/.test(value)) problems.push(match[1]);
  }
  if (/@font-face/.test(css)) problems.push("local font face");
  return problems;
}

describe("shared visual vocabulary", () => {
  it("rejects local palettes and shapes, including minified CSS", () => {
    expect(violations(".x{color:#abc;border-radius:3px;box-shadow:0 0 3px black}")).toEqual(["local color", "border-radius", "box-shadow"]);
    expect(violations(".x{color:rgba(0,0,0,.5);border-top-left-radius:4px}")).toEqual(["local color", "border-top-left-radius"]);
    expect(violations(".x{color:hsl(120 50% 50%)}")).toEqual(["local color"]);
    expect(violations(".x{color:oklch(.8 .1 120)}")).toEqual(["local color"]);
    expect(violations(".x{background:rgba(var(--glass-panel-rgb),var(--glass-panel-opacity))}")).toEqual([]);
    expect(violations(".x{box-shadow:var(--shadow-selected)}")).toEqual(["box-shadow"]);
    expect(violations(".x{box-shadow:var(--anything)}")).toEqual(["box-shadow"]);
    expect(violations("/* #abcdef */ .x{color:var(--fg);border-radius:var(--radius);box-shadow:none}")).toEqual([]);
  });
  it("keeps page CSS free of palettes, rounded corners, local shadows and font faces", () => {
    const errors = styles(root).filter(path => path !== join(root, "theme.css"))
      .flatMap(path => violations(readFileSync(path, "utf8")).map(issue => `${relative(root, path)}: ${issue}`));
    expect(errors).toEqual([]);
  });
  it("ships all font files with their licenses and declares them only once", () => {
    const theme = readFileSync(join(root, "theme.css"), "utf8");
    expect(theme.match(/@font-face/g)).toHaveLength(3);
    for (const name of ["Geist-Variable.woff2", "GeistMono-Variable.woff2", "InterTight-Variable.woff2"]) {
      expect(readFileSync(join(root, "fonts", name)).subarray(0, 4).toString()).toBe("wOF2");
    }
    expect(readFileSync(join(root, "fonts/Geist-OFL.txt"), "utf8")).toContain("SIL OPEN FONT LICENSE");
    expect(readFileSync(join(root, "../public/licenses/InterTight-OFL.txt"), "utf8")).toContain("SIL OPEN FONT LICENSE");
  });
});
