import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { expect, it, vi } from "vitest";
import { api } from "../api";
import { LibraryScreen } from "./LibraryScreen";

const openFile = vi.hoisted(() => vi.fn());
vi.mock("../store", () => ({ useStore: () => ({ state: { events: {} }, openFile }) }));
vi.mock("../components/TabHeader", () => ({ TabHeader: () => null }));

it("shows the space name and reopens its original path even outside the recent files", async () => {
  const page = { name: "目录", path: "spaces/目录/index.html", size: 18, modified: "2026-09-01T10:00:00Z" };
  vi.spyOn(api, "files").mockResolvedValue([]);
  vi.spyOn(api, "spaces").mockResolvedValue([page]);
  let screen!: ReactTestRenderer;
  await act(async () => { screen = create(<LibraryScreen />); });
  const tabs = screen.root.findAllByProps({ role: "tab" });
  await act(async () => { tabs[2].props.onClick(); });
  const row = screen.root.findByType("li");
  expect(row.findByProps({ children: page.name })).toBeDefined();
  act(() => row.findByType("button").props.onClick());
  expect(openFile).toHaveBeenCalledWith(page.path);
  await act(async () => { tabs[0].props.onClick(); });
  expect(screen.root.findAllByType("li")).toHaveLength(0);
  act(() => screen.unmount());
  vi.restoreAllMocks();
});
