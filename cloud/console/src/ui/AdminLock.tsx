/** Admin sign-in: supports named admin username+password accounts, initial Super Admin
 *  bootstrap (using CLOUD_ADMIN_TOKEN), and legacy CLOUD_ADMIN_TOKEN entry. Keeps
 *  candidate inputs and previous tokens intact on transient service outages. */

import { useEffect, useRef, useState } from "react";
import { ApiError, get, post, token } from "../lib/api";
import { LANG_KEY, initialLang, tableOf } from "../lib/i18n";
import type { Lang } from "../lib/locales";
import type { AdminAuthStatus, AdminPrincipalView } from "../lib/types";
import { Btn, Seg } from "./primitives";

export type LockMode = "account" | "bootstrap" | "token";

export function AdminLock({
  onEnter,
  expired,
  initialMode,
}: {
  onEnter: (admin?: AdminPrincipalView) => void;
  expired: boolean;
  initialMode?: LockMode;
}) {
  const [lang, setLang] = useState<Lang>(initialLang);
  const T = tableOf(lang);
  const [mode, setMode] = useState<LockMode>(initialMode ?? "account");
  const [status, setStatus] = useState<AdminAuthStatus | null>(null);
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [masterToken, setMasterToken] = useState("");
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (initialMode) return;
    let alive = true;
    fetch("/v1/admin/auth/status", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((data: AdminAuthStatus | null) => {
        if (!alive || !data) return;
        setStatus(data);
        setMode(data.has_admins ? "account" : "bootstrap");
      })
      .catch(() => {
        // Older relay or offline: keep default mode selectable.
      });
    return () => {
      alive = false;
    };
  }, [initialMode]);

  const mapError = (error: unknown): string => {
    if (error instanceof ApiError) {
      if (error.status === 401) return T.lock.bad;
      if (error.status === 429 || error.code === "admin_locked") return T.lock.locked;
      if (error.code === "admin_disabled") return T.lock.disabled;
      if (error.status >= 400 && error.status < 500 && error.message) return error.message;
      return T.lock.unavailable;
    }
    return T.lock.unavailable;
  };

  const submitToken = async () => {
    const candidate = masterToken.trim();
    if (!candidate || inFlight.current || !mounted.current) return;
    inFlight.current = true;
    setBusy(true);
    setFailure(null);
    try {
      await get("/v1/admin/health", candidate);
      if (!mounted.current) return;
      token.set(candidate);
      setFailure(null);
      onEnter();
    } catch (error) {
      if (mounted.current) setFailure(error instanceof ApiError && error.status === 401 ? T.lock.bad : T.lock.unavailable);
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  const submitAccount = async () => {
    const u = username.trim();
    if (!u || !password || inFlight.current || !mounted.current) return;
    inFlight.current = true;
    setBusy(true);
    setFailure(null);
    try {
      const res = await post<{ token: string; admin: AdminPrincipalView }>("/v1/admin/auth/login", {
        username: u,
        password,
      });
      if (!mounted.current) return;
      token.set(res.token);
      setFailure(null);
      onEnter(res.admin);
    } catch (error) {
      if (mounted.current) setFailure(mapError(error));
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  const submitBootstrap = async () => {
    const u = username.trim();
    const mt = masterToken.trim();
    if (!u || !password || !mt || inFlight.current || !mounted.current) return;
    inFlight.current = true;
    setBusy(true);
    setFailure(null);
    try {
      const res = await post<{ token: string; admin: AdminPrincipalView }>("/v1/admin/auth/bootstrap", {
        master_token: mt,
        username: u,
        display_name: displayName.trim(),
        password,
      });
      if (!mounted.current) return;
      token.set(res.token);
      setFailure(null);
      onEnter(res.admin);
    } catch (error) {
      if (mounted.current) setFailure(mapError(error));
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  const submit = () => {
    if (mode === "token") void submitToken();
    else if (mode === "bootstrap") void submitBootstrap();
    else void submitAccount();
  };

  const tabs: { id: LockMode; label: string }[] = [];
  if (status === null || status.has_admins) tabs.push({ id: "account", label: T.lock.tabAccount });
  if (status && !status.has_admins) tabs.push({ id: "bootstrap", label: T.lock.tabBootstrap });
  tabs.push({ id: "token", label: T.lock.tabToken });
  const minPw = status?.min_password_length ?? 10;

  return (
    <div className="flex min-h-full items-center justify-center p-6">
      <div className="panel w-full max-w-sm p-6">
        <div className="mb-2 flex items-center gap-2">
          <img src="/app/icon.svg" alt="" className="h-7 w-7 rounded-lg" />
          <div className="text-[16px] font-semibold">{T.app}</div>
          <button
            type="button"
            className="ml-auto text-[12px] text-ink-3 hover:text-ink"
            onClick={() => {
              const l = lang === "zh" ? "en" : "zh";
              setLang(l);
              localStorage.setItem(LANG_KEY, l);
            }}
          >
            {T.top.lang}
          </button>
        </div>

        <div className="text-[14px] font-medium">{T.lock.title}</div>
        <p className="sub mt-1 mb-3">{mode === "bootstrap" ? T.lock.bootstrapHint : T.lock.hint}</p>

        {!initialMode && tabs.length > 1 && (
          <div className="mb-4">
            <Seg
              options={tabs}
              value={mode}
              onChange={(m) => {
                setMode(m);
                setFailure(null);
              }}
            />
          </div>
        )}

        {mode === "token" && (
          <input
            type="password"
            className="inp w-full"
            placeholder={T.lock.placeholder}
            value={masterToken}
            autoFocus
            onChange={(e) => setMasterToken(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && submit()}
          />
        )}

        {mode === "account" && (
          <div className="flex flex-col gap-2.5">
            <input
              type="text"
              className="inp w-full"
              placeholder={T.lock.username}
              autoComplete="username"
              value={username}
              autoFocus
              onChange={(e) => setUsername(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
            />
            <input
              type="password"
              className="inp w-full"
              placeholder={T.lock.password}
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
            />
          </div>
        )}

        {mode === "bootstrap" && (
          <div className="flex flex-col gap-2.5">
            <input
              type="password"
              className="inp w-full"
              placeholder={T.lock.masterToken}
              value={masterToken}
              autoFocus
              onChange={(e) => setMasterToken(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
            />
            <input
              type="text"
              className="inp w-full"
              placeholder={T.lock.username}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
            />
            <input
              type="text"
              className="inp w-full"
              placeholder={T.lock.displayName}
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
            />
            <input
              type="password"
              className="inp w-full"
              placeholder={`${T.lock.password} (${T.lock.passwordHint(minPw)})`}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
            />
          </div>
        )}

        {(failure || expired) && (
          <div role="alert" className="mt-2 text-[12.5px] text-bad">
            {failure ?? T.lock.expired}
          </div>
        )}

        <Btn variant="primary" className="mt-4 w-full justify-center" onClick={submit} disabled={busy}>
          {mode === "token" ? T.lock.enter : mode === "bootstrap" ? T.lock.bootstrapAction : T.lock.signIn}
        </Btn>
      </div>
    </div>
  );
}
