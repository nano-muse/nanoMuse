import { Trash2 } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { intlLocale, t, useT } from "../i18n";
import { useStore } from "../store";
import type { PlanDecision, SharedEntry, SharedGoal, SharedViews } from "../types";

type Props = { view: SharedViews; refresh: () => void };

function groupEntries(entries: SharedEntry[]) {
  const date = new Intl.DateTimeFormat(intlLocale(), { dateStyle: "long" });
  const groups = new Map<string, { day: string; name: string; entries: SharedEntry[] }>();
  for (const item of entries) {
    const day = date.format(item.created_at * 1000);
    const key = JSON.stringify([day, item.device]);
    if (!groups.has(key)) groups.set(key, { day, name: item.device_name || item.device, entries: [] });
    groups.get(key)!.entries.push(item);
  }
  return groups;
}

export function OtherFeed({ view, refresh }: Props) {
  const { toast } = useStore();
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [count, setCount] = useState(8);
  const remove = async (item: SharedEntry) => {
    if (!window.confirm(t("Delete this Feed entry on all your devices?"))) return;
    setBusy(true);
    try {
      await api.deleteSharedEntry(view.revision, item.device, item.id);
    } catch (e) {
      toast((e as Error).message);
    } finally {
      refresh();
      setBusy(false);
    }
  };
  const time = new Intl.DateTimeFormat(intlLocale(), { timeStyle: "short" });
  const entries = [...view.entries].sort((a, b) => b.created_at - a.created_at || b.seq - a.seq);
  return <>
    {Array.from(groupEntries(entries.slice(0, count)), ([key, group]) => (
      <section key={key} className="mb-4">
        <h2 className="mb-2 px-1 text-sm font-semibold">{group.day} · {t("From {device}", { device: group.name })}</h2>
        <ul className="space-y-2">
          {group.entries.map((item) => {
            const title = item.title || (item.kind === "background" ? t("Background result") : t("Feed"));
            const date = new Date(item.created_at * 1000);
            return <li key={item.id} className="rounded-[18px] bg-surface px-4 py-3 [overflow-wrap:anywhere] dark:border dark:border-border">
              <article>
                <div className="flex items-center gap-2">
                  <h3 className="flex-1 font-semibold">{title}</h3>
                  <time dateTime={date.toISOString()} className="text-xs text-muted">{time.format(date)}</time>
                  <button type="button" className="p-2 text-muted" disabled={busy} aria-label={t("Delete “{title}” on all devices", { title })} onClick={() => void remove(item)}>
                    <Trash2 size={16} aria-hidden />
                  </button>
                </div>
                <p className="whitespace-pre-wrap text-[14px] leading-relaxed" dir="auto">{item.text}</p>
                {item.truncated && <p className="pt-2 text-xs text-muted">{t("Read the full entry on the original device.")}</p>}
              </article>
            </li>;
          })}
        </ul>
      </section>
    ))}
    {entries.length > count && <button type="button" className="mb-4 px-2 py-2 text-sm text-accent" onClick={() => setCount(count + 8)}>{t("Show earlier entries")}</button>}
  </>;
}

function planStatus(value: string) {
  switch (value) {
    case "active": return t("Active");
    case "done": return t("Done");
    case "paused": return t("Paused");
    case "cancelled": return t("Cancelled");
    case "blocked": return t("Blocked");
    case "skipped": return t("Skipped");
    case "pending": return t("Pending");
    case "in_progress": return t("In progress");
    default: return value;
  }
}

export function OtherGoals({ view, refresh }: Props) {
  const t = useT();
  const devices = new Map<string, SharedGoal[]>();
  for (const goal of view.goals) {
    if (!devices.has(goal.device)) devices.set(goal.device, []);
    devices.get(goal.device)!.push(goal);
  }
  return <div className="space-y-3 px-4 pb-3">
    {Array.from(devices, ([device, goals]) => (
      <section key={device} className="space-y-2 [overflow-wrap:anywhere]">
        <h2 className="px-1 text-sm font-semibold">{t("From {device}", { device: goals[0].device_name || device })}</h2>
        {goals.map((goal) => <article key={goal.id} className="rounded-3xl border border-border px-4 py-3 text-[14px]">
          <h3 className="font-semibold">{goal.title} · {planStatus(goal.status)}</h3>
          {goal.steps.length > 0 && <ol className="mt-2 list-decimal space-y-1 pl-5">
            {goal.steps.map((step, i) => <li key={i}>{step.title} <span className="text-xs text-muted">{planStatus(step.status)}</span></li>)}
          </ol>}
          {goal.proposal && <SharedProposal key={`${view.revision}:${goal.seq}:${goal.proposal.id}`} revision={view.revision} goal={goal} refresh={refresh} />}
        </article>)}
      </section>
    ))}
  </div>;
}

function SharedProposal({ revision, goal, refresh }: { revision: string; goal: SharedGoal; refresh: () => void }) {
  const t = useT();
  const { toast } = useStore();
  const [pending, setPending] = useState(false);
  const [queued, setQueued] = useState(false);
  const proposal = goal.proposal;
  if (!proposal) return null;
  const act = async (decision: PlanDecision) => {
    setPending(true);
    try {
      const result = await api.reviewSharedProposal(revision, goal.device, goal.id, goal.seq, proposal.id, decision);
      setQueued(result.queued);
    } catch (e) {
      toast((e as Error).message);
    } finally {
      refresh();
      setPending(false);
    }
  };
  return <div className="mt-3 rounded-2xl bg-accent/5 p-3">
    <h4 className="font-semibold text-accent">{t("Adjust the plan for “{title}”?", { title: goal.title })}</h4>
    <p className="mt-1">{proposal.reason}</p>
    <p className="mt-2 text-xs text-muted">{t("New remaining steps:")}</p>
    <ol className="mt-1 list-decimal space-y-1 pl-5">
      {proposal.steps.map((s, i) => <li key={i}>{s}</li>)}
    </ol>
    {goal.decision || queued ? <p role="status" className="mt-3 text-muted">
      {t("Waiting for {device} to apply the decision.", { device: goal.device_name || goal.device })}
    </p> : <>
      <p className="mt-2 text-xs text-muted">{t("Accepting changes the plan on the original device. It does not start work.")}</p>
      <div className="mt-3 flex gap-2">
        <button type="button" disabled={pending} onClick={() => void act("reject")} className="flex-1 rounded-2xl border border-border py-2 disabled:opacity-50">{t("Keep my plan")}</button>
        <button type="button" disabled={pending} onClick={() => void act("accept")} className="flex-1 rounded-2xl bg-accent py-2 text-accent-fg disabled:opacity-50">{t("Accept plan")}</button>
      </div>
    </>}
  </div>;
}
