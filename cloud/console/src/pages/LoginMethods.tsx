/** Login methods: the three base sign-in switches and their environment defaults, plus
 *  the third-party sign-in providers (WeChat) with their encrypted AppSecret, callback
 *  URL and return origins. */

import { useEffect, useRef, useState } from "react";
import { useAdmin } from "../lib/admin";
import { post, put } from "../lib/api";
import { sameDraft } from "../lib/drafts";
import { when } from "../lib/format";
import { invalidate, useData } from "../lib/hooks";
import { useLang, useT } from "../lib/i18n";
import type { Strings } from "../lib/locales";
import type { LoginMethodsView, LoginProviderView } from "../lib/types";
import { Btn, Field, Grid, Note, Panel, Pill, Toggle, useDialog, useToast } from "../ui/primitives";
import { Loaded } from "./common";

const METHODS = [
  { key: "login_password", label: "password" },
  { key: "login_phone_code", label: "phoneCode" },
  { key: "login_email_code", label: "emailCode" },
] as const;
type MethodKey = (typeof METHODS)[number]["key"];

export function LoginMethodsPage() {
  const T = useT();
  const q = useData<LoginMethodsView>("/v1/admin/login-methods", { poll: 120_000 });
  return (
    <Loaded q={q}>
      {(v) => (
        <>
          <Panel title={T.lg.title} sub={T.lg.intro}>
            <div className="mb-1 text-[12.5px] font-medium text-ink-2">{T.lg.base}</div>
            <MethodsPanel v={v} reload={() => void q.reload()} />
          </Panel>
          <Panel title={T.lg.providers}>
            {v.providers.length === 0 ? (
              <div className="hint">{T.g.none}</div>
            ) : (
              <div className="flex flex-col gap-4">
                {v.providers.map((p) => (
                  <ProviderCard key={p.id} p={p} reload={() => void q.reload()} />
                ))}
              </div>
            )}
          </Panel>
        </>
      )}
    </Loaded>
  );
}

const errMsg = (e: unknown, T: Strings): string => {
  const code = typeof e === "object" && e !== null && "code" in e ? String((e as { code?: unknown }).code ?? "") : "";
  if (code === "no_login_method") return T.lg.noMethod;
  if (code === "provider_incomplete") return T.lg.incomplete;
  return e instanceof Error ? e.message : String(e);
};

function MethodsPanel({ v, reload }: { v: LoginMethodsView; reload: () => void }) {
  const T = useT();
  const toast = useToast();
  const can = useAdmin().can("system.write");
  const [busy, setBusy] = useState<string>("");
  const send = async (key: MethodKey, value: boolean | null) => {
    setBusy(key);
    try {
      await put("/v1/admin/login-methods", { methods: { [key]: value } });
      invalidate("/v1/admin/login-methods");
      reload();
      toast(T.lg.saved, "ok");
    } catch (e) {
      toast(errMsg(e, T), "bad");
    } finally {
      setBusy("");
    }
  };
  return (
    <>
      {METHODS.map(({ key, label }) => {
        const on = v.methods.values[key];
        const overridden = v.methods.overridden[key];
        return (
          <div key={key} className="flex flex-wrap items-end gap-2 border-b border-line py-3 last:border-0">
            <Field
              label={
                <span className="inline-flex items-center gap-2">
                  {T.lg[label]}
                  {overridden && <Pill tone="accent">{T.lg.overridden}</Pill>}
                </span>
              }
              hint={T.lg.env(v.methods.env[key])}
              className="min-w-[220px]"
            >
              <Toggle on={on} onChange={(next) => void send(key, next)} disabled={!can || !!busy} label={on ? T.g.on : T.g.off} />
            </Field>
            {overridden && (
              <Btn size="sm" onClick={() => void send(key, null)} disabled={!can || !!busy}>
                {T.lg.clear}
              </Btn>
            )}
          </div>
        );
      })}
    </>
  );
}

interface Draft {
  appId: string;
  externalBase: string;
  returnOrigins: string;
  appSecret: string;
  enabled: boolean;
}

const seedOf = (p: LoginProviderView): Omit<Draft, "appSecret"> => ({
  appId: p.fields.app_id,
  externalBase: p.fields.external_base_url,
  returnOrigins: p.fields.return_origins.join("\n"),
  enabled: p.enabled,
});

const splitLines = (s: string): string[] =>
  s
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);

