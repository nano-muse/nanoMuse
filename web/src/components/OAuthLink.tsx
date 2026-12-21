import { Loader2, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { api } from "../api";
import { useT } from "../i18n";
import { cx } from "../util";
import { markFirstSignIn } from "./FirstSignInSteps";
import { inputCls, primaryBtn, secondaryBtn } from "./Form";
import { identifierInputMode } from "./SignIn";
import { useFocusTrap } from "./useFocusTrap";

/**
 * WeChat sign-in for an account that has no phone number or e-mail yet: the sign-in waits
 * on a link token while the person binds one, with the same code step as the sign-in form.
 * A new identifier completes the account; an existing one signs in to that account.
 */
export function OAuthLink({
  linkToken,
  hint,
  onDone,
  onCancel,
}: {
  linkToken: string;
  hint?: string;
  onDone: () => void | Promise<void>;
  onCancel?: () => void;
}) {
  const t = useT();
  const panel = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const ids = useId();
  const [identifier, setIdentifier] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState<"code" | "verify" | null>(null);
  const [error, setError] = useState<string | null>(null);
  useFocusTrap(panel, true);

  useEffect(() => {
    if (!onCancel) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);

  const sendCode = async () => {
    const id = identifier.trim();
    if (!id) return;
    setBusy("code");
    setError(null);
    try {
      await api.oauthLinkCode(linkToken, id);
      setSent(true);
    } catch (e) {
      setError(t((e as Error).message));
    } finally {
      setBusy(null);
    }
  };

  const verify = async () => {
    const id = identifier.trim();
    if (!id || code.trim().length < 4) return;
    setBusy("verify");
    setError(null);
    try {
      const r = await api.oauthLinkVerify(linkToken, id, code.trim());
      if (r.created) markFirstSignIn();
      setCode("");
      setSent(false);
      await onDone();
    } catch (e) {
      setError(t((e as Error).message));
    } finally {
      setBusy(null);
    }
  };

  const submit = () => {
    if (busy) return;
    void (sent ? verify() : sendCode());
  };

  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/40 backdrop-blur-[2px] sm:items-center" role="dialog" aria-modal="true" aria-labelledby={titleId}>
      <div ref={panel} className="safe-bottom w-full max-w-[520px] rounded-t-[28px] bg-bg p-6 shadow-2xl sm:rounded-[28px]">
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 id={titleId} className="text-[20px] font-bold tracking-tight">{t("Bind a phone number or e-mail")}</h2>
            <p className="mt-1 text-[13.5px] leading-relaxed text-muted">
              {t("WeChat sign-in needs a phone number or e-mail. If that number or address already has an account, you sign in to that account.")}
            </p>
            {hint && <p className="mt-1.5 text-[12px] text-muted">{hint}</p>}
          </div>
          {onCancel && (
            <button type="button" onClick={onCancel} aria-label={t("Close")} className="-mr-2 -mt-1 rounded-full p-2 text-muted hover:bg-surface-2">
              <X size={18} />
            </button>
          )}
        </div>
        <form
          className="mt-4 space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <div>
            <label htmlFor={`${ids}-id`} className="text-[12px] text-muted">{t("Phone number or e-mail")}</label>
            <input
              id={`${ids}-id`}
              value={identifier}
              onChange={(e) => {
                setIdentifier(e.target.value);
                setSent(false);
                setCode("");
              }}
              inputMode={identifierInputMode(identifier)}
              autoComplete="username"
              autoFocus
              placeholder={t("138 0000 0000 or you@example.com")}
              className={cx(inputCls, "mt-1")}
            />
          </div>
          {sent && (
            <div>
              <label htmlFor={`${ids}-code`} className="text-[12px] text-muted">{t("The code you received")}</label>
              <input
                id={`${ids}-code`}
                value={code}
                onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 8))}
                inputMode="numeric"
                autoComplete="one-time-code"
                placeholder="123456"
                autoFocus
                className={cx(inputCls, "mt-1 tracking-[0.3em]")}
              />
            </div>
          )}
          {error && <div role="alert" className="rounded-2xl bg-rose-500/12 px-3 py-2 text-[12.5px] text-rose-700 dark:text-rose-300">{error}</div>}
          <div className="flex gap-2">
            {sent ? (
              <>
                <button type="button" disabled={busy !== null} onClick={() => void sendCode()} className={secondaryBtn}>
                  {t("Send again")}
                </button>
                <button type="submit" disabled={busy !== null || code.trim().length < 4} className={cx(primaryBtn, "flex-1 py-3")}>
                  {busy ? <Loader2 size={15} className="animate-spin" /> : null} {t("Verify")}
                </button>
              </>
            ) : (
              <button type="submit" disabled={busy !== null || !identifier.trim()} className={cx(primaryBtn, "flex-1 py-3")}>
                {busy ? <Loader2 size={15} className="animate-spin" /> : null} {t("Send code")}
              </button>
            )}
          </div>
        </form>
      </div>
    </div>
  );
}
