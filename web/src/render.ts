import DOMPurify from "dompurify";
import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import css from "highlight.js/lib/languages/css";
import diff from "highlight.js/lib/languages/diff";
import go from "highlight.js/lib/languages/go";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import python from "highlight.js/lib/languages/python";
import rust from "highlight.js/lib/languages/rust";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";
import { marked } from "marked";

// Markdown -> sanitized HTML for the Messages view, with syntax-highlighted
// code fences. hljs CORE + a hand-picked language set keeps the bundle small
// (the full build ships 190+ grammars); a fence in an unregistered language
// renders as plain escaped code rather than paying for auto-detection.
hljs.registerLanguage("bash", bash);
hljs.registerAliases(["sh", "shell", "zsh"], { languageName: "bash" });
hljs.registerLanguage("css", css);
hljs.registerLanguage("diff", diff);
hljs.registerLanguage("go", go);
hljs.registerLanguage("javascript", javascript);
hljs.registerAliases(["js", "jsx"], { languageName: "javascript" });
hljs.registerLanguage("json", json);
hljs.registerLanguage("python", python);
hljs.registerAliases(["py"], { languageName: "python" });
hljs.registerLanguage("rust", rust);
hljs.registerLanguage("sql", sql);
hljs.registerLanguage("typescript", typescript);
hljs.registerAliases(["ts", "tsx"], { languageName: "typescript" });
hljs.registerLanguage("xml", xml);
hljs.registerAliases(["html"], { languageName: "xml" });
hljs.registerLanguage("yaml", yaml);
hljs.registerAliases(["yml"], { languageName: "yaml" });

function escapeHtml(s: string): string {
  return s
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

marked.use({
  renderer: {
    code({ text, lang }: { text: string; lang?: string }) {
      // Mermaid fences render as diagrams client-side (Messages lazy-loads
      // the mermaid chunk only when one exists). Emit the source escaped in
      // a tagged block; invalid diagrams stay readable as code.
      if (lang === "mermaid") {
        return `<pre class="rd-mermaid"><code>${escapeHtml(text)}</code></pre>\n`;
      }
      const language = lang && hljs.getLanguage(lang) ? lang : null;
      const body = language
        ? hljs.highlight(text, { language }).value
        : escapeHtml(text);
      return `<pre><code class="hljs">${body}</code></pre>\n`;
    },
  },
});

// The same registered grammars, for views that highlight code line by line.
export const highlighter = hljs;

export function html(md: string): string {
  return DOMPurify.sanitize(marked.parse(md, { async: false }) as string);
}

// Text a model wrote about content someone else controls (a PR diff can carry
// a prompt injection), or that someone else wrote (an issue body). Rendering it
// must not fetch anything: a remote image, an <input type="image"> or a style
// url() would carry what the model was told to leak in its URL. An allowlist,
// because a list of forbidden tags missed <input type="image">.
const MODEL_TAGS = [
  "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "b", "i", "del", "s",
  "code", "pre", "kbd", "sup", "sub", "blockquote", "ul", "ol", "li", "a", "span", "div",
  "table", "thead", "tbody", "tr", "th", "td",
];
const MODEL_ATTRS = ["href", "title", "class", "start", "align", "colspan", "rowspan"];

export function modelHtml(md: string): string {
  return DOMPurify.sanitize(marked.parse(md, { async: false }) as string, {
    ALLOWED_TAGS: MODEL_TAGS,
    ALLOWED_ATTR: MODEL_ATTRS,
    ALLOW_DATA_ATTR: false,
  });
}

// Diagrams in model and agent text (review cards, transcripts) can carry a
// prompt injection. mermaid.render() puts the diagram into the live page to
// measure it, so anything that fetches has fetched before the SVG can be
// checked (security on #509). The decision is made on the source: no styling
// (init directives, frontmatter, classDef, style, linkStyle copy CSS with url()
// into the SVG, at a line start or after ";" or "}"; block-beta also starts a
// statement after a space, so any url(, @import or image-set in the source is
// refused too, and a backslash whenever the source styles anything (style
// anywhere in a word, so C4's UpdateElementStyle counts, gantt todayMarker, C4 $param= values, or
// any C4 diagram), since a CSS escape such as \75rl( or u\rl( decodes to url(;
// labels use \n for line breaks), no sequence actor properties or details
// anywhere, matched up to the colon because an actor name can hold spaces and
// `end` and other block closers also start a statement (an actor icon is an
// image mermaid loads while measuring),
// no HTML in labels (a tag start: < before a letter, /, ! or ?; or mermaid's
// #name; and &name; entity codes for it), no node images or icons
// (@{ … }) and no click links. Arrows and stereotypes are not tags: A <|-- B,
// A <--> B, <<interface>> and <<choice>> render. <br> alone is kept: agents use
// it for line breaks, and with HTML labels off mermaid draws it as one. A
// refused diagram stays as readable source.
// Whitespace at a line start never runs on past the line's end, and
// properties/details are checked per statement in actorProperties: both keep
// the check linear on long or adversarial text (release-dev on #621: 6.3 s
// for 400 KB of "properties ").
const UNSAFE_SOURCE = /%%\{|^[^\S\n\r\u2028\u2029]*---|url\s*\(|@import|image-set|<[a-z/!?]|@\{|[#&]#?\w+;/im;
// Quoted label text is skipped here, so A["go; click here"] still renders.
// Only quotes paired on one line are skipped: mermaid strings span lines, and
// a %% comment can hold a lone quote, so any unpaired quote shifts the pairing
// (QA on #621) and the whole source is checked instead.
const STATEMENT = /(^|[;}])[^\S\n\r\u2028\u2029]*(classDef|style|linkStyle|click)\s/im;
const STYLES = /classDef|style|linkStyle|todayMarker|\$\w+\s*=|^[^\S\n\r\u2028\u2029]*C4\w*/im;
// A sequence actor's properties or details, matched up to the colon because an
// actor name can hold spaces: the first keyword in a statement with a colon
// after it.
function actorProperties(source: string): boolean {
  return source.split(/[\n;]/).some(statement => {
    const at = statement.search(/\b(properties|details)\s/i);
    return at >= 0 && statement.indexOf(":", at) >= 0;
  });
}
export function diagramSourceSafe(source: string): boolean {
  if (source.includes("\\") && STYLES.test(source)) return false;
  const unquoted = source.replace(/"[^"\n]*"/g, "");
  if (STATEMENT.test(unquoted.includes('"') ? source : unquoted)) return false;
  if (actorProperties(source)) return false;
  return !UNSAFE_SOURCE.test(source.replace(/<br\s*\/?>|<<\w+>>/gi, ""));
}

// The rendered SVG is checked again before it goes into the page: only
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

// Mermaid settings for every diagram: labels as SVG text, not HTML, and the
// config keys diagram text may not set (the ones copied into CSS, and these).
export const MERMAID_SAFE = {
  securityLevel: "strict" as const,
  htmlLabels: false,
  suppressErrorRendering: true,
  flowchart: { htmlLabels: false },
  class: { htmlLabels: false },
  secure: ["secure", "securityLevel", "startOnLoad", "maxTextSize", "maxEdges", "themeCSS", "themeVariables", "fontFamily", "htmlLabels", "flowchart", "class", "suppressErrorRendering"],
};
