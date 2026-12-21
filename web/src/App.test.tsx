import { act } from "react";
import { create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocaleSetting } from "./i18n";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  oauthExchange: vi.fn(),
  onboarded: vi.fn(),
  markFirstSignIn: vi.fn(),
  toast: vi.fn(),
  refreshSettings: vi.fn(),
  refreshHub: vi.fn(),
  setTab: vi.fn(),
  openFile: vi.fn(),
  replaceState: vi.fn(),
}));

const store = {
  state: {
    authError: "boom",
    loaded: true,
    error: null,
    hub: null,
    settings: null,
    signInSkipped: false,
    lite: false,
    onboardingDismissed: false,
    threads: [],
    pendingApprovals: [],
    goals: [],
    feedSeenAt: 0,
    gone: false,
    connected: true,
    tab: "chat",
    viewer: null,
    toast: "",
    profile: null,
  },
  setTab: mocks.setTab,
  openFile: mocks.openFile,
  toast: mocks.toast,
  refreshSettings: mocks.refreshSettings,
  refreshHub: mocks.refreshHub,
};

vi.mock("./store", () => ({ useStore: () => store }));
vi.mock("./api", () => ({ api: { oauthExchange: mocks.oauthExchange, onboarded: mocks.onboarded }, setToken: vi.fn() }));
vi.mock("./components/BrandMark", () => ({ BrandMark: () => null }));
vi.mock("./components/DesktopRemoteHint", () => ({ DesktopRemoteHint: () => null }));
vi.mock("./components/ChatsDrawer", () => ({ ChatsDrawer: () => null }));
vi.mock("./components/FileViewer", () => ({ FileViewer: () => null }));
vi.mock("./components/FirstSignInSteps", () => ({
  FirstSignInSteps: () => null,
  markFirstSignIn: mocks.markFirstSignIn,
  useFirstSignIn: () => false,
}));
vi.mock("./components/OAuthLink", () => ({
  OAuthLink: (props: { linkToken: string; hint?: string }) => (
    <div data-oauth-link={props.linkToken} data-hint={props.hint ?? ""} />
  ),
}));
vi.mock("./desktop", () => ({ desktopBridge: () => undefined }));
vi.mock("./components/Sidebar", () => ({ Sidebar: () => null }));
vi.mock("./screens/ChatScreen", () => ({ ChatScreen: () => null }));
vi.mock("./screens/FeedScreen", () => ({ FeedScreen: () => null }));
vi.mock("./screens/SignInGate", () => ({ SignInGate: () => null }));
vi.mock("./gate", () => ({ signInDoorNeeded: () => true }));

import App from "./App";

const mounted: ReactTestRenderer[] = [];

beforeAll(() => setLocaleSetting("en"));
beforeEach(() => {
  mocks.oauthExchange.mockReset();
  mocks.markFirstSignIn.mockReset();
  mocks.toast.mockReset();
  mocks.refreshSettings.mockReset();
  mocks.refreshHub.mockReset();
  mocks.replaceState.mockReset();
  vi.stubGlobal("window", {
    location: { href: "https://relay.test:8088/?ticket=t1", search: "?ticket=t1", hash: "" },
    history: { replaceState: mocks.replaceState },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  vi.stubGlobal("document", { title: "" });
});
afterEach(() => {
  act(() => mounted.splice(0).forEach((r) => r.unmount()));
  vi.unstubAllGlobals();
});

describe("App OAuth ticket handling", () => {
  it("opens the binding modal for binding_required without refreshing or marking a new sign-in", async () => {
    mocks.oauthExchange.mockResolvedValueOnce({
      binding_required: true,
      link_token: "link-1",
      hint: "微信·小明",
      provider_id: "wechat",
    });
    let r!: ReactTestRenderer;
    await act(async () => {
      r = create(<App />);
    });
    mounted.push(r);
    expect(mocks.oauthExchange).toHaveBeenCalledWith("t1");
    const modal = r.root.findByProps({ "data-oauth-link": "link-1" });
    expect(modal.props["data-hint"]).toBe("微信·小明");
    expect(mocks.refreshHub).not.toHaveBeenCalled();
    expect(mocks.refreshSettings).not.toHaveBeenCalled();
    expect(mocks.markFirstSignIn).not.toHaveBeenCalled();
    expect(mocks.toast).not.toHaveBeenCalledWith("Signed in to nanoMuse Cloud.");
  });
});