function ProviderCard({ p, reload }: { p: LoginProviderView; reload: () => void }) {
  const T = useT();
  const { lang } = useLang();
  const toast = useToast();
  const dialog = useDialog();
  const can = useAdmin().can("system.write");
  const [draft, setDraft] = useState<Draft>({ ...seedOf(p), appSecret: "" });
  const seeded = useRef(seedOf(p));
  useEffect(() => {
    const incoming = seedOf(p);
    if (sameDraft(seeded.current, incoming)) return; // the poll, unchanged
    seeded.current = incoming;
    setDraft({ ...incoming, appSecret: "" });
  }, [p]);
  const [busy, setBusy] = useState("");
  const [previewUrl, setPreviewUrl] = useState("");
  const title = p.id === "wechat" ? T.lg.wechat : lang === "zh" ? p.name : p.name_en;

  const done = () => {
    invalidate("/v1/admin/login-methods");
    reload();
    toast(T.lg.saved, "ok");
  };
  const save = async () => {
    setBusy("save");
    try {
      await put(`/v1/admin/login-providers/${p.id}`, {
        enabled: draft.enabled,
        fields: {
          app_id: draft.appId.trim(),
          external_base_url: draft.externalBase.trim(),
          return_origins: splitLines(draft.returnOrigins),
          ...(draft.appSecret ? { app_secret: draft.appSecret } : {}),
        },
      });
      setDraft((d) => ({ ...d, appSecret: "" }));
      done();
    } catch (e) {
      toast(errMsg(e, T), "bad");
    } finally {
      setBusy("");
    }
  };
  const clearSecret = async () => {
    if (!(await dialog({ title: T.lg.clearSecret, danger: true }))) return;
    setBusy("clear");
    try {
      await put(`/v1/admin/login-providers/${p.id}`, { clear_secret: true });
      setDraft((d) => ({ ...d, appSecret: "" }));
      setPreviewUrl("");
      done();
    } catch (e) {
      toast(errMsg(e, T), "bad");
    } finally {
      setBusy("");
    }
  };
  const runPreview = async () => {
    if (!draft.appId.trim() || !(p.fields.secret_set || draft.appSecret.trim()) || !draft.externalBase.trim()) {
      toast(T.lg.incomplete, "bad");
      return;
    }
    setBusy("preview");
    try {
      const res = await post<{ ok: boolean; authorize_url: string; callback_url: string }>(`/v1/admin/login-providers/${p.id}/test`, {});
      setPreviewUrl(res.authorize_url);
    } catch (e) {
      toast(errMsg(e, T), "bad");
    } finally {
      setBusy("");
    }
  };
  const copy = async (text: string) => {
    try {
      await navigator.clipboard?.writeText(text);
      toast(T.lg.copied, "ok");
    } catch {
      // the browser refused the clipboard
    }
  };

  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2 border-b border-line pb-2">
        <div className="text-[14px] font-semibold">{title}</div>
        {p.configured && <Pill tone="ok">{T.g.ok}</Pill>}
        <div className="ml-auto flex flex-wrap items-center gap-3">
          <Toggle on={draft.enabled} onChange={(on) => setDraft({ ...draft, enabled: on })} disabled={!can || !!busy} label={T.lg.enabled} />
          <Btn size="sm" variant="primary" onClick={() => void save()} disabled={!can || !!busy}>
            {T.lg.save}
          </Btn>
        </div>
      </div>
      {p.id === "wechat" && <Note>{T.lg.wechatNote}</Note>}
      <Grid cols={2}>
        <Field label={T.lg.appId}>
          <input className="inp" value={draft.appId} onChange={(e) => setDraft({ ...draft, appId: e.target.value })} />
        </Field>
        <Field label={T.lg.appSecret} hint={p.fields.secret_set ? T.lg.secretSet : T.lg.secretUnset}>
          <div className="flex gap-2">
            <input
              className="inp min-w-0 flex-1"
              type="password"
              autoComplete="new-password"
              value={draft.appSecret}
              placeholder={p.fields.secret_set ? T.lg.secretSet : T.lg.secretUnset}
              onChange={(e) => setDraft({ ...draft, appSecret: e.target.value })}
            />
            {p.fields.secret_set && (
              <Btn size="sm" onClick={() => void clearSecret()} disabled={!can || !!busy}>
                {T.lg.clearSecret}
              </Btn>
            )}
          </div>
        </Field>
        <Field label={T.lg.externalBase} hint={T.lg.externalBaseHint}>
          <input className="inp" value={draft.externalBase} onChange={(e) => setDraft({ ...draft, externalBase: e.target.value })} />
        </Field>
        <Field label={T.lg.callback} hint={T.lg.callbackHint}>
          <div className="flex gap-2">
            <input className="inp min-w-0 flex-1" readOnly value={p.callback_url} />
            <Btn size="sm" onClick={() => void copy(p.callback_url)} disabled={!p.callback_url}>
              {T.lg.copy}
            </Btn>
          </div>
        </Field>
        <Field label={T.lg.returnOrigins} hint={T.lg.returnOriginsHint} className="xl:col-span-2">
          <textarea className="inp" rows={3} value={draft.returnOrigins} onChange={(e) => setDraft({ ...draft, returnOrigins: e.target.value })} />
        </Field>
      </Grid>
      <div className="flex flex-wrap items-center gap-2">
        <Btn size="sm" onClick={() => void runPreview()} disabled={!can || !!busy}>
          {T.lg.preview}
        </Btn>
        {previewUrl && (
          <div className="flex min-w-[260px] flex-1 items-center gap-2">
            <input className="inp min-w-0 flex-1" readOnly value={previewUrl} />
            <Btn size="sm" onClick={() => void copy(previewUrl)}>
              {T.lg.copy}
            </Btn>
          </div>
        )}
      </div>
      {p.updated_at > 0 && p.updated_by && <div className="hint">{T.lg.updated(p.updated_by, when(p.updated_at))}</div>}
    </section>
  );
}
