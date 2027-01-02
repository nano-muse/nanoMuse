import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../api";
import { setLocaleSetting } from "../i18n";
import type { SharedEntry, SharedGoal, SharedViews } from "../types";
import { OtherFeed, OtherGoals } from "./SharedViews";
import { useSharedViews } from "./useSharedViews";

const store = vi.hoisted(() => ({
  state: { hub: { account: { signed_in: true, account_id: "first" } }, sharedVersion: 0, connected: true },
  toast: vi.fn(),
}));
vi.mock("../store", () => ({ useStore: () => store }));

const own = { id: "same-local-id", device: "server", device_name: "Study", seq: 9, title: "Reading" };
const post: SharedEntry = { ...own, kind: "background", text: "[result](somewhere)", quiet: true, created_at: 1800000000 };
const goal: SharedGoal = {
  ...own, status: "active", steps: [{ title: "Old step", status: "pending" }], decision: "",
  proposal: { id: "proposal-a", reason: "Earlier deadline", steps: ["New step"] },
};
const view: SharedViews = { account_id: "first", revision: "scope", sharing: false, feed: true, entries: [post], goals: [goal] };
let tree: ReactTestRenderer;
const refresh = vi.fn();
const content = () => JSON.stringify(tree.toJSON());
beforeEach(() => {
  setLocaleSetting("en");
  store.state.hub.account.account_id = "first";
});
afterEach(() => {
  act(() => tree?.unmount());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("groups by device and date, keeps text inert and labels the exact deletion", async () => {
  const remote = { ...view, entries: [post, { ...post, device: "laptop", device_name: "Office" },
    { ...post, id: "yesterday", created_at: post.created_at - 86400 }] };
  const remove = vi.spyOn(api, "deleteSharedEntry").mockResolvedValue(view);
  vi.stubGlobal("window", { confirm: vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true) });
  act(() => { tree = create(createElement(OtherFeed, { view: remote, refresh })); });
  expect(tree.root.findAllByType("h2")).toHaveLength(3);
  expect(content()).toContain("From Study");
  expect(content()).toContain("From Office");
  expect(content()).toContain(post.text);
  expect(tree.root.findAllByType("a")).toHaveLength(0);
  const btn = tree.root.findAllByType("button")[1];
  expect(btn.props["aria-label"]).toContain("Reading");
  await act(async () => btn.props.onClick());
  expect(remove).not.toHaveBeenCalled();
  await act(async () => btn.props.onClick());
  expect(remove).toHaveBeenCalledWith("scope", "laptop", "same-local-id");
});

it.each(["accept", "reject"] as const)("sends one %s for only the displayed version and waits for the owner", async (choice) => {
  const decide = vi.spyOn(api, "reviewSharedProposal").mockResolvedValue({ queued: true });
  act(() => { tree = create(createElement(OtherGoals, { view, refresh })); });
  expect(content()).toContain("Old step");
  expect(content()).toContain("New step");
  const button = tree.root.findAllByType("button")[choice === "accept" ? 1 : 0];
  await act(async () => button.props.onClick());
  expect(decide).toHaveBeenCalledWith("scope", "server", goal.id, 9, "proposal-a", choice);
  expect(tree.root.findAllByType("button")).toHaveLength(0);
  expect(tree.root.findByProps({ role: "status" }).children.join("")).toContain("Study");
  const next = { ...view, goals: [{ ...goal, seq: 10, proposal: { ...goal.proposal!, id: "proposal-b" } }] };
  act(() => tree.update(createElement(OtherGoals, { view: next, refresh })));
  expect(tree.root.findAllByType("button")).toHaveLength(2);
  expect(decide).toHaveBeenCalledTimes(1);
});

function Feed() {
  const { view, refresh } = useSharedViews();
  return view ? createElement(OtherFeed, { view, refresh }) : null;
}

it("discards the old account immediately and ignores a late or mismatched snapshot", async () => {
  let finish!: (v: SharedViews) => void;
  const old = new Promise<SharedViews>((resolve) => { finish = resolve; });
  vi.spyOn(api, "sharedViews").mockResolvedValueOnce(view).mockReturnValueOnce(old).mockResolvedValue(view);
  await act(async () => { tree = create(createElement(Feed)); });
  expect(content()).toContain(post.text);
  store.state.sharedVersion++;
  await act(async () => tree.update(createElement(Feed)));
  store.state.hub.account.account_id = "second";
  await act(async () => tree.update(createElement(Feed)));
  expect(tree.toJSON()).toBeNull();
  await act(async () => finish(view));
  expect(tree.toJSON()).toBeNull();
});
