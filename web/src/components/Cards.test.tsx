import { act } from "react";
import { create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, describe, expect, it } from "vitest";
import { setLocaleSetting } from "../i18n";
import type { ApprovalEvent } from "../types";
import { ApprovalCard } from "./Cards";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const event: ApprovalEvent = {
  id: "ap1",
  ts: "2026-12-21T00:00:00Z",
  thread: "main",
  type: "approval",
  tool: "web_fetch",
  summary: "web_fetch: https://example.com/article",
  risk: "moderate",
  reasons: [],
  warnings: [],
  egress_target: "example.com",
  egress_also: ["api.deepseek.com"],
  target: "example.com",
  args: { url: "https://example.com/article" },
  status: "pending",
};
let render: ReactTestRenderer | undefined;

function shown(): string {
  return JSON.stringify(render?.toJSON() ?? null);
}

afterEach(() => {
  act(() => render?.unmount());
  render = undefined;
  setLocaleSetting("en");
});

describe("ApprovalCard destinations", () => {
  it("shows the page host and the provider that also receives the request", async () => {
    await act(async () => {
      render = create(<ApprovalCard event={event} onDecide={() => {}} />);
    });
    expect(shown()).toContain("at example.com");
    expect(shown()).toContain("also at api.deepseek.com");
  });

  it("translates both destinations", async () => {
    setLocaleSetting("zh-CN");
    await act(async () => {
      render = create(<ApprovalCard event={event} onDecide={() => {}} />);
    });
    expect(shown()).toContain("站点：example.com");
    expect(shown()).toContain("也会发往：api.deepseek.com");
  });
});
