import { afterEach, expect, it, vi } from "vitest";
import { routedFetch } from "./hostTransport";
import { api } from "./api";

vi.mock("./hostTransport", () => ({ routedFetch: vi.fn(), sessionFetch: vi.fn(), splitSessionRef: vi.fn(), setRemoteGroup: vi.fn(), changeRemoteFolders: vi.fn() }));
afterEach(() => vi.resetAllMocks());

it("surfaces backend model discovery guidance and can retry successfully", async () => {
  vi.mocked(routedFetch).mockResolvedValueOnce(new Response(JSON.stringify({ error: "Check CLI sign-in and retry." }), { status: 503, statusText: "Service Unavailable" }));
  await expect(api.models("session-a")).rejects.toThrow("Check CLI sign-in and retry.");
  const result = { models: [{ id: "gpt-6-astra", label: "GPT-6-Astra" }] };
  vi.mocked(routedFetch).mockResolvedValueOnce(new Response(JSON.stringify(result)));
  await expect(api.models("session-a")).resolves.toEqual(result);
});

it.each(["<html>upstream unavailable</html>", "null", "{}", '{"error":12}', '{"error":"  "}'])("retains HTTP status when no usable error is returned: %s", async body => {
  vi.mocked(routedFetch).mockResolvedValue(new Response(body, { status: 503, statusText: "Service Unavailable" }));
  await expect(api.models("session-a")).rejects.toThrow("503 Service Unavailable");
});

const exchange = (q: string, at: number) => ({ q, a: "The 0.4.226 release is in progress.", at });

it("a fleet question the web view drops waits for the answer the server saves", async () => {
  vi.useFakeTimers({ now: 1_000 });
  const fetch = vi.mocked(routedFetch)
    .mockRejectedValueOnce(new TypeError("Load failed"))
    .mockResolvedValueOnce(new Response(JSON.stringify({ messages: [exchange("What is ongoing?", 500)] })))
    .mockResolvedValueOnce(new Response(JSON.stringify({ messages: [exchange("What is ongoing?", 500), exchange("What is ongoing?", 70_000)] })));
  try {
    const answer = api.fleetAsk("What is ongoing?");
    await vi.advanceTimersByTimeAsync(10_000);
    await expect(answer).resolves.toEqual({ answer: "The 0.4.226 release is in progress.", exchange: exchange("What is ongoing?", 70_000), sessions: [] });
    expect(fetch.mock.calls.map(c => c[0])).toEqual(["/fleet/ask", "/oracle/chat", "/oracle/chat"]);
  } finally {
    vi.useRealTimers();
  }
});

it("a dropped fleet question with no saved answer fails after the wait", async () => {
  vi.useFakeTimers({ now: 1_000 });
  vi.mocked(routedFetch).mockImplementation(async path => {
    if (path === "/fleet/ask") throw new TypeError("Load failed");
    return new Response(JSON.stringify({ messages: [] }));
  });
  try {
    const answer = api.fleetAsk("What is ongoing?");
    const failed = expect(answer).rejects.toThrow("Load failed");
    await vi.advanceTimersByTimeAsync(240_000);
    await failed;
  } finally {
    vi.useRealTimers();
  }
});

it("a fleet question the server refuses fails at once", async () => {
  vi.mocked(routedFetch).mockResolvedValue(new Response(JSON.stringify({ error: "question required" }), { status: 400 }));
  await expect(api.fleetAsk(" ")).rejects.toThrow("question required");
  expect(routedFetch).toHaveBeenCalledTimes(1);
});
