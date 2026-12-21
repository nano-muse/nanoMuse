import type { ReactNode } from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LangContext } from "../lib/i18n";
import type { LoginMethodsView } from "../lib/types";
import { LoginMethodsPage } from "./LoginMethods";

const replies = vi.hoisted(() => new Map<string, unknown>());
const api = vi.hoisted(() => ({ put: vi.fn(), post: vi.fn() }));
vi.mock("../lib/hooks", () => ({
  useData: (url: string) => ({ data: replies.get(url), reload: () => {} }),
  invalidate: () => {},
}));
vi.mock("./common", () => ({
  Loaded: ({ q, children }: { q: { data: unknown }; children: (data: unknown) => ReactNode }) => (q.data === undefined ? null : children(q.data)),
}));
vi.mock("../lib/admin", () => ({ useAdmin: () => ({ can: () => true }) }));
vi.mock("../lib/api", () => ({ put: api.put, post: api.post }));

const view = (): LoginMethodsView => ({
  methods: {
    values: { login_password: true, login_phone_code: true, login_email_code: false },
    env: { login_password: true, login_phone_code: true, login_email_code: false },
    overridden: { login_password: false, login_phone_code: false, login_email_code: false },
  },
  providers: [
    {
      id: "wechat",
      name: "微信",
      name_en: "WeChat",
      enabled: true,
      configured: true,
      callback_url: "https://cloud.example.com/v1/auth/oauth/wechat/callback",
      updated_at: 1_800_000_000,
      updated_by: "ops",
      fields: {
        app_id: "wx123",
        external_base_url: "https://cloud.example.com",
        return_origins: ["http://relay.test:8088"],
        secret_set: true,
      },
    },
  ],
});

let screen: ReactTestRenderer | undefined;
const page = () => (
  <LangContext.Provider value={{ lang: "en", setLang: () => {} }}>
    <LoginMethodsPage />
  </LangContext.Provider>
);
const textOf = (node: ReactTestInstance): string =>
  node.children.map((c) => (typeof c === "string" ? c : textOf(c as ReactTestInstance))).join(" ");
const rowFor = (label: string) =>
  screen!.root.findAll((n) => n.type === "label" && n.findAll((c) => c.props.role === "switch").length === 1 && textOf(n).includes(label))[0];
const switchFor = (label: string) => rowFor(label)?.find((n) => n.props.role === "switch");
const button = (label: string) => screen!.root.findAllByType("button").find((n) => n.props.children === label);
const inputWithValue = (value: string) => screen!.root.findAllByType("input").find((n) => n.props.value === value);

beforeEach(() => {
  replies.clear();
  api.put.mockReset().mockResolvedValue({});
  api.post.mockReset().mockResolvedValue({ ok: true, authorize_url: "", callback_url: "" });
});
afterEach(() => {
  if (screen) act(() => screen!.unmount());
  screen = undefined;
});

describe("LoginMethodsPage", () => {
  it("renders the three base method toggles and keeps the secret empty with a set placeholder", async () => {
    replies.set("/v1/admin/login-methods", view());
    await act(async () => { screen = create(page()); });
    expect(switchFor("Password sign-in")).toBeDefined();
    expect(switchFor("Phone number code")).toBeDefined();
    expect(switchFor("E-mail code")).toBeDefined();
    const secret = screen!.root.findAllByType("input").find((n) => n.props.type === "password");
    expect(secret).toBeDefined();
    expect(secret!.props.value).toBe("");
    expect(secret!.props.placeholder).toContain("Set");
  });

  it("saves the provider with the edited AppID and omits an empty AppSecret", async () => {
    replies.set("/v1/admin/login-methods", view());
    await act(async () => { screen = create(page()); });
    act(() => { inputWithValue("wx123")!.props.onChange({ target: { value: "wx999" } }); });
    await act(async () => { button("Save")!.props.onClick(); });
    expect(api.put).toHaveBeenCalledWith("/v1/admin/login-providers/wechat", {
      enabled: true,
      fields: {
        app_id: "wx999",
        external_base_url: "https://cloud.example.com",
        return_origins: ["http://relay.test:8088"],
      },
    });
    expect("app_secret" in (api.put.mock.calls[0][1] as { fields: Record<string, unknown> }).fields).toBe(false);
  });

  it("sends a method override when password sign-in is toggled off", async () => {
    replies.set("/v1/admin/login-methods", view());
    await act(async () => { screen = create(page()); });
    await act(async () => { switchFor("Password sign-in")!.props.onClick(); });
    expect(api.put).toHaveBeenCalledWith("/v1/admin/login-methods", { methods: { login_password: false } });
  });

  it("previews the authorize link and shows it read only", async () => {
    const url = "https://open.weixin.qq.com/connect/qrconnect?appid=wx123&state=preview-state";
    api.post.mockResolvedValueOnce({ ok: true, authorize_url: url, callback_url: "https://cloud.example.com/v1/auth/oauth/wechat/callback" });
    replies.set("/v1/admin/login-methods", view());
    await act(async () => { screen = create(page()); });
    await act(async () => { button("Preview authorize link")!.props.onClick(); });
    expect(api.post).toHaveBeenCalledWith("/v1/admin/login-providers/wechat/test", {});
    const shown = inputWithValue(url);
    expect(shown).toBeDefined();
    expect(shown!.props.readOnly).toBe(true);
  });
});
