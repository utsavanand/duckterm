import { useEffect, type RefObject } from "react";

let sequence = 0;

// Review diagrams are written by a model reading a diff, or built from symbol
// names in it, so a prompt injection can reach them. mermaid.render() puts the
// diagram into the live page to measure it, so anything that fetches has
// fetched before the SVG can be checked (security on #509). The decision is
// made on the source: no styling (init directives, frontmatter, classDef,
// style, linkStyle copy CSS with url() into the SVG), no HTML in labels (<, or
// mermaid's #name; and &name; entity codes for it), no node images or icons
// (@{ … }) and no click links. A refused diagram stays as readable source.
const UNSAFE_SOURCE = /%%\{|^\s*---|^\s*(classDef|style|linkStyle|click)\s|<|@\{|[#&]#?\w+;/im;
export function diagramSourceSafe(source: string): boolean {
  return !UNSAFE_SOURCE.test(source);
}

// The rendered SVG is checked again before it goes into the review: only
// drawing elements (no foreignObject, so no HTML, and no image), no event
// handlers, hrefs only to the SVG's own #ids, url() only to #ids in any
// attribute or <style>, and no @import, image-set or CSS escapes.
const SVG_ELEMENTS = new Set([
  "svg", "g", "defs", "style", "title", "desc", "marker", "symbol", "use", "clipPath", "mask",
  "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "textPath",
  "linearGradient", "radialGradient", "stop", "filter", "feDropShadow", "feGaussianBlur", "feOffset",
  "feFlood", "feComposite", "feMerge", "feMergeNode", "feBlend", "feColorMatrix",
]);
const URL_REF = /url\(\s*(['"]?)\s*([^'")\s]*)/gi;
function cssSafe(css: string): boolean {
  if (/@import|image-set|\\/i.test(css)) return false;
  return [...css.matchAll(URL_REF)].every(match => match[2].startsWith("#"));
}
export function diagramSvgSafe(svg: string): boolean {
  const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
  if (doc.getElementsByTagName("parsererror").length || doc.documentElement.localName !== "svg") return false;
  return [doc.documentElement, ...doc.documentElement.querySelectorAll("*")].every(el =>
    SVG_ELEMENTS.has(el.localName)
    && (el.localName !== "style" || cssSafe(el.textContent ?? ""))
    && [...el.attributes].every(a =>
      !a.localName.toLowerCase().startsWith("on")
      && (a.localName.toLowerCase() !== "href" || a.value.trim().startsWith("#"))
      && cssSafe(a.value)));
}

// Render `pre.rd-mermaid` blocks inside a container into SVG. The mermaid
// chunk loads lazily, as Messages does; a failed or refused render keeps the source.
export function useMermaid(container: RefObject<HTMLElement | null>, dependency: unknown) {
  useEffect(() => {
    const blocks = container.current?.querySelectorAll<HTMLElement>("pre.rd-mermaid:not([data-rendered])");
    if (!blocks || blocks.length === 0) return;
    let live = true;
    import("mermaid").then(async ({ default: mermaid }) => {
      if (!live) return;
      const dark = document.documentElement.getAttribute("data-theme") !== "light";
      mermaid.initialize({ suppressErrorRendering: true, startOnLoad: false, securityLevel: "strict", theme: dark ? "dark" : "default", htmlLabels: false,
        flowchart: { htmlLabels: false }, class: { htmlLabels: false },
        secure: ["secure", "securityLevel", "startOnLoad", "maxTextSize", "maxEdges", "themeCSS", "themeVariables", "fontFamily", "htmlLabels", "flowchart", "class", "suppressErrorRendering"] });
      for (const el of [...blocks]) {
        el.setAttribute("data-rendered", "1");
        const source = el.textContent ?? "";
        if (!diagramSourceSafe(source)) continue;
        try {
          const { svg } = await mermaid.render(`rdr-${++sequence}`, source);
          if (!diagramSvgSafe(svg)) continue;
          const host = document.createElement("div");
          host.className = "rd-mermaid-svg";
          host.innerHTML = svg;
          el.replaceWith(host);
        } catch { /* invalid diagram: keep the readable source */ }
      }
    }).catch(() => { /* chunk unavailable: keep the source */ });
    return () => { live = false; };
  }, [container, dependency]);
}
