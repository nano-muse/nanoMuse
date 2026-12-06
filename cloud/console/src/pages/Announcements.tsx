import { useState } from "react";
import { put } from "../lib/api";
import { useData } from "../lib/hooks";
import { useT } from "../lib/i18n";
import { Btn, Field, Grid, Panel, Pill, useDialog, useToast } from "../ui/primitives";
import { Loaded } from "./common";

interface Notice {
  id: string;
  revision: number;
  enabled: boolean;
  published_at: number;
  expires_at: number | null;
  title: { en: string; zh: string };
  body: { en: string; zh: string };
  action: { url: string; label: { en: string; zh: string } } | null;
}

function localDate(seconds: number | null): string {
  if (seconds === null) return "";
  const d = new Date(seconds * 1000);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function emptyNotice(): Notice {
  return { id: "", revision: 0, enabled: false, published_at: Math.floor(Date.now() / 1000), expires_at: null, title: { en: "", zh: "" }, body: { en: "", zh: "" }, action: null };
}

export function AnnouncementsPage() {
  const T = useT();
  const q = useData<{ announcements: Notice[]; server_time: number }>("/v1/admin/announcements");
  const [editing, setEditing] = useState<Notice | null>(null);
  return <>
    <Panel title={T.an.title} sub={T.an.note} right={<><Btn onClick={() => void q.reload()}>{T.an.refresh}</Btn><Btn onClick={() => setEditing(emptyNotice())}>{T.an.new}</Btn></>}>
      <Loaded q={q}>{(data) => <div className="grid gap-3">
        {!data.announcements.length && <p className="hint">{T.an.empty}</p>}
        {data.announcements.map((item) => <div key={item.id} className="flex flex-wrap items-center justify-between gap-3 border-b border-line py-3">
          <div className="min-w-0"><div className="font-semibold break-words">{item.title.en}</div><div className="break-words">{item.title.zh}</div><div className="hint">{item.id} · {T.an.revision} {item.revision}</div></div>
          <div className="flex items-center gap-2"><Pill>{!item.enabled ? T.an.disabled : item.expires_at !== null && item.expires_at <= data.server_time ? T.an.expired : item.published_at > data.server_time ? T.an.scheduled : T.an.enabled}</Pill><Btn onClick={() => setEditing(item)}>{T.an.edit}</Btn></div>
        </div>)}
      </div>}</Loaded>
    </Panel>
    {editing && <Editor key={`${editing.id}:${editing.revision}`} notice={editing} close={() => setEditing(null)} saved={() => { setEditing(null); void q.reload(); }} />}
  </>;
}

function Editor({ notice, close, saved }: { notice: Notice; close: () => void; saved: () => void }) {
  const T = useT();
  const toast = useToast();
  const dialog = useDialog();
  const [draft, setDraft] = useState(notice);
  const [start, setStart] = useState(localDate(notice.published_at));
  const [end, setEnd] = useState(localDate(notice.expires_at));
  const [url, setUrl] = useState(notice.action?.url || "");
  const [labels, setLabels] = useState(notice.action?.label || { en: "", zh: "" });
  const [busy, setBusy] = useState(false);
  const save = async (enabled: boolean) => {
    if (busy) return;
    const published_at = Math.floor(new Date(start).getTime() / 1000);
    const expires_at = end ? Math.floor(new Date(end).getTime() / 1000) : null;
    if (!Number.isFinite(published_at) || (expires_at !== null && (!Number.isFinite(expires_at) || expires_at <= published_at))) { toast(T.an.invalidDate, "bad"); return; }
    setBusy(true);
    try {
      if (enabled && !await dialog({ title: T.an.confirm, body: T.an.confirmBody })) return;
      await put(`/v1/admin/announcements/${encodeURIComponent(draft.id)}`, { ...draft, expected_revision: notice.revision, enabled, published_at, expires_at, action: url.trim() ? { url: url.trim(), label: labels } : null });
      toast(T.se.saved, "ok");
      saved();
    } catch (e) { toast(e instanceof Error ? e.message : String(e), "bad"); }
    finally { setBusy(false); }
  };
  return <Panel title={T.an.title}>
    <fieldset disabled={busy} className="grid min-w-0 gap-4">
      <Field label={T.an.id}><input className="inp" value={draft.id} maxLength={64} disabled={notice.revision > 0} onChange={(e) => setDraft({ ...draft, id: e.target.value })} /></Field>
      <Grid>{(["en", "zh"] as const).map((lang) => <div key={lang} className="grid min-w-0 gap-3">
        <h3>{lang === "en" ? T.an.english : T.an.chinese}</h3>
        <Field label={T.an.heading}><input className="inp w-full" maxLength={160} value={draft.title[lang]} onChange={(e) => setDraft({ ...draft, title: { ...draft.title, [lang]: e.target.value } })} /></Field>
        <Field label={T.an.body}><textarea className="inp w-full" rows={8} maxLength={4000} value={draft.body[lang]} onChange={(e) => setDraft({ ...draft, body: { ...draft.body, [lang]: e.target.value } })} /></Field>
        <Field label={T.an.label}><input className="inp w-full" maxLength={80} value={labels[lang]} onChange={(e) => setLabels({ ...labels, [lang]: e.target.value })} /></Field>
      </div>)}</Grid>
      <Field label={T.an.url}><input className="inp w-full" type="url" maxLength={2048} value={url} onChange={(e) => setUrl(e.target.value)} /></Field>
      <Grid><Field label={T.an.start}><input className="inp" type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} /></Field><Field label={T.an.end}><input className="inp" type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} /></Field></Grid>
      <Grid>{(["en", "zh"] as const).map((lang) => <div key={lang} className="rounded-lg border border-line p-4 break-words">
        <div className="hint">{T.an.preview} · {lang === "en" ? T.an.english : T.an.chinese}</div><h3 className="font-semibold">{draft.title[lang]}</h3><p className="whitespace-pre-wrap">{draft.body[lang]}</p>{url && <p className="text-accent">{labels[lang]}</p>}
      </div>)}</Grid>
      <div className="flex flex-wrap gap-2"><Btn variant="primary" onClick={() => void save(true)} disabled={!draft.id}>{T.an.publish}</Btn><Btn onClick={() => void save(false)} disabled={!draft.id}>{T.an.draft}</Btn><Btn onClick={close}>{T.g.cancel}</Btn></div>
    </fieldset>
  </Panel>;
}
