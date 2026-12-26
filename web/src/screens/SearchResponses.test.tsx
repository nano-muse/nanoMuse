import type { ReactNode } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import { setLocaleSetting } from "../i18n";
import type { CodingAgent, CodingSession, ConnectionsData, Contact } from "../types";
import { NewChatSheet } from "./CodingScreen";
import { ContactsCard, MCPCard, SearchCard } from "./ConnectionsScreen";

vi.mock("../store", () => ({ useStore: () => ({ toast: () => {} }) }));
vi.mock("../components/Sheet", () => ({ Sheet: ({ children }: { children: ReactNode }) => <div>{children}</div> }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
let screen: ReactTestRenderer | undefined;
const text = () => JSON.stringify(screen!.toJSON());
const contact = (name: string): Contact => ({
  id: name, name, first: "", last: "", nickname: "", emails: [], phones: [], org: "", title: "",
  birthday: "", addresses: [], urls: [], note: "", source: "",
});
const contacts = { contacts: { enabled: true, configured: true, count: 0, own: 0, sources: [] } } as unknown as ConnectionsData;
const agents: CodingAgent[] = ["cursor", "codex"].map((id) => ({
  id, name: id, installed: true, cli: null, version: "", sessions_root: "", running: 0,
}));
const sessions = (workspace: string) => ({ sessions: [{ workspace } as CodingSession] });
const sheet = (device = "first-device") => <NewChatSheet agent="cursor" agents={agents} device={device} onClose={() => {}} onStarted={() => {}} />;

beforeEach(() => {
  setLocaleSetting("en");
  vi.useFakeTimers();
});
afterEach(() => {
  if (screen) act(() => screen!.unmount());
  screen = undefined;
  vi.restoreAllMocks();
  vi.useRealTimers();
});

async function query(value: string) {
  act(() => { screen!.root.findByProps({ "aria-label": "Find someone, as the agent would" }).props.onChange({ target: { value } }); });
  await act(async () => { await vi.advanceTimersByTimeAsync(250); });
}

describe("contact search responses", () => {
  for (const outcome of ["success", "error"] as const) {
    it(`ignores an earlier query's late ${outcome}`, async () => {
      const old = deferred<Awaited<ReturnType<typeof api.contacts>>>();
      vi.spyOn(api, "contacts").mockReturnValueOnce(old.promise).mockResolvedValueOnce({ count: 1, people: [contact("current-result")] });
      await act(async () => { screen = create(<ContactsCard data={contacts} onChange={() => {}} compact />); });
      await query("old");
      await query("current");
      await act(async () => {
        if (outcome === "success") old.resolve({ count: 1, people: [contact("obsolete-result")] });
        else old.reject(new Error("obsolete error"));
      });
      expect(text()).toContain("current-result");
      expect(text()).not.toContain("obsolete-result");
    });
  }

  it("clears visible hits when the query changes and drops a response after clearing", async () => {
    const late = deferred<Awaited<ReturnType<typeof api.contacts>>>();
    vi.spyOn(api, "contacts").mockResolvedValueOnce({ count: 1, people: [contact("previous-result")] }).mockReturnValueOnce(late.promise);
    await act(async () => { screen = create(<ContactsCard data={contacts} onChange={() => {}} compact />); });
    await query("first");
    expect(text()).toContain("previous-result");
    await query("second");
    expect(text()).not.toContain("previous-result");
    await query("");
    await act(async () => { late.resolve({ count: 1, people: [contact("late-result")] }); });
    expect(text()).not.toContain("late-result");
  });
});

describe("web search credentials", () => {
  it("clears an unsaved key when a different provider is selected or settings refresh", async () => {
    const providers = ["brave", "specstream"].map((id) => ({ id, label: id, needs_key: true, keys_url: "" }));
    const savedSearch: ConnectionsData["search"] = {
      provider: "brave", base_url: "", key_source: "vault", configured: true, from_app: true, providers,
    };
    const card = (search: ConnectionsData["search"]) => <SearchCard data={{ search } as ConnectionsData} onChange={() => {}} />;
    await act(async () => { screen = create(card(savedSearch)); });
    act(() => { screen!.root.findByType("button").props.onClick(); });
    const key = () => screen!.root.findByProps({ type: "password" });
    act(() => { key().props.onChange({ target: { value: "draft-for-brave" } }); });
    act(() => {
      screen!.root.findAllByType("button").find((button) => button.props.children === "specstream")!.props.onClick();
    });
    expect(key().props.value).toBe("");
    act(() => { key().props.onChange({ target: { value: "draft-for-specstream" } }); });
    await act(async () => { screen!.update(card({ ...savedSearch })); });
    expect(key().props.value).toBe("");
  });
});

describe("MCP request headers", () => {
  it("submits masked values only for the address where they were entered", async () => {
    const data = { mcp: [] } as unknown as ConnectionsData;
    const save = vi.spyOn(api, "addMCP").mockResolvedValue(data);
    vi.spyOn(api, "contextWatch").mockRejectedValue(new Error("not configured"));
    await act(async () => { screen = create(<MCPCard data={data} onChange={() => {}} />); });
    const click = async (label: string) => {
      const node = screen!.root.findAllByType("button").find(({ props }) =>
        props.children === label || (Array.isArray(props.children) && props.children.includes(label)),
      );
      await act(async () => { node!.props.onClick(); });
    };
    const fill = (props: Record<string, string>, value: string) => {
      act(() => { screen!.root.findByProps(props).props.onChange({ target: { value } }); });
    };
    const url = { inputMode: "url" };
    const value = { type: "password" };
    act(() => { screen!.root.findByType("button").props.onClick(); });
    await click("Add a server");
    fill({ placeholder: "filesystem" }, "board");
    fill(url, "https://first.example.org/mcp");
    await click("Add request header");
    fill({ placeholder: "Authorization" }, "X-Workspace");
    fill(value, "draft");
    fill(url, "https://second.example.org/mcp");
    expect(screen!.root.findAllByProps(value)).toHaveLength(0);
    await click("Add request header");
    fill({ placeholder: "Authorization" }, "Authorization");
    fill(value, "Bearer {{vault:WORKSPACE}}");
    await click("Connect");
    expect(save).toHaveBeenCalledWith(expect.objectContaining({
      url: "https://second.example.org/mcp",
      headers: { Authorization: "Bearer {{vault:WORKSPACE}}" },
    }));
    expect(screen!.root.findAllByProps(value)).toHaveLength(0);
  });
});

describe("recent coding workspaces", () => {
  for (const outcome of ["success", "error"] as const) {
    it(`ignores an earlier device's late ${outcome}`, async () => {
      const old = deferred<Awaited<ReturnType<typeof api.codingSessions>>>();
      vi.spyOn(api, "codingSessions").mockReturnValueOnce(old.promise).mockResolvedValueOnce(sessions("/projects/current-workspace"));
      await act(async () => { screen = create(sheet()); });
      await act(async () => { screen!.update(sheet("second-device")); });
      await act(async () => {
        if (outcome === "success") old.resolve(sessions("/projects/obsolete-workspace"));
        else old.reject(new Error("obsolete device error"));
      });
      expect(text()).toContain("current-workspace");
      expect(text()).not.toContain("obsolete-workspace");
    });
  }

  it("clears recent workspaces when the agent changes", async () => {
    const next = deferred<Awaited<ReturnType<typeof api.codingSessions>>>();
    vi.spyOn(api, "codingSessions").mockResolvedValueOnce(sessions("/projects/previous-workspace")).mockReturnValueOnce(next.promise);
    await act(async () => { screen = create(sheet()); });
    expect(text()).toContain("previous-workspace");
    const button = screen!.root.findAllByType("button").find((node) => Array.isArray(node.props.children) && node.props.children.includes("Codex"));
    act(() => { button!.props.onClick(); });
    expect(text()).not.toContain("previous-workspace");
    expect(api.codingSessions).toHaveBeenLastCalledWith({ agent: "codex", device: "first-device", limit: 30 });
    await act(async () => { next.resolve(sessions("/projects/new-workspace")); });
    expect(text()).toContain("new-workspace");
  });
});
