import { act } from "react";
import { create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocaleSetting } from "../i18n";
import type { CloudConfig } from "../types";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const cfg = { value: {} as CloudConfig };
vi.mock("./StarNudge", () => ({ useCloudConfig: () => cfg.value }));
vi.mock("../api", () => ({
  api: { cloudCode: vi.fn(), cloudVerify: vi.fn(), cloudLogin: vi.fn(), cloudUseAsModel: vi.fn() },
}));
vi.mock("./FirstSignInSteps", () => ({ markFirstSignIn: vi.fn() }));

import { SignIn } from "./SignIn";

const wechat = { id: "wechat", name: "微信", authorize_url: "http://cloud.test/v1/auth/oauth/wechat/start" };
const mounted: ReactTestRenderer[] = [];

function render(overrides: Partial<CloudConfig> = {}) {
  cfg.value = overrides;
  let r!: ReactTestRenderer;
  act(() => {
    r = create(<SignIn onSignedIn={() => undefined} />);
  });
  mounted.push(r);
  return r;
}

function textOf(node: { children: unknown[] }): string {
  return node.children.map((c) => (typeof c === "string" ? c : "")).join("");
}

function hasText(r: ReactTestRenderer, text: string): boolean {
  return r.root.findAll((n) => textOf(n) === text).length > 0;
}

beforeAll(() => setLocaleSetting("en"));
beforeEach(() => {
  cfg.value = {};
});
afterEach(() => {
  act(() => mounted.splice(0).forEach((r) => r.unmount()));
  vi.unstubAllGlobals();
});

describe("SignIn login methods", () => {
  it("asks only for a phone number when only phone codes are on", () => {
    const r = render({ login_methods: { password: false, phone_code: true, email_code: false }, providers: [] });
    expect(hasText(r, "Mainland China phone number")).toBe(true);
    expect(r.root.findByProps({ placeholder: "138 0000 0000" })).toBeDefined();
    expect(hasText(r, "Only phone codes are sent on this relay.")).toBe(true);
    expect(hasText(r, "With a password")).toBe(false);
    expect(r.root.findAllByProps({ type: "password" })).toHaveLength(0);
  });

  it("asks only for an e-mail address when only e-mail codes are on", () => {
    const r = render({ login_methods: { password: false, phone_code: false, email_code: true }, providers: [] });
    expect(hasText(r, "E-mail")).toBe(true);
    expect(r.root.findByProps({ placeholder: "you@example.com" })).toBeDefined();
    expect(hasText(r, "Only e-mail codes are sent on this relay.")).toBe(true);
    expect(hasText(r, "With a password")).toBe(false);
  });

  it("shows no password mode when the password is off", () => {
    const r = render({ login_methods: { password: false, phone_code: true, email_code: true }, providers: [] });
    expect(hasText(r, "With a password")).toBe(false);
    expect(r.root.findAllByProps({ type: "password" })).toHaveLength(0);
    expect(hasText(r, "With a code")).toBe(false);
  });

  it("shows only the provider button when the base methods are off, without the no-method warning", () => {
    const r = render({ login_methods: { password: false, phone_code: false, email_code: false }, providers: [wechat] });
    expect(r.root.findAllByType("form")).toHaveLength(0);
    expect(hasText(r, "Sign in with WeChat")).toBe(true);
    expect(hasText(r, "No sign-in method is enabled on this relay.")).toBe(false);
    expect(r.root.findAllByProps({ role: "alert" })).toHaveLength(0);
  });

  it("shows the amber warning only when both the base methods and providers are off", () => {
    const r = render({ login_methods: { password: false, phone_code: false, email_code: false }, providers: [] });
    expect(r.root.findAllByType("form")).toHaveLength(0);
    expect(r.root.findAllByType("a")).toHaveLength(0);
    expect(hasText(r, "No sign-in method is enabled on this relay.")).toBe(true);
  });

  it("shows only the OAuth error and the provider button when a provider is available", () => {
    vi.stubGlobal("window", {
      location: { href: "https://relay.test:8088/?login_error=oauth_failed", search: "?login_error=oauth_failed" },
      history: { replaceState: vi.fn() },
    });
    const r = render({ login_methods: { password: false, phone_code: false, email_code: false }, providers: [wechat] });
    expect(hasText(r, "WeChat sign-in did not finish. Try again.")).toBe(true);
    expect(hasText(r, "No sign-in method is enabled on this relay.")).toBe(false);
    expect(hasText(r, "Sign in with WeChat")).toBe(true);
  });

  it("carries a typed invite code on the provider link", () => {
    const r = render({
      login_methods: { password: true, phone_code: true, email_code: true },
      providers: [wechat],
    });
    const inviteToggle = r.root.findAllByType("button").find((b) => textOf(b) === "Have an invite code?");
    expect(inviteToggle).toBeDefined();
    act(() => {
      inviteToggle!.props.onClick();
    });
    const inviteInput = r.root.findByProps({ placeholder: "ABCD2345" });
    act(() => {
      inviteInput.props.onChange({ target: { value: "abcd-2345" } });
    });
    const href = r.root.findByType("a").props.href as string;
    const url = new URL(href);
    expect(url.origin).toBe("http://cloud.test");
    expect(url.pathname).toBe("/v1/auth/oauth/wechat/start");
    expect(url.searchParams.get("invite")).toBe("ABCD2345");
  });
});
