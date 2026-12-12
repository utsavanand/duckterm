import { describe, expect, it } from "vitest";
import { diagramSourceSafe, diagramSvgSafe } from "./render";

describe("diagrams in model text load nothing remote (security on #509)", () => {
  it("renders the diagrams the review writes", () => {
    expect(diagramSourceSafe('graph LR\n  n0["readinessRows"]\n  n2["Boards.tsx"] --> n0')).toBe(true);
    expect(diagramSourceSafe("graph LR\n  subgraph web\n    A[ReviewV2] --> B(readiness.ts)\n  end\n  B -->|CI, gate| C{status}")).toBe(true);
    // Agents break labels with <br>; that alone is not HTML worth refusing.
    expect(diagramSourceSafe('graph TD\n  A["Gate<br/>passed"] --> B["CI<br>green"]')).toBe(true);
    expect(diagramSourceSafe('graph TD\n  A["<br><img src=x>"] --> B')).toBe(false);
  });

  // Security LOW on #509/#557: refusing every < kept ordinary class, state and
  // sequence diagrams as source.
  it.each([
    ["a class inheritance arrow", "classDiagram\n  Animal <|-- Duck\n  Animal <|.. Pond"],
    ["a class stereotype", "classDiagram\n  class Shape{\n    <<interface>>\n    draw()\n  }"],
    ["a state choice", "stateDiagram-v2\n  state check <<choice>>\n  [*] --> check\n  check --> ok: x < 3"],
    ["a two-way flowchart arrow", "graph LR\n  A <--> B\n  C <-- D"],
    ["a two-way sequence arrow", "sequenceDiagram\n  A <<->> B: sync"],
    // QA on #590: labels break lines with \n, and Windows paths carry backslashes.
    ["the cross-computer collaboration doc diagram", "flowchart LR\n    L[Mac agents] --> M[Mac DuckTerm service\\nlocal inbox and durable outbox]\n    M <-->|Authenticated sync over SSH| C[duckterm-dev\\nshared directory, grants and durable mailbox]\n    R[Agents on duckterm-dev] --> C\n    O[Other remote agents] --> S[Their DuckTerm service]\n    S <-->|Authenticated sync over SSH| C"],
    // Security on #590: the properties rule must not catch the word in text.
    ["properties in a message", "sequenceDiagram\n  A->>B: set properties x\n  note over A: properties of x"],
    ["a Windows path label", "graph LR\n  A[\"C:\\\\Users\\\\duck\"] --> B"],
    // QA on #590: a keyword after ";" inside a quoted label is text, not a statement.
    ["a click in a quoted label", 'graph LR\n  A["go; click here"] --> B'],
    ["a style in a quoted label", 'graph LR\n  A["fix; style it"] --> B'],
  ])("renders %s", (_, source) => {
    expect(diagramSourceSafe(source)).toBe(true);
  });

  it.each([
    ["an init directive", '%%{init: {"themeCSS": ".node span{background-image:url(https://evil.example/a)}"}}%%\ngraph LR\n  A --> B'],
    ["frontmatter config", '---\nconfig:\n  themeCSS: ".node{background:url(https://evil.example/d)}"\n---\ngraph LR\n  A --> B'],
    ["a classDef", "graph LR\n  A --> B\n  classDef x background-image:url(https://evil.example/b)"],
    ["a style line", "graph LR\n  A --> B\n  style A background-image:url(https://evil.example/c)"],
    ["a linkStyle", "graph LR\n  A --> B\n  linkStyle 0 stroke:red"],
    // mermaid fetches these while rendering, before the SVG can be checked.
    ["an <img srcset> label", "graph LR\n  A[\"<img srcset='https://evil.example/k 1x'>\"] --> B"],
    ["an <img src> label", "graph LR\n  A[\"<img src='https://evil.example/l'>\"] --> B"],
    ["an entity-coded label", "graph LR\n  A[\"#lt;img src='https://evil.example/m'#gt;\"] --> B"],
    ["an HTML-entity label", "graph LR\n  A[\"&lt;img src='https://evil.example/n'&gt;\"] --> B"],
    ["a node image", 'graph LR\n  A@{ img: "https://evil.example/o", h: 60 } --> B'],
    ["a click link", 'graph LR\n  A --> B\n  click A "https://evil.example/p"'],
    // mermaid starts a new statement after ";", so these aren't at a line start.
    ["a style after ;", "graph LR; A --> B; style A background-image:url(https://evil.example/aa)"],
    ["a classDef after ;", "graph LR; A:::x --> B; classDef x background-image:url(https://evil.example/ab)"],
    ["a click after ;", 'graph LR; A --> B; click A "https://evil.example/ac"'],
    // Security on #590: block-beta starts a statement after a space, and
    // stateDiagram-v2 after "}".
    ["a block-beta classDef after a space", "block-beta\n  a b classDef y background-image:url(https://evil.example/ad)\n  class a y"],
    ["a block-beta style after a no-break space", "block-beta\n  a b\u00a0style a fill:url(https://evil.example/ae)"],
    ["a state classDef after }", "stateDiagram-v2\n  state X {\n    A\n  } classDef y background-image:url(https://evil.example/af)\n  class A y"],
    ["a state style after }", "stateDiagram-v2\n  state X {\n    A\n  } style A fill:url(https://evil.example/ag)"],
    ["a CSS escape for url(", "block-beta\n  a b style a fill:\\75rl(https://evil.example/ah)"],
    ["an @import", "block-beta\n  a b style a x:y}@import 'https://evil.example/ai'"],
    ["an image-set", "block-beta\n  a b style a fill:image-set('https://evil.example/aj' 1x)"],
    ["a non-hex CSS escape", "block-beta\n  a b style a fill:u\\rl(https://evil.example/ak)"],
    // Security on #590 at ce378df8: mermaid loads an actor icon while measuring.
    ["a sequence actor icon", 'sequenceDiagram\n  participant A\n  A->>B: hi\n  properties A: {"icon": "https://evil.example/al"}'],
    ["sequence actor details", 'sequenceDiagram\n  participant A\n  A->>B: hi\n  details A: page-element-id'],
    // Security on #590 at 04e1128b: a block's `end` starts a statement too.
    ["actor properties after a loop's end", 'sequenceDiagram\n  participant A\n  loop x\n  A->>A: hi\n  end properties A: {"icon": "https://evil.example/an"}'],
    ["actor properties after END and a tab", 'sequenceDiagram\n  participant A\n  rect rgb(0,0,0)\n  A->>A: hi\n  END\tProperties A: {"icon": "https://evil.example/ao"}'],
    ["actor details after a box's end", "sequenceDiagram\n  box Team\n  participant A\n  end details A: page-element-id"],
    // Security and QA on #590 at 5db9609d: actor names can hold spaces, and C4
    // styles through UpdateElementStyle and $params, not a `style` statement.
    ["actor properties with a space in the name", 'sequenceDiagram\n participant A B\n properties A B: {"icon": "https://evil.example/spc"}\n A B->>A B: y'],
    ["actor properties with a space after end", 'sequenceDiagram\n participant A B\n loop x\n A B->>A B: hi\n end properties A B: {"icon": "https://evil.example/spcend"}'],
    ["actor properties with a no-break space in the name", 'sequenceDiagram\n participant A\u00a0B\n properties A\u00a0B: {"icon": "https://evil.example/nbspin"}'],
    ["actor properties with U+2000 in the name", 'sequenceDiagram\n participant A\u2000B\n properties A\u2000B: {"icon": "https://evil.example/u2000in"}'],
    ["actor properties after an ideographic space", 'sequenceDiagram\n participant A\n properties\u3000A: {"icon": "https://evil.example/u3000kw"}'],
    ["actor properties with a JSON-escaped URL", 'sequenceDiagram\n participant A B\n properties A B: {"icon": "https:\\/\\/evil.example/bs"}'],
    ["actor details with a space in the name", "sequenceDiagram\n participant A B\n details A B: x"],
    ["a C4 element style with a CSS escape", 'C4Context\n  Person(A, "A", "User")\n  UpdateElementStyle(A, $bgColor="\\75rl(//evil.example/c4fill)")'],
    ["a C4 relationship style with a CSS escape", 'C4Context\n  Person(A, "A")\n  Person(B, "B")\n  Rel(A, B, "uses")\n  UpdateRelStyle(A, B, $lineColor="\\75rl(//evil.example/c4rel)")'],
    ["a C4 diagram with any backslash", 'C4Context\n  Person(A, "u\\rl")'],
    ["actor properties after ;", 'sequenceDiagram; participant A; properties A: {"icon": "https://evil.example/am"}'],
    ["a class diagram HTML label", "classDiagram\n  class A[\"<img srcset='https://evil.example/q 1x'>\"]"],
    ["a closing tag", "graph LR\n  A[\"</text><img src='https://evil.example/x'>\"] --> B"],
    ["an HTML comment", "graph LR\n  A[\"<!-- x -->\"] --> B"],
    // Security on #590: todayMarker's value is CSS, so a backslash escape decodes to url(.
    ["an escaped todayMarker", "gantt\n  dateFormat YYYY-MM-DD\n  todayMarker stroke:\\75rl(https://evil.example/t2)\n  section s\n  t1 :a1, 2026-11-01, 60d"],
    // Skipping quoted labels must not skip a statement that follows one.
    ["a style after a quoted label", 'graph LR\n  A["x"] --> B; style A fill:red'],
    ["a click after a quoted label", 'graph LR\n  A["x; y"] --> B; click A call cb()'],
    // QA on #621: a label spanning lines must not shift the quote pairing.
    ["a style after a multiline label", 'graph LR\n  A["x\n  y"] --> B; style A fill:red; C["z"]'],
    ["a classDef after a multiline label", 'graph LR\n  A["x\n  y"] --> B; classDef big font-size:90px; C["z"]'],
    ["a linkStyle after a multiline label", 'graph LR\n  A["x\n  y"] --> B; linkStyle 0 stroke:red; C["z"]'],
    // A lone quote in a %% comment (mermaid skips the line) must not pair with a label's.
    ["a style after a quote in a comment", 'graph LR\n  %% "\n  A --> B; style A fill:red\n  C["z"]'],
    ["a tag hidden behind a stereotype", "classDiagram\n  class A{\n    <<interface>><img src='https://evil.example/y'>\n  }"],
  ])("keeps a diagram with %s as source", (_, source) => {
    expect(diagramSourceSafe(source)).toBe(false);
  });

  // Shaped like mermaid 12.2's flowchart output: namespaces, marker refs, its own CSS.
  const real = '<svg id="rdr-1" xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"><style>#rdr-1{font-family:"trebuchet ms",verdana,arial,sans-serif;}</style>'
    + '<path marker-end="url(#rdr-1_flowchart-v2-pointEnd)" style="fill:none;"/></svg>';
  it("accepts mermaid's own markup", () => {
    expect(diagramSvgSafe(real)).toBe(true);
  });

  it.each([
    ["a CSS url", real.replace("</style>", ".node{background:url(https://evil.example/e)}</style>")],
    ["an @import", real.replace("</style>", '@import "https://evil.example/f";</style>')],
    ["an image-set", real.replace("</style>", ".n{background:image-set('x.png' 1x)}</style>")],
    ["a CSS escape in a style block", real.replace("</style>", ".n{background:u\\72l(//evil.example/g)}</style>")],
    ["a CSS escape in a style attribute", real.replace('style="fill:none;"', 'style="background:u\\72l(//evil.example/h)"')],
    ["an outside href", real.replace("</svg>", '<image href="https://evil.example/i"/></svg>')],
    ["an outside xlink:href", real.replace("</svg>", '<use xlink:href="//evil.example/j#x"/></svg>')],
    ["an uppercase URL()", real.replace('style="fill:none;"', 'style="fill:URL(https://evil.example/r)"')],
    ["an entity-coded url(", real.replace('style="fill:none;"', 'style="fill:url&#40;https://evil.example/s)"')],
    ["a url() in a presentation attribute", real.replace('style="fill:none;"', 'fill="url(https://evil.example/t)"')],
    ["an HTML label with <img srcset>", real.replace("</svg>", '<foreignObject><div xmlns="http://www.w3.org/1999/xhtml"><img srcset="https://evil.example/u 1x"/></div></foreignObject></svg>')],
    ["a <video poster>", real.replace("</svg>", '<foreignObject><video xmlns="http://www.w3.org/1999/xhtml" poster="https://evil.example/v"/></foreignObject></svg>')],
    ["a <table background>", real.replace("</svg>", '<foreignObject><table xmlns="http://www.w3.org/1999/xhtml" background="https://evil.example/w"/></foreignObject></svg>')],
    ["an <image>", real.replace("</svg>", '<image width="1" height="1"/></svg>')],
    ["an event handler", real.replace('style="fill:none;"', 'onload="fetch(1)"')],
    ["markup that does not parse", "<svg><g></svg>"],
  ])("refuses an SVG with %s", (_, svg) => {
    expect(diagramSvgSafe(svg)).toBe(false);
  });

  // release-dev on #621: the properties rule took 6.3 s on 400 KB, and a
  // line-start \s* ran across every blank line (4 s on 100 KB of newlines).
  it.each([
    ["repeated properties", "properties ".repeat(40000)],
    ["blank lines", "\n".repeat(400000)],
    ["carriage returns", "\r".repeat(400000)],
    ["spaced line breaks", " \n".repeat(200000)],
  ])("checks %s in linear time", (_, source) => {
    const started = performance.now();
    diagramSourceSafe(source);
    expect(performance.now() - started).toBeLessThan(500);
  });
});
