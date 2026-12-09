import type { ReactNode } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Kpi } from "../ui/primitives";
import { Data } from "./Data";

const replies = vi.hoisted(() => new Map<string, unknown>());
vi.mock("../lib/hooks", () => ({ useData: (url: string) => ({ data: replies.get(url) }) }));
vi.mock("../lib/router", () => ({ useRoute: () => ({ params: new URLSearchParams(), set: () => {}, go: () => {} }) }));
vi.mock("../ui/primitives", async () => {
  const actual = await vi.importActual<typeof import("../ui/primitives")>("../ui/primitives");
  return { ...actual, Kpi: vi.fn(() => null) };
});
vi.mock("./common", () => ({ Loaded: ({ q, children }: { q: { data: unknown }; children: (data: unknown) => ReactNode }) => q.data === undefined ? null : children(q.data) }));

let screen: ReactTestRenderer | undefined;
beforeEach(() => { replies.clear(); vi.clearAllMocks(); });
afterEach(() => { if (screen) act(() => screen!.unmount()); screen = undefined; });

describe("Data sync KPIs", () => {
  it("shows Unlimited when conversation and message limits are null", async () => {
    replies.set("/v1/admin/sync", {
      accounts_enabled: 10,
      accounts_disabled: 1,
      accounts_with_data: 5,
      conversations: 20291,
      messages: 313443,
      bytes: 1024,
      limits: { messages: null, text_bytes: 16384, conversations: null },
    });
    await act(async () => { screen = create(<Data days={7} />); });
    const calls = vi.mocked(Kpi).mock.calls.map((c) => c[0]);
    expect(calls.find((p) => p.label === "对话")?.sub).toBe("不限");
    expect(calls.find((p) => p.label === "消息")?.sub).toBe("不限");
  });

  it("formats explicit numeric limits when configured", async () => {
    replies.set("/v1/admin/sync", {
      accounts_enabled: 10,
      accounts_disabled: 1,
      accounts_with_data: 5,
      conversations: 20,
      messages: 300,
      bytes: 1024,
      limits: { messages: 20000, text_bytes: 16384, conversations: 2000 },
    });
    await act(async () => { screen = create(<Data days={7} />); });
    const calls = vi.mocked(Kpi).mock.calls.map((c) => c[0]);
    expect(calls.find((p) => p.label === "对话")?.sub).toBe("上限 2,000");
    expect(calls.find((p) => p.label === "消息")?.sub).toBe("每账号上限 20000");
  });
});
