import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { AnnotatedText } from "./AnnotatedText";

afterEach(() => { window.getSelection()?.removeAllRanges(); cleanup(); });

it("keeps a selected word intact when equivalent saved comments are refreshed", () => {
  const notes = [{ id: "1", quote: "selected word", note: "Keep this", created_at: 1 }];
  const view = render(<AnnotatedText className="reply" source="The selected word and the rest of the reply." annotations={notes} />);
  const text = view.container.querySelector("mark")!.firstChild!;
  const range = document.createRange();
  range.setStart(text, 9); range.setEnd(text, 13);
  const selection = window.getSelection()!;
  selection.removeAllRanges(); selection.addRange(range);
  expect(selection.toString()).toBe("word");
  view.rerender(<AnnotatedText className="reply" source="The selected word and the rest of the reply." annotations={notes.map(note => ({ ...note }))} />);
  expect(selection.toString()).toBe("word");
  expect(view.container.querySelector("mark")!.firstChild).toBe(text);
});

it("updates added, edited and removed comments without interpreting them as HTML", () => {
  const note = { id: "1", quote: "word", note: "Original note", created_at: 1 };
  const view = render(<AnnotatedText className="reply" source="The **word**." annotations={[]} />);
  view.rerender(<AnnotatedText className="reply" source="The **word**." annotations={[note]} />);
  expect(view.container.querySelector("strong mark")?.getAttribute("aria-label")).toBe("word — Original note");
  view.rerender(<AnnotatedText className="reply" source="The **word**." annotations={[{ ...note, note: '<img src=x onerror="alert(1)">' }]} />);
  expect(view.container.querySelector("mark")?.getAttribute("aria-label")).toContain('<img src=x onerror="alert(1)">');
  expect(view.container.querySelector("img")).toBeNull();
  view.rerender(<AnnotatedText className="reply" source="The **word**." annotations={[]} />);
  expect(view.container.querySelector("mark")).toBeNull();
  expect(view.container.querySelector("strong")?.textContent).toBe("word");
});
