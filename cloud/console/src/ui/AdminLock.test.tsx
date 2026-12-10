import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLockedHandler, token } from "../lib/api";
import { en } from "../lib/locales";
import { AdminLock } from "./AdminLock";

let screen: ReactTestRenderer | undefined;
const entered = vi.fn();
const locked = vi.fn();

function storage() {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value); },
    removeItem: (key: string) => { values.delete(key); },
  };
}

const inputs = () => screen!.root.findAllByType("input");
const signInBtn = () => screen!.root.findAllByType("button").find((node) => node.props.children === en.lock.signIn)!;
const text = () => JSON.stringify(screen!.toJSON());

const okLogin = () =>
  new Response(
    JSON.stringify({
      token: "nm_adm_live",
      admin: {
        id: "a1",
        username: "boss",
        display_name: "Boss",
        role: "super_admin",
        permissions: ["admins.manage"],
        must_change_password: false,
        via: "session",
      },
    }),
    { status: 200 },
  );

beforeEach(() => {
  vi.stubGlobal("sessionStorage", storage());
  vi.stubGlobal("localStorage", storage());
  vi.stubGlobal("navigator", { language: "en" });
  vi.stubGlobal("fetch", vi.fn());
  entered.mockReset();
  locked.mockReset();
  setLockedHandler(locked);
  act(() => { screen = create(<AdminLock expired={false} onEnter={entered} initialMode="account" />); });
  act(() => {
    inputs()[0].props.onChange({ target: { value: "  boss  " } });
    inputs()[1].props.onChange({ target: { value: "SuperPassword123!" } });
  });
});

afterEach(() => {
  if (screen) act(() => screen!.unmount());
  screen = undefined;
  setLockedHandler(() => undefined);
  vi.unstubAllGlobals();
});

describe("admin console entry", () => {
  for (const failure of ["server", "offline"] as const) {
    it(`keeps inputs and the previous token during a ${failure} failure, then retries`, async () => {
      token.set("remembered");
      if (failure === "server") vi.mocked(fetch).mockResolvedValueOnce(new Response("{}", { status: 500 }));
      else vi.mocked(fetch).mockRejectedValueOnce(new TypeError("network unavailable"));
      await act(async () => { await signInBtn().props.onClick(); });
      expect(text()).toContain(en.lock.unavailable);
      expect(text()).not.toContain(en.lock.bad);
      expect(inputs()[0].props.value).toBe("  boss  ");
      expect(inputs()[1].props.value).toBe("SuperPassword123!");
      expect(token.get()).toBe("remembered");
      expect(entered).not.toHaveBeenCalled();
      expect(locked).not.toHaveBeenCalled();

      vi.mocked(fetch).mockResolvedValueOnce(okLogin());
      await act(async () => { await signInBtn().props.onClick(); });
      expect(token.get()).toBe("nm_adm_live");
      expect(entered).toHaveBeenCalledOnce();
      expect(text()).not.toContain(en.lock.unavailable);
    });
  }

  it("calls only a real 401 bad credentials and never enters", async () => {
    vi.mocked(fetch).mockResolvedValue(new Response("{}", { status: 401 }));
    await act(async () => { await signInBtn().props.onClick(); });
    expect(text()).toContain(en.lock.bad);
    expect(text()).not.toContain(en.lock.unavailable);
    expect(inputs()[0].props.value).toBe("  boss  ");
    expect(token.get()).toBe("");
    expect(entered).not.toHaveBeenCalled();
  });

  it("does not save an unverified session or submit twice through Enter", async () => {
    let finish!: (response: Response) => void;
    vi.mocked(fetch).mockReturnValue(new Promise<Response>((resolve) => { finish = resolve; }));
    act(() => {
      void inputs()[1].props.onKeyDown({ key: "Enter" });
      void inputs()[1].props.onKeyDown({ key: "Enter" });
    });
    expect(fetch).toHaveBeenCalledOnce();
    expect(token.get()).toBe("");
    expect(signInBtn().props.disabled).toBe(true);
    await act(async () => { finish(okLogin()); });
    expect(entered).toHaveBeenCalledOnce();
    expect(token.get()).toBe("nm_adm_live");
    expect(signInBtn().props.disabled).toBe(false);
  });

  it("an unmounted login cannot replace a newer sign-in", async () => {
    let finish!: (response: Response) => void;
    vi.mocked(fetch).mockReturnValue(new Promise<Response>((resolve) => { finish = resolve; }));
    act(() => { void signInBtn().props.onClick(); });
    act(() => screen!.unmount());
    screen = undefined;
    token.set("newer-session");
    await act(async () => { finish(okLogin()); });
    expect(token.get()).toBe("newer-session");
    expect(entered).not.toHaveBeenCalled();
  });

  it("shows only admin account login with no master-token option once admins exist", async () => {
    act(() => screen!.unmount());
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ has_admins: true, master_token_enabled: false, min_password_length: 10 }), { status: 200 }),
    );
    await act(async () => { screen = create(<AdminLock expired={false} onEnter={entered} />); });
    expect(inputs()).toHaveLength(2);
    expect(text()).not.toContain("CLOUD_ADMIN_TOKEN");
    expect(text()).not.toContain("Master Token");
  });
});
