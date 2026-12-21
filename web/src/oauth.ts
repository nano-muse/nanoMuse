import type { CloudProvider } from "./types";

/** The outcome of spending a WeChat OAuth ticket, as the app needs it. */
export interface CloudOAuthResult {
  signedIn: boolean;
  bindingRequired?: boolean;
  linkToken?: string;
  hint?: string;
  providerId?: string;
}

const OAUTH_PARAMS = ["ticket", "login_error", "binding_required"] as const;

/**
 * The page address without OAuth's one-time params (`ticket`, `login_error`,
 * `binding_required`); every other param and the hash stay as they were. Accepts a
 * path-relative address (`/?ticket=…`) or a full one.
 */
export function withoutOAuthParams(href: string): string {
  const absolute = /^[a-z][a-z\d+.-]*:/i.test(href);
  const url = new URL(href, "http://nanomuse.invalid");
  for (const key of OAUTH_PARAMS) url.searchParams.delete(key);
  if (!absolute) return `${url.pathname}${url.search}${url.hash}`;
  return url.toString();
}

/** Where the relay sends the browser back after the provider: this page, without its old ticket or error. */
export function oauthReturnUrl(href: string): string {
  return withoutOAuthParams(href);
}

/** The relay's OAuth start address, carrying the return address and an invite code when there is one. */
export function oauthStartUrl(provider: CloudProvider, returnUrl: string, invite?: string): string {
  const url = new URL(provider.authorize_url);
  url.searchParams.set("return", returnUrl);
  const code = (invite ?? "").trim();
  if (code) url.searchParams.set("invite", code);
  return url.toString();
}

/** The ticket the provider callback brought, or the error code it brought instead. */
export function oauthParams(search: string): { ticket: string; error: string } {
  const params = new URLSearchParams(search);
  const ticket = params.get("ticket") ?? "";
  if (ticket) return { ticket, error: "" };
  return { ticket: "", error: params.get("login_error") ?? "" };
}

/** The sentence for an OAuth `login_error` code (or a runtime code) in the sign-in UI. */
export function oauthErrorMessage(code: string): string {
  switch (code) {
    case "oauth_cancelled":
      return "Sign-in was cancelled.";
    case "account_disabled":
      return "This account is disabled.";
    case "signup_closed":
      return "New sign-ups are paused on this relay for now; existing accounts keep working. Try again later.";
    case "rate_limited":
      return "Too many requests; slow down a little.";
    case "no_login_method":
      return "No sign-in method is enabled on this relay.";
    case "oauth_state":
    case "oauth_link":
    case "oauth_ticket":
      return "This sign-in has expired; start again.";
    case "oauth_failed":
    default:
      return "WeChat sign-in did not finish. Try again.";
  }
}
