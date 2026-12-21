import { describe, expect, it } from "vitest";
import { oauthErrorMessage, oauthParams, oauthReturnUrl, oauthStartUrl, withoutOAuthParams } from "./oauth";

describe("oauth helpers", () => {
  it("builds a start URL keeping existing query and adding return and invite", () => {
    const url = oauthStartUrl({ id: "wechat", name: "微信", authorize_url: "http://cloud.test/v1/auth/oauth/wechat/start" }, "http://relay.test:8088/#account", "ABCD2345");
    const u = new URL(url);
    expect(u.searchParams.get("return")).toBe("http://relay.test:8088/#account");
    expect(u.searchParams.get("invite")).toBe("ABCD2345");
    const noInvite = new URL(oauthStartUrl({ id: "wechat", name: "WeChat", authorize_url: "http://cloud.test/v1/auth/oauth/wechat/start?x=1" }, "http://relay.test:8088/"));
    expect(noInvite.searchParams.get("x")).toBe("1");
    expect(noInvite.searchParams.get("return")).toBe("http://relay.test:8088/");
    expect(noInvite.searchParams.get("invite")).toBeNull();
  });

  it("reads ticket or error and strips them from the return URL", () => {
    expect(oauthParams("?ticket=abc&keep=1")).toEqual({ ticket: "abc", error: "" });
    expect(oauthParams("?login_error=oauth_cancelled")).toEqual({ ticket: "", error: "oauth_cancelled" });
    expect(oauthParams("")).toEqual({ ticket: "", error: "" });
    expect(oauthReturnUrl("http://relay.test:8088/?ticket=abc&keep=1#account")).toBe("http://relay.test:8088/?keep=1#account");
    expect(withoutOAuthParams("/?ticket=abc&login_error=x&a=1#feed")).toBe("/?a=1#feed");
  });

  it("strips binding_required as well and keeps the rest of the URL", () => {
    expect(withoutOAuthParams("http://relay.test:8088/?binding_required=1&invite=ABCD&tab=goals#account")).toBe("http://relay.test:8088/?invite=ABCD&tab=goals#account");
    expect(withoutOAuthParams("/?login_error=oauth_failed")).toBe("/");
  });

  it("maps login_error codes to the sentence the UI shows", () => {
    expect(oauthErrorMessage("oauth_cancelled")).toBe("Sign-in was cancelled.");
    expect(oauthErrorMessage("account_disabled")).toBe("This account is disabled.");
    expect(oauthErrorMessage("signup_closed")).toBe("New sign-ups are paused on this relay for now; existing accounts keep working. Try again later.");
    expect(oauthErrorMessage("rate_limited")).toBe("Too many requests; slow down a little.");
    expect(oauthErrorMessage("oauth_state")).toBe("This sign-in has expired; start again.");
    expect(oauthErrorMessage("oauth_link")).toBe("This sign-in has expired; start again.");
    expect(oauthErrorMessage("oauth_ticket")).toBe("This sign-in has expired; start again.");
    expect(oauthErrorMessage("oauth_failed")).toBe("WeChat sign-in did not finish. Try again.");
    expect(oauthErrorMessage("something_else")).toBe("WeChat sign-in did not finish. Try again.");
  });
});
