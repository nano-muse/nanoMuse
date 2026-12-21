import { act } from "react";
import { create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocaleSetting } from "../i18n";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  oauthLinkCode: vi.fn(),
  oauthLinkVerify: vi.fn(),
  markFirstSignIn: vi.fn(),
}));
vi.mock("../api", () => ({
  api: { oauthLinkCode: mocks.oauthLinkCode, oauthLinkVerify: mocks.oauthLinkVerify },
}));
vi.mock("./FirstSignInSteps", () => ({ markFirstSignIn: mocks.markFirstSignIn }));

import { OAuthLink } from "./OAuthLink";

const mounted: ReactTestRenderer[] = [];

function render(onDone: () => void = () => undefined) {
  let r!: ReactTestRenderer;
  act(() => {
    r = create(<OAuthLink linkToken="link-token" onDone={onDone} />);
  });
  mounted.push(r);
  return r;
}

async function sendCode(r: ReactTestRenderer, identifier: string) {
  act(() => {
    r.root.findByType("input").props.onChange({ target: { value: identifier } });
  });
  await act(async () => {
    r.root.findByType("form").props.onSubmit({ preventDefault: () => undefined });
  });
}

async function verifyCode(r: ReactTestRenderer, code: string) {
  act(() => {
    r.root.findByProps({ placeholder: "123456" }).props.onChange({ target: { value: code } });
  });
  await act(async () => {
    r.root.findByType("form").props.onSubmit({ preventDefault: () => undefined });
  });
}

beforeAll(() => setLocaleSetting("en"));
beforeEach(() => {
  mocks.oauthLinkCode.mockReset();
  mocks.oauthLinkVerify.mockReset();
  mocks.markFirstSignIn.mockReset();
});
afterEach(() => {
  act(() => mounted.splice(0).forEach((r) => r.unmount()));
});

describe("OAuthLink", () => {
  it("has a placeholder that fits a phone number as well as an e-mail address", () => {
    const r = render();
    expect(r.root.findByType("input").props.placeholder).toBe("138 0000 0000 or you@example.com");
  });

  it("marks a first sign-in when binding created the account", async () => {
    const onDone = vi.fn();
    mocks.oauthLinkCode.mockResolvedValueOnce(undefined);
    mocks.oauthLinkVerify.mockResolvedValueOnce({ created: true });
    const r = render(onDone);
    await sendCode(r, "13800138000");
    expect(mocks.oauthLinkCode).toHaveBeenCalledWith("link-token", "13800138000");
    await verifyCode(r, "123456");
    expect(mocks.oauthLinkVerify).toHaveBeenCalledWith("link-token", "13800138000", "123456");
    expect(mocks.markFirstSignIn).toHaveBeenCalledTimes(1);
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("does not mark a first sign-in when binding merged into an existing account", async () => {
    const onDone = vi.fn();
    mocks.oauthLinkCode.mockResolvedValueOnce(undefined);
    mocks.oauthLinkVerify.mockResolvedValueOnce({ created: false });
    const r = render(onDone);
    await sendCode(r, "someone@example.com");
    await verifyCode(r, "123456");
    expect(mocks.markFirstSignIn).not.toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("ignores a submit while a request is in flight", async () => {
    let resolve!: (value: unknown) => void;
    mocks.oauthLinkCode.mockReturnValueOnce(new Promise((yes) => { resolve = yes; }));
    const r = render();
    act(() => {
      r.root.findByType("input").props.onChange({ target: { value: "13800138000" } });
    });
    act(() => {
      r.root.findByType("form").props.onSubmit({ preventDefault: () => undefined });
    });
    act(() => {
      r.root.findByType("form").props.onSubmit({ preventDefault: () => undefined });
    });
    expect(mocks.oauthLinkCode).toHaveBeenCalledTimes(1);
    await act(async () => {
      resolve(undefined);
    });
  });
});
