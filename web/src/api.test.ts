import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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
const chatOf = (...messages: object[]) => new Response(JSON.stringify({ messages }));
// The web view drops the request after 60 s with no reply.
const dropAt60s = () => new Promise<Response>((_, reject) => setTimeout(() => reject(new TypeError("Load failed")), 60_000));

describe("a fleet question the web view drops", () => {
  beforeEach(() => { vi.useFakeTimers({ now: 1_000 }); });
  afterEach(() => { vi.useRealTimers(); });

  it.each([undefined, "c".repeat(32)])("waits for the saved answer with progress ID %s", async progressId => {
    vi.mocked(routedFetch)
      .mockImplementationOnce(dropAt60s)
      .mockResolvedValueOnce(chatOf(exchange("What is ongoing?", 500)))
      .mockResolvedValueOnce(chatOf(exchange("What is ongoing?", 500), exchange("What is ongoing?", 70_000)));
    const answer = api.fleetAsk("What is ongoing?", undefined, undefined, undefined, progressId);
    const headers = new Headers(vi.mocked(routedFetch).mock.calls[0][1]?.headers);
    expect(headers.get("X-DuckTerm-Chat-Progress")).toBe(progressId ?? null);
    await vi.advanceTimersByTimeAsync(70_000);
    await expect(answer).resolves.toEqual({ answer: "The 0.4.226 release is in progress.", exchange: exchange("What is ongoing?", 70_000), sessions: [] });
    expect(vi.mocked(routedFetch).mock.calls.map(c => c[0])).toEqual(["/fleet/ask", "/oracle/chat", "/oracle/chat"]);
  });

  it("waits for a routed question's saved answer too", async () => {
    vi.mocked(routedFetch).mockImplementationOnce(dropAt60s).mockResolvedValueOnce(chatOf(exchange("What is ongoing?", 70_000)));
    const answer = api.fleetAsk("What is ongoing?", undefined, "k1");
    await vi.advanceTimersByTimeAsync(65_000);
    await expect(answer).resolves.toEqual({ answer: "The 0.4.226 release is in progress.", exchange: exchange("What is ongoing?", 70_000), sessions: [] });
  });

  it("fails after the wait when no answer is saved", async () => {
    vi.mocked(routedFetch).mockImplementationOnce(dropAt60s).mockImplementation(async () => chatOf());
    const failed = expect(api.fleetAsk("What is ongoing?")).rejects.toThrow("Load failed");
    await vi.advanceTimersByTimeAsync(240_000);
    await failed;
  });

  it("stops waiting when the chat is left", async () => {
    vi.mocked(routedFetch).mockImplementationOnce(dropAt60s).mockImplementation(async () => chatOf());
    const leaving = new AbortController();
    const failed = expect(api.fleetAsk("What is ongoing?", undefined, undefined, leaving.signal)).rejects.toThrow();
    await vi.advanceTimersByTimeAsync(66_000);
    const calls = vi.mocked(routedFetch).mock.calls.length;
    leaving.abort();
    await failed;
    await vi.advanceTimersByTimeAsync(60_000);
    expect(vi.mocked(routedFetch).mock.calls.length).toBe(calls);
  });

  it.each([
    ["the server is unreachable too", () => Promise.reject(new TypeError("Load failed")), "Load failed"],
    ["the chat read is refused", async () => new Response(JSON.stringify({ error: "missing or invalid token" }), { status: 401 }), "missing or invalid token"],
  ])("fails at the first poll when %s", async (_, poll, message) => {
    vi.mocked(routedFetch).mockImplementationOnce(dropAt60s).mockImplementationOnce(poll);
    const failed = expect(api.fleetAsk("What is ongoing?")).rejects.toThrow(message);
    await vi.advanceTimersByTimeAsync(65_000);
    await failed;
    expect(routedFetch).toHaveBeenCalledTimes(2);
  });
});

it.each([
  ["the server is down", () => api.fleetAsk("What is ongoing?"), () => Promise.reject(new TypeError("Load failed")), "Load failed"],
  ["the server refuses it", () => api.fleetAsk(" "), async () => new Response(JSON.stringify({ error: "question required" }), { status: 400 }), "question required"],
])("a fleet question fails without waiting when %s", async (_, ask, response, message) => {
  vi.useFakeTimers({ now: 1_000 });
  try {
    vi.mocked(routedFetch).mockImplementationOnce(response);
    const failed = expect(ask()).rejects.toThrow(message);
    await vi.advanceTimersByTimeAsync(60_000);
    await failed;
    expect(routedFetch).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
  }
});
