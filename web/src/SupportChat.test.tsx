import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "./api";
import { SupportChat } from "./SupportChat";
import { LEAKY, remoteRefs } from "./test/remoteLoads";
vi.mock("./api", () => ({ api: { supportChat: vi.fn(), supportAsk: vi.fn() } }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

// A support answer quotes doctor results and the user's own question, so a
// planted instruction can reach it like any other model text.
it("renders answers without anything that loads remotely", async () => {
  vi.mocked(api.supportChat).mockResolvedValue({ messages: [{ q: "help?", a: `Run **duckterm doctor**.\n\n${LEAKY}`, at: 1 }] } as never);
  const { container } = render(<SupportChat />);
  expect((await screen.findByText("duckterm doctor")).tagName).toBe("STRONG");
  expect(screen.getByText("Leak check").tagName).toBe("STRONG");
  expect(remoteRefs(container)).toEqual([]);
});
